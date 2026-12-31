"""Tests for the per-session shared state built from the registry."""

from panel_flowdash.registry import PanelAppMetadata, RegistryEntry
from panel_flowdash.session_state import build_session_state_class


def _registry(requires):
    metadata = PanelAppMetadata(requires=requires)
    entry = RegistryEntry(
        app_id="x", section="S", name="x", page_path="/x", module_name="m", metadata=metadata
    )
    return {"x": entry}


def test_fallback_is_the_default():
    cls = build_session_state_class(_registry([{"key": "tickers", "fallback": ["AAPL"]}]))
    assert cls().tickers == ["AAPL"]


def test_mutable_fallback_is_not_shared_between_sessions():
    fallback = ["AAPL"]
    cls = build_session_state_class(_registry([{"key": "tickers", "fallback": fallback}]))
    first, second = cls(), cls()

    first.tickers.append("MSFT")

    assert second.tickers == ["AAPL"]
    assert fallback == ["AAPL"]


def test_sessions_declaring_the_same_keys_share_one_class():
    requires = [{"key": "tickers", "fallback": "AAPL"}, "region"]
    first = build_session_state_class(_registry(requires))
    assert build_session_state_class(_registry(requires)) is first
    assert build_session_state_class(_registry(["region"])) is not first
    assert build_session_state_class(_registry([{"key": "tickers", "fallback": 1}])) is not (
        build_session_state_class(_registry([{"key": "tickers", "fallback": True}]))
    )
    first().tickers = "MSFT"
    assert first().tickers == "AAPL"
