"""Build the component bundles, stylesheets and content hashes in ``dist``.

Each MaterialUIComponent bundle imports React and Material UI through the
import map from the panel-material-ui bundle the rest of the page loads, so
it is a few kilobytes and follows the page's theme. This runs esbuild
directly for those bundles, the JSComponent groups in js.json and the Bokeh
callbacks. Panel compiles the camera separately with its dependency installed
from npm.

The bundles are not checked in: the build hook in ``hatch_build.py`` runs
this for every wheel, sdist and editable install, and only recompiles the
bundles whose source changed. It renders each MaterialUIComponent from a
stand-in class rather than the real one, and loads the camera's module on
its own, so a build needs panel-material-ui, esbuild and npm but none of
fd's other dependencies. Needs ``esbuild`` and ``npm`` on the PATH
(MaterialUIComponents alone can fall back to ``npx``, which runs the pinned
``ESBUILD_VERSION``; ``DashboardCamera`` needs ``esbuild`` directly) and a
panel-material-ui whose MaterialUIComponent has ``_esm_externals``.

    python scripts/compile_components.py          # the bundles whose source changed
    python scripts/compile_components.py --force  # every bundle
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types
from collections.abc import Iterator

PACKAGE = pathlib.Path(__file__).resolve().parents[1] / "src" / "panel_flowdash"

#: The package's ``dist`` directory, which Panel serves as the ``panel-flowdash``
#: extension; ``panel_flowdash.ui.compiled.DIST_PATH`` names the same directory.
DIST = "dist"

#: The esbuild npx runs when esbuild is not on the PATH; pixi.toml pins the same version.
ESBUILD_VERSION = "0.28.1"
ESBUILD_OPTIONS = ("--bundle", "--format=esm", "--minify", "--loader:.js=jsx")
PANEL_OPTIONS = {"minify": True}

# Shared with AssetSheet so a release wheel needs no compiler at runtime.
CSS = json.loads((PACKAGE / "css.json").read_bytes())
STYLESHEETS = {f"{name}.css": sources for name, sources in CSS["bundles"].items()}
CSS_OPTIONS = ("--loader=css", "--minify")

# Consume comments, quoted values and escapes whole so their braces and
# selector-like text never participate in scoping.
_CSS_TOKENS = re.compile(
    r"""/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\\.|[{}]|@keyframes\b|(?<!&):host\b""",
    re.DOTALL | re.IGNORECASE,
)


def _keyframes_end(stem: str, tokens: Iterator[re.Match[str]]) -> int:
    depth = 0
    for token in tokens:
        if token[0] == "{":
            depth += 1
        elif token[0] == "}":
            depth -= 1
            if depth == 0:
                return token.end()
    raise ValueError(f"Unclosed @keyframes in {stem}.css")


def _scope_css(stem: str, css: str) -> str:
    frames, rules = [], []
    start = 0
    tokens = _CSS_TOKENS.finditer(css)
    for token in tokens:
        value = token[0].lower()
        if value == ":host":
            # Match the host itself rather than a descendant.
            rules.extend((css[start : token.start()], "&"))
            start = token.start()
        elif value == "@keyframes":
            rules.append(css[start : token.start()])
            start = _keyframes_end(stem, tokens)
            frames.append(css[token.start() : start])
    rules.append(css[start:])
    return "\n".join([*frames, f":where(:host(.fd-css-{stem})) {{\n{''.join(rules)}\n}}"])


def css_source(name: str) -> str:
    """Scope each sheet to its own host without increasing selector specificity."""
    sources = STYLESHEETS[name]
    parts = []
    for stem in sources:
        css = (PACKAGE / "css" / f"{stem}.css").read_text(encoding="utf-8")
        if len(sources) > 1 and stem not in CSS["unscoped"]:
            css = _scope_css(stem, css)
        parts.append(css)
    return "\n".join(parts)


def _css_header(source: str) -> str:
    digest = hashlib.sha256(source.encode())
    digest.update(json.dumps([ESBUILD_VERSION, *CSS_OPTIONS]).encode())
    return f"/* source {digest.hexdigest()[:16]} */"


#: Each compiled component's class name and its source, relative to the package.

COMPONENTS = {
    "AddToPicker": "ui/add_to_picker.jsx",
    "AssetBrowser": "ui/asset_browser.jsx",
    "GalleryBrowser": "ui/gallery_browser.jsx",
    "IconActions": "ui/icon_actions.jsx",
    "InputRows": "ui/input_rows.jsx",
    "IssueList": "ui/issue_list.jsx",
    "ListGroup": "ui/list_group.jsx",
    "ListRow": "ui/list_row.jsx",
    "MetaLine": "ui/meta_line.jsx",
    "PanelHeader": "ui/panel_header.jsx",
    "Tile": "ui/tile.jsx",
    "DashboardCamera": "agent/camera.js",
}

MUI_BUNDLES = {
    "AppComponents": (
        "AddToPicker",
        "AssetBrowser",
        "GalleryBrowser",
        "IconActions",
        "InputRows",
        "IssueList",
        "ListGroup",
        "ListRow",
        "MetaLine",
        "PanelHeader",
    ),
    "Tile": ("Tile",),
}

#: The helper modules a compiled component imports as ``./<key>``, its ``_esm_shared``.
SHARED = {
    name: {"material_parts": "ui/material_parts.jsx"}
    for name in ("IconActions", "ListGroup", "ListRow", "MetaLine", "PanelHeader")
}

# The camera needs Panel's npm build. The other JSComponents have no
# external dependencies and share an entry point per feature.
SCRIPTS = json.loads((PACKAGE / "js.json").read_bytes())
CALLBACKS = {"Selection": "views/selection.js"}
SCRIPT_INPUTS = {name: tuple(group.values()) for name, group in SCRIPTS.items()}
for group in ("Code", "Editor", "Explore", "Report", "Shell"):
    SCRIPT_INPUTS[group] += ("ui/_dom.js",)
SCRIPT_INPUTS["Report"] += ("ui/report_blocks.js",)
SCRIPT_INPUTS.update({name: (source,) for name, source in CALLBACKS.items()})
JS_COMPONENTS = {"DashboardCamera": "agent/camera.py"}
BUNDLES = (*MUI_BUNDLES, *JS_COMPONENTS, *SCRIPT_INPUTS)


def source_path(name: str) -> pathlib.Path:
    """Return the path of the source *name* is compiled from."""
    return PACKAGE / COMPONENTS[name]


def bundle_path(name: str) -> pathlib.Path:
    """Return the path of *name*'s bundle."""
    return PACKAGE / DIST / f"{name}.bundle.js"


def externals() -> list[str]:
    """Return the modules a bundle imports from the panel-material-ui bundle."""
    from panel.ui.base import MaterialUIComponent

    return list(MaterialUIComponent._esm_externals)


def load_class(name: str):
    """Return the JSComponent *name*, from its module loaded on its own."""
    path = PACKAGE / JS_COMPONENTS[name]
    module = types.ModuleType(f"_panel_flowdash_build.{path.stem}")
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
    return getattr(module, name)


def shared_modules(cls) -> dict[str, str]:
    """Use the same helper sources for fingerprinting and staging in esbuild."""
    return {
        key: pathlib.Path(value).read_text(encoding="utf-8")
        if isinstance(value, os.PathLike)
        else value
        for key, value in cls._esm_shared.items()
    }


def jsx_source(cls) -> str:
    """Use the fonts already shipped in panel-material-ui.bundle.css, not esm.sh."""
    source = cls._render_esm("compiling")
    return "\n".join(
        line
        for line in source.splitlines()
        if not line.startswith(("import '@fontsource/roboto/", "import 'material-icons/iconfont/"))
    )


def script_index(name: str) -> str:
    """Export a Bokeh callback or a group of Panel components keyed by class name."""
    from panel.io.compile import generate_index

    if name in CALLBACKS:
        # Bokeh calls the default export directly, without Panel's class lookup.
        return f'export {{default}} from "./{CALLBACKS[name]}"\n'
    entries = SCRIPTS[name]
    imports = "".join(f'import * as {key} from "./{path}"\n' for key, path in entries.items())
    return generate_index(imports, list(entries), {})


def mui_sources(name: str) -> dict[str, str]:
    """Stage the same rendered modules and helpers that the fingerprint covers."""
    from panel.io.compile import generate_index

    entries = MUI_BUNDLES[name]
    imports = "".join(f'import {key} from "./{key}"\n' for key in entries)
    files = {"_mui.jsx": (PACKAGE / "ui/_mui.jsx").read_text(encoding="utf-8")}
    if "AddToPicker" in entries:
        files["_dom.js"] = (PACKAGE / "ui/_dom.js").read_text(encoding="utf-8")
    for key in entries:
        cls = stand_in(key)
        files[f"{key}.jsx"] = jsx_source(cls)
        files.update({f"{k}.js": code for k, code in shared_modules(cls).items()})
    files["index.js"] = generate_index(imports, list(entries), cls._exports__)
    return files


def header(name: str) -> str:
    """Fingerprint all inputs, including the shared modules staged for this entry."""
    if name in SCRIPT_INPUTS:
        source = script_index(name)
        paths = SCRIPT_INPUTS[name]
        settings = {
            "options": ESBUILD_OPTIONS,
            "modules": {path: (PACKAGE / path).read_text(encoding="utf-8") for path in paths},
        }
    elif name in MUI_BUNDLES:
        source = ""
        settings = {
            "options": ESBUILD_OPTIONS,
            "modules": mui_sources(name),
            "externals": externals(),
        }
    else:
        cls = load_class(name)
        settings = {
            "options": PANEL_OPTIONS,
            "exports": cls._exports__,
            "externals": cls._esm_externals,
            "importmap": cls._importmap,
            "shared": shared_modules(cls),
        }
        source = source_path(name).read_text(encoding="utf-8")
    settings["esbuild"] = ESBUILD_VERSION
    digest = hashlib.sha256(source.encode())
    digest.update(json.dumps(settings, sort_keys=True).encode())
    return f"// source {digest.hexdigest()[:16]}"


def assets() -> list[pathlib.Path]:
    """List required outputs independently of what exists on disk."""
    return [bundle_path(name) for name in BUNDLES] + [
        PACKAGE / DIST / "css" / name for name in STYLESHEETS
    ]


def manifest() -> str:
    """Hash the actual bytes served, including dependencies bundled by npm."""
    hashes = {}
    for path in assets():
        name = path.relative_to(PACKAGE / DIST).as_posix()
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return json.dumps(hashes, indent=2, sort_keys=True) + "\n"


def missing() -> list[str]:
    """Check prebuilt assets without importing the compiler dependencies."""
    missing = [path.name for path in assets() if not path.is_file()]
    index = PACKAGE / DIST / "manifest.json"
    if not index.is_file() or (not missing and index.read_text(encoding="utf-8") != manifest()):
        missing.append(index.name)
    return missing


def stale() -> list[str]:
    """List the bundles and sheets whose inputs changed or whose output is missing."""
    names = []
    for name in BUNDLES:
        bundle = bundle_path(name)
        if not bundle.is_file():
            names.append(name)
            continue
        with bundle.open(encoding="utf-8") as f:
            if f.readline().rstrip("\n") != header(name):
                names.append(name)
    tokens = PACKAGE / "css" / "tokens.css"
    if not tokens.is_file() or tokens.read_text(encoding="utf-8") != token_stylesheet():
        names.append("tokens.css")
    for name in STYLESHEETS:
        out = PACKAGE / DIST / "css" / name
        if name in names:
            continue
        if (
            not out.is_file()
            or out.read_bytes().split(b"\n", 1)[0] != _css_header(css_source(name)).encode()
        ):
            names.append(name)
    return names


def stand_in(name: str):
    """Return a MaterialUIComponent that renders *name*'s source as the real class does.

    fd's compiled components only add parameters and Python behavior to
    MaterialUIComponent, none of which reaches the rendered source, so this
    class compiles to the same bundle without importing panel_flowdash and
    all of its dependencies.
    """
    from panel.ui.base import MaterialUIComponent

    source = source_path(name)
    module = types.ModuleType(f"_panel_flowdash_build.{name}")
    # Panel resolves ``_esm`` against the module's directory, so only that matters.
    module.__file__ = str(source.parent / "__init__.py")
    sys.modules[module.__name__] = module
    shared = {key: PACKAGE / path for key, path in SHARED.get(name, {}).items()}
    attrs = {"__module__": module.__name__, "_esm": source.name, "_esm_shared": shared}
    return type(name, (MaterialUIComponent,), attrs)


def esbuild() -> list[str]:
    """Return the command that runs esbuild."""
    if shutil.which("esbuild"):
        return ["esbuild"]
    if npx := shutil.which("npx"):
        return [npx, "--yes", f"esbuild@{ESBUILD_VERSION}"]
    raise RuntimeError(
        "Compiling panel-flowdash's components needs esbuild or npx on the PATH. "
        "Install esbuild, or build from an sdist, which ships the bundles."
    )


def compile_js_component(name: str) -> pathlib.Path:
    """Compile the JSComponent *name* into ``dist`` with the libraries on its import map."""
    from panel.io.compile import compile_components

    if shutil.which("npm") is None:
        raise RuntimeError(
            f"Compiling {name} needs npm on the PATH. "
            "Install nodejs, or build from an sdist, which ships the bundles."
        )
    with tempfile.TemporaryDirectory() as tmp:
        built = pathlib.Path(tmp) / f"{name}.bundle.js"
        try:
            ret = compile_components([load_class(name)], outfile=built, **PANEL_OPTIONS)
        finally:
            if sys.platform != "win32":
                # npm can leave the stdout it shares non-blocking, and a later write then fails.
                import fcntl

                with contextlib.suppress(OSError, ValueError):
                    flags = fcntl.fcntl(sys.stdout, fcntl.F_GETFL)
                    fcntl.fcntl(sys.stdout, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
        if ret != 0 or not built.is_file():
            raise RuntimeError(f"Could not compile {name}")
        bundle = built.read_text(encoding="utf-8")
    out = bundle_path(name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{header(name)}\n{bundle}", encoding="utf-8", newline="\n")
    return out


def compile_component(name: str) -> pathlib.Path:
    """Compile *name* into ``dist`` and return the bundle's path."""
    if name in JS_COMPONENTS:
        return compile_js_component(name)
    if name in SCRIPT_INPUTS:
        result = subprocess.run(
            [*esbuild(), *ESBUILD_OPTIONS],
            input=script_index(name).encode(),
            cwd=PACKAGE,
            stdout=subprocess.PIPE,
            check=True,
        )
        out = bundle_path(name)
        out.parent.mkdir(parents=True, exist_ok=True)
        bundle = result.stdout.replace(b"\r\n", b"\n")
        out.write_bytes(f"{header(name)}\n".encode() + bundle)
        return out

    externals_args = [
        f"--external:{e}*" if e.endswith("/") else f"--external:{e}" for e in externals()
    ]
    command = esbuild()
    with tempfile.TemporaryDirectory() as tmp:
        build = pathlib.Path(tmp)
        for filename, code in mui_sources(name).items():
            (build / filename).write_text(code, encoding="utf-8")
        subprocess.run(
            [
                *command,
                "index.js",
                *ESBUILD_OPTIONS,
                f"--outfile={name}.bundle.js",
                *externals_args,
            ],
            cwd=build,
            check=True,
        )
        bundle = (build / f"{name}.bundle.js").read_text(encoding="utf-8")
    out = bundle_path(name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{header(name)}\n{bundle}", encoding="utf-8", newline="\n")
    return out


def token_stylesheet() -> str:
    """Render ``css/tokens.css`` from ``panel_flowdash.ui.tokens`` without importing the package."""
    path = PACKAGE / "ui" / "tokens.py"
    spec = importlib.util.spec_from_file_location("_panel_flowdash_tokens", path)
    module = importlib.util.module_from_spec(spec)
    # dataclass looks its module up in sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module.token_stylesheet()


def write_tokens() -> None:
    """Rewrite ``css/tokens.css`` when the tokens in ``ui/tokens.py`` have changed."""
    path = PACKAGE / "css" / "tokens.css"
    css = token_stylesheet()
    if not path.is_file() or path.read_text(encoding="utf-8") != css:
        path.write_text(css, encoding="utf-8", newline="\n")
        sys.stdout.write(f"{path}: regenerated from ui/tokens.py\n")


def main(force: bool = False) -> list[pathlib.Path]:
    """Build stale assets, or all entries with *force*, and refresh the manifest."""
    write_tokens()
    outs = []
    for name in [*BUNDLES, *STYLESHEETS] if force else stale():
        if name in STYLESHEETS:
            out = PACKAGE / DIST / "css" / name
            out.parent.mkdir(parents=True, exist_ok=True)
            css = css_source(name)
            result = subprocess.run(
                [*esbuild(), *CSS_OPTIONS], input=css.encode(), stdout=subprocess.PIPE, check=True
            )
            out.write_bytes(
                _css_header(css).encode() + b"\n" + result.stdout.replace(b"\r\n", b"\n")
            )
        else:
            out = compile_component(name)
        sys.stdout.write(f"{out}: {out.stat().st_size:,} bytes\n")
        outs.append(out)
    index = PACKAGE / DIST / "manifest.json"
    contents = manifest()
    # Wheels and offline exports include the whole directory, even after a bundle is retired.
    generated = {*index.parent.glob("*.bundle.js"), *index.parent.glob("css/*.css")}
    for obsolete in generated.difference(assets()):
        obsolete.unlink()
    if not index.is_file() or index.read_text(encoding="utf-8") != contents:
        index.write_text(contents, encoding="utf-8", newline="\n")
    return outs


if __name__ == "__main__":
    try:
        main(force="--force" in sys.argv[1:])
    except RuntimeError as e:
        sys.exit(str(e))
