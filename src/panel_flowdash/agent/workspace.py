"""The part of the session's run history visible in the open workspace."""

from __future__ import annotations

from panel_agents import RunState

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
        self._decision_check = source._decision_check
        self._answer_check = source._answer_check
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

    def select(self, asset_id):
        self._asset = asset_id
        self._sync()
        self._sync_artifacts()

    def reset(self):
        # New conversation clears this thread, not other assets or the undo stack.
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
        self.param.update(running=source.running, **changes)

    def _sync_artifacts(self, *_):
        current = artifact_id_for(self._asset)
        self.artifacts.artifacts = {
            key: artifact
            for key, artifact in self._source.artifacts.artifacts.items()
            if key == current or any(version.run_id in self.runs for version in artifact.versions)
        }
