"""Colors and font families a page uses, to check a mockup against its project's template.

``hermes artifacts check`` warns ``off-template-color`` / ``off-template-font`` when a screen uses a color or a
font family that appears nowhere in the project template (its frozen screens and their CSS). Only CSS values
are read: declarations in ``<style>`` blocks, ``style=""`` attributes, presentational color attributes
(``fill``, ``stroke``, ``bgcolor``, ...) and linked local stylesheets. Selectors are never read, so ``#fab``
in ``#fab { ... }`` is an id, not a color.

Colors compare by value: ``#f00``, ``#ff0000``, ``rgb(255 0 0)`` and ``hsl(0 100% 50%)`` are the same color.
Trivial values (black and white at any alpha, ``transparent``, keywords, system font stacks) never warn.
"""

from __future__ import annotations

import colorsys
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

MAX_CSS_BYTES = 2 * 1024 * 1024

COLOR_ATTRS = {"fill", "stroke", "stop-color", "flood-color", "lighting-color", "color", "bgcolor", "text",
               "link", "vlink", "alink"}

_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_DECL_RE = re.compile(r"(?<![\w-])(--[\w-]+|[a-zA-Z-]+)\s*:\s*([^;{}]+)")
_HEX_RE = re.compile(r"(?<![\w&-])#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{4}|[0-9a-fA-F]{3})(?![\w-])")
_URL_RE = re.compile(r"url\(\s*(?:\"[^\"]*\"|'[^']*'|[^)]*)\)", re.I)
_FUNC_RE = re.compile(r"\b(rgba?|hsla?)\(\s*([^()]*)\)", re.I)
_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?(%|deg|rad|grad|turn)?", re.I)
_SIZE_RE = re.compile(r"^(?:[-+]?(?:\d+\.?\d*|\.\d+)(?:px|em|rem|%|pt|pc|cm|mm|in|ex|ch|vw|vh|vmin|vmax|q)"
                      r"|xx-small|x-small|small|medium|large|x-large|xx-large|xxx-large|smaller|larger)"
                      r"(?:/\S+)?$", re.I)

# Font families that are not a product choice: CSS generic families, keywords and the usual system stacks.
GENERIC_FONTS = {
    "serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "ui-sans-serif", "ui-serif",
    "ui-monospace", "ui-rounded", "emoji", "math", "fangsong", "inherit", "initial", "unset", "revert",
    "revert-layer", "-apple-system", "blinkmacsystemfont", "segoe ui", "roboto", "helvetica neue", "helvetica",
    "arial", "noto sans", "ubuntu", "cantarell", "oxygen", "oxygen-sans", "fira sans", "droid sans",
    "liberation sans", "apple color emoji", "segoe ui emoji", "segoe ui symbol", "noto color emoji",
    "sfmono-regular", "sf mono", "menlo", "monaco", "consolas", "liberation mono", "courier new", "courier",
    "dejavu sans", "dejavu sans mono", "times new roman", "times", "georgia",
}
FONT_KEYWORDS = {"caption", "icon", "menu", "message-box", "small-caption", "status-bar"}


# --------------------------------------------------------------------------- colors


def _channel(tok: str, scale: float) -> float | None:
    m = _NUM_RE.fullmatch(tok.strip())
    if not m:
        return None
    n = float(tok.strip().rstrip("%"))
    if m.group(1) == "%":
        return n / 100.0 * scale
    return n


def _alpha(tok: str | None) -> float:
    if tok is None:
        return 1.0
    v = _channel(tok, 1.0)
    return 1.0 if v is None else max(0.0, min(1.0, v))


def _hue(tok: str) -> float | None:
    m = _NUM_RE.fullmatch(tok.strip())
    if not m:
        return None
    n = float(re.sub(r"[a-z%]+$", "", tok.strip(), flags=re.I))
    unit = (m.group(1) or "deg").lower()
    return {"deg": n, "rad": n * 57.29577951308232, "grad": n * 0.9, "turn": n * 360.0}.get(unit, n) % 360.0


def _parts(args: str) -> tuple[list[str], str | None]:
    """Split ``rgb()``/``hsl()`` arguments, comma or space syntax, into channels and an optional alpha."""
    alpha = None
    if "/" in args:
        args, alpha = args.split("/", 1)
        alpha = alpha.strip()
    parts = [p for p in re.split(r"[\s,]+", args.strip()) if p]
    if alpha is None and len(parts) == 4:
        alpha = parts.pop()
    return parts, alpha


def canonical(value: str) -> tuple[int, int, int, int] | None:
    """``(r, g, b, alpha 0-255)`` of a hex, ``rgb[a]()`` or ``hsl[a]()`` color; None when it is not one (or uses
    ``var()``/``calc()``)."""
    v = value.strip()
    if v.startswith("#"):
        h = v[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            h += "ff"
        if len(h) != 8 or not re.fullmatch(r"[0-9a-fA-F]{8}", h):
            return None
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4, 6))  # type: ignore[return-value]
    m = _FUNC_RE.fullmatch(v)
    if not m:
        return None
    kind, (parts, alpha_tok) = m.group(1).lower(), _parts(m.group(2))
    if len(parts) != 3:
        return None
    a = round(_alpha(alpha_tok) * 255)
    if kind.startswith("rgb"):
        ch = [_channel(p, 255.0) for p in parts]
        if any(c is None for c in ch):
            return None
        r, g, b = (max(0, min(255, round(c))) for c in ch)  # type: ignore[arg-type]
        return (r, g, b, a)
    hue = _hue(parts[0])
    s, li = _channel(parts[1], 1.0), _channel(parts[2], 1.0)
    if hue is None or s is None or li is None:
        return None
    if not parts[1].strip().endswith("%"):
        s /= 100.0
    if not parts[2].strip().endswith("%"):
        li /= 100.0
    r, g, b = colorsys.hls_to_rgb(hue / 360.0, max(0.0, min(1.0, li)), max(0.0, min(1.0, s)))
    return (round(r * 255), round(g * 255), round(b * 255), a)


def trivial_color(c: tuple[int, int, int, int]) -> bool:
    """Black or white at any alpha, and fully transparent colors."""
    return c[3] == 0 or c[:3] in ((0, 0, 0), (255, 255, 255))


def colors_in(value: str) -> list[str]:
    """Color literals (hex, rgb/rgba, hsl/hsla) in one CSS value, as written (``url(#id)`` is not a color)."""
    value = _URL_RE.sub(" ", value)
    out = [m.group(0) for m in _FUNC_RE.finditer(value)]
    rest = _FUNC_RE.sub(" ", value)
    out += [m.group(0) for m in _HEX_RE.finditer(rest)]
    return out


# --------------------------------------------------------------------------- fonts


def _families(value: str) -> list[str]:
    out = []
    for part in value.split(","):
        name = part.strip().strip("'\"").strip()
        if not name or "var(" in name or "(" in name:
            continue
        out.append(" ".join(name.split()))
    return out


def fonts_in(prop: str, value: str) -> list[str]:
    """Font family names of a ``font-family`` or ``font`` declaration, as written."""
    v = re.sub(r"!\s*important\s*$", "", value.strip(), flags=re.I).strip()
    if prop == "font-family":
        return _families(v)
    if prop != "font" or "var(" in v or v.lower() in FONT_KEYWORDS:
        return []
    # shorthand: [style variant weight stretch] size[/line-height] family[, family]*
    tokens = re.findall(r"\"[^\"]*\"|'[^']*'|[^\s]+", v)
    for i, tok in enumerate(tokens):
        if _SIZE_RE.match(tok) and i + 1 < len(tokens):
            return _families(" ".join(tokens[i + 1:]))
    return []


def font_key(name: str) -> str:
    return " ".join(name.lower().split())


def trivial_font(name: str) -> bool:
    return font_key(name) in GENERIC_FONTS


# --------------------------------------------------------------------------- reading pages


class Usage:
    """Colors and fonts found in some CSS/HTML: ``{key: first spelling}`` per kind."""

    def __init__(self) -> None:
        self.colors: dict[tuple[int, int, int, int], str] = {}
        self.fonts: dict[str, str] = {}

    def add_css(self, css: str) -> None:
        css = _COMMENT_RE.sub(" ", css)
        for m in _DECL_RE.finditer(css):
            prop, value = m.group(1).lower(), m.group(2)
            self.add_value(value)
            for f in fonts_in(prop, value):
                self.fonts.setdefault(font_key(f), f)

    def add_value(self, value: str) -> None:
        for lit in colors_in(value):
            c = canonical(lit)
            if c is not None:
                self.colors.setdefault(c, lit)

    def merge(self, other: "Usage") -> None:
        for k, v in other.colors.items():
            self.colors.setdefault(k, v)
        for k, v in other.fonts.items():
            self.fonts.setdefault(k, v)


class _Parser(HTMLParser):
    def __init__(self, usage: Usage) -> None:
        super().__init__(convert_charrefs=True)
        self.usage = usage
        self.in_style = False
        self.stylesheets: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if a.get("style"):
            self.usage.add_css("x{" + a["style"] + "}")
        for name in COLOR_ATTRS & set(a):
            self.usage.add_value(a[name])
        if tag == "font" and a.get("face"):
            for f in _families(a["face"]):
                self.usage.fonts.setdefault(font_key(f), f)
        if tag == "link" and "stylesheet" in a.get("rel", "").lower().split() and a.get("href"):
            self.stylesheets.append(a["href"])
        if tag == "style":
            self.in_style = True

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.usage.add_css(data)


def scan_html(text: str) -> tuple[Usage, list[str]]:
    """Colors and fonts of one HTML page, plus the ``href`` of its stylesheets."""
    usage = Usage()
    p = _Parser(usage)
    try:
        p.feed(text)
        p.close()
    except Exception:
        pass
    return usage, p.stylesheets


def read_text(path: Path, limit: int = MAX_CSS_BYTES) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def scan_css_file(path: Path) -> Usage:
    usage = Usage()
    usage.add_css(read_text(path))
    return usage


def template_usage(folder: Path, html_files: Iterable[str]) -> Usage:
    """Everything the template uses: its frozen screens (and the stylesheets they link) and every ``.css``
    file under the template folder."""
    usage = Usage()
    root = folder.resolve()
    for name in html_files:
        page = (root / name)
        if not page.is_file():
            continue
        u, _sheets = scan_html(read_text(page))
        usage.merge(u)
    for css in sorted(root.rglob("*.css")):
        if css.is_file() and not css.is_symlink() and not any(p.startswith(".") for p in css.relative_to(root).parts):
            usage.merge(scan_css_file(css))
    return usage


def off_template(page_usage: list[tuple[str, Usage]], template: Usage) -> tuple[list[tuple[str, str]],
                                                                                  list[tuple[str, str]]]:
    """``(colors, fonts)`` a page uses that the template does not: ``[(file, value)]``, deduplicated by value,
    trivial values left out. ``page_usage`` is ``[(file, usage)]`` (the screen first, then its stylesheets)."""
    colors: dict[tuple[int, int, int, int], tuple[str, str]] = {}
    fonts: dict[str, tuple[str, str]] = {}
    for file, u in page_usage:
        for key, lit in u.colors.items():
            if key not in template.colors and not trivial_color(key):
                colors.setdefault(key, (file, lit))
        for key, name in u.fonts.items():
            if key not in template.fonts and not trivial_font(name):
                fonts.setdefault(key, (file, name))
    return list(colors.values()), list(fonts.values())
