"""The assistant's refused, failed and retried steps, shown in the chat and named to the model.

FlowDash's tools refuse a request they cannot or may not carry out by
returning a message that starts with one of :data:`REFUSAL_PREFIXES`, so the
model reads why and may try again. To panel-agents such a call succeeded, so
its step would read as done and fold away with the others. :func:`mark_refusals`
shows it as failed with the reason, and says on it whether it was retried.

:func:`unresolved_failures` reads the same from the model's messages, for the
instructions that ask the model to name the steps it did not get done.
"""

from __future__ import annotations

import re
import typing as t
import weakref

from panel_flowdash.value_text import redact_secrets

if t.TYPE_CHECKING:
    from panel_agents import RunState
    from panel_agents.state import ToolCallState

#: How a tool's result starts when the tool refused the request: it may not
#: do it, it could not apply it, or what it needs is not there yet.
REFUSED = "Refused:"
NOT_APPLIED = "Not applied:"
NOT_AVAILABLE = "Not available:"
REFUSAL_PREFIXES = (REFUSED, NOT_APPLIED, NOT_AVAILABLE)

#: The arguments naming what a call acts on, e.g. the node of ``remove_node``.
#: A later call of the same tool is a retry only if, where both calls pass one
#: of these, they pass the same value.
TARGET_ARGS = ("name", "node", "dashboard_id", "column")

#: The longest reason shown on a step, in characters.
MAX_REASON = 200

RETRYING = "Retried in a later step."
RETRIED = "Retried in a later step, which succeeded."
RETRY_FAILED = "Retried in a later step, which did not succeed either."

_SENTENCE = re.compile(r"(?<=[.!?])\s")


def short_reason(text: str, limit: int = MAX_REASON) -> str:
    """Return the first sentence of *text*, with credentials masked and cut to *limit* characters."""
    text = redact_secrets(" ".join(str(text).split()))
    text = _SENTENCE.split(text, maxsplit=1)[0]
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def refusal(result: t.Any) -> str | None:
    """Return a refusal's prefix and short reason, e.g. ``"Refused: ..."``, or None if *result* is not one."""
    if not isinstance(result, str):
        return None
    text = result.lstrip()
    for prefix in REFUSAL_PREFIXES:
        if text.startswith(prefix):
            return f"{prefix} {short_reason(text[len(prefix) :])}"
    return None


def same_target(args: t.Mapping[str, t.Any], other: t.Mapping[str, t.Any]) -> bool:
    """Return whether two calls' arguments act on the same thing, as far as :data:`TARGET_ARGS` tell."""
    return all(args[key] == other[key] for key in TARGET_ARGS if key in args and key in other)


# The states marked so far, so a state shown by several chats is marked once.
_MARKED: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def mark_refusals(state: RunState) -> None:
    """Show the refused calls of *state* as failed steps that say whether they were retried.

    A call whose result is a refusal (see :data:`REFUSAL_PREFIXES`) is marked
    ``failed`` with the prefix and the first sentence of the reason as its
    error, so its step stays out of the folded group of steps and shows the
    reason. A later call of the same tool in the same run is the retry of the
    latest failed call before it, refused or raised, that acts on the same
    thing (see :func:`same_target`): the failed call then says so, and whether
    the retry succeeded. Calling this again for the same state does nothing.
    """
    if state in _MARKED:
        return
    marker = _Marker(state)
    _MARKED[state] = marker
    for call in list(state.tool_calls.values()):
        marker.ended(call)
    state.subscribe(marker.on_event)


class _Marker:
    # Keyed by the call objects, not their ids: resetting the state and applying
    # its events again (e.g. when a chat is rebuilt) makes new calls with the same ids.
    def __init__(self, state: RunState):
        # Weakly: _MARKED holds the marker, and a value that kept its key alive would keep
        # every state, and the dashboards subscribed to it, alive for the life of the process.
        self._state = weakref.ref(state)
        # The failed call each retry follows up, weakly too, so neither keeps the other alive.
        self.retry_of: weakref.WeakKeyDictionary[ToolCallState, weakref.ref[ToolCallState]] = (
            weakref.WeakKeyDictionary()
        )
        # The calls looked at for a failed call they retry, and the failed calls retried.
        self.linked: weakref.WeakSet[ToolCallState] = weakref.WeakSet()
        self.retried: weakref.WeakSet[ToolCallState] = weakref.WeakSet()
        # The error each failed call had before a note about its retry was added.
        self.errors: weakref.WeakKeyDictionary[ToolCallState, str] = weakref.WeakKeyDictionary()

    def on_event(self, event: t.Any) -> None:
        state = self._state()
        call = state.tool_calls.get(getattr(event, "tool_call_id", None) or "") if state else None
        if call is None:
            return
        if event.type == "TOOL_CALL_END":
            self.link(call)
        elif event.type == "TOOL_CALL_RESULT":
            self.ended(call)

    def link(self, call: ToolCallState) -> None:
        # Its arguments are complete once it stops pending.
        if call in self.linked or call.status == "pending":
            return
        self.linked.add(call)
        state = self._state()
        calls = [c for c in state.tool_calls.values() if c.run_id == call.run_id] if state else []
        if call not in calls:
            return
        for earlier in reversed(calls[: calls.index(call)]):
            if (
                earlier.tool_name == call.tool_name
                and earlier.status == "failed"
                and earlier not in self.retried
                and same_target(earlier.args, call.args)
            ):
                self.retried.add(earlier)
                self.retry_of[call] = weakref.ref(earlier)
                self._note(earlier, RETRYING)
                return

    def ended(self, call: ToolCallState) -> None:
        if call.status == "success" and (reason := refusal(call.result)) is not None:
            call.param.update(status="failed", error=reason)
        elif call.status == "failed" and call.error and call not in self.errors:
            call.error = redact_secrets(call.error)
        self.link(call)
        ref = self.retry_of.get(call)
        earlier = ref() if ref is not None else None
        if earlier is None:
            return
        if call.status == "success":
            self._note(earlier, RETRIED)
        elif call.status in ("failed", "denied"):
            self._note(earlier, RETRY_FAILED)

    def _note(self, call: ToolCallState, note: str) -> None:
        error = self.errors.setdefault(call, call.error or "The call failed.")
        call.error = f"{error}\n{note}"


def unresolved_failures(messages: t.Sequence[t.Any]) -> list[tuple[str, str]]:
    """Return the steps refused or failed since the last user prompt, with the reason, unless a later call succeeded.

    *messages* are pydantic-ai messages, e.g. ``RunContext.messages``. A step
    is named by its tool, and by the arguments in :data:`TARGET_ARGS` it passed,
    e.g. ``remove_node(name='chart_1')``. It counts as done again once a later
    call of the tool acting on the same thing (see :func:`same_target`) returns
    a result that is not a refusal.
    """
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart

    start = 0
    for i, message in enumerate(messages):
        if isinstance(message, ModelRequest) and any(
            isinstance(part, UserPromptPart) for part in message.parts
        ):
            start = i
    args: dict[str, dict[str, t.Any]] = {}
    failures: list[tuple[str, dict[str, t.Any], str]] = []
    for message in messages[start:]:
        if isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    try:
                        args[part.tool_call_id] = part.args_as_dict()
                    except ValueError:
                        args[part.tool_call_id] = {}
            continue
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            tool = getattr(part, "tool_name", None)
            if not tool or part.part_kind not in ("tool-return", "retry-prompt"):
                continue
            called = args.get(part.tool_call_id or "", {})
            failures = [f for f in failures if not (f[0] == tool and same_target(f[1], called))]
            # A failed call is a return part with another outcome; before pydantic-ai 2.65, a retry prompt.
            if (
                part.part_kind == "retry-prompt"
                or getattr(part, "outcome", "success") != "success"
            ):
                text = (
                    part.content
                    if isinstance(part.content, str)
                    else "its arguments were not valid"
                )
                failures.append((tool, called, f"Failed: {short_reason(text)}"))
            elif (reason := refusal(part.content)) is not None:
                failures.append((tool, called, reason))
    return [(_step_name(tool, called), reason) for tool, called, reason in failures]


def _step_name(tool: str, args: t.Mapping[str, t.Any]) -> str:
    target = ", ".join(f"{key}={args[key]!r}" for key in TARGET_ARGS if key in args)
    return f"{tool}({target})" if target else tool


def failure_instructions(messages: t.Sequence[t.Any]) -> str:
    """Return the lines telling the model which steps of this request it has not got done, or ``""``."""
    failures = unresolved_failures(messages)
    if not failures:
        return ""
    steps = "; ".join(f"{name} ({reason})" for name, reason in failures)
    return (
        f"These steps of this request were refused or failed and have not succeeded since: {steps}.\n"
        "Unless you redo them, name them in your answer; do not say everything was done."
    )
