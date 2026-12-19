"""Host-controlled turns. Only an explicit PUBLIC decision enters the ordinary chat runner."""

from __future__ import annotations

import asyncio
import inspect
import typing as t
from dataclasses import dataclass, field

import panel as pn
import param
from panel.viewable import Viewable
from panel_agents.security import untrusted_markdown
from pydantic_ai import Agent, AgentRunResultEvent
from pydantic_ai.capabilities import AbstractCapability

from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.home import DataChip, chat_scope, resolve
from panel_flowdash.ui.chat_page import READING_WIDTH

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity


__all__ = ["PUBLIC", "ChatPolicy", "ChatPolicyApp", "ChatRun", "PrivateAnswer", "PrivateRun"]


#: Return from ``begin`` to use the normal tools, history and persistence.
PUBLIC = object()


@dataclass(frozen=True)
class ChatRun:
    """One submission, also passed as the private agent's dependencies."""

    chat_id: str | None
    run_id: str
    surface: str
    model_id: str | None
    identity: Identity = field(repr=False)
    scope: tuple[DataChip, ...] = field(repr=False)
    question: str = field(repr=False)


@dataclass(frozen=True)
class PrivateRun:
    """Use a host agent with read-only tools, on the selected model, without FlowDash tools."""

    agent: Agent
    progress: str = "Checking your answer…"


@dataclass(frozen=True)
class PrivateAnswer:
    """Verified text and an optional Panel view built by the host, never by the model."""

    text: str = field(repr=False)
    view: Viewable | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ChatPolicy:
    """Hooks for one session. Only ``final`` may be asynchronous.

    ``begin(run)`` returns PUBLIC, a PrivateRun, or None to refuse. For a private
    run, ``final(run, output)`` must return a PrivateAnswer to display anything.
    ``cleanup(run)`` releases host state after every decision, including errors.
    """

    begin: t.Callable[[ChatRun], object]
    final: t.Callable[[ChatRun, str], PrivateAnswer | None | t.Awaitable[PrivateAnswer | None]]
    cleanup: t.Callable[[ChatRun], None]


@dataclass
class _PrivateTools(AbstractCapability):
    approvals: t.Any

    async def before_tool_execute(self, ctx, *, call, tool_def, args):
        # An ordinary approval card would publish the tool's arguments in the feed.
        if self.approvals.requires_approval(tool_def.name, args):
            raise PermissionError("This tool needs an approval outside private chat.")
        return args


class ChatPolicyApp(FlowDashApp):
    """FlowDash with a per-session host policy for Ask, Explore and the drawer.

    Pass a factory as ``chat_policy``. It receives the signed-in identity once per
    session. Start with a read-only agent and release only verified answers::

        def policy(identity):
            def begin(run):
                if not run.scope:
                    return PUBLIC
                return PrivateRun(Agent(deps_type=ChatRun, tools=[lookup]))

            def final(run, text):
                if still_allowed(identity, run.scope) and verified(run.run_id, text):
                    return PrivateAnswer(text, pn.ui.Chip(label="Checked"))

            return ChatPolicy(begin, final, release_evidence)

        app = ChatPolicyApp(agent=agent, chat_policy=policy, home="explore")

    Only return PUBLIC for a question and scope safe to save. With a policy,
    Home creates a generically titled chat and scope changes are session-only,
    even for public questions. Private requests use the selected model and the
    host's agent with ChatRun as deps, without prior messages, dashboard tools,
    extensions or MCP. Calls needing approval and private report insertions are
    refused. The host must authorize its tools, avoid logging evidence and
    construct the view itself. Never convert model output to actions or HTML.

    Only the last private answer on each surface is shown. Retiring the
    session clears private answers and cancels active runs. Call
    ``clear_private_chat()`` when the host revokes access to data, and start
    a new session for a different identity. Scope, model and workspace changes
    discard the view and cancel verification. Reloading cannot restore it.
    """

    chat_policy = param.Callable(
        default=None,
        constant=True,
        doc="""
        Factory called with the session's Identity to return a ChatPolicy.""",
    )

    def _build_agent_session(self):
        self._chat_turns = None
        if self.chat_policy is not None:
            self._chat_turns = ChatTurns(self.chat_policy(self._identity), self._identity)
        return super()._build_agent_session()

    def _retire_session(self, pathname: str | None = None, *, notice: str | None = None):
        if self._access_ended:
            return
        try:
            self.clear_private_chat()
        finally:
            super()._retire_session(pathname, notice=notice)

    def clear_private_chat(self):
        """Clear pending Home submissions, scopes, private answers and the chat inspector."""
        if self._chat_turns is None:
            return
        self._home_question = None
        self._chat_turns.clear()
        self._chat_turns.scopes.clear()
        feed = self._editor.explore_feed
        feed._offered_chips = None
        feed.close_inspector()
        if self._open_chat_id():
            feed._sync_scope()
        if self._home_page is not None and self._home_page.ask is not None:
            self._home_page.ask.load_chips()
            self._home_page.ask.reset()

    def _ask_from_home(self, question, chips=(), model_id=None):
        if self._chat_turns is None:
            return super()._ask_from_home(question, chips, model_id)
        if (
            self._access_ended
            or not question.strip()
            or not self._kind_on(CHAT_KIND)
            or not self._can_ask()
        ):
            return False
        # Home creates the asset before there is a run to classify.
        try:
            chat = self.store.create_asset(self._user_id, "New chat", kind=CHAT_KIND)
        except Exception as exc:
            self._notify_store_failure("create", exc)
            return False
        self._chat_turns.set_scope(chat.asset_id, chips)
        self._home_question = (chat.asset_id, question.strip(), model_id)
        self._refresh_sidebar_dashboards()
        self._navigate_to(f"{ASSET_ROUTE_PREFIX}{chat.asset_id}")
        return True

    def _ask_pending_question(self, asset_id):
        if self._chat_turns is None:
            return super()._ask_pending_question(asset_id)
        pending = self._home_question
        if pending is None or pending[0] != asset_id:
            return
        feed = self._editor.explore_feed
        if feed.runner is None or self._editor.read_only:
            self._home_question = None
            return
        if pending[2] and "model_id" in feed.chat.param:
            feed.chat.model_id = pending[2]

        async def submit():
            if self._home_question is pending and self._open_chat_id() == asset_id:
                self._home_question = None
                await feed.chat.submit(pending[1])

        pn.state.execute(submit, schedule=True)

    def _set_open_chat_scope(self, chips):
        if self._chat_turns is None:
            return super()._set_open_chat_scope(chips)
        if (chat_id := self._open_chat_id()) and not self._editor.read_only:
            self._home_question = None
            self._chat_turns.set_scope(chat_id, chips)


class ChatTurns:
    """Keep the host's scope and last verified view off the asset and both RunStates."""

    def __init__(self, policy: ChatPolicy, identity: Identity):
        if not isinstance(policy, ChatPolicy):
            raise TypeError("The chat policy factory must return a ChatPolicy.")
        self.policy = policy
        self.identity = identity
        self.scopes: dict[str, tuple[DataChip, ...]] = {}
        self.slots = {
            surface: pn.ui.Column(
                visible=False,
                sizing_mode="stretch_width",
                min_width=0,
                max_width=READING_WIDTH,
                styles={"margin-inline": "auto"},
                sx={"maxHeight": "55vh", "overflowY": "auto", "overflowWrap": "anywhere"},
                css_classes=["fd-private-answer"],
            )
            for surface in ("assistant", "explore")
        }
        self._active: dict[str, asyncio.Task] = {}

    def scope(self, asset) -> tuple[DataChip, ...]:
        if asset is not None and asset.asset_id in self.scopes:
            return self.scopes[asset.asset_id]
        return tuple(chat_scope(asset))

    def set_scope(self, chat_id: str, chips: t.Iterable[DataChip]):
        self.clear()
        self.scopes[chat_id] = tuple(DataChip.coerce(chip) for chip in chips)

    def clear(self, *_):
        """Invalidate first: an agent or finalizer might finish despite cancellation."""
        for surface in self.slots:
            self.cancel(surface)
            self.slots[surface].param.update(objects=[], visible=False)

    def cancel(self, surface: str):
        task = self._active.pop(surface, None)
        if task is not None:
            self.slots[surface].param.update(objects=[], visible=False)
            task.cancel()

    async def dispatch(self, runner, prompt, answering, kwargs):
        session = runner._session
        app = session.app
        if app._access_ended:
            runner._last_refusal = "Ask is not available."
            return None
        if app._identity != self.identity:
            app.clear_private_chat()
            runner._last_refusal = "Reopen Ask after changing identity."
            app._notify("error", runner._last_refusal)
            return None
        if not isinstance(prompt, str):
            runner._last_refusal = "Ask requires a text question."
            app._notify("error", runner._last_refusal)
            return None
        surface = runner.deps.surface
        target = kwargs.get("model", runner.model)
        if target is None:
            target = session.running_model(runner._surface, runner.agent)
        model_id, options, note = session.plan_request(target, runner._surface)
        if (note and not model_id) or not app._assistant_still_allowed():
            runner._last_refusal = "Ask is not available."
            app._notify("error", runner._last_refusal)
            return None
        run = ChatRun(
            session._workspace,
            runner._run_id(kwargs.get("run_id")),
            surface,
            model_id,
            app._identity,
            self.scope(app._current_dashboard),
            prompt,
        )
        slot = self.slots.get(surface)
        if slot is not None:
            slot.param.update(objects=[], visible=False)
        decision = None
        try:
            decision = self.policy.begin(run)
            if decision is PUBLIC:
                runner.deps.public_scope = run.scope
                kwargs["run_id"] = run.run_id
                try:
                    return await runner._run_request(prompt, answering, kwargs)
                finally:
                    runner.deps.public_scope = ()
            if inspect.iscoroutine(decision):
                decision.close()
                raise TypeError("ChatPolicy.begin must be synchronous.")
            if not isinstance(decision, PrivateRun) or slot is None or answering is not None:
                raise PermissionError
            if note:
                app._notify("warning", note)
            model = options.get("model", target)
            if isinstance(model, str) and model in session._choices:
                model = session._choices[model].target
            await self._private(runner, run, decision, model, options, slot)
        except Exception:
            if decision is PUBLIC:
                raise
            # Never include an exception or traceback: both can contain the evidence.
            runner._last_refusal = "This private answer could not be shown."
            app._notify("error", runner._last_refusal)
        finally:
            try:
                self.policy.cleanup(run)
            except Exception:
                # Even cleanup errors can contain tool arguments.
                self.clear()
                app._notify("error", "The chat policy could not release this request.")
        return None

    async def _private(self, runner, run, decision, model, options, slot):
        session = runner._session
        app = session.app
        task = asyncio.current_task()

        def still_allowed():
            return (
                self._active.get(run.surface) is task
                and not app._access_ended
                and run.identity == app._identity
                and run.chat_id == session._workspace
                and run.scope == self.scope(app._current_dashboard)
                and app._assistant_still_allowed()
            )

        question = untrusted_markdown(
            run.question,
            sizing_mode="stretch_width",
            styles={"text-align": "right", "overflow-wrap": "anywhere"},
        )
        label = pn.ui.Typography(
            "Private · Not saved", variant="caption", sx={"color": "text.secondary"}
        )
        cancel = pn.ui.Button(label="Cancel", variant="text", size="small")
        cancel.on_click(
            lambda _: self.cancel(run.surface) if self._active.get(run.surface) is task else None
        )
        published = False
        self._active[run.surface] = task
        try:
            slot.param.update(
                objects=[
                    question,
                    label,
                    pn.ui.Row(untrusted_markdown(decision.progress), cancel),
                ],
                visible=True,
            )
            caps = session._extra_capabilities()
            caps.append(_PrivateTools(session.approval_policy(runner.deps.ops)))
            if budget := session.budget(run.model_id):
                caps.append(budget)
            # AgentRunner publishes the prompt before streaming, keeps tool traces and
            # logs provider exceptions. Consume the stream here instead, with no history.
            output = None
            async with decision.agent.run_stream_events(
                run.question,
                deps=run,
                run_id=run.run_id,
                model=model,
                model_settings=options.get("model_settings", app.agent_model_settings),
                capabilities=caps,
            ) as events:
                async for event in events:
                    if isinstance(event, AgentRunResultEvent):
                        output = event.result.output
            if not isinstance(output, str):
                raise ValueError
            if not still_allowed():
                return
            answer = await resolve(self.policy.final(run, output))
            if not still_allowed():
                return
            if not isinstance(answer, PrivateAnswer) or not isinstance(answer.text, str):
                raise ValueError
            objects = [
                question,
                label,
                untrusted_markdown(answer.text, sizing_mode="stretch_width"),
            ]
            if answer.view is not None:
                if not isinstance(answer.view, Viewable):
                    raise TypeError
                objects.append(answer.view)
            slot.objects = objects
            published = True
        finally:
            if self._active.pop(run.surface, None) is task and not published:
                slot.param.update(objects=[], visible=False)
