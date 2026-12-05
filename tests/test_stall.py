"""Stalled rounds (artifacts_core.stall): a verdict with no new version in time is announced once, through the
same delivery as a verdict, with ids, counts and the URL only. Time is injected; the real clock is never waited on."""

import contextlib
import io
import json
import os
import unittest
from unittest import mock

from tests import IsolatedCase, make_artifact, plugin_module, write_exe

stall = plugin_module("artifacts_core.stall")
store = plugin_module("artifacts_core.store")
notify = plugin_module("artifacts_core.notify")
comments = plugin_module("artifacts_core.comments")
paths = plugin_module("artifacts_core.paths")
watch = plugin_module("artifacts_core.watch")
tools = plugin_module("tools")
cli = plugin_module("cli")

FENCE = "HERMES_DELEGATED_CHILD_CONTEXT"
SECRET_NOTE = "reviewer-note-must-not-leak"
SECRET_PIN = "pin-text-must-not-leak"

RECORDER = """\
import json, os, sys
with open(os.environ["STALL_LOG"], "a", encoding="utf-8") as fh:
    fh.write(sys.stdin.read().replace("\\n", " ") + "\\n")
"""


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class StallBase(IsolatedCase):
    def setUp(self):
        super().setUp()
        self._fence = mock.patch.dict(os.environ)
        self._fence.start()
        self.addCleanup(self._fence.stop)
        os.environ.pop(FENCE, None)
        self.folder = make_artifact(os.path.join(self.tmp, "work"), "refunds", screens=2)
        self.aid = store.add(self.folder, title="Refunds", project="shop", id="refunds").id
        store.set_status(self.aid, "review")
        comments.add(self.folder, screen="1-step.html", viewport="desktop", x=0.5, y=10, text=SECRET_PIN,
                     author="rev-person-q")
        self.log = os.path.join(self.tmp, "stall.log")
        os.environ["STALL_LOG"] = self.log
        self.recorder = write_exe(os.path.join(self.bin, "recorder"), RECORDER)

    def verdict(self, outcome="revise"):
        store.set_review(self.aid, outcome, SECRET_NOTE, "rev-person-q")
        return stall.current_round(store.get(self.aid).manifest)["since"]

    def settings(self, **extra):
        s = paths.load_settings()
        s.update({"notify": "command", "notify_command": self.recorder}, **extra)
        return s

    def status(self, at, **settings):
        return stall.status(store.get(self.aid), self.settings(**settings), now=at)

    def sent(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]


class StatusTests(StallBase):
    def test_nothing_waits_without_a_verdict(self):
        self.assertIsNone(stall.status(store.get(self.aid), self.settings(), now=10**10))

    def test_unread_limit_then_read_limit(self):
        since = self.verdict()
        self.assertFalse(self.status(since + 29 * 60)["stalled"])
        st = self.status(since + 31 * 60)
        self.assertTrue(st["stalled"])
        self.assertEqual((st["outcome"], st["minutes"], st["read"], st["after_minutes"]), ("revise", 31, False, 30))
        stall.mark_read(self.aid, now=since + 5 * 60)
        st = self.status(since + 31 * 60)
        self.assertEqual((st["read"], st["after_minutes"], st["stalled"]), (True, 90, False))
        self.assertTrue(self.status(since + 91 * 60)["stalled"])

    def test_settings_change_the_limits_and_zero_turns_it_off(self):
        since = self.verdict()
        self.assertTrue(self.status(since + 6 * 60, stale_after_minutes=5)["stalled"])
        self.assertIsNone(self.status(since + 10**6, stale_after_minutes=0))
        stall.mark_read(self.aid, now=since)
        self.assertFalse(self.status(since + 10**6, stale_after_read_minutes=0)["stalled"])

    def test_a_new_version_or_status_review_ends_the_wait(self):
        self.verdict()
        store.snapshot(self.aid, "v2")
        self.assertIsNone(stall.current_round(store.get(self.aid).manifest))
        self.verdict()
        store.set_status(self.aid, "review")
        self.assertIsNone(stall.current_round(store.get(self.aid).manifest))

    def test_the_verdict_snapshot_itself_is_not_progress(self):
        since = self.verdict("approved")
        m = store.get(self.aid).manifest
        self.assertEqual(m["review"]["version"], m["versions"][-1]["n"])
        self.assertTrue(self.status(since + 31 * 60)["stalled"])
        # an older manifest without review.version: the first version at or after the press is the verdict's
        del m["review"]["version"]
        self.assertIsNotNone(stall.current_round(m))

    def test_a_wait_that_took_the_submission_counts_as_read(self):
        since = self.verdict()
        notify.save({"artifact": self.aid, "at": store.get(self.aid).manifest["review"]["at"], "outcome": "revise",
                     "summary": "", "delivery": [], "consumed_at": None})
        self.assertFalse(self.status(since)["read"])
        notify.take(self.aid)
        self.assertTrue(self.status(since)["read"])

    def test_feedback_and_watch_mark_it_read(self):
        since = self.verdict()
        tools.feedback(self.aid, mark_seen=False)
        self.assertFalse(self.status(since)["read"])
        fb = tools.feedback(self.aid, mark_seen=True)
        self.assertFalse(fb["stall"]["read"])  # reported as it was before this read
        self.assertTrue(self.status(since)["read"])
        self.verdict()  # a new round starts unread
        self.assertFalse(self.status(since)["read"])
        comments.add(self.folder, screen="1-step.html", viewport="desktop", x=0.1, y=1, text="x", author="rev-person-q")
        self.assertIsNotNone(watch.watch(self.aid, 1, poll=0.01, window=0, include_existing=True))
        self.assertTrue(self.status(since)["read"])


class AckTests(StallBase):
    def test_ack_silences_this_round_only(self):
        self.assertIsNone(stall.ack(self.aid))  # no verdict yet: nothing to acknowledge
        since = self.verdict()
        res = stall.ack(self.aid, now=since + 60)
        self.assertEqual(res["outcome"], "revise")
        st = self.status(since + 10**5)
        self.assertEqual((st["acked"], st["stalled"]), (True, False))
        since2 = self.verdict()
        self.assertTrue(self.status(since2 + 31 * 60)["stalled"])

    def test_cli_ack_and_pending(self):
        self.verdict()
        m = store.get(self.aid).manifest
        m["review"]["at"] = "2000-01-01T00:00:00+00:00"  # long ago: the round is stalled now
        with open(os.path.join(self.folder, "artifact.json"), "w", encoding="utf-8") as fh:
            json.dump(m, fh)
        rc, out, _ = run("pending", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([s["id"] for s in json.loads(out)["stalled"]], ["refunds"])
        rc, out, _ = run("pending")
        self.assertIn("Stalled (1)", out)
        rc, out, _ = run("feedback", self.aid)
        self.assertIn("STALLED", out)
        self.assertNotIn(SECRET_NOTE, out.split("STALLED")[1])
        rc, out, _ = run("ack", self.aid, "--json")
        self.assertEqual((rc, json.loads(out)["acked"]), (0, True))
        self.assertEqual(json.loads(run("pending", "--json")[1])["stalled"], [])
        store.snapshot(self.aid, "v3")
        rc, out, _ = run("ack", self.aid)
        self.assertIn("nothing to acknowledge", out)

    def test_tool_ack(self):
        self.verdict()
        res = json.loads(tools.artifacts_update({"id": self.aid, "ack": True}))
        self.assertTrue(res["acked"])
        self.assertTrue(stall.status(store.get(self.aid), self.settings())["acked"])
        store.snapshot(self.aid, "v3")
        res = json.loads(tools.artifacts_update({"id": self.aid, "ack": True}))
        self.assertFalse(res["acked"])
        self.assertIn("nothing to acknowledge", res["ack_note"])
        self.assertIn("ack", tools.SCHEMAS["artifacts_update"]["parameters"]["properties"])


class NoticeTests(StallBase):
    def notify(self, at, **settings):
        return stall.notify_if_stalled(store.get(self.aid), self.settings(**settings), ["http://127.0.0.1:1/a/refunds"],
                                       None, now=at)

    def test_sent_once_per_round_with_ids_counts_and_url_only(self):
        since = self.verdict()
        self.assertIsNone(self.notify(since + 10 * 60))
        sub = self.notify(since + 31 * 60)
        self.assertEqual(sub["event"], "stalled")
        self.assertEqual([d["ok"] for d in sub["delivery"]], [True])
        self.assertIsNone(self.notify(since + 32 * 60))
        self.assertIsNone(self.notify(since + 500 * 60))
        sent = self.sent()
        self.assertEqual(len(sent), 1)
        rec = sent[0]
        self.assertEqual((rec["event"], rec["artifact"], rec["outcome"], rec["minutes"]), ("stalled", "refunds", "revise", 31))
        self.assertEqual(rec["counts"]["open_comments"], 1)
        self.assertEqual(rec["url"], "http://127.0.0.1:1/a/refunds")
        text = json.dumps(rec)
        for secret in (SECRET_NOTE, SECRET_PIN, "rev-person-q"):
            self.assertNotIn(secret, text)
        # the next verdict is a new round: one more notice
        since2 = self.verdict()
        self.assertIsNotNone(self.notify(since2 + 31 * 60))
        self.assertEqual(len(self.sent()), 2)

    def test_acked_or_progressed_rounds_send_nothing(self):
        since = self.verdict()
        stall.ack(self.aid)
        self.assertIsNone(self.notify(since + 10**5))
        since = self.verdict()
        store.snapshot(self.aid, "v4")
        self.assertIsNone(self.notify(since + 10**5))
        self.assertEqual(self.sent(), [])

    def test_kanban_mode_never_creates_a_card_for_it(self):
        since = self.verdict()
        sub = stall.notify_if_stalled(store.get(self.aid), {**self.settings(), "notify": "kanban"}, [],
                                      self.fake_hermes, now=since + 31 * 60)
        self.assertEqual(sub["delivery"], [])
        self.assertEqual(self.hermes_calls(), [])

    def test_linked_card_gets_the_comment(self):
        store.update_meta(self.aid, {"kanban": {"board": "shop", "task_id": "t_ab12cd34"}})
        since = self.verdict()
        sub = stall.notify_if_stalled(store.get(self.aid), {**self.settings(), "notify": "auto", "notify_command": ""},
                                      ["http://x/a/refunds"], self.fake_hermes, now=since + 31 * 60)
        self.assertEqual([d["channel"] for d in sub["delivery"]], ["kanban"])
        call = self.hermes_calls()[-1]
        self.assertEqual(call[:6], ["kanban", "--board", "shop", "comment", "t_ab12cd34", "--author"])
        body = call[-1]
        self.assertIn("refunds", body)
        self.assertIn("http://x/a/refunds", body)
        self.assertNotIn(SECRET_NOTE, body)
        self.assertNotIn(SECRET_PIN, body)


if __name__ == "__main__":
    unittest.main()
