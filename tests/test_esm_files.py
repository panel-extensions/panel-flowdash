import importlib
import inspect
import pathlib
import pkgutil

import pytest
from panel.custom import ReactiveESM

import panel_flowdash


def _import_all():
    for info in pkgutil.walk_packages(panel_flowdash.__path__, "panel_flowdash."):
        if info.name.endswith(".__main__"):
            continue
        try:
            importlib.import_module(info.name)
        except ModuleNotFoundError as e:
            if e.name.split(".")[0] == "panel_flowdash":
                raise


def _subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _subclasses(sub)


def _file_esm_components():
    _import_all()
    return sorted(
        {
            cls
            for cls in _subclasses(ReactiveESM)
            if cls.__module__.startswith("panel_flowdash.")
            and isinstance(cls.__dict__.get("_esm"), str)
            and cls.__dict__["_esm"].endswith(".js")
        },
        key=lambda cls: f"{cls.__module__}.{cls.__name__}",
    )


COMPONENTS = _file_esm_components()


def test_components_with_esm_files_are_found():
    assert len(COMPONENTS) >= 25


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_esm_file_exists_next_to_its_module(cls):
    path = cls._esm_path(compiled=False)
    assert path is not None, f"{cls.__name__}._esm = {cls._esm!r} does not resolve"
    path = pathlib.Path(path)
    assert path.is_file()
    assert path.parent == pathlib.Path(inspect.getfile(cls)).parent


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_esm_file_renders_a_module(cls):
    assert "export" in cls._render_esm(compiled=False)
