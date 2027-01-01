"""Helpers shared by the UI tests."""

import json
import os
import re
import time
import uuid
import warnings
from contextlib import contextmanager
from pathlib import Path
from types import FunctionType, MethodType
from urllib.parse import urlsplit

from panel.io.state import state
from panel.tests.util import serve_and_wait, serve_component as _serve_component, wait_until

_MODULE_SERVERS = {}

# Whether every stylesheet linked into a shadow root has loaded.
_STYLESHEETS_SETTLED = """() => {
    const settled = (root) => [...root.querySelectorAll('*')].every((el) => el.shadowRoot == null || (
        [...el.shadowRoot.querySelectorAll('link[rel="stylesheet"]')].every((link) => link.sheet != null)
        && settled(el.shadowRoot)
    ))
    return settled(document)
}"""

# Whether every Bokeh document on the page has rendered and gone idle.
_DOCUMENTS_IDLE = (
    "() => window.Bokeh?.documents?.length > 0 && Bokeh.documents.every((d) => d.is_idle)"
)

# Opening a dashboard builds the models of the whole editor in one go, which on
# a busy CI runner takes longer than the 5 s that ``expect`` waits by default.
DASHBOARD_LOAD_TIMEOUT = 20000

# A scripted agent run of a few tool calls takes about 1.5 s on a desktop and
# over 20 s on a Windows runner, most of it in the first tool call of a test
# worker, so waits for a run to end get this much.
AGENT_RUN_TIMEOUT = 60000

#: Set to a directory to keep a screenshot of each screen the tests reach.
SHOTS = os.environ.get("FD_ANSWER_CARD_SHOTS")


def _shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


# A JS helper for page.evaluate bodies: all(root, selector) collects the matches
# of *selector* under *root*, through every shadow root.
SHADOW_ALL = """  const all = (root, selector, acc = []) => {
    root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) all(el.shadowRoot, selector, acc); });
    root.querySelectorAll(selector).forEach(el => acc.push(el));
    return acc;
  };
"""


# The number of inert elements on the page, across shadow roots.
INERT_COUNT = """() => {
  const found = []
  const walk = (root) => root.querySelectorAll("*").forEach((el) => {
    if (el.inert) found.push(el)
    if (el.shadowRoot) walk(el.shadowRoot)
  })
  walk(document)
  return found.length
}"""


def ask_button(page):
    """The dashboard bar's Ask toggle, named by its description.

    In view mode it docks the Explore feed beside the dashboard or the
    report; in edit mode it opens and closes the assistant's drawer.
    """
    return page.get_by_role(
        "button", name=re.compile(r"^Ask about this (dashboard|report)$")
    ).filter(visible=True)


def edit_button(page):
    """The dashboard bar's Edit button, shown in view mode to whoever may edit."""
    return page.get_by_role("button", name="Edit", exact=True).filter(visible=True).first


def refresh_button(page):
    """The dashboard bar's Refresh button, named by its description and the last refresh.

    Palette items whose description mentions refreshing match a bare "Refresh".
    """
    return page.get_by_role("button", name=re.compile(r"^Refresh now\b"))


def open_assistant(page):
    """Open the assistant's drawer on a dashboard: Edit if in view mode, then Ask.

    The top bar's Assistant button is hidden on dashboard pages, where the
    bar's Ask opens the drawer in edit mode. Ask left on in view mode opens
    it as edit mode starts.
    """
    from playwright.sync_api import expect

    edit = (
        page.locator("header.MuiAppBar-root")
        .get_by_role("button", name="Edit", exact=True)
        .filter(visible=True)
    )
    done = page.get_by_role("button", name="Done", exact=True).filter(visible=True)
    expect(edit.or_(done).first).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    if edit.count():
        edit.click()
        expect(done).to_be_visible(timeout=DASHBOARD_LOAD_TIMEOUT)
    ask = ask_button(page)
    if ask.get_attribute("aria-pressed") != "true":
        ask.click()
        # Off Ask, whose tooltip would otherwise stay over the edit actions beside it.
        page.mouse.move(0, 0)
    # The drawer slides in from off screen; a control inside it reached by the
    # keyboard before it lands is still outside the window and may refuse to open.
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    drawer = page.locator(".MuiDrawer-paper").filter(has=chat)
    if drawer.count():
        expect(drawer).to_have_css("transform", "none", timeout=DASHBOARD_LOAD_TIMEOUT)


def ask_agent(page, text):
    """Open the assistant's drawer, send *text* and return the chat box."""
    open_assistant(page)
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.fill(text)
    chat.press("Enter")
    return chat


def choose_dataflow(page, timeout=DASHBOARD_LOAD_TIMEOUT):
    """Show the Dataflow view of a dashboard opened with ?edit=true.

    The editor opens Layout (or Split) only once the browser's stored preferences
    arrive. Dataflow is the view shown until then, so a click on it is a no-op
    that Layout replaces a moment later.
    """
    from playwright.sync_api import expect

    layout = page.get_by_role("button", name="Layout", exact=True)
    expect(layout).to_have_attribute("aria-pressed", "true", timeout=timeout)
    dataflow = page.get_by_role("button", name="Dataflow", exact=True)
    dataflow.click()
    expect(dataflow).to_have_attribute("aria-pressed", "true")


def ask_from_palette(page, text):
    """Ask *text* from the command palette, which opens its drawer in view mode too."""
    from panel_flowdash.ui.command_palette import PLACEHOLDER

    page.keyboard.press("ControlOrMeta+k")
    page.get_by_role("combobox", name=PLACEHOLDER).press_sequentially(text)
    page.get_by_role("option", name=re.compile("^Ask")).click()


def as_served_app(app, kwargs):
    """Return *app* to serve, a mapping of routes to one app served as that app on its subpaths.

    ``flowdash serve`` serves the app on every path below its root, which it
    reads its page from, so a test serving one app on several routes gets the
    same.
    """
    if isinstance(app, dict) and app and len({id(value) for value in app.values()}) == 1:
        kwargs.setdefault("subpaths", True)
        return next(iter(app.values()))
    return app


def serve_component(page, app, suffix="", wait=True, **kwargs):
    """Serve *app* and, with *wait*, return once the page takes input.

    Panel's ``serve_component`` gives the first render five seconds, while
    the first page a test worker opens can take longer as the browser
    compiles the component bundles. Its page template also covers the page
    with a loading overlay until the root view reports idle; locator actions
    wait for it, but raw ``page.mouse`` and ``page.keyboard`` input lands on
    the overlay instead.
    """
    app = as_served_app(app, kwargs)
    server = _MODULE_SERVERS.get(page)
    # The shared server serves every subpath. Pass subpaths=False to test a 404.
    # Distinct route handlers and options such as a prefix need their own server.
    if server is not None and not isinstance(app, dict) and kwargs in ({}, {"subpaths": True}):
        server.app = app
        messages = []
        page.on("console", lambda msg: messages.append(msg))
        goto_served(page, server.base_url, suffix, wait)
        return messages, urlsplit(server.base_url).port

    result = _serve_component(page, app, suffix=suffix, wait=False, **kwargs)
    if wait:
        wait_for_page(page)
    return result


@contextmanager
def serve_module_app(app, **kwargs):
    """Serve *app* for the lifetime of a module-scoped fixture and return its base URL.

    The server survives the function-scoped ``server_cleanup`` fixture so tests
    in one module share a single Tornado server instead of spinning up a fresh
    one per test. Teardown stops the server and its thread cleanly.
    """
    from ..conftest import _PERSISTENT_SERVERS

    app = as_served_app(app, kwargs)
    server_id = kwargs.pop("server_id", f"module-{uuid.uuid4().hex}")
    _PERSISTENT_SERVERS.add(server_id)
    try:
        port = serve_and_wait(app, server_id=server_id, **kwargs)
        yield f"http://127.0.0.1:{port}"
    finally:
        _PERSISTENT_SERVERS.discard(server_id)
        thread = state._threads.pop(server_id, None)
        entry = state._servers.pop(server_id, None)
        try:
            if thread is not None:
                thread.stop()
            elif entry is not None:
                entry[0].stop()
        except (RuntimeError, OSError) as exc:
            warnings.warn(
                f"Failed to stop module server {server_id}: {exc}",
                RuntimeWarning,
                stacklevel=2,
            )


def goto_served(page, base_url, suffix="", wait=True):
    """Navigate *page* to ``base_url + suffix`` on a shared server and wait for it."""
    page.goto(f"{base_url}{suffix}", wait_until="domcontentloaded")
    if wait:
        wait_for_page(page)


def wait_for_page(page):
    """Wait until a freshly loaded or reloaded page has rendered and takes input."""
    page.wait_for_function(_DOCUMENTS_IDLE, timeout=30000)
    page.locator("#loader").wait_for(state="hidden", timeout=30000)
    wait_for_stylesheets(page)


def url_path(page):
    """Return the path of the page's URL."""
    return urlsplit(page.url).path


def goto_path(page, path):
    """Go to *path* (with any query) on the server the page is on and wait for it."""
    route, _, query = path.partition("?")
    page.goto(urlsplit(page.url)._replace(path=route or "/", query=query).geturl())
    wait_for_page(page)


def rail_button(page, label):
    """The navigation rail's button or link *label*.

    Within the rail: the admin section list repeats some labels, e.g. Components.
    """
    rail = page.get_by_role("navigation").filter(
        has=page.get_by_role("button", name="Home", exact=True)
    )
    return (
        rail.get_by_role("button", name=label, exact=True)
        .or_(rail.get_by_role("link", name=label, exact=True))
        .first
    )


def wait_for_stylesheets(page):
    """Wait until every stylesheet linked into a shadow root has loaded.

    Views rendered after the page loaded link their own stylesheets, so a test
    reading their computed styles waits for these too.
    """
    page.wait_for_function(_STYLESHEETS_SETTLED, timeout=15000)


def in_session(page, editor, fn):
    """Run *fn* on the session's event loop, holding its document like a browser event would, and return its result.

    Changes made from the test's thread reach the page through next-tick
    callbacks, which can arrive after messages that callbacks holding the
    document send meanwhile; the agent's tools always run holding it.
    """
    # The first rendered root's document: the page's session.
    doc = next(iter(editor._view._models.values()))[0].document
    done = []

    def run():
        try:
            done.append((fn(), None))
        except Exception as exc:
            done.append((None, exc))

    doc.add_next_tick_callback(run)
    wait_until(lambda: bool(done), page, timeout=30000)
    result, error = done[0]
    if error is not None:
        raise error
    return result


def stable_box(locator, page=None, timeout=8000):
    """Return the bounding box of *locator* once it stops moving.

    Nodes on the canvas grow as their views render and the viewport fits
    them, so a box read too early points at where a handle used to be.
    """
    locator.wait_for(state="visible", timeout=timeout)
    boxes = []

    def settled():
        boxes.append(locator.bounding_box())
        return len(boxes) >= 3 and boxes[-1] is not None and boxes[-1] == boxes[-2] == boxes[-3]

    wait_until(settled, page, timeout=timeout, interval=100)
    return boxes[-1]


def stable_boxes(locators, page=None, timeout=8000):
    """Return the bounding boxes of *locators* once all of them stop moving.

    Waits for every locator in one pass instead of N sequential ``stable_box``
    polls, saving several seconds when checking a row of toolbar buttons.
    """
    for locator in locators:
        locator.wait_for(state="visible", timeout=timeout)
    snapshots = []

    def settled():
        current = [locator.bounding_box() for locator in locators]
        snapshots.append(current)
        return (
            len(snapshots) >= 3
            and all(box is not None for box in current)
            and snapshots[-1] == snapshots[-2] == snapshots[-3]
        )

    wait_until(settled, page, timeout=timeout, interval=100)
    return snapshots[-1]


def grid_item(page, editor, instance_id):
    """Return the grid item holding the tile of *instance_id*."""
    key = next(c for c in editor._inspect_tiles[instance_id].css_classes if "-key-" in c)
    return page.locator(".muuri-grid-item").filter(has=page.locator(f".{key}"))


def visual_nth(locator, index):
    """Return the element of *locator* at visual position *index* (top to bottom)."""
    dom_index = locator.evaluate_all(
        """(els, idx) => {
          const ordered = els
            .map((el, i) => [el.getBoundingClientRect().top, i])
            .sort((a, b) => a[0] - b[0]);
          return ordered[idx]?.[1] ?? idx;
        }""",
        index,
    )
    return locator.nth(dom_index)


def pick_menu_item(page, menu, label):
    """Open *menu* and pick *label* from it, once the menu lists it."""
    from playwright.sync_api import Error as PlaywrightError

    item = page.get_by_role("menuitem", name=label)

    def picked():
        # The menu closes if its entries change as it opens, e.g. just after a move.
        menu.scroll_into_view_if_needed()
        menu.click()
        try:
            item.click(timeout=1500)
        except PlaywrightError:
            page.keyboard.press("Escape")
            return False
        return True

    wait_until(picked, page, timeout=15000)


def center(box):
    """The center point of a bounding box."""
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


# The width and height each tile on the grid is drawn at, by the key class of its tile.
_DRAWN_SIZES = """() => {
  const out = {}
  const walk = (root) => root.querySelectorAll("*").forEach((el) => {
    if (el.classList?.contains("muuri-grid-item")) {
      const tile = el.querySelector('[class*="flowdash-tile-key-"]')
      const key = tile && [...tile.classList].find((c) => c.startsWith("flowdash-tile-key-"))
      if (key) out[key] = [parseFloat(el.getAttribute("data-width")), parseFloat(el.style.height)]
    }
    if (el.shadowRoot) walk(el.shadowRoot)
  })
  walk(document)
  return out
}"""


def tile_sizes_match(page, editor):
    """Whether every tile is drawn at the width and height its layout entry gives it.

    A tile the grid sizes to its content (its height is None) is only checked for its width.
    """
    keys = {
        next(c for c in tile.css_classes if c.startswith("flowdash-tile-key-")): iid
        for iid, tile in editor._inspect_tiles.items()
        if iid in editor._grid_ids
    }
    if editor._deferred_grid_layout is not None:
        return False
    # What the grid was told to draw, one entry per tile in its order.
    entries = dict(zip(editor._grid_ids, editor._tile_grid.layout, strict=False))
    drawn = page.evaluate(_DRAWN_SIZES)
    shown = [
        k
        for k, iid in keys.items()
        if entries.get(iid, {}).get("visible", True)
        and {"width", "height"} <= entries.get(iid, {}).keys()
    ]
    if not shown or any(k not in drawn for k in shown):
        return False
    return all(
        abs(drawn[k][0] - entries[keys[k]]["width"]) < 0.01
        and (
            entries[keys[k]]["height"] is None
            or abs(drawn[k][1] - entries[keys[k]]["height"]) < 0.5
        )
        for k in shown
    )


def select_option(page, name):
    """An option of an open panel-material-ui Select menu.

    The options are menuitems up to panel-material-ui 0.17 and listbox
    options from panel-material-ui#836 on, so this matches either role.
    """
    return page.get_by_role("option", name=name).or_(page.get_by_role("menuitem", name=name))


_PAST_RIGHT_EDGE = """(scrolls) => {
  const roots = [document]
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot)
    }
  }
  const up = (el) => el.parentElement || (el.getRootNode && el.getRootNode().host)
  const inScroller = (el) => {
    for (let node = up(el); node; node = up(node)) {
      if (scrolls.some((cls) => node.classList && node.classList.contains(cls))) return true
    }
    return false
  }
  const width = window.innerWidth
  const past = (el) => {
    const box = el.getBoundingClientRect()
    return box.width > 0 && box.height > 0 && box.right > width + 1
  }
  const found = []
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) {
      // Only the outermost element reaching past the edge, not everything inside it.
      const parent = up(el)
      if (!past(el) || (parent && parent !== document.documentElement && past(parent))) continue
      // An SVG clips what it draws to its own box.
      if (el.ownerSVGElement) continue
      if (getComputedStyle(el).visibility === "hidden" || inScroller(el)) continue
      const box = el.getBoundingClientRect()
      found.push(`${el.tagName}.${String(el.className).slice(0, 60)} at ${box.left}..${box.right}`)
    }
  }
  return found
}"""


def past_right_edge(page, scrolls=()):
    """Return the elements reaching past the right edge of the window, outside the *scrolls* containers.

    *scrolls* are the CSS classes of containers meant to scroll sideways, e.g. a wide table.
    """
    return page.evaluate(_PAST_RIGHT_EDGE, list(scrolls))


# The colour an element shows: its own background or, where that is transparent,
# the first one behind it, across shadow roots. A canvas turns whatever form the
# colour computes to (rgb, color(srgb), oklab from a color-mix) into rgb.
_SHOWN_BACKGROUND = """el => {
  const rgb = (color) => {
    const ctx = document.createElement("canvas").getContext("2d")
    ctx.fillStyle = color
    ctx.fillRect(0, 0, 1, 1)
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data
    return `rgb(${r}, ${g}, ${b})`
  }
  let node = el
  while (node) {
    if (node.nodeType === 1) {
      const bg = getComputedStyle(node).backgroundColor
      if (bg !== "rgba(0, 0, 0, 0)") return rgb(bg)
    }
    node = node.parentNode ?? node.host
  }
  return null
}"""


def shown_background(locator) -> str:
    """Return the background colour *locator*'s element shows, its own or the one behind it."""
    return locator.evaluate(_SHOWN_BACKGROUND)


def brightness(color: str) -> float:
    """Return the mean of a computed colour's red, green and blue, from 0 to 255.

    Takes ``rgb()``/``rgba()`` and the ``color(srgb ...)`` form a ``color-mix()`` computes to.
    """
    values = [float(v) for v in re.findall(r"[\d.]+", color)[:3]]
    if color.startswith("color("):
        values = [255 * v for v in values]
    return sum(values) / 3


class ModuleServer:
    """Share the listener, not the editor or factory that owns the test's store."""

    base_url: str
    app = None

    def create(self):
        app = self.app
        # Like Panel, call factories on the server thread once per session.
        return app() if isinstance(app, (FunctionType, MethodType)) else app

    @contextmanager
    def for_page(self, page):
        _MODULE_SERVERS[page] = self
        try:
            yield page
        finally:
            del _MODULE_SERVERS[page]
            self.app = None


class HeldSocket:
    """Hold back the messages of the page's Bokeh WebSocket, as a slow connection would.

    Route it before the page loads. ``hold("server")`` keeps the server's
    messages from the browser, ``hold("page")`` the browser's from the
    server; ``release()`` delivers what was held, in order.
    """

    def __init__(self, page):
        self._held = {"server": [], "page": []}
        self._holding = set()
        self._page_side = self._server_side = None
        page.route_web_socket(re.compile(r"/ws(\?|$)"), self._route)

    def _route(self, ws):
        self._page_side = ws
        self._server_side = ws.connect_to_server()
        ws.on_message(lambda message: self._pass("page", message))
        self._server_side.on_message(lambda message: self._pass("server", message))

    def _target(self, source):
        return self._server_side if source == "page" else self._page_side

    def _pass(self, source, message):
        if source in self._holding:
            self._held[source].append(message)
        else:
            self._target(source).send(message)

    def hold(self, source):
        self._holding.add(source)

    def held(self, source) -> int:
        return len(self._held[source])

    def release(self):
        for source in ("page", "server"):
            self._holding.discard(source)
            held, self._held[source] = self._held[source], []
            for message in held:
                self._target(source).send(message)


# The contrast of an element's text against the background it is drawn on, as
# WCAG computes it, compositing translucent text and backgrounds up through shadow roots.
_CONTRAST = """el => {
  const rgba = (c) => {
    const [r, g, b, a = 1] = c.match(/[\\d.]+/g).map(Number)
    return [r, g, b, a]
  }
  const over = ([r, g, b, a], [R, G, B]) => [r * a + R * (1 - a), g * a + G * (1 - a), b * a + B * (1 - a)]
  const layers = []
  let node = el
  while (node) {
    if (node.nodeType === 1) {
      const bg = rgba(getComputedStyle(node).backgroundColor)
      if (bg[3] > 0) { layers.push(bg) }
      if (bg[3] === 1) { break }
    }
    node = node.parentNode || node.host
  }
  let bg = [255, 255, 255]
  for (const layer of layers.reverse()) { bg = over(layer, bg) }
  const fg = over(rgba(getComputedStyle(el).color), bg)
  const lum = (c) => {
    const [r, g, b] = c.map((v) => {
      v /= 255
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}"""


def contrast(locator) -> float:
    """Return the WCAG contrast ratio of *locator*'s text against what is behind it."""
    return locator.evaluate(_CONTRAST)


def model_ids(*objects) -> set[str]:
    """The ids of the Bokeh models rendered for Panel *objects* on the page."""
    ids = set()
    for obj in objects:
        for model, _parent in list(obj._models.values()):
            ids.add(model.id)
            # A custom component's parameters change on its data model.
            data = getattr(model, "data", None)
            if data is not None and hasattr(data, "id"):
                ids.add(data.id)
    return ids


def patch_events(payload) -> list[dict] | None:
    """The events of a server message's document patch, or None for any other frame.

    Never raises: an error in a websocket listener breaks Playwright's
    dispatch of later events.
    """
    if not isinstance(payload, str) or '"events"' not in payload:
        return None
    try:
        content = json.loads(payload)
    except ValueError:
        return None
    events = content.get("events") if isinstance(content, dict) else None
    if not isinstance(events, list):
        return None
    return [event for event in events if isinstance(event, dict)]


class PatchRecorder:
    """Records the document patches the server sends *page*, one entry per message.

    The browser applies each message on its own and may paint in between, so
    a logical update whose changes arrive in several messages shows its
    intermediate states: a button restyled before the panel it belongs to,
    a placeholder emptied before it is filled. Create the recorder before the
    page loads.
    """

    def __init__(self, page):
        self.page = page
        self.messages: list[list[dict]] = []
        self._last = time.monotonic()
        page.on("websocket", lambda ws: ws.on("framereceived", self._received))

    def _received(self, payload):
        events = patch_events(payload)
        if events is not None:
            self.messages.append(events)
            self._last = time.monotonic()

    def mark(self) -> int:
        """Return a mark to read the messages received after it with `since`."""
        return len(self.messages)

    def since(self, mark: int, *objects) -> list[list[dict]]:
        """Return the messages received since *mark*, only those changing one of *objects* if any are given."""
        messages = self.messages[mark:]
        if not objects:
            return messages
        ids = model_ids(*objects)
        return [events for events in messages if touches(events, ids)]

    def settle(self, quiet_ms: int = 600, timeout: int = 15000):
        """Wait until no message arrived for *quiet_ms*, e.g. once an update is visible on the page."""
        # Playwright's sync API only delivers events while the test calls into it.
        end = time.monotonic() + timeout / 1000
        while time.monotonic() < end:
            self.page.wait_for_timeout(100)
            if time.monotonic() - self._last > quiet_ms / 1000:
                return
        raise TimeoutError(f"Messages kept arriving for {timeout} ms")

    def assert_one_message(self, mark: int, *objects):
        """Assert that the changes of *objects* since *mark* reached the page in one message."""
        messages = self.since(mark, *objects)
        assert len(messages) == 1, (
            f"{len(messages)} messages changed {[type(o).__name__ for o in objects]}: "
            f"{[[e.get('attr') for e in m] for m in messages]}"
        )


def touches(events: list[dict], ids: set[str]) -> bool:
    """Whether a message's *events* change one of the models *ids*."""
    return any((event.get("model") or {}).get("id") in ids for event in events)
