"""Explore's own editor: answers are built in a hidden editor beside the dashboard, never on it.

Each session keeps an :class:`Exploration` per open dashboard: a FlowDash
editor nobody sees and nothing saves, built like
``DashboardOps._scratch_editor``. It holds a **mirror** of every dashboard
node: the node's name, component and config, so tools reading the
exploration see the dashboard's nodes, but no component behind it. Each of a
mirror's outputs follows the dashboard node's output one way, so an answer
built on a mirror follows the dashboard's data, widgets and filters. When the
dashboard node is removed or replaced, its mirror keeps its last values and
stops following, and follows again if the node comes back, e.g. on Undo.

The Explore view's agent works through :class:`ExplorationOps`, which reads
the dashboard through the mirrors, adds and wires nodes of its own, and
cannot change mirrors, add data sources the host does not offer as they are,
or lay out, save or share anything. :meth:`ExplorationOps.add_to_dashboard`
copies an answer onto the dashboard. In a chat, a dashboard of kind
``"chat"``, :meth:`ExplorationOps.add_to_other` copies one onto another
dashboard instead, and :meth:`ExplorationOps.make_dashboard` makes a new
dashboard from several.

A chat's answers are stored on the chat itself, as the nodes and turns of its
own graph, which only its exploration loads: the chat has no other nodes to
mirror. :meth:`ExplorationOps.save_chat` stores them as each request ends,
and opening the chat again rebuilds them, so their queries run again.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import re
import typing as t
import uuid
import weakref
from dataclasses import dataclass, field

import panel as pn
import param

from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.auth import can_edit
from panel_flowdash.config_check import CheckResult
from panel_flowdash.graph_ops import RenamedNode, RenameError, copy_nodes
from panel_flowdash.home import ADD_TARGET_SETTING, MADE_SETTING, note_on_chat
from panel_flowdash.turns import agent_edits
from panel_flowdash.ui import tile_layout

from .ops import DashboardOps, NothingChanged, OperationError
from .yaml_format import node_names

if t.TYPE_CHECKING:
    from panel_flowdash.asset_store import AssetItem, AssetModel
    from panel_flowdash.auth import Identity
    from panel_flowdash.editor import FlowDash

    from .tools import AgentEditLock

logger = logging.getLogger(__name__)

#: A mirror that follows its dashboard node.
LIVE = "live"
#: A mirror whose dashboard node was removed; it keeps the last values it saw.
REMOVED = "removed"
#: A mirror whose dashboard node now uses another component; it keeps the last values it saw.
REPLACED = "replaced"

#: What the Add to dashboard edits wait as, for a request waiting on them.
ADD_LABEL = "an answer being added from Explore"

#: How many of the person's recent dashboards, and of their recent reports, a chat offers to add an answer to.
RECENT_TARGETS = 5

#: The kinds of asset an answer can be added to.
TARGET_KINDS = (DASHBOARD_KIND, REPORT_KIND)

#: The chat setting recording which dashboard each answer was last added to, by run and node.
ADDED_SETTING = "added_answers"


def config_hash(component: str, config: t.Any) -> str:
    """Return a short hash of a node's component and config, to tell when either changed."""
    from .tools import _dumps

    return hashlib.sha1(_dumps([component, config]).encode()).hexdigest()[:16]


@dataclass
class Mirror:
    """A dashboard node as the exploration sees it.

    *node* is the mirror's id in the exploration, usually the dashboard
    node's own; *source* is the dashboard node's id.
    """

    node: str
    source: str
    component: str
    config_hash: str
    status: str = LIVE
    #: The dashboard node's state the mirror's outputs follow.
    state: t.Any = field(default=None, repr=False)
    release: t.Callable[[], None] | None = field(default=None, repr=False)

    def unbind(self):
        release, self.release = self.release, None
        self.state = None
        if release is not None:
            release()


@dataclass
class Answer:
    """An answer of an Explore run, as its card shows it, kept after its nodes are gone."""

    run: str
    node: str
    title: str
    component: str
    question: str | None = None
    #: The dashboard node the answer was added as, if it was.
    added: str | None = None
    #: Whether the dashboard showed the answer already when it was added.
    already: bool = False
    #: The other dashboard or report a chat's answer was last added to, by id, its title and kind.
    added_to: str | None = None
    added_to_title: str | None = None
    added_to_kind: str = DASHBOARD_KIND


class _ExplorationEditor:
    """Mixed into the exploration's editor class: a mirror is never instantiated, only bound."""

    _exploration: t.Any = None
    _loads_chat_graph = True

    def _instantiate_for_node(self, entry, node_state, config_state=None, *, defer=None):
        exploration = self._exploration() if self._exploration is not None else None
        if exploration is None or node_state.name not in exploration.mirrors:
            return super()._instantiate_for_node(entry, node_state, config_state, defer=defer)
        exploration._bind(node_state.name, node_state)
        return pn.Spacer(height=0)


_EDITOR_CLASSES: dict[type, type] = {}


def _editor_class(base: type) -> type:
    cls = _EDITOR_CLASSES.get(base)
    if cls is None:
        cls = _EDITOR_CLASSES.setdefault(
            base, type(f"Exploration{base.__name__}", (_ExplorationEditor, base), {})
        )
    return cls


class Exploration:
    """The hidden editor of one session's Explore runs on one dashboard, with its mirrors."""

    def __init__(self, dashboard: DashboardOps):
        self.dashboard = dashboard
        source = dashboard.editor
        current = source.dashboard
        self.asset_id = current.asset_id if current is not None else None
        self.mirrors: dict[str, Mirror] = {}
        #: The config hashes of the mirrors as each run ended, by run.
        self.seen: dict[str, dict[str, str]] = {}
        #: Whether this is a chat's exploration, whose nodes are the chat's stored answers.
        self.chat = current is not None and current.kind == CHAT_KIND
        editor = dashboard._scratch_editor(_editor_class(type(source)))
        editor._exploration = weakref.ref(self)
        self.editor = editor
        #: The runs of the chat's stored answers this exploration loaded, and
        #: the runs it ended itself; :meth:`ExplorationOps.save_chat` stores only theirs.
        self.stored_runs: set[str] = set()
        self.own_runs: set[str] = set()
        #: False when the chat's stored answers could not be loaded, so they are never overwritten.
        self.restored = True
        self.protected_count = 0
        try:
            stored = self._stored_chat() if self.chat else None
            if stored is not None:
                model = stored
                # The agent's scratch editor and its tools see only public turns.
                self.protected_count = len(stored.protected_turns())
                if self.protected_count:
                    model.turns = [turn for turn in stored.turns if turn.protected is None]
                self.stored_runs = {turn.run for turn in stored.turns if turn.run}
            else:
                model = source.to_model()
                model.turns = []
                for item in model.nodes():
                    item.origin = None
                    self.mirrors[item.instance_id] = Mirror(
                        item.instance_id,
                        item.instance_id,
                        item.component_id,
                        config_hash(item.component_id, item.config),
                    )
            editor.load_model(model)
        except Exception:
            if not self.chat:
                raise
            self.restored = False
            logger.exception("Could not rebuild the answers of chat %s", self.asset_id)
        for instance_id, item in self._items().items():
            if "placeholder" in item:
                self.mirrors.pop(instance_id, None)

    def _stored_chat(self) -> AssetModel | None:
        """Return the chat as stored, while this session may view it."""
        editor = self.dashboard.editor
        store = editor.store
        stored = store._load_any(self.asset_id) if store is not None else None
        if stored is None or not editor._dashboard_authorized(stored, "view"):
            return None
        return stored

    def known_runs(self) -> set[str]:
        """Return the runs whose answers this exploration holds or held, stored or its own."""
        return self.stored_runs | self.own_runs | set(self.runs())

    # ------------------------------------------------------------------
    # Mirrors
    # ------------------------------------------------------------------

    def _items(self, editor: FlowDash | None = None) -> dict[str, dict]:
        return {i["instance_id"]: i for i in (editor or self.editor)._tile_items}

    def _bind(self, instance_id: str, target: param.Parameterized | None = None):
        """Make the mirror's outputs follow the dashboard node's, one way."""
        mirror = self.mirrors[instance_id]
        mirror.unbind()
        source = self.dashboard.editor.graph.get_state(mirror.source)
        target = target or self.editor.graph.get_state(instance_id)
        spec = self.editor._component_specs.get(mirror.component)
        if source is None or target is None or spec is None:
            return
        inputs = {p.name for p in spec.inputs}
        ports = [
            p.name
            for p in spec.outputs
            if p.name not in inputs and p.name in source.param and p.name in target.param
        ]
        if not ports:
            mirror.state = source
            return
        target.param.update({port: getattr(source, port) for port in ports})

        def forward(*events):
            for event in events:
                if event.type == "triggered":
                    # Changed in place: the value is the same object, so only a trigger tells.
                    with param.parameterized.discard_events(target):
                        setattr(target, event.name, event.new)
                    target.param.trigger(event.name)
                else:
                    setattr(target, event.name, event.new)

        watcher = source.param.watch(forward, ports)
        released = []

        def release():
            if not released:
                released.append(True)
                source.param.unwatch(watcher)

        mirror.state, mirror.release = source, release
        # Released too when the exploration's editor drops the node or is disposed.
        self.editor._component_wiring.setdefault(instance_id, []).append(release)

    def is_mirror(self, instance_id: str) -> bool:
        return instance_id in self.mirrors

    def _same_component(self, item: dict, mirror: Mirror) -> bool:
        resolve = self.dashboard.editor._resolve_component_id
        return resolve(item["component_id"]) == resolve(mirror.component)

    def sync(self):
        """Bring the mirrors up to date with the dashboard: new nodes, edges, configs, removals.

        A mirror whose dashboard node was removed or replaced stops following
        it and keeps its last values; it follows again once the node is back
        with its component, e.g. after an Undo. A dashboard node whose id an
        exploration node or a frozen mirror holds is mirrored under another
        name, ``dashboard_<id>``.
        """
        source = self.dashboard.editor
        current = source.dashboard
        if current is None or current.asset_id != self.asset_id:
            return
        editor = self.editor
        theirs = self._items(source)
        ours = self._items()
        mirrors = list(self.mirrors.values())
        for mirror in mirrors:
            if mirror.status != LIVE:
                continue
            item = theirs.get(mirror.source)
            if item is None or "placeholder" in item:
                mirror.status = REMOVED
                mirror.unbind()
            elif not self._same_component(item, mirror):
                mirror.status = REPLACED
                mirror.unbind()
        followed = {m.source for m in mirrors if m.status == LIVE}
        for mirror in mirrors:
            item = theirs.get(mirror.source)
            if mirror.status == LIVE or mirror.source in followed or item is None:
                continue
            if "placeholder" not in item and self._same_component(item, mirror):
                mirror.status = LIVE
                followed.add(mirror.source)
        for mirror in self.mirrors.values():
            if mirror.status != LIVE:
                continue
            item = theirs[mirror.source]
            digest = config_hash(item["component_id"], item.get("config") or {})
            if digest != mirror.config_hash:
                ours[mirror.node]["config"] = copy.deepcopy(item.get("config") or {})
                mirror.config_hash = digest
            if ours[mirror.node].get("description", "") != item.get("description", ""):
                ours[mirror.node]["description"] = item.get("description", "")
            if source.graph.get_state(mirror.source) is not mirror.state:
                self._bind(mirror.node)
        taken = set(ours) | set(self.mirrors)
        for instance_id, item in theirs.items():
            if instance_id in followed or "placeholder" in item:
                continue
            component = item["component_id"]
            if component not in editor._component_specs:
                continue
            node = instance_id
            if node in taken:
                node = _free_name(f"dashboard_{instance_id}", taken)
            taken.add(node)
            self.mirrors[node] = Mirror(
                node, instance_id, component, config_hash(component, item.get("config") or {})
            )
            try:
                editor._place(
                    component,
                    node,
                    copy.deepcopy(item.get("config") or {}),
                    description=item.get("description", ""),
                    output_schema=item.get("output_schema"),
                    uid=item.get("uid"),
                )
            except Exception:
                logger.exception("Could not mirror the dashboard node %s", instance_id)
                self.mirrors.pop(node)
        nodes = {m.source: m.node for m in self.mirrors.values() if m.status == LIVE}
        live = set(nodes.values())
        wanted = {}
        for edge in source.graph.edges:
            if edge["source"] in nodes and edge["target"] in nodes:
                mapped = {**edge, "source": nodes[edge["source"]], "target": nodes[edge["target"]]}
                wanted[_edge_key(mapped)] = mapped
        have = {_edge_key(e) for e in editor.graph.edges if e["target"] in live}
        for key in have - set(wanted):
            editor.disconnect(*key[:4])
        for key in sorted(set(wanted) - have):
            editor.connect(*key[:4], wanted[key].get("transform") or None)
        for asset_id, node in nodes.items():
            literals = source.graph.literals(asset_id)
            if literals != editor.graph.literals(node):
                editor._set_inputs(node, literals)

    def dispose(self):
        for mirror in self.mirrors.values():
            mirror.unbind()
        self.editor.dispose()

    # ------------------------------------------------------------------
    # Runs and their answers
    # ------------------------------------------------------------------

    def made_by(self, run: str) -> list[str]:
        """Return the nodes run *run* made, in the order they were placed."""
        turns = {turn.id for turn in self.editor.turns if turn.run == run}
        return [
            iid
            for iid in self._items()
            if iid not in self.mirrors and self.editor.node_origin(iid) in turns
        ]

    def run_of(self, instance_id: str) -> str | None:
        origin = self.editor.node_origin(instance_id)
        turn = next((turn for turn in self.editor.turns if turn.id == origin), None)
        return turn.run if turn is not None else None

    def leaves(self, run: str) -> list[str]:
        """Return the nodes run *run* made that no other node it made reads: its answers.

        A data source is never an answer of its own, even when nothing reads it.
        """
        made = self.made_by(run)
        fed = {e["source"] for e in self.editor.graph.edges if e["target"] in made}
        items = self._items()
        return [
            iid
            for iid in made
            if iid not in fed and self.editor._node_role(items[iid]["component_id"]) != "source"
        ]

    def answer_nodes(self, run: str) -> list[str]:
        """Return the nodes run *run* answers with, in the order they were placed.

        They are its leaves, and the views and widgets it made that feed
        another of its nodes, e.g. a map whose selection a query of the run
        reads: the person works the map to change the answer, so it shows too.
        """
        made = self.made_by(run)
        leaves = set(self.leaves(run))
        fed = {e["source"] for e in self.editor.graph.edges if e["target"] in made}
        items = self._items()
        return [
            iid
            for iid in made
            if iid in leaves
            or (
                iid in fed
                and self.editor._node_role(items[iid]["component_id"]) in ("view", "widget")
            )
        ]

    def linked(self, run: str, instance_id: str) -> list[str]:
        """Return the answers of run *run* linked with *instance_id*, itself included.

        Two answers are linked when one is built on the other, e.g. a summary
        of what is selected on a map; answers that only read the same data
        are not. Linked answers form a group, in the order the run placed them.
        """
        answers = self.answer_nodes(run)
        if instance_id not in answers:
            return [instance_id]
        builds_on = {iid: set(self.upstream(iid)) & set(answers) for iid in answers}
        group, queue = {instance_id}, [instance_id]
        while queue:
            node = queue.pop()
            for other in answers:
                if other not in group and (other in builds_on[node] or node in builds_on[other]):
                    group.add(other)
                    queue.append(other)
        return [iid for iid in answers if iid in group]

    def upstream(self, instance_id: str) -> list[str]:
        """Return the nodes *instance_id* is built from, nearest first, stopping at live mirrors."""
        edges = self.editor.graph.edges
        found: list[str] = []
        queue = [instance_id]
        while queue:
            node = queue.pop(0)
            for edge in edges:
                if edge["target"] != node or edge["source"] in found:
                    continue
                found.append(edge["source"])
                mirror = self.mirrors.get(edge["source"])
                if mirror is None or mirror.status != LIVE:
                    queue.append(edge["source"])
        return found

    def runs(self) -> list[str]:
        """Return the runs that made nodes here, oldest first."""
        return list(dict.fromkeys(turn.run for turn in self.editor.turns if turn.run))

    def note_run(self, run: str, keep: int | None = None):
        """Remember the dashboard nodes run *run*'s answers are built on as it saw them, to tell later when one changed.

        A run that made no nodes remembers none. With *keep*, only the
        answers of the latest *keep* runs stay; the nodes of older runs are
        removed, unless a kept answer is built on them.
        """
        built_on = {iid for node in self.made_by(run) for iid in self.upstream(node)}
        mirrors = {iid: self.mirrors[iid].config_hash for iid in built_on if iid in self.mirrors}
        if mirrors:
            self.seen[run] = mirrors
        self.own_runs.add(run)
        runs = self.runs()
        held = set(runs)
        for gone in [r for r in self.seen if r not in held]:
            del self.seen[gone]
        if keep is None or len(runs) <= keep:
            return
        dropped = set(runs[:-keep])
        needed = set()
        for kept in runs[-keep:]:
            for node in self.made_by(kept):
                needed.update(self.upstream(node))
        for run_id in dropped:
            for node in self.made_by(run_id):
                if node not in needed:
                    self.editor.remove_component(node)
            self.seen.pop(run_id, None)

    def changed_since(self, run: str, instance_id: str) -> list[tuple[str, str]]:
        """Return the dashboard nodes an answer is built on that changed since its run, with how."""
        seen = self.seen.get(run, {})
        names = node_names(self.editor._tile_items)
        changed = []
        for iid in self.upstream(instance_id):
            mirror = self.mirrors.get(iid)
            if mirror is None:
                continue
            if mirror.status != LIVE:
                changed.append((names.get(iid, iid), mirror.status))
            elif iid in seen and seen[iid] != mirror.config_hash:
                changed.append((names.get(iid, iid), "changed"))
        return changed


def _edge_key(edge: dict) -> tuple:
    from .tools import _dumps

    return (
        edge["source"],
        edge["source_port"],
        edge["target"],
        edge["target_port"],
        _dumps(edge.get("transform") or []),
    )


class ExplorationOps(DashboardOps):
    """:class:`DashboardOps` on the exploration of the dashboard open in *dashboard*'s editor.

    The Explore view's agent works through it. It reads the dashboard's
    nodes through their mirrors, adds nodes of its own and wires them to
    the mirrors, and is refused anything else: changing a mirror, adding a
    data source, laying out, the dashboard's settings and parameters,
    replacing, saving, opening, deleting and sharing dashboards.

    Parameters
    ----------
    dashboard
        The operations on the dashboard the user has open, e.g. the
        session's :class:`~panel_flowdash.agent.live.LiveDashboardOps`.
    freeze_answers
        Whether the nodes of earlier runs stay as they are, so each answer
        keeps showing what it showed: a follow-up that changes one changes a
        copy of it, a new answer. False lets a follow-up change them in
        place. Defaults to :attr:`FREEZE_ANSWERS`.
    allow_source
        Called with a data source's component id and config to tell whether
        Explore may add it. By default a source the host offers may be added
        as it is, without config of its own, so new locations or uploads are
        refused. A source the dashboard already has is never added again:
        the agent is told to build on the dashboard's node instead.

    Only the open dashboard's exploration is kept: opening another drops it,
    and only the answers of the latest :attr:`MAX_RUNS` requests stay live.
    """

    #: Whether earlier runs' nodes are frozen by default; see ``freeze_answers``.
    FREEZE_ANSWERS: t.ClassVar[bool] = True

    #: How many requests' answers an exploration keeps live; older ones are removed.
    MAX_RUNS: t.ClassVar[int] = 20

    #: Edits here are not versions of the dashboard; the tools return their message only.
    versioned = False

    def __init__(
        self,
        dashboard: DashboardOps,
        *,
        freeze_answers: bool | None = None,
        allow_source: t.Callable[[str, dict[str, t.Any]], bool] | None = None,
        identity: t.Callable[[], Identity | None] | None = None,
    ):
        self.dashboard = dashboard
        self.identity = identity
        self.freeze_answers = self.FREEZE_ANSWERS if freeze_answers is None else freeze_answers
        self.allow_source = allow_source or (lambda _component, config: not config)
        self.last_check = CheckResult()
        self._explorations: dict[str | None, Exploration] = {}
        self._answers: dict[str | None, dict[tuple[str, str], Answer]] = {}
        # The copies of earlier answers' nodes each request made, by run and original node.
        self._copies: dict[str | None, dict[str, str]] = {}
        self._notes: list[str] = []
        # How to take back the copies and rewiring of the tool call in progress.
        self._undo: list[t.Callable[[], None]] = []
        self._adding: dict[tuple[str, str], asyncio.Future] = {}
        self._watcher = dashboard.editor.param.watch(self._on_dashboard, "dashboard")

    @property
    def placeholder_hint(self):
        return self.dashboard.placeholder_hint

    @property
    def report_context(self):
        return self.dashboard.report_context

    def _on_dashboard(self, event):
        current = event.new.asset_id if event.new is not None else None
        for asset_id in [d for d in self._explorations if d != current]:
            self._explorations.pop(asset_id).dispose()

    @property
    def editor(self) -> FlowDash:
        """The exploration's editor of the dashboard open now."""
        return self.exploration().editor

    def exploration(self, asset_id: str | None = ...) -> Exploration:  # type: ignore[assignment]
        """Return the exploration of the open dashboard, or of *asset_id*, made on first use."""
        if asset_id is ...:
            current = self.dashboard.editor.dashboard
            asset_id = current.asset_id if current is not None else None
        found = self._explorations.get(asset_id)
        if found is None:
            found = self._explorations[asset_id] = Exploration(self.dashboard)
            if found.chat:
                self._restore_answers(found)
        return found

    def _restore_answers(self, exploration: Exploration):
        """Record the answers of the runs a chat stored, as their runs recorded them when they ended."""
        questions: dict[str, str | None] = {}
        for turn in exploration.editor.turns:
            if turn.run is not None and questions.get(turn.run) is None:
                questions[turn.run] = turn.question
        for run in exploration.runs():
            self.record_answers(exploration, run, questions.get(run))
        chat = self._chat()
        added = (chat.settings.get(ADDED_SETTING) if chat is not None else None) or {}
        store = self.dashboard.editor.store
        targets: dict[str, AssetModel | None] = {}
        for (run, node), answer in self._answers.get(exploration.asset_id, {}).items():
            asset_id = (added.get(run) or {}).get(node)
            if asset_id is None or store is None:
                continue
            if asset_id not in targets:
                model = store._load_any(asset_id)
                visible = model is not None and self.dashboard.editor._dashboard_authorized(
                    model, "view"
                )
                targets[asset_id] = model if visible else None
            model = targets[asset_id]
            if model is not None:
                answer.added_to, answer.added_to_title = asset_id, model.title
                answer.added_to_kind = model.kind

    def save_chat(self, exploration: Exploration) -> bool:
        """Store the answers of *exploration*, the open chat's, on the chat; return whether they were.

        The chat's nodes, edges and turns become the exploration's, never
        laid out as tiles, and only those change: its title, settings and
        sharing stay as stored. The stored answers of runs this exploration
        never loaded, asked in another session since it was opened, are kept
        (see :func:`_merge_chat_graph`). A dashboard's exploration is never
        stored, nor a chat this session may not change, nor one whose stored
        answers could not be loaded. A failure is logged, and the answers
        stay in the session.
        """
        chat = self._chat()
        editor = self.dashboard.editor
        store = editor.store
        if (
            chat is None
            or not exploration.chat
            or not exploration.restored
            or exploration.asset_id != chat.asset_id
            or self._explorations.get(chat.asset_id) is not exploration
            or editor.read_only
            or store is None
        ):
            return False
        try:
            stored = store._load_any(chat.asset_id)
            if stored is None or not editor._dashboard_authorized(stored, "edit"):
                return False
            answers = exploration.editor.to_model()
            _merge_chat_graph(answers, stored, exploration.known_runs())
            revision = stored.revision
            stored.replace_nodes(answers.nodes(), answers.all_edges())
            stored.turns, stored.groups = answers.turns, answers.groups
            stored.tile_layout, stored.responsive_layouts = [], {}
            store.save_asset(stored)
        except Exception:
            logger.exception("Could not store the answers of chat %s", chat.asset_id)
            return False
        if chat.revision == revision:
            chat.revision = stored.revision
        return True

    def explorations(self) -> dict[str | None, Exploration]:
        """Return the explorations made so far, by dashboard id."""
        return dict(self._explorations)

    def sync(self):
        """Bring the open dashboard's exploration up to date with the dashboard."""
        self.exploration().sync()

    def record_answers(self, exploration: Exploration, run: str, question: str | None = None):
        """Record the answers run *run* gave in *exploration*, so their cards outlive their nodes."""
        names = node_names(exploration.editor._tile_items)
        items = exploration._items()
        answers = self._answers.setdefault(exploration.asset_id, {})
        for node in exploration.answer_nodes(run):
            answers.setdefault(
                (run, node),
                Answer(run, node, names.get(node, node), items[node]["component_id"], question),
            )

    def answers(self, asset_id: str | None, run: str) -> list[Answer]:
        """Return the answers run *run* gave on dashboard *asset_id*."""
        return [a for (r, _), a in self._answers.get(asset_id, {}).items() if r == run]

    def answer(self, asset_id: str | None, run: str, node: str) -> Answer | None:
        return self._answers.get(asset_id, {}).get((run, node))

    def live(self, asset_id: str | None, node: str) -> bool:
        """Whether the exploration of *asset_id* still has the answer node *node*."""
        exploration = self._explorations.get(asset_id)
        return exploration is not None and node in exploration._items()

    def end_run(self, run: str):
        """Forget the copies run *run* made of earlier answers' nodes, once it ended."""
        self._copies.pop(run, None)

    def dispose(self):
        """Dispose of the explorations and stop following the dashboard editor."""
        if self._watcher is not None:
            self.dashboard.editor.param.unwatch(self._watcher)
            self._watcher = None
        for exploration in self._explorations.values():
            exploration.dispose()
        self._explorations.clear()

    # ------------------------------------------------------------------
    # Rights
    # ------------------------------------------------------------------

    def _require_edit(self):
        editor = self.dashboard.editor
        if editor.dashboard is None:
            raise OperationError("No dashboard is open.")
        if editor.read_only:
            raise PermissionError("You may only view this dashboard, so Explore cannot add to it.")

    def _can_sample(self) -> bool:
        return self.dashboard._can_sample()

    def _source_visible(self, model: AssetModel | None = None) -> bool:
        # *model* is the exploration canvas, not the dashboard whose rights apply.
        return self.dashboard._source_visible()

    def _refuse_mirror(self, instance_id: str, name: str):
        if self.exploration().is_mirror(instance_id):
            raise PermissionError(
                f"'{name}' is a node of the dashboard, which Explore cannot change. Build on it: "
                "connect its outputs to nodes of your own."
            )

    def _earlier(self, instance_id: str) -> bool:
        """Whether the node belongs to an earlier answer, which stays as it is."""
        if not self.freeze_answers:
            return False
        from panel_agents import current_run_id

        exploration = self.exploration()
        if exploration.is_mirror(instance_id):
            return False
        run = exploration.run_of(instance_id)
        return run is not None and run != current_run_id()

    def _editable(self, name: str) -> str:
        """Return the name to change for *name*: itself, or its copy if an earlier answer owns it.

        Earlier answers stay as they are, so an edit of one of their nodes
        goes to a copy owned by the current request, made with the earlier
        nodes it is built from, once per request; the agent is told.
        """
        instance_id = self._instance(name)
        self._refuse_mirror(instance_id, name)
        if not self._earlier(instance_id):
            return name
        return self._copy_earlier(instance_id)

    def _copy_earlier(self, instance_id: str) -> str:
        from panel_agents import current_run_id

        run = current_run_id()
        copies = self._copies.setdefault(run, {})
        if instance_id in copies:
            return copies[instance_id]
        exploration = self.exploration()
        editor = exploration.editor
        items = exploration._items()
        names = node_names(editor._tile_items)
        taken = set(items) | set(exploration.mirrors)
        source_model = editor.to_model()
        for item in source_model.nodes():
            item.inputs = copy.deepcopy(editor.graph.literals(item.instance_id))
        # The earlier nodes the copy reads are copied with it, except data sources: a
        # second node for the same data would be a second source of the same tables.
        reuse = {
            **copies,
            **{
                iid: iid
                for iid, item in items.items()
                if iid not in copies
                and (
                    not self._earlier(iid)
                    or (
                        iid != instance_id
                        and editor._node_role(editor._resolve_component_id(item["component_id"]))
                        == "source"
                    )
                )
            },
        }
        preferred = {node: re.sub(r"_\d+$", "", names.get(node, node)) for node in items}
        try:
            copied = copy_nodes(
                source_model,
                [instance_id],
                source_model,
                reuse=reuse,
                resolve_component=editor._resolve_component_id,
                taken_names=taken,
                preferred_names=preferred,
                source_asset_id=exploration.asset_id,
                record_provenance=exploration.chat and bool(exploration.asset_id),
                renamed_config=editor._renamed_config,
            )
        except RenameError as exc:
            raise OperationError(str(exc)) from None
        created_ids = {item.instance_id for item in copied.items}
        dst_to_src = {dst: src for src, dst in copied.id_map.items() if dst in created_ids}
        chain = list(dst_to_src.values())
        # The configs of this request's readers are worked out before anything is placed, so
        # a hook that raises leaves nothing to take back.
        new_names = {src: dst for dst, src in dst_to_src.items()}
        readers = self._readers(exploration, chain, run)
        models = {item.instance_id: item for item in source_model.nodes()}
        renamed = {
            src: RenamedNode(
                new_names[src],
                editor._resolve_component_id(models[src].component_id),
                copy.deepcopy(models[src].config),
                None,
            )
            for src in chain
        }
        reader_configs = {}
        try:
            for target in readers:
                upstream = set(exploration.upstream(target))
                reader_configs[target] = editor._renamed_config(
                    models[target], target, {k: v for k, v in renamed.items() if k in upstream}
                )
        except RenameError as exc:
            raise OperationError(str(exc)) from None
        made = []
        for new_item in copied.items:
            node = dst_to_src[new_item.instance_id]
            new = new_item.instance_id
            editor.add_component(
                new_item.component_id,
                copy.deepcopy(new_item.config),
                instance_id=new,
                arrange=True,
                description=new_item.description or None,
                uid=new_item.uid,
                copied_from=new_item.copied_from,
            )
            copies[node] = new
            self._undo.append(lambda node=node, new=new: self._forget_copy(run, node, new))
            made.append((names.get(node, node), new))
        for copied_edge in copied.edges:
            editor.connect(
                copied_edge.source,
                copied_edge.source_port,
                copied_edge.target,
                copied_edge.target_port,
                copied_edge.transform or None,
            )
        for new_item in copied.items:
            if new_item.inputs:
                editor._set_inputs(new_item.instance_id, new_item.inputs)
        # This request's own nodes that read an original read its copy now: within a
        # request, an edit applies to the answer being built. Earlier answers keep theirs,
        # and so do the copies just made, which already read the copies. Nodes that read
        # one of those through another only follow its new name.
        direct: dict[str, list[dict]] = {}
        for edge in list(editor.graph.edges):
            if edge["source"] in chain and edge["target"] in readers:
                direct.setdefault(edge["target"], []).append(edge)
        rewired = []
        for target in readers:
            edges = direct.get(target, [])
            config = reader_configs[target]
            if edges or config is not None:
                self._rewire(target, edges, copies, config)
                rewired.append(names.get(target, target))
        listed = ", ".join(f"'{old}' as '{new}'" for old, new in made)
        note = (
            f"Earlier answers stay as they are, so this request copied {listed} and made the "
            f"change to the copy. Use '{dict(made)[names.get(instance_id, instance_id)]}' "
            "from now on."
        )
        if rewired:
            note += f" This request's {', '.join(sorted(set(rewired)))} now read the copy."
        self._notes.append(note)
        return copies[instance_id]

    def _readers(self, exploration: Exploration, chain: list[str], run: str | None) -> list[str]:
        """Return this request's nodes that read any of *chain*, directly or through each other.

        An earlier answer's node ends the search, as it stays as it is.
        """
        editor = self.editor
        found: list[str] = []
        queue = list(chain)
        while queue:
            node = queue.pop(0)
            for edge in editor.graph.edges:
                target = edge["target"]
                if (
                    edge["source"] == node
                    and target not in found
                    and target not in chain
                    and not exploration.is_mirror(target)
                    and exploration.run_of(target) == run
                ):
                    found.append(target)
                    queue.append(target)
        return found

    def _rewire(
        self,
        target: str,
        edges: list[dict],
        copies: t.Mapping[str, str],
        config: dict[str, t.Any] | None,
    ):
        """Feed *target* from the copies of the sources of *edges*, with *config* if given, undoably."""
        editor = self.editor
        item = next(i for i in editor._tile_items if i["instance_id"] == target)
        before = copy.deepcopy(item.get("config") or {})
        keys = [
            (
                e["source"],
                copies[e["source"]],
                e["source_port"],
                e["target_port"],
                e.get("transform") or None,
            )
            for e in edges
        ]
        for src, new, out, port, transform in keys:
            editor.disconnect(src, out, target, port)
            editor.connect(new, out, target, port, transform)
        if config is not None:
            editor._set_config(target, config)

        def undo():
            if config is not None:
                editor._set_config(target, before)
            for src, new, out, port, transform in keys:
                editor.disconnect(new, out, target, port)
                editor.connect(src, out, target, port, transform)

        self._undo.append(undo)

    def _forget_copy(self, run: str | None, node: str, new: str):
        self._copies.get(run, {}).pop(node, None)
        if new in self.exploration()._items():
            self.editor.remove_component(new)

    def begin_call(self):
        """Start a tool call: forget the notes and undo steps of the previous one."""
        self._notes, self._undo = [], []

    def abort_call(self):
        """Take back the copies and rewiring a failed tool call made, so it leaves nothing behind."""
        undo, self._undo = self._undo, []
        for step in reversed(undo):
            try:
                step()
            except Exception:
                logger.exception("Could not take back a copy after a failed edit")
        self._notes = []

    def take_notes(self) -> str | None:
        """Return what the agent should know about the last tool call, e.g. copies made, once."""
        notes, self._notes = self._notes, []
        self._undo = []
        return " ".join(notes) or None

    def _edge(self, source: str, target: str) -> tuple[str, str, str, str]:
        # The target first: copying an earlier node copies what it reads, which the
        # source then resolves to.
        self._port(target, "target")
        return super()._edge(source, target)

    def _new_node(self, component: str, config: dict[str, t.Any] | None):
        spec, resolved = super()._new_node(component, config)
        if self.editor._node_role(spec.component_id) != "source":
            return spec, resolved
        from .tools import _dumps

        exploration = self.exploration()
        items = exploration._items()
        wanted = _dumps(resolved)
        for mirror in exploration.mirrors.values():
            item = items.get(mirror.node)
            if (
                mirror.status == LIVE
                and item is not None
                and self.editor._resolve_component_id(item["component_id"]) == spec.component_id
                and _dumps(item.get("config") or {}) == wanted
            ):
                raise OperationError(
                    f"The dashboard's node '{mirror.node}' is this source already; connect "
                    "from its outputs instead of adding it again."
                )
        self._check_source(spec, resolved)
        return spec, resolved

    def _check_source(self, spec, config):
        if not self.allow_source(spec.component_id, config):
            raise PermissionError(
                f"'{spec.title}' with this config is a data source the dashboard does not "
                "offer, which Explore cannot add. Use the dashboard's data or a source as the "
                "host offers it, or ask the user to add it with the assistant."
            )

    def _show_in_report(self, name: str) -> str:
        # Explore works on a scratch copy; the report is only touched when the user adds an answer.
        self.last_report_block = False
        return name

    def _config_patch(self, name: str, config: dict[str, t.Any]):
        self._require_edit()
        iid, patch = super()._config_patch(self._editable(name), config)
        item = self._item(iid)
        cid = self.editor._resolve_component_id(item["component_id"])
        if self.editor._node_role(cid) == "source":
            self._check_source(
                self.editor.component_specs[cid], {**(item.get("config") or {}), **patch}
            )
        return iid, patch

    def _inputs_patch(self, name: str, inputs: dict[str, t.Any]) -> dict[str, t.Any]:
        self._require_edit()
        item = self._item(self._instance(name))
        cid = self.editor._resolve_component_id(item["component_id"])
        if inputs and self.editor._node_role(cid) == "source":
            raise PermissionError("Explore cannot change the inputs of a data source.")
        return super()._inputs_patch(self._editable(name), inputs)

    def _set_inputs(self, name: str, inputs: dict[str, t.Any]) -> str:
        self._require_edit()
        return super()._set_inputs(self._editable(name), inputs)

    def _port(self, ref: str, direction: str) -> tuple[str, str]:
        name, dot, port = ref.partition(".")
        if dot and direction == "target":
            self._require_edit()
            ref = f"{self._editable(name)}.{port}"
        elif dot:
            # A node this request copied is read through its copy, as the rest of its answer is.
            from panel_agents import current_run_id

            copied = self._copies.get(current_run_id(), {})
            if name in copied:
                ref = f"{copied[name]}.{port}"
        return super()._port(ref, direction)

    def remove_node(self, name: str) -> None:
        self._require_edit()
        instance_id = self._instance(name)
        self._refuse_mirror(instance_id, name)
        if self._earlier(instance_id):
            raise NothingChanged(
                f"Nothing was removed: '{name}' belongs to an earlier answer, and earlier "
                "answers' nodes are kept. This answer leaves it out unless you connect it."
            )
        super().remove_node(name)

    def _checked_nodes(self, editor: FlowDash) -> list[str]:
        # A mirror's config is the dashboard's to check; checking it here could run its queries again.
        exploration = self.exploration()
        return [iid for iid in super()._checked_nodes(editor) if not exploration.is_mirror(iid)]

    def preview(self, text: str | None = None, *, rows: int = 5) -> dict[str, t.Any]:
        self._refuse_draft(text)
        return super().preview(rows=rows)

    async def preview_async(self, text: str | None = None, *, rows: int = 5, **kwargs):
        self._refuse_draft(text)
        return await super().preview_async(rows=rows, **kwargs)

    @staticmethod
    def _refuse_draft(text: t.Any):
        if text is not None:
            raise OperationError(
                "Explore previews its nodes as they are; call preview_dashboard without YAML."
            )

    def _refused(self, *_args, **_kwargs):
        raise PermissionError(
            "Explore answers questions and cannot change the dashboard's layout, title, "
            "filters, report, settings or parameters, replace, save, open, delete or share "
            "dashboards. "
            "Tell the user they can add an answer from its card, or ask the assistant."
        )

    place_tile = group_nodes = ungroup = arrange_canvas = arrange_tiles = _refused
    set_settings = declare_parameter = remove_parameter = bind_parameters = _refused
    replace_yaml = replace_yaml_async = save = open_dashboard = _refused
    open_dashboard_async = delete_dashboard = share_dashboard = _refused
    set_title = add_filter = remove_filter = _refused
    edit_report = set_report = ask_in_report = run_pending = _refused

    # ------------------------------------------------------------------
    # Add to dashboard
    # ------------------------------------------------------------------

    async def add_to_dashboard(
        self,
        run: str,
        node: str,
        *,
        question: str | None = None,
        edit_lock: AgentEditLock | None = None,
        on_wait: t.Callable[[str | None], None] | None = None,
    ) -> str:
        """Copy the answer *node* of Explore run *run* onto the dashboard; return its name there.

        The node and the nodes it is built from are added, down to the
        dashboard nodes it reads, which it is connected to. A node the
        dashboard already has, with the same component, config and inputs,
        is reused; a name the dashboard uses for another node gets a
        ``_2`` suffix. Everything is one turn of run *run* and one version
        of the edit history, so one Undo takes it back. Only the answer's
        tile is shown; the nodes it is built from are laid out as the
        dashboard lays out what feeds its tiles.

        When the dashboard shows the answer already, nothing changes. When a
        write fails, the nodes written so far are removed again. Asking for
        the same answer while it is being added waits for that addition and
        adds it itself if that addition is cancelled.

        Raises
        ------
        OperationError
            If the exploration has no such node, or another dashboard is open.
        PermissionError
            If the user may not edit the dashboard, or the dashboard is busy.
        """
        key = (run, node)
        while True:
            pending = self._adding.get(key)
            if pending is None:
                break
            try:
                return await asyncio.shield(pending)
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if not pending.cancelled() or (task is not None and task.cancelling() > 0):
                    raise
        future = asyncio.get_running_loop().create_future()
        self._adding[key] = future
        try:
            name = await self._add(run, node, question, edit_lock, on_wait)
        except asyncio.CancelledError:
            future.cancel()
            raise
        except BaseException as exc:
            future.set_exception(exc)
            # Retrieved, so a failure nobody else waited for is not reported as unhandled.
            future.exception()
            raise
        else:
            future.set_result(name)
            return name
        finally:
            if self._adding.get(key) is future:
                self._adding.pop(key, None)

    async def _add(self, run, node, question, edit_lock, on_wait) -> str:
        target = self.dashboard
        current = target.editor.dashboard
        if current is None:
            raise OperationError("No dashboard is open.")
        asset_id = current.asset_id
        answer = self.answer(asset_id, run, node)
        names = target._names()
        if (
            answer is not None
            and answer.added in names.values()
            and _placed(target.editor, answer.added)
        ):
            return answer.added
        exploration = self._explorations.get(asset_id)
        if exploration is None or node not in exploration._items():
            if answer is not None:
                raise OperationError(
                    "This answer is no longer available; ask the question again to rebuild it."
                )
            raise OperationError(f"No answer '{node}' to add on this dashboard.")
        if answer is None:
            answer = self._answers.setdefault(asset_id, {})[(run, node)] = Answer(
                run, node, node, exploration._items()[node]["component_id"], question
            )
        elif question is None:
            question = answer.question
        if exploration.is_mirror(node):
            raise OperationError(f"'{node}' is already a node of the dashboard.")
        if target.editor.read_only:
            raise PermissionError("You may only view this dashboard, so nothing can be added.")
        token = f"add-{uuid.uuid4().hex[:12]}"
        if edit_lock is not None:
            refusal = await edit_lock.acquire(current.asset_id, token, ADD_LABEL, on_wait)
            if refusal is not None:
                raise PermissionError(refusal)
        try:
            exploration.sync()
            editor = target.editor
            if editor.dashboard is None or editor.dashboard.asset_id != current.asset_id:
                raise OperationError("Another dashboard was opened; nothing was added.")
            names = target._names()
            group = exploration.linked(run, node)
            plan = self._plan(exploration, group)
            shown = [plan.on_dashboard.get(iid) for iid in group]
            if not plan.create and all(s is not None and _placed(editor, s) for s in shown):
                # The dashboard shows this answer already: nothing to add, and nothing to undo.
                leaf = plan.on_dashboard[node]
                answer.added, answer.already = names[leaf], True
                return names[leaf]
            await self._check(exploration, plan, node, group)
            if _open_id(editor) != asset_id:
                raise OperationError(
                    "Another dashboard was opened while the answer was being checked, so it "
                    "was not added. Open the dashboard again and add it once more."
                )
            editor.end_turn()
            editor._defer_tile_layout(run)
            # The writes do not yield, so the version is taken once, when the turn ends.
            with editor._history.batched():
                try:
                    # The tile grid too is rebuilt once, as the writes end, within the turn.
                    with agent_edits(run, question), editor._holding_tile_grid():
                        name = self._write(exploration, plan, node, asset_id, shown=group)
                except BaseException:
                    if _open_id(editor) == asset_id:
                        # Its nodes were taken back, so the turn and the version would record nothing.
                        editor._discard_agent_turn(run)
                    raise
                finally:
                    editor.end_agent_turns(run)
        finally:
            if edit_lock is not None:
                edit_lock.release(token)
        names = target._names()
        for iid in group:
            linked = answer if iid == node else self.answer(asset_id, run, iid)
            if linked is not None and plan.on_dashboard.get(iid) in names:
                linked.added, linked.already = names[plan.on_dashboard[iid]], False
        return name

    def _plan(
        self,
        exploration: Exploration,
        node: str | t.Sequence[str],
        target: DashboardOps | None = None,
    ) -> _Plan:
        """Work out which nodes of an answer the dashboard has, and which to add under which names.

        *node* is the answer's node, or the nodes of linked answers added
        together. *target* is the operations on the dashboard to add to, by
        default the open one. Another dashboard has none of the mirrored
        nodes, so they are copied too.
        """
        target = target or self.dashboard
        source = exploration.editor
        names = node_names(source._tile_items)
        shown = [node] if isinstance(node, str) else list(node)
        closure = list(dict.fromkeys(iid for n in shown for iid in (n, *exploration.upstream(n))))
        live = (
            {
                iid: exploration.mirrors[iid].source
                for iid in closure
                if exploration.is_mirror(iid) and exploration.mirrors[iid].status == LIVE
            }
            if target is self.dashboard
            else {}
        )
        source_model = source.to_model()
        for item in source_model.nodes():
            item.inputs = copy.deepcopy(source._dataflow_graph.literals(item.instance_id))
        target_model = target.editor.to_model()
        placeholders = {i["instance_id"] for i in target.editor._tile_items if "placeholder" in i}
        for item in target_model.nodes():
            if item.instance_id not in placeholders:
                item.inputs = copy.deepcopy(
                    target.editor._dataflow_graph.literals(item.instance_id)
                )
        taken = set(target._names().values()) | {
            i["instance_id"] for i in target.editor._tile_items
        }
        copied = copy_nodes(
            source_model,
            shown,
            target_model,
            deduplicate=True,
            reuse=live,
            resolve_component=target.editor._resolve_component_id,
            taken_names=taken,
            preferred_names=names,
            exclude_target_ids=placeholders,
            source_asset_id=exploration.asset_id,
            record_provenance=exploration.chat and bool(exploration.asset_id),
            renamed_config=target.editor._renamed_config,
        )
        created_ids = {item.instance_id for item in copied.items}
        dst_to_src = {dst: src for src, dst in copied.id_map.items() if dst in created_ids}
        if not exploration.chat and exploration.asset_id:
            source_uids = {item.instance_id: item.uid for item in source_model.nodes()}
            for item in copied.items:
                src_iid = dst_to_src[item.instance_id]
                if (
                    exploration.is_mirror(src_iid)
                    and exploration.mirrors[src_iid].status == LIVE
                    and source_uids.get(src_iid)
                ):
                    item.copied_from = {
                        "asset": exploration.asset_id,
                        "uid": source_uids[src_iid],
                    }
        create: list[tuple[str, str]] = [
            (dst_to_src[item.instance_id], item.instance_id) for item in copied.items
        ]
        copied_by_source = {dst_to_src[item.instance_id]: item for item in copied.items}
        incoming: dict[str, list[dict]] = {iid: [] for iid in copied_by_source}
        for edge in source.graph.edges:
            if edge["target"] in incoming:
                incoming[edge["target"]].append(edge)
        return _Plan(create, incoming, copied.id_map, copied_by_source)

    async def _check(
        self,
        exploration: Exploration,
        plan: _Plan,
        node: str,
        shown: t.Sequence[str] = (),
        target: DashboardOps | None = None,
    ):
        """Run the config checks of the nodes *plan* creates, off the event loop, before any write.

        A node its check refuses refuses the whole answer, before anything
        is written. A node is checked in the exploration, with the inputs it
        has there, which are those it gets on the dashboard. When the
        dashboard names a node it reads differently, its written config
        differs from the one the exploration can check, so the plan is
        staged in a scratch copy of the dashboard and its nodes are checked
        there, as they will be written. *node*, *shown* and *target* are as
        for :meth:`_write` and :meth:`_plan`.
        """
        from panel_flowdash.config_check import check_node

        from .ops import _refuse_config

        target = target or self.dashboard
        if any(
            plan.copied.get(iid) is not None and not self._same_names(exploration, plan, iid)
            for iid, _ in plan.create
        ):
            await self._check_staged(exploration, plan, node, shown, target)
            return
        source = exploration.editor
        results = await asyncio.gather(
            *(
                check_node(
                    source,
                    iid,
                    copy.deepcopy(plan.copied[iid].config) if iid in plan.copied else None,
                    timeout=self.dashboard.check_timeout,
                )
                for iid, _ in plan.create
            )
        )
        for (_, name), problems in zip(plan.create, results, strict=True):
            _refuse_config(f"'{name}' was not added", problems)

    @staticmethod
    def _same_names(exploration: Exploration, plan: _Plan, iid: str) -> bool:
        """Whether every node *iid* reads keeps its name on the dashboard."""
        return all(plan.on_dashboard.get(up, up) == up for up in exploration.upstream(iid))

    async def _check_staged(
        self,
        exploration: Exploration,
        plan: _Plan,
        node: str,
        shown: t.Sequence[str],
        target: DashboardOps,
    ):
        """Write *plan* into a scratch copy of the dashboard and check what it created there."""
        from panel_flowdash.config_check import check_node

        from .ops import _refuse_config

        live = target.editor
        model = live.to_model()
        placeholders = {i["instance_id"] for i in live._tile_items if "placeholder" in i}
        for item in model.nodes():
            if item.instance_id not in placeholders:
                item.inputs = copy.deepcopy(live._dataflow_graph.literals(item.instance_id))
        scratch = self.dashboard._scratch_editor()
        scratch.store = live.store
        try:
            await scratch.load_model_async(model)
            staged = DashboardOps(scratch)
            self._write(exploration, plan, node, _open_id(scratch), staged, shown=shown)
            results = await asyncio.gather(
                *(
                    check_node(
                        scratch,
                        plan.on_dashboard[iid],
                        timeout=self.dashboard.check_timeout,
                    )
                    for iid, _ in plan.create
                )
            )
        finally:
            scratch.dispose()
        for (_, name), problems in zip(plan.create, results, strict=True):
            _refuse_config(f"'{name}' was not added", problems)

    def _write(
        self,
        exploration: Exploration,
        plan: _Plan,
        node: str,
        asset_id: str,
        target: DashboardOps | None = None,
        shown: t.Sequence[str] = (),
    ) -> str:
        """Add the nodes *plan* creates and show the answer's tile, or remove them all on failure.

        *shown* are the linked answers added with *node*, whose tiles show
        too, in that order; *node*'s name on the dashboard is returned.

        The config checks ran before (see :meth:`_check`), so the writes skip
        them and run without yielding to the event loop: the person cannot
        open another dashboard between them, and none waits on a slow check.
        Each still checks that *asset_id* is open, and nothing is taken
        back on another one. *target* is as for :meth:`_plan`.
        """
        target = target or self.dashboard
        source = exploration.editor
        ours = exploration._items()
        written: list[str] = []

        def pinned():
            if _open_id(target.editor) != asset_id:
                raise OperationError(
                    "Another dashboard was opened while the answer was being added, so it was "
                    "not added. Open the dashboard again and add it once more."
                )

        try:
            for iid, name in plan.create:
                item = ours[iid]
                copied_item = plan.copied.get(iid)
                # The copy's config, which follows the names the copy gives its nodes.
                config = copy.deepcopy(
                    copied_item.config if copied_item is not None else item.get("config") or {}
                )
                pinned()
                spec, _ = target._new_node(item["component_id"], config)
                added = target._place_node(
                    spec,
                    config,
                    None,
                    name,
                    description=item.get("description") or None,
                    uid=copied_item.uid if copied_item is not None else None,
                    copied_from=copied_item.copied_from if copied_item is not None else None,
                )
                written.append(added)
                for edge in plan.incoming[iid]:
                    upstream = target._names()[plan.on_dashboard[edge["source"]]]
                    pinned()
                    target._connect(
                        f"{upstream}.{edge['source_port']}",
                        f"{added}.{edge['target_port']}",
                        edge.get("transform") or None,
                    )
                literals = source._dataflow_graph.literals(iid)
                if literals:
                    pinned()
                    target._set_inputs(added, copy.deepcopy(literals))
            pinned()
            name = target._names()[plan.on_dashboard[node]]
            for iid in shown or (node,):
                tile = target._names()[plan.on_dashboard[iid]]
                if target.editor.is_report:
                    target.editor.show_in_report(plan.on_dashboard[iid], label=f"Added {tile}")
                else:
                    target.place_tile(tile, visible=True)
        except BaseException:
            if _open_id(target.editor) == asset_id:
                for added in reversed(written):
                    try:
                        target.remove_node(added)
                    except Exception:
                        logger.exception("Could not take back %s after a failed Add", added)
            raise
        return name

    # ------------------------------------------------------------------
    # From a chat onto other dashboards
    # ------------------------------------------------------------------

    def _chat(self) -> AssetModel | None:
        current = self.dashboard.editor.dashboard
        return current if current is not None and current.kind == CHAT_KIND else None

    def _editable_chat(self) -> AssetModel | None:
        """Return the open chat, raising PermissionError when this session may not change it."""
        chat = self._chat()
        editor = self.dashboard.editor
        if chat is not None and (
            editor.read_only or not editor._dashboard_authorized(chat, "edit")
        ):
            raise PermissionError("This chat is read-only here, so nothing was copied from it.")
        return chat

    def _source(self) -> AssetModel | None:
        """Return the open chat, or the open dashboard or report, whose exploration answers are copied from.

        A chat must be editable here, as copying notes on it where its answers
        went. A dashboard or report is only read, but its answers may only be
        copied where the dashboard itself may be: a copy is the copier's own,
        with full edit and inspect rights, so a viewer may only take one when
        the dashboard does not hide its outputs from viewers.

        Raises
        ------
        PermissionError
            If this session may not change the chat or copy the dashboard.
        """
        chat = self._editable_chat()
        if chat is not None:
            return chat
        current = self.dashboard.editor.dashboard
        if current is None or current.kind not in TARGET_KINDS:
            return None
        if not self._source_visible():
            raise PermissionError(
                f"{current.title} hides its outputs from viewers, so nothing was copied from it."
            )
        return current

    def target_kinds(self) -> tuple[str, ...]:
        """Return the kinds an answer can be added to: dashboards and reports, those turned on."""
        kinds = self.dashboard.editor.asset_kinds
        return tuple(kind for kind in TARGET_KINDS if kind in kinds)

    def _may_add_to(self, model: AssetModel) -> bool:
        editor = self.dashboard.editor
        return (
            model.kind in self.target_kinds()
            and editor._dashboard_authorized(model, "view")
            and editor._dashboard_authorized(model, "edit")
        )

    def _own(self, model: AssetModel) -> bool:
        identity = self.identity() if self.identity is not None else None
        if identity is None:
            return model.owner == self.dashboard.editor.user
        return model.owner in identity.user_names

    def _offered(self, model: AssetModel) -> bool:
        """Whether a dashboard or report the person may add to is theirs or shared with them to edit.

        One editable only through administrator rights is not offered, and
        without an identity only the person's own are.
        """
        if self._own(model):
            return True
        identity = self.identity() if self.identity is not None else None
        return identity is not None and can_edit(
            model.permission, identity, model.owner, frozenset()
        )

    def add_targets(self, limit: int = RECENT_TARGETS) -> list[AssetModel]:
        """Return the dashboards and reports the open chat, or the open dashboard's Ask, offers to add an answer to.

        For each kind these are the person's most recently changed ones,
        then the ones shared with them to edit, at most *limit*, with the
        one the chat last added to first. Dashboards come before reports.
        """
        store = self.dashboard.editor.store
        chat = self._chat()
        current = self.dashboard.editor.dashboard
        if store is None or current is None or (chat is None and current.kind not in TARGET_KINDS):
            return []
        last = chat.settings.get(ADD_TARGET_SETTING) if chat is not None else None
        targets = []
        for kind in self.target_kinds():
            models = [
                m
                for m in store.all_assets(kind)
                if m.asset_id != current.asset_id and self._may_add_to(m) and self._offered(m)
            ]
            models.sort(key=lambda m: (m.asset_id != last, not self._own(m)))
            targets.extend(models[:limit])
        return targets

    def last_target(self, targets: list[AssetModel] | None = None) -> str | None:
        """Return the dashboard or report the open chat last added an answer to, while it is a target.

        *targets* are the chat's :meth:`add_targets`, if already fetched.
        """
        if targets is None:
            model = self.last_target_model()
            return model.asset_id if model is not None else None
        chat = self._chat()
        last = chat.settings.get(ADD_TARGET_SETTING) if chat is not None else None
        return last if last in {m.asset_id for m in targets} else None

    def last_target_model(self) -> AssetModel | None:
        """Return the dashboard or report :meth:`last_target` names, loading only that one."""
        chat = self._chat()
        store = self.dashboard.editor.store
        last = chat.settings.get(ADD_TARGET_SETTING) if chat is not None else None
        if last is None or store is None or last == chat.asset_id:
            return None
        model = store._load_any(last)
        if model is None or not self._may_add_to(model) or not self._offered(model):
            return None
        return model

    def made_dashboards(self) -> list[AssetModel]:
        """Return the dashboards made from the open chat that are still there to open."""
        chat = self._chat()
        store = self.dashboard.editor.store
        if chat is None or store is None:
            return []
        editor = self.dashboard.editor
        found = []
        for asset_id in chat.settings.get(MADE_SETTING) or []:
            model = store._load_any(asset_id)
            if (
                model is not None
                and editor._dashboard_authorized(model, "view")
                and model.kind in editor.asset_kinds
            ):
                found.append(model)
        return found

    def chat_answers(self) -> list[Answer]:
        """Return the open chat's answers that can still be added, oldest first."""
        chat = self._chat()
        if chat is None:
            return []
        # Made here if need be, as it holds the answers the chat stored.
        exploration = self.exploration()
        items = exploration._items()
        return [a for a in self._answers.get(chat.asset_id, {}).values() if a.node in items]

    async def add_to_other(
        self,
        run: str,
        node: str,
        asset_id: str | None = None,
        *,
        title: str | None = None,
        kind: str = DASHBOARD_KIND,
    ) -> tuple[AssetModel, str]:
        """Copy the answer *node* of run *run* in the open chat, or the open dashboard's Ask, onto a dashboard or report and save it.

        *asset_id* names a dashboard or report the person may edit, or None
        makes a new one of *kind* titled *title*, by default the answer's
        question. The copy is the one :meth:`add_to_dashboard` makes, with
        the mirrored nodes it reads copied too, and it is saved at once. On a
        dashboard the answer is a tile; on a report it is a block at the end
        of the report. The chat remembers the target as the one to offer
        first next time.

        Returns the dashboard or report as saved and the answer's node name on it.

        Raises
        ------
        OperationError
            If no chat or dashboard is open, the answer is gone or *asset_id*
            is the open dashboard itself.
        PermissionError
            If the person may not edit the dashboard, change the open chat or
            copy from the open dashboard.
        """
        source = self._source()
        if source is None:
            raise OperationError("Only a chat's or a dashboard's answers are added elsewhere.")
        if asset_id == source.asset_id:
            raise OperationError(f"The answer is already on {source.title}.")
        answer = self._chat_answer(source, run, node)
        model, (name,) = await self._copy_onto(
            source, [answer], asset_id, title or answer.question or answer.title, kind=kind
        )
        if source.kind == CHAT_KIND:
            note_on_chat(self.dashboard.editor, ADD_TARGET_SETTING, model.asset_id)
        return model, name

    def undo_add_to_other(
        self,
        run: str,
        node: str,
        saved: AssetModel,
        before: AssetModel | None,
        previous: tuple[str | None, str | None, str] = (None, None, DASHBOARD_KIND),
    ):
        """Take back an :meth:`add_to_other` of the answer *node* of run *run*.

        *saved* is the dashboard or report as that add saved it, *before* as
        it was stored before, or None if the add made it, which deletes it.
        *previous* is where the answer had been added before, as its id,
        title and kind. Nothing is taken back once the dashboard changed
        since the add.

        Raises
        ------
        OperationError
            If the dashboard or report is gone or changed since.
        PermissionError
            If this session may no longer change or delete it.
        """
        chat = self._source()
        store = self.dashboard.editor.store
        if chat is None or store is None:
            raise OperationError(
                "Only an answer added from a chat or a dashboard can be taken back."
            )
        current = store._load_any(saved.asset_id)
        if current is None:
            raise OperationError(f"{saved.title} is gone, so there is nothing to take back.")
        if current.revision != saved.revision:
            raise OperationError(f"{saved.title} changed since, so the answer stays on it.")
        if before is None:
            if not store.delete_asset(self.dashboard.editor.user, current.asset_id):
                raise PermissionError(f"{saved.title} is not yours, so it stays.")
        else:
            if not self._may_add_to(current):
                raise PermissionError(f"You may no longer change {saved.title}.")
            before.revision = current.revision
            store.save_asset(before)
        exploration = self._explorations.get(chat.asset_id)
        live = exploration is not None and node in exploration._items()
        group = exploration.linked(run, node) if live else [node]
        for iid in group:
            answer = self.answer(chat.asset_id, run, iid)
            if answer is not None:
                answer.added_to, answer.added_to_title, answer.added_to_kind = previous
        if chat.kind != CHAT_KIND:
            return
        editor = self.dashboard.editor
        stored = store._load_any(chat.asset_id)
        added = {
            r: dict(nodes)
            for r, nodes in (
                (stored.settings if stored is not None else chat.settings).get(ADDED_SETTING) or {}
            ).items()
        }
        for iid in group:
            if previous[0] is None:
                added.get(run, {}).pop(iid, None)
            else:
                added.setdefault(run, {})[iid] = previous[0]
        if not added.get(run, True):
            added.pop(run)
        note_on_chat(editor, ADDED_SETTING, added)

    async def make_dashboard(
        self,
        answers: t.Sequence[tuple[str, str]],
        title: str | None = None,
        kind: str = DASHBOARD_KIND,
    ) -> AssetModel:
        """Make a new dashboard, or a report with *kind*, from the open chat's *answers*.

        *answers* are given as (run, node) pairs. The asset is titled
        *title*, by default the chat's, and holds a copy of each answer, with
        the nodes they share copied once. A dashboard is laid out like the
        agent lays out a dashboard; a report shows the answers as blocks in
        their order. The chat stays as it is and lists the asset as made
        from it.
        """
        chat = self._editable_chat()
        if chat is None:
            raise OperationError("Only a chat makes a dashboard from its answers.")
        if not answers:
            raise OperationError("Pick at least one answer to make a dashboard from.")
        records = [self._chat_answer(chat, run, node) for run, node in answers]
        model, _ = await self._copy_onto(
            chat, records, None, title or chat.title, arrange=kind != REPORT_KIND, kind=kind
        )
        made = [d for d in chat.settings.get(MADE_SETTING) or [] if d != model.asset_id]
        note_on_chat(self.dashboard.editor, MADE_SETTING, [*made, model.asset_id])
        return model

    def _chat_answer(self, chat: AssetModel, run: str, node: str) -> Answer:
        exploration = self._explorations.get(chat.asset_id)
        answer = self.answer(chat.asset_id, run, node)
        if exploration is None or node not in exploration._items():
            if answer is not None:
                raise OperationError(
                    "This answer is no longer available; ask the question again to rebuild it."
                )
            raise OperationError(f"No answer '{node}' in this chat.")
        if exploration.is_mirror(node):
            raise OperationError(f"'{node}' is a node of the chat, not an answer.")
        if answer is None:
            answer = self._answers.setdefault(chat.asset_id, {})[(run, node)] = Answer(
                run, node, node, exploration._items()[node]["component_id"]
            )
        return answer

    async def _copy_onto(
        self,
        chat: AssetModel,
        answers: list[Answer],
        asset_id: str | None,
        title: str,
        arrange: bool = False,
        kind: str = DASHBOARD_KIND,
    ) -> tuple[AssetModel, list[str]]:
        """Copy *answers* of *chat* onto asset *asset_id*, or a new one of *kind* titled *title*, and save it.

        The dashboard or report is loaded into a scratch editor nobody sees,
        the answers are written there as :meth:`add_to_dashboard` writes
        them, each as one turn of its run, and the result is saved, so a
        failure leaves the stored asset as it was and a new one is not kept.
        With *arrange* the tiles are laid out anew, for a new dashboard.
        """
        editor = self.dashboard.editor
        store = editor.store
        if store is None:
            raise OperationError("Dashboards are not stored here, so nothing can be added to one.")
        exploration = self._explorations[chat.asset_id]
        created = asset_id is None
        if created:
            if kind not in TARGET_KINDS:
                raise OperationError(f"Answers cannot be added to a new {kind}.")
            if kind not in self.target_kinds():
                raise OperationError(f"{kind.capitalize()}s are turned off in this app.")
            title = " ".join((title or "").split()) or "Untitled"
            model = store.create_asset(
                editor.user, _free_title(store, editor.user, title, kind), kind=kind
            )
        else:
            model = store._load_any(asset_id)
            if model is None or not (
                editor._dashboard_authorized(model, "view")
                and editor._dashboard_authorized(model, "edit")
            ):
                noun = (
                    "report"
                    if model is not None
                    and editor._dashboard_authorized(model, "view")
                    and model.kind == REPORT_KIND
                    else "dashboard"
                )
                raise PermissionError(f"You may not edit that {noun}, so nothing was added to it.")
            if model.kind not in editor.asset_kinds:
                raise OperationError(f"{model.kind.capitalize()}s are turned off in this app.")
            if model.kind not in TARGET_KINDS:
                raise PermissionError(
                    "You may not edit that dashboard, so nothing was added to it."
                )
        scratch = self.dashboard._scratch_editor()
        scratch.store = store
        try:
            await scratch.load_model_async(model)
            target = DashboardOps(scratch)
            names = []
            # A linked answer is added with the first of its group, so each group is added once.
            written: dict[tuple[str, str], str] = {}
            for answer in answers:
                if (answer.run, answer.node) in written:
                    names.append(target._names()[written[answer.run, answer.node]])
                    continue
                group = exploration.linked(answer.run, answer.node)
                plan = self._plan(exploration, group, target)
                await self._check(exploration, plan, answer.node, group, target)
                with agent_edits(answer.run, answer.question):
                    names.append(
                        self._write(
                            exploration, plan, answer.node, model.asset_id, target, shown=group
                        )
                    )
                scratch.end_agent_turns(answer.run)
                written.update({(answer.run, iid): plan.on_dashboard[iid] for iid in group})
            if arrange:
                target.arrange_tiles()
            saved = scratch.save()
        except BaseException:
            if created:
                store.delete_asset(model.user_id, model.asset_id)
            raise
        finally:
            scratch.dispose()
        # The cards of the answers linked with those added show where they went too.
        added = list(
            {
                (answer.run, iid): self._chat_answer(chat, answer.run, iid)
                for answer in answers
                for iid in exploration.linked(answer.run, answer.node)
            }.values()
        )
        for answer in added:
            answer.added_to, answer.added_to_title = saved.asset_id, saved.title
            answer.added_to_kind = saved.kind
        if chat.kind == CHAT_KIND:
            self._note_added(chat, added, saved.asset_id)
        return saved, names

    def _note_added(self, chat: AssetModel, answers: list[Answer], asset_id: str):
        """Store on *chat* that *answers* were added to *asset_id*, for a later session."""
        editor = self.dashboard.editor
        stored = editor.store._load_any(chat.asset_id) if editor.store is not None else None
        added = {
            run: dict(nodes)
            for run, nodes in (
                (stored.settings if stored is not None else chat.settings).get(ADDED_SETTING) or {}
            ).items()
        }
        for answer in answers:
            added.setdefault(answer.run, {})[answer.node] = asset_id
        note_on_chat(editor, ADDED_SETTING, added)


@dataclass
class _Plan:
    """What adding an answer writes: the nodes to create with their names and inputs."""

    create: list[tuple[str, str]]
    incoming: dict[str, list[dict]]
    #: Each node of the closure as the dashboard names it, or will once created.
    on_dashboard: dict[str, str]
    #: Copied AssetItems (carrying fresh uid and copied_from) keyed by source instance id.
    copied: dict[str, AssetItem] = field(default_factory=dict)


def _open_id(editor: FlowDash) -> str | None:
    return editor.dashboard.asset_id if editor.dashboard is not None else None


def _placed(editor: FlowDash, instance_id: str) -> bool:
    """Whether the dashboard shows the node: as a visible tile, above the grid or in its sidebar.

    A report shows it when a block of the report does.
    """
    if editor.is_report:
        return editor.report_shows(instance_id)
    item = next((i for i in editor._tile_items if i["instance_id"] == instance_id), None)
    if item is None:
        return False
    if tile_layout.area_of(editor, item) in (tile_layout.TOP, tile_layout.SIDEBAR):
        return True
    return any(i["instance_id"] == instance_id for i in tile_layout.grid_tiles(editor))


def _merge_chat_graph(answers: AssetModel, stored: AssetModel, known: set[str]):
    """Add to *answers* the stored answers of the runs not in *known*, with the turns that made them.

    Two sessions on one chat each store their own runs' answers without
    dropping the other's: a stored node is kept when a turn of an unknown run
    made it, or such a node reads it and *answers* has no node by its name.
    A kept node whose name *answers* already uses is renamed.
    """
    foreign = [
        turn
        for turn in stored.turns
        if turn.protected is not None or (turn.run and turn.run not in known)
    ]
    if not foreign:
        return
    origins = {turn.id for turn in foreign}
    stored_items = {item.instance_id: item for item in stored.nodes()}
    mine = {item.instance_id for item in answers.nodes()}
    taken = set(mine)
    kept = [iid for iid, item in stored_items.items() if item.origin in origins]
    queue = list(kept)
    while queue:
        node = queue.pop()
        for edge in stored.edges_into(node):
            source = edge.source
            if source not in kept and source in stored_items:
                if source not in mine:
                    kept.append(source)
                    queue.append(source)
    renamed: dict[str, str] = {}
    for iid in kept:
        if iid in taken:
            renamed[iid] = _free_name(iid, taken)
        taken.add(renamed.get(iid, iid))
    for iid in kept:
        item = copy.deepcopy(stored_items[iid])
        item.instance_id = renamed.get(iid, iid)
        answers.add_node(item)
    for edge in stored.all_edges():
        if edge.target in kept and (edge.source in kept or edge.source in mine):
            edge = copy.deepcopy(edge)
            edge.source = renamed.get(edge.source, edge.source)
            edge.target = renamed.get(edge.target, edge.target)
            answers.add_edge(edge)
    group_ids = {group.id for group in answers.groups}
    for group in stored.groups:
        if group.id not in group_ids and group.nodes and set(group.nodes) <= set(kept):
            group = copy.deepcopy(group)
            group.nodes = [renamed.get(n, n) for n in group.nodes]
            answers.groups.append(group)
    # By time, and within a second as stored, then this session's new turns.
    order = {turn.id: index for index, turn in enumerate(stored.turns)}
    turns = [*answers.turns, *foreign]
    answers.turns = sorted(
        turns,
        key=lambda turn: (turn.at or "", order.get(turn.id, len(order) + turns.index(turn))),
    )


def _free_title(store, user: str, title: str, kind: str = DASHBOARD_KIND) -> str:
    if not store.title_exists(user, title, kind=kind):
        return title
    n = 2
    while store.title_exists(user, f"{title} ({n})", kind=kind):
        n += 1
    return f"{title} ({n})"


def _free_name(name: str, taken: t.Collection[str]) -> str:
    if name not in taken:
        return name
    n = 2
    while f"{name}_{n}" in taken:
        n += 1
    return f"{name}_{n}"


__all__ = ["Exploration", "ExplorationOps", "Mirror"]
