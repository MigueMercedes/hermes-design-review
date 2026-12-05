"""The running viewer's stall check (server.StallMonitor): one cheap pass over the artifacts, one notice per
stalled round, and it never keeps an idle viewer alive. Time is injected."""

import json
import os
import unittest
from unittest import mock

from tests import IsolatedCase, make_artifact, plugin_module, write_exe

server = plugin_module("artifacts_core.server")
stall = plugin_module("artifacts_core.stall")
store = plugin_module("artifacts_core.store")
paths = plugin_module("artifacts_core.paths")

RECORDER = """\
import os, sys
with open(os.environ["STALL_LOG"], "a", encoding="utf-8") as fh:
    fh.write(sys.stdin.read().replace("\\n", " ") + "\\n")
"""


class StallMonitorTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
        self.log = os.path.join(self.tmp, "stall.log")
        os.environ["STALL_LOG"] = self.log
        recorder = write_exe(os.path.join(self.bin, "recorder"), RECORDER)
        paths.save_settings({"notify": "command", "notify_command": recorder}, self.data)
        work = os.path.join(self.tmp, "work")
        self.a = store.add(make_artifact(work, "a"), id="a", project="shop", data=self.data).id
        self.b = store.add(make_artifact(work, "b"), id="b", project="shop", data=self.data).id
        for aid in (self.a, self.b):
            store.set_status(aid, "review", self.data)
        store.set_review(self.a, "revise", "note", "rev", self.data)
        self.since = stall.current_round(store.get(self.a, self.data).manifest)["since"]
        self.app = server.App(self.data, quiet=True, port=self.port)

    def sent(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_one_notice_per_stalled_round(self):
        self.assertEqual(self.app.stalls.tick(now=self.since + 10 * 60), [])
        before = self.app.last_activity
        subs = self.app.stalls.tick(now=self.since + 31 * 60)
        self.assertEqual([s["artifact"] for s in subs], ["a"])  # b is still in review: nothing waits
        self.assertEqual(self.app.stalls.tick(now=self.since + 40 * 60), [])
        self.assertEqual([r["event"] for r in self.sent()], ["stalled"])
        self.assertEqual(self.sent()[0]["url"], f"http://127.0.0.1:{self.port}/a/a")
        self.assertEqual(self.app.last_activity, before)  # the check never counts as activity

    def test_off_when_the_limit_is_zero(self):
        paths.save_settings({"stale_after_minutes": 0}, self.data)
        self.assertEqual(self.app.stalls.tick(now=self.since + 10**6), [])
        self.assertEqual(self.sent(), [])

    def test_a_broken_artifact_does_not_stop_the_pass(self):
        with mock.patch.object(stall, "notify_if_stalled", side_effect=[RuntimeError("boom"), None]) as m:
            self.assertEqual(self.app.stalls.tick(now=self.since + 31 * 60), [])
        self.assertGreaterEqual(m.call_count, 1)

    def test_runs_with_the_viewer_and_stops_with_it(self):
        with mock.patch.object(server.StallMonitor, "INTERVAL", 0.05):
            self.app.start()
            try:
                self.assertTrue(self.app.stalls.thread.is_alive())
            finally:
                self.app.shutdown()
            self.app.stalls.thread.join(5)
            self.assertFalse(self.app.stalls.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
