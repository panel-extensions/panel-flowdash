"""Take the screenshots of the README and the docs landing page from the Energy Transition example.

Run it in an environment with Playwright and Chromium::

    pixi run -e test-ui docs-landing [SHOT ...] [--no-ask]

It copies ``examples/energy_transition`` to a temporary directory and serves
the copy with ``flowdash serve``. The admin shot is taken from a second
server behind basic auth (users ``admin`` and ``analyst``, with ``admin`` made
an administrator) so it shows a neutral, signed-in account instead of the
local one. Each shot is written as a light and a dark WebP to
``docs/assets/images/landing/``. The browser runs at
:data:`VIEWPORT` with a device pixel ratio of 2, and :data:`CROPS` gives each
shot's crop in CSS pixels, so a changed layout is the only reason to edit
them.

The ``ask`` and ``assistant`` shots send a real request to the example's
model and need ``OPENROUTER_API_KEY``; without it, or with ``--no-ask``, they
are skipped and the existing images stay as they are. ``assistant`` also
writes the ``trace`` images: "How was this made?" on the tile it added.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "energy_transition"
OUTPUT = ROOT / "docs" / "assets" / "images" / "landing"

VIEWPORT = {"width": 1280, "height": 800}
SCALE = 2
WEBP_QUALITY = 80
USER, PASSWORD = "admin", "demo"
READY = "Electricity mix of the selected countries"
ASK_ATTEMPTS = 4
#: Columns the question asks to leave out; a turn can add a second table with them.
EXTRA_COLUMNS = re.compile(r"^(iso_code|Iso code|Continent)$")
METRIC_HEADER = re.compile(r"CO[2₂] per (person|capita)|co2_per_capita", re.IGNORECASE)
REQUEST = "Add a line chart of the world's total CO2 emissions per year since 2000, with the years as the x axis labels."
#: The usage line under the assistant's answer, shown once the run has finished.
USAGE = re.compile(r"^\d+ requests? · ")
QUESTION = (
    "Which five countries had the highest CO2 per person in 2023? "
    "Show only country and CO2 per person."
)

#: Left, top, right, bottom of each shot in CSS pixels; ``None`` keeps the whole viewport.
CROPS: dict[str, tuple[int, int, int, int] | None] = {
    "hero": None,
    "build": None,
    "report": (0, 0, 1280, 590),
    "ask": (80, 60, 1280, 800),
    "assistant": None,
    "trace": None,
    "admin": (0, 0, 1280, 745),
}
#: The shots that ask the example's model, and the one taken along with ``assistant``.
LIVE = ("ask", "assistant")
SHOTS = [name for name in CROPS if name != "trace"]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_server(url: str, proc: subprocess.Popen, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"flowdash serve exited with {proc.returncode}")
        try:
            urllib.request.urlopen(url, timeout=5)
            return
        except OSError:
            time.sleep(0.5)
    raise TimeoutError(f"{url} did not answer in {timeout:.0f} s")


def _project(tmp: Path) -> Path:
    """Copy the example to *tmp* with ``admin`` as its administrator."""
    project = tmp / "energy_transition"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__"))
    config = project / "flowdash.yaml"
    text = config.read_text(encoding="utf-8")
    assert text.startswith("general:\n")
    config.write_text(
        text.replace("general:\n", f"general:\n  admins: [auth:{USER}]\n", 1), encoding="utf-8"
    )
    (tmp / "users.json").write_text(
        f'{{"{USER}": "{PASSWORD}", "analyst": "{PASSWORD}"}}', encoding="utf-8"
    )
    return project


def _save(png: bytes, name: str, theme: str, crop) -> Path:
    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    if crop:
        image = image.crop(tuple(v * SCALE for v in crop))
    target = OUTPUT / f"{name}-{theme}.webp"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    image.save(target, "WEBP", quality=WEBP_QUALITY, method=6)
    return target


def _both_themes(page, name: str) -> list[Path]:
    """Screenshot the page as it is, then toggle the theme and screenshot again."""
    written = []
    themes = ("light", "dark")
    for index, theme in enumerate(themes):
        page.mouse.move(1, 1)
        page.wait_for_timeout(2500)
        written.append(_save(page.screenshot(), name, theme, CROPS[name]))
        if index == 0:
            page.get_by_role("button", name="Toggle theme").first.click()
    page.get_by_role("button", name="Toggle theme").first.click()
    page.wait_for_timeout(1500)
    return written


def _open_overview(page, base: str) -> None:
    page.goto(f"{base}/asset/energy-overview")
    page.get_by_text(READY).filter(visible=True).first.wait_for(timeout=90_000)
    page.wait_for_timeout(3000)


def _hero(page, base):
    _open_overview(page, base)
    return _both_themes(page, "hero")


def _report(page, base):
    _open_overview(page, base)
    page.get_by_role("button", name="More actions").first.click()
    page.get_by_role("menuitem", name="Create report from this dashboard").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Create report").click()
    # A new report opens in edit mode; Done leaves the read view.
    done = page.get_by_role("button", name="Done", exact=True).first
    done.wait_for(timeout=60_000)
    done.click()
    page.get_by_text("Made from the dashboard").first.wait_for(timeout=60_000)
    page.wait_for_timeout(3000)
    return _both_themes(page, "report")


def _build(page, base):
    _open_overview(page, base)
    page.get_by_role("button", name="Edit").first.click()
    page.wait_for_timeout(4000)
    page.get_by_role("button", name="Dataflow").first.click()
    page.wait_for_timeout(3000)
    page.locator('.react-flow__node[data-id="map"]').click()
    page.wait_for_timeout(2000)
    for _ in range(2):
        page.locator(".react-flow__controls-zoomin").click()
        page.wait_for_timeout(700)
    page.wait_for_timeout(1000)
    return _both_themes(page, "build")


def _ask_once(page, base):
    """Ask the question and return the answer card it added that is the five-row table, if any.

    The dock keeps the local user's chat between attempts, so only the cards this
    attempt added count; an earlier attempt's table would otherwise pass for it.
    """
    _open_overview(page, base)
    page.get_by_role("button", name="Ask").first.click()
    page.wait_for_timeout(3000)
    cards = page.locator(".answer-card").filter(visible=True)
    before = cards.count()
    box = page.locator("textarea").first
    box.wait_for(state="attached", timeout=60_000)
    box.scroll_into_view_if_needed()
    box.fill(QUESTION)
    box.press("Enter")
    deadline = time.monotonic() + 240
    while cards.count() <= before:
        if time.monotonic() > deadline:
            raise TimeoutError(f"no answer to {QUESTION!r} in 240 s")
        page.wait_for_timeout(1000)
    cards.last.get_by_text("Add to this dashboard").first.wait_for(timeout=240_000)
    page.wait_for_timeout(8000)
    for index in range(before, cards.count()):
        card = cards.nth(index)
        if (
            card.get_by_text("5 rows", exact=True).filter(visible=True).count()
            and card.get_by_text(METRIC_HEADER).filter(visible=True).count()
            and not card.get_by_text(EXTRA_COLUMNS).filter(visible=True).count()
        ):
            return card
    return None


def _ask(page, base):
    # The model's answer varies from run to run; only a matching one is worth keeping.
    for _ in range(ASK_ATTEMPTS):
        card = _ask_once(page, base)
        if card is not None:
            break
    else:
        raise RuntimeError(f"no attempt answered {QUESTION!r} with a five-row table")
    # The turn can add a card after the table (the model step it ran); end the shot on the table.
    card.evaluate("element => element.scrollIntoView({block: 'end'})")
    page.mouse.move(300, 400)
    page.wait_for_timeout(1000)
    # The floating scroll-to-bottom button would cover the answer's footer.
    page.get_by_role("button", name=re.compile("scroll", re.IGNORECASE)).evaluate_all(
        "elements => elements.forEach(element => { element.style.visibility = 'hidden' })"
    )
    return _both_themes(page, "ask")


def _assistant(page, base):
    """Ask the assistant to add a chart, then open "How was this made?" on the tile it added."""
    page.context.clear_cookies()
    _open_overview(page, base)
    page.get_by_role("button", name="Edit", exact=True).first.click()
    page.get_by_role("button", name="Done", exact=True).first.wait_for(timeout=60_000)
    page.get_by_role("button", name="Ask about this dashboard", exact=True).filter(
        visible=True
    ).first.click()
    chat = page.get_by_placeholder(re.compile("^Ask the agent"))
    chat.wait_for(timeout=60_000)
    chat.fill(REQUEST)
    chat.press("Enter")
    page.get_by_text(USAGE).filter(visible=True).first.wait_for(timeout=300_000)
    if page.get_by_text(re.compile(r"(updated|changed|widened) the source", re.I)).count():
        raise RuntimeError(
            "the assistant changed the shared source; the shot would show its side effects"
        )
    # The example opens edit mode with the dataflow beside the layout; the layout alone has room.
    page.get_by_role("button", name="Show the dataflow beside").filter(visible=True).first.click()
    page.wait_for_timeout(3000)
    # The tile the assistant added carries the highlight until the changes are saved.
    page.locator(".fd-agent-added").filter(visible=True).first.evaluate(
        "element => element.scrollIntoView({block: 'end'})"
    )
    page.wait_for_timeout(5000)
    written = _both_themes(page, "assistant")

    page.get_by_role("button", name="Ask about this dashboard", exact=True).filter(
        visible=True
    ).first.click()
    page.get_by_role("button", name="Done", exact=True).first.click()
    page.get_by_role("button", name="Save and leave").click()
    page.get_by_role("button", name="Edit", exact=True).first.wait_for(timeout=60_000)
    page.wait_for_timeout(3000)
    tiles = page.locator(".flowdash-tile").filter(visible=True)
    for index in reversed(range(tiles.count())):
        tile = tiles.nth(index)
        tile.scroll_into_view_if_needed()
        tile.hover()
        tile.get_by_role("button", name=re.compile("^More for")).click()
        made = page.get_by_role("menuitem", name="How was this made?")
        if made.count():
            made.click()
            break
        page.keyboard.press("Escape")
    else:
        raise RuntimeError("no tile offers How was this made?")
    page.locator(".flowdash-inspect-sheet .sv-question").wait_for(timeout=30_000)
    page.wait_for_timeout(3000)
    return [*written, *_both_themes(page, "trace")]


def _admin(page, base):
    page.goto(f"{base}/admin")
    page.get_by_text("Administrators").first.wait_for(timeout=60_000)
    page.wait_for_timeout(2000)
    return _both_themes(page, "admin")


TAKE = {
    "hero": _hero,
    "report": _report,
    "build": _build,
    "ask": _ask,
    "assistant": _assistant,
    "admin": _admin,
}


def _serve(project: Path, tmp: Path, name: str, signed_in: bool):
    """Start ``flowdash serve`` on the project and return ``(process, base URL, log path)``."""
    port = _free_port()
    env = {**os.environ, "ENERGY_DB": str(tmp / f"{name}.db")}
    command = [
        sys.executable, "-c", "from panel_flowdash.command import main; main()",
        "serve", str(project), "--port", str(port),
    ]  # fmt: skip
    if signed_in:
        command += ["--basic-auth", str(tmp / "users.json")]
    log_path = tmp / f"{name}.log"
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://localhost:{port}"
    try:
        _wait_for_server(f"{base}/login" if signed_in else base, proc)
    except Exception:
        proc.terminate()
        raise
    return proc, base, log_path


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _take(browser, base: str, names: list[str], signed_in: bool) -> None:
    context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE)
    page = context.new_page()
    if signed_in:
        page.goto(f"{base}/login")
        page.fill("#username", USER)
        page.fill("#password", PASSWORD)
        page.press("#password", "Enter")
        page.wait_for_url(lambda url: "/login" not in url, timeout=30_000)
    for name in names:
        try:
            targets = TAKE[name](page, base)
        except Exception:
            failed = Path(tempfile.gettempdir()) / f"landing-{name}-failed.png"
            page.screenshot(path=failed)
            sys.stderr.write(f"{name} failed; see {failed}\n")
            raise
        for target in targets:
            size = target.stat().st_size / 1024
            sys.stdout.write(f"{target.relative_to(ROOT)}: {size:.0f} KB\n")
    context.close()


def main(argv: list[str] | None = None) -> None:
    """Take the shots named in *argv*, or all of them."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("shots", nargs="*", help=f"Shots to take, one of {', '.join(SHOTS)}.")
    parser.add_argument("--no-ask", action="store_true", help="Skip the shots that need a model.")
    args = parser.parse_args(argv)
    names = args.shots or SHOTS
    unknown = sorted(set(names) - set(SHOTS))
    if unknown:
        parser.error(f"unknown shots: {', '.join(unknown)}")
    live = [name for name in names if name in LIVE]
    if live and (
        args.no_ask
        or not os.environ.get("OPENROUTER_API_KEY")
        or importlib.util.find_spec("openai") is None
    ):
        skipped = ", ".join(live)
        sys.stderr.write(f"skipping {skipped}: needs OPENROUTER_API_KEY and the openai package\n")
        names = [name for name in names if name not in LIVE]
    # The report shot creates a report, which adds a chip to the dashboard's title in later shots.
    plain = sorted((name for name in names if name != "admin"), key=lambda name: name == "report")
    admin = [name for name in names if name == "admin"]

    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp_name, sync_playwright() as playwright:
        tmp = Path(tmp_name)
        project = _project(tmp)
        browser = playwright.chromium.launch()
        try:
            for group, signed_in in ((plain, False), (admin, True)):
                if not group:
                    continue
                label = "signed-in" if signed_in else "plain"
                proc, base, log_path = _serve(project, tmp, label, signed_in)
                try:
                    _take(browser, base, group, signed_in)
                except Exception:
                    tail = log_path.read_text(encoding="utf-8").splitlines()[-30:]
                    sys.stderr.write("\n".join(["flowdash serve log:", *tail, ""]))
                    raise
                finally:
                    _stop(proc)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
