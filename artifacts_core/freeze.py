"""Freeze the rendered DOM of a real product page into a static, offline template screen.

`freeze_html(html, base_url, out_dir, name)` writes `<out_dir>/<name>.html` plus content-addressed assets:
stylesheets in `assets/css/<sha1-12>.css`, everything else in `assets/files/<sha1-12><ext>` (shared across
the screens frozen into the same folder). Scripts and anything that would make the page live are removed.

The rewrite is targeted: a small tolerant tag scanner finds the tags that need changing and only those tags are
re-emitted; every other byte of the document is kept as it was (no re-serialization). Stdlib only.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import mimetypes
import os
import re
import socket
import tempfile
import time
import zlib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

__all__ = ["FreezeResult", "FreezeError", "freeze_html", "default_fetch", "rewrite_css_urls"]

FetchFn = Callable[[str], "tuple[bytes, str | None]"]

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 artifacts-freeze/0.1")
FETCH_TIMEOUT = 15          # per socket operation
ASSET_WALL_SECONDS = 30     # whole download of one asset (a server that drips bytes)
FREEZE_DEADLINE = 120       # all asset downloads of one freeze_html call
MAX_IMPORT_DEPTH = 5
# <meta http-equiv> values that would make the frozen page live, or block its local assets.
_DROP_HTTP_EQUIV = {"refresh", "content-security-policy", "content-security-policy-report-only", "set-cookie",
                    "origin-trial"}

# Elements whose content is raw text (never scanned for tags).
_RAW_TEXT = {"script", "style", "textarea", "title", "xmp", "noscript", "noembed", "noframes", "plaintext"}
_DROP_LINK_RELS = {"preload", "modulepreload", "prefetch", "dns-prefetch", "preconnect", "prerender", "manifest"}
_SKIP_SCHEMES = ("data:", "blob:", "javascript:", "about:", "mailto:", "tel:", "sms:")
_KNOWN_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp", ".woff", ".woff2", ".ttf",
    ".otf", ".eot", ".mp4", ".webm", ".ogg", ".mp3", ".wav", ".vtt", ".json", ".css", ".txt", ".pdf",
}
_CT_EXT = {
    "image/svg+xml": ".svg", "image/x-icon": ".ico", "image/vnd.microsoft.icon": ".ico", "image/jpeg": ".jpg",
    "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp", "image/avif": ".avif",
    "font/woff2": ".woff2", "font/woff": ".woff", "font/ttf": ".ttf", "font/otf": ".otf",
    "application/font-woff": ".woff", "application/font-woff2": ".woff2", "application/x-font-ttf": ".ttf",
    "application/vnd.ms-fontobject": ".eot", "video/mp4": ".mp4", "video/webm": ".webm", "text/css": ".css",
}

_TAG_RE = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9:._-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.S)
_ATTR_RE = re.compile(r"(\s*)([^\s\"'>/=]+)(?:(\s*=\s*)(\"[^\"]*\"|'[^']*'|[^\s>]*))?")
_CSS_URL_RE = re.compile(
    r"""url\(\s*(?:"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|((?:[^)\s'"\\]|\\.)*))\s*\)""", re.I)
_CSS_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]*))\s*\)|"([^"]*)"|'([^']*)')\s*([^;]*);?""", re.I)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_CHARSET_RE = re.compile(r"^\s*@charset\s+[\"'][^\"']*[\"']\s*;", re.I)


class FreezeError(ValueError):
    """Invalid arguments (bad name, unusable out_dir)."""


@dataclass
class FreezeResult:
    html_path: Path
    assets: int = 0
    bytes: int = 0
    failed: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"html_path": str(self.html_path), "assets": self.assets, "bytes": self.bytes,
                "failed": list(self.failed), "warnings": list(self.warnings)}


class _AssetError(Exception):
    pass


def check_destination(url: str) -> None:
    """Refuse non-http(s) URLs and hosts that resolve to link-local addresses (cloud metadata endpoints).

    Loopback and private ranges stay allowed: capturing a product running on localhost is the main use.
    """
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise _AssetError(f"unsupported scheme: {scheme or '(none)'}")
    host = parts.hostname
    if not host:
        raise _AssetError("no host in URL")
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        return  # unresolvable: the request itself reports it
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        mapped = getattr(ip, "ipv4_mapped", None)
        if ip.is_link_local or (mapped is not None and mapped.is_link_local):
            raise _AssetError(f"blocked link-local address {ip} ({host})")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to http(s) destinations that pass :func:`check_destination`."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            check_destination(newurl)
        except _AssetError:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirect)


def _decompress(data: bytes, encoding: str, max_bytes: int) -> bytes:
    enc = (encoding or "").strip().lower()
    if enc in ("", "identity"):
        return data
    if enc in ("gzip", "x-gzip"):
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        dec = zlib.decompressobj()
        try:
            out = dec.decompress(data, max_bytes + 1)
        except zlib.error:
            dec = zlib.decompressobj(-zlib.MAX_WBITS)  # raw deflate, as some servers send it
        else:
            if len(out) > max_bytes:
                raise _AssetError(f"too large after decompression (> {max_bytes} bytes)")
            return out
    else:
        raise _AssetError(f"unsupported content-encoding: {enc}")
    try:
        out = dec.decompress(data, max_bytes + 1)
    except zlib.error as exc:
        raise _AssetError(f"bad {enc} body: {exc}") from None
    if len(out) > max_bytes:
        raise _AssetError(f"too large after decompression (> {max_bytes} bytes)")
    return out


def fetch_full(url: str, max_bytes: int = 5_000_000, timeout: float = FETCH_TIMEOUT,
               deadline: float | None = None) -> tuple[bytes, str | None, str]:
    """GET `url`; returns (body, content-type, final URL after redirects).

    Redirects only go to http(s) and never to link-local hosts; gzip/deflate bodies are decoded; one
    download is capped at ASSET_WALL_SECONDS (and at the monotonic `deadline` when given).
    """
    check_destination(url)
    started = time.monotonic()
    stop = started + ASSET_WALL_SECONDS
    if deadline is not None:
        stop = min(stop, deadline)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*",
                                               "Accept-Encoding": "gzip, deflate"})
    sock_timeout = max(0.1, min(float(timeout), stop - started))
    with _OPENER.open(req, timeout=sock_timeout) as resp:  # noqa: S310 - destination checked above
        length = resp.headers.get("Content-Length")
        encoding = resp.headers.get("Content-Encoding") or ""
        if length and length.isdigit() and int(length) > max_bytes:
            raise _AssetError(f"too large ({length} bytes > {max_bytes})")
        chunks, size = [], 0
        read = getattr(resp, "read1", None) or resp.read  # read1: return what has arrived, do not block for 64 KB
        while True:
            if time.monotonic() > stop:
                raise _AssetError(f"too slow (not complete after {stop - started:.0f} s)")
            chunk = read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > max_bytes:
                raise _AssetError(f"too large (> {max_bytes} bytes)")
        data = _decompress(b"".join(chunks), encoding, max_bytes)
        return data, resp.headers.get("Content-Type"), resp.geturl() or url


def default_fetch(url: str, max_bytes: int = 5_000_000, timeout: float = FETCH_TIMEOUT) -> tuple[bytes, str | None]:
    """GET `url` (http/https only) and return (body, content-type). Raises on HTTP errors and oversize bodies."""
    data, ctype, _final = fetch_full(url, max_bytes, timeout)
    return data, ctype


def _looks_like_html(data: bytes, ctype: str | None) -> bool:
    head = data.lstrip()[:15].lower()
    if head.startswith((b"<!doctype", b"<html")):
        return True
    ct = (ctype or "").split(";")[0].strip().lower()
    return ct in ("text/html", "application/xhtml+xml") and head[:1] == b"<"



# --------------------------------------------------------------------------------------------------------------
# small helpers


def _sha12(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


def _ext_for(url: str, content_type: str | None) -> str:
    path_ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    if path_ext in _KNOWN_EXT:
        return ".jpg" if path_ext == ".jpeg" else path_ext
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in _CT_EXT:
        return _CT_EXT[ct]
    guessed = mimetypes.guess_extension(ct) if ct else None
    if guessed and re.fullmatch(r"\.[a-z0-9]{1,6}", guessed):
        return guessed
    return ".bin"


def _decode_css(data: bytes, content_type: str | None) -> str:
    charset = None
    m = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    else:
        m = re.match(rb"\s*@charset\s+[\"']([\w.-]+)[\"']", data)
        if m:
            charset = m.group(1).decode("ascii", "replace")
    if data.startswith(b"\xef\xbb\xbf"):
        data, charset = data[3:], "utf-8"
    for enc in (charset, "utf-8"):
        if not enc:
            continue
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("latin-1")


def _css_unescape(value: str) -> str:
    return re.sub(r"\\([0-9a-fA-F]{1,6}\s?|.)",
                  lambda m: chr(int(m.group(1).strip(), 16)) if re.fullmatch(r"[0-9a-fA-F]{1,6}\s?", m.group(1))
                  else m.group(1), value)


def _is_skipped_ref(ref: str) -> bool:
    r = ref.strip().lower()
    return not r or r.startswith("#") or r.startswith(_SKIP_SCHEMES)


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)  # mkstemp creates 0600; templates are plain shared files
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def rewrite_css_urls(css: str, resolve: Callable[[str], str | None]) -> str:
    """Replace every `url(...)` in `css` with `url("<resolve(raw)>")` when resolve returns a string."""
    def sub(m: re.Match) -> str:
        raw = next(g for g in (m.group(1), m.group(2), m.group(3)) if g is not None)
        raw = _css_unescape(raw).strip()
        if _is_skipped_ref(raw):
            return m.group(0)
        new = resolve(raw)
        if new is None:
            return m.group(0)
        return 'url("' + new.replace("\\", "\\\\").replace('"', '\\"') + '")'
    return _CSS_URL_RE.sub(sub, css)


# --------------------------------------------------------------------------------------------------------------
# HTML tag scanning


class _Tag:
    """A start tag split into editable attributes; re-emitted only when changed."""

    __slots__ = ("raw", "name", "attrs", "tail", "changed", "removed")

    def __init__(self, raw: str, name: str, attr_text: str):
        self.raw = raw
        self.name = name.lower()
        self.attrs: list[list] = []  # [lead_ws, name, eq, value_raw_or_None, junk]
        self.changed = False
        self.removed = False
        pos = 0
        n = len(attr_text)
        tail_start = n
        while pos < n:
            m = _ATTR_RE.match(attr_text, pos)
            if not m or m.end() == pos:
                # stray character (e.g. "/" or a quote): keep as junk on the previous slot
                self.attrs.append([attr_text[pos], None, None, None])
                pos += 1
                continue
            if not m.group(2):
                break
            self.attrs.append([m.group(1), m.group(2), m.group(3), m.group(4)])
            pos = m.end()
        # trailing whitespace / "/" are kept as junk entries above or here
        self.tail = attr_text[pos:tail_start] if pos < tail_start else ""

    def _find(self, name: str):
        name = name.lower()
        for a in self.attrs:
            if a[1] is not None and a[1].lower() == name:
                return a
        return None

    def get(self, name: str) -> str | None:
        a = self._find(name)
        if a is None:
            return None
        v = a[3]
        if v is None:
            return ""
        if v[:1] in ("'", '"'):
            v = v[1:-1]
        return html_lib.unescape(v)

    def raw_value(self, name: str) -> str | None:
        a = self._find(name)
        if a is None or a[3] is None:
            return None if a is None else ""
        v = a[3]
        return v[1:-1] if v[:1] in ("'", '"') else v

    def has(self, name: str) -> bool:
        return self._find(name) is not None

    def set(self, name: str, value: str, *, escaped: bool = False) -> None:
        q = value if escaped else html_lib.escape(value, quote=True)
        a = self._find(name)
        if a is None:
            self.attrs.append([" ", name, "=", f'"{q}"'])
        else:
            a[2], a[3] = "=", f'"{q}"'
        self.changed = True

    def remove(self, name: str) -> bool:
        name = name.lower()
        before = len(self.attrs)
        self.attrs = [a for a in self.attrs if a[1] is None or a[1].lower() != name]
        if len(self.attrs) != before:
            self.changed = True
            return True
        return False

    def names(self) -> list[str]:
        return [a[1] for a in self.attrs if a[1] is not None]

    def render(self) -> str:
        if not self.changed:
            return self.raw
        parts = []
        for lead, name, eq, value in self.attrs:
            if name is None:
                parts.append(lead)
            else:
                parts.append((lead or " ") + name + ((eq or "=") + value if value is not None else ""))
        m = _TAG_RE.match(self.raw)
        tag_name = m.group(2) if m else self.name
        return "<" + tag_name + "".join(parts) + self.tail + ">"


def _scan(doc: str):
    """Yield (kind, start, end, payload) for: 'start' (_Tag), 'end' (name), 'raw' (text inside raw elements).

    Text, comments, doctype and processing instructions are not yielded (they are copied verbatim).
    """
    pos = 0
    n = len(doc)
    while True:
        lt = doc.find("<", pos)
        if lt < 0 or lt >= n:
            return
        if doc.startswith("<!--", lt):
            end = doc.find("-->", lt + 4)
            pos = n if end < 0 else end + 3
            continue
        if doc.startswith("<!", lt) or doc.startswith("<?", lt):
            end = doc.find(">", lt + 2)
            pos = n if end < 0 else end + 1
            continue
        m = _TAG_RE.match(doc, lt)
        if not m:
            pos = lt + 1
            continue
        closing, name, attr_text = m.group(1), m.group(2), m.group(3)
        if closing:
            yield "end", lt, m.end(), name.lower()
            pos = m.end()
            continue
        tag = _Tag(m.group(0), name, attr_text)
        yield "start", lt, m.end(), tag
        pos = m.end()
        lname = name.lower()
        if lname in _RAW_TEXT and not attr_text.rstrip().endswith("/"):
            close = re.compile(r"</" + re.escape(lname) + r"\s*>", re.I).search(doc, pos)
            content_end = close.start() if close else n
            yield "raw", pos, content_end, lname
            if close:
                yield "end", close.start(), close.end(), lname
                pos = close.end()
            else:
                pos = n


# --------------------------------------------------------------------------------------------------------------
# the freezer


class _Freezer:
    def __init__(self, base_url: str, out_dir: Path, fetch: FetchFn | None, max_asset_bytes: int,
                 max_total_bytes: int, deadline: float = FREEZE_DEADLINE):
        self.base_url = base_url
        self.doc_base = base_url
        self.out_dir = out_dir
        self.fetch = fetch
        self.max_asset_bytes = max_asset_bytes
        self.max_total_bytes = max_total_bytes
        self.downloaded = 0
        self.failed: list[dict] = []
        self._failed_urls: set[str] = set()
        self.warnings: list[str] = []
        self.used: dict[str, int] = {}  # relative path under out_dir -> size
        self._raw_cache: dict[str, tuple[bytes, str | None, str] | _AssetError] = {}
        self.deadline = time.monotonic() + float(deadline)
        self._dead_hosts: set[str] = set()
        self._file_cache: dict[str, str] = {}  # abs url -> "assets/files/x.ext"
        self._css_cache: dict[str, str] = {}  # abs url -> "assets/css/x.css"

    # -- fetching ------------------------------------------------------------------------------------------
    def _get(self, url: str, expect: str | None = None) -> tuple[bytes, str | None]:
        """Fetch `url` once per freeze. `expect` ("css" or "file") rejects an HTML page served in place of
        the asset (an SSO/login redirect)."""
        cached = self._raw_cache.get(url)
        if isinstance(cached, _AssetError):
            raise cached
        if cached is None:
            cached = self._download(url)
        data, ctype, final = cached
        if expect and _looks_like_html(data, ctype) and not (
                expect == "file" and urllib.parse.urlsplit(url).path.lower().endswith((".html", ".htm"))):
            what = "CSS" if expect == "css" else "the asset"
            moved = urllib.parse.urlsplit(final).path if final != url else ""
            raise _AssetError(f"got an HTML page instead of {what} (a login page?)"
                              + (f" (redirected to {moved})" if moved else ""))
        return data, ctype

    def _download(self, url: str) -> tuple[bytes, str | None, str]:
        host = urllib.parse.urlsplit(url).netloc.lower()
        final = url
        try:
            if time.monotonic() > self.deadline:
                raise _AssetError("capture time budget exhausted")
            if host in self._dead_hosts:
                raise _AssetError("host unreachable (an earlier request to it timed out or failed)")
            if self.downloaded >= self.max_total_bytes:
                raise _AssetError(f"total size cap reached ({self.max_total_bytes} bytes)")
            if self.fetch is None:
                data, ctype, final = fetch_full(url, max_bytes=self.max_asset_bytes, deadline=self.deadline)
            else:
                data, ctype = self.fetch(url)
            if data is None:
                raise _AssetError("empty response")
            if isinstance(data, str):
                data = data.encode("utf-8")
            if len(data) > self.max_asset_bytes:
                raise _AssetError(f"too large ({len(data)} bytes > {self.max_asset_bytes})")
            if self.downloaded + len(data) > self.max_total_bytes:
                raise _AssetError(f"total size cap reached ({self.max_total_bytes} bytes)")
        except _AssetError as exc:
            self._raw_cache[url] = exc
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            err = _AssetError(f"HTTP {exc.code}")
            self._raw_cache[url] = err
            raise err from None
        except Exception as exc:  # network errors, custom fetch errors: never fatal
            reason = getattr(exc, "reason", None)
            if isinstance(exc, (socket.timeout, TimeoutError)) or (
                    isinstance(exc, urllib.error.URLError) and isinstance(reason, OSError)):
                self._dead_hosts.add(host)  # do not pay the timeout again for every asset on that host
            if isinstance(reason, _AssetError):  # raised by the redirect check
                err = reason
            else:
                err = _AssetError(f"{type(exc).__name__}: {reason or exc}")
            self._raw_cache[url] = err
            raise err from None
        self.downloaded += len(data)
        self._raw_cache[url] = (data, ctype, final)
        return data, ctype, final

    def _fail(self, url: str, error: str) -> None:
        if url not in self._failed_urls:
            self._failed_urls.add(url)
            self.failed.append({"url": url, "error": error})

    def _store(self, sub: str, data: bytes, ext: str) -> str:
        rel = f"assets/{sub}/{_sha12(data)}{ext}"
        target = self.out_dir / rel
        if not (target.is_file() and target.stat().st_size == len(data)):
            _write_atomic(target, data)
        self.used[rel] = len(data)
        return rel

    # -- assets --------------------------------------------------------------------------------------------
    @staticmethod
    def _split(abs_url: str) -> tuple[str, str]:
        url, frag = urllib.parse.urldefrag(abs_url)
        return url, ("#" + frag if frag else "")

    def _absolute(self, ref: str, base: str) -> str | None:
        ref = ref.strip()
        if _is_skipped_ref(ref):
            return None
        try:
            absu = urllib.parse.urljoin(base, ref)
        except ValueError:
            return None
        if urllib.parse.urlsplit(absu).scheme.lower() not in ("http", "https", "file"):
            return None
        return absu

    def file_asset(self, ref: str, base: str, rel_prefix: str) -> str | None:
        """Download a non-CSS resource; return the new reference (relative), the absolute URL on failure,
        or None when the reference must be left untouched."""
        absu = self._absolute(ref, base)
        if absu is None:
            return None
        url, frag = self._split(absu)
        if url in self._file_cache:
            rel = self._file_cache[url]
            self.used.setdefault(rel, (self.out_dir / rel).stat().st_size if (self.out_dir / rel).exists() else 0)
            return rel_prefix + rel[len("assets/"):] + frag
        try:
            data, ctype = self._get(url, "file")
        except _AssetError as exc:
            self._fail(url, str(exc))
            return absu
        rel = self._store("files", data, _ext_for(url, ctype))
        self._file_cache[url] = rel
        return rel_prefix + rel[len("assets/"):] + frag

    def process_css(self, css: str, css_base: str, rel_prefix: str, stack: tuple = ()) -> str:
        """Inline @imports (depth-limited) and rewrite url() relative to the file the css will live in.

        `rel_prefix` is the path from that file's folder to `assets/` ("../" for assets/css, "assets/" for html).
        """
        css = _CHARSET_RE.sub("", css, count=1)
        # Only look for @import outside comments; keep comments otherwise untouched.
        comments = []

        def hide(m):
            comments.append(m.group(0))
            return f"/*__c{len(comments) - 1}__*/"
        hidden = _CSS_COMMENT_RE.sub(hide, css)

        def keep(text: str) -> str:
            inlined.append(text)
            return f"/*__i{len(inlined) - 1}__*/"

        def do_import(m: re.Match) -> str:
            ref = next((g for g in m.groups()[:5] if g is not None), "")
            cond = (m.group(6) or "").strip()
            absu = self._absolute(ref, css_base)
            if absu is None:
                return keep(m.group(0))
            url, _frag = self._split(absu)
            left = f'@import url("{absu}") {cond};' if cond else f'@import url("{absu}");'
            if url in stack or len(stack) > MAX_IMPORT_DEPTH:
                self.warnings.append(f"@import not inlined (cycle or depth > {MAX_IMPORT_DEPTH}): {url}")
                return keep(left)
            try:
                data, ctype = self._get(url, "css")
            except _AssetError as exc:
                self._fail(url, str(exc))
                return keep(left)
            inner = self.process_css(_decode_css(data, ctype), url, rel_prefix, stack + (url,))
            wrapped = _wrap_condition(inner, cond)
            if wrapped is None:
                self.warnings.append(f"@import condition not understood, kept as a remote @import: {cond}")
                return keep(left)
            return keep(wrapped)

        inlined: list[str] = []
        hidden = _CSS_IMPORT_RE.sub(do_import, hidden)
        hidden = rewrite_css_urls(hidden, lambda raw: self.file_asset(raw, css_base, rel_prefix))
        hidden = re.sub(r"/\*__c(\d+)__\*/", lambda m: comments[int(m.group(1))], hidden)
        # imported sheets were already rewritten against their own URL: put them back last
        return re.sub(r"/\*__i(\d+)__\*/", lambda m: inlined[int(m.group(1))], hidden)

    def stylesheet(self, ref: str) -> str | None:
        absu = self._absolute(ref, self.doc_base)
        if absu is None:
            return None
        url, _frag = self._split(absu)
        if url in self._css_cache:
            rel = self._css_cache[url]
            self.used.setdefault(rel, (self.out_dir / rel).stat().st_size)
            return rel
        try:
            data, ctype = self._get(url, "css")
        except _AssetError as exc:
            self._fail(url, str(exc))
            return absu
        text = self.process_css(_decode_css(data, ctype), url, "../", (url,))
        rel = self._store("css", text.encode("utf-8"), ".css")
        self._css_cache[url] = rel
        return rel


def _wrap_condition(css: str, cond: str) -> str | None:
    """Inline an imported sheet, keeping its layer()/supports()/media condition (None: not understood)."""
    if not cond:
        return css
    out = css
    media = cond
    layer = re.match(r"layer(?:\(([^)]*)\))?\s*", media, re.I)
    layer_name = None
    if layer:
        layer_name = (layer.group(1) or "").strip()
        media = media[layer.end():]
    supports = None
    if media.lower().startswith("supports("):
        depth = 0
        for i, ch in enumerate(media):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    supports, media = media[len("supports("):i], media[i + 1:]
                    break
        else:
            return None  # unbalanced parentheses
    media = media.strip()
    if media:
        out = f"@media {media}{{\n{out}\n}}"
    if supports is not None:
        out = f"@supports ({supports}){{\n{out}\n}}"
    if layer:
        out = f"@layer {layer_name}{{\n{out}\n}}" if layer_name else f"@layer{{\n{out}\n}}"
    return out


_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _srcset_best(srcset: str) -> str | None:
    """The candidate URL with the largest w/x descriptor (URLs may contain commas, e.g. Cloudinary)."""
    best, best_score, pos, n = None, -1.0, 0, len(srcset)
    while pos < n:
        while pos < n and (srcset[pos].isspace() or srcset[pos] == ","):
            pos += 1
        start = pos
        while pos < n and not srcset[pos].isspace():
            pos += 1
        url = srcset[start:pos]
        descriptor = ""
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            start = pos
            depth = 0
            while pos < n and (srcset[pos] != "," or depth):
                depth += {"(": 1, ")": -1}.get(srcset[pos], 0)
                pos += 1
            descriptor = srcset[start:pos].strip().lower()
        if not url:
            continue
        m = re.search(r"([\d.]+)\s*([wx])", descriptor)
        try:
            score = float(m.group(1)) if m else 1.0
        except ValueError:
            score = 1.0
        if score > best_score:
            best, best_score = url, score
    return best


def freeze_html(html: str, base_url: str, out_dir, name: str, *, fetch: FetchFn | None = None,
                max_asset_bytes: int = 5_000_000, max_total_bytes: int = 40_000_000,
                deadline: float = FREEZE_DEADLINE) -> FreezeResult:
    """Turn the rendered DOM `html` of the page at `base_url` into `<out_dir>/<name>.html` + local assets.

    `fetch(url) -> (bytes, content_type)` replaces the default urllib fetcher (tests, authenticated sessions).
    Failed assets are listed in `result.failed` and their references are left absolute; never fatal.
    `deadline` (seconds) caps all asset downloads together; later assets then fail fast.
    """
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    if name.lower().endswith(".html"):
        name = name[:-5]
    if not _SAFE_NAME.match(name) or ".." in name:
        raise FreezeError(f"invalid screen name: {name!r} (use letters, digits, '.', '_' or '-')")
    out = Path(out_dir).expanduser().absolute()
    out.mkdir(parents=True, exist_ok=True)
    fz = _Freezer(base_url, out, fetch, max_asset_bytes, max_total_bytes, deadline)

    events = list(_scan(html))

    # <base href> changes how every relative URL resolves; it is removed from the output.
    for kind, _s, _e, payload in events:
        if kind == "start" and payload.name == "base" and payload.get("href"):
            try:
                fz.doc_base = urllib.parse.urljoin(base_url, payload.get("href").strip())
            except ValueError:
                pass
            break

    pieces: list[str] = []
    cursor = 0
    skip_until_end: str | None = None  # dropping a <script> element: its content and end tag go too
    head_insert_at: int | None = None  # index into pieces after the <head> start tag
    html_insert_at: int | None = None
    has_charset = False
    saw_canvas = False
    empty_styles = 0
    pending_style_attrs: dict | None = None

    def emit_until(pos: int):
        nonlocal cursor
        if pos > cursor:
            pieces.append(html[cursor:pos])
        cursor = max(cursor, pos)

    def drop(start: int, end: int):
        nonlocal cursor
        emit_until(start)
        cursor = end

    for kind, start, end, payload in events:
        if skip_until_end is not None:
            cursor = max(cursor, end)
            if kind == "end" and payload == skip_until_end:
                skip_until_end = None
            continue

        if kind == "raw":
            if payload == "style":
                emit_until(start)
                text = html[start:end]
                if not text.strip():
                    if pending_style_attrs is not None:
                        empty_styles += 1
                    pieces.append(text)
                else:
                    css = fz.process_css(text, fz.doc_base, "assets/", ("<inline>",))
                    # an inlined @import may contain "</style" inside a CSS string: never end the element
                    pieces.append(re.sub(r"</(style)", r"<\\/\1", css, flags=re.I))
                cursor = end
            pending_style_attrs = None
            continue

        if kind == "end":
            if payload in ("script",):
                drop(start, end)
            continue

        tag: _Tag = payload
        nm = tag.name
        pending_style_attrs = None

        if nm == "script":
            drop(start, end)
            skip_until_end = "script"
            continue
        if nm == "base":
            drop(start, end)
            continue
        if nm == "meta":
            equiv = (tag.get("http-equiv") or "").strip().lower()
            if equiv in _DROP_HTTP_EQUIV:
                drop(start, end)
                if equiv.startswith("content-security-policy"):
                    fz.warnings.append("removed <meta> Content-Security-Policy: it would block the local assets")
                continue
            if tag.has("charset"):
                has_charset = True
                if (tag.get("charset") or "").strip().lower() != "utf-8":
                    tag.set("charset", "utf-8")  # the frozen file is always written as UTF-8
            elif equiv == "content-type":
                has_charset = True
                if "utf-8" not in (tag.get("content") or "").lower():
                    tag.set("content", "text/html; charset=utf-8")
            if (tag.get("name") or "").strip().lower() == "artifact-frozen":
                drop(start, end)  # re-freezing a frozen page: one marker only
                continue
        if nm == "link":
            rels = set((tag.get("rel") or "").lower().split())
            if rels & _DROP_LINK_RELS:
                drop(start, end)
                continue

        # generic attribute clean-up
        for attr in tag.names():
            low = attr.lower()
            if low.startswith("on") or low in ("integrity", "crossorigin", "nonce"):
                tag.remove(attr)
        if tag.has("style"):
            st = tag.get("style") or ""
            if "url(" in st.lower():
                new = fz.process_css(st, fz.doc_base, "assets/", ("<inline>",))
                if new != st:
                    tag.set("style", new)

        if nm == "html":
            html_insert_at = -1  # marker: insert after this tag
        elif nm == "head" and head_insert_at is None:
            head_insert_at = -1
        elif nm == "canvas":
            saw_canvas = True
        elif nm == "style":
            pending_style_attrs = {"start": start}

        if nm == "link":
            rels = set((tag.get("rel") or "").lower().split())
            href = tag.get("href")
            if href is not None and "stylesheet" in rels:
                new = fz.stylesheet(href)
                if new is not None:
                    tag.set("href", new)
            elif href is not None and any("icon" in r for r in rels):
                new = fz.file_asset(href, fz.doc_base, "assets/")
                if new is not None:
                    tag.set("href", new)
        elif nm in ("img", "source"):
            srcset = tag.get("srcset")
            if tag.has("srcset"):
                tag.remove("srcset")
            current = (tag.get("src") or "").strip()
            if nm == "img" and srcset and (not current or current.lower().startswith("data:")):
                best = _srcset_best(srcset)  # also replaces a lazy-load placeholder
                if best:
                    tag.set("src", best)
            src = tag.get("src")
            if src is not None:
                new = fz.file_asset(src, fz.doc_base, "assets/")
                if new is not None:
                    tag.set("src", new)
        elif nm in ("video", "audio", "track", "embed") or (nm == "input" and
                                                             (tag.get("type") or "").lower() == "image"):
            for attr in ("src", "poster"):
                val = tag.get(attr)
                if val is not None:
                    new = fz.file_asset(val, fz.doc_base, "assets/")
                    if new is not None:
                        tag.set(attr, new)
        elif nm in ("image", "use", "feimage"):
            for attr in ("href", "xlink:href"):
                val = tag.get(attr)
                if val is not None and not val.strip().startswith("#"):
                    new = fz.file_asset(val, fz.doc_base, "assets/")
                    if new is not None:
                        tag.set(attr, new)
        elif nm in ("a", "area"):
            if tag.has("href"):
                href = tag.get("href") or ""
                if not (href.strip() == "#" and tag.has("data-href")):  # re-freezing a frozen page
                    tag.set("data-href", href)  # the decoded value; set() escapes it again
                tag.set("href", "#")
            if tag.has("xlink:href"):  # SVG <a>
                if not tag.has("data-href"):
                    tag.set("data-href", tag.get("xlink:href") or "")
                tag.remove("xlink:href")
        elif nm in ("animate", "set") and (tag.get("attributename") or "").strip().lower() in (
                "href", "xlink:href"):
            drop(start, end)  # SVG animation that would put a javascript: URL back on a link
            continue
        elif nm == "form":
            if tag.has("action"):
                tag.set("action", "#")
        elif nm in ("button", "input"):
            if tag.has("formaction"):
                tag.set("formaction", "#")
        elif nm == "iframe" or nm == "frame":
            tag.remove("src")
            tag.remove("srcdoc")
        elif nm == "object":
            if tag.has("data"):
                tag.remove("data")

        rendered = tag.render()
        emit_until(start)
        pieces.append(rendered)
        cursor = end
        if html_insert_at == -1:
            html_insert_at = len(pieces)
        if head_insert_at == -1:
            head_insert_at = len(pieces)
    emit_until(len(html))

    marker = f'<meta name="artifact-frozen" content="{html_lib.escape(base_url, quote=True)}">'
    if not has_charset:
        marker = '<meta charset="utf-8">' + marker
    if head_insert_at is not None and head_insert_at >= 0:
        pieces.insert(head_insert_at, marker)
    elif html_insert_at is not None and html_insert_at >= 0:
        pieces.insert(html_insert_at, "<head>" + marker + "</head>")
    else:
        # no <html>/<head>: put it after a leading doctype if any
        first = pieces[0] if pieces else ""
        m = re.match(r"\s*<!doctype[^>]*>", first, re.I)
        if m:
            pieces[0] = first[:m.end()] + marker + first[m.end():]
        else:
            pieces.insert(0, marker)

    if saw_canvas:
        fz.warnings.append("canvas content is not captured")
    if empty_styles:
        fz.warnings.append(f"{empty_styles} empty <style> element(s): rules inserted through CSSOM "
                           "(CSS-in-JS) are not in the DOM and are not captured")
    if re.search(r"<video\b", html, re.I):
        fz.warnings.append("video elements are frozen as their poster/first source only")

    doc = "".join(pieces)
    html_path = out / f"{name}.html"
    data = doc.encode("utf-8")
    _write_atomic(html_path, data)
    return FreezeResult(html_path=html_path, assets=len(fz.used), bytes=len(data) + sum(fz.used.values()),
                        failed=fz.failed, warnings=fz.warnings)
