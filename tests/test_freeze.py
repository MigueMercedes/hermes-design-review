"""Tests for artifacts_core.freeze against a small fake "product" site served on 127.0.0.1."""

import functools
import html as html_lib
import http.server
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from artifacts_core import freeze  # noqa: E402

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2a5e8e80000000049454e44ae426082")

PAGE = """<!DOCTYPE html>
<html lang="es" class="theme-dark" data-x="1"><head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<base href="/app/">
<title>Ficha del socio</title>
<link rel="preload" href="fonts/f.woff2" as="font">
<link rel="modulepreload" href="js/m.js">
<link rel="prefetch" href="next.html">
<link rel="dns-prefetch" href="//cdn.example.com">
<link rel="preconnect" href="https://cdn.example.com">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="css/main.css" integrity="sha384-abc" crossorigin="anonymous">
<link rel="stylesheet" href="{ORIGIN}/static/theme.css">
<style>.hero{background-image:url('img/hero.jpg')} .g{fill:url(#grad)} .d{background:url(data:image/gif;base64,R0lGODlhAQABAAAAACw=)}</style>
<script>document.title = "changed";</script>
<script src="js/app.js"></script>
<script type="module">import "./js/m.js";</script>
<script type="application/json" id="__NEXT_DATA__">{"props":{"html":"<div>x</div>"}}</script>
</head>
<body onload="init()" class="page">
<p class="keep">  Text &amp; more <b>bold</b>   kept as is </p>
<div class="hero" style="background: url(img/hero.jpg) no-repeat">hero</div>
<img src="img/photo.png" srcset="img/photo.png 1x, img/photo@2x.png 2x" loading="lazy" alt="Foto">
<picture><source srcset="img/photo.webp" type="image/webp"><img src="img/photo.png" alt="p2"></picture>
<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="inline">
<img src="img/missing.png" alt="broken">
<button onclick="go()" ONMOUSEOVER='hover()' type="button">Go</button>
<a href="/app/next.html?x=1&amp;y=2" class="btn">Siguiente</a>
<a href="#top">Top</a>
<a href="https://example.com/out">Out</a>
<form action="/api/submit" method="post"><input name="q"></form>
<iframe src="/app/embed.html" title="embed"></iframe>
<svg width="10" height="10"><use href="/static/sprite.svg#icon"></use><image href="img/photo.png" width="1" height="1"/></svg>
<canvas id="chart"></canvas>
</body></html>
"""

PAGE2 = """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Otra</title>
<link rel="stylesheet" href="/app/css/main.css"></head>
<body><img src="/app/img/photo.png" alt="same"><a href="/app/screen/page.html">Volver</a></body></html>
"""

MAIN_CSS = """@charset "utf-8";
@import "parts/fonts.css";
@import url('/static/print.css') print;
/* a comment with url(ignored.png) */
body { background: url(../img/bg.png); }
.logo { background-image: url("/static/logo.svg#mark"); }
.abs { background: url({ORIGIN}/static/abs.png); }
.g { fill: url(#grad); }
.d { background: url(data:image/png;base64,iVBORw0KGgo=); }
.broken { background: url(missing-bg.png); }
"""

FONTS_CSS = """@font-face { font-family: "F"; src: url("../../fonts/f.woff2") format("woff2"),
  url('../../fonts/f.woff?#iefix') format("woff"); }
"""

THEME_CSS = """:root { --accent: #456; }
.card { background: url(/app/img/bg.png); }
"""

PRINT_CSS = "body { color: black; }\n"


class _Site:
    """Serve a temp folder over http on 127.0.0.1 with an OS-assigned port; records requested paths."""

    def __init__(self, root: Path):
        self.root = root
        self.requests = []
        site = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_GET(self):
                site.requests.append(self.path)
                return super().do_GET()

        self.httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=str(root)))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.running = True

    def stop(self):
        if self.running:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(5)
            self.running = False


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)


def _refs(text: str):
    """Every src/href/poster attribute value and every css url() in `text` (comments ignored)."""
    text = html_lib.unescape(re.sub(r"/\*.*?\*/", "", text, flags=re.S))
    out = re.findall(r"""\s(?:src|href|poster|xlink:href)\s*=\s*["']([^"']*)["']""", text)
    out += [a or b or c for a, b, c in re.findall(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"\s]*))\s*\)""", text)]
    return out


class FreezeSiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="freeze-test-"))
        cls.site_root = cls.tmp / "site"
        cls.site = _Site(cls.site_root)
        origin = cls.site.origin
        r = cls.site_root
        _write(r / "app/screen/page.html", PAGE.replace("{ORIGIN}", origin))
        _write(r / "app/screen/other.html", PAGE2)
        _write(r / "app/css/main.css", MAIN_CSS.replace("{ORIGIN}", origin))
        _write(r / "app/css/parts/fonts.css", FONTS_CSS)
        _write(r / "static/theme.css", THEME_CSS)
        _write(r / "static/print.css", PRINT_CSS)
        cls.files = {
            "app/img/bg.png": PNG_1PX,
            "app/img/hero.jpg": b"\xff\xd8\xff\xe0fake-jpeg-hero",
            "app/img/photo.png": PNG_1PX + b"photo",
            "app/img/photo@2x.png": PNG_1PX + b"photo2x",
            "app/img/photo.webp": b"RIFFfakeWEBP",
            "app/fonts/f.woff2": b"wOF2-fake-font",
            "app/fonts/f.woff": b"wOFF-fake-font",
            "static/logo.svg": b'<svg xmlns="http://www.w3.org/2000/svg"><g id="mark"/></svg>',
            "static/abs.png": PNG_1PX + b"abs",
            "static/sprite.svg": b'<svg xmlns="http://www.w3.org/2000/svg"><symbol id="icon"/></svg>',
            "favicon.ico": b"\x00\x00\x01\x00fake-ico",
            "app/js/app.js": b"window.x = 1;",
        }
        for rel, data in cls.files.items():
            _write(r / rel, data)

        cls.out = cls.tmp / "template"
        cls.base1 = origin + "/app/screen/page.html"
        cls.base2 = origin + "/app/screen/other.html"
        cls.res1 = freeze.freeze_html((r / "app/screen/page.html").read_text(), cls.base1, cls.out, "ficha-socio")
        cls.res2 = freeze.freeze_html((r / "app/screen/other.html").read_text(), cls.base2, cls.out, "otra.html")
        cls.requests_during_freeze = list(cls.site.requests)
        cls.site.stop()  # everything below runs with the fake product site gone
        cls.html1 = cls.res1.html_path.read_text(encoding="utf-8")
        cls.html2 = cls.res2.html_path.read_text(encoding="utf-8")
        cls.css_files = sorted((cls.out / "assets/css").glob("*.css"))
        cls.css_text = {p.name: p.read_text(encoding="utf-8") for p in cls.css_files}

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- output layout ------------------------------------------------------------------------------------
    def test_paths_and_result(self):
        self.assertEqual(self.res1.html_path, self.out / "ficha-socio.html")
        self.assertEqual(self.res2.html_path, self.out / "otra.html")
        self.assertTrue(self.res1.html_path.is_file())
        self.assertGreater(self.res1.assets, 5)
        self.assertGreater(self.res1.bytes, len(self.html1.encode()))
        self.assertIn("canvas content is not captured", self.res1.warnings)
        d = self.res1.to_dict()
        self.assertEqual(set(d), {"html_path", "assets", "bytes", "failed", "warnings"})
        for p in (self.out / "assets").rglob("*"):
            if p.is_file():
                self.assertRegex(p.name, r"^[0-9a-f]{12}\.[a-z0-9]+$", p)
                self.assertIn(p.parent.name, ("css", "files"))

    def test_doctype_html_attrs_and_marker(self):
        self.assertTrue(self.html1.startswith("<!DOCTYPE html>\n<html lang=\"es\" class=\"theme-dark\" data-x=\"1\">"))
        self.assertEqual(self.html1.count('name="artifact-frozen"'), 1)
        self.assertIn(f'<meta name="artifact-frozen" content="{self.base1}">', self.html1)
        head = self.html1[: self.html1.index("</head>")]
        self.assertIn("artifact-frozen", head)

    def test_untouched_markup_is_byte_for_byte(self):
        self.assertIn('<p class="keep">  Text &amp; more <b>bold</b>   kept as is </p>', self.html1)
        self.assertIn('<title>Ficha del socio</title>', self.html1)
        self.assertIn('<input name="q">', self.html1)
        self.assertIn('<canvas id="chart"></canvas>', self.html1)

    # -- removals ------------------------------------------------------------------------------------------
    def test_removed_elements_and_attributes(self):
        h = self.html1
        self.assertNotRegex(h, r"(?i)<script")
        self.assertNotIn("__NEXT_DATA__", h)
        self.assertNotIn('document.title = "changed"', h)
        self.assertNotRegex(h, r"(?i)<base\b")
        self.assertNotRegex(h, r"(?i)rel=\"(preload|modulepreload|prefetch|dns-prefetch|preconnect)\"")
        self.assertNotRegex(h, r"(?i)http-equiv=\"refresh\"")
        self.assertNotRegex(h, r"(?i)<[^>]*\son[a-z]+\s*=")
        self.assertNotRegex(h, r"(?i)\s(integrity|crossorigin)\b")
        self.assertNotRegex(h, r"(?i)\ssrcset\s*=")
        self.assertIn('<iframe title="embed"></iframe>', h)
        self.assertIn('<body class="page">', h)
        self.assertIn('<button type="button">Go</button>', h)

    def test_links_and_forms(self):
        h = self.html1
        anchors = re.findall(r"<a\b[^>]*>", h)
        self.assertEqual(len(anchors), 3)
        for a in anchors:
            self.assertIn('href="#"', a)
        self.assertIn('data-href="/app/next.html?x=1&amp;y=2"', h)
        self.assertIn('data-href="#top"', h)
        self.assertIn('data-href="https://example.com/out"', h)
        self.assertIn('<form action="#" method="post">', h)

    # -- assets --------------------------------------------------------------------------------------------
    def _asset_bytes(self, ref: str, relative_to: Path) -> bytes:
        ref = ref.split("#")[0]
        return (relative_to / ref).read_bytes()

    def test_stylesheets_downloaded_and_imports_inlined(self):
        links = re.findall(r'<link rel="stylesheet" href="([^"]+)"', self.html1)
        self.assertEqual(len(links), 2)
        for href in links:
            self.assertRegex(href, r"^assets/css/[0-9a-f]{12}\.css$")
            self.assertTrue((self.out / href).is_file())
        main = (self.out / links[0]).read_text()
        self.assertNotIn("@import", main)
        self.assertNotIn("@charset", main)
        self.assertIn('font-family: "F"', main)  # parts/fonts.css inlined
        self.assertIn("@media print", main)  # conditional import kept its media query
        self.assertIn("color: black", main)
        self.assertIn("/* a comment with url(ignored.png) */", main)
        self.assertIn("url(#grad)", main)
        self.assertIn("url(data:image/png;base64,iVBORw0KGgo=)", main)
        css_dir = self.out / "assets/css"
        urls = [u for u in _refs(main) if u.startswith("../files/")]
        self.assertEqual(len(urls), 5, urls)  # f.woff2, f.woff#iefix, bg.png, logo.svg#mark, abs.png
        blobs = {self._asset_bytes(u, css_dir) for u in urls}
        for rel in ("app/fonts/f.woff2", "app/fonts/f.woff", "app/img/bg.png", "static/logo.svg", "static/abs.png"):
            self.assertIn(self.files[rel], blobs, rel)
        self.assertTrue(any(u.endswith("#iefix") for u in urls))
        self.assertTrue(any(u.endswith(".svg#mark") for u in urls))
        self.assertTrue(any(u.endswith(".woff2") for u in urls))

    def test_html_resources_downloaded(self):
        h = self.html1
        by_alt = {alt: src for src, alt in re.findall(r'<img src="([^"]+)"[^>]*alt="([^"]+)"', h)}
        self.assertEqual(self._asset_bytes(by_alt["Foto"], self.out), self.files["app/img/photo.png"])
        self.assertEqual(by_alt["Foto"], by_alt["p2"])
        self.assertTrue(by_alt["inline"].startswith("data:image/gif;base64,"))
        self.assertEqual(by_alt["broken"], self.site.origin + "/app/img/missing.png")
        icon = re.search(r'<link rel="icon" href="([^"]+)"', h).group(1)
        self.assertEqual(self._asset_bytes(icon, self.out), self.files["favicon.ico"])
        use = re.search(r'<use href="([^"]+)"', h).group(1)
        self.assertTrue(use.endswith("#icon"))
        self.assertEqual(self._asset_bytes(use, self.out), self.files["static/sprite.svg"])
        image = re.search(r'<image href="([^"]+)"', h).group(1)
        self.assertEqual(self._asset_bytes(image, self.out), self.files["app/img/photo.png"])
        style_block = re.search(r"<style>(.*?)</style>", h, re.S).group(1)
        hero = [u for u in _refs(style_block) if u.startswith("assets/files/")]
        self.assertEqual(len(hero), 1)
        self.assertEqual(self._asset_bytes(hero[0], self.out), self.files["app/img/hero.jpg"])
        self.assertIn("url(#grad)", style_block)
        self.assertIn("url(data:image/gif;base64,R0lGODlhAQABAAAAACw=)", style_block)
        attr = re.search(r'<div class="hero" style="([^"]+)"', h).group(1)
        self.assertIn(hero[0], attr)
        self.assertIn("no-repeat", attr)
        self.assertIn('<source type="image/webp">', h)

    def test_failed_assets_recorded_and_left_absolute(self):
        failed = {f["url"]: f["error"] for f in self.res1.failed}
        o = self.site.origin
        self.assertIn(o + "/app/img/missing.png", failed)
        self.assertIn(o + "/app/css/missing-bg.png", failed)
        self.assertIn("404", failed[o + "/app/img/missing.png"])
        main = next(t for t in self.css_text.values() if 'font-family: "F"' in t)
        self.assertIn(o + "/app/css/missing-bg.png", main)
        self.assertEqual(len(self.res1.failed), 2, self.res1.failed)  # each failed url listed once

    def test_every_local_reference_exists(self):
        for doc_path in (self.res1.html_path, self.res2.html_path, *self.css_files):
            text = doc_path.read_text(encoding="utf-8")
            for ref in _refs(text):
                if not ref or ref.startswith(("#", "data:", "http://", "https://")):
                    continue
                self.assertFalse(ref.startswith("/"), f"root-relative ref left in {doc_path.name}: {ref}")
                target = (doc_path.parent / ref.split("#")[0].split("?")[0]).resolve()
                self.assertTrue(target.is_file(), f"{doc_path.name}: {ref} -> {target}")

    def test_no_reference_to_origin_remains(self):
        failed_urls = {f["url"] for f in self.res1.failed + self.res2.failed}
        for doc_path in (self.res1.html_path, self.res2.html_path, *self.css_files):
            text = doc_path.read_text(encoding="utf-8")
            text = re.sub(r'<meta name="artifact-frozen" content="[^"]*">', "", text)
            text = re.sub(r'\sdata-href="[^"]*"', "", text)
            for url in sorted(failed_urls, key=len, reverse=True):
                text = text.replace(url, "")
            self.assertNotIn(self.site.origin, text, doc_path.name)
            self.assertNotIn("127.0.0.1", text, doc_path.name)

    def test_shared_assets_deduped_across_screens(self):
        css1 = re.findall(r'href="(assets/css/[^"]+)"', self.html1)
        css2 = re.findall(r'href="(assets/css/[^"]+)"', self.html2)
        self.assertEqual(css2, [css1[0]])  # same main.css, same file
        img1 = re.search(r'<img src="([^"]+)"[^>]*alt="Foto"', self.html1).group(1)
        img2 = re.search(r'<img src="([^"]+)"[^>]*alt="same"', self.html2).group(1)
        self.assertEqual(img1, img2)
        self.assertEqual(len(self.css_files), 2)  # main.css + theme.css
        files = [p for p in (self.out / "assets/files").iterdir()]
        contents = [p.read_bytes() for p in files]
        self.assertEqual(len(contents), len(set(contents)), "duplicate asset content")
        # bg.png is referenced by main.css and theme.css: stored once
        self.assertEqual(contents.count(self.files["app/img/bg.png"]), 1)
        self.assertEqual(len(files), 9)
        self.assertNotIn(".tmp-", " ".join(p.name for p in (self.out / "assets").rglob("*")))

    def test_assets_fetched_once_per_freeze(self):
        reqs = self.requests_during_freeze
        self.assertEqual(reqs.count("/app/img/photo.png"), 2)  # once per screen (page.html and other.html)
        self.assertEqual(reqs.count("/app/img/hero.jpg"), 1)  # <style> + style="" in the same screen
        self.assertNotIn("/app/js/app.js", reqs)
        self.assertNotIn("/app/embed.html", reqs)
        self.assertNotIn("/app/img/photo@2x.png", reqs)  # srcset dropped, not downloaded

    def test_frozen_page_renders_offline(self):
        from artifacts_core import shots  # same package; only needed when a browser is installed
        chrome = shots.find_chrome()
        if not chrome:
            self.skipTest("no Chrome/Chromium found")
        png = self.tmp / "frozen.png"
        shots.screenshot(self.res1.html_path.as_uri(), png, 800, 600, wait_ms=500, timeout=60, chrome=chrome)
        self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        dom = shots.dump_dom(self.res1.html_path.as_uri(), wait_ms=500, timeout=60, chrome=chrome)
        self.assertIn("Ficha del socio", dom)
        self.assertNotIn("changed", dom)  # no script ran


class FreezeUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="freeze-unit-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_custom_fetch_caps_and_errors(self):
        blobs = {
            "http://x.test/big.png": (b"x" * 2000, "image/png"),
            "http://x.test/ok.png": (b"ok", "image/png"),
            "http://x.test/ok2.png": (b"ok2", "image/png"),
            "http://x.test/noext": (b"<svg/>", "image/svg+xml; charset=utf-8"),
        }

        def fetch(url):
            if url == "http://x.test/boom.png":
                raise RuntimeError("boom")
            return blobs[url]

        html = ('<html><head></head><body><img src="big.png"><img src="ok.png"><img src="boom.png">'
                '<img src="/noext"><img src="ok2.png"></body></html>')
        res = freeze.freeze_html(html, "http://x.test/p", self.tmp, "s", fetch=fetch, max_asset_bytes=1000,
                                 max_total_bytes=10)
        failed = {f["url"]: f["error"] for f in res.failed}
        self.assertIn("too large", failed["http://x.test/big.png"])
        self.assertIn("boom", failed["http://x.test/boom.png"])
        self.assertIn("total size cap", failed["http://x.test/ok2.png"])
        out = res.html_path.read_text()
        self.assertIn('src="http://x.test/big.png"', out)
        self.assertRegex(out, r'src="assets/files/[0-9a-f]{12}\.png"')
        self.assertRegex(out, r'src="assets/files/[0-9a-f]{12}\.svg"')  # extension from content-type
        self.assertEqual(res.assets, 2)

    def test_import_cycle_terminates(self):
        css = {"http://x.test/a.css": (b"@import 'b.css'; .a{}", "text/css"),
               "http://x.test/b.css": (b"@import 'a.css'; .b{}", "text/css")}
        res = freeze.freeze_html('<link rel="stylesheet" href="a.css">', "http://x.test/", self.tmp, "c",
                                 fetch=lambda u: css[u])
        text = next((self.tmp / "assets/css").glob("*.css")).read_text()
        self.assertIn(".a{}", text)
        self.assertIn(".b{}", text)
        self.assertTrue(any("cycle" in w for w in res.warnings))
        # no <head>: the marker still lands in the document
        self.assertIn('name="artifact-frozen"', res.html_path.read_text())

    def test_import_depth_limit(self):
        css = {f"http://x.test/{i}.css": (f"@import '{i + 1}.css'; .l{i}{{}}".encode(), "text/css")
               for i in range(10)}
        res = freeze.freeze_html('<head><link rel=stylesheet href=0.css></head>', "http://x.test/", self.tmp,
                                 "d", fetch=lambda u: css[u])
        text = next((self.tmp / "assets/css").glob("*.css")).read_text()
        self.assertIn(".l5{}", text)
        self.assertNotIn(".l6{}", text)
        self.assertIn('@import url("http://x.test/6.css")', text)
        self.assertTrue(res.warnings)

    def test_invalid_name(self):
        for bad in ("../x", "a/b", "", ".hidden"):
            with self.assertRaises(freeze.FreezeError):
                freeze.freeze_html("<p>x</p>", "http://x.test/", self.tmp, bad, fetch=lambda u: (b"", None))

    def test_default_fetch_rejects_non_http(self):
        with self.assertRaises(Exception):
            freeze.default_fetch("file:///etc/hostname")
        res = freeze.freeze_html('<img src="file:///etc/hostname">', "http://x.test/", self.tmp, "f")
        self.assertEqual(res.failed[0]["url"], "file:///etc/hostname")

    def test_unquoted_attrs_and_case(self):
        html = ("<HTML><HEAD></HEAD><BODY><A HREF=/x?a=1 CLASS=k>x</A><IMG SRC=p.png ALT=y OnClick=z>"
                "<SCRIPT>a()</SCRIPT></BODY></HTML>")
        res = freeze.freeze_html(html, "http://x.test/", self.tmp, "u", fetch=lambda u: (b"png", "image/png"))
        out = res.html_path.read_text()
        self.assertIn('<A HREF="#" CLASS=k data-href="/x?a=1">', out)
        self.assertRegex(out, r'<IMG SRC="assets/files/[0-9a-f]{12}\.png" ALT=y>')
        self.assertNotIn("SCRIPT", out)
        self.assertIn('<HEAD><meta charset="utf-8"><meta name="artifact-frozen"', out)

    def test_refreeze_keeps_one_marker(self):
        res = freeze.freeze_html('<html><head><meta name="artifact-frozen" content="old"></head></html>',
                                 "http://x.test/", self.tmp, "r")
        self.assertEqual(res.html_path.read_text().count("artifact-frozen"), 1)


class _Edge:
    """A tiny server with the awkward cases: SSO redirects, gzip, a dripping body, a redirect to ftp."""

    def __init__(self):
        import gzip
        import socket as socket_mod
        import time as time_mod
        self.gz = gzip.compress(b".gz{color:red}")
        edge = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, code, body=b"", ctype="text/plain", **headers):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/sso/"):
                    return self.send(302, Location="/login")
                if self.path == "/login":
                    return self.send(200, b"<!doctype html><html><body><form>Sign in</form></body></html>",
                                     "text/html; charset=utf-8")
                if self.path == "/g.css":
                    return self.send(200, edge.gz, "text/css", Content_Encoding="gzip")
                if self.path == "/b.css":
                    return self.send(200, b"\x0b\x02\x80", "text/css", Content_Encoding="br")
                if self.path == "/to-ftp.png":
                    return self.send(302, Location="ftp://127.0.0.1:1/x.png")
                if self.path == "/drip.png":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    try:
                        for _ in range(40):
                            self.wfile.write(b"x")
                            self.wfile.flush()
                            time_mod.sleep(0.2)
                    except OSError:
                        pass
                    return None
                return self.send(404)

        from tests import free_port
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), Handler)
        self.httpd.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.socket_mod = socket_mod

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class FreezeEdgeCaseTest(unittest.TestCase):
    """Regressions found in review: login pages as assets, time budgets, encodings, live markup."""

    @classmethod
    def setUpClass(cls):
        cls.edge = _Edge()

    @classmethod
    def tearDownClass(cls):
        cls.edge.stop()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="freeze-edge-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def freeze(self, html, base="http://x.test/p", **kw):
        res = freeze.freeze_html(html, base, self.tmp, "s", **kw)
        return res, res.html_path.read_text(encoding="utf-8")

    def test_login_page_is_not_stored_as_css_or_image(self):
        o = self.edge.origin
        res, _ = self.freeze(f'<link rel="stylesheet" href="{o}/sso/app.css"><img src="{o}/sso/logo.png">', o + "/")
        errors = {f["url"].rsplit("/", 1)[-1]: f["error"] for f in res.failed}
        self.assertEqual(sorted(errors), ["app.css", "logo.png"])
        for e in errors.values():
            self.assertIn("HTML page instead", e)
            self.assertIn("redirected to /login", e)
        self.assertFalse((self.tmp / "assets").exists() and any((self.tmp / "assets").rglob("*.*")))
        # the same check applies to a custom fetch
        res, _ = self.freeze('<link rel="stylesheet" href="/a.css">',
                             fetch=lambda u: (b"<!DOCTYPE html><form>Sign in</form>", "text/html"))
        self.assertIn("HTML page instead of CSS", res.failed[0]["error"])

    def test_unreachable_host_costs_one_timeout_and_the_budget_caps_the_rest(self):
        import socket as socket_mod
        calls = []

        def fetch(url):
            calls.append(url)
            raise socket_mod.timeout("timed out")
        html = "".join(f'<img src="http://cdn.dead/{i}.png">' for i in range(4))
        res, _ = self.freeze(html, fetch=fetch)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(res.failed), 4)
        self.assertIn("host unreachable", res.failed[-1]["error"])
        calls.clear()
        res, _ = self.freeze('<img src="/a.png"><img src="/b.png">', fetch=lambda u: calls.append(u) or (b"x", None),
                             deadline=0)
        self.assertEqual(calls, [])
        self.assertTrue(all("time budget" in f["error"] for f in res.failed))

    def test_dripping_server_is_cut_by_the_per_asset_clock(self):
        import time as time_mod
        from unittest import mock
        with mock.patch.object(freeze, "ASSET_WALL_SECONDS", 1):
            t0 = time_mod.monotonic()
            res, _ = self.freeze(f'<img src="{self.edge.origin}/drip.png">')
            self.assertLess(time_mod.monotonic() - t0, 5)
        self.assertIn("too slow", res.failed[0]["error"])

    def test_gzip_is_decoded_and_unknown_encodings_fail(self):
        o = self.edge.origin
        res, _ = self.freeze(f'<link rel="stylesheet" href="{o}/g.css"><link rel="stylesheet" href="{o}/b.css">')
        css = [p.read_text() for p in (self.tmp / "assets/css").glob("*.css")]
        self.assertEqual(css, [".gz{color:red}"])
        self.assertEqual(len(res.failed), 1)
        self.assertIn("unsupported content-encoding: br", res.failed[0]["error"])

    def test_redirects_to_other_schemes_and_link_local_hosts_are_refused(self):
        res, _ = self.freeze(f'<img src="{self.edge.origin}/to-ftp.png"><img src="http://169.254.169.254/latest/x">')
        errors = [f["error"] for f in res.failed]
        self.assertEqual(len(errors), 2)
        self.assertIn("unsupported scheme: ftp", errors[0])
        self.assertIn("link-local", errors[1])

    def test_csp_meta_is_removed(self):
        res, out = self.freeze('<html><head><meta http-equiv="Content-Security-Policy" '
                               'content="default-src https://cdn.x"></head><body></body></html>')
        self.assertNotIn("Content-Security-Policy", out)
        self.assertTrue(any("Content-Security-Policy" in w for w in res.warnings))

    def test_script_removal_cannot_be_undone(self):
        css = {"http://x.test/i.css": (b".a{content:\"</style><img src=x onerror=alert(1)>\"}", "text/css")}
        html = ("<a href='/x\"onmouseover=\"alert(1)'>a</a>"
                '<svg><a xlink:href="javascript:alert(2)"><text>t</text></a>'
                '<a href="/l"><animate attributeName="href" values="javascript:alert(3)"/></a></svg>'
                '<style>@import "i.css";</style>')
        _, out = self.freeze(html, fetch=lambda u: css[u])
        self.assertNotRegex(out, r"(?i)\sonmouseover\s*=")
        self.assertIn('data-href="/x&quot;onmouseover=&quot;alert(1)"', out)
        self.assertNotIn("xlink:href", out)
        self.assertNotIn("<animate", out)
        self.assertEqual(out.lower().count("</style"), 1)
        self.assertIn("<\\/style>", out)

    def test_srcset_fallback_picks_the_largest_real_candidate(self):
        got = []

        def fetch(u):
            got.append(u)
            return PNG_1PX, "image/png"
        self.freeze('<img src="data:image/gif;base64,R0lGOD" srcset="/hero-800.png 800w, /hero-1600.png 1600w">'
                    '<img srcset="https://res.cloudinary.com/u/w_400,h_300,c_fill/hero.png 1x, '
                    'https://res.cloudinary.com/u/w_800,h_600,c_fill/hero.png 2x">', fetch=fetch)
        self.assertEqual(got, ["http://x.test/hero-1600.png",
                               "https://res.cloudinary.com/u/w_800,h_600,c_fill/hero.png"])

    def test_declared_charset_becomes_utf8(self):
        _, out = self.freeze('<html><head><meta charset="windows-1252"></head><body>Café</body></html>')
        self.assertIn('<meta charset="utf-8">', out)
        self.assertNotIn("windows-1252", out)

    def test_import_with_nested_supports(self):
        css = {"http://x.test/a.css": (b".a{color:red}", "text/css")}
        _, out = self.freeze('<style>@import url("a.css") supports(selector(:has(a))) screen;</style>',
                             fetch=lambda u: css[u])
        self.assertIn("@supports (selector(:has(a))){", out)
        self.assertIn("@media screen{", out)
        self.assertNotIn("@media supports", out)

if __name__ == "__main__":
    unittest.main()
