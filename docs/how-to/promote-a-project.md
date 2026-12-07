# Promote a Project from Dev to Prod

A FlowDash project lives in two places: its settings in `flowdash.yaml` and
the dashboards people make in the asset store (see [Storage](../concepts/storage.md)).
To move a project from one environment to another, say from a dev server
where dashboards are built to the prod server people use, export it as one
archive and import that archive on the other side. The import shows what it
would change first and changes nothing until you confirm.

---

## 1. Export the project

On the command line, from the dev project's directory or naming it:

```bash
flowdash project export my_project -o fleet-dev.zip
# Wrote fleet-dev.zip: 5 sections, 12 assets, 1 file; 1 secret left out.
```

The archive holds:

| What | Where in the archive |
|---|---|
| The project file's sections: general settings, theme, AI models and limits, permissions, components, MCP servers and any extension's | `flowdash.yaml` |
| The logo and favicon the theme names, when they are files in the project directory | `files/` |
| Every dashboard and report, with its owner, sharing and history of turns | `assets/<id>.json` |
| What it holds, the FlowDash version, stored model version and project file version that wrote it, the secrets left out and the data sources the dashboards use | `manifest.json` |

The command reads the assets from wherever `flowdash serve` keeps them: the
database named by `$FLOWDASH_DATABASE_URL` or the project file's `database`
section, else `assets.db` in the project directory (see
[Storage](../concepts/storage.md)). An import writes to the target's the
same way.

Chats are private to the person who had them, so they are only exported
with `--chats`. Each asset's edit history comes with `--history`.

In the app, Admin › Export and import does the same: tick Include chats or
Include edit history and click Export project to download the archive.

## 2. Secrets stay behind

An archive never holds a secret, so it is safe to attach to a ticket or keep
in version control:

- A key stored encrypted from the admin view, such as a model provider's
  `api_key` or an MCP server's `token`, is left out, and its place is listed
  in the manifest's `secrets_removed`.
- Any other text under a credential-like key (`password`, `token`,
  `api_key`, `Authorization`, ...) or that holds a credential is left out
  the same way: a URL with a password or a `key=` parameter, a bearer
  token, a private key, a key of a well-known shape (`sk-...`, `ghp_...`,
  `xoxb-...`), or the value of one of the server's secret environment
  variables wherever it appears.
- A `${VARIABLE}` reference is kept: it names a variable rather than holding
  its value. The manifest lists the variables the project refers to under
  `variables`, so you know which to set on the prod server.
- Data sources connected in Admin › Sources are listed by name, kind and
  location only. Their credentials stay with the source registry.

## 3. Look at what the import would change

Run the import with `--dry-run` on the prod server:

```bash
flowdash project import fleet-dev.zip /srv/fleet --dry-run
```

```text
KIND       NAME                            STATUS     ACTION
section    General                         unchanged  none
access     Admins                          changed    skip
section    Theme                           changed    skip
section    AI                              changed    skip
source     dev_warehouse                   missing    connect it
dashboard  Fleet overview                  changed    skip
dashboard  Turbine health                  conflict   skip
report     Weekly summary                  added      add

1 unchanged, 4 changed, 1 missing, 1 conflict, 1 added.
Dry run: nothing was changed.
```

Assets are matched by id first: an asset the prod project has under the same
id is `unchanged` or `changed`. An asset with a new id but the kind and title
of one prod already has is `unchanged` if its content is the same, and a
`conflict` if not. Anything else is `added`.

In Admin › Export and import, choose the archive under Import: the table
shows the same rows, with a summary of who exported it and when.

## 4. Choose what happens to conflicts

`--on-conflict` (or the buttons above the table) decides what happens to a
`changed` or `conflict` item:

| Policy | Asset | Settings section |
|---|---|---|
| `skip` (the default) | Keeps prod's | Keeps prod's |
| `overwrite` | Replaces prod's, under prod's id, so links to it keep working | Replaces prod's |
| `keep-both` | Imports the archive's as a new asset beside prod's, titled e.g. `Turbine health (2)` | Merges the two; where both set a value, prod's wins |

`added` items are always imported, except access settings (below). Theme
files are written when prod has none, and replaced only with `overwrite`.

An asset that `overwrite` replaces keeps prod's owner and sharing: only its
content comes from the archive, so the people who could see it on prod
still can.

## 5. Decide about access settings

Who administers a project and who may see what usually differs between dev
and prod, so the import keeps prod's access settings: `general.admins` and
the whole `permissions` section. The dry run lists them as `access` rows
naming the people and groups the archive's would add and remove, with the
action `skip`, even on a prod project that has none yet.

To import them as well, pass `--include-access` or tick Include access
settings in the admin view; they then follow the policy like any section,
and `keep-both` adds the archive's admins to prod's. The admin view refuses
an import that would take away your own admin access.

## 6. Map sources and secrets

Dev and prod rarely share a database. `--source dev_warehouse=prod_warehouse`
makes every dashboard that names `dev_warehouse` in its `source` config name
`prod_warehouse` instead. In the admin view, pick prod's source for each of
the archive's above the table. Data sources are never created by an import:
connect a missing one in Admin › Sources first.

`--env DEV_OPENAI_KEY=PROD_OPENAI_KEY` renames `${DEV_OPENAI_KEY}` references
to `${PROD_OPENAI_KEY}`.

A secret the archive left out keeps the value prod already has in that
place. Where prod has none, give it a reference with `--secret`, e.g.
`--secret 'ai.providers.openrouter.api_key=${OPENROUTER_API_KEY}'`, or set
it in the admin view after the import; the dry run lists such secrets with
the action `set it`. A `--secret` value must be a `${VARIABLE}` reference,
never the key itself.

`--owner ops` gives every asset the import adds to `ops` instead of the
person who owned it in dev. In the admin view, the assets it adds belong to
the admin importing them.

## 7. Import

Run the same command without `--dry-run`, or click Import in the admin view:

```bash
flowdash project import fleet-dev.zip /srv/fleet \
    --on-conflict overwrite --source dev_warehouse=prod_warehouse
```

The project file and the store are read again, so a change made on prod
since the dry run is not lost unless the policy says so. Each item is
written on its own: a section prod's loader rejects is reported and the rest
is still imported. Running processes pick up most settings on the next page
load; restart them for the sections read once per process, such as the
models and the theme (see [Storage](../concepts/storage.md#one-host)).

Both export and import are written to the audit log (`.flowdash/audit.jsonl`,
or the database when the project uses one, kind `project`) with who did it, the policy and the maps used, and, from the
admin view, to the admin log too.

## Versions

The manifest records the archive format, the stored model version (4) and
the project file version (1). An older FlowDash refuses an archive written
with a newer one of any of these and asks you to upgrade; a newer FlowDash
migrates older assets as it reads them, as it does from its own store.
