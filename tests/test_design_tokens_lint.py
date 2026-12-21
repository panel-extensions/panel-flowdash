"""Every font size, radius, spacing value, breakpoint and page width in the source is on the token scales.

The values that predate the guard are listed in ``tests/design_lint_allowlist.py``.
"""

from collections import Counter

import pytest

from tests._design_lint import counts, scan, scan_text
from tests.design_lint_allowlist import ALLOWED


def _allowed() -> Counter:
    return Counter(
        {
            (category, path, declaration): n
            for category, files in ALLOWED.items()
            for path, declarations in files.items()
            for declaration, n in declarations.items()
        }
    )


@pytest.fixture(scope="module")
def findings():
    return scan()


def test_no_new_values_off_the_token_scales(findings):
    found, allowed = counts(findings), _allowed()
    new = {key for key, n in found.items() if n > allowed[key]}
    lines = [
        f"  {finding}"
        + ("" if allowed[key] == 0 else f" (allowed {allowed[key]}, found {found[key]})")
        for finding in findings
        if (key := (finding.category, finding.path, finding.declaration)) in new
    ]
    assert not lines, (
        "Styling values off the design token scales; use the steps in "
        "panel_flowdash.ui.tokens (SPACE and m()/px(), RADIUS or --fd-radius-*, TYPE "
        "or --fd-text-*, BREAKPOINTS and below()/at_least(), page_column()):\n" + "\n".join(lines)
    )


def test_the_allowlist_has_no_stale_entries(findings):
    found, allowed = counts(findings), _allowed()
    stale = [
        f"  {category}: {path}: {declaration!r}: allowed {n}, found {found[key]}"
        for key, n in sorted(allowed.items())
        for category, path, declaration in [key]
        if found[key] < n
    ]
    assert not stale, (
        "Lower or remove these entries in tests/design_lint_allowlist.py, the values are gone:\n"
        + "\n".join(stale)
    )


def _found(text, path="ui/example.py"):
    return [(f.category, f.declaration) for f in scan_text(text, path)]


@pytest.mark.parametrize(
    "text",
    [
        'CSS = ":host { font-size: 0.8125rem; padding: 8px 12px; gap: 4px; border-radius: 8px; }"',
        'CSS = ":host { font-size: var(--fd-text-sm); padding: var(--fd-space-3); margin: 0 auto; }"',
        'CSS = ":host { border-radius: 50%; border-radius: var(--fd-radius-md); }"',
        'CSS = ":host { font-size: 0; }"',
        'sx = {"p": 1.5, "mt": 2, "gap": 0.5, "borderRadius": 1, "fontSize": "0.75rem"}',
        'sx = {"padding": "4px 8px", "maxWidth": "320px"}',
        "pn.Row(margin=(0, 8, 12, 0))",
        "pn.Row(margin=m(b=3))",
        "pn.Row(margin=0)",
        'CSS = "@media (max-width: 899.95px) { :host { display: none; } }"',
        'CSS = "@media (min-width: 1200px) { :host { display: none; } }"',
        'CSS = "@container fd-bar (max-width: 720px) { :host { display: none; } }"',
        'styles = {"max-width": "960px"}',
        "PHONE_BREAKPOINT = BREAKPOINTS['sm']",
        "SIDE_BREAKPOINT = 900",
        'PROSE = ".fd-prose h2 { margin: 1.2em 0 0.4em; }"',
        "x = 3  # padding: 7px",
        '"""Padding of 7px.\n\nmargin=(12, 14, 16, 14) is off the scale."""',
        "ICON = \"url(data:image/svg+xml;utf8,<svg style='font-size: 10px'></svg>)\"",
        '_UNITS = {"s": 1, "m": 60, "h": 3600}',
        'sx = {"p": px(3)}',
        'CSS = ":host { font-size: var(--fd-text-sm, 0.8125rem); padding: var(--fd-space-3, 12px); }"',
    ],
)
def test_values_on_the_scales_and_outside_code_pass(text):
    assert _found(text) == []


@pytest.mark.parametrize(
    "text, finding",
    [
        ('CSS = ":host { font-size: 12px; }"', ("font-size", "font-size: 12px")),
        ('CSS = ":host { font-size: 0.85rem; }"', ("font-size", "font-size: 0.85rem")),
        ('sx = {"fontSize": 18}', ("font-size", "fontSize: 18")),
        ('CSS = ":host { padding: 0 7px; }"', ("spacing", "padding: 0 7px")),
        ('CSS = ":host { gap: 6px; }"', ("spacing", "gap: 6px")),
        ('sx = {"p": 2.5}', ("spacing", "p: 2.5")),
        ('sx = {"pl": "21px"}', ("spacing", "pl: 21px")),
        ("pn.Row(margin=(12, 14, 16, 14))", ("spacing", "margin=(12, 14, 16, 14)")),
        ('CSS = ":host { border-radius: 6px; }"', ("radius", "border-radius: 6px")),
        ('sx = {"borderRadius": "10px"}', ("radius", "borderRadius: 10px")),
        ('CSS = "@media (max-width: 768px) { }"', ("breakpoint", "max-width: 768px")),
        ("NARROW_BREAKPOINT = 1024", ("breakpoint", "NARROW_BREAKPOINT = 1024")),
        ('styles = {"max-width": "820px"}', ("page-width", "max-width: 820px")),
        ("pn.Column(max_width=800)", ("page-width", "max_width=800")),
        (
            'CSS = ":host { font-size: var(--fd-text-sm, 13px); }"',
            ("font-size", "font-size: var(--fd-text-sm, 13px)"),
        ),
        (
            'CSS = ":host { padding: var(--fd-space-3, 12px) var(--fd-space-2, 7px); }"',
            ("spacing", "padding: var(--fd-space-3, 12px) var(--fd-space-2, 7px)"),
        ),
    ],
)
def test_values_off_the_scales_are_found(text, finding):
    assert _found(text) == [finding]


def test_javascript_comments_are_skipped():
    text = "/* padding: 7px */\nconst a = 1 // gap: 6px\nconst url = 'https://x/y'; const s = {gap: 5}"
    assert _found(text, "ui/example.jsx") == [("spacing", "gap: 5")]


def test_bare_numbers_in_a_react_style_are_px():
    text = (
        "const a = <div style={{gap: 6, padding: 3, borderRadius: 2}} />\n"
        "const b = <div style={{gap: 8, padding: 4, borderRadius: 4}} />\n"
        "const c = <Box sx={{gap: 1.5, p: 2, borderRadius: 1}} />"
    )
    assert sorted(_found(text, "ui/example.jsx")) == [
        ("radius", "borderRadius: 2"),
        ("spacing", "gap: 6"),
        ("spacing", "padding: 3"),
    ]


def test_a_finding_names_its_category_once():
    (finding,) = scan_text('CSS = ":host { font-size: 18px; }"', "ui/example.py")
    assert str(finding) == "ui/example.py:1: [font-size] font-size: 18px"
