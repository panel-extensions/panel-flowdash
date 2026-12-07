"""Feedback on a chat's answers: a rating and a note per answer, reviewed by admins and exported as eval cases.

The person who asked rates each answer card of a chat as helpful
(``"up"``), not helpful (``"down"``) or wrong (``"wrong"``), with an
optional note. The rating is stored on the chat itself, in its settings
under :data:`FEEDBACK_SETTING` by run and answer node, with what the admin
needs to review it without opening the chat (a chat is private to its
owner): the question, the answer's title, a one-line summary and its SQL.
Older chats have no such setting, so nothing changes in the stored format.
A chat open in a session keeps the settings it was loaded with plus its
own ratings, so an admin's later review flags only show once the chat is
opened again; a full save of the open chat writes those settings back, as
for every key :func:`~panel_flowdash.home.note_on_chat` keeps.

The admin view's Feedback section (:mod:`panel_flowdash.admin.feedback`)
lists every chat's feedback, marks items reviewed and exports the reviewed
ones as eval cases with :func:`to_eval_cases`. Rating, reviewing and
exporting are each written to the audit log as ``"feedback"`` entries.

``FlowDashApp.feedback_context`` lets the host attach its own context to a
rating as it is given, e.g. the source and tables the answer read, or the
``inputs`` and ``expected`` fields of the eval case it should become.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import typing as t
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

import yaml

from panel_flowdash.asset_store import CHAT_KIND, AssetConflictError

if t.TYPE_CHECKING:
    from panel_flowdash.asset_store import AssetModel, BaseAssetStore
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger(__name__)

#: The chat setting holding the feedback on its answers: ``{run: {node: entry}}``.
FEEDBACK_SETTING = "answer_feedback"

#: Where the session's :class:`FeedbackService` is kept in the editor's ``context``.
CONTEXT_KEY = "flowdash.feedback"

#: The ratings, with how they are named.
RATINGS = {"up": "Helpful", "down": "Not helpful", "wrong": "Wrong"}

#: The longest note kept, in characters.
MAX_NOTE = 2000

#: The longest SQL kept with a rating, in characters.
MAX_SQL = 4000

#: The name of the exported dataset.
DATASET_NAME = "flowdash_feedback"


@dataclass
class FeedbackService:
    """What a session needs to take feedback: the person, the audit log and the host's context hook.

    *audit* is called like ``FlowDashApp._audit`` (an entry kind and its
    fields); *context* is ``FlowDashApp.feedback_context``.
    """

    user: str | None
    audit: Callable[..., t.Any] | None = None
    context: Callable[[Mapping[str, t.Any]], Mapping[str, t.Any] | None] | None = None


@dataclass
class FeedbackItem:
    """One rated answer of one chat, as the admin view lists it."""

    asset_id: str
    chat_title: str
    owner: str
    run: str
    node: str
    rating: str
    note: str = ""
    by: str | None = None
    at: str | None = None
    question: str | None = None
    title: str = ""
    summary: str = ""
    sql: str | None = None
    context: dict[str, t.Any] = field(default_factory=dict)
    reviewed: bool = False
    reviewed_by: str | None = None
    reviewed_at: str | None = None

    @property
    def key(self) -> str:
        """The item's id: its chat, run and node."""
        return f"{self.asset_id}:{self.run}:{self.node}"


def now() -> str:
    """Return the time now, as feedback records it."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def service(editor: FlowDash | None) -> FeedbackService | None:
    """Return the feedback service of *editor*'s session, if the app gave it one."""
    found = editor.context.get(CONTEXT_KEY) if editor is not None else None
    return found if isinstance(found, FeedbackService) else None


def feedback_of(model: AssetModel | None) -> dict[tuple[str, str], dict[str, t.Any]]:
    """Return the feedback stored on chat *model*, by run and node."""
    stored = (model.settings or {}).get(FEEDBACK_SETTING) if model is not None else None
    if not isinstance(stored, Mapping):
        return {}
    found = {}
    for run, nodes in stored.items():
        if not isinstance(nodes, Mapping):
            continue
        for node, entry in nodes.items():
            if isinstance(entry, Mapping) and entry.get("rating") in RATINGS:
                found[(str(run), str(node))] = dict(entry)
    return found


def _nested(entries: Mapping[tuple[str, str], Mapping[str, t.Any]]) -> dict[str, dict]:
    nested: dict[str, dict] = {}
    for (run, node), entry in entries.items():
        nested.setdefault(run, {})[node] = dict(entry)
    return nested


def rate(
    editor: FlowDash,
    run: str,
    node: str,
    rating: str | None,
    note: str = "",
    *,
    answer: Mapping[str, t.Any] | None = None,
) -> dict[str, t.Any] | None:
    """Store *rating* of answer *node* of run *run* on the chat open in *editor*; None takes it back.

    *answer* describes the answer for the admin: its ``question``,
    ``title``, ``summary`` and ``sql``. The host's ``feedback_context``
    hook may add a ``context``; a hook that fails is logged and left out.
    Rating an answer again replaces its rating and clears its review.
    Returns the stored entry, or None when the rating was taken back.

    Raises
    ------
    ValueError
        If *rating* is not one of :data:`RATINGS`, no chat is open, the
        session may no longer edit the chat, or the store refused the save.
    """
    from panel_flowdash.home import note_on_chat

    current = editor.dashboard
    if current is None or current.kind != CHAT_KIND:
        raise ValueError("Answers can only be rated in a chat.")
    if rating is not None and rating not in RATINGS:
        raise ValueError(f"Unknown rating {rating!r}; expected one of {', '.join(RATINGS)}.")
    store = editor.store
    stored = store._load_any(current.asset_id) if store is not None else None
    if store is not None and (stored is None or not editor._dashboard_authorized(stored, "edit")):
        raise ValueError("You can no longer rate answers in this chat.")
    entries = feedback_of(stored if stored is not None else current)
    feedback = service(editor)
    entry: dict[str, t.Any] | None = None
    if rating is None:
        entries.pop((run, node), None)
    else:
        answer = dict(answer or {})
        sql = answer.get("sql")
        entry = {
            "rating": rating,
            "note": (note or "").strip()[:MAX_NOTE],
            "by": feedback.user if feedback is not None else getattr(editor, "user", None),
            "at": now(),
            "question": answer.get("question"),
            "title": answer.get("title") or node,
            "summary": answer.get("summary") or "",
            "sql": sql[:MAX_SQL] if isinstance(sql, str) else None,
            "reviewed": False,
        }
        if feedback is not None and feedback.context is not None:
            try:
                extra = feedback.context(
                    {**entry, "asset_id": current.asset_id, "run": run, "node": node}
                )
            except Exception:
                logger.exception("The feedback_context hook failed; the rating is kept without it")
                extra = None
            if extra:
                entry["context"] = dict(extra)
        entries[(run, node)] = entry
    previous = current.settings
    if not note_on_chat(editor, FEEDBACK_SETTING, _nested(entries)):
        current.settings = previous
        raise ValueError("The chat could not be saved.")
    if feedback is not None and feedback.audit is not None:
        try:
            feedback.audit(
                "feedback",
                action="rated" if rating is not None else "withdrew",
                rating=rating,
                note=entry["note"] if entry and entry["note"] else None,
                run=run,
                node=node,
            )
        except Exception:
            logger.exception("Could not log the rating")
    return entry


def all_feedback(store: BaseAssetStore) -> list[FeedbackItem]:
    """Return the feedback on every chat in *store*, newest first."""
    # Loads every chat with its answers; a large shared store will want a
    # query on the chat settings, or a cache, instead.
    items = []
    for chat in store.all_assets(CHAT_KIND):
        for (run, node), entry in feedback_of(chat).items():
            items.append(_item(chat, run, node, entry))
    items.sort(key=lambda item: item.at or "", reverse=True)
    return items


def _item(chat: AssetModel, run: str, node: str, entry: Mapping[str, t.Any]) -> FeedbackItem:
    context = entry.get("context")
    return FeedbackItem(
        asset_id=chat.asset_id,
        chat_title=chat.title,
        owner=chat.owner,
        run=run,
        node=node,
        rating=str(entry["rating"]),
        note=str(entry.get("note") or ""),
        by=entry.get("by"),
        at=entry.get("at"),
        question=entry.get("question"),
        title=str(entry.get("title") or node),
        summary=str(entry.get("summary") or ""),
        sql=entry.get("sql"),
        context=dict(context) if isinstance(context, Mapping) else {},
        reviewed=bool(entry.get("reviewed")),
        reviewed_by=entry.get("reviewed_by"),
        reviewed_at=entry.get("reviewed_at"),
    )


def set_reviewed(
    store: BaseAssetStore,
    asset_id: str,
    run: str,
    node: str,
    reviewed: bool,
    by: str | None,
) -> FeedbackItem | None:
    """Mark the feedback on answer *node* of run *run* in chat *asset_id* reviewed, or not.

    Only that entry of the chat's settings changes; a save that conflicts
    with another is tried again on the chat as stored then. Returns the
    item, or None when the chat or the feedback is gone.
    """
    for _attempt in range(3):
        chat = store._load_any(asset_id)
        if chat is None:
            return None
        entries = feedback_of(chat)
        entry = entries.get((run, node))
        if entry is None:
            return None
        entry["reviewed"] = reviewed
        entry["reviewed_by"] = by if reviewed else None
        entry["reviewed_at"] = now() if reviewed else None
        chat.settings = {**(chat.settings or {}), FEEDBACK_SETTING: _nested(entries)}
        try:
            store.save_asset(chat)
        except AssetConflictError:
            continue
        return _item(chat, run, node, entry)
    return None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "answer"


def _comment(text: str) -> str:
    return " ".join(str(text).split())


def to_eval_case(item: FeedbackItem) -> dict[str, t.Any]:
    """Return *item* as an eval case of Lumen's suite: a ``name``, ``inputs`` and ``metadata``.

    The inputs ask the question again; a helpful answer's SQL becomes its
    ``gold_sql``, whose rows a run must give. The host's context may
    supply more of either under ``inputs`` and ``expected``, e.g. the
    fixture to run on, and these win.
    """
    digest = hashlib.sha1(item.key.encode()).hexdigest()[:6]
    inputs: dict[str, t.Any] = {"prompts": [item.question or item.title]}
    expected: dict[str, t.Any] = {}
    if item.rating == "up" and item.sql:
        expected["gold_sql"] = item.sql
    extra_inputs = item.context.get("inputs")
    if isinstance(extra_inputs, Mapping):
        inputs.update(extra_inputs)
    extra_expected = item.context.get("expected")
    if isinstance(extra_expected, Mapping):
        expected.update(extra_expected)
    case: dict[str, t.Any] = {
        "name": f"{_slug(item.question or item.title)}_{digest}",
        "inputs": inputs,
    }
    if expected:
        case["metadata"] = expected
    return case


def to_eval_cases(items: Iterable[FeedbackItem], name: str = DATASET_NAME) -> str:
    """Return *items* as a YAML dataset of eval cases, the file format ``pydantic_evals.Dataset`` reads.

    Lumen's eval suite builds its cases as ``Case(name, inputs=Inputs(...),
    metadata=Expected(...))``; each case here has those three keys. The
    rating, the note and who gave them come before each case as comments,
    as the dataset has no field for them: a wrong answer's case needs its
    expectations written from the note before it is run.
    """
    items = list(items)
    lines = [
        f"# {len(items)} answer{'' if len(items) == 1 else 's'} reviewed in FlowDash, "
        f"exported {now()}.",
        f"name: {name}",
        "cases:" if items else "cases: []",
    ]
    for item in items:
        lines.append(
            f"# {RATINGS.get(item.rating, item.rating)}, by {_comment(item.by or 'someone')}"
            f"{f' on {_comment(item.at[:10])}' if item.at else ''}, "
            f"in chat {_comment(item.chat_title)}"
        )
        if item.note:
            lines.append(f"# Note: {_comment(item.note)}")
        if item.rating != "up":
            lines.append("# Write the expected answer from the note before running this case.")
        case = to_eval_case(item)
        if "fixture" not in case["inputs"]:
            lines.append("# No fixture: set inputs.fixture to the data this chat used.")
        lines.append(yaml.safe_dump([case], sort_keys=False, allow_unicode=True).rstrip())
    return "\n".join(lines) + "\n"


__all__ = [
    "CONTEXT_KEY",
    "FEEDBACK_SETTING",
    "RATINGS",
    "FeedbackItem",
    "FeedbackService",
    "all_feedback",
    "feedback_of",
    "rate",
    "set_reviewed",
    "to_eval_case",
    "to_eval_cases",
]
