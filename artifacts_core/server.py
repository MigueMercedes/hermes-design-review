"""Local HTTP server: viewer shell, static files, JSON API and SSE live reload (spec section 6).

Security model (loopback / tailnet only, no accounts):
- every request must carry an allowed ``Host`` header (DNS-rebinding guard);
- every non-GET request needs ``X-Artifacts-Token`` + ``Content-Type: application/json`` and a
  body of at most 1 MB;
- cross-site subresource/frame requests are refused, except under two token prefixes:
  ``/ft/<frame token>/``: the Hermes Webapp embeds the viewer in a sandboxed iframe without
  ``allow-same-origin`` (opaque origin, every request cross-site with ``Origin: null``). Only those framed
  requests, with a valid frame token (a second random secret, separate from the mutation token), get
  ``Access-Control-Allow-Origin: null`` (never ``*``, never a reflected origin) and
  ``Referrer-Policy: no-referrer``; mutations still need ``X-Artifacts-Token``.
  ``/sf/<screen token>/``: mockup screens. Every artifact, version and template file is served with
  ``Content-Security-Policy: sandbox allow-scripts allow-forms`` (an opaque origin: a screen's script
  cannot reach the viewer page, its write token or the same-origin API) plus a source list that keeps
  its loads on this server. A sandboxed screen's own loads arrive cross-site too, so the viewer frames
  screens under this prefix, guarded by a third random secret, the screen token. It serves GET/HEAD of
  those files and the probe script only: never the shell, the API or other viewer files. An HTML or SVG
  file navigated to outside it is redirected into it (and always when asked under ``/ft/``), so no screen
  ever runs at an address that holds the frame token. HTML served under it gets the probe script
  (web/probe.js), which answers the viewer over postMessage. No other response carries CORS headers;
- static files are confined to their base folder (resolve + is_relative_to), dot segments are
  refused, only an allow-list of extensions is served, and manifests go through the API only.
"""

from __future__ import annotations

import datetime as _dt
import hmac
import html
import ipaddress
import json
import os
import queue
import re
import secrets
import select
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import comments as comments_mod
from . import decisions as decisions_mod
from . import flow, i18n, paths, store
from . import rounds as rounds_mod
from . import notify as notify_mod

NAME = "artifacts"
VERSION = "0.1.0"
MAX_BODY = 1024 * 1024
PING_SECONDS = 20.0
WATCH_INTERVAL = 0.7
WATCH_MAX_FILES = 2000
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SOCKET_TIMEOUT = 30.0  # idle keep-alive and half-sent requests are dropped after this
MAX_STREAMS = 32  # open live-reload (SSE) streams; more get 503
TAILNET_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
LOG_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
FRAME_SEG = "ft"  # /ft/<frame token>/<viewer path>: requests from the sandboxed Webapp frame
SCREEN_SEG = "sf"  # /sf/<screen token>/<file route>: mockup screens in their sandboxed frames
FRAME_LOG_RE = re.compile(r"/(ft|sf)/[^/\s?\"']*")
PROBE_FILE = "probe.js"  # web/probe.js: injected into HTML served under /sf (see Handler.serve_file)
SCREEN_DOC_EXTS = {".html", ".htm", ".svg"}  # file types a browser runs as a document (scripts included)
HEAD_RE = re.compile(rb"<head(?:\s[^>]*)?>", re.IGNORECASE)
HTML_RE = re.compile(rb"<html(?:\s[^>]*)?>", re.IGNORECASE)
DOCTYPE_RE = re.compile(rb"\A(?:\xef\xbb\xbf)?\s*(?:<!--.*?-->\s*)*<!doctype[^>]*>", re.IGNORECASE | re.DOTALL)
# Remote font stylesheets and files a frozen template may keep (see templates.FONT_HOSTS); nothing else
# outside this server is allowed by the screen policy.
FONT_SOURCES = ("https://fonts.googleapis.com", "https://fonts.gstatic.com", "https://use.typekit.net",
                "https://p.typekit.net", "https://fonts.bunny.net", "https://use.fontawesome.com")
CORS_METHODS = "GET, HEAD, POST, PATCH, PUT, DELETE"
CORS_HEADERS = "X-Artifacts-Token, Content-Type"

TEXT_TYPES = {
    ".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "text/javascript",
    ".mjs": "text/javascript", ".json": "application/json", ".svg": "image/svg+xml",
    ".txt": "text/plain",
}
BINARY_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".ico": "image/x-icon", ".avif": "image/avif", ".woff": "font/woff",
    ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf", ".mp4": "video/mp4",
    ".webm": "video/webm", ".eot": "application/vnd.ms-fontobject", ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".pdf": "application/pdf",
}
BLOCKED_FILES = {"artifact.json", "comments.json"}
# Served only from a subfolder of an artifact/template, never from its root (where manifests,
# notes and tokens a folder may hold live).
SUBFOLDER_ONLY = {".json", ".txt"}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", **extra: Any):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code
        self.extra = extra


class BindRefused(ValueError):
    """A listen address that is neither loopback nor tailnet, without ``allow_lan``."""


def address_kind(host: str) -> str:
    """``loopback``, ``tailnet`` or ``lan`` (anything else, including 0.0.0.0 and ::)."""
    h = (host or "").strip().strip("[]").lower()
    if h == "localhost":
        return "loopback"
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        return "lan"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "loopback"
    if any(ip in net for net in TAILNET_NETS if net.version == ip.version):
        return "tailnet"
    return "lan"


def clean_log(msg: str) -> str:
    """Replace terminal control characters (ESC, BEL, C1...) except newline and tab."""
    return LOG_CONTROL_RE.sub("?", msg)


class AlreadyRunning(RuntimeError):
    def __init__(self, url: str, info: dict):
        super().__init__(f"another artifacts server is already running at {url}")
        self.url = url
        self.info = info


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def content_type_for(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in TEXT_TYPES:
        return TEXT_TYPES[ext] + "; charset=utf-8"
    return BINARY_TYPES.get(ext)


def pid_alive(pid: Any) -> bool:
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def _host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def health_check(host: str, port: int, timeout: float = 1.5) -> dict | None:
    url = f"http://{_host_for_url(host)}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (loopback only)
            data = json.loads(resp.read(65536).decode("utf-8"))
            return data if isinstance(data, dict) and data.get("name") == NAME else None
    except Exception:
        return None


def running_server(data: str | os.PathLike | None = None) -> dict | None:
    """``server.json`` contents when its pid is alive AND it answers ``/api/health``."""
    try:
        info = paths.read_json(paths.server_json_path(data), None)
    except paths.JSONFileError:
        return None
    if not isinstance(info, dict) or not pid_alive(info.get("pid")):
        return None
    try:
        port = int(info.get("port"))
    except (TypeError, ValueError):
        return None
    if health_check(info.get("host") or "127.0.0.1", port) is None:
        return None
    return info


# =========================================================================== live reload


class Watcher(threading.Thread):
    """Polls the mtimes of one artifact folder while it has subscribers."""

    def __init__(self, hub: "EventHub", artifact_id: str, folder: Path):
        super().__init__(name=f"watch-{artifact_id}", daemon=True)
        self.hub = hub
        self.artifact_id = artifact_id
        self.folder = folder
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.state = self._scan()

    def _scan(self) -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        try:
            for dirpath, dirnames, filenames in os.walk(self.folder, followlinks=False):
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
                for name in filenames:
                    if name.startswith("."):
                        continue
                    full = os.path.join(dirpath, name)
                    try:
                        st = os.stat(full, follow_symlinks=False)
                    except OSError:
                        continue
                    rel = os.path.relpath(full, self.folder).replace(os.sep, "/")
                    out[rel] = (st.st_mtime_ns, st.st_size)
                    if len(out) >= WATCH_MAX_FILES:
                        return out
        except OSError:
            pass
        return out

    def rebaseline(self, rels: list[str]) -> None:
        with self.lock:
            for rel in rels:
                try:
                    st = os.stat(self.folder / rel, follow_symlinks=False)
                    self.state[rel] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    self.state.pop(rel, None)

    def run(self) -> None:
        while not self.stop_event.wait(WATCH_INTERVAL):
            new = self._scan()
            with self.lock:
                old = self.state
                changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
                self.state = new
            if changed:
                for kind, rels in classify_changes(changed).items():
                    self.hub.emit(self.artifact_id, kind, rels, from_api=False)

    def stop(self) -> None:
        self.stop_event.set()


def classify_changes(rels: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for rel in rels:
        if rel in decisions_mod.FILE_NAMES:
            kind = "decisions"
        elif rel == comments_mod.FILE_NAME:
            kind = "comments"
        elif rel == store.MANIFEST:
            kind = "manifest"
        else:
            kind = "files"
        out.setdefault(kind, []).append(rel)
    return out


class EventHub:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.subs: dict[str, list[queue.Queue]] = {}
        self.watchers: dict[str, Watcher] = {}

    def subscribe(self, artifact_id: str, folder: Path | None) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self.lock:
            self.subs.setdefault(artifact_id, []).append(q)
            if folder is not None and artifact_id not in self.watchers and folder.is_dir():
                w = Watcher(self, artifact_id, folder)
                self.watchers[artifact_id] = w
                w.start()
        return q

    def unsubscribe(self, artifact_id: str, q: queue.Queue) -> None:
        with self.lock:
            lst = self.subs.get(artifact_id, [])
            if q in lst:
                lst.remove(q)
            if not lst:
                self.subs.pop(artifact_id, None)
                w = self.watchers.pop(artifact_id, None)
                if w:
                    w.stop()

    def stream_count(self) -> int:
        with self.lock:
            return sum(len(v) for v in self.subs.values())

    def emit(self, artifact_id: str, kind: str, rels: list[str], from_api: bool = True,
             extra: dict | None = None) -> None:
        with self.lock:
            targets = list(self.subs.get(artifact_id, []))
            watcher = self.watchers.get(artifact_id)
        if from_api and watcher is not None:
            watcher.rebaseline(rels)
        event = {"kind": kind, "paths": list(rels), **(extra or {})}
        for q in targets:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass

    def stop_all(self) -> None:
        with self.lock:
            for w in self.watchers.values():
                w.stop()
            self.watchers.clear()
            for lst in self.subs.values():
                for q in lst:
                    try:
                        q.put_nowait(None)
                    except queue.Full:
                        pass


# =========================================================================== application


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(self, addr, handler, app, family=socket.AF_INET, kind="loopback"):
        self.address_family = family
        self.app = app
        self.kind = kind  # which peers this socket accepts (see Handler._check_peer)
        super().__init__(addr, handler)



class PinNotifier:
    """Tells the agent about pin comments left without pressing a final button, once the reviewer paused.

    One timer per artifact, restarted by every new pin (``pin_notify_seconds`` of quiet, default 60), so a
    burst of pins is one message. Pins an agent's ``watch`` already read are not announced. A failing delivery
    is only logged: the pins are in ``comments.json`` either way."""

    def __init__(self, app: "App") -> None:
        self.app = app
        self.lock = threading.Lock()
        self.timers: dict[str, threading.Timer] = {}
        self.threads: list[threading.Thread] = []

    def touch(self, artifact_id: str) -> None:
        delay = notify_mod.pin_delay(paths.load_settings(self.app.data))
        if delay <= 0 or self.app.stopping.is_set():
            return
        with self.lock:
            old = self.timers.pop(artifact_id, None)
            if old:
                old.cancel()
            timer = threading.Timer(delay, self._fire_thread, args=(artifact_id,))
            timer.daemon = True
            self.timers[artifact_id] = timer
            timer.start()

    def _fire_thread(self, artifact_id: str) -> None:
        with self.lock:
            self.timers.pop(artifact_id, None)
        self.fire(artifact_id)

    def fire(self, artifact_id: str) -> list[dict]:
        """Announce the pending pins now (the timer's job; tests call it directly)."""
        try:
            art = store.get(artifact_id, self.app.data)
            if art.missing:
                return []
            pins, cursor = notify_mod.pending_pins(artifact_id, art.path, self.app.data)
            if not pins:
                return []
            # Marked first: a slow delivery must not announce the same pins twice if another pin restarts the timer.
            notify_mod.mark_pins_announced(artifact_id, cursor, self.app.data)
            settings = paths.load_settings(self.app.data)
            _sub, results = notify_mod.deliver_pins(
                art, pins, self.app.share_links(artifact_id), settings,
                str(self.app.hermes_bin) if self.app.hermes_available() else None, self.app.data)
            for r in results:
                if not r["ok"] and not r.get("fenced"):
                    self.app.log(f"pin notify {r['channel']} failed: {r['detail']}")
            return results
        except Exception as exc:  # never takes the viewer down
            self.app.log(f"pin notify failed: {type(exc).__name__}: {exc}")
            return []

    def cancel_all(self) -> None:
        with self.lock:
            for t in self.timers.values():
                t.cancel()
            self.timers.clear()

    def pending(self) -> bool:
        with self.lock:
            return bool(self.timers)


class StallMonitor:
    """The running viewer's cheap periodic check for stalled rounds (see stall.py): one pass over the artifacts
    every INTERVAL seconds, one notice per stalled round. It never counts as activity, so it never keeps an idle
    viewer alive; without a running viewer nothing is checked."""

    INTERVAL = 60.0

    def __init__(self, app: "App"):
        self.app = app
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="stall-check", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.app.stopping.wait(self.INTERVAL):
            try:
                self.tick()
            except Exception as e:  # never let the check take the viewer down
                self.app.log(f"stall check failed: {type(e).__name__}: {e}")

    def tick(self, now: float | None = None) -> list[dict]:
        """One pass; returns the notices sent."""
        from . import stall

        settings = paths.load_settings(self.app.data)
        if stall.thresholds(settings)[0] <= 0:
            return []
        hermes_bin = str(self.app.hermes_bin) if self.app.hermes_available() else None
        sent = []
        for art in store.all_artifacts(self.app.data):
            if self.app.stopping.is_set():
                break
            if art.manifest.get("status") not in ("changes", "approved"):
                continue
            try:
                sub = stall.notify_if_stalled(art, settings, self.app.share_links(art.id), hermes_bin,
                                              self.app.data, now)
            except Exception as e:
                self.app.log(f"stall check of {art.id} failed: {type(e).__name__}: {e}")
                continue
            if sub:
                sent.append(sub)
                for res in sub.get("delivery") or []:
                    if isinstance(res, dict) and res.get("ok") is False and not res.get("skipped"):
                        self.app.log(f"stalled notice for {art.id} not delivered ({res.get('channel')}): "
                                     f"{res.get('detail')}")
        return sent


class App:
    def __init__(
        self,
        data_dir: str | os.PathLike | None = None,
        *,
        hosts: list[str] | None = None,
        port: int = 8797,
        extra_hosts: list[str] | None = None,
        idle_exit: float = 0,
        lang: str = "auto",
        author: str | None = None,
        hermes_bin: str | None = None,
        quiet: bool = False,
        web_dir: str | os.PathLike | None = None,
        tailnet_name: str | None = None,
        allow_lan: bool = False,
    ):
        self.data = paths.data_dir(data_dir)
        self.settings = paths.load_settings(self.data)
        self.hosts = list(hosts or [self.settings.get("host") or "127.0.0.1"])
        self.port = int(port)
        self.extra_hosts = [h for h in (extra_hosts or []) if h]
        self.tailnet_name = tailnet_name or None
        if self.tailnet_name and self.tailnet_name not in self.extra_hosts:
            self.extra_hosts.append(self.tailnet_name)
        self.idle_exit = float(idle_exit or 0)
        self.lang = lang or "auto"
        self.author = author or self.settings.get("author") or "me"
        self.hermes_bin = hermes_bin or None
        self.quiet = quiet
        self.web_dir = Path(web_dir) if web_dir else WEB_DIR
        self.token = secrets.token_urlsafe(24)
        # Grants reads to the sandboxed Webapp frame (see Handler._unframe); never accepted as the mutation token.
        self.frame_token = secrets.token_urlsafe(24)
        # Grants GET of mockup files (and the probe) to sandboxed screens (see Handler._unframe); nothing else.
        self.screen_token = secrets.token_urlsafe(24)
        self.hub = EventHub()
        self.servers: list[_Server] = []
        self.threads: list[threading.Thread] = []
        self.last_activity = time.monotonic()
        self.stopping = threading.Event()
        self.stopped = threading.Event()
        self._shutdown_lock = threading.Lock()
        self.delivery_threads: list[threading.Thread] = []
        self.pins = PinNotifier(self)
        self.stalls = StallMonitor(self)
        self.started = None
        self.allow_lan = bool(allow_lan)

    # ---------------------------------------------------------------- lifecycle

    def log(self, msg: str) -> None:
        if not self.quiet:
            sys.stderr.write(f"[artifacts {time.strftime('%H:%M:%S')}] {clean_log(msg)}\n")
            sys.stderr.flush()

    def check_hosts(self) -> dict[str, str]:
        """``{host: kind}``; raises :class:`BindRefused` for a LAN/wildcard address without
        ``allow_lan`` (anyone on that network could then reach the viewer and its token)."""
        kinds = {h: address_kind(h) for h in self.hosts}
        lan = [h for h, k in kinds.items() if k == "lan"]
        if lan and not self.allow_lan:
            raise BindRefused(
                f"refusing to listen on {', '.join(lan)}: only loopback and tailnet (100.64.0.0/10, "
                "fd7a:115c:a1e0::/48) addresses are allowed; pass --allow-lan to expose the viewer "
                "to every device on that network")
        if lan:
            sys.stderr.write(
                f"WARNING: artifacts viewer listening on {', '.join(lan)} (--allow-lan): any device "
                "that can reach this address can read and change every registered artifact.\n")
            sys.stderr.flush()
        return kinds

    def frame_ancestors(self) -> str:
        """CSP ``frame-ancestors``: this viewer, local dashboards and the tailnet name."""
        sources = ["'self'", "http://127.0.0.1:*", "http://localhost:*"]
        if self.tailnet_name:
            sources.append(f"http://{self.tailnet_name}:*")
        return "frame-ancestors " + " ".join(sources)

    @staticmethod
    def screen_policy(host: str | None) -> str:
        """CSP of every mockup file: an opaque-origin sandbox (scripts and forms, nothing else) whose loads,
        fetches and form posts stay on this server (plus data:, blob: and the remote font hosts).

        ``host`` is the (already checked) Host header: a sandboxed document's own origin is opaque, so this
        server is named explicitly next to ``'self'``. IPv6 literals are not valid CSP hosts and are left out."""
        own = ["'self'"]
        h = (host or "").strip().lower()
        if h and not h.startswith("[") and re.fullmatch(r"[a-z0-9.-]+:\d{1,5}", h):
            own.append(f"http://{h}")
        local = " ".join(own)
        fonts = " ".join(FONT_SOURCES)
        return ("sandbox allow-scripts allow-forms; "
                f"default-src {local} data: blob: 'unsafe-inline' 'unsafe-eval'; "
                f"style-src {local} data: blob: 'unsafe-inline' {fonts}; "
                f"font-src {local} data: blob: {fonts}; "
                f"form-action {local}")

    def screen_prefix(self) -> str:
        return f"/{SCREEN_SEG}/{self.screen_token}"

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def local_url(self) -> str:
        return f"http://{_host_for_url(self.hosts[0])}:{self.port}"

    def allowed_hosts(self) -> set[str]:
        names = {"localhost", "127.0.0.1", "[::1]"}
        names.update(_host_for_url(h) for h in self.hosts)
        names.update(_host_for_url(h) for h in self.extra_hosts)
        return {f"{n.lower()}:{self.port}" for n in names}

    def start(self) -> None:
        """Bind every host, then write ``server.json``. Raises :class:`AlreadyRunning`."""
        other = running_server(self.data)
        if other is not None:
            url = f"http://{_host_for_url(other.get('host') or '127.0.0.1')}:{other.get('port')}"
            raise AlreadyRunning(url, other)
        kinds = self.check_hosts()
        port = self.port
        for host in self.hosts:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            srv = _Server((host.strip("[]"), port), Handler, self, family, kinds[host])
            if port == 0:
                port = srv.server_address[1]
            self.servers.append(srv)
        self.port = port
        self.started = now_iso()
        info = {"pid": os.getpid(), "port": self.port, "host": self.hosts[0], "hosts": self.hosts,
                "token": self.token, "frame_token": self.frame_token, "screen_token": self.screen_token,
                "started": self.started, "tailnet_name": self.tailnet_name,
                "version": VERSION,
                # Started by an agent's process (kanban worker, delegate): Hermes refuses its kanban writes, so
                # reviews sent here skip the card. ensure_server restarts an idle fenced viewer for unfenced callers.
                "fenced": paths.kanban_fenced()}
        paths.atomic_write_json(paths.server_json_path(self.data), info)
        try:
            os.chmod(paths.server_json_path(self.data), 0o600)
        except OSError:
            pass
        for srv in self.servers:
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.25},
                                 name=f"http-{srv.server_address[0]}", daemon=True)
            t.start()
            self.threads.append(t)
        if self.idle_exit > 0:
            threading.Thread(target=self._idle_monitor, name="idle-exit", daemon=True).start()
        self.stalls.start()
        self.log(f"listening on {', '.join(f'http://{_host_for_url(h)}:{self.port}' for h in self.hosts)}")

    def _idle_monitor(self) -> None:
        limit = self.idle_exit * 60.0
        interval = max(0.2, min(5.0, limit / 4))
        while not self.stopping.wait(interval):
            if self.hub.stream_count() == 0 and time.monotonic() - self.last_activity > limit:
                self.log(f"idle for {self.idle_exit:g} min, exiting")
                self.shutdown()
                return

    def wait(self, timeout: float | None = None) -> bool:
        return self.stopped.wait(timeout)

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self.stopped.is_set():
                return
            self.stopping.set()
            self.pins.cancel_all()
            self.hub.stop_all()
            for srv in self.servers:
                try:
                    srv.shutdown()
                except Exception:
                    pass
                try:
                    srv.server_close()
                except Exception:
                    pass
            self._remove_server_json()
            self.stopped.set()

    def _remove_server_json(self) -> None:
        p = paths.server_json_path(self.data)
        try:
            info = paths.read_json(p, None)
        except paths.JSONFileError:
            info = None
        if isinstance(info, dict) and info.get("token") == self.token:
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    # ---------------------------------------------------------------- payloads

    def kanban_link(self, kanban: dict | None) -> str | None:
        if not isinstance(kanban, dict) or not kanban.get("board"):
            return None
        base = str(self.settings.get("kanban_dashboard_url") or "http://127.0.0.1:9119").rstrip("/")
        from urllib.parse import quote

        return f"{base}/kanban?board={quote(str(kanban['board']))}"

    def self_link(self, artifact_id: str, host_header: str | None) -> str:
        host = (host_header or "").strip()
        if host and host.lower() in self.allowed_hosts():
            return f"http://{host}/a/{artifact_id}"
        return f"{self.local_url()}/a/{artifact_id}"

    def share_links(self, artifact_id: str) -> list[str]:
        links = [f"http://127.0.0.1:{self.port}/a/{artifact_id}"]
        if self.tailnet_name:
            links.append(f"http://{self.tailnet_name}:{self.port}/a/{artifact_id}")
        return links

    def detail(self, artifact_id: str, version: int | None = None, host: str | None = None) -> dict:
        art = store.get(artifact_id, self.data)
        m = art.manifest
        if version is not None:
            folder = store.version_dir(artifact_id, version, self.data)
            try:
                snap_manifest = store.read_manifest(folder) or {}
            except store.ManifestError:
                snap_manifest = {}
            base = f"/a/{artifact_id}/v/{int(version)}/f/"
            described = flow.describe(folder, snap_manifest)
        else:
            folder = art.path
            base = f"/a/{artifact_id}/f/"
            described = art.describe()
        screens = []
        for s in described["screens"]:
            item = {"key": s["key"], "url": store.file_url(base, s["key"]), "title": s.get("title", ""),
                    "step": s.get("step"), "kind": s.get("kind", "step"), "label": s.get("label"),
                    "compare_with": s.get("compare_with"), "notes": s.get("notes") or []}
            for k in ("next_to", "next_label", "prev_to", "prev_label"):  # data-next (see flow.mark_next)
                item[k] = s.get(k)
            screens.append(item)
        if art.missing and version is None:
            dec = decisions_mod.empty_json()
            comments: list = []
        else:
            try:
                dec = decisions_mod.load(folder).to_json()
            except (OSError, decisions_mod.DecisionsError) as exc:
                dec = decisions_mod.empty_json()
                dec["error"] = str(exc)
            comments = comments_mod.load_safe(folder)
            rounds_mod.annotate(dec, snap_manifest if version is not None else m)
        kanban = m.get("kanban") if isinstance(m.get("kanban"), dict) else None
        artifact = {
            "id": art.id, "title": m.get("title") or art.id, "project": m.get("project") or "",
            "status": m.get("status", "draft"), "created": m.get("created"), "updated": m.get("updated"),
            "path": str(art.path), "kanban": kanban, "template": m.get("template"),
            "review": m.get("review"), "layout": m.get("layout") if isinstance(m.get("layout"), dict) else {},
            "viewports": m.get("viewports") or dict(store.DEFAULT_VIEWPORTS), "missing": art.missing,
            "error": art.error,
        }
        return {
            "artifact": artifact,
            "base": base,
            "screens": screens,
            "edges": described["edges"],
            "changes": self.version_changes(m, version),
            "decisions": dec,
            "comments": comments,
            "versions": list(m.get("versions") or []),
            "version": int(version) if version is not None else None,
            "readonly": version is not None,
            "links": {"self": self.self_link(art.id, host), "kanban": self.kanban_link(kanban)},
        }

    @staticmethod
    def version_changes(m: dict, version: int | None) -> dict | None:
        """«What changed in vN»: the version being viewed, or the newest one (whatever the status)."""
        versions = [v for v in (m.get("versions") or []) if isinstance(v, dict)]
        if version is None:
            if not versions:
                return None
            entry = versions[-1]
        else:
            entry = next((v for v in versions if v.get("n") == int(version)), None)
        ch = entry.get("changes") if entry else None
        return {"version": entry["n"], "screens": ch.get("screens") or [], "replies": ch.get("replies") or [],
                "resolved": ch.get("resolved") or []} \
            if isinstance(ch, dict) else None

    def template_detail(self, project: str, host: str | None = None) -> dict:
        folder = store.get_template_path(project, self.data)
        if folder is None or not folder.is_dir():
            raise store.NotFound(f"no template for project {project}")
        try:
            tm = store.read_template_manifest(folder) or {}
        except store.ManifestError as exc:
            raise ApiError(500, "template_corrupt", str(exc)) from None
        base = f"/t/{project}/f/"
        screens = []
        listed = tm.get("screens") if isinstance(tm.get("screens"), list) else []
        for i, s in enumerate(x for x in listed if isinstance(x, dict)):
            key = s.get("file") or (f"{s['name']}.html" if s.get("name") else None)
            if not key:
                continue
            screens.append({"key": key, "url": store.file_url(base, key),
                            "title": s.get("title") or flow.humanize(str(s.get("name") or key)),
                            "step": i + 1, "kind": "step", "label": str(i + 1), "compare_with": None,
                            "source": s.get("source"), "captured_at": s.get("captured_at")})
        if not screens:
            for s in flow.describe(folder, {})["screens"]:
                screens.append({**s, "url": store.file_url(base, s["key"]), "source": None,
                                "captured_at": None})
        viewports = dict(store.DEFAULT_VIEWPORTS)
        artifact = {
            "id": project, "title": tm.get("title") or project.title(), "project": project,
            "status": "template", "created": None, "updated": tm.get("updated"), "path": str(folder),
            "kanban": None, "template": None, "review": None, "layout": {}, "viewports": viewports,
            "missing": False, "error": None,
        }
        return {
            "artifact": artifact, "base": base, "screens": screens, "edges": [],
            "decisions": decisions_mod.empty_json(), "comments": [], "versions": [],
            "version": None, "readonly": True,
            "links": {"self": (f"http://{host}" if host and host.lower() in self.allowed_hosts()
                               else self.local_url()) + f"/t/{project}", "kanban": None},
        }

    # ---------------------------------------------------------------- review → kanban

    def hermes_available(self) -> bool:
        if not self.hermes_bin:
            return False
        p = Path(self.hermes_bin)
        if p.is_file():
            return os.access(p, os.X_OK)
        return shutil.which(self.hermes_bin) is not None

    def review_summary(self, detail: dict) -> str:
        lang = i18n.resolve_lang(self.lang)
        a = detail["artifact"]
        review = a.get("review") or {}
        verdict = store.normalize_verdict(review.get("verdict")) or review.get("verdict") or a.get("status")
        lines = [f"## {i18n.t('summary.heading', lang, title=a['title'])}", ""]
        lines.append(f"**{i18n.t('summary.verdict', lang, verdict=i18n.t('verdict.' + str(verdict), lang))}**")
        numbers = [v.get("n") for v in detail.get("versions", []) if isinstance(v, dict) and v.get("n")]
        if numbers:
            lines.append(i18n.t("summary.version", lang, n=max(numbers)))
        if verdict in store.OUTCOMES:
            lines.append(i18n.t("summary.next." + verdict, lang))
        if review.get("note"):
            lines.append("")
            lines.append(i18n.t("summary.note", lang, note=review["note"].strip()))
        if review.get("author"):
            lines.append(i18n.t("summary.reviewer", lang, author=review["author"]))
        dec = detail.get("decisions") or {}
        last = (dec.get("rounds") or [{}])[-1].get("n")  # the round this press just closed
        items = [b for b in dec.get("items", []) if (b.get("options") or b.get("has_text"))
                 and b.get("round") in (None, last)]
        if items:
            n_answered = sum(1 for b in items if b.get("answered"))
            lines += ["", f"### {i18n.t('summary.decisions', lang, answered=n_answered, total=len(items))}"]
            for b in items:
                chosen = [o for o in b.get("options", []) if o.get("checked")]
                head = f"- **{b['key']}. {b['title']}**"
                if not chosen and not (b.get("text") or "").strip():
                    lines.append(f"{head}: {i18n.t('summary.no_answer', lang)}")
                    continue
                lines.append(head)
                for o in chosen:
                    label = o.get("label", "").strip()
                    text = o.get("text", "").strip()
                    shown = f"{label}: {text}" if label and text else (label or text)
                    lines.append(f"  - {i18n.t('summary.chosen', lang)}: {shown}")
                if (b.get("text") or "").strip():
                    answer = b["text"].strip().replace("\n", "\n    ")
                    lines.append(f"  - {i18n.t('summary.written', lang)}: {answer}")
        if dec.get("needs_reply"):
            lines += ["", f"### {i18n.t('summary.needs_reply', lang, keys=', '.join(dec['needs_reply']))}",
                      i18n.t("summary.needs_reply_how", lang)]
        open_comments = [c for c in detail.get("comments", []) if not c.get("resolved")]
        lines.append("")
        if open_comments:
            lines.append(f"### {i18n.t('summary.open_comments', lang, count=len(open_comments))}")
            for c in open_comments:
                text = " ".join(str(c.get("text", "")).split())
                lines.append(f"- {c.get('screen', '')} · {text}")
        else:
            lines.append(i18n.t("summary.no_open_comments", lang))
        lines.append("")
        for url in self.share_links(a["id"]):
            lines.append(i18n.t("summary.link", lang, url=url))
        return "\n".join(lines).strip() + "\n"

    def deliver_in_background(self, sub: dict, artifact_id: str) -> threading.Thread:
        def run():
            try:
                notify_mod.deliver(sub, store.get(artifact_id, self.data), paths.load_settings(self.data),
                                   str(self.hermes_bin) if self.hermes_available() else None, self.data)
            except Exception as exc:  # a delivery never loses the submission
                sub["delivery"] = [{"channel": "notify", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}]
                try:
                    notify_mod.update(sub, self.data)
                except Exception:
                    pass
            for r in sub["delivery"]:
                if not r["ok"]:
                    self.log(f"notify {r['channel']} failed: {r['detail']}")
            result = {k: sub.get(k) for k in ("id", "outcome", "notify", "delivery", "at")}
            self.hub.emit(artifact_id, "delivery", [], from_api=False, extra={"submission": result})

        t = threading.Thread(target=run, name="review-delivery", daemon=True)
        t.start()
        self.delivery_threads.append(t)
        return t


# =========================================================================== request handler


def _safe_join(base: Path, rel: str, subfolder_only: frozenset | set = frozenset()) -> Path:
    """Resolve ``rel`` (already percent-decoded) under ``base`` or raise ApiError.

    Extensions in ``subfolder_only`` are refused for files directly in ``base``.
    """
    if "\x00" in rel or "\\" in rel:
        raise ApiError(403, "forbidden", "invalid path")
    parts = [p for p in rel.split("/") if p != ""]
    for p in parts:
        if p.startswith("."):
            raise ApiError(403, "forbidden", "hidden or relative path segments are not served")
    try:
        base_r = base.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ApiError(404, "not_found", "folder not found") from None
    target = base_r.joinpath(*parts) if parts else base_r
    try:
        resolved = target.resolve()
    except (OSError, RuntimeError):
        raise ApiError(404, "not_found", "file not found") from None
    if not resolved.is_relative_to(base_r):
        raise ApiError(403, "forbidden", "path escapes the folder")
    if resolved.is_dir():
        resolved = resolved / "index.html"
        if not resolved.is_file():
            raise ApiError(404, "not_found", "no index.html here")
    if not resolved.is_file():
        raise ApiError(404, "not_found", "file not found")
    if resolved.name.lower() in BLOCKED_FILES or (parts and parts[-1].lower() in BLOCKED_FILES):
        raise ApiError(403, "forbidden", "use the API for this file")
    if content_type_for(resolved) is None or (parts and content_type_for(Path(parts[-1])) is None):
        raise ApiError(403, "forbidden", "file type not served")
    if subfolder_only and (resolved.parent == base_r or len(parts) <= 1) and (
            resolved.suffix.lower() in subfolder_only or (parts and Path(parts[-1]).suffix.lower() in subfolder_only)):
        raise ApiError(403, "forbidden", "this file type is only served from a subfolder")
    return resolved


def inject_probe(body: bytes, src: str) -> bytes:
    """``body`` with ``<script src="src"></script>`` as early as possible: right after ``<head>``, else after
    ``<html>``, else after the doctype (never before it: that would switch the page to quirks mode), else at
    the start. A UTF-16 page (BOM) is left alone: an ASCII tag would corrupt it."""
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return body
    tag = b'<script src="' + html.escape(src, quote=True).encode("ascii") + b'"></script>'
    for rx in (HEAD_RE, HTML_RE, DOCTYPE_RE):
        m = rx.search(body)
        if m:
            return body[:m.end()] + tag + body[m.end():]
    if body.startswith(b"\xef\xbb\xbf"):
        return body[:3] + tag + body[3:]
    return tag + body


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "artifacts/" + VERSION
    sys_version = ""
    timeout = SOCKET_TIMEOUT

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    # ---------------------------------------------------------------- plumbing

    framed = False  # this request came under /ft/<valid frame token>/ (reset by every _dispatch)
    screen = False  # this request came under /sf/<valid screen token>/ (reset by every _dispatch)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        msg = FRAME_LOG_RE.sub(r"/\1/***", "%s %s" % (self.address_string(), format % args))
        self.app.log(clean_log(msg))

    def _common_headers(self, sandbox: bool = False) -> None:
        """``sandbox``: a mockup file (artifact, version or template): it gets the screen policy."""
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.screen:
            # A sandboxed screen has an opaque origin: its loads are cross-site, its fetch() sends Origin: null.
            # ACAO null lets a screen read its own JSON files with fetch(); it also lets any opaque-origin
            # page that holds the screen token read the registered files (README, "What this does not protect
            # against"). No frame-ancestors, for the reason given for framed responses below.
            self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            self.send_header("Content-Security-Policy", self.app.screen_policy(self.headers.get("Host")))
            return
        policy = self.app.screen_policy(self.headers.get("Host")) if sandbox else ""
        if self.framed:
            # The frame's origin is opaque ("null"): only that origin may read, and the frame token in the
            # address never leaves in a Referer. no-cors loads (scripts, css, images) from an opaque origin
            # are cross-site, hence CORP cross-origin; the token is what guards these responses.
            self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            # No frame-ancestors here: the screens nested inside the framed viewer have an opaque ancestor
            # (the viewer itself), and Chromium matches no frame-ancestors source against an opaque origin,
            # so those frames would be blocked. Only a holder of the frame token can frame these responses.
            if policy:
                self.send_header("Content-Security-Policy", policy)
        else:
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-site")
            self.send_header("Content-Security-Policy",
                             self.app.frame_ancestors() + ("; " + policy if policy else ""))

    def send_body(self, status: int, body: bytes, ctype: str, head_only: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def send_json(self, status: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_body(status, body, "application/json; charset=utf-8")

    def send_error_json(self, status: int, code: str, message: str = "", **extra: Any) -> None:
        payload = {"error": code, "message": message or HTTPStatus(status).phrase}
        payload.update(extra)
        if self.command != "HEAD":
            self.send_json(status, payload)
        else:
            self.send_body(status, b"", "application/json; charset=utf-8", head_only=True)

    def _read_body(self) -> Any:
        if self.headers.get("Transfer-Encoding", "").lower() not in ("", "identity"):
            raise ApiError(411, "length_required", "send a Content-Length body")
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len) if raw_len else 0
        except ValueError:
            raise ApiError(400, "bad_request", "invalid Content-Length") from None
        if length < 0:
            raise ApiError(400, "bad_request", "invalid Content-Length")
        if length > MAX_BODY:
            self.close_connection = True
            raise ApiError(413, "too_large", "body larger than 1 MB")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "bad_json", "body is not valid JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "bad_json", "body must be a JSON object")
        return body

    def _check_host(self) -> None:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.app.allowed_hosts():
            raise ApiError(403, "bad_host", "Host header not allowed")

    def _check_peer(self) -> None:
        """The Host header is client-chosen; the peer address is not. A loopback socket serves
        loopback peers only, a tailnet socket tailnet (or loopback) peers only."""
        kind = getattr(self.server, "kind", "loopback")
        if kind == "lan":
            return
        peer = address_kind(str(self.client_address[0]) if self.client_address else "")
        if peer == "loopback" or (kind == "tailnet" and peer == "tailnet"):
            return
        raise ApiError(403, "bad_peer", "this address does not serve that network")

    def _unframe(self) -> None:
        """``/ft/<frame token>/<rest>`` (framed viewer) or ``/sf/<screen token>/<rest>`` (screen): check
        the token and route ``/<rest>`` as such a request. A wrong or missing token under either prefix is
        refused; other paths are left alone. Only one prefix is ever stripped."""
        self.framed = False
        self.screen = False
        split = urlsplit(self.path)
        p = split.path or "/"
        for seg, secret, code, what in ((FRAME_SEG, self.app.frame_token, "bad_frame_token", "frame"),
                                        (SCREEN_SEG, self.app.screen_token, "bad_screen_token", "screen")):
            if p != "/" + seg and not p.startswith("/" + seg + "/"):
                continue
            tok, _, tail = p[len(seg) + 2:].partition("/")
            if not tok or not hmac.compare_digest(tok.encode("utf-8", "surrogateescape"), secret.encode()):
                raise ApiError(403, code, f"missing or wrong {what} token")
            self.path = "/" + tail + ("?" + split.query if split.query else "")
            if seg == FRAME_SEG:
                self.framed = True
            else:
                self.screen = True
            return

    def frame_prefix(self) -> str:
        return f"/{FRAME_SEG}/{self.app.frame_token}" if self.framed else ""

    def _send_preflight(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", CORS_METHODS)
        self.send_header("Access-Control-Allow-Headers", CORS_HEADERS)
        self.send_header("Access-Control-Max-Age", "600")
        if (self.headers.get("Access-Control-Request-Private-Network") or "").lower() == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", "0")
        self._common_headers()
        self.end_headers()

    def _check_fetch_site(self, method: str) -> None:
        """Refuse cross-site subresource and frame requests (clickjacking, script inclusion of
        mockup data). A cross-site top-level GET navigation (a link opened from a chat or a
        mail app) still works; same-site, same-origin and direct requests are always allowed.
        A framed request (valid frame token, see :meth:`_unframe`) comes from the sandboxed
        Webapp frame, whose every request is cross-site: the token stands in for the site. The same goes
        for a screen request (valid screen token), which only ever reaches mockup files and the probe."""
        if self.framed or self.screen:
            return
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site != "cross-site":
            return
        mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
        dest = (self.headers.get("Sec-Fetch-Dest") or "").strip().lower()
        if method in ("GET", "HEAD") and mode == "navigate" and dest == "document":
            return
        raise ApiError(403, "cross_site", "cross-site requests are not allowed")

    def _check_mutation(self) -> None:
        token = self.headers.get("X-Artifacts-Token") or ""
        if not token or not hmac.compare_digest(token.encode(), self.app.token.encode()):
            raise ApiError(403, "bad_token", "missing or wrong X-Artifacts-Token")
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json")

    def _dispatch(self, method: str) -> None:
        self.app.touch()
        self.framed = False
        self.screen = False
        try:
            self._check_peer()
            self._check_host()
            self._unframe()
            self._check_fetch_site(method)
            if self.screen and method not in ("GET", "HEAD"):
                self.close_connection = True  # its body is never read
                raise ApiError(405, "method_not_allowed", "screens are read-only")
            if method == "OPTIONS" and self.framed:
                return self._send_preflight()  # CORS preflight: carries no token, changes nothing
            split = urlsplit(self.path)
            raw_path = split.path or "/"
            query = parse_qs(split.query, keep_blank_values=True)
            body: Any = None
            if method not in ("GET", "HEAD"):
                self._check_mutation()
                body = self._read_body()
            self.route(method, raw_path, query, body)
        except ApiError as exc:
            self.send_error_json(exc.status, exc.code, exc.message, **exc.extra)
        except store.NotFound as exc:
            self.send_error_json(404, "not_found", str(exc))
        except store.SnapshotTooLarge as exc:
            self.send_error_json(413, exc.code, str(exc))
        except store.RegistryUnreadable as exc:
            self.send_error_json(503, exc.code, str(exc))
        except store.ManifestError as exc:
            self.send_error_json(409, exc.code, str(exc))
        except (store.InvalidValue, comments_mod.CommentsError, decisions_mod.DecisionsError) as exc:
            status = 404 if isinstance(exc, (comments_mod.UnknownComment, decisions_mod.UnknownDecision)) else 400
            code = "not_found" if status == 404 else "invalid"
            msg = exc.args[0] if exc.args else str(exc)
            self.send_error_json(status, code, str(msg))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            self.app.log("internal error:\n" + traceback.format_exc())
            try:
                self.send_error_json(500, "internal", "internal server error")
            except Exception:
                self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch("OPTIONS")

    # ---------------------------------------------------------------- routing

    def route(self, method: str, raw_path: str, query: dict, body: Any) -> None:
        segs = [unquote(s) for s in raw_path.split("/")[1:]]
        if any(s in (".", "..") or "/" in s or "\\" in s or "\x00" in s for s in segs):
            raise ApiError(404, "not_found", "no such route")
        if segs and segs[-1] == "" and len(segs) > 1:
            segs = segs[:-1]
        head = method == "HEAD"
        rest_raw = raw_path.split("/")
        if self.screen:
            # Mockup files and the probe only: never the shell, the API or the viewer's own files.
            if method not in ("GET", "HEAD"):
                raise ApiError(405, "method_not_allowed", "screens are read-only")
            if segs == ["static", PROBE_FILE]:
                return self.serve_file(self.app.web_dir, PROBE_FILE, head)
            found = self._screen_file(segs, rest_raw)
            if found is None:
                raise ApiError(404, "not_found", "no such route")
            return self.serve_file(found[0], found[1], head, SUBFOLDER_ONLY, sandbox=True)
        if segs and segs[0] == "api":
            return self.route_api(method, segs[1:], query, body)
        if method not in ("GET", "HEAD"):
            raise ApiError(405, "method_not_allowed", "method not allowed")
        # shell routes
        if segs in ([], [""]) or (len(segs) == 2 and segs[0] in ("a", "t")):
            return self.serve_shell(head)
        if segs[0] == "static" and len(segs) >= 2:
            return self.serve_file(self.app.web_dir, unquote("/".join(rest_raw[2:])), head)
        if segs[0] == "favicon.ico" and len(segs) == 1:
            return self.serve_file(self.app.web_dir, "favicon.ico", head)
        found = self._screen_file(segs, rest_raw)
        if found is not None:
            path = _safe_join(Path(found[0]), found[1], SUBFOLDER_ONLY)
            if self._screen_redirect(path.suffix.lower() in SCREEN_DOC_EXTS):
                return self.send_redirect(self.app.screen_prefix() + self.path)
            return self.serve_file(found[0], found[1], head, SUBFOLDER_ONLY, sandbox=True)
        raise ApiError(404, "not_found", "no such route")

    def _screen_file(self, segs: list[str], rest_raw: list[str]) -> tuple[Path, str] | None:
        """``(folder, relative path)`` of an artifact, version or template file route, else None."""
        if not segs:
            return None
        if segs[0] == "a" and len(segs) >= 3:
            artifact_id = segs[1]
            if segs[2] == "f":
                art = store.get(artifact_id, self.app.data)
                return art.path, unquote("/".join(rest_raw[4:]))
            if segs[2] == "v" and len(segs) >= 5 and segs[4] == "f":
                store.get(artifact_id, self.app.data)
                return store.version_dir(artifact_id, segs[3], self.app.data), unquote("/".join(rest_raw[6:]))
        if segs[0] == "t" and len(segs) >= 3 and segs[2] == "f":
            folder = store.get_template_path(segs[1], self.app.data)
            if folder is None:
                raise ApiError(404, "not_found", "unknown template")
            return folder, unquote("/".join(rest_raw[4:]))
        return None

    def _screen_redirect(self, document: bool) -> bool:
        """Whether a mockup file asked for outside ``/sf`` is sent there instead of served.

        ``document``: an HTML/SVG file (a type the browser runs as a page). Such a file is redirected on a
        browser navigation (a tab, a frame, a link from a chat, headless Chrome for ``shot``/``export``): it
        is sandboxed, so its own CSS, scripts and images can only load under the screen prefix.
        Under ``/ft`` an HTML/SVG file always is, and so is any other mockup file asked for as a navigation,
        whatever its extension: a document there would hold the frame token in its address, and the frame
        token reads the viewer shell, which carries the write token. A request without ``Sec-Fetch-*``
        (curl, an old browser) gets the file itself."""
        navigate = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower() == "navigate"
        if self.framed:
            return document or navigate
        return document and navigate

    def send_redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self._common_headers()
        self.end_headers()

    def serve_shell(self, head: bool) -> None:
        index = self.app.web_dir / "index.html"
        try:
            text = index.read_text(encoding="utf-8")
        except OSError:
            raise ApiError(503, "viewer_missing", "the viewer files (web/index.html) are not installed") from None
        lang = self.app.lang if self.app.lang in ("auto", "en", "es") else "auto"
        text = (text.replace("{{BASE}}", html.escape(self.frame_prefix(), quote=True))
                .replace("{{SCREENS}}", html.escape(self.app.screen_prefix(), quote=True))
                .replace("{{TOKEN}}", html.escape(self.app.token, quote=True))
                .replace("{{LANG}}", html.escape(lang, quote=True))
                .replace("{{AUTHOR}}", html.escape(self.app.author, quote=True)))
        self.send_body(200, text.encode("utf-8"), "text/html; charset=utf-8", head_only=head)

    def serve_file(self, base: Path, rel: str, head: bool, subfolder_only: frozenset | set = frozenset(),
                   sandbox: bool = False) -> None:
        """``sandbox``: a mockup file; it gets the screen policy, and under ``/sf`` an HTML file gets the probe."""
        path = _safe_join(Path(base), rel, subfolder_only)
        ctype = content_type_for(path) or "application/octet-stream"
        if sandbox and self.screen and ctype.startswith("text/html"):
            try:
                body = inject_probe(path.read_bytes(), self.app.screen_prefix() + "/static/" + PROBE_FILE)
            except OSError:
                raise ApiError(404, "not_found", "file not found") from None
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._common_headers(sandbox=True)
            self.end_headers()
            if not head:
                self.wfile.write(body)
            return
        try:
            size = path.stat().st_size
            fh = open(path, "rb")
        except OSError:
            raise ApiError(404, "not_found", "file not found") from None
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self._common_headers(sandbox=sandbox)
            self.end_headers()
            if not head:
                shutil.copyfileobj(fh, self.wfile, 256 * 1024)

    # ---------------------------------------------------------------- API

    def route_api(self, method: str, segs: list[str], query: dict, body: Any) -> None:
        app = self.app
        host = self.headers.get("Host")
        if method == "HEAD":
            raise ApiError(405, "method_not_allowed", "use GET")
        if segs == ["health"] and method == "GET":
            return self.send_json(200, {"ok": True, "name": NAME, "version": VERSION, "pid": os.getpid(),
                                        "streams": app.hub.stream_count()})
        if segs == ["artifacts"] and method == "GET":
            return self.send_json(200, store.list_payload(app.data))
        if segs == ["rescan"] and method == "POST":
            store.scan(None, data=app.data)
            return self.send_json(200, store.list_payload(app.data))
        if segs == ["events"] and method == "GET":
            ids = query.get("id") or [""]
            return self.serve_events(ids[0])
        if len(segs) == 2 and segs[0] == "templates" and method == "GET":
            return self.send_json(200, app.template_detail(segs[1], host))
        if len(segs) >= 2 and segs[0] == "artifacts":
            artifact_id = segs[1]
            sub = segs[2:]
            if not sub:
                if method == "GET":
                    version = None
                    if query.get("version") and query["version"][0] not in ("", "null"):
                        try:
                            version = int(query["version"][0])
                        except ValueError:
                            raise ApiError(400, "invalid", "version must be a number") from None
                    return self.send_json(200, app.detail(artifact_id, version, host))
                if method == "PATCH":
                    return self.api_patch(artifact_id, body, host)
            elif sub == ["decisions"] and method == "POST":
                return self.api_decisions(artifact_id, body)
            elif sub == ["comments"] and method == "POST":
                return self.api_comment_add(artifact_id, body)
            elif len(sub) == 2 and sub[0] == "comments" and method in ("PATCH", "DELETE"):
                return self.api_comment_edit(artifact_id, sub[1], method, body)
            elif sub == ["review"] and method == "POST":
                return self.api_review(artifact_id, body, host)
            elif sub == ["versions"] and method == "POST":
                label = body.get("label", "") if isinstance(body, dict) else ""
                if not isinstance(label, str):
                    raise ApiError(400, "invalid", "label must be a string")
                store.snapshot(artifact_id, label.strip()[:200], data=app.data)
                app.hub.emit(artifact_id, "manifest", [store.MANIFEST])
                return self.send_json(200, {"versions": store.versions(artifact_id, app.data)})
            elif sub == ["versions"] and method == "GET":
                return self.send_json(200, {"versions": store.versions(artifact_id, app.data)})
        known = segs and segs[0] in ("health", "artifacts", "rescan", "events", "templates")
        if known:
            raise ApiError(405, "method_not_allowed", "method not allowed")
        raise ApiError(404, "not_found", "no such API route")

    def _live_folder(self, artifact_id: str) -> Path:
        art = store.get(artifact_id, self.app.data)
        if art.missing:
            raise ApiError(404, "missing", f"the artifact folder is missing: {art.path}")
        return art.path

    def api_patch(self, artifact_id: str, body: dict, host: str | None) -> None:
        allowed = {"status", "title", "project", "layout", "kanban"}
        changes = {k: v for k, v in body.items() if k in allowed}
        if not changes:
            raise ApiError(400, "invalid", f"send any of: {', '.join(sorted(allowed))}")
        self._live_folder(artifact_id)
        store.update_meta(artifact_id, changes, self.app.data)
        self.app.hub.emit(artifact_id, "manifest", [store.MANIFEST])
        self.send_json(200, self.app.detail(artifact_id, None, host))

    def _annotated(self, artifact_id: str, doc) -> dict:
        return rounds_mod.annotate(doc.to_json(), store.get(artifact_id, self.app.data).manifest)

    def api_decisions(self, artifact_id: str, body: dict) -> None:
        folder = self._live_folder(artifact_id)
        key = body.get("key")
        if not isinstance(key, str) or not key:
            raise ApiError(400, "invalid", "key is required")
        option_index = body.get("option_index")
        text_value = body.get("text")
        if option_index is None and text_value is None:
            raise ApiError(400, "invalid", "send option_index + checked, or text")
        if option_index is not None and (isinstance(option_index, bool) or not isinstance(option_index, int)):
            raise ApiError(400, "invalid", "option_index must be an integer")
        checked = body.get("checked", True if option_index is not None else None)
        if checked is not None and not isinstance(checked, bool):
            raise ApiError(400, "invalid", "checked must be true or false")
        if text_value is not None and not isinstance(text_value, str):
            raise ApiError(400, "invalid", "text must be a string")
        exclusive = body.get("exclusive", True)
        rev = body.get("rev")
        if decisions_mod.find_file(folder) is None:
            raise ApiError(404, "not_found", "this artifact has no decisions file")
        try:
            doc = decisions_mod.update(folder, key, option_index=option_index, checked=checked,
                                       text_value=text_value, exclusive=bool(exclusive),
                                       expected_rev=None if rev in (None, "") else str(rev),
                                       data=self.app.data)
        except decisions_mod.Conflict as exc:
            return self.send_json(409, {"error": "conflict", "message": str(exc),
                                        "decisions": self._annotated(artifact_id, exc.doc)})
        self.app.hub.emit(artifact_id, "decisions", [doc.file or decisions_mod.FILE_NAMES[0]])
        self.send_json(200, {"decisions": self._annotated(artifact_id, doc)})

    def api_comment_add(self, artifact_id: str, body: dict) -> None:
        folder = self._live_folder(artifact_id)
        comment, items = comments_mod.add(
            folder, screen=body.get("screen"), viewport=body.get("viewport", "desktop"),
            x=body.get("x", 0), y=body.get("y", 0), text=body.get("text"),
            author=str(body.get("author") or self.app.author),
            pane=body.get("pane") if isinstance(body.get("pane"), bool) else None,
            target=body.get("target"), data=self.app.data,
        )
        self.app.hub.emit(artifact_id, "comments", [comments_mod.FILE_NAME])
        self.app.pins.touch(artifact_id)  # debounced: the agent hears about pins even without «Send my changes»
        self.send_json(200, {"comment": comment, "comments": items})

    def api_comment_edit(self, artifact_id: str, cid: str, method: str, body: dict) -> None:
        folder = self._live_folder(artifact_id)
        if method == "DELETE":
            items = comments_mod.delete(folder, cid, data=self.app.data)
            self.app.hub.emit(artifact_id, "comments", [comments_mod.FILE_NAME])
            return self.send_json(200, {"comments": items})
        fields = {k: body[k] for k in ("text", "resolved", "resolved_note", "reply") if k in body}
        if not fields:
            raise ApiError(400, "invalid", "send any of: text, resolved, resolved_note, reply")
        comment, items = comments_mod.update(folder, cid, author=str(body.get("author") or self.app.author),
                                             data=self.app.data, **fields)
        self.app.hub.emit(artifact_id, "comments", [comments_mod.FILE_NAME])
        self.send_json(200, {"comment": comment, "comments": items})

    def api_review(self, artifact_id: str, body: dict, host: str | None) -> None:
        self._live_folder(artifact_id)
        verdict = body.get("verdict")
        note = body.get("note", "")
        if store.normalize_verdict(verdict) is None:
            raise ApiError(400, "invalid", "verdict must be 'revise', 'proceed' or 'approved' (or the old 'changes')")
        if not isinstance(note, str):
            raise ApiError(400, "invalid", "note must be a string")
        store.set_review(artifact_id, verdict, note.strip(), str(body.get("author") or self.app.author),
                         self.app.data)
        self.app.hub.emit(artifact_id, "manifest", [store.MANIFEST])
        detail = self.app.detail(artifact_id, None, host)
        # One submission per press of the final button: inbox first (always), then the configured delivery.
        # A failing delivery is reported to the viewer and never loses the submission.
        sub = notify_mod.build(detail, self.app.review_summary(detail), self.app.share_links(artifact_id))
        handoff = store.get(artifact_id, self.app.data).manifest.get("handoff")
        sub["handoff"] = handoff if isinstance(handoff, dict) else None
        # Decided now, before saving: `wait` may hand the submission over before the background delivery ends.
        sub["card_by_agent"] = notify_mod.card_by_agent(sub, paths.load_settings(self.app.data))
        notify_mod.save(sub, self.app.data)
        # The delivery (git, board_command, hermes kanban, a command) can outlast the viewer's 20 s cut: answer now,
        # deliver in the background and publish the result to the viewer as a "delivery" event.
        self.app.deliver_in_background(sub, artifact_id)
        detail["submission"] = {"id": sub["id"], "outcome": sub["outcome"], "notify": None, "delivery": [],
                                "at": sub["at"], "pending": True}
        self.send_json(200, detail)

    def _client_gone(self) -> bool:
        """True when the peer closed the connection (EOF readable without blocking)."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if readable:
                return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True
        return False

    def serve_events(self, artifact_id: str) -> None:
        app = self.app
        if not artifact_id:
            raise ApiError(400, "invalid", "id is required")
        art = store.get(artifact_id, app.data)
        if app.hub.stream_count() >= MAX_STREAMS:
            raise ApiError(503, "too_many_streams", "too many open live-reload streams")
        q = app.hub.subscribe(artifact_id, None if art.missing else art.path)
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self._common_headers()
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"retry: 3000\n: connected\n\n")
            self.wfile.flush()
            last_ping = time.monotonic()
            while not app.stopping.is_set():
                try:
                    event = q.get(timeout=1.0)
                except queue.Empty:
                    event = False
                if event is None:
                    break
                if event:
                    payload = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"event: change\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                elif self._client_gone():
                    break
                if time.monotonic() - last_ping >= PING_SECONDS:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_ping = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            app.hub.unsubscribe(artifact_id, q)
            app.touch()
