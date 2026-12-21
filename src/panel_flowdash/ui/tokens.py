"""Design tokens: the spacing, radius, type, surface, width and layer scales.

The values are defined once here and reach the browser as CSS custom
properties (``TOKEN_CSS``, added to the Page), so Python layouts, MUI ``sx``
dicts and component stylesheets all draw from the same scale.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

#: The spacing scale in px, indexed by step: ``SPACE[5] == 16``.
SPACE: tuple[int, ...] = (0, 2, 4, 8, 12, 16, 24, 32, 48)

#: MUI's theme spacing unit; ``sx={"p": 2}`` means 16 px.
MUI_SPACING_UNIT = 8

#: The radius scale in px for the default theme. In CSS the steps follow the
#: admin's "Corner radius" setting (MUI's ``shape.borderRadius``): ``sm`` is
#: that radius, ``md`` and ``lg`` two and three times it. Numeric ``sx``
#: ``borderRadius`` values already multiply the theme's shape.
RADIUS = MappingProxyType({"sm": 4, "md": 8, "lg": 12, "full": 999})

_RADIUS_CSS = {
    "sm": f"var(--mui-shape-borderRadius, {RADIUS['sm']}px)",
    "md": "calc(2 * var(--fd-radius-sm))",
    "lg": "calc(3 * var(--fd-radius-sm))",
    "full": f"{RADIUS['full']}px",
}


@dataclass(frozen=True)
class TypeStep:
    """One step of the type scale and the MUI variant it maps to."""

    size: str
    line_height: int
    weight: int
    variant: str
    uppercase: bool = False
    tracking: str | None = None


#: The type scale, keyed by step from ``"text-xs"`` to ``"title-lg"``: size,
#: line height, weight and MUI variant per step.
TYPE = MappingProxyType(
    {
        "text-xs": TypeStep("0.6875rem", 16, 500, "overline", uppercase=True, tracking="0.5px"),
        "text-sm": TypeStep("0.75rem", 16, 400, "caption"),
        "text-md": TypeStep("0.8125rem", 20, 400, "body2"),
        "text-lg": TypeStep("0.875rem", 22, 400, "body1"),
        "title-sm": TypeStep("1rem", 24, 500, "subtitle1"),
        "title-md": TypeStep("1.25rem", 28, 500, "h5"),
        "title-lg": TypeStep("1.75rem", 36, 400, "h4"),
    }
)

#: Alphas for tints made from a palette channel, e.g.
#: ``rgba(var(--mui-palette-primary-mainChannel) / 0.12)``.
TINT = MappingProxyType({"hover": 0.08, "selected": 0.12, "focus": 0.24})

#: Page column widths in px; full-width pages have no token.
WIDTH = MappingProxyType({"reading": 960, "wide": 1280})

#: Page gutters in px: ``wide`` from the ``md`` breakpoint up, ``narrow`` below.
GUTTER = MappingProxyType({"wide": SPACE[6], "narrow": SPACE[5]})

#: MUI's breakpoints; page layout switches only at these.
BREAKPOINTS = MappingProxyType({"sm": 600, "md": 900, "lg": 1200, "xl": 1536})

#: The container the top bar's items query: the app's header, or the dashboard
#: bar's own row where it has one. The header spans the window, so its items
#: switch at the same widths as the page layout.
BAR_CONTAINER = "fd-bar"

#: The style declaring the top bar container, for a host header that shows the
#: bar's lead and actions (``DashboardBar.placement="header"``) or controls
#: styled with ``icon_only_below``: in Panel ``styles`` or an sx rule. Copy it
#: rather than change it.
BAR_CONTAINER_STYLE = {"container": f"{BAR_CONTAINER} / inline-size"}

#: In-page stacking; overlays use MUI's z-index scale (appBar 1100 and up).
Z = MappingProxyType({"raised": 1, "sticky": 2})

#: MUI shadow levels: menus, popovers and drawers use ``overlay``, dialogs ``dialog``.
SHADOW = MappingProxyType({"overlay": 8, "dialog": 24})

#: How much white, in percent, a raised surface mixes into MUI's paper colour:
#: the overlay MUI paints on a dark Paper at elevation 1 (a card) and 8 (an
#: overlay). In dark mode a raised surface is lighter than what it sits on,
#: never darker; on light mode's white paper the mix changes nothing.
SURFACE_LIFT = MappingProxyType({"card": 5, "overlay": 12})

# The --fd-* colour aliases that components define for themselves today, with
# the same values, so CSS outside those components can use them too. Keep in
# sync with css/node-card.css and inspector._CHART_CSS; the alias sweep
# replaces all three with the MUI variables they alias.
_ALIASES = {
    "--fd-text": "var(--mui-palette-text-primary, var(--panel-on-background-color, #1f1f1f))",
    "--fd-muted": "var(--mui-palette-text-secondary, rgba(127, 127, 127, 0.95))",
    "--fd-divider": "var(--mui-palette-divider, rgba(127, 127, 127, 0.22))",
    "--fd-rule": "var(--fd-divider)",
    "--fd-primary": (
        "var(--mui-palette-primary-text, var(--mui-palette-primary-main, "
        "var(--panel-primary-color, #0072b5)))"
    ),
    # A hover tint, not a surface like --fd-surface-card; goes with the sweep.
    "--fd-surface": "var(--mui-palette-action-hover, rgba(127, 127, 127, 0.08))",
    "--fd-hover": "var(--mui-palette-action-selected, rgba(127, 127, 127, 0.14))",
    "--fd-chip-bg": "var(--mui-palette-action-hover, rgba(127, 127, 127, 0.12))",
    "--fd-card-bg": (
        "var(--mui-palette-background-paper, var(--panel-background-color, #ffffff))"
    ),
}


class SpacingError(ValueError):
    """A spacing value that is not a step on the scale."""


def _step(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpacingError(f"{name} must be a spacing step (an int), got {value!r}")
    if not 0 <= value < len(SPACE):
        raise SpacingError(f"{name} must be a step from 0 to {len(SPACE) - 1}, got {value}")
    return SPACE[value]


def space(step: int) -> int:
    """Return the px value of a spacing step.

    Even steps from 4 up match MUI ``sx`` spacing: ``space(5)`` is ``sx={"p": 2}``.
    """
    return _step(step, "step")


def m(
    *steps: int,
    t: int | None = None,
    r: int | None = None,
    b: int | None = None,
    l: int | None = None,  # noqa: E741
    x: int | None = None,
    y: int | None = None,
) -> tuple[int, int, int, int]:
    """Return a Panel ``margin`` (top, right, bottom, left in px) from spacing steps.

    Positional steps follow the CSS shorthand (one to four values); the
    keywords set one side (``t``, ``r``, ``b``, ``l``) or a pair (``x``,
    ``y``) and win over the positional ones, single sides over pairs::

        m(b=3)        # (0, 0, 8, 0)
        m(4, 5)       # (12, 16, 12, 16)
        m(5, b=0)     # (16, 16, 0, 16)
    """
    if len(steps) > 4:
        raise TypeError(f"m() takes at most 4 positional steps, got {len(steps)}")
    if not steps:
        sides = [0, 0, 0, 0]
    elif len(steps) == 1:
        sides = [steps[0]] * 4
    elif len(steps) == 2:
        sides = [steps[0], steps[1], steps[0], steps[1]]
    elif len(steps) == 3:
        sides = [steps[0], steps[1], steps[2], steps[1]]
    else:
        sides = list(steps)
    for index, value in ((0, y), (2, y), (1, x), (3, x), (0, t), (1, r), (2, b), (3, l)):
        if value is not None:
            sides[index] = value
    names = ("top", "right", "bottom", "left")
    top, right, bottom, left = (_step(v, n) for v, n in zip(sides, names, strict=True))
    return (top, right, bottom, left)


# The surface tokens for component styles, with MUI fallbacks for an editor
# served outside FlowDashApp, whose Page is what adds the token stylesheet.
SURFACE_CARD = "var(--fd-surface-card, var(--mui-palette-background-paper))"
SURFACE_OVERLAY = "var(--fd-surface-overlay, var(--mui-palette-background-paper))"
SURFACE_EDGE = "var(--fd-surface-edge, 1px solid var(--mui-palette-divider))"
SHADOW_OVERLAY = f"var(--fd-shadow-overlay, var(--mui-shadows-{SHADOW['overlay']}))"


def below(breakpoint: str) -> str:
    """Return the media or container condition for a width under MUI breakpoint *breakpoint*.

    ``below("md") == "(max-width: 899.95px)"``, as MUI's ``down("md")``.
    """
    return f"(max-width: {BREAKPOINTS[breakpoint] - 0.05}px)"


def at_least(breakpoint: str) -> str:
    """Return the media or container condition for a width from MUI breakpoint *breakpoint* up."""
    return f"(min-width: {BREAKPOINTS[breakpoint]}px)"


#: The sizing limits ``host_limits`` accepts. Panel's ESM components (every
#: ``pn.ui`` component) write ``styles`` inline on their host and clear the
#: inline ``min-*``/``max-*`` sizes whenever a sizing parameter (width, height,
#: margin, sizing_mode...) changes, so limits given in ``styles`` silently stop
#: applying. Classic Bokeh layouts kept them.
HOST_LIMITS = ("min_width", "max_width", "min_height", "max_height")


def host_limits(**limits: int | str) -> str:
    """Return a ``:host`` stylesheet pinning size limits on a component.

    Use it instead of ``styles={"min-width": ...}`` on ``pn.ui`` components:
    ``stylesheets=[host_limits(min_width=0)]``. Integers are pixels.
    """
    unknown = set(limits) - set(HOST_LIMITS)
    if unknown:
        raise ValueError(
            f"host_limits takes {', '.join(HOST_LIMITS)}, not {', '.join(sorted(unknown))}"
        )
    rules = " ".join(
        f"{name.replace('_', '-')}: {f'{value}px' if isinstance(value, int) and value else value} !important;"
        for name, value in limits.items()
    )
    return f":host {{ {rules} }}"


_GUTTER_CSS = f"var(--fd-gutter, {GUTTER['narrow']}px)"


def page_column(width: str) -> dict[str, str]:
    """Return the ``styles`` of a page's one centred column, *width* ``"reading"`` or ``"wide"``.

    The column is the width token plus the gutter on either side, which it
    keeps as padding, so its content is never wider than the token. Give the
    width to this column only, never to its children. The width and gutter
    come from the token stylesheet FlowDashApp adds to every page; outside
    it they fall back to the token's px value and the narrow gutter. The
    column also needs ``page_column_limit(width)`` among its stylesheets.
    """
    if width not in WIDTH:
        raise ValueError(f"width must be one of {', '.join(WIDTH)}, got {width!r}")
    gutter = _GUTTER_CSS
    return {
        "width": "100%",
        "margin": "0 auto",
        "padding-left": gutter,
        "padding-right": gutter,
        "box-sizing": "border-box",
    }


def page_column_limit(width: str) -> str:
    """Return the stylesheet capping a ``page_column(width)`` at the width token and gutters."""
    if width not in WIDTH:
        raise ValueError(f"width must be one of {', '.join(WIDTH)}, got {width!r}")
    return host_limits(
        max_width=f"calc(var(--fd-width-{width}, {WIDTH[width]}px) + 2 * {_GUTTER_CSS})"
    )


#: The CSS class of a page's centred column, for the tests and for hosts.
PAGE_COLUMN_CLASS = "fd-page-column"


def aligned_children(sx: dict | None = None) -> dict:
    """Return ``sx`` for a ``pn.ui.FlexBox`` whose children follow its ``align_items``.

    Material layouts give every child an ``align-self`` from the child's own
    ``align`` (``start`` by default), which overrides the box's ``align_items``;
    classic FlexBoxes left ``align-self`` alone. ``auto`` defers to the box again.
    """
    return {"& > * > *": {"alignSelf": "auto !important"}, **(sx or {})}


def px(step: int) -> str:
    """Return a spacing step as a CSS length, e.g. ``px(3) == "8px"``."""
    return f"{space(step)}px"


def notice_sx(severity: str) -> dict[str, str | int]:
    """Return the ``sx`` of a note inside a surface: an inline MUI standard Alert of *severity*.

    For notes that hold widgets, which panel-material-ui's Alert cannot. MUI
    defines the Alert colours for both schemes; the fallbacks are tints of
    the severity's own colour, so they hold in dark mode too.
    """
    if severity not in ("error", "warning", "info", "success"):
        raise ValueError(f"severity must be error, warning, info or success, got {severity!r}")
    return {
        "bgcolor": (
            f"var(--mui-palette-Alert-{severity}StandardBg, "
            f"rgba(var(--mui-palette-{severity}-mainChannel) / {TINT['selected']}))"
        ),
        "color": f"var(--mui-palette-Alert-{severity}Color, var(--mui-palette-text-primary))",
        # Numeric: MUI multiplies the theme's shape, as --fd-radius-sm does.
        "borderRadius": 1,
        "boxShadow": "none",
    }


def _lifted(percent: int) -> str:
    return (
        f"color-mix(in srgb, var(--mui-palette-common-white, #fff) {percent}%, "
        "var(--mui-palette-background-paper))"
    )


def css_variables() -> dict[str, str]:
    """Every token as a CSS custom property, name to value."""
    props = {f"--fd-space-{i}": f"{px}px" for i, px in enumerate(SPACE)}
    props.update({f"--fd-radius-{k}": value for k, value in _RADIUS_CSS.items()})
    for name, step in TYPE.items():
        props[f"--fd-{name}"] = step.size
        props[f"--fd-{name}-line"] = f"{step.line_height}px"
        props[f"--fd-{name}-weight"] = str(step.weight)
        if step.tracking:
            props[f"--fd-{name}-tracking"] = step.tracking
        if step.uppercase:
            props[f"--fd-{name}-transform"] = "uppercase"
    props.update({f"--fd-tint-{k}": str(a) for k, a in TINT.items()})
    props.update(
        {
            "--fd-surface-page": "var(--mui-palette-background-default)",
            # Mixed rather than switched on a dark class: pmui does not always
            # mark the document dark when the scheme changes after load.
            "--fd-surface-card": _lifted(SURFACE_LIFT["card"]),
            "--fd-surface-overlay": _lifted(SURFACE_LIFT["overlay"]),
            "--fd-surface-edge": "1px solid var(--mui-palette-divider)",
        }
    )
    props.update({f"--fd-shadow-{k}": f"var(--mui-shadows-{n})" for k, n in SHADOW.items()})
    props.update({f"--fd-width-{k}": f"{px}px" for k, px in WIDTH.items()})
    props["--fd-width-full"] = "100%"
    props["--fd-gutter"] = f"{GUTTER['narrow']}px"
    props.update({f"--fd-z-{k}": str(z) for k, z in Z.items()})
    props.update(_ALIASES)
    return props


#: The document stylesheet as text for hosts that supply raw CSS.
TOKEN_CSS = (Path(__file__).parents[1] / "css/tokens.css").read_text(encoding="utf-8")
