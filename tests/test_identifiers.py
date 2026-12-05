"""scripts/check_identifiers.py: the generic denylist finds nothing in the plugin, and catches what it should."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))

import check_identifiers as ci  # noqa: E402

sys.path.pop(0)


class SweepTests(unittest.TestCase):
    def test_plugin_tree_is_clean_for_the_generic_list(self):
        hits = ci.sweep(PLUGIN, ci.GENERIC)
        self.assertEqual(hits, [], "\n".join(hits))

    def scan(self, text, patterns=None):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "notes.md").write_text(text, encoding="utf-8")
            Path(d, "PUBLISHING.md").write_text(text, encoding="utf-8")  # the owner's checklist is skipped
            Path(d, "logo.png").write_bytes(text.encode())  # binary types are not read
            return ci.sweep(d, patterns if patterns is not None else ci.GENERIC)

    def test_generic_patterns_catch_personal_data(self):
        # Built at run time, so this file does not match its own sweep.
        at, home, users = "@", "/ho" + "me/", "/Us" + "ers/"
        for line in (f"see {home}jdoe/projects/app", f"open {users}jdoe/Code", f"mail jane.doe{at}gmail.com",
                     f"12345678+someone{at}users.noreply.github.com", "share_target telegram:" + "123456789",
                     "chat -100" + "1234567890", "http://box.tail" + "9f3a.ts.net:8797", "ghp_" + "a" * 36,
                     "sk-ant-" + "b" * 30, "AKIA" + "C" * 16):
            hits = self.scan(line)
            self.assertEqual(len(hits), 1, (line, hits))
            self.assertTrue(hits[0].startswith("notes.md:1: "), hits)

    def test_placeholders_and_examples_pass(self):
        for line in ("refusing /home/u/.config/gcloud", "t@example.com", "photo@2x.png", "mailto:a@b.c",
                     "box.tail1.ts.net", "telegram:me", "the share target is telegram", "t_ab12cd34"):
            self.assertEqual(self.scan(line), [], line)

    def test_private_tokens_come_from_the_environment_only(self):
        with mock.patch.dict(os.environ, {ci.ENV_TOKENS: " Acme Corp , zeta"}):
            pats = ci.private_patterns()
            self.assertEqual(len(pats), 2)
            self.assertEqual(len(self.scan("built for ACME corp", pats)), 1)
            self.assertEqual(self.scan("zetas are fine, so is acme", pats), [])
        with mock.patch.dict(os.environ, {ci.ENV_TOKENS: ""}):
            self.assertEqual(ci.private_patterns(), [])

    def test_main_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.md").write_text("clean\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {ci.ENV_TOKENS: ""}), mock.patch("sys.stdout"):
                self.assertEqual(ci.main([d]), 0)
                Path(d, "a.md").write_text("/ho" + "me/jdoe/x\n", encoding="utf-8")
                self.assertEqual(ci.main([d]), 1)


if __name__ == "__main__":
    unittest.main()
