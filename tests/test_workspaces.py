"""workspaces.yaml, the server component set, workspace runtimes and the server database."""

import os
import pathlib
import sys
import textwrap

import pytest

from panel_flowdash import app as app_module, project as project_module, sql_store
from panel_flowdash.command import main
from panel_flowdash.namespaces import forget_directory
from panel_flowdash.project import PROJECT_FILE, ProjectError
from panel_flowdash.users import USERS_DATABASE_ENV
from panel_flowdash.workspace_config import load_workspaces, parse_workspaces, workspace_state_dir
from panel_flowdash.workspaces import (
    SEEDED_MARKER,
    STATE_DB,
    ServerDatabase,
    WorkspaceError,
    WorkspaceServer,
    register_kind,
    seed_state,
    unregister_kind,
)

EXAMPLES = pathlib.Path(__file__).parents[1] / "examples"
ENERGY = EXAMPLES / "energy_transition"
WIND = EXAMPLES / "wind_energy"
SECRET = "s3cr3t-cookie-value"

MAP = """
from panel_flowdash import register

@register(component=True, page=False, title={title!r})
def app(config):
    return {title!r}
"""


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PANEL_OAUTH_SECRET", SECRET)
    monkeypatch.delenv(USERS_DATABASE_ENV, raising=False)
    monkeypatch.delenv("FLOWDASH_DATABASE_URL", raising=False)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(project_module, "_RESTRICTED", {})
    return monkeypatch


@pytest.fixture
def servers():
    """Build `WorkspaceServer`s, closed and their directories forgotten after the test."""
    made = []

    def make(path):
        server = WorkspaceServer(load_workspaces(path))
        made.append(server)
        return server

    yield make
    for server in made:
        server.close()
        for directory in server.components.directories.values():
            forget_directory(directory)


def _config(tmp_path, workspaces, components="", server="") -> pathlib.Path:
    path = tmp_path / "workspaces.yaml"
    text = "server:\n  state: state\n" + textwrap.indent(textwrap.dedent(server), "  ")
    if components:
        text += "components:\n" + textwrap.indent(textwrap.dedent(components), "  ")
    text += "workspaces:\n" + textwrap.indent(textwrap.dedent(workspaces), "  ")
    path.write_text(text)
    return path


def _project(root, name, files=None) -> pathlib.Path:
    directory = root / name
    directory.mkdir()
    for relative, text in (files or {}).items():
        (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / relative).write_text(textwrap.dedent(text))
    return directory


def _problems(path) -> list[str]:
    with pytest.raises(ProjectError) as info:
        load_workspaces(path)
    return [str(p) for p in info.value.problems]


# ---------------------------------------------------------------------------
# Two example workspaces in one process
# ---------------------------------------------------------------------------


def test_energy_and_wind_build_side_by_side(env, tmp_path, servers):
    before = {d: (d / "assets.db").exists() for d in (ENERGY, WIND)}
    path = _config(
        tmp_path,
        f"""
        energy:
          directory: {ENERGY}
          env: [OPENROUTER_API_KEY]
        wind:
          directory: {WIND}
        """,
    )
    server = servers(path)
    energy, wind = server.runtime("energy"), server.runtime("wind")

    # Each its own database, in its own state directory.
    assert energy.state_dir == (tmp_path / "state" / "energy").resolve()
    assert str(energy.store.db).endswith(f"state/energy/{STATE_DB}")
    assert str(wind.store.db).endswith(f"state/wind/{STATE_DB}")
    assert energy.ledger is not wind.ledger and energy.audit is not wind.audit
    energy_ids = {p.stem for p in (ENERGY / "_dashboards").glob("*.yaml")}
    wind_ids = {p.stem for p in (WIND / "_dashboards").glob("*.json")}
    assert {m.asset_id for m in energy.store.all_assets()} == energy_ids
    assert {m.asset_id for m in wind.store.all_assets()} == wind_ids

    # Each its own components and sources, under its namespace.
    assert {e.namespace for e in energy.components.values()} == {"energy"}
    assert {e.namespace for e in wind.components.values()} == {"wind"}
    assert "Sources/turbines" in wind.components and "Sources/turbines" not in energy.components
    assert "Views" not in sys.modules
    assert "flowdash_ns.energy" in sys.modules and "flowdash_ns.wind" in sys.modules

    # Importing the examples wrote nothing into them; their project file was copied.
    assert {d: (d / "assets.db").exists() for d in (ENERGY, WIND)} == before
    assert (energy.state_dir / PROJECT_FILE).read_text() == (ENERGY / PROJECT_FILE).read_text()
    assert (energy.state_dir / "logo.svg").is_file()
    assert (wind.state_dir / PROJECT_FILE).read_text() == ""


def test_flowdash_serve_still_opens_the_examples_own_store(env, tmp_path):
    from panel_flowdash.command.serve import _load_project_init, _resolve_store

    env.setenv("WIND_ENERGY_DB", str(tmp_path / "wind.db"))
    try:
        init_mod = _load_project_init(WIND, None)
        store, _ = _resolve_store(init_mod, WIND, None)
        assert store._db_path == str(tmp_path / "wind.db")
        assert store.all_assets()
        assert _resolve_store(init_mod, WIND, None)[0] is store
    finally:
        forget_directory(WIND)


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------

SEEDING = {
    "__init__.py": """
        from panel_flowdash import AssetModel

        SEEDED = []

        def seed(store, owner):
            SEEDED.append(owner)
            store.save_asset(AssetModel.from_dict(
                {"asset_id": "hello", "title": "Hello", "user_id": owner}
            ))
            return ["hello"]
        """,
    PROJECT_FILE: "theme:\n  title: Seeded\n",
}


def test_seeding_twice_keeps_edits(env, tmp_path, servers):
    directory = _project(tmp_path, "sales", SEEDING)
    path = _config(tmp_path, f"sales:\n  directory: {directory}\n")
    server = servers(path)
    runtime = server.runtime("sales")
    model = runtime.store.find_by_id_or_title("hello")
    model.title = "Edited"
    runtime.store.save_asset(model)
    (runtime.state_dir / PROJECT_FILE).write_text("theme:\n  title: Mine\n")
    server.close()

    again = servers(path).runtime("sales")
    assert again.store.find_by_id_or_title("hello").title == "Edited"
    assert (again.state_dir / PROJECT_FILE).read_text() == "theme:\n  title: Mine\n"
    assert len(sys.modules["flowdash_ns.sales"].SEEDED) == 1


def test_a_seeded_state_directory_is_not_seeded_again(tmp_path):
    directory = _project(tmp_path, "p", {PROJECT_FILE: "theme:\n  logo: img/logo.svg\n"})
    (directory / "img").mkdir()
    (directory / "img" / "logo.svg").write_text("<svg/>")
    state = tmp_path / "state"
    state.mkdir()
    (state / PROJECT_FILE).write_text("general: {}\n")
    assert seed_state(directory, state)
    # A file already there is kept; the logo comes along.
    assert (state / PROJECT_FILE).read_text() == "general: {}\n"
    assert (state / "img" / "logo.svg").read_text() == "<svg/>"
    (state / SEEDED_MARKER).parent.mkdir(exist_ok=True)
    (state / SEEDED_MARKER).write_text("")
    (state / PROJECT_FILE).unlink()
    assert not seed_state(directory, state)
    assert not (state / PROJECT_FILE).exists()


def test_a_theme_file_outside_the_project_is_not_copied(tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    directory = _project(tmp_path, "p", {PROJECT_FILE: "theme:\n  logo: ../secret.txt\n"})
    seed_state(directory, tmp_path / "state")
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == [PROJECT_FILE]


# ---------------------------------------------------------------------------
# Components
# ---------------------------------------------------------------------------


def test_a_clashing_id_resolves_per_workspace(env, tmp_path, servers):
    a = _project(tmp_path, "a", {"Views/map.py": MAP.format(title="Map A")})
    b = _project(
        tmp_path,
        "b",
        {"Views/map.py": MAP.format(title="Map B"), "Views/only_b.py": MAP.format(title="B")},
    )
    path = _config(
        tmp_path,
        f"""
        one:
          directory: {a}
          namespaces: [a, b]
        two:
          directory: {b}
          namespaces: [b, a]
        """,
    )
    server = servers(path)
    one, two = server.runtime("one"), server.runtime("two")
    assert one.components["Views/map"].namespace == "a"
    assert two.components["Views/map"].namespace == "b"
    assert one.components["b:Views/map"].load() is two.components["Views/map"].load()
    assert "Views/only_b" in one.components


def test_every_namespace_is_imported_once(env, tmp_path, servers):
    shared = _project(
        tmp_path,
        "shared",
        {
            "__init__.py": "import pathlib\n"
            "p = pathlib.Path(__file__).parent / 'imports.txt'\n"
            "p.write_text(p.read_text() + 'x' if p.exists() else 'x')\n",
            "Views/kpi.py": MAP.format(title="KPI"),
        },
    )
    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    path = _config(
        tmp_path,
        f"""
        one:
          directory: {one}
          namespaces: [one, lib]
        two:
          directory: {two}
          namespaces: [lib]
        """,
        components=f"directories:\n  lib: {shared}\n",
    )
    server = servers(path)
    assert server.runtime("one").components["Views/kpi"].namespace == "lib"
    assert server.runtime("two").components["Views/kpi"].namespace == "lib"
    assert (shared / "imports.txt").read_text() == "x"


def test_a_page_another_namespace_offers_does_not_shadow_a_component(env, tmp_path, servers):
    page = (
        "from panel_flowdash import register\n\n"
        "@register(component=False, page=True, title='Home')\n"
        "def app(config):\n    return 'page'\n"
    )
    a = _project(tmp_path, "a", {"Views/home.py": page})
    b = _project(tmp_path, "b", {"Views/home.py": MAP.format(title="Home B")})
    path = _config(
        tmp_path,
        f"""
        one:
          directory: {a}
        two:
          directory: {b}
          namespaces: [a, b]
        """,
    )
    server = servers(path)
    assert server.runtime("two").components["Views/home"].namespace == "b"
    assert list(server.runtime("two").components) == ["Views/home"]
    assert server.runtime("one").components["Views/home"].namespace == "a"


LIBRARY = """
from panel_flowdash import register

__flowdash_namespace__: str = "tiles"

@register(component=True, page=False, title="Tile")
def tile(config):
    return "tile"
"""


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A package ``fdws_pkg`` whose ``__init__`` leaves a mark when it runs, with a library ``sub``."""
    root = tmp_path / "libs"
    package = root / "fdws_pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "import pathlib\n(pathlib.Path(__file__).parent / 'imported').write_text('x')\n"
    )
    (package / "sub.py").write_text(LIBRARY)
    monkeypatch.syspath_prepend(str(root))
    yield package
    for name in [m for m in sys.modules if m == "fdws_pkg" or m.startswith("fdws_pkg.")]:
        del sys.modules[name]


def test_parsing_a_dotted_library_imports_nothing(env, tmp_path, library):
    one = _project(tmp_path, "one")
    path = _config(
        tmp_path, f"one:\n  directory: {one}\n", components="libraries: [fdws_pkg.sub]\n"
    )
    assert load_workspaces(path).workspaces["one"].namespaces == ("one", "tiles")
    assert not (library / "imported").exists()
    assert "fdws_pkg" not in sys.modules


def test_a_library_is_offered_in_its_namespace(env, tmp_path, library, servers):
    one = _project(tmp_path, "one")
    path = _config(
        tmp_path, f"one:\n  directory: {one}\n", components="libraries: [fdws_pkg.sub]\n"
    )
    server = servers(path)
    assert server.components.namespaces == ["one", "tiles"]
    assert {e.namespace for e in server.runtime("one").components.values()} == {"tiles"}


def test_a_library_namespace_is_named_as_when_imported(tmp_path):
    one = _project(tmp_path, "one")
    path = _config(tmp_path, f"one:\n  directory: {one}\n", components="libraries: [_under.mod]\n")
    assert load_workspaces(path).workspaces["one"].namespaces == ("one", "under")


@pytest.mark.parametrize("library", ["core.ext", "core=x"])
def test_a_reserved_library_namespace_is_a_problem(tmp_path, library):
    one = _project(tmp_path, "one")
    path = _config(tmp_path, f"one:\n  directory: {one}\n", components=f"libraries: [{library}]\n")
    problems = _problems(path)
    assert any("components.libraries.0:" in p and "namespace" in p for p in problems), problems


@pytest.mark.parametrize("value", [".nan", ".inf", "-.inf", "-1", "true"])
def test_a_budget_is_a_finite_number(tmp_path, value):
    one = _project(tmp_path, "one")
    path = _config(
        tmp_path,
        f"one:\n  directory: {one}\n  ai_budget: {value}\n",
        server=f"ai:\n  monthly_cap: {value}\n",
    )
    problems = _problems(path)
    assert any("workspaces.one.ai_budget: must be a non-negative number" in p for p in problems)
    assert any("server.ai.monthly_cap: must be a non-negative number" in p for p in problems)


def test_a_path_that_expands_to_nothing_is_a_problem(env, tmp_path):
    env.setenv("EMPTY_DIR", "")
    path = _config(tmp_path, "one:\n  directory: ${EMPTY_DIR}\n")
    assert any("workspaces.one.directory: is empty" in p for p in _problems(path))


def test_a_workspace_that_is_not_a_mapping_is_one_problem(tmp_path):
    path = _config(tmp_path, "a: 123\n")
    assert [p for p in _problems(path) if "workspaces.a" in p] == [
        next(p for p in _problems(path) if "workspaces.a: must be a mapping." in p)
    ]


def test_a_workspace_sees_only_its_namespaces(env, tmp_path, servers):
    one = _project(tmp_path, "one", {"Views/a.py": MAP.format(title="A")})
    two = _project(tmp_path, "two", {"Views/b.py": MAP.format(title="B")})
    path = _config(tmp_path, f"one:\n  directory: {one}\ntwo:\n  directory: {two}\n")
    server = servers(path)
    assert list(server.runtime("one").components) == ["Views/a"]
    assert list(server.runtime("two").components) == ["Views/b"]


# ---------------------------------------------------------------------------
# Environment, state directories and closing
# ---------------------------------------------------------------------------


def test_a_reference_outside_the_allowlist_is_refused_without_its_value(env, tmp_path, servers):
    directory = _project(
        tmp_path,
        "a",
        {PROJECT_FILE: "database:\n  url: postgresql://u:${PANEL_OAUTH_SECRET}@db/x\n"},
    )
    path = _config(tmp_path, f"a:\n  directory: {directory}\n  env: [SALES_DIR]\n")
    with pytest.raises(WorkspaceError, match="PANEL_OAUTH_SECRET") as info:
        servers(path).runtime("a")
    assert SECRET not in str(info.value)
    assert project_module._RESTRICTED == {}


def test_config_problems_never_repeat_a_value(env, tmp_path, capsys):
    path = _config(
        tmp_path,
        f"a:\n  directory: {tmp_path}\n  threads: {SECRET}\n  title: [{SECRET}]\n",
        server="ai:\n  providers:\n    openrouter: {api_key: '${MISSING_KEY_FOR_TEST}'}\n",
    )
    problems = _problems(path)
    assert all(SECRET not in p for p in problems)
    assert any("workspaces.a.threads" in p for p in problems)
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join(line for line in lines if SECRET not in line))
    env.delenv("MISSING_KEY_FOR_TEST", raising=False)
    (warning,) = load_workspaces(path).warnings
    assert str(warning).endswith(
        "server.ai.providers.openrouter.api_key: the environment variable "
        "MISSING_KEY_FOR_TEST is not set."
    )
    env.setenv("MISSING_KEY_FOR_TEST", SECRET)
    config = load_workspaces(path)
    assert config.warnings == []
    assert config.server.ai["providers"]["openrouter"]["api_key"] == "${MISSING_KEY_FOR_TEST}"


@pytest.mark.parametrize("key", ["..", "../x", "a/b", "A", "_server", "a b", "x" * 64])
def test_a_key_is_a_slug(tmp_path, key):
    path = tmp_path / "workspaces.yaml"
    path.write_text(f"workspaces:\n  {key!r}:\n    directory: {tmp_path}\n")
    problems = _problems(path)
    assert any(f"{path}:2:" in p and "workspace key" in p for p in problems)
    with pytest.raises(ValueError):
        workspace_state_dir(tmp_path, key)


@pytest.mark.parametrize("target", ["outside", "victim", "missing"])
def test_a_state_directory_cannot_be_a_link(tmp_path, target):
    state = tmp_path / "state"
    (state / "victim").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (state / "evil").symlink_to(state / target if target != "outside" else tmp_path / target)
    with pytest.raises(ValueError, match="is a link"):
        workspace_state_dir(state, "evil")
    assert workspace_state_dir(state, "fine") == (state / "fine").resolve()


def test_closing_one_runtime_leaves_the_other_working(env, tmp_path, servers):
    from panel_flowdash import AssetModel

    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    path = _config(tmp_path, f"one:\n  directory: {one}\ntwo:\n  directory: {two}\n")
    server = servers(path)
    first, second = server.runtime("one"), server.runtime("two")
    first.store.save_asset(AssetModel.from_dict({"asset_id": "y", "title": "Y", "user_id": "me"}))
    db = first.store.db
    server.close(["one"])
    assert db not in sql_store._DATABASES.values()
    assert first.directory.resolve() not in project_module._RESTRICTED
    assert second.directory.resolve() in project_module._RESTRICTED
    second.store.save_asset(AssetModel.from_dict({"asset_id": "x", "title": "X", "user_id": "me"}))
    assert second.store.find_by_id_or_title("x").title == "X"
    assert "one" not in server.runtimes()
    # Built again, it opens its database again and finds what it had.
    again = server.runtime("one")
    assert again.store.db is not db
    assert [m.asset_id for m in again.store.all_assets()] == ["y"]


def test_a_project_database_is_released_on_close(env, tmp_path, servers):
    one = _project(
        tmp_path, "one", {PROJECT_FILE: f"database:\n  url: sqlite:///{tmp_path / 'own.db'}\n"}
    )
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    db = runtime.store.db
    assert "database_url" not in runtime.params
    assert str(db.url.database) == str(tmp_path / "own.db")
    server.close()
    assert db not in sql_store._DATABASES.values()


@pytest.mark.parametrize("section", ["{}", "null", "{prefix: custom_}"])
def test_a_database_section_without_url_keeps_the_state_database(env, tmp_path, servers, section):
    one = _project(tmp_path, "one", {PROJECT_FILE: f"database: {section}\n"})
    runtime = servers(_config(tmp_path, f"one:\n  directory: {one}\n")).runtime("one")
    assert runtime.store is not None
    assert str(runtime.store.db.url.database) == str(runtime.state_dir / STATE_DB)


def test_a_state_path_with_a_question_mark_stays_a_path(env, tmp_path, servers):
    root = tmp_path / "dir?a=b"
    root.mkdir()
    one = _project(root, "one")
    runtime = servers(_config(root, f"one:\n  directory: {one}\n")).runtime("one")
    assert str(runtime.store.db.url.database) == str(runtime.state_dir / STATE_DB)
    assert (runtime.state_dir / STATE_DB).is_file()


def test_two_workspaces_on_one_database_keep_it_open(env, tmp_path, servers):
    url = f"sqlite:///{tmp_path / 'shared.db'}"
    one = _project(tmp_path, "one", {PROJECT_FILE: f"database:\n  url: {url}\n"})
    two = _project(tmp_path, "two", {PROJECT_FILE: f"database:\n  url: {url}\n  prefix: two_\n"})
    three = _project(tmp_path, "three", {PROJECT_FILE: f"database:\n  url: {url}\n"})
    server = servers(
        _config(
            tmp_path,
            f"one:\n  directory: {one}\ntwo:\n  directory: {two}\nthree:\n  directory: {three}\n",
        )
    )
    first, second, third = (server.runtime(k) for k in ("one", "two", "three"))
    assert first.store.db is third.store.db and first.store.db is not second.store.db
    server.close(["one"])
    # The same database and prefix stays open for `three`; another prefix is not touched.
    assert third.store.db in sql_store._DATABASES.values()
    assert second.store.db in sql_store._DATABASES.values()
    assert third.store.all_assets() == []


def test_a_failed_build_keeps_the_restriction_of_a_shared_directory(env, tmp_path, servers):
    shared = _project(tmp_path, "shared")
    path = _config(
        tmp_path,
        f"""
        eu:
          directory: {shared}
          env: [EU_KEY]
        us:
          directory: {shared}
          env: [US_KEY]
        """,
    )
    server = servers(path)
    eu = server.runtime("eu")
    restricted = project_module._RESTRICTED[shared.resolve()]
    assert restricted is eu.app._environ
    # `us` fails to build: its project file reads a variable outside its allowlist.
    (tmp_path / "state" / "us").mkdir(parents=True)
    (tmp_path / "state" / "us" / PROJECT_FILE).write_text(
        "database:\n  url: postgresql://u:${PANEL_OAUTH_SECRET}@db/x\n"
    )
    with pytest.raises(WorkspaceError, match="PANEL_OAUTH_SECRET"):
        server.runtime("us")
    assert project_module._RESTRICTED[shared.resolve()] is restricted
    assert (tmp_path / "state" / "us").resolve() not in project_module._RESTRICTED

    # Closing one of two open workspaces on a directory hands it to the other.
    (tmp_path / "state" / "us" / PROJECT_FILE).write_text("")
    us = server.runtime("us")
    assert project_module._RESTRICTED[shared.resolve()] is us.app._environ
    server.close(["us"])
    assert project_module._RESTRICTED[shared.resolve()] is eu.app._environ
    server.close(["eu"])
    assert project_module._RESTRICTED == {}


def test_a_failed_seed_releases_what_the_runtime_opened(env, tmp_path, servers):
    directory = _project(
        tmp_path, "sales", {"__init__.py": "def seed(store, owner):\n    1 / 0\n"}
    )
    server = servers(_config(tmp_path, f"sales:\n  directory: {directory}\n"))
    before = set(sql_store._DATABASES.values())
    with pytest.raises(ZeroDivisionError):
        server.runtime("sales")
    assert set(sql_store._DATABASES.values()) == before
    assert project_module._RESTRICTED == {}


def test_schedules_stop_when_the_runtime_closes(env, tmp_path, servers):
    import panel as pn

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    scheduler = runtime.start_schedules()
    assert scheduler is not None
    assert any(name.endswith(scheduler.name) for name in pn.state._scheduled)
    server.close()
    assert not any(name.endswith(scheduler.name) for name in pn.state._scheduled)
    assert project_module._RESTRICTED == {}


# ---------------------------------------------------------------------------
# Kinds
# ---------------------------------------------------------------------------


def test_a_kind_flowdash_cannot_build_needs_a_registration(env, tmp_path, servers):
    path = _config(tmp_path, f"luad:\n  directory: {tmp_path}\n  kind: lumen\n")
    server = servers(path)
    assert server.config.workspaces["luad"].namespaces == ()
    with pytest.raises(WorkspaceError, match="kind 'lumen'"):
        server.runtime("luad")

    class Runtime:
        def __init__(self, entry, server):
            self.entry, self.closed = entry, False

        def close(self):
            self.closed = True

    register_kind("lumen", Runtime)
    try:
        runtime = server.runtime("luad")
        assert runtime.entry.key == "luad"
        server.close()
        assert runtime.closed
    finally:
        unregister_kind("lumen")


def test_an_unknown_kind_is_a_problem(tmp_path):
    path = _config(tmp_path, f"x:\n  directory: {tmp_path}\n  kind: rails\n")
    assert any("workspaces.x.kind: unknown kind" in p for p in _problems(path))


# ---------------------------------------------------------------------------
# Parsing and `flowdash workspaces check`
# ---------------------------------------------------------------------------


def test_problems_name_the_file_line_and_key(tmp_path):
    path = tmp_path / "workspaces.yaml"
    path.write_text(
        textwrap.dedent(
            f"""\
            server:
              threads: 0
              colour: blue
            components:
              directories:
                energy: {ENERGY}
                power: {ENERGY}
            workspaces:
              a:
                directory: {tmp_path}/missing
              b:
                directory: {tmp_path}
                namespaces: [core, nowhere]
                app: x:y
            """
        )
    )
    problems = _problems(path)
    expected = [
        f"{path}:2:12: server.threads: must be a positive whole number.",
        f"{path}:3:3: server.colour: unknown setting",
        f"{path}:7:5: components.directories.power: its __init__.py declares the namespace 'energy'",
        f"{path}:10:16: workspaces.a.directory: is not a directory.",
        f"{path}:13:18: workspaces.b.namespaces.0: `core` is always offered",
        f"{path}:13:24: workspaces.b.namespaces.1: is not a namespace",
        f"{path}:14:5: workspaces.b.app: only a workspace of another kind",
    ]
    for start in expected:
        assert any(p.startswith(start) for p in problems), (start, problems)


def test_a_config_without_workspaces_is_a_problem(tmp_path):
    path = tmp_path / "workspaces.yaml"
    path.write_text("server:\n  title: x\n")
    assert _problems(path) == [f"{path}:1:1: file: has no `workspaces` section."]


def test_default_namespaces_are_the_directory_then_the_libraries(tmp_path):
    directory = _project(tmp_path, "sales")
    config = parse_workspaces(
        f"components:\n  libraries: [tabular=my_lib]\n"
        f"workspaces:\n  sales:\n    directory: {directory}\n",
        tmp_path / "workspaces.yaml",
    )
    entry = config.workspaces["sales"]
    assert entry.namespaces == ("sales", "tabular")
    assert config.state_dir("sales") == (tmp_path / "state" / "sales").resolve()


def test_check_lists_the_workspaces_and_creates_nothing(env, tmp_path, capsys):
    path = _config(tmp_path, f"energy:\n  directory: {ENERGY}\nwind:\n  directory: {WIND}\n")
    main(["workspaces", "check", str(path)])
    out = capsys.readouterr().out
    assert "2 workspaces" in out
    assert "namespaces: energy, core" in out and "namespaces: wind, core" in out
    assert sorted(os.listdir(tmp_path)) == ["workspaces.yaml"]


def test_check_prints_warnings_and_exits_with_0(env, tmp_path, capsys):
    env.delenv("FLOWDASH_TEST_KEY", raising=False)
    path = _config(
        tmp_path,
        f"energy:\n  directory: {ENERGY}\n",
        server="ai:\n  providers:\n    openrouter:\n      api_key: ${FLOWDASH_TEST_KEY}\n",
    )
    main(["workspaces", "check", str(path)])
    captured = capsys.readouterr()
    assert "WARNING:" in captured.err and "FLOWDASH_TEST_KEY is not set" in captured.err
    assert "1 workspace," in captured.out


def test_check_exits_with_1_on_a_missing_file(tmp_path, capsys):
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(tmp_path / "nope.yaml")])
    assert info.value.code == 1
    assert "Cannot read the file" in capsys.readouterr().err


def test_check_exits_with_1_on_problems(tmp_path, capsys):
    path = tmp_path / "workspaces.yaml"
    path.write_text("workspaces:\n  a: {}\n")
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(path)])
    assert info.value.code == 1
    assert "workspaces.a: needs a `directory`." in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The server database
# ---------------------------------------------------------------------------


def test_config_wins_in_the_workspaces_table(env, tmp_path):
    one = _project(tmp_path, "one")
    path = _config(tmp_path, f"one:\n  directory: {one}\n  title: One\n  ai_budget: 20\n")
    config = load_workspaces(path)
    database = ServerDatabase.open(f"sqlite:///{tmp_path / 'server.db'}")
    import sqlalchemy as sa

    table = database.db.tables["workspaces"]
    now = sql_store._now()
    with database.db.begin(write=True) as conn:
        for key, title in (("one", "Made in the app"), ("two", "Two")):
            conn.execute(
                sa.insert(table).values(
                    key=key, title=title, source="app", settings_json="{}", created_at=now
                )
            )
    database.sync_config(config)
    rows = database.workspaces(config)
    assert [(r["key"], r["title"], r["source"]) for r in rows] == [
        ("one", "One", "config"),
        ("two", "Two", "app"),
    ]
    assert rows[0]["settings"] == {"ai_budget": 20, "keep_awake": False}


def test_server_roles(tmp_path):
    database = ServerDatabase.open(f"sqlite:///{tmp_path / 'server.db'}")
    database.grant("u1", by="ann")
    database.grant("u1")
    database.grant("u2")
    assert database.roles() == ["u1", "u2"]
    database.revoke("u1")
    assert database.roles() == ["u2"]
    with pytest.raises(ValueError, match="Unknown server role"):
        database.grant("u3", "owner")


def test_the_server_database_is_in_the_state_directory(env, tmp_path, servers):
    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    assert [r["key"] for r in server.database.workspaces(server.config)] == ["one"]
    assert (tmp_path / "state" / "server.db").is_file()


def test_two_directories_with_one_namespace_are_a_problem(tmp_path):
    first = _project(tmp_path, "x")
    (tmp_path / "y").mkdir()
    second = _project(tmp_path / "y", "x")
    path = _config(tmp_path, f"one:\n  directory: {first}\ntwo:\n  directory: {second}\n")
    assert any(
        "workspaces.two.directory: another directory already has the namespace 'x'" in p
        for p in _problems(path)
    )
