"""Component namespaces: several project directories and libraries side by side."""

import importlib
import importlib.util
import json
import sys
import textwrap
from pathlib import Path

import panel as pn
import pytest
import yaml

from panel_flowdash import DashboardSettings, FlowDash, MemoryAssetStore
from panel_flowdash.agent.yaml_format import (
    FORMAT_VERSION,
    dashboard_from_yaml,
    dashboard_to_yaml,
)
from panel_flowdash.component_aliases import ComponentAliases
from panel_flowdash.component_library import (
    ComponentLibraryError,
    merge_libraries,
    normalize_components,
)
from panel_flowdash.editor import component_registry
from panel_flowdash.namespaces import (
    CORE,
    AmbiguousImportError,
    ComponentSet,
    NamespaceError,
    directory_namespace,
    forget_directory,
    import_directory,
    library_namespace,
    matches_pattern,
    slug,
    split_id,
)
from panel_flowdash.registry import build_registry
from panel_flowdash.ui.palette import palette_entry

EXAMPLES = Path(__file__).parents[1] / "examples"
ENERGY = EXAMPLES / "energy_transition"
WIND = EXAMPLES / "wind_energy"

MAP = """
from panel_flowdash import register
{imports}

@register(page=False, component=True, title="{title}", aliases={aliases!r})
def app(config):
    return {value}
"""

VALUE = "VALUE = 'db'\n"


def _component(
    directory: Path, path: str, title: str, value: str = "", imports: str = "", aliases=()
):
    module = directory / path
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text(
        MAP.format(title=title, imports=imports, value=value or repr(title), aliases=list(aliases))
    )


@pytest.fixture
def directories(tmp_path):
    """Make project directories under *tmp_path*, forgotten again after the test."""
    made = []

    def make(name: str, files: dict[str, str] | None = None) -> Path:
        directory = tmp_path / name
        directory.mkdir()
        for path, text in (files or {}).items():
            (directory / path).parent.mkdir(parents=True, exist_ok=True)
            (directory / path).write_text(textwrap.dedent(text))
        made.append(directory)
        return directory

    yield make
    for directory in made:
        forget_directory(directory)


@pytest.fixture
def ab(directories):
    """Directories ``a`` and ``b`` that both define ``Views/map``."""
    a = directories("a")
    b = directories("b")
    _component(a, "Views/map.py", "Map A")
    _component(b, "Views/map.py", "Map B")
    _component(b, "Views/only_b.py", "Only B")
    return a, b


def _editor(components, **params):
    return FlowDash(components=components, store=MemoryAssetStore(), **params)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("energy_transition", "energy_transition"),
        ("Wind-Energy", "wind_energy"),
        ("2x", "x"),
        ("", "project"),
    ],
)
def test_slug(name, expected):
    assert slug(name) == expected


def test_split_id():
    assert split_id("b:Views/map") == ("b", "Views/map")
    assert split_id("Views/map") == (None, "Views/map")
    assert split_id("Not A:id") == (None, "Not A:id")


def test_directory_namespace_from_init_or_name(directories):
    assert directory_namespace(directories("My-Project")) == "my_project"
    assert directory_namespace(directories("core")) == "core_project"
    assert (
        directory_namespace(directories("named", {"__init__.py": 'namespace = "mine"\n'}))
        == "mine"
    )
    with pytest.raises(NamespaceError, match="reserved"):
        directory_namespace(directories("bad", {"__init__.py": 'namespace = "flowdash"\n'}))
    with pytest.raises(NamespaceError, match="lowercase"):
        directory_namespace(directories("bad2", {"__init__.py": 'namespace = "Bad Name"\n'}))


def test_library_namespace():
    assert library_namespace("lumen.flowdash") == "lumen"
    assert library_namespace("anndata=lumen_anndata.flowdash.app:COMPONENTS") == "anndata"
    with pytest.raises(NamespaceError, match="reserved"):
        library_namespace("core=my_lib")


# ---------------------------------------------------------------------------
# Imports
# ---------------------------------------------------------------------------


def test_directories_import_under_their_namespace(ab):
    a, b = ab
    registry_a, registry_b = build_registry(a), build_registry(b)
    entry_a, entry_b = registry_a["Views/map"], registry_b["Views/map"]
    assert (entry_a.namespace, entry_b.namespace) == ("a", "b")
    assert entry_a.module_name == "flowdash_ns.a.Views.map"
    assert entry_b.module_name == "flowdash_ns.b.Views.map"
    assert entry_a.load()({}) == "Map A"
    assert entry_b.load()({}) == "Map B"
    assert "Views" not in sys.modules
    assert str(a) not in sys.path and str(b) not in sys.path


def test_init_is_the_package_init_and_runs_once(directories):
    project = directories(
        "proj",
        {
            "__init__.py": "COUNT = [0]\nCOUNT[0] += 1\nfrom . import _helpers\n",
            "_helpers.py": "X = 1\n",
        },
    )
    _component(
        project,
        "Views/chart.py",
        "Chart",
        value="__import__('flowdash_ns.proj', fromlist=['COUNT']).COUNT[0]",
    )
    module = import_directory(project)
    assert module.__name__ == "flowdash_ns.proj"
    assert module._helpers.X == 1
    assert build_registry(project)["Views/chart"].load()({}) == 1
    assert import_directory(project) is module


def test_a_second_directory_with_the_same_name_gets_its_own_package(tmp_path, directories):
    first = directories("one")
    (tmp_path / "other").mkdir()
    second = tmp_path / "other" / "one"
    second.mkdir()
    _component(first, "Views/map.py", "First")
    _component(second, "Views/map.py", "Second")
    try:
        one, two = build_registry(first)["Views/map"], build_registry(second)["Views/map"]
        assert one.namespace == two.namespace == "one"
        assert one.module_name != two.module_name
        assert (one.load()({}), two.load()({})) == ("First", "Second")
    finally:
        forget_directory(second)


def test_plain_helper_import_resolves_to_the_one_directory_with_it(directories):
    a = directories("helped", {"_helpers.py": "VALUE = 'helped'\n"})
    _component(a, "Views/map.py", "Map", imports="from _helpers import VALUE", value="VALUE")
    try:
        entry = build_registry(a)["Views/map"]
        assert entry.load()({}) == "helped"
        assert sys.modules["_helpers"] is sys.modules["flowdash_ns.helped._helpers"]
        assert sys.modules["_helpers"].__spec__.name == "flowdash_ns.helped._helpers"
    finally:
        sys.modules.pop("_helpers", None)


def test_plain_helper_import_in_two_directories_is_ambiguous(directories):
    a = directories("first", {"_common.py": "X = 1\n"})
    b = directories("second", {"_common.py": "X = 2\n"})
    _component(a, "Views/map.py", "Map", imports="from _common import X", value="X")
    build_registry(a)
    build_registry(b)
    with pytest.raises(ImportError, match=r"'_common' is ambiguous.*first.*second.*relative"):
        build_registry(a)["Views/map"].load()
    assert "_common" not in sys.modules


def test_ambiguous_helper_is_a_module_not_found_error(directories):
    first = directories("first", {"_common.py": "X = 1\n"})
    second = directories("second", {"_common.py": "X = 2\n"})
    build_registry(first)
    build_registry(second)
    with pytest.raises(AmbiguousImportError, match="'_common' is ambiguous"):
        importlib.import_module("_common")
    assert issubclass(AmbiguousImportError, ModuleNotFoundError)


@pytest.mark.parametrize(
    "files, imports",
    [
        ({"Sources/db.py": VALUE}, "from Sources.db import VALUE"),
        ({"Sources/__init__.py": "", "Sources/db.py": VALUE}, "from Sources.db import VALUE"),
        ({"_helpers/__init__.py": "", "_helpers/sub.py": VALUE}, "from _helpers.sub import VALUE"),
        ({"_helpers/sub.py": VALUE}, "from _helpers.sub import VALUE"),
        (
            {"_helpers/__init__.py": "from . import sub\n", "_helpers/sub.py": VALUE},
            "import _helpers.sub; VALUE = _helpers.sub.VALUE",
        ),
    ],
    ids=["section", "section-package", "helper-package", "helper-directory", "attribute"],
)
def test_absolute_imports_of_root_packages_share_one_module(directories, files, imports):
    project = directories("absolute", files)
    _component(project, "Views/show.py", "Show", imports=imports, value="VALUE")
    plain = imports.split()[1].rstrip(";")
    package = plain.partition(".")[0]
    qualified = f"flowdash_ns.absolute.{plain}"
    try:
        assert build_registry(project)["Views/show"].load()({}) == "db"
        assert sys.modules[plain] is sys.modules[qualified]
        assert sys.modules[plain].__spec__.name == qualified
        assert sys.modules[package] is sys.modules[f"flowdash_ns.absolute.{package}"]
        assert importlib.util.find_spec(f"{package}.nope") is None
        with pytest.raises(ModuleNotFoundError, match=f"'{package}.nope'"):
            importlib.import_module(f"{package}.nope")
    finally:
        forget_directory(project)
    assert plain not in sys.modules and package not in sys.modules


def test_an_installed_module_wins_over_a_helper(directories):
    a = directories("shadowing", {"json.py": "X = 'mine'\n"})
    _component(a, "Views/map.py", "Map", imports="import json", value="json.__name__")
    assert build_registry(a)["Views/map"].load()({}) == "json"
    assert sys.modules["json"] is json


def test_package_option_keeps_naming_the_real_package(tmp_path, monkeypatch):
    package = tmp_path / "realpkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    _component(package, "Views/map.py", "Map")
    monkeypatch.syspath_prepend(str(tmp_path))
    entry = build_registry(package, package="realpkg")["Views/map"]
    assert entry.module_name == "realpkg.Views.map"
    assert entry.namespace == "realpkg"
    assert entry.load()({}) == "Map"


# ---------------------------------------------------------------------------
# Views and resolution
# ---------------------------------------------------------------------------


def test_view_resolves_plain_ids_in_namespace_order(ab):
    a, b = ab
    view = as_ordered(a, b)
    assert list(view) == ["Views/map", "b:Views/map", "Views/only_b"]
    assert view["Views/map"].title == "Map A"
    assert view["a:Views/map"] is view["Views/map"]
    assert view["b:Views/map"].title == "Map B"
    assert view.canonical("a:Views/map") == "Views/map"
    assert view.canonical("b:Views/only_b") == "Views/only_b"
    assert view.is_shadowed("b:Views/map") and not view.is_shadowed("Views/map")

    reverse = as_ordered(b, a)
    assert reverse["Views/map"].title == "Map B"
    assert reverse["a:Views/map"].title == "Map A"
    assert list(reverse) == ["Views/map", "Views/only_b", "a:Views/map"]


def as_ordered(*directories):
    return component_registry(normalize_components(list(directories)), builtins=False)


def test_project_ids_shadow_builtins(directories):
    project = directories("proj")
    _component(project, "Widgets/Select.py", "My select")
    view = component_registry(build_registry(project), builtins=True)
    assert view["Widgets/Select"].title == "My select"
    assert view["core:Widgets/Select"].namespace == CORE
    assert view.canonical("core:Widgets/Select") == "core:Widgets/Select"
    assert view.canonical("core:Widgets/MultiChoice") == "Widgets/MultiChoice"


def test_component_set_refuses_two_directories_with_one_namespace():
    components = ComponentSet()
    components.claim("energy", "the project directory '/x'", exclusive=True)
    components.claim("lumen", "component library 'lumen.flowdash'", exclusive=False)
    components.claim("lumen", "component library 'lumen.other'", exclusive=False)
    with pytest.raises(NamespaceError, match="both use the namespace 'energy'"):
        components.claim("energy", "the project directory '/y'", exclusive=True)
    with pytest.raises(NamespaceError, match="both use the namespace 'energy'"):
        components.claim("energy", "component library 'energy'", exclusive=False)


@pytest.mark.parametrize("forms", [("dir", "dir"), ("registry", "registry"), ("dir", "registry")])
def test_app_refuses_two_directories_with_one_namespace(forms, directories):
    first = directories("x") / "proj"
    second = directories("y") / "proj"
    _component(first, "Views/map.py", "Map X")
    _component(second, "Views/other.py", "Other Y")
    try:
        components = [
            build_registry(path) if form == "registry" else path
            for form, path in zip(forms, (first, second), strict=True)
        ]
        with pytest.raises(NamespaceError, match="both use the namespace 'proj'"):
            _editor(components)
        with pytest.raises(NamespaceError, match="both use the namespace 'proj'"):
            normalize_components([first, {"Views/other": second}])
    finally:
        forget_directory(first)
        forget_directory(second)


def test_former_ids_resolve_in_namespace_order(directories):
    a = directories("first")
    b = directories("second")
    _component(a, "Views/new_map.py", "A map", aliases=["Views/old_map"])
    _component(b, "Views/newer_map.py", "B map", aliases=["Views/old_map"])
    view = as_ordered(a, b)
    aliases = ComponentAliases(view)
    assert aliases.ids["Views/old_map"] == "Views/new_map"
    assert aliases.ids["second:Views/old_map"] == "Views/newer_map"
    assert as_ordered(b, a)["Views/newer_map"].namespace == "second"
    assert ComponentAliases(as_ordered(b, a)).ids["Views/old_map"] == "Views/newer_map"


# ---------------------------------------------------------------------------
# Libraries
# ---------------------------------------------------------------------------

LIBRARY = """
from panel_flowdash import register


@register(component=True, title="{title}")
def chart(config):
    return "{title}"


__flowdash_components__ = {{"Lib/chart": chart}}
"""


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    for name, title in [("nslib_one", "One"), ("nslib_two", "Two")]:
        package = tmp_path / name
        package.mkdir()
        (package / "__init__.py").write_text(LIBRARY.format(title=title))
    monkeypatch.syspath_prepend(str(tmp_path))
    yield
    for name in ("nslib_one", "nslib_two"):
        sys.modules.pop(name, None)


def test_two_libraries_offering_one_id_load_side_by_side(libraries):
    view = merge_libraries({}, ["nslib_one", "nslib_two"])
    assert view["Lib/chart"].title == "One"
    assert view["nslib_two:Lib/chart"].title == "Two"
    named = merge_libraries({}, ["nslib_two", "mine=nslib_one"])
    assert named["mine:Lib/chart"].title == "One"
    assert named["Lib/chart"].title == "Two"


def test_two_libraries_in_one_namespace_still_collide(libraries):
    with pytest.raises(ComponentLibraryError, match="already offers in the namespace 'same'"):
        merge_libraries({}, ["same=nslib_one", "same=nslib_two"])


def test_library_may_not_take_the_project_directory_namespace(libraries, directories):
    project = directories("proj")
    _component(project, "Views/map.py", "Map")
    with pytest.raises(ComponentLibraryError, match="both use the namespace 'proj'"):
        merge_libraries(build_registry(project), ["proj=nslib_one"])


# ---------------------------------------------------------------------------
# Sensitive components
# ---------------------------------------------------------------------------


def _shadowed(kind, directories):
    """Return an app's view and the qualified id of a component another namespace shadows in it."""
    if kind == "builtin":
        project = directories("proj")
        _component(project, "Widgets/Select.py", "Mine")
        return component_registry(build_registry(project), builtins=True), "core:Widgets/Select"
    if kind == "library-by-project":
        project = directories("proj")
        _component(project, "Lib/chart.py", "Mine")
        view = merge_libraries(build_registry(project), ["nslib_one"])
        return component_registry(view, builtins=False), "nslib_one:Lib/chart"
    view = merge_libraries({}, ["nslib_one", "nslib_two"])
    return component_registry(view, builtins=False), "nslib_two:Lib/chart"


@pytest.mark.parametrize("kind", ["builtin", "library-by-project", "library-by-library"])
def test_sensitive_patterns_cover_shadowed_components(kind, directories, libraries):
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.tools import _sensitive_matcher

    view, qualified = _shadowed(kind, directories)
    assert view.is_shadowed(qualified)
    namespace, local = split_id(qualified)
    section = local.split("/")[0]

    winner = view[local].namespace
    assert winner != namespace
    Ops = _ops(view)

    for pattern in (f"{section}/*", local, f"{namespace}:{section}/*", qualified):
        assert _sensitive_matcher([pattern], Ops)(qualified), pattern
    for pattern in (f"{section}/*", f"{winner}:{section}/*", f"{winner}:{local}"):
        assert _sensitive_matcher([pattern], Ops)(local), pattern
        assert _sensitive_matcher([pattern], Ops)(f"{winner}:{local}"), pattern
    assert not _sensitive_matcher(["other:*"], Ops)(qualified)
    assert not _sensitive_matcher([f"{namespace}:{section}/*"], Ops)(local)
    assert not _sensitive_matcher([f"{winner}:{section}/*"], Ops)(qualified)
    assert matches_pattern([qualified], [f"{section}/*"])


def _ops(view):
    class Editor:
        _component_entries = view

        def _resolve_component_id(self, cid):
            return view.canonical(cid) or cid

    class Ops:
        editor = Editor()

    return Ops


def test_namespaced_pattern_covers_an_unshadowed_component_by_its_plain_id():
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.tools import _sensitive_matcher

    view = component_registry({}, builtins=True)
    matches = _sensitive_matcher(["core:Widgets/*"], _ops(view))
    assert matches("Widgets/Select")
    assert matches("core:Widgets/Select")
    assert not _sensitive_matcher(["other:Widgets/*"], _ops(view))("Widgets/Select")


# ---------------------------------------------------------------------------
# What is written
# ---------------------------------------------------------------------------


def _yaml(*components):
    nodes = {f"n{i}": {"component": cid} for i, cid in enumerate(components)}
    return yaml.safe_dump({"flowdash": FORMAT_VERSION, "title": "Both maps", "nodes": nodes})


def test_placing_writes_the_shortest_id(ab):
    a, b = ab
    editor = _editor([a, b], include_builtin_components=False)
    first = editor.add_component("Views/map")
    second = editor.add_component("b:Views/map")
    third = editor.add_component("a:Views/map")
    ids = {item["instance_id"]: item["component_id"] for item in editor._tile_items}
    assert ids == {first: "Views/map", second: "b:Views/map", third: "Views/map"}
    assert ":" not in second


def test_dashboard_with_both_maps_loads_and_saves_unchanged(ab):
    a, b = ab
    editor = _editor([a, b], include_builtin_components=False)
    editor.import_dashboard(_yaml("Views/map", "b:Views/map", "a:Views/map"))
    components = sorted(item["component_id"] for item in editor._tile_items)
    assert components == ["Views/map", "Views/map", "b:Views/map"]
    assert editor._placeholders() == {}
    titles = sorted(editor._component_entries[c].title for c in components)
    assert titles == ["Map A", "Map A", "Map B"]
    written = yaml.safe_load(dashboard_to_yaml(editor))
    assert sorted(n["component"] for n in written["nodes"].values()) == components


def test_a_project_with_one_directory_never_writes_a_qualified_id(ab):
    a, _ = ab
    editor = _editor([a])
    editor.add_component("a:Views/map")
    editor.add_component("Views/map")
    assert all(":" not in item["component_id"] for item in editor._tile_items)


def test_alias_migration_never_qualifies(directories):
    a = directories("first")
    b = directories("second")
    _component(a, "Views/map.py", "A map")
    _component(b, "Views/map.py", "B map", aliases=["Views/old_map"])
    store = MemoryAssetStore()
    editor = FlowDash(components=[a], store=store, include_builtin_components=False)
    editor.import_dashboard(_yaml("Views/map"))
    model = editor.save("Old")
    stored = model.nodes()[0]
    # A former id of second's map, which an app ordered [first, second] writes qualified.
    model.replace_nodes([type(stored)(**{**stored.__dict__, "component_id": "Views/old_map"})], [])
    view = as_ordered(a, b)
    aliases = ComponentAliases(view)
    assert aliases.resolve(model).nodes()[0].component_id == "second:Views/map"
    assert aliases.resolve(model, qualified=False) is model


# ---------------------------------------------------------------------------
# Picker and agent
# ---------------------------------------------------------------------------


def test_palette_marks_the_shadowed_map(ab):
    a, b = ab
    view = as_ordered(a, b)
    plain = palette_entry(view["Views/map"], component_id="Views/map")
    shadowed = palette_entry(view["b:Views/map"], component_id="b:Views/map")
    assert plain.namespace is None and plain.tooltip is None
    assert shadowed.namespace == "b"
    assert shadowed.component_id == "b:Views/map"
    assert "b:Views/map" in shadowed.tooltip
    assert shadowed.item()["label"] == "Map B:material/inventory_2:b"
    assert shadowed.matches("b map") and not plain.matches("b map")


def test_editor_palette_chips(ab):
    a, b = ab
    editor = _editor([a, b])
    items = [item for group in editor._palette_items() for item in group["items"]]
    labels = {item["component_id"]: item["label"] for item in items}
    # Two namespaces besides the built-ins: every card of theirs names its namespace.
    assert labels["Views/map"].endswith(":a")
    assert labels["b:Views/map"].endswith(":b")
    assert labels["Views/only_b"].endswith(":b")
    assert ":material/" not in labels["Widgets/Select"]
    single = _editor([a])
    labels = [item["label"] for group in single._palette_items() for item in group["items"]]
    assert not any(":material/" in label for label in labels)


def _gallery_cards(components):
    from panel_flowdash.app import COMPONENTS_ROUTE, FlowDashApp
    from panel_flowdash.ui.gallery import ComponentGallery, entry_payload
    from tests._helpers.fakes import FakeLocation

    previous = pn.state._location
    pn.state._location = FakeLocation(pathname=COMPONENTS_ROUTE)
    try:
        app = FlowDashApp(
            registry=normalize_components(components),
            store=MemoryAssetStore(),
            notifications=False,
        )
        gallery = ComponentGallery(app)
    finally:
        pn.state._location = previous
    return {entry.component_id: entry_payload(entry) for entry in gallery.entries}


def test_gallery_cards_name_their_namespace(ab):
    a, b = ab
    cards = _gallery_cards([a, b])
    assert [cards[cid]["title"] for cid in ("Views/map", "b:Views/map")] == ["Map A", "Map B"]
    # Two namespaces besides the built-ins: every card of theirs names its namespace.
    assert cards["Views/map"]["namespace"] == "a"
    assert cards["b:Views/map"]["namespace"] == "b"
    assert cards["Views/only_b"]["namespace"] == "b"
    assert cards["Widgets/Select"]["namespace"] is None
    # Search matches the namespace's name.
    assert all(word in cards["b:Views/map"]["search"] for word in ("map", "b"))
    assert " b " not in f" {cards['Views/map']['search']} "

    single = _gallery_cards([a])
    assert all(card["namespace"] is None for card in single.values())


def test_gallery_chips_a_shadowed_component_with_one_namespace(directories):
    project = directories("proj")
    _component(project, "Widgets/Select.py", "My select")
    cards = _gallery_cards([project])
    assert cards["Widgets/Select"]["namespace"] is None
    assert cards["core:Widgets/Select"]["namespace"] == "core"
    assert cards["Widgets/MultiChoice"]["namespace"] is None


def test_agent_catalogue_and_add_node_take_either_form(ab):
    pytest.importorskip("pydantic_ai")
    from panel_flowdash.agent.assistant import catalogue
    from panel_flowdash.agent.ops import DashboardOps

    a, b = ab
    editor = _editor([a, b], include_builtin_components=False)
    editor.ensure_components_loaded()
    ops = DashboardOps(editor)
    text = catalogue(ops)
    assert "- Views/map (Map A)" in text
    assert "- b:Views/map (Map B) [b's; Views/map is a's]" in text
    assert "- Views/only_b (Only B)" in text
    listed = {c["component"]: c for c in ops.list_components()}
    assert listed["b:Views/map"]["note"] == "b's; Views/map is a's"
    assert "note" not in listed["Views/map"]
    assert [c["component"] for c in ops.list_components("b")] == ["b:Views/map", "Views/only_b"]

    name_b = ops.add_node("b:Views/map")
    name_a = ops.add_node("a:Views/map")
    nodes = {n["name"]: n["component"] for n in ops.nodes()}
    assert nodes[name_b] == "b:Views/map"
    assert nodes[name_a] == "Views/map"


def test_agent_suggests_the_qualified_ids_of_an_unknown_id(ab):
    from panel_flowdash.agent.ops import DashboardOps, OperationError

    a, b = ab
    editor = _editor([a, b], include_builtin_components=False)
    ops = DashboardOps(editor)
    with pytest.raises(
        OperationError,
        match=r"Unknown component 'c:Views/map'\. Did you mean 'Views/map' or 'b:Views/map'",
    ):
        ops.add_node("c:Views/map")


# ---------------------------------------------------------------------------
# The examples side by side
# ---------------------------------------------------------------------------


@pytest.fixture
def examples(tmp_path, monkeypatch):
    if (
        not (ENERGY / "_data" / "countries.csv.gz").exists()
        or not (WIND / "_data" / "turbines.csv.gz").exists()
    ):
        pytest.skip("Example data not available.")
    monkeypatch.setenv("ENERGY_DB", str(tmp_path / "energy.db"))
    monkeypatch.setenv("WIND_ENERGY_DB", str(tmp_path / "wind.db"))
    monkeypatch.chdir(tmp_path)
    forget_directory(ENERGY)
    forget_directory(WIND)
    yield
    for directory in (ENERGY, WIND):
        module = sys.modules.get(f"flowdash_ns.{directory_namespace(directory)}")
        if module is not None:
            module.store.close()
        forget_directory(directory)


def _seeds(directory: Path) -> dict[str, dict]:
    seeds = {}
    for path in sorted((directory / "_dashboards").glob("*")):
        if path.suffix == ".yaml":
            seeds[path.stem] = dashboard_from_yaml(path.read_text())
        elif path.suffix == ".json":
            seeds[path.stem] = json.loads(path.read_text())
    return seeds


@pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index")
def test_energy_and_wind_share_one_component_set(examples):
    components = ComponentSet()
    for directory in (ENERGY, WIND):
        registry = build_registry(directory)
        namespace = directory_namespace(directory)
        components.claim(namespace, f"the project directory '{directory}'", exclusive=True)
        components.add(namespace, registry.values())
    assert components.namespaces == ["energy", "wind"]
    for entry in components.entries.values():
        entry.load()
    energy_views = sys.modules["flowdash_ns.energy.Views"]
    wind_views = sys.modules["flowdash_ns.wind.Views"]
    assert energy_views is not wind_views
    assert Path(energy_views.__path__[0]) == ENERGY / "Views"
    assert Path(wind_views.__path__[0]) == WIND / "Views"
    for section in ("Views", "Controls", "Sources", "Transforms", "Explore", "_energy"):
        assert section not in sys.modules

    for namespace, directory in (("energy", ENERGY), ("wind", WIND)):
        package = sys.modules[f"flowdash_ns.{namespace}"]
        store = MemoryAssetStore()
        package.seed_dashboards(store, "demo")
        view = components.view([namespace])
        settings_class = getattr(package, "settings_class", DashboardSettings)
        editor = FlowDash(components=view, store=store, settings_class=settings_class)
        try:
            for asset_id in _seeds(directory):
                editor.load(asset_id)
                assert editor._placeholders() == {}, asset_id
                assert editor._tile_items, asset_id
                for item in editor._tile_items:
                    entry = editor._component_entries[item["component_id"]]
                    assert entry.namespace in (namespace, CORE)
        finally:
            editor.dispose()


@pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index")
@pytest.mark.parametrize("directory", [ENERGY, WIND], ids=["energy", "wind"])
def test_example_dashboards_save_their_component_ids_unchanged(examples, directory):
    package = import_directory(directory)
    store = MemoryAssetStore()
    package.seed_dashboards(store, "demo")
    settings_class = getattr(package, "settings_class", DashboardSettings)
    editor = FlowDash(
        components=build_registry(directory), store=store, settings_class=settings_class
    )
    try:
        for model in list(store.all_assets()):
            before = sorted(item.component_id for item in model.nodes())
            assert before and all(":" not in cid for cid in before), model.asset_id
            editor.load(model.asset_id)
            exported = yaml.safe_load(dashboard_to_yaml(editor))
            assert sorted(n["component"] for n in exported["nodes"].values()) == before
            saved = editor.save()
            assert sorted(item.component_id for item in saved.nodes()) == before
            stored = store.find_by_id_or_title(model.asset_id)
            assert sorted(item.component_id for item in stored.nodes()) == before
    finally:
        editor.dispose()


def test_shadowed_builtin_keeps_plain_ids_plain_when_saved(directories):
    project = directories("proj")
    _component(project, "Widgets/Select.py", "My select")
    store = MemoryAssetStore()
    editor = FlowDash(components=build_registry(project), store=store)
    written = sorted(["Widgets/Select", "core:Widgets/Select", "Widgets/MultiChoice"])
    editor.import_dashboard(_yaml(*written))
    assert editor._placeholders() == {}
    saved = editor.save("Shadowed")
    assert sorted(item.component_id for item in saved.nodes()) == written
    entries = editor._component_entries
    assert entries["Widgets/Select"].title == "My select"
    assert entries["core:Widgets/Select"].namespace == CORE
    editor.load(saved.asset_id)
    exported = yaml.safe_load(dashboard_to_yaml(editor))
    assert sorted(n["component"] for n in exported["nodes"].values()) == written


def test_sessions_share_the_built_in_components_and_their_specs():
    from panel_flowdash.component_spec import build_component_spec

    first = component_registry({}, builtins=True)
    second = component_registry({}, builtins=True)
    ids = [cid for cid, entry in first.items() if entry.metadata.component]
    assert ids
    for cid in ids:
        assert second[cid] is first[cid]
        assert build_component_spec(second[cid]) is build_component_spec(first[cid])
