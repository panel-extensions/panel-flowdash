# Permissions and Groups

FlowDash decides every access question the same way: it resolves who the
session belongs to, then checks that identity against the rules of the
page, component or asset in question. One evaluator serves pages written in
code and dashboards made in the browser, and the agent goes through it too.

---

## Identity

Every session resolves to one `Identity`: a user name and a set of groups.
With sign-in (Panel's OAuth, or basic auth with a users file) the user is the
signed-in name. Without it, every visitor is the operating system account
that runs the server, which is fine on a laptop and nowhere else.

Groups are the union of the sign-in provider's group claims, the static
`user_groups` mapping in the project's `__init__.py`, the `people` entries
of the project file's `permissions` section, and an optional callback that
looks them up elsewhere.

See [How identity is resolved](../how-to/manage-permissions.md#how-identity-is-resolved).

## Rules

Pages, components and dashboards carry the same four rule fields:
`allow_users`, `allow_groups`, `deny_users` and `deny_groups`. A deny always
wins when opening a resource, even over the owner. Then the owner of a dashboard and the people it
is shared with for editing get in, then the allow rules must match if there
are any. A resource with no rules at all falls back to the project's
`default_allow`: open to everyone (the default), or private until shared.

See [Rules: allow and deny](../how-to/manage-permissions.md#rules-allow-and-deny)
and [Choosing a default policy](../how-to/manage-permissions.md#choosing-a-default-policy).

## Viewing, editing, administering

Three levels apply to dashboards and reports:

| Level | May | Who |
|---|---|---|
| View | Open it, filter, refresh, read the report, and inspect outputs or run model nodes if its settings allow | Anyone the rules let in |
| Edit | Change and save it, with the assistant if they have one | The owner, people and groups it is shared with as *Can edit*, and members of `admin_groups` |
| Administer | Rename, delete and reshare it | The owner and members of `admin_groups` |

Chats sit outside this: only their owner opens them, whatever the rules, and
admins see them only in Admin, Assets.

Components have one level, *use*: a component someone may not use is left
out of their palette and the agent's catalogue, and on a dashboard shared
with them it shows as a locked placeholder that is saved back unchanged.

See [Restricting dashboards](../how-to/manage-permissions.md#restricting-dashboards),
[Who can administer a dashboard](../how-to/manage-permissions.md#who-can-administer-a-dashboard)
and [Restricting components](../how-to/manage-permissions.md#restricting-components).

## Project admins

Administering the **project** is separate from administering a dashboard.
Project admins, members of `admin_groups` or the people listed in
`general.admins`, get the admin view: models and keys, people, components,
the theme and the audit log. Without sign-in, admin rights only apply in a
browser on the machine running the server.

See [The admin view](../how-to/serve-project.md#the-admin-view).

## Groups beyond dashboards

Groups also decide who gets the assistant (`assistant_groups`), which models
are offered to whom (a model's `groups`), who may place a component
(`placed_by`) and who may use an MCP server. The agent always runs with the
rights of the person it works for, so none of these can be widened by
asking it.

See the [Project File reference](../reference/project-file.md#built-in-sections).
