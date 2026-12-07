# Storage

FlowDash keeps what people make in an **asset store**, and what the
deployment needs in a handful of files in the project directory. Everything
else, live sessions, running requests and caches, lives in the server
process and is gone when it stops. Knowing which is which tells you what to
back up and how far one project can scale.

---

## What lives where

| What | Where |
|---|---|
| Dashboards, reports, chats and their edit history | The asset store: `assets.db` (SQLite) by default |
| Comments | The asset store, beside each asset, never inside it: an `asset_comments` table, or a `.comments` folder with `JSONFolderAssetStore`; see [Comments](../how-to/comments.md#where-comments-are-kept) |
| Spend and usage | `.flowdash/usage.json` |
| The audit log | `.flowdash/audit.jsonl` |
| All three, with a database URL | A database server, e.g. PostgreSQL |
| Settings, permissions, models, MCP servers, admins | `flowdash.yaml`, the project file |
| Encrypted secrets | `flowdash.yaml`, decrypted with `FLOWDASH_SECRET_KEY` |
| Sessions, running agent requests, MCP connections, caches | Process memory |

See [What the processes share](../how-to/deploy-for-many-users.md#what-the-processes-share)
for the details of each.

## Asset stores

Every store implements `BaseAssetStore`, so the app never cares which one it
has:

- `AssetStore`, the default, keeps everything in one SQLite database.
- `JSONFolderAssetStore` writes one JSON file per dashboard, plus a
  `.history` folder, which suits dashboards kept in version control.
  `read_only=True` opens a folder without writing to it, for example a team
  folder checked out from version control.
- `MemoryAssetStore` keeps nothing, for notebooks and tests.
- `SQLAssetStore` keeps them in a database through SQLAlchemy, together
  with the usage ledger and the audit log, when the app is given a
  database URL.

Whatever the store, a save checks the asset's revision, so two sessions
saving the same dashboard never silently overwrite each other.

See [Persist Dashboards](../how-to/persist-dashboards.md).

## One host

Several server processes on one machine, forked by `--num-procs` or started
behind a sticky-session proxy, can share the project directory and its
SQLite store. Each process opens its own database connections, and
SQLite's write-ahead log lets them read while one writes. The ledger is
updated and the audit log appended to under a file lock, so a spend limit
counts every process's requests and every log line stays whole. Some
project file sections, notably the models, limits and theme,
are read once per process, so restart the processes after changing them.

## Several hosts

SQLite and the ledger's file lock rely on one machine's file system: never
put `assets.db`, `usage.json` or `audit.jsonl` on a network share or share
them between machines. Give every host the same database URL instead
(`FLOWDASH_DATABASE_URL`, the project file's `database` section or
`FlowDashApp(database_url=...)`), and the assets, the usage ledger and the
audit log all live in that database, e.g. PostgreSQL or MySQL, through
SQLAlchemy (the `sql` extra). A save still checks the asset's revision,
spend is added in the database so a limit counts every host's requests, and
each audit entry is one row. `flowdash store migrate` copies an existing
project's files into it.

See [Deploy for Many Users](../how-to/deploy-for-many-users.md#what-the-processes-share).

## Backups

The SQLite store keeps recent writes in `assets.db-wal` beside `assets.db`
until it folds them in, so copying `assets.db` alone while the server runs
can miss them. Use SQLite's online backup, which is safe while processes
write:

```bash
sqlite3 my_project/assets.db ".backup 'backups/assets.db'"
```

`.flowdash/usage.json` is replaced whole on each write and
`.flowdash/audit.jsonl` only grows, so copying either at any time gives a
consistent copy. With a database server, back it up with its own tools,
e.g. `pg_dump`; FlowDash's tables are the ones named with its prefix.

Keep `flowdash.yaml` in version control, and keep the key that encrypts its
secrets (`FLOWDASH_SECRET_KEY`, or the server account's OS keyring without
it) wherever you keep other secrets: without it, the encrypted values in the
project file can't be read.

To copy a project to another environment rather than back it up, export it
as one archive without its secrets, see
[Promote a Project from Dev to Prod](../how-to/promote-a-project.md).
