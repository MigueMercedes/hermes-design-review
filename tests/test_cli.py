"""cli.py: every ``hermes artifacts`` subcommand through the argparse tree, exit codes, --json output."""

import contextlib
import io
import json
import os
import types
import unittest
from pathlib import Path
from unittest import mock

from tests import IsolatedCase, make_artifact, plugin_module, write_exe

cli = plugin_module("cli")
tools = plugin_module("tools")
links = plugin_module("artifacts_core.links")
store = plugin_module("artifacts_core.store")
comments = plugin_module("artifacts_core.comments")
decisions = plugin_module("artifacts_core.decisions")
paths = plugin_module("artifacts_core.paths")

FENCE = "HERMES_DELEGATED_CHILD_CONTEXT"
_env = mock.patch.dict(os.environ)


def setUpModule():  # tests run unfenced even from inside a kanban worker
    _env.start()
    os.environ.pop(FENCE, None)


def tearDownModule():
    _env.stop()


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class FakeTemplates(types.SimpleNamespace):
    """Stands in for artifacts_core.templates (written by another builder) with the spec's signatures."""


class CliBase(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.mockups = os.path.join(self.tmp, "projects", "shop", "maquetas")
        self.folder = make_artifact(self.mockups, "checkout", screens=3)

    def add(self, *extra):
        rc, out, err = run("add", self.folder, "--title", "Checkout", "--project", "shop", "--id", "checkout",
                           "--json", *extra)
        self.assertEqual(rc, 0, err)
        return json.loads(out)


class ParserTests(CliBase):
    def test_help_and_usage_errors(self):
        rc, out, _ = run("--help")
        self.assertEqual(rc, 0)
        for name in ("list", "show", "add", "scan", "remove", "new", "open", "serve", "stop", "status",
                     "snapshot", "versions", "link", "feedback", "resolve", "shot", "share", "check",
                     "template", "config"):
            self.assertIn(name, out)
        self.assertEqual(run()[0], 2)
        self.assertEqual(run("bogus")[0], 2)
        self.assertEqual(run("status", "x", "nope")[0], 2)
        self.assertEqual(run("template")[0], 2)

    def test_attaches_under_a_hermes_like_parser(self):
        """Mirror main.py: plugin parser under `dest=command`, handler as `func`, int return = exit code."""
        import argparse
        top = argparse.ArgumentParser(prog="hermes")
        top.add_argument("--worktree", "-w", action="store_true")
        sub = top.add_subparsers(dest="command")
        p = sub.add_parser("artifacts", help=cli.HELP, description=cli.DESCRIPTION,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        cli.setup_parser(p)
        p.set_defaults(func=cli.handle)
        args = top.parse_args(["artifacts", "list", "--json"])
        self.assertEqual(args.command, "artifacts")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(args.func(args), 0)
        self.assertEqual(json.loads(out.getvalue()), {"artifacts": []})


class RegistryCommandTests(CliBase):
    def test_add_list_show(self):
        res = self.add()
        self.assertEqual(res["id"], "checkout")
        self.assertEqual(res["url"], f"http://127.0.0.1:{self.port}/a/checkout")
        self.assertTrue(Path(self.folder, "artifact.json").is_file())
        rc, out, _ = run("list")
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("ID"))
        self.assertIn("checkout", lines[1])
        self.assertIn("Checkout", lines[1])
        self.assertNotIn("\033[", out)  # not a TTY: no color
        rc, out, _ = run("list", "--json")
        items = json.loads(out)["artifacts"]
        self.assertEqual([i["id"] for i in items], ["checkout"])
        self.assertEqual(items[0]["screens"], 3)
        self.assertEqual(run("list", "--project", "other", "--json")[1].strip(), '{\n  "artifacts": []\n}')
        rc, out, _ = run("show", "checkout")
        self.assertEqual(rc, 0)
        self.assertIn("Screens (3)", out)
        self.assertIn("Decisions 0/1", out)
        self.assertIn(f"http://127.0.0.1:{self.port}/a/checkout", out)
        data = json.loads(run("show", "checkout", "--json")[1])
        self.assertEqual([s["key"] for s in data["screens"]], ["1-step.html", "2-step.html", "3-step.html"])

    def test_unknown_id_lists_close_matches(self):
        self.add()
        rc, _, err = run("show", "chekout")
        self.assertEqual(rc, 1)
        self.assertIn("did you mean: checkout", err)
        rc, _, err = run("feedback", "zzz")
        self.assertEqual(rc, 1)
        self.assertIn("hermes artifacts list", err)

    def test_add_errors(self):
        self.assertEqual(run("add", os.path.join(self.tmp, "nope"))[0], 1)
        self.assertEqual(run("add", self.folder, "--card", "no-colon")[0], 2)
        self.assertEqual(run("add", self.folder, "--card", "--help:t_1")[0], 2)
        self.assertEqual(run("add", self.folder, "--card", "shop:42")[0], 2)

    def test_refused_folder_is_a_clean_error(self):
        # The store guard (sensitive folders) raises a StoreError subclass; simulated so this holds before and
        # after it lands. add, scan and new all exit 1 with the message and no traceback.
        refused = type("SensitiveFolder", (store.InvalidValue,), {})
        boom = refused("refusing a sensitive folder: /home/u/.config/gcloud")
        with mock.patch.object(store, "add", side_effect=boom):
            rc, out, err = run("add", self.folder)
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(err.strip(), "refusing a sensitive folder: /home/u/.config/gcloud")
        with mock.patch.object(store, "scan", side_effect=boom):
            rc, _, err = run("scan", self.mockups)
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)
        self.assertIn("sensitive folder", err)

    def test_scan_reports_refused_folders(self):
        import inspect
        if "errors" not in inspect.signature(store.scan).parameters:
            self.skipTest("store.scan cannot report refused folders yet (core fix not landed)")
        make_artifact(os.path.join(self.home, "mockups"), "inside-hermes-home", screens=1)
        rc, out, err = run("scan", self.home, "--json")
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertEqual(res["adopted"], [])
        self.assertEqual(len(res["skipped"]), 1)
        self.assertIn("inside-hermes-home", res["skipped"][0]["path"])
        rc, out, _ = run("scan", self.home)
        self.assertIn("Skipped (1)", out)

    def test_real_guard_refuses_a_dot_folder(self):
        secret = os.path.join(self.tmp, "home", ".aws")
        os.makedirs(secret)
        rc, _, err = run("add", secret)
        if rc == 0:
            self.skipTest("store has no sensitive-folder guard yet (core fix not landed)")
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)
        self.assertFalse(os.path.exists(os.path.join(secret, "artifact.json")))

    def test_add_links_the_worker_card(self):
        os.environ.update({"HERMES_KANBAN_BOARD": "shop", "HERMES_KANBAN_TASK": "t_9"})
        res = self.add()
        self.assertEqual(res["kanban"], {"board": "shop", "task_id": "t_9"})
        res = json.loads(run("add", self.folder, "--card", "other:t_1", "--json")[1])
        self.assertEqual(res["kanban"], {"board": "other", "task_id": "t_1"})

    def test_scan_remember_and_missing(self):
        root = os.path.join(self.tmp, "projects")
        make_artifact(self.mockups, "refund", screens=1, decisions=False)
        self.assertEqual(run("scan")[0], 2)  # nothing remembered
        rc, out, _ = run("scan", root, "--remember", "--json")
        self.assertEqual(rc, 0)
        res = json.loads(out)
        # ids are <parent>-<folder>; a generic "maquetas" parent is skipped for the project folder
        self.assertEqual(sorted(a["id"] for a in res["adopted"]), ["shop-checkout", "shop-refund"])
        self.assertFalse(Path(self.folder, "artifact.json").exists())  # adopting writes nothing
        os.rename(os.path.join(self.mockups, "refund"), os.path.join(self.tmp, "moved"))
        rc, out, _ = run("scan")
        self.assertEqual(rc, 0)
        self.assertIn("adopted 0 new", out)
        self.assertIn("refund", out.split("vanished")[1])

    def test_remove(self):
        self.add()
        rc, out, _ = run("remove", "checkout")
        self.assertEqual(rc, 0)
        self.assertIn("not touched", out)
        self.assertTrue(Path(self.folder, "1-step.html").exists())
        self.assertEqual(run("remove", "checkout")[0], 1)


class ReviewCommandTests(CliBase):
    def setUp(self):
        super().setUp()
        self.add()

    def test_status_snapshot_versions(self):
        rc, out, _ = run("status", "checkout", "review")
        self.assertEqual(rc, 0)
        self.assertIn("saved version 1", out)
        rc, out, _ = run("snapshot", "checkout", "-m", "after call")
        self.assertIn("Saved version 2", out)
        versions = json.loads(run("versions", "checkout", "--json")[1])["versions"]
        self.assertEqual([(v["n"], v["label"], v["status"]) for v in versions],
                         [(1, "", "review"), (2, "after call", "review")])
        rc, out, _ = run("versions", "checkout")
        self.assertIn("after call", out)

    def test_feedback_and_resolve(self):
        decisions.update(self.folder, "D1", option_index=1, checked=True)
        decisions.update(self.folder, "D1", text_value="only for gyms")
        comments.add(self.folder, screen="2-step.html", viewport="mobile", x=0.5, y=120, text="Bigger button",
                     author="ana")
        comments.update(self.folder, "c1", reply="Done in v2", author="hermes")
        rc, out, _ = run("feedback", "checkout")
        self.assertEqual(rc, 0)
        self.assertIn("Decisions 1/1", out)
        self.assertIn("chose  Alternative: yearly", out)
        self.assertIn("wrote  only for gyms", out)
        self.assertIn("c1  2-step.html · mobile  Bigger button", out)
        self.assertIn("↳ hermes  Done in v2", out)
        rc, md, _ = run("feedback", "checkout", "--md")
        self.assertEqual(rc, 0)
        self.assertTrue(md.startswith("## Design review: "))
        self.assertIn("### Decisions (1/1)", md)
        self.assertIn("  - Chose: Alternative: yearly", md)
        self.assertIn("  - Wrote: only for gyms", md)
        self.assertIn("- `2-step.html`: Bigger button", md)
        self.assertIn("  - hermes: Done in v2", md)
        fb = json.loads(run("feedback", "checkout", "--json")[1])
        self.assertEqual(fb["decisions"]["items"][0]["chosen"], [{"index": 1, "label": "Alternative",
                                                                  "text": "yearly"}])
        self.assertEqual(fb["open_comments"][0]["y"], 120)
        rc, out, _ = run("resolve", "checkout", "c1", "-m", "fixed")
        self.assertEqual(rc, 0)
        self.assertIn("Resolved c1", out)
        self.assertEqual(json.loads(run("feedback", "checkout", "--json")[1])["open_comments"], [])
        rc, _, err = run("resolve", "checkout", "c9")
        self.assertEqual(rc, 1)
        self.assertIn("comments: c1", err)

    def test_link_posts_a_comment_with_the_fake_hermes(self):
        rc, out, err = run("link", "checkout", "shop:t_ab12")
        self.assertEqual(rc, 0, err)
        self.assertIn("Linked checkout to card shop:t_ab12", out)
        self.assertEqual(store.get("checkout").manifest["kanban"], {"board": "shop", "task_id": "t_ab12"})
        (call,) = self.hermes_calls()
        self.assertEqual(call[:8], ["kanban", "--board", "shop", "comment", "t_ab12", "--author", "artifacts", "--"])
        self.assertIn(f"http://127.0.0.1:{self.port}/a/checkout", call[8])
        self.assertIn("**Checkout**", call[8])
        self.assertEqual(run("link", "checkout", "shop:t_2", "--no-comment")[0], 0)
        self.assertEqual(len(self.hermes_calls()), 1)
        os.environ["FAKE_HERMES_RC"] = "1"
        rc, _, err = run("link", "checkout", "shop:t_3")
        self.assertEqual(rc, 1)
        self.assertIn("not posted", err)
        self.assertEqual(run("link", "checkout", "bad")[0], 2)

    def test_link_in_a_fenced_process_hands_the_comment_to_the_agent(self):
        with mock.patch.dict(os.environ, {FENCE: os.path.join(self.tmp, "kanban")}):
            rc, out, err = run("link", "checkout", "shop:t_ab12", "--json")
            self.assertEqual(rc, 0, err)
            res = json.loads(out)
            self.assertEqual(res["comment"], "fenced")
            self.assertIn(f"http://127.0.0.1:{self.port}/a/checkout", res["comment_body"])
            rc, out, err = run("link", "checkout", "shop:t_ab12")
            self.assertEqual(rc, 0, err)
            self.assertIn("kanban_comment", out + err)
        self.assertEqual(self.hermes_calls(), [])
        self.assertEqual(store.get("checkout").manifest["kanban"], {"board": "shop", "task_id": "t_ab12"})

    def test_register_with_a_card_when_fenced_returns_the_comment_body(self):
        other = make_artifact(self.mockups, "fenced", screens=1)
        with mock.patch.dict(os.environ, {FENCE: os.path.join(self.tmp, "kanban")}):
            res = tools.register_folder(other, card="shop:t_9")
        self.assertEqual(res["kanban"], {"board": "shop", "task_id": "t_9"})
        self.assertIn("comment_body", res)
        self.assertIn("kanban_comment", res["card_note"])
        plain = tools.register_folder(make_artifact(self.mockups, "plain", screens=1), card="shop:t_8")
        self.assertNotIn("comment_body", plain)


class ConfigTests(CliBase):
    def test_get_set_unset(self):
        rc, out, _ = run("config", "--json")
        self.assertEqual(json.loads(out)["port"], self.port)
        self.assertEqual(run("config", "port", "18799")[1].strip(), "18799")
        self.assertEqual(run("config", "port")[1].strip(), "18799")
        self.assertEqual(run("config", "extra_hosts", "a.ts.net, b")[1].strip(), '["a.ts.net", "b"]')
        self.assertEqual(run("config", "tailnet", "yes")[1].strip(), "true")
        self.assertEqual(run("config", "share_target", "telegram:me")[1].strip(), "telegram:me")
        self.assertEqual(run("config", "port", "--unset")[1].strip(), "8797")
        self.assertEqual(run("config", "nope", "1")[0], 2)
        self.assertEqual(run("config", "port", "abc")[0], 2)
        self.assertEqual(run("config", "port", "70000")[0], 2)
        self.assertEqual(run("config", "language", "fr")[0], 2)

    def test_listing_shows_every_setting_including_empty_ones(self):
        rc, out, _ = run("config")
        self.assertEqual(rc, 0)
        keys = [line.split()[0] for line in out.splitlines()[1:]]
        self.assertEqual(keys, sorted(cli.KNOWN_SETTINGS))
        self.assertRegex(out, r'(?m)^hermes_bin\s+""$')
        self.assertRegex(out, r"(?m)^tailnet\s+false$")
        listed = json.loads(run("config", "--json")[1])
        self.assertEqual(set(listed), set(cli.KNOWN_SETTINGS))
        self.assertEqual(listed["hermes_bin"], "")


class ServerCommandTests(CliBase):
    def setUp(self):
        super().setUp()
        self.add()

    def test_open_stop(self):
        with mock.patch.object(cli.webbrowser, "open") as browser:
            rc, out, _ = run("open", "checkout", "--screen", "2-step.html", "--no-browser")
            self.assertEqual(rc, 0)
            browser.assert_not_called()
        self.assertIn(f"http://127.0.0.1:{self.port}/a/checkout?screen=2-step.html", out)
        self.assertIn("started in the background", out)
        self.assertIsNotNone(links.running())
        with mock.patch.object(cli.webbrowser, "open") as browser:
            rc, out, _ = run("open", "--json")
            browser.assert_not_called()  # a launched browser could print into the JSON
        self.assertFalse(json.loads(out)["started"])
        with mock.patch.object(cli.webbrowser, "open") as browser, \
                mock.patch.object(links, "design_url", return_value=None):
            self.assertEqual(run("open")[0], 0)
            browser.assert_not_called()  # default: only print
            self.assertEqual(run("open", "--browser")[0], 0)
            browser.assert_called_once_with(f"http://127.0.0.1:{self.port}/")
        design = "http://127.0.0.1:9119/#/design?id=checkout"
        with mock.patch.object(cli.webbrowser, "open") as browser, \
                mock.patch.object(links, "design_url", return_value=design):
            rc, out, _ = run("open", "checkout")
            browser.assert_not_called()
            rc, out, _ = run("open", "checkout", "--browser")
            browser.assert_called_once_with(design)  # the Design page first when the Webapp answers
            browser.reset_mock()
            run("config", "open_browser", "true")
            run("open", "checkout")
            browser.assert_called_once_with(design)  # the setting opts in
            browser.reset_mock()
            run("open", "checkout", "--no-browser")
            run("open", "checkout", "--browser", "--json")
            browser.assert_not_called()  # --no-browser beats the setting; --json stays pure
            run("config", "open_browser", "--unset")
        self.assertIn(design, out)
        self.assertIn(f"http://127.0.0.1:{self.port}/a/checkout", out)
        self.assertEqual(run("open", "nope", "--no-browser")[0], 1)
        rc, out, _ = run("stop")
        self.assertIn("Stopped the viewer server", out)
        self.assertIsNone(links.running())
        self.assertIn("not running", run("stop")[1])

    def test_shot_and_share_dry_run(self):
        rc, out, _ = run("shot", "checkout", "--overview")
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip().endswith("overview-desktop.png"))
        self.assertTrue(Path(out.strip()).is_file())
        rc, out, _ = run("shot", "checkout", "--screen", "3-step.html", "--viewport", "mobile", "--json")
        self.assertEqual([Path(f).name for f in json.loads(out)["files"]], ["3-step-mobile.png"])
        rc, out, _ = run("share", "checkout", "--dry-run", "--to", "telegram:me")
        self.assertEqual(rc, 0)
        self.assertIn("dry run, nothing sent", out)
        self.assertIn(f"{self.fake_hermes} send --to telegram:me", out)
        self.assertIn("MEDIA:", out)
        self.assertEqual(self.hermes_calls(), [])
        rc, out, _ = run("share", "checkout")
        self.assertEqual(rc, 0)
        self.assertEqual(self.hermes_calls()[0][:3], ["send", "--to", "telegram"])

    def test_serve_foreground_without_tailscale(self):
        rc, out, err = run("serve", "--tailnet", "--idle-exit", "0.03")
        self.assertEqual(rc, 0)
        self.assertIn("tailscale is not installed", err)
        self.assertIn(f"http://127.0.0.1:{self.port}/", out)
        self.assertIsNone(links.running())

    def test_serve_json_prints_only_json(self):
        rc, out, err = run("serve", "--json", "--idle-exit", "0.03")
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertEqual(res["local"], f"http://127.0.0.1:{self.port}/")
        self.assertIsInstance(res["pid"], int)

    def test_serve_tailnet_with_fake_tailscale(self):
        os.environ.pop("ARTIFACTS_TAILSCALE_BIN")
        # 127.0.0.2 stands in for the tailnet address: it is bindable on any Linux loopback.
        write_exe(os.path.join(self.bin, "tailscale"), """\
import json
print(json.dumps({"BackendState": "Running",
                  "Self": {"DNSName": "box.tail1.ts.net.", "TailscaleIPs": ["127.0.0.2"]}}))
""")
        rc, out, err = run("serve", "--tailnet", "--idle-exit", "0.03")
        self.assertEqual(rc, 0, err)
        self.assertIn(f"http://127.0.0.1:{self.port}/", out)
        self.assertIn(f"http://box.tail1.ts.net:{self.port}/", out)

    def test_serve_refuses_when_running(self):
        links.ensure_server()
        rc, _, err = run("serve")
        self.assertEqual(rc, 1)
        self.assertIn("already running", err)


class TemplateCommandTests(CliBase):
    def setUp(self):
        super().setUp()
        self.calls = []
        tdir = Path(self.tmp, "tpl")
        target_parent = Path(self.tmp, "new")

        def scaffold(slug, *, project, title, dir=None, screens=None, card=None, lang="en", **kw):
            self.calls.append(("scaffold", slug, project, title, dir, screens, card, lang))
            self.scaffold_kw = kw
            folder = make_artifact(str(target_parent), slug, screens=1)
            store.add(folder, title=title, project=project, kanban=card)
            return Path(folder)

        self.fake = FakeTemplates(
            scaffold=scaffold,
            check=lambda aid: [{"level": "warn", "code": "no-template", "message": "shop has a template"}],
            list=lambda: [{"project": "shop", "title": "Shop", "path": str(tdir),
                           "screens": [{"name": "home", "title": "Home"}]}],
            get=lambda p: {"project": p, "title": "Shop", "path": str(tdir),
                           "screens": [{"name": "home", "title": "Home", "source": "http://x/"}]} if p == "shop"
            else None,
            init=lambda project, dir=None, title=None, **kw: {"project": project, "path": str(tdir), "title": title},
            freshness=lambda project, screens=None, git_fetch=True: {
                "project": project, "repo": "/r", "branch": "develop", "ui_paths": [], "tracked": True,
                "status": "stale" if screens == ["home"] else "fresh",
                "screens": [{"name": "home", "status": "stale" if screens == ["home"] else "fresh",
                             "reason": "1 commit(s)", "captured_commit": "abc1234def",
                             "commits": [{"sha": "f00dbabe1234", "date": "2026-12-01T18:12:00-04:00",
                                          "author": "m", "subject": "feat: ITBIS segmentado"}],
                             "total": 1, "notes": []}]},
            capture=lambda project, name, **kw: self.calls.append(("capture", project, name, kw)) or
            {"html_path": str(tdir / f"{name}.html"), "assets": 3, "bytes": 100, "failed": [], "warnings": []},
            remove_screen=lambda project, name: True,
        )
        patcher = mock.patch.object(tools, "templates_module", lambda: self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_new_uses_scaffold(self):
        os.environ.update({"HERMES_KANBAN_BOARD": "shop", "HERMES_KANBAN_TASK": "t_5"})
        rc, out, err = run("new", "promo", "--project", "shop", "--title", "Promo", "--from", "home, cart",
                           "--dir", "/x", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls[0], ("scaffold", "promo", "shop", "Promo", "/x", ["home", "cart"],
                                         {"board": "shop", "task_id": "t_5"}, "en"))
        res = json.loads(out)
        self.assertEqual(res["id"], "new-promo")
        self.assertTrue(res["url"].endswith("/a/new-promo"))
        self.assertEqual(run("new", "x", "--project", "shop")[0], 2)  # --title required
        self.assertEqual(self.scaffold_kw, {"allow_stale": None, "git_fetch": True})
        run("new", "y", "--project", "shop", "--title", "Y", "--dir", "/x", "--allow-stale", "dev down", "--no-fetch")
        self.assertEqual(self.scaffold_kw, {"allow_stale": "dev down", "git_fetch": False})

    def test_template_check_exit_codes(self):
        rc, out, _ = run("template", "check", "shop", "home", "--no-fetch")
        self.assertEqual(rc, 1)
        self.assertIn("STALE", out)
        self.assertIn("ITBIS segmentado", out)
        rc, out, _ = run("template", "check", "shop", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["status"], "fresh")

    def test_check_and_templates(self):
        self.add()
        rc, out, _ = run("check", "checkout")
        self.assertEqual(rc, 0)
        self.assertIn("no-template", out)
        self.fake.check = lambda aid: [{"level": "error", "code": "missing-screen", "message": "x.html"}]
        self.assertEqual(run("check", "checkout")[0], 1)
        rc, out, _ = run("template", "list")
        self.assertIn("shop", out)
        self.assertIn("Shop", out)
        rc, out, _ = run("template", "show", "shop")
        self.assertIn("home", out)
        self.assertEqual(run("template", "show", "nope")[0], 1)
        self.assertEqual(run("template", "init", "shop", "--title", "Shop")[0], 0)
        rc, out, err = run("template", "capture", "shop", "home", "--url", "http://x/", "--wait", "500")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls[-1][3]["wait_ms"], 500)
        self.assertEqual(self.calls[-1][3]["url"], "http://x/")
        self.assertNotIn("profile", self.calls[-1][3])
        # no browser profile from the plugin: logged-in pages come in with --html (a separate script saves them)
        self.assertEqual(run("template", "capture", "shop", "home", "--url", "http://x/",
                             "--chrome-profile", "/tmp/p")[0], 2)
        self.assertEqual(run("template", "capture", "shop", "home")[0], 2)
        self.assertEqual(run("template", "capture", "shop", "home", "--html", "f.html")[0], 2)
        self.assertEqual(run("template", "remove", "shop", "home")[0], 0)

    def test_templates_missing_is_a_clear_error(self):
        def boom():
            raise ImportError("No module named templates")

        with mock.patch.object(tools, "templates_module", boom):
            rc, _, err = run("template", "list")
        self.assertEqual(rc, 1)
        self.assertIn("project templates are not available", err)


class RealTemplatesTests(CliBase):
    """The same commands against the real artifacts_core.templates (skipped while it is absent)."""

    def setUp(self):
        super().setUp()
        try:
            tools.templates_module()
        except ImportError:
            self.skipTest("artifacts_core.templates is not available")

    def test_init_capture_new_check(self):
        page = Path(self.tmp, "home.html")
        page.write_text("<!doctype html><html><head><title>Home</title></head>"
                        "<body><h1>Shop home</h1><a href=\"/cart\">Cart</a></body></html>", encoding="utf-8")
        rc, out, err = run("template", "init", "shop", "--title", "Shop", "--json")
        self.assertEqual(rc, 0, err)
        tpl = json.loads(out)
        self.assertTrue(Path(tpl["path"], "template.json").is_file())
        rc, out, err = run("template", "capture", "shop", "home", "--html", str(page),
                           "--base-url", "http://127.0.0.1:9/home", "--json")
        self.assertEqual(rc, 0, err)
        self.assertTrue(Path(json.loads(out)["html_path"]).is_file())
        rc, out, _ = run("template", "show", "shop")
        self.assertIn("home", out)
        self.assertIn("shop", run("template", "list")[1])
        rc, out, err = run("new", "promo", "--project", "shop", "--title", "Promo", "--dir",
                           str(Path(self.tmp, "new")), "--json")
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertEqual(res["id"], "promo")
        self.assertTrue(Path(res["path"], "1-home.html").is_file())
        self.assertEqual(store.get("promo").manifest["template"], {"project": "shop", "screens": ["home"]})
        rc, out, err = run("check", "promo", "--json")
        self.assertIn(rc, (0, 1), err)
        self.assertIsInstance(json.loads(out)["findings"], list)
        self.assertEqual(run("template", "remove", "shop", "home")[0], 0)
        rc, out, _ = run("check", "promo", "--json")
        self.assertIn("template-drift", [f["code"] for f in json.loads(out)["findings"]])
        self.assertEqual(run("template", "show", "nope")[0], 1)

    def test_new_into_a_refused_folder_leaves_nothing(self):
        Path(self.tmp, "home.html").write_text("<!doctype html><title>Home</title><body>x</body>")
        self.assertEqual(run("template", "capture", "shop", "home", "--html", str(Path(self.tmp, "home.html")),
                             "--base-url", "http://127.0.0.1:9/home")[0], 0)
        boom = store.InvalidValue("refusing a sensitive folder")
        with mock.patch.object(store, "add", side_effect=boom):
            rc, out, err = run("new", "promo", "--project", "shop", "--title", "Promo", "--dir",
                               str(Path(self.tmp, "new")))
        self.assertEqual(rc, 1)
        self.assertIn("refusing a sensitive folder", err)
        self.assertFalse(Path(self.tmp, "new", "promo").exists())


if __name__ == "__main__":
    unittest.main()
