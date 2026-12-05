"""Tests for artifacts_core.templates: capture real screens into a project template, scaffold
new artifacts from it, and lint artifacts with check(). A fake "product" is served on 127.0.0.1."""

import functools
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from artifacts_core import decisions, flow, provenance, shots, store, templates  # noqa: E402

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2a5e8e80000000049454e44ae426082")

APP_CSS = "body{margin:0;font-family:system-ui} .logo{background:url(../img/logo.png)}\n"

PAGES = {
    "orders": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Orders</title>
<link rel="stylesheet" href="/static/app.css"><script src="/static/app.js"></script></head>
<body class="shell"><div class="logo"></div><img src="/img/logo.png" alt="logo">
<a href="/app/customer.html">Customer</a><h1>Orders</h1></body></html>""",
    "customer": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Customer card</title>
<link rel="stylesheet" href="/static/app.css"></head>
<body><div class="logo"></div><a href="/app/orders.html">Back</a><h1>Customer</h1></body></html>""",
    "live": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Loading</title>
<link rel="stylesheet" href="/static/app.css"></head>
<body><div id="root"></div>
<script>document.title = "Dashboard";
document.getElementById("root").innerHTML = '<h1 class="rendered">Rendered by JS</h1>';</script>
</body></html>""",
}

FILES = {
    "/static/app.css": (APP_CSS.encode(), "text/css"),
    "/static/app.js": (b"console.log(1)", "application/javascript"),
    "/img/logo.png": (PNG_1PX, "image/png"),
}
for _n, _t in PAGES.items():
    FILES[f"/app/{_n}.html"] = (_t.encode(), "text/html; charset=utf-8")


FILES["/login.html"] = (b"<!doctype html><html><head><title>Sign in</title></head><body><form>Sign in</form>"
                        b"</body></html>", "text/html")
FILES["/app/"] = (b"<!doctype html><title>App</title><p>home</p>", "text/html")
REDIRECTS = {"/go/orders": "/login.html", "/app": "/app/"}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in REDIRECTS:
            self.send_response(302)
            self.send_header("Location", REDIRECTS[path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path not in FILES:
            self.send_error(404)
            return
        body, ctype = FILES[path]
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _serve():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)  # the kernel picks a free port
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, t


class TemplatesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.thread = _serve()
        cls.origin = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(5)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.env = mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": str(self.data)})
        self.env.start()
        # the fake product is served by this test process: never take its cwd for the product repo
        self.no_listener = mock.patch.object(provenance, "listener_cwd", return_value=None)
        self.no_listener.start()
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self.no_listener.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers ------------------------------------------------------------------------------

    def saved_page(self, name):
        """A page 'saved from the browser': the rendered html written to a local file."""
        p = self.tmp / "saved" / f"{name}.html"
        p.parent.mkdir(exist_ok=True)
        p.write_text(PAGES[name], encoding="utf-8")
        return p

    def capture_two(self, project="shop"):
        templates.init(project, title="Shop")
        r1 = templates.capture(project, "orders", html_path=self.saved_page("orders"),
                               base_url=f"{self.origin}/app/orders.html")
        r2 = templates.capture(project, "customer", html_path=self.saved_page("customer"),
                               base_url=f"{self.origin}/app/customer.html")
        return r1, r2

    def codes(self, artifact_id):
        return [i["code"] for i in templates.check(artifact_id)]

    def artifact_id(self, folder):
        return store.find_by_path(folder)


class InitListGetTests(TemplatesTestCase):
    def test_init_creates_manifest_notes_and_registers(self):
        t = templates.init("Shop", title="Shop app")
        folder = self.data / "templates" / "shop"
        self.assertEqual(Path(t["path"]), folder)
        tm = json.loads((folder / "template.json").read_text())
        self.assertEqual((tm["schema"], tm["project"], tm["title"], tm["screens"]), (1, "shop", "Shop app", []))
        notes = (folder / "NOTES.md").read_text()
        for heading in ("## Design tokens", "## Components", "## Layout rules", "## Do / Don't",
                        "## How screens were captured"):
            self.assertIn(heading, notes)
        self.assertEqual(store.get_template_path("shop"), folder)
        self.assertEqual([x["project"] for x in templates.list()], ["shop"])
        # idempotent: notes edited by an agent survive a second init
        (folder / "NOTES.md").write_text("custom\n")
        templates.init("shop")
        self.assertEqual((folder / "NOTES.md").read_text(), "custom\n")
        self.assertEqual(templates.get("shop")["title"], "Shop app")

    def test_get_unknown_project(self):
        with self.assertRaises(store.NotFound):
            templates.get("nothing")

    def test_custom_dir_and_one_template_per_project(self):
        custom = self.tmp / "elsewhere" / "tpl"
        templates.init("shop", dir=custom)
        self.assertEqual(store.get_template_path("shop"), custom.absolute())
        self.assertTrue((custom / "template.json").is_file())
        self.assertEqual(templates.list()[0]["path"], str(custom.absolute()))
        with self.assertRaises(templates.TemplateError):
            templates.init("shop", dir=self.tmp / "other")
        templates.capture("shop", "orders", html_path=self.saved_page("orders"),
                          base_url=f"{self.origin}/app/orders.html")
        self.assertTrue((custom / "orders.html").is_file())


class CaptureTests(TemplatesTestCase):
    def test_capture_html_path_freezes_and_records(self):
        r1, r2 = self.capture_two()
        folder = self.data / "templates" / "shop"
        self.assertEqual(r1["failed"], [])
        self.assertGreaterEqual(r1["assets"], 2)
        for key in ("html_path", "assets", "bytes", "failed", "warnings", "file", "title"):
            self.assertIn(key, r1)
        html = (folder / "orders.html").read_text()
        self.assertIn('name="artifact-frozen"', html)
        self.assertNotIn("<script", html)
        self.assertNotIn(self.origin + "/static", html)
        self.assertTrue(any((folder / "assets").rglob("*.css")))
        t = templates.get("shop")
        self.assertEqual([s["name"] for s in t["screens"]], ["orders", "customer"])
        s = t["screens"][1]
        self.assertEqual(s["title"], "Customer card")
        self.assertEqual(s["source"], f"{self.origin}/app/customer.html")
        self.assertEqual(s["viewport"], [1440, 900])
        self.assertTrue(s["captured_at"])
        self.assertTrue(s["exists"])

    def test_recapture_replaces_in_place_and_keeps_order(self):
        self.capture_two()
        templates.capture("shop", "orders", html_path=self.saved_page("orders"),
                          base_url=f"{self.origin}/app/orders.html", title="All orders")
        t = templates.get("shop")
        self.assertEqual([s["name"] for s in t["screens"]], ["orders", "customer"])
        self.assertEqual(t["screens"][0]["title"], "All orders")

    def test_capture_argument_errors_and_auto_init(self):
        with self.assertRaises(templates.TemplateError):
            templates.capture("shop", "x")
        with self.assertRaises(templates.TemplateError):
            templates.capture("shop", "x", html_path=self.saved_page("orders"))
        with self.assertRaises(templates.TemplateError):
            templates.capture("shop", "x", url="http://a", html_path="b", base_url="c")
        r = templates.capture("fresh", "orders.html", html_path=self.saved_page("orders"),
                              base_url=f"{self.origin}/app/orders.html")
        self.assertEqual(r["name"], "orders")
        self.assertEqual([s["name"] for s in templates.get("fresh")["screens"]], ["orders"])

    def test_failed_assets_reported(self):
        p = self.tmp / "broken.html"
        p.write_text('<!doctype html><html><head><link rel="stylesheet" href="/nope.css"></head>'
                     '<body><img src="/missing.png"></body></html>')
        r = templates.capture("shop", "broken", html_path=p, base_url=f"{self.origin}/app/x.html")
        self.assertEqual(len(r["failed"]), 2)

    def test_capture_url_with_chrome(self):
        if not shots.find_chrome():
            self.skipTest("Chrome not available")
        r = templates.capture("shop", "live", url=f"{self.origin}/app/live.html", wait_ms=1500)
        html = Path(r["html_path"]).read_text()
        self.assertIn("Rendered by JS", html)
        self.assertNotIn("<script", html)
        self.assertEqual(r["title"], "Dashboard")
        self.assertEqual(templates.get("shop")["screens"][0]["source"], f"{self.origin}/app/live.html")

    def test_remove_screen(self):
        self.capture_two()
        folder = self.data / "templates" / "shop"
        t = templates.remove_screen("shop", "orders")
        self.assertEqual([s["name"] for s in t["screens"]], ["customer"])
        self.assertFalse((folder / "orders.html").exists())
        self.assertTrue((folder / "customer.html").exists())
        self.assertTrue(any((folder / "assets").rglob("*.css")))  # shared assets stay
        with self.assertRaises(store.NotFound):
            templates.remove_screen("shop", "orders")


class ScaffoldTests(TemplatesTestCase):
    def test_scaffold_all_screens_en(self):
        self.capture_two()
        target = templates.scaffold("refunds", project="shop", title="Refunds", dir=self.work)
        self.assertEqual(target, self.work / "refunds")
        names = sorted(p.name for p in target.iterdir())
        self.assertEqual(names, ["1-orders.html", "2-customer.html", "artifact.json", "assets", "decisions.md"])
        # the only modification: the marker right after <body ...>
        src = (self.data / "templates" / "shop" / "orders.html").read_text()
        out = (target / "1-orders.html").read_text()
        mark = "<!-- artifact: built from template shop/orders; mark new elements with data-new -->"
        self.assertEqual(out.replace(mark, "", 1), src)
        self.assertIn('<body class="shell">' + mark, out)
        # relative asset paths still resolve in the flat layout
        for _kind, ref in templates._refs(out):
            local = templates._local_path(ref)
            if local and not local.endswith(".html"):
                self.assertTrue((target / local).is_file(), ref)
        # registered, manifest, flow order
        aid = self.artifact_id(target)
        self.assertEqual(aid, "refunds")
        self.assertIn("refunds", [a.id for a in store.all_artifacts()])
        m = json.loads((target / "artifact.json").read_text())
        self.assertEqual(m["template"], {"project": "shop", "screens": ["orders", "customer"]})
        self.assertEqual((m["status"], m["project"], m["title"]), ("draft", "shop", "Refunds"))
        self.assertNotIn("kanban", m)
        d = flow.describe(target, m)
        self.assertEqual([s["key"] for s in d["screens"]], ["1-orders.html", "2-customer.html"])
        self.assertEqual(d["screens"][1]["title"], "Customer card")
        # decisions skeleton parses and round-trips
        text = (target / "decisions.md").read_text()
        doc = decisions.parse(text)
        self.assertEqual([b.key for b in doc.blocks], ["D1"])
        self.assertEqual((doc.total, doc.answered), (1, 0))
        self.assertTrue(doc.blocks[0].has_text)
        self.assertEqual(len(doc.blocks[0].options), 2)
        checked = decisions.apply(text, "D1", option_index=0, checked=True)
        self.assertEqual(decisions.parse(checked).answered, 1)
        self.assertEqual(decisions.apply(checked, "D1", option_index=0, checked=False), text)
        written = decisions.apply(text, "D1", text_value="ok")
        self.assertEqual(decisions.apply(written, "D1", text_value=""), text)
        self.assertEqual(self.codes(aid), ["placeholder-decisions"])  # the example D1 is still there

    def test_scaffold_selected_screens_es_with_card(self):
        self.capture_two()
        target = templates.scaffold("reembolsos", project="shop", title="Reembolsos", dir=self.work,
                                    screens=["customer"], card="shop:t_ab12", lang="es")
        self.assertTrue((target / "1-customer.html").is_file())
        self.assertFalse((target / "2-orders.html").exists())
        self.assertTrue((target / "decisiones.md").is_file())
        self.assertFalse((target / "decisions.md").exists())
        doc = decisions.load(target)
        self.assertEqual(doc.file, "decisiones.md")
        self.assertEqual(doc.total, 1)
        self.assertEqual(doc.blocks[0].options[0].label, "Recomendación")
        m = json.loads((target / "artifact.json").read_text())
        self.assertEqual(m["kanban"], {"board": "shop", "task_id": "t_ab12"})
        self.assertEqual(m["template"]["screens"], ["customer"])
        # comma-separated string works too
        t2 = templates.scaffold("two", project="shop", title="Two", dir=self.work, screens="customer,orders")
        self.assertEqual(sorted(p.name for p in t2.glob("*.html")), ["1-customer.html", "2-orders.html"])

    def test_scaffold_errors(self):
        self.capture_two()
        (self.work / "busy").mkdir()
        (self.work / "busy" / "x.txt").write_text("x")
        with self.assertRaises(templates.TargetNotEmpty):
            templates.scaffold("busy", project="shop", title="Busy", dir=self.work)
        self.assertEqual((self.work / "busy" / "x.txt").read_text(), "x")
        (self.work / "empty").mkdir()
        templates.scaffold("empty", project="shop", title="Empty", dir=self.work)  # an empty folder is fine
        with self.assertRaises(templates.TemplateError):
            templates.scaffold("bad", project="shop", title="Bad", dir=self.work, screens=["nope"])
        with self.assertRaises(templates.TemplateError):
            templates.scaffold("card", project="shop", title="Card", dir=self.work, card="no-colon")
        self.assertFalse((self.work / "bad").exists())

    def test_more_than_six_screens_need_a_list(self):
        templates.init("big")
        for i in range(7):
            templates.capture("big", f"s{i}", html_path=self.saved_page("customer"),
                              base_url=f"{self.origin}/app/customer.html")
        with self.assertRaises(templates.TemplateError):
            templates.scaffold("x", project="big", title="X", dir=self.work)
        t = templates.scaffold("x", project="big", title="X", dir=self.work, screens=["s6", "s0"])
        self.assertEqual(sorted(p.name for p in t.glob("*.html")), ["1-s6.html", "2-s0.html"])

    def test_target_from_artifacts_dir_and_cwd(self):
        self.capture_two()
        templates.init("shop", artifacts_dir=self.tmp / "repo" / "mockups")
        t = templates.scaffold("a", project="shop", title="A")
        self.assertEqual(t, (self.tmp / "repo" / "mockups" / "a").absolute())
        cwd = os.getcwd()
        os.chdir(self.work)
        try:
            t2 = templates.scaffold("b", project="none", title="B")
        finally:
            os.chdir(cwd)
        self.assertEqual(t2, (self.work / "artifacts" / "b").absolute())

    def test_project_without_template_gets_starter_screen(self):
        target = templates.scaffold("idea", project="newapp", title="Idea", dir=self.work)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["1-screen.html", "artifact.json", "decisions.md"])
        html = (target / "1-screen.html").read_text()
        self.assertIn("has no template yet", html)
        self.assertIn("<h1>Idea</h1>", html)
        m = json.loads((target / "artifact.json").read_text())
        self.assertNotIn("template", m)
        self.assertEqual(self.codes("idea"), ["placeholder-decisions"])

    def test_slug_collision_gets_unique_id(self):
        self.capture_two()
        templates.scaffold("dup", project="shop", title="Dup", dir=self.work)
        t2 = templates.scaffold("dup", project="shop", title="Dup", dir=self.work / "second")
        self.assertEqual(self.artifact_id(t2), "dup-2")


class CheckTests(TemplatesTestCase):
    def setUp(self):
        super().setUp()
        self.capture_two()
        self.target = templates.scaffold("lint", project="shop", title="Lint", dir=self.work)
        self.aid = self.artifact_id(self.target)

    def write(self, name, text):
        (self.target / name).write_text(text, encoding="utf-8")

    def test_clean(self):
        self.assertEqual(self.codes(self.aid), ["placeholder-decisions"])
        self.write("decisions.md", "# Decisions: Lint\n\n### D1. Pick a plan\n- [ ] **Monthly**\n- [ ] **Yearly**\n")
        self.assertEqual(templates.check(self.aid), [])

    def test_placeholder_decisions_in_spanish(self):
        target = templates.scaffold("es", project="shop", title="Es", dir=self.work / "es", lang="es")
        self.assertIn("placeholder-decisions", self.codes(self.artifact_id(target)))

    def test_issue_shape(self):
        self.write("3-new.html", "<html><body><a href='9-missing.html'>Next</a></body></html>")
        issues = templates.check(self.aid)
        self.assertTrue(issues)
        for i in issues:
            self.assertEqual(set(i), {"level", "code", "message"})
            self.assertIn(i["level"], ("error", "warn"))

    def test_broken_link_and_missing_asset(self):
        text = (self.target / "1-orders.html").read_text()
        text = text.replace("</h1>", '</h1><a href="7-gone.html">Next</a><a href="/root.html">x</a>'
                                     '<img src="assets/none.png"><a href="#">ok</a>'
                                     '<a href="mailto:a@b.c">m</a><a href="2-customer.html?x=1#y">ok</a>')
        self.write("1-orders.html", text)
        issues = templates.check(self.aid)
        broken = [i for i in issues if i["code"] == "broken-link"]
        self.assertEqual(len(broken), 2)
        self.assertTrue(all(i["level"] == "error" for i in broken))
        self.assertIn("7-gone.html", broken[0]["message"])
        self.assertEqual([i["level"] for i in issues if i["code"] == "missing-asset"], ["warn"])

    def test_missing_screen_from_manifest(self):
        m = json.loads((self.target / "artifact.json").read_text())
        m["screens"] = [{"key": "1-orders.html"}, {"key": "5-ghost.html"}]
        (self.target / "artifact.json").write_text(json.dumps(m))
        issues = templates.check(self.aid)
        self.assertIn(("error", "missing-screen"), [(i["level"], i["code"]) for i in issues])

    def test_no_screens(self):
        for p in self.target.glob("*.html"):
            p.unlink()
        self.assertIn("no-screens", self.codes(self.aid))

    def test_decisions_unparsable(self):
        (self.target / "decisions.md").write_bytes(b"# D\n\xff\xfe broken \x80\n")
        issues = templates.check(self.aid)
        self.assertIn(("error", "decisions-unparsable"), [(i["level"], i["code"]) for i in issues])

    def test_no_template(self):
        plain = self.work / "plain"
        plain.mkdir()
        (plain / "1-a.html").write_text("<html><head><title>A</title></head><body>a</body></html>")
        aid = store.add(plain, project="shop", title="Plain").id
        codes = [(i["level"], i["code"]) for i in templates.check(aid)]
        self.assertIn(("warn", "no-template"), codes)
        self.assertIn(("warn", "not-frozen"), codes)

    def test_data_next_lint_is_opt_in_and_skips_the_last_step(self):
        # no data-next anywhere: older artifacts are left alone
        self.assertNotIn("next-missing", self.codes(self.aid))
        self.write("1-a.html", "<html><head><title>A</title></head><body><button data-next=\"2-b.html\">Go</button></body></html>")
        self.write("2-b.html", "<html><head><title>B</title></head><body>b</body></html>")
        self.write("3-c.html", "<html><head><title>C</title></head><body>c</body></html>")
        msgs = [i["message"] for i in templates.check(self.aid) if i["code"] == "next-missing"]
        self.assertTrue(any(m.startswith("2-b.html") for m in msgs), msgs)  # not last, no data-next
        self.assertFalse(any(m.startswith("3-c.html") for m in msgs), msgs)  # last step: fine
        self.assertFalse(any(m.startswith("1-a.html") for m in msgs), msgs)

    def test_data_next_to_a_missing_screen(self):
        self.write("1-a.html", "<html><head><title>A</title></head><body><a data-next=\"9-gone.html\">Go</a></body></html>")
        issues = [i for i in templates.check(self.aid) if i["code"] == "next-broken"]
        self.assertEqual(len(issues), 1)
        self.assertIn("9-gone.html", issues[0]["message"])

    def test_notes_validation_and_normalisation(self):
        m = json.loads((self.target / "artifact.json").read_text())
        m["screens"] = [
            {"key": "1-orders.html", "notes": [{"tag": "nuevo", "id": "PQ-1", "text": "ok"}, "plain text"]},
            {"key": "2-customer.html", "notes": [{"tag": 3, "text": "x" * 700}, {"id": "no text"}, 5]},
        ]
        (self.target / "artifact.json").write_text(json.dumps(m))
        msgs = [i["message"] for i in templates.check(self.aid) if i["code"] == "notes-invalid"]
        self.assertFalse(any(x.startswith("1-orders.html") for x in msgs), msgs)
        self.assertEqual(len([x for x in msgs if x.startswith("2-customer.html")]), 4, msgs)
        shown = {s["key"]: s for s in store.get(self.aid).describe()["screens"]}
        self.assertEqual(shown["1-orders.html"]["notes"],
                         [{"tag": "nuevo", "id": "PQ-1", "text": "ok"}, {"tag": "", "id": "", "text": "plain text"}])
        self.assertEqual(len(shown["2-customer.html"]["notes"]), 1)
        self.assertEqual(len(shown["2-customer.html"]["notes"][0]["text"]), flow.NOTE_TEXT_MAX)

    def test_no_notes_is_fine(self):
        self.assertNotIn("notes-invalid", self.codes(self.aid))

    def test_floating_note_inside_a_screen_warns(self):
        text = (self.target / "1-orders.html").read_text()
        bad = '<details data-new data-note class="eq-note" style="position:fixed;right:16px;bottom:16px"><summary>N</summary></details>'
        self.write("1-orders.html", text.replace("</body>", bad + "</body>"))
        msgs = [i["message"] for i in templates.check(self.aid) if i["code"] == "floating-note"]
        self.assertEqual(len(msgs), 1)
        self.assertTrue(msgs[0].startswith("1-orders.html"))
        # an ordinary data-new element, or a fixed header, is not a note
        ok = '<div data-new>x</div><header style="position:fixed;top:0">h</header>'
        self.write("1-orders.html", text.replace("</body>", ok + "</body>"))
        self.assertNotIn("floating-note", self.codes(self.aid))

    def test_template_drift(self):
        templates.remove_screen("shop", "customer")
        issues = [i for i in templates.check(self.aid) if i["code"] == "template-drift"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["level"], "warn")
        self.assertIn("shop/customer", issues[0]["message"])

    def test_absolute_links(self):
        self.write("3-remote.html", '<!-- artifact: built from template shop/orders; mark new elements '
                                    'with data-new --><html><head>'
                                    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=X">'
                                    '<link rel="stylesheet" href="https://cdn.example.com/app.css"></head>'
                                    '<body><img src="https://cdn.example.com/a.png">'
                                    '<a href="https://example.com/page">external links are fine</a>'
                                    '<div style="background:url(https://fonts.gstatic.com/f.woff2)"></div>'
                                    '</body></html>')
        issues = [i for i in templates.check(self.aid) if i["code"] == "absolute-links"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["level"], "warn")
        self.assertIn("2 remote asset", issues[0]["message"])
        self.assertNotIn("fonts.googleapis", issues[0]["message"])

    def test_not_frozen(self):
        self.write("3-handmade.html", "<html><head><title>Hand</title></head><body>new</body></html>")
        issues = [i for i in templates.check(self.aid) if i["code"] == "not-frozen"]
        self.assertEqual(len(issues), 1)
        self.assertIn("3-handmade.html", issues[0]["message"])
        # a frozen page (meta only) passes, and so does a page with only the marker
        self.write("3-handmade.html", '<html><head><meta name="artifact-frozen" content="x"></head><body></body></html>')
        self.write("4-copy.html", "<html><body><!-- artifact: built from template shop/x; mark new "
                                  "elements with data-new --></body></html>")
        self.assertNotIn("not-frozen", self.codes(self.aid))

    def test_missing_folder_and_corrupt_manifest(self):
        (self.target / "artifact.json").write_text("{broken")
        self.assertIn("manifest-corrupt", self.codes(self.aid))
        shutil.rmtree(self.target)
        self.assertEqual(self.codes(self.aid), ["missing-folder"])


class HelperTests(unittest.TestCase):
    def test_inject_marker(self):
        mark = templates.marker("p", "n")
        self.assertEqual(templates.inject_marker('<HTML><BODY data-x="1">x</BODY>', "p", "n"),
                         f'<HTML><BODY data-x="1">{mark}x</BODY>')
        self.assertEqual(templates.inject_marker("<p>x</p>", "p", "n"), mark + "\n<p>x</p>")
        self.assertEqual(templates.inject_marker("<body><body>", "p", "n").count(mark), 1)

    def test_parse_card(self):
        self.assertEqual(templates.parse_card("b:t_1"), {"board": "b", "task_id": "t_1"})
        self.assertEqual(templates.parse_card({"board": "b", "task_id": "t_ab"}), {"board": "b", "task_id": "t_ab"})
        self.assertIsNone(templates.parse_card(None))
        for bad in ("b", ":t", "b:", "b:t", "--help:t_1", "B oard:t_1", "b:t_xyz", {"board": "b", "task_id": "t"}):
            with self.assertRaises(templates.TemplateError):
                templates.parse_card(bad)


class ReviewRegressionTests(TemplatesTestCase):
    """Findings from the review round: redirects, warnings, hostile template.json, asset copying."""

    def fake_dom(self, html="<!doctype html><html><head><title>Fake</title></head><body>x</body></html>",
                 extra_warning=None):
        calls = []

        def dump_dom(url, **kw):
            calls.append((url, kw))
            if extra_warning and kw.get("warnings") is not None:
                kw["warnings"].append(extra_warning)
            return html
        return calls, mock.patch.object(shots, "dump_dom", dump_dom)

    def test_capture_records_the_final_url_after_a_redirect(self):
        calls, patch = self.fake_dom()
        with patch:
            r = templates.capture("shop", "orders", url=f"{self.origin}/go/orders")
        self.assertTrue(any("redirected to " + f"{self.origin}/login.html" in w for w in r["warnings"]), r)
        (entry,) = templates.get("shop")["screens"]
        self.assertEqual(entry["source"], f"{self.origin}/login.html")
        self.assertEqual(entry["requested"], f"{self.origin}/go/orders")
        html = Path(r["html_path"]).read_text()
        self.assertIn(f'content="{self.origin}/login.html"', html)  # artifact-frozen marker: the real base
        # a trailing-slash redirect fixes the base URL quietly
        with patch:
            r = templates.capture("shop", "app", url=f"{self.origin}/app")
        self.assertFalse([w for w in r["warnings"] if "redirected" in w])
        self.assertEqual(templates.get("shop")["screens"][1]["source"], f"{self.origin}/app/")

    def test_capture_of_a_missing_page_is_an_error(self):
        calls, patch = self.fake_dom()
        with patch, self.assertRaises(templates.TemplateError) as ctx:
            templates.capture("shop", "gone", url=f"{self.origin}/nope")
        self.assertIn("HTTP 404", str(ctx.exception))
        self.assertEqual(calls, [])

    def test_capture_takes_no_browser_profile(self):
        with self.assertRaises(TypeError):
            templates.capture("shop", "orders", url=f"{self.origin}/go/orders", profile=str(self.tmp / "p"))

    def test_html_path_uses_the_declared_charset(self):
        p = self.tmp / "cp1252.html"
        p.write_bytes('<html><head><meta charset="windows-1252"><title>Café Año</title></head>'
                      '<body>Año – ok</body></html>'.encode("cp1252"))
        r = templates.capture("shop", "cafe", html_path=p, base_url=f"{self.origin}/app/x.html")
        self.assertEqual(r["title"], "Café Año")
        html = Path(r["html_path"]).read_text(encoding="utf-8")
        self.assertIn("Año – ok", html)
        self.assertIn('<meta charset="utf-8">', html)

    def test_hostile_template_manifest_cannot_escape_or_copy_local_files(self):
        self.capture_two()
        folder = Path(templates.get("shop")["path"])
        (self.tmp / "secret.txt").write_text("TOP-SECRET")
        tm = json.loads((folder / "template.json").read_text())
        tm["screens"] += [{"name": "home", "file": "../../secret.txt"},
                          {"name": "x/../../../escaped", "file": "orders.html"},
                          {"name": "abs", "file": str(self.tmp / "secret.txt")}]
        (folder / "template.json").write_text(json.dumps(tm))
        self.assertEqual([s["name"] for s in templates.get("shop")["screens"]], ["orders", "customer"])
        target = templates.scaffold("safe", project="shop", title="Safe", dir=self.work / "arts")
        self.assertEqual(sorted(p.name for p in target.glob("*.html")), ["1-orders.html", "2-customer.html"])
        for p in target.rglob("*"):
            if p.is_file():
                self.assertNotIn(b"TOP-SECRET", p.read_bytes())
        self.assertEqual([p.name for p in self.work.iterdir()], ["arts"])

    def test_scaffold_copies_only_the_assets_the_screens_use(self):
        self.capture_two()
        folder = Path(templates.get("shop")["path"])
        orphan = folder / "assets" / "files" / "0123456789ab.png"
        orphan.write_bytes(b"orphan from an old capture")
        hand = folder / "assets" / "brand" / "logo.svg"
        hand.parent.mkdir(parents=True)
        hand.write_text("<svg/>")
        target = templates.scaffold("lean", project="shop", title="Lean", dir=self.work)
        self.assertFalse((target / "assets" / "files" / "0123456789ab.png").exists())
        self.assertTrue((target / "assets" / "brand" / "logo.svg").is_file())
        for name in ("1-orders.html", "2-customer.html"):
            out = (target / name).read_text()
            for _kind, ref in templates._refs(out):
                local = templates._local_path(ref)
                if local and local.startswith("assets/"):
                    self.assertTrue((target / local).is_file(), ref)
        css = list((target / "assets" / "css").glob("*.css"))
        self.assertTrue(css)

    def test_scaffold_needs_at_least_one_screen(self):
        templates.init("empty")
        with self.assertRaises(templates.TemplateError) as ctx:
            templates.scaffold("e", project="empty", title="E", dir=self.work)
        self.assertIn("no screens yet", str(ctx.exception))
        self.capture_two()
        with self.assertRaises(templates.TemplateError) as ctx:
            templates.scaffold("e", project="shop", title="E", dir=self.work, screens=[])
        self.assertIn("choose at least one screen", str(ctx.exception))
        self.assertFalse((self.work / "e").exists())

    def test_refused_registration_leaves_nothing_behind(self):
        self.capture_two()
        with mock.patch.object(store, "add", side_effect=store.InvalidValue("refused: sensitive folder")):
            with self.assertRaises(store.StoreError):
                templates.scaffold("nope", project="shop", title="Nope", dir=self.work)
        self.assertFalse((self.work / "nope").exists())
        (self.work / "pre").mkdir()
        with mock.patch.object(store, "add", side_effect=store.InvalidValue("refused")):
            with self.assertRaises(store.StoreError):
                templates.scaffold("pre", project="shop", title="Pre", dir=self.work)
        self.assertEqual(list((self.work / "pre").iterdir()), [])

if __name__ == "__main__":
    unittest.main()
