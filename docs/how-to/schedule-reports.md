# Schedule Reports and Alerts

Admins send a dashboard or report by email or webhook on a schedule, and
set alerts that send it when a value crosses a threshold. Each person on a
schedule gets the report only if they may open it, rendered with their own
rights.

---

## 1. Set up a channel

A schedule sends through a channel. FlowDash has two:

- **Email**, through the SMTP server in the project file's `delivery.smtp`.
  Set it in Admin, Schedules, Email settings: the server, port, security
  (STARTTLS, TLS or none), user name, password and From address, and the
  app's URL that links in the messages start with. A typed password is
  stored encrypted (see [Data Handling](../trust/data-handling.md)); type
  `${SMTP_PASSWORD}` instead to read it from the environment. Signing in
  needs STARTTLS or TLS, as with none the password would cross the network
  unencrypted; none with a user name is only accepted for a server on the
  same machine (`localhost`).
- **Webhooks**, named in `delivery.webhooks`. Each gets one JSON post per
  delivery. Their URLs often hold a token, so write them as `${ENV}`
  references.

```yaml
delivery:
  base_url: https://flowdash.example.com
  smtp:
    host: smtp.example.com
    port: 587
    security: starttls
    username: reports
    password: ${SMTP_PASSWORD}
    sender: FlowDash <reports@example.com>
  webhooks:
    ops: {url: '${OPS_WEBHOOK_URL}'}
```

A webhook's post has `event` (`"flowdash.report"`), `schedule`, `asset`
(`id`, `title`, `kind`), `subject`, `text` (the report as Markdown, after
the link), `url`, `reason` (`schedule` or `manual`), `alert` (the condition
and the value, for an alert), `recipients` (the user names on the schedule)
and `sent_at`.

## 2. Add a schedule

In Admin, Schedules, choose **New schedule**:

| Field | What it does |
|---|---|
| Report | Any dashboard or report in the store; a dashboard sends the report it reads as |
| Send the report / Alert on a value | A schedule sends every time; an alert only when its value crosses the threshold |
| How often, On, At, Timezone | Every hour (at the minute of At), every day, every weekday, every week on a day, or every month on a day; day 31 means the last day of a shorter month |
| Send by | Email, a webhook, or a channel the app adds |
| Attach | Nothing, or the report as HTML, PDF, Word or Markdown as well |
| Send to | People and groups, comma-separated |

People are written by address, `alice@example.com`, or as a user name with
its address, `Alice <alice@example.com>`, when user names are not
addresses. `group:sales` sends to everyone the app has seen in the `sales`
group (who has opened the app since joining it). The history and the audit
log record the address each person was sent to.

The schedule is owned by the admin who adds it, who must be able to open
the report. Its row shows when it runs, the next run and how the last one
went. The switch pauses it, the send button sends it now, and edit and
delete change or remove it; deleting keeps its deliveries in the history.

## 3. Who gets what

Each run renders the report as its HTML export does, with the outputs
computed afresh, never from someone's open session.

- **Email** is rendered for each recipient with their rights: a recipient
  who may not open the report is left out, and nodes they may not use are
  left out of their copy, as in their own export.
- **A webhook or an app's channel** posts once, rendered as the schedule's
  owner, to wherever it points. Only admins add webhooks, so whoever reads
  the channel is an admin's decision.

If the owner may no longer open the report, the run fails and nothing is
sent.

A person's rights come from their groups, for recipients and the owner
alike. By default these are the groups they had when they last opened the
app, so someone removed from a group at the sign-in provider keeps its
reports until they sign in again. To bound that, the groups of someone not
seen for 30 days don't count: they get only what is open to them by name or
to everyone, and `group:` leaves them out, with their last-seen date in the
history. Someone subscribed through several groups gets the report while
they are in any of them. This applies to the owner too: a schedule whose
owner hasn't opened the app for 30 days fails if the report is shared with
them only through a group.

A host that can ask its sign-in provider sets `user_groups_of`, a callable
taking a user name and returning their groups now, or None for someone it
doesn't know (who then gets nothing); every delivery then uses the current
groups. It may be async; a sync one runs on the server's event loop once
per person, so make a lookup that goes over the network async. Under
`flowdash serve`, define it in the project's `__init__.py`, like
`deliveries` and `schedule_reports` below; a host that builds the app in
code passes `FlowDashApp(user_groups_of=...)`.

Many email clients, Gmail and Outlook among them, block the images the
report page embeds, so a chart may not show in the message itself. Attach
the report as HTML or PDF for charts that always come through.

## 4. Alerts

An alert names a node, one of its outputs, a comparison (above, at or
above, below, at or below) and a threshold, e.g. `revenue.total` above
100000. Each run reads the value as the owner sees it and sends only when
the condition holds now and did not at the last check, so a value that
stays above the threshold sends once until it falls back and crosses again.
A value that is not a number never sends. Checks that send nothing are not
in the history; the row's Last run says Checked. **Send now** sends the
report whatever the value.

Alerts read the data fresh each time; check them hourly for a value that
changes during the day.

## 5. The history and the audit log

The delivery history below the schedules lists the latest 500 deliveries:
when, the report, why (on schedule, an alert or sent now, and by whom), the
status and who got it, with who was left out and why ("no email address",
"may not open the report", or the server's error). Each delivery is also a
`delivery` entry in the audit log, and each change to a schedule a
`schedule` entry (see [Audit Log](../trust/audit-log.md)).

## 6. Add a channel in code

`FlowDashApp.deliveries` adds channels by name. Each is a callable taking a
`panel_flowdash.delivery.DeliveryMessage`, sync or async, that raises to
report a failure. For example, install `httpx` and set `SLACK_WEBHOOK_URL`
to post to Slack:

```python
import os

import httpx

from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp

def slack(message):
    httpx.post(
        os.environ["SLACK_WEBHOOK_URL"],
        json={"text": f"*{message.subject}*\n{message.url or ''}"},
        timeout=30,
    ).raise_for_status()

app = FlowDashApp(project_dir="my_project", store=AssetStore("my_project/assets.db"), deliveries={"slack": slack})
```

Under `flowdash serve`, define the mapping in the project's `__init__.py`
instead: `deliveries = {"slack": slack}`.

A Teams poster is the same with an Adaptive Card payload. The message also
has `html` (the report page), `text`, `attachment` (an `ExportFile`, if the
schedule attaches one), `recipients`, `reason` and `alert`.

## 7. Where schedules run

Schedules are kept in `.flowdash/schedules.json` beside the usage ledger
(in memory for an app without a project directory). `flowdash serve`
starts checking for runs that are due every 30 seconds as soon as the
server starts, before anyone opens the app. A host that serves
`FlowDashApp` itself calls `FlowDashApp.start_schedules(...)` once, with
the parameters it gives `FlowDashApp.build_routes`; otherwise schedules
only start with the first session.

A run is claimed under the file's lock before it starts, so several
processes on one host send it once. On several hosts, each with its own
file, run the schedules on one host only: on the others set
`schedule_reports = False` in the project's `__init__.py` under
`flowdash serve`, or `FlowDashApp(schedule_reports=False)` in code.

A run more than an hour late (half an hour for an hourly schedule), e.g.
because no server was running when it was due, is not sent late: it shows
as Missed in the history, and the schedule waits for its next time. Missed
runs are not in the audit log.
If `schedules.json` can't be read, it is moved aside as
`schedules.json.corrupt-<time>` and the app starts with no schedules, so
nothing overwrites it.
