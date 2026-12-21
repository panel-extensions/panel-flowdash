"""The Feedback section of the admin view: the ratings people gave their chats' answers, to review.

It lists every rating (see :mod:`panel_flowdash.feedback`), newest first:
the question, the answer, the rating and its note, who gave it and when,
and the chat. An admin marks an item reviewed with its switch, and exports
the reviewed items as eval cases for Lumen's suite. Opening the chat works
for its owner only, as a chat is private; the row holds what the admin
needs to review it. Like the rest of Admin it is for admins only, and it
checks again before it reads or changes anything.
"""

from __future__ import annotations

import io
import typing as t

import panel as pn
import param
from panel.viewable import Viewer

from panel_flowdash.admin.audit import _when
from panel_flowdash.admin.form import current_app
from panel_flowdash.admin.kit import caption, toolbar
from panel_flowdash.asset_store import AssetStoreError
from panel_flowdash.feedback import (
    DATASET_NAME,
    RATINGS,
    FeedbackItem,
    all_feedback,
    set_reviewed,
    to_eval_cases,
)
from panel_flowdash.project import Problem, Project, ProjectError, ProjectSection
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.text import escape_markdown

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp

ALL = ""

#: The review states offered, by label.
STATES = {"To review": "open", "Reviewed": "reviewed", "All": ALL}

#: The chip tone of each rating.
TONES = {"up": "success", "down": "warning", "wrong": "error"}

#: How many items the table shows; the export has every reviewed item.
SHOWN = 200

FEEDBACK_COLUMNS = [
    {"key": "time", "label": "When", "width": "1.1fr", "kind": "date"},
    {"key": "question", "label": "Question and answer", "width": "2.4fr"},
    {"key": "rating", "label": "Rating", "width": "0.9fr", "kind": "chip"},
    {"key": "note", "label": "Note", "width": "2fr"},
    {"key": "person", "label": "Who", "width": "0.9fr", "kind": "person"},
    {"key": "chat", "label": "Chat", "width": "1.3fr"},
    {"key": "open", "label": "", "width": "48px", "kind": "button", "sortable": False},
    {
        "key": "reviewed",
        "label": "Reviewed",
        "width": "0.8fr",
        "kind": "switch",
        "align": "center",
    },
]


class FeedbackAdmin(Viewer):
    """The admin view's Feedback section: ratings to review, and the reviewed ones as eval cases."""

    rating = param.String(default=ALL, doc="Only items with this rating; empty for every rating.")

    state = param.String(
        default="open", doc="Only items to review (open), reviewed ones, or all (empty)."
    )

    def __init__(self, project: Project, editable: bool = True, **params):
        super().__init__(**params)
        self.project = project
        self.editable = editable
        self._app: FlowDashApp | None = current_app()
        self._items: list[FeedbackItem] = []
        self._rating = pn.ui.Select(
            label="Rating",
            options={"All": ALL, **{label: key for key, label in RATINGS.items()}},
            value=ALL,
            width=170,
            margin=0,
            css_classes=["flowdash-feedback-rating"],
        )
        self._rating.link(self, value="rating", bidirectional=True)
        self._state = pn.ui.Select(
            label="Status",
            options=STATES,
            value="open",
            width=170,
            margin=0,
            css_classes=["flowdash-feedback-state"],
        )
        self._state.link(self, value="state", bidirectional=True)
        self._refresh = pn.ui.Button(
            label="Refresh",
            icon="refresh",
            variant="text",
            margin=0,
            on_click=lambda _e: self.refresh(),
        )
        self._export = pn.ui.FileDownload(
            callback=self._cases_file,
            filename=f"{DATASET_NAME}.yaml",
            label="Export reviewed as eval cases",
            icon="download",
            variant="outlined",
            margin=0,
            css_classes=["flowdash-feedback-export"],
        )
        self._count = caption("", styles={"white-space": "nowrap"})
        self._alert = pn.ui.Alert(
            object="", severity="error", visible=False, sizing_mode="stretch_width", margin=0
        )
        filters = toolbar(
            self._rating,
            self._state,
            pn.ui.HSpacer(),
            self._refresh,
            self._export,
            margin=(0, 0, 16, 0),
            styles={"gap": "8px"},
        )
        self._table = DataTable(
            columns=FEEDBACK_COLUMNS,
            empty="No feedback matches.",
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-feedback"],
        )
        self._table.on_edit(self._on_edit)
        self._table.on_action(self._on_action)
        self._layout = pn.ui.Column(
            self._alert,
            filters,
            self._table,
            pn.ui.Row(self._count, margin=(8, 0, 0, 0)),
            caption(
                "Ratings are stored on each chat. A chat opens for its owner only; "
                "the row holds the question and answer to review. The export is a "
                "pydantic-evals dataset of the reviewed items, the cases Lumen's eval suite runs.",
                margin=(4, 0, 0, 0),
            ),
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-feedback-section"],
        )
        self.param.watch(lambda *_events: self._show(), ["rating", "state"])
        self.refresh()

    def _allowed(self) -> bool:
        app = self._app
        return app is not None and app._still_admin()

    def _store(self):
        return self._app.store if self._app is not None else None

    def refresh(self):
        """Read the feedback again and show it."""
        store = self._store()
        if not self._allowed() or store is None:
            self._items = []
            self._alert.param.update(object="Only admins can review feedback.", visible=True)
        else:
            self._alert.visible = False
            self._items = all_feedback(store)
        self._show()

    def filtered(self) -> list[FeedbackItem]:
        """Return the items the filters keep, newest first."""
        kept = []
        for item in self._items:
            if self.rating and item.rating != self.rating:
                continue
            if self.state == "open" and item.reviewed:
                continue
            if self.state == "reviewed" and not item.reviewed:
                continue
            kept.append(item)
        return kept

    def _row(self, item: FeedbackItem) -> dict[str, t.Any]:
        answer = " · ".join(p for p in (item.title, item.summary) if p)
        mine = self._app is not None and item.owner in self._app._identity.user_names
        reviewed_by = (
            f"Reviewed by {item.reviewed_by} {_when(item.reviewed_at)}"
            if item.reviewed
            else "Mark reviewed"
        )
        return {
            "id": item.key,
            "time": {"value": item.at, "text": _when(item.at)},
            "question": {
                "text": item.question or item.title,
                "secondary": answer,
                "title": item.sql or answer,
            },
            "rating": {
                "label": RATINGS.get(item.rating, item.rating),
                "tone": TONES.get(item.rating),
            },
            "note": {"text": item.note, "title": item.note}
            if item.note
            else {"text": "", "muted": True},
            "person": item.by or "",
            "chat": {
                "text": item.chat_title,
                "secondary": f"owned by {item.owner}",
                "title": None if mine else f"Only {item.owner} can open this chat",
            },
            "open": (
                {"icon": "open_in_new", "action": "open", "title": "Open the chat"}
                if mine
                else None
            ),
            "reviewed": {
                "value": item.reviewed,
                "disabled": not self.editable,
                "title": reviewed_by,
            },
        }

    def _show(self):
        items = self.filtered()
        self._table.object = [self._row(item) for item in items[:SHOWN]]
        total = len(items)
        text = f"{total:,} item{'' if total == 1 else 's'}"
        if total > SHOWN:
            text = f"Showing the latest {SHOWN} of {text}"
        reviewed = sum(item.reviewed for item in self._items)
        self._count.object = escape_markdown(f"{text}; {reviewed:,} reviewed in all.")

    def _find(self, key: str) -> FeedbackItem | None:
        return next((item for item in self._items if item.key == key), None)

    def review(self, key: str, reviewed: bool = True) -> FeedbackItem | None:
        """Mark the item *key* reviewed, or not, and log it."""
        item = self._find(key)
        store = self._store()
        if item is None or store is None or not self._allowed() or not self.editable:
            self._table.reset_edits()
            return None
        user = self._app._identity.user
        try:
            updated = set_reviewed(store, item.asset_id, item.run, item.node, reviewed, user)
        except AssetStoreError as error:
            self._table.reset_edits()
            self._alert.param.update(
                object=f"Could not update the chat: {escape_markdown(error)}", visible=True
            )
            return None
        if updated is None:
            self.refresh()
            self._alert.param.update(
                object="The chat or its feedback changed or is gone; the list is reloaded.",
                visible=True,
            )
            return None
        self._alert.visible = False
        self._items[self._items.index(item)] = updated
        self._app._audit(
            "feedback",
            action="reviewed" if reviewed else "reopened",
            rating=updated.rating,
            chat=updated.asset_id,
            run=updated.run,
            node=updated.node,
        )
        self._show()
        return updated

    def _on_edit(self, key: str, column: str, value: t.Any):
        if column == "reviewed":
            self.review(key, bool(value))

    def _on_action(self, key: str, action: str):
        item = self._find(key)
        if item is not None and action == "open" and self._app is not None:
            self._app._navigate_to(f"/asset/{item.asset_id}")

    def export(self) -> str:
        """Return the reviewed items as eval cases (YAML), and log the export."""
        if not self._allowed():
            return ""
        store = self._store()
        items = [item for item in all_feedback(store) if item.reviewed] if store else []
        self._app._audit("feedback", action="exported", count=len(items))
        return to_eval_cases(items)

    def _cases_file(self) -> io.StringIO:
        return io.StringIO(self.export())

    def __panel__(self):
        """Render the section."""
        return self._layout


def feedback_admin(project: Project, editable: bool) -> FeedbackAdmin:
    """Build the Feedback section of the admin view."""
    return FeedbackAdmin(project, editable)


def _no_section(section):
    raise ProjectError([Problem("`feedback` is not a project file section.")])


# Listed in the admin view, but not a section of the project file: it is not registered.
FEEDBACK = ProjectSection(
    "feedback",
    _no_section,
    title="Feedback",
    icon="thumbs_up_down",
    description=(
        "Ratings people gave their chats' answers, with their notes: review them, "
        "and export the reviewed ones as eval cases."
    ),
    settings_view=feedback_admin,
    group="Content",
)
