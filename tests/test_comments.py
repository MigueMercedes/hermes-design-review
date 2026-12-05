import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifacts_core import comments as c  # noqa: E402
from artifacts_core import paths  # noqa: E402


class CommentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.folder = os.path.join(self.tmp, "art")
        os.makedirs(self.folder)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, **kw):
        args = {"screen": "1-a.html", "viewport": "desktop", "x": 0.5, "y": 100, "text": "hello", "author": "alice"}
        args.update(kw)
        return c.add(self.folder, data=self.data, **args)

    def test_missing_file_is_empty_and_created_on_first_comment(self):
        self.assertEqual(c.load(self.folder), [])
        self.assertFalse(os.path.exists(os.path.join(self.folder, "comments.json")))
        comment, items = self.add()
        self.assertTrue(os.path.exists(os.path.join(self.folder, "comments.json")))
        self.assertEqual(comment["id"], "c1")
        self.assertEqual(set(comment) >= {"id", "screen", "viewport", "x", "y", "text", "author", "created",
                                          "resolved", "resolved_note", "version", "replies"}, True)
        self.assertEqual(comment["replies"], [])
        self.assertIsNone(comment["version"])
        self.assertEqual(items, [comment])

    def test_ids_increase_and_are_never_reused(self):
        self.add()
        self.add()
        c.delete(self.folder, "c2", data=self.data)
        comment, items = self.add()
        self.assertEqual(comment["id"], "c3")
        self.assertEqual([x["id"] for x in items], ["c1", "c3"])
        c.delete(self.folder, "c3", data=self.data)
        self.assertEqual(self.add()[0]["id"], "c4")

    def test_update_reply_resolve(self):
        self.add()
        com, _ = c.update(self.folder, "c1", reply="noted", author="hermes", data=self.data)
        self.assertEqual(com["replies"][0]["author"], "hermes")
        self.assertEqual(com["replies"][0]["text"], "noted")
        self.assertIn("at", com["replies"][0])
        com, _ = c.update(self.folder, "c1", resolved=True, resolved_note="done", data=self.data)
        self.assertTrue(com["resolved"])
        self.assertEqual(com["resolved_note"], "done")
        self.assertEqual(c.counts(self.folder), {"total": 1, "open": 0})
        com, _ = c.update(self.folder, "c1", resolved=False, text="new text", data=self.data)
        self.assertFalse(com["resolved"])
        self.assertEqual(com["text"], "new text")
        self.assertEqual(c.counts(self.folder), {"total": 1, "open": 1})

    def test_validation(self):
        with self.assertRaises(c.CommentsError):
            self.add(text="   ")
        with self.assertRaises(c.CommentsError):
            self.add(viewport="tablet")
        with self.assertRaises(c.CommentsError):
            self.add(screen="")
        with self.assertRaises(c.CommentsError):
            self.add(x="0.3")
        with self.assertRaises(c.CommentsError):
            self.add(text="x" * (c.MAX_TEXT + 1))
        com, _ = self.add(x=1.7, y=-5)
        self.assertEqual((com["x"], com["y"]), (1.0, 0.0))
        with self.assertRaises(c.UnknownComment):
            c.update(self.folder, "c99", text="x", data=self.data)
        with self.assertRaises(c.UnknownComment):
            c.delete(self.folder, "c99", data=self.data)

    def test_lone_surrogates_are_refused_and_nothing_is_written(self):
        for kw in ({"text": "ok \udcff"}, {"text": "x\ud800"}, {"author": "a\udcff"}, {"screen": "s\udcff.html"}):
            with self.assertRaises(c.CommentsError, msg=kw):
                self.add(**kw)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "comments.json")))
        self.add()
        with self.assertRaises(c.CommentsError):
            c.update(self.folder, "c1", reply="r\udcff", data=self.data)
        with open(os.path.join(self.folder, "comments.json"), "rb") as fh:
            fh.read().decode("utf-8")  # still valid UTF-8

    def test_corrupt_and_hand_written_files(self):
        path = os.path.join(self.folder, "comments.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        with self.assertRaises(paths.JSONFileError):
            c.load(self.folder)
        self.assertEqual(c.load_safe(self.folder), [])
        self.assertEqual(c.counts(self.folder), {"total": 0, "open": 0})
        with self.assertRaises(paths.JSONFileError):  # never overwrite a file we cannot read
            self.add()
        with open(path, "w") as fh:
            json.dump([{"id": "c7", "screen": "a.html", "text": "by hand"}], fh)
        items = c.load(self.folder)
        self.assertEqual(items[0]["replies"], [])
        self.assertEqual(self.add()[0]["id"], "c8")

    def test_concurrent_writers_do_not_lose_updates(self):
        errors = []

        def worker(n):
            try:
                for i in range(10):
                    c.add(self.folder, screen=f"{n}.html", viewport="mobile", x=0.1, y=i, text=f"{n}-{i}",
                          author="t", data=self.data)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        items = c.load(self.folder)
        self.assertEqual(len(items), 80)
        self.assertEqual(sorted(int(x["id"][1:]) for x in items), list(range(1, 81)))
        self.assertEqual(len({x["text"] for x in items}), 80)


if __name__ == "__main__":
    unittest.main()
