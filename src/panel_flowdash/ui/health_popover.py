"""The health chip in the dashboard header and its popover with the pipeline and the issues."""

from __future__ import annotations

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.ui.compiled import stylesheet
from panel_flowdash.ui.health import FAILED, OK, WAITING, DashboardHealth
from panel_flowdash.ui.issue_banner import IssueBanner, mark_issue_targets
from panel_flowdash.ui.pipeline import PipelineStrip, pipeline_stages

_COLORS = {OK: "success", WAITING: "warning", FAILED: "error"}


def chip_label(health: DashboardHealth) -> str:
    """Return the chip's text: "9/9 up to date", or the counts of failed and waiting tiles."""
    tiles = len(health.tiles)
    if not tiles:
        return ""
    parts = []
    if health.failed:
        parts.append(f"{len(health.failed)} failed")
    if health.waiting:
        parts.append(f"{len(health.waiting)} waiting")
    if parts:
        return " · ".join(parts)
    return f"{tiles}/{tiles} up to date"


def _chip_sx(status: str) -> dict:
    color = _COLORS[status]
    return {
        "textTransform": "none",
        "minWidth": 0,
        "height": "28px",
        "px": 1.5,
        "gap": 1,
        "borderRadius": "var(--fd-radius-full, 999px)",
        "fontWeight": 500,
        "whiteSpace": "nowrap",
        "color": f"{color}.main",
        "bgcolor": f"color-mix(in srgb, var(--mui-palette-{color}-main) 12%, transparent)",
        "&:hover": {
            "bgcolor": f"color-mix(in srgb, var(--mui-palette-{color}-main) 20%, transparent)"
        },
        "&::before": {
            "content": '""',
            "width": "8px",
            "height": "8px",
            "borderRadius": "50%",
            "flexShrink": 0,
            "bgcolor": f"{color}.main",
        },
    }


class HealthPopover(Viewer):
    """A chip saying whether the tiles are up to date, opening the pipeline and the issues.

    The chip is coloured by the worst tile status and counts the failed and
    waiting tiles. Its popover shows the pipeline strip (source, transform
    and view stages, each with a status dot) and, while some tiles failed or
    wait, the issue banner with its Show issues action. The health's changes
    are followed automatically; the pipeline is read from the editor's graph
    when the popover opens, and by :meth:`sync` while it is open.
    """

    editor = param.Parameter(doc="The FlowDash editor whose tiles are reported.")

    health = param.ClassSelector(class_=DashboardHealth, doc="The tiles' health.")

    def __init__(self, **params):
        super().__init__(**params)
        self._pipeline: PipelineStrip | None = None
        self.banner = IssueBanner(health=self.health, on_show=self._show_issues)
        self.chip = pn.ui.Button(
            label="",
            variant="text",
            size="small",
            margin=0,
            visible=False,
            css_classes=["fd-health-chip"],
            sx=_chip_sx(OK),
            stylesheets=[stylesheet("bar-actions")],
        )
        self._status = OK
        self.chip.on_click(self._toggle)
        self._ok_note = pn.ui.Typography(
            "Every tile shows current data.",
            variant="body2",
            margin=0,
            sx={"color": "text.secondary"},
        )
        # Filled the first time it opens, so a closed popover renders no content.
        self.popup = pn.ui.Popup(
            anchor_origin={"horizontal": "left", "vertical": "bottom"},
            transform_origin={"horizontal": "left", "vertical": "top"},
            modal=False,
            label="Dashboard health",
            css_classes=["fd-health-popover"],
            sx={
                "& .MuiPopover-paper": {
                    "p": 2,
                    "mt": 1,
                    "maxWidth": "min(560px, calc(100vw - 32px))",
                    "display": "flex",
                    "flexDirection": "column",
                    "gap": 1.5,
                    "borderRadius": "12px",
                },
            },
        )
        self.banner._banner.margin = 0
        # The popup takes the chip beside it as its trigger, and the reveal
        # must stay mounted while the popup is closed.
        self._view = pn.Row(
            self.chip,
            self.popup,
            self.banner._focus,
            margin=0,
            align="center",
            # Only as wide as the chip, so the chip flows inline with the text around it.
            styles={"width": "fit-content", "flex": "0 0 auto"},
        )
        self.health.param.watch(self.sync, ["failed", "waiting", "tiles", "origins"])
        self.popup.param.watch(self._on_open, "open")

    @property
    def pipeline(self) -> PipelineStrip:
        if self._pipeline is None:
            self._pipeline = PipelineStrip()
            self._pipeline.update(self._stages())
        return self._pipeline

    def _stages(self):
        return pipeline_stages(
            self.editor._dataflow_graph.edges, self._titles(), self.health.status
        )

    @pn.io.hold()
    def _toggle(self, _event=None):
        self.popup.open = not self.popup.open

    def _on_open(self, event):
        if not event.new:
            return
        if not self.popup.objects:
            self.popup.objects = [self.pipeline, self._ok_note, self.banner._banner]
        self._sync_pipeline()

    def _show_issues(self, affected: list[str]):
        editor = self.editor
        views = list(editor._tile_grid.objects)
        ids = list(editor._grid_ids)
        mark_issue_targets(views, [views[ids.index(i)] for i in affected if i in ids])
        self.popup.open = False

    def _titles(self) -> dict[str, str]:
        editor = self.editor
        titles = {}
        for item in editor._tile_items:
            entry = editor._component_entries.get(item["component_id"])
            title = (item.get("config") or {}).get("title")
            titles[item["instance_id"]] = title or (entry.title if entry else item["component_id"])
        return titles

    def sync(self, *_events):
        """Re-read the health, and the dataflow graph while the popover is open.

        Edit mode hides the popover, so its pipeline strip is left as it is
        until view mode, which syncs it again. The chip's text still follows
        the health, as the full-screen toolbar mirrors it.
        """
        editing = bool(self.editor.editable)
        self.banner.active = not editing
        health = self.health
        status = FAILED if health.failed else WAITING if health.waiting else OK
        label = chip_label(health)
        with pn.io.hold():
            if not editing:
                if self.popup.open:
                    self._sync_pipeline()
                self._ok_note.visible = status == OK
            if status != self._status:
                self._status = status
                self.chip.sx = _chip_sx(status)
            self.chip.param.update(
                label=label,
                visible=bool(label),
                description=f"{health.summary()}. Show the pipeline and any issues.",
            )
            if editing or not label:
                self.popup.open = False

    def _sync_pipeline(self):
        """Fill the pipeline strip, which only the open popover shows."""
        self.pipeline.update(self._stages())

    def __panel__(self):
        """Render the chip with its popover."""
        return self._view
