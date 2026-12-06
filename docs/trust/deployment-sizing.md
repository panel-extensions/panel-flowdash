# Deployment Sizing

FlowDash runs on Panel's server: one process runs every session it serves on
a single event loop, so one process uses about one CPU core. You scale by
running more processes. This page gives the numbers to plan with; the steps
are in [Deploy for Many Users](../how-to/deploy-for-many-users.md).

---

## Users per process

<!-- TODO(LD2, T463): replace the numbers in this section with the rerun of
the load test against current main, and keep them in step with
how-to/deploy-for-many-users.md#how-many-processes. -->

In a load test of the `energy_transition` example, with people opening a
dashboard, changing filters, opening the report and asking a question
answered by a scripted model:

| Active users | Processes | First render p50 | Filter change p50 / p95 | CPU |
|---|---|---|---|---|
| 5 | 1 | 5.2 s | 0.85 s / 1.6 s | 72% of a core |
| 10 | 1 | 8.5 s | 1.2 s / 6.1 s | 89% |
| 25 | 1 | 18.9 s | 3.3 s / 17.7 s | 91% |
| 25 | 3 | 9.1 s | 1.7 s / 4.9 s | 228% |

Plan on **one process per 5 to 8 active users**, and at most one process
per CPU core. "Active" means clicking, filtering or asking at the same time,
not everyone with a tab open. Components that do heavy work on the event
loop lower that number, so measure your own project; the full table, the
method and a harness are in
[How many processes](../how-to/deploy-for-many-users.md#how-many-processes)
and [Load-test your project](../how-to/deploy-for-many-users.md#load-test-your-project).

Model latency is not in these numbers: the Ask turn used a model that held
2 seconds per request. A real model adds its own time, but waiting for it
does not use the server's CPU.

## Memory

A process starts at about 0.5 GB and grows by about 40 MB per open session
in the same test, reaching 1.5 GB with 25 sessions. Your components' data
comes on top: a dataset a component loads into memory is held once in every
process, and a copy made per session is held per session. A project with
large in-memory data can run out of memory before it runs out of cores. See
[Memory](../how-to/deploy-for-many-users.md#memory).

## One host

Several processes on one machine can share the project directory and its
SQLite store, forked with `--num-procs` or started behind a sticky-session
proxy. FlowDash's tests run six processes writing at once and check that no
dashboard, chat, turn, spend entry or audit line is lost or torn, and that
a monthly limit holds (`tests/test_multiprocess_storage.py`). On a laptop
SSD the stores kept up with hundreds to thousands of writes a second, far
more than people make; see
[One host or several](../how-to/deploy-for-many-users.md#one-host-or-several).

Sessions are not shared: a browser must stay on the process that built its
page, so a proxy must route by a sticky cookie or the client's address. The
models, spend limits and theme are read once per process, so restart every
process after changing them.

## Several hosts

SQLite, the spend ledger and the audit log rely on one machine's file
locks, so `assets.db`, `.flowdash/usage.json` and `.flowdash/audit.jsonl`
must not be shared between machines or put on a network share. FlowDash has
no server-database store yet. Spreading a project over several machines
means implementing `BaseAssetStore` on a shared database (see
[Persist Dashboards](../how-to/persist-dashboards.md)), and accepting that
spend limits and the audit log then count per host, unless the audit log
goes to one place through `audit_sink`.

## A starting point

| Active users at once | Setup |
|---|---|
| Up to about 5 | One process |
| Up to about 30 | One host, 4 to 6 processes behind a sticky-session proxy, a core each |
| More | A larger host with more processes, or several hosts with a shared-database store you provide |

Plus the model provider's own rate limits, which the spend limits do not
replace, and any MCP `stdio` servers, which run as subprocesses of each
process that uses them.
