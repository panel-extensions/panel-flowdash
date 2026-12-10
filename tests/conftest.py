"""Holds fixtures and configuration for the test suite."""

import os
import uuid

import pytest
from panel.config import panel_extension
from panel.io.reload import _local_modules, _modules, _watched_files
from panel.io.state import state
from panel.theme import Design

optional_markers = {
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
    "tests/ui/test_ui_explore.py::test_a_question_asked_in_explore_shows_its_answer_and_output",
    "tests/ui/test_ui_explore.py::test_add_to_dashboard_shows_a_hidden_output",
    "tests/ui/test_ui_explore.py::test_cards_stack_within_a_narrow_window",
    "tests/ui/test_ui_explore.py::test_charts_and_selection_links_survive_moving_between_explore_and_the_grid",
    "tests/ui/test_ui_groups.py::test_connecting_to_a_collapsed_port_wires_the_inner_port",
    "tests/ui/test_ui_history.py::test_a_refused_revert_says_why_and_stops_spinning",
    "tests/ui/test_ui_history.py::test_reverting_a_large_dashboard_ends_quickly",
    "tests/ui/test_ui_history.py::test_reverting_from_the_drawer_restores_the_canvas",
    "tests/ui/test_ui_input_literals.py::test_clearing_and_undo",
    "tests/ui/test_ui_provenance.py::test_the_tile_menu_shows_it_and_a_viewer_sees_their_own_request_in_full",
    "tests/ui/test_ui_provenance.py::test_the_title_lines_up_with_the_request_in_the_inspector",
    "tests/ui/test_ui_provenance.py::test_the_title_lines_up_with_the_request_in_the_side_sheet",
    "tests/ui/test_ui_selection.py::test_brushing_filters_a_kpi_and_clearing_restores_it",
    "tests/ui/test_ui_selection.py::test_brushing_reports_the_brushed_values_once_per_drag",
    "tests/ui/test_ui_settings_dialog.py::test_refresh_presets_set_the_period_and_save_it",
    "tests/ui/test_ui_states.py::test_empty_canvas_adds_the_first_data_source",
}


def pytest_sessionstart(session):
    """Stop at once when the component bundles were never compiled, which git doesn't hold."""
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
        "--shard",
        action="store",
        default=None,
        metavar="I/N",
        help="Run only the I-th of N interleaved slices of the collected tests (1-based).",
    )


def pytest_configure(config):
    """Add extra markers."""
    for marker, info in optional_markers.items():
        config.addinivalue_line("markers", "{}: {}".format(marker, info["marker-descr"]))

    config.addinivalue_line("markers", "internet: mark test as requiring an internet connection")
    config.addinivalue_line(
        "markers", "failures: carries failures along edges (propagate_failures)"
    )


def _select_shard(config, items):
    shard = config.getoption("--shard")
    if not shard:
        return
    try:
        index, count = (int(part) for part in shard.split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard expects I/N, got {shard!r}") from None
    if not 1 <= index <= count:
        raise pytest.UsageError(f"--shard index must be between 1 and {count}, got {index}")
    # Interleaving spreads each module's tests over every shard, so the slow
    # modules do not pile up in one shard and the shards take about as long.
    keep, drop = [], []
    for position, item in enumerate(items):
        (keep if position % count == index - 1 else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep


def _mark_flaky(config, items):
    if not config.pluginmanager.hasplugin("rerunfailures") or not config.getoption("reruns"):
        return
    for item in items:
        if item.nodeid.split("[")[0] in FLAKY_UI_TESTS:
            item.add_marker(pytest.mark.flaky(reruns=3, reruns_delay=10))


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
def deprecations_warn_again():
    """Let each test see the deprecation warnings that warn only once per process."""
    from panel_flowdash import _deprecated

    _deprecated.reset_warnings()


@pytest.fixture(autouse=True)
def server_cleanup():
    """Clean up server state after each test."""
    try:
        yield
    finally:
        state.reset()
        _watched_files.clear()
        _modules.clear()
        _local_modules.clear()


@pytest.fixture(autouse=True)
def no_model_lists(monkeypatch):
    """Keep model listing off the network; a test that wants lists replaces ``_fetch_body``."""
    from panel_flowdash import ai

    async def unreachable(url, headers):
        raise OSError("no network in tests")

    monkeypatch.setattr(ai, "_fetch_body", unreachable)
    ai._MODEL_LISTS.clear()
    yield
    ai._MODEL_LISTS.clear()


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
