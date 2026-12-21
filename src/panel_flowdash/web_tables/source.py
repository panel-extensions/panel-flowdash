"""A WebTable is a saved data source, not a network request on load."""

import asyncio
from collections import Counter

import pandas as pd
import panel as pn
import param

from panel_flowdash.node_actions import Provenance
from panel_flowdash.registry import register
from panel_flowdash.ui.text import escape_markdown, text_typography

from . import frame, service


def _summary(snapshot):
    rows, columns = snapshot["shape"]
    page = snapshot["page"]
    url = snapshot["url"]
    location = url if page == url else f"{url} (linked from {page})"
    return (
        f"{snapshot['description']} ({rows} rows, {columns} columns)\n"
        f"{location}\nRetrieved {snapshot['retrieved']}"
    )


def _diff(old, new):
    before, after = frame(old), frame(new)
    if list(before) != list(after):
        return f"Columns: {', '.join(before)} → {', '.join(after)}. Rows: {len(before)} → {len(after)}."
    left, right = (Counter(pd.util.hash_pandas_object(df, index=False)) for df in (before, after))
    return f"Rows added: {(right - left).total()}. Removed: {(left - right).total()}."


def _editor(data, schema, *, id, type, on_patch):
    from panel_flowdash.editor import current_dashboard

    editor = current_dashboard()
    snapshot = data.get("snapshot")
    saved = text_typography(
        _summary(snapshot) if snapshot else "No saved table.",
        variant="body2",
        sx={"overflowWrap": "anywhere"},
    )
    if not service(editor):
        return pn.ui.Column(saved, pn.ui.Typography("Web table search is unavailable."))
    query = pn.ui.TextInput(label="URL or search terms", sizing_mode="stretch_width")
    find = pn.ui.Button(label="Find tables", icon="search")
    refresh = pn.ui.Button(label="Refresh from the web", icon="refresh", visible=bool(snapshot))
    choice = pn.ui.Select(label="Table", visible=False, sizing_mode="stretch_width")
    preview = pn.ui.DataFrame(
        None, index=False, max_rows=5, sizing_mode="stretch_width", styles={"overflow": "auto"}
    )
    message = text_typography("", variant="body2", sx={"overflowWrap": "anywhere"})
    apply = pn.ui.Button(label="Use table", variant="contained", visible=False)
    results = []
    changes = ""

    def show(*_):
        if choice.value is None:
            return
        result = results[choice.value]
        preview.object = pd.DataFrame(result.preview, columns=list(result.types))
        summary = _summary(result.snapshot)
        if result.omissions:
            summary += f"\nPreview: {result.omissions}."
        if changes:
            summary += " " + changes
        message.object = escape_markdown(summary)

    async def search(event):
        nonlocal changes
        web = service(editor)
        if not web or not editor.editable or editor.preview:
            return
        old = snapshot if event.obj is refresh else None
        find.disabled = refresh.disabled = True
        choice.visible = apply.visible = False
        preview.object = None
        message.object = "Looking for tables…"
        try:
            results[:] = await asyncio.to_thread(
                web.search, old["url"] if old else query.value_input or query.value, refresh=old
            )
            changes = await asyncio.to_thread(_diff, old, results[0].snapshot) if old else ""
        except PermissionError:
            message.object = "Web search is off or its monthly budget is exhausted."
        except (ValueError, ImportError, OSError):
            message.object = "Could not read the table. Check the URL and provider settings."
        else:
            if not results:
                message.object = "No readable tables found."
                return
            apply.label = "Replace snapshot" if old else "Use table"
            choice.options = {
                f"{i + 1}. {s.snapshot['description'][:60]}": i for i, s in enumerate(results)
            }
            choice.value = 0
            choice.visible = len(results) > 1
            apply.visible = True
            show()
        finally:
            find.disabled = refresh.disabled = False

    def use(_event):
        nonlocal snapshot
        if not service(editor) or not editor.editable or editor.preview or not apply.visible:
            return
        snapshot = results[choice.value].snapshot
        on_patch({"snapshot": snapshot})
        saved.object = escape_markdown(_summary(snapshot))
        refresh.visible = True
        choice.visible = apply.visible = False
        message.object = "Snapshot updated."

    choice.param.watch(show, "value")
    find.on_click(search)
    refresh.on_click(search)
    apply.on_click(use)
    return pn.ui.Column(
        saved, refresh, query, find, choice, message, preview, apply, sizing_mode="stretch_width"
    )


@register(
    page=False,
    component=True,
    title="Web table",
    icon="public",
    tags=["source", "table"],
    description="Find a public table and save a snapshot. Refresh explicitly in the inspector.",
    config=["snapshot"],
    config_editor=_editor,
    provides=[{"key": "table", "type": "DataFrame", "label": "Table"}],
)
class WebTable(pn.viewable.Viewer):
    """Publish the same rows on every open, even if the original page disappears."""

    snapshot = param.Dict(
        default=None,
        allow_None=True,
        precedence=-1,
        metadata={"flowdash": {"agent": False}},
        doc="""
        Saved rows and column types, page and download URLs, table locator and retrieval time.""",
    )

    table = param.DataFrame(
        default=None,
        allow_None=True,
        doc="""
        The saved table, available to downstream views and queries.""",
    )

    @param.depends("snapshot", watch=True, on_init=True)
    def _publish(self):
        self.table = frame(self.snapshot) if self.snapshot else None

    def __flowdash_provenance__(self, via=()):
        """Show the source URL and retrieval time alongside the agent turn."""
        if self.snapshot:
            return Provenance("Web table", _summary(self.snapshot), kind="web", icon="public")
        return None

    def __panel__(self):
        """Show a preview when the source tile is visible."""
        return pn.ui.DataFrame(
            self.param.table, index=False, max_rows=20, styles={"overflow": "auto"}
        )
