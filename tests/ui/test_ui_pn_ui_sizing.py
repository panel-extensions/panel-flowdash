"""Size limits and FlexBox alignment hold inside every pn.ui layout FlowDash uses."""

import panel as pn
import pytest
from panel.tests.util import wait_until

from panel_flowdash.ui.tokens import aligned_children, host_limits

from .util import serve_component

pytestmark = pytest.mark.ui

_LAYOUTS = {"Row": pn.ui.Row, "Column": pn.ui.Column, "FlexBox": pn.ui.FlexBox}


@pytest.mark.parametrize("layout", list(_LAYOUTS))
def test_a_child_keeps_its_size_limit_when_its_size_changes(page, layout):
    child = pn.ui.Column(
        pn.ui.Typography("limited"),
        width=300,
        height=40,
        margin=0,
        css_classes=["fd-limited"],
        stylesheets=[host_limits(max_width=200)],
    )
    grow = pn.ui.Button(label="Grow", margin=0)
    grow.on_click(lambda _event: setattr(child, "width", 400))
    serve_component(page, pn.ui.Column(grow, _LAYOUTS[layout](child, width=600, margin=0)))

    limited = page.locator(".fd-limited")
    wait_until(lambda: limited.bounding_box()["width"] == 200, page)
    page.get_by_role("button", name="Grow").click()
    # Panel clears the inline max-width on a resize; the :host stylesheet keeps it.
    wait_until(lambda: limited.evaluate("el => el.style.width") == "400px", page)
    assert limited.bounding_box()["width"] == 200


def test_a_flexbox_centres_its_children_across_the_row(page):
    tall = pn.ui.Column(height=60, width=60, margin=0, css_classes=["fd-tall"])
    short = pn.ui.Column(height=20, width=60, margin=0, css_classes=["fd-short"])
    serve_component(
        page,
        pn.ui.FlexBox(
            tall, short, align_items="center", sx=aligned_children(), margin=0, width=300
        ),
    )
    tall_box = page.locator(".fd-tall")
    short_box = page.locator(".fd-short")
    wait_until(
        lambda: tall_box.bounding_box() is not None and short_box.bounding_box() is not None, page
    )

    def centre(box):
        return box["y"] + box["height"] / 2

    wait_until(
        lambda: abs(centre(tall_box.bounding_box()) - centre(short_box.bounding_box())) < 1, page
    )
