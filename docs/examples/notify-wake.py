#!/usr/bin/env python3
"""notify-wake: an example ``notify_command`` that wakes the agent that handed a mockup over.

Set it once (absolute path: the command runs without a shell):

    hermes artifacts config notify_command /path/to/notify-wake.py

The plugin runs it after each press of «Send my changes» / «Approved: go ahead», after pin comments alone
(``"event": "comments"``) and for a stalled round (``"event": "stalled"``), with the record as JSON on stdin. The
review is already saved in the inbox (and a linked kanban card already got the summary) before this runs.

What it does:
  - an agent runs ``hermes artifacts wait`` (``waiting`` > 0): nothing, that agent gets it;
  - the record names the Hermes session that ran the last ``status review`` (``handoff.env.HERMES_SESSION_ID``):
    one turn in that session through the local Hermes gateway (``hermes gateway attach --json`` gives the
    WebSocket endpoint; JSON-RPC ``session.resume`` + ``prompt.submit``), so the agent wakes in that same chat;
  - otherwise: a neutral one-line note and exit 75 ("nobody to tell right now"; the viewer shows it as saved).

The prompt carries only the mockup id and the outcome, never the reviewer's text: the agent reads that with
``hermes artifacts feedback``. Standard library only.

Exit codes: 0 woken (or an agent waits), 75 nobody reachable, 2 bad input.
Env: NOTIFY_WAKE_ATTACH, a command that prints the gateway attach JSON (default ``hermes gateway attach --json``).
"""
from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import uuid
from urllib.parse import urlsplit

NOBODY = 75  # the plugin's NOT_DELIVERED_EXIT


class GatewayDown(Exception):
    """The local gateway is not running or cannot be reached: nothing was tried."""


class GatewayRefused(Exception):
    """The gateway answered, but would not take the turn."""


class WebSocket:
    """Minimal RFC 6455 text client for a local ws:// endpoint."""

    def __init__(self, url: str, protocols: list[str], timeout: float = 15):
        u = urlsplit(url)
        if u.scheme != "ws" or u.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise GatewayDown("the gateway endpoint is not a local ws:// URL")
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        head = [f"GET {path} HTTP/1.1", f"Host: {u.hostname}:{u.port or 80}", "Upgrade: websocket",
                "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if protocols:
            head.append("Sec-WebSocket-Protocol: " + ", ".join(protocols))
        self.sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise GatewayDown("the gateway closed the connection during the handshake")
            buf += chunk
            if len(buf) > 65536:
                raise GatewayDown("unexpected handshake answer")
        header, _, self.buf = buf.partition(b"\r\n\r\n")
        if b" 101 " not in header.split(b"\r\n", 1)[0] + b" ":
            raise GatewayDown("the gateway refused the connection")

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise GatewayDown("the gateway closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str, opcode: int = 0x1) -> None:
        data = text.encode()
        n = len(data)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> str:
        message = b""
        while True:
            b1, b2 = self._read(2)
            opcode, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)  # server frames are not masked
            if opcode == 0x8:
                raise GatewayDown("the gateway closed the connection")
            if opcode == 0x9:
                self.send(payload.decode(errors="replace"), 0xA)
                continue
            if opcode in (0x1, 0x0):
                message += payload
                if b1 & 0x80:
                    return message.decode(errors="replace")

    def close(self) -> None:
        try:
            self.send("", 0x8)
        except OSError:
            pass
        self.sock.close()


def attach_info() -> tuple[str, list[str]]:
    cmd = os.environ.get("NOTIFY_WAKE_ATTACH")
    argv = shlex.split(cmd) if cmd else [shutil.which("hermes") or "hermes", "gateway", "attach", "--json"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        info = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise GatewayDown("the Hermes gateway is not running") from None
    if r.returncode != 0 or not isinstance(info, dict):
        raise GatewayDown("the Hermes gateway is not running")
    ep = info.get("endpoint") if isinstance(info.get("endpoint"), dict) else {}
    url = info.get("url") or ep.get("url") or ep.get("ws_url")
    if not url:
        raise GatewayDown("the Hermes gateway is not running")
    return str(url), list(info.get("protocols") or ep.get("protocols") or [])


def gateway_wake(session_id: str, text: str) -> str:
    """One turn in ``session_id`` through the gateway. The attach ticket is a credential: never printed."""
    url, protocols = attach_info()
    try:
        ws = WebSocket(url, protocols)
    except OSError:
        raise GatewayDown("the Hermes gateway is not running") from None
    rid = 0

    def call(method: str, params: dict) -> dict:
        nonlocal rid
        rid += 1
        ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        while True:  # events and other answers arrive in between
            msg = json.loads(ws.recv())
            if msg.get("id") == rid:
                if msg.get("error"):
                    err = msg["error"] if isinstance(msg["error"], dict) else {}
                    raise GatewayRefused(f"{method}: {str(err.get('message') or 'refused')[:120]}")
                return msg.get("result") or {}

    try:
        ws.sock.settimeout(20)
        resumed = call("session.resume", {"session_id": session_id, "omit_messages": True})
        sid = str(resumed.get("session_id") or session_id)
        call("prompt.submit", {"session_id": sid, "text": text, "submission_id": uuid.uuid4().hex})
        return sid
    except (OSError, ValueError) as exc:
        raise GatewayRefused(type(exc).__name__) from None
    finally:
        ws.close()


def prompt_for(sub: dict) -> str:
    aid = str(sub.get("artifact") or "")
    card = sub.get("kanban") if isinstance(sub.get("kanban"), dict) else {}
    post = ""
    if sub.get("card_by_agent") and card.get("board") and card.get("task_id"):
        post = (f" The viewer could not comment on card {card['board']}:{card['task_id']}: post the summary there "
                f"with kanban_comment.")
    event = sub.get("event")
    if event == "comments":
        n = len(sub.get("open_comments") or [])
        return (f"[design] {n} new pin comment(s) on the mockup {aid}. Read them with "
                f"`hermes artifacts watch {aid} --include-existing --json`, apply them, resolve each one and "
                f"`snapshot`.{post}")
    if event == "stalled":
        return (f"[design] The «{sub.get('outcome')}» review of the mockup {aid} has waited "
                f"{sub.get('minutes')} min for a new version. Read it with `hermes artifacts feedback {aid}` and "
                f"build the new version, or `hermes artifacts ack {aid}` if this round needs none.{post}")
    if sub.get("outcome") == "approved":
        return f"[design] The mockup {aid} was approved: carry on with what comes next. Details: " \
               f"`hermes artifacts feedback {aid}`.{post}"
    return (f"[design] The reviewer sent changes on the mockup {aid}. Read them with "
            f"`hermes artifacts feedback {aid}`, build a new version, reply, `status review` and `wait` again.{post}")


def main() -> int:
    try:
        sub = json.load(sys.stdin)
    except ValueError:
        print("notify-wake: stdin is not the submission JSON", file=sys.stderr)
        return 2
    if not isinstance(sub, dict) or not sub.get("artifact"):
        print("notify-wake: stdin is not the submission JSON", file=sys.stderr)
        return 2
    aid = sub["artifact"]
    if sub.get("waiting"):
        print("an agent is waiting for it; nothing to wake")
        return 0
    env = ((sub.get("handoff") or {}).get("env") or {}) if isinstance(sub.get("handoff"), dict) else {}
    session = env.get("HERMES_SESSION_ID") or ""
    if not session:
        print(f"saved (no Hermes session recorded); the agent reads it with `hermes artifacts feedback {aid}`")
        return NOBODY
    try:
        gateway_wake(session, prompt_for(sub))
    except GatewayDown as exc:
        print(f"saved ({exc}); the agent reads it with `hermes artifacts feedback {aid}`")
        return NOBODY
    except GatewayRefused as exc:
        print(f"saved (the gateway refused the turn: {exc}); the agent reads it with `hermes artifacts feedback {aid}`")
        return NOBODY
    print("woke the Hermes session that made this mockup")
    return 0


if __name__ == "__main__":
    sys.exit(main())
