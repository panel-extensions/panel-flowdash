import ast
import inspect
import pathlib

import pytest
from panel.custom import ReactiveESM

from panel_flowdash.ui.compiled import CompiledJSComponent

from ._components import compiler, import_all, subclasses


def _file_esm_components():
    import_all()
    return sorted(
        {
            cls
            for cls in subclasses(ReactiveESM)
            if cls.__module__.startswith("panel_flowdash.") and "_esm" in cls.__dict__
        },
        key=lambda cls: f"{cls.__module__}.{cls.__name__}",
    )


COMPONENTS = _file_esm_components()


def test_no_inline_component_sources():
    """Check class bodies too, before a build-time lookup can replace a literal."""
    for path in compiler.PACKAGE.rglob("*.py"):
        tree = ast.parse(path.read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if any(isinstance(target, ast.Name) and target.id == "_esm" for target in targets):
                assert not isinstance(node.value, (ast.Constant, ast.JoinedStr)), path
                if isinstance(node.value, ast.BinOp):
                    assert isinstance(node.value.op, ast.Div), path
    assert all(isinstance(cls._esm, pathlib.Path) for cls in COMPONENTS)


def test_unregistered_component_points_to_the_script_index():
    with pytest.raises(KeyError, match=r"MissingComponent.*js\.json"):
        type("MissingComponent", (CompiledJSComponent,), {})


def test_all_script_entries_have_components_and_bundles():
    scripts = [cls for cls in COMPONENTS if issubclass(cls, CompiledJSComponent)]
    entries = [name for group in compiler.SCRIPTS.values() for name in group]
    assert sorted(cls.__name__ for cls in scripts) == sorted(entries)
    for cls in COMPONENTS:
        assert cls._bundle_path in compiler.assets()
        assert cls._bundle_path.is_file()


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_esm_file_exists_next_to_its_module(cls):
    path = cls._esm
    assert path.is_file()
    assert path.parent == pathlib.Path(inspect.getfile(cls)).parent


@pytest.mark.parametrize("cls", COMPONENTS, ids=lambda cls: cls.__name__)
def test_esm_file_renders_a_module(cls):
    assert "export" in cls._render_esm(compiled=False)
