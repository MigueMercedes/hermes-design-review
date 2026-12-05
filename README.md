# Design Review

**Review clickable HTML mockups before anything is coded.** Design Review is a plugin for
[Hermes Agent](https://hermes-agent.nousresearch.com). An agent builds a mockup of a product flow (a folder of
static HTML screens); you review it in a local, Figma-like viewer: every screen on one canvas with arrows for the
flow, desktop and mobile views, pin comments, a decisions panel that writes your answers back into a Markdown
file, saved versions, and two buttons like a design chat (send my changes for a new version, or approve and go
ahead). Per-project templates, frozen copies of your real product screens, keep the mockups honest:
a new mockup starts from what the software really looks like.

![Design Review: the flow canvas with the decisions panel](docs/img/banner.png)

It adds the `hermes design` command (`hermes artifacts` is the same command), five agent tools, the `/design` and
`/artifacts` slash commands, a bundled skill and a **Design** page in the Hermes Webapp. The core and the server
use only the Python standard library; the viewer is plain JavaScript with no build step and no external requests.

- Requires Hermes `>=0.23.0`, Python `>=3.11`, Linux or macOS (it uses POSIX file locks and process groups).
- Needs Chrome or Chromium only for screenshots, PDFs and capturing templates from a live URL.
- Version 0.1.0. The HTTP API behind the viewer is internal and may change before 1.0.

| Flow canvas | Pin comments | Design page in the Webapp |
|---|---|---|
| ![Every screen on one canvas, with arrows for the flow](docs/img/canvas.png) | ![A pin comment thread on a screen](docs/img/pins.png) | ![The Design page gallery in the Hermes Webapp](docs/img/design-page.png) |

## Install

```bash
hermes plugins install MigueMercedes/hermes-design-review && hermes plugins enable design-review
```

Tools, slash commands and the skill appear in the next Hermes session; the `hermes design` command works at
once. Update with `hermes plugins update`. To work from a checkout instead, link it into your Hermes home:
`ln -s /path/to/hermes-design-review "$HERMES_HOME/plugins/design-review"` (`HERMES_HOME` is `~/.hermes` by
default), then enable it the same way.

The Design page ships turned off, as every packaged Webapp plugin does: turn it on once in **Webapp →
Capabilities → Plugins** (the Design row, "Desktop" switch).

## Quick start (60 seconds)

```bash
# 1. Register a folder of HTML screens. Try the demo that ships with the plugin; copy it out first, because
#    folders inside the Hermes home are never served.
cp -r ~/.hermes/plugins/design-review/docs/demo/refund-flow ~/refund-flow-demo
hermes design add ~/refund-flow-demo --id refund-flow --project shop --title "Refund flow"

# 2. Open the viewer (starts a local server in the background, prints the URL)
hermes design open refund-flow

# 3. Review in the browser: comment with pins, answer the decisions, press one of the three send buttons.

# 4. Read what the reviewer said (an agent does the same with the artifacts_feedback tool, or waits for it
#    with `hermes design wait refund-flow`)
hermes design feedback refund-flow
```

Nothing to configure: the defaults serve `http://127.0.0.1:8797` and keep their data under
`$HERMES_HOME/plugin-data/design-review`. Registering never moves or copies your folder.

No mockups yet? Freeze the real product first, then scaffold from it
(see [Project templates](docs/concepts.md#project-templates)):

```bash
hermes design template init shop --repo ~/code/shop
hermes design template capture shop orders --url http://localhost:3000/orders --title "Orders"
hermes design template check shop orders     # fresh, or stale with the commits that changed it
hermes design new refund-flow --project shop --title "Refund flow" --from orders
```

## How it works

- **Artifact.** A folder of `N-slug.html` screens (`2b-…` for a variant). Arrows come from the real links between
  screens; `data-new` marks what the mockup adds.
- **Decisions.** `decisions.md` holds the open questions as blocks with options and a free answer. The viewer
  shows them as tappable cards and writes the answer back into the file, byte for byte.
- **Pins.** Comments anchored to a point on a screen, with replies, resolve and reopen, stored in
  `comments.json` next to the screens.
- **Sending.** One press of the send button is one submission: it lands in an inbox the agent reads with
  `hermes design wait` (any agent that can run a command), and as a comment on a linked kanban card.
- **Rounds and versions.** Each round saves a version; the next one shows what changed and which written
  answers the agent replied to.

![The decisions panel next to the canvas](docs/img/decisions.png)

Documentation:

- [Concepts](docs/concepts.md): artifacts, statuses, the decisions file grammar, pins, versions, the kanban
  link, how answers reach the agent, rounds and templates.
- [Reference](docs/reference.md): every CLI command, the agent tools and slash command, settings, environment
  variables and file formats.
- [Viewer, Design page and sharing](docs/viewer.md): the viewer's canvas and keyboard, the Design page in the
  Webapp, sharing to messaging platforms and phone access over a tailnet.
- The bundled skill (`skills/artifacts/SKILL.md`) is what agents read: the workflow from template to approval.

## How it differs from Mock Review

[Mock Review](https://github.com/apelabs-dev/hermes-mock-review) is another Hermes plugin for reviewing
mockups. Both show agent-built HTML for a person to comment on; they aim at different setups. Compared with Mock
Review 2.5:

| | Design Review | Mock Review |
|---|---|---|
| Who reviews | You, on your machine or your tailnet | You and invited people, with accounts, roles and share links |
| Mockup source | Frozen copies of your real product pages as the starting point | Any HTML the agent writes, checked against a bound design profile |
| Review surface | One canvas for the whole flow with arrows, plus focus mode | One round at a time, block by block |
| Questions | A Markdown decisions file the viewer edits in place | Approve / Change / Skip marks per decision, from `decisions.json` |
| Reaching the agent | Inbox plus `wait`, a kanban comment, your own command | Wakes the agent in the chat the review came from, through the Hermes webhook |
| Mockup isolation | Sandboxed, opaque-origin frames with a CSP sandbox and a same-server source list | Sandboxed frames with a strict CSP |
| Hosting | Loopback, or your tailnet on request; no accounts | Loopback or tailnet, with invites and optional Cloudflare Access sign-in |

Pick Design Review for a solo, local loop where mockups start from the real product and the decisions end up
in a file; pick Mock Review when other people review or you want the agent woken in chat.

## Security and disclosure

What a user should know before installing. Nothing here is hidden or optional behaviour; it is the list.

**Listener.** The viewer is an HTTP server started by `hermes artifacts open`, `serve`, `share`, `shot`, the
tools `artifacts_register`, `artifacts_feedback` and `artifacts_share`, `/artifacts <id>` and `/artifacts share`,
or the Design page in the Webapp (its `/list` call starts it as a side effect). `artifacts_list`, `artifacts_update` and
`/artifacts list` start nothing. By default it listens on `127.0.0.1:8797` only. It listens on a tailnet address
only when you ask (`--tailnet`, or `tailnet true`). It runs in the background, detached from the terminal, and
exits after 120 idle minutes unless you changed `idle_exit_minutes`. Its protections:

- **Bind policy.** Only loopback and tailnet addresses (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) are accepted as
  `host`. Any other address (a LAN address, `0.0.0.0`, `::`) makes the server exit with code 2 and a message,
  unless `serve --allow-lan` is given or the `allow_lan` setting is true; the server
  then prints a warning that every device that can reach the address can read and change every registered
  artifact. Agents must never turn it on.
- **Peer address.** The `Host` header is chosen by the client, so each listening socket also checks who is
  connecting: a loopback socket serves loopback peers only, a tailnet socket serves tailnet and loopback peers
  (403 otherwise). A `--allow-lan` socket serves any peer.
- **Host header.** Every request must carry a `Host` header (with the viewer's port) the viewer expects
  (`localhost`, `127.0.0.1`, `[::1]`, the bind hosts, the tailnet name and IP, and `extra_hosts`), otherwise 403:
  a guard against DNS rebinding.
- **Cross-site requests.** A request that the browser marks `Sec-Fetch-Site: cross-site` gets 403 when it is a
  frame, a subresource (script, image, fetch) or any non-GET, so another website cannot frame the viewer, load
  its pages or API as scripts, or call the write API. A cross-site top-level navigation (a link you click in a
  chat or a mail app) is still served. Same-site requests are allowed, and that includes a page served from
  another port of `127.0.0.1` or `localhost`: treat other local web servers as trusted. Browsers that do not send
  `Sec-Fetch-*` headers, and command-line clients, are covered by the other checks only. Every response that is
  not framed (see the frame token below) carries
  `Content-Security-Policy: frame-ancestors 'self' http://127.0.0.1:* http://localhost:*` (plus the tailnet name
  when there is one) and `Cross-Origin-Resource-Policy: same-site`. Framed responses, which only a request
  carrying the frame token gets, send `Cross-Origin-Resource-Policy: cross-origin` and no `frame-ancestors`.
- **Frame token (Design page).** The server holds a second random secret, the frame token, separate from the
  write token and stored in `server.json` (readable by you only) as `frame_token`. A request whose path starts
  with `/ft/<frame token>/` is a framed request: the prefix is checked with a constant-time comparison and
  stripped, and the rest is routed as usual. Only a framed request with the right token may arrive as
  `Sec-Fetch-Site: cross-site` (what a sandboxed, opaque-origin frame sends for its fetches, scripts, styles,
  images and nested frames, with `Origin: null`). Framed responses carry `Access-Control-Allow-Origin: null`
  (never `*`, never a reflected origin), answer CORS preflights for `X-Artifacts-Token` and `Content-Type` (and send
  `Access-Control-Allow-Private-Network: true` when a preflight asks with
  `Access-Control-Request-Private-Network: true`, Chromium's Private Network Access check for a frame that
  reaches a loopback server), and send `Referrer-Policy: no-referrer` so the token does not leak to other hosts. A wrong or missing token under
  `/ft/` is 403. The peer and `Host` checks run first and are unchanged, and every write still needs
  `X-Artifacts-Token`. The viewer shell adds the prefix to its own absolute URLs. Mockup screens are never
  served under it (see the next item).
- **Screen sandbox.** Every artifact, version and template file is served with
  `Content-Security-Policy: sandbox allow-scripts allow-forms` (no `allow-same-origin`, no popups, no top
  navigation), and the viewer frames each screen with `<iframe sandbox="allow-scripts allow-forms">`. A screen
  therefore runs in an opaque origin: its scripts cannot read the viewer's page, its write token, its cookies or
  storage, or call the viewer's API as the viewer. The same policy limits a screen's loads, fetches and form
  posts to this server, `data:` and `blob:` (plus the web-font hosts a frozen template may keep: Google Fonts,
  Adobe Fonts, Bunny Fonts, Font Awesome). Because a sandboxed screen's own requests arrive cross-site, screens
  load from `/sf/<screen token>/`, a third random secret (`screen_token` in `server.json`). That prefix serves
  GET and HEAD of artifact, version and template files and the probe script only, never the viewer shell, its
  scripts or the API; its responses carry `Access-Control-Allow-Origin: null` and `Referrer-Policy: no-referrer`.
  A browser navigation to an HTML or SVG file outside it (a tab, headless Chrome for `shot` and `export`) is
  redirected into it, and so is any such request under `/ft/`, so a screen never runs at an address that holds
  the frame token. HTML served under `/sf/` gets one injected script, `web/probe.js`, which does the few DOM jobs
  the viewer needs ("Highlight new", "Show steps", the element under a pin, scroll positions, links to other
  screens) and talks to the viewer over `postMessage`. The viewer accepts a message only from the window of a
  frame it created and only in the shape its type allows (known fields, types, ranges, capped strings); what a
  screen sends is used as numbers and plain text, never as HTML, and a link only after it is matched to a screen
  of the artifact or to an outside `http(s)` address.
- **Writes.** Every change (any non-GET request) must carry an `X-Artifacts-Token` header and
  `Content-Type: application/json` and be under 1 MB. No CORS headers are sent outside framed requests.
  Responses are `no-store`, with `nosniff` and `Referrer-Policy: same-origin` (`no-referrer` when framed).
- **Connections.** An idle or half-sent connection is dropped after 30 seconds; at most 32 live-reload streams are
  open at once (the next one gets 503). Control characters in a request line are replaced before they reach the
  log.
- **Static files.** Files are served only from registered artifact folders, saved versions and template
  folders, after resolving symlinks and `..`; any path segment that starts with a dot is refused; only web file
  types are served (HTML, CSS, JS, JSON, SVG and raster images, web fonts, `.mp4` and `.webm`, `.mp3`, `.ogg`,
  `.wav`, `.m4a`, `.pdf`, `.txt`; never `.md` or `.py`). `.json` and `.txt` files are served only from a
  subfolder, never from the root of an artifact or template (so `template.json` and a root-level `notes.txt` are
  not), and `artifact.json` and `comments.json` are never served raw. Errors never include tracebacks.
- **What can be registered.** The folder guard described under [Artifact](docs/concepts.md#artifact) keeps the viewer from serving `/`, the
  home directory, hidden directories of the home (`~/.ssh`, `~/.config`, ...) or the Hermes home.

What this does not protect against:

- The token is not a password. It is embedded in the viewer's page, which is served to any request that passes
  the checks above, and read requests need no token at all. It stops a web page in your browser from changing
  your data; it does not stop another user or process on the same machine, nor, with `--tailnet`, any device
  that can reach this machine on your tailnet. Those can read the registered artifacts and change statuses,
  decisions, comments and the kanban link. Restrict the machine's tailnet access with Tailscale ACLs, and do not
  use `--tailnet` or `allow_lan` on a shared host or network you do not trust.
- The frame token is not a password either. It is in the Design page's frame URL, which the Webapp's own code
  and anything that can read that page or `server.json` can see. It lives until the viewer stops (a new
  viewer makes a new one). Anyone who holds it can read the registered artifacts from a cross-site page in a
  browser on this machine (or the tailnet, with `--tailnet`); writes still need the write token, which the
  framed viewer page also carries.
- **A screen can read the screen token** from its own address, and with it every registered artifact, version
  and template file (not the viewer, the API or the tokens). The source list keeps a screen's loads and fetches
  on this server, but a screen can still navigate its own frame to any address, so a hostile script could carry
  what it read out that way: the sandbox protects your viewer and its write token, not the mockups' content
  from one another. The screen
  sandbox is a browser rule: a browser without CSP sandbox and `iframe sandbox` support (any current
  Chromium, Firefox or Safari has both) gets no isolation, and `curl` or another local program is covered by the
  other checks only. A screen can still show anything inside its own frame, including a fake form; it can also
  send the viewer probe messages, so it can move its own pins' offsets, ask the viewer to show another screen
  of the same artifact, or ask it to open an outside `http(s)` address in a new tab. Register only mockups you or your agents wrote, or otherwise trust. Frozen template screens
  have their scripts removed; a mockup an agent builds on top of them can add scripts again.
- Every `.html`, `.css`, `.js` and image file inside a registered folder is served, including from subfolders
  (`.json` and `.txt` only from subfolders). Do not register a folder that holds anything you would not show
  the reviewer.

**Subprocesses it runs.** This is every place the plugin starts a process (`subprocess` or `Popen`), with the
file it lives in:

- `python3 -I serve.py ...`: the viewer. In the background (detached, log in `<data dir>/server.log`) from
  `artifacts_core/links.py` when `open`, a tool, a slash command or the Design page needs it; in the foreground
  from `cli.py` for `hermes artifacts serve`.
- Chrome or Chromium, headless (`artifacts_core/shots.py`), for `shot`, `export`, `share`, `artifacts_share` and
  `template capture --url`. Each run uses a private temporary directory with a fresh profile (deleted
  afterwards, also after a kill), a time limit (at most the render time plus 30 seconds), and its own process
  group, killed on timeout. Screenshots and PDFs open only the local viewer's URLs. `template capture --url`
  opens the URL you give it and runs that page's scripts; if the page never goes network-idle it is captured
  right after load, with a warning. **Sandbox fallback:** Chrome runs with its sandbox. If Chrome reports that it
  has none (for example on Ubuntu 23.10 or later, where AppArmor blocks Playwright's Chrome from creating user
  namespaces) the run is retried once with `--no-sandbox`, and later runs in the same process use it at once.
  It is also used when the plugin runs as root. Without the sandbox a malicious page loaded by
  `template capture --url` has fewer barriers, so capture only pages you trust, or install a Chrome with a
  working sandbox and set `chrome_path`. The plugin never points Chrome at an existing browser profile.
- `tailscale status --json` (`artifacts_core/links.py`): read-only, only with `--tailnet` or `tailnet true`, to
  learn the machine's name and tailnet IP.
- `hermes kanban --board B comment T --author artifacts -- BODY` (`artifacts_core/links.py`): when you run `link`
  and when a review is sent for an artifact with a linked card (`notify` `auto` or `kanban`). The body is the
  review summary. Board and task id are checked before the command is built, and the body comes after `--`, so
  it can never be read as an option.
- `hermes kanban --board B create --assignee P --body-file - -- TITLE` (`artifacts_core/notify.py`): **only with
  `notify kanban`** and no linked card. It creates a card assigned to the profile that made the artifact (else
  `default`), on the project's board, else on `default`; the summary goes on stdin. The kanban dispatcher then
  starts an agent run for that card. Off by default.
- `git -C <artifact folder> rev-parse --show-toplevel` (`artifacts_core/notify.py`): only when `board_command` is
  set and a card is about to be created, to fill `{root}`.
- `board_command` (`artifacts_core/notify.py`): a command **you** set (empty by default), run when a card is about
  to be created to learn the project's board from its last output line. Split into words like a shell would, but
  run without a shell; `{root}` is replaced inside each word.
- `notify_command` (`artifacts_core/notify.py`): a command **you** set (empty by default), run after each review
  is sent (`notify command`, or `auto` when it is set), with the submission JSON (outcome, note, decisions, open
  comments, URL, `waiting`, `handoff`) on stdin. Split into words, run without a shell. `handoff` holds the
  session ids of the agent that handed the artifact over (Claude Code, Hermes, Herdr or tmux pane), so your
  command can wake that session. Pin comments alone also run it (`event: "comments"`, after `pin_notify_seconds`); see [Sending the answers](docs/concepts.md#sending-the-answers).
  A running viewer also runs it, once per round, for a stalled round (`event: "stalled"`: ids, counts and the
  URL, never the reviewer's text) after `stale_after_minutes`; it checks once a minute and only while it runs.
  `0` turns that off. See [Stalled rounds](docs/concepts.md#stalled-rounds).
- `hermes send --to TARGET MESSAGE` (`artifacts_core/links.py`): only from `hermes artifacts share` (not with
  `--dry-run`).
- The default browser, through Python's `webbrowser` (`cli.py`), only when you ask: `open --browser` (or the
  `open_browser` setting true) and `serve --open`. Plain `open` just prints the URLs; `--no-browser` is still
  accepted. Never with `--json`.

Apart from `notify_command` and `board_command`, which only you can set, every command is built by the plugin
from fixed parts and checked values, without a shell. The plugin never routes around Hermes' approval system,
never enables YOLO or non-interactive mode for a child, and never prompts, so it cannot hang an unattended
run. Every child gets the environment of the process that starts it; inside Hermes it first goes through
Hermes' own `agent.delegation_context.delegated_child_subprocess_env`, so a kanban worker's or a delegated
agent's fence is kept. The plugin reads the fence marker (`HERMES_DELEGATED_CHILD_CONTEXT`) to skip kanban
writes Hermes would refuse, and never removes, changes or filters it. A viewer an agent started stays fenced, so
reviews sent from it skip the card; when you (your shell or the Design page) reach such a viewer and no viewer
page is open on it, the plugin stops it and starts a fresh one in your environment, and otherwise says so. Set `hermes_bin` to `none` to turn off
every `hermes` call. The scripts in `scripts/` are development tools; the plugin never runs them.

**Network access.** The plugin and the viewer make no network request of their own, apart from loopback calls to
the viewer. The viewer's page has no CDN, external font or script. The one exception is template capture with
`--url` or `--html`:

- With `--url`, one plain GET (no cookies) to the address first, to learn where it really leads.
- After Chrome renders the page, the plugin downloads the stylesheets, images, fonts and media that page
  references, so the template works offline: http and https only, at most 5 MB per file and 40 MB in total,
  15 seconds per network step, 30 seconds per file and 120 seconds per capture, a generic browser User-Agent,
  gzip and deflate decoded (the size cap applies after decompression).
- Redirects are followed only to http and https, and never to a link-local address (`169.254.0.0/16`,
  `fe80::/10`, the range of cloud metadata services). Loopback and private addresses are allowed: capturing a
  product that runs on `localhost` is the main use. A capture can therefore reach anything this machine can
  reach, so run it only against pages you chose.

A mockup's own HTML can reference remote resources; `hermes artifacts check` warns about it, and the screen
sandbox's source list blocks them in the viewer (only the web-font hosts above are allowed).

**Data stored, and where.** Everything lives in `<data dir>` (see [Settings](docs/reference.md#settings)) and in the artifact and template folders
you register or create. Besides the plugin's own data it writes `$HERMES_HOME/cache/screenshots/artifacts-<id>-*.png`
for `share`. It reads the folders you register or scan, and the Chrome and Tailscale binaries it looks for. It
stores the reviewer's name from the `author` setting (default: the operating system user name) in comments and
review records, and sends it to the kanban card with the summary (and to `notify_command`, when you set one). It reads no `.env` file, no credentials, no
Hermes `auth.json` and no browser profile, and it stores no secret; `server.json` holds only the local session
token and is readable by you only.

**No telemetry. No self-update.** Nothing is reported anywhere, and the plugin never downloads or replaces its
own code; updates come from `hermes plugins update`.

To report a vulnerability, use the repository's private security advisory page rather than a public issue.

## Limitations

- **Capture is a snapshot of rendered HTML, not a browser clone.** Content drawn on a `<canvas>` is not captured
  (you get a warning). CSS that CSS-in-JS libraries (emotion, styled-components in production) insert through
  the browser's style API is not in the page's HTML and is lost, also with only a warning: compare a screenshot
  of the capture with the real page. A video is frozen as its first source (or poster) and seeking does not work.
- Capture renders at least 500 pixels wide, so a mobile layout that JavaScript builds cannot be captured
  accurately; responsive CSS is fine. A page that keeps a request open forever (a websocket or long poll) cannot
  wait for idle: it is captured right after load, with a warning, and content that scripts draw later may be
  missing; saving the rendered HTML and using `--html` is more reliable. Pages behind a login need `--html` (save the rendered
  page yourself); their assets are fetched without cookies. Only a synthetic site and static
  mockups were tried, not a real React or Next.js app.
- Frozen links are inert (`href="#"`). A new screen is wired in by giving the control that advances the flow a
  real `href` to the next screen file.
- Template screens are copied, not linked: a later re-capture does not update artifacts already scaffolded
  (`check` reports `template-drift` only when a referenced screen disappears). `NOTES.md` is not copied into an
  artifact. Re-captures and removed screens leave unused files in the template's `assets/` (a scaffold copies
  only what its screens use). `check` reads each screen's HTML only, not the `url()` references inside copied
  CSS.
- Chrome is required for screenshots and capture.
- The viewer has been tested in Chromium only. Not verified: other browsers, the clipboard buttons, reduced
  motion, real trackpad feel, the Design page in other Webapp setups than a local gateway (a remote or OAuth
  gateway, a secondary profile's plugin host; it was checked in a real Webapp 0.23.5 on loopback), a live gateway
  (including whether `MEDIA:` in the text a slash command returns is turned into an attachment; the agent-tool
  path is the documented one), real `hermes send` and kanban posting, and binding to a real tailnet address.
- macOS and Linux only. Chrome discovery on macOS is untested.
- Pin positions are stored per viewport; arrows and automatic layout are tuned for flows up to about a dozen
  screens (a flow of 10 steps and several variants fits at a small zoom). Arrows between frames of the same row
  do not avoid frames in hand-made layouts.
- No accounts, no hosted mode, and the viewer cannot edit screens or wake an agent by itself: feedback reaches
  an agent through `wait`, a comment on a linked kanban card, your `notify_command` (which gets the handing-over
  session's ids to wake it), an opt-in card
  (`notify kanban`) or `artifacts_feedback`. The title and kanban card can be edited in the viewer; the
  project cannot.
- `scan` picks folders by name (`maquetas`, Spanish for "mockups", `artifacts`, `mockups`, `prototypes`), so a build folder called
  `artifacts` with HTML in it would be adopted; unwanted ones are removed with `remove`.
- Only the file types listed under Security are served; a screen that uses another one shows it broken. Video
  and audio seeking does not work (no HTTP range requests).
- Version snapshots have a size limit (200 MB per version) but no limit on how many are kept; unchanged files
  are hard-linked, and `remove --purge-versions` deletes them.

## Development

Everything is plain Python (standard library only) and plain JavaScript; there is nothing to build or install.
From the repository root:

```bash
python3 -W error::ResourceWarning -m unittest discover -s tests -t .
```

The suite is stdlib `unittest` (it also runs under pytest) and takes about a minute. Tests use ports 18700
to 18799, fake `hermes` and `tailscale` binaries (nothing real is called), and an isolated data dir and
`HERMES_HOME`. The sample mockups they need ship in `tests/fixtures/` (a Spanish flow with `decisiones.md`, the
Spanish name of `decisions.md`, and an English flow with `decisions.md`); `ARTIFACTS_TEST_FIXTURES` can point at
an extra folder of real mockups, which adds scan and parse tests and is not required. Tests that need Chrome or
`fastapi` skip when those are missing. [CONTRIBUTING.md](CONTRIBUTING.md) has the JavaScript checks and the
release flow.

Layout: `__init__.py` (registration), `cli.py`, `tools.py`, `serve.py` (standalone server), `artifacts_core/`
(`paths`, `store`, `flow`, `decisions`, `comments`, `server`, `links`, `notify`, `templates`, `freeze`, `shots`,
`i18n`), `web/` (the viewer), `dashboard/` (backend routes for the Design page), `desktop/plugin.js` (the Design
page), `skills/artifacts/SKILL.md`, `docs/` (guides, the demo mockup and the screenshots) and `scripts/`
(`screenshots.py` regenerates `docs/img/` from the demo). Inside `artifacts_core` imports are relative;
`serve.py` and the tests put the plugin folder on `sys.path`. To run the viewer without Hermes:
`python3 serve.py --data-dir <dir> --port 8797` (`--allow-lan` is available there too).
`hermes plugins validate .` checks the manifest against what `register()` registers.

## License

MIT. See [LICENSE](LICENSE).
