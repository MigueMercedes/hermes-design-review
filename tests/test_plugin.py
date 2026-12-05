"""register(ctx), plugin.yaml and the dashboard files."""

import importlib.util
import json
import os
import re
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import PLUGIN_ROOT, IsolatedCase, load_plugin_package

plugin = load_plugin_package()
ROOT = Path(PLUGIN_ROOT)


class RecordingContext:
    """The registration surface of Hermes' PluginContext used by this plugin."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = {"cli": [], "tools": [], "commands": [], "skills": []}

    def _maybe_fail(self, what):
        if what in self.fail:
            raise RuntimeError(f"{what} refused")

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self._maybe_fail("cli")
        self.calls["cli"].append((name, setup_fn, handler_fn, description))

    def register_tool(self, name, toolset, schema, handler, check_fn=None, requires_env=None, is_async=False,
                      description="", emoji="", override=False):
        self._maybe_fail("tools")
        self.calls["tools"].append((name, toolset, schema, handler))

    def register_command(self, name, handler, description="", args_hint="", argument_mode=None):
        self._maybe_fail("commands")
        self.calls["commands"].append((name, handler, args_hint))

    def register_skill(self, name, path, description="", frontmatter=None):
        self._maybe_fail("skills")
        self.calls["skills"].append((name, Path(path)))

    def session_cwd(self):
        return "/tmp"


def plugin_id():
    """The plugin id every manifest must carry (``paths.APP_NAME``)."""
    from artifacts_core import paths
    return paths.APP_NAME


def manifest_list(text, key):
    """Items of a top-level YAML list (enough for plugin.yaml; no YAML dependency)."""
    m = re.search(rf"^{key}:\s*(\[\])?\s*\n((?:\s+-\s+.+\n)*)", text, re.M)
    if not m:
        return None
    if m.group(1):
        return []
    return [line.split("-", 1)[1].strip() for line in m.group(2).splitlines()]


class RegisterTests(IsolatedCase):
    def test_registers_every_surface(self):
        ctx = RecordingContext()
        with mock.patch.object(plugin, "SKILL_FILE", ROOT / "plugin.yaml"):  # any existing file
            plugin.register(ctx)
        self.assertEqual([c[0] for c in ctx.calls["cli"]], ["artifacts", "design"])
        for cli_entry in ctx.calls["cli"]:
            self.assertTrue(callable(cli_entry[1]) and callable(cli_entry[2]))
        self.assertEqual([t[0] for t in ctx.calls["tools"]], list(plugin.TOOL_NAMES))
        self.assertEqual({t[1] for t in ctx.calls["tools"]}, {"artifacts"})
        for name, _toolset, schema, handler in ctx.calls["tools"]:
            self.assertEqual(schema["name"], name)
            self.assertIsInstance(handler({"id": "nope"}), str)
        self.assertEqual([c[0] for c in ctx.calls["commands"]], ["artifacts", "design"])
        for cmd in ctx.calls["commands"]:
            self.assertIsInstance(cmd[1]("help"), str)
        self.assertEqual(ctx.calls["skills"], [("artifacts", ROOT / "plugin.yaml")])

    def test_skill_only_when_the_file_exists(self):
        ctx = RecordingContext()
        with mock.patch.object(plugin, "SKILL_FILE", ROOT / "skills" / "nope" / "SKILL.md"):
            plugin.register(ctx)
        self.assertEqual(ctx.calls["skills"], [])
        self.assertEqual(plugin.SKILL_FILE, ROOT / "skills" / "artifacts" / "SKILL.md")

    def test_never_raises_and_keeps_the_other_surfaces(self):
        ctx = RecordingContext(fail={"cli", "tools", "commands", "skills"})
        with self.assertLogs(plugin.logger, "WARNING") as logs:
            plugin.register(ctx)
        self.assertGreaterEqual(len(logs.records), 7)
        ctx = RecordingContext(fail={"cli"})
        with self.assertLogs(plugin.logger, "WARNING"):
            plugin.register(ctx)
        self.assertEqual(len(ctx.calls["tools"]), 5)
        self.assertEqual(len(ctx.calls["commands"]), 2)
        with self.assertLogs(plugin.logger, "WARNING"):
            plugin.register(object())  # a context without any of the methods: still no exception

    def test_register_does_not_touch_disk(self):
        with mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": "/nonexistent/should-not-be-created"}):
            plugin.register(RecordingContext())
        self.assertFalse(Path("/nonexistent/should-not-be-created").exists())


class ManifestTests(unittest.TestCase):
    def test_plugin_yaml(self):
        text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
        fields = dict(re.findall(r"^(\w+):\s*(.*)$", text, re.M))
        self.assertEqual(fields["name"], plugin_id())
        self.assertRegex(fields["version"], r'^"\d+\.\d+\.\d+"$')
        self.assertEqual(fields["license"], "MIT")
        self.assertEqual(fields["requires_hermes"], '">=0.23.0"')
        self.assertTrue(fields["author"])
        self.assertEqual(manifest_list(text, "provides_tools"), list(plugin.TOOL_NAMES))
        self.assertEqual(manifest_list(text, "provides_hooks"), [])

    def test_dashboard_manifest(self):
        """The backend (plugin_api.py) plus a no-op entry script: no dashboard tab."""
        path = ROOT / "dashboard" / "manifest.json"
        # Hermes mounts plugin_api.py (/api/plugins/<name>/*) only through this manifest.
        self.assertTrue(path.is_file(), "dashboard/manifest.json is required to mount the backend")
        m = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(m["name"], plugin_id())
        self.assertEqual(m["api"], "plugin_api.py")
        self.assertTrue((ROOT / "dashboard" / m["api"]).is_file())
        self.assertEqual(m["tab"], {"hidden": True})
        self.assertNotIn("css", m)
        # The classic dashboard loads every manifest's entry (default dist/index.js), hidden tab or not:
        # a missing file is a 404 and LOAD_FAILED, an entry that registers nothing is NO_REGISTER.
        entry = ROOT / "dashboard" / m["entry"]
        self.assertTrue(entry.is_file(), m["entry"])
        js = entry.read_text(encoding="utf-8")
        self.assertIn("__HERMES_PLUGINS__", js)
        self.assertIn("data-hermes-plugin", js)  # takes the name from its script tag: no rename needed
        self.assertNotIn("import ", js)  # loaded as a classic <script>, not a module

    def test_plugin_api_loads_like_the_dashboard(self):
        """Imported standalone (import_user_code) without adding the plugin root to sys.path."""
        if importlib.util.find_spec("fastapi") is None:
            self.skipTest("fastapi is not installed in this interpreter")
        before = list(sys.path)
        api_path = ROOT / "dashboard" / "plugin_api.py"
        spec = importlib.util.spec_from_file_location("hermes_dashboard_plugin_artifacts", api_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
            self.assertTrue(hasattr(mod, "router"))
            self.assertEqual(mod.core("store").STATUSES, ("draft", "review", "changes", "approved"))
        finally:
            sys.modules.pop(spec.name, None)
        self.assertEqual(sys.path, before)


# --------------------------------------------------------------------------- dashboard/plugin_api.py routes

class _FakeRouter:
    """Stand-in for fastapi.APIRouter: the decorators return the handler unchanged."""

    def __init__(self, *a, **kw):
        self.routes = {}

    def _route(self, method, path):
        def deco(fn):
            self.routes[(method, path)] = fn
            return fn
        return deco

    def get(self, path, **kw):
        return self._route("GET", path)

    def post(self, path, **kw):
        return self._route("POST", path)


def load_plugin_api():
    """Import plugin_api.py standalone; without fastapi installed, a minimal stub stands in for it."""
    stub = None
    if importlib.util.find_spec("fastapi") is None and "fastapi" not in sys.modules:
        stub = type(sys)("fastapi")
        stub.APIRouter = _FakeRouter
        sys.modules["fastapi"] = stub
    try:
        spec = importlib.util.spec_from_file_location("artifacts_plugin_api_under_test",
                                                      ROOT / "dashboard" / "plugin_api.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if stub is not None:
            sys.modules.pop("fastapi", None)
    return mod


api = load_plugin_api()
FRAME_TOKEN = "f" * 32


def fake_frame_url(path, info=None, data=None):
    if not info or not info.get("frame_token"):
        return None
    return f"http://127.0.0.1:{info['port']}/ft/{info['frame_token']}{path}"


class PluginApiCase(IsolatedCase):
    def setUp(self):
        super().setUp()
        from tests import make_artifact
        self.links = api.core("links")
        self.store = api.core("store")
        self.info = {"port": self.port, "host": "127.0.0.1", "pid": 4242, "frame_token": FRAME_TOKEN,
                     "spawned": False}
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        self.folder = make_artifact(src, "demo", screens=2)
        self.art = self.store.add(self.folder, title="Demo", project="acme", status="review",
                                  kanban={"board": "shop", "task_id": "t_abc123"})
        self.comments = api.core("comments")
        self.comments.add(self.art.path, screen="1-step.html", text="open one")
        tpl = make_artifact(src, "tpl", screens=1, decisions=False)
        self.store.register_template("acme tpl", tpl)

    def patched(self, ensure=None, frame=fake_frame_url):
        ensure = ensure or (lambda *a, **kw: dict(self.info))
        stack = [mock.patch.object(self.links, "ensure_server", side_effect=ensure)]
        stack.append(mock.patch.object(self.links, "frame_url", frame, create=True))
        return stack

    def call(self, fn, **kw):
        patches = self.patched(**kw)
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in reversed(patches):
                p.stop()


class ListRouteTests(PluginApiCase):
    def test_shape_counts_and_urls(self):
        out = self.call(api.list_artifacts)
        self.assertEqual(set(out), {"running", "error", "command", "artifacts", "projects", "templates",
                                    "stale_viewer", "fenced_viewer"})
        self.assertIs(out["stale_viewer"], False)
        self.assertIs(out["fenced_viewer"], False)
        self.assertIs(out["running"], True)
        self.assertIsNone(out["error"])
        self.assertIsInstance(out["command"], str)
        (row,) = out["artifacts"]
        for key in ("status", "updated", "created", "kanban", "screens", "versions", "decisions", "comments",
                    "missing", "project", "title", "id", "template", "error"):
            self.assertIn(key, row)
        self.assertEqual((row["id"], row["title"], row["project"], row["status"]),
                         (self.art.id, "Demo", "acme", "review"))
        self.assertEqual(row["screens"], 2)
        self.assertEqual(row["decisions"], {"total": 1, "answered": 0})
        self.assertEqual(row["comments"], {"total": 1, "open": 1})
        self.assertEqual(row["kanban"], {"board": "shop", "task_id": "t_abc123"})
        base = f"http://127.0.0.1:{self.port}"
        self.assertEqual(row["viewer_url"], f"{base}/ft/{FRAME_TOKEN}/a/{self.art.id}")
        self.assertEqual(row["cover_url"], f"{base}/ft/{FRAME_TOKEN}/a/{self.art.id}/f/1-step.html")
        self.assertEqual(row["tab_url"], f"{base}/a/{self.art.id}")
        self.assertNotIn(FRAME_TOKEN, row["tab_url"])
        self.assertEqual(out["projects"], ["acme", "acme-tpl"])
        (tpl,) = out["templates"]
        self.assertEqual(tpl["project"], "acme-tpl")
        self.assertEqual(tpl["screens"], 1)
        self.assertEqual(tpl["viewer_url"], f"{base}/ft/{FRAME_TOKEN}/t/acme-tpl")
        json.dumps(out)  # serializable as is

    def test_fenced_viewer_in_use_is_reported_with_the_stop_command(self):
        note = "the viewer was started by an agent"
        out = self.call(api.list_artifacts,
                        ensure=lambda *a, **kw: {**self.info, "fenced": True, "note": note})
        self.assertIs(out["fenced_viewer"], True)
        self.assertIn(note, out["error"])
        self.assertIn("stop", out["command"])
        self.assertEqual(len(out["artifacts"]), 1)

    def test_ids_are_quoted_in_urls(self):
        captured = []

        def frame(path, info=None, data=None):
            captured.append(path)
            return "http://x" + path
        self.call(api.list_artifacts, frame=frame)
        self.assertIn(f"/a/{self.art.id}", captured)
        self.assertIn("/t/acme-tpl", captured)

    def test_no_cover_when_no_screens(self):
        """A missing folder (or one without screens) has cover None: cover_url is None, viewer_url is not."""
        shutil.rmtree(self.folder)
        out = self.call(api.list_artifacts)
        (row,) = out["artifacts"]
        self.assertTrue(row["missing"])
        self.assertIsNone(row["cover"])
        self.assertIsNone(row["cover_url"])
        self.assertEqual(row["viewer_url"], f"http://127.0.0.1:{self.port}/ft/{FRAME_TOKEN}/a/{self.art.id}")

    def test_without_frame_url_helper(self):
        """links.frame_url missing (or returning None): framed URLs are None, the rest still works."""
        with mock.patch.object(self.links, "ensure_server", return_value=dict(self.info)):
            had = hasattr(self.links, "frame_url")
            saved = getattr(self.links, "frame_url", None)
            if had:
                delattr(self.links, "frame_url")
            try:
                out = api.list_artifacts()
            finally:
                if had:
                    self.links.frame_url = saved
        (row,) = out["artifacts"]
        self.assertTrue(out["running"])
        self.assertIsNone(row["viewer_url"])
        self.assertIsNone(row["cover_url"])
        self.assertTrue(row["tab_url"].endswith(f"/a/{self.art.id}"))
        self.assertIsNone(out["templates"][0]["viewer_url"])

    def test_frame_url_raising_is_contained(self):
        def boom(*a, **kw):
            raise RuntimeError("no token")
        out = self.call(api.list_artifacts, frame=boom)
        self.assertIsNone(out["error"])
        self.assertIsNone(out["artifacts"][0]["viewer_url"])

    def test_server_failure_is_data(self):
        def fail(*a, **kw):
            raise self.links.LinkError("port 8797 busy")
        out = self.call(api.list_artifacts, ensure=fail)
        self.assertIs(out["running"], False)
        self.assertIn("port 8797 busy", out["error"])
        (row,) = out["artifacts"]  # the gallery still lists what exists
        self.assertEqual(row["id"], self.art.id)
        self.assertIsNone(row["viewer_url"])
        self.assertIsNone(row["cover_url"])
        self.assertIsNone(row["tab_url"])
        self.assertEqual(out["projects"], ["acme", "acme-tpl"])

    def test_store_failure_is_data(self):
        with mock.patch.object(self.store, "list_payload", side_effect=OSError("disk gone")):
            out = self.call(api.list_artifacts)
        self.assertIs(out["running"], True)
        self.assertIn("disk gone", out["error"])
        self.assertEqual((out["artifacts"], out["projects"], out["templates"]), ([], [], []))

    def test_registry_error_is_reported(self):
        payload = {"artifacts": [], "projects": [], "templates": [], "error": "registry.json is corrupt"}
        with mock.patch.object(self.store, "list_payload", return_value=payload):
            out = self.call(api.list_artifacts)
        self.assertEqual(out["error"], "registry.json is corrupt")

    def test_core_load_failure_is_data(self):
        with mock.patch.object(api, "core", side_effect=ImportError("broken")):
            out = api.list_artifacts()
        self.assertEqual(out, {"running": False, "error": "plugin code failed to load: broken",
                               "command": api.START_COMMAND, "artifacts": [], "projects": [], "templates": [],
                               "stale_viewer": False})

    def test_viewer_without_frame_token_is_reported(self):
        """A healthy viewer started by older plugin code has no frame token: say so and how to stop it."""
        old = {k: v for k, v in self.info.items() if k != "frame_token"}
        out = self.call(api.list_artifacts, ensure=lambda *a, **kw: dict(old))
        self.assertIs(out["running"], True)
        self.assertIs(out["stale_viewer"], True)
        self.assertIn("older than the Design page", out["error"])
        self.assertEqual(out["command"], self.links.command_hint("stop"))
        (row,) = out["artifacts"]
        self.assertIsNone(row["viewer_url"])
        self.assertTrue(row["tab_url"].endswith(f"/a/{self.art.id}"))


class RescanRouteTests(PluginApiCase):
    def test_rescan_adopts_new_folders_and_answers_like_list(self):
        from tests import make_artifact
        root = os.path.join(self.tmp, "root")
        os.makedirs(root)
        self.store.add_root(root)
        make_artifact(os.path.join(root, "shop", "maquetas"), "fresh", screens=1)
        out = self.call(api.rescan)
        self.assertEqual(out["added"], 1)
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["artifacts"]), 2)
        self.assertTrue(all(r["viewer_url"] for r in out["artifacts"]))

    def test_rescan_failure_is_data(self):
        with mock.patch.object(self.store, "scan", side_effect=OSError("cannot walk")):
            out = self.call(api.rescan)
        self.assertEqual(out["added"], 0)
        self.assertIn("cannot walk", out["error"])
        self.assertEqual(len(out["artifacts"]), 1)


class StatusRouteTests(PluginApiCase):
    def assert_flat(self, row):
        for key, value in row.items():
            self.assertNotIsInstance(value, (dict, list), key)

    def test_counts_are_numbers(self):
        out = self.call(api.status)
        self.assertTrue(out["running"])
        self.assertEqual(out["url"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(out["pid"], 4242)
        (row,) = out["artifacts"]
        self.assert_flat(row)
        self.assertEqual((row["screens"], row["decisions"], row["decisions_answered"], row["decisions_pending"]),
                         (2, 1, 0, 1))
        self.assertEqual((row["comments"], row["open_comments"]), (1, 1))
        self.assertEqual(row["url"], f"http://127.0.0.1:{self.port}/a/{self.art.id}")
        for key in ("id", "title", "project", "status", "missing"):
            self.assertIn(key, row)

    def test_malformed_counts_become_zero(self):
        bad = {"artifacts": [{"id": "x", "title": "X", "project": "", "status": "draft", "missing": False,
                              "screens": None, "decisions": "??", "comments": {"open": True}}]}
        with mock.patch.object(self.store, "list_payload", return_value=bad):
            out = self.call(api.status)
        (row,) = out["artifacts"]
        self.assert_flat(row)
        self.assertEqual((row["screens"], row["decisions"], row["comments"], row["open_comments"]), (0, 0, 0, 0))

    def test_server_failure_still_lists_flat_rows(self):
        def fail(*a, **kw):
            raise self.links.LinkError("cannot start")
        out = self.call(api.status, ensure=fail)
        self.assertFalse(out["running"])
        self.assertEqual(out["error"], "cannot start")
        (row,) = out["artifacts"]
        self.assert_flat(row)
        self.assertIsNone(row["url"])

    def test_core_load_failure_is_data(self):
        with mock.patch.object(api, "core", side_effect=ImportError("broken")):
            out = api.status()
        self.assertFalse(out["running"])
        self.assertIn("broken", out["error"])
        self.assertEqual(out["artifacts"], [])


class RealServerListTests(IsolatedCase):
    """/list against a real viewer server started by links.ensure_server (no mocks)."""

    def test_list_with_live_server(self):
        from tests import make_artifact
        store = api.core("store")
        links = api.core("links")
        art = store.add(make_artifact(self.tmp, "live", screens=1), title="Live", project="p")
        try:
            out = api.list_artifacts()
        finally:
            links.stop_server()
        self.assertTrue(out["running"], out["error"])
        (row,) = out["artifacts"]
        self.assertEqual(row["tab_url"], f"http://127.0.0.1:{self.port}/a/{art.id}")
        self.assertFalse(out["stale_viewer"])
        self.assertRegex(row["viewer_url"], rf"^http://127\.0\.0\.1:{self.port}/ft/[^/]+/a/{art.id}$")
        self.assertRegex(row["cover_url"], rf"^http://127\.0\.0\.1:{self.port}/ft/[^/]+/a/{art.id}/f/1-step\.html$")


if __name__ == "__main__":
    unittest.main()
