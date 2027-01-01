import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from panel_flowdash import secret_store
from panel_flowdash.secret_store import KEY_ENV, KEY_FILE_ENV, _keys

SRC = Path(secret_store.__file__).resolve().parents[1]

CREATE_KEY = """
import os, sys
from panel_flowdash import secret_store
secret_store._keyring = lambda: (None, ())
start = sys.argv[1]
while not os.path.exists(start):
    pass
print(secret_store._keys(create=True)[0].decode())
"""


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    path = tmp_path / "flowdash" / "secret.key"
    monkeypatch.setenv(KEY_FILE_ENV, str(path))
    monkeypatch.setattr(secret_store, "_keyring", lambda: (None, ()))
    return path


def stored_after_the_first_read(monkeypatch):
    """Pretend the key file was missing when first read, as if another process stored it just after."""
    read = secret_store._read_key_file

    def first_read(path):
        monkeypatch.setattr(secret_store, "_read_key_file", read)

    monkeypatch.setattr(secret_store, "_read_key_file", first_read)


def test_a_new_key_is_stored_in_the_key_file(key_file):
    [key] = _keys(create=True)
    assert key_file.read_bytes() == key + b"\n"
    assert _keys() == [key]
    assert [p.name for p in key_file.parent.iterdir()] == ["secret.key"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_key_file_is_private(key_file):
    _keys(create=True)
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_a_writer_that_loses_the_race_uses_the_stored_key(key_file, monkeypatch):
    key_file.parent.mkdir()
    key_file.write_bytes(b"theirs\n")
    stored_after_the_first_read(monkeypatch)
    assert _keys(create=True) == [b"theirs"]
    assert key_file.read_bytes() == b"theirs\n"
    assert [p.name for p in key_file.parent.iterdir()] == ["secret.key"]


@pytest.mark.parametrize("stored", [False, True])
def test_without_hard_links_the_key_is_created_exclusively(key_file, monkeypatch, stored):
    def no_link(source, target):
        raise PermissionError("no hard links here")

    monkeypatch.setattr(os, "link", no_link)
    if stored:
        key_file.parent.mkdir()
        key_file.write_bytes(b"theirs\n")
        stored_after_the_first_read(monkeypatch)
    [key] = _keys(create=True)
    assert key_file.read_bytes() == key + b"\n"
    assert (key == b"theirs") is stored
    assert [p.name for p in key_file.parent.iterdir()] == ["secret.key"]


def test_an_empty_key_file_is_an_error_not_a_crash(key_file, monkeypatch):
    key_file.parent.mkdir()
    key_file.write_bytes(b"")
    real_wait = secret_store._wait_for_key_file
    monkeypatch.setattr(
        secret_store, "_wait_for_key_file", lambda path: real_wait(path, timeout=0)
    )
    with pytest.raises(secret_store.SecretError, match="is empty"):
        _keys(create=True)


def test_threads_creating_the_key_at_once_get_the_same_key(key_file):
    count = 16
    barrier = threading.Barrier(count)
    keys, errors = [], []

    def create():
        barrier.wait()
        try:
            keys.extend(_keys(create=True))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=create) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(keys) == count
    assert set(keys) == {key_file.read_bytes().strip()}


def test_processes_creating_the_key_at_once_get_the_same_key(key_file, tmp_path):
    start = tmp_path / "start"
    env = {**os.environ, KEY_FILE_ENV: str(key_file), "PYTHONPATH": str(SRC)}
    env.pop(KEY_ENV, None)
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", CREATE_KEY, str(start)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(8)
    ]
    start.touch()
    results = [process.communicate(timeout=120) for process in processes]
    assert [process.returncode for process in processes] == [0] * len(processes), [
        err for _, err in results
    ]
    assert {out.strip() for out, _ in results} == {key_file.read_text().strip()}
    assert [p.name for p in key_file.parent.iterdir()] == ["secret.key"]
