"""
Smoke test of a running ships container (or any server of the ship traffic example) in Chromium.

    SHIPS_URL=http://localhost:8091 pytest deploy/ship_traffic/test_smoke.py --timeout 900

Without sign-in the browser opens the app directly. With Google sign-in on, set
``SHIPS_SIGNED_IN_AS`` to an admin's email and put the server's ``PANEL_COOKIE_SECRET`` and
``PANEL_OAUTH_ENCRYPTION`` in the environment: the test then signs the browser's session
cookies itself, as Panel does after a Google sign-in, instead of going through Google. Without
them, only the sign-in redirect is checked.

``SHIPS_EXPECT_POSITIONS`` is the national map's position count, 231,990,842 for the full month.
Ask runs one live question on the default model, Luna (a cent or two on OpenRouter); ``SHIPS_SKIP_ASK=1`` leaves it
out. Every browser test fails on a response of 400 or more or an uncaught page error.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.parse
import urllib.request

import pytest
from playwright.sync_api import Page, expect

URL = os.environ.get("SHIPS_URL", "http://localhost:8091").rstrip("/")
SIGNED_IN_AS = os.environ.get("SHIPS_SIGNED_IN_AS")
EXPECT_POSITIONS = int(os.environ.get("SHIPS_EXPECT_POSITIONS", "231990842"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(path: str):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        return opener.open(URL + path, timeout=300)
    except urllib.error.HTTPError as response:
        return response


def _sign_in_cookies(user: str) -> list[dict]:
    """Return the cookies Panel's OAuth handler sets after a sign-in, for *user*."""
    from cryptography.fernet import Fernet
    from tornado.web import create_signed_value

    secret = os.environ["PANEL_COOKIE_SECRET"]
    fernet = Fernet(os.environ["PANEL_OAUTH_ENCRYPTION"])
    claims = json.dumps({"email": user, "user": user}).encode()
    id_token = ".".join(
        base64.urlsafe_b64encode(part).rstrip(b"=").decode()
        for part in (b'{"alg":"none"}', claims, b"")
    )
    values = {"user": user.encode(), "id_token": fernet.encrypt(id_token.encode())}
    host = urllib.parse.urlsplit(URL)
    return [
        {
            "name": name,
            "value": create_signed_value(secret, name, value).decode(),
            "domain": host.hostname,
            "path": "/",
            "secure": host.scheme == "https",
            "httpOnly": True,
        }
        for name, value in values.items()
    ]


@pytest.fixture
def signed_in(context):
    """Sign the browser in as ``SHIPS_SIGNED_IN_AS``, if set."""
    if SIGNED_IN_AS:
        context.add_cookies(_sign_in_cookies(SIGNED_IN_AS))
    return context


@pytest.fixture
def failures(page: Page, signed_in):
    """Collect the failed responses and page errors while the test runs, and fail on any."""
    bad: list[str] = []
    page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    page.on("pageerror", lambda err: bad.append(f"page error: {err}"))
    yield bad
    assert not bad, f"failures: {bad}"


def test_liveness():
    """Answer the liveness probe."""
    assert _get("/liveness").status == 200


def test_sign_in_redirect():
    """With sign-in on, a visitor without a session is sent to Google's sign-in for the app's client.

    Google answers a redirect URI the client doesn't list with its redirect_uri_mismatch error
    page, so the test follows the redirect to Google too.
    """
    response = _get("/")
    if response.status == 200:
        pytest.skip("the server runs without sign-in")
    assert response.status == 302
    location = urllib.parse.urljoin(URL + "/", response.headers["Location"])
    if location.startswith(URL):
        response = _get(location[len(URL) :])
        assert response.status == 302
        location = response.headers["Location"]
    target = urllib.parse.urlsplit(location)
    query = urllib.parse.parse_qs(target.query)
    assert target.hostname == "accounts.google.com"
    assert query["redirect_uri"] == [URL + "/login"]
    assert query["client_id"][0].endswith(".apps.googleusercontent.com")
    with urllib.request.urlopen(location, timeout=60) as google:
        landed = urllib.parse.urlsplit(google.url)
        body = google.read().decode("utf-8", "replace")
    assert landed.hostname == "accounts.google.com"
    assert "/oauth/error" not in landed.path and "redirect_uri_mismatch" not in body, landed.path


def test_home_loads(page: Page, failures):
    """Show the app's title and the seeded dashboards in Browse."""
    page.goto(URL + "/?view=browse")
    expect(page).to_have_title(re.compile("Ship Traffic"), timeout=120_000)
    expect(page.get_by_text("Every ship in US waters").first).to_be_visible(timeout=120_000)


def test_us_waters_map_draws_the_month(page: Page, failures):
    """Draw the national map with the DatashaderLayer and count every position."""
    start = time.monotonic()
    page.goto(URL + "/asset/us-waters")
    # The DatashaderLayer's canvas only appears once the browser has loaded the bundle.
    canvas = page.locator("canvas[data-selection-tool]").first
    expect(canvas).to_be_visible(timeout=600_000)
    expect(page.get_by_text(f"{EXPECT_POSITIONS:,}", exact=True)).to_be_visible(timeout=600_000)
    expect(page.locator(".vega-embed svg.marks")).to_have_count(3, timeout=120_000)
    print(f"map and counts after {time.monotonic() - start:.1f} s")  # noqa: T201
    page.get_by_text("Box", exact=True).first.click()
    expect(canvas).to_have_attribute("data-selection-tool", "box")


def test_baltimore_report(page: Page, failures):
    """Open the Baltimore dashboard's report with every number filled in."""
    page.goto(URL + "/asset/baltimore")
    expect(page.locator("canvas[data-selection-tool]").first).to_be_visible(timeout=600_000)
    # The dashboard bar links the report once someone has made it; before, More actions makes it.
    made = page.get_by_role("button", name=re.compile("^Report: "))
    if made.count():
        made.first.click()
    else:
        page.get_by_role("button", name="More actions").first.click()
        page.get_by_role("menuitem", name="Report", exact=True).click()
    report = page.locator(".flowdash-report")
    expect(report.get_by_text("AIS positions", exact=False).first).to_be_visible(timeout=120_000)
    expect(report.get_by_text("{{")).to_have_count(0)


@pytest.mark.skipif(os.environ.get("SHIPS_SKIP_ASK") == "1", reason="SHIPS_SKIP_ASK=1")
def test_ask_answers(page: Page, failures):
    """Home opens on Ask; a question starts a chat whose answer reads the port calls table."""
    page.goto(URL + "/")
    box = page.get_by_placeholder("Ask a question about your data…")
    expect(box).to_be_visible(timeout=120_000)
    box.fill("How many port calls are in the port calls table?")
    box.press("Enter")
    expect(page.get_by_text(re.compile(r"18,?377")).first).to_be_visible(timeout=300_000)
