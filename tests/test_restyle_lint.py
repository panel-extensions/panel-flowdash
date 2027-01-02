"""A control owns its look: call sites pick a variant or a size, and only layout goes on a parent.

A missing look is a new variant on the shared component in ``panel_flowdash.ui``,
not a ``stylesheets=``, a look in ``styles=`` or a look in ``sx=`` at the call site.
The sites that predate the guard are counted in ``tests/restyle_allowlist.py``.
"""

import pytest

from tests._restyle_lint import (
    EXEMPT_FILES,
    SRC,
    allowlist_text,
    counts,
    is_layout_key,
    scan,
    scan_text,
)
from tests.restyle_allowlist import ALLOWED

REGENERATE = "pixi run python tests/_restyle_lint.py --allowlist"


def _allowed():
    return {
        (category, path): n for category, files in ALLOWED.items() for path, n in files.items()
    }


@pytest.fixture(scope="module")
def findings():
    return scan()


def test_no_new_call_site_styling(findings):
    found, allowed = counts(findings), _allowed()
    new = {key for key, n in found.items() if n > allowed.get(key, 0)}
    lines = [
        f"  {finding}  ({found[key]} found, {allowed.get(key, 0)} allowed)"
        for finding in findings
        if (key := (finding.category, finding.path)) in new
    ]
    assert not lines, (
        "Call-site styling. Pick a variant or size of the shared component in "
        "panel_flowdash.ui and put only layout (flex, gap, margin, width, ...) on a parent; "
        "a missing look is a new variant there. If a component must own its sheet, give it "
        "_asset_stylesheets:\n" + "\n".join(lines)
    )


def test_the_allowlist_has_no_stale_entries(findings):
    found = counts(findings)
    stale = [
        f"  {category}: {path}: allowed {n}, found {found[key]}"
        for key, n in sorted(_allowed().items())
        for category, path in [key]
        if n <= 0 or found[key] < n
    ]
    assert not stale, (
        f"Lower or remove these counts in tests/restyle_allowlist.py, the sites are gone "
        f"(regenerate with `{REGENERATE}`):\n" + "\n".join(stale)
    )


def test_exempt_modules_exist():
    assert [f for f in sorted(EXEMPT_FILES) if not (SRC / f).is_file()] == []


def _found(text):
    return [(f.category, f.detail) for f in scan_text(text, "ui/example.py")]


@pytest.mark.parametrize(
    "text",
    [
        "Column(styles={'flex': '1 1 0', 'min-width': 0, 'overflow': 'hidden'})",
        "Column(styles={'padding': '8px', 'margin-left': 'auto', 'align-self': 'end'})",
        "Row(styles={'display': 'grid', 'grid-template-columns': '1fr 1fr', 'gap': px(2)})",
        "Row(styles={'position': 'absolute', 'inset': 0, 'z-index': 3})",
        "Row(styles={})",
        "Box(sx={'p': 1, 'mx': 'auto', 'maxWidth': 320, 'flexShrink': 0, 'gap': px(3)})",
        "Box(sx={'alignItems': 'center', 'justifyContent': 'end', 'overflowY': 'auto'})",
        "Box(sx={'marginBottom': 2, 'boxSizing': 'border-box', 'minHeight': 0})",
        "Button(margin=(0, 8), width=100)",
        "x = Column(css_classes=['a'])",
        "w.styles = {}",
        "w.sx = {'flexDirection': 'column', 'p': 1}",
        "w.styles['width'] = '10px'",
        "w.sx['mt'] = 1",
        "w.styles.update({'flex': 1})",
        "Box(**{'styles': {'flex': 1}})",
    ],
)
def test_layout_only_values_pass(text):
    assert _found(text) == []


@pytest.mark.parametrize(
    "text, finding",
    [
        ("Button(stylesheets=[CSS])", ("stylesheets", "stylesheets=")),
        ("w.stylesheets = [CSS]", ("stylesheets", ".stylesheets =")),
        ("w.stylesheets += [CSS]", ("stylesheets", ".stylesheets =")),
        ("w.param.update(stylesheets=[CSS])", ("stylesheets", "stylesheets=")),
        ("Column(styles={'color': 'red', 'flex': 1})", ("styles", "color")),
        (
            "Column(styles={'background': 'x', 'border-radius': '4px'})",
            ("styles", "background, border-radius"),
        ),
        ("Box(sx={'fontSize': '0.8rem', 'p': 1})", ("sx", "fontSize")),
        ("Box(sx={'&:hover': {'gap': 1}})", ("sx", "&:hover")),
        ("Box(sx={'borderRadius': 1, 'bgcolor': 'x'})", ("sx", "borderRadius, bgcolor")),
        ("Box(**sheet_params('x'))", ("stylesheets", "sheet_params()")),
        ("Box(**sheet_params('x', stylesheets=[CSS]))", ("stylesheets", "sheet_params()")),
        ("add_sheet(w, 'x')", ("stylesheets", "add_sheet()")),
        ("w.stylesheets.append(CSS)", ("stylesheets", ".stylesheets.append()")),
        ("w.stylesheets.extend([CSS])", ("stylesheets", ".stylesheets.extend()")),
        ("w.stylesheets.insert(0, CSS)", ("stylesheets", ".stylesheets.insert()")),
        ("w.stylesheets[0] = CSS", ("stylesheets", ".stylesheets[...] =")),
        ("w.stylesheets: list[str] = [CSS]", ("stylesheets", ".stylesheets =")),
        ("w.styles = {'color': 'red'}", ("styles", "color")),
        ("w.sx = {'bgcolor': 'red'}", ("sx", "bgcolor")),
        ("w.sx: dict = {'bgcolor': 'red'}", ("sx", "bgcolor")),
        ("w.styles['color'] = 'red'", ("styles", "color")),
        ("w.sx['bgcolor'] = 'red'", ("sx", "bgcolor")),
        ("w.styles.update({'color': 'red'})", ("styles", "color")),
        ("w.sx.update({'bgcolor': 'red'})", ("sx", "bgcolor")),
        ("w.sx.setdefault('bgcolor', 'red')", ("sx", "bgcolor")),
        ("Box(**{'a': 1, 'stylesheets': [CSS]})", ("stylesheets", "stylesheets=")),
        ("Box(**{'styles': {'color': 'red'}})", ("styles", "color")),
        ("Box(**{'sx': {'bgcolor': 'red'}})", ("sx", "bgcolor")),
    ],
)
def test_each_finding_type(text, finding):
    assert _found(text) == [finding]


@pytest.mark.parametrize(
    "text, finding",
    [
        ("Column(styles=make_styles())", ("styles", "computed styles")),
        ("Column(styles=STYLES)", ("styles", "computed styles")),
        ("Column(styles={**BASE, 'flex': 1})", ("styles", "computed keys")),
        ("Column(styles={key: 1})", ("styles", "computed keys")),
        ("Box(sx=sx_for(tone))", ("sx", "computed sx")),
        ("Box(sx={**BASE})", ("sx", "computed keys")),
        ("Box(sx=[{'p': 1}])", ("sx", "computed sx")),
        ("w.sx = make()", ("sx", "computed sx")),
        ("w.styles[key] = 1", ("styles", "computed keys")),
        ("w.styles.update(other)", ("styles", "computed styles")),
    ],
)
def test_computed_values_count(text, finding):
    assert _found(text) == [finding]


def test_layout_keys():
    assert is_layout_key("min-width") and is_layout_key("flex-shrink")
    assert is_layout_key("minWidth", sx=True) and is_layout_key("px", sx=True)
    assert not is_layout_key("color") and not is_layout_key("bgcolor", sx=True)
    assert not is_layout_key("&:hover", sx=True) and not is_layout_key("px")


def test_a_finding_names_its_site():
    (finding,) = scan_text("\n\nButton(stylesheets=[CSS])", "ui/example.py")
    assert str(finding) == "ui/example.py:3: [stylesheets] stylesheets="


def test_scan_skips_built_copies_and_exempt_modules(tmp_path):
    bad = "Button(stylesheets=[CSS])\n"
    for rel in ("ui/tokens.py", "dist/built.py", "ui/widget.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(bad)
    assert {f.path for f in scan(tmp_path)} == {"ui/widget.py"}


def test_allowlist_text_is_ruff_formatted_python():
    findings = scan_text("Button(stylesheets=[CSS])\nBox(sx={'bgcolor': 1})", "ui/example.py")
    text = allowlist_text(findings)
    assert '"ui/example.py": 1,' in text
    namespace = {}
    exec(text, namespace)
    assert namespace["STYLESHEETS"] == {"ui/example.py": 1}
    assert namespace["STYLES"] == {} and namespace["SX"] == {"ui/example.py": 1}
