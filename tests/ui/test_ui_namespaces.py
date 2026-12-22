"""UI test: the picker of an app with two namespaces offering one id."""

import os
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash import FlowDash, MemoryAssetStore
from panel_flowdash.namespaces import forget_directory
from tests._helpers.ui.palette import _search

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = pytest.mark.ui

MAP = """
from panel_flowdash import register


@register(page=False, component=True, title="Map", icon="map", description="{description}")
def app(config):
    return "{description}"
"""


@pytest.fixture
def maps(tmp_path):
    """Project directories ``a`` and ``b`` that both define ``Views/map``."""
    directories = []
    for name in ("a", "b"):
        section = tmp_path / name / "Views"
        section.mkdir(parents=True)
        (section / "map.py").write_text(MAP.format(description=f"Regions of {name}"))
        directories.append(tmp_path / name)
    yield directories
    for directory in directories:
        forget_directory(directory)


def test_picker_offers_both_maps_with_their_namespace(page, maps):
    editor = FlowDash(components=maps, store=MemoryAssetStore(), notifications=False)
    serve_component(page, editor)

    _search(page).fill("map")
    title = page.locator(".MuiListItemText-primary", has_text=re.compile(r"^Map"))
    cards = page.locator(".MuiListItemButton-root", has=title)
    expect(cards).to_have_count(2)
    chips = cards.locator(".MuiListItemText-primary > span > span:nth-of-type(3)")
    expect(chips).to_have_text(["a", "b"])
    if path := os.environ.get("FLOWDASH_SCREENSHOT"):
        page.locator(".MuiList-root").first.screenshot(path=path)

    # Search matches the namespace's name too.
    _search(page).fill("map b")
    expect(cards).to_have_count(1)
    expect(chips).to_have_text(["b"])

    cards.first.click()
    wait_until(
        lambda: [item["component_id"] for item in editor._tile_items] == ["b:Views/map"],
        page=page,
        timeout=8000,
    )
