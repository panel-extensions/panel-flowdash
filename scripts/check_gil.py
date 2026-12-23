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
    "_duckdb": (
        "duckdb 2.0.1 (DuckDB-backed Queryables and SQL sources); with PYTHON_GIL=0 "
        "panel_flowdash.duckdb_guard serializes every call into it, see #658"
    ),
    "lxml.etree": (
        "lxml, which FlowDash's web tables import, and python-docx, openpyxl and "
        "WeasyPrint (report exports) too"
    ),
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
    except BaseException as exc:
        print(f"failed {name}: {type(exc).__name__}: {exc}".splitlines()[0])
"""

_FAILED = re.compile(r"^failed ([^:]+): (.*)$", re.MULTILINE)
_HALTED = re.compile(r"import of (\S+) halted; None in sys.modules")


class ProbeError(RuntimeError):
    """The probe interpreter stopped before importing every root."""


def flowdash_modules() -> list[str]:
    """Return the names of FlowDash's modules, found without importing them here."""
    spec = importlib.util.find_spec("panel_flowdash")
    root = pathlib.Path(next(iter(spec.submodule_search_locations)))
    names = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root.parent).with_suffix("").parts
        if parts[-1] == "__main__":
            # Importing it runs the CLI on the probe's own arguments.
            continue
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


def culprits(roots: list[str]) -> tuple[list[str], dict[str, str]]:
    """Return the extensions that enable the GIL while *roots* are imported, in order.

    Also returns the roots that failed to import in the last run, with the
    error, since what they import goes unchecked. Raises ``ProbeError`` when
    the probe interpreter exits with an error.
    """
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
        if result.returncode != 0:
            raise ProbeError(
                f"The probe exited with {result.returncode}:\n{result.stdout}{result.stderr}"
            )
        match = _ENABLED.search(result.stderr)
        if match is None or match.group(1) in found:
            return found, dict(_FAILED.findall(result.stdout))
        found.append(match.group(1))


def describe_failure(label: str, root: str, error: str, found: list[str]) -> str:
    """Say why *root* failed to import, telling the probe's own blocks from real failures."""
    halted = _HALTED.search(error)
    if halted and halted.group(1) in found:
        return (
            f"{label}: {root} stops at {halted.group(1)}, which the probe blocks to look "
            "past it; what it imports after that is not checked"
        )
    return f"{label}: could not import {root} ({error})"


def main() -> int:
    """Print what enables the GIL; return 1 if anything not in ``KNOWN`` does."""
    if not sysconfig.get_config_var("Py_GIL_DISABLED"):
        print("Not a free-threaded build of Python; nothing to check.")  # noqa: T201
        return 0
    groups = {"panel_flowdash": flowdash_modules(), **{name: [name] for name in OPTIONAL}}
    unknown = set()
    seen = set()
    for label, roots in groups.items():
        try:
            names, failed = culprits(roots)
        except ProbeError as exc:
            print(f"{label}: {exc}")  # noqa: T201
            return 1
        for root, error in failed.items():
            print(describe_failure(label, root, error, names))  # noqa: T201
        for name in names:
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
