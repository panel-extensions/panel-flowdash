"""List the extension modules that turn the GIL back on when imported on free-threaded Python.

CPython 3.14t enables the GIL for the rest of the process when it loads an
extension module that doesn't declare free-threading support, and warns once,
naming only the first. Each root below is imported in a fresh interpreter
without ``PYTHON_GIL``; every extension found is then blocked and the import
repeated, so one extension doesn't hide the next.

Exits 1 when an extension outside ``KNOWN`` turns the GIL on, so a new
dependency that would quietly bring the GIL back is noticed. The test suite
itself runs with ``PYTHON_GIL=0``, which keeps the GIL off regardless.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import re
import subprocess
import sys
import sysconfig

#: Extensions known to enable the GIL, with what brings them in.
KNOWN = {
    "_ruamel_yaml": (
        "ruamel.yaml.clib, which conda-forge's ruamel.yaml requires; FlowDash only uses "
        "ruamel's pure-Python loaders, and ruamel.yaml 0.19 from PyPI no longer installs it"
    ),
    "_duckdb": "duckdb 2.0.1 (DuckDB-backed Queryables and SQL sources)",
    "lxml.etree": "lxml, via python-docx, openpyxl and WeasyPrint (report exports)",
    "grpc._cython.cygrpc": "grpcio, via gcsfs (Google Cloud Storage object stores)",
}

#: Optional dependencies FlowDash or its tests import, beyond its own modules.
OPTIONAL = [
    "duckdb",
    "pyarrow",
    "polars",
    "shapely",
    "sqlalchemy",
    "cryptography",
    "pydantic_ai",
    "fastmcp",
    "holoviews",
    "matplotlib",
    "geopandas",
    "xarray",
    "dask",
    "docx",
    "openpyxl",
    "nbformat",
    "weasyprint",
    "fsspec",
    "s3fs",
    "gcsfs",
    "adlfs",
    "httpx",
    "panel_deckgl",
]

_ENABLED = re.compile(r"enabled to load module '([^']+)'")

_PROBE = """
import importlib, sys
for name in sys.argv[2:]:
    sys.modules[name] = None
for name in sys.argv[1].split(","):
    try:
        importlib.import_module(name)
    except Exception:
        pass
"""


def flowdash_modules() -> list[str]:
    """Return the names of FlowDash's modules, found without importing them here."""
    spec = importlib.util.find_spec("panel_flowdash")
    root = pathlib.Path(next(iter(spec.submodule_search_locations)))
    names = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root.parent).with_suffix("").parts
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


def culprits(roots: list[str]) -> list[str]:
    """Return the extensions that enable the GIL while *roots* are imported, in order."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHON_GIL"}
    found: list[str] = []
    while True:
        result = subprocess.run(
            [
                sys.executable,
                "-W",
                "always::RuntimeWarning",
                "-c",
                _PROBE,
                ",".join(roots),
                *found,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        match = _ENABLED.search(result.stderr)
        if match is None or match.group(1) in found:
            return found
        found.append(match.group(1))


def main() -> int:
    """Print what enables the GIL; return 1 if anything not in ``KNOWN`` does."""
    if not sysconfig.get_config_var("Py_GIL_DISABLED"):
        print("Not a free-threaded build of Python; nothing to check.")  # noqa: T201
        return 0
    groups = {"panel_flowdash": flowdash_modules(), **{name: [name] for name in OPTIONAL}}
    unknown = set()
    seen = set()
    for label, roots in groups.items():
        for name in culprits(roots):
            seen.add(name)
            reason = KNOWN.get(name)
            if reason is None:
                unknown.add(name)
            print(f"{label}: {name} enables the GIL ({reason or 'NOT IN KNOWN'})")  # noqa: T201
    for name in sorted(set(KNOWN) - seen):
        print(f"{name} no longer enables the GIL; remove it from KNOWN.")  # noqa: T201
    if unknown:
        print(  # noqa: T201
            f"New extensions enable the GIL: {', '.join(sorted(unknown))}. Find what "
            "brings them in and add them to KNOWN with why, or drop the dependency."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
