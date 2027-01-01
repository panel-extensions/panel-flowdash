---
hide:
  - toc
---

# Release Notes

## 0.1.0

This is the first release of FlowDash, a [Panel](https://panel.holoviz.org/)
app for building dashboards and reports in the browser. Install it with
`python -m pip install panel-flowdash` on Python 3.12 or newer. The
[examples](examples/index.md) include dashboards you can run without a model.

### Building with the assistant

Open **Ask** on a dashboard or report. In **Explore**, ask a question and
inspect the answer before adding it. In **Edit**, ask for a change, such as
adding a chart of annual emissions. The assistant connects the chart to its
data and places it on the dashboard. Review the changes, undo the request or
save your work. **How was this made?** shows the request behind a tile.
[Choose a model and enable Ask](how-to/enable-the-agent.md).

### Dashboards and reports

Arrange tiles on a [responsive grid](how-to/layout-and-sizing.md), add
controls and filter several views at once. Create a report from a dashboard
to write about its results. The report gets its own copy of the graph, so
you can change it without changing the dashboard. Insert live numbers into
paragraphs, export the document or [schedule delivery](how-to/schedule-reports.md).

Editors and the assistant can [import web tables](how-to/web-tables.md) as
snapshots and review changes before refreshing them. Web access is off by
default.

Inspectors are placed by the room the page has: a column beside the page
when it can spare one, a panel over the page with a scrim in a smaller
window, and a full-screen sheet with a back arrow on a phone. This applies
to the chat's inspector, a tile's **Inspect data** and **How was this
made?**, and views opened from a dashboard's Ask panel.

### Dataflow and components

Follow an edge on the canvas to see which value feeds a chart. Connect typed
ports and [transform the data](how-to/transform-edges.md) along a connection.
[Register a Python function or Panel `Viewer`](how-to/register-components.md)
to add a component, or [embed the editor](how-to/embed-the-editor.md) in a
Panel app. Export a dashboard as [YAML](reference/dashboard-yaml.md) to
review changes in version control.

### Sharing, permissions and administration

[Share a dashboard or report](how-to/manage-permissions.md) with people or
groups as viewers or editors. Chats stay private. Administrators can
[invite users](how-to/sign-in-and-invite.md), restrict components, set model
spending limits and review calls in the [audit log](trust/audit-log.md).

### Deployment

[Serve a project](how-to/serve-project.md) with `flowdash serve`. The default
store is SQLite. For a shared deployment, configure sign-in and choose
[storage](how-to/persist-dashboards.md) for your project, including a database
server or object storage. See [Deploy for Many Users](how-to/deploy-for-many-users.md)
for running multiple processes or hosts.

### Upgrade policy

See the [upgrade policy](trust/upgrade-policy.md) for version guarantees,
stored formats and backup instructions.

### Security

Configure sign-in before exposing a server to others. Without it, visitors
share the account running the server. Review the [security model](trust/security-model.md)
and [data sent to a model](trust/data-handling.md) before enabling Ask.

If you used a pre-release, check the [upgrade guide](how-to/upgrade.md)
before deploying. In particular, rotate any source credentials that might
have appeared in output previews, exports or model requests in rc0 through
rc7. See the security notes below for affected versions and actions.

<details markdown="1">
<summary>Security and migration notes for pre-release users</summary>

- In 0.1.0rc0 to rc6, FlowDash could show an output it could not display as a table or JSON through the object's own repr or str, which for a data source such as a Lumen source lists its connection URI, password and tokens. In every pre-release the port popup did this for a list or dict holding such an object and for object cells, index values and column labels of its tables. From rc3 on the inspector's output did the same, and the output samples sent to the assistant's model held a source's repr. Node card summaries, other table previews and their CSV and Copy as Python exports, text component placeholders and a failed node's error quoting a connection URL could show it too, as could the transform offer's refusal (rc4) and the code panel's result (rc5). In rc6 the port popup, the inspector's output and the code panel's result showed any such object's repr, a source output itself included. rc7 names such an object by its type only, also when it is a table's index value, column label or level name, or a column the inspector's input summary lists, plus a name it was given and the table names a source already holds, and masks credentials in a failed node's error and in other error messages, toasts and agent tool results: a URL's password, also with an empty user as in `redis://:pw@host`, `password=` and `token=` values, quoted values of secret keys such as `"password": "..."` or `api_key='...'`, an `Authorization:` header value and a credential after `Bearer`. Upgrading is recommended. If a dashboard using a source that held credentials was shared with other people or used with the assistant or Explore, rotate those credentials, and treat CSV and Copy as Python exports taken from it as possibly holding them.
- rc7 still passed some exception text to the UI and the assistant without masking it: the spec field status line, the input editor, inspector input validation, the agent's validator, project section loader errors, the code panel's "Could not format", the transform offer's refusal, the selection summary, the history's restore refusal and the store-failure text in the create and rename dialog. rc8 masks credentials there too. Where these errors are logged, the server log keeps the full text. Masking after a header name now leaves common status words such as "Authorization: token required" as written, and still masks real values.
- The admin view is new in rc8, so no tagged release is affected. Without sign-in, Admin, every admin action and the admin link now work only in a browser on the machine that runs the server, judged from the connection's real peer address and the headers the server received; a request through a reverse proxy counts as remote unless the proxy is listed in `trusted_proxies` (and sets or appends `X-Forwarded-For`), and Panel's `--basic-auth` with one shared password does not count as sign-in (a users file does). Every save and action in the admin view checks again on the server that you are still an admin, the admin token stays out of the logs apart from the startup line that prints the admin link, and `general.admins` names `local:<account>` or `auth:<user>` so a signed-in user never matches a local account; plain names are read as local accounts, so a signed-in admin recorded as a plain name on a pre-rc8 main build must be added again as `auth:<name>`. Download YAML in Admin, Dashboards now asks for confirmation and is noted in the admin log, like the other bulk actions; and since without sign-in every remote visitor is still the server's account, with its dashboards and the assistant's keys, serve with sign-in for anything reachable from other machines.
- MCP servers are new in rc9, so no tagged release is affected. A `stdio` server set in `flowdash.yaml` or the admin view is refused until the operator lists the full argv prefixes such servers may launch in `FlowDashApp.mcp_stdio_commands` or `FLOWDASH_MCP_STDIO_COMMANDS` (a path must be absolute, and only arguments after the prefix are free) and the environment variable names they may set in `mcp_stdio_env` or `FLOWDASH_MCP_STDIO_ENV`; servers defined in code are not limited. Listing a package launcher or an interpreter such as `uvx` or `python` without a pinned script lets anyone who can edit the project file, or is an admin, run any code on the server. A server's `token`, `headers` and `env` values are `${VARIABLE}` references or encrypted values, never plain text, and a reference may only name variables matching `mcp_secret_env_vars` or `FLOWDASH_MCP_SECRET_ENV_VARS` (by default `FLOWDASH_MCP_*`), so the project file cannot send the server's other secrets to an MCP server. Changing a server's URL scheme, host or port drops its stored token and headers unless they are entered again. Every MCP tool call needs the user's approval unless the server's `auto_approve` lists the tool, and a server's own instructions never reach the system prompt, while its tool descriptions and results still reach the model.
- In 0.1.0rc0 to rc9, a refusal of access that a component or data source raised as a `PermissionError` was shown with its message, which can name the table, metric or other resource the viewer may not see: in error toasts, in the assistant's tool results, which reach its model, and in the port popup, a failed tile's Details, the inspector, the code panel and filter hints in the releases that had them. rc10 shows such a failure as Restricted without the message or the component's name, while the server log keeps the full error (see Dashboards in view mode). Upgrading is recommended for deployments whose components refuse data per viewer.
- In 0.1.0rc8 to rc23, a question asked in Explore, on the Ask home or in a chat could bypass the models' spend limits: when Explore ran on its agent's own model rather than one picked from a list of several, e.g. with one model configured, a ready-made Explore agent such as Lumen's or one built by `explore_agent_factory`, the run was not matched to its configured model, so `monthly_limit`, `person_limit` and `fallback` did not apply and its cost was not added to the usage ledger, while the audit log still recorded its model calls. These runs now count like the assistant's: they are refused or fall back at a limit with the same message, and their cost, including a failed run's, is recorded against the model and the person.

### Deprecations

The names and paths in this table still work in 0.1.x and are scheduled for removal in 0.2.0. Each warns once per process and names its replacement. Tests can call `panel_flowdash._deprecated.reset_warnings()` before each test to see the warnings again.

For names that no longer work, see [Removed between release candidates](#removed-between-release-candidates) and [Removed unused APIs](#removed-unused-apis).

| Deprecated | Use instead | Warning |
| --- | --- | --- |
| `panel_flowdash.DashboardModel` and `panel_flowdash.DashboardStore` | `panel_flowdash.AssetModel` and `panel_flowdash.AssetStore` | `DeprecationWarning` |
| Reading `AssetModel.dashboard_id` | `AssetModel.asset_id` | `DeprecationWarning` |
| Calling the store methods `save_dashboard` and `delete_dashboard` | `save_asset` and `delete_asset` | `DeprecationWarning` |
| `/dash/<id>` links | `/asset/<id>` | `FutureWarning` |
| The `/admin/dashboards` route, and `dashboards` in `admin_hidden_sections` and `admin_section_redirects` | `/admin/assets`, `assets` | `FutureWarning` |
| `flowdash serve` opening a project's `dashboards.db` when it has no `assets.db` | Rename the file to `assets.db`, or pass `--db-path dashboards.db` | `FutureWarning` |
| `FlowDash(surface="workspace")`, and setting `surface` to `"workspace"` | `surface="canvas"` | `DeprecationWarning` |
| `general.edit_workspace` in the project file (**Edit workspace** in Admin) | `general.edit_canvas` (**Edit view** in Admin) | `FutureWarning` |

The editor's surface showing the dataflow canvas or the tile grid is called `canvas`, freeing *workspace* for a project served under `/w/<key>/`. Saving the General settings in Admin writes `edit_canvas` in place of `edit_workspace`.

Rename a project's `dashboards.db` before upgrading to 0.2.0, which would start an empty `assets.db` beside it. Embedders serving their own route dict can drop `"/dash/[^/]+"` from it in 0.2.0.

Stored data is not deprecated: databases, JSON folders, `.flowdash/usage.json` and files written by earlier pre-releases, including model version 3, keep loading and are migrated in place as described under Upgrading, with no warning and no removal planned. `/chats` and `/reports` are pages of their own, not aliases. The Ask | Browse choice earlier pre-releases remembered per person is no longer read; the value stays in `usage.json` unused.

The private aliases `FlowDash._node_name`, `FlowDash._node_names`, `Project._load_all`, `AgentSession._approval_policy` and `CodeField.expand_button`, kept in pre-releases while hosts moved to the public `node_name`, `node_names`, `load_all`, `approval_policy` and `edit_button`, are removed.

### Upgrading from 0.1.0rc2

Use Python 3.12 or newer. `python -m pip install --upgrade panel-flowdash` installs compatible versions of Panel and its extensions. Keep the extras you use: `agent` for the assistant, `mcp` for MCP tools and `secrets` for encrypted provider keys. HTML and Markdown work without extras. Install `export` for chart images, Word and notebooks. PDF also needs `pdf` or Playwright with Chromium.

Look and defaults. Dashboards saved with rc2 load unchanged, but several defaults changed and the editor was redesigned, so they look and behave differently:

- `FlowDashApp.nav_variant` (and `flowdash serve --nav-variant`) defaults to `"rail"`: a navigation rail, a breadcrumb with a dashboard switcher and a Ctrl/Cmd+K search. Set `nav_variant="right"` to keep the rc2 drawer; `"left"` and `"menubar"` work as before
- Dashboard tiles are framed (`tile_cards=True`) and have no title row (`tile_titles=False`). Both are dashboard settings, so each dashboard can change them in its settings dialog once it is saved; `FlowDash(tile_cards=..., tile_titles=...)`, or `editor_options` in `FlowDashApp`, sets the default for dashboards that have not saved them. The built-in Divider and Heading are unframed whatever the setting (`@register(framed=False)`), and each tile's Frame option in the Layout tab overrides both
- The built-in KPI, Heading and Divider fit their content: in every band the grid sizes their tiles to what they show and measures them again when it changes size, whatever height the layout stores, and keeps that height in the saved layout. Other components can ask for the same with `@register(fit_content=True)`, and a view with a fixed pixel `height` gets it too; every other tile takes its stored height as before. The KPI's pane is now `stretch_width` rather than `stretch_both`, so a KPI is as tall as its text, and a KPI without a comparison or caption keeps an empty line in their place so KPIs in a row are as tall as each other. Tiles are 12 px apart and 12 px from the grid's edge, through panel-tiles' `gap`
- Components registered with `sidebar=True` render in a controls bar above the tiles, and `FlowDashApp` no longer copies them into the page sidebar. Above the tiles and above the Report, the global filters and the controls share one wrapping row, aligned on the inputs' middle line. Embedders who place `FlowDash.sidebar` themselves set `FlowDash(controls_bar=False)`
- The floating editor toolbar is replaced by a dashboard bar with separate view and edit modes (Edit, Done, Discard, Save). The Preview switch is gone, since view mode is the preview; the `preview`, `toolbar` and `toolbar_extra` parameters keep working
- Port popups on the wiring canvas open on click (`FlowDash.popup_trigger="click"`); set `popup_trigger="hover"` for the rc2 behaviour. Node configuration moved from a popup into a persistent inspector, and nodes no longer embed their live views
- Node cards no longer show a value's repr: an opaque output is named by its type, and a node with several outputs previews the one picked on its card instead of always the first
- The inspector shows a connected input as a summary of what it carries instead of its repr, and holds a node's settings only: its spec, a code field or a spec dict, is edited in the code panel, under the canvas or in the sidecar's Spec tab, opened from the edit button on the node's header in the sidecar or on its card (in Layout, in windows under 960px and on phones it is always the Spec tab). Code edits there are applied on Run, not on blur; a spec dict is shown as a form, as YAML (1.2) or as JSON, and runs on change by default, with the result marked while it does not match the draft
- Collapsing a node card is view state: it no longer marks the dashboard unsaved or adds an undo step, and the collapsed state is still saved with the dashboard's next save
- Text typed without quotes into an untyped input is read as that string and shown without quotes (`TX`, not `'TX'`); text that would read back as another value, such as `12` or `None`, keeps its quotes
- Explore asks an agent of its own, separate from the drawer's assistant, so a question shows only where it was asked; `FlowDashApp(explore_agent=False)` turns asking in Explore off. The dashboard's other turns, including questions asked in Explore with earlier releases, sit in a collapsed "Earlier requests and edits" entry at the top of its feed, and with Explore available the drawer's assistant answers data questions in text and adds nodes only when asked
- Only one agent edit runs on a dashboard at a time: a drawer request and an Explore "Add to dashboard" wait for each other (up to 3 minutes per call), and the waiting surface says what it is waiting for. Explore answers are built beside the dashboard, so asking in Explore never waits, and edits by hand never wait
- A dashboard's top bar has a Dashboard/Report switch, Ask and Edit in view mode, and the same switch with the Dataflow/Layout/Split tabs and Ask in edit mode. In view mode Ask docks the Explore feed left of the dashboard or the report, which stay on screen, resizable by its right edge; in edit mode it opens the assistant's drawer, and on dashboards in the rail layout it takes the place of the top bar's Assistant button. Each mode keeps its own Ask: Done brings the feed back only if it was open before edit mode, and closing the assistant's drawer in view mode leaves Ask as it is shown. Both resize from 320 px to half the window and keep to half the window as it narrows. On phones Ask in the More actions menu shows the feed in place of the dashboard. Share is an edit action
- Adding an answer from Ask in view mode hands it to the assistant: edit mode opens on the Layout tab with the new tile marked and scrolled into view, and the assistant's drawer beside it with the new node mentioned in its input, so the next instruction is about it. A notice offers one-step Undo, which takes the add back and returns to view mode, until the dashboard changes again. On phones the drawer would cover the tile, so the notice opens it instead. Explore and the assistant keep separate conversations
- The assistant's drawer sits beside the page from 600 px up, where it used to cover the page below 1200 px, so the edit bar and its Done stay in reach; and in the rail layout the side sheet of Inspect and "How was this made?" opens below the top bar, whose actions it no longer covers
- Below 600 px the top bar stays one row: the mode toggle, Refresh, Full screen, the edit tabs, Settings, Discard and Done move into its More actions menu
- The inspector, the Layout tab's layout panel and the edit-mode "How was this made?" sheet are one sidecar with Settings, Spec, Data, Tile and History tabs in Dataflow, Split and Layout; Description and Remove sit in its header and menu, and "How was this made?" in edit mode is its History tab. Below 1600 px the sidecar and the assistant drawer share one slot, so opening one folds the other
- Inspecting outputs opens a side sheet from the tile's Inspect action instead of a dialog behind an info button. A sheet still open when Edit is pressed hands over to the sidecar's History tab (or Data for an inspect sheet)
- The canvas minimap is off when the editor opens and is toggled from the status bar; it can no longer be turned on by default
- Dashboard titles, descriptions, tile titles, share names, data column names and error messages are shown as plain text: Markdown and HTML in them are no longer rendered. Component titles, port labels and docstrings written in code render as before
- Settings and sharing are one Dashboard settings dialog. Saving it saves the dashboard immediately, and turning on "Everyone can view" drops the explicit Can view entries on save
- New global keyboard shortcuts apply outside text fields and dialogs: Ctrl/Cmd+K, `/`, `?`, R, E and Esc, and Ctrl/Cmd+S saves in edit mode instead of opening the browser's save dialog. Escape also dismisses the Load dashboard file, Clear canvas and unsaved-changes dialogs, where dismissing means Keep editing. In edit mode Escape closes one thing at a time: an open menu or dialog, then focus in the code panel, then the selection, and leaves edit mode only when nothing is open
- The `complex_dataflow` example's assistant panel starts closed and opens from the top bar
- Links in rendered Markdown open in a new tab, so following one no longer leaves the dashboard
- A tile whose view takes its height from the tile, such as a container-sized Vega-Lite chart, is shown 360 px tall within its size hints while its layout entry has no height, instead of collapsing; the height is not saved unless someone resizes the tile
- Below 768 px the controls sidebar starts collapsed to a narrow strip and opens over the grid instead of beside it, closing again on Escape or a tap outside it
- The tile grid lays tiles out in rows, left to right in order, instead of moving a later tile up into any gap it fits. A saved layout with room left in an earlier row keeps that room, so the tile that used to fill it moves down and the page can get taller. Dragging a tile drops it in front of or after the tile under the pointer, and widening a tile in a full row narrows the tile to its right

Permissions. Deployments with authentication should review these:

- Without `admin_groups`, only a dashboard's owner can administer it (rename, delete, share, and edit unless shared with edit rights); in rc2 anyone who could see a dashboard could. Auth-less deployments are unaffected. With OAuth, configure `admin_groups`, and note that dashboards created before OAuth was enabled belong to the server account and can only be administered by an admin group
- Listings and `can_edit_model` check rights through `BaseAssetStore.can_administer_model`, so a store subclass that only overrides `can_administer` should override `can_administer_model` as well
- Editors without admin rights can no longer rename, delete or share, and an edit link opened by a viewer falls back to view mode
- Component `allow_*` / `deny_*` rules and `authorize` callbacks now also apply in the editor: refused components are left out of the palette, `FlowDash.add_component` raises `PermissionError`, and saved items using them load as locked placeholders that are saved back unchanged. Components without rules stay usable under `default_allow = False`. `authorize_component` is set by `FlowDashApp` and is refused in `editor_options`; override `FlowDashApp._can_use_component` instead
- Importing a dashboard file never adds or changes a component the user may not use, and Download writes such items as a `flowdash:restricted` stand-in with only their id and position and none of their edges
- `FlowDash` has a new `authorize_dashboard` hook that `save()`, reload and discard check against the stored dashboard's current rules, so someone whose edit rights were revoked while the dashboard was open can no longer save it. Like `authorize_component`, it is set by `FlowDashApp` and refused in `editor_options`
- With `inspect_outputs` on, viewers only get Duplicate and Download on dashboards that allow `viewers_can_inspect`, since a copy would otherwise give them inspect rights. `FlowDashApp._dashboard_actions` takes a new `can_copy` keyword
- `Permission` gains `allow_edit_users` and `allow_edit_groups`, and `Permission.is_empty` counts them
- `make_authorize_callback(..., denied_route=...)` returns a redirect URL instead of `False` for refused requests; without `denied_route` it behaves as before

Stores and saved data:

- Dashboards record their turns (each request to the assistant, and each batch of manual edits between requests) and the turn that created each node. The dashboard model is at version 4 with `AssetModel.turns`, `AssetItem.origin`, `AssetModel.parameters` and `AssetModel.groups`; dashboards saved by rc2 and earlier (version 3) load and are migrated, and models from pre-releases load too; `AssetStore` adds a `turns_json` column to existing databases on open, and older dashboards load without turns. Custom stores should persist `turns` and each item's `origin`, as `to_dict`/`from_dict` do
- Nodes can be grouped on the Dataflow canvas: select several and choose Group in the inspector. A group is a frame that can be collapsed into one node showing the ports its connections cross, and expanding it pushes the nodes beside and below it aside. `FlowDash` gains `group_nodes`, `ungroup`, `rename_group`, `collapse_group`, `expand_group` and `groups`, `DashboardOps` and the assistant gain `group_nodes` and `ungroup`, and YAML files hold them in a top-level `groups` with a node `group`. `AssetModel.groups` holds them; `AssetStore` adds a `groups_json` column on open.
- Dashboards can declare parameters: named config fields to run them again with other values, with a contract a component can declare (`register(contract=...)`) that checks a bound value before anything changes and names the nodes it would break. `FlowDash` and `DashboardOps` gain `declare_parameter`, `remove_parameter` and `bind_parameters`, and `panel_flowdash.parameters` has `bind_document` for runs without an editor and `parameters_schema` for a binding form. `AssetModel.parameters` holds them; `AssetStore` adds a `parameters_json` column on open. YAML files hold them in a top-level `parameters`
- Dashboards can be written as YAML files (`flowdash: 1`), see the Dashboard YAML Format reference. Files from older pre-releases still load
- A dashboard can hold a report, the dashboard read as a document of headings, prose with live `{{ node.port }}` values, nodes, groups and questions, kept in `AssetModel.report` (nodes by instance id) and in a top-level `report` key of YAML files. `AssetStore` adds a `report_json` column on open. rc3 to rc6 refuse YAML files that have a `report` key, and a server running one of them drops the report from a dashboard it saves to a JSON folder store, and leaves a SQLite store's report out of step with its edits
- Dashboards can hold global filters, in `AssetModel.filters` and a top-level `filters` key of YAML files (`column`, `label`, `widget`, `value`, `exclude`); only a filter's starting value is saved. `AssetStore` adds a `filters_json` column on open. rc3 to rc7 refuse YAML files that have a `filters` key, and a server running rc7 or earlier drops a dashboard's filters when it saves to a JSON folder store and leaves a SQLite store's filters out of step with its edits
- Stores gain `set_owner(asset_id, owner)` for the admin view's Change owner (memory, SQLite and JSON folder stores; `BaseAssetStore` refuses it)
- Every edit becomes a version of the dashboard's edit history, which the store keeps per dashboard: `AssetStore` adds an `asset_history` table to existing databases on open and `JSONFolderAssetStore` writes a `.history` folder. Custom stores keep it by implementing `load_history`, `append_history`, `replace_history` and `delete_history`, and undo works within a session without them. The assistant's chat shares the history's `RunState`, and its edit tools no longer publish versions of their own while the history is on
- Saved items and edges that cannot be restored (a missing or failing component, a renamed port, a type that no longer fits) are kept as placeholders and saved back unchanged instead of being dropped with a warning. Remove them in the editor to delete them
- `BaseAssetStore.find_by_id_or_title(ref)` became `find_by_id_or_title(ref, identity=None, *, default_allow=True)`. Custom stores that override it must accept the new arguments, or `FlowDashApp` raises `TypeError` when `home_dashboard` is set
- Stores declare `BaseAssetStore.random_ids` (default `True`; `False` for `JSONFolderAssetStore`, whose ids are title slugs). When ids can be guessed, a dashboard the user may not open gets the same not-found page as a missing one instead of naming its owner, so a custom store with guessable ids should set `random_ids = False`
- `save_asset` raises `AssetConflictError` when the model's `revision` is stale. Custom stores should store and check `AssetModel.revision` the same way; a store that ignores it stays last-writer-wins
- SQLite databases gain `settings_json` and `revision` columns, added automatically on open; the migration is one-way, so back up a database you may want to open with rc2 again. JSON dashboard files gain `settings` and `revision` and keep unresolved items, and on Windows a `.flowdash.lock` file appears in the folder
- `tile_layout` and `responsive_layouts` entries are keyed by `instance_id`. Layouts saved by rc2 are mapped by position on load and saved in the keyed form from then on, which rc2 cannot read back correctly
- Exported dashboard files no longer contain `asset_id`, `user_id`, `permission` or `revision`, and `AssetModel.from_dict` rejects a non-string `asset_id`, `user_id` or `title`
- The `format` edge transform caps the width at 1000 and the precision at 100; saved edges above those load as unresolved
- Edge transforms gain a `group` step and a `size` aggregate. rc8 and earlier cannot read an edge that uses them and keep it unwired, as they do any edge they cannot restore

Serving and API:

- `flowdash serve` reads every `FlowDashApp` option it supports from the project's `__init__.py` and exits with an error naming the attribute when a value is invalid. `__init__.py` now runs after the registry scan, and passing `--db-path` while the project defines `store` is an error
- `ComponentSpec`, `InputPort` and `PanelAppMetadata` gained fields in the middle of their argument lists (`max_size` and `min_size` before `config`, `handles_failures` before `parameter`, and `placeholder`, `handles_failures`, `aliases` and `port_aliases`). Pass their arguments by keyword
- The `default_size`, `min_size` and `max_size` hints of `@register` take `{"width": ..., "height": ...}` in pixels; the old `{"w", "h"}` keys never had an effect and are ignored with a warning
- The private `_on_action_edit`, `_on_action_rename`, `_on_action_delete` and `_on_action_create` methods of `FlowDashApp` were removed in favour of `_on_dashboard_action`
- A Viewer component receives a new input inside `pn.io.hold()`, so the whole downstream cascade reaches the browser as one patch. Intermediate updates a component makes during the cascade, such as a progress message, are no longer shown separately
- With pandas older than 3 and copy-on-write off, the built-in transforms copy their input frame on every hop so edges never share a mutable frame
- The agent's `arrange_layout` tool is now `arrange_tiles`. The default agent instructions gain rules about the report, titles, the filter bar and templates, plus a line, only when it applies, listing the request's refused or failed steps not yet redone or saying that a dashboard the assistant made has unsaved changes, which changes the fingerprint of agents built with them
- `FlowDash.__panel__()` returns a panel-material-ui `Fullscreen` wrapper around the editor; `editor._view` is still the editor's column inside it
- `/dashboards` lists only dashboards. A `SidebarSection` cannot use `dashboards` or a route under `dashboards/`
- A `PermissionError` a component raises, or an error raised `from` one, now reads as Restricted on every surface without its message, unless its `errno` is an OS error such as `EACCES`, which stays an ordinary failure. Raise another exception type for an error whose message viewers should see
- A `confirm()` replaced by another dialog before it was answered now calls `on_cancel(None)` instead of neither handler, so an `on_cancel` must accept `None` as its event
- The private `panel_flowdash.selection._LINKS` is now a weak set of the linked components rather than a mapping to their links, which live on the component; call `release_links(component)` to unlink one
- `DashboardOps.node_output` on a node whose async output is computing, or that is downstream of one, raises `OutputUnavailable` with `status="pending"` instead of returning the previous value; `await ops.settled()` first. The synchronous `ops.preview(yaml)` reports a scratch dashboard's async nodes as `pending` rather than `ok` with their defaults, and `ops.preview_async(yaml)` waits for them. The agent's `add_node`, `set_config`, `connect` and `disconnect` tools wait up to `DashboardOps.settle_timeout` (10 s) for the edited node and what it feeds, and `replace_dashboard` for the whole dashboard
- `flowdash serve` no longer accepts Panel's `--server` option, since FlowDash's routes are tornado handlers that the ASGI servers it selects could not serve
- The app follows the browser's `prefers-color-scheme` unless a scheme is set in code, the project file or `?theme=`; the admin "Colour scheme" setting defaults to "Follow the system", and "Light" pins the light scheme
- A component class that is a plain `param.Parameterized`, neither a `Viewer` nor a Panel `Viewable`, is refused by `register` and `RegistryEntry.from_app` with an error saying to subclass `Viewer`; before, it loaded with its outputs but no inputs
- Browse opens at `/?view=browse`. The old `/browse` route redirects there and remains reserved
- With sign-in (OAuth or basic auth with a users file), a provider key or MCP secret is stored encrypted only when `FLOWDASH_SECRET_KEY` is set; the keyring and the key file are no longer offered there. Keys stored with them before keep working, and saving says when it replaces one
- A plain (non-async) `suggest_questions` hook runs on a small thread pool of its own, possibly while an older call is still running, so it must be thread-safe (a shared DuckDB connection needs a cursor per call), and an awaitable it returns must be a coroutine. An `async` hook runs on the session's event loop
- If you serve `FlowDashApp` with your own route dict instead of `FlowDashApp.build_routes`, use the same factory for `"/dashboards"` and `"/browse"` as for `"/"`

#### Removed between release candidates

- Replace `panel_flowdash.dashboard_store` and the old class imports from `asset_store`, `json_store` and `turns` with the `Asset` names from `panel_flowdash`. The [asset migration table](#upgrading-dashboards-and-chats-are-assets) lists the replacements for store methods, attributes and keywords. Use `asset_id` when assigning a model's ID.
- The agent tool `arrange_layout` is now `arrange_tiles` in both `DashboardOps.arrange_tiles()` and `dashboard_toolset(["arrange_tiles"])`. The editor method is still `FlowDash.arrange_layout()`.
- Replace `FlowDash(mode="split")` with `FlowDash(mode="dashboard", split=True)`. Existing project settings still load.
- In `AgentTools`, replace `surfaces="assistant"` with `surfaces=("dashboard_edit", "report_edit", "report_insert")`. `surfaces="explore"` now selects only Explore. To include chat, pass `surfaces=("chat", "explore")`.
- Move `Breadcrumb.root` to the start of `Breadcrumb.segments`. Call `build_items(segments)` without a separate root.
- On `DashboardBar`, replace `on_standalone_report` and `may_make_standalone_report` with `on_create_report` and `may_copy`. Replace `report_source` and `on_open_source` with `related_assets` and `on_open_asset`. The actions `standalone_report` and `open_source` become `create_report` and `open_sibling:<id>`.
- Remove references to the empty `LAUNCHER_ALIASES`. The Dashboards page at `/dashboards` is separate from Browse.

#### Removed unused APIs

These unused public names were removed before 0.1.0:

- `admin`: `admin.ai.ai_settings`, `admin.assets.assets_admin`, `admin.audit.audit_admin`, `admin.components.components_settings`, `admin.components.ComponentsSettings.visible_rows`, `admin.feedback.feedback_admin`, `admin.kit.Table`, `admin.permissions.permissions_settings`, `admin.schedules.schedules_admin`, `admin.sources.sources_admin`, `admin.sources.SourcesAdmin(registry=)`, `admin.transfer.transfer_admin`, `admin.users.users_admin`
- `agent`: `agent.exploration.ExplorationOps.mirror_of`, `agent.highlight.GRID_CSS`, `agent.report_data.example`, `agent.tools.AgentEditLock.holder`
- Core: `app.KIOSK_QUERY`, `auth.path_permission_lookup`, `component_settings.disabled_ids`, `lineage.Dependents.of_kind`, `oauth.session_url_prefix`, `schedules.Schedule.is_alert`, `spec_settings.SpecSetting.is_enabled`, `tool_node.wired_ports`, `util.panel_viewer(step=)`, `util.ReactiveError` (use `param.ReactiveError`), `views.deckgl.DARK_ATTRIBUTION`
- `ui`: `ui.add_to_menu.AddToMenu.parts`, `ui.chips.MODEL_PILL_CSS`, `ui.dashboard_bar.DONE_COMPACT_BREAKPOINT`, `ui.data_table.KINDS`, `ui.dialogs.dialog_content`, `ui.health_popover.HealthPopover.visible`, `ui.inspector.INSPECTOR_WIDTH`, `ui.launcher.component_role`, `ui.menus.menu_button`, `ui.node_card.port_offsets`, `ui.pipeline.PipelineStrip.visible`, `ui.split_view.LocalPreference.legacy_key`, `ui.split_view.sizes_for_min_right(min_left=)`, `ui.template_picker.TemplatePicker.filled`, `ui.warning_note.NARROW_TILE_WIDTH`

Apps served under a path no longer pick up a split position stored by pre-releases under the old shared `panel-flowdash.editor.split` key.

### Upgrading: dashboards and chats are assets

Dashboards and chats are one stored model told apart by its `kind`, and their umbrella name is now *asset*, all the way down to storage. "Dashboard" still names a dashboard: the editor (`FlowDash`, `new_dashboard`, `export_dashboard`, `current_dashboard`, `dashboard_context`), `DashboardOps`, `DashboardSettings`, `DashboardParameter`, `DashboardGroup`, the YAML functions and the assistant's tools keep their names, since they work on dashboards. Of the old Python names below, only the top-level imports `panel_flowdash.DashboardModel` and `panel_flowdash.DashboardStore`, reads of `AssetModel.dashboard_id` and calls to `save_dashboard` and `delete_dashboard` still work (see [Deprecations](#deprecations)).

| Old | New |
| --- | --- |
| `panel_flowdash.dashboard_store` | `panel_flowdash.asset_store` |
| `DashboardModel`, `DashboardItem`, `DashboardEdge`, `DashboardTurn` | `AssetModel`, `AssetItem`, `AssetEdge`, `AssetTurn` |
| `BaseDashboardStore`, `DashboardStore`, `MemoryDashboardStore`, `JSONFolderDashboardStore` | `BaseAssetStore`, `AssetStore`, `MemoryAssetStore`, `JSONFolderAssetStore` |
| `DashboardStoreError`, `DashboardConflictError` | `AssetStoreError`, `AssetConflictError` |
| `dashboard_id` (model field, `AssetConflictError` and `StarterContext` attribute, and keyword of every store method, `FlowDash.load`, `artifact_id_for` and `UsageLedger.opened`) | `asset_id` |
| `UsageLedger.forget_dashboards(dashboard_ids=)` | `forget_dashboards(asset_ids=)` |
| `save_dashboard`, `load_dashboard`, `create_dashboard`, `delete_dashboard`, `rename_dashboard` | `save_asset`, `load_asset`, `create_asset`, `delete_asset`, `rename_asset` |
| `all_dashboards(kind=)`, `list_dashboards(user, kind=)`, `_all_dashboards` | `all_assets(kind=)`, `list_assets(user, kind=)`, `_all_assets` |
| `/dash/<id>` | `/asset/<id>` |
| Admin, Dashboards (`/admin/dashboards`) | Admin, Assets (`/admin/assets`) |

Custom stores must implement the new methods. For example, overriding `save_dashboard` no longer implements the abstract `save_asset` method. Rename overrides of `_all_dashboards` to `_all_assets` too.

`/dash/<id>` links redirect to `/asset/<id>`, which is also the route layout hooks and section callbacks now see. `dashboards` still names the Assets section in `/admin/dashboards`, `admin_hidden_sections` and `admin_section_redirects`. The Assets section filters by kind with a Kind select, which replaces its Show chats switch.

Stores migrate in place, and the stored model stays at version 4: `AssetStore` renames the `dashboards` and `dashboard_history` tables and their `dashboard_id` columns to `assets`, `asset_history` and `asset_id` in one transaction when it opens an older database; `JSONFolderAssetStore` reads `dashboard_id` or `asset_id` and writes `asset_id` from a file's first write, so read-only folders stay as they are; `.flowdash/usage.json` reads its `dashboards` keys as `assets`. New projects get `assets.db`, while a project folder with a `dashboards.db` keeps using it until 0.2.0. Model version 3 stores and files from 0.1.0rc2 still load. Once migrated, a database cannot be opened by an earlier release.

### Upgrading from 0.1.0rc39

- Requires Panel 1.12.0, panel-material-ui 0.18.0, Param 2.6.0, panel-agents 0.3.1, panel-tiles 0.8.0 and ruamel.yaml 0.19 or newer
- The unused public names in [Removed unused APIs](#removed-unused-apis) are gone

### Upgrading from 0.1.0rc13

Most of what changed since rc13 is new features. These are the changes that can need action:

- If you pin dependencies, check the minimum versions in the [package metadata](https://github.com/panel-extensions/panel-flowdash/blob/main/pyproject.toml) before upgrading.
- Dashboards and chats are assets (see above): update Python code using the old names. Back up your database before opening it, since the store migrates it in place and rc13 cannot open it afterwards. `/dash/<id>` links redirect to `/asset/<id>`, and Admin, Dashboards is Admin, Assets
- Use `/?view=browse` for Browse and `/dashboards` for dashboards only. `/browse` redirects to Browse.
- A component class that is a plain `param.Parameterized` is refused by `register`; subclass `Viewer`
- With sign-in, a provider key or MCP secret is stored encrypted only when `FLOWDASH_SECRET_KEY` is set
- A plain `suggest_questions` hook runs on a thread pool of its own and must be thread-safe
- Questions asked in Explore, on the Ask home or in a chat count against the models' spend limits, so a deployment near a `monthly_limit` or `person_limit` may now see them fall back or be refused (see Security)

## 0.1.0 pre-releases

These are the original upgrade instructions, using the names in each release.
Versions after rc2 that are not listed required no action.

### Upgrading to 0.1.0rc35

- Requires panel-material-ui 0.18.0rc5 or newer

### Upgrading to 0.1.0rc32

- Requires panel-tiles 0.7.0 or newer
- The built-in KPI, Heading and Divider fit their content: in every band the grid sizes their tiles to what they show and measures them again when it changes size, whatever height the layout stores, and keeps that height in the saved layout. Other components can ask for the same with `@register(fit_content=True)`, and a view with a fixed pixel `height` gets it too; every other tile takes its stored height as before. The KPI's pane is now `stretch_width` rather than `stretch_both`, so a KPI is as tall as its text, and a KPI without a comparison or caption keeps an empty line in their place so KPIs in a row are as tall as each other. Tiles are 12 px apart and 12 px from the grid's edge, through panel-tiles' `gap`

### Upgrading to 0.1.0rc29

- Requires panel-material-ui 0.18.0rc3 or newer and panel-tiles 0.6.1 or newer

### Upgrading to 0.1.0rc28

- Requires panel-material-ui 0.18.0rc2 or newer
- The names and routes the assets rename replaced, and the other deprecated names, keep working in 0.1.x with a warning once per process and are removed in 0.2.0; see [Deprecations](#deprecations)
- The agent's `arrange_layout` tool is now `arrange_tiles`; `dashboard_toolset(["arrange_layout"])` still selects it and `DashboardOps.arrange_layout()` still works until 0.2.0, with a `DeprecationWarning`. The default agent instructions gain rules about the report, titles, the filter bar and templates, plus a line, only when it applies, listing the request's refused or failed steps not yet redone or saying that a dashboard the assistant made has unsaved changes, which changes the fingerprint of agents built with them

### Upgrading to 0.1.0rc25

- Requires panel-material-ui 0.18.0rc1 or newer
- Embedders who serve `FlowDashApp` with their own route dict instead of `FlowDashApp.build_routes` add `"/browse"`, and `"/dashboards"` for older links, with the same factory as `"/"`, or the Browse rail entry leads to a missing page

### Upgrading to 0.1.0rc24

- Questions asked in Explore, on the Ask home or in a chat count against the models' spend limits, so a deployment near a `monthly_limit` or `person_limit` may now see them fall back or be refused (see [Security](#security))

### Upgrading to 0.1.0rc23

- Requires panel-agents 0.1.3 or newer

### Upgrading to 0.1.0rc21

- Requires panel-agents 0.1.2 or newer

### Upgrading to 0.1.0rc20

- Requires Panel 1.11.3a0 or newer, panel-material-ui 0.18.0rc0 or newer and panel-agents 0.1.1 or newer (below 0.2). Panel and panel-material-ui are pre-releases, but pip picks them without `--pre` because the requirements name a pre-release

### Upgrading to 0.1.0rc18

- Requires panel-agents 0.1.1 or newer
- Dashboards and chats are assets: the store, model and method names change, the old names keep working with a `DeprecationWarning`, and a store migrates in place on first open, after which an earlier release cannot open it, so back up a database you may want to open with an earlier release again. `/dash/<id>` links redirect to `/asset/<id>`, and Admin, Dashboards is Admin, Assets. See [Upgrading: dashboards and chats are assets](#upgrading-dashboards-and-chats-are-assets)

### Upgrading to 0.1.0rc16

- A plain (non-async) `suggest_questions` hook runs on a small thread pool of its own, possibly while an older call is still running, so it must be thread-safe (a shared DuckDB connection needs a cursor per call), and an awaitable it returns must be a coroutine. An `async` hook runs on the session's event loop

### Upgrading to 0.1.0rc15

- The launcher is called Browse in the rail, breadcrumb and page title, and is served at `/browse` with `/dashboards` kept as an alias; a `SidebarSection` may use neither route
- With sign-in (OAuth or basic auth with a users file), a provider key or MCP secret is stored encrypted only when `FLOWDASH_SECRET_KEY` is set; the keyring and the key file are no longer offered there. Keys stored with them before keep working, and saving says when it replaces one

### Upgrading to 0.1.0rc14

- A component class that is a plain `param.Parameterized`, neither a `Viewer` nor a Panel `Viewable`, is refused by `register` and `RegistryEntry.from_app` with an error saying to subclass `Viewer`; before, it loaded with its outputs but no inputs

### Upgrading to 0.1.0rc13

- `flowdash serve` no longer accepts Panel's `--server` option, since FlowDash's routes are tornado handlers that the ASGI servers it selects could not serve
- The app follows the browser's `prefers-color-scheme` unless a scheme is set in code, the project file or `?theme=`; the admin "Colour scheme" setting defaults to "Follow the system", and "Light" pins the light scheme

### Upgrading to 0.1.0rc12

- Requires panel-material-ui 0.17.0 or newer, panel-agents 0.1.0 or newer, panel-reactflow 0.6.0 or newer, panel-tiles 0.6.0 or newer and param 2.5.0 or newer. These are all final releases, so pip no longer needs `--pre` to install panel-flowdash
- `DashboardOps.node_output` on a node whose async output is computing, or that is downstream of one, raises `OutputUnavailable` with `status="pending"` instead of returning the previous value; `await ops.settled()` first. The synchronous `ops.preview(yaml)` reports a scratch dashboard's async nodes as `pending` rather than `ok` with their defaults, and `ops.preview_async(yaml)` waits for them. The agent's `add_node`, `set_config`, `connect` and `disconnect` tools wait up to `DashboardOps.settle_timeout` (10 s) for the edited node and what it feeds, and `replace_dashboard` for the whole dashboard

### Upgrading to 0.1.0rc11

- The private `panel_flowdash.selection._LINKS` is now a weak set of the linked components rather than a mapping to their links, which live on the component; call `release_links(component)` to unlink one

### Upgrading to 0.1.0rc10

- Requires panel-agents 0.1.0rc1 or newer
- Components registered with `sidebar=True` render in a controls bar above the tiles, and `FlowDashApp` no longer copies them into the page sidebar. Above the tiles and above the Report, the global filters and the controls share one wrapping row, aligned on the inputs' middle line. Embedders who place `FlowDash.sidebar` themselves set `FlowDash(controls_bar=False)`
- A dashboard's top bar has a Dashboard/Report switch, Ask and Edit in view mode, and the same switch with the Dataflow/Layout/Split tabs and Ask in edit mode. In view mode Ask docks the Explore feed left of the dashboard or the report, which stay on screen, resizable by its right edge; in edit mode it opens the assistant's drawer, and on dashboards in the rail layout it takes the place of the top bar's Assistant button. Each mode keeps its own Ask: Done brings the feed back only if it was open before edit mode, and closing the assistant's drawer in view mode leaves Ask as it is shown. Both resize from 320 px to half the window and keep to half the window as it narrows. On phones Ask in the More actions menu shows the feed in place of the dashboard. Share is an edit action
- Below 768 px the controls sidebar starts collapsed to a narrow strip and opens over the grid instead of beside it, closing again on Escape or a tap outside it
- The agent's `arrange_layout` tool is now `arrange_tiles`; `dashboard_toolset(["arrange_layout"])` still selects it and `DashboardOps.arrange_layout()` still works. The default agent instructions gain rules about the report, titles, the filter bar and templates, plus a line, only when it applies, listing the request's refused or failed steps not yet redone or saying that a dashboard the assistant made has unsaved changes, which changes the fingerprint of agents built with them
- `/dashboards` is the launcher's route, so a `SidebarSection` with `route="dashboards"` or a route under `dashboards/` is refused at startup with a `ValueError`. Give such a section another route
- A `PermissionError` a component raises, or an error raised `from` one, now reads as Restricted on every surface without its message, unless its `errno` is an OS error such as `EACCES`, which stays an ordinary failure. Raise another exception type for an error whose message viewers should see
- A `confirm()` replaced by another dialog before it was answered now calls `on_cancel(None)` instead of neither handler, so an `on_cancel` must accept `None` as its event
- Embedders who serve `FlowDashApp` with their own route dict instead of `FlowDashApp.build_routes` add `"/dashboards"` with the same factory as `"/"`, or the Dashboards rail entry leads to a missing page

### Upgrading to 0.1.0rc9

- Requires Panel 1.11.0 or newer. Panel 1.11.0 pre-releases, which rc8 accepted, are no longer supported. The `mcp` extra adds pydantic-ai's MCP client to connect the assistant to MCP servers
- A dashboard's top bar has a Dashboard/Report switch, Ask and Edit in view mode, and the same switch with the Dataflow/Layout/Split tabs and Ask in edit mode. In view mode Ask docks the Explore feed left of the dashboard or the report, which stay on screen, resizable by its right edge; in edit mode it opens the assistant's drawer, and on dashboards in the rail layout it takes the place of the top bar's Assistant button. Each mode keeps its own Ask: Done brings the feed back only if it was open before edit mode. Both resize from 320 px to half the window and keep to half the window as it narrows. On phones Ask in the More actions menu shows the feed in place of the dashboard. Share is an edit action
- Adding an answer from Ask in view mode hands it to the assistant: edit mode opens on the Layout tab with the new tile marked and scrolled into view, and the assistant's drawer beside it with the new node mentioned in its input, so the next instruction is about it. A notice offers one-step Undo, which takes the add back and returns to view mode, until the dashboard changes again. On phones the drawer would cover the tile, so the notice opens it instead. Explore and the assistant keep separate conversations
- The assistant's drawer sits beside the page from 600 px up, where it used to cover the page below 1200 px, so the edit bar and its Done stay in reach; and in the rail layout the side sheet of Inspect and "How was this made?" opens below the top bar, whose actions it no longer covers
- The tile grid lays tiles out in rows, left to right in order, instead of moving a later tile up into any gap it fits. A saved layout with room left in an earlier row keeps that room, so the tile that used to fill it moves down and the page can get taller. Dragging a tile drops it in front of or after the tile under the pointer, and widening a tile in a full row narrows the tile to its right
- Edge transforms gain a `group` step and a `size` aggregate. rc8 and earlier cannot read an edge that uses them and keep it unwired, as they do any edge they cannot restore
- The agent's `arrange_layout` tool is now `arrange_tiles`; `dashboard_toolset(["arrange_layout"])` still selects it and `DashboardOps.arrange_layout()` still works. The default agent instructions gain rules about the report, titles, the filter bar and templates, which changes the fingerprint of agents built with them

### Upgrading to 0.1.0rc8

- Requires panel-material-ui 0.17.0rc3 or newer and panel-reactflow 0.6.0b9 or newer. The `secrets` extra (cryptography, keyring) is needed to store provider keys encrypted from the admin view; without it keys can only be `${VARIABLE}` references. Report exports as HTML and Markdown need no extra (charts become placeholders without vl-convert); the `export` extra (vl-convert-python, python-docx, nbformat) adds chart images, Word and notebooks, and PDF needs the `pdf` extra (weasyprint) or Playwright with Chromium
- The inspector shows a connected input as a summary of what it carries instead of its repr, and holds a node's settings only: its spec, a code field or a spec dict, is edited in the code panel, under the canvas or in the sidecar's Spec tab, opened from the edit button on the node's header in the sidecar or on its card (in Layout, in windows under 960px and on phones it is always the Spec tab). Code edits there are applied on Run, not on blur; a spec dict is shown as a form, as YAML (1.2) or as JSON, and runs on change by default, with the result marked while it does not match the draft
- The inspector, the Layout tab's layout panel and the edit-mode "How was this made?" sheet are one sidecar with Settings, Spec, Data, Tile and History tabs in Dataflow, Split and Layout; Description and Remove sit in its header and menu, and "How was this made?" in edit mode is its History tab. Below 1600 px the sidecar and the assistant drawer share one slot, so opening one folds the other
- Inspecting outputs opens a side sheet from the tile's Inspect action instead of a dialog behind an info button. A sheet still open when Edit is pressed hands over to the sidecar's History tab (or Data for an inspect sheet)
- Links in rendered Markdown open in a new tab, so following one no longer leaves the dashboard
- A tile whose view takes its height from the tile, such as a container-sized Vega-Lite chart, is shown 360 px tall within its size hints while its layout entry has no height, instead of collapsing; the height is not saved unless someone resizes the tile
- Dashboards can hold global filters, in `DashboardModel.filters` and a top-level `filters` key of YAML files (`column`, `label`, `widget`, `value`, `exclude`); only a filter's starting value is saved. `DashboardStore` adds a `filters_json` column on open. rc3 to rc7 refuse YAML files that have a `filters` key, and a server running rc7 or earlier drops a dashboard's filters when it saves to a JSON folder store and leaves a SQLite store's filters out of step with its edits
- Stores gain `set_owner(dashboard_id, owner)` for the admin view's Change owner (memory, SQLite and JSON folder stores; `BaseDashboardStore` refuses it)
- The agent's `arrange_layout` tool is now `arrange_tiles`; `dashboard_toolset(["arrange_layout"])` still selects it and `DashboardOps.arrange_layout()` still works. The default agent instructions gain a rule about the report, which changes the fingerprint of agents built with them
- `FlowDash.__panel__()` returns a panel-material-ui `Fullscreen` wrapper around the editor; `editor._view` is still the editor's column inside it

### Upgrading to 0.1.0rc7

- Requires ruamel.yaml 0.18 or newer
- The inspector shows a connected input as a summary of what it carries instead of its repr, and holds a node's settings only: its spec, a code field or a spec dict, is edited in the code panel under the canvas, opened from the inspector's Edit button (in windows under 960px the inspector keeps the code snippet with its dialog and the spec form). Code edits there are applied on Run, not on blur; a spec dict is shown as a form, as YAML (1.2) or as JSON, and runs on change by default, with the result marked while it does not match the draft
- Only one agent edit runs on a dashboard at a time: a drawer request and an Explore "Add to dashboard" wait for each other (up to 3 minutes per call), and the waiting surface says what it is waiting for. Explore answers are built beside the dashboard, so asking in Explore never waits, and edits by hand never wait
- Inspecting outputs opens a side sheet from the tile's Inspect action instead of a dialog behind an info button, and the sheet closes when the mode changes
- New global keyboard shortcuts apply outside text fields and dialogs: Ctrl/Cmd+K, `/`, `?`, R, E and Esc, and Ctrl/Cmd+S saves in edit mode instead of opening the browser's save dialog. Escape also dismisses the Load dashboard file, Clear canvas and unsaved-changes dialogs, where dismissing means Keep editing. In edit mode Escape closes one thing at a time: an open menu or dialog, then focus in the code panel, then the selection, and leaves edit mode only when nothing is open
- A dashboard can hold a report, the dashboard read as a document of headings, prose with live `{{ node.port }}` values, nodes, groups and questions, kept in `DashboardModel.report` (nodes by instance id) and in a top-level `report` key of YAML files. `DashboardStore` adds a `report_json` column on open. rc3 to rc6 refuse YAML files that have a `report` key, and a server running one of them drops the report from a dashboard it saves to a JSON folder store, and leaves a SQLite store's report out of step with its edits

### Upgrading to 0.1.0rc6

- Requires panel-agents 0.1.0b13 or newer
- The inspector shows a connected input as a summary of what it carries instead of its repr, and holds a node's settings only: its spec, a code field or a spec dict, is edited in the code panel under the canvas, opened from the inspector's Edit button (in windows under 960px the inspector keeps the code snippet with its dialog and the spec form). Edits there are applied on Run, not on blur
- Collapsing a node card is view state: it no longer marks the dashboard unsaved or adds an undo step, and the collapsed state is still saved with the dashboard's next save
- Text typed without quotes into an untyped input is read as that string and shown without quotes (`TX`, not `'TX'`); text that would read back as another value, such as `12` or `None`, keeps its quotes
- Explore asks an agent of its own, separate from the drawer's assistant, so a question shows only where it was asked; `FlowDashApp(explore_agent=False)` turns asking in Explore off. The dashboard's other turns, including questions asked in Explore with earlier releases, sit in a collapsed "Earlier requests and edits" entry at the top of its feed, and with Explore available the drawer's assistant answers data questions in text and adds nodes only when asked
- Only one agent request edits a dashboard at a time: a request in the other surface reads freely, but its edits wait until the first request ends (up to 3 minutes per call), and its surface says what it is waiting for. Edits by hand never wait
- Below 600 px the top bar stays one row: the mode toggle, Refresh, Full screen, the edit tabs, Settings, Discard and Done move into its More actions menu
- New global keyboard shortcuts apply outside text fields and dialogs: Ctrl/Cmd+K, `/`, `?`, R, E and Esc, and Ctrl/Cmd+S saves in edit mode instead of opening the browser's save dialog. Escape also dismisses the Load dashboard file, Clear canvas and unsaved-changes dialogs, where dismissing means Keep editing

### Upgrading to 0.1.0rc5

- Requires panel-material-ui 0.17.0rc1 or newer, panel-agents 0.1.0b10 or newer and panel-reactflow 0.6.0b7 or newer
- Node cards no longer show a value's repr: an opaque output is named by its type, and a node with several outputs previews the one picked on its card instead of always the first
- The inspector shows a connected input as a summary of what it carries instead of its repr, and a code field as a five-line read-only snippet whose Edit button opens the code panel under the canvas (or a dialog in windows under 960px and in view mode). Code edited there is applied on Run, not on blur
- Description, "How was this made?" and Remove moved from the inspector body into its header and its menu

### Upgrading to 0.1.0rc4

- Requires Python 3.12 or newer, Panel 1.11.0rc0 or newer, panel-agents 0.1.0b9 or newer, panel-reactflow 0.6.0b6 or newer and panel-tiles 0.6.0b2 or newer, and now also numpy and markdown-it-py
- Dashboard tiles are framed (`tile_cards=True`) and have no title row (`tile_titles=False`). Both are dashboard settings, so each dashboard can change them in its settings dialog once it is saved; `FlowDash(tile_cards=..., tile_titles=...)`, or `editor_options` in `FlowDashApp`, sets the default for dashboards that have not saved them. The built-in Divider and Heading are unframed whatever the setting (`@register(framed=False)`), and each tile's Frame option in the Layout tab overrides both
- Dashboards record their turns (each request to the assistant, and each batch of manual edits between requests) and the turn that created each node. The dashboard model is at version 4 with `DashboardModel.turns`, `DashboardItem.origin`, `DashboardModel.parameters` and `DashboardModel.groups`; dashboards saved by rc2 and earlier (version 3) load and are migrated, and models from pre-releases load too; `DashboardStore` adds a `turns_json` column to existing databases on open, and older dashboards load without turns. Custom stores should persist `turns` and each item's `origin`, as `to_dict`/`from_dict` do
- Nodes can be grouped on the Dataflow canvas: select several and choose Group in the inspector. A group is a frame that can be collapsed into one node showing the ports its connections cross, and expanding it pushes the nodes beside and below it aside. `FlowDash` gains `group_nodes`, `ungroup`, `rename_group`, `collapse_group`, `expand_group` and `groups`, `DashboardOps` and the assistant gain `group_nodes` and `ungroup`, and YAML files hold them in a top-level `groups` with a node `group`. `DashboardModel.groups` holds them; `DashboardStore` adds a `groups_json` column on open. Requires panel-reactflow 0.6.0b5 or later.
- Dashboards can declare parameters: named config fields to run them again with other values, with a contract a component can declare (`register(contract=...)`) that checks a bound value before anything changes and names the nodes it would break. `FlowDash` and `DashboardOps` gain `declare_parameter`, `remove_parameter` and `bind_parameters`, and `panel_flowdash.parameters` has `bind_document` for runs without an editor and `parameters_schema` for a binding form. `DashboardModel.parameters` holds them; `DashboardStore` adds a `parameters_json` column on open. YAML files hold them in a top-level `parameters`
- Dashboards can be written as YAML files (`flowdash: 1`), see the Dashboard YAML Format reference. Files from older pre-releases still load
- Every edit becomes a version of the dashboard's edit history, which the store keeps per dashboard: `DashboardStore` adds a `dashboard_history` table to existing databases on open and `JSONFolderDashboardStore` writes a `.history` folder. Custom stores keep it by implementing `load_history`, `append_history`, `replace_history` and `delete_history`, and undo works within a session without them. The assistant's chat shares the history's `RunState`, and its edit tools no longer publish versions of their own while the history is on

### Upgrading to 0.1.0rc3

Installation. panel-flowdash requires Python 3.11 or newer; Python 3.10 is no longer supported. panel-agents is always installed, while the `agent` extra still adds pydantic-ai for the assistant.

Look and defaults. Dashboards saved with rc2 load unchanged, but several defaults changed and the editor was redesigned, so they look and behave differently:

- `FlowDashApp.nav_variant` (and `flowdash serve --nav-variant`) defaults to `"rail"`: a navigation rail, a breadcrumb with a dashboard switcher and a Ctrl/Cmd+K search. Set `nav_variant="right"` to keep the rc2 drawer; `"left"` and `"menubar"` work as before
- Dashboard tiles are framed (`tile_cards=True`) and have no title row (`tile_titles=False`). Both are dashboard settings, so each dashboard can change them in its settings dialog once it is saved; `FlowDash(tile_cards=..., tile_titles=...)`, or `editor_options` in `FlowDashApp`, sets the default for dashboards that have not saved them
- Components registered with `sidebar=True` render in a controls bar above the tiles, and `FlowDashApp` no longer copies them into the page sidebar. Embedders who place `FlowDash.sidebar` themselves set `FlowDash(controls_bar=False)`
- The floating editor toolbar is replaced by a dashboard bar with separate view and edit modes (Edit, Done, Discard, Save). The Preview switch is gone, since view mode is the preview; the `preview`, `toolbar` and `toolbar_extra` parameters keep working
- Port popups on the wiring canvas open on click (`FlowDash.popup_trigger="click"`); set `popup_trigger="hover"` for the rc2 behaviour. Node configuration moved from a popup into a persistent inspector, and nodes no longer embed their live views
- Inspecting outputs opens a side sheet from the tile's Inspect action instead of a dialog behind an info button
- The canvas minimap is off when the editor opens and is toggled from the status bar; it can no longer be turned on by default
- Dashboard titles, descriptions, tile titles, share names, data column names and error messages are shown as plain text: Markdown and HTML in them are no longer rendered. Component titles, port labels and docstrings written in code render as before
- Settings and sharing are one Dashboard settings dialog. Saving it saves the dashboard immediately, and turning on "Everyone can view" drops the explicit Can view entries on save
- New global keyboard shortcuts apply outside text fields and dialogs: Ctrl/Cmd+K, `/`, `?`, R, E and Esc, and Ctrl/Cmd+S saves in edit mode instead of opening the browser's save dialog.
- The `complex_dataflow` example's assistant panel starts closed and opens from the top bar

Permissions. Deployments with authentication should review these:

- Without `admin_groups`, only a dashboard's owner can administer it (rename, delete, share, and edit unless shared with edit rights); in rc2 anyone who could see a dashboard could. Auth-less deployments are unaffected. With OAuth, configure `admin_groups`, and note that dashboards created before OAuth was enabled belong to the server account and can only be administered by an admin group
- Listings and `can_edit_model` check rights through `BaseDashboardStore.can_administer_model`, so a store subclass that only overrides `can_administer` should override `can_administer_model` as well
- Editors without admin rights can no longer rename, delete or share, and an edit link opened by a viewer falls back to view mode
- Component `allow_*` / `deny_*` rules and `authorize` callbacks now also apply in the editor: refused components are left out of the palette, `FlowDash.add_component` raises `PermissionError`, and saved items using them load as locked placeholders that are saved back unchanged. Components without rules stay usable under `default_allow = False`. `authorize_component` is set by `FlowDashApp` and is refused in `editor_options`; override `FlowDashApp._can_use_component` instead
- Importing a dashboard file never adds or changes a component the user may not use, and Download writes such items as a `flowdash:restricted` stand-in with only their id and position and none of their edges
- `FlowDash` has a new `authorize_dashboard` hook that `save()`, reload and discard check against the stored dashboard's current rules, so someone whose edit rights were revoked while the dashboard was open can no longer save it. Like `authorize_component`, it is set by `FlowDashApp` and refused in `editor_options`
- With `inspect_outputs` on, viewers only get Duplicate and Download on dashboards that allow `viewers_can_inspect`, since a copy would otherwise give them inspect rights. `FlowDashApp._dashboard_actions` takes a new `can_copy` keyword
- `Permission` gains `allow_edit_users` and `allow_edit_groups`, and `Permission.is_empty` counts them
- `make_authorize_callback(..., denied_route=...)` returns a redirect URL instead of `False` for refused requests; without `denied_route` it behaves as before

Stores and saved data:

- Dashboards record their turns (each request to the assistant, and each batch of manual edits between requests) and the turn that created each node. The dashboard model is at version 4 with `DashboardModel.turns` and `DashboardItem.origin`; `DashboardStore` adds a `turns_json` column to existing databases on open, and older dashboards load without turns. Custom stores should persist `turns` and each item's `origin`, as `to_dict`/`from_dict` do
- The dashboard YAML format is at version 2 (`flowdash: 2`), with top-level `turns` and a node `origin`. Version 1 files still load; files are written as version 2, which older releases refuse
- Saved items and edges that cannot be restored (a missing or failing component, a renamed port, a type that no longer fits) are kept as placeholders and saved back unchanged instead of being dropped with a warning. Remove them in the editor to delete them
- `BaseDashboardStore.find_by_id_or_title(ref)` became `find_by_id_or_title(ref, identity=None, *, default_allow=True)`. Custom stores that override it must accept the new arguments, or `FlowDashApp` raises `TypeError` when `home_dashboard` is set
- Stores declare `BaseDashboardStore.random_ids` (default `True`; `False` for `JSONFolderDashboardStore`, whose ids are title slugs). When ids can be guessed, a dashboard the user may not open gets the same not-found page as a missing one instead of naming its owner, so a custom store with guessable ids should set `random_ids = False`
- `save_dashboard` raises `DashboardConflictError` when the model's `revision` is stale. Custom stores should store and check `DashboardModel.revision` the same way; a store that ignores it stays last-writer-wins
- SQLite databases gain `settings_json` and `revision` columns, added automatically on open; the migration is one-way, so back up a database you may want to open with rc2 again. JSON dashboard files gain `settings` and `revision` and keep unresolved items, and on Windows a `.flowdash.lock` file appears in the folder
- `tile_layout` and `responsive_layouts` entries are keyed by `instance_id`. Layouts saved by rc2 are mapped by position on load and saved in the keyed form from then on, which rc2 cannot read back correctly
- Exported dashboard files no longer contain `dashboard_id`, `user_id`, `permission` or `revision`, and `DashboardModel.from_dict` rejects a non-string `dashboard_id`, `user_id` or `title`
- The `format` edge transform caps the width at 1000 and the precision at 100; saved edges above those load as unresolved

Serving and API:

- `flowdash serve` reads every `FlowDashApp` option it supports from the project's `__init__.py` and exits with an error naming the attribute when a value is invalid. `__init__.py` now runs after the registry scan, and passing `--db-path` while the project defines `store` is an error
- `ComponentSpec`, `InputPort` and `PanelAppMetadata` gained fields in the middle of their argument lists (`max_size` and `min_size` before `config`, `handles_failures` before `parameter`, and `placeholder`, `handles_failures`, `aliases` and `port_aliases`). Pass their arguments by keyword
- The `default_size`, `min_size` and `max_size` hints of `@register` take `{"width": ..., "height": ...}` in pixels; the old `{"w", "h"}` keys never had an effect and are ignored with a warning
- The private `_on_action_edit`, `_on_action_rename`, `_on_action_delete` and `_on_action_create` methods of `FlowDashApp` were removed in favour of `_on_dashboard_action`
- A Viewer component receives a new input inside `pn.io.hold()`, so the whole downstream cascade reaches the browser as one patch. Intermediate updates a component makes during the cascade, such as a progress message, are no longer shown separately
- With pandas older than 3 and copy-on-write off, the built-in transforms copy their input frame on every hop so edges never share a mutable frame

### 0.1.0rc0 to 0.1.0rc2

These versions had no upgrade notes.

</details>
