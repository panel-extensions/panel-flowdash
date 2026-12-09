"""How lineage shows: a "Used by" cell for tables and the "what breaks" list of a confirm dialog.

Both take the uses a person may see by name and a count of the others (see
`panel_flowdash.lineage.Dependents.visible_to`), so a private chat is
counted, never named.
"""

from __future__ import annotations

import html
import typing as t

import panel as pn

from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND

if t.TYPE_CHECKING:
    from panel_flowdash.lineage import AssetUse

__all__ = [
    "KIND_ICONS",
    "asset_lineage_markup",
    "lineage_pane",
    "show",
    "used_by_icons",
    "what_breaks_markup",
    "what_breaks_pane",
]

#: The Material icon of each kind of asset.
KIND_ICONS = {
    DASHBOARD_KIND: "dashboard",
    REPORT_KIND: "description",
    CHAT_KIND: "chat_bubble_outline",
}

_PLURALS = {DASHBOARD_KIND: "Dashboards", REPORT_KIND: "Reports", CHAT_KIND: "Chats"}

#: How many nodes a use names before saying how many more.
_NODES_SHOWN = 4

#: How many uses the list names before saying how many more.
_USES_SHOWN = 8

_CSS = """
.fd-what-breaks { font: 400 0.875rem/1.45 Roboto, sans-serif; color: var(--mui-palette-text-primary); }
.fd-what-breaks .head { font-weight: 500; margin-bottom: 4px; }
.fd-what-breaks ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.fd-what-breaks li { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.fd-what-breaks .mi { font-family: 'Material Icons'; font-size: 1.25rem; line-height: 1; align-self: center;
  color: var(--mui-palette-text-secondary); font-style: normal; font-weight: normal;
  -webkit-font-feature-settings: 'liga'; font-feature-settings: 'liga'; }
.fd-what-breaks .title { font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fd-what-breaks .nodes, .fd-what-breaks .muted, .fd-what-breaks .effect {
  color: var(--mui-palette-text-secondary); }
.fd-what-breaks .nodes { font-family: ui-monospace, monospace; font-size: 0.8125rem;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fd-what-breaks .effect { margin-top: var(--fd-space-2, 4px); }
.fd-asset-lineage .section + .section { margin-top: var(--fd-space-4, 12px); }
.fd-asset-lineage .head { font-size: 0.75rem; letter-spacing: 0.4px; text-transform: uppercase;
  color: var(--mui-palette-text-secondary); }
"""


def _esc(value: t.Any) -> str:
    return html.escape(str(value), quote=True)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def used_by_icons(uses: t.Sequence[AssetUse], hidden: int = 0) -> list[dict[str, t.Any]] | dict:
    """Return a table ``icons`` cell counting *uses* by kind, with their titles as tooltips.

    *hidden* more uses the person may not see by name count with the chats.
    Empty uses read as a muted dash.
    """
    by_kind: dict[str, list[str]] = {}
    for use in uses:
        by_kind.setdefault(use.kind, []).append(use.title)
    cells = []
    for kind in (DASHBOARD_KIND, REPORT_KIND, CHAT_KIND):
        titles = by_kind.pop(kind, [])
        count = len(titles) + (hidden if kind == CHAT_KIND else 0)
        if not count:
            continue
        if kind == CHAT_KIND:
            title = _count(count, "chat") + (
                f", {len(titles)} of them yours" if titles and hidden else ""
            )
        else:
            title = f"{_PLURALS[kind]}: {', '.join(titles)}"
        cells.append({"icon": KIND_ICONS[kind], "label": str(count), "title": title})
    for titles in by_kind.values():
        cells.append({"icon": "folder", "label": str(len(titles)), "title": ", ".join(titles)})
    return cells or {"icon": "remove", "title": "Nothing uses it", "off": True}


def what_breaks_markup(
    uses: t.Sequence[AssetUse],
    hidden: int = 0,
    effect: str = "",
    *,
    extra: t.Sequence[str] = (),
    heading: str = "Used by",
) -> str:
    """Return the escaped HTML listing what uses something, or "" when nothing does.

    Each use reads as its kind's icon, its title and the names of its nodes
    that use it. *hidden* uses the person may not see read as one line;
    *extra* are more plain lines, e.g. what a host app says uses a source.
    *effect* says what happens to them.
    """
    if not uses and not hidden and not extra:
        return ""
    rows = []
    for use in uses[:_USES_SHOWN]:
        nodes = ""
        if use.nodes:
            shown = ", ".join(use.nodes[:_NODES_SHOWN])
            more = len(use.nodes) - _NODES_SHOWN
            nodes = shown + (f" and {more} more" if more > 0 else "")
        rows.append(
            f'<li class="use {_esc(use.kind)}" data-asset="{_esc(use.asset_id)}">'
            f'<i class="mi" title="{_esc(use.noun)}">{KIND_ICONS.get(use.kind, "folder")}</i>'
            f'<span class="title">{_esc(use.title)}</span>'
            + (
                f'<span class="nodes" title="{_esc(", ".join(use.nodes))}">{_esc(nodes)}</span>'
                if nodes
                else ""
            )
            + "</li>"
        )
    more = len(uses) - _USES_SHOWN
    if more > 0:
        rows.append(f'<li class="muted">and {more} more</li>')
    if hidden:
        rows.append(f'<li class="muted">and {_count(hidden, "other private chat")}</li>')
    rows.extend(f'<li class="muted extra">{_esc(line)}</li>' for line in extra)
    total = len(uses) + hidden
    head = f"{_esc(heading)} {total}" if total else _esc(heading)
    return (
        f'<div class="fd-what-breaks"><div class="head">{head}</div><ul>{"".join(rows)}</ul>'
        + (f'<div class="effect">{_esc(effect)}</div>' if effect else "")
        + "</div>"
    )


def what_breaks_pane(**params) -> pn.pane.HTML:
    """Return the pane a confirm dialog shows :func:`what_breaks_markup` in, hidden while empty."""
    params.setdefault("margin", 0)
    params.setdefault("sizing_mode", "stretch_width")
    params.setdefault("visible", False)
    css_classes = ["fd-what-breaks-pane", *params.pop("css_classes", [])]
    return pn.pane.HTML("", stylesheets=[_CSS], css_classes=css_classes, **params)


def show(pane: pn.pane.HTML, markup: str) -> None:
    """Show *markup* in a :func:`what_breaks_pane`, hiding it when empty."""
    pane.param.update(object=markup, visible=bool(markup))


def _section(title: str, rows: t.Sequence[str], css: str) -> str:
    if not rows:
        return ""
    return f'<div class="section {css}"><div class="head">{_esc(title)}</div><ul>{"".join(rows)}</ul></div>'


def _line(icon: str, text: str, secondary: str = "") -> str:
    return (
        f'<li><i class="mi">{icon}</i><span class="title">{_esc(text)}</span>'
        + (
            f'<span class="nodes" title="{_esc(secondary)}">{_esc(secondary)}</span>'
            if secondary
            else ""
        )
        + "</li>"
    )


def asset_lineage_markup(
    index: t.Any,
    asset_id: str,
    identity: t.Any = None,
    *,
    default_allow: bool = True,
    component_titles: t.Mapping[str, str] | None = None,
) -> str:
    """Return the escaped HTML of what asset *asset_id* reads and what uses it, for its info panel.

    *index* is a `panel_flowdash.lineage.LineageIndex`. Assets *identity*
    may not open, and chats of other people, are counted, not named.
    """
    from panel_flowdash.asset_store import may_view

    reads = index.reads(asset_id)
    if reads is None:
        return ""
    store = index.store
    user = getattr(identity, "user", None)

    def title_of(other: str) -> str | None:
        model = store._load_any(other) if store is not None else None
        if model is None:
            return None
        if model.kind == CHAT_KIND:
            return model.title if user is not None and model.user_id == user else None
        if identity is not None and not may_view(model, identity, default_allow=default_allow):
            return None
        return model.title

    tables: dict[str, list[str]] = {}
    for source, table in reads.tables:
        tables.setdefault(source, []).append(table)
    data = [
        _line("storage", source, ", ".join(tables.get(source, ())) or "all of it")
        for source in reads.sources
    ]
    titles = component_titles or {}
    components = [
        _line("widgets", titles.get(cid, cid), ", ".join(reads.nodes.get(("component", cid), ())))
        for cid in reads.components
    ]
    origins = []
    if reads.made_from is not None:
        made_from = title_of(reads.made_from)
        if made_from is not None:
            origins.append(_line("call_split", made_from, "made from"))
    chats = [title_of(chat) for chat in reads.fed_by]
    origins += [_line(KIND_ICONS[CHAT_KIND], title, "added answers") for title in chats if title]
    if others := sum(title is None for title in chats):
        origins.append(f'<li class="muted">and answers from {_count(others, "other chat")}</li>')
    uses, hidden = index.used_by_asset(asset_id).visible_to(
        identity, default_allow=default_allow, store=store
    )
    used = [
        _line(KIND_ICONS.get(use.kind, "folder"), use.title, use.noun)
        for use in uses[:_USES_SHOWN]
    ]
    if hidden:
        used.append(f'<li class="muted">and {_count(hidden, "other private chat")}</li>')
    body = (
        _section("Reads data from", data, "reads-data")
        + _section("Built from", origins, "reads-assets")
        + _section("Components", components, "reads-components")
        + _section("Used by", used, "used-by")
    )
    body = body or '<span class="muted">It reads no data and nothing uses it yet.</span>'
    return f'<div class="fd-what-breaks fd-asset-lineage">{body}</div>'


def lineage_pane(**params) -> pn.pane.HTML:
    """Return the pane an asset's info panel shows :func:`asset_lineage_markup` in."""
    params.setdefault("css_classes", ["fd-asset-lineage-pane"])
    return what_breaks_pane(**params)
