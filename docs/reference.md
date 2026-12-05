# Reference

The CLI, the agent tools and slash command, the settings, and the files the plugin reads and writes. Back to the
[README](../README.md).

## CLI reference

`hermes design` and `hermes artifacts` are the same command: `design` matches the Webapp's Design page (the
Webapp's own Artifacts page is a different thing), `artifacts` stays for scripts, agents and skills. The
examples below use `hermes artifacts`.

All commands are `hermes artifacts <command>`. Every command accepts `--json` after its name (machine-readable
output only, no other text; errors still go to stderr as plain text). Exit codes: `0` ok, `1` runtime error,
`2` usage error. Output is plain; color is off when not a terminal or when `NO_COLOR` is set. An unknown id lists
close matches.

| Command | What it does |
|---|---|
| `list [--project P] [--status S]` | registered artifacts with status, screens, decisions answered, open comments |
| `show <id>` | metadata, screens, decision progress, open comments, URLs |
| `add <path> [--title T] [--project P] [--id ID] [--card BOARD:TASK] [--status S]` | register a folder and write its `artifact.json` |
| `scan [ROOT ...] [--remember]` | adopt mockup folders under the roots (default: the remembered roots); writes nothing into them |
| `remove <id> [--purge-versions]` | unregister; the folder is never deleted |
| `new <slug> --project P --title T [--from a,b] [--dir PATH] [--card BOARD:TASK]` | scaffold an artifact from the project's template |
| `open [<id>] [--screen KEY] [--browser] [--no-browser]` | start the viewer if needed and print the viewer and Design page URLs; opens the browser only with `--browser` or the `open_browser` setting (`--no-browser` is accepted and wins over the setting) |
| `serve [--port N] [--host H] [--tailnet] [--idle-exit MIN] [--open]` | run the viewer in the foreground |
| `stop` | stop the background viewer |
| `status <id> {draft,review,changes,approved}` | set the status (moving into `review` saves a version) |
| `snapshot <id> [-m LABEL]` | save a version |
| `versions <id>` | list saved versions |
| `link <id> BOARD:TASK [--no-comment]` | store the card and post a comment with the viewer link |
| `wait <id> [--timeout N]` | block until the reviewer sends the answers, print them (exit `3` on timeout) |
| `watch <id> [--timeout N] [--include-existing] [--json]` | block until a NEW open comment arrives (bursts within ~3 s come together), print it with screen file, pin, element and HTML context; marks it read (exit `3` on timeout) |
| `feedback <id> [--md]` | the review verdict, each decision (chosen option, written answer), open comments; `--md` prints it as Markdown to paste into a PR, a handoff or a card (does not mark it read) |
| `resolve <id> COMMENT_ID [-m NOTE]` | resolve a pin comment, with an optional note |
| `reply-decision <id> KEY --status {done,not_done,no_fit,explained} -m TEXT [--screen FILE ...]` | answer the reviewer's written answer of a decision (required before going back to `review`) |
| `pending` | reviews no agent has read yet, and stalled rounds (a verdict with no new version in time), across every artifact |
| `ack <id>` | silence the stalled notice of the current verdict round (it needs no new version) |
| `shot <id> [--screen KEY] [--viewport {desktop,mobile}] [--overview] [--out DIR]` | PNG screenshots |
| `export <id> [--screen FILE] [--out PATH]` | PDF to print: one screen, or one PDF per screen |
| `share <id> [--to TARGET] [--dry-run]` | overview screenshot and link through `hermes send` |
| `check <id>` | lint (exit 1 when there is an error-level finding) |
| `template list` | list project templates |
| `template show <project>` | the screens of a template |
| `template init <project> [--dir D] [--title T]` | create a template |
| `template capture <project> <name> (--url URL \| --html FILE --base-url URL) [--title T] [--wait MS]` | freeze a real page into the template |
| `template remove <project> <name>` | remove a screen from a template |
| `config [KEY [VALUE]] [--unset]` | read or write settings |

Notes on individual commands:

- `add`, `new`: with no `--card`, the kanban worker's card is used when the environment names one. `--project`
  wins over the inferred project. `add` without `--id` derives the id from the nearest parent folder name (skipping
  `maquetas` (Spanish for "mockups"), `artifacts`, `mockups`, `prototypes`, `docs`, `design`) and the folder name; `new` uses the slug as the id (a `-2`, `-3` suffix when it is taken). `new` copies the chosen template
  screens as `1-<name>.html`, `2-<name>.html`, ... with the assets they use (and any file you placed by hand in
  the template's `assets/`), writes a `decisions.md` (a `decisiones.md` when `language` is `es`) with one
  placeholder block, and registers the result. Without `--from` it copies every template screen, but only when
  there are six or fewer. A template with no screens yet is an error, and so is an empty `--from`. The target is
  `<dir>/<slug>`, else the template's artifacts folder, else `./artifacts/<slug>`; it refuses a non-empty
  folder, and a target the folder guard refuses (see [Artifact](concepts.md#artifact)) is removed again. A project with no template
  gets one neutral starter screen.
- `scan`: finds folders that contain an `artifact.json`, and the children of any folder named `maquetas`,
  `artifacts`, `mockups` or `prototypes` that hold at least one `.html` file (up to 6 levels deep, no symlinks;
  it skips names that start with `.` or `_`, `node_modules`, `capturas` (Spanish for "screenshots"), `assets`, `src`, `dist`). Folders the
  guard refuses are listed as skipped (`skipped` in `--json`) and the scan goes on. Folders that vanished are
  reported, never deleted from the registry.
- `open`: reuses a healthy server, or starts one detached from your terminal and waits up to 8 seconds. It stops
  by itself after `idle_exit_minutes` without requests. `--screen` opens that screen in focus mode. With
  `--json` it prints the URLs and never launches a browser.
- `serve`: foreground, Ctrl+C stops it, and with no `--idle-exit` it never exits on its own. `--host` is
  repeatable. It refuses to start while another viewer runs for the same data dir. With `--json` it prints
  `{local, tailnet, pid, port, hosts}` and opens no browser. A host that is not loopback or a tailnet address
  is refused (see [Security](../README.md#security-and-disclosure)); the command has no flag to allow it.
- `stop`: stops the background viewer started by `open`, the tools or the Design page.
- `link`: exits 1 when the card was stored but the comment could not be posted. Run from a process Hermes
  fences (a kanban worker's or a delegated agent's child), it stores the card, posts nothing, reports
  `comment: "fenced"` with the `comment_body` for the agent to post with `kanban_comment`, and exits 0.
- `shot`: with no flag, one PNG per screen at the viewport size (mobile at 2x); `--screen` one screen;
  `--overview` the whole canvas with arrows at 1600x1000. Files go to `<data dir>/shots/<id>/` unless `--out`. A
  picture taken while the viewer died is deleted and reported as an error.
- `export`: prints a screen to PDF with the same headless Chrome as `shot` (`chrome_path`). Page size and
  backgrounds come from the screen's own CSS: put `@page { size: 60cm 90cm; margin: 0 }` and
  `print-color-adjust: exact` in it. `--screen FILE --out x.pdf` writes that file; without `--screen` every
  screen gets its own PDF in the `--out` folder (default `<data dir>/pdf/<id>/`). Minimal on purpose; **not
  done yet:** bleed, crop marks, CMYK / print-shop PDF/X (output is RGB, trim size only).
- `share`: takes the overview screenshot, copies it to `$HERMES_HOME/cache/screenshots/artifacts-<id>-overview.png`
  and runs `hermes send --to <target> "<title> · <status>\n<url>\nMEDIA:<png>"`. `--dry-run` prints that command
  and sends nothing. Exit 1 when the send failed.
- `check`: prints findings with a level and a code. Errors (exit 1): `missing-folder`, `manifest-corrupt`,
  `missing-screen`, `no-screens`, `broken-link` (a link to a missing file, or a root-relative link),
  `decisions-unparsable`. Warnings: `missing-asset`, `absolute-links` (remote assets, so the screen breaks
  offline), `not-frozen`, `no-template`, `template-drift` (a referenced template or screen is gone),
  `placeholder-decisions` (the scaffold's example block D1 is still in the decisions file),
  `off-template-color` and `off-template-font` (below). A fresh `new` scaffold therefore gives one warning and
  exit 0.
- `check`, off-template values: when the artifact's project has a template, every color (hex, `rgb()`/`rgba()`,
  `hsl()`/`hsla()`) and font family a screen uses that appears nowhere in the template (its frozen screens and
  every `.css` file in the template folder) is reported, one warning per screen and kind, naming the file
  (the screen or a local stylesheet it links) and the value: up to six values, then "+N more". Elements marked
  `data-new` are checked too: new UI follows the product's palette. Colors compare by value (`#f00`,
  `rgb(255 0 0)` and `hsl(0 100% 50%)` are one color). Only CSS values are read (`<style>`, `style=""`, linked
  local stylesheets, `fill`/`stroke`/`bgcolor`-style attributes), never selectors. Never reported: black and
  white at any alpha, fully transparent colors, keywords (`transparent`, `currentColor`, `inherit`), values
  behind `var()`, and generic or system font families (`sans-serif`, `serif`, `monospace`, `system-ui`,
  `-apple-system`, `Segoe UI`, `Roboto`, `Arial`, ...). To silence it on purpose, set `"off_template":
  "<why>"` in `artifact.json`, or on one entry of its `screens` list. A warning only: `status review` never
  refuses because of it. No template for the project: nothing is checked (`no-template` covers that).
- `template capture`: needs exactly one of `--url` or `--html`; `--html` needs `--base-url`. `--wait` is the
  render time in milliseconds (default 3000). For pages behind a login, save the rendered HTML yourself and use
  `--html` (see [Project templates](concepts.md#project-templates)). `template init` refuses to move a
  project's template to another folder; keep the template in the product repo with `--dir`. Invalid screen
  entries in a hand-edited `template.json` are dropped without a message.
- `config`: with no arguments prints every setting, empty ones included; `config KEY` prints one;
  `config KEY VALUE` sets it; `--unset` returns to the default. Changing `port`, `host`, `tailnet` or
  `extra_hosts` needs `hermes artifacts stop` and a new `open`. Only the keys in the Settings table are accepted.

## Agent tools and the slash command

Toolset `artifacts`. Every handler returns a JSON string, and errors come back as `{"error": "..."}`.

| Tool | Arguments | Returns |
|---|---|---|
| `artifacts_list` | `project?`, `status?` | `count`, `viewer_running`, and per artifact: id, title, project, status, screens, decisions as `"2/7"`, open comments, missing, kanban card, URL |
| `artifacts_register` | `path`, `title?`, `project?`, `card?` (`BOARD:TASK`), `status?` | id, URL, tailnet URL, `check` findings to fix, `viewer_running` (and `viewer_error` when the viewer could not start). Relative paths resolve against the session's working directory. A folder the guard refuses comes back as `{"error": ...}` |
| `artifacts_feedback` | `id` | status, review verdict and note, decisions (per block: chosen option, written answer, answered, `round`, agent `replies`, `needs_reply`), open comments with screen, viewport, position and replies, counts, URL, `viewer_running`, and `stall` (the verdict round still waiting for a new version: `outcome`, `minutes`, `read`, `acked`, `stalled`; `null` when nothing waits) |
| `artifacts_update` | `id`, `status?`, `reply?` (`[{comment_id, text}]`), `resolve?` (`[{comment_id, note?}]`), `decision_replies?` (`[{key, status, text, screens?}]`), `snapshot_label?`, `ack?` (true: silence the stalled notice of the current round) | the new status, resolved and replied ids, version number, open comment count, `acked` when `ack` was given; when an item failed, `errors` (an unknown comment id lists the open ones) and `partial: true`, and everything else was still applied |
| `artifacts_share` | `id`, `screen?`, `viewport?` | `url`, `tailnet_url`, `image_path`, and a `hint` |

`artifacts_share` takes the screenshot (the overview by default) but sends nothing. `image_path` makes the Hermes
TUI show the image inline. On messaging platforms the agent must put `MEDIA:<image_path>` on its own line in its
reply (outside code blocks) for the image to be attached. Do not also run `hermes artifacts share` in a turn
that is already on a messaging platform: both paths deliver the image.

`artifacts_register`, `artifacts_feedback` and `artifacts_share` start the viewer when it is not running, so the
URL they return opens. `artifacts_list` and `artifacts_update` start nothing; the list reports `viewer_running`.

`/artifacts` (or its twin `/design`) works in the CLI, the TUI and messaging platforms and always returns text:

| Command | Output |
|---|---|
| `/artifacts` or `/artifacts list` | the artifacts with status, decision progress, open comments and URL; a hint line when the viewer is stopped (this does not start it) |
| `/artifacts <id>` | one artifact: review verdict, each decision with the answer, open comments, URL (starts the viewer) |
| `/artifacts share <id>` | screenshot and link; the text ends with a `MEDIA:` line |

Text that comes from the mockup's authors or the reviewer (titles, decisions, answers, notes, comments) is
collapsed to one line and any `MEDIA:` tag or `[[directive]]` in it is broken up before it goes into a slash
reply or a share message, so it cannot make the gateway attach a file. The `MEDIA:` line the plugin adds itself
is the only one.

Under `plugins.isolation: host` Hermes does not register plugin CLI commands. The tools, the slash command and
the Design page still work, and their hints then name the tools and `/artifacts` instead of `hermes artifacts`.

The plugin also registers a bundled skill, `artifacts:artifacts`, that teaches an agent the whole workflow.

## Settings

Stored in `<data dir>/settings.json`; read and write with `hermes artifacts config`. All are optional.

| Key | Default | Meaning |
|---|---|---|
| `port` | `8797` | viewer port. Two Hermes profiles have separate data dirs but the same default port: give each its own |
| `host` | `127.0.0.1` | listen address. Loopback and tailnet addresses only, unless `allow_lan` is set (see [Security](../README.md#security-and-disclosure)) |
| `language` | `auto` | `auto`, `en` or `es`: viewer language and the language of server-written text (card summaries, share messages). `auto` follows the browser in the viewer and `$LANG` elsewhere |
| `author` | `$USER` | name recorded on comments and reviews |
| `idle_exit_minutes` | `120` | the background viewer exits after this many minutes with no request and no open page (`0` never) |
| `share_target` | `telegram` | default `hermes send --to` target for `share` |
| `chrome_path` | empty | Chrome or Chromium binary for screenshots and capture |
| `extra_hosts` | `[]` | extra `Host` header names the viewer accepts (comma separated on `config`) |
| `kanban_dashboard_url` | `http://127.0.0.1:9119` | base URL of the Hermes Webapp (formerly the dashboard), used to link a card's board from the viewer |
| `hermes_bin` | empty | the `hermes` executable used for kanban comments and `hermes send` (empty: `hermes` on `PATH`); `none` disables both |
| `notify` | `auto` | how a submission reaches the agent besides the inbox: `auto` (comment on a linked card, plus `notify_command` when set), `kanban` (also creates a card when none is linked), `command`, `off`. See [Sending the answers](concepts.md#sending-the-answers) |
| `notify_command` | empty | command run with the submission JSON on stdin (`notify` = `command`, or `auto` when set) |
| `pin_notify_seconds` | `60` | seconds of quiet after the last pin comment before the agent is told (one message for a burst of pins), through the same delivery as a verdict. `0` = off. See [Sending the answers](concepts.md#sending-the-answers) |
| `stale_after_minutes` | `30` | minutes after a verdict (`revise`, `approved`, `proceed`) with no new version (snapshot or `status review`) before the round counts as stalled and one notice goes out. `0` = off. See [Stalled rounds](concepts.md#stalled-rounds) |
| `stale_after_read_minutes` | `90` | the same limit once an agent has read the feedback (`feedback`, `artifacts_feedback`, `wait` or `watch`); counted from the verdict too. `0` = never after a read |
| `board_command` | empty | command that prints the kanban board of a project, used only when `notify kanban` creates a card. Run without a shell; `{root}` inside an argument becomes the artifact's git repository root. Empty: the artifact's `project` field is the board |
| `tailnet` | `false` | the background viewer also listens on the machine's tailnet address |
| `allow_lan` | `false` | lets the viewer listen on a LAN or wildcard address (read the Security section first). `serve --allow-lan` does it for one run |

Environment variables: `ARTIFACTS_DATA_DIR` (data dir), `HERMES_HOME` (the Hermes home; inside Hermes the active
profile's home is used, resolved on every call), `ARTIFACTS_HERMES_BIN`, `ARTIFACTS_TAILSCALE_BIN`,
`ARTIFACTS_BOARD_COMMAND` (overrides `board_command`, even when set to empty), `CHROME`,
`PLAYWRIGHT_BROWSERS_PATH`, `NO_COLOR`, `HERMES_KANBAN_BOARD` and `HERMES_KANBAN_TASK` (set by Hermes inside a
kanban worker), `HERMES_PROFILE` and `HERMES_PROFILE_NAME` (the profile recorded as an artifact's creator,
else the name of a `profiles/<name>` Hermes home, else `default`) and `HERMES_PLUGIN_HOST_PROCESS` (set by Hermes under `plugins.isolation: host`).

Chrome is found in this order: `chrome_path`, `$CHROME`, `chromium`, `chromium-browser`, `google-chrome`,
`google-chrome-stable`, `chrome`, `microsoft-edge` on `PATH`, the newest Playwright Chromium, the newest
Playwright headless shell, the macOS app folders, then `brave-browser`.

The data dir is, in order: `$ARTIFACTS_DATA_DIR`, Hermes' per-plugin storage for this plugin, then
`$HERMES_HOME/plugin-data/design-review`.

## Folder layout and file formats

```text
<data dir>/
  registry.json        {"schema":1, "artifacts":{"<id>":{"path","added","project"}}, "templates":{...}, "roots":[...]}
  settings.json        only the keys you changed
  server.json          pid, port, hosts, token of the running viewer (mode 600; removed on exit)
  server.log           the background viewer's log
  versions/<id>/<n>/   immutable copies of an artifact folder
  shots/<id>/          screenshots from `shot`
  templates/<project>/ default home of a project template (use `template init --dir` to keep it in a repo)
  locks/               lock files; every JSON write is atomic and locked (CLI, viewer and tools write concurrently)

<artifact folder>/     travels with the mockup and may be committed to git
  N-slug.html ...      the screens
  assets/              CSS, images and fonts the screens use
  artifact.json        manifest (written by `add` or the first change to an adopted folder)
  comments.json        pin comments (created on the first comment)
  decisions.md         decisions (or decisiones.md)

<template folder>/
  template.json        project, title, screens (name, file, title, source, captured_at, viewport)
  <name>.html          frozen real screens
  assets/css, assets/files   content-addressed, shared by all screens of the template
  NOTES.md             the product's UI rules for agents
```

If `registry.json` is not valid JSON it is renamed to `registry.json.corrupt-<timestamp>` before anything is
written. If it cannot be read at all (an I/O error), nothing is written and the viewer's API answers 503.

`artifact.json` (only `schema`, `id`, `title`, `project`, `created` and `status` are required; unknown keys are
kept when the file is rewritten):

```json
{
  "schema": 1,
  "id": "refund-flow",
  "title": "Refund flow",
  "project": "shop",
  "created": "2026-11-26",
  "updated": "2026-11-26T19:47:36-04:00",
  "status": "review",
  "kanban": {"board": "shop", "task_id": "t_ab12cd34"},
  "template": {"project": "shop", "screens": ["orders"]},
  "review": {"verdict": "changes", "note": "Add the reason field", "at": "2026-11-26T19:47:32-04:00", "author": "ana"},
  "versions": [{"n": 1, "at": "2026-11-26T19:47:06-04:00", "label": "", "status": "review"}]
}
```

Optional keys override what is inferred from the files on every read: `screens`
(`{key, title, step, kind: step|variant|reference, compare_with}`; a `screens` list replaces the inferred one, so
a screen you leave out disappears from the viewer), `edges` (`{from, to, kind: next|link|variant}`),
`viewports` (`{"desktop":[1440,900],"mobile":[390,844]}`) and `layout` (`{"<screen>":[x,y]}`, written when
frames are dragged in the viewer). A screen key is a path relative to the folder and may carry a query or hash
(`list.html?state=empty`). `off_template` (a reason string, on the artifact or on a `screens` entry) silences
the `off-template-color` and `off-template-font` warnings of `check`.

`comments.json`:

```json
{
  "schema": 1,
  "next": 2,
  "comments": [
    {
      "id": "c1", "screen": "2-refund-form.html", "viewport": "desktop", "x": 0.3, "y": 120.0,
      "text": "Show the refund reason field here", "author": "ana", "created": "2026-11-26T19:47:31-04:00",
      "resolved": true, "resolved_note": "Added the reason field", "resolved_at": "2026-11-26T19:47:36-04:00",
      "version": null,
      "replies": [{"author": "hermes", "text": "done", "at": "2026-11-26T19:47:43-04:00"}]
    }
  ]
}
```

`x` is a fraction (0 to 1) of the viewport width; `y` is CSS pixels from the top of the screen, or of the inner
scrolling pane for app-shell screens that scroll inside a container.

`template.json`:

```json
{
  "schema": 1,
  "project": "shop",
  "title": "Shop",
  "artifacts_dir": "",
  "updated": "2026-11-26T19:46:43-04:00",
  "screens": [
    {"name": "orders", "file": "orders.html", "title": "Orders", "source": "http://localhost:3000/orders",
     "captured_at": "2026-11-26T19:46:43-04:00", "viewport": [1440, 900]}
  ]
}
```

`source` is the final address after redirects; `requested` holds the address you gave when it differs, and
`from_file` the saved file's name for a capture with `--html`. A frozen screen carries
`<meta name="artifact-frozen" content="<source url>">`. Screens scaffolded from it get a comment
(`built from template shop/orders; mark new elements with data-new`) right after `<body>`.
