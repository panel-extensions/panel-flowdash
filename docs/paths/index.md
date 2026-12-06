# Learning Paths

FlowDash serves four kinds of people, and each needs a different slice of
these docs. Pick the path that matches what you do. Each one takes about ten
minutes to read, lists its steps in order and links to the how-to guides
that hold the details, so you can stop at any step and come back later.

All four paths use the same project, the
[Wind Energy Explorer](../examples/wind-energy.md), which ships with
FlowDash and runs offline:

```bash
pip install "panel-flowdash[agent]" "pydantic-ai-slim[openai]"
git clone https://github.com/panel-extensions/panel-flowdash
flowdash serve panel-flowdash/examples/wind_energy
```

Asking questions needs a model. Set one before serving, for example
`export FLOWDASH_AGENT_MODEL=openai:<model>` with `OPENAI_API_KEY`; see
[Enable the AI Agent](../how-to/enable-the-agent.md#install-and-choose-a-model).
Without one, everything except Ask and the assistant works as described.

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
