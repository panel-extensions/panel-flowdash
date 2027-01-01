# Serve a Project

The `flowdash serve` command scans a project directory, discovers components
and pages, and launches a Panel server with all routes configured.

---

## Basic usage

```bash
flowdash serve my_project/
```

This:

1. Imports `my_project/` as the package `flowdash_ns.<namespace>` (see
   [Namespaces](register-components.md#namespaces)), or as the package
   `--package` names
2. Scans subdirectories for modules with `@register`-decorated `app` exports
3. Builds the component registry and specs
4. Opens the asset store, `my_project/assets.db` unless the project defines a
   [`store`](#custom-dashboard-store)
5. Serves the app on port 5006. Open `http://localhost:5006` locally. To
   listen only on the local machine, pass `--address 127.0.0.1`.

The homepage (`/`) shows Browse, the launcher, unless the project sets a
[home dashboard](#homepage-dashboard) or [Ask on the homepage](#ask-on-the-homepage),
in which case Browse opens at `/?view=browse` (and `/browse` redirects there).
Browse lists every asset the person
may open, dashboards, [reports](persist-dashboards.md#reports) and, with
[chats](#sidebar-sections) on, their chats. Its header names the page, counts
the assets and holds **New**: a blank dashboard, a blank report, a chat, a
dashboard from a template, or an imported file. Under it, the toolbar has a
search, kind chips showing how many there are of each, an owner filter
(Anyone, Me, Shared with me) when the list holds both your assets and
others', sorting by last edit or name, and a grid or list view. Cards show a
thumbnail of the asset, its kind, when it was last edited and, when owners
or sharing differ between cards, who owns it and how it is shared. A card
opens on click; its ⋮ menu offers only what your access allows: edit,
rename, duplicate, share, download or delete. Below the assets are the
project's code pages. An empty project says so in one line, with New where
it always is.

![Browse showing the three dashboards and two pages of Wind Energy Explorer](../assets/images/launcher.png)

---

## CLI options

```bash
flowdash serve --help
```

Every option is listed in the [Command Line reference](../reference/generated/cli.md).
Besides Panel's own server options (port, address, OAuth, `--num-procs`,
`--dev`, `--warm`, `--plugins`, `--static-dirs` and the rest), FlowDash adds
`--db-path`, `--package`, `--project`, `--component-library`,
`--agent-model`, `--title`, `--home-dashboard`, `--nav-variant` and
`--admin-link`, each explained in the sections below.

`--title`, `--home-dashboard` and `--nav-variant` can also be set in the
project's `__init__.py` (see [Project configuration](#project-configuration)).
A flag given on the command line takes precedence over the module attribute.
`flowdash serve` changes into the project directory before Panel starts, so a
relative path given to an option such as `--static-dirs assets=./assets` is
resolved against it; `--project FILE` is resolved against the directory you
run the command from.

---

## Development mode

```bash
flowdash serve my_project/ --dev --port 8080
```

With `--dev`, the server reloads automatically when source files change.

---

## Custom database location

By default, the asset database is `assets.db` inside the project directory.
Override this for shared deployments:

```bash
flowdash serve my_project/ --db-path /var/data/flowdash.db
```

A project folder that still has a `dashboards.db` from before dashboards
became assets, and no `assets.db`, keeps using it with a warning until 0.2.0;
rename the file or pass `--db-path dashboards.db`.

---

## Custom dashboard store

To keep dashboards somewhere other than SQLite, define `store` in the project's
`__init__.py`. It can be any `BaseAssetStore`, such as a folder of JSON
files that lives with the project:

```python
# my_project/__init__.py
from pathlib import Path

from panel_flowdash import JSONFolderAssetStore

store = JSONFolderAssetStore(Path(__file__).parent / "dashboards")
```

See [Persist dashboards](persist-dashboards.md) for the available stores.
Passing `--db-path` as well is an error, since the two would disagree about
where dashboards live.

---

## Homepage dashboard

By default the homepage (`/`) shows the launcher listing the saved dashboards
and the project's pages. To land users directly on a specific dashboard
instead, pass `--home-dashboard` with either its id or its title:

```bash
flowdash serve my_project/ --home-dashboard "Sales Overview"
```

The dashboard is resolved by id first, then by title. Titles are only unique
per user, so a title prefers the current user's own dashboard, then the most
recently updated one they may open. Once dashboards with that title belong to
more than one user, the title is ambiguous: other users get the launcher grid
and an error is logged asking you to configure the dashboard by id, so that
nobody can replace the homepage by creating a dashboard with the same title.
Prefer an id whenever users can create dashboards. If it cannot be found, or
the current user is not authorized to view it, the homepage falls back to the
launcher grid. With a home dashboard, Browse opens at `/?view=browse`, which the
breadcrumb and command palette open, and `/browse` redirects there so older
links keep working. `/dashboards` opens the Dashboards asset page.

---

## Ask on the homepage

`FlowDashApp(home="explore")` (or `home = "explore"` in `__init__.py`) makes the
homepage a place to ask about the project's data. Home shows a composer
holding the data as chips and the Explore view's model picker, suggested
questions as cards, the person's recent chats and a "Your data" card. An
**Ask | Browse** switch at the top of Home shows Browse, every asset with the
kind chips, in place of Ask; the choice is in the URL (`/?view=browse`), so a
reload or a shared link keeps it, and `/browse` redirects there. Without a
model Home shows Browse with no switch.
`home="explore"` turns on [chats](#sidebar-sections).

Asking makes a chat named after the question and continues on its Explore view
at `/asset/<id>`, where the question is asked. Hooks fill the page; without
them it shows no chips, no suggestions and no "Your data" card:

```python
# my_project/__init__.py
from panel_flowdash import DataAction, DataChip

home = "explore"

def data_chips(identity):
    return [DataChip("duckdb:turbines", "turbines", group="Wind"),
            {"id": "csv:prices", "label": "prices"}]

async def suggest_questions(chips):
    return [
        {"text": "Which manufacturers built the most turbines?", "columns": ["t_manu"]},
        "How has capacity changed over time?",
    ]

def open_upload(app):
    ...  # e.g. open the host's own upload dialog

add_data = DataAction("Add a file", open_upload)
```

`data_chips` lists the data as chips; the chips of a group, e.g. a source's
tables, share one chip ("luad · 11 tables") that opens a list of them to pick
from. All of the data is picked at first, and narrowing it down picks some
chips ("luad · 3 of 11 tables"). `suggest_questions` is called again whenever
the chips picked change, with an empty list while all of the data is picked.
`add_data` is an action shown after the chips. `data_overview` fills the
"Your data" card; `flowdash serve` does not read it from `__init__.py`, so pass
it to `FlowDashApp(data_overview=...)` in an app you build yourself. A plain
function hook runs on a worker thread, so it must be thread-safe (a shared
database connection needs a cursor per call); make it `async` to run it on the
event loop instead. What each hook receives and returns is in the
[FlowDashApp Parameters](../reference/generated/app-parameters.md#data_chips)
and [Host Hooks](../reference/generated/hooks.md#ask-home) references.

Without a model there is nothing to ask with, so Home shows no composer, chips
or suggestions and opens on Browse. Admins also get a **Set up a model** card
above it that opens Admin › AI. Earlier chats stay readable under Chats; for
someone with no chats who is not an admin, Chats leaves the rail.

The chips picked when asking are stored on the chat as its scope, which the
Explore agent is told and tools read as `ctx.deps.scope`; FlowDash does not
enforce it, see [Scope and sharing](../concepts/scope-and-sharing.md#scope-which-data-a-question-is-about).

### The chat page

A chat reads as one document: a column 960 pixels wide, centred, with the
composer pinned at its foot. Above it, the chat's own bar has its title
(the pencil renames it), how many answers it has and when it was last asked,
**Make a dashboard** and a menu with Rename, what was made from the chat and
Delete chat. A chat has none of a dashboard's chrome: no Edit, Refresh or full screen. On a phone the bar is a back button,
the title and the menu, which then also offers Make a dashboard.

Each question is a bubble with its time, and follow-ups stack below it as
turns, with a divider between them. A new question moves to the top of the
view and its answer fills in below it. At desktop width, **In this chat**
lists the answers to the right of the column, marks the one in view, and
scrolls to the one clicked.

Under each question, a work log says in one line how long the agent worked
and what it did, from its tool calls ("Worked for 4.9 s · 7 steps · looked at
turbines, drew a chart"). A step that failed or was refused stays pinned under
that line with its reason. Opened, the log has one short row per step in plain
words, with what the step touched and its time; the latest six show and
"N earlier steps" folds the rest above them. A row opens to the step's
arguments and SQL. The model and the number of model calls sit at the log's
foot, with **Show model calls** (tokens and cost per call) and **Open the
trace**. Tokens and cost are not shown under answers otherwise. While an
answer is made, the log is open with the steps live and the time so far, a
dashed placeholder marks where the answer will land, and the send button is a
Stop button.

An answer is a card with a title, a caption ("13 rows · from turbines · line
chart") and Chart, Data and SQL tabs (Number for a KPI). Data shows the answer
node's first table with readable headers and formatted numbers, and SQL shows
the query with Copy SQL and where it ran. Two hooks on the feed
(`FlowDash.explore_feed`) let a host fill them in: `ExploreFeed.column_labels`
is called with a column name and returns a label for the Data tab, or None to
keep the default, and `ExploreFeed.open_sql` is called with the query and the
node that runs it and adds **Open in the SQL editor** to the SQL tab.

Between the answers and the composer sit two things that wait for you,
so they never scroll out of view:

- **The pending dock** holds what the running answer waits on: an approval
  when an approval rule holds a tool call, such as an MCP tool's (see the
  [Explore feed](enable-the-agent.md#ask-and-explore)), or a question the
  agent asks, answered by picking an option or typing in the composer. Several waiting items show
  one at a time, oldest first.
- **The notice stack** holds the latest answer's notices with their actions
  until the next question is asked, while the answer keeps a one-line marker
  of each. A follow-up typed while an answer is made waits there as a
  "Next: …" row, whose **Edit** puts it back in the composer and whose ×
  drops it, and is asked once the answer is done. A run that stopped with an error is a notice that says whether
  anything in the chat changed and offers **Retry**, **Retry with another
  model** and **Show details**. States that last while they hold, such as a
  model's limit or fallback or an MCP server waiting for sign-in, are rows
  of the stack too.

The composer has the chat's scope as a chip, with the `data_chips` hook's
chips to add and the ones in the scope to take out. Hosts describe their own
tools' steps with `panel_flowdash.agent.register_step_text`, and add a notice
to the stack with `register_chat_notice`, for example that the
data asked about is outside the chat's scope, with **Add … to this chat**
(`add_to_scope`, which also points out the scope chip) and **Ask in a new
chat** (`new_chat`). Other notice actions go to a handler registered with
`register_notice_action`. A notice hook that accepts `tool_call_id`,
`run_id` or `feed` gets the call's id, the answer's top-level run (the id
notice action handlers get) and the `ExploreFeed` showing it. A host that
records a refusal while its tool runs keys it by
`panel_agents.current_tool_call_id()` and looks it up by `tool_call_id`, so
an identical refusal in another session never lands in this chat; `feed` is
for reaching the session's UI or state. To show a notice outside a tool
call, a host calls `ExploreFeed.notices.show(id, notice, group=...)` and
removes it with `ExploreFeed.notices.clear(id)`. The steps of an earlier
session's answers are not stored, so a reopened chat shows its questions and
answers without them.

#### Show a view beside an answer

To let someone inspect a source or attach a file without leaving the chat,
configure the session's `ExploreFeed` before displaying it. For example, in
an app factory, after creating `app`:

```python
import panel as pn

feed = app.editor.explore_feed
attach = pn.ui.IconButton(icon="attach_file", aria_label="Attach file", margin=0)


def choose_file(event):
    picker = pn.ui.FileInput(sizing_mode="stretch_width")
    feed.open_inspector(picker, title="Attach file")


attach.on_click(choose_file)
feed.configure_chat(inspector=True, composer_action=attach)
```

The host handles the file and decides what goes into the next question.
`composer_action` accepts a Panel control and appears only in writable chats.
Either option works on its own. For example, a notice action can call
`feed.open_inspector(view, title="Source")` without adding a composer button.
If you set up the controls in `configure_layout`, check `if not feed.chat_configured:`
first. The hook runs on every navigation, but the controls belong to the session.

FlowDash places the view by the room the page has, never your code. When
the chat can spare a column, the inspector takes the outline's place: drag
the divider or focus it and use the arrow keys to resize. In a smaller
window it is a panel over the chat with a scrim; click the scrim to dismiss
it. On a phone it fills the screen, with a back arrow, and Android's Back
closes it too. In a dashboard's Ask panel the view opens beside the panel.
In every layout, use **Close inspector**, press Escape inside the view, or
call `feed.close_inspector()`. On a phone's full-page Ask, the view fills the
screen the same way.

FlowDash draws the inspector's header. `open_inspector` takes `caption=` for
a line above the title and `actions=` for buttons beside **Close inspector**,
each an `InspectorAction(icon, label, callback)` from
`panel_flowdash.ui`. On a phone the first two stay buttons and,
from four actions on, the rest go into a menu; a third action alone stays a
button. The menu leaves out disabled actions:

```python
from panel_flowdash.ui import InspectorAction

feed.open_inspector(
    view,
    title="Source 1 of 2",
    caption="Orders report.pdf",
    actions=[
        InspectorAction("chevron_left", "Previous source", show_previous),
        InspectorAction("chevron_right", "Next source", show_next),
        InspectorAction("open_in_new", "Open in Data", open_in_data),
        InspectorAction("download", "Download", download),
    ],
)
```

With `inspector=True`, pass `on_open(view)` and `on_close()` to `configure_chat`
to track replacements and release resources. Leaving the chat, ending the
session or calling `ChatPolicyApp.clear_private_chat()` with a chat policy
clears the view. Check access before showing content, including after any
asynchronous work.

`DataChip` also accepts an optional host-defined `kind` and Material `icon`,
for example `DataChip("may", "May", kind="file", icon="description")`.
Both follow the chip in the chat's scope. A single selected chip shows its
icon in the composer. Older chips keep the default data icon.

### From a chat to dashboards and reports

A chat's answers are not on any dashboard or report until someone adds them.
On a chat's answer, **Add to…** asks where to, in three groups: New
(a new dashboard or a new report, titled from the question), the person's
most recently changed dashboards they may edit, and their recent reports
they may edit. The chat remembers the last pick (in its settings, under
`add_target`) and offers it first next time. The answer is copied the same
way **Add to this dashboard** copies it inside a dashboard's own Explore view, with
the nodes it is built from, reusing those the target already has, and the
target is saved at once. On a dashboard the answer gets a tile; on a report
it gets a block at the end of the report document. The card then offers
**Open dashboard** or **Open report**.

**Make a dashboard**, at the top of a chat, picks some of its
answers (those already added somewhere, else all) and makes one new
dashboard or report from them, titled from the chat. A dashboard is laid out
like the assistant lays out a dashboard; a report shows a block per answer,
in the order picked. The chat stays as it was and links to what was made
from it (kept under `made_dashboards`). Nothing in a chat becomes visible to
anyone else except by being copied onto a dashboard or report they can open.

A chat stores its answers on itself, as the nodes of its own graph (never
laid out as tiles) with the turns that made them, as each request ends.
Opening the chat again rebuilds them, so their queries run again and show
current data, and their cards can be added to dashboards as before. An
answer whose component is gone or fails to load says so on its card.

---

## Running as a module

You can also run FlowDash without the entry point script:

```bash
python -m panel_flowdash serve my_project/
```

---

## Lazy loading and warm start

By default, page and component modules are imported lazily, on the first visit
to that page or on first open of the component editor. This keeps startup fast
even when individual modules have heavy dependencies.

Pass `--warm` to import all modules at startup instead:

```bash
flowdash serve my_project/ --warm
```

Import errors are logged as warnings; they do not abort startup.

### Showing a dashboard's tiles as they load

A dashboard opened in view mode first shows its saved layout with a placeholder
in each tile. Its components then run, and the tiles show their views together,
so the page is laid out once. A dashboard with one slow query would then show
only placeholders until that query finishes, so the hold ends after
`load_hold_deadline` seconds, counted from the start of the load (2 by default):
the tiles whose views are ready show them at once, and each other tile shows its
view as soon as its component finishes.

```python
# my_project/__init__.py
load_hold_deadline = 0.5  # 0 shows each tile as soon as it is ready; None always waits
```

---

## Project initialization file

If `my_project/__init__.py` exists, it is executed during server startup,
before Panel launches. Use it for any
pre-configuration that the rest of the project depends on:

```python
# my_project/__init__.py
import os
import panel as pn

os.environ.setdefault("DATABASE_URL", "postgresql://localhost/mydb")

# Register Panel extensions needed by your components (e.g. tabulator, vega, deckgl).
# FlowDash only calls pn.extension() with notifications enabled by default,
# so any additional extensions must be loaded here.
pn.extension("tabulator", "vega", sizing_mode="stretch_width")
```

The file runs as the init of the project's package, `flowdash_ns.<namespace>`,
with `my_project/` as the working directory, so `from ._helpers import x`
imports `my_project/_helpers.py`. A project served with `--package` is
imported as that package instead, see below.

---

## Project configuration

After executing `__init__.py`, `flowdash serve` passes these module attributes
to `FlowDashApp`, each documented in
[FlowDashApp Parameters](../reference/generated/app-parameters.md). All are
optional, and a name that is missing or set to `None` keeps its default,
except `load_hold_deadline = None`, which disables the deadline:

`add_data`, `admin_hidden_sections`, `admin_link`, `admin_section_redirects`,
`agent`, `agent_approval_rules`, `agent_authorize`, `agent_model`,
`agent_model_settings`, `agent_models`, `agent_sensitive_components`,
`agent_starters`, `breakpoints`, `chats`, `component_libraries`,
`configure_layout`, `controls_position`, `data_chips`, `database_url`, `deliveries`,
`editor_class`,
`editor_options`, `header_layout`, `home`, `home_dashboard`,
`include_builtin_components`, `load_hold_deadline`, `mcp_secret_env_vars`, `mcp_servers`,
`mcp_stdio_commands`, `mcp_stdio_env`, `nav_variant`, `notifications`,
`page_options`, `propagate_failures`, `schedule_reports`, `sections`, `settings_class`,
`suggest_questions`, `title`, `tool_authorize`, `trusted_proxies` and
`user_groups_of`.

`store` is read too, see [Custom dashboard store](#custom-dashboard-store), and
so are the authorization names `group_claims`, `group_map`, `unmapped_groups`,
`entra_graph`, `group_header`, `user_groups`, `resolve_groups`, `admin_groups`
and `default_allow`, see
[Manage Permissions](manage-permissions.md#project-level-configuration). Any
other `FlowDashApp` parameter, such as `comments`, `audit_sink`, `data_overview`
or `explore_agent`, is not read from `__init__.py`: set it on `FlowDashApp` or
`FlowDashApp.build_routes(...)` in an app you serve yourself.

Serve `build_routes` on every subpath, with the trailing-slash redirect:

```python
import panel as pn

from panel_flowdash.app import FlowDashApp
from panel_flowdash.routing import trailing_slash_redirect

pn.serve(
    FlowDashApp.build_routes("my_project"),
    subpaths=True,
    extra_patterns=[trailing_slash_redirect()],
)
```

```python
# my_project/__init__.py
import param

from panel_flowdash import DashboardSettings, JSONFolderAssetStore


class SalesSettings(DashboardSettings):
    currency = param.Selector(default="EUR", objects=["EUR", "USD", "GBP"])


store = JSONFolderAssetStore("dashboards")
settings_class = SalesSettings
propagate_failures = True
editor_options = {"popup_trigger": "hover"}
title = "Sales"
```

`SalesSettings` adds a dashboard-wide setting; see
[Add your own settings](dashboard-settings.md#add-your-own-settings).

Each value is checked against the matching `FlowDashApp` parameter at startup,
and a value of the wrong type stops the server with an error naming the
attribute. `editor_options` and `page_options` are shared by every session, so
create any Panel objects they would hold in an `editor_class` subclass or in
`configure_layout` instead. `sidebar` and `contextbar` are not read for the same
reason; set them from `configure_layout`.

## Serving several apps in one process

One `pn.serve` can serve several projects, each as its own FlowDash app on its
own path. Pass each app's path as `mount` (`/a`, or `/w/sales`, with no trailing
slash) and the server's prefix, if any, as `url_prefix`:

```python
import panel as pn

from panel_flowdash.app import FlowDashApp
from panel_flowdash.routing import trailing_slash_redirect

pn.serve(
    {
        **FlowDashApp.build_routes("sales", mount="/a"),
        **FlowDashApp.build_routes("ops", mount="/b"),
    },
    subpaths=True,
    extra_patterns=[
        trailing_slash_redirect(),
        *FlowDashApp.oauth_patterns("sales", mount="/a"),
        *FlowDashApp.oauth_patterns("ops", mount="/b"),
    ],
)
```

Every page, link and Back or Forward step of a session stays under its app's
path, so `/b/dashboards` opens the dashboards of `ops`. Sign-in is shared, but
each app decides who gets in on its own path: someone invited only to `sales`
opens `/a` and sees `ops`'s "not invited" page on `/b`. Page permissions apply
per app too. `oauth_patterns` serves the MCP OAuth routes of each app under its
path (`/a/oauth/start`), keeping each app's tokens in its own project. Two
apps with different projects on the same path refuse everyone there, as no one
can tell which project's invitations apply.

---

## The admin view

Admins get an Admin item at the bottom of the rail, which edits the
project file's settings (see the
[Project File reference](../reference/project-file.md#built-in-sections)).
An admin is a member of `admin_groups` or a user named in the project
file's `general.admins`, which admins can edit under Admin, General.
Without sign-in, admin rights apply only in a browser on the machine that
runs the server (see [Two ways of working](#two-ways-of-working)).

### Claiming a new project

While a project has no admin (no `admin_groups` and nobody in `general.admins`),
`flowdash serve` prints a link when it starts,
as Jupyter does:

```text
No one administers this FlowDash project yet. Open this link to become its admin
(valid until the server restarts):
    http://localhost:5006/admin#token=Xb3...
```

Whoever opens the link is added to `general.admins` (as `local:<account>`
without sign-in, `auth:<user>` with it) and is admin on every later start,
with no token. Without sign-in the link works only in a browser on the
server's machine. The token is new on every start, travels in the URL
fragment so it appears in no access log, and claims the project once: it is
refused once the project has an admin or `admin_groups`, even from a link
still in a console or log. See
[The admin token](../trust/security-model.md#the-admin-token) for how it is
handled.

To add an admin when the existing ones are away, restart with `--admin-link`,
which prints a link that adds one more admin, again once.
`FLOWDASH_ADMIN_TOKEN` fixes the token for scripted setups. Unlike the random
token it is the same after a restart, so it claims the project again on every
start until someone is recorded, and adds an admin on every start with
`--admin-link`: unset it once setup is done. Set `admin_link = False` in
`__init__.py` to turn the link off entirely.

### The setup wizard

When the admin link claims a project whose file has no settings yet, the
first admin lands in the setup wizard at `/admin/setup`, and so does an
admin by `admin_groups` or `general.admins` the first time they open such a
project at its home page; a link to any other page still opens that page.
It walks through
Welcome, Data (the served data folder, or the data sources an extension
such as Lumen adds), AI (a provider, its key and a model), Theme (colour,
title, logo and favicon), People (admins, `admin_groups` and `default_allow`) and
Review. Review shows what will be written to `flowdash.yaml`, line by line,
and nothing is written until you click Finish there; Cancel or Skip setup
leaves the file as it was. Each step can be skipped, and the wizard can be
opened again at any time from Admin, General.

The AI step writes the provider key as a reference to an environment
variable, such as `${OPENAI_API_KEY}`, unless you choose to paste a key,
which is then stored encrypted like one saved under Admin, AI. Once the key
can be read, the Model field suggests the chat models the provider lists for
it, newest first; you can still type any model id. Adding a model under
Admin, AI suggests the models of every provider with a key in the same way.

### Two ways of working

**Shared project, launched by each person.** The project folder lives in
version control or on a network drive and each person runs
`flowdash serve` on their own machine, without sign-in. Without sign-in
every visitor of a server is the account that runs it (its OS user name),
so `general.admins` names OS accounts, such as `local:philipp`.

Admin rights then apply only to a browser on the machine that runs the
server: a request whose client is a loopback address (`127.0.0.1` or
`::1`). A visitor from another machine never gets Admin, and the admin
link refuses them. Loopback includes everyone who reaches the port from
that machine: other OS users on it, and anyone with an `ssh -L` tunnel or
another port forward to it.

The client is the socket's peer, and headers are read from the request
the server received, never from the session token. A request that came
through a reverse proxy, i.e. carries `Forwarded`, `Via`, `X-Real-Ip`,
`Cf-Connecting-Ip`, `True-Client-Ip` or any `X-Forwarded-*` header, is
never local unless the proxy's address is listed in `trusted_proxies`.
Then the last address in `X-Forwarded-For` that is not a trusted proxy is
checked instead, so the proxy must set or append that header (nginx:
`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). A proxy
that only sets `X-Real-Ip` lets a client send its own
`X-Forwarded-For: 127.0.0.1`. With `127.0.0.1` in `trusted_proxies`, a
browser that connects to the server directly on that machine, without the
proxy, is refused too, since it sends no `X-Forwarded-For`.

Everything else is not a security boundary. Without sign-in, every visitor
from another machine is the server's account too: they own the dashboards
it made, match the rules that name it, and can use the assistant with the
project's model keys. Serve with sign-in for anything reachable from
other machines. Anyone who can edit the project file can also make
themselves admin. Never pass `--allow-websocket-origin=*`, which lets any
web page a local user opens, directly or through DNS rebinding, connect to
the server as that local browser, and set `BOKEH_SIGN_SESSIONS=yes` with a
`BOKEH_SECRET_KEY` so clients cannot make up their own session tokens.

**Deployed with sign-in.** Configure OAuth (Panel's `--oauth-provider`
options) and, if you like, `admin_groups`. The user who opens the admin
link is recorded by their sign-in name, as `auth:<name>`, and only they,
the other `auth:` users in `general.admins` and the members of
`admin_groups` get the admin view; `local:` entries and unprefixed names
from working without sign-in never match a signed-in user. Panel's `--basic-auth` with one
shared password does not count as sign-in here, since it accepts any user
name: admin rights then need a browser on the server's machine, as without
sign-in. Basic auth with a JSON file of users and passwords does count. The
link works from wherever it is opened, so it is also safe behind a proxy;
treat it like a password until it has been used.

### Turning kinds of asset off

Under Admin, General, **Assets** has a switch for each kind of asset:
chats, dashboards and reports, all on by default. At least one stays on.
Turning a kind off hides it everywhere for pages opened afterwards, and at
once for the admin who saved it: its rail destination, its chip on Browse,
its entry in New menus and the breadcrumb's menus, and the assistant's ways
of making one, such as the chat's Dashboard or Report choice, **New
report** under an answer's Add to, **Create report from this dashboard** and the
template tools. Without chats Home has nothing to ask with, so it shows
Browse without the Ask | Browse switch. A link to the kind's page, such as
`/reports`, or to one of its assets goes to Home, which says the kind is
turned off.

The assets themselves are kept: turning the kind on again lists them as
before. The switches are stored in the project file, so they can also be
set there:

```yaml
general:
  reports: false
```

---

## Serving a package

By default FlowDash imports `my_project/Analytics/chart.py` as the module
`flowdash_ns.<namespace>.Analytics.chart`. If the catalogue is also an
importable package, installed or with its parent directory already on the
path, its own code and tests import the same file as
`catalogue.Analytics.chart`. Python then holds two separate module objects for
one file, each with its own classes and module state.

Pass the package name with `--package` to make FlowDash use the package's names:

```bash
pip install -e .   # or put the directory containing catalogue/ on PYTHONPATH
flowdash serve path/to/catalogue/ --package catalogue
```

FlowDash then:

- names every module `catalogue.<Section>.<name>`, both when importing it lazily
  and on the served component's `__module__`
- imports the project's `__init__.py` as `catalogue` itself, so `store`,
  `settings_class`, `editor_class` and the rest of the
  [project configuration](#project-configuration) come from the same module the
  rest of your code imports

The package must resolve to the directory being served. If `catalogue` is not
importable, or imports from somewhere else (a stale install, say), `flowdash
serve` exits with an error naming both locations before starting the server.
Each section directory needs an `__init__.py` unless you rely on namespace
packages.

Plugins that live in the package are passed by their dotted name too:

```bash
flowdash serve path/to/catalogue/ --package catalogue --plugins catalogue.my_plugin
```

A bare `--plugins my_plugin` still imports, because Panel looks for plugins in
the working directory and `flowdash serve` changes into the project directory,
but it becomes a separate top-level `my_plugin` module rather than the
`catalogue.my_plugin` the rest of your code imports.

Programmatically, pass the same option to `FlowDashApp(project_dir=...,
package="catalogue")` or to `panel_flowdash.registry.build_registry(project_dir,
package="catalogue")`.

---

## Navigation

By default (`nav_variant="rail"`) the app shows a navigation rail on the left
with **Home**, **Dashboards**, **Reports**, **Components**, **Pages**
(a menu of the code pages the user may open), **Admin** for project admins and
**Help**, the item for the current route highlighted; [sidebar
sections](#sidebar-sections) add more (and **Chats** sits between Dashboards
and Reports when on). Collapse the rail with its button,
<kbd>Ctrl</kbd>+<kbd>\</kbd> (<kbd>⌘</kbd>+<kbd>\</kbd> on macOS) or
*Collapse navigation* in the command palette; FlowDash remembers the choice for
the person's next visit. On screens narrower than 600 px the rail moves into
the page's side drawer, which the menu button in the top bar opens, above any
sidebar content of the page.

### The breadcrumb

The top bar shows where you are as a breadcrumb starting at the top-level
destination: *Dashboards › Sales* for a dashboard, *Reports › Board deck* for a
report, *Admin › Permissions* in the admin view or *Pages › About the Data* for
a code page. Home itself has no trail, since the logo and the rail already go
there. Every routed label is a link, so <kbd>⌘</kbd>/<kbd>Ctrl</kbd>-click or a
middle click opens it in a new tab. The first segment opens a menu of the app's
top-level destinations (matching the rail's order, without Home or Help) to
switch between them, and an item's segment opens a menu of its siblings: a
dashboard lists the dashboards, a report the reports and a chat the chats, each
most recently edited first, and an admin section the admin sections in the side
nav's groups. The current row is marked; a menu of more than 8 rows opens with
a search field.

The breadcrumb is one tab stop. <kbd>←</kbd> and <kbd>→</kbd> move between its
segments, <kbd>Enter</kbd> follows one and <kbd>↓</kbd> or <kbd>Space</kbd>
opens its menu. In a menu <kbd>↑</kbd>, <kbd>↓</kbd>, <kbd>Home</kbd> and
<kbd>End</kbd> move, typing searches (or jumps to the first match in a short
menu), <kbd>Enter</kbd> opens the row, <kbd>Esc</kbd> closes it and
<kbd>←</kbd>/<kbd>→</kbd> move to the neighbouring segment's menu.

When the bar runs out of room the trail gives way in steps: middle segments
shorten to 8 characters, then fold into one *…* segment whose menu lists them,
then the current segment truncates, and finally the trail switches to its
compact form *‹ current*. Full names stay in tooltips and menus. On
screens narrower than 600 px, and in edit mode where the bar holds the editor's
tools, the trail uses that compact form directly: *‹* goes up one level and the
current segment opens its sibling menu. Full screen and kiosk links have no
breadcrumb.

With the default `header_layout="compact"` the top bar is the dashboard's
header too, so there is a single row above the tiles. Next to the title it shows an info button holding the
dashboard's description and a health chip ("9/9 up to date", or the number of
failed and waiting tiles), which opens the pipeline and a Show issues action.
Next to those sits a chip linking to the report made from the dashboard, if
there is one. On the right it has Ask, Edit, Refresh with the
auto-refresh period (its tooltip says when the dashboard was last refreshed),
Full screen and a menu of further actions. In edit mode the same row holds
the save state, **Dataflow**, **Layout**, **Show the dataflow beside**, Ask,
Settings, Share (for admins), Discard, Save and Done. The search field
shrinks to an icon button on a dashboard unless the window is very wide.

`header_layout="full"` gives the dashboard a row of its own under the top bar
instead, with the same actions on the right and, on the left, a large title over
the description, the health chip and when the dashboard was last refreshed. The
search field then keeps its full width. It takes about 80 px more above the
tiles, so it suits dashboards whose description should always be in view. Set
it for the whole app (also from a project's `__init__.py`), or per dashboard
with the *Header* choice in the dashboard's settings.

The other variants keep the earlier navigation: `left` and `right` dock a
navigation tree in a drawer on that side of the page, and `menubar` puts
*Navigate* and *Dashboards* menus in the page header. With these the dashboard's
title, health chip and actions sit in a row of their own above the tiles.

Whichever variant you use, anything that would throw away unsaved edits asks
first, listing what changed: opening another page or dashboard, choosing the
dashboard you are editing to return to view mode, or creating a new dashboard.
Reloading or closing the browser tab with unsaved changes makes the browser
ask before leaving.

The sidebar's menu button only appears when the sidebar has content, such as
items set through `configure_layout`. Components registered with `sidebar=True`
are shown with the dashboard's tiles (above them or in a panel to their left,
see `controls_position`), or in the sidebar when
`editor_options={"controls_bar": False}`.

### Search and shortcuts

The search field in the top bar, or <kbd>Ctrl</kbd>+<kbd>K</kbd>
(<kbd>⌘</kbd>+<kbd>K</kbd> on macOS) anywhere in the app, opens a command
palette. Typing filters dashboards the user can open, components (added to the
dashboard in edit mode, otherwise opening the component library), Inspect and
Expand for the current dashboard's tiles where the tiles offer them, and
actions such as Refresh, Edit dashboard, Save, Dashboard settings and switching
the theme. The arrow keys move through the results and <kbd>Enter</kbd> runs
one. Outside text fields these shortcuts also work, and <kbd>?</kbd> lists
them in the app:

| Key | Action |
|---|---|
| <kbd>R</kbd> | Refresh the dashboard, in edit mode or when its settings let viewers refresh it |
| <kbd>E</kbd> | Edit the dashboard, for users who may edit it |
| <kbd>F</kbd> | Show the dashboard in full screen, or leave it |
| <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>\</kbd> | Collapse or show the navigation rail |
| <kbd>Esc</kbd> | While editing, close what is open first: a menu or dialog, the focus on the code panel's buttons, then the selection (on the canvas or the layout grid); with nothing open, back to view mode (asks first when there are unsaved changes) |
| <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>S</kbd> | Save, in edit mode |
| <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>Z</kbd>, <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> | Undo and redo, in edit mode |
| <kbd>S</kbd> | Show the Dataflow canvas and the Layout grid side by side, or back to one tab, in edit mode |
| <kbd>/</kbd> | Search the component palette beside the canvas, opening it first if it is folded, in edit mode |
| <kbd>P</kbd> | Show or hide node previews on the canvas, in edit mode |
| <kbd>C</kbd> | Collapse or expand all nodes on the canvas, in edit mode |
| <kbd>?</kbd> | List the keyboard shortcuts |

### Full screen

To present a dashboard, or show it on a wall display, open it in full screen
with the full screen button in the dashboard bar, *Full screen* in
the command palette, or <kbd>F</kbd>. The tiles and the controls bar
then fill the screen, reflowed to its size, without the top bar, the
navigation rail or the dashboard bar. Moving the pointer, a tap or a key press
shows a small overlay in the bottom-right corner with the dashboard's health
and an exit button; it hides again, with the pointer, after a few seconds.
The overlay shows no title, but screen readers announce it with the
dashboard's title. Menus, dialogs such as Expand and Inspect, the command palette and
notifications show in full screen, in the current light or dark theme, and
auto-refresh keeps running. <kbd>Tab</kbd> moves through the dashboard only,
never into the page behind it. Leave with <kbd>Esc</kbd>, the browser's own
control, the exit button or <kbd>F</kbd>.

Full screen is part of view mode: it is not offered while editing, and
switching to edit mode or to another page leaves it.

Browsers only grant full screen in response to a click or key press, so a link
cannot open it. Add `?kiosk=1` to a dashboard's URL, for example
`/asset/<id>?kiosk=1`, to open it in the same layout covering the browser
window, which is what a wall display running the browser in its own kiosk
mode needs. <kbd>F</kbd> then switches to real full screen, and
<kbd>Esc</kbd> or the exit button returns to the normal page.

### Sidebar sections

When `nav_variant="rail"` (the default), the navigation rail and narrow-screen
drawer render registered `SidebarSection` entries in ascending `order`,
alongside the built-in Dashboards and Reports sections (and Chats when on).
Sidebar sections do not appear in the legacy `left`, `right`, or `menubar`
variants. Pass additional sections via `FlowDashApp(sections=[...])`, define
`sections = [...]` in the project's `__init__.py`, or call `app.add_section(...)`
at runtime. A section with the id of an existing one replaces it.

Every callback receives a `SidebarContext`. Its `ctx.is_admin` is cached per
session for showing or hiding UI; call `ctx.still_admin()` before performing a
privileged write or admin action so revoked permissions take effect
immediately. Give a section its own URL prefix with `route` and `view` so
FlowDash serves `/<route>` and `/<route>/...` directly without registering
pages under Pages:

```python
import panel as pn

from panel_flowdash import SidebarAction, SidebarItem, SidebarSection

BRIEFINGS = {"q4": "Q4 Revenue Summary"}


def list_briefings(ctx):
    return [
        SidebarItem(title=title, url=f"/briefings/{slug}", subtitle=ctx.user.user)
        for slug, title in BRIEFINGS.items()
    ]


def briefing_view(ctx, path):
    if not path:
        return pn.pane.Markdown("## All briefings")
    return pn.pane.Markdown(f"## {BRIEFINGS.get(path, path)}")


def create_briefing(ctx):
    slug = f"b{len(BRIEFINGS) + 1}"
    BRIEFINGS[slug] = f"Briefing {slug.upper()}"
    ctx.refresh()
    ctx.navigate(f"/briefings/{slug}")


briefings = SidebarSection(
    id="briefings",
    label="Briefings",
    icon="assessment",
    order=10,
    route="briefings",
    view=briefing_view,
    items=list_briefings,
    new_action=SidebarAction(label="New briefing", action=create_briefing),
    visible=lambda ctx: ctx.is_admin or "analysts" in ctx.user.groups,
)
```

A section with `route` and `view` and no `items` or `new_action` (such as a
Data catalog) links directly to `/<route>` in the rail and drawer. Pass routed
sections to `FlowDashApp.build_routes(sections=...)` or define `sections` in
the project's `__init__.py` so direct loads and browser reloads resolve; a
routed section added later with `app.add_section()` works for in-session
navigation only and returns 404 on reload. A section with a navigation of its
own, such as a list of its pages beside the content, should keep one page per
session and have `view` update it for the path and return it again: FlowDash
keeps a page it is handed again mounted, so moving between the section's paths
swaps only what changed instead of drawing the whole page anew. Between its own
paths a section gets no loading placeholder either, so a slow `view` should show
its progress in the page. Section items are cached per refresh; call
`app.refresh_sections(section_id=None)` (or `ctx.refresh()`) after changing
them.

The breadcrumb names a routed section by its `label`, linked to its landing
route, and an item from `items` after it. A section with places of its own
below its route, say a Data section with sources, tables and metrics, names
them with `crumbs(ctx, path, query)`, which gets the path below `/<route>` and
the query string and returns the segments that follow the section's, the
current page last. Give a segment `items` to let it switch between its
siblings:

```python
from panel_flowdash import BreadcrumbItem, BreadcrumbSegment


def data_crumbs(ctx, path, query):
    pages = [
        BreadcrumbItem("Tables", "/data", icon="table_chart", meta="11"),
        BreadcrumbItem("Metrics", "/data/metrics", icon="functions", meta="6"),
    ]
    if not path.startswith("metrics"):
        return [BreadcrumbSegment("Tables", "/data", "table_chart", pages)]
    trail = [BreadcrumbSegment("Metrics", "/data/metrics", "functions", pages)]
    if name := path.partition("/")[2]:
        metrics = [BreadcrumbItem(m.title, f"/data/metrics/{m.name}") for m in list_metrics()]
        trail.append(BreadcrumbSegment(name, f"/data/metrics/{name}", "functions", metrics))
    return trail


data = SidebarSection(
    id="data", label="Data", icon="storage", route="data", view=data_view, crumbs=data_crumbs
)
```

The row whose `url` is its segment's own is marked as the current one, and
rows with a `group` are listed under that heading. Every field, the reserved ids and routes, and the
`SidebarContext` members are in the [Host Hooks reference](../reference/generated/hooks.md#sidebar).

A built-in Dashboards section (`id="dashboards"`, `order=0`) appears in the rail
right after Home. Clicking it opens `/dashboards`, the same page as Browse with
only dashboards listed and no kind chips, where **New dashboard** makes a blank
dashboard and its arrow offers **From a template** (when templates are enabled)
and **Import a file**. A dashboard opens at `/asset/<id>`.

`FlowDashApp(chats=True)` adds a built-in Chats section (`id="chats"`, `order=1`)
in the rail after Dashboards. Clicking it opens `/chats`: the same page as Browse
with only the signed-in person's chats and no kind chips or owner filter,
each card showing its latest question, a glimpse of its latest answer, the
data it is scoped to, how many answers it keeps and when it last changed,
with Rename and Delete in its menu. **New chat** goes to Home to ask. A chat opens at
`/asset/<id>` on the Explore view. Chats are private to their owner and never
shared, see [Chats](persist-dashboards.md#chats). The section is off by
default, so plain FlowDash shows no Chats entry.

A built-in Reports section (`id="reports"`, `order=2`) appears in the rail by
default after Dashboards and Chats. Clicking it opens `/reports`, the same page with only the
[reports](persist-dashboards.md#reports) the person may open, where
**New report** makes one and its arrow imports one from a file. A report opens at `/asset/<id>` on the report editor.

---

## Page-aware sidebar and contextbar

`FlowDashApp` exposes two `sidebar` and `contextbar` parameters whose contents
are prepended to the app's own sidebar and navigation contextbar. To populate
them differently depending on which page is being served, define a
`configure_layout` function in the project `__init__.py`:

```python
# my_project/__init__.py
import panel as pn


def configure_layout(app, content, route):
    """Set sidebar/contextbar contents for the page currently being served.

    Called on every navigation with:
      app     - the FlowDashApp instance (set app.sidebar / app.contextbar)
      content - the resolved view for this route (page, editor, gallery or launcher)
      route   - the current pathname, e.g. "/", "/components", "/asset/<id>"
    """
    if route.startswith("/asset/"):
        app.sidebar = [pn.ui.Typography("Dashboard tools", variant="overline")]
        app.contextbar = []
    else:
        app.sidebar = []
        app.contextbar = []
```

FlowDash looks the function up by name after executing `__init__.py`, so the
name must be exactly `configure_layout`. It runs once per navigation, just
before the main area is rendered, and is responsible for both slots: whatever
you assign to `app.sidebar` / `app.contextbar` replaces the previous page's
contribution, so clear a slot by assigning `[]`. Exceptions raised by the hook
are logged and do not break navigation.

When the app has a contextbar, the top bar gets a button to open and close it.
It starts closed (`contextbar_open=False`), so an assistant or other side panel
in the contextbar is there when the user wants it rather than taking space on
every page. Set `app.contextbar_open` in the hook only to open it deliberately.

The `route` argument distinguishes the built-in routes (`/` for the homepage,
including `/?view=browse`, `/components` for the component gallery,
`/asset/<id>` for a saved dashboard, report or chat) from page routes
(`/<Section>/<name>`). Use `content` when the sidebar needs to reach into
the rendered view itself.

---

## Project structure requirements

```
my_project/
    __init__.py             # optional startup hook and project configuration
    SectionA/
        __init__.py         # optional
        component1.py       # must export `app`
        component2.py
    SectionB/
        page1.py
    .hidden/                # ignored (starts with .)
    _private/               # ignored (starts with _)
```

Each Python file must export an `app` attribute decorated with `@register`.
Files starting with `_` are skipped. Directories starting with `.` or `_` are
skipped.
