"""The part of the session's run history visible in the open workspace."""

from __future__ import annotations

import param
from panel_agents import RunState, events as ev

from panel_flowdash.history import artifact_id_for


class WorkspaceState(RunState):
    """Show one asset's runs without resetting the editor's shared history.

    Keep the runner's live items, including streaming messages and pending
    requests. Decisions must go back to the original state and its policy.
    """

    def __init__(self, source: RunState):
        super().__init__()
        self._source = source
        self._asset = None
        self._owners = {}
        self._hidden = set()
        self.resolve_approval = source.resolve_approval
        self.answer_question = source.answer_question
        self.cancel_question = source.cancel_question
        # RunState initializes both hooks to None. Look up the runner's checks on
        # each decision until panel-extensions/panel-agents#81 provides a view.
        self._decision_check = lambda *args: self._source._decision_check(*args)
        self._answer_check = lambda *args: self._source._answer_check(*args)
        source.param.watch(
            self._sync,
            [
                "runs",
                "items",
                "running",
                "pending_approvals",
                "pending_questions",
                "approvals",
                "questions",
                "messages",
                "model_calls",
                "tool_calls",
            ],
        )
        source.artifacts.param.watch(self._sync_artifacts, "artifacts")
        # A chat watching this state, e.g. to hold its queued follow-ups after a denial, hears of the decisions.
        source.subscribe(self._forward_decision)

    def _forward_decision(self, event):
        if (
            isinstance(event, ev.ApprovalResolved | ev.QuestionAnswered)
            and event.run_id in self.runs
        ):
            for callback in list(self._subscribers):
                callback(event)

    def _new_conversation(self):
        # What waited for the conversation shown before, such as queued follow-ups, is dropped.
        with param.edit_constant(self):
            self.generation += 1

    def select(self, asset_id):
        if asset_id != self._asset:
            self._new_conversation()
        self._asset = asset_id
        self._sync()
        self._sync_artifacts()

    def reset(self):
        # New conversation clears this thread, not other assets or the undo stack.
        self._new_conversation()
        self._hidden.update(self.runs)
        self._sync()

    def _sync(self, *events):
        source = self._source
        for key, run in source.runs.items():
            self._owners.setdefault(key, self._owners.get(run.parent_run_id, self._asset))

        def visible(run_id):
            return (
                self._owners.get(run_id, self._asset) == self._asset and run_id not in self._hidden
            )

        changes = {}
        names = {event.name for event in events}
        for name in ("items", "pending_approvals", "pending_questions"):
            if not events or name in names:
                changes[name] = [item for item in getattr(source, name) if visible(item.run_id)]
        for name in ("runs", "approvals", "questions", "messages", "model_calls", "tool_calls"):
            if not events or name in names:
                changes[name] = {
                    key: item
                    for key, item in getattr(source, name).items()
                    if visible(key if name == "runs" else item.run_id)
                }
        if not events or names & {"runs", "running"}:
            changes["running"] = source.running and any(
                run.parent_run_id is None and run.status == "running"
                for run in changes.get("runs", self.runs).values()
            )
        self.param.update(**changes)

    def _sync_artifacts(self, *_):
        current = artifact_id_for(self._asset)
        self.artifacts.artifacts = {
            key: artifact
            for key, artifact in self._source.artifacts.artifacts.items()
            if key == current or any(version.run_id in self.runs for version in artifact.versions)
        }
