"""Parser and round-trip-safe writer for ``decisiones.md`` / ``decisions.md``.

Writer rule: parsing then applying zero changes returns the exact original text; an edit only
changes the characters inside one checkbox's brackets (plus, with ``exclusive``, the brackets of
the other checked boxes of that block) or the answer after ``Escribe:`` of one block. Newline
style, trailing newline, BOM and every other byte are preserved.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths

FILE_NAMES = ("decisiones.md", "decisions.md")

BLOCK_RE = re.compile(r"^#{2,4}\s+(?P<key>[A-Za-z]{1,3}\d+[a-z]?)\.\s+(?P<title>.+)$")
HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})(?:\s+|$)")
RULE_RE = re.compile(r"^-{3,}\s*$")
OPTION_RE = re.compile(r"^\s*(?:[-*]\s+)?\[(?P<mark>[ xX]{0,2})\]\s*(?P<rest>.*)$")
FREE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?\*{0,2}(?P<word>Escribe|Write|Notas|Notes|Comentario|Comment)\s*:\*{0,2}"
    r"(?P<sp>\s?)(?P<text>.*)$"
)
LABEL_RE = re.compile(
    r"^\*{0,2}(?P<label>(?:Recomendaci[oó]n|Alternativa|Recommendation|Alternative|Opci[oó]n|Option)"
    r"(?:\s+[^\s:*]{1,12})?)\*{0,2}\s*:\s*\*{0,2}\s*(?P<text>.*)$",
    re.IGNORECASE,
)
BOLD_LABEL_RE = re.compile(r"^\*\*(?P<label>[^*:\n]{1,40}?)\s*:\s*\*\*\s*(?P<text>.*)$")
FENCE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})")

# A written answer's 2nd+ line that would parse as a checkbox, a free-text field or a code fence
# gets one extra backslash at that spot; the parser drops one when it reads the answer back.
# Lines that already carry backslashes there get one more, so every answer reads back exactly.
_ANSWER_ESCAPES = (
    re.compile(r"^(?P<pre>\s*(?:[-*]\s+)?)(?P<esc>\\*)(?P<post>\[[ xX]{0,2}\].*)$"),
    re.compile(r"^(?P<pre>\s*(?:[-*]\s+)?\*{0,2}(?:Escribe|Write|Notas|Notes|Comentario|Comment)\s*)"
               r"(?P<esc>\\*)(?P<post>:.*)$"),
    re.compile(r"^(?P<pre> {0,3})(?P<esc>\\*)(?P<post>(?:`{3,}|~{3,}).*)$"),
)
INTRO_QUOTE_RE = re.compile(r"^\s{0,3}>\s?", re.MULTILINE)
INTRO_RULE_RE = re.compile(r"^\s{0,3}(?:[-*_]\s*){3,}$", re.MULTILINE)


class DecisionsError(Exception):
    pass


class UnknownDecision(DecisionsError, KeyError):
    pass


class Conflict(DecisionsError):
    """The file changed since the client read it (stale ``rev``)."""

    def __init__(self, doc: "Doc"):
        super().__init__("decisions file changed since it was read")
        self.doc = doc


# --------------------------------------------------------------------------- model


@dataclass
class Line:
    start: int  # offset of the first char
    content: str  # without the line ending
    ending: str  # "\n", "\r\n" or ""

    @property
    def content_end(self) -> int:
        return self.start + len(self.content)


@dataclass
class Option:
    index: int
    label: str
    text: str
    checked: bool
    mark_span: tuple[int, int]

    def to_json(self) -> dict[str, Any]:
        return {"index": self.index, "label": self.label, "text": self.text, "checked": self.checked}


@dataclass
class Block:
    key: str
    title: str
    level: int
    context: str = ""
    options: list[Option] = field(default_factory=list)
    has_text: bool = False
    text: str = ""
    text_span: tuple[int, int] | None = None
    newline: str = "\n"

    @property
    def answered(self) -> bool:
        return any(o.checked for o in self.options) or bool(self.text.strip())

    @property
    def answerable(self) -> bool:
        return bool(self.options) or self.has_text

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "context": self.context,
            "answered": self.answered,
            "options": [o.to_json() for o in self.options],
            "has_text": self.has_text,
            "text": self.text,
        }


# A decision is read in seconds: a short question, at most two short sentences of context, one line per option.
# Doubts go in the reviewer's free answer box, and the agent answers them there (reply status ``explained``).
QUESTION_WORDS = 20
CONTEXT_WORDS = 40
OPTION_WORDS = 25
INTRO_WORDS = 50  # the text above the first decision


def _words(text: str) -> int:
    return len(text.split())


def too_long(block: "Block") -> list[str]:
    """What in this block is over the length limits, as short English phrases (empty when it fits)."""
    out = []
    if _words(block.title) > QUESTION_WORDS:
        out.append(f"question has {_words(block.title)} words (max {QUESTION_WORDS})")
    if _words(block.context) > CONTEXT_WORDS:
        out.append(f"context has {_words(block.context)} words (max {CONTEXT_WORDS})")
    for o in block.options:
        if _words(o.text) > OPTION_WORDS:
            out.append(f"option {o.label or o.index + 1} has {_words(o.text)} words (max {OPTION_WORDS})")
    return out


def long_open_blocks(doc: "Doc") -> dict[str, list[str]]:
    """Open (unanswered) decisions over the length limits: key -> problems. Answered ones are history."""
    out = {b.key: p for b in doc.blocks if b.answerable and not b.answered for p in [too_long(b)] if p}
    intro = _words(intro_text(doc.intro))
    if intro > INTRO_WORDS and any(b.answerable and not b.answered for b in doc.blocks):
        out["intro"] = [f"intro has {intro} words (max {INTRO_WORDS})"]
    return out


@dataclass
class Doc:
    text: str = ""
    title: str = ""
    intro: str = ""
    blocks: list[Block] = field(default_factory=list)
    exists: bool = True
    file: str | None = None
    rev: str | None = None

    def block(self, key: str) -> Block:
        for b in self.blocks:
            if b.key == key:
                return b
        raise UnknownDecision(key)

    @property
    def total(self) -> int:
        return sum(1 for b in self.blocks if b.answerable)

    @property
    def answered(self) -> int:
        return sum(1 for b in self.blocks if b.answerable and b.answered)

    def to_json(self) -> dict[str, Any]:
        return {
            "exists": self.exists,
            "file": self.file,
            "rev": self.rev,
            "title": self.title,
            "intro": self.intro,
            "intro_text": intro_text(self.intro),
            "total": self.total,
            "answered": self.answered,
            "items": [b.to_json() for b in self.blocks],
        }


def intro_text(intro: str) -> str:
    """The intro as plain display text: blockquote markers, horizontal rules and backticks
    removed, whitespace collapsed (``intro`` itself stays raw Markdown)."""
    text = INTRO_RULE_RE.sub(" ", intro or "")
    text = INTRO_QUOTE_RE.sub("", text).replace("`", "")
    return re.sub(r"\s+", " ", text).strip()


def empty_json() -> dict[str, Any]:
    return Doc(exists=False).to_json()


# --------------------------------------------------------------------------- parsing


def split_lines(text: str) -> list[Line]:
    """Split on ``\\n`` only (``str.splitlines`` would also split on U+2028 etc.)."""
    out: list[Line] = []
    pos = 0
    n = len(text)
    while pos < n:
        nl = text.find("\n", pos)
        if nl == -1:
            out.append(Line(pos, text[pos:], ""))
            break
        if nl > pos and text[nl - 1] == "\r":
            out.append(Line(pos, text[pos : nl - 1], "\r\n"))
        else:
            out.append(Line(pos, text[pos:nl], "\n"))
        pos = nl + 1
    return out


def _heading_level(content: str) -> int | None:
    m = HEADING_RE.match(content)
    return len(m.group("hashes")) if m else None


def _split_label(rest: str) -> tuple[str, str]:
    rest = rest.strip()
    m = LABEL_RE.match(rest) or BOLD_LABEL_RE.match(rest)
    if m:
        return m.group("label").strip(), m.group("text").strip()
    return "", rest


def _file_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _escape_answer_line(line: str) -> str:
    for rx in _ANSWER_ESCAPES:
        m = rx.match(line)
        if m:
            return m.group("pre") + "\\" + m.group("esc") + m.group("post")
    return line


def _unescape_answer_line(line: str) -> str:
    for rx in _ANSWER_ESCAPES:
        m = rx.match(line)
        if m and m.group("esc"):
            return m.group("pre") + m.group("esc")[1:] + m.group("post")
    return line


def _fence_open(content: str) -> tuple[str, int] | None:
    m = FENCE_RE.match(content)
    if not m:
        return None
    f = m.group("fence")
    if f[0] == "`" and "`" in content[m.end():]:
        return None  # not a fence: backtick fences cannot have backticks in the info string
    return f[0], len(f)


def _fence_closes(content: str, fence: tuple[str, int]) -> bool:
    m = FENCE_RE.match(content)
    return bool(m) and m.group("fence")[0] == fence[0] and len(m.group("fence")) >= fence[1] \
        and not content[m.end():].strip()


def _clean_display(lines: list[str]) -> str:
    out: list[str] = []
    for s in lines:
        s = s.rstrip()
        if not s and (not out or not out[-1]):
            continue
        out.append(s)
    return "\n".join(out).strip()


def parse(text: str) -> Doc:
    lines = split_lines(text)
    doc = Doc(text=text)
    default_nl = _file_newline(text)
    seen: dict[str, int] = {}
    intro_lines: list[str] = []
    in_intro = True
    title_found = False

    # code fence state, shared by every loop below: fenced lines are plain text (never options,
    # answers, block headings or block ends)
    fence: tuple[str, int] | None = None

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        content = line.content.lstrip("\ufeff") if i == 0 else line.content
        if fence is not None or _fence_open(content):
            if fence is None:
                fence = _fence_open(content)
            elif _fence_closes(content, fence):
                fence = None
            if in_intro:
                intro_lines.append(content)
            i += 1
            continue
        if not title_found and content.startswith("# ") and _heading_level(content) == 1:
            doc.title = content[2:].strip()
            title_found = True
            i += 1
            continue
        m = BLOCK_RE.match(content)
        if not m:
            if in_intro:
                intro_lines.append(content)
            i += 1
            continue
        in_intro = False
        level = _heading_level(content) or 2
        key = m.group("key")
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            key = f"{key}~{seen[key]}"
        block = Block(key=key, title=m.group("title").strip(), level=level,
                      newline=line.ending or default_nl)
        context: list[str] = []
        i += 1
        last_option: Option | None = None
        option_extra: list[str] = []

        def flush_option() -> None:
            nonlocal last_option, option_extra
            if last_option is not None and option_extra:
                joined = " ".join(s.strip() for s in option_extra)
                last_option.text = (last_option.text + " " + joined).strip()
            last_option, option_extra = None, []

        while i < n:
            ln = lines[i]
            c = ln.content
            if fence is not None or _fence_open(c):
                if fence is None:
                    fence = _fence_open(c)
                elif _fence_closes(c, fence):
                    fence = None
                flush_option()
                context.append(c)
                i += 1
                continue
            lvl = _heading_level(c)
            if (lvl is not None and lvl <= level) or BLOCK_RE.match(c) or RULE_RE.match(c):
                break
            om = OPTION_RE.match(c)
            if om:
                flush_option()
                label, otext = _split_label(om.group("rest"))
                mark_start = ln.start + om.start("mark")
                last_option = Option(
                    index=len(block.options),
                    label=label,
                    text=otext,
                    checked="x" in om.group("mark").lower(),
                    mark_span=(mark_start, mark_start + len(om.group("mark"))),
                )
                block.options.append(last_option)
                i += 1
                continue
            fm = FREE_RE.match(c) if not block.has_text else None
            if fm:
                flush_option()
                block.has_text = True
                region_start = ln.start + fm.start("sp")
                region_end = ln.content_end
                parts = [fm.group("text")] if fm.group("text").strip() else []
                block.newline = ln.ending or block.newline
                i += 1
                while i < n:
                    nx = lines[i]
                    cc = nx.content
                    if not cc.strip():
                        break
                    lv = _heading_level(cc)
                    if ((lv is not None and lv <= level) or BLOCK_RE.match(cc) or RULE_RE.match(cc)
                            or OPTION_RE.match(cc) or FREE_RE.match(cc) or _fence_open(cc)):
                        break
                    parts.append(_unescape_answer_line(cc))
                    region_end = nx.content_end
                    i += 1
                block.text = _clean_display(parts)
                block.text_span = (region_start, region_end)
                continue
            if last_option is not None and c.strip() and c[:1] in (" ", "\t"):
                option_extra.append(c)
                i += 1
                continue
            flush_option()
            context.append(c)
            i += 1
        flush_option()
        block.context = _clean_display(context)
        doc.blocks.append(block)
    doc.intro = _clean_display(intro_lines)
    return doc


# --------------------------------------------------------------------------- applying edits


def _normalize_answer(value: str) -> list[str]:
    """The answer as file lines: no blank lines, lines that would start a heading/rule indented,
    and 2nd+ lines that would read as a checkbox, a free-text field or a fence escaped."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for raw in value.split("\n"):
        s = raw.rstrip()
        if not s.strip():
            continue  # a blank line would end the answer region
        lv = _heading_level(s)
        if lv is not None or RULE_RE.match(s) or BLOCK_RE.match(s):
            s = " " + s  # keep it inside the block instead of starting a new one
        out.append(s)
    if out:
        out[0] = out[0].lstrip()
        out[1:] = [_escape_answer_line(s) for s in out[1:]]
    return out


def _answer_display(lines: list[str]) -> str:
    """What :func:`parse` reads back for an answer written as ``lines``."""
    return _clean_display(lines[:1] + [_unescape_answer_line(s) for s in lines[1:]])


def apply(
    text: str,
    key: str,
    *,
    option_index: int | None = None,
    checked: bool | None = None,
    text_value: str | None = None,
    exclusive: bool = True,
) -> str:
    """Return ``text`` with one change applied (see module doc). No-op edits return ``text``."""
    doc = parse(text)
    block = doc.block(key)
    edits: list[tuple[int, int, str]] = []
    if option_index is not None:
        if (isinstance(option_index, bool) or not isinstance(option_index, int)
                or not 0 <= option_index < len(block.options)):
            raise DecisionsError(f"option {option_index!r} does not exist in {key}")
        target = block.options[option_index]
        want = target.checked if checked is None else bool(checked)
        if want != target.checked:  # same state: leave the original mark padding alone
            s, e = target.mark_span
            edits.append((s, e, "x" if want else " "))
        if want and exclusive and checked is not None:
            for o in block.options:
                if o.index != option_index and o.checked:
                    edits.append((o.mark_span[0], o.mark_span[1], " "))
    if text_value is not None:
        if not block.has_text or block.text_span is None:
            raise DecisionsError(f"{key} has no free-text field")
        try:
            text_value.encode("utf-8")
        except UnicodeEncodeError:
            raise DecisionsError("text must be valid Unicode (no lone surrogates)") from None
        lines = _normalize_answer(text_value)
        if _answer_display(lines) != block.text:
            nl = block.newline or _file_newline(text)
            replacement = (" " + nl.join(lines)) if lines else ""
            s, e = block.text_span
            edits.append((s, e, replacement))
    if not edits:
        return text
    out = text
    for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
        out = out[:s] + rep + out[e:]
    return out


# --------------------------------------------------------------------------- files


def find_file(artifact_dir: str | os.PathLike) -> Path | None:
    d = Path(artifact_dir)
    for name in FILE_NAMES:
        p = d / name
        if p.is_file():
            return p
    return None


def _read(path: Path) -> tuple[str, str]:
    st = path.stat()
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    return text, str(st.st_mtime_ns)


def load(artifact_dir: str | os.PathLike) -> Doc:
    path = find_file(artifact_dir)
    if path is None:
        return Doc(exists=False)
    text, rev = _read(path)
    doc = parse(text)
    doc.exists, doc.file, doc.rev = True, path.name, rev
    return doc


def _write(path: Path, new_text: str, old_ns: int) -> None:
    paths.atomic_write_bytes(path, new_text.encode("utf-8", "surrogateescape"))
    st = path.stat()
    if st.st_mtime_ns <= old_ns:  # coarse timestamps: make sure the rev changes
        os.utime(path, ns=(st.st_atime_ns, old_ns + 1))


def save(artifact_dir: str | os.PathLike, new_text: str, expected_rev: str | None,
         data: str | os.PathLike | None = None) -> Doc:
    """Write the whole file if ``expected_rev`` still matches; raises :class:`Conflict`."""
    path = find_file(artifact_dir)
    if path is None:
        raise DecisionsError("no decisions file")
    with paths.path_lock(path, data):
        st = path.stat()
        if expected_rev is not None and str(st.st_mtime_ns) != str(expected_rev):
            raise Conflict(load(artifact_dir))
        _write(path, new_text, st.st_mtime_ns)
    return load(artifact_dir)


def update(
    artifact_dir: str | os.PathLike,
    key: str,
    *,
    option_index: int | None = None,
    checked: bool | None = None,
    text_value: str | None = None,
    exclusive: bool = True,
    expected_rev: str | None = None,
    data: str | os.PathLike | None = None,
) -> Doc:
    """Load, check ``expected_rev``, apply one change and write — all under one lock."""
    path = find_file(artifact_dir)
    if path is None:
        raise DecisionsError("no decisions file")
    with paths.path_lock(path, data):
        text, rev = _read(path)
        if expected_rev is not None and str(expected_rev) != rev:
            raise Conflict(load(artifact_dir))
        new_text = apply(text, key, option_index=option_index, checked=checked,
                         text_value=text_value, exclusive=exclusive)
        if new_text != text:
            _write(path, new_text, int(rev))
    return load(artifact_dir)


# --------------------------------------------------------------------------- «Resueltas» section

RESOLVED_MARK = "<!-- artifacts:resolved -->"
_RESOLVED_WORDS = {"es": ("Resueltas", "Respuesta", "Qué se hizo", "aplicada en v{v}", "pendiente de aplicar"),
                   "en": ("Resolved", "Answer", "What was done", "applied in v{v}", "still to apply")}


def render_resolved(entries: list[dict], lang: str = "en") -> str:
    """The last section of the decisions file: every decision already answered and sent, so the
    panel only lists what is still open. One line per decision; it is rewritten, never edited."""
    head, a, w, applied, todo = _RESOLVED_WORDS.get(lang, _RESOLVED_WORDS["en"])
    lines = [f"## {head}", RESOLVED_MARK, ""]
    for e in entries:
        done = " ".join(str(e.get("text") or "").split())
        if not done:
            done = applied.format(v=e["version"]) if e.get("version") else todo
        elif e.get("version"):
            done += f" (v{e['version']})"
        lines.append(f"- **{e['key']} · {e['title']}** — {a}: {e.get('answer') or '-'}. {w}: {done}")
    return "\n".join(lines) + "\n"


def set_resolved(artifact_dir: str | os.PathLike, entries: list[dict],
                 data: str | os.PathLike | None = None) -> bool:
    """Write (or rewrite) the «Resueltas» section at the end of the file. Returns True if it changed.

    Only a section this module wrote (it carries RESOLVED_MARK) is replaced; a hand-written
    «Resueltas» heading is left alone."""
    path = find_file(artifact_dir)
    if path is None or not entries:
        return False
    with paths.path_lock(path, data):
        text, rev = _read(path)
        nl = _file_newline(text)
        lines = text.split("\n")
        cut = None
        for i, ln in enumerate(lines):
            if ln.strip("\r") == RESOLVED_MARK:
                cut = i - 1 if i and lines[i - 1].lstrip().startswith("#") else i
                break
        if cut is None and any(re.match(r"^#{1,6}\s+(Resueltas|Resolved)\s*$", ln.strip("\r")) for ln in lines):
            return False
        spanish = path.name == FILE_NAMES[0] or re.search(r"Escribe\s*:|Recomendaci[oó]n|Alternativa", text)
        body = render_resolved(entries, "es" if spanish else "en")
        if cut is None:
            new = text.rstrip("\r\n \t") + "\n\n" + body
        else:  # replace the old section; a decision the agent added after it is kept
            end = next((j for j in range(cut + 2, len(lines)) if re.match(r"^#{1,6}(\s|$)", lines[j])), len(lines))
            tail = "\n".join(lines[end:])
            new = "\n".join(lines[:cut]).rstrip("\r\n \t") + "\n\n" + body + ("\n" + tail if tail.strip() else "")
        if nl != "\n":
            new = new.replace("\r\n", "\n").replace("\n", nl)
        if new == text:
            return False
        _write(path, new, int(rev))
    return True
