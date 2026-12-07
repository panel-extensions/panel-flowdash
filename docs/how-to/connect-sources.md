# Let Admins Connect Data Sources

An admin can connect a database, a warehouse or a file from the admin view,
without editing YAML or code: Admin, Sources lists the connected sources and
opens a Connect a source dialog. panel-flowdash ships no database drivers, so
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
from panel_flowdash import FlowDashApp
from panel_flowdash.sources import SourceRegistry


class Sources(SourceRegistry):
    allowed_env = ["FLOWDASH_SOURCE_*"]

    def kinds(self):
        return [postgres]

    def sources(self):
        return [...]  # ConnectedSource for each, with status, tables and who added it

    def disconnect(self, name, person=None):
        ...

    def used_by(self, name):
        return [...]  # e.g. the titles of the dashboards that read it

    def check(self, name):
        ...  # test it again with its stored credentials


FlowDashApp(registry=..., source_registry=Sources())
```

The Sources section reads `kinds` and `sources` in a worker thread when it
opens and after each action, never while the admin types, but keep them
cheap: report each source's status as last found and leave querying the
database to `check`. `disconnect`, `used_by` and `check` are optional: without `disconnect` and
`check` the list does not offer them, and the disconnect confirmation lists
the dashboards, reports and chats that read the source (see
[See What Uses a Source, Table or Asset](lineage.md)) and adds what
`used_by` returns. A `ConnectedSource` with `editable=False`, such as
one set up in code, is listed without Edit and Disconnect.

Every field of these classes is in the
[Host Hooks reference](../reference/generated/hooks.md#data-sources).

Only admins see the Sources section, and every test, connect, edit, check
and disconnect checks again on the server that the person is still an admin.
Each is recorded in the audit log as a Source entry naming the source, its
kind and whether it worked, never its values.
