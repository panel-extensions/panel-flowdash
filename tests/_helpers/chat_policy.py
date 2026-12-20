import pytest

pytest.importorskip("pydantic_ai")

import asyncio
import json
from dataclasses import replace

import panel as pn
from pydantic_ai import Agent, RunContext
from pydantic_ai.models.function import DeltaToolCall

from panel_flowdash.agent.chat_policy import (
    PUBLIC,
    ChatPolicy,
    ChatRun,
    PrivateAnswer,
    PrivateRun,
    ProtectedTurns,
    ResolvedTurn,
)
from tests._helpers.agent import _results

CANARY = "private-canary-0ef41"


class Host:
    def __init__(self):
        self.calls = []
        self.started = []
        self.finished = []
        self.cleaned = []
        self.done = asyncio.Event()
        self.public = []
        self.agent = Agent(deps_type=ChatRun)

        @self.agent.tool
        async def lookup(ctx: RunContext[ChatRun], query: str) -> str:
            self.calls.append((ctx.deps, query))
            return f"Evidence {CANARY}"

    async def stream(self, messages, info):
        if "public question" in str(messages[-1]):
            self.public.append(messages.copy())
            yield "public answer"
        elif not _results(messages):
            yield {0: DeltaToolCall(name="lookup", json_args=json.dumps({"query": CANARY}))}
        else:
            yield f"Draft {CANARY}"
            yield f" and final {CANARY}"

    def begin(self, run):
        self.started.append(run)
        if run.question == "public question":
            return PUBLIC
        return PrivateRun(self.agent, progress="Checking the sources")

    def final(self, run, text):
        self.finished.append((run, text))
        return PrivateAnswer(f"Verified {CANARY}", pn.ui.Chip(label="Checked"))

    def cleanup(self, run):
        self.cleaned.append(run)
        self.done.set()

    def policy(self, identity):
        return ChatPolicy(self.begin, self.final, self.cleanup)


class Vault(Host):
    """The host keeps the verified answer, not the agent's steps or scope labels."""

    def __init__(self):
        super().__init__()
        self.records = {}
        self.requests = []
        self.lookups = []
        self.deleted = []
        self.allowed = True
        self.reuse = True

    def policy(self, identity):
        def save(ref, run, answer):
            self.records[ref] = (identity.user, run.question, answer.text)
            return True

        def lookup(ref, followup):
            self.lookups.append((ref, identity.user, followup))
            user, question, text = self.records[ref]
            if self.allowed and user == identity.user:
                return ResolvedTurn(ref, question, PrivateAnswer(text))
            return None

        def delete(ref):
            if self.records[ref][0] == identity.user:
                self.deleted.append(ref)
                del self.records[ref]

        return ChatPolicy(
            self.begin, self.final, self.cleanup, ProtectedTurns("mock.v1", save, lookup, delete)
        )

    def begin(self, run):
        decision = super().begin(run)
        if decision is PUBLIC:
            return PUBLIC
        return replace(decision, reuse=self.reuse)

    def final(self, run, text):
        if run.question == "Follow up":
            return PrivateAnswer("Follow-up result")
        return PrivateAnswer(f"Verified yield: **42 MWh** ({CANARY})", save=True)

    async def stream(self, messages, info):
        self.requests.append(messages.copy())
        if "Follow up" in str(messages[-1]):
            yield "Follow-up result"
            return
        async for part in super().stream(messages, info):
            yield part
