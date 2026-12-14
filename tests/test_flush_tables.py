"""Tables inside tiles and report blocks are drawn without their own margin and outline."""

import pandas as pd
import panel as pn
import param

from panel_flowdash.ui.flush_tables import BORDERLESS_CLASS, FLUSH_TABLES_CLASS, FRAME_SURFACE

ROWS = pd.DataFrame({"n": [1, 2, 3]})


def _model(table, root):
    # The Bokeh model Panel rendered for *table* under *root*.
    return table._models[root.ref["id"]][0]


def test_a_table_in_a_frame_is_flush_and_one_outside_keeps_its_frame():
    inside = pn.widgets.Tabulator(ROWS, theme_classes=["pmui-compact"])
    outside = pn.widgets.Tabulator(ROWS)
    frame = pn.Column(pn.Column(inside), css_classes=[FLUSH_TABLES_CLASS])

    root = pn.Row(frame, outside).get_root()

    assert inside.margin == 0
    assert inside.theme_classes == ["pmui-compact", BORDERLESS_CLASS]
    assert _model(inside, root).margin == 0
    assert _model(inside, root).theme_classes == ["pmui-compact", BORDERLESS_CLASS]
    assert outside.margin == (5, 10)
    assert outside.theme_classes == []
    assert _model(outside, root).theme_classes == []


def test_a_table_a_view_draws_anew_inside_a_frame_is_flush():
    class Rows(param.Parameterized):
        count = param.Integer(default=2)

    rows = Rows()
    view = pn.bind(lambda count: pn.widgets.Tabulator(ROWS.head(count)), rows.param.count)
    frame = pn.Column(pn.panel(view), css_classes=[FLUSH_TABLES_CLASS])
    root = frame.get_root()

    rows.count = 3

    (table,) = frame.select(pn.widgets.Tabulator)
    assert len(table.value) == 3
    assert table.margin == 0
    assert _model(table, root).margin == 0
    assert BORDERLESS_CLASS in _model(table, root).theme_classes


def _frozen_css(stylesheets):
    return [css for css in stylesheets if FRAME_SURFACE in getattr(css, "css", str(css))]


def test_frozen_columns_of_a_table_in_a_frame_take_the_frames_surface():
    inside = pn.widgets.Tabulator(ROWS, frozen_columns=["n"])
    outside = pn.widgets.Tabulator(ROWS, frozen_columns=["n"])
    frame = pn.Column(inside, css_classes=[FLUSH_TABLES_CLASS])

    root = pn.Row(frame, outside).get_root()

    (css,) = _frozen_css(inside.stylesheets)
    assert f"var({FRAME_SURFACE}, var(--mui-palette-background-paper" in css
    assert len(_frozen_css(_model(inside, root).stylesheets)) == 1
    assert not _frozen_css(outside.stylesheets)
    assert not _frozen_css(_model(outside, root).stylesheets)

    # Drawn again, the table keeps the one rule.
    again = pn.Row(frame).get_root()
    assert len(_frozen_css(inside.stylesheets)) == 1
    assert len(_frozen_css(_model(inside, again).stylesheets)) == 1


def test_the_frozen_column_rule_comes_after_the_tables_own_stylesheets():
    inside = pn.widgets.Tabulator(ROWS, frozen_columns=["n"])
    frame = pn.Column(inside, css_classes=[FLUSH_TABLES_CLASS])

    root = frame.get_root()

    sheets = [getattr(css, "css", css) for css in _model(inside, root).stylesheets]
    theme = next(
        i
        for i, css in enumerate(sheets)
        if "panel-material-ui theme for Panel's Tabulator" in str(css)
    )
    (frozen,) = [i for i, css in enumerate(sheets) if FRAME_SURFACE in str(css)]
    assert frozen > theme


def test_a_frozen_table_a_view_draws_anew_inside_a_frame_takes_the_frames_surface():
    class Rows(param.Parameterized):
        count = param.Integer(default=2)

    rows = Rows()
    view = pn.bind(
        lambda count: pn.widgets.Tabulator(ROWS.head(count), frozen_columns=["n"]),
        rows.param.count,
    )
    frame = pn.Column(pn.panel(view), css_classes=[FLUSH_TABLES_CLASS])
    root = frame.get_root()

    rows.count = 3

    (table,) = frame.select(pn.widgets.Tabulator)
    assert len(_frozen_css(_model(table, root).stylesheets)) == 1
