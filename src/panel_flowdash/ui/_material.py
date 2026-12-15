"""Material UI names that Panel 1.12 does not re-export from panel.ui."""

# TODO: Use pn.ui.Reveal once Panel re-exports it.
from panel_material_ui import Reveal  # noqa: TID251

# panel.ui does not expose where pmui's own bundle is served from.
from panel_material_ui.base import CDN_DIST  # noqa: TID251

# panel.ui exposes Table but not the list of cell kinds defined alongside it.
from panel_material_ui.pane.table import KINDS  # noqa: TID251

__all__ = ["CDN_DIST", "KINDS", "Reveal"]
