"""Design Review, a Hermes plugin: review clickable HTML mockups in a local Figma-like viewer.

``register(ctx)`` wires the ``hermes design`` and ``hermes artifacts`` CLI commands (the same command under
two names), the agent tools (toolset ``artifacts``), the ``/design`` and ``/artifacts`` slash commands and
the bundled skill. The Design page in the Webapp comes from ``dashboard/`` and ``desktop/plugin.js``, which
Hermes loads from the manifests, not from ``register``. ``register`` is cheap (no disk scans, no server start)
and never raises: each registration is attempted on its own and failures are logged.
"""

from __future__ import annotations

import logging
from pathlib import Path

__version__ = "0.1.0"

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
SKILL_FILE = PLUGIN_DIR / "skills" / "artifacts" / "SKILL.md"
TOOL_NAMES = ("artifacts_list", "artifacts_register", "artifacts_feedback", "artifacts_update",
              "artifacts_share")


def _attempt(what: str, fn) -> bool:
    try:
        fn()
        return True
    except Exception as exc:  # one failing surface must not take the others down
        logger.warning("artifacts plugin: could not register %s: %s", what, exc)
        return False


CLI_NAMES = ("artifacts", "design")


def register(ctx) -> None:
    try:
        from . import cli, tools
    except Exception as exc:
        logger.warning("artifacts plugin: import failed, nothing registered: %s", exc)
        return

    # `design` matches the Webapp's "Design" page (the Webapp's own "Artifacts" page is something else);
    # `artifacts` stays because tools, skills and links call it.
    for cli_name in CLI_NAMES:
        _attempt(f"the `{cli_name}` CLI command", lambda cli_name=cli_name: ctx.register_cli_command(
            cli_name, cli.HELP, cli.setup_parser, cli.handle, description=cli.DESCRIPTION))

    session_cwd = getattr(ctx, "session_cwd", None)
    if callable(session_cwd):
        _attempt("the session cwd resolver", lambda: tools.set_cwd_resolver(session_cwd))

    for name in TOOL_NAMES:
        schema = tools.SCHEMAS[name]
        _attempt(f"tool {name}", lambda name=name, schema=schema: ctx.register_tool(
            name, tools.TOOLSET, schema, tools.HANDLERS[name], description=schema["description"]))

    for slash in CLI_NAMES:
        _attempt(f"the /{slash} command", lambda slash=slash: ctx.register_command(
            slash, tools.slash_command,
            description="List artifacts, show one, or share a screenshot + link",
            args_hint="[list | <id> | share <id>]"))

    if SKILL_FILE.is_file():
        _attempt("the artifacts skill", lambda: ctx.register_skill(
            "artifacts", SKILL_FILE,
            description="Make, register and iterate clickable HTML mockups (artifacts) for review"))
