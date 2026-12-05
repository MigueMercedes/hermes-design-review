## What and why

<!-- One or two sentences: what this changes and the problem it solves. Link the issue if there is one. -->

## How it was tested

<!-- Commands you ran and what you checked by hand in the viewer or the Design page. -->

## Checklist

- [ ] `python3 -m unittest discover -s tests -t .` passes
- [ ] `hermes plugins validate . --install-deps` passes
- [ ] JavaScript passes `node --check` and `npx prettier@3.3.3 --check "web/*.js" "desktop/*.js" "dashboard/dist/*.js"`
- [ ] No new runtime dependencies and no build step (standard library and plain JavaScript only)
- [ ] User-facing strings go through i18n (English and Spanish)
- [ ] README "Security and disclosure" still matches what the plugin runs, reads and writes
- [ ] `CHANGELOG.md` has an entry under "Unreleased"
