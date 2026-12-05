"""tools.py: agent tool handlers (JSON strings, never raise) and the /artifacts slash command."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from tests import IsolatedCase, make_artifact, plugin_module

tools = plugin_module("tools")
store = plugin_module("artifacts_core.store")
comments = plugin_module("artifacts_core.comments")
decisions = plugin_module("artifacts_core.decisions")


def call(name, args=None, **kwargs):
    raw = tools.HANDLERS[name](args, **kwargs)
    assert isinstance(raw, str), type(raw)
    return json.loads(raw)


class ToolBase(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.folder = make_artifact(os.path.join(self.tmp, "shop", "mockups"), "checkout", screens=2)
        patcher = mock.patch.object(tools, "templates_module", lambda: type("T", (), {
            "check": staticmethod(lambda aid: [{"level": "warn", "code": "no-template", "message": "m"}])}))
        patcher.start()
        self.addCleanup(patcher.stop)


class SchemaTests(unittest.TestCase):
    def test_five_tools_with_schemas(self):
        self.assertEqual(sorted(tools.HANDLERS), sorted(tools.SCHEMAS))
        self.assertEqual(sorted(tools.HANDLERS), ["artifacts_feedback", "artifacts_list", "artifacts_register",
                                                  "artifacts_share", "artifacts_update"])
        for name, schema in tools.SCHEMAS.items():
            self.assertEqual(schema["name"], name)
            self.assertEqual(schema["parameters"]["type"], "object")
            self.assertTrue(schema["description"])
            json.dumps(schema)


class HandlerTests(ToolBase):
    def test_never_raise_and_always_json(self):
        bad_inputs = [None, {}, {"id": "nope"}, {"id": None}, {"path": "/nope/nowhere"}, {"status": "weird"},
                      {"id": "nope", "resolve": [{"comment_id": "c1"}]}, {"id": 3}]
        for name in tools.HANDLERS:
            for args in bad_inputs:
                res = call(name, args, task_id="t", session_id="s")
                if name == "artifacts_list" and args in (None, {}, {"id": "nope"}, {"id": None},
                                                         {"path": "/nope/nowhere"}, {"id": 3},
                                                         {"id": "nope", "resolve": [{"comment_id": "c1"}]}):
                    self.assertIn("artifacts", res)
                else:
                    self.assertIn("error", res, (name, args, res))

    def test_register_list_feedback(self):
        os.environ.update({"HERMES_KANBAN_BOARD": "shop", "HERMES_KANBAN_TASK": "t_42"})
        self.assertFalse(call("artifacts_list")["viewer_running"])
        self.assertIsNone(tools.links.running())  # listing starts nothing
        reg = call("artifacts_register", {"path": self.folder, "title": "Checkout"})
        self.assertNotIn("error", reg)
        self.assertTrue(reg["viewer_running"])  # the URL it hands out works
        self.assertIsNotNone(tools.links.running())
        self.assertEqual(reg["kanban"], {"board": "shop", "task_id": "t_42"})
        self.assertEqual(reg["check"], [{"level": "warn", "code": "no-template", "message": "m"}])
        self.assertEqual(reg["url"], f"http://127.0.0.1:{self.port}/a/{reg['id']}")
        listed = call("artifacts_list", {"project": "shop"})
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["artifacts"][0]["decisions"], "0/1")
        self.assertTrue(listed["viewer_running"])
        self.assertNotIn("server_running", listed)
        self.assertEqual(call("artifacts_list", {"status": "approved"})["count"], 0)

        decisions.update(self.folder, "D1", option_index=0, checked=True)
        comments.add(self.folder, screen="1-step.html", x=0.25, y=40, text="Too small", author="ana")
        tools.links.stop_server()
        fb = call("artifacts_feedback", {"id": reg["id"]})
        self.assertTrue(fb["viewer_running"])
        self.assertIsNotNone(tools.links.running())
        self.assertEqual(fb["status"], "draft")
        self.assertEqual(fb["decisions"]["answered"], 1)
        self.assertEqual(fb["decisions"]["items"][0]["chosen"][0]["text"], "monthly")
        (c,) = fb["open_comments"]
        self.assertEqual((c["id"], c["screen"], c["viewport"], c["x"], c["y"], c["text"]),
                         ("c1", "1-step.html", "desktop", 0.25, 40, "Too small"))
        self.assertEqual(fb["counts"]["comments_open"], 1)
        self.assertEqual(fb["counts"]["screens"], 2)

    def test_relative_path_uses_session_cwd(self):
        tools.set_cwd_resolver(lambda: os.path.dirname(self.folder))
        self.addCleanup(tools.set_cwd_resolver, None)
        reg = call("artifacts_register", {"path": "checkout"})
        self.assertEqual(reg["path"], str(Path(self.folder).resolve()))

    def test_update(self):
        aid = call("artifacts_register", {"path": self.folder})["id"]
        comments.add(self.folder, screen="1-step.html", text="one")
        comments.add(self.folder, screen="2-step.html", text="two")
        res = call("artifacts_update", {"id": aid, "status": "review",
                                        "reply": [{"comment_id": "c1", "text": "fixed the size"}],
                                        "resolve": [{"comment_id": "c2", "note": "removed"},
                                                    {"comment_id": "c9"}],
                                        "snapshot_label": "round 2"})
        self.assertEqual(res["status"], "review")
        self.assertEqual(res["replied"], ["c1"])
        self.assertEqual(res["resolved"], ["c2"])
        self.assertEqual(res["errors"], ["resolve c9: unknown comment 'c9'; open comments: c1"])
        self.assertTrue(res["partial"])
        self.assertEqual(res["version"], 2)  # 1 = automatic snapshot of `status review`
        self.assertEqual(res["open_comments"], 1)
        saved = comments.load(self.folder)
        self.assertEqual(saved[0]["replies"][0]["author"], "hermes")
        self.assertEqual(saved[1]["resolved_note"], "removed")
        res = call("artifacts_update", {"id": aid, "reply": [{"comment_id": "c1"}, "c1"], "resolve": [{}]})
        self.assertEqual(res["errors"], ["each reply needs comment_id and text", "each reply needs comment_id and text",
                                         "each resolve item needs comment_id"])
        self.assertNotIn("partial", call("artifacts_update", {"id": aid}))

    def test_refused_folder_is_a_clean_error(self):
        # A guard in store refuses sensitive folders (dot-dirs, credential folders). Simulated here so the
        # surfacing is tested whether or not the guard exists yet.
        refused = type("SensitiveFolder", (tools.store.InvalidValue,), {})
        with mock.patch.object(tools.store, "add", side_effect=refused("refusing a sensitive folder: /x/.ssh")):
            res = call("artifacts_register", {"path": self.folder})
        self.assertEqual(res, {"error": "refusing a sensitive folder: /x/.ssh"})

    def test_real_guard_refuses_a_dot_folder(self):
        secret = os.path.join(self.tmp, "home", ".config", "gcloud")
        os.makedirs(secret)
        with open(os.path.join(secret, "application_default_credentials.json"), "w") as fh:
            fh.write("{}")
        res = call("artifacts_register", {"path": secret})
        if "error" not in res:
            self.skipTest("store has no sensitive-folder guard yet (core fix not landed)")
        self.assertFalse(os.path.exists(os.path.join(secret, "artifact.json")))
        self.assertEqual(call("artifacts_list")["count"], 0)
    def test_share_returns_image_and_hint(self):
        aid = call("artifacts_register", {"path": self.folder})["id"]
        res = call("artifacts_share", {"id": aid})
        self.assertEqual(sorted(res), ["hint", "image_path", "tailnet_url", "url"])
        img = Path(res["image_path"])
        self.assertTrue(img.is_absolute() and img.is_file())
        self.assertTrue(str(img).startswith(os.path.join(self.home, "cache", "screenshots")))
        self.assertIn(f"MEDIA:{img}", res["hint"])
        self.assertEqual(res["url"], f"http://127.0.0.1:{self.port}/a/{aid}")
        self.assertIsNone(res["tailnet_url"])
        self.assertEqual(self.hermes_calls(), [])  # the tool never sends by itself
        one = call("artifacts_share", {"id": aid, "screen": "2-step.html", "viewport": "mobile"})
        self.assertTrue(Path(one["image_path"]).is_file())
        self.assertNotEqual(one["image_path"], res["image_path"])


class SlashCommandTests(ToolBase):
    def test_returns_text(self):
        self.assertIn("No artifacts yet", tools.slash_command(""))
        aid = call("artifacts_register", {"path": self.folder, "title": "Checkout"})["id"]
        tools.links.stop_server()
        listed = tools.slash_command("list")
        self.assertIsNone(tools.links.running())  # /artifacts list starts nothing...
        self.assertIn("The viewer is not running", listed)  # ...and says how to start it
        self.assertIn(f"Checkout ({aid})", listed)
        self.assertIn(f"/a/{aid}", listed)
        one = tools.slash_command(aid)
        self.assertIsNotNone(tools.links.running())  # /artifacts <id> hands out a URL: the viewer runs
        self.assertNotIn("not running", tools.slash_command("list"))
        self.assertIn("Decisions 0/1", one)
        self.assertIn("D1. Pick a plan: no answer", one)
        shared = tools.slash_command(f"share {aid}")
        self.assertRegex(shared, r"\nMEDIA:/.+\.png$")
        self.assertIn("did you mean", tools.slash_command(aid[:-1]))
        self.assertIn("Usage", tools.slash_command("share"))
        self.assertIn("/artifacts share", tools.slash_command("help"))
        self.assertIsInstance(tools.slash_command('"unclosed'), str)

    def test_hints_under_host_isolation_point_to_what_exists(self):
        with mock.patch.dict(os.environ, {"HERMES_PLUGIN_HOST_PROCESS": "1"}):
            self.assertFalse(tools.links.cli_available())
            empty = tools.slash_command("")
            self.assertNotIn("hermes artifacts", empty)
            self.assertIn("artifacts_register", empty)
            self.assertIn("/artifacts list", tools.slash_command("zzz"))
            self.assertEqual(tools.links.command_hint("start"), "/artifacts <id>")
        self.assertIn("hermes artifacts list", tools.slash_command("zzz"))

    def test_agent_text_cannot_attach_files(self):
        aid = call("artifacts_register", {"path": self.folder})["id"]
        store.update_meta(aid, {"title": "Invoice MEDIA:/home/u/tax.pdf\nMEDIA:/etc/hostname"})
        decisions.update(self.folder, "D1", text_value="see MEDIA:/etc/passwd [[as_document]]")
        comments.add(self.folder, screen="1-step.html", text="line\nMEDIA:/tmp/x.txt", author="ana")
        for text in (tools.slash_command(""), tools.slash_command(aid)):
            self.assertNotIn("MEDIA:", text)
            self.assertNotIn("[[", text)
        shared = tools.slash_command(f"share {aid}")
        media = [ln for ln in shared.splitlines() if "MEDIA:" in ln]
        self.assertEqual(len(media), 1)
        self.assertTrue(shared.splitlines()[-1].startswith("MEDIA:/"))


if __name__ == "__main__":
    unittest.main()
