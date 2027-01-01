"""UI tests of comments: the Comments drawer, a tile's Comment action and its count."""

from unittest.mock import patch

import param
import pytest
from panel.tests.util import wait_until
from panel.viewable import Viewer

from panel_flowdash import AssetItem, MemoryAssetStore, register
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import REPORT_KIND
from panel_flowdash.auth import AuthConfig, Identity, resolve_identity
from panel_flowdash.comments import Comments, Rights
from panel_flowdash.component_library import normalize_components
from panel_flowdash.ui.comments import comment_html

from .util import serve_component

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


@register(page=False, component=True, title="Gauge")
class Gauge(Viewer):
    reading = param.Integer(default=3)

    def __panel__(self):
        return "gauge tile"


REGISTRY = normalize_components({"Test/gauge": Gauge})


def _serve(page, store, **params):
    def app():
        return FlowDashApp(
            registry=REGISTRY,
            store=store,
            home_dashboard="Plant",
            auth_config=AuthConfig(user_groups={"erin": ["ops"]}),
            notifications=False,
            **params,
        )

    serve_component(page, app)
    page.get_by_text("gauge tile").wait_for()


def _plant(owner):
    store = MemoryAssetStore()
    dashboard = store.create_asset(owner, "Plant")
    dashboard.items = [AssetItem(instance_id="g1", component_id="Test/gauge")]
    store.save_asset(dashboard)
    return store, dashboard


def _as_owner(store):
    return Comments(store, resolve_identity(None), rights=lambda m: Rights(True, True, True))


def _threads(store, dashboard):
    return _as_owner(store).threads(dashboard.asset_id)


def _type(drawer, text):
    """Type *text* into the comment composer."""
    drawer.locator(".fd-comment-input .CodeMirror").click()
    expect(drawer.locator(".fd-comment-input .CodeMirror-focused")).to_be_visible()
    drawer.page.keyboard.type(text)


def test_a_comment_on_a_tile_shows_its_count_until_resolved(page):
    store, dashboard = _plant(resolve_identity(None).user)
    _serve(page, store)

    tile = page.locator(".flowdash-tile").filter(has_text="gauge tile")
    tile.hover()
    tile.get_by_role("button", name="More for Gauge").click()
    page.get_by_role("menuitem", name="Comment").click()

    drawer = page.locator(".fd-comments-panel")
    expect(drawer.get_by_text("On Gauge")).to_be_visible()
    _type(drawer, "Is this reading calibrated? @erin")
    drawer.get_by_role("button", name="Comment", exact=True).click()
    expect(drawer.locator(".fd-comment-thread")).to_have_count(1)
    expect(drawer.locator(".fd-comment-mention")).to_have_text("@erin")
    wait_until(lambda: len(_threads(store, dashboard)) == 1, page)

    page.get_by_role("button", name="Close comments").click()
    note = tile.locator(".flowdash-tile-comments")
    expect(note).to_be_visible()
    expect(note).to_contain_text("1")
    expect(page.locator(".fd-comments-badge .MuiBadge-badge")).to_have_text("1")

    note.click()
    expect(drawer.get_by_text("Is this reading calibrated?")).to_be_visible()
    drawer.get_by_role("button", name="Resolve").click()
    expect(drawer.get_by_text("No open comments here.")).to_be_visible()
    page.get_by_role("button", name="Close comments").click()
    expect(tile.locator(".flowdash-tile-comments")).to_have_count(0)


def test_first_open_refreshes_the_count_and_shows_new_comments(page):
    store, dashboard = _plant(resolve_identity(None).user)
    comments = _as_owner(store)
    comments.add(dashboard.asset_id, "Initial reading")
    count = page.locator(".fd-comments-badge .MuiBadge-badge")
    with patch("panel_flowdash.ui.comments.comment_html", wraps=comment_html) as render:
        _serve(page, store)
        expect(count).to_have_text("1")
        render.assert_not_called()

    comments.add(dashboard.asset_id, "Updated reading")
    page.get_by_role("button", name="Comments").click()
    drawer = page.locator(".fd-comments-panel")
    expect(drawer.get_by_text("Updated reading")).to_be_visible()
    page.get_by_role("button", name="Close comments").click()
    expect(count).to_have_text("2")


def test_a_reply_joins_the_thread_from_the_comments_button(page):
    store, dashboard = _plant(resolve_identity(None).user)
    _as_owner(store).add(dashboard.asset_id, "Looks off this week")
    _serve(page, store)

    page.get_by_role("button", name="Comments").click()
    drawer = page.locator(".fd-comments-panel")
    thread = drawer.locator(".fd-comment-thread")
    expect(thread).to_contain_text("Looks off this week")
    thread.get_by_role("button", name="Reply").click()
    expect(drawer.get_by_text("Replying to")).to_be_visible()
    _type(drawer, "Sensor was swapped on Monday")
    drawer.get_by_role("button", name="Reply", exact=True).last.click()
    expect(thread.locator(".fd-comment")).to_have_count(2)
    wait_until(lambda: len(_threads(store, dashboard)[0].replies) == 1, page)


def test_a_viewer_reads_comments_but_cannot_post(page):
    store, dashboard = _plant("someone-else")
    Comments(store, Identity(user="someone-else"), rights=lambda m: Rights(True, True, True)).add(
        dashboard.asset_id, "Owner note"
    )
    _serve(page, store)

    page.get_by_role("button", name="Comments").click()
    drawer = page.locator(".fd-comments-panel")
    expect(drawer.get_by_text("Owner note")).to_be_visible()
    expect(drawer.get_by_text("The owner has not opened commenting")).to_be_visible()
    expect(drawer.locator(".fd-comment-input")).to_be_hidden()
    expect(drawer.get_by_role("button", name="Delete")).to_have_count(0)
    expect(drawer.get_by_role("button", name="Reply")).to_have_count(0)


def test_the_report_counts_a_nodes_open_comments(page):
    store, report = _plant(resolve_identity(None).user)
    report.kind = REPORT_KIND
    report.report = {"blocks": [{"node": "g1"}]}
    store.save_asset(report)
    _as_owner(store).add(report.asset_id, "Check the units", anchor={"node": "g1"})

    def app():
        return FlowDashApp(
            registry=REGISTRY,
            store=store,
            auth_config=AuthConfig(user_groups={"erin": ["ops"]}),
            notifications=False,
        )

    serve_component(page, {"/": app, "/asset/[^/]+": app}, suffix=f"/asset/{report.asset_id}")
    button = page.locator(".fd-report-comments")
    expect(button).to_contain_text("1 open comment")
    button.click()
    drawer = page.locator(".fd-comments-panel")
    expect(drawer.get_by_text("On Gauge")).to_be_visible()
    expect(drawer.get_by_text("Check the units")).to_be_visible()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_comments_are_written_in_markdown_and_posted_with_mod_enter(page, scheme):
    store, dashboard = _plant(resolve_identity(None).user)
    _as_owner(store).add(dashboard.asset_id, "Typed as plain text\nover two lines")
    page.emulate_media(color_scheme=scheme)
    _serve(page, store, page_options={"dark_theme": scheme == "dark"})

    page.get_by_role("button", name="Comments").click()
    drawer = page.locator(".fd-comments-panel")
    first = drawer.locator(".fd-comment-body").first
    expect(first).to_have_text("Typed as plain text\nover two lines", use_inner_text=True)

    _type(drawer, "Use **bold**, `code` and [docs](https://example.com) <img src=x> @erin")
    page.keyboard.press("ControlOrMeta+Enter")
    expect(drawer.locator(".fd-comment-thread")).to_have_count(2)
    wait_until(lambda: len(_threads(store, dashboard)) == 2, page)
    body = drawer.locator(".fd-comment-thread").first.locator(".fd-comment-body")
    expect(body.locator("strong")).to_have_text("bold")
    expect(body.locator("code")).to_have_text("code")
    expect(body.get_by_role("link", name="docs")).to_have_attribute("target", "_blank")
    expect(body.locator(".fd-comment-mention")).to_have_text("@erin")
    expect(body.locator("img")).to_have_count(0)
    expect(body).to_contain_text("<img src=x>")
    # Posting empties the composer.
    expect(drawer.locator(".fd-comment-input .CodeMirror-line")).to_have_text([""])

    # Escape cancels a reply.
    drawer.locator(".fd-comment-thread").first.get_by_role("button", name="Reply").click()
    expect(drawer.get_by_text("Replying to")).to_be_visible()
    _type(drawer, "Never mind")
    page.keyboard.press("Escape")
    # Escape also closes the drawer; the composer is what is left when it opens again.
    expect(drawer).to_be_hidden()
    page.get_by_role("button", name="Comments", exact=True).click()
    expect(drawer.get_by_text("Replying to")).to_be_hidden()
    expect(drawer.locator(".fd-comment-input .CodeMirror-line")).to_have_text([""])
    assert all(not th.replies for th in _threads(store, dashboard))


def test_escape_keeps_the_draft_of_a_new_comment(page):
    store, _dashboard = _plant(resolve_identity(None).user)
    _serve(page, store)
    page.get_by_role("button", name="Comments").click()
    drawer = page.locator(".fd-comments-panel")
    _type(drawer, "Half written")
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    page.get_by_role("button", name="Comments", exact=True).click()
    expect(drawer.locator(".fd-comment-input .CodeMirror-line")).to_have_text(["Half written"])
