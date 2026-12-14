---
hide:
  - toc
---

# Dashboards and reports the assistant builds, traceable to the source

**Describe what you need and the assistant builds it.** FlowDash is a
[Panel](https://panel.holoviz.org) framework and app for multi-page dashboards
and written reports. The assistant places, wires and lays out the components
from your request, and every number, chart and sentence traces back to where
it came from: the node graph, each node's spec, the requests and tool calls
behind each change, and YAML you can review and keep in git.

[Get started](quickstart.md){ .md-button .md-button--primary }
[Examples](examples/index.md){ .md-button }

![The Global Overview dashboard of the Energy Transition Tracker example: Year and Metric controls in the bar above KPIs, a world map and a ranking](assets/images/landing/hero-light.webp#only-light){ .fd-shot }
![The Global Overview dashboard of the Energy Transition Tracker example: Year and Metric controls in the bar above KPIs, a world map and a ranking](assets/images/landing/hero-dark.webp#only-dark){ .fd-shot }

## What you can do

<div class="grid cards" markdown>

-   :material-creation-outline:{ .lg .middle } **Describe it, the assistant builds it**

    ---

    ![The assistant beside the dashboard in edit mode, with the line chart of world CO₂ emissions it just added highlighted](assets/images/landing/assistant-light.webp#only-light){ .fd-shot }
    ![The assistant beside the dashboard in edit mode, with the line chart of world CO₂ emissions it just added highlighted](assets/images/landing/assistant-dark.webp#only-dark){ .fd-shot }

    Ask for a dashboard, a chart or a change. The assistant adds and wires
    the components, configures them and lays out the tiles, with the model
    you choose. In a report, Ask AI writes or rewrites a passage in place.

    [:octicons-arrow-right-24: Enable the assistant](how-to/enable-the-agent.md)

-   :material-source-branch:{ .lg .middle } **Trace every number to its source**

    ---

    ![How was this made? beside the dashboard: the request behind the new chart, its source, cost and every model and tool call](assets/images/landing/trace-light.webp#only-light){ .fd-shot }
    ![How was this made? beside the dashboard: the request behind the new chart, its source, cost and every model and tool call](assets/images/landing/trace-dark.webp#only-dark){ .fd-shot }

    "How was this made?" shows the request behind a tile and, in the session
    that ran it, every model and tool call. Nodes can label their provenance,
    such as "Metric: capacity", and a dashboard downloads as YAML with the
    requests that changed it, so a change is a diff you can review.

    [:octicons-arrow-right-24: What the agent can do](how-to/enable-the-agent.md#what-the-agent-can-do)

-   :material-graph-outline:{ .lg .middle } **Inspect and edit in the browser**

    ---

    ![The dataflow canvas in edit mode with the World Map node selected and its settings in the inspector](assets/images/landing/build-light.webp#only-light){ .fd-shot }
    ![The dataflow canvas in edit mode with the World Map node selected and its settings in the inspector](assets/images/landing/build-dark.webp#only-dark){ .fd-shot }

    The canvas shows where each value comes from, the inspector holds each
    node's settings and the code panel its spec. A report created from a
    dashboard fills its prose from the same outputs and exports to HTML or Word.

    [:octicons-arrow-right-24: Builder path](paths/builder.md)

-   :material-chat-question-outline:{ .lg .middle } **Ask your data**

    ---

    ![Ask beside the dashboard, answering a question with a five-row table](assets/images/landing/ask-light.webp#only-light){ .fd-shot }
    ![Ask beside the dashboard, answering a question with a five-row table](assets/images/landing/ask-dark.webp#only-dark){ .fd-shot }

    Ask a question about a dashboard and add the answer to it as a table or
    chart.

    [:octicons-arrow-right-24: Analyst path](paths/analyst.md)

-   :material-language-python:{ .lg .middle } **Write components in Python**

    ---

    ```python
    from panel_flowdash import register

    @register(
        component=True,
        page=False,
        provides=[{"key": "company", "type": "str"}],
    )
    def app(config):
        import panel_material_ui as pmui

        select = pmui.Select(
            label="Company", options=["ACME", "Globex"]
        )
        config.company = select.param.value
        return select
    ```

    A function or a Panel `Viewer` becomes a component, and the assistant
    builds with the components you register. Ports are typed and checked as
    you wire them.

    [:octicons-arrow-right-24: Developer path](paths/developer.md)

-   :material-account-group-outline:{ .lg .middle } **Serve it for a team**

    ---

    ![The admin view's General settings: administrators, assets and Explore defaults](assets/images/landing/admin-light.webp#only-light){ .fd-shot }
    ![The admin view's General settings: administrators, assets and Explore defaults](assets/images/landing/admin-dark.webp#only-dark){ .fd-shot }

    Sign-in, groups and permissions, sharing, comments, scheduled reports,
    model spend limits and an audit log, set up from the admin view.

    [:octicons-arrow-right-24: Admin path](paths/admin.md)

</div>

## Quickstart

=== "Run the example"

    The example in the screenshots ships its data and runs offline.

    ```bash
    pip install panel-flowdash
    git clone https://github.com/panel-extensions/panel-flowdash
    flowdash serve panel-flowdash/examples/energy_transition
    ```

    Add the `agent` extra and a model for Ask and the assistant; see
    [Enable the AI Agent](how-to/enable-the-agent.md).

=== "Write a component"

    Put this in `my_project/Analytics/selector.py`:

    ```python title="Analytics/selector.py"
    from panel_flowdash import register

    @register(component=True, page=False, provides=[{"key": "company", "type": "str"}])
    def app(config):
        import panel_material_ui as pmui

        select = pmui.Select(label="Company", options=["ACME", "Globex"])
        config.company = select.param.value  # publish the selection on the `company` port
        return select
    ```

    ```bash
    flowdash serve my_project/
    ```

    The [quickstart](quickstart.md) wires it to a second component.

=== "Embed the editor"

    `FlowDash` is the editor on its own, for use inside a Panel app you are
    already building:

    ```python
    from panel_flowdash import FlowDash

    editor = FlowDash("my_project/", store="dashboards.db")
    src = editor.add_component("Analytics/selector")
    dst = editor.add_component("Analytics/chart")
    editor.connect(src, "company", dst, "company")
    editor.servable()
    ```

    See [Embed the Editor](how-to/embed-the-editor.md).

## Who it's for

Pick the path for what you do. Each takes about ten minutes on the same
example project and links to the guides for the details.

<div class="grid cards" markdown>

-   **[Analyst](paths/analyst.md)**

    Read dashboards and reports, filter them and ask questions about the data.

-   **[Builder](paths/builder.md)**

    Make dashboards and reports in the browser.

-   **[Admin](paths/admin.md)**

    Serve a project for others, with sign-in, models, spend limits,
    permissions and the audit log.

-   **[Developer](paths/developer.md)**

    Write components, configure the app, hook into the host and plug in
    your own store.

</div>

The [Concepts](concepts/index.md) pages explain what FlowDash stores, how
values move through the node graph, what the agent may do and who may do
what. If you are evaluating FlowDash for your organisation, the
[Trust](trust/index.md) pages cover data handling, the security model, the
audit log, sizing and the upgrade policy. The [how-to guides](how-to/index.md)
hold the steps for one task each, and the [reference](reference/panel_flowdash.md)
covers the API, the [project file](reference/project-file.md), the
[dashboard YAML format](reference/dashboard-yaml.md) and the
[command line](reference/generated/cli.md).

## More

<div class="grid cards" markdown>

-   :material-database-search-outline: **[Lumen 2.0](https://github.com/holoviz/lumen/tree/branch_2.0)**

    In development, the data and AI layer built on FlowDash: sources, SQL pipelines and
    `lumen serve --flowdash` for Explore over your own data.

-   :fontawesome-brands-github: **[GitHub](https://github.com/panel-extensions/panel-flowdash)**

    Source, issues and [release notes](releases.md). Ask questions on the
    [HoloViz Discourse](https://discourse.holoviz.org/c/panel/) or
    [Discord](https://discord.com/invite/rb6gPXbdAr).

</div>
