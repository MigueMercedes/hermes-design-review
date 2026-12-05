"""The session-wide guard in ``tests/__init__.py``: no test may reach the user's real Hermes install, gateway or
chat sessions. A wake test once opened a real chat in the reviewer's desktop app; these checks keep that from
coming back."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import tests

SCRIPT = Path(__file__).resolve().parents[1] / "docs" / "examples" / "notify-wake.py"
REAL_HOME = Path.home() / ".hermes"


class GuardTests(unittest.TestCase):
    def test_hermes_home_and_data_dir_are_throwaway(self):
        for var in ("HERMES_HOME", "ARTIFACTS_DATA_DIR"):
            value = Path(os.environ[var]).resolve()
            self.assertTrue(str(value).startswith(str(Path(tests.GUARD_DIR).resolve())), f"{var}={value}")
            self.assertNotEqual(value, REAL_HOME.resolve())

    def test_no_session_or_kanban_identity_leaks_in(self):
        for var in tests.SESSION_VARS:
            self.assertNotIn(var, os.environ, var)
        self.assertEqual([k for k in os.environ if k.startswith("HERMES_")], ["HERMES_HOME"])

    def test_hermes_on_path_is_the_tripwire(self):
        self.assertEqual(shutil.which("hermes"), tests.TRIPWIRE)
        self.assertEqual(os.environ["ARTIFACTS_HERMES_BIN"], tests.TRIPWIRE)

    def test_wake_script_cannot_reach_the_real_gateway(self):
        """notify-wake with a recorded session and the default attach command: it must hit the tripwire, wake
        nobody and report "nobody reachable" (75)."""
        record = {"artifact": "guard", "outcome": "revise", "waiting": 0,
                  "handoff": {"env": {"HERMES_SESSION_ID": "local-real-looking-session"}}}
        env = dict(os.environ, ARTIFACTS_TRIPWIRE_EXPECTED="1")
        before = len(tests.unexpected_tripwire_calls())
        r = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(record), capture_output=True,
                           text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 75, r.stdout + r.stderr)
        self.assertIn("not running", r.stdout)
        self.assertEqual(len(tests.unexpected_tripwire_calls()), before)  # the expected call is not counted
        with open(tests.GUARD_LOG, encoding="utf-8") as fh:
            argv = [json.loads(line)["argv"] for line in fh if line.strip()]
        self.assertIn(["gateway", "attach", "--json"], argv)

    def test_unexpected_calls_fail_the_run(self):
        """A stray call (one no test marked as expected) makes the process exit 1 at the end of the run."""
        probe = (f"import sys; sys.path.insert(0, {str(Path(tests.PLUGIN_ROOT))!r}); import tests, subprocess; "
                 "subprocess.run(['hermes', 'gateway', 'attach', '--json'], capture_output=True)")
        env = {k: v for k, v in os.environ.items() if k != "ARTIFACTS_TRIPWIRE_EXPECTED"}
        r = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, timeout=60,
                           cwd=tests.PLUGIN_ROOT)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("tried to run the real hermes", r.stderr)


if __name__ == "__main__":
    unittest.main()
