"""docs/examples/notify-wake.py end to end: the plugin's delivery runs it as notify_command, and it wakes the
recorded Hermes session through a fake gateway on 127.0.0.1 (WebSocket + JSON-RPC). No real gateway or network."""

import base64
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import threading
import unittest
from pathlib import Path

from tests import IsolatedCase, make_artifact, plugin_module

notify = plugin_module("artifacts_core.notify")
stall = plugin_module("artifacts_core.stall")
store = plugin_module("artifacts_core.store")

SCRIPT = Path(__file__).resolve().parents[1] / "docs" / "examples" / "notify-wake.py"
TICKET = "SECRET-TICKET-123"


class FakeGateway(threading.Thread):
    """Accepts one WebSocket connection, answers session.resume / prompt.submit, records every request."""

    def __init__(self, mode="ok"):
        super().__init__(daemon=True)
        self.mode = mode
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.srv.settimeout(20)
        self.port = self.srv.getsockname()[1]
        self.requests, self.protocols = [], []

    def run(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(20)
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += conn.recv(4096)
            head, _, buf = buf.partition(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            hdr = {k.lower(): v for k, _, v in (ln.partition(": ") for ln in lines[1:])}
            self.protocols = [p.strip() for p in hdr.get("sec-websocket-protocol", "").split(",") if p.strip()]
            acc = base64.b64encode(hashlib.sha1((hdr["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
                                                .encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {acc}\r\nSec-WebSocket-Protocol: {self.protocols[0]}\r\n\r\n").encode())

            def read(n):
                nonlocal buf
                while len(buf) < n:
                    d = conn.recv(4096)
                    if not d:
                        raise EOFError
                    buf += d
                out, buf = buf[:n], buf[n:]
                return out

            def send(obj):
                d = json.dumps(obj).encode()
                conn.sendall(bytes([0x81, len(d)]) + d if len(d) < 126
                             else bytes([0x81, 126]) + struct.pack(">H", len(d)) + d)

            while True:
                try:
                    b1, b2 = read(2)
                    n = b2 & 0x7F
                    if n == 126:
                        n = struct.unpack(">H", read(2))[0]
                    mask = read(4)
                    payload = bytes(x ^ mask[i % 4] for i, x in enumerate(read(n)))
                except (EOFError, OSError):
                    return
                if b1 & 0x0F == 0x8:
                    return
                req = json.loads(payload)
                self.requests.append(req)
                send({"jsonrpc": "2.0", "method": "event", "params": {"type": "sessions.changed"}})  # noise first
                if req["method"] == "session.resume" and self.mode == "refuse":
                    send({"jsonrpc": "2.0", "id": req["id"], "error": {"code": 4007, "message": "session not found"}})
                elif req["method"] == "session.resume":
                    send({"jsonrpc": "2.0", "id": req["id"],
                          "result": {"session_id": req["params"]["session_id"], "messages": []}})
                else:
                    send({"jsonrpc": "2.0", "id": req["id"], "result": {"status": "queued"}})

    def close(self):
        self.srv.close()


class WakeExampleTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.folder = make_artifact(os.path.join(self.tmp, "work"), "refunds", screens=2)
        self.aid = store.add(self.folder, title="Refunds", project="shop", id="refunds").id
        os.chmod(SCRIPT, os.stat(SCRIPT).st_mode | stat.S_IXUSR)
        self.command = f"{sys.executable} {SCRIPT}"

    def set_attach(self, cmd):
        """Point the script at a fake gateway; restore the session-wide tripwire afterwards (never unset it)."""
        old = os.environ.get("NOTIFY_WAKE_ATTACH")
        os.environ["NOTIFY_WAKE_ATTACH"] = cmd
        self.addCleanup(os.environ.__setitem__, "NOTIFY_WAKE_ATTACH", old) if old is not None else \
            self.addCleanup(os.environ.pop, "NOTIFY_WAKE_ATTACH", None)

    def gateway(self, mode="ok"):
        gw = FakeGateway(mode)
        gw.start()
        self.addCleanup(gw.close)
        attach = os.path.join(self.tmp, "attach.json")
        with open(attach, "w", encoding="utf-8") as fh:
            json.dump({"url": f"ws://127.0.0.1:{gw.port}/api/ws", "ticket": TICKET,
                       "protocols": ["hermes-gateway-v1", f"hermes-gateway-ticket.{TICKET}"]}, fh)
        self.set_attach(f"/bin/cat {attach}")
        return gw

    def deliver(self, record):
        settings = {"notify": "command", "notify_command": self.command}
        return notify.run_delivery(record, store.get(self.aid), settings, None)

    def record(self, **extra):
        return {"artifact": self.aid, "title": "Refunds", "outcome": "revise", "waiting": 0, "note": "secret note",
                "handoff": {"cwd": "/w", "env": {"HERMES_SESSION_ID": "local-abc123"}}, **extra}

    def test_verdict_wakes_the_recorded_session(self):
        gw = self.gateway()
        res = self.deliver(self.record())
        gw.join(10)
        self.assertEqual(res, [{"channel": "command", "ok": True, "detail": "woke the Hermes session that made this mockup"}])
        self.assertEqual([r["method"] for r in gw.requests], ["session.resume", "prompt.submit"])
        self.assertEqual(gw.requests[0]["params"]["session_id"], "local-abc123")
        text = gw.requests[1]["params"]["text"]
        self.assertIn("hermes artifacts feedback refunds", text)
        self.assertNotIn("secret note", text)
        self.assertEqual(gw.protocols[0], "hermes-gateway-v1")
        self.assertNotIn(TICKET, json.dumps(res))

    def test_stalled_notice_from_the_plugin_reaches_the_session(self):
        store.set_status(self.aid, "review")
        store.set_review(self.aid, "revise", "secret note", "ana")
        # the handoff the last `status review` recorded (set here: the test process has no session id)
        store.mutate(self.aid, lambda m: m.__setitem__("handoff", {"cwd": "/w", "env": {"HERMES_SESSION_ID": "s-9"}}))
        gw = self.gateway()
        since = stall.current_round(store.get(self.aid).manifest)["since"]
        sub = stall.notify_if_stalled(store.get(self.aid), {"notify": "command", "notify_command": self.command},
                                      ["http://127.0.0.1:1/a/refunds"], None, now=since + 31 * 60)
        gw.join(10)
        self.assertIsNotNone(sub)
        self.assertEqual([d["ok"] for d in sub["delivery"]], [True])
        self.assertEqual(gw.requests[0]["params"]["session_id"], "s-9")
        text = gw.requests[1]["params"]["text"]
        self.assertIn("31 min", text)
        self.assertIn("hermes artifacts ack refunds", text)
        self.assertNotIn("secret note", text)

    def test_refused_session_is_neutral(self):
        gw = self.gateway("refuse")
        res = self.deliver(self.record())
        gw.join(10)
        self.assertEqual(len(res), 1)
        self.assertTrue(res[0]["ok"])
        self.assertTrue(res[0].get("skipped"))
        self.assertIn("session not found", res[0]["detail"])
        self.assertNotIn(TICKET, res[0]["detail"])

    def test_gateway_down_or_no_session_is_neutral(self):
        self.set_attach("/bin/false")
        res = self.deliver(self.record())
        self.assertTrue(res[0].get("skipped"))
        self.assertIn("not running", res[0]["detail"])
        res = self.deliver(self.record(handoff=None))
        self.assertTrue(res[0].get("skipped"))

    def test_a_waiting_agent_is_left_alone(self):
        res = self.deliver(self.record(waiting=1))
        self.assertEqual((res[0]["ok"], res[0].get("skipped")), (True, None))
        self.assertIn("waiting", res[0]["detail"])


if __name__ == "__main__":
    unittest.main()
