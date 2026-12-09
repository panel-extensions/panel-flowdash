"""Compile fd's MaterialUIComponents into bundles that hold none of React or Material UI.

Each MaterialUIComponent's bundle imports React and Material UI through the import map from the
panel-material-ui bundle the rest of the page loads, so it is a few
kilobytes and follows the page's theme. Until ``panel compile`` honors
``_esm_externals``, this runs esbuild directly. The plain JSComponents in
:data:`JS_COMPONENTS` are compiled by ``panel compile``, with the libraries on
their import map installed from npm. Needs ``esbuild`` and ``npm`` on the PATH
and a panel-material-ui whose MaterialUIComponent has ``_esm_externals``.

    python scripts/compile_components.py
"""

from __future__ import annotations

import hashlib
import pathlib
import shutil
import subprocess
import sys
import tempfile

from panel.io.compile import compile_components, generate_index

from panel_flowdash.agent.camera import DashboardCamera
from panel_flowdash.ui.add_to_menu import AddToPicker
from panel_flowdash.ui.answer_card import AnswerCard
from panel_flowdash.ui.asset_browser import AssetBrowser
from panel_flowdash.ui.gallery import GalleryBrowser
from panel_flowdash.ui.input_rows import InputRows, IssueList
from panel_flowdash.ui.step_list import StepList
from panel_flowdash.ui.tile import Tile

COMPONENTS = [
    AddToPicker,
    AnswerCard,
    AssetBrowser,
    GalleryBrowser,
    InputRows,
    IssueList,
    StepList,
    Tile,
]

#: Plain JSComponents, whose bundles hold their libraries.
JS_COMPONENTS = [DashboardCamera]


def source_hash(cls) -> str:
    """Return the hash of a component's source file, which its bundle records.

    Line endings are normalized first, so a checkout that converts them (git on
    Windows with ``core.autocrlf``) hashes the same as the committed source.
    """
    path = pathlib.Path(sys.modules[cls.__module__].__file__).parent / cls._esm
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def compile_component(cls) -> pathlib.Path:
    """Compile *cls* next to its module and return the bundle's path."""
    name = cls.__name__
    externals = [
        f"--external:{e}*" if e.endswith("/") else f"--external:{e}" for e in cls._esm_externals
    ]
    with tempfile.TemporaryDirectory() as tmp:
        build = pathlib.Path(tmp)
        (build / f"{name}.jsx").write_text(cls._render_esm("compiling"), encoding="utf-8")
        index = generate_index(f'import {name} from "./{name}"\n', [name], cls._exports__)
        (build / "index.js").write_text(index, encoding="utf-8")
        subprocess.run(
            [
                "esbuild",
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
    out = pathlib.Path(cls._bundle)
    out.write_text(f"// source {source_hash(cls)}\n{bundle}", encoding="utf-8")
    return out


def compile_js_component(cls) -> pathlib.Path:
    """Compile the JSComponent *cls*, with its import map's libraries, and return the bundle's path."""
    out = pathlib.Path(cls._bundle)
    if compile_components([cls], outfile=out, minify=True) != 0:
        sys.exit(f"Could not compile {cls.__name__}")
    out.write_text(
        f"// source {source_hash(cls)}\n{out.read_text(encoding='utf-8')}", encoding="utf-8"
    )
    return out


def main():
    """Compile every component in :data:`COMPONENTS` and :data:`JS_COMPONENTS`."""
    for tool in ("esbuild", "npm"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} is not on the PATH")
    for cls in COMPONENTS:
        out = compile_component(cls)
        sys.stdout.write(f"{out}: {out.stat().st_size:,} bytes\n")
    for cls in JS_COMPONENTS:
        out = compile_js_component(cls)
        sys.stdout.write(f"{out}: {out.stat().st_size:,} bytes\n")


if __name__ == "__main__":
    main()
