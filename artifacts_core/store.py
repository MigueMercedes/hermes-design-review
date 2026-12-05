"""Registry, manifests, adoption/scan, status and versions (spec section 3).

The registry lives in ``<data>/registry.json``; each artifact folder may carry an
``artifact.json`` manifest. Adopted folders have no manifest until their first mutation:
their metadata is inferred on every read so it never goes stale.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import os
import re
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterator

from . import comments as comments_mod
from . import decisions as decisions_mod
from . import flow, paths
from . import rounds as rounds_mod

SCHEMA = 1
STATUSES = ("draft", "review", "changes", "approved")
# What the reviewer chose when sending the answers. ``changes`` is the old name of ``revise``.
OUTCOMES = ("revise", "proceed", "approved")
LEGACY_VERDICTS = {"changes": "revise"}
VERDICTS = OUTCOMES + tuple(LEGACY_VERDICTS)
OUTCOME_STATUS = {"revise": "changes", "proceed": "approved", "approved": "approved"}


def active_profile() -> str:
    """Name of the Hermes profile running this code.

    ``$HERMES_PROFILE``, then ``$HERMES_PROFILE_NAME``, then the name in a ``.../profiles/<name>``
    Hermes home, else ``default``.
    """
    for env_name in ("HERMES_PROFILE", "HERMES_PROFILE_NAME"):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    try:
        home = paths.hermes_home()
    except Exception:  # a deleted profile or a broken Hermes import must not block a mutation
        return "default"
    if home.parent.name == "profiles" and home.name and not home.name.startswith("."):
        return home.name
    return "default"


def normalize_verdict(verdict: Any) -> str | None:
    """``revise``/``proceed``/``approved`` for any stored or sent verdict (``changes`` -> ``revise``)."""
    if not isinstance(verdict, str):
        return None
    verdict = LEGACY_VERDICTS.get(verdict, verdict)
    return verdict if verdict in OUTCOMES else None
GENERIC_DIRS = {"maquetas", "artifacts", "mockups", "prototypes"}
ID_SKIP_DIRS = GENERIC_DIRS | {"docs", "doc", "design", "designs"}
SCAN_SKIP = {"node_modules", "capturas", "assets", "src", "dist"}
SNAPSHOT_SKIP_DIRS = {"node_modules", "__pycache__"}
SNAPSHOT_MAX_BYTES = 200 * 1024 * 1024
DEFAULT_VIEWPORTS = {"desktop": [1440, 900], "mobile": [390, 844]}
MANIFEST = "artifact.json"
TEMPLATE_MANIFEST = "template.json"


class StoreError(Exception):
    code = "store_error"


class NotFound(StoreError):
    code = "not_found"


class ManifestError(StoreError):
    code = "manifest_corrupt"


class SnapshotTooLarge(StoreError):
    code = "snapshot_too_large"


class InvalidValue(StoreError, ValueError):
    code = "invalid"


class UnsafeFolder(InvalidValue):
    """The folder must not become an artifact (home dir, hidden dirs, Hermes home, no screens)."""

    code = "unsafe_folder"


class RegistryUnreadable(StoreError):
    """registry.json exists but cannot be read (I/O error): nothing is written."""

    code = "registry_unreadable"


KANBAN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
TEMPLATE_PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _iso_from_ts(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


# =========================================================================== registry


def _empty_registry() -> dict[str, Any]:
    return {"schema": SCHEMA, "artifacts": {}, "templates": {}, "roots": []}


def _normalize_registry(raw: Any) -> dict[str, Any]:
    reg = _empty_registry()
    if not isinstance(raw, dict):
        reg["_error"] = "registry.json is not an object"
        return reg
    for key, value in raw.items():
        reg[key] = value
    if not isinstance(reg.get("artifacts"), dict):
        reg["artifacts"] = {}
    if not isinstance(reg.get("templates"), dict):
        reg["templates"] = {}
    if not isinstance(reg.get("roots"), list):
        reg["roots"] = []
    reg["artifacts"] = {k: v for k, v in reg["artifacts"].items() if isinstance(v, dict) and v.get("path")}
    return reg


def load_registry(data: str | os.PathLike | None = None) -> dict[str, Any]:
    """The registry; never raises. A corrupt or unreadable file yields an empty registry with
    ``_error`` set."""
    try:
        raw = paths.read_json(paths.registry_path(data), None)
    except paths.JSONReadError as exc:
        reg = _empty_registry()
        reg["_error"] = f"registry.json cannot be read: {exc}"
        return reg
    except paths.JSONFileError as exc:
        reg = _empty_registry()
        reg["_error"] = f"registry.json is corrupt: {exc}"
        return reg
    if raw is None:
        return _empty_registry()
    return _normalize_registry(raw)


def _backup_corrupt_registry(path: Path) -> None:
    """Keep a corrupt registry.json for the owner (renamed aside) instead of overwriting it."""
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    with contextlib.suppress(OSError):
        os.replace(path, path.with_name(f"registry.json.corrupt-{stamp}"))


def _load_registry_for_write(data) -> dict[str, Any]:
    """The registry for a read-modify-write (call with the registry lock held).

    A read error is retried once and then raises :class:`RegistryUnreadable` (nothing is written);
    a file that is not valid JSON, or not an object, is moved aside first.
    """
    path = paths.registry_path(data)
    for attempt in (1, 2):
        try:
            raw = paths.read_json(path, None)
            break
        except paths.JSONReadError as exc:
            if attempt == 2:
                raise RegistryUnreadable(f"cannot read {path}: {exc}") from exc
            time.sleep(0.05)
        except paths.JSONDecodeFileError:
            _backup_corrupt_registry(path)
            raw = None
            break
    if raw is None:
        return _empty_registry()
    reg = _normalize_registry(raw)
    if reg.get("_error"):
        _backup_corrupt_registry(path)
        return _empty_registry()
    return reg


def _write_registry(reg: dict[str, Any], data) -> None:
    clean = {k: v for k, v in reg.items() if not k.startswith("_")}
    clean["schema"] = SCHEMA
    paths.atomic_write_json(paths.registry_path(data), clean)


def save_registry(reg: dict[str, Any], data: str | os.PathLike | None = None) -> None:
    """Replace the registry (locked, atomic). Prefer :func:`update_registry` for edits."""
    with paths.file_lock("registry", data):
        path = paths.registry_path(data)
        try:
            paths.read_json(path, None)
        except paths.JSONDecodeFileError:
            _backup_corrupt_registry(path)
        except paths.JSONReadError:
            pass
        _write_registry(reg, data)


@contextlib.contextmanager
def registry_txn(data: str | os.PathLike | None = None) -> Iterator[dict[str, Any]]:
    """Locked read-modify-write: ``with registry_txn() as reg: reg[...] = ...``.

    Raises :class:`RegistryUnreadable` (and writes nothing) when the file cannot be read.
    """
    with paths.file_lock("registry", data):
        reg = _load_registry_for_write(data)
        yield reg
        _write_registry(reg, data)


def update_registry(fn: Callable[[dict[str, Any]], Any], data: str | os.PathLike | None = None) -> Any:
    with registry_txn(data) as reg:
        return fn(reg)


def roots(data: str | os.PathLike | None = None) -> list[str]:
    return [r for r in load_registry(data).get("roots", []) if isinstance(r, str)]


def add_root(root: str | os.PathLike, data: str | os.PathLike | None = None) -> list[str]:
    root_s = str(Path(root).expanduser().absolute())

    def fn(reg):
        if root_s not in reg["roots"]:
            reg["roots"].append(root_s)
        return list(reg["roots"])

    return update_registry(fn, data)


def remove_root(root: str | os.PathLike, data: str | os.PathLike | None = None) -> list[str]:
    root_s = str(Path(root).expanduser().absolute())

    def fn(reg):
        reg["roots"] = [r for r in reg["roots"] if r != root_s]
        return list(reg["roots"])

    return update_registry(fn, data)


# --------------------------------------------------------------------------- templates


def register_template(project: str, path: str | os.PathLike, data: str | os.PathLike | None = None) -> dict:
    project = slugify(project)
    if not project:
        raise InvalidValue("project is required")
    entry = {"path": str(Path(path).expanduser().absolute())}

    def fn(reg):
        reg["templates"][project] = entry
        return entry

    return update_registry(fn, data)


def unregister_template(project: str, data: str | os.PathLike | None = None) -> bool:
    def fn(reg):
        return reg["templates"].pop(project, None) is not None

    return update_registry(fn, data)


def get_template_path(project: str, data: str | os.PathLike | None = None) -> Path | None:
    """Registered template folder, else ``<data>/templates/<project>`` when it exists.

    ``project`` must be a slug; anything else (an absolute path, ``..``) gives None.
    """
    if not isinstance(project, str) or not TEMPLATE_PROJECT_RE.fullmatch(project):
        return None
    entry = load_registry(data).get("templates", {}).get(project)
    if isinstance(entry, dict) and entry.get("path"):
        return Path(entry["path"])
    default = paths.templates_dir(project, data)
    if (default / TEMPLATE_MANIFEST).is_file():
        return default
    return None


def read_template_manifest(folder: str | os.PathLike) -> dict[str, Any] | None:
    """``template.json`` of a template folder (None when missing; ManifestError when corrupt)."""
    try:
        raw = paths.read_json(Path(folder) / TEMPLATE_MANIFEST, None)
    except paths.JSONFileError as exc:
        raise ManifestError(str(exc)) from exc
    if raw is not None and not isinstance(raw, dict):
        raise ManifestError(f"{folder}/{TEMPLATE_MANIFEST} is not an object")
    return raw


def list_templates(data: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    """``[{project, title, path, screens, updated, missing, error}]`` sorted by project."""
    found: dict[str, Path] = {}
    base = paths.templates_dir(None, data)
    if base.is_dir():
        for child in sorted(base.iterdir()):
            if child.is_dir() and (child / TEMPLATE_MANIFEST).is_file():
                found[child.name] = child
    for project, entry in load_registry(data).get("templates", {}).items():
        if isinstance(entry, dict) and entry.get("path"):
            found[project] = Path(entry["path"])
    out = []
    for project, folder in sorted(found.items()):
        item = {"project": project, "title": project.title(), "path": str(folder), "screens": 0,
                "updated": None, "missing": not folder.is_dir(), "error": None}
        try:
            tm = read_template_manifest(folder) or {}
            item["title"] = tm.get("title") or item["title"]
            item["updated"] = tm.get("updated")
            screens = tm.get("screens")
            item["screens"] = len(screens) if isinstance(screens, list) else len(flow._candidates(folder))
        except ManifestError as exc:
            item["error"] = str(exc)
        out.append(item)
    return out


# =========================================================================== inference


def _git_root(path: Path) -> Path | None:
    home = Path.home()
    for p in [path, *path.parents]:
        if p == home or p == Path(p.anchor):
            return None
        if (p / ".git").exists():
            return p
    return None


def _nearest_named(path: Path, skip: set[str]) -> str:
    for p in [path, *path.parents]:
        if p.name and p.name.lower() not in skip:
            return p.name
    return ""


def _project_slug(name: str) -> str:
    name = name.strip().lower()
    if name.endswith("-briefs"):
        name = name[: -len("-briefs")]
    return slugify(name)


def infer_project(path: str | os.PathLike, known_roots: list[str] | None = None) -> str:
    """Git repo root folder name; else first segment under a registered root; minus ``-briefs``."""
    p = Path(path).absolute()
    g = _git_root(p)
    if g is not None:
        return _project_slug(g.name)
    for root in sorted(known_roots or [], key=len, reverse=True):
        r = Path(root).absolute()
        try:
            rel = p.relative_to(r)
        except ValueError:
            continue
        return _project_slug(rel.parts[0] if rel.parts else r.name)
    parent = p.parent if p.name.lower() not in GENERIC_DIRS else p.parent.parent
    return _project_slug(_nearest_named(parent, ID_SKIP_DIRS)) or "misc"


def default_id(path: str | os.PathLike, project: str = "") -> str:
    """``<parent-or-project>-<folder>``; a folder named maquetas/artifacts/... uses its parent."""
    p = Path(path).absolute()
    if p.name.lower() in GENERIC_DIRS:
        return slugify(_nearest_named(p.parent, ID_SKIP_DIRS)) or slugify(project) or "artifact"
    parent = _nearest_named(p.parent, ID_SKIP_DIRS) or project
    return slugify(f"{parent}-{p.name}" if parent else p.name) or "artifact"


def unique_id(base: str, taken: set[str] | dict) -> str:
    base = slugify(base) or "artifact"
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


TITLE_PREFIX_RE = re.compile(r"^\s*maquetas?\b\s*[:·\-–—|]?\s*", re.IGNORECASE)


def _clean_title(title: str) -> str:
    title = TITLE_PREFIX_RE.sub("", title or "").strip()
    return title[:1].upper() + title[1:] if title else ""


def infer_title(path: str | os.PathLike) -> str:
    p = Path(path)
    index = p / "index.html"
    if index.is_file():
        t = _clean_title(flow.parse_page(flow.read_head(index)).title)
        if t:
            return t
    dfile = decisions_mod.find_file(p)
    if dfile is not None:
        try:
            with open(dfile, encoding="utf-8", errors="replace") as fh:
                for _ in range(200):
                    line = fh.readline()
                    if not line:
                        break
                    if line.lstrip("\ufeff").startswith("# "):
                        t = _clean_title(line.lstrip("\ufeff")[2:].strip())
                        if t:
                            return t
                        break
        except OSError:
            pass
    name = p.name if p.name.lower() not in GENERIC_DIRS else _nearest_named(p.parent, ID_SKIP_DIRS)
    return flow.humanize(name or p.name) or "Artifact"


def _top_files(path: Path) -> list[os.DirEntry]:
    try:
        return [e for e in os.scandir(path) if not e.name.startswith(".") and e.is_file(follow_symlinks=False)]
    except OSError:
        return []


def infer_created(path: str | os.PathLike) -> str:
    times = []
    for e in _top_files(Path(path)):
        if e.name.lower().endswith((".html", ".htm")):
            with contextlib.suppress(OSError):
                times.append(e.stat(follow_symlinks=False).st_mtime)
    ts = min(times) if times else _dt.datetime.now().timestamp()
    return _dt.date.fromtimestamp(ts).isoformat()


def infer_updated(path: str | os.PathLike) -> str | None:
    times = []
    for e in _top_files(Path(path)):
        with contextlib.suppress(OSError):
            times.append(e.stat(follow_symlinks=False).st_mtime)
    return _iso_from_ts(max(times)) if times else None


# =========================================================================== artifacts


class Artifact:
    """A registered artifact with its effective (stored + inferred) manifest."""

    def __init__(self, id: str, path: Path, entry: dict, manifest: dict, stored: bool,
                 error: str | None, missing: bool):
        self.id = id
        self.path = path
        self.entry = entry
        self.manifest = manifest
        self.stored = stored
        self.error = error
        self.missing = missing

    def __repr__(self) -> str:  # pragma: no cover
        return f"Artifact({self.id!r}, {str(self.path)!r})"

    @property
    def status(self) -> str:
        return self.manifest.get("status", "draft")

    def describe(self) -> dict[str, list]:
        if self.missing:
            return {"screens": [], "edges": []}
        return flow.describe(self.path, self.manifest)


def read_manifest(folder: str | os.PathLike) -> dict[str, Any] | None:
    """Stored ``artifact.json`` (None when absent; :class:`ManifestError` when unreadable)."""
    try:
        raw = paths.read_json(Path(folder) / MANIFEST, None)
    except paths.JSONFileError as exc:
        raise ManifestError(str(exc)) from exc
    if raw is not None and not isinstance(raw, dict):
        raise ManifestError(f"{Path(folder) / MANIFEST}: not an object")
    return raw


def _inferred(folder: Path, artifact_id: str, known_roots: list[str], project: str = "") -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "id": artifact_id,
        "title": infer_title(folder),
        "project": project or infer_project(folder, known_roots),
        "created": infer_created(folder),
        "status": "draft",
    }


def _live_versions(versions: Any, artifact_id: str, data) -> list:
    """Version entries whose snapshot exists under this id (a moved/copied/re-used id shows none
    that belong to another artifact)."""
    if not isinstance(versions, list):
        return []
    base = paths.versions_dir(artifact_id, data)
    return [v for v in versions if isinstance(v, dict) and isinstance(v.get("n"), int)
            and not isinstance(v.get("n"), bool) and (base / str(v["n"])).is_dir()]


def _effective(folder: Path, artifact_id: str, known_roots: list[str], missing: bool, project: str = "",
               data=None):
    if missing:
        base = {"schema": SCHEMA, "id": artifact_id, "title": flow.humanize(folder.name) or artifact_id,
                "project": project or infer_project(folder, known_roots), "created": None,
                "status": "draft", "viewports": dict(DEFAULT_VIEWPORTS), "versions": []}
        return base, False, None
    base = _inferred(folder, artifact_id, known_roots, project)
    error = None
    stored = None
    try:
        stored = read_manifest(folder)
    except ManifestError as exc:
        error = str(exc)
    manifest = dict(base)
    if stored:
        manifest.update(stored)
        for key in ("title", "project", "created"):
            if not manifest.get(key):
                manifest[key] = base[key]
        if isinstance(stored.get("id"), str) and slugify(stored["id"]) != artifact_id:
            manifest["versions"] = []  # a copied folder: those versions belong to the original id
    manifest["id"] = artifact_id
    if manifest.get("status") not in STATUSES:
        manifest["status"] = "draft"
    if not manifest.get("updated"):
        manifest["updated"] = infer_updated(folder)
    if not isinstance(manifest.get("viewports"), dict):
        manifest["viewports"] = dict(DEFAULT_VIEWPORTS)
    else:
        vp = dict(DEFAULT_VIEWPORTS)
        vp.update({k: v for k, v in manifest["viewports"].items() if isinstance(v, list) and len(v) == 2})
        manifest["viewports"] = vp
    manifest["versions"] = _live_versions(manifest.get("versions"), artifact_id, data)
    return manifest, stored is not None, error


def _artifact_from_entry(artifact_id: str, entry: dict, known_roots: list[str], data=None) -> Artifact:
    folder = Path(entry["path"])
    missing = not folder.is_dir()
    hint = entry.get("project") if isinstance(entry.get("project"), str) else ""
    manifest, stored, error = _effective(folder, artifact_id, known_roots, missing, hint, data)
    return Artifact(artifact_id, folder, entry, manifest, stored, error, missing)


def get(artifact_id: str, data: str | os.PathLike | None = None) -> Artifact:
    reg = load_registry(data)
    entry = reg["artifacts"].get(artifact_id)
    if not entry:
        raise NotFound(f"unknown artifact: {artifact_id}")
    return _artifact_from_entry(artifact_id, entry, reg.get("roots", []), data)


def all_artifacts(data: str | os.PathLike | None = None) -> list[Artifact]:
    reg = load_registry(data)
    out = []
    for artifact_id, entry in reg["artifacts"].items():
        try:
            out.append(_artifact_from_entry(artifact_id, entry, reg.get("roots", []), data))
        except Exception as exc:  # never let one entry break the list
            folder = Path(str(entry.get("path", "")))
            m = {"schema": SCHEMA, "id": artifact_id, "title": artifact_id, "project": "",
                 "created": None, "status": "draft", "viewports": dict(DEFAULT_VIEWPORTS), "versions": []}
            out.append(Artifact(artifact_id, folder, entry, m, False, f"{type(exc).__name__}: {exc}",
                                not folder.is_dir()))
    return out


def find_by_path(path: str | os.PathLike, data: str | os.PathLike | None = None) -> str | None:
    target = str(Path(path).expanduser().resolve())
    for artifact_id, entry in load_registry(data)["artifacts"].items():
        try:
            if str(Path(entry["path"]).resolve()) == target:
                return artifact_id
        except OSError:
            continue
    return None


def _validate_kanban(kanban: Any) -> dict | None:
    if kanban is None:
        return None
    if not isinstance(kanban, dict) or not kanban.get("board") or not kanban.get("task_id"):
        raise InvalidValue("kanban must be {board, task_id} or null")
    board, task_id = str(kanban["board"]), str(kanban["task_id"])
    if not valid_kanban_id(board) or not valid_kanban_id(task_id):
        raise InvalidValue("kanban board and task_id must be letters, digits, '_', '.' or '-'")
    return {"board": board, "task_id": task_id}


def valid_kanban_id(value: Any) -> bool:
    """A kanban board name or task id that is safe to pass as a command-line argument."""
    return isinstance(value, str) and KANBAN_ID_RE.fullmatch(value) is not None


def check_folder(folder: Path) -> None:
    """Raise :class:`UnsafeFolder` unless ``folder`` (resolved) may become an artifact.

    Refused: the filesystem root and the home directory itself, anything below a hidden
    (dot) directory of the home directory, anything inside the Hermes home, and a folder with
    no ``.html`` screen and no ``artifact.json``. Its files would be served by the viewer.
    Only hidden directories directly in the home directory count (``~/.ssh``, ``~/.config``);
    a hidden folder inside a project, such as ``.worktrees``, is allowed.
    """
    folder = Path(folder).resolve()
    if folder == Path(folder.anchor):
        raise UnsafeFolder(f"refusing to register the filesystem root: {folder}")
    with contextlib.suppress(OSError, RuntimeError):
        home = Path.home().resolve()
        if folder == home:
            raise UnsafeFolder(f"refusing to register the home directory itself: {folder}")
        if folder.is_relative_to(home) and folder.relative_to(home).parts[0].startswith("."):
            raise UnsafeFolder(f"refusing a folder inside a hidden directory of the home directory: {folder}")
    with contextlib.suppress(OSError, RuntimeError):
        hh = paths.hermes_home().resolve()
        if folder == hh or folder.is_relative_to(hh):
            raise UnsafeFolder(f"refusing a folder inside the Hermes home: {folder}")
    if not _has_html(folder) and not (folder / MANIFEST).is_file():
        raise UnsafeFolder(f"no .html screen in {folder}: write the screens first, then register it")


def _register(folder: Path, requested_id: str | None, data, *, project_hint: str = "",
              extra_roots: tuple = ()) -> tuple[str, bool]:
    """Register ``folder``; returns ``(id, created)``. Existing registrations are reused.

    The entry caches the inferred ``project`` (made with the scan roots, which may not be
    remembered) so later reads infer the same project.
    """
    check_folder(folder)
    stored_id = None
    with contextlib.suppress(ManifestError):
        m = read_manifest(folder)
        if m and isinstance(m.get("id"), str):
            stored_id = slugify(m["id"]) or None

    def fn(reg):
        for aid, entry in reg["artifacts"].items():
            try:
                if Path(entry["path"]).resolve() == folder:
                    return aid, False
            except OSError:
                continue
        if not requested_id and stored_id and stored_id in reg["artifacts"]:
            old = reg["artifacts"][stored_id]
            if not Path(str(old.get("path", ""))).is_dir():
                # the folder was moved or renamed: keep its id, versions and kanban link
                old["path"] = str(folder)
                return stored_id, True
        if requested_id:
            rid = slugify(requested_id)
            if not rid:
                raise InvalidValue("invalid id")
            if rid in reg["artifacts"]:
                raise InvalidValue(f"id already used: {rid}")
            aid = rid
        project = project_hint or infer_project(folder, list(reg.get("roots", [])) + list(extra_roots))
        if not requested_id:
            aid = unique_id(stored_id or default_id(folder, project), reg["artifacts"])
        reg["artifacts"][aid] = {"path": str(folder), "added": now_iso(), "project": project}
        return aid, True

    return update_registry(fn, data)


def adopt(path: str | os.PathLike, data: str | os.PathLike | None = None) -> str:
    """Register a folder WITHOUT writing anything into it; returns its id."""
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise NotFound(f"not a folder: {folder}")
    return _register(folder, None, data)[0]


def add(
    path: str | os.PathLike,
    *,
    title: str | None = None,
    project: str | None = None,
    id: str | None = None,
    kanban: dict | None = None,
    status: str | None = None,
    template: dict | None = None,
    data: str | os.PathLike | None = None,
    **extra: Any,
) -> Artifact:
    """Register a folder and write its ``artifact.json`` (given values win over inferred ones)."""
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise NotFound(f"not a folder: {folder}")
    if status is not None and status not in STATUSES:
        raise InvalidValue(f"status must be one of {', '.join(STATUSES)}")
    kanban = _validate_kanban(kanban) if kanban is not None else None
    artifact_id, _created = _register(folder, id, data, project_hint=slugify(project or ""))

    def fn(m):
        if title:
            m["title"] = str(title)
        if project:
            m["project"] = slugify(project)
        if kanban is not None:
            m["kanban"] = kanban
        if status:
            m["status"] = status
        if template is not None:
            m["template"] = template
        # who made it: a review with no linked card is still handed to this profile
        creator = active_profile()
        if creator and "created_by" not in m:
            m["created_by"] = {"profile": creator}
        for k, v in extra.items():
            if v is not None:
                m[k] = v

    return mutate(artifact_id, fn, data)


def remove(artifact_id: str, purge_versions: bool = False, data: str | os.PathLike | None = None) -> bool:
    def fn(reg):
        return reg["artifacts"].pop(artifact_id, None) is not None

    removed = update_registry(fn, data)
    if not removed:
        raise NotFound(f"unknown artifact: {artifact_id}")
    vdir = paths.versions_dir(artifact_id, data)
    if purge_versions:
        shutil.rmtree(vdir, ignore_errors=True)
    elif vdir.is_dir():
        # kept, but out of the way: a later artifact that gets the same id starts empty
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        with contextlib.suppress(OSError):
            os.replace(vdir, vdir.parent / f".removed-{artifact_id}-{stamp}-{os.getpid()}")
    return True


# --------------------------------------------------------------------------- scan


def _has_html(folder: Path) -> bool:
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.name.lower().endswith((".html", ".htm")) and not e.name.startswith((".", "_")) \
                        and e.is_file(follow_symlinks=False):
                    return True
    except OSError:
        pass
    return False


def _skip_name(name: str) -> bool:
    return name.startswith((".", "_")) or name.lower() in SCAN_SKIP


def _is_own_plugin(folder: Path) -> bool:
    return (folder / "plugin.yaml").is_file() or (folder / "artifacts_core").is_dir()


def find_candidates(root: str | os.PathLike, max_depth: int = 6, data: str | os.PathLike | None = None) -> list[Path]:
    root_p = Path(root).expanduser().absolute()
    data_p = paths.data_dir(data).resolve()
    out: list[Path] = []

    def subdirs(folder: Path) -> list[Path]:
        try:
            return sorted(
                Path(e.path) for e in os.scandir(folder)
                if e.is_dir(follow_symlinks=False) and not _skip_name(e.name) and _utf8_name(e.name)
            )
        except OSError:
            return []

    def walk(folder: Path, depth: int) -> None:
        try:
            if folder.resolve() == data_p:
                return
        except OSError:
            return
        if (folder / MANIFEST).is_file():
            out.append(folder)
            return
        children = subdirs(folder)
        if folder.name.lower() in GENERIC_DIRS and not _is_own_plugin(folder):
            qualifying = [c for c in children if _has_html(c) or (c / MANIFEST).is_file()]
            if qualifying:
                out.extend(qualifying)
            elif _has_html(folder):
                out.append(folder)
                return
            # keep looking deeper in children that did not qualify
            for c in children:
                if c not in qualifying and depth < max_depth:
                    walk(c, depth + 1)
            return
        if depth >= max_depth:
            return
        for c in children:
            walk(c, depth + 1)

    if root_p.is_dir() and not root_p.is_symlink():
        walk(root_p, 0)
    seen, unique = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def _utf8_name(name: str) -> bool:
    """False for a file name that is not valid UTF-8 (it could not be stored or served)."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def scan(scan_roots: list[str | os.PathLike] | None = None, max_depth: int = 6,
         data: str | os.PathLike | None = None, errors: list | None = None) -> list[dict[str, str]]:
    """Adopt every candidate folder under ``scan_roots`` (default: registered roots).

    Returns what it newly adopted: ``[{"id", "path"}]``. A folder that cannot be adopted is
    skipped; pass ``errors=[]`` to collect ``{"path", "error"}`` for each one.
    """
    if scan_roots is None:
        scan_roots = roots(data)
    adopted = []
    for root in scan_roots:
        for folder in find_candidates(root, max_depth, data):
            try:
                folder = folder.resolve()
                aid, created = _register(folder, None, data,
                                         extra_roots=(str(Path(root).expanduser().absolute()),))
            except RegistryUnreadable:
                raise
            except (StoreError, OSError, UnicodeError) as exc:
                if errors is not None:
                    errors.append({"path": str(folder), "error": str(exc)})
                continue
            if created:
                adopted.append({"id": aid, "path": str(folder)})
    return adopted


# --------------------------------------------------------------------------- mutations


def _manifest_lock(folder: Path, data):
    return paths.path_lock(folder / MANIFEST, data)


def _mutate_locked(art: Artifact, fn: Callable[[dict], Any], data) -> Any:
    folder = art.path
    stored = read_manifest(folder)  # raises ManifestError: never overwrite a file we cannot read
    reg_roots = roots(data)
    hint = art.entry.get("project") if isinstance(art.entry.get("project"), str) else ""
    if stored is None:
        m = _inferred(folder, art.id, reg_roots, hint)
    else:
        m = dict(stored)
        base = None
        for key in ("schema", "title", "project", "created", "status"):
            if not m.get(key):
                base = base or _inferred(folder, art.id, reg_roots, hint)
                m[key] = base[key]
    if stored is not None and isinstance(stored.get("id"), str) and slugify(stored["id"]) != art.id:
        m.pop("versions", None)  # copied from another artifact: its versions are not ours
    m["id"] = art.id
    result = fn(m)
    m["updated"] = now_iso()
    paths.atomic_write_json(folder / MANIFEST, m)
    return result


def mutate(artifact_id: str, fn: Callable[[dict], Any], data: str | os.PathLike | None = None) -> Artifact:
    """Apply ``fn(manifest)`` to the stored manifest (written lazily for adopted folders)."""
    art = get(artifact_id, data)
    if art.missing:
        raise NotFound(f"folder is missing: {art.path}")
    with _manifest_lock(art.path, data):
        _mutate_locked(art, fn, data)
    return get(artifact_id, data)


def update_meta(artifact_id: str, changes: dict[str, Any], data: str | os.PathLike | None = None) -> Artifact:
    """PATCH semantics for ``title``, ``project``, ``layout``, ``kanban``, ``status``."""
    clean: dict[str, Any] = {}
    if "title" in changes:
        if not isinstance(changes["title"], str) or not changes["title"].strip():
            raise InvalidValue("title must be a non-empty string")
        clean["title"] = changes["title"].strip()
    if "project" in changes:
        if not isinstance(changes["project"], str) or not slugify(changes["project"]):
            raise InvalidValue("project must be a non-empty string")
        clean["project"] = slugify(changes["project"])
    if "layout" in changes:
        layout = changes["layout"]
        if layout is None:
            layout = {}
        if not isinstance(layout, dict):
            raise InvalidValue("layout must be an object {key: [x, y]}")
        out = {}
        for k, v in layout.items():
            if (not isinstance(v, (list, tuple)) or len(v) != 2
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                raise InvalidValue(f"layout[{k!r}] must be [x, y]")
            out[str(k)] = [v[0], v[1]]
        clean["layout"] = out
    if "kanban" in changes:
        clean["kanban"] = _validate_kanban(changes["kanban"])
    status = changes.get("status")
    if "status" in changes and status not in STATUSES:
        raise InvalidValue(f"status must be one of {', '.join(STATUSES)}")

    art = get(artifact_id, data)
    if art.missing:
        raise NotFound(f"folder is missing: {art.path}")
    with _manifest_lock(art.path, data):
        art = get(artifact_id, data)  # re-read under the lock: concurrent callers see each other
        if status == "review" and art.status == "changes":
            missing = rounds_mod.needs_reply(art.manifest)
            if missing:
                raise InvalidValue(
                    "the reviewer wrote an answer in " + ", ".join(missing) + " and it has no reply yet: run "
                    "`hermes artifacts reply-decision <id> <key> --status done|not_done|no_fit|explained -m \"<what changed "
                    "or why not>\" [--screen 2-x.html]` for each one (artifacts_update decision_replies), then "
                    "move it to review again")
        if status == "review":
            long = decisions_mod.long_open_blocks(decisions_mod.load(art.path))
            if long:
                raise InvalidValue(
                    "decisions too long for the reviewer to read quickly: "
                    + "; ".join(f"{k}: {', '.join(p)}" for k, p in long.items())
                    + f". Limits: question {decisions_mod.QUESTION_WORDS} words, context "
                    f"{decisions_mod.CONTEXT_WORDS}, each option {decisions_mod.OPTION_WORDS}, intro {decisions_mod.INTRO_WORDS}. Shorten them, then "
                    "move it to review again")
        if status == "review" and art.status != "review":
            _snapshot_locked(art, "", "review", data)
            art = get(artifact_id, data)

        def fn(m):
            for k, v in clean.items():
                if k == "kanban" and v is None:
                    m.pop("kanban", None)
                elif k == "layout" and not v:
                    m.pop("layout", None)
                else:
                    m[k] = v
            if status:
                m["status"] = status
            if status == "review":
                handoff = current_handoff()
                if handoff:
                    m["handoff"] = handoff
                else:
                    m.pop("handoff", None)

        _mutate_locked(art, fn, data)
    return get(artifact_id, data)


def add_decision_reply(artifact_id: str, key: str, status: str, text: str, screens: list[str] | None = None,
                       data: str | os.PathLike | None = None) -> dict[str, Any]:
    """Record the agent's reply to the reviewer's written answer of decision ``key``."""
    box: dict[str, Any] = {}

    def fn(m):
        try:
            box["reply"] = rounds_mod.add_reply(m, key, status, text, screens, now_iso())
        except rounds_mod.RoundsError as exc:
            raise InvalidValue(str(exc)) from None

    mutate(artifact_id, fn, data)
    _refresh_resolved(artifact_id, data)
    return box["reply"]


def _refresh_resolved(artifact_id: str, data=None) -> None:
    """Keep the «Resueltas» section of decisions.md in step with the rounds, replies and versions."""
    art = get(artifact_id, data)
    if art.missing:
        return
    doc = decisions_mod.load(art.path)
    if not doc.exists:
        return
    decisions_mod.set_resolved(art.path, rounds_mod.resolved_entries(doc, art.manifest), data)


# Where the agent that hands an artifact over is running, so a delivery command (``notify_command``) can wake that
# same session when no ``wait`` is listening. Only ids of the local session; never sent anywhere by the plugin.
HANDOFF_ENV = ("CLAUDE_CODE_SESSION_ID", "HERMES_SESSION_ID", "HERDR_PANE_ID", "TMUX_PANE")


def _session_env(name: str) -> str:
    try:  # inside the Hermes gateway the session id is per task, not in os.environ
        from gateway.session_context import get_session_env  # type: ignore
        value = get_session_env(name, "")
        if value:
            return str(value)
    except Exception:
        pass
    return os.environ.get(name, "")


def current_handoff() -> dict[str, Any] | None:
    env = {k: v for k in HANDOFF_ENV for v in [_session_env(k)] if v}
    if not env:
        return None
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    return {"at": now_iso(), "cwd": cwd, "env": env}


def set_status(artifact_id: str, status: str, data: str | os.PathLike | None = None) -> Artifact:
    return update_meta(artifact_id, {"status": status}, data)


def set_review(artifact_id: str, verdict: str, note: str = "", author: str = "",
               data: str | os.PathLike | None = None) -> Artifact:
    """Store the verdict, set the status and take a snapshot labelled with the verdict."""
    outcome = normalize_verdict(verdict)
    if outcome is None:
        raise InvalidValue("verdict must be 'revise', 'proceed' or 'approved' (or the old 'changes')")
    verdict = outcome
    art = get(artifact_id, data)
    if art.missing:
        raise NotFound(f"folder is missing: {art.path}")
    with _manifest_lock(art.path, data):
        # size check first: a refused snapshot must not leave the verdict half-saved
        _snapshot_files(art.path)

        doc = decisions_mod.load(art.path) if verdict in ("revise", "proceed") else None

        def fn(m):
            m["review"] = {"verdict": verdict, "note": note or "", "at": now_iso(), "author": author or ""}
            m["status"] = OUTCOME_STATUS[verdict]
            if doc is not None and doc.exists:  # «revise»/«proceed» close the round: answered decisions leave the panel
                rounds_mod.close_round(m, doc)

        _mutate_locked(get(artifact_id, data), fn, data)
        entry = _snapshot_locked(get(artifact_id, data), verdict, OUTCOME_STATUS[verdict], data)
        def stamp(m):
            rounds_mod.stamp_closed(m, entry["n"])
            if isinstance(m.get("review"), dict):
                m["review"]["version"] = entry["n"]  # the version this verdict saved; later ones are the agent's work

        _mutate_locked(get(artifact_id, data), stamp, data)
        _refresh_resolved(artifact_id, data)
    return get(artifact_id, data)


# --------------------------------------------------------------------------- versions


def _snapshot_walk(folder: Path):
    """Yield (src_path, rel_path) of files to snapshot; symlinks and dot-dirs are skipped."""
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d not in SNAPSHOT_SKIP_DIRS
            and not os.path.islink(os.path.join(dirpath, d))
        )
        for name in sorted(filenames):
            src = Path(dirpath) / name
            if src.is_symlink() or (name.startswith(".") and name.endswith(".tmp")):
                continue
            yield src, src.relative_to(folder)


def _next_version_number(art: Artifact, data) -> int:
    nums = [v.get("n") for v in art.manifest.get("versions", []) if isinstance(v, dict)]
    vdir = paths.versions_dir(art.id, data)
    if vdir.is_dir():
        for child in vdir.iterdir():
            if child.name.isdigit():
                nums.append(int(child.name))
    nums = [n for n in nums if isinstance(n, int)]
    return (max(nums) if nums else 0) + 1


def _snapshot_files(folder: Path) -> list[tuple[Path, Path]]:
    """Files a snapshot would copy; raises :class:`SnapshotTooLarge` over the size cap."""
    files = list(_snapshot_walk(folder))
    total = 0
    for src, _rel in files:
        with contextlib.suppress(OSError):
            total += src.stat().st_size
        if total > SNAPSHOT_MAX_BYTES:
            raise SnapshotTooLarge(
                f"the folder is larger than {SNAPSHOT_MAX_BYTES // (1024 * 1024)} MB; "
                "move heavy files (videos, captures) out of it before saving a version"
            )
    return files


def _copy_or_link(src: Path, dst: Path, prev: Path | None) -> None:
    """Copy ``src``; hard-link the previous version's copy instead when the file is unchanged
    (same size and mtime), so repeated snapshots of the same folder cost no disk."""
    if prev is not None:
        try:
            a, b = src.stat(), os.stat(prev, follow_symlinks=False)
            if (os.path.isfile(prev) and not os.path.islink(prev) and a.st_size == b.st_size
                    and a.st_mtime_ns == b.st_mtime_ns):
                os.link(prev, dst)
                return
        except OSError:
            pass
    shutil.copy2(src, dst, follow_symlinks=False)


def _snapshot_locked(art: Artifact, label: str, status: str | None, data) -> dict[str, Any]:
    files = _snapshot_files(art.path)
    n = _next_version_number(art, data)
    vdir = paths.versions_dir(art.id, data)
    vdir.mkdir(parents=True, exist_ok=True)
    prev_n = max((int(c.name) for c in vdir.iterdir() if c.name.isdigit() and c.is_dir()), default=0)
    prev_dir = vdir / str(prev_n) if prev_n else None
    tmp = vdir / f".{n}.tmp-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        for src, rel in files:
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            _copy_or_link(src, dst, prev_dir / rel if prev_dir is not None else None)
        tmp.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, vdir / str(n))
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    entry = {"n": n, "at": now_iso(), "label": label or "", "status": status or art.status}
    touched = _touched_screens(files, prev_dir) if prev_dir is not None else []

    def fn(m):
        versions = m.get("versions") if isinstance(m.get("versions"), list) else []
        versions.append(entry)
        m["versions"] = versions
        if prev_dir is not None:
            changes = rounds_mod.changes_for(touched, m, n, decisions_mod.load(art.path))
            if changes["screens"] or changes["replies"] or changes.get("resolved"):
                entry["changes"] = changes

    _mutate_locked(art, fn, data)
    _refresh_resolved(art.id, data)
    return entry


def _touched_screens(files: list, prev_dir: Path) -> list[dict[str, str]]:
    """Screens (``.html``) that are new, changed or gone compared with the previous version."""
    out, now = [], set()
    for src, rel in files:
        if rel.suffix.lower() != ".html":
            continue
        name = rel.as_posix()
        now.add(name)
        old = prev_dir / rel
        if not old.is_file():
            out.append({"file": name, "kind": "new"})
            continue
        try:
            same = src.stat().st_size == old.stat().st_size and src.read_bytes() == old.read_bytes()
        except OSError:
            same = True
        if not same:
            out.append({"file": name, "kind": "changed"})
    for old in sorted(prev_dir.rglob("*.html")):
        name = old.relative_to(prev_dir).as_posix()
        if name not in now and not any(part.startswith(".") for part in old.relative_to(prev_dir).parts):
            out.append({"file": name, "kind": "removed"})
    return out


def snapshot(artifact_id: str, label: str = "", status: str | None = None,
             data: str | os.PathLike | None = None) -> dict[str, Any]:
    """Copy the folder to ``<data>/versions/<id>/<n>/`` and append it to ``versions``."""
    art = get(artifact_id, data)
    if art.missing:
        raise NotFound(f"folder is missing: {art.path}")
    with _manifest_lock(art.path, data):
        return _snapshot_locked(get(artifact_id, data), str(label or ""), status, data)


def versions(artifact_id: str, data: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    return list(get(artifact_id, data).manifest.get("versions", []))


def version_dir(artifact_id: str, n: int | str, data: str | os.PathLike | None = None) -> Path:
    """Snapshot folder of version ``n``; it must be listed in this artifact's manifest."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise NotFound(f"unknown version: {n}") from None
    d = paths.versions_dir(artifact_id, data) / str(n)
    listed = {v.get("n") for v in get(artifact_id, data).manifest.get("versions", []) if isinstance(v, dict)}
    if n < 1 or n not in listed or not d.is_dir():
        raise NotFound(f"unknown version: {n}")
    return d


# =========================================================================== summaries


def counts(folder: Path, manifest: dict | None = None) -> dict[str, dict[str, int]]:
    out = {"decisions": {"total": 0, "answered": 0}, "comments": {"total": 0, "open": 0}}
    try:
        doc = decisions_mod.load(folder)
        closed = rounds_mod.closed_map(manifest)  # decisions of a closed round are not pending
        open_blocks = [b for b in doc.blocks if b.answerable and b.key not in closed]
        out["decisions"] = {"total": len(open_blocks), "answered": sum(1 for b in open_blocks if b.answered)}
    except (OSError, decisions_mod.DecisionsError):
        pass
    out["comments"] = comments_mod.counts(folder)
    return out


def file_url(prefix: str, key: str) -> str:
    """URL of a screen key under ``prefix`` (``/a/<id>/f/``), quoting the path part only."""
    from urllib.parse import quote

    cut = len(key)
    for ch in "?#":
        i = key.find(ch)
        if i != -1:
            cut = min(cut, i)
    return prefix + quote(key[:cut], safe="/") + key[cut:]


def summary(art: Artifact) -> dict[str, Any]:
    m = art.manifest
    template = m.get("template")
    item: dict[str, Any] = {
        "id": art.id,
        "title": m.get("title") or art.id,
        "project": m.get("project") or "",
        "status": m.get("status", "draft"),
        "created": m.get("created"),
        "updated": m.get("updated"),
        "path": str(art.path),
        "missing": art.missing,
        "kanban": m.get("kanban") if isinstance(m.get("kanban"), dict) else None,
        "cover": None,
        "screens": 0,
        "decisions": {"total": 0, "answered": 0},
        "comments": {"total": 0, "open": 0},
        "versions": len(m.get("versions") or []),
        "template": template.get("project") if isinstance(template, dict) else (template or None),
        "error": art.error,
    }
    if art.missing:
        return item
    try:
        described = art.describe()
        item["screens"] = len(described["screens"])
        if described["screens"]:
            item["cover"] = file_url(f"/a/{art.id}/f/", described["screens"][0]["key"])
        item.update(counts(art.path, art.manifest))
    except Exception as exc:  # report per entry, never break the list
        item["error"] = (item["error"] + "; " if item["error"] else "") + f"{type(exc).__name__}: {exc}"
    return item


def _sort_ts(value: Any) -> float:
    """POSIX timestamp of an ISO date/datetime (naive = local time); unparsable values sort last."""
    if not isinstance(value, str) or not value.strip():
        return float("-inf")
    try:
        dt = _dt.datetime.fromisoformat(value.strip())
    except ValueError:
        return float("-inf")
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def list_payload(data: str | os.PathLike | None = None) -> dict[str, Any]:
    reg = load_registry(data)
    items = [summary(a) for a in all_artifacts(data)]
    items.sort(key=lambda x: _sort_ts(x.get("updated")), reverse=True)
    templates = [
        {"project": t["project"], "title": t["title"], "path": t["path"], "screens": t["screens"]}
        for t in list_templates(data)
    ]
    projects = sorted({i["project"] for i in items if i["project"]} | {t["project"] for t in templates})
    payload: dict[str, Any] = {"artifacts": items, "projects": projects, "templates": templates}
    if reg.get("_error"):
        payload["error"] = reg["_error"]
    return payload
