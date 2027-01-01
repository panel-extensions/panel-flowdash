"""A `reading_once` block reads each asset, listing and comments document from the store once."""

import asyncio
import collections
import contextvars
import importlib
import threading

import panel as pn
import pytest
from bokeh.document import Document
from panel.io.state import set_curdoc

from panel_flowdash import JSONFolderAssetStore, MemoryAssetStore
from panel_flowdash.asset_store import (
    READING_METHODS,
    WRITING_METHODS,
    AssetStore,
    BaseAssetStore,
    reading_once,
)
from panel_flowdash.auth import Permission
from tests._helpers.fakes import FakeLocation


@pytest.fixture
def location():
    with set_curdoc(Document()):
        previous, pn.state._location = pn.state._location, FakeLocation()
        try:
            yield pn.state.location
        finally:
            pn.state._location = previous


@pytest.fixture
def store(tmp_path):
    store = AssetStore(tmp_path / "assets.db")
    yield store
    store.close()


@pytest.fixture
def statements(store):
    seen = []
    store._connection().set_trace_callback(seen.append)
    return seen


def _selects(statements):
    return [s for s in statements if s.lstrip().upper().startswith("SELECT")]


def test_reads_in_a_block_go_to_the_store_once(store, statements):
    model = store.create_asset("ana", "Fleet")
    statements.clear()
    with reading_once():
        for _ in range(3):
            assert store.get_asset(model.asset_id).title == "Fleet"
            assert [m.asset_id for m in store.all_assets("dashboard")] == [model.asset_id]
            assert store.load_comments(model.asset_id) == {}
    assert len(_selects(statements)) == 3
    statements.clear()
    store.get_asset(model.asset_id)
    store.get_asset(model.asset_id)
    assert len(_selects(statements)) == 2


def test_assets_and_comments_read_in_a_block_are_private_copies(store):
    model = store.create_asset("ana", "Fleet")
    with reading_once():
        first = store.get_asset(model.asset_id)
        first.title = "Changed"
        store.load_comments(model.asset_id)["threads"] = ["changed"]
        assert store.get_asset(model.asset_id).title == "Fleet"
        assert store.load_comments(model.asset_id) == {}


@pytest.mark.parametrize("write", ["rename", "comment", "save", "permission"])
def test_a_write_in_a_block_is_read_back(store, write):
    model = store.create_asset("ana", "Fleet")
    with reading_once():
        store.get_asset(model.asset_id)
        store.load_comments(model.asset_id)
        if write == "rename":
            store.rename_asset("ana", model.asset_id, "Renamed")
            assert store.get_asset(model.asset_id).title == "Renamed"
        elif write == "comment":
            store.update_comments(model.asset_id, lambda doc: {**doc, "threads": []})
            assert store.load_comments(model.asset_id) == {"threads": []}
        elif write == "save":
            saved = store.get_asset(model.asset_id)
            saved.title = "Saved"
            store.save_asset(saved)
            assert store.get_asset(model.asset_id).title == "Saved"
        else:
            permission = Permission(allow_users=frozenset({"bob"}))
            assert store.set_permission(model.asset_id, permission)
            assert store.get_asset(model.asset_id).permission == permission


def test_a_store_written_elsewhere_in_the_block_is_read_back(store, tmp_path):
    model = store.create_asset("ana", "Fleet")
    other = AssetStore(tmp_path / "assets.db")
    try:
        with reading_once():
            store.get_asset(model.asset_id)
            other.rename_asset("ana", model.asset_id, "Renamed")
            assert store.get_asset(model.asset_id).title == "Renamed"
    finally:
        other.close()


def test_creating_an_asset_in_a_block_is_read_back(tmp_path):
    store = JSONFolderAssetStore(tmp_path / "dashboards")
    with reading_once():
        assert store.all_assets() == []
        model = store.create_asset("ana", "Fleet")
        assert [m.asset_id for m in store.all_assets()] == [model.asset_id]


def test_importing_an_asset_in_a_block_is_read_back(sql_database):
    from panel_flowdash.sql_store import SQLAssetStore

    model = MemoryAssetStore().create_asset("ana", "Fleet")
    store = SQLAssetStore(sql_database)
    with reading_once():
        assert store.get_asset(model.asset_id) is None
        assert store.import_asset(model)
        assert store.get_asset(model.asset_id).title == "Fleet"


#: Name prefixes of store methods that write, by the stores' naming.
_WRITE_PREFIXES = (
    "create_", "import_", "save_", "delete_", "rename_", "set_", "update_",
    "append_", "replace_", "rewrite_", "move", "_restore_",
)  # fmt: skip


def _store_classes():
    importlib.import_module("panel_flowdash.object_store")
    importlib.import_module("panel_flowdash.routing_store")
    with_sql = pytest.importorskip("panel_flowdash.sql_store")
    classes, todo = set(), [BaseAssetStore]
    while todo:
        cls = todo.pop()
        classes.add(cls)
        todo.extend(cls.__subclasses__())
    assert with_sql.SQLAssetStore in classes
    return sorted(classes, key=lambda c: (c.__module__, c.__qualname__))


def test_every_store_write_forgets_the_reads_a_block_kept():
    unwrapped = [
        f"{cls.__qualname__}.{name}"
        for cls in _store_classes()
        if cls.__module__.startswith("panel_flowdash.")
        for name, method in vars(cls).items()
        if callable(method)
        and name.startswith(_WRITE_PREFIXES)
        and name not in READING_METHODS
        and not getattr(method, "_flowdash_forgets_reads", False)
        and not name.startswith(("save_dashboard", "delete_dashboard"))
    ]
    assert unwrapped == []
    assert all(n not in READING_METHODS for n in WRITING_METHODS)


class PausingStore(MemoryAssetStore):
    """Pauses reads on other threads between reading an asset and handing it back."""

    def __init__(self):
        super().__init__()
        self.read, self.written = threading.Event(), threading.Event()

    def _load_any(self, asset_id):
        result = super()._load_any(asset_id)
        if threading.current_thread() is not threading.main_thread():
            self.read.set()
            self.written.wait(10)
        return result


def test_a_read_that_overlapped_a_write_is_not_kept():
    store = PausingStore()
    model = store.create_asset("ana", "Old")
    with reading_once():
        reader = threading.Thread(
            target=contextvars.copy_context().run, args=(store.get_asset, model.asset_id)
        )
        reader.start()
        assert store.read.wait(10)
        store.rename_asset("ana", model.asset_id, "New")
        store.written.set()
        reader.join(10)
        assert store.get_asset(model.asset_id).title == "New"


def test_work_the_block_started_reads_the_store_once_it_ended(store, statements):
    model = store.create_asset("ana", "Fleet")
    later = threading.Event()
    titles = []

    async def outlive():
        await asyncio.to_thread(later.wait)
        titles.append(store.get_asset(model.asset_id).title)

    async def load():
        with reading_once():
            store.get_asset(model.asset_id)
            task = asyncio.create_task(outlive())
        store.rename_asset("ana", model.asset_id, "Renamed")
        later.set()
        await task

    asyncio.run(load())
    assert titles == ["Renamed"]


def test_a_block_in_work_an_ended_block_started_reads_once(store, statements):
    model = store.create_asset("ana", "Fleet")
    later = threading.Event()
    selects = []

    async def own_block():
        await asyncio.to_thread(later.wait)
        statements.clear()
        with reading_once():
            store.get_asset(model.asset_id)
            store.get_asset(model.asset_id)
        selects.append(len(_selects(statements)))

    async def load():
        with reading_once():
            task = asyncio.create_task(own_block())
        later.set()
        await task

    asyncio.run(load())
    assert selects == [1]


class CountingStore(MemoryAssetStore):
    def __init__(self):
        super().__init__()
        self.reads = collections.Counter()

    def _load_any(self, asset_id):
        self.reads["_load_any", asset_id] += 1
        return super()._load_any(asset_id)

    def _all_assets(self):
        self.reads["_all_assets"] += 1
        return super()._all_assets()

    def load_comments(self, asset_id):
        self.reads["load_comments", asset_id] += 1
        return super().load_comments(asset_id)


def test_opening_a_dashboard_reads_each_thing_once(tmp_path, location):
    from panel_flowdash.app import FlowDashApp

    store = CountingStore()
    app = FlowDashApp(project_dir=tmp_path, store=store)
    model = store.create_asset(app._user_id, "Fleet")
    location.pathname = f"/asset/{model.asset_id}"
    store.reads.clear()
    asyncio.run(app._load_page_layout())
    assert app._current_dashboard.asset_id == model.asset_id
    assert store.reads["_load_any", model.asset_id] == 1
    assert store.reads["load_comments", model.asset_id] == 1
    assert store.reads["_all_assets"] == 1
