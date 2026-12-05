# Concepts

How Design Review models a mockup review: artifacts, statuses, the decisions file, pins, versions, the kanban
link, how answers reach the agent, rounds, and project templates. Back to the [README](../README.md).

## Artifact

A folder of static HTML screens. The screens are the top-level `*.html` files (not `index.html`, not names that
start with `_` or `.`, not names that are not valid UTF-8); everything else in the folder (CSS, images, a
`decisions.md`, an `artifact.json`) is support. The plugin keeps a registry of artifact folders; registering
never moves or copies them.

- Screen names follow `N-slug.html` (`3-checkout.html`), variants `Nb-slug.html` (`3b-checkout-error.html`). The
  file-name prefix gives the step label (`3`, `3b`) and the order; a letter after the number makes it a variant.
  A `<title>` gives the screen title. A screen with no number is kept in file order and numbered after the last
  numbered step.
- Arrows are inferred from real `<a href>` links between screens: an anchor whose text contains `Next`,
  `Siguiente`, `Continuar` or an arrow `→` is a main-flow arrow (`Continue` is not recognised), any other link is
  a thin arrow, and an anchor with `Back`, `Previous`, `Volver`, `Anterior` or `←` draws no arrow of its own
  (on a variant screen it marks which screen the variant belongs to, drawn dashed). When no main-flow link
  exists, the steps are chained in order only if some screen is numbered by its file-name prefix or a
  `Step N of M` tag; screens with no numbering are treated as alternatives and are not chained.
- An optional `index.html` can set the screen order: by its links to the screens, or, when it has none, by the
  screen names quoted in its scripts.
- The element that leads to the next screen carries `data-next="<screen>.html"` (only an attribute: the screen looks
  the same). The viewer's "Show steps" switch rings it with a solid orange ring (never the dashed accent of
  `data-new`), draws the arrow from it and makes it clickable; off by default at real size, on in the canvas and
  Compare, no ring on a phone (the focus bar says "Step 2/7 · comes from «…»" with a link back).
- Elements that are new in this mockup carry a `data-new` attribute. The viewer's "Highlight new" toggle outlines
  them in every screen.
- `artifacts add` writes an `artifact.json`; `artifacts scan` adopts folders without writing anything into them.
- What can be registered: a folder with at least one `.html` screen or an `artifact.json`. These are refused
  (add, scan and `new` alike): the filesystem root, the home directory itself, anything inside a hidden
  (dot) directory directly in the home directory (`~/.config/...`, `~/.local/...`), and anything inside the
  Hermes home. A hidden folder inside a project, such as `~/project/.worktrees/...`, is allowed. The viewer would otherwise serve that folder's
  files.
- A folder that is moved or renamed keeps its id, versions and kanban card when you register it again (`add` or
  `scan`) and its old path is gone. A copied folder gets a new id and none of the original's versions.

## Statuses

| Status | Meaning |
|---|---|
| `draft` | being built by the agent |
| `review` | waiting for the reviewer |
| `changes` | the reviewer chose "Send my changes" (`revise`) |
| `approved` | the reviewer chose "Approved: go ahead" (`approved`, or the older `proceed`) |

Moving an artifact into `review` (CLI, tool or the viewer's select) saves a version first; setting `review` on an
artifact that is already in review saves nothing. The send buttons also save a version, labelled with the
outcome, and notify the agent (next section).

## Decisions file

`decisions.md` (or `decisiones.md`, its Spanish name; both are read, `decisiones.md` first) holds the open questions the
agent needs answered. The viewer shows each question as a block with tappable options and a text box, and
writes the answer back. The agent authors the file, the reviewer answers in the viewer, and `artifacts_feedback`
reads the result. An example:

```markdown
# Decisions: Refund flow

> Mark `[x]` on the option you choose. Add notes after **Write:**.

Context: staff can now refund an order from the orders list (screens 1-3).

---

## R1. Who can issue a refund?
Today every staff member can. Refunds above USD 100 are rare but costly.
- [ ] **Recommendation:** only managers, so a refund needs one extra approval.
- [ ] **Alternative:** any staff member, with an audit log entry.

**Write:**

---

## R2. What happens to the stock?
- [x] **Recommendation:** put the items back in stock automatically.
- [ ] **Alternative:** ask staff each time.

**Write:** Only for items that were not opened.
Check with the warehouse first.

---
```

Grammar (line based and tolerant):

- A decision block starts at a heading of level 2 to 4 whose text is a key, a dot and a title:
  `### R1. Who can issue a refund?`. The key is one to three letters, a number and an optional letter (`R1`,
  `C2b`); a key used twice in one file becomes `R1~2` for the second block. Other headings are plain text.
  A block ends at the next block heading, at a heading of the same or a higher level, at a line of `---`, or at
  the end of the file. A deeper heading inside a block is part of its context.
- An option is a line with a checkbox, `- [ ] text` or `- [x] text` (`*` bullets, indentation and no bullet also
  work). A leading `Recommendation:`, `Alternative:` or `Option X:` (or the Spanish `Recomendación`,
  `Alternativa`, `Opción`), or any short bold `**Label:**`, becomes the option's label. An indented line right after an option
  continues its text. Options are exclusive inside a block.
- The free answer is the first line of a block that starts with `Write:` (also `Notes:`, `Comment:`, `Escribe:`,
  `Notas:`, `Comentario:` in Spanish; bold and a bullet allowed). The answer is the text after the colon plus the following
  lines, up to the first blank line, a heading, a `---` line, a checkbox line, another `Write:`-style line or a
  code fence.
- Code fences (` ``` ` or `~~~`) are plain text, in the intro and inside blocks: a checkbox, a `Write:` line or a
  heading inside a fence is never read as one, and the fence's lines are never edited.
- Every other line of the block is context, shown above the options.
- The text above the first block is the intro; the viewer shows it as plain prose (quote markers, rules and
  backticks removed). Progress ("2/7") counts the blocks that can be answered (they have options or a
  `Write:` line).

The viewer is a careful editor: it changes only the characters inside one checkbox or the text after `Write:`;
the rest of the file is preserved byte for byte, including its newline style and a BOM. If the file changed on
disk while the reviewer was typing, the viewer reloads the block instead of overwriting.

Two things to know. Placeholder text left after `Write:` counts as an answer. A typed answer is saved without
its blank lines (a blank line would end it); a line that would read as a heading or `---` is saved with a
leading space that stays visible when it is read back; from the second line on, a line that looks like a
checkbox, a `Write:`-style field or a code fence gets one extra backslash, which the parser removes again, so
the answer reads back as typed.

**Decisions are short.** The reviewer decides in seconds, so every open decision fits these limits: the question
20 words, the context 40 (about two short sentences), each option 25 and the intro above the first decision 50. `check` reports `long-decision` as an
error and moving to `review` is refused until the open ones fit; answered decisions are history and never count.
When something is unclear the reviewer asks in the free answer box, and the agent answers with the reply status
`explained`.

## Pin comments

In comment mode (`c`) a click on a screen drops a numbered pin with a message. Pins belong to a viewport (desktop
or mobile), keep their position when the screen scrolls, and can be replied to, resolved with a note, reopened
or deleted. A comment, reply or answer cannot contain a lone surrogate character (the API answers 400). They
live in `comments.json` inside the artifact folder with ids `c1`, `c2`, ... that are never reused. The agent
answers with `artifacts_update` (reply and resolve) or `hermes artifacts resolve`.

## Versions

A version is an immutable copy of the artifact folder, kept under the plugin data dir (not inside the folder).
It is saved when the status moves into `review`, on every review verdict, on `hermes artifacts snapshot`, and
from the Info tab. Files unchanged since the previous version are hard-linked, so saving again costs no disk.
A version copies every regular file in the folder except symlinks and dot-directories (dotfiles are copied,
and are never served). Old versions open read-only in the viewer (`?version=N`). A folder above 200 MB is
refused (the message says to move heavy files out). `remove` without `--purge-versions` keeps the versions in
`versions/.removed-<id>-<timestamp>-<pid>`, so a later artifact with the same id starts empty.

## Kanban card link

An artifact can point at the Hermes kanban card that asked for it, stored as `{board, task_id}` (task ids are
unique per board only). Write a card as `BOARD:TASK`, for example `shop:t_ab12cd34`: the board is a lowercase
slug and the task id is `t_` plus hex digits, otherwise the command or tool refuses it. Link it with
`--card BOARD:TASK` on `add` or `new`, or later with `hermes artifacts link <id> BOARD:TASK`, which also posts a
comment with the viewer link on the card. Inside a kanban worker (`HERMES_KANBAN_BOARD` and `HERMES_KANBAN_TASK`
are set and well formed) the card is linked automatically. When the reviewer sends the answers, a Markdown summary goes to that card as a comment (see
"Sending the answers"). A hand-written `artifact.json` whose card has characters outside letters, digits, `_`,
`.` and `-` keeps its verdict but gets no comment, and the viewer says so.

**Inside a kanban worker or a delegated agent.** Hermes fences kanban writes from processes an agent started:
they can only touch their own card. The plugin never removes that fence. When the viewer (or `link`) was
started from such a process, it does not try the write: the submission records `card_by_agent: true`, `wait`
and `artifacts_feedback` say "Your card BOARD:TASK was not updated (Hermes fences the viewer). Post the summary
above with kanban_comment(task_id=TASK)", `link` prints the comment body for the agent to post (and exits 0),
and the viewer tells the reviewer that the agent posts it on its card.

## Sending the answers

The panel ends in two buttons, like a design chat: send changes and get a new version back, or approve what you
see. Decisions notify nobody while the reviewer works (pins reach an agent running `watch` at once):
**one press = one submission = one notice**.

| Button | Outcome | What the agent does |
|---|---|---|
| Send my changes | `revise` | apply the answers and comments, build a new version, share the URL again; nothing is approved |
| Approved: go ahead | `approved` | the design is final as seen; carry on with what comes next (for example, build it) |

Approving always means the reviewer saw the final design, so there is no «apply unseen changes and move on» button.
With open comments the viewer warns that approving does not apply them. The older `proceed` outcome is still
accepted by the API and CLI (and read in old reviews), but the viewer no longer offers it.

Unanswered decisions only show a warning on the buttons ("2 missing"); the reviewer can still send. When all are
answered the viewer suggests sending. Old verdicts keep working: `changes` reads as `revise` in `feedback`, in
`artifact.json` and in the API (`POST /review` accepts both).

The submission carries the outcome, the note, every decision (chosen option or written text), the open comments,
the version and the URL. It is always written to an inbox, `<data dir>/inbox/<artifact id>/`, which needs no kanban:

```bash
hermes artifacts open                      # 1. pass the URL to the user (no browser is opened)
hermes artifacts wait refund-flow &        # 2. in the background: blocks until the next submission
                                           # 3. when it prints, act on the outcome (table above)
```

`wait <id> [--timeout N] [--json]` prints the oldest submission nobody has read (and marks it read), or blocks until
one arrives; exit code `3` on timeout. It works for any agent that can run a command (Claude Code, Codex, Hermes
without kanban).

On top of the inbox, `hermes artifacts config notify auto|kanban|command|off` (default `auto`) picks the delivery:

- `auto`: a comment on the linked card (when the `hermes` command exists and a card is linked), plus
  `notify_command` when it is set. It never creates a card. With no card and no command, only the inbox and
  `wait`; the viewer says "Sent; your agent receives it with `hermes artifacts wait`".
- `kanban`: comment on the linked card; with no linked card, **create** a card assigned to whoever made the
  artifact (`created_by.profile`, else `default`) on the project's board, with the summary and URL. If that
  board does not exist, the card goes on the `default` board. This is opt-in because an assigned card makes the
  kanban dispatcher start an agent run. The project's board is what `board_command` prints for the artifact's
  repository root (see [Settings](reference.md#settings)), else the artifact's `project` field.
- `command`: run `notify_command` (a command line, split like a shell would but run without one) with the
  submission JSON on stdin. Exit 0 counts as delivered; exit `75` means "nobody to tell right now" (e.g. no
  live session to wake): not an error, the viewer shows a neutral "it is saved" note and the agent reads the
  review later with `feedback` or `wait`. Any other exit code is shown as a failed delivery (still saved).

The submission JSON also says whether an agent is listening and where the agent that handed the artifact over
runs, so a command can wake that same session when nobody is waiting:

- `waiting`: how many `wait` commands were listening when the review was sent (0 = nobody).
- `handoff`: recorded by the last `status review`, or `null`. It has `cwd` and `env`, the session ids found in
  that process: `CLAUDE_CODE_SESSION_ID`, `HERMES_SESSION_ID`, `HERDR_PANE_ID` and `TMUX_PANE`. For example, a
  command can send a turn to that Hermes session, type a prompt into that terminal pane (tmux, Herdr) or resume
  that session headless. The plugin only records these ids and never uses them; what to do with them is up to
  your command. [`docs/examples/notify-wake.py`](examples/notify-wake.py) is an example that sends a turn to the
  recorded Hermes session through the local gateway (`session.resume` + `prompt.submit`), so the agent wakes in
  that same chat, and exits `75` when nobody can be reached.
- `event`: `"comments"` on a pin-comments record (below), `"stalled"` on a stalled-round notice (see
  [Stalled rounds](#stalled-rounds)); absent on a verdict.
- `off`: inbox only.

**Pin comments without a verdict.** A pin left in the viewer without pressing a final button also reaches the
agent: after `pin_notify_seconds` (default 60, `0` = off) without a new pin, the viewer delivers one record with
`event: "comments"`, the open pins it has not announced yet (`open_comments`) and a Markdown `summary`, through
the same delivery as a verdict (a comment on the linked card, plus `notify_command`). Several pins in a burst are
one message. Pins an agent's `watch` already read, and resolved ones, are skipped. It is not saved in the inbox
(`wait` is for verdicts; the agent reads pins with `watch --include-existing`), and `notify kanban` never creates a
card for pins. A failing delivery is only logged: the pins stay in `comments.json`.

`hermes artifacts pending` lists reviews no agent has read yet, and stalled rounds (below). A process fenced by
Hermes (above) writes no kanban comment and creates no card; the agent posts it.

### Stalled rounds

A verdict (`revise`, `approved`, or the older `proceed`) expects the agent to come back with a new version: a
snapshot, or `status review` (which saves one). When neither follows within `stale_after_minutes` (default 30)
of the press, or `stale_after_read_minutes` (default 90, also counted from the press) once an agent has read the
feedback (`feedback`, `artifacts_feedback`, `wait` or `watch`), the round is *stalled*:

- A running viewer checks every minute and sends **one** notice per round through the same delivery as a
  verdict (a comment on the linked card, plus `notify_command`; `notify kanban` never creates a card for it).
  The record has `event: "stalled"`, the outcome, `since`, `minutes`, `read`, the version, `counts` (open
  comments, written answers without a reply, versions), the URLs, `kanban`, `handoff` and a short `summary`:
  ids, counts and links only, never the reviewer's note, answers or comments. It is not saved in the inbox.
- Nothing runs in the background for it when the viewer is not running; `hermes artifacts pending` and
  `feedback` (CLI and `artifacts_feedback`, field `stall`) show it either way.
- `hermes artifacts ack <id>` (or `artifacts_update` with `ack: true`) silences it for the current round, for
  example after an `approved` that needs no new version. The next verdict starts a new round.
- `0` turns a limit off. The state lives in `<data dir>/inbox/<id>/stall.json`.

The viewer's request is answered as soon as the submission is saved; the delivery runs in the background and its
result (or its error) appears in the viewer afterwards ("Telling your agent…" then the outcome). A delivery that fails
never loses the submission (it stays in the inbox). A submission that `wait` has already returned is never handed out again.

## Rounds, replies and what changed

Pressing **«Send my changes»** (`revise`) closes the decision *round*:

- The decisions answered so far leave the Decisions tab for good (it is a list of pending questions, not a history):
  only the open ones are asked, plus a written answer still waiting for the agent's reply. With nothing left it says
  «Nothing to decide in this round». The counters (tab, gallery, «n unanswered» warning) count open decisions only.
  The rounds live in the manifest (`rounds`, `decision_replies`); `revise` and `proceed` close the round, `approved`
  does not. What was resolved is documented in two places: a **«Resueltas» / «Resolved»** section («Resueltas» is the Spanish heading, used in
  `decisiones.md`) at the end of
  `decisions.md` (question, answer, what was done; generated and rewritten by the plugin, marked with
  `<!-- artifacts:resolved -->`; a hand-written section with that name is never touched) and, per version, «What
  changed in vN» / Info → Versions («Decisions resolved in this version»).
- Every written answer (**Write**) of the closed round needs a reply from the agent, shown under it in the viewer:
  `hermes artifacts reply-decision <id> <KEY> --status done|not_done|no_fit|explained -m "<what changed, or why not>"
  [--screen 3-settings.html ...]` (tool: `artifacts_update` with `decision_replies`). `no_fit` = «does not fit this
  round», the explicit answer when the text asks for a screen that is not built. `explained` = the answer was a
  doubt («I don't get it»): the reply explains it and the decision comes back as a new, clearer block. Moving the artifact back to `review`
  is refused while a written answer has no reply, so a change is never silent. The submission summary and
  `feedback` list the keys that still need one.
- The version saved when it goes back to `review` records `changes`: screens new, changed or removed since the
  previous version (byte comparison of the `.html` files) with the decisions whose reply listed them (`--screen`),
  plus the replies. The viewer shows «What changed in vN» at the top of the Decisions tab and tags those screens on
  the canvas («Changed», «New in this version»).

## Project templates

A template is, per project, a folder of frozen copies of the real product screens: the page as rendered in a
browser, scripts and inline event handlers removed, stylesheets, images and fonts downloaded next to it, links
turned into inert `href="#"` (the original goes into `data-href`), plus a `NOTES.md` where the product's UI
rules (tokens, components, do and don't) are written down for agents. New artifacts are scaffolded from copies
of those screens.

Why they exist: a mockup that only imitates the product (similar colors, invented components) confuses the
people reviewing it, because they cannot tell what is real UI and what is proposed. A mockup built on a frozen
copy of the real screen looks identical to the software, so the only visible difference is what is new, and that
is marked with `data-new`. One template per project.

Capture works two ways:

- `--url URL`: headless Chrome renders the page, then the rendered DOM is frozen. Use this for pages that
  load without a login (run the product locally with test data). Before rendering, one plain request without
  cookies checks the address: an HTTP error stops the capture (403 and 429 only warn, since a real browser may
  pass), and a redirect (for example to a login page) is reported as a warning and the final address becomes
  the screen's `source`.
- `--html FILE --base-url URL`: you saved the rendered HTML yourself and `--base-url` is the page's original
  URL, used to resolve and download its assets (without cookies). The file is decoded with its BOM or
  `<meta charset>`. This is the way to capture pages behind a login: save the rendered page from a browser
  where you are signed in (or with your own script), then capture the file. The plugin never opens or reads
  a browser profile.

`hermes artifacts check <id>` warns when a screen was not built from a template screen (`not-frozen`), when
the project has a template the artifact does not use (`no-template`), and when a screen uses a color or font
family the template never uses (`off-template-color`, `off-template-font`; `data-new` elements included, an
`off_template` reason in `artifact.json` silences it; see [check](reference.md#cli-reference)).

### Stale templates

A frozen screen is only as good as the day it was captured: if the product changes the screen afterwards, a
mockup built on the old copy shows UI that no longer exists. So a template records where its screens come from:

- `template init <project> --repo <checkout> [--branch develop] [--ui-paths app,components]` stores the
  product's git checkout, its integration branch (default: the first of develop, dev, main, master on origin)
  and the pathspecs whose commits change the UI (default: any commit).
- `template capture` stores, per screen, `provenance: {repo, commit, branch, dirty, via}`: the commit of the
  checkout whose process listens on the captured localhost port (`via: server`; the first such capture also
  sets the template's repo), else HEAD of `--repo` or the template repo (`repo`), else for a remote dev URL
  the tip of `origin/<branch>` (`branch-tip`); `--commit <sha>` overrides it (`manual`). `--paths` narrows a
  screen to the code behind it.
- `template check <project> [screen...]` fetches the branch and runs `git log <captured>..origin/<branch> --
  <paths>` per screen: `fresh`, `stale` (with the commits) or `unknown` (no recorded commit, repo or branch;
  treat it as stale). Exit code 0 only when everything is fresh.
- `new` runs the same check on the screens it copies when the template has a repo, and refuses stale or
  unknown ones unless `--allow-stale "<why>"`; the result is kept in artifact.json (`template.freshness`) and
  `check` warns `template-stale` on artifacts built from them.
