"""The component gallery at ``/components``: searchable cards and a detail panel."""

from __future__ import annotations

import inspect
import pathlib
import typing as t
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, AssetModel
from panel_flowdash.component_spec import ComponentSpec, _ports_from_metadata
from panel_flowdash.namespaces import CORE
from panel_flowdash.port_types import normalize_port_type
from panel_flowdash.routing import navigate
from panel_flowdash.ui.chips import chip_sx as role_chip_sx
from panel_flowdash.ui.compiled import DIST_PATH, CompiledComponent
from panel_flowdash.ui.launcher import unique_title
from panel_flowdash.ui.roles import ROLE_ICONS, ROLES, component_role, is_builtin
from panel_flowdash.value_text import error_text

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.registry import RegistryEntry


DESCRIPTION = "Building blocks for dashboards. Outputs of one connect to inputs of another."

ROLE_FILTERS = {
    "all": "All",
    "source": "Data",
    "transform": "Transforms",
    "view": "Views",
    "widget": "Widgets",
}

ROLE_NAMES = {
    "source": "Data",
    "transform": "Transform",
    "view": "View",
    "widget": "Widget",
    "other": "Component",
}

_NEW_DASHBOARD = {"label": "New dashboard", "icon": "add", "asset_id": None}
_NEW_REPORT = {"label": "New report", "icon": "note_add", "asset_id": None, "kind": REPORT_KIND}

# The dashboard routes' prefix; not imported from the app, which imports this module.
_ASSET_ROUTE_PREFIX = "/asset/"


@dataclass(frozen=True)
class GalleryPort:
    """A component port as the gallery lists it."""

    name: str
    type: str | None = None
    label: str | None = None
    # None for outputs.
    required: bool | None = None


@dataclass(frozen=True)
class DashboardRef:
    """A dashboard or report a component is placed in."""

    asset_id: str
    title: str
    kind: str = DASHBOARD_KIND

    @property
    def path(self) -> str:
        return f"{_ASSET_ROUTE_PREFIX}{self.asset_id}"


@dataclass(frozen=True)
class GalleryEntry:
    """What the gallery shows and searches for one component."""

    component_id: str
    title: str
    role: str
    icon: str | None = None
    description: str | None = None
    module: str | None = None
    tags: tuple[str, ...] = ()
    inputs: tuple[GalleryPort, ...] = ()
    outputs: tuple[GalleryPort, ...] = ()
    ports_known: bool = True
    builtin: bool = False
    page_path: str | None = None
    used_in: tuple[DashboardRef, ...] = ()
    namespace: str | None = None
    """The namespace shown as a chip beside the title, if any."""
    namespaces: tuple[str, ...] = ()
    """The namespace the component lives in, matched by the search."""

    @property
    def role_name(self) -> str:
        return ROLE_NAMES[self.role]

    @property
    def display_icon(self) -> str:
        return self.icon or ROLE_ICONS[self.role]

    @property
    def usage(self) -> str:
        """The usage line of a card, e.g. "In 3 dashboards" or "Built in"."""
        places = _places(self.used_in)
        if self.builtin:
            return f"Built in, in {places}" if places else "Built in"
        return f"In {places}" if places else "Not used yet"

    def input_types(self) -> set[str]:
        return {normalize_port_type(p.type) for p in self.inputs if p.type} - {None}

    def search_text(self) -> str:
        """Return the lowercased title, description, namespace, tags and ports a search looks up."""
        ports = (f"{p.name} {p.label or ''} {p.type or ''}" for p in (*self.inputs, *self.outputs))
        return " ".join(
            [self.title, self.description or "", *self.namespaces, *self.tags, *ports]
        ).lower()

    def matches(self, query: str) -> bool:
        """Whether every word of *query* occurs in :meth:`search_text`, as the gallery page checks."""
        haystack = self.search_text()
        return all(word in haystack for word in query.lower().split())


def _places(refs: Sequence[DashboardRef]) -> str:
    """Count *refs* by kind, e.g. "2 dashboards and 1 report", or "" for none."""
    reports = sum(ref.kind == REPORT_KIND for ref in refs)
    dashboards = len(refs) - reports
    counts = [
        f"{n} {noun}{'' if n == 1 else 's'}"
        for n, noun in ((dashboards, "dashboard"), (reports, "report"))
        if n
    ]
    return " and ".join(counts)


def _ports(spec: ComponentSpec | None, entry: RegistryEntry):
    if spec is None:
        outputs, inputs = _ports_from_metadata(entry.metadata)
    else:
        outputs, inputs = spec.outputs, spec.inputs
    return (
        tuple(GalleryPort(p.name, p.type, p.label, p.required) for p in inputs),
        tuple(GalleryPort(p.name, p.type, p.label) for p in outputs),
    )


def _module_label(entry: RegistryEntry) -> str | None:
    """Return the component's file within its project section, else its module name."""
    path = entry.module_path
    if path is not None:
        path = pathlib.Path(path)
        return f"{path.parent.name}/{path.name}"
    return entry.module_name or None


def _description(entry: RegistryEntry, spec: ComponentSpec | None) -> str | None:
    """Return the declared description, else the first paragraph of the docstring."""
    description = entry.metadata.description or (spec.description if spec else None)
    if description or entry.app is None:
        return description
    # The component's own docstring only: an inherited one describes a base class.
    doc = getattr(entry.app, "__doc__", None)
    if not isinstance(doc, str) or not doc.strip():
        return None
    return " ".join(inspect.cleandoc(doc).split("\n\n")[0].split())


def gallery_entry(
    entry: RegistryEntry,
    spec: ComponentSpec | None = None,
    *,
    page_path: str | None = None,
    used_in: Iterable[DashboardRef] = (),
    component_id: str | None = None,
    chip: bool = False,
) -> GalleryEntry:
    """Describe *entry* for the gallery, offered under *component_id* (by default its own id).

    Until the component is imported (*spec* is None) the ports come from the
    ``provides``/``requires`` declared on ``@register``. As in the palette, a
    component offered under a qualified id, because another namespace shadows
    it, shows its namespace as a chip, which *chip* shows on any card.
    """
    component_id = component_id or entry.app_id
    qualified = ":" in component_id and component_id != entry.app_id
    meta = entry.metadata
    ports_known = spec is not None or bool(meta.provides or meta.requires)
    inputs, outputs = _ports(spec, entry)
    return GalleryEntry(
        component_id=component_id,
        title=entry.title,
        role=component_role(entry, inputs, outputs, ports_known=ports_known),
        icon=meta.icon,
        description=_description(entry, spec),
        module=_module_label(entry),
        tags=tuple(str(tag) for tag in meta.tags),
        inputs=inputs,
        outputs=outputs,
        ports_known=ports_known,
        builtin=is_builtin(entry),
        page_path=page_path,
        used_in=tuple(used_in),
        namespace=entry.namespace if (qualified or chip) else None,
        namespaces=(entry.namespace,) if entry.namespace else (),
    )


def usage_index(
    dashboards: Iterable[AssetModel], entries: Mapping[str, RegistryEntry]
) -> dict[str, list[DashboardRef]]:
    """Map component ids to the dashboards placing them, from the stored models alone.

    Items saved under a component's former id (its ``aliases``) count for it.
    """
    aliases = {alias: cid for cid, entry in entries.items() for alias in entry.metadata.aliases}
    usage: dict[str, list[DashboardRef]] = {}
    for model in dashboards:
        ref = DashboardRef(model.asset_id, model.title, model.kind)
        for cid in dict.fromkeys(
            aliases.get(i.component_id, i.component_id) for i in model.nodes()
        ):
            usage.setdefault(cid, []).append(ref)
    return usage


def _port_payload(port: GalleryPort) -> dict:
    return {"name": port.name, "label": port.label, "type": port.type, "required": port.required}


def entry_payload(entry: GalleryEntry) -> dict:
    """Describe *entry* for the gallery's component: what its card and detail panel show.

    ``search`` is the lowercased text a search matches every word against,
    and ``input_types`` the canonical types its inputs accept.
    """
    return {
        "id": entry.component_id,
        "title": entry.title,
        "role": entry.role,
        "role_name": entry.role_name,
        "icon": entry.display_icon,
        "description": entry.description,
        "module": entry.module,
        "namespace": entry.namespace,
        "usage": entry.usage,
        "inputs": [_port_payload(p) for p in entry.inputs],
        "outputs": [_port_payload(p) for p in entry.outputs],
        "ports_known": entry.ports_known,
        "page": entry.page_path is not None,
        "used_in": [
            {
                "title": ref.title,
                "icon": "article" if ref.kind == REPORT_KIND else "space_dashboard",
                "path": ref.path,
            }
            for ref in entry.used_in
        ],
        "search": entry.search_text(),
        "input_types": sorted(entry.input_types()),
    }


class GalleryBrowser(CompiledComponent):
    """The gallery's cards, search, role chips, type filter and detail panel, as one component.

    The components travel once as a list of :func:`entry_payload` dicts.
    Searching and filtering run in the browser; Python hears the filters and
    the selection as they change, and what the person asks for as messages:
    adding the component somewhere, opening it as a page or opening a
    dashboard it is used in.
    """

    entries = param.List(default=[], doc="The components, in display order.")

    role_labels = param.Dict(default=ROLE_FILTERS, doc="The role chips' labels by role, in order.")

    chip_sx = param.Dict(
        default={
            "on": role_chip_sx("filter", selected=True),
            "off": role_chip_sx("filter", selected=False),
        },
        doc="Internal: the role chips' ``sx`` when selected (``on``) and not (``off``).",
    )

    input_types = param.List(
        default=[], doc="The Accepts menu's types, ``{'key', 'label'}`` each; none hides it."
    )

    add_items = param.List(
        default=[],
        doc="The Add to menu: ``{'label', 'icon', 'asset_id', 'kind'}`` items and None for a divider.",
    )

    description = param.String(default=DESCRIPTION)

    query = param.String(default="", doc="Search text.")

    role = param.String(default="all", doc="The selected role chip.")

    accepts = param.String(default=None, allow_None=True, doc="Only components taking this type.")

    selected = param.String(default=None, allow_None=True, doc="Component shown in the details.")

    _bundle = DIST_PATH / "GalleryBrowser.bundle.js"

    _esm = pathlib.Path(__file__).with_name("gallery_browser.jsx")

    def __init__(self, **params):
        params.setdefault("sizing_mode", "stretch_both")
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._msg_callbacks: list[t.Callable[[dict], t.Any]] = []

    def on_msg(self, callback: t.Callable[[dict], t.Any]):
        """Call ``callback(msg)`` with each message: ``add``, ``page`` or ``open``."""
        self._msg_callbacks.append(callback)

    def _handle_msg(self, msg: t.Any):
        if not isinstance(msg, dict) or msg.get("type") not in ("add", "page", "open"):
            return
        for callback in list(self._msg_callbacks):
            callback(msg)


class ComponentGallery(Viewer):
    """Cards for every component the user may place, with filters and a detail panel.

    Restricted components are left out, as in the editor palette. Usage counts
    come from one listing of the dashboards the user can access, without
    importing anything; :meth:`load` imports the components that do not
    declare their ports, off the event loop, so their ports and roles can be
    shown. The page is one :class:`GalleryBrowser`, which filters in the
    browser.
    """

    accepts = param.String(default=None, allow_None=True, doc="Only components taking this type.")

    query = param.String(default="", doc="Search text.")

    role = param.Selector(default="all", objects=list(ROLE_FILTERS), doc="Role filter.")

    selected = param.String(default=None, allow_None=True, doc="Component shown in the details.")

    def __init__(self, app: FlowDashApp, **params):
        super().__init__(**params)
        self._app = app
        self._entries: dict[str, GalleryEntry] = {}
        self._editable: list[AssetModel] = []
        self._add_targets: list[dict | None] = []
        self.browser = GalleryBrowser(
            query=self.query,
            role=self.role,
            accepts=self.accepts,
            selected=self.selected,
            css_classes=["flowdash-gallery-page"],
        )
        self.browser.on_msg(self._on_msg)
        self.browser.param.watch(self._from_browser, ["query", "role", "accepts", "selected"])
        self.param.watch(self._to_browser, ["query", "role", "accepts", "selected"])
        self.refresh()

    def __panel__(self):
        """Return the gallery's component."""
        return self.browser

    def _from_browser(self, *events):
        values = {e.name: e.new for e in events}
        if values.get("role") not in (None, *ROLE_FILTERS):
            values.pop("role")
        self.param.update(values)

    def _to_browser(self, *events):
        self.browser.param.update({e.name: e.new for e in events})

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def _usable(self) -> dict[str, RegistryEntry]:
        app = self._app
        return {
            cid: entry
            for cid, entry in app._component_entries.items()
            if app._can_use_component(entry) and app._editor._placement_refusal(cid) is None
        }

    def _page_path(self, cid: str) -> str | None:
        app = self._app
        entry = app._page_entries.get(cid)
        if entry is None or not app._can_access_entry(entry):
            return None
        return entry.page_path

    async def load(self):
        """Import the components whose ports are not declared, then show their ports.

        Imports run off the event loop; components declaring ``provides`` or
        ``requires`` on ``@register`` are listed without being imported.
        """
        pending = [e.component_id for e in self._entries.values() if not e.ports_known]
        if not pending:
            return
        await self._app._ensure_components_loaded(pending)
        self.refresh()

    def refresh(self):
        """Rebuild the entries from the registry and one dashboard listing."""
        app = self._app
        usable = self._usable()
        dashboards = [
            d
            for d in app.store.list_accessible(
                app._identity, default_allow=app._default_allow(), kind=None
            )
            if d.kind in (DASHBOARD_KIND, REPORT_KIND) and app._kind_on(d.kind)
        ]
        self._editable = [d for d in dashboards if app._can_edit_dashboard(d)]
        usage = usage_index(dashboards, usable)
        specs = app._editor._component_specs
        # Every card names its namespace once several besides the built-ins are listed.
        chips = len({entry.namespace for entry in usable.values()} - {CORE}) > 1
        entries = [
            gallery_entry(
                entry,
                specs.get(cid),
                page_path=self._page_path(cid),
                used_in=usage.get(cid, ()),
                component_id=cid,
                chip=chips and entry.namespace != CORE,
            )
            for cid, entry in usable.items()
        ]
        entries.sort(key=lambda e: (ROLES.index(e.role), e.title.casefold()))
        self._entries = {e.component_id: e for e in entries}
        if self.selected not in self._entries:
            self.selected = None
        self.browser.param.update(
            entries=[entry_payload(e) for e in entries],
            input_types=[
                {"key": key, "label": label} for key, label in self.input_types().items()
            ],
            add_items=self.add_targets(),
        )

    @property
    def entries(self) -> list[GalleryEntry]:
        """The listed components, in display order."""
        return list(self._entries.values())

    def input_types(self) -> dict[str, str]:
        """Map the input types of the listed components from canonical to display name."""
        types: dict[str, str] = {}
        for entry in self._entries.values():
            for port in entry.inputs:
                canonical = normalize_port_type(port.type)
                if canonical is not None:
                    types.setdefault(canonical, port.type)
        return dict(sorted(types.items(), key=lambda kv: kv[1].casefold()))

    def add_targets(self) -> list[dict | None]:
        """Return the Add to menu: editable dashboards, then reports, then New, with dividers."""
        dashboards = [d for d in self._editable if d.kind != REPORT_KIND]
        reports = [d for d in self._editable if d.kind == REPORT_KIND]
        items = [
            *({"label": d.title, "icon": "dashboard", "asset_id": d.asset_id} for d in dashboards),
            *([None] if dashboards else []),
            *({"label": d.title, "icon": "article", "asset_id": d.asset_id} for d in reports),
            *([None] if reports else []),
            *([dict(_NEW_DASHBOARD)] if self._app._kind_on(DASHBOARD_KIND) else []),
            *([dict(_NEW_REPORT)] if self._app._kind_on(REPORT_KIND) else []),
        ]
        while items and items[-1] is None:
            items.pop()
        return items

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_msg(self, msg: dict):
        kind = msg["type"]
        component_id = msg.get("id")
        if component_id not in self._entries:
            return
        if kind == "open":
            self._on_used_in(component_id, msg.get("path"))
        elif kind == "page":
            self._open_page(component_id)
        elif kind == "add":
            index = msg.get("index")
            items = self.browser.add_items
            if isinstance(index, int) and 0 <= index < len(items) and items[index] is not None:
                self._add(component_id, items[index])

    def _on_used_in(self, component_id: str, path: t.Any):
        if any(ref.path == path for ref in self._entries[component_id].used_in):
            self._app._request_navigation(path)

    def _open_page(self, component_id: str):
        entry = self._entries.get(component_id)
        if entry is not None and entry.page_path:
            self._app._request_navigation(entry.page_path)

    def _add(self, component_id: str, item: dict):
        pn.state.execute(
            partial(
                self.add_to_dashboard,
                component_id,
                item.get("asset_id"),
                kind=item.get("kind", DASHBOARD_KIND),
            )
        )

    def _new_dashboard_title(self, entry: GalleryEntry, kind: str = DASHBOARD_KIND) -> str:
        noun = "report" if kind == REPORT_KIND else "dashboard"
        return unique_title(self._app.store, self._app._user_id, f"{entry.title} {noun}", kind)

    # Locked for the same reason as FlowDashApp._load_page_layout.
    @pn.io.with_lock
    async def add_to_dashboard(
        self, component_id: str, asset_id: str | None = None, *, kind: str = DASHBOARD_KIND
    ):
        """Open a dashboard or report in the editor with *component_id* placed on it.

        Without *asset_id* a new dashboard, or report with *kind*, named
        after the component is created first. On a report the component is
        shown as a block at its end. The placement is left unsaved, like any
        edit. Returns the new instance id, or None if nothing was placed.
        """
        app = self._app
        entry = self._entries.get(component_id)
        if entry is None or (asset_id is None and not app._kind_on(kind)):
            return None
        if asset_id is None and kind == REPORT_KIND:
            try:
                created = app.store.create_asset(
                    app._user_id, self._new_dashboard_title(entry, REPORT_KIND), kind=REPORT_KIND
                )
            except Exception as exc:
                app._notify_store_failure("create", exc)
                return None
            app._refresh_sidebar_dashboards()
            asset_id = created.asset_id
        if asset_id is None:
            # The component goes on it, so it is no blank dashboard to start with a question.
            if not app._create_new_dashboard(self._new_dashboard_title(entry), ask=False):
                return None
        else:
            model = app.store.load_for_access(
                app._identity, asset_id, default_allow=app._default_allow()
            )
            if model is not None and not app._kind_on(model.kind):
                app._notify(
                    "info",
                    f"{model.kind.capitalize()}s are turned off in this app.",
                    duration=4000,
                )
                return None
            navigate(f"{_ASSET_ROUTE_PREFIX}{asset_id}", "?edit=true")
            generation = app._begin_navigation()
            await app._run_navigation_task(
                app._load_dashboard(asset_id, edit=True, generation=generation)
            )
            current = app._current_dashboard
            if (
                not app._is_current_navigation(generation)
                or current is None
                or current.asset_id != asset_id
            ):
                return None
        editor = app._editor
        if not editor.editable or editor.read_only:
            noun = "report" if editor.is_report else "dashboard"
            app._notify("error", f"You cannot edit this {noun}.", duration=4000)
            return None
        try:
            instance_id = editor.add_component(component_id)
            if editor.is_report:
                editor.show_in_report(instance_id)
        except (KeyError, PermissionError, ValueError) as exc:
            app._notify("error", error_text(exc).strip("'\""), duration=5000)
            return None
        app._notify("success", f'Added "{entry.title}". Save to keep it.', duration=3000)
        return instance_id
