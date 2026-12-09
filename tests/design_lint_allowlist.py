"""Values outside the design token scales that were in the source before the guard.

``tests/test_design_tokens_lint.py`` allows these and nothing else. Entries are
keyed by category, file (relative to ``src/panel_flowdash``) and declaration,
with how many times that declaration appears in the file; the test fails when
a file has more than its count (a new value off the scale) or fewer (the entry
is stale: lower or remove it). ``python tests/_design_lint.py`` lists each
finding with its line.

Most entries wait for the design system's sweep (step 5 of the rollout in the
design-system proposal), which moves each module onto the scales; take a
module's entries out in the PR that sweeps it. Never add an entry for new code:
use the tokens in ``panel_flowdash.ui.tokens`` instead.
"""

# Font sizes in px, or in rem off the type scale (TYPE). The sweep moves them to
# the TYPE steps in rem; px icon sizes (fontSize: 18, 20) become the type steps
# or MUI's icon sizes.
FONT_SIZE = {
    "admin/sections.py": {
        "font-size: 8px": 1,
        "font-size: 9px": 1,
    },
    "gate_nodes.py": {
        "font-size: 18px": 1,
    },
    "ui/add_to_picker.jsx": {
        "fontSize: 14": 1,
        "fontSize: 20": 1,
    },
    "ui/answer_card.jsx": {
        "fontSize: 20": 7,
    },
    "ui/approval.py": {
        "font-size: 0.8rem": 2,
        "font-size: 16px": 1,
    },
    "ui/asset_browser.jsx": {
        "fontSize: 10": 1,
        "fontSize: 11": 4,
        "fontSize: 12": 5,
        "fontSize: 13": 1,
        "fontSize: 14": 3,
        "fontSize: 15": 1,
        "fontSize: 18": 2,
        "fontSize: 20": 1,
        "fontSize: 28": 2,
    },
    "ui/choice_group.py": {
        "font-size: 13px": 1,
        "font-size: 15px": 1,
        "font-size: 22px": 1,
    },
    "ui/code_field.py": {
        "font-size: 11.5px": 1,
        "font-size: 11px": 1,
        "font-size: 12px": 2,
        "font-size: 15px": 1,
    },
    "ui/code_panel.py": {
        "font-size: 12px": 3,
        "font-size: 13px": 1,
        "font-size: 14px": 1,
        "font-size: 16px": 1,
        "font-size: 18px": 1,
    },
    "ui/command_palette.js": {
        "font-size: 0.9375rem": 3,
        "font-size: 1.125rem": 2,
        "font-size: 20px": 2,
    },
    "ui/controls_bar.py": {
        "font-size: 18px": 1,
    },
    "ui/dashboard_bar.py": {
        "font-size: 20px !important": 1,
    },
    "ui/gallery_browser.jsx": {
        "fontSize: 12": 4,
        "fontSize: 13": 2,
        "fontSize: 15": 1,
        "fontSize: 16": 1,
        "fontSize: 18": 1,
        "fontSize: 20": 1,
        "fontSize: 22": 1,
        "fontSize: 36": 1,
    },
    "ui/input_rows.jsx": {
        "fontSize: 0.78125rem": 1,
        "fontSize: 16": 1,
        "fontSize: 18": 1,
        "fontSize: 20": 1,
    },
    "ui/input_rows.py": {
        "font-size: 11.5px": 1,
        "font-size: 11px": 2,
        "font-size: 14px": 1,
    },
    "ui/inspector.py": {
        "font-size: 11.5px": 1,
        "font-size: 12px": 4,
        "font-size: 13px": 1,
        "font-size: 20px": 2,
        "fontSize: 0.84375rem": 1,
    },
    "ui/issue_list.jsx": {
        "fontSize: 18": 1,
    },
    "ui/launcher.py": {
        "font-size: 12px": 3,
        "font-size: 13px": 1,
        "font-size: 14px": 2,
        "font-size: 16px": 1,
        "font-size: 18px": 1,
        "font-size: 28px": 2,
    },
    "ui/layout_panel.py": {
        "font-size: 18px": 1,
    },
    "ui/lineage.py": {
        "font-size: 18px": 1,
    },
    "ui/node_preview.py": {
        # The chart thumbnail's axis labels, sized to fit its tick spacing in 112 px.
        "font-size: 9.5px": 1,
    },
    "ui/palette.py": {
        "fontSize: 1.125rem": 2,
    },
    "ui/report_view.py": {
        "font-size: 0.9em": 2,
        "font-size: 11px": 1,
        "font-size: 12px": 1,
        "font-size: 13px": 1,
        "font-size: 14px": 1,
        "font-size: 16px": 1,
        "font-size: 22px": 1,
    },
    "ui/shell.py": {
        "fontSize: 0.9375rem": 1,
    },
    "ui/source_chip.py": {
        "fontSize: 16px": 1,
    },
    "ui/spec_field.py": {
        "font-size: 12px": 2,
        "font-size: 13px": 1,
    },
    "ui/states.py": {
        "font-size: 14px": 1,
        "font-size: 18px": 1,
        "fontSize: 32px": 1,
    },
    "ui/status_bar.py": {
        "font-size: 11px": 1,
        "font-size: 12px": 1,
    },
    "ui/step_list.jsx": {
        "font-size: 0.8rem": 1,
        "font-size: 18px": 1,
        "font-size: 20px": 2,
        "font-size: 24px": 1,
    },
    "ui/template_picker.py": {
        "font-size: 13px": 1,
    },
    "ui/tile.jsx": {
        "fontSize: 10": 1,
        "fontSize: 18": 2,
        "fontSize: 20": 4,
    },
    "ui/warning_note.py": {
        "font-size: 12px": 1,
        "font-size: 13px": 1,
        "font-size: 18px": 1,
    },
}

# Page and column widths other than WIDTH's reading (960) and wide (1280).
PAGE_WIDTH = {
    "ui/launcher.py": {
        # A launcher's empty state (first steps and templates), centred in the
        # page column.
        "max-width: 880px": 1,
    },
}

# Radii other than RADIUS's sm (4), md (8), lg (12) and full, or 50 %.
RADIUS = {
    "admin/sections.py": {
        "border-radius: 2px": 1,
    },
    "tool_node.py": {
        "border-radius: 6px": 1,
    },
    "ui/answer_card.jsx": {
        "borderRadius: 6px !important": 1,
    },
    "ui/approval.py": {
        "border-radius: 16px": 1,
        "border-radius: 6px": 1,
    },
    "ui/asset_browser.jsx": {
        "borderRadius: 11": 2,
        "borderRadius: 6px": 1,
        "borderRadius: 6px 6px 0 0": 1,
    },
    "ui/choice_group.py": {
        "border-radius: 6px": 1,
    },
    "ui/command_palette.js": {
        "border-radius: 16px": 1,
        "border-radius: 20px": 1,
    },
    "ui/dock_handle.py": {
        "border-radius: 2px": 1,
    },
    "ui/gallery_browser.jsx": {
        "borderRadius: 10px": 1,
        "borderRadius: 5": 1,
    },
    "ui/health_popover.py": {
        "borderRadius: 14px": 1,
    },
    "ui/input_rows.py": {
        "border-radius: 10px": 1,
    },
    "ui/inspector.py": {
        "border-radius: 6px": 2,
    },
    "ui/launcher.py": {
        "border-radius: 10px": 1,
        "border-radius: 6px": 1,
    },
    "ui/palette.py": {
        "borderRadius: 0.5": 1,
    },
    "ui/report_editing.py": {
        "borderRadius: 2px": 1,
    },
    "ui/report_view.py": {
        "border-radius: 10px": 1,
        "border-radius: 16px": 1,
        "border-radius: 3px": 1,
        "borderRadius: 10px": 1,
        "borderRadius: 16px": 1,
    },
    "ui/states.py": {
        "borderRadius: 20px": 1,
    },
    "ui/step_list.jsx": {
        "border-radius: 10px": 3,
        "border-radius: 3px 3px 0 0": 1,
        "border-radius: 6px": 2,
    },
    "ui/tile_drag.js": {
        "borderRadius: 2px": 1,
        "borderRadius: 6px": 1,
    },
}

# Spacing off the 4 px scale (SPACE), in CSS, sx and Panel margins: mostly
# 6, 10, 14 and 20 px. The sweep moves them to SPACE steps with m() and px().
SPACING = {
    "agent/starters.py": {
        "margin=(0, 0, 6, 0)": 1,
        "padding: 10px 12px 2px 12px": 1,
        "py: 5px": 1,
    },
    "app.py": {
        "margin=(5, 2)": 2,
        "padding: 6px": 1,
    },
    "gate_nodes.py": {
        "gap: 6px": 2,
        "margin=(6, 0, 0, 0)": 1,
    },
    "selection.py": {
        "margin=(5, 10)": 1,
    },
    "tool_node.py": {
        "padding: 1px 0": 1,
        "padding: 6px 10px": 1,
    },
    "ui/answer_card.jsx": {
        "ml: -6px": 1,
        "px: 0.75": 1,
    },
    "ui/answer_card.py": {
        "margin=(6, 8, 6, 0)": 1,
        "padding: 12px 14px": 1,
    },
    "ui/approval.py": {
        "gap: 6px": 1,
        "padding: 2px 10px": 1,
    },
    "ui/asset_browser.jsx": {
        "gap: 6px": 3,
        "marginTop: 34px": 1,
        "padding: 0 10px": 1,
        "padding: 12px 14px": 1,
        "padding: 12px 48px 14px 16px": 1,
        "padding: 12px 56px 12px 16px": 1,
        "padding: 36px 14px 0": 1,
        "padding: 3px": 1,
        "padding: 4px 10px": 1,
        "py: 10px": 1,
    },
    "ui/chat_dashboards.py": {
        "margin=(0, 10)": 2,
        "margin=(0, 10, 8, 10)": 1,
        "margin=(8, 10, 0, 10)": 1,
    },
    "ui/chat_steps.py": {
        "margin-top: 20px !important": 1,
        "padding-top: 20px": 1,
    },
    "ui/choice_group.py": {
        "gap: 14px": 1,
        "margin-top: 1px": 1,
        "padding: 10px 12px": 1,
    },
    "ui/code_field.py": {
        "gap: 6px": 1,
        "padding-right: 10px": 2,
        "padding: 0 10px 4px": 1,
        "padding: 6px 0 6px": 1,
        "pl: 10px": 1,
    },
    "ui/code_field_ace_tools.js": {
        "padding: 6px 10px": 1,
    },
    "ui/code_panel.py": {
        "gap: 10px": 1,
        "px: 10px": 3,
        "py: 1px": 5,
    },
    "ui/command_palette.js": {
        "gap: 10px": 1,
        "gap: 14px": 1,
        "gap: 6px 16px": 1,
        "margin-top: 20px": 1,
        "padding: 0 8px 0 14px": 1,
        "padding: 10px 16px": 1,
        "padding: 12px 12px 6px": 1,
        "padding: 14px 16px": 1,
        "padding: 3px 6px": 2,
        "padding: 5px 0": 1,
        "padding: 72px 16px 16px": 1,
    },
    "ui/comments.py": {
        "gap: 6px": 2,
        "margin=(0, 0, 0, -6)": 2,
        "px: 6px": 1,
    },
    "ui/controls_bar.py": {
        "margin=(0, 0, 6, 10)": 1,
    },
    "ui/dashboard_bar.py": {
        "gap: 6px": 1,
        "gap: 6px 16px": 1,
        "ml: -1px": 1,
        "mr: 6px": 1,
        "padding: 6px 16px": 1,
        "px: 0.75": 2,
        "py: 6px": 2,
    },
    "ui/gallery_browser.jsx": {
        "gap: 6px": 1,
        "marginTop: 10px": 1,
        "mb: 20px": 2,
        "padding: 0 6px": 1,
        "padding: 0 8px 6px 0": 1,
        "padding: 12px 16px 14px": 1,
        "padding: 16px 20px": 1,
        "padding: 24px 0 64px": 1,
        "paddingTop: 20": 1,
    },
    "ui/global_filters.py": {
        "margin=(10, 10)": 3,
        "margin=(5, 10)": 1,
    },
    "ui/health_popover.py": {
        "gap: 6px": 1,
        "px: 10px": 1,
    },
    "ui/input_rows.jsx": {
        "gap: 6px": 1,
        "marginTop: 3px": 1,
        "mt: 3px": 1,
        "mt: 6px": 1,
        "mx: 10px": 1,
        "p: 5px": 1,
    },
    "ui/input_rows.py": {
        "gap: 5px": 1,
        "padding: 0 7px": 1,
    },
    "ui/inspect_sheet.py": {
        "margin=(0, 0, 6, 0)": 1,
        "margin=(0, 6, 6, 0)": 2,
        "padding: 6px 10px": 1,
    },
    "ui/inspector.py": {
        "margin=(0 if index == 0 else 20, 0, 2, 0)": 1,
        "margin=(0, 0, 6, 0)": 2,
        "margin=(0, 14, 8, 14)": 1,
        "margin=(12, 14, 16, 14)": 6,
        "margin=(18, 0, 0, 0)": 1,
        "margin=(6, 0, 0, 0)": 1,
        "mr: 14px": 1,
        "padding-left: 18px": 1,
        "padding: 0 14px 8px 40px": 1,
        "padding: 1px 8px 1px 0": 1,
        "padding: 3px 10px": 1,
        "padding: 6px": 1,
        "pl: 14px": 1,
        "py: 6px": 1,
    },
    "ui/issue_banner.py": {
        "columnGap: 6px": 1,
        "py: 7px": 1,
    },
    "ui/issue_list.jsx": {
        "mb: 6px": 2,
    },
    "ui/launcher.py": {
        "gap: 14px": 1,
        "gap: 6px": 1,
        "margin-top: 10px": 1,
        "margin-top: 6px": 1,
        "margin=(40, 0, 12, 0)": 1,
        "margin=(8, 18, 18, 18)": 1,
        "padding-bottom: 64px": 1,
        "padding: 12px 14px 0": 1,
        "padding: 14px 16px": 1,
        "padding: 18px 18px 4px": 1,
        "padding: 3px": 1,
        "padding: 4px 14px 14px": 1,
    },
    "ui/layout_panel.py": {
        "margin=(2, 10, 0, 0)": 1,
        "padding: 2px 9px": 1,
    },
    "ui/lineage.py": {
        "margin-top: 10px": 1,
        "margin-top: 6px": 1,
    },
    "ui/number_widgets.py": {
        "margin=(0, 36, 8, 128)": 1,
    },
    "ui/palette.py": {
        "gap: 1.25": 1,
        "mr: 1.25": 1,
        "pl: 1.25": 1,
        "px: 0.75": 1,
    },
    "ui/pipeline.py": {
        "gap: 6px": 1,
        "px: 10px": 1,
    },
    "ui/report_editing.py": {
        "margin=(0, 0, 6, 0)": 1,
        "padding: 10px 12px": 1,
    },
    "ui/report_view.py": {
        "gap: 28px": 2,
        "gap: 4px 10px": 1,
        "gap: 6px": 1,
        "gap: int = 14": 1,
        "margin-left: -38px !important": 1,
        "margin-top: -10px !important": 1,
        "margin=(0, 0, 6, 0)": 1,
        "margin=(5, 8)": 1,
        "padding: 0 0 40px": 1,
        "padding: 0 6px": 1,
        "padding: 0 7px": 1,
        "padding: 10px 16px": 1,
        "padding: 1px 5px": 1,
        "padding: 8px 16px 8px 13px": 1,
        "padding: 8px 24px 4px 22px": 1,
    },
    "ui/settings_dialog.py": {
        "margin=(0, 10)": 5,
        "margin=(0, 10, 4, 10)": 1,
        "margin=(0, 22)": 1,
        "margin=(10, 10)": 1,
        "margin=(10, 10, 0, 10)": 1,
        "margin=(4, 10)": 1,
        "margin=(4, 12, 4, 10)": 1,
        "margin=(8, 10)": 1,
    },
    "ui/shell.py": {
        "pr: 28px": 1,
    },
    "ui/spec_field.py": {
        "margin=(0, 0, 6, 0)": 1,
        "margin=(1, 0)": 1,
        "margin=(10 if objects else 2, 0, 2, 0)": 1,
        "margin=(10, 0, 0, 0)": 1,
        "margin=(3, 0)": 1,
        "margin=(6, 0, 0, 0)": 1,
        "px: 0.75": 1,
    },
    "ui/states.py": {
        "gap: 10px": 1,
        "margin=(12, 12, 10, 12)": 1,
        "margin=(20, 0, 0, 0)": 2,
        "margin=(72, 16, 32, 16)": 1,
        "padding-left: 20px": 1,
        "padding-left: 28px": 1,
    },
    "ui/status_bar.py": {
        "margin=(0, 4, 0, 6)": 1,
        "padding: 0 5px": 1,
        "px: 6px": 1,
    },
    "ui/step_list.jsx": {
        "gap: 14px": 1,
        "margin-left: 3px": 1,
        "margin-top: 10px": 1,
        "margin-top: 14px": 1,
        "margin: 6px 0 0": 1,
        "padding-right: 36px": 1,
        "padding: 10px 36px 10px 12px": 1,
        "padding: 14px 16px 16px": 1,
        "padding: 4px 14px 8px 10px": 1,
        "padding: 6px 0": 1,
    },
    "ui/tile.jsx": {
        "gap: 6px": 1,
        "px: 3px": 1,
    },
    "ui/tile.py": {
        "gap: 6px": 1,
    },
    "ui/tile_drag.js": {
        "padding: 4px 10px": 1,
        "padding: 6px 12px": 1,
    },
    "ui/transform_offer.py": {
        "margin=(0, 10, 8, 10)": 1,
        "margin=(4, 10, 0, 10)": 1,
    },
    "ui/warning_note.py": {
        "padding: 0 3px": 1,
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
