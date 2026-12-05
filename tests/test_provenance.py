"""Template staleness: capture records the commit a screen was served from; ``freshness`` (CLI
``template check``) says fresh / stale / unknown against the integration branch; ``scaffold`` refuses
stale or unknown screens unless told why. Uses a real throwaway git repo with a bare "origin"."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from artifacts_core import provenance, store, templates  # noqa: E402

PAGE = """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Facturar</title></head>
<body><h1>Facturar</h1><label><input type="radio" name="itbis"> Incluido</label></body></html>"""

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(repo, *args):
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                         env={**os.environ, **GIT_ENV}, check=True)
    return res.stdout.strip()


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"ARTIFACTS_DATA_DIR": str(self.tmp / "data"), **GIT_ENV})
        self.env.start()
        self.no_listener = mock.patch.object(provenance, "listener_cwd", return_value=None)
        self.no_listener.start()
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(self.origin)], check=True)
        self.repo = self.tmp / "product"
        subprocess.run(["git", "init", "-q", "-b", "develop", str(self.repo)], check=True)
        git(self.repo, "remote", "add", "origin", str(self.origin))
        self.commit("app/facturar/page.tsx", "radios", "feat: facturar")
        self.commit("README.md", "hello", "docs: readme")
        git(self.repo, "push", "-q", "-u", "origin", "develop")
        self.page = self.tmp / "facturar.html"
        self.page.write_text(PAGE, encoding="utf-8")
        self.work = self.tmp / "work"
        self.work.mkdir()

    def tearDown(self):
        self.no_listener.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers ------------------------------------------------------------------------------

    def commit(self, rel, text, msg, push=False):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", msg)
        if push:
            git(self.repo, "push", "-q", "origin", "develop")
        return git(self.repo, "rev-parse", "HEAD")

    def capture(self, name="facturar", **kw):
        return templates.capture("shop", name, html_path=self.page, base_url="http://localhost:3999/facturar",
                                 git_fetch=False, **kw)

    def init(self, **kw):
        kw.setdefault("ui_paths", ["app", "components"])
        return templates.init("shop", repo=self.repo, **kw)

    def screen(self, report, name="facturar"):
        return next(r for r in report["screens"] if r["name"] == name)

    # init / capture ------------------------------------------------------------------------

    def test_init_records_repo_branch_and_ui_paths(self):
        t = self.init()
        self.assertEqual((t["repo"], t["branch"], t["ui_paths"]), (str(self.repo), "develop", ["app", "components"]))
        tm = json.loads((Path(t["path"]) / "template.json").read_text())
        self.assertEqual(tm["repo"], str(self.repo))
        with self.assertRaises(templates.TemplateError):
            templates.init("shop", repo=self.tmp / "work")  # not a git checkout

    def test_capture_records_provenance(self):
        self.init()
        res = self.capture()
        prov = res["provenance"]
        self.assertEqual(prov["commit"], git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual((prov["repo"], prov["branch"], prov["dirty"], prov["via"]),
                         (str(self.repo), "develop", False, "repo"))
        self.assertTrue(any("could not tell which checkout serves" in w for w in res["warnings"]))
        entry = templates.get("shop")["screens"][0]
        self.assertEqual(entry["provenance"]["commit"], prov["commit"])

    def test_capture_from_a_local_server_takes_its_checkout_and_sets_the_template_repo(self):
        templates.init("shop")  # no repo yet
        with mock.patch.object(provenance, "listener_cwd", return_value=self.repo / "app"):
            res = self.capture()
        self.assertEqual(res["provenance"]["via"], "server")
        self.assertEqual(templates.get("shop")["repo"], str(self.repo))
        self.assertEqual(templates.get("shop")["branch"], "develop")

    def test_capture_with_explicit_commit(self):
        self.init()
        first = git(self.repo, "rev-list", "--max-parents=0", "HEAD")
        res = self.capture(commit=first[:10])
        self.assertEqual((res["provenance"]["commit"], res["provenance"]["via"]), (first, "manual"))
        with self.assertRaises(templates.TemplateError):
            self.capture(commit="not-a-sha")

    # check: fresh / stale / unknown --------------------------------------------------------------

    def test_fresh_when_only_non_ui_commits_follow(self):
        self.init()
        self.capture()
        self.commit("docs/notes.md", "x", "docs: notes", push=True)
        rep = templates.freshness("shop", git_fetch=False)
        self.assertEqual((rep["status"], rep["tracked"]), ("fresh", True))
        self.assertEqual(self.screen(rep)["status"], "fresh")

    def test_stale_when_the_branch_changed_the_ui_after_capture(self):
        self.init()
        self.capture()
        sha = self.commit("app/facturar/page.tsx", "segmented", "feat(facturar): ITBIS segmentado", push=True)
        rep = templates.freshness("shop", ["facturar"], git_fetch=False)
        r = self.screen(rep)
        self.assertEqual((rep["status"], r["status"], r["total"]), ("stale", "stale", 1))
        self.assertEqual(r["commits"][0]["sha"], sha)
        self.assertIn("ITBIS segmentado", r["commits"][0]["subject"])
        self.assertIn("ITBIS segmentado", templates.stale_summary(rep))

    def test_stale_detected_only_after_fetch_when_the_change_is_remote(self):
        self.init()
        self.capture()
        other = self.tmp / "other"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True, env={**os.environ, **GIT_ENV})
        (other / "components").mkdir()
        (other / "components" / "Itbis.tsx").write_text("x")
        git(other, "add", ".")
        git(other, "commit", "-q", "-m", "feat: itbis component")
        git(other, "push", "-q", "origin", "develop")
        self.assertEqual(templates.freshness("shop", git_fetch=False)["status"], "fresh")  # local ref is old
        self.assertEqual(templates.freshness("shop", git_fetch=True)["status"], "stale")

    def test_without_ui_paths_any_commit_counts(self):
        self.init(ui_paths=[])
        self.capture()
        self.commit("docs/notes.md", "x", "docs: notes", push=True)
        self.assertEqual(templates.freshness("shop", git_fetch=False)["status"], "stale")

    def test_screen_paths_narrow_the_template_ui_paths(self):
        self.init()
        self.capture(code_paths="app/facturar")
        self.commit("app/clientes/page.tsx", "x", "feat: clientes", push=True)
        self.assertEqual(templates.freshness("shop", git_fetch=False)["status"], "fresh")
        self.commit("app/facturar/page.tsx", "y", "feat: facturar 2", push=True)
        self.assertEqual(templates.freshness("shop", git_fetch=False)["status"], "stale")

    def test_unknown_for_a_legacy_screen_without_commit(self):
        self.init()
        self.capture()
        folder = Path(templates.get("shop")["path"])
        tm = json.loads((folder / "template.json").read_text())
        del tm["screens"][0]["provenance"]
        (folder / "template.json").write_text(json.dumps(tm))
        r = self.screen(templates.freshness("shop", git_fetch=False))
        self.assertEqual(r["status"], "unknown")
        self.assertIn("legacy", r["reason"])

    def test_unknown_when_the_commit_is_not_in_the_repo(self):
        self.init()
        self.capture(commit="0123456789abcdef0123456789abcdef01234567")
        r = self.screen(templates.freshness("shop", git_fetch=False))
        self.assertEqual(r["status"], "unknown")
        self.assertIn("not in", r["reason"])

    def test_untracked_template_without_repo(self):
        templates.init("shop")
        self.capture()
        rep = templates.freshness("shop", git_fetch=False)
        self.assertFalse(rep["tracked"])
        self.assertEqual(rep["status"], "unknown")

    def test_unknown_screen_name_is_an_error(self):
        self.init()
        self.capture()
        with self.assertRaises(store.NotFound):
            templates.freshness("shop", ["nope"], git_fetch=False)

    # scaffold gate -----------------------------------------------------------------------------

    def test_scaffold_refuses_stale_screens_and_allows_with_a_reason(self):
        self.init()
        self.capture()
        self.commit("app/facturar/page.tsx", "segmented", "feat: segmented", push=True)
        with self.assertRaises(templates.StaleTemplate) as ctx:
            templates.scaffold("itbis", project="shop", title="ITBIS", dir=self.work, git_fetch=False)
        self.assertIn("facturar: stale", str(ctx.exception))
        self.assertEqual(ctx.exception.report["status"], "stale")
        self.assertFalse((self.work / "itbis").exists())
        target = templates.scaffold("itbis", project="shop", title="ITBIS", dir=self.work, git_fetch=False,
                                    allow_stale="dev server down; the owner agreed")
        m = json.loads((target / "artifact.json").read_text())
        fr = m["template"]["freshness"]
        self.assertEqual((fr["status"], fr["allowed_stale"]), ("stale", "dev server down; the owner agreed"))
        findings = [i for i in templates.check(store.find_by_path(target)) if i["code"] == "template-stale"]
        self.assertEqual(len(findings), 1)
        self.assertIn("dev server down", findings[0]["message"])

    def test_scaffold_from_fresh_screens_records_fresh(self):
        self.init()
        self.capture()
        target = templates.scaffold("ok", project="shop", title="OK", dir=self.work, git_fetch=False)
        m = json.loads((target / "artifact.json").read_text())
        self.assertEqual(m["template"]["freshness"]["status"], "fresh")
        self.assertNotIn("template-stale", [i["code"] for i in templates.check(store.find_by_path(target))])

    def test_scaffold_from_an_untracked_template_is_not_gated(self):
        templates.init("shop")
        self.capture()
        target = templates.scaffold("ok", project="shop", title="OK", dir=self.work, git_fetch=False)
        m = json.loads((target / "artifact.json").read_text())
        self.assertNotIn("freshness", m["template"])


class DetectTests(unittest.TestCase):
    def test_is_local(self):
        for url in ("http://localhost:3000/x", "http://127.0.0.1:59419/", "http://[::1]:80/"):
            self.assertTrue(provenance.is_local(url), url)
        self.assertFalse(provenance.is_local("https://dev-app.example.com/"))

    def test_no_repo_gives_no_provenance_and_a_warning(self):
        prov, warnings = provenance.detect("http://localhost:1/x", repo=None)
        self.assertIsNone(prov)
        self.assertTrue(warnings)

    def test_worst(self):
        self.assertEqual(provenance.worst(["fresh", "unknown"]), "unknown")
        self.assertEqual(provenance.worst(["unknown", "stale", "fresh"]), "stale")
        self.assertEqual(provenance.worst(["fresh"]), "fresh")


if __name__ == "__main__":
    unittest.main()
