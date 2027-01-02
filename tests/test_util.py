"""Tests for the session-scoped page dialog helpers in ``panel_flowdash.util``."""

import asyncio
import contextvars
import logging
import threading
import weakref

import panel as pn
import param
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc
from panel.tests.util import async_wait_until

from panel_flowdash import FlowDash, MemoryAssetStore
from panel_flowdash.app import FlowDashApp
from panel_flowdash.component_spec import InputPort
from panel_flowdash.util import (
    ResultCache,
    _confirmations,
    _dialogs,
    call_locked,
    close_dialog,
    confirm,
    gate_view,
    open_dialog,
    page_dialog,
    run_locked,
)
from tests._helpers.collect import collect_garbage
from tests._helpers.fakes import FakeLocation as _Location

from ._docs import LockedDoc


@pytest.fixture
def doc():
    """A document standing in for a served session."""
    document = Document()
    with set_curdoc(document):
        yield document


def _open_watchers(dialog):
    return len(dialog.param.watchers.get("open", {}).get("value", []))


def _button(dialog, label):
    return next(b for b in dialog.select(pn.ui.Button) if b.label == label)


def _click(button):
    button.clicks += 1


class TestPageDialog:
    def test_same_dialog_within_a_session(self, doc):
        assert page_dialog() is page_dialog()
        assert isinstance(page_dialog(), pn.ui.Dialog)

    def test_separate_sessions_get_separate_dialogs(self, doc):
        first = page_dialog()
        with set_curdoc(Document()):
            second = page_dialog()
        assert first is not second
        assert first is page_dialog()

    def test_dialog_starts_closed(self, doc):
        assert page_dialog().open is False

    def test_no_dialog_outside_a_session(self):
        assert page_dialog() is None

    def test_released_when_the_session_is_destroyed(self, doc):
        page_dialog()
        assert doc in _dialogs
        for callback in list(doc.session_destroyed_callbacks):
            callback(None)
        assert doc not in _dialogs

    def test_released_with_an_abandoned_document(self):
        """A document that never reaches ``on_session_destroyed`` is not kept alive."""
        document = Document()
        with set_curdoc(document):
            page_dialog()
        ref = weakref.ref(document)
        del document
        collect_garbage()
        assert ref() is None


def _content(dialog):
    """The objects shown in the page dialog, without its focus helper."""
    from panel_flowdash.ui.dialogs import DialogFocus

    objects = [obj for obj in dialog.objects if not isinstance(obj, DialogFocus)]
    return [child for column in objects for child in column.objects]


class TestOpenDialog:
    def test_shows_title_and_content(self, doc):
        content = pn.pane.Markdown("body")
        open_dialog("Details", content)

        dialog = page_dialog()
        assert dialog.open is True
        assert dialog.title == "Details"
        assert _content(dialog) == [content]

    def test_replaces_title_and_content_of_an_open_dialog(self, doc):
        open_dialog("First", pn.pane.Markdown("one"))
        second = pn.pane.Markdown("two")
        open_dialog("Second", second)

        dialog = page_dialog()
        assert dialog.open is True
        assert dialog.title == "Second"
        assert _content(dialog) == [second]

    def test_is_dismissible_by_the_user(self, doc):
        open_dialog("Details", "body")
        assert page_dialog().close_on_click is True
        assert page_dialog().show_close_button is True

    def test_width(self, doc):
        open_dialog("Details", "body", width="lg")
        assert page_dialog().width_option == "lg"

    def test_close(self, doc):
        open_dialog("Details", "body")
        close_dialog()
        assert page_dialog().open is False

    def test_close_without_a_dialog_does_nothing(self, doc):
        close_dialog()
        assert doc not in _dialogs

    def test_outside_a_session_warns_and_does_nothing(self, caplog):
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            open_dialog("Details", "body")
        assert "outside a served session" in caplog.text
        close_dialog()


class TestConfirm:
    def test_opening_does_not_run_anything(self, doc):
        calls = []
        confirm("Save?", "diff", on_confirm=calls.append, on_cancel=calls.append)

        dialog = page_dialog()
        assert dialog.open is True
        assert dialog.title == "Save?"
        assert calls == []

    def test_is_not_dismissed_by_a_click_outside(self, doc):
        confirm("Save?", on_confirm=lambda _event: None)
        dialog = page_dialog()
        assert dialog.close_on_click is False
        assert dialog.show_close_button is True
        assert dialog.close_on_escape is True

    def test_escape_counts_as_cancel(self, doc):
        seen = []
        confirm("Save?", on_confirm=lambda _event: seen.append("confirm"), on_cancel=seen.append)
        page_dialog().open = False
        assert len(seen) == 1 and seen[0] != "confirm"

    def test_destructive_confirmation_is_red(self, doc):
        confirm(
            "Delete?", on_confirm=lambda _event: None, confirm_label="Delete", destructive=True
        )
        assert _button(page_dialog(), "Delete").color == "error"

    def test_a_later_dialog_is_dismissible_with_escape_again(self, doc):
        confirm("Save?", on_confirm=lambda _event: None)
        open_dialog("Details", "body")
        dialog = page_dialog()
        assert dialog.close_on_click is True
        assert dialog.close_on_escape is True
        assert dialog.actions == []

    def test_closing_without_an_answer_counts_as_cancel(self, doc):
        seen = []
        confirm("Save?", on_confirm=lambda _event: seen.append("confirm"), on_cancel=seen.append)

        close_dialog()

        assert len(seen) == 1
        assert (seen[0].name, seen[0].new) == ("open", False)

    def test_closing_after_an_answer_does_not_cancel(self, doc):
        seen = []
        confirm("Save?", on_confirm=lambda _event: seen.append("confirm"), on_cancel=seen.append)
        dialog = page_dialog()

        _click(_button(dialog, "Confirm"))
        dialog.open = True
        close_dialog()

        assert seen == ["confirm"]

    def test_content_is_optional(self, doc):
        confirm("Save?", on_confirm=lambda _event: None)
        assert _content(page_dialog()) == []
        assert [b.label for b in page_dialog().actions] == ["Cancel", "Confirm"]

    def test_custom_labels(self, doc):
        confirm("Save?", on_confirm=lambda _event: None, confirm_label="Save", cancel_label="Back")
        assert {b.label for b in page_dialog().select(pn.ui.Button)} == {"Save", "Back"}

    def test_confirm_closes_before_calling_the_handler(self, doc):
        seen = []
        dialog = page_dialog()
        confirm("Save?", on_confirm=lambda event: seen.append((dialog.open, event)))

        _click(_button(dialog, "Confirm"))

        assert len(seen) == 1
        assert seen[0][0] is False
        assert seen[0][1].name == "clicks"

    def test_cancel_closes_and_calls_on_cancel(self, doc):
        seen = []
        dialog = page_dialog()
        confirm(
            "Save?",
            on_confirm=lambda _event: seen.append("confirm"),
            on_cancel=lambda _event: seen.append(("cancel", dialog.open)),
        )

        _click(_button(dialog, "Cancel"))

        assert seen == [("cancel", False)]

    def test_cancel_without_a_handler_just_closes(self, doc):
        seen = []
        confirm("Save?", on_confirm=seen.append)
        dialog = page_dialog()

        _click(_button(dialog, "Cancel"))

        assert dialog.open is False
        assert seen == []

    def test_a_double_click_runs_the_handler_once(self, doc):
        seen = []
        confirm("Save?", on_confirm=seen.append)
        button = _button(page_dialog(), "Confirm")

        _click(button)
        _click(button)

        assert len(seen) == 1

    def test_answering_once_disarms_the_other_button(self, doc):
        seen = []
        confirm("Save?", on_confirm=lambda _event: seen.append("confirm"), on_cancel=seen.append)
        dialog = page_dialog()
        confirm_button, cancel_button = _button(dialog, "Confirm"), _button(dialog, "Cancel")

        _click(confirm_button)
        _click(cancel_button)

        assert seen == ["confirm"]

    def test_concurrent_clicks_run_one_handler(self, doc):
        """Under threaded Panel a second click may be dispatched while the first is handled."""
        seen = []
        confirm("Save?", on_confirm=seen.append)
        dialog = page_dialog()
        button = _button(dialog, "Confirm")
        other = threading.Thread(target=_click, args=(button,))

        def click_again_while_closing(event):
            if other.ident is None:
                other.start()
                other.join()

        dialog.param.watch(click_again_while_closing, "open")
        _click(button)

        assert len(seen) == 1

    def test_replacing_an_open_confirmation_cancels_it(self, doc):
        seen = []
        confirm("Save?", on_confirm=seen.append, on_cancel=seen.append)
        open_dialog("Details", "body")

        dialog = page_dialog()
        assert seen == [None]
        assert (dialog.title, dialog.open) == ("Details", True)
        close_dialog()
        assert seen == [None]

    def test_a_replaced_confirmation_cannot_cancel_its_successor(self, doc):
        seen = []
        confirm("Save?", on_confirm=seen.append, on_cancel=lambda _event: seen.append("first"))
        confirm("Apply?", on_confirm=seen.append, on_cancel=lambda _event: seen.append("second"))
        assert seen == ["first"]
        assert page_dialog().open is True

        close_dialog()

        assert seen == ["first", "second"]

    def test_a_replaced_confirmation_ignores_its_buttons(self, doc):
        seen = []
        confirm("Save?", on_confirm=lambda _event: seen.append("confirm"), on_cancel=seen.append)
        old = _button(page_dialog(), "Confirm")
        open_dialog("Details", "body")

        _click(old)

        assert seen == [None]
        assert page_dialog().open is True

    async def test_a_replaced_confirmation_schedules_a_coroutine_cancel(self, doc):
        seen = []
        dialog = page_dialog()

        async def on_cancel(event):
            seen.append((event, dialog.title, dialog.open))

        confirm("Save?", on_confirm=lambda _event: None, on_cancel=on_cancel)
        open_dialog("Details", "body")
        await async_wait_until(lambda: bool(seen))

        assert seen == [(None, "Details", True)]
        assert dialog.open is True

    async def test_a_waiting_apply_is_answered_when_replaced(self, doc):
        """Code awaiting the answer, as the history's "Apply version N?" does, does not hang."""
        answer = asyncio.get_running_loop().create_future()
        confirm(
            "Apply version 1?",
            on_confirm=lambda _event: answer.set_result(True),
            on_cancel=lambda _event: answer.set_result(False),
        )
        open_dialog("Details", "body")

        assert await asyncio.wait_for(answer, 1) is False

    @pytest.mark.parametrize("replace", ["open_dialog", "confirm"])
    def test_a_failing_cancel_does_not_stop_the_replacement(self, doc, caplog, replace):
        def on_cancel(event):
            raise AttributeError("'NoneType' object has no attribute 'new'")

        confirm("Save?", on_confirm=lambda _event: None, on_cancel=on_cancel)
        with caplog.at_level(logging.ERROR, logger="panel_flowdash"):
            if replace == "open_dialog":
                open_dialog("Details", "body")
            else:
                confirm("Apply?", on_confirm=lambda _event: None)

        dialog = page_dialog()
        assert (dialog.title, dialog.open) == (
            "Details" if replace == "open_dialog" else "Apply?",
            True,
        )
        assert "on_cancel of the replaced confirmation 'Save?' failed" in caplog.text

    @pytest.mark.parametrize("replace", ["open_dialog", "confirm"])
    def test_a_cancel_that_asks_again_leaves_one_live_confirmation(self, doc, replace):
        seen = []
        dialog = page_dialog()
        baseline = _open_watchers(dialog)

        def ask_again(_event):
            confirm("Discard?", on_confirm=seen.append, on_cancel=lambda _e: seen.append("inner"))

        confirm("Save?", on_confirm=seen.append, on_cancel=ask_again)
        if replace == "open_dialog":
            open_dialog("Details", "body")
        else:
            confirm("Apply?", on_confirm=seen.append, on_cancel=lambda _e: seen.append("outer"))

        assert (dialog.title, dialog.open) == ("Discard?", True)
        assert seen == ([] if replace == "open_dialog" else ["outer"])
        assert dialog in _confirmations
        assert _open_watchers(dialog) == baseline + 1

        close_dialog()

        assert seen[-1] == "inner"
        assert dialog not in _confirmations
        assert _open_watchers(dialog) == baseline

    async def test_a_coroutine_cancel_does_not_close_a_dialog_opened_in_the_same_tick(self, doc):
        seen = []
        dialog = page_dialog()

        async def on_cancel(event):
            seen.append(event)

        confirm("Save?", on_confirm=lambda _event: None, on_cancel=on_cancel)
        close_dialog()
        open_dialog("Details", "body")
        await async_wait_until(lambda: bool(seen))
        await asyncio.sleep(0.05)

        assert len(seen) == 1
        assert (dialog.title, dialog.open) == ("Details", True)

    async def test_a_coroutine_cancel_does_not_close_a_confirmation_opened_in_the_same_tick(
        self, doc
    ):
        seen = []
        dialog = page_dialog()

        async def on_cancel(event):
            seen.append("first")

        confirm("Save?", on_confirm=lambda _event: None, on_cancel=on_cancel)
        close_dialog()
        confirm("Apply?", on_confirm=seen.append, on_cancel=lambda _event: seen.append("second"))
        await async_wait_until(lambda: bool(seen))
        await asyncio.sleep(0.05)

        assert seen == ["first"]
        assert (dialog.title, dialog.open) == ("Apply?", True)
        close_dialog()
        assert seen == ["first", "second"]

    def test_a_handler_may_open_the_next_dialog(self, doc):
        confirm("Save?", on_confirm=lambda _event: open_dialog("Saved", "done"))

        _click(_button(page_dialog(), "Confirm"))

        assert page_dialog().open is True
        assert page_dialog().title == "Saved"

    async def test_coroutine_handlers_are_scheduled(self, doc):
        seen = []
        dialog = page_dialog()

        async def on_confirm(event):
            await asyncio.sleep(0)
            seen.append(("confirm", dialog.open))

        async def on_cancel(event):
            seen.append(("cancel", dialog.open))

        confirm("Save?", on_confirm=on_confirm, on_cancel=on_cancel)
        _click(_button(dialog, "Confirm"))
        await async_wait_until(lambda: bool(seen))
        assert seen == [("confirm", False)]

        confirm("Save?", on_confirm=on_confirm, on_cancel=on_cancel)
        _click(_button(dialog, "Cancel"))
        await async_wait_until(lambda: len(seen) == 2)
        assert seen[1] == ("cancel", False)

        confirm("Save?", on_confirm=on_confirm, on_cancel=on_cancel)
        close_dialog()
        await async_wait_until(lambda: len(seen) == 3)
        assert seen[2] == ("cancel", False)

    def test_outside_a_session_warns_and_runs_no_handler(self, caplog):
        calls = []
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            confirm("Save?", on_confirm=calls.append, on_cancel=calls.append)
        assert "outside a served session" in caplog.text
        assert calls == []


class TestLayout:
    def test_editor_lays_out_the_session_dialog(self, doc):
        editor = FlowDash({}, notifications=False)
        assert editor._dialogs.objects.count(page_dialog()) == 1
        assert editor._dialogs in editor._view.objects

    def test_editor_keeps_the_dialog_across_mode_and_surface_changes(self, doc):
        editor = FlowDash({}, notifications=False)
        for surface in ("canvas", "explore", "report"):
            editor.surface = surface
            assert editor._dialogs.objects.count(page_dialog()) == 1
        editor.surface = "canvas"
        editor.mode = "dashboard"
        assert editor._dialogs.objects.count(page_dialog()) == 1
        editor.editable = False
        assert editor._dialogs.objects.count(page_dialog()) == 1

    def test_editor_can_leave_the_dialog_to_the_embedder(self, doc):
        editor = FlowDash({}, notifications=False, include_page_dialog=False)
        assert page_dialog() not in editor._dialogs.objects

        editor.include_page_dialog = True
        assert editor._dialogs.objects.count(page_dialog()) == 1

    def test_editable_editor_mounts_its_edit_panels(self):
        editor = FlowDash({}, notifications=False)
        assert any(o is pn.panel(editor._status_bar) for o in editor._view)
        assert pn.panel(editor._inspector) in editor._canvas_row
        assert editor._side_panel in editor._editor_row

    def test_editor_outside_a_session_has_no_page_dialog(self):
        editor = FlowDash({}, notifications=False)
        assert [o for o in editor._dialogs.objects if isinstance(o, pn.ui.Dialog)] == []
        expected = [
            editor._clear_dialog,
            editor._import_dialog,
            editor._settings_dialog,
            editor._transform_offer.dialog,
            editor._move_dialog.dialog,
        ]
        dialogs = [o for o in editor._dialogs.objects if isinstance(o, pn.ui.Dialog)]
        assert dialogs == expected

    def test_editor_constructed_before_a_session_mounts_page_dialog_when_rendered(self):
        editor = FlowDash({}, notifications=False)
        assert [o for o in editor._dialogs.objects if isinstance(o, pn.ui.Dialog)] == []

        doc = Document()
        token = pn.state._curdoc.set(doc)
        try:
            editor.__panel__()
            assert editor._dialogs.objects.count(page_dialog()) == 1
        finally:
            pn.state._curdoc.reset(token)

    @pytest.mark.parametrize("pathname", ["/", "/asset/{asset_id}", "/nowhere"])
    async def test_app_lays_out_the_dialog_once_on_every_route(
        self, doc, tmp_path, monkeypatch, pathname
    ):
        store = MemoryAssetStore()
        app = FlowDashApp(project_dir=tmp_path, store=store)
        dashboard = store.create_asset(app._user_id, "Dash")
        monkeypatch.setattr(pn.state, "_location", _Location())
        pn.state._location.pathname = pathname.format(asset_id=dashboard.asset_id)
        await app._load_page_layout()

        dialog = page_dialog()
        assert app._page.main.count(dialog) == 1
        assert dialog not in app._editor._dialogs.objects
        assert dialog not in app._page.header

    async def test_app_with_an_editor_class_lays_out_the_dialog_once(
        self, doc, tmp_path, monkeypatch
    ):
        class CustomFlowDash(FlowDash):
            include_page_dialog = param.Boolean(default=True)

        app = FlowDashApp(
            project_dir=tmp_path, store=MemoryAssetStore(), editor_class=CustomFlowDash
        )
        monkeypatch.setattr(pn.state, "_location", _Location())
        await app._load_page_layout()

        assert app._editor.include_page_dialog is False
        assert app._page.main.count(page_dialog()) == 1
        assert page_dialog() not in app._editor._dialogs.objects

    async def test_app_navigation_closes_the_dialog(self, doc, tmp_path, monkeypatch):
        app = FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore())
        confirm("Leave?", on_confirm=lambda _event: None)
        monkeypatch.setattr(pn.state, "_location", _Location())
        pn.state._location.pathname = "/nowhere"
        await app._load_page_layout()

        assert page_dialog().open is False


async def test_run_locked_runs_each_step_under_the_lock_and_each_wait_outside_it():
    doc = LockedDoc()
    seen = []

    async def work():
        seen.append(("first", doc.locked, pn.state.curdoc is doc))
        await asyncio.to_thread(lambda: seen.append("on a worker thread"))
        seen.append(("second", doc.locked, pn.state.curdoc is doc))
        await asyncio.sleep(0)
        seen.append(("third", doc.locked, pn.state.curdoc is doc))
        return 42

    assert await run_locked(doc, work()) == 42
    assert seen == [
        ("first", True, True),
        "on a worker thread",
        ("second", True, True),
        ("third", True, True),
    ]
    assert not doc.session_destroyed_callbacks


async def test_run_locked_raises_what_the_awaitable_raises_and_hands_errors_of_its_waits_back():
    doc = LockedDoc()

    async def failing_wait():
        raise ValueError("the store is gone")

    async def work():
        try:
            await asyncio.ensure_future(failing_wait())
        except ValueError as exc:
            assert doc.locked
            raise PermissionError("not yours") from exc

    with pytest.raises(PermissionError, match="not yours"):
        await run_locked(doc, work())
    assert not doc.session_destroyed_callbacks


async def test_run_locked_finishes_unlocked_once_the_session_ends():
    doc = LockedDoc()
    gate = asyncio.Event()
    seen = []

    async def work():
        seen.append(doc.locked)
        await gate.wait()
        seen.append(doc.locked)
        return "done"

    task = asyncio.ensure_future(run_locked(doc, work()))
    await async_wait_until(lambda: seen == [True])
    doc.end()
    gate.set()
    assert await asyncio.wait_for(task, 5) == "done"
    assert seen == [True, False]


async def test_cancelling_run_locked_cancels_the_awaitable_where_it_waits():
    doc = LockedDoc()
    seen = []

    async def work():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            seen.append(doc.locked)
            raise

    task = asyncio.ensure_future(run_locked(doc, work()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == [True]


async def test_run_locked_outside_a_session_just_awaits():
    async def work():
        await asyncio.sleep(0)
        return pn.state.curdoc

    assert await run_locked(None, work()) is None


async def test_call_locked_calls_on_the_next_tick_under_the_lock_or_at_once_outside_a_session():
    doc = LockedDoc()
    seen = []
    call_locked(doc, lambda: seen.append((doc.locked, pn.state.curdoc is doc)))
    assert seen == []
    await async_wait_until(lambda: seen == [(True, True)])

    call_locked(None, lambda: seen.append("now"))
    assert seen[-1] == "now"


async def test_call_locked_and_run_locked_steps_hold_the_document():
    # Panel sends each change of a next tick callback in a message of its own
    # unless the document is held, so the browser would draw the steps between.
    doc = LockedDoc()
    seen = []
    call_locked(doc, lambda: seen.append(bool(doc.callbacks.hold_value)))
    await async_wait_until(lambda: seen == [True])

    async def work():
        seen.append(bool(doc.callbacks.hold_value))
        await asyncio.sleep(0)
        seen.append(bool(doc.callbacks.hold_value))

    await run_locked(doc, work())
    assert seen == [True, True, True]
    assert not doc.callbacks.hold_value


_VAR = contextvars.ContextVar("_VAR", default=None)


async def test_run_locked_keeps_a_context_variable_set_across_its_waits():
    doc = LockedDoc()
    seen = []

    async def work():
        token = _VAR.set("set before the wait")
        await asyncio.sleep(0.01)
        seen.append(_VAR.get())
        _VAR.reset(token)
        token = _VAR.set("set in a locked step")
        doc.end()
        await asyncio.sleep(0)
        seen.append(_VAR.get())
        _VAR.reset(token)
        return _VAR.get()

    assert await run_locked(doc, work()) is None
    assert seen == ["set before the wait", "set in a locked step"]
    assert _VAR.get() is None


@pytest.fixture
async def served_session():
    contexts = []

    def app():
        contexts.append(pn.state.curdoc.session_context)
        return pn.pane.Markdown("x")

    server = pn.serve({"app": app}, port=0, address="127.0.0.1", show=False, start=False)
    server.start()
    from tornado.httpclient import AsyncHTTPClient

    port = server.port
    response = await AsyncHTTPClient().fetch(f"http://127.0.0.1:{port}/app")
    assert response.code == 200
    await async_wait_until(lambda: bool(contexts) and contexts[0]._session is not None)
    yield contexts[0]._session
    server.stop()


async def test_run_locked_holds_a_real_sessions_lock_in_each_step(served_session):
    session = served_session
    doc = session.document
    seen = []

    def state():
        return (session._lock.locked(), pn.state._document_lock_held, pn.state.curdoc is doc)

    async def work():
        seen.append(state())
        # Another locked callback runs during the wait, which it could not if
        # the wait held the lock (the session's own work may take it too).
        other = asyncio.Event()

        async def run_other():
            seen.append("other")
            other.set()

        doc.add_next_tick_callback(run_other)
        await asyncio.to_thread(lambda: None)
        await other.wait()
        seen.append(state())
        return "added"

    assert await asyncio.wait_for(run_locked(doc, work()), 10) == "added"
    assert seen == [(True, True, True), "other", (True, True, True)]


async def test_run_locked_finishes_when_a_real_session_is_destroyed_mid_wait(served_session):
    session = served_session
    doc = session.document
    gate = asyncio.Event()
    seen = []

    async def work():
        seen.append(pn.state._document_lock_held)
        await gate.wait()
        seen.append(pn.state._document_lock_held)
        return "done"

    task = asyncio.ensure_future(run_locked(doc, work()))
    await async_wait_until(lambda: seen == [True])
    session.destroy()
    gate.set()
    assert await asyncio.wait_for(task, 10) == "done"
    assert seen == [True, False]


def test_a_gated_view_waits_on_the_source_of_its_missing_input_when_labels_repeat():
    class Inputs(param.Parameterized):
        primary = param.Parameter()
        secondary = param.Parameter(default="literal")

    state = Inputs()
    ports = [InputPort("primary", label="Data"), InputPort("secondary", label="Data")]
    sources = {"primary": ["query_a"], "secondary": []}
    gated, _ = gate_view(pn.pane.Markdown("view"), state, ports, sources=sources.__getitem__)
    placeholder, body = gated
    assert placeholder.headline.object == "Waiting for Data"
    assert placeholder.hint.object == "It appears once query_a has a value."
    assert not body.visible

    state.primary = "rows"

    assert body.visible and not placeholder.visible


def test_a_result_cache_keeps_the_most_recently_used_results():
    cache = ResultCache(2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1
    cache.put("c", 3)
    assert (cache.get("a"), cache.get("b"), cache.get("c"), len(cache)) == (1, None, 3, 2)
    cache.put(None, 4)
    assert cache.get(None) is None and len(cache) == 2
    cache.clear()
    assert not cache
