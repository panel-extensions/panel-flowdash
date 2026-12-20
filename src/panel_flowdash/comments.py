"""Threaded comments on dashboards, reports and chats.

A comment belongs to an asset, and optionally to something in it: a node
(its tile on the dashboard and its block in the report), a group or an
answer in the asset's Ask feed or chat. An anchor may carry the label it
had when the comment was made, so the comment still says what it was on
after the tile or answer is gone. A thread is a comment with its
replies; a thread is resolved and reopened as a whole.

Comments live beside the asset in its store, never inside the saved model
(see :meth:`~panel_flowdash.asset_store.BaseAssetStore.load_comments`): one
JSON document per asset holding the comments and the asset's comment
settings, so saving a dashboard and commenting on it never conflict.

Who may do what follows the asset's sharing:

- everyone who may open the asset reads its comments;
- everyone who may edit it comments, replies and resolves threads; viewers do
  too when the asset's administrators allow it (``viewers_comment``, off
  unless the app's ``comment_viewers`` default turns it on);
- authors edit and delete their own comments, and administrators delete any.

``@name`` in a comment mentions a person, or a group when the name is a
known group and not a known person. Each change is written to the audit log
as a ``"comment"`` entry (the action, the comment, its thread and anchor and
whom it mentions, never the text) and passed to the app's ``comment_hook``,
which can send notifications; FlowDash itself sends none.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import re
import secrets
import typing as t
from collections.abc import Callable, Iterable, Mapping

if t.TYPE_CHECKING:
    from panel_flowdash.asset_store import AssetModel, BaseAssetStore
    from panel_flowdash.auth import Identity

logger = logging.getLogger(__name__)

#: What a comment can be anchored to inside an asset.
ANCHOR_KINDS = ("node", "group", "answer")

#: The longest comment, in characters.
MAX_BODY = 5000

#: The most comments, replies included, one asset keeps; all of them are stored together.
MAX_COMMENTS = 1000

# ``@ana``, ``@ana.lee`` or ``@field-ops``, not the middle of ``ana@example.com``.
_MENTION = re.compile(r"(?<![\w@])@([A-Za-z0-9_][\w.\-]*[\w]|[A-Za-z0-9_])")


class CommentError(Exception):
    """A comment action was refused, with a message for the person who tried it."""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def check_anchor(anchor: t.Any) -> dict[str, str] | None:
    """Return *anchor* as ``{"kind": ..., "id": ...}`` (and its ``label``), or None for the asset.

    ``{"node": "sales"}`` is short for ``{"kind": "node", "id": "sales"}``.
    """
    if anchor is None:
        return None
    message = "A comment is anchored to a node, a group or an answer."
    if not isinstance(anchor, Mapping):
        raise CommentError(message)
    if "kind" in anchor and set(anchor) <= {"kind", "id", "label"}:
        kind, anchor_id, label = anchor["kind"], anchor.get("id"), anchor.get("label")
    elif len(anchor) == 1:
        ((kind, anchor_id),), label = anchor.items(), None
    else:
        raise CommentError(message)
    if kind not in ANCHOR_KINDS or not isinstance(anchor_id, str) or not anchor_id:
        raise CommentError(message)
    checked = {"kind": kind, "id": anchor_id}
    if isinstance(label, str) and label.strip():
        checked["label"] = label.strip()[:200]
    return checked


def anchor_key(anchor: Mapping[str, str] | None) -> str:
    """Return the key the counts use for *anchor*: ``"node:<id>"``, or ``""`` for the asset."""
    return f"{anchor['kind']}:{anchor['id']}" if anchor else ""


def parse_mentions(body: str) -> list[str]:
    """Return the names ``@``-mentioned in *body*, in order, each once."""
    seen: dict[str, None] = {}
    for name in _MENTION.findall(body):
        seen.setdefault(name)
    return list(seen)


@dataclasses.dataclass
class Comment:
    """One comment. A thread's first comment has no ``thread``; its replies name it."""

    id: str
    author: str
    body: str
    created: str
    thread: str | None = None
    anchor: dict[str, str] | None = None
    mentions: list[str] = dataclasses.field(default_factory=list)
    edited: str | None = None
    resolved_by: str | None = None
    resolved_at: str | None = None
    deleted: bool = False

    def to_dict(self) -> dict[str, t.Any]:
        return {k: v for k, v in dataclasses.asdict(self).items() if v not in (None, False, [])}

    @classmethod
    def from_dict(cls, data: Mapping[str, t.Any]) -> Comment | None:
        """Return the comment *data* holds, or None when it is malformed."""
        try:
            anchor = check_anchor(data.get("anchor"))
        except CommentError:
            return None
        values = {f.name: data.get(f.name) for f in dataclasses.fields(cls)}
        if not all(isinstance(values[k], str) and values[k] for k in ("id", "author", "created")):
            return None
        if not isinstance(values["body"], str):
            return None
        mentions = values["mentions"]
        return cls(
            id=values["id"],
            author=values["author"],
            body=values["body"],
            created=values["created"],
            thread=values["thread"] if isinstance(values["thread"], str) else None,
            anchor=anchor,
            mentions=[m for m in mentions if isinstance(m, str)]
            if isinstance(mentions, list)
            else [],
            edited=values["edited"] if isinstance(values["edited"], str) else None,
            resolved_by=values["resolved_by"] if isinstance(values["resolved_by"], str) else None,
            resolved_at=values["resolved_at"] if isinstance(values["resolved_at"], str) else None,
            deleted=values["deleted"] is True,
        )


@dataclasses.dataclass
class Thread:
    """A comment and its replies, oldest first."""

    root: Comment
    replies: list[Comment] = dataclasses.field(default_factory=list)

    @property
    def id(self) -> str:
        return self.root.id

    @property
    def anchor(self) -> dict[str, str] | None:
        return self.root.anchor

    @property
    def resolved(self) -> bool:
        return self.root.resolved_by is not None

    @property
    def comments(self) -> list[Comment]:
        return [self.root, *self.replies]

    @property
    def participants(self) -> list[str]:
        return list(dict.fromkeys(c.author for c in self.comments if not c.deleted))


def decode_comments(document: Mapping[str, t.Any] | None) -> list[Comment]:
    """Return the comments of a stored document, oldest first, skipping malformed ones."""
    raw = (document or {}).get("comments")
    if not isinstance(raw, list):
        return []
    comments = [c for c in (Comment.from_dict(d) for d in raw if isinstance(d, Mapping)) if c]
    return sorted(comments, key=lambda c: c.created)


def build_threads(comments: Iterable[Comment]) -> list[Thread]:
    """Group *comments* into threads, oldest thread first.

    A deleted comment without replies drops out; one with replies stays as a
    placeholder, so its replies keep their context.
    """
    threads: dict[str, Thread] = {}
    replies: list[Comment] = []
    for comment in comments:
        if comment.thread is None:
            threads[comment.id] = Thread(comment)
        else:
            replies.append(comment)
    for reply in replies:
        thread = threads.get(reply.thread)
        if thread is not None and not reply.deleted:
            thread.replies.append(reply)
    return [
        thread for thread in threads.values() if not (thread.root.deleted and not thread.replies)
    ]


def open_counts(threads: Iterable[Thread]) -> dict[str, int]:
    """Return the number of unresolved threads per anchor key, see :func:`anchor_key`."""
    counts: dict[str, int] = {}
    for thread in threads:
        if not thread.resolved:
            key = anchor_key(thread.anchor)
            counts[key] = counts.get(key, 0) + 1
    return counts


@dataclasses.dataclass(frozen=True)
class CommentAccess:
    """What a person may do with an asset's comments."""

    read: bool = False
    write: bool = False
    resolve: bool = False
    moderate: bool = False
    configure: bool = False
    viewers_comment: bool = False


@dataclasses.dataclass(frozen=True)
class Rights:
    """A person's rights on an asset, as the app's sharing rules give them."""

    view: bool = False
    edit: bool = False
    administer: bool = False


class Comments:
    """One person's comments on the assets of a store, with the checks, audit and hook applied.

    *rights* returns a :class:`Rights` for an asset model. *people* returns
    the known people with their groups, which resolves group mentions to the
    people they notify. *audit* is called like ``AuditTrail.record`` without
    the person, with the kind ``"comment"``. *hook* receives one event per
    change, see :meth:`_notify`, and *may_open* says whether a person may
    open an asset, which keeps those who may not out of its recipients.
    """

    def __init__(
        self,
        store: BaseAssetStore,
        identity: Identity,
        *,
        rights: Callable[[AssetModel], Rights],
        people: Callable[[], Mapping[str, Iterable[str]]] = dict,
        viewers_comment: bool = False,
        audit: Callable[..., t.Any] | None = None,
        hook: Callable[[dict[str, t.Any]], t.Any] | None = None,
        may_open: Callable[[AssetModel, str], bool] | None = None,
    ):
        self.store = store
        self.identity = identity
        self._rights = rights
        self._people = people
        self.viewers_comment = viewers_comment
        self._audit = audit
        self.hook = hook
        self._may_open = may_open

    @property
    def person(self) -> str:
        return self.identity.user

    @property
    def _read_only(self) -> bool:
        return getattr(self.store, "read_only", False) is True

    def _model(self, asset_id: str) -> AssetModel:
        model = self.store._load_any(asset_id)
        if model is None:
            raise CommentError("This asset no longer exists.")
        return model

    def _settings(self, document: Mapping[str, t.Any]) -> dict[str, t.Any]:
        settings = document.get("settings")
        return dict(settings) if isinstance(settings, Mapping) else {}

    def access(self, asset_id: str, document: Mapping[str, t.Any] | None = None) -> CommentAccess:
        """Return what this person may do with the comments of *asset_id*."""
        model = self.store._load_any(asset_id)
        if model is None:
            return CommentAccess()
        return self._access(
            model, self.store.load_comments(asset_id) if document is None else document
        )

    def _access(self, model: AssetModel, document: Mapping[str, t.Any]) -> CommentAccess:
        rights = self._rights(model)
        if not (rights.view or rights.edit or rights.administer):
            return CommentAccess()
        viewers = self._settings(document).get("viewers_comment", self.viewers_comment) is True
        if self._read_only:
            return CommentAccess(read=True, viewers_comment=viewers)
        write = rights.edit or rights.administer or viewers
        return CommentAccess(
            read=True,
            write=write,
            resolve=write,
            moderate=rights.administer,
            configure=rights.administer,
            viewers_comment=viewers,
        )

    def threads(self, asset_id: str) -> list[Thread]:
        """Return the threads on *asset_id*, oldest first."""
        access, threads = self.read(asset_id)
        if not access.read:
            raise CommentError("You may not read the comments on this asset.")
        return threads

    def read(self, asset_id: str) -> tuple[CommentAccess, list[Thread]]:
        """Return what this person may do with the comments of *asset_id*, and its threads.

        The threads are empty when the comments may not be read.
        """
        model = self.store._load_any(asset_id)
        if model is None:
            return CommentAccess(), []
        document = self.store.load_comments(asset_id)
        access = self._access(model, document)
        return access, build_threads(decode_comments(document)) if access.read else []

    def counts(self, asset_id: str) -> dict[str, int]:
        """Return the unresolved threads per anchor, or nothing when they may not be read."""
        try:
            return open_counts(self.threads(asset_id))
        except CommentError:
            return {}

    def add(
        self,
        asset_id: str,
        body: str,
        *,
        anchor: Mapping[str, str] | None = None,
        reply_to: str | None = None,
    ) -> Comment:
        """Post a comment on *asset_id*, or a reply in the thread of *reply_to*."""
        model = self._model(asset_id)
        body = self._check_body(body)
        anchor = check_anchor(anchor)
        comment = Comment(
            id=secrets.token_hex(6),
            author=self.person,
            body=body,
            created=_now(),
            anchor=anchor,
            mentions=parse_mentions(body),
        )
        thread: Thread | None = None

        def change(document):
            nonlocal thread
            if not self._access(model, document).write:
                raise CommentError("You may not comment on this asset.")
            comments = decode_comments(document)
            if len(comments) >= MAX_COMMENTS:
                raise CommentError(
                    f"This asset has {MAX_COMMENTS:,} comments, the most it can keep; "
                    "delete old ones to add more."
                )
            if reply_to is not None:
                root = self._find(comments, reply_to)
                if root.thread is not None:
                    root = self._find(comments, root.thread)
                if root.deleted:
                    raise CommentError("This thread was deleted.")
                comment.thread = root.id
                comment.anchor = root.anchor
                thread = Thread(root, [c for c in comments if c.thread == root.id])
            return self._with(document, [*comments, comment])

        self._update(asset_id, change)
        action = "reply" if comment.thread else "add"
        self._record(model, action, comment)
        recipients = set(self._mentioned_people(comment.mentions))
        if thread is not None:
            recipients |= set(thread.participants)
        else:
            recipients.add(model.owner)
        self._notify(model, action, comment, recipients)
        return comment

    def edit(self, asset_id: str, comment_id: str, body: str) -> Comment:
        """Change the text of one of this person's own comments."""
        model = self._model(asset_id)
        body = self._check_body(body)
        edited: Comment | None = None
        before: list[str] = []

        def change(document):
            nonlocal edited, before
            if not self._access(model, document).read:
                raise CommentError("You may not read the comments on this asset.")
            comments = decode_comments(document)
            comment = self._find(comments, comment_id)
            if comment.deleted or comment.author not in self.identity.user_names:
                raise CommentError("You can only edit your own comments.")
            before = comment.mentions
            comment.body, comment.edited = body, _now()
            comment.mentions = parse_mentions(body)
            edited = comment
            return self._with(document, comments)

        self._update(asset_id, change)
        assert edited is not None
        self._record(model, "edit", edited)
        added = [m for m in edited.mentions if m not in before]
        if added:
            self._notify(model, "edit", edited, set(self._mentioned_people(added)))
        return edited

    def delete(self, asset_id: str, comment_id: str) -> None:
        """Delete one of this person's comments, or any comment for an administrator."""
        model = self._model(asset_id)
        deleted: Comment | None = None

        def change(document):
            nonlocal deleted
            access = self._access(model, document)
            comments = decode_comments(document)
            comment = self._find(comments, comment_id)
            own = comment.author in self.identity.user_names
            if comment.deleted or not access.read or not (own or access.moderate):
                raise CommentError("You can only delete your own comments.")
            has_replies = comment.thread is None and any(
                c.thread == comment.id and not c.deleted for c in comments
            )
            if has_replies:
                comment.body, comment.mentions, comment.deleted = "", [], True
                kept = comments
            else:
                gone = {comment.id}
                root = next((c for c in comments if c.id == comment.thread), None)
                if (
                    root is not None
                    and root.deleted
                    and not any(
                        c.thread == root.id and not c.deleted and c.id != comment.id
                        for c in comments
                    )
                ):
                    gone.add(root.id)
                kept = [c for c in comments if c.id not in gone and c.thread not in gone]
            deleted = comment
            return self._with(document, kept)

        self._update(asset_id, change)
        assert deleted is not None
        self._record(model, "delete", deleted)

    def resolve(self, asset_id: str, thread_id: str, resolved: bool = True) -> Comment:
        """Resolve the thread of *thread_id*, or reopen it with ``resolved=False``."""
        model = self._model(asset_id)
        root: Comment | None = None

        def change(document):
            nonlocal root
            if not self._access(model, document).resolve:
                raise CommentError("You may not resolve comments on this asset.")
            comments = decode_comments(document)
            root = self._find(comments, thread_id)
            if root.thread is not None:
                root = self._find(comments, root.thread)
            if resolved:
                root.resolved_by, root.resolved_at = self.person, _now()
            else:
                root.resolved_by = root.resolved_at = None
            return self._with(document, comments)

        self._update(asset_id, change)
        assert root is not None
        action = "resolve" if resolved else "reopen"
        self._record(model, action, root)
        self._notify(model, action, root, {root.author})
        return root

    def set_viewers_comment(self, asset_id: str, allowed: bool) -> None:
        """Let people who may only view *asset_id* comment on it, or stop them."""
        model = self._model(asset_id)

        def change(document):
            if not self._access(model, document).configure:
                raise CommentError("Only the asset's administrators can change who may comment.")
            settings = self._settings(document)
            settings["viewers_comment"] = bool(allowed)
            return {**document, "settings": settings}

        self._update(asset_id, change)
        if self._audit is not None:
            self._audit(
                "comment", asset=_asset(model), action="viewers_comment", allowed=bool(allowed)
            )

    # ------------------------------------------------------------------

    @staticmethod
    def _check_body(body: t.Any) -> str:
        if not isinstance(body, str) or not body.strip():
            raise CommentError("A comment cannot be empty.")
        body = body.strip()
        if len(body) > MAX_BODY:
            raise CommentError(f"A comment is at most {MAX_BODY} characters.")
        return body

    @staticmethod
    def _find(comments: list[Comment], comment_id: str) -> Comment:
        comment = next((c for c in comments if c.id == comment_id), None)
        if comment is None:
            raise CommentError("This comment no longer exists.")
        return comment

    @staticmethod
    def _with(document: Mapping[str, t.Any], comments: list[Comment]) -> dict[str, t.Any]:
        return {**document, "comments": [c.to_dict() for c in comments]}

    def _update(self, asset_id: str, change: Callable[[dict], dict]) -> dict:
        if self._read_only:
            raise CommentError("This store is read-only, so its comments cannot change.")
        document = self.store.update_comments(asset_id, change)
        if document is None:
            raise CommentError("This asset no longer exists.")
        return document

    def _mentioned_people(self, mentions: Iterable[str]) -> list[str]:
        """Return the people *mentions* name: a person, or every member of a group."""
        people = {name: frozenset(groups) for name, groups in self._people().items()}
        found: dict[str, None] = {}
        for name in mentions:
            members = [p for p, groups in people.items() if name in groups]
            if name not in people and members:
                found.update(dict.fromkeys(members))
            else:
                found.setdefault(name)
        return list(found)

    def _record(self, model: AssetModel, action: str, comment: Comment) -> None:
        if self._audit is None:
            return
        self._audit(
            "comment",
            asset=_asset(model),
            action=action,
            comment=comment.id,
            thread=comment.thread or comment.id,
            anchor=anchor_key(comment.anchor) or None,
            mentions=comment.mentions or None,
        )

    def _notify(
        self, model: AssetModel, action: str, comment: Comment, recipients: Iterable[str]
    ) -> None:
        """Pass the change to the hook.

        The event has the ``action`` (``"add"``, ``"reply"``, ``"edit"``,
        ``"resolve"`` or ``"reopen"``), the ``asset`` (its ``id``,
        ``title`` and ``kind``), the ``comment`` as a dict, the ``person``
        who acted, the ``mentions`` and the ``recipients``: the people to
        tell. They are those mentioned (with the members of mentioned
        groups), the thread's participants for a reply, the asset's owner
        for a new thread and the thread's author when it is resolved or
        reopened, without the person who acted and anyone *may_open* says
        may not open the asset.
        """
        if self.hook is None:
            return
        event = {
            "action": action,
            "asset": _asset(model),
            "comment": comment.to_dict(),
            "person": self.person,
            "mentions": list(comment.mentions),
            "recipients": sorted(
                name
                for name in set(recipients) - set(self.identity.user_names)
                if self._may_open is None or self._may_open(model, name)
            ),
        }
        try:
            self.hook(event)
        except Exception:
            logger.exception("The comment hook failed")


def _asset(model: AssetModel) -> dict[str, t.Any]:
    return {"id": model.asset_id, "title": model.title, "kind": model.kind}


__all__ = [
    "ANCHOR_KINDS",
    "MAX_BODY",
    "MAX_COMMENTS",
    "Comment",
    "CommentAccess",
    "CommentError",
    "Comments",
    "Rights",
    "Thread",
    "anchor_key",
    "build_threads",
    "check_anchor",
    "decode_comments",
    "open_counts",
    "parse_mentions",
]
