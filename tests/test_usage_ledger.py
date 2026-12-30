"""The usage ledger file: visits are written in batches, and reads skip the lock while it is unchanged."""

import contextlib
import json

import pytest

from panel_flowdash import ai


@pytest.fixture
def path(tmp_path):
    return tmp_path / "usage.json"


@pytest.fixture
def ledger(path):
    return ai.UsageLedger(path)


@pytest.fixture
def writes(ledger, monkeypatch):
    written = []
    write = ledger._write
    monkeypatch.setattr(ledger, "_write", lambda data: (written.append(data), write(data)))
    return written


@pytest.fixture
def locks(monkeypatch):
    taken = []
    lock = ai.file_lock

    @contextlib.contextmanager
    def counting(target):
        taken.append(target)
        with lock(target):
            yield

    monkeypatch.setattr(ai, "file_lock", counting)
    return taken


def _people(path):
    return json.loads(path.read_text())["people"]


def test_visits_are_written_with_the_opens_in_one_write(ledger, path, writes):
    ledger.set_preference("ada", "rail", False)
    writes.clear()
    ledger.see("ada", ["analysts"], provider_groups=["analysts"])
    ledger.see("bob", ["sales"])
    ledger.opened("d1")
    assert writes == []
    assert ledger.people()["ada"]["groups"] == ["analysts"]
    assert ledger.preference("ada", "rail") is False
    assert "bob" not in _people(path)
    ledger.flush_opens()
    assert len(writes) == 1
    people = _people(path)
    assert people["ada"]["groups"] == people["ada"]["provider_groups"] == ["analysts"]
    assert people["ada"]["preferences"] == {"rail": False}
    assert people["bob"]["groups"] == ["sales"]
    assert set(json.loads(path.read_text())["assets"]) == {"d1"}


def test_a_visit_is_written_once_the_flush_interval_passed(ledger, path, writes, monkeypatch):
    ledger.see("ada", ["analysts"])
    assert writes == []
    monkeypatch.setattr(ai, "OPENS_FLUSH_SECONDS", 0)
    ledger.see("bob", ["sales"])
    assert len(writes) == 1
    assert set(_people(path)) == {"ada", "bob"}


def test_the_latest_visit_wins(ledger, path):
    ledger.see("ada", ["analysts", "admins"])
    ledger.see("ada", ["analysts"])
    assert ledger.people()["ada"]["groups"] == ["analysts"]
    ledger.flush_opens()
    assert _people(path)["ada"]["groups"] == ["analysts"]


def test_a_visit_without_a_file_is_kept_at_once():
    ledger = ai.UsageLedger(None)
    ledger.see("ada", ["analysts"])
    assert ledger._read()["people"]["ada"]["groups"] == ["analysts"]


def test_reads_of_an_unchanged_file_skip_the_lock(ledger, locks):
    ledger.set_preference("ada", "rail", False)
    ledger.people()
    locks.clear()
    for _ in range(3):
        assert ledger.preference("ada", "rail") is False
        assert "ada" in ledger.people()
        ledger.dashboards()
    assert locks == []


def test_spend_is_always_read_under_the_lock(ledger, locks):
    ledger.add("openai:luna", 0.5)
    ledger.month("openai:luna")
    locks.clear()
    assert ledger.spent("openai:luna") == 0.5
    assert len(locks) == 1


def test_another_process_writing_the_file_is_read_back(ledger, path):
    ledger.set_preference("ada", "rail", False)
    assert ledger.preference("ada", "rail") is False
    other = ai.UsageLedger(path)
    other.set_preference("ada", "rail", True)
    other.see("bob", ["sales"])
    other.flush_opens()
    assert ledger.preference("ada", "rail") is True
    assert "bob" in ledger.people()


def test_pending_visits_are_written_at_exit(path, monkeypatch):
    registered = []
    monkeypatch.setattr(ai.atexit, "register", registered.append)
    ledger = ai.UsageLedger(path)
    ledger.see("ada", ["analysts"])
    assert not path.exists()
    for flush in registered:
        flush()
    assert _people(path)["ada"]["groups"] == ["analysts"]
