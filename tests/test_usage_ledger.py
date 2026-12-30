"""The usage ledger file: visits are written in batches, and reads skip the lock while it is unchanged."""

import contextlib
import datetime as dt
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


def _at(stamp):
    return dt.datetime.fromisoformat(stamp)


def _known(ledger, *visits):
    for user, groups in visits:
        ledger.see(user, groups, provider_groups=groups)
    ledger.flush_opens()


def test_repeat_visits_are_written_with_the_opens_in_one_write(ledger, path, writes):
    ledger.set_preference("ada", "rail", False)
    _known(ledger, ("ada", ["analysts"]), ("bob", ["sales"]))
    seen = _people(path)["ada"]["last_seen"]
    writes.clear()
    ledger.see("ada", ["analysts"], _at("2030-01-01T00:00:00+00:00"), provider_groups=["analysts"])
    ledger.see("bob", ["sales"], provider_groups=["sales"])
    ledger.opened("d1")
    assert writes == []
    assert ledger.people()["ada"]["last_seen"] == "2030-01-01T00:00:00+00:00"
    assert ledger.preference("ada", "rail") is False
    assert _people(path)["ada"]["last_seen"] == seen
    ledger.flush_opens()
    assert len(writes) == 1
    people = _people(path)
    assert people["ada"]["last_seen"] == "2030-01-01T00:00:00+00:00"
    assert people["ada"]["groups"] == people["ada"]["provider_groups"] == ["analysts"]
    assert people["ada"]["preferences"] == {"rail": False}
    assert people["bob"]["groups"] == ["sales"]
    assert set(json.loads(path.read_text())["assets"]) == {"d1"}


def test_a_visit_is_written_once_the_flush_interval_passed(ledger, path, writes, monkeypatch):
    _known(ledger, ("ada", ["analysts"]), ("bob", ["sales"]))
    writes.clear()
    ledger.see("ada", ["analysts"], _at("2030-01-01T00:00:00+00:00"), provider_groups=["analysts"])
    assert writes == []
    monkeypatch.setattr(ai, "OPENS_FLUSH_SECONDS", 0)
    ledger.see("bob", ["sales"], provider_groups=["sales"])
    assert len(writes) == 1
    assert _people(path)["ada"]["last_seen"] == "2030-01-01T00:00:00+00:00"


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({}, id="first-visit"),
        pytest.param({"groups": ["analysts"]}, id="groups-revoked"),
        pytest.param({"groups": ["analysts", "finance", "ops"]}, id="groups-granted"),
        pytest.param({"provider_groups": []}, id="provider-groups"),
    ],
)
def test_a_visit_that_changes_groups_is_written_at_once(ledger, path, writes, change):
    if change:
        _known(ledger, ("ada", ["analysts", "finance"]))
        writes.clear()
    visit = {
        "groups": ["analysts", "finance"],
        "provider_groups": ["analysts", "finance"],
        **change,
    }
    ledger.see("ada", visit["groups"], provider_groups=visit["provider_groups"])
    assert len(writes) == 1
    other = ai.UsageLedger(path)
    assert other.people()["ada"]["groups"] == visit["groups"]
    assert other.people()["ada"]["provider_groups"] == visit["provider_groups"]


def test_a_pending_visit_with_other_groups_than_the_new_one_is_written_at_once(ledger, path):
    _known(ledger, ("ada", ["analysts", "finance"]))
    ledger.see("ada", ["analysts", "finance"], provider_groups=["analysts", "finance"])
    ledger.see("ada", ["analysts"], provider_groups=["analysts"])
    assert ledger.people()["ada"]["groups"] == ["analysts"]
    assert _people(path)["ada"]["groups"] == ["analysts"]


def test_a_stale_pending_visit_does_not_bring_back_revoked_groups(path):
    first, second = ai.UsageLedger(path), ai.UsageLedger(path)
    _known(first, ("ada", ["finance"]))
    first.see("ada", ["finance"], _at("2030-01-01T10:00:00+00:00"), provider_groups=["finance"])
    second.see("ada", [], _at("2030-01-01T10:00:30+00:00"))
    assert _people(path)["ada"]["groups"] == []
    assert first.people()["ada"]["groups"] == []
    first.flush_opens()
    person = _people(path)["ada"]
    assert person["groups"] == []
    assert person["last_seen"] == "2030-01-01T10:00:30+00:00"


def test_people_hands_out_copies_of_pending_groups(ledger):
    _known(ledger, ("ada", ["analysts"]))
    ledger.see("ada", ["analysts"], _at("2030-01-01T00:00:00+00:00"), provider_groups=["analysts"])
    ledger.people()["ada"]["groups"].append("admins")
    assert ledger.people()["ada"]["groups"] == ["analysts"]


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
    _known(ledger, ("ada", ["analysts"]))
    ledger.see("ada", ["analysts"], _at("2030-01-01T00:00:00+00:00"), provider_groups=["analysts"])
    assert _people(path)["ada"]["last_seen"] != "2030-01-01T00:00:00+00:00"
    for flush in registered:
        flush()
    assert _people(path)["ada"]["last_seen"] == "2030-01-01T00:00:00+00:00"
