"""The build hook compiles the component bundles the same way the components render."""

import builtins
import pathlib
import sys
from types import SimpleNamespace

import pytest

from panel_flowdash.agent import camera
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
    for source in (*compiler.COMPONENTS.values(), *compiler.JS_COMPONENTS.values()):
        target = tmp_path / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((compiler.PACKAGE / source).read_bytes())
    (tmp_path / compiler.DIST).mkdir()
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
        assert compiler.bundle_path(name) == pathlib.Path(cls._bundle)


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


def test_every_bundle_is_current():
    assert compiler.stale() == [], "Recompile with `pixi run compile`"


def test_a_missing_or_outdated_bundle_is_stale(package):
    for name in compiler.COMPONENTS:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\nexport default {{}}\n")
    assert compiler.stale() == []

    compiler.bundle_path("Tile").unlink()
    compiler.bundle_path("DashboardCamera").unlink()
    source = compiler.source_path("AssetBrowser")
    source.write_text(source.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")

    assert compiler.stale() == ["AssetBrowser", "Tile", "DashboardCamera"]


def test_line_endings_do_not_make_a_bundle_stale(package):
    source = compiler.source_path("Tile")
    compiler.bundle_path("Tile").write_text(f"{compiler.header('Tile')}\n")
    source.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))

    assert "Tile" not in compiler.stale()


def test_new_externals_make_every_mui_bundle_stale(package, monkeypatch):
    for name in compiler.COMPONENTS:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\n")
    externals = compiler.externals()
    monkeypatch.setattr(compiler, "externals", lambda: [*externals, "react-new"])

    assert compiler.stale() == MUI_COMPONENTS


def test_an_importmap_change_makes_the_camera_bundle_stale(package):
    for name in compiler.COMPONENTS:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\n")
    module = package / compiler.JS_COMPONENTS["DashboardCamera"]
    module.write_text(
        module.read_text().replace("modern-screenshot@4.6.0", "modern-screenshot@4.7.0")
    )

    assert compiler.stale() == ["DashboardCamera"]


def test_npx_runs_the_pinned_esbuild(monkeypatch):
    monkeypatch.setattr(compiler.shutil, "which", lambda cmd: "/bin/npx" if cmd == "npx" else None)

    assert compiler.esbuild() == ["/bin/npx", "--yes", f"esbuild@{compiler.ESBUILD_VERSION}"]


def test_pixi_installs_the_esbuild_npx_runs():
    pins = [
        line
        for line in (ROOT / "pixi.toml").read_text().splitlines()
        if line.startswith("esbuild")
    ]

    assert pins == [f'esbuild = "=={compiler.ESBUILD_VERSION}"'] * 2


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
    fake = SimpleNamespace(stale=list, main=None, missing=lambda: ["Tile"])
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", skip)

    with pytest.raises(RuntimeError, match=r"missing \(Tile\)"):
        hook.initialize("standard", {})
