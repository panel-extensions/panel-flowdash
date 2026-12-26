# Working on panel-flowdash

- Use `pn.ui.X` or `from panel.ui import X` for layouts, widgets and panes. Never import `panel_material_ui` directly; where `panel.ui` has no equivalent, say why next to the import.
- The component bundles in `src/panel_flowdash/dist/` are built, never committed. `pixi run compile` rebuilds the ones whose source changed (see CONTRIBUTING.md).
- Run unit tests with `pixi run test` (pass test paths to narrow it down). For UI changes, add a Playwright test and run `pixi run -e test-ui test-ui`.
- Tests check behaviour, not timing: no wall-clock thresholds or sleeps, since CI also runs on free-threaded Python (`test-314t`).
- Run `pixi run -e lint pre-commit run --files <changed files>` before committing.
