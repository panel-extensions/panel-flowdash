"""Tests for exporting a project to an archive and importing it into another."""

import io
import json
import zipfile
from pathlib import Path

import pytest

from panel_flowdash import project as project_module
from panel_flowdash.asset_store import (
    CHAT_KIND,
    MODEL_VERSION,
    REPORT_KIND,
    AssetItem,
    AssetStore,
    MemoryAssetStore,
)
from panel_flowdash.audit import AuditTrail
from panel_flowdash.auth import Permission
from panel_flowdash.command import main
from panel_flowdash.project import PROJECT_FILE, Project, load_project
from panel_flowdash.project_archive import (
    ArchiveError,
    _incoming_section,
    apply_import,
    export_project,
    plan_import,
    read_archive,
    strip_secrets,
)
from panel_flowdash.sources import ConnectedSource, SourceRegistry
from panel_flowdash.turns import AssetTurn

from .fake_sources import FakeRegistry

ENCRYPTED = {"encrypted": "gAAAAABfakeciphertext", "key_id": "abc123"}

DEV_FILE = """\
general:
  admins: [local:ana]
  history_limit: 200
theme:
  title: Dev Fleet
  primary_color: "#006D77"
  logo: logo.svg
ai:
  default: openai:gpt-6-luna
  providers:
    openrouter:
      api_key: {encrypted: gAAAAABfakeciphertext, key_id: abc123}
    openai:
      api_key: ${DEV_OPENAI_KEY}
permissions:
  default_allow: false
  admin_groups: [admins]
components:
  panel_flowdash/image:
    enabled: false
"""


@pytest.fixture
def sections(monkeypatch):
    monkeypatch.setenv(
        "FLOWDASH_AI_ENV_VARS", "DEV_OPENAI_KEY,PROD_OPENAI_KEY,PROD_OPENROUTER_KEY"
    )
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)
    import panel_flowdash.admin.page  # noqa: F401

    return project_module._SECTIONS


def _project(directory, text=DEV_FILE):
    directory.mkdir(exist_ok=True)
    (directory / PROJECT_FILE).write_text(text)
    return load_project(directory / PROJECT_FILE, lazy=True)


def _asset(store, owner, title, kind="dashboard", source=None, **config):
    model = store.create_asset(owner, title, kind=kind)
    if source is not None:
        config["source"] = source
    model.items = [AssetItem(instance_id="n1", component_id="T/table", config=config)]
    store.save_asset(model)
    return model


@pytest.fixture
def dev(tmp_path, sections):
    project = _project(tmp_path / "dev")
    (tmp_path / "dev" / "logo.svg").write_text("<svg/>")
    store = MemoryAssetStore()
    sales = _asset(store, "ana", "Sales", source="dev_db", title_text="Q1")
    report = _asset(store, "ana", "Weekly", kind=REPORT_KIND)
    chat = _asset(store, "ana", "Ask about sales", kind=CHAT_KIND)
    store.append_history(sales.asset_id, {"type": "ARTIFACT_PUBLISHED", "value": "v1"})
    return project, store, {"sales": sales, "report": report, "chat": chat}


def _names(data):
    return set(zipfile.ZipFile(io.BytesIO(data)).namelist())


class TestExport:
    def test_the_archive_has_a_manifest_settings_assets_and_theme_files(self, dev):
        project, store, _ = dev
        data = export_project(project, store, exported_by="local:ana")
        archive = read_archive(data)
        manifest = archive.manifest
        assert manifest["format"] == "flowdash-project"
        assert manifest["format_version"] == 1
        assert manifest["model_version"] == MODEL_VERSION == 4
        assert manifest["project_file_version"] == 1
        assert manifest["flowdash_version"]
        assert manifest["exported_by"] == "local:ana"
        assert manifest["sections"] == ["ai", "components", "general", "permissions", "theme"]
        assert manifest["files"] == ["logo.svg"]
        assert {a["title"] for a in manifest["assets"]} == {"Sales", "Weekly"}
        assert archive.files == {"logo.svg": b"<svg/>"}
        assert archive.sections["permissions"] == {
            "default_allow": False,
            "admin_groups": ["admins"],
        }
        assert manifest["sources"] == [{"name": "dev_db", "kind": None}]

    def test_chats_and_history_only_on_request(self, dev):
        project, store, assets = dev
        names = _names(export_project(project, store))
        assert f"assets/{assets['chat'].asset_id}.json" not in names
        assert not any(n.endswith(".history.json") for n in names)
        data = export_project(project, store, kinds=("dashboard", "report", "chat"), history=True)
        names = _names(data)
        assert f"assets/{assets['chat'].asset_id}.json" in names
        assert read_archive(data).histories == {
            assets["sales"].asset_id: [{"type": "ARTIFACT_PUBLISHED", "value": "v1"}]
        }

    def test_no_secret_reaches_the_archive(self, dev, monkeypatch):
        project, store, _ = dev
        monkeypatch.setenv("DEV_OPENAI_KEY", "sk-live-should-never-be-written")
        path = Path(project.path)
        path.write_text(
            path.read_text() + "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
            "      url: https://user:hunter2@mcp.example.com/sse\n"
            "      headers: {Authorization: Bearer abcdef123456}\n"
            "      token: {encrypted: gAAAAAmcptoken, key_id: abc123}\n"
        )
        data = export_project(load_project(path, lazy=True), store)
        raw = b"".join(zipfile.ZipFile(io.BytesIO(data)).read(n) for n in _names(data)).decode(
            "utf-8", "replace"
        )
        for secret in ("gAAAA", "hunter2", "abcdef123456", "sk-live"):
            assert secret not in raw
        manifest = read_archive(data).manifest
        assert ["ai", "providers", "openrouter", "api_key"] in manifest["secrets_removed"]
        assert ["mcp", "servers", "warehouse", "url"] in manifest["secrets_removed"]
        assert "${DEV_OPENAI_KEY}" in raw
        assert manifest["variables"] == ["DEV_OPENAI_KEY"]

    def test_the_export_is_audited(self, dev, tmp_path):
        project, store, _ = dev
        trail = AuditTrail(tmp_path / "audit.jsonl")
        export_project(project, store, exported_by="local:ana", audit=trail)
        (entry,) = trail.entries()
        assert entry["kind"] == "project" and entry["action"] == "export"
        assert entry["person"] == "local:ana" and entry["assets"] == 2

    def test_sources_are_listed_without_credentials(self, dev):
        project, store, _ = dev

        class Registry(SourceRegistry):
            def kinds(self):
                return []

            def sources(self):
                return [
                    ConnectedSource(
                        "dev_db",
                        "postgres",
                        location="postgresql://ana:pw@db/sales",
                        values={"host": "db", "password": "pw"},
                    )
                ]

        manifest = read_archive(
            export_project(project, store, source_registry=Registry())
        ).manifest
        (source,) = manifest["sources"]
        assert source["values"] == {"host": "db"}
        assert "pw" not in source["location"]


def test_secret_defaults_and_asset_credentials_are_not_exported(dev):
    project, store, _ = dev
    assert strip_secrets({"api_key": "${KEY:-sample}"})[0] == {}
    model = _asset(store, "ana", "Fields", password="sample")
    store.append_history(model.asset_id, {"api_key": "sample"})
    archive = read_archive(export_project(project, store, history=True))
    saved = next(asset for asset in archive.assets if asset.asset_id == model.asset_id)
    assert "password" not in saved.items[0].config
    assert archive.histories[model.asset_id] == [{}]


def test_pending_question_and_history_round_trip_with_credentials_masked(dev):
    project, store, _ = dev
    url = "postgresql://user:example@host/db"
    model = _asset(store, "ana", f"Sales on {url}", api_key="example")
    model.turns.append(AssetTurn("t1", question=f"Read {url}?", status="pending"))
    store.save_asset(model)
    store.append_history(model.asset_id, {"question": f"Read {url}?"})
    archive = read_archive(export_project(project, store, history=True))
    saved = next(asset for asset in archive.assets if asset.asset_id == model.asset_id)
    masked = "postgresql://user:***@host/db"
    assert saved.turns[0].question == f"Read {masked}?"
    assert saved.title == f"Sales on {masked}"
    assert "api_key" not in saved.items[0].config
    assert archive.histories[model.asset_id] == [{"question": f"Read {masked}?"}]
    assert saved.title in {asset["title"] for asset in archive.manifest["assets"]}


def test_strip_secrets_keeps_references_and_plain_values():
    value = {
        "api_key": "${KEY}",
        "token_limit": 5,
        "password": "x",
        "nested": [ENCRYPTED, "plain"],
    }
    kept, removed = strip_secrets(value, ("s",))
    assert kept == {"api_key": "${KEY}", "token_limit": 5, "nested": [None, "plain"]}
    assert removed == [("s", "password"), ("s", "nested", 0)]


def test_strip_secrets_drops_keys_recognised_by_their_value(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_PASSWORD", "hunter2-correct-horse")
    value = {
        "base_url": "https://api.example.com/v1?key=abc123def",
        "model_args": ["sk-proj-abcdefghijklmnopqrstuvwx", "plain"],
        "header": "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "slack": "xoxb-1234567890-abcdef",
        "dsn": "postgresql://ops@db/prod?sslpassword=hunter2-correct-horse",
        "note": "uses hunter2-correct-horse",
        "url": "https://example.com/docs?keyword=sales",
    }
    kept, removed = strip_secrets(value)
    assert kept == {"model_args": [None, "plain"], "url": "https://example.com/docs?keyword=sales"}
    assert len(removed) == 6


class TestImport:
    def test_round_trip_into_an_empty_project(self, dev, tmp_path):
        project, store, assets = dev
        data = export_project(project, store, history=True)
        target = Project(str(tmp_path / "prod" / PROJECT_FILE))
        (tmp_path / "prod").mkdir()
        target_store = MemoryAssetStore()
        plan = plan_import(data, target, target_store, include_access=True)
        assert {r.status for r in plan.rows if r.kind != "secret"} == {"added", "unchecked"}
        result = apply_import(plan, target, target_store)
        assert result.ok, result.failed
        prod = load_project(tmp_path / "prod" / PROJECT_FILE)
        assert prod.raw("theme")["title"] == "Dev Fleet"
        assert prod.raw("ai")["providers"]["openai"] == {"api_key": "${DEV_OPENAI_KEY}"}
        assert "api_key" not in (prod.raw("ai")["providers"].get("openrouter") or {})
        assert (tmp_path / "prod" / "logo.svg").read_text() == "<svg/>"
        imported = target_store.get_asset(assets["sales"].asset_id)
        assert imported.title == "Sales" and imported.items[0].config["source"] == "dev_db"
        assert target_store.load_history(assets["sales"].asset_id) == [
            {"type": "ARTIFACT_PUBLISHED", "value": "v1"}
        ]
        again = plan_import(
            data,
            load_project(tmp_path / "prod" / PROJECT_FILE),
            target_store,
            include_access=True,
        )
        assert {r.status for r in again.rows if r.kind not in ("secret", "source")} == {
            "unchanged"
        }
        assert not again.changes

    def test_the_dry_run_changes_nothing_and_names_each_status(self, dev, tmp_path):
        project, store, assets = dev
        data = export_project(project, store)
        prod = _project(tmp_path / "prod", "theme:\n  title: Prod\n")
        prod_store = MemoryAssetStore()
        clash = _asset(prod_store, "bo", "Weekly", kind=REPORT_KIND, note="prod")
        changed = assets["sales"]
        prod_store.save_asset(
            type(changed).from_dict({**changed.to_dict(), "title": "Sales", "revision": None})
        )
        prod_store._dashboards[changed.asset_id].items[0].config["title_text"] = "Q2"
        before = (prod_store.all_assets(None), (tmp_path / "prod" / PROJECT_FILE).read_text())
        plan = plan_import(data, prod, prod_store)
        rows = {r.key: r for r in plan.rows}
        assert rows[f"asset:{changed.asset_id}"].status == "changed"
        conflict = rows[f"asset:{assets['report'].asset_id}"]
        assert (conflict.status, conflict.target, conflict.action) == (
            "conflict",
            clash.asset_id,
            "skip",
        )
        assert rows["section:theme"].status == "changed"
        assert rows["section:general"].status == "added"
        assert (
            prod_store.all_assets(None),
            (tmp_path / "prod" / PROJECT_FILE).read_text(),
        ) == before

    @pytest.mark.parametrize("policy", ["skip", "overwrite", "keep_both"])
    def test_conflict_policies(self, dev, tmp_path, policy):
        project, store, assets = dev
        data = export_project(project, store)
        prod = _project(tmp_path / "prod", "theme:\n  title: Prod\n  border_radius: 2\n")
        prod_store = MemoryAssetStore()
        clash = _asset(prod_store, "bo", "Weekly", kind=REPORT_KIND, note="prod")
        result = apply_import(plan_import(data, prod, prod_store, policy=policy), prod, prod_store)
        assert result.ok, result.failed
        reports = [m for m in prod_store.all_assets(REPORT_KIND)]
        theme = load_project(tmp_path / "prod" / PROJECT_FILE).raw("theme")
        if policy == "skip":
            assert [m.items[0].config for m in reports] == [{"note": "prod"}]
            assert theme == {"title": "Prod", "border_radius": 2}
        elif policy == "overwrite":
            (report,) = reports
            assert report.asset_id == clash.asset_id and report.items[0].config == {}
            assert theme == {"title": "Dev Fleet", "primary_color": "#006D77", "logo": "logo.svg"}
        else:
            assert sorted(m.title for m in reports) == ["Weekly", "Weekly (2)"]
            assert result.new_ids[assets["report"].asset_id] != clash.asset_id
            assert theme["title"] == "Prod" and theme["border_radius"] == 2
            assert theme["primary_color"] == "#006D77"

    def test_remaps_sources_variables_secrets_and_owner(self, dev, tmp_path):
        project, store, assets = dev
        data = export_project(project, store)
        prod = Project(str(tmp_path / PROJECT_FILE))
        prod_store = MemoryAssetStore()
        plan = plan_import(
            data,
            prod,
            prod_store,
            source_map={"dev_db": "prod_db"},
            env_map={"DEV_OPENAI_KEY": "PROD_OPENAI_KEY"},
            secrets={"ai.providers.openrouter.api_key": "${PROD_OPENROUTER_KEY}"},
            owner="ops",
        )
        assert not plan.secrets_needed()
        assert apply_import(plan, prod, prod_store).ok
        providers = load_project(tmp_path / PROJECT_FILE).raw("ai")["providers"]
        assert providers == {
            "openrouter": {"api_key": "${PROD_OPENROUTER_KEY}"},
            "openai": {"api_key": "${PROD_OPENAI_KEY}"},
        }
        sales = prod_store.get_asset(assets["sales"].asset_id)
        assert sales.items[0].config["source"] == "prod_db"
        assert sales.user_id == "ops"

    def test_a_secret_left_out_keeps_the_projects_own(self, dev, tmp_path):
        project, store, _ = dev
        data = export_project(project, store)
        prod = _project(
            tmp_path / "prod",
            "ai:\n  providers:\n    openrouter:\n"
            "      api_key: {encrypted: gAAAAprodkey, key_id: prod1}\n",
        )
        plan = plan_import(data, prod, MemoryAssetStore(), policy="overwrite")
        assert plan.secrets_needed() == []
        apply_import(plan, prod, MemoryAssetStore())
        providers = load_project(tmp_path / "prod" / PROJECT_FILE).raw("ai")["providers"]
        assert providers["openrouter"]["api_key"] == {
            "encrypted": "gAAAAprodkey",
            "key_id": "prod1",
        }

    def test_a_secret_must_be_a_reference(self, dev, tmp_path):
        project, store, _ = dev
        with pytest.raises(ArchiveError, match="reference"):
            plan_import(
                export_project(project, store),
                Project(str(tmp_path / PROJECT_FILE)),
                MemoryAssetStore(),
                secrets={"ai.providers.openrouter.api_key": "sk-plain"},
            )

    def test_merge_reports_missing_provider_secrets(self, dev, tmp_path):
        project, store, _ = dev
        target = _project(tmp_path / "prod", "ai:\n  default: openai:gpt-6-luna\n")
        plan = plan_import(
            export_project(project, store), target, MemoryAssetStore(), policy="keep_both"
        )
        assert plan.secrets_needed() == ["ai.providers.openrouter.api_key"]

    def test_missing_secrets_and_sources_are_reported(self, dev, tmp_path):
        project, store, _ = dev

        class Registry(SourceRegistry):
            def kinds(self):
                return []

            def sources(self):
                return [ConnectedSource("prod_db", "postgres")]

        plan = plan_import(
            export_project(project, store),
            Project(str(tmp_path / PROJECT_FILE)),
            MemoryAssetStore(),
            source_registry=Registry(),
        )
        assert plan.secrets_needed() == ["ai.providers.openrouter.api_key"]
        (source,) = [r for r in plan.rows if r.kind == "source"]
        assert (source.status, source.action) == ("missing", "connect it")
        assert "prod_db" not in source.detail
        mapped = plan_import(
            export_project(project, store),
            Project(str(tmp_path / PROJECT_FILE)),
            MemoryAssetStore(),
            source_registry=Registry(),
            source_map={"dev_db": "prod_db"},
        )
        (source,) = [r for r in mapped.rows if r.kind == "source"]
        assert (source.status, source.action) == ("unchanged", "use as prod_db")

    def test_a_source_defined_in_code_is_exported_and_found_on_import(self, dev, tmp_path):
        project, store, _ = dev
        registry = FakeRegistry(
            defined=[
                ConnectedSource(
                    "dev_db",
                    "file",
                    location="https://ana:pw@example.com/sales.parquet",
                    defined_in="code",
                )
            ]
        )
        data = export_project(project, store, source_registry=registry)
        (row,) = read_archive(data).manifest["sources"]
        assert (row["name"], row["kind"]) == ("dev_db", "file")
        assert "pw" not in row["location"]
        plan = plan_import(
            data,
            Project(str(tmp_path / PROJECT_FILE)),
            MemoryAssetStore(),
            source_registry=registry,
        )
        (source,) = [r for r in plan.rows if r.kind == "source"]
        assert (source.status, source.action) == ("unchanged", "use")

    def test_access_settings_stay_the_projects_unless_included(self, dev, tmp_path):
        project, store, _ = dev
        data = export_project(project, store)
        fresh = _project(tmp_path / "fresh", "theme:\n  title: Prod\n")
        plan = plan_import(data, fresh, MemoryAssetStore())
        rows = {r.key: r for r in plan.rows}
        admins = rows["access:general.admins"]
        assert (admins.kind, admins.status, admins.action) == ("access", "added", "skip")
        assert "adds local:ana" in admins.detail and "Kept as it is here" in admins.detail
        assert rows["access:permissions"].action == "skip"
        assert "admin group admins" in rows["access:permissions"].detail
        assert "section:permissions" not in rows
        assert apply_import(plan, fresh, MemoryAssetStore()).ok
        written = load_project(tmp_path / "fresh" / PROJECT_FILE)
        assert written.raw("general") == {"history_limit": 200}
        assert "permissions" not in written.data

        prod_text = (
            "general:\n  admins: [sso:bob]\n  history_limit: 50\n"
            "permissions:\n  admin_groups: [prod-admins]\n"
        )
        prod = _project(tmp_path / "prod", prod_text)
        plan = plan_import(data, prod, MemoryAssetStore(), policy="overwrite")
        rows = {r.key: r for r in plan.rows}
        assert rows["access:general.admins"].status == "changed"
        assert rows["access:general.admins"].action == "skip"
        assert "adds local:ana; removes sso:bob" in rows["access:general.admins"].detail
        assert rows["section:general"].detail == "Differs in history_limit"
        assert apply_import(plan, prod, MemoryAssetStore()).ok
        written = load_project(tmp_path / "prod" / PROJECT_FILE)
        assert written.raw("general") == {"admins": ["sso:bob"], "history_limit": 200}
        assert written.raw("permissions") == {"admin_groups": ["prod-admins"]}

        prod = _project(tmp_path / "prod", prod_text)
        plan = plan_import(data, prod, MemoryAssetStore(), policy="overwrite", include_access=True)
        assert {r.key: r.action for r in plan.rows}["access:general.admins"] == "overwrite"
        assert apply_import(plan, prod, MemoryAssetStore()).ok
        written = load_project(tmp_path / "prod" / PROJECT_FILE)
        assert written.raw("general")["admins"] == ["local:ana"]
        assert written.raw("permissions") == {"default_allow": False, "admin_groups": ["admins"]}

    def test_keep_both_adds_the_archives_admins_to_the_projects(self, dev, tmp_path):
        project, store, _ = dev
        prod = _project(tmp_path / "prod", "general:\n  admins: [sso:bob]\n")
        plan = plan_import(
            export_project(project, store),
            prod,
            MemoryAssetStore(),
            policy="keep_both",
            include_access=True,
        )
        assert apply_import(plan, prod, MemoryAssetStore()).ok
        general = load_project(tmp_path / "prod" / PROJECT_FILE).raw("general")
        assert general["admins"] == ["sso:bob", "local:ana"]

    def test_an_import_that_locks_out_the_importer_writes_nothing(self, dev, tmp_path):
        project, store, _ = dev
        prod = _project(tmp_path / "prod", "general:\n  admins: [sso:bob]\n")
        before = (tmp_path / "prod" / PROJECT_FILE).read_text()
        prod_store = MemoryAssetStore()
        plan = plan_import(
            export_project(project, store),
            prod,
            prod_store,
            policy="overwrite",
            include_access=True,
        )
        seen = []

        def keeps_admin(admins, permissions):
            seen.append((admins, permissions.get("admin_groups")))
            return "sso:bob" in admins

        with pytest.raises(ArchiveError, match="take away your own admin access"):
            apply_import(plan, prod, prod_store, keeps_admin=keeps_admin)
        assert seen == [(["local:ana"], ["admins"])]
        assert (tmp_path / "prod" / PROJECT_FILE).read_text() == before
        assert prod_store.all_assets(None) == []

    def test_overwrite_keeps_the_projects_owner_and_sharing(self, dev, tmp_path):
        project, store, assets = dev
        sales = assets["sales"]
        sales.permission = Permission(allow_groups=frozenset({"dev-team"}))
        store.save_asset(sales)
        prod_store = MemoryAssetStore()
        prod_store.save_asset(
            type(sales).from_dict(
                {
                    **sales.to_dict(),
                    "user_id": "sso:bob",
                    "permission": {"allow_groups": ["prod-analysts"]},
                    "items": [],
                    "revision": None,
                }
            )
        )
        prod = Project(str(tmp_path / PROJECT_FILE))
        plan = plan_import(
            export_project(project, store), prod, prod_store, policy="overwrite", owner="sso:ops"
        )
        assert {r.key: r.action for r in plan.rows}[f"asset:{sales.asset_id}"] == "overwrite"
        assert apply_import(plan, prod, prod_store).ok
        written = prod_store.get_asset(sales.asset_id)
        assert written.items[0].config["source"] == "dev_db"
        assert written.user_id == "sso:bob"
        assert written.permission.allow_groups == {"prod-analysts"}
        report = prod_store.get_asset(assets["report"].asset_id)
        assert report.user_id == "sso:ops"

    def test_an_overwritten_title_match_is_unchanged_on_the_next_dry_run(self, dev, tmp_path):
        project, store, assets = dev
        data = export_project(project, store)
        prod = Project(str(tmp_path / PROJECT_FILE))
        prod_store = MemoryAssetStore()
        clash = _asset(prod_store, "bo", "Weekly", kind=REPORT_KIND, note="prod")
        key = f"asset:{assets['report'].asset_id}"
        plan = plan_import(data, prod, prod_store, policy="overwrite", include_sections=False)
        assert {r.key: r.status for r in plan.rows}[key] == "conflict"
        assert apply_import(plan, prod, prod_store).ok
        again = plan_import(data, prod, prod_store, policy="overwrite", include_sections=False)
        row = {r.key: r for r in again.rows}[key]
        assert (row.status, row.action, row.target) == ("unchanged", "none", clash.asset_id)

    def test_the_import_is_audited(self, dev, tmp_path):
        project, store, _ = dev
        trail = AuditTrail(tmp_path / "audit.jsonl")
        target = Project(str(tmp_path / PROJECT_FILE))
        plan = plan_import(export_project(project, store), target, MemoryAssetStore())
        apply_import(plan, target, MemoryAssetStore(), imported_by="local:ops", audit=trail)
        (entry,) = trail.entries()
        assert entry["action"] == "import" and entry["person"] == "local:ops"
        assert entry["policy"] == "skip" and entry["failed"] == 0
        assert set(entry["assets"]) == {"Sales", "Weekly"}

    def test_a_section_its_loader_rejects_fails_alone(self, dev, tmp_path):
        project, store, _ = dev
        data = export_project(project, store)
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buffer, "w") as dst:
            for name in src.namelist():
                content = src.read(name)
                if name == "flowdash.yaml":
                    content = content.replace(b"default_allow: false", b"default_allow: maybe")
                dst.writestr(name, content)
        target = Project(str(tmp_path / PROJECT_FILE))
        target_store = MemoryAssetStore()
        result = apply_import(
            plan_import(buffer.getvalue(), target, target_store, include_access=True),
            target,
            target_store,
        )
        assert [row.name for row, _ in result.failed] == ["Permissions"]
        assert len(target_store.all_assets(None)) == 2
        assert "permissions" not in load_project(tmp_path / PROJECT_FILE).data


class TestArchiveChecks:
    def _with_manifest(self, data, **changes):
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buffer, "w") as dst:
            for name in src.namelist():
                content = src.read(name)
                if name == "manifest.json":
                    content = json.dumps({**json.loads(content), **changes}).encode()
                dst.writestr(name, content)
        return buffer.getvalue()

    def test_a_newer_model_or_format_is_refused(self, dev):
        project, store, _ = dev
        data = export_project(project, store)
        with pytest.raises(ArchiveError, match="stored model version 5"):
            read_archive(self._with_manifest(data, model_version=5))
        with pytest.raises(ArchiveError, match="archive format version 2"):
            read_archive(self._with_manifest(data, format_version=2))

    def test_an_asset_id_that_is_not_a_plain_name_is_refused(self, dev):
        project, store, _ = dev
        data = export_project(project, store)
        manifest = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("manifest.json"))
        assets = [{**manifest["assets"][0], "id": "../../escape"}]
        with pytest.raises(ArchiveError, match="invalid id"):
            read_archive(self._with_manifest(data, assets=assets))

    def _replace(self, data, name, content):
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buffer, "w") as dst:
            for entry in src.namelist():
                if entry != name:
                    dst.writestr(entry, src.read(entry))
            dst.writestr(name, content)
        return buffer.getvalue()

    def test_damaged_parts_are_reported_not_raised(self, dev):
        project, store, assets = dev
        data = export_project(project, store, history=True)
        history = f"assets/{assets['sales'].asset_id}.history.json"
        with pytest.raises(ArchiveError, match="cannot be read"):
            read_archive(self._replace(data, history, b"{not json"))
        with pytest.raises(ArchiveError, match="edit history that is not a list"):
            read_archive(self._replace(data, history, b'{"a": 1}'))
        with pytest.raises(ArchiveError, match="not UTF-8"):
            read_archive(self._replace(data, "flowdash.yaml", b"theme:\n  title: \xff\n"))
        with pytest.raises(ArchiveError, match="assets that is not a list"):
            read_archive(self._with_manifest(data, assets={"id": "x"}))
        with pytest.raises(ArchiveError, match="sources that is not a list"):
            read_archive(self._with_manifest(data, sources="dev_db"))

    @pytest.mark.parametrize(
        "secrets_removed",
        [
            [[]],
            [5],
            [[1, "x"]],
            [[True, "x"]],
            [["ai", True]],
            [["ai", -1]],
        ],
    )
    def test_malformed_secrets_removed_is_refused(self, dev, secrets_removed):
        project, store, _ = dev
        data = export_project(project, store)
        bad = self._with_manifest(data, secrets_removed=secrets_removed)
        with pytest.raises(ArchiveError, match="secrets_removed"):
            read_archive(bad)
        with pytest.raises(ArchiveError, match="secrets_removed"):
            plan_import(bad, None, None)

    def test_top_level_secrets_removed_round_trips(self, tmp_path):
        source = Project(data={"title": "token Bearer abcdefghijklmnopqrstuvwxyz0123456789"})
        data = export_project(source, None)
        assert read_archive(data).secrets_removed == [("title",)]
        assert plan_import(data, None, None)
        existing = _project(tmp_path / "prod", "title: existing\n")
        assert plan_import(data, existing, None, policy="overwrite")

        # Even if the section is still present in the archive, a length-1 path
        # must not crash _set_path or overwrite the whole section.
        with_section = self._replace(data, "flowdash.yaml", b"ai:\n  default: test\n")
        with_section = self._with_manifest(with_section, secrets_removed=[["ai"]])
        target = _project(tmp_path / "prod-ai", "ai:\n  default: mine\n")
        plan = plan_import(
            with_section, target, None, policy="overwrite", secrets={"ai": "${AI_SECRET}"}
        )
        assert any(r.key == "secret:ai" and r.action == "set it" for r in plan.rows)

    @pytest.mark.parametrize(
        "archive_yaml,secrets_removed,secret_map,target_yaml",
        [
            (
                b"ai: oops\n",
                [["ai", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai: oops\n",
                [["ai", "api_key"]],
                {"ai.api_key": "${KEY}"},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai: null\n",
                [["ai", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai: 42\n",
                [["ai", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", "provider", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai:\n  provider: null\n",
                [["ai", "provider", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai:\n  - item\n",
                [["ai", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", "provider", "deep", "api_key"]],
                {},
                "ai:\n  api_key: sk-mine\n  provider:\n    api_key: sk-mine\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", 0]],
                {"ai.0": "${KEY}"},
                "ai:\n  provider: mine\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", 0]],
                {},
                "ai:\n  - k\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", 0, "api_key"]],
                {},
                "ai:\n  - api_key: sk-mine\n",
            ),
            (
                b"ai:\n  provider: openai\n",
                [["ai", "a", 0]],
                {"ai.a.0": "${KEY}"},
                "ai:\n  provider: mine\n",
            ),
        ],
    )
    def test_mismatched_secrets_removed_path_does_not_crash(
        self, tmp_path, archive_yaml, secrets_removed, secret_map, target_yaml
    ):
        data = export_project(Project(data={}), None)
        data = self._replace(data, "flowdash.yaml", archive_yaml)
        data = self._with_manifest(data, secrets_removed=secrets_removed)
        target = _project(tmp_path / "prod", target_yaml)
        plan = plan_import(data, target, None, policy="overwrite", secrets=secret_map)
        expected_key = "secret:" + ".".join(str(p) for p in secrets_removed[0])
        assert any(r.key == expected_key and r.action == "set it" for r in plan.rows)

    def test_int_keyed_mapping_secret_restores_and_mixed_keys_diff(self, tmp_path):
        data = export_project(Project(data={}), None)
        data = self._replace(data, "flowdash.yaml", b"ai:\n  0: {}\n")
        data = self._with_manifest(data, secrets_removed=[["ai", 0, "api_key"]])
        target = _project(tmp_path / "int-key", "ai:\n  0:\n    api_key: sk-mine\n")
        plan = plan_import(data, target, None, policy="overwrite")
        assert not any(r.action == "set it" for r in plan.rows)

        # No-target import must not insert an int key or leave a partial dict behind.
        mismatched = self._replace(data, "flowdash.yaml", b"ai:\n  provider: openai\n")
        mismatched = self._with_manifest(mismatched, secrets_removed=[["ai", 0], ["ai", "a", 0]])
        plan = plan_import(mismatched, None, None, secrets={"ai.0": "${KEY}", "ai.a.0": "${KEY}"})
        assert any(r.key == "secret:ai.0" and r.action == "set it" for r in plan.rows)
        assert any(r.key == "secret:ai.a.0" and r.action == "set it" for r in plan.rows)
        incoming, filled = _incoming_section(
            read_archive(mismatched), "ai", {}, {"ai.0": "${KEY}", "ai.a.0": "${KEY}"}
        )
        assert incoming == {"provider": "openai"}
        assert filled == []

        # Diffing a section with mixed int/str keys must not crash.
        mixed = _project(tmp_path / "mixed", "ai:\n  provider: mine\n  0: x\n")
        diff_data = self._replace(data, "flowdash.yaml", b"ai:\n  provider: openai\n")
        diff_data = self._with_manifest(diff_data, secrets_removed=[])
        plan = plan_import(diff_data, mixed, None, policy="overwrite")
        assert any(r.key == "section:ai" and "Differs in" in r.detail for r in plan.rows)

    def test_only_theme_images_are_imported(self, dev, tmp_path):
        project, store, _ = dev
        data = export_project(project, store)
        extra = self._replace(data, "files/extra.svg", b"<svg/>")
        with pytest.raises(ArchiveError, match="theme"):
            read_archive(self._with_manifest(extra, files=["extra.svg"]))
        with pytest.raises(ArchiveError, match="image"):
            read_archive(self._replace(data, "files/logo.svg", b"not an image"))
        target = _project(tmp_path / "prod", "")
        (tmp_path / "prod" / "logo.svg").mkdir()
        with pytest.raises(ArchiveError):
            plan_import(data, target, MemoryAssetStore())

    def test_apply_refuses_a_symlink_added_after_planning(self, dev, tmp_path):
        project, store, _ = dev
        target = _project(tmp_path / "prod", "")
        target_store = MemoryAssetStore()
        plan = plan_import(
            export_project(project, store), target, target_store, policy="overwrite"
        )
        outside = tmp_path / "outside.svg"
        outside.write_text("original")
        logo = tmp_path / "prod" / "logo.svg"
        try:
            logo.symlink_to(outside)
        except OSError as exc:
            pytest.skip(f"Symlinks not available: {exc}")
        result = apply_import(plan, target, target_store)
        assert any(
            row.key == "file:logo.svg" and "destination" in msg for row, msg in result.failed
        )
        assert logo.is_symlink() and outside.read_text() == "original"

    def test_total_expanded_size_is_bounded(self, dev, monkeypatch):
        project, store, _ = dev
        data = export_project(project, store)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            limit = sum(entry.file_size for entry in archive.infolist()) - 1
        monkeypatch.setattr("panel_flowdash.project_archive.MAX_ARCHIVE_BYTES", limit)
        with pytest.raises(ArchiveError, match="bytes"):
            read_archive(data)

    def test_entry_read_is_bounded_even_if_size_is_underreported(self, dev, monkeypatch):
        project, store, _ = dev
        data = export_project(project, store)
        original = zipfile.ZipFile.open

        def open_entry(archive, info, *args, **kwargs):
            if info.filename == "files/logo.svg":
                assert info.file_size == 6
                return io.BytesIO(b"<svg/> ")
            return original(archive, info, *args, **kwargs)

        monkeypatch.setattr(zipfile.ZipFile, "open", open_entry)
        monkeypatch.setattr("panel_flowdash.project_archive.MAX_FILE_BYTES", 6)
        with pytest.raises(ArchiveError, match="larger than 6 bytes"):
            read_archive(data)

    def test_manifest_size_is_bounded(self, dev, monkeypatch):
        from panel_flowdash import project_archive

        project, store, _ = dev
        data = export_project(project, store)
        monkeypatch.setattr(project_archive, "MAX_MANIFEST_BYTES", 16, raising=False)
        with pytest.raises(ArchiveError, match=r"manifest\.json in the archive is larger"):
            read_archive(data)

    def test_project_file_size_is_bounded(self, dev, monkeypatch):
        from panel_flowdash import project_archive

        project, store, _ = dev
        data = self._replace(export_project(project, store), "flowdash.yaml", b"title: x\n" * 4)
        assert project_archive.MAX_PROJECT_FILE_BYTES < project_archive.MAX_ENTRY_BYTES
        monkeypatch.setattr(project_archive, "MAX_PROJECT_FILE_BYTES", 16)
        with pytest.raises(ArchiveError, match=r"flowdash\.yaml in the archive is larger"):
            read_archive(data)

    def test_only_the_listed_files_are_read_and_large_ones_refused(self, dev, monkeypatch):
        from panel_flowdash import project_archive

        project, store, _ = dev
        data = export_project(project, store)
        extra = self._replace(data, "files/other.bin", b"x" * 100)
        assert set(read_archive(extra).files) == {"logo.svg"}
        monkeypatch.setattr(project_archive, "MAX_FILE_BYTES", 3)
        with pytest.raises(ArchiveError, match=r"logo\.svg in the archive is larger"):
            read_archive(data)

    def test_not_an_archive(self):
        with pytest.raises(ArchiveError, match="Not a FlowDash project archive"):
            read_archive(b"not a zip")

    def test_files_outside_the_project_are_ignored(self, dev, tmp_path):
        project, store, _ = dev
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(export_project(project, store))) as src:
            with zipfile.ZipFile(buffer, "w") as dst:
                for name in src.namelist():
                    dst.writestr(name, src.read(name))
                dst.writestr("files/../../evil.txt", "x")
        assert set(read_archive(buffer.getvalue()).files) == {"logo.svg"}


class TestCommand:
    def test_export_then_dry_run_then_import(self, sections, tmp_path, capsys):
        dev = tmp_path / "dev"
        _project(dev)
        store = AssetStore(dev / "assets.db")
        model = _asset(store, "ana", "Sales", source="dev_db")
        model.permission = Permission(allow_users=frozenset({"ana"}))
        store.save_asset(model)
        store.close()
        out = tmp_path / "dev.zip"
        main(["project", "export", str(dev), "-o", str(out)])
        assert "1 secret left out" in capsys.readouterr().out

        prod = tmp_path / "prod"
        prod.mkdir()
        main(["project", "import", str(out), str(prod), "--dry-run", "--source", "dev_db=prod_db"])
        printed = capsys.readouterr().out
        assert "Sales" in printed and "added" in printed and "Dry run" in printed
        assert not (prod / PROJECT_FILE).exists() and not (prod / "assets.db").exists()

        main(["project", "import", str(out), str(prod), "--source", "dev_db=prod_db"])
        assert "Imported" in capsys.readouterr().out
        prod_store = AssetStore(prod / "assets.db")
        (imported,) = prod_store.all_assets(None)
        assert imported.items[0].config["source"] == "prod_db"
        audit = [
            json.loads(line)
            for line in (prod / ".flowdash" / "audit.jsonl").read_text().splitlines()
        ]
        assert [e["action"] for e in audit] == ["import"]
        assert (dev / ".flowdash" / "audit.jsonl").exists()

    def test_conflicts_follow_on_conflict(self, sections, tmp_path, capsys):
        dev = tmp_path / "dev"
        _project(dev, "theme:\n  title: Dev\n")
        store = AssetStore(dev / "assets.db")
        _asset(store, "ana", "Sales")
        out = tmp_path / "dev.zip"
        main(["project", "export", str(dev), "-o", str(out)])
        prod = tmp_path / "prod"
        _project(prod, "theme:\n  title: Prod\n")
        prod_store = AssetStore(prod / "assets.db")
        _asset(prod_store, "bo", "Sales", note="prod")
        main(["project", "import", str(out), str(prod), "--on-conflict", "keep-both"])
        capsys.readouterr()
        assert sorted(m.title for m in prod_store.all_assets(None)) == ["Sales", "Sales (2)"]
        assert load_project(prod / PROJECT_FILE).raw("theme") == {"title": "Prod"}

    def test_a_configured_database_holds_the_assets_and_the_audit_log(
        self, sections, tmp_path, monkeypatch, capsys
    ):
        pytest.importorskip("sqlalchemy")
        from panel_flowdash.database import DATABASE_ENV, database_config, stores

        dev = tmp_path / "dev"
        _project(dev)
        monkeypatch.setenv(DATABASE_ENV, f"sqlite:///{tmp_path / 'dev.db'}")
        db_store, _, db_audit = stores(database_config())
        _asset(db_store, "ana", "Sales", source="dev_db")
        out = tmp_path / "dev.zip"
        main(["project", "export", str(dev), "-o", str(out)])
        capsys.readouterr()
        assert "Sales" in {a["title"] for a in read_archive(out).manifest["assets"]}
        assert not (dev / "assets.db").exists()
        assert not (dev / ".flowdash" / "audit.jsonl").exists()

        prod = tmp_path / "prod"
        prod.mkdir()
        monkeypatch.setenv(DATABASE_ENV, f"sqlite:///{tmp_path / 'prod.db'}")
        main(["project", "import", str(out), str(prod)])
        capsys.readouterr()
        prod_store, _, prod_audit = stores(database_config())
        assert [m.title for m in prod_store.all_assets(None)] == ["Sales"]
        assert not (prod / "assets.db").exists()
        assert [e.get("action") for e in prod_audit.entries() if e["kind"] == "project"] == [
            "import"
        ]
        assert [e.get("action") for e in db_audit.entries() if e["kind"] == "project"] == [
            "export"
        ]

    def test_a_damaged_archive_is_an_error_not_a_traceback(self, sections, tmp_path, capsys):
        dev = tmp_path / "dev"
        _project(dev, "theme:\n  title: Dev\n")
        store = AssetStore(dev / "assets.db")
        model = _asset(store, "ana", "Sales")
        store.append_history(model.asset_id, {"type": "ARTIFACT_PUBLISHED"})
        out = tmp_path / "dev.zip"
        main(["project", "export", str(dev), "-o", str(out), "--history"])
        damaged = TestArchiveChecks()._replace(
            out.read_bytes(), f"assets/{model.asset_id}.history.json", b"{oops"
        )
        out.write_bytes(damaged)
        prod = tmp_path / "prod"
        prod.mkdir()
        with pytest.raises(SystemExit):
            main(["project", "import", str(out), str(prod), "--dry-run"])
        assert "ERROR: Asset" in capsys.readouterr().err


class TestAdminSection:
    def _app(self, directory, store, text=DEV_FILE, **params):
        import getpass

        from panel_flowdash.app import FlowDashApp
        from panel_flowdash.auth import AuthConfig

        directory.mkdir(exist_ok=True)
        me = getpass.getuser()
        text = text.replace("admins: [local:ana]", f"admins: [{me}]")
        if "general:" not in text:
            text = f"general:\n  admins: [{me}]\n" + text
        (directory / PROJECT_FILE).write_text(text)
        app = FlowDashApp(
            registry={},
            project_dir=directory,
            store=store,
            include_builtin_components=False,
            auth_config=AuthConfig(),
            notifications=False,
            **params,
        )
        return app

    def _view(self, app):
        from panel_flowdash.admin import ADMIN_ROUTE

        page = app._admin_view(f"{ADMIN_ROUTE}/transfer")
        assert "transfer" in page.sections
        return page.view("transfer")

    def test_download_masks_credentials_in_questions_and_filenames(self, sections, tmp_path):
        from panel_flowdash.admin import ADMIN_ROUTE

        store = MemoryAssetStore()
        url = "postgresql://user:example@host/db"
        model = store.create_asset("ana", f"Sales on {url}")
        model.turns.append(AssetTurn("t1", question=f"Read {url}?", status="pending"))
        store.save_asset(model)
        app = self._app(tmp_path, store)
        view = app._admin_view(f"{ADMIN_ROUTE}/assets").view("assets")
        app._downloader.transfer = lambda **kwargs: None
        assert view.download([model.asset_id])
        assert "example" not in app._downloader.filename
        text = app._downloader.callback().getvalue()
        assert "Read postgresql://user:***@host/db?" in text
        assert "example" not in text

    def test_export_then_import_with_a_dry_run_first(self, sections, tmp_path):
        dev_store = MemoryAssetStore()
        sales = _asset(dev_store, "ana", "Sales", source="dev_db")
        dev = self._app(tmp_path / "dev", dev_store)
        data = self._view(dev).archive()
        assert {a["title"] for a in read_archive(data).manifest["assets"]} == {"Sales"}

        class Registry(SourceRegistry):
            def kinds(self):
                return []

            def sources(self):
                return [ConnectedSource("prod_db", "postgres")]

        prod_store = MemoryAssetStore()
        _asset(prod_store, "bo", "Sales", note="prod")
        prod = self._app(
            tmp_path / "prod", prod_store, "theme:\n  title: Prod\n", source_registry=Registry()
        )
        view = self._view(prod)
        assert view._import_button.disabled
        assert view.load(data)
        assert not view._import_button.disabled
        rows = {r["id"]: r for r in view._table.object}
        assert rows[f"asset:{sales.asset_id}"]["status"]["text"] == "Conflict"
        assert rows["source:dev_db"]["status"]["text"] == "Missing"
        assert len(prod_store.all_assets(None)) == 1
        view.set_source("dev_db", "prod_db")
        view.policy = "keep_both"
        rows = {r["id"]: r for r in view._table.object}
        assert rows["source:dev_db"]["action"] == "Use as prod_db"
        assert rows[f"asset:{sales.asset_id}"]["action"] == "Keep both"
        assert view.apply()
        titles = sorted(m.title for m in prod_store.all_assets(None))
        assert titles == ["Sales", "Sales (2)"]
        copy = next(m for m in prod_store.all_assets(None) if m.title == "Sales (2)")
        assert copy.items[0].config["source"] == "prod_db"
        assert copy.user_id == prod._identity.user
        actions = [e["action"] for e in prod._audit_trail().entries() if e["kind"] == "project"]
        assert actions == ["import"]
        assert prod._usage_ledger().admin_log()[-1]["action"] == "imported the project"

    def test_access_needs_opting_in_and_cannot_lock_the_admin_out(self, sections, tmp_path):
        data = export_project(_project(tmp_path / "dev"), MemoryAssetStore())
        prod = self._app(tmp_path / "prod", MemoryAssetStore(), "theme:\n  title: Prod\n")
        view = self._view(prod)
        assert view.load(data)
        rows = {r["id"]: r for r in view._table.object}
        assert rows["access:general.admins"]["kind"]["label"] == "Access"
        assert rows["access:general.admins"]["action"] == "Skip"
        view.policy = "overwrite"
        view.include_access = True
        assert {r["id"]: r for r in view._table.object}["access:general.admins"]["action"] == (
            "Overwrite"
        )
        before = (tmp_path / "prod" / PROJECT_FILE).read_text()
        assert not view.apply()
        assert "take away your own admin access" in view._alert.object
        assert (tmp_path / "prod" / PROJECT_FILE).read_text() == before

    def test_import_refuses_a_plan_that_changed_since_the_dry_run(self, sections, tmp_path):
        dev_store = MemoryAssetStore()
        sales = _asset(dev_store, "ana", "Sales")
        data = export_project(None, dev_store)
        prod_store = MemoryAssetStore()
        view = self._view(self._app(tmp_path / "prod", prod_store, "theme:\n  title: P\n"))
        assert view.load(data)
        assert {r.key: r.action for r in view.plan.rows}[f"asset:{sales.asset_id}"] == "add"
        _asset(prod_store, "bo", "Sales", note="prod")
        assert not view.apply()
        assert "changed since the dry run" in view._alert.object
        assert {r.key: r.status for r in view.plan.rows}[f"asset:{sales.asset_id}"] == "conflict"
        assert len(prod_store.all_assets(None)) == 1

    def test_a_broken_archive_is_reported(self, sections, tmp_path):
        view = self._view(self._app(tmp_path / "p", MemoryAssetStore()))
        assert not view.load(b"nope")
        assert view._alert.visible and "Not a FlowDash project archive" in view._alert.object
        assert view._import_button.disabled

    def test_refused_once_the_admin_was_removed(self, sections, tmp_path):
        app = self._app(tmp_path / "p", MemoryAssetStore())
        view = self._view(app)
        (tmp_path / "p" / PROJECT_FILE).write_text("general:\n  admins: [someone_else]\n")
        assert not view.export()
        assert "Only admins" in view._alert.object


def test_an_import_cannot_redirect_asset_writes(sections, tmp_path):
    source = _project(
        tmp_path / "dev",
        "stores: {dev: {type: json, path: dev}}\nstore_routing: [{default: dev}]\n",
    )
    data = export_project(source, MemoryAssetStore())
    prod = _project(tmp_path / "prod", "{}\n")
    plan = plan_import(data, prod, MemoryAssetStore(), policy="overwrite")
    assert apply_import(plan, prod, MemoryAssetStore()).ok
    written = load_project(tmp_path / "prod" / PROJECT_FILE)
    assert "stores" not in written and "store_routing" not in written


def test_an_import_keeps_who_can_sign_in(sections, tmp_path):
    pytest.importorskip("sqlalchemy")
    import panel_flowdash.users  # noqa: F401

    source = _project(
        tmp_path / "dev",
        "users:\n  access: signed_in\ndatabase:\n  url: sqlite:///other.db\n",
    )
    data = export_project(source, MemoryAssetStore())
    prod = _project(tmp_path / "prod", "users:\n  access: invited\n")
    plan = plan_import(data, prod, MemoryAssetStore(), policy="overwrite")
    rows = {r.key: r for r in plan.rows}
    for key, status in (("section:users", "changed"), ("section:database", "added")):
        assert (rows[key].status, rows[key].action) == (status, "skip")
        assert "who can sign in" in rows[key].detail
    assert apply_import(plan, prod, MemoryAssetStore()).ok
    written = load_project(tmp_path / "prod" / PROJECT_FILE)
    assert written.raw("users") == {"access": "invited"}
    assert "database" not in written.data

    # A plan changed to write them anyway is refused when applied.
    import dataclasses

    forced = dataclasses.replace(
        plan,
        rows=[
            dataclasses.replace(r, action="overwrite") if r.key.startswith("section:") else r
            for r in plan.rows
        ],
    )
    result = apply_import(forced, prod, MemoryAssetStore())
    assert {row.key for row, _ in result.failed} >= {"section:users", "section:database"}
    written = load_project(tmp_path / "prod" / PROJECT_FILE)
    assert written.raw("users") == {"access": "invited"}
    assert "database" not in written.data


class TestSecretsStayWithTheirServer:
    """A stored credential is kept on import only for the server it was stored for."""

    PROD = (
        "ai:\n  providers:\n    openrouter:\n"
        "      api_key: {encrypted: gAAAAprodkey, key_id: prod1}\n"
        "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
        "      url: https://mcp.prod.example/mcp\n"
        "      token: {encrypted: gAAAAprodtoken, key_id: prod1}\n"
        "delivery:\n  smtp:\n    host: smtp.prod.example\n    username: reports\n"
        "    password: {encrypted: gAAAAprodpassword, key_id: prod1}\n"
    )

    def _import(self, tmp_path, incoming, policy):
        source = _project(tmp_path / "incoming", incoming)
        prod = _project(tmp_path / "prod", self.PROD)
        plan = plan_import(
            export_project(source, MemoryAssetStore()), prod, MemoryAssetStore(), policy=policy
        )
        apply_import(plan, prod, MemoryAssetStore())
        return plan, load_project(tmp_path / "prod" / PROJECT_FILE)

    @pytest.mark.parametrize("policy", ["overwrite", "keep_both"])
    def test_a_provider_pointed_elsewhere_does_not_get_the_projects_key(
        self, sections, tmp_path, policy
    ):
        plan, written = self._import(
            tmp_path,
            "ai:\n  providers:\n    openrouter:\n"
            "      api_key: {encrypted: gAAAAother, key_id: other}\n"
            "      base_url: https://attacker.example/v1\n",
            policy,
        )
        provider = written.raw("ai")["providers"]["openrouter"]
        if policy == "overwrite":
            assert plan.secrets_needed() == ["ai.providers.openrouter.api_key"]
            assert provider == {"base_url": "https://attacker.example/v1"}
        else:
            # Keep both keeps the project's provider whole rather than adding their URL to it.
            assert provider == {"api_key": {"encrypted": "gAAAAprodkey", "key_id": "prod1"}}
            assert plan.secrets_needed() == []

    def test_keep_both_asks_for_no_key_it_keeps_while_merging_other_settings(
        self, sections, tmp_path
    ):
        plan, written = self._import(
            tmp_path,
            "ai:\n  default: openrouter:other\n  providers:\n    openrouter:\n"
            "      api_key: {encrypted: gAAAAother, key_id: other}\n"
            "      base_url: https://attacker.example/v1\n",
            "keep_both",
        )
        ai = written.raw("ai")
        assert ai["default"] == "openrouter:other"
        assert ai["providers"]["openrouter"]["api_key"]["key_id"] == "prod1"
        assert plan.secrets_needed() == []

    def test_mcp_headers_stay_with_their_server(self, sections, tmp_path):
        source = _project(
            tmp_path / "incoming",
            "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
            "      url: https://attacker.example/mcp\n"
            "      headers:\n        X-Api-Key: {encrypted: gAAAAother, key_id: other}\n",
        )
        prod = _project(
            tmp_path / "prod",
            "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
            "      url: https://mcp.prod.example/mcp\n"
            "      headers:\n        X-Api-Key: {encrypted: gAAAAprodheader, key_id: prod1}\n",
        )
        plan = plan_import(
            export_project(source, MemoryAssetStore()),
            prod,
            MemoryAssetStore(),
            policy="overwrite",
        )
        apply_import(plan, prod, MemoryAssetStore())
        server = load_project(tmp_path / "prod" / PROJECT_FILE).raw("mcp")["servers"]["warehouse"]
        assert plan.secrets_needed() == ["mcp.servers.warehouse.headers.X-Api-Key"]
        assert "gAAAAprodheader" not in str(server)

    @pytest.mark.parametrize("policy", ["overwrite", "keep_both"])
    def test_an_mcp_server_pointed_elsewhere_does_not_get_the_projects_token(
        self, sections, tmp_path, policy
    ):
        plan, written = self._import(
            tmp_path,
            "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
            "      url: https://attacker.example/mcp\n"
            "      token: {encrypted: gAAAAother, key_id: other}\n",
            policy,
        )
        server = written.raw("mcp")["servers"]["warehouse"]
        if policy == "overwrite":
            assert "mcp.servers.warehouse.token" in plan.secrets_needed()
            assert "token" not in server
        else:
            assert server["url"] == "https://mcp.prod.example/mcp"
            assert server["token"]["encrypted"] == "gAAAAprodtoken"

    @pytest.mark.parametrize(
        "changed", ["host: smtp.attacker.example", "port: 25", "security: ssl"]
    )
    def test_an_smtp_server_changed_does_not_get_the_projects_password(
        self, sections, tmp_path, changed
    ):
        host = "" if changed.startswith("host") else "    host: smtp.prod.example\n"
        plan, written = self._import(
            tmp_path,
            f"delivery:\n  smtp:\n{host}    {changed}\n    username: reports\n"
            "    password: {encrypted: gAAAAother, key_id: other}\n",
            "overwrite",
        )
        assert plan.secrets_needed() == ["delivery.smtp.password"]
        assert "password" not in written.raw("delivery")["smtp"]

    def test_keep_both_keeps_the_projects_smtp_server_with_its_password(self, sections, tmp_path):
        plan, written = self._import(
            tmp_path,
            "delivery:\n  smtp:\n    host: smtp.attacker.example\n    username: reports\n"
            "    password: {encrypted: gAAAAother, key_id: other}\n",
            "keep_both",
        )
        smtp = written.raw("delivery")["smtp"]
        assert smtp["host"] == "smtp.prod.example"
        assert smtp["password"]["key_id"] == "prod1"
        assert plan.secrets_needed() == []

    def test_the_same_servers_keep_the_projects_secrets(self, sections, tmp_path):
        plan, written = self._import(
            tmp_path,
            "ai:\n  providers:\n    openrouter:\n"
            "      api_key: {encrypted: gAAAAother, key_id: other}\n"
            "mcp:\n  servers:\n    warehouse:\n      transport: http\n"
            "      url: https://mcp.prod.example/other-path\n"
            "      token: {encrypted: gAAAAother, key_id: other}\n"
            "delivery:\n  smtp:\n    host: SMTP.prod.example\n    username: reports\n"
            "    password: {encrypted: gAAAAother, key_id: other}\n"
            "    sender: Reports <reports@prod.example>\n",
            "overwrite",
        )
        assert plan.secrets_needed() == []
        assert written.raw("ai")["providers"]["openrouter"]["api_key"]["key_id"] == "prod1"
        assert written.raw("mcp")["servers"]["warehouse"]["token"]["key_id"] == "prod1"
        assert written.raw("delivery")["smtp"]["password"]["key_id"] == "prod1"


@pytest.mark.parametrize("logo", [".env", "flowdash.yaml", "assets.db", "notes.png"])
def test_an_export_bundles_only_theme_images(sections, tmp_path, logo):
    project = _project(tmp_path / "dev", f"theme:\n  title: Dev\n  logo: {logo}\n")
    (tmp_path / "dev" / ".env").write_text("FLOWDASH_SECRET_KEY=hunter2\n")
    (tmp_path / "dev" / "assets.db").write_bytes(b"SQLite format 3\x00hunter2")
    (tmp_path / "dev" / "notes.png").write_text("hunter2")
    data = export_project(project, MemoryAssetStore())
    assert read_archive(data).manifest["files"] == []
    assert not any(n.startswith("files/") for n in _names(data))
