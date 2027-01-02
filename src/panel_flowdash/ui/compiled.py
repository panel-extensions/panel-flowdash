"""fd's compiled components, which import React and MUI from the page's bundle, and their dist."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import pathlib
import shutil
import typing as t
from dataclasses import dataclass
from functools import cache, lru_cache

import param
from bokeh.document import Document
from bokeh.embed.bundle import extension_dirs
from bokeh.settings import settings as _settings
from packaging.version import Version
from panel.config import config
from panel.custom import JSComponent
from panel.io.reload import watch
from panel.io.resources import (
    EXTENSION_CDN,
    imported_stylesheet,
    notebook_extension_url,
    set_resource_mode,
    stylesheet_scope,
)
from panel.io.save import save
from panel.io.state import state
from panel.models.esm import ReactComponent
from panel.reactive import Reactive
from panel.ui import HTML
from panel.ui.base import MaterialUIComponent
from panel.viewable import Viewable
from pyviz_comms import Comm

from panel_flowdash.routing import server_prefix
from panel_flowdash.ui._material import CDN_DIST as MUI_CDN_DIST

logger = logging.getLogger(__name__)

_PACKAGE_PATH = pathlib.Path(__file__).parents[1]

#: Where ``scripts/compile_components.py`` writes the bundles. Panel serves the
#: directory at ``static/extensions/panel-flowdash/``, and the Jupyter server
#: extension finds it from the package name without importing it.
DIST_PATH = _PACKAGE_PATH / "dist"

# Panel selects the export by class name. Share the source and bundle names
# with the build hook, which cannot import FlowDash in an isolated build.
_SCRIPTS = {
    name: (_PACKAGE_PATH / source, DIST_PATH / f"{bundle}.bundle.js")
    for bundle, entries in json.loads((_PACKAGE_PATH / "js.json").read_bytes()).items()
    for name, source in entries.items()
}

_CSS = json.loads((_PACKAGE_PATH / "css.json").read_bytes())
_CSS_BUNDLES = {name: bundle for bundle, names in _CSS["bundles"].items() for name in names}
_SCOPED_SHEETS = {
    name for names in _CSS["bundles"].values() if len(names) > 1 for name in names
}.difference(_CSS["unscoped"])


def _sheet_classes(names: t.Iterable[str], classes: t.Iterable[str]) -> list[str]:
    scopes = (f"fd-css-{name}" for name in names if name in _SCOPED_SHEETS)
    return list(dict.fromkeys([*classes, *scopes]))


try:
    __version__ = importlib.metadata.version("panel-flowdash")
except importlib.metadata.PackageNotFoundError:
    __version__ = "0.0.0"

_MUI_SIDECAR = "./static/extensions/panel-material-ui/panel-material-ui.bundle.js"


def _register_cdn(version: str) -> None:
    """Register the versioned CDN root for releases when PANEL_FLOWDASH_CDN is enabled."""
    if os.environ.get("PANEL_FLOWDASH_CDN", "").lower() not in ("1", "true", "yes"):
        return
    parsed = Version(version)
    if version == "0.0.0" or parsed.epoch or len(parsed.release) != 3:
        return
    if parsed.is_devrelease or parsed.is_postrelease or parsed.local:
        return
    # Like panel-material-ui, the override includes the tag's leading v.
    root = os.environ.get("PANEL_FLOWDASH_CDN_ROOT", "https://cdn.holoviz.org/panel-flowdash/v")
    EXTENSION_CDN[DIST_PATH] = f"{root}{version}"


extension_dirs["panel-flowdash"] = DIST_PATH
_register_cdn(__version__)


def prefixed(path: str, doc: Document | None = None) -> str:
    """Return *path* anchored under the server's ``--prefix`` and ``--root-path``."""
    return f"{server_prefix(doc)}{path if path.startswith('/') else '/' + path}"


@lru_cache(maxsize=1)
def _manifest(path: pathlib.Path, modified: int | None) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8"))


def _asset_digest(path: pathlib.Path, name: str) -> str:
    index = DIST_PATH / "manifest.json"
    digest = None
    if index.is_file():
        modified = index.stat().st_mtime_ns if config.autoreload else None
        digest = _manifest(index, modified).get(name)
    if not digest or not path.is_file():
        raise FileNotFoundError(
            f"Missing FlowDash asset {name} or its entry in manifest.json. Run 'pixi run compile'."
        )
    return digest


_cached_digest = cache(_asset_digest)


def _server(doc: Document | None) -> bool:
    return bool(doc and doc.session_context and doc.session_context.server_context)


@cache
def _warn_unserved() -> None:
    logger.warning(
        "FlowDash components cannot load JavaScript without a server or local files. "
        "Use panel_flowdash.ui.compiled.save_offline and serve the directory over HTTP, "
        "enable Panel's Jupyter server extension, or set PANEL_FLOWDASH_CDN=1 once "
        "the assets for this release are published."
    )


def asset_url(path: pathlib.Path, doc: Document | None, *, inline_fallback: bool = False) -> str:
    """Resolve a dist path for the document instead of the current browser route.

    Outside a server, bundles without an inline fallback need a Jupyter
    endpoint, a registered CDN or HTTP-served sidecars from save_offline.
    """
    name = path.relative_to(DIST_PATH).as_posix()
    endpoint = f"static/extensions/panel-flowdash/{name}"
    mode = _settings.resources(default="server")
    served = _server(doc)
    offline = mode == "inline" or config.inline
    notebook = None if served or offline else notebook_extension_url(endpoint)
    cdn = EXTENSION_CDN.get(DIST_PATH)
    if cdn and not config.autoreload and not notebook and not offline:
        if not served or mode == "cdn":
            return f"{cdn}/{name}"
    if config.autoreload:
        watch(str(DIST_PATH / "manifest.json"))
        digest = _asset_digest(path, name)
    else:
        digest = _cached_digest(path, name)
    url = prefixed(endpoint, doc) if served else notebook
    if not url:
        if path.suffix == ".js" and not inline_fallback and not isinstance(doc, _OfflineDocument):
            _warn_unserved()
        url = f"./{endpoint}"
    return f"{url}?v={digest}"


def save_offline(view: Viewable, filename: pathlib.Path) -> None:
    """Save a component with local sidecars. Serve the directory over HTTP for module imports."""
    doc = _OfflineDocument()
    # Request a URL for pmui's own components too, then point them at the same
    # bundle as the shims. Inlining their bundle would create a second React.
    with config.set(inline=False, notebook_resources="cdn"), set_resource_mode("inline"):
        doc.add_root(view.get_root(doc, Comm()))
    for model in doc.select({"type": ReactComponent}):
        if model.esm == MUI_CDN_DIST:
            model.update(
                esm=_MUI_SIDECAR,
                css_bundle=_MUI_SIDECAR.removesuffix(".js") + ".css",
                importmap={},
            )
    for name in ("panel-flowdash", "panel-material-ui"):
        shutil.copytree(
            extension_dirs[name], filename.parent / "static/extensions" / name, dirs_exist_ok=True
        )
    # The default template would add CDN links for the theme and favicons.
    links = {"material_ui": False, "app_favicon": "", "apple_icon": ""}
    save(doc, filename, resources="inline", template_variables=links)


class _OfflineDocument(Document):
    """A document for which save_offline supplies the JavaScript sidecars."""


@dataclass(frozen=True)
class AssetSheet:
    """A packaged stylesheet that only an asset-aware component can resolve."""

    name: str

    def __post_init__(self) -> None:
        """Require a manifest entry even when inlining the source CSS."""
        if self.name not in _CSS_BUNDLES:
            raise ValueError(f"Unknown FlowDash stylesheet name: {self.name!r}")

    def url(self, doc: Document | None) -> str | None:
        """Return None when a standalone document needs inline CSS."""
        url = asset_url(DIST_PATH / "css" / f"{_CSS_BUNDLES[self.name]}.css", doc)
        return None if url.startswith("./static/extensions/") else url

    def text(self) -> str:
        """Keep raw CSS available to standalone documents and hosts that combine sheets."""
        return _css_text(self.name)


@cache
def _css_text(name: str) -> str:
    return (DIST_PATH.parent / "css" / f"{name}.css").read_text(encoding="utf-8")


def stylesheet(name: str) -> str:
    """Resolve an ordinary Panel widget's instance stylesheet in the current session."""
    sheet = AssetSheet(name)
    return sheet.url(state.curdoc) or sheet.text()


def sheet_params(*names: str, css_classes=(), stylesheets=()) -> dict[str, list[str]]:
    """Opt an ordinary widget into just its rules in a shared shadow-root sheet."""
    sheets = [stylesheet(name) for name in names]
    return {
        "css_classes": _sheet_classes(names, css_classes),
        "stylesheets": list(dict.fromkeys([*sheets, *stylesheets])),
    }


def add_sheet(widget: Viewable, name: str) -> None:
    """Append a sheet to an existing widget even if it already loads the bundle."""
    if isinstance(widget, AssetStylesheets):
        asset = AssetSheet(name)
        if asset not in widget._asset_stylesheets and asset not in widget.stylesheets:
            widget.stylesheets = [*widget.stylesheets, asset]
        return
    sheet = stylesheet(name)
    updates = {}
    if sheet not in widget.stylesheets:
        updates["stylesheets"] = [*widget.stylesheets, sheet]
    classes = _sheet_classes([name], widget.css_classes)
    if classes != widget.css_classes:
        updates["css_classes"] = classes
    if updates:
        widget.param.update(**updates)


class AssetStylesheets(param.Parameterized):
    """Resolve packaged instance stylesheets before Panel shares them by URL."""

    stylesheets = param.List(
        default=[],
        item_type=(str, AssetSheet),
        allow_refs=True,
        nested_refs=True,
        doc="""CSS strings, stylesheet URLs or packaged FlowDash sheets.""",
    )

    # Panel treats class _stylesheets as paths. Keep packaged sheets typed until
    # the model's document is known, ahead of any caller overrides.
    _asset_stylesheets: t.ClassVar[tuple[AssetSheet, ...]] = ()

    def _process_param_change(self, params):
        if "stylesheets" in params or "css_classes" in params:
            sheets = [*self._asset_stylesheets, *params.get("stylesheets", self.stylesheets)]
            names = [s.name for s in sheets if isinstance(s, AssetSheet)]
            params = dict(params)
            if "stylesheets" in params:
                params["stylesheets"] = sheets
            classes = params.get("css_classes", self.css_classes)
            params["css_classes"] = _sheet_classes(names, classes)
        return super()._process_param_change(params)

    def _resolve_stylesheets(self, properties, doc):
        if "stylesheets" in properties:
            sheets = []
            seen = set()
            for sheet in properties["stylesheets"]:
                if isinstance(sheet, AssetSheet):
                    url = sheet.url(doc)
                    if url in seen:
                        continue
                    if url:
                        seen.add(url)
                    sheet = imported_stylesheet(url) if url else sheet.text()
                sheets.append(sheet)
            properties["stylesheets"] = sheets
        super()._resolve_stylesheets(properties, doc)


class AssetHTML(AssetStylesheets, HTML):
    """HTML pane for packaged stylesheets, excluded from automatic pane selection."""

    __abstract = True

    # Sync sheets on the pane itself, not its wrapper Row, which only accepts strings.
    _skip_layoutable = (*HTML._skip_layoutable, "stylesheets")

    @property
    def _synced_params(self) -> list[str]:
        return [*super()._synced_params, "stylesheets"]


class _Compiled(AssetStylesheets):
    """Use the manifest for both plain JavaScript and Material UI bundles."""

    _self_contained: t.ClassVar[bool] = False
    _warned_missing: t.ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        """Warn once when a component's bundle was never compiled.

        Panel serves a bundle path without checking it exists, so such a
        component would silently fail to render.
        """
        super().__init_subclass__(**kwargs)
        bundle = cls.__dict__.get("_bundle")
        if isinstance(bundle, os.PathLike) and not os.path.isfile(bundle):
            if not _Compiled._warned_missing:
                _Compiled._warned_missing = True
                logger.warning(
                    "panel-flowdash's compiled component bundles are missing (%s). "
                    "Run `pixi run compile` or `python scripts/compile_components.py` "
                    "in the checkout, or reinstall the package.",
                    os.fspath(bundle),
                )

    def _get_properties(self, doc):
        props = super()._get_properties(doc)
        if self._bundle is not None:
            # Panel can share a self-contained bundle in a standalone document.
            # React imports need the page's import map and HTTP sidecars instead.
            inline = (
                self._self_contained
                and not isinstance(doc, _OfflineDocument)
                and props["bundle"] not in (None, "url")
            )
            url = asset_url(self._bundle, doc, inline_fallback=inline)
            if not inline or not url.startswith("./static/extensions/"):
                props.update(bundle="url", esm=url)
        return props

    def _setup_autoreload(self):
        # Watch the manifest instead of letting Panel send raw source on edits.
        Reactive._setup_autoreload(self)


class CompiledJSComponent(_Compiled, JSComponent):
    """A JSComponent loaded from a built FlowDash module."""

    _self_contained = True

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        """Use the same class name to find the sources here and the export in Panel."""
        if cls.__name__ not in _SCRIPTS:
            raise KeyError(f"Register {cls.__name__} in panel_flowdash/js.json")
        cls._esm, cls._bundle = _SCRIPTS[cls.__name__]
        super().__init_subclass__(**kwargs)

    @classmethod
    def _notebook_bundle_url(cls, esm_path):
        # save(resources="inline") inside Jupyter must still embed the file.
        if _settings.resources(default="server") == "inline":
            return None
        return super()._notebook_bundle_url(esm_path)


class CompiledComponent(_Compiled, MaterialUIComponent):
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

    @classmethod
    def _shared_bundle_url(cls, doc: Document | None, comm: Comm | None) -> str:
        url = super()._shared_bundle_url(doc, comm)
        if not _server(doc):
            if config.inline or _settings.resources(default="server") == "inline":
                return _MUI_SIDECAR
            return url
        if "://" in url or url.startswith("/"):
            return url
        path = url.removeprefix("./")
        while path.startswith("../"):
            path = path[3:]
        return prefixed(path, doc)

    def _with_bundle_css(self, stylesheets: list, doc: Document | None, comm: Comm | None) -> list:
        # panel-material-ui adds a new sheet of its bundle to each compiled component's
        # model; share one per Document, as Panel does with the sheets it resolves.
        url = self._shared_css_url(doc, comm)
        with stylesheet_scope(doc):
            sheet = imported_stylesheet(url)
        if doc is not None:
            state._stylesheets.setdefault(doc, {}).setdefault(url, sheet)
        return [*stylesheets, sheet]
