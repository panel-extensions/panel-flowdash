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


def test_a_state_directory_cannot_escape_through_a_link(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "evil").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="outside"):
        workspace_state_dir(state, "evil")
    assert workspace_state_dir(state, "fine") == (state / "fine").resolve()


def test_closing_one_runtime_leaves_the_other_working(env, tmp_path, servers):
    from panel_flowdash import AssetModel

    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    path = _config(tmp_path, f"one:\n  directory: {one}\ntwo:\n  directory: {two}\n")
    server = servers(path)
    first, second = server.runtime("one"), server.runtime("two")
    url = first.params["database_url"]
    server.close(["one"])
    assert not any(key[0] == url for key in sql_store._DATABASES)
    assert first.directory.resolve() not in project_module._RESTRICTED
    assert second.directory.resolve() in project_module._RESTRICTED
    second.store.save_asset(AssetModel.from_dict({"asset_id": "x", "title": "X", "user_id": "me"}))
    assert second.store.find_by_id_or_title("x").title == "X"
    assert "one" not in server.runtimes()
    # Built again, it opens its database again and finds what it had.
    assert server.runtime("one").store.all_assets() == []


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
