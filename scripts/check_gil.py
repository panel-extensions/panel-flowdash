"""List the extension modules that turn the GIL back on when imported on free-threaded Python.

CPython 3.14t enables the GIL for the rest of the process when it loads an
extension module that doesn't declare free-threading support, and warns once,
naming only the first. Each root below is imported in a fresh interpreter
without ``PYTHON_GIL``; every extension found is then blocked and the import
repeated, so one extension doesn't hide the next.

Exits 1 when an extension outside ``KNOWN`` turns the GIL on, or when
exercising FlowDash's YAML, web-table and report-export paths enables the GIL,
so a new dependency that would quietly bring the GIL back is noticed. FlowDash
itself runs on 3.14t without ``PYTHON_GIL=0`` when ``lxml >= 7`` and
``ruamel.yaml >= 0.19`` (without ``ruamel.yaml.clib``) are installed; the unit
test suite still sets ``PYTHON_GIL=0`` only because it exercises DuckDB.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import pathlib
import re
import subprocess
import sys
import sysconfig

from packaging.version import Version

_UNSET = object()

_LXML_REASON = (
    "lxml < 7, which FlowDash's web tables import, and python-docx, openpyxl and "
    "WeasyPrint (report exports) too (lxml 7 declares free-threading support)"
)


def _installed_version(package: str) -> str | None:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def known_extensions(lxml_version: str | None | object = _UNSET) -> dict[str, str]:
    """Return extensions known to enable the GIL for the installed dependency versions."""
    known = {
        "_duckdb": "duckdb 2.0.1 (DuckDB-backed Queryables and SQL sources)",
    }
    version = _installed_version("lxml") if lxml_version is _UNSET else lxml_version
    if isinstance(version, str) and Version(version).major < 7:
        known["lxml.etree"] = _LXML_REASON
    return known


#: Extensions known to enable the GIL, with what brings them in.
KNOWN = known_extensions()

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
    "lxml",
    "openpyxl",
    "nbformat",
    "weasyprint",
    "fsspec",
    "s3fs",
    "adlfs",
    "httpx",
    "panel_deckgl",
    "ruamel.yaml",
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

_FEATURE_PROBE = """
import datetime as dt, io, sys
import panel_flowdash
from panel_flowdash.project import _rewrite, parse_project_data
from panel_flowdash.spec_settings import format_spec_yaml, parse_spec_yaml

check_lxml = sys.argv[1] == "1"

src = "general:\\n  title: Demo\\nother:\\n  x: 1 # keep\\n"
data, _ = parse_project_data(src)
rewritten = _rewrite(src, data, "general", {"title": "New"}, None)
assert "# keep" in rewritten
spec, doc = parse_spec_yaml("mark: bar # keep\\non: true\\n")
assert "on" in spec and "# keep" in format_spec_yaml(spec, doc)[0]

if check_lxml:
    import openpyxl
    from panel_flowdash.web_tables.extract import _download, extract
    from panel_flowdash.export.document import ExportDocument, Heading, Provenance, Table, Text
    from panel_flowdash.export.docx import write_docx
    from panel_flowdash.export.pdf import available_engine, write_pdf

    class _Fetcher:
        def fetch(self, url):
            html = (
                b"<title>Survey</title><table><caption>T</caption>"
                b"<tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr><tr><td>3</td><td>4</td></tr></table>"
            )
            return url, "html", html

    assert len(list(extract(_Fetcher(), "https://example.org/p", "survey"))) == 1

    wb = openpyxl.Workbook()
    wb.active.append(["k", "v"])
    wb.active.append(["a", 1])
    buf = io.BytesIO()
    wb.save(buf)
    assert _download("xlsx", buf.getvalue()).shape == (1, 2)

    export_doc = ExportDocument(
        title="Report",
        provenance=Provenance(dashboard="Report", generated_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC)),
        blocks=[Heading("Intro"), Text("Hello **world**"), Table(["k", "v"], [["a", "1"]], 1)],
    )
    assert write_docx(export_doc).startswith(b"PK")
    if available_engine() == "weasyprint":
        assert write_pdf(export_doc, engine="weasyprint").startswith(b"%PDF")
    assert "lxml.etree" in sys.modules, "expected lxml.etree to be exercised"

loaded = [m for m in ("_ruamel_yaml", "_ruamel_yaml_clibz") if m in sys.modules]
assert not loaded, f"disallowed extensions loaded: {loaded}"
assert not sys._is_gil_enabled(), "GIL was re-enabled"
"""


def check_features(*, check_lxml: bool = True) -> str | None:
    """Exercise FlowDash's YAML, web-table and export features without ``PYTHON_GIL``.

    Returns an error message if the GIL is enabled or a feature fails, else None.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHON_GIL"}
    result = subprocess.run(
        [
            sys.executable,
            "-W",
            "always::RuntimeWarning",
            "-c",
            _FEATURE_PROBE,
            "1" if check_lxml else "0",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return f"feature probe failed (exit {result.returncode}):\n{result.stdout}{result.stderr}"
    match = _ENABLED.search(result.stderr)
    if match is not None:
        return f"feature probe enabled the GIL while loading {match.group(1)!r}"
    return None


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
            print(f"{label}: could not import {root} ({error})")  # noqa: T201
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
    feature_error = check_features(check_lxml="lxml.etree" not in KNOWN)
    if feature_error:
        print(f"features: {feature_error}")  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
