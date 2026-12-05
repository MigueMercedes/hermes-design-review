"""The reviewer's final button: one submission per press, an inbox per artifact and the delivery.

A *submission* is written to ``<data>/inbox/<artifact id>/<n>.json`` first, whatever the ``notify``
setting says: ``hermes artifacts wait`` reads it from there, so any agent gets it with no kanban at
all. Delivery on top of that is ``notify``: ``auto`` (default: a comment on the linked card, plus
``notify_command`` when set), ``kanban`` (also creates a card when none is linked), ``command`` or ``off``.
A delivery that fails is recorded in the submission and never loses it.

Hermes fences kanban writes from processes an agent started. A fenced viewer never writes to kanban: it
marks the submission ``card_by_agent`` and the agent posts the summary on its own card.

Programs this module runs come from injectable places so tests never reach the real ones:
``hermes`` is passed in, the board lookup is the ``board_command`` setting (``$ARTIFACTS_BOARD_COMMAND`` wins).
Every program runs without a shell, with :func:`paths.child_env`.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import i18n, paths, store

BOARD_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")  # same shape as links.BOARD_RE (importing links here would be a cycle)

MODES = ("auto", "kanban", "command", "off")
DELIVERY_TIMEOUT = 30.0
MAX_ERR = 400


def _safe_id(artifact_id: str) -> str:
    if not isinstance(artifact_id, str) or not paths.safe_name(artifact_id):
        raise store.InvalidValue(f"not an artifact id: {artifact_id!r}")
    return artifact_id


def _path(sub: dict, data) -> Path:
    return paths.inbox_dir(_safe_id(sub["artifact"]), data) / (str(sub["id"]).zfill(6) + ".json")


# --------------------------------------------------------------------------- build / store


def build(detail: dict, summary: str, urls: list[str]) -> dict[str, Any]:
    """The record of one press, from the viewer's detail JSON (after the verdict was saved)."""
    a = detail["artifact"]
    review = a.get("review") or {}
    outcome = store.normalize_verdict(review.get("verdict")) or "revise"
    dec = detail.get("decisions") or {}
    decisions = []
    last = (dec.get("rounds") or [{}])[-1].get("n")  # the round this press just closed
    for b in dec.get("items", []):
        if not (b.get("options") or b.get("has_text")) or b.get("round") not in (None, last):
            continue
        chosen = []
        for o in b.get("options", []):
            if o.get("checked"):
                label, text = (o.get("label") or "").strip(), (o.get("text") or "").strip()
                chosen.append(f"{label}: {text}" if label and text else (label or text))
        written = (b.get("text") or "").strip()
        decisions.append({"key": b.get("key"), "title": b.get("title"), "answered": bool(chosen or written),
                          "chosen": chosen, "written": written})
    comments = [{"id": c.get("id"), "screen": c.get("screen"), "text": " ".join(str(c.get("text", "")).split())}
                for c in detail.get("comments", []) if not c.get("resolved")]
    numbers = [v.get("n") for v in detail.get("versions", []) if isinstance(v, dict) and v.get("n")]
    return {
        "artifact": a["id"], "title": a.get("title") or a["id"], "outcome": outcome,
        "note": (review.get("note") or "").strip(), "author": review.get("author") or "",
        "at": review.get("at") or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "decisions": {"answered": sum(1 for d in decisions if d["answered"]), "total": len(decisions),
                      "items": decisions, "needs_reply": dec.get("needs_reply") or []},
        "open_comments": comments, "version": max(numbers) if numbers else None,
        "url": urls[0] if urls else "", "urls": urls, "summary": summary,
        "kanban": a.get("kanban") if isinstance(a.get("kanban"), dict) else None,
        "card_by_agent": False,  # set by the viewer when it is fenced: the agent posts the summary on the card
        "delivery": [], "consumed_at": None, "waiting": 0,
    }


def card_by_agent(sub: dict, settings: dict) -> bool:
    """True when the linked card must be updated by the agent: the delivery would comment on it, but this
    process is fenced by Hermes. Decided when the submission is saved, since ``wait`` may return first."""
    mode = str(settings.get("notify") or "auto").lower()
    card = sub.get("kanban")
    return bool(isinstance(card, dict) and card.get("board") and mode in ("auto", "kanban")
                and paths.kanban_fenced())


def save(sub: dict, data=None) -> dict:
    """Write a new submission to the inbox (sets ``id``); never overwrites another."""
    folder = paths.inbox_dir(_safe_id(sub["artifact"]), data)
    folder.mkdir(parents=True, exist_ok=True)
    with paths.file_lock(f"inbox-{sub['artifact']}", data):
        sub["id"] = 1 + max([int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit()] or [0])
        # Counted now, not when the delivery runs: a `wait` that already took the submission is gone by then.
        sub["waiting"] = active_waiters(sub["artifact"], data)
        paths.atomic_write_json(_path(sub, data), sub)
    return sub


def update(sub: dict, data=None) -> None:
    """Record the delivery result of ``sub``. Re-reads the file under the lock and writes only ``delivery`` and
    ``notify``: ``wait`` may have marked it read (``consumed_at``) while the delivery ran, and writing the copy
    held in memory would give the submission back to the agent."""
    with paths.file_lock(f"inbox-{sub['artifact']}", data):
        current = paths.read_json(_path(sub, data), None)
        if not isinstance(current, dict):
            current = dict(sub)
        for key in ("delivery", "notify"):
            if key in sub:
                current[key] = sub[key]
        paths.atomic_write_json(_path(sub, data), current)


def submissions(artifact_id: str, data=None) -> list[dict]:
    folder = paths.inbox_dir(_safe_id(artifact_id), data)
    out = []
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            item = paths.read_json(p, None)
        except Exception:
            continue
        if isinstance(item, dict) and "id" in item:
            out.append(item)
    return out


def take(artifact_id: str, data=None) -> dict | None:
    """The oldest submission nobody has read yet, marked as read; None when there is none."""
    _safe_id(artifact_id)
    with paths.file_lock(f"inbox-{artifact_id}", data):
        for sub in submissions(artifact_id, data):
            if not sub.get("consumed_at"):
                sub["consumed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                paths.atomic_write_json(_path(sub, data), sub)
                return sub
    return None


# A running ``wait`` keeps ``<inbox>/<artifact>/waiting-<pid>-<n>.lck`` fresh (rewritten at every poll); the
# delivery reads it to know an agent is already listening. A crashed ``wait`` stops counting after its TTL.
WAITER_TTL = 10.0
_waiter_seq = itertools.count(1)


def active_waiters(artifact_id: str, data=None, now: float | None = None) -> int:
    """How many ``wait`` commands are listening on this artifact right now."""
    folder = paths.inbox_dir(_safe_id(artifact_id), data)
    now = time.time() if now is None else now
    count = 0
    for p in folder.glob("waiting-*.lck") if folder.is_dir() else []:
        try:
            ttl = float(p.read_text() or WAITER_TTL)
            if now - p.stat().st_mtime <= max(WAITER_TTL, ttl):
                count += 1
        except (OSError, ValueError):
            continue
    return count


def wait(artifact_id: str, timeout: float = 0.0, data=None, poll: float = 0.5) -> dict | None:
    """Block until a submission is waiting, return it (and mark it read). ``timeout`` 0 = no limit."""
    _safe_id(artifact_id)
    deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
    folder = paths.inbox_dir(artifact_id, data)
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / f"waiting-{os.getpid()}-{next(_waiter_seq)}.lck"
    try:
        while True:
            marker.write_text(str(max(WAITER_TTL, 3 * poll)))  # also refreshes the mtime
            sub = take(artifact_id, data)
            if sub is not None:
                return sub
            if deadline is None:
                time.sleep(poll)
            else:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                time.sleep(max(0.01, min(poll, left)))
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


def render(sub: dict) -> str:
    """Plain text for ``wait``: a header line, then the summary the kanban comment carries."""
    head = f"{sub['title']} ({sub['artifact']}) · {sub['outcome']}"
    if sub.get("version"):
        head += f" · v{sub['version']}"
    text = head + "\n\n" + str(sub.get("summary", "")).rstrip() + "\n"
    card = sub.get("kanban") if isinstance(sub.get("kanban"), dict) else {}
    if sub.get("card_by_agent") and card.get("board"):
        board, task = card.get("board"), card.get("task_id")
        text += (f"\nYour card {board}:{task} was not updated (Hermes fences the viewer). "
                 f"Post the summary above with kanban_comment(task_id={task}).\n")
    return text


# --------------------------------------------------------------------------- delivery


def _result(channel: str, ok: bool, detail: str = "") -> dict:
    return {"channel": channel, "ok": ok, "detail": (detail or "").strip()[-MAX_ERR:]}


def _fenced() -> dict:
    return {**_result("kanban", False, paths.FENCED_MSG), "fenced": True}


def _run(argv: list[str], stdin: str | None = None) -> tuple[bool, str]:
    ok, detail, _code = _run_code(argv, stdin)
    return ok, detail


def _run_code(argv: list[str], stdin: str | None = None) -> tuple[bool, str, int | None]:
    try:
        res = subprocess.run(argv, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=DELIVERY_TIMEOUT, env=paths.child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot run {argv[0]}: {exc}", None
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or f"exit code {res.returncode}").strip(), res.returncode
    return True, (res.stdout or "").strip(), 0


# A notify_command that exits with this code had nobody to tell right now (no live session to wake): not an
# error, nothing was lost (the submission is in the inbox). The viewer says so in a neutral tone.
NOT_DELIVERED_EXIT = 75


def deliver_command(sub: dict, command: str) -> dict:
    if not (command or "").strip():
        return _result("command", False, "notify_command is not set (hermes artifacts config notify_command '...')")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return _result("command", False, f"notify_command is not valid: {exc}")
    ok, detail, code = _run_code(argv, stdin=json.dumps(sub, ensure_ascii=False))
    if code == NOT_DELIVERED_EXIT:
        return {**_result("command", True, detail), "skipped": True}
    return _result("command", ok, detail)


def board_command(settings: dict | None = None) -> str:
    """The board lookup command: ``$ARTIFACTS_BOARD_COMMAND`` when set (even empty), else the setting."""
    env = os.environ.get("ARTIFACTS_BOARD_COMMAND")
    if env is not None:
        return env
    return str((settings or {}).get("board_command") or "")


def project_board(art: store.Artifact, settings: dict | None = None) -> str | None:
    """Board of the artifact's project: what ``board_command`` prints for its repo root, else its project slug."""
    command = board_command(settings).strip()
    if command:
        try:
            template = shlex.split(command)
        except ValueError:
            template = []
        if template:
            folder = Path(art.path)
            root = folder
            if shutil.which("git") and folder.is_dir():
                ok, out = _run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"])
                if ok and out:
                    root = Path(out.splitlines()[-1])
            # One argument per word, "{root}" replaced inside it; never a shell.
            ok, out = _run([part.replace("{root}", str(root)) for part in template])
            board = out.splitlines()[-1].strip() if ok and out else ""
            if board and BOARD_RE.fullmatch(board):
                return board
    project = str(art.manifest.get("project") or "")
    return project if BOARD_RE.fullmatch(project) else None


def deliver_kanban(sub: dict, art: store.Artifact, hermes_bin: str | None, create: bool = False,
                   data=None, settings: dict | None = None) -> dict | None:
    """Comment on the linked card; with ``create`` (``notify kanban``) a card is created when none is linked.
    None when there is nothing to do (no card and no ``create``). A fenced process writes nothing."""
    card = art.manifest.get("kanban") if isinstance(art.manifest.get("kanban"), dict) else None
    if not (card and card.get("board")) and not create:
        return None
    if paths.kanban_fenced():
        return _fenced()
    if card and card.get("board"):
        from . import links  # lazy: links imports the server, which imports this module

        ok, detail = links.kanban_comment(card.get("board"), card.get("task_id"), sub["summary"], hermes_bin,
                                          timeout=DELIVERY_TIMEOUT)
        return _result("kanban", ok, detail if not ok else f"comment on {card['board']}:{card['task_id']}")
    if not hermes_bin:
        return _result("kanban", False, "no hermes executable found")
    # notify kanban and no linked card: a card for whoever made the artifact, on the project's board, else
    # on `default`. Opt-in only: an assigned card starts an agent run.
    creator = art.manifest.get("created_by") if isinstance(art.manifest.get("created_by"), dict) else {}
    assignee = str(creator.get("profile") or "default")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", assignee):
        assignee = "default"
    board = project_board(art, settings)
    boards = [b for b in (board, "default") if b]
    lang = (settings or {}).get("language")
    title = i18n.t("card.title", lang, title=sub["title"], outcome=sub["outcome"])[:200]
    last = ""
    for b in dict.fromkeys(boards):
        ok, detail = _run([hermes_bin, "kanban", "--board", b, "create", "--assignee", assignee,
                           "--body-file", "-", "--", title], stdin=sub["summary"])
        if ok:
            return _result("kanban", True, f"card created on board {b}" + ("" if b == board else " (fallback)"))
        last = detail
    return _result("kanban", False, last or "no kanban board for this project and no linked card")


def run_delivery(sub: dict, art: store.Artifact, settings: dict, hermes_bin: str | None, data=None) -> list[dict]:
    """The configured delivery for one record: ``notify_command`` and/or a comment on the linked card."""
    mode = str(settings.get("notify") or "auto").lower()
    if mode not in MODES:
        mode = "auto"
    command = str(settings.get("notify_command") or "")
    results: list[dict] = []
    if mode == "command" or (mode == "auto" and command.strip()):
        results.append(deliver_command(sub, command))
    if mode == "kanban" or (mode == "auto" and hermes_bin):
        try:
            # only a verdict may create a card; pin comments and stalled notices go to a linked card only
            res = deliver_kanban(sub, art, hermes_bin, mode == "kanban" and not sub.get("event"), data, settings)
        except Exception as exc:  # a delivery never loses the submission
            res = _result("kanban", False, f"{type(exc).__name__}: {exc}")
        if res is not None:
            results.append(res)
    sub["notify"] = mode
    return results


def deliver(sub: dict, art: store.Artifact, settings: dict, hermes_bin: str | None, data=None) -> list[dict]:
    """Run the configured delivery, record the results in the submission and return them."""
    results = run_delivery(sub, art, settings, hermes_bin, data)
    sub["delivery"] = results
    update(sub, data)
    return results


# --------------------------------------------------------------------------- pin comments (no final button)
#
# Pin comments alone also reach the agent: the viewer waits ``pin_notify_seconds`` of quiet after the last pin
# (several pins arrive as one message), then delivers a record with ``event: "comments"`` the same way as a
# verdict (comment on the linked card + ``notify_command``). Not saved in the inbox: ``wait`` is for verdicts,
# ``watch`` reads pins. A pin ``watch`` already handed over (``seen``) is never announced again.

PIN_STATE = "pin-notify.json"
PIN_DELAY_DEFAULT = 60.0


def pin_delay(settings: dict) -> float:
    """Seconds of quiet before pins are announced; 0 turns it off."""
    raw = settings.get("pin_notify_seconds", PIN_DELAY_DEFAULT)
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return PIN_DELAY_DEFAULT
    return max(0.0, n)


def _pin_state(artifact_id: str, data) -> Path:
    return paths.inbox_dir(_safe_id(artifact_id), data) / PIN_STATE


def pending_pins(artifact_id: str, folder, data=None) -> tuple[list[dict], int]:
    """Open pins not yet announced and not yet read by an agent, plus the highest comment number seen."""
    from . import comments as comments_mod  # lazy: keeps this module free of import cycles

    try:
        state = paths.read_json(_pin_state(artifact_id, data), None)
    except (paths.JSONFileError, OSError):
        state = None
    cursor = state.get("cursor") if isinstance(state, dict) and isinstance(state.get("cursor"), int) else 0
    items = comments_mod.load_safe(folder)
    pending = [c for c in items if not c.get("resolved") and not c.get("seen") and comments_mod._num(c.get("id")) > cursor]
    return pending, max([comments_mod._num(c.get("id")) for c in items] or [0])


def mark_pins_announced(artifact_id: str, cursor: int, data=None) -> None:
    f = _pin_state(artifact_id, data)
    f.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write_json(f, {"cursor": cursor, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")})


def build_pins(art: store.Artifact, pins: list[dict], urls: list[str], lang: str | None = None) -> dict[str, Any]:
    items = [{"id": c.get("id"), "screen": c.get("screen"), "text": " ".join(str(c.get("text", "")).split())}
             for c in pins]
    title = art.manifest.get("title") or art.id
    lines = [f"## {i18n.t('pins.heading', lang, title=title)}", "", f"**{i18n.t('pins.count', lang, count=len(items))}**"]
    lines += [f"- {c['screen'] or ''} · {c['text']}" for c in items]
    lines += [""] + [i18n.t("summary.link", lang, url=u) for u in urls[:1]]
    return {
        "event": "comments", "outcome": "comments", "artifact": art.id, "title": title,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "note": "", "open_comments": items,
        "url": urls[0] if urls else "", "urls": urls, "summary": "\n".join(lines).strip() + "\n",
        "kanban": art.manifest.get("kanban") if isinstance(art.manifest.get("kanban"), dict) else None,
        "handoff": art.manifest.get("handoff") if isinstance(art.manifest.get("handoff"), dict) else None,
        "card_by_agent": False, "delivery": [], "waiting": 0,
    }


def deliver_pins(art: store.Artifact, pins: list[dict], urls: list[str], settings: dict, hermes_bin: str | None,
                 data=None) -> tuple[dict, list[dict]]:
    sub = build_pins(art, pins, urls, settings.get("language"))
    return sub, run_delivery(sub, art, settings, hermes_bin, data)
