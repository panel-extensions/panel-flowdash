"""Fixtures shared by the UI tests.

Tests that open their own context with ``browser.new_context`` don't get the
cached route and still fetch from esm.sh.
"""

import pytest

# panel-material-ui links its Roboto and Material Icons stylesheets (and any
# uncompiled module) from esm.sh, so every page would fetch them over the
# internet and wait_for_page would wait for them. Each worker fetches each
# esm.sh URL once and serves later pages from memory; the URLs are versioned.
_CDN = "https://esm.sh/**"
_CDN_RESPONSES = {}


def _from_cache(route):
    url = route.request.url
    cached = _CDN_RESPONSES.get(url)
    if cached is None:
        try:
            response = route.fetch()
        except Exception:
            # Fail the request instead of leaving the page waiting on it.
            route.abort()
            return
        # The body comes decoded, so the encoding and length headers no longer apply.
        headers = {
            name: value
            for name, value in response.headers.items()
            if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        cached = {"status": response.status, "headers": headers, "body": response.body()}
        if response.ok:
            _CDN_RESPONSES[url] = cached
    route.fulfill(**cached)


@pytest.fixture
def context(context):
    """Pytest-playwright's browser context, with esm.sh requests served from the worker's cache."""
    context.route(_CDN, _from_cache)
    return context
