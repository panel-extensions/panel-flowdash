# Contributing

Contributions are welcome! Please fork the repository, create a feature
branch, and open a pull request.

## Component bundles

The compiled components' bundles (`src/panel_flowdash/dist/`) are
not in git: installing or building the package compiles them with esbuild
and npm (`hatch_build.py`). After editing a component's `.jsx` or `.js`
source, recompile the bundles whose source changed with:

```bash
pixi run compile
```

The `test` and `test-ui` tasks run it first. `pytest --ui` stops when a bundle
is missing, but you can run unit tests that don't use bundles without compiling.
`pixi install`, or `pip install -e .` with esbuild and npm
on the PATH, sets the bundles up. A clone from before the bundles left git
loses them on its next pull, so run `pixi run compile` (or reinstall) once
after that.

Register new stylesheets in `src/panel_flowdash/css.json`. The compiler nests
rules under a host class so widgets sharing a bundle only pick up their own
styles. Use `**sheet_params("name", css_classes=[...])` on ordinary widgets
or pass `AssetSheet("name")` to a component with `AssetStylesheets`. Both
attach the class and load the bundle. Reserve `unscoped` for selectors that
already identify their target. A single-source bundle, such as document
tokens or a Bokeh toolbar sheet, needs no host class.

`css/tokens.css` is generated: change the tokens in `ui/tokens.py` and
`pixi run compile` rewrites the stylesheet from them.

An sdist ships the bundles, so building from it needs no esbuild or npm, and
`PANEL_FLOWDASH_SKIP_COMPILE=1` skips the compile step there, e.g. in a conda
recipe; a build that would package no bundles fails instead.

## Extended unit tests

Pass `--benchmarks` to pytest to run the benchmark scenarios in
`tests/test_benchmarks.py`. The checks for the regression thresholds run by default.
Set `FLOWDASH_ALL_SEEDS=1` to run all 12 layout and 20 history seeds instead of
three and five. The weekly CI run enables both options.

## CI on pull requests

The organization runs at most 20 CI jobs at once, five of them on macOS, so a
PR push starts only part of the matrix. Draft PRs test on Linux; ready PRs on
Linux and Windows. macOS runs on main, in the weekly run, in the merge queue's
batch PRs and on PRs labelled `full-ci` (add the label, then push or close and
reopen the PR). Benchmarks and Build only run on PRs that change their inputs.

## Docs screenshots

The examples gallery in the docs shows a thumbnail of each project in
`examples/`. After an example changes how it looks, take its thumbnail again
with `pixi run -e test-ui docs-thumbnails <example>`, which serves it with
`flowdash serve` and screenshots it; without arguments it takes all of them.

The README and the docs landing page use the light and dark screenshots in
`docs/assets/images/landing/`, taken at twice the pixel density from the
Energy Transition Tracker example. After the example or the UI changes how
they look, take them again with `pixi run -e test-ui docs-landing [shot ...]`.
It serves a copy of the example, the admin shot from a second server behind
basic auth, and crops each shot as `CROPS` in `scripts/landing_screenshots.py`
says. The `ask` and `assistant` shots (the latter also writes `trace`) send real
requests to the example's model, so they need `OPENROUTER_API_KEY` and the `openai` package in the environment, and
are skipped without the key, without `openai` or with `--no-ask`.

The README links the images by commit, so it renders on PyPI too. Put new
images in a commit of their own and point the README's links at it. Branch
commits stay reachable only through the pull request after a squash merge,
so repoint the links at a commit on `main` once the images have merged.

## Release notes

`docs/releases.md` holds the release notes, newest release first. They are
written from the merged pull requests when a release or pre-release is cut,
so don't edit `docs/releases.md` in a pull request: per-PR entries make every
other open pull request conflict with `main`. Describe the user-facing change
in the pull request's description instead.

A change that asks something of people upgrading (a raised dependency floor,
a renamed or removed name, changed behaviour, a store or file migration)
says what to do under an `### Upgrading` heading in its pull request's
description. Write it for the person upgrading: what changed, who it
affects and what to do, not how it was implemented.

Whoever cuts a release collects those notes into the release notes'
**Upgrading** sections, sections whose heading starts with "Upgrading":

- Each release has a `## <version>` heading, e.g. `## 0.1.0` or
  `## 0.2.0 (unreleased)`. Its upgrading notes sit under
  `### Upgrading from <version>`, everything needed when coming from an
  earlier release, or `### Upgrading: <topic>` for one larger change.
- A pre-release gets an `### Upgrading to <version>` section, e.g.
  `### Upgrading to 0.1.0rc37`, at the top of `## <version> pre-releases`
  (create that heading for a new release), with the Upgrading notes of the
  pull requests merged since the previous tag and any dependency floor the
  pre-release raises. Leave it out when there is nothing to do. The same
  notes also go into the Upgrading list of the release being prepared, e.g.
  "Upgrading from 0.1.0rc13" under `## 0.1.0`.

`scripts/generate_upgrade_guide.py` collects these sections into the upgrade
guide, `docs/how-to/upgrade.md`. The page is generated when the docs build
(`pixi run -e docs docs-build` runs it first) and is not committed. To
preview it:

```bash
python scripts/generate_upgrade_guide.py
```
