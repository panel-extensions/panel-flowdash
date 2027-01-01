import json
import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("in_session", [False, True])
def test_importing_flowdash_keeps_material_defaults(in_session):
    """The first import sets the defaults for both the importing and later sessions."""
    code = f"""
import panel as pn
from bokeh.document import Document
from panel.io.state import set_curdoc

with set_curdoc(Document() if {in_session} else None):
    import panel_flowdash.app
    assert pn.config.design is pn.ui.MaterialDesign, pn.config.design
    assert type(pn.state)._notification_type is None
    assert pn.ui.Button().get_root().margin == (5, 10)
    assert pn.ui.Alert().get_root().margin == 0

assert pn.config.design is pn.ui.MaterialDesign, pn.config.design
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_importing_flowdash_respects_an_existing_panel_ui_design():
    code = """
import panel as pn
pn.config.design = pn.ui.MaterialUIDesign
import panel_flowdash.app
assert pn.config.design is pn.ui.MaterialUIDesign
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize(
    "modules",
    [
        ["panel_flowdash"],
        [
            "panel_flowdash",
            "panel_flowdash.app",
            "panel_flowdash.agent",
            "panel_flowdash.agent.actions",
        ],
    ],
)
def test_importing_flowdash_does_not_import_pydantic_ai(modules):
    code = (
        "import importlib, json, sys\n"
        f"for name in {modules!r}: importlib.import_module(name)\n"
        "print(json.dumps(sorted(m for m in sys.modules if m == 'pydantic_ai' or m.startswith('pydantic_ai.'))))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


# Light modules a project or the CLI imports must not load the editor, the app,
# the agent stack or pandas: those come in when a dashboard is served.
_HEAVY = ("pandas", "panel_agents", "panel_flowdash.editor", "panel_flowdash.app")


@pytest.mark.parametrize(
    "module",
    [
        "panel_flowdash",
        "panel_flowdash.command",
        "panel_flowdash.global_filters",
        "panel_flowdash.geometry",
        "panel_flowdash.mcp",
        "panel_flowdash.asset_store",
        "panel_flowdash.routing_store",
        "panel_flowdash.json_store",
        "panel_flowdash.ai",
    ],
)
def test_importing_a_light_module_does_not_load_the_editor_or_pandas(module):
    code = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module!r})\n"
        f"print(json.dumps([m for m in {_HEAVY!r} if m in sys.modules]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_filters_and_public_outputs_only_load_pandas_when_needed():
    code = """
import datetime as dt
import sys
import polars as pl
from panel_flowdash._output_cache import cached_output, is_cached_frame
from panel_flowdash.global_filters import column_options, comparable_span, plain_value

assert not is_cached_frame(object())
assert plain_value("x") == "x"
assert column_options([pl.DataFrame({"city": ["B", "A", "B"]})], "city") == ["A", "B"]
assert comparable_span([(dt.date(2025, 1, 1), dt.date(2025, 1, 2))]) == (
    dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 2)
)
assert cached_output(bytes.decode)(b"x") == "x"
assert "pandas" not in sys.modules

@cached_output
def load(data):
    import pandas as pd
    return pd.DataFrame({"city": [data.decode()]})

assert is_cached_frame(load(b"A"))

import numpy as np
import pandas as pd
stamp = pd.Timestamp("2025-01-02T03:04:05")
assert plain_value(np.datetime64(stamp, "ns")) == "2025-01-02T03:04:05"
assert all(type(bound) is dt.datetime for bound in comparable_span([(stamp, stamp)]))
"""
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize("args", [[], ["store"], ["project"], ["serve"]])
def test_help_only_imports_the_selected_command(args):
    code = f"""
import sys
from panel_flowdash.command import main
try:
    main({args!r} + ["--help"])
except SystemExit as exc:
    assert exc.code == 0
else:
    raise AssertionError("--help did not exit")
for command in ("serve", "project", "store"):
    if command not in {args!r}:
        assert "panel_flowdash.command." + command not in sys.modules, command
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_every_public_name_resolves():
    import panel_flowdash

    assert set(panel_flowdash._LAZY) | {"__version__"} == set(panel_flowdash.__all__)
    for name in panel_flowdash.__all__:
        value = getattr(panel_flowdash, name)
        module = panel_flowdash._LAZY.get(name)
        if module is not None:
            assert value is getattr(sys.modules[module], name)
    assert set(panel_flowdash.__all__) <= set(dir(panel_flowdash))


def test_star_import_gives_every_public_name():
    namespace: dict = {}
    exec("from panel_flowdash import *", namespace)
    import panel_flowdash

    assert set(panel_flowdash.__all__) <= set(namespace)


def test_an_unknown_name_is_an_attribute_error():
    import panel_flowdash

    with pytest.raises(AttributeError, match="no attribute 'NoSuchThing'"):
        panel_flowdash.NoSuchThing  # noqa: B018


_IMPORT_EACH_FIRST = """
import importlib, json, os, pathlib, sys, traceback
import panel_flowdash

# Third-party imports don't take part in FlowDash's cycles; loading them once here
# keeps each child to FlowDash's own modules, which saves each of them about half a
# second of pandas and pyarrow. The parent must stay single-threaded to fork safely:
# the test turns off the background thread pyarrow's jemalloc starts on import.
for lib in (
    "panel_agents", "panel_reactflow", "panel_tiles", "shapely",
    "numpy", "pandas", "pyarrow", "markdown_it", "ruamel.yaml", "dateutil",
):
    try:
        importlib.import_module(lib)
    except ImportError:
        pass
threads = len(os.listdir("/proc/self/task"))
if threads != 1:
    raise RuntimeError(f"cannot fork safely: the parent runs {threads} threads")

root = pathlib.Path(panel_flowdash.__file__).parent
names = sorted(
    ".".join(("panel_flowdash", *p.relative_to(root).with_suffix("").parts)).removesuffix(".__init__")
    for p in root.rglob("*.py")
)
names = [n for n in names if n not in ("panel_flowdash", "panel_flowdash.__main__")]
cycles, running = {}, {}
while names or running:
    while names and len(running) < max(4, len(os.sched_getaffinity(0)) // 2):
        name = names.pop()
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read)
            try:
                __import__(name)
            except (ImportError, AttributeError) as exc:
                if "partially initialized" in str(exc):
                    os.write(write, traceback.format_exc().encode())
            except BaseException:
                pass
            os._exit(0)
        os.close(write)
        running[pid] = (name, read)
    pid, _ = os.wait()
    name, read = running.pop(pid)
    with os.fdopen(read, "rb") as fh:
        error = fh.read().decode()
    if error:
        cycles[name] = error
print(json.dumps(cycles))
"""


_BLAS_THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="forks a child per module")
def test_every_module_can_be_imported_first():
    """No circular import depends on which FlowDash module a process imports first."""
    # One BLAS thread and no jemalloc background thread keep the parent single-threaded,
    # so forking it is safe.
    env = {
        **os.environ,
        **dict.fromkeys(_BLAS_THREAD_VARS, "1"),
        "JE_ARROW_MALLOC_CONF": "background_thread:false",
    }
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_EACH_FIRST],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    cycles = json.loads(result.stdout.strip().splitlines()[-1])
    assert cycles == {}, "\n".join(cycles.values())
