# Analyst Path

You read dashboards and reports that other people made, narrow them down to
what you care about and ask questions about the data. You don't need to
write code or edit a dashboard for any of it. This path walks through the
[Wind Energy Explorer](../examples/wind-energy.md) as served on the
[paths overview](index.md), in about ten minutes.

---

## 1. Find your way around

The navigation rail on the left has **Home**, **Pages**, **Dashboards**,
**Reports** and **Components**. Home lists the assets you can open. The
breadcrumb in the top bar switches between dashboards, and <kbd>Ctrl</kbd>+<kbd>K</kbd>
(<kbd>⌘</kbd>+<kbd>K</kbd>) searches dashboards and actions from anywhere.
Open **Fleet Overview** from Home or **Dashboards**.

See [Navigation](../how-to/serve-project.md#navigation) for the rail, the top
bar and the keyboard shortcuts.

## 2. Read a dashboard

A dashboard opens in view mode. The health chip next to its title says
whether every tile is up to date, and opens a list of the ones that failed or
are waiting. **Refresh** reruns the dashboard and shows when it last ran;
**Full screen** (<kbd>F</kbd>) presents it. A tile that waits for a choice
says what it needs, for example *Project Detail* on *State Deep Dive* until
you pick a project.

See [Full screen](../how-to/serve-project.md#full-screen) and, for how tiles
arrange themselves on smaller screens,
[Responsive layouts](../how-to/layout-and-sizing.md#responsive-layouts).

## 3. Narrow it down

The controls above the tiles, here the **Commissioned** year range, change what
every tile they are wired into shows. Where a dashboard has global filters,
they sit in the same row and filter every tile whose data has the column.
On some charts, brushing or clicking selects rows that the other tiles then
follow. None of these choices change the dashboard for anyone else.

See [Filter Dashboards](../how-to/filter-dashboards.md#global-filters) and
[Link Selections](../how-to/link-selections.md#the-pattern).

## 4. Check where a number comes from

On a tile with output ports, **Inspect** opens a side sheet with each output:
its type, the first rows of a table, where its inputs come from, and
Download CSV. A tile made by the assistant also offers **How was this
made?**, with the request that created it and every step it took. Whether
viewers get Inspect is a setting of each dashboard.

See [Inspecting outputs](../how-to/embed-the-editor.md#inspecting-outputs).

## 5. Ask about the data

**Ask** in a dashboard's top bar docks the Explore feed beside the dashboard,
with the questions already asked about it. With a [model configured](index.md) and permission to edit, choose **Explore**
and ask "Which manufacturers built the most turbines in Texas?". Look for an
answer card below the question. Asking leaves the dashboard alone. **Add to
this dashboard** copies the answer into a tile and opens the editor. If you may only view the dashboard, the feed has no question box: ask
in a chat if the project offers one.

See [Ask and Explore](../how-to/enable-the-agent.md#ask-and-explore) and
[The agent and its limits](../concepts/agent.md).

## 6. Keep a conversation in a chat

When a project makes Home the Ask page, a question asked there starts a
**chat**: a private page of questions and answers that you can come back to
under **Chats**. A work log under each question lists the agent's steps, and
a failed step stays pinned under it with whether it was fixed. Projects can offer data chips to
choose which data to ask about.

The wind example has no Ask home page or data chips. To try chats, configure
a model, add `home = "explore"` to `examples/wind_energy/__init__.py` and
restart the server. Ask on **Home** to start a chat. A new chat does not
inherit the open dashboard's data.

See [Ask on the homepage](../how-to/serve-project.md#ask-on-the-homepage),
[The chat page](../how-to/serve-project.md#the-chat-page) and
[Scope and sharing](../concepts/scope-and-sharing.md).

## 7. Turn answers into something you share

A chat is only ever yours. To show an answer to others, **Add to…** copies it
onto a dashboard or a report you may edit, and **Make a dashboard** builds a
new dashboard or report from several answers at once.

See [From a chat to dashboards and reports](../how-to/serve-project.md#from-a-chat-to-dashboards-and-reports).

## 8. Read the report

The wind project starts with no reports. To make one, open **Fleet Overview**,
choose **More actions**, then **Create report from this dashboard**. Confirm
with **Create report** and click **Done**.

A report reads like a document: headings, prose with live numbers, views
and the questions asked about them. Reports are listed under Reports, and a
dashboard that has one links to it from the chip next to its title. Reports
export as HTML, Markdown, Word, a notebook or PDF, depending on what the
server has installed.

See [Report](../how-to/enable-the-agent.md#report) and
[Reports](../how-to/persist-dashboards.md#reports).

---

## Where to go next

- [Builder path](builder.md), to change dashboards rather than read them
- [Assets](../concepts/assets.md): dashboards, chats and reports, and how they differ
- [Permissions and groups](../concepts/permissions.md): why you can see,
  edit or ask in some places and not others
