"""Helpers for the tests that cover all of fd's components and their compiled bundles."""

import importlib
import importlib.util
import pathlib
import pkgutil

import panel_flowdash

ROOT = pathlib.Path(__file__).parents[1]


def load(name, path):
    """Import the file at *path* as the module *name*."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compiler = load("_test_compile_components", ROOT / "scripts" / "compile_components.py")


def import_all():
    """Import every module of the package, so every component class is defined."""
    # Walking the package from panel_flowdash.agent.actions first runs into an import
    # cycle through the command palette, which importing the app first avoids.
    importlib.import_module("panel_flowdash.app")
    for info in pkgutil.walk_packages(panel_flowdash.__path__, "panel_flowdash."):
        if info.name.endswith(".__main__"):
            continue
        try:
            importlib.import_module(info.name)
        except ImportError as exc:
            # Some extras wrap a missing dependency in an installation hint.
            missing = exc if isinstance(exc, ModuleNotFoundError) else exc.__context__
            if not isinstance(missing, ModuleNotFoundError) or not missing.name:
                raise
            if missing.name.split(".")[0] == "panel_flowdash":
                raise


def subclasses(cls):
    """Yield every subclass of *cls*, however indirect."""
    for sub in cls.__subclasses__():
        yield sub
        yield from subclasses(sub)
