# Manage Permissions

FlowDash can restrict who sees each page and each saved dashboard. Permissions
are evaluated against a resolved *identity* and expressed as allow/deny rules on
users and groups. The same evaluator drives both code-authored pages (declared
on the `@register` decorator) and runtime-created dashboards (configured from the
editor), so the semantics only ever live in one place.

By default nothing is restricted: a project with no rules behaves exactly as it
did before permissions existed. You opt in page by page, dashboard by dashboard.

---

## How identity is resolved

Every session resolves to a single `Identity` made up of:

- **Signed-in user**: `pn.state.user`, set when Panel's OAuth or basic auth
  is configured. This is preferred when present.
- **System user**: the OS account running the server (`getpass.getuser()`),
  used only when nobody is signed in. This is what lets a local, auth-less
  deployment still key rules to a real user. A signed-in user never also
  carries the server account's name, so they do not inherit its dashboards
  or `user_groups` entry.
- **Groups**: the union of group claims read from `pn.state.user_info` (by
  default the `groups` and `roles` claims, plus optional Microsoft Graph
  overage lookups and trusted proxy `group_header` values, translated through
  `group_map` and `unmapped_groups`), the static `user_groups` entry
  for the resolved user, the user's `groups` under `people` in the project
  file's `permissions` section (which admins edit under Admin, Permissions),
  and an optional dynamic `resolve_groups` callback. See
  [Use Your Identity Provider's Groups](identity-provider-groups.md) for Okta,
  Microsoft Entra ID and SAML setups.

When no signed-in user and no system user can be determined, the identity
falls back to the `anonymous` user with no groups.

A rule that names a user matches the resolved user: the signed-in name when
there is one, otherwise the system user name. A rule that names a group
matches any of the identity's resolved groups. Why sign-in matters for
anything other machines can reach is covered in
[Permissions and groups](../concepts/permissions.md#identity) and
[Two ways of working](serve-project.md#two-ways-of-working).

---

## Identify a user in a Tornado handler

A route you add to Panel's `extra_patterns` runs outside the app's document.
Use `RequestIdentityResolver` to check the browser's Panel OAuth login on each
request. Create one resolver per project after `build_routes` installs its
sign-in gate. Bind only sessions that reached the authenticated app factory.

This example assumes Panel OAuth is already configured, with a cookie secret
unique to this deployment. The project keeps its group rules in the project
file. If you also set rules in code or trust a proxy for groups, pass the same
live configuration and `trusted_proxies` as the app.

```python
from pathlib import Path

import panel as pn
from tornado.web import RequestHandler

from panel_flowdash import JSONFolderAssetStore, RequestIdentityResolver
from panel_flowdash.app import FlowDashApp
from panel_flowdash.permissions import effective_auth_config, project_permissions
from panel_flowdash.project import PROJECT_FILE
from panel_flowdash.users import installed_gate

project = Path("my_project").resolve()
prefix = "/team"
store = JSONFolderAssetStore(project / "dashboards")
routes = FlowDashApp.build_routes(project, store=store, url_prefix=prefix)
factory = routes["/"]


def current_auth():
    rules = project_permissions(project / PROJECT_FILE, strict=True)
    return effective_auth_config(None, rules, ())


logins = RequestIdentityResolver(installed_gate(), get_auth_config=current_auth)


def app():
    view = factory()
    if isinstance(view, FlowDashApp):
        logins.bind_session(pn.state.curdoc.session_context, view.identity)
    return view


class FinanceStatus(RequestHandler):
    def get(self):
        identity = logins.resolve(self)
        self.set_header("Cache-Control", "private, no-store")
        if identity is None or "finance" not in identity.groups:
            self.set_status(403)
            self.finish()
            return
        self.finish({"available": True})


pn.serve({"/": app}, prefix=prefix, subpaths=True,
         extra_patterns=[(r"/finance/status", FinanceStatus)])
```

Bokeh adds the prefix once, so the browser requests `/team/finance/status`.
Use the same prefix for `build_routes` and `pn.serve`. The handler needs no
current document: the resolver matches the signed login and claims to a live
session and rechecks membership and groups on each request.

Named admins must meet the same access rules as other users. If `users.access`
is `invited`, they need an active membership. In `domains` mode, they need
a verified email in an allowed domain or an active membership. Only the app
can accept an invitation.

A missing, expired or unbound login returns `None`, even on loopback. The
resolver also refuses basic auth, PAM, guests, custom providers and projects
with a separate Panel `authorize_callback`, since it cannot apply page-only
checks. Keep the app and handler in the same process, with signed Bokeh
sessions. A new login needs a new app session, but refreshing an access
token does not.

Panel logout clears the cookies. If you implement logout yourself, call
`logins.revoke(self)` before clearing them to drop all tabs of that login
immediately. A binding otherwise lasts until its last session ends or the
credentials expire. Panel's built-in logout doesn't notify the resolver.

Check resource access separately for each GET, HEAD and range request. For
callbacks, also verify the origin, one-use state and a browser nonce against
the project and initiating user. Tornado's default access log includes the
query string. Set the application's `log_function` to log only the method,
path and status, and configure the reverse proxy to omit query strings too.

The built-in MCP routes also check cookie and token expiry. Their local
mode without sign-in is unchanged and doesn't apply to host handlers.

---

## Rules: allow and deny

Both pages and dashboards share the same four rule fields (dashboards add two
more for editors, see [Sharing edit rights](#sharing-edit-rights)):

| Field | Matches |
|-------|---------|
| `allow_users` | signed-in or system user name |
| `allow_groups` | any of the identity's groups |
| `deny_users` | signed-in or system user name |
| `deny_groups` | any of the identity's groups |

Evaluation order:

1. **Deny wins.** If the identity matches any `deny_users` or `deny_groups`
   rule, access is refused, even for the resource owner.
2. **Owner is allowed.** For dashboards, the creating user always retains
   access (unless denied above).
3. **Editors are allowed.** For dashboards, anyone granted edit rights may also
   view it.
4. **Allow rules.** If any `allow_*` rule is present, the identity must match at
   least one of them.
5. **Default policy.** With no allow or deny rules at all, the project's default
   policy applies (allow by default).

---

## Restricting pages

Declare rules directly on the `@register` decorator. Literal rules are picked up
statically from the source (no import needed), so a restricted page is gated
even before its module is loaded. Rules given as expressions (a module-level
constant such as `allow_groups=ADMINS`, or an `authorize` callable) cannot be
read without importing the module, so such a page is denied until its module
has been imported and the decorator supplies the real rules. `flowdash serve`
imports these modules at startup, and the app imports any still pending in the
background before showing Browse and the navigation, so listings never block
on an import. A module that fails to import stays denied and is not imported
again until the server restarts. A literal rule that is not a list of names,
such as `allow_groups=5`, is logged as an error and the page is denied; the
rest of the project still loads.

```python
from panel_flowdash import register

@register(
    page=True,
    title="Revenue",
    allow_groups=["finance", "execs"],
    deny_users=["contractor-bob"],
)
def app():
    ...
```

This page is visible to members of `finance` or `execs`, except for
`contractor-bob`, who is denied regardless of group membership.

The four rule fields and `authorize` are listed with the other arguments in the
[register reference](../reference/generated/register.md). Use `authorize`, a
callable taking the resolved `Identity` and returning a bool, in place of the
rule fields when a static rule set is not enough:

```python
@register(page=True, title="Beta Feature", authorize=lambda identity: "beta" in identity.groups)
def app():
    ...
```

Restricted pages are enforced at two points. Direct navigation to the page URL
is checked at the HTTP boundary, so an unauthorized user cannot reach it even by
typing the address. In-app navigation applies the same check and hides pages the
identity may not see from Browse and the navigation menu.

A refused request is redirected to the app's `/access-denied` page, which
names the page, says who the user is signed in as and asks them to contact an
administrator. `FlowDashApp.build_routes` installs these page rules, so this
applies under `flowdash serve` and whenever you serve the routes yourself; an
app served on its own path (`mount="/a"`) redirects to `/a/access-denied`. Don't
install `panel_flowdash.auth.make_authorize_callback` yourself as well: the
rules would run twice, the second time without the app's path.

---

## Restricting components

The same rules on a component restrict who may use it in a dashboard:

```python
@register(component=True, title="Payroll", allow_groups=["finance"])
def payroll(config):
    ...
```

In a `FlowDashApp`, a component the signed-in user may not use is left out of
the editor's palette, and placing it through `FlowDash.add_component` raises a
`PermissionError`. On a dashboard that already contains it, such as one shared
by a colleague in `finance`, it is shown as a locked placeholder instead: the
component is never imported or created for that user, its outputs are not
computed and cannot be inspected, and its edges stay in place. If an editor
without access saves the dashboard, the placeholder is written back unchanged,
so the restricted tile and its wiring survive.

Downloading and importing dashboard files follow the same rule. A file that
user downloads holds only the id and position of the restricted item, without
its component, config or edges. Importing a file never adds or changes a
restricted item: an item the stored dashboard already has keeps its stored
config and wiring, and any other restricted item in the file is left out, with
a warning. Of several items in a file sharing an id, only the first is
imported.

An item whose component the editor does not offer at all is imported as it
is, shown as unavailable and saved back unchanged, so a dashboard keeps it
until the component is offered again. In `FlowDashApp` every user gets the same
components, so such an item cannot run for anyone. If you embed `FlowDash` and
restrict users by giving each a smaller set of components instead of passing
`authorize_component`, a component one user lacks may be one another has: pass
`import_unknown_components=False` so that importing treats those items like
restricted ones. `authorize_component` remains the better mechanism, since a
known but denied component is then shown as restricted rather than unavailable.

A component without rules may be used by everyone who can edit a dashboard,
even under `default_allow = False`: the default policy governs pages and
dashboards, while unrestricted components (including the built-in widgets) stay
usable building blocks. A standalone `FlowDash` applies whatever check you pass
as `authorize_component`, a callable that takes the component's
`RegistryEntry` and returns whether it may be used:

```python
from panel_flowdash import FlowDash
from panel_flowdash.auth import entry_authorized, resolve_identity

identity = resolve_identity()
editor = FlowDash(
    components,
    authorize_component=lambda entry: entry_authorized(entry, identity),
)
```

---

## Restricting dashboards

To share a dashboard or report, click **Share** in the dashboard bar or in its
card's menu on Browse, or open **Settings** and pick **Sharing**. All of them open the
same **Dashboard settings** dialog. The Sharing section is only offered to people allowed to
administer that dashboard.

The section has:

- a **Link** to the dashboard with a **Copy link** button;
- **Add people or groups**, which suggests the users and groups the project knows
  about (the current identity's names and groups, `user_groups` and
  `admin_groups`). Press Enter to add any other name. A name the project knows
  only as a group is added as a group; prefix an unknown group with `group:`;
- one row per person or group with a role: **Can view**, **Can edit** or
  **Blocked**, or **Remove**. The owner has a fixed **Owner** row;
- **Everyone in the project can view**, shown when the project's default policy
  allows access.

The roles map onto the dashboard's `Permission`:

| Role | Stored in |
|------|-----------|
| Can view | `allow_users` / `allow_groups` |
| Can edit | `allow_edit_users` / `allow_edit_groups` |
| Blocked | `deny_users` / `deny_groups` |

A blocked person or group is always blocked, even if they are listed above with
another role or belong to a group that is: deny always wins. A name that the
stored rules list under several roles is shown with the strongest one (Blocked,
then Can edit, then Can view) and saved with only that one.

**Everyone in the project can view** is on when the dashboard has no view rules,
so the project default lets everyone view. Turning it off limits viewing to the
people and groups with **Can view**, plus editors and the owner. When nobody has
**Can view**, the dialog stores the owner as the only view rule, so the dashboard
stays private to its owner and editors. With the switch on, **Can view** entries
add nothing and are dropped when you save. Under a default-deny policy there is
nothing per dashboard that opens it to everyone, so the switch is not shown and
only the people listed can view.

Changes to sharing apply when you click **Save settings**, and only if the rules
changed. **Delete**, below the sections, asks you to type the dashboard's name
before deleting it.

Sharing changes the read model from "my dashboards" to "dashboards I own plus
dashboards shared with me": Browse and the navigation menu list every
dashboard the current identity is authorized to open.

Opening the link to a dashboard you may not see explains that it is not shared
with you and names its owner (their login, so you know whom to ask), but never
its title or contents. A link to a dashboard that does not exist says so instead
and suggests accessible dashboards with a similar title or id. With
`JSONFolderAssetStore`, whose ids are derived from titles and so can be
guessed, a dashboard you may not see gets that same not-found page, so trying
`/asset/<some-title>` does not reveal whether such a dashboard exists or who owns
it. The same goes in any store for a dashboard saved under an id you chose
yourself, such as the slugs an example seeds its dashboards under, rather than
one the store made. A custom store whose ids can be guessed opts into this by
setting `random_ids = False`, and one that makes random ids of its own form
overrides `guessable_id`.

### Sharing edit rights

The **Can edit** role is stored as `allow_edit_groups` and `allow_edit_users` on
the dashboard's `Permission`. An editor may:

- view the dashboard, even when the view rules do not name them;
- open it in edit mode (the **Edit** action, or an `?edit=true` link), change
  tiles, wiring and the dashboard settings, and save.

An editor may not rename, delete or re-share the dashboard; those stay with its
administrators (below), so an editor cannot lock the owner out or hand the
dashboard to someone else. Deny rules win over edit rights too. Edit rules only
add editors, they do not restrict who else may view: a dashboard with editors
and no view rules still follows the project default policy for everyone else.

```python
from panel_flowdash import Permission

store.set_permission(
    asset_id,
    Permission.from_spec(allow_groups=["sales"], allow_edit_groups=["sales-leads"]),
)
```

Editors can always [inspect tile outputs](embed-the-editor.md#inspecting-outputs)
when the editor has `inspect_outputs` on; people who may only view need the
dashboard's **Viewers can inspect outputs** setting.

---

## Who can administer a dashboard

Renaming, deleting and re-sharing a dashboard are *administration* actions,
distinct from viewing and editing it. Only the dashboard's owner and members of
the configured **admin groups** (see below) may administer it, and they may
always edit it too. Without admin groups
only the owner can. In a local, auth-less deployment every session resolves to
the same system user, who owns every dashboard it creates, so that deployment
stays fully editable.

Dashboards created before OAuth was enabled are owned by the system user; add
an admin group to keep administering them once users sign in. A user with view-only access who
follows an edit link is silently downgraded to view mode, and the edit-only
controls are hidden. Editors get edit mode and the settings dialog, but not the
share button, the Sharing section, renaming or the Delete action.

---

## Project-level configuration

Group discovery and the default policy are configured with module-level names in
the project's `__init__.py`. The serve command reads them at startup. All are
optional; omitting them reproduces the default behavior.

```python
# my_project/__init__.py

# Extra claim keys to read group membership from (defaults to groups and roles).
group_claims = ["cognito:groups"]

# Static user-to-group mapping, unioned with claim- and callback-derived groups.
user_groups = {
    "alice@example.com": ["finance", "admins"],
    "svc-runner": ["admins"],
}

# Groups whose members may administer any dashboard.
admin_groups = ["admins"]

# Default access policy for resources with no rules. True (allow) is the
# default; set False to make everything private unless explicitly shared.
default_allow = True

# Optional callback for dynamic group resolution. Receives the partially
# resolved Identity and returns extra group names.
def resolve_groups(identity):
    if identity.user.endswith("@example.com"):
        return ["employees"]
    return []
```

| Name | Type | Default | Description |
|------|------|---------|-------------|
| `group_claims` | `list[str]` | `["groups", "roles"]` | `user_info` claim keys to read groups from. Values may be lists or comma/space-separated strings. |
| `group_map` | `dict[str, str \| list[str]]` | `{}` | Maps IdP group values (such as Entra GUIDs or Okta names) to FlowDash group names. |
| `unmapped_groups` | `"pass" \| "drop"` | `"pass"` | Whether IdP group values absent from `group_map` are kept as-is or dropped. |
| `entra_graph` | `EntraGraphConfig \| dict` | `None` | Microsoft Graph credentials (`tenant_id`, `client_id`, `client_secret`) for Entra ID >200-group overage lookups. |
| `group_header` | `str \| None` | `None` | Reverse-proxy groups header (e.g. `X-Forwarded-Groups`), read only from peers in `trusted_proxies`. |
| `user_groups` | `dict[str, list[str]]` | `{}` | Static user-to-group mapping. |
| `admin_groups` | `list[str]` | `[]` | Groups that may administer any dashboard. Empty means only owners administer their dashboards. |
| `default_allow` | `bool` | `True` | Access policy for resources with no rules. Must be a bool (or the string `"true"`/`"false"`). |
| `resolve_groups` | `callable` | `None` | Dynamic group resolution given the `Identity`. |

A single string where a list is expected (`admin_groups = "admins"`) is read as
one name.

Admins can set `default_allow`, `admin_groups` and each person's groups in the
browser too, under Admin, Permissions, which writes the project file's
`permissions` section. `default_allow` and `admin_groups` from the file apply
when `__init__.py` does not set them (a value set in code shows locked in the
admin view), and a person's groups there are added to the others. See the
[Project File reference](../reference/project-file.md#built-in-sections).

---

## Choosing a default policy

The `default_allow` flag decides what happens for a page or dashboard that
declares no rules:

- **Allow (default).** Unrestricted resources are open to everyone; add rules
  only where you need to lock something down. Best when most content is public
  and a few pages are sensitive.
- **Deny.** Unrestricted resources are hidden unless a rule grants access
  (dashboard owners always keep access to their own). Best when content is
  private by default and sharing is explicit.

Set it once in `__init__.py`:

```python
default_allow = False
```

---

## Recipes

**Lock down a page to one group**

```python
@register(page=True, title="Board Pack", allow_groups=["board"])
def app():
    ...
```

**Publish a page to everyone except a group**

```python
@register(page=True, title="Internal Roadmap", deny_groups=["contractors"])
def app():
    ...
```

**Private-by-default project with an admin team**

```python
# __init__.py
admin_groups = ["platform-admins"]
default_allow = False
```

Nothing is visible until a page declares `allow_*` rules or a dashboard is
explicitly shared, and only owners and `platform-admins` can administer
dashboards.
