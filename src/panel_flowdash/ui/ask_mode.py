"""Scope and mode controls shared by the Explore feed and the Ask drawer."""

import panel as pn

from panel_flowdash.asset_store import REPORT_KIND


def ask_mode_bar(editor, *, editing: bool):
    """Keep the scope visible when Ask switches between scratch answers and live edits."""
    current = "Edit" if editing else "Explore"
    scope = pn.ui.Typography(
        pn.bind(
            lambda asset: (
                "This report" if asset and asset.kind == REPORT_KIND else "This dashboard"
            ),
            editor.param.dashboard,
        ),
        variant="body2",
        margin=0,
        align="center",
        sx={"whiteSpace": "nowrap"},
    )
    modes = pn.ui.RadioButtonGroup(
        options=["Explore", "Edit"],
        value=current,
        size="small",
        margin=0,
        color="primary",
        variant="outlined",
        visible=editor.param.read_only.rx.not_(),
        sx={"& button": {"textTransform": "none", "py": 0.5, "px": 1}},
    )

    def switch(mode):
        if not mode or mode == current:
            return
        modes.value = current
        editor.request_ask_mode(mode)

    pn.bind(switch, modes.param.value, watch=True)
    return pn.ui.Row(
        scope,
        pn.layout.HSpacer(),
        modes,
        pn.ui.Chip(
            label="Explore · Read-only", size="small", visible=editor.param.read_only, margin=0
        ),
        sizing_mode="stretch_width",
        margin=0,
        css_classes=["fd-ask-mode"],
        sx={
            "alignItems": "center",
            "px": 2,
            "py": 1,
            "borderBottom": "1px solid",
            "borderColor": "divider",
        },
    )
