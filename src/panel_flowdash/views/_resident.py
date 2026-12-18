"""Client-side predicate evaluation for Panel maps and HoloViews grids."""

from bokeh.models import CustomJS

from panel_flowdash.ui.compiled import DIST_PATH, asset_url


def selection_callback(doc, **args) -> CustomJS:
    """Share the selection module across plots, embedding it only for standalone documents."""
    path = DIST_PATH / "Selection.bundle.js"
    url = asset_url(path, doc, inline_fallback=True)
    if not url.startswith("./static/extensions/"):
        # Bokeh needs executable callback code even when the module lives on the server.
        path = DIST_PATH / "LoadSelection.bundle.js"
        args["url"] = url
    return CustomJS(args=args, code=path.read_text(encoding="utf-8"), module=True)
