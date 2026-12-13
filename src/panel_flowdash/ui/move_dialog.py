"""The Move to… / Copy to… dialog: pick another dashboard or report and preview what will happen.

Every entry point (the canvas selection, a tile's menu, a report block's
menu, the command palette and the agent) opens the same dialog with
:meth:`MoveDialog.offer`, preset to move or copy. Nothing changes until the
person confirms; the preview under the choices says what will.
"""

from __future__ import annotations

import logging
import typing as t

import panel as pn
import panel_material_ui as pmui
from panel.viewable import Viewer

from panel_flowdash import move
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, AssetStoreError
from panel_flowdash.graph_ops import DEFAULT_DOWNSTREAM
from panel_flowdash.ui.text import escape_markdown, markdown_pane, text_typography

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger(__name__)

NEW_DASHBOARD = "new:dashboard"
NEW_REPORT = "new:report"
_NEW = {NEW_DASHBOARD: DASHBOARD_KIND, NEW_REPORT: REPORT_KIND}
_NEW_LABELS = {NEW_DASHBOARD: "New dashboard", NEW_REPORT: "New report"}

#: The agent tools whose approval is shown as a :class:`MoveProposalCard`, and the mode of each.
MOVE_TOOLS = {"move_nodes": move.MOVE, "copy_nodes": move.COPY}

# The start of the reason a proposal changed in the dialog is denied with.
_CHANGED = "Changed"


class MoveDialog(Viewer):
    """Asks where nodes go and whether they move or are copied, previewing the result first."""

    def __init__(self, editor: FlowDash, **params):
        super().__init__(**params)
        self._editor = editor
        self._nodes: list[str] = []
        self._done: move.Transfer | None = None
        self._targets: dict[str, str] = {}
        self.target = pmui.AutocompleteInput(
            label="To",
            placeholder="Search dashboards and reports",
            options={},
            min_characters=0,
            restrict=True,
            sizing_mode="stretch_width",
            css_classes=["fd-move-target"],
        )
        self.title = pmui.TextInput(
            label="Title",
            visible=False,
            sizing_mode="stretch_width",
            css_classes=["fd-move-title"],
        )
        self.mode = pmui.RadioButtonGroup(
            options={"Move": move.MOVE, "Copy": move.COPY},
            value=move.MOVE,
            css_classes=["fd-move-mode"],
        )
        self.downstream = pmui.RadioBoxGroup(
            label="Nodes left here that read from them",
            options={label: key for key, label in move.DOWNSTREAM_LABELS.items()},
            value=DEFAULT_DOWNSTREAM,
            visible=False,
            css_classes=["fd-move-downstream"],
        )
        self.preview = markdown_pane(
            "", css_classes=["fd-move-preview"], sizing_mode="stretch_width"
        )
        self.status = text_typography(
            "", variant="body2", visible=False, css_classes=["fd-move-status"]
        )
        self.cancel = pmui.Button(label="Cancel", variant="text")
        self.confirm = pmui.Button(
            label="Move", color="primary", variant="contained", css_classes=["fd-move-confirm"]
        )
        self.undo_button = pmui.Button(
            label="Undo",
            icon="undo",
            variant="text",
            visible=False,
            css_classes=["fd-move-undo"],
        )
        self.open_button = pmui.Button(
            label="Open",
            icon="open_in_new",
            color="primary",
            variant="contained",
            visible=False,
            css_classes=["fd-move-open"],
        )
        self.cancel.on_click(lambda _event: self.close())
        self.confirm.on_click(lambda _event: self.submit())
        self.open_button.on_click(lambda _event: self.open_result())
        self.undo_button.on_click(lambda _event: self.undo())
        for widget in (self.target, self.title, self.mode, self.downstream):
            widget.param.watch(self._update, "value")
        self.title.param.watch(self._update, "value_input")
        self.dialog = pmui.Dialog(
            objects=[
                self.target,
                self.title,
                self.mode,
                self.downstream,
                self.preview,
                self.status,
            ],
            actions=[self.cancel, self.undo_button, self.confirm, self.open_button],
            title="Move to…",
            open=False,
            width=520,
            css_classes=["fd-move-dialog"],
        )

    def __panel__(self):  # noqa: D105
        return self.dialog

    @property
    def done(self) -> move.Transfer | None:
        """What the last confirmed move or copy did, until the dialog opens again."""
        return self._done

    def _target_options(self) -> dict[str, str]:
        kinds = move.target_kinds(self._editor)
        options = {}
        for key, kind in _NEW.items():
            if kind in kinds:
                options[_NEW_LABELS[key]] = key
        labels: set[str] = set()
        for model in move.targets(self._editor, kinds):
            label = f"{model.title} ({move.KIND_NAMES[model.kind]})"
            if label in labels:
                label = f"{label} [{model.asset_id[:8]}]"
            labels.add(label)
            options[label] = model.asset_id
        return options

    def offer(
        self,
        node_ids: t.Iterable[str],
        mode: str = move.MOVE,
        *,
        target: str | None = None,
        title: str = "",
        downstream: str | None = None,
    ):
        """Open the dialog for *node_ids*, preset to *mode* and, from the agent, a *target*.

        *target* is an asset id, ``"new:dashboard"`` or ``"new:report"``;
        *title* names a new one.
        """
        self._nodes = list(dict.fromkeys(node_ids))
        self._done = None
        self._targets = self._target_options()
        self.status.param.update(object="", visible=False)
        self.open_button.visible = False
        self.undo_button.visible = False
        self.confirm.param.update(visible=True, loading=False, disabled=False)
        self.cancel.label = "Cancel"
        by_value = {v: k for k, v in self._targets.items()}
        with pn.io.hold():
            self.target.param.update(options=list(self._targets), value=by_value.get(target))
            self.title.value = title
            self.mode.value = mode if mode in move.MODES else move.MOVE
            self.downstream.value = downstream or DEFAULT_DOWNSTREAM
            for widget in (self.target, self.title, self.mode, self.downstream):
                widget.disabled = False
        self._update()
        self.dialog.open = True

    def close(self):
        self.dialog.open = False

    def _selected_target(self) -> move.Target | None:
        key = self._targets.get(self.target.value) if self.target.value else None
        if key is None:
            return None
        if key in _NEW:
            title = (
                self.title.value_input if self.title.value_input is not None else self.title.value
            )
            return move.Target(None, _NEW[key], title or "")
        return move.Target(key)

    def _update(self, *_events):
        if self._done is not None:
            return
        mode = self.mode.value
        noun = "Move" if mode == move.MOVE else "Copy"
        self.dialog.title = f"{noun} to…"
        self.confirm.label = noun
        target = self._selected_target()
        self.title.visible = target is not None and target.new
        if target is not None and target.new:
            self.title.placeholder = f"Untitled {move.KIND_NAMES[target.kind]}"
        source = self._editor.to_model()
        try:
            step = move.plan(source, self._nodes, mode, self.downstream.value)
        except ValueError as exc:
            self.preview.object = escape_markdown(exc)
            self.confirm.disabled = True
            return
        self.downstream.visible = mode == move.MOVE and bool(step.readers)
        if target is None:
            self.preview.object = "Pick a dashboard or report, or make a new one."
            self.confirm.disabled = True
            return
        existing = None if target.new else self._editor.store.get_asset(target.asset_id)
        title = (
            (target.title or self.title.placeholder)
            if target.new
            else (existing.title if existing else "")
        )
        lines = move.describe(source, step, title, target=existing, editor=self._editor)
        self.preview.object = "\n\n".join(lines)
        self.confirm.disabled = False

    def submit(self):
        """Move or copy the nodes as the dialog says."""
        if self.confirm.loading or self._done is not None:
            return
        target = self._selected_target()
        if target is None:
            return
        self.confirm.loading = True
        try:
            self._done = self._editor.move_to(
                self._nodes,
                target.asset_id,
                kind=target.kind,
                title=target.title,
                mode=self.mode.value,
                downstream=self.downstream.value,
            )
        except KeyError as exc:
            self._fail(exc.args[0] if exc.args else exc)
            return
        except (PermissionError, ValueError, AssetStoreError) as exc:
            self._fail(exc)
            return
        except Exception:
            logger.exception("Could not move nodes")
            self._fail("Nothing changed. See the server log for details.")
            return
        finally:
            self.confirm.loading = False
        self.status.param.update(
            object=escape_markdown(f"{self._done.label}."), visible=True, sx={}
        )
        self.confirm.visible = False
        self.cancel.label = "Close"
        for widget in (self.target, self.title, self.mode, self.downstream):
            widget.disabled = True
        self.open_button.param.update(
            label=f"Open {move.KIND_NAMES.get(self._done.target.kind, 'dashboard')}",
            visible=self._editor.open_asset is not None,
        )
        self.undo_button.visible = self._done.result.plan.mode == move.MOVE

    def _fail(self, message):
        self.status.param.update(
            object=escape_markdown(message), visible=True, sx={"color": "error.main"}
        )

    def undo(self):
        """Take the move back, out of the target too if nobody has edited it since."""
        if self._done is None or not self._editor.can_undo:
            return
        if not self._editor.undo():
            self._fail(
                "Could not move the nodes back, so they stay in "
                f"{self._done.target.title}. Check that you can still edit {self._editor.dashboard.title}."
            )
            return
        self.status.param.update(object="Moved back.", sx={})
        self.undo_button.visible = False
        self.open_button.visible = False

    def open_result(self):
        """Open the dashboard or report the nodes went to."""
        if self._done is not None and self._editor.open_asset is not None:
            self.close()
            self._editor.open_asset(self._done.target.asset_id)


class MoveProposalCard(Viewer):
    """The agent's proposal to move or copy nodes, inline in the chat: Confirm, Change or Cancel.

    It shows the same preview as the dialog. Confirm lets the agent's tool
    call run the move, Cancel denies it, and Change denies it too and opens
    the Move to… dialog prefilled, where the person takes it from there.
    """

    def __init__(self, request, state, editor: FlowDash, **params):
        super().__init__(**params)
        self.request, self.state, self._editor = request, state, editor
        self._mode = MOVE_TOOLS.get(request.tool_name, move.MOVE)
        self._planned: dict | None = None
        self.preview = markdown_pane("", css_classes=["fd-move-proposal-preview"], margin=(0, 8))
        self.outcome = text_typography(
            "",
            variant="body2",
            color="text.secondary",
            visible=False,
            margin=(0, 8),
            css_classes=["fd-move-proposal-outcome"],
        )
        self.cancel = pmui.Button(label="Cancel", variant="text", size="small")
        self.change = pmui.Button(label="Change", variant="outlined", size="small")
        self.confirm = pmui.Button(
            label="Confirm",
            color="primary",
            variant="contained",
            size="small",
            css_classes=["fd-move-proposal-confirm"],
        )
        self.cancel.on_click(lambda _event: self.decide(False))
        self.change.on_click(lambda _event: self.decide(False, change=True))
        self.confirm.on_click(lambda _event: self.decide(True))
        self.actions = pn.Row(
            pn.layout.HSpacer(),
            self.cancel,
            self.change,
            self.confirm,
            margin=(4, 4),
            sizing_mode="stretch_width",
        )
        self._layout = pmui.Paper(
            self.preview,
            self.outcome,
            self.actions,
            variant="outlined",
            sizing_mode="stretch_width",
            margin=(4, 0),
            css_classes=["fd-move-proposal"],
        )
        self._show_preview()
        request.param.watch(lambda _event: self._sync(), "status")
        self._sync()

    def __panel__(self):  # noqa: D105
        return self._layout

    def _show_preview(self):
        from panel_flowdash.agent.ops import DashboardOps, OperationError

        args = dict(self.request.final_args or self.request.args or {})
        names = args.pop("nodes", None) or []
        try:
            self._planned = DashboardOps(self._editor).plan_move(names, self._mode, **args)
        except (OperationError, PermissionError, ValueError) as exc:
            self.preview.object = escape_markdown(exc)
            self.confirm.disabled = self.change.disabled = True
            return
        planned = self._planned
        source = self._editor.to_model()
        step = move.plan(source, planned["ids"], self._mode, planned["downstream"])
        existing = (
            None if planned["target"] is None else self._editor.store.get_asset(planned["target"])
        )
        title = (
            existing.title
            if existing is not None
            else (planned["title"] or f"Untitled {move.KIND_NAMES[planned['kind']]}")
        )
        verb = "Move" if self._mode == move.MOVE else "Copy"
        where = "" if existing is not None else f"new {move.KIND_NAMES[planned['kind']]} "
        lines = [f"**{verb} to {where}*{escape_markdown(title)}*?**"]
        lines += move.describe(source, step, title, target=existing, editor=self._editor)
        self.preview.object = "\n\n".join(lines)

    def _sync(self):
        status = self.request.status
        decided = status != "pending"
        self.actions.visible = not decided
        if decided:
            reason = self.request.reason or ""
            self.outcome.object = (
                "Confirmed."
                if status == "approved"
                else "Changed in the Move to… dialog."
                if reason.startswith(_CHANGED)
                else "Cancelled."
            )
        self.outcome.visible = decided

    def decide(self, approved: bool, change: bool = False):
        """Confirm the proposal, or cancel it, with *change* opening the dialog prefilled."""
        if self.request.status != "pending":
            return
        reason = None
        if not approved:
            reason = (
                f"{_CHANGED}: the user is changing it in the Move to… dialog; nothing has moved yet."
                if change
                else "The user cancelled it; nothing moved."
            )
        try:
            self.state.resolve_approval(
                self.request.tool_call_id,
                approved,
                reason=reason,
                user=pn.state.user or self._editor.user,
            )
        except (PermissionError, ValueError) as exc:
            self.outcome.param.update(object=escape_markdown(exc), visible=True)
            return
        if change and self._planned is not None:
            planned = self._planned
            self._editor.offer_move(
                planned["ids"],
                self._mode,
                target=planned["target"] or f"new:{planned['kind']}",
                title=planned["title"],
                downstream=planned["downstream"],
            )


def move_approvals(editor: FlowDash, fallback: t.Callable | None = None) -> t.Callable:
    """Return an approval factory showing the agent's move and copy proposals as :class:`MoveProposalCard`.

    Other approvals go to *fallback*, by default panel-agents' approval card.
    """

    def factory(request, state):
        if request.tool_name in MOVE_TOOLS:
            return MoveProposalCard(request, state, editor)
        if fallback is not None:
            return fallback(request, state)
        from panel_agents.components.approval import approval_factory

        return approval_factory(request, state)

    return factory


__all__ = [
    "MOVE_TOOLS",
    "NEW_DASHBOARD",
    "NEW_REPORT",
    "MoveDialog",
    "MoveProposalCard",
    "move_approvals",
]
