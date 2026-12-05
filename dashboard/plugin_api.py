"""Dashboard backend of the artifacts plugin, mounted by Hermes at ``/api/plugins/design-review/``.

The dashboard imports this file as a standalone module (``import_user_code``), not as part of the
plugin package, so relative imports do not work here. The plugin's ``artifacts_core`` package is
located through ``__file__`` and loaded under a private module name; the plugin root is NOT put on
``sys.path``, so its ``cli.py`` / ``tools.py`` can never shadow Hermes' own modules of the same name.

Handlers are plain ``def``: FastAPI runs them in a worker thread, so starting the viewer server
(up to 8 s) never blocks the dashboard's event loop.

Routes (reached by the Webapp's Design page through ``ctx.rest``): ``GET /list`` (gallery data with
framed viewer URLs), ``POST /rescan`` (adopt new folders under the registered roots, then the
same answer as ``/list`` plus ``added``), ``GET /status`` (flat summary), ``POST /stop``.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = PLUGIN_ROOT / "artifacts_core"
CORE_NAME = "hermes_artifacts_dashboard_core"
START_COMMAND = "hermes artifacts open --no-browser"  # fallback when the plugin code cannot load
REMOTE_COMMAND = "hermes artifacts serve --tailnet"
STOP_COMMAND = "hermes artifacts stop"

router = APIRouter()
_load_lock = threading.Lock()


def core(submodule: str):
    """Import ``artifacts_core.<submodule>`` from this plugin under :data:`CORE_NAME`."""
    with _load_lock:
        if CORE_NAME not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                CORE_NAME, CORE_DIR / "__init__.py", submodule_search_locations=[str(CORE_DIR)])
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot load {CORE_DIR}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[CORE_NAME] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(CORE_NAME, None)
                raise
    return importlib.import_module(f"{CORE_NAME}.{submodule}")


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _count(value: Any, key: str) -> int:
    """``value[key]`` of a ``{total, answered|open}`` count as an int (0 for anything malformed)."""
    return _int(value.get(key)) if isinstance(value, dict) else 0


def _summaries(store, links, info: dict | None) -> list[dict[str, Any]]:
    """Flat rows for ``/status``: every count is a plain number, never a ``{total, ...}`` object."""
    out = []
    for s in store.list_payload()["artifacts"]:
        u = links.urls(s["id"], info=info) if info else {"local": None, "tailnet": None}
        decisions, comments = s.get("decisions"), s.get("comments")
        total, answered = _count(decisions, "total"), _count(decisions, "answered")
        out.append({"id": s["id"], "title": s["title"], "project": s["project"], "status": s["status"],
                    "screens": _int(s.get("screens")), "decisions": total,
                    "decisions_answered": answered, "decisions_pending": max(total - answered, 0),
                    "comments": _count(comments, "total"), "open_comments": _count(comments, "open"),
                    "missing": s["missing"], "url": u["local"]})
    return out


def _frame_url(links, path: str | None, info: dict | None) -> str | None:
    """``links.frame_url`` (framed, cross-site-safe viewer URL) or None; never raises."""
    fn = getattr(links, "frame_url", None)
    if not path or not info or not callable(fn):
        return None
    try:
        url = fn(path, info)
    except Exception:
        return None
    return url if isinstance(url, str) and url else None


def _tab_url(links, artifact_id: str, info: dict | None) -> str | None:
    if not info:
        return None
    try:
        return links.urls(artifact_id, info=info)["local"]
    except Exception:
        return None


def _list_rows(payload: dict, links, info: dict | None) -> list[dict[str, Any]]:
    rows = []
    for s in payload.get("artifacts") or []:
        row = dict(s)
        aid = str(s.get("id") or "")
        row["viewer_url"] = _frame_url(links, f"/a/{quote(aid, safe='')}", info) if aid else None
        row["cover_url"] = _frame_url(links, s.get("cover"), info)
        row["tab_url"] = _tab_url(links, aid, info) if aid else None
        rows.append(row)
    return rows


def _template_rows(payload: dict, links, info: dict | None) -> list[dict[str, Any]]:
    rows = []
    for t in payload.get("templates") or []:
        row = dict(t)
        project = str(t.get("project") or "")
        row["viewer_url"] = _frame_url(links, f"/t/{quote(project, safe='')}", info) if project else None
        rows.append(row)
    return rows


def _gallery(prefix_errors: list[str] | None = None) -> dict[str, Any]:
    empty: dict[str, Any] = {"running": False, "error": None, "command": START_COMMAND,
                             "artifacts": [], "projects": [], "templates": [], "stale_viewer": False}
    try:
        links = core("links")
        store = core("store")
    except Exception as exc:
        return {**empty, "error": f"plugin code failed to load: {exc}"}
    try:
        command = links.command_hint("start")
    except Exception:
        command = START_COMMAND
    errors: list[str] = list(prefix_errors or [])
    stale = False
    try:
        info = links.ensure_server()
    except Exception as exc:
        info = None
        errors.append(str(exc) or type(exc).__name__)
    if info is not None and not info.get("frame_token"):
        stale = True
        # A viewer started by older plugin code: healthy, reused, but it cannot be framed.
        errors.append("the running viewer is older than the Design page and cannot be embedded; "
                      "stop it and reload this page")
        try:
            command = links.command_hint("stop")
        except Exception:
            command = STOP_COMMAND
    fenced = bool(info is not None and not stale and info.get("fenced") and info.get("note"))
    if fenced:
        # Kept because a viewer page is open on it (an idle one was restarted by ensure_server).
        errors.append(str(info["note"]))
        try:
            command = links.command_hint("stop")
        except Exception:
            command = STOP_COMMAND
    try:
        payload = store.list_payload()
    except Exception as exc:
        errors.append(f"cannot list artifacts: {exc}")
        payload = {}
    if payload.get("error"):
        errors.append(str(payload["error"]))
    try:
        artifacts = _list_rows(payload, links, info)
        templates = _template_rows(payload, links, info)
    except Exception as exc:
        errors.append(f"cannot build the list: {exc}")
        artifacts, templates = [], []
    projects = [p for p in payload.get("projects") or [] if isinstance(p, str)]
    return {"running": info is not None, "error": "; ".join(errors) or None, "command": command,
            "artifacts": artifacts, "projects": projects, "templates": templates, "stale_viewer": stale,
            "fenced_viewer": fenced}


@router.get("/list")
def list_artifacts() -> dict[str, Any]:
    """Gallery data for the Design page: every artifact plus framed viewer/cover URLs (never raises)."""
    return _gallery()


@router.post("/rescan")
def rescan() -> dict[str, Any]:
    """Adopt new artifact folders under the registered roots (what the viewer's Rescan does), then answer
    like ``/list`` plus ``added`` (how many were adopted). Never raises."""
    errors: list[str] = []
    added = 0
    try:
        found = core("store").scan(None, errors=[])
        added = len(found) if isinstance(found, list) else 0
    except Exception as exc:
        errors.append(f"cannot rescan: {exc}")
    return {**_gallery(errors), "added": added}


@router.get("/status")
def status() -> dict[str, Any]:
    """Make sure the viewer server runs and describe it (never raises: errors come back as data)."""
    try:
        links = core("links")
        store = core("store")
    except Exception as exc:
        return {"running": False, "error": f"plugin code failed to load: {exc}", "command": START_COMMAND,
                "remote_command": REMOTE_COMMAND, "artifacts": []}
    try:
        # Under plugins.isolation: host the `hermes artifacts` command does not exist: hint what does.
        command, remote = links.command_hint("start"), links.command_hint("remote")
    except Exception:
        command, remote = START_COMMAND, REMOTE_COMMAND
    try:
        info = links.ensure_server()
    except Exception as exc:
        try:
            artifacts = _summaries(store, links, None)
        except Exception:
            artifacts = []
        return {"running": False, "error": str(exc), "command": command, "remote_command": remote,
                "artifacts": artifacts}
    roots = links.base_urls(info)
    try:
        artifacts = _summaries(store, links, info)
    except Exception as exc:
        artifacts, error = [], str(exc)
    else:
        error = None
    return {"running": True, "url": roots["local"], "tailnet_url": roots["tailnet"], "pid": info.get("pid"),
            "started": bool(info.get("spawned")), "artifacts": artifacts, "error": error,
            "remote_command": remote, "fenced": bool(info.get("fenced")), "note": info.get("note")}


@router.post("/stop")
def stop() -> dict[str, Any]:
    try:
        return core("links").stop_server()
    except Exception as exc:
        return {"stopped": False, "error": str(exc)}
