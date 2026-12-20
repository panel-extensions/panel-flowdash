"""UI tests of Admin, Schedules: adding a schedule in the dialog, sending it now and its history."""

import pytest
from panel.tests.util import wait_until

from panel_flowdash import MemoryAssetStore
from panel_flowdash.schedules import schedules_for
from tests._helpers.ui.admin import _serve
from tests._helpers.ui.answer_card import _shot

from .util import DASHBOARD_LOAD_TIMEOUT

pytest.importorskip("playwright")
expect = pytest.importorskip("playwright.sync_api").expect

pytestmark = [pytest.mark.ui, pytest.mark.filterwarnings("ignore:reference already known")]


def test_admin_adds_a_schedule_sends_it_now_and_sees_the_delivery(page, tmp_path):
    store = MemoryAssetStore()
    store.create_asset("someone", "Weekly sales")
    sent = []
    page.set_viewport_size({"width": 1440, "height": 900})
    _serve(
        page, tmp_path, suffix="/admin/schedules", store=store,
        deliveries={"capture": sent.append},
    )  # fmt: skip
    section = page.locator(".flowdash-admin-schedules-section")
    expect(section).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    expect(section).to_contain_text("No schedules yet")
    expect(section).to_contain_text("Channels: Capture")

    page.get_by_role("button", name="New schedule").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("New schedule")
    dialog.get_by_label("Send to").fill("alice@example.com, group:sales")
    dialog.locator(".flowdash-schedule-time input").fill("07:45")
    page.wait_for_timeout(400)
    _shot(page, "schedules-dialog")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_have_count(0)

    rows = page.locator(".flowdash-admin-schedules .flowdash-admin-row")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Weekly sales")
    expect(rows.first).to_contain_text("Mondays at 07:45 UTC")
    expect(rows.first).to_contain_text("alice@example.com, group:sales")
    (schedule,) = schedules_for(tmp_path).all()
    assert schedule.subscribers == ["alice@example.com", "group:sales"]

    rows.first.get_by_role("button", name="Send now").click()
    wait_until(lambda: len(sent) == 1, page)
    history = page.locator(".flowdash-admin-deliveries .flowdash-admin-row")
    expect(history).to_have_count(1)
    expect(history.first).to_contain_text("Sent now")
    expect(history.first).to_contain_text("Sent")
    assert sent[0].subject == "Weekly sales" and sent[0].reason == "manual"
    _shot(page, "schedules-admin")

    rows.first.get_by_role("switch").click()
    expect(rows.first).to_contain_text("Paused")
    wait_until(lambda: schedules_for(tmp_path).all()[0].enabled is False, page)


@pytest.mark.parametrize("dark", [False, True])
def test_schedule_kind_labels_stay_on_one_line(page, tmp_path, dark):
    page.set_viewport_size({"width": 1440, "height": 900})
    if dark:
        page.emulate_media(color_scheme="dark")
    _serve(page, tmp_path, suffix="/admin/schedules", store=MemoryAssetStore())
    page.get_by_role("button", name="New schedule").click()
    dialog = page.get_by_role("dialog")
    buttons = dialog.locator(".flowdash-schedule-kind button")
    expect(buttons).to_have_count(2, timeout=DASHBOARD_LOAD_TIMEOUT)
    heights = [buttons.nth(i).bounding_box()["height"] for i in range(2)]
    lines = [
        buttons.nth(i).evaluate(
            "e => { const r = document.createRange(); r.selectNodeContents(e);"
            " return r.getClientRects().length }"
        )
        for i in range(2)
    ]
    assert lines == [1, 1], lines
    assert heights[0] == heights[1] and heights[0] < 50, heights
    width = dialog.locator(".flowdash-schedule-kind").bounding_box()["width"]
    assert width > 300, width


def test_schedules_are_not_offered_to_someone_not_an_admin(page, tmp_path):
    _serve(page, tmp_path, suffix="/admin/schedules", admin=False)
    page.wait_for_timeout(2000)
    expect(page.locator(".flowdash-admin-schedules-section")).to_have_count(0)


def test_the_smtp_password_is_asked_for_again_when_the_server_changes(page, tmp_path):
    import getpass

    from panel_flowdash.project import PROJECT_FILE

    (tmp_path / PROJECT_FILE).write_text(
        f"general:\n  admins: [{getpass.getuser()}]\n"
        "delivery:\n  smtp:\n    host: smtp.example.com\n    username: reports\n"
        "    password: ${SMTP_PASSWORD}\n"
    )
    _serve(page, tmp_path, suffix="/admin/schedules", admin=False)
    section = page.locator(".flowdash-admin-schedules-section")
    expect(section).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)

    page.get_by_role("button", name="Email settings").click()
    dialog = page.locator(".flowdash-smtp-dialog")
    expect(dialog).to_be_visible()
    host = dialog.locator(".flowdash-smtp-host input")
    expect(host).to_have_value("smtp.example.com")
    host.fill("smtp.elsewhere.example")
    page.locator(".flowdash-smtp-save").click()
    expect(dialog).to_contain_text("The server changed: enter its password again.")
    text = (tmp_path / PROJECT_FILE).read_text()
    assert "smtp.example.com" in text and "smtp.elsewhere.example" not in text

    password = dialog.locator(".flowdash-smtp-password input")
    password.fill("${SMTP_PASSWORD}")
    page.locator(".flowdash-smtp-save").click()
    expect(dialog).to_have_count(0)
    wait_until(lambda: "smtp.elsewhere.example" in (tmp_path / PROJECT_FILE).read_text(), page)
