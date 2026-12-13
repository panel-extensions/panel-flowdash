"""The app's routes: URL paths relative to the path the app is served on.

FlowDash is served as one app on every path below its root
(``pn.serve(FlowDashApp.build_routes(...), subpaths=True)``), so a route
such as ``/asset/<id>`` is the URL path below the server's ``--prefix``
or a proxy's root path. In a server session these helpers read and write
the URL through Panel's ``Location.path`` and ``Location.navigate``, which
add one browser history entry per navigation; outside one (tests, a
notebook) they fall back to the location's ``pathname``.
"""

from __future__ import annotations

import panel as pn
import param
from panel.io.location import Location


class Route(param.Parameterized):
    """The route a session shows, synced with the URL path by ``Location.sync_path``."""

    path = param.String(default="", doc="The route without its leading slash, e.g. ``asset/abc``.")


def _served(location) -> bool:
    """Whether *location* is the browser's location in a server session."""
    doc = pn.state.curdoc
    return isinstance(location, Location) and doc is not None and doc.session_context is not None


def normalize_route(path: str) -> str:
    """Return *path* with one leading slash and no trailing one, ``/`` for the root."""
    return "/" + (path or "").strip("/")


def route_path(location=None) -> str:
    """Return the route the URL shows, e.g. ``/asset/abc``, or ``/`` without a location."""
    location = pn.state.location if location is None else location
    if location is None:
        return "/"
    if _served(location):
        return normalize_route(location.path)
    return normalize_route(location.pathname or "")


def relative_route(location, pathname: str) -> str:
    """Return the route of a full URL *pathname*, e.g. an old value of ``location.pathname``."""
    if _served(location):
        root = location.root
        if root and (pathname == root or pathname.startswith(f"{root}/")):
            pathname = pathname[len(root) :]
    return normalize_route(pathname)


def sync_route(route: Route) -> bool:
    """Sync *route* with the URL path of a server session; whether it was synced."""
    location = pn.state.location
    if not _served(location):
        return False
    try:
        location.sync_path(route, "/{path:path}")
    except ValueError:
        # An app built again in the same session takes over the path.
        location.unsync_path()
        location.sync_path(route, "/{path:path}")
    return True


def navigate(path: str, search: str = "", replace: bool = False) -> None:
    """Show the route *path* with the query *search* in the URL, as one history entry.

    With *replace* the entry of the current page is replaced instead, as a
    redirect does.
    """
    location = pn.state.location
    if location is None:
        return
    path = normalize_route(path)
    if _served(location):
        location.navigate(path, query=(search or "").lstrip("?"), replace=replace)
    else:
        location.param.update(pathname=path, search=search or "")
