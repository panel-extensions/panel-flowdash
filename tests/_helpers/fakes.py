from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import MagicMock

import panel as pn
import param
import pytest
from bokeh.document import Document

from panel_flowdash import users


class FakeLocation(param.Parameterized):
    """A minimal stand-in for ``pn.state.location``.

    The real :class:`panel.io.location.Location` watches ``pathname`` and
    reaches for ``state.curdoc.session_context``, which does not exist
    outside a live server session. This exposes just the attributes the
    navigation code touches.
    """

    pathname = param.String(default="/")
    href = param.String(default="")
    search = param.String(default="")
    # Whether the change applied is the browser's Back or Forward.
    navigating = False


def http_request(peer: str | None, headers=None, family=socket.AF_INET):
    context = SimpleNamespace(
        address=(peer, 50000) if peer else "/tmp/flowdash.sock",
        # Windows has no socket.AF_UNIX; any family but INET and INET6 has no IP.
        address_family=family if peer else getattr(socket, "AF_UNIX", -1),
    )
    return SimpleNamespace(
        arguments={},
        cookies={},
        headers=dict(headers or {}),
        connection=SimpleNamespace(context=context),
        protocol="http",
        host="127.0.0.1:5006",
        path="/",
        uri="/",
    )


@pytest.fixture
def sign_in(monkeypatch):
    """Sign in with Google: ``sign_in(email, **claims)`` returns the account's user info."""
    monkeypatch.setattr(pn.config, "oauth_provider", "google")
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    users._REFUSED.clear()
    state: dict = {}
    monkeypatch.setattr(type(pn.state), "user", property(lambda s: state.get("user")))
    monkeypatch.setattr(type(pn.state), "user_info", property(lambda s: state.get("info")))

    def signed_in(email, **claims):
        state["user"] = email
        state["info"] = {"email": email, "email_verified": True, **claims}
        return state["info"]

    yield signed_in
    users._REFUSED.clear()


class SessionDoc(Document):
    """A served session's document, with its next-tick callbacks run by `tick`."""

    def __init__(self):
        super().__init__()
        self.ticks = []
        self._session = MagicMock()

    @property
    def session_context(self):
        return self._session

    def add_next_tick_callback(self, callback):
        self.ticks.append(callback)

    def add_timeout_callback(self, callback, timeout):
        self.ticks.append(callback)

    def tick(self):
        self.ticks.pop(0)()

    def run_ticks(self):
        while self.ticks:
            self.tick()
