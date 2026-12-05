import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifacts_core import paths, store  # noqa: E402

try:
    from tests import FIXTURES_DIR
except Exception:  # pragma: no cover
    FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def html(title="", body=""):
    return f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>"


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data = self.tmp / "data"
        self.env = mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": str(self.data),
                                                "HERMES_HOME": str(self.tmp / "hermes-home")})
        self.env.start()
        self.root = self.tmp / "root"
        self.root.mkdir()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mk(self, rel, files=None):
        d = self.root / rel
        d.mkdir(parents=True, exist_ok=True)
        for name, text in (files or {"1-a.html": html("Paso 1 · A")}).items():
            p = d / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return d

    def listing(self, folder):
        return sorted(str(p.relative_to(folder)) for p in Path(folder).rglob("*"))


class PathsTests(StoreTestCase):
    def test_data_dir_resolution(self):
        self.assertEqual(paths.data_dir(), self.data)
        self.assertEqual(paths.data_dir(self.tmp / "x"), self.tmp / "x")
        with mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": "", "HERMES_HOME": str(self.tmp / "hh")}):
            self.assertEqual(paths.data_dir(), self.tmp / "hh" / "plugin-data" / paths.APP_NAME)

    def test_legacy_data_dir_is_left_alone_while_the_id_is_unchanged(self):
        root = self.tmp / "hh" / "plugin-data"
        (root / "artifacts").mkdir(parents=True)
        (root / "artifacts" / "registry.json").write_text("{}")
        self.assertFalse(paths.migrate_legacy_data_dir(root, old="artifacts", new="artifacts"))
        self.assertTrue((root / "artifacts" / "registry.json").is_file())

    def test_migrate_moves_the_old_dir_once(self):
        root = self.tmp / "pd"
        (root / "artifacts" / "inbox").mkdir(parents=True)
        (root / "artifacts" / "registry.json").write_text('{"x": 1}')
        self.assertTrue(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        self.assertFalse((root / "artifacts").exists())
        self.assertEqual((root / "design-review" / "registry.json").read_text(), '{"x": 1}')
        self.assertTrue((root / "design-review" / "inbox").is_dir())
        # nothing left to move, and a second call is a no-op
        self.assertFalse(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))

    def test_migrate_replaces_an_empty_new_dir_but_never_merges(self):
        root = self.tmp / "pd"
        (root / "artifacts").mkdir(parents=True)
        (root / "artifacts" / "registry.json").write_text("old")
        (root / "design-review").mkdir()
        self.assertTrue(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        self.assertEqual((root / "design-review" / "registry.json").read_text(), "old")

        (root / "artifacts").mkdir()
        (root / "artifacts" / "registry.json").write_text("older")
        self.assertFalse(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        self.assertEqual((root / "design-review" / "registry.json").read_text(), "old")
        self.assertEqual((root / "artifacts" / "registry.json").read_text(), "older")

    def test_migrate_rebases_registered_paths_under_the_old_dir(self):
        from artifacts_core import templates
        root = self.tmp / "pd"
        old = root / "artifacts"
        project = self.mk("shop/maquetas", {"index.html": html("Home")})
        templates.init("acme", data=old)  # registers the default <data>/templates/acme folder
        store.add(project, data=old)
        self.assertEqual(store.get_template_path("acme", old), old / "templates" / "acme")
        self.assertTrue(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        new = root / "design-review"
        self.assertEqual(store.get_template_path("acme", new), new / "templates" / "acme")
        self.assertTrue(store.get_template_path("acme", new).is_dir())
        reg = json.loads((new / "registry.json").read_text())
        self.assertNotIn(str(old), json.dumps(reg))
        # paths outside the data dir (artifact folders, roots) are untouched
        self.assertEqual([a["path"] for a in reg["artifacts"].values()], [str(project)])

    def test_migrate_keeps_a_corrupt_registry_as_it_is(self):
        root = self.tmp / "pd"
        (root / "artifacts").mkdir(parents=True)
        (root / "artifacts" / "registry.json").write_text("{not json")
        self.assertTrue(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        self.assertEqual((root / "design-review" / "registry.json").read_text(), "{not json")

    def test_migrate_without_old_dir_or_with_a_file_in_the_way(self):
        root = self.tmp / "pd"
        root.mkdir()
        self.assertFalse(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        (root / "artifacts").mkdir()
        (root / "design-review").write_text("not a dir")
        self.assertFalse(paths.migrate_legacy_data_dir(root, old="artifacts", new="design-review"))
        self.assertTrue((root / "artifacts").is_dir())

    def test_data_dir_migrates_after_a_rename(self):
        hh = self.tmp / "hh"
        (hh / "plugin-data" / "artifacts").mkdir(parents=True)
        (hh / "plugin-data" / "artifacts" / "registry.json").write_text("{}")
        with mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": "", "HERMES_HOME": str(hh)}), \
                mock.patch.object(paths, "APP_NAME", "design-review"):
            self.assertEqual(paths.data_dir(), hh / "plugin-data" / "design-review")
        self.assertTrue((hh / "plugin-data" / "design-review" / "registry.json").is_file())
        self.assertFalse((hh / "plugin-data" / "artifacts").exists())

    def test_data_dir_does_not_migrate_with_an_explicit_dir(self):
        hh = self.tmp / "hh"
        (hh / "plugin-data" / "artifacts").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(hh)}), \
                mock.patch.object(paths, "APP_NAME", "design-review"):
            paths.data_dir()  # ARTIFACTS_DATA_DIR from setUp wins
        self.assertTrue((hh / "plugin-data" / "artifacts").is_dir())
        self.assertFalse((hh / "plugin-data" / "design-review").exists())

    def no_profile_env(self):
        env = {k: v for k, v in os.environ.items() if k not in ("HERMES_PROFILE", "HERMES_PROFILE_NAME")}
        return mock.patch.dict(os.environ, env, clear=True)

    def test_active_profile_order(self):
        with self.no_profile_env():
            with mock.patch.object(paths, "hermes_home", lambda: self.tmp / ".hermes"):
                self.assertEqual(store.active_profile(), "default")
            with mock.patch.object(paths, "hermes_home", lambda: self.tmp / ".hermes" / "profiles" / "coder"):
                self.assertEqual(store.active_profile(), "coder")
                os.environ["HERMES_PROFILE_NAME"] = "named"
                self.assertEqual(store.active_profile(), "named")
                os.environ["HERMES_PROFILE"] = "explicit"
                self.assertEqual(store.active_profile(), "explicit")

        def broken():
            raise FileNotFoundError("profile deleted")

        with self.no_profile_env(), mock.patch.object(paths, "hermes_home", broken):
            self.assertEqual(store.active_profile(), "default")

    def test_add_records_the_creator_profile(self):
        folder = self.mk("p/flow")
        with self.no_profile_env(), \
                mock.patch.object(paths, "hermes_home", lambda: self.tmp / "h" / "profiles" / "designer"):
            store.add(str(folder), id="flow")
        self.assertEqual(store.get("flow").manifest.get("created_by"), {"profile": "designer"})

    def test_settings_defaults_and_save(self):
        s = paths.load_settings()
        self.assertEqual(s["port"], 8797)
        self.assertEqual(s["host"], "127.0.0.1")
        self.assertEqual(s["idle_exit_minutes"], 120)
        self.assertTrue(s["author"])
        s2 = paths.save_settings({"port": 18799, "language": "es"})
        self.assertEqual((s2["port"], s2["language"]), (18799, "es"))
        self.assertEqual(json.loads((self.data / "settings.json").read_text()), {"port": 18799, "language": "es"})
        s3 = paths.save_settings({"port": None})
        self.assertEqual(s3["port"], 8797)
        (self.data / "settings.json").write_text("{broken")
        self.assertEqual(paths.load_settings()["port"], 8797)

    def test_atomic_write_leaves_no_temp_files(self):
        target = self.tmp / "x.json"
        paths.atomic_write_json(target, {"a": 1})
        paths.atomic_write_json(target, {"a": 2})
        self.assertEqual(json.loads(target.read_text()), {"a": 2})
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.is_file()), ["x.json"])


class InferenceTests(StoreTestCase):
    def test_ids(self):
        combos = self.mk("acme-briefs/shop/maquetas/combos-promo")
        acceso = self.mk("acme-briefs/invite-access/maquetas")
        arcade = self.mk("games/arcade/docs/maquetas")
        self.assertEqual(store.default_id(combos), "shop-combos-promo")
        self.assertEqual(store.default_id(acceso), "invite-access")
        self.assertEqual(store.default_id(arcade), "arcade")
        self.assertEqual(store.unique_id("x", {"x": 1, "x-2": 1}), "x-3")
        self.assertEqual(store.slugify("Café con leche!"), "cafe-con-leche")

    def test_project(self):
        combos = self.mk("acme-briefs/shop/maquetas/combos-promo")
        arcade = self.mk("games/arcade/docs/maquetas")
        self.assertEqual(store.infer_project(combos, [str(self.root)]), "acme")
        self.assertEqual(store.infer_project(arcade, [str(self.root)]), "games")
        (self.root / "games/arcade/.git").mkdir()
        self.assertEqual(store.infer_project(arcade, [str(self.root)]), "arcade")

    def test_title(self):
        a = self.mk("a", {"index.html": html("Maqueta combos de temporada"), "1-x.html": html()})
        b = self.mk("b", {"decisiones.md": "intro\n# Maquetas · Pagos\n", "1-x.html": html()})
        c = self.mk("c/mi-flujo-nuevo", {"1-x.html": html()})
        d = self.mk("d/maquetas", {"1-x.html": html()})
        self.assertEqual(store.infer_title(a), "Combos de temporada")
        self.assertEqual(store.infer_title(b), "Pagos")
        self.assertEqual(store.infer_title(c), "Mi flujo nuevo")
        self.assertEqual(store.infer_title(d), "D")

    def test_created_is_oldest_html_date(self):
        a = self.mk("a", {"1-x.html": html(), "2-y.html": html(), "notes.txt": "x"})
        os.utime(a / "2-y.html", (961000000, 961000000))  # June 2000
        self.assertEqual(store.infer_created(a)[:4], "2000")


class RegistryTests(StoreTestCase):
    def test_missing_and_corrupt_registry_do_not_crash(self):
        self.assertEqual(store.list_payload()["artifacts"], [])
        (self.data / "registry.json").write_text("{nope")
        payload = store.list_payload()
        self.assertEqual(payload["artifacts"], [])
        self.assertIn("corrupt", payload["error"])
        store.adopt(self.mk("x/maquetas"))
        backups = [p.name for p in self.data.iterdir() if p.name.startswith("registry.json.corrupt-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(len(store.list_payload()["artifacts"]), 1)

    def test_bad_entries_are_reported_per_entry(self):
        good = self.mk("good/maquetas")
        bad = self.mk("bad/maquetas")
        gone = self.mk("gone/maquetas")
        for f in (good, bad, gone):
            store.adopt(f)
        (bad / "artifact.json").write_text("{corrupt")
        shutil.rmtree(gone)
        items = {a["id"]: a for a in store.list_payload()["artifacts"]}
        self.assertIsNone(items["good"]["error"])
        self.assertFalse(items["good"]["missing"])
        self.assertIn("artifact.json", items["bad"]["error"])
        self.assertEqual(items["bad"]["screens"], 1)  # still listed with inferred metadata
        self.assertTrue(items["gone"]["missing"])
        with self.assertRaises(store.ManifestError):  # never overwrite an unreadable manifest
            store.update_meta("bad", {"title": "x"})
        self.assertEqual((bad / "artifact.json").read_text(), "{corrupt")

    def test_registry_shape_and_templates_api(self):
        tdir = self.mk("tpl", {"template.json": json.dumps({"schema": 1, "project": "acme", "title": "Acme",
                                                             "screens": [{"name": "card", "file": "card.html"}]}),
                               "card.html": html("Card")})
        store.register_template("acme", tdir)
        self.assertEqual(store.get_template_path("acme"), tdir)
        self.assertIsNone(store.get_template_path("nada"))
        default = paths.templates_dir("arcade")
        default.mkdir(parents=True)
        (default / "template.json").write_text(json.dumps({"title": "Acme", "screens": []}))
        self.assertEqual(store.get_template_path("arcade"), default)
        listed = {t["project"]: t for t in store.list_templates()}
        self.assertEqual(listed["acme"]["screens"], 1)
        self.assertEqual(listed["acme"]["title"], "Acme")
        self.assertIn("arcade", listed)
        reg = json.loads((self.data / "registry.json").read_text())
        self.assertEqual(set(reg), {"schema", "artifacts", "templates", "roots"})
        self.assertEqual(reg["templates"]["acme"], {"path": str(tdir)})
        self.assertTrue(store.unregister_template("acme"))
        payload = store.list_payload()
        self.assertEqual([t["project"] for t in payload["templates"]], ["arcade"])

    def test_concurrent_registry_writers(self):
        folders = [self.mk(f"p{i}/maquetas") for i in range(12)]
        errors = []

        def work(f):
            try:
                store.adopt(f)
                store.add_root(str(f.parent))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(f,)) for f in folders]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        reg = store.load_registry()
        self.assertEqual(len(reg["artifacts"]), 12)
        self.assertEqual(len(reg["roots"]), 12)


class AdoptAddScanTests(StoreTestCase):
    def test_adopt_writes_nothing_in_the_folder(self):
        f = self.mk("acme-briefs/x/maquetas", {"index.html": html("Maqueta X"), "1-a.html": html()})
        before = self.listing(f)
        aid = store.adopt(f)
        self.assertEqual(aid, "x")
        self.assertEqual(self.listing(f), before)
        art = store.get(aid)
        self.assertFalse(art.stored)
        self.assertEqual(art.manifest["title"], "X")
        self.assertEqual(art.manifest["status"], "draft")
        self.assertEqual(store.adopt(f), aid)  # idempotent

    def test_add_writes_manifest_and_mutations_preserve_unknown_keys(self):
        f = self.mk("acme-briefs/shop/maquetas/combos")
        art = store.add(f, title="Combos", project="Acme", kanban={"board": "acme", "task_id": "t_1"})
        m = json.loads((f / "artifact.json").read_text())
        self.assertEqual(m["id"], "shop-combos")
        self.assertEqual((m["title"], m["project"], m["status"], m["kanban"]["task_id"]),
                         ("Combos", "acme", "draft", "t_1"))
        for key in ("schema", "id", "title", "project", "created", "status"):
            self.assertIn(key, m)
        self.assertNotIn("screens", m)  # inferred on every read
        m["custom"] = {"keep": True}
        (f / "artifact.json").write_text(json.dumps(m))
        store.update_meta(art.id, {"layout": {"1-a.html": [10, 20]}, "kanban": None})
        m2 = json.loads((f / "artifact.json").read_text())
        self.assertEqual(m2["custom"], {"keep": True})
        self.assertEqual(m2["layout"], {"1-a.html": [10, 20]})
        self.assertNotIn("kanban", m2)
        store.update_meta(art.id, {"layout": {}})
        self.assertNotIn("layout", json.loads((f / "artifact.json").read_text()))
        with self.assertRaises(store.InvalidValue):
            store.update_meta(art.id, {"status": "nope"})
        with self.assertRaises(store.InvalidValue):
            store.update_meta(art.id, {"layout": {"a": [1]}})
        with self.assertRaises(store.InvalidValue):
            store.add(self.mk("other/maquetas"), id="shop-combos")

    def test_id_collision(self):
        a = self.mk("one/acme/maquetas")
        b = self.mk("two/acme/maquetas")
        self.assertEqual(store.adopt(a), "acme")
        self.assertEqual(store.adopt(b), "acme-2")

    def test_scan_rules(self):
        self.mk("acme-briefs/shop/maquetas/combos")
        self.mk("acme-briefs/shop/maquetas/renew")
        self.mk("acme-briefs/shop/maquetas/capturas", {"x.html": html()})  # skipped name
        self.mk("acme-briefs/shop/maquetas/empty", {"notes.txt": "x"})  # no html
        self.mk("acme-briefs/access/maquetas", {"a.html": html(), "src/b.html": html()})
        self.mk("games/arcade/docs/maquetas", {"01-a.html": html()})
        self.mk("apps/web/prototypes", {"p.html": html()})
        self.mk("lone", {"artifact.json": json.dumps({"schema": 1, "id": "lone-one", "title": "Lone",
                                                       "project": "x", "created": "2026-01-01",
                                                       "status": "review"}), "a.html": html()})
        self.mk("node_modules/pkg/maquetas/z", {"z.html": html()})
        self.mk(".hidden/maquetas/z", {"z.html": html()})
        self.mk("_private/maquetas/z", {"z.html": html()})
        self.mk("plug/artifacts", {"plugin.yaml": "x", "web/index.html": html()})  # our own plugin
        outside = self.tmp / "outside" / "maquetas" / "secret"
        outside.mkdir(parents=True)
        (outside / "s.html").write_text(html())
        os.symlink(self.tmp / "outside", self.root / "linked")
        adopted = store.scan([self.root])
        ids = sorted(a["id"] for a in adopted)
        self.assertEqual(ids, ["access", "arcade", "lone-one", "shop-combos", "shop-renew", "web"])
        self.assertEqual(store.get("lone-one").manifest["status"], "review")
        self.assertEqual(store.scan([self.root]), [])  # nothing new the second time
        self.assertTrue(all(not (Path(a["path"]) / "artifact.json").exists() or a["id"] == "lone-one"
                            for a in adopted))

    def test_scan_depth(self):
        self.mk("a/b/c/d/e/f/g/maquetas/x")
        self.assertEqual(store.scan([self.root], max_depth=3), [])
        self.assertEqual(len(store.scan([self.root], max_depth=10)), 1)

    def test_remove(self):
        f = self.mk("p/maquetas")
        aid = store.adopt(f)
        store.snapshot(aid)
        self.assertTrue(paths.versions_dir(aid).is_dir())
        store.remove(aid)
        self.assertTrue(f.is_dir())
        self.assertFalse(paths.versions_dir(aid).exists())  # kept, but moved out of the id's way
        kept = [p.name for p in paths.versions_dir().iterdir() if p.name.startswith(f".removed-{aid}-")]
        self.assertEqual(len(kept), 1)
        self.assertTrue((paths.versions_dir() / kept[0] / "1").is_dir())
        aid = store.adopt(f)
        store.snapshot(aid)
        store.remove(aid, purge_versions=True)
        self.assertFalse(paths.versions_dir(aid).exists())
        with self.assertRaises(store.NotFound):
            store.remove(aid)


class VersionTests(StoreTestCase):
    def test_snapshot_copies_and_skips(self):
        f = self.mk("p/maquetas", {
            "1-a.html": html("A"), "decisiones.md": "# D\n", "comments.json": '{"comments":[]}',
            ".git/config": "x", "node_modules/m/i.js": "x", "__pycache__/c.pyc": "x",
            "assets/app.css": "body{}", ".keep": "",
        })
        os.symlink("/etc/hostname", f / "link.txt")
        aid = store.adopt(f)
        v1 = store.snapshot(aid, "first")
        self.assertEqual((v1["n"], v1["label"], v1["status"]), (1, "first", "draft"))
        snap = paths.versions_dir(aid) / "1"
        files = self.listing(snap)
        self.assertIn("1-a.html", files)
        self.assertIn("decisiones.md", files)
        self.assertIn("comments.json", files)
        self.assertIn("assets/app.css", files)
        self.assertIn(".keep", files)
        for skipped in (".git", "node_modules", "__pycache__", "link.txt"):
            self.assertNotIn(skipped, files)
        v2 = store.snapshot(aid)
        self.assertEqual(v2["n"], 2)
        self.assertEqual([v["n"] for v in store.versions(aid)], [1, 2])
        self.assertEqual(store.version_dir(aid, 2), paths.versions_dir(aid) / "2")
        with self.assertRaises(store.NotFound):
            store.version_dir(aid, 9)

    def test_status_review_snapshots_first_and_review_verdict(self):
        f = self.mk("p/maquetas")
        aid = store.adopt(f)
        store.set_status(aid, "review")
        art = store.get(aid)
        self.assertEqual(art.status, "review")
        self.assertEqual([(v["n"], v["status"]) for v in art.manifest["versions"]], [(1, "review")])
        store.set_status(aid, "review")  # already in review: no new snapshot
        self.assertEqual(len(store.versions(aid)), 1)
        art = store.set_review(aid, "changes", "the receipt is missing", "alice")
        self.assertEqual(art.status, "changes")
        self.assertEqual(art.manifest["review"]["verdict"], "revise")  # "changes" is the old name of revise
        self.assertEqual(art.manifest["review"]["note"], "the receipt is missing")
        self.assertEqual(art.manifest["versions"][-1]["label"], "revise")
        snap_manifest = json.loads((paths.versions_dir(aid) / "2" / "artifact.json").read_text())
        self.assertEqual(snap_manifest["review"]["verdict"], "revise")

    def test_snapshot_cap(self):
        f = self.mk("p/maquetas", {"1-a.html": html(), "big.bin": "x" * 5000})
        aid = store.adopt(f)
        with mock.patch.object(store, "SNAPSHOT_MAX_BYTES", 1000):
            with self.assertRaises(store.SnapshotTooLarge):
                store.snapshot(aid)
        self.assertEqual(store.versions(aid), [])


class FixtureScanTests(StoreTestCase):
    def test_scan_bundled_fixtures_without_writing(self):
        corpus = self.root / "corpus"
        shutil.copytree(FIXTURES_DIR, corpus)
        before = self.listing(corpus)
        adopted = {a["id"] for a in store.scan([corpus])}
        self.assertEqual(adopted, {"shop-combos", "shop-renew"})
        self.assertEqual(self.listing(corpus), before)  # adopting writes nothing
        items = {a["id"]: a for a in store.list_payload()["artifacts"]}
        self.assertEqual(items["shop-combos"]["screens"], 7)
        self.assertEqual(items["shop-combos"]["decisions"]["total"], 3)
        self.assertEqual(items["shop-combos"]["title"], "Combos de temporada")
        self.assertEqual(items["shop-combos"]["project"], "acme")
        self.assertEqual(items["shop-renew"]["decisions"], {"total": 2, "answered": 1})
        self.assertEqual(items["shop-renew"]["title"], "Renew an overdue customer")


class SafetyGuardTests(StoreTestCase):
    """Folders that must never be registered (their files would be served by the viewer)."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.home_env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        self.home_env.start()
        self.addCleanup(self.home_env.stop)

    def screens(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "1-a.html").write_text(html("A"))
        return folder

    def test_refused_folders(self):
        (self.home / "1-a.html").write_text(html())
        hidden = self.screens(self.home / ".config" / "app" / "maquetas")
        inside_hermes = self.screens(self.tmp / "hermes-home" / "skills" / "x")
        no_html = self.home / "work" / "notes"
        no_html.mkdir(parents=True)
        (no_html / "token.json").write_text("{}")
        for folder in (self.home, hidden, inside_hermes, no_html, Path("/")):
            with self.assertRaises(store.UnsafeFolder, msg=str(folder)):
                store.adopt(folder)
            with self.assertRaises(store.StoreError, msg=str(folder)):
                store.add(folder, title="x")
        self.assertEqual(store.load_registry()["artifacts"], {})
        self.assertFalse((no_html / "artifact.json").exists())
        ok = self.screens(self.home / "work" / "mockups" / "flow")
        self.assertEqual(store.adopt(ok), "work-flow")
        manifest_only = self.home / "work" / "m"
        manifest_only.mkdir()
        (manifest_only / "artifact.json").write_text('{"id": "m"}')
        self.assertEqual(store.adopt(manifest_only), "m")
        worktree = self.screens(self.home / "work" / "repo" / ".worktrees" / "feat" / "mockups" / "flow")
        self.assertTrue(store.adopt(worktree))

    def test_scan_skips_refused_folders_and_reports_them(self):
        self.screens(self.home / "work" / "maquetas" / "good")
        errors = []
        adopted = store.scan([self.home], errors=errors)
        self.assertEqual([a["id"] for a in adopted], ["work-good"])
        self.assertEqual(errors, [])
        hidden_root = self.home / ".hidden-root"
        self.screens(hidden_root / "maquetas" / "x")
        adopted = store.scan([hidden_root], errors=errors)
        self.assertEqual(adopted, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("hidden directory", errors[0]["error"])

    def test_scan_continues_after_a_non_utf8_folder(self):
        base = os.fsencode(str(self.root))
        for name in (b"a", b"b-m\xe1l", b"c"):
            d = os.path.join(base, name, b"maquetas", b"x")
            os.makedirs(d)
            with open(os.path.join(d, b"1-a.html"), "wb") as fh:
                fh.write(b"<title>x</title>")
        ids = sorted(a["id"] for a in store.scan([self.root]))
        self.assertEqual(ids, ["a-x", "c-x"])  # the badly named folder is skipped
        json.dumps(store.list_payload()).encode("utf-8")


class RegistryDurabilityTests(StoreTestCase):
    def test_transient_read_error_does_not_wipe_the_registry(self):
        for i in range(5):
            store.adopt(self.mk(f"p{i}/maquetas"))
        real = paths.read_json
        calls = {"n": 0}

        def flaky(path, default=None):
            if str(path).endswith("registry.json") and calls["n"] == 0:
                calls["n"] += 1
                raise paths.JSONReadError(f"{path}: [Errno 24] Too many open files")
            return real(path, default)

        with mock.patch.object(paths, "read_json", flaky):
            store.adopt(self.mk("p9/maquetas"))
        self.assertEqual(len(store.load_registry()["artifacts"]), 6)
        self.assertEqual([p for p in self.data.iterdir() if "corrupt" in p.name], [])

    def test_persistent_read_error_writes_nothing(self):
        store.adopt(self.mk("p0/maquetas"))
        before = (self.data / "registry.json").read_bytes()

        def broken(path, default=None):
            raise paths.JSONReadError(f"{path}: [Errno 5] Input/output error")

        with mock.patch.object(paths, "read_json", broken):
            with self.assertRaises(store.RegistryUnreadable):
                store.adopt(self.mk("p1/maquetas"))
        self.assertEqual((self.data / "registry.json").read_bytes(), before)

    def test_corrupt_file_is_kept_aside(self):
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "registry.json").write_text('["not", "an", "object"]')
        store.adopt(self.mk("p0/maquetas"))
        backups = [p for p in self.data.iterdir() if p.name.startswith("registry.json.corrupt-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), '["not", "an", "object"]')


class VersionIntegrityTests(StoreTestCase):
    def test_refused_review_snapshot_saves_nothing(self):
        f = self.mk("p/maquetas", {"1-a.html": html(), "big.bin": "x" * 5000})
        aid = store.adopt(f)
        with mock.patch.object(store, "SNAPSHOT_MAX_BYTES", 1000):
            with self.assertRaises(store.SnapshotTooLarge):
                store.set_review(aid, "approved")
        art = store.get(aid)
        self.assertEqual((art.status, art.manifest.get("review"), art.manifest["versions"]), ("draft", None, []))
        self.assertFalse((f / "artifact.json").exists())

    def test_concurrent_and_repeated_review_take_one_snapshot(self):
        aid = store.adopt(self.mk("p/maquetas"))
        barrier = threading.Barrier(4)
        real_get = store.get

        def slow_get(*a, **kw):  # every caller reads "draft" before anyone takes the lock
            art = real_get(*a, **kw)
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait(0.5)
            return art

        with mock.patch.object(store, "get", slow_get):
            threads = [threading.Thread(target=store.set_status, args=(aid, "review")) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual([v["n"] for v in store.versions(aid)], [1])
        for _ in range(3):
            store.set_status(aid, "review")
        self.assertEqual(len(store.versions(aid)), 1)

    def test_moved_folder_keeps_its_id_and_versions(self):
        f = self.mk("p2/maquetas/combos")
        aid = store.add(f).id
        store.snapshot(aid)
        store.snapshot(aid)
        moved = f.with_name("combos-renamed")
        f.rename(moved)
        self.assertTrue(store.get(aid).missing)
        store.scan([self.root])
        self.assertEqual(store.find_by_path(moved), aid)
        self.assertEqual([v["n"] for v in store.versions(aid)], [1, 2])
        self.assertTrue(store.version_dir(aid, 2).is_dir())
        self.assertEqual(store.snapshot(aid)["n"], 3)

    def test_copied_folder_gets_a_new_id_without_the_originals_versions(self):
        f = self.mk("p3/maquetas/orig")
        aid = store.add(f).id
        store.snapshot(aid)
        copy = f.with_name("orig-copy")
        shutil.copytree(f, copy)
        cid = store.adopt(copy)
        self.assertNotEqual(cid, aid)
        self.assertEqual(store.versions(cid), [])
        with self.assertRaises(store.NotFound):
            store.version_dir(cid, 1)
        self.assertEqual(store.snapshot(cid)["n"], 1)
        self.assertEqual([v["n"] for v in store.versions(cid)], [1])
        self.assertEqual(json.loads((copy / "artifact.json").read_text())["id"], cid)
        self.assertEqual([v["n"] for v in store.versions(aid)], [1])  # the original is untouched

    def test_reused_id_does_not_serve_old_snapshots(self):
        f = self.mk("p4/maquetas/same")
        aid = store.adopt(f)
        store.snapshot(aid)
        (f / "SECRET-OLD.html").write_text("old")
        store.snapshot(aid)
        store.remove(aid)
        shutil.rmtree(f)
        self.mk("p4/maquetas/same", {"1-new.html": html()})
        self.assertEqual(store.adopt(f), aid)
        with self.assertRaises(store.NotFound):
            store.version_dir(aid, 2)
        self.assertEqual(store.snapshot(aid)["n"], 1)
        self.assertFalse((store.version_dir(aid, 1) / "SECRET-OLD.html").exists())

    def test_unchanged_files_are_hard_linked_between_versions(self):
        f = self.mk("p/maquetas", {"1-a.html": html(), "clip.mp4": "x" * 4096})
        aid = store.adopt(f)
        store.snapshot(aid)
        store.snapshot(aid)
        a, b = (os.stat(store.version_dir(aid, n) / "clip.mp4") for n in (1, 2))
        self.assertEqual(a.st_ino, b.st_ino)
        (f / "clip.mp4").write_text("y" * 4096)
        os.utime(f / "clip.mp4", ns=(a.st_atime_ns, a.st_mtime_ns + 10**9))
        store.snapshot(aid)
        self.assertNotEqual(os.stat(store.version_dir(aid, 3) / "clip.mp4").st_ino, a.st_ino)
        self.assertEqual((store.version_dir(aid, 3) / "clip.mp4").read_text(), "y" * 4096)


class MiscStoreTests(StoreTestCase):
    def test_gallery_sorts_by_instant_not_by_string(self):
        older = store.add(self.mk("a/maquetas")).id
        newer = store.add(self.mk("b/maquetas")).id
        dated = store.add(self.mk("c/maquetas")).id
        for aid, value in ((older, "2026-11-26T23:30:00+00:00"), (newer, "2026-11-26T19:45:00-04:00"),
                           (dated, "2026-11-20")):
            folder = store.get(aid).path
            m = json.loads((folder / "artifact.json").read_text())
            m["updated"] = value
            (folder / "artifact.json").write_text(json.dumps(m))
        self.assertEqual([a["id"] for a in store.list_payload()["artifacts"]], [newer, older, dated])

    def test_kanban_ids_must_be_plain(self):
        f = self.mk("k/maquetas")
        for bad in ({"board": "--help", "task_id": "t_1"}, {"board": "acme", "task_id": "-h"},
                    {"board": "a b", "task_id": "t_1"}, {"board": "acme", "task_id": "t;rm"}):
            with self.assertRaises(store.InvalidValue, msg=bad):
                store.add(f, kanban=bad)
        self.assertEqual(store.add(f, kanban={"board": "acme-2", "task_id": "t_ab.12"}).manifest["kanban"],
                         {"board": "acme-2", "task_id": "t_ab.12"})

    def test_template_project_cannot_be_a_path(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "template.json").write_text("{}")
        for bad in (str(outside), "../outside", "..", "a/b", "", "A B"):
            self.assertIsNone(store.get_template_path(bad), bad)
        with self.assertRaises(ValueError):
            paths.templates_dir(str(outside))

    def test_hermes_home_follows_the_active_profile(self):
        fake = mock.MagicMock()
        fake.get_hermes_home.return_value = self.tmp / "profile-b"
        with mock.patch.dict(sys.modules, {"hermes_constants": fake}):
            self.assertEqual(paths.hermes_home(), self.tmp / "profile-b")
        self.assertEqual(paths.hermes_home(), self.tmp / "hermes-home")  # standalone: $HERMES_HOME

    def test_data_dir_does_not_fall_back_when_plugin_storage_fails(self):
        storage = mock.MagicMock()
        storage.plugin_data_dir.side_effect = FileNotFoundError("profile was deleted")
        with mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": ""}), \
                mock.patch.dict(sys.modules, {"plugins": mock.MagicMock(plugin_storage=storage),
                                              "plugins.plugin_storage": storage}):
            with self.assertRaises(FileNotFoundError):
                paths.data_dir()

    def test_atomic_write_keeps_a_symlinked_file(self):
        shared = self.tmp / "shared-decisions.md"
        shared.write_text("old")
        f = self.mk("s/maquetas")
        os.symlink(shared, f / "decisiones.md")
        paths.atomic_write_text(f / "decisiones.md", "new")
        self.assertTrue(os.path.islink(f / "decisiones.md"))
        self.assertEqual(shared.read_text(), "new")
        os.symlink(self.tmp / "nowhere.md", f / "dangling.md")
        paths.atomic_write_text(f / "dangling.md", "x")  # a dangling link is replaced, not followed
        self.assertFalse(os.path.islink(f / "dangling.md"))
        self.assertFalse((self.tmp / "nowhere.md").exists())


if __name__ == "__main__":
    unittest.main()
