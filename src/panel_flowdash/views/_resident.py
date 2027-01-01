"""Evaluate linked selections on resident chart rows."""

from functools import cache
from pathlib import Path

import panel as pn
from bokeh.models import CustomJS

from panel_flowdash.queryable import NarwhalsQueryable
from panel_flowdash.ui.compiled import DIST_PATH, asset_url


@cache
def _script(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def view_script(path: Path) -> str:
    return path.read_text(encoding="utf-8") if pn.config.autoreload else _script(path)


def selection_callback(doc, **args) -> CustomJS:
    """Share the selection module across plots, embedding it only for standalone documents."""
    path = DIST_PATH / "Selection.bundle.js"
    url = asset_url(path, doc, inline_fallback=True)
    if url.startswith("./static/extensions/"):
        code = view_script(path)
    else:
        # Bokeh runs CustomJS modules from blob URLs, not from the page's origin.
        args["url"] = url
        code = """export default async function loadSelection({url, ...args}) {
          const {default: highlight} = await import(new URL(url, document.baseURI))
          highlight(args)
        }"""
    return CustomJS(args=args, code=code, module=True)


def prepare_highlights(view, predicates):
    """Validate resident predicates before queuing any asynchronous flag query."""
    if not predicates:
        return [], [], {}
    resident = NarwhalsQueryable(view._last_frame)
    local, remote = [], []
    for p in predicates:
        if p.op == "within" and any(f in view._projected_out for f in p.fields):
            remote.append(p)
        else:
            local.append(p)
    prepared, errors = resident._prepare_predicates(local)
    missed = {e.column: e.reason for e in errors}
    flags = []
    if remote and view._flag_source is not None:
        flags, skipped = view._flag_source._prepare_predicates(remote)
        missed.update({e.column: e.reason for e in skipped})
    elif remote:
        missed.update({p.field: "this source cannot supply a selection flag" for p in remote})
    return [p for p, _ in prepared], flags, missed


def highlight_rows(view, remote, update, filters=()):
    """Fetch projected highlight and filter flags together for the displayed prefix."""
    if not remote and not filters:
        update([])
        return
    source = view._flag_source
    limit = len(view._last_frame)

    def fetch():
        frame = source.frame.head(limit)
        columns = []
        for name, flags in (("__selected", remote), ("__filtered", filters)):
            if flags:
                frame, selected = NarwhalsQueryable(frame)._match_frame(flags)
                columns.append(selected.fill_null(False).alias(name))
        matches = frame.select(columns)
        if source.is_lazy:
            matches = matches.collect()
        masks = []
        for name in matches.columns:
            tag = {"op": "mask", "values": matches[name].to_list()}
            if name == "__filtered":
                tag["filter"] = True
            masks.append(tag)
        return masks

    view._query(source, fetch, update)
