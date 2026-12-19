# Working on panel-flowdash

- Use `pn.ui` for every Panel component, including layouts, widgets and panes. If `panel.ui` lacks a type, explain why at the classic `panel.*` import and add it to the allowlist in `tests/test_imports.py`. Ruff `TID251` bans direct `panel_material_ui` imports.
- The build hook compiles JavaScript bundles, so never commit `*.bundle.js`. Run `pixi run compile` after editing component sources.
- Run unit tests with `pixi run -e test-314 pytest tests --ignore=tests/ui`. Pass a test file or node ID to narrow the run.
- For UI changes, add or update Playwright coverage and run `pixi run -e test-ui pytest tests/ui --ui --browser chromium`. Exercise the app through the browser and wait for visible state.
- Run `pre-commit run --files <changed files>` before pushing.
- Write concise PR descriptions in the first person singular. Describe the problem, the net change against the base branch and how you tested it. Omit development history.
