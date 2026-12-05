# Viewer, Design page and sharing

The browser viewer, the Design page in the Hermes Webapp, sharing to messaging platforms and phone access over
a tailnet. Back to the [README](../README.md).

## The viewer

Routes: `/` the gallery, `/a/<id>` an artifact, `/t/<project>` a template (read-only).

- **Gallery.** Artifacts grouped by project, each a live, scaled cover of its first screen with title, status,
  date, counts (screens, decisions answered, open comments) and a kanban chip. Search (accent-insensitive),
  status filters, a "Templates" section and a Rescan button. Search, filter and scroll position are remembered
  per browser tab.
- **Canvas.** Every screen is a real `<iframe>` at 1440x900 (desktop) or 390x844 (mobile), laid out in a grid that
  fits the window, with arrows for the flow (solid: main flow, thin: link, dashed: variant). Frames load lazily.
  Drag the background or scroll to pan; zoom with Ctrl or Cmd and the wheel, a pinch, or the buttons; Fit
  re-fits. Drag a frame by its header to rearrange it (the position is saved; "Auto" returns to the automatic
  layout). Layout can also be a single row.
- **Focus mode.** Double-click a screen, press Enter, or open `?screen=<key>`: the screen at real size, live and
  interactive. Links that point at another screen of the artifact move focus to that screen. The browser's Back
  button returns from focus mode to the canvas.
- **Top bar.** Back, title, project, status select, version select, Desktop or Mobile, "Highlight new", comment
  mode, zoom, layout, shortcuts (`?`), panel toggle. Up to 900 px wide the status, version, layout and zoom
  controls move into a "more" menu; on a phone (640 px or less) the bar collapses to icons, the panel becomes a
  bottom sheet, and the default view is focus mode on the mobile viewport.
- **Panel.** Decisions (progress, options, text boxes that save as you type, and the review box with the three send buttons); Comments (grouped by screen, open first, click to jump to the pin); Info (status, dates,
  project, path, kanban card with a link to the board, template, versions with "Save version", share link).
  The title can be renamed and a card linked from Info (linking there stores the card but posts no comment).
  A save that fails keeps what you typed and shows the error; writes that get no answer fail after 20 seconds.
- **Live reload.** The page follows the files: an edited screen reloads alone and keeps its scroll; decisions and
  comments refresh without losing your place. A tab in the background drops its live stream and catches up when
  you return to it. The viewer allows at most 32 live streams at once.

Keyboard: `?` shows the list; `c` toggles comment mode (both also work after you click inside a screen); on the
canvas `0` fits, `1` is 100%, `+` and `-` zoom, `←` and `→` select a screen, `Enter` opens it; in focus mode `←`
and `→` go to the previous or next screen; `Esc` closes the topmost thing (popover, comment mode, focus mode).
Keys typed in the panel or in a comment box belong to them.

URL flags on `/a/<id>`: `?screen=<key>` focus mode on that screen, `?viewport=mobile`, `?version=N`,
`?comment=c3` jump to a pin, `?panel=decisions|comments|info|0`, `?overview=1` (chrome hidden, canvas fitted; what
`share` photographs), `?theme=dark|light`, `?lang=en|es`. The viewer follows the system light or dark setting.

## Design page in the Webapp

The plugin adds a **Design** page to the Hermes Webapp (the workspace the gateway serves at
`http://127.0.0.1:9119`): route `/design`, a "Design" row in the sidebar, page title "Design".

![The Design page in the Hermes Webapp](img/design-page.png)

- **Gallery.** Cards with a live cover of each artifact, grouped by date, with status chips that double as
  filters (All, Draft, In review, Approved, plus Changes requested when an artifact has that status), an
  "Awaiting my decision" filter, search, project and date pickers and a Rescan button (looks for new artifact
  folders under the registered roots, like the viewer's own Rescan, then reads the list again). The list also
  refreshes every 15 seconds while the gallery is open. Each card shows the number of screens, decisions
  answered out of total and the linked kanban card.
- **Detail.** Clicking a card opens that artifact's full viewer (canvas, pins, decisions panel, versions)
  inside the page, in the Webapp's sandboxed frame, with `?embed=1`: the viewer then hides its own back arrows
  and title, because the page has them. A small "open in separate tab" link is the fallback. Coming back to
  the gallery reloads the list, so the counters are current.
- **Backend.** The page talks only to the plugin's own routes under `/api/plugins/design-review/`: `GET /list`,
  `POST /rescan`, `GET /status` and `POST /stop` (`dashboard/plugin_api.py`, mounted through
  `dashboard/manifest.json`, which hides its dashboard tab and points at a no-op `dashboard/dist/index.js` so
  the classic dashboard loads nothing and reports no error; do not delete either file, or the routes are not
  mounted). `/list` starts the viewer when it is not running and reports errors as data with the command to
  run. A viewer started by an older version of the plugin has no frame token and cannot be embedded: the page
  then says so and shows the command to stop it, and the next request starts a new one.
- **Language.** The page follows the Webapp's language setting (Settings → `display.language`): Spanish when the
  Webapp is in Spanish, English for any other language. The embedded viewer gets the same language through
  `?lang=`.

**The desktop half ships off.** The Webapp copies `desktop/plugin.js` into `$HERMES_HOME/desktop-plugins/design-review/`
and, because it comes from a package, loads it disabled whatever the plugin says. Turn it on once in
**Webapp → Capabilities → Plugins** (the Design row, "Desktop" switch). After an update, use **Rescan** there or
Ctrl+K → "Reload desktop plugins". With a linked checkout, saving `desktop/plugin.js` re-syncs and reloads it.

The Webapp sandboxes every frame without `allow-same-origin`, so the viewer runs in an opaque origin and its
requests to its own server arrive as cross-site. The page therefore loads the viewer through a frame token
(see [Security](../README.md#security-and-disclosure)): `http://127.0.0.1:<port>/ft/<frame token>/a/<id>`. Inside the frame there is no `localStorage`
or `sessionStorage`; the viewer then keeps no per-browser preferences between visits (the storage calls fail
quietly). The screens are sandboxed, opaque-origin frames here as everywhere else, loaded from the screen
prefix (`/sf/<screen token>/`, never under the frame token); the probe script the server puts in each screen
does the DOM work over `postMessage`, so pins with their element, "Highlight new", "Show steps", links between
screens, focus mode and a live reload that keeps the scroll work the same as in a tab of their own.
Framed responses carry no `frame-ancestors` policy: Chromium blocks every frame whose ancestor is an opaque
origin under any `frame-ancestors` list, so the screens nested in the embedded viewer would stay blank.

## Sharing to messaging platforms

`hermes artifacts share <id>` (CLI) and `/artifacts share <id>` (slash command, returns the text) produce a
message like:

```text
Refund flow · In review
http://127.0.0.1:8797/a/refund-flow
MEDIA:<HERMES_HOME>/cache/screenshots/artifacts-refund-flow-overview.png
```

The CLI hands it to `hermes send --to <target>` (`share_target`, or `--to`). The image is written under
`$HERMES_HOME/cache/screenshots/` so that the gateway's media-delivery rules accept it. A localhost URL does not
open on a phone; add `--tailnet` (below) so the message carries a link the phone can reach.

## Phone access with `--tailnet`

```bash
hermes artifacts serve --tailnet         # foreground; prints both URLs
hermes artifacts config tailnet true     # or: make the background viewer do it too
```

The viewer reads this machine's MagicDNS name and tailnet IPv4 address from `tailscale status --json` and
listens on `127.0.0.1` and on that tailnet address (two sockets, never `0.0.0.0`). It accepts the tailnet name and
IP in the `Host` header and prints both URLs; open the tailnet one on your phone, signed in to the same tailnet.
Without Tailscale installed or connected it says so and serves on loopback only. If `host` is a wildcard
(`0.0.0.0` or `::`) no second socket is added, because the wildcard already covers the tailnet. The traffic is
plain HTTP over the tailnet, which Tailscale encrypts. Read the [security notes](../README.md#security-and-disclosure) first: everyone who can
reach this machine on the tailnet can use the viewer.
