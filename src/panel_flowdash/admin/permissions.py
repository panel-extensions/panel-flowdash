"""The Permissions section of the admin view: people and groups, and what the agent may do.

It edits the project file's ``permissions`` section (see
`panel_flowdash.permissions`) with the page's Save and Discard. Settings
the app was given in code, such as ``default_allow`` in ``__init__.py``,
show locked, and the code's sensitive components and approval rules are
listed with the built-in ones, which cannot be removed.
"""

from __future__ import annotations

import copy
import datetime as dt
import typing as t

import panel as pn

from panel_flowdash.admin.access import admin_names
from panel_flowdash.admin.form import Group, Setting, SettingsForm, current_app
from panel_flowdash.admin.kit import (
    EDGE_BUTTON_SX,
    EDGE_INSET,
    caption,
    cell,
    clear_text,
    esc,
    field_size,
    heading,
    lock,
    toolbar,
)
from panel_flowdash.asset_store import DASHBOARD_KIND
from panel_flowdash.namespaces import matches_pattern
from panel_flowdash.permissions import (
    SCHEMA as PERMISSIONS_SCHEMA,
    describe_rule,
    load_permissions,
    rule_problems,
)
from panel_flowdash.project import Project, ProjectSection, register_section
from panel_flowdash.ui.data_table import DataTable
from panel_flowdash.ui.multi_choice import ChipsMultiChoice
from panel_flowdash.ui.text import escape_markdown

if t.TYPE_CHECKING:
    from panel_flowdash.registry import RegistryEntry

POLICY_GROUPS = (
    Group(
        "Access policy",
        (
            Setting(
                "default_allow",
                "Without sharing rules",
                "What a dashboard nobody has shared allows.",
                kind="choice",
                options={"Everyone can view": True, "Only its owner": False},
                default=True,
                target="auth_config.default_allow",
            ),
            Setting(
                "admin_groups",
                "Admin groups",
                "Members can open Admin and edit every dashboard.",
                kind="names",
                unit="a group",
                default=[],
                target="auth_config.admin_groups",
                from_target=lambda value: sorted(value or ()),
            ),
        ),
    ),
)

EXTRA = ("people", "assistant_groups", "sensitive_components", "approval_rules")

_EMPTY: dict[str, t.Any] = {
    "people": {},
    "assistant_groups": None,
    "sensitive_components": [],
    "approval_rules": [],
}

# The approval rules every agent has, shown so admins know they are there.
BUILT_IN_RULES = (
    ("save_dashboard, delete_*, share_*", "Always, and the palette's save, delete and share"),
    ("add_node, set_config, load YAML", "places or changes a sensitive component"),
    ("mcp_*", "Always, unless allowed on the MCP server"),
)

_AVATAR_COLORS = ("#00796b", "#5e35b1", "#c2185b", "#ef6c00", "#1565c0", "#6d4c41", "#2e7d32")

PEOPLE_COLUMNS = [
    {"key": "person", "label": "Person", "width": "2fr", "kind": "person"},
    {"key": "groups", "label": "Groups", "width": "2.4fr", "kind": "tags"},
    {"key": "role", "label": "Role", "width": "0.8fr", "kind": "chip"},
    {"key": "owns", "label": "Owns", "width": "56px", "kind": "number", "align": "left"},
    {"key": "seen", "label": "Last seen", "width": "1fr", "kind": "date"},
    {"key": "assistant", "label": "Ask", "width": "88px", "kind": "switch"},
    {"key": "remove", "label": "", "width": "40px", "kind": "button"},
]

SENSITIVE_COLUMNS = [
    {"key": "pattern", "label": "Component", "width": "1.3fr"},
    {"key": "matches", "label": "Matches", "width": "1.5fr"},
    {"key": "set", "label": "Set", "width": "1fr", "kind": "chip"},
    {"key": "remove", "label": "", "width": "40px", "kind": "button"},
]

RULE_COLUMNS = [
    {"key": "tool", "label": "Tool", "width": "1.6fr"},
    {"key": "when", "label": "When", "width": "1.8fr"},
    {"key": "set", "label": "Set", "width": "1fr", "kind": "chip"},
    {"key": "on", "label": "On", "width": "72px", "kind": "switch"},
    {"key": "remove", "label": "", "width": "40px", "kind": "button"},
]


def _remove(title: str, disabled: bool = False) -> dict[str, t.Any]:
    return {"icon": "delete_outline", "action": "remove", "title": title, "disabled": disabled}


def _seen(value: str | None) -> str:
    if not value:
        return "never"
    try:
        when = dt.datetime.fromisoformat(value)
    except ValueError:
        return value
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    seconds = (dt.datetime.now(dt.UTC) - when).total_seconds()
    if seconds < 120:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    if seconds < 2 * 86400:
        return "yesterday"
    return f"{int(seconds // 86400)} days ago"


def _clean(value: dict[str, t.Any]) -> dict[str, t.Any]:
    """Drop the settings left at their default, so the file says only what was set."""
    people = {
        user: {
            k: v
            for k, v in person.items()
            if not (k == "groups" and not v) and not (k == "assistant" and v is True)
        }
        for user, person in (value.get("people") or {}).items()
    }
    value = {**value, "people": {u: p for u, p in people.items() if p}}
    return {
        k: v
        for k, v in value.items()
        if v is not None
        and not (k in EXTRA and v in ([], {}))
        and not (k == "admin_groups" and v == [])
    }


class PermissionsForm(SettingsForm):
    """The Permissions section, saved with the admin page's Save like the other forms."""

    def __init__(self, project: Project, editable: bool = True, **params):
        self._added_groups: set[str] = set()
        super().__init__(
            project,
            "permissions",
            POLICY_GROUPS,
            editable=editable,
            columns=1,
            from_form=_clean,
            **params,
        )

    # ------------------------------------------------------------------
    # Values beyond the policy rows
    # ------------------------------------------------------------------

    def _load_extra(self):
        self._extra_initial = {
            key: copy.deepcopy(self._initial.get(key, _EMPTY[key])) for key in EXTRA
        }
        self._extra = copy.deepcopy(self._extra_initial)

    @property
    def extra(self) -> dict[str, t.Any]:
        """Return the people, assistant groups, sensitive components and rules as edited."""
        return copy.deepcopy(self._extra)

    @staticmethod
    def _norm(key: str, value: t.Any) -> t.Any:
        if key == "people":
            return {user: person for user, person in (value or {}).items() if person}
        return value

    def _extra_changes(self) -> dict[str, t.Any]:
        if getattr(self, "_extra", None) is None:
            return {}
        return {
            key: copy.deepcopy(self._extra[key])
            for key in EXTRA
            if self._norm(key, self._extra[key]) != self._norm(key, self._extra_initial[key])
        }

    def changes(self) -> dict[str, t.Any]:
        """Return what changed since the form was loaded or saved, the tables included."""
        return {**super().changes(), **self._extra_changes()}

    def _sync_dirty(self):
        super()._sync_dirty()
        if not self.dirty and self._extra_changes():
            self.dirty = True

    def save(self) -> bool:
        """Write the section and redraw the tables from what was saved."""
        if not super().save():
            return False
        self._load_extra()
        self._render()
        self._sync_dirty()
        return True

    def reset(self):
        """Put the controls and tables back to the saved values."""
        super().reset()
        self._load_extra()
        self._render()
        if hasattr(self, "_tabs"):
            for table in (self._people, self._rules):
                table.reset_edits()
        self._sync_dirty()

    def _changed(self):
        self._sync_dirty()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _build(self, aside):
        self._app = current_app()
        self._load_extra()
        policy = super()._build(None)
        self._people = DataTable(
            columns=PEOPLE_COLUMNS,
            row_class="flowdash-admin-row",
            footer=caption(
                "Roles are derived: Admin from the admin groups and Admins under General, Editor "
                "from owning a dashboard or an edit rule on one.",
                margin=(12, 12),
            ),
            empty="No one has opened the app yet.",
            css_classes=["flowdash-admin-table", "flowdash-admin-people"],
        )
        self._people.on_edit(self._on_person_edit)
        self._people.on_action(lambda user, _action: self.remove_person(user))
        self._new_person = pn.ui.TextInput(
            placeholder="User name", size="small", margin=0, **field_size(220)
        )
        self._new_person.param.watch(lambda _event: self.add_person(), "enter_pressed")
        add_person = pn.ui.Button(
            label="Add person",
            icon="person_add",
            variant="text",
            size="small",
            margin=(0, -EDGE_INSET, 0, 0),
            sx=EDGE_BUTTON_SX,
        )
        add_person.on_click(lambda _event: self.add_person())
        # The groups cell only offers groups it knows and makes a new one on Enter, which phone
        # keyboards can swallow, so a new group can also be named here and then picked.
        self._new_group = pn.ui.TextInput(
            placeholder="New group", size="small", margin=0, **field_size(160)
        )
        self._new_group.param.watch(lambda _event: self.add_group(), "enter_pressed")
        self._add_group = pn.ui.IconButton(
            icon="group_add",
            description="Add group",
            size="small",
            margin=0,
            disabled=True,
            css_classes=["flowdash-people-add-group"],
        )
        self._add_group.on_click(lambda _event: self.add_group())
        self._new_group.param.watch(self._sync_add_group, ["value_input", "disabled"])
        people_tab = pn.Column(
            policy,
            heading(
                "People",
                self._new_person,
                add_person,
                toolbar(
                    self._new_group,
                    self._add_group,
                    sizing_mode="fixed",
                    styles={"gap": "4px", "flex-wrap": "nowrap"},
                ),
            ),
            self._people,
            margin=0,
            sizing_mode="stretch_width",
        )
        # Who gets Ask.
        self._assistant_groups = ChipsMultiChoice(
            options=[],
            value=[],
            placeholder="Everyone",
            max_width=360,
            sizing_mode="stretch_width",
            margin=0,
            label="Groups",
        )
        self._assistant_groups.param.watch(self._on_assistant_groups, "value")
        self._assistant_text = cell("")
        # Sensitive components.
        self._sensitive = DataTable(
            columns=SENSITIVE_COLUMNS,
            row_class="flowdash-admin-row",
            empty="No sensitive components.",
            css_classes=["flowdash-admin-table", "flowdash-admin-sensitive"],
        )
        self._sensitive.on_action(lambda pattern, _action: self.remove_pattern(pattern))
        self._new_pattern = pn.ui.TextInput(
            placeholder="Id or pattern, e.g. Sources/*", size="small", margin=0, **field_size(240)
        )
        self._new_pattern.param.watch(lambda _event: self.add_pattern(), "enter_pressed")
        add_pattern = pn.ui.Button(
            label="Add pattern", icon="add", variant="text", size="small", margin=0
        )
        add_pattern.on_click(lambda _event: self.add_pattern())
        # Approval rules.
        self._rules = DataTable(
            columns=RULE_COLUMNS,
            row_class="flowdash-admin-row",
            css_classes=["flowdash-admin-table", "flowdash-admin-rules"],
        )
        self._rules.on_edit(self._on_rule_edit)
        self._rules.on_action(self._on_rule_action)
        self._new_tool = pn.ui.TextInput(
            placeholder="Tool, e.g. run_sql", size="small", margin=0, **field_size(180)
        )
        self._new_when = pn.ui.TextInput(
            placeholder="Optional: argument=value", size="small", margin=0, **field_size(200)
        )
        self._new_tool.param.watch(lambda _event: self.add_rule(), "enter_pressed")
        add_rule = pn.ui.Button(
            label="Add rule", icon="add", variant="text", size="small", margin=0
        )
        add_rule.on_click(lambda _event: self.add_rule())
        self._agent_alert = pn.ui.Alert(
            object="",
            severity="error",
            visible=False,
            sizing_mode="stretch_width",
            margin=(8, 0, 0, 0),
        )
        agent_tab = pn.Column(
            heading("Who gets Ask", margin=(16, 0, 4, 0)),
            toolbar(
                self._assistant_text,
                self._assistant_groups,
                styles={
                    "gap": "16px",
                    "padding": "12px 0",
                    "border-bottom": "1px solid var(--mui-palette-divider)",
                },
                css_classes=["flowdash-setting", "flowdash-setting-assistant_groups"],
            ),
            heading(
                "Sensitive components",
                cell(
                    '<span class="muted small"><code>agent_sensitive_components</code></span>',
                    sizing_mode=None,
                ),
                self._new_pattern,
                add_pattern,
            ),
            self._sensitive,
            heading(
                "Approval rules",
                cell(
                    '<span class="muted small"><code>agent_approval_rules</code></span>',
                    sizing_mode=None,
                ),
                self._new_tool,
                self._new_when,
                add_rule,
            ),
            self._agent_alert,
            self._rules,
            margin=0,
            sizing_mode="stretch_width",
        )
        self._tabs = pn.ui.Tabs(
            ("People and groups", people_tab),
            ("Agent", agent_tab),
            margin=0,
            sizing_mode="stretch_width",
            css_classes=["flowdash-admin-permission-tabs"],
        )
        self._render()
        return pn.Column(self._tabs, sizing_mode="stretch_width", margin=0)

    # ------------------------------------------------------------------
    # What the tables show
    # ------------------------------------------------------------------

    def _known_groups(self) -> list[str]:
        groups: set[str] = set()
        if self._app is not None:
            groups |= set(self._app._known_groups())
        for person in self._extra["people"].values():
            groups |= set(person.get("groups") or ())
        groups |= set(self._extra["assistant_groups"] or ())
        groups |= set(self._widget_value("admin_groups") or ())
        groups |= self._added_groups
        return sorted(groups)

    def people(self) -> dict[str, dict[str, t.Any]]:
        """Return everyone the app knows of, with their groups, role, dashboards and last visit."""
        app = self._app
        code_groups: dict[str, set[str]] = {}
        seen: dict[str, dict[str, t.Any]] = {}
        admins: set[str] = set()
        owned: dict[str, int] = {}
        editors: set[str] = set()
        if app is not None:
            config = app._code_auth_config
            for user, groups in (config.user_groups if config else {}).items():
                code_groups[user] = set(groups)
            seen = app._usage_ledger().people()
            admins = admin_names(app._configured_admins(), app._identity.oauth_user is not None)
            try:
                dashboards = app.store.all_assets(DASHBOARD_KIND)
            except Exception:
                dashboards = []
            for model in dashboards:
                owned[model.owner] = owned.get(model.owner, 0) + 1
                permission = getattr(model, "permission", None)
                if permission is not None:
                    editors |= set(permission.allow_edit_users)
        file_people = self._extra["people"]
        users = dict.fromkeys([*seen, *code_groups, *admins, *owned, *file_people])
        users.pop("anonymous", None)
        admin_groups = set(self._widget_value("admin_groups") or ())
        if app is not None and app._code_auth_config is not None:
            admin_groups |= (
                set(app._code_auth_config.admin_groups)
                if "admin_groups" in app._auth_code_fields()
                else set()
            )
        result = {}
        for user in users:
            fixed = code_groups.get(user, set()) | set((seen.get(user) or {}).get("groups") or ())
            mine = set((file_people.get(user) or {}).get("groups") or ())
            groups = fixed | mine
            if user in admins or groups & admin_groups:
                role = "Admin"
            elif owned.get(user) or user in editors:
                role = "Editor"
            else:
                role = "Viewer"
            result[user] = {
                "fixed_groups": sorted(fixed - mine),
                "groups": sorted(mine),
                "role": role,
                "owns": owned.get(user, 0),
                "last_seen": (seen.get(user) or {}).get("last_seen"),
                "assistant": (file_people.get(user) or {}).get("assistant", True),
                "in_file": user in file_people,
            }
        return result

    def _assistant_lock(self) -> str | None:
        if self._app is None or self._app.agent_authorize is None:
            return None
        return self._app._code_setting_source("agent_authorize") or "agent_authorize set in code"

    def _render(self):
        if not hasattr(self, "_tabs"):
            return
        groups = self._known_groups()
        locked = not self.editable
        assistant_locked = locked or bool(self._assistant_lock())
        rows = []
        for index, (user, person) in enumerate(self.people().items()):
            role_tone = {"Admin": "primary", "Editor": "", "Viewer": "outlined"}[person["role"]]
            seen = person["last_seen"]
            rows.append(
                {
                    "id": user,
                    "person": {
                        "name": user,
                        "color": _AVATAR_COLORS[index % len(_AVATAR_COLORS)],
                    },
                    "groups": {
                        "fixed": person["fixed_groups"],
                        "value": list(person["groups"]),
                        "options": sorted(set(groups) | set(person["groups"])),
                        "placeholder": "Add groups",
                        "disabled": locked,
                    },
                    "role": {"label": person["role"], "tone": role_tone},
                    "owns": person["owns"],
                    "seen": {"value": seen, "text": _seen(seen), "muted": True},
                    "assistant": {
                        "value": bool(person["assistant"]),
                        "disabled": assistant_locked,
                        "label": f"Ask for {user}",
                    },
                    "remove": _remove(f"Remove {user}'s settings", locked)
                    if person["in_file"]
                    else None,
                }
            )
        self._people.object = rows
        # Who gets Ask.
        where = self._assistant_lock()
        description = (
            "People outside these groups get no Ask button, and Explore is read-only for "
            "them. Empty: everyone."
        )
        self._assistant_text.object = (
            f'<div class="k"><div class="label" style="display:flex;gap:8px;align-items:center;'
            f'font-size:1rem">Ask{lock(where) if where else ""}</div>'
            f'<div class="muted" style="font-size:0.8125rem;margin-top:2px">{esc(description)}</div></div>'
        )
        chosen = list(self._extra["assistant_groups"] or [])
        self._assistant_groups.param.update(
            options=sorted(set(groups) | set(chosen)), value=chosen, disabled=locked or bool(where)
        )
        self._render_sensitive()
        self._render_rules()

    def _components(self) -> dict[str, RegistryEntry]:
        if self._app is None:
            return {}
        try:
            return dict(self._app._component_entries.items())
        except Exception:
            return {}

    def _render_sensitive(self):
        components = self._components()
        code = list(self._app.agent_sensitive_components) if self._app is not None else []
        where = (
            self._app._code_setting_source("agent_sensitive_components") if self._app else None
        ) or "in code"
        rows = []
        for pattern in [*code, *(p for p in self._extra["sensitive_components"] if p not in code)]:
            matches = [
                entry.metadata.title or cid
                for cid, entry in components.items()
                if matches_pattern((cid,), (pattern,), entry=entry)
            ]
            if len(matches) == 1:
                matched = {"text": matches[0]}
            elif matches:
                matched = {"text": f"{len(matches)} components"}
            else:
                matched = {"text": "No component yet", "muted": True}
            in_code = pattern in code
            rows.append(
                {
                    "id": pattern,
                    "pattern": {"text": pattern, "code": True},
                    "matches": matched,
                    "set": {"lock": "in code", "title": where}
                    if in_code
                    else {"text": "Added here"},
                    "remove": None if in_code else _remove(f"Remove {pattern}", not self.editable),
                }
            )
        self._sensitive.object = rows

    def _render_rules(self):
        rows = []
        for tool, when in BUILT_IN_RULES:
            rows.append(
                {
                    "id": tool,
                    "tool": {"text": tool, "code": True},
                    "when": when,
                    "set": {"label": "Built in"},
                    "on": {"value": True, "disabled": True},
                }
            )
        code = list(self._app.agent_approval_rules) if self._app is not None else []
        where = (
            self._app._code_setting_source("agent_approval_rules") if self._app else None
        ) or "in code"
        for rule in code:
            tool, when = describe_rule(rule)
            rows.append(
                {
                    "id": f"code-{tool}",
                    "tool": {"text": tool, "code": True},
                    "when": when,
                    "set": {"lock": "in code", "title": where},
                    "on": {"value": True, "disabled": True},
                }
            )
        for index, rule in enumerate(self._extra["approval_rules"]):
            tool, when = describe_rule(rule)
            rows.append(
                {
                    "id": f"file-{index}-{tool}",
                    "tool": {"text": tool, "code": True},
                    "when": when,
                    "set": {"text": "Added here"},
                    "on": {
                        "value": rule.get("enabled", True) is not False,
                        "disabled": not self.editable,
                        "label": f"Ask before {tool}",
                    },
                    "remove": _remove(f"Remove the rule for {tool}", not self.editable),
                }
            )
        self._rules.object = rows

    def _on_person_edit(self, user: str, key: str, value: t.Any):
        if key == "groups":
            self.set_groups(user, value)
        elif key == "assistant":
            self.set_assistant(user, bool(value))

    @staticmethod
    def _rule_index(row: str) -> int | None:
        kind, _, rest = row.partition("-")
        index = rest.partition("-")[0]
        return int(index) if kind == "file" and index.isdigit() else None

    def _on_rule_edit(self, row: str, key: str, value: t.Any):
        index = self._rule_index(row)
        if index is not None and key == "on":
            self.enable_rule(index, bool(value))

    def _on_rule_action(self, row: str, _action: str):
        index = self._rule_index(row)
        if index is not None:
            self.remove_rule(index)

    # ------------------------------------------------------------------
    # Edits
    # ------------------------------------------------------------------

    def _person(self, user: str) -> dict[str, t.Any]:
        return self._extra["people"].setdefault(user, {})

    def _prune(self, user: str):
        person = self._extra["people"].get(user)
        if (
            person is not None
            and not person.get("groups")
            and person.get("assistant", True) is True
        ):
            # Kept in the table while edited; dropped from the file when it says nothing.
            person.pop("groups", None)
            person.pop("assistant", None)

    def set_groups(self, user: str, groups: t.Sequence[str]):
        """Give *user* *groups*, on top of those from code and sign-in."""
        if not self.editable:
            return
        self._person(user)["groups"] = sorted(dict.fromkeys(groups))
        self._prune(user)
        self._changed()

    def set_assistant(self, user: str, allowed: bool):
        """Give the assistant to *user*, or keep it from them."""
        if not self.editable or self._assistant_lock():
            return
        person = self._person(user)
        if allowed:
            person.pop("assistant", None)
        else:
            person["assistant"] = False
        self._prune(user)
        self._changed()

    def add_person(self, user: str | None = None):
        """List *user* (or the name typed) so their groups and assistant can be set."""
        if not self.editable:
            return
        user = (user or self._new_person.value_input or self._new_person.value or "").strip()
        if not user:
            return
        self._extra["people"].setdefault(user, {})
        clear_text(self._new_person)
        self._render()
        self._changed()

    def _sync_add_group(self, _event=None):
        self._add_group.disabled = (
            self._new_group.disabled or not (self._new_group.value_input or "").strip()
        )

    def add_group(self, group: str | None = None):
        """Offer *group* (or the one typed) in everyone's groups, without giving it to anyone yet."""
        if not self.editable:
            return
        group = (group or self._new_group.value_input or self._new_group.value or "").strip()
        if not group:
            return
        self._added_groups.add(group)
        clear_text(self._new_group)
        self._render()

    def remove_person(self, user: str):
        """Drop what the project file says about *user*."""
        if not self.editable:
            return
        self._extra["people"].pop(user, None)
        self._render()
        self._changed()

    def _on_assistant_groups(self, event):
        if not self.editable or self._assistant_lock():
            return
        value = list(event.new) or None
        if value != self._extra["assistant_groups"]:
            self._extra["assistant_groups"] = value
            self._changed()

    def add_pattern(self, pattern: str | None = None):
        """Mark the components matching *pattern* (or the one typed) as sensitive."""
        if not self.editable:
            return
        pattern = (
            pattern or self._new_pattern.value_input or self._new_pattern.value or ""
        ).strip()
        if not pattern:
            return
        if pattern not in self._extra["sensitive_components"]:
            self._extra["sensitive_components"].append(pattern)
        clear_text(self._new_pattern)
        self._render_sensitive()
        self._changed()

    def remove_pattern(self, pattern: str):
        """Stop treating the components matching *pattern* as sensitive, unless code says so."""
        if not self.editable:
            return
        self._extra["sensitive_components"] = [
            p for p in self._extra["sensitive_components"] if p != pattern
        ]
        self._render_sensitive()
        self._changed()

    def add_rule(self, tool: str | None = None, when: str | None = None) -> bool:
        """Ask before calls to *tool*, or only those whose argument has a value (``name=value``)."""
        if not self.editable:
            return False
        tool = (tool or self._new_tool.value_input or self._new_tool.value or "").strip()
        when = (
            when
            if when is not None
            else (self._new_when.value_input or self._new_when.value or "")
        ).strip()
        rule: dict[str, t.Any] = {"tool": tool}
        if when:
            name, sep, value = when.partition("=")
            if not sep or not name.strip():
                self._agent_alert.param.update(
                    object="Write the condition as argument=value, e.g. command=action:refresh.",
                    visible=True,
                )
                return False
            rule["when"] = {name.strip(): value.strip()}
        problems = rule_problems(rule)
        if problems:
            self._agent_alert.param.update(object=escape_markdown(problems[0][1]), visible=True)
            return False
        self._agent_alert.visible = False
        self._extra["approval_rules"].append(rule)
        for widget in (self._new_tool, self._new_when):
            clear_text(widget)
        self._render_rules()
        self._changed()
        return True

    def enable_rule(self, index: int, enabled: bool):
        """Turn the project file's rule *index* on or off."""
        if not self.editable:
            return
        rule = self._extra["approval_rules"][index]
        if enabled:
            rule.pop("enabled", None)
        else:
            rule["enabled"] = False
        self._changed()

    def remove_rule(self, index: int):
        """Remove the project file's rule *index*."""
        if not self.editable:
            return
        del self._extra["approval_rules"][index]
        self._render_rules()
        self._changed()


def permissions_settings(project: Project, editable: bool) -> PermissionsForm:
    """Build the Permissions section of the admin view."""
    return PermissionsForm(project, editable)


PERMISSIONS = ProjectSection(
    "permissions",
    load_permissions,
    title="Permissions",
    icon="admin_panel_settings",
    description=(
        "Who can use the app, who administers it, and what the agent may do on someone's behalf."
    ),
    settings_view=permissions_settings,
    group="App",
    schema=PERMISSIONS_SCHEMA,
)

register_section(PERMISSIONS)
