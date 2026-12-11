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

The `test` and `test-ui` tasks run it first, and the tests stop at once when
a bundle is missing.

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
