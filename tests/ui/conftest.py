"""Fixtures shared by the UI tests."""

import pytest

# panel-material-ui links its Roboto and Material Icons stylesheets from esm.sh,
# so every page would fetch them over the internet and wait_for_page would wait
# for them. Each worker fetches them once and serves later pages from memory.
_CDN = "https://esm.sh/**"
_CDN_RESPONSES = {}


def _from_cache(route):
    url = route.request.url
    cached = _CDN_RESPONSES.get(url)
    if cached is None:
        response = route.fetch()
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
    """Pytest-playwright's browser context, with CDN stylesheets served from the worker's cache."""
    context.route(_CDN, _from_cache)
    return context
