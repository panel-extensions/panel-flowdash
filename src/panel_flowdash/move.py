"""Move to… and Copy to…: send a selection of nodes from the open asset to another one.

:func:`panel_flowdash.graph_ops.move_nodes` and
:func:`~panel_flowdash.graph_ops.copy_into` change two models; this module
does the rest of the operation against a store: it finds the dashboards and
reports a person may send nodes to, describes what will happen before
anything changes, saves the target (creating it for **New dashboard** or
**New report**) with a version in its edit history, moves the comments
anchored to moved nodes, and lets the source's undo take the nodes back
out of the target.

The source's change is made by the editor that shows it, as one edit, see
:meth:`panel_flowdash.FlowDash.move_to`.
"""

from __future__ import annotations

import copy
import dataclasses
import typing as t
from collections.abc import Collection, Iterable

from panel_flowdash.asset_store import DASHBOARD_KIND, REPORT_KIND, AssetModel, AssetStoreError
from panel_flowdash.graph_ops import (
    DEFAULT_DOWNSTREAM,
    DOWNSTREAM_CHOICES,
    DOWNSTREAM_COPY,
    DOWNSTREAM_DISCONNECT,
    DOWNSTREAM_INCLUDE,
    MovePlan,
    MoveResult,
    copy_into,
    move_nodes,
    plan_copy,
    plan_move,
)
from panel_flowdash.ui.text import escape_markdown

if t.TYPE_CHECKING:
    from panel_flowdash.editor import FlowDash

MOVE, COPY = "move", "copy"
MODES = (MOVE, COPY)

TARGET_KINDS = (DASHBOARD_KIND, REPORT_KIND)
KIND_NAMES = {DASHBOARD_KIND: "dashboard", REPORT_KIND: "report"}

DOWNSTREAM_LABELS = {
    DOWNSTREAM_COPY: "Keep a copy here",
    DOWNSTREAM_INCLUDE: "Move them too",
    DOWNSTREAM_DISCONNECT: "Disconnect them",
}

#: The ``op`` of the edit a move or copy records in both assets' history.
MOVE_OP = "move_nodes"


@dataclasses.dataclass(frozen=True)
class Target:
    """Where nodes go: an existing asset by id, or a new one of *kind* titled *title*."""

    asset_id: str | None = None
    kind: str = DASHBOARD_KIND
    title: str = ""

    @property
    def new(self) -> bool:
        return self.asset_id is None


@dataclasses.dataclass
class Transfer:
    """What :func:`transfer` did: the source and target as saved, and what moved."""

    source: AssetModel
    target: AssetModel
    result: MoveResult
    label: str
    target_before: AssetModel | None
    comments: list[str]
    # Each moved thread's root id, with its anchor node id in the source and in the target.
    threads: dict[str, tuple[str, str]] = dataclasses.field(default_factory=dict)
    target_label: str = ""
    # The target as undo left it, for redo to check nobody changed it since.
    taken_back: AssetModel | None = None


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _names(editor: FlowDash | None, ids: Iterable[str]) -> list[str]:
    if editor is None:
        return list(ids)
    return [editor.node_name(iid) or iid for iid in ids]


def _quoted(names: list[str]) -> str:
    quoted = [f"*{escape_markdown(name)}*" for name in names]
    if len(quoted) <= 2:
        return " and ".join(quoted)
    return ", ".join(quoted[:-1]) + f" and {quoted[-1]}"


def plan(
    source: AssetModel,
    node_ids: Iterable[str],
    mode: str = MOVE,
    downstream: str = DEFAULT_DOWNSTREAM,
) -> MovePlan:
    """Return the :class:`~panel_flowdash.graph_ops.MovePlan` of moving or copying *node_ids*."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}.")
    if mode == COPY:
        return plan_copy(source, node_ids)
    return plan_move(source, node_ids, downstream=downstream)


def describe(
    source: AssetModel,
    step: MovePlan,
    target_title: str,
    *,
    target: AssetModel | None = None,
    editor: FlowDash | None = None,
) -> list[str]:
    """Return the sentences that preview *step*, e.g. ``"4 nodes move to *Merchant compromise*."``.

    *target* is the existing asset the nodes go to, None for a new one.
    Titles and node names are escaped, so the sentences are safe to show in
    a Markdown pane.
    """
    title = escape_markdown(target_title or "the new asset")
    source_title = escape_markdown(source.title)
    lines = []
    if step.mode == COPY:
        n = len(step.selected)
        upstream = len(step.copied) - n
        lines.append(
            f"{_count(n, 'node')} {'is' if n == 1 else 'are'} copied to *{title}*"
            + (f", with the {_count(upstream, 'upstream node')} needed" if upstream else "")
            + f". *{source_title}* stays as it is."
        )
    else:
        verb = "moves" if len(step.moved) == 1 else "move"
        lines.append(f"{_count(len(step.moved), 'node')} {verb} to *{title}*.")
        if step.copied:
            users = _names(editor, step.readers or _users_of(source, step))
            because = (
                f" because {_quoted(users[:3])} still {'uses' if len(users) == 1 else 'use'} "
                f"{'it' if len(step.copied) == 1 else 'them'}"
                if users
                else ""
            )
            lines.append(
                f"{_count(len(step.copied), 'upstream node')} "
                f"{'is' if len(step.copied) == 1 else 'are'} copied{because}."
            )
        if step.readers:
            readers = _quoted(_names(editor, step.readers[:3]))
            if step.downstream == DOWNSTREAM_COPY and step.kept:
                lines.append(f"{readers} keep reading from a copy left here.")
            elif step.downstream == DOWNSTREAM_INCLUDE:
                lines.append(f"{readers} {'moves' if len(step.included) == 1 else 'move'} too.")
            elif step.downstream == DOWNSTREAM_DISCONNECT:
                lines.append(f"{readers} will be disconnected and show nothing.")
    shown = set(step.shown)
    filters = [
        entry.get("label") or entry.get("column")
        for entry in source.filters
        if any(iid not in set(entry.get("exclude", ())) for iid in shown)
    ]
    if filters:
        verb = "moves" if step.mode == MOVE else "is copied"
        plural = "move" if step.mode == MOVE else "are copied"
        names = _quoted([str(name) for name in filters])
        lines.append(
            f"The {names} filter{'s' if len(filters) > 1 else ''} "
            f"{verb if len(filters) == 1 else plural} with them."
        )
    if (
        target is not None
        and target.permission != source.permission
        and not target.permission.is_empty()
    ):
        lines.append(
            f"Everyone who can open *{escape_markdown(target.title)}* will see these outputs."
        )
    return lines


def _users_of(source: AssetModel, step: MovePlan) -> list[str]:
    """Return the nodes left behind that read from the upstream *step* copies."""
    going = set(step.moved)
    copied = set(step.copied)
    return list(
        dict.fromkeys(
            edge.target
            for edge in source.all_edges()
            if edge.source in copied and edge.target not in going and edge.target not in copied
        )
    )


def target_kinds(editor: FlowDash) -> list[str]:
    """Return the kinds of asset nodes can go to in *editor*: those of :data:`TARGET_KINDS` it offers."""
    return [kind for kind in TARGET_KINDS if kind in editor.asset_kinds]


def targets(editor: FlowDash, kinds: Collection[str] | None = None) -> list[AssetModel]:
    """Return the dashboards and reports the person may send nodes to, by title.

    These are their own and those shared with them to edit, never the open
    asset, of *kinds* (by default :func:`target_kinds`).
    """
    store = editor.store
    if store is None:
        return []
    kinds = target_kinds(editor) if kinds is None else kinds
    current = editor.dashboard.asset_id if editor.dashboard is not None else None
    found = []
    for kind in kinds:
        for model in store.all_assets(kind):
            if model.asset_id == current or not _may_edit(editor, model):
                continue
            found.append(model)
    return sorted(found, key=lambda m: (m.title.casefold(), m.asset_id))


def _may_edit(editor: FlowDash, model: AssetModel) -> bool:
    if editor.authorize_dashboard is not None:
        # The app's check covers owners, user and group grants, deny rules and admins.
        return editor._dashboard_authorized(model, "view") and editor._dashboard_authorized(
            model, "edit"
        )
    user = editor.user
    return model.owner == user or user in model.permission.allow_edit_users


def _scratch(editor: FlowDash) -> FlowDash:
    """Build an editor that saves the target through the store with its edit history."""
    from panel_flowdash.editor import copy_context

    return type(editor)(
        components=editor._registry,
        include_builtin_components=False,
        authorize_component=editor.authorize_component,
        authorize_dashboard=editor.authorize_dashboard,
        import_unknown_components=editor.import_unknown_components,
        settings_class=editor.settings_class,
        notifications=False,
        user=editor.user,
        context=copy_context(editor.context),
        store=editor.store,
        history=True,
        history_limit=editor.history_limit,
    )


def save_target(editor: FlowDash, model: AssetModel, label: str) -> AssetModel:
    """Save *model* over its stored version as one edit labelled *label* in its history."""
    scratch = _scratch(editor)
    try:
        stored = editor.store.get_asset(model.asset_id)
        if stored is not None:
            scratch.load_model(stored)
        with scratch._quiet_history():
            scratch.load_model(model)
        scratch._record_edit(label, op=MOVE_OP)
        return scratch.save()
    finally:
        scratch.dispose()


def _shift_comments(
    store, from_id: str, to_id: str, anchors: dict[str, str] | None, roots: Collection[str]
) -> list[str]:
    """Copy the threads rooted at *roots* from one asset to the other, then drop them from the first.

    *anchors* maps a root id to the node id its thread is anchored to
    afterwards. The copy is written before anything is removed, so a failure
    leaves the threads in at least one of the assets. Returns the root ids moved.
    """
    wanted = set(roots)
    if not wanted:
        return []
    document = store.load_comments(from_id) or {}
    taken = [
        copy.deepcopy(c)
        for c in document.get("comments") or []
        if c.get("id") in wanted or c.get("thread") in wanted
    ]
    if not taken:
        return []
    for comment in taken:
        anchor = comment.get("anchor")
        if anchors and comment.get("id") in anchors and anchor:
            comment["anchor"] = {**anchor, "id": anchors[comment["id"]]}
    ids = {c["id"] for c in taken}

    def give(doc: dict) -> dict:
        existing = list(doc.get("comments") or [])
        have = {c.get("id") for c in existing}
        return {**doc, "comments": existing + [c for c in taken if c["id"] not in have]}

    def drop(doc: dict) -> dict:
        return {
            **doc,
            "comments": [c for c in doc.get("comments") or [] if c.get("id") not in ids],
        }

    if store.update_comments(to_id, give) is None:
        return []
    store.update_comments(from_id, drop)
    return [c["id"] for c in taken if not c.get("thread")]


def _anchored_roots(store, asset_id: str, nodes: Collection[str]) -> dict[str, str]:
    """Return root comment id to anchor node id for the threads anchored to *nodes*."""
    document = store.load_comments(asset_id) or {}
    return {
        c["id"]: c["anchor"]["id"]
        for c in document.get("comments") or []
        if not c.get("thread")
        and (c.get("anchor") or {}).get("kind") == "node"
        and c["anchor"].get("id") in nodes
    }


def _comment_roots(store, asset_id: str) -> set[str]:
    document = store.load_comments(asset_id) or {}
    return {c["id"] for c in document.get("comments") or [] if not c.get("thread")}


def transfer(
    editor: FlowDash,
    source: AssetModel,
    node_ids: Iterable[str],
    target: Target,
    *,
    mode: str = MOVE,
    downstream: str = DEFAULT_DOWNSTREAM,
) -> Transfer:
    """Move or copy *node_ids* from *source* to *target* and save the target.

    *source* is changed in place but not saved: the editor showing it loads
    and saves it as one edit. The target is created first when it is new.

    Raises
    ------
    PermissionError
        If the person may not edit the target.
    KeyError
        If the target does not exist.
    ValueError
        If nothing to move is in *source*, or *mode* or *downstream* is unknown.
    """
    store = editor.store
    if store is None:
        raise ValueError("Moving nodes to another asset needs a store.")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}.")
    if downstream not in DOWNSTREAM_CHOICES:
        raise ValueError(f"downstream must be one of {', '.join(DOWNSTREAM_CHOICES)}.")
    plan(source, node_ids, mode, downstream)
    kinds = target_kinds(editor)
    before: AssetModel | None = None
    if target.new:
        if target.kind not in kinds:
            names = " or ".join(f"a {KIND_NAMES[kind]}" for kind in kinds) or "nothing"
            raise ValueError(f"A new asset here is {names}, not {target.kind!r}.")
        title = target.title.strip() or f"Untitled {KIND_NAMES[target.kind]}"
        kinded = {} if target.kind == DASHBOARD_KIND else {"kind": target.kind}
        model = store.create_asset(editor.user, title, **kinded)
        if target.kind == REPORT_KIND and model.report is None:
            model.report = {"blocks": []}
    else:
        model = store.get_asset(target.asset_id)
        if model is None:
            raise KeyError(f"No dashboard or report {target.asset_id!r}.")
        if model.asset_id == source.asset_id:
            raise ValueError("Nodes can only be moved or copied to another asset.")
        if model.kind not in kinds:
            raise ValueError(f"Nodes cannot be moved or copied to {model.title}.")
        if not _may_edit(editor, model):
            raise PermissionError(f"You may not edit {model.title}.")
        before = copy.deepcopy(model)
    resolve = editor._resolve_component_id
    try:
        if mode == MOVE:
            result = move_nodes(
                source, node_ids, model, downstream=downstream, resolve_component=resolve
            )
        else:
            result = copy_into(source, node_ids, model, resolve_component=resolve)
        n = len(result.plan.moved if mode == MOVE else result.plan.selected)
        nodes = _count(n, "node")
        verb = "Moved" if mode == MOVE else "Copied"
        target_label = f"{verb} {nodes} from {source.title}"
        saved = save_target(editor, model, target_label)
    except Exception:
        # Leave no empty dashboard or report behind for a move that did not happen.
        if target.new:
            store.delete_asset(model.user_id, model.asset_id)
        raise
    comments: list[str] = []
    threads: dict[str, tuple[str, str]] = {}
    if mode == MOVE and source.asset_id and result.plan.moved:
        found = _anchored_roots(store, source.asset_id, set(result.plan.moved))
        threads = {root: (node, result.id_map.get(node, node)) for root, node in found.items()}
        comments = _shift_comments(
            store,
            source.asset_id,
            saved.asset_id,
            {root: after for root, (_, after) in threads.items()},
            threads,
        )
    label = f"{verb} {nodes} to {saved.title}"
    return Transfer(
        source=source,
        target=saved,
        result=result,
        label=label,
        target_before=before,
        comments=comments,
        threads=threads,
        target_label=target_label,
    )


def can_take_back(editor: FlowDash, done: Transfer) -> bool:
    """Whether :func:`take_back` would take *done* out of its target now.

    False when the target was edited since, can no longer be edited, is a
    created target someone else now owns, or is a created target that has
    discussions of its own by now.
    """
    store = editor.store
    current = store.get_asset(done.target.asset_id) if store is not None else None
    if current is None or current.revision != done.target.revision:
        return False
    if not _may_edit(editor, current):
        return False
    if done.target_before is None:
        if current.owner != done.target.owner:
            return False
        # Comments do not change the revision, so look for threads the move did not bring.
        if _comment_roots(store, current.asset_id) - set(done.threads):
            return False
    return True


def take_back(editor: FlowDash, done: Transfer) -> bool:
    """Undo *done* in its target, if the target has not been edited since; return whether it was.

    A target created by the move is deleted; an existing one gets its
    version from before the move back, as a new version of its history, and
    the moved comments go back to the source. Nothing happens when the
    person may no longer edit the target, no longer owns a target the move
    created, or the target has discussions of its own since, or the store
    refuses.
    """
    if not can_take_back(editor, done):
        return False
    store = editor.store
    current = store.get_asset(done.target.asset_id)
    back = {root: before for root, (before, _) in done.threads.items()}
    source_id = done.source.asset_id
    created = done.target_before is None
    if created:
        if source_id:
            _shift_comments(store, current.asset_id, source_id, back, back)
        if not store.delete_asset(current.user_id, current.asset_id):
            if source_id:
                _shift_comments(store, source_id, current.asset_id, None, back)
            return False
        done.taken_back = None
        return True
    restored = copy.deepcopy(done.target_before)
    restored.revision = current.revision
    try:
        done.taken_back = save_target(editor, restored, f"Undid: {done.target_label}")
    except (AssetStoreError, RuntimeError, PermissionError, ValueError):
        return False
    if source_id:
        _shift_comments(store, current.asset_id, source_id, back, back)
    return True


def give_again(editor: FlowDash, done: Transfer) -> bool:
    """Redo *done* in its target after :func:`take_back`, if nobody changed the target since."""
    store = editor.store
    if store is None:
        return False
    current = store.get_asset(done.target.asset_id)
    model = copy.deepcopy(done.target)
    if done.target_before is None:
        if current is not None:
            return False
        model.revision = None
        store.save_asset(model)
        saved = store.get_asset(model.asset_id)
    else:
        if current is None or done.taken_back is None:
            return False
        if current.revision != done.taken_back.revision or not _may_edit(editor, current):
            return False
        model.revision = current.revision
        try:
            saved = save_target(editor, model, done.target_label)
        except (AssetStoreError, RuntimeError, PermissionError, ValueError):
            return False
    if done.threads and done.source.asset_id:
        forward = {root: after for root, (_, after) in done.threads.items()}
        _shift_comments(store, done.source.asset_id, saved.asset_id, forward, forward)
    done.target = saved
    done.taken_back = None
    return True


__all__ = [
    "COPY",
    "DOWNSTREAM_LABELS",
    "MODES",
    "MOVE",
    "MOVE_OP",
    "Target",
    "Transfer",
    "can_take_back",
    "describe",
    "give_again",
    "plan",
    "take_back",
    "target_kinds",
    "targets",
    "transfer",
]
