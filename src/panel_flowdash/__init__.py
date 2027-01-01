"""panel-flowdash: Dataflow and draggable grid based dashboard editor for Panel."""

import importlib
import importlib.metadata
import sys
import warnings
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from panel_flowdash._output_cache import cached_output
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
    from panel_flowdash.global_filters import (
        FilterTarget,
        QueryableFilterTarget,
        SelectionTarget,
        request_filters,
    )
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
        coerce_values,
        is_queryable,
        queryable_aggregate,
        queryable_frame,
        register_queryable_adapter,
        share_data,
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
        VEGA_LITE_SETTINGS,
        DeckGL,
        Grid,
        SpecView,
        Table,
        VegaLite,
        chart_notes,
        check_deckgl,
        check_grid,
        check_table,
        check_vegalite,
        deckgl_default,
        derived_title,
        drawn_chart,
        grid_default,
        optional_extension_views,
        register_chart_design_hook,
        register_optional_view,
        responsive_spec,
        tabulator_options,
        themed_spec,
        vega_lite_default,
    )

# Public names resolve on first access so that importing panel_flowdash, or any of
# its submodules (the CLI, a project's components), doesn't load the editor, the
# views, pandas and the agent stack up front.
_LAZY: dict[str, str] = {
    "AssetConflictError": "panel_flowdash.asset_store",
    "AssetEdge": "panel_flowdash.asset_store",
    "AssetItem": "panel_flowdash.asset_store",
    "AssetModel": "panel_flowdash.asset_store",
    "AssetStore": "panel_flowdash.asset_store",
    "AssetStoreError": "panel_flowdash.asset_store",
    "BaseAssetStore": "panel_flowdash.asset_store",
    "MemoryAssetStore": "panel_flowdash.asset_store",
    "AuthConfig": "panel_flowdash.auth",
    "EntraGraphConfig": "panel_flowdash.auth",
    "Identity": "panel_flowdash.auth",
    "Permission": "panel_flowdash.auth",
    "cached_output": "panel_flowdash._output_cache",
    "can_administer": "panel_flowdash.auth",
    "can_edit": "panel_flowdash.auth",
    "is_authorized": "panel_flowdash.auth",
    "resolve_identity": "panel_flowdash.auth",
    "normalize_components": "panel_flowdash.component_library",
    "ComponentSpec": "panel_flowdash.component_spec",
    "ConfigField": "panel_flowdash.component_spec",
    "InputPort": "panel_flowdash.component_spec",
    "OutputPort": "panel_flowdash.component_spec",
    "Upstream": "panel_flowdash.component_spec",
    "build_component_spec": "panel_flowdash.component_spec",
    "build_component_specs": "panel_flowdash.component_spec",
    "CheckDiagnostic": "panel_flowdash.config_check",
    "CheckWarning": "panel_flowdash.config_check",
    "Choices": "panel_flowdash.config_choices",
    "columns_of": "panel_flowdash.config_choices",
    "DataflowGraph": "panel_flowdash.dataflow_engine",
    "build_node_state_class": "panel_flowdash.dataflow_engine",
    "FlowDash": "panel_flowdash.editor",
    "PlacementReason": "panel_flowdash.editor",
    "current_dashboard": "panel_flowdash.editor",
    "current_node_id": "panel_flowdash.editor",
    "dashboard_context": "panel_flowdash.editor",
    "placement_context": "panel_flowdash.editor",
    "using_dashboard": "panel_flowdash.editor",
    "Box": "panel_flowdash.geometry",
    "Circle": "panel_flowdash.geometry",
    "Polygon": "panel_flowdash.geometry",
    "simplify_lasso": "panel_flowdash.geometry",
    "FilterTarget": "panel_flowdash.global_filters",
    "QueryableFilterTarget": "panel_flowdash.global_filters",
    "SelectionTarget": "panel_flowdash.global_filters",
    "request_filters": "panel_flowdash.global_filters",
    "DataAction": "panel_flowdash.home",
    "DataChip": "panel_flowdash.home",
    "Suggestion": "panel_flowdash.home",
    "JSONFolderAssetStore": "panel_flowdash.json_store",
    "NodeAction": "panel_flowdash.node_actions",
    "NodeActionContext": "panel_flowdash.node_actions",
    "NodeActionOps": "panel_flowdash.node_actions",
    "Provenance": "panel_flowdash.node_actions",
    "register_node_action": "panel_flowdash.node_actions",
    "unregister_node_action": "panel_flowdash.node_actions",
    "ObjectAssetStore": "panel_flowdash.object_store",
    "ContractContext": "panel_flowdash.parameters",
    "ContractError": "panel_flowdash.parameters",
    "ContractProblem": "panel_flowdash.parameters",
    "DashboardParameter": "panel_flowdash.parameters",
    "ParameterContract": "panel_flowdash.parameters",
    "ParameterError": "panel_flowdash.parameters",
    "Converter": "panel_flowdash.port_types",
    "conversion": "panel_flowdash.port_types",
    "convert_value": "panel_flowdash.port_types",
    "normalize_port_type": "panel_flowdash.port_types",
    "port_type_color": "panel_flowdash.port_types",
    "port_types_compatible": "panel_flowdash.port_types",
    "register_converter": "panel_flowdash.port_types",
    "register_port_type": "panel_flowdash.port_types",
    "ColumnMeta": "panel_flowdash.queryable",
    "LazyQueryable": "panel_flowdash.queryable",
    "NarwhalsQueryable": "panel_flowdash.queryable",
    "Predicate": "panel_flowdash.queryable",
    "Queryable": "panel_flowdash.queryable",
    "UnappliedFilter": "panel_flowdash.queryable",
    "XarrayQueryable": "panel_flowdash.queryable",
    "as_queryable": "panel_flowdash.queryable",
    "coerce_values": "panel_flowdash.queryable",
    "is_queryable": "panel_flowdash.queryable",
    "queryable_aggregate": "panel_flowdash.queryable",
    "queryable_frame": "panel_flowdash.queryable",
    "register_queryable_adapter": "panel_flowdash.queryable",
    "share_data": "panel_flowdash.queryable",
    "PanelAppMetadata": "panel_flowdash.registry",
    "Registration": "panel_flowdash.registry",
    "RegistryEntry": "panel_flowdash.registry",
    "panel_app": "panel_flowdash.registry",
    "register": "panel_flowdash.registry",
    "RequestIdentityResolver": "panel_flowdash.request_identity",
    "RoutingAssetStore": "panel_flowdash.routing_store",
    "SELECTION_TYPE": "panel_flowdash.selection",
    "Selection": "panel_flowdash.selection",
    "SelectionLink": "panel_flowdash.selection",
    "from_geometry": "panel_flowdash.selection",
    "from_holoviews": "panel_flowdash.selection",
    "from_vega": "panel_flowdash.selection",
    "link_selection": "panel_flowdash.selection",
    "build_session_state_class": "panel_flowdash.session_state",
    "check_requirements": "panel_flowdash.session_state",
    "DashboardSettings": "panel_flowdash.settings",
    "BreadcrumbItem": "panel_flowdash.sidebar",
    "BreadcrumbSegment": "panel_flowdash.sidebar",
    "SidebarAction": "panel_flowdash.sidebar",
    "SidebarContext": "panel_flowdash.sidebar",
    "SidebarItem": "panel_flowdash.sidebar",
    "SidebarSection": "panel_flowdash.sidebar",
    "SpecSetting": "panel_flowdash.spec_settings",
    "Transform": "panel_flowdash.transforms",
    "AssetTurn": "panel_flowdash.turns",
    "agent_edits": "panel_flowdash.turns",
    "PreviewCaller": "panel_flowdash.ui.node_preview",
    "preview_context": "panel_flowdash.ui.node_preview",
    "preview_off_loop": "panel_flowdash.ui.node_preview",
    "VIEW_HEADING_CLASS": "panel_flowdash.ui.tile",
    "VIEW_HEADING_STYLESHEET": "panel_flowdash.ui.tile",
    "GRID_SETTINGS": "panel_flowdash.views",
    "TABLE_SETTINGS": "panel_flowdash.views",
    "VEGA_LITE_SETTINGS": "panel_flowdash.views",
    "DeckGL": "panel_flowdash.views",
    "Grid": "panel_flowdash.views",
    "SpecView": "panel_flowdash.views",
    "Table": "panel_flowdash.views",
    "VegaLite": "panel_flowdash.views",
    "chart_notes": "panel_flowdash.views",
    "check_deckgl": "panel_flowdash.views",
    "check_grid": "panel_flowdash.views",
    "check_table": "panel_flowdash.views",
    "check_vegalite": "panel_flowdash.views",
    "deckgl_default": "panel_flowdash.views",
    "derived_title": "panel_flowdash.views",
    "drawn_chart": "panel_flowdash.views",
    "grid_default": "panel_flowdash.views",
    "optional_extension_views": "panel_flowdash.views",
    "register_chart_design_hook": "panel_flowdash.views",
    "register_optional_view": "panel_flowdash.views",
    "responsive_spec": "panel_flowdash.views",
    "tabulator_options": "panel_flowdash.views",
    "themed_spec": "panel_flowdash.views",
    "vega_lite_default": "panel_flowdash.views",
}

_OLD_NAMES = {"DashboardModel": "AssetModel", "DashboardStore": "AssetStore"}


def __getattr__(name: str) -> object:
    if name in _LAZY:
        value = getattr(importlib.import_module(_LAZY[name]), name)
        globals()[name] = value
        return value
    if name in _OLD_NAMES:
        warn_deprecated(f"panel_flowdash.{name}", f"panel_flowdash.{_OLD_NAMES[name]}")
        return getattr(sys.modules[__name__], _OLD_NAMES[name])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))


try:
    __version__ = importlib.metadata.version(__name__)
except importlib.metadata.PackageNotFoundError as e:  # pragma: no cover
    warnings.warn(f"Could not determine version of {__name__}\n{e!s}", stacklevel=2)
    __version__ = "unknown"

__all__: list[str] = [
    "GRID_SETTINGS",
    "SELECTION_TYPE",
    "TABLE_SETTINGS",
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
    "QueryableFilterTarget",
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
    "build_component_spec",
    "build_component_specs",
    "build_node_state_class",
    "build_session_state_class",
    "cached_output",
    "can_administer",
    "can_edit",
    "chart_notes",
    "check_deckgl",
    "check_grid",
    "check_requirements",
    "check_table",
    "check_vegalite",
    "coerce_values",
    "columns_of",
    "conversion",
    "convert_value",
    "current_dashboard",
    "current_node_id",
    "dashboard_context",
    "deckgl_default",
    "derived_title",
    "drawn_chart",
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
    "share_data",
    "simplify_lasso",
    "tabulator_options",
    "themed_spec",
    "unregister_node_action",
    "using_dashboard",
    "vega_lite_default",
]
