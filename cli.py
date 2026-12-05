"""``hermes artifacts ...`` — argparse tree and handlers.

Hermes calls :func:`setup_parser` with the ``artifacts`` subparser and :func:`handle` with the parsed
namespace; :func:`main` runs the same tree standalone (tests, ``python -m``). Exit codes: 0 ok,
1 runtime error, 2 usage error.
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from . import tools
from .artifacts_core import comments as comments_mod
from .artifacts_core import i18n, links, paths, store
from .artifacts_core import notify as notify_mod
from .artifacts_core import stall as stall_mod
from .artifacts_core import watch as watch_mod

PROG = "hermes artifacts"
HELP = "Review clickable HTML mockups (artifacts) in a local viewer"
DESCRIPTION = """\
Artifacts are folders of static HTML screens (clickable mockups) reviewed before anything is coded.
The viewer shows every screen on a canvas with the flow arrows, pin comments and a decisions panel.

Common commands:
  hermes artifacts scan ~/projects --remember   adopt mockup folders under a root
  hermes artifacts list                         what is registered
  hermes artifacts open <id>                    start the viewer and print its URL (--browser opens it)
  hermes artifacts feedback <id>                what the reviewer decided
  hermes artifacts export <id> --screen <f>     PDF of a screen (honours @page size) to print
  hermes artifacts share <id>                   screenshot + link through `hermes send`
"""

KNOWN_SETTINGS = dict(paths.DEFAULT_SETTINGS)
KNOWN_SETTINGS.update({"hermes_bin": "", "tailnet": False, "allow_lan": False,
                       "open_browser": False})  # `open` launches the browser only when true or with --browser
EXIT_TIMEOUT = 3  # `wait` gave up: no submission within --timeout


class CLIError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


class UsageError(CLIError):
    def __init__(self, message: str):
        super().__init__(message, 2)


# =========================================================================== output


class Style:
    """Calm terminal styling: bold headers, one soft accent, dim labels; off without a TTY or with NO_COLOR."""

    def __init__(self, stream=None):
        stream = stream or sys.stdout
        isatty = getattr(stream, "isatty", lambda: False)
        self.on = bool(isatty()) and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"

    def _wrap(self, code: str, text: Any) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else str(text)

    def bold(self, text: Any) -> str:
        return self._wrap("1", text)

    def accent(self, text: Any) -> str:
        return self._wrap("38;5;110", text)

    def dim(self, text: Any) -> str:
        return self._wrap("2", text)


def out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def err(text: str) -> None:
    sys.stderr.write(text + "\n")


def jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return jsonable(dataclasses.asdict(obj))
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if hasattr(obj, "__dict__"):
        return jsonable({k: v for k, v in vars(obj).items() if not k.startswith("_")})
    return str(obj)


def print_json(obj: Any) -> None:
    out(json.dumps(jsonable(obj), ensure_ascii=False, indent=2))


def table(rows: list[list[Any]], headers: list[str], st: Style, indent: str = "") -> None:
    cells = [[str(c) if c is not None else "" for c in r] for r in rows]
    widths = [len(h) for h in headers]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    last = len(headers) - 1

    def line(values: list[str]) -> str:
        return indent + "  ".join(v if i == last else v.ljust(widths[i]) for i, v in enumerate(values)).rstrip()

    out(st.dim(line(headers)))
    for r in cells:
        out(line(r))


def kv(pairs: list[tuple[str, Any]], st: Style, indent: str = "  ") -> None:
    shown = [(k, v) for k, v in pairs if v not in (None, "", [])]
    width = max((len(k) for k, _ in shown), default=0)
    for k, v in shown:
        out(f"{indent}{st.dim(k.ljust(width))}  {v}")


def one_line(text: Any, limit: int = 100) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def card_text(kanban: Any) -> str:
    return f"{kanban['board']}:{kanban['task_id']}" if isinstance(kanban, dict) and kanban.get("board") else ""


# =========================================================================== helpers


def _artifact(artifact_id: str) -> store.Artifact:
    try:
        return tools.get_artifact(artifact_id)
    except tools.UnknownArtifact as exc:
        raise CLIError(str(exc).capitalize()) from None


def _card(value: str | None) -> dict[str, str] | None:
    if not value:
        return None
    try:
        return links.parse_card(value)
    except ValueError as exc:
        raise UsageError(str(exc)) from None


def _templates():
    try:
        return tools.templates_module()
    except ImportError as exc:
        raise CLIError(f"project templates are not available: {exc}") from None


def _print_urls(u: dict[str, str | None], st: Style, indent: str = "  ") -> None:
    out(f"{indent}{st.accent(u['local'])}")
    if u.get("tailnet"):
        out(f"{indent}{st.accent(u['tailnet'])}")


def _print_findings(findings: list[dict], st: Style, indent: str = "  ") -> None:
    for f in findings:
        level = str(f.get("level", "warn"))
        tag = st.bold(level) if level == "error" else st.dim(level)
        out(f"{indent}{tag}  {st.dim(f.get('code', ''))}  {f.get('message', '')}")


# =========================================================================== commands


def cmd_list(a: argparse.Namespace, st: Style) -> int:
    if a.status and a.status not in store.STATUSES:
        raise UsageError(f"status must be one of {', '.join(store.STATUSES)}")
    items = tools.list_items(a.project, a.status)
    if a.json:
        print_json({"artifacts": items})
        return 0
    if not items:
        out("No artifacts registered." if not (a.project or a.status) else "No artifacts match.")
        out(st.dim("Add one with `hermes artifacts add <folder>` or `hermes artifacts scan <root> --remember`."))
        return 0
    rows = []
    for i in items:
        dec = i["decisions"]
        rows.append([i["id"], "missing" if i["missing"] else i["status"], i["project"], i["screens"],
                     f"{dec['answered']}/{dec['total']}" if dec["total"] else "-",
                     i["comments"]["open"] or "-", one_line(i["title"], 48)])
    table(rows, ["ID", "STATUS", "PROJECT", "SCREENS", "DECIDED", "OPEN", "TITLE"], st)
    running = links.running()
    root = links.base_urls(running, None if running else paths.load_settings())
    note = "viewer running at" if running else "viewer not running; `hermes artifacts open` starts it at"
    out(st.dim(f"\n{note} {root['local']}"))
    if running and running.get("fenced") and not paths.kanban_fenced():
        err(st.dim(links.FENCED_VIEWER_NOTE))
    return 0


def cmd_show(a: argparse.Namespace, st: Style) -> int:
    _artifact(a.id)
    d = tools.details(a.id)
    if a.json:
        print_json(d)
        return 0
    out(st.bold(d["title"]))
    template = d.get("template")
    kv([("id", d["id"]), ("project", d["project"]), ("status", "missing folder" if d["missing"] else d["status"]),
        ("created", d.get("created")), ("updated", d.get("updated")), ("path", d["path"]),
        ("card", card_text(d.get("kanban"))),
        ("template", template.get("project") if isinstance(template, dict) else template),
        ("versions", len(d["versions"]) or None), ("error", d.get("error")),
        ("url", st.accent(d["url"])), ("tailnet", st.accent(d["tailnet_url"]) if d.get("tailnet_url") else None)],
       st)
    if d["screens"]:
        out()
        out(st.bold(f"Screens ({len(d['screens'])})"))
        table([[s.get("label") or "", s["title"], "" if s["kind"] == "step" else s["kind"], s["key"]]
               for s in d["screens"]], ["#", "TITLE", "KIND", "FILE"], st, indent="  ")
    dec = d["decisions"]
    if dec["total"]:
        out()
        out(st.bold(f"Decisions {dec['answered']}/{dec['total']}") + st.dim(f"  {dec.get('file') or ''}"))
        for b in dec["items"]:
            mark = st.accent("✓") if b["answered"] else st.dim("·")
            out(f"  {mark} {b['key']}. {one_line(b['title'], 80)}")
    if d["open_comments"]:
        out()
        out(st.bold(f"Open comments ({len(d['open_comments'])})"))
        for c in d["open_comments"]:
            out(f"  {st.dim(c['id'])}  {c['screen']}  {one_line(c['text'], 80)}")
    return 0


def cmd_feedback(a: argparse.Namespace, st: Style) -> int:
    _artifact(a.id)
    if a.md:  # an export to paste somewhere: reading it does not count as the agent having read the comments
        sys.stdout.write(tools.markdown_digest(tools.feedback(a.id, mark_seen=False)))
        return 0
    fb = tools.feedback(a.id, mark_seen=True)
    if a.json:
        print_json(fb)
        return 0
    out(st.bold(fb["title"]) + st.dim(f"  {fb['id']} · {fb['status']}"))
    review = fb.get("review")
    if review:
        who = f" by {review['author']}" if review.get("author") else ""
        when = f" on {review['at']}" if review.get("at") else ""
        out(f"  {st.dim('review')}  {st.bold(fb.get('outcome') or review.get('verdict'))}{who}{when}")
        if review.get("note"):
            out(f"  {st.dim('note')}    {one_line(review['note'], 200)}")
    else:
        out(st.dim("  no review verdict yet"))
    dec = fb["decisions"]
    out()
    if dec["total"]:
        out(st.bold(f"Decisions {dec['answered']}/{dec['total']}  (round {dec.get('round', 1)})"))
        for b in dec["items"]:
            tag = f" [round {b['round']}]" if b.get("round") else ""
            out(f"  {b['key']}. {one_line(b['title'], 90)}{st.dim(tag)}")
            if not b["answered"]:
                out(f"      {st.dim('no answer')}")
            for o in b["chosen"]:
                shown = f"{o['label']}: {o['text']}" if o["label"] and o["text"] else (o["label"] or o["text"])
                out(f"      {st.dim('chose')}  {one_line(shown, 160)}")
            if b["answer"]:
                for i, line in enumerate(b["answer"].splitlines() or [""]):
                    out(f"      {st.dim('wrote' if i == 0 else '     ')}  {line}")
                if b.get("needs_reply"):
                    out(f"      {st.accent('NO REPLY YET')}  hermes artifacts reply-decision {fb['id']} {b['key']} "
                        "--status done|not_done|no_fit|explained -m \"...\"")
            for r in b.get("replies") or []:
                out(f"      {st.dim('agent')}  {r['status']}: {one_line(r['text'], 140)}")
    else:
        out(st.dim("No decisions file." if not dec.get("file") else "No open decisions."))
    out()
    if fb["open_comments"]:
        out(st.bold(f"Open comments ({len(fb['open_comments'])})"))
        for c in fb["open_comments"]:
            out(f"  {st.dim(c['id'])}  {c['screen']} {st.dim('· ' + str(c.get('viewport')))}  {one_line(c['text'], 120)}")
            for r in c.get("replies") or []:
                out(f"        {st.dim('↳ ' + str(r.get('author') or ''))}  {one_line(r.get('text'), 110)}")
    else:
        out(st.dim("No open comments."))
    out()
    _print_urls({"local": fb["url"], "tailnet": fb.get("tailnet_url")}, st, indent="")
    stalled = fb.get("stall")
    if stalled and stalled.get("stalled"):
        out()
        out(st.bold("STALLED") + f"  {_stall_text(fb['id'], stalled)}")
    return 0


def _stall_text(artifact_id: str, s: dict) -> str:
    read = "read by an agent" if s.get("read") else "not read by an agent"
    return (f"«{s['outcome']}» was sent {s['minutes']} min ago ({read}) and no new version followed; "
            f"build it and `status review`, or `hermes artifacts ack {artifact_id}` if this round needs none")


def cmd_add(a: argparse.Namespace, st: Style) -> int:
    if a.status and a.status not in store.STATUSES:
        raise UsageError(f"status must be one of {', '.join(store.STATUSES)}")
    folder = Path(a.path).expanduser()
    if not folder.is_dir():
        raise CLIError(f"Not a folder: {folder}")
    res = tools.register_folder(str(folder.absolute()), title=a.title, project=a.project,
                                card=_card(a.card), status=a.status, artifact_id=a.id)
    if a.json:
        print_json(res)
        return 0
    out(f"Added {st.bold(res['id'])}  {st.dim(res['path'])}")
    kv([("title", res["title"]), ("project", res["project"]), ("status", res["status"]),
        ("card", card_text(res.get("kanban")))], st)
    _print_urls({"local": res["url"], "tailnet": res["tailnet_url"]}, st)
    if res["check"]:
        out()
        _print_findings(res["check"], st)
    return 0


def cmd_scan(a: argparse.Namespace, st: Style) -> int:
    roots = [str(Path(r).expanduser().absolute()) for r in a.roots] if a.roots else store.roots()
    if not roots:
        raise UsageError("no remembered roots; pass a folder: hermes artifacts scan <root> [--remember]")
    for r in roots:
        if not Path(r).is_dir():
            raise CLIError(f"Not a folder: {r}")
    if a.remember:
        for r in roots:
            store.add_root(r)
    skipped: list[dict] = []  # folders the store refused (sensitive places, no screens)
    if "errors" in inspect.signature(store.scan).parameters:
        adopted = store.scan(roots, errors=skipped)
    else:
        adopted = store.scan(roots)
    missing = [{"id": x.id, "path": str(x.path)} for x in store.all_artifacts() if x.missing]
    if a.json:
        print_json({"roots": roots, "adopted": adopted, "skipped": skipped, "missing": missing,
                    "remembered": bool(a.remember)})
        return 0
    out(f"Scanned {len(roots)} root{'s' if len(roots) != 1 else ''}; adopted {st.bold(len(adopted))} new "
        f"artifact{'s' if len(adopted) != 1 else ''}.")
    if adopted:
        table([[x["id"], x["path"]] for x in adopted], ["ID", "PATH"], st, indent="  ")
    if skipped:
        out()
        out(st.dim(f"Skipped ({len(skipped)}):"))
        for x in skipped:
            out(f"  {x.get('path')}  {st.dim(one_line(x.get('error'), 120))}")
    if missing:
        out()
        out(st.dim(f"Folders that vanished ({len(missing)}); remove them with `hermes artifacts remove <id>`:"))
        for x in missing:
            out(f"  {x['id']}  {st.dim(x['path'])}")
    if a.remember:
        out(st.dim("Roots remembered; `hermes artifacts scan` rescans them."))
    return 0


def cmd_remove(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    store.remove(art.id, purge_versions=a.purge_versions)
    if a.json:
        print_json({"removed": art.id, "purged_versions": bool(a.purge_versions)})
        return 0
    out(f"Unregistered {st.bold(art.id)}; the folder {st.dim(str(art.path))} was not touched.")
    if a.purge_versions:
        out(st.dim("Saved versions deleted."))
    return 0


def cmd_new(a: argparse.Namespace, st: Style) -> int:
    mod = _templates()
    settings = paths.load_settings()
    screens = [s.strip() for s in a.from_.split(",") if s.strip()] if a.from_ else None
    card = _card(a.card) or links.worker_card()
    try:
        folder = mod.scaffold(a.slug, project=a.project, title=a.title, dir=a.dir, screens=screens, card=card,
                              lang=i18n.resolve_lang(settings.get("language")),
                              allow_stale=getattr(a, "allow_stale", None), git_fetch=not getattr(a, "no_fetch", False))
    except getattr(mod, "StaleTemplate", ()) as exc:
        if a.json:
            print_json({"error": "template_stale", "message": str(exc), "freshness": exc.report})
        else:
            err(str(exc))
        return 4
    folder = Path(folder)
    artifact_id = store.find_by_path(folder)
    u = links.urls(artifact_id) if artifact_id else {"local": None, "tailnet": None}
    fresh: dict[str, Any] = {}
    used_template = False
    if artifact_id:
        tpl = store.get(artifact_id).manifest.get("template")
        if isinstance(tpl, dict):
            used_template = True
            raw = tpl.get("freshness")
            fresh = raw if isinstance(raw, dict) else {}
    status = fresh.get("status") or ("untracked" if used_template else None)
    res = {"id": artifact_id, "path": str(folder), "url": u["local"], "tailnet_url": u["tailnet"], "card": card,
           "template_freshness": status}
    if a.json:
        print_json(res)
        return 0
    out(f"Created {st.bold(artifact_id or a.slug)}  {st.dim(str(folder))}")
    if status == "untracked":
        out(f"  {st.bold('warn')}  the {a.project} template has no repo, so nothing checks that its screens match "
            f"the product: `hermes artifacts template init {a.project} --repo PATH`")
    elif fresh.get("allowed_stale"):
        out(f"  {st.bold('warn')}  built from {fresh.get('status')} template screens "
            f"(allowed: {fresh['allowed_stale']}); tell the reviewer")
    if u["local"]:
        _print_urls(u, st)
    out(st.dim("Edit the screens and the decisions file, then `hermes artifacts open "
               f"{artifact_id or a.slug}`."))
    return 0


def cmd_open(a: argparse.Namespace, st: Style) -> int:
    if a.id:
        _artifact(a.id)
    info = links.ensure_server()
    u = links.urls(a.id, screen=a.screen, info=info)
    design = None if a.screen else links.design_url(a.id)
    if a.json:
        print_json({**u, "design": design, "started": info.get("spawned", False), "pid": info.get("pid")})
    else:
        if info.get("note"):
            err(st.dim(info["note"]))
        if design:
            out(f"{st.accent(design)}  {st.dim('Design page in the Hermes Webapp (best on this computer)')}")
        _print_urls(u, st, indent="")
        if info.get("spawned"):
            out(st.dim(f"viewer started in the background (pid {info.get('pid')}); "
                       "`hermes artifacts stop` stops it"))
    want = a.browser or (bool(paths.load_settings().get("open_browser")) and not a.no_browser)
    if want and not a.json:  # a launched browser may print to our stdout: keep --json pure
        try:
            webbrowser.open(design or u["local"])
        except Exception as exc:
            err(f"could not open a browser: {exc}")
    return 0


def cmd_serve(a: argparse.Namespace, st: Style) -> int:
    data = paths.data_dir()
    settings = dict(paths.load_settings(data))
    info = links.running(data)
    if info:
        raise CLIError(f"A viewer server is already running at {links.base_urls(info)['local']}; "
                       "stop it with `hermes artifacts stop` first")
    if a.port is not None:
        settings["port"] = a.port
    if a.allow_lan:
        settings["allow_lan"] = True
    plan = links.network_plan(settings, a.tailnet)
    if a.hosts:
        plan["hosts"] = list(dict.fromkeys(a.hosts + plan["hosts"][1:]))
    if plan["note"]:
        err(f"tailnet: {plan['note']}")
    port = int(settings.get("port") or 8797)
    for h in plan["hosts"]:
        if port and links.port_in_use(h, port):
            raise CLIError(f"Port {port} on {h} is used by another program; use --port N")
    argv = links.server_argv(data, settings, hosts=plan["hosts"], port=port, extra_hosts=plan["extra_hosts"],
                             tailnet_name=plan["tailnet_name"], idle_exit=a.idle_exit or 0,
                             hermes_bin=links.resolve_hermes_bin(settings), quiet=False)
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=paths.child_env())
    try:
        deadline = time.monotonic() + 8
        info = None
        while time.monotonic() < deadline and proc.poll() is None:
            info = links.running(data)
            if info and int(info.get("pid") or 0) == proc.pid:
                break
            time.sleep(0.15)
        if proc.poll() is not None:
            raise CLIError(f"The viewer server exited with code {proc.returncode}")
        if not info:
            proc.terminate()
            raise CLIError("The viewer server did not answer within 8 s")
        u = links.urls(None, info=info)
        if a.json:
            print_json({**u, "pid": proc.pid, "port": info.get("port"), "hosts": info.get("hosts")})
        else:
            out(st.bold("Artifacts viewer"))
            _print_urls(u, st)
            out(st.dim("Ctrl+C stops it."))
        sys.stdout.flush()
        if a.open and not a.json:
            try:
                webbrowser.open(u["local"])
            except Exception as exc:
                err(f"could not open a browser: {exc}")
        return proc.wait() or 0
    except KeyboardInterrupt:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def cmd_stop(a: argparse.Namespace, st: Style) -> int:
    res = links.stop_server()
    if a.json:
        print_json(res)
    elif res["stopped"]:
        out(f"Stopped the viewer server at {res['url']} (pid {res['pid']}).")
    else:
        out("The viewer server is not running.")
    return 0


def cmd_status(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    before = len(art.manifest.get("versions") or [])
    art = store.set_status(art.id, a.status)
    versions = art.manifest.get("versions") or []
    saved = versions[-1]["n"] if len(versions) > before else None
    if a.json:
        print_json({"id": art.id, "status": art.status, "version": saved})
        return 0
    out(f"{st.bold(art.id)} is now {st.accent(art.status)}" + (f"; saved version {saved}" if saved else ""))
    return 0


def cmd_snapshot(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    entry = store.snapshot(art.id, a.message or "")
    if a.json:
        print_json(entry)
        return 0
    label = f" \"{entry['label']}\"" if entry.get("label") else ""
    out(f"Saved version {st.bold(entry['n'])}{label} of {art.id}.")
    return 0


def cmd_versions(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    versions = store.versions(art.id)
    if a.json:
        print_json({"id": art.id, "versions": versions})
        return 0
    if not versions:
        out(f"{art.id} has no saved versions; `hermes artifacts snapshot {art.id}` saves one.")
        return 0
    table([[v.get("n"), v.get("at"), v.get("status"), v.get("label") or ""] for v in versions],
          ["N", "SAVED", "STATUS", "LABEL"], st)
    return 0


def cmd_link(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    card = _card(a.card)
    art = store.update_meta(art.id, {"kanban": card})
    res: dict[str, Any] = {"id": art.id, "kanban": card, "comment": "skipped", "detail": ""}
    if not a.no_comment:
        settings = paths.load_settings()
        lang = i18n.resolve_lang(settings.get("language"))
        body = links.link_comment_body(art, links.urls(art.id), lang)
        ok, detail = links.kanban_comment(card["board"], card["task_id"], body,
                                          links.resolve_hermes_bin(settings))
        if not ok and detail == paths.FENCED_MSG:
            # Hermes fences this process (an agent started it): the agent posts the body on its own card.
            res["comment"], res["detail"], res["comment_body"] = "fenced", detail, body
        else:
            res["comment"], res["detail"] = ("posted" if ok else "failed"), detail
    if a.json:
        print_json(res)
    else:
        out(f"Linked {st.bold(art.id)} to card {card_text(card)}.")
        if res["comment"] == "posted":
            out(st.dim("Posted a comment with the viewer link on the card."))
        elif res["comment"] == "fenced":
            out("Hermes fences kanban writes from this process: post this on the card with kanban_comment:")
            out()
            out(res["comment_body"].rstrip("\n"))
        elif res["comment"] == "failed":
            err(f"The comment was not posted: {res['detail']}")
    return 1 if res["comment"] == "failed" else 0


def cmd_wait(a: argparse.Namespace, st: Style) -> int:
    """Block until the reviewer presses the final button, then print the submission."""
    art = _artifact(a.id)
    if a.timeout < 0:
        raise UsageError("--timeout cannot be negative")
    try:
        sub = notify_mod.wait(art.id, a.timeout, poll=a.poll)
    except KeyboardInterrupt:
        return 130
    if sub is None:
        if a.json:
            print_json({"id": art.id, "submission": None, "timeout": a.timeout})
        else:
            err(f"no submission for {art.id} in {a.timeout:g} s")
        return EXIT_TIMEOUT
    if a.json:
        print_json(sub)
    else:
        out(notify_mod.render(sub).rstrip("\n"))
        failed = [d for d in sub.get("delivery") or [] if not d.get("ok")]
        for d in failed:
            err(f"delivery by {d['channel']} failed: {d['detail']}")
    return 0


def cmd_watch(a: argparse.Namespace, st: Style) -> int:
    """Block until a new open comment appears, then print it with the context to act on it."""
    art = _artifact(a.id)
    if a.timeout < 0:
        raise UsageError("--timeout cannot be negative")
    try:
        batch = watch_mod.watch(art.id, a.timeout, poll=a.poll, window=a.window,
                                include_existing=a.include_existing)
    except KeyboardInterrupt:
        return 130
    except store.NotFound as exc:
        raise CLIError(str(exc)) from None
    if batch is None:
        if a.json:
            print_json({"id": art.id, "comments": [], "timeout": a.timeout})
        else:
            err(f"no new comment on {art.id} in {a.timeout:g} s")
        return EXIT_TIMEOUT
    if a.json:
        print_json(batch)
    else:
        out(watch_mod.render(batch))
    return 0


def cmd_resolve(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    if art.missing:
        raise CLIError(f"The folder of {art.id} is missing: {art.path}")
    try:
        comment, _all = comments_mod.update(art.path, a.comment_id, resolved=True,
                                            resolved_note=a.message if a.message is not None else None)
    except comments_mod.UnknownComment:
        ids = [c["id"] for c in comments_mod.load_safe(art.path)]
        raise CLIError(f"{art.id} has no comment {a.comment_id!r} (comments: {', '.join(ids) or 'none'})") from None
    if a.json:
        print_json(comment)
        return 0
    out(f"Resolved {comment['id']} on {art.id}" + (f": {comment['resolved_note']}" if comment.get("resolved_note")
                                                    else "."))
    return 0


def cmd_reply_decision(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    try:
        reply = store.add_decision_reply(art.id, a.key, a.status, a.message, a.screen or [])
    except store.InvalidValue as exc:
        raise CLIError(str(exc)) from None
    if a.json:
        print_json(reply)
        return 0
    left = tools.rounds_mod.needs_reply(store.get(art.id).manifest)
    out(f"Replied to {a.key} on {art.id} ({reply['status']})."
        + (f" Still without a reply: {', '.join(left)}." if left else " Every written answer has a reply."))
    return 0


def cmd_pending(a: argparse.Namespace, st: Style) -> int:
    """Submissions nobody has read yet, across every artifact (an agent that lost its `wait`), and verdict rounds
    that stalled (no new version in time)."""
    found, stalled = [], []
    settings = paths.load_settings()
    for art in store.all_artifacts():
        subs = [s for s in notify_mod.submissions(art.id) if not s.get("consumed_at")]
        if subs:
            found.append({"id": art.id, "title": art.manifest.get("title") or art.id,
                          "outcome": subs[-1].get("outcome"), "at": subs[-1].get("at"), "count": len(subs)})
        s = stall_mod.status(art, settings)
        if s and s["stalled"]:
            stalled.append({"id": art.id, **s})
    if a.json:
        print_json({"pending": found, "stalled": stalled})
        return 0
    if not found and not stalled:
        out("No unread reviews.")
        return 0
    if found:
        table([[f["id"], f["outcome"], f["at"], f["count"]] for f in found], ["ARTIFACT", "OUTCOME", "AT", "N"], st)
        out(st.dim("read one with: hermes artifacts wait <id> --timeout 1"))
    if stalled:
        if found:
            out()
        out(st.bold(f"Stalled ({len(stalled)}): a verdict with no new version yet"))
        table([[s["id"], s["outcome"], s["since"], s["minutes"], "yes" if s["read"] else "no"] for s in stalled],
              ["ARTIFACT", "OUTCOME", "SENT", "MIN", "READ"], st, indent="  ")
        out(st.dim("act on it (hermes artifacts feedback <id>), or silence it: hermes artifacts ack <id>"))
    return 0


def cmd_ack(a: argparse.Namespace, st: Style) -> int:
    """Silence the stalled notice of the current verdict round."""
    art = _artifact(a.id)
    res = stall_mod.ack(art.id)
    if a.json:
        print_json({"id": art.id, "acked": bool(res), **(res or {})})
        return 0
    if res is None:
        out(f"{art.id}: no verdict round is waiting for a new version; nothing to acknowledge.")
    else:
        out(f"Acknowledged the «{res['outcome']}» round of {art.id}: no stalled notice for it.")
    return 0


def cmd_shot(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    files = links.shoot(art.id, screen=a.screen, viewport=a.viewport, overview=a.overview, out=a.out)
    if a.json:
        print_json({"id": art.id, "files": [str(f) for f in files]})
        return 0
    for f in files:
        out(str(f))
    return 0


def cmd_export(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    files = links.export_pdf(art.id, screen=a.screen, out=a.out)
    if a.json:
        print_json({"id": art.id, "files": [str(f) for f in files]})
        return 0
    for f in files:
        out(str(f))
    return 0


def cmd_share(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    res = links.share(art.id, target=a.to, dry_run=a.dry_run)
    if a.json:
        print_json(res)
    elif a.dry_run:
        out(st.dim("dry run, nothing sent; the command would be:"))
        out(shlex.join(res["command"]))
        out()
        out(f"{st.dim('image')}  {res['image_path']}")
    elif res["sent"]:
        out(f"Sent {art.id} to {res['target']}.")
        out(f"{st.dim('image')}  {res['image_path']}")
    else:
        err(f"Not sent: {res['detail']}")
        out(f"{st.dim('image')}  {res['image_path']}")
    return 0 if (a.dry_run or res["sent"]) else 1


def cmd_check(a: argparse.Namespace, st: Style) -> int:
    art = _artifact(a.id)
    mod = _templates()
    findings = list(mod.check(art.id) or [])
    errors = [f for f in findings if f.get("level") == "error"]
    if a.json:
        print_json({"id": art.id, "findings": findings, "ok": not errors})
    elif not findings:
        out(f"{art.id}: no problems found.")
    else:
        out(st.bold(f"{art.id}: {len(errors)} error{'s' if len(errors) != 1 else ''}, "
                    f"{len(findings) - len(errors)} warning{'s' if len(findings) - len(errors) != 1 else ''}"))
        _print_findings(findings, st)
    return 1 if errors else 0


def _template_fields(t: Any) -> dict[str, Any]:
    d = jsonable(t)
    if not isinstance(d, dict):
        return {"project": str(d)}
    screens = d.get("screens")
    return {**d, "screen_count": len(screens) if isinstance(screens, list) else (screens or 0)}


def _print_freshness(rep: dict[str, Any], st: Style) -> None:
    head = f"{rep['project']}: {rep['status']}"
    if rep.get("repo"):
        head += f"  {st.dim(rep['repo'] + ' @ ' + (rep.get('branch') or '?'))}"
    out(st.bold(head))
    if not rep.get("tracked"):
        out(f"  {st.bold('warn')}  no repo recorded: `hermes artifacts template init {rep['project']} --repo PATH`, "
            f"then recapture the screens")
    for r in rep.get("screens") or []:
        tag = r["status"] if r["status"] == "fresh" else st.bold(r["status"].upper())
        commit = (r.get("captured_commit") or "")[:9] or "-"
        out(f"  {tag}  {r['name']}  {st.dim(commit)}  {r.get('reason') or ''}")
        for c in (r.get("commits") or [])[:5]:
            out(f"      {st.dim(c['sha'][:9])} {c['date'][:16]}  {c['subject'][:90]}")
        if r.get("total", 0) > 5:
            out(st.dim(f"      (+{r['total'] - 5} more)"))
        for n in r.get("notes") or []:
            out(st.dim(f"      note: {n}"))
    if rep["status"] != "fresh":
        out(st.dim("Recapture stale/unknown screens from the current branch before building a mockup on them: "
                   f"`hermes artifacts template capture {rep['project']} <name> --url URL`."))


def cmd_template(a: argparse.Namespace, st: Style) -> int:
    mod = _templates()
    action = a.template_cmd
    if action == "list":
        items = [_template_fields(t) for t in (mod.list() or [])]
        if a.json:
            print_json({"templates": items})
        elif not items:
            out("No project templates yet. `hermes artifacts template init <project>` creates one.")
        else:
            table([[t.get("project"), t.get("title") or "", t["screen_count"], t.get("path") or ""] for t in items],
                  ["PROJECT", "TITLE", "SCREENS", "PATH"], st)
        return 0
    if action == "show":
        t = mod.get(a.project)
        if not t:
            raise CLIError(f"No template for project {a.project!r}; `hermes artifacts template init {a.project}`")
        d = _template_fields(t)
        if a.json:
            print_json(d)
            return 0
        out(st.bold(d.get("title") or d.get("project") or a.project))
        kv([("project", d.get("project") or a.project), ("path", d.get("path")), ("updated", d.get("updated")),
            ("artifacts", d.get("artifacts_dir")), ("repo", d.get("repo")), ("branch", d.get("branch")),
            ("ui paths", ", ".join(d.get("ui_paths") or []))], st)
        screens = d.get("screens") if isinstance(d.get("screens"), list) else []
        if screens:
            out()
            table([[s.get("name"), s.get("title") or "", s.get("source") or "", s.get("captured_at") or "",
                    ((s.get("provenance") or {}).get("commit") or "")[:9] if isinstance(s.get("provenance"), dict)
                    else "-"]
                   for s in screens if isinstance(s, dict)], ["NAME", "TITLE", "SOURCE", "CAPTURED", "COMMIT"], st, "  ")
        if not d.get("repo"):
            out(st.dim(f"\nNo repo: `hermes artifacts template init {a.project} --repo PATH` so "
                       f"`template check` can tell when a screen is older than the product."))
        return 0
    if action == "check":
        rep = mod.freshness(a.project, a.screens or None, git_fetch=not a.no_fetch)
        if a.json:
            print_json(rep)
        else:
            _print_freshness(rep, st)
        return 0 if rep["status"] == "fresh" and rep["tracked"] else 1
    if action == "init":
        res = mod.init(a.project, dir=a.dir, title=a.title, repo=a.repo, branch=a.branch, ui_paths=a.ui_paths)
        if a.json:
            print_json(res)
        else:
            d = _template_fields(res)
            out(f"Template for {st.bold(a.project)} ready" + (f"  {st.dim(d.get('path'))}" if d.get("path") else ""))
            out(st.dim(f"Capture real screens with `hermes artifacts template capture {a.project} <name> --url URL`."))
        return 0
    if action == "capture":
        if bool(a.url) == bool(a.html):
            raise UsageError("give exactly one of --url URL or --html FILE --base-url URL")
        if a.html and not a.base_url:
            raise UsageError("--html needs --base-url (the page's original URL, to resolve its assets)")
        res = mod.capture(a.project, a.name, url=a.url, html_path=a.html, base_url=a.base_url, title=a.title,
                          wait_ms=a.wait,
                          chrome=paths.load_settings().get("chrome_path") or None,
                          repo=a.repo, commit=a.commit, code_paths=a.paths, git_fetch=not a.no_fetch)
        d = jsonable(res)
        if a.json:
            print_json(d)
            return 0
        out(f"Captured {st.bold(a.name)} into the {a.project} template.")
        if isinstance(d, dict):
            kv([("file", d.get("html_path") or d.get("file")), ("assets", d.get("assets")),
                ("bytes", d.get("bytes"))], st)
            for w in d.get("warnings") or []:
                out(f"  {st.dim('warn')}  {w}")
            for f in d.get("failed") or []:
                out(f"  {st.dim('failed')}  {f.get('url') if isinstance(f, dict) else f}")
        return 0
    if action == "remove":
        res = mod.remove_screen(a.project, a.name)
        if a.json:
            print_json({"project": a.project, "removed": a.name, "result": res})
        else:
            out(f"Removed {a.name} from the {a.project} template.")
        return 0
    raise UsageError("template needs an action: list, show, init, check, capture or remove")


def _coerce_setting(key: str, value: str) -> Any:
    default = KNOWN_SETTINGS.get(key)
    v = value.strip()
    if isinstance(default, bool):
        if v.lower() in ("1", "true", "yes", "on"):
            return True
        if v.lower() in ("0", "false", "no", "off"):
            return False
        raise UsageError(f"{key} is true or false")
    if isinstance(default, int):
        try:
            n = int(v)
        except ValueError:
            raise UsageError(f"{key} is a number") from None
        if key == "port" and not 1 <= n <= 65535:
            raise UsageError("port must be between 1 and 65535")
        if n < 0:
            raise UsageError(f"{key} cannot be negative")
        return n
    if isinstance(default, list):
        return [x.strip() for x in v.split(",") if x.strip()]
    if key == "language" and v not in ("auto", "en", "es"):
        raise UsageError("language is auto, en or es")
    if key == "notify":
        v = v.lower()
        if v not in notify_mod.MODES:
            raise UsageError("notify is auto, kanban, command or off")
    return v


def cmd_config(a: argparse.Namespace, st: Style) -> int:
    settings = paths.load_settings()
    if a.key is None:
        every = {k: settings.get(k, KNOWN_SETTINGS.get(k)) for k in sorted(set(KNOWN_SETTINGS) | set(settings))}
        if a.json:
            print_json(every)
            return 0
        out(st.dim(str(paths.settings_path())))
        width = max((len(k) for k in every), default=0)
        for k, v in every.items():  # empty values too: they show what can be set
            shown = v if isinstance(v, str) and v else json.dumps(v, ensure_ascii=False)
            out(f"{st.dim(k.ljust(width))}  {shown}")
        return 0
    if a.key not in KNOWN_SETTINGS and a.key not in settings:
        raise UsageError(f"unknown setting {a.key!r}; known: {', '.join(sorted(KNOWN_SETTINGS))}")
    if a.unset:
        settings = paths.save_settings({a.key: None})
    elif a.value is not None:
        settings = paths.save_settings({a.key: _coerce_setting(a.key, a.value)})
    value = settings.get(a.key)
    if a.json:
        print_json({a.key: value})
    else:
        out(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    if (a.unset or a.value is not None) and a.key in ("port", "host", "tailnet", "extra_hosts") and links.running():
        err("restart the viewer to apply it: hermes artifacts stop && hermes artifacts open")
    return 0


COMMANDS: dict[str, Callable[[argparse.Namespace, Style], int]] = {
    "list": cmd_list, "show": cmd_show, "add": cmd_add, "scan": cmd_scan, "remove": cmd_remove,
    "new": cmd_new, "open": cmd_open, "serve": cmd_serve, "stop": cmd_stop, "status": cmd_status,
    "snapshot": cmd_snapshot, "versions": cmd_versions, "link": cmd_link, "feedback": cmd_feedback, "wait": cmd_wait, "watch": cmd_watch,
    "resolve": cmd_resolve, "reply-decision": cmd_reply_decision, "pending": cmd_pending, "ack": cmd_ack,
    "shot": cmd_shot, "export": cmd_export, "share": cmd_share, "check": cmd_check,
    "template": cmd_template, "config": cmd_config,
}


# =========================================================================== parser


def setup_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Build the ``artifacts`` subcommand tree on ``parser`` (Hermes' subparser or a standalone one)."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output only")
    sub = parser.add_subparsers(dest="artifacts_cmd", metavar="<command>")
    parser.set_defaults(_artifacts_parser=parser)

    def add(name: str, help_text: str, **kw) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text, parents=[common], **kw)
        return p

    p = add("list", "list registered artifacts")
    p.add_argument("--project", help="only this project")
    p.add_argument("--status", choices=store.STATUSES, help="only this status")

    p = add("show", "metadata, screens, decision progress, open comments and URLs")
    p.add_argument("id")

    p = add("add", "register a folder of HTML screens (writes artifact.json)")
    p.add_argument("path")
    p.add_argument("--title")
    p.add_argument("--project")
    p.add_argument("--id", help="explicit id (default: derived from the folder)")
    p.add_argument("--card", metavar="BOARD:TASK", help="kanban card that requested it")
    p.add_argument("--status", choices=store.STATUSES)

    p = add("scan", "adopt mockup folders under roots (nothing is written into them)")
    p.add_argument("roots", nargs="*", metavar="ROOT", help="folders to scan (default: remembered roots)")
    p.add_argument("--remember", action="store_true", help="remember these roots for later scans")

    p = add("remove", "unregister an artifact (its folder is never deleted)")
    p.add_argument("id")
    p.add_argument("--purge-versions", action="store_true", help="also delete its saved versions")

    p = add("new", "scaffold a new artifact from the project's template")
    p.add_argument("slug")
    p.add_argument("--project", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--from", dest="from_", metavar="a,b", help="template screens to copy, comma separated")
    p.add_argument("--dir", help="parent folder (default: the template's artifacts_dir or ./artifacts)")
    p.add_argument("--card", metavar="BOARD:TASK")
    p.add_argument("--allow-stale", metavar="WHY",
                   help="scaffold even if the chosen template screens are stale or of unknown age (say why; "
                        "only when they cannot be recaptured)")
    p.add_argument("--no-fetch", action="store_true", help="do not git fetch before the freshness check")

    p = add("open", "start the viewer if needed and print the URL (browser only with --browser)")
    p.add_argument("id", nargs="?")
    p.add_argument("--screen", metavar="KEY", help="open this screen in focus mode")
    p.add_argument("--browser", action="store_true", help="also open the default browser")
    p.add_argument("--no-browser", action="store_true",
                   help="only print the URL (the default; kept for old callers, wins over open_browser)")

    p = add("serve", "run the viewer in the foreground")
    p.add_argument("--port", type=int)
    p.add_argument("--host", action="append", dest="hosts", metavar="H", help="listen address (repeatable)")
    p.add_argument("--tailnet", action="store_true", help="also listen on this machine's tailnet address")
    p.add_argument("--allow-lan", action="store_true",
                   help="allow a LAN or wildcard --host (anyone on that network can reach the viewer)")
    p.add_argument("--idle-exit", type=float, default=0, metavar="MIN", help="exit after MIN idle minutes")
    p.add_argument("--open", action="store_true", help="open the browser")

    add("stop", "stop the background viewer server")

    p = add("status", "set the review status")
    p.add_argument("id")
    p.add_argument("status", choices=store.STATUSES)

    p = add("snapshot", "save a version of the artifact folder")
    p.add_argument("id")
    p.add_argument("-m", "--message", metavar="LABEL", help="version label")

    p = add("versions", "list saved versions")
    p.add_argument("id")

    p = add("link", "store the kanban card and post a comment with the viewer link")
    p.add_argument("id")
    p.add_argument("card", metavar="BOARD:TASK")
    p.add_argument("--no-comment", action="store_true", help="store the card only")

    p = add("feedback", "what the reviewer said: verdict, decisions, open comments")
    p.add_argument("id")
    p.add_argument("--md", action="store_true",
                   help="print the review as Markdown to paste into a PR, a handoff or a card (does not mark it read)")

    p = add("wait", "block until the reviewer sends the answers, then print them (run it in the background)")
    p.add_argument("id")
    p.add_argument("--timeout", type=float, default=0.0, metavar="N",
                   help="give up after N seconds (exit code 3); default: wait for ever")
    p.add_argument("--poll", type=float, default=0.5, metavar="S", help=argparse.SUPPRESS)

    p = add("watch", "block until the reviewer pins a NEW comment, then print it with its context (run it in the background)")
    p.add_argument("id")
    p.add_argument("--timeout", type=float, default=0.0, metavar="N",
                   help="give up after N seconds (exit code 3); default: wait for ever")
    p.add_argument("--include-existing", action="store_true",
                   help="also return open comments the agent has not read yet")
    p.add_argument("--poll", type=float, default=0.5, metavar="S", help=argparse.SUPPRESS)
    p.add_argument("--window", type=float, default=watch_mod.GROUP_WINDOW, metavar="S", help=argparse.SUPPRESS)

    p = add("resolve", "mark a pin comment as resolved")
    p.add_argument("id")
    p.add_argument("comment_id", metavar="COMMENT_ID")
    p.add_argument("-m", "--message", metavar="NOTE", help="resolution note")

    p = add("reply-decision", "answer the reviewer's written answer (Write) of a decision: done, not done, no fit or explained")
    p.add_argument("id")
    p.add_argument("key", metavar="KEY", help="decision key, e.g. R2")
    p.add_argument("--status", required=True, choices=("done", "not_done", "no_fit", "explained"),
                   help="done = applied; not_done = not applied (say why); no_fit = does not fit this round; "
                        "explained = the answer was a doubt: explain it here and ask again as a new, clearer block")
    p.add_argument("-m", "--message", required=True, metavar="TEXT", help="what changed, or why it was not done")
    p.add_argument("--screen", action="append", metavar="FILE", help="screen file it touched (repeatable)")

    p = add("pending", "reviews sent by the reviewer that no agent has read yet, and stalled rounds")

    p = add("ack", "silence the stalled notice of the current verdict round (no new version is coming)")
    p.add_argument("id")

    p = add("shot", "screenshots: every screen, one --screen, or the --overview canvas")
    p.add_argument("id")
    p.add_argument("--screen", metavar="KEY")
    p.add_argument("--viewport", choices=("desktop", "mobile"), default="desktop")
    p.add_argument("--overview", action="store_true", help="the whole canvas with the flow arrows")
    p.add_argument("--out", metavar="DIR", help="output folder (default: the plugin data dir)")

    p = add("export", "PDF to print: one --screen, or every screen (one PDF each)")
    p.add_argument("id")
    p.add_argument("--screen", metavar="FILE", help="screen file, e.g. 1-tu-codigo.html (default: all)")
    p.add_argument("--out", metavar="PATH", help="with --screen a .pdf file, else a folder (default: the plugin data dir)")

    p = add("share", "overview screenshot + link through `hermes send`")
    p.add_argument("id")
    p.add_argument("--to", metavar="TARGET", help="hermes send target (default: setting share_target)")
    p.add_argument("--dry-run", action="store_true", help="print the command and image path, send nothing")

    p = add("check", "lint an artifact (missing screens, broken links, template drift)")
    p.add_argument("id")

    p = add("template", "project templates: frozen copies of the real product screens")
    tsub = p.add_subparsers(dest="template_cmd", metavar="<action>")
    tsub.add_parser("list", help="list project templates", parents=[common])
    tp = tsub.add_parser("show", help="screens of a project template", parents=[common])
    tp.add_argument("project")
    tp = tsub.add_parser("init", help="create a project template", parents=[common])
    tp.add_argument("project")
    tp.add_argument("--dir", help="template folder (default: in the plugin data dir)")
    tp.add_argument("--title")
    tp.add_argument("--repo", metavar="PATH", help="the product's git checkout (enables `template check`)")
    tp.add_argument("--branch", help="integration branch to compare with (default: develop/dev/main/master)")
    tp.add_argument("--ui-paths", metavar="a,b", help="pathspecs whose commits change the UI (default: any commit)")
    tp = tsub.add_parser("check", help="is each template screen as new as the product? (fresh/stale/unknown)",
                         parents=[common])
    tp.add_argument("project")
    tp.add_argument("screens", nargs="*", metavar="screen", help="screens to check (default: all)")
    tp.add_argument("--no-fetch", action="store_true", help="compare with the local origin/<branch>, no git fetch")
    tp = tsub.add_parser("capture", help="freeze a real product page into the template", parents=[common])
    tp.add_argument("project")
    tp.add_argument("name")
    tp.add_argument("--url", help="page to render with headless Chrome")
    tp.add_argument("--html", metavar="FILE", help="already rendered HTML file")
    tp.add_argument("--base-url", metavar="URL", help="original URL of --html (resolves its assets)")
    tp.add_argument("--title")
    tp.add_argument("--wait", type=int, default=3000, metavar="MS", help="render time before capture")
    tp.add_argument("--repo", metavar="PATH",
                    help="checkout that serves the page (default: the one listening on the URL's port, "
                         "else the template's repo)")
    tp.add_argument("--commit", metavar="SHA", help="commit the page was served from (overrides detection)")
    tp.add_argument("--paths", metavar="a,b", help="pathspecs of the code behind this screen")
    tp.add_argument("--no-fetch", action="store_true", help="no git fetch for a remote page's branch tip")
    tp = tsub.add_parser("remove", help="remove a screen from a project template", parents=[common])
    tp.add_argument("project")
    tp.add_argument("name")

    p = add("config", "read or write settings (port, language, share_target, ...)")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--unset", action="store_true", help="back to the default")
    return parser


def handle(args: argparse.Namespace) -> int:
    """Entry point Hermes calls with the parsed namespace; returns the exit code."""
    name = getattr(args, "artifacts_cmd", None)
    parser = getattr(args, "_artifacts_parser", None)
    if not name:
        if parser is not None:
            parser.print_help(sys.stderr)
        return 2
    if name == "template" and not getattr(args, "template_cmd", None):
        err("usage: hermes artifacts template {list,show,init,check,capture,remove} ...")
        return 2
    if not hasattr(args, "json"):
        args.json = False
    st = Style(sys.stdout)
    try:
        return int(COMMANDS[name](args, st) or 0)
    except CLIError as exc:
        err(str(exc))
        return exc.code
    except links.LinkError as exc:
        err(str(exc))
        return 1
    except (store.StoreError, comments_mod.CommentsError, ValueError) as exc:
        err(str(exc))
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        err(f"artifacts {name} failed: {type(exc).__name__}: {exc}")
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description=DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    return setup_parser(parser)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse: 0 for --help, 2 for usage errors
        return int(exc.code or 0)
    return handle(args)
