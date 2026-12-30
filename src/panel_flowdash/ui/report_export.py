"""The Report view's Export button and dialog: pick a format, then the browser saves the file."""

from __future__ import annotations

import io
import logging
import typing as t

import panel as pn
import param

from panel_flowdash.ui.dialogs import cancel_button, make_dialog, primary_button
from panel_flowdash.ui.launcher import build_downloader

if t.TYPE_CHECKING:
    from panel_flowdash.export import ExportFile

logger = logging.getLogger(__name__)

EXPORT_NOTE = (
    "The file holds the report's values as they are now. Anyone you send it to can read "
    "them, and it cannot be taken back."
)
PENDING_LABEL = "Include questions not answered yet"


class ReportExport(param.Parameterized):
    """The Export button of the Report view, its dialog and the download it starts."""

    editor = param.Parameter(doc="The FlowDash editor whose report is exported.")

    exporting = param.Boolean(default=False, doc="Whether an export is being built.")

    def __init__(self, **params):
        super().__init__(**params)
        self._button: pn.ui.Button | None = None
        self._dialog: pn.ui.Dialog | None = None
        # The editor mounts the host and the download beside its views. The
        # download is always there, for exports the assistant makes; the dialog
        # joins the host the first time it opens.
        self.host = pn.Column(margin=0, width=0, height=0, sizing_mode="fixed")
        self.downloader = build_downloader()

    @property
    def button(self) -> pn.ui.Button:
        """The Report view's Export button, made on first use."""
        if self._button is None:
            self._button = pn.ui.Button(
                label="Export",
                icon="download",
                variant="text",
                size="small",
                margin=0,
                align="center",
                css_classes=["fd-report-export"],
            )
            self._button.on_click(lambda _event: self.open())
        return self._button

    @property
    def dialog(self) -> pn.ui.Dialog:
        """The dialog picking the format, made and mounted the first time it is needed."""
        if self._dialog is None:
            from panel_flowdash.export import FORMATS

            self._format = pn.ui.RadioBoxGroup(
                label="Format",
                options={f.label: f.name for f in FORMATS.values()},
                value="html",
                inline=False,
                margin=(0, 0, 8, 0),
                css_classes=["fd-report-export-format"],
            )
            self._pending = pn.ui.Switch(
                label=PENDING_LABEL,
                value=False,
                margin=(0, 0, 8, 0),
                css_classes=["fd-report-export-pending"],
            )
            self._note = pn.ui.Typography(
                EXPORT_NOTE, variant="body2", margin=0, sx={"color": "text.secondary"}
            )
            self._cancel = cancel_button()
            self._cancel.on_click(lambda _event: self.close())
            self._confirm = primary_button("Export", css_classes=["fd-report-export-confirm"])
            self._confirm.on_click(self._on_export)
            self._dialog = make_dialog(
                self._format,
                self._pending,
                self._note,
                title="Export report",
                primary=self._confirm,
                cancel=self._cancel,
                css_classes=["fd-report-export-dialog"],
            )
            self.host.append(self._dialog)
        return self._dialog

    def _has_pending(self) -> bool:
        from panel_flowdash.report import report_blocks

        turns = {turn.id: turn for turn in self.editor.turns}
        return any(
            turns.get(block.get("turn")) is not None and turns[block["turn"]].status == "pending"
            for block in report_blocks(self.editor).blocks
        )

    def open(self):
        """Open the dialog, offering pending questions only when the report has some."""
        dialog = self.dialog
        self._pending.visible = self._has_pending()
        dialog.open = True

    def close(self):
        """Close the dialog."""
        if self._dialog is not None:
            self._dialog.open = False

    def send(self, file: ExportFile):
        """Make the browser save *file*."""
        self.downloader.data = None
        self.downloader.param.update(
            callback=lambda: io.BytesIO(file.data), filename=file.filename
        )
        self.downloader.transfer(download=True)

    async def _on_export(self, _event=None):
        if self.exporting:
            return
        from panel_flowdash.export import ExportUnavailable, export_report_async

        editor = self.editor
        self.exporting = True
        self._confirm.param.update(loading=True, disabled=True)
        try:
            file = await export_report_async(
                editor,
                self._format.value,
                include_pending=self._pending.visible and self._pending.value,
            )
        except ExportUnavailable as exc:
            editor._notify("warning", str(exc), duration=8000)
            return
        except Exception:
            logger.exception("Exporting the report failed")
            editor._notify("error", "The report could not be exported.", duration=5000)
            return
        finally:
            self.exporting = False
            self._confirm.param.update(loading=False, disabled=False)
        self.send(file)
        self.close()
        editor._notify("success", f"Exported {file.filename}", duration=3000)
