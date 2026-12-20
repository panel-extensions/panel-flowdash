"""panel-flowdash: Dataflow and draggable grid based dashboard editor for Panel."""

import importlib.metadata
import warnings

import panel as pn
import param

# Importing panel.ui selects MaterialUIDesign, which changes default margins.
# Keep FlowDash's MaterialDesign without overriding a host's choice. Panel scopes
# config assignments to the current session, so set the global default separately.
_global_design = param.Parameterized.__getattribute__(pn.config, "design")
if pn.state.curdoc is not None and pn.config.design is None:
    pn.config.design = pn.ui.MaterialDesign
if _global_design is None or _global_design is pn.ui.MaterialDesign:
    param.Parameterized.__setattr__(pn.config, "design", pn.ui.MaterialDesign)

from panel_flowdash._deprecated import warn_deprecated
from panel_flowdash.asset_store import (
    AssetConflictError,
    AssetEdge,
    AssetItem,
    AssetModel,
    AssetStore,
    AssetStoreError,
    BaseAssetStore,
    MemoryAssetStore,
)
from panel_flowdash.auth import (
    AuthConfig,
    EntraGraphConfig,
    Identity,
    Permission,
    can_administer,
    can_edit,
    is_authorized,
    resolve_identity,
)
from panel_flowdash.component_library import normalize_components
from panel_flowdash.component_spec import (
    ComponentSpec,
    ConfigField,
    InputPort,
    OutputPort,
    Upstream,
    build_component_spec,
    build_component_specs,
)
from panel_flowdash.config_check import CheckDiagnostic, CheckWarning
from panel_flowdash.config_choices import Choices, columns_of
from panel_flowdash.dataflow_engine import DataflowGraph, build_node_state_class
from panel_flowdash.editor import (
    FlowDash,
    PlacementReason,
    current_dashboard,
    current_node_id,
    dashboard_context,
    placement_context,
    using_dashboard,
)
from panel_flowdash.geometry import Box, Circle, Polygon, simplify_lasso
from panel_flowdash.global_filters import FilterTarget, SelectionTarget, request_filters
from panel_flowdash.home import DataAction, DataChip, Suggestion
from panel_flowdash.json_store import JSONFolderAssetStore
from panel_flowdash.node_actions import (
    NodeAction,
    NodeActionContext,
    NodeActionOps,
    Provenance,
    register_node_action,
    unregister_node_action,
)
from panel_flowdash.object_store import ObjectAssetStore
from panel_flowdash.parameters import (
    ContractContext,
    ContractError,
    ContractProblem,
    DashboardParameter,
    ParameterContract,
    ParameterError,
)
from panel_flowdash.port_types import (
    Converter,
    conversion,
    convert_value,
    normalize_port_type,
    port_type_color,
    port_types_compatible,
    register_converter,
    register_port_type,
)
from panel_flowdash.queryable import (
    ColumnMeta,
    LazyQueryable,
    NarwhalsQueryable,
    Predicate,
    Queryable,
    UnappliedFilter,
    XarrayQueryable,
    as_queryable,
    is_queryable,
    queryable_aggregate,
    queryable_frame,
    register_queryable_adapter,
)
from panel_flowdash.registry import (
    PanelAppMetadata,
    Registration,
    RegistryEntry,
    panel_app,
    register,
)
from panel_flowdash.request_identity import RequestIdentityResolver
from panel_flowdash.routing_store import RoutingAssetStore
from panel_flowdash.selection import (
    SELECTION_TYPE,
    Selection,
    SelectionLink,
    from_geometry,
    from_holoviews,
    from_vega,
    link_selection,
)
from panel_flowdash.session_state import build_session_state_class, check_requirements
from panel_flowdash.settings import DashboardSettings
from panel_flowdash.sidebar import (
    BreadcrumbItem,
    BreadcrumbSegment,
    SidebarAction,
    SidebarContext,
    SidebarItem,
    SidebarSection,
)
from panel_flowdash.spec_settings import SpecSetting
from panel_flowdash.transforms import Transform
from panel_flowdash.turns import AssetTurn, agent_edits
from panel_flowdash.ui.node_preview import PreviewCaller, preview_context, preview_off_loop
from panel_flowdash.ui.tile import VIEW_HEADING_CLASS, VIEW_HEADING_STYLESHEET
from panel_flowdash.views import (
    GRID_SETTINGS,
    TABLE_SETTINGS,
    TOP_CATEGORIES,
    VEGA_LITE_SETTINGS,
    DeckGL,
    Grid,
    SpecView,
    Table,
    VegaLite,
    bars_drawn,
    chart_notes,
    check_deckgl,
    check_grid,
    check_table,
    check_vegalite,
    deckgl_default,
    derived_title,
    drawn_chart,
    field_column,
    grid_default,
    optional_extension_views,
    register_chart_design_hook,
    register_optional_view,
    responsive_spec,
    tabulator_options,
    themed_spec,
    vega_field,
    vega_lite_default,
)

_OLD_NAMES = {"DashboardModel": "AssetModel", "DashboardStore": "AssetStore"}


def __getattr__(name: str) -> object:
    if name in _OLD_NAMES:
        warn_deprecated(f"panel_flowdash.{name}", f"panel_flowdash.{_OLD_NAMES[name]}")
        return globals()[_OLD_NAMES[name]]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


try:
    __version__ = importlib.metadata.version(__name__)
except importlib.metadata.PackageNotFoundError as e:  # pragma: no cover
    warnings.warn(f"Could not determine version of {__name__}\n{e!s}", stacklevel=2)
    __version__ = "unknown"

__all__: list[str] = [
    "GRID_SETTINGS",
    "SELECTION_TYPE",
    "TABLE_SETTINGS",
    "TOP_CATEGORIES",
    "VEGA_LITE_SETTINGS",
    "VIEW_HEADING_CLASS",
    "VIEW_HEADING_STYLESHEET",
    "AssetConflictError",
    "AssetEdge",
    "AssetItem",
    "AssetModel",
    "AssetStore",
    "AssetStoreError",
    "AssetTurn",
    "AuthConfig",
    "BaseAssetStore",
    "Box",
    "BreadcrumbItem",
    "BreadcrumbSegment",
    "CheckDiagnostic",
    "CheckWarning",
    "Choices",
    "Circle",
    "ColumnMeta",
    "ComponentSpec",
    "ConfigField",
    "ContractContext",
    "ContractError",
    "ContractProblem",
    "Converter",
    "DashboardParameter",
    "DashboardSettings",
    "DataAction",
    "DataChip",
    "DataflowGraph",
    "DeckGL",
    "EntraGraphConfig",
    "FilterTarget",
    "FlowDash",
    "Grid",
    "Identity",
    "InputPort",
    "JSONFolderAssetStore",
    "LazyQueryable",
    "MemoryAssetStore",
    "NarwhalsQueryable",
    "NodeAction",
    "NodeActionContext",
    "NodeActionOps",
    "ObjectAssetStore",
    "OutputPort",
    "PanelAppMetadata",
    "ParameterContract",
    "ParameterError",
    "Permission",
    "PlacementReason",
    "Polygon",
    "Predicate",
    "PreviewCaller",
    "Provenance",
    "Queryable",
    "Registration",
    "RegistryEntry",
    "RequestIdentityResolver",
    "RoutingAssetStore",
    "Selection",
    "SelectionLink",
    "SelectionTarget",
    "SidebarAction",
    "SidebarContext",
    "SidebarItem",
    "SidebarSection",
    "SpecSetting",
    "SpecView",
    "Suggestion",
    "Table",
    "Transform",
    "UnappliedFilter",
    "Upstream",
    "VegaLite",
    "XarrayQueryable",
    "__version__",
    "agent_edits",
    "as_queryable",
    "bars_drawn",
    "build_component_spec",
    "build_component_specs",
    "build_node_state_class",
    "build_session_state_class",
    "can_administer",
    "can_edit",
    "chart_notes",
    "check_deckgl",
    "check_grid",
    "check_requirements",
    "check_table",
    "check_vegalite",
    "columns_of",
    "conversion",
    "convert_value",
    "current_dashboard",
    "current_node_id",
    "dashboard_context",
    "deckgl_default",
    "derived_title",
    "drawn_chart",
    "field_column",
    "from_geometry",
    "from_holoviews",
    "from_vega",
    "grid_default",
    "is_authorized",
    "is_queryable",
    "link_selection",
    "normalize_components",
    "normalize_port_type",
    "optional_extension_views",
    "panel_app",
    "placement_context",
    "port_type_color",
    "port_types_compatible",
    "preview_context",
    "preview_off_loop",
    "queryable_aggregate",
    "queryable_frame",
    "register",
    "register_chart_design_hook",
    "register_converter",
    "register_node_action",
    "register_optional_view",
    "register_port_type",
    "register_queryable_adapter",
    "request_filters",
    "resolve_identity",
    "responsive_spec",
    "simplify_lasso",
    "tabulator_options",
    "themed_spec",
    "unregister_node_action",
    "using_dashboard",
    "vega_field",
    "vega_lite_default",
]
