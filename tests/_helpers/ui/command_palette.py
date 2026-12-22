from functools import partial

import panel as pn
import pytest

from panel_flowdash import register
from tests._helpers.ui.shell import _serve_app as serve_app, note

expect = pytest.importorskip("playwright.sync_api").expect


PLACEHOLDER = "Search dashboards, components and actions"


@register(page=False, component=True, title="Name field")
def name_field(config):
    return pn.ui.TextInput(label="Name", placeholder="Type a name")


COMPONENTS = {"Test/note": note, "Test/name_field": name_field}


_serve_app = partial(serve_app, components=COMPONENTS)


def _dialog(page):
    return page.get_by_role("dialog", name="Command palette")


def _open_with_keyboard(page):
    page.keyboard.press("ControlOrMeta+k")
    expect(_dialog(page)).to_be_visible()
    return page.get_by_role("combobox", name=PLACEHOLDER)
