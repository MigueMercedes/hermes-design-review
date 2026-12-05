"""Framed viewer: the Hermes Webapp shows the viewer in a sandboxed iframe WITHOUT allow-same-origin, so every
request the viewer makes arrives cross-site with ``Origin: null``. Those requests are accepted only under
``/ft/<frame token>/``; everything else keeps the old same-site rules (see server.Handler._check_fetch_site).
"""

import io
import json
import os
import shutil
import socket
import subprocess
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_server import ServerCase, TAILNET  # noqa: F401  (ServerCase has no tests of its own)

from artifacts_core import links, server  # noqa: E402

SHELL = ('<!doctype html><meta name="t" content="{{TOKEN}}"><meta name="artifacts-base" content="{{BASE}}">'
         '<link rel="stylesheet" href="{{BASE}}/static/app.css"><script src="{{BASE}}/static/app.js"></script>')

# What a sandboxed (opaque-origin) frame sends for each kind of request.
CROSS = {
    "fetch": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty",
              "Origin": "null"},
    "script": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "script"},
    "style": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "style"},
    "image": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"},
    "iframe": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
    "sse": {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty",
            "Origin": "null", "Accept": "text/event-stream"},
}


class FrameCase(ServerCase):
    def setUp(self):
        super().setUp()
        (self.web / "index.html").write_text(SHELL, encoding="utf-8")
        (self.web / "app.css").write_text("body{}")
        self.ft = self.app.frame_token
        self.pre = f"/ft/{self.ft}"

    def assert_no_cors(self, resp, what=""):
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"), what)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Methods"), what)

    def assert_framed_headers(self, resp, what=""):
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "null", what)
        self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer", what)
        # an opaque origin is cross-site to everything: no-cors loads need this
        self.assertEqual(resp.getheader("Cross-Origin-Resource-Policy"), "cross-origin", what)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Credentials"), what)
        # frame-ancestors would block the screens nested in the (opaque-origin) framed viewer; a mockup file
        # carries the screen sandbox policy (tests/test_sandbox.py), anything else no policy at all
        csp = resp.getheader("Content-Security-Policy")
        self.assertTrue(csp is None or csp.startswith("sandbox allow-scripts allow-forms;"), (what, csp))
        self.assertNotIn("frame-ancestors", csp or "", what)


class FrameTokenTests(FrameCase):
    def test_frame_token_in_server_json_private_and_distinct(self):
        info = json.loads((self.data / "server.json").read_text())
        self.assertEqual(info["frame_token"], self.ft)
        self.assertEqual(info["token"], self.token)
        self.assertNotEqual(self.ft, self.token)
        self.assertGreaterEqual(len(self.ft), 24)
        self.assertEqual(stat.S_IMODE(os.stat(self.data / "server.json").st_mode), 0o600)

    def test_framed_requests_with_valid_token_are_accepted_cross_site(self):
        cases = [
            (f"{self.pre}/a/{self.aid}", "iframe"),
            (f"{self.pre}", "iframe"),
            (f"{self.pre}/", "iframe"),
            (f"{self.pre}/static/app.js", "script"),
            (f"{self.pre}/static/app.css", "style"),
            (f"{self.pre}/api/artifacts", "fetch"),
            (f"{self.pre}/api/artifacts/{self.aid}", "fetch"),
            (f"{self.pre}/a/{self.aid}/f/assets/app.css", "style"),
            (f"{self.pre}/t/acme", "iframe"),
        ]
        for path, kind in cases:
            st, resp, _ = self.get(path, headers=CROSS[kind])
            self.assertEqual(st, 200, path)
            self.assert_framed_headers(resp, path)
        # a mockup screen never runs under /ft (it would read the frame token from its address): it is sent
        # to the screen prefix (tests/test_sandbox.py)
        st, resp, _ = self.get(f"{self.pre}/a/{self.aid}/f/1-list.html", headers=CROSS["iframe"])
        self.assertEqual(st, 302)
        self.assertEqual(resp.getheader("Location"), f"/sf/{self.app.screen_token}/a/{self.aid}/f/1-list.html")
        self.assert_framed_headers(resp)

    def test_wrong_or_missing_frame_token_is_403(self):
        bad = ["/ft/", "/ft", "/ft//api/health", "/ft/wrong/api/health", f"/ft/{self.ft}x/api/health",
               f"/ft/{self.ft[:-1]}/api/health", f"/ft/{self.token}/api/health",  # mutation token is not a frame token
               f"/ft/{self.ft.upper() if self.ft.upper() != self.ft else self.ft.lower()}/api/health",
               f"/ft/%2e%2e/api/health"]
        for path in bad:
            for headers in ({}, CROSS["fetch"]):
                st, resp, body = self.get(path, headers=headers)
                self.assertEqual(st, 403, path)
                self.assertEqual(body["error"], "bad_frame_token", path)
                self.assert_no_cors(resp, path)

    def test_cross_site_without_prefix_is_still_refused(self):
        for path, kind in ((f"/a/{self.aid}", "iframe"), ("/static/app.js", "script"),
                           ("/api/artifacts", "fetch"), (f"/a/{self.aid}/f/1-list.html", "iframe")):
            st, resp, body = self.get(path, headers=CROSS[kind])
            self.assertEqual((st, body["error"]), (403, "cross_site"), path)
            self.assert_no_cors(resp, path)

    def test_non_framed_responses_never_carry_cors(self):
        for path in ("/api/health", "/api/artifacts", f"/a/{self.aid}", "/static/app.js"):
            st, resp, _ = self.get(path, headers={"Origin": "null"})
            self.assertEqual(st, 200, path)
            self.assert_no_cors(resp, path)
            self.assertEqual(resp.getheader("Referrer-Policy"), "same-origin")
            self.assertEqual(resp.getheader("Cross-Origin-Resource-Policy"), "same-site")

    def test_acao_is_exactly_null_never_reflected_or_wildcard(self):
        for origin in ("null", "https://evil.example", "http://127.0.0.1:9119", None):
            headers = dict(CROSS["fetch"])
            if origin is None:
                headers.pop("Origin")
            else:
                headers["Origin"] = origin
            st, resp, _ = self.get(f"{self.pre}/api/health", headers=headers)
            self.assertEqual(st, 200)
            self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "null", origin)
            self.assertNotIn("*", resp.getheader("Access-Control-Allow-Origin"))
        # an error under a valid frame token is still readable by the frame
        st, resp, body = self.get(f"{self.pre}/api/artifacts/nope", headers=CROSS["fetch"])
        self.assertEqual((st, body["error"]), (404, "not_found"))
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "null")

    def test_framed_mutation_still_needs_the_mutation_token(self):
        url = f"{self.pre}/api/artifacts/{self.aid}/comments"
        good = {"screen": "1-list.html", "viewport": "desktop", "x": 0.5, "y": 10, "text": "framed"}
        for token in (False, "wrong", self.ft):
            st, resp, body = self.request("POST", url, good, token=token, headers=CROSS["fetch"])
            self.assertEqual((st, body["error"]), (403, "bad_token"), token)
        st, resp, body = self.request("POST", url, good, ctype="text/plain", headers=CROSS["fetch"])
        self.assertEqual(st, 415)
        st, resp, body = self.request("POST", url, good, headers=CROSS["fetch"])
        self.assertEqual(st, 200)
        self.assertEqual(body["comment"]["text"], "framed")
        self.assert_framed_headers(resp)
        cid = body["comment"]["id"]
        st, _, _ = self.request("DELETE", f"{url}/{cid}", token=False, headers=CROSS["fetch"])
        self.assertEqual(st, 403)
        st, _, _ = self.request("DELETE", f"{url}/{cid}", headers=CROSS["fetch"])
        self.assertEqual(st, 200)

    def test_preflight_only_with_a_valid_frame_token(self):
        pre = {**CROSS["fetch"], "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "content-type,x-artifacts-token"}
        url = f"/api/artifacts/{self.aid}/comments"
        st, resp, body = self.request("OPTIONS", self.pre + url, token=False, ctype=None, headers=pre)
        self.assertEqual(st, 204)
        self.assertEqual(body, b"")
        self.assert_framed_headers(resp)
        methods = {m.strip() for m in resp.getheader("Access-Control-Allow-Methods").split(",")}
        self.assertTrue({"GET", "POST", "PATCH", "DELETE"} <= methods)
        allowed = {x.strip().lower() for x in resp.getheader("Access-Control-Allow-Headers").split(",")}
        self.assertTrue({"x-artifacts-token", "content-type"} <= allowed)
        self.assertIsNotNone(resp.getheader("Access-Control-Max-Age"))
        # a preflight never changes anything
        self.assertEqual(self.get(f"/api/artifacts/{self.aid}")[2]["comments"], [])
        for path in (f"/ft/wrong{url}", url):
            st, resp, _ = self.request("OPTIONS", path, token=False, ctype=None, headers=pre)
            self.assertEqual(st, 403, path)
            self.assert_no_cors(resp, path)

    def test_host_check_runs_before_the_frame_token(self):
        for path in (f"{self.pre}/api/health", "/ft/wrong/api/health"):
            st, resp, body = self.get(path, host=f"evil.example:{self.port}", headers=CROSS["fetch"])
            self.assertEqual((st, body["error"]), (403, "bad_host"), path)
            self.assert_no_cors(resp, path)

    def test_peer_check_runs_before_the_frame_token(self):
        def refuse(self_):
            raise server.ApiError(403, "bad_peer", "nope")

        with mock.patch.object(server.Handler, "_check_peer", refuse):
            st, resp, body = self.get(f"{self.pre}/api/health", headers=CROSS["fetch"])
        self.assertEqual((st, body["error"]), (403, "bad_peer"))
        self.assert_no_cors(resp)

    def test_prefix_is_stripped_once(self):
        st, _, _ = self.get(f"{self.pre}{self.pre}/api/health", headers=CROSS["fetch"])
        self.assertNotEqual(st, 200)

    def test_framed_shell_references_prefixed_assets(self):
        st, resp, body = self.get(f"{self.pre}/a/{self.aid}", headers=CROSS["iframe"])
        self.assertEqual(st, 200)
        text = body.decode()
        self.assertIn(f'name="artifacts-base" content="{self.pre}"', text)
        self.assertIn(f'href="{self.pre}/static/app.css"', text)
        self.assertIn(f'src="{self.pre}/static/app.js"', text)
        self.assertIn(f'content="{self.token}"', text)
        self.assertNotIn('"/static/', text)
        # the plain shell has no prefix
        text = self.get(f"/a/{self.aid}")[2].decode()
        self.assertIn('name="artifacts-base" content=""', text)
        self.assertIn('src="/static/app.js"', text)
        self.assertNotIn("/ft/", text)

    def test_framed_sse_has_cors(self):
        conn = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            req = (f"GET {self.pre}/api/events?id={self.aid} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                   + "".join(f"{k}: {v}\r\n" for k, v in CROSS["sse"].items()) + "\r\n")
            conn.sendall(req.encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                head += chunk
            lines = head.split(b"\r\n\r\n", 1)[0].decode().split("\r\n")
            self.assertIn(" 200 ", lines[0] + " ")
            hdrs = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:])}
            self.assertEqual(hdrs.get("access-control-allow-origin"), "null")
            self.assertTrue(hdrs["content-type"].startswith("text/event-stream"))
        finally:
            conn.close()

    def test_frame_token_is_not_logged(self):
        self.app.quiet = False
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            self.get(f"{self.pre}/api/health", headers=CROSS["fetch"])
            self.get(f"/ft/{self.ft}zz/api/health")
            time.sleep(0.1)
        self.app.quiet = True
        self.assertIn("/ft/", err.getvalue())
        self.assertNotIn(self.ft, err.getvalue())

    def test_frame_url_from_the_running_server(self):
        self.assertEqual(links.frame_url(f"/a/{self.aid}", data=self.data),
                         f"http://127.0.0.1:{self.port}/ft/{self.ft}/a/{self.aid}")
        st, _, _ = self.get(links.frame_url(f"/a/{self.aid}", data=self.data).split(str(self.port), 1)[1],
                            headers=CROSS["iframe"])
        self.assertEqual(st, 200)

    def test_new_frame_token_per_start(self):
        old = self.ft
        self.app.shutdown()
        self.start_app()
        self.assertNotEqual(self.app.frame_token, old)
        self.assertEqual(self.get(f"/ft/{old}/api/health")[0], 403)


class RealShellTests(unittest.TestCase):
    """The shipped web/index.html: every absolute asset URL carries the {{BASE}} placeholder."""

    def test_index_html_assets_use_base(self):
        from tests import PLUGIN_ROOT

        html = (Path(PLUGIN_ROOT) / "web" / "index.html").read_text()
        self.assertIn('<meta name="artifacts-base" content="{{BASE}}">', html)
        import re

        for m in re.finditer(r'(?:src|href)="(/[^"]*)"', html):
            self.fail(f"absolute URL without {{{{BASE}}}}: {m.group(1)}")
        self.assertIn('src="{{BASE}}/static/app.js"', html)


class FrameUrlTests(unittest.TestCase):
    def test_frame_url(self):
        info = {"pid": 1, "port": 8797, "host": "127.0.0.1", "hosts": ["127.0.0.1"], "token": "T",
                "frame_token": "FT_abc-1"}
        self.assertEqual(links.frame_url("/a/shop-combos", info),
                         "http://127.0.0.1:8797/ft/FT_abc-1/a/shop-combos")
        self.assertEqual(links.frame_url("/a/shop-combos/f/1-list.html", info),
                         "http://127.0.0.1:8797/ft/FT_abc-1/a/shop-combos/f/1-list.html")
        self.assertEqual(links.frame_url("/t/acme", info), "http://127.0.0.1:8797/ft/FT_abc-1/t/acme")
        self.assertEqual(links.frame_url("/", info), "http://127.0.0.1:8797/ft/FT_abc-1/")
        # a wildcard listener is reached on loopback
        self.assertEqual(links.frame_url("/a/x", {**info, "host": "0.0.0.0"}),
                         "http://127.0.0.1:8797/ft/FT_abc-1/a/x")

    def test_frame_url_none(self):
        info = {"pid": 1, "port": 8797, "host": "127.0.0.1", "token": "T", "frame_token": "FT"}
        self.assertIsNone(links.frame_url("/a/x", {**info, "frame_token": None}))
        self.assertIsNone(links.frame_url("/a/x", {k: v for k, v in info.items() if k != "frame_token"}))
        self.assertIsNone(links.frame_url("/a/x", {**info, "frame_token": "bad/token"}))
        for bad in (None, "", "a/x", "//evil.example/x", "http://evil.example/a"):
            self.assertIsNone(links.frame_url(bad, info), bad)
        with tempfile.TemporaryDirectory() as tmp:  # no server running for this data dir
            self.assertIsNone(links.frame_url("/a/x", None, tmp))



UTIL_SCRIPT = r"""
const vm = require('vm');
const fs = require('fs');
function run(base, pushThrows, screens) {
  const calls = [];
  const fetched = [];
  const ctx = {
    console, setTimeout, clearTimeout,
    location: { pathname: (base || '') + '/a/x', search: '?viewport=mobile', origin: 'http://127.0.0.1:1' },
    history: {
      state: null,
      pushState(s, _, u) { if (pushThrows) throw new Error('SecurityError'); calls.push(['push', u]); },
      replaceState(s, _, u) { if (pushThrows) throw new Error('SecurityError'); calls.push(['replace', u]); },
    },
    document: { querySelector(sel) {
      const v = sel.includes('artifacts-base') ? base : sel.includes('artifacts-screens') ? (screens || '')
        : sel.includes('token') ? 'TOK' : '';
      return { getAttribute: () => v };
    } },
    localStorage: { getItem() { throw new Error('SecurityError'); }, setItem() { throw new Error('SecurityError'); } },
    fetch: async (u) => { fetched.push(u); return { ok: true, status: 200, json: async () => ({
      base: '/a/x/f/', screens: [{ url: '/a/x/f/1.html' }], artifacts: [{ cover: '/a/x/f/1.html' }, { cover: null }],
    }) }; },
  };
  ctx.window = ctx;
  ctx.t = (k) => k;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
  const AV = ctx.AV;
  const out = {
    base: AV.base, framed: AV.framed,
    urls: ['/api/artifacts', '/', 'rel.html', '//evil.example/x', 'http://x/y', AV.base + '/static/a.js'].map(AV.url),
    unbase: [AV.unbase((base || '') + '/a/x'), AV.unbase(base || '/'), AV.unbase('/a/y')],
    here: AV.here(),
    store: [AV.store.get('k', 'fallback'), AV.store.set('k', 1)],
  };
  out.screenBase = AV.screenBase;
  out.screenUrls = ['/a/x/f/1.html', (base || '') + '/a/x/f/1.html', 'rel.html', '//evil/x'].map(AV.screenUrl);
  out.unscreen = [AV.unscreen((screens || '') + '/a/x/f/1.html'), AV.unscreen((base || '') + '/a/y')];
  out.set = AV.setUrl('/a/x?screen=2#h', true);
  out.hereAfter = AV.here();
  out.calls = calls;
  return AV.api('GET', '/api/artifacts/x').then((data) => { out.data = data; out.fetched = fetched; return out; });
}
Promise.all([run('/ft/abc_D-1', false), run('/ft/abc_D-1', true), run('', false), run('/evil/x', false),
  run('/ft/abc_D-1', false, '/sf/SCR_1'), run('', false, '/sf/SCR_1'), run('', false, '/evil/SCR')])
  .then((r) => console.log(JSON.stringify(r)));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class UtilPrefixTests(unittest.TestCase):
    """web/util.js in a stubbed browser: URL prefixing, history fallback, storage that throws."""

    def test_util_prefix(self):
        from tests import PLUGIN_ROOT

        util = Path(PLUGIN_ROOT) / "web" / "util.js"
        res = subprocess.run(["node", "-e", UTIL_SCRIPT, str(util)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        framed, virtual, plain, bogus, framed_sf, plain_sf, bogus_sf = json.loads(res.stdout)
        # screens: framed from the screen prefix in both modes; the viewer's own `base` keeps the viewer prefix
        s = "/sf/SCR_1"
        for run in (framed_sf, plain_sf):
            self.assertEqual(run["screenBase"], s)
            self.assertEqual(run["screenUrls"], [s + "/a/x/f/1.html", s + "/a/x/f/1.html", "rel.html", "//evil/x"])
            self.assertEqual(run["unscreen"], ["/a/x/f/1.html", "/a/y"])
            self.assertEqual(run["data"]["screens"][0]["url"], s + "/a/x/f/1.html")
            self.assertEqual(run["data"]["artifacts"][0]["cover"], s + "/a/x/f/1.html")
        self.assertEqual(framed_sf["data"]["base"], "/ft/abc_D-1/a/x/f/")
        self.assertEqual(plain_sf["data"]["base"], "/a/x/f/")
        self.assertEqual(bogus_sf["screenBase"], "")  # not /sf/<token>: ignored
        self.assertEqual(bogus_sf["data"]["screens"][0]["url"], "/a/x/f/1.html")
        b = "/ft/abc_D-1"
        self.assertEqual((framed["base"], framed["framed"]), (b, True))
        self.assertEqual(framed["urls"], [b + "/api/artifacts", b + "/", "rel.html", "//evil.example/x",
                                          "http://x/y", b + "/static/a.js"])
        self.assertEqual(framed["unbase"], ["/a/x", "/", "/a/y"])
        self.assertEqual(framed["here"], {"pathname": "/a/x", "search": "?viewport=mobile"})
        self.assertEqual(framed["store"][0], "fallback")  # storage that throws degrades
        self.assertEqual(framed["calls"], [["push", b + "/a/x?screen=2#h"]])
        self.assertTrue(framed["set"])
        self.assertEqual(framed["fetched"], [b + "/api/artifacts/x"])
        self.assertEqual(framed["data"]["base"], b + "/a/x/f/")
        self.assertEqual(framed["data"]["screens"][0]["url"], b + "/a/x/f/1.html")
        self.assertEqual(framed["data"]["artifacts"][0]["cover"], b + "/a/x/f/1.html")
        self.assertIsNone(framed["data"]["artifacts"][1]["cover"])
        # history refused in an opaque frame: the route lives in memory
        self.assertFalse(virtual["set"])
        self.assertEqual(virtual["hereAfter"], {"pathname": "/a/x", "search": "?screen=2"})
        # not framed: nothing changes
        self.assertEqual((plain["base"], plain["framed"]), ("", False))
        self.assertEqual(plain["urls"][:3], ["/api/artifacts", "/", "rel.html"])
        self.assertEqual(plain["calls"], [["push", "/a/x?screen=2#h"]])
        self.assertEqual(plain["fetched"], ["/api/artifacts/x"])
        self.assertEqual(plain["data"]["base"], "/a/x/f/")
        # a base that is not /ft/<token> is ignored
        self.assertEqual(bogus["base"], "")


if __name__ == "__main__":
    unittest.main()
