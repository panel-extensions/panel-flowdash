import re

from panel_flowdash import AssetEdge, AssetItem, MemoryAssetStore
from panel_flowdash.auth import resolve_identity

VIEW_ACTIONS = [
    "Ask",
    "Edit",
    "Refresh now",
    "Update automatically",
    "More actions",
]


EDIT_ACTIONS = [
    "Dataflow",
    "Layout",
    "Show the dataflow beside",
    "Settings",
    "Share",
    "More actions",
    "Discard",
    "Save",
    "Done",
]


TOP_BAR = ["Search", "Toggle theme"]


LONG_TITLE = "Texas Wind Fleet Commissioning and Capacity Review"


# The element actually hit at the centre of a box, through the shadow roots
# Panel renders into, and whether it belongs to the given element. A disabled
# button takes no pointer events, so it takes them for the check.
_HITS_ITSELF = """
(el) => {
  const pointerEvents = el.style.pointerEvents
  el.style.pointerEvents = "auto"
  const r = el.getBoundingClientRect()
  const x = r.x + r.width / 2, y = r.y + r.height / 2
  let hit = document.elementFromPoint(x, y)
  while (hit && hit.shadowRoot) {
    const inner = hit.shadowRoot.elementFromPoint(x, y)
    if (!inner || inner === hit) break
    hit = inner
  }
  el.style.pointerEvents = pointerEvents
  for (let node = hit; node; node = node.parentNode || node.host) {
    if (node === el) return true
  }
  return false
}
"""


def _store(title=LONG_TITLE):
    store = MemoryAssetStore()
    model = store.create_asset(resolve_identity().user, title)
    model.items = [
        AssetItem(instance_id="picker", component_id="Test/picker", x=0, y=0),
        AssetItem(instance_id="wired", component_id="Test/chart", x=300, y=0),
        AssetItem(instance_id="waiting", component_id="Test/chart", x=300, y=200),
    ]
    model.edges = [AssetEdge("picker", "picked", "wired", "unit")]
    model.settings = {"refresh_enabled": True}
    store.save_asset(model)
    return store, model.asset_id


def _button(page, name):
    pattern = re.compile(rf"(^|\s){re.escape(name)}\b")
    return page.get_by_role("button", name=pattern).filter(visible=True).first
