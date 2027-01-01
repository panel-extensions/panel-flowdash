"""Tests for the behavior specific to the JSON folder store.

The shared store contract is exercised for this backend in test_asset_store.py.
"""

import errno
import json
import logging
import os
import shutil
import threading

import pytest

from panel_flowdash import json_store
from panel_flowdash.asset_store import (
    DASHBOARD_KIND,
    AssetConflictError,
    AssetItem,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
)
from panel_flowdash.auth import Identity
from panel_flowdash.json_store import _LOCK_BUSY, _LOCK_FILE, JSONFolderAssetStore


def _dashboard_files(folder):
    # On Windows the store locks a .flowdash.lock file in the folder.
    return [p.name for p in folder.iterdir() if p.name != _LOCK_FILE]


def _identity(user):
    return Identity(user=user, oauth_user=user, groups=frozenset())


def _write(folder, model):
    (folder / f"{model.asset_id}.json").write_text(json.dumps(model.to_dict()))


class TestFiles:
    def test_creates_missing_folder(self, tmp_path):
        folder = tmp_path / "a" / "b"
        JSONFolderAssetStore(folder)
        assert folder.is_dir()

    def test_saves_one_readable_file_per_dashboard(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        model = AssetModel(
            asset_id="d1",
            user_id="u",
            title="Café",
            items=[AssetItem(instance_id="n1", component_id="A/b")],
        )
        store.save_asset(model)

        text = (tmp_path / "d1.json").read_text(encoding="utf-8")
        assert text.endswith("}\n")
        assert "Café" in text
        assert AssetModel.from_dict(json.loads(text)) == model
        assert _dashboard_files(tmp_path) == ["d1.json"]

    def test_direct_save_cannot_replace_a_recreated_dashboard(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        stale = store.create_asset("ana", "Sales")
        store.delete_asset("ana", stale.asset_id)
        replacement = store.create_asset("ana", "Sales")
        assert (stale.asset_id, stale.revision) == (replacement.asset_id, replacement.revision)
        stale.title = "Old dashboard"
        with pytest.raises(AssetConflictError):
            store.save_asset(stale)
        assert store.load_asset("ana", replacement.asset_id) == replacement

    def test_picks_up_files_added_outside_the_store(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        assert store.list_assets("u") == []
        _write(tmp_path, AssetModel(asset_id="ext", user_id="u", title="External"))
        assert [m.title for m in store.list_assets("u")] == ["External"]
        assert store.load_asset("u", "ext").title == "External"

    def test_lists_most_recently_written_first(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        for name in ("old", "new", "mid"):
            store.save_asset(AssetModel(asset_id=name, user_id="u", title=name))
        for age, name in enumerate(("old", "mid", "new")):
            os.utime(tmp_path / f"{name}.json", ns=(1_000_000_000 * age,) * 2)
        assert [m.asset_id for m in store.list_assets("u")] == ["new", "mid", "old"]

    def test_failed_write_leaves_the_original_and_no_temp_file(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="Before"))

        def refuse(tmp, target):
            raise OSError("disk full")

        monkeypatch.setattr("panel_flowdash.json_store.os.replace", refuse)
        with pytest.raises(OSError, match="disk full"):
            store.rename_asset("u", "d1", "After")

        assert store.load_asset("u", "d1").title == "Before"
        assert _dashboard_files(tmp_path) == ["d1.json"]

    def test_retries_a_transient_replace_refusal(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        real_replace = os.replace
        calls = []

        def flaky(tmp, target):
            calls.append(tmp)
            if len(calls) < 3:
                raise PermissionError("in use")
            real_replace(tmp, target)

        monkeypatch.setattr("panel_flowdash.json_store.os.replace", flaky)
        monkeypatch.setattr("panel_flowdash.json_store._REPLACE_PAUSE", 0)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        assert len(calls) == 3
        assert store.load_asset("u", "d1").title == "T"

    def test_failed_comment_write_leaves_no_temp_file(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="Before"))
        store.update_comments("d1", lambda _: {"ok": True})

        with pytest.raises(TypeError):
            store.update_comments("d1", lambda _: {"bad": object()})

        assert store.load_comments("d1") == {"ok": True}
        assert list((tmp_path / ".comments").glob("*.tmp")) == []

    def test_failed_history_write_leaves_no_temp_file(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="Before"))
        store.replace_history("d1", [{"ok": 1}])

        with pytest.raises(TypeError):
            store.replace_history("d1", [{"bad": object()}])

        assert store.load_history("d1") == [{"ok": 1}]
        assert list((tmp_path / ".history").glob("*.tmp")) == []

    def test_failed_model_write_during_fsync_leaves_no_temp_file(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="Before"))

        def fail_fsync(fd):
            raise OSError("io error")

        monkeypatch.setattr("panel_flowdash.json_store.os.fsync", fail_fsync)
        with pytest.raises(OSError, match="io error"):
            store.rename_asset("u", "d1", "After")

        assert store.load_asset("u", "d1").title == "Before"
        assert _dashboard_files(tmp_path) == ["d1.json"]


class _FakeMsvcrt:
    """Stands in for msvcrt so the Windows lock path runs on any platform."""

    LK_UNLCK = 0
    LK_LOCK = 1
    LK_NBLCK = 2

    def __init__(self, busy_errno=errno.EACCES, busy_times=0):
        self.busy_errno = busy_errno
        self.busy_times = busy_times
        self.calls = []

    def locking(self, fd, mode, nbytes):
        self.calls.append(mode)
        if mode != self.LK_UNLCK and self.busy_times:
            self.busy_times -= 1
            raise OSError(self.busy_errno, "locked by another process")


class TestFolderLock:
    @pytest.fixture
    def windows(self, monkeypatch):
        def install(**kwargs):
            fake = _FakeMsvcrt(**kwargs)
            monkeypatch.setattr(json_store, "fcntl", None)
            monkeypatch.setattr(json_store, "msvcrt", fake, raising=False)
            monkeypatch.setattr(json_store, "_LOCK_PAUSE", 0)
            return fake

        return install

    def _hold_lock(self, folder):
        if json_store.fcntl is not None:
            fd = os.open(folder, os.O_RDONLY)
        else:
            fd = os.open(folder / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
        json_store._try_lock_file(fd)
        return fd

    def _release(self, fd):
        json_store._unlock_file(fd)
        os.close(fd)

    def test_held_lock_times_out_without_writing(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        monkeypatch.setattr(json_store, "_LOCK_TIMEOUT", 0.2)
        fd = self._hold_lock(tmp_path)
        try:
            with pytest.raises(AssetStoreError, match="held the lock"):
                store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        finally:
            self._release(fd)
        assert not (tmp_path / "d1.json").exists()

        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        assert store.load_asset("u", "d1").title == "T"

    def test_waits_for_a_lock_released_by_its_holder(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        monkeypatch.setattr(json_store, "_LOCK_TIMEOUT", 30.0)
        fd = self._hold_lock(tmp_path)
        saving = threading.Thread(
            target=store.save_asset, args=(AssetModel(asset_id="d1", user_id="u", title="T"),)
        )
        saving.start()
        try:
            saving.join(0.1)
            assert saving.is_alive()
            assert not (tmp_path / "d1.json").exists()
        finally:
            self._release(fd)
        saving.join(10)
        assert not saving.is_alive()
        assert store.load_asset("u", "d1").title == "T"

    @pytest.mark.parametrize("busy_errno", sorted(_LOCK_BUSY))
    def test_windows_retries_a_busy_lock(self, tmp_path, windows, busy_errno):
        store = JSONFolderAssetStore(tmp_path)
        fake = windows(busy_errno=busy_errno, busy_times=3)
        store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        assert fake.calls == [fake.LK_NBLCK] * 4 + [fake.LK_UNLCK]
        assert store.load_asset("u", "d1").title == "T"

    @pytest.mark.parametrize("busy_errno", sorted(_LOCK_BUSY))
    def test_windows_lock_timeout_raises_without_writing(
        self, tmp_path, windows, monkeypatch, busy_errno, caplog
    ):
        store = JSONFolderAssetStore(tmp_path)
        fake = windows(busy_errno=busy_errno, busy_times=10**9)
        monkeypatch.setattr(json_store, "_LOCK_TIMEOUT", 0.05)
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"),
            pytest.raises(AssetStoreError, match="was not saved"),
        ):
            store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        assert fake.LK_UNLCK not in fake.calls
        assert not (tmp_path / "d1.json").exists()
        assert "Cannot lock" not in caplog.text

    def test_unsupported_lock_still_writes_with_a_warning(self, tmp_path, windows, caplog):
        store = JSONFolderAssetStore(tmp_path)
        fake = windows(busy_errno=errno.ENOLCK, busy_times=1)
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            store.save_asset(AssetModel(asset_id="d1", user_id="u", title="T"))
        assert len(fake.calls) == 1
        assert "Cannot lock the dashboard folder" in caplog.text
        assert store.load_asset("u", "d1").title == "T"


class TestSettings:
    def test_file_without_the_key_loads_empty_settings(self, tmp_path):
        """Files written before settings existed, or by hand, still load."""
        data = AssetModel(asset_id="old", user_id="u", title="Old").to_dict()
        del data["settings"]
        (tmp_path / "old.json").write_text(json.dumps(data))
        assert JSONFolderAssetStore(tmp_path).load_asset("u", "old").settings == {}

    def test_settings_are_readable_in_the_file(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(
            AssetModel(asset_id="d1", user_id="u", title="D", settings={"refresh_period": 30})
        )
        assert json.loads((tmp_path / "d1.json").read_text())["settings"] == {"refresh_period": 30}

    def test_settings_that_are_not_a_mapping_are_dropped(self, tmp_path, caplog):
        """Settings are optional, so bad ones do not make the dashboard unreadable."""
        data = AssetModel(asset_id="bad", user_id="u", title="Bad").to_dict()
        data["settings"] = "oops"
        (tmp_path / "bad.json").write_text(json.dumps(data))
        store = JSONFolderAssetStore(tmp_path)
        with caplog.at_level(logging.WARNING):
            listed = store.list_assets("u")
            loaded = store.load_asset("u", "bad")
        assert [(d.asset_id, d.settings) for d in listed] == [("bad", {})]
        assert loaded.settings == {}
        assert store.skipped() == []
        warnings = [r for r in caplog.records if "malformed settings" in r.getMessage()]
        assert len(warnings) == 1


class TestIds:
    def test_create_derives_the_id_from_the_title(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        assert store.create_asset("u", "Sales Overview").asset_id == "sales-overview"
        assert store.create_asset("v", "Sales  Overview!").asset_id == "sales-overview-2"
        assert store.create_asset("u", "???").asset_id == "dashboard"

    def test_create_does_not_reuse_the_id_of_a_deleted_file_in_use(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        first = store.create_asset("u", "Sales")
        store.delete_asset("u", first.asset_id)
        assert store.create_asset("u", "Sales").asset_id == "sales"

    @pytest.mark.parametrize("bad", ["../escape", "a/b", ".hidden", "a\\b", "", "with space"])
    def test_unsafe_ids_cannot_be_saved(self, tmp_path, bad):
        store = JSONFolderAssetStore(tmp_path / "root")
        with pytest.raises(ValueError, match="file name"):
            store.save_asset(AssetModel(asset_id=bad, user_id="u", title="T"))
        assert not any(tmp_path.rglob("*.json"))

    @pytest.mark.parametrize("bad", ["../secret", "a/b", ".hidden", ""])
    def test_unsafe_ids_cannot_be_loaded(self, tmp_path, bad):
        (tmp_path / "secret.json").write_text(
            json.dumps(AssetModel(asset_id="secret", user_id="u", title="S").to_dict())
        )
        store = JSONFolderAssetStore(tmp_path / "root")
        assert store.find_by_id_or_title(bad) is None
        assert store.load_asset("u", bad) is None

    def test_concurrent_creates_with_one_title_claim_distinct_ids(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        users = [f"user{n}" for n in range(8)]
        barrier = threading.Barrier(len(users))
        created = {}

        def create(user):
            barrier.wait()
            created[user] = store.create_asset(user, "Sales")

        threads = [threading.Thread(target=create, args=(user,)) for user in users]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len({model.asset_id for model in created.values()}) == len(users)
        for user, model in created.items():
            assert store.load_asset(user, model.asset_id) is not None
        assert not list(tmp_path.glob(".*.tmp"))

    def test_create_claims_ids_exclusively_without_hard_links(self, tmp_path, monkeypatch):
        def no_links(src, dst):
            raise PermissionError("hard links not supported")

        monkeypatch.setattr(os, "link", no_links)
        store = JSONFolderAssetStore(tmp_path)
        _write(tmp_path, AssetModel(asset_id="sales", user_id="bob", title="Sales"))

        assert store.create_asset("alice", "Sales").asset_id == "sales-2"
        assert store.load_asset("bob", "sales").title == "Sales"
        assert store.load_asset("alice", "sales-2") is not None
        # On Windows the folder lock is a file in the folder.
        names = sorted(p.name for p in tmp_path.iterdir() if p.name != _LOCK_FILE)
        assert names == ["sales-2.json", "sales.json"]

    def test_an_empty_file_being_claimed_is_skipped_silently(self, tmp_path, caplog):
        (tmp_path / "claimed.json").touch()
        store = JSONFolderAssetStore(tmp_path)
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert store.list_assets("u") == []
            assert store.load_asset("u", "claimed") is None
        assert not caplog.records
        [(path, reason)] = store.skipped()
        assert path == tmp_path / "claimed.json"
        assert "empty" in reason

    def test_a_stale_empty_file_is_reported_once(self, tmp_path, caplog, monkeypatch):
        import panel_flowdash.json_store as json_store

        (tmp_path / "orphan.json").touch()
        store = JSONFolderAssetStore(tmp_path)
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert store.list_assets("u") == []
            assert not caplog.records
            now = json_store.time.time_ns()
            monkeypatch.setattr(json_store.time, "time_ns", lambda: now + 10_000_000_000)
            for _ in range(2):
                assert store.list_assets("u") == []
        assert len(caplog.records) == 1
        assert "orphan" in caplog.text
        assert store.skipped() == [(tmp_path / "orphan.json", caplog.messages[0])]

    def test_save_refuses_to_replace_another_users_dashboard(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="alice", title="Mine"))
        with pytest.raises(AssetStoreError, match="another user"):
            store.save_asset(AssetModel(asset_id="d1", user_id="bob", title="Taken"))
        assert store.load_asset("alice", "d1").title == "Mine"

    def test_save_refuses_a_case_variant_of_another_users_id(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="foo", user_id="alice", title="Mine"))
        if not (tmp_path / "FOO.json").exists():
            pytest.skip("case-sensitive file system")
        with pytest.raises(AssetStoreError):
            store.save_asset(AssetModel(asset_id="FOO", user_id="bob", title="Taken"))
        assert store.load_asset("alice", "foo").title == "Mine"

    @pytest.mark.parametrize(
        "content",
        [
            b"{broken",
            b"",
            b"\xff\xfe",
            b"[]",
            b"null",
            b"{}",
            b'{"asset_id": "d1", "title": "x"}',
            b'{"asset_id": "d1", "user_id": 5, "title": "x"}',
            b'{"asset_id": "d1", "user_id": null, "title": "x"}',
        ],
        ids=[
            "truncated",
            "empty",
            "bad-utf8",
            "array",
            "null",
            "empty-object",
            "missing-owner",
            "int-owner",
            "null-owner",
        ],
    )
    def test_save_refuses_to_overwrite_a_malformed_file(self, tmp_path, content, caplog):
        store = JSONFolderAssetStore(tmp_path)
        path = tmp_path / "d1.json"
        path.write_bytes(content)

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            with pytest.raises(AssetStoreError) as exc_info:
                store.save_asset(AssetModel(asset_id="d1", user_id="bob", title="Taken"))

        assert "d1" in str(exc_info.value)
        assert str(tmp_path) not in str(exc_info.value)
        assert str(path) in caplog.text
        assert path.read_bytes() == content

    def test_save_refuses_to_overwrite_when_read_fails(self, tmp_path, monkeypatch, caplog):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="alice", title="Mine"))
        path = tmp_path / "d1.json"
        real_read_bytes = type(path).read_bytes

        def deny(self):
            if self == path:
                raise PermissionError("access denied")
            return real_read_bytes(self)

        monkeypatch.setattr(type(path), "read_bytes", deny)
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            with pytest.raises(AssetStoreError) as exc_info:
                store.save_asset(AssetModel(asset_id="d1", user_id="bob", title="Taken"))

        assert "d1" in str(exc_info.value)
        assert str(tmp_path) not in str(exc_info.value)
        assert "access denied" not in str(exc_info.value)
        assert str(path) in caplog.text
        assert "access denied" in caplog.text
        monkeypatch.undo()
        assert store.load_asset("alice", "d1").title == "Mine"

    def test_save_retries_transient_sharing_violation_on_owner_read(self, tmp_path, monkeypatch):
        store = JSONFolderAssetStore(tmp_path)
        model = store.create_asset("alice", "Mine")
        path = tmp_path / f"{model.asset_id}.json"
        real_read_bytes = type(path).read_bytes
        attempts = []

        def flaky_read(self):
            if self == path:
                attempts.append(1)
                if len(attempts) < 2:
                    raise PermissionError("sharing violation")
            return real_read_bytes(self)

        with monkeypatch.context() as m:
            m.setattr("panel_flowdash.project.os.name", "nt")
            m.setattr(type(path), "read_bytes", flaky_read)
            model.title = "Updated"
            store.save_asset(model)

        assert len(attempts) == 2
        assert store.load_asset("alice", model.asset_id).title == "Updated"

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="needs POSIX permissions that the user cannot bypass",
    )
    def test_save_refuses_to_overwrite_an_unreadable_file(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="alice", title="Mine"))
        path = tmp_path / "d1.json"
        path.chmod(0)
        try:
            with pytest.raises(AssetStoreError):
                store.save_asset(AssetModel(asset_id="d1", user_id="bob", title="Taken"))
        finally:
            path.chmod(0o644)
        assert store.load_asset("alice", "d1").title == "Mine"

    def test_find_by_title_falls_back_when_the_title_is_not_a_valid_id(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.create_asset("u", "Sales Overview")
        assert store.find_by_id_or_title("Sales Overview").asset_id == "sales-overview"


class TestBadFiles:
    def test_malformed_file_is_skipped_with_one_warning(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="ok", user_id="u", title="OK"))
        (tmp_path / "broken.json").write_text("{not json")
        (tmp_path / "partial.json").write_text('{"asset_id": "partial"}')

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            for _ in range(3):
                assert [m.asset_id for m in store.list_assets("u")] == ["ok"]
        skipped = dict(store.skipped())
        assert set(skipped) == {tmp_path / "broken.json", tmp_path / "partial.json"}
        assert all(f"{path}: malformed" in reason for path, reason in skipped.items())
        assert sorted(skipped.values()) == sorted(caplog.messages)

    def test_a_skipped_file_logs_why_rather_than_a_dropped_section(self, tmp_path, caplog):
        fields = AssetModel(asset_id="bad", user_id="u", title="T").to_dict()
        del fields["title"]
        fields["settings"] = [1]
        (tmp_path / "bad.json").write_text(json.dumps(fields))
        store = JSONFolderAssetStore(tmp_path)

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            for _ in range(3):
                assert store.list_assets("u") == []
        [(_, reason)] = store.skipped()
        assert "KeyError('title')" in reason
        assert caplog.messages == [reason]

    def test_a_file_warns_again_after_it_changes(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path)
        path = tmp_path / "broken.json"
        path.write_text("{")
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            store.list_assets("u")
            path.write_text("[")
            os.utime(path, ns=(2_000_000_000, 2_000_000_000))
            store.list_assets("u")
        assert len(caplog.records) == 2

    def test_file_named_for_another_id_is_skipped(self, tmp_path, caplog):
        _write(tmp_path, AssetModel(asset_id="real", user_id="u", title="T"))
        (tmp_path / "real.json").rename(tmp_path / "alias.json")
        store = JSONFolderAssetStore(tmp_path)

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert store.list_assets("u") == []
            assert store.load_asset("u", "alias") is None
        assert "named for 'alias'" in caplog.records[0].getMessage()
        assert store.skipped() == [(tmp_path / "alias.json", caplog.messages[0])]

    @pytest.mark.parametrize(
        "content",
        [
            b'{"asset_id": "bad", "user_id": "u", "title": "T", "items": '
            + b"[" * 100_000
            + b"]" * 100_000
            + b"}",
            json.dumps({"asset_id": "bad", "user_id": ["u"], "title": "T"}).encode(),
            json.dumps({"asset_id": "bad", "user_id": "u", "title": None}).encode(),
            b'{"asset_id": "bad", "user_id": "u", "title": "Na\xefve"}',
        ],
        ids=["deeply-nested", "list-user", "null-title", "not-utf8"],
    )
    def test_one_bad_file_does_not_break_listing(self, tmp_path, caplog, content):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="ok", user_id="u", title="OK"))
        (tmp_path / "bad.json").write_bytes(content)

        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert [m.asset_id for m in store.list_assets("u")] == ["ok"]
            assert [m.asset_id for m in store.list_accessible(_identity("u"))] == ["ok"]
            assert store.load_asset("u", "bad") is None
        assert caplog.records

    def test_non_json_and_temp_files_are_ignored(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path)
        (tmp_path / "notes.txt").write_text("hello")
        (tmp_path / ".d1.json.abc.tmp").write_text("{")
        (tmp_path / "folder.json").mkdir()
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert store.list_assets("u") == []
        assert not caplog.records

    def test_unreachable_folder_logs_once_and_recovers(self, tmp_path, caplog):
        folder = tmp_path / "share"
        store = JSONFolderAssetStore(folder)
        _write(folder, AssetModel(asset_id="d1", user_id="u", title="T"))
        folder.rename(tmp_path / "gone")

        with caplog.at_level(logging.INFO, logger="panel_flowdash.json_store"):
            assert store.list_assets("u") == []
            assert store.list_assets("u") == []
            (tmp_path / "gone").rename(folder)
            assert [m.asset_id for m in store.list_assets("u")] == ["d1"]
        assert [r.levelname for r in caplog.records] == ["ERROR", "INFO"]


class TestParseCache:
    @pytest.fixture
    def parses(self, monkeypatch):
        calls = []
        original = AssetModel._from_dict.__func__

        def counting(cls, data, sections):
            calls.append(data["asset_id"])
            return original(cls, data, sections)

        monkeypatch.setattr(AssetModel, "_from_dict", classmethod(counting))
        return calls

    def test_listing_parses_only_changed_files(self, tmp_path, parses):
        store = JSONFolderAssetStore(tmp_path)
        for name in ("a", "b", "c"):
            _write(tmp_path, AssetModel(asset_id=name, user_id="u", title=name))
        store.list_assets("u")
        assert sorted(parses) == ["a", "b", "c"]

        parses.clear()
        store.list_assets("u")
        store.title_exists("u", "a")
        assert parses == []

        _write(tmp_path, AssetModel(asset_id="b", user_id="u", title="changed"))
        assert "changed" in [m.title for m in store.list_assets("u")]
        assert parses == ["b"]

    def test_cached_failure_keeps_its_reason_without_reparsing(self, tmp_path, parses):
        store = JSONFolderAssetStore(tmp_path)
        path = tmp_path / "partial.json"
        path.write_text('{"asset_id": "partial"}')
        for _ in range(2):
            assert store.scan() == []
            assert "malformed" in dict(store.skipped())[path]
        assert parses == ["partial"]

    def test_deleted_files_drop_out(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        assert len(store.list_assets("u")) == 1
        (tmp_path / "a.json").unlink()
        assert store.list_assets("u") == []
        assert store._cache == {}

    def test_single_lookups_return_private_copies(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="a", user_id="u", title="Sales"))
        store.list_assets("u")

        store.load_asset("u", "a").title = "mutated"
        store.find_by_id_or_title("Sales").title = "mutated"
        assert [m.title for m in store.list_assets("u")] == ["Sales"]


class TestReadOnly:
    @pytest.fixture
    def store(self, tmp_path):
        _write(tmp_path, AssetModel(asset_id="d1", user_id="u", title="Shipped"))
        return JSONFolderAssetStore(tmp_path, read_only=True)

    def test_reads_work(self, store):
        assert store.load_asset("u", "d1").title == "Shipped"
        assert [m.asset_id for m in store.list_accessible(_identity("u"))] == ["d1"]

    def test_missing_folder_is_not_created(self, tmp_path):
        JSONFolderAssetStore(tmp_path / "absent", read_only=True)
        assert not (tmp_path / "absent").exists()

    def test_writes_are_refused(self, store):
        model = store.load_asset("u", "d1")
        with pytest.raises(PermissionError):
            store.save_asset(model)
        with pytest.raises(PermissionError):
            store.create_asset("u", "New")
        with pytest.raises(PermissionError):
            store.rename_asset("u", "d1", "Renamed")
        with pytest.raises(PermissionError):
            store.delete_asset("u", "d1")
        with pytest.raises(PermissionError):
            store.set_permission("d1", model.permission)
        assert store.load_asset("u", "d1").title == "Shipped"

    def test_nobody_administers_not_even_the_owner(self, store):
        assert not store.can_administer(_identity("u"), "d1")
        assert not store.can_administer_model(_identity("u"), store.load_asset("u", "d1"))


class TestAdministration:
    def test_follows_the_base_admin_group_rules(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="d1", user_id="owner", title="T"))
        admins = frozenset({"admins"})
        boss = Identity(user="boss", oauth_user="boss", groups=admins)

        assert not store.can_administer(_identity("other"), "d1")
        assert store.can_administer(_identity("owner"), "d1", admins)
        assert store.can_administer(boss, "d1", admins)
        assert not store.can_administer(_identity("other"), "d1", admins)
        assert not store.can_administer(_identity("owner"), "missing")


class TestUncreatedFolder:
    def test_the_store_does_not_create_its_folder(self, tmp_path):
        folder = tmp_path / "user"
        store = JSONFolderAssetStore(folder, create=False)
        assert not folder.exists()
        assert store.all_assets() == []
        assert store.scan() == []
        assert not folder.exists()

    def test_a_missing_folder_lists_nothing_without_logging(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path / "user", create=False)
        with caplog.at_level(logging.INFO, logger="panel_flowdash.json_store"):
            store.list_assets("u")
            store.list_assets("u")
        assert not caplog.records

    def test_writes_to_a_missing_folder_fail_naming_it(self, tmp_path):
        folder = tmp_path / "user"
        store = JSONFolderAssetStore(folder, create=False)
        with pytest.raises(AssetStoreError, match="does not exist") as info:
            store.create_asset("u", "Sales")
        assert str(folder) in str(info.value)
        assert isinstance(info.value, FileNotFoundError)
        with pytest.raises(AssetStoreError, match="does not exist"):
            store.save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        with pytest.raises(AssetStoreError, match="does not exist"):
            store.rename_asset("u", "a", "B")
        assert not folder.exists()

    def test_history_writes_to_a_missing_folder_do_nothing(self, tmp_path):
        folder = tmp_path / "user"
        store = JSONFolderAssetStore(folder, create=False)
        store.append_history("a", {"x": 1})
        store.replace_history("a", [{"x": 1}])
        store.delete_history("a")
        assert store.rewrite_history("a", lambda records: records) == []
        assert store.load_history("a") == []
        assert not folder.exists()

    def test_an_existing_folder_works_as_usual(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path, create=False)
        created = store.create_asset("u", "Sales")
        assert [m.asset_id for m in store.list_assets("u")] == [created.asset_id]

    def test_a_folder_that_comes_and_goes_is_followed(self, tmp_path, caplog):
        folder = tmp_path / "user"
        store = JSONFolderAssetStore(folder, create=False)
        assert store.scan() == []
        folder.mkdir()
        JSONFolderAssetStore(folder).save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        assert [m.asset_id for _, m in store.scan()] == ["a"]
        shutil.rmtree(folder)
        with caplog.at_level(logging.INFO, logger="panel_flowdash.json_store"):
            assert store.scan() == []
        assert not caplog.records
        assert store._cache == {}

    def test_a_folder_removed_after_the_check_still_fails_naming_it(self, tmp_path, monkeypatch):
        folder = tmp_path / "user"
        folder.mkdir()
        store = JSONFolderAssetStore(folder, create=False)
        monkeypatch.setattr(store, "_check_writable", lambda: None)
        folder.rmdir()
        with pytest.raises(AssetStoreError, match="does not exist") as info:
            store.save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        assert str(folder) in str(info.value)
        assert not folder.exists()


class TestLoad:
    def test_loads_any_owners_dashboard_by_id(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        assert store.load("a").title == "A"
        assert store.load("missing") is None

    def test_unsafe_ids_are_not_looked_up(self, tmp_path):
        (tmp_path / "store").mkdir()
        store = JSONFolderAssetStore(tmp_path / "store")
        JSONFolderAssetStore(tmp_path).save_asset(
            AssetModel(asset_id="outside", user_id="u", title="Outside")
        )
        assert store.load("../outside") is None


class TestSortedKeys:
    def test_dashboard_files_have_sorted_keys(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(
            AssetModel(
                asset_id="a",
                user_id="u",
                title="A",
                items=[
                    AssetItem(instance_id="n1", component_id="Pkg/comp", config={"z": 1, "a": 2})
                ],
            )
        )
        text = (tmp_path / "a.json").read_text()
        assert (
            text
            == json.dumps(json.loads(text), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        )

    def test_history_lines_have_sorted_keys(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        store.save_asset(AssetModel(asset_id="a", user_id="u", title="A"))
        store.append_history("a", {"z": 1, "a": 2})
        store.replace_history("a", [{"z": 1, "a": 2}, {"y": {"c": 1, "b": 2}}])
        store.append_history("a", {"z": 1, "a": 2})
        lines = (tmp_path / ".history" / "a.jsonl").read_text().splitlines()
        assert lines == [json.dumps(json.loads(line), sort_keys=True) for line in lines]
        assert lines[0] == '{"a": 2, "z": 1}'


class TestScanAndParse:
    def test_scan_gives_paths_and_models_newest_first(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        for i, name in enumerate(("old", "new")):
            _write(tmp_path, AssetModel(asset_id=name, user_id="u", title=name))
            os.utime(tmp_path / f"{name}.json", ns=(10**18 + i, 10**18 + i))
        (tmp_path / "broken.json").write_text("{")
        assert [(p.name, m.asset_id) for p, m in store.scan()] == [
            ("new.json", "new"),
            ("old.json", "old"),
        ]

    def test_scan_shares_its_models_with_the_cache(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        _write(tmp_path, AssetModel(asset_id="a", user_id="u", title="A"))
        assert store.scan()[0][1] is store.scan()[0][1]
        assert store.scan()[0][1] is store.all_assets()[0]

    def test_skipped_tracks_only_the_last_scan(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        broken = tmp_path / "broken.json"
        deleted = tmp_path / "deleted.json"
        for path in (broken, deleted):
            path.write_text("{")
        assert store.skipped() == []
        assert store.scan() == []
        first = store.skipped()
        assert set(dict(first)) == {broken, deleted}
        store.skipped().clear()
        assert store.skipped() == first

        deleted.unlink()
        _write(tmp_path, AssetModel(asset_id="broken", user_id="u", title="Fixed"))
        assert store.parse_file(broken).title == "Fixed"
        assert store.skipped() == first
        assert [path for path, _ in store.scan()] == [broken]
        assert store.skipped() == []

    @pytest.mark.parametrize("create", [True, False])
    def test_unreachable_folder_clears_skipped(self, tmp_path, create):
        folder = tmp_path / "share"
        folder.mkdir()
        store = JSONFolderAssetStore(folder, create=create)
        (folder / "broken.json").write_text("{")
        store.scan()
        assert store.skipped()
        folder.rename(tmp_path / "gone")
        assert store.scan() == []
        assert store.skipped() == []

    def test_stat_failure_is_reported_without_a_warning(self, tmp_path, monkeypatch, caplog):
        store = JSONFolderAssetStore(tmp_path)
        path = tmp_path / "private.json"
        path.touch()
        stat = type(path).stat

        def restricted_stat(self, *args, **kwargs):
            if self == path:
                raise PermissionError("denied")
            return stat(self, *args, **kwargs)

        monkeypatch.setattr(type(path), "stat", restricted_stat)
        assert store.scan() == []
        assert store.skipped() == [
            (path, f"Skipping dashboard file {path}: cannot read it (denied)")
        ]
        assert not caplog.records

    def test_parse_file_gives_a_private_model(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        _write(tmp_path, AssetModel(asset_id="a", user_id="u", title="A"))
        listed = store.all_assets()[0]
        parsed = store.parse_file(tmp_path / "a.json")
        assert parsed is not listed
        assert parsed.title == "A"
        assert parsed.revision == 0

    def test_parse_file_skips_a_bad_file_naming_it_and_the_reason(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path)
        (tmp_path / "broken.json").write_text("{")
        _write(tmp_path, AssetModel(asset_id="other", user_id="u", title="A"))
        os.replace(tmp_path / "other.json", tmp_path / "alias.json")
        with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
            assert store.parse_file(tmp_path / "broken.json") is None
            assert store.parse_file(str(tmp_path / "alias.json")) is None
        messages = [r.getMessage() for r in caplog.records]
        assert "broken.json: malformed" in messages[0]
        assert "alias.json: it holds dashboard id 'other'" in messages[1]
        assert store.scan() == []
        assert dict(store.skipped()) == {
            tmp_path / "broken.json": messages[0],
            tmp_path / "alias.json": messages[1],
        }
        assert caplog.messages == messages

    def test_parse_file_raises_for_a_missing_file(self, tmp_path):
        store = JSONFolderAssetStore(tmp_path)
        with pytest.raises(OSError):
            store.parse_file(tmp_path / "missing.json")

    @pytest.mark.skipif(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="needs POSIX permissions that the user cannot bypass",
    )
    def test_an_unreadable_file_is_skipped_with_one_warning(self, tmp_path, caplog):
        store = JSONFolderAssetStore(tmp_path)
        _write(tmp_path, AssetModel(asset_id="a", user_id="u", title="A"))
        _write(tmp_path, AssetModel(asset_id="b", user_id="u", title="B"))
        (tmp_path / "b.json").chmod(0)
        try:
            with caplog.at_level(logging.WARNING, logger="panel_flowdash.json_store"):
                assert [m.asset_id for m in store.all_assets()] == ["a"]
                store.all_assets()
        finally:
            (tmp_path / "b.json").chmod(0o644)
        assert len(caplog.records) == 1
        assert "b.json: cannot read it" in caplog.records[0].getMessage()
        assert store.skipped() == [(tmp_path / "b.json", caplog.messages[0])]
        assert sorted(m.asset_id for m in store.all_assets()) == ["a", "b"]
        assert store.skipped() == []


class _UnionStore(BaseAssetStore):
    """Dashboards from a read-only shared folder and a writable per-user one.

    The per-user folder wins when both hold the same id; writes go to it.
    """

    random_ids = False

    def __init__(self, shared, personal):
        self.shared = JSONFolderAssetStore(shared, read_only=True, create=False)
        self.personal = JSONFolderAssetStore(personal)
        self.stores = (self.personal, self.shared)

    def _all_assets(self):
        seen, models = set(), []
        for store in self.stores:
            for _, model in store.scan():
                if model.asset_id not in seen:
                    seen.add(model.asset_id)
                    models.append(model)
        models.sort(key=lambda m: m.updated_at, reverse=True)
        return models

    def _load_any(self, asset_id):
        for store in self.stores:
            model = store.load(asset_id)
            if model is not None:
                return model
        return None

    def save_asset(self, dashboard):
        self.personal.save_asset(dashboard)

    def create_asset(self, user_id, title, kind=DASHBOARD_KIND):
        return self.personal.create_asset(user_id, title, kind)

    def delete_asset(self, user_id, asset_id):
        return self.personal.delete_asset(user_id, asset_id)

    def rename_asset(self, user_id, asset_id, new_title):
        return self.personal.rename_asset(user_id, asset_id, new_title)

    def set_permission(self, asset_id, permission):
        return self.personal.set_permission(asset_id, permission)

    def set_owner(self, asset_id, owner):
        return self.personal.set_owner(asset_id, owner)

    def load_history(self, asset_id):
        return self.personal.load_history(asset_id)

    def append_history(self, asset_id, record):
        self.personal.append_history(asset_id, record)

    def replace_history(self, asset_id, records):
        self.personal.replace_history(asset_id, records)

    def rewrite_history(self, asset_id, rewrite):
        return self.personal.rewrite_history(asset_id, rewrite)

    def delete_history(self, asset_id):
        self.personal.delete_history(asset_id)


class TestUnionOfFolders:
    @pytest.fixture
    def folders(self, tmp_path):
        shared, personal = tmp_path / "shared", tmp_path / "alice"
        shared.mkdir()
        _write(shared, AssetModel(asset_id="team", user_id="admin", title="Team"))
        _write(shared, AssetModel(asset_id="kpis", user_id="admin", title="Shared KPIs"))
        (shared / "broken.json").write_text("{")
        return shared, personal

    def test_lists_both_folders_with_the_personal_one_winning(self, folders):
        shared, personal = folders
        store = _UnionStore(shared, personal)
        assert sorted(m.asset_id for m in store.all_assets()) == ["kpis", "team"]

        mine = store.create_asset("alice", "Mine")
        store.save_asset(AssetModel(asset_id="kpis", user_id="alice", title="My KPIs"))
        titles = {m.asset_id: m.title for m in store.all_assets()}
        assert titles == {"kpis": "My KPIs", "team": "Team", mine.asset_id: "Mine"}
        assert store.load_asset("alice", "kpis").title == "My KPIs"
        assert store.load_asset("admin", "team").title == "Team"
        assert store.get_owner("missing") is None

    def test_writes_go_to_the_personal_folder_only(self, folders):
        shared, personal = folders
        before = sorted(p.name for p in shared.iterdir())
        store = _UnionStore(shared, personal)
        store.create_asset("alice", "Notes")
        assert (personal / "notes.json").exists()
        assert sorted(p.name for p in shared.iterdir()) == before
        with pytest.raises(PermissionError):
            store.shared.save_asset(AssetModel(asset_id="team", user_id="admin", title="Changed"))

    def test_a_missing_shared_folder_lists_only_personal_dashboards(self, tmp_path):
        store = _UnionStore(tmp_path / "missing", tmp_path / "alice")
        store.create_asset("alice", "Notes")
        assert [m.asset_id for m in store.all_assets()] == ["notes"]
        assert not (tmp_path / "missing").exists()

    def test_the_edit_history_is_kept_in_the_personal_folder(self, folders):
        shared, personal = folders
        store = _UnionStore(shared, personal)
        store.append_history("kpis", {"n": 0})
        assert store.load_history("kpis") == []
        store.save_asset(AssetModel(asset_id="kpis", user_id="alice", title="My KPIs"))
        store.append_history("kpis", {"n": 1})
        store.append_history("kpis", {"n": 2})
        assert store.load_history("kpis") == [{"n": 1}, {"n": 2}]
        assert store.rewrite_history("kpis", lambda records: records[-1:]) == [{"n": 2}]
        assert _UnionStore(shared, personal).load_history("kpis") == [{"n": 2}]
        store.delete_history("kpis")
        assert store.load_history("kpis") == []
        assert not any("history" in p.name for p in shared.rglob("*"))
