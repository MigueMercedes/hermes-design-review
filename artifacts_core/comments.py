"""Pin comments stored in ``<artifact>/comments.json``.

File shape: ``{"schema":1,"next":4,"comments":[...]}``. Ids are ``c<N>``, increasing and never
reused (``next`` survives deletions). Every read-modify-write runs under a lock kept in the data
dir, and the file is replaced atomically.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from pathlib import Path
from typing import Any

from . import paths

FILE_NAME = "comments.json"
VIEWPORTS = ("desktop", "mobile")
MAX_TEXT = 10_000


class CommentsError(ValueError):
    pass


class UnknownComment(CommentsError, KeyError):
    pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _file(artifact_dir: str | os.PathLike) -> Path:
    return Path(artifact_dir) / FILE_NAME


def _num(cid: Any) -> int:
    m = re.fullmatch(r"c(\d+)", str(cid or ""))
    return int(m.group(1)) if m else 0


def _normalize(c: dict[str, Any]) -> dict[str, Any]:
    out = dict(c)
    out.setdefault("id", "")
    out.setdefault("screen", "")
    out.setdefault("viewport", "desktop")
    out.setdefault("x", 0)
    out.setdefault("y", 0)
    out.setdefault("text", "")
    out.setdefault("author", "")
    out.setdefault("created", "")
    out["resolved"] = bool(out.get("resolved", False))
    out.setdefault("resolved_note", "")
    out.setdefault("version", None)
    replies = out.get("replies")
    out["replies"] = [r for r in replies if isinstance(r, dict)] if isinstance(replies, list) else []
    return out


def _read_raw(artifact_dir: str | os.PathLike) -> dict[str, Any]:
    raw = paths.read_json(_file(artifact_dir), None)  # JSONFileError when corrupt
    if raw is None:
        return {"schema": 1, "next": 1, "comments": []}
    if isinstance(raw, list):  # tolerate a bare list written by hand
        raw = {"schema": 1, "comments": raw}
    if not isinstance(raw, dict):
        raise paths.JSONFileError(f"{_file(artifact_dir)}: not an object")
    items = [_normalize(c) for c in raw.get("comments", []) if isinstance(c, dict)]
    highest = max((_num(c.get("id")) for c in items), default=0)
    nxt = raw.get("next") if isinstance(raw.get("next"), int) else 1
    raw["comments"] = items
    raw["next"] = max(nxt, highest + 1)
    raw.setdefault("schema", 1)
    return raw


def load(artifact_dir: str | os.PathLike) -> list[dict[str, Any]]:
    """All comments (empty list when the file is missing). Raises ``JSONFileError`` if corrupt."""
    return _read_raw(artifact_dir)["comments"]


def load_safe(artifact_dir: str | os.PathLike) -> list[dict[str, Any]]:
    try:
        return load(artifact_dir)
    except (paths.JSONFileError, OSError):
        return []


def counts(artifact_dir: str | os.PathLike) -> dict[str, int]:
    items = load_safe(artifact_dir)
    return {"total": len(items), "open": sum(1 for c in items if not c.get("resolved"))}


def _mutate(artifact_dir, fn, data):
    with paths.path_lock(_file(artifact_dir), data):
        raw = _read_raw(artifact_dir)
        result = fn(raw)
        paths.atomic_write_json(_file(artifact_dir), raw)
        return result, raw["comments"]


def _valid_unicode(value: str, name: str) -> str:
    """Refuse lone surrogates (a JS string cut inside an emoji): they cannot be written as UTF-8."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise CommentsError(f"{name} must be valid Unicode (no lone surrogates)") from None
    return value


def _clean_text(text: Any, *, allow_empty: bool = False) -> str:
    if not isinstance(text, str):
        raise CommentsError("text must be a string")
    text = _valid_unicode(text, "text").strip()
    if not text and not allow_empty:
        raise CommentsError("text is empty")
    if len(text) > MAX_TEXT:
        raise CommentsError(f"text is longer than {MAX_TEXT} characters")
    return text


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommentsError(f"{name} must be a number")
    if value != value or value in (float("inf"), float("-inf")):
        raise CommentsError(f"{name} must be finite")
    return value


def _clean_target(target: Any) -> dict[str, str] | None:
    """Keep only short string fields of the element a pin sits on; anything else is dropped."""
    if not isinstance(target, dict):
        return None
    out = {}
    for key, limit in (("selector", 300), ("tag", 40), ("text", 200)):
        v = target.get(key)
        if isinstance(v, str) and v.strip():
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                continue
            out[key] = v.strip()[:limit]
    return out or None


def mark_seen(artifact_dir: str | os.PathLike, ids: list[str],
              data: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    """Stamp ``seen`` (ISO time the agent received it) on comments that do not have it yet."""
    wanted = set(ids)

    def fn(raw):
        done = []
        for c in raw["comments"]:
            if c["id"] in wanted and not c.get("seen"):
                c["seen"] = now_iso()
                done.append(c)
        return done

    if not wanted:
        return []
    return _mutate(artifact_dir, fn, data)[0]


def add(
    artifact_dir: str | os.PathLike,
    *,
    screen: str,
    viewport: str = "desktop",
    x: float = 0.0,
    y: float = 0.0,
    text: str,
    author: str = "",
    version: int | None = None,
    pane: bool | None = None,
    target: dict[str, Any] | None = None,
    data: str | os.PathLike | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Create a comment; returns ``(comment, all_comments)``.

    ``pane`` (the point was inside a pane that scrolls on its own) and ``target`` (the DOM element under
    the pin: ``selector``, ``tag``, ``text``) are optional extras the viewer records.
    """
    if not isinstance(screen, str) or not screen.strip():
        raise CommentsError("screen is required")
    if viewport not in VIEWPORTS:
        raise CommentsError("viewport must be 'desktop' or 'mobile'")
    x = min(1.0, max(0.0, float(_number(x, "x"))))
    y = max(0.0, float(_number(y, "y")))
    text = _clean_text(text)
    _valid_unicode(screen, "screen")
    author = _valid_unicode(str(author or ""), "author")
    clean_target = _clean_target(target)

    def fn(raw):
        cid = f"c{raw['next']}"
        raw["next"] += 1
        c = _normalize({
            "id": cid, "screen": screen.strip(), "viewport": viewport, "x": x, "y": y,
            "text": text, "author": author or "", "created": now_iso(), "resolved": False,
            "resolved_note": "", "version": version, "replies": [],
        })
        if isinstance(pane, bool):
            c["pane"] = pane
        if clean_target:
            c["target"] = clean_target
        raw["comments"].append(c)
        return c

    return _mutate(artifact_dir, fn, data)


def update(
    artifact_dir: str | os.PathLike,
    cid: str,
    *,
    text: str | None = None,
    resolved: bool | None = None,
    resolved_note: str | None = None,
    reply: str | None = None,
    author: str = "",
    data: str | os.PathLike | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Edit text, resolve/reopen, set the resolve note and/or append a reply."""
    if text is not None:
        text = _clean_text(text)
    if resolved is not None and not isinstance(resolved, bool):
        raise CommentsError("resolved must be true or false")
    if resolved_note is not None:
        resolved_note = _clean_text(resolved_note, allow_empty=True)
    if reply is not None:
        reply = _clean_text(reply)
    author = _valid_unicode(str(author or ""), "author")

    def fn(raw):
        for c in raw["comments"]:
            if c["id"] == cid:
                if text is not None:
                    c["text"] = text
                    c["edited"] = now_iso()
                if resolved is not None:
                    c["resolved"] = resolved
                    if resolved:
                        c["resolved_at"] = now_iso()
                    else:
                        c.pop("resolved_at", None)
                if resolved_note is not None:
                    c["resolved_note"] = resolved_note
                if reply is not None:
                    c["replies"].append({"author": author or "", "text": reply, "at": now_iso()})
                return c
        raise UnknownComment(cid)

    return _mutate(artifact_dir, fn, data)


def delete(artifact_dir: str | os.PathLike, cid: str,
           data: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    def fn(raw):
        before = len(raw["comments"])
        raw["comments"] = [c for c in raw["comments"] if c["id"] != cid]
        if len(raw["comments"]) == before:
            raise UnknownComment(cid)

    return _mutate(artifact_dir, fn, data)[1]
