"""Tests of the artifacts plugin (stdlib unittest; also runnable by pytest).

Run from the plugin root: ``python3 -m unittest discover -s tests -t . -v``.

Mockup-shaped tests use the small synthetic fixtures in ``tests/fixtures/`` (never written to).
``$ARTIFACTS_TEST_FIXTURES`` may point at an extra corpus of real mockups (a folder of copies):
the decisions round-trip tests then also run over every ``decisiones*.md`` / ``decisions*.md``
found in it.
"""

import importlib
import importlib.util
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
FIXTURES = os.environ.get("ARTIFACTS_TEST_FIXTURES", "")  # optional extra corpus

PLUGIN_PACKAGE = "artifacts_plugin_under_test"


def load_plugin_package():
    """Import the plugin directory as a package, the way Hermes' loader does (relative imports work)."""
    if PLUGIN_PACKAGE in sys.modules:
        return sys.modules[PLUGIN_PACKAGE]
    init = os.path.join(PLUGIN_ROOT, "__init__.py")
    spec = importlib.util.spec_from_file_location(PLUGIN_PACKAGE, init, submodule_search_locations=[PLUGIN_ROOT])
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [PLUGIN_ROOT]
    sys.modules[PLUGIN_PACKAGE] = module
    spec.loader.exec_module(module)
    return module


def plugin_module(name):
    """``cli`` / ``tools`` / ``artifacts_core.links`` ... of the package loaded by :func:`load_plugin_package`."""
    load_plugin_package()
    return importlib.import_module(f"{PLUGIN_PACKAGE}.{name}")


# --------------------------------------------------------------------------- shared helpers for the
# integration tests (CLI, tools, links, plugin): an isolated data dir / HERMES_HOME, fake binaries.

import json  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import stat  # noqa: E402
import tempfile  # noqa: E402
import textwrap  # noqa: E402
import unittest  # noqa: E402

# --------------------------------------------------------------------------- session-wide guard
# Every test module imports this package first, so before any test runs the whole process (and every child it
# spawns) gets a throwaway HERMES_HOME and data dir, no HERMES_* variable (session, kanban fence, gateway), and a tripwire `hermes` first on
# PATH that refuses everything. A test that forgets to isolate itself therefore cannot reach the user's real
# install, gateway or chat sessions (a notify_command that wakes a session would otherwise open a real chat).
# tests/test_isolation.py checks the guard; any unexpected tripwire call makes the run exit 1.

import atexit  # noqa: E402

# Re-entrant: a child process of the run (e.g. a test that spawns a publisher which imports ``tests``) inherits
# the live guard through GUARD_ENV and reuses it as is, env untouched, so it sees the same data dir and
# HERMES_HOME the parent test set. Only the process that created the guard removes it and checks the log.
GUARD_ENV = "ARTIFACTS_TESTS_GUARD_DIR"
SESSION_VARS = ("HERMES_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "HERDR_PANE_ID", "TMUX_PANE",
                "HERMES_KANBAN_TASK", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACE",
                "HERMES_GATEWAY_URL", "HERMES_GATEWAY_TOKEN")
_inherited = os.environ.get(GUARD_ENV, "")
GUARD_OWNER = not (_inherited and os.path.isfile(os.path.join(_inherited, "bin", "hermes")))
GUARD_DIR = tempfile.mkdtemp(prefix="artifacts-tests-guard-") if GUARD_OWNER else _inherited
GUARD_LOG = os.path.join(GUARD_DIR, "real-hermes-attempts.jsonl")
TRIPWIRE = os.path.join(GUARD_DIR, "bin", "hermes")

if GUARD_OWNER:
    os.makedirs(os.path.dirname(TRIPWIRE))
    with open(TRIPWIRE, "w", encoding="utf-8") as _fh:
        _fh.write(f"#!{sys.executable}\n" + textwrap.dedent(f"""\
            import json, os, sys
            with open({GUARD_LOG!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{"argv": sys.argv[1:],
                                     "expected": os.environ.get("ARTIFACTS_TRIPWIRE_EXPECTED") == "1"}}) + "\\n")
            print("tests: the real hermes is blocked during the test run", file=sys.stderr)
            sys.exit(1)
            """))
    os.chmod(TRIPWIRE, 0o755)
    for _k in list(os.environ):  # every Hermes variable of the shell that runs the tests (session, kanban fence...)
        if _k.startswith("HERMES_") or _k in SESSION_VARS:
            os.environ.pop(_k, None)
    os.environ.update({
        GUARD_ENV: GUARD_DIR,
        "HERMES_HOME": os.path.join(GUARD_DIR, "hermes-home"),
        "ARTIFACTS_DATA_DIR": os.path.join(GUARD_DIR, "data"),
        "ARTIFACTS_HERMES_BIN": TRIPWIRE,
        "NOTIFY_WAKE_ATTACH": f"{TRIPWIRE} gateway attach --json",
        "PATH": os.path.dirname(TRIPWIRE) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
    })


def unexpected_tripwire_calls():
    """Calls to the tripwire ``hermes`` that no test asked for (each one would have reached the real install)."""
    if not os.path.exists(GUARD_LOG):
        return []
    with open(GUARD_LOG, encoding="utf-8") as fh:
        calls = [json.loads(line) for line in fh if line.strip()]
    return [c["argv"] for c in calls if not c.get("expected")]


def _guard_exit():
    bad = unexpected_tripwire_calls()
    shutil.rmtree(GUARD_DIR, True)
    if bad:
        sys.stderr.write("\nFAILED: tests tried to run the real hermes (gateway/sessions/kanban): "
                         + json.dumps(bad) + "\n")
        sys.stderr.flush()
        os._exit(1)


if GUARD_OWNER:
    atexit.register(_guard_exit)

ISOLATED_VARS = ("ARTIFACTS_DATA_DIR", "HERMES_HOME", "ARTIFACTS_HERMES_BIN", "ARTIFACTS_TAILSCALE_BIN",
                 "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_HOME", "NO_COLOR", "PATH",
                 "FAKE_HERMES_LOG", "FAKE_HERMES_RC", "LANG", "LC_ALL", "LC_MESSAGES")


def free_port():
    """A free loopback port chosen by the kernel (port 0), so concurrent test runs do not pick the same one."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_exe(path, body):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"#!{sys.executable}\n" + textwrap.dedent(body))
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


FAKE_HERMES = """\
import json, os, sys
with open(os.environ["FAKE_HERMES_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAKE_HERMES_RC", "0")))
"""

# Writes a tiny PNG wherever --screenshot= points (enough for shots.screenshot's checks).
FAKE_CHROME = """\
import sys
for a in sys.argv[1:]:
    if a.startswith("--screenshot="):
        with open(a.split("=", 1)[1], "wb") as fh:
            fh.write(b"\\x89PNG\\r\\n\\x1a\\n" + b"\\0" * 32)
"""


def make_artifact(parent, name="demo", screens=2, decisions=True):
    """A small mockup folder: numbered screens chained with Next links and a decisions file."""
    folder = os.path.join(parent, name)
    os.makedirs(folder, exist_ok=True)
    for i in range(1, screens + 1):
        nxt = f'<a href="{i + 1}-step.html">Next →</a>' if i < screens else ""
        with open(os.path.join(folder, f"{i}-step.html"), "w", encoding="utf-8") as fh:
            fh.write(f"<!doctype html><title>Step {i}</title><h1>Screen {i}</h1>{nxt}\n")
    if decisions:
        with open(os.path.join(folder, "decisions.md"), "w", encoding="utf-8") as fh:
            fh.write("# Demo decisions\n\n### D1. Pick a plan\n- [ ] Recommendation: monthly\n"
                     "- [ ] Alternative: yearly\n**Write:**\n")
    return folder


class IsolatedCase(unittest.TestCase):
    """Temp data dir + HERMES_HOME, fake ``hermes`` (argv log), fake ``tailscale`` absent, fixed port."""

    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in ISOLATED_VARS}
        self.tmp = tempfile.mkdtemp(prefix="artifacts-int-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = os.path.join(self.tmp, "data")
        self.home = os.path.join(self.tmp, "hermes-home")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        os.makedirs(self.home)
        self.hermes_log = os.path.join(self.tmp, "hermes-calls.jsonl")
        self.fake_hermes = write_exe(os.path.join(self.bin, "hermes"), FAKE_HERMES)
        self.fake_chrome = write_exe(os.path.join(self.tmp, "fake-chrome"), FAKE_CHROME)
        os.environ.update({
            "ARTIFACTS_DATA_DIR": self.data, "HERMES_HOME": self.home, "ARTIFACTS_HERMES_BIN": self.fake_hermes,
            "FAKE_HERMES_LOG": self.hermes_log, "NO_COLOR": "1", "LANG": "C.UTF-8",
            "HERMES_KANBAN_HOME": os.path.join(self.tmp, "kanban"),
            # A path that does not exist: tailscale counts as absent unless a test installs a fake.
            "ARTIFACTS_TAILSCALE_BIN": os.path.join(self.tmp, "no-tailscale"),
            # Only the fake bin dir + the system dirs: never the user's real hermes or tailscale.
            "PATH": self.bin + os.pathsep + "/usr/bin" + os.pathsep + "/bin",
        })
        for k in ("HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "FAKE_HERMES_RC",
                  "LC_ALL", "LC_MESSAGES"):
            os.environ.pop(k, None)
        self.port = free_port()
        os.makedirs(self.data, exist_ok=True)
        with open(os.path.join(self.data, "settings.json"), "w", encoding="utf-8") as fh:
            json.dump({"port": self.port, "chrome_path": self.fake_chrome, "idle_exit_minutes": 5}, fh)
        self.addCleanup(self._stop_servers)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _stop_servers(self):
        links = plugin_module("artifacts_core.links")
        try:
            links.stop_server(self.data)
        except Exception:
            pass

    def hermes_calls(self):
        if not os.path.exists(self.hermes_log):
            return []
        with open(self.hermes_log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
