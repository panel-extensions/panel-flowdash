"""The Explore view: questions about a dashboard's data as a feed, with each answer's outputs shown live.

With an agent attached, the Explore view asks its own agent runner, apart
from the assistant in the drawer, and the feed holds the requests asked in
the Explore view only: the runs of this session and, from the dashboard
file, the turns of earlier ones (their run ids start with
``EXPLORE_RUN_PREFIX``). Without one, every turn of the dashboard is shown,
as a record of how it was made.

Each turn becomes a run of the feed's own panel-agents ``RunState``, shown
by an ``AgentChat`` in its document layout. A run asked in this session is
the runner's run itself, forwarded event by event, so the feed shows its
steps, answer and approvals as they stream. Any other turn is projected from
the dashboard file: the question, what the turn changed, and no model calls.

Each node a turn created is an inline artifact of that run whose value refers
to the node, never its data, so the card always shows the node's current
output and never disagrees with its tile: a view's card shows the view its
tile shows, which can only be on screen once, so the Explore view and the
editor's canvas are never shown together. Nodes made before the first
recorded turn are listed, collapsed, in a leading cell.

The answers of the runs asked in this session are not on the dashboard: they
are nodes of the session's exploration of it (see
:mod:`panel_flowdash.agent.exploration`), and each card shows one live from
there, with "Add to dashboard" copying it onto the dashboard, or "Add to
report" onto a report, at the report's end. In a chat, a dashboard of kind
``"chat"``, "Add to…" asks which dashboard or report to copy it onto
instead, and "Make a dashboard or report" makes a new one from the answers
picked (see :mod:`panel_flowdash.ui.chat_dashboards`). A chat
stores its answers, so the runs of earlier sessions show their questions
with their answers rebuilt live.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
import typing as t
import weakref
from datetime import datetime
from functools import partial

import panel as pn
import param
from panel.viewable import Viewable, Viewer
from panel_agents import (
    ActionRegistry,
    AgentChat,
    ArtifactAction,
    Mention,
    NoticeStack,
    RunState,
    Snackbar,
    events as ev,
)
from panel_splitjs import HSplit

from panel_flowdash.agent.step_text import STORED_STEP_TOOL, ChatNotice
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.feedback import feedback_of, rate
from panel_flowdash.port_types import convert_value, port_types_compatible, table_conversion
from panel_flowdash.turns import _summary_labels
from panel_flowdash.ui import tile_layout
from panel_flowdash.ui.answer_card import (
    MENTION_PATTERN,
    AddTarget,
    AnswerCard,
    answer_kind,
    answer_title,
    card_time,
    find_sql,
)
from panel_flowdash.ui.answer_feedback import AnswerFeedback
from panel_flowdash.ui.approval import ChatApprovalCard
from panel_flowdash.ui.ask_mode import ask_mode_bar
from panel_flowdash.ui.chat_dashboards import AddTargetDialog, MakeDashboardDialog
from panel_flowdash.ui.chat_page import (
    READING_WIDTH,
    ChatBar,
    ChatNavigator,
    ChatOutline,
    ComposerAction,
    ScopeChip,
    answers_meta,
)
from panel_flowdash.ui.chat_steps import AnswerChat, ChatNotices
from panel_flowdash.ui.chat_turn import turn_column_styles, unavailable_turn_view
from panel_flowdash.ui.compiled import (
    AssetSheet,
    CompiledJSComponent,
    add_sheet,
    sheet_params,
)
from panel_flowdash.ui.dialogs import make_dialog
from panel_flowdash.ui.inspector_slot import InspectorAction, InspectorSlot
from panel_flowdash.ui.menus import menu_stylesheets
from panel_flowdash.ui.text import escape_markdown, text_typography
from panel_flowdash.ui.tokens import m
from panel_flowdash.util import is_failure
from panel_flowdash.views.table import shows_rows, table_frame, table_labels

if t.TYPE_CHECKING:
    from panel_agents import Artifact

    from panel_flowdash.editor import FlowDash
    from panel_flowdash.turns import AssetTurn

logger = logging.getLogger(__name__)

#: The artifact kinds of a node's card, by the node's role.
NODE_KINDS = {
    "source": "data",
    "transform": "data",
    "view": "view",
    "widget": "control",
    "other": "output",
}

#: The artifact kind of the leading cell listing nodes made before the first recorded turn.
EARLIER_KIND = "outputs"

#: The label of an answer's Add action where the open asset is a dashboard, a report or a chat.
ADD_LABELS = {
    DASHBOARD_KIND: "Add to dashboard",
    REPORT_KIND: "Add to report",
    CHAT_KIND: "Add to…",
}

#: The label of the action opening what a chat's answer was added to, by its kind.
OPEN_LABELS = {DASHBOARD_KIND: "Open dashboard", REPORT_KIND: "Open report"}

EARLIER_TITLE = "Before the recorded requests"

#: The title of the leading cell that holds, collapsed, the turns made outside Explore.
HISTORY_TITLE = "Earlier requests and edits"

# Who the leading entry is from, with a dashboard for an avatar.
EARLIER_AGENT = "Dashboard"

# The outline's icon of an answer, by its card's kind.
_ANSWER_ICONS = {"view": "insights", "data": "table_chart", "control": "tune", "output": "article"}

#: The title of a card whose node uses a component the person may not use.
RESTRICTED_TITLE = "Restricted output"


#: How many entries around the visible ones the chat feed renders; more than the pages shown hold.
FEED_LOAD_BUFFER = 100_000

# The chat's feed is the page itself, not a raised card around the answers: at
# elevation 0 MUI paints no lighter overlay on it in dark mode. min_height=0
# keeps the composer inside the viewport when protected turns sit above the feed.
_FEED_PARAMS = {
    "min_height": 0,
    "card_params": {"elevation": 0},
    "sx": {"bgcolor": "transparent"},
}


#: The composer is a card on the page too, not a hole cut into it.
COMPOSER_CSS = AssetSheet("composer").text()

#: The height of a card showing a component's view, when its size hints give none.
CARD_HEIGHT = 320

_EARLIER_RUN = "dashboard-earlier"

#: How the run ids of the Explore view's own requests start, so their turns are known after a reload.
EXPLORE_RUN_PREFIX = "explore-"


def is_explore_run(run_id: str | None) -> bool:
    """Whether *run_id* is a request asked in the Explore view."""
    return bool(run_id) and run_id.startswith(EXPLORE_RUN_PREFIX)


_ARTIFACT_EVENTS = (ev.ArtifactPublished, ev.ArtifactApplied, ev.ArtifactVersionsDropped)

# The chat feed's frame in Ask's dock, which draws its own edge.
_DOCKED_FRAME = {"sx": {"boxShadow": "none", "borderRadius": 0}, "margin": 0}

# The feed on a chat page, which is the page itself.
_PAGE_FRAME = {
    "sx": {"boxShadow": "none", "borderRadius": 0, "bgcolor": "transparent"},
    "margin": 0,
}

# How long forwarded events are gathered before the feed catches up, in milliseconds.
_COALESCE_MS = 50


def _turn_time(turn: AssetTurn) -> float:
    try:
        return datetime.fromisoformat((turn.at or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _escaped_note(note: dict[str, t.Any]) -> dict[str, t.Any]:
    """Return a card note's updates with its text escaped: it names nodes, which anyone may title."""
    return {**note, "object": escape_markdown(note.get("object", ""))}


def _change_list(summary: str) -> str:
    """Return a turn's summary as a Markdown list, one change per item, read literally."""
    labels = [label.strip() for label in summary.rstrip(".").split(". ") if label.strip()]
    return "\n".join(f"- {escape_markdown(label)}" for label in labels)


def _message(run_id: str, key: str, role: str, text: str, at: float) -> list[ev.Event]:
    message_id = f"{run_id}-{key}"
    return [
        ev.TextMessageStart(message_id=message_id, role=role, run_id=run_id, timestamp=at),
        ev.TextMessageContent(message_id=message_id, delta=text, run_id=run_id, timestamp=at),
        ev.TextMessageEnd(message_id=message_id, run_id=run_id, timestamp=at),
    ]


class DropSlot(CompiledJSComponent):
    """The dashed slot below the tiles that shows where an answer lands while its Add to this dashboard is hovered.

    The answer card announces the hover in the browser (see ``answer_card.py``),
    so showing and hiding the slot never asks the server. It renders nothing
    until then.
    """

    _asset_stylesheets = (AssetSheet("drop-slot"),)


def _card_key(answer: tuple[str, str]) -> str:
    """Return the CSS class naming an answer's card on the page."""
    return "answer-card-k" + hashlib.sha1(":".join(answer).encode()).hexdigest()[:12]


def _data_port(spec) -> str | None:
    """Name the first output a card's Data tab can show: a table, or one that converts to a table.

    It need not be the first output, and a query's lazy result, for one, is
    shown as the table it converts to.
    """
    if spec is None:
        return None
    return next(
        (port.name for port in spec.outputs if table_conversion(port.type) is not None),
        None,
    )


def _file_slug(title: str) -> str:
    """Return a file name, without extension, made from a card's title."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()
    return slug[:60] or "answer"


def _answer_value(value: t.Any) -> bool:
    return isinstance(value, dict) and "exploration" in value


_UNSET = object()

#: The id of the notice saying that a question waits for the other surface's edits.
WAITING_NOTICE = "waiting"


#: Said in the dock when a decision no longer has a waiting run to go to.
_STALE_REQUEST = "That request is no longer waiting for a decision."


def _same_request(kind: str, shown, request) -> bool:
    """Whether the runner's *request* is the one the feed shows as *shown*."""
    if shown.run_id != request.run_id or request.status != "pending":
        return False
    if kind == "approval":
        return shown.tool_name == request.tool_name and shown.args == request.args
    return shown.request_id == request.request_id and shown.questions == request.questions


class _FeedState(RunState):
    """The feed's copy of the Explore runner's runs, whose decisions go to the runner.

    The feed applies the runner's events to a state of its own, so an
    approval or question decided in the chat's dock is handed to *decide*,
    which asks the runner; the runner's own event then updates the copy.
    Replayed history only applies events, so it never decides anything.
    """

    def __init__(self, **params):
        super().__init__(**params)
        self.decide: t.Callable[..., None] | None = None
        # The runner state whose edits an approval card checks before they are sent.
        self.source: RunState | None = None
        self._decision_check = self._check_source
        # Set while the feed redraws the same conversation, e.g. docked or not: what waits for it stays.
        self.redrawing = False

    def _check_source(self, *args):
        check = getattr(self.source, "_decision_check", None)
        return None if check is None else check(*args)

    def _on_approval_resolved(self, event):
        # The runner accepted this decision under its policy then; today's policy must not undo it here.
        self._decision_check = None
        try:
            super()._on_approval_resolved(event)
        finally:
            self._decision_check = self._check_source

    def _forward(self, kind: str, tool_call_id: str, **decision):
        if self.decide is None:
            raise ValueError(_STALE_REQUEST)
        self.decide(kind, tool_call_id, **decision)

    def resolve_approval(self, tool_call_id, approved, args=None, reason=None, user=None):
        self._forward(
            "approval", tool_call_id, approved=approved, args=args, reason=reason, user=user
        )

    def answer_question(self, tool_call_id, answers, user=None):
        self._forward("answer", tool_call_id, answers=answers, user=user)

    def cancel_question(self, tool_call_id, reason=None, user=None):
        self._forward("cancel", tool_call_id, reason=reason, user=user)

    def redraw(self, events: t.Iterable[ev.Event]):
        """Apply *events* anew without starting another conversation."""
        self.redrawing = True
        try:
            self.reset()
            self.apply_many(events)
        finally:
            self.redrawing = False


class _FeedChat(AnswerChat):
    """The feed's chat: an answer's card has its own header and actions, so its cell's are hidden."""

    def _forget_queue(self, *events):
        if not getattr(self.state, "redrawing", False):
            super()._forget_queue(*events)

    def _on_decision(self, event):
        # The feed's state replays decisions, so only the runner's own denials hold the queue, see on_source_decision.
        pass

    def on_source_decision(self, event, source: RunState):
        """Hold the queue for a denial the runner's *source* state accepted just now."""
        if not (
            isinstance(event, ev.ApprovalResolved)
            and not event.approved
            and event.actor is None
            and self._queued
        ):
            return
        request = source.approvals.get(event.tool_call_id)
        if request is not None and getattr(request, "_decision", None) is event:
            self._pause()

    def _update_running(self, *events):
        # A redraw empties the state for a moment; a follow-up must not be sent while it looks idle.
        if not getattr(self.state, "redrawing", False):
            super()._update_running(*events)

    async def submit(self, text: str):
        if self.state.running and self.notice_feed.chat_turns is not None:
            # AnswerChat would queue this and submit it under the next scope.
            self.notice_feed.snackbar.show("Wait for the current answer before asking again.")
            return
        await super().submit(text)

    def _make_cell(self, artifact):
        cell = super()._make_cell(artifact)
        layout = cell.__panel__()
        add_sheet(layout, "artifact-cell")
        if _answer_value(artifact.value):
            # panel-agents has no option to hide a cell's header, so it is found by its class.
            for row in layout.objects:
                if "artifact-cell-header" in row.css_classes:
                    row.visible = False
        return cell


def fold(text: str) -> str:
    """Return *text* lower-cased one character at a time, as find in chat_navigator.js does.

    A character whose lower case is longer, e.g. "İ", or leaves the Basic
    Multilingual Plane, stays as it is, so the text keeps its length and a
    match's offsets are those of the original on both sides. "ß" thus does
    not match "ss", nor "i" match "İ", whether the request is on the page or
    paged out above it.
    """
    out = []
    for char in text:
        lower = char.lower()
        if len(lower) == 1 and (ord(lower) > 0xFFFF) == (ord(char) > 0xFFFF):
            char = lower
        out.append(char)
    return "".join(out)


class ExploreFeed(Viewer):
    """The Explore view of a :class:`~panel_flowdash.editor.FlowDash` editor.

    Without an agent it shows every turn, projected. :meth:`attach` connects
    the Explore view's runner: the feed then shows the requests asked in the
    Explore view, its runs in full as they happen, and gets a composer for
    people who may edit the dashboard.
    """

    editor = param.Parameter(doc="The FlowDash editor whose dashboard the feed shows.")

    shown = param.Boolean(
        default=False,
        doc="""
        Whether the feed is on screen. While hidden it only records the
        agent's events, and catches up when shown.""",
    )

    docked = param.Boolean(
        default=False,
        doc="""
        Whether the feed is docked in Ask beside the dashboard or the report,
        which show the dashboard's views. A view is on screen only once, so
        the card of a dashboard node then says where its view is instead.""",
    )

    page_size = param.Integer(
        default=20,
        bounds=(1, None),
        doc="""
        How many of the latest entries the feed shows at first, and how many
        older ones each "Show earlier requests" adds. Bounding the feed keeps
        switching to Explore quick on a dashboard with a long history.""",
    )

    open_sql = param.Callable(
        default=None,
        doc="""
        Called with an answer's query and the node that runs it to open the
        query in the host's SQL editor. Without it the card's SQL tab offers
        Copy SQL only.""",
    )

    column_labels = param.Callable(
        default=None,
        doc="""
        Called with a column name to label it in words on a card's Data tab,
        returning None to keep the default, e.g. from a table's descriptions.
        Without it the editor's ``column_labels`` labels the card; this one
        overrides it.""",
    )

    #: The chat showing the feed: an ``AgentChat`` whose runs say what they did in plain words.
    chat_class: type[AnswerChat] = _FeedChat

    def __init__(self, editor: FlowDash, **params):
        super().__init__(editor=editor, **params)
        self.state = _FeedState(flush_interval=0)
        self.state.decide = self._decide
        # The runner and dashboard whose conversation the feed shows; a rebuild for another one starts anew.
        self._conversation: tuple | None = None
        # Who asked each root run, as the session knew them when it started: only they decide its requests.
        self._requesters: dict[str, str | None] = {}
        # The runner's call id of each call the feed renamed, see _own_calls.
        self._runner_calls: dict[str, str] = {}
        self.editor.param.watch(self._on_user, "user")
        # The answers' cards, by run and node, while they are shown.
        self._cards: dict[tuple[str, str], AnswerCard] = {}
        self._refreshing = False
        self._last_target: AddTarget | None | object = _UNSET
        self.snackbar = Snackbar()
        self._mount_snackbar = True
        # The composer's notices live here, so they outlast the chat, which is built anew
        # when the person's rights or the dashboard change; its docked stack shows them.
        self._notice_stack = NoticeStack()
        #: The notices above the composer, see :class:`~panel_flowdash.ui.chat_steps.ChatNotices`.
        #: A host shows a notice that isn't about one answer with
        #: ``feed.notices.show(id, ChatNotice(...), group="environment")`` and takes it
        #: away with ``feed.notices.clear(id)``, e.g. while documents are indexed.
        self.notices = ChatNotices(self._notice_stack, self._act_on_notice)
        # The dashed slot shown below the tiles while an answer's Add to this dashboard is hovered.
        self._slot: DropSlot | None = None
        self._dock_bar: pn.ui.Row | None = None
        self._mode_bar = None
        self._dock_title = None
        self.runner = None
        self.chat_turns = None
        self._protected_loaded = False
        self._protected = pn.ui.Column(
            sizing_mode="stretch_width",
            min_width=0,
            margin=0,
            styles=turn_column_styles(READING_WIDTH),
            sx={"maxHeight": "55vh", "overflowY": "auto", "overflowWrap": "anywhere"},
            css_classes=["fd-protected-turns"],
        )
        self.actions = ActionRegistry()
        self.actions.add(self._add_to_dashboard, name="add_to_dashboard")
        self.actions.add(self._show_on_dashboard, name="show_on_dashboard")
        self.actions.add(self._open_added, name="open_added")
        # The session's explorations, where the Explore view's answers are built, and how to add one.
        self.explorations = None
        self._add: t.Callable[[str, str], t.Awaitable[str]] | None = None
        self._show: t.Callable[[str], None] | None = None
        self._handover: t.Callable[[str, str, str | None], None] | None = None
        self._open_dashboard: t.Callable[[str], None] | None = None
        self._copied: t.Callable[[], None] | None = None
        self._recorded: dict[str, list[ev.Event]] = {}
        self._roots: dict[str, str] = {}
        # The dashboard open when each recorded run started; a run shows in that dashboard's feed only.
        self._run_dashboards: dict[str, str | None] = {}
        self._run_runners: dict[str, t.Any] = {}
        self._applied: list[ev.Event] = []
        # Where the cards were rendered for, docked or not: a hidden feed placed elsewhere renders them anew once shown.
        self._cards_docked = self.docked
        # The projected change lists, which may grow while their turn is open.
        self._summaries: set[str] = set()
        # The watchers of the data cards' values, by node.
        self._value_watchers: dict[str, tuple[t.Any, str, t.Callable, t.Any]] = {}
        self._published: dict[str, ev.ArtifactPublished] = {}
        self._notes: dict[str, tuple[pn.ui.Typography, t.Callable[[], dict]]] = {}
        self._unsubscribe = None
        self._pending = False
        self._chat: AgentChat | None = None
        self._chat_params: dict = {}
        self._model_chat: AgentChat | None = None
        # The chat feed's own frame, a card, restored when it leaves the dock.
        self._card_frame: dict[str, t.Any] | None = None
        self._model_watchers: list = []
        self._chat_key: tuple | None = None
        self._foreign: t.Callable[[str], bool] | None = None
        self._empty = pn.ui.Typography(
            "Ask a question to start. Each answer and the outputs it adds show here.",
            variant="body2",
            margin=m(6, 4),
            sx={"color": "text.secondary", "textAlign": "center"},
            css_classes=["explore-empty"],
        )
        self._layout = pn.Column(
            sizing_mode="stretch_both",
            margin=0,
            min_width=0,
            **sheet_params("explore-feed", css_classes=["flowdash-explore"]),
        )
        # The index of the first entry shown; None shows the latest page at the next sync.
        self._first: int | None = None
        self._hidden = 0
        # The entries paged out above the feed, and the card titles of their runs, which find searches.
        self._older: list[list[ev.Event]] = []
        self._older_titles: dict[str, list[str]] = {}
        self._earlier = pn.ui.Button(
            label="Show earlier requests",
            icon="expand_less",
            variant="text",
            size="small",
            visible=False,
            margin=m(2, 4),
            sx={"textTransform": "none", "alignSelf": "center"},
            css_classes=["explore-earlier-requests"],
        )
        self._earlier.on_click(lambda _event: self.show_earlier())
        # A chat's answers go to other dashboards, picked in dialogs built on first use.
        self._add_target_obj: AddTargetDialog | None = None
        self._maker_obj: MakeDashboardDialog | None = None
        self._make = pn.ui.Button(
            label="Make a dashboard",
            icon="dashboard_customize",
            variant="outlined",
            size="small",
            margin=0,
            sx={"textTransform": "none"},
            css_classes=["explore-make-dashboard"],
        )
        self._make.on_click(lambda _event: self.make_dashboard())
        # The dashboards made from the open chat, by its id, looked up again only after a copy.
        self._made_models: tuple[str | None, list] | None = None
        # The data chips the host offers for the chat's scope, read once per chat.
        self._offered_chips: list | None = None
        # What the chat page asks of the app: rename, delete, back, a new chat, the data chips.
        self.page_actions: dict[str, t.Callable] = {}
        # Find and the turn rail, in the chat's bar, Ask's header or above the Explore view.
        self.navigator = ChatNavigator(
            on_jump=self._scroll_to_entry,
            on_find_older=self._find_older,
            on_show_older=self._show_older_match,
        )
        self._find_bar: pn.ui.Row | None = None
        self._chat_bar = ChatBar(
            self._make,
            on_rename=self._rename_chat,
            on_menu=self._on_chat_menu,
            on_back=self._back,
            find=self.navigator,
        )
        self.inspector: InspectorSlot | None = None
        self._composer_action: Viewable | None = None
        self._on_inspector_open = self._on_inspector_close = None
        self.outline = ChatOutline(on_pick=self._show_answer)
        self.scope_chip = ScopeChip(on_change=self._set_scope)
        self._chat_column = pn.Column(
            margin=0, sizing_mode="stretch_both", css_classes=["fd-chat-column"]
        )
        self._chat_row = pn.Row(
            self._chat_column, self.outline, margin=0, sizing_mode="stretch_both"
        )
        self._trace_body = pn.Column(margin=0, sizing_mode="stretch_width")
        self._trace_obj: pn.ui.Dialog | None = None
        editor.param.watch(self._on_dashboard, "dashboard")
        editor.param.watch(self._on_surface, "surface")
        editor.param.watch(self._on_comments_offered, ["can_comment", "on_comments"])
        # The editor rebuilds its canvas when its mode changes, dropping the slot below the tiles.
        area = getattr(editor, "_canvas_area", None)
        if area is not None:
            area.param.watch(lambda _event: self._place_slot(), "objects")

    def _may_comment(self) -> bool:
        return self.editor.on_comments is not None and self.editor.can_comment

    def _on_comments_offered(self, *_events):
        for card in list(self._cards.values()):
            card.refresh()

    def _on_dashboard(self, event):
        self._protected.clear()
        self._protected_loaded = False
        switched = event.old is not None and event.old.asset_id != self._dashboard_id()
        if switched and isinstance(self._chat, AnswerChat):
            # The chat's runs are replaced by the next visible sync; until then its notices act on the old one.
            self._chat.invalidate_answer_notices()
        if self.inspector is not None and switched:
            self.close_inspector()
        self._first = None
        self._made_models = None
        self._offered_chips = None
        self._schedule()

    def _load_protected(self, exploration):
        self._protected_loaded = True
        if exploration is not None:
            count = exploration.protected_count
        else:
            # Without an agent the editor loads no chat graph, even for an offline view.
            store = self.editor.store
            if store is None:
                return
            try:
                stored = store._load_any(self._dashboard_id())
            except Exception:
                # Store plugins may raise backend-specific errors. Don't log the record.
                logger.warning("Could not load private chat markers.")
                return
            if stored is None or not self.editor._dashboard_authorized(stored, "view"):
                return
            count = len(stored.protected_turns())
        if count:
            self._protected.objects = [
                self.unavailable_turn(follow_up=index > 0) for index in range(count)
            ]
            if self.chat_turns and self.runner is not None:
                self.chat_turns.restore(self.runner._session)

    def unavailable_turn(self, *, follow_up: bool = False):
        return unavailable_turn_view(
            column_width=READING_WIDTH if self._in_chat() else None,
            follow_up=follow_up,
        )

    def show_earlier(self, to: int | None = None):
        """Add the next page of older entries above those shown, or those from entry *to* on.

        The entries shown stay as they are and the older ones go in before
        them, so the feed keeps the reader at the same entry.
        """
        if not self._first or not self.shown:
            return
        first = self._first - self.page_size
        if to is not None:
            first = min(first, to)
        self._first = max(0, first)
        timeline, cells = self.project()
        applied = self._applied
        added = len(timeline) - len(applied)
        if added < 0 or [self._key(e) for e in timeline[added:]] != [
            self._key(e) for e in applied
        ]:
            self.sync()
            return
        state = self.state
        shown = list(state.items)
        # The older runs are applied without telling the chat, then put in front of
        # the shown ones, so the chat inserts them rather than appending them.
        with param.parameterized.discard_events(state):
            state.apply_many(timeline[:added])
        known = {id(item) for item in shown}
        state.items = [*(i for i in state.items if id(i) not in known), *shown]
        state.param.trigger("runs")
        self._applied = list(timeline)
        for aid, event in cells.items():
            if aid not in self._published:
                state.apply(event)
                self._published[aid] = event
        self.sync()

    def __panel__(self):
        """Render the feed."""
        return self._layout

    @property
    def chat(self) -> AgentChat:
        """The chat showing the feed, built for the person's rights and the attached agent."""
        key = (
            self.runner is not None and not self.editor.read_only,
            self.runner,
            self._in_chat(),
            self.editor.is_report,
        )
        if self._chat is None or self._chat_key != key:
            self._chat_key = key
            if isinstance(self._chat, AnswerChat):
                # The old chat's queued question and answer notices leave the shared stack with it.
                self._chat.retire()
            # Shown by the next sync, once it holds the feed's runs and cards: added to a chat
            # already on the page, each card is a patch of its own, and under load the
            # browser can miss some of them.
            self._chat = self._build_chat(composer=key[0])
            if isinstance(self._chat, AnswerChat):
                self._chat.param.watch(self._on_scope_notice, "scope_notice")
            # The new chat may have raised its answer's notices while it was built, before the watcher.
            self.scope_chip.highlighted = getattr(self._chat, "scope_notice", False)
            self._chat.feed._chat_log.param.watch(self._sync_outline_active, "visible_range")
            self._frame_chat()
        return self._chat

    def _frame_chat(self):
        """Lay the feed flat in Ask's dock, which frames it, and as a card in the Explore view."""
        if self._chat is None:
            return
        feed = self._chat.feed
        if self._card_frame is None:
            self._card_frame = {"sx": feed.sx, "margin": feed.margin}
        # A chat page is one reading column on the page itself, unframed as in the dock.
        frame = (
            _DOCKED_FRAME if self.docked else _PAGE_FRAME if self._in_chat() else self._card_frame
        )
        feed.param.update(**frame)

    @property
    def chat_configured(self) -> bool:
        """Whether this session has an inspector or a composer action."""
        return self.inspector is not None or self._composer_action is not None

    def configure_chat(
        self,
        *,
        inspector: bool = False,
        composer_action: Viewable | None = None,
        on_open: t.Callable[[Viewable], None] | None = None,
        on_close: t.Callable[[], None] | None = None,
    ) -> None:
        """Set up optional chat controls once, when building the session.

        Pass a Panel control as *composer_action* to place it beside the scope
        chip in writable chats. With *inspector* enabled, a control or an
        answer can call :meth:`open_inspector`. *on_open* receives the view
        each time it is shown or replaced. *on_close* runs after the view is
        removed, including when leaving the chat or ending the session.
        """
        if not inspector:
            if on_open is not None or on_close is not None:
                raise ValueError("on_open and on_close require inspector=True.")
            if composer_action is None:
                return
        if self.chat_configured:
            raise RuntimeError("Chat controls are already configured for this session.")
        if inspector:
            self.inspector = InspectorSlot(anchor="split", sizing_mode="stretch_both")
            # Keep both children mounted even while closed. Moving the feed from a
            # row into a split would re-create the composer and reset the chat log.
            self.inspector.split = HSplit(
                self._chat_row,
                self.inspector,
                sizes=(62, 38),
                min_size=(420, 300),
                sizing_mode="stretch_both",
                margin=0,
                **sheet_params("split-gutter", "chat-split", css_classes=["fd-chat-split"]),
            )
            self._on_inspector_open = on_open
            self._on_inspector_close = on_close
        if composer_action is not None:
            self._composer_action = ComposerAction(control=composer_action, margin=0)
        doc = pn.state.curdoc
        if doc is not None and doc.session_context is not None:
            ref = weakref.ref(self)

            def destroyed(session_context):
                if (feed := ref()) is not None:
                    feed._end_chat_session()

            doc.on_session_destroyed(destroyed)
        if self._in_chat() and self._chat is not None and not self.chat.readonly:
            self.chat.footer_lead = self._chat_footer()
        if self.shown:
            self.sync()

    def _chat_footer(self):
        lead = [self.scope_chip]
        if self._composer_action is not None:
            lead.append(self._composer_action)
        return lead

    @pn.io.hold()
    def open_inspector(
        self,
        content: Viewable,
        *,
        title: str = "Details",
        caption: str = "",
        actions: t.Sequence[InspectorAction] = (),
    ) -> None:
        """Show a Panel view in the inspector; the page decides where it goes by its width.

        In a chat it is a column beside the chat when there is room, otherwise
        an overlay or, on a phone, a full-screen sheet. In the dock it opens
        beside the dock, and on the full-page Explore view of a dashboard or
        report as an overlay or a phone's sheet.
        """
        inspector = self.inspector
        if inspector is None or not self.shown:
            return
        if self._in_chat():
            self._anchor_inspector("split")
        elif self.docked:
            self._anchor_inspector("dock")
        elif self.editor.surface == "explore":
            self._anchor_inspector("page")
        else:
            return
        self.outline.folded = True
        inspector.show(
            content, title=title, caption=caption, actions=actions, on_close=self._inspector_left
        )
        if self._on_inspector_open is not None:
            self._on_inspector_open(content)

    def _anchor_inspector(self, anchor: str):
        inspector = self.inspector
        if inspector.anchor == anchor:
            return
        # Outside a chat it only overlays, so it takes no room in the feed's column.
        if anchor in ("dock", "page"):
            inspector.param.update(anchor=anchor, sizing_mode="fixed", width=0, height=0)
        else:
            inspector.param.update(anchor=anchor, sizing_mode="stretch_both")
        self.sync()

    def _inspector_left(self):
        # Also called when another view replaces this one, while it stays open.
        if self.inspector is None or self.inspector.opened:
            return
        self.outline.folded = False
        if self._on_inspector_close is not None:
            self._on_inspector_close()

    def close_inspector(self) -> None:
        """Forget the current view and restore the chat outline."""
        if self.inspector is not None:
            self.inspector.close()

    def _end_chat_session(self):
        try:
            self.close_inspector()
        finally:
            self.inspector = self._composer_action = None
            self._on_inspector_open = self._on_inspector_close = None
            if self._chat is not None and self._chat.footer_lead:
                self._chat.footer_lead = [self.scope_chip]

    def _build_chat(self, composer: bool) -> AgentChat:
        params: dict[str, t.Any] = {}
        in_chat = self._in_chat()
        # Every approval shows as the chat's card, deciding or not, so a read-only
        # feed shows what waits without buttons.
        params["approval_factory"] = partial(
            self._approval, read_only=not composer, docked=composer
        )
        if composer:
            params.update(
                runner=self.runner,
                can_answer=self._may_answer,
                answer_notices=self.notices,
                placeholder="Ask a follow-up…"
                if in_chat
                else "Ask a question about this report…"
                if self.editor.is_report
                else "Ask a question about this dashboard…",
                **self._chat_params,
            )
            if in_chat:
                params["footer_lead"] = self._chat_footer()
        # As in the assistant's chat: questions as bubbles on the right, no avatars or names.
        # A chat reads as one column; a dashboard's Explore keeps its cards' full width.
        message_params: dict[str, t.Any] = {"show_avatar": False, "show_user": False}
        if in_chat:
            message_params.update(max_width=READING_WIDTH, align="center")
        params.update(user_placement="right", message_params=message_params)
        from panel_flowdash.agent.chrome import TOOL_LABELS
        from panel_flowdash.agent.steps import mark_refusals

        mark_refusals(self.state)
        chat = self.chat_class(
            self.state,
            on_trace=self._open_trace,
            on_notice_action=self._notice_action,
            notice_feed=self,
            on_show_sql=self._show_sql,
            column_width=READING_WIDTH if in_chat else None,
            layout="document",
            readonly=not composer,
            user="You",
            tool_labels=TOOL_LABELS,
            # The feed renders every entry it holds, at most a few pages: a window of
            # rendered entries that shifts as one is added re-renders the feed and
            # loses the reader's place.
            feed_params={"load_buffer": FEED_LOAD_BUFFER, **_FEED_PARAMS},
            avatars={EARLIER_AGENT: "📊"},
            inline_artifacts=lambda artifact: (
                artifact.kind in NODE_KINDS.values() or artifact.kind == EARLIER_KIND
            ),
            cell_renderer=self._render,
            action_registry=self.actions,
            artifact_actions=[
                *(
                    ArtifactAction(
                        "add_to_dashboard",
                        label,
                        icon="add",
                        arguments=partial(self._placement_in, target),
                        done=partial(self._placed_in, target),
                    )
                    for target, label in ADD_LABELS.items()
                ),
                ArtifactAction(
                    "show_on_dashboard",
                    "Show",
                    icon="visibility",
                    arguments=self._showable,
                ),
                *(
                    ArtifactAction(
                        "open_added",
                        label,
                        icon="open_in_new",
                        arguments=partial(self._openable_as, kind),
                    )
                    for kind, label in OPEN_LABELS.items()
                ),
            ],
            **params,
        )
        if composer:
            chat.notices.source = self._notice_stack
            self._follow_model(chat)
            widget = chat.feed.active_widget
            add_sheet(widget, "composer")
            if chat.pending_dock is not None:
                # The dock decides as the person this session asks for, whatever the browser session says.
                chat.pending_dock.user = self.editor.user
        return chat

    def model_options(self) -> tuple[list, str | None, t.Any]:
        """Return the models offered, the model picked now and how the pick is remembered.

        These are what the feed's composer offers, for another composer
        asking the same runner, such as the Ask landing's.
        """
        params = self._chat_params
        model_id = params.get("model_id")
        if self._model_chat is not None and getattr(self._model_chat, "model_id", None):
            model_id = self._model_chat.model_id
        return list(params.get("models") or []), model_id, params.get("remember_model")

    @property
    def model_actions(self) -> list[dict[str, t.Any]]:
        """The entries below the models in the composer's model menu, for another composer such as Ask's."""
        return list(self._chat_params.get("model_actions") or [])

    def set_chat_params(self, chat_params: dict, model_chat: AgentChat | None = None):
        """Offer the composer the models in *chat_params* from now on, e.g. after an admin changed them.

        *model_chat* is another chat whose pick the composer shares, as in `attach`.
        """
        self._chat_params = dict(chat_params)
        self._model_chat = model_chat
        chat = self._chat
        if chat is None or not self._chat_key[0]:
            return
        names = ("models", "model_id", "remember_model", "model_actions")
        chat.param.update(
            {name: chat_params.get(name, chat.param[name].default) for name in names}
        )
        self._follow_model(chat)

    def _follow_model(self, chat: AgentChat):
        """Keep the composer's picked model and the drawer chat's the same, so both ask the same model."""
        for obj, watcher in self._model_watchers:
            obj.param.unwatch(watcher)
        self._model_watchers = []
        other = self._model_chat
        if other is None or "model_id" not in chat.param:
            return
        if other.model_id is not None:
            chat.model_id = other.model_id

        def follow(source, target):
            def sync(event):
                if target.model_id != event.new:
                    target.model_id = event.new

            return source, source.param.watch(sync, "model_id")

        self._model_watchers = [follow(chat, other), follow(other, chat)]

    def show_waiting(self, waiting: str | None):
        """Say that the question asked waits for *waiting*, e.g. "the assistant's edit", or stop saying it."""
        if waiting is None:
            self.notices.clear(WAITING_NOTICE)
            return
        self.notices.show(
            WAITING_NOTICE,
            ChatNotice("info", f"Waiting for {waiting} to finish…", icon="hourglass_empty"),
            dismissible=False,
        )

    def _act_on_notice(self, action, run_id: str | None, picked=None):
        if isinstance(self._chat, AnswerChat):
            self._chat.notice_action(action, run_id, picked)
        else:
            self._notice_action(action, run_id, picked)

    def _approval(self, request, state, read_only: bool = False, docked: bool = False):
        """Show an approval of the feed as the chat's card, deciding through the feed.

        Only the person who asked the run decides its approvals, and only
        where they may ask; anyone else, and anyone on a *read_only* feed,
        sees what waits without the decision controls. A *docked* card
        leaves its user to the dock, which sets who decides.
        """
        return ChatApprovalCard(
            request=request,
            state=state,
            you=None if docked else self.editor.user,
            asked_by=self._requester(request.run_id),
            read_only=read_only or self.editor.read_only,
            attachments=self._attachment_title,
        )

    def _requester(self, run_id: str | None) -> str | None:
        """Who asked the run *run_id*, or None when the feed did not see it start."""
        return self._requesters.get(self._roots.get(run_id, run_id))

    def _may_answer(self, request, user) -> bool:
        requester = self._requester(request.run_id)
        return not self.editor.read_only and requester is not None and user == requester

    def _on_user(self, event):
        dock = self._chat.pending_dock if self._chat is not None else None
        if dock is not None:
            # The dock builds its cards anew for the new user, who may not decide what the old one could.
            dock.user = event.new

    def _decide(self, kind: str, tool_call_id: str, **decision):
        """Hand a decision taken on the feed's copy of a request to the runner's own request.

        The dock and the cards decide only the request they show, as the
        person using the session; the runner must still wait on that same
        call of that run, asked by that person.
        """
        runner = self.runner
        approval = kind == "approval"
        shown = (self.state.approvals if approval else self.state.questions).get(tool_call_id)
        if runner is None or shown is None or shown.status != "pending":
            raise ValueError(_STALE_REQUEST)
        if self.editor.read_only:
            raise PermissionError("You can only view this dashboard, so you cannot decide this.")
        user = self.editor.user
        if decision.get("user") != user or not self._may_answer(shown, user):
            raise PermissionError("Only the person who asked can decide this.")
        root = self._roots.get(shown.run_id, shown.run_id)
        if (
            self._run_runners.get(root) is not runner
            or self._run_dashboards.get(root) != self._dashboard_id()
        ):
            raise ValueError(_STALE_REQUEST)
        decision["user"] = user
        source = runner.state
        tool_call_id = self._runner_calls.get(tool_call_id, tool_call_id)
        request = (source.approvals if approval else source.questions).get(tool_call_id)
        if request is None or not _same_request(kind, shown, request):
            raise ValueError(_STALE_REQUEST)
        try:
            if approval:
                source.resolve_approval(tool_call_id, **decision)
            elif kind == "answer":
                source.answer_question(tool_call_id, **decision)
            else:
                source.cancel_question(tool_call_id, **decision)
        except ValueError as error:
            # The runner's message may quote the arguments; the card only says what to do.
            invalid = str(error).startswith("Invalid")
            raise ValueError(
                "The changed arguments are not valid for this step." if invalid else _STALE_REQUEST
            ) from None
        # The runner's event reaches the feed through its subscription; shown now rather than after the coalescing.
        self.sync()

    def _attachment_title(self, value: str) -> str | None:
        """Return the title of the answer card *value* names, by its node's id or name."""
        names = {}
        exploration = self._exploration() if self.explorations is not None else None
        if exploration is not None:
            names = self._names(exploration.editor)
        for (_run, node), card in self._cards.items():
            if value in (node, names.get(node)):
                return card.title or None
        return None

    def attach(
        self,
        runner,
        chat_params: dict | None = None,
        model_chat: AgentChat | None = None,
        foreign: t.Callable[[str], bool] | None = None,
        explorations: t.Any = None,
        add: t.Callable[[str, str], t.Awaitable[str]] | None = None,
        show: t.Callable[[str], None] | None = None,
        handover: t.Callable[[str, str, str | None], None] | None = None,
        open_dashboard: t.Callable[[str], None] | None = None,
        copied: t.Callable[[], None] | None = None,
    ):
        """Ask the Explore view's agent *runner* (a panel-agents ``AgentRunner``) and show its runs.

        *chat_params* are passed to the composer's chat, e.g. the models a
        person may pick from, and *model_chat* is another chat, such as the
        drawer's, whose picked model the composer shares. *foreign* tells
        whether a run id is another runner's, which the feed then never
        counts as asked in Explore, whatever the id looks like.

        *explorations* is the session's
        :class:`~panel_flowdash.agent.exploration.ExplorationOps`, where the
        runner builds its answers; their cards show the exploration's nodes.
        *add* is awaited with a run and one of its answer nodes to add the
        answer to the dashboard, returning the node's name there, and *show*
        shows a dashboard node, e.g. an answer once added. *handover* is
        called with a node added from a card in view mode, which switched to
        edit mode, the surface it was added from and the revision of the
        canvas before, if it had no unsaved changes then, to show the node
        and hand it to Ask; without it *show* shows it.

        In a chat, *open_dashboard* opens a dashboard by id, one an answer
        was copied onto, and *copied* is called after each copy, e.g. to
        list a new dashboard.
        """
        self._foreign = foreign
        self._open_dashboard = open_dashboard
        self._copied = copied
        self.explorations = explorations
        self._add = add
        self._show = show
        self._handover = handover
        if self._unsubscribe is not None:
            self._unsubscribe()
        self._chat_params = dict(chat_params or {})
        self._model_chat = model_chat
        self.runner = runner
        self.state.source = runner.state
        self._unsubscribe = runner.state.subscribe(self._on_event)
        if self.shown:
            self.sync()

    @param.depends("docked", watch=True)
    def _on_docked(self):
        self._frame_chat()
        self._place_slot()
        # The cards rendered for the other placement show or leave out the dashboard's
        # views, so they are rendered anew, now or once the feed is shown.
        if self.shown:
            self.sync()

    def _on_surface(self, _event):
        # A docked card says whether its view is on the dashboard beside it or not.
        if self.shown and self.docked:
            self.refresh()

    @param.depends("shown", watch=True)
    def _on_shown(self):
        if not self.shown and self.inspector is not None:
            self.close_inspector()
        # Hidden cards stop following their nodes' values and catch up when shown again.
        for instance_id in list(self._value_watchers):
            if self.shown:
                self._watch_value(instance_id)
            else:
                self._unwatch_value(instance_id, forget=False)
        if self.shown:
            self.chat  # noqa: B018
            self.sync()
        elif self.chat_turns and self._in_chat():
            self.chat_turns.hide_restored()
            self._protected_loaded = False

    def _dashboard_id(self) -> str | None:
        dashboard = self.editor.dashboard
        return dashboard.asset_id if dashboard is not None else None

    # ------------------------------------------------------------------
    # The agent session's events
    # ------------------------------------------------------------------

    def _on_event(self, event: ev.Event):
        if isinstance(event, _ARTIFACT_EVENTS) or event.run_id is None:
            return
        run_id = event.run_id
        if isinstance(event, ev.RunStarted) and event.parent_run_id is not None:
            self._roots[run_id] = self._roots.get(event.parent_run_id, event.parent_run_id)
        elif isinstance(event, ev.RunStarted):
            self._requesters.setdefault(run_id, self.editor.user)
        elif isinstance(event, ev.ApprovalResolved) and isinstance(self._chat, _FeedChat):
            self._chat.on_source_decision(event, self.runner.state)
        root = self._roots.get(run_id, run_id)
        if root not in self._recorded:
            self._run_dashboards[root] = self._dashboard_id()
            self._run_runners[root] = self.runner
        self._recorded.setdefault(root, []).append(event)
        self._schedule()

    def _schedule(self, *_events):
        if not self.shown or self._pending:
            return
        doc = pn.state.curdoc
        if doc is None or doc.session_context is None:
            self.sync()
            return
        self._pending = True

        def run():
            self._pending = False
            self.sync()

        doc.add_timeout_callback(run, _COALESCE_MS)

    # ------------------------------------------------------------------
    # The projection
    # ------------------------------------------------------------------

    def _items(self, editor: FlowDash | None = None) -> dict[str, dict]:
        return {item["instance_id"]: item for item in (editor or self.editor)._tile_items}

    def _names(self, editor: FlowDash | None = None) -> dict[str, str]:
        from panel_flowdash.agent.yaml_format import node_names

        return node_names((editor or self.editor)._tile_items)

    def _shown_names(self, editor: FlowDash | None = None) -> dict[str, str]:
        """Return the node names cards show, leaving unnamed the nodes the person may not use."""
        editor = editor or self.editor
        return {
            instance_id: RESTRICTED_TITLE if editor._node_restricted(instance_id) else name
            for instance_id, name in self._names(editor).items()
        }

    def _exploration(self):
        """Return the open dashboard's exploration, if the session has made one.

        A chat's is made when it is shown, since it holds the chat's stored answers.
        """
        if self.explorations is None:
            return None
        if self._in_chat():
            return self.explorations.exploration()
        return self.explorations.explorations().get(self._dashboard_id())

    def _asked_here(self, turn: AssetTurn) -> bool:
        """Whether *turn* is a request asked in the Explore view, in this session or earlier."""
        run = turn.run
        if run is None:
            return False
        if run in self._recorded or run in self._roots:
            return True
        if self._foreign is not None and self._foreign(run):
            return False
        return is_explore_run(run)

    def project(self) -> tuple[list[ev.Event], dict[str, ev.ArtifactPublished]]:
        """Return the feed's runs as events, oldest first, and its cards by artifact id.

        With an Explore agent attached the feed holds the Explore view's own
        requests only; without one it is the record of every turn.
        """
        editor = self.editor
        turns = [turn for turn in editor.turns if turn.status != "pending"]
        asking = self.runner is not None
        others: list[AssetTurn] = []
        if asking:
            # The dashboard's other turns, from the assistant, by hand or asked here before
            # Explore had its own agent, are kept in a collapsed entry at the top.
            others = [turn for turn in turns if not self._asked_here(turn)]
            turns = [turn for turn in turns if self._asked_here(turn)]
        self._summaries = set()
        names = self._shown_names()
        items = self._items()
        made: dict[str, list[str]] = {}
        earlier = []
        known = {turn.id for turn in turns}
        for instance_id in items:
            origin = editor.node_origin(instance_id)
            if origin in known:
                made.setdefault(origin, []).append(instance_id)
            elif not asking or origin not in {turn.id for turn in others}:
                earlier.append(instance_id)
        entries: list[tuple[float, list[ev.Event]]] = []
        cells: dict[str, ev.ArtifactPublished] = {}
        if asking and (others or earlier):
            entries.append((float("-inf"), self._history_run(others, earlier)))
            cells[f"{_EARLIER_RUN}:nodes"] = ev.ArtifactPublished(
                artifact_id=f"{_EARLIER_RUN}:nodes",
                value={"nodes": earlier, "turns": [turn.id for turn in others]},
                kind=EARLIER_KIND,
                title=HISTORY_TITLE,
                run_id=_EARLIER_RUN,
                timestamp=0.0,
            )
        elif earlier:
            entries.append((float("-inf"), self._earlier_run(earlier)))
            cells[f"{_EARLIER_RUN}:nodes"] = ev.ArtifactPublished(
                artifact_id=f"{_EARLIER_RUN}:nodes",
                value={"nodes": earlier},
                kind=EARLIER_KIND,
                title=EARLIER_TITLE,
                run_id=_EARLIER_RUN,
                timestamp=0.0,
            )
        asset_id = self._dashboard_id()
        recorded = {
            run_id: events
            for run_id, events in self._recorded.items()
            if self._run_dashboards.get(run_id) == asset_id
        }
        exploration = self._exploration()
        placed = set()
        for turn in turns:
            if self.explorations is not None and turn.run in recorded:
                # This session's answers are cards of its exploration; a dashboard turn of one
                # of its runs is an answer added to the dashboard, which its card says.
                continue
            if turn.run is not None and turn.run in recorded and turn.run not in placed:
                run_id = turn.run
                placed.add(run_id)
                events = recorded[run_id]
                entries.append((events[0].timestamp, list(events)))
            else:
                run_id = f"turn-{turn.id}"
                entries.append((_turn_time(turn), self._projected_run(turn, run_id)))
            for instance_id in made.get(turn.id, ()):
                item = items[instance_id]
                kind = self._kind(item)
                cells[f"node:{instance_id}"] = ev.ArtifactPublished(
                    artifact_id=f"node:{instance_id}",
                    value={"node": instance_id},
                    kind=kind,
                    title=names.get(instance_id, instance_id),
                    metadata={"turn": turn.id},
                    run_id=run_id,
                    timestamp=_turn_time(turn),
                )
        if exploration is not None and exploration.chat:
            recorded = {**self._stored_runs(exploration, recorded), **recorded}
        for run_id, events in recorded.items():
            if run_id not in placed:
                entries.append((events[0].timestamp, list(events)))
            if self.explorations is not None:
                cells.update(self._answer_cells(exploration, run_id, events))
        entries.sort(key=lambda entry: entry[0])
        # The collapsed entry of the turns made outside Explore stays at the top whatever is paged.
        pinned = entries[:1] if asking and entries and entries[0][0] == float("-inf") else []
        entries = entries[len(pinned) :]
        # Only the latest page and the pages asked for since are shown.
        if self._first is None:
            self._first = max(0, len(entries) - self.page_size)
        self._first = min(self._first, max(0, len(entries) - 1))
        self._hidden = self._first
        self._older = [events for _, events in entries[: self._first]]
        older_runs = {
            e.run_id for events in self._older for e in events if isinstance(e, ev.RunStarted)
        }
        self._older_titles = {}
        for event in cells.values():
            value = event.value or {}
            if event.run_id in older_runs and "exploration" in value:
                title = self._card_title(exploration, value["exploration"], value.get("node"))
                if title:
                    self._older_titles.setdefault(event.run_id, []).append(title)
        entries = pinned + entries[self._first :]
        shown = {
            event.run_id
            for _, events in entries
            for event in events
            if isinstance(event, ev.RunStarted)
        }
        cells = {aid: event for aid, event in cells.items() if event.run_id in shown}
        return self._own_calls(event for _, events in entries for event in events), cells

    def _own_calls(self, events: t.Iterable[ev.Event]) -> list[ev.Event]:
        """Give each call a later run shown makes under an earlier shown run's call id an id of its own.

        The feed holds the runs it shows in one state, which keeps a call id's
        first request, so a later run's request under that id would never show.
        Only the runner's own id is decided, see ``_decide``.
        """
        projected, owners = [], {}
        for event in events:
            call_id = getattr(event, "tool_call_id", None)
            if call_id is not None and event.run_id is not None:
                owner = owners.setdefault(call_id, event.run_id)
                if owner != event.run_id:
                    own = f"{call_id}@{event.run_id}"
                    self._runner_calls[own] = call_id
                    event = dataclasses.replace(event, tool_call_id=own)
            projected.append(event)
        return projected

    def _answer_cells(
        self, exploration, run_id: str, events: list[ev.Event]
    ) -> dict[str, ev.ArtifactPublished]:
        """Return a card for each answer of a finished run: each node it made that none of its others read.

        The answers are those the session recorded when the run ended, so a
        card stays when its nodes are gone, e.g. pruned or after opening
        another dashboard.
        """
        if not any(
            isinstance(e, (ev.RunFinished, ev.RunError)) and e.run_id == run_id for e in events
        ):
            return {}
        live = self._items(exploration.editor) if exploration is not None else {}
        cells = {}
        for answer in self.explorations.answers(self._dashboard_id(), run_id):
            node = answer.node
            artifact_id = f"explore:{run_id}:{node}"
            item = live.get(node) or {"instance_id": node, "component_id": answer.component}
            editor = exploration.editor if node in live else self.editor
            cells[artifact_id] = ev.ArtifactPublished(
                artifact_id=artifact_id,
                value={"exploration": run_id, "node": node},
                kind=self._kind(item, editor),
                title=answer.title,
                run_id=run_id,
                timestamp=events[0].timestamp,
            )
        return cells

    def _stored_runs(
        self, exploration, recorded: dict[str, list[ev.Event]]
    ) -> dict[str, list[ev.Event]]:
        """Return the runs a chat stored that this session did not ask, as their questions.

        Their answers are the chat's stored nodes, rebuilt in its exploration.
        """
        first: dict[str, AssetTurn] = {}
        for turn in exploration.editor.turns:
            if turn.run is not None and turn.run not in recorded and turn.status != "pending":
                first.setdefault(turn.run, turn)
        runs = {}
        for run_id, turn in first.items():
            at = _turn_time(turn)
            events: list[ev.Event] = [ev.RunStarted(run_id=run_id, agent_name="Ask", timestamp=at)]
            if turn.question:
                events += _message(run_id, "q", "user", turn.question, at)
            if turn.summary and not self.editor.run_redacted(turn.run):
                for index, label in enumerate(_summary_labels(turn.summary)):
                    call_id = f"{run_id}-step-{index}"
                    events.extend(
                        [
                            ev.ToolCallStart(
                                tool_call_id=call_id,
                                tool_name=STORED_STEP_TOOL,
                                run_id=run_id,
                                timestamp=at,
                            ),
                            ev.ToolCallArgs(
                                tool_call_id=call_id,
                                delta=json.dumps({"label": label}),
                                run_id=run_id,
                                timestamp=at,
                            ),
                            ev.ToolCallEnd(
                                tool_call_id=call_id,
                                run_id=run_id,
                                timestamp=at,
                            ),
                            ev.ToolCallResult(
                                tool_call_id=call_id,
                                content="",
                                run_id=run_id,
                                timestamp=at,
                            ),
                        ]
                    )
            events.append(ev.RunFinished(run_id=run_id, timestamp=at))
            runs[run_id] = events
        return runs

    def _older_matches(self, query: str) -> list[int]:
        """Return the indices of the paged-out entries whose messages or card titles contain *query*.

        Only what the feed would show once the entries are paged in is
        searched, i.e. the same projection, and it never leaves the server.
        It matches as find does on the page, see :func:`fold`.
        """
        query = fold(query.strip())
        if not query:
            return []
        found = []
        for i, events in enumerate(self._older):
            texts: dict[str, str] = {}
            for event in events:
                if isinstance(event, ev.TextMessageContent):
                    texts[event.message_id] = texts.get(event.message_id, "") + event.delta
            parts = list(texts.values())
            for event in events:
                if isinstance(event, ev.RunStarted):
                    parts += self._older_titles.get(event.run_id, ())
            if any(query in fold(part) for part in parts):
                found.append(i)
        return found

    def _older_questions(self) -> int:
        """Return how many of the paged-out entries ask a question."""
        return sum(
            any(isinstance(e, ev.TextMessageStart) and e.role == "user" for e in events)
            for events in self._older
        )

    def _find_older(self, query: str) -> int:
        """Return how many paged-out entries match *query*."""
        return len(self._older_matches(query))

    def _show_older_match(self, query: str) -> int:
        """Page in the entries from the latest paged-out one matching *query* on.

        Returns how many questions came in ahead of the matching entry, as
        the page also holds the entries before it when it is wider than that.
        """
        found = self._older_matches(query)
        if not found:
            return 0
        target = found[-1]
        start = max(0, min(self._first - self.page_size, target))
        ahead = sum(
            any(isinstance(e, ev.TextMessageStart) and e.role == "user" for e in events)
            for events in self._older[start:target]
        )
        self.show_earlier(to=target)
        return ahead

    def _earlier_run(self, earlier: list[str]) -> list[ev.Event]:
        count = len(earlier)
        text = (
            f"This dashboard came with {count} output{'s' * (count != 1)}. "
            "Open one to see it here."
        )
        return [
            ev.RunStarted(run_id=_EARLIER_RUN, agent_name=EARLIER_AGENT, timestamp=0.0),
            *_message(_EARLIER_RUN, "a", "assistant", text, 0.0),
            ev.RunFinished(run_id=_EARLIER_RUN, timestamp=0.0),
        ]

    def _history_run(self, others: list[AssetTurn], nodes: list[str]) -> list[ev.Event]:
        parts = []
        if others:
            n = len(others)
            parts.append(
                f"{n} earlier request{'s' * (n != 1)} and edit{'s' * (n != 1)} made outside Explore"
            )
        if nodes:
            n = len(nodes)
            parts.append(f"{n} output{'s' * (n != 1)} it came with")
        text = f"This dashboard has {' and '.join(parts)}. Show them to see each one here."
        self._summaries.add(f"{_EARLIER_RUN}-a")
        return [
            ev.RunStarted(run_id=_EARLIER_RUN, agent_name=EARLIER_AGENT, timestamp=0.0),
            *_message(_EARLIER_RUN, "a", "assistant", text, 0.0),
            ev.RunFinished(run_id=_EARLIER_RUN, timestamp=0.0),
        ]

    def _turn_text(self, turn: AssetTurn) -> str:
        """Describe an earlier turn for the collapsed history: who, what was asked, what changed."""
        redacted = (
            self.editor.run_redacted(turn.run) if turn.actor == "agent" else self.editor.read_only
        )
        who = "Ask" if turn.actor == "agent" else "Edited by hand"
        head = f"**{who}**"
        if turn.actor == "agent" and turn.question and not redacted:
            head += f": {escape_markdown(turn.question)}"
        changes = (
            _change_list(turn.summary)
            if turn.summary and not redacted
            else "- Changed the dashboard."
        )
        return f"{head}\n\n{changes}"

    def _projected_run(self, turn: AssetTurn, run_id: str) -> list[ev.Event]:
        at = _turn_time(turn)
        redacted = (
            self.editor.run_redacted(turn.run) if turn.actor == "agent" else self.editor.read_only
        )
        events: list[ev.Event] = []
        if turn.actor == "agent":
            events.append(ev.RunStarted(run_id=run_id, agent_name="Ask", timestamp=at))
            if turn.question and not redacted:
                events += _message(run_id, "q", "user", turn.question, at)
        else:
            events.append(ev.RunStarted(run_id=run_id, agent_name="Edited by hand", timestamp=at))
        answer = (
            _change_list(turn.summary)
            if turn.summary and not redacted
            else "Changed the dashboard."
        )
        self._summaries.add(f"{run_id}-a")
        events += _message(run_id, "a", "assistant", answer, at)
        events.append(ev.RunFinished(run_id=run_id, timestamp=at))
        return events

    def sync(self):
        """Bring the feed up to date with the dashboard's turns and the agent's runs.

        New runs and cards are appended, a turn's change list that grew is
        updated in place, and a card whose node changed kind gets a new
        version. Only when what was shown no longer holds, e.g. after an undo
        removed turns or nodes, is the feed rebuilt.
        """
        if not self.shown:
            return
        exploration = self._exploration()
        if exploration is not None:
            exploration.sync()
        timeline, cells = self.project()
        applied = self._applied
        prefix = timeline[: len(applied)]
        if (
            self._cards_docked != self.docked
            or [self._key(e) for e in prefix] != [self._key(e) for e in applied]
            or any(aid not in cells for aid in self._published)
        ):
            self._rebuild(timeline, cells)
        else:
            self._conversation = self._conversation_key()
            for i, (old, new) in enumerate(zip(applied, prefix, strict=True)):
                if old != new:
                    # A projected change list grew; its message is ours, so it is changed in place.
                    self.state.messages[new.message_id].content = new.delta
                    applied[i] = new
            tail = timeline[len(applied) :]
            self.state.apply_many(tail)
            applied.extend(tail)
            for aid, event in cells.items():
                if self._published.get(aid) != event:
                    self.state.apply(event)
                    self._published[aid] = event
        if isinstance(self._chat, AnswerChat):
            self._chat.reconcile_answer_notices()
        hidden = self._hidden
        self.navigator.earlier = self._older_questions()
        self._earlier.param.update(
            visible=bool(hidden),
            label=f"Show earlier requests ({hidden} more)" if hidden else "Show earlier requests",
        )
        content = [self._earlier, self.chat] if (timeline or self._chat_key[0]) else [self._empty]
        if self.chat_turns is not None:
            slot = self.chat_turns.slots["explore"]
            slot.styles = turn_column_styles(READING_WIDTH if self._in_chat() else None)
            content.insert(0, slot)
        if self._in_chat():
            if not self._protected_loaded:
                self._load_protected(exploration)
            if self._protected.objects:
                content.insert(0, self._protected)
            column = list(content)
            if list(self._chat_column.objects) != column:
                self._chat_column.objects = column
            content = [
                self._chat_bar,
                self.inspector.split if self.inspector is not None else self._chat_row,
                *(d.dialog for d in (self._add_target_obj, self._maker_obj) if d is not None),
            ]
        if not self._in_chat():
            if self.editor.assistant:
                if self._mode_bar is None:
                    self._mode_bar = ask_mode_bar(self.editor, editing=False)
                content = [self._mode_bar, *content]
            if self.docked:
                content = [self._dock_header(), *content]
            else:
                content = [self._explore_find_bar(), *content]
            if self.inspector is not None and self.inspector.anchor in ("dock", "page"):
                content.append(self.inspector)
        self.navigator.main_view = not self.docked
        if self._trace_obj is not None:
            content.append(self._trace_obj)
        if self._mount_snackbar:
            content.append(self.snackbar)
        # The layout holds what a Viewer renders, so compare against that or every sync re-renders.
        content = [obj.__panel__() if isinstance(obj, Viewer) else obj for obj in content]
        if list(self._layout.objects) != content:
            self._layout.objects = content
        self.refresh()

    @property
    def add_target(self) -> AddTargetDialog:
        """The dialog asking where a chat's answer goes, built on first use."""
        if self._add_target_obj is None:
            self._add_target_obj = AddTargetDialog(
                lambda: self.explorations, self._open_copy, on_done=self._after_copy
            )
            self._mount(self._add_target_obj.dialog, chat_only=True)
        return self._add_target_obj

    @property
    def maker(self) -> MakeDashboardDialog:
        """The dialog making a dashboard or report from a chat's answers, built on first use."""
        if self._maker_obj is None:
            self._maker_obj = MakeDashboardDialog(
                lambda: self.explorations, self._open_copy, on_done=self._after_copy
            )
            self._mount(self._maker_obj.dialog, chat_only=True)
        return self._maker_obj

    @property
    def _trace(self) -> pn.ui.Dialog:
        """The dialog showing an answer's trace, built on first use."""
        if self._trace_obj is None:
            self._trace_obj = make_dialog(
                self._trace_body,
                title="The trace of this answer",
                size="large",
                focus=False,
                close_on_click=True,
                css_classes=["fd-answer-trace"],
            )
            self._mount(self._trace_obj)
        return self._trace_obj

    def _mount(self, dialog, chat_only: bool = False) -> None:
        """Add a dialog built after the layout was arranged, where `sync` would have put it."""
        if (not chat_only or self._in_chat()) and dialog not in self._layout.objects:
            self._layout.append(dialog)

    def use_snackbar(self, snackbar: Snackbar) -> None:
        """Share a host-mounted *snackbar* instead of mounting a second one inside the feed."""
        self.snackbar = snackbar
        self._mount_snackbar = False
        if any(isinstance(obj, Snackbar) for obj in self._layout.objects):
            self._layout.objects = [
                obj for obj in self._layout.objects if not isinstance(obj, Snackbar)
            ]

    def _key(self, event: ev.Event):
        """Return what must match for an applied event to stand; a projected change list may grow."""
        if isinstance(event, ev.TextMessageContent) and event.message_id in self._summaries:
            return ("summary", event.message_id)
        return event

    def _conversation_key(self) -> tuple:
        return (id(self.runner), self._dashboard_id())

    def _rebuild(self, timeline: list[ev.Event], cells: dict[str, ev.ArtifactPublished]):
        self._notes.clear()
        self._cards.clear()
        self._release_values()
        conversation = self._conversation_key()
        if conversation == self._conversation:
            self.state.redraw([*timeline, *cells.values()])
            if isinstance(self._chat, _FeedChat):
                self._chat._update_running()
        else:
            self._conversation = conversation
            self.state.reset()
            self.state.apply_many([*timeline, *cells.values()])
        self._applied = list(timeline)
        self._published = dict(cells)
        self._cards_docked = self.docked

    def refresh(self):
        """Update what the cards say about their nodes: changed later, on the dashboard."""
        for note, describe in list(self._notes.values()):
            note.param.update(**_escaped_note(describe()))
        if self._chat is not None:
            self._chat.refresh_actions()
        # The cards share the chat's last target, looked up once per refresh.
        self._refreshing = True
        try:
            for card in list(self._cards.values()):
                card.refresh()
        finally:
            self._refreshing = False
            self._last_target = _UNSET
        self._place_slot()
        self._refresh_chat_bar()

    # ------------------------------------------------------------------
    # The cards
    # ------------------------------------------------------------------

    def _note(self, instance_id: str) -> dict[str, t.Any]:
        editor = self.editor
        if instance_id not in self._items():
            return {"object": "Removed from the dashboard.", "visible": True}
        later = editor.later_turns(instance_id)
        if not later:
            return {"object": "", "visible": False}
        from panel_flowdash.ui.provenance import later_summary

        text = later_summary(later, editor._later_turns_may_be_more(instance_id))
        return {"object": f"{text}.", "visible": True}

    def _card_note(self, key: str, describe: t.Callable[[], dict[str, t.Any]]) -> pn.ui.Typography:
        note = pn.ui.Typography(
            "",
            variant="caption",
            margin=(4, 12, 0, 12),
            sx={"color": "text.secondary"},
            css_classes=["explore-card-note"],
        )
        note.param.update(**_escaped_note(describe()))
        self._notes[key] = (note, describe)
        return note

    def _render(self, artifact: Artifact) -> Viewable:
        value = artifact.value or {}
        if artifact.kind == EARLIER_KIND and "turns" in value:
            return self._render_history(value["turns"], value.get("nodes", []))
        if artifact.kind == EARLIER_KIND:
            return self._render_earlier(value.get("nodes", []))
        if "exploration" in value:
            return self._render_answer(value["exploration"], value.get("node"))
        instance_id = value.get("node")
        note = self._card_note(instance_id, lambda: self._note(instance_id))
        return pn.Column(note, self._output(instance_id), sizing_mode="stretch_width", margin=0)

    def _render_answer(self, run_id: str, node: str | None) -> Viewable:
        """Render an answer of the exploration live as its card."""
        exploration = self._exploration()
        if exploration is None or node not in exploration._items():
            answer = self.explorations.answer(self._dashboard_id(), run_id, node)
            question = answer.question if answer is not None else None
            text = "This answer is no longer live; ask the question again to rebuild it"
            return self._caption(f"{text}: {question}" if question else f"{text}.")
        note = self._card_note(
            f"explore:{run_id}:{node}", lambda: self._answer_note(exploration, run_id, node)
        )
        card = self._answer_card(exploration, run_id, node)
        return pn.Column(note, card, sizing_mode="stretch_width", margin=0)

    def answer_card(self, run_id: str, node: str) -> AnswerCard | None:
        """Return the card shown for the answer *node* of run *run_id*, e.g. to show its SQL tab."""
        return self._cards.get((run_id, node))

    def _card_title(
        self, exploration, run_id: str, node: str | None, names: dict[str, str] | None = None
    ) -> str | None:
        """Return the title the card of the answer *node* of run *run_id* shows, or None without a card."""
        items = exploration._items() if exploration is not None else {}
        if node not in items:
            return None
        editor = exploration.editor
        item = items[node]
        component = item["component_id"]
        entry = editor._component_entries.get(component)
        record = self.explorations.answer(self._dashboard_id(), run_id, node)
        question = record.question if record is not None else None
        names = self._names(editor) if names is None else names
        runs = exploration.runs()
        return answer_title(
            item.get("config"),
            question,
            names.get(node, node),
            follow_up=bool(runs) and run_id != runs[0],
        ) or (entry.title if entry is not None else component)

    def _answer_card(self, exploration, run_id: str, node: str) -> AnswerCard:
        editor = exploration.editor
        items = exploration._items()
        item = items[node]
        component = item["component_id"]
        entry = editor._component_entries.get(component)
        entry_title = entry.title if entry is not None else component
        record = self.explorations.answer(self._dashboard_id(), run_id, node)
        question = record.question if record is not None else None
        chain = [node, *exploration.upstream(node)]
        data_node = next(
            (n for n in chain if n in items and self._tabular(items[n], editor)), None
        )
        tags = entry.metadata.tags if entry is not None else ()
        kind = answer_kind(
            entry_title,
            component,
            editor._node_role(component),
            data_node == node,
            tags,
            has_rows=data_node is not None,
        )
        spec = (item.get("config") or {}).get("spec") if shows_rows(tags) else None
        spec = spec if isinstance(spec, dict) else None
        names = self._names(editor)
        sources = []
        for iid in chain:
            if iid in items and editor._node_role(items[iid]["component_id"]) == "source":
                table = (items[iid].get("config") or {}).get("table")
                sources.append(table if isinstance(table, str) and table else names.get(iid, iid))
        sources = list(dict.fromkeys(reversed(sources)))
        found = find_sql(editor, chain)
        sql, sql_node = found if found is not None else (None, None)
        at = self._run_time(exploration, run_id)
        ran = None
        if sql is not None:
            ran = " ".join(
                p
                for p in (
                    "Ran",
                    f"at {card_time(at)}" if at else "",
                    f"on {', '.join(sources)}" if sources else "",
                )
                if p
            )
        title = self._card_title(exploration, run_id, node, names=names)
        builds_on = self._builds_on(question, node, title)
        answer = (run_id, node)
        may_add = self._answer_placement(answer) is not None
        feedback = None
        if self._in_chat() and not self.editor.read_only:
            stored = feedback_of(self.editor.dashboard).get(answer) or {}

            def on_rate(rating: str | None, note: str):
                rate(
                    self.editor,
                    run_id,
                    node,
                    rating,
                    note,
                    answer={
                        "question": question,
                        "title": card.title,
                        "summary": card.summary,
                        "sql": sql,
                    },
                )

            feedback = AnswerFeedback(
                on_rate, rating=stored.get("rating"), note=stored.get("note") or ""
            )
        card = AnswerCard(
            title=title,
            kind=kind,
            main=None if kind == "data" else self._output(node, editor, key=f"explore:{node}"),
            kind_label=entry_title.lower() if entry_title else "",
            data=(
                (lambda: table_frame(self._node_value(editor, data_node), spec))
                if data_node
                else None
            ),
            sources=sources,
            sql=sql,
            ran=ran,
            open_sql=(
                partial(self.open_sql, sql, names.get(sql_node, sql_node))
                if sql is not None and self.open_sql is not None
                else None
            ),
            builds_on=builds_on[0] if builds_on else None,
            builds_on_key=builds_on[1] if builds_on else None,
            placed=partial(self._placed_label, answer),
            on_placed=partial(self._open_placed, answer),
            slot=(
                partial(self._slot_text, answer, title)
                if self.docked and not self._in_chat()
                else None
            ),
            primary=partial(self._primary_target, answer),
            primary_label=self._primary_label,
            targets=self._add_targets if self.explorations is not None else None,
            new_kinds=self.explorations.target_kinds if self.explorations is not None else None,
            add=partial(self._add_answer, answer) if may_add else None,
            refine=partial(self.refine, run_id, node) if self.runner is not None else None,
            feedback=feedback,
            comment=partial(
                self.editor.open_comments,
                {"kind": "answer", "id": f"{run_id}:{node}", "label": title},
            ),
            may_comment=self._may_comment,
            phone=lambda: bool(self.editor._phone),
            compact=self.docked,
            labels=table_labels(spec, self.column_labels or self.editor.column_labels),
            filename=_file_slug(title),
            key=_card_key(answer),
        )
        self._cards[answer] = card
        if data_node is not None:
            self._watch_data(f"explore-data:{node}", editor, data_node, card)
        return card

    def _tabular(self, item: dict, editor) -> bool:
        return _data_port(editor._component_specs.get(item["component_id"])) is not None

    @staticmethod
    def _node_value(editor, instance_id: str):
        spec = editor._component_specs.get(
            next(
                (i["component_id"] for i in editor._tile_items if i["instance_id"] == instance_id),
                None,
            )
        )
        state = editor._dataflow_graph.get_state(instance_id)
        port = _data_port(spec)
        if port is None or state is None:
            return None
        value = getattr(state, port, None)
        chain = table_conversion(next(p.type for p in spec.outputs if p.name == port))
        if not chain or value is None or is_failure(value):
            return value
        try:
            return convert_value(value, chain, editor._component_instances.get(instance_id))
        except ValueError:
            return None

    def _watch_data(self, key: str, editor, instance_id: str, card: AnswerCard):
        spec = editor._component_specs.get(self._items(editor)[instance_id]["component_id"])
        state = editor._dataflow_graph.get_state(instance_id)
        port = _data_port(spec)
        self._unwatch_value(key)
        if state is None or port not in state.param:
            return
        self._value_watchers[key] = (state, port, lambda *_: card.update_data(), None)
        if self.shown:
            self._watch_value(key)

    def _run_time(self, exploration, run_id: str) -> float | None:
        events = self._recorded.get(run_id)
        if events:
            return events[0].timestamp
        turn = next((t_ for t_ in exploration.editor.turns if t_.run == run_id), None)
        return _turn_time(turn) or None if turn is not None else None

    def _builds_on(
        self, question: str | None, node: str, title: str
    ) -> tuple[str, str | None] | None:
        """Return the title and key of the card a refined follow-up builds on, by the mention its question starts with.

        Refine writes the card's node after its title, so the card is found
        by its node; a mention without one names the card by its title only.
        """
        if not question:
            return None
        match = re.match(rf"\s*{MENTION_PATTERN}", question)
        if match is None:
            return None
        on = match.group("node")
        if on is not None:
            if on == node:
                return None
            found = next(
                ((answer, card) for answer, card in self._cards.items() if answer[1] == on), None
            )
            if found is not None:
                return found[1].title, _card_key(found[0])
        label = match.group("label")
        if label.startswith('"'):
            try:
                label = json.loads(label)
            except ValueError:
                return None
        return None if label == title else (label, None)

    def refine(self, run_id: str, node: str):
        """Put the answer's card in the composer as a mention, so the next question builds on it."""
        chat = self._chat
        card = self._cards.get((run_id, node))
        if chat is None or card is None or "mentions" not in chat.param:
            return
        label = Mention(label=card.title).written
        mention = Mention(label=card.title, icon="insights", text=f"{label} ({node})")
        if all(m.written != mention.written for m in chat.mentions):
            chat.mentions = [*chat.mentions, mention]
        focus = getattr(chat, "focus", None)
        if callable(focus):
            focus()

    # The card's Add to…

    def _answer_placement(self, answer: tuple[str, str]) -> dict[str, t.Any] | None:
        if self.explorations is None or self.editor.read_only:
            return None
        if not self.explorations.live(self._dashboard_id(), answer[1]):
            return None
        if self._in_chat():
            if not self.explorations.target_kinds():
                return None
            return {"exploration": answer[0], "node": answer[1]}
        if self._add is None or self._added_as(answer):
            return None
        return {"exploration": answer[0], "node": answer[1]}

    def _placed_label(self, answer: tuple[str, str]) -> str | None:
        """Say where an answer is: the dashboard or report a chat last added it to, or the open one."""
        record = self._answer_record(answer)
        if record is None:
            return None
        if self._in_chat():
            return f"On {record.added_to_title}" if record.added_to_title else None
        if self._added_as(answer) is None:
            return f"On {record.added_to_title}" if record.added_to_title else None
        where = "in this report" if self.editor.is_report else "on this dashboard"
        return f"Already {where}" if record.already else where[:1].upper() + where[1:]

    def _wants_slot(self) -> bool:
        """Whether the slot belongs below the tiles: docked beside a dashboard's canvas."""
        return self.docked and self.editor.surface == "canvas" and not self._in_chat()

    def _slot_text(self, answer: tuple[str, str], title: str) -> str | None:
        """Return what the slot below the tiles says while Add to this dashboard is hovered, or None for no slot."""
        if not self._wants_slot() or self._primary_target(answer) is None:
            return None
        return title

    def _place_slot(self):
        """Keep the slot below the tiles while docked beside the canvas, empty until a card's main button is hovered."""
        area = getattr(self.editor, "_canvas_area", None)
        if area is None:
            return
        if not self._wants_slot():
            if self._slot is not None and self._slot in area.objects:
                area.remove(self._slot)
            return
        if self._slot is None:
            self._slot = DropSlot(
                sizing_mode="stretch_width", margin=0, css_classes=["explore-drop-zone"]
            )
        if self._slot not in area.objects:
            area.append(self._slot)

    def _open_placed(self, answer: tuple[str, str]):
        """Show the answer where it was added: its tile beside the feed, or the dashboard it went to."""
        name = None if self._in_chat() else self._added_as(answer)
        if name is not None:
            self._show_on_dashboard(name)
            return
        record = self._answer_record(answer)
        if record is not None and record.added_to is not None:
            self._open_copy(record.added_to)

    def _primary_target(self, answer: tuple[str, str]) -> AddTarget | None:
        """Return where the card's main button adds to: the open dashboard or report, or a chat's last pick."""
        if not self._in_chat():
            if self._added_as(answer) is not None:
                return None
            dashboard = self.editor.dashboard
            kind = REPORT_KIND if self.editor.is_report else DASHBOARD_KIND
            title = dashboard.title if dashboard is not None else ""
            return AddTarget(self._dashboard_id(), kind, title, last_used=True)
        if self._last_target is not _UNSET:
            return self._last_target
        ops = self.explorations
        model = ops.last_target_model() if ops is not None else None
        last = None
        if model is not None:
            last = AddTarget(model.asset_id, model.kind, model.title, "Last used", True)
        if self._refreshing:
            self._last_target = last
        return last

    def _primary_label(self, target: AddTarget) -> str:
        if not self._in_chat():
            return "Add to this report" if target.kind == REPORT_KIND else "Add to this dashboard"
        return f"Add to {target.title}"

    def _add_targets(self) -> list[AddTarget]:
        """Return where the card's menu offers to add an answer, other than the open dashboard."""
        ops = self.explorations
        if ops is None:
            return []
        models = ops.add_targets(limit=50)
        last = ops.last_target(models)
        user = self.editor.user
        return [
            AddTarget(
                m.asset_id,
                m.kind,
                m.title,
                "Last used"
                if m.asset_id == last
                else "Yours"
                if m.user_id == user
                else f"{m.user_id} · you can edit",
                last_used=m.asset_id == last,
            )
            for m in models
        ]

    async def _add_answer(self, answer: tuple[str, str], target: AddTarget):
        run_id, node = answer
        card = self._cards.get(answer)
        title = card.title if card is not None else node
        try:
            if not self._in_chat() and target.asset_id == self._dashboard_id():
                # The handover's notice says so, with its own Undo.
                await self._add_to_dashboard(exploration=run_id, node=node)
                return
            ops = self.explorations
            record = self._answer_record(answer)
            previous = (
                (record.added_to, record.added_to_title, record.added_to_kind)
                if record is not None
                else (None, None, DASHBOARD_KIND)
            )
            store = self.editor.store
            before = (
                store._load_any(target.asset_id)
                if store is not None and target.asset_id is not None
                else None
            )
            model, _name = await ops.add_to_other(
                run_id,
                node,
                target.asset_id,
                title=title if target.new else None,
                kind=target.kind,
            )
        except (PermissionError, ValueError) as exc:
            self.snackbar.show(f"Nothing was added: {exc}")
            return
        except Exception as exc:
            logger.exception("Could not add %s to %s", node, target)
            self.snackbar.show(f"Nothing was added: {exc}")
            return
        self._after_copy()
        self.snackbar.show(
            f"Added “{title}” to {model.title}",
            actions=[
                ("Open", partial(self._open_copy, model.asset_id)),
                ("Undo", partial(self._undo_add, answer, model, before, previous)),
            ],
        )

    def _undo_add(self, answer, model, before, previous):
        try:
            self.explorations.undo_add_to_other(*answer, model, before, previous)
        except Exception as exc:
            self.snackbar.show(f"Could not undo: {exc}")
            return
        self._after_copy()
        self.snackbar.show(f"Took it back off {model.title}.")

    def _explore_find_bar(self) -> Viewable:
        """Return the row holding find above a dashboard's Explore view, which has no header of its own."""
        if self._find_bar is None:
            self._find_bar = pn.ui.Row(
                pn.ui.HSpacer(),
                self.navigator,
                margin=0,
                sizing_mode="stretch_width",
                sx={"alignItems": "center", "px": 1, "pt": 0.5},
                css_classes=["explore-find-bar"],
            )
        return self._find_bar

    def _dock_header(self) -> Viewable:
        """Return the docked feed's header: what it asks about, and the button closing it."""
        dashboard = self.editor.dashboard
        title = dashboard.title if dashboard is not None else "this dashboard"
        if self._dock_bar is None:
            self._dock_title = text_typography(
                "",
                variant="subtitle1",
                margin=0,
                sx={
                    "fontWeight": 500,
                    "whiteSpace": "nowrap",
                    "overflow": "hidden",
                    "textOverflow": "ellipsis",
                },
                css_classes=["explore-dock-title"],
            )
            close = pn.ui.IconButton(
                icon="close",
                size="small",
                description="Close Ask",
                margin=0,
                css_classes=["explore-dock-close"],
            )
            close.on_click(lambda _event: setattr(self.editor, "ask", False))
            self._dock_bar = pn.ui.Row(
                pn.ui.Avatar(
                    content=":material/forum:",
                    alt_text="Ask",
                    variant="rounded",
                    size="small",
                    margin=(0, 8, 0, 0),
                    sx={"bgcolor": "transparent", "color": "text.primary"},
                ),
                self._dock_title,
                pn.layout.HSpacer(),
                self.navigator,
                close,
                margin=0,
                sizing_mode="stretch_width",
                sx={
                    "alignItems": "center",
                    "px": 2,
                    "py": 1,
                    "borderBottom": "1px solid",
                    "borderColor": "divider",
                },
                **sheet_params("dock-find", css_classes=["explore-dock-header"]),
            )
        self._dock_title.object = text_typography(f"Ask about {title}").object
        return self._dock_bar

    def _answer_note(self, exploration, run_id: str, node: str) -> dict[str, t.Any]:
        parts = []
        if (linked := self._linked_note(exploration, run_id, node)) is not None:
            parts.append(linked)
        for name, how in exploration.changed_since(run_id, node):
            if how == "changed":
                parts.append(
                    f"{name} changed on the dashboard since; this shows the current {name}."
                )
            else:
                parts.append(
                    f"{name} was {'removed from' if how == 'removed' else 'replaced on'} the "
                    "dashboard; this shows its last output."
                )
        return {"object": " ".join(parts), "visible": bool(parts)}

    def _linked_note(self, exploration, run_id: str, node: str) -> str | None:
        """Say how the answer *node* is linked to the other answers of its run, if it is."""
        others = [n for n in exploration.linked(run_id, node) if n != node]
        if not others:
            return None
        names = self._names(exploration.editor)

        def quoted(nodes):
            return ", ".join(f"'{names.get(n, n)}'" for n in nodes)

        updates = [n for n in others if node in exploration.upstream(n)]
        if updates:
            return f"Feeds {quoted(updates)}."
        follows = [n for n in others if n in exploration.upstream(node)]
        if follows:
            return f"Built on {quoted(follows)}."
        return None

    def _render_history(self, turn_ids: list[str], nodes: list[str]) -> Viewable:
        """Render the dashboard's turns from outside Explore, collapsed until shown."""
        body = pn.Column(sizing_mode="stretch_width", margin=0, visible=False)
        button = pn.ui.Button(
            label="Show earlier requests and edits",
            icon="expand_more",
            variant="text",
            size="small",
            margin=(0, 4),
            sx={"textTransform": "none", "justifyContent": "flex-start"},
            css_classes=["explore-history-toggle"],
        )

        def build():
            by_id = {turn.id: turn for turn in self.editor.turns}
            made: dict[str, list[str]] = {}
            for instance_id in self._items():
                made.setdefault(self.editor.node_origin(instance_id), []).append(instance_id)
            rows = []
            for turn_id in turn_ids:
                turn = by_id.get(turn_id)
                if turn is None:
                    continue
                rows.append(
                    pn.ui.Typography(
                        self._turn_text(turn),
                        variant="body2",
                        margin=(8, 12, 0, 12),
                        css_classes=["explore-history-turn"],
                    )
                )
                if made.get(turn_id):
                    rows.append(self._render_earlier(made[turn_id]))
            if nodes:
                rows.append(self._caption("Came with the dashboard:"))
                rows.append(self._render_earlier(nodes))
            return rows

        def toggle(_event):
            body.visible = not body.visible
            button.param.update(
                icon="expand_less" if body.visible else "expand_more",
                label="Hide earlier requests and edits"
                if body.visible
                else "Show earlier requests and edits",
            )
            if body.visible and not body.objects:
                body.objects = build()

        button.on_click(toggle)
        return pn.Column(button, body, sizing_mode="stretch_width", margin=(4, 0))

    def _render_earlier(self, nodes: list[str], editor: FlowDash | None = None) -> Viewable:
        names = self._shown_names(editor)
        rows = []
        for instance_id in nodes:
            body = pn.Column(sizing_mode="stretch_width", margin=0, visible=False)
            button = pn.ui.Button(
                label=names.get(instance_id, instance_id),
                icon="expand_more",
                variant="text",
                size="small",
                margin=(0, 4),
                sx={"textTransform": "none", "justifyContent": "flex-start"},
                css_classes=["explore-earlier-toggle"],
            )

            def toggle(_event, instance_id=instance_id, body=body, button=button):
                body.visible = not body.visible
                button.icon = "expand_less" if body.visible else "expand_more"
                if body.visible and not body.objects:
                    body.objects = [self._output(instance_id, editor)]

            button.on_click(toggle)
            rows.append(pn.Column(button, body, sizing_mode="stretch_width", margin=0))
        return pn.Column(*rows, sizing_mode="stretch_width", margin=(4, 0))

    def _output(
        self, instance_id: str | None, editor: FlowDash | None = None, key: str | None = None
    ) -> Viewable:
        """Return a node's live output: its view, or its first output's value for data.

        *editor* holds the node, by default the dashboard's, e.g. the
        exploration's for an answer; *key* names the card's value watcher.
        """
        dashboard = editor is None or editor is self.editor
        editor = editor or self.editor
        items = list(editor._tile_items)
        index = next(
            (i for i, item in enumerate(items) if item["instance_id"] == instance_id), None
        )
        if index is None:
            return pn.Spacer(height=0)
        item = items[index]
        placeholder = item.get("placeholder")
        if not dashboard and placeholder is not None and not placeholder.private:
            # An answer rebuilt from a chat whose component is gone or failed to load.
            return self._caption(f"This answer could not be rebuilt. {placeholder.message}")
        if placeholder is not None or editor._node_restricted(instance_id):
            return self._caption("This output uses a component you may not see.")
        spec = editor._component_specs.get(item["component_id"])
        if not self._shows_view(item, editor):
            return self._value(instance_id, spec.outputs[0].name, editor, key)
        if dashboard and tile_layout.area_of(editor, item) == tile_layout.SIDEBAR:
            return self._caption("Shown in the sidebar.")
        if dashboard and self.docked:
            caption = self._caption("")
            describe = partial(self._docked_note, instance_id)
            caption.param.update(**_escaped_note(describe()))
            self._notes[f"docked:{id(caption)}"] = (caption, describe)
            return caption
        view = editor._tile_object(index)
        if view is None:
            return self._caption("This output has nothing to show yet.")
        if editor._node_role(item["component_id"]) == "widget":
            # A control takes the height of its widgets.
            return pn.Column(view, sizing_mode="stretch_width", margin=(4, 8))
        size = (spec.default_size if spec is not None else None) or {}
        entry = tile_layout.tile_entry(editor, instance_id).get("height") if dashboard else None
        height = max(int(entry or 0), int(size.get("height") or 0), CARD_HEIGHT)
        return pn.Column(view, height=height, sizing_mode="stretch_width", margin=(4, 8))

    def _docked_note(self, instance_id: str) -> dict[str, t.Any]:
        """Say where a docked card's view is: on the dashboard beside it, or away from the report beside it."""
        item = self._items().get(instance_id)
        placed = item is not None and self._placed_item(item)
        if self.editor.surface == "report":
            text = (
                "On the dashboard; switch to Dashboard to see it."
                if placed
                else "Add it to the dashboard to see it there."
            )
        else:
            text = (
                "Shown on the dashboard."
                if placed
                else "Add it to the dashboard to see it beside this conversation."
            )
        return {"object": text}

    def _kind(self, item: dict, editor: FlowDash | None = None) -> str:
        """Return the kind a node's card is labelled with, the same whether it shows the view or the value."""
        editor = editor or self.editor
        role = editor._node_role(item["component_id"])
        if role in ("view", "widget"):
            return NODE_KINDS[role]
        spec = editor._component_specs.get(item["component_id"])
        if (
            spec is not None
            and spec.outputs
            and port_types_compatible(spec.outputs[0].type, "DataFrame")
        ):
            return NODE_KINDS["source"]
        return NODE_KINDS["other"]

    def _shows_view(self, item: dict, editor: FlowDash | None = None) -> bool:
        """Whether a node's card shows its view rather than its first output's value.

        A table is what a data node is asked for, so a table output is shown as
        one; any other output only when the node's tile is not on the dashboard,
        as for a source of numbers, while a chart that reports a selection
        shows the chart. An answer's node is on no dashboard, so its value shows.
        """
        dashboard = editor is None or editor is self.editor
        editor = editor or self.editor
        spec = editor._component_specs.get(item["component_id"])
        if spec is None or not spec.outputs:
            return True
        if editor._node_role(item["component_id"]) in ("view", "widget"):
            return True
        if port_types_compatible(spec.outputs[0].type, "DataFrame"):
            return False
        return dashboard and self._placed_item(item)

    def _value(
        self, instance_id: str, port: str, editor: FlowDash | None = None, key: str | None = None
    ) -> Viewable:
        from panel_agents.components.renderers import render

        key = key or instance_id
        state = (editor or self.editor)._dataflow_graph.get_state(instance_id)
        body = pn.Column(sizing_mode="stretch_width", margin=(0, 4))

        def update(*_):
            value = getattr(state, port, None)
            if value is None:
                body.objects = [self._caption("No value yet.")]
                return
            try:
                body.objects = [render(value, page_size=10)]
            except Exception:
                logger.exception("Could not show the output of %s", instance_id)
                body.objects = [self._caption("This output could not be shown.")]

        update()
        self._unwatch_value(key)
        if state is not None and port in state.param:
            self._value_watchers[key] = (state, port, update, None)
            if self.shown:
                self._watch_value(key)
        return body

    def _watch_value(self, instance_id: str):
        state, port, update, watcher = self._value_watchers[instance_id]
        if watcher is None:
            self._value_watchers[instance_id] = (
                state,
                port,
                update,
                state.param.watch(update, port),
            )
            update()

    def _unwatch_value(self, instance_id: str, forget: bool = True):
        entry = (
            self._value_watchers.pop(instance_id, None)
            if forget
            else self._value_watchers.get(instance_id)
        )
        if entry is None:
            return
        state, port, update, watcher = entry
        if watcher is not None:
            state.param.unwatch(watcher)
        if not forget:
            self._value_watchers[instance_id] = (state, port, update, None)

    def _release_values(self):
        """Stop following the values of the data cards, e.g. when they are rendered anew."""
        for instance_id in list(self._value_watchers):
            self._unwatch_value(instance_id)

    def _caption(self, text: str) -> Viewable:
        return text_typography(
            text, variant="body2", margin=(8, 12), sx={"color": "text.secondary"}
        )

    # ------------------------------------------------------------------
    # Add to dashboard
    # ------------------------------------------------------------------

    def _node_of(self, artifact: Artifact) -> str | None:
        value = artifact.value
        if not isinstance(value, dict) or "exploration" in value:
            return None
        return value.get("node")

    @staticmethod
    def _answer_of(artifact: Artifact) -> tuple[str, str] | None:
        value = artifact.value
        if isinstance(value, dict) and "exploration" in value:
            return value["exploration"], value.get("node")
        return None

    def _added_as(self, answer: tuple[str, str]) -> str | None:
        """Return the dashboard node an answer was added as, while the dashboard still has it."""
        record = self._answer_record(answer)
        if record is None or record.added_to is not None:
            return None
        name = record.added
        return name if name is not None and name in self._names().values() else None

    def _answer_record(self, answer: tuple[str, str]):
        if self.explorations is None:
            return None
        return self.explorations.answer(self._dashboard_id(), *answer)

    def _placement(self, artifact: Artifact) -> dict[str, t.Any] | None:
        answer = self._answer_of(artifact)
        if answer is not None and self._in_chat():
            if self.explorations is None or self.editor.read_only:
                return None
            if not self.explorations.live(self._dashboard_id(), answer[1]):
                return None
            return {"exploration": answer[0], "node": answer[1]}
        if answer is not None:
            if self._add is None or self.editor.read_only or self._added_as(answer):
                return None
            if not self.explorations.live(self._dashboard_id(), answer[1]):
                return None
            return {"exploration": answer[0], "node": answer[1]}
        if self.editor.is_report:
            # A node of the report itself is a block of it already, or added from the report editor.
            return None
        instance_id = self._node_of(artifact)
        editor = self.editor
        if instance_id is None or editor.read_only or instance_id not in self._items():
            return None
        if "placeholder" in self._items()[instance_id]:
            return None
        return {"name": self._names().get(instance_id, instance_id)}

    def _placed_item(self, item: dict) -> bool:
        if tile_layout.area_of(self.editor, item) in (tile_layout.TOP, tile_layout.SIDEBAR):
            return True
        return any(
            i["instance_id"] == item["instance_id"] for i in tile_layout.grid_tiles(self.editor)
        )

    def _showable(self, artifact: Artifact) -> dict[str, t.Any] | None:
        # Kept for a card the chat shows without the answer card's own actions.
        answer = self._answer_of(artifact)
        if answer is not None and answer in self._cards:
            return None
        name = self._added_as(answer) if answer is not None else None
        return {"name": name} if name is not None and self._show is not None else None

    def _placed(self, artifact: Artifact) -> str | None:
        answer = self._answer_of(artifact)
        if answer is not None and self._in_chat():
            # A chat's answer may go to several dashboards, so Add to dashboard stays.
            return None
        if answer is not None:
            name = self._added_as(answer)
            if name is None:
                return None
            record = self._answer_record(answer)
            already = record is not None and record.already
            if self.editor.is_report:
                return f"{'Already in' if already else 'In'} report as {name}"
            return f"{'Already on' if already else 'On'} dashboard as {name}"
        instance_id = self._node_of(artifact)
        item = self._items().get(instance_id) if instance_id is not None else None
        if item is not None and self.editor.is_report:
            return "In report" if self.editor.report_shows(instance_id) else None
        return "On dashboard" if item is not None and self._placed_item(item) else None

    def _add_target(self) -> str:
        """Where an answer's Add goes: a chat asks, else the open report or dashboard, as a kind."""
        if self._in_chat():
            return CHAT_KIND
        return REPORT_KIND if self.editor.is_report else DASHBOARD_KIND

    # An answer's card has its own Add to… and says where it is, so these are for a node's card only.

    def _placement_in(self, target: str, artifact: Artifact) -> dict[str, t.Any] | None:
        if self._answer_of(artifact) is not None or self._add_target() != target:
            return None
        return self._placement(artifact)

    def _placed_in(self, target: str, artifact: Artifact) -> str | None:
        if self._answer_of(artifact) is not None or self._add_target() != target:
            return None
        return self._placed(artifact)

    def _ops(self):
        session = getattr(self.runner, "_session", None)
        if session is not None:
            return session.ops
        from panel_flowdash.agent.ops import DashboardOps

        return DashboardOps(self.editor)

    async def _add_to_dashboard(
        self, name: str | None = None, exploration: str | None = None, node: str | None = None
    ) -> str:
        """Add an answer of the exploration to the dashboard, or show a dashboard node's output as a tile.

        An add from view mode, which switches to edit mode, hands the node
        over to Ask there, see `attach`. In a chat it asks which
        dashboard to add the answer to instead.
        """
        if self._in_chat() and exploration is not None and node is not None:
            if self.editor.read_only:
                return "This chat is read-only here."
            record = self._answer_record((exploration, node))
            self.add_target.offer(exploration, node, record.question if record else None)
            return "Pick the dashboard or report to add it to."
        editor = self.editor
        viewing, surface, mode = not editor.editable, editor.surface, editor.mode
        handing_over = viewing and self._handover is not None
        history = editor.edit_history
        # Taken before any wait, so Undo knows the canvas as it was saved.
        saved = (
            history.snapshot()[1] if handing_over and history.active and not editor.dirty else None
        )
        if handing_over and not editor.is_report:
            # The tiles are on screen, on the Layout tab, before edit mode starts, so it
            # changes the grid in place rather than building it anew with the canvas between.
            with pn.io.hold():
                if mode == "wiring":
                    editor.mode = "dashboard"
                editor.surface = "canvas"
        try:
            if exploration is not None and node is not None:
                if self._add is None:
                    raise ValueError("Answers cannot be added to this dashboard.")
                name = await self._add(exploration, node)
            elif name is not None:
                self._ops().place_tile(name, visible=True)
            else:
                raise ValueError("Name a node, or an answer by its exploration and node.")
        finally:
            if handing_over and not editor.editable:
                # Nothing needed an edit, or the add failed: back to where it was asked.
                editor.param.update(mode=mode, surface=surface)
        self.refresh()
        if viewing and editor.editable:
            if self._handover is not None:
                self._handover(name, surface, saved)
            elif self._show is not None:
                self._show(name)
        return f"Added {name} to the {'report' if editor.is_report else 'dashboard'}."

    # ------------------------------------------------------------------
    # A chat's answers on other dashboards
    # ------------------------------------------------------------------

    def _in_chat(self) -> bool:
        """Whether the open dashboard is a chat."""
        dashboard = self.editor.dashboard
        return dashboard is not None and dashboard.kind == CHAT_KIND

    def _openable(self, artifact: Artifact) -> dict[str, t.Any] | None:
        answer = self._answer_of(artifact)
        if answer is None or self._open_dashboard is None or not self._in_chat():
            return None
        record = self._answer_record(answer)
        if record is None or record.added_to is None:
            return None
        return {"asset_id": record.added_to}

    def _openable_as(self, kind: str, artifact: Artifact) -> dict[str, t.Any] | None:
        """Return the arguments opening what a chat's answer was added to, while it is of *kind*."""
        if self._answer_of(artifact) in self._cards:
            return None
        arguments = self._openable(artifact)
        if arguments is None:
            return None
        record = self._answer_record(self._answer_of(artifact))
        return {**arguments, "kind": kind} if record.added_to_kind == kind else None

    def _open_added(self, asset_id: str, kind: str = DASHBOARD_KIND) -> str:
        """Open the dashboard or report *asset_id*, which a chat's answer was added to."""
        if self._open_dashboard is not None:
            self._open_dashboard(asset_id)
        return f"Opening the {'report' if kind == REPORT_KIND else 'dashboard'}."

    def _open_copy(self, asset_id: str):
        if self._open_dashboard is not None:
            self._open_dashboard(asset_id)

    def _after_copy(self):
        self._made_models = None
        self.refresh()
        if self._copied is not None:
            self._copied()

    def make_dashboard(self):
        """Open the dialog making a dashboard from the chat's answers."""
        if self._in_chat() and self.explorations is not None:
            self.maker.offer()

    def _refresh_chat_bar(self):
        kinds = self.explorations.target_kinds() if self.explorations is not None else ()
        self._make.visible = self._in_chat() and bool(kinds) and not self.editor.read_only
        # A chat makes a dashboard, or only a report when dashboards are off.
        self._make.label = "Make a dashboard" if DASHBOARD_KIND in kinds else "Make a report"
        if not self._in_chat():
            return
        made = []
        if self.explorations is not None:
            key = self._dashboard_id()
            if self._made_models is None or self._made_models[0] != key:
                self._made_models = (key, self.explorations.made_dashboards())
            made = self._made_models[1]
        dashboard = self.editor.dashboard
        answers = self._answers()
        runs = [
            r
            for r in self.state.runs.values()
            if r.parent_run_id is None and r.run_id != _EARLIER_RUN
        ]
        last = max((r.started_at for r in runs if r.started_at), default=None)
        stamp = datetime.fromtimestamp(last).astimezone() if last else None
        if stamp is None and dashboard is not None:
            stamp = getattr(dashboard, "updated_at", None)
        privacy = ""
        if self.chat_turns is not None and self.chat_turns.slots["explore"].visible:
            privacy = "Private" if self.chat_turns._saved_in_slot else "Private · Not saved"
        elif self._protected.objects:
            privacy = "Private"
        bar = self._chat_bar
        bar.param.update(
            title=dashboard.title if dashboard is not None else "",
            meta=answers_meta(len(answers), stamp, bool(self.state.running)),
            privacy=privacy,
            editable=not self.editor.read_only and "rename" in self.page_actions,
        )
        items: list = []
        if not self.editor.read_only and "rename" in self.page_actions:
            items.append({"label": "Rename", "icon": "edit", "action": "rename"})
        if self._make.visible:
            # On a phone the bar has no room for the button, so the menu offers it.
            items.append(
                {"label": self._make.label, "icon": "dashboard_customize", "action": "make"}
            )
        if made:
            items.append(None)
            items += [
                {
                    "label": f"Open {model.title}",
                    "icon": "article" if model.kind == REPORT_KIND else "space_dashboard",
                    "action": "open",
                    "asset_id": model.asset_id,
                }
                for model in made
            ]
        if not self.editor.read_only and "delete" in self.page_actions:
            items += [None, {"label": "Delete chat", "icon": "delete", "action": "delete"}]
        while items and items[0] is None:
            items.pop(0)
        deletes = bool(items) and items[-1].get("action") == "delete"
        bar.menu.param.update(
            items=items, visible=bool(items), stylesheets=menu_stylesheets(danger_last=deletes)
        )
        self.outline.items = [
            {"label": title, "icon": _ANSWER_ICONS.get(kind, "insights"), "key": aid}
            for aid, title, kind in answers
        ]
        self._sync_outline_active()
        self._sync_scope()

    def _sync_outline_active(self, *_events):
        """Mark in the outline the answer in view: the first one shown, else the last above the view."""
        items = self.outline.items
        if not items or self._chat is None:
            self.outline.active = None
            return
        objects = list(self.chat.feed.objects)
        rows = self.chat._cell_rows
        positions = []
        for item in items:
            event = self._published.get(item["key"])
            row = rows.get(event.run_id) if event is not None else None
            index = next(
                (i for i, o in enumerate(objects) if row is not None and o is row.message), None
            )
            positions.append(index)
        shown = self.chat.feed._chat_log.visible_range
        active = len(items) - 1
        if shown:
            start, end = shown[0], shown[-1]
            inside = [k for k, i in enumerate(positions) if i is not None and start <= i <= end]
            above = [k for k, i in enumerate(positions) if i is not None and i < start]
            if inside:
                active = inside[0]
            elif above:
                active = above[-1]
        self.outline.active = active

    def _answers(self) -> list[tuple[str, str, str]]:
        """Return the chat's answers in order, as (artifact id, title, kind)."""
        cells = sorted(
            (e for aid, e in self._published.items() if aid.startswith(("explore:", "node:"))),
            key=lambda e: e.timestamp or 0,
        )
        return [(e.artifact_id, e.title or "Answer", e.kind) for e in cells]

    def _on_chat_menu(self, item):
        action = item.get("action") if isinstance(item, dict) else None
        if action == "rename":
            self._chat_bar.start_rename()
        elif action == "make":
            self.make_dashboard()
        elif action == "open" and item.get("asset_id"):
            self._open_copy(item["asset_id"])
        elif action == "delete" and "delete" in self.page_actions:
            self.page_actions["delete"]()

    def _rename_chat(self, title: str):
        rename = self.page_actions.get("rename")
        if rename is not None and rename(title):
            self._refresh_chat_bar()

    def _back(self):
        back = self.page_actions.get("back")
        if back is not None:
            back()

    # ------------------------------------------------------------------
    # The chat's scope, notices and the trace
    # ------------------------------------------------------------------

    def _scope(self):
        from panel_flowdash.home import chat_scope

        if self.chat_turns is not None:
            return list(self.chat_turns.scope(self.editor.dashboard))
        return chat_scope(self.editor.dashboard)

    def _sync_scope(self):
        if self._offered_chips is None:
            chips = self.page_actions.get("data_chips")
            self._offered_chips = list(chips()) if chips is not None else []
        self.scope_chip.param.update(scope=self._scope(), offered=self._offered_chips)

    def _on_scope_notice(self, event):
        self.scope_chip.highlighted = event.new

    @property
    def model_id(self) -> str | None:
        """The model the chat asks with, if it has a composer."""
        return getattr(self._chat, "model_id", None) if self._chat is not None else None

    def _set_scope(self, chips):
        set_scope = self.page_actions.get("set_scope")
        if set_scope is not None:
            set_scope(list(chips))
        self._sync_scope()

    def _notice_action(self, action, run_id: str | None, picked=None):
        """Carry out a notice's action: change the scope, ask in a new chat, or the host's own."""
        from panel_flowdash.agent.step_text import NOTICE_ACTIONS
        from panel_flowdash.home import DataChip

        arguments = dict(action.arguments)
        if action.action == "add_to_scope" and arguments.get("chip"):
            chip = DataChip.coerce(arguments["chip"])
            scope = self._scope()
            if all(c.id != chip.id for c in scope):
                self._set_scope([*scope, chip])
            self.scope_chip.highlighted = True
        elif action.action == "new_chat":
            ask = self.page_actions.get("new_chat")
            question = arguments.get("question") or self.chat._question(run_id)
            if ask is not None and question:
                ask(question, arguments.get("chips") or [])
        elif action.action in NOTICE_ACTIONS:
            NOTICE_ACTIONS[action.action](arguments, picked=picked, run_id=run_id, feed=self)

    def _open_trace(self, run_id: str):
        from panel_agents.components.span import SpanView

        self._trace_body[:] = [SpanView(state=self.state, run_id=run_id)]
        self._trace.open = True

    def _show_sql(self, run_id: str, _call=None):
        """Show the SQL tab of the card of the run's first answer, and bring the card into view."""
        if self.explorations is not None:
            for answer in self.explorations.answers(self._dashboard_id(), run_id):
                card = self.answer_card(run_id, answer.node)
                if card is not None:
                    card.show_tab("sql")
                    break
        self._scroll_to_run(run_id)

    def _show_answer(self, item: dict):
        event = self._published.get(item.get("key"))
        if event is not None and event.run_id:
            self._scroll_to_run(event.run_id)

    def _scroll_to_entry(self, entry_id: str):
        """Scroll the feed to the entry whose rendered model has the id *entry_id*."""
        if self._chat is None:
            return
        feed = self.chat.feed
        for i, obj in enumerate(list(feed.objects)):
            if any(model.ref["id"] == entry_id for model, _ in obj._models.values()):
                feed._chat_log.scroll_to(i)
                return

    def _scroll_to_run(self, run_id: str):
        if self._chat is None:
            return
        row = self.chat._cell_rows.get(run_id)
        feed = self.chat.feed
        objects = list(feed.objects)
        for i, obj in enumerate(objects):
            if row is not None and obj is row.message:
                feed._chat_log.scroll_to(i)
                self.navigator.scrolled(model.ref["id"] for model, _ in obj._models.values())
                return

    def _show_on_dashboard(self, name: str) -> str:
        """Show the tiles and point out the dashboard node *name*."""
        if self._show is not None:
            self._show(name)
        return f"Showing {name}."


__all__ = ["EARLIER_KIND", "EXPLORE_RUN_PREFIX", "NODE_KINDS", "ExploreFeed", "is_explore_run"]
