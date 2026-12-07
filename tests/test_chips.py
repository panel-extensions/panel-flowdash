import panel_material_ui as pmui
import pytest

from panel_flowdash.ui.chips import (
    MODEL_PILL_CSS,
    ROLE_SIZE,
    ROLES,
    SIZES,
    TONES,
    chip,
    chip_sx,
    style_chip,
)
from panel_flowdash.ui.tokens import TYPE

LOOKS = [
    # role, selected, variant, background, text colour
    (
        "filter",
        True,
        "filled",
        "rgba(var(--mui-palette-primary-mainChannel) / 0.12)",
        "primary.text",
    ),
    ("filter", False, "outlined", "transparent", "text.primary"),
    ("scope", True, "filled", "action.selected", "text.primary"),
    ("scope", False, "outlined", "transparent", "text.secondary"),
    ("value", False, "outlined", "transparent", "text.secondary"),
]


@pytest.mark.parametrize("role", ROLES)
def test_each_role_has_its_size_and_the_full_radius(role):
    sx = chip_sx(role)
    size = ROLE_SIZE[role]
    assert sx["height"] == f"{SIZES[size]}px"
    assert sx["fontSize"] == TYPE["text-md" if size == "md" else "text-sm"].size
    assert sx["borderRadius"] == "var(--fd-radius-full, 999px)"
    assert (SIZES["md"], SIZES["sm"]) == (28, 22)


def test_filter_and_scope_are_28_px_and_status_and_value_22():
    assert {r: ROLE_SIZE[r] for r in ROLES} == {
        "filter": "md",
        "scope": "md",
        "status": "sm",
        "value": "sm",
    }


@pytest.mark.parametrize(("role", "selected", "variant", "bg", "color"), LOOKS)
def test_each_role_has_its_look(role, selected, variant, bg, color):
    widget = chip("Label", role, selected=selected)
    assert isinstance(widget, pmui.Chip)
    assert widget.variant == variant
    assert widget.color == "default"
    assert widget.sx["bgcolor"] == bg
    assert widget.sx["color"] == color
    assert {"fd-chip", f"fd-chip-{role}"} <= set(widget.css_classes)


def test_only_outlined_looks_have_a_visible_border():
    for role, selected, variant, *_ in LOOKS:
        border = chip_sx(role, selected=selected)["border"]
        assert border == ("1px solid" if variant == "outlined" else "1px solid transparent")


@pytest.mark.parametrize("tone", [t for t in TONES if t != "neutral"])
def test_status_chips_are_tonal_in_their_colour(tone):
    widget = chip("Placed", "status", tone=tone)
    assert widget.variant == "filled"
    assert widget.sx["bgcolor"] == f"rgba(var(--mui-palette-{tone}-mainChannel) / 0.12)"
    assert widget.sx["color"].startswith(f"{tone}.")
    assert widget.sx["cursor"] == "default"


def test_a_neutral_status_chip_is_quiet():
    sx = chip_sx("status")
    assert (sx["bgcolor"], sx["color"]) == ("action.selected", "text.secondary")


def test_a_selected_filter_chip_shows_a_check_and_loses_it_when_switched_off():
    widget = chip("All 3", "filter", selected=True)
    assert widget.icon == "check"
    style_chip(widget, "filter", selected=False, label="All 3")
    assert (widget.icon, widget.variant) == (None, "outlined")
    style_chip(widget, "filter", selected=True, label="All 4")
    assert (widget.icon, widget.variant, widget.label) == ("check", "filled", "All 4")


def test_parameters_win_over_the_look():
    widget = chip("Wind", "scope", icon="storage", sx={"height": "30px"}, margin=(0, 4))
    assert widget.icon == "storage"
    assert widget.sx == {"height": "30px"}
    assert widget.margin == (0, 4)


def test_unknown_roles_and_tones_are_refused():
    with pytest.raises(ValueError, match="role"):
        chip_sx("badge")
    with pytest.raises(ValueError, match="tone"):
        chip_sx("status", tone="purple")


def test_the_model_pill_takes_the_scope_look():
    assert "--mui-palette-text-primaryChannel" in MODEL_PILL_CSS
    assert "--mui-palette-action-selectedOpacity" in MODEL_PILL_CSS
