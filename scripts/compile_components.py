"""Compile fd's MaterialUIComponents into bundles that hold none of React or Material UI.

Each bundle imports React and Material UI through the import map from the
panel-material-ui bundle the rest of the page loads, so it is a few
kilobytes and follows the page's theme. Until ``panel compile`` honors
``_esm_externals``, this runs esbuild directly. The camera, a plain
JSComponent, is compiled by ``panel compile`` with the library on its import
map installed from npm.

The bundles are not checked in: the build hook in ``hatch_build.py`` runs
this for every wheel, sdist and editable install, and only recompiles the
bundles whose source changed. It renders each component from a stand-in
class rather than the real one, and loads the camera's module on its own, so
a build needs panel-material-ui, esbuild and npm but none of fd's other
dependencies. Needs ``esbuild`` (or ``npx``) and ``npm`` on the PATH and a
panel-material-ui whose MaterialUIComponent has ``_esm_externals``.

    python scripts/compile_components.py          # the bundles whose source changed
    python scripts/compile_components.py --force  # every bundle
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types

PACKAGE = pathlib.Path(__file__).resolve().parents[1] / "src" / "panel_flowdash"

#: Each compiled component's class name and its source, relative to the package.
#: The bundle sits next to the source as ``<name>.bundle.js``.
COMPONENTS = {
    "AddToPicker": "ui/add_to_picker.jsx",
    "AnswerCard": "ui/answer_card.jsx",
    "AssetBrowser": "ui/asset_browser.jsx",
    "GalleryBrowser": "ui/gallery_browser.jsx",
    "InputRows": "ui/input_rows.jsx",
    "IssueList": "ui/issue_list.jsx",
    "StepList": "ui/step_list.jsx",
    "Tile": "ui/tile.jsx",
    "DashboardCamera": "agent/camera.js",
}

#: The bundles not named ``<name>.bundle.js``. The camera's name keeps Panel
#: from loading it by itself on a Panel where it is not used.
BUNDLES = {"DashboardCamera": "agent/camera.bundle.js"}

#: The plain JSComponents, compiled by ``panel compile`` from the real class,
#: and their modules, which import nothing of panel_flowdash.
JS_COMPONENTS = {"DashboardCamera": "agent/camera.py"}


def source_path(name: str) -> pathlib.Path:
    """Return the path of the source *name* is compiled from."""
    return PACKAGE / COMPONENTS[name]


def bundle_path(name: str) -> pathlib.Path:
    """Return the path of *name*'s bundle."""
    if name in BUNDLES:
        return PACKAGE / BUNDLES[name]
    return source_path(name).parent / f"{name}.bundle.js"


def source_hash(path: pathlib.Path) -> str:
    """Return the hash of a component's source file, which its bundle records.

    Line endings are normalized first, so a checkout that converts them (git on
    Windows with ``core.autocrlf``) hashes the same as the source in git.
    """
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def header(name: str) -> str:
    """Return the first line of *name*'s bundle when it is current."""
    return f"// source {source_hash(source_path(name))}"


def stale() -> list[str]:
    """Return the components whose bundle is missing or was compiled from another source."""
    names = []
    for name in COMPONENTS:
        bundle = bundle_path(name)
        if not bundle.is_file():
            names.append(name)
            continue
        with bundle.open(encoding="utf-8") as f:
            if f.readline().rstrip("\n") != header(name):
                names.append(name)
    return names


def stand_in(name: str):
    """Return a MaterialUIComponent that renders *name*'s source as the real class does.

    fd's compiled components only add parameters and Python behavior to
    MaterialUIComponent, none of which reaches the rendered source, so this
    class compiles to the same bundle without importing panel_flowdash and
    all of its dependencies.
    """
    from panel_material_ui.base import MaterialUIComponent

    source = source_path(name)
    module = types.ModuleType(f"_panel_flowdash_build.{name}")
    module.__file__ = str(source.with_suffix(".py"))
    sys.modules[module.__name__] = module
    return type(name, (MaterialUIComponent,), {"__module__": module.__name__, "_esm": source.name})


def load_class(name: str):
    """Return the JSComponent *name*, from its module loaded on its own."""
    path = PACKAGE / JS_COMPONENTS[name]
    spec = importlib.util.spec_from_file_location(f"_panel_flowdash_build.{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return getattr(module, name)


def esbuild() -> list[str]:
    """Return the command that runs esbuild."""
    if shutil.which("esbuild"):
        return ["esbuild"]
    if npx := shutil.which("npx"):
        return [npx, "--yes", "esbuild"]
    sys.exit(
        "Compiling panel-flowdash's components needs esbuild or npx on the PATH. "
        "Install esbuild, or set PANEL_FLOWDASH_SKIP_COMPILE=1 when the bundles are already there."
    )


def compile_js_component(name: str) -> pathlib.Path:
    """Compile the JSComponent *name* with the libraries on its import map."""
    from panel.io.compile import compile_components

    if shutil.which("npm") is None:
        sys.exit(f"Compiling {name} needs npm on the PATH.")
    out = bundle_path(name)
    ret = compile_components([load_class(name)], outfile=out, minify=True)
    if sys.platform != "win32":
        # npm can leave the stdout it shares non-blocking, and a later write then fails.
        import fcntl

        with contextlib.suppress(OSError, ValueError):
            flags = fcntl.fcntl(sys.stdout, fcntl.F_GETFL)
            fcntl.fcntl(sys.stdout, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
    if ret != 0:
        sys.exit(f"Could not compile {name}")
    out.write_text(f"{header(name)}\n{out.read_text(encoding='utf-8')}", encoding="utf-8")
    return out


def compile_component(name: str) -> pathlib.Path:
    """Compile *name* next to its source and return the bundle's path."""
    from panel.io.compile import generate_index

    if name in JS_COMPONENTS:
        return compile_js_component(name)

    cls = stand_in(name)
    externals = [
        f"--external:{e}*" if e.endswith("/") else f"--external:{e}" for e in cls._esm_externals
    ]
    command = esbuild()
    with tempfile.TemporaryDirectory() as tmp:
        build = pathlib.Path(tmp)
        (build / f"{name}.jsx").write_text(cls._render_esm("compiling"), encoding="utf-8")
        index = generate_index(f'import {name} from "./{name}"\n', [name], cls._exports__)
        (build / "index.js").write_text(index, encoding="utf-8")
        subprocess.run(
            [
                *command,
                "index.js",
                "--bundle",
                "--format=esm",
                "--minify",
                "--loader:.js=jsx",
                f"--outfile={name}.bundle.js",
                *externals,
            ],
            cwd=build,
            check=True,
        )
        bundle = (build / f"{name}.bundle.js").read_text(encoding="utf-8")
    out = bundle_path(name)
    out.write_text(f"{header(name)}\n{bundle}", encoding="utf-8")
    return out


def main(force: bool = False) -> list[pathlib.Path]:
    """Compile the components whose bundle is stale, or all of them with *force*."""
    outs = []
    for name in COMPONENTS if force else stale():
        out = compile_component(name)
        sys.stdout.write(f"{out}: {out.stat().st_size:,} bytes\n")
        outs.append(out)
    return outs


if __name__ == "__main__":
    main(force="--force" in sys.argv[1:])
