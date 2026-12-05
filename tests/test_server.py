import http.client
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN_ROOT)

from artifacts_core import notify, paths, server, store  # noqa: E402

TAILNET = "box.tailnet.ts.net"

DECISIONS = """# Decisions: test

Mark `[x]` and write under **Write:**.

### C1. One plan per combo
Context of the block.
[ ] Recommendation: At most 1 plan.
[ ] Alternative: A $0 plan.
Write:

### C2. Discount
[ ] Recommendation: Fixed price.
[ ] Alternative: Total.
Write:
"""


def page(title, tag, links=()):
    a = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
    return (f"<!doctype html><html><head><title>{title}</title></head><body>"
            f'<div class="mock"><span class="tag">{tag}</span>{a}</div></body></html>')


def free_port():
    """A free loopback port chosen by the kernel (port 0), so concurrent test runs do not pick the same one."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerCase(unittest.TestCase):
    def setUp(self):
        # Tests run unfenced even from inside a kanban worker; FenceTests set the marker themselves.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.web = self.tmp / "web"
        self.web.mkdir()
        (self.web / "index.html").write_text(
            '<!doctype html><meta name="t" content="{{TOKEN}}"><meta name="l" content="{{LANG}}">'
            '<meta name="a" content="{{AUTHOR}}"><script src="/static/app.js"></script>', encoding="utf-8")
        (self.web / "app.js").write_text("console.log(1)")
        (self.web / "secret.py").write_text("x")
        self.folder = self.tmp / "acme-briefs" / "shop" / "maquetas" / "combos"
        self.folder.mkdir(parents=True)
        (self.folder / "1-list.html").write_text(page("Step 1 · List", "Step 1 of 2", [("2-create.html", "Next →")]))
        (self.folder / "2-create.html").write_text(page("Step 2 · Create", "Step 2 of 2", [("1-list.html", "← Back")]))
        (self.folder / "decisions.md").write_text(DECISIONS, encoding="utf-8")
        (self.folder / "build.py").write_text("print(1)")
        (self.folder / "notes.txt").write_text("notes")
        (self.folder / "data.json").write_text('{"token": "x"}')
        (self.folder / ".env").write_text("SECRET=1")
        (self.folder / ".hidden").mkdir()
        (self.folder / ".hidden" / "config").write_text("x")
        (self.folder / "assets").mkdir()
        (self.folder / "assets" / "app.css").write_text("body{}")
        (self.folder / "assets" / "notes.txt").write_text("asset notes")
        (self.folder / "assets" / "data.json").write_text('{"rows": []}')
        (self.folder / "assets" / "manual.pdf").write_bytes(b"%PDF-1.4\n")
        (self.folder / "assets" / "beep.mp3").write_bytes(b"ID3")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.html").write_text("TOP SECRET")
        (outside / "secret.txt").write_text("TOP SECRET")
        os.symlink(outside / "secret.html", self.folder / "escape.html")
        os.symlink(outside, self.folder / "linked")
        self.fake_out = self.tmp / "hermes-argv.jsonl"
        self.fake = self.tmp / "fake-hermes"
        self.fake.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            f"open({str(self.fake_out)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
        self.fake.chmod(0o755)
        store.add_root(self.tmp, data=self.data)
        self.aid = store.adopt(self.folder, data=self.data)
        paths.save_settings({"pin_notify_seconds": 0}, self.data)  # PinTests turn the debounce on themselves
        self.app = None
        self.start_app()

    def start_app(self, **kw):
        opts = dict(hosts=["127.0.0.1"], web_dir=self.web, hermes_bin=str(self.fake), quiet=True,
                    author="alice", lang="en", extra_hosts=[TAILNET], tailnet_name=TAILNET)
        opts.update(kw)
        for _ in range(20):
            self.app = server.App(self.data, port=free_port(), **opts)
            try:
                self.app.start()
                break
            except OSError:
                continue
        self.port = self.app.port
        self.token = self.app.token

    def tearDown(self):
        if self.app:
            self.app.shutdown()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, method, path, body=None, *, host=None, token=True, ctype="application/json",
                headers=None, raw=None, declared_length=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if method not in ("GET", "HEAD"):
            if token is True:
                h["X-Artifacts-Token"] = self.token
            elif token:
                h["X-Artifacts-Token"] = token
            if ctype:
                h["Content-Type"] = ctype
        h.update(headers or {})
        payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            conn.putheader(k, v)
        if declared_length is not None:
            conn.putheader("Content-Length", str(declared_length))
        elif payload is not None:
            conn.putheader("Content-Length", str(len(payload)))
        elif method not in ("GET", "HEAD"):
            conn.putheader("Content-Length", "0")
        conn.endheaders(payload)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            parsed = json.loads(data) if resp.getheader("Content-Type", "").startswith("application/json") else data
        except ValueError:
            parsed = data
        return resp.status, resp, parsed

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def rev(self):
        return self.get(f"/api/artifacts/{self.aid}")[2]["decisions"]["rev"]


class BasicApiTests(ServerCase):
    def test_health_and_server_json(self):
        st, resp, body = self.get("/api/health")
        self.assertEqual(st, 200)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["name"], "artifacts")
        self.assertEqual(body["version"], "0.1.0")
        self.assertEqual(body["pid"], os.getpid())
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        info = json.loads((self.data / "server.json").read_text())
        self.assertEqual((info["pid"], info["port"], info["host"], info["token"]),
                         (os.getpid(), self.port, "127.0.0.1", self.token))
        self.assertIn("started", info)
        self.app.shutdown()
        self.assertFalse((self.data / "server.json").exists())
        self.app = None

    def test_list(self):
        st, _, body = self.get("/api/artifacts")
        self.assertEqual(st, 200)
        self.assertEqual(set(body), {"artifacts", "projects", "templates"})
        a = body["artifacts"][0]
        for key in ("id", "title", "project", "status", "created", "updated", "path", "missing", "kanban",
                    "cover", "screens", "decisions", "comments", "versions", "template"):
            self.assertIn(key, a)
        self.assertEqual(a["id"], "shop-combos")
        self.assertEqual(a["project"], "acme")
        self.assertEqual(a["cover"], "/a/shop-combos/f/1-list.html")
        self.assertEqual(a["screens"], 2)
        self.assertEqual(a["decisions"], {"total": 2, "answered": 0})
        self.assertEqual(a["comments"], {"total": 0, "open": 0})
        self.assertEqual(a["versions"], 0)
        self.assertIsNone(a["kanban"])
        self.assertIsNone(a["template"])
        self.assertEqual(body["projects"], ["acme"])

    def test_list_survives_corrupt_registry_and_manifest(self):
        (self.folder / "artifact.json").write_text("{broken")
        st, _, body = self.get("/api/artifacts")
        self.assertEqual(st, 200)
        self.assertIn("artifact.json", body["artifacts"][0]["error"])
        (self.data / "registry.json").write_text("not json")
        st, _, body = self.get("/api/artifacts")
        self.assertEqual(st, 200)
        self.assertEqual(body["artifacts"], [])
        self.assertIn("corrupt", body["error"])

    def test_detail(self):
        st, _, body = self.get(f"/api/artifacts/{self.aid}")
        self.assertEqual(st, 200)
        a = body["artifact"]
        for key in ("id", "title", "project", "status", "created", "updated", "path", "kanban", "template",
                    "review", "layout", "viewports"):
            self.assertIn(key, a)
        self.assertEqual(a["viewports"], {"desktop": [1440, 900], "mobile": [390, 844]})
        self.assertEqual(a["layout"], {})
        self.assertEqual(body["base"], f"/a/{self.aid}/f/")
        self.assertEqual(body["screens"][0], {"key": "1-list.html", "url": f"/a/{self.aid}/f/1-list.html",
                                              "title": "List", "step": 1, "kind": "step", "label": "1",
                                              "compare_with": None, "notes": [], "next_to": None, "next_label": None,
                                              "prev_to": None, "prev_label": None})
        self.assertEqual(body["edges"], [{"from": "1-list.html", "to": "2-create.html", "kind": "next"}])
        dec = body["decisions"]
        self.assertEqual((dec["exists"], dec["file"], dec["total"], dec["answered"]), (True, "decisions.md", 2, 0))
        self.assertEqual(dec["rev"], str(os.stat(self.folder / "decisions.md").st_mtime_ns))
        self.assertEqual(dec["intro"], "Mark `[x]` and write under **Write:**.")
        self.assertEqual(dec["intro_text"], "Mark [x] and write under **Write:**.")
        self.assertEqual(dec["items"][0]["options"][0],
                         {"index": 0, "label": "Recommendation", "text": "At most 1 plan.", "checked": False})
        self.assertEqual(body["comments"], [])
        self.assertEqual(body["versions"], [])
        self.assertIsNone(body["version"])
        self.assertFalse(body["readonly"])
        self.assertEqual(body["links"], {"self": f"http://127.0.0.1:{self.port}/a/{self.aid}", "kanban": None})
        st, _, body = self.get("/api/artifacts/nope")
        self.assertEqual((st, body["error"]), (404, "not_found"))

    def test_shell_and_static(self):
        st, resp, body = self.get(f"/a/{self.aid}")
        self.assertEqual(st, 200)
        text = body.decode()
        self.assertIn(f'content="{self.token}"', text)
        self.assertIn('content="en"', text)
        self.assertIn('content="alice"', text)
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        for path in ("/", "/t/acme", f"/a/{self.aid}/"):
            self.assertEqual(self.get(path)[0], 200, path)
        st, resp, body = self.get("/static/app.js")
        self.assertEqual((st, body), (200, b"console.log(1)"))
        self.assertEqual(resp.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(self.get("/static/secret.py")[0], 403)
        st, resp, body = self.get(f"/a/{self.aid}/f/assets/app.css")
        self.assertEqual((st, resp.getheader("Content-Type")), (200, "text/css; charset=utf-8"))
        self.assertEqual(self.get(f"/a/{self.aid}/f/nothing.html")[0], 404)

    def test_json_and_txt_only_from_subfolders(self):
        base = f"/a/{self.aid}/f/"
        self.assertEqual(self.get(base + "notes.txt")[0], 403)
        self.assertEqual(self.get(base + "data.json")[0], 403)
        self.assertIn(self.get(base + "./data.json")[0], (403, 404))
        self.assertIn(self.get(base + "assets/../data.json")[0], (403, 404))
        self.assertEqual(self.get(base + "linked/../data.json")[0], 404)
        st, _, body = self.get(base + "assets/notes.txt")
        self.assertEqual((st, body), (200, b"asset notes"))
        self.assertEqual(self.get(base + "assets/data.json")[0], 200)

    def test_extra_media_types(self):
        st, resp, _ = self.get(f"/a/{self.aid}/f/assets/manual.pdf")
        self.assertEqual((st, resp.getheader("Content-Type")), (200, "application/pdf"))
        st, resp, _ = self.get(f"/a/{self.aid}/f/assets/beep.mp3")
        self.assertEqual((st, resp.getheader("Content-Type")), (200, "audio/mpeg"))
        for ext in (".eot", ".ogg", ".wav", ".m4a"):
            self.assertIsNotNone(server.content_type_for(Path("x" + ext)), ext)

    def test_shell_503_without_viewer(self):
        (self.web / "index.html").unlink()
        st, _, body = self.get("/")
        self.assertEqual(st, 503)
        self.assertEqual(body["error"], "viewer_missing")
        self.assertEqual(self.get("/api/health")[0], 200)


class SecurityTests(ServerCase):
    def test_static_path_safety(self):
        base = f"/a/{self.aid}/f/"
        cases = [
            base + "../../../outside/secret.txt",
            base + "%2e%2e/%2e%2e/%2e%2e/outside/secret.txt",
            base + "..%2F..%2F..%2Foutside%2Fsecret.txt",
            base + "assets/../../../../outside/secret.txt",
            base + ".env",
            base + ".hidden/config",
            base + "%2ehidden/config",
            base + "decisions.md",
            base + "artifact.json",
            base + "comments.json",
            base + "build.py",
            base + "escape.html",  # symlink to a file outside the folder
            base + "linked/secret.html",  # symlinked dir outside the folder
            "/static/../artifacts_core/server.py",
            "/static/%2e%2e/serve.py",
        ]
        for path in cases:
            st, _, body = self.get(path)
            self.assertIn(st, (403, 404), path)
            self.assertNotIn(b"TOP SECRET", body if isinstance(body, bytes) else json.dumps(body).encode(), path)
        (self.folder / "comments.json").write_text('{"comments":[]}')
        (self.folder / "artifact.json").write_text('{"schema":1}')
        self.assertEqual(self.get(base + "comments.json")[0], 403)
        self.assertEqual(self.get(base + "artifact.json")[0], 403)

    def test_host_header_check(self):
        self.assertEqual(self.get("/api/health", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/api/health", host="127.0.0.1")[0], 403)  # port required
        self.assertEqual(self.get("/api/health", host=f"127.0.0.1:{self.port + 1}")[0], 403)
        self.assertEqual(self.get("/", host=f"attacker.com:{self.port}")[0], 403)
        for ok in (f"localhost:{self.port}", f"LOCALHOST:{self.port}", f"[::1]:{self.port}",
                   f"{TAILNET}:{self.port}"):
            self.assertEqual(self.get("/api/health", host=ok)[0], 200, ok)
        st, _, body = self.get(f"/api/artifacts/{self.aid}", host=f"{TAILNET}:{self.port}")
        self.assertEqual(body["links"]["self"], f"http://{TAILNET}:{self.port}/a/{self.aid}")

    def test_mutation_guards(self):
        url = f"/api/artifacts/{self.aid}/comments"
        good = {"screen": "1-list.html", "viewport": "desktop", "x": 0.5, "y": 10, "text": "hello"}
        self.assertEqual(self.request("POST", url, good, token=False)[0], 403)
        self.assertEqual(self.request("POST", url, good, token="wrong")[0], 403)
        self.assertEqual(self.request("POST", url, good, ctype="text/plain")[0], 415)
        self.assertEqual(self.request("POST", url, good, ctype=None)[0], 415)
        self.assertEqual(self.request("POST", url, raw=b"{}", declared_length=1024 * 1024 + 1)[0], 413)
        self.assertEqual(self.request("POST", url, raw=b"{bad json")[0], 400)
        self.assertEqual(self.request("POST", url, raw=b"[1,2]")[0], 400)
        self.assertEqual(self.request("DELETE", f"{url}/c1", token=False)[0], 403)
        self.assertEqual(self.request("POST", url, good, ctype="application/json; charset=utf-8")[0], 200)
        st, resp, _ = self.request("OPTIONS", url, token=False)
        self.assertEqual(st, 403)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_cross_site_frames_and_subresources_are_refused(self):
        def fetch(path, site, mode, dest, method="GET", body=None):
            return self.request(method, path, body, headers={"Sec-Fetch-Site": site, "Sec-Fetch-Mode": mode,
                                                             "Sec-Fetch-Dest": dest})[0]

        shell, data_js = f"/a/{self.aid}", f"/a/{self.aid}/f/assets/app.css"
        self.assertEqual(fetch(shell, "cross-site", "navigate", "iframe"), 403)  # clickjacking
        self.assertEqual(fetch(data_js, "cross-site", "no-cors", "script"), 403)  # script inclusion
        self.assertEqual(fetch("/api/artifacts", "cross-site", "cors", "empty"), 403)
        self.assertEqual(fetch(f"/api/artifacts/{self.aid}/versions", "cross-site", "navigate", "document",
                               method="POST", body={}), 403)
        # a link opened from a chat or mail app is a cross-site top-level navigation: allowed
        self.assertEqual(fetch(shell, "cross-site", "navigate", "document"), 200)
        # the dashboard on another port of this host is same-site
        for site in ("same-site", "same-origin", "none"):
            self.assertEqual(fetch(shell, site, "navigate", "iframe"), 200, site)
            self.assertEqual(fetch(data_js, site, "no-cors", "style"), 200, site)
        st, resp, _ = self.get(shell)
        self.assertEqual(resp.getheader("Content-Security-Policy"),
                         f"frame-ancestors 'self' http://127.0.0.1:* http://localhost:* http://{TAILNET}:*")
        self.assertEqual(resp.getheader("Cross-Origin-Resource-Policy"), "same-site")
        st, resp, _ = self.get(data_js)
        self.assertIn("frame-ancestors", resp.getheader("Content-Security-Policy"))

    def test_identifier_segments_cannot_be_paths(self):
        outside = self.tmp / "tpl-outside"
        (outside / "sub").mkdir(parents=True)
        (outside / "template.json").write_text('{"title": "x"}')
        (outside / "private.html").write_text("TOP SECRET")
        (outside / "sub" / "conf.json").write_text('{"secret": "TOP SECRET"}')
        enc = str(outside).replace("/", "%2F")
        for path in (f"/t/{enc}/f/private.html", f"/t/{enc}/f/sub/conf.json", f"/api/templates/{enc}",
                     "/api/templates/..", f"/a/%2E%2E/f/x.html", "/t/%2E%2E/f/x.html"):
            st, _, body = self.get(path)
            self.assertEqual(st, 404, path)
            self.assertNotIn(b"TOP SECRET", body if isinstance(body, bytes) else json.dumps(body).encode(), path)

    def test_request_line_control_chars_are_not_logged_raw(self):
        self.app.quiet = False
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            conn = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            conn.sendall(b"GET /x\x1b]0;TITLE\x07\x1b[2J HTTP/1.1\r\nHost: evil:1\r\n\r\n")
            conn.recv(4096)
            conn.close()
            time.sleep(0.2)
        self.app.quiet = True
        self.assertIn("TITLE", err.getvalue())
        self.assertNotIn("\x1b", err.getvalue())
        self.assertNotIn("\x07", err.getvalue())

    def test_idle_connections_time_out(self):
        with mock.patch.object(server.Handler, "timeout", 0.5):
            conn = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            conn.sendall(f"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n".encode())  # no end
            start = time.monotonic()
            self.assertEqual(conn.recv(4096), b"")  # the server closed it
            self.assertLess(time.monotonic() - start, 4)
            conn.close()
        self.assertEqual(server.Handler.timeout, server.SOCKET_TIMEOUT)


class NetworkPolicyTests(unittest.TestCase):
    def test_address_kinds(self):
        for host, kind in (("127.0.0.1", "loopback"), ("::1", "loopback"), ("[::1]", "loopback"),
                           ("localhost", "loopback"), ("127.0.0.2", "loopback"), ("::ffff:127.0.0.1", "loopback"),
                           ("100.101.102.103", "tailnet"), ("fd7a:115c:a1e0::1", "tailnet"),
                           ("0.0.0.0", "lan"), ("::", "lan"), ("192.168.1.5", "lan"), ("10.0.0.9", "lan"),
                           ("100.128.0.1", "lan"), ("box.local", "lan")):
            self.assertEqual(server.address_kind(host), kind, host)

    def test_lan_binds_need_allow_lan(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        for hosts in (["0.0.0.0"], ["127.0.0.1", "192.168.1.5"], ["::"]):
            app = server.App(tmp, hosts=hosts, port=0, quiet=True)
            with self.assertRaises(server.BindRefused):
                app.start()
            self.assertEqual(app.servers, [])
        self.assertEqual(server.App(tmp, hosts=["127.0.0.1", "100.100.1.2"], port=0).check_hosts(),
                         {"127.0.0.1": "loopback", "100.100.1.2": "tailnet"})
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            kinds = server.App(tmp, hosts=["0.0.0.0"], port=0, allow_lan=True, quiet=True).check_hosts()
        self.assertEqual(kinds, {"0.0.0.0": "lan"})
        self.assertIn("WARNING", err.getvalue())

    def test_peer_address_must_match_the_socket(self):
        def check(kind, peer):
            h = server.Handler.__new__(server.Handler)
            h.server = mock.Mock(kind=kind)
            h.client_address = (peer, 1234)
            try:
                h._check_peer()
                return True
            except server.ApiError as exc:
                self.assertEqual(exc.status, 403)
                return False

        self.assertTrue(check("loopback", "127.0.0.1"))
        self.assertFalse(check("loopback", "10.0.0.9"))  # e.g. a spoofed Host from the LAN
        self.assertTrue(check("tailnet", "100.64.0.7"))
        self.assertTrue(check("tailnet", "127.0.0.1"))
        self.assertFalse(check("tailnet", "192.168.1.20"))
        self.assertTrue(check("lan", "192.168.1.20"))


class MutationTests(ServerCase):
    def test_decisions_post_and_conflict(self):
        dec = self.get(f"/api/artifacts/{self.aid}")[2]["decisions"]
        url = f"/api/artifacts/{self.aid}/decisions"
        st, _, body = self.request("POST", url, {"key": "C1", "option_index": 0, "checked": True, "rev": dec["rev"]})
        self.assertEqual(st, 200)
        new = body["decisions"]
        self.assertTrue(new["items"][0]["options"][0]["checked"])
        self.assertEqual(new["answered"], 1)
        self.assertNotEqual(new["rev"], dec["rev"])
        self.assertIn("[x] Recommendation: At most 1 plan.", (self.folder / "decisions.md").read_text())
        # stale rev -> 409 with the fresh document
        st, _, body = self.request("POST", url, {"key": "C1", "option_index": 1, "checked": True, "rev": dec["rev"]})
        self.assertEqual(st, 409)
        self.assertEqual(body["error"], "conflict")
        self.assertEqual(body["decisions"]["rev"], new["rev"])
        self.assertTrue(body["decisions"]["items"][0]["options"][0]["checked"])
        # exclusive check + text
        st, _, body = self.request("POST", url, {"key": "C1", "option_index": 1, "checked": True, "rev": new["rev"]})
        self.assertEqual([o["checked"] for o in body["decisions"]["items"][0]["options"]], [False, True])
        st, _, body = self.request("POST", url, {"key": "C2", "text": "line 1\n- [ ] line 2",
                                                 "rev": body["decisions"]["rev"]})
        self.assertEqual(st, 200)
        self.assertEqual(body["decisions"]["items"][1]["text"], "line 1\n- [ ] line 2")
        self.assertEqual(len(body["decisions"]["items"][1]["options"]), 2)
        self.assertEqual(self.request("POST", url, {"key": "C2", "text": "bad \udcff"})[0], 400)
        self.assertEqual(self.request("POST", url, {"key": "Z9", "text": "x"})[0], 404)
        self.assertEqual(self.request("POST", url, {"key": "C1", "option_index": 9, "checked": True})[0], 400)
        self.assertEqual(self.request("POST", url, {"key": "C1"})[0], 400)
        (self.folder / "decisions.md").read_bytes().decode("utf-8")

    def test_comments_crud(self):
        url = f"/api/artifacts/{self.aid}/comments"
        st, _, body = self.request("POST", url, {"screen": "1-list.html", "viewport": "mobile", "x": 0.42,
                                                 "y": 512, "text": "This is unclear"})
        self.assertEqual(st, 200)
        c = body["comment"]
        self.assertEqual((c["id"], c["author"], c["viewport"], c["x"], c["y"]), ("c1", "alice", "mobile", 0.42, 512))
        self.assertEqual(body["comments"], [c])
        self.request("POST", url, {"screen": "2-create.html", "viewport": "desktop", "x": 0.1, "y": 1, "text": "two"})
        st, _, body = self.request("PATCH", f"{url}/c1", {"reply": "Noted", "author": "hermes"})
        self.assertEqual(st, 200)
        self.assertEqual(body["comment"]["replies"][0]["author"], "hermes")
        st, _, body = self.request("PATCH", f"{url}/c1", {"resolved": True, "resolved_note": "done"})
        self.assertTrue(body["comment"]["resolved"])
        st, _, body = self.request("DELETE", f"{url}/c2")
        self.assertEqual(st, 200)
        self.assertEqual([x["id"] for x in body["comments"]], ["c1"])
        self.assertEqual(self.request("DELETE", f"{url}/c2")[0], 404)
        self.assertEqual(self.request("POST", url, {"screen": "a", "viewport": "tv", "text": "x"})[0], 400)
        self.assertEqual(self.request("POST", url, {"screen": "a", "text": "\ud800"})[0], 400)
        st, _, body = self.request("POST", url, {"screen": "1-list.html", "text": "three"})
        self.assertEqual(body["comment"]["id"], "c3")  # never reused
        detail = self.get(f"/api/artifacts/{self.aid}")[2]
        self.assertEqual([x["id"] for x in detail["comments"]], ["c1", "c3"])
        listed = self.get("/api/artifacts")[2]["artifacts"][0]
        self.assertEqual(listed["comments"], {"total": 2, "open": 1})

    def test_patch(self):
        url = f"/api/artifacts/{self.aid}"
        st, _, body = self.request("PATCH", url, {"title": "New combos", "layout": {"1-list.html": [0, 0]},
                                                  "kanban": {"board": "acme", "task_id": "t_ab12"}})
        self.assertEqual(st, 200)
        self.assertEqual(body["artifact"]["title"], "New combos")
        self.assertEqual(body["artifact"]["layout"], {"1-list.html": [0, 0]})
        self.assertEqual(body["artifact"]["kanban"], {"board": "acme", "task_id": "t_ab12"})
        self.assertEqual(body["links"]["kanban"], "http://127.0.0.1:9119/kanban?board=acme")
        self.assertTrue((self.folder / "artifact.json").exists())  # written lazily on first mutation
        st, _, body = self.request("PATCH", url, {"status": "review"})
        self.assertEqual(body["artifact"]["status"], "review")
        self.assertEqual([(v["n"], v["status"]) for v in body["versions"]], [(1, "review")])
        st, _, body = self.request("PATCH", url, {"status": "review"})  # already in review: no new version
        self.assertEqual([v["n"] for v in body["versions"]], [1])
        self.assertEqual(self.request("PATCH", url, {"status": "bogus"})[0], 400)
        self.assertEqual(self.request("PATCH", url, {"nothing": 1})[0], 400)
        self.assertEqual(self.request("PATCH", url, {"kanban": {"board": "--help", "task_id": "t_1"}})[0], 400)
        st, _, body = self.request("PATCH", url, {"kanban": None, "layout": None})
        self.assertIsNone(body["artifact"]["kanban"])
        self.assertEqual(body["artifact"]["layout"], {})

    def test_review_posts_kanban_comment(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        self.request("POST", f"/api/artifacts/{self.aid}/decisions",
                     {"key": "C1", "option_index": 0, "checked": True, "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/decisions", {"key": "C2", "text": "thinking", "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/comments",
                     {"screen": "2-create.html", "viewport": "desktop", "x": 0.3, "y": 40, "text": "Total is missing"})
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review",
                                   {"verdict": "changes", "note": "Almost there"})
        self.assertEqual(st, 200)
        for t in list(self.app.delivery_threads):  # the delivery runs in the background
            t.join(30)
        self.assertEqual([(d["channel"], d["ok"]) for d in notify.submissions(self.aid, self.app.data)[0]["delivery"]],
                         [("kanban", True)])
        self.assertEqual(body["artifact"]["status"], "changes")
        self.assertEqual(body["artifact"]["review"]["verdict"], "revise")  # the old name is accepted, stored new
        self.assertEqual(body["artifact"]["review"]["note"], "Almost there")
        self.assertEqual(body["artifact"]["review"]["author"], "alice")
        self.assertEqual(body["versions"][-1]["label"], "revise")
        lines = self.fake_out.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        argv = json.loads(lines[0])
        # options first, then "--" and the body: nothing in the body can be read as an option
        self.assertEqual(argv[:8], ["kanban", "--board", "acme", "comment", "t_ab12cd34", "--author", "artifacts", "--"])
        self.assertEqual(len(argv), 9)
        summary = argv[8]
        self.assertIn("Artifact review: Decisions: test", summary)  # title from the decisions H1
        self.assertIn("Send my changes", summary)
        self.assertIn("Version: v1", summary)
        self.assertIn("Almost there", summary)
        self.assertIn("C1. One plan per combo", summary)
        self.assertIn("Recommendation: At most 1 plan.", summary)
        self.assertIn("thinking", summary)
        self.assertIn("2-create.html · Total is missing", summary)
        self.assertIn(f"http://127.0.0.1:{self.port}/a/{self.aid}", summary)
        self.app.lang = "es"  # the summary follows the viewer language
        self.assertIn("Revisión de la maqueta: Decisions: test", self.app.review_summary(body))
        self.app.lang = "en"
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "approved"})
        self.assertEqual(body["artifact"]["status"], "approved")
        self.assertEqual(self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "meh"})[0], 400)

    def test_review_with_a_hand_written_bad_card_saves_the_verdict_only(self):
        m = json.loads((self.folder / "artifact.json").read_text()) if (self.folder / "artifact.json").exists() else {}
        m.update({"schema": 1, "kanban": {"board": "--help", "task_id": "--max-len=1"}})
        (self.folder / "artifact.json").write_text(json.dumps(m))
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "approved"})
        # the verdict is saved and kept in the inbox; the comment is refused, and the viewer is told
        self.assertEqual((st, body["artifact"]["status"]), (200, "approved"))
        for t in list(self.app.delivery_threads):
            t.join(30)
        self.assertEqual([(d["channel"], d["ok"]) for d in notify.submissions(self.aid, self.app.data)[0]["delivery"]],
                         [("kanban", False)])
        self.assertEqual(len(notify.submissions(self.aid, self.app.data)), 1)
        self.assertFalse(self.fake_out.exists())
        self.assertFalse(hasattr(self.app, "post_kanban_comment"))  # the only kanban path is notify.deliver

    def test_submission_carries_the_handoff_session(self):
        store.update_meta(self.aid, {}, self.app.data)
        def fn(m):
            m["handoff"] = {"at": "x", "cwd": "/w", "env": {"HERDR_PANE_ID": "w1:p2"}}
        art = store.get(self.aid, self.app.data)
        with store._manifest_lock(art.path, self.app.data):
            store._mutate_locked(art, fn, self.app.data)
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "revise"})
        self.assertEqual(st, 200, body)
        for t in list(self.app.delivery_threads):
            t.join(30)
        (sub,) = notify.submissions(self.aid, self.app.data)
        self.assertEqual(sub["handoff"]["env"], {"HERDR_PANE_ID": "w1:p2"})
        self.assertEqual(sub["waiting"], 0)

    def test_review_in_a_fenced_viewer_leaves_the_card_to_the_agent(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        with mock.patch.dict(os.environ, {"HERMES_DELEGATED_CHILD_CONTEXT": str(self.tmp / "kanban")}):
            st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "revise"})
            self.assertEqual(st, 200, body)
            for t in list(self.app.delivery_threads):
                t.join(30)
        (sub,) = notify.submissions(self.aid, self.app.data)
        self.assertEqual([(d["channel"], d["ok"], d.get("fenced")) for d in sub["delivery"]],
                         [("kanban", False, True)])
        self.assertTrue(sub["card_by_agent"])
        self.assertFalse(self.fake_out.exists())
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "approved"})
        for t in list(self.app.delivery_threads):
            t.join(30)
        last = notify.submissions(self.aid, self.app.data)[-1]
        self.assertEqual([(d["channel"], d["ok"]) for d in last["delivery"]], [("kanban", True)])
        self.assertFalse(last["card_by_agent"])

    def test_refused_review_snapshot_keeps_the_old_state(self):
        with mock.patch.object(store, "SNAPSHOT_MAX_BYTES", 10):
            st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/review", {"verdict": "approved"})
        self.assertEqual((st, body["error"]), (413, "snapshot_too_large"))
        detail = self.get(f"/api/artifacts/{self.aid}")[2]
        self.assertEqual((detail["artifact"]["status"], detail["artifact"]["review"], detail["versions"]),
                         ("draft", None, []))

    def test_versions_and_readonly_snapshot(self):
        self.request("POST", f"/api/artifacts/{self.aid}/comments",
                     {"screen": "1-list.html", "viewport": "desktop", "x": 0.5, "y": 5, "text": "before"})
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/versions", {"label": "first"})
        self.assertEqual(st, 200)
        self.assertEqual([(v["n"], v["label"]) for v in body["versions"]], [(1, "first")])
        # change the live folder after the snapshot
        (self.folder / "1-list.html").write_text(page("Step 1 · Changed", "Step 1 of 2"))
        self.request("POST", f"/api/artifacts/{self.aid}/decisions",
                     {"key": "C1", "option_index": 0, "checked": True, "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/comments",
                     {"screen": "1-list.html", "viewport": "desktop", "x": 0.5, "y": 5, "text": "after"})
        st, _, snap = self.get(f"/api/artifacts/{self.aid}?version=1")
        self.assertEqual(st, 200)
        self.assertTrue(snap["readonly"])
        self.assertEqual(snap["version"], 1)
        self.assertEqual(snap["base"], f"/a/{self.aid}/v/1/f/")
        self.assertEqual(snap["screens"][0]["url"], f"/a/{self.aid}/v/1/f/1-list.html")
        self.assertEqual(snap["screens"][0]["title"], "List")
        self.assertEqual(snap["decisions"]["answered"], 0)
        self.assertEqual([c["text"] for c in snap["comments"]], ["before"])
        st, _, html_body = self.get(f"/a/{self.aid}/v/1/f/1-list.html")
        self.assertEqual(st, 200)
        self.assertIn(b"Step 1 \xc2\xb7 List", html_body)
        self.assertEqual(self.get(f"/a/{self.aid}/v/1/f/comments.json")[0], 403)
        self.assertEqual(self.get(f"/a/{self.aid}/v/1/f/decisions.md")[0], 403)
        self.assertEqual(self.get(f"/a/{self.aid}/v/1/f/notes.txt")[0], 403)
        self.assertEqual(self.get(f"/a/{self.aid}/v/9/f/1-list.html")[0], 404)
        self.assertEqual(self.get(f"/api/artifacts/{self.aid}?version=9")[0], 404)
        self.assertEqual(self.get(f"/api/artifacts/{self.aid}?version=x")[0], 400)
        live = self.get(f"/api/artifacts/{self.aid}")[2]
        self.assertEqual(live["screens"][0]["title"], "Changed")
        self.assertFalse(live["readonly"])

    def test_templates_and_rescan(self):
        tdir = self.tmp / "tpl"
        (tdir / "assets").mkdir(parents=True)
        (tdir / "template.json").write_text(json.dumps({
            "schema": 1, "project": "acme", "title": "Acme", "updated": "2026-11-26T10:00:00-04:00",
            "screens": [{"name": "customer-card", "file": "customer-card.html", "title": "Customer card",
                         "viewport": [1440, 900], "source": "https://app.example.com/customers/1",
                         "captured_at": "2026-11-26T09:00:00-04:00"}]}))
        (tdir / "customer-card.html").write_text("<title>Card</title>")
        (tdir / "NOTES.md").write_text("rules")
        (tdir / "assets" / "fonts.json").write_text("{}")
        store.register_template("acme", tdir, data=self.data)
        st, _, body = self.get("/api/templates/acme")
        self.assertEqual(st, 200)
        self.assertEqual(body["artifact"]["status"], "template")
        self.assertTrue(body["readonly"])
        self.assertEqual(body["base"], "/t/acme/f/")
        s0 = body["screens"][0]
        self.assertEqual(s0["url"], "/t/acme/f/customer-card.html")
        self.assertEqual(s0["title"], "Customer card")
        self.assertEqual((s0["source"], s0["captured_at"]),
                         ("https://app.example.com/customers/1", "2026-11-26T09:00:00-04:00"))
        self.assertEqual(self.get("/t/acme/f/customer-card.html")[0], 200)
        self.assertEqual(self.get("/t/acme/f/NOTES.md")[0], 403)
        self.assertEqual(self.get("/t/acme/f/template.json")[0], 403)  # root .json: API only
        self.assertEqual(self.get("/t/acme/f/assets/fonts.json")[0], 200)
        self.assertEqual(self.get("/api/templates/nothing")[0], 404)
        listed = self.get("/api/artifacts")[2]
        self.assertEqual(listed["templates"], [{"project": "acme", "title": "Acme", "path": str(tdir), "screens": 1}])
        # rescan registered roots
        other = self.tmp / "roots" / "arcade" / "maquetas"
        other.mkdir(parents=True)
        (other / "01-a.html").write_text("<title>A</title>")
        store.add_root(self.tmp / "roots", data=self.data)
        st, _, body = self.request("POST", "/api/rescan", {})
        self.assertEqual(st, 200)
        self.assertIn("arcade", [a["id"] for a in body["artifacts"]])


class RoundsApiTests(ServerCase):
    """The flow a reviewer hit: answer, press «revise», and get a new round with only the open decisions."""

    def post_dec(self, body):
        return self.request("POST", f"/api/artifacts/{self.aid}/decisions", body)

    def test_revise_starts_round_two_and_the_agent_replies_show_up(self):
        base = f"/api/artifacts/{self.aid}"
        self.post_dec({"key": "C1", "option_index": 0, "checked": True})
        st, _, body = self.post_dec({"key": "C2", "text": "needs a settings screen"})
        self.assertEqual((body["decisions"]["round"], body["decisions"]["total"]), (1, 2))
        st, _, detail = self.request("POST", f"{base}/review", {"verdict": "revise", "note": "go"})
        self.assertEqual(st, 200)
        dec = detail["decisions"]
        self.assertEqual((dec["round"], dec["total"], dec["answered"], dec["open_total"]), (2, 0, 0, 0))
        self.assertEqual([i["round"] for i in dec["items"]], [1, 1])
        self.assertEqual(dec["needs_reply"], ["C2"])
        self.assertIn("C2", detail["artifact"]["review"]["note"] + "".join(dec["needs_reply"]))
        # a later save keeps the rounds (the panel replaces its decisions with this response)
        st, _, body = self.post_dec({"key": "C1", "option_index": 1, "checked": True})
        self.assertEqual((body["decisions"]["round"], body["decisions"]["items"][0]["round"]), (2, 1))
        # the agent replies, edits a screen and moves the artifact to review again
        store.add_decision_reply(self.aid, "C2", "done", "Screen 2 now has the settings", ["2-create.html"],
                                data=self.data)
        (self.folder / "2-create.html").write_text(page("Step 2 · Create", "changed"))
        store.set_status(self.aid, "review", self.data)
        detail = self.get(base)[2]
        self.assertEqual(detail["changes"]["version"], 2)
        self.assertEqual(detail["changes"]["screens"][0]["because"], [{"key": "C2", "status": "done"}])
        self.assertEqual(detail["decisions"]["items"][1]["replies"][0]["text"], "Screen 2 now has the settings")
        # the gallery counts only what is still open
        self.assertEqual(self.get("/api/artifacts")[2]["artifacts"][0]["decisions"], {"total": 0, "answered": 0})
        # the resolved decisions are history of the version, and the file documents them
        self.assertEqual([r["key"] for r in detail["changes"]["resolved"]], ["C1", "C2"])
        self.assertEqual(detail["changes"]["resolved"][1]["text"], "Screen 2 now has the settings")
        self.assertIn("What was done: Screen 2 now has the settings",
                      (self.folder / "decisions.md").read_text())


class EventsTests(ServerCase):
    def open_stream(self, status=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", f"/api/events?id={self.aid}", headers={"Host": f"127.0.0.1:{self.port}"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, status)
        if status == 200:
            self.assertTrue(resp.getheader("Content-Type").startswith("text/event-stream"))
        return conn, resp

    def read_event(self, resp, deadline=10):
        end = time.time() + deadline
        event, data = None, None
        while time.time() < end:
            line = resp.fp.readline().decode()
            if not line:
                break
            line = line.rstrip("\n")
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = json.loads(line.split(":", 1)[1])
            elif line == "" and event:
                return event, data
        self.fail("no event received")

    def test_sse_file_change_and_api_events(self):
        conn, resp = self.open_stream()
        try:
            time.sleep(0.3)
            self.assertEqual(self.app.hub.stream_count(), 1)
            p = self.folder / "2-create.html"
            p.write_text(p.read_text() + "<!-- change -->")
            event, data = self.read_event(resp)
            self.assertEqual(event, "change")
            self.assertEqual(data, {"kind": "files", "paths": ["2-create.html"]})
            self.request("POST", f"/api/artifacts/{self.aid}/comments",
                         {"screen": "1-list.html", "viewport": "desktop", "x": 0.5, "y": 5, "text": "x"})
            event, data = self.read_event(resp)
            self.assertEqual(data["kind"], "comments")
        finally:
            resp.close()
            conn.close()
        for _ in range(50):
            if self.app.hub.stream_count() == 0:
                break
            time.sleep(0.1)
        self.assertEqual(self.app.hub.stream_count(), 0)

    def test_stream_cap(self):
        with mock.patch.object(server, "MAX_STREAMS", 1):
            conn, resp = self.open_stream()
            try:
                time.sleep(0.2)
                conn2, resp2 = self.open_stream(status=503)
                conn2.close()
            finally:
                resp.close()
                conn.close()

    def test_events_unknown_id(self):
        self.assertEqual(self.get("/api/events?id=nope")[0], 404)
        self.assertEqual(self.get("/api/events")[0], 400)


class ProcessTests(unittest.TestCase):
    """serve.py as a real process: idle exit, refusing a second server, SIGTERM cleanup."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(5)
            for stream in (p.stdout, p.stderr):
                if stream:
                    stream.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def spawn(self, *args):
        cmd = [sys.executable, os.path.join(PLUGIN_ROOT, "serve.py"), "--data-dir", str(self.data), "--quiet", *args]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        return p

    def wait_server_json(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                info = json.loads((self.data / "server.json").read_text())
                if server.health_check("127.0.0.1", info["port"]):
                    return info
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.1)
        self.fail("server did not start")

    def test_idle_exit(self):
        port = free_port()
        p = self.spawn("--port", str(port), "--idle-exit", "0.02")  # 1.2 s
        self.wait_server_json()
        self.assertEqual(p.wait(20), 0)
        self.assertFalse((self.data / "server.json").exists())

    def test_refuses_second_server_and_sigterm_cleans_up(self):
        port = free_port()
        first = self.spawn("--port", str(port))
        info = self.wait_server_json()
        self.assertEqual(info["port"], port)
        second = self.spawn("--port", str(free_port()))
        out, _err = second.communicate(timeout=20)
        self.assertEqual(second.returncode, 3)
        self.assertIn(f"http://127.0.0.1:{port}", out)
        first.send_signal(signal.SIGTERM)
        self.assertEqual(first.wait(20), 0)
        self.assertFalse((self.data / "server.json").exists())

    def test_stale_server_json_is_replaced(self):
        paths.atomic_write_json(paths.server_json_path(self.data),
                                {"pid": 999999, "port": 18799, "host": "127.0.0.1", "token": "old"})
        p = self.spawn("--port", str(free_port()), "--idle-exit", "0.02")
        info = self.wait_server_json()
        self.assertNotEqual(info["token"], "old")
        self.assertEqual(p.wait(20), 0)

    def test_wildcard_host_is_refused_without_allow_lan(self):
        p = self.spawn("--host", "0.0.0.0", "--port", str(free_port()))
        _out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--allow-lan", err)
        self.assertFalse((self.data / "server.json").exists())


if __name__ == "__main__":
    unittest.main()
