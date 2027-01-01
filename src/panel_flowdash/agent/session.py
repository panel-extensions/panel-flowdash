"""The agent of one FlowDashApp session: its runner, tools, palette actions and approvals.

Needs the ``panel-flowdash[agent]`` extra.
"""

from __future__ import annotations

import asyncio
import logging
import re
import typing as t
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

import panel as pn
from panel.util import edit_readonly
from panel_agents import AgentDrawer, ApprovalQueue, ModelChoice, RunState
from panel_agents.adapters.pydantic_ai import ActionToolset, AgentRunner
from panel_agents.artifacts.model import root_run_id
from panel_agents.events import RunError, RunStarted, ToolCallStart
from pydantic_ai.capabilities import AbstractCapability

from panel_flowdash.ai import (
    ModelEntry,
    UsageLedger,
    model_choice,
    model_fingerprint,
    plan_model,
    sum_costs,
)
from panel_flowdash.explore import EXPLORE_RUN_PREFIX, is_explore_run
from panel_flowdash.history import components_of
from panel_flowdash.secret_store import SecretError
from panel_flowdash.ui.ask_mode import ask_mode_bar
from panel_flowdash.ui.chat_steps import (
    ANSWER_NOTICE,
    ChatNotices,
    WhatIDid,
    clear_sent_text,
    failed_notice,
    use_what_i_did,
)
from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.move_dialog import move_approvals
from panel_flowdash.ui.split_view import ASK_MAX_RATIO, ASK_MIN_WIDTH
from panel_flowdash.util import confirm
from panel_flowdash.value_text import error_text

from .actions import palette_actions
from .assistant import create_agent, create_explore_agent
from .camera import DashboardCamera
from .chrome import OVERLAY_BELOW, TOOL_LABELS, SessionChrome
from .exploration import ExplorationOps
from .extensions import ExtensionTools
from .handover import AddHandover
from .highlight import ChangeHighlighter
from .live import LiveDashboardOps
from .models import agent_model_choice, model_id_of, same_model
from .ops import DashboardOps, OperationError, ReportInsertion, read_revision
from .starters import StarterQuestions
from .step_text import ChatNotice
from .tools import (
    ARTIFACT_KIND,
    PALETTE_PROFILES,
    AgentEditLock,
    FlowDashDeps,
    _sensitive_matcher,
    approval_policy,
)
from .workspace import WorkspaceState
from .yaml_format import parse_yaml

if t.TYPE_CHECKING:
    from panel_agents import Artifact, ArtifactVersion
    from pydantic_ai import Agent

    from panel_flowdash.app import FlowDashApp

logger = logging.getLogger(__name__)

# The ids of the notices a session shows above a composer, each about a state that lasts.
WAITING_NOTICE = "waiting"
HISTORY_NOTICE = "history"
ACCESS_NOTICE = "access"
MODEL_NOTICE = "model"
MCP_NOTICE = "mcp-sign-in"
#: The id of the notice of the drawer's latest answer, when it stopped with an error.
FAILED_NOTICE = "answer:failed"


def resolve_agent(agent: t.Any, model: str | None, **kwargs: t.Any) -> Agent | None:
    """Return the agent a FlowDashApp's ``agent`` and ``agent_model`` options ask for, or None.

    ``False`` turns the agent off; ``None`` gives the default agent only when a
    model is configured; ``True`` requires one; a string is the default
    agent's model; anything else is a ready-made pydantic-ai ``Agent``.
    *kwargs* are passed on to `create_agent`.
    """
    from .assistant import NO_MODEL, default_model

    if agent is False:
        return None
    if agent is None or agent is True:
        model = model or default_model()
        if model is None:
            if agent is True:
                raise ValueError(NO_MODEL)
            return None
        return create_agent(model, **kwargs)
    if isinstance(agent, str):
        return create_agent(agent, **kwargs)
    return agent


def resolve_explore_agent(
    explore_agent: t.Any, agent: Agent, model: t.Any = None, **kwargs: t.Any
) -> Agent | None:
    """Return the agent a FlowDashApp's ``explore_agent`` option asks for, or None.

    ``False`` turns asking in the Explore view off; ``None`` or ``True``
    gives the default Explore agent on *model*, or on the assistant *agent*'s
    own model; a string is the default Explore agent's model; anything else
    is a ready-made pydantic-ai ``Agent``. *kwargs* are passed on to
    `create_explore_agent`.
    """
    if explore_agent is False:
        return None
    if explore_agent is None or explore_agent is True:
        model = model if model is not None else getattr(agent, "model", None)
        if model is None:
            return None
        return create_explore_agent(model, **kwargs)
    if isinstance(explore_agent, str):
        return create_explore_agent(explore_agent, **kwargs)
    return explore_agent


def _overlay_resize_handle(drawer: AgentDrawer):
    """Lay the drawer's resize handle over its edge, so its content starts at its border."""
    handle = getattr(drawer, "_handle", None)
    frame = getattr(drawer, "_frame", None)
    mui_drawer = getattr(drawer, "_drawer", None)
    if handle is None or frame is None or mui_drawer is None:
        return
    handle.stylesheets = [*handle.stylesheets, stylesheet("drawer-handle")]
    frame.styles = {**frame.styles, "position": "relative"}
    # The drawer's paper scrolls nothing itself (its content does), so it need not clip the handle.
    mui_drawer.param.update(
        sx={**(mui_drawer.sx or {}), "overflow": "visible"},
        stylesheets=[*mui_drawer.stylesheets, stylesheet("drawer-clip")],
    )


class _PolicyDeps(FlowDashDeps):
    # Pin only scope the host released for this public request. A later selection
    # might be private, even if it is made while the public agent is still running.
    public_scope: tuple = ()

    @property
    def scope(self):
        return list(self.public_scope)


class AgentSession:
    """Connects an agent to one user's FlowDashApp session.

    The agent works through :class:`~panel_flowdash.agent.live.LiveDashboardOps`
    with the signed-in user's rights, can run what the command palette offers,
    and needs the user's approval to save, delete or share. Its chat, the
    versions it publishes and the pending approvals are in a drawer docked to
    the right of the page, opened from a button in the header.

    With the editor's edit history on (``FlowDash.history``), the runner
    shares the history's ``RunState``, so the drawer's artifact view lists
    every version of the dashboard, the person's edits and the agent's,
    grouped by request, and its Undo, Redo and Revert buttons restore them
    as the editor's undo does. With it off, each edit tool publishes a
    version of the dashboard YAML, and applying an earlier or later version
    loads it into the editor as an import.
    """

    def __init__(
        self,
        app: FlowDashApp,
        agent: Agent,
        models: list | None = None,
        model: str | None = None,
        explore_agent: Agent | None = None,
        explore_model: t.Any = None,
        explore_models: list | None = None,
        entries: t.Sequence[ModelEntry] = (),
        ledger: UsageLedger | None = None,
        model_actions: t.Sequence[dict[str, t.Any]] = (),
        agent_factory: t.Callable | None = None,
        explore_agent_factory: t.Callable | None = None,
    ):
        self.app = app
        # The host's agent factories by surface, and the agents they built by surface and model id.
        self._factories = {"assistant": agent_factory, "explore": explore_agent_factory}
        self._built: dict[tuple[str, str], Agent] = {}
        # The models' limits, fallbacks and settings, by id, and where their spend is counted.
        self.entries = {entry.id: entry for entry in entries}
        self.ledger = ledger
        # The models no entry matched, each warned about once.
        self._unmatched: set[str | None] = set()
        offered = [*(models or ()), *(explore_models or ()), explore_model]
        self._choices: dict[str, ModelChoice] = {}
        # Every choice is kept for matching a runner's model, e.g. the Explore agent's own
        # model object named by the same id as the assistant's.
        self._targets: list[ModelChoice] = []
        # The ids of the models offered since an admin last changed them, None before.
        self._offers = self._model_offers(models or [], explore_models) if entries else None
        # What each model runs with, hashed, to tell which ones an admin edited.
        self._fingerprints = self._model_fingerprints()
        for choice in offered:
            if isinstance(choice, ModelChoice):
                self._choices.setdefault(choice.id, choice)
                self._targets.append(choice)
        if agent_factory is not None and (default := self.model_id(model)) is not None:
            self._built["assistant", default] = agent
        # Explore starts on the first model offered to it, else on its agent's own, else on the assistant's.
        explore_default = (
            explore_models[0].id
            if explore_models
            else explore_model.id
            if isinstance(explore_model, ModelChoice)
            else self.model_id(model)
        )
        #: The model each surface runs until one is picked, e.g. before its composer is shown.
        self.defaults = {"assistant": self.model_id(model), "explore": explore_default}
        if explore_agent_factory is not None and explore_agent is not None and explore_default:
            self._built["explore", explore_default] = explore_agent
        self.ops = LiveDashboardOps(app)
        #: The tools the app and its component libraries add to every run of either agent.
        self.extensions = ExtensionTools(app._agent_tools())
        #: Lets the agent see the dashboard as the user's browser shows it; on the app's page.
        self.camera = self.ops.camera = DashboardCamera()
        # With the Explore view's agent too, one request at a time edits the dashboard.
        self.edit_lock = AgentEditLock()
        self.chat_turns = getattr(app, "_chat_turns", None)
        deps_type = _PolicyDeps if self.chat_turns else FlowDashDeps
        deps = deps_type(
            self.ops,
            edit_lock=self.edit_lock,
            on_edit_wait=self._on_drawer_wait,
            surface="assistant",
        )
        self.actions = palette_actions(app, deps=deps)
        editor = app._editor
        settings = {"model_settings": app.agent_model_settings} if app.agent_model_settings else {}
        self.runner = _SessionRunner(
            self,
            agent,
            editor.edit_history.state if editor.history else RunState(),
            deps=deps,
            approval_policy=self.approval_policy(),
            run_kwargs={
                "toolsets": [ActionToolset(self.actions)] if app.agent_palette else [],
                **settings,
            },
        )
        # An inline insert owns its cursor and request state even while the drawer is busy.
        self.insert_runner = _SessionRunner(
            self,
            agent,
            RunState(),
            deps=deps_type(
                LiveDashboardOps(app), edit_lock=self.edit_lock, surface="report_insert"
            ),
            approval_policy=self.approval_policy(),
            run_kwargs=dict(settings),
        )
        editor._insert_state = self.insert_runner.state
        editor.edit_history.follow(self.insert_runner.state)
        self.insert_runner.state.subscribe(self._note_run)
        editor.agent_state = self.runner.state
        # Runs applied live are this person's requests; a stored history is restored without notifying.
        self.runner.state.subscribe(self._note_run)
        # The Explore view asks its own agent, whose runs the drawer does not show. It builds its
        # answers in an exploration beside the dashboard, so they stay off the canvas and out of
        # the edit history until the person adds one, which takes the edit lock like a request.
        self.explore_runner = None
        self.explorations = None
        if explore_agent is not None:
            self.explorations = ExplorationOps(
                self.ops, identity=lambda: getattr(app, "_identity", None)
            )
            self.explore_runner = _ExploreRunner(
                self,
                explore_agent,
                RunState(),
                deps=deps_type(self.explorations, surface="explore"),
                approval_policy=self.approval_policy(self.explorations),
                run_kwargs=dict(settings),
            )
            self.explore_runner.state.subscribe(self._note_run)
        # Every approval, tool call and model call of either runner goes to the project's audit log.
        trail = app._audit_trail()
        self._audit_stops = [
            trail.watch(runner.state, person=lambda: app._identity.user, asset=app._audit_asset)
            for runner in [*self.runners, self.insert_runner]
        ]
        self._checks: set[asyncio.Future] = set()
        if (doc := pn.state.curdoc) is not None:
            doc.on_session_destroyed(self._destroy)
        # Every model menu offers the same entries below the models, e.g. an admin's way to the AI settings.
        self._model_actions = list(model_actions)
        actions = {"model_actions": list(model_actions)} if model_actions else {}
        chat_params = {"models": list(models), "model_id": model, **actions} if models else {}
        # A single model is named in the chat; there is no pick to remember, and a remembered
        # one is kept for when there is a choice again.
        if len(models or ()) > 1:
            chat_params["remember_model"] = MODEL_KEY
        # The agent's Move to… and Copy to… proposals are confirmed in a card of their own.
        chat_params["approval_factory"] = move_approvals(editor)
        # Each run's steps fold into FlowDash's "What I did" block, as in Explore.
        chat_params["step_group"] = WhatIDid
        # A follow-up typed during an answer waits as a "Next: …" row, unless private chat
        # policy is on: a question queued now would be sent under whatever scope is current then.
        chat_params["queue_while_running"] = not self.chat_turns
        preferences = editor._split_view.preferences
        # Resized within the same bounds as Ask's panel in view mode.
        bounds = {"min_resize_width": ASK_MIN_WIDTH, "max_resize_ratio": ASK_MAX_RATIO}
        self.drawer = AgentDrawer(
            self.runner,
            state=WorkspaceState(self.runner.state),
            title="Ask",
            variant="persistent",
            width=preferences.assistant_width,
            **bounds,
            on_apply=self.apply_version,
            # Someone else's request is redacted for people who may not see what it touched.
            redact_runs=editor.run_redacted,
            chat_params=chat_params,
        )
        #: The notices above the drawer's input, see :class:`~panel_flowdash.ui.chat_steps.ChatNotices`.
        self.notices = ChatNotices(self.drawer.notices)
        # The root run whose failure the stack shows, until the next question or another workspace's runs.
        self._failed_run: str | None = None
        self._drawer_shown: dict[str, ChatNotice] = {}
        self.drawer.state.param.watch(
            lambda *_events: (self._sync_failed(), self._sync_drawer_notices()),
            ["running", "runs"],
        )
        use_what_i_did(self.drawer.chat, self._sync_drawer_notices)
        clear_sent_text(self.drawer.chat)
        dock = self.drawer.chat.pending_dock
        if dock is not None:
            # The dock decides as the person this session asks for, whatever the browser session says.
            dock.user = editor.user
            editor.param.watch(lambda event: setattr(dock, "user", event.new), "user")
        composer = self.drawer.chat.feed.active_widget
        composer.stylesheets = [*composer.stylesheets, stylesheet("composer")]
        _overlay_resize_handle(self.drawer)
        editor.explore_feed.chat_turns = self.chat_turns
        if self.explore_runner is not None:
            if explore_models is not None:
                # Explore is offered other models than the assistant, so it keeps its own pick.
                explore_params = {
                    "models": list(explore_models),
                    "model_id": explore_models[0].id if explore_models else None,
                    **actions,
                }
                if len(explore_models) > 1:
                    explore_params["remember_model"] = f"{MODEL_KEY}-explore"
                editor.explore_feed.attach(
                    self.explore_runner,
                    chat_params=explore_params,
                    foreign=self._drawer_run,
                    explorations=self.explorations,
                    add=self.add_answer,
                    show=self.show_answer,
                    handover=self.hand_over,
                    open_dashboard=self.open_dashboard,
                    copied=self.app._refresh_sidebar_dashboards,
                )
            elif len(models or ()) > 1:
                # The Explore view's composer offers the same models and shares the drawer's pick.
                editor.explore_feed.attach(
                    self.explore_runner,
                    chat_params=chat_params,
                    model_chat=self.drawer.chat,
                    foreign=self._drawer_run,
                    explorations=self.explorations,
                    add=self.add_answer,
                    show=self.show_answer,
                    handover=self.hand_over,
                    open_dashboard=self.open_dashboard,
                    copied=self.app._refresh_sidebar_dashboards,
                )
            else:
                # With nothing to pick, the composer names the Explore agent's own model.
                only = explore_model or agent_model_choice(explore_agent)
                editor.explore_feed.attach(
                    self.explore_runner,
                    chat_params={"models": [only], "model_id": only.id, **actions} if only else {},
                    foreign=self._drawer_run,
                    explorations=self.explorations,
                    add=self.add_answer,
                    show=self.show_answer,
                    handover=self.hand_over,
                    open_dashboard=self.open_dashboard,
                    copied=self.app._refresh_sidebar_dashboards,
                )
        # The drawer opens at the width last dragged to in this browser, see `_fit_drawer`.
        self._fitting = False
        preferences.param.watch(self._fit_drawer, "assistant_width")
        editor._split_view.storage.param.watch(self._fit_drawer, "window_width")
        self.drawer.param.watch(self._on_drawer_resized, "width")
        editor.param.watch(self._on_explore, ["explore", "ask", "editable"])
        # In edit mode Ask is this drawer, opened and closed with the bar's Ask.
        editor.assistant = True
        self.drawer.param.watch(self._on_drawer_toggled, "open")
        self._on_explore()
        self.highlighter = ChangeHighlighter(self)
        self.chrome = SessionChrome(self)
        self.handover = AddHandover(self)
        editor.run_pending = self.run_pending
        editor.ask_report = self.ask_report
        editor.ask_report_models = self._report_ask_models
        self._place_notice(ask_mode_bar(editor, editing=True))
        if self.chat_turns:
            self._place_notice(self.chat_turns.slots["assistant"])
            for runner in self.runners:
                runner.param.watch(self.chat_turns.clear, "model")
        approvals = ApprovalQueue(self.insert_runner.state)
        self._insert_dialog = pn.ui.Dialog(
            approvals, title="Insert into this report", width_option="sm"
        )
        editor._view.append(self._insert_dialog)
        # Offered on a new dashboard until its first request, see FlowDashApp.agent_starters.
        self.starters = StarterQuestions(self)
        self._place_notice(self.starters.view)
        if editor.history:
            editor.edit_history.on_load = self._on_history_loaded
            self.drawer.param.watch(self._on_drawer_open, "open")

        self._workspace = None
        self._inserting_into = None
        self._drafts = {}
        for runner in (self.runner, self.insert_runner):
            runner.state.param.watch(
                self._sync_requests, ["pending_approvals", "pending_questions"]
            )
        editor.param.watch(self._switch_workspace, "dashboard")
        self._switch_workspace()

    def _sync_requests(self, *_):
        # A request can reach its approval step after the user has left. Cancelling
        # closes its pending cards and releases the edit lock for the new workspace.
        for runner, owner in (
            (self.runner, self.runner._workspace),
            (self.insert_runner, self._inserting_into),
        ):
            state = runner.state
            waiting = bool(state.pending_approvals or state.pending_questions)
            if waiting and owner != self._workspace:
                runner.cancel()
            if runner is self.insert_runner:
                self._insert_dialog.open = waiting and owner == self._workspace

    @pn.io.hold()
    def _switch_workspace(self, *_):
        editor = self.app._editor
        asset = editor.dashboard
        key = asset.asset_id if asset is not None else None
        if self._workspace == key:
            if self.chat_turns and editor.is_chat:
                self.chat_turns.clear()
            return
        if self.chat_turns:
            self.chat_turns.clear()
        chat = self.drawer.chat
        composer = chat.feed.active_widget
        if self._workspace is not None:
            self._drafts[self._workspace] = (composer.value_input, chat.mentions, chat.model_id)
        self._workspace = key
        self._sync_requests()
        self.chrome.leave_workspace()
        self.drawer.param.update(open=False, tab="chat")
        self.drawer.state.select(key)
        for runner in self.runners:
            runner.select_workspace(key)
        text, mentions, model = self._drafts.pop(key, ("", [], chat.model_id))
        with edit_readonly(composer):
            composer.value_input = text or ""
        chat.mentions = mentions
        if model and model in {choice.id for choice in chat.models}:
            chat.model_id = model
        chat.tool_labels = TOOL_LABELS
        if self.chat_turns and editor.is_chat and editor.explore_feed.shown:
            self.chat_turns.restore(self)
        if editor.is_report:
            chat.tool_labels = {
                **TOOL_LABELS,
                "get_dashboard": "Read the report",
                "preview_dashboard": "Preview the report",
                "set_title": lambda a: (
                    f"Title the report {title}"
                    if (title := a.get("title"))
                    else "Title the report"
                ),
                "save_dashboard": "Save the report",
                "share_dashboard": "Change who can see the report",
            }

    def _destroy(self, session_context):
        if self.chat_turns:
            self.chat_turns.clear()
            self.chat_turns.scopes.clear()
        cleanups = [runner.close for runner in [*self.runners, self.insert_runner]]
        cleanups.extend(task.cancel for task in self._checks)
        if self.explorations is not None:
            cleanups.append(self.explorations.dispose)
        for cleanup in [*cleanups, *self._audit_stops]:
            try:
                cleanup()
            except Exception:
                logger.exception("Could not clean up an assistant session resource")

    @staticmethod
    def _model_offers(models, explore_models):
        assistant = {choice.id for choice in models}
        return {
            "assistant": assistant,
            "explore": assistant
            if explore_models is None
            else {choice.id for choice in explore_models},
        }

    def set_models(
        self,
        models: list[ModelChoice],
        model: str | None,
        explore_models: list[ModelChoice] | None,
        entries: t.Sequence[ModelEntry],
        ai: Mapping[str, t.Any] | None = None,
    ):
        """Offer *models* from now on, e.g. after an admin added one, keeping each chat's pick if offered.

        *explore_models* are the Explore view's when they are not the assistant's.
        With no models, every request is refused until the person is offered one.
        *ai* is the project file's ``ai`` section the models were made from;
        without it the project file is read again.
        """
        self.entries = {entry.id: entry for entry in entries}
        fingerprints, self._fingerprints = self._fingerprints, self._model_fingerprints(ai)
        edited = {
            model_id
            for model_id in fingerprints.keys() | self._fingerprints.keys()
            if fingerprints.get(model_id) != self._fingerprints.get(model_id)
        }
        # Read before the choices change, while the runners' models still name the old ones.
        running = {runner: self._running_id(runner) for runner in self.runners}
        new = [*models, *(explore_models or ())]
        for choice in new:
            self._choices[choice.id] = choice
        self._offers = self._model_offers(models, explore_models)
        # The earlier choices stay, to name the model a runner was given before.
        self._targets = [
            *new,
            *(
                old
                for old in self._targets
                if not any(c.id == old.id and c.target == old.target for c in new)
            ),
        ]
        actions = {"model_actions": list(self._model_actions)} if self._model_actions else {}
        chat = self.drawer.chat
        ids = [m.id for m in models]
        params: dict[str, t.Any] = {
            "models": list(models),
            "model_id": chat.model_id if chat.model_id in ids else model,
            "remember_model": MODEL_KEY if len(models) > 1 else None,
            **actions,
        }
        chat.param.update(params)
        self._rebuild_edited(edited, running)
        for runner in [*self.runners, self.insert_runner]:
            if not self._offers[runner._surface]:
                runner.model = None
        self.app._editor.param.trigger("ask_report_models")
        if self.explore_runner is None:
            return
        feed = self.app._editor.explore_feed
        if explore_models is not None:
            current = feed.model_options()[1]
            explore_ids = [m.id for m in explore_models]
            explore_params = {
                "models": list(explore_models),
                "model_id": current if current in explore_ids else next(iter(explore_ids), None),
                **actions,
            }
            if len(explore_models) > 1:
                explore_params["remember_model"] = f"{MODEL_KEY}-explore"
            feed.set_chat_params(explore_params)
        else:
            feed.set_chat_params(
                {**params, "model_id": chat.model_id},
                model_chat=chat if len(models) > 1 else None,
            )

    def _model_fingerprints(self, ai: Mapping[str, t.Any] | None = None) -> dict[str, str]:
        if not self.entries:
            return {}
        if ai is None:
            ai = self.app._project_section("ai")
        return {model_id: model_fingerprint(entry, ai) for model_id, entry in self.entries.items()}

    def _running_id(self, runner: _SessionRunner) -> str | None:
        """Return the id of the model *runner*'s next request runs on unless another is picked."""
        target = runner.model
        if target is None:
            target = self.running_model(runner._surface, runner.agent)
        return self.model_id(target)

    def _rebuild_edited(self, edited: set[str], running: dict[_SessionRunner, str | None]):
        """Run the models in *edited* with their new settings from the next request on.

        The agents built on them are built again, and a runner on one of them
        is given the new model, e.g. with the key an admin replaced. An edited
        model the person is no longer offered keeps no choice either, so a
        fallback to it is made from the project file again.
        """
        if not edited:
            return
        for key in [key for key in self._built if key[1] in edited]:
            del self._built[key]
        for model_id in edited - set().union(*self._offers.values()):
            self._choices.pop(model_id, None)
        for runner, model_id in running.items():
            choice = self._choices.get(model_id) if model_id in edited else None
            if choice is not None and model_id in self._offers[runner._surface]:
                runner.model = choice.target

    def open_dashboard(self, dashboard_id: str):
        """Open the dashboard *dashboard_id*, e.g. one a chat's answer was copied onto."""
        from panel_flowdash.app import ASSET_ROUTE_PREFIX

        self.app._request_navigation(f"{ASSET_ROUTE_PREFIX}{dashboard_id}")

    @property
    def runners(self) -> list[_SessionRunner]:
        """The session's runners: the drawer's, then the Explore view's if it has an agent."""
        return [self.runner] + ([self.explore_runner] if self.explore_runner is not None else [])

    def approval_policy(self, ops: DashboardOps | None = None):
        """Return a new approval policy for the session's runners, from the app's rules as they are now.

        It holds back the calls the app's settings, permissions and MCP
        servers ask approval for, e.g. placing a sensitive component. A host
        that changes those rules sets it on each of `runners` again.
        """
        from panel_flowdash.agent.mcp import mcp_approval_rules
        from panel_flowdash.permissions import approval_rules

        app = self.app
        permissions = getattr(app, "_permissions", None) or {}
        mcp_rules = mcp_approval_rules(app._mcp_configs())
        return approval_policy(
            *mcp_rules,
            *app.agent_approval_rules,
            *approval_rules(permissions),
            sensitive_components=self._sensitive_components(),
            ops=ops if ops is not None else self.ops,
            placing_tools=self.extensions.places,
        )

    def _sensitive_components(self) -> list[str]:
        """Return the ids and patterns of the components the app treats as sensitive now."""
        app = self.app
        permissions = getattr(app, "_permissions", None) or {}
        sensitive = list(app.agent_sensitive_components)
        sensitive += [
            p for p in permissions.get("sensitive_components") or () if p not in sensitive
        ]
        sensitive += [cid for cid in app._approval_components() if cid not in sensitive]
        return sensitive

    def _extension_toolsets(self, surface: str, agent, offered: list) -> list:
        """Return the app's and component libraries' toolsets for a run of *agent* in profile *surface*."""
        patterns = self._sensitive_components()
        sensitive = _sensitive_matcher(patterns, self.ops) if patterns else None
        return self.extensions.for_run(surface, agent, sensitive, offered)

    def _mcp_toolsets(self, surface: str) -> list:
        """Build resilient MCP toolsets for *surface* using current config and dynamic auth."""
        from pathlib import Path

        from panel_flowdash.agent.mcp import build_mcp_toolsets
        from panel_flowdash.mcp import project_check_key

        app = self.app
        configs = app._mcp_configs()
        if not configs:
            self.show_notice(surface, MCP_NOTICE, None)
            return []
        project = app._settings_project()
        directory = (
            project.directory
            if project.directory is not None
            else (Path(app.project_dir) if app.project_dir is not None else None)
        )
        # Re-read admin status fresh per run so a demoted admin cannot keep bypassing allowlists.
        is_admin = (
            app._authorize_admin(fresh=True)
            if hasattr(app, "_authorize_admin")
            else bool(getattr(app, "is_admin", False))
        )
        oauth_manager = (
            app._oauth_manager()
            if any(c.is_oauth for c in configs) and hasattr(app, "_oauth_manager")
            else None
        )
        toolsets = build_mcp_toolsets(
            configs,
            surface=surface,
            identity=app._identity,
            is_admin=is_admin,
            tool_authorize=app.tool_authorize,
            allowed_stdio=app._allowed_stdio_commands(),
            allowed_stdio_env=app._allowed_stdio_env(),
            allowed_secret_env=app._allowed_secret_env_vars(),
            directory=directory,
            project_key=project_check_key(project, directory),
            oauth_manager=oauth_manager,
        )
        unconnected = [ts.config.name for ts in toolsets if ts.needs_oauth]
        names = ", ".join(unconnected)
        self.show_notice(
            surface,
            MCP_NOTICE,
            ChatNotice(
                "info",
                f"Connect {names} to use its tools",
                "Sign in to it in MCP settings.",
                icon="key",
            )
            if unconnected
            else None,
        )
        return toolsets

    def surface_notices(self, surface: str) -> ChatNotices | None:
        """Return the notices above the composer of *surface* (``"assistant"`` or ``"explore"``), or None."""
        if surface == "assistant":
            return self.notices
        if surface == "explore":
            editor = self.app._editor
            return editor.explore_feed.notices if editor is not None else None
        return None

    def show_notice(self, surface: str, nid: str, notice: ChatNotice | None):
        """Show *notice* about a state that lasts above the composer of *surface*, or with None clear it.

        A surface without a composer, such as a report's insertion, says it
        in a snackbar instead.
        """
        notices = self.surface_notices(surface)
        if notices is None:
            app = self.app
            if notice is not None and hasattr(app, "_notify"):
                text = f"{notice.title}. {notice.text}" if notice.text else notice.title
                app._notify(notice.severity, text, duration=8000)
            return
        if notice is None:
            notices.clear(nid)
        else:
            notices.show(nid, notice)

    def _extra_capabilities(self) -> list:
        """Return run-scoped capabilities, including dynamic `tool_authorize` when configured."""
        if self.app.tool_authorize is None:
            return []
        from panel_flowdash.agent.mcp import ToolAuthorizeCapability

        return [ToolAuthorizeCapability(self.app._tool_authorized)]

    def model_id(self, target: t.Any) -> str | None:
        """Return the id of the offered model a runner's ``model`` is, or None."""
        if target is None:
            return None
        for choice in self._targets:
            if choice.target is target or choice.target == target or choice.id == target:
                return choice.id
        if isinstance(target, str):
            return target
        # A model object no choice holds, e.g. one a ready-made agent runs, is its
        # configured entry if it runs that model.
        own = model_id_of(target)
        if own is None:
            matched = None
        elif own in self.entries:
            matched = own
        else:
            matched = next((key for key in self.entries if same_model(key, own)), None)
        if matched is None and self.entries and own not in self._unmatched:
            # Its spend can't be counted against any model's limit, so the operator is told once.
            self._unmatched.add(own)
            logger.warning(
                "The model %s matches no configured model, so its spend is not counted "
                "against any limit",
                own or type(target).__name__,
            )
        return matched

    def plan_request(
        self, target: t.Any, surface: str = "assistant"
    ) -> tuple[str | None, dict[str, t.Any], str | None]:
        """Return the model id a request picked as *target* runs with, its run arguments and a note.

        A model over its monthly limit, or over the person's own limit on
        it, gives way to its fallback, noted for the person; the id is None
        when the request is refused.
        """
        picked, done = self._picked(target, surface)
        if done is not None:
            return done
        return self._planned(
            picked, *plan_model(self.entries, picked, self.ledger, self.app._user_id)
        )

    async def plan_request_async(
        self, target: t.Any, surface: str = "assistant"
    ) -> tuple[str | None, dict[str, t.Any], str | None]:
        """`plan_request`, reading the spend off the event loop."""
        picked, done = self._picked(target, surface)
        if done is not None:
            return done
        planned = await asyncio.to_thread(
            plan_model, self.entries, picked, self.ledger, self.app._user_id
        )
        return self._planned(picked, *planned)

    def _picked(self, target: t.Any, surface: str):
        """Return the model id picked as *target*, and the plan when it needs no budget check."""
        picked = self.model_id(target)
        offered = self._offers[surface] if self._offers is not None else None
        if offered is not None and picked not in offered:
            # The picker drops a model taken away, but nothing is left to pick when all are.
            if not offered:
                return picked, (None, {}, "No model is offered to you any more.")
            return picked, (
                None,
                {},
                f"The model {picked} is no longer offered to you: pick another one.",
            )
        if picked is None or not self.entries:
            return picked, (picked, {}, None)
        return picked, None

    def _planned(
        self, picked: str, chosen: str | None, note: str | None
    ) -> tuple[str | None, dict[str, t.Any], str | None]:
        if chosen is None:
            return None, {}, note
        kwargs: dict[str, t.Any] = {}
        if chosen != picked:
            choice = self._choices.get(chosen)
            entry = self.entries.get(chosen)
            if choice is None and entry is not None:
                try:
                    choice = model_choice(entry, self.app._project_section("ai"))
                except SecretError as exc:
                    return None, {}, str(exc)
            kwargs["model"] = choice.target if choice is not None else chosen
        entry = self.entries.get(chosen)
        if entry is not None and entry.settings:
            kwargs["model_settings"] = {**(self.app.agent_model_settings or {}), **entry.settings}
        return chosen, kwargs, note

    def running_model(self, surface: str, agent: t.Any) -> t.Any:
        """Return the model *surface*'s *agent* runs on when none was picked, e.g. before its composer is shown.

        An agent the host's factory built is named by the model it was built
        on; a ready-made one runs its own model.
        """
        for (built_surface, model_id), built in self._built.items():
            if built_surface == surface and built is agent:
                return model_id
        return getattr(agent, "model", None) or self.defaults.get(surface)

    def factory_agent(self, surface: str, model_id: str | None, target: t.Any) -> Agent | None:
        """Return the agent the host's factory for *surface* builds on model *model_id*, or None.

        None when the host gave no factory for *surface*. Each model's agent
        is built once per session, the first time a request runs on it.
        """
        factory = self._factories.get(surface)
        if factory is None or model_id is None:
            return None
        key = (surface, model_id)
        if key not in self._built:
            choice = self._choices.get(model_id)
            if choice is None:
                entry = self.entries.get(model_id)
                choice = (
                    model_choice(entry, self.app._project_section("ai"))
                    if entry is not None
                    else ModelChoice(model_id, model=target)
                )
            self._built[key] = factory(choice.target, choice)
        return self._built[key]

    def budget(self, model_id: str | None) -> _Budget | None:
        """Count private requests per response, without recording a model trace."""
        entry = self.entries.get(model_id)
        if self.ledger is not None and entry is not None:
            return _Budget(entry, self.ledger, self.app._user_id)
        return None

    async def record_spend(self, model_id: str | None, runner: AgentRunner, run_id: str):
        """Count run *run_id*'s provider requests and cost against *model_id*'s monthly spend and the person's.

        One write for the whole run, counting each request the provider was
        sent, failed attempts included, as a capped run counts them one
        response at a time.
        """
        if model_id is None or self.ledger is None:
            return
        run = runner.state.runs.get(run_id)
        if run is None or not (run.requests or run.cost_usd):
            return
        await asyncio.to_thread(
            self.ledger.add,
            model_id,
            sum_costs(u.cost_usd for u in run.usage),
            user=self.app._user_id,
            requests=run.requests,
        )

    @pn.io.hold()
    def _on_explore(self, *events):
        """Open the drawer as Ask in edit mode, close it while the feed is Ask, and bring back a pending approval."""
        editor = self.app._editor
        names = {event.name for event in events}
        exploring = editor.explore or (editor.ask and not editor.editable)
        self.drawer.open_on_approval = not exploring
        pending = self.drawer.state.pending_approvals
        if exploring:
            self.drawer.open = False
        elif editor.editable:
            if "ask" in names:
                self.drawer.open = editor.ask
            elif self.drawer.open:
                # Open as edit mode starts, e.g. as the assistant begins to edit: it is Ask now.
                editor.ask = True
            elif editor.ask or pending:
                self.drawer.open = True
        elif pending:
            self.drawer.open = True
        elif "editable" in names:
            # Ask in edit mode closes with it; view mode gets back its own Ask, see `FlowDash.ask`.
            self.drawer.open = False

    def _on_drawer_toggled(self, event):
        """Keep Ask in step with the drawer: it is Ask in edit mode, and takes the docked feed's place in view mode.

        In view mode the drawer and the docked feed would squeeze the output
        between them, so opening the drawer, e.g. to review an approval,
        turns Ask off, as turning Ask on closes the drawer.
        """
        editor = self.app._editor
        if editor.editable:
            if not editor.explore and editor.ask != event.new:
                editor.ask = event.new
        elif event.new and editor.ask:
            editor.set_ask_aside()
        elif not event.new:
            editor.end_ask_aside()

    def _fit_drawer(self, *_events):
        """Open the drawer at the width last dragged to, no wider than half the window beside the page.

        As the window narrows the drawer keeps to half of it, like Ask's panel
        in view mode, and widening it brings back the width dragged to. Below
        `OVERLAY_BELOW` it covers the page instead, up to the screen's width.
        """
        split = self.app._editor._split_view
        width = split.preferences.assistant_width
        window = split.storage.window_width
        if window is not None and window >= OVERLAY_BELOW:
            width = min(width, max(ASK_MIN_WIDTH, int(window * ASK_MAX_RATIO)))
        self._fitting = True
        try:
            self.drawer.width = width
        finally:
            self._fitting = False

    def _on_drawer_resized(self, event):
        # A width fitted to the window is not one the person dragged to.
        if not self._fitting:
            self.app._editor._split_view.preferences.assistant_width = event.new

    async def add_answer(self, run: str, node: str) -> str:
        """Add the answer *node* of Explore run *run* to the dashboard and return its name there.

        It waits for a request of the assistant that is editing the
        dashboard, and is one turn of *run* and one version of the history.
        """
        name = await self.explorations.add_to_dashboard(
            run,
            node,
            question=self.explore_runner.questions.get(run),
            edit_lock=self.edit_lock,
            on_wait=self._on_add_wait,
        )
        self.publish_agent_layout(run)
        return name

    def _on_add_wait(self, waiting: str | None):
        """Say that an add waits, in the feed, and on the tiles once an add from view mode left it."""
        editor = self.app._editor
        editor.explore_feed.show_waiting(waiting)
        if waiting is None or not editor.feed_shown:
            self.handover.waiting(waiting)

    def run_pending(self, turn_id: str):
        """Ask the assistant the question of the pending turn *turn_id*, as the turn's request.

        The request is an ordinary one, shown in the drawer's chat, and its
        edits answer the turn, so the question's block in the report shows
        the nodes it builds. Only editors may run a question; one asked while
        the assistant is busy is sent once it is done. A question already
        asked and not yet answered is not asked again.
        """
        editor = self.app._editor
        if editor.read_only:
            raise PermissionError("Only editors can run the report's questions.")
        if turn_id in editor.running_pending:
            return
        turn = next((t for t in editor.turns if t.id == turn_id), None)
        if turn is None or turn.status != "pending" or not turn.question:
            raise ValueError(f"{turn_id!r} is not a question waiting to be run.")
        editor.running_pending = [*editor.running_pending, turn_id]
        self.chrome.ask(turn.question, turn=turn_id)

    def pending_done(self, turn_id: str):
        """Note that the request asking the pending turn *turn_id*'s question ended, or never started."""
        editor = self.app._editor
        if turn_id in editor.running_pending:
            editor.running_pending = [t for t in editor.running_pending if t != turn_id]

    def _report_ask_models(self):
        """Return ``(models, model_id, runner, remember, actions)`` for the report inline model picker."""
        chat = self.drawer.chat
        models = list(chat.models or ())
        return (models, chat.model_id, self.runner, chat.remember_model, list(self._model_actions))

    def ask_report(
        self,
        prompt: str,
        index: int,
        *,
        model_id: str | None = None,
        on_progress: t.Callable[[str], None] | None = None,
        on_done: t.Callable[[], None] | None = None,
        on_error: t.Callable[[str], None] | None = None,
        on_cancel: t.Callable[[], None] | None = None,
    ) -> t.Callable[[], None]:
        """Run an inline Ask prompt in the Report view, inserting ordinary blocks at *index*.

        Returns a zero-argument callable that cancels the in-flight request.
        The prompt is kept as the blocks' turn provenance, never shown in the
        report body, and the entire insertion is one undoable history edit.
        """
        editor = self.app._editor
        if editor.read_only:
            raise PermissionError("Only editors can use Ask in the report.")
        prompt = prompt.strip()
        if not prompt:
            if on_error is not None:
                on_error("Enter a prompt first.")
            return lambda: None
        runner = self.insert_runner
        if self._inserting_into is not None:
            if on_error is not None:
                on_error("Ask is busy with another request. Try again once it finishes.")
            return lambda: None

        run_id = f"run-{uuid.uuid4().hex[:16]}"
        self._inserting_into = self._workspace
        cancelled = False
        task_ref: list[asyncio.Task] = []

        def cancel():
            nonlocal cancelled
            cancelled = True
            if runner.run_id == run_id:
                runner.cancel()
            for task in task_ref:
                if not task.done():
                    task.cancel()

        def on_event(event):
            if (
                on_progress is not None
                and isinstance(event, ToolCallStart)
                and event.run_id == run_id
            ):
                label = _step_label(event.tool_name)
                on_progress(f"{label}…")

        async def run():
            if cancelled or self._inserting_into != self._workspace:
                self._inserting_into = None
                if on_cancel is not None:
                    on_cancel()
                return
            task = asyncio.current_task()
            if task is not None:
                task_ref.append(task)
            # Keep completed runs for How was this made?, but not as model context.
            runner.clear()
            runner.transcript = []
            runner.agent = self.runner.agent
            runner.model = self.runner.model
            unsubscribe = runner.state.subscribe(on_event)
            runner.report_insert = ReportInsertion(index=index)
            kwargs: dict[str, t.Any] = {"run_id": run_id}
            if model_id is not None:
                choice = self._choices.get(model_id)
                kwargs["model"] = choice.target if choice is not None else model_id
            try:
                await runner.run(prompt, **kwargs)
            except asyncio.CancelledError:
                if on_cancel is not None:
                    on_cancel()
                return
            except Exception as exc:
                logger.exception("Inline Ask in the report failed")
                if cancelled:
                    if on_cancel is not None:
                        on_cancel()
                elif on_error is not None:
                    on_error(error_text(exc) or "The request failed.")
                return
            finally:
                unsubscribe()
                self._inserting_into = None
                runner.report_insert = None

            if cancelled or runner._last_cancelled:
                if on_cancel is not None:
                    on_cancel()
                return
            failure = runner._last_refusal or runner.error
            if failure:
                if on_error is not None:
                    on_error(str(failure))
                return
            if on_done is not None:
                on_done()

        pn.state.execute(run)
        return cancel

    def hand_over(self, name: str, surface: str = "workspace", saved: str | None = None):
        """Hand the dashboard node *name*, just added from Ask in view mode, to the assistant; see `AddHandover.hand_over`."""
        self.handover.hand_over(name, surface, saved)

    def show_answer(self, name: str):
        """Show the tiles, leaving the Explore view or the report, and mark the dashboard node *name*, e.g. an answer just added.

        A standalone report has no tiles, so it stays on its document.
        """
        editor = self.app._editor
        if editor.is_report:
            return
        if editor.editable and editor.mode == "wiring":
            editor.mode = "dashboard"
        editor.surface = "workspace"
        self.highlighter.show({name: "add"})

    def _note_run(self, event):
        if isinstance(event, RunStarted) and event.parent_run_id is None:
            self.app._editor.note_own_run(event.run_id)

    def _drawer_run(self, run_id: str) -> bool:
        """Whether *run_id* is a run of the drawer's assistant, in this session or the stored history."""
        return run_id in self.runner.state.runs

    def _latest_drawer_run(self) -> str | None:
        """Return the latest root run shown in the drawer, of the open workspace and its current conversation."""
        roots = [r.run_id for r in self.drawer.state.runs.values() if r.parent_run_id is None]
        return roots[-1] if roots else None

    def _sync_drawer_notices(self):
        """Show the notices of the drawer's latest answer's steps in the stack, until another run takes over."""
        latest = self._latest_drawer_run()
        shown: dict[str, tuple[ChatNotice, WhatIDid, t.Any]] = {}
        for group in self.drawer.chat._groups.values():
            if isinstance(group, WhatIDid) and latest is not None and group.run_id == latest:
                for view, (key, _) in zip(group.notice_views, group._notice_keys, strict=True):
                    shown[f"{ANSWER_NOTICE}{key}"] = (view.notice, view)
        for gone in self._drawer_shown.keys() - shown.keys():
            self.notices.clear(gone)
        for nid, (notice, view) in shown.items():
            if self._drawer_shown.get(nid) != notice:
                self.notices.show(
                    nid,
                    notice,
                    group="needs_you",
                    on_action=view.on_stack_action,
                    run_id=latest,
                )
        self._drawer_shown = {nid: notice for nid, (notice, _) in shown.items()}

    def _sync_failed(self):
        """Show the drawer's latest answer in the stack while it is one that stopped with an error.

        Only the drawer's own view counts: another workspace's runs and a reset conversation clear the row.
        The drawer's chat still shows the error under the answer as well.
        """
        state = self.drawer.state
        latest = self._latest_drawer_run()
        run = state.runs.get(latest) if latest is not None else None
        error = None
        if run is not None and run.status == "error" and not state.running:
            error = next(
                (
                    item
                    for item in reversed(state.items)
                    if getattr(item, "kind", None) == "error"
                    and root_run_id(state.runs, item.run_id) == latest
                ),
                None,
            )
        if error is None:
            if self._failed_run is not None:
                self._failed_run = None
                self.notices.clear(FAILED_NOTICE)
            return
        if self._failed_run == latest:
            return
        self._failed_run = latest
        chat = self.drawer.chat
        self.notices.show(
            FAILED_NOTICE,
            failed_notice(state, error, chat.models, chat.model_id),
            group="needs_you",
            on_action=partial(self._retry_failed, run_id=latest, workspace=self._workspace),
            run_id=latest,
        )

    def _failed_question(self, run_id: str, workspace) -> str | None:
        """Return the question of the failed answer *run_id* while the stack still offers it for *workspace*."""
        state = self.drawer.state
        if (
            workspace != self._workspace
            or run_id != self._failed_run
            or run_id not in state.runs
            or state.running
        ):
            return None
        return next(
            (
                m.content
                for m in state.messages.values()
                if m.role == "user" and m.content and root_run_id(state.runs, m.run_id) == run_id
            ),
            None,
        )

    def _retry_failed(self, action, picked, *, run_id: str, workspace):
        """Ask the failed answer's question again, on the model *picked* for Retry with another model.

        The workspace may change before the scheduled retry runs, so it checks again then.
        """
        if action.action == "details" or self._failed_question(run_id, workspace) is None:
            return
        model_id = picked.get("model_id") if isinstance(picked, dict) else None

        async def retry():
            question = self._failed_question(run_id, workspace)
            if question is None:
                return
            chat = self.drawer.chat
            if action.action == "retry_with" and model_id:
                chat.model_id = model_id
            await chat.submit(question)

        pn.state.execute(retry, schedule=True)

    def _on_drawer_wait(self, waiting: str | None):
        """Say above the drawer's input that its request waits for *waiting*, or stop saying it."""
        if waiting is None:
            self.notices.clear(WAITING_NOTICE)
            return
        self.notices.show(
            WAITING_NOTICE,
            ChatNotice("info", f"Waiting for {waiting} to finish…", icon="hourglass_empty"),
            dismissible=False,
        )

    def _place_notice(self, notice):
        """Put a notice above the drawer's body, or leave it out if the drawer has changed.

        AgentDrawer has no slot for a host's notices yet, so this reaches into its layout.
        """
        content = getattr(self.drawer, "_content", None)
        if not isinstance(content, pn.layout.ListLike):
            return
        body = getattr(self.drawer, "_body", None)
        index = next((i for i, obj in enumerate(content.objects) if obj is body), None)
        if index is None:
            content.append(notice)
        else:
            content.insert(index, notice)

    def _on_drawer_open(self, event=None):
        """Load the dashboard's stored history while the drawer is open, so it lists its versions."""
        history = self.app._editor.edit_history
        history.shown = self.drawer.open
        if history.shown:
            history.load()

    def _on_history_loaded(self):
        refused = self.app._editor.edit_history.refused
        if not refused:
            self.notices.clear(HISTORY_NOTICE)
            return
        self.notices.show(
            HISTORY_NOTICE,
            ChatNotice("warning", "The edit history can't be shown", refused, icon="history"),
        )

    def publish_user_edits(self):
        """Publish the open dashboard as a version if it changed since the agent last saw it.

        Runs before every request to the agent, so the versions include the
        user's own edits and the agent is told about them. With the edit
        history on, the edit in progress is published instead, since every
        other edit already is.
        """
        history = self.app._editor.edit_history
        if history.active:
            history.flush()
            return
        self._publish_changes()

    def publish_agent_layout(self, run_id: str | None):
        """Publish the tiles laid out when the agent's request *run_id* ended as its version.

        The editor lays out the tiles a request adds once it ends (see
        ``FlowDashDeps.start_request``), after its last tool published the
        dashboard. With the edit history on, that layout is part of the
        request's own version instead.
        """
        editor = self.ops.editor
        released, editor._layout_released = editor._layout_released, False
        if released and not editor.edit_history.active:
            self._publish_changes(run_id=run_id, actor="agent")

    def _publish_changes(self, **who):
        current = self.app._current_dashboard
        if current is None:
            return
        artifact_id = f"dashboard:{current.asset_id}"
        state = self.runner.state
        artifact = state.artifacts[artifact_id] if artifact_id in state.artifacts else None
        latest = artifact.applied_version if artifact is not None else None
        if latest is None:
            return
        try:
            canvas = self.ops.snapshot()
        except PermissionError:
            return
        if read_revision(latest.value) == canvas.revision:
            return
        state.publish_artifact(
            artifact_id,
            canvas.versioned_text,
            kind=ARTIFACT_KIND,
            title=current.title,
            applied=True,
            **who,
        )

    def dock(self, content):
        """Return the page *content* with the agent's drawer docked to its right."""
        # Setting the same content again makes the drawer wrap it anew, which
        # remounts it in the browser.
        if self.drawer.main is not content:
            self.drawer.main = content
        return self.drawer

    async def apply_version(self, artifact: Artifact, version: ArtifactVersion) -> bool:
        """Make the open dashboard match a published *version* of it, as an import.

        When the canvas has changes the agent did not publish, typically the
        user's own edits, the user confirms that applying the version drops them.
        """
        history = self.app._editor.edit_history
        if history.active:
            return await self._restore(history, artifact, version)
        current = self.app._current_dashboard
        if current is None or artifact.artifact_id != f"dashboard:{current.asset_id}":
            raise ValueError("That version belongs to a dashboard that is not open.")
        latest = artifact.applied_version
        based_on = read_revision(latest.value) if latest is not None else None
        if based_on != self.ops.revision() and not await self._confirm_overwrite(version):
            return False
        revision = self.ops.revision()
        try:
            # Published versions contain full snapshots, not the markers sent to the model.
            issues = await self.ops.replace_yaml_async(
                parse_yaml(version.value), revision=revision
            )
        except OperationError as exc:
            if self.ops.revision() != revision or self.app._current_dashboard is not current:
                raise ValueError(
                    "The dashboard changed while this version was being restored, so it was "
                    "not restored. Try again."
                ) from exc
            raise
        failed = [i for i in issues if i.severity == "error" and i.path.startswith("nodes.")]
        if failed:
            problems: dict[str, list[str]] = {}
            for issue in failed:
                problems.setdefault(issue.path.split(".")[1], []).append(issue.message)
            self._notify_failed_checks(version, problems)
        return True

    async def _restore(self, history, artifact: Artifact, version: ArtifactVersion) -> bool:
        """Restore *version* through the edit history and report its config checks afterwards.

        The version's components are imported off the event loop and the
        restore changes only what differs, so the drawer's button stops
        spinning as soon as the canvas matches. The config checks then run
        in the background, bounded by ``RESTORE_CHECK_TIMEOUT``, and tell
        the user which nodes fail. A refused restore is reported too.
        """
        editor = self.app._editor
        try:
            await editor.ensure_components_loaded_async(components_of(version.value))
            history.restore(artifact, version)
        except Exception as exc:
            self.app._notify(
                "error", f"v{version.version} was not restored: {error_text(exc)}", duration=8000
            )
            raise
        task = asyncio.ensure_future(self._report_checks(version))
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)
        return True

    async def _report_checks(self, version: ArtifactVersion):
        try:
            problems = await asyncio.wait_for(
                self.ops._canvas_problems_async(self.app._editor), RESTORE_CHECK_TIMEOUT
            )
        except TimeoutError:
            self.app._notify(
                "warning",
                f"Restored v{version.version}; its config checks did not finish in time.",
                duration=8000,
            )
            return
        except Exception:
            logger.exception("The config checks of a restored version failed")
            return
        if problems:
            names = self.ops._names()
            self._notify_failed_checks(
                version, {names.get(iid, iid): found for iid, found in problems.items()}
            )

    def _notify_failed_checks(self, version: ArtifactVersion, problems: dict[str, list[str]]):
        n = len(problems)
        self.app._notify(
            "warning",
            f"Restored v{version.version}, but {n} "
            f"{'node fails its' if n == 1 else 'nodes fail their'} config checks: "
            + "; ".join(
                f"{name}: {message}" for name, found in problems.items() for message in found
            ),
            duration=10000,
        )

    async def _confirm_overwrite(self, version: ArtifactVersion) -> bool:
        if pn.state.curdoc is None or pn.state.curdoc.session_context is None:
            return False
        answer = asyncio.get_running_loop().create_future()

        def decide(value):
            def handler(_event):
                if not answer.done():
                    answer.set_result(value)

            return handler

        confirm(
            f"Apply version {version.version}?",
            "The dashboard has changes made after the assistant's last edit. "
            "Applying this version replaces them.",
            on_confirm=decide(True),
            on_cancel=decide(False),
            confirm_label="Apply and drop changes",
            cancel_label="Keep my changes",
            destructive=True,
        )
        self._checks.add(answer)
        try:
            return await answer
        finally:
            self._checks.discard(answer)


@dataclass
class _Budget(AbstractCapability):
    """Count each provider response before requesting another step of a capped run."""

    entry: ModelEntry
    ledger: UsageLedger
    user: str

    async def before_model_request(self, ctx, request_context):
        chosen, note = await asyncio.to_thread(
            plan_model, {self.entry.id: self.entry}, self.entry.id, self.ledger, self.user
        )
        if chosen is None:
            raise OperationError(note)
        return request_context

    async def after_model_request(self, ctx, *, request_context, response):
        from panel_flowdash.model_node import response_costs

        costs = list(response_costs(response))
        # Written before the next step's check reads the spend.
        await asyncio.to_thread(
            self.ledger.add,
            self.entry.id,
            sum_costs(costs),
            user=self.user,
            requests=len(costs),
        )
        return response


class _SessionRunner(AgentRunner):
    """Publishes the user's own edits before each request, so versions stay truthful.

    Each request is pinned to the dashboard open when the user sent it, and
    ends the turn of the user's own edits, so those made after it form a new one.
    """

    _surface = "assistant"

    def __init__(self, session: AgentSession, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._session = session
        #: The id of the pending turn the next request answers, if any, see ``FlowDash.answer_pending``.
        self.answering: str | None = None
        #: Active inline report insertion for the next request, if any, see ``AgentSession.ask_report``.
        self.report_insert: ReportInsertion | None = None
        self._last_refusal: str | None = None
        self._last_cancelled: bool = False
        self._workspace = None
        self._threads = {}
        self._run_lock = asyncio.Lock()

    def select_workspace(self, key):
        # A running request still owns its transcript until the adapter has
        # recorded its last model response, even if navigation finished first.
        if self.running or self._workspace == key:
            return
        if self._workspace is not None:
            self._threads[self._workspace] = (self.messages, self.transcript, self._notes)
        self._workspace = key
        messages, transcript, self._notes = self._threads.pop(key, ([], [], []))
        self.messages = messages
        self.transcript = transcript

    def _note_artifact_change(self, event):
        # A request's own version is published as its run ends; the model made those edits.
        if getattr(event, "actor", None) == "agent" and event.run_id == self.run_id:
            return
        # Merged as they come, so the notes stay short however long the person edits.
        super()._note_artifact_change(event)
        self._notes[:] = _collapse_notes(self._notes)

    def _run_id(self, given: str | None) -> str:
        return given or f"run-{uuid.uuid4().hex[:16]}"

    def cancel(self):
        if self._session.chat_turns:
            self._session.chat_turns.cancel(self.deps.surface)
        super().cancel()

    async def run(self, prompt=None, **kwargs):
        # The drawer can accept a question while another workspace still owns
        # the runner. Wait for its transcript to be saved before pinning this turn.
        workspace = self._session._workspace
        conversation = self._drawer_conversation()
        answering, self.answering = self.answering, None
        turns = self._session.chat_turns
        if turns and self._run_lock.locked():
            # Never reclassify a queued question under a different scope.
            self._session.app._notify("info", "Wait for the current answer before asking again.")
            return None
        async with self._run_lock:
            if workspace != self._session._workspace:
                self._session.app._notify(
                    "info", "Ask cancelled the queued question because you switched workspaces."
                )
                return None
            if conversation != self._drawer_conversation():
                # A new conversation, or leaving the workspace and coming back, started while this waited.
                self._session.app._notify(
                    "info", "Ask cancelled the queued question because the conversation changed."
                )
                return None
            if turns:
                self._last_refusal = None
                self._last_cancelled = False
                if self._refuse_viewer():
                    return None
                return await turns.dispatch(self, prompt, answering, kwargs)
            return await self._run_request(prompt, answering, kwargs)

    def _drawer_conversation(self) -> int | None:
        """Return the drawer's conversation generation when this is the drawer's runner."""
        drawer = getattr(self._session, "drawer", None)
        if drawer is None or self._session.runner is not self:
            return None
        return drawer.state.generation

    def _refuse_viewer(self) -> bool:
        """Refuse an edit-surface request on a dashboard the person may only view."""
        app = self._session.app
        if (
            self._surface == "explore"
            or app._current_dashboard is None
            or not app._editor.read_only
        ):
            return False
        # The assistant edits the open asset, so a viewer's request never reaches it.
        self._last_refusal = "You may only view this dashboard, so Ask cannot change it."
        app._notify("info", self._last_refusal)
        return True

    async def _run_request(self, prompt, answering, kwargs):
        # The id is known before the run starts, so its turn, version and tile layout are
        # kept apart from those of the other surface's runner if both run at once.
        run_id = kwargs["run_id"] = self._run_id(kwargs.get("run_id"))
        self._last_refusal = None
        self._last_cancelled = False
        app = self._session.app
        if not app._assistant_still_allowed():
            self._last_refusal = "You no longer have access to Ask."
            self._session.show_notice(
                self._surface,
                ACCESS_NOTICE,
                ChatNotice(
                    "error", self._last_refusal, "Ask an admin to give it back.", icon="lock"
                ),
            )
            return None
        self._session.show_notice(self._surface, ACCESS_NOTICE, None)
        if self._refuse_viewer():
            return None
        # Approval rules, MCP servers and sensitive components changed in Admin apply on this run.
        self.approval_policy = self._session.approval_policy(self.deps.ops)
        mcp_toolsets = self._session._mcp_toolsets(self._surface)

        target = kwargs.get("model", self.model)
        if target is None:
            target = self._session.running_model(self._surface, self.agent)
        model_id, model_kwargs, note = await self._session.plan_request_async(
            target, self._surface
        )
        # Said until a request plans without a note, e.g. once the month's limit is reset.
        self._session.show_notice(
            self._surface,
            MODEL_NOTICE,
            ChatNotice("warning" if model_id else "error", note, icon="smart_toy")
            if note
            else None,
        )
        if model_id is None and note:
            self._last_refusal = note
            return None
        # The limit's fallback wins over a model the caller passed.
        kwargs = {**kwargs, **model_kwargs}
        extra_caps = self._session._extra_capabilities()
        budget = self._session.budget(model_id)
        if budget and (
            budget.entry.monthly_limit is not None or budget.entry.person_limit is not None
        ):
            extra_caps.append(budget)
            model_to_record = None
        else:
            model_to_record = model_id
        if extra_caps:
            base_caps = list(self.run_kwargs.get("capabilities") or ())
            caller_caps = list(kwargs.get("capabilities") or ())
            kwargs = {**kwargs, "capabilities": [*base_caps, *caller_caps, *extra_caps]}
        try:
            agent = self._session.factory_agent(
                self._surface, model_id, kwargs.get("model", self.model)
            )
        except Exception as exc:
            logger.exception("The agent for %s could not be built", model_id)
            self._last_refusal = f"The model {model_id} cannot be used: {error_text(exc)}"
            self._session.show_notice(
                self._surface,
                MODEL_NOTICE,
                ChatNotice(
                    "error",
                    f"The model {model_id} cannot be used",
                    error_text(exc),
                    icon="smart_toy",
                ),
            )
            return None
        if agent is not None:
            self.agent = agent
            # The host's agent runs on the model it was built with, e.g. one it wrapped.
            kwargs["model"] = getattr(agent, "model", None) or kwargs.get("model", self.model)
        # An insertion waiting on the runner reaches deps.ops only once the request starts.
        profile = "report_insert" if self.report_insert else self.deps.profile
        base_toolsets = list(self.run_kwargs.get("toolsets") or ())
        palette = [ts for ts in base_toolsets if isinstance(ts, ActionToolset)]
        if palette and profile not in PALETTE_PROFILES:
            base_toolsets = [ts for ts in base_toolsets if ts not in palette]
        extra_toolsets = list(kwargs.get("toolsets") or ())
        offered = [*base_toolsets, *extra_toolsets, *mcp_toolsets]
        added = [
            *mcp_toolsets,
            *self._session._extension_toolsets(profile, self.agent, offered),
        ]
        if added or (palette and profile not in PALETTE_PROFILES):
            kwargs = {**kwargs, "toolsets": [*base_toolsets, *extra_toolsets, *added]}
        editor = self._session.ops.editor
        editor.end_turn()
        self._session.publish_user_edits()
        self.deps.start_request(prompt if isinstance(prompt, str) else None, run_id)
        # The toolsets the run gets: the caller's replace the runner's own unless some were added.
        effective = kwargs["toolsets"] if "toolsets" in kwargs else self.run_kwargs.get("toolsets")
        self.deps.offers_palette = any(isinstance(ts, ActionToolset) for ts in effective or ())
        if answering is not None:
            try:
                editor.answer_pending(answering, run_id)
            except ValueError:
                # Taken back or answered meanwhile: the request runs as an ordinary one.
                pass
        insert, self.report_insert = self.report_insert, None
        if insert is None:
            try:
                return await super().run(prompt, **kwargs)
            finally:
                self.deps.end_request()
                self._session.publish_agent_layout(run_id)
                self.select_workspace(self._session._workspace)
                await self._session.record_spend(model_to_record, self, run_id)

        try:
            refusal = await self.deps.wait_to_edit(run_id) or self.deps.check_pin(run_id)
            if refusal:
                raise OperationError(refusal)
        except BaseException:
            self.deps.end_request()
            raise
        before = editor.edit_history.snapshot()
        artifact_id = editor.edit_history.artifact_id
        dirty = editor.dirty
        self.deps.ops.report_insert = insert
        try:
            with editor.edit_history.hold_request(run_id):
                try:
                    output = await super().run(prompt, **kwargs)
                except asyncio.CancelledError:
                    self._last_cancelled = True
                    editor.edit_history.rollback_request(
                        run_id, *before, dirty=dirty, artifact_id=artifact_id
                    )
                    raise
                except Exception:
                    editor.edit_history.rollback_request(
                        run_id, *before, dirty=dirty, artifact_id=artifact_id
                    )
                    raise
                if _run_was_cancelled(self.state, run_id):
                    self._last_cancelled = True
                    editor.edit_history.rollback_request(
                        run_id, *before, dirty=dirty, artifact_id=artifact_id
                    )
                    return None
                if self.error:
                    editor.edit_history.rollback_request(
                        run_id, *before, dirty=dirty, artifact_id=artifact_id
                    )
                    return None
                if (
                    editor.edit_history.artifact_id == artifact_id
                    and self.deps.check_pin(run_id) is None
                ):
                    _finalize_report_insert(
                        editor,
                        insert,
                        run_id,
                        prompt if isinstance(prompt, str) else None,
                        output,
                    )
                else:
                    self._last_cancelled = True
                    editor.edit_history.rollback_request(
                        run_id, *before, dirty=dirty, artifact_id=artifact_id
                    )
                    return None
                return output
        finally:
            self.deps.ops.report_insert = None
            self.deps.end_request()
            self._session.publish_agent_layout(run_id)
            await self._session.record_spend(model_to_record, self, run_id)


class _ExploreRunner(_SessionRunner):
    """Runs the Explore view's agent, with run ids that mark its turns as the Explore view's.

    Each run works on the open dashboard's exploration (``deps.ops`` is an
    ``ExplorationOps``), brought up to date with the dashboard first. In a
    chat, its answers are stored on the chat as it ends.
    """

    _surface = "explore"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        #: What was asked in each run, for the turn adding one of its answers to the dashboard.
        self.questions: dict[str, str] = {}

    async def _run_request(self, prompt, answering, kwargs):
        run_id = kwargs["run_id"] = self._run_id(kwargs.get("run_id"))
        exploration = self.deps.ops.exploration()
        exploration.sync()
        if isinstance(prompt, str):
            self.questions[run_id] = prompt
        try:
            return await super()._run_request(prompt, answering, kwargs)
        finally:
            # The answers keep the question; the run's own bookkeeping ends with it.
            self.deps.ops.record_answers(exploration, run_id, self.questions.pop(run_id, None))
            self.deps.ops.end_run(run_id)
            exploration.note_run(run_id, keep=self.deps.ops.MAX_RUNS)
            self.deps.ops.save_chat(exploration)
            # The feed may already have processed RunFinished before the answers existed.
            self._session.ops.editor.explore_feed._schedule()

    def _run_id(self, given: str | None) -> str:
        if given:
            # A run id given by the caller is marked too, so its turn is still known as Explore's.
            return given if is_explore_run(given) else f"{EXPLORE_RUN_PREFIX}{given}"
        return f"{EXPLORE_RUN_PREFIX}{uuid.uuid4().hex[:16]}"


_PUBLISHED_NOTE = re.compile(
    r"The app published versions? (\d+)(?: to (\d+))? of the artifact (.+?)"
    r"( and now holds (?:it|the latest))?\."
)


def _collapse_notes(notes: list[str]) -> list[str]:
    """Merge the runner's notes about consecutive versions of one artifact into one.

    With the edit history every edit the person makes is a version, so the
    model would otherwise read a line for each drag before the next request.
    """
    collapsed: list[str] = []
    previous: tuple[str, str] | None = None
    for note in notes:
        match = _PUBLISHED_NOTE.fullmatch(note)
        if match is None:
            collapsed.append(note)
            previous = None
            continue
        first, last, name, held = match[1], match[2] or match[1], match[3], match[4]
        if previous is not None and previous[1] == name:
            first = previous[0]
            collapsed.pop()
        if first == last:
            collapsed.append(note)
        else:
            held = " and now holds the latest" if held else ""
            collapsed.append(
                f"The app published versions {first} to {last} of the artifact {name}{held}."
            )
        previous = (first, name)
    return collapsed


#: The localStorage key under which the browser remembers the model a person picked.
MODEL_KEY = "flowdash-agent-model"

#: Seconds the drawer waits for the config checks of a restored version before it gives up on them.
RESTORE_CHECK_TIMEOUT = 15


def _step_label(tool_name: str) -> str:
    entry = TOOL_LABELS.get(tool_name)
    if isinstance(entry, str):
        return entry
    if callable(entry):
        try:
            return entry({})
        except Exception:
            logger.debug("Could not format step label for tool %r", tool_name, exc_info=True)
    return tool_name.replace("_", " ").capitalize()


def _run_was_cancelled(state: RunState, run_id: str) -> bool:
    run = state.runs.get(run_id)
    if run is not None and run.status == "cancelled":
        return True
    return any(
        isinstance(ev, RunError) and ev.run_id == run_id and ev.code == "cancelled"
        for ev in reversed(state.events)
    )


#: Bare acknowledgements never pasted into the report as prose by inline Ask.
_REPORT_INSERT_NO_PROSE = frozenset({"done", "ok", "okay", "none"})


def _finalize_report_insert(
    editor,
    insert: ReportInsertion,
    run_id: str,
    prompt: str | None,
    output: t.Any,
) -> None:
    """Place the assistant's text reply and any remaining leaf outputs at *insert* in one turn."""
    from panel_flowdash.report import (
        blocks_from_markdown,
        report_blocks,
        shows_table,
        turn_outputs,
    )
    from panel_flowdash.turns import agent_edits

    tail: list[dict[str, t.Any]] = []
    turn = next((t for t in editor.turns if t.run == run_id), None)
    if turn is not None:
        items = {item["instance_id"]: item for item in editor._tile_items}
        for iid in turn_outputs(editor, turn.id):
            if editor.report_shows(iid):
                continue
            item = items.get(iid)
            if item is None or "placeholder" in item:
                continue
            if editor._tile_box(item).kind == "control":
                continue
            if shows_table(editor, item, {}) or not editor._plumbing([iid]):
                tail.append({"node": iid})

    prose: list[dict[str, t.Any]] = []
    if not insert.explicit_blocks and isinstance(output, str) and output.strip():
        normalized = output.strip().rstrip(".!").strip().lower()
        if normalized not in _REPORT_INSERT_NO_PROSE:
            prose = blocks_from_markdown(output)

    if not prose and not tail:
        return

    with agent_edits(run_id, prompt):
        current = editor.report
        if current is None:
            current = {"blocks": report_blocks(editor).blocks}
        blocks = list(current["blocks"])
        head_at = min(insert.index, len(blocks))
        if prose:
            blocks[head_at:head_at] = prose
        tail_at = min(insert.index + len(prose) + insert.inserted, len(blocks))
        if tail:
            blocks[tail_at:tail_at] = tail
        editor.set_report(
            {**current, "blocks": blocks},
            label="Added content to the report",
            coalesce=False,
        )
