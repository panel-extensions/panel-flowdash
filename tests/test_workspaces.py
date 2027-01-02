"""workspaces.yaml, the server component set, workspace runtimes and the server database."""

import os
import pathlib
import sys
import textwrap

import pytest

from panel_flowdash import (
    app as app_module,
    project as project_module,
    sql_store,
    workspaces as workspaces_module,
)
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
    sqlite_url,
    unregister_kind,
)

EXAMPLES = pathlib.Path(__file__).parents[1] / "examples"
ENERGY = EXAMPLES / "energy_transition"
WIND = EXAMPLES / "wind_energy"
SECRET = "s3cr3t-cookie-value"

SECRET_STORE = """\
ai:
  providers:
    openrouter: {api_key: "${PANEL_OAUTH_SECRET}"}
"""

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
    monkeypatch.setattr(project_module, "_HOSTED", {})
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
    assert wind.state_dir == (tmp_path / "state" / "wind").resolve()
    assert energy.store.db.url.database == str(energy.state_dir / STATE_DB)
    assert wind.store.db.url.database == str(wind.state_dir / STATE_DB)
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
        {PROJECT_FILE: SECRET_STORE},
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


@pytest.mark.parametrize(
    "section", ["{}", "null", "{prefix: custom_}", "\n  url: sqlite:///{tmp}/own.db"]
)
def test_a_project_database_section_is_refused(env, tmp_path, servers, section):
    text = f"title: One\ndatabase: {section.replace('{tmp}', str(tmp_path))}\n"
    one = _project(tmp_path, "one", {PROJECT_FILE: text})
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    with pytest.raises(WorkspaceError) as info:
        server.runtime("one")
    message = str(info.value)
    assert f"state/one/{PROJECT_FILE}:2:1: database:" in message.replace("\\", "/")
    assert "the server decides" in message
    assert not (tmp_path / "own.db").exists()


def test_workspaces_keep_their_data_apart_across_a_reopen(env, tmp_path, servers):
    from panel_flowdash import AssetModel

    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    path = _config(tmp_path, f"one:\n  directory: {one}\ntwo:\n  directory: {two}\n")
    server = servers(path)
    for key in ("one", "two"):
        runtime = server.runtime(key)
        runtime.store.save_asset(
            AssetModel.from_dict({"asset_id": f"{key}-a", "title": key, "user_id": "me"})
        )
        runtime.ledger.add("m", 1.0, user=f"{key}-user")
        runtime.audit.record("tool_call", person=f"{key}-user")
    server.close()
    server = servers(path)
    for key, other in (("one", "two"), ("two", "one")):
        runtime = server.runtime(key)
        assert [m.asset_id for m in runtime.store.all_assets()] == [f"{key}-a"]
        assert set(runtime.ledger.people_spent("m")) == {f"{key}-user"}
        assert {e["person"] for e in runtime.audit.entries()} == {f"{key}-user"}
        assert runtime.store.db is not server.runtime(other).store.db


@pytest.mark.skipif(os.name == "nt", reason="Windows does not allow ? in a file name")
def test_a_state_path_with_a_question_mark_stays_a_path(env, tmp_path, servers):
    root = tmp_path / "dir?a=b"
    root.mkdir()
    one = _project(root, "one")
    runtime = servers(_config(root, f"one:\n  directory: {one}\n")).runtime("one")
    assert str(runtime.store.db.url.database) == str(runtime.state_dir / STATE_DB)
    assert (runtime.state_dir / STATE_DB).is_file()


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
    (tmp_path / "state" / "us" / PROJECT_FILE).write_text(SECRET_STORE)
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


async def test_schedules_stop_when_the_runtime_closes(env, tmp_path, servers):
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
    database.close()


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
    database.close()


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


# ---------------------------------------------------------------------------
# What each runtime keeps to itself, and closing
# ---------------------------------------------------------------------------

COMPLEX = EXAMPLES / "complex_dataflow"


async def test_runtimes_keep_their_own_refresh_times(env, tmp_path, servers):
    import datetime as dt

    from panel_flowdash import freshness
    from panel_flowdash.app import FlowDashApp

    east, west = _project(tmp_path, "east"), _project(tmp_path, "west")
    server = servers(
        _config(tmp_path, f"east:\n  directory: {east}\nwest:\n  directory: {west}\n")
    )
    e, w = server.runtime("east"), server.runtime("west")
    x, y = e.start_schedules(), w.start_schedules()
    assert x is not None and y is not None and x is not y
    when = dt.datetime(2026, 3, 1, tzinfo=dt.UTC)
    with x.context.scope():
        freshness.record_refresh("sales", at=when)
    with y.context.scope():
        assert freshness.last_refreshed("sales") is None
    with x.context.scope():
        assert freshness.last_refreshed("sales") == when
    assert freshness.default_log().last_refreshed("sales") is None
    # A session's app keeps the workspace's times too.
    assert FlowDashApp(registry=e.components, **e.params)._freshness_log() is e.freshness_log
    server.close(["east"])
    with y.context.scope():
        assert freshness.last_refreshed("sales") is None


@pytest.mark.parametrize("order", [("charts", "annual"), ("annual", "charts")])
def test_only_the_owner_registers_its_pages(env, tmp_path, servers, order):
    from panel_flowdash.app import FlowDashApp

    annual = _project(tmp_path, "annual")
    path = _config(
        tmp_path,
        f"""
        charts:
          directory: {COMPLEX}
        annual:
          directory: {annual}
          namespaces: [annual, complex_dataflow]
        """,
    )
    server = servers(path)
    runtimes = {key: server.runtime(key) for key in order}
    pages = {
        key: set(FlowDashApp(registry=r.components, **r.params)._page_entries)
        for key, r in runtimes.items()
    }
    assert "Components/state_filter" in pages["charts"]
    assert pages["annual"] == set()
    shared = runtimes["annual"].components["Components/state_filter"]
    assert shared.metadata.component and not shared.metadata.page
    assert runtimes["charts"].components["Components/state_filter"].metadata.page


def _state_databases(state_dir) -> list:
    from sqlalchemy.engine import make_url

    from panel_flowdash import database

    target = str((state_dir / STATE_DB).resolve())
    keys = [*sql_store._DATABASES, *database._STORES]
    return [k for k in keys if make_url(k[0]).database == target]


def test_a_failed_build_releases_the_database_it_opened(env, tmp_path, servers, monkeypatch):
    from panel_flowdash import AssetModel

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    runtime.store.save_asset(
        AssetModel.from_dict({"asset_id": "a", "title": "A", "user_id": "me"})
    )
    server.close()
    assert _state_databases(runtime.state_dir) == []

    # A failure after the database was acquired releases it too.
    def fail(state_dir):
        raise RuntimeError("cannot mark")

    monkeypatch.setattr(workspaces_module, "_mark_seeded", fail)
    (runtime.state_dir / SEEDED_MARKER).unlink()
    with pytest.raises(RuntimeError, match="cannot mark"):
        server.runtime("one")
    server.close()
    assert _state_databases(runtime.state_dir) == []
    assert project_module._RESTRICTED == {}


@pytest.mark.parametrize("mount", ["/w/june", "not a mount"])
def test_building_routes_keeps_the_environment_releasable(env, tmp_path, servers, mount):
    june, july = _project(tmp_path, "june"), _project(tmp_path, "july")
    server = servers(
        _config(tmp_path, f"june:\n  directory: {june}\njuly:\n  directory: {july}\n")
    )
    runtime = server.runtime("june")
    server.runtime("july")
    try:
        runtime.build_routes(mount=mount)
    except ValueError:
        assert mount == "not a mount"
    server.close(["june"])
    assert june.resolve() not in project_module._RESTRICTED
    assert runtime.state_dir not in project_module._RESTRICTED
    assert july.resolve() in project_module._RESTRICTED
    server.close()
    assert project_module._RESTRICTED == {}


def test_closing_goes_on_past_a_failure(env, tmp_path, servers):
    class Broken:
        def __init__(self, entry, server):
            self.state_dir = server.config.state_dir(entry.key)

        def close(self):
            raise RuntimeError("cannot close")

    register_kind("broken", Broken)
    try:
        one = _project(tmp_path, "one")
        path = _config(
            tmp_path,
            f"bad:\n  directory: {tmp_path}\n  kind: broken\none:\n  directory: {one}\n",
        )
        server = servers(path)
        server.runtime("bad")
        runtime = server.runtime("one")
        database = server.database
        with pytest.raises(RuntimeError, match="cannot close"):
            server.close()
    finally:
        unregister_kind("broken")
    assert runtime._closed
    assert _state_databases(runtime.state_dir) == []
    assert database.db not in sql_store._DATABASES.values()
    assert project_module._RESTRICTED == {}
    assert server.runtimes() == {}


def test_a_runtime_closed_directly_is_built_again(env, tmp_path, servers):
    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    runtime.close()
    runtime.close()
    again = server.runtime("one")
    assert again is not runtime and not again.closed
    assert again.store.all_assets() == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_seeding_creates_private_state(env, tmp_path, servers):
    import stat

    one = _project(tmp_path, "one", {PROJECT_FILE: "title: One\n", "logo.svg": "<svg/>"})
    (one / PROJECT_FILE).write_text("title: One\ntheme:\n  logo: logo.svg\n")
    one.chmod(0o700)
    (one / PROJECT_FILE).chmod(0o600)
    (one / "logo.svg").chmod(0o644)
    previous = os.umask(0o002)
    try:
        runtime = servers(_config(tmp_path, f"one:\n  directory: {one}\n")).runtime("one")
    finally:
        os.umask(previous)

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    assert mode(tmp_path / "state") == 0o700
    assert mode(runtime.state_dir) == 0o700
    assert mode(runtime.state_dir / SEEDED_MARKER.parent) == 0o700
    assert mode(runtime.state_dir / PROJECT_FILE) == 0o600
    assert mode(runtime.state_dir / "logo.svg") == 0o600


def test_check_refuses_a_null_directory(env, tmp_path, capsys):
    path = _config(tmp_path, "one:\n  directory: null\n")
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(path)])
    assert info.value.code == 1
    assert "workspaces.yaml:5:" in (err := capsys.readouterr().err)
    assert "workspaces.one.directory: needs a path." in err
    assert sorted(os.listdir(tmp_path)) == ["workspaces.yaml"]


def test_check_refuses_a_state_directory_that_is_a_file(env, tmp_path, capsys):
    one = _project(tmp_path, "one")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "store").write_text("x")
    path = _config(tmp_path, f"store:\n  directory: {one}\n")
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(path)])
    assert info.value.code == 1
    err = capsys.readouterr().err
    assert "workspaces.yaml:4:" in err and "workspaces.store:" in err and "is a file" in err
    assert sorted(os.listdir(tmp_path / "state")) == ["store"]
    assert (tmp_path / "state" / "store").read_text() == "x"


STORAGE_SECTIONS = [
    "database:\n  prefix: custom_\n",
    "stores:\n  local: {type: json, path: ./local}\n",
    "store_routing:\n  - {default: local}\n",
    "stores:\n  local: {type: json, path: ./local}\nstore_routing:\n  - {default: local}\n",
]


@pytest.mark.parametrize("section", STORAGE_SECTIONS)
async def test_a_project_cannot_choose_where_assets_live(env, tmp_path, servers, section):
    one = _project(tmp_path, "one", {PROJECT_FILE: "title: One\n" + section})
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    # Refused by the section's own loader when incomplete, else by the app.
    refused = rf"one[\\/]{PROJECT_FILE}:2:1: .*(the server decides|requires)"
    with pytest.raises(WorkspaceError, match=refused):
        server.runtime("one")
    assert (
        not (tmp_path / "local").exists() and not (tmp_path / "state" / "one" / "local").exists()
    )

    # The same on a reload: routes and schedules read the project file again.
    (tmp_path / "state" / "one" / PROJECT_FILE).write_text("title: One\n")
    runtime = server.runtime("one")
    (runtime.state_dir / PROJECT_FILE).write_text("title: One\n" + section)
    with pytest.raises(WorkspaceError, match=refused):
        runtime.build_routes(mount="/w/one")
    assert runtime.start_schedules() is None
    with pytest.raises(ProjectError, match=refused):
        app_module.FlowDashApp._without_session(runtime.components, **runtime.params)
    assert not (runtime.state_dir / "local").exists()


@pytest.fixture
def no_named_stores(monkeypatch):
    """Record every attempt of the app to resolve stores from a project file."""
    calls = []

    def record(name):
        def opened(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} called")

        return opened

    for name in ("database_config", "stores", "project_store"):
        monkeypatch.setattr(app_module, name, record(name))
    return calls


@pytest.mark.parametrize("section", STORAGE_SECTIONS)
async def test_a_save_between_reads_never_opens_a_named_store(
    env, tmp_path, servers, monkeypatch, no_named_stores, section
):
    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    state = server.config.state_dir("one")
    load = app_module.FlowDashApp._load_project.__func__

    def load_then_save(cls, *args, **kwargs):
        # Another process saves the project file just after this read.
        project = load(cls, *args, **kwargs)
        (state / PROJECT_FILE).write_text("title: One\n" + section)
        return project

    monkeypatch.setattr(app_module.FlowDashApp, "_load_project", classmethod(load_then_save))

    def clean():
        (state / PROJECT_FILE).write_text("title: One\n")

    runtime = server.runtime("one")
    assert runtime.app.store is runtime.store
    clean()
    runtime.build_routes(mount="/w/one")
    clean()
    # What a session or a schedule builds: the snapshot it read, with the runtime's stores.
    app = app_module.FlowDashApp._without_session(runtime.components, **runtime.params)
    assert app.store is runtime.store
    assert app._usage_ledger() is runtime.ledger and app._audit_trail() is runtime.audit
    clean()
    assert runtime.start_schedules().context.assets is runtime.store
    assert no_named_stores == []
    assert not (state / "local").exists()


@pytest.fixture
def disposed(monkeypatch):
    """Record the databases whose connections are closed."""
    closed = []
    dispose = sql_store.Database.dispose

    def record(self):
        closed.append(self)
        dispose(self)

    monkeypatch.setattr(sql_store.Database, "dispose", record)
    return closed


def test_closing_releases_only_the_database_the_runtime_opened(env, tmp_path, servers, disposed):
    from panel_flowdash import database

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    state = server.config.state_dir("one")
    state.mkdir(parents=True)
    # Someone else's pool on the same file, with the default prefix.
    other = database.stores(database.DatabaseConfig(sqlite_url(state / STATE_DB), "flowdash_"))
    runtime = server.runtime("one")
    assert runtime.store.db is not other[0].db
    server.close()
    assert disposed == [runtime.store.db]
    assert other in database._STORES.values()
    assert other[0].db in sql_store._DATABASES.values()
    _forget_stores(other)


def _forget_stores(stores):
    from panel_flowdash import database

    for key in [k for k, v in database._STORES.items() if v is stores]:
        database._STORES.pop(key)
    for key in [k for k, v in sql_store._DATABASES.items() if v is stores[0].db]:
        sql_store._DATABASES.pop(key)
    stores[0].db.dispose()


def test_a_build_failing_before_the_database_releases_nothing(env, tmp_path, servers, disposed):
    from panel_flowdash import database

    one = _project(tmp_path, "one", {PROJECT_FILE: SECRET_STORE})
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    state = server.config.state_dir("one")
    state.mkdir(parents=True)
    other = database.stores(database.DatabaseConfig(sqlite_url(state / STATE_DB), "flowdash_"))
    with pytest.raises(WorkspaceError, match="PANEL_OAUTH_SECRET"):
        server.runtime("one")
    # Only the runtime's own database, opened before the project file was read, is closed.
    assert other[0].db not in disposed and len(disposed) == 1
    assert other in database._STORES.values()
    _forget_stores(other)


def test_a_build_failing_after_the_stores_releases_their_database(
    env, tmp_path, servers, monkeypatch, disposed
):
    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    opened = []
    open_storage = workspaces_module.WorkspaceRuntime._open_storage

    def record(self):
        options = open_storage(self)
        opened.append(self._db)
        return options

    def fail(self):
        raise RuntimeError("cannot read the permissions")

    monkeypatch.setattr(workspaces_module.WorkspaceRuntime, "_open_storage", record)
    monkeypatch.setattr(app_module.FlowDashApp, "_apply_project_permissions", fail)
    with pytest.raises(RuntimeError, match="cannot read the permissions"):
        server.runtime("one")
    assert disposed == opened and len(opened) == 1
    assert project_module._RESTRICTED == {}


def test_a_direct_close_does_not_tear_down_its_replacement(env, tmp_path, servers, monkeypatch):
    import threading

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    inside, release = threading.Event(), threading.Event()
    stop = type(runtime)._stop_schedules

    def paused(self):
        if self is runtime:
            inside.set()
            assert release.wait(30)
        stop(self)

    monkeypatch.setattr(type(runtime), "_stop_schedules", paused)
    closer = threading.Thread(target=runtime.close)
    closer.start()
    replacement = []
    try:
        assert inside.wait(30)
        # The teardown holds the server lock: no replacement can be built until it is done.
        assert not server._lock.acquire(blocking=False)
    finally:
        release.set()
    closer.join(30)
    replacement.append(server.runtime("one"))
    (again,) = replacement
    assert again is not runtime and not again.closed
    assert again.store.db is not runtime.store.db
    assert project_module._RESTRICTED[one.resolve()] is again.app._environ
    again.store.all_assets()


@pytest.mark.parametrize("explicit", [False, True])
def test_check_refuses_a_file_as_the_state_root(env, tmp_path, capsys, explicit):
    one = _project(tmp_path, "one")
    (tmp_path / "state").write_text("x")
    text = "server:\n  state: state\n" if explicit else ""
    path = tmp_path / "workspaces.yaml"
    path.write_text(text + f"workspaces:\n  one:\n    directory: {one}\n")
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(path)])
    assert info.value.code == 1
    assert "workspaces.yaml:" in (err := capsys.readouterr().err) and "is not a directory" in err
    assert (tmp_path / "state").read_text() == "x"
    with pytest.raises(ValueError, match="is a file"):
        workspace_state_dir(tmp_path / "state", "one")


async def test_a_failed_schedule_restart_keeps_the_running_scheduler(env, tmp_path, servers):
    import panel as pn

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    scheduler = runtime.start_schedules()
    assert any(name.endswith(scheduler.name) for name in pn.state._scheduled)
    # The project now reads a variable outside the allowlist: the restart fails.
    (runtime.state_dir / PROJECT_FILE).write_text(SECRET_STORE)
    assert runtime.start_schedules() is None
    assert runtime._scheduler is scheduler
    server.close()
    assert not any(name.endswith(scheduler.name) for name in pn.state._scheduled)
    assert project_module._RESTRICTED == {}


def test_a_closed_runtime_opens_nothing_again(env, tmp_path, servers, monkeypatch):
    import panel as pn

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    runtime.close()
    opened = []
    monkeypatch.setattr(sql_store.Database, "__init__", lambda self, *a, **k: opened.append(self))
    scheduled = dict(pn.state._scheduled)
    with pytest.raises(WorkspaceError, match="is closed"):
        runtime.start_schedules()
    with pytest.raises(WorkspaceError, match="is closed"):
        runtime.build_routes(mount="/w/one")
    assert opened == []
    assert pn.state._scheduled == scheduled
    assert project_module._RESTRICTED == {}


def test_a_state_root_problem_is_reported_once_without_its_value(env, tmp_path, capsys):
    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    root = tmp_path / "hidden-state-root-value"
    root.write_text("x")
    env.setenv("TEST_STATEDIR", str(root))
    path = tmp_path / "workspaces.yaml"
    path.write_text(
        "server:\n  state: '${TEST_STATEDIR}'\n"
        f"workspaces:\n  one:\n    directory: {one}\n  two:\n    directory: {two}\n"
    )
    with pytest.raises(SystemExit) as info:
        main(["workspaces", "check", str(path)])
    assert info.value.code == 1
    err = capsys.readouterr().err
    assert "hidden-state-root-value" not in err
    assert err.count("ERROR:") == 1 and "server.state: is not a directory." in err


SAVED_STORAGE = {
    "database": "database:\n  url: sqlite:///alternate.db\n",
    "stores": "stores:\n  local: {type: json, path: ./local}\n",
    "store_routing": "store_routing:\n  - {default: local}\n",
}


def _opened() -> set:
    from panel_flowdash import database

    return {*sql_store._DATABASES, *database._STORES}


def _files(root) -> set:
    # SQLite's and the project file's companion files come and go with each write.
    return {
        p for p in root.rglob("*") if not p.name.endswith(("-wal", "-shm", "-journal", ".lock"))
    }


@pytest.mark.parametrize("section", list(SAVED_STORAGE))
async def test_a_saved_storage_section_reaches_no_entry_point(env, tmp_path, servers, section):
    from panel_flowdash import users
    from panel_flowdash.ai import ledger_for
    from panel_flowdash.audit import trail_for
    from panel_flowdash.database import database_config

    env.setenv("FLOWDASH_DATABASE_URL", f"sqlite:///{tmp_path / 'operator.db'}")
    one = _project(tmp_path, "one")
    server = servers(
        _config(tmp_path, f"one:\n  directory: {one}\n  env: [FLOWDASH_DATABASE_URL]\n")
    )
    runtime = server.runtime("one")
    runtime.build_routes(mount="/w/one")
    scheduler = runtime.start_schedules()
    gate = users.mount_gate("/w/one")
    assert gate.directory(create=True) is not None
    state = runtime.state_dir
    opened, files = _opened(), _files(tmp_path)

    # Saved by another process, or by hand, while the workspace runs.
    (state / PROJECT_FILE).write_text("title: One\n" + SAVED_STORAGE[section])
    refused = rf"{PROJECT_FILE}:2:1: {section}: the server decides"
    with pytest.raises(users.DirectoryUnavailable, match=refused):
        gate.directory()
    with pytest.raises(users.DirectoryUnavailable, match=refused):
        scheduler.context.workspace_groups("sample")
    with pytest.raises(WorkspaceError, match=refused):
        runtime.build_routes(mount="/w/one")
    with pytest.raises(ProjectError, match=refused):
        app_module.FlowDashApp._without_session(runtime.components, **runtime.params)
    with pytest.raises(ProjectError, match=refused):
        project_module.load_project(state / PROJECT_FILE)
    assert runtime.start_schedules() is None
    # The admin pages and anything else asking by directory get the runtime's own.
    assert ledger_for(state) is runtime.ledger and trail_for(state) is runtime.audit
    config = database_config(project_dir=state)
    assert config.url == sqlite_url(state / STATE_DB) and config.storage is not None

    assert _opened() == opened
    assert _files(tmp_path) == files

    server.close()
    with pytest.raises(users.DirectoryUnavailable, match="is closed"):
        gate.directory()
    assert _opened() == opened
    assert _files(tmp_path) == files


def test_the_user_directory_uses_the_runtime_database(env, tmp_path, servers):
    from panel_flowdash import users

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    runtime.build_routes(mount="/w/one")
    opened = _opened()
    directory = users.mount_gate("/w/one").directory(create=True)
    assert directory.db is runtime.store.db
    assert _opened() == opened


def _served(path):
    from types import SimpleNamespace
    from unittest.mock import patch

    from bokeh.document import Document
    from panel.io.state import set_curdoc

    doc = Document()
    request = SimpleNamespace(
        path=path, app_path=path, arguments={}, cookies={}, headers={}, uri=path
    )
    context = SimpleNamespace(id="session", session=None, request=request, server_context=None)
    return doc, patch.object(Document, "session_context", context), set_curdoc(doc)


async def test_the_first_session_starts_the_schedules_through_the_runtime(env, tmp_path, servers):
    import panel as pn

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    runtime = server.runtime("one")
    (factory,) = runtime.build_routes(mount="/w/one").values()
    assert runtime._scheduler is None
    _, context, curdoc = _served("/w/one")
    with context, curdoc:
        factory()
    scheduler = runtime._scheduler
    assert scheduler is not None and scheduler.context is not None
    assert [n for n in pn.state._scheduled if n.endswith(scheduler.name)]
    server.close()
    assert scheduler.context is None
    assert not [n for n in pn.state._scheduled if n.endswith(scheduler.name)]


def test_a_retained_route_refuses_once_its_runtime_is_closed(env, tmp_path, servers, monkeypatch):
    import panel as pn

    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    (factory,) = server.runtime("one").build_routes(mount="/w/one").values()
    server.close()
    opened = []
    init = sql_store.Database.__init__

    def record(self, *args, **kwargs):
        opened.append(self)
        init(self, *args, **kwargs)

    monkeypatch.setattr(sql_store.Database, "__init__", record)
    scheduled = dict(pn.state._scheduled)
    _, context, curdoc = _served("/w/one")
    with context, curdoc, pytest.raises(WorkspaceError, match="is closed"):
        factory()
    assert opened == [] and pn.state._scheduled == scheduled
    assert project_module._RESTRICTED == {}

    # Nor through the runtime built to replace it.
    again = server.runtime("one")
    restricted = dict(project_module._RESTRICTED)
    opened.clear()
    _, context, curdoc = _served("/w/one")
    with context, curdoc, pytest.raises(WorkspaceError, match="is closed"):
        factory()
    assert opened == [] and project_module._RESTRICTED == restricted
    assert again._scheduler is None


def test_a_failed_server_database_sync_releases_its_pool(
    env, tmp_path, servers, monkeypatch, disposed
):
    one = _project(tmp_path, "one")
    server = servers(_config(tmp_path, f"one:\n  directory: {one}\n"))
    sync = ServerDatabase.sync_config

    def fail(self, config, by="workspaces.yaml"):
        raise RuntimeError("cannot sync")

    monkeypatch.setattr(ServerDatabase, "sync_config", fail)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="cannot sync"):
            _ = server.database
    assert len(disposed) == 2 and disposed[0] is not disposed[1]
    monkeypatch.setattr(ServerDatabase, "sync_config", sync)
    database = server.database
    assert database.db not in disposed and server.database is database
    assert [w["key"] for w in database.workspaces(server.config)] == ["one"]
