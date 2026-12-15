"""Values outside the design token scales that stay on purpose.

``tests/test_design_tokens_lint.py`` allows these and nothing else. Entries are
keyed by category, file (relative to ``src/panel_flowdash``) and declaration,
with how many times that declaration appears in the file; the test fails when
a file has more than its count (a new value off the scale) or fewer (the entry
is stale: lower or remove it). ``python tests/_design_lint.py`` lists each
finding with its line.

Each entry is an exception with its reason: a miniature or chart geometry
below the scales, a value mirrored from another package, or an offset tied to
another component's size. Never add an entry for new code: use the tokens in
``panel_flowdash.ui.tokens``.
"""

# Font sizes in px, or in rem off the type scale (TYPE).
FONT_SIZE = {
    "css/admin-theme.css": {
        # The Theme section's preview is a miniature of the app, below the scale.
        "font-size: 8px": 1,
        "font-size: 9px": 1,
    },
    "css/chart-preview.css": {
        # The chart thumbnail's axis labels, sized to fit its tick spacing in 112 px.
        "font-size: 9.5px": 1,
    },
}

# Page and column widths other than WIDTH's reading (960) and wide (1280).
PAGE_WIDTH = {}

# Radii other than RADIUS's sm (4), md (8), lg (12) and full, or 50 %.
RADIUS = {
    "css/admin-theme.css": {
        # The Theme preview's rail icons, a miniature of the app.
        "border-radius: 2px": 1,
    },
}

# Spacing off the 4 px scale (SPACE), in CSS, sx and Panel margins.
SPACING = {
    "app.py": {
        # The icon-only assistant toggle keeps panel-agents' .pa-toggle padding,
        # so it is as tall as the labelled toggle.
        "padding: 6px": 1,
    },
    "ui/dashboard_bar.py": {
        # The toggle groups and the Ask toggle match the outlined buttons' height.
        "py: 6px": 2,
        # Overlaps the 1 px borders of the refresh button and its period menu.
        "ml: -1px": 1,
    },
    "ui/global_filters.py": {
        # The filters keep panel-material-ui's 10 px horizontal widget margin,
        # so they space like the other controls in the row.
        "margin=(10, 10)": 3,
        "margin=(5, 10)": 1,
    },
    "css/inspect-reserve.css": {
        # Reserve the width of the open inspection sheet.
        "padding-right: 420px": 1,
    },
    "css/grid-edit.css": {
        # The drag grip's box fits 3 x 2 cells of its 6 px dot pattern.
        "padding: 2px 9px": 1,
    },
    "ui/number_widgets.py": {
        # Lines the colour picker up under the colour select: past the 120 px
        # limit field and its gap, clear of the 36 px remove button.
        "margin=(0, 36, 8, 128)": 1,
    },
    "css/report-block.css": {
        # The block handle sits in the left margin: a 30 px small IconButton
        # plus the row's 8 px gap.
        "margin-left: -38px !important": 1,
    },
    "css/report-resize.css": {
        # Half the 20 px resize row, centring it on the block's bottom edge.
        "margin-top: -10px !important": 1,
    },
    "ui/report_view.py": {
        # The controls hint takes the widgets' 5 px vertical margin.
        "margin=(5, 8)": 1,
    },
    "ui/settings_dialog.py": {
        # Captions, pills, switches and buttons line up with the dialog's inputs,
        # which keep panel-material-ui's default (5, 10) margin.
        "margin=(0, 10)": 5,
        "margin=(0, 10, 4, 10)": 1,
        "margin=(10, 10)": 1,
        "margin=(10, 10, 0, 10)": 1,
        "margin=(4, 10)": 1,
        "margin=(4, 12, 4, 10)": 1,
        "margin=(8, 10)": 1,
    },
}

# Viewport breakpoints off BREAKPOINTS: none left.
BREAKPOINT = {}

ALLOWED = {
    "breakpoint": BREAKPOINT,
    "font-size": FONT_SIZE,
    "page-width": PAGE_WIDTH,
    "radius": RADIUS,
    "spacing": SPACING,
}
