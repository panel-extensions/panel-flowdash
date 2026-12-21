"""Dialog for creating a report from a dashboard or a dashboard from a report."""

from __future__ import annotations

import dataclasses
import typing as t
from collections.abc import Callable

import panel as pn

from panel_flowdash.asset_store import REPORT_KIND, AssetModel
from panel_flowdash.ui.report_view import notice_icon
from panel_flowdash.ui.text import escape_markdown
from panel_flowdash.ui.tokens import aligned_children, host_limits, m, notice_sx, px
from panel_flowdash.util import close_dialog, open_dialog


@dataclasses.dataclass
class CreateCopyDialogParts:
    """Interactive widgets of the create-copy dialog, returned for tests and callers."""

    title_input: pn.ui.TextInput
    start_with: pn.ui.RadioBoxGroup
    cancel_button: pn.ui.Button
    create_button: pn.ui.Button
    content: pn.ui.Column
    dialog_title: str


def build_create_copy_dialog(
    source: AssetModel,
    target_kind: str,
    *,
    default_title: str,
    validate_title: Callable[[str], str | None],
    on_create: Callable[[str, bool], t.Any],
    on_close: Callable[[], None] = close_dialog,
) -> CreateCopyDialogParts:
    """Build the create-report or create-dashboard copy dialog widgets.

    *on_create* is called with ``(title, empty)`` where *empty* is True when the
    user chose an empty report or empty dashboard over the copied dataflow.
    """
    making_report = target_kind == REPORT_KIND
    dialog_title = "Create a report" if making_report else "Create a dashboard"
    escaped = escape_markdown(source.title)
    if making_report:
        lead_text = f"From **{escaped}**. The report opens in edit mode so you can write around the charts."
        options = {
            "The dashboard's charts and sections": "seeded",
            "An empty report": "empty",
        }
        descriptions = {
            "seeded": (
                "One section per group, in tile order. You can reorder, write and use Ask from there."
            ),
            "empty": "The dataflow is there to place charts from.",
        }
        info_text = (
            "The report gets its own copy of the dashboard's dataflow. "
            "Changes to one don't change the other."
        )
        confirm_label = "Create report"
    else:
        lead_text = (
            f"From **{escaped}**. The dashboard opens in edit mode so you can arrange the tiles."
        )
        options = {
            "The report's charts as tiles": "seeded",
            "An empty dashboard": "empty",
        }
        descriptions = {
            "seeded": (
                "Each chart, table and KPI placed in a responsive grid. "
                "You can move and resize them from there."
            ),
            "empty": "The dataflow is there to place tiles from.",
        }
        info_text = (
            "The dashboard gets its own copy of the report's dataflow. "
            "Changes to one don't change the other."
        )
        confirm_label = "Create dashboard"

    lead = pn.ui.Typography(
        lead_text,
        variant="body2",
        margin=0,
        sizing_mode="stretch_width",
        sx={"color": "text.secondary", "& p": {"m": 0}},
    )
    title_input = pn.ui.TextInput(
        label="Title",
        value=default_title,
        sizing_mode="stretch_width",
        margin=0,
        css_classes=["fd-create-copy-title"],
    )
    start_label = pn.ui.Typography(
        "Start with",
        variant="caption",
        margin=0,
        sx={"color": "text.secondary", "fontWeight": 500},
    )
    start_with = pn.ui.RadioBoxGroup(
        options=options,
        descriptions=descriptions,
        value="seeded",
        margin=0,
        sizing_mode="stretch_width",
        css_classes=["fd-create-copy-start"],
    )
    info_icon = notice_icon("info", "info")
    notice = pn.ui.Paper(
        pn.ui.FlexBox(
            info_icon,
            pn.ui.Typography(
                info_text,
                variant="body2",
                margin=0,
                sx={"color": "inherit"},
                styles={"flex": "1 1 auto"},
                stylesheets=[host_limits(min_width="0")],
            ),
            flex_wrap="nowrap",
            align_items="center",
            sx=aligned_children(),
            gap=px(3),
            margin=0,
            sizing_mode="stretch_width",
        ),
        elevation=0,
        margin=0,
        sizing_mode="stretch_width",
        sx={
            **notice_sx("info"),
            "py": px(3),
            "px": px(4),
        },
        css_classes=["fd-create-copy-note"],
    )
    cancel_button = pn.ui.Button(
        label="Cancel",
        variant="text",
        margin=0,
        css_classes=["fd-create-copy-cancel"],
    )
    create_button = pn.ui.Button(
        label=confirm_label,
        variant="contained",
        color="primary",
        margin=0,
        css_classes=["fd-create-copy-confirm"],
    )

    def _current_title() -> str:
        raw = title_input.value_input
        if raw is None:
            raw = title_input.value
        return (raw or "").strip()

    def _validate(*_events) -> str | None:
        error = validate_title(_current_title())
        title_input.param.update(error_state=bool(error), helper_text=error or "")
        create_button.disabled = bool(error)
        return error

    def _submit(*_events) -> None:
        if _validate():
            return
        chosen_title = _current_title()
        empty = start_with.value == "empty"
        on_close()
        on_create(chosen_title, empty)

    title_input.param.watch(_validate, ["value_input", "value"])
    if "enter_pressed" in title_input.param:
        title_input.param.watch(_submit, "enter_pressed")
    cancel_button.on_click(lambda _event: on_close())
    create_button.on_click(_submit)
    _validate()

    content = pn.ui.Column(
        lead,
        title_input,
        pn.ui.Column(
            start_label,
            start_with,
            margin=0,
            sizing_mode="stretch_width",
            sx={"gap": px(1)},
        ),
        notice,
        pn.ui.Row(
            pn.ui.HSpacer(),
            cancel_button,
            create_button,
            margin=m(t=1),
            sizing_mode="stretch_width",
            sx={"gap": px(2)},
        ),
        margin=0,
        sizing_mode="stretch_width",
        sx={"gap": px(4)},
        css_classes=["fd-create-copy-dialog"],
    )
    return CreateCopyDialogParts(
        title_input=title_input,
        start_with=start_with,
        cancel_button=cancel_button,
        create_button=create_button,
        content=content,
        dialog_title=dialog_title,
    )


def open_create_copy_dialog(
    source: AssetModel,
    target_kind: str,
    *,
    default_title: str,
    validate_title: Callable[[str], str | None],
    on_create: Callable[[str, bool], t.Any],
) -> CreateCopyDialogParts:
    """Open the create-report or create-dashboard dialog in the session's page dialog."""
    parts = build_create_copy_dialog(
        source,
        target_kind,
        default_title=default_title,
        validate_title=validate_title,
        on_create=on_create,
    )
    open_dialog(parts.dialog_title, parts.content, width="sm", full_width=True)
    return parts


__all__ = ["CreateCopyDialogParts", "build_create_copy_dialog", "open_create_copy_dialog"]
