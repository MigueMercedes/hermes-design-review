#!/usr/bin/env python3
"""Standalone entry point of the artifacts viewer server.

    python3 serve.py --data-dir D [--host 127.0.0.1 ...] [--port 8797] [--extra-host NAME ...]
                     [--idle-exit MIN] [--lang auto|en|es] [--author NAME] [--hermes-bin PATH]
                     [--tailnet-name NAME] [--allow-lan] [--quiet]

Only loopback and tailnet addresses are accepted for --host; any other address (a LAN IP,
0.0.0.0, ::) needs --allow-lan (or the setting "allow_lan": true) and prints a warning.

Exit codes: 0 clean stop, 2 bad arguments / cannot bind, 3 another server already owns server.json.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from artifacts_core import paths  # noqa: E402
from artifacts_core import server as server_mod  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="serve.py", description="Artifacts viewer server")
    p.add_argument("--data-dir", help="plugin data dir (default: ARTIFACTS_DATA_DIR or Hermes plugin-data)")
    p.add_argument("--host", action="append", dest="hosts", metavar="HOST",
                   help="address to listen on (repeatable; default 127.0.0.1)")
    p.add_argument("--port", type=int, default=None, help="port (default from settings, 8797; 0 = any)")
    p.add_argument("--extra-host", action="append", dest="extra_hosts", default=[], metavar="NAME",
                   help="extra allowed Host header name (repeatable)")
    p.add_argument("--idle-exit", type=float, default=0, metavar="MIN",
                   help="exit after MIN minutes without requests or open live streams (0 = never)")
    p.add_argument("--lang", choices=("auto", "en", "es"), default=None)
    p.add_argument("--author", default=None, help="default author of comments and reviews")
    p.add_argument("--hermes-bin", default=None, help="hermes executable used for kanban comments")
    p.add_argument("--tailnet-name", default=None, help="MagicDNS name recorded in server.json")
    p.add_argument("--allow-lan", action="store_true",
                   help="allow a --host that is neither loopback nor tailnet (LAN IP, 0.0.0.0): "
                        "every device on that network can then use the viewer")
    p.add_argument("--quiet", action="store_true", help="no request log")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    data = paths.data_dir(args.data_dir)
    settings = paths.load_settings(data)
    hosts = args.hosts or [settings.get("host") or "127.0.0.1"]
    extra = list(args.extra_hosts or [])
    for h in settings.get("extra_hosts") or []:
        if isinstance(h, str) and h and h not in extra:
            extra.append(h)
    port = args.port if args.port is not None else int(settings.get("port") or 8797)
    app = server_mod.App(
        data, hosts=hosts, port=port, extra_hosts=extra, idle_exit=args.idle_exit,
        lang=args.lang or settings.get("language") or "auto", author=args.author or settings.get("author"),
        hermes_bin=args.hermes_bin, quiet=args.quiet, tailnet_name=args.tailnet_name,
        allow_lan=args.allow_lan or settings.get("allow_lan") is True,
    )
    try:
        app.start()
    except server_mod.AlreadyRunning as exc:
        print(f"artifacts server already running: {exc.url}", file=sys.stderr)
        print(exc.url)
        return 3
    except server_mod.BindRefused as exc:
        print(f"artifacts server not started: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"cannot listen on {', '.join(hosts)}:{port}: {exc}", file=sys.stderr)
        return 2

    def stop(_signum=None, _frame=None):
        threading.Thread(target=app.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, stop)
    print(f"{app.local_url()}/", flush=True)
    try:
        while not app.wait(0.5):
            pass
    except KeyboardInterrupt:
        app.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
