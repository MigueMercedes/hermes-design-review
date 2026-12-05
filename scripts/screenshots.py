#!/usr/bin/env python3
"""Regenerate the README and catalog screenshots in ``docs/img/`` from the demo mockup.

    uv run --no-project --with playwright==1.65.3 python scripts/screenshots.py [--chrome PATH] [--port 18790]

It copies ``docs/demo/refund-flow`` and a fresh data dir into a temporary folder, adds two pin comments and
one answered decision there, starts ``serve.py`` on a loopback port, takes the pictures with Playwright's
Chromium (or ``--chrome``), stops the server and deletes the temporary folder. It never touches your own
data dir, never posts a review and makes no network request outside loopback.

Without ``--chrome``, Playwright's Chromium must be installed first
(``uv run --no-project --with playwright==1.65.3 playwright install chromium``).

The Design page pictures (``design-page.png``) need a running Hermes Webapp and are taken by hand; see
CONTRIBUTING.md, "Running the tests".
"""

from __future__ import annotations

import argparse
import base64
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
DEMO = PLUGIN_DIR / "docs" / "demo" / "refund-flow"
OUT = PLUGIN_DIR / "docs" / "img"
ID = "refund-flow"

sys.path.insert(0, str(PLUGIN_DIR))


def free_port(start: int) -> int:
    for port in range(start, start + 10):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"no free port in {start}-{start + 9}")


def prepare(tmp: Path) -> Path:
    """Copy the demo, register it in a fresh data dir and add the review state the pictures show."""
    from artifacts_core import comments, store

    folder = tmp / "mockups" / ID
    shutil.copytree(DEMO, folder)
    data = tmp / "data"
    store.add(folder, title="Refund flow", project="shop", id=ID, data=data)

    dec = folder / "decisions.md"
    text = dec.read_text(encoding="utf-8")
    text = text.replace("- [ ] **Recommendation:** any staff member up to USD 100",
                        "- [x] **Recommendation:** any staff member up to USD 100", 1)
    text = text.replace("**Write:**\n\n---\n\n### R2.",
                        "**Write:** Show the manager's name on the receipt.\n\n---\n\n### R2.", 1)
    dec.write_text(text, encoding="utf-8")

    c1, _ = comments.add(folder, screen="2-refund-form.html", viewport="desktop", x=0.83, y=330.0,
                         text="Can the reason be optional when the item arrived damaged?", author="Ana",
                         data=data)
    comments.update(folder, c1["id"], reply="Yes: it defaults to «Item arrived damaged» and can be left as is.",
                    author="hermes", data=data)
    comments.add(folder, screen="3-confirm.html", viewport="desktop", x=0.32, y=250.0,
                 text="Make «Put items back in stock» unchecked for opened items.", author="Ana", data=data)
    store.set_status(ID, "review", data)
    return data


def start_server(data: Path, port: int) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ARTIFACTS_")}
    proc = subprocess.Popen([sys.executable, "-I", str(PLUGIN_DIR / "serve.py"), "--data-dir", str(data),
                             "--port", str(port), "--lang", "en", "--author", "Ana", "--hermes-bin", "none",
                             "--quiet"], stdin=subprocess.DEVNULL, env=env)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1):
                return proc
        except OSError:
            time.sleep(0.2)
    proc.terminate()
    raise SystemExit("the viewer did not start")


def banner_html(canvas_png: Path) -> str:
    img = base64.b64encode(canvas_png.read_bytes()).decode()
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
body {{ margin:0; width:1280px; height:640px; overflow:hidden; font-family: system-ui, sans-serif;
  background: linear-gradient(135deg, #eef2ff 0%, #f8fafc 60%); display:flex; align-items:center; }}
.text {{ width:430px; padding:0 40px 0 64px; flex:none; }}
h1 {{ font-size:54px; line-height:1.05; margin:0 0 18px; color:#1d2330; letter-spacing:-.02em; }}
p {{ font-size:21px; line-height:1.4; color:#475467; margin:0; }}
.shot {{ flex:1; height:520px; border-radius:14px 0 0 14px; overflow:hidden;
  box-shadow: 0 20px 50px rgba(30,41,59,.18); border:1px solid #d0d5dd; border-right:0; }}
.shot img {{ height:100%; display:block; }}
</style></head><body><div class="text"><h1>Design Review</h1>
<p>Review clickable HTML mockups on one canvas before anything is coded. Pins, decisions and versions,
local to your machine, for Hermes Agent.</p></div>
<div class="shot"><img src="data:image/png;base64,{img}"></div></body></html>"""


def shoot(base: str, chrome: str | None) -> None:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=chrome or None)
        ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, color_scheme="light")
        page = ctx.new_page()

        def go(query: str, wait: int = 3500) -> None:
            page.goto(f"{base}/a/{ID}?lang=en&theme=light&{query}")
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(wait)

        go("panel=0")
        page.screenshot(path=str(OUT / "canvas.png"))
        go("panel=decisions")
        page.screenshot(path=str(OUT / "decisions.png"))
        go("screen=2-refund-form.html&comment=c1&panel=0")
        page.screenshot(path=str(OUT / "pins.png"))

        go("panel=decisions")
        wide = OUT / ".banner-src.png"
        page.screenshot(path=str(wide))
        banner = browser.new_context(viewport={"width": 1280, "height": 640}, device_scale_factor=1).new_page()
        banner.set_content(banner_html(wide))
        banner.wait_for_timeout(300)
        banner.screenshot(path=str(OUT / "banner.png"))
        wide.unlink()
        browser.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--chrome", help="Chrome or Chromium binary (default: Playwright's Chromium)")
    ap.add_argument("--port", type=int, default=18790, help="first loopback port to try (default 18790)")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="design-review-shots-"))
    proc = None
    try:
        data = prepare(tmp)
        port = free_port(a.port)
        proc = start_server(data, port)
        shoot(f"http://127.0.0.1:{port}", a.chrome)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"Wrote {', '.join(sorted(p.name for p in OUT.glob('*.png')))} to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
