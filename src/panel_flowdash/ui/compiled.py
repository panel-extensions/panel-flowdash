"""The base of fd's compiled components, which import React and MUI from the page's bundle."""

from __future__ import annotations

import logging
import os
import typing as t

from panel.io.proxy import normalize_root_path
from panel.io.state import state
from panel_material_ui.base import MaterialUIComponent

if t.TYPE_CHECKING:
    from bokeh.document import Document
    from pyviz_comms import Comm

logger = logging.getLogger(__name__)


class CompiledComponent(MaterialUIComponent):
    """A MaterialUIComponent whose import map holds in any route it is first shown on.

    panel-material-ui points the import map at its bundle relative to the
    page, from the ``rel_path`` of the session's current pathname. After an
    in-app navigation the server already has the new pathname while the
    browser, which declares the import map as the component renders, may
    still show the old one: from ``/asset/<id>`` to ``/components`` the
    shims resolve to ``/asset/static/...`` and the component fails to load.
    In a server session the URL is anchored at the server's root instead,
    which includes a ``--prefix`` and, behind a proxy that strips its path
    (JupyterHub, jupyter-server-proxy, nginx), the ``--root-path`` the
    server must then be given, as Panel documents for such proxies.
    """

    _warned_missing: t.ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        """Warn once when a component's bundle was never compiled.

        Panel serves a bundle path without checking it exists, so such a
        component would silently fail to render.
        """
        super().__init_subclass__(**kwargs)
        bundle = cls.__dict__.get("_bundle")
        if isinstance(bundle, os.PathLike) and not os.path.isfile(bundle):
            if not CompiledComponent._warned_missing:
                CompiledComponent._warned_missing = True
                logger.warning(
                    "panel-flowdash's compiled component bundles are missing (%s). "
                    "Run `pixi run compile` or `python scripts/compile_components.py` "
                    "in the checkout, or reinstall the package.",
                    os.fspath(bundle),
                )

    @classmethod
    def _shared_bundle_url(cls, doc: Document | None, comm: Comm | None) -> str:
        url = super()._shared_bundle_url(doc, comm)
        if "://" in url or url.startswith("/"):
            return url
        if not (doc and doc.session_context and doc.session_context.server_context):
            return url
        path = url.removeprefix("./")
        while path.startswith("../"):
            path = path[3:]
        base = (state.base_url or "/").rstrip("/")
        root = normalize_root_path(state._base_url)
        if root and base != root and not base.startswith(f"{root}/"):
            base = f"{root}{base}"
        return f"{base}/{path}"
