"""Agent tools (toolset ``artifacts``), the ``/artifacts`` slash command and the data builders the CLI
shares with them.

Every tool handler is ``h(args: dict, **kwargs) -> str`` and returns a JSON string, also on errors
(``{"error": "..."}``); handlers never raise.
"""

from __future__ import annotations

import difflib
import importlib
import json
import os
import shlex
from pathlib import Path
from typing import Any, Callable

from .artifacts_core import comments as comments_mod
from .artifacts_core import decisions as decisions_mod
from .artifacts_core import i18n, links, paths, store
from .artifacts_core import notify as notify_mod
from .artifacts_core import rounds as rounds_mod
from .artifacts_core import stall as stall_mod

TOOLSET = "artifacts"
REPLY_AUTHOR = "hermes"

# Set by register(): returns the calling session's cwd (relative paths in tool calls resolve there).
_cwd_resolver: Callable[[], str] | None = None


def set_cwd_resolver(fn: Callable[[], str] | None) -> None:
    global _cwd_resolver
    _cwd_resolver = fn


def templates_module():
    """``artifacts_core.templates`` imported on first use (patched in tests)."""
    return importlib.import_module(f"{__package__}.artifacts_core.templates")


# =========================================================================== shared data builders


class UnknownArtifact(LookupError):
    def __init__(self, artifact_id: str, suggestions: list[str]):
        self.artifact_id = artifact_id
        self.suggestions = suggestions
        msg = f"unknown artifact {artifact_id!r}"
        if suggestions:
            msg += f"; did you mean: {', '.join(suggestions)}?"
        else:
            msg += f"; run `{links.command_hint('list')}` to see the ids"
        super().__init__(msg)


def close_ids(artifact_id: str, data=None, limit: int = 5) -> list[str]:
    ids = sorted(store.load_registry(data)["artifacts"])
    needle = (artifact_id or "").lower()
    contains = [i for i in ids if needle and (needle in i or i in needle)]
    fuzzy = difflib.get_close_matches(needle, ids, n=limit, cutoff=0.5)
    out: list[str] = []
    for i in contains + fuzzy:
        if i not in out:
            out.append(i)
    return out[:limit]


def get_artifact(artifact_id: str, data=None) -> store.Artifact:
    try:
        return store.get(str(artifact_id or "").strip(), data)
    except store.NotFound:
        raise UnknownArtifact(str(artifact_id), close_ids(str(artifact_id), data)) from None


def list_items(project: str | None = None, status: str | None = None, data=None) -> list[dict[str, Any]]:
    info = links.running(data)
    items = []
    for s in store.list_payload(data)["artifacts"]:
        if project and s.get("project") != store.slugify(project):
            continue
        if status and s.get("status") != status:
            continue
        u = links.urls(s["id"], data, info=info)
        items.append({**s, "url": u["local"], "tailnet_url": u["tailnet"]})
    return items


def decision_summary(dec: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for b in dec.get("items", []):
        if not (b.get("options") or b.get("has_text")):
            continue
        chosen = [{"index": o["index"], "label": o.get("label", ""), "text": o.get("text", "")}
                  for o in b.get("options", []) if o.get("checked")]
        out.append({"key": b["key"], "title": b.get("title", ""), "answered": bool(b.get("answered")),
                    "round": b.get("round"), "replies": b.get("replies") or [],
                    "needs_reply": b["key"] in (dec.get("needs_reply") or []),
                    "chosen": chosen, "answer": (b.get("text") or "").strip(),
                    "options": [{"index": o["index"], "label": o.get("label", ""), "text": o.get("text", "")}
                                for o in b.get("options", [])]})
    return out


def feedback(artifact_id: str, data=None, mark_seen: bool = False) -> dict[str, Any]:
    """What the reviewer said: verdict, decisions, open comments, counts, URLs."""
    art = get_artifact(artifact_id, data)
    m = art.manifest
    if art.missing:
        dec = decisions_mod.empty_json()
        comments: list[dict] = []
        screens: list[dict] = []
    else:
        try:
            dec = rounds_mod.annotate(decisions_mod.load(art.path).to_json(), m, scope_open=False)
        except (OSError, decisions_mod.DecisionsError) as exc:
            dec = {**decisions_mod.empty_json(), "error": str(exc)}
        comments = comments_mod.load_safe(art.path)
        screens = art.describe()["screens"]
    open_comments = [
        {"id": c.get("id"), "screen": c.get("screen"), "viewport": c.get("viewport"), "x": c.get("x"),
         "y": c.get("y"), "text": c.get("text"), "author": c.get("author"), "created": c.get("created"),
         "seen": c.get("seen") or None, "replies": c.get("replies") or []}
        for c in comments if not c.get("resolved")
    ]
    # Before marking it read: a round that stalled before the agent looked is reported as such.
    stalled = stall_mod.status(art, paths.load_settings(data), data)
    if mark_seen and not art.missing:  # the agent reads them now: the reviewer sees "read by the agent"
        comments_mod.mark_seen(art.path, [c["id"] for c in open_comments if not c["seen"]], data)
        stall_mod.mark_read(art.id, data)
    u = links.urls(art.id, data)
    return {
        "id": art.id, "title": m.get("title") or art.id, "project": m.get("project") or "",
        "status": art.status, "path": str(art.path), "missing": art.missing,
        "kanban": m.get("kanban") if isinstance(m.get("kanban"), dict) else None,
        "review": m.get("review") if isinstance(m.get("review"), dict) else None,
        # revise | proceed | approved; the old verdict ``changes`` reads as ``revise``
        "outcome": store.normalize_verdict((m.get("review") or {}).get("verdict")) if isinstance(m.get("review"), dict) else None,
        "decisions": {"file": dec.get("file"), "total": dec.get("total", 0), "answered": dec.get("answered", 0),
                      "round": dec.get("round", 1), "needs_reply": dec.get("needs_reply") or [],
                      "items": decision_summary(dec), **({"error": dec["error"]} if dec.get("error") else {})},
        "open_comments": open_comments,
        "counts": {"screens": len(screens), "decisions_total": dec.get("total", 0),
                   "decisions_answered": dec.get("answered", 0), "comments_total": len(comments),
                   "comments_open": len(open_comments), "versions": len(m.get("versions") or [])},
        "url": u["local"], "tailnet_url": u["tailnet"],
        # The verdict round still waiting for a new version: minutes, read, acked, stalled (None: nothing waits).
        "stall": stalled,
        **_card_by_agent(art.id, data),
    }


def _card_by_agent(artifact_id: str, data=None) -> dict[str, Any]:
    """``card_by_agent``: the latest submission could not reach the linked card (the viewer is fenced by
    Hermes), so the agent posts ``card_summary`` there with ``kanban_comment``."""
    try:
        subs = notify_mod.submissions(artifact_id, data)
    except Exception:
        subs = []
    last = subs[-1] if subs else {}
    if not last.get("card_by_agent"):
        return {"card_by_agent": False}
    return {"card_by_agent": True, "card_summary": str(last.get("summary") or "")}


def details(artifact_id: str, data=None) -> dict[str, Any]:
    """``feedback`` plus metadata and the screen list (for ``show``)."""
    out = feedback(artifact_id, data)
    art = get_artifact(artifact_id, data)
    m = art.manifest
    screens = [] if art.missing else art.describe()["screens"]
    out.update({
        "created": m.get("created"), "updated": m.get("updated"), "template": m.get("template"),
        "versions": list(m.get("versions") or []), "error": art.error,
        "screens": [{"key": s["key"], "title": s.get("title", ""), "label": s.get("label"),
                     "kind": s.get("kind", "step"), "step": s.get("step")} for s in screens],
    })
    return out


def check_findings(artifact_id: str) -> tuple[list[dict[str, Any]], str | None]:
    """``templates.check`` findings, or ``([], reason)`` when the lint is unavailable."""
    try:
        mod = templates_module()
    except ImportError as exc:
        return [], f"lint unavailable: {exc}"
    try:
        return list(mod.check(artifact_id) or []), None
    except Exception as exc:  # the lint must never break registration
        return [], f"lint failed: {type(exc).__name__}: {exc}"


def resolve_path(path: str) -> Path:
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        base = None
        if _cwd_resolver is not None:
            try:
                base = _cwd_resolver() or None
            except Exception:
                base = None
        p = Path(base or os.getcwd()) / p
    return p


def card_from(value: Any) -> dict[str, str] | None:
    if value in (None, ""):
        return None
    if isinstance(value, dict):
        return links.parse_card(f"{value.get('board', '')}:{value.get('task_id', '')}")
    return links.parse_card(str(value))


def _md(text: Any) -> str:
    """One line of Markdown-safe text (no line breaks, no table or heading markup at the start)."""
    return " ".join(str(text or "").split()).replace("|", "\\|")


REPLY_WORDS = {"done": "done", "not_done": "not done", "no_fit": "does not fit this round", "explained": "explained"}


def markdown_digest(fb: dict[str, Any]) -> str:
    """The review as Markdown to paste into a PR, a handoff or a card: verdict, decisions with the answer and the
    agent's reply, open comments and the link. Built from :func:`feedback`."""
    lines = [f"## Design review: {_md(fb.get('title'))}", ""]
    review = fb.get("review") or {}
    outcome = fb.get("outcome") or review.get("verdict")
    words = {"revise": "changes requested", "approved": "approved", "proceed": "approved"}
    if outcome:
        who = f" by {_md(review['author'])}" if review.get("author") else ""
        lines.append(f"**Verdict:** {words.get(outcome, _md(outcome))}{who}")
    if review.get("note"):
        lines.append(f"**Note:** {_md(review['note'])}")
    dec = fb.get("decisions") or {}
    items = dec.get("items") or []
    if items:
        lines += ["", f"### Decisions ({dec.get('answered', 0)}/{dec.get('total', len(items))})", ""]
        for b in items:
            lines.append(f"- **{_md(b.get('key'))}. {_md(b.get('title'))}**")
            for o in b.get("chosen") or []:
                shown = f"{o.get('label')}: {o.get('text')}" if o.get("label") and o.get("text") else (
                    o.get("label") or o.get("text"))
                lines.append(f"  - Chose: {_md(shown)}")
            if b.get("answer"):
                lines.append(f"  - Wrote: {_md(b['answer'])}")
            if not b.get("answered"):
                lines.append("  - No answer yet")
            for r in b.get("replies") or []:
                lines.append(f"  - Agent ({REPLY_WORDS.get(r.get('status'), _md(r.get('status')))}): {_md(r.get('text'))}")
    open_comments = fb.get("open_comments") or []
    if open_comments:
        lines += ["", f"### Open comments ({len(open_comments)})", ""]
        for c in open_comments:
            lines.append(f"- `{_md(c.get('screen'))}`: {_md(c.get('text'))}")
            for r in c.get("replies") or []:
                lines.append(f"  - {_md(r.get('author') or 'reply')}: {_md(r.get('text'))}")
    if fb.get("url"):
        lines += ["", f"Viewer: {fb['url']}"]
    return "\n".join(lines) + "\n"


def register_folder(path: str, *, title: str | None = None, project: str | None = None, card: Any = None,
                    status: str | None = None, artifact_id: str | None = None, data=None) -> dict[str, Any]:
    folder = resolve_path(path)
    kanban = card_from(card) or links.worker_card()
    art = store.add(folder, title=title or None, project=project or None, id=artifact_id or None,
                    kanban=kanban, status=status or None, data=data)
    findings, note = check_findings(art.id)
    u = links.urls(art.id, data)
    out = {"id": art.id, "title": art.manifest.get("title"), "project": art.manifest.get("project"),
           "status": art.status, "path": str(art.path), "kanban": art.manifest.get("kanban"),
           "url": u["local"], "tailnet_url": u["tailnet"],
           "check": findings}
    if note:
        out["check_note"] = note
    card = art.manifest.get("kanban") if isinstance(art.manifest.get("kanban"), dict) else None
    if card and paths.kanban_fenced():
        # Hermes fences kanban writes from this process; the agent posts the viewer link on its own card.
        lang = i18n.resolve_lang(paths.load_settings(data).get("language"))
        out["comment_body"] = links.link_comment_body(art, u, lang)
        out["card_note"] = (f"post comment_body on card {card['board']}:{card['task_id']} with "
                            f"kanban_comment(task_id={card['task_id']})")
    return out


# =========================================================================== tool handlers


def with_viewer(out: dict[str, Any], artifact_id: str | None) -> dict[str, Any]:
    """Start the viewer (idempotent; it exits by itself when idle) so the URLs handed out work."""
    try:
        info = links.ensure_server()
    except links.LinkError as exc:
        out["viewer_running"] = False
        out["viewer_error"] = str(exc)
        return out
    u = links.urls(artifact_id, info=info)
    out["url"], out["tailnet_url"] = u["local"], u["tailnet"]
    out["design_url"] = links.design_url(artifact_id)  # the Design page in the Hermes Webapp, when it answers
    out["viewer_running"] = True
    return out


def _ok(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _err(exc: BaseException | str) -> str:
    return json.dumps({"error": str(exc) if not isinstance(exc, str) else exc}, ensure_ascii=False)


def _safe(fn: Callable[[dict], Any]) -> Callable[..., str]:
    def handler(args: dict | None = None, **_kwargs: Any) -> str:
        try:
            return _ok(fn(dict(args or {})))
        except Exception as exc:  # tools never raise into the agent loop
            return _err(exc)

    handler.__name__ = getattr(fn, "__name__", "handler")
    handler.__doc__ = fn.__doc__
    return handler


def _list(args: dict) -> dict[str, Any]:
    status = args.get("status") or None
    if status and status not in store.STATUSES:
        raise ValueError(f"status must be one of {', '.join(store.STATUSES)}")
    items = list_items(args.get("project") or None, status)
    return {
        "count": len(items),
        "viewer_running": links.running() is not None,
        "artifacts": [
            {"id": i["id"], "title": i["title"], "project": i["project"], "status": i["status"],
             "screens": i["screens"], "decisions": f"{i['decisions']['answered']}/{i['decisions']['total']}",
             "open_comments": i["comments"]["open"], "missing": i["missing"], "kanban": i["kanban"],
             "url": i["url"]}
            for i in items
        ],
    }


def _register(args: dict) -> dict[str, Any]:
    if not args.get("path"):
        raise ValueError("path is required")
    res = register_folder(args["path"], title=args.get("title"), project=args.get("project"),
                          card=args.get("card"), status=args.get("status"))
    return with_viewer(res, res["id"])


def _feedback(args: dict) -> dict[str, Any]:
    if not args.get("id"):
        raise ValueError("id is required")
    res = feedback(args["id"], mark_seen=True)
    return with_viewer(res, res["id"])


def _update(args: dict) -> dict[str, Any]:
    if not args.get("id"):
        raise ValueError("id is required")
    art = get_artifact(args["id"])
    out: dict[str, Any] = {"id": art.id, "resolved": [], "replied": [], "errors": []}
    out["decision_replies"] = []
    for item in args.get("decision_replies") or []:
        if not isinstance(item, dict) or not item.get("key") or not isinstance(item.get("text"), str):
            out["errors"].append("each decision reply needs key, status and text")
            continue
        try:
            store.add_decision_reply(art.id, str(item["key"]), str(item.get("status") or ""), item["text"],
                                     [str(x) for x in item.get("screens") or []])
            out["decision_replies"].append(item["key"])
        except Exception as exc:
            out["errors"].append(f"decision reply {item['key']}: {exc}")
    status = args.get("status")
    if status:
        if status not in store.STATUSES:
            raise ValueError(f"status must be one of {', '.join(store.STATUSES)}")
        art = store.set_status(art.id, status)
    def comment_error(action: str, cid: Any, exc: Exception) -> str:
        if isinstance(exc, comments_mod.UnknownComment):
            open_ids = [c.get("id") for c in comments_mod.load_safe(art.path) if not c.get("resolved")]
            return (f"{action} {cid}: unknown comment {cid!r}; open comments: "
                    f"{', '.join(str(i) for i in open_ids) or 'none'}")
        return f"{action} {cid}: {exc}"

    for item in args.get("reply") or []:
        if not isinstance(item, dict) or not item.get("comment_id") or not isinstance(item.get("text"), str):
            out["errors"].append("each reply needs comment_id and text")
            continue
        try:
            comments_mod.update(art.path, str(item["comment_id"]), reply=item["text"], author=REPLY_AUTHOR)
            out["replied"].append(item["comment_id"])
        except Exception as exc:
            out["errors"].append(comment_error("reply", item["comment_id"], exc))
    for item in args.get("resolve") or []:
        if not isinstance(item, dict) or not item.get("comment_id"):
            out["errors"].append("each resolve item needs comment_id")
            continue
        try:
            comments_mod.update(art.path, str(item["comment_id"]), resolved=True,
                                resolved_note=str(item.get("note") or ""))
            out["resolved"].append(item["comment_id"])
        except Exception as exc:
            out["errors"].append(comment_error("resolve", item["comment_id"], exc))
    if args.get("snapshot_label") is not None and args.get("snapshot_label") is not False:
        label = args["snapshot_label"] if isinstance(args["snapshot_label"], str) else ""
        out["version"] = store.snapshot(art.id, label)["n"]
    if args.get("ack") is True:
        acked = stall_mod.ack(art.id)
        out["acked"] = bool(acked)
        if not acked:
            out["ack_note"] = "no verdict round is waiting for a new version: nothing to acknowledge"
    art = store.get(art.id)
    out["status"] = art.status
    out["open_comments"] = comments_mod.counts(art.path)["open"] if not art.missing else 0
    if out["errors"]:
        out["partial"] = True  # some items failed; the rest (status, snapshot) was applied
    else:
        out.pop("errors")
    return out


def _share(args: dict) -> dict[str, Any]:
    if not args.get("id"):
        raise ValueError("id is required")
    art = get_artifact(args["id"])
    res = links.share(art.id, send=False, screen=args.get("screen") or None,
                      viewport=args.get("viewport") or "desktop")
    return {
        "url": res["url"], "tailnet_url": res["tailnet_url"], "image_path": res["image_path"],
        "hint": (f"To attach the image on messaging platforms (Telegram, Discord...), put "
                 f"MEDIA:{res['image_path']} on its own line in your reply, outside code blocks. "
                 "Include the URL as plain text. In the TUI the image already shows inline."),
    }


artifacts_list = _safe(_list)
artifacts_register = _safe(_register)
artifacts_feedback = _safe(_feedback)
artifacts_update = _safe(_update)
artifacts_share = _safe(_share)

_STATUS_ENUM = list(store.STATUSES)

SCHEMAS: dict[str, dict[str, Any]] = {
    "artifacts_list": {
        "name": "artifacts_list",
        "description": ("List the registered artifacts (clickable HTML mockups reviewed before coding) with "
                        "their id, status, decision progress, open comments and viewer URL."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string", "description": "Only this project"},
            "status": {"type": "string", "enum": _STATUS_ENUM, "description": "Only this status"},
        }, "required": []},
    },
    "artifacts_register": {
        "name": "artifacts_register",
        "description": ("Register a folder of HTML screens as an artifact so the owner can review it in the "
                        "viewer. Inside a kanban worker the card is linked automatically. Returns the id, the "
                        "viewer URL and lint warnings to fix. When it returns comment_body, post it on the "
                        "card yourself with kanban_comment (Hermes fences this process from kanban writes)."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Folder with the .html screens (absolute, or relative "
                                                      "to the session's working directory)"},
            "title": {"type": "string"},
            "project": {"type": "string"},
            "card": {"type": "string", "description": "Kanban card as BOARD:TASK"},
            "status": {"type": "string", "enum": _STATUS_ENUM},
        }, "required": ["path"]},
    },
    "artifacts_feedback": {
        "name": "artifacts_feedback",
        "description": ("Read what the reviewer decided on an artifact: status, review verdict and note, each "
                        "decision (chosen option, written answer) and the open pin comments with their "
                        "screen and position. Use it before changing the mockup or writing code. When "
                        "card_by_agent is true the review did not reach the linked card: post card_summary "
                        "there with kanban_comment."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string", "description": "Artifact id"},
        }, "required": ["id"]},
    },
    "artifacts_update": {
        "name": "artifacts_update",
        "description": ("Update an artifact after acting on feedback: set its status, reply to comments, "
                        "resolve comments with a note, save a version snapshot, and/or ack a stalled round."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "status": {"type": "string", "enum": _STATUS_ENUM},
            "resolve": {"type": "array", "items": {"type": "object", "properties": {
                "comment_id": {"type": "string"}, "note": {"type": "string"}}, "required": ["comment_id"]}},
            "reply": {"type": "array", "items": {"type": "object", "properties": {
                "comment_id": {"type": "string"}, "text": {"type": "string"}},
                "required": ["comment_id", "text"]}},
            "decision_replies": {"type": "array", "description": (
                "One per written answer (Write) of the reviewer, before moving to review again: what you did or "
                "why not. status: done | not_done | no_fit (does not fit this round) | explained (the answer was a doubt: "
                "explain it in text and ask again as a new, clearer block); screens: files it touched."),
                "items": {"type": "object", "properties": {
                    "key": {"type": "string"}, "status": {"type": "string", "enum": ["done", "not_done", "no_fit", "explained"]},
                    "text": {"type": "string"}, "screens": {"type": "array", "items": {"type": "string"}}},
                    "required": ["key", "status", "text"]}},
            "snapshot_label": {"type": "string", "description": "Save a version with this label"},
            "ack": {"type": "boolean", "description": (
                "Silence the «stalled» notice of the current verdict round (sent when no new version follows a "
                "verdict in time). Use it when the round needs no new version, e.g. after «approved».")},
        }, "required": ["id"]},
    },
    "artifacts_share": {
        "name": "artifacts_share",
        "description": ("Take a screenshot of an artifact (the whole flow by default, or one screen) and return "
                        "its image_path plus the viewer URLs. On messaging platforms put "
                        "MEDIA:<image_path> in the reply to attach the image."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
            "screen": {"type": "string", "description": "Screen key (file name) instead of the overview"},
            "viewport": {"type": "string", "enum": ["desktop", "mobile"]},
        }, "required": ["id"]},
    },
}

HANDLERS: dict[str, Callable[..., str]] = {
    "artifacts_list": artifacts_list,
    "artifacts_register": artifacts_register,
    "artifacts_feedback": artifacts_feedback,
    "artifacts_update": artifacts_update,
    "artifacts_share": artifacts_share,
}

# =========================================================================== slash command

SLASH_HELP = ("/artifacts            list artifacts with their viewer links\n"
              "/artifacts <id>       one artifact: status, decisions, open comments\n"
              "/artifacts share <id> screenshot + link (MEDIA: line attaches the image)")


# Every piece of agent- or reviewer-written text below goes through links.outbound_text (one line, no MEDIA:
# tag, no [[directive]]): the gateway delivers this reply, and MEDIA:/path in it would attach that file.
_t = links.outbound_text


def _slash_list() -> str:
    items = list_items()
    if not items:
        return f"No artifacts yet. Register a folder of mockups with `{links.command_hint('register')}`."
    lines = [f"Artifacts ({len(items)})"]
    for i in items:
        dec = i["decisions"]
        bits = [_t(i["status"])]
        if dec["total"]:
            bits.append(f"{dec['answered']}/{dec['total']} decided")
        if i["comments"]["open"]:
            bits.append(f"{i['comments']['open']} open")
        lines.append(f"- {_t(i['title'])} ({_t(i['id'])}) · {' · '.join(bits)}")
        lines.append(f"  {i['url']}")
    if links.running() is None:
        lines.append(f"The viewer is not running; `/artifacts <id>` or `{links.command_hint('start')}` starts it.")
    return "\n".join(lines)


def _slash_one(artifact_id: str) -> str:
    fb = feedback(artifact_id)
    with_viewer(fb, fb["id"])
    lines = [f"{_t(fb['title'])} ({_t(fb['id'])}) · {_t(fb['status'])}"]
    review = fb.get("review")
    if review:
        lines.append(f"Review: {_t(review.get('verdict'))}" + (f" — {_t(review['note'])}" if review.get("note") else ""))
    dec = fb["decisions"]
    if dec["total"]:
        lines.append(f"Decisions {dec['answered']}/{dec['total']}")
        for b in dec["items"]:
            chosen = "; ".join(f"{o['label']}: {o['text']}" if o["label"] and o["text"] else (o["label"] or o["text"])
                               for o in b["chosen"])
            answer = chosen or b["answer"] or "no answer"
            if chosen and b["answer"]:
                answer += f" — {b['answer']}"
            lines.append(f"- {_t(b['key'])}. {_t(b['title'])}: {_t(answer)}")
    if fb["open_comments"]:
        lines.append(f"Open comments ({len(fb['open_comments'])})")
        for c in fb["open_comments"]:
            lines.append(f"- {_t(c['id'])} · {_t(c['screen'])} · {_t(c['text'])}")
    lines.append(fb["url"])
    if fb.get("tailnet_url"):
        lines.append(fb["tailnet_url"])
    if fb.get("viewer_error"):
        lines.append(f"The viewer could not start: {_t(fb['viewer_error'])}")
    return "\n".join(lines)


def _slash_share(artifact_id: str) -> str:
    art = get_artifact(artifact_id)
    res = links.share(art.id, send=False)
    return res["message"]


def slash_command(raw_args: str = "", **_kwargs: Any) -> str:
    """``/artifacts [list | <id> | share <id>]`` — always returns text, never raises."""
    try:
        parts = shlex.split(raw_args or "")
    except ValueError:
        parts = (raw_args or "").split()
    try:
        if not parts or parts[0] in ("list", "ls"):
            return _slash_list()
        if parts[0] in ("help", "-h", "--help"):
            return SLASH_HELP
        if parts[0] == "share":
            if len(parts) < 2:
                return "Usage: /artifacts share <id>"
            return _slash_share(parts[1])
        return _slash_one(parts[0])
    except UnknownArtifact as exc:
        return str(exc).capitalize()
    except Exception as exc:
        return f"artifacts: {exc}"
