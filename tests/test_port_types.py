"""Tests for port type normalization, subtype rules and component/port aliases."""

import threading
from unittest.mock import Mock

import param
import pytest
from panel.viewable import Viewer

from panel_flowdash import (
    DataflowGraph,
    InputPort,
    OutputPort,
    normalize_port_type,
    port_types_compatible,
    register,
    register_port_type,
)
from panel_flowdash.agent.validation import validate_dashboard
from panel_flowdash.agent.yaml_format import dashboard_from_yaml, dashboard_to_yaml
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import (
    AssetConflictError,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    MemoryAssetStore,
)
from panel_flowdash.component_spec import build_component_spec
from panel_flowdash.editor import FlowDash
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.port_types import _ALIASES, _SUPERTYPES
from panel_flowdash.registry import RegistryEntry, build_registry
from tests._helpers.components import make_spec


@pytest.fixture
def restore_type_registry():
    aliases, supertypes = dict(_ALIASES), {k: set(v) for k, v in _SUPERTYPES.items()}
    yield
    _ALIASES.clear()
    _ALIASES.update(aliases)
    _SUPERTYPES.clear()
    _SUPERTYPES.update(supertypes)


def _connect(source_type, target_type):
    graph = DataflowGraph(
        {
            "src": make_spec("src", outputs=[OutputPort(name="out", type=source_type)]),
            "tgt": make_spec("tgt", inputs=[InputPort(name="inp", type=target_type)]),
        }
    )
    graph.add_node("s", "src")
    graph.add_node("t", "tgt")
    return graph.add_edge("s", "out", "t", "inp")


class TestNormalization:
    @pytest.mark.parametrize(
        ("spellings", "canonical"),
        [
            (["str", "String", "STRING", "Color", "Filename"], "str"),
            (["int", "Integer"], "int"),
            (["float", "Number", "Magnitude"], "number"),
            (["bool", "Boolean", "Event"], "bool"),
            (["list", "List", "ListSelector"], "list"),
            (["dict", "Dict"], "dict"),
            (["date", "Date", "CalendarDate", "datetime"], "date"),
            (["DataFrame", "pd.DataFrame", "pandas.DataFrame"], "dataframe"),
            (["Series", "pd.Series", "pandas.Series"], "series"),
            (["object", "Any", "Parameter", "Selector", "ClassSelector"], "any"),
        ],
    )
    async def test_spellings_normalize_to_one_name(self, spellings, canonical):
        assert {normalize_port_type(s) for s in spellings} == {canonical}

    async def test_untyped_is_none(self):
        assert normalize_port_type(None) is None
        assert normalize_port_type("  ") is None

    async def test_unknown_type_normalizes_to_itself(self):
        assert normalize_port_type("Customer") == "customer"


class TestCompatibility:
    @pytest.mark.parametrize(
        ("source", "target"),
        [
            ("String", "str"),
            ("str", "String"),
            ("Integer", "int"),
            ("Integer", "Number"),
            ("int", "float"),
            ("Number", "float"),
            ("List", "list"),
            ("Dict", "dict"),
            ("Boolean", "bool"),
            ("pd.DataFrame", "DataFrame"),
            ("DataFrame", "pandas.DataFrame"),
            ("Customer", "customer"),
            ("str", "Selector"),
            ("int", "object"),
            ("object", "int"),
            (None, "int"),
            ("int", None),
        ],
    )
    async def test_compatible(self, source, target):
        assert port_types_compatible(source, target)
        assert _connect(source, target) is True

    @pytest.mark.parametrize(
        ("source", "target"),
        [
            ("int", "str"),
            ("Number", "Integer"),
            ("float", "int"),
            ("Boolean", "Integer"),
            ("Boolean", "Number"),
            ("DataFrame", "Series"),
            ("Customer", "Person"),
        ],
    )
    async def test_incompatible(self, source, target):
        assert not port_types_compatible(source, target)
        result = _connect(source, target)
        assert isinstance(result, str) and "Type mismatch" in result

    async def test_viewer_output_connects_to_declared_input(self):
        """Introspected Param names and @register Python names interoperate."""

        class Counter(Viewer):
            name_out = param.String(default="a", metadata={"flowdash": {"output": True}})
            count = param.Integer(default=1, metadata={"flowdash": {"output": True}})

            def __panel__(self):
                return ""

        @register(
            page=False,
            component=True,
            requires=[{"key": "label", "type": "str"}, {"key": "amount", "type": "float"}],
        )
        def show(config):
            return ""

        specs = {
            "counter": build_component_spec(RegistryEntry.from_app(Counter, app_id="t/counter")),
            "show": build_component_spec(RegistryEntry.from_app(show, app_id="t/show")),
        }
        graph = DataflowGraph(specs)
        graph.add_node("c", "counter")
        graph.add_node("s", "show")
        assert graph.add_edge("c", "name_out", "s", "label") is True
        assert graph.add_edge("c", "count", "s", "amount") is True

    async def test_runtime_check_still_rejects_bad_value(self):
        """Statically compatible ports still have each value checked by the input's Parameter."""
        graph = DataflowGraph(
            {
                "src": make_spec("src", outputs=[OutputPort(name="out", type="Selector")]),
                "tgt": make_spec(
                    "tgt",
                    inputs=[
                        InputPort(name="inp", type="Integer", parameter=param.Integer(default=0))
                    ],
                ),
            }
        )
        source = graph.add_node("s", "src")
        source.out = "text"
        graph.add_node("t", "tgt")
        result = graph.add_edge("s", "out", "t", "inp")
        assert isinstance(result, str) and "rejects" in result


class TestRegisterPortType:
    async def test_custom_aliases_and_subtypes(self, restore_type_registry):
        register_port_type("Person")
        register_port_type("Customer", aliases=["crm.Customer"], subtype_of=["Person"])
        register_port_type("VIP", subtype_of=["Customer"])
        assert port_types_compatible("crm.Customer", "Customer")
        assert port_types_compatible("Customer", "Person")
        assert port_types_compatible("VIP", "Person")
        assert not port_types_compatible("Person", "Customer")
        assert _connect("VIP", "person") is True

    async def test_alias_of_another_type_is_refused(self, restore_type_registry):
        with pytest.raises(ValueError, match="already names"):
            register_port_type("Label", aliases=["String"])

    async def test_failed_registration_leaves_no_partial_aliases(self, restore_type_registry):
        from panel_flowdash.port_types import is_registered_port_type

        with pytest.raises(ValueError, match="already names"):
            register_port_type("Foo", aliases=["str"])
        assert not is_registered_port_type("Foo")

        with pytest.raises(ValueError, match="already names"):
            register_port_type("Label", aliases=(a for a in ("labels", "String")))
        assert not is_registered_port_type("Label")
        assert not is_registered_port_type("labels")

    def test_port_types_compatible_safe_with_concurrent_registration(self, restore_type_registry):
        from panel_flowdash import port_types

        register_port_type("DetA", subtype_of=["DetBase"])
        main_thread = threading.current_thread()
        triggered = False
        writer_started = threading.Event()
        writer_done = threading.Event()
        writer_thread: list[threading.Thread] = []
        finished_during_iter = False

        def register_extra():
            writer_started.set()
            register_port_type("DetA", subtype_of=["DetExtra"])
            writer_done.set()

        class TriggeringSet(set):
            def __iter__(self):
                nonlocal triggered, finished_during_iter
                it = super().__iter__()
                for item in it:
                    yield item
                    if not triggered and threading.current_thread() is main_thread:
                        triggered = True
                        t = threading.Thread(target=register_extra)
                        writer_thread.append(t)
                        t.start()
                        assert writer_started.wait(timeout=2)
                        finished_during_iter = writer_done.wait(timeout=0.05)

        port_types._SUPERTYPES["deta"] = TriggeringSet(port_types._SUPERTYPES["deta"])
        try:
            assert not port_types_compatible("DetA", "zzz")
        finally:
            for t in writer_thread:
                t.join(timeout=2)
        assert triggered
        assert not finished_during_iter
        assert writer_done.is_set()

    async def test_any_cannot_be_a_subtype(self, restore_type_registry):
        with pytest.raises(ValueError, match="any"):
            register_port_type("object", subtype_of=["str"])

    async def test_extending_a_builtin(self, restore_type_registry):
        register_port_type("Ticker", subtype_of=["str"])
        assert port_types_compatible("Ticker", "String")
        assert not port_types_compatible("String", "Ticker")


@register(
    page=False,
    component=True,
    provides=[{"key": "symbol", "type": "str"}],
    aliases=["Old/ticker"],
)
def ticker(config):
    return "ticker"


@register(
    page=False,
    component=True,
    requires=[{"key": "symbol", "type": "str"}],
    port_aliases={"ticker": "symbol"},
)
def chart(config):
    return "chart"


class Report(Viewer):
    title = param.String(default="", metadata={"flowdash": {"aliases": ["heading"]}})
    symbol = param.String(default="", metadata={"flowdash": {"aliases": ["ticker"]}})

    def __panel__(self):
        return self.title


register(page=False, component=True, aliases=["Old/report"], config=["title"])(Report)


COMPONENTS = {"New/ticker": ticker, "New/chart": chart, "New/report": Report}


def _editor(*, store=None):
    return FlowDash(
        COMPONENTS,
        store=store,
        notifications=False,
        include_builtin_components=False,
    )


def _old_model():
    return AssetModel(
        asset_id="d",
        user_id="u",
        title="Old names",
        items=[
            AssetItem(instance_id="t1", component_id="Old/ticker"),
            AssetItem(instance_id="c1", component_id="New/chart"),
            AssetItem(instance_id="r1", component_id="Old/report", config={"heading": "Prices"}),
        ],
        edges=[
            AssetEdge(source="t1", source_port="symbol", target="c1", target_port="ticker"),
            AssetEdge(source="t1", source_port="symbol", target="r1", target_port="ticker"),
        ],
    )


class TestAliases:
    def test_startup_migrates_all_asset_kinds_once(self, tmp_path, caplog):
        path = tmp_path / "assets.db"
        store = AssetStore(path)
        for kind in ("dashboard", "report", "chat"):
            model = _old_model()
            model.kind = model.asset_id = kind
            model.items.append(AssetItem("missing", "Unknown/chart"))
            model.edges.append(AssetEdge("t1", "symbol", "missing", "ticker"))
            if kind == "report":
                model.report = {"blocks": [{"node": "r1"}]}
            store.save_asset(model)
        before = store.all_assets()
        params = dict(registry={}, component_libraries=[f"{__name__}:COMPONENTS"])
        with caplog.at_level("INFO", logger="panel_flowdash"):
            FlowDashApp.build_routes(store=store, **params)
        for old in before:
            saved = store.get_asset(old.asset_id)
            assert saved.revision == old.revision + 1
            old.revision = saved.revision
            old.items[0].component_id = "New/ticker"
            old.items[2].component_id = "New/report"
            old.edges[0].target_port = old.edges[1].target_port = "symbol"
            assert saved == old
        assert "Migrated component aliases in 3 assets" in caplog.text
        store.close()
        reopened = AssetStore(path)
        FlowDashApp.build_routes(store=reopened, **params)
        assert all(reopened.get_asset(m.asset_id) == m for m in before)
        reopened.close()

    async def test_embedded_sessions_scan_a_file_only_once(self, tmp_path, monkeypatch):
        path = tmp_path / "assets.db"
        first = AssetStore(path)
        first.save_asset(_old_model())
        _editor(store=first)
        assert first.get_asset("d").items[0].component_id == "New/ticker"
        first.close()

        second = AssetStore(path)
        listing = Mock(wraps=second.all_assets)
        monkeypatch.setattr(second, "all_assets", listing)
        _editor(store=second)
        listing.assert_not_called()

        monkeypatch.setitem(chart.__panel_app_metadata__.port_aliases, "code", "symbol")
        revision = second.get_asset("d").revision
        _editor(store=second)
        listing.assert_called_once()
        assert second.get_asset("d").revision == revision
        second.close()

    async def test_distinct_in_memory_databases_each_migrate(self):
        for _ in range(2):
            store = AssetStore(":memory:")
            store.save_asset(_old_model())
            _editor(store=store)
            assert store.get_asset("d").items[0].component_id == "New/ticker"
            store.close()

    async def test_read_only_folder_is_not_scanned_for_migration(
        self, tmp_path, caplog, monkeypatch
    ):
        JSONFolderAssetStore(tmp_path).save_asset(_old_model())
        store = JSONFolderAssetStore(tmp_path, read_only=True)
        listing = Mock(wraps=store.all_assets)
        monkeypatch.setattr(store, "all_assets", listing)
        _editor(store=store)
        assert not [record for record in caplog.records if record.levelname == "ERROR"]
        listing.assert_not_called()
        assert store.get_asset("d").items[0].component_id == "Old/ticker"

    async def test_migration_skips_conflicts_and_summarizes_denied_saves(
        self, caplog, monkeypatch
    ):
        store = MemoryAssetStore()
        for asset_id in ("denied1", "denied2", "conflict", "ok"):
            model = _old_model()
            model.asset_id = asset_id
            store.save_asset(model)
        save = store.save_asset

        def refuse_save(model):
            if model.asset_id == "conflict":
                raise AssetConflictError(model.asset_id, 1, 2)
            if model.asset_id.startswith("denied"):
                raise PermissionError
            save(model)

        monkeypatch.setattr(store, "save_asset", refuse_save)
        with caplog.at_level("WARNING", logger="panel_flowdash"):
            _editor(store=store)
        assert store.get_asset("ok").items[0].component_id == "New/ticker"
        assert caplog.messages == ["Skipped alias migration for 2 assets: permission denied"]

    def test_bad_asset_does_not_stop_migration(self, caplog):
        store = MemoryAssetStore()
        good = _old_model()
        bad = _old_model()
        bad.asset_id = "broken"
        bad.edges[0].target_port = []
        store.save_asset(bad)
        store.save_asset(good)
        FlowDashApp.build_routes(
            registry={}, store=store, component_libraries=[f"{__name__}:COMPONENTS"]
        )
        assert "broken" in caplog.text
        assert store.get_asset("broken").revision == bad.revision
        assert store.get_asset("d").items[0].component_id == "New/ticker"

    def test_cached_spec_keeps_its_own_aliases(self):
        entry = RegistryEntry.from_app(ticker, app_id="New/ticker")
        spec = build_component_spec(entry)
        assert spec.aliases == entry.metadata.aliases
        assert spec.aliases is not entry.metadata.aliases

    def test_validation_and_yaml_use_aliases_from_specs(self):
        specs = {
            cid: build_component_spec(RegistryEntry.from_app(app, app_id=cid))
            for cid, app in COMPONENTS.items()
        }
        text = dashboard_to_yaml(_old_model())
        assert validate_dashboard(text, specs) == []
        data = dashboard_from_yaml(text, specs=specs)
        assert [item["component_id"] for item in data["items"]] == list(COMPONENTS)
        assert [edge["target_port"] for edge in data["edges"]] == ["symbol", "symbol"]

    async def test_import_normalizes_the_model_before_saving(self):
        model = _editor().import_dashboard(dashboard_to_yaml(_old_model()), keep_turns=True)
        assert [item.component_id for item in model.items] == list(COMPONENTS)
        assert [edge.target_port for edge in model.edges] == ["symbol", "symbol"]

    async def test_saved_dashboard_with_old_names_loads(self):
        editor = _editor()
        editor.load_model(_old_model())

        saved = editor.to_model()
        assert [(i.instance_id, i.component_id) for i in saved.items] == [
            ("t1", "New/ticker"),
            ("c1", "New/chart"),
            ("r1", "New/report"),
        ]
        assert [(e.source_port, e.target, e.target_port) for e in saved.edges] == [
            ("symbol", "c1", "symbol"),
            ("symbol", "r1", "symbol"),
        ]
        assert saved.items[2].config == {"title": "Prices"}

    async def test_restoring_a_version_with_old_port_names_wires_like_loading(self):
        editor = _editor()
        editor.load_model(_old_model())
        editor.remove_component("c1")
        editor.disconnect("t1", "symbol", "r1", "symbol")
        old = _old_model()
        old.items[0].x = 300
        connect = editor._connect_saved
        connected = []
        editor._connect_saved = lambda edge: connected.append(edge.target) or connect(edge)
        editor._restore_version(dashboard_to_yaml(old))

        assert sorted(connected) == ["c1", "r1"]
        assert editor._unresolved_edges == []
        saved = editor.to_model()
        assert [i.instance_id for i in saved.items] == ["t1", "c1", "r1"]
        assert saved.items[0].x == 300
        assert [(e.source_port, e.target, e.target_port) for e in saved.edges] == [
            ("symbol", "c1", "symbol"),
            ("symbol", "r1", "symbol"),
        ]

    async def test_alias_never_shadows_a_registered_id(self):
        @register(page=False, component=True, aliases=["New/chart"])
        def other(config):
            return "other"

        editor = FlowDash(
            {"New/chart": chart, "New/other": other},
            notifications=False,
            include_builtin_components=False,
        )
        assert editor._resolve_component_id("New/chart") == "New/chart"

    async def test_live_port_name_wins_over_alias(self):
        spec = build_component_spec(
            RegistryEntry.from_app(
                register(
                    page=False,
                    component=True,
                    requires=["a", "b"],
                    port_aliases={"a": "b"},
                )(lambda config: ""),
                app_id="t/x",
            )
        )
        assert spec.resolve_name("a") == "a"

    async def test_load_imports_component_by_alias(self, tmp_path):
        section = tmp_path / "Renamed"
        section.mkdir()
        (section / "picker.py").write_text(
            "from panel_flowdash import register\n"
            "@register(page=False, component=True, aliases=['Legacy/picker'],\n"
            "          provides=[{'key': 'value', 'type': 'str'}])\n"
            "def app(config):\n"
            "    return 'picker'\n"
        )
        registry = build_registry(tmp_path)
        assert registry["Renamed/picker"].metadata.aliases == ["Legacy/picker"]
        editor = FlowDash(tmp_path, notifications=False, include_builtin_components=False)
        editor.load_model(
            AssetModel(
                asset_id="d",
                user_id="u",
                title="t",
                items=[AssetItem(instance_id="p1", component_id="Legacy/picker")],
            )
        )
        assert [i.component_id for i in editor.to_model().items] == ["Renamed/picker"]

    async def test_malformed_scanned_port_aliases_are_ignored(self, tmp_path):
        section = tmp_path / "Bad"
        section.mkdir()
        (section / "thing.py").write_text(
            "from panel_flowdash import register\n"
            "@register(page=False, component=True, port_aliases=['a'])\n"
            "def app(config):\n"
            "    return ''\n"
        )
        assert build_registry(tmp_path)["Bad/thing"].metadata.port_aliases == {}

    async def test_register_rejects_malformed_port_aliases(self):
        with pytest.raises(TypeError, match="port_aliases"):
            register(component=True, port_aliases=["a"])
