"""Shared benchmark helpers independent of the FlowDash checkout under test."""

from __future__ import annotations

import typing as t
from collections.abc import Callable
from contextlib import contextmanager

import panel as pn
from bokeh.document import Document
from panel.io.document import _cleanup_doc
from panel.io.state import set_curdoc


@contextmanager
def session_doc(doc: Document, pathname: str | None = None, search: str = ""):
    """Make *doc* the current document and, given a *pathname*, route its own location there.

    Under ``set_curdoc`` Panel gives each Document its own ``pn.state.location``,
    so the route has to be set there, before the app reads it.
    """
    with set_curdoc(doc):
        if pathname is not None:
            pn.state.location.param.update(pathname=pathname, search=search)
        yield doc


def dispose_doc(doc: Document | None) -> None:
    """Destroy *doc* the way Panel does at session end, removing its views from ``pn.state``."""
    if doc is None:
        return
    pn.state._onload.pop(doc, None)
    pn.state._extensions_.pop(doc, None)
    _cleanup_doc(doc)


def message_bytes(message: t.Any) -> int:
    """Return the bytes a Bokeh message puts on the websocket, less its header."""
    size = len(message.content_json.encode("utf-8")) + len(message.metadata_json.encode("utf-8"))
    for buffer in message.buffers:
        size += len(buffer.to_bytes())
    return size


def cache_external_resources() -> Callable:
    """Share warm-up fetches of fonts, styles and tiles across fresh browser contexts."""
    cdn: dict[str, dict[str, t.Any]] = {}

    def from_cache(route: t.Any) -> None:
        url = route.request.url
        if url not in cdn:
            response = route.fetch()
            headers = {
                name: value
                for name, value in response.headers.items()
                if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
            }
            cdn[url] = {"status": response.status, "headers": headers, "body": response.body()}
        route.fulfill(**cdn[url])

    return from_cache
