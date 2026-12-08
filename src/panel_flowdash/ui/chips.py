"""Chips in four roles, two sizes and one shape, after rule 3 of the design system.

=========  ======  =================================================================
role       size    look
=========  ======  =================================================================
filter     28 px   outlined; selected: tonal primary with a check, no border
scope      28 px   tonal neutral; left out of the scope: outlined
status     22 px   tonal in the status colour (success, warning, error, info, neutral)
value      22 px   outlined neutral
=========  ======  =================================================================

Anything that is only metadata (a row count, a kind, an owner) is caption
text, not a chip. ``chip_sx`` is the look as an MUI ``sx`` dict, for chips in
compiled components; ``chip`` and ``style_chip`` make and restyle a
panel-material-ui Chip.
"""

from __future__ import annotations

import typing as t

import panel_material_ui as pmui

from panel_flowdash.ui.tokens import TINT, TYPE, px

Role = t.Literal["filter", "scope", "status", "value"]
Tone = t.Literal["neutral", "success", "warning", "error", "info"]

ROLES: tuple[str, ...] = ("filter", "scope", "status", "value")

#: Chip heights in px by size.
SIZES = {"md": 28, "sm": 22}

#: The size of each role.
ROLE_SIZE = {"filter": "md", "scope": "md", "status": "sm", "value": "sm"}

#: The tones a status chip takes.
TONES: tuple[str, ...] = t.get_args(Tone)

# warning.main is too light for text on a light page.
_TONE_TEXT = {
    "success": "success.main",
    "warning": "warning.dark",
    "error": "error.main",
    "info": "info.main",
}

_TYPE = {"md": TYPE["text-md"], "sm": TYPE["text-sm"]}

_ICON_PX = {"md": 18, "sm": 14}


#: Turns panel-agents' ModelPicker pill into a scope chip: tonal neutral rather
#: than tonal primary. It is the text colour at MUI's selected opacity, which is
#: ``action.selected`` in both schemes. panel-agents uses the same variables in
#: the picker's menu, so its selected option's icon and focus outlines take the
#: text colour too, which keeps the menu neutral like the pill.
MODEL_PILL_CSS = """
:host {
  --pa-model-primary: var(--mui-palette-text-primary);
  --pa-model-primary-rgb: var(--mui-palette-text-primaryChannel, 0 0 0);
  --pa-model-tone: var(--mui-palette-action-selectedOpacity, 0.08);
}
"""


def _tint(palette: str, alpha: float) -> str:
    return f"rgba(var(--mui-palette-{palette}-mainChannel) / {alpha})"


def chip_sx(
    role: Role = "filter", *, selected: bool = True, tone: Tone = "neutral"
) -> dict[str, t.Any]:
    """Return the ``sx`` of a chip in *role*.

    *selected* means a filter chip that is on, or a scope chip whose data is
    in scope. *tone* is a status chip's colour.
    """
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}, got {role!r}")
    if tone not in TONES:
        raise ValueError(f"tone must be one of {', '.join(TONES)}, got {tone!r}")
    size = ROLE_SIZE[role]
    step = _TYPE[size]
    sx: dict[str, t.Any] = {
        "height": f"{SIZES[size]}px",
        "borderRadius": "var(--fd-radius-full, 999px)",
        "fontSize": step.size,
        "lineHeight": f"{step.line_height}px",
        "fontWeight": 400,
        "& .MuiChip-label": {"px": px(4) if size == "md" else px(3)},
        "& .MuiChip-icon": {
            "fontSize": f"{_ICON_PX[size]}px",
            "ml": px(3) if size == "md" else px(2),
            "mr": f"-{px(1)}",
            "color": "inherit",
        },
    }
    outlined = {
        "bgcolor": "transparent",
        "border": "1px solid",
        "borderColor": "divider",
    }
    tonal = {"border": "1px solid transparent"}
    # MUI's own hover and focus fills assume its default look, so each look sets its own.
    if role == "filter" and selected:
        sx.update(tonal, bgcolor=_tint("primary", TINT["selected"]), color="primary.text")
        active = _tint("primary", TINT["selected"] + TINT["hover"])
    elif role == "filter":
        sx.update(outlined, color="text.primary")
        active = "action.hover"
    elif role == "scope" and selected:
        sx.update(tonal, bgcolor="action.selected", color="text.primary")
        sx["& .MuiChip-icon"]["color"] = "text.secondary"
        active = (
            "rgba(var(--mui-palette-text-primaryChannel) / "
            f"calc(var(--mui-palette-action-selectedOpacity) + {TINT['hover']}))"
        )
    elif role == "scope":
        sx.update(outlined, color="text.secondary")
        active = "action.hover"
    elif role == "status" and tone == "neutral":
        sx.update(tonal, bgcolor="action.selected", color="text.secondary")
    elif role == "status":
        sx.update(tonal, bgcolor=_tint(tone, TINT["selected"]), color=_TONE_TEXT[tone])
    else:
        sx.update(outlined, color="text.secondary")
    if role in ("filter", "scope"):
        sx["&.MuiChip-clickable:hover, &.Mui-focusVisible"] = {"bgcolor": active}
    else:
        sx["cursor"] = "default"
    return sx


def _variant(role: str, selected: bool) -> str:
    if role == "status" or (role in ("filter", "scope") and selected):
        return "filled"
    return "outlined"


def chip_look(
    role: Role = "filter", *, selected: bool = True, tone: Tone = "neutral"
) -> dict[str, t.Any]:
    """Return the parameters that give a panel-material-ui Chip the look of *role*."""
    return {
        "size": "small",
        "color": "default",
        "variant": _variant(role, selected),
        "sx": chip_sx(role, selected=selected, tone=tone),
    }


def chip(
    label: str,
    role: Role = "filter",
    *,
    selected: bool | None = None,
    tone: Tone = "neutral",
    **params: t.Any,
) -> pmui.Chip:
    """Return a panel-material-ui Chip in *role*.

    *selected* defaults to True for a scope chip (its data is in scope) and
    False otherwise. A selected filter chip shows a check unless *icon* is
    given; *params* win over the role's look, and an ``sx`` replaces the
    role's whole ``sx``, so build on :func:`chip_sx` to add to it. ``css_classes``
    get ``fd-chip`` and ``fd-chip-<role>`` added, so tests and stylesheets can
    find the role. For a chip in the HTML of an admin table cell, see
    :func:`panel_flowdash.admin.chip`.
    """
    selected = role == "scope" if selected is None else selected
    params.setdefault("margin", 0)
    if role == "filter" and "icon" not in params:
        params["icon"] = "check" if selected else None
    classes = [*params.pop("css_classes", []), "fd-chip", f"fd-chip-{role}"]
    look = chip_look(role, selected=selected, tone=tone)
    return pmui.Chip(label=label, css_classes=classes, **{**look, **params})


def style_chip(
    widget: pmui.Chip,
    role: Role = "filter",
    *,
    selected: bool | None = None,
    tone: Tone = "neutral",
    **params: t.Any,
) -> None:
    """Give *widget* the look of *role*, e.g. when a filter chip is switched on or off.

    *selected* defaults as in :func:`chip`. A filter chip's icon follows
    *selected* (a check when on) unless *icon* is given.
    """
    selected = role == "scope" if selected is None else selected
    if role == "filter" and "icon" not in params:
        params["icon"] = "check" if selected else None
    widget.param.update(**{**chip_look(role, selected=selected, tone=tone), **params})
