"""Browse: the dashboards, reports and chats a person may open, and the project's code pages."""

from __future__ import annotations

import copy
import io
import typing as t
import uuid
from datetime import UTC, datetime
from functools import partial
from html import escape

import panel as pn
import panel_material_ui as pmui
import param
from panel.viewable import Viewer

from panel_flowdash.asset_store import (
    CHAT_KIND,
    DASHBOARD_KIND,
    REPORT_KIND,
    AssetModel,
    BaseAssetStore,
)
from panel_flowdash.auth import Permission
from panel_flowdash.component_spec import _ports_from_metadata
from panel_flowdash.editor import export_filename, export_model, export_text
from panel_flowdash.home import chat_scope
from panel_flowdash.ui import roles
from panel_flowdash.ui.asset_browser import AssetBrowser
from panel_flowdash.ui.settings_dialog import entries_from_permission
from panel_flowdash.ui.tokens import PAGE_COLUMN_CLASS, WIDTH, below, m, page_column, px

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.registry import RegistryEntry
    from panel_flowdash.turns import AssetTurn

# The app's component catalog route; not imported from the app, which imports this module.
COMPONENTS_ROUTE = "/components"

OPEN_ACTION = {"label": "Open", "icon": "visibility"}

# Height of a grid card's thumbnail; the actions menu sits just below it.
_THUMB_HEIGHT = 148

# Tile sizes TileGrid falls back to for a tile without a saved layout entry.
_DEFAULT_TILE_WIDTH = 50
_DEFAULT_TILE_HEIGHT = 300
_DEFAULT_REFERENCE_WIDTH = 1200
# Thumbnail tiles are drawn at least this tall (in grid pixels) so their icon fits.
_MIN_TILE_HEIGHT = 120.0
# Controls beside the grid: the sidebar's share of the width, and a control's height in pixels.
_SIDEBAR_WIDTH = 18.0
_CONTROL_HEIGHT = 96.0
_CONTROL_WIDTH = 20.0

_ICON_CSS = """
.mi {
  font-family: 'Material Icons';
  font-weight: normal;
  font-style: normal;
  font-size: 1.25rem;
  line-height: 1;
  letter-spacing: normal;
  text-transform: none;
  display: inline-block;
  white-space: nowrap;
  word-wrap: normal;
  direction: ltr;
  -webkit-font-smoothing: antialiased;
  font-feature-settings: 'liga';
}
"""

_CARD_CSS = (
    _ICON_CSS
    + f"""
:host {{ display: block; width: 100%; }}
.card {{ cursor: pointer; color: var(--mui-palette-text-primary); }}
.thumb {{
  position: relative;
  height: {_THUMB_HEIGHT}px;
  overflow: hidden;
  box-sizing: border-box;
  border-bottom: 1px solid var(--mui-palette-divider);
  background: var(--mui-palette-action-hover);
  border-radius: 4px 4px 0 0;
}}
.thumb .inner {{ position: absolute; inset: 10px; }}
.thumb .tile {{ position: absolute; box-sizing: border-box; padding: {px(2)}; }}
.thumb .tile.control > div {{ background: var(--mui-palette-action-selected); border-color: transparent; }}
.thumb .tile > div {{
  width: 100%;
  height: 100%;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--mui-palette-background-paper);
  border: 1px solid var(--mui-palette-divider);
  border-radius: var(--fd-radius-sm, 4px);
  color: var(--mui-palette-text-secondary);
  overflow: hidden;
}}
.thumb.empty {{
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: {px(3)};
  font-size: var(--fd-text-sm, 0.75rem);
  color: var(--mui-palette-text-secondary);
}}
.thumb.empty .mi {{ font-size: 1.75rem; }}
"""
)

_LAYOUT_CSS = f"""
:host {{ padding-top: {px(6)}; padding-bottom: {px(8)}; }}
/* Auto margins on a stretched flex item shrink it to its content. */
:host {{ width: 100% !important; }}
@media {below("sm")} {{
  :host {{ padding-top: 16px; padding-bottom: 48px; }}
}}
"""

_PAPER_CSS = """
:host { position: relative; }
:host .MuiPaper-root { transition: box-shadow 0.15s; overflow: hidden; }
:host(:hover) .MuiPaper-root {
  box-shadow: 0 4px 8px 3px rgba(0, 0, 0, 0.1), 0 1px 3px rgba(0, 0, 0, 0.14);
}
"""

_GRID_CSS = """
:host {
  display: grid !important;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 16px;
  align-items: start;
}
"""

_ITEM_CSS = (
    _ICON_CSS
    + """
:host { display: block; width: 100%; }
.item {
  display: flex;
  align-items: center;
  gap: var(--fd-space-4, 12px);
  padding: var(--fd-space-4, 12px) var(--fd-space-5, 16px);
  cursor: pointer;
  color: var(--mui-palette-text-primary);
}
.icon {
  flex: none;
  width: 40px;
  height: 40px;
  border-radius: var(--fd-radius-md, 8px);
  display: grid;
  place-items: center;
  background: var(--mui-palette-action-selected);
  color: var(--mui-palette-primary-text, var(--mui-palette-primary-main));
}
.text { min-width: 0; }
.name {
  font-size: var(--fd-text-lg, 0.875rem);
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.caption {
  font-size: var(--fd-text-sm, 0.75rem);
  color: var(--mui-palette-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
"""
)


def relative_time(when: datetime | None, now: datetime | None = None) -> str | None:
    """Describe *when* relative to *now*, e.g. "12 minutes ago" or "yesterday"."""
    if when is None:
        return None
    now = now or datetime.now(UTC)
    seconds = (now - when).total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return "1 minute ago" if minutes == 1 else f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return "1 hour ago" if hours == 1 else f"{hours} hours ago"
    local, today = when.astimezone(), now.astimezone().date()
    days = (today - local.date()).days
    if days <= 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    if local.year == today.year:
        return f"on {local:%b} {local.day}"
    return f"on {local:%b} {local.day}, {local.year}"


def unique_title(store: BaseAssetStore, user: str, title: str, kind: str = DASHBOARD_KIND) -> str:
    """Return *title*, numbered if *user* already owns an asset of *kind* with that title."""
    candidate, n = title, 1
    while store.title_exists(user, candidate, kind=kind):
        n += 1
        candidate = f"{title} {n}"
    return candidate


def copy_dashboard(store: BaseAssetStore, source: AssetModel, user: str, title: str) -> AssetModel:
    """Save the contents of *source* as a new, unshared asset of *user*, of the same kind."""
    # Stores written before reports took no kind, and a copy is mostly a dashboard.
    kinded = {} if source.kind == DASHBOARD_KIND else {"kind": source.kind}
    created = store.create_asset(user, title, **kinded)
    model = copy.deepcopy(source)
    model.asset_id, model.user_id = created.asset_id, created.user_id
    model.title, model.revision = created.title, created.revision
    model.kind = created.kind
    # A copy was made from *source*, not from the dashboard *source* was made from.
    model.source = None
    model.permission = Permission()
    model.updated_at = None
    try:
        store.save_asset(model)
    except Exception:
        # Leave no empty dashboard behind for a copy that could not be written.
        store.delete_asset(created.user_id, created.asset_id)
        raise
    return model


def parse_dashboard_file(content: str | bytes, user: str) -> AssetModel:
    """Parse a downloaded dashboard file into a model owned by *user*.

    The file is a JSON export or a dashboard in the YAML format.

    Raises
    ------
    ValueError
        If *content* is neither a dashboard export nor a dashboard in the YAML format.
    """
    from panel_flowdash.agent.yaml_format import (
        dashboard_from_dict,
        is_dashboard_yaml,
        read_dashboard_text,
    )

    data = read_dashboard_text(content)
    if is_dashboard_yaml(data):
        data = dashboard_from_dict(data)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("Not a FlowDash dashboard export.")
    title = data.get("title")
    try:
        return AssetModel.from_dict(
            {
                **data,
                "asset_id": uuid.uuid4().hex[:12],
                "user_id": user,
                "title": title.strip() if isinstance(title, str) and title.strip() else "Untitled",
                "permission": None,
                "revision": None,
                # A file may hold a report; anything else imports as a dashboard.
                "kind": REPORT_KIND if data.get("kind") == REPORT_KIND else None,
                # The id it links to belongs to the project the file came from.
                "source": None,
            }
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Malformed dashboard export: {exc!r}") from exc


def build_downloader() -> pmui.FileDownload:
    """Build a hidden file download that :func:`send_download` drives from the server."""
    return pmui.FileDownload(
        auto=True,
        filename="dashboard.json",
        label="Download",
        visible=False,
        css_classes=["flowdash-downloader"],
    )


def send_download(
    downloader: pmui.FileDownload,
    model: AssetModel,
    restricted: t.Collection[str] = (),
    extension: str = "json",
):
    """Make the browser save *model* as the same file the editor's Download writes.

    The items in *restricted* are written as :func:`export_model` describes.
    *extension* is ``"json"`` or ``"yaml"``.
    """
    hidden = [e.to_dict() for e in model.edges if {e.source, e.target} & set(restricted)]
    payload = export_text(export_model(model, restricted), extension, hidden)
    # Clearing first makes downloading the same file twice a change the browser sees.
    downloader.data = None
    downloader.param.update(
        callback=lambda: io.StringIO(payload), filename=export_filename(model.title, extension)
    )
    downloader.transfer(download=True)


_ROLE_NAMES = {"source": "Data source", "transform": "Transform", "view": "View"}


def component_role(entry: RegistryEntry) -> str | None:
    """Return "Data source", "Transform" or "View", by the rules the palette and gallery use.

    Widgets and components whose ports are unknown get no label: ports are
    only known once the component was imported or declared on ``@register``,
    and the launcher never imports components just to label them.
    """
    return _ROLE_NAMES.get(_role(entry))


def _role(entry: RegistryEntry) -> str:
    meta = entry.metadata
    spec = entry.spec
    if spec is None:
        outputs, inputs = _ports_from_metadata(meta)
    else:
        outputs, inputs = spec.outputs, spec.inputs
    ports_known = spec is not None or bool(meta.provides or meta.requires)
    return roles.component_role(entry, inputs, outputs, ports_known=ports_known)


def component_icon(entry: RegistryEntry) -> str | None:
    """Return a component's declared icon, else the icon of its role when that is known."""
    if entry.metadata.icon:
        return entry.metadata.icon
    role = _role(entry)
    return None if role == "other" else roles.ROLE_ICONS[role]


def _wiring_roles(model: AssetModel) -> dict[str, str]:
    """Map each placed instance to the role it plays in the dashboard's saved wiring."""
    sources = {edge.source for edge in model.edges}
    targets = {edge.target for edge in model.edges}
    wiring = {}
    for item in model.items:
        wired_in, wired_out = item.instance_id in targets, item.instance_id in sources
        if wired_in:
            wiring[item.instance_id] = "transform" if wired_out else "view"
        elif wired_out:
            wiring[item.instance_id] = "source"
    return wiring


def _icon(name: str) -> str:
    return f'<span class="mi" aria-hidden="true">{escape(name)}</span>'


def _layout_specs(model: AssetModel) -> dict[str, dict]:
    return {spec.get("instance_id"): spec for spec in model.tile_layout if isinstance(spec, dict)}


def control_ids(entries: t.Mapping[str, t.Any]) -> set[str]:
    """Return the ids of the component *entries* registered with ``sidebar=True``."""
    return {cid for cid, entry in entries.items() if entry.metadata.sidebar}


def _control_areas(
    model: AssetModel, controls: t.Collection[str] = (), position: str = "top"
) -> dict[str, str]:
    """Map the shown components placed beside the grid to their area, ``"sidebar"`` or ``"top"``.

    A component goes where its layout entry puts it, else a control (a
    component id of *controls*, registered with ``sidebar=True``) where the
    dashboard's ``controls_position`` setting says, *position* unless it has one.
    """
    position = model.settings.get("controls_position") or position
    default = "sidebar" if position == "left" else "top"
    layout = _layout_specs(model)
    areas = {}
    for item in model.items:
        spec = layout.get(item.instance_id, {})
        if spec.get("visible", True) is False:
            continue
        # The stored area is trusted as is; the dashboard only honours it for
        # components that fit beside the grid, which move_to_area enforces.
        area = spec.get("area")
        if area not in ("grid", "sidebar", "top"):
            area = default if item.component_id in controls else "grid"
        if area != "grid":
            areas[item.instance_id] = area
    return areas


def _tile_boxes(
    model: AssetModel, beside: t.Collection[str] = ()
) -> list[tuple[float, float, float, float, str]]:
    """Pack the visible tiles left to right the way TileGrid flows them.

    Returns ``(left, top, width, height, instance_id)`` per tile, with left
    and width in percent of the grid width and top and height in pixels.
    The components of *beside*, instance ids, are placed beside the grid and skipped.
    """
    layout = _layout_specs(model)
    tiles = []
    for order, item in enumerate(model.items):
        spec = layout.get(item.instance_id, {})
        if spec.get("visible", True) is False or item.instance_id in beside:
            continue
        try:
            width = min(max(float(spec.get("width") or _DEFAULT_TILE_WIDTH), 5.0), 100.0)
            height = max(float(spec.get("height") or _DEFAULT_TILE_HEIGHT), _MIN_TILE_HEIGHT)
            index = int(spec.get("index", order))
        except (TypeError, ValueError):
            width, height, index = _DEFAULT_TILE_WIDTH, _DEFAULT_TILE_HEIGHT, order
        tiles.append((index, order, width, height, item.instance_id))
    boxes = []
    left = top = row_height = 0.0
    for _, _, width, height, instance_id in sorted(tiles):
        if left and left + width > 100.01:
            left, top, row_height = 0.0, top + row_height, 0.0
        boxes.append((left, top, width, height, instance_id))
        left += width
        row_height = max(row_height, height)
    return boxes


def _thumbnail_boxes(
    model: AssetModel, controls: t.Collection[str] = (), position: str = "top"
) -> list[tuple[float, float, float, float, str, bool]]:
    """Place the tiles and the components beside the grid where the dashboard shows them.

    Returns ``(left, top, width, height, instance_id, beside)`` per component,
    in the units of :func:`_tile_boxes`: the sidebar is a column left of the
    top row and the grid, and the top row a strip above the grid.
    """
    areas = _control_areas(model, controls, position)
    side = [iid for iid, area in areas.items() if area == "sidebar"]
    top = [iid for iid, area in areas.items() if area == "top"]
    offset = _SIDEBAR_WIDTH if side else 0.0
    scale = (100.0 - offset) / 100.0
    boxes = [
        (0.0, i * _CONTROL_HEIGHT, _SIDEBAR_WIDTH, _CONTROL_HEIGHT, iid, True)
        for i, iid in enumerate(side)
    ]
    width = min(_CONTROL_WIDTH, 100.0 / len(top)) if top else 0.0
    boxes += [
        (offset + i * width * scale, 0.0, width * scale, _CONTROL_HEIGHT, iid, True)
        for i, iid in enumerate(top)
    ]
    below = _CONTROL_HEIGHT if top else 0.0
    boxes += [
        (offset + left * scale, below + y, w * scale, h, iid, False)
        for left, y, w, h, iid in _tile_boxes(model, areas)
    ]
    return boxes


def thumbnail_tiles(
    model: AssetModel,
    icons: dict[str, str | None],
    controls: t.Collection[str] = (),
    position: str = "top",
) -> list[dict]:
    """Return the dashboard's saved tile layout as blocks with component icons.

    Each block is ``{"left", "top", "width", "height", "icon", "control"}``,
    in percent of the thumbnail. *icons* maps component ids to their icon;
    components without one are drawn with the icon of the role they play in
    this dashboard's wiring. The controls, the component ids of *controls*,
    and the components moved beside the grid are drawn in the sidebar or top
    row, see `_thumbnail_boxes`.
    """
    boxes = _thumbnail_boxes(model, controls, position)
    if not boxes:
        return []
    reference = float(model.reference_width or _DEFAULT_REFERENCE_WIDTH)
    bottom = max(top + height for _, top, _, height, _, _ in boxes)
    # Short layouts keep their proportions; tall ones show their top part.
    span = min(max(bottom, reference * 0.45), reference * 0.9)
    components = {item.instance_id: item.component_id for item in model.items}
    wiring = _wiring_roles(model)
    return [
        {
            "left": round(left, 2),
            "top": round(top / span * 100, 2),
            "width": round(width, 2),
            "height": round(height / span * 100, 2),
            "icon": _tile_icon(icons, components[instance_id], wiring.get(instance_id)),
            "control": beside,
        }
        for left, top, width, height, instance_id, beside in boxes
    ]


def thumbnail_html(
    model: AssetModel,
    icons: dict[str, str | None],
    controls: t.Collection[str] = (),
    position: str = "top",
) -> str:
    """Draw :func:`thumbnail_tiles` as HTML, for the template picker's previews."""
    tiles = thumbnail_tiles(model, icons, controls, position)
    if not tiles:
        return (
            '<div class="thumb empty">'
            f"{_icon('space_dashboard')}<span>No components yet</span></div>"
        )
    blocks = "".join(
        f'<div class="tile{" control" if tile["control"] else ""}" '
        f'style="left:{tile["left"]:.2f}%;top:{tile["top"]:.2f}%;'
        f'width:{tile["width"]:.2f}%;height:{tile["height"]:.2f}%">'
        f"<div>{_icon(tile['icon'])}</div></div>"
        for tile in tiles
    )
    return f'<div class="thumb" aria-hidden="true"><div class="inner">{blocks}</div></div>'


def _grid(cards: list) -> pn.Column:
    return pn.Column(*cards, margin=0, sizing_mode="stretch_width", stylesheets=[_GRID_CSS])


def _tile_icon(icons: dict[str, str | None], component_id: str, role: str | None) -> str:
    if component_id not in icons:
        return "help_outline"
    return icons[component_id] or roles.ROLE_ICONS.get(role or "other")


#: How Browse names and draws each kind of asset: its label and its icon.
KIND_LABELS = {
    DASHBOARD_KIND: ("Dashboard", "space_dashboard"),
    REPORT_KIND: ("Report", "description"),
    CHAT_KIND: ("Chat", "forum"),
}

# Blocks a report's thumbnail draws, from the top of its page.
_PAGE_BLOCKS = 4

_TEMPLATE_CSS = """
.template .caption { margin: 0; padding: var(--fd-space-2, 4px) var(--fd-space-5, 16px) var(--fd-space-5, 16px); font-size: var(--fd-text-sm, 0.75rem); line-height: 17px; color: var(--mui-palette-text-secondary); }
.template .name { padding: var(--fd-space-4, 12px) var(--fd-space-5, 16px) 0; font-size: var(--fd-text-lg, 0.875rem); font-weight: 500; }
"""


def _row_css(count: int) -> str:
    """Lay *count* first-run cards out as one row that fills the width, a column on phones."""
    return f"""
:host {{
  display: grid !important;
  grid-template-columns: repeat({max(count, 1)}, minmax(0, 1fr));
  gap: 16px;
}}
@media (max-width: 600px) {{
  :host {{ grid-template-columns: minmax(0, 1fr); }}
}}
"""


_EMPTY_CARD_CSS = (
    _ICON_CSS
    + """
:host { display: block; width: 100%; height: 100%; }
.step { padding: var(--fd-space-5, 16px) var(--fd-space-5, 16px) var(--fd-space-2, 4px); color: var(--mui-palette-text-primary); }
.step .mi { font-size: 1.75rem; color: var(--mui-palette-primary-main); }
.step .name { margin-top: var(--fd-space-3, 8px); font-size: var(--fd-title-sm, 1rem); font-weight: 500; }
.step .text { margin-top: var(--fd-space-2, 4px); font-size: var(--fd-text-md, 0.8125rem); line-height: 19px; color: var(--mui-palette-text-secondary); }
"""
)


def initials(name: str) -> str:
    """Return up to two initials of *name*, e.g. ``"SK"`` for ``"sam.kim"`` or ``"Sam Kim"``."""
    parts = [part for part in "".join(c if c.isalnum() else " " for c in name).split() if part]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def _block_icon(block: t.Mapping[str, t.Any]) -> str:
    if "group" in block:
        return "dashboard"
    if "turn" in block:
        return "forum"
    return "insert_chart"


def report_thumbnail(model: AssetModel) -> dict:
    """Return what a report's card draws: its title, then its first blocks."""
    blocks = list((model.report or {}).get("blocks") or [])
    title = (model.report or {}).get("title") or model.title
    drawn = []
    for block in blocks[:_PAGE_BLOCKS]:
        if "heading" in block:
            drawn.append({"kind": "heading"})
        elif "text" in block:
            drawn.append({"kind": "text"})
        else:
            drawn.append({"kind": "icon", "icon": _block_icon(block)})
    return {"type": "page", "title": title, "blocks": drawn}


def chat_question(model: AssetModel) -> str:
    """Return the first question a chat asked, its title when none is stored."""
    return next((turn.question for turn in model.turns if turn.question), model.title)


def chat_answers(model: AssetModel) -> list[AssetTurn]:
    """Return the questions whose answers a chat keeps as nodes, oldest first."""
    return [turn for turn in model.turns if turn.question and turn.status != "pending"]


def chat_meta(model: AssetModel, now: datetime | None = None) -> str:
    """Return what tells a chat apart on its card: ``"3 answers · turbines · 2 hours ago"``."""
    count = len(chat_answers(model))
    parts = [f"{count} answer{'s' * (count != 1)}"] if count else []
    if scope := ", ".join(chip.label for chip in chat_scope(model)):
        parts.append(scope)
    if when := relative_time(model.updated_at, now):
        parts.append(when if parts else when.capitalize())
    return " · ".join(parts)


def chat_thumbnail(model: AssetModel, icons: dict[str, str | None] | None = None) -> dict:
    """Return what a chat's card draws: its latest question over a glimpse of its latest answer.

    The answer is the latest one whose nodes are still there: the icon of the
    last node it made and what it changed. A chat whose answers predate their
    questions being kept shows its last node under its latest question, and
    one without nodes shows its latest answer's summary alone. A chat without
    answers has no icon.
    """
    answers = chat_answers(model)
    latest, item = (answers[-1] if answers else None), (model.items[-1] if model.items else None)
    for turn in reversed(answers):
        if made := [node for node in model.items if node.origin == turn.id]:
            latest, item = turn, made[-1]
            break
    question = latest.question if latest is not None else chat_question(model)
    if latest is None and item is None:
        return {"type": "chat", "question": question, "icon": None, "summary": ""}
    icon = (icons or {}).get(item.component_id) if item is not None else "notes"
    summary = latest.summary if latest is not None and latest.summary else ""
    return {
        "type": "chat",
        "question": question,
        "icon": icon or "insert_chart",
        "summary": summary,
    }


class Launcher(Viewer):
    """Browse: the person's dashboards, reports and chats, with filters, sorting and New.

    The kind chips pick which assets are listed, with how many there are of
    each. The owner menu keeps those of anyone, the person's own or those
    shared with them, and a search keeps those whose title has the text.
    Cards draw each kind as it looks: a dashboard's tiles, a report's page
    and a chat's question over its answer. New makes a dashboard, a report
    or a dashboard from a template, or imports a file.

    Card actions are dispatched through :meth:`FlowDashApp._on_dashboard_action`,
    so actions a subclass adds to the app's action tuples appear here as well.
    """

    kind = param.Selector(
        default="all",
        objects=["all", DASHBOARD_KIND, REPORT_KIND, CHAT_KIND],
        doc="Which kind of asset is listed, or all of them.",
    )

    fixed_kind = param.Boolean(
        default=False,
        doc="Whether `kind` is fixed, as on the Reports page, so the kind chips are hidden.",
    )

    filter = param.Selector(
        default="all",
        objects=["all", "owned", "shared"],
        doc="Whose assets are listed: anyone's, the person's own or those shared with them.",
    )

    search = param.String(default="", doc="Only assets whose title contains this text are listed.")

    sort = param.Selector(
        default="edited", objects=["edited", "name"], doc="Order of the asset cards."
    )

    view_mode = param.Selector(
        default="grid", objects=["grid", "list"], doc="Show assets as cards or rows."
    )

    _KIND_CHIP_LABELS: t.ClassVar[dict[str, str]] = {
        "all": "All",
        DASHBOARD_KIND: "Dashboards",
        REPORT_KIND: "Reports",
        CHAT_KIND: "Chats",
    }

    _FILTER_LABELS: t.ClassVar[dict[str, str]] = {
        "all": "Anyone",
        "owned": "Me",
        "shared": "Shared with me",
    }

    _SORT_LABELS: t.ClassVar[dict[str, str]] = {"edited": "Last edited", "name": "Name"}

    def __init__(self, app: FlowDashApp, **params):
        super().__init__(**params)
        self._app = app
        self._assets: list[AssetModel] = []
        self._browser = AssetBrowser(
            kind=self.kind,
            owner=self.filter,
            search=self.search,
            sort=self.sort,
            view_mode=self.view_mode,
            sort_labels=dict(self._SORT_LABELS),
            thumb_height=_THUMB_HEIGHT,
            css_classes=["flowdash-browse"],
        )
        self._browser.link(
            self,
            kind="kind",
            owner="filter",
            search="search",
            sort="sort",
            view_mode="view_mode",
            bidirectional=True,
        )
        self._browser.on_action(self._on_action)
        self._browser.on_new(self._on_new)
        self._import_input = self._make_import_input("Choose a file")
        self._import_dialog = pmui.Dialog(
            pmui.Typography(
                "A dashboard or report file, as Download or Download as YAML writes it.",
                variant="body2",
                sx={"color": "text.secondary"},
                margin=(0, 0, 12, 0),
            ),
            self._import_input,
            title="Import a file",
            close_on_click=True,
            show_close_button=True,
            open=False,
            css_classes=["flowdash-import-dialog"],
        )
        self._layout = pn.Column(
            sizing_mode="stretch_width",
            margin=0,
            # The Chats page lists one person's chats, a reading column; Browse is wide.
            styles=page_column(
                "reading" if self.fixed_kind and self.kind == CHAT_KIND else "wide"
            ),
            stylesheets=[_LAYOUT_CSS],
            css_classes=["flowdash-launcher", PAGE_COLUMN_CLASS],
        )
        self.refresh()

    def __panel__(self):
        """Render the launcher."""
        return self._layout

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------

    def refresh(self):
        """Reload the assets from the store and rebuild the page."""
        app = self._app
        kinds = self._kinds()
        self._assets = [
            model
            for model in app.store.list_accessible(
                app._identity, default_allow=app._default_allow(), kind=None
            )
            if model.kind in kinds
        ]
        with pn.io.hold():
            self._browser.param.update(
                items=self._items(),
                kinds=self._kind_chips(),
                show_kinds=not self.fixed_kind,
                owner_labels={}
                if self.fixed_kind and self.kind == CHAT_KIND
                else dict(self._FILTER_LABELS),
                new_items=self._new_items(),
                show_cards=self._has_cards(),
            )
            self._layout.objects = self._page_sections()

    def _kinds(self) -> tuple[str, ...]:
        """Return the kinds Browse lists: chats only when the app lists people's chats."""
        chats = self._app.chats or self._app.home == "explore"
        return (DASHBOARD_KIND, REPORT_KIND, *((CHAT_KIND,) if chats else ()))

    @property
    def assets(self) -> list[AssetModel]:
        """The assets listed now, in order."""
        return self._visible_assets()

    def _owned(self, model: AssetModel) -> bool:
        return model.owner in self._app._identity.user_names

    def _visible_assets(self) -> list[AssetModel]:
        # Mirrors the filter and sort the browser applies (asset_browser.jsx), for Python callers.
        models = [m for m in self._assets if self.kind == "all" or m.kind == self.kind]
        if self.filter == "owned":
            models = [m for m in models if self._owned(m)]
        elif self.filter == "shared":
            models = [m for m in models if not self._owned(m)]
        query = self.search.strip().casefold()
        if query:
            models = [m for m in models if query in m.title.casefold()]
        if self.sort == "name":
            return sorted(models, key=lambda m: (m.title.casefold(), m.asset_id))
        oldest = datetime.min.replace(tzinfo=UTC)
        # Stable, so assets without a timestamp keep the store's recency order.
        return sorted(models, key=lambda m: m.updated_at or oldest, reverse=True)

    def _counts(self) -> dict[str, int]:
        counts = {"all": len(self._assets)}
        for kind in self._kinds():
            counts[kind] = sum(1 for m in self._assets if m.kind == kind)
        return counts

    def _component_icons(self) -> dict[str, str | None]:
        return {cid: component_icon(entry) for cid, entry in self._app._component_entries.items()}

    # ------------------------------------------------------------------
    # Page structure
    # ------------------------------------------------------------------

    def _has_cards(self) -> bool:
        # A page of one kind starts empty until it has one of that kind,
        # whatever else the project holds.
        return any(not self.fixed_kind or m.kind == self.kind for m in self._assets)

    def _page_sections(self) -> list:
        # The toolbar stays above the empty state, so New is in the same place before and after.
        sections = [self._browser]
        if not self._has_cards():
            sections.append(self._empty_state())
        pages = self._pages_section()
        if pages is not None:
            sections.append(pages)
        sections.append(self._import_dialog)
        return sections

    def _new_items(self) -> list[dict | None]:
        items: list[dict | None] = [
            {
                "label": "Dashboard",
                "icon": KIND_LABELS[DASHBOARD_KIND][1],
                "new": DASHBOARD_KIND,
            },
            {
                "label": "Report",
                "icon": KIND_LABELS[REPORT_KIND][1],
                "new": REPORT_KIND,
            },
            None,
        ]
        if self._app.home == "explore" and self._app._can_ask():
            items.insert(0, {"label": "Chat", "icon": KIND_LABELS[CHAT_KIND][1], "new": CHAT_KIND})
        if self.fixed_kind:
            own = [item for item in items if item and item["new"] == self.kind]
            items = own + [item for item in items if item not in own]
        templates = self._app._offered_templates()
        if templates:
            items.append(
                {
                    "label": "From a template",
                    "icon": "auto_awesome_mosaic",
                    "new": "template",
                }
            )
        items.append(
            {
                "label": "Import a file",
                "icon": "upload_file",
                "new": "import",
            }
        )
        return items

    def new(self, what: str, template: str | None = None):
        """Start a new asset: a ``"chat"`` on Home, a ``"dashboard"``, a ``"report"``, one from a ``"template"``, or ``"import"`` a file."""
        app = self._app
        if what == CHAT_KIND:
            app._show_ask_home()
        elif what == DASHBOARD_KIND:
            app._open_create_dialog(templates=False)
        elif what == REPORT_KIND:
            app._open_create_dialog(REPORT_KIND)
        elif what == "template":
            app._open_create_dialog(template=template)
        elif what == "import":
            self._import_dialog.open = True

    def _pages_section(self):
        # Components that are also pages are listed in the component catalog instead.
        entries = sorted(
            (
                entry
                for entry in self._app._accessible_page_entries().values()
                if not entry.metadata.component
            ),
            key=lambda e: (e.section, e.name),
        )
        if not entries:
            return None
        cards = [
            self._item_card(
                entry.metadata.icon or "article",
                entry.title,
                entry.section.replace("_", " "),
                partial(self._app._launcher_navigate, entry.page_path),
                css_class="flowdash-page-card",
            )
            for entry in entries
        ]
        return pn.Column(
            self._section_heading(
                "Pages",
                pmui.Typography(
                    "Written in code for this project",
                    variant="caption",
                    sx={"color": "text.secondary"},
                    margin=0,
                ),
            ),
            _grid(cards),
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-launcher-pages"],
        )

    def _section_heading(self, title: str, aside) -> pn.Row:
        return pn.Row(
            pmui.Typography(
                title, variant="h6", margin=0, sx={"fontSize": "1.25rem", "fontWeight": 500}
            ),
            pn.HSpacer(),
            aside,
            align="center",
            margin=m(t=7, b=4),
            sizing_mode="stretch_width",
        )

    def _item_card(self, icon: str, title: str, caption: str, on_click, css_class: str):
        html = pn.pane.HTML(
            f'<div class="item"><span class="icon">{_icon(icon)}</span>'
            f'<div class="text"><div class="name">{escape(title)}</div>'
            f'<div class="caption">{escape(caption)}</div></div></div>',
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_ITEM_CSS],
        )
        clickable = pmui.Clickable(object=html, sizing_mode="stretch_width", margin=0)
        clickable.on_click(lambda *_: on_click())
        return pmui.Paper(
            clickable,
            variant="outlined",
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_PAPER_CSS],
            css_classes=[css_class],
        )

    def _make_import_input(self, label: str) -> pmui.FileInput:
        file_input = pmui.FileInput(
            label=label,
            icon="upload_file",
            accept=".json,.yaml,.yml,application/json",
            variant="outlined",
            margin=0,
            css_classes=["flowdash-import"],
        )
        file_input.param.watch(self._on_import, "value")
        return file_input

    def _on_import(self, event):
        file_input = event.obj
        if event.new is None:
            return
        filename = file_input.filename or "dashboard.json"
        content = event.new
        file_input.clear()
        self._import_dialog.open = False
        self._app._import_dashboard_file(filename, content)

    # ------------------------------------------------------------------
    # First run
    # ------------------------------------------------------------------

    def _first_steps(self) -> list[tuple[str, str, str, str, t.Callable[[], None], bool]]:
        """Return the first steps of an empty project: (icon, name, text, button, action, primary)."""
        app = self._app
        steps = []
        if app.home == "explore":
            steps.append(
                (
                    "forum",
                    "Ask a question",
                    "Start with a question about your data. Your chats are kept here.",
                    "Go to Ask",
                    app._show_ask_home,
                    True,
                )
            )
        steps += [
            (
                KIND_LABELS[DASHBOARD_KIND][1],
                "New dashboard",
                "A grid of charts, tables and controls you lay out.",
                "New dashboard",
                partial(self.new, DASHBOARD_KIND),
                not steps,
            ),
            (
                KIND_LABELS[REPORT_KIND][1],
                "New report",
                "A document of text and live charts to share or export.",
                "New report",
                partial(self.new, REPORT_KIND),
                False,
            ),
        ]
        return steps

    def _step_card(self, icon, name, text, button, action, primary):
        html = pn.pane.HTML(
            f'<div class="step">{_icon(icon)}<div class="name">{escape(name)}</div>'
            f'<div class="text">{escape(text)}</div></div>',
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_EMPTY_CARD_CSS],
        )
        return pmui.Paper(
            html,
            pmui.Button(
                label=button,
                variant="contained" if primary else "outlined",
                size="small",
                margin=m(3, 5, 5),
                on_click=lambda _event: action(),
            ),
            variant="outlined",
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-first-step"],
        )

    def _template_card(self, template) -> pmui.Paper:
        from panel_flowdash.ui.template_picker import preview_html

        html = pn.pane.HTML(
            '<div class="card template">'
            + preview_html(template, self._component_icons()).replace(
                '<div class="caption">',
                f'<div class="name">{escape(template.name)}</div><div class="caption">',
                1,
            )
            + "</div>",
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_CARD_CSS, _TEMPLATE_CSS],
        )
        clickable = pmui.Clickable(object=html, sizing_mode="stretch_width", margin=0)
        clickable.on_click(lambda *_: self.new("template", template.id))
        return pmui.Paper(
            clickable,
            variant="outlined",
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_PAPER_CSS],
            css_classes=["flowdash-template-card"],
        )

    def _empty_state(self):
        first_steps = self._first_steps()
        text = "Dashboards, reports and chats you and your team make show up here."
        if self.fixed_kind:
            icon = KIND_LABELS[self.kind][1]
            first_steps = [
                (*step[:5], i == 0)
                for i, step in enumerate(step for step in first_steps if step[0] == icon)
            ]
            text = (
                "Your chats show up here."
                if self.kind == CHAT_KIND
                else f"{KIND_LABELS[self.kind][0]}s you and your team make show up here."
            )
        steps = [self._step_card(*step) for step in first_steps]
        objects = [
            pmui.Typography(
                "Nothing here yet", variant="h5", margin=(24, 0, 0, 0), align="center"
            ),
            pmui.Typography(
                text,
                variant="body2",
                sx={"color": "text.secondary"},
                margin=(4, 0, 0, 0),
                align="center",
                styles={"text-align": "center", "max-width": "520px"},
            ),
            pn.Column(
                *steps,
                margin=(24, 0, 0, 0),
                sizing_mode="stretch_width",
                stylesheets=[_row_css(len(steps))],
            ),
        ]
        templates = self._app._offered_templates() if self.kind != CHAT_KIND else []
        if templates:
            objects += [
                pmui.Typography(
                    "Or start from a template", variant="subtitle1", margin=(32, 0, 12, 0)
                ),
                pn.Column(
                    *[self._template_card(template) for template in templates],
                    margin=0,
                    sizing_mode="stretch_width",
                    stylesheets=[_row_css(min(len(templates), 3))],
                ),
            ]
        return pn.Column(
            *objects,
            margin=(16, 0, 8, 0),
            sizing_mode="stretch_width",
            styles={
                "max-width": f"var(--fd-width-reading, {WIDTH['reading']}px)",
                "margin": "0 auto",
            },
            # Auto margins on a stretched flex item shrink it to its content.
            stylesheets=[":host { width: 100% !important; }"],
            css_classes=["flowdash-launcher-empty"],
        )

    # ------------------------------------------------------------------
    # Asset cards
    # ------------------------------------------------------------------

    def _kind_chips(self) -> list[dict]:
        counts = self._counts()
        return [
            {"key": key, "label": label, "count": counts.get(key, 0)}
            for key, label in self._KIND_CHIP_LABELS.items()
            if key == "all" or key in self._kinds()
        ]

    def _items(self) -> list[dict]:
        icons = self._component_icons()
        controls = control_ids(self._app._component_entries)
        # A page of one kind sends only that kind; its chips are hidden.
        models = [m for m in self._assets if not self.fixed_kind or m.kind == self.kind]
        return [self._item(model, icons, controls) for model in models]

    def _item(self, model: AssetModel, icons: dict[str, str | None], controls: set[str]) -> dict:
        """Return what :class:`AssetBrowser` shows of *model*."""
        label, icon = KIND_LABELS[model.kind]
        sharing_icon, sharing_text, sharing_title = self._sharing(model)
        return {
            "id": model.asset_id,
            "title": model.title,
            "kind": model.kind,
            "kind_label": label,
            "kind_icon": icon,
            "owner": model.owner,
            "owner_label": self._owner_name(model),
            "initials": initials(model.owner),
            "owned": self._owned(model),
            "meta": self._meta_text(model),
            "updated": model.updated_at.timestamp() * 1000 if model.updated_at else None,
            "updated_text": relative_time(model.updated_at) or "",
            "sharing": {"icon": sharing_icon, "text": sharing_text, "title": sharing_title},
            "thumb": self._thumbnail(model, icons, controls),
            "menu": [
                None if item is None else self._menu_entry(item)
                for item in self._menu_items(model)
            ],
        }

    def _menu_entry(self, item: dict) -> dict:
        entry = {"label": item["label"], "action": self._app._action_key(item)}
        for key in ("icon", "color", "disabled"):
            if item.get(key):
                entry[key] = item[key]
        return entry

    def _owner_name(self, model: AssetModel) -> str:
        return "You" if self._owned(model) else model.owner

    def _meta_text(self, model: AssetModel) -> str:
        if model.kind == CHAT_KIND:
            return chat_meta(model)
        when = relative_time(model.updated_at)
        owner = "you" if self._owned(model) else model.owner
        return f"Edited {when} by {owner}" if when else f"Owned by {owner}"

    def _sharing(self, model: AssetModel) -> tuple[str, str, str]:
        """Return the icon, text and tooltip saying who else may open *model*."""
        if model.kind == CHAT_KIND:
            return "lock", "Private", "Only you can open your chats"
        # Read the rules the way the settings dialog's Sharing section shows
        # them, so the chip and the dialog always agree.
        entries, everyone = entries_from_permission(model.permission, model.owner)
        if everyone and self._app._default_allow():
            return "public", "Everyone", "Everyone in the project can view"
        names = [entry.name for entry in entries if entry.role != "blocked"]
        if names:
            return "group", f"Shared with {len(names)}", ", ".join(names)
        return "lock", "Only you", "Only the owner and admins can open it"

    def _thumbnail(
        self, model: AssetModel, icons: dict[str, str | None], controls: set[str]
    ) -> dict:
        if model.kind == REPORT_KIND:
            return report_thumbnail(model)
        if model.kind == CHAT_KIND:
            return chat_thumbnail(model, icons)
        tiles = thumbnail_tiles(model, icons, controls, self._app.controls_position)
        return {"type": "tiles", "tiles": tiles}

    def _menu_items(self, model: AssetModel) -> list[dict | None]:
        """Open, then the app's actions with a divider before destructive ones."""
        app = self._app
        items: list[dict | None] = [OPEN_ACTION]
        if model.kind == CHAT_KIND:
            actions = [
                a
                for a in app._dashboard_menu_actions(model)
                if app._action_key(a) in _CHAT_ACTIONS
            ]
        else:
            actions = list(app._dashboard_menu_actions(model))
        for action in actions:
            if action.get("color") == "error" and items[-1] is not None:
                items.append(None)
            items.append(dict(action))
        return items

    def _on_action(self, asset_id: str, action: str):
        # The browser names the action, so run only one this asset's menu offers.
        model = next((m for m in self._assets if m.asset_id == asset_id), None)
        if model is None:
            return
        offered = {
            self._app._action_key(item)
            for item in self._menu_items(model)
            if item is not None and not item.get("disabled")
        }
        if action in offered:
            self._app._on_dashboard_action(action, asset_id, model.title)

    def _on_new(self, what: str):
        if any(item and item["new"] == what for item in self._new_items()):
            self.new(what)


# A chat in Browse offers what the Chats page does.
_CHAT_ACTIONS = ("Rename", "Delete")
