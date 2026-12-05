"""Links to the outside: viewer URLs, the tailnet name, kanban comments, ``hermes send`` and the
background viewer server.

Everything that runs another program takes the binary from an injectable place so tests never reach
the real one: the ``hermes`` executable comes from ``$ARTIFACTS_HERMES_BIN``, then the ``hermes_bin``
setting, then ``hermes`` on ``PATH``; ``tailscale`` from ``$ARTIFACTS_TAILSCALE_BIN`` or ``PATH``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
import urllib.parse
from urllib.parse import quote

from . import i18n, paths, shots, store
from . import server as server_mod

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SERVE_SCRIPT = PLUGIN_ROOT / "serve.py"
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
SHARE_SIZE = (1600, 1000)
# Shapes Hermes kanban uses: board names like plugin names, task ids "t_" + hex (kanban_db.new_task_id).
BOARD_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
TASK_RE = re.compile(r"t_[0-9a-f]+")
_MEDIA_RE = re.compile(r"(?i)\bMEDIA\s*:")
_DIRECTIVE_RE = re.compile(r"\[\[[^\]]*\]\]")

# Servers this process spawned: kept referenced (no "still running" warning when a Popen object is
# collected) and polled on later calls so a long-lived parent (gateway, dashboard) reaps them.
_CHILDREN: list[subprocess.Popen] = []


class LinkError(RuntimeError):
    """A clear, user-facing failure (port taken, server did not start, tool missing...)."""


# =========================================================================== binaries / cards


def resolve_hermes_bin(settings: dict | None = None) -> str | None:
    """Absolute path of the ``hermes`` executable to use, or None when there is none."""
    candidates = [os.environ.get("ARTIFACTS_HERMES_BIN"), (settings or {}).get("hermes_bin")]
    for cand in candidates:
        if cand is None or cand == "":
            continue
        cand = str(cand)
        if cand.lower() in ("none", "off", "false"):
            return None
        p = Path(cand).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p.absolute())
        found = shutil.which(cand)
        return found  # an explicit choice that does not exist disables posting
    return shutil.which("hermes")


def resolve_tailscale_bin() -> str | None:
    cand = os.environ.get("ARTIFACTS_TAILSCALE_BIN")
    if cand:
        p = Path(cand).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else shutil.which(cand)
    return shutil.which("tailscale")


def valid_card(board: Any, task_id: Any) -> bool:
    """True when ``board`` is a kanban board name and ``task_id`` a kanban task id (``t_`` + hex)."""
    return (isinstance(board, str) and BOARD_RE.fullmatch(board) is not None
            and isinstance(task_id, str) and TASK_RE.fullmatch(task_id) is not None)


def parse_card(text: str) -> dict[str, str]:
    """``BOARD:TASK`` -> ``{"board", "task_id"}`` (ids are unique per board only)."""
    board, sep, task = str(text or "").strip().partition(":")
    board, task = board.strip(), task.strip()
    if not sep or not valid_card(board, task):
        raise ValueError(f"a card is written BOARD:TASK, a board name and a task id "
                         f"(for example shop:t_ab12cd34), got {text!r}")
    return {"board": board, "task_id": task}


def worker_card(env: dict | None = None) -> dict[str, str] | None:
    """The kanban card of the worker this process runs in (``HERMES_KANBAN_BOARD``/``_TASK``).

    Values that are not a board name and a task id are ignored.
    """
    env = os.environ if env is None else env
    board, task = (env.get("HERMES_KANBAN_BOARD") or "").strip(), (env.get("HERMES_KANBAN_TASK") or "").strip()
    return {"board": board, "task_id": task} if valid_card(board, task) else None


def outbound_text(value: Any) -> str:
    """Agent- or reviewer-written text made safe for a ``hermes send`` message or a slash-command reply.

    One line (newlines collapse to spaces), no ``MEDIA:`` tag the gateway would turn into an attachment, and
    no ``[[directive]]``. The only ``MEDIA:`` line in a message is the one this plugin adds itself.
    """
    s = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    s = _MEDIA_RE.sub("MEDIA :", s)
    s = _DIRECTIVE_RE.sub(lambda m: m.group(0).replace("[[", "[ [").replace("]]", "] ]"), s)
    return s


# =========================================================================== hints


def cli_available() -> bool:
    """False inside Hermes' plugin host process (``plugins.isolation: host``): the ``hermes artifacts``
    command is not registered then, so hints must point elsewhere. The tools, the slash command and the
    dashboard backend all run in that host, which Hermes marks with ``HERMES_PLUGIN_HOST_PROCESS=1``
    (read from the environment: importing hermes_cli internals would tie the plugin to private code)."""
    return os.environ.get("HERMES_PLUGIN_HOST_PROCESS") != "1"


def command_hint(kind: str) -> str:
    """How the user does ``kind`` ("start", "list", "register", "remote", "stop") with what this setup offers."""
    if cli_available():
        return {"start": "hermes artifacts open --no-browser", "list": "hermes artifacts list",
                "register": "hermes artifacts add <folder>` or `hermes artifacts scan <root>",
                "remote": "hermes artifacts serve --tailnet", "stop": "hermes artifacts stop"}[kind]
    return {"start": "/artifacts <id>", "list": "/artifacts list",
            "stop": f"kill the pid in {paths.server_json_path()} (the viewer is restarted on the next request)",
            "register": "the artifacts_register tool (ask the agent to register a folder)",
            "remote": f'"tailnet": true in {paths.settings_path()}, then restart the viewer'}[kind]


# =========================================================================== URLs


def running(data: str | os.PathLike | None = None) -> dict | None:
    """``server.json`` of a live, healthy viewer server, else None."""
    return server_mod.running_server(data)


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def base_urls(info: dict | None, settings: dict | None = None) -> dict[str, str | None]:
    """``{"local", "tailnet"}`` roots of the viewer (tailnet only when the server listens there)."""
    if info:
        port = info.get("port")
        host = info.get("host") or "127.0.0.1"
        local_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        local = f"http://{_url_host(local_host)}:{port}"
        name = info.get("tailnet_name")
        hosts = [h for h in (info.get("hosts") or [host]) if isinstance(h, str)]
        listens_outside = any(h not in LOOPBACK for h in hosts)
        tailnet = f"http://{name}:{port}" if name and listens_outside else None
        return {"local": local, "tailnet": tailnet}
    settings = settings or {}
    host = settings.get("host") or "127.0.0.1"
    return {"local": f"http://{_url_host(host)}:{int(settings.get('port') or 8797)}", "tailnet": None}


def artifact_path(artifact_id: str | None = None, screen: str | None = None,
                  viewport: str | None = None) -> str:
    if not artifact_id:
        return "/"
    path = f"/a/{quote(artifact_id, safe='')}"
    query = []
    if screen:
        query.append(f"screen={quote(screen, safe='')}")
    if viewport and viewport != "desktop":
        query.append(f"viewport={quote(viewport, safe='')}")
    return path + ("?" + "&".join(query) if query else "")


def urls(artifact_id: str | None = None, data: str | os.PathLike | None = None, *, screen: str | None = None,
         viewport: str | None = None, info: dict | None = None) -> dict[str, str | None]:
    """``{"local": url, "tailnet": url|None}`` of the gallery or of one artifact."""
    if info is None:
        info = running(data)
    roots = base_urls(info, paths.load_settings(data) if info is None else None)
    path = artifact_path(artifact_id, screen, viewport)
    return {k: (v + path if v else None) for k, v in roots.items()}


def design_url(artifact_id: str | None = None, data: str | os.PathLike | None = None,
               timeout: float = 0.3) -> str | None:
    """The artifact on the Design page of the Hermes Webapp (``#/design?id=``), or None when the Webapp at
    ``kanban_dashboard_url`` does not answer. The page embeds the same viewer, next to the rest of Hermes."""
    base = str(paths.load_settings(data).get("kanban_dashboard_url") or "").strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(base)
        host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or not port_in_use(host, port, timeout):
        return None
    query = "?id=" + urllib.parse.quote(artifact_id, safe="") if artifact_id else ""
    return f"{base}/#/design{query}"


_FRAME_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")


def frame_url(path: str | None, info: dict | None = None, data: str | os.PathLike | None = None) -> str | None:
    """Absolute local URL of a viewer path (``/a/<id>``, ``/a/<id>/f/<screen>``, ``/t/<project>``, a
    ``cover``) for the Webapp's sandboxed frame: ``http://127.0.0.1:<port>/ft/<frame token><path>``.

    ``info`` is the running server's ``server.json`` (read when not given). None when no server runs,
    it has no frame token, or ``path`` is not a local absolute path.
    """
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return None
    if info is None:
        info = running(data)
    if not isinstance(info, dict):
        return None
    token = info.get("frame_token")
    if not isinstance(token, str) or not _FRAME_TOKEN_RE.fullmatch(token) or not info.get("port"):
        return None
    return f"{base_urls(info)['local']}/{server_mod.FRAME_SEG}/{token}{path}"


# =========================================================================== tailnet


def tailnet_info(timeout: float = 5.0) -> dict[str, str]:
    """MagicDNS name and tailnet IPv4 of this machine from ``tailscale status --json`` (read-only).

    Raises :class:`LinkError` with a readable reason when tailscale is absent or not connected.
    """
    binary = resolve_tailscale_bin()
    if not binary:
        raise LinkError("tailscale is not installed (no `tailscale` on PATH)")
    try:
        res = subprocess.run([binary, "status", "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=timeout, env=paths.child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        raise LinkError(f"cannot run tailscale: {exc}") from None
    if res.returncode != 0:
        raise LinkError(f"tailscale status failed: {(res.stderr or res.stdout or '').strip()[-300:]}")
    try:
        status = json.loads(res.stdout)
    except ValueError:
        raise LinkError("tailscale status --json did not return JSON") from None
    state = status.get("BackendState")
    if state and state != "Running":
        raise LinkError(f"tailscale is not connected (state: {state})")
    me = status.get("Self") or {}
    name = str(me.get("DNSName") or "").rstrip(".")
    ipv4 = next((ip for ip in me.get("TailscaleIPs") or [] if isinstance(ip, str) and "." in ip), "")
    if not name or not ipv4:
        raise LinkError("tailscale did not report this machine's name and IPv4 address")
    return {"name": name, "ip": ipv4}


# =========================================================================== server lifecycle


def port_in_use(host: str, port: int, timeout: float = 0.5) -> bool:
    family = socket.AF_INET6 if ":" in host.strip("[]") else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            return s.connect_ex((host.strip("[]"), int(port))) == 0
        except OSError:
            return False


def _log_tail(path: Path, start: int, limit: int = 600) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return text.strip()[-limit:]


def _clear_stale(data: Path) -> None:
    """Remove a ``server.json`` whose process is gone (a live pid that does not answer is left)."""
    p = paths.server_json_path(data)
    try:
        info = paths.read_json(p, None)
    except paths.JSONFileError:
        info = {}
    if info is None:
        return
    if not isinstance(info, dict) or not server_mod.pid_alive(info.get("pid")):
        with contextlib.suppress(FileNotFoundError):
            p.unlink()


def server_argv(data: Path, settings: dict, *, hosts: list[str] | None = None, port: int | None = None,
                extra_hosts: list[str] | None = None, tailnet_name: str | None = None,
                idle_exit: float | None = None, hermes_bin: str | None = None, quiet: bool = True) -> list[str]:
    """Command line of ``serve.py`` for these settings."""
    argv = [sys.executable, "-I", str(SERVE_SCRIPT), "--data-dir", str(data),
            "--port", str(int(port if port is not None else settings.get("port") or 8797))]
    for h in hosts or [settings.get("host") or "127.0.0.1"]:
        argv += ["--host", h]
    for h in extra_hosts or []:
        argv += ["--extra-host", h]
    if tailnet_name:
        argv += ["--tailnet-name", tailnet_name]
    idle = settings.get("idle_exit_minutes", 120) if idle_exit is None else idle_exit
    argv += ["--idle-exit", str(idle or 0)]
    lang = settings.get("language")
    if lang in ("auto", "en", "es"):
        argv += ["--lang", lang]
    if settings.get("author"):
        argv += ["--author", str(settings["author"])]
    if hermes_bin:
        argv += ["--hermes-bin", hermes_bin]
    if settings.get("allow_lan") is True:
        argv.append("--allow-lan")
    if quiet:
        argv.append("--quiet")
    return argv


def network_plan(settings: dict, tailnet: bool) -> dict[str, Any]:
    """Hosts / extra hosts / tailnet name for a server; ``note`` explains a tailnet fallback."""
    hosts = [settings.get("host") or "127.0.0.1"]
    extra = [h for h in settings.get("extra_hosts") or [] if isinstance(h, str) and h]
    plan: dict[str, Any] = {"hosts": hosts, "extra_hosts": extra, "tailnet_name": None, "note": None}
    if tailnet:
        try:
            info = tailnet_info()
        except LinkError as exc:
            plan["note"] = f"{exc}; serving on {hosts[0]} only"
            return plan
        if hosts[0] in ("0.0.0.0", "::", ""):
            plan["note"] = f"host is {hosts[0] or 'a wildcard'}: the viewer is also reachable from the LAN"
        elif info["ip"] not in hosts:
            hosts.append(info["ip"])
        for h in (info["name"], info["ip"]):
            if h not in extra:
                extra.append(h)
        plan["tailnet_name"] = info["name"]
    return plan


FENCED_VIEWER_NOTE = ("the viewer was started by an agent, so Hermes fences it: reviews sent from it do not reach "
                      "kanban cards (they still land in the inbox); restart it when nobody is reviewing: "
                      "`hermes artifacts stop`, then `hermes artifacts open`")


def fence_state(info: dict) -> str:
    """How a running viewer relates to the caller's kanban fence.

    ``"ok"``: not fenced, or the caller is fenced too (an unfenced viewer would not help it). ``"restart"``: the
    viewer is fenced, the caller is not, and no viewer page is open on it. ``"warn"``: fenced and in use.
    """
    if not info.get("fenced") or paths.kanban_fenced():
        return "ok"
    try:
        port = int(info.get("port"))
    except (TypeError, ValueError):
        return "warn"
    health = server_mod.health_check(info.get("host") or "127.0.0.1", port)
    if health is None or not isinstance(health.get("streams"), int):
        return "warn"  # gone in between, or an older viewer that cannot say whether it is in use
    return "restart" if health["streams"] == 0 else "warn"


def _reused(info: dict) -> dict[str, Any]:
    fenced = bool(info.get("fenced"))
    note = FENCED_VIEWER_NOTE if fenced and not paths.kanban_fenced() else None
    return {**info, "spawned": False, "note": note, "fenced": fenced}


def ensure_server(settings: dict | None = None, data: str | os.PathLike | None = None, *,
                  tailnet: bool | None = None, timeout: float = 8.0) -> dict[str, Any]:
    """Reuse the healthy viewer server, or start one in the background and wait for it.

    Returns its ``server.json`` plus ``"spawned": bool`` (True when this call spawned it), ``"fenced": bool``
    and ``"note"`` (tailnet fallback, or :data:`FENCED_VIEWER_NOTE`). An unfenced caller that finds an idle viewer
    an agent started (fenced) restarts it. Raises :class:`LinkError` when it cannot get a server.
    """
    data_p = paths.data_dir(data)
    settings = settings or paths.load_settings(data_p)
    _CHILDREN[:] = [c for c in _CHILDREN if c.poll() is None]
    info = running(data_p)
    if info and fence_state(info) != "restart":
        return _reused(info)
    with paths.file_lock("ensure-server", data_p):
        info = running(data_p)
        if info:
            if fence_state(info) != "restart":
                return _reused(info)
            # A viewer an agent started stays fenced for life: restart it for this unfenced caller while
            # nobody is watching it, so reviews reach the linked card again.
            stop_server(data_p)
        # A live pid that does not answer yet may be a server another caller is starting.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            try:
                pending = paths.read_json(paths.server_json_path(data_p), None)
            except paths.JSONFileError:
                pending = None
            if not (isinstance(pending, dict) and server_mod.pid_alive(pending.get("pid"))):
                break
            time.sleep(0.2)
            info = running(data_p)
            if info:
                return _reused(info)
        _clear_stale(data_p)

        use_tailnet = bool(settings.get("tailnet")) if tailnet is None else bool(tailnet)
        plan = network_plan(settings, use_tailnet)
        port = int(settings.get("port") or 8797)
        for h in plan["hosts"]:
            if port and port_in_use(h, port):
                if server_mod.health_check(h, port) is not None:
                    raise LinkError(
                        f"port {port} is used by the artifacts viewer of another Hermes profile or data dir; "
                        f"give this one its own port with `hermes artifacts config port <N>`")
                raise LinkError(
                    f"port {port} on {h} is used by another program; pick a free one with "
                    f"`hermes artifacts config port <N>`"
                )
        argv = server_argv(data_p, settings, hosts=plan["hosts"], port=port, extra_hosts=plan["extra_hosts"],
                           tailnet_name=plan["tailnet_name"], hermes_bin=resolve_hermes_bin(settings))
        log_path = paths.server_log_path(data_p)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab") as log:
            start = log.tell()
            log.write(f"\n--- {store.now_iso()} starting: port {port}, hosts {plan['hosts']}\n".encode())
            log.flush()
            try:
                # Hermes's spawn environment: a viewer started inside a kanban worker or a delegate keeps
                # that fence (and never writes to kanban); see paths.child_env.
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        start_new_session=True, close_fds=True, cwd=str(data_p),
                                        env=paths.child_env())
            except OSError as exc:
                raise LinkError(f"cannot start the viewer server: {exc}") from None
        _CHILDREN.append(proc)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                if rc == 3:
                    info = running(data_p)
                    if info:
                        return {**_reused(info), "note": plan["note"] or _reused(info)["note"]}
                tail = _log_tail(log_path, start)
                raise LinkError(f"the viewer server exited (code {rc}): {tail or 'no output'}; log: {log_path}")
            info = running(data_p)
            if info and int(info.get("pid") or 0) == proc.pid:
                return {**info, "spawned": True, "note": plan["note"], "fenced": bool(info.get("fenced"))}
            time.sleep(0.15)
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
        raise LinkError(f"the viewer server did not answer within {timeout:g} s; log: {log_path}")


def stop_server(data: str | os.PathLike | None = None, timeout: float = 6.0) -> dict[str, Any]:
    """Stop the background server. ``{"stopped": bool, "pid": int|None, "url": str|None}``."""
    data_p = paths.data_dir(data)
    info = running(data_p)
    if not info:
        _clear_stale(data_p)
        return {"stopped": False, "pid": None, "url": None}
    pid = int(info["pid"])
    url = base_urls(info)["local"]
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and server_mod.pid_alive(pid):
        for child in _CHILDREN:  # reap it when this process spawned it
            child.poll()
        time.sleep(0.1)
    if server_mod.pid_alive(pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    _clear_stale(data_p)
    return {"stopped": True, "pid": pid, "url": url}


# =========================================================================== kanban / send


def kanban_comment(board: str, task_id: str, body: str, hermes_bin: str | None = None,
                   timeout: float = 60.0) -> tuple[bool, str]:
    """``hermes kanban --board B comment T --author artifacts -- BODY``; ``(ok, detail)``.

    In a process Hermes fences (started by an agent inside a kanban worker or a delegate) nothing runs and
    ``detail`` is :data:`paths.FENCED_MSG`: the agent posts the comment itself with ``kanban_comment``.
    """
    if not valid_card(board, task_id):
        return False, f"not a kanban card: {board!r}:{task_id!r}; the comment was not posted"
    if paths.kanban_fenced():
        return False, paths.FENCED_MSG
    binary = hermes_bin or resolve_hermes_bin(paths.load_settings())
    if not binary:
        return False, "no hermes executable found; the comment was not posted"
    argv = [binary, "kanban", "--board", str(board), "comment", str(task_id), "--author", "artifacts",
            "--", body]
    try:
        res = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                             env=paths.child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot run hermes: {exc}"
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or f"exit code {res.returncode}").strip()[-400:]
    return True, (res.stdout or "").strip()[-400:]


def link_comment_body(art: store.Artifact, links: dict[str, str | None], lang: str = "en") -> str:
    title = outbound_text(art.manifest.get("title") or art.id)
    status = i18n.status_label(art.status, lang)
    head = ("Maqueta lista para revisar" if lang == "es" else "Artifact ready for review")
    lines = [f"{head}: **{title}** ({status})", "", links["local"] or ""]
    if links.get("tailnet"):
        lines.append(links["tailnet"])
    lines += ["", f"`hermes artifacts feedback {art.id}`"]
    return "\n".join(lines).strip() + "\n"


def send_command(target: str, message: str, hermes_bin: str | None = None) -> list[str]:
    binary = hermes_bin or resolve_hermes_bin(paths.load_settings()) or "hermes"
    return [binary, "send", "--to", str(target), message]


def send_message(target: str, message: str, hermes_bin: str | None = None,
                 timeout: float = 120.0) -> tuple[bool, str]:
    """Deliver ``message`` with ``hermes send`` (``MEDIA:<png>`` lines become attachments)."""
    binary = hermes_bin or resolve_hermes_bin(paths.load_settings())
    if not binary:
        return False, "no hermes executable found; nothing was sent"
    try:
        res = subprocess.run(send_command(target, message, binary), stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=timeout, env=paths.child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"cannot run hermes: {exc}"
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or f"exit code {res.returncode}").strip()[-400:]
    return True, (res.stdout or "").strip()[-400:]


# =========================================================================== screenshots / share


def share_image_path(artifact_id: str) -> Path:
    """Overview PNG inside ``$HERMES_HOME/cache/screenshots`` (a gateway media root)."""
    return paths.hermes_home() / "cache" / "screenshots" / f"artifacts-{artifact_id}-overview.png"


def _safe_stem(key: str) -> str:
    stem = key.split("?")[0].split("#")[0].rsplit("/", 1)[-1]
    stem = stem[:-5] if stem.lower().endswith(".html") else stem
    extra = key[len(key.split("?")[0].split("#")[0]):]
    if extra:
        stem += "-" + store.slugify(extra)
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in stem).strip("-.") or "screen"


def _same_server(info: dict, data_p: Path) -> bool:
    """True when the viewer ``info`` describes still runs and answers (after a capture through it)."""
    now = running(data_p)
    # A loaded machine can make one health check time out: ask again while the process lives.
    for _ in range(2):
        if now or not server_mod.pid_alive(info.get("pid")):
            break
        time.sleep(0.5)
        now = running(data_p)
    return bool(now) and now.get("pid") == info.get("pid")


def shoot(artifact_id: str, *, screen: str | None = None, viewport: str = "desktop", overview: bool = False,
          out: str | os.PathLike | None = None, data: str | os.PathLike | None = None,
          info: dict | None = None) -> list[Path]:
    """Screenshots of an artifact through the viewer server (started if needed).

    ``overview`` -> the whole canvas (1600x1000); ``screen`` -> that screen at the viewport size;
    neither -> every screen. Files go to ``out`` (default ``<data>/shots/<id>/``).
    """
    if viewport not in ("desktop", "mobile"):
        raise LinkError("viewport must be desktop or mobile")
    data_p = paths.data_dir(data)
    settings = paths.load_settings(data_p)
    art = store.get(artifact_id, data_p)
    if art.missing:
        raise LinkError(f"the folder of {artifact_id} is missing: {art.path}")
    info = info or ensure_server(settings, data_p)
    root = base_urls(info)["local"]
    out_dir = Path(out).expanduser().absolute() if out else paths.shots_dir(artifact_id, data_p)
    chrome = settings.get("chrome_path") or None

    def still_serving(png: Path) -> Path:
        """A server that died mid-capture leaves a picture of an error page: refuse it."""
        if not _same_server(info, data_p):
            with contextlib.suppress(OSError):
                png.unlink()
            raise LinkError("the viewer stopped during the screenshot; retry")
        return png

    if overview:
        url = f"{root}{artifact_path(artifact_id)}?overview=1" + ("&viewport=mobile" if viewport == "mobile" else "")
        target = out_dir / f"overview-{viewport}.png"
        return [still_serving(shots.screenshot(url, target, SHARE_SIZE[0], SHARE_SIZE[1], scale=1, wait_ms=4000,
                                               timeout=60, chrome=chrome))]
    screens = art.describe()["screens"]
    if screen is not None:
        chosen = [s for s in screens if s["key"] == screen]
        if not chosen:
            keys = ", ".join(s["key"] for s in screens) or "none"
            raise LinkError(f"{artifact_id} has no screen {screen!r} (screens: {keys})")
        screens = chosen
    if not screens:
        raise LinkError(f"{artifact_id} has no screens")
    w, h = (art.manifest.get("viewports") or store.DEFAULT_VIEWPORTS).get(viewport) \
        or store.DEFAULT_VIEWPORTS[viewport]
    scale = 2 if viewport == "mobile" else 1
    out_files = []
    for s in screens:
        url = root + store.file_url(f"/a/{quote(artifact_id, safe='')}/f/", s["key"])
        target = out_dir / f"{_safe_stem(s['key'])}-{viewport}.png"
        out_files.append(still_serving(shots.screenshot(url, target, int(w), int(h), scale=scale, wait_ms=1500,
                                                        timeout=45, chrome=chrome)))
    return out_files


def export_pdf(artifact_id: str, *, screen: str | None = None, out: str | os.PathLike | None = None,
               data: str | os.PathLike | None = None, info: dict | None = None) -> list[Path]:
    """PDF print of one screen (``out`` = the .pdf file) or of every screen (``out`` = a folder, default
    ``<data>/pdf/<id>/``). Size and backgrounds come from the screen's own CSS (``@page size``)."""
    data_p = paths.data_dir(data)
    settings = paths.load_settings(data_p)
    art = store.get(artifact_id, data_p)
    if art.missing:
        raise LinkError(f"the folder of {artifact_id} is missing: {art.path}")
    screens = art.describe()["screens"]
    if screen is not None:
        screens = [s for s in screens if s["key"] == screen]
        if not screens:
            keys = ", ".join(s["key"] for s in art.describe()["screens"]) or "none"
            raise LinkError(f"{artifact_id} has no screen {screen!r} (screens: {keys})")
    if not screens:
        raise LinkError(f"{artifact_id} has no screens")
    single_file = screen is not None and out is not None and str(out).lower().endswith(".pdf")
    out_dir = Path(out).expanduser().absolute() if out and not single_file else (
        None if single_file else data_p / "pdf" / artifact_id)
    info = info or ensure_server(settings, data_p)
    root = base_urls(info)["local"]
    chrome = settings.get("chrome_path") or None
    files = []
    for s in screens:
        url = root + store.file_url(f"/a/{quote(artifact_id, safe='')}/f/", s["key"])
        target = Path(out).expanduser().absolute() if single_file else out_dir / f"{_safe_stem(s['key'])}.pdf"
        pdf = shots.print_pdf(url, target, chrome=chrome)
        if not _same_server(info, data_p):
            with contextlib.suppress(OSError):
                pdf.unlink()
            raise LinkError("the viewer stopped during the export; retry")
        files.append(pdf)
    return files


def share_text(art: store.Artifact, links: dict[str, str | None], image: Path | None, lang: str) -> str:
    title = outbound_text(art.manifest.get("title") or art.id)
    lines = [i18n.t("share.message", lang, title=title, status=i18n.status_label(art.status, lang)),
             links["local"] or ""]
    if links.get("tailnet"):
        lines.append(links["tailnet"])
    if image is not None:
        lines.append(f"MEDIA:{image}")
    return "\n".join(lines)


def share(artifact_id: str, *, target: str | None = None, send: bool = True, dry_run: bool = False,
          screen: str | None = None, viewport: str = "desktop",
          data: str | os.PathLike | None = None) -> dict[str, Any]:
    """Overview (or one screen) screenshot + links, optionally sent with ``hermes send``.

    Returns ``{"image_path", "url", "tailnet_url", "message", "command", "sent", "detail"}``.
    """
    data_p = paths.data_dir(data)
    settings = paths.load_settings(data_p)
    art = store.get(artifact_id, data_p)
    info = ensure_server(settings, data_p)
    links = urls(artifact_id, data_p, screen=screen, viewport=viewport, info=info)
    if screen:
        shot = shoot(artifact_id, screen=screen, viewport=viewport, data=data_p, info=info)[0]
        image = share_image_path(artifact_id).with_name(f"artifacts-{artifact_id}-{_safe_stem(screen)}.png")
    else:
        shot = shoot(artifact_id, overview=True, viewport=viewport, data=data_p, info=info)[0]
        image = share_image_path(artifact_id)
    image.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(shot, image)
    lang = i18n.resolve_lang(settings.get("language"))
    message = share_text(art, links, image, lang)
    target = target or settings.get("share_target") or "telegram"
    hermes_bin = resolve_hermes_bin(settings)
    command = send_command(target, message, hermes_bin)
    result: dict[str, Any] = {"image_path": str(image), "url": links["local"], "tailnet_url": links["tailnet"],
                              "message": message, "command": command, "target": target, "sent": False,
                              "detail": ""}
    if send and not dry_run:
        ok, detail = send_message(target, message, hermes_bin)
        result["sent"], result["detail"] = ok, detail
    return result
