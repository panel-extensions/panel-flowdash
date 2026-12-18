# Learning Paths

Start with [Wind Energy Explorer](../examples/wind-energy.md). It includes
three dashboards and their data. With Python 3.12 or newer and Git, run:

```bash
python -m pip install panel-flowdash
git clone --depth 1 https://github.com/panel-extensions/panel-flowdash.git
cd panel-flowdash
flowdash serve examples/wind_energy --address 127.0.0.1
```

Open `http://localhost:5006`. All paths below use the repository root as the
working directory. Leave the server running, or stop it with Ctrl+C before
changing its configuration and running the last command again.

**Optional: ask a question or edit with a model.** Before starting the server,
[install the agent and choose a model](../how-to/enable-the-agent.md#install-and-choose-a-model).
The wind project doesn't supply a model, MCP tools or a report. You can still
build a dashboard and [create a report](builder.md#9-write-the-report) by hand.

<div class="grid cards" markdown>

-   **[Analyst](analyst.md)**

    Read dashboards and reports, filter them, ask questions about the data
    and keep the answers in chats.

-   **[Builder](builder.md)**

    Make dashboards: place components, wire the node graph, lay out tiles,
    add model nodes and write the report.

-   **[Admin](admin.md)**

    Serve a project for other people: sign-in, data sources, models and
    spend limits, users and groups, sharing and the audit log.

-   **[Developer](developer.md)**

    Extend FlowDash in Python: register components, configure `FlowDashApp`,
    hook into the host, connect tools and plug in your own store.

</div>

The [Concepts](../concepts/index.md) pages explain the ideas the paths keep
coming back to: assets, the node graph, the agent, scope, permissions, spend
and storage.
