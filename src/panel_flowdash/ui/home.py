"""Home with ``FlowDashApp(home="explore")``: an Ask | Browse switch over the Ask landing and the launcher.

Ask is a centred composer with the Explore view's model picker, the
project's data as chips, suggested questions and the person's recent chats.
Asking makes a chat and continues on its Explore view, see
:meth:`FlowDashApp._ask_from_home`. Browse is the launcher. The person's
last choice is remembered in the usage ledger, so it is the one they land on.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import typing as t
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import panel as pn
import panel_material_ui as pmui
import param
from panel.io.state import set_curdoc
from panel.viewable import Viewer

from panel_flowdash.home import (
    HOME_ASK,
    HOME_BROWSE,
    DataAction,
    DataChip,
    read_chips,
    read_questions,
    resolve,
)
from panel_flowdash.ui.chats import own_chats
from panel_flowdash.ui.launcher import relative_time

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

#: How many recent chats the Ask landing lists.
RECENT_CHATS = 5

#: Seconds the suggested questions hook may take before the landing stops waiting.
SUGGEST_TIMEOUT = 15

#: What a failed call to the suggested questions hook delivers, so the last questions stay.
_FAILED = object()

#: Threads a plain suggested questions hook runs on. A hook that hangs keeps its thread
#: after the landing stops waiting, so it gets its own pool rather than the loop's
#: default executor, which Tornado's resolver and other server work share.
SUGGEST_THREADS = 4

_suggest_pool: ThreadPoolExecutor | None = None


def _suggest_executor() -> ThreadPoolExecutor:
    global _suggest_pool
    if _suggest_pool is None:
        _suggest_pool = ThreadPoolExecutor(
            max_workers=SUGGEST_THREADS, thread_name_prefix="flowdash-suggest"
        )
    return _suggest_pool


_SWITCH_OPTIONS = {"Ask": HOME_ASK, "Browse": HOME_BROWSE}

# The composer's footer, as in panel-agents' chat: the model picker below the text.
_FOOTER_CSS = """
textarea:has(~ div) { padding-bottom: 12px !important; }
textarea ~ div { align-items: flex-end !important; }
div:has(> textarea) { min-width: 0; }
"""


def _is_async(hook) -> bool:
    return inspect.iscoroutinefunction(hook) or inspect.iscoroutinefunction(
        getattr(hook, "__call__", None)  # noqa: B004
    )


class AskLanding(Viewer):
    """The Ask landing: a composer, the data chips, suggested questions and recent chats."""

    selected = param.List(default=[], item_type=str, doc="The ids of the data chips picked.")

    suggestions = param.List(default=[], item_type=str, doc="The questions suggested now.")

    def __init__(self, app: FlowDashApp, **params):
        super().__init__(**params)
        self._app = app
        self._chips: list[DataChip] = []
        self._chip_widgets: dict[str, pmui.Chip] = {}
        self._fetching: set[asyncio.Task] = set()
        # Counts the calls to the suggestions hook, so only the newest call's answer is shown.
        self._generation = 0
        # The session the landing was built in: widget callbacks may run on a
        # thread where pn.state.curdoc is not set.
        self._doc = pn.state.curdoc
        # Set once a chat is started, until the landing is shown again, so a second
        # click or Enter before the page changes does not start a second chat.
        self._asked = False
        feed = app._editor.explore_feed
        self._runner = feed.runner
        models, model_id, remember = feed.model_options()
        self.picker = None
        footer: list = []
        if self._runner is not None and models:
            from panel_agents.components.model_picker import ModelPicker

            actions = {"actions": feed.model_actions} if "actions" in ModelPicker.param else {}
            self.picker = ModelPicker(
                models=models, value=model_id, runner=self._runner, remember=remember, **actions
            )
            self.picker.__panel__().margin = (0, 0, 6, 0)
            if self.picker.choices:
                footer.append(self.picker.__panel__())
        self.composer = pmui.ChatAreaInput(
            placeholder="Ask a question about your data…",
            enable_upload=False,
            footer_objects=footer,
            disabled=self._runner is None,
            sizing_mode="stretch_width",
            stylesheets=[_FOOTER_CSS],
            css_classes=["flowdash-home-composer"],
        )
        self.composer.param.watch(self._on_enter, "enter_pressed")
        self._no_model = pmui.Typography(
            "Asking needs a model. An admin can set one up under Admin.",
            variant="body2",
            sx={"color": "text.secondary"},
            visible=self._runner is None,
            margin=(4, 0),
        )
        self._chip_row = pn.FlexBox(
            gap="8px", margin=(12, 0, 0, 0), css_classes=["flowdash-home-chips"]
        )
        self._suggestion_list = pn.FlexBox(
            gap="8px",
            margin=(16, 0, 0, 0),
            visible=False,
            css_classes=["flowdash-home-suggestions"],
        )
        self._suggesting_note = pmui.Typography(
            "Finding questions to suggest…",
            variant="caption",
            sx={"color": "text.secondary"},
            visible=False,
            margin=(16, 0, 0, 0),
            css_classes=["flowdash-home-suggestions-loading"],
        )
        self._recent = pmui.MenuList(
            items=[],
            dense=True,
            highlight=False,
            sizing_mode="stretch_width",
            css_classes=["flowdash-home-chats"],
            on_click=self._on_open_chat,
        )
        self._recent_title = pmui.Typography(
            "Recent chats",
            variant="overline",
            sx={"color": "text.secondary"},
            margin=(24, 0, 0, 0),
        )
        self._layout = pn.Column(
            pmui.Typography(
                "What do you want to know about your data?",
                variant="h5",
                margin=(32, 0, 16, 0),
                sx={"textAlign": "center", "fontWeight": 400},
                sizing_mode="stretch_width",
            ),
            self.composer,
            self._no_model,
            self._chip_row,
            self._suggesting_note,
            self._suggestion_list,
            self._recent_title,
            self._recent,
            sizing_mode="stretch_width",
            max_width=760,
            margin=0,
            css_classes=["flowdash-home-ask"],
        )
        self._centred = pn.FlexBox(
            self._layout,
            justify_content="center",
            sizing_mode="stretch_width",
            margin=(0, 16),
        )
        self.load_chips()
        self.refresh_chats()
        self._suggest()

    def __panel__(self):  # noqa: D105
        return self._centred

    @property
    def chips(self) -> list[DataChip]:
        """The data chips offered, in order."""
        return list(self._chips)

    @property
    def picked(self) -> list[DataChip]:
        """The data chips picked, in the order offered."""
        return [chip for chip in self._chips if chip.id in self.selected]

    def load_chips(self):
        """Ask the app's `data_chips` hook for the chips again."""
        hook = self._app.data_chips
        found = None
        if hook is not None:
            try:
                found = hook(self._app._identity)
            except Exception:
                logger.exception("The data chips hook failed")
        self._chips = read_chips(found)
        known = {chip.id for chip in self._chips}
        self.selected = [cid for cid in self.selected if cid in known]
        self._chip_widgets = {chip.id: self._chip(chip) for chip in self._chips}
        # Each group's chips together under its name, the groups in the order they first come.
        groups: dict[str | None, list[DataChip]] = {}
        for chip in self._chips:
            groups.setdefault(chip.group, []).append(chip)
        objects: list = []
        for group, chips in groups.items():
            if group:
                objects.append(
                    pmui.Typography(
                        group,
                        variant="caption",
                        sx={"color": "text.secondary", "alignSelf": "center"},
                        margin=(0, 0, 0, 8 if objects else 0),
                        css_classes=["flowdash-home-chip-group"],
                    )
                )
            objects.extend(self._chip_widgets[chip.id] for chip in chips)
        action = self._app.add_data
        if action is not None:
            objects.append(self._action_chip(action))
        self._chip_row.objects = objects
        self._chip_row.visible = bool(objects)
        self._sync_chips()

    def _chip(self, chip: DataChip) -> pmui.Chip:
        widget = pmui.Chip(
            label=chip.label,
            icon="table_chart",
            size="small",
            css_classes=["flowdash-home-chip"],
            margin=0,
        )
        widget.param.watch(lambda _event, cid=chip.id: self.toggle(cid), "clicks")
        return widget

    def _action_chip(self, action: DataAction) -> pmui.Chip:
        widget = pmui.Chip(
            label=action.label,
            icon=action.icon,
            size="small",
            variant="outlined",
            css_classes=["flowdash-home-add-data"],
            margin=0,
        )
        widget.param.watch(lambda _event: self._run_action(action), "clicks")
        return widget

    def _run_action(self, action: DataAction):
        if isinstance(action.action, str):
            self._app._navigate_url(action.action)
            return
        try:
            action.action(self._app)
        except Exception:
            logger.exception("The add data action %r failed", action.label)

    def toggle(self, chip_id: str):
        """Pick the chip *chip_id*, or put it back if it is picked."""
        if chip_id in self.selected:
            self.selected = [cid for cid in self.selected if cid != chip_id]
        else:
            self.selected = [*self.selected, chip_id]

    @param.depends("selected", watch=True)
    def _on_selected(self):
        self._sync_chips()
        self._suggest()

    def _sync_chips(self):
        for cid, widget in self._chip_widgets.items():
            picked = cid in self.selected
            widget.param.update(
                variant="filled" if picked else "outlined",
                color="primary" if picked else "default",
            )

    def _suggest(self):
        """Ask the app's `suggest_questions` hook for questions about the chips picked.

        The hook never blocks the event loop: a coroutine function is awaited on the
        session's loop and a plain function runs on a thread pool of its own. The call is
        scheduled through the session's document rather than the running loop, since
        Bokeh runs widget callbacks on worker threads that have none. Only the newest
        call's questions are shown, and a call that fails keeps the last ones.
        """
        self._generation += 1
        generation = self._generation
        hook = self._app.suggest_questions
        if hook is None:
            self._deliver(generation, [])
            return
        chips = self.picked
        doc = self._doc
        if doc is None or doc.session_context is None:
            self._suggest_unserved(generation, hook, chips)
            return
        self._set_loading(True)
        with set_curdoc(doc):
            param.parameterized.async_executor(
                partial(self._fetch, generation, hook, chips, None, doc)
            )

    def _suggest_unserved(self, generation: int, hook, chips: list[DataChip]):
        # Built outside a server, e.g. in a test: a plain hook is called here.
        if _is_async(hook):
            found = None
        else:
            try:
                found = hook(chips)
            except Exception:
                logger.exception("The suggested questions hook failed")
                self._deliver(generation, _FAILED)
                return
            if not inspect.isawaitable(found):
                self._deliver(generation, read_questions(found))
                return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Nothing to await it on; a coroutine never started is closed.
            if asyncio.iscoroutine(found):
                found.close()
            return
        self._set_loading(True)
        self._track(loop.create_task(self._fetch(generation, hook, chips, found, None)))

    async def _fetch(self, generation: int, hook, chips: list[DataChip], found, doc):
        # Runs on the session's loop without its document lock.
        if generation != self._generation:
            if asyncio.iscoroutine(found):
                found.close()
            return
        current = asyncio.current_task()
        for task in self._fetching - {current}:
            task.cancel()
        self._track(current)
        try:
            async with asyncio.timeout(SUGGEST_TIMEOUT):
                if found is None:
                    if _is_async(hook):
                        found = hook(chips)
                    else:
                        context = contextvars.copy_context()
                        found = await asyncio.get_running_loop().run_in_executor(
                            _suggest_executor(), partial(context.run, hook, chips)
                        )
                questions = read_questions(await resolve(found))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("The suggested questions hook failed")
            questions = _FAILED
        if doc is None:
            self._deliver(generation, questions)
            return
        with set_curdoc(doc):
            pn.state.execute(partial(self._deliver, generation, questions), schedule=True)

    def _track(self, task: asyncio.Task | None):
        if task is not None and task not in self._fetching:
            self._fetching.add(task)
            task.add_done_callback(self._fetching.discard)

    def _deliver(self, generation: int, questions):
        if generation != self._generation:
            return
        self._set_loading(False)
        if questions is not _FAILED:
            self.suggestions = questions

    def _set_loading(self, loading: bool):
        # An explicit opacity, since emptying the styles leaves the old one on the element.
        self._suggestion_list.styles = {"opacity": "0.6" if loading else "1"}
        self._suggesting_note.visible = loading and not self.suggestions

    @param.depends("suggestions", watch=True)
    def _render_suggestions(self):
        self._suggestion_list.objects = [self._suggestion(q) for q in self.suggestions]
        self._suggestion_list.visible = bool(self.suggestions)

    def _suggestion(self, question: str) -> pmui.Button:
        button = pmui.Button(
            label=question,
            icon="chat_bubble_outline",
            variant="outlined",
            color="default",
            size="small",
            margin=0,
            disabled=self._runner is None or self._asked,
            css_classes=["flowdash-home-suggestion"],
            sx={"textTransform": "none", "fontWeight": 400, "color": "text.primary"},
        )
        button.on_click(lambda _event: self.ask(question))
        return button

    def refresh_chats(self):
        """List the person's recent chats again."""
        chats = own_chats(self._app)[:RECENT_CHATS]
        self._recent.items = [
            {
                "label": chat.title,
                "dashboard_id": chat.dashboard_id,
                "secondary": relative_time(chat.updated_at),
                "icon": "chat_bubble_outline",
            }
            for chat in chats
        ]
        self._recent.visible = self._recent_title.visible = bool(chats)

    def _on_open_chat(self, item: dict):
        from panel_flowdash.app import DASH_ROUTE_PREFIX

        if dashboard_id := item.get("dashboard_id"):
            self._app._navigate_to(f"{DASH_ROUTE_PREFIX}{dashboard_id}")

    def _on_enter(self, _event):
        self.ask(self.composer.value or "")

    def ask(self, question: str) -> bool:
        """Start a chat with *question* on the chips picked, returning whether it started."""
        if self._runner is None or self._asked or not question.strip():
            return False
        model_id = self.picker.value if self.picker is not None else None
        self._set_asked(True)
        started = self._app._ask_from_home(question, self.picked, model_id)
        if not started:
            self._set_asked(False)
        return started

    def reset(self):
        """Let the person ask again, once the landing is shown after a chat was started."""
        self._set_asked(False)

    def _set_asked(self, asked: bool):
        self._asked = asked
        disabled = asked or self._runner is None
        self.composer.disabled = disabled
        for button in self._suggestion_list.objects:
            if isinstance(button, pmui.Button):
                button.disabled = disabled


class HomePage(Viewer):
    """Home with ``home="explore"``: the Ask | Browse switch over the Ask landing or the launcher."""

    choice = param.Selector(default=HOME_ASK, objects=[HOME_ASK, HOME_BROWSE])

    def __init__(self, app: FlowDashApp, **params):
        params.setdefault("choice", app._home_choice())
        super().__init__(**params)
        self._app = app
        self.switch = pmui.RadioButtonGroup(
            options=_SWITCH_OPTIONS,
            value=self.choice,
            size="small",
            align="center",
            margin=(16, 0, 0, 0),
            css_classes=["flowdash-home-switch"],
        )
        self.switch.param.watch(self._on_switch, "value")
        self.ask: AskLanding | None = None
        self._body = pn.Column(sizing_mode="stretch_width", margin=0)
        self._layout = pn.Column(
            self.switch,
            self._body,
            sizing_mode="stretch_width",
            css_classes=["flowdash-home"],
        )
        self._show()

    def __panel__(self):  # noqa: D105
        return self._layout

    def _on_switch(self, event):
        if event.new == self.choice:
            return
        self.choice = event.new
        self._app._remember_home_choice(event.new)

    @param.depends("choice", watch=True)
    def _show(self):
        if self.switch.value != self.choice:
            self.switch.value = self.choice
        if self.choice == HOME_ASK:
            if self.ask is None:
                self.ask = AskLanding(self._app)
            else:
                self.ask.reset()
                self.ask.load_chips()
                self.ask.refresh_chats()
            self._body.objects = [self.ask]
        else:
            self._body.objects = [self._app._build_launcher()]

    def refresh(self):
        """Bring the page shown up to date with the store."""
        if self.choice == HOME_ASK and self.ask is not None:
            self.ask.reset()
            self.ask.load_chips()
            self.ask.refresh_chats()
        elif self.choice == HOME_BROWSE and self._app._launcher is not None:
            self._app._launcher.refresh()
