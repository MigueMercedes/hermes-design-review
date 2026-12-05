"""Tests for artifacts_core.shots: Chrome discovery order, real headless captures, timeouts."""

import functools
import http.server
import os
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from artifacts_core import shots  # noqa: E402

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _exe(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _png_size(path: Path) -> tuple[int, int]:
    data = Path(path).read_bytes()[:24]
    assert data[:8] == PNG_SIG, "not a PNG"
    assert data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:
        return False
    except OSError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True


class FindChromeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shots-find-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {"PATH": str(self.bin), "HOME": str(self.home)}
        self.env = mock.patch.dict(os.environ, env, clear=False)
        self.env.start()
        for key in ("CHROME", "PLAYWRIGHT_BROWSERS_PATH"):
            os.environ.pop(key, None)
        self.mac = mock.patch.object(shots, "MAC_APP_PATHS", ())
        self.mac.start()
        self.last = mock.patch.object(shots, "LAST_RESORT_PATHS", ())
        self.last.start()

    def tearDown(self):
        self.last.stop()
        self.mac.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pw(self, rel: str) -> Path:
        return _exe(self.home / ".cache" / "ms-playwright" / rel)

    def test_nothing_found(self):
        self.assertIsNone(shots.find_chrome())

    def test_explicit_beats_env_and_path(self):
        explicit = _exe(self.tmp / "my chrome" / "chrome")
        env_chrome = _exe(self.tmp / "envchrome")
        _exe(self.bin / "chromium")
        os.environ["CHROME"] = str(env_chrome)
        self.assertEqual(shots.find_chrome(str(explicit)), str(explicit))
        self.assertEqual(shots.find_chrome(), str(env_chrome))
        # explicit as a command name on PATH
        _exe(self.bin / "google-chrome")
        self.assertEqual(shots.find_chrome("google-chrome"), str(self.bin / "google-chrome"))

    def test_missing_explicit_or_env_falls_through(self):
        os.environ["CHROME"] = str(self.tmp / "nope")
        _exe(self.bin / "google-chrome-stable")
        self.assertEqual(shots.find_chrome(str(self.tmp / "missing")), str(self.bin / "google-chrome-stable"))

    def test_non_executable_is_ignored(self):
        p = self.bin / "chromium"
        p.write_text("not executable")
        p.chmod(0o644)
        self.assertIsNone(shots.find_chrome())
        self.assertIsNone(shots.find_chrome(str(p)))

    def test_path_order(self):
        for name in reversed(shots.PATH_NAMES):
            _exe(self.bin / name)
            self.assertEqual(shots.find_chrome(), str(self.bin / name))
        # all present: the first name wins
        self.assertEqual(shots.find_chrome(), str(self.bin / "chromium"))

    def test_path_beats_playwright(self):
        self.pw("chromium-1252/chrome-linux64/chrome")
        _exe(self.bin / "microsoft-edge")
        self.assertEqual(shots.find_chrome(), str(self.bin / "microsoft-edge"))

    def test_newest_playwright_chromium_numeric(self):
        self.pw("chromium-999/chrome-linux/chrome")
        newest = self.pw("chromium-1000/chrome-linux64/chrome")
        self.pw("chromium_headless_shell-2000/chrome-linux/headless_shell")
        self.assertEqual(shots.find_chrome(), str(newest))

    def test_headless_shell_when_no_chromium(self):
        self.pw("chromium_headless_shell-1208/chrome-linux/headless_shell")
        newest = self.pw("chromium_headless_shell-1252/chrome-linux/headless_shell")
        self.assertEqual(shots.find_chrome(), str(newest))

    def test_playwright_browsers_path_env(self):
        root = self.tmp / "pw"
        custom = _exe(root / "chromium-5/chrome-linux/chrome")
        self.pw("chromium-9/chrome-linux/chrome")
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(root)
        self.assertEqual(shots.find_chrome(), str(custom))

    def test_mac_paths_then_brave_last(self):
        brave = _exe(self.bin / "brave-browser")
        self.assertEqual(shots.find_chrome(), str(brave))
        mac = _exe(self.tmp / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        with mock.patch.object(shots, "MAC_APP_PATHS", (str(mac),)):
            self.assertEqual(shots.find_chrome(), str(mac))
            pw = self.pw("chromium_headless_shell-1/chrome-linux/headless_shell")
            self.assertEqual(shots.find_chrome(), str(pw))

    def test_no_chrome_raises_shot_error(self):
        with self.assertRaises(shots.ShotError):
            shots.screenshot("about:blank", self.tmp / "x.png", 10, 10)
        with self.assertRaises(shots.ShotError):
            shots.dump_dom("about:blank", chrome=str(self.tmp / "missing"))


class FakeChromeTest(unittest.TestCase):
    """Behaviour around the process: timeouts, fallbacks, temp profile cleanup."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shots-fake-"))
        shots._needs_no_sandbox = False

    def tearDown(self):
        shots._needs_no_sandbox = False
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake(self, body: str) -> str:
        return str(_exe(self.tmp / "fake-chrome", f"#!{sys.executable}\n" + body))

    def test_hung_chrome_is_killed_on_timeout(self):
        pidfile = self.tmp / "child.pid"
        chrome = self.fake(
            "import subprocess, sys, time\n"
            f"child = subprocess.Popen(['sleep', '300'])\n"
            f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
            "time.sleep(300)\n")
        for call in (lambda: shots.screenshot("http://127.0.0.1:9/", self.tmp / "x.png", 100, 100,
                                              timeout=1.5, chrome=chrome),
                     lambda: shots.dump_dom("http://127.0.0.1:9/", timeout=1.5, chrome=chrome)):
            pidfile.unlink(missing_ok=True)
            t0 = time.monotonic()
            with self.assertRaises(shots.ShotError) as ctx:
                call()
            self.assertLess(time.monotonic() - t0, 10)
            self.assertIn("timed out", str(ctx.exception))
            for _ in range(50):
                if pidfile.exists() and pidfile.read_text():
                    break
                time.sleep(0.05)
            child = int(pidfile.read_text())
            for _ in range(40):
                if not _alive(child):
                    break
                time.sleep(0.05)
            self.assertFalse(_alive(child), "chrome's child process survived the timeout")

    def test_failure_reports_stderr_and_tries_old_headless(self):
        log = self.tmp / "args.log"
        chrome = self.fake(
            "import sys\n"
            f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "sys.stderr.write('something exploded\\n')\n"
            "sys.exit(3)\n")
        with self.assertRaises(shots.ShotError) as ctx:
            shots.screenshot("http://x.test/", self.tmp / "x.png", 100, 50, chrome=chrome)
        self.assertIn("something exploded", str(ctx.exception))
        runs = log.read_text().splitlines()
        self.assertEqual(len(runs), 2)
        self.assertIn("--headless=new", runs[0].split())
        self.assertIn("--headless", runs[1].split())
        self.assertNotIn("--headless=new", runs[1].split())
        for flag in ("--no-first-run", "--disable-gpu", "--hide-scrollbars", "--window-size=100,50",
                     "--force-device-scale-factor=1", "--virtual-time-budget=1500"):
            self.assertIn(flag, runs[0].split())
        self.assertTrue(runs[0].endswith("http://x.test/"))

    def test_temp_profile_removed_and_sandbox_fallback(self):
        log = self.tmp / "args.log"
        chrome = self.fake(
            "import sys, os\n"
            f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "args = sys.argv[1:]\n"
            "if '--no-sandbox' not in args:\n"
            "    sys.stderr.write('FATAL: No usable sandbox!\\n'); sys.exit(134)\n"
            "prof = [a.split('=', 1)[1] for a in args if a.startswith('--user-data-dir=')][0]\n"
            "assert os.path.isdir(prof)\n"
            "out = [a.split('=', 1)[1] for a in args if a.startswith('--screenshot=')]\n"
            "if out:\n"
            "    open(out[0], 'wb').write(b'\\x89PNG\\r\\n\\x1a\\n' + b'\\0' * 16)\n"
            "else:\n"
            "    sys.stdout.write('<html><body>dom</body></html>')\n")
        out = shots.screenshot("http://x.test/", self.tmp / "deep/dir/x.png", 100, 50, chrome=chrome)
        self.assertEqual(out, self.tmp / "deep/dir/x.png")
        self.assertEqual(out.read_bytes()[:8], PNG_SIG)
        self.assertIn("dom", shots.dump_dom("http://x.test/", chrome=chrome))
        runs = [r.split() for r in log.read_text().splitlines()]
        self.assertEqual(len(runs), 3)  # one refused run, then --no-sandbox is remembered
        self.assertNotIn("--no-sandbox", runs[0])
        self.assertIn("--no-sandbox", runs[1])
        self.assertIn("--no-sandbox", runs[2])
        for run in runs:
            prof = [a.split("=", 1)[1] for a in run if a.startswith("--user-data-dir=")][0]
            self.assertFalse(os.path.exists(prof), "temp profile left behind")

    def test_no_caller_profile(self):
        """Every run uses a fresh temporary profile: the plugin never opens a browser profile of the user."""
        chrome = self.fake("import sys\nsys.stdout.write('<html></html>')\n")
        with self.assertRaises(TypeError):
            shots.dump_dom("http://x.test/", chrome=chrome, user_data_dir=str(self.tmp / "profile"))

    def test_private_short_tmpdir_is_removed_even_after_a_crash(self):
        # A long TMPDIR (Hermes sets $HERMES_HOME/cache/scratch) makes Chrome abort with
        # "Socket path too long"; every run gets its own short TMPDIR, removed afterwards.
        long_tmp = self.tmp / ("x" * 120)
        long_tmp.mkdir()
        log = self.tmp / "tmpdir.log"
        chrome = self.fake(
            "import os, sys\n"
            "d = os.environ['TMPDIR']\n"
            f"open({str(log)!r}, 'a').write(d + '\\n')\n"
            "os.makedirs(os.path.join(d, 'org.chromium.Chromium.abc'), exist_ok=True)\n"
            "open(os.path.join(d, 'org.chromium.Chromium.abc', 'SingletonSocket'), 'w').close()\n"
            "sys.stdout.write('<html>dom</html>')\n")
        with mock.patch.object(tempfile, "tempdir", str(long_tmp)):
            self.assertIn("dom", shots.dump_dom("http://x.test/", chrome=chrome))
        (used,) = log.read_text().split()
        self.assertLessEqual(len(used), 60)
        self.assertFalse(os.path.exists(used), "chrome's private TMPDIR was left behind")

    def test_crash_output_becomes_one_line(self):
        chrome = self.fake(
            "import sys\n"
            "sys.stderr.write('[1:1:FATAL:process_singleton_posix.cc(1104)] Socket path too long: /tmp/x\\n')\n"
            "sys.stderr.write(''.join(f'#{i} 0x55 base::debug::StackTrace()\\n' for i in range(200)))\n"
            "sys.exit(134)\n")
        with self.assertRaises(shots.ShotError) as ctx:
            shots.screenshot("http://x.test/", self.tmp / "x.png", 100, 50, chrome=chrome)
        msg = str(ctx.exception)
        self.assertIn("Socket path too long", msg)
        self.assertNotIn("\n", msg)
        self.assertNotIn("StackTrace", msg)

    def test_page_that_never_goes_idle_is_captured_after_load(self):
        # With --virtual-time-budget Chrome waits for the network forever (long-poll, SSE): it hangs. The
        # real-time retry (--timeout) returns what the page has, with a warning.
        log = self.tmp / "args.log"
        chrome = self.fake(
            "import sys, time\n"
            "args = sys.argv[1:]\n"
            f"open({str(log)!r}, 'a').write(' '.join(args) + '\\n')\n"
            "if any(a.startswith('--virtual-time-budget=') for a in args):\n"
            "    time.sleep(60)\n"
            "out = [a.split('=', 1)[1] for a in args if a.startswith('--screenshot=')]\n"
            "if out:\n"
            "    open(out[0], 'wb').write(b'\\x89PNG\\r\\n\\x1a\\n' + b'\\0' * 16)\n"
            "else:\n"
            "    sys.stdout.write('<html>loaded</html>')\n")
        warnings = []
        t0 = time.monotonic()
        dom = shots.dump_dom("http://x.test/", wait_ms=500, timeout=1.5, chrome=chrome, warnings=warnings)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertIn("loaded", dom)
        self.assertEqual(warnings, [shots.NOT_IDLE_WARNING])
        runs = [r.split() for r in log.read_text().splitlines()]
        self.assertEqual(len(runs), 2)
        self.assertIn("--virtual-time-budget=500", runs[0])
        self.assertIn("--timeout=1000", runs[1])
        self.assertFalse(any(a.startswith("--virtual-time-budget") for a in runs[1]))
        warnings = []
        out = shots.screenshot("http://x.test/", self.tmp / "y.png", 100, 50, wait_ms=500, timeout=1.5,
                               chrome=chrome, warnings=warnings)
        self.assertEqual(out.read_bytes()[:8], PNG_SIG)
        self.assertEqual(warnings, [shots.NOT_IDLE_WARNING])

    def test_one_run_is_bounded_by_wait_plus_grace(self):
        log = self.tmp / "t.log"
        chrome = self.fake("import time\ntime.sleep(60)\n")
        with mock.patch.object(shots, "GRACE_SECONDS", 0.5):
            t0 = time.monotonic()
            with self.assertRaises(shots.ShotTimeout):
                shots.dump_dom("http://x.test/", wait_ms=500, timeout=45, chrome=chrome)
            self.assertLess(time.monotonic() - t0, 8)
        self.assertFalse(log.exists())


class _Server:
    def __init__(self, root: Path):
        handler = functools.partial(_QuietHandler, directory=str(root))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/hang-endpoint"):
            time.sleep(30)  # a long-poll that never answers
            return
        super().do_GET()


@unittest.skipUnless(shots.find_chrome(), "no Chrome/Chromium found")
class RealChromeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="shots-real-"))
        site = cls.tmp / "site"
        site.mkdir()
        (site / "page.html").write_text(
            "<!doctype html><html><head><meta charset=utf-8><title>T</title>"
            "<style>body{margin:0;background:#2a6} h1{font:20px sans-serif}</style></head>"
            "<body><h1 id=h>static</h1><script>document.getElementById('h').textContent='rendered by js:'"
            "+innerWidth</script></body></html>")
        (site / "hang.html").write_text(
            "<!doctype html><html><head><meta charset=utf-8><title>H</title></head>"
            "<body><h1>long-poll page</h1><script>fetch('/hang-endpoint')</script></body></html>")
        cls.server = _Server(site)
        cls.url = cls.server.url + "/page.html"

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_desktop_screenshot_size(self):
        out = shots.screenshot(self.url, self.tmp / "desk.png", 1440, 900, scale=1, wait_ms=500, timeout=60)
        self.assertEqual(_png_size(out), (1440, 900))

    def test_mobile_retina_screenshot_size(self):
        out = shots.screenshot(self.url, self.tmp / "mob.png", 390, 844, scale=2, wait_ms=500, timeout=60)
        self.assertEqual(_png_size(out), (780, 1688))

    def test_long_tmpdir_still_works(self):
        long_tmp = self.tmp / ("t" * 150)
        long_tmp.mkdir(exist_ok=True)
        with mock.patch.object(tempfile, "tempdir", str(long_tmp)):
            out = shots.screenshot(self.url, self.tmp / "long.png", 400, 300, wait_ms=200, timeout=60)
        self.assertEqual(_png_size(out), (400, 300))

    def test_dump_dom_of_a_page_with_a_hanging_request(self):
        t0 = time.monotonic()
        warnings = []
        dom = shots.dump_dom(self.server.url + "/hang.html", wait_ms=300, timeout=6, warnings=warnings)
        self.assertIn("long-poll page", dom)
        self.assertEqual(warnings, [shots.NOT_IDLE_WARNING])
        self.assertLess(time.monotonic() - t0, 30)

    def test_dump_dom_runs_scripts(self):
        dom = shots.dump_dom(self.url, wait_ms=500, timeout=60)
        self.assertIn("rendered by js:1440", dom)
        self.assertIn("<title>T</title>", dom)
        # headless Chrome clamps windows narrower than 500 px, so check another desktop-ish width
        dom = shots.dump_dom(self.url, wait_ms=500, timeout=60, window_size=(800, 600))
        self.assertIn("rendered by js:800", dom)


if __name__ == "__main__":
    unittest.main()
