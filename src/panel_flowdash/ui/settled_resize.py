"""Has the views of a dashboard measure their box again once it has settled."""

from __future__ import annotations

from panel.custom import JSComponent


class SettledResize(JSComponent):
    """Replays a window resize as the views under some elements change size.

    A view such as a Vega chart sized by its container draws at the size its
    box has when it renders. When its box changes right after, for example as
    the caption above it arrives, Bokeh can miss the change: a layout updates
    its children's boxes before their own resize observers run, which then see
    no change, and the chart keeps drawing past its tile. Charts measure their
    container again on a window resize, so this replays one each time the
    views' boxes change, and once they have kept still for a few checks, for
    at most ``timeout`` milliseconds. It renders nothing itself, but must be
    on the page.
    """

    _esm = "settled_resize.js"

    def resize_when_settled(self, css_classes: list[str], timeout: int = 5000):
        """Replay a window resize once the views under elements carrying *css_classes* settle."""
        self._send_msg({"css_classes": list(css_classes), "timeout": timeout})
