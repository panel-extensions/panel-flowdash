"""Holds fixtures and configuration for the test suite."""

import json
import logging
import os
import statistics
import sys
import sysconfig
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import panel as pn
import pytest
from bokeh.document import Document
from panel.config import panel_extension
from panel.io.document import set_curdoc
from panel.io.reload import _local_modules, _modules, _watched_files
from panel.io.state import state
from panel.theme import Design

pytest_plugins = [
    "tests._helpers.code_panel",
    "tests._helpers.config_choices",
    "tests._helpers.editors",
    "tests._helpers.fakes",
    "tests._helpers.import_restricted_components",
    "tests._helpers.input_literals",
    "tests._helpers.layout",
    "tests._helpers.mcp_oauth",
    "tests._helpers.projects",
    "tests._helpers.command_palette",
    "tests._helpers.store_errors",
    "tests._helpers.transform_editor_previews",
    "tests._helpers.view_header",
]

# Building the font cache, once per machine, logs an exception. pytest keeps the record until the
# test ends, and its frames keep what the test expects to be freed alive.
logging.getLogger("matplotlib.font_manager").setLevel(logging.WARNING)

optional_markers = {
    "benchmarks": {
        "help": "Run the performance and memory benchmark scenarios",
        "marker-descr": "Runs benchmark scenarios",
        "skip-reason": "Test only runs with the --benchmarks option.",
    },
    "ui": {
        "help": "Runs UI related tests",
        "marker-descr": "UI test marker",
        "skip-reason": "Test only runs with the --ui option.",
    },
    "visual": {
        "help": "Runs the screenshot tests of the main pages (tests/ui/test_ui_visual.py)",
        "marker-descr": "Screenshot test marker",
        "skip-reason": "Test only runs with the --visual option.",
    },
}


# UI tests that failed a first attempt in at least two of the twelve main CI
# runs from 2026-11-20 to 2026-11-21 that uploaded UI failure artifacts. With
# --reruns they keep the reruns the whole suite used to get.
FLAKY_UI_TESTS = {
    "tests/ui/test_ui.py::test_refresh_period_set_in_the_settings_form_persists",
    "tests/ui/test_ui_agent_highlight.py::test_the_tile_outline_sits_on_the_tiles_visible_edge",
    "tests/ui/test_ui_agent_models.py::test_a_picked_model_answers_the_next_request_and_its_details_name_it",
    "tests/ui/test_ui_auto_layout.py::test_an_agent_built_graph_and_its_tiles_do_not_overlap",
    "tests/ui/test_ui_canvas_node_cards.py::test_dropped_node_card_renders",
    "tests/ui/test_ui_code_field.py::test_save_while_typing_stores_the_checked_text",
    "tests/ui/test_ui_code_panel.py::test_a_check_error_shows_under_its_line_and_keeps_the_result",
    "tests/ui/test_ui_conflicts.py::test_reload_after_conflict",
    "tests/ui/test_ui_example_wind_energy.py::test_tiles_keep_their_sizes_after_a_top_bar_move_its_undo_and_a_reorder",
    "tests/ui/test_ui_explore.py::test_a_question_asked_in_ask_shows_its_answer_and_output",
    "tests/ui/test_ui_explore.py::test_add_to_dashboard_puts_an_answer_on_the_dashboard",
    "tests/ui/test_ui_explore.py::test_cards_stack_within_a_narrow_window",
    "tests/ui/test_ui_explore.py::test_charts_and_selection_links_survive_moving_between_explore_and_the_grid",
    "tests/ui/test_ui_groups.py::test_connecting_to_a_collapsed_port_wires_the_inner_port",
    "tests/ui/test_ui_history.py::test_a_refused_revert_says_why_and_stops_spinning",
    "tests/ui/test_ui_history.py::test_reverting_a_large_dashboard_ends_quickly",
    "tests/ui/test_ui_history.py::test_reverting_from_the_drawer_restores_the_canvas",
    "tests/ui/test_ui_input_literals.py::test_clearing_and_undo",
    "tests/ui/test_ui_provenance.py::test_the_tile_menu_shows_it_and_a_viewer_sees_their_own_request_in_full",
    "tests/ui/test_ui_provenance.py::test_the_title_lines_up_with_the_request_in_the_side_sheet",
    "tests/ui/test_ui_selection.py::test_brushing_filters_a_kpi_and_clearing_restores_it",
    "tests/ui/test_ui_selection.py::test_brushing_reports_the_brushed_values_once_per_drag",
    "tests/ui/test_ui_settings_dialog.py::test_refresh_presets_set_the_period_and_save_it",
    "tests/ui/test_ui_states.py::test_empty_canvas_adds_the_first_data_source",
}


@pytest.fixture(scope="session", autouse=True)
def _gil_stays_off():
    """On free-threaded Python, fail the run if an import turned the GIL back on.

    The tests would then pass without having run free-threaded. FlowDash itself
    keeps the GIL off without ``PYTHON_GIL=0``; the full unit suite still sets
    ``PYTHON_GIL=0`` for DuckDB, and ``python scripts/check_gil.py`` lists any
    import that would enable it.
    """
    yield
    if sysconfig.get_config_var("Py_GIL_DISABLED") and sys._is_gil_enabled():
        pytest.fail(
            "The GIL was enabled during this free-threaded run. Run `python scripts/check_gil.py` "
            "to see which import enabled it (DuckDB tests still need PYTHON_GIL=0)."
        )


def pytest_sessionstart(session):
    """A browser cannot render the components without the bundles."""
    if not session.config.getoption("--ui"):
        return

    from ._components import compiler

    if missing := compiler.missing():
        pytest.exit(
            f"The component bundles are missing ({', '.join(missing)}). "
            "Run `pixi run compile` (or `python scripts/compile_components.py`).",
            returncode=pytest.ExitCode.USAGE_ERROR,
        )


def pytest_addoption(parser):
    """Add extra command line options."""
    for marker, info in optional_markers.items():
        parser.addoption(f"--{marker}", action="store_true", default=False, help=info["help"])
    parser.addoption(
        "--update-visual",
        action="store_true",
        default=False,
        help="Write the screenshot tests' baselines instead of comparing with them.",
    )
    parser.addoption("--repeat", action="store", help="Number of times to repeat each test")
    parser.addoption(
        "--trace-reruns",
        action="store_true",
        default=False,
        help="Trace only a test's reruns (needs --reruns), keeping the trace of one that fails.",
    )
    parser.addoption(
        "--shard",
        action="store",
        default=None,
        metavar="I/N",
        help="Run only the I-th of N balanced slices of the collected tests (1-based).",
    )
    parser.addoption(
        "--durations-file",
        action="store",
        default=None,
        metavar="PATH",
        help="JSON mapping of nodeid to seconds used by --shard for duration-weighted balancing.",
    )
    parser.addoption(
        "--write-durations",
        action="store",
        default=None,
        metavar="PATH",
        help=(
            "Write fresh per-test durations (setup + call + teardown) to PATH as JSON. "
            "To refresh tests/ui/durations.json from CI, run "
            "`python scripts/ui_durations.py fetch -o tests/ui/durations.json`."
        ),
    )


DEFAULT_UI_DURATIONS = Path(__file__).parent / "ui" / "durations.json"


def _xdist_group(item) -> str | None:
    marker = item.get_closest_marker("xdist_group")
    if marker is None:
        return None
    if marker.args:
        return str(marker.args[0])
    name = marker.kwargs.get("name")
    return str(name) if name is not None else None


def _load_durations(config) -> dict[str, float]:
    path_opt = config.getoption("--durations-file", default=None)
    path = Path(path_opt) if path_opt else DEFAULT_UI_DURATIONS
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and v >= 0}


def _group_items(items):
    """Group items that share an ``xdist_group`` marker so they stay on one shard."""
    groups: list[list] = []
    by_name: dict[str, list] = {}
    for item in items:
        group = _xdist_group(item)
        if group is None:
            groups.append([item])
        else:
            bucket = by_name.get(group)
            if bucket is None:
                bucket = []
                by_name[group] = bucket
                groups.append(bucket)
            bucket.append(item)
    return groups


def _partition_shards(items, count: int, durations: dict[str, float] | None = None):
    """Split *items* into *count* balanced shards, keeping ``xdist_group`` units together.

    When *durations* contains timings for at least one collected item, groups are
    assigned with Longest Processing Time (LPT) bin-packing and ordered heaviest
    first inside each shard so xdist workers start the slowest tests first.
    Modules with module-scoped fixtures must carry an ``xdist_group`` marker so
    heaviest-first ordering does not interleave their tests and rebuild the fixture.
    Otherwise groups are interleaved round-robin across shards.
    """
    units = _group_items(items)
    shards: list[list] = [[] for _ in range(count)]
    if durations and any(item.nodeid in durations for item in items):
        if "__default__" in durations and durations["__default__"] > 0:
            fallback = durations["__default__"]
        else:
            known = [v for k, v in durations.items() if k != "__default__" and v > 0]
            fallback = statistics.median(known) if known else 1.0
        weighted = [
            (sum(durations.get(item.nodeid, fallback) for item in unit), unit) for unit in units
        ]
        weighted.sort(key=lambda pair: (-pair[0], pair[1][0].nodeid))
        loads = [0.0] * count
        for weight, unit in weighted:
            best = min(range(count), key=lambda i: (loads[i], i))
            shards[best].extend(unit)
            loads[best] += weight
    else:
        for position, unit in enumerate(units):
            shards[position % count].extend(unit)
    return shards


def _select_shard(config, items):
    shard = config.getoption("--shard")
    if not shard:
        # A single shard: the whole UI suite, heaviest groups first, so a long
        # group does not start last and hold up the end of the run.
        if config.getoption("--ui") and (durations := _load_durations(config)):
            items[:] = _partition_shards(items, 1, durations)[0]
        return
    try:
        index, count = (int(part) for part in shard.split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard expects I/N, got {shard!r}") from None
    if not 1 <= index <= count:
        raise pytest.UsageError(f"--shard index must be between 1 and {count}, got {index}")
    durations = _load_durations(config)
    shards = _partition_shards(items, count, durations)
    keep = shards[index - 1]
    keep_ids = {id(item) for item in keep}
    drop = [item for item in items if id(item) not in keep_ids]
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep


class _DurationRecorder:
    """Collect per-test durations on the pytest controller when --write-durations is set."""

    def __init__(self, out_path: str):
        self._out_path = Path(out_path)
        self._recorded: dict[str, dict[str, float]] = {}

    def pytest_runtest_logreport(self, report):
        # Older xdist versions append @group after sharding. Match loadgroup's
        # rule so an @ inside a parameter ID stays part of the duration key.
        nodeid = report.nodeid
        if nodeid.rfind("@") > nodeid.rfind("]"):
            nodeid = nodeid.rsplit("@", 1)[0]
        phases = self._recorded.setdefault(nodeid, {})
        phases[report.when] = float(report.duration)

    def pytest_sessionfinish(self, session, exitstatus):
        if not self._recorded:
            return
        durations = {
            nodeid: round(sum(phases.values()), 2)
            for nodeid, phases in sorted(self._recorded.items())
        }
        self._out_path.parent.mkdir(parents=True, exist_ok=True)
        self._out_path.write_text(json.dumps(durations, indent=2) + "\n", encoding="utf-8")


def pytest_configure(config):
    """Add extra markers and initialize duration recording if requested."""
    for marker, info in optional_markers.items():
        config.addinivalue_line("markers", "{}: {}".format(marker, info["marker-descr"]))

    config.addinivalue_line("markers", "internet: mark test as requiring an internet connection")
    config.addinivalue_line(
        "markers", "failures: carries failures along edges (propagate_failures)"
    )
    out_path = config.getoption("--write-durations", default=None)
    if out_path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(_DurationRecorder(out_path), "flowdash_duration_recorder")


def _mark_flaky(config, items):
    if not config.pluginmanager.hasplugin("rerunfailures") or not config.getoption("reruns"):
        return
    for item in items:
        if item.nodeid.split("[")[0] in FLAKY_UI_TESTS:
            item.add_marker(pytest.mark.flaky(reruns=3, reruns_delay=10))


def pytest_runtest_setup(item):
    # Tracing every test made the UI run about a sixth slower, and a passing test's trace is dropped.
    if item.config.getoption("--trace-reruns"):
        rerun = getattr(item, "execution_count", 1) > 1
        item.config.option.tracing = "retain-on-failure" if rerun else "off"


def pytest_collection_modifyitems(config, items):
    """Keep the --shard slice, mark known flaky tests, and skip tests that cannot run here."""
    _select_shard(config, items)
    _mark_flaky(config, items)
    for marker, info in optional_markers.items():
        if config.getoption(f"--{marker}"):
            continue
        skip = pytest.mark.skip(reason=info["skip-reason"])
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def example_stores(tmp_path_factory):
    """Keep the stores the examples' ``__init__.py`` open out of the repository.

    Loading an example's component imports its directory as a package, which
    runs its ``__init__.py``; a test that names its own store still does.
    """
    directory = tmp_path_factory.mktemp("example-stores")
    for name in ("ENERGY_DB", "WIND_ENERGY_DB", "CLIMATE_DB", "SHIP_TRAFFIC_DB"):
        os.environ.setdefault(name, str(directory / f"{name.lower()}.db"))


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    """Only use models configured by the test, not the developer's environment."""
    monkeypatch.delenv("FLOWDASH_AGENT_MODEL", raising=False)
    monkeypatch.delenv("FLOWDASH_AGENT_MODELS", raising=False)


@pytest.fixture
def memory_store():
    from panel_flowdash import MemoryAssetStore

    return MemoryAssetStore()


@pytest.fixture
def make_store(request):
    """Reopen the same data in another session. Only @all_stores tests use disk."""
    backend = getattr(request, "param", "memory")
    if backend == "memory":
        memory = request.getfixturevalue("memory_store")
        return lambda: memory
    tmp_path = request.getfixturevalue("tmp_path")
    if backend == "sqlite":
        from panel_flowdash.asset_store import AssetStore

        def open_sqlite():
            store = AssetStore(tmp_path / "assets.db")
            request.addfinalizer(store.close)
            return store

        return open_sqlite
    if backend == "json":
        from panel_flowdash.json_store import JSONFolderAssetStore

        return partial(JSONFolderAssetStore, tmp_path / "assets")
    if backend == "sql":
        database = request.getfixturevalue("sql_database")
        from panel_flowdash.sql_store import SQLAssetStore

        return partial(SQLAssetStore, database)
    raise ValueError(f"Unknown test store: {backend}")


@pytest.fixture
def store(make_store):
    return make_store()


@pytest.fixture
def sections(monkeypatch):
    """Isolate the section registry and skip discovery of installed plugins."""
    from panel_flowdash import project

    monkeypatch.setattr(project, "_SECTIONS", dict(project._SECTIONS))
    monkeypatch.setattr(project, "_entry_points_loaded", True)
    return project._SECTIONS


@pytest.fixture(name="location")
def fake_location(monkeypatch):
    from ._helpers.fakes import FakeLocation

    location = FakeLocation()
    monkeypatch.setattr(pn.state, "_location", location)
    return location


@pytest.fixture
def served_stylesheets(monkeypatch):
    """Give ordinary widgets served URLs instead of standalone CSS during construction."""
    from panel_flowdash.ui.compiled import AssetSheet

    monkeypatch.setattr(AssetSheet, "url", lambda sheet, doc: f"/assets/{sheet.name}.css")


@pytest.fixture
def allow_local_endpoints(monkeypatch):
    """Let FlowDash connect to the test servers these tests run on this machine."""
    monkeypatch.setenv("FLOWDASH_ALLOW_PRIVATE_ENDPOINTS", "127.0.0.1 ::1 localhost")


@contextmanager
def _forgetting_new_directories():
    from panel_flowdash import namespaces

    before = set(namespaces._DIRECTORIES)
    try:
        yield
    finally:
        for directory in set(namespaces._DIRECTORIES) - before:
            namespaces.forget_directory(directory)


# A project directory registered with the import finders (by `flowdash serve`,
# build_registry or import_directory) stays registered for the process, so a
# test that loads an example would make a later test's plain imports of the
# same name ambiguous. The module-scoped fixture also covers directories that
# module-scoped fixtures register, which the per-test one sees as already there.
@pytest.fixture(scope="module", autouse=True)
def namespace_directories_forgotten_per_module():
    with _forgetting_new_directories():
        yield


@pytest.fixture(autouse=True)
def namespace_directories_forgotten():
    with _forgetting_new_directories():
        yield


@pytest.fixture(autouse=True)
def module_cleanup():
    """Cleanup Panel extensions after each test."""
    from bokeh.core.has_props import _default_resolver
    from panel.reactive import ReactiveMetaBase

    to_reset = tuple(panel_extension._imports.values())
    _default_resolver._known_models = {
        name: model
        for name, model in _default_resolver._known_models.items()
        if not model.__module__.startswith(to_reset)
    }
    ReactiveMetaBase._loaded_extensions = set()


@pytest.fixture(autouse=True)
def gc_unfrozen():
    """Undo the `gc.freeze()` of a `flowdash serve` invoked in the test process."""
    import gc

    yield
    if gc.get_freeze_count():
        gc.unfreeze()


# Server ids owned by module-scoped fixtures that survive function-scoped server_cleanup.
_PERSISTENT_SERVERS: set[str] = set()


@pytest.fixture(autouse=True)
def authorize_callback_restored():
    """Put back Panel's authorize callback, which `FlowDashApp.build_routes` gives the sign-in gate."""
    import panel as pn

    before = pn.config.authorize_callback
    yield
    pn.config.authorize_callback = before


@pytest.fixture(autouse=True)
def server_cleanup():
    """Clean up server state after each test."""
    try:
        yield
    finally:
        preserved_servers = {
            sid: state._servers.pop(sid)
            for sid in list(_PERSISTENT_SERVERS)
            if sid in state._servers
        }
        preserved_threads = {
            sid: state._threads.pop(sid)
            for sid in list(_PERSISTENT_SERVERS)
            if sid in state._threads
        }
        try:
            state.reset()
        finally:
            state._servers.update(preserved_servers)
            state._threads.update(preserved_threads)
        _watched_files.clear()
        _modules.clear()
        _local_modules.clear()


@pytest.fixture(autouse=True)
def isolate_ai(monkeypatch):
    """Keep usage and model lists local to a test and model discovery offline."""
    from panel_flowdash import ai

    async def unreachable(url, headers, **kwargs):
        raise OSError("no network in tests")

    monkeypatch.setattr(ai, "_LEDGERS", {})
    monkeypatch.setattr(ai, "_MODEL_LISTS", {})
    monkeypatch.setattr(ai, "_fetch_body", unreachable)


@pytest.fixture(autouse=True)
def settings_outside_the_repo(monkeypatch, tmp_path_factory):
    """Keep the settings file of an app without a project directory out of the working directory."""
    from panel_flowdash import app

    directory = tmp_path_factory.mktemp("settings")
    monkeypatch.setattr(app, "_working_settings_dir", lambda: directory)
    return directory


@pytest.fixture(autouse=True)
def cache_cleanup():
    """Clean up cache."""
    state.clear_caches()
    Design._resolve_modifiers_cached.cache_clear()
    Design._cache.clear()


#: A database URL to run the SQLAlchemy store's tests on, e.g. a PostgreSQL
#: server's; without it they run on a SQLite file. See tests/test_sql_store.py.
TEST_DATABASE_ENV = "FLOWDASH_TEST_DATABASE_URL"


def sql_test_url(tmp_path) -> str:
    """Return the database the SQLAlchemy store's tests use, a SQLite file in *tmp_path* by default."""
    return os.environ.get(TEST_DATABASE_ENV) or f"sqlite:///{tmp_path / 'flowdash.db'}"


@pytest.fixture
def sql_database(tmp_path):
    """Return a `Database` of tables of this test's own, dropped once it ends."""
    sql_store = pytest.importorskip("panel_flowdash.sql_store")
    db = sql_store.Database(sql_test_url(tmp_path), prefix=f"t{uuid.uuid4().hex[:10]}_")
    yield db
    db.metadata.drop_all(db.engine)
    db.dispose()


@pytest.fixture
def served_under(monkeypatch):
    """Serve the current document under a server prefix and a proxy's root path."""
    monkeypatch.setattr(pn.state.param._base_url, "readonly", False)
    monkeypatch.setattr(pn.state.param._base_url, "constant", False)
    doc = Document()

    def serve(prefix, root="/"):
        monkeypatch.setattr(pn.state, "_base_url", root)
        monkeypatch.setitem(pn.state._base_urls, doc, f"{prefix}/")

    with set_curdoc(doc):
        yield serve
