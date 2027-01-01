"""Unit tests for AssetModel node/edge accessors and guard against direct .items/.edges access."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from panel_flowdash.asset_store import (
    AssetEdge,
    AssetItem,
    AssetModel,
    default_node_uid,
)
from panel_flowdash.lineage import _downstream
from panel_flowdash.standalone_report import with_upstream

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "panel_flowdash"

# Persistence layer and YAML codec are allowed to access AssetModel.items / .edges directly.
EXEMPT_FILES = frozenset(
    {
        "asset_store.py",
        "json_store.py",
        "sql_store.py",
        "agent/yaml_format.py",
    }
)

# Non-AssetModel objects that legitimately expose an `.edges` attribute (live graph / ReactFlow).
_GRAPH_EDGE_SUFFIXES = ("._dataflow_graph", ".graph", "._flow")
_GRAPH_EDGE_NAMES = frozenset({"graph", "flow"})

# Non-AssetModel `.items` / `.edges` expressions in src/, mapped by relative file path.
# Every entry is a widget, menu, CopyResult, or dataclass attribute, never an AssetModel.
NON_MODEL_ALLOWLIST: dict[str, frozenset[str]] = {
    "admin/page.py": frozenset({"menu.items"}),
    "admin/wizard.py": frozenset({"self._stepper.items"}),
    "agent/exploration.py": frozenset({"copied.items", "copied.edges"}),
    "agent/session.py": frozenset({"state.items"}),
    "app.py": frozenset({"self._menu_list.items", "self._menu_bar.items"}),
    "decisions.py": frozenset({"request.items"}),
    "editor.py": frozenset({"self._palette.items", "copied.items", "copied.edges"}),
    "explore.py": frozenset({"state.items", "self.outline.items"}),
    "graph_ops.py": frozenset({"copied.items"}),
    "export/build.py": frozenset({"self.items"}),
    "model_node.py": frozenset({"plan.items"}),
    "project_archive.py": frozenset({"copied.items", "copied.edges"}),
    "sidebar.py": frozenset({"self.items"}),
    "standalone_report.py": frozenset({"copied.items", "copied.edges"}),
    "ui/add_to_menu.py": frozenset({"self.items"}),
    "ui/breadcrumb.py": frozenset({"self._widget.items"}),
    "ui/chat_steps.py": frozenset({"self.state.items"}),
    "ui/chat_page.py": frozenset({"self.items", "self.list.items"}),
    "ui/command_palette.py": frozenset({"self.items"}),
    "ui/global_filters.py": frozenset({"self._add.items"}),
    "ui/home.py": frozenset({"self._suggestion_list.items", "self._recent.items"}),
    "ui/inspector.py": frozenset({"copied.items", "tab_menu.items"}),
    "ui/launcher.py": frozenset({"copied.items", "copied.edges"}),
    "ui/palette.py": frozenset({"self.items", "other.items", "self.menu.items"}),
    "ui/report_editing.py": frozenset(
        {"self.value_list.items", "self.node_list.items", "self.group_list.items"}
    ),
    "ui/report_view.py": frozenset(
        {
            "self._contents.items",
            "self._contents_chip.items",
            "item.menu.items",
            "self._meta.items",
        }
    ),
    "ui/settings_dialog.py": frozenset({"self._nav.items"}),
    "ui/shell.py": frozenset(
        {
            "section.items",
            "self._nav_list.items",
            "self.rail.items",
            "admin.items",
            "seg.items",
            "segment.items",
        }
    ),
    "ui/source_chip.py": frozenset({"self.menu.items"}),
}


def _is_graph_edges(node: ast.Attribute) -> bool:
    if node.attr != "edges":
        return False
    receiver = ast.unparse(node.value)
    return receiver in _GRAPH_EDGE_NAMES or receiver.endswith(_GRAPH_EDGE_SUFFIXES)


def _is_replace_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "replace"
    if isinstance(func, ast.Attribute):
        return func.attr == "replace"
    return False


def _scan_source(text: str, rel_path: str) -> tuple[list[tuple[int, str]], set[str]]:
    """Return ``(violations, matched_allowlist_exprs)`` for *text* at *rel_path*."""
    tree = ast.parse(text, filename=rel_path)
    call_funcs = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    allowed = NON_MODEL_ALLOWLIST.get(rel_path, frozenset())
    violations: list[tuple[int, str]] = []
    matched: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in ("items", "edges"):
            if node.attr == "items" and id(node) in call_funcs:
                continue
            if _is_graph_edges(node):
                continue
            expr = ast.unparse(node)
            if expr in allowed:
                matched.add(expr)
            else:
                violations.append((node.lineno, expr))
        elif isinstance(node, ast.Call) and _is_replace_call(node):
            target = ast.unparse(node.args[0]) if node.args else "..."
            func_expr = ast.unparse(node.func)
            for kw in node.keywords:
                if kw.arg not in ("items", "edges"):
                    continue
                expr = f"{func_expr}({target}, {kw.arg}=...)"
                if expr in allowed:
                    matched.add(expr)
                else:
                    violations.append((node.lineno, expr))
    violations.sort()
    return violations, matched


def _sample_model() -> AssetModel:
    return AssetModel(
        asset_id="dash-1",
        user_id="alice",
        title="Sales",
        items=[
            AssetItem(instance_id="src", component_id="Table", uid="uid-src"),
            AssetItem(instance_id="flt", component_id="Filter", uid="uid-flt"),
            AssetItem(instance_id="agg", component_id="GroupBy", uid="uid-agg"),
            AssetItem(instance_id="chart", component_id="Chart", uid="uid-chart"),
            AssetItem(instance_id="kpi", component_id="KPI", uid="uid-kpi"),
            AssetItem(instance_id="note", component_id="Markdown", uid="uid-note"),
        ],
        edges=[
            AssetEdge("src", "data", "flt", "data"),
            AssetEdge("flt", "data", "agg", "data"),
            AssetEdge("agg", "data", "chart", "data"),
            AssetEdge("flt", "data", "kpi", "data"),
        ],
    )


class TestAssetModelAccessors:
    def test_nodes_returns_shallow_copy_in_order(self):
        model = _sample_model()
        nodes = model.nodes()
        assert [n.instance_id for n in nodes] == ["src", "flt", "agg", "chart", "kpi", "note"]
        nodes.pop()
        assert len(model.nodes()) == 6

    def test_node_lookup_by_instance_id(self):
        model = _sample_model()
        item = model.node("agg")
        assert item is not None
        assert item.component_id == "GroupBy"
        assert model.node("missing") is None

    def test_node_by_uid_lookup(self):
        model = _sample_model()
        item = model.node_by_uid("uid-chart")
        assert item is not None
        assert item.instance_id == "chart"
        assert model.node_by_uid("uid-missing") is None

    def test_all_edges_and_incident_edges(self):
        model = _sample_model()
        edges = model.all_edges()
        assert len(edges) == 4
        edges.clear()
        assert len(model.all_edges()) == 4

        assert [(e.source, e.target) for e in model.edges_into("flt")] == [("src", "flt")]
        assert [(e.source, e.target) for e in model.edges_from("flt")] == [
            ("flt", "agg"),
            ("flt", "kpi"),
        ]
        assert model.edges_into("src") == []
        assert model.edges_from("chart") == []
        assert model.edges_into("missing") == []
        assert model.edges_from("missing") == []

    def test_upstream_single_and_multiple_ids(self):
        model = _sample_model()
        assert model.upstream("chart") == {"src", "flt", "agg", "chart"}
        assert model.upstream(["kpi", "note"]) == {"src", "flt", "kpi", "note"}
        assert model.upstream("src") == {"src"}
        assert model.upstream(()) == set()
        assert with_upstream(model, {"chart"}) == model.upstream("chart")

    def test_downstream_single_and_multiple_ids(self):
        model = _sample_model()
        assert model.downstream("src") == {"src", "flt", "agg", "chart", "kpi"}
        assert model.downstream(["agg", "note"]) == {"agg", "chart", "note"}
        assert model.downstream("chart") == {"chart"}
        assert model.downstream(()) == set()
        assert _downstream(model, ["src"]) == ["src", "flt", "agg", "chart", "kpi"]

    def test_upstream_and_downstream_terminate_on_cycles(self):
        model = AssetModel(
            asset_id="cyc",
            user_id="alice",
            title="Cycle",
            items=[
                AssetItem("a", "C"),
                AssetItem("b", "C"),
                AssetItem("c", "C"),
            ],
            edges=[
                AssetEdge("a", "out", "b", "in"),
                AssetEdge("b", "out", "c", "in"),
                AssetEdge("c", "out", "a", "in"),
            ],
        )
        assert model.upstream("a") == {"a", "b", "c"}
        assert model.downstream("b") == {"a", "b", "c"}

    def test_add_node_appends_sets_fallback_uid_and_rejects_duplicate(self):
        model = _sample_model()
        added = AssetItem(instance_id="extra", component_id="Text", uid="")
        result = model.add_node(added)
        assert result is added
        assert model.node("extra") is added
        assert added.uid == default_node_uid("dash-1", "extra")
        assert model.node_by_uid(added.uid) is added

        with pytest.raises(ValueError, match="already exists"):
            model.add_node(AssetItem(instance_id="extra", component_id="Text"))

    def test_remove_node_strips_incident_edges(self):
        model = _sample_model()
        removed = model.remove_node("flt")
        assert removed is not None
        assert removed.instance_id == "flt"
        assert model.node("flt") is None
        assert model.edges_into("flt") == []
        assert model.edges_from("flt") == []
        assert [(e.source, e.target) for e in model.all_edges()] == [("agg", "chart")]
        assert model.remove_node("flt") is None

        # Legacy duplicate instance_ids keep incident edges until the last copy is removed.
        dup_model = _sample_model()
        dup_copy = AssetItem("flt", "Filter", uid="uid-flt-dup")
        dup_model.items.append(dup_copy)
        first_removed = dup_model.remove_node("flt")
        assert first_removed is not None
        assert first_removed.uid == "uid-flt"
        assert dup_model.node("flt") is dup_copy
        assert len(dup_model.edges_into("flt")) == 1
        assert len(dup_model.edges_from("flt")) == 2
        second_removed = dup_model.remove_node("flt")
        assert second_removed is dup_copy
        assert dup_model.node("flt") is None
        assert dup_model.edges_into("flt") == []
        assert dup_model.edges_from("flt") == []
        assert [(e.source, e.target) for e in dup_model.all_edges()] == [("agg", "chart")]

    def test_replace_nodes_with_and_without_edges(self):
        model = _sample_model()
        new_item = AssetItem(instance_id="only", component_id="Text", uid="")
        model.replace_nodes([new_item])
        assert [n.instance_id for n in model.nodes()] == ["only"]
        assert new_item.uid == default_node_uid("dash-1", "only")
        # Leaving edges=None keeps existing edges untouched.
        assert len(model.all_edges()) == 4

        replacement_edge = AssetEdge("only", "out", "only", "in")
        model.replace_nodes([new_item], [replacement_edge])
        assert model.all_edges() == [replacement_edge]

    def test_add_and_remove_edge(self):
        model = _sample_model()
        edge = AssetEdge("src", "data", "note", "text")
        other = AssetEdge("src", "meta", "note", "subtitle")
        assert model.add_edge(edge) is edge
        assert model.add_edge(other) is other
        assert model.edges_into("note") == [edge, other]
        assert model.remove_edge("src", "data", "note", "text") is True
        assert model.edges_into("note") == [other]
        assert model.remove_edge("src", "data", "note", "text") is False
        assert model.remove_edge("src", "meta", "note", "subtitle") is True
        assert model.edges_into("note") == []

    def test_items_and_edges_attributes_remain_for_serialization(self):
        model = _sample_model()
        data = model.to_dict()
        restored = AssetModel.from_dict(data)
        assert [n.instance_id for n in restored.nodes()] == [n.instance_id for n in model.nodes()]
        assert restored.all_edges() == model.all_edges()
        assert restored.items == model.items
        assert restored.edges == model.edges


class TestNoDirectModelAccessGuard:
    def test_src_outside_stores_and_yaml_uses_model_accessors(self):
        all_violations: list[str] = []
        matched_by_file: dict[str, set[str]] = {}
        for path in sorted(SRC_ROOT.rglob("*.py")):
            rel = path.relative_to(SRC_ROOT).as_posix()
            if rel in EXEMPT_FILES:
                continue
            violations, matched = _scan_source(path.read_text(encoding="utf-8"), rel)
            if matched:
                matched_by_file[rel] = matched
            for lineno, expr in violations:
                all_violations.append(f"  {rel}:{lineno}: {expr}")
        assert not all_violations, (
            "Direct .items / .edges access found in src/ outside asset_store.py, the stores, "
            "and agent/yaml_format.py. Use AssetModel accessors (nodes(), node(), node_by_uid(), "
            "all_edges(), edges_into(), edges_from(), upstream(), downstream(), add_node(), "
            "remove_node(), replace_nodes(), add_edge(), remove_edge()) instead, or add non-model "
            "widget/dataclass expressions to NON_MODEL_ALLOWLIST in tests/test_node_accessors.py:\n"
            + "\n".join(all_violations)
        )

        stale: list[str] = []
        for rel, allowed_exprs in sorted(NON_MODEL_ALLOWLIST.items()):
            seen = matched_by_file.get(rel, set())
            for expr in sorted(allowed_exprs - seen):
                stale.append(f"  {rel}: {expr}")
        assert not stale, (
            "Remove stale entries from NON_MODEL_ALLOWLIST in tests/test_node_accessors.py:\n"
            + "\n".join(stale)
        )

    @pytest.mark.parametrize(
        "snippet, expected",
        [
            ("def f(model): return model.items\n", [(1, "model.items")]),
            ("def f(model): return model.edges\n", [(1, "model.edges")]),
            ("def f(a): a.items = []\n", [(1, "a.items")]),
            ("def f(a): a.edges.append(e)\n", [(1, "a.edges")]),
            ("def f(d): return list(d.items())\n", []),
            ("def f(editor): return editor._dataflow_graph.edges\n", []),
            ("def f(editor): return editor.graph.edges\n", []),
            ("def f(editor): return editor._flow.edges\n", []),
            (
                "def f(model): return dataclasses.replace(model, items=[])\n",
                [(1, "dataclasses.replace(model, items=...)")],
            ),
            (
                "def f(model): return dataclasses.replace(model, items=[], edges=[])\n",
                [
                    (1, "dataclasses.replace(model, edges=...)"),
                    (1, "dataclasses.replace(model, items=...)"),
                ],
            ),
            (
                "def f(model): return replace(model, edges=[])\n",
                [(1, "replace(model, edges=...)")],
            ),
            ("def f(model): return dataclasses.replace(model, title='New')\n", []),
            ("def f(admin): return admin._replace(path=None, items=None)\n", []),
        ],
    )
    def test_guard_scanner_flags_direct_access_and_allows_dict_and_graph(self, snippet, expected):
        violations, _ = _scan_source(snippet, "example.py")
        assert violations == expected
