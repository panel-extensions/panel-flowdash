"""UI tests for a host control styled with ``icon_only_params``."""

import pytest
from panel.tests.util import wait_until

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

from panel_flowdash.ui import BAR_CONTAINER_STYLE, EDIT_COMPACT_BREAKPOINT, icon_only_params

from .util import serve_component, stable_box

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]

_TOOLTIP = "(el) => getComputedStyle(el, '::after').content"


def _host_bar():
    import panel as pn

    publish = pn.ui.Button(
        label="Publish",
        icon="publish",
        disabled=True,
        **icon_only_params(EDIT_COMPACT_BREAKPOINT, "Publish first"),
    )
    return pn.ui.Row(publish, styles=dict(BAR_CONTAINER_STYLE), sizing_mode="stretch_width")


@pytest.mark.parametrize(("width", "compact"), [(1000, True), (1600, False)])
def test_a_host_control_drops_its_label_and_shows_the_bar_tooltip(page, width, compact):
    page.set_viewport_size({"width": width, "height": 600})
    serve_component(page, _host_bar)
    button = page.get_by_role("button", name="Publish")
    expect(button).to_be_disabled()
    font_size = button.evaluate("el => getComputedStyle(el).fontSize")
    assert (font_size == "0px") == compact

    box = stable_box(button, page)
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    tooltip = '"Publish first"' if compact else "none"
    wait_until(lambda: button.evaluate(_TOOLTIP) == tooltip, page)
