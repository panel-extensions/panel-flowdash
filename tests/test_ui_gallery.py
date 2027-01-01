"""Tests for the component gallery at /components."""

import sys

import panel as pn
import param
import pytest

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import ASSET_ROUTE_PREFIX, COMPONENTS_ROUTE, FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND, DASHBOARD_KIND, REPORT_KIND
from panel_flowdash.auth import Permission
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.gallery import (
    ROLE_FILTERS,
    ComponentGallery,
    DashboardRef,
    GalleryEntry,
    GalleryPort,
    entry_payload,
    gallery_entry,
    usage_index,
)
from panel_flowdash.ui.palette import palette_entry
from panel_flowdash.ui.roles import component_role
from panel_flowdash.widgets import BUILTIN_COMPONENTS
from tests._helpers.fakes import FakeLocation

SOURCE = "Test/source"
FILTER = "Test/filter"
CHART = "Test/chart"
LEDGER = "Test/ledger"
NOTES = "Test/notes"
SELECT = "Widgets/Select"


@register(
    page=False,
    component=True,
    title="Turbines",
    description="Loads the turbine table.",
    provides=[{"key": "table", "type": "DataFrame"}],
)
def source(config):
    return "source"


@register(
    page=False,
    component=True,
    title="State Filter",
    description="Keeps one state.",
    tags=["geo"],
    aliases=["Old/filter"],
    requires=[{"key": "table", "type": "DataFrame", "label": "The turbines"}],
    provides=[{"key": "filtered", "type": "DataFrame"}],
)
def state_filter(config):
    return "filter"


@register(
    page=True,
    component=True,
    title="Capacity <Chart>",
    requires=[{"key": "filtered", "type": "DataFrame", "required": False}],
)
def chart(config):
    return "chart"


@register(page=False, component=True, title="Ledger", allow_groups=["finance"])
def ledger(config):
    return "ledger"


@register(page=False, component=True, title="Notes")
class Notes(pn.viewable.Viewer):
    """Free text notes.

    Second paragraph, not shown.
    """

    text = param.String(default="")

    def __panel__(self):
        return pn.pane.Markdown(self.text)


REGISTRY = normalize_components(
    {SOURCE: source, FILTER: state_filter, CHART: chart, LEDGER: ledger, NOTES: Notes}
)


def _seed(store, owner, title, components, kind=DASHBOARD_KIND, **kwargs):
    model = store.create_asset(owner, title, kind=kind)
    model.items = [
        AssetItem(instance_id=f"n{i}", component_id=cid) for i, cid in enumerate(components)
    ]
    for key, value in kwargs.items():
        setattr(model, key, value)
    store.save_asset(model)
    return model


@pytest.fixture
async def app(store):
    previous = pn.state._location
    pn.state._location = FakeLocation(pathname=COMPONENTS_ROUTE)
    try:
        instance = FlowDashApp(registry=REGISTRY, store=store, notifications=False)
        yield instance
    finally:
        pn.state._location = previous


def _gallery(app):
    gallery = ComponentGallery(app)
    return gallery


def _search(entry):
    return entry_payload(entry)["search"]


class TestRoles:
    def test_ports_decide_the_role(self):
        entries = {cid: gallery_entry(REGISTRY[cid]) for cid in (SOURCE, FILTER, CHART)}
        assert {cid: e.role for cid, e in entries.items()} == {
            SOURCE: "source",
            FILTER: "transform",
            CHART: "view",
        }

    def test_undeclared_ports_are_unknown_until_imported(self):
        assert gallery_entry(REGISTRY[NOTES]).role == "other"

    @pytest.mark.parametrize(("tag", "role"), [("Data source", "source"), ("widget", "widget")])
    def test_a_role_tag_wins(self, tag, role):
        @register(page=False, component=True, tags=[tag], requires=["a"], provides=["b"])
        def tagged(config):
            return ""

        entry = normalize_components({"T/tagged": tagged})["T/tagged"]
        assert component_role(entry, ["a"], ["b"]) == role

    def test_palette_and_launcher_agree(self):
        from panel_flowdash.component_spec import build_component_spec
        from panel_flowdash.ui.launcher import component_icon
        from panel_flowdash.ui.roles import ROLE_ICONS

        # The launcher reads the spec cached on the entry once a component is
        # imported, so check a fresh registry before and after importing.
        registry = normalize_components({cid: entry.app for cid, entry in REGISTRY.items()})
        for imported in (False, True):
            for entry in registry.values():
                spec = build_component_spec(entry) if imported else None
                assert (entry.spec is not None) == imported, entry.app_id
                role = gallery_entry(entry, spec).role
                assert palette_entry(entry, spec).role == role, entry.app_id
                expected = None if role == "other" else ROLE_ICONS[role]
                assert component_icon(entry) == expected, entry.app_id

    async def test_builtin_widgets_are_widgets(self, app):
        gallery = _gallery(app)
        entry = next(e for e in gallery.entries if e.component_id == SELECT)
        assert entry.role == "widget"
        assert entry.builtin
        assert entry.usage == "Built in"


class TestEntries:
    def test_search_text_holds_title_description_tags_and_ports_lowercased(self):
        # The page matches every word of a search against this text.
        search = _search(gallery_entry(REGISTRY[FILTER]))
        assert search == search.lower()
        for word in ("state", "one", "geo", "filtered", "dataframe", "turbines"):
            assert word in search, word
        assert "ledger" not in search
        # The admin's component list matches through the same text.
        entry = gallery_entry(REGISTRY[FILTER])
        assert entry.matches("one STATE") and entry.matches("")
        assert not entry.matches("state ledger")

    def test_input_types_are_canonical_and_inputs_only(self):
        assert entry_payload(gallery_entry(REGISTRY[FILTER]))["input_types"] == ["dataframe"]
        assert entry_payload(gallery_entry(REGISTRY[SOURCE]))["input_types"] == []

    def test_ports(self):
        entry = gallery_entry(REGISTRY[FILTER])
        assert entry.inputs == (GalleryPort("table", "DataFrame", "The turbines", True),)
        assert entry.outputs == (GalleryPort("filtered", "DataFrame", None, None),)

    def test_description_falls_back_to_the_first_docstring_paragraph(self):
        assert gallery_entry(REGISTRY[NOTES]).description == "Free text notes."

    def test_module_label(self):
        assert gallery_entry(REGISTRY[FILTER]).module == REGISTRY[FILTER].module_name

    def test_usage_line(self):
        refs = (DashboardRef("a", "A"), DashboardRef("b", "B"))
        assert GalleryEntry("x", "X", "view", used_in=refs[:1]).usage == "In 1 dashboard"
        assert GalleryEntry("x", "X", "view", used_in=refs).usage == "In 2 dashboards"
        assert GalleryEntry("x", "X", "view").usage == "Not used yet"
        report = DashboardRef("r", "R", REPORT_KIND)
        assert GalleryEntry("x", "X", "view", used_in=(report,)).usage == "In 1 report"
        assert GalleryEntry("x", "X", "view", used_in=(*refs, report)).usage == (
            "In 2 dashboards and 1 report"
        )
        assert GalleryEntry("x", "X", "widget", builtin=True, used_in=refs).usage == (
            "Built in, in 2 dashboards"
        )

    def test_payload_carries_the_card_and_detail(self):
        payload = entry_payload(gallery_entry(REGISTRY[FILTER]))
        assert payload["title"] == "State Filter" and payload["role"] == "transform"
        assert payload["inputs"] == [
            {"name": "table", "label": "The turbines", "type": "DataFrame", "required": True}
        ]
        assert payload["outputs"][0]["name"] == "filtered"
        assert payload["outputs"][0]["required"] is None
        assert payload["input_types"] == ["dataframe"]
        assert all(word in payload["search"] for word in ("geo", "turbines", "keeps"))
        assert not payload["page"] and payload["used_in"] == []
        assert entry_payload(gallery_entry(REGISTRY[CHART]))["title"] == "Capacity <Chart>"


class TestUsage:
    def test_counts_each_dashboard_once_and_resolves_aliases(self, store):
        a = _seed(store, "alice", "A", [FILTER, FILTER, SOURCE])
        b = _seed(store, "alice", "B", ["Old/filter"])
        usage = usage_index([a, b], REGISTRY)
        assert usage[FILTER] == [
            DashboardRef(a.asset_id, "A"),
            DashboardRef(b.asset_id, "B"),
        ]
        assert usage[SOURCE] == [DashboardRef(a.asset_id, "A")]
        assert DashboardRef("x", "X").path == f"{ASSET_ROUTE_PREFIX}x"

    async def test_counts_only_accessible_dashboards(self, app, store):
        user = app._identity.user
        _seed(store, user, "Mine", [FILTER])
        _seed(
            store,
            "someone-else",
            "Private",
            [FILTER],
            permission=Permission.from_spec(allow_users=["someone-else"]),
        )
        gallery = _gallery(app)
        entry = gallery._entries[FILTER]
        assert [ref.title for ref in entry.used_in] == ["Mine"]

    async def test_one_listing_and_no_imports(self, app, store, monkeypatch):
        calls, loads = [], []
        original = store.list_accessible
        monkeypatch.setattr(
            store, "list_accessible", lambda *a, **k: calls.append(1) or original(*a, **k)
        )
        monkeypatch.setattr(app, "_ensure_components_loaded", lambda *a: loads.append(a))
        _gallery(app)
        assert len(calls) == 1
        assert loads == []


class TestFilters:
    async def test_restricted_components_are_hidden(self, app):
        gallery = _gallery(app)
        assert LEDGER not in gallery._entries
        assert {SOURCE, FILTER, CHART, NOTES, SELECT} <= set(gallery._entries)

    async def test_roles_sent_to_the_page(self, app):
        gallery = _gallery(app)
        roles = {e["id"]: e["role"] for e in gallery.browser.entries}
        assert {app_id: roles[app_id] for app_id in (SOURCE, FILTER, CHART, NOTES)} == {
            SOURCE: "source",
            FILTER: "transform",
            CHART: "view",
            NOTES: "view",
        }
        assert set(BUILTIN_COMPONENTS) <= set(roles)
        assert set(roles.values()) <= set(ROLE_FILTERS) - {"all"}
        # The chip a person clicks reaches Python as the role.
        gallery.browser._process_events({"role": "view"})
        assert gallery.role == "view"

    async def test_the_page_gets_every_component_once_and_filters_them_itself(self, app):
        gallery = _gallery(app)
        ids = [e["id"] for e in gallery.browser.entries]
        assert ids == [e.component_id for e in gallery.entries]
        assert gallery.browser.role_labels == ROLE_FILTERS
        gallery.browser._process_events({"query": "geo"})
        assert gallery.query == "geo"
        # Filtering sends nothing back: the list the page holds is unchanged.
        assert [e["id"] for e in gallery.browser.entries] == ids

    async def test_filters_set_from_python_reach_the_page(self, app):
        gallery = _gallery(app)
        gallery.param.update(query="nothing like this", role="view", accepts="dataframe")
        assert (gallery.browser.query, gallery.browser.role, gallery.browser.accepts) == (
            "nothing like this",
            "view",
            "dataframe",
        )

    async def test_an_unknown_role_from_the_page_is_ignored(self, app):
        gallery = _gallery(app)
        gallery.browser._process_events({"role": "nonsense"})
        assert gallery.role == "all"

    async def test_accepts_lists_input_types(self, app):
        gallery = _gallery(app)
        types = gallery.browser.input_types
        assert {"key": "dataframe", "label": "DataFrame"} in types
        gallery.browser._process_events({"accepts": "dataframe"})
        assert gallery.accepts == "dataframe"
        accepted = {e["id"] for e in gallery.browser.entries if "dataframe" in e["input_types"]}
        assert {FILTER, CHART} <= accepted
        assert not accepted & {SOURCE, NOTES}
        assert {"key": "queryable", "label": "Queryable"} in types
        assert {
            "Text/Markdown",
            "Text/Heading",
            "Widgets/KPI",
            "Views/VegaLite",
        } <= {e["id"] for e in gallery.browser.entries if "queryable" in e["input_types"]}
        gallery.browser._process_events({"accepts": None})
        assert gallery.accepts is None


class TestDetail:
    async def test_selection_is_shared_with_the_page(self, app):
        gallery = _gallery(app)
        assert gallery.browser.selected is None
        gallery.browser._process_events({"selected": FILTER})
        assert gallery.selected == FILTER
        gallery.selected = None
        assert gallery.browser.selected is None

    async def test_add_menu_lists_editable_dashboards_and_new(self, app, store):
        user = app._identity.user
        _seed(store, user, "Mine", [])
        _seed(store, "someone-else", "Shared view", [])
        _seed(
            store,
            "someone-else",
            "Shared edit",
            [],
            permission=Permission.from_spec(allow_edit_users=[user]),
        )
        gallery = _gallery(app)
        labels = [item["label"] if item else None for item in gallery.browser.add_items]
        assert labels == ["Mine", "Shared edit", None, "New dashboard", "New report"]

    async def test_add_menu_lists_editable_reports_apart_and_no_chats(self, app, store):
        user = app._identity.user
        _seed(store, user, "Mine", [])
        _seed(store, user, "Quarterly", [], kind=REPORT_KIND)
        _seed(store, "someone-else", "Their report", [], kind=REPORT_KIND)
        _seed(store, user, "A chat", [], kind=CHAT_KIND)
        gallery = _gallery(app)
        items = gallery.browser.add_items
        labels = [item["label"] if item else None for item in items]
        assert labels == ["Mine", None, "Quarterly", None, "New dashboard", "New report"]
        assert items[2]["icon"] == "article" and items[-1]["kind"] == REPORT_KIND

    async def test_a_pick_in_the_add_menu_adds_the_component(self, app, store, monkeypatch):
        model = _seed(store, app._identity.user, "Mine", [])
        gallery = _gallery(app)
        calls = []
        monkeypatch.setattr(pn.state, "execute", lambda fn: calls.append(fn))
        gallery.browser._handle_msg({"type": "add", "id": SOURCE, "index": 0})
        gallery.browser._handle_msg({"type": "add", "id": SOURCE, "index": 1})
        gallery.browser._handle_msg({"type": "add", "id": "Nope/unknown", "index": 0})
        gallery.browser._handle_msg({"type": "add", "id": SOURCE, "index": 99})
        ((call),) = calls
        assert call.args == (SOURCE, model.asset_id)
        assert call.keywords == {"kind": DASHBOARD_KIND}

    async def test_open_as_page_only_for_routable_pages(self, app):
        gallery = _gallery(app)
        payload = {e["id"]: e for e in gallery.browser.entries}
        assert not payload[SOURCE]["page"]
        assert payload[CHART]["page"]
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        gallery.browser._handle_msg({"type": "page", "id": SOURCE})
        gallery.browser._handle_msg({"type": "page", "id": CHART})
        assert calls == [f"/{CHART}"]

    async def test_used_in_links(self, app, store):
        model = _seed(store, app._identity.user, "Mine", [FILTER])
        gallery = _gallery(app)
        (ref,) = next(e for e in gallery.browser.entries if e["id"] == FILTER)["used_in"]
        assert ref["title"] == "Mine"
        calls = []
        app._navigate_to = lambda path, search="", **kw: calls.append(path)
        gallery.browser._handle_msg({"type": "open", "id": FILTER, "path": ref["path"]})
        # Only a place the component is used in: the path comes from the page.
        gallery.browser._handle_msg({"type": "open", "id": FILTER, "path": "/admin"})
        gallery.browser._handle_msg({"type": "open", "id": FILTER, "path": "/asset/../admin"})
        gallery.browser._handle_msg({"type": "open", "id": SOURCE, "path": ref["path"]})
        gallery.browser._handle_msg({"type": "open", "path": ref["path"]})
        assert calls == [f"{ASSET_ROUTE_PREFIX}{model.asset_id}"]


class TestAddToDashboard:
    async def test_places_the_component_in_an_existing_dashboard(self, app, store):
        model = _seed(store, app._identity.user, "Mine", [SOURCE])
        gallery = _gallery(app)
        instance_id = await gallery.add_to_dashboard(FILTER, model.asset_id)
        assert instance_id is not None
        assert app._current_dashboard.asset_id == model.asset_id
        assert app._editor.editable
        assert app._editor.dirty
        placed = {item["component_id"] for item in app._editor._tile_items}
        assert placed == {SOURCE, FILTER}
        assert pn.state.location.pathname == f"{ASSET_ROUTE_PREFIX}{model.asset_id}"
        assert pn.state.location.search == "?edit=true"
        # Not saved until the user saves.
        assert len(store._load_any(model.asset_id).items) == 1

    async def test_new_dashboard(self, app, store):
        _seed(store, app._identity.user, "Turbines dashboard", [])
        gallery = _gallery(app)
        instance_id = await gallery.add_to_dashboard(SOURCE)
        assert instance_id is not None
        assert app._current_dashboard.title == "Turbines dashboard 2"
        assert [item["component_id"] for item in app._editor._tile_items] == [SOURCE]

    async def test_places_the_component_as_a_block_at_the_end_of_a_report(self, app, store):
        model = _seed(store, app._identity.user, "Quarterly", [SOURCE], kind=REPORT_KIND)
        model.report = {"blocks": [{"node": "n0"}]}
        store.save_asset(model)
        gallery = _gallery(app)
        instance_id = await gallery.add_to_dashboard(FILTER, model.asset_id)
        assert instance_id is not None
        editor = app._editor
        assert editor.is_report and editor.editable and editor.dirty
        assert editor.report["blocks"] == [{"node": "n0"}, {"node": instance_id}]

    async def test_new_report(self, app, store):
        gallery = _gallery(app)
        instance_id = await gallery.add_to_dashboard(SOURCE, kind=REPORT_KIND)
        assert instance_id is not None
        current = app._current_dashboard
        assert current.kind == REPORT_KIND and current.title.endswith(" report")
        assert app._editor.report["blocks"] == [{"node": instance_id}]
        assert store._load_any(current.asset_id).kind == REPORT_KIND

    async def test_refuses_a_view_only_dashboard(self, app, store):
        model = _seed(store, "someone-else", "Shared view", [])
        gallery = _gallery(app)
        assert await gallery.add_to_dashboard(FILTER, model.asset_id) is None
        assert app._editor._tile_items == []


class TestRoute:
    async def test_components_route_shows_the_gallery(self, app):
        routed = []
        app.configure_layout = lambda _app, content, route: routed.append((content, route))
        await app._load_page_layout()
        assert isinstance(routed[0][0], ComponentGallery)
        assert routed[0][1] == COMPONENTS_ROUTE
        assert app._shell.crumbs()[-1].label == "Components"


@pytest.fixture
async def project_app(tmp_path):
    """An app over a scanned project recording which component modules are imported."""
    section = tmp_path / "Gallery_lazy"
    section.mkdir()
    (section / "__init__.py").write_text("")
    for name, register_args in (
        ("declared", "provides=['company']"),
        ("undeclared", ""),
    ):
        (section / f"{name}.py").write_text(
            "import pathlib\n"
            "import param\n"
            "import panel as pn\n"
            "from panel_flowdash import register\n\n"
            f"pathlib.Path({str(tmp_path)!r}, '{name}.imported').touch()\n\n"
            f"@register(page=False, component=True, {register_args})\n"
            "class app(pn.viewable.Viewer):\n"
            "    company = param.String()\n\n"
            "    def __panel__(self):\n"
            "        return pn.pane.Str(self.company)\n"
        )
    sys.path.insert(0, str(tmp_path))
    previous = pn.state._location
    pn.state._location = FakeLocation(pathname=COMPONENTS_ROUTE)
    try:
        yield FlowDashApp(project_dir=tmp_path, store=MemoryAssetStore(), notifications=False)
    finally:
        pn.state._location = previous
        sys.path.remove(str(tmp_path))


async def test_route_imports_only_components_without_declared_ports(project_app, tmp_path):
    routed = []
    project_app.configure_layout = lambda _app, content, _route: routed.append(content)
    await project_app._load_page_layout()

    assert (tmp_path / "undeclared.imported").exists()
    assert not (tmp_path / "declared.imported").exists()
    gallery = routed[0]
    entry = gallery._entries["Gallery_lazy/undeclared"]
    assert entry.ports_known
    assert entry.role == "view"
    assert [p.name for p in entry.inputs] == ["company"]
