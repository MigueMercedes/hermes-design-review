"""`hermes artifacts export`: PDF print of one screen or all of them (fake Chrome, plus one real run if Chrome exists)."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import IsolatedCase, make_artifact, plugin_module, write_exe
from tests.test_cli import run

links = plugin_module("artifacts_core.links")
shots = plugin_module("artifacts_core.shots")

# Records its argv and writes a tiny PDF wherever --print-to-pdf= points.
FAKE_PDF_CHROME = """\
import json, os, sys
log = os.environ["FAKE_CHROME_LOG"]
with open(log, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
for a in sys.argv[1:]:
    if a.startswith("--print-to-pdf="):
        with open(a.split("=", 1)[1], "wb") as fh:
            fh.write(b"%PDF-1.4\\n%%EOF\\n")
"""


class ExportTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.tmp, "chrome.jsonl")
        os.environ["FAKE_CHROME_LOG"] = self.log
        chrome = write_exe(os.path.join(self.tmp, "fake-pdf-chrome"), FAKE_PDF_CHROME)
        settings = os.path.join(self.data, "settings.json")
        with open(settings, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["chrome_path"] = chrome
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        folder = make_artifact(os.path.join(self.tmp, "p", "maquetas"), "checkout", screens=3)
        rc, _, err = run("add", folder, "--title", "Checkout", "--project", "shop", "--id", "checkout")
        self.assertEqual(rc, 0, err)

    def calls(self):
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def test_one_screen_to_a_file(self):
        target = os.path.join(self.tmp, "out", "banner.pdf")
        rc, out, err = run("export", "checkout", "--screen", "2-step.html", "--out", target)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), target)
        self.assertEqual(Path(target).read_bytes()[:5], b"%PDF-")
        argv = self.calls()[0]
        self.assertIn(f"--print-to-pdf={target}", argv)
        self.assertIn("--no-pdf-header-footer", argv)
        self.assertTrue(argv[-1].endswith("/f/2-step.html"), argv[-1])

    def test_all_screens_one_pdf_each_in_a_folder(self):
        folder = os.path.join(self.tmp, "pdfs")
        rc, out, err = run("export", "checkout", "--out", folder, "--json")
        self.assertEqual(rc, 0, err)
        files = json.loads(out)["files"]
        self.assertEqual([Path(f).name for f in files], ["1-step.pdf", "2-step.pdf", "3-step.pdf"])
        self.assertTrue(all(Path(f).parent == Path(folder) for f in files))
        self.assertEqual(len(self.calls()), 3)

    def test_default_folder_is_the_data_dir(self):
        rc, out, err = run("export", "checkout", "--screen", "1-step.html")
        self.assertEqual(rc, 0, err)
        self.assertEqual(Path(out.strip()), Path(self.data) / "pdf" / "checkout" / "1-step.pdf")

    def test_unknown_screen_and_unknown_id(self):
        rc, _, err = run("export", "checkout", "--screen", "nope.html")
        self.assertEqual(rc, 1)
        self.assertIn("no screen 'nope.html'", err)
        self.assertEqual(run("export", "nope")[0], 1)

    def test_chrome_that_writes_nothing_is_an_error(self):
        settings = os.path.join(self.data, "settings.json")
        with open(settings, encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["chrome_path"] = write_exe(os.path.join(self.tmp, "dud"), "import sys\n")
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        rc, _, err = run("export", "checkout", "--screen", "1-step.html")
        self.assertEqual(rc, 1)
        self.assertIn("pdf export failed", err)


@unittest.skipUnless(shots.find_chrome() and shutil.which("pdfinfo"), "needs Chrome and pdfinfo")
class RealChromeTest(unittest.TestCase):
    def test_page_size_and_background(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="pdf-real-") as tmp:
            page = Path(tmp) / "p.html"
            page.write_text("<style>@page{size:10cm 20cm;margin:0}html,body{margin:0}"
                            "body{background:#c00;-webkit-print-color-adjust:exact;print-color-adjust:exact;"
                            "width:10cm;height:20cm}</style><h1>x</h1>")
            pdf = shots.print_pdf(page.as_uri(), Path(tmp) / "o.pdf")
            info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
            self.assertIn("Pages:           1", info)
            self.assertRegex(info, r"Page size:\s+28[23]\.\d+ x 56[67]\.\d+ pts")


if __name__ == "__main__":
    unittest.main()
