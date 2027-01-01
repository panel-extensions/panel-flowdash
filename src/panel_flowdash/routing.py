"""The app's routes: URL paths relative to the path the app is served on.

FlowDash is served as one app on every path below its root
(``pn.serve(FlowDashApp.build_routes(...), subpaths=True)``), so a route
such as ``/asset/<id>`` is the URL path below the server's ``--prefix``
or a proxy's root path. In a server session these helpers read and write
the URL through Panel's ``Location.path`` and ``Location.navigate``, which
add one browser history entry per navigation; outside one (tests, a
notebook) they fall back to the location's ``pathname``.

The prefix is stripped in one place, :func:`route_path`, and added in one
place, :func:`route_url`, which every link to a route goes through.
"""

from __future__ import annotations

import re
import typing as t
from urllib.parse import urlsplit

import panel as pn
import param
from panel.io.location import Location
from panel.io.proxy import normalize_root_path
from panel.io.server import ComponentResourceHandler
from tornado.routing import PathMatches, Rule
from tornado.web import HTTPError, RequestHandler

if t.TYPE_CHECKING:
    from bokeh.document import Document

# The component gallery's page, whose path Panel's component resources share.
COMPONENTS_PAGE = "components"
ACCESS_DENIED_ROUTE = "/access-denied"
COMPONENTS_ROUTE = f"/{COMPONENTS_PAGE}"
#: Opens a dashboard, chat or other asset by id: ``/asset/<id>``.
ASSET_ROUTE_PREFIX = "/asset/"
#: Legacy Browse route kept as a bookmark redirect to ``/?view=browse``.
LAUNCHER_ROUTE = "/browse"
LAUNCHER_ROUTES = (LAUNCHER_ROUTE,)

# A route capturing the subpath below an app, as Panel compiles ``{subpath:path}``.
_SUBPATH_GROUP = re.compile(r"\(\?:/\(\?P<(?P<name>\w+)>\.\*\)\)\?")
# The endpoints Bokeh serves below the page an app is loaded on.
_PAGE_ENDPOINTS = ("ws$", "metadata$", "autoload.js$")


class Route(param.Parameterized):
    """The route a session shows, which ``Location.navigate`` writes to the URL path.

    It is synced with ``Location.sync_path`` only so that Panel checks the
    subpaths setup and rejects ``.`` and ``..`` segments; see ``_follow_url``.
    """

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


def server_prefix(doc: Document | None = None) -> str:
    """Return the path the server and any proxy serve the server under, e.g. ``/x``, or ``''``.

    It combines the server's ``--prefix`` with the root path of a proxy that
    strips its own path (``--root-path``, or ``X-Forwarded-Prefix`` with
    ``--use-xheaders``), the same root ``Location`` anchors on. Panel serves
    its resources, such as ``static/extensions``, below it. *doc* is the
    session to answer for, the current one by default.
    """
    base = normalize_root_path(
        pn.state._base_urls.get(doc, pn.state._base_url) if doc else pn.state.base_url
    )
    session = getattr(doc or pn.state.curdoc, "session_context", None)
    root = getattr(getattr(session, "request", None), "proxy_root_path", None)
    root = normalize_root_path(pn.state._base_url if root is None else root)
    if root and base != root and not base.startswith(f"{root}/"):
        base = f"{root}{base}"
    return base


def url_prefix(doc: Document | None = None) -> str:
    """Return the path FlowDash is served under, e.g. ``/w/x``, or ``''``.

    It is the `server_prefix` followed by the mount ``build_routes`` served
    the session's app on, e.g. ``/x/a`` for the app on ``/a`` of a server
    with the prefix ``/x``. *doc* is the session to answer for, the current
    one by default.
    """
    from panel_flowdash.users import session_mount

    return server_prefix(doc) + (session_mount(doc) or "")


def route_url(route: str = "/", search: str = "", location=None, absolute: bool = False) -> str:
    """Return the URL path a link to *route* points at, under the app's prefix.

    *route* is a route of the app such as ``/asset/abc``, optionally with its
    query (``/reports/view?id=q1``); *search* adds a query, and the route
    must be a valid app path. With *absolute* the URL starts with the scheme
    and host of the page, e.g. for a link to share.
    """
    route, _, query = (route or "/").partition("?")
    query = "&".join(q for q in (query, (search or "").lstrip("?")) if q)
    path = normalize_route(route)
    location = pn.state.location if location is None else location
    url = url_prefix() + ("" if path == "/" else path) or "/"
    url = f"{url}?{query}" if query else url
    href = getattr(location, "href", "") if absolute and location is not None else ""
    if href:
        parts = urlsplit(href)
        url = f"{parts.scheme}://{parts.netloc}{url}"
    return url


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


def claim_components_endpoints(tornado_app) -> None:
    """Hand the websocket, metadata and autoload.js of the ``/components`` page to its app.

    Panel serves component resources on ``/components/...`` and matches that
    route before an app served on its subpaths, so the page at ``/components``
    would lose its websocket, ``/components/ws``, to it, and
    ``/components/`` would answer 400. Copies of the app's endpoint routes
    restricted to that page, and the trailing-slash redirect for it, go first. Calling it again does
    nothing.

    TODO: drop this once Panel serves ``/components/ws`` to the app on that
    page; it relies on ``pn.state._servers``, the wildcard router's rules and
    the regex Panel compiles for ``{subpath:path}``.
    """
    rules = tornado_app.wildcard_router.rules
    if getattr(tornado_app, "_flowdash_components_endpoints", False):
        return
    resources = next(
        (i for i, rule in enumerate(rules) if rule.target is ComponentResourceHandler), None
    )
    if resources is None:
        return
    claimed = []
    redirected = set()
    for rule in rules:
        pattern = getattr(rule.matcher, "regex", None)
        pattern = pattern.pattern if pattern is not None else ""
        if not pattern.endswith(_PAGE_ENDPOINTS) or not _SUBPATH_GROUP.search(pattern):
            continue
        root = pattern[: _SUBPATH_GROUP.search(pattern).start()]
        if root not in redirected:
            # Component resource paths never end in a slash, so ``/components/``
            # is the page itself and gets the same redirect as other pages.
            redirected.add(root)
            claimed.append(
                Rule(PathMatches(rf"{root}/{COMPONENTS_PAGE}/+"), _TrailingSlashRedirect)
            )
        page = _SUBPATH_GROUP.sub(rf"/(?P<\g<name>>{COMPONENTS_PAGE})", pattern, count=1)
        claimed.append(Rule(PathMatches(page), rule.target, rule.target_kwargs, rule.name))
    rules[resources:resources] = claimed
    tornado_app._flowdash_components_endpoints = True


def claim_served_components_endpoints() -> None:
    """Apply :func:`claim_components_endpoints` to the servers ``pn.serve`` started."""
    for server, *_ in list(pn.state._servers.values()):
        tornado_app = getattr(server, "_tornado", None)
        if tornado_app is not None:
            claim_components_endpoints(tornado_app)


class _TrailingSlashRedirect(RequestHandler):
    """Temporary redirect of ``/path/`` to ``/path``, query kept.

    The target is built from the raw request path, which still has its
    percent-escapes, so it never becomes ``//host`` or a backslash host; such paths
    are answered with 404 instead of redirecting off-site.
    """

    def get(self, *_):
        path = self.request.path.rstrip("/")
        if path.startswith(("//", "/\\")):
            raise HTTPError(404)
        query = self.request.query
        self.redirect(f"{path}?{query}" if query else path, permanent=False)

    head = get


def trailing_slash_redirect() -> tuple:
    """Return the ``extra_patterns`` entry redirecting ``/path/`` to ``/path``.

    Panel resolves an app's resources relative to the page it is served on
    without counting a trailing slash, so ``/asset/abc/`` would request its
    stylesheets and bundles from ``/asset/static/...`` and render blank.
    Pass the entry to ``pn.serve(..., subpaths=True, extra_patterns=[...])``;
    ``flowdash serve`` adds it itself. The redirect is temporary and the query
    string is kept.

    TODO: drop this once Panel counts a trailing slash in the resource prefix
    (tracked in the hub as a follow-up to holoviz/panel#9209).
    """
    return (r"/(.*[^/])/+", _TrailingSlashRedirect)
