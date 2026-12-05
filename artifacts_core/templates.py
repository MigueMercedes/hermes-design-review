"""Project templates and artifact scaffolding (spec section 10).

A project template is a flat folder of frozen copies of the REAL product screens
(``freeze.py`` output) plus ``template.json`` and a ``NOTES.md`` with the product's UI rules.
New artifacts are scaffolded from it so a mockup starts identical to the software:

    init("shop")                                   create the template folder
    capture("shop", "orders", url="http://...")    render + freeze a live page into it
    capture("shop", "account", html_path=..., base_url=...)   a page saved from a logged-in browser
    scaffold("refunds", project="shop", title="Refunds", screens=["orders"])
    check("refunds")                               lint an artifact

Every function takes an optional ``data`` keyword (the plugin data dir), like ``store``.
"""

from __future__ import annotations

import builtins
import codecs
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from . import decisions as decisions_mod
from . import flow, freeze, palette, paths, provenance, shots, store

_list = builtins.list  # this module defines its own ``list()``
OFF_TEMPLATE_SHOWN = 6  # values listed per screen and kind; the rest is counted

TEMPLATE_MANIFEST = store.TEMPLATE_MANIFEST
NOTES = "NOTES.md"
ASSETS = "assets"
MAX_AUTO_SCREENS = 6
DEFAULT_VIEWPORT = (1440, 900)
MARKER_PREFIX = "<!-- artifact: built from template "
FROZEN_META_RE = re.compile(r"""<meta\b[^>]*\bname\s*=\s*["']?artifact-frozen\b""", re.IGNORECASE)
BODY_RE = re.compile(r"<body\b[^>]*>", re.IGNORECASE)
CHECK_READ = 2 * 1024 * 1024
FONT_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com", "use.typekit.net", "p.typekit.net",
              "fonts.bunny.net", "use.fontawesome.com"}
FONT_EXTS = (".woff", ".woff2", ".ttf", ".otf", ".eot")
SCREEN_FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.html")
# Content-addressed files written by freeze.py; anything else in assets/ was put there by hand.
HASHED_ASSET_RE = re.compile(r"(css|files)/[0-9a-f]{12}(\.[A-Za-z0-9]{1,8})?")
PREFLIGHT_TIMEOUT = 15
# The example block _decisions_skeleton() writes; check() warns while it is still there.
PLACEHOLDER_DECISIONS = ("### D1. Example: replace this question with a real decision",
                         "### D1. Ejemplo: reemplaza esta pregunta por una decisión real")


class TemplateError(store.StoreError, ValueError):
    code = "template_error"


class TargetNotEmpty(TemplateError):
    code = "target_not_empty"


class StaleTemplate(TemplateError):
    """The chosen template screens are older than the product (or of unknown age)."""
    code = "template_stale"

    def __init__(self, message: str, report: dict[str, Any]):
        super().__init__(message)
        self.report = report


# =========================================================================== helpers


def _project(project: str) -> str:
    slug = store.slugify(project or "")
    if not slug:
        raise TemplateError("project is required")
    return slug


def _screen_name(name: str) -> str:
    name = str(name or "").strip()
    if name.lower().endswith((".html", ".htm")):
        name = name.rsplit(".", 1)[0]
    slug = store.slugify(name)
    if not slug:
        raise TemplateError(f"invalid screen name: {name!r}")
    return slug


def _folder(project: str, data) -> Path:
    folder = store.get_template_path(project, data)
    if folder is None or not (folder / TEMPLATE_MANIFEST).is_file():
        raise store.NotFound(f"no template for project {project} (run: template init {project})")
    return folder


def _valid_screen(s: Any) -> bool:
    """A template.json screen whose name and file stay inside the template folder."""
    if not isinstance(s, dict) or not isinstance(s.get("name"), str):
        return False
    try:
        if _screen_name(s["name"]) != s["name"]:
            return False
    except TemplateError:
        return False
    file = s.get("file") or f"{s['name']}.html"
    return isinstance(file, str) and SCREEN_FILE_RE.fullmatch(file) is not None


def _read_manifest(folder: Path) -> dict[str, Any]:
    tm = store.read_template_manifest(folder) or {}
    if not isinstance(tm.get("screens"), _list):
        tm["screens"] = []
    tm["screens"] = [s for s in tm["screens"] if _valid_screen(s)]  # template folders may be shared repos
    return tm


def _inside(path: Path, folder: Path) -> bool:
    try:
        return path.resolve().parent == folder.resolve()
    except OSError:
        return False


def _write_manifest(folder: Path, tm: dict[str, Any]) -> None:
    tm["schema"] = 1
    tm["updated"] = store.now_iso()
    paths.atomic_write_json(folder / TEMPLATE_MANIFEST, tm)


def _lock(folder: Path, data):
    return paths.path_lock(folder / TEMPLATE_MANIFEST, data)


def _notes_stub(title: str) -> str:
    return f"""# {title}: UI notes for agents

Read this before building a new artifact from this template, and keep it current while capturing
screens. New screens must look identical to the product: copy markup from the captured screens
instead of inventing it.

## Design tokens

Colors, type scale, spacing, radii and shadows the product uses (name: value, and where it is defined).

## Components

Buttons, inputs, selects, tables, cards, tabs, modals, toasts: the classes and markup the product
uses for each, and which captured screen shows it.

## Layout rules

App shell (sidebar, top bar), page widths, grids, spacing between sections, mobile breakpoints.

## Do / Don't

- Do start every new screen from a copy of a captured screen.
- Do mark every new or changed element with the `data-new` attribute.
- Do put `data-next="<next-screen>.html"` on the element that leads to the next screen (a multi-step flow);
  it adds nothing to the screen: the viewer rings it and draws the arrow from it. The last screen has none.
- Don't invent colors, fonts, icons or components the product does not have.
- Don't link to remote assets; everything the screen needs lives in `assets/`.

## How screens were captured

For each screen: the URL, the logged-in user or role, the data shown, the viewport and the date.
"""


def _template_dict(project: str, folder: Path) -> dict[str, Any]:
    tm = _read_manifest(folder)
    screens = []
    for s in tm["screens"]:
        item = dict(s)
        item.setdefault("file", f"{s['name']}.html")
        item["exists"] = (folder / item["file"]).is_file()
        screens.append(item)
    return {
        "project": project,
        "title": tm.get("title") or project.title(),
        "path": str(folder),
        "updated": tm.get("updated"),
        "artifacts_dir": tm.get("artifacts_dir") or "",
        "repo": tm.get("repo") or "",
        "branch": tm.get("branch") or "",
        "ui_paths": provenance.ui_paths(tm),
        "notes": str(folder / NOTES) if (folder / NOTES).is_file() else None,
        "screens": screens,
    }


# =========================================================================== template API


def init(project: str, dir: str | os.PathLike | None = None, title: str | None = None, *,
         artifacts_dir: str | os.PathLike | None = None, repo: str | os.PathLike | None = None,
         branch: str | None = None, ui_paths: _list[str] | str | None = None, data=None) -> dict[str, Any]:
    """Create (or update) the template of ``project``; returns :func:`get`'s shape.

    Idempotent: an existing ``template.json`` and ``NOTES.md`` are kept (``title`` /
    ``artifacts_dir`` / ``repo`` / ``branch`` / ``ui_paths`` are updated when given). A project keeps
    ONE template: pointing it at a different folder while the current one still exists is refused.

    ``repo`` (the product's git checkout), ``branch`` (its integration branch, default: the first of
    develop/dev/main/master) and ``ui_paths`` (pathspecs whose commits change the UI; empty = any
    commit) let :func:`freshness` tell when a captured screen is older than the product.
    """
    repo_path = None
    if repo is not None and str(repo):
        repo_path = provenance.main_checkout(repo)
        if repo_path is None:
            raise TemplateError(f"not a git checkout: {repo}")
    if isinstance(ui_paths, str):
        ui_paths = [p.strip() for p in ui_paths.split(",") if p.strip()]
    project = _project(project)
    current = store.get_template_path(project, data)
    folder = Path(dir).expanduser().absolute() if dir else (current or paths.templates_dir(project, data))
    if (current is not None and current.absolute() != folder
            and (current / TEMPLATE_MANIFEST).is_file()):
        raise TemplateError(f"project {project} already has a template at {current}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ASSETS).mkdir(exist_ok=True)
    with _lock(folder, data):
        exists = (folder / TEMPLATE_MANIFEST).is_file()
        tm = _read_manifest(folder) if exists else {
            "schema": 1, "project": project, "title": project.title(), "artifacts_dir": "", "screens": []}
        tm["project"] = project
        if title:
            tm["title"] = str(title)
        if artifacts_dir is not None:
            tm["artifacts_dir"] = str(Path(artifacts_dir).expanduser().absolute()) if str(artifacts_dir) else ""
        tm.setdefault("artifacts_dir", "")
        changed = False
        if repo_path is not None:
            tm["repo"] = str(repo_path)
            tm["branch"] = branch or tm.get("branch") or provenance.default_branch(repo_path) or ""
            changed = True
        elif branch:
            tm["branch"] = branch
            changed = True
        if ui_paths is not None:
            tm["ui_paths"] = [str(p) for p in ui_paths]
            changed = True
        if not exists or title or artifacts_dir is not None or changed:
            _write_manifest(folder, tm)
        if not (folder / NOTES).exists():
            paths.atomic_write_text(folder / NOTES, _notes_stub(tm.get("title") or project.title()))
    store.register_template(project, folder, data)
    return _template_dict(project, folder)


def list(data=None) -> _list[dict[str, Any]]:  # noqa: A001 - name fixed by the spec
    """All templates: ``[{project, title, path, screens, updated, missing, error}]``."""
    return store.list_templates(data)


def get(project: str, data=None) -> dict[str, Any]:
    """``{project, title, path, updated, artifacts_dir, notes, screens:[{name, file, title, source,
    captured_at, viewport, exists}]}``; :class:`store.NotFound` when the project has none."""
    project = _project(project)
    return _template_dict(project, _folder(project, data))


def capture(project: str, name: str, *, url: str | None = None, html_path: str | os.PathLike | None = None,
            base_url: str | None = None, title: str | None = None, wait_ms: int = 3000,
            viewport: tuple[int, int] = DEFAULT_VIEWPORT,
            chrome: str | None = None, fetch: Callable | None = None, repo: str | os.PathLike | None = None,
            commit: str | None = None, code_paths: _list[str] | str | None = None, git_fetch: bool = True,
            data=None) -> dict[str, Any]:
    """Freeze one real product screen into the project template.

    ``url``: render it with headless Chrome (a fresh profile, no cookies) and freeze the DOM.
    ``html_path`` + ``base_url``: freeze a page saved from a logged-in browser session (``base_url``
    resolves its relative assets); the plugin never opens a browser profile itself.
    The template is created when missing. A screen with the same name is replaced in place.

    Provenance: the commit the page was served from is recorded in the screen's ``provenance``
    (see ``provenance.detect``): the checkout of the local process listening on the URL's port,
    else ``repo`` (default: the template's repo) at HEAD, or for a remote URL the tip of the
    template's integration branch; ``commit`` overrides it. ``code_paths``: pathspecs of the code
    behind this screen (narrower than the template's ``ui_paths``), stored as the screen's ``paths``.
    Returns the freeze summary: ``{project, name, file, title, template, html_path, assets, bytes,
    failed:[{url, error}], warnings, provenance}``.
    """
    project = _project(project)
    name = _screen_name(name)
    if bool(url) == bool(html_path):
        raise TemplateError("give exactly one of url or html_path")
    if html_path and not base_url:
        raise TemplateError("html_path requires base_url (the page's original address)")
    if store.get_template_path(project, data) is None:
        init(project, data=data)
    folder = _folder(project, data)
    vp = [int(viewport[0]), int(viewport[1])]
    warnings: _list[str] = []
    requested = None
    if url:
        source = url
        if urllib.parse.urlsplit(url).scheme.lower() in ("http", "https"):
            final = _preflight(url, warnings)
            if final != url:
                source, requested = final, url
        html = shots.dump_dom(url, wait_ms=wait_ms, chrome=chrome, window_size=(vp[0], vp[1]), warnings=warnings)
    else:
        try:
            raw = Path(html_path).expanduser().read_bytes()
        except OSError as exc:
            raise TemplateError(f"cannot read {html_path}: {exc}") from None
        html = _decode_page(raw)
        source = base_url
    tm0 = _read_manifest(folder)
    try:
        prov, prov_warnings = provenance.detect(
            source, repo=str(repo) if repo else (tm0.get("repo") or None), branch=tm0.get("branch") or None,
            commit=commit, explicit_repo=bool(repo), do_fetch=git_fetch)
    except ValueError as exc:
        raise TemplateError(str(exc)) from None
    warnings.extend(prov_warnings)
    result = freeze.freeze_html(html, source, folder, name, fetch=fetch)
    result.warnings[:0] = warnings
    file = f"{name}.html"
    if not title:
        page_title = flow.parse_page(flow.read_head(folder / file)).title
        title = flow.TITLE_PREFIX_RE.sub("", page_title).strip() or flow.humanize(name)
    entry = {"name": name, "file": file, "title": title, "source": source,
             "captured_at": store.now_iso(), "viewport": vp}
    if requested:
        entry["requested"] = requested
    if html_path:
        entry["from_file"] = Path(html_path).name
    if prov:
        entry["provenance"] = prov
    if isinstance(code_paths, str):
        code_paths = [p.strip() for p in code_paths.split(",") if p.strip()]
    if code_paths:
        entry["paths"] = [str(p) for p in code_paths]
    with _lock(folder, data):
        tm = _read_manifest(folder)
        if prov and prov.get("via") == "server" and not tm.get("repo"):
            # first capture from a local dev server: that checkout's repo is the product repo
            main = provenance.main_checkout(prov["repo"])
            if main is not None:
                tm["repo"] = str(main)
                tm["branch"] = tm.get("branch") or provenance.default_branch(main) or ""
        for i, s in enumerate(tm["screens"]):
            if s.get("name") == name:
                tm["screens"][i] = entry
                break
        else:
            tm["screens"].append(entry)
        _write_manifest(folder, tm)
    out: dict[str, Any] = {"project": project, "name": name, "file": file, "title": title, "template": str(folder)}
    out.update(result.to_dict())
    out["provenance"] = prov
    return out


def freshness(project: str, screens: _list[str] | str | None = None, *, git_fetch: bool = True,
              data=None) -> dict[str, Any]:
    """Is each template screen as new as the product? (``template check``)

    Returns ``{project, repo, branch, ui_paths, status, tracked, screens:[{name, status, reason,
    commits:[{sha, date, author, subject}], total, captured_at, captured_commit, via, repo, branch,
    paths, notes}]}``. ``status`` per screen: ``fresh`` / ``stale`` / ``unknown`` (no recorded commit,
    repo or branch: treat it as stale); the overall one is the worst. ``tracked`` is False when
    neither the template nor any chosen screen names a repo (nothing to compare with).
    """
    project = _project(project)
    folder = _folder(project, data)
    tm = _read_manifest(folder)
    if isinstance(screens, str):
        screens = [s for s in (x.strip() for x in screens.split(",")) if s]
    by_name = {s["name"]: s for s in tm["screens"]}
    chosen: _list[dict[str, Any]] = []
    for raw in screens or []:
        n = _screen_name(raw)
        if n not in by_name:
            raise store.NotFound(f"template {project} has no screen {n} "
                                 f"(available: {', '.join(by_name) or 'none'})")
        chosen.append(by_name[n])
    if not screens:
        chosen = _list(tm["screens"])
    fetched: dict = {}
    results = [provenance.check_screen(s, tm, fetched=fetched, do_fetch=git_fetch) for s in chosen]
    tracked = bool(tm.get("repo")) or any(
        isinstance(s.get("provenance"), dict) and bool(s["provenance"].get("repo")) for s in chosen)
    return {"project": project, "repo": tm.get("repo") or "", "branch": tm.get("branch") or "",
            "ui_paths": provenance.ui_paths(tm), "tracked": tracked,
            "status": provenance.worst(r["status"] for r in results), "screens": results}


def stale_summary(report: dict[str, Any], max_commits: int = 3) -> str:
    """Indented lines for each screen that is not fresh (with its newest commits)."""
    lines = []
    for r in report.get("screens") or []:
        if r["status"] == provenance.FRESH:
            continue
        lines.append(f"  {r['name']}: {r['status']}: {r['reason']}")
        for c in (r.get("commits") or [])[:max_commits]:
            lines.append(f"      {c['sha'][:9]} {c['date'][:16]} {c['subject'][:90]}")
        if r.get("total", 0) > max_commits:
            lines.append(f"      (+{r['total'] - max_commits} more)")
    return "\n".join(lines)


def _preflight(url: str, warnings: _list[str]) -> str:
    """GET ``url`` without cookies to learn where it really ends up; returns the final URL.

    Chrome follows redirects silently, so without this a login redirect would be frozen under the
    requested name and relative assets would resolve against the wrong base.
    """
    req = urllib.request.Request(url, headers={"User-Agent": freeze.USER_AGENT, "Accept": "text/html,*/*"})
    try:
        freeze.check_destination(url)
        with freeze._OPENER.open(req, timeout=PREFLIGHT_TIMEOUT) as resp:  # noqa: S310 - http(s) only
            final = resp.geturl() or url
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (403, 429):  # often bot protection that a real browser passes
            warnings.append(f"{url} answered HTTP {exc.code} to a plain request; check the frozen screen")
            return url
        hint = "; save the logged-in page and capture it with --html FILE --base-url URL" if exc.code == 401 else ""
        raise TemplateError(f"{url} returned HTTP {exc.code}{hint}") from None
    except Exception as exc:  # unreachable host, bad TLS, refused redirect
        reason = getattr(exc, "reason", None) or exc
        raise TemplateError(f"cannot load {url}: {reason}") from None
    if urllib.parse.urlsplit(final).path.rstrip("/") != urllib.parse.urlsplit(url).path.rstrip("/"):
        warnings.append(f"redirected to {final}: if this is a login page, save the logged-in page and capture "
                        "it with --html FILE --base-url URL")
    return final


def _decode_page(raw: bytes) -> str:
    """Decode a saved page with its BOM or its declared ``<meta charset>`` (UTF-8 by default)."""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
                     (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return raw.decode(enc, "replace")
    m = re.search(rb"""<meta[^>]+charset\s*=\s*["']?([\w.:-]+)""", raw[:4096], re.I)
    enc = m.group(1).decode("ascii", "replace") if m else "utf-8"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def remove_screen(project: str, name: str, data=None) -> dict[str, Any]:
    """Drop a screen from ``template.json`` and delete its html (shared assets are kept)."""
    project = _project(project)
    name = _screen_name(name)
    folder = _folder(project, data)
    with _lock(folder, data):
        tm = _read_manifest(folder)
        keep = [s for s in tm["screens"] if s.get("name") != name]
        if len(keep) == len(tm["screens"]):
            raise store.NotFound(f"template {project} has no screen {name}")
        removed = next(s for s in tm["screens"] if s.get("name") == name)
        tm["screens"] = keep
        _write_manifest(folder, tm)
        target = folder / (removed.get("file") or f"{name}.html")
        if target.is_file() and target.resolve().parent == folder.resolve():
            target.unlink()
    return _template_dict(project, folder)


# =========================================================================== scaffold


def parse_card(card: str | dict | None) -> dict | None:
    """``"BOARD:TASK"`` or ``{board, task_id}`` -> ``{board, task_id}``."""
    if card is None or card == "":
        return None
    from . import links  # imported here: links pulls in the server module

    if isinstance(card, dict):
        text = f"{card.get('board') or ''}:{card.get('task_id') or ''}"
    else:
        text = str(card)
    try:
        return links.parse_card(text)
    except ValueError as exc:
        raise TemplateError(str(exc)) from None


def marker(project: str, name: str) -> str:
    return f"{MARKER_PREFIX}{project}/{name}; mark new elements with data-new -->"


def inject_marker(html: str, project: str, name: str) -> str:
    """Insert the template marker right after ``<body ...>`` (or at the top when there is none)."""
    mark = marker(project, name)
    m = BODY_RE.search(html)
    if m:
        return html[:m.end()] + mark + html[m.end():]
    return mark + "\n" + html


def _decisions_skeleton(title: str, lang: str) -> tuple[str, str]:
    if lang == "es":
        return "decisiones.md", f"""# Decisiones: {title}

Contexto: qué cambia en esta maqueta y por qué (una o dos frases).

---

### D1. Ejemplo: reemplaza esta pregunta por una decisión real
Qué hay que decidir y qué pasa con cada opción.
- [ ] **Recomendación:** lo que propone el agente.
- [ ] **Alternativa:** la otra opción.

**Escribe:**

---
"""
    return "decisions.md", f"""# Decisions: {title}

Context: what this mockup changes and why (one or two sentences).

---

### D1. Example: replace this question with a real decision
What needs deciding and what each option means.
- [ ] **Recommendation:** what the agent proposes.
- [ ] **Alternative:** the other option.

**Write:**

---
"""


def _starter_screen(title: str, project: str, lang: str) -> str:
    heading = "Pantalla inicial" if lang == "es" else "Starter screen"
    return f"""<!doctype html>
<html lang="{'es' if lang == 'es' else 'en'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{heading}</title>
<style>
  body {{ margin: 0; font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
         color: #1f2328; background: #f6f7f9; }}
  main {{ max-width: 720px; margin: 64px auto; padding: 0 24px; }}
  h1 {{ font-size: 24px; margin: 0 0 8px; }}
  p {{ color: #59636e; }}
</style>
</head>
<body>
<!-- artifact: project "{project}" has no template yet. Capture the real product screens first
     (template capture {project} <name> --url URL) and scaffold again, so this mockup looks like the software. -->
<main>
  <h1>{title}</h1>
  <p>{heading}</p>
</main>
</body>
</html>
"""


def _target(slug: str, project: str, dir, tpl_folder: Path | None) -> Path:
    if dir:
        return Path(dir).expanduser().absolute() / slug
    if tpl_folder is not None:
        tm = _read_manifest(tpl_folder)
        if tm.get("artifacts_dir"):
            return Path(str(tm["artifacts_dir"])).expanduser().absolute() / slug
    return Path.cwd() / "artifacts" / slug


def scaffold(slug: str, *, project: str, title: str, dir: str | os.PathLike | None = None,
             screens: _list[str] | str | None = None, card: str | dict | None = None,
             lang: str = "en", allow_stale: str | None = None, git_fetch: bool = True, data=None) -> Path:
    """Create a new artifact folder from the project's template, register it; returns its dir.

    Template screens are copied flat as ``1-<name>.html``, ``2-<name>.html``... next to the
    template's ``assets/`` (so relative asset paths stay valid). The only change made to a copied
    screen is a marker comment after ``<body>``. Without a template one neutral starter screen
    is written instead.

    Freshness gate: when the template is tracked (has a repo), the chosen screens are checked with
    :func:`freshness` first; any ``stale`` or ``unknown`` screen raises :class:`StaleTemplate`
    (recapture them) unless ``allow_stale`` gives the reason to go ahead anyway. The result is
    stored in artifact.json ``template.freshness``, and ``check`` warns ``template-stale`` from it.
    """
    slug = store.slugify(slug or "")
    if not slug:
        raise TemplateError("slug is required")
    project = _project(project)
    title = str(title or "").strip() or flow.humanize(slug)
    lang = "es" if str(lang or "").lower().startswith("es") else "en"
    kanban = parse_card(card)
    if isinstance(screens, str):
        screens = [s for s in (x.strip() for x in screens.split(",")) if s]

    tpl_folder = store.get_template_path(project, data)
    if tpl_folder is not None and not (tpl_folder / TEMPLATE_MANIFEST).is_file():
        tpl_folder = None
    chosen: _list[dict] = []
    if tpl_folder is not None:
        available = _read_manifest(tpl_folder)["screens"]
        by_name = {s["name"]: s for s in available}
        if screens is None:
            if len(available) > MAX_AUTO_SCREENS:
                raise TemplateError(
                    f"template {project} has {len(available)} screens; choose up to a few with screens= "
                    f"(available: {', '.join(by_name)})")
            chosen = _list(available)
        else:
            for raw in screens:
                n = _screen_name(raw)
                if n not in by_name:
                    raise TemplateError(f"template {project} has no screen {n} "
                                        f"(available: {', '.join(by_name) or 'none'})")
                if by_name[n] not in chosen:
                    chosen.append(by_name[n])
        if not chosen:
            if not available:
                raise TemplateError(f"template {project} has no screens yet: capture the real screens first "
                                    f"(template capture {project} <name> --url URL)")
            raise TemplateError(f"choose at least one screen (available: {', '.join(by_name)})")
        for s in chosen:
            src = tpl_folder / (s.get("file") or f"{s['name']}.html")
            if not _inside(src, tpl_folder):
                raise TemplateError(f"template screen file is outside the template: {s.get('file')}")
            if not src.is_file():
                raise TemplateError(f"template screen file is missing: {s.get('file')}")

    fresh_rec = None
    report = freshness(project, [s["name"] for s in chosen], git_fetch=git_fetch, data=data) if chosen else None
    if report and report["tracked"]:  # an untracked template (no repo) has nothing to compare with
        fresh_rec = {"status": report["status"], "checked_at": store.now_iso(),
                     "screens": {r["name"]: {"status": r["status"], "commit": r.get("captured_commit")}
                                 for r in report["screens"]}}
        if report["status"] != provenance.FRESH:
            reason = str(allow_stale or "").strip()
            if not reason:
                raise StaleTemplate(
                    f"template {project}: the chosen screens may not match the product any more:\n"
                    f"{stale_summary(report)}\n"
                    f"Recapture them from the current {report['branch'] or 'integration branch'} first "
                    f"(template capture {project} <name> --url ...), then scaffold again. Only when "
                    f"recapturing is impossible: --allow-stale \"<why>\" (the reviewer will see it).",
                    report)
            fresh_rec["allowed_stale"] = reason

    target = _target(slug, project, dir, tpl_folder)
    existed = target.exists()
    if existed:
        if not target.is_dir() or any(target.iterdir()):
            raise TargetNotEmpty(f"target folder is not empty: {target}")
    target.mkdir(parents=True, exist_ok=True)

    try:
        used: _list[str] = []
        if chosen:
            texts = []
            for i, s in enumerate(chosen, start=1):
                text = (tpl_folder / (s.get("file") or f"{s['name']}.html")).read_bytes().decode(
                    "utf-8", "surrogateescape")
                texts.append(text)
                out_file = target / f"{i}-{s['name']}.html"
                if not _inside(out_file, target):
                    raise TemplateError(f"invalid screen name in the template: {s['name']!r}")
                out = inject_marker(text, project, s["name"])
                paths.atomic_write_bytes(out_file, out.encode("utf-8", "surrogateescape"))
                used.append(s["name"])
            _copy_assets(tpl_folder / ASSETS, target / ASSETS, texts)
        else:
            paths.atomic_write_text(target / "1-screen.html", _starter_screen(title, project, lang))

        dec_name, dec_text = _decisions_skeleton(title, lang)
        paths.atomic_write_text(target / dec_name, dec_text)

        artifact_id = store.unique_id(slug, store.load_registry(data)["artifacts"])
        store.add(target, title=title, project=project, id=artifact_id, kanban=kanban, status="draft",
                  template=({"project": project, "screens": used,
                             **({"freshness": fresh_rec} if fresh_rec else {})}
                            if tpl_folder is not None else None),
                  data=data)
    except BaseException:
        # nothing registered: do not leave a half-written artifact behind (only what this call wrote)
        if existed:
            for child in _list(target.iterdir()):
                shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
        else:
            shutil.rmtree(target, ignore_errors=True)
        raise
    return target


def _copy_assets(src: Path, dst: Path, screens: _list[str]) -> None:
    """Copy the template assets the chosen screens use, plus every hand-placed file.

    Content-addressed files (``css/<sha12>.css``, ``files/<sha12>.ext``) no screen references are
    orphans of re-captures or removed screens and are left out.
    """
    if not src.is_dir():
        return
    wanted: set[str] = set()
    pending = [m.group(0) for t in screens for m in re.finditer(r"assets/((?:css|files)/[0-9a-f]{12}[.\w]*)", t)]
    pending = [p[len("assets/"):] for p in pending]
    while pending:
        rel = pending.pop()
        if rel in wanted:
            continue
        wanted.add(rel)
        if rel.startswith("css/") and (src / rel).is_file():
            css = (src / rel).read_text("utf-8", "replace")
            pending += re.findall(r"\.\./((?:css|files)/[0-9a-f]{12}[.\w]*)", css)
    for path in sorted(src.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(src).as_posix()
        if HASHED_ASSET_RE.fullmatch(rel) and rel not in wanted:
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)


# =========================================================================== check


class _RefParser(HTMLParser):
    """Collects ``(kind, url)``: kind ``link`` (navigation) or ``asset`` (loaded by the page)."""

    ASSET_ATTRS = {"img": ("src",), "script": ("src",), "source": ("src",), "video": ("src", "poster"),
                   "audio": ("src",), "track": ("src",), "embed": ("src",), "input": ("src",),
                   "image": ("href", "xlink:href"), "use": ("href", "xlink:href")}
    LINK_RELS = {"stylesheet", "icon", "shortcut", "apple-touch-icon", "preload", "modulepreload", "mask-icon"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs: _list[tuple[str, str]] = []
        self._style = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "a" and "href" in a:
            self.refs.append(("link", a["href"]))
        elif tag in ("iframe", "frame") and a.get("src"):
            self.refs.append(("link", a["src"]))
        elif tag == "link" and a.get("href"):
            rels = set(a.get("rel", "").lower().split())
            if rels & self.LINK_RELS:
                self.refs.append(("asset", a["href"]))
        for attr in self.ASSET_ATTRS.get(tag, ()):
            if a.get(attr):
                self.refs.append(("asset", a[attr]))
        if a.get("style"):
            self._css(a["style"])
        if tag == "style":
            self._style = True

    def handle_endtag(self, tag):
        if tag == "style":
            self._style = False

    def handle_data(self, data):
        if self._style:
            self._css(data)

    def _css(self, css: str):
        for m in re.finditer(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]*))\s*\)""", css):
            ref = m.group(1) or m.group(2) or m.group(3) or ""
            if ref:
                self.refs.append(("asset", ref))
        for m in re.finditer(r"""@import\s+["']([^"']+)["']""", css):
            self.refs.append(("asset", m.group(1)))


def _refs(text: str) -> _list[tuple[str, str]]:
    p = _RefParser()
    try:
        p.feed(text)
        p.close()
    except Exception:
        pass
    return p.refs


def _is_font(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return host in FONT_HOSTS or parts.path.lower().endswith(FONT_EXTS)


def _local_path(ref: str) -> str | None:
    """Relative local path of a reference (no query/hash), or None for external/special ones."""
    ref = ref.strip()
    if not ref or ref.startswith("#") or "${" in ref or "{{" in ref:
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", ref) or ref.startswith("//"):
        return None
    path = re.split(r"[?#]", ref, maxsplit=1)[0]
    return urllib.parse.unquote(path) or None


FLOATING_NOTE_RE = re.compile(
    r"<[a-z][^>]*(?:\bdata-note\b|class=\"[^\"]*\beq-note\b)[^>]*position\s*:\s*fixed|"
    r"<[a-z][^>]*position\s*:\s*fixed[^>]*(?:\bdata-note\b|class=\"[^\"]*\beq-note\b)", re.I)


def _issue(level: str, code: str, message: str) -> dict[str, str]:
    return {"level": level, "code": code, "message": message}


def _check_next(folder: Path, screens: _list[dict[str, Any]]) -> _list[dict[str, str]]:
    """``data-next`` lint. Opt-in: an artifact whose screens never use it (older ones) is left alone."""
    out: _list[dict[str, str]] = []
    resolve = flow._resolver(screens)  # noqa: SLF001
    declared = False
    last_step = max((i for i, s in enumerate(screens) if s.get("kind") == "step"), default=-1)
    for i, s in enumerate(screens):
        f = re.split(r"[?#]", s["key"], maxsplit=1)[0]
        nexts = flow.parse_page(flow.read_head(folder / f)).nexts
        if nexts:
            declared = True
        for target, _label in nexts:
            if not resolve(target):
                out.append(_issue("warn", "next-broken", f"{f}: data-next=\"{target}\" is not a screen of this artifact"))
        s["_has_next"] = bool(nexts)
    if declared:
        for i, s in enumerate(screens):
            if s.get("kind") == "step" and i != last_step and not s.pop("_has_next", False):
                f = re.split(r"[?#]", s["key"], maxsplit=1)[0]
                out.append(_issue("warn", "next-missing",
                                  f"{f}: no data-next on the element that leads to the next screen "
                                  f"(the viewer cannot show what comes next)"))
    for s in screens:
        s.pop("_has_next", None)
    return out


def _off_template_reason(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _check_palette(folder: Path, files: _list[str], texts: dict[str, str], manifest: dict[str, Any],
                   project: str, tpl_folder: Path) -> _list[dict[str, str]]:
    """``off-template-color`` / ``off-template-font``: values a screen uses (``data-new`` elements included) that
    appear nowhere in the project template. Silenced by an ``off_template`` reason in artifact.json, for the whole
    artifact or on a screen entry of ``screens``."""
    if _off_template_reason(manifest.get("off_template")):
        return []
    opted = {str(s.get("key")).split("?")[0].split("#")[0] for s in (manifest.get("screens") or [])
             if isinstance(s, dict) and _off_template_reason(s.get("off_template"))}
    try:
        tm = _read_manifest(tpl_folder)
        tpl_files = [s.get("file") or f"{s['name']}.html" for s in tm["screens"]]
    except store.ManifestError:
        tpl_files = []
    known = palette.template_usage(tpl_folder, tpl_files)
    root = folder.resolve()
    sheets: dict[str, palette.Usage] = {}
    out: _list[dict[str, str]] = []
    for f in files:
        if f in opted or f not in texts:
            continue
        usage, links = palette.scan_html(texts[f])
        page = [(f, usage)]
        for href in links:
            local = _local_path(href)
            if local is None or local.startswith("/"):
                continue
            css = (root / f).parent / local
            try:
                css = css.resolve()
            except (OSError, RuntimeError):
                continue
            if not css.is_relative_to(root) or not css.is_file():
                continue
            rel = css.relative_to(root).as_posix()
            if rel not in sheets:
                sheets[rel] = palette.scan_css_file(css)
            page.append((rel, sheets[rel]))
        colors, fonts = palette.off_template(page, known)
        for code, what, found in (("off-template-color", "colors", colors), ("off-template-font", "fonts", fonts)):
            if not found:
                continue
            shown = ", ".join(v if src == f else f"{v} ({src})" for src, v in found[:OFF_TEMPLATE_SHOWN])
            more = f" (+{len(found) - OFF_TEMPLATE_SHOWN} more)" if len(found) > OFF_TEMPLATE_SHOWN else ""
            out.append(_issue("warn", code,
                              f"{f}: {what} not in the {project} template: {shown}{more}. New elements "
                              f"(data-new too) follow the product's palette; if this is on purpose, set "
                              f"\"off_template\": \"<why>\" in artifact.json"))
    return out


def check(artifact_id: str, data=None) -> _list[dict[str, str]]:
    """Lint an artifact; returns ``[{level: "error"|"warn", code, message}]`` (empty = all good).

    Codes: ``missing-folder``, ``manifest-corrupt``, ``missing-screen``, ``no-screens``,
    ``broken-link``, ``missing-asset`` (warn), ``decisions-unparsable``, ``placeholder-decisions`` (warn), ``long-decision``,
    ``no-template`` (warn), ``template-drift`` (warn), ``absolute-links`` (warn), ``not-frozen`` (warn),
    ``next-missing`` / ``next-broken`` (warn, only in artifacts that use ``data-next``),
    ``notes-invalid`` (warn), ``floating-note`` (warn: a fixed-position change note inside a screen),
    ``template-stale`` (warn: scaffolded from template screens that were stale or of unknown age),
    ``off-template-color`` / ``off-template-font`` (warn: a value the project template never uses).
    """
    art = store.get(artifact_id, data)
    issues: _list[dict[str, str]] = []
    if art.missing:
        return [_issue("error", "missing-folder", f"artifact folder is missing: {art.path}")]
    if art.error:
        issues.append(_issue("error", "manifest-corrupt", f"artifact.json cannot be read: {art.error}"))
    folder = art.path
    m = art.manifest

    manual = m.get("screens") if isinstance(m.get("screens"), _list) else []
    for s in manual:
        key = s.get("key") if isinstance(s, dict) else s
        if isinstance(key, str) and key and not (folder / re.split(r"[?#]", key, maxsplit=1)[0]).is_file():
            issues.append(_issue("error", "missing-screen", f"screen listed in artifact.json does not exist: {key}"))

    for s in manual:
        if isinstance(s, dict) and "notes" in s:
            for problem in flow.normalize_notes(s["notes"])[1]:
                issues.append(_issue("warn", "notes-invalid", f"{s.get('key')}: {problem}"))

    described = art.describe()["screens"]
    files = []
    for s in described:
        f = re.split(r"[?#]", s["key"], maxsplit=1)[0]
        if f not in files and (folder / f).is_file():
            files.append(f)
    if not files:
        issues.append(_issue("error", "no-screens", "the artifact has no screens (top-level .html files)"))

    project = m.get("project") or ""
    project_tpl = store.get_template_path(project, data) if project else None
    if project_tpl is not None and not (project_tpl / TEMPLATE_MANIFEST).is_file():
        project_tpl = None

    texts: dict[str, str] = {}
    for f in files:
        try:
            with open(folder / f, "rb") as fh:
                text = fh.read(CHECK_READ).decode("utf-8", "replace")
        except OSError as exc:
            issues.append(_issue("error", "missing-screen", f"{f}: cannot be read ({exc})"))
            continue
        texts[f] = text
        remote: _list[str] = []
        for kind, ref in _refs(text):
            ref = ref.strip()
            if ref.lower().startswith(("http://", "https://", "//")):
                if kind == "asset" and not _is_font(ref if not ref.startswith("//") else "https:" + ref):
                    remote.append(ref)
                continue
            local = _local_path(ref)
            if local is None:
                continue
            target = (folder / local.lstrip("/")) if not local.startswith("/") else None
            if kind == "link":
                if local.startswith("/"):
                    issues.append(_issue("error", "broken-link",
                                         f"{f}: link {ref} is root-relative and breaks in the viewer; "
                                         f"use a path relative to the artifact"))
                elif not target.is_file():
                    issues.append(_issue("error", "broken-link", f"{f}: link to a missing file: {ref}"))
            elif local.startswith("/") or not target.is_file():
                issues.append(_issue("warn", "missing-asset", f"{f}: asset not found in the artifact: {ref}"))
        if remote:
            shown = ", ".join(remote[:3]) + (f" (+{len(remote) - 3} more)" if len(remote) > 3 else "")
            issues.append(_issue("warn", "absolute-links",
                                 f"{f}: loads {len(remote)} remote asset(s), the screen breaks offline: {shown}"))
        if FLOATING_NOTE_RE.search(text):
            issues.append(_issue("warn", "floating-note",
                                 f"{f}: has a floating change note inside the screen (data-note / eq-note with "
                                 f"position:fixed); move it to `notes` of the screen in artifact.json"))
        if project_tpl is not None and not FROZEN_META_RE.search(text) and MARKER_PREFIX not in text:
            issues.append(_issue("warn", "not-frozen",
                                 f"{f}: not built from the {project} template (no artifact-frozen meta or "
                                 f"template marker); start new screens from a copy of a template screen"))

    if project_tpl is not None:
        issues.extend(_check_palette(folder, files, texts, m, project, project_tpl))

    dec_file = decisions_mod.find_file(folder)
    if dec_file is not None:
        try:
            dec_text = dec_file.read_bytes().decode("utf-8")
            decisions_mod.load(folder)
        except Exception as exc:  # parse() is tolerant; this catches unreadable / non-UTF-8 files
            issues.append(_issue("error", "decisions-unparsable", f"{dec_file.name}: {type(exc).__name__}: {exc}"))
        else:
            if any(p in dec_text for p in PLACEHOLDER_DECISIONS):
                issues.append(_issue("warn", "placeholder-decisions",
                                     f"{dec_file.name} still has the example decision D1 from the scaffold; "
                                     f"replace it with the real decisions"))
            for key, problems in decisions_mod.long_open_blocks(decisions_mod.load(folder)).items():
                issues.append(_issue("error", "long-decision",
                                     f"{dec_file.name}: {key}: {'; '.join(problems)}. Shorten it: the reviewer "
                                     f"asks in the free answer box when something is unclear"))

    issues.extend(_check_next(folder, described))

    ref_tpl = m.get("template") if isinstance(m.get("template"), dict) else None
    if project_tpl is not None and not (ref_tpl and ref_tpl.get("project") == project):
        issues.append(_issue("warn", "no-template",
                             f"project {project} has a template but this artifact does not use it; "
                             f"scaffold new artifacts from it so they look like the product"))
    fr = ref_tpl.get("freshness") if ref_tpl and isinstance(ref_tpl.get("freshness"), dict) else None
    if fr and fr.get("status") in (provenance.STALE, provenance.UNKNOWN):
        bad = [n for n, v in (fr.get("screens") or {}).items()
               if isinstance(v, dict) and v.get("status") != provenance.FRESH]
        why = f"; allowed because: {fr['allowed_stale']}" if fr.get("allowed_stale") else ""
        issues.append(_issue("warn", "template-stale",
                             f"built from template screens that were {fr['status']} when scaffolded "
                             f"({', '.join(bad)}){why}: the product may look different now"))
    if ref_tpl and ref_tpl.get("project"):
        tproj = str(ref_tpl["project"])
        tfolder = store.get_template_path(tproj, data)
        if tfolder is None or not (tfolder / TEMPLATE_MANIFEST).is_file():
            issues.append(_issue("warn", "template-drift", f"template {tproj} no longer exists"))
        else:
            try:
                tm = _read_manifest(tfolder)
            except store.ManifestError as exc:
                tm = None
                issues.append(_issue("warn", "template-drift", f"template {tproj} is unreadable: {exc}"))
            if tm is not None:
                names = {s["name"]: s for s in tm["screens"]}
                for n in ref_tpl.get("screens") or []:
                    s = names.get(n)
                    if s is None or not (tfolder / (s.get("file") or f"{n}.html")).is_file():
                        issues.append(_issue("warn", "template-drift",
                                             f"template screen {tproj}/{n} no longer exists"))
    return issues
