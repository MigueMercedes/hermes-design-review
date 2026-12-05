"""Live comments: ``hermes artifacts watch`` blocks until the reviewer pins a new comment.

Polls ``comments.json`` (the same store the viewer writes). Each invocation remembers how far it
read in two places: a ``seen`` stamp on every comment it handed over (the viewer shows "read by the
agent") and a cursor in ``<inbox>/watch.json`` (highest comment number already considered), so a
loop of ``watch`` calls never repeats a comment and never misses one that arrived between calls.
"""

from __future__ import annotations

import html as _html
import re
import time
from pathlib import Path
from typing import Any

from . import comments as comments_mod
from . import flow, paths, store

GROUP_WINDOW = 3.0  # seconds: comments that land within it come out together
SNIPPET = 360  # chars of HTML kept around the element


def _cursor_file(artifact_id: str, data) -> Path:
    return paths.inbox_dir(artifact_id, data) / "watch.json"


def _read_cursor(artifact_id: str, data) -> int | None:
    try:
        raw = paths.read_json(_cursor_file(artifact_id, data), None)
    except (paths.JSONFileError, OSError):
        return None
    if isinstance(raw, dict) and isinstance(raw.get("cursor"), int) and not isinstance(raw["cursor"], bool):
        return raw["cursor"]
    return None


def _write_cursor(artifact_id: str, data, cursor: int) -> None:
    f = _cursor_file(artifact_id, data)
    f.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write_json(f, {"cursor": cursor, "at": comments_mod.now_iso()})


def _num(c: dict) -> int:
    return comments_mod._num(c.get("id"))


def _pending(items: list[dict], cursor: int, include_existing: bool) -> list[dict]:
    out = []
    for c in items:
        if c.get("resolved") or c.get("seen"):
            continue
        if _num(c) > cursor or include_existing:
            out.append(c)
    return out


def snippet(page: Path, target: dict | None) -> str:
    """A short slice of the screen's HTML around the element the pin sits on ('' when unknown)."""
    try:
        src = page.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    target = target or {}
    spots = []
    sel = str(target.get("selector") or "")
    m = re.search(r"#([A-Za-z_][\w-]*)", sel.split(">")[-1] if ">" in sel else sel)
    if m:
        spots.append(re.compile(r"""id\s*=\s*["']%s["']""" % re.escape(m.group(1))))
    text = " ".join(str(target.get("text") or "").split())
    if text:
        spots.append(re.compile(r"\s+".join(re.escape(w) for w in text[:60].split())))
        spots.append(re.compile(r"\s+".join(re.escape(w) for w in _html.escape(text[:60]).split())))
    for rx in spots:
        hit = rx.search(src)
        if hit:
            start = src.rfind("<", 0, hit.start())
            start = max(0, (start if start >= 0 else hit.start()) - 60)
            cut = src[start:start + SNIPPET]
            lt = cut.find("<")
            return (cut[lt:] if 0 <= lt < 70 else cut).strip()
    return ""


def context(artifact_id: str, c: dict, data=None) -> dict[str, Any]:
    """Everything needed to act on one comment without asking."""
    art = store.get(artifact_id, data)
    screens = {s["key"]: s for s in art.describe()["screens"]}
    key = c.get("screen") or ""
    s = screens.get(key) or {}
    page = (art.path / flow._file_of(key)).resolve() if key else None
    versions = art.manifest.get("versions") or []
    return {
        "id": c["id"], "text": c.get("text", ""), "author": c.get("author", ""), "created": c.get("created"),
        "screen": {"key": key, "title": s.get("title", ""), "file": str(page) if page else ""},
        "viewport": c.get("viewport", "desktop"),
        "version": versions[-1].get("n") if versions and isinstance(versions[-1], dict) else None,
        "pin": {"x": c.get("x"), "y": c.get("y"), "pane": c.get("pane")},
        "element": c.get("target") or None,
        "html_context": snippet(page, c.get("target")) if page else "",
        "replies": c.get("replies") or [],
    }


def render(batch: dict) -> str:
    lines = [f"{len(batch['comments'])} new comment(s) on {batch['id']} — {batch['title']}", ""]
    for c in batch["comments"]:
        lines.append(f"[{c['id']}] {c['author'] or 'reviewer'} · {c['created'] or ''}")
        lines.append(f"  text:     {c['text']}")
        sc = c["screen"]
        lines.append(f"  screen:   {sc['key']} ({sc['title']}) · {c['viewport']} · artifact v{c['version'] or '-'}")
        lines.append(f"  file:     {sc['file']}")
        pin = c["pin"]
        lines.append(f"  pin:      x={pin['x']} (0..1 of width), y={pin['y']} px from page top")
        el = c["element"]
        if el:
            lines.append(f"  element:  {el.get('selector', '')}" + (f' "{el["text"]}"' if el.get("text") else ""))
        if c["html_context"]:
            lines.append("  html:")
            lines.extend("    " + ln for ln in c["html_context"].splitlines())
        lines.append("")
    lines.append(f"Resolve each one with: hermes artifacts resolve {batch['id']} <comment-id> -m \"what changed\"")
    return "\n".join(lines)


def watch(artifact_id: str, timeout: float = 0.0, *, data=None, poll: float = 0.5,
          window: float = GROUP_WINDOW, include_existing: bool = False) -> dict | None:
    """Block for new unresolved comments; ``None`` on timeout. Delivered comments are marked ``seen``."""
    art = store.get(artifact_id, data)
    if art.missing:
        raise store.NotFound(f"The folder of {artifact_id} is missing: {art.path}")
    deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
    items = comments_mod.load_safe(art.path)
    cursor = _read_cursor(art.id, data)
    if cursor is None:  # first run: whatever is already there is "existing"
        cursor = 0 if include_existing else max((_num(c) for c in items), default=0)
        if not include_existing:
            _write_cursor(art.id, data, cursor)  # a timed-out first run still pins the baseline
    first = True
    while True:
        items = comments_mod.load_safe(art.path)
        found = _pending(items, cursor, include_existing and first)
        if found:
            # Let a burst land together instead of waking the agent once per pin.
            if window > 0:
                time.sleep(window)
                items = comments_mod.load_safe(art.path)
                found = _pending(items, cursor, include_existing and first)
            if found:
                break
        first = False
        if deadline is None:
            time.sleep(poll)
        else:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            time.sleep(max(0.01, min(poll, left)))
    stamped = {c["id"]: c for c in comments_mod.mark_seen(art.path, [c["id"] for c in found], data)}
    _write_cursor(art.id, data, max([cursor] + [_num(c) for c in items]))
    from . import stall  # lazy: stall pulls in the delivery code, which watch otherwise never needs

    stall.mark_read(art.id, data)  # an agent is reading this round's feedback: the longer stall limit applies
    return {"id": art.id, "title": art.manifest.get("title") or art.id,
            "comments": [context(art.id, {**c, **({"seen": stamped[c["id"]]["seen"]} if c["id"] in stamped else {})},
                                 data) for c in found]}
