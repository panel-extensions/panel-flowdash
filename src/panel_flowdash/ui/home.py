"""Home with ``FlowDashApp(home="explore")``: an Ask | Browse switch.

Ask is a composer holding the project's data as chips, one per source, and
the Explore view's model picker, with suggested questions as cards, the
person's recent chats and a "Your data" card from the host. Asking makes a
chat and continues on its Explore view, see
:meth:`FlowDashApp._ask_from_home`. Browse is the asset page with every
kind. The switch's choice is in the URL (``/?view=browse``), so a reload
keeps it.

Without a model there are no chat features: Home opens on Browse, with a way
to set up a model for admins. Earlier chats stay readable under Chats.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import typing as t
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import parse_qsl, urlencode

import panel as pn
import panel_material_ui as pmui
import param
from panel.io.state import set_curdoc
from panel.viewable import Viewer

from panel_flowdash.admin.sections import AI_SECTION
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.home import (
    DataAction,
    DataChip,
    Suggestion,
    chat_scope,
    read_chips,
    read_questions,
    resolve,
)
from panel_flowdash.ui.chats import own_chats
from panel_flowdash.ui.chips import MODEL_PILL_CSS, chip as role_chip, style_chip
from panel_flowdash.ui.launcher import relative_time
from panel_flowdash.ui.source_chip import SourceChip
from panel_flowdash.ui.tokens import (
    PAGE_COLUMN_CLASS,
    SURFACE_CARD,
    SURFACE_OVERLAY,
    m,
    page_column,
    px,
)

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import AssetModel

logger = logging.getLogger(__name__)

#: How many recent chats the Ask landing lists.
RECENT_CHATS = 5

#: Seconds the suggested questions or data overview hook may take before the landing stops waiting.
SUGGEST_TIMEOUT = 15

#: What a failed call to the suggested questions hook delivers, so the last questions stay.
_FAILED = object()

#: Home's two views, Ask and Browse.
HOME_ASK = "ask"
HOME_BROWSE = "browse"

#: The query parameter holding Home's view; Ask leaves it out.
HOME_VIEW_QUERY = "view"

#: The URL that opens Home directly on its Browse view.
HOME_BROWSE_URL = f"/?{HOME_VIEW_QUERY}={HOME_BROWSE}"

_SWITCH_OPTIONS = {"Ask": HOME_ASK, "Browse": HOME_BROWSE}

_SWITCH_SX = {
    "bgcolor": "action.hover",
    "borderRadius": "999px",
    "p": "4px",
    "gap": "4px",
    "& .MuiToggleButton-root, & .MuiToggleButtonGroup-grouped": {
        "border": "0 !important",
        "borderRadius": "999px !important",
        "m": "0 !important",
        "px": 3,
        "py": 0.5,
        "minWidth": "110px",
        "textTransform": "none",
        "fontSize": "var(--fd-text-lg, 0.875rem)",
        "fontWeight": 500,
        "color": "text.secondary",
    },
    "& .MuiToggleButton-root.Mui-selected, & .MuiToggleButton-root.Mui-selected:hover": {
        # Raised off the tinted track: lighter than it in dark mode too.
        "bgcolor": f"{SURFACE_OVERLAY} !important",
        "color": "var(--mui-palette-primary-main) !important",
        "boxShadow": 1,
    },
}


def home_view(search: str | None) -> str:
    """Return the Home view the URL query *search* names: Browse with ``view=browse``, else Ask."""
    pairs = parse_qsl((search or "").lstrip("?"))
    return HOME_BROWSE if (HOME_VIEW_QUERY, HOME_BROWSE) in pairs else HOME_ASK


def home_view_search(search: str | None, view: str) -> str:
    """Return the URL query *search* with Home's *view* in it, keeping every other parameter."""
    kept = [
        (k, v)
        for k, v in parse_qsl((search or "").lstrip("?"), keep_blank_values=True)
        if k != HOME_VIEW_QUERY
    ]
    if view == HOME_BROWSE:
        kept.append((HOME_VIEW_QUERY, HOME_BROWSE))
    return f"?{urlencode(kept)}" if kept else ""


#: Threads a plain suggested questions or data overview hook runs on. A hook that hangs keeps its thread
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


# The composer's footer, as in panel-agents' chat: one row below the text with the chips
# on the left and the model picker and send button on the right. The send button sits
# at the bottom, level with the footer's last row, rather than centred on the composer.
# The row wraps rather than scrolls, so on a phone the picker goes to a row of its own.
_FOOTER_CSS = """
textarea { min-height: 3.5em; }
textarea:has(~ div) { padding-bottom: 12px !important; }
textarea ~ div {
  align-items: center !important;
  flex-wrap: wrap !important;
  overflow: visible !important;
  row-gap: 8px;
}
div:has(> textarea) { min-width: 0; }
textarea ~ div { margin-bottom: 0 !important; }
.MuiOutlinedInput-root:has(textarea ~ div) {
  align-items: flex-end !important;
  padding-bottom: 12px !important;
}
.MuiOutlinedInput-root:has(textarea ~ div) .MuiInputAdornment-positionEnd {
  align-self: flex-end !important;
  height: auto !important;
  max-height: none !important;
  /* The send button is taller than the footer's small chips: pull it down so it
     centres on the chip row (checked by the footer alignment UI test). */
  margin-bottom: calc(-1 * var(--fd-space-2, 4px)) !important;
}
.MuiOutlinedInput-root, .MuiOutlinedInput-notchedOutline {
  border-radius: var(--fd-radius-lg, 12px) !important;
}
"""
# The composer is a card on the page.
_FOOTER_CSS += f".MuiOutlinedInput-root {{ background-color: {SURFACE_CARD}; }}\n"

# Suggestions as outlined cards, two to a row from tablet width, the columns below each in mono.
_SUGGESTIONS_SX = {
    "display": "grid",
    "gridTemplateColumns": {"xs": "1fr", "sm": "1fr 1fr"},
    "gap": "12px",
    "p": 0,
    "& .MuiListItemButton-root, & .MuiListItem-root": {
        "border": 1,
        "borderColor": "divider",
        "borderRadius": 3,
        "bgcolor": SURFACE_CARD,
        "alignItems": "flex-start",
        "py": 1.5,
        "px": 2,
        "height": "100%",
    },
    "& .MuiListItemButton-root .MuiListItemIcon-root": {"minWidth": "36px", "mt": "2px"},
    "& .MuiListItemText-root": {"m": 0},
    "& .MuiListItemText-secondary": {
        "fontFamily": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
        "fontSize": "0.75rem",
        "mt": 0.5,
    },
}

_CHATS_SX = {
    "p": 0,
    "& .MuiListItemIcon-root": {"minWidth": "36px"},
}

# A host's "Your data" card, left out on a phone to keep Ask short.
_DATA_SX = {
    "display": {"xs": "none", "sm": "block"},
    "p": 2,
    "borderRadius": 3,
    "bgcolor": SURFACE_CARD,
}

_HEADING = "What do you want to know?"
_SUBHEADING = "Ask in plain words. Each answer shows the query behind it and is kept as a chat."


def _heading(title: str, line: str | None = None) -> pn.Column:
    """Return the page's heading and its one short line, centred."""
    objects = [
        pmui.Typography(
            title,
            variant="h4",
            margin=(24, 0, 4, 0),
            sx={
                "textAlign": "center",
                "fontWeight": 400,
                "fontSize": {"xs": "1.6rem", "sm": "2rem"},
            },
            sizing_mode="stretch_width",
            css_classes=["flowdash-home-heading"],
        )
    ]
    if line:
        objects.append(
            pmui.Typography(
                line,
                variant="body2",
                margin=(0, 0, 12, 0),
                sx={"textAlign": "center", "color": "text.secondary"},
                sizing_mode="stretch_width",
            )
        )
    return pn.Column(*objects, sizing_mode="stretch_width", margin=0)


def _reading_column(layout):
    """Make *layout* the page's one centred reading column."""
    layout.styles = {**layout.styles, **page_column("reading"), "padding-bottom": "32px"}
    layout.css_classes = [*layout.css_classes, PAGE_COLUMN_CLASS]
    return layout


def _section_title(title: str, app: FlowDashApp, all_chats: bool = False) -> pn.Row:
    """Return a section's title, with a link to all the person's chats on the right if *all_chats*."""
    objects: list = [pmui.Typography(title, variant="subtitle2", margin=0, align="center")]
    if all_chats:
        from panel_flowdash.ui.chats import CHATS_ROUTE

        button = pmui.Button(
            label="All chats",
            variant="text",
            size="small",
            margin=0,
            align="center",
            sx={"textTransform": "none"},
            css_classes=["flowdash-home-all-chats"],
        )
        button.on_click(lambda _event: app._navigate_to(f"/{CHATS_ROUTE}"))
        objects += [pn.HSpacer(), button]
    return pn.Row(*objects, sizing_mode="stretch_width", margin=(0, 0, 4, 0))


def chat_list_items(chats: t.Sequence[AssetModel]) -> list[dict[str, t.Any]]:
    """Return *chats* as items of a list: the title, then the data asked about and when."""
    items = []
    for chat in chats:
        scope = ", ".join(chip.label for chip in chat_scope(chat))
        secondary = " · ".join(part for part in (scope, relative_time(chat.updated_at)) if part)
        items.append(
            {
                "label": chat.title,
                "asset_id": chat.asset_id,
                "secondary": secondary,
                "icon": "forum",
            }
        )
    return items


def open_chat(app: FlowDashApp, item: dict):
    """Open the chat an item of `chat_list_items` lists."""
    from panel_flowdash.app import ASSET_ROUTE_PREFIX

    if asset_id := item.get("asset_id"):
        app._navigate_to(f"{ASSET_ROUTE_PREFIX}{asset_id}")


def _is_async(hook) -> bool:
    return inspect.iscoroutinefunction(hook) or inspect.iscoroutinefunction(
        getattr(hook, "__call__", None)  # noqa: B004
    )


async def _call_hook(hook, arg):
    """Return what *hook* gives for *arg*: a coroutine function is awaited, a plain one runs on the landing's threads."""
    if _is_async(hook):
        return await hook(arg)
    context = contextvars.copy_context()
    found = await asyncio.get_running_loop().run_in_executor(
        _suggest_executor(), partial(context.run, hook, arg)
    )
    return await resolve(found)


class AskLanding(Viewer):
    """The Ask landing: a composer with the data chips and model picker, suggestions, recent chats and the data."""

    selected = param.List(
        default=[],
        item_type=str,
        doc="The ids of the data chips picked; all of them until the person narrows it down.",
    )

    suggestions = param.List(default=[], item_type=Suggestion, doc="The questions suggested now.")

    def __init__(self, app: FlowDashApp, **params):
        super().__init__(**params)
        self._app = app
        self._chips: list[DataChip] = []
        self._chip_widgets: dict[str, pmui.Chip] = {}
        self._sources: dict[str, SourceChip] = {}
        self._fetching: set[asyncio.Task] = set()
        self._overview_tasks: set[asyncio.Task] = set()
        # Counts the calls to the suggestions hook, so only the newest call's answer is shown.
        self._generation = 0
        self._overview_generation = 0
        # The session the landing was built in: widget callbacks may run on a
        # thread where pn.state.curdoc is not set.
        self._doc = pn.state.curdoc
        # Set once a chat is started, until the landing is shown again, so a second
        # click or Enter before the page changes does not start a second chat.
        self._asked = False
        feed = app._editor.explore_feed
        self._runner = feed.runner
        models, model_id, remember = feed.model_options()
        self._chip_row = pn.FlexBox(
            gap=px(3),
            align_items="center",
            margin=0,
            # As wide as the chips, so the picker shares their row while it fits.
            styles={"flex": "1 1 auto", "width": "auto", "min-width": "0"},
            css_classes=["flowdash-home-chips"],
        )
        footer: list = [self._chip_row]
        self.picker = None
        if self._runner is not None and models:
            from panel_agents.components.model_picker import ModelPicker

            self.picker = ModelPicker(
                models=models,
                value=model_id,
                runner=self._runner,
                remember=remember,
                actions=feed.model_actions,
            )
            view = self.picker.__panel__()
            view.margin = 0
            view.styles = {**(view.styles or {}), "margin-left": "auto"}
            view.stylesheets = [*view.stylesheets, MODEL_PILL_CSS]
            if self.picker.choices:
                footer.append(view)
        self.composer = pmui.ChatAreaInput(
            placeholder="Ask a question about your data…",
            enable_upload=False,
            footer_objects=footer,
            sizing_mode="stretch_width",
            stylesheets=[_FOOTER_CSS],
            margin=(8, 0, 0, 0),
            css_classes=["flowdash-home-composer"],
        )
        self.composer.param.watch(self._on_enter, "enter_pressed")
        self._suggestion_list = pmui.MenuList(
            items=[],
            dense=False,
            highlight=False,
            sizing_mode="stretch_width",
            sx=_SUGGESTIONS_SX,
            margin=0,
            visible=False,
            css_classes=["flowdash-home-suggestions"],
            on_click=self._on_suggestion,
        )
        self._suggestions_title = pmui.Typography(
            "Suggested questions",
            variant="subtitle2",
            margin=m(t=6, b=3),
            visible=False,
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
            sx=_CHATS_SX,
            margin=0,
            css_classes=["flowdash-home-chats"],
            on_click=self._on_open_chat,
        )
        self._recent_block = pn.Column(
            _section_title("Recent chats", self._app, all_chats=True),
            self._recent,
            margin=0,
            min_width=280,
            styles={"flex": "3 1 320px"},
            css_classes=["flowdash-home-recent"],
        )
        self._data = pmui.Paper(
            variant="outlined",
            sx=_DATA_SX,
            margin=0,
            min_width=240,
            visible=False,
            styles={"flex": "2 1 260px"},
            css_classes=["flowdash-home-data"],
        )
        self._lower = pn.FlexBox(
            self._recent_block,
            self._data,
            gap="24px",
            align_items="flex-start",
            margin=m(t=6),
            sizing_mode="stretch_width",
        )
        self._layout = pn.Column(
            _heading(_HEADING, _SUBHEADING),
            self.composer,
            self._suggestions_title,
            self._suggesting_note,
            self._suggestion_list,
            self._lower,
            sizing_mode="stretch_width",
            margin=0,
            css_classes=["flowdash-home-ask"],
        )
        self._centred = _reading_column(self._layout)
        self.load_chips()
        self.load_overview()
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

    @property
    def narrowed(self) -> bool:
        """Whether some of the data chips, but not all of them, are picked."""
        return 0 < len(self.picked) < len(self._chips)

    @property
    def scope(self) -> list[DataChip]:
        """The chips a question is asked about: none, meaning all the data, unless narrowed."""
        return self.picked if self.narrowed else []

    @property
    def sources(self) -> dict[str, SourceChip]:
        """The chips of the sources with more than one table, by source."""
        return dict(self._sources)

    def load_chips(self):
        """Ask the app's `data_chips` hook for the chips again.

        The chips of a group, e.g. a source's tables, share one chip opening a
        list of them; a chip alone in its group or without one is shown as is.
        Everything is picked at first; once narrowed down, the chips picked stay
        picked and new ones are left out.
        """
        hook = self._app.data_chips
        found = None
        if hook is not None:
            try:
                found = hook(self._app._identity)
            except Exception:
                logger.exception("The data chips hook failed")
        everything = not self.narrowed
        scope = [chip.id for chip in self.scope]
        self._chips = read_chips(found)
        known = [chip.id for chip in self._chips]
        selected = known if everything else [cid for cid in known if cid in self.selected]
        groups: dict[str | None, list[DataChip]] = {}
        for chip in self._chips:
            groups.setdefault(chip.group, []).append(chip)
        objects: list = []
        self._chip_widgets = {}
        self._sources = {}
        for group, chips in groups.items():
            if group and len(chips) > 1:
                source = SourceChip(
                    group=group,
                    chips=chips,
                    on_change=partial(self._pick_in_source, group),
                )
                self._sources[group] = source
                objects.append(source)
                continue
            for chip in chips:
                self._chip_widgets[chip.id] = widget = self._chip(chip)
                objects.append(widget)
        action = self._app.add_data
        if action is not None:
            objects.append(self._action_chip(action))
        self._chip_row.objects = objects
        self._chip_row.visible = bool(objects)
        with param.parameterized.discard_events(self):
            self.selected = selected
        self._sync_chips()
        if [chip.id for chip in self.scope] != scope:
            self._suggest()

    def load_overview(self):
        """Ask the app's `data_overview` hook for the "Your data" card again.

        Like the suggested questions hook it never blocks the event loop: a
        coroutine function is awaited on the session's loop and a plain function
        runs on the landing's threads. The card shows what the newest call
        returns once it arrives; it is left out until the first call answers
        and when a call fails.
        """
        self._overview_generation += 1
        generation = self._overview_generation
        hook = self._app.data_overview
        if hook is None:
            self._show_overview(generation, None)
            return
        doc = self._doc
        if doc is None or doc.session_context is None:
            self._overview_unserved(generation, hook)
            return
        with set_curdoc(doc):
            param.parameterized.async_executor(
                partial(self._fetch_overview, generation, hook, None, doc)
            )

    def _overview_unserved(self, generation: int, hook):
        # Built outside a server, e.g. in a test: a plain hook is called here.
        found = None
        if not _is_async(hook):
            try:
                found = hook(self._app._identity)
            except Exception:
                logger.exception("The data overview hook failed")
                self._show_overview(generation, None)
                return
            if not inspect.isawaitable(found):
                self._show_overview(generation, found)
                return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if asyncio.iscoroutine(found):
                found.close()
            self._show_overview(generation, None)
            return
        task = loop.create_task(self._fetch_overview(generation, hook, found, None))
        self._overview_tasks.add(task)
        task.add_done_callback(self._overview_tasks.discard)

    async def _fetch_overview(self, generation: int, hook, found, doc):
        # Runs on the session's loop without its document lock.
        if generation != self._overview_generation:
            if asyncio.iscoroutine(found):
                found.close()
            return
        try:
            async with asyncio.timeout(SUGGEST_TIMEOUT):
                if found is None:
                    overview = await _call_hook(hook, self._app._identity)
                else:
                    overview = await resolve(found)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("The data overview hook failed")
            overview = None
        if doc is None:
            self._show_overview(generation, overview)
            return
        with set_curdoc(doc):
            pn.state.execute(partial(self._show_overview, generation, overview), schedule=True)

    def _show_overview(self, generation: int, overview):
        if generation != self._overview_generation:
            return
        if overview is None:
            self._data.objects = []
            self._data.visible = False
        else:
            self._data.objects = [
                pmui.Typography("Your data", variant="subtitle2", margin=(0, 0, 8, 0)),
                pn.panel(overview, sizing_mode="stretch_width"),
            ]
            self._data.visible = True
        self._sync_lower()

    def _chip(self, chip: DataChip) -> pmui.Chip:
        label = f"{chip.label} · {chip.detail}" if chip.detail else chip.label
        about = " · ".join(part for part in (chip.group, chip.description) if part)
        widget = role_chip(
            label,
            "scope",
            selected=True,
            icon="table_chart",
            description=about or None,
            css_classes=["flowdash-home-chip"],
        )
        widget.param.watch(lambda _event, cid=chip.id: self.toggle(cid), "clicks")
        return widget

    def _action_chip(self, action: DataAction) -> pmui.Chip:
        # An action, not data left out; the outlined scope look sets it apart
        # from the data chips beside it.
        widget = role_chip(
            action.label,
            "scope",
            selected=False,
            icon=action.icon,
            css_classes=["flowdash-home-add-data"],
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
        """Ask about the chip *chip_id* alone, or add or remove it once narrowed down.

        With everything picked, clicking a chip narrows the question to it;
        after that, clicks add chips to the question or leave them out.
        """
        if not self.narrowed:
            self.pick([chip_id])
            return
        current = set(self.selected) ^ {chip_id}
        self.selected = [chip.id for chip in self._chips if chip.id in current]

    def pick(self, chip_ids: t.Iterable[str]):
        """Pick the chips *chip_ids* and leave out the rest."""
        ids = set(chip_ids)
        self.selected = [chip.id for chip in self._chips if chip.id in ids]

    def _pick_in_source(self, group: str, chip_ids: list[str]):
        source = {chip.id for chip in self._chips if chip.group == group}
        self.pick([*(cid for cid in self.selected if cid not in source), *chip_ids])

    @param.depends("selected", watch=True)
    def _on_selected(self):
        self._sync_chips()
        self._suggest()

    def _sync_chips(self):
        # With everything picked every chip is in scope and none stand out; once narrowed
        # the chips picked get a check and the ones left out an outline.
        narrowed = self.narrowed
        selected = set(self.selected)
        for cid, widget in self._chip_widgets.items():
            lit = narrowed and cid in selected
            style_chip(
                widget,
                "scope",
                selected=lit or not narrowed,
                icon="check" if lit else "table_chart",
            )
        for source in self._sources.values():
            source.param.update(
                picked=[chip.id for chip in source.chips if chip.id in selected],
                narrowed=narrowed,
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
        chips = self.scope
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
                found = await (_call_hook(hook, chips) if found is None else resolve(found))
                questions = read_questions(found)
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
        self._suggestion_list.items = [
            {
                "label": suggestion.text,
                "secondary": " · ".join(suggestion.columns) or None,
                "icon": suggestion.icon or "chat_bubble_outline",
                "color": "primary",
                "question": suggestion.text,
            }
            for suggestion in self.suggestions
        ]
        self._suggestion_list.visible = self._suggestions_title.visible = bool(self.suggestions)

    def _on_suggestion(self, item: dict):
        if question := item.get("question"):
            self.ask(question)

    def refresh_chats(self):
        """List the person's recent chats again."""
        self._recent.items = chat_list_items(own_chats(self._app)[:RECENT_CHATS])
        self._recent_block.visible = bool(self._recent.items)
        self._sync_lower()

    def _sync_lower(self):
        self._lower.visible = self._recent_block.visible or self._data.visible

    def _on_open_chat(self, item: dict):
        open_chat(self._app, item)

    def _on_enter(self, _event):
        self.ask(self.composer.value or "")

    def ask(self, question: str) -> bool:
        """Start a chat with *question* on the chips picked, returning whether it started."""
        if self._runner is None or self._asked or not question.strip():
            return False
        model_id = self.picker.value if self.picker is not None else None
        self._set_asked(True)
        started = self._app._ask_from_home(question, self.scope, model_id)
        if not started:
            self._set_asked(False)
        return started

    def reset(self):
        """Let the person ask again, once the landing is shown after a chat was started."""
        self._set_asked(False)

    def _set_asked(self, asked: bool):
        self._asked = asked
        self.composer.disabled = asked
        self._suggestion_list.disabled = asked


def setup_model_card(app: FlowDashApp) -> pmui.Paper:
    """Return the card that points an admin at the AI section of Admin to set up a model."""
    button = pmui.Button(
        label="Set up a model",
        icon="arrow_forward",
        variant="contained",
        align="center",
        margin=(12, 0, 4, 0),
        css_classes=["flowdash-home-setup-model"],
    )
    button.on_click(lambda _event: app._show_admin_section(AI_SECTION))
    return pmui.Paper(
        pmui.Typography(
            "Set up a model to start asking",
            variant="h6",
            sx={"textAlign": "center"},
            sizing_mode="stretch_width",
        ),
        pmui.Typography(
            "Connect a model provider in Admin › AI. Until then nobody sees chat "  # noqa: RUF001
            "features, and Home opens on Browse.",
            variant="body2",
            sx={"textAlign": "center", "color": "text.secondary"},
            sizing_mode="stretch_width",
        ),
        button,
        variant="outlined",
        sx={"p": 3, "borderRadius": 3, "bgcolor": SURFACE_CARD},
        max_width=520,
        align="center",
        margin=(16, 0, 24, 0),
        css_classes=["flowdash-home-setup"],
    )


class HomePage(Viewer):
    """Home with ``home="explore"``: the Ask | Browse switch over the Ask landing or Browse.

    Ask shows the Ask landing and Browse the asset page with every kind. The
    choice is the URL's ``view`` parameter, so it survives a reload and a
    link to ``/?view=browse`` opens on Browse. Without a model there is
    nothing to ask: Home shows Browse without the switch, and an admin also
    gets a card pointing at the AI section of Admin. Asking starts a chat,
    so with chats turned off in Admin Home shows Browse alone.
    """

    choice = param.Selector(
        default=HOME_ASK, objects=[HOME_ASK, HOME_BROWSE], doc="The view shown: Ask or Browse."
    )

    def __init__(self, app: FlowDashApp, **params):
        params.setdefault("choice", home_view(_location_search()))
        super().__init__(**params)
        self._app = app
        self._asking = _asks(app)
        self.ask: AskLanding | None = None
        self.setup: pmui.Paper | None = None
        self.switch = pmui.RadioButtonGroup(
            options=_SWITCH_OPTIONS,
            value=self.choice,
            variant="outlined",
            align="center",
            sx=_SWITCH_SX,
            margin=m(t=6),
            css_classes=["flowdash-home-switch"],
        )
        self.switch.param.watch(self._on_switch, "value")
        self._body = pn.Column(sizing_mode="stretch_width", margin=0)
        self._layout = pn.Column(
            self.switch, self._body, sizing_mode="stretch_width", css_classes=["flowdash-home"]
        )
        self._show()

    def __panel__(self):  # noqa: D105
        return self._layout

    @property
    def asking(self) -> bool:
        """Whether there is a model to ask with and chats are on, so Home offers Ask."""
        return self._asking

    def _on_switch(self, event):
        if event.new == self.choice:
            return
        self.choice = event.new
        location = pn.state.location
        if location is not None:
            search = home_view_search(location.search, self.choice)
            if search != (location.search or ""):
                location.search = search
                self._app._sync_menu_active("/", search)

    @param.depends("choice", watch=True)
    def _show(self):
        if self.switch.value != self.choice:
            self.switch.value = self.choice
        self.switch.visible = self._asking
        if self._asking and self.choice == HOME_ASK:
            if self.ask is None:
                self.ask = AskLanding(self._app)
            self._body.objects = [self.ask]
            return
        objects: list = []
        if not self._asking and self._app.is_admin and self._app._kind_on(CHAT_KIND):
            if self.setup is None:
                self.setup = setup_model_card(self._app)
            objects.append(self.setup)
        self._body.objects = [*objects, self._app._build_launcher()]

    def _refresh_ask(self):
        self.ask.reset()
        self.ask.load_chips()
        self.ask.load_overview()
        self.ask.refresh_chats()

    def refresh(self):
        """Bring the page up to date with the URL's view, the store and whether there is a model."""
        asking = _asks(self._app)
        choice = home_view(_location_search())
        if asking != self._asking:
            self._asking = asking
            self.ask = None
        elif asking and choice == HOME_ASK and self.ask is not None:
            self._refresh_ask()
        if choice != self.choice:
            # Showing the new choice also brings it up to date.
            self.choice = choice
        else:
            self._show()


def _asks(app: FlowDashApp) -> bool:
    """Whether Home offers Ask: there is a model, and chats, which asking starts, are on."""
    return app._can_ask() and app._kind_on(CHAT_KIND)


def _location_search() -> str:
    location = pn.state.location
    return (location.search or "") if location is not None else ""
