# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's
[private vulnerability reporting](../../security/advisories/new) ("Report a vulnerability" on the
repository's Security tab). Do not open a public issue for them.

Include what you ran, what happened, what you expected and, if you can, a minimal mockup folder that
reproduces it. You should get a first answer within 14 days. This is a small project maintained in spare
time, so there is no bounty and no guaranteed fix date; confirmed issues are fixed in the next release and
credited in the changelog unless you ask otherwise.

## Supported versions

Only the latest release gets fixes.

## Scope

In scope: the viewer server (it listens on 127.0.0.1 by default), the frame and screen tokens, the screen
sandbox (CSP sandbox, sandboxed frames and the probe's `postMessage` protocol), path handling for registered
folders and the plugin data dir, the subprocesses the plugin runs, and the Design page backend routes. A
mockup screen that reaches the viewer's page, its write token or its API is in scope.

Out of scope: what a mockup's script does inside its own sandboxed frame, including reading other registered
mockup files through the screen token (README, "What this does not protect against"), exposure you opt into
with `--tailnet` or `allow_lan`, and problems in Hermes itself (report those to the Hermes project).

The README section "Security and disclosure" lists what the plugin runs, reads and writes.
