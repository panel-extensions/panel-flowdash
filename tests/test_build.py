"""The build hook compiles the component bundles the same way the components render."""

import ast
import builtins
import json
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from types import SimpleNamespace

import pytest
from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

from panel_flowdash.agent import camera
from panel_flowdash.ui import compiled, tokens
from panel_flowdash.ui.compiled import CompiledComponent

from ._components import ROOT, compiler, import_all, load, subclasses

MUI_COMPONENTS = sorted(set(compiler.COMPONENTS) - set(compiler.JS_COMPONENTS))


def _compiled_components():
    import_all()
    return {
        cls.__name__: cls
        for cls in subclasses(CompiledComponent)
        if cls.__module__.startswith("panel_flowdash.")
    }


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A copy of the components' sources for the compiler to work on."""
    scripts = [source for group in compiler.SCRIPT_INPUTS.values() for source in group]
    for source in (
        *compiler.COMPONENTS.values(),
        "ui/_mui.jsx",
        "ui/tokens.py",
        *compiler.JS_COMPONENTS.values(),
        *{path for shared in compiler.SHARED.values() for path in shared.values()},
        *scripts,
    ):
        target = tmp_path / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((compiler.PACKAGE / source).read_bytes())
    shutil.copytree(compiler.PACKAGE / "css", tmp_path / "css")
    shutil.copytree(compiler.PACKAGE / compiler.DIST, tmp_path / compiler.DIST)
    monkeypatch.setattr(compiler, "PACKAGE", tmp_path)
    return tmp_path


def test_every_compiled_component_is_compiled():
    # A compiled component left out would load no bundle; one anchoring its
    # import map differently from the others would break them all.
    components = _compiled_components()

    assert sorted(components) == MUI_COMPONENTS
    for name, cls in components.items():
        assert (
            compiler.source_path(name)
            == pathlib.Path(sys.modules[cls.__module__].__file__).parent / cls._esm
        )
        (bundle,) = [key for key, entries in compiler.MUI_BUNDLES.items() if name in entries]
        assert compiler.bundle_path(bundle) == pathlib.Path(cls._bundle)


def test_the_camera_is_compiled_from_its_module():
    cls = camera.DashboardCamera

    assert compiler.source_path(cls.__name__) == pathlib.Path(camera.__file__).parent / cls._esm
    assert compiler.bundle_path(cls.__name__) == camera.BUNDLE
    assert compiler.PACKAGE / compiler.JS_COMPONENTS[cls.__name__] == pathlib.Path(camera.__file__)


def test_the_camera_module_loads_on_its_own(monkeypatch):
    real_import = builtins.__import__

    def no_fd(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "panel_flowdash" or name.startswith("panel_flowdash."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real_import(name, globals, locals, fromlist, level)

    with monkeypatch.context() as mp:
        mp.setattr(builtins, "__import__", no_fd)
        cls = compiler.load_class("DashboardCamera")

    assert cls is not camera.DashboardCamera
    assert cls._importmap == camera.DashboardCamera._importmap
    assert cls._render_esm(compiled=False) == camera.DashboardCamera._render_esm(compiled=False)


@pytest.mark.parametrize("name", MUI_COMPONENTS)
def test_the_stand_in_renders_what_the_component_renders(name):
    cls = _compiled_components()[name]
    stand_in = compiler.stand_in(name)

    assert stand_in._render_esm("compiling") == cls._render_esm("compiling")
    assert stand_in._exports__ == cls._exports__
    assert stand_in._esm_externals == cls._esm_externals
    assert stand_in._esm_shared == cls._esm_shared
    assert stand_in._importmap == cls._importmap


def test_every_bundle_is_current():
    assert compiler.stale() == [], "Recompile with `pixi run compile`"


def test_a_missing_or_outdated_bundle_is_stale(package):
    for name in compiler.BUNDLES:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\nexport default {{}}\n")
    assert compiler.stale() == []

    compiler.bundle_path("Tile").unlink()
    compiler.bundle_path("DashboardCamera").unlink()
    source = compiler.source_path("AssetBrowser")
    source.write_text(source.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")

    assert compiler.stale() == ["AppComponents", "Tile", "DashboardCamera"]


def test_a_shared_module_makes_the_bundles_importing_it_stale(package):
    for name in compiler.BUNDLES:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\nexport default {{}}\n")
    shared = package / "ui" / "material_parts.jsx"
    shared.write_text(shared.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")

    assert compiler.stale() == ["AppComponents"]


def test_line_endings_do_not_make_a_bundle_stale(package):
    source = compiler.source_path("Tile")
    compiler.bundle_path("Tile").write_text(f"{compiler.header('Tile')}\n")
    source.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))

    assert "Tile" not in compiler.stale()


def test_new_externals_make_every_mui_bundle_stale(package, monkeypatch):
    for name in compiler.BUNDLES:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\n")
    externals = compiler.externals()
    monkeypatch.setattr(compiler, "externals", lambda: [*externals, "react-new"])

    assert compiler.stale() == list(compiler.MUI_BUNDLES)


@pytest.mark.parametrize(
    ("source", "consumers"),
    [
        ("_mui.jsx", {"AppComponents", "Tile"}),
        (
            "_dom.js",
            {"AppComponents", "DashboardCamera", "Code", "Editor", "Explore", "Report", "Shell"},
        ),
    ],
)
def test_shared_inputs_invalidate_their_consumers(package, source, consumers):
    with (package / "ui" / source).open("a") as f:
        f.write("\n// changed\n")
    assert set(compiler.stale()) == consumers


def test_an_importmap_change_makes_the_camera_bundle_stale(package):
    for name in compiler.BUNDLES:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\n")
    module = package / compiler.JS_COMPONENTS["DashboardCamera"]
    module.write_text(
        module.read_text().replace("modern-screenshot@4.6.0", "modern-screenshot@4.7.0")
    )

    assert compiler.stale() == ["DashboardCamera"]


def test_helpers_and_compiler_settings_invalidate_their_bundles(package, monkeypatch):
    module = package / compiler.JS_COMPONENTS["DashboardCamera"]
    module.write_text(
        module.read_text()
        + '\nDashboardCamera._esm_shared = {"helper": pathlib.Path(__file__).with_name("helper.js")}\n'
    )
    helper = module.with_name("helper.js")
    helper.write_bytes(b"export const value = 1;\r\n")
    compiler.bundle_path("DashboardCamera").write_text(compiler.header("DashboardCamera"))
    helper.write_bytes(b"export const value = 1;\n")
    assert compiler.stale() == []

    helper.write_text("export const value = 2;")
    assert compiler.stale() == ["DashboardCamera"]
    monkeypatch.setattr(compiler, "ESBUILD_OPTIONS", ("--bundle", "--format=esm"))
    assert compiler.stale() == list(compiler.BUNDLES)


@pytest.mark.parametrize(
    ("source", "bundle"),
    [
        ("ui/editor_shortcuts.js", "Shell"),
        ("ui/report_blocks.js", "Report"),
        ("views/selection.js", "Selection"),
    ],
)
def test_only_the_affected_group_rebuilds(package, source, bundle):
    before = compiler.manifest()
    with (package / source).open("a", encoding="utf-8") as f:
        f.write("\nconsole.log('changed')\n")
    assert compiler.stale() == [bundle]
    assert compiler.main() == [compiler.bundle_path(bundle)]
    assert compiler.manifest() != before
    assert compiler.stale() == []
    assert not compiler.missing()


@pytest.mark.parametrize("name", compiler.SCRIPT_INPUTS)
def test_script_fingerprint_covers_all_imports(name, tmp_path):
    """A new helper must invalidate every group that imports it, even indirectly."""
    meta = tmp_path / "inputs.json"
    subprocess.run(
        [
            *compiler.esbuild(),
            *compiler.ESBUILD_OPTIONS,
            f"--metafile={meta}",
            f"--outdir={tmp_path}",
        ],
        input=compiler.script_index(name).encode(),
        cwd=compiler.PACKAGE,
        check=True,
    )
    inputs = set(json.loads(meta.read_bytes())["inputs"]) - {"<stdin>"}
    assert inputs == set(compiler.SCRIPT_INPUTS[name])


def test_build_removes_retired_bundles(package):
    obsolete = package / "dist/Retired.bundle.js"
    sheet = package / "dist/css/admin-kit.css"
    sheet.touch()
    obsolete.touch()
    compiler.main()
    assert not obsolete.exists()
    assert not sheet.exists()


def test_script_bundle_uses_lf(package, monkeypatch):
    result = SimpleNamespace(stdout=b"export default {};\r\n")
    monkeypatch.setattr(compiler.subprocess, "run", lambda *args, **kwargs: result)
    out = compiler.compile_component("Shell")
    assert out.read_bytes() == f"{compiler.header('Shell')}\nexport default {{}};\n".encode()


def test_every_referenced_stylesheet_is_in_the_manifest():
    known = set().union(*compiler.STYLESHEETS.values())
    for source in compiler.PACKAGE.rglob("*.py"):
        tree = ast.parse(source.read_bytes())
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not isinstance(
                call.func, (ast.Name, ast.Attribute)
            ):
                continue
            helper = call.func.id if isinstance(call.func, ast.Name) else call.func.attr
            if helper not in {"AssetSheet", "stylesheet", "sheet_params", "add_sheet"}:
                continue
            for arg in call.args[1:] if helper == "add_sheet" else call.args:
                if not isinstance(arg, ast.Constant):
                    if helper == "stylesheet" and source != compiler.PACKAGE / "ui/compiled.py":
                        pytest.fail(f"{source}:{call.lineno}: use a literal name or sheet_params")
                    continue
                assert arg.value in known, f"{source}:{call.lineno}: {arg.value}"
                if helper == "stylesheet":
                    # A URL alone can't opt a host into scoped rules.
                    assert arg.value not in compiled._SCOPED_SHEETS, f"{source}:{call.lineno}"


def test_scoping_keeps_keyframes_outside_the_host_rule(package):
    first = '@keyframes pulse { 50% { content: "}"; /* } */ opacity: .5; } }'
    second = "@keyframes fade {\n  from { opacity: 0; }\n  to { opacity: 1; }\n}"
    comment = "/* :host and @keyframes ignored {} */"
    rule = ":host::before { content: ':host @keyframes {}'; }"
    explicit = "&:host(.active) { animation: pulse 1s; }"
    (package / "css/admin-center.css").write_text(
        f"{comment}\n{rule}\n{first}\n{explicit}\n{second}\n", encoding="utf-8"
    )

    css = compiler.css_source("admin.css")
    frames, scoped = css.split(":where(:host(.fd-css-admin-center))")
    assert frames.strip() == f"{first}\n{second}"
    assert comment in scoped
    assert f"&{rule}" in scoped
    assert explicit in scoped and "&&:host" not in scoped


def test_unclosed_keyframes_identify_the_sheet(package):
    (package / "css/admin-kit.css").write_text("@keyframes pulse { 50% { opacity: .5; }")
    with pytest.raises(ValueError, match=r"Unclosed @keyframes in admin-kit\.css"):
        compiler.css_source("admin.css")


def test_a_token_edit_regenerates_the_token_stylesheet(package):
    sheet = package / "css" / "tokens.css"
    out = package / compiler.DIST / "css" / "tokens.css"
    source = package / "ui" / "tokens.py"
    text = source.read_text(encoding="utf-8")
    assert '"wide": 1280' in text
    source.write_text(text.replace('"wide": 1280', '"wide": 1234'), encoding="utf-8")
    assert "tokens.css" in compiler.stale()
    compiler.main()
    assert "--fd-width-wide: 1234px;" in sheet.read_text(encoding="utf-8")
    assert b"--fd-width-wide: 1234px" in out.read_bytes()
    assert compiler.stale() == []


def test_a_missing_token_stylesheet_is_regenerated(package):
    sheet = package / "css" / "tokens.css"
    sheet.unlink()
    assert "tokens.css" in compiler.stale()
    compiler.main()
    assert sheet.read_text(encoding="utf-8") == tokens.token_stylesheet()
    assert compiler.stale() == []


def test_css_is_normalized_and_rebuilt_with_a_new_hash(package):
    sheet = package / "css" / "admin-kit.css"
    out = package / compiler.DIST / "css/admin.css"
    sources = [stem for group in compiler.STYLESHEETS.values() for stem in group]
    assert sorted(p.stem for p in sheet.parent.glob("*.css")) == sorted(sources)
    before = compiler.manifest()
    sheet.write_bytes(sheet.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert compiler.stale() == []
    sheet.write_bytes(b".k { color: red; }\r\n")
    assert compiler.main() == [out]
    assert b":where(:host(.fd-css-admin-kit)){.k{color:red}}" in out.read_bytes()
    assert b"\r" not in out.read_bytes()
    assert compiler.stale() == []
    assert compiler.manifest() != before
    assert not compiler.missing()


def test_missing_detects_each_required_asset(package):
    dist = package / compiler.DIST
    assets = [dist / "css" / name for name in compiler.STYLESHEETS]
    assets.extend(dist / f"{name}.bundle.js" for name in compiler.BUNDLES)
    assets.append(dist / "manifest.json")
    for asset in assets:
        contents = asset.read_bytes()
        asset.unlink()
        assert compiler.missing() == [asset.name]
        asset.write_bytes(contents)
    assert compiler.missing() == []


@pytest.mark.parametrize(
    ("target", "version"), [("wheel", "standard"), ("wheel", "editable"), ("sdist", "standard")]
)
@pytest.mark.parametrize("asset", ["css/dashboard.css", "Tile.bundle.js", "manifest.json"])
def test_skip_compile_requires_all_assets(package, monkeypatch, target, version, asset):
    (package / compiler.DIST / asset).unlink()
    hatch_build, hook = _hook(target)
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: compiler)
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", "1")
    with pytest.raises(RuntimeError, match=pathlib.Path(asset).name):
        hook.initialize(version, {})


def test_sdist_can_build_a_wheel_offline(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    for name in (
        "README.md",
        "LICENSE.txt",
        "hatch_build.py",
        ".gitignore",
        "scripts/compile_components.py",
    ):
        (project / name).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / name, project / name)
    # The test environment has hatchling but not hatch-vcs or a git tag.
    config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    (project / "pyproject.toml").write_text(
        config.replace('dynamic = ["version"]', 'version = "1.0"'), encoding="utf-8"
    )
    shutil.copytree(
        compiler.PACKAGE,
        project / "src/panel_flowdash",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", "1")
    monkeypatch.setenv("PATH", "")
    monkeypatch.chdir(project)
    (sdist,) = SdistBuilder(str(project)).build(directory=str(tmp_path))
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path, filter="data")
    unpacked = next(tmp_path.glob("panel_flowdash-*/"))
    monkeypatch.chdir(unpacked)
    (wheel,) = WheelBuilder(str(unpacked)).build(directory=str(tmp_path))
    with zipfile.ZipFile(wheel) as archive:
        for path in [
            *compiler.assets(),
            compiler.PACKAGE / compiler.DIST / "manifest.json",
            compiler.PACKAGE / "js.json",
            compiler.PACKAGE / "css.json",
        ]:
            name = path.relative_to(compiler.PACKAGE.parent).as_posix()
            assert (
                (unpacked / "src" / name).read_bytes() == archive.read(name) == path.read_bytes()
            )


def test_npx_runs_the_pinned_esbuild(monkeypatch):
    monkeypatch.setattr(compiler.shutil, "which", lambda cmd: "/bin/npx" if cmd == "npx" else None)

    assert compiler.esbuild() == ["/bin/npx", "--yes", f"esbuild@{compiler.ESBUILD_VERSION}"]


def test_pixi_installs_the_esbuild_npx_runs():
    manifest = tomllib.loads((ROOT / "pixi.toml").read_text())
    tables = [
        manifest["package"]["host-dependencies"],
        manifest["dependencies"],
        manifest["feature"]["build"]["dependencies"],
    ]

    assert [table["esbuild"] for table in tables] == [f"=={compiler.ESBUILD_VERSION}"] * 3
    assert len({table["nodejs"] for table in tables}) == 1


def test_without_esbuild_or_npx_compiling_says_what_to_do(monkeypatch):
    monkeypatch.setattr(compiler.shutil, "which", lambda cmd: None)

    with pytest.raises(RuntimeError, match="needs esbuild or npx"):
        compiler.esbuild()


def test_without_npm_compiling_a_js_component_says_what_to_do(monkeypatch):
    monkeypatch.setattr(compiler.shutil, "which", lambda cmd: None)

    with pytest.raises(RuntimeError, match="needs npm"):
        compiler.compile_js_component("DashboardCamera")


def test_compiling_a_js_component_stages_the_output_before_replacing_it(package, monkeypatch):
    import panel.io.compile as panel_compile

    out = compiler.bundle_path("DashboardCamera")
    out.write_text("// old bundle\n", encoding="utf-8")
    monkeypatch.setattr(compiler.shutil, "which", lambda cmd: "/bin/npm" if cmd == "npm" else None)

    # A compile that returns 0 without producing outfile must fail without touching the old bundle.
    seen_outfiles = []

    def fake_noop(classes, *, outfile, minify):
        seen_outfiles.append(outfile)
        return 0

    monkeypatch.setattr(panel_compile, "compile_components", fake_noop)
    with pytest.raises(RuntimeError, match="Could not compile DashboardCamera"):
        compiler.compile_js_component("DashboardCamera")

    assert seen_outfiles == [seen_outfiles[0]] and seen_outfiles[0] != out
    assert out.read_text(encoding="utf-8") == "// old bundle\n"

    # Once compile_components writes outfile, compile_js_component prepends the header and writes LF.
    def fake_build(classes, *, outfile, minify):
        outfile.write_bytes(b"export default {};\r\n")
        return 0

    monkeypatch.setattr(panel_compile, "compile_components", fake_build)
    result = compiler.compile_js_component("DashboardCamera")

    assert result == out
    assert (
        out.read_bytes()
        == f"{compiler.header('DashboardCamera')}\nexport default {{}};\n".encode()
    )


def _hook(target_name):
    hatch_build = load("_test_hatch_build", ROOT / "hatch_build.py")
    app = SimpleNamespace(display_info=lambda message: None)
    hook = hatch_build.BuildHook(str(ROOT), {}, None, None, str(ROOT / "dist"), target_name, app)
    return hatch_build, hook


@pytest.mark.parametrize("target_name", ["wheel", "sdist"])
def test_the_hook_compiles_the_stale_bundles(target_name, monkeypatch):
    calls = []
    hatch_build, hook = _hook(target_name)
    fake = SimpleNamespace(stale=lambda: ["Tile"], main=lambda: calls.append("main"), missing=list)
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.delenv("PANEL_FLOWDASH_SKIP_COMPILE", raising=False)

    hook.initialize("standard", {})

    assert calls == ["main"]


def test_the_hook_leaves_current_bundles_alone(monkeypatch):
    calls = []
    hatch_build, hook = _hook("wheel")
    fake = SimpleNamespace(stale=list, main=lambda: calls.append("main"), missing=list)
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.delenv("PANEL_FLOWDASH_SKIP_COMPILE", raising=False)

    hook.initialize("editable", {})

    assert calls == []


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_the_hook_skips_compiling_when_asked(value, monkeypatch):
    hatch_build, hook = _hook("wheel")
    fake = SimpleNamespace(stale=lambda: pytest.fail("checked"), main=None, missing=list)
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", value)

    hook.initialize("standard", {})


@pytest.mark.parametrize("value", ["", "0", "false", "no"])
def test_a_false_skip_still_compiles(value, monkeypatch):
    calls = []
    hatch_build, hook = _hook("wheel")
    fake = SimpleNamespace(stale=lambda: ["Tile"], main=lambda: calls.append("main"), missing=list)
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", value)

    hook.initialize("standard", {})

    assert calls == ["main"]


@pytest.mark.parametrize("skip", ["1", ""])
def test_the_hook_refuses_to_package_without_the_bundles(skip, monkeypatch):
    # Skipping in a git checkout, or a compile that left a bundle out, would
    # otherwise make a package whose components never render.
    hatch_build, hook = _hook("sdist")
    fake = SimpleNamespace(stale=list, main=lambda: None, missing=lambda: ["Tile"])
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", skip)

    with pytest.raises(RuntimeError, match=r"missing \(Tile\)"):
        hook.initialize("standard", {})
