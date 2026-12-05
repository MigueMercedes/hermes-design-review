"""Where a template screen came from (repo + commit), and whether the product changed since.

A template screen is a frozen copy of a real page. When the product's UI changes after the
capture, a mockup built from the old copy shows a screen that no longer exists. To catch that,
``capture`` records per screen::

    "provenance": {"repo": "/path/checkout", "commit": "<sha>", "branch": "feat/x" | null,
                   "dirty": false, "via": "server" | "repo" | "branch-tip" | "manual"}

and :func:`check` compares that commit with the project's integration branch
(``template.json``: ``repo``, ``branch``, ``ui_paths``)::

    git log <captured>..origin/<branch> -- <ui_paths>

Each screen is ``fresh`` (no UI commit since), ``stale`` (with the commits) or ``unknown``
(no recorded commit, repo or branch: treat it as stale).

``via`` says how the commit was learned: ``server`` = the checkout of the process listening on
the captured localhost port; ``repo`` = HEAD of the template's (or ``--repo``) checkout, a guess
when the page came from another checkout or a container; ``branch-tip`` = ``origin/<branch>``
at capture time, for a remote dev URL that deploys that branch; ``manual`` = ``--commit``.
"""

from __future__ import annotations

import os
import re
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

FRESH, STALE, UNKNOWN = "fresh", "stale", "unknown"
INTEGRATION_BRANCHES = ("develop", "dev", "main", "master")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]"}
GIT_TIMEOUT = 20
FETCH_TIMEOUT = 30
MAX_COMMITS = 15
SHA_RE = re.compile(r"[0-9a-fA-F]{7,40}")


# =========================================================================== git helpers


def _git(repo: str | os.PathLike, *args: str, timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess | None:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", LC_ALL="C")
    try:
        return subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def _out(repo, *args: str, timeout: float = GIT_TIMEOUT) -> str | None:
    res = _git(repo, *args, timeout=timeout)
    if res is None or res.returncode != 0:
        return None
    return res.stdout.strip()


def toplevel(path: str | os.PathLike | None) -> Path | None:
    """The checkout (main or linked worktree) that contains ``path``, or None."""
    if not path or not Path(path).expanduser().is_dir():
        return None
    top = _out(Path(path).expanduser(), "rev-parse", "--show-toplevel")
    return Path(top) if top else None


def main_checkout(path: str | os.PathLike | None) -> Path | None:
    """The main checkout of the repository (not a linked worktree) that contains ``path``."""
    top = toplevel(path)
    if top is None:
        return None
    common = _out(top, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common and Path(common).name == ".git":
        return Path(common).parent
    return top


def default_branch(repo: str | os.PathLike) -> str | None:
    """The integration branch: the first of develop, dev, main, master that origin (or local) has."""
    for b in INTEGRATION_BRANCHES:
        if _out(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}"):
            return b
    for b in INTEGRATION_BRANCHES:
        if _out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{b}"):
            return b
    return None


def branch_ref(repo, branch: str) -> str | None:
    """``origin/<branch>`` when it exists, else the local ``<branch>``."""
    for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        if _out(repo, "rev-parse", "--verify", "--quiet", ref):
            return ref.split("/", 2)[2] if ref.startswith("refs/remotes/") else branch
    return None


def fetch(repo, branch: str) -> str | None:
    """``git fetch origin <branch>``; returns an error note, or None when it worked."""
    res = _git(repo, "fetch", "--quiet", "--no-tags", "origin", branch, timeout=FETCH_TIMEOUT)
    if res is None:
        return f"git fetch origin {branch} did not finish; compared with the local copy of origin/{branch}"
    if res.returncode != 0:
        msg = (res.stderr or "").strip().splitlines()
        return (f"git fetch origin {branch} failed ({msg[-1] if msg else res.returncode}); "
                f"compared with the local copy of origin/{branch}")
    return None


def head_info(repo) -> dict[str, Any] | None:
    sha = _out(repo, "rev-parse", "HEAD")
    if not sha:
        return None
    branch = _out(repo, "symbolic-ref", "--quiet", "--short", "HEAD") or None
    dirty = bool(_out(repo, "status", "--porcelain", "--untracked-files=no"))
    return {"repo": str(repo), "commit": sha, "branch": branch, "dirty": dirty}


# =========================================================================== who serves a URL


def is_local(url: str | None) -> bool:
    host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    return host in LOCAL_HOSTS or host.startswith("127.")


def listener_cwd(url: str) -> Path | None:
    """Working directory of the local process listening on ``url``'s port (Linux ``ss`` + /proc)."""
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    try:
        res = subprocess.run(["ss", "-Hltnp", f"sport = :{port}"], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    for pid in re.findall(r"pid=(\d+)", res.stdout or ""):
        try:
            return Path(os.readlink(f"/proc/{pid}/cwd"))
        except OSError:
            continue
    return None


def detect(source: str | None, *, repo: str | None = None, branch: str | None = None,
           commit: str | None = None, explicit_repo: bool = False,
           do_fetch: bool = True) -> tuple[dict[str, Any] | None, list[str]]:
    """Provenance of a page captured from ``source``; returns ``(provenance | None, warnings)``.

    ``repo``: the checkout to use when the serving process cannot be found (the template's repo,
    or ``--repo``, then ``explicit_repo`` is True and wins over the detected server).
    """
    warnings: list[str] = []
    if commit:
        if not SHA_RE.fullmatch(commit.strip()):
            raise ValueError(f"--commit must be a commit SHA, got {commit!r}")
        base = toplevel(repo) if repo else None
        full = _out(base, "rev-parse", "--verify", "--quiet", f"{commit.strip()}^{{commit}}") if base else None
        if base is not None and not full:
            warnings.append(f"commit {commit} is not in {base}; the staleness check will report it unknown")
        return ({"repo": str(base) if base else (repo or None), "commit": full or commit.strip(),
                 "branch": None, "dirty": False, "via": "manual"}, warnings)

    if is_local(source):
        served = None if explicit_repo else toplevel(listener_cwd(source or ""))
        if served is not None:
            info = head_info(served)
            if info:
                info["via"] = "server"
                if info["dirty"]:
                    warnings.append(f"{served} has uncommitted changes: the screen may show code that is in no commit")
                return info, warnings
        base = toplevel(repo) if repo else None
        if base is None:
            warnings.append("could not tell which checkout serves this page and the template has no repo: "
                            "run `template init <project> --repo PATH` (or capture with --repo/--commit) "
                            "so `template check` can tell when this screen goes stale")
            return None, warnings
        info = head_info(base)
        if not info:
            return None, warnings + [f"{base}: no commit to record"]
        info["via"] = "repo"
        if not explicit_repo:
            warnings.append(f"could not tell which checkout serves {source}; recorded HEAD of {base} "
                            f"({info['branch'] or 'detached'}). If another worktree or a container serves it, "
                            f"capture again with --repo <that checkout> or --commit <sha>")
        return info, warnings

    # a remote dev/staging URL: assume it runs the tip of the integration branch
    base = toplevel(repo) if repo else None
    if base is None:
        warnings.append("remote page and the template has no repo: run `template init <project> --repo PATH "
                        "--branch <deployed branch>` so `template check` can tell when this screen goes stale")
        return None, warnings
    branch = branch or default_branch(base)
    if not branch:
        return None, warnings + [f"{base}: no integration branch found (develop/dev/main/master); set --branch"]
    if do_fetch:
        note = fetch(base, branch)
        if note:
            warnings.append(note)
    ref = branch_ref(base, branch)
    sha = _out(base, "rev-parse", ref) if ref else None
    if not sha:
        return None, warnings + [f"{base}: branch {branch} not found"]
    host = urllib.parse.urlsplit(source or "").hostname or source
    warnings.append(f"recorded the tip of {ref} ({sha[:9]}) as what {host} serves; if it deploys another "
                    f"branch or lags behind, capture again with --commit <sha>")
    return {"repo": str(base), "commit": sha, "branch": branch, "dirty": False, "via": "branch-tip"}, warnings


# =========================================================================== staleness check


def _log(repo, rng: list[str], paths: list[str]) -> list[dict[str, str]] | None:
    args = ["log", "--no-merges", "--format=%H%x09%cI%x09%an%x09%s", *rng]
    if paths:
        args += ["--", *paths]
    out = _git(repo, *args)
    if out is None or out.returncode != 0:
        return None
    commits = []
    for line in out.stdout.splitlines():
        sha, date, author, subject = (line.split("\t", 3) + ["", "", ""])[:4]
        commits.append({"sha": sha, "date": date, "author": author, "subject": subject})
    return commits


def ui_paths(tm: dict[str, Any], screen: dict[str, Any] | None = None) -> list[str]:
    """Pathspecs whose changes count as UI changes (screen ``paths`` first, then the template's)."""
    for val in ((screen or {}).get("paths"), tm.get("ui_paths")):
        if isinstance(val, str):
            val = [p.strip() for p in val.split(",")]
        if isinstance(val, list):
            val = [str(p).strip() for p in val if str(p).strip()]
            if val:
                return val
    return []


def check_screen(screen: dict[str, Any], tm: dict[str, Any], *, fetched: dict | None = None,
                 do_fetch: bool = True) -> dict[str, Any]:
    """Freshness of one template screen against the template's integration branch.

    ``fetched`` caches fetch results per ``(repo, branch)`` across screens.
    """
    fetched = {} if fetched is None else fetched
    raw = screen.get("provenance")
    prov: dict[str, Any] = raw if isinstance(raw, dict) else {}
    tm_repo = tm.get("repo") or None
    repo = toplevel(prov.get("repo")) or toplevel(tm_repo)
    paths = ui_paths(tm, screen)
    res: dict[str, Any] = {"name": screen.get("name"), "status": UNKNOWN, "reason": "", "commits": [],
                           "total": 0, "captured_at": screen.get("captured_at"), "captured_commit": prov.get("commit"),
                           "via": prov.get("via"), "repo": str(repo) if repo else (prov.get("repo") or tm_repo),
                           "branch": None, "paths": paths, "notes": []}
    if repo is None:
        res["reason"] = ("the template has no repo to compare with: `template init <project> --repo PATH`"
                         if not (prov.get("repo") or tm_repo) else f"repo not found: {prov.get('repo') or tm_repo}")
        return res
    branch = tm.get("branch") or default_branch(repo)
    if not branch:
        res["reason"] = f"{repo}: no integration branch (develop/dev/main/master); set it with `template init --branch`"
        return res
    key = (str(repo), branch)
    if do_fetch and key not in fetched:
        fetched[key] = fetch(repo, branch)
    if fetched.get(key):
        res["notes"].append(fetched[key])
    ref = branch_ref(repo, branch)
    res["branch"] = ref or branch
    if ref is None:
        res["reason"] = f"{repo}: branch {branch} not found"
        return res

    sha = prov.get("commit")
    if not sha:
        res["reason"] = "captured before provenance was recorded (legacy screen): recapture it"
        since = screen.get("captured_at")
        if since:  # a hint only: what landed on the branch after the capture date
            commits = _log(repo, [f"--since={since}", ref], paths) or []
            res["total"] = len(commits)
            res["commits"] = commits[:MAX_COMMITS]
            if commits:
                res["notes"].append(f"{len(commits)} UI commit(s) on {ref} since the capture date")
        return res
    if not _out(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"):
        res["reason"] = f"captured commit {sha[:9]} is not in {repo} (unpushed worktree commit, or another repo)"
        return res
    commits = _log(repo, [f"{sha}..{ref}"], paths)
    if commits is None:
        res["reason"] = f"git log {sha[:9]}..{ref} failed"
        return res
    res["total"] = len(commits)
    res["commits"] = commits[:MAX_COMMITS]
    if prov.get("dirty"):
        res["notes"].append("captured with uncommitted changes in the checkout")
    anc = _git(repo, "merge-base", "--is-ancestor", sha, ref)
    if anc is not None and anc.returncode == 1:
        res["notes"].append(f"captured from {prov.get('branch') or sha[:9]}, which is not merged into {ref}: "
                            f"the screen may show UI that {ref} does not have")
    if commits:
        res["status"] = STALE
        res["reason"] = (f"{len(commits)} commit(s) on {ref} touch "
                         f"{'the UI paths' if paths else 'the repo'} since the capture: recapture it")
    else:
        res["status"] = FRESH
        res["reason"] = f"no {'UI ' if paths else ''}commit on {ref} since {sha[:9]}"
    return res


def worst(statuses) -> str:
    statuses = list(statuses)
    if not statuses:
        return FRESH
    if STALE in statuses:
        return STALE
    if UNKNOWN in statuses:
        return UNKNOWN
    return FRESH
