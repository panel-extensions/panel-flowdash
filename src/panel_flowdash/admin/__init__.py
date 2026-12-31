"""The admin view: the project file's sections as settings, for the app's administrators.

Every project file section registered with a ``settings_view`` is a section
of the admin view. ``general``, ``theme``, ``ai`` and ``permissions`` are built in. The setup
wizard (``/admin/setup``) walks a first admin through them.
"""

from panel_flowdash.admin.access import admin_path, admin_token, is_admin, show_admin_link
from panel_flowdash.admin.ai import AI, AISettings
from panel_flowdash.admin.form import (
    Group,
    Setting,
    SettingsForm,
    current_app,
    settings_loader,
    settings_schema,
    using_app,
)
from panel_flowdash.admin.kit import AdminSection, caption, cell, chip, heading
from panel_flowdash.admin.mcp import MCP, MCPSettings
from panel_flowdash.admin.page import ADMIN_ROUTE, AdminPage, admin_sections
from panel_flowdash.admin.permission_editor import (
    PermissionDialog,
    PermissionEditor,
    format_name_list,
    known_principals,
    parse_name_list,
)
from panel_flowdash.admin.permissions import PERMISSIONS, PermissionsForm
from panel_flowdash.admin.sections import GENERAL, THEME, project_admins, project_overrides
from panel_flowdash.admin.sources import SourceForm
from panel_flowdash.admin.users import USERS_SECTION, UsersAdmin
from panel_flowdash.admin.wizard import SetupWizard, WizardStep

__all__ = [
    "ADMIN_ROUTE",
    "AI",
    "GENERAL",
    "MCP",
    "PERMISSIONS",
    "THEME",
    "USERS_SECTION",
    "AISettings",
    "AdminPage",
    "AdminSection",
    "Group",
    "MCPSettings",
    "PermissionDialog",
    "PermissionEditor",
    "PermissionsForm",
    "Setting",
    "SettingsForm",
    "SetupWizard",
    "SourceForm",
    "UsersAdmin",
    "WizardStep",
    "admin_path",
    "admin_sections",
    "admin_token",
    "caption",
    "cell",
    "chip",
    "current_app",
    "format_name_list",
    "heading",
    "is_admin",
    "known_principals",
    "parse_name_list",
    "project_admins",
    "project_overrides",
    "settings_loader",
    "settings_schema",
    "show_admin_link",
    "using_app",
]
