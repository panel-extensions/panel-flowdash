# Deploy for Many Users

One `flowdash serve` process runs every session on a single Tornado event
loop: building a dashboard, running its dataflow, serializing models and
streaming the assistant's answers all share one CPU core. This guide covers
how many processes to run, how to put them behind a proxy, which state the
processes share and how to load-test your own project.

---

## How many processes

In a load test of the `energy_transition` example, one process averaged
about 70% of a core at 5 active users and about 90% from 10 users on, with
every latency then growing with each added user. Three processes sharing
one project directory and one SQLite store served 25 users with no errors and
no code changes. The measurements are in
[Deployment Sizing](../trust/deployment-sizing.md#users-per-process).

Plan on **one process per 5 to 8 active users**, and at most one process per
CPU core. "Active" means people clicking, filtering or asking at the same
time, not everyone with a tab open. Components that do heavy work on the
event loop (large in-memory datasets, slow queries) lower that number, so
measure your own project (see [Load-test your project](#load-test-your-project)).

---

## Run several processes

A Bokeh session lives in the process that created it, and the browser keeps a
websocket open to it. There are two ways to run several processes.

### `--num-procs`

`flowdash serve` accepts Panel's server options, including `--num-procs`:

```bash
flowdash serve my_project/ --num-procs 4 --port 5006
```

The command builds the app once and forks that many workers, which share the
listening socket. It is the least setup, but:

- The operating system hands each connection to any worker, so a page request
  and its websocket can land in different workers. Bokeh then builds the
  session a second time in the worker that got the websocket, and the first
  copy is discarded unused. Pages still work, but some page loads cost twice
  the CPU.
- It needs `fork`, so it does not run on Windows. Leave out `--dev` and
  `--autoreload`: FlowDash still forks with them, but reloading is meant for
  a single development process.
- All workers run on one machine and restart together.

### Separate processes behind a sticky-session proxy

Start one `flowdash serve` per port, all on the same project directory:

```bash
for port in 5101 5102 5103 5104; do
  flowdash serve my_project/ --port $port \
    --allow-websocket-origin dashboards.example.com \
    --use-xheaders &
done
```

and put a reverse proxy in front that keeps each browser on one process. The
proxy must pass websocket upgrades through, and it must route a browser's page
request and its websocket to the same process, so use a sticky cookie or a
hash of the client address rather than round robin or least-connections.

With nginx, `ip_hash` keeps a client address on one process:

```nginx
upstream flowdash {
    ip_hash;
    server 127.0.0.1:5101;
    server 127.0.0.1:5102;
    server 127.0.0.1:5103;
    server 127.0.0.1:5104;
}

server {
    listen 443 ssl;
    server_name dashboards.example.com;
    # ssl_certificate ...

    location / {
        proxy_pass http://flowdash;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host:$server_port;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }
}
```

`ip_hash` sends everyone behind one NAT or corporate proxy to the same
process. If most users share an address, use a cookie instead, for example
nginx Plus's `sticky cookie`. A `hash $cookie_<name> consistent;` on a cookie
your login sets only spreads signed-in users: everyone without the cookie
hashes to the same process, so use it only when sign-in is required.

With Traefik, a sticky cookie on the service does the same (file provider):

```yaml
http:
  routers:
    flowdash:
      rule: Host(`dashboards.example.com`)
      service: flowdash
      tls: {}
  services:
    flowdash:
      loadBalancer:
        sticky:
          cookie:
            name: flowdash_worker
            secure: true
            httpOnly: true
        servers:
          - url: http://127.0.0.1:5101
          - url: http://127.0.0.1:5102
          - url: http://127.0.0.1:5103
          - url: http://127.0.0.1:5104
```

Traefik passes websockets through without extra settings. With Docker or
Kubernetes labels the same options are
`traefik.http.services.flowdash.loadbalancer.sticky.cookie.name=flowdash_worker`.

Behind any proxy:

- Pass `--allow-websocket-origin` with the public host name, or the browser's
  websocket is refused.
- Pass `--use-xheaders` so the server sees the client's address and scheme.
- Without sign-in, the admin view only opens from the server's own machine.
  It checks the address of the connection itself, which `--use-xheaders`
  does not change, so behind a proxy list the proxy in `trusted_proxies` in
  the project's `__init__.py`. FlowDash then reads the client's address from
  `X-Forwarded-For`, which the proxy must set (the nginx example does, and
  Traefik does by default).
- Serve under a path with `--prefix /dashboards` and proxy that path.
- With OAuth, give every process the same `--cookie-secret` and
  `--oauth-encryption-key`, so a cookie one process set is valid in the others.
  To let in only invited people, see
  [Sign In with Google and Invite People](sign-in-and-invite.md).
  For Okta, Microsoft Entra ID and SAML proxy group mapping, see
  [Use Your Identity Provider's Groups](identity-provider-groups.md).

---

## Free-threaded Python

On free-threaded Python (CPython 3.14t), `flowdash serve` can run with the GIL
disabled without setting `PYTHON_GIL=0`, so multiple event loops
(`--num-loops`) can share one process across cores. To keep the GIL off:

- Install `ruamel.yaml >= 0.19` without `ruamel.yaml.clib`. The PyPI package is
  pure Python; conda-forge's package may still pull `ruamel.yaml.clib`, which
  re-enables the GIL if loaded.
- Install `lxml >= 7` (currently a beta on PyPI, for example
  `pip install --pre 'lxml>=7.0.0b1'`) when using web tables, Word exports
  (`python-docx`), Excel workbooks (`openpyxl`) or WeasyPrint PDF exports.
  Earlier `lxml` releases re-enable the GIL on import.

Projects that use DuckDB-backed sources still need `PYTHON_GIL=0` to keep the
GIL disabled, because DuckDB does not yet declare free-threading support.

---

## What the processes share

Everything FlowDash persists lives in the project directory or a store, so
processes that share both see the same dashboards, settings, spend and audit
log. What stays in a process is the live session: its widgets, dataflow
results, assistant conversation in progress and caches.

| State | Where | Shared across processes |
|---|---|---|
| Dashboards, chats, reports, edit history | Asset store (`assets.db` by default) | Yes; see below |
| Spend, usage and admin actions | `.flowdash/usage.json` | Yes, each change is written under a file lock (`usage.json.lock`), so spend limits count every process's runs |
| Dashboard opens ("last opened") | `.flowdash/usage.json` | Yes, but each process writes them at most once a minute |
| Audit log | `.flowdash/audit.jsonl` | Yes, every process appends whole lines under a file lock (`audit.jsonl.lock`), and the admin view reads the file |
| Permissions, component settings, MCP servers, admins | `flowdash.yaml` | Yes, read again when the file changes |
| Models, spend limits, theme and other project file sections | `flowdash.yaml` | Read once per process, see below |
| Encrypted secrets | `flowdash.yaml`, key from `FLOWDASH_SECRET_KEY` | Yes, when every process has the same key |
| Sessions, running agent turns, MCP connections | Process memory | No |

**Asset store.** The default SQLite store opens its own connections in each
process, also in workers forked by `--num-procs`, and uses WAL mode, so
several processes on one machine can share it. Every save checks the
dashboard's revision, so two people saving the same dashboard from different
processes get a "changed in another session" refusal instead of one losing
the other's edit (see [Concurrent edits](persist-dashboards.md#concurrent-edits)).
`JSONFolderAssetStore` is safe across processes too, as long as the file system
supports advisory locks. SQLite needs a local disk: do not put `assets.db` on
a network share, and do not share it between machines. To spread processes
over several machines, keep the assets, ledger and audit log in a database
server, see [One host or several](#one-host-or-several).

**Spend limits under load.** A request checks the model's spend this month
before it starts and adds its cost when it ends, since the cost is only known
then. Once the recorded spend reaches a limit, no process starts another
request on that model, but requests already running when it is reached still
count: the spend can end above the limit by the cost of the requests in
flight at that moment.

**Project file settings.** The admin view writes `flowdash.yaml` atomically.
Permissions, component settings, the MCP servers and the list of admins are
read from the file again when it changes, so every process applies a change
at once. The other sections, notably the models and spend limits under `ai`
and the theme, are read once per process: a change saved in the admin view
applies to the process that saved it, and the others pick it up when they
restart. Restart the processes after changing models, limits or the look.

**Secrets.** Give every process the same `FLOWDASH_SECRET_KEY`; with sign-in,
FlowDash refuses to store new secrets without it (see
[Secrets](../reference/project-file.md#secrets)). Environment variables a secret references
(`${OPENROUTER_API_KEY}`) and the MCP allowlists (`FLOWDASH_MCP_STDIO_COMMANDS`,
`FLOWDASH_MCP_STDIO_ENV`, `FLOWDASH_MCP_SECRET_ENV_VARS`) must be set for every
process.

**MCP servers.** Each process connects to the MCP servers itself when an
assistant run uses them, and a `stdio` server runs as a subprocess of the
process that started it. Count those subprocesses when you size a machine.

**The admin link.** A project without admins prints a one-time admin link at
start. Each process makes its own token, so with several processes the link
only works when the proxy sends you to the process that printed it, and
`--num-procs` prints one link per worker. Name the admins in
`general.admins` in `flowdash.yaml` (or `admin_groups` with sign-in) before
scaling out, or claim the admin role with a single process first. Setting
the same `FLOWDASH_ADMIN_TOKEN` for every process gives them one link, but
that link then works once in each process and again after every restart, so
set it only for the first start and remove it once you have claimed the
admin role.

---

## One host or several

Several processes on **one host** may share the project directory and the
SQLite store, whether `--num-procs` forks them or you start them behind a
proxy. FlowDash's tests run six processes writing at once and check that
nothing is lost: dashboards and chats created, saved, renamed and deleted,
turns added to one chat from every process, spend that must add up to the
cent and a monthly limit that must hold, and audit entries that must stay
whole lines. A write waits up to 30 seconds for another process's write to
finish instead of failing with "database is locked"; a write takes
milliseconds, so the wait is only reached when the disk stalls.

On a laptop SSD, with 200 operations per process, the stores kept up with
far more writes than people make:

| Processes | Asset store (create, save, history, rename, list) | Spend entries | Audit entries |
|---|---|---|---|
| 1 | 130 a second | 400 a second | 860 a second |
| 4 | 290 a second | 620 a second | 3,400 a second |
| 8 | 550 a second | 940 a second | 2,600 a second |

Writes to each store are serialized, so the totals grow less than the
number of processes, but no process waited long at these rates. A session saves
when someone edits or a turn ends, a few times a minute at most.

Spreading processes over **several hosts** needs a database server. SQLite
locks rely on one machine's file system, so `assets.db`, `usage.json` and
`audit.jsonl` must not be shared between machines or put on a network share.
Point every host at one database instead, and the assets, the usage ledger
and the audit log all live there:

```bash
pip install 'panel-flowdash[sql]' 'psycopg[binary]'
export FLOWDASH_DATABASE_URL='postgresql+psycopg://flowdash:secret@db.internal/flowdash'
flowdash serve my_project --num-procs 4
```

The URL is any [SQLAlchemy URL](https://docs.sqlalchemy.org/en/20/core/engines.html#database-urls)
with its driver installed: PostgreSQL (`postgresql+psycopg://`), MySQL or
MariaDB (`mysql+pymysql://`), or a SQLite file (`sqlite:///path/flowdash.db`)
for trying it out on one host. Instead of the environment variable, set it in
the project file, reading the password from the environment so the file
never holds it:

```yaml
# flowdash.yaml
database:
  url: postgresql+psycopg://flowdash:${FLOWDASH_DB_PASSWORD}@db.internal/flowdash
  prefix: flowdash_   # optional, starts every table's name
```

or in code with `FlowDashApp(database_url=...)`, which wins over both. The
environment variable wins over the project file. A `store` defined in the
project's `__init__.py` still keeps the assets; the ledger and audit log go
to the database.

FlowDash creates its tables when they are missing, all named with the
prefix, so they can share a database with other applications; a
`flowdash_schema` row records their version, and a release refuses tables
newer than it reads. The same guarantees hold across hosts as across
processes on one host: a save checks the asset's revision in one
transaction, spend is added in the database so every host's requests count
against a monthly limit, and each audit entry is one row. The database
user needs to create tables on the first start, and to read and write them
after. On MySQL and MariaDB the tables compare names and ids byte for byte,
so `ada` and `Ada` are two people there as everywhere else.

Every store, ledger and audit call is one round trip to the database on the
server's thread, so keep the database close to the servers. A server that
can't reach it gives up on a connection after 10 seconds (add
`?connect_timeout=N` to the URL to change that) and logs the failure. While
the spend can't be read, a model with a `monthly_limit` or `person_limit`
counts as over it and gives way to its fallback, or the request is refused;
spend that can't be recorded is logged as an error with the model and cost.

To move an existing project into the database, stop the servers and copy it:

```bash
flowdash store migrate my_project --to 'postgresql+psycopg://flowdash:secret@db.internal/flowdash'
```

It copies the assets with their edit history and revisions (from
`assets.db`, or a JSON folder with `--json-folder`), `.flowdash/usage.json`
and `.flowdash/audit.jsonl`, and leaves the files as they are. Without
`--to` it uses `FLOWDASH_DATABASE_URL` or the project file's `database`.
Running it again copies only assets the database does not hold yet, and
the ledger and audit log only into empty tables, so nothing is counted
twice.

### Back up the store

The SQLite store keeps recent writes in `assets.db-wal` next to `assets.db`
until it folds them into the database, so copying `assets.db` alone while
the server runs can miss them or copy a torn page. Use SQLite's online
backup, which is safe while every process keeps writing:

```bash
mkdir -p backups
sqlite3 my_project/assets.db ".backup 'backups/assets-$(date +%F).db'"
```

or, without the `sqlite3` command:

```python
import sqlite3
from contextlib import closing
from pathlib import Path

Path("backups").mkdir(exist_ok=True)
with (
    closing(sqlite3.connect("my_project/assets.db")) as source,
    closing(sqlite3.connect("backups/assets.db")) as target,
):
    source.backup(target)
```

To restore, stop every process, replace `assets.db` with the backup and
delete `assets.db-wal` and `assets.db-shm`. `.flowdash/usage.json` is
replaced whole on each write, and `.flowdash/audit.jsonl` only grows, so
copying either file at any time gives a consistent copy.

---

## Memory

Memory is rarely the limit for FlowDash itself, but your components' data is
held once in every process, and a copy made per session once per session, so a
project that loads a large dataset into memory may run out of memory before it
runs out of cores. The numbers are in
[Deployment Sizing](../trust/deployment-sizing.md#memory).

A session stays in memory after its tab closes until Bokeh discards it, and a
session whose websocket has not connected within the unused-session lifetime
(15 s by default) is scheduled for discard. If a heavily loaded process
stalls for longer than that, sessions are discarded before they connect.
Adding processes is the fix; `--unused-session-lifetime` (milliseconds) is a
stopgap:

```bash
flowdash serve my_project/ --unused-session-lifetime 60000 --check-unused-sessions 10000
```

---

## Reduce websocket traffic

HTTP compression covers static files, not the dashboard data sent over the
websocket. For a public dashboard with repeated text, such as project names
in map tooltips, try Bokeh's lowest compression level:

```bash
flowdash serve my_project/ --websocket-compression-level 1
```

This trades server CPU and memory per connection for fewer bytes on the
wire. Check that the websocket handshake negotiates `permessage-deflate`
and measure network traffic at the server or proxy: browser tools can show
message sizes *after* decompression. Leave compression off (the default)
when the same connection carries secrets and user-controlled text.

---

## Load-test your project

Measure with your own dashboards before choosing a process count. A test that
reproduces what people do needs three things.

**A model that costs nothing.** Replace every pydantic-ai model with a
scripted `FunctionModel` that waits a fixed time per request and answers in
text, so no provider is called. It answers without calling tools, so it
measures the load of the chat and its streaming, not of the tool calls and
dashboard edits a real turn makes. It handles both streamed requests (the
assistant) and plain ones (Model nodes). Start the server from a script that
patches model resolution first:

```python
# serve_scripted.py
import asyncio
import sys

import pydantic_ai.models as models
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

MODEL_TIME = 2.0  # seconds of model time per request
ANSWER = "This is a scripted answer."

async def respond(messages, info):
    await asyncio.sleep(MODEL_TIME)
    return ModelResponse(parts=[TextPart(ANSWER)])

async def stream(messages, info):
    await asyncio.sleep(MODEL_TIME)
    for word in ANSWER.split():
        yield word + " "

scripted = FunctionModel(respond, stream_function=stream, model_name="scripted")
models.infer_model = lambda model, *args, **kwargs: (
    model if isinstance(model, models.Model) else scripted
)

from panel_flowdash.command import main  # noqa: E402

main(["serve", *sys.argv[1:]])
```

```bash
OPENAI_API_KEY=dummy python serve_scripted.py my_project/ --port 5101 \
  --agent-model openai:scripted
```

**Many browsers.** Drive headless Chromium with Playwright, one browser
context per simulated user, started a fraction of a second apart, each running
the steps people take: open a dashboard, change filters, open the report, ask
a question. Time each step from the action to the text that shows it is done:

```python
import asyncio
import time

from playwright.async_api import async_playwright

URL = "http://localhost:5101/asset/<dashboard-id>"

async def user(browser, results):
    context = await browser.new_context(viewport={"width": 1400, "height": 900})
    page = await context.new_page()
    start = time.perf_counter()
    await page.goto(URL)
    await page.get_by_text("<text in a tile>").first.wait_for(timeout=180_000)
    results.append(time.perf_counter() - start)
    # ... change a filter, wait for the tile's new text, ask a question ...
    await context.close()

async def main(n):
    results = []
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        tasks = []
        for _ in range(n):
            tasks.append(asyncio.create_task(user(browser, results)))
            await asyncio.sleep(0.2)
        await asyncio.gather(*tasks)
        await browser.close()
    results.sort()
    print(f"{n} users: first render p50 {results[n // 2]:.1f} s, max {results[-1]:.1f} s")

asyncio.run(main(10))
```

Run one unmeasured session first so imports and caches are warm, and use
several browsers (about 8 contexts each) for more than a dozen users so the
load generator is not the bottleneck; run it on another machine if you can.

**The server's side.** Record the server process's CPU and memory while the
test runs (for example with `psutil`, sampled once a second). A process near
100% of one core is saturated, and latency then grows with every added user.
Run 1, 5, 10 and 25 users against one process, then the largest count against
several processes behind your proxy, and pick the process count where the
95th percentile of the steps people care about stays acceptable.
