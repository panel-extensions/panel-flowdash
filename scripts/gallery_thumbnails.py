"""Take the thumbnails of the examples gallery by serving each example and screenshotting it.

Run it in an environment with Playwright and Chromium::

    pixi run -e test-ui docs-thumbnails [EXAMPLE ...]

For each project in ``examples/`` it starts ``flowdash serve`` against a
throwaway database, opens the view named in :data:`EXAMPLES`, waits for the
text that shows it has rendered and writes a small WebP to
``docs/assets/images/gallery/<example>.webp``. Examples that ship no
dashboards get the one in their entry, imported into the throwaway database
first, so the thumbnail shows their components wired together.
``complex_dataflow`` also needs ``pyarrow`` and the network to read its data;
when no examples are named, those whose modules are missing are skipped.

``tests/test_docs_gallery.py`` fails when an example has no entry here, no
thumbnail or no gallery page.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"
OUTPUT = ROOT / "docs" / "assets" / "images" / "gallery"

VIEWPORT = {"width": 1280, "height": 800}
THUMBNAIL_WIDTH = 640
# Small enough that the gallery stays well under 500 KB in the repo.
WEBP_QUALITY = 70

SIMPLE_DATAFLOW = """
flowdash: 1
title: Category Picker
nodes:
  selector: {component: Components/selector}
  display: {component: Components/display}
  counter: {component: Components/counter}
edges:
  - {from: selector.category, to: display.category}
"""

COMPLEX_DATAFLOW = """
flowdash: 1
title: Turbines by State
nodes:
  data_source: {component: Components/data_source}
  state_filter: {component: Components/state_filter}
  table_view: {component: Components/table_view}
  capacity_plot: {component: Components/capacity_plot}
  scatter_map: {component: Components/scatter_map}
edges:
  - {from: data_source.dataset, to: state_filter.dataset}
  - {from: state_filter.filtered, to: table_view.filtered}
  - {from: state_filter.filtered, to: capacity_plot.filtered}
  - {from: state_filter.filtered, to: scatter_map.filtered}
settings: {controls_position: left}
layout:
  tiles:
    - {node: scatter_map, width: 50, height: 330}
    - {node: capacity_plot, width: 50, height: 330}
    - {node: table_view, width: 100, height: 300}
"""


@dataclass(frozen=True)
class Shot:
    """How to take one example's thumbnail."""

    #: Path of the view to screenshot, relative to the server root.
    path: str
    #: Text that is visible once the view has rendered.
    ready: str
    #: Dashboard YAML imported as ``gallery`` before serving, for examples without dashboards.
    dashboard: str | None = None
    #: Environment variables naming the example's own database, pointed at the throwaway one.
    db_env: tuple[str, ...] = ()
    #: Seconds to wait after ``ready`` shows, for charts and maps to draw.
    settle: float = 3.0
    #: Modules the example needs beyond FlowDash's own dependencies.
    requires: tuple[str, ...] = ()
    #: Environment variables the example needs set, such as a host-provided bundle.
    requires_env: tuple[str, ...] = ()


EXAMPLES: dict[str, Shot] = {
    "basic": Shot(path="/Pages/about", ready="About This App", settle=1.0),
    "simple_dataflow": Shot(
        path="/asset/gallery", ready="Selected: Electronics", dashboard=SIMPLE_DATAFLOW, settle=1.0
    ),
    "complex_dataflow": Shot(
        path="/asset/gallery",
        ready="Capacity by Year",
        dashboard=COMPLEX_DATAFLOW,
        settle=6.0,
        requires=("pyarrow",),
    ),
    "climate": Shot(
        path="/asset/city-climate",
        ready="Warming per decade",
        db_env=("CLIMATE_DB",),
        requires=("pyarrow",),
    ),
    "ship_traffic": Shot(
        path="/asset/us-waters",
        ready="Positions by vessel type",
        db_env=("SHIP_TRAFFIC_DB",),
        settle=6.0,
        requires=("duckdb", "datashader_rs", "panel_deckgl"),
        # Without it the map tile shows the missing-bundle error instead of the map.
        requires_env=("FLOWDASH_DATASHADER_BUNDLE",),
    ),
    "energy_transition": Shot(
        path="/asset/energy-overview",
        ready="Electricity mix of the selected countries",
        db_env=("ENERGY_DB",),
    ),
    "wind_energy": Shot(
        path="/asset/wind-overview", ready="Largest projects", db_env=("WIND_ENERGY_DB",)
    ),
}


def example_dirs() -> list[str]:
    """Return the names of the example projects, one per directory of ``examples/``."""
    return sorted(
        p.name for p in EXAMPLES_DIR.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
    )


def missing_requirements(names: list[str]) -> dict[str, list[str]]:
    """Return the modules each of the examples *names* cannot import and variables left unset."""
    missing = {
        name: [m for m in EXAMPLES[name].requires if importlib.util.find_spec(m) is None]
        + [v for v in EXAMPLES[name].requires_env if not os.environ.get(v)]
        for name in names
    }
    return {name: modules for name, modules in missing.items() if modules}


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


def _seed(db_path: Path, yaml_text: str) -> None:
    from panel_flowdash import AssetModel, AssetStore, resolve_identity
    from panel_flowdash.agent import dashboard_from_yaml

    store = AssetStore(db_path)
    data = dashboard_from_yaml(yaml_text)
    owner = resolve_identity().user
    store.save_asset(AssetModel.from_dict({**data, "asset_id": "gallery", "user_id": owner}))
    store.close()


def _to_webp(png: bytes, target: Path) -> None:
    from PIL import Image

    image = Image.open(io.BytesIO(png)).convert("RGB")
    height = round(image.height * THUMBNAIL_WIDTH / image.width)
    image = image.resize((THUMBNAIL_WIDTH, height), Image.Resampling.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, "WEBP", quality=WEBP_QUALITY, method=6)


def take(name: str, shot: Shot, browser, output: Path = OUTPUT) -> Path:
    """Serve the example *name*, screenshot the view *shot* names and return the thumbnail path."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "assets.db"
        log_path = Path(tmp) / "serve.log"
        if shot.dashboard:
            _seed(db_path, shot.dashboard)
        env = {**os.environ, **{var: str(db_path) for var in shot.db_env}}
        port = _free_port()
        command = [
            sys.executable, "-c", "from panel_flowdash.command import main; main()",
            "serve", str(EXAMPLES_DIR / name), "--port", str(port),
        ]  # fmt: skip
        if not shot.db_env:
            # Projects that define their own store refuse --db-path; they read db_env instead.
            command += ["--db-path", str(db_path)]
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait_for_server(f"http://localhost:{port}/", proc)
            page = browser.new_page(viewport=VIEWPORT)
            try:
                page.goto(f"http://localhost:{port}{shot.path}")
                try:
                    page.get_by_text(shot.ready).filter(visible=True).first.wait_for(
                        timeout=90_000
                    )
                except Exception:
                    failed = Path(tempfile.gettempdir()) / f"gallery-{name}-failed.png"
                    page.screenshot(path=failed)
                    raise RuntimeError(f"{shot.ready!r} never showed; see {failed}") from None
                page.wait_for_timeout(shot.settle * 1000)
                target = output / f"{name}.webp"
                _to_webp(page.screenshot(), target)
            finally:
                page.close()
        except Exception:
            tail = log_path.read_text(encoding="utf-8").splitlines()[-30:]
            sys.stderr.write("\n".join([f"flowdash serve {name} log:", *tail, ""]))
            raise
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return target


def main(argv: list[str] | None = None) -> None:
    """Take the thumbnails of the examples named in *argv*, or of all of them."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("examples", nargs="*", help="Examples to take, all by default.")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    names = args.examples or list(EXAMPLES)
    unknown = sorted(set(names) - set(EXAMPLES))
    if unknown:
        parser.error(f"no gallery entry for {', '.join(unknown)}; add one to EXAMPLES")

    missing = missing_requirements(names)
    if missing and args.examples:
        parser.error("; ".join(f"{name} needs {', '.join(m)}" for name, m in missing.items()))
    for name, modules in missing.items():
        sys.stderr.write(f"skipping {name}: needs {', '.join(modules)}\n")
    names = [name for name in names if name not in missing]
    if not names:
        return

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for name in names:
                target = take(name, EXAMPLES[name], browser, args.output)
                size = target.stat().st_size / 1024
                shown = target.relative_to(ROOT) if target.is_relative_to(ROOT) else target
                sys.stdout.write(f"{shown}: {size:.0f} KB\n")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
