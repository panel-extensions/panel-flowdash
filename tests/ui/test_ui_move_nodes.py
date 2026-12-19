"""UI tests for Move to… and Copy to…: sending tiles to another dashboard or report."""

import os
import re

import pytest
from panel.tests.util import wait_until

from panel_flowdash.agent.yaml_format import dashboard_from_dict, parse_yaml
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND, AssetModel, AssetStore
from panel_flowdash.auth import AuthConfig, resolve_identity
from panel_flowdash.json_store import JSONFolderAssetStore

from .util import DASHBOARD_LOAD_TIMEOUT, serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

# Set to a directory to save screenshots of the dialog, e.g. for a PR.
SHOTS = os.environ.get("FLOWDASH_MOVE_SHOTS")

DOC = """\
flowdash: 1
title: Plant
nodes:
  level: {component: Widgets/Slider, config: {label: Level, default_value: 40}, position: [0, 0]}
  output:
    component: Widgets/KPI
    config: {label: Output, suffix: ' MW'}
    position: [300, 0]
  spare:
    component: Widgets/KPI
    config: {label: Spare, suffix: ' MW'}
    position: [300, 200]
edges:
- {from: level.selected, to: output.value}
- {from: level.selected, to: spare.value}
layout:
  tiles:
  - {node: level}
  - {node: output}
  - {node: spare}
"""

ALONE = """\
flowdash: 1
title: Plant
nodes:
  level: {component: Widgets/Slider, config: {label: Level, default_value: 40}, position: [0, 0]}
  output:
    component: Widgets/KPI
    config: {label: Output, suffix: ' MW'}
    position: [300, 0]
edges:
- {from: level.selected, to: output.value}
layout:
  tiles:
  - {node: level}
  - {node: output}
"""


def _user():
    return resolve_identity(AuthConfig()).user


@pytest.fixture(params=["sqlite", "json"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return AssetStore(tmp_path / "move.db")
    return JSONFolderAssetStore(tmp_path / "assets")


def _plant(store, doc=DOC) -> AssetModel:
    created = store.create_asset(_user(), "Plant")
    data = dashboard_from_dict(parse_yaml(doc))
    model = AssetModel.from_dict(
        {**data, "asset_id": created.asset_id, "user_id": _user(), "revision": created.revision}
    )
    store.save_asset(model)
    return model


def _open(page, tmp_path, store, model, edit=False):
    routes = FlowDashApp.build_routes(tmp_path, store=store, notifications=False)
    serve_component(
        page, routes, suffix=f"/asset/{model.asset_id}{'?edit=true&view=dataflow' if edit else ''}"
    )
    shown = page.locator(".react-flow__node") if edit else page.get_by_text("40 MW")
    expect(shown.first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def _dialog(page):
    dialog = page.locator(".fd-move-dialog").get_by_role("dialog")
    expect(dialog).to_be_visible()
    return dialog


def _tile_menu(page, text, label):
    tile = page.locator(".fd-tile").filter(has_text=text)
    tile.get_by_role("button", name=re.compile("^More for")).click()
    page.get_by_role("menuitem", name=label).click()
    return _dialog(page)


def _pick_target(page, dialog, label):
    field = dialog.locator(".fd-move-target input")
    field.click()
    field.fill(label.split(" (")[0])
    page.get_by_role("option", name=label).click()


def _ids(store, asset_id):
    return sorted(item.instance_id for item in store.get_asset(asset_id).nodes())


def _shot(page, name):
    expect(page.locator(".fd-move-confirm button")).to_be_enabled()
    if SHOTS:
        page.locator(".fd-move-dialog .MuiDialog-paper").screenshot(
            path=os.path.join(SHOTS, f"{name}.png"), animations="disabled"
        )


def test_moving_tiles_to_a_new_dashboard(page, tmp_path, store):
    model = _plant(store, ALONE)
    _open(page, tmp_path, store, model)

    dialog = _tile_menu(page, "Output", "Move to…")
    _pick_target(page, dialog, "New dashboard")
    title = dialog.locator(".fd-move-title input")
    title.fill("Output board")
    preview = dialog.locator(".fd-move-preview")
    expect(preview).to_contain_text("2 nodes move to Output board.")
    _shot(page, "move-new-dashboard")
    dialog.locator(".fd-move-confirm button").click()

    expect(dialog.locator(".fd-move-status")).to_have_text("Moved 2 nodes to Output board.")
    (board,) = [m for m in store.all_assets("dashboard") if m.title == "Output board"]
    assert _ids(store, board.asset_id) == ["level", "output"]
    assert _ids(store, model.asset_id) == []
    assert store.get_asset(board.asset_id).node("output").uid == model.node("output").uid

    dialog.get_by_role("button", name="Open dashboard").click()
    wait_until(lambda: f"/asset/{board.asset_id}" in page.url, page)
    expect(page.get_by_text("40 MW").first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)


def test_copying_to_an_existing_report(page, tmp_path, store):
    model = _plant(store)
    report = store.create_asset(_user(), "Board deck", kind=REPORT_KIND)
    report.report = {"blocks": [{"heading": "Summary"}]}
    store.save_asset(report)
    _open(page, tmp_path, store, model)

    dialog = _tile_menu(page, "Spare", "Copy to…")
    expect(dialog.locator(".fd-move-confirm button")).to_have_text("Copy")
    _pick_target(page, dialog, "Board deck (report)")
    expect(dialog.locator(".fd-move-preview")).to_contain_text(
        "1 node is copied to Board deck, with the 1 upstream node needed. Plant stays as it is."
    )
    _shot(page, "copy-existing-report")
    dialog.locator(".fd-move-confirm button").click()

    expect(dialog.locator(".fd-move-status")).to_have_text("Copied 1 node to Board deck.")
    saved = store.get_asset(report.asset_id)
    assert sorted(item.instance_id for item in saved.nodes()) == ["level", "spare"]
    assert saved.report["blocks"] == [{"heading": "Summary"}, {"node": "spare"}]
    assert saved.node("spare").copied_from == {
        "asset": model.asset_id,
        "uid": model.node("spare").uid,
    }
    assert _ids(store, model.asset_id) == ["level", "output", "spare"]


def test_a_move_copies_upstream_that_stays_in_use_and_undo_takes_it_back(page, tmp_path, store):
    model = _plant(store)
    target = store.create_asset(_user(), "Outputs")
    _open(page, tmp_path, store, model, edit=True)

    page.locator(".react-flow__node[data-id='output']").click()
    page.locator(".fd-inspector-menu button, button.fd-inspector-menu").first.click()
    page.get_by_role("menuitem", name="Move to…").click()
    dialog = _dialog(page)
    _pick_target(page, dialog, "Outputs (dashboard)")
    preview = dialog.locator(".fd-move-preview")
    expect(preview).to_contain_text("1 node moves to Outputs.")
    expect(preview).to_contain_text("1 upstream node is copied because spare still uses it.")
    _shot(page, "move-shared-upstream")
    dialog.locator(".fd-move-confirm button").click()

    expect(dialog.locator(".fd-move-status")).to_have_text("Moved 1 node to Outputs.")
    assert _ids(store, model.asset_id) == ["level", "spare"]
    assert _ids(store, target.asset_id) == ["level", "output"]
    copied = store.get_asset(target.asset_id).node("level")
    assert copied.copied_from == {"asset": model.asset_id, "uid": model.node("level").uid}
    expect(page.locator(".react-flow__node[data-id='output']")).to_have_count(0)

    dialog.locator(".fd-move-undo button").click()

    expect(page.locator(".react-flow__node[data-id='output']")).to_have_count(1)
    wait_until(lambda: _ids(store, target.asset_id) == [], page)
    wait_until(lambda: _ids(store, model.asset_id) == ["level", "output", "spare"], page)


def test_nodes_left_behind_reading_from_the_selection_offer_a_choice(page, tmp_path, store):
    model = _plant(store)
    _open(page, tmp_path, store, model)

    dialog = _tile_menu(page, "Level", "Move to…")
    _pick_target(page, dialog, "New report")
    preview = dialog.locator(".fd-move-preview")
    expect(preview).to_contain_text("1 node moves to Untitled report.")
    expect(preview).to_contain_text("output and spare keep reading from a copy left here.")
    choice = dialog.locator(".fd-move-downstream")
    expect(choice).to_be_visible()
    _shot(page, "move-downstream-choice")

    choice.get_by_label("Move them too").check()
    expect(preview).to_contain_text("3 nodes move to Untitled report.")
    dialog.locator(".fd-move-confirm button").click()

    expect(dialog.locator(".fd-move-status")).to_have_text("Moved 3 nodes to Untitled report.")
    (report,) = store.all_assets(REPORT_KIND)
    assert _ids(store, report.asset_id) == ["level", "output", "spare"]
    assert store.get_asset(report.asset_id).report["blocks"] == [
        {"node": "level"},
        {"node": "output"},
        {"node": "spare"},
    ]
    assert _ids(store, model.asset_id) == []
