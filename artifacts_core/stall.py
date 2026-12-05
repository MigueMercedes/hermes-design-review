"""Stalled rounds: the reviewer sent a verdict and the agent never came back.

After the reviewer presses a final button (``revise``, ``approved`` or the older ``proceed``), the agent is expected
to answer with a new version (a snapshot, or ``status review``, which saves one). When neither follows within
``stale_after_minutes`` (default 30) of the press, or ``stale_after_read_minutes`` (default 90) once an agent has
read the feedback (``feedback``, the ``artifacts_feedback`` tool, ``wait`` or ``watch``), the round is *stalled*.

A stalled round is announced ONCE, through the same delivery as a verdict (a comment on the linked card and/or
``notify_command``), as a record with ``event: "stalled"`` that carries ids, counts and the viewer URL only, never
the reviewer's text. Only a running viewer announces it (a cheap periodic check, see ``server.StallMonitor``);
``pending`` and ``feedback`` show it too. ``hermes artifacts ack <id>`` (or ``artifacts_update`` with ``ack``)
silences it for the current round. ``0`` minutes turns the check off.

State lives in ``<inbox>/<artifact id>/stall.json``, keyed by the round (the verdict's ``at``), so a new verdict
starts clean. Every function takes ``now`` (epoch seconds) so tests never use the real clock.
"""

from __future__ import annotations

import datetime as _dt
import time
from pathlib import Path
from typing import Any

from . import comments as comments_mod
from . import i18n, paths, store
from . import notify as notify_mod
from . import rounds as rounds_mod

STATE = "stall.json"
AFTER_DEFAULT = 30.0
AFTER_READ_DEFAULT = 90.0
EVENT = "stalled"


def _minutes(settings: dict, key: str, default: float) -> float:
    try:
        return max(0.0, float(settings.get(key, default)))
    except (TypeError, ValueError):
        return default


def thresholds(settings: dict) -> tuple[float, float]:
    """``(minutes before the agent read it, minutes after)``; 0 = never."""
    return (_minutes(settings, "stale_after_minutes", AFTER_DEFAULT),
            _minutes(settings, "stale_after_read_minutes", AFTER_READ_DEFAULT))


def _ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = _dt.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def _iso(now: float) -> str:
    return _dt.datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")


def current_round(manifest: dict) -> dict[str, Any] | None:
    """The verdict round still waiting for the agent, or None (no verdict, or a new version already followed)."""
    review = manifest.get("review") if isinstance(manifest.get("review"), dict) else None
    outcome = store.normalize_verdict((review or {}).get("verdict"))
    since = _ts((review or {}).get("at"))
    if outcome is None or since is None:
        return None
    versions = [v for v in manifest.get("versions") or [] if isinstance(v, dict) and isinstance(v.get("n"), int)]
    own = review.get("version") if isinstance(review.get("version"), int) else None
    if own is None:  # verdicts saved before the version was recorded: the one labelled with it, at or after the press
        after = [v for v in versions if (_ts(v.get("at")) or 0) >= since - 1]
        own = next((v["n"] for v in after if v.get("label") in (outcome, review.get("verdict"))),
                   after[0]["n"] if after else None)
    if own is not None and any(v["n"] > own for v in versions):
        return None
    if manifest.get("status") == "review":
        return None
    # The key tells rounds apart even when two verdicts land in the same second (each saves its own version).
    return {"key": f"{review.get('at')}#v{own}", "outcome": outcome, "since": since, "at": str(review.get("at")),
            "version": own}


# --------------------------------------------------------------------------- state


def _state_file(artifact_id: str, data) -> Path:
    return paths.inbox_dir(notify_mod._safe_id(artifact_id), data) / STATE


def load(artifact_id: str, round_key: str, data=None) -> dict[str, Any]:
    """This round's state (``read_at``, ``acked_at``, ``notified_at``); empty for another round."""
    try:
        raw = paths.read_json(_state_file(artifact_id, data), None)
    except (paths.JSONFileError, OSError):
        raw = None
    return dict(raw) if isinstance(raw, dict) and raw.get("round") == round_key else {"round": round_key}


def _update(artifact_id: str, round_key: str, data, **fields: Any) -> dict[str, Any]:
    f = _state_file(artifact_id, data)
    f.parent.mkdir(parents=True, exist_ok=True)
    with paths.file_lock(f"stall-{artifact_id}", data):
        state = load(artifact_id, round_key, data)
        for k, v in fields.items():
            state.setdefault(k, v)  # first time only: the first read, ack and notice count
        paths.atomic_write_json(f, state)
    return state


def mark_read(artifact_id: str, data=None, now: float | None = None) -> None:
    """An agent read the feedback of the current round (``feedback``, ``wait``, ``watch``). Never raises."""
    try:
        art = store.get(artifact_id, data)
        rnd = current_round(art.manifest)
        if rnd is not None:
            _update(art.id, rnd["key"], data, read_at=_iso(time.time() if now is None else now))
    except Exception:
        pass


def ack(artifact_id: str, data=None, now: float | None = None) -> dict[str, Any] | None:
    """Silence the stalled notice for the current round; None when no round is waiting."""
    art = store.get(artifact_id, data)
    rnd = current_round(art.manifest)
    if rnd is None:
        return None
    state = _update(art.id, rnd["key"], data, acked_at=_iso(time.time() if now is None else now))
    return {"id": art.id, "round": rnd["key"], "outcome": rnd["outcome"], "acked_at": state["acked_at"]}


def _read_by_agent(art: store.Artifact, rnd: dict, state: dict, data) -> bool:
    if state.get("read_at"):
        return True
    try:
        subs = notify_mod.submissions(art.id, data)
    except Exception:
        return False
    return any(s.get("consumed_at") and s.get("at") == rnd["at"] and not s.get("event") for s in subs)


def status(art: store.Artifact, settings: dict, data=None, now: float | None = None) -> dict[str, Any] | None:
    """Where the current round stands, or None when nothing is waiting (or the check is off)."""
    if art.missing:
        return None
    rnd = current_round(art.manifest)
    if rnd is None:
        return None
    before, after = thresholds(settings)
    if before <= 0:
        return None
    now = time.time() if now is None else now
    state = load(art.id, rnd["key"], data)
    read = _read_by_agent(art, rnd, state, data)
    limit = after if read else before
    minutes = max(0.0, (now - rnd["since"]) / 60.0)
    acked = bool(state.get("acked_at"))
    return {"round": rnd["key"], "outcome": rnd["outcome"], "since": rnd["at"], "version": rnd["version"],
            "minutes": int(minutes), "after_minutes": limit, "read": read, "acked": acked,
            "notified": bool(state.get("notified_at")),
            "stalled": bool(limit > 0 and minutes >= limit and not acked)}


# --------------------------------------------------------------------------- the notice


def build(art: store.Artifact, st: dict, urls: list[str], lang: str | None = None) -> dict[str, Any]:
    """The stalled record: ids, counts and URLs only (never the reviewer's note, answers or comments)."""
    m = art.manifest
    try:
        open_comments = comments_mod.counts(art.path)["open"]
    except Exception:
        open_comments = 0
    replies = len(rounds_mod.needs_reply(m))
    head = i18n.t("stall.heading", lang, id=art.id)
    lines = [f"## {head}", "",
             i18n.t("stall.body", lang, outcome=st["outcome"], minutes=st["minutes"],
                    read=i18n.t("stall.read" if st["read"] else "stall.unread", lang)),
             "", i18n.t("stall.counts", lang, comments=open_comments, replies=replies, version=st["version"] or "-"),
             i18n.t("stall.how", lang, id=art.id)]
    lines += [""] + [i18n.t("summary.link", lang, url=u) for u in urls[:1]]
    return {
        "event": EVENT, "outcome": st["outcome"], "artifact": art.id, "title": art.id, "at": st.get("now_iso") or "",
        "since": st["since"], "minutes": st["minutes"], "read": st["read"], "version": st["version"],
        "counts": {"open_comments": open_comments, "needs_reply": replies, "versions": len(m.get("versions") or [])},
        "open_comments": [], "note": "", "url": urls[0] if urls else "", "urls": urls,
        "summary": "\n".join(lines).strip() + "\n",
        "kanban": m.get("kanban") if isinstance(m.get("kanban"), dict) else None,
        "handoff": m.get("handoff") if isinstance(m.get("handoff"), dict) else None,
        "card_by_agent": False, "delivery": [], "waiting": 0,
    }


def notify_if_stalled(art: store.Artifact, settings: dict, urls: list[str], hermes_bin: str | None, data=None,
                      now: float | None = None) -> dict[str, Any] | None:
    """Send the one notice of a stalled round. Returns the record sent, or None (not stalled, acked, already
    announced). Marked before the delivery runs, so a slow delivery never sends it twice."""
    now = time.time() if now is None else now
    st = status(art, settings, data, now)
    if not st or not st["stalled"] or st["notified"]:
        return None
    state = _update(art.id, st["round"], data, notified_at=_iso(now))
    if state.get("notified_at") != _iso(now):
        return None  # another process announced it in between
    sub = build(art, {**st, "now_iso": _iso(now)}, urls, settings.get("language"))
    sub["waiting"] = notify_mod.active_waiters(art.id, data, now)
    sub["delivery"] = notify_mod.run_delivery(sub, art, settings, hermes_bin, data)
    return sub
