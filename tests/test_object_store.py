"""Asset persistence and concurrent writes on object stores."""

import dataclasses
import itertools
import json
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from panel_flowdash import (
    AssetConflictError,
    AssetModel,
    AssetStoreError,
    JSONFolderAssetStore,
    ObjectAssetStore,
    object_store,
)
from panel_flowdash.asset_store import MODEL_VERSION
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


def test_save_and_list(store, monkeypatch):
    # The list is newest first, and Windows on Python 3.12 can stamp two saves alike.
    seconds = itertools.count()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, tzinfo=tz) + timedelta(seconds=next(seconds))

    monkeypatch.setattr(object_store, "datetime", Clock)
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


def test_save_checks_metadata_even_when_the_revision_is_unchanged(store):
    model = store.create_asset("ana", "Plan")
    model._expected_metadata = model._metadata()
    store.rename_asset("ana", model.asset_id, "New plan")
    with pytest.raises(AssetConflictError):
        store.save_asset(model)
    assert store.get_asset(model.asset_id).title == "New plan"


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


@pytest.fixture
def s3_race(s3, monkeypatch):
    """Let another session write once between the read and the first commit."""
    url = f"s3://flowdash/{uuid4().hex}"
    store = ObjectAssetStore(url, storage_options=s3)
    other = ObjectAssetStore(url, storage_options=s3)
    model = store.create_asset("ana", "Plan")
    commit = store._commit

    def before_commit(action):
        def interleave(*args):
            monkeypatch.setattr(store, "_commit", commit)
            action(other)
            commit(*args)

        monkeypatch.setattr(store, "_commit", interleave)

    return store, model, before_commit


def test_s3_concurrent_comments(s3_race):
    store, model, before_commit = s3_race
    aid = model.asset_id

    def add(body):
        return lambda doc: {"comments": [*doc.get("comments", []), {"body": body}]}

    before_commit(lambda other: other.update_comments(aid, add("First")))
    result = store.update_comments(aid, add("Second"))
    expected = {"comments": [{"body": "First"}, {"body": "Second"}]}
    assert result == store.load_comments(aid) == expected


def test_s3_concurrent_history(s3_race):
    store, model, before_commit = s3_race
    aid = model.asset_id
    store.append_history(aid, {"version": 1})
    before_commit(lambda other: other.append_history(aid, {"version": 2}))
    store.append_history(aid, {"version": 3})
    assert store.load_history(aid) == [{"version": 1}, {"version": 2}, {"version": 3}]


def test_s3_rename_preserves_concurrent_save(s3_race):
    store, model, before_commit = s3_race
    model.settings = {"refresh_period": 30}
    before_commit(lambda other: other.save_asset(model))
    assert store.rename_asset("ana", model.asset_id, "New title")
    assert store.get_asset(model.asset_id) == dataclasses.replace(model, title="New title")


def test_s3_delete_cleans_up_concurrent_writes(s3_race):
    store, model, before_commit = s3_race
    aid = model.asset_id
    store.update_comments(aid, lambda _: {"count": 1})

    def discuss(other):
        other.update_comments(aid, lambda _: {"count": 2})
        other.append_history(aid, {"version": 1})

    before_commit(discuss)
    assert store.delete_asset("ana", aid)
    assert store.get_asset(aid) is None
    assert store.load_comments(aid) == {}
    assert store.load_history(aid) == []


def test_s3_comments_after_concurrent_delete(s3_race):
    store, model, before_commit = s3_race
    aid = model.asset_id
    store.update_comments(aid, lambda _: {"count": 1})
    before_commit(lambda other: other.delete_asset("ana", aid))
    assert store.update_comments(aid, lambda _: {"count": 2}) is None
    assert store.load_comments(aid) == {}


def test_s3_history_after_concurrent_delete(s3_race):
    store, model, before_commit = s3_race
    aid = model.asset_id
    store.append_history(aid, {"version": 1})
    before_commit(lambda other: other.delete_asset("ana", aid))
    store.append_history(aid, {"version": 2})
    assert store.load_history(aid) == []


def test_s3_rename_after_concurrent_delete(s3_race):
    store, model, before_commit = s3_race
    before_commit(lambda other: other.delete_asset("ana", model.asset_id))
    assert store.rename_asset("ana", model.asset_id, "New title") is False
    assert store.get_asset(model.asset_id) is None


def test_s3_delete_after_concurrent_delete(s3_race):
    store, model, before_commit = s3_race
    before_commit(lambda other: other.delete_asset("ana", model.asset_id))
    assert store.delete_asset("ana", model.asset_id) is False


def test_s3_save_after_concurrent_delete(s3_race):
    store, model, before_commit = s3_race
    before_commit(lambda other: other.delete_asset("ana", model.asset_id))
    with pytest.raises(AssetConflictError) as conflict:
        store.save_asset(model)
    assert (conflict.value.expected, conflict.value.current) == (1, None)
    assert store.get_asset(model.asset_id) is None


def test_s3_conditional_delete_declines_concurrent_save(s3_race):
    store, model, before_commit = s3_race
    before_commit(lambda other: other.save_asset(model))
    assert not store.delete_asset_unless_discussed("ana", model.asset_id, model.revision)


def test_s3_delete_preserves_concurrent_save(s3_race):
    store, model, before_commit = s3_race
    before_commit(lambda other: other.save_asset(model))
    with pytest.raises(AssetConflictError) as conflict:
        store.delete_asset("ana", model.asset_id)
    assert (conflict.value.expected, conflict.value.current) == (1, 2)
    assert store.get_asset(model.asset_id) == model


@pytest.mark.parametrize("method", ["delete_comments", "delete_history"])
def test_s3_side_document_after_concurrent_delete(s3_race, method):
    store, model, before_commit = s3_race
    aid = model.asset_id
    store.update_comments(aid, lambda _: {"count": 1})
    store.append_history(aid, {"version": 1})
    before_commit(lambda other: getattr(other, method)(aid))
    getattr(store, method)(aid)
    assert store.load_comments(aid) == ({} if method == "delete_comments" else {"count": 1})
    assert store.load_history(aid) == ([] if method == "delete_history" else [{"version": 1}])


def test_comment_retries_are_bounded(monkeypatch):
    store = ObjectAssetStore(f"memory://{uuid4().hex}", last_writer_wins=True)
    aid = store.create_asset("ana", "Plan").asset_id
    commit = Mock(side_effect=FileExistsError)
    monkeypatch.setattr(store, "_commit", commit)
    with pytest.raises(AssetConflictError):
        store.update_comments(aid, lambda _: {"count": 1})
    assert commit.call_count == 5


def test_s3_listing_batches_only_changed_assets(s3, monkeypatch):
    url = f"s3://flowdash/{uuid4().hex}"
    store = ObjectAssetStore(url, storage_options=s3)
    other = ObjectAssetStore(url, storage_options=s3)
    first = other.create_asset("ana", "First")
    second = other.create_asset("ana", "Second")
    cat = Mock(wraps=store.fs.cat)
    monkeypatch.setattr(store.fs, "cat", cat)
    assert store.all_assets() == [second, first]
    paths = {f"{store.root}/{m.asset_id}.json" for m in (first, second)}
    assert set(cat.call_args.args[0]) == paths
    assert store.list_assets("ana") == [second, first]
    assert cat.call_count == 1
    assert other.rename_asset("ana", first.asset_id, "Renamed")
    assert store.all_assets() == [dataclasses.replace(first, title="Renamed"), second]
    assert cat.call_count == 2
    assert cat.call_args.args[0] == [f"{store.root}/{first.asset_id}.json"]
    assert other.delete_asset("ana", first.asset_id)
    assert store.all_assets() == [second]
    assert cat.call_count == 2


@pytest.mark.parametrize("version", [{"generation": "42"}, {"etag": '"tag"'}], ids=["gs", "az"])
def test_listing_reuses_unchanged_cloud_assets(monkeypatch, version):
    store = ObjectAssetStore(f"memory://{uuid4().hex}", last_writer_wins=True)
    model = store.create_asset("ana", "Plan")
    path = f"{store.root}/{model.asset_id}.json"
    entry = {"name": path, "type": "file", **version}
    monkeypatch.setattr(store.fs, "ls", Mock(return_value=[entry]))
    cat = Mock(wraps=store.fs.cat)
    monkeypatch.setattr(store.fs, "cat", cat)
    assert store.all_assets() == [model]
    assert store.all_assets() == [model]
    cat.assert_called_once()


def test_s3_listing_without_multipart_reads(s3, monkeypatch):
    """s3fs before 2026.3 doesn't accept max_concurrency on individual reads."""
    store = ObjectAssetStore(f"s3://flowdash/{uuid4().hex}", storage_options=s3)
    model = store.create_asset("ana", "Plan")
    cat_file = store.fs._cat_file

    async def legacy_cat_file(path, version_id=None, start=None, end=None):
        return await cat_file(path, version_id=version_id, start=start, end=end)

    monkeypatch.setattr(store.fs, "_cat_file", legacy_cat_file)
    assert store.list_assets("ana") == [model]


def test_listing_ignores_only_missing_objects(monkeypatch):
    store = ObjectAssetStore(f"memory://{uuid4().hex}", last_writer_wins=True)
    model = store.create_asset("ana", "Plan")
    path = f"{store.root}/{model.asset_id}.json"
    cat = Mock(side_effect=[{path: FileNotFoundError()}, {path: PermissionError()}])
    monkeypatch.setattr(store.fs, "cat", cat)
    assert store.all_assets() == []
    with pytest.raises(PermissionError):
        store.all_assets()


@pytest.mark.parametrize("protocol", ["gs", "az"])
def test_cloud_preconditions_on_the_wire(protocol):
    """Check what the SDK sends, since fsspec plugins may ignore unknown kwargs."""
    pytest.importorskip("gcsfs" if protocol == "gs" else "adlfs")
    conditions = []

    class Handler(BaseHTTPRequestHandler):
        def missing_blob(self):
            self.send_response(404)
            self.send_header("x-ms-error-code", "BlobNotFound")
            self.end_headers()

        def do_GET(self):
            if "deleted.json" in self.path:
                return self.missing_blob()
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
            if "deleted.json" in self.path:
                return self.missing_blob()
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
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
            if protocol == "az":
                with pytest.raises(AssetConflictError):
                    store._write("deleted", "deleted.json", data, token)
                assert store._write("deleted", "deleted.json", None, token) is False
        finally:
            server.shutdown()
            thread.join()
    if protocol == "gs":
        assert conditions == [["0"], ["42"], ["42"]]
    else:
        assert conditions == [("*", None), (None, '"tag"'), (None, '"tag"')]


def test_folder_compatibility_and_bad_objects(tmp_path):
    directory = tmp_path / "project assets [local]"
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
        cause = OSError()
        cause.response = object()
        raise PermissionError("read only") from cause

    monkeypatch.setattr(store, "_commit", denied)
    with pytest.raises(PermissionError, match="read only"):
        store.save_asset(model)
    assert model.revision == 1


def test_missing_bucket_on_create_is_not_a_conflict(monkeypatch):
    store = ObjectAssetStore(f"memory://{uuid4().hex}", last_writer_wins=True)
    monkeypatch.setattr(store, "_commit", Mock(side_effect=FileNotFoundError("bucket")))
    with pytest.raises(FileNotFoundError, match="bucket"):
        store.create_asset("ana", "Plan")


def test_outdated_botocore(monkeypatch):
    pytest.importorskip("s3fs")
    session = pytest.importorskip("botocore.session")
    service = Mock()
    service.operation_model.return_value.input_shape.members = {}
    monkeypatch.setattr(session.Session, "get_service_model", Mock(return_value=service))
    with pytest.raises(ImportError, match="Upgrade botocore"):
        ObjectAssetStore("s3://flowdash/team")


def test_missing_extra(monkeypatch):
    import fsspec.core

    def missing(*args, **kwargs):
        raise ImportError("s3fs")

    monkeypatch.setattr(fsspec.core, "url_to_fs", missing)
    with pytest.raises(ImportError, match=r"panel-flowdash\[s3\]"):
        ObjectAssetStore("s3://flowdash/team")


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("path: team", "url"),
        ("url: ''", "url"),
        ("url: memory://team, last_writer_wins: 'false'", "true or false"),
        ("url: s3://team, storage_options: {}", "storage_options"),
    ],
)
def test_invalid_object_config(spec, message, tmp_path):
    with pytest.raises(ProjectError, match=message):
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


@pytest.mark.parametrize(
    "change",
    [
        lambda store, aid: store.save_asset(store.load_asset("ana", aid)),
        lambda store, aid: store.rename_asset("ana", aid, "Renamed"),
        lambda store, aid: store.set_permission(aid, Permission(allow_users=frozenset({"ben"}))),
        lambda store, aid: store.set_owner(aid, "ben"),
    ],
    ids=["save", "rename", "share", "owner"],
)
def test_a_model_from_a_newer_release_keeps_the_fields_this_release_does_not_know(store, change):
    aid = store.create_asset("ana", "Sales").asset_id
    data, _ = store._read(f"{aid}.json")
    fields = json.loads(data)
    fields.update(version=MODEL_VERSION + 2, added_later={"kept": True})
    store.fs.pipe_file(f"{store.root}/{aid}.json", json.dumps(fields).encode())
    with pytest.raises(AssetStoreError, match="newer FlowDash"):
        change(store, aid)
    assert json.loads(store._read(f"{aid}.json")[0]) == fields


def test_a_current_model_does_not_replace_one_a_newer_release_stored(store):
    stored = store.create_asset("ana", "Sales")
    aid = stored.asset_id
    fields = json.loads(store._read(f"{aid}.json")[0])
    fields.update(version=MODEL_VERSION + 2, added_later={"kept": True})
    store.fs.pipe_file(f"{store.root}/{aid}.json", json.dumps(fields).encode())
    incoming = AssetModel(asset_id=aid, user_id="ana", title="Replaced", revision=stored.revision)
    with pytest.raises(AssetStoreError, match="newer FlowDash"):
        store.save_asset(incoming)
    assert json.loads(store._read(f"{aid}.json")[0]) == fields
