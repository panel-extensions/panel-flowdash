"""UI tests proving report block reordering moves existing views without re-rendering them."""

import pandas as pd
import panel as pn
import panel_material_ui as pmui
import param
import pytest
from bokeh.plotting import figure
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import FlowDash, register
from panel_flowdash.component_library import normalize_components
from panel_flowdash.turns import agent_edits

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component, stable_box

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def _deck_spec():
    return {
        "initialViewState": {"latitude": 37.77, "longitude": -122.42, "zoom": 10},
        "layers": [
            {
                "@@type": "ScatterplotLayer",
                "data": [{"position": [-122.42, 37.77]}],
                "getPosition": "@@=position",
                "getRadius": 100,
            }
        ],
    }


@register(page=False, component=True, title="Deck map")
class _LumenStyleDeck(pn.viewable.Viewer):
    """ParamMethod returning pmui.Column(pn.pane.DeckGL(...)), mirroring Lumen/deckgl."""

    _spec = param.Parameter(default=None)

    def __init__(self, **params):
        super().__init__(**params)
        self._spec = _deck_spec()

    @param.depends("_spec")
    def _render(self):
        return pmui.Column(
            pn.pane.DeckGL(self._spec, sizing_mode="stretch_both", min_height=200),
            sizing_mode="stretch_both",
            margin=0,
        )

    def __panel__(self):
        return pn.panel(self._render)


@register(page=False, component=True, title="Plain deck")
def _plain_deck(config):
    return pn.pane.DeckGL(_deck_spec(), sizing_mode="stretch_both")


@register(page=False, component=True, title="Vega chart")
def _vega_chart(config):
    return pn.pane.Vega(
        {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": [{"x": "A", "y": 1}, {"x": "B", "y": 2}]},
            "mark": "bar",
            "encoding": {
                "x": {"field": "x", "type": "nominal"},
                "y": {"field": "y", "type": "quantitative"},
            },
            "width": "container",
            "height": "container",
        },
        sizing_mode="stretch_both",
    )


@register(page=False, component=True, title="Bokeh chart")
def _bokeh_chart(config):
    p = figure(height=200, sizing_mode="stretch_width")
    p.vbar(x=[1, 2, 3], top=[1, 2, 3], width=0.5)
    return pn.pane.Bokeh(p, sizing_mode="stretch_both")


@register(page=False, component=True, title="Table")
def _table_view(config):
    return pn.widgets.Tabulator(
        pd.DataFrame({"a": range(50), "b": range(50)}),
        height=200,
        sizing_mode="stretch_width",
    )


def _visual_nth(locator, index):
    dom_index = locator.evaluate_all(
        """(els, idx) => {
          const ordered = els
            .map((el, i) => [el.getBoundingClientRect().top, i])
            .sort((a, b) => a[0] - b[0]);
          return ordered[idx]?.[1] ?? idx;
        }""",
        index,
    )
    return locator.nth(dom_index)


def _pick_menu(page, report, index, label):
    """Pick *label* from the menu of block *index* (visual order), retrying if entries update."""
    menu = _visual_nth(report.locator(".fd-report-block-menu"), index)
    item = page.get_by_role("menuitem", name=label)

    def picked():
        # The menu closes if its entries change as it opens, e.g. right after a move.
        menu.scroll_into_view_if_needed()
        menu.click()
        try:
            item.click(timeout=1500)
        except Exception:
            page.keyboard.press("Escape")
            return False
        return True

    wait_until(picked, page, timeout=15000)


def _block_ids(editor):
    return [next(iter(b.values())) for b in editor.report["blocks"]]


def _visual_block_kinds(page):
    return page.evaluate(
        """() => {
        function walkViews(v, out = []) {
          if (!v) return out;
          out.push(v);
          if (typeof v.children === 'function') for (const c of v.children()) walkViews(c, out);
          return out;
        }
        const all = [];
        for (const r of Array.from(window.Bokeh?.index?.roots || [])) walkViews(r, all);
        const eb = all.find(v => v.model?.css_classes?.includes('fd-report-blocks'));
        if (!eb) return [];
        return [...eb.shadow_el.children]
          .filter(el => el.classList.contains('fd-report-block'))
          .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
          .map(el => [...el.classList].find(c => c.startsWith('fd-report-block-')).replace('fd-report-block-', ''));
    }"""
    )


def _install_hooks(page):
    """Hook Panel view prototypes and record initial DeckGL/Vega/Tabulator/Bokeh instances."""
    page.evaluate(
        """() => {
        function walkViews(v, out = []) {
          if (!v) return out;
          out.push(v);
          if (typeof v.children === 'function') for (const c of v.children()) walkViews(c, out);
          return out;
        }
        const all = [];
        for (const r of Array.from(window.Bokeh?.index?.roots || [])) walkViews(r, all);
        const decks = all.filter(v => v.constructor?.name === 'DeckGLPlotView');
        const vegas = all.filter(v => v.constructor?.name === 'VegaPlotView');
        const plots = all.filter(v => ['PlotView', 'FigureView'].includes(v.constructor?.name));
        const tabV = all.find(v => v.constructor?.name === 'DataTabulatorView');
        const eb = all.find(v => v.model?.css_classes?.includes('fd-report-blocks'));
        const blockViews = [];
        walkViews(eb, blockViews);
        const existingReacts = blockViews.filter(v => v.constructor?.name === 'ReactComponentView');

        window.__rrd = {
          deckRender: 0, deckRemove: 0, deckResize: 0,
          vegaRender: 0, vegaRemove: 0, vegaPlot: 0,
          plotRender: 0, plotRemove: 0,
          tabRender: 0, tabRemove: 0,
          reactForceUpdate: 0,
        };
        const hook = (proto, method, key) => {
          const orig = proto[method];
          proto[method] = function(...args) {
            window.__rrd[key]++;
            return orig.apply(this, args);
          };
        };
        hook(Object.getPrototypeOf(decks[0]), 'render', 'deckRender');
        hook(Object.getPrototypeOf(decks[0]), 'remove', 'deckRemove');
        hook(Object.getPrototypeOf(decks[0]), 'resize', 'deckResize');
        hook(Object.getPrototypeOf(vegas[0]), 'render', 'vegaRender');
        hook(Object.getPrototypeOf(vegas[0]), 'remove', 'vegaRemove');
        hook(Object.getPrototypeOf(vegas[0]), '_plot', 'vegaPlot');
        hook(Object.getPrototypeOf(plots[0]), 'render', 'plotRender');
        hook(Object.getPrototypeOf(plots[0]), 'remove', 'plotRemove');
        hook(Object.getPrototypeOf(tabV), 'render', 'tabRender');
        hook(Object.getPrototypeOf(tabV), 'remove', 'tabRemove');
        for (const rv of existingReacts) {
          const orig = rv.force_update.bind(rv);
          rv.force_update = function(...args) {
            window.__rrd.reactForceUpdate++;
            return orig(...args);
          };
        }

        const plotCanvas = (p) =>
          p.canvas_view?.primary?.el
          ?? p.canvas_view?.shadow_el?.querySelector('canvas')
          ?? p.shadow_el?.querySelector('canvas')
          ?? p.el?.querySelector('canvas')
          ?? null;
        const vegaSurface = (v) =>
          v.shadow_el?.querySelector('canvas, svg')
          ?? v.el?.querySelector('canvas, svg')
          ?? null;
        const holder = tabV.shadow_el?.querySelector('.tabulator-tableholder');
        if (holder) holder.scrollTop = 120;
        window.__rrdTabHolder = holder;
        window.__rrdDecks = decks.map(d => ({
          id: d.model.id,
          view: d,
          deckGL: d.deckGL,
          canvas: d.shadow_el?.querySelector('canvas'),
        }));
        window.__rrdVegas = vegas.map(v => ({
          id: v.model.id,
          view: v,
          vegaView: v.vega_view,
          canvas: vegaSurface(v),
        }));
        window.__rrdPlots = plots.map(p => ({
          id: p.model.id,
          view: p,
          canvas: plotCanvas(p),
        }));
    }"""
    )


def _assert_no_rerenders(page):
    state = page.evaluate(
        """() => {
        function walkViews(v, out = []) {
          if (!v) return out;
          out.push(v);
          if (typeof v.children === 'function') for (const c of v.children()) walkViews(c, out);
          return out;
        }
        const plotCanvas = (p) =>
          p.canvas_view?.primary?.el
          ?? p.canvas_view?.shadow_el?.querySelector('canvas')
          ?? p.shadow_el?.querySelector('canvas')
          ?? p.el?.querySelector('canvas')
          ?? null;
        const vegaSurface = (v) =>
          v.shadow_el?.querySelector('canvas, svg')
          ?? v.el?.querySelector('canvas, svg')
          ?? null;
        const all = [];
        for (const r of Array.from(window.Bokeh?.index?.roots || [])) walkViews(r, all);
        const decks = all.filter(v => v.constructor?.name === 'DeckGLPlotView');
        const vegas = all.filter(v => v.constructor?.name === 'VegaPlotView');
        const plots = all.filter(v => ['PlotView', 'FigureView'].includes(v.constructor?.name));
        return {
          counts: {...window.__rrd},
          tabScroll: window.__rrdTabHolder?.scrollTop,
          deckCount: window.__rrdDecks.length,
          vegaCount: window.__rrdVegas.length,
          plotCount: window.__rrdPlots.length,
          decksIntact: window.__rrdDecks.every(orig => {
            const cur = decks.find(d => d.model.id === orig.id);
            return orig.canvas !== null
              && cur === orig.view
              && cur.deckGL === orig.deckGL
              && cur.shadow_el?.querySelector('canvas') === orig.canvas;
          }),
          vegasIntact: window.__rrdVegas.every(orig => {
            const cur = vegas.find(v => v.model.id === orig.id);
            return orig.canvas !== null
              && cur === orig.view
              && cur.vega_view === orig.vegaView
              && vegaSurface(cur) === orig.canvas;
          }),
          plotsIntact: window.__rrdPlots.every(orig => {
            const cur = plots.find(p => p.model.id === orig.id);
            return orig.canvas !== null
              && cur === orig.view
              && plotCanvas(cur) === orig.canvas;
          }),
        };
    }"""
    )
    assert state["counts"] == {
        "deckRender": 0,
        "deckRemove": 0,
        "deckResize": 0,
        "vegaRender": 0,
        "vegaRemove": 0,
        "vegaPlot": 0,
        "plotRender": 0,
        "plotRemove": 0,
        "tabRender": 0,
        "tabRemove": 0,
        "reactForceUpdate": 0,
    }
    assert state["deckCount"] == 3
    assert state["vegaCount"] == 2
    assert state["plotCount"] == 1
    assert state["decksIntact"] is True
    assert state["vegasIntact"] is True
    assert state["plotsIntact"] is True
    assert state["tabScroll"] == 120


def test_reordering_report_blocks_does_not_rerender_deckgl_vega_or_table_views(page):
    editor = FlowDash(
        normalize_components(
            {
                "Test/Deck": _LumenStyleDeck,
                "Test/PlainDeck": _plain_deck,
                "Test/Vega": _vega_chart,
                "Test/Bokeh": _bokeh_chart,
                "Test/Table": _table_view,
            }
        ),
        notifications=False,
        editable=True,
    )
    editor.add_component("Test/Deck", {}, instance_id="node_deck")
    editor.add_component("Test/Vega", {}, instance_id="node_vega")
    editor.add_component("Test/Bokeh", {}, instance_id="node_bokeh")
    editor.add_component("Test/Table", {}, instance_id="node_table")
    editor.add_component(
        "Widgets/KPI", {"label": "Total", "suffix": " MW"}, instance_id="node_kpi"
    )
    editor.add_component("Test/PlainDeck", {}, instance_id="group_deck")
    editor.add_component("Test/Vega", {}, instance_id="group_vega")
    editor.group_nodes(["group_deck", "group_vega"], label="Map Group", group_id="g1")
    with agent_edits("run1", "Show map"):
        editor.add_component("Test/PlainDeck", {}, instance_id="turn_deck")
    editor.end_agent_turns("run1")
    turn_id = editor.turns[-1].id

    editor.set_report(
        {
            "title": "Reorder without rerender",
            "blocks": [
                {"heading": "Top"},
                {"node": "node_deck"},
                {"node": "node_vega"},
                {"node": "node_bokeh"},
                {"node": "node_table"},
                {"node": "node_kpi"},
                {"group": "g1"},
                {"turn": turn_id},
            ],
        }
    )

    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    serve_component(page, editor)
    page.get_by_role("button", name="Report", exact=True).click(timeout=DASHBOARD_LOAD_TIMEOUT)
    report = page.locator(".flowdash-report")
    expect(report.locator(".fd-report-handle button")).to_have_count(
        8, timeout=DASHBOARD_LOAD_TIMEOUT
    )

    def views_ready():
        return page.evaluate(
            """() => {
            function walkViews(v, out = []) {
              if (!v) return out;
              out.push(v);
              if (typeof v.children === 'function') for (const c of v.children()) walkViews(c, out);
              return out;
            }
            const all = [];
            for (const r of Array.from(window.Bokeh?.index?.roots || [])) walkViews(r, all);
            const decks = all.filter(v => v.constructor?.name === 'DeckGLPlotView');
            const vegas = all.filter(v => v.constructor?.name === 'VegaPlotView');
            const plots = all.filter(v => ['PlotView', 'FigureView'].includes(v.constructor?.name));
            const tabs = all.filter(v => v.constructor?.name === 'DataTabulatorView');
            const plotCanvas = (p) =>
              p.canvas_view?.primary?.el
              ?? p.canvas_view?.shadow_el?.querySelector('canvas')
              ?? p.shadow_el?.querySelector('canvas')
              ?? p.el?.querySelector('canvas')
              ?? null;
            const vegaSurface = (v) =>
              v.shadow_el?.querySelector('canvas, svg')
              ?? v.el?.querySelector('canvas, svg')
              ?? null;
            return decks.length === 3 && decks.every(v => !!v.deckGL && !!v.shadow_el?.querySelector('canvas'))
              && vegas.length === 2 && vegas.every(v => !!v.vega_view && !!vegaSurface(v))
              && plots.length === 1 && plots.every(p => !!plotCanvas(p))
              && tabs.length === 1;
        }"""
        )

    wait_until(views_ready, page, timeout=DASHBOARD_LOAD_TIMEOUT)
    _install_hooks(page)

    # 1. Keyboard reorder: move Heading down past the deck.gl and Vega blocks.
    _visual_nth(report.locator(".fd-report-handle button"), 0).focus()
    page.keyboard.press("ArrowDown")
    wait_until(
        lambda: _block_ids(editor)[:3] == ["node_deck", "Top", "node_vega"],
        page,
        timeout=10000,
    )
    wait_until(
        lambda: _visual_block_kinds(page)[:3] == ["node", "heading", "node"],
        page,
        timeout=10000,
    )
    _assert_no_rerenders(page)

    # 2. Menu reorder: move the deck.gl block down via its block menu.
    _pick_menu(page, report, 0, "Move down")
    wait_until(
        lambda: _block_ids(editor)[:3] == ["Top", "node_deck", "node_vega"],
        page,
        timeout=10000,
    )
    wait_until(
        lambda: _visual_block_kinds(page)[:3] == ["heading", "node", "node"],
        page,
        timeout=10000,
    )
    _assert_no_rerenders(page)

    # 3. Drag handle reorder: drag Heading below the deck.gl block.
    handle = stable_box(_visual_nth(report.locator(".fd-report-handle button"), 0), page)
    target = stable_box(_visual_nth(report.locator(".fd-report-insert"), 2), page)
    x, y = handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 5)
    page.mouse.move(x, target["y"] + target["height"] / 2, steps=10)
    expect(page.locator(".fd-report-drop-line")).to_be_visible()
    page.mouse.up()
    wait_until(
        lambda: _block_ids(editor)[:3] == ["node_deck", "Top", "node_vega"],
        page,
        timeout=10000,
    )
    wait_until(
        lambda: _visual_block_kinds(page)[:3] == ["node", "heading", "node"],
        page,
        timeout=10000,
    )
    _assert_no_rerenders(page)

    # 4. Move the group block (g1) down past the turn block (turn_id) via its block menu,
    #    crossing section headings so _sync_heading updates anchor classes on both cached sections.
    group_heading = editor.report_view._group_sections["g1"][1]
    turn_heading = editor.report_view._turn_sections[turn_id]["heading"]
    group_anchor_before = list(group_heading.css_classes)
    turn_anchor_before = list(turn_heading.css_classes)
    assert group_anchor_before != turn_anchor_before
    _pick_menu(page, report, 6, "Move down")
    wait_until(
        lambda: _block_ids(editor)[6:] == [turn_id, "g1"],
        page,
        timeout=10000,
    )
    wait_until(
        lambda: _visual_block_kinds(page)[6:] == ["turn", "group"],
        page,
        timeout=10000,
    )
    assert list(group_heading.css_classes) == turn_anchor_before
    assert list(turn_heading.css_classes) == group_anchor_before
    _assert_no_rerenders(page)

    # 5. Move the group block back up past the turn block via its block menu.
    _pick_menu(page, report, 7, "Move up")
    wait_until(
        lambda: _block_ids(editor)[6:] == ["g1", turn_id],
        page,
        timeout=10000,
    )
    wait_until(
        lambda: _visual_block_kinds(page)[6:] == ["group", "turn"],
        page,
        timeout=10000,
    )
    assert list(group_heading.css_classes) == group_anchor_before
    assert list(turn_heading.css_classes) == turn_anchor_before
    _assert_no_rerenders(page)

    # 6. Opening and closing the insert bar above the views keeps them intact too.
    insert_btn = _visual_nth(report.locator(".fd-report-insert-button"), 0)
    insert_btn.scroll_into_view_if_needed()
    insert_btn.click()
    expect(report.locator(".fd-report-insert-bar")).to_be_visible()
    report.locator(".fd-report-insert-bar").get_by_role("button", name="Close").click()
    expect(report.locator(".fd-report-insert-bar")).to_have_count(0)
    _assert_no_rerenders(page)

    assert errors == []


def test_resizing_a_block_after_reordering_updates_the_moved_block(page):
    editor = FlowDash(
        normalize_components({"Test/Vega": _vega_chart, "Test/Bokeh": _bokeh_chart}),
        notifications=False,
        editable=True,
    )
    editor.add_component("Test/Vega", {}, instance_id="chart_a")
    editor.add_component("Test/Bokeh", {}, instance_id="chart_b")
    editor.set_report(
        {
            "title": "Resize after reorder",
            "blocks": [{"node": "chart_a"}, {"node": "chart_b"}],
        }
    )

    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    serve_component(page, editor)
    page.get_by_role("button", name="Report", exact=True).click(timeout=DASHBOARD_LOAD_TIMEOUT)
    report = page.locator(".flowdash-report")
    expect(report.locator(".fd-report-resize button")).to_have_count(
        2, timeout=DASHBOARD_LOAD_TIMEOUT
    )

    # Move chart_b (DOM index 1) above chart_a (DOM index 0) so visual order differs from DOM order.
    _visual_nth(report.locator(".fd-report-handle button"), 1).focus()
    page.keyboard.press("ArrowUp")
    wait_until(
        lambda: _block_ids(editor) == ["chart_b", "chart_a"],
        page,
        timeout=10000,
    )
    # Wait for the browser to apply the new CSS flex order before inspecting visual positions.
    wait_until(
        lambda: page.evaluate(
            """() => {
            function walkViews(v, out = []) {
              if (!v) return out;
              out.push(v);
              if (typeof v.children === 'function') for (const c of v.children()) walkViews(c, out);
              return out;
            }
            const all = [];
            for (const r of Array.from(window.Bokeh?.index?.roots || [])) walkViews(r, all);
            const eb = all.find(v => v.model?.css_classes?.includes('fd-report-blocks'));
            if (!eb) return false;
            const els = [...eb.shadow_el.children].filter(el => el.classList.contains('fd-report-block'));
            return els.length === 2
              && parseInt(getComputedStyle(els[1]).order, 10) < parseInt(getComputedStyle(els[0]).order, 10);
        }"""
        ),
        page,
        timeout=10000,
    )

    # Resize the visually first block (chart_b) via keyboard; BlockResize must resolve its
    # visual index (0) rather than its original DOM index (1).
    first_resize = _visual_nth(report.locator(".fd-report-resize button"), 0)
    first_resize.scroll_into_view_if_needed()
    first_resize.focus()
    page.keyboard.press("ArrowDown")
    wait_until(
        lambda: editor.report["blocks"][0].get("height") is not None,
        page,
        timeout=10000,
    )
    assert editor.report["blocks"][0]["node"] == "chart_b"
    assert editor.report["blocks"][0]["height"] > 320
    assert "height" not in editor.report["blocks"][1]

    # Resizing the visually second block (chart_a, DOM index 0) updates index 1.
    second_resize = _visual_nth(report.locator(".fd-report-resize button"), 1)
    second_resize.scroll_into_view_if_needed()
    second_resize.focus()
    page.keyboard.press("ArrowUp")
    wait_until(
        lambda: editor.report["blocks"][1].get("height") is not None,
        page,
        timeout=10000,
    )
    assert editor.report["blocks"][1]["node"] == "chart_a"
    assert editor.report["blocks"][1]["height"] < 320
    assert editor.report["blocks"][0]["height"] > 320

    assert errors == []
