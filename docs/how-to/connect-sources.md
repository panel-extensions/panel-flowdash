# Let Admins Connect Data Sources

An admin can connect a database, a warehouse or a file from the admin view,
without editing YAML or code: Admin, Sources lists every source the app
reads and opens a Connect a source dialog. panel-flowdash ships no database drivers, so
the kinds of source and what connecting one means come from the host app: it
gives `FlowDashApp.source_registry` a `SourceRegistry`. Without one the
Sources section is not shown. Lumen provides a registry for its sources.

---

## 1. Describe a kind of source

A `SourceKind` declares its form as a JSON schema and two functions. The
secret fields are marked `"writeOnly": true`: the dialog shows them as
password fields, never fills them in again and clears them when the source
is connected or the dialog closes.

```python
from panel_flowdash.sources import SourceCheck, SourceKind

POSTGRES_SCHEMA = {
    "type": "object",
    "properties": {
        "host": {"type": "string", "title": "Host", "description": "e.g. db.example.com"},
        "port": {"type": "integer", "title": "Port", "default": 5432},
        "database": {"type": "string", "title": "Database"},
        "user": {"type": "string", "title": "User"},
        "password": {"type": "string", "title": "Password", "writeOnly": True},
    },
    "required": ["host", "database", "user", "password"],
}

postgres = SourceKind(
    name="postgres",
    label="PostgreSQL",
    schema=POSTGRES_SCHEMA,
    test=test_postgres,        # SourceRequest -> SourceCheck
    connect=connect_postgres,  # SourceRequest -> ConnectedSource
    missing=None if has_driver() else "needs the psycopg package",
)
```

A property may have `title`, `description`, `type` (`string`, `integer`,
`number` or `boolean`), `default`, `enum` or `oneOf` of `{const, title}` for a
choice, `format: "textarea"` for multi-line text such as a key file, and
`x-when: {"auth": "key_pair"}` to ask for it only while another field has that
value. A kind with `missing` set is listed as not available, with that reason.

`test` and `connect` receive a `SourceRequest`: the `kind`, the `name` the
admin gave, the form's `values` (typed per the schema, secrets as typed), the
`person`, whether they are `signed_in` and, when an existing source is edited,
`replaces`, its name. A
secret left empty while editing is missing from `values`: keep the stored
one. `request_values` gives `test` the values to try, with `${VARIABLE}`
references read from the environment and the stored secrets of the source
being edited, without storing anything (see below). Either function may be
async; a plain function runs in a worker thread.
`test` returns a `SourceCheck(ok, message, tables)`; `connect` adds the source
for every session, keeps it and returns a `ConnectedSource`, or raises
`SourceError` with a message for the admin. The dialog only connects details
whose test passed.

## 2. Keep the credentials encrypted

The registry keeps its sources, but never a secret in plain text.
`store_values` encrypts each secret field with FlowDash's secret store, the
one Admin, AI keeps provider keys in (`FLOWDASH_SECRET_KEY`, the keyring or
the key file, with the `secrets` extra), and `resolve_values` reads them back
when the app starts again. Pass the request's `signed_in`, so with sign-in a
secret is only stored with `FLOWDASH_SECRET_KEY` set.

```python
from panel_flowdash.sources import public_values, resolve_values, store_values

stored = store_values(
    POSTGRES_SCHEMA, request.values, signed_in=request.signed_in,
    previous=kept.get(request.replaces), allowed_env=["FLOWDASH_SOURCE_*"],
)
values = resolve_values(POSTGRES_SCHEMA, stored, allowed_env=["FLOWDASH_SOURCE_*"])
form_values = public_values(POSTGRES_SCHEMA, stored)  # ConnectedSource.values
```

A secret typed as `${VARIABLE}` is kept as that reference, read from the
server's environment, only when the name matches `allowed_env`; otherwise it
is refused, so an admin cannot send the server's other secrets to a database
of their choosing. Set the same patterns as the registry's `allowed_env`:
the dialog then refuses any other reference, in any field, before `test` or
`connect` sees it, whatever the registry does with references itself. When
an admin switches a source to another way of signing in, the secret the form
no longer asks for is dropped rather than kept.

To test a request, resolve it without storing it:

```python
from panel_flowdash.sources import request_values

values = request_values(
    POSTGRES_SCHEMA, request.values, previous=kept.get(request.replaces),
    allowed_env=["FLOWDASH_SOURCE_*"],
)
```

## 3. Provide the registry

```python
from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.sources import SourceRegistry


class Sources(SourceRegistry):
    allowed_env = ["FLOWDASH_SOURCE_*"]

    def kinds(self):
        return [postgres]  # optional: without kinds the section only lists sources

    def sources(self):
        return [...]  # a ConnectedSource for every source the app reads

    def disconnect(self, name, person=None):
        ...

    def used_by(self, name):
        return [...]  # e.g. the titles of the dashboards that read it

    def check(self, name):
        ...  # test it again with its stored credentials


app = FlowDashApp(project_dir="my_project", store=AssetStore("my_project/assets.db"), source_registry=Sources())
```

The Sources section reads `kinds` and `sources` in a worker thread when it
opens and after each action, never while the admin types, but keep them
cheap: report each source's status as last found and leave querying the
database to `check`. `disconnect`, `used_by` and `check` are optional: without `disconnect` and
`check` the list does not offer them, and the disconnect confirmation lists
the dashboards, reports and chats that read the source (see
[See What Uses a Source, Table or Asset](lineage.md)) and adds what
`used_by` returns.

`sources` lists every source the app reads, not only those connected here,
so the admin sees them all. Give a source defined in code or the project
file `defined_in="code"` or `defined_in="the project file"`: it is listed
locked, its Added by column says "Defined in code" and hovering its lock
explains that it is changed there, not here. `editable=False` locks a row
too but only says "Managed by the app", so prefer `defined_in` when you
can say where the source comes from. Set `can_check=False` or
`can_refresh=False` on a source your `check` or `refresh` cannot handle to
hide those buttons for it. Project export and import see these sources as
well: an export lists them, and an import into an app that defines them
finds them instead of asking the admin to connect them.

Every field of these classes is in the
[Host Hooks reference](../reference/generated/hooks.md#data-sources).

Only admins see the Sources section, and every test, connect, edit, check
and disconnect checks again on the server that the person is still an admin.
Each is recorded in the audit log as a Source entry naming the source, its
kind and whether it worked, never its values.

A host app that connects sources from a dialog of its own can embed the
same form: `panel_flowdash.admin.sources.SourceForm(kind, values)` shows a
kind's fields with their `x-when` conditions, keeps secrets out of Panel's
debug log, and its `validated()` returns the values and the problems the
Sources section would show, with `${VARIABLE}` references limited to its
`allowed_env`. Pass `editing=True` when the form edits a stored source, so
an empty secret field keeps the stored secret, and watch its `changed`
event to follow the typing.

## 4. Report how fresh the data is

FlowDash shows when each source's data was last refreshed, warns on views
built on stale data and can refresh a source now or on a schedule. Your data
layer reports each refresh, of a whole source or of one table, from any
thread:

```python
from panel_flowdash.freshness import record_refresh

record_refresh("warehouse")                     # the whole source, now
record_refresh("warehouse", "orders", at=when)  # one table, at a known time
```

The times are kept in the server process, not stored, so report them again
at startup, e.g. from the modified time of the files a source loads
(`datetime.fromtimestamp(path.stat().st_mtime)`). A time without a time zone
is read as the server's local time. To let
admins refresh a source, implement `refresh` on the registry. It may be async
and receives the admin's name, or None for a scheduled refresh. Unless it
calls `record_refresh` itself, the time it finishes is recorded:

```python
class Sources(SourceRegistry):
    ...

    def refresh(self, name, person=None):
        ...  # reload the source's tables or clear its cache
```

Admin, Sources then lists when each source was refreshed (hover for its
tables and schedule) and offers Refresh now, which is recorded in the audit
log like the other actions.

Components say which data they read with a `__flowdash_reads__` method,
returning source names or `(source, table)` pairs. Every view downstream of
such a node shows a "Stale data" warning while the data is older than its
source's `stale_after`, in view mode too, and reports and exports add it to
the caption, as they do for other warning provenance (see
[Node Actions and Provenance](node-actions.md)):

```python
from panel.viewable import Viewer


class SQLNode(Viewer):
    def __flowdash_reads__(self):
        return [("warehouse", "orders")]
```

Set the limits and schedules per source in the project file; both are off
unless set:

```yaml
freshness:
  warehouse:
    stale_after: 6h     # warn on views reading data older than this
    refresh_every: 1h   # call the registry's refresh this often
```

A duration is a number followed by `s`, `m`, `h`, `d` or `w`. A source with no
recorded refresh is never shown as stale. A shown dashboard checks for stale
data once a minute. It reads the `stale_after` limits when the dashboard is
opened or edited, so a limit added to the project file shows on an open
dashboard from the next time it is opened.

The schedule runs on the event loop of each server process and starts with
the first session, so a server nobody has opened yet does not refresh; a
changed schedule takes effect with the next session. Each registry and
project file has its own schedules, so two apps served from one process keep
theirs apart, and the sessions of one app share them. Scheduled refreshes
run without an admin (`person=None`), so create the registry once, e.g. at
module level, and don't give it per-user credentials. FlowDash holds it
weakly: a registry built for each session refreshes only while that session
lives. A registry without `refresh` schedules nothing and logs one warning.

The refresh times go to the registry's `freshness_log`. Registries that set
none share the process's default log, which is right for one app per
process. When one process serves several apps whose sources may share a
name, give each app's registry a log of its own, so refreshing one app's
`sales` leaves the other's stale:

```python
from panel_flowdash.freshness import FreshnessLog


class Sources(SourceRegistry):
    def __init__(self):
        self.freshness_log = FreshnessLog()
```

`record_refresh` then writes to the log of the app it runs in: in a
session, in the registry's `refresh` and on a schedule FlowDash sets it.
Elsewhere, e.g. in a background job, record to the log directly
(`registry.freshness_log.record("sales")`) or wrap the call in
`freshness.use_log(registry.freshness_log)`.

With several processes or hosts behind a load balancer, each one refreshes on
its own schedule and keeps its own refresh times. Pass
`FlowDashApp(refresh_schedules=False)` on all but one of them, or refresh the
data from a job outside the app and have each process report the time with
`record_refresh`, e.g. from the data's own timestamp.
