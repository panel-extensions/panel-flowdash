import pandas as pd
import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.panel_header import MetaLine, PanelHeader


@register(
    page=False, component=True, title="Rows", provides=[{"key": "rows", "type": "DataFrame"}]
)
class RowSource(Viewer):
    """Publishes a DataFrame."""

    size = param.Integer(default=3)

    @param.output(param.DataFrame)
    @param.depends("size")
    def rows(self):
        return pd.DataFrame({"a": range(self.size), "b": range(self.size)})

    def __panel__(self):
        return "rows"


@register(
    page=False,
    component=True,
    title="Table",
    description="Shows rows.",
    config=["title", "page_size"],
    default_size={"height": 300},
)
class Table(Viewer):
    """A view with config and one required DataFrame input."""

    rows = param.DataFrame(
        default=None, allow_None=True, metadata={"flowdash": {"required": True}}
    )
    title = param.String(default="Turbines")
    page_size = param.Integer(default=10, bounds=(1, 100))

    def __panel__(self):
        return pn.ui.Markdown(self.param.title)


def custom_editor(data, schema, *, id, type, on_patch):
    button = pn.ui.Button(label=f"custom {data['title']}")
    button.on_click(lambda _event: on_patch({"title": "From custom"}))
    return button


@register(
    page=False, component=True, title="Custom", config=["title"], config_editor=custom_editor
)
class Custom(Viewer):
    """A view whose config has its own editor."""

    title = param.String(default="Mine")

    def __panel__(self):
        return self.title


ROWS, TABLE, CUSTOM = "Demo/rows", "Demo/table", "Demo/custom"


TABLE_COMPONENTS = {ROWS: RowSource, TABLE: Table, CUSTOM: Custom}


def _texts(viewables) -> list[str]:
    """Collect the text of every Typography, button and chip under *viewables*."""
    texts = []
    for viewable in viewables:
        for obj in pn.panel(viewable).select(lambda o: hasattr(o, "param")):
            for name in ("object", "label"):
                value = getattr(obj, name, None) if name in obj.param else None
                if isinstance(value, str) and value:
                    texts.append(value)
            if isinstance(obj, PanelHeader):
                texts.extend(text for text in (obj.title, obj.subtitle) if text)
            if isinstance(obj, (PanelHeader, MetaLine)):
                meta = obj.meta if isinstance(obj, PanelHeader) else obj.items
                texts.extend(item["text"] for item in meta if item.get("text"))
    return texts


def _editor():
    editor = FlowDash(TABLE_COMPONENTS, notifications=False, include_builtin_components=False)
    src = editor.add_component(ROWS, position=(0, 0))
    table = editor.add_component(TABLE, position=(320, 0))
    return editor, src, table
