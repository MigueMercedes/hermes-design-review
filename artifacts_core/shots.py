"""Find a Chrome/Chromium binary and drive it headless: screenshots and DOM dumps.

Stdlib only. Every Chrome run uses a fresh temporary profile (never a browser profile of the user), runs in its
own process group and is killed as a group on timeout, so a hung browser never outlives the call.
"""

from __future__ import annotations

import contextlib
import glob
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from . import paths

__all__ = ["ShotError", "ShotTimeout", "find_chrome", "screenshot", "print_pdf", "dump_dom", "PATH_NAMES", "MAC_APP_PATHS"]

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PDF_SIGNATURE = b"%PDF-"

# Searched on PATH, in this order (brave is a last resort, see LAST_RESORT_NAMES).
PATH_NAMES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "chrome",
    "microsoft-edge",
)

MAC_APP_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "~/Applications/Chromium.app/Contents/MacOS/Chromium",
)

LAST_RESORT_NAMES = ("brave-browser", "brave")
LAST_RESORT_PATHS = ("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",)

_STDERR_TAIL = 2000
_SUMMARY_MAX = 300
# Extra real time on top of wait_ms for one Chrome run (start-up, page load).
GRACE_SECONDS = 30
# Chrome puts its ProcessSingleton socket in $TMPDIR, and a unix socket path is capped near 107 bytes.
_MAX_TMP_LEN = 40
NOT_IDLE_WARNING = ("the page never went network-idle (a request stays open: long-poll, SSE, streaming); "
                    "it was captured right after load, so content that scripts render later may be missing")


class ShotError(RuntimeError):
    """Chrome failed, timed out or produced no output."""


class ShotTimeout(ShotError):
    """Chrome did not finish within the time limit (it was killed)."""


def _is_exe(path: str | os.PathLike | None) -> bool:
    if not path:
        return False
    p = Path(os.path.expanduser(str(path)))
    return p.is_file() and os.access(p, os.X_OK)


def _resolve(candidate: str | None) -> str | None:
    """An absolute/relative path that is executable, or a command name found on PATH."""
    if not candidate:
        return None
    candidate = os.path.expanduser(candidate.strip())
    if not candidate:
        return None
    if os.sep in candidate:
        return str(Path(candidate).absolute()) if _is_exe(candidate) else None
    found = shutil.which(candidate)
    return found if found and _is_exe(found) else None


def _version_key(path: str) -> tuple:
    """Sort key: the numeric revision in `chromium-1252` style folder names (newest last)."""
    nums = [int(n) for n in re.findall(r"chromium(?:_headless_shell)?-(\d+)(?=[/\\])", path)]
    return (nums[-1] if nums else -1, path)


def _playwright_roots() -> list[Path]:
    roots = []
    env_root = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_root and env_root != "0":
        roots.append(Path(os.path.expanduser(env_root)))
    roots.append(Path.home() / ".cache" / "ms-playwright")
    roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    return roots


def _newest(patterns: list[str]) -> str | None:
    hits = []
    for pattern in patterns:
        hits.extend(h for h in glob.glob(pattern) if _is_exe(h))
    if not hits:
        return None
    return max(hits, key=_version_key)


def find_chrome(explicit: str | None = None) -> str | None:
    """Return the path of a usable Chrome-family binary, or None.

    Order: explicit → $CHROME → PATH (chromium, chromium-browser, google-chrome, google-chrome-stable, chrome,
    microsoft-edge) → newest Playwright chromium → newest Playwright headless shell → macOS apps → brave.
    An explicit path or $CHROME that does not exist is skipped (the search continues).
    """
    for cand in (explicit, os.environ.get("CHROME")):
        found = _resolve(cand)
        if found:
            return found
    for name in PATH_NAMES:
        found = _resolve(name)
        if found:
            return found
    for root in _playwright_roots():
        found = _newest([
            str(root / "chromium-*" / "chrome-linux*" / "chrome"),
            str(root / "chromium-*" / "chrome-mac*" / "Chromium.app" / "Contents" / "MacOS" / "Chromium"),
        ])
        if found:
            return found
    for root in _playwright_roots():
        found = _newest([
            str(root / "chromium_headless_shell-*" / "*" / "headless_shell"),
            str(root / "chromium_headless_shell-*" / "*" / "chrome-headless-shell"),
        ])
        if found:
            return found
    for path in MAC_APP_PATHS:
        if _is_exe(path):
            return str(Path(os.path.expanduser(path)))
    for name in LAST_RESORT_NAMES:
        found = _resolve(name)
        if found:
            return found
    for path in LAST_RESORT_PATHS:
        if _is_exe(path):
            return path
    return None


def _chrome_or_raise(chrome: str | None) -> str:
    found = _resolve(chrome) if chrome else find_chrome()
    if not found:
        raise ShotError(
            "no Chrome/Chromium found: install one, set $CHROME, or set chrome_path in settings"
            if not chrome else f"chrome binary not found or not executable: {chrome}"
        )
    return found


def _tail(data: bytes | str | None) -> str:
    if not data:
        return ""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return data.strip()[-_STDERR_TAIL:]


_LOG_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*")


def _summary(data: bytes | str | None) -> str:
    """One line out of Chrome's stderr: the first FATAL line, else the last ERROR line, else the last line."""
    if not data:
        return ""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    lines = [ln.strip() for ln in data.splitlines() if ln.strip()]
    if not lines:
        return ""
    pick = next((ln for ln in lines if "FATAL" in ln), None) \
        or next((ln for ln in reversed(lines) if "ERROR:" in ln), None) or lines[-1]
    pick = _LOG_PREFIX_RE.sub("", pick) or pick
    return pick if len(pick) <= _SUMMARY_MAX else pick[:_SUMMARY_MAX - 1] + "…"


def _short_tmp_root() -> str | None:
    """A short folder for Chrome's private TMPDIR (None = tempfile's default)."""
    default = tempfile.gettempdir()
    if len(default) <= _MAX_TMP_LEN:
        return None
    if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
        return "/tmp"
    return None


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _run(argv: list[str], timeout: float, env: dict | None = None) -> tuple[int, bytes, bytes]:
    """Run argv in its own session; on timeout kill the whole process group and raise ShotTimeout."""
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
    except OSError as exc:
        raise ShotError(f"could not start chrome: {exc}") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        raise ShotTimeout(f"chrome timed out after {timeout:g}s" + (f" ({_summary(err)})" if _summary(err) else ""))
    finally:
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait()
    # Chrome may leave helper processes behind in its group after the main process exits.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    return proc.returncode, out or b"", err or b""


# Set once Chrome reported it cannot sandbox (e.g. Ubuntu 23.10+ AppArmor blocks unprivileged user namespaces
# for browsers without an AppArmor profile, such as Playwright's builds); later runs skip the doomed attempt.
_needs_no_sandbox = False
_NO_SANDBOX_MARKERS = (b"No usable sandbox", b"Running as root without --no-sandbox")


def _base_flags(headless: str, profile: str, width: int, height: int, scale: float, wait_ms: int,
                no_sandbox: bool, virtual_time: bool = True) -> list[str]:
    flags = [
        headless,
        "--no-first-run",
        "--disable-gpu",
        "--hide-scrollbars",
        f"--user-data-dir={profile}",
        f"--window-size={int(width)},{int(height)}",
        # The viewer frames screens with <iframe sandbox>; Chromium gives such frames a process of their own, and
        # out-of-process frames stall under --virtual-time-budget (an overview shot would show blank frames).
        "--disable-features=IsolateSandboxedIframes",
        f"--force-device-scale-factor={scale:g}",
        # Virtual time waits for the network to go idle; without it, --timeout caps the load in real time.
        f"--virtual-time-budget={int(wait_ms)}" if virtual_time else f"--timeout={max(int(wait_ms), 1000)}",
    ]
    if no_sandbox:
        flags.append("--no-sandbox")
    return flags


def _attempts(binary: str, width: int, height: int, scale: float, wait_ms: int, tail_args: list[str],
              timeout: float, ok: Callable[[bytes], bool], what: str,
              virtual_time: bool = True):
    """Try `--headless=new`, then old `--headless`; retry without the sandbox only when Chrome says it has none.

    Every run gets a private, short TMPDIR (removed afterwards, also after a kill) that holds the temporary
    profile and Chrome's singleton socket. Returns stdout of the first attempt for which ok(stdout) is true;
    raises ShotTimeout when a run is killed on timeout, ShotError (one line) otherwise.
    """
    global _needs_no_sandbox
    errors = []
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    for headless in ("--headless=new", "--headless"):
        no_sandbox = _needs_no_sandbox or root
        while True:
            run_dir = tempfile.mkdtemp(prefix="artifacts-chrome-", dir=_short_tmp_root())
            profile = os.path.join(run_dir, "profile")
            os.mkdir(profile, 0o700)
            env = {**paths.child_env(), "TMPDIR": run_dir}
            try:
                argv = [binary, *_base_flags(headless, profile, width, height, scale, wait_ms, no_sandbox,
                                             virtual_time), *tail_args]
                code, out, err = _run(argv, timeout, env)
            finally:
                shutil.rmtree(run_dir, ignore_errors=True)
            if ok(out):
                return out
            if not no_sandbox and any(m in err for m in _NO_SANDBOX_MARKERS):
                _needs_no_sandbox = no_sandbox = True
                continue
            detail = _summary(err)
            errors.append(f"{headless}: exit {code}, {what}" + (f" ({detail})" if detail else ""))
            break
    raise ShotError("; ".join(errors))


def _with_idle_fallback(run: Callable[[bool, float], bytes], wait_ms: int, timeout: float,
                        warnings: list | None) -> bytes:
    """Run with virtual time; when Chrome hangs because the page never goes network-idle, run once more in
    real time (load capped at wait_ms). Each run is bounded by wait_ms + GRACE_SECONDS."""
    bound = min(float(timeout), wait_ms / 1000 + GRACE_SECONDS)
    try:
        return run(True, bound)
    except ShotTimeout as first:
        try:
            out = run(False, bound)
        except ShotError as exc:
            raise ShotTimeout(f"{first}; real-time retry: {exc}") from None
    if warnings is not None:
        warnings.append(NOT_IDLE_WARNING)
    return out


def screenshot(url: str, out_path, width: int, height: int, scale: float = 1, wait_ms: int = 1500,
               timeout: float = 45, chrome: str | None = None, *, warnings: list | None = None) -> Path:
    """Take a PNG screenshot of `url` at width x height CSS px (PNG is width*scale x height*scale).

    A page that never goes network-idle is shot right after load; `warnings` (a list) then gets a note.
    """
    binary = _chrome_or_raise(chrome)
    out = Path(out_path).expanduser().absolute()
    out.parent.mkdir(parents=True, exist_ok=True)

    def written(_stdout: bytes) -> bool:
        try:
            with open(out, "rb") as fh:
                return fh.read(8) == PNG_SIGNATURE
        except OSError:
            return False

    try:
        out.unlink()
    except FileNotFoundError:
        pass
    def run(virtual_time: bool, bound: float) -> bytes:
        return _attempts(binary, width, height, scale, wait_ms, [f"--screenshot={out}", url], bound,
                         written, "no PNG written", virtual_time)

    try:
        _with_idle_fallback(run, wait_ms, timeout, warnings)
    except ShotTimeout as exc:
        raise ShotTimeout(f"screenshot failed for {url}: {exc}") from None
    except ShotError as exc:
        raise ShotError(f"screenshot failed for {url}: {exc}") from None
    return out


def print_pdf(url: str, out_path, wait_ms: int = 1500, timeout: float = 60, chrome: str | None = None, *,
              warnings: list | None = None) -> Path:
    """Print `url` to a PDF. Chrome honours the page's `@page size` and, with `print-color-adjust: exact`,
    its background colours; no header/footer is added. No bleed, crop marks or CMYK (RGB output)."""
    binary = _chrome_or_raise(chrome)
    out = Path(out_path).expanduser().absolute()
    out.parent.mkdir(parents=True, exist_ok=True)

    def written(_stdout: bytes) -> bool:
        try:
            with open(out, "rb") as fh:
                return fh.read(5) == PDF_SIGNATURE
        except OSError:
            return False

    with contextlib.suppress(FileNotFoundError):
        out.unlink()

    def run(virtual_time: bool, bound: float) -> bytes:
        return _attempts(binary, 1280, 800, 1, wait_ms, ["--no-pdf-header-footer", f"--print-to-pdf={out}", url],
                         bound, written, "no PDF written", virtual_time)

    try:
        _with_idle_fallback(run, wait_ms, timeout, warnings)
    except ShotTimeout as exc:
        raise ShotTimeout(f"pdf export failed for {url}: {exc}") from None
    except ShotError as exc:
        raise ShotError(f"pdf export failed for {url}: {exc}") from None
    return out


def dump_dom(url: str, wait_ms: int = 3000, timeout: float = 45, chrome: str | None = None,
             *, window_size: tuple[int, int] = (1440, 900),
             warnings: list | None = None) -> str:
    """Return the serialized DOM of `url` after `wait_ms` of virtual time.

    `window_size` sets the viewport so responsive, JS-driven layouts render for that size.
    A page that never goes network-idle (long-poll, SSE) is dumped right after load instead of failing;
    `warnings` (a list) then gets a note.
    """
    binary = _chrome_or_raise(chrome)

    def run(virtual_time: bool, bound: float) -> bytes:
        return _attempts(binary, window_size[0], window_size[1], 1, wait_ms, ["--dump-dom", url], bound,
                         lambda o: bool(o.strip()), "empty DOM", virtual_time)

    try:
        out = _with_idle_fallback(run, wait_ms, timeout, warnings)
    except ShotTimeout as exc:
        raise ShotTimeout(f"dump-dom failed for {url}: {exc}") from None
    except ShotError as exc:
        raise ShotError(f"dump-dom failed for {url}: {exc}") from None
    return out.decode("utf-8", "replace")
