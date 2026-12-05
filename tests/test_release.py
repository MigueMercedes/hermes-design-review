"""Release readiness: one version and one plugin id everywhere, the community files, and the export script."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import PLUGIN_ROOT

ROOT = Path(PLUGIN_ROOT)
RELEASE_SCRIPT = ROOT / "scripts" / "prepare_release.py"


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def find(pattern, text, what):
    m = re.search(pattern, text, re.M)
    if not m:
        raise AssertionError(f"{what}: no match for {pattern!r}")
    return m.group(1)


def versions():
    return {
        "plugin.yaml": find(r'^version:\s*"?([^"\s]+)"?\s*$', read("plugin.yaml"), "plugin.yaml"),
        "__init__.py": find(r'^__version__\s*=\s*"([^"]+)"', read("__init__.py"), "__init__.py"),
        "artifacts_core/server.py": find(r'^VERSION\s*=\s*"([^"]+)"', read("artifacts_core/server.py"), "server.py"),
        "dashboard/manifest.json": json.loads(read("dashboard/manifest.json"))["version"],
    }


def plugin_ids():
    return {
        "plugin.yaml": find(r"^name:\s*(\S+)\s*$", read("plugin.yaml"), "plugin.yaml"),
        "dashboard/manifest.json": json.loads(read("dashboard/manifest.json"))["name"],
        "artifacts_core/paths.py": find(r'^APP_NAME\s*=\s*"([^"]+)"', read("artifacts_core/paths.py"), "paths.py"),
        "desktop/plugin.js": find(r"^const PLUGIN_ID = '([^']+)'", read("desktop/plugin.js"), "plugin.js"),
    }


class VersionTests(unittest.TestCase):
    def test_one_version_everywhere(self):
        found = versions()
        self.assertEqual(len(set(found.values())), 1, f"versions disagree: {found}")
        self.assertRegex(found["plugin.yaml"], r"^\d+\.\d+\.\d+$")

    def test_changelog_has_the_version(self):
        version = versions()["plugin.yaml"]
        self.assertRegex(read("CHANGELOG.md"), rf"(?m)^## \[{re.escape(version)}\]")

    def test_one_plugin_id_everywhere(self):
        found = plugin_ids()
        self.assertEqual(len(set(found.values())), 1, f"plugin ids disagree: {found}")

    def test_legacy_id_is_the_original_one(self):
        # The data-dir migration moves plugin-data/design-review after a rename; it must keep pointing there.
        self.assertEqual(find(r'^LEGACY_APP_NAME\s*=\s*"([^"]+)"', read("artifacts_core/paths.py"), "paths.py"),
                         "artifacts")


class CommunityFilesTests(unittest.TestCase):
    FILES = ("LICENSE", "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md", ".editorconfig",
             ".prettierrc.json", ".github/workflows/ci.yml", ".github/pull_request_template.md",
             ".github/ISSUE_TEMPLATE/bug_report.yml", ".github/ISSUE_TEMPLATE/feature_request.yml",
             ".github/ISSUE_TEMPLATE/config.yml")

    def test_files_exist(self):
        for rel in self.FILES:
            self.assertTrue((ROOT / rel).is_file(), rel)

    def test_ci_workflow(self):
        ci = read(".github/workflows/ci.yml")
        self.assertIn('python: ["3.11", "3.12", "3.13", "3.14"]', ci)
        runs_on = re.findall(r"^\s*runs-on:\s*(.+)$", ci, re.M)
        self.assertTrue(runs_on)
        self.assertEqual(set(runs_on), {"${{ vars.RUNNER || 'ubuntu-latest' }}"})
        for use in re.findall(r"^\s*-?\s*uses:\s*(\S+)", ci, re.M):
            self.assertRegex(use, r"@v\d+(\.\d+)*$", f"pin {use} to a release tag")
        self.assertIn("node --check", ci)
        self.assertIn("prettier@${PRETTIER_VERSION}\" --check", ci)
        self.assertIn("hermes plugins validate . --install-deps", ci)
        self.assertIn("persist-credentials: false", ci)

    def test_prettier_version_is_pinned_once(self):
        version = find(r'^\s*PRETTIER_VERSION:\s*"([^"]+)"', read(".github/workflows/ci.yml"), "ci.yml")
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"prettier@{version}", read("CONTRIBUTING.md"))
        self.assertIn(f"prettier@{version}", read(".github/pull_request_template.md"))
        if RELEASE_SCRIPT.is_file():
            self.assertIn(f'PRETTIER_VERSION = "{version}"', RELEASE_SCRIPT.read_text(encoding="utf-8"))

    def test_prettierrc_is_json(self):
        cfg = json.loads(read(".prettierrc.json"))
        self.assertTrue(cfg["singleQuote"])


def digest(folder):
    h = hashlib.sha256()
    for p in sorted(Path(folder).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            h.update(str(p.relative_to(folder)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


@unittest.skipUnless(RELEASE_SCRIPT.is_file(), "the export script stays in the monorepo")
class PrepareReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="artifacts-release-"))
        cls.before = {rel: digest(ROOT / rel) for rel in ("artifacts_core", "dashboard", "desktop")}
        cls.before_yaml = read("plugin.yaml")
        cls.out = cls.tmp / "hermes-design-review"
        cls.res = cls.run_script("--name", "design-review", "--out", str(cls.out))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def run_script(*args):
        env = {k: v for k, v in os.environ.items() if k != "ARTIFACTS_SWEEP_TOKENS"}  # the generic sweep only
        return subprocess.run([sys.executable, str(RELEASE_SCRIPT), *args], capture_output=True, text=True,
                              timeout=120, cwd=str(ROOT), env=env)

    def text(self, rel):
        return (self.out / rel).read_text(encoding="utf-8")

    def test_exit_and_report(self):
        self.assertEqual(self.res.returncode, 0, self.res.stderr)
        self.assertIn("as plugin 'design-review' (Design Review)", self.res.stdout)
        self.assertIn("Next steps (nothing was committed, pushed or published)", self.res.stdout)
        self.assertIn("plugin-catalog/design-review.yaml", self.res.stdout)

    def test_identifier_sweep_runs_on_the_export(self):
        """A private word from $ARTIFACTS_SWEEP_TOKENS that the exported tree still holds is a leftover (strict: 1)."""
        out = self.tmp / "swept"
        env = {**os.environ, "ARTIFACTS_SWEEP_TOKENS": "refund"}
        res = subprocess.run([sys.executable, str(RELEASE_SCRIPT), "--name", "design-review", "--out", str(out),
                              "--strict"], capture_output=True, text=True, timeout=120, cwd=str(ROOT), env=env)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("private token", res.stdout)

    def test_next_steps_never_enable_in_the_live_home(self):
        """Every printed `hermes plugins install/enable` runs under the throwaway HERMES_HOME of its step."""
        lines = [ln for ln in self.res.stdout.splitlines()
                 if "hermes plugins enable" in ln or "hermes plugins install" in ln]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn('export HERMES_HOME="$(mktemp -d)"', line)

    def test_id_is_renamed(self):
        self.assertRegex(self.text("plugin.yaml"), r"(?m)^name: design-review$")
        self.assertRegex(self.text("plugin.yaml"), r"(?m)^author: Design Review contributors$")
        self.assertRegex(self.text("plugin.yaml"), r"(?m)^homepage: https://github.com/MigueMercedes/hermes-design-review$")
        self.assertEqual(json.loads(self.text("dashboard/manifest.json"))["name"], "design-review")
        self.assertIn("const PLUGIN_ID = 'design-review'", self.text("desktop/plugin.js"))
        paths_py = self.text("artifacts_core/paths.py")
        self.assertIn('APP_NAME = "design-review"', paths_py)
        self.assertIn('LEGACY_APP_NAME = "artifacts"', paths_py)
        self.assertIn("Copyright (c) 2026 Design Review contributors", self.text("LICENSE"))
        self.assertIn("/api/plugins/design-review/", self.text("dashboard/plugin_api.py"))

    def test_public_names_stay(self):
        # Tool names, CLI names and the skill name are not the plugin id.
        init = self.text("__init__.py")
        self.assertIn('CLI_NAMES = ("artifacts", "design")', init)
        self.assertIn('"artifacts_list"', init)
        self.assertIn("provides_tools:\n  - artifacts_list", self.text("plugin.yaml"))

    def test_monorepo_only_files_are_left_out(self):
        self.assertFalse((self.out / "scripts" / "prepare_release.py").exists())
        self.assertFalse(list(self.out.rglob("__pycache__")))
        self.assertFalse(list(self.out.rglob("*.pyc")))
        self.assertTrue((self.out / "tests" / "test_release.py").is_file())
        self.assertTrue((self.out / ".github" / "workflows" / "ci.yml").is_file())
        self.assertTrue((self.out / "dashboard" / "dist" / "index.js").is_file())

    def test_owner_publishing_guide_is_left_out(self):
        # PUBLISHING.md is the owner's checklist (personal settings, the monorepo); the public repo has
        # CONTRIBUTING.md for the release flow.
        self.assertFalse((self.out / "PUBLISHING.md").exists())

    def test_readme_names_the_new_id(self):
        readme = self.text("README.md")
        self.assertIn("hermes plugins install MigueMercedes/hermes-design-review", readme)
        self.assertIn("hermes plugins enable design-review", readme)
        self.assertIn("plugin-data/design-review", readme)
        self.assertIn(".hermes/plugins/design-review/docs/demo/refund-flow", readme)
        self.assertNotRegex(readme, r"plugins/artifacts\b")
        self.assertNotRegex(readme, r"plugin-data/design-review\b")
        for rel in ("docs/concepts.md", "docs/reference.md", "docs/viewer.md"):
            self.assertNotRegex(self.text(rel), r"(plugin-data|api/plugins|desktop-plugins)/artifacts\b", rel)

    def test_readme_images_ship(self):
        for name in re.findall(r"\]\((docs/img/[^)]+)\)", self.text("README.md")):
            self.assertTrue((self.out / name).is_file(), name)

    def test_tests_use_neutral_names(self):
        for path in (self.out / "tests").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"\bdevbox\b", path.name)
            self.assertNotRegex(text, r"\bMiguel\b", path.name)

    def test_source_is_untouched(self):
        self.assertEqual({rel: digest(ROOT / rel) for rel in self.before}, self.before)
        self.assertEqual(read("plugin.yaml"), self.before_yaml)

    def test_exported_tree_is_consistent(self):
        """The renamed tree passes its own release, path and manifest tests."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ARTIFACTS_", "HERMES_"))}
        env["HERMES_HOME"] = str(self.tmp / "hh-tests")
        res = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.test_release", "tests.test_store.PathsTests",
                              "tests.test_plugin.ManifestTests"], cwd=str(self.out), env=env,
                             capture_output=True, text=True, timeout=300)
        self.assertEqual(res.returncode, 0, res.stderr[-3000:])

    def test_exported_tree_migrates_the_old_data_dir(self):
        hh = self.tmp / "hh-migrate"
        (hh / "plugin-data" / "artifacts" / "inbox").mkdir(parents=True)
        (hh / "plugin-data" / "artifacts" / "registry.json").write_text('{"kept": true}', encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ARTIFACTS_", "HERMES_"))}
        env["HERMES_HOME"] = str(hh)
        code = "from artifacts_core import paths; print(paths.data_dir())"
        res = subprocess.run([sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, '.'); {code}"],
                             cwd=str(self.out), env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(Path(res.stdout.strip()), hh / "plugin-data" / "design-review")
        self.assertEqual((hh / "plugin-data" / "design-review" / "registry.json").read_text(), '{"kept": true}')
        self.assertFalse((hh / "plugin-data" / "artifacts").exists())

    def test_refuses_bad_arguments(self):
        self.assertEqual(self.run_script("--name", "design-review", "--out", str(self.out)).returncode, 2)  # not empty
        self.assertEqual(self.run_script("--name", "Bad Name", "--out", str(self.tmp / "x")).returncode, 2)
        inside = ROOT / "build-out-should-not-exist"
        res = self.run_script("--name", "design-review", "--out", str(inside))
        self.assertEqual(res.returncode, 2)
        self.assertFalse(inside.exists())
        self.assertFalse((self.tmp / "x").exists())


if __name__ == "__main__":
    unittest.main()
