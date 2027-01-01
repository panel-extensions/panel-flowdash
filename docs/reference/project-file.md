# Project File

The project file, `flowdash.yaml`, holds the settings of a FlowDash app
that belong to the deployment rather than to one dashboard, such as an
extension's shared definitions. It is a YAML mapping of named sections:

```yaml
# flowdash.yaml
metrics:          # read by the extension that registered `metrics`
  capacity:
    table: plants
    sum: capacity_mw
```

FlowDash registers `general`, `theme`, `ai`, `permissions` and
`components`, which the admin view edits, and `mcp`
([Connect an OAuth MCP Server](../how-to/connect-oauth-mcp.md)),
`delivery` ([Schedule Reports and Alerts](../how-to/schedule-reports.md)) and
`freshness` ([Report how fresh the data is](../how-to/connect-sources.md#4-report-how-fresh-the-data-is));
extensions add theirs, see
[Add a Project File Section](../how-to/project-sections.md). Every key of
the built-in sections, with its type and default, is listed in
[Project File Schema](generated/project-file-schema.md).

---

## Built-in sections

The admin view (`/admin`, the Admin item at the bottom of the rail) writes
these. A setting the app is also given in code, in the project's
`__init__.py`, on the command line or as a `FlowDashApp` parameter, keeps
the value from code and shows locked in the admin view. Each takes effect
for pages opened after it is saved.

```yaml
general:
  admins: [local:philipp, auth:ana@example.com]  # who may open Admin, besides admin_groups
  chats: true                # kinds of asset people may open and make; at least one stays on
  dashboards: true
  reports: false
  edit_canvas: split         # dataflow, layout or split (FlowDash.mode and FlowDash.split)
  home_dashboard: fleet      # a dashboard id or title (home_dashboard)
  live_values: hover         # click, hover or off (popup_trigger)
  history: true
  history_coalesce: 3        # seconds
  history_limit: 500         # versions
  history_max_days: 90
  history_max_mb: 16
  explore: read_only         # ask or read_only (explore_agent=False)
  agent_palette: true
  provenance: true
  tile_cards: true           # defaults for dashboards that do not set their own
  tile_titles: false
  node_previews: false
  controls_position: left    # top or left

theme:
  color_scheme: dark         # system (the default: follows the browser), light or dark
  primary_color: "#006D77"
  font_family: Inter         # Roboto, Inter, IBM Plex Sans, Source Sans 3, Open Sans or System UI
  border_radius: 6
  title: Wind Energy Explorer
  logo: logo.svg             # a URL, or a path relative to the project file
  favicon: favicon.png       # the same; without one, it is made from the logo

users:
  access: invited            # invited, domains or signed_in (the default)
  domains: [example.com]     # who gets in with access: domains
  contact: Ana Ruiz <ana@example.com>   # named on the "not invited" page; defaults to the first admin
  url: postgresql+psycopg://...         # where people and invites are kept; defaults to the database below
  prefix: flowdash_          # starts the user directory's table names
```

`users` sets who can sign in, see
[Sign In with Google and Invite People](../how-to/sign-in-and-invite.md).
Admin › Users saves the same settings to the user directory; a key set here
wins and shows locked there.

`database` names the database a deployment over several hosts keeps the
assets, usage ledger and audit log in, see
[One host or several](../how-to/deploy-for-many-users.md#one-host-or-several).
It is not edited in the admin view, and `FLOWDASH_DATABASE_URL` or
`FlowDashApp(database_url=...)` win over it:

```yaml
database:
  url: postgresql+psycopg://flowdash:${FLOWDASH_DB_PASSWORD}@db.internal/flowdash
  prefix: flowdash_          # optional, starts every table's name
```

`stores` names JSON folders, SQLite files and [object stores](../how-to/persist-dashboards.md#store-assets-in-a-bucket). The ordered `store_routing`
rules choose where new assets go without changing who can open them. See
[Choose a store by the creator's group](../how-to/persist-dashboards.md#choose-a-store-by-the-creators-group).

`title` names the app in the top bar and in the browser tab, which shows
the page open before it: "Cell atlas · Wind Energy Explorer" on an asset,
"Theme · Admin · Wind Energy Explorer" in the admin view and just the title
on the home page. The tab follows navigation, renames and a title saved in
Admin › Theme without a reload. A `title` given in code wins over this one;
without either, the title the app is served with (for example
`pn.serve(routes, title=...)`) is used, and then the app's `default_title`,
"FlowDash" unless code sets one. Admin › Theme shows that fallback greyed in
an empty Title field. An empty `title` counts as none, so clearing it there
brings back the fallback in the open session.

An app built on FlowDash names itself with `default_title` rather than
`title`, so the project file and Admin › Theme can still rename it:

```python
FlowDashApp.build_routes("my_project", default_title="Wind Platform")
```

Without a `favicon`, the browser tab shows one made from the logo: an SVG
logo as it is, any other image padded to a 32 px square. The Apple touch
icon (180 px, on white) is made from the logo too. Both are embedded in the
page, so they work offline. A `favicon` file that is missing or isn't an
image is not used. Admin › Theme can upload a favicon or write one made
from the logo into the project directory; saving it updates the open tab's
icon without a reload. In code, `page_options` takes `favicon` and
`apple_touch_icon`.

The `ai` section lists the model providers and the models people may pick
in the assistant and Explore. Models given in code (`agent_models`,
`--agent-model`) come first; an entry with the same id adds its offer,
settings and limit to them. The admin view saves each change to it as it
is made, and sessions started afterwards use it.

```yaml
ai:
  default: openai:gpt-6-luna
  providers:
    openrouter:
      api_key: ${OPENROUTER_API_KEY}   # or a key stored encrypted, see Secrets
    ollama:
      base_url: http://127.0.0.1:11434
  models:
    - id: openai:gpt-6-luna
      label: Luna
      offered_to: [assistant, explore] # the default; [] offers it nowhere
      groups: [analysts]               # only for these groups; omit for everyone
      settings: {max_tokens: 1000}     # temperature, max_tokens, timeout
      monthly_limit: 50                # US dollars, for everyone together
      person_limit: 5                  # US dollars, for each person
      fallback: anthropic:claude-haiku-5.5  # used at either limit; without one, requests are refused
```

`person_limit` is counted per signed-in user name, so it is only as strict
as sign-in. Without sign-in every visitor is the server's account and counts
as one person, and with a single shared password (`--basic-auth`) anyone can
sign in under a new name and start again; rely on `monthly_limit` there.

The spend counted against `monthly_limit` and `person_limit` is kept in `.flowdash/usage.json`
beside the project file, with who last opened the app; processes sharing
the project update it under a file lock.

If the project file cannot be read, for example while it holds a merge
conflict, the permissions last read from it stay in force, and an app that
has never read them denies access with an error page until it is fixed.

The `permissions` section is layered under the app's `auth_config`:
`default_allow`, `admin_groups`, `group_claims`, `group_map`,
`unmapped_groups`, `entra_graph` and `group_header` apply when the project's
`__init__.py` does not set them, and the sensitive components and approval rules
are added to `agent_sensitive_components` and `agent_approval_rules`. See
[Use Your Identity Provider's Groups](../how-to/identity-provider-groups.md) for
Okta, Microsoft Entra ID and SAML examples.

```yaml
permissions:
  default_allow: false                # dashboards nobody shared are private
  admin_groups: [admins]
  group_claims: [groups, roles]       # OIDC claim keys for groups
  group_map:                          # IdP group value -> FlowDash group(s)
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": analysts
  unmapped_groups: drop               # pass (default) or drop
  entra_graph:                        # optional: Entra ID >200-group overage
    tenant_id: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
    client_id: 11111111-2222-3333-4444-555555555555
    client_secret: ${ENTRA_GRAPH_CLIENT_SECRET}
  people:
    ana: {groups: [analysts]}         # added to the groups from code and sign-in
    priya: {assistant: false}         # no assistant for priya
  assistant_groups: [analysts, admins]  # who gets the assistant, unless agent_authorize is set
  sensitive_components: ["Lumen/deckgl"]
  approval_rules:
    - tool: run_command
      when: {command: "action:refresh"}  # argument values; text may use * wildcards
    - tool: run_sql
      enabled: false
```

The `components` section turns components off and limits who may place
them. A component turned off is left out of the component list, the
command palette and the agent's components, and nobody can add it to a
dashboard; dashboards that already have it keep working, and their editors
are told when they open one. `placed_by` limits adding it to members of
those groups, without changing who may view or edit dashboards that have
it, and `approval: true` adds it to `agent_sensitive_components`. The
admin view's Components page saves each change as it is made.

```yaml
components:
  panel_flowdash/image:
    enabled: false
  wind_maps/turbine_map:
    placed_by: [analysts]
    approval: true
```

The admin view's Assets page works on the asset store rather than the
project file: it lists every dashboard (or, with its Kind filter, every
chat, or both) with its owner, history and access, and lets admins share, change the owner of, download, prune the
history of and delete several at once. Each of these asks for
confirmation, checks again that the caller is an admin, and is noted with
who made it and when in the admin log in `.flowdash/usage.json`, which
also records when each dashboard was last opened. Every save in the other
sections checks again too, so an admin removed meanwhile cannot save from
a page left open.

In `general.admins`, `local:<name>` is an account that runs the server
without sign-in and `auth:<name>` a signed-in user, so turning sign-in on
later never makes a signed-in user admin because they share a local
account's name. A name without either prefix, as earlier versions wrote,
is a local account. A name added in the admin view gets the prefix of how
the server runs.

Without a project file the admin view writes `flowdash.yaml` in the project
directory on the first save. An app with no project directory, such as
`FlowDashApp(registry=...)` or `panel serve app.py`, uses `flowdash.yaml` in
the working directory instead: it is read at startup if it is there and
created on the first save, and the admin sidebar shows its full path. Until
then such an app writes nothing and keeps spend, visits and the admin log in
memory; once the file exists, `.flowdash/usage.json` goes beside it. Every
app without a project directory in one process shares that one file, so
apps served together with `pn.serve({"/a": ..., "/b": ...})` share their
title, theme, admins and models; give each a `project_dir` or a `project` to
keep them apart. Pass `project=Project()` to keep settings in memory only.

---

## Where it is found

`flowdash serve` reads, in order:

1. the file given with `--project FILE` (relative to the working directory),
2. `flowdash.yaml` in the served project directory.

A `flowdash.yaml` in the working directory is not read when a directory is
served. Without either the app runs without a project file. An embedded app
passes it as `FlowDashApp(project="flowdash.yaml")`, or a `Project` already
loaded with `panel_flowdash.project.load_project`. Apps that serve data
files can look beside them with `find_project([data_file, ...])`, which
checks the directory of each local file or folder in turn, then the working
directory.

Loaders receive a context: `flowdash serve` and `FlowDashApp` pass
`project_dir` and `registry`; an app can pass its own with
`load_project(path, context={...})`.

---

## Rules

| Rule | What happens otherwise |
|------|------------------------|
| The file is a YAML mapping of sections. | Startup fails. |
| A key appears once per mapping. | Startup fails at the second occurrence. |
| Keys are text. | Startup fails. |
| A section is registered by FlowDash or an installed extension. | The section is ignored with a warning naming the known sections, so a file written for a newer app or for an extension that is not installed still loads. |
| A registered section is valid for its loader. | Startup fails. |

Every problem found is reported together, each as
`FILE:LINE:COLUMN: message` pointing at the value at fault, and with the
`section` and `keys` of that value, e.g.

```text
ERROR: /srv/app/flowdash.yaml:4:5: 'capacity' is given twice.
```

The file is read as YAML 1.2, so only `true` and `false` are booleans and
`yes`, `no`, `on`, `off` or `1:20` are text. When FlowDash writes a section
it quotes such text, so YAML 1.1 readers read it the same.

Problems that do not stop the app, such as unknown sections or a loader's
`Section.warn`, are logged with their position and kept in
`Project.warnings`.

## Secrets

Sections name secrets by environment variable, `${NAME}` or
`${NAME:-default}`, and never hold the value. Loaders keep the reference
and expand it with `expand_env` where it is used, and `dump` writes the
reference back. See [Secrets](../how-to/project-sections.md#secrets).

When one process serves several apps, `FlowDashApp(env_allowlist=[...])`
limits the references of an app's project file to the variables listed and
the AI providers' keys, e.g. `OPENAI_API_KEY`. A reference to any other
variable, `${PANEL_OAUTH_SECRET}` say, is an error naming the variable, and
`FLOWDASH_DATABASE_URL` is not read, so each app keeps the database it is
given.

A model provider's `api_key` may instead be stored encrypted from the admin
view (Replace key), which needs `pip install 'panel-flowdash[secrets]'`.
The file then holds `{encrypted: ..., key_id: ...}`, made with Fernet. The
key is `FLOWDASH_SECRET_KEY` (several, comma-separated, to rotate: the
first encrypts and all decrypt), else the OS keyring, else a key file
made with mode 0600 at `~/.config/flowdash/secret.key`
(`FLOWDASH_SECRET_KEY_FILE`). Servers sharing a project share
`FLOWDASH_SECRET_KEY`.

When people sign in (OAuth, or basic auth with a users file, but not one
shared `--basic-auth` password), a key is stored encrypted only with
`FLOWDASH_SECRET_KEY` set: the keyring and the key file belong to the
server's account rather than the deployment, so they are not offered, and
the admin view and setup wizard say why. `${VAR}` references always work.
A key stored before with the keyring or key file still decrypts; it stays
in the file until an admin replaces it with a reference or sets
`FLOWDASH_SECRET_KEY` and enters it again.

The keyring and the key file belong to the user who saved the key, so on a
project shared through version control or a network drive, where each
person runs the app themselves, a stored key only decrypts for that user.
Use `${VAR}` references there and let each person set the variable. On
Windows the key file is protected by the user profile's permissions, not
by mode 0600. A key is never written to the file in plain text,
shown in the admin view (only its last four characters), logged or put
into the process environment; it goes to the provider's client.

---

## Python API

| Name | Description |
|------|-------------|
| `load_project(path, context=None)` | Read and load a project file, raising `ProjectError` with every problem. |
| `parse_project(text, path=None, context=None)` | The same for YAML text. |
| `find_project(places=(), cwd=None)` | The `flowdash.yaml` beside the first of `places` that has one, else in `cwd`, or `None`. |
| `Project.get(name, default=None)` | The value the section's loader returned. |
| `Project.raw(name)` | The section's YAML data. |
| `Project.set(name, value)` | Validate the section with its loader and write it back, keeping the rest of the file. |
| `Project.warnings` | The warnings found while loading, as `Problem`s. |
| `Section.warn(path, message)` | Report a problem that does not stop loading. |
| `expand_env(value)` | Expand `${NAME}` references in text, lists and mappings. |
| `Project.problem(path, message, key=False)` | A `Problem` positioned at a value, or at its key. |
| `register_section(section)` | Register a `ProjectSection`, or `register_section(name, loader, **fields)`. |
| `sections()` | The registered sections, including those of entry points. |
| `ProjectSection` | `name`, `loader`, `title`, `icon`, `description`, `dump`, `settings_view`, `group`, `wizard_view`, `schema`. |
| `SectionError(message, path=(), key=False)` | Raised by a loader for one problem. |
| `ProjectError(problems)` | Raised for the problems of a file; `problems` lists each `Problem`. |

Entry points in the `panel_flowdash.project_sections` group are registered
the first time sections are looked up.

::: panel_flowdash.project
    options:
      show_root_heading: true
      members: true
