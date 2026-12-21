# Simple Dataflow

Three function components in a `Components` section: *Category Selector*
provides a `category`, *Category Display* requires one, and *Item Counter*
provides a `count` set up by its own config form. It lives in
[`examples/simple_dataflow`](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/simple_dataflow).

```bash
flowdash serve examples/simple_dataflow
```

![A dashboard with the Category Selector wired to the Category Display, and an Item Counter](../assets/images/gallery/simple_dataflow.webp)

The project ships no dashboards. Choose **Dashboards** in the rail, then **New dashboard**. Name it, click **Create dashboard**, select **Dataflow** and add the
three components from the palette and draw an edge from the selector's
`category` output to the display's `category` input. Until then the display
shows a placeholder saying it needs a category; once wired it follows the
selection.

## What it shows

| Feature | Where in the example | How-to |
| --- | --- | --- |
| Ports on function components | `provides` and `requires` in `@register` | [Define ports](../how-to/define-ports.md#dict-form-with-types) |
| Publishing an output | `config.category = widget.param.value` in `selector.py` | [Quickstart](../quickstart.md) |
| Reading an input as it changes | `pn.bind(selected, config.param.category)` in `display.py` | [Quickstart](../quickstart.md) |
| Required inputs | *Category Display* waits for a category | [Define ports](../how-to/define-ports.md#required-inputs) |
| A config form | `CounterConfig` passed as `config_schema` to *Item Counter* | [Configure nodes](../how-to/configure-nodes.md#2-provide-a-config-schema-with-config_schema) |
| Text from another component | `escape_markdown` keeps a category from being read as Markdown | [`panel_flowdash.ui`](../reference/api/ui.md) |
