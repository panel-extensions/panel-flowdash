"""fd's compiled components, which import React and MUI from the page's bundle, and their dist."""

from __future__ import annotations

import importlib.metadata
import logging
import os
import pathlib
import typing as t

from bokeh.embed.bundle import extension_dirs
from bokeh.settings import settings as _settings
from panel.config import config
from panel.io.proxy import normalize_root_path
from panel.io.resources import EXTENSION_CDN, notebook_extension_url
from panel.io.state import state
from panel.util import base_version
from panel_material_ui.base import MaterialUIComponent

if t.TYPE_CHECKING:
    from bokeh.document import Document
    from bokeh.model import Model
    from pyviz_comms import Comm

logger = logging.getLogger(__name__)

#: Where ``scripts/compile_components.py`` writes the bundles. Panel serves the
#: directory at ``static/extensions/panel-flowdash/``, and the Jupyter server
#: extension finds it from the package name without importing it.
DIST_PATH = pathlib.Path(__file__).parents[1] / "dist"

try:
    __version__ = importlib.metadata.version("panel-flowdash")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.0.0"
IS_RELEASE = __version__ == base_version(__version__)

CDN_ROOT = os.environ.get("PANEL_FLOWDASH_CDN_ROOT", "https://cdn.holoviz.org/panel-flowdash/v")
CDN_BASE = f"{CDN_ROOT}{base_version(__version__)}"

#: Whether the bundles are on the CDN at ``CDN_BASE``. Nothing uploads them yet,
#: so no mode loads them from there; once a release job uploads ``dist/``,
#: flipping this routes the same modes to the CDN as panel-material-ui does:
#: notebooks without the Jupyter server extension, Pyodide and a released
#: server with ``--resources cdn``.
CDN_ENABLED = False

extension_dirs["panel-flowdash"] = DIST_PATH
if CDN_ENABLED:
    EXTENSION_CDN[DIST_PATH] = CDN_BASE


def prefixed(path: str) -> str:
    """Return *path* anchored under the server's ``--prefix`` and ``--root-path``."""
    base = normalize_root_path(state.base_url)
    root = normalize_root_path(state._base_url)
    if root and base != root and not base.startswith(f"{root}/"):
        base = f"{root}{base}"
    return f"{base}{path if path.startswith('/') else '/' + path}"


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
    def _bundle_from_cdn(cls, comm: Comm | None = None) -> bool:
        """Whether a document loads the bundles from the CDN, see ``CDN_ENABLED``."""
        if not CDN_ENABLED or config.autoreload:
            return False
        if comm is None and IS_RELEASE and _settings.resources(default="server") == "cdn":
            return True
        endpoint = notebook_extension_url("static/extensions/panel-flowdash/") is not None
        return bool((comm or state._is_pyodide) and not (config.inline or endpoint))

    def _get_model(
        self,
        doc: Document,
        root: Model | None = None,
        parent: Model | None = None,
        comm: Comm | None = None,
    ) -> Model:
        model = super()._get_model(doc, root, parent, comm)
        bundle = self._bundle_path
        if bundle is not None and self._bundle_from_cdn(comm):
            model.update(bundle="url", esm=f"{CDN_BASE}/{pathlib.Path(bundle).name}")
        return model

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
        return prefixed(path)
