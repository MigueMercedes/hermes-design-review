"""Data directory, settings and safe file helpers (atomic JSON writes, file locks).

Nothing here is cached at import time: every call resolves the data dir again, so the
plugin follows the active Hermes profile and tests can point it at a temp dir.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator

APP_NAME = "design-review"
# The plugin id before a rename: its data dir moves to APP_NAME's on first load (no-op while they match).
LEGACY_APP_NAME = "artifacts"

DEFAULT_SETTINGS: dict[str, Any] = {
    "port": 8797,
    "host": "127.0.0.1",
    "language": "auto",
    "author": "",  # filled with $USER at load time
    "idle_exit_minutes": 120,
    "share_target": "telegram",
    "chrome_path": "",
    "extra_hosts": [],
    "kanban_dashboard_url": "http://127.0.0.1:9119",
    # How a submission reaches the agent besides the inbox: auto (comment on a linked card, plus notify_command
    # when set), kanban (also creates a card when none is linked: opt-in), command or off.
    "notify": "auto",
    "notify_command": "",  # run with the submission JSON on stdin (notify = command, or auto when set)
    # Pin comments alone (no «Send my changes») reach the agent too, after this many seconds without a new pin
    # (several pins arrive as one message). 0 = off. Same delivery as a verdict (`event: "comments"`).
    "pin_notify_seconds": 60,
    # A verdict with no new version (snapshot or `status review`) after this many minutes is announced once as
    # stalled (`event: "stalled"`); the longer limit applies once an agent read the feedback. 0 = off.
    "stale_after_minutes": 30,
    "stale_after_read_minutes": 90,
    # Prints the kanban board of a project; "{root}" becomes the repo root. Run without a shell. Empty: the
    # artifact's project slug is the board. Used only when `notify kanban` creates a card.
    "board_command": "",
}


def hermes_home() -> Path:
    """The active Hermes home, resolved at call time.

    Inside Hermes this is ``hermes_constants.get_hermes_home()`` (it follows the active profile);
    in the standalone server process ``$HERMES_HOME`` or ``~/.hermes``.
    """
    try:
        from hermes_constants import get_hermes_home  # type: ignore
    except ImportError:
        env = os.environ.get("HERMES_HOME")
        if env:
            return Path(env).expanduser()
        return Path.home() / ".hermes"
    return Path(get_hermes_home())


def data_dir(explicit: str | os.PathLike | None = None, *, create: bool = True) -> Path:
    """Resolve the plugin data dir.

    Order: explicit argument -> env ``ARTIFACTS_DATA_DIR`` -> Hermes'
    ``plugins.plugin_storage.plugin_data_dir("design-review")`` -> ``$HERMES_HOME/plugin-data/design-review``.
    """
    path: Path | None = None
    if explicit:
        path = Path(explicit).expanduser()
    elif os.environ.get("ARTIFACTS_DATA_DIR"):
        path = Path(os.environ["ARTIFACTS_DATA_DIR"]).expanduser()
    else:
        if APP_NAME != LEGACY_APP_NAME:
            migrate_legacy_data_dir(hermes_home() / "plugin-data")
        try:  # only importable inside a running Hermes
            from plugins.plugin_storage import plugin_data_dir  # type: ignore
        except ImportError:
            path = hermes_home() / "plugin-data" / APP_NAME
        else:
            # Errors (e.g. a deleted profile) propagate: never fall back to another profile's data.
            path = Path(plugin_data_dir(APP_NAME))
    path = path.absolute()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def migrate_legacy_data_dir(root: Path, *, old: str | None = None, new: str | None = None) -> bool:
    """Move ``<root>/<old>`` to ``<root>/<new>`` once, after the plugin id changed.

    Defaults: ``LEGACY_APP_NAME`` -> ``APP_NAME``. Moves only when the old dir exists and the new one is
    missing or an empty dir (Hermes may have created it); never merges and never raises. True when moved.
    """
    old = old or LEGACY_APP_NAME
    new = new or APP_NAME
    if old == new:
        return False
    src, dst = Path(root).absolute() / old, Path(root).absolute() / new
    try:
        if not src.is_dir():
            return False
        old_prefixes = {str(src), os.path.realpath(src)}
        if dst.is_symlink() or dst.exists():
            if dst.is_symlink() or not dst.is_dir() or any(dst.iterdir()):
                return False
            dst.rmdir()
        os.rename(src, dst)
    except OSError:  # another process won the race, or the dir is unreadable: keep the data where it is
        return False
    _rebase_registry(dst, old_prefixes)
    return True


def _rebase_registry(data: Path, old_prefixes: set[str]) -> None:
    """Point registry paths that lay under the moved data dir (e.g. default template folders) at ``data``.

    Best effort: a missing, unreadable or corrupt registry is left as it is.
    """
    new = str(data)

    def rebase(value: Any) -> Any:
        if isinstance(value, str):
            for old in old_prefixes:
                if value == old or value.startswith(old + os.sep):
                    return new + value[len(old):]
            return value
        if isinstance(value, list):
            return [rebase(v) for v in value]
        if isinstance(value, dict):
            return {k: rebase(v) for k, v in value.items()}
        return value

    try:
        with file_lock("registry", data):
            reg_path = data / "registry.json"
            try:
                reg = read_json(reg_path, None)
            except JSONFileError:
                return
            if not isinstance(reg, dict):
                return
            rebased = rebase(reg)
            if rebased != reg:
                atomic_write_json(reg_path, rebased)
    except OSError:
        pass


def registry_path(data: str | os.PathLike | None = None) -> Path:
    return data_dir(data) / "registry.json"


def settings_path(data: str | os.PathLike | None = None) -> Path:
    return data_dir(data) / "settings.json"


def server_json_path(data: str | os.PathLike | None = None) -> Path:
    return data_dir(data) / "server.json"


def server_log_path(data: str | os.PathLike | None = None) -> Path:
    return data_dir(data) / "server.log"


def versions_dir(artifact_id: str | None = None, data: str | os.PathLike | None = None) -> Path:
    base = data_dir(data) / "versions"
    return base / artifact_id if artifact_id else base


def inbox_dir(artifact_id: str | None = None, data: str | os.PathLike | None = None) -> Path:
    """Submissions of the reviewer's final button, one folder per artifact."""
    base = data_dir(data) / "inbox"
    return base / artifact_id if artifact_id else base


def shots_dir(artifact_id: str | None = None, data: str | os.PathLike | None = None) -> Path:
    base = data_dir(data) / "shots"
    return base / artifact_id if artifact_id else base


def templates_dir(project: str | None = None, data: str | os.PathLike | None = None) -> Path:
    base = data_dir(data) / "templates"
    if not project:
        return base
    if not safe_name(project):
        raise ValueError(f"invalid template project name: {project!r}")
    return base / project


def safe_name(name: str) -> bool:
    """True for a plain one-segment name (no separators, NUL, dot segments or absolute paths)."""
    return (isinstance(name, str) and bool(name) and name not in (".", "..")
            and not any(c in name for c in ("/", "\\", "\x00")))


def locks_dir(data: str | os.PathLike | None = None) -> Path:
    d = data_dir(data) / "locks"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------- locking / atomic IO


@contextlib.contextmanager
def file_lock(name: str, data: str | os.PathLike | None = None) -> Iterator[None]:
    """Exclusive inter-process (and inter-thread) lock ``<data>/locks/<name>.lock``.

    ``flock`` locks belong to the open file description, so two threads of one process that
    each open the lock file also exclude each other.
    """
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:120] or "lock"
    path = locks_dir(data) / f"{safe}.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def path_lock(target: str | os.PathLike, data: str | os.PathLike | None = None):
    """Lock keyed by an absolute folder/file path (kept in the data dir, never in the folder)."""
    key = hashlib.sha1(os.path.realpath(target).encode("utf-8", "surrogateescape")).hexdigest()[:20]
    return file_lock(f"p-{key}", data)


def atomic_write_bytes(path: str | os.PathLike, payload: bytes) -> None:
    """Write via a temp file in the same folder + ``os.replace`` (keeps the old file's mode).

    A symlink to an existing regular file is written through: the temp file sits next to the
    link's target and replaces the target, so the link (e.g. a shared decisions file) survives.
    A dangling link, or one to anything else, is replaced like a plain file.
    """
    path = Path(path)
    if path.is_symlink():
        real = Path(os.path.realpath(path))
        if real.is_file():
            path = real
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode if mode is not None else 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def atomic_write_text(path: str | os.PathLike, text: str) -> None:
    # newline="" semantics: the text is written exactly as given (no newline translation).
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: str | os.PathLike, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


class JSONFileError(ValueError):
    """A JSON file exists but cannot be read or parsed."""


class JSONReadError(JSONFileError):
    """The file could not be read (an OSError: permissions, EIO, too many open files...)."""


class JSONDecodeFileError(JSONFileError):
    """The file was read but is not valid JSON (or not valid UTF-8)."""


def read_json(path: str | os.PathLike, default: Any = None) -> Any:
    """Read JSON; ``default`` when missing; :class:`JSONReadError` / :class:`JSONDecodeFileError`
    (both :class:`JSONFileError`) when unreadable / corrupt."""
    try:
        raw_bytes = Path(path).read_bytes()
    except FileNotFoundError:
        return default
    except OSError as exc:
        raise JSONReadError(f"{path}: {exc}") from exc
    try:
        return json.loads(raw_bytes.decode("utf-8"))
    except ValueError as exc:  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise JSONDecodeFileError(f"{path}: {exc}") from exc


# --------------------------------------------------------------------------- settings


def default_settings() -> dict[str, Any]:
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    s["author"] = os.environ.get("USER") or os.environ.get("USERNAME") or "me"
    return s


def load_settings(data: str | os.PathLike | None = None) -> dict[str, Any]:
    """Defaults merged with ``<data>/settings.json`` (a corrupt file falls back to defaults)."""
    settings = default_settings()
    try:
        stored = read_json(settings_path(data), {})
    except JSONFileError:
        stored = {}
    if isinstance(stored, dict):
        for key, value in stored.items():
            if value is None:
                continue
            settings[key] = value
    if not settings.get("author"):
        settings["author"] = default_settings()["author"]
    return settings


def save_settings(updates: dict[str, Any], data: str | os.PathLike | None = None) -> dict[str, Any]:
    """Merge ``updates`` into the stored settings (``None`` removes a key); returns merged settings."""
    with file_lock("settings", data):
        path = settings_path(data)
        try:
            stored = read_json(path, {})
        except JSONFileError:
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        for key, value in updates.items():
            if value is None:
                stored.pop(key, None)
            else:
                stored[key] = value
        atomic_write_json(path, stored)
    return load_settings(data)


# --------------------------------------------------------------------------- child processes and the kanban fence

# Hermes marks processes an agent started (a kanban worker's or a delegate's children) with this variable and
# then refuses their kanban writes. The plugin only reads it; it never removes, changes or filters it.
FENCE_MARKER = "HERMES_DELEGATED_CHILD_CONTEXT"  # read only, never removed

FENCED_MSG = ("not posted: Hermes fences kanban writes from processes an agent started; "
              "post it from the agent with kanban_comment")


def child_env(env: dict | None = None) -> dict:
    """Environment for every process the plugin starts.

    Inside Hermes: upstream's ``delegated_child_subprocess_env`` (the documented spawn helper for
    integrations), which keeps a worker's or delegate's kanban fence and drops the worker identity.
    Outside Hermes: the environment, inherited unchanged. It never removes the fence.
    """
    base = dict(os.environ if env is None else env)
    try:
        from agent.delegation_context import delegated_child_subprocess_env  # type: ignore
    except ImportError:
        return base
    return delegated_child_subprocess_env(base)


def kanban_fenced() -> bool:
    """True when a ``hermes kanban`` write started by this process would be refused by Hermes's fence."""
    return bool(child_env().get(FENCE_MARKER))
