# Contributing

Contributions are welcome! Please fork the repository, create a feature
branch, and open a pull request.

## Release notes

`docs/releases.md` holds the release notes, newest release first. A change
that asks something of people upgrading (a raised dependency floor, a
renamed or removed name, changed behaviour, a store or file migration)
also gets a line in an **Upgrading** section, saying what to do:

- Each release has a `## <version>` heading, e.g. `## 0.1.0` or
  `## 0.2.0 (unreleased)`. Its upgrading notes sit under a heading that
  starts with "Upgrading": `### Upgrading from <version>` for everything
  needed when coming from an earlier release, or `### Upgrading: <topic>`
  for one larger change.
- Each pre-release adds an `### Upgrading to <version>` section, e.g.
  `### Upgrading to 0.1.0rc37`, under `## 0.1.0 pre-releases`, newest
  first, with what an upgrade from the previous pre-release needs. Leave it
  out when there is nothing to do.
- Upgrading notes are written for the person upgrading: what changed, who it
  affects and what to do, not how it was implemented.

`scripts/generate_upgrade_guide.py` collects these sections into the
[upgrade guide](docs/how-to/upgrade.md), and `tests/test_upgrade_guide.py`
fails until the page is regenerated:

```bash
python scripts/generate_upgrade_guide.py
```
