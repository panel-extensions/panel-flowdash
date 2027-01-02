"""A control owns its look: call sites pick a variant or a size, and only layout goes on a parent.

A missing look is a new variant on the shared component in ``panel_flowdash.ui``,
not a ``stylesheets=``, a look in ``styles=`` or a look in ``sx=`` at the call site.
The sites that predate the guard are counted in ``tests/restyle_allowlist.py``.
"""

import pytest

from tests._restyle_lint import EXEMPT_FILES, SRC, counts, is_layout_key, scan, scan_text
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
        if found[key] < n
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
