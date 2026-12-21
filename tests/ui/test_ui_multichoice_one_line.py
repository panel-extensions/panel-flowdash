"""UI tests that multi-select fields keep the height of the single-value fields beside them."""

import pandas as pd
import panel as pn
import param
import pytest
from panel.viewable import Viewer

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND, AssetEdge
from panel_flowdash.auth import resolve_identity
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.multi_choice import ChipsMultiChoice

from .util import DASHBOARD_LOAD_TIMEOUT, select_option, serve_component, stable_boxes

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

CLIENTS = [
    "Atlas Grid Energy",
    "Blue Ridge Utilities",
    "Cobalt Wind Partners",
    "Delta Solar Holdings",
    "Evergreen Hydro",
    "Fjord Power",
]
BILLING = pd.DataFrame({"client": CLIENTS, "amount": range(len(CLIENTS))})


@register(component=True, page=False, provides=[{"key": "data", "type": "DataFrame"}])
class MCBilling(Viewer):
    data = param.DataFrame(default=BILLING)

    def __panel__(self):
        return pn.ui.Markdown("billing")


@register(
    component=True, page=False, tags=["view"], requires=[{"key": "table", "type": "DataFrame"}]
)
class MCRows(Viewer):
    table = param.DataFrame(default=None, allow_None=True)

    def _text(self, table):
        return f"{0 if table is None else len(table)} invoices"

    def __panel__(self):
        return pn.ui.Markdown(pn.bind(self._text, self.param.table))


def _serve_report(page, scheme="light"):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1280, "height": 800})
    store = MemoryAssetStore()
    model = store.create_asset(
        resolve_identity().user, "Quarterly billing report", kind=REPORT_KIND
    )
    model.items = [
        AssetItem(instance_id="billing", component_id="Test/MCBilling"),
        AssetItem(instance_id="rows", component_id="Test/MCRows", x=300),
        AssetItem(
            instance_id="quarter",
            component_id="Widgets/Select",
            config={"label": "Quarter", "default_options": ["Q3 2026", "Q4 2026"]},
        ),
        AssetItem(
            instance_id="clients",
            component_id="Widgets/MultiChoice",
            config={"label": "Clients", "default_options": CLIENTS},
        ),
    ]
    model.edges = [AssetEdge("billing", "data", "rows", "table")]
    model.filters = [{"column": "client", "label": "Client"}]
    model.report = {"title": "Quarterly billing report", "blocks": [{"text": "Summary"}]}
    store.save_asset(model)

    def factory():
        return FlowDashApp(
            registry=normalize_components({"Test/MCBilling": MCBilling, "Test/MCRows": MCRows}),
            store=store,
            notifications=False,
            page_options={"dark_theme": scheme == "dark"},
        )

    serve_component(
        page, {"/": factory, "/asset/[^/]+": factory}, suffix=f"/asset/{model.asset_id}"
    )
    expect(page.locator(".fd-report-title")).to_have_text(
        "Quarterly billing report", timeout=DASHBOARD_LOAD_TIMEOUT
    )
    return page.locator(".fd-report-controls")


def _field(row, label):
    return (
        row.locator(".MuiFormControl-root")
        .filter(has=row.page.locator("label").get_by_text(label, exact=True))
        .locator(".MuiInputBase-root")
    )


def _bottom(box):
    return box["y"] + box["height"]


def _pick(page, field, names):
    field.click()
    for name in names:
        select_option(page, name).click()
    page.keyboard.press("Escape")
    expect(page.get_by_role("listbox")).to_have_count(0)


@pytest.mark.parametrize("label", ["Clients", "Client"])
def test_five_picks_keep_a_multichoice_one_line(page, label):
    # Clients is a MultiChoice tile, Client a global filter, beside the Quarter select tile.
    row = _serve_report(page)
    quarter, field = _field(row, "Quarter"), _field(row, label)
    _, before = stable_boxes([quarter, field], page)
    _pick(page, field, CLIENTS[:5])

    quarter_box, field_box = stable_boxes([quarter, field], page)
    assert field_box["height"] == before["height"]
    assert abs(_bottom(field_box) - _bottom(quarter_box)) <= 1
    if label == "Clients":
        assert field_box["height"] == quarter_box["height"]
    # The count leads, so it is on screen and not behind the ellipsis.
    expect(field).to_contain_text(f"5 selected: {CLIENTS[0][:6]}")
    assert _count_is_visible(field)


def _count_is_visible(field):
    return field.locator(".MuiSelect-select").evaluate(
        """el => {
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
                const at = node.data.indexOf("selected:");
                if (at < 0) continue;
                const range = document.createRange();
                range.setStart(node, 0);
                range.setEnd(node, at + "selected:".length);
                return range.getBoundingClientRect().right <= el.getBoundingClientRect().right;
            }
            return false;
        }"""
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_label_covers_the_outline_behind_it(page, scheme):
    # The notch fits the label's text and not the icon before it, so the label has its own backing,
    # empty (label inside the field) and with picks (label shrunk onto the outline).
    row = _serve_report(page, scheme)

    def backing(name):
        label = row.locator("label").filter(has=page.get_by_text(name, exact=True)).first
        return label.evaluate(
            "el => { const s = getComputedStyle(el); return [s.backgroundColor, s.paddingLeft, s.paddingRight]; }"
        )

    for name in ("Clients", "Client"):
        field = _field(row, name)
        for picked in (False, True):
            if picked:
                _pick(page, field, CLIENTS[:2])
            background, left, right = backing(name)
            assert background not in ("rgba(0, 0, 0, 0)", "transparent"), (name, picked)
            assert left == right == "4px", (name, picked)


def test_form_chips_scroll_past_two_rows(page):
    def app():
        widget = ChipsMultiChoice(
            label="Groups", options=CLIENTS, value=CLIENTS[:5], width=260, margin=20
        )
        return pn.ui.Column(widget)

    serve_component(page, app)
    select = page.locator(".MuiSelect-multiple")
    expect(select.locator(".MuiChip-root")).to_have_count(5)
    box = stable_boxes([select], page)[0]
    assert box["height"] <= 100
    assert select.evaluate("el => el.scrollHeight > el.clientHeight")
    # The last chip scrolls into view.
    last = select.locator(".MuiChip-root").last
    last.scroll_into_view_if_needed()
    expect(last).to_be_in_viewport()
