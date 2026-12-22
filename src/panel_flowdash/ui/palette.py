"""The editor's component palette: a search field over components grouped by role."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import typing as t
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace

import panel as pn
import param
from panel.custom import Child
from panel.viewable import Viewer

from panel_flowdash.component_spec import ComponentSpec, _ports_from_metadata
from panel_flowdash.registry import RegistryEntry
from panel_flowdash.ui.compiled import CompiledJSComponent
from panel_flowdash.ui.roles import ROLE_ICONS, component_role
from panel_flowdash.ui.tokens import RADIUS, SURFACE_CARD

logger = logging.getLogger(__name__)

# Palette group order; "other" holds components whose ports are unknown until imported.
ROLES = ("source", "transform", "view", "other", "widget")

ROLE_LABELS = {
    "source": "Data sources",
    "transform": "Transforms",
    "view": "Views",
    "other": "Components",
    "widget": "Widgets",
}

HINT = (
    "Drag onto the canvas, or drop on a port to add and connect in one step. "
    "Click to add without connecting."
)

EMPTY_MESSAGE = "No components match"

_PALETTE_SX = {
    "px": 0.5,
    "& .MuiListItemButton-root": {"borderRadius": 1, "py": 0.5, "minHeight": 0, "gap": 1.5},
    "& .MuiListItemButton-root:hover .MuiListItemText-primary": {"textDecoration": "none"},
    "& .MuiListItemText-root": {"my": 0, "minWidth": 0},
    "& .MuiListItemText-primary": {"fontSize": "0.8125rem", "fontWeight": 500},
    "& .MuiListItemText-secondary": {
        "fontSize": "0.6875rem",
        "lineHeight": 1.4,
        "color": "text.secondary",
        "whiteSpace": "nowrap",
        "overflow": "hidden",
        "textOverflow": "ellipsis",
    },
    # Text with an icon token is wrapped in an inline-flex span, which needs
    # bounds for its text to be ellipsized.
    "& .MuiListItemText-secondary > span": {"maxWidth": "100%"},
    "& .MuiListItemText-secondary > span > span:last-child": {
        "minWidth": 0,
        "display": "block",
        "overflow": "hidden",
        "textOverflow": "ellipsis",
    },
    "& .MuiListItemIcon-root": {
        "width": 32,
        "height": 32,
        "flex": "none",
        "pr": "0 !important",
        "borderRadius": 1,
        "alignItems": "center",
        "justifyContent": "center",
        "bgcolor": "rgba(var(--mui-palette-primary-mainChannel) / 0.12)",
    },
    "& .MuiListItemIcon-root:has(.MuiIcon-colorAction)": {"bgcolor": "action.hover"},
    "& .MuiListItemIcon-root .MuiIcon-root": {"fontSize": "1.25rem"},
    # The drag handle is drawn in CSS, so the item stays one MenuList entry
    # whose drag payload and click behave exactly as before.
    "& .MuiListItemButton-root[draggable='true']::after": {
        "content": '"drag_indicator"',
        "fontFamily": "'Material Icons'",
        "fontSize": "1.25rem",
        "lineHeight": 1,
        "color": "text.disabled",
        "ml": "auto",
        "opacity": 0,
        "fontFeatureSettings": '"liga"',
    },
    "& .MuiListItemButton-root[draggable='true']:hover::after": {"opacity": 1},
    # Group headers are the list's direct children; components sit in their collapses.
    "& > .MuiListItemButton-root": {"mt": 1, "py": 0.25},
    "& > .MuiListItemButton-root .MuiListItemText-primary": {
        "fontSize": "0.75rem",
        "fontWeight": 500,
        "color": "text.secondary",
    },
    "& > .MuiListItemButton-root .MuiIconButton-root": {"p": 0.25, "color": "text.secondary"},
    # A namespace chip follows the title as an icon token and the namespace's
    # name (see PaletteEntry.item), the label's second and third spans.
    "& .MuiListItemText-primary > span > span:nth-of-type(n+2)": {
        "bgcolor": "action.selected",
        "color": "text.secondary",
        "fontSize": "0.6875rem",
        "fontWeight": 400,
        "lineHeight": 1.6,
    },
    "& .MuiListItemText-primary > span > span:nth-of-type(2)": {
        "borderRadius": f"{RADIUS['full']}px 0 0 {RADIUS['full']}px",
        "pl": 1,
        "ml": 0.5,
        "alignSelf": "stretch",
    },
    "& .MuiListItemText-primary > span > span:nth-of-type(3)": {
        "borderRadius": f"0 {RADIUS['full']}px {RADIUS['full']}px 0",
        "pr": 1,
        "pl": 0.25,
        "ml": "-0.25em",
    },
}

#: The icon of a namespace chip.
NAMESPACE_ICON = "inventory_2"

_TOUCH_PALETTE_SX = {
    **_PALETTE_SX,
    "& .MuiListItemButton-root": {**_PALETTE_SX["& .MuiListItemButton-root"], "minHeight": 48},
}


@dataclass(frozen=True)
class PalettePort:
    """A port as the palette summarizes and searches it."""

    name: str
    type: str | None = None


@dataclass(frozen=True)
class PaletteEntry:
    """What the palette shows and searches for one component."""

    component_id: str
    title: str
    role: str
    icon: str | None = None
    description: str | None = None
    tags: tuple[str, ...] = ()
    inputs: tuple[PalettePort, ...] = ()
    outputs: tuple[PalettePort, ...] = ()
    placed: bool = False
    draggable: bool = True
    config: Mapping[str, t.Any] | None = None
    """The config a preset entry places the component with."""
    tooltip: str | None = None
    namespace: str | None = None
    """The namespace shown as a chip beside the title, if any."""
    namespaces: tuple[str, ...] = ()
    """The namespace the component lives in, matched by the search."""

    @property
    def summary(self) -> str:
        """Port summary such as ``in: dataset, out: filtered (DataFrame)``.

        Types are spelled out for the last group only: that is the side a
        component is usually wired from, and it keeps the line short.
        """
        groups = [("in", self.inputs), ("out", self.outputs)]
        groups = [(label, ports) for label, ports in groups if ports]
        parts = []
        for index, (label, ports) in enumerate(groups):
            typed = index == len(groups) - 1
            names = ", ".join(
                f"{port.name} ({port.type})" if typed and port.type else port.name
                for port in ports
            )
            parts.append(f"{label}: {names}")
        return ", ".join(parts)

    def matches(self, query: str) -> bool:
        """Whether every word of *query* occurs in the title, description, namespace, tags or ports."""
        words = query.lower().split()
        if not words:
            return True
        haystack = " ".join(
            [
                self.title,
                self.description or "",
                *self.namespaces,
                *self.tags,
                *(f"{port.name} {port.type or ''}" for port in (*self.inputs, *self.outputs)),
            ]
        ).lower()
        return all(word in haystack for word in words)

    def item(self) -> dict[str, t.Any]:
        """Return the MenuList item for this entry."""
        secondary = self.summary
        if self.placed:
            prefix = ":material/check_circle@color=primary: Placed"
            secondary = f"{prefix}, {secondary}" if secondary else prefix
        label = self.title
        if self.namespace:
            label = f"{label}:material/{NAMESPACE_ICON}:{self.namespace}"
        return {
            "label": label,
            "secondary": secondary or None,
            "icon": self.icon or ROLE_ICONS[self.role],
            "color": "action" if self.role == "widget" else "primary",
            "tooltip": self.tooltip or self.description or None,
            "component_id": self.component_id,
            "draggable": self.draggable,
            **({"config": dict(self.config)} if self.config is not None else {}),
        }


def palette_entry(
    entry: RegistryEntry,
    spec: ComponentSpec | None = None,
    *,
    placed: bool = False,
    component_id: str | None = None,
    chip: bool = False,
) -> PaletteEntry:
    """Describe *entry* for the palette.

    Components are imported lazily, so until *spec* exists the ports come from
    the ``provides``/``requires`` declared on ``@register``. *component_id* is
    the id the editor offers the component under, by default its own; a
    qualified one, of a component another namespace shadows, is named in the
    tooltip and shows the namespace as a chip, which *chip* shows on any card.
    """
    component_id = component_id or entry.app_id
    qualified = ":" in component_id and component_id != entry.app_id
    meta = entry.metadata
    # An undecorated port list is introspected from a Viewer on import.
    ports_known = spec is not None or bool(meta.provides or meta.requires)
    if spec is None:
        outputs, inputs = _ports_from_metadata(meta)
    else:
        outputs, inputs = spec.outputs, spec.inputs
    in_ports = tuple(PalettePort(p.label or p.name, p.type) for p in inputs)
    out_ports = tuple(PalettePort(p.label or p.name, p.type) for p in outputs)
    description = meta.description or (spec.description if spec is not None else None)
    return PaletteEntry(
        component_id=component_id,
        title=entry.title,
        role=component_role(entry, in_ports, out_ports, ports_known=ports_known),
        icon=meta.icon,
        description=description,
        tags=tuple(str(tag) for tag in meta.tags),
        inputs=in_ports,
        outputs=out_ports,
        placed=placed,
        draggable=not (placed and meta.singleton),
        tooltip=f"{component_id}: {description}"
        if qualified and description
        else (component_id if qualified else None),
        namespace=entry.namespace if (qualified or chip) else None,
        namespaces=(entry.namespace,) if entry.namespace else (),
    )


def component_presets(
    entry: RegistryEntry, context: Mapping[str, t.Any] | None, failed: list[bool] | None = None
) -> list[dict[str, t.Any]]:
    """Return the presets ``register(palette_presets=...)`` gives *entry* for *context*.

    Each is a dict with a ``title``, a JSON-serializable ``config`` dict and
    optionally an ``id``, ``description``, ``tooltip``, ``tags`` and
    ``icon``, plus the ``key`` that identifies it (a hash of its ``id``,
    or else of its title and config). Malformed ones are skipped and a failing hook
    gives none.
    """
    hook = entry.metadata.palette_presets
    if hook is None:
        return []
    try:
        presets = list(hook(dict(context or {})) or [])
    except Exception:
        logger.exception("palette_presets of '%s' failed", entry.app_id)
        if failed is not None:
            failed.append(True)
        return []
    valid = []
    for preset in presets:
        if not (
            isinstance(preset, Mapping)
            and isinstance(preset.get("title"), str)
            and preset["title"]
            and isinstance(preset.get("config"), Mapping)
        ):
            logger.warning("Skipping a malformed palette preset of '%s': %r", entry.app_id, preset)
            continue
        try:
            config = json.dumps(preset["config"], sort_keys=True)
        except (TypeError, ValueError) as exc:
            logger.warning(
                "Skipping the palette preset %r of '%s': its config is not JSON-serializable (%s)",
                preset["title"],
                entry.app_id,
                exc,
            )
            continue
        given = preset.get("id")
        identity = (
            f"id\0{given}" if isinstance(given, str) and given else f"{preset['title']}\0{config}"
        )
        key = hashlib.sha1(identity.encode()).hexdigest()[:12]
        valid.append({**preset, "key": key})
    return valid


# Seconds a failed hook is not asked again, so a hook that fails while typing is
# asked again soon rather than once per keystroke or only after the context changes.
PRESET_RETRY = 5.0


class _Snapshot:
    """The context's values, and the items of the dicts and lists in it, compared by identity.

    It holds the objects themselves rather than their ids, so a replaced
    value cannot reuse the id of the one it replaced.
    """

    def __init__(self, context: Mapping[str, t.Any] | None):
        self.items = [(key, value, self._inner(value)) for key, value in (context or {}).items()]

    @staticmethod
    def _inner(value: t.Any) -> list[tuple[t.Any, t.Any]] | None:
        if isinstance(value, Mapping):
            return list(value.items())
        if isinstance(value, list):
            return list(enumerate(value))
        return None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _Snapshot) or len(self.items) != len(other.items):
            return False
        for (key, value, inner), (okey, ovalue, oinner) in zip(
            self.items, other.items, strict=True
        ):
            if key != okey or value is not ovalue or (inner is None) != (oinner is None):
                return False
            if inner is not None and (
                len(inner) != len(oinner)
                or any(a != c or b is not d for (a, b), (c, d) in zip(inner, oinner, strict=True))
            ):
                return False
        return True

    __hash__ = None


def editor_presets(editor: t.Any, entry: RegistryEntry) -> list[dict[str, t.Any]]:
    """Return the presets of *entry* for *editor*, asking its hook again only when the context changes.

    A hook that failed is asked again after ``PRESET_RETRY`` seconds.
    """
    cache = editor.__dict__.setdefault("_palette_presets_cache", {})
    hook = entry.metadata.palette_presets
    snapshot = _Snapshot(editor.context)
    cached = cache.get(entry.qualified_id)
    now = time.monotonic()
    if (
        cached is None
        or cached[0] is not hook
        or cached[1] != snapshot
        or (cached[3] is not None and now >= cached[3])
    ):
        failed: list[bool] = []
        presets = component_presets(entry, editor.context, failed)
        cached = cache[entry.qualified_id] = (
            hook,
            snapshot,
            presets,
            now + PRESET_RETRY if failed else None,
        )
    return cached[2]


def preset_entries(
    base: PaletteEntry, presets: Iterable[Mapping[str, t.Any]]
) -> list[PaletteEntry]:
    """Return palette entries for *presets* of the component *base* describes, with its ports."""
    return [
        replace(
            base,
            title=preset["title"],
            description=preset.get("description") or base.description,
            tooltip=preset.get("tooltip"),
            icon=preset.get("icon") or base.icon,
            tags=(*base.tags, *(str(tag) for tag in preset.get("tags") or ())),
            placed=False,
            config=dict(preset["config"]),
        )
        for preset in presets
    ]


def palette_items(entries: Iterable[PaletteEntry], query: str = "") -> list[dict[str, t.Any]]:
    """MenuList items for the *entries* matching *query*, one group per role."""
    groups: dict[str, list[dict[str, t.Any]]] = {role: [] for role in ROLES}
    for entry in entries:
        if entry.matches(query):
            groups[entry.role].append(entry.item())
    return [
        {
            "label": ROLE_LABELS[role],
            "icon": None,
            "draggable": False,
            "selectable": False,
            "items": items,
        }
        for role, items in groups.items()
        if items
    ]


_SEARCH_SX = {
    "& .MuiOutlinedInput-root": {"borderRadius": 2, "bgcolor": "action.hover", "pl": 1.5},
    "& .MuiOutlinedInput-notchedOutline": {"borderColor": "transparent"},
    # Adornments drawn in CSS, as TextInput has none: a search icon and the `/` key.
    "& .MuiOutlinedInput-root::before": {
        "content": '"search"',
        "fontFamily": "'Material Icons'",
        "fontSize": "1.25rem",
        "color": "text.secondary",
        "fontFeatureSettings": '"liga"',
    },
    "& .MuiOutlinedInput-root::after": {
        "content": '"/"',
        "mr": 1.5,
        "px": 0.5,
        "fontSize": "0.75rem",
        "lineHeight": "16px",
        "borderRadius": 1,
        "border": 1,
        "borderColor": "divider",
        "color": "text.secondary",
    },
    "& .MuiOutlinedInput-root.Mui-focused::after": {"display": "none"},
    "& .MuiOutlinedInput-input": {"px": 1},
}


class SearchShortcut(CompiledJSComponent):
    """Shows ``search`` and focuses its input when ``/`` is pressed outside a text field.

    Escape in the field clears it.
    """

    search = Child()


class ComponentPalette(Viewer):
    """Search field, grouped component list and usage hint.

    *header_end* is shown above the search field, except in the touch layout.

    ``menu`` is the MenuList the canvas accepts drops from. Its items come
    from the ``items`` callable, which reads ``query`` and is called again
    whenever the query changes or :meth:`refresh` is called.
    """

    query = param.String(default="", doc="Current search text.")

    touch = param.Boolean(
        default=False,
        doc="""
        Whether the palette is laid out for a touch screen, as in the phone's
        bottom sheet: entries are 48 px touch targets and the hint about
        dragging is hidden, since an entry is added with a tap there.""",
    )

    def __init__(
        self,
        *,
        drag_type: str,
        items: Callable[[], list[dict]],
        on_click: Callable[[dict], t.Any],
        header_end: pn.viewable.Viewable | None = None,
        **params,
    ):
        super().__init__(**params)
        self._items = items
        self._header_end = header_end
        self.menu = pn.ui.MenuList(
            draggable=True,
            drag_type=drag_type,
            highlight=False,
            level_indent=0,
            sizing_mode="stretch_width",
            margin=0,
            # Panel caps a child at its parent's height, which would let the
            # entries overflow the list instead of extending its scroll area.
            styles={"max-height": "none"},
            sx=_PALETTE_SX,
        )
        self.menu.on_click(on_click)
        self.menu.param.watch(self._sync_empty, "items")
        self.search = pn.ui.TextInput(
            placeholder="Search components",
            size="small",
            sizing_mode="stretch_width",
            margin=0,
            sx=_SEARCH_SX,
        )
        self.search.param.watch(self._on_search_input, "value_input")
        self._shortcut = SearchShortcut(
            search=self.search,
            sizing_mode="stretch_width",
            margin=self._search_margin(),
        )
        self._empty = pn.ui.Typography(
            EMPTY_MESSAGE,
            variant="body2",
            sx={"color": "text.secondary"},
            margin=(12, 16),
            visible=False,
        )
        self._hint = pn.ui.Paper(
            pn.ui.Typography(
                HINT,
                variant="caption",
                sx={
                    "color": "text.secondary",
                    "lineHeight": 1.5,
                    "display": "block",
                    # The text is rendered as Markdown, i.e. inside a paragraph.
                    "& > p": {"m": 0},
                    "& p::before": {
                        "content": '"lightbulb"',
                        "fontFamily": "'Material Icons'",
                        "fontSize": "1rem",
                        "verticalAlign": "-3px",
                        "mr": 0.5,
                        "fontFeatureSettings": '"liga"',
                    },
                },
            ),
            variant="outlined",
            sizing_mode="stretch_width",
            margin=(12, 12),
            sx={"p": 1, "borderRadius": 2, "bgcolor": SURFACE_CARD},
        )
        # The list scrolls in its own region between the search field and the
        # hint, so neither scrolls away and the hint never covers an entry.
        self._list = pn.Column(
            self._empty,
            self.menu,
            sizing_mode="stretch_both",
            scroll="y-auto",
            margin=0,
        )
        self._layout = pn.Column(
            *([] if header_end is None else [header_end]),
            self._shortcut,
            self._list,
            self._hint,
            sizing_mode="stretch_both",
            margin=0,
        )

    def _search_margin(self) -> tuple[int, int, int, int]:
        # Right under the header's button, which takes the room above it.
        top = 12 if self._header_end is None or self.touch else 0
        return (top, 12, 4, 12)

    def _on_search_input(self, event):
        self.query = event.new or ""

    @param.depends("touch", watch=True)
    def _sync_touch(self):
        self._hint.visible = not self.touch
        if self._header_end is not None:
            # The phone's sheet has a close button of its own.
            self._header_end.visible = not self.touch
            self._shortcut.margin = self._search_margin()
        self.menu.sx = _TOUCH_PALETTE_SX if self.touch else _PALETTE_SX
        # The sheet scrolls as a whole, so the list takes its natural height there.
        sizing = "stretch_width" if self.touch else "stretch_both"
        self._list.sizing_mode = self._layout.sizing_mode = sizing

    @param.depends("query", watch=True)
    def _sync_search(self):
        # value_input is read-only, so set the text through value. value may
        # already hold the query while the field shows other typed text, then
        # re-triggering value pushes it into value_input again.
        if self.search.value_input == self.query:
            return
        if self.search.value == self.query:
            self.search.param.trigger("value")
        else:
            self.search.value = self.query

    @param.depends("query", watch=True)
    def refresh(self):
        """Rebuild the menu items from the ``items`` callable."""
        items = self._items()
        if items != self.menu.items:
            # MenuList remaps `expanded` onto new items, which would override an
            # `expanded` set in the same update.
            self.menu.items = items
            self.menu.expanded = [(i,) for i in range(len(items))]
        self._sync_empty()

    def _sync_empty(self, *_events):
        self._empty.visible = bool(self.query.strip()) and not self.menu.items

    def __panel__(self):
        """Return the search field, the grouped list and the hint."""
        return self._layout
