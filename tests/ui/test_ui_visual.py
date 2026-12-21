"""Screenshot tests of the six main pages, light and dark, at a desktop and a phone width.

They are opt-in: ``pytest tests/ui/test_ui_visual.py --ui --visual`` or
``pixi run -e test-ui test-visual``. The baselines in ``tests/ui/visual/`` are
Linux Chromium screenshots, so elsewhere the tests save what they see to
``ui_screenshots/visual/`` and skip the comparison. To update them, run
``pixi run -e test-ui update-visual`` on Linux, or take the PNGs from the
``ui_visual`` artifact of the CI job, whose failures upload what they saw.

The pages come from the energy transition example, with a stub model for the
chat and relative times held still, so that only a change to the UI changes
the pictures.
"""

import importlib.util
import io
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytest.importorskip("pydantic_ai")
pytest.importorskip("playwright")
Image = pytest.importorskip("PIL.Image")
np = pytest.importorskip("numpy")
yaml = pytest.importorskip("yaml")

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from panel_flowdash import MemoryAssetStore, auth
from panel_flowdash.agent.assistant import create_explore_agent
from panel_flowdash.agent.tools import FlowDashDeps
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import CHAT_KIND
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.registry import build_registry
from panel_flowdash.ui import home, launcher

from .util import serve_component, wait_for_page

expect = pytest.importorskip("playwright.sync_api").expect

EXAMPLE = Path(__file__).parents[2] / "examples" / "energy_transition"
SECTIONS = {"_energy", "Sources", "Controls", "Transforms", "Views", "Explore"}
BASELINES = Path(__file__).parent / "visual"
OUTPUT = Path("ui_screenshots") / "visual"
LOAD_TIMEOUT = 45000
#: The pages show the user's name and the project file's path, so every run uses
#: the ones the baselines were taken with: a CI runner's account and /tmp.
USER = "runner"
PROJECT_DIR = Path("/tmp/flowdash-visual")

#: Window sizes: a laptop, and a phone in portrait.
SIZES = {1440: {"width": 1440, "height": 900}, 390: {"width": 390, "height": 844}}
#: The baselines keep a desktop screenshot at half size, a phone one at full size.
SCALE = {1440: 0.5, 390: 1}
#: A pixel differs when one of its channels moves by more than this (of 255).
PIXEL_THRESHOLD = 32
#: A screenshot matches its baseline when at most this share of its pixels differ.
TOLERANCE = 0.002

pytestmark = [
    pytest.mark.ui,
    pytest.mark.visual,
    pytest.mark.skipif(
        not (EXAMPLE / "_data" / "countries.csv.gz").exists(), reason="Example data not available."
    ),
    pytest.mark.filterwarnings("ignore:The inplace keyword in DataFrame.reset_index"),
    pytest.mark.filterwarnings("ignore:reference already known"),
]


def _answer():
    async def stream(messages, info):
        yield "Wind and solar made up 15% of the world's electricity in 2023."

    return FunctionModel(stream_function=stream, model_name="answering")


def _write(path, text):
    """Write *path* whole, so a test in another worker reading it never sees it half written."""
    part = path.with_name(f"{path.name}.{os.getpid()}")
    part.write_text(text)
    os.replace(part, path)


def _project_dir():
    """The example's project file without its model settings and assistant groups, with USER as admin.

    Admin shows the file's path, so it sits at the same path in every run:
    every test writes the same files there.
    """
    directory = PROJECT_DIR
    directory.mkdir(exist_ok=True)
    config = yaml.safe_load((EXAMPLE / PROJECT_FILE).read_text())
    config.pop("ai", None)
    config.pop("permissions", None)
    config.setdefault("general", {})["admins"] = [USER]
    _write(directory / PROJECT_FILE, yaml.safe_dump(config))
    _write(directory / "logo.svg", (EXAMPLE / "logo.svg").read_text())
    return directory


@pytest.fixture
def serve(page, tmp_path, monkeypatch):
    """Serve the example's app at a window *width* in a colour *scheme*; return its base URL."""
    monkeypatch.setenv("ENERGY_DB", str(tmp_path / "dashboards.db"))
    monkeypatch.setattr(sys, "path", [str(EXAMPLE), *sys.path])
    monkeypatch.setattr(auth, "_system_user", lambda: USER)
    # "2 hours ago" whenever the page is shown, instead of "just now" turning into "1 minute ago".
    still = lambda when, now=None: None if when is None else "2 hours ago"
    monkeypatch.setattr(launcher, "relative_time", still)
    monkeypatch.setattr(home, "relative_time", still)
    spec = importlib.util.spec_from_file_location(
        "energy_transition_init", EXAMPLE / "__init__.py"
    )
    project = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(project)
    project.store.close()
    store = MemoryAssetStore()
    project.seed_dashboards(store, USER)
    store.create_asset(USER, "Renewables share", kind=CHAT_KIND)

    def serve(width, scheme):
        routes = FlowDashApp.build_routes(
            registry=build_registry(EXAMPLE),
            store=store,
            project_dir=_project_dir(),
            notifications=False,
            home="explore",
            chats=True,
            agent=Agent(_answer(), deps_type=FlowDashDeps),
            explore_agent=create_explore_agent(_answer()),
            editor_options=project.editor_options,
            page_options={**project.page_options, "dark_theme": scheme == "dark"},
        )
        page.set_viewport_size(SIZES[width])
        serve_component(page, routes)
        url = urlparse(page.url)
        return f"{url.scheme}://{url.netloc}"

    yield serve
    for name in list(sys.modules):
        if name.split(".")[0] in SECTIONS:
            del sys.modules[name]


def _goto(page, base, path, ready):
    page.goto(base + path)
    wait_for_page(page)
    expect(page.locator(ready).filter(visible=True).first).to_be_visible(timeout=LOAD_TIMEOUT)


def _home(page, base):
    _goto(page, base, "/", ".flowdash-home-ask")


def _chat(page, base):
    _goto(page, base, "/chats", ".flowdash-launcher")
    page.get_by_text("Renewables share", exact=True).first.click()
    composer = page.locator(".flowdash-explore textarea").filter(visible=True).first
    expect(composer).to_be_visible(timeout=LOAD_TIMEOUT)
    composer.fill("How much of the world's electricity came from wind and solar?")
    composer.press("Enter")
    answer = page.get_by_text("15% of the world's electricity", exact=False).filter(visible=True)
    expect(answer.first).to_be_visible(timeout=LOAD_TIMEOUT)
    page.mouse.move(0, 0)


def _browse(page, base):
    _goto(page, base, "/?view=browse", ".flowdash-launcher")


def _data(page, base):
    _goto(page, base, "/components", ".fd-gallery-column")


def _admin(page, base):
    _goto(page, base, "/admin/general", ".flowdash-admin-content")


def _dashboard(page, base):
    _goto(page, base, "/asset/energy-overview", ".flowdash-tile")
    expect(page.get_by_text("37,048 Mt", exact=True).filter(visible=True).first).to_be_visible(
        timeout=LOAD_TIMEOUT
    )


# The times a chat shows for itself and each question.
_CLOCK_TIME = re.compile(r"^(today )?\d{1,2}:\d{2}$")


def _masks(page, page_name):
    """The parts of a page that change from run to run, painted over in its screenshot."""
    if page_name == "chat":
        return [page.get_by_text(_CLOCK_TIME)]
    return []


PAGES = {
    "home": _home,
    "chat": _chat,
    "browse": _browse,
    "data": _data,
    "admin": _admin,
    "dashboard": _dashboard,
}


def _screenshot(page, width, mask) -> tuple["Image.Image", bool]:
    """Return the window's screenshot, scaled for the baseline, and whether it stopped changing."""
    page.evaluate("document.fonts.ready.then(() => true)")
    previous, shot, settled = None, None, False
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        shot = page.screenshot(
            animations="disabled", caret="hide", scale="css", mask=mask, mask_color="#808080"
        )
        if shot == previous:
            settled = True
            break
        previous = shot
        page.wait_for_timeout(300)
    image = Image.open(io.BytesIO(shot)).convert("RGB")
    if SCALE[width] != 1:
        size = (round(image.width * SCALE[width]), round(image.height * SCALE[width]))
        image = image.resize(size, Image.Resampling.LANCZOS)
    return image, settled


def _difference(actual, baseline):
    """Return the share of pixels that differ and an image marking them, or None when the sizes differ."""
    if actual.size != baseline.size:
        return None, None
    a = np.asarray(actual, dtype=np.int16)
    b = np.asarray(baseline, dtype=np.int16)
    changed = (np.abs(a - b) > PIXEL_THRESHOLD).any(axis=2)
    marked = (np.asarray(baseline.convert("L").convert("RGB")) * 0.3).astype(np.uint8)
    marked[changed] = (255, 0, 64)
    return changed.mean(), Image.fromarray(marked)


def _save(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, optimize=True)


def _check(request, name, image):
    """Compare *image* with its baseline; return a failure message or None."""
    baseline_path = BASELINES / f"{name}.png"
    if request.config.getoption("--update-visual"):
        _save(image, baseline_path)
        return None
    if not baseline_path.exists():
        _save(image, OUTPUT / f"{name}.png")
        return f"{name}: no baseline; saved {OUTPUT / name}.png"
    share, marked = _difference(image, Image.open(baseline_path).convert("RGB"))
    if share is not None and share <= TOLERANCE:
        return None
    _save(image, OUTPUT / f"{name}.png")
    if marked is None:
        return f"{name}: size {image.size} differs from the baseline's"
    _save(marked, OUTPUT / f"{name}.diff.png")
    return f"{name}: {share:.2%} of the pixels differ (tolerance {TOLERANCE:.2%})"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", list(SIZES))
def test_main_pages_look_as_before(page, serve, request, width, scheme):
    on_linux = sys.platform.startswith("linux")
    base = serve(width, scheme)
    failures = []
    for page_name, show in PAGES.items():
        show(page, base)
        name = f"{page_name}-{scheme}-{width}"
        image, settled = _screenshot(page, width, _masks(page, page_name))
        if on_linux:
            if failure := _check(request, name, image):
                failures.append(failure + ("" if settled else " (page never settled)"))
        else:
            _save(image, OUTPUT / f"{name}.png")
    if not on_linux:
        pytest.skip(f"The baselines are Linux screenshots; saved this platform's to {OUTPUT}.")
    assert not failures, "Pages changed:\n" + "\n".join(failures)
