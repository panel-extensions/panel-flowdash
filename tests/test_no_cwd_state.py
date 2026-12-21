"""An app leaves no files in the working directory unless it is told to keep them there."""

import pathlib
import shutil
import sys
import urllib.parse

import panel as pn
import pytest

from panel_flowdash import ai, app as app_module
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.command import main
from panel_flowdash.command.serve import _project_options
from panel_flowdash.database import DATABASE_ENV, database_config, stores
from panel_flowdash.oauth_routes import build_project_oauth_context
from panel_flowdash.project import PROJECT_FILE, Project, parse_project
from panel_flowdash.routing_store import project_store
from panel_flowdash.schedules import Schedule
from panel_flowdash.users import (
    USERS_DATABASE_ENV,
    DirectoryUnavailable,
    directory_for,
    directory_url,
)


@pytest.fixture
def cwd(monkeypatch, tmp_path):
    """Run in an empty working directory, which the settings file resolves against."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    monkeypatch.delenv(USERS_DATABASE_ENV, raising=False)
    monkeypatch.setattr(app_module, "_working_settings_dir", pathlib.Path.cwd)
    monkeypatch.setattr(app_module, "_SETTINGS_PROJECTS", {})
    monkeypatch.setattr(ai, "_LEDGERS", {})
    return tmp_path


def _use(app):
    app._first_visit()
    ledger = app._usage_ledger()
    ledger.see("ada", ["analysts"])
    ledger.add("openai:gpt-5", 0.5, user="ada")
    ledger.record("ada", "delete", asset="sales")
    ledger.set_preference("ada", "home", "browse")
    ledger.opened("sales")
    ledger.flush_opens()
    return ledger


def test_an_app_without_a_project_dir_leaves_the_working_directory_empty(cwd):
    ledger = _use(FlowDashApp(registry={}, store=MemoryAssetStore()))

    assert ledger.spent("openai:gpt-5") == 0.5
    assert ledger.preference("ada", "home") == "browse"
    assert list(cwd.iterdir()) == []


def test_reading_the_usage_of_a_project_with_none_yet_creates_nothing(cwd):
    app = FlowDashApp(
        registry={},
        store=MemoryAssetStore(),
        project_dir=str(cwd),
        project=Project(str(cwd / PROJECT_FILE)),
    )

    assert app._first_visit()
    ledger = app._usage_ledger()
    assert ledger.people() == {}
    assert ledger.spent("openai:gpt-5") == 0.0
    assert ledger.person_spent("openai:gpt-5", "ada") == 0.0
    assert ledger.preference("ada", "home") is None
    assert ledger.admin_log() == []
    assert list(cwd.iterdir()) == []


def test_a_project_dir_keeps_its_usage_in_its_flowdash_folder(cwd, tmp_path_factory):
    project_dir = tmp_path_factory.mktemp("project")

    _use(FlowDashApp(registry={}, store=MemoryAssetStore(), project_dir=str(project_dir)))

    assert (project_dir / ai.USAGE_FILE).is_file()
    assert list(cwd.iterdir()) == []
    ai._LEDGERS.clear()
    ledger = ai.ledger_for(project_dir)
    assert ledger.spent("openai:gpt-5") == 0.5
    assert "ada" in ledger.people()


@pytest.fixture
def project_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("project")


def test_a_served_project_keeps_session_state_beside_its_pages(cwd, project_dir):
    pytest.importorskip("sqlalchemy")
    example = pathlib.Path(__file__).parents[1] / "examples" / "basic"
    shutil.copytree(example, project_dir, dirs_exist_ok=True)
    routes = FlowDashApp.build_routes(project_dir=project_dir, store=MemoryAssetStore())
    app = routes["/"]()
    app._settings_project().set("general", {"tile_titles": False})
    _use(app)
    app._audit_trail().record("open", person="ada")
    app._schedule_store().save(Schedule("sales", "ada", subscribers=["ada"]))
    app._user_directory(create=True).set_access(mode="invited")

    assert "tile_titles: false" in (project_dir / PROJECT_FILE).read_text()
    for name in ("usage.json", "audit.jsonl", "schedules.json", "users.db"):
        assert (project_dir / ".flowdash" / name).is_file()
    assert list(cwd.iterdir()) == []


def test_a_project_file_alone_never_asks_for_the_working_directory(cwd, project_dir, monkeypatch):
    pytest.importorskip("sqlalchemy")
    path = project_dir / PROJECT_FILE
    path.write_text("database: sqlite:///flowdash.db\nusers:\n  url: sqlite:///people.db\n")
    monkeypatch.setattr(app_module, "_working_settings_dir", lambda: pytest.fail("read cwd"))
    app = FlowDashApp.build_routes(registry={}, project=path)["/"]()
    app._user_directory(create=True).set_access(mode="invited")

    assert (project_dir / "flowdash.db").is_file()
    assert (project_dir / "people.db").is_file()
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("source", ["directory", "file", "loaded"])
def test_routes_bind_relative_paths_before_the_first_session(
    cwd, project_dir, monkeypatch, source
):
    pytest.importorskip("sqlalchemy")
    text = "database: sqlite:///flowdash.db\n"
    (project_dir / PROJECT_FILE).write_text(text)
    monkeypatch.chdir(project_dir.parent)
    path = pathlib.Path(project_dir.name) / PROJECT_FILE
    if source == "directory":
        routes = FlowDashApp.build_routes(project_dir=project_dir.name, registry={})
    else:
        project = parse_project(text, path) if source == "loaded" else path
        routes = FlowDashApp.build_routes(project=project, registry={})

    monkeypatch.chdir(cwd)
    app = routes["/"]()
    assert (project_dir / "flowdash.db").is_file()
    config = database_config("sqlite:///flowdash.db", project_dir=project_dir)
    assert app.store is stores(config)[0]
    assert list(cwd.iterdir()) == []


async def test_schedules_open_the_project_database_before_the_first_session(
    cwd, project_dir, monkeypatch
):
    pytest.importorskip("sqlalchemy")
    (project_dir / PROJECT_FILE).write_text("database: sqlite:///flowdash.db\n")
    monkeypatch.chdir(project_dir.parent)
    scheduler = FlowDashApp.start_schedules(project_dir=project_dir.name, registry={})
    assert scheduler is not None
    pn.state.cancel_task(scheduler.name)
    monkeypatch.chdir(cwd)
    scheduler.context.schedules.save(Schedule("sales", "ada", subscribers=["ada"]))

    assert (project_dir / "flowdash.db").is_file()
    assert (project_dir / ".flowdash/schedules.json").is_file()
    assert list(cwd.iterdir()) == []


_FILE_STORE = """
stores:
  local: {type: object, url: 'file://team%20assets', last_writer_wins: true}
store_routing: [{default: local}]
"""


@pytest.mark.parametrize("source", ["file", "loaded", "in_memory"])
def test_named_file_store_uses_the_project_directory(cwd, project_dir, source):
    if source == "file":
        project = PROJECT_FILE
        (project_dir / project).write_text(_FILE_STORE)
    else:
        project = parse_project(_FILE_STORE, PROJECT_FILE if source == "loaded" else None)
    app = FlowDashApp.build_routes(project_dir=project_dir, registry={}, project=project)["/"]()
    asset = app.store.create_asset("ada", "Sales")

    assert (project_dir / "team assets" / f"{asset.asset_id}.json").is_file()
    assert list(cwd.iterdir()) == []


def test_relative_file_store_requires_a_project_directory(cwd):
    with pytest.raises(ValueError, match="absolute file://"):
        project_store(parse_project(_FILE_STORE, None))
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize(
    "path", [pathlib.Path(PROJECT_FILE), pathlib.Path("nested") / PROJECT_FILE]
)
def test_storage_resolves_a_loaded_project_against_the_given_directory(cwd, project_dir, path):
    pytest.importorskip("sqlalchemy")
    project = parse_project(_FILE_STORE + "database: sqlite:///flowdash.db\n", path)
    directory = project_dir / path.parent
    directory.mkdir(exist_ok=True)
    (project_dir / path).write_text(
        "database: sqlite:///new.db\nusers: {url: 'sqlite:///people.db'}\n"
    )

    config = database_config(project=project, project_dir=project_dir)
    assert config.url == f"sqlite:///{directory / 'flowdash.db'}"
    fresh = database_config(project=project, project_dir=project_dir, fresh=True)
    assert fresh.url == f"sqlite:///{directory / 'new.db'}"
    asset = project_store(project, project_dir=project_dir).create_asset("ada", "Sales")
    directory_for(project, project_dir=project_dir).set_access(mode="invited")

    assert (directory / "flowdash.db").is_file()
    assert (directory / "team assets" / f"{asset.asset_id}.json").is_file()
    assert (directory / "people.db").is_file()
    assert list(cwd.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="Creating symlinks may require privileges")
def test_project_directory_aliases_share_the_same_database_config(cwd, project_dir):
    alias = cwd / "alias"
    alias.symlink_to(project_dir, target_is_directory=True)
    url = "sqlite:///data.db"
    assert database_config(url, project_dir=alias) == database_config(url, project_dir=project_dir)


@pytest.mark.skipif(sys.platform == "win32", reason="Creating symlinks may require privileges")
def test_user_directory_refuses_a_broken_project_link(cwd, project_dir):
    (project_dir / PROJECT_FILE).symlink_to(project_dir / "missing.yaml")
    with pytest.raises(DirectoryUnavailable, match="link to nothing"):
        directory_for(Project(PROJECT_FILE), project_dir=project_dir)
    assert list(cwd.iterdir()) == []


def test_oauth_uses_the_same_relative_project_file(cwd, project_dir):
    pytest.importorskip("sqlalchemy")
    (project_dir / "settings.yaml").write_text("database: sqlite:///flowdash.db\n")
    context = build_project_oauth_context(
        project_dir=project_dir, project_file=pathlib.Path("settings.yaml")
    )
    context.get_manager()
    assert (project_dir / "flowdash.db").is_file()
    assert list(cwd.iterdir()) == []


def test_serve_resolves_the_python_projects_database_beside_its_init_file(cwd, project_dir):
    class Settings:
        database_url = "sqlite:///assets.db"

    options = _project_options(Settings, project_dir)
    project = Project(str(cwd / PROJECT_FILE))
    config = database_config(options["database_url"], project)
    assert config.url == f"sqlite:///{project_dir / 'assets.db'}"


def test_migrate_uses_the_project_database_by_default(cwd, project_dir):
    pytest.importorskip("sqlalchemy")
    (project_dir / PROJECT_FILE).write_text("database: sqlite:///flowdash.db\n")
    main(["store", "migrate", str(project_dir)])
    assert (project_dir / "flowdash.db").is_file()
    assert list(cwd.iterdir()) == []


def test_migrate_resolves_an_explicit_destination_from_the_command_line(cwd, project_dir):
    pytest.importorskip("sqlalchemy")
    (project_dir / PROJECT_FILE).write_text("database: sqlite:///flowdash.db\n")
    main(["store", "migrate", str(project_dir), "--to", "sqlite:///export.db"])
    assert (cwd / "export.db").is_file()
    assert not (project_dir / "export.db").exists()


@pytest.mark.parametrize(
    "url",
    [
        "sqlite://",
        "sqlite:///:memory:",
        "sqlite:///file:cache?mode=memory&uri=true",
        "sqlite:///file:cache?mode=memory&uri=True",
        "sqlite:///file:cache?mode=memory&uri=1",
        "sqlite:////data.db",
        "postgresql://db/app",
    ],
)
def test_non_file_and_absolute_urls_are_unchanged(project_dir, url):
    project = parse_project(f"database: '{url}'", project_dir / PROJECT_FILE)
    assert database_config(project=project, environ={}).url == url
    assert directory_url({"url": url}, project_dir=project_dir)[0] == url


def test_operator_urls_are_not_project_settings(project_dir):
    project = parse_project("database: sqlite:///data.db", project_dir / PROJECT_FILE)
    operator = "sqlite:///operator.db"
    assert database_config(project=project, environ={DATABASE_ENV: operator}).url == operator
    assert (
        directory_url({}, project_dir=project_dir, environ={USERS_DATABASE_ENV: operator})[0]
        == operator
    )


def test_sqlite_urls_keep_the_driver_and_query_options(project_dir, monkeypatch):
    monkeypatch.chdir(project_dir.parent)
    url = "sqlite+pysqlite:///${DB}?timeout=5"
    resolved, _ = directory_url(
        {"url": url}, project_dir=project_dir.name, environ={"DB": "users.db"}
    )
    assert resolved == f"sqlite+pysqlite:///{project_dir / 'users.db'}?timeout=5"


@pytest.mark.parametrize("uri", ["true", "Yes"])
def test_sqlite_file_uri_opens_the_project_database(cwd, project_dir, uri):
    pytest.importorskip("sqlalchemy")
    url = f"sqlite:///file:data.db?uri={uri}"
    config = database_config(url, project_dir=project_dir)
    assert config.url == f"sqlite:///file:{project_dir.as_posix()}/data.db?uri={uri}"
    stores(config)
    assert (project_dir / "data.db").is_file()
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///%2Fx.db",
        "sqlite:///C%3A%5CUsers%5Cada%5Cflowdash.db",
        "sqlite:///file:%2Fx.db?uri=true",
    ],
)
def test_encoded_sqlite_paths_resolve_as_the_installed_sqlalchemy_opens_them(
    url, monkeypatch, tmp_path
):
    from sqlalchemy.engine import make_url

    from panel_flowdash import database

    class WindowsPath(pathlib.PureWindowsPath):
        def resolve(self):
            return self

    monkeypatch.setattr(database, "Path", WindowsPath)
    opened = make_url(url).database
    if "uri=true" in url:
        opened = urllib.parse.unquote(opened.removeprefix("file:"))
    absolute = opened.startswith("/") or pathlib.PureWindowsPath(opened).is_absolute()
    result = database.project_sqlite_url(url, tmp_path)
    assert (result == url) is absolute
    if not absolute:
        moved = make_url(result).database
        if "uri=true" in url:
            moved = urllib.parse.unquote(moved.removeprefix("file:"))
        assert moved.replace("\\", "/").startswith(tmp_path.as_posix())


def test_a_relative_sqlite_url_resolves_without_sqlalchemy(tmp_path, monkeypatch):
    from panel_flowdash import database

    for name in ("sqlalchemy", "sqlalchemy.engine"):
        monkeypatch.setitem(sys.modules, name, None)
    result = database.project_sqlite_url("sqlite:///x.db", tmp_path)
    assert result == f"sqlite:///{(tmp_path.resolve() / 'x.db')}"
