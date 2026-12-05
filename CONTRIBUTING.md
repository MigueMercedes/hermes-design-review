# Contributing

Thanks for helping. This is a small plugin maintained in spare time, so short, focused pull requests with
tests are the ones that get merged.

## Ground rules

- **Standard library only.** The Python code imports nothing outside the standard library (`fastapi` is used
  only when Hermes itself provides it, for the Design page backend). Do not add runtime dependencies.
- **No build step.** The viewer (`web/`) and the Design page (`desktop/plugin.js`) are plain JavaScript
  served as they are. No bundler, no transpiler, no `node_modules` in the repo.
- **Local only.** No accounts, no telemetry, no network calls the user did not ask for. Anything new the
  plugin runs, reads or writes goes into the README section "Security and disclosure" in the same change.
- **Public Hermes surfaces only.** Extend Hermes through `ctx.register_*`, the dashboard `plugin_api.py`
  and the Desktop plugin SDK. Never patch Hermes code or disable its guards.

## Running the tests

```bash
python3 -m unittest discover -s tests -t .
# the same run CI does (also fails on unclosed files):
python3 -W error::ResourceWarning -m unittest discover -s tests -t .
```

The suite takes about a minute. It uses ports 18700 to 18799, fake `hermes` and `tailscale` binaries and an
isolated data dir and `HERMES_HOME`, so it never touches your real install. Tests that need Chrome,
`pdfinfo` or `fastapi` skip when those are missing. CI runs it on Python 3.11 to 3.14.

JavaScript checks:

```bash
for f in web/*.js dashboard/dist/*.js; do node --check "$f"; done
node --input-type=module --check < desktop/plugin.js
npx --yes prettier@3.3.3 --check "web/*.js" "desktop/*.js" "dashboard/dist/*.js"
# fix formatting with --write instead of --check
```

Before a release, sweep the tree for personal data (home paths, e-mail addresses, chat ids, tokens). Put
any private words of your own (names, clients, project names) in `ARTIFACTS_SWEEP_TOKENS`, comma separated,
in your environment, never in the repository:

```bash
python3 scripts/check_identifiers.py      # exit 1 on a match; the test suite runs the generic list
```

Validate the plugin the way the Hermes catalog does:

```bash
HERMES_HOME="$(mktemp -d)" hermes plugins validate .
```

`--install-deps` (`hermes plugins validate . --install-deps`) installs into the venv of the `hermes` you run,
whatever `HERMES_HOME` says: use it only in a disposable venv or in CI, which runs it on every push.

To try the viewer without Hermes: `python3 serve.py --data-dir "$(mktemp -d)" --port 18790`. The demo mockup
in `docs/demo/refund-flow/` and the test mockups in `tests/fixtures/` are good material for manual checks.

The README and catalog screenshots in `docs/img/` come from the demo. Regenerate them after a visible change
(Playwright is a development tool only, never a plugin dependency):

```bash
# either use an installed Chrome/Chromium:
uv run --no-project --with playwright==1.65.3 python scripts/screenshots.py --chrome "$(command -v google-chrome || command -v chromium)"
# or download Playwright's Chromium once, then run without --chrome:
uv run --no-project --with playwright==1.65.3 playwright install chromium
uv run --no-project --with playwright==1.65.3 python scripts/screenshots.py
```

`design-page.png` and `design-page-detail.png` need a Hermes Webapp with the plugin enabled and are taken by
hand.

## Translations

User-facing text exists in English and Spanish. Add or change a string in every place it lives:

- `web/i18n.js`: the viewer.
- `desktop/plugin.js`: the Design page (the `MESSAGES` table near the top).
- `artifacts_core/i18n.py`: text written by the Python side (CLI output, summaries, files).

English is the fallback. `maquetas` and `decisiones.md` are the Spanish forms of `mockups` and
`decisions.md`; both are recognised.

## Pull requests

- One topic per pull request, with a test that fails without the change.
- Fill in the template's checklist; CI must be green.
- Add a line under "Unreleased" in `CHANGELOG.md` for anything a user would notice.

## Release flow (maintainers)

1. Move the "Unreleased" entries in `CHANGELOG.md` under a new `## [X.Y.Z]` heading.
2. Bump the version in `plugin.yaml`, `__init__.py` (`__version__`), `artifacts_core/server.py`
   (`VERSION`) and `dashboard/manifest.json`. `tests/test_release.py` fails when they disagree or when the
   changelog has no heading for the version.
3. If the UI changed, regenerate the screenshots (above).
4. Merge to `main` with CI green, then tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
5. Open a pull request on the Hermes repository that changes only `sha` (the tagged commit) and `version`
   in `plugin-catalog/<name>.yaml`. Run `hermes plugins validate . --install-deps` from Hermes `main` on a
   clean clone at that commit first, in a disposable venv or CI (locally use
   `HERMES_HOME="$(mktemp -d)" hermes plugins validate .`).
