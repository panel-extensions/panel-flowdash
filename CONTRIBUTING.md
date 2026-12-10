# Contributing

Contributions are welcome! Please fork the repository, create a feature
branch, and open a pull request.

## Release notes

`docs/releases.md` holds the release notes, newest release first. A change
that asks something of people upgrading (a raised dependency floor, a
renamed or removed name, changed behaviour, a store or file migration)
also gets a line saying what to do in an **Upgrading** section, a section
whose heading starts with "Upgrading":

- Each release has a `## <version>` heading, e.g. `## 0.1.0` or
  `## 0.2.0 (unreleased)`. Its upgrading notes sit under
  `### Upgrading from <version>`, everything needed when coming from an
  earlier release, or `### Upgrading: <topic>` for one larger change.
- In a pull request, add your line to the Upgrading list of the release
  being prepared, e.g. "Upgrading from 0.1.0rc13" under `## 0.1.0`. Don't
  add a pre-release section for it.
- Whoever cuts a pre-release adds its `### Upgrading to <version>` section,
  e.g. `### Upgrading to 0.1.0rc37`, at the top of `## <version>
  pre-releases` (create that heading for a new release), with the Upgrading
  lines added since the previous tag and any dependency floor the release
  raises. Leave it out when there is nothing to do. The same change is then
  described twice: once in the release's list, once for the pre-release.
- Upgrading notes are written for the person upgrading: what changed, who it
  affects and what to do, not how it was implemented.

`scripts/generate_upgrade_guide.py` collects these sections into the
[upgrade guide](docs/how-to/upgrade.md), which is committed, and
`tests/test_upgrade_guide.py` fails until the page is regenerated. Run it
after changing an Upgrading section, and again instead of resolving a merge
conflict in `docs/how-to/upgrade.md` by hand:

```bash
python scripts/generate_upgrade_guide.py
```
