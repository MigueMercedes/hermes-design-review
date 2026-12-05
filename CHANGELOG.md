# Changelog

All notable changes to this plugin are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The HTTP API behind the viewer is internal and may change
before 1.0.

## [Unreleased]

### Added
- Stalled rounds: when a verdict gets no new version (snapshot or `status review`) within `stale_after_minutes`
  (default 30; `stale_after_read_minutes`, default 90, once an agent read the feedback), a running viewer sends
  one notice per round (`event: "stalled"`) through the usual delivery, with ids, counts and the URL only.
  `pending` and `feedback` (field `stall`) show it too; `hermes artifacts ack <id>` or `artifacts_update` with
  `ack` silences it for the round.
- `check` warns `off-template-color` and `off-template-font` when a screen (`data-new` elements included) uses a
  color or font family that the project template never uses, naming the file and the value. Black, white,
  transparent and system font stacks never warn; an `off_template` reason in `artifact.json` (or on a screen
  entry) silences it. A warning only: `status review` is never refused for it.
- Pin comments alone now reach the agent: after `pin_notify_seconds` (default 60, `0` = off) without a new pin the
  viewer delivers one record (`event: "comments"`) with the new open pins, through the same delivery as a verdict
  (a comment on the linked card, plus `notify_command`). Pins an agent's `watch` already read are not announced.
- `docs/examples/notify-wake.py`: an example `notify_command` that wakes the Hermes session recorded at
  `status review` through the local gateway (`session.resume` + `prompt.submit`).

### Changed
- A `notify_command` that exits `75` had nobody to tell (for example no live session to wake): the viewer now
  shows a neutral "it is saved, your agent reads it with `hermes artifacts feedback`" note instead of a red
  delivery error, and the delivery record carries `skipped: true`.
- `hermes artifacts open` no longer opens the browser by default: it prints the viewer and Design page URLs.
  Pass `--browser` (or set `open_browser` to true) to open it; `--no-browser` is still accepted. `serve --open`
  is unchanged (opt-in).
- The review panel has a fourth tab, «Changelog» («Cambios»): «What changed in vN» moved there from
  Decisions, which now holds only the decisions. The tab shows a dot until that version's changes are
  opened; a first version says so. Screen links work from the new tab.
- The viewer ends in two buttons: «Send my changes» (`revise`) and «Approved: go ahead» (`approved`, now
  meaning "carry on with what comes next"). The «apply it and carry on» button (`proceed`) is gone from the
  viewer because it approved changes nobody had seen; the API and CLI still accept it.
- Open decisions have length limits (question 20 words, context 40, option 25, intro 50): `check` reports
  `long-decision` and `status review` is refused until they fit.

### Security
- Mockup screens are sandboxed. Every artifact, version and template file is served with
  `Content-Security-Policy: sandbox allow-scripts allow-forms` and a source list that keeps a screen's loads on
  the viewer's server (plus web-font hosts), and the viewer frames screens with
  `<iframe sandbox="allow-scripts allow-forms">`: a screen's script can no longer read the viewer's page, its
  write token or call the API. Screens load from `/sf/<screen token>/` (a third secret that serves mockup files
  only); a browser navigation to a screen elsewhere, and any under `/ft/`, is redirected there. An injected
  probe (`web/probe.js`) does the DOM work the viewer used to do itself (Highlight new, Show steps, the element
  under a pin, scroll, links between screens, focus mode) over a validated `postMessage` protocol. The
  embedded Design page now gets all of these too.

### Added
- Stale template detection: `template init --repo/--branch/--ui-paths`, per-screen `provenance` (commit the
  page was served from) recorded by `template capture` (`--repo`, `--commit`, `--paths`), and
  `template check <project> [screen...]` (fresh / stale with the commits / unknown). `new` refuses stale or
  unknown screens of a tracked template unless `--allow-stale "<why>"` (exit code 4), and `check` warns
  `template-stale` on artifacts built that way.
- `feedback --md`: the review as Markdown (decisions with answers and agent replies, open comments, link).
- `hermes design open` prints the artifact on the Design page of the Hermes Webapp first (and opens it)
  when the Webapp answers; tools return it as `design_url`.
- The submission JSON for `notify_command` carries `handoff` (session ids of the agent that ran the last
  `status review`) and `waiting`, so a command can wake that session when no `wait` is listening.
- Reply status `explained` for a written answer that was a doubt: the agent explains and asks again with a
  clearer block.
- The viewer warns when approving with open comments, and the free answer box invites questions.

## [0.1.0]

First public release.

### Added

- Local viewer for folders of clickable HTML mockups: every screen on one canvas with flow arrows, desktop
  and mobile views, focus mode and a gallery grouped by project and date.
- Pin comments, a decisions panel written back to `decisions.md` (or `decisiones.md`), review rounds and
  saved versions of each artifact.
- Per-project templates frozen from real product pages, screenshots and PDF export through headless
  Chrome or Chromium.
- `hermes design` / `hermes artifacts` CLI, five agent tools (`artifacts_list`, `artifacts_register`,
  `artifacts_feedback`, `artifacts_update`, `artifacts_share`), the `/design` and `/artifacts` slash
  commands, a bundled skill and a Design page in the Hermes Webapp.
- Review delivery to the plugin inbox, `hermes artifacts wait`, a comment on a linked kanban card, or a
  user-set `notify_command`; a new kanban card only with `notify kanban` (opt-in), on the board a user-set
  `board_command` names.
- A demo mockup (`docs/demo/refund-flow`), guides in `docs/` and screenshots regenerated by
  `scripts/screenshots.py`.
