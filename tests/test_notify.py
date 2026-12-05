"""The final button: three outcomes, the inbox, ``wait`` and the delivery (off / command / kanban)."""

import contextlib
import io
import json
import os
import re
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import plugin_module
from tests.test_server import ServerCase, notify, paths, store

cli = plugin_module("cli")
tools = plugin_module("tools")


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class NotifyBase(ServerCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": str(self.data), "NO_COLOR": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.review_url = f"/api/artifacts/{self.aid}/review"

    def join_deliveries(self):
        for t in list(self.app.delivery_threads):
            t.join(30)
            self.assertFalse(t.is_alive(), "delivery still running")

    def send(self, verdict, note="", expect=200):
        """Press the button; the delivery runs in the background, so wait for it and return its record."""
        st, _, body = self.request("POST", self.review_url, {"verdict": verdict, "note": note})
        self.assertEqual(st, expect, body)
        if st == 200:
            self.assertTrue(body["submission"]["pending"])
            self.join_deliveries()
            done = {s["id"]: s for s in self.inbox()}[body["submission"]["id"]]
            body["submission"] = {k: done.get(k) for k in ("id", "outcome", "notify", "delivery", "at")}
        return body

    def set_notify(self, mode, **more):
        paths.save_settings({"notify": mode, **more}, self.data)

    def inbox(self):
        return notify.submissions(self.aid, self.data)

    def hermes_calls(self):
        return [json.loads(line) for line in self.fake_out.read_text().splitlines()] if self.fake_out.exists() else []

    def write_script(self, name, body):
        path = self.tmp / name
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(0o755)
        return path


class OutcomeTests(NotifyBase):
    def test_three_outcomes(self):
        expected = {"revise": ("changes", "revise"), "proceed": ("approved", "proceed"),
                    "approved": ("approved", "approved")}
        for outcome, (status, verdict) in expected.items():
            body = self.send(outcome, f"note {outcome}")
            self.assertEqual((body["artifact"]["status"], body["artifact"]["review"]["verdict"]), (status, verdict))
            self.assertEqual(body["versions"][-1]["label"], outcome)
            self.assertEqual(body["submission"]["outcome"], outcome)
        self.assertEqual([s["outcome"] for s in self.inbox()], ["revise", "proceed", "approved"])
        self.assertEqual(self.send("nonsense", expect=400)["error"], "invalid")

    def test_old_verdict_changes_is_revise(self):
        body = self.send("changes")
        self.assertEqual((body["artifact"]["status"], body["artifact"]["review"]["verdict"]), ("changes", "revise"))
        self.assertEqual(self.inbox()[0]["outcome"], "revise")

    def test_old_artifact_json_still_reads(self):
        for old, outcome in (("changes", "revise"), ("approved", "approved")):
            m = store.read_manifest(self.folder) or {}
            m.update({"schema": 1, "status": old, "review": {"verdict": old, "note": "", "at": "x", "author": "bob"}})
            (self.folder / "artifact.json").write_text(json.dumps(m))
            self.assertEqual(tools.feedback(self.aid, self.data)["outcome"], outcome)
            detail = self.get(f"/api/artifacts/{self.aid}")[2]
            self.assertEqual(detail["artifact"]["review"]["verdict"], old)  # shown as written
            self.assertEqual(store.normalize_verdict(old), outcome)

    def test_submission_summary_has_the_choices(self):
        self.request("POST", f"/api/artifacts/{self.aid}/decisions",
                     {"key": "C1", "option_index": 0, "checked": True, "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/decisions", {"key": "C2", "text": "my words", "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/comments",
                     {"screen": "2-create.html", "viewport": "desktop", "x": 0.3, "y": 40, "text": "Total is missing"})
        sub = self.send("proceed", "go")["submission"]
        rec = self.inbox()[0]
        self.assertEqual((rec["outcome"], rec["note"], rec["version"]), ("proceed", "go", 1))
        self.assertEqual(rec["url"], f"http://127.0.0.1:{self.port}/a/{self.aid}")
        self.assertEqual([(d["key"], d["answered"]) for d in rec["decisions"]["items"]], [("C1", True), ("C2", True)])
        self.assertEqual(rec["decisions"]["items"][1]["written"], "my words")
        self.assertEqual([c["text"] for c in rec["open_comments"]], ["Total is missing"])
        self.assertIn("carry on", rec["summary"])
        self.assertEqual(sub["id"], rec["id"])

    def test_unanswered_decisions_still_send(self):
        rec = self.send("revise")["submission"]
        self.assertEqual(rec["outcome"], "revise")
        item = self.inbox()[0]["decisions"]
        self.assertEqual((item["answered"], item["total"]), (0, 2))


class OnlyOnSendTests(NotifyBase):
    def test_changing_things_without_sending_notifies_nobody(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        self.request("POST", f"/api/artifacts/{self.aid}/decisions",
                     {"key": "C1", "option_index": 0, "checked": True, "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/decisions", {"key": "C2", "text": "x", "rev": self.rev()})
        self.request("POST", f"/api/artifacts/{self.aid}/comments",
                     {"screen": "1-list.html", "viewport": "desktop", "x": 0.1, "y": 5, "text": "pin"})
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"status": "review"})
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.hermes_calls(), [])
        self.send("approved")  # one press = one submission = one notice
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(len(self.hermes_calls()), 1)


class WaitTests(NotifyBase):
    def test_wait_gets_the_next_submission(self):
        got = []
        t = threading.Thread(target=lambda: got.append(notify.wait(self.aid, 10, self.data, poll=0.05)))
        t.start()
        time.sleep(0.2)
        self.assertEqual(got, [])  # still blocked
        self.send("revise", "again")
        t.join(10)
        self.assertEqual(got[0]["outcome"], "revise")
        self.assertEqual(got[0]["note"], "again")

    def test_wait_times_out_and_does_not_repeat(self):
        t0 = time.monotonic()
        self.assertIsNone(notify.wait(self.aid, 0.3, self.data, poll=0.05))
        self.assertLess(time.monotonic() - t0, 5)
        self.send("approved")
        self.assertEqual(notify.wait(self.aid, 1, self.data, poll=0.05)["outcome"], "approved")
        self.assertIsNone(notify.wait(self.aid, 0.2, self.data, poll=0.05))  # already read
        self.send("proceed")
        self.assertEqual(notify.wait(self.aid, 1, self.data, poll=0.05)["outcome"], "proceed")

    def test_cli_wait(self):
        rc, out, err = run_cli("wait", self.aid, "--timeout", "0.2", "--poll", "0.05")
        self.assertEqual(rc, 3, err)
        self.assertIn("no submission", err)
        self.send("proceed", "carry on please")
        rc, out, err = run_cli("wait", self.aid, "--timeout", "2", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual((json.loads(out)["outcome"], json.loads(out)["note"]), ("proceed", "carry on please"))
        self.send("revise")
        rc, out, err = run_cli("wait", self.aid, "--timeout", "2")
        self.assertEqual(rc, 0, err)
        self.assertIn("revise", out.splitlines()[0])
        self.assertIn(f"http://127.0.0.1:{self.port}/a/{self.aid}", out)
        self.assertEqual(run_cli("wait", "no-such-artifact", "--timeout", "1")[0], 1)

    def test_cli_config_notify(self):
        self.assertEqual(run_cli("config", "notify", "bogus")[0], 2)
        self.assertEqual(run_cli("config", "notify", "Command")[0], 0)
        self.assertEqual(paths.load_settings(self.data)["notify"], "command")
        self.assertEqual(paths.load_settings(self.data / "other")["notify"], "auto")


class DeliveryTests(NotifyBase):
    def test_off_keeps_only_the_inbox(self):
        self.set_notify("off")
        body = self.send("approved")
        self.assertEqual(body["submission"]["delivery"], [])
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.hermes_calls(), [])

    def test_command_gets_the_json_on_stdin(self):
        out = self.tmp / "stdin.json"
        script = self.write_script("notifier", f"import sys\nopen({str(out)!r}, 'w').write(sys.stdin.read())\n")
        self.set_notify("command", notify_command=f"{script} --flag")
        body = self.send("revise", "hello")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]], [("command", True)])
        sent = json.loads(out.read_text())
        self.assertEqual((sent["outcome"], sent["note"], sent["artifact"]), ("revise", "hello", self.aid))
        self.assertEqual(self.hermes_calls(), [])  # command mode does not touch kanban

    def test_a_command_with_nobody_to_wake_is_not_a_failure(self):
        # a wake command exits NOT_DELIVERED_EXIT when nobody can be reached: neutral, kept apart from real deliveries
        script = self.write_script("nobody", "import sys\nprint('saved (nobody to wake)')\n"
                                             f"sys.exit({notify.NOT_DELIVERED_EXIT})\n")
        self.set_notify("command", notify_command=str(script))
        body = self.send("revise", "hello")
        d = body["submission"]["delivery"][0]
        self.assertEqual((d["channel"], d["ok"], d.get("skipped"), d["detail"]),
                         ("command", True, True, "saved (nobody to wake)"))
        rec = self.inbox()[0]
        self.assertTrue(rec["delivery"][0]["skipped"])
        self.assertEqual(notify.wait(self.aid, 1, self.data, poll=0.05)["id"], rec["id"])

    def test_a_failing_delivery_never_loses_the_submission(self):
        script = self.write_script("bad", "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
        self.set_notify("command", notify_command=str(script))
        body = self.send("proceed")
        d = body["submission"]["delivery"][0]
        self.assertEqual((d["channel"], d["ok"], d["detail"]), ("command", False, "boom"))
        rec = self.inbox()[0]
        self.assertEqual((rec["outcome"], rec["delivery"][0]["ok"]), ("proceed", False))
        self.assertEqual(notify.wait(self.aid, 1, self.data, poll=0.05)["id"], rec["id"])
        # a command that is not set / does not exist is a visible failure too
        self.set_notify("command", notify_command="")
        self.assertFalse(self.send("revise")["submission"]["delivery"][0]["ok"])
        self.set_notify("command", notify_command=str(self.tmp / "missing"))
        self.assertFalse(self.send("revise")["submission"]["delivery"][0]["ok"])
        self.assertEqual(len(self.inbox()), 3)

    def test_kanban_comments_on_the_linked_card(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        self.set_notify("kanban")
        body = self.send("proceed", "ok")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]], [("kanban", True)])
        (argv,) = self.hermes_calls()
        self.assertEqual(argv[:8], ["kanban", "--board", "acme", "comment", "t_ab12cd34", "--author", "artifacts", "--"])
        self.assertIn("carry on", argv[8])
        self.assertIn(f"http://127.0.0.1:{self.port}/a/{self.aid}", argv[8])

    def test_kanban_without_a_card_creates_one_on_the_project_board(self):
        roots = self.tmp / "roots.txt"
        board = self.write_script("board-cmd", f"import sys\nopen({str(roots)!r}, 'a').write(sys.argv[1:][-1] + '\\n')\n"
                                               "print('shop-board')\n")
        self.set_notify("kanban", board_command=f"{board} board {{root}}")
        body = self.send("revise", "more")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]], [("kanban", True)])
        (argv,) = self.hermes_calls()
        self.assertEqual(argv[:6], ["kanban", "--board", "shop-board", "create", "--assignee", "default"])
        self.assertEqual(argv[6:8], ["--body-file", "-"])
        self.assertIn("revise", argv[-1])
        # {root} is the folder's repo root (or the folder itself outside git), passed as one argument, no shell
        self.assertEqual(roots.read_text().splitlines(), [str(self.folder)])

    def test_created_card_title_follows_the_language_setting(self):
        self.set_notify("kanban", language="en")
        self.send("revise", "more")
        self.set_notify("kanban", language="es")
        self.send("proceed", "ok")
        titles = [argv[-1] for argv in self.hermes_calls()]
        self.assertEqual(len(titles), 2)
        self.assertTrue(titles[0].startswith("Review of «"), titles[0])
        self.assertTrue(titles[0].endswith(": revise"), titles[0])
        self.assertTrue(titles[1].startswith("Revisión de «"), titles[1])

    def test_board_command_env_overrides_the_setting(self):
        board = self.write_script("board-env", "print('env-board')\n")
        self.set_notify("kanban", board_command=str(self.tmp / "missing"))
        with mock.patch.dict(os.environ, {"ARTIFACTS_BOARD_COMMAND": f"{board} {{root}}"}):
            self.send("revise")
        (argv,) = self.hermes_calls()
        self.assertEqual(argv[:4], ["kanban", "--board", "env-board", "create"])

    def test_board_command_runs_without_a_shell(self):
        marker = self.tmp / "pwned"
        self.set_notify("kanban", board_command=f"echo $(touch {marker}) ; touch {marker}")
        self.send("revise")
        self.assertFalse(marker.exists())
        (argv,) = self.hermes_calls()  # echo prints its arguments: not a board name, so the project slug
        self.assertNotIn("touch", argv[2])

    def test_kanban_without_board_command_falls_back_to_the_project_field(self):
        project = store.get(self.aid, self.data).manifest.get("project") or ""
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"project": "My Shop"})
        self.set_notify("kanban")
        self.assertEqual(paths.load_settings(self.data)["board_command"], "")  # empty by default
        with mock.patch.dict(os.environ, {"ARTIFACTS_BOARD_COMMAND": ""}):
            self.send("approved")
        (argv,) = self.hermes_calls()
        self.assertEqual(argv[:4], ["kanban", "--board", "my-shop", "create"])
        self.assertTrue(project is not None)

    def test_auto_uses_kanban_when_it_exists_and_only_the_inbox_otherwise(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        body = self.send("approved")  # default setting: auto, fake hermes present
        self.assertEqual([d["channel"] for d in body["submission"]["delivery"]], ["kanban"])
        self.assertEqual(len(self.hermes_calls()), 1)
        self.app.shutdown()
        self.start_app(hermes_bin=None)
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            body = self.send("revise")
        self.assertEqual(body["submission"]["delivery"], [])
        self.assertEqual(len(self.hermes_calls()), 1)  # nothing new
        self.assertEqual([s["outcome"] for s in self.inbox()], ["approved", "revise"])

    def test_auto_also_runs_notify_command_when_set(self):
        out = self.tmp / "auto.json"
        script = self.write_script("n2", f"import sys\nopen({str(out)!r}, 'w').write(sys.stdin.read())\n")
        self.set_notify("auto", notify_command=str(script))
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        body = self.send("proceed")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]],
                         [("command", True), ("kanban", True)])
        self.assertEqual(json.loads(out.read_text())["outcome"], "proceed")


class PinNotifyTests(NotifyBase):
    """Pin comments alone reach the agent, debounced, through the same delivery as a verdict."""

    def pin(self, text, screen="2-create.html"):
        st, _, body = self.request("POST", f"/api/artifacts/{self.aid}/comments",
                                   {"screen": screen, "viewport": "desktop", "x": 0.3, "y": 40, "text": text})
        self.assertEqual(st, 200, body)
        return body["comment"]

    def command(self, name="pins"):
        out = self.tmp / f"{name}.jsonl"
        script = self.write_script(name, f"import sys\nopen({str(out)!r}, 'a').write(sys.stdin.read() + '\\n')\n")
        return out, str(script)

    def calls(self, out):
        return [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []

    def test_off_by_default_in_tests_and_by_setting(self):
        out, cmd = self.command()
        self.set_notify("auto", notify_command=cmd)
        self.pin("one")
        self.assertFalse(self.app.pins.pending())
        self.assertEqual(self.app.pins.fire(self.aid)[0]["channel"], "command")  # delivery itself still works
        self.assertEqual(len(self.calls(out)), 1)

    def test_several_pins_arrive_as_one_message_after_the_quiet_time(self):
        out, cmd = self.command()
        self.set_notify("auto", notify_command=cmd, pin_notify_seconds=0.3)
        self.pin("first")
        time.sleep(0.15)
        self.pin("second")  # restarts the timer
        time.sleep(0.2)
        self.assertEqual(self.calls(out), [])  # still inside the quiet time
        deadline = time.time() + 5
        while time.time() < deadline and not out.exists():
            time.sleep(0.05)
        calls = self.calls(out)
        self.assertEqual(len(calls), 1)
        sub = calls[0]
        self.assertEqual((sub["event"], sub["artifact"]), ("comments", self.aid))
        self.assertEqual([c["text"] for c in sub["open_comments"]], ["first", "second"])
        self.assertIn("2 new comment", sub["summary"])
        self.assertEqual(self.inbox(), [])  # pins are not verdicts: nothing for `wait`
        self.assertEqual(self.app.pins.fire(self.aid), [])  # already announced

    def test_a_linked_card_gets_a_comment_with_the_pins(self):
        out, cmd = self.command()
        self.set_notify("auto", notify_command=cmd)
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        self.pin("Total is missing")
        results = self.app.pins.fire(self.aid)
        self.assertEqual([(r["channel"], r["ok"]) for r in results], [("command", True), ("kanban", True)])
        call = [c for c in self.hermes_calls() if "comment" in c][0]
        self.assertIn("t_ab12cd34", call)
        self.assertIn("Total is missing", " ".join(call))

    def test_pins_an_agent_already_read_or_resolved_are_not_announced(self):
        out, cmd = self.command()
        self.set_notify("auto", notify_command=cmd)
        a, b, c = self.pin("a"), self.pin("b"), self.pin("c")
        from artifacts_core import comments as cm
        cm.mark_seen(self.folder, [a["id"]], self.data)
        cm.update(self.folder, b["id"], resolved=True, data=self.data)
        self.app.pins.fire(self.aid)
        sent = self.calls(out)[0]["open_comments"]
        self.assertEqual([x["text"] for x in sent], ["c"])

    def test_notify_kanban_never_creates_a_card_for_pins(self):
        self.set_notify("kanban")
        self.pin("x")
        self.app.pins.fire(self.aid)
        self.assertEqual([c for c in self.hermes_calls() if "create" in c], [])

    def test_a_failing_delivery_is_only_logged(self):
        script = self.write_script("bad", "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
        self.set_notify("command", notify_command=str(script))
        self.pin("x")
        results = self.app.pins.fire(self.aid)
        self.assertEqual((results[0]["ok"], results[0]["detail"]), (False, "boom"))


class ReviewFixTests(NotifyBase):
    def art(self):
        return store.get(self.aid, self.data)

    def delivery_event(self, events):
        while True:
            event = events.get(timeout=5)
            if event["kind"] == "delivery":
                return event

    def test_a_delivery_never_brings_back_a_submission_already_read(self):
        sub = notify.build(self.app.detail(self.aid, None, "127.0.0.1"), "summary", [])
        notify.save(sub, self.data)
        self.assertEqual(notify.take(self.aid, self.data)["id"], sub["id"])  # the agent read it...
        notify.deliver(sub, self.art(), {"notify": "off"}, None, self.data)  # ...while the delivery still ran
        self.assertIsNone(notify.take(self.aid, self.data))
        stored = self.inbox()[0]
        self.assertTrue(stored["consumed_at"])
        self.assertEqual(stored["notify"], "off")

    def test_auto_without_card_creates_none(self):
        """notify auto (the default) never creates a card: only `notify kanban` does (opt-in)."""
        board = self.write_script("board-cmd", "print('shop-board')\n")
        self.set_notify("auto", board_command=f"{board} {{root}}")
        body = self.send("revise", "nobody linked a card")
        self.assertEqual(body["submission"]["delivery"], [])
        self.assertEqual(self.hermes_calls(), [])
        self.assertEqual(len(self.inbox()), 1)  # the answer is still in the inbox for `wait`
        self.set_notify("kanban", board_command=f"{board} {{root}}")  # explicit kanban creates the card
        body = self.send("approved")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]], [("kanban", True)])
        (argv,) = self.hermes_calls()
        self.assertEqual(argv[:4], ["kanban", "--board", "shop-board", "create"])

    def test_explicit_kanban_creates_the_card_even_with_an_agent_waiting(self):
        self.set_notify("kanban")
        got = []
        t = threading.Thread(target=lambda: got.append(notify.wait(self.aid, 20, self.data, poll=0.05)))
        t.start()
        for _ in range(100):
            if notify.active_waiters(self.aid, self.data):
                break
            time.sleep(0.05)
        self.send("proceed", "someone is waiting")
        t.join(10)
        self.assertEqual(got[0]["outcome"], "proceed")
        self.assertEqual(len(self.hermes_calls()), 1)
        self.assertEqual(notify.active_waiters(self.aid, self.data), 0)  # the marker goes with the wait

    def test_a_dead_wait_stops_counting(self):
        folder = paths.inbox_dir(self.aid, self.data)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "waiting-1-1.lck").write_text("10")
        self.assertEqual(notify.active_waiters(self.aid, self.data), 1)
        self.assertEqual(notify.active_waiters(self.aid, self.data, now=time.time() + 60), 0)

    def test_the_answer_comes_back_before_a_slow_delivery_ends(self):
        slow = self.write_script("slow-hermes", "import time\ntime.sleep(3)\n")
        self.app.shutdown()
        self.start_app(hermes_bin=str(slow))
        self.review_url = f"/api/artifacts/{self.aid}/review"
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})
        events = self.app.hub.subscribe(self.aid, None)
        t0 = time.monotonic()
        st, _, body = self.request("POST", self.review_url, {"verdict": "revise", "note": "slow"})
        took = time.monotonic() - t0
        self.assertEqual(st, 200, body)
        self.assertLess(took, 2.0)  # saved and answered; the 3 s delivery is still running
        self.assertTrue(body["submission"]["pending"])
        self.assertEqual(body["submission"]["delivery"], [])
        self.assertEqual(len(self.inbox()), 1)  # already in the inbox for `wait`
        self.assertEqual(self.inbox()[0]["delivery"], [])
        self.join_deliveries()
        event = self.delivery_event(events)
        self.assertEqual(event["submission"]["id"], body["submission"]["id"])
        self.assertEqual([(d["channel"], d["ok"]) for d in event["submission"]["delivery"]], [("kanban", True)])
        self.assertEqual([d["channel"] for d in self.inbox()[0]["delivery"]], ["kanban"])

    def test_a_failed_background_delivery_is_published_too(self):
        self.set_notify("command", notify_command=str(self.tmp / "missing"))
        events = self.app.hub.subscribe(self.aid, None)
        self.send("revise")
        event = self.delivery_event(events)
        self.assertFalse(event["submission"]["delivery"][0]["ok"])




FENCE = "HERMES_DELEGATED_CHILD_CONTEXT"


class FenceTests(NotifyBase):
    """Hermes fences kanban writes from processes an agent started; the plugin never removes that fence."""

    def fenced(self):
        return mock.patch.dict(os.environ, {FENCE: str(self.tmp / "kanban-root")})

    def link_card(self):
        self.request("PATCH", f"/api/artifacts/{self.aid}", {"kanban": {"board": "acme", "task_id": "t_ab12cd34"}})

    def test_the_fence_reaches_the_children(self):
        """Every child inherits the environment as it is: the marker is never dropped."""
        out = self.tmp / "env.json"
        script = self.write_script("notifier", f"import json, os\njson.dump(dict(os.environ), open({str(out)!r}, 'w'))\n")
        self.set_notify("command", notify_command=str(script))
        with mock.patch.dict(os.environ, {FENCE: "/x/kanban", "KEEP_ME": "1"}):
            self.send("revise")
        env = json.loads(out.read_text())
        self.assertEqual((env.get(FENCE), env.get("KEEP_ME")), ("/x/kanban", "1"))

    def test_fenced_review_is_not_posted_and_stays_in_the_inbox(self):
        self.link_card()
        with self.fenced():
            body = self.send("revise", "from a fenced viewer")
        (d,) = body["submission"]["delivery"]
        self.assertEqual((d["channel"], d["ok"], d.get("fenced")), ("kanban", False, True))
        self.assertIn("kanban_comment", d["detail"])
        self.assertEqual(self.hermes_calls(), [])  # nothing was run
        rec = self.inbox()[0]
        self.assertTrue(rec["card_by_agent"])
        self.assertEqual(rec["kanban"], {"board": "acme", "task_id": "t_ab12cd34"})
        got = notify.wait(self.aid, 1, self.data, poll=0.05)
        self.assertEqual(got["id"], rec["id"])
        text = notify.render(got)
        self.assertIn("acme:t_ab12cd34 was not updated", text)
        self.assertIn("kanban_comment(task_id=t_ab12cd34)", text)

    def test_fenced_kanban_mode_creates_no_card(self):
        self.set_notify("kanban")
        with self.fenced():
            body = self.send("revise")
        (d,) = body["submission"]["delivery"]
        self.assertEqual((d["ok"], d.get("fenced")), (False, True))
        self.assertEqual(self.hermes_calls(), [])
        self.assertFalse(self.inbox()[0]["card_by_agent"])  # no card to post on

    def test_unfenced_review_still_posts(self):
        self.link_card()
        os.environ.pop(FENCE, None)
        body = self.send("proceed")
        self.assertEqual([(d["channel"], d["ok"]) for d in body["submission"]["delivery"]], [("kanban", True)])
        self.assertFalse(self.inbox()[0]["card_by_agent"])
        self.assertNotIn("was not updated", notify.render(self.inbox()[0]))

    def test_cli_wait_json_and_feedback_expose_card_by_agent(self):
        self.link_card()
        with self.fenced():
            self.send("revise", "please post")
        rc, out, err = run_cli("wait", self.aid, "--timeout", "2", "--json")
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)["card_by_agent"])
        fb = tools.feedback(self.aid, self.data)
        self.assertTrue(fb["card_by_agent"])
        self.assertIn("please post", fb["card_summary"])


class ChildEnvTests(unittest.TestCase):
    def setUp(self):
        saved = sys.modules.pop("agent.delegation_context", None), sys.modules.pop("agent", None)

        def restore():
            for name, mod in zip(("agent.delegation_context", "agent"), saved):
                sys.modules.pop(name, None)
                if mod is not None:
                    sys.modules[name] = mod
        self.addCleanup(restore)

    def block_upstream(self):
        return mock.patch.dict(sys.modules, {"agent": None, "agent.delegation_context": None})

    def test_without_hermes_the_environment_is_unchanged(self):
        env = {FENCE: "/x/kanban", "HERMES_KANBAN_TASK": "t_1", "KEEP": "1"}
        with self.block_upstream():
            self.assertEqual(paths.child_env(env), env)

    def test_inside_hermes_the_upstream_helper_is_used(self):
        import types
        calls = []
        fake = types.ModuleType("agent.delegation_context")
        fake.delegated_child_subprocess_env = lambda e: calls.append(dict(e)) or {"FROM": "upstream"}
        pkg = types.ModuleType("agent")
        pkg.delegation_context = fake
        with mock.patch.dict(sys.modules, {"agent": pkg, "agent.delegation_context": fake}):
            self.assertEqual(paths.child_env({"A": "1"}), {"FROM": "upstream"})
        self.assertEqual(calls, [{"A": "1"}])

    def test_kanban_fenced(self):
        with self.block_upstream():
            with mock.patch.dict(os.environ, {FENCE: "/x/kanban"}):
                self.assertTrue(paths.kanban_fenced())
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(FENCE, None)
                self.assertFalse(paths.kanban_fenced())


class NoFenceRemovalGuard(unittest.TestCase):
    """The mechanism behind "never remove the fence": no plugin code deletes, pops, assigns or filters out
    Hermes's kanban fence or worker variables. The only allowed mention is the read-only FENCE_MARKER."""

    NAMES = r"(?:HERMES_DELEGATED_CHILD_CONTEXT|HERMES_KANBAN_\w+|FENCE_MARKER)"
    BAD = [
        re.compile(r"\bdel\b[^\n]*" + NAMES),
        re.compile(r"\.pop\([^\n]*" + NAMES),
        re.compile(r"\[[^\]\n]*" + NAMES + r"[^\]\n]*\]\s*=(?!=)"),
        re.compile(r"\.(?:update|setdefault)\([^\n]*" + NAMES),
        re.compile(r"\bif\b[^\n]*\bnot in\b[^\n]*" + NAMES),
        re.compile(NAMES + r"[^\n]*\bnot in\b"),
        re.compile(r"_KANBAN_SCRUB|kanban_env\("),
    ]

    def files(self):
        root = Path(paths.__file__).resolve().parents[1]
        found = sorted((root / "artifacts_core").glob("*.py")) + [root / "tools.py", root / "cli.py"]
        found += sorted((root / "dashboard").glob("*.py"))
        return [f for f in found if f.is_file()]

    def test_no_code_removes_the_fence(self):
        bad = []
        for f in self.files():
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.match(r"\s*FENCE_MARKER\s*=\s*\"HERMES_DELEGATED_CHILD_CONTEXT\"\s*$", code):
                    continue
                if any(p.search(code) for p in self.BAD):
                    bad.append(f"{f.name}:{n}: {line.strip()}")
        self.assertEqual(bad, [])

    def test_the_guard_catches_a_scrub(self):
        for line in ('env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)', 'del env["HERMES_KANBAN_TASK"]',
                     'env["HERMES_DELEGATED_CHILD_CONTEXT"] = ""',
                     '{k: v for k, v in env.items() if k not in ("HERMES_KANBAN_DB",)}'):
            self.assertTrue(any(p.search(line) for p in self.BAD), line)


if __name__ == "__main__":
    unittest.main()
