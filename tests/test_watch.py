"""``hermes artifacts watch``: live comments, the read marker and the grouping window."""

import json
import threading
import time
import unittest

from tests import IsolatedCase, make_artifact, plugin_module
from tests.test_cli import run

comments = plugin_module("artifacts_core.comments")
watch = plugin_module("artifacts_core.watch")


class WatchTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        import os
        self.folder = make_artifact(os.path.join(self.tmp, "m"), "shop", screens=2)
        rc, _, err = run("add", self.folder, "--id", "shop", "--title", "Shop", "--json")
        self.assertEqual(rc, 0, err)

    def pin(self, text="hi", **kw):
        args = {"screen": "2-step.html", "x": 0.25, "y": 40, "text": text, "author": "reviewer"}
        args.update(kw)
        return comments.add(self.folder, data=self.data, **args)[0]

    def w(self, *extra, timeout="0.4"):
        return run("watch", "shop", "--timeout", timeout, "--window", "0.1", "--poll", "0.05", *extra)

    def test_returns_new_comment_with_context(self):
        threading.Timer(0.3, lambda: self.pin(
            "make it red", target={"selector": "h1", "tag": "h1", "text": "Screen 2"}, pane=False)).start()
        rc, out, err = self.w("--json", timeout="5")
        self.assertEqual(rc, 0, err)
        c = json.loads(out)["comments"][0]
        self.assertEqual(c["text"], "make it red")
        self.assertEqual(c["screen"]["title"], "Step 2")
        self.assertTrue(c["screen"]["file"].endswith("2-step.html"))
        self.assertEqual(c["pin"]["x"], 0.25)
        self.assertEqual(c["element"]["selector"], "h1")
        self.assertIn("<h1>Screen 2</h1>", c["html_context"])
        self.assertEqual(comments.load(self.folder)[0]["seen"][:2], "20")

    def test_text_output_is_readable(self):
        self.pin("old")
        self.w()  # first run: cursor set, nothing new
        self.pin("bigger", target={"selector": "h1", "text": "Screen 2"})
        rc, out, _ = self.w()
        self.assertEqual(rc, 0)
        self.assertIn("[c2]", out)
        self.assertIn("bigger", out)
        self.assertIn("2-step.html", out)

    def test_existing_not_returned_and_not_repeated(self):
        self.pin("before")
        self.assertEqual(self.w()[0], 3)  # existing comment is not "new"
        self.pin("after")
        rc, out, _ = self.w("--json")
        self.assertEqual([c["id"] for c in json.loads(out)["comments"]], ["c2"])
        self.assertEqual(self.w()[0], 3)  # seen: never twice
        self.pin("third")  # arrives between two calls: the cursor does not lose it
        rc, out, _ = self.w("--json")
        self.assertEqual([c["id"] for c in json.loads(out)["comments"]], ["c3"])

    def test_include_existing_returns_unread_open_only(self):
        self.pin("one")
        self.pin("two")
        comments.update(self.folder, "c2", resolved=True, data=self.data)
        rc, out, _ = self.w("--include-existing", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([c["id"] for c in json.loads(out)["comments"]], ["c1"])
        self.assertEqual(self.w("--include-existing")[0], 3)

    def test_timeout_exit_code(self):
        rc, out, err = self.w("--json")
        self.assertEqual(rc, 3)
        self.assertEqual(json.loads(out)["comments"], [])

    def test_resolved_comment_is_skipped(self):
        self.w()
        self.pin("gone")
        comments.update(self.folder, "c1", resolved=True, data=self.data)
        self.assertEqual(self.w()[0], 3)

    def test_burst_is_grouped(self):
        self.w()
        threading.Timer(0.1, self.pin, args=("a",)).start()
        threading.Timer(0.5, self.pin, args=("b",)).start()
        rc, out, _ = run("watch", "shop", "--timeout", "5", "--window", "1.2", "--poll", "0.05", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([c["text"] for c in json.loads(out)["comments"]], ["a", "b"])

    def test_feedback_marks_read_and_show_does_not(self):
        self.pin("x")
        run("show", "shop")
        self.assertFalse(comments.load(self.folder)[0].get("seen"))
        run("feedback", "shop", "--json")
        self.assertTrue(comments.load(self.folder)[0]["seen"])

    def test_target_is_sanitised(self):
        c = self.pin("t", target={"selector": "x" * 900, "tag": 5, "evil": "y"})
        self.assertEqual(list(c["target"]), ["selector"])
        self.assertEqual(len(c["target"]["selector"]), 300)


if __name__ == "__main__":
    unittest.main()
