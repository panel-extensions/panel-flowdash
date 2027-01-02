import re
from pathlib import Path

import panel as pn
import pytest

import panel_flowdash.ui
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auto_layout import TILE_GUTTER
from panel_flowdash.editor import _SIDE_PANEL_CLASS
from panel_flowdash.ui import tokens
from panel_flowdash.ui.compiled import AssetSheet
from panel_flowdash.ui.controls_bar import _HANDLE_LEFT, _NARROW_KNOWN, STICKY_CLASS
from panel_flowdash.ui.dashboard_bar import (
    EDIT_COMPACT_BREAKPOINT,
    LABEL_LINE_HEIGHT,
    icon_only_below,
    icon_only_params,
)
from panel_flowdash.ui.menus import MENU_ICON_COLUMN, SHORTCUT_CLASS
from panel_flowdash.ui.report_view import COLUMN_WIDTH
from panel_flowdash.ui.status_bar import _BAR_PADDING
from panel_flowdash.ui.tokens import (
    BAR_CONTAINER,
    BREAKPOINTS,
    GUTTER,
    MUI_SPACING_UNIT,
    RADIUS,
    SHADOW_OVERLAY,
    SPACE,
    SURFACE_CARD,
    SURFACE_EDGE,
    SURFACE_LIFT,
    SURFACE_OVERLAY,
    TINT,
    TOKEN_CSS,
    TYPE,
    WIDTH,
    SpacingError,
    at_least,
    below,
    css_variables,
    m,
    notice_sx,
    page_column,
    px,
    space,
    token_stylesheet,
)
from tests import _design_lint

_PUBLIC_SCALES = ("SPACE", "MUI_SPACING_UNIT", "RADIUS", "TYPE", "WIDTH", "BREAKPOINTS")

_PUBLIC_TOKENS = (*_PUBLIC_SCALES, "TypeStep", "SpacingError", "space", "m", "px")


class TestPublicNames:
    @pytest.mark.parametrize("name", _PUBLIC_TOKENS)
    def test_the_ui_package_exports_the_tokens_modules_object(self, name):
        assert name in panel_flowdash.ui.__all__
        assert getattr(panel_flowdash.ui, name) is getattr(tokens, name)

    @pytest.mark.parametrize("name", _PUBLIC_SCALES)
    def test_the_design_lint_checks_against_the_public_scales(self, name):
        assert getattr(_design_lint, name) is getattr(panel_flowdash.ui, name)


class TestScales:
    def test_the_spacing_scale_is_the_designed_one(self):
        assert SPACE == (0, 2, 4, 8, 12, 16, 24, 32, 48)

    def test_every_step_from_4_px_up_is_a_multiple_of_4(self):
        assert all(px % 4 == 0 for px in SPACE if px >= 4)

    def test_spacing_step_5_is_mui_spacing_2(self):
        assert space(5) == 2 * MUI_SPACING_UNIT == 16

    def test_there_are_four_radii(self):
        assert dict(RADIUS) == {"sm": 4, "md": 8, "lg": 12, "full": 999}

    def test_type_sizes_are_rem_and_weights_400_or_500(self):
        for step in TYPE.values():
            assert re.fullmatch(r"\d+(\.\d+)?rem", step.size)
            assert step.weight in (400, 500)

    def test_body_text_stays_at_13_px(self):
        assert TYPE["text-md"].size == "0.8125rem"
        assert TYPE["text-md"].variant == "body2"

    def test_breakpoints_are_muis(self):
        assert dict(BREAKPOINTS) == {"sm": 600, "md": 900, "lg": 1200, "xl": 1536}

    def test_the_scales_are_read_only(self):
        with pytest.raises(TypeError):
            RADIUS["sm"] = 3


class TestMargin:
    def test_no_steps_is_no_margin(self):
        assert m() == (0, 0, 0, 0)

    def test_one_side(self):
        assert m(b=3) == (0, 0, 8, 0)

    @pytest.mark.parametrize(
        ("steps", "margin"),
        [
            ((5,), (16, 16, 16, 16)),
            ((4, 5), (12, 16, 12, 16)),
            ((3, 5, 6), (8, 16, 24, 16)),
            ((1, 2, 3, 4), (2, 4, 8, 12)),
        ],
    )
    def test_positional_steps_follow_the_css_shorthand(self, steps, margin):
        assert m(*steps) == margin

    def test_pairs(self):
        assert m(x=5, y=3) == (8, 16, 8, 16)

    def test_a_side_wins_over_its_pair_and_the_shorthand(self):
        assert m(5, x=3, l=0) == (16, 8, 16, 0)
        assert m(5, b=0) == (16, 16, 0, 16)

    @pytest.mark.parametrize("bad", [9, -1, 1.5, "8px", True, None])
    def test_values_off_the_scale_are_refused(self, bad):
        with pytest.raises(SpacingError):
            m(bad)

    def test_px_values_are_refused_even_when_on_the_scale(self):
        with pytest.raises(SpacingError, match="from 0 to 8"):
            m(16)

    def test_more_than_four_steps_is_an_error(self):
        with pytest.raises(TypeError):
            m(1, 2, 3, 4, 5)

    def test_space_refuses_steps_off_the_scale(self):
        with pytest.raises(SpacingError):
            space(len(SPACE))


class TestStylesheet:
    def test_every_scale_has_custom_properties(self):
        props = css_variables()
        assert props["--fd-space-5"] == "16px"
        assert props["--fd-text-xs-tracking"] == "0.5px"
        assert props["--fd-text-md"] == "0.8125rem"
        assert props["--fd-text-md-line"] == "20px"
        assert props["--fd-title-md-weight"] == "500"
        assert props["--fd-width-reading"] == "960px"
        assert props["--fd-shadow-overlay"] == "var(--mui-shadows-8)"
        assert props["--fd-z-sticky"] == "2"
        assert len([p for p in props if p.startswith("--fd-space-")]) == len(SPACE)

    def test_radii_follow_the_theme_corner_radius(self):
        props = css_variables()
        assert props["--fd-radius-sm"] == "var(--mui-shape-borderRadius, 4px)"
        assert props["--fd-radius-md"] == "calc(2 * var(--fd-radius-sm))"
        assert props["--fd-radius-lg"] == "calc(3 * var(--fd-radius-sm))"
        assert props["--fd-radius-full"] == "999px"

    def test_surfaces_come_from_the_mui_palette(self):
        props = css_variables()
        assert props["--fd-surface-page"] == "var(--mui-palette-background-default)"
        assert props["--fd-surface-card"] == (
            "color-mix(in srgb, var(--mui-palette-common-white, #fff) 5%, "
            "var(--mui-palette-background-paper))"
        )
        assert props["--fd-surface-overlay"] == (
            "color-mix(in srgb, var(--mui-palette-common-white, #fff) 12%, "
            "var(--mui-palette-background-paper))"
        )
        assert props["--fd-surface-edge"] == "1px solid var(--mui-palette-divider)"

    def test_existing_colour_aliases_keep_their_values(self):
        props = css_variables()
        assert props["--fd-muted"].startswith("var(--mui-palette-text-secondary,")
        assert props["--fd-divider"].startswith("var(--mui-palette-divider,")
        assert props["--fd-rule"] == "var(--fd-divider)"

    def test_the_stylesheet_declares_every_token_on_root(self):
        root = TOKEN_CSS.split("}", 1)[0]
        assert root.startswith(":root {")
        for name, value in css_variables().items():
            assert f"  {name}: {value};" in root

    def test_components_declare_the_colour_aliases_with_the_token_values(self):
        sheets = Path(tokens.__file__).parents[1] / "css"
        declared = {}
        for sheet in sorted(sheets.glob("*.css")):
            if sheet.name == "tokens.css":
                continue
            css = sheet.read_text(encoding="utf-8")
            for name, value in re.findall(r"(--fd-[a-z0-9-]+)\s*:\s*([^;{}]+);", css):
                if name in tokens._ALIASES:
                    declared[(sheet.stem, name)] = value.strip()
        assert {"node-card", "inspector-chart"} <= {stem for stem, _ in declared}
        assert declared == {key: tokens._ALIASES[key[1]] for key in declared}

    def test_the_stylesheet_is_generated_from_the_tokens(self):
        # `pixi run compile` rewrites css/tokens.css; a hand edit there would drift.
        sheet = Path(tokens.__file__).parents[1] / "css" / "tokens.css"
        assert sheet.read_text(encoding="utf-8") == TOKEN_CSS == token_stylesheet()

    def test_the_gutter_widens_at_the_md_breakpoint(self):
        assert "--fd-gutter: 16px;" in TOKEN_CSS
        assert "@media (min-width: 900px) {\n  :root { --fd-gutter: 24px; }" in TOKEN_CSS

    def test_each_raised_surface_is_lighter_than_the_one_below(self):
        assert 0 < SURFACE_LIFT["card"] < SURFACE_LIFT["overlay"]

    def test_surfaces_do_not_depend_on_a_dark_class(self):
        # pmui does not always mark the document dark when the scheme changes after load.
        assert ".dark" not in TOKEN_CSS


class TestPage:
    def _app(self, tmp_path, **params):
        return FlowDashApp(registry={}, project_dir=tmp_path, store=MemoryAssetStore(), **params)

    def test_a_standalone_page_inlines_the_token_stylesheet(self, tmp_path):
        app = self._app(tmp_path)
        assert app._page.resolve_resources()["raw_css"][0] == TOKEN_CSS

    def test_page_options_raw_css_comes_after_the_tokens(self, tmp_path):
        app = self._app(tmp_path, page_options={"raw_css": [":root { --x: 1; }"]})
        assert app._page.resolve_resources()["raw_css"] == [TOKEN_CSS, ":root { --x: 1; }"]

    def test_raw_css_none_is_no_extra_css(self, tmp_path):
        app = self._app(tmp_path, page_options={"raw_css": None})
        assert app._page.resolve_resources()["raw_css"] == [TOKEN_CSS]

    def test_a_single_raw_css_string_is_kept(self, tmp_path):
        app = self._app(tmp_path, page_options={"raw_css": ":root { --x: 1; }"})
        assert app._page.resolve_resources()["raw_css"] == [TOKEN_CSS, ":root { --x: 1; }"]


class TestViewStylesheets:
    def test_media_queries_use_the_breakpoints(self):
        widths = {width for bp in BREAKPOINTS.values() for width in (bp, bp - 0.05)}
        for path in (_design_lint.SRC / "css").glob("*.css"):
            for query in re.findall(r"@media\s+([^{]+)", path.read_text(encoding="utf-8")):
                for width in re.findall(r"(?:min|max)-width\s*:\s*([\d.]+)px", query):
                    assert float(width) in widths, f"{path.name}: {query}"

    def test_report_and_export_use_the_same_reading_width(self):
        assert COLUMN_WIDTH == WIDTH["reading"]
        assert f"max-width: {COLUMN_WIDTH}px;" in AssetSheet("report-article").text()

    def test_report_contents_fit_beside_the_rail_and_gutters(self):
        side = AssetSheet("report-side").text()
        assert f"@media {below('xl')}" in side
        width = BREAKPOINTS["xl"] - pn.ui.Page.rail_width - 2 * GUTTER["wide"]
        assert f"@container (max-width: {width - 0.05}px)" in side

    @pytest.mark.parametrize(("name", "width"), [("keys", 780), ("toggle", 960), ("counts", 520)])
    def test_status_queries_exclude_the_bar_padding(self, name, width):
        sheet = AssetSheet(f"status-{name}").text()
        assert f"@container fd-status-bar (max-width: {width - 2 * _BAR_PADDING}px)" in sheet


class TestPx:
    def test_a_step_becomes_a_css_length(self):
        assert px(3) == "8px"
        assert px(0) == "0px"

    def test_a_value_off_the_scale_is_refused(self):
        with pytest.raises(SpacingError):
            px(9)


class TestBreakpoints:
    def test_conditions_follow_mui_up_and_down(self):
        assert below("md") == "(max-width: 899.95px)"
        assert at_least("md") == "(min-width: 900px)"
        with pytest.raises(KeyError):
            below("tablet")


class TestIconOnly:
    def test_the_rules_leave_the_tooltip_sheet_to_icon_only_params(self):
        tooltips = AssetSheet("bar-tooltips").text()
        rules = icon_only_below(EDIT_COMPACT_BREAKPOINT, "Save first")
        assert tooltips not in rules
        assert '--fd-tip: "Save first";' in rules

    @pytest.mark.parametrize(
        ("tooltip", "quoted"),
        [
            ('Save "Sales" first', r'"Save \22 Sales\22  first"'),
            ("a\\b", r'"a\5c b"'),
            ("one\ntwo", r'"one\a two"'),
            ("x</style>", r'"x\3c /style\3e "'),
        ],
    )
    def test_the_disabled_tooltip_stays_one_css_string(self, tooltip, quoted):
        rules = icon_only_below(EDIT_COMPACT_BREAKPOINT, tooltip)
        assert f"--fd-tip: {quoted};" in rules

    def test_icon_only_params_add_the_tooltip_sheet_to_the_callers(self):
        params = icon_only_params(
            EDIT_COMPACT_BREAKPOINT, "Save first", css_classes=["mine"], stylesheets=[".x {}"]
        )
        assert params["css_classes"] == ["mine", "fd-css-bar-tooltips"]
        assert params["stylesheets"] == [
            AssetSheet("bar-tooltips").text(),
            ".x {}",
            icon_only_below(EDIT_COMPACT_BREAKPOINT, "Save first"),
        ]


class TestShellStylesheets:
    @pytest.mark.parametrize(
        ("name", "media", "container"),
        [
            (
                "bar-actions",
                [below(k) for k in ("sm", "md", "md", "lg", "xl")],
                ["md", "lg", "xl"],
            ),
            ("control-row", [below("sm")], []),
            ("controls", [below("md")], []),
            ("phone-only", [at_least("sm")], []),
            ("phone-touch", [below("sm")], []),
            ("side-panel", [below("sm")], []),
        ],
    )
    def test_queries_match_the_breakpoints(self, name, media, container):
        css = AssetSheet(name).text()
        queries = re.findall(r"@(?:media|container) [^{]+", css)
        expected = [f"@media {condition}" for condition in media]
        expected.extend(f"@container {BAR_CONTAINER} {below(k)}" for k in container)
        assert sorted(query.strip() for query in queries) == sorted(expected)

    def test_control_spacing_and_classes_match_the_layout(self):
        css = AssetSheet("controls").text()
        assert f"padding-top: {TILE_GUTTER}px;" in css
        assert f"left: {_HANDLE_LEFT}px;" in css
        assert f".{_NARROW_KNOWN}" in css
        assert f".{STICKY_CLASS}" in css
        assert f".{_SIDE_PANEL_CLASS}" in AssetSheet("side-panel").text()

    def test_menu_icons_and_shortcuts_match_the_row(self):
        css = AssetSheet("menus").text()
        assert f"min-width: {MENU_ICON_COLUMN}px;" in css
        assert f"  width: {MENU_ICON_COLUMN}px;" in css
        assert f"margin-right: {MENU_ICON_COLUMN - 20}px;" in css
        assert f".{SHORTCUT_CLASS}" in css

    def test_compact_actions_match_the_header(self):
        css = AssetSheet("bar-actions").text()
        heights = re.findall(r"(?:^|\s)(?:line-)?height: (.+?) !important;", css)
        assert set(heights) == {LABEL_LINE_HEIGHT}


class TestPageColumn:
    @pytest.mark.parametrize("width", ["reading", "wide"])
    def test_the_width_sits_inside_the_gutters_and_is_centred(self, width):
        styles = page_column(width)
        assert styles["max-width"] == (
            f"calc(var(--fd-width-{width}, {WIDTH[width]}px) + 2 * var(--fd-gutter, {GUTTER['narrow']}px))"
        )
        assert (
            styles["padding-left"]
            == styles["padding-right"]
            == (f"var(--fd-gutter, {GUTTER['narrow']}px)")
        )
        assert styles["margin"] == "0 auto"
        assert styles["box-sizing"] == "border-box"

    def test_a_width_off_the_scale_is_refused(self):
        with pytest.raises(ValueError, match="reading, wide"):
            page_column("full")


class TestSurfaces:
    @pytest.mark.parametrize(
        "value", [SURFACE_CARD, SURFACE_EDGE, SURFACE_OVERLAY, SHADOW_OVERLAY]
    )
    def test_each_falls_back_to_mui_outside_the_app(self, value):
        name = re.match(r"var\((--fd-[a-z-]+), (.+)\)$", value)
        assert name is not None
        assert name.group(1) in css_variables()
        assert "var(--mui-" in name.group(2)


class TestNoticeSx:
    @pytest.mark.parametrize("severity", ["error", "warning", "info", "success"])
    def test_a_notice_takes_the_alert_colours_of_its_severity(self, severity):
        sx = notice_sx(severity)
        assert sx["bgcolor"].startswith(f"var(--mui-palette-Alert-{severity}StandardBg, ")
        assert f"--mui-palette-{severity}-mainChannel) / {TINT['selected']}" in sx["bgcolor"]
        assert sx["color"].startswith(f"var(--mui-palette-Alert-{severity}Color, ")
        assert sx["borderRadius"] == 1
        assert sx["boxShadow"] == "none"

    def test_no_light_colour_is_hard_coded(self):
        assert not re.search(r"#[0-9a-f]{3,6}\b", str(notice_sx("info")), re.I)

    def test_an_unknown_severity_is_refused(self):
        with pytest.raises(ValueError, match="severity"):
            notice_sx("primary")
