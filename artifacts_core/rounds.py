"""Decision rounds and the agent's replies to written answers.

A *round* closes when the reviewer presses «revise»: every decision answered by then moves to the
history (``manifest["rounds"]``) and the panel only asks the ones still open. Each written answer
(**Write**) of a closed round needs a reply from the agent (``manifest["decision_replies"]``):
``done`` (what changed), ``not_done`` (why not), ``no_fit`` (does not fit this round) or ``explained`` (the
answer was a doubt: the reply explains it and the question comes back, clearer, as a new block). A reply
also lists the screens it touched, so the next version can say what changed and why.

Nothing here edits ``decisions.md``: the file keeps the answers, the manifest keeps the rounds.
"""

from __future__ import annotations

from typing import Any

REPLY_STATUSES = ("done", "not_done", "no_fit", "explained")


class RoundsError(ValueError):
    pass


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def closed_rounds(manifest: dict | None) -> list[dict]:
    return [r for r in _list((manifest or {}).get("rounds")) if isinstance(r, dict) and r.get("keys")]


def closed_map(manifest: dict | None) -> dict[str, int]:
    """Decision key → number of the round that closed it."""
    out: dict[str, int] = {}
    for r in closed_rounds(manifest):
        for k in r.get("keys") or []:
            out.setdefault(str(k), int(r.get("n") or 0))
    return out


def current_round(manifest: dict | None) -> int:
    return len(closed_rounds(manifest)) + 1


def replies(manifest: dict | None) -> list[dict]:
    return [r for r in _list((manifest or {}).get("decision_replies")) if isinstance(r, dict)]


def close_round(manifest: dict, doc) -> dict | None:
    """Move the decisions answered so far into a new closed round (in place on ``manifest``).

    ``doc`` is a parsed decisions file (``decisions.Doc``). Returns the round, or None when there is
    nothing new to close.
    """
    already = closed_map(manifest)
    keys, writes = [], []
    for b in doc.blocks:
        if not b.answerable or not b.answered or b.key in already:
            continue
        keys.append(b.key)
        if (b.text or "").strip():
            writes.append(b.key)
    if not keys:
        return None
    rnd = {"n": current_round(manifest), "keys": keys, "writes": writes}
    manifest["rounds"] = _list(manifest.get("rounds")) + [rnd]
    return rnd


def needs_reply(manifest: dict | None) -> list[str]:
    """Written answers of closed rounds that the agent has not answered yet."""
    done = {(str(r.get("key")), int(r.get("round") or 0)) for r in replies(manifest)}
    out: list[str] = []
    for r in closed_rounds(manifest):
        for k in r.get("writes") or []:
            if (str(k), int(r.get("n") or 0)) not in done:
                out.append(str(k))
    return out


def add_reply(manifest: dict, key: str, status: str, text: str, screens: list[str] | None = None,
              at: str = "") -> dict:
    """Record the agent's reply to the written answer of ``key`` (in place on ``manifest``)."""
    if status not in REPLY_STATUSES:
        raise RoundsError(f"status must be one of {', '.join(REPLY_STATUSES)}")
    text = str(text or "").strip()
    if not text:
        raise RoundsError("the reply needs a text: what changed, or why it was not done")
    rnd = None
    for r in closed_rounds(manifest):
        if key in (r.get("keys") or []):
            rnd = int(r.get("n") or 0)
    if rnd is None:
        raise RoundsError(f"{key} is not in a closed round: the reviewer has not sent an answer for it yet")
    clean_screens = sorted({str(s).strip() for s in (screens or []) if str(s).strip()})
    entry = {"key": key, "round": rnd, "status": status, "text": text, "screens": clean_screens, "at": at}
    kept = [r for r in replies(manifest) if not (r.get("key") == key and int(r.get("round") or 0) == rnd)]
    manifest["decision_replies"] = kept + [entry]
    return entry


def annotate(dec: dict, manifest: dict | None, *, scope_open: bool = True) -> dict:
    """Add rounds to a decisions JSON (``Doc.to_json()``), in place.

    Every item gets ``round`` (the closed round it belongs to, or None while open) and ``replies``.
    With ``scope_open`` the counters ``total``/``answered`` only count the open decisions, which is
    what the panel, the gallery and the «unanswered» warning must show.
    """
    cmap = closed_map(manifest)
    by_key: dict[str, list[dict]] = {}
    for r in replies(manifest):
        by_key.setdefault(str(r.get("key")), []).append(r)
    items = dec.get("items") or []
    for it in items:
        rn = cmap.get(str(it.get("key")))
        it["round"] = rn
        it["replies"] = by_key.get(str(it.get("key")), [])
    cur = current_round(manifest)
    answerable = [i for i in items if i.get("options") or i.get("has_text")]
    open_items = [i for i in answerable if i["round"] is None]
    dec["round"] = cur
    dec["rounds"] = [{"n": int(r.get("n") or 0), "keys": list(r.get("keys") or [])} for r in closed_rounds(manifest)]
    dec["all_total"] = len(answerable)
    dec["open_total"] = len(open_items)
    dec["open_answered"] = sum(1 for i in open_items if i.get("answered"))
    dec["needs_reply"] = needs_reply(manifest)
    if scope_open:
        dec["total"] = dec["open_total"]
        dec["answered"] = dec["open_answered"]
    return dec


def _answer_text(b) -> str:
    """The reviewer's answer to a parsed decision block, on one line."""
    parts = []
    for o in b.options:
        if o.checked:
            parts.append(f"{o.label}: {o.text}" if o.label and o.text else (o.label or o.text))
    if (b.text or "").strip():
        parts.append(" ".join(b.text.split()))
    return "; ".join(p for p in parts if p) or "-"


def resolved_entries(doc, manifest: dict | None) -> list[dict]:
    """Decisions of closed rounds, in file order, with the answer and what the agent did about it.

    ``version`` is the version that applied them (None while still to be applied); ``status``/``text``
    come from the agent's reply when there is one.
    """
    cmap = closed_map(manifest)
    rnds = {int(r.get("n") or 0): r for r in closed_rounds(manifest)}
    out = []
    for b in getattr(doc, "blocks", []):
        n = cmap.get(b.key)
        if n is None:
            continue
        rep = [r for r in replies(manifest) if r.get("key") == b.key and int(r.get("round") or 0) == n]
        rep = rep[-1] if rep else {}
        out.append({"key": b.key, "title": b.title, "round": n, "answer": _answer_text(b),
                    "status": rep.get("status") or "", "text": rep.get("text") or "",
                    "version": rep.get("version") or rnds[n].get("applied")})
    return out


def stamp_closed(manifest: dict, version: int) -> None:
    """Remember the version that was saved when each round was closed (the work comes after it)."""
    for r in closed_rounds(manifest):
        r.setdefault("closed_in", version)


def changes_for(files_changed: list[dict], manifest: dict, version: int, doc=None) -> dict:
    """The «what changed» record of a new version: screens touched (with the decisions that caused
    them), the pending agent replies (stamped with ``version``) and the decisions this version
    resolved (closed rounds not applied yet; they leave the panel for good)."""
    pending = [r for r in replies(manifest) if not r.get("version")]
    screens = []
    for f in files_changed:
        because = [{"key": r["key"], "status": r["status"]} for r in pending
                   if f["file"] in (r.get("screens") or [])]
        screens.append({**f, "because": because})
    out = {"screens": screens,
           "replies": [{"key": r["key"], "status": r["status"], "text": r["text"],
                        "screens": r.get("screens") or []} for r in pending]}
    for r in pending:
        r["version"] = version
    fresh = {int(r.get("n") or 0) for r in closed_rounds(manifest)
             if not r.get("applied") and r.get("closed_in") and int(r["closed_in"]) < version}
    for r in closed_rounds(manifest):
        if int(r.get("n") or 0) in fresh:
            r["applied"] = version
    keys = {k for r in closed_rounds(manifest) if int(r.get("n") or 0) in fresh for k in r.get("keys") or []}
    if keys:
        titles = {b.key: b.title for b in getattr(doc, "blocks", [])}
        answers = {b.key: _answer_text(b) for b in getattr(doc, "blocks", [])}
        by = {r["key"]: r for r in pending}
        out["resolved"] = [{"key": k, "title": titles.get(k, ""), "answer": answers.get(k, ""),
                            "status": by.get(k, {}).get("status", ""), "text": by.get(k, {}).get("text", "")}
                           for k in sorted(keys, key=lambda x: list(titles).index(x) if x in titles else 0)]
    return out
