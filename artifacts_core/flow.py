"""Screen discovery, order and flow edges of an artifact folder (spec section 4).

``describe(dir, manifest)`` -> ``{"screens": [...], "edges": [...]}``; manifest values win.
Only the first 64 KB of each html file is read; broken HTML is tolerated.
"""

from __future__ import annotations

import html
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote

MAX_READ = 64 * 1024
VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})
KINDS = ("step", "variant", "reference")

NEXT_RE = re.compile(r"siguiente|\bnext\b|continuar|→", re.IGNORECASE)
BACK_RE = re.compile(r"anterior|\bback\b|\bprevious\b|volver|←", re.IGNORECASE)
STEP_OF_RE = re.compile(r"^(?:paso|step)\s+(\d+)\s+(?:de|of)\s+\d+", re.IGNORECASE)
STEP_VARIANT_RE = re.compile(r"^(?:paso|step)\s+(\d+)\s*[·:\-–—,]\s*\S", re.IGNORECASE)
STEP_ONLY_RE = re.compile(r"^(?:paso|step)\s+(\d+)\s*$", re.IGNORECASE)
VARIANT_RE = re.compile(r"^(?:variante|variant)\b", re.IGNORECASE)
TITLE_PREFIX_RE = re.compile(r"^\s*(?:paso|step)\s+\d+[a-z]?\s*[·:\-–—|]\s*", re.IGNORECASE)
FILE_PREFIX_RE = re.compile(r"^(\d+)([a-z]?)(?=[-_. ]|$)", re.IGNORECASE)
MOCK_RE = re.compile(r"""<[a-zA-Z][^>]*\bclass\s*=\s*["'][^"']*\bmock\b[^"']*["'][^>]*>""", re.IGNORECASE)
TAG_RE = re.compile(
    r"""<([a-zA-Z][a-zA-Z0-9]*)[^>]*\bclass\s*=\s*["'][^"']*\btag\b[^"']*["'][^>]*>(.*?)</\1\s*>""",
    re.IGNORECASE | re.DOTALL,
)
STRIP_TAGS_RE = re.compile(r"<[^>]*>")
SCRIPT_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
JS_STRING_RE = re.compile(r"""(['"`])([^'"`\n\\]{1,200})\1""")


def natural_key(name: str) -> list:
    """``2-x`` < ``10-x``, ``4-a`` < ``4b-a``."""
    parts = re.split(r"(\d+)", name.lower())
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts]


def humanize(stem: str) -> str:
    stem = FILE_PREFIX_RE.sub("", stem).lstrip("-_. ")
    words = re.sub(r"[-_]+", " ", stem).strip()
    return (words[:1].upper() + words[1:]) if words else stem


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(STRIP_TAGS_RE.sub(" ", s))).strip()


class _PageParser(HTMLParser):
    """Collects <title>, anchors (href + text) and iframe srcs in order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._title_done = False
        self.refs: list[tuple[str, str, str]] = []  # (tag, url, text)
        self._anchors: list[list] = []  # stack of [href, text_parts, attr_label]
        self.nexts: list[tuple[str, str]] = []  # (data-next target, label of that element), in order
        self._nx: list[list] = []  # open data-next elements: [tag, depth, text_parts, target, label]

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if self._nx and tag == self._nx[-1][0]:
            self._nx[-1][1] += 1
        if "data-next" in a and tag not in VOID_TAGS:
            self._nx.append([tag, 1, [], a["data-next"].strip(), a.get("aria-label") or a.get("title") or ""])
        if tag == "title" and not self._title_done:
            self._in_title = True
        elif tag == "a":
            if self._anchors:  # nested/unclosed anchor: close the previous one
                self._close_anchor()
            self._anchors.append([a.get("href", ""), [], a.get("aria-label") or a.get("title") or ""])
        elif tag == "iframe" and a.get("src"):
            self.refs.append(("iframe", a["src"], a.get("title", "")))

    def handle_startendtag(self, tag, attrs):
        if tag == "a":
            a = {k.lower(): (v or "") for k, v in attrs}
            self.refs.append(("a", a.get("href", ""), a.get("aria-label") or a.get("title") or ""))
        else:
            self.handle_starttag(tag, attrs)

    def _close_anchor(self):
        href, parts, label = self._anchors.pop()
        text = re.sub(r"\s+", " ", "".join(parts)).strip() or label
        self.refs.append(("a", href, text))

    def _close_next(self):
        _tag, _d, parts, target, label = self._nx.pop()
        text = re.sub(r"\s+", " ", "".join(parts)).strip() or label
        if target:
            self.nexts.append((target, text))

    def handle_endtag(self, tag):
        if self._nx and tag == self._nx[-1][0]:
            self._nx[-1][1] -= 1
            if self._nx[-1][1] <= 0:
                self._close_next()
        if tag == "title" and self._in_title:
            self._in_title = False
            self._title_done = True
        elif tag == "a" and self._anchors:
            self._close_anchor()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        for anchor in self._anchors:
            anchor[1].append(data)
        for nx in self._nx:
            nx[2].append(data)

    def close(self):
        try:
            super().close()
        except Exception:
            pass
        while self._anchors:
            self._close_anchor()
        while self._nx:
            self._close_next()


class PageInfo:
    def __init__(self, title: str, refs: list[tuple[str, str, str]], tag: str | None,
                 nexts: list[tuple[str, str]] | None = None):
        self.title = title
        self.refs = refs
        self.tag = tag
        self.nexts = nexts or []  # [(data-next target, element label)]


def read_head(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_READ)
    except OSError:
        return ""
    return raw.decode("utf-8", "replace")


def parse_page(text: str) -> PageInfo:
    p = _PageParser()
    try:
        p.feed(text)
    except Exception:
        pass
    p.close()
    title = re.sub(r"\s+", " ", p.title).strip()
    tag = None
    m = MOCK_RE.search(text)
    if m:
        t = TAG_RE.search(text, m.end(), min(len(text), m.end() + 4000))
        if t:
            tag = _clean_text(t.group(2)) or None
    return PageInfo(title, p.refs, tag, p.nexts)


def split_ref(url: str) -> tuple[str, str] | None:
    """A local reference to a top-level html file -> ``(file, suffix)`` (suffix = ?query#hash)."""
    url = (url or "").strip()
    if not url or "${" in url or "{{" in url or url.startswith(("#", "/", "\\")):
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        return None
    while url.startswith("./"):
        url = url[2:]
    cut = len(url)
    for ch in "?#":
        idx = url.find(ch)
        if idx != -1:
            cut = min(cut, idx)
    path, suffix = url[:cut], url[cut:]
    path = unquote(path)
    if not path or "/" in path or "\\" in path:
        return None
    if not path.lower().endswith((".html", ".htm")):
        return None
    return path, suffix


def _candidates(folder: Path) -> list[str]:
    out = []
    try:
        entries = list(os.scandir(folder))
        base = folder.resolve()
    except OSError:
        return out
    for e in entries:
        name = e.name
        if name.startswith((".", "_")) or name.lower() == "index.html":
            continue
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            continue  # not valid UTF-8: it could not be sent as JSON or served
        if not name.lower().endswith((".html", ".htm")):
            continue
        try:
            if not e.is_file():
                continue
            if e.is_symlink() and not Path(e.path).resolve().is_relative_to(base):
                continue  # the server would refuse it anyway
            out.append(name)
        except OSError:
            continue
    return sorted(out, key=natural_key)


def _classify(file: str, tag: str | None) -> tuple[str | None, int | None, str | None, bool]:
    """-> (kind, step, label, counted); kind None = unnumbered.

    A numeric filename prefix (``3-x``, ``4b-x``, ``06-x``) decides ``step`` and ``label``
    (``3``, ``4b``, ``6``). The mock-bar tag decides ``kind`` (step or variant) and gives the
    number only when the file has no prefix. ``V`` is left for a variant with no number at all.
    ``counted`` is True when the number came from a prefix or a "Step N of M" tag.
    """
    stem = file.rsplit(".", 1)[0]
    fm = FILE_PREFIX_RE.match(stem)
    file_step = int(fm.group(1)) if fm else None
    file_label = (str(file_step) + fm.group(2).lower()) if fm else None
    tag_kind = tag_step = None
    tag_counted = False
    if tag:
        m = STEP_OF_RE.match(tag) or STEP_ONLY_RE.match(tag)
        if m:
            tag_kind, tag_step, tag_counted = "step", int(m.group(1)), STEP_OF_RE.match(tag) is not None
        else:
            m = STEP_VARIANT_RE.match(tag)
            if m:
                tag_kind, tag_step = "variant", int(m.group(1))
            elif VARIANT_RE.match(tag):
                tag_kind = "variant"
    if fm:
        kind = tag_kind or ("variant" if fm.group(2) else "step")
        return kind, file_step, file_label, True
    if tag_kind:
        label = str(tag_step) if tag_step is not None else "V"
        return tag_kind, tag_step, label, tag_counted
    return None, None, None, False


def _discover(folder: Path) -> list[str]:
    candidates = _candidates(folder)
    index = folder / "index.html"
    if not index.is_file():
        return candidates
    info = parse_page(read_head(index))
    keys: list[str] = []
    used_files: set[str] = set()
    existing = set(candidates)
    for _tag, url, _text in info.refs:
        ref = split_ref(url)
        if not ref:
            continue
        file, suffix = ref
        if file not in existing:
            continue
        key = file + suffix
        if key not in keys:
            keys.append(key)
        used_files.add(file)
    if not keys:
        # an index that builds its cards in JS (``const screens = [['pide-acceso', ...], ...]``):
        # the order in which screen names first appear as string literals in its scripts
        by_stem = {c.rsplit(".", 1)[0]: c for c in candidates}
        for script in SCRIPT_RE.findall(read_head(index)):
            for _q, lit in JS_STRING_RE.findall(script):
                lit = lit.strip()
                while lit.startswith("./"):
                    lit = lit[2:]
                file = lit if lit in existing else by_stem.get(lit)
                if file and file not in used_files:
                    keys.append(file)
                    used_files.add(file)
    keys.extend(c for c in candidates if c not in used_files)
    return keys


def _file_of(key: str) -> str:
    return re.split(r"[?#]", key, maxsplit=1)[0]


NOTES_MAX = 40
NOTE_TEXT_MAX = 600
NOTE_TAG_MAX = 24
NOTE_ID_MAX = 40


def normalize_notes(raw: Any) -> tuple[list[dict[str, str]], list[str]]:
    """``notes`` of a screen: ``[{tag, id, text}]`` (or plain strings) -> clean list + problems found.

    Invalid entries are dropped from the list and reported, so the viewer never gets junk.
    """
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [f"notes must be a list, got {type(raw).__name__}"]
    out: list[dict[str, str]] = []
    problems: list[str] = []
    if len(raw) > NOTES_MAX:
        problems.append(f"too many notes ({len(raw)} > {NOTES_MAX})")
    for i, n in enumerate(raw[:NOTES_MAX]):
        if isinstance(n, str):
            n = {"text": n}
        if not isinstance(n, dict):
            problems.append(f"notes[{i}] must be an object or a string")
            continue
        item = {}
        for k, limit in (("tag", NOTE_TAG_MAX), ("id", NOTE_ID_MAX), ("text", NOTE_TEXT_MAX)):
            v = n.get(k)
            if v is None:
                item[k] = ""
            elif not isinstance(v, str):
                problems.append(f"notes[{i}].{k} must be a string")
                item[k] = ""
            else:
                v = v.strip()
                if len(v) > limit:
                    problems.append(f"notes[{i}].{k} is too long ({len(v)} > {limit})")
                    v = v[:limit]
                item[k] = v
        if not item["text"]:
            problems.append(f"notes[{i}] has no text")
            continue
        out.append(item)
    return out, problems


def describe(artifact_dir: str | os.PathLike, manifest: dict[str, Any] | None = None) -> dict[str, list]:
    folder = Path(artifact_dir)
    manifest = manifest or {}
    pages: dict[str, PageInfo] = {}

    def page(file: str) -> PageInfo:
        if file not in pages:
            p = folder / file
            pages[file] = parse_page(read_head(p)) if p.is_file() else PageInfo("", [], None)
        return pages[file]

    inferred_keys = _discover(folder)
    manual = manifest.get("screens") if isinstance(manifest.get("screens"), list) else None
    keys = []
    if manual:
        for s in manual:
            k = s.get("key") if isinstance(s, dict) else s
            if isinstance(k, str) and k and k not in keys:
                keys.append(k)
    else:
        keys = inferred_keys

    screens: list[dict[str, Any]] = []
    for key in keys:
        file = _file_of(key)
        info = page(file)
        title = TITLE_PREFIX_RE.sub("", info.title).strip() or humanize(file.rsplit(".", 1)[0])
        kind, step, label, counted = _classify(file, info.tag)
        screens.append({"key": key, "title": title, "step": step, "kind": kind or "step",
                        "label": label, "compare_with": None, "_numbered": kind is not None,
                        "_counted": counted})

    # unnumbered steps continue the numbering in order
    last = 0
    for s in screens:
        if s["kind"] == "step" and not s["_numbered"]:
            s["step"] = last + 1
            s["label"] = str(s["step"])
        if s["kind"] == "step" and isinstance(s["step"], int):
            last = max(last, s["step"])

    if manual:
        by_key = {s["key"]: s for s in screens}
        for m in manual:
            if isinstance(m, dict) and m.get("key") in by_key:
                target = by_key[m["key"]]
                for k, v in m.items():
                    if k == "key" or k.startswith("_"):
                        continue
                    if v is not None or k == "compare_with":
                        target[k] = v
                if "notes" in target:
                    target["notes"] = normalize_notes(target["notes"])[0]
                if target.get("kind") not in KINDS:
                    target["kind"] = "step"
                if not target.get("label"):
                    target["label"] = str(target["step"]) if target.get("step") is not None else "V"
    counted = any(s.get("_counted") for s in screens)
    for s in screens:
        s.pop("_numbered", None)
        s.pop("_counted", None)

    mark_next(screens, page)
    if isinstance(manifest.get("edges"), list):
        edges = [
            {"from": e["from"], "to": e["to"], "kind": e.get("kind") or "next"}
            for e in manifest["edges"]
            if isinstance(e, dict) and isinstance(e.get("from"), str) and isinstance(e.get("to"), str)
        ]
    else:
        edges = infer_edges(screens, page, chain=counted)
    return {"screens": screens, "edges": edges}


def _resolver(screens: list[dict[str, Any]]):
    """A function mapping a link/data-next url to the key of the screen it opens (or None)."""
    keys = [s["key"] for s in screens]
    key_set = set(keys)
    first_by_file: dict[str, str] = {}
    for k in keys:
        first_by_file.setdefault(_file_of(k), k)

    def resolve(url: str) -> str | None:
        ref = split_ref(url)
        if not ref:
            return None
        file, suffix = ref
        if file.lower() == "index.html":
            return None
        if file + suffix in key_set:
            return file + suffix
        if file in key_set:
            return file
        return first_by_file.get(file)

    return resolve


def mark_next(screens: list[dict[str, Any]], page) -> None:
    """Fill ``next_to``/``next_label`` (from a ``data-next`` element) and the reverse ``prev_to``/``prev_label``."""
    resolve = _resolver(screens)
    for s in screens:
        s["next_to"] = s["next_label"] = s["prev_to"] = s["prev_label"] = None
    by_key = {s["key"]: s for s in screens}
    for s in screens:
        for target, label in page(_file_of(s["key"])).nexts:
            t = resolve(target)
            if t and t != s["key"]:
                s["next_to"], s["next_label"] = t, label or None
                break
    for s in screens:
        t = by_key.get(s["next_to"]) if s["next_to"] else None
        if t is not None and not t["prev_to"]:
            t["prev_to"], t["prev_label"] = s["key"], s["next_label"]


def infer_edges(screens: list[dict[str, Any]], page, chain: bool = True) -> list[dict[str, str]]:
    """Edges from the screens' links. With no "next" link anywhere the steps are chained in
    order, but only when ``chain`` (some screen is numbered by its file name or a "Step N of M"
    tag): screens with no numbering at all may be alternatives, not a sequence."""
    resolve = _resolver(screens)

    priority = {"next": 3, "variant": 2, "link": 1}
    found: dict[tuple[str, str], str] = {}
    order: list[tuple[str, str]] = []
    backs: list[tuple[str, str]] = []  # (screen, back target)

    def put(a: str, b: str, kind: str) -> None:
        cur = found.get((a, b))
        if cur is None:
            order.append((a, b))
            found[(a, b)] = kind
        elif priority[kind] > priority[cur]:
            found[(a, b)] = kind

    declared: set[str] = set()  # screens that name their next step with data-next
    for s in screens:
        src = s["key"]
        if s.get("next_to"):
            declared.add(src)
            put(src, s["next_to"], "next")
        for tag, url, text in page(_file_of(src)).refs:
            if tag != "a":
                continue
            target = resolve(url)
            if target is None or target == src:
                continue
            if NEXT_RE.search(text) and "←" not in text:
                put(src, target, "next")
            elif BACK_RE.search(text):
                backs.append((src, target))
            else:
                put(src, target, "link")

    kind_of = {s["key"]: s["kind"] for s in screens}
    for src, target in backs:
        if kind_of.get(src) != "variant":
            continue
        if any(b == src for (_a, b) in found):
            continue
        put(target, src, "variant")

    plain_next = any(k == "next" and (a not in declared) for (a, _b), k in found.items())
    if chain and not plain_next:
        steps = [s["key"] for s in screens if s["kind"] == "step"]
        for a, b in zip(steps, steps[1:]):
            if a not in declared:
                put(a, b, "next")

    return [{"from": a, "to": b, "kind": found[(a, b)]} for (a, b) in order]
