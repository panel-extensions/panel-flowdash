"""Host-controlled turns. Only an explicit PUBLIC decision enters the ordinary chat runner."""

from __future__ import annotations

import asyncio
import inspect
import logging
import typing as t
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

import panel as pn
import param
from panel.viewable import Viewable
from pydantic_ai import Agent, AgentRunResultEvent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from panel_flowdash.app import ASSET_ROUTE_PREFIX, FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.home import DataChip, chat_scope, resolve
from panel_flowdash.turns import PROTECTED_NAMESPACE_PATTERN, AssetTurn
from panel_flowdash.ui.chat_page import READING_WIDTH
from panel_flowdash.ui.chat_turn import (
    coerce_steps,
    is_valid_turn_timestamp,
    render_turn,
    turn_column_styles,
)
from panel_flowdash.ui.text import text_typography
from panel_flowdash.ui.tokens import m

if t.TYPE_CHECKING:
    from panel_flowdash.auth import Identity


__all__ = [
    "PUBLIC",
    "ChatPolicy",
    "ChatPolicyApp",
    "ChatRun",
    "PrivateAnswer",
    "PrivateRun",
    "ProtectedRef",
    "ProtectedTurns",
    "ResolvedTurn",
]


logger = logging.getLogger(__name__)


#: Return from ``begin`` to use the normal tools, history and persistence.
PUBLIC = object()


def _sync_result(result):
    if inspect.iscoroutine(result):
        result.close()
        raise TypeError("This chat policy hook must be synchronous.")
    return result


def _valid_steps(steps: t.Any) -> bool:
    try:
        coerce_steps(steps)
    except (TypeError, ValueError):
        return False
    return True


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
    reuse: bool = False


@dataclass(frozen=True)
class PrivateAnswer:
    """Verified text and an optional Panel view built by the host, never by the model."""

    text: str = field(repr=False)
    view: Viewable | None = field(default=None, repr=False)
    save: bool = False
    steps: Sequence[t.Any] = field(default=(), repr=False)
    summary: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ProtectedRef:
    """Lookup request for one host record. A key alone never authorizes access."""

    chat_id: str
    run_id: str
    key: str = field(repr=False)


@dataclass(frozen=True)
class ResolvedTurn:
    """Return the exact request object with freshly authorized content."""

    reference: ProtectedRef
    question: str = field(repr=False)
    answer: PrivateAnswer = field(repr=False)
    at: datetime | float | int | str | None = None


@dataclass(frozen=True)
class ProtectedTurns:
    """Optional per-session storage for verified Explore answers in chats.

    ``save(ref, run, answer)`` stores a private record and returns True on success.
    ``resolve(ref, followup)`` checks live access for display (followup is None)
    or for reuse by a particular private model request. Return None to deny.
    ``delete(ref)`` releases the record on chat deletion or a failed asset write.
    Only resolve may be asynchronous. Check all three reference fields against
    the host record and authorize the session identity on every operation.
    For example, inside a policy factory for identity::

        def resolve(ref, followup):
            row = records.get((ref.chat_id, ref.run_id, ref.key))
            if row is None or not allowed(identity, row, followup):
                return None
            return ResolvedTurn(ref, row.question, PrivateAnswer(row.answer))

    Never cache the returned object: a new lookup gets a new reference object,
    even when its fields match an earlier request.
    """

    namespace: str
    save: t.Callable[[ProtectedRef, ChatRun, PrivateAnswer], bool]
    resolve: t.Callable[
        [ProtectedRef, ChatRun | None], ResolvedTurn | None | t.Awaitable[ResolvedTurn | None]
    ]
    delete: t.Callable[[ProtectedRef], None] | None = None

    def __post_init__(self):
        """Reject invalid namespaces before a failed save can look like a host outage."""
        if not isinstance(self.namespace, str) or not PROTECTED_NAMESPACE_PATTERN.fullmatch(
            self.namespace
        ):
            raise ValueError("Invalid protected turn namespace.")


@dataclass(frozen=True)
class ChatPolicy:
    """Hooks for one session. The finalizer and protected resolver may be asynchronous.

    ``begin(run)`` returns PUBLIC, a PrivateRun, or None to refuse. For a private
    run, ``final(run, output)`` must return a PrivateAnswer to display anything.
    ``cleanup(run)`` releases host state after every decision, including errors.
    """

    begin: t.Callable[[ChatRun], object]
    final: t.Callable[[ChatRun, str], PrivateAnswer | None | t.Awaitable[PrivateAnswer | None]]
    cleanup: t.Callable[[ChatRun], None]
    protected: ProtectedTurns | None = None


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
    host's agent with ChatRun as deps, without public history, dashboard tools,
    extensions or MCP. Calls needing approval and private report insertions are
    refused. The host must authorize its tools, avoid logging evidence and
    construct the view itself. Never convert model output to actions or HTML.

    By default only the last private answer on each surface is shown. Retiring the
    session clears private answers and cancels active runs. Call
    ``clear_private_chat()`` when the host revokes access to data, and start
    a new session for a different identity. Scope, model and workspace changes
    discard the view and cancel verification.

    To make a chat answer available after reload, set ChatPolicy.protected
    and return PrivateAnswer(text, save=True). FlowDash generates an opaque
    key under the host's namespace (lowercase letters, digits, dot, dash or
    underscore, starting with a letter, up to 63 characters). Only that key
    and turn metadata go into the chat. The host stores the verified text,
    question and any dependencies separately, never a draft or tool trace.
    A failed save leaves the answer session-only. Without live access the
    saved turn shows as unavailable. Call clear_private_chat() on revocation.

    Return PrivateRun(agent, reuse=True) to request fresh authorization for
    context. Only that private request gets the authorized question and text.
    Public runs never see them. The host must also expire unused records,
    e.g. after deletion outside this app.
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

    def _delete_dashboard(self, asset_id, kind=None):
        turns = self._chat_turns
        refs = ()
        if turns and turns.policy.protected and turns.policy.protected.delete:
            refs = turns.references(self, asset_id)
        if not super()._delete_dashboard(asset_id, kind):
            return False
        if turns:
            turns.scopes.pop(asset_id, None)
            for ref in refs:
                if ref is not None:
                    turns.delete(ref)
        return True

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
                margin=0,
                styles=turn_column_styles(READING_WIDTH if surface == "explore" else None),
                sx={"maxHeight": "55vh", "overflowY": "auto", "overflowWrap": "anywhere"},
                css_classes=["fd-private-answer"],
            )
            for surface in ("assistant", "explore")
        }
        self._active: dict[str, asyncio.Task] = {}
        self._feed = None
        self._saved_in_slot = False
        self._generation = 0
        self._restoring: asyncio.Task | None = None

    def _protected_entries(
        self, app, chat_id: str
    ) -> tuple[tuple[ProtectedRef | None, str | None], ...]:
        """Keep a placeholder and timestamp even for another host's records. Never route by stored namespace."""
        host = self.policy.protected
        if host is None or app._access_ended or app._identity != self.identity:
            return ()
        try:
            chat = app.store.load_for_access(
                self.identity, chat_id, default_allow=app._default_allow()
            )
            if (
                chat is None
                or chat.kind != CHAT_KIND
                or chat.asset_id != chat_id
                or not app._editor._dashboard_authorized(chat, "view")
            ):
                return ()
        except Exception:
            # A store error must not grant access or reveal record details.
            return ()
        return tuple(
            (
                ProtectedRef(chat_id, turn.id, turn.protected)
                if turn.valid_reference(host.namespace)
                else None,
                turn.at,
            )
            for turn in chat.protected_turns()
        )

    def references(self, app, chat_id: str) -> tuple[ProtectedRef | None, ...]:
        """Keep a placeholder even for another host's records. Never route by stored namespace."""
        return tuple(ref for ref, _ in self._protected_entries(app, chat_id))

    def delete(self, ref: ProtectedRef):
        host = self.policy.protected
        if host and host.delete:
            try:
                _sync_result(host.delete(ref))
            except Exception:
                # The host must also expire orphans. Its errors can contain private text.
                logger.warning("The host could not remove a protected chat record.")

    def _save(self, app, run, answer, still_allowed) -> bool:
        host = self.policy.protected
        if not (
            answer.save is True
            and host
            and callable(host.resolve)
            and run.surface == "explore"
            and run.chat_id is not None
            and app._open_chat_id() == run.chat_id
        ):
            return False
        try:
            key = f"{host.namespace}:{uuid.uuid4().hex}"
            turn = AssetTurn.protected_turn(run.run_id, key)
            chat = app.store.load_for_access(
                self.identity, run.chat_id, default_allow=app._default_allow()
            )
            if (
                chat is None
                or chat.kind != CHAT_KIND
                or chat.asset_id != run.chat_id
                or app._editor.read_only
                or not app._editor._dashboard_authorized(chat, "edit")
                or any(old.id == turn.id or old.run == turn.id for old in chat.turns)
            ):
                return False
            ref = ProtectedRef(run.chat_id, run.run_id, key)
            if _sync_result(host.save(ref, run, answer)) is not True:
                return False
        except Exception:
            # The host may be offline. Keep the answer ephemeral, without logging its text.
            return False
        try:
            if not still_allowed():
                self.delete(ref)
                return False
            chat._expected_metadata = chat._metadata()
            revision = chat.revision
            chat.turns.append(turn)
            app.store.save_asset(chat)
        except Exception:
            self.delete(ref)
            return False
        current = app._current_dashboard
        if (
            current is not None
            and current.asset_id == run.chat_id
            and current.revision == revision
        ):
            current.revision = chat.revision
        ops = app._editor.explore_feed.explorations
        if ops is not None and (exploration := ops.explorations().get(run.chat_id)):
            exploration.protected_count = len(chat.protected_turns())
        return True

    async def _resolve(self, ref, followup):
        host = self.policy.protected
        if ref is None or host is None:
            return None
        try:
            result = await resolve(host.resolve(ref, followup))
        except Exception:
            # Denials, missing records and host errors look the same to the reader.
            return None
        if (
            isinstance(result, ResolvedTurn)
            and result.reference is ref
            and isinstance(result.question, str)
            and isinstance(result.answer, PrivateAnswer)
            and isinstance(result.answer.text, str)
            and (result.answer.view is None or isinstance(result.answer.view, Viewable))
            and (result.answer.summary is None or isinstance(result.answer.summary, str))
            and _valid_steps(result.answer.steps)
            and is_valid_turn_timestamp(result.at)
        ):
            return result
        return None

    async def _authorized_entries(
        self, session, followup, current
    ) -> list[tuple[ResolvedTurn | None, str | None]]:
        app = session.app
        chat_id = app._open_chat_id()
        if (
            not chat_id
            or session._workspace != chat_id
            or not current()
            or not app._assistant_still_allowed()
        ):
            return []
        entries = self._protected_entries(app, chat_id)
        if not entries:
            return []
        refs = tuple(ref for ref, _ in entries)
        results: list[tuple[ResolvedTurn | None, str | None]] = []
        for ref, at in entries:
            if not current():
                return []
            results.append((await self._resolve(ref, followup), at))
        # Never publish partial results while another lookup is pending.
        if (
            not current()
            or app._open_chat_id() != chat_id
            or not app._assistant_still_allowed()
            or refs != self.references(app, chat_id)
        ):
            return []
        return results

    async def _authorized(self, session, followup, current):
        return [result for result, _ in await self._authorized_entries(session, followup, current)]

    def restore(self, session):
        self.hide_restored()
        feed = session.app._editor.explore_feed
        doc = pn.state.curdoc
        if (
            not self.policy.protected
            or not feed._protected.objects
            or not session.explore_runner
            or doc is None
            or doc.session_context is None
        ):
            return
        self._feed = feed
        generation = self._generation
        chat_id = session._workspace

        def current():
            return (
                self._generation == generation
                and session._workspace == chat_id
                and not session.app._access_ended
                and session.app._identity == self.identity
                and session.app._chat_turns is self
                and doc.session_context is not None
            )

        async def display():
            if not current():
                return
            self._restoring = asyncio.current_task()
            try:
                entries = await self._authorized_entries(session, None, current)
                if not entries:
                    return
                column_width = READING_WIDTH if feed._in_chat() else None
                views = []
                for index, (result, stored_at) in enumerate(entries):
                    if result is None:
                        views.append(feed.unavailable_turn(follow_up=index > 0))
                        continue
                    try:
                        turn_view = render_turn(
                            question=result.question,
                            answer=result.answer.text,
                            view=result.answer.view,
                            steps=result.answer.steps,
                            summary=result.answer.summary,
                            timestamp=result.at if result.at is not None else stored_at,
                            follow_up=index > 0,
                            column_width=column_width,
                        )
                    except Exception:
                        # Fail closed for a malformed restored turn without aborting valid turns.
                        views.append(feed.unavailable_turn(follow_up=index > 0))
                    else:
                        views.append(turn_view)
                if current():
                    feed._protected.objects = views
                    feed._refresh_chat_bar()
            finally:
                if self._restoring is asyncio.current_task():
                    self._restoring = None

        pn.state.execute(display, schedule=True)

    def scope(self, asset) -> tuple[DataChip, ...]:
        if asset is not None and asset.asset_id in self.scopes:
            return self.scopes[asset.asset_id]
        return tuple(chat_scope(asset))

    def set_scope(self, chat_id: str, chips: t.Iterable[DataChip]):
        self.clear()
        self.scopes[chat_id] = tuple(DataChip.coerce(chip) for chip in chips)

    def hide_restored(self):
        self._generation += 1
        if self._saved_in_slot:
            # Reopening Explore will authorize this turn again with the others.
            self.slots["explore"].param.update(objects=[], visible=False)
            self._saved_in_slot = False
        if self._restoring is not None:
            self._restoring.cancel()
            self._restoring = None
        if self._feed is not None:
            feed, self._feed = self._feed, None
            feed._protected.objects = [
                feed.unavailable_turn(follow_up=index > 0)
                for index in range(len(feed._protected.objects))
            ]
            feed._refresh_chat_bar()

    def clear(self, *_):
        """Invalidate first: an agent or finalizer might finish despite cancellation."""
        feed = self._feed
        self.hide_restored()
        for surface in self.slots:
            self.cancel(surface)
            self.slots[surface].param.update(objects=[], visible=False)
        if feed is not None:
            feed._refresh_chat_bar()

    def cancel(self, surface: str):
        task = self._active.pop(surface, None)
        if task is not None:
            self.slots[surface].param.update(objects=[], visible=False)
            task.cancel()
            if surface == "explore" and self._feed is not None:
                self._feed._refresh_chat_bar()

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
        model_id, options, note = await session.plan_request_async(target, runner._surface)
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
        if surface == "explore":
            self._saved_in_slot = False
        decision = None
        try:
            decision = _sync_result(self.policy.begin(run))
            private = isinstance(decision, PrivateRun) and slot is not None and answering is None
            if slot is not None and decision is PUBLIC:
                slot.param.update(objects=[], visible=False)
                if surface == "explore":
                    app._editor.explore_feed._refresh_chat_bar()
            if decision is PUBLIC:
                runner.deps.public_scope = run.scope
                kwargs["run_id"] = run.run_id
                try:
                    return await runner._run_request(prompt, answering, kwargs)
                finally:
                    runner.deps.public_scope = ()
            if not private:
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
            if slot is not None and self._active.get(surface) is None:
                slot.param.update(objects=[], visible=False)
                if surface == "explore":
                    app._editor.explore_feed._refresh_chat_bar()
            # Never include an exception or traceback: both can contain the evidence.
            runner._last_refusal = "This private answer could not be shown."
            app._notify("error", runner._last_refusal)
        finally:
            try:
                _sync_result(self.policy.cleanup(run))
            except Exception:
                # Even cleanup errors can contain tool arguments.
                self.clear()
                app._notify("error", "The chat policy could not release this request.")
        return None

    async def _private(self, runner, run, decision, model, options, slot):
        session = runner._session
        app = session.app
        feed = app._editor.explore_feed
        in_chat = run.surface == "explore" and feed._in_chat()
        column_width = READING_WIDTH if in_chat else None
        follow_up = run.surface == "explore" and bool(feed._protected.objects)
        started_at = datetime.now().astimezone()
        task = asyncio.current_task()
        if run.surface == "explore":
            self._feed = feed

        def still_allowed():
            return (
                self._active.get(run.surface) is task
                and not app._access_ended
                and run.identity == app._identity
                and app._chat_turns is self
                and run.chat_id == session._workspace
                and run.scope == self.scope(app._current_dashboard)
                and app._assistant_still_allowed()
            )

        def _privacy_header(text: str):
            return text_typography(
                text,
                variant="caption",
                margin=m(2, 0),
                sx={"color": "text.secondary"},
                css_classes=["fd-private-status"],
            )

        published = False
        self._active[run.surface] = task
        try:
            progress_turn = render_turn(
                question=run.question,
                timestamp=started_at,
                follow_up=follow_up,
                column_width=column_width,
                progress=decision.progress,
                on_cancel=lambda _: (
                    self.cancel(run.surface) if self._active.get(run.surface) is task else None
                ),
            )
            slot.styles = turn_column_styles(column_width)
            slot.param.update(
                objects=(
                    [progress_turn]
                    if in_chat
                    else [_privacy_header("Private · Not saved"), progress_turn]
                ),
                visible=True,
            )
            if in_chat:
                feed._refresh_chat_bar()
            caps = session._extra_capabilities()
            caps.append(_PrivateTools(session.approval_policy(runner.deps.ops)))
            if budget := session.budget(run.model_id):
                caps.append(budget)
            # AgentRunner publishes the prompt before streaming, keeps tool traces and
            # logs provider exceptions. Keep approved history local to this request.
            history = []
            if decision.reuse is True and run.surface == "explore" and self.policy.protected:
                for prior in await self._authorized(session, run, still_allowed):
                    if prior is not None:
                        history.extend(
                            [
                                ModelRequest(parts=[UserPromptPart(prior.question)]),
                                ModelResponse(parts=[TextPart(prior.answer.text)]),
                            ]
                        )
                if not still_allowed():
                    return
            output = None
            async with decision.agent.run_stream_events(
                run.question,
                deps=run,
                message_history=history or None,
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
            if (
                not isinstance(answer, PrivateAnswer)
                or not isinstance(answer.text, str)
                or (answer.summary is not None and not isinstance(answer.summary, str))
                or not _valid_steps(answer.steps)
            ):
                raise ValueError
            if answer.view is not None and not isinstance(answer.view, Viewable):
                raise TypeError
            turn_view = render_turn(
                question=run.question,
                answer=answer.text,
                view=answer.view,
                steps=answer.steps,
                summary=answer.summary,
                timestamp=started_at,
                follow_up=follow_up,
                column_width=column_width,
            )
            saved = self._save(app, run, answer, still_allowed)
            if saved:
                self._saved_in_slot = True
            objects = (
                [turn_view]
                if in_chat
                else [_privacy_header("Private" if saved else "Private · Not saved"), turn_view]
            )
            if still_allowed():
                slot.objects = objects
                published = True
                if in_chat:
                    feed._refresh_chat_bar()
        finally:
            if self._active.pop(run.surface, None) is task and not published:
                slot.param.update(objects=[], visible=False)
                if in_chat:
                    feed._refresh_chat_bar()
