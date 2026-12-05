"""UI tests of decisions and gates: a gate on the canvas, a per-row decision's columns and the review queue."""

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

import panel as pn
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("playwright")
pytest.importorskip("pydantic_ai")
expect = pytest.importorskip("playwright.sync_api").expect

from pydantic_ai.models.function import FunctionModel

from panel_flowdash import FlowDash, decisions, model_node, register
from panel_flowdash.ai import ModelEntry
from panel_flowdash.model_node import CONTEXT_KEY, ModelService
from tests.test_decisions import MODEL, Expensive, Genes, Provider

from .util import serve_component

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(
    page=False,
    component=True,
    title="Rows",
    requires=[{"key": "rows", "type": "DataFrame", "required": False, "blocking": False}],
)
class Rows(Viewer):
    """Shows a table."""

    rows = param.Parameter(default=None)

    def __panel__(self):
        return pn.widgets.Tabulator(self.param.rows, height=220, sizing_mode="stretch_width")


REASON = re.compile(r"^Skipped: Model_\w+ p = 0\.32 < 0\.70$")


def _run(coro):
    """Run *coro* outside the test thread, whose event loop Playwright holds."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    model_node._CACHE.clear()
    decisions._ROW_CACHE.clear()
    monkeypatch.setattr(model_node, "estimate_cost", lambda *_a: None)
    yield
    model_node._CACHE.clear()
    decisions._ROW_CACHE.clear()


def _editor(provider, **params):
    luna = ModelEntry("fn:luna", label="Luna", model=FunctionModel(lambda m, i: None))
    service = ModelService(
        entries={"fn:luna": luna}, default="fn:luna", user="me", decision_provider=provider
    )
    return FlowDash(
        {"Demo/genes": Genes, "Demo/expensive": Expensive, "Demo/rows": Rows},
        notifications=False,
        context={CONTEXT_KEY: service},
        **params,
    )


def _decide(editor, **config):
    source = editor.add_component("Demo/genes", position=(0, 0))
    node = editor.add_component(
        MODEL,
        config={"mode": "decide", "question": "Plausible target?", **config},
        position=(320, 0),
    )
    editor.connect(source, "rows", node, "data")
    return source, node


def _gate(editor, source, node):
    gate = editor.add_component("Models/Gate", position=(640, 0))
    editor.connect(node, "decision", gate, "decision")
    editor.connect(source, "rows", gate, "value")
    held = editor.add_component("Demo/expensive", position=(960, 0))
    editor.connect(gate, "result", held, "value")
    return gate, held


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_a_closed_gate_greys_what_it_holds_on_the_canvas(page, dark):
    import panel_material_ui as pmui

    editor = _editor(Provider(p=0.32), mode="wiring")
    source, node = _decide(editor)
    gate, held = _gate(editor, source, node)
    _run(editor._component_instances[node].regenerate())
    page.set_viewport_size({"width": 1440, "height": 900})
    serve_component(page, pmui.Page(main=[editor], dark_theme=dark))
    card = page.locator(f".react-flow__node[data-id='{held}']")
    badge = card.locator(".fd-skip-badge")
    expect(badge).to_have_text(REASON, timeout=15000)
    expect(card.locator(".fd-card.fd-skipped")).to_have_count(1)
    gate_card = page.locator(f".react-flow__node[data-id='{gate}']")
    expect(gate_card.locator(".fd-card.fd-skipped")).to_have_count(0)


def test_an_open_gate_lets_what_it_holds_run(page):
    editor = _editor(Provider(p=0.91), mode="wiring")
    source, node = _decide(editor)
    _gate_id, held = _gate(editor, source, node)
    _run(editor._component_instances[node].regenerate())
    serve_component(page, editor)
    card = page.locator(f".react-flow__node[data-id='{held}']")
    expect(card).to_be_visible(timeout=15000)
    expect(card.locator(".fd-skip-badge")).to_have_count(0)
    expect(card.locator(".fd-card.fd-skipped")).to_have_count(0)


def test_a_skipped_tile_shows_the_gates_reason(page):
    editor = _editor(Provider(p=0.32), editable=False)
    source, node = _decide(editor)
    _gate_id, _held = _gate(editor, source, node)
    _run(editor._component_instances[node].regenerate())
    serve_component(page, editor)
    expect(page.locator(".flowdash-tile-skipped")).to_have_count(1, timeout=15000)
    expect(page.get_by_text(REASON).first).to_be_visible()


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_a_per_row_decision_adds_its_columns(page, dark):
    import panel_material_ui as pmui

    editor = _editor(Provider(), editable=False)
    _source, node = _decide(editor, per_row=True)
    table = editor.add_component("Demo/rows", position=(640, 0))
    editor.connect(node, "table", table, "rows")
    serve_component(page, pmui.Page(main=[editor], dark_theme=dark))
    tile = page.locator(".fd-model-node")
    run = tile.get_by_role("button", name="Decide 4 rows")
    expect(run).to_be_visible(timeout=15000)
    run.click()
    expect(tile.get_by_text("Added by")).to_be_visible()
    expect(tile.get_by_text("Probabilities are the model's own estimate")).to_have_count(0)
    for column in ("choice", "p_yes", "p_no", "confidence"):
        expect(page.locator(f".tabulator-col[tabulator-field='{column}']")).to_be_visible()


def test_the_review_queue_approves_a_row(page):
    editor = _editor(Provider(), editable=True)
    _source, node = _decide(editor, per_row=True)
    _run(editor._component_instances[node].regenerate())
    gate = editor.add_component("Models/Row gate", position=(640, 0))
    editor.connect(node, "table", gate, "table")
    editor.mode = "dashboard"
    serve_component(page, editor)
    queue = page.locator(".fd-review")
    expect(queue.get_by_text("Needs review: 1 row")).to_be_visible(timeout=15000)
    expect(page.get_by_text("2 passed · 1 need review · 1 rejected")).to_be_visible()
    queue.get_by_role("button", name="Approve").click()
    expect(page.get_by_text("3 passed · 0 need review · 1 rejected")).to_be_visible()
    expect(queue).to_have_count(0)
    assert next(iter(editor._component_instances[gate].reviews.values()))["verdict"] == "pass"
