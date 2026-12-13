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
from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.graph_ops import DEFAULT_DOWNSTREAM
from panel_flowdash.ui.text import markdown_pane

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger(__name__)

NEW_DASHBOARD = "new:dashboard"
NEW_REPORT = "new:report"
_NEW = {NEW_DASHBOARD: DASHBOARD_KIND, NEW_REPORT: REPORT_KIND}
_NEW_LABELS = {NEW_DASHBOARD: "New dashboard", NEW_REPORT: "New report"}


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
        self.status = pmui.Typography(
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
        kinds = [k for k in move.TARGET_KINDS if k in self._editor.asset_kinds]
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
            self.preview.object = str(exc)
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
        except (PermissionError, ValueError, KeyError) as exc:
            self.status.param.update(object=str(exc), visible=True, sx={"color": "error.main"})
            return
        except Exception as exc:
            logger.exception("Could not move nodes")
            self.status.param.update(
                object=f"Nothing changed: {exc}", visible=True, sx={"color": "error.main"}
            )
            return
        finally:
            self.confirm.loading = False
        self.status.param.update(object=f"{self._done.label}.", visible=True, sx={})
        self.confirm.visible = False
        self.cancel.label = "Close"
        for widget in (self.target, self.title, self.mode, self.downstream):
            widget.disabled = True
        self.open_button.param.update(
            label=f"Open {move.KIND_NAMES.get(self._done.target.kind, 'dashboard')}",
            visible=self._editor.open_asset is not None,
        )
        self.undo_button.visible = self._done.result.plan.mode == move.MOVE

    def undo(self):
        """Take the move back, out of the target too if nobody has edited it since."""
        if self._done is None or not self._editor.can_undo:
            return
        self._editor.undo()
        self.status.object = "Moved back."
        self.undo_button.visible = False
        self.open_button.visible = False

    def open_result(self):
        """Open the dashboard or report the nodes went to."""
        if self._done is not None and self._editor.open_asset is not None:
            self.close()
            self._editor.open_asset(self._done.target.asset_id)


__all__ = ["NEW_DASHBOARD", "NEW_REPORT", "MoveDialog"]
