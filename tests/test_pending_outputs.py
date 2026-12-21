"""A node is pending while its async outputs compute, and the dashboard can be awaited until it settles.

The re-run cases come from the Param #1241 regression: an async output
stopped re-running once a run of it had been superseded.
"""

import asyncio
import inspect
import threading
import time
from contextlib import contextmanager

import panel as pn
import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import register
from panel_flowdash.agent import DashboardOps
from panel_flowdash.agent.ops import OutputUnavailable
from panel_flowdash.agent.preview import node_health
from panel_flowdash.editor import FlowDash
from panel_flowdash.ui.status_bar import canvas_issues, select_on_canvas, updating_cards

LOG: list[tuple] = []


class Hold:
    """Keeps Slow and Query runs in flight until the test releases them.

    A test that needs a run still going when it acts must not rely on the
    run's delay, which a stalled event loop on a slow CI runner can outlast.
    A held Slow ignores its delay, so setting delay only makes it rerun.
    """

    def __init__(self):
        self._event = asyncio.Event()
        self._thread_event = threading.Event()

    async def wait(self):
        await self._event.wait()

    def wait_in_thread(self):
        self._thread_event.wait(10)

    def release(self):
        self._event.set()
        self._thread_event.set()


_HOLD: Hold | None = None


@contextmanager
def _holding():
    global _HOLD
    hold = _HOLD = Hold()
    try:
        yield hold
    finally:
        _HOLD = None
        hold.release()


class Number(Viewer):
    n = param.Integer(default=0)

    @param.output(param.Integer)
    @param.depends("n")
    def value(self):
        return self.n

    def __panel__(self):
        return pn.pane.Str(self.n)


class Slow(Viewer):
    n = param.Integer(default=0)
    delay = param.Number(default=0.05)

    @param.output(param.Integer)
    @param.depends("n", "delay")
    async def out(self):
        n = self.n
        LOG.append(("start", n))
        try:
            if _HOLD:
                await _HOLD.wait()
            else:
                await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            LOG.append(("cancelled", n))
            raise
        if n < 0:
            raise ValueError(f"negative {n}")
        LOG.append(("done", n))
        return n * 10

    def __panel__(self):
        return pn.pane.Str("slow")


@register(page=False, component=True, title="Configured query", config=["factor"])
class Query(Viewer):
    """A blocking query in a thread whose factor is config, the shape of a SQL node."""

    n = param.Integer(default=1)
    factor = param.Integer(default=1)

    @param.output(param.Integer)
    @param.depends("n", "factor")
    async def result(self):
        n, factor = self.n, self.factor
        hold = _HOLD
        LOG.append(("query", factor))

        def run():
            if hold:
                hold.wait_in_thread()
            else:
                time.sleep(0.15)
            return n * factor

        return await asyncio.to_thread(run)

    def __panel__(self):
        return pn.pane.Str("query")


class Sink(Viewer):
    n = param.Integer(default=0)

    @param.output(param.Integer)
    @param.depends("n")
    def echo(self):
        return self.n

    def __panel__(self):
        return pn.pane.Str(self.n)


class Ticker(Viewer):
    """An endless async generator output, like a live feed."""

    @param.output(param.Integer)
    async def tick(self):
        i = 0
        while True:
            yield i
            i += 1
            await asyncio.sleep(0.02)

    def __panel__(self):
        return pn.pane.Str("ticker")


COMPONENTS = {
    "T/number": Number,
    "T/slow": Slow,
    "T/query": Query,
    "T/sink": Sink,
    "T/ticker": Ticker,
}


@pytest.fixture(autouse=True)
def _clear_log():
    LOG.clear()


def _make(**kwargs):
    editor = FlowDash(COMPONENTS, include_builtin_components=False, notifications=False, **kwargs)
    editor.new_dashboard("Pending")
    return editor, DashboardOps(editor)


async def _until(condition, timeout=5):
    try:
        async with asyncio.timeout(timeout):
            while not condition():
                await asyncio.sleep(0.001)
    except TimeoutError:
        pytest.fail(
            f"Timed out after {timeout}s waiting for {inspect.getsource(condition).strip()}"
        )


@pytest.fixture
def chain():
    """src -> slow -> sink, settled."""
    editor, ops = _make()
    ops.add_node("T/number", name="src")
    ops.add_node("T/slow", name="slow")
    ops.add_node("T/sink", name="sink")
    ops.connect("src.value", "slow.n")
    ops.connect("slow.out", "sink.n")
    yield editor, ops
    editor.dispose()


def _state(editor, ops, name):
    return editor.graph.get_state(ops.instance_id(name))


def _health(editor, ops, name):
    return node_health(editor, ops.instance_id(name))


class TestPendingStatus:
    async def test_a_running_output_and_its_consumers_are_pending(self, chain):
        editor, ops = chain
        assert await ops.settled(2)

        ops.set_inputs("src", {"n": 2})

        assert _health(editor, ops, "src") == ("ok", None)
        assert _health(editor, ops, "slow") == ("pending", "Updating 'out'.")
        assert _health(editor, ops, "sink") == ("pending", "Waiting for 'slow' to finish.")
        report = ops.preview()
        assert report["status"] == "pending"
        assert report["nodes"]["sink"]["status"] == "pending"
        assert ops.pending() == {
            "slow": "Updating 'out'.",
            "sink": "Waiting for 'slow' to finish.",
        }

        assert await ops.settled(2)

        assert _health(editor, ops, "sink") == ("ok", None)
        assert ops.preview()["status"] == "ok"
        assert ops.pending() == {}

    async def test_node_output_refuses_a_stale_value_until_settled(self, chain):
        _editor, ops = chain
        assert await ops.settled(2)
        ops.set_inputs("src", {"n": 3})

        with pytest.raises(OutputUnavailable, match="still updating") as info:
            ops.node_output("sink.echo")
        assert info.value.status == "pending"

        assert await ops.settled(2)
        assert ops.node_output("sink.echo") == 30

    async def test_connecting_to_a_running_output_makes_the_target_pending_at_once(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        ops.add_node("T/sink", name="late")
        late = editor._pending.node(ops.instance_id("late"))
        ops.set_inputs("slow", {"delay": 0.3})
        assert late.message is None

        ops.connect("slow.out", "late.n")

        assert late.message == "Waiting for 'slow' to finish."
        ops.disconnect("slow.out", "late.n")
        assert late.message is None
        assert await ops.settled(2)

    async def test_downstream_scopes_the_wait_to_what_an_edit_reruns(self, chain):
        _editor, ops = chain
        assert await ops.settled(2)
        ops.add_node("T/slow", name="other")
        assert await ops.settled(2)
        with _holding() as hold:
            ops.set_inputs("other", {"delay": 0.06})

            assert await ops.settled(0.2, names=["src"], downstream=False)
            assert await ops.settled(0.2, names=["src"], downstream=True)
            assert ops.pending(["src"], downstream=True) == {}
            assert ops.pending(["other"], downstream=True) == {"other": "Updating 'out'."}
            hold.release()
            assert await ops.settled(2)

    async def test_settled_times_out_and_names_scope_the_wait(self, chain):
        _editor, ops = chain
        assert await ops.settled(2)
        with _holding() as hold:
            ops.set_inputs("slow", {"delay": 0.06})

            assert await ops.settled(5, names=["src"])
            assert not await ops.settled(0.05)
            assert set(ops.pending()) == {"slow", "sink"}
            hold.release()
            assert await ops.settled(2)

    async def test_sync_outputs_are_never_pending(self):
        editor, ops = _make()
        ops.add_node("T/number", name="src")
        ops.add_node("T/sink", name="sink")
        ops.connect("src.value", "sink.n")

        ops.set_inputs("src", {"n": 4})

        assert editor._pending.running() == {}
        assert _health(editor, ops, "sink") == ("ok", None)
        assert await ops.settled(0)
        assert ops.node_output("sink.echo") == 4
        editor.dispose()

    async def test_a_generator_output_settles_on_each_value(self):
        editor, ops = _make()
        ops.add_node("T/ticker", name="ticker")

        assert await ops.settled(2)
        assert _health(editor, ops, "ticker") == ("ok", None)
        editor.dispose()

    async def test_a_failed_run_ends_the_pending_state(self, chain):
        _editor, ops = chain
        assert await ops.settled(2)
        ops.set_inputs("src", {"n": -1})

        assert await ops.settled(2)

        report = ops.preview()["nodes"]
        assert report["slow"]["status"] == "failed"
        assert report["sink"]["status"] == "ok"
        assert ops.pending() == {}

    async def test_a_failure_reaches_downstream_with_propagate_failures(self):
        editor, ops = _make(propagate_failures=True)
        ops.add_node("T/number", name="src")
        ops.add_node("T/slow", name="slow")
        ops.add_node("T/sink", name="sink")
        ops.connect("src.value", "slow.n")
        ops.connect("slow.out", "sink.n")
        assert await ops.settled(2)

        ops.set_inputs("src", {"n": -1})
        assert _health(editor, ops, "sink")[0] == "pending"
        assert await ops.settled(2)

        status, message = _health(editor, ops, "sink")
        assert status == "failed" and "negative -1" in message
        with pytest.raises(OutputUnavailable) as info:
            ops.node_output("sink.echo")
        assert info.value.status == "failed"

        ops.set_inputs("src", {"n": 3})
        assert await ops.settled(2)
        assert ops.node_output("sink.echo") == 30
        editor.dispose()

    async def test_removing_a_running_node_ends_its_pending_state(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        ops.set_inputs("slow", {"delay": 5})
        assert ops.pending()

        ops.remove_node("slow")

        assert editor._pending.running() == {}
        assert await ops.settled(0.5)


class TestReruns:
    """Regressions for an async output that stopped re-running (Param #1241)."""

    async def test_each_input_change_reruns_the_output(self, chain):
        editor, ops = chain
        sink = _state(editor, ops, "sink")
        for n in (1, 2, 3, 4):
            ops.set_inputs("src", {"n": n})
            assert await ops.settled(2)
            assert sink.n == n * 10

    async def test_a_superseded_run_is_cancelled_and_later_changes_rerun(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        sink = _state(editor, ops, "sink")
        LOG.clear()

        with _holding() as hold:
            ops.set_inputs("src", {"n": 1})
            await _until(lambda: ("start", 1) in LOG)
            ops.set_inputs("src", {"n": 2})
            await _until(lambda: ("start", 2) in LOG)
            hold.release()
            assert await ops.settled(2)
        assert sink.n == 20
        assert ("cancelled", 1) in LOG and ("done", 1) not in LOG

        ops.set_inputs("src", {"n": 5})
        assert await ops.settled(2)
        assert sink.n == 50

    async def test_a_burst_of_changes_publishes_only_the_last(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        sink = _state(editor, ops, "sink")
        seen = []
        sink.param.watch(lambda event: seen.append(event.new), "n")
        LOG.clear()

        with _holding() as hold:
            for n in range(1, 11):
                ops.set_inputs("src", {"n": n})
                await asyncio.sleep(0.003)
            await _until(lambda: ("start", 10) in LOG)
            hold.release()
            assert await ops.settled(2)

        assert seen == [100]
        assert [entry for entry in LOG if entry[0] == "done"] == [("done", 10)]

        ops.set_inputs("src", {"n": 11})
        assert await ops.settled(2)
        assert sink.n == 110

    async def test_set_config_reruns_a_threaded_query_every_time(self):
        editor, ops = _make()
        ops.add_node("T/number", name="src")
        ops.add_node("T/query", name="q")
        ops.add_node("T/sink", name="sink")
        ops.set_inputs("src", {"n": 2})
        ops.connect("src.value", "q.n")
        ops.connect("q.result", "sink.n")
        sink = _state(editor, ops, "sink")
        assert await ops.settled(5)

        for factor in (3, 4, 5, 6):
            await ops.set_config_async("q", {"factor": factor})
            assert _health(editor, ops, "sink")[0] == "pending"
            assert await ops.settled(5)
            assert sink.n == 2 * factor

        seen = []
        sink.param.watch(lambda event: seen.append(event.new), "n")
        with _holding() as hold:
            await ops.set_config_async("q", {"factor": 7})
            await _until(lambda: ("query", 7) in LOG)
            await ops.set_config_async("q", {"factor": 8})
            await _until(lambda: ("query", 8) in LOG)
            hold.release()
            assert await ops.settled(5)
        assert seen == [16]

        await ops.set_config_async("q", {"factor": 9})
        assert await ops.settled(5)
        assert sink.n == 18
        editor.dispose()

    async def test_connecting_an_input_reruns_a_placed_async_node(self):
        editor, ops = _make()
        ops.add_node("T/number", name="src")
        ops.add_node("T/slow", name="slow")
        ops.set_inputs("src", {"n": 7})

        ops.connect("src.value", "slow.n")
        assert await ops.settled(2)

        assert ops.node_output("slow.out") == 70
        editor.dispose()


@pytest.fixture
def settle():
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.tools import _settle

    return _settle


class TestPreviewAndTools:
    async def test_previewing_yaml_waits_for_its_async_outputs(self, chain):
        _editor, ops = chain
        assert await ops.settled(2)
        text = ops.get_dashboard().replace("delay: 0.05", "delay: 0.1")

        report = await ops.preview_async(text)

        assert report["status"] == "ok"
        assert report["nodes"]["sink"]["outputs"]["echo"]["value"] == 0

    async def test_an_edit_reports_outputs_still_computing(self, chain, settle):
        _editor, ops = chain
        assert await ops.settled(2)
        ops.settle_timeout = 0.05
        with _holding() as hold:
            ops.set_inputs("slow", {"delay": 0.06})

            message = await settle(ops, "Updated.", "slow")

            assert message.startswith("Updated. Still computing after 0.05 seconds,")
            assert "'slow': Updating 'out'." in message
            assert "'sink': Waiting for 'slow' to finish." in message
            assert "'src'" not in message

            hold.release()
            ops.settle_timeout = 2
            assert await settle(ops, "Updated.") == "Updated."

    async def test_an_edit_does_not_wait_for_an_unrelated_node(self, chain, settle):
        _editor, ops = chain
        ops.add_node("T/sink", name="other")
        assert await ops.settled(2)
        ops.settle_timeout = 5
        with _holding() as hold:
            ops.set_inputs("slow", {"delay": 0.06})

            assert await settle(ops, "Updated.", "other") == "Updated."
            assert ops.pending() == {
                "slow": "Updating 'out'.",
                "sink": "Waiting for 'slow' to finish.",
            }
            hold.release()
            assert await ops.settled(5)


class TestPendingViews:
    async def test_the_card_and_inspector_show_a_pending_node(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        sink_id = ops.instance_id("sink")
        card = next(n["view"] for n in editor._flow.nodes if n["id"] == sink_id)
        select_on_canvas(editor._flow, node_id=sink_id)
        inspector = editor._inspector
        assert card.status == "ok" and inspector._node_status[0] == "ok"

        ops.set_inputs("slow", {"delay": 0.2})

        assert (card.status, card.status_detail) == ("pending", "Waiting for 'slow' to finish.")
        assert inspector._node_status == ("pending", "Waiting for 'slow' to finish.")
        assert canvas_issues(editor) == [] and updating_cards(editor) == 2
        assert editor._status_bar.issues_button.label == "Updating 2 components"
        assert await ops.settled(2)
        assert card.status == "ok" and inspector._node_status[0] == "ok"
        assert updating_cards(editor) == 0
        assert editor._status_bar.issues_button.label == "All outputs up to date"

    async def test_the_tile_shows_an_updating_chip(self, chain):
        editor, ops = chain
        assert await ops.settled(2)
        editor.editable = False
        index = [item["instance_id"] for item in editor._tile_items].index(ops.instance_id("sink"))
        tile = editor._tile_grid.objects[index]
        assert tile.status_color is None

        ops.set_inputs("slow", {"delay": 0.2})

        assert tile.status_color is not None and tile.status_label == "Updating"
        assert await ops.settled(2)
        assert tile.status_color is None
