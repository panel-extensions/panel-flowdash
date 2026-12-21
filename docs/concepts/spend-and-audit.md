# Spend and Audit

Every model call FlowDash makes costs money and touches data, so it is
counted and logged in one place each: the **usage ledger** keeps what was
spent, against the limits the admin set, and the **audit log** keeps what
happened, who did it and on which asset.

---

## What counts

The same models and limits apply everywhere a model is asked:

- the assistant's requests,
- Explore questions, on a dashboard, on the Ask home page or in a chat,
- Model nodes, in both Summarize and Decide mode,
- a host's decision provider answering a Decide node, through the context
  FlowDash hands it.

A request runs on a model the admin offered to the person (a model with
`groups` is only offered to their members) and its cost is added to the
ledger when it ends, a failed request's included.

## Limits

Each model in the project file's `ai` section can have:

- `monthly_limit`: US dollars per calendar month (UTC), for everyone together;
- `person_limit`: US dollars per month for each signed-in person;
- `fallback`: a model to use once either limit is reached, which can have a
  fallback of its own. When the chain runs out, the request is refused with
  a message saying so.

A limit is checked before a request starts, and the cost is only known when
it ends, so requests already running when a limit is reached still finish
and count. `person_limit` is only as strict as sign-in: without it, every
visitor counts as one person.

A Model node also has its own **cost cap per run**: a run estimated above it
is refused, and a multi-request run stops between requests once it passes
the cap. Only editors run Model nodes unless the dashboard lets viewers, who
then spend under their own limits.

Admin, AI shows each model's spend this month against its limit.

See [Project File](../reference/project-file.md#built-in-sections) and
[Spend and who may run a node](../how-to/model-nodes.md#spend-and-who-may-run-a-node).

## The audit log

One append-only log records, each with the person, the asset they had open,
its kind and the time:

| Kind | What |
|---|---|
| Approval | A decision on a call that needed approval, who made it and whether the arguments were edited |
| Tool call | An agent's tool call and its arguments |
| Model call | A model call, with the model and its tokens |
| Data access | A query a component reports running on a source: the source and the table |
| Review | An editor's verdict on a decision a gate held for review |
| Source | An admin testing, connecting, updating, checking or disconnecting a data source |
| Project | An admin exporting or importing the whole project |
| Feedback | A person rating a chat's answer, and an admin reviewing or exporting ratings |
| Schedule | An admin adding, changing, pausing, resuming or deleting a scheduled report or alert, or changing the email settings |
| Delivery | A scheduled report or alert sent, or sent now: the channel, the status and how many got it |

Arguments are kept with their credentials masked and long values cut short.
Tool results and data rows are never logged. Admins read the log in Admin,
Audit, filter it by person, asset, kind, tool and time, and export what the
filters keep as CSV. A host can send it elsewhere with `audit_sink`.

See [Audit log](../how-to/enable-the-agent.md#audit-log), and
[Audit log](../trust/audit-log.md) in Trust for what it leaves out and how
long it is kept.

## Where they are kept

Both are files in the project directory: `.flowdash/usage.json` for the
ledger and `.flowdash/audit.jsonl` for the log. Processes on one host that
share the directory update the ledger and append to the log under a file
lock, so limits count every process's requests and log lines stay whole.
An app with no project directory or project file keeps
the audit log in memory until it stops. See [Storage](storage.md).
