"""From a chat's answers to dashboards: where to add an answer, and making a dashboard from several.

A chat, a dashboard of kind ``"chat"``, builds its answers in an
exploration like any Explore view, but its "Add to dashboard" asks where to:
a new dashboard named from the question, or one of the person's recent
dashboards, the one the chat last added to first (:class:`AddTargetDialog`).
"Make a dashboard" lays out a new dashboard from the answers picked
(:class:`MakeDashboardDialog`). Both copy through
:class:`~panel_flowdash.agent.exploration.ExplorationOps`.
"""

from __future__ import annotations

import logging
import typing as t

import panel as pn
import panel_material_ui as pmui
from panel.viewable import Viewer

if t.TYPE_CHECKING:
    from panel_flowdash.agent.exploration import Answer, ExplorationOps
    from panel_flowdash.dashboard_store import DashboardModel

logger = logging.getLogger(__name__)

#: The target choice that makes a new dashboard.
NEW_DASHBOARD = "__new__"


def _target_options(targets: list[DashboardModel], user: str | None) -> dict[str, str]:
    options = {"New dashboard": NEW_DASHBOARD}
    for model in targets:
        label = model.title if model.user_id == user else f"{model.title} ({model.user_id})"
        if label in options:
            label = f"{label} [{model.dashboard_id[:8]}]"
        options[label] = model.dashboard_id
    return options


class _ChatDialog(Viewer):
    """A dialog copying a chat's answers onto a dashboard, then offering to open it."""

    title_label = "Title"
    confirm_label = "Add"

    def __init__(
        self,
        ops: t.Callable[[], ExplorationOps | None],
        open_dashboard: t.Callable[[str], None] | None = None,
        *,
        on_done: t.Callable[[], None] | None = None,
        dialog_title: str,
        css_class: str,
        **params,
    ):
        super().__init__(**params)
        self._ops = ops
        self._open_dashboard = open_dashboard
        self._on_done = on_done
        self._done: str | None = None
        self.title = pmui.TextInput(label=self.title_label, sizing_mode="stretch_width")
        self.status = pmui.Typography(
            "",
            variant="body2",
            visible=False,
            margin=(8, 10, 0, 10),
            css_classes=["fd-chat-status"],
        )
        self.cancel = pmui.Button(label="Cancel", variant="text")
        self.confirm = pmui.Button(
            label=self.confirm_label,
            color="primary",
            variant="contained",
            css_classes=["fd-chat-confirm"],
        )
        self.open_button = pmui.Button(
            label="Open dashboard",
            icon="open_in_new",
            color="primary",
            variant="contained",
            visible=False,
            css_classes=["fd-chat-open"],
        )
        self.cancel.on_click(lambda _event: self.close())
        self.confirm.on_click(lambda _event: pn.state.execute(self.submit))
        self.open_button.on_click(lambda _event: self.open_result())
        self.dialog = pmui.Dialog(
            objects=self._body(),
            actions=[self.cancel, self.confirm, self.open_button],
            title=dialog_title,
            open=False,
            css_classes=[css_class],
        )

    def __panel__(self):
        return self.dialog

    def _body(self) -> list:
        raise NotImplementedError

    def _inputs(self) -> list:
        return [w for w in self._body() if w is not self.status and "disabled" in w.param]

    @property
    def done(self) -> str | None:
        """The dashboard the last copy went to, by id, until the dialog opens again."""
        return self._done

    def _reset(self):
        self._done = None
        self.status.param.update(object="", visible=False, sx={})
        self.confirm.param.update(visible=True, loading=False, disabled=False)
        self.cancel.label = "Cancel"
        self.open_button.visible = False
        for widget in self._inputs():
            widget.disabled = False

    def close(self):
        self.dialog.open = False

    def _fail(self, message: str):
        self.status.param.update(object=message, visible=True, sx={"color": "error.main"})

    def _finished(self, model: DashboardModel, message: str):
        self._done = model.dashboard_id
        self.status.param.update(object=message, visible=True, sx={})
        self.confirm.visible = False
        for widget in self._inputs():
            widget.disabled = True
        self.cancel.label = "Close"
        self.open_button.visible = self._open_dashboard is not None
        if self._on_done is not None:
            self._on_done()

    def open_result(self):
        """Open the dashboard the answers were copied onto."""
        if self._done is not None and self._open_dashboard is not None:
            self.close()
            self._open_dashboard(self._done)

    async def submit(self):
        # A second click, or Enter and a click, lands before the first copy finishes.
        if self.confirm.loading or self._done is not None:
            return
        self.confirm.loading = True
        ops = self._ops()
        if ops is None:
            self._fail("Nothing can be added from here.")
            self.confirm.loading = False
            return
        try:
            await self._copy(ops)
        except (PermissionError, ValueError) as exc:
            self._fail(str(exc))
        except Exception as exc:
            logger.exception("Could not copy the chat's answers")
            self._fail(f"Nothing was added: {exc}")
        finally:
            self.confirm.loading = False

    async def _copy(self, ops: ExplorationOps):
        raise NotImplementedError


class AddTargetDialog(_ChatDialog):
    """Asks which dashboard a chat's answer goes to: a new one, or a recent one, the last pick first."""

    def __init__(self, ops, open_dashboard=None, on_done=None, **params):
        self.target = pmui.RadioBoxGroup(
            options={}, value=None, inline=False, margin=(0, 10), css_classes=["fd-add-target"]
        )
        self._answer: tuple[str, str] | None = None
        super().__init__(
            ops,
            open_dashboard,
            on_done=on_done,
            dialog_title="Add to dashboard",
            css_class="fd-add-target-dialog",
            **params,
        )
        self.target.param.watch(lambda _event: self._on_target(), "value")

    def _body(self):
        return [self.target, self.title, self.status]

    @property
    def answer(self) -> tuple[str, str] | None:
        """The answer being added, as its run and node."""
        return self._answer

    def offer(self, run: str, node: str, question: str | None = None):
        """Open the dialog for adding the answer *node* of run *run*, asked as *question*."""
        ops = self._ops()
        if ops is None:
            return
        self._answer = (run, node)
        self._reset()
        targets = ops.add_targets()
        user = ops.dashboard.editor.user
        options = _target_options(targets, user)
        last = ops.last_target(targets)
        self.target.param.update(options=options, value=last or NEW_DASHBOARD)
        self.title.value = question or node
        self._on_target()
        self.dialog.open = True

    def _on_target(self):
        self.title.visible = self.target.value == NEW_DASHBOARD

    async def _copy(self, ops):
        if self._answer is None:
            return
        run, node = self._answer
        target = self.target.value
        new = target == NEW_DASHBOARD
        model, name = await ops.add_to_other(
            run, node, None if new else target, title=self.title.value if new else None
        )
        self._finished(model, f"Added {name} to {model.title}.")


class MakeDashboardDialog(_ChatDialog):
    """Picks a chat's answers and makes one new, laid out dashboard from them."""

    confirm_label = "Make dashboard"

    def __init__(self, ops, open_dashboard=None, on_done=None, **params):
        self.picked = pmui.CheckBoxGroup(
            options={}, value=[], inline=False, margin=(0, 10), css_classes=["fd-make-answers"]
        )
        self.empty = pmui.Typography(
            "This chat has no answers to make a dashboard from yet.",
            variant="body2",
            visible=False,
            margin=(0, 10),
        )
        self._answers: dict[str, Answer] = {}
        super().__init__(
            ops,
            open_dashboard,
            on_done=on_done,
            dialog_title="Make a dashboard from this chat",
            css_class="fd-make-dashboard-dialog",
            **params,
        )

    def _body(self):
        return [self.empty, self.picked, self.title, self.status]

    def offer(self):
        """Open the dialog with the chat's answers, picking those added somewhere, else all."""
        ops = self._ops()
        if ops is None:
            return
        self._reset()
        answers = ops.chat_answers()
        self._answers = {f"{a.run}:{a.node}": a for a in answers}
        options = {}
        for key, answer in self._answers.items():
            label = f"{answer.title}: {answer.question}" if answer.question else answer.title
            if label in options:
                label = f"{label} ({answer.node})"
            options[label] = key
        added = [key for key, a in self._answers.items() if a.added_to is not None]
        self.picked.param.update(options=options, value=added or list(self._answers))
        chat = ops.dashboard.editor.dashboard
        self.title.value = chat.title if chat is not None else ""
        self.empty.visible = not answers
        self.picked.visible = self.title.visible = bool(answers)
        self.confirm.disabled = not answers
        self.dialog.open = True

    async def _copy(self, ops):
        picked = [self._answers[key] for key in self._answers if key in self.picked.value]
        if not picked:
            self._fail("Pick at least one answer.")
            return
        model = await ops.make_dashboard([(a.run, a.node) for a in picked], self.title.value)
        count = len(picked)
        self._finished(
            model, f"Made {model.title} from {count} answer{'s' if count != 1 else ''}."
        )


__all__ = ["NEW_DASHBOARD", "AddTargetDialog", "MakeDashboardDialog"]
