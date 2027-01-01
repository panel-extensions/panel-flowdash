# Upgrade Policy

panel-flowdash is before 1.0. This page says what an upgrade may change in
that time, how long a deprecated name keeps working and what stays stable
regardless: the data you have stored. The changes of each release are in
the [Release Notes](../releases.md).

---

## Before 1.0

- A **patch release** (0.1.x) fixes bugs and adds features. It removes
  nothing: a name or route it replaces keeps working with a warning.
- A **minor release** (0.2.0, 0.3.0, ...) may remove what earlier releases
  deprecated and change behaviour, and its release notes list what to do.
- **Pre-releases** (`rc`, `a`, `b`) carry no promise between each other;
  a new name may still change before the release that ships it.
- Every release states the lowest versions of Panel, panel-material-ui,
  panel-agents and its other dependencies it needs in its package
  metadata, and raises them when it relies on a fix or feature of a newer
  one.

## Deprecations

A deprecated name or path keeps working until the release named in
`panel_flowdash._deprecated.REMOVAL_VERSION`, currently **0.2.0**, and warns
once per process, naming its replacement:

- Python names (classes, functions, methods, keyword arguments and
  attributes) warn with a `DeprecationWarning`, which test suites see.
- Routes, app settings and files, which deployments rather than code depend
  on, warn with a `FutureWarning`, which the server prints.

A test suite asserting on these warnings can call
`panel_flowdash._deprecated.reset_warnings()` before each test. The list of
everything deprecated now, with its replacement, is in
[Deprecations](../releases.md#deprecations).

## Stored data

What you have stored is not deprecated, and no release removes the ability
to read it.

| Format | Version this release writes | Reads |
|---|---|---|
| The stored asset model (`AssetModel.version`, in `assets.db` and JSON folders) | 4 (`panel_flowdash.asset_store.MODEL_VERSION`) | Every earlier version, including 0.1.0rc2's version 3; development builds that wrote 5 read as 4 |
| The dashboard YAML format (`flowdash: 1` at the top of a file) | 1 (`panel_flowdash.agent.yaml_format.FORMAT_VERSION`) | 1, and the 2 to 4 that pre-releases wrote, as 1 |
| A dashboard's stored edit history | 1 (`panel_flowdash.history.FORMAT_VERSION`) | 1 |
| `.flowdash/usage.json` and `.flowdash/audit.jsonl` | Unversioned; new keys and fields are added, none renamed without reading the old one | Every earlier file |

The promises behind this table:

- **Formats change only in a release.** Changes made between releases go
  into the version being developed and never bump it; a version number
  means the same thing in every build that writes it.
- **New fields are optional.** A feature that stores more adds a field with
  a default, so older data loads unchanged and a format bump is kept for
  changes older readers would misread.
- **Older data is migrated in place when it is opened**, with no warning.
  For example the SQLite store renamed its `dashboards` tables to `assets`
  in one transaction. Once migrated, a database cannot be opened by an
  earlier release, so back it up before upgrading if you may roll back.
- **Newer data is refused, not misread.** A YAML file from a newer FlowDash
  is refused with a message saying so, and an edit history in a newer
  format is not shown and not added to, rather than overwritten. An asset
  whose model version is newer than this release writes opens if it
  decodes, but any write that stores the model again (saving, Save As,
  replacing it from an archive, copying it with `flowdash store migrate`)
  is refused, so those writes never drop the fields this release does not
  know. The SQLite and SQL stores keep the title, sharing and owner in
  their own columns, so renaming, sharing and reassigning such an asset
  still work there; the JSON folder and object stores refuse them too.
- **The next versions start above what pre-releases used**: a new asset
  model version will be 6 or above, and a new YAML format version 5 or
  above.

The project file, `flowdash.yaml`, has no version. A section a release
does not know is ignored with a warning rather than refused, so a project
file written by a newer release still loads
(`panel_flowdash.project.Project`).

## Upgrading safely

1. Read the release notes' **Upgrading** and **Deprecations** sections for
   every release you skip. The [upgrade guide](../how-to/upgrade.md)
   collects the Upgrading sections of every release in one page.
2. Back up `assets.db` with SQLite's online backup, plus `flowdash.yaml`
   and `.flowdash/` (see [Storage](../concepts/storage.md#backups)).
3. Run your test suite with warnings shown (`python -W default`), and fix
   every `DeprecationWarning` and `FutureWarning` from `panel_flowdash`
   before moving to the release that removes them.
4. Restart every process: the models, limits and theme are read once per
   process.
