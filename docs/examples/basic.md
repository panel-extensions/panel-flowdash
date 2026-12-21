# Basic Pages

The smallest FlowDash project: a `Pages` section with two pages, *Home* and
*About*, and no components. It lives in
[`examples/basic`](https://github.com/panel-extensions/panel-flowdash/tree/main/examples/basic).

```bash
flowdash serve examples/basic
```

![The About page, with a visit counter and the text it updates](../assets/images/gallery/basic.webp)

Both pages are listed under **Pages** in the rail. *About* holds a counter
whose value a Markdown pane repeats as it changes.

## What it shows

| Feature | Where in the example | How-to |
| --- | --- | --- |
| Pages | `@register(page=True, title=...)` in `Pages/home.py` and `Pages/about.py` | [Register components](../how-to/register-components.md#the-register-decorator) |
| A section from a directory | `Pages/`, served at `/Pages/home` and `/Pages/about` | [Project directory layout](../how-to/register-components.md#project-directory-layout) |
| A reactive page | the counter and message in *About* | [Serve a project](../how-to/serve-project.md#basic-usage) |
