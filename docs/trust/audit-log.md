# Audit Log

FlowDash keeps one append-only log of what the agents did, what people
approved and which data sources were queried, with who did it, on which
asset and when. It is implemented in `panel_flowdash.audit`; the admin view
reads it in Admin, Audit (`panel_flowdash.admin.audit`). How to turn it on
in code is in [Audit log](../how-to/enable-the-agent.md#audit-log).

---

## What is recorded

Every entry has `time` (UTC, ISO 8601), `kind`, `person`, and the asset open
at the time as `asset` (its id), `asset_title` and `asset_kind`. The rest
depends on the kind:

| Kind | Recorded when | Fields |
|---|---|---|
| `approval` | Someone approves, denies or revokes a call that needed approval, from the assistant, Explore or a Tool node | `tool`, `decision`, `decided_by`, `reason`, `args` (as approved, or as asked when denied); for an agent also `edited` (whether the arguments were changed) and `run`, for a Tool node `node` and `standing` |
| `tool_call` | A tool call of an agent or a Tool node ends | `tool`, `status` (`success` or `failed`, and `denied` for a Tool node), `args`; for an agent also `run`, for a Tool node `node`, `seconds` and the `error` or `reason` |
| `model_call` | A model request ends, from an agent, a Model node or a decision provider reporting through its context | `model`, `status`, `input_tokens`, `output_tokens`, `cost_usd`; `run` for an agent, `node` for a node |
| `data_access` | A component reports a query with `record_data_access(source, table, ...)` | `source`, `table` and whatever names the component passes, never rows |
| `review` | An editor gives a verdict on a decision a gate held for review | `decision`, `details` |
| `source` | An admin tests, connects, updates, checks or disconnects a data source in Admin, Sources | `action`, `source`, `source_kind`, `status` |

Before an entry is written, its fields go through `panel_flowdash.audit.redact`:
values under a key that names a credential (`password`, `api_key`,
`Authorization`, `cookie`, `private_key`, ...) become `***`; URL passwords,
bearer tokens, PEM private keys, AWS access key ids and the values of the
server's secret-named environment variables are masked inside text; text is
cut to 300 characters; at most 50 items of a list or mapping are kept; and
an object that is not plain data is named by its type.

### What is not in it

- **Tool results and data rows.** An entry says that a tool ran or a table
  was queried, not what came back.
- **Queries a component does not report.** `data_access` entries exist only
  for components that call `record_data_access`; FlowDash cannot see a
  component's queries otherwise.
- **Page views.** When each asset was last opened is kept in
  `.flowdash/usage.json`, without the person.
- **Edits by hand.** A person's own edits are in each asset's edit history,
  with the turn that made them, not in the audit log.
- **Admin actions on assets and components** (share, change owner, prune
  history, delete, download, turn a component on or off) go to the admin
  log in `.flowdash/usage.json`, which keeps the last 500 and shows the
  latest in Admin, Assets.
- **Changes to the project file** made in the admin view (provider keys,
  MCP servers, setup) are written to the server log by the
  `panel_flowdash` loggers, naming who made them and never the key.

## Where it is kept

| Setup | Where |
|---|---|
| A project directory | `.flowdash/audit.jsonl` in it, one JSON object per line |
| No project directory, but admin settings saved to `flowdash.yaml` in the working directory | `.flowdash/audit.jsonl` beside that file |
| Neither | Memory only, the last 5,000 entries, gone when the server stops |
| `FlowDashApp(audit_sink=...)` | The path you give, or your callable, called with each entry as a dict |

Every process serving the project appends to the same file under a file
lock (`audit.jsonl.lock`), so lines from several processes stay whole. A
line left without its newline by a crash is closed by the next write, and
the reader skips it. A failed write is logged and never stops the run or
query that caused it.

A callable sink is the way to send the log to your own log store or SIEM.
Define it once at module level: a new function per app makes a new log,
and the admin view then lists only the entries since the server started.

The file is append-only by convention, not tamper-evident: anyone with
write access to the project directory can change it. Restrict that
directory to the server's account, or ship entries elsewhere as they are
written with `audit_sink`.

## Retention

FlowDash never deletes or rotates the audit file; it grows until you act.
Entries are small (a few hundred bytes), but a busy project should rotate
it, for example with `logrotate` and `copytruncate`, or archive and empty
it while the servers are stopped. The admin view only reads the latest
5,000 entries, and its table shows the newest 200 that match the filters.

Copying `audit.jsonl` at any time gives a consistent copy, since it only
grows. See [Storage](../concepts/storage.md#backups).

## Reading and exporting

Admin, Audit lists the log newest first and filters it by person, asset,
kind, tool and time (any time, the last 24 hours, 7 days or 30 days). It
checks that the reader is still an admin before it reads.

**Export CSV** downloads every entry the filters keep, read from the whole
file, with the columns `time`, `kind`, `person`, `asset`, `asset_title`,
`asset_kind`, `tool`, `decision`, `status`, `model`, `source`, `table`, and
`details` holding the entry's other fields as JSON. A cell starting with
`=`, `+`, `-`, `@`, a tab or a carriage return is prefixed with `'`, so a
spreadsheet does not run text a model or a dataset chose as a formula.

For anything beyond that, the file is JSON Lines and reads directly:

```python
import pandas as pd

log = pd.read_json("my_project/.flowdash/audit.jsonl", lines=True)
```
