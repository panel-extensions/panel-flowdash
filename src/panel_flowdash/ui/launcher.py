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
from panel_flowdash.ui.settings_dialog import entries_from_permission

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

# Filter chips: every chip has the check, as a chip keeps an icon once it had
# one, and only the selected chip shows it. It is drawn at the 18px of a Material
# filter chip, centred like the label (Panel's chip icon is a 2em font glyph,
# set inline, hence !important). Every chip reserves the check's room as label
# padding, so selecting one changes no chip's width and the row never shifts:
# 6px + 18px - 4px of icon plus 12px of padding on each side is 44px in all,
# which an outlined chip, inside its 1px border, splits as 21px either side.
_CHIP_ICON_SX = {
    "fontSize": "18px !important",
    "lineHeight": 1,
    "ml": "6px",
    "mr": "-4px",
}
_SELECTED_CHIP_SX = {"& .MuiChip-icon": _CHIP_ICON_SX, "& .MuiChip-label": {"px": "12px"}}
_CHIP_SX = {"& .MuiChip-icon": {"display": "none"}, "& .MuiChip-label": {"px": "21px"}}

_ICON_CSS = """
.mi {
  font-family: 'Material Icons';
  font-weight: normal;
  font-style: normal;
  font-size: 18px;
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
.thumb .tile {{ position: absolute; box-sizing: border-box; padding: 3px; }}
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
  border-radius: 6px;
  color: var(--mui-palette-text-secondary);
  overflow: hidden;
}}
.thumb.empty {{
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  font-size: 12px;
  color: var(--mui-palette-text-secondary);
}}
.thumb.empty .mi {{ font-size: 28px; }}
.body {{ padding: 12px 48px 14px 16px; min-width: 0; }}
.title {{
  font-size: 15px;
  font-weight: 500;
  line-height: 22px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
.meta {{
  font-size: 12px;
  line-height: 18px;
  color: var(--mui-palette-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
.chips {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; min-height: 22px; }}
.chip {{
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border-radius: 11px;
  font-size: 12px;
  background: var(--mui-palette-action-selected);
  color: var(--mui-palette-text-primary);
}}
.chip .mi {{ font-size: 14px; }}
.row {{ display: flex; align-items: center; gap: 16px; padding: 10px 56px 10px 12px; }}
.row .thumb {{
  flex: none;
  width: 112px;
  height: 64px;
  border: 1px solid var(--mui-palette-divider);
  border-radius: 6px;
}}
.row .thumb .inner {{ inset: 4px; }}
.row .thumb .tile {{ padding: 1.5px; }}
.row .thumb .tile > div {{ border-radius: 3px; }}
.row .thumb .mi {{ font-size: 12px; }}
.row .thumb.empty span:not(.mi) {{ display: none; }}
.row .body {{ flex: 1; padding: 0; }}
.row .chips {{ margin-top: 0; flex-wrap: nowrap; }}
"""
)

_LAYOUT_CSS = """
:host { box-sizing: border-box; padding: 24px 32px 64px; }
/* Auto margins on a stretched flex item shrink it to its content. */
:host { width: 100% !important; }
@media (max-width: 600px) {
  :host { padding: 16px 16px 48px; }
}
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
  gap: 14px;
  padding: 14px 16px;
  cursor: pointer;
  color: var(--mui-palette-text-primary);
}
.icon {
  flex: none;
  width: 40px;
  height: 40px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  background: var(--mui-palette-action-selected);
  color: var(--mui-palette-primary-text, var(--mui-palette-primary-main));
}
.text { min-width: 0; }
.name {
  font-size: 14px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.caption {
  font-size: 12px;
  color: var(--mui-palette-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
"""
)

_MENU_SX = {
    "minWidth": 0,
    "padding": "6px",
    "borderRadius": "50%",
    "color": "text.secondary",
    "& .MuiButton-startIcon": {"margin": 0},
    "& .MuiButton-endIcon": {"display": "none"},
}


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


def _chip(icon: str | None, text: str, title: str | None = None) -> str:
    tooltip = f' title="{escape(title)}"' if title else ""
    return f'<span class="chip"{tooltip}>{_icon(icon) if icon else ""}{escape(text)}</span>'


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


def thumbnail_html(
    model: AssetModel,
    icons: dict[str, str | None],
    controls: t.Collection[str] = (),
    position: str = "top",
) -> str:
    """Draw the dashboard's saved tile layout as blocks with component icons.

    *icons* maps component ids to their icon; components without one are
    drawn with the icon of the role they play in this dashboard's wiring.
    The controls, the component ids of *controls*, and the components moved
    beside the grid are drawn in the sidebar or top row, see `_thumbnail_boxes`.
    """
    boxes = _thumbnail_boxes(model, controls, position)
    if not boxes:
        return (
            '<div class="thumb empty">'
            f"{_icon('space_dashboard')}<span>No components yet</span></div>"
        )
    reference = float(model.reference_width or _DEFAULT_REFERENCE_WIDTH)
    bottom = max(top + height for _, top, _, height, _, _ in boxes)
    # Short layouts keep their proportions; tall ones show their top part.
    span = min(max(bottom, reference * 0.45), reference * 0.9)
    components = {item.instance_id: item.component_id for item in model.items}
    wiring = _wiring_roles(model)
    tiles = "".join(
        f'<div class="tile{" control" if beside else ""}" '
        f'style="left:{left:.2f}%;top:{top / span * 100:.2f}%;'
        f'width:{width:.2f}%;height:{height / span * 100:.2f}%">'
        f"<div>{_icon(_tile_icon(icons, components[instance_id], wiring.get(instance_id)))}"
        "</div></div>"
        for left, top, width, height, instance_id, beside in boxes
    )
    return f'<div class="thumb" aria-hidden="true"><div class="inner">{tiles}</div></div>'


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

_BROWSE_CSS = """
/* Below the kind badge. */
.card:not(.template) .thumb .inner { top: 38px; }
.thumb .badge {
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border-radius: 11px;
  font-size: 12px;
  background: var(--mui-palette-background-paper);
  border: 1px solid var(--mui-palette-divider);
  color: var(--mui-palette-text-secondary);
}
.thumb .badge .mi { font-size: 14px; }
.thumb.page, .thumb.chat { display: flex; justify-content: center; }
.thumb.page .sheet {
  box-sizing: border-box;
  width: 72%;
  margin-top: 34px;
  padding: 12px 14px;
  background: var(--mui-palette-background-paper);
  border: 1px solid var(--mui-palette-divider);
  border-bottom: none;
  border-radius: 4px 4px 0 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow: hidden;
}
.sheet .ptitle {
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.sheet .ph { height: 6px; width: 45%; border-radius: 3px; background: var(--mui-palette-text-secondary); opacity: 0.5; }
.sheet .pl { height: 4px; border-radius: 2px; background: var(--mui-palette-divider); }
.sheet .pl.short { width: 70%; }
.sheet .pc {
  flex: none;
  height: 34px;
  border: 1px solid var(--mui-palette-divider);
  border-radius: 4px;
  display: grid;
  place-items: center;
  color: var(--mui-palette-primary-main);
}
.sheet .pc .mi { font-size: 18px; }
.sheet .pempty { font-size: 11px; color: var(--mui-palette-text-secondary); }
.thumb.chat { flex-direction: column; align-items: stretch; gap: 8px; padding: 36px 14px 0; }
.thumb.chat .bubble {
  align-self: flex-end;
  max-width: 85%;
  padding: 4px 10px;
  border-radius: 12px;
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  background: var(--mui-palette-action-selected);
  color: var(--mui-palette-text-primary);
}
.thumb.chat .answer {
  flex: 1;
  border: 1px solid var(--mui-palette-divider);
  border-bottom: none;
  border-radius: 6px 6px 0 0;
  background: var(--mui-palette-background-paper);
  display: grid;
  place-items: center;
  color: var(--mui-palette-primary-main);
  font-size: 11px;
}
.thumb.chat .answer .mi { font-size: 28px; }
.thumb.chat .answer:has(.snippet) { place-items: center; align-content: center; gap: 4px; padding: 0 10px; }
.thumb.chat .answer .snippet {
  color: var(--mui-palette-text-secondary);
  text-align: center;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.thumb.chat .answer.none { color: var(--mui-palette-text-secondary); }
.avatar {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  font-size: 10px;
  font-weight: 600;
  background: var(--mui-palette-action-selected);
  color: var(--mui-palette-text-secondary);
}
.card.row {
  display: grid;
  grid-template-columns: 28px minmax(0, 3fr) minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1.2fr);
  align-items: center;
  gap: 12px;
  padding: 12px 56px 12px 16px;
  font-size: 13px;
}
.card.row.head {
  cursor: default;
  padding-top: 10px;
  padding-bottom: 10px;
  font-size: 12px;
  font-weight: 500;
  color: var(--mui-palette-text-secondary);
}
.card.row > div { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.card.row .kind-icon { color: var(--mui-palette-primary-main); }
.card.row .name { font-size: 14px; font-weight: 500; }
.card.row .muted, .card.row .who { color: var(--mui-palette-text-secondary); }
.card.row .who { display: flex; align-items: center; gap: 8px; }
@media (max-width: 700px) {
  .card.row { grid-template-columns: 28px minmax(0, 1fr) auto; padding-right: 48px; }
  .card.row .muted, .card.row .who { display: none; }
}
.template .caption { margin: 0; padding: 4px 14px 14px; font-size: 12px; line-height: 17px; color: var(--mui-palette-text-secondary); }
.template .name { padding: 12px 14px 0; font-size: 14px; font-weight: 500; }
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
.step { padding: 18px 18px 4px; color: var(--mui-palette-text-primary); }
.step .mi { font-size: 28px; color: var(--mui-palette-primary-main); }
.step .name { margin-top: 10px; font-size: 16px; font-weight: 500; }
.step .text { margin-top: 6px; font-size: 13px; line-height: 19px; color: var(--mui-palette-text-secondary); }
"""
)

_TOOLBAR_CSS = """
:host { flex-wrap: wrap; }
"""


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


def report_thumbnail_html(model: AssetModel) -> str:
    """Draw a report as the top of its page: its title, then its first blocks."""
    blocks = list((model.report or {}).get("blocks") or [])
    title = (model.report or {}).get("title") or model.title
    parts = [f'<div class="ptitle">{escape(title)}</div>']
    for block in blocks[:_PAGE_BLOCKS]:
        if "heading" in block:
            parts.append('<div class="ph"></div>')
        elif "text" in block:
            parts.append('<div class="pl"></div><div class="pl short"></div>')
        else:
            parts.append(f'<div class="pc">{_icon(_block_icon(block))}</div>')
    if not blocks:
        parts.append('<div class="pempty">An empty report</div>')
    return f'<div class="thumb page" aria-hidden="true"><div class="sheet">{"".join(parts)}</div></div>'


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


def chat_thumbnail_html(model: AssetModel, icons: dict[str, str | None] | None = None) -> str:
    """Draw a chat as its latest question over a glimpse of its latest answer.

    The answer is the latest one whose nodes are still there: the icon of the
    last node it made and what it changed. A chat whose answers predate their
    questions being kept shows its last node under its latest question, and
    one without nodes shows its latest answer's summary alone.
    """
    answers = chat_answers(model)
    latest, item = (answers[-1] if answers else None), (model.items[-1] if model.items else None)
    for turn in reversed(answers):
        if made := [node for node in model.items if node.origin == turn.id]:
            latest, item = turn, made[-1]
            break
    question = latest.question if latest is not None else chat_question(model)
    if latest is not None or item is not None:
        icon = (icons or {}).get(item.component_id) if item is not None else "notes"
        icon = icon or "insert_chart"
        summary = latest.summary if latest is not None and latest.summary else ""
        text = f'<div class="snippet">{escape(summary)}</div>' if summary else ""
        answer = f'<div class="answer">{_icon(icon)}{text}</div>'
    else:
        answer = '<div class="answer none">No answers yet</div>'
    return (
        '<div class="thumb chat" aria-hidden="true">'
        f'<div class="bubble">{escape(question)}</div>{answer}</div>'
    )


def _badge(kind: str) -> str:
    label, icon = KIND_LABELS[kind]
    return f'<span class="badge">{_icon(icon)}{label}</span>'


def _with_badge(thumb: str, kind: str) -> str:
    """Put the kind's badge in the top left corner of a thumbnail."""
    start = thumb.index(">") + 1
    return f"{thumb[:start]}{_badge(kind)}{thumb[start:]}"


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
        self._menus: dict[str, pmui.MenuButton] = {}
        self._chips = {
            key: pmui.Chip(label=label, icon="check", size="medium", margin=0)
            for key, label in self._KIND_CHIP_LABELS.items()
        }
        for key, chip in self._chips.items():
            chip.on_click(partial(self._set_kind, key))
        self._search_input = pmui.TextInput(
            placeholder="Search",
            value=self.search,
            size="small",
            width=220,
            sx={"& .MuiInputBase-root": {"height": "34px"}},
            margin=0,
            css_classes=["flowdash-browse-search"],
        )
        self._search_input.param.watch(
            lambda event: setattr(self, "search", event.new or ""), "value_input"
        )
        self._owner_menu = pmui.MenuButton(
            items=[{"label": label, "filter": key} for key, label in self._FILTER_LABELS.items()],
            variant="outlined",
            color="default",
            size="small",
            margin=0,
            css_classes=["flowdash-browse-owner"],
            on_click=lambda item: setattr(self, "filter", item["filter"]),
        )
        self._sort_menu = pmui.MenuButton(
            items=[{"label": label, "sort": key} for key, label in self._SORT_LABELS.items()],
            icon="sort",
            variant="outlined",
            color="default",
            size="small",
            margin=0,
            css_classes=["flowdash-browse-sort"],
            on_click=lambda item: setattr(self, "sort", item["sort"]),
        )
        self._view_toggle = pmui.RadioButtonGroup(
            options={":material/grid_view:": "grid", ":material/view_list:": "list"},
            value=self.view_mode,
            size="small",
            variant="outlined",
            margin=0,
        )
        self._view_toggle.link(self, value="view_mode", bidirectional=True)
        self._new_menu = pmui.MenuButton(
            label="New",
            icon="add",
            variant="contained",
            size="small",
            margin=0,
            css_classes=["flowdash-browse-new"],
            on_click=self._on_new,
        )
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
        self._cards = pn.Column(sizing_mode="stretch_width", margin=0)
        self._layout = pn.Column(
            sizing_mode="stretch_width",
            margin=0,
            styles={"max-width": "1240px", "margin": "0 auto"},
            stylesheets=[_LAYOUT_CSS],
            css_classes=["flowdash-launcher"],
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
        self._new_menu.items = self._new_items()
        with pn.io.hold():
            self._layout.objects = self._page_sections()
            self._render_cards()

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

    def _page_sections(self) -> list:
        sections = [self._toolbar()]
        # A page of one kind starts empty until it has one of that kind,
        # whatever else the project holds.
        if any(not self.fixed_kind or m.kind == self.kind for m in self._assets):
            sections.append(self._cards)
        else:
            sections.append(self._empty_state())
        pages = self._pages_section()
        if pages is not None:
            sections.append(pages)
        sections.append(self._import_dialog)
        return sections

    def _toolbar(self):
        chips = [
            chip
            for key, chip in self._chips.items()
            if not self.fixed_kind and (key == "all" or key in self._kinds())
        ]
        return pn.FlexBox(
            *chips,
            pn.Spacer(styles={"flex": "1 1 0"}, width=0, margin=0),
            self._search_input,
            # Chats are private, so on the Chats page every one is the person's own.
            *(() if self.fixed_kind and self.kind == CHAT_KIND else (self._owner_menu,)),
            self._sort_menu,
            self._view_toggle,
            self._new_menu,
            align_items="center",
            gap="8px",
            margin=(0, 0, 16, 0),
            sizing_mode="stretch_width",
            stylesheets=[_TOOLBAR_CSS],
            css_classes=["flowdash-browse-toolbar"],
        )

    def _new_items(self) -> list[dict | None]:
        # No tooltips: pmui's MenuButton then reports clicks on the wrong item.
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

    def _on_new(self, item: dict):
        self.new(item.get("new", ""))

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
            margin=(40, 0, 12, 0),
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
                margin=(8, 18, 18, 18),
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
            stylesheets=[_CARD_CSS, _BROWSE_CSS],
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
            styles={"max-width": "880px", "margin": "0 auto"},
            # Auto margins on a stretched flex item shrink it to its content.
            stylesheets=[":host { width: 100% !important; }"],
            css_classes=["flowdash-launcher-empty"],
        )

    # ------------------------------------------------------------------
    # Asset cards
    # ------------------------------------------------------------------

    @param.depends("kind", "filter", "search", "sort", "view_mode", watch=True)
    def _render_cards(self):
        counts = self._counts()
        for key, chip in self._chips.items():
            selected = key == self.kind
            chip.param.update(
                label=f"{self._KIND_CHIP_LABELS[key]} {counts.get(key, 0)}",
                color="primary" if selected else "default",
                variant="filled" if selected else "outlined",
                sx=_SELECTED_CHIP_SX if selected else _CHIP_SX,
            )
        self._owner_menu.label = self._FILTER_LABELS[self.filter]
        self._sort_menu.label = self._SORT_LABELS[self.sort]
        if self._search_input.value != self.search:
            self._search_input.value = self.search
        icons = self._component_icons()
        controls = control_ids(self._app._component_entries)
        self._menus = {}
        cards = [self._asset_card(model, icons, controls) for model in self._visible_assets()]
        if not cards:
            self._cards.objects = [self._no_match()]
        elif self.view_mode == "grid":
            self._cards.objects = [_grid(cards)]
        else:
            self._cards.objects = [
                pn.Column(*cards, margin=0, sizing_mode="stretch_width", styles={"gap": "8px"}),
            ]
            self._cards.objects[0].insert(0, self._list_head())

    def _no_match(self):
        noun = "assets" if self.kind == "all" else self._KIND_CHIP_LABELS[self.kind].lower()
        if self.filter == "all" and not self.search.strip():
            text = f"No {noun} yet."
        else:
            text = f"No {noun} match this filter."
        return pmui.Typography(
            text,
            variant="body2",
            sx={"color": "text.secondary"},
            margin=(24, 0),
            css_classes=["flowdash-launcher-no-match"],
        )

    def _list_head(self):
        return pn.pane.HTML(
            '<div class="card row head"><div></div><div>Name</div><div>Kind</div>'
            "<div>Owner</div><div>Last edited</div><div>Shared with</div></div>",
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_CARD_CSS, _BROWSE_CSS],
            css_classes=["flowdash-browse-list-head"],
        )

    def _set_kind(self, key: str, *_):
        self.kind = key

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

    def _sharing_chip(self, model: AssetModel) -> str:
        return _chip(*self._sharing(model))

    def _thumbnail(
        self, model: AssetModel, icons: dict[str, str | None], controls: set[str]
    ) -> str:
        if model.kind == REPORT_KIND:
            thumb = report_thumbnail_html(model)
        elif model.kind == CHAT_KIND:
            thumb = chat_thumbnail_html(model, icons)
        else:
            thumb = thumbnail_html(model, icons, controls, self._app.controls_position)
        return _with_badge(thumb, model.kind)

    def _card_html(
        self, model: AssetModel, icons: dict[str, str | None], controls: set[str]
    ) -> str:
        avatar = f'<span class="avatar" title="{escape(model.owner)}">{escape(initials(model.owner))}</span>'
        if self.view_mode == "list":
            label, icon = KIND_LABELS[model.kind]
            when = relative_time(model.updated_at) or ""
            return (
                f'<div class="card row"><div class="kind-icon">{_icon(icon)}</div>'
                f'<div class="name" title="{escape(model.title)}">{escape(model.title)}</div>'
                f'<div class="muted">{label}</div>'
                f'<div class="who">{avatar}{escape(self._owner_name(model))}</div>'
                f'<div class="muted">{escape(when)}</div>'
                f'<div class="muted">{escape(self._sharing(model)[1])}</div></div>'
            )
        return (
            f'<div class="card {model.kind}">{self._thumbnail(model, icons, controls)}'
            f'<div class="body"><div class="title" title="{escape(model.title)}">'
            f"{escape(model.title)}</div>"
            f'<div class="meta">{escape(self._meta_text(model))}</div>'
            f'<div class="chips">{avatar}{self._sharing_chip(model)}</div></div></div>'
        )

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

    def _asset_card(self, model: AssetModel, icons: dict[str, str | None], controls: set[str]):
        asset_id, title = model.asset_id, model.title
        html = pn.pane.HTML(
            self._card_html(model, icons, controls),
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_CARD_CSS, _BROWSE_CSS],
        )
        clickable = pmui.Clickable(object=html, sizing_mode="stretch_width", margin=0)
        clickable.on_click(lambda *_: self._dispatch(asset_id, title, OPEN_ACTION))
        items = self._menu_items(model)
        # MenuButton has no per-item colour, so destructive items are styled by position.
        danger = [
            f".MuiMenu-list > :nth-child({i + 1}) {{ color: var(--mui-palette-error-main); }}"
            for i, item in enumerate(items)
            if item is not None and item.get("color") == "error"
        ]
        top = "calc(50% - 16px)" if self.view_mode == "list" else f"{_THUMB_HEIGHT + 8}px"
        menu = pmui.MenuButton(
            items=items,
            icon="more_vert",
            label="",
            variant="text",
            color="default",
            size="small",
            icon_size="20px",
            description=f"More actions for {title}",
            margin=0,
            sx=_MENU_SX,
            stylesheets=danger,
            # No z-index or transform here: either would trap the open menu in a
            # stacking context below the cards that follow.
            styles={"position": "absolute", "right": "6px", "top": top},
            css_classes=["flowdash-card-menu"],
            on_click=partial(self._dispatch, asset_id, title),
        )
        self._menus[asset_id] = menu
        return pmui.Paper(
            clickable,
            menu,
            variant="outlined",
            sizing_mode="stretch_width",
            margin=0,
            stylesheets=[_PAPER_CSS],
            css_classes=["flowdash-dashboard-card", f"flowdash-{model.kind}-card"],
        )

    def _dispatch(self, asset_id: str, title: str, item: dict):
        self._app._on_dashboard_action(self._app._action_key(item), asset_id, title)


# A chat in Browse offers what the Chats page does.
_CHAT_ACTIONS = ("Rename", "Delete")
