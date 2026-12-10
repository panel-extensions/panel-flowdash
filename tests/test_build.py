"""The build hook compiles the component bundles the same way the components render."""

import importlib.util
import pathlib
import sys
from types import SimpleNamespace

import pytest

# Walking the package from panel_flowdash.agent.actions first runs into an import cycle
# through the command palette, which importing the app first avoids.
import panel_flowdash.app  # noqa: F401
from panel_flowdash.agent import camera
from panel_flowdash.ui.compiled import CompiledComponent

from .test_esm_files import _import_all, _subclasses

ROOT = pathlib.Path(__file__).parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compiler = _load("_test_compile_components", ROOT / "scripts" / "compile_components.py")

MUI_COMPONENTS = sorted(set(compiler.COMPONENTS) - set(compiler.JS_COMPONENTS))


def _compiled_components():
    _import_all()
    return {
        cls.__name__: cls
        for cls in _subclasses(CompiledComponent)
        if cls.__module__.startswith("panel_flowdash.")
    }


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A copy of the components' sources for the compiler to work on."""
    for source in compiler.COMPONENTS.values():
        target = tmp_path / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((compiler.PACKAGE / source).read_bytes())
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


def test_the_camera_module_loads_on_its_own():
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


def test_a_missing_or_outdated_bundle_is_stale(package):
    for name in compiler.COMPONENTS:
        compiler.bundle_path(name).write_text(f"{compiler.header(name)}\nexport default {{}}\n")
    assert compiler.stale() == []

    compiler.bundle_path("Tile").unlink()
    compiler.bundle_path("DashboardCamera").unlink()
    source = compiler.source_path("StepList")
    source.write_text(source.read_text() + "\n// changed\n")

    assert compiler.stale() == ["StepList", "Tile", "DashboardCamera"]


def test_line_endings_do_not_make_a_bundle_stale(package):
    source = compiler.source_path("Tile")
    compiler.bundle_path("Tile").write_text(f"{compiler.header('Tile')}\n")
    source.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))

    assert "Tile" not in compiler.stale()


def _hook(target_name):
    hatch_build = _load("_test_hatch_build", ROOT / "hatch_build.py")
    app = SimpleNamespace(display_info=lambda message: None)
    hook = hatch_build.BuildHook(str(ROOT), {}, None, None, str(ROOT / "dist"), target_name, app)
    return hatch_build, hook


@pytest.mark.parametrize("target_name", ["wheel", "sdist"])
def test_the_hook_compiles_the_stale_bundles(target_name, monkeypatch):
    calls = []
    hatch_build, hook = _hook(target_name)
    fake = SimpleNamespace(stale=lambda: ["Tile"], main=lambda: calls.append("main"))
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.delenv("PANEL_FLOWDASH_SKIP_COMPILE", raising=False)

    hook.initialize("standard", {})

    assert calls == ["main"]


def test_the_hook_leaves_current_bundles_alone(monkeypatch):
    calls = []
    hatch_build, hook = _hook("wheel")
    fake = SimpleNamespace(stale=list, main=lambda: calls.append("main"))
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: fake)
    monkeypatch.delenv("PANEL_FLOWDASH_SKIP_COMPILE", raising=False)

    hook.initialize("editable", {})

    assert calls == []


def test_the_hook_skips_compiling_when_asked(monkeypatch):
    hatch_build, hook = _hook("wheel")
    monkeypatch.setattr(hatch_build, "load_compiler", lambda: pytest.fail("compiled"))
    monkeypatch.setenv("PANEL_FLOWDASH_SKIP_COMPILE", "1")

    hook.initialize("standard", {})
