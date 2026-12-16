"""Asset persistence and concurrent writes on object stores."""

import dataclasses
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from panel_flowdash import (
    AssetConflictError,
    AssetModel,
    AssetStoreError,
    JSONFolderAssetStore,
    ObjectAssetStore,
)
from panel_flowdash.auth import Permission
from panel_flowdash.project import ProjectError, parse_project
from panel_flowdash.routing_store import project_store
from panel_flowdash.schedules import Schedule, ScheduleStore


@pytest.fixture(scope="module")
def s3():
    server = pytest.importorskip("moto.server")
    pytest.importorskip("s3fs")
    moto = server.ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    moto.start()
    try:
        host, port = moto.get_host_and_port()
        options = {"key": "test", "secret": "test", "endpoint_url": f"http://{host}:{port}"}
        store = ObjectAssetStore("s3://flowdash", storage_options=options)
        store.fs.call_s3("create_bucket", Bucket="flowdash")
        yield options
    finally:
        moto.stop()


@pytest.fixture(params=["memory", "s3"])
def store(request):
    prefix = uuid4().hex
    if request.param == "s3":
        return ObjectAssetStore(
            f"s3://flowdash/{prefix}", storage_options=request.getfixturevalue("s3")
        )
    return ObjectAssetStore(f"memory://{prefix}", last_writer_wins=True)


def test_save_and_list(store):
    assert store.all_assets() == []
    first = store.create_asset("ana", "Café")
    second = store.create_asset("ben", "Report", kind="report")
    assert store.list_assets("ana") == [first]
    assert store.all_assets("report") == [second]
    aid = first.asset_id
    old = store.load_asset("ana", aid)
    first.settings = {"refresh_period": 30}
    store.save_asset(first)
    assert first.revision == 2
    assert store.all_assets() == [first, second]
    with pytest.raises(AssetConflictError) as conflict:
        store.save_asset(old)
    assert (conflict.value.expected, conflict.value.current) == (1, 2)
    assert old.revision == 1
    with pytest.raises(AssetConflictError):
        store.save_asset(AssetModel(asset_id=aid, user_id="ana", title="Duplicate"))
    with pytest.raises(AssetStoreError, match="another user"):
        store.save_asset(dataclasses.replace(first, user_id="ben"))
    assert store.get_asset(aid) == first
    assert not store.rename_asset("ben", aid, "Wrong owner")
    assert store.rename_asset("ana", aid, "New title")
    permission = Permission(allow_users=frozenset({"cy"}))
    assert store.set_permission(aid, permission)
    assert store.set_owner(aid, "ben")
    assert store.get_asset(aid) == dataclasses.replace(
        first, title="New title", permission=permission, user_id="ben"
    )
    assert not store.delete_asset("ana", aid)
    assert store.delete_asset("ben", aid)
    assert store.all_assets() == [second]


def test_history_comments_and_delete(store):
    model = store.create_asset("ana", "Plan")
    aid = model.asset_id
    store.append_history(aid, {"version": 1})
    store.append_history(aid, {"version": 2})
    assert store.load_history(aid) == [{"version": 1}, {"version": 2}]
    assert store.rewrite_history(aid, lambda rows: rows[1:]) == [{"version": 2}]
    assert store.load_history(aid) == [{"version": 2}]
    store.replace_history(aid, [{"version": 3}])
    assert store.load_history(aid) == [{"version": 3}]
    document = {"comments": [{"body": "Review"}]}
    store.update_comments(aid, lambda _: document)
    assert store.update_comments(aid, lambda d: dict(d, count=1)) == dict(document, count=1)
    assert store.get_asset(aid).revision == model.revision
    assert not store.delete_asset_unless_discussed("ana", aid)
    store.delete_comments(aid)
    assert not store.delete_asset_unless_discussed("ana", aid, expected_revision=0)
    store.update_comments(aid, lambda _: document)
    assert store.delete_asset("ana", aid)
    assert store.update_comments(aid, lambda _: document) is None
    store.append_history(aid, {"version": 4})
    assert store.load_comments(aid) == {}
    assert store.load_history(aid) == []
    assert store.all_assets() == []


@pytest.mark.parametrize("create", [True, False])
def test_s3_conditional_write(s3, monkeypatch, create):
    """The other session wins *after* the revision check but before PutObject."""
    url = f"s3://flowdash/{uuid4().hex}"
    first = ObjectAssetStore(url, storage_options=s3)
    second = ObjectAssetStore(url, storage_options=s3)
    losing = AssetModel(asset_id="plan", user_id="ana", title="Plan")
    if not create:
        first.save_asset(losing)
    winning = dataclasses.replace(losing, title="Updated")
    commit = first._commit

    def interleave(*args):
        second.save_asset(winning)
        commit(*args)

    monkeypatch.setattr(first, "_commit", interleave)
    with pytest.raises(AssetConflictError) as conflict:
        first.save_asset(losing)
    assert conflict.value.current == winning.revision
    assert losing.revision == (None if create else 1)
    assert first.get_asset("plan") == winning


def test_s3_concurrent_comments(s3):
    store = ObjectAssetStore(f"s3://flowdash/{uuid4().hex}", storage_options=s3)
    aid = store.create_asset("ana", "Plan").asset_id
    store.update_comments(aid, lambda _: {"count": 0})

    def concurrent_update(document):
        store.update_comments(aid, lambda _: {"count": 1})
        return dict(document, count=2)

    with pytest.raises(AssetConflictError):
        store.update_comments(aid, concurrent_update)
    assert store.load_comments(aid) == {"count": 1}


@pytest.mark.parametrize("protocol", ["gs", "az"])
def test_cloud_preconditions_on_the_wire(protocol):
    """Check what the SDK sends, since fsspec plugins may ignore unknown kwargs."""
    pytest.importorskip("gcsfs" if protocol == "gs" else "adlfs")
    conditions = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(206 if protocol == "az" else 200)
            self.send_header("Content-Length", "3")
            self.send_header("Content-Range", "bytes 0-2/3")
            self.send_header("ETag", '"tag"')
            self.send_header("x-goog-generation", "42")
            self.send_header("x-ms-blob-type", "BlockBlob")
            self.end_headers()
            self.wfile.write(b"abc")

        def record_write(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if protocol == "gs":
                conditions.append(parse_qs(urlsplit(self.path).query).get("ifGenerationMatch"))
            else:
                conditions.append(
                    (self.headers.get("If-None-Match"), self.headers.get("If-Match"))
                )
            self.send_response(
                {"PUT": 201, "POST": 200, "DELETE": 202 if protocol == "az" else 204}[self.command]
            )
            self.end_headers()
            if self.command == "POST":
                self.wfile.write(b'{"size":"3","generation":"43"}')

        do_PUT = do_POST = do_DELETE = record_write

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}"
        if protocol == "gs":
            options = {"endpoint_url": endpoint, "token": "anon", "project": "test"}
        else:
            options = {
                "anon": True,
                "connection_string": (
                    "DefaultEndpointsProtocol=http;AccountName=test;"
                    f"BlobEndpoint={endpoint}/test;SharedAccessSignature=sig=test"
                ),
            }
        try:
            store = ObjectAssetStore(f"{protocol}://bucket/prefix", storage_options=options)
            data, token = store._read("plan.json")
            assert data == b"abc"
            store._commit("plan.json", data, None)
            store._commit("plan.json", data, token)
            store._commit("plan.json", None, token)
        finally:
            server.shutdown()
            thread.join()
    if protocol == "gs":
        assert conditions == [["0"], ["42"], ["42"]]
    else:
        assert conditions == [("*", None), (None, '"tag"'), (None, '"tag"')]


def test_folder_compatibility_and_bad_objects(tmp_path):
    directory = tmp_path / "project assets"
    store = ObjectAssetStore(directory.as_uri(), last_writer_wins=True)
    folder = JSONFolderAssetStore(directory)
    asset = folder.create_asset("ana", "Plan")
    assert store.get_asset("plan") == asset
    store.save_asset(asset)
    store.append_history("plan", {"version": 1})
    store.update_comments("plan", lambda _: {"count": 1})
    assert folder.load("plan") == asset
    assert folder.load_history("plan") == [{"version": 1}]
    assert folder.load_comments("plan") == {"count": 1}
    (directory / "other.json").write_text(json.dumps(asset.to_dict()))
    broken = directory / "broken.json"
    broken.write_text("{")
    assert store.all_assets() == [asset]
    with pytest.raises(AssetConflictError):
        store.save_asset(dataclasses.replace(asset, asset_id="broken"))
    assert broken.read_text() == "{"
    with pytest.raises(ValueError, match="id"):
        store.save_asset(dataclasses.replace(asset, asset_id="../plan"))
    assert store.get_asset("../plan") is None


@pytest.mark.parametrize("protocol", ["file", "memory"])
def test_no_implicit_last_writer_wins(protocol):
    with pytest.raises(ValueError, match="last_writer_wins"):
        ObjectAssetStore(f"{protocol}:///data")


def test_write_failure_is_not_a_conflict(monkeypatch):
    store = ObjectAssetStore(f"memory://{uuid4().hex}", last_writer_wins=True)
    model = store.create_asset("ana", "Plan")

    def denied(*args):
        raise PermissionError("read only")

    monkeypatch.setattr(store, "_commit", denied)
    with pytest.raises(PermissionError, match="read only"):
        store.save_asset(model)
    assert model.revision == 1


def test_missing_extra(monkeypatch):
    import fsspec.core

    def missing(*args, **kwargs):
        raise ImportError("s3fs")

    monkeypatch.setattr(fsspec.core, "url_to_fs", missing)
    with pytest.raises(ImportError, match=r"panel-flowdash\[s3\]"):
        ObjectAssetStore("s3://flowdash/team")


@pytest.mark.parametrize(
    "spec", ["path: team", "url: ''", "url: memory://team, last_writer_wins: 'false'"]
)
def test_invalid_object_config(spec, tmp_path):
    with pytest.raises(ProjectError):
        parse_project(
            f"stores:\n  team: {{type: object, {spec}}}\nstore_routing: [{{default: team}}]",
            tmp_path / "flowdash.yaml",
        )


def test_routing_refuses_overlapping_folders(tmp_path):
    config = f"""
stores:
  local: {{type: json, path: data}}
  remote: {{type: object, url: '{(tmp_path / "data").as_uri()}', last_writer_wins: true}}
store_routing:
  - {{default: remote}}
"""
    with pytest.raises(ValueError, match="same path"):
        project_store(parse_project(config, tmp_path / "flowdash.yaml"))


def test_routed_move_keeps_metadata_and_schedules(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_URL", f"memory://{uuid4().hex}")
    config = """
stores:
  local: {type: sqlite, path: data/team.db}
  team: {type: object, url: '${ASSET_URL}', last_writer_wins: true}
store_routing:
  - {default: team}
"""
    project = parse_project(config, tmp_path / "flowdash.yaml")
    router = project_store(project)
    asset = router.create_asset("ana", "Plan", kind="report")
    aid = asset.asset_id
    assert router.store_name(aid) == "team"
    router.append_history(aid, {"version": 1})
    router.update_comments(aid, lambda _: {"count": 1})
    schedule = router.schedules.save(Schedule(aid, "ana", subscribers=["ana"]))
    router.move(aid, "local")
    local = router.get_asset(aid)
    router.move(aid, "team")
    moved = router.get_asset(aid)
    assert moved == asset
    assert (moved.created_at, moved.updated_at) == (local.created_at, local.updated_at)
    assert router.load_history(aid) == [{"version": 1}]
    assert router.load_comments(aid) == {"count": 1}
    path = router.schedules.stores["team"].path
    assert path.is_relative_to(tmp_path.resolve())
    assert ScheduleStore(path).get(schedule.id) == router.schedules.get(schedule.id)
    router.stores["local"].close()
