"""Scrolls an element into view once it stops moving, e.g. a tile the grid is still placing."""

from __future__ import annotations

from panel.custom import JSComponent

from panel_flowdash.ui.controls_bar import STICKY_CLASS


class SettledScroll(JSComponent):
    """Scrolls the first element carrying a CSS class into view once it has settled.

    pmui's ``Reveal`` scrolls as soon as the element exists. A tile just added
    to the grid is still moving then: the grid animates it into place, and a
    drawer opening beside the grid narrows it and lays the tiles out again.
    This waits until the element has kept its place for a few checks, for at
    most ``timeout`` milliseconds, and then scrolls it into view. The page's
    shadow roots are searched until the element is found, and after that
    only its box is read. It renders nothing itself, but must be on the page.
    The element stops below a sticky bar over its column, such as the controls
    bar while tiles are arranged, rather than under it.
    """

    _esm = "settled_scroll.js"

    def scroll_to(self, css_class: str, timeout: int = 3000):
        """Scroll the first element carrying *css_class* into view once it has settled."""
        self._send_msg({"css_class": css_class, "timeout": timeout, "sticky_class": STICKY_CLASS})
