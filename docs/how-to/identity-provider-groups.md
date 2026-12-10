# Use Your Identity Provider's Groups

FlowDash uses group names everywhere permissions apply: sharing dashboards and
reports, restricting code-authored pages and components, deciding who gets the
assistant (`assistant_groups`), limiting which AI models each team sees and
granting admin rights (`admin_groups`). Instead of maintaining those memberships
by hand, read them from your identity provider (IdP) at sign-in and map them to
short FlowDash group names.

This guide covers:

- mapping IdP group values (such as Entra ID object-ID GUIDs or Okta group names)
  to FlowDash group names;
- configuring **Okta** and **Microsoft Entra ID** with Panel's OAuth providers;
- handling **Entra ID group overage** when a user belongs to more than 200 groups;
- supporting **SAML** environments through an OIDC bridge or a trusted reverse
  proxy header.

For how FlowDash evaluates permissions once groups are resolved, see
[Manage Permissions](manage-permissions.md) and
[Permissions and Groups](../concepts/permissions.md).

---

## Map IdP groups to FlowDash group names

When someone signs in with OAuth/OIDC, FlowDash reads group values from
`pn.state.user_info` using `group_claims` (`["groups", "roles"]` by default).
Two settings translate those values into FlowDash group names:

- `group_map`: maps an IdP group value to one FlowDash group name or a list of
  them. Mapping an IdP value to `[]` drops that value.
- `unmapped_groups`: `"pass"` (the default, keeping existing deployments
  unchanged) keeps IdP group values that are not in `group_map` as-is; `"drop"`
  discards any IdP group value not listed in `group_map`.

Set them in the project file's `permissions` section:

```yaml
# flowdash.yaml
permissions:
  admin_groups: [admins]
  assistant_groups: [analysts, admins]
  group_claims: [groups, roles]
  group_map:
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": analysts
    "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": [analysts, admins]
  unmapped_groups: drop
```

Or set the same names in the project's `__init__.py` (or on
`panel_flowdash.AuthConfig`), which takes precedence over `flowdash.yaml` and
locks those fields against edits from the project file:

```python
# my_project/__init__.py
admin_groups = ["admins"]
group_claims = ["groups", "roles"]
group_map = {
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": "analysts",
    "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": ["analysts", "admins"],
}
unmapped_groups = "drop"
```

`group_map` and `unmapped_groups` apply to groups coming from OIDC/OAuth claims,
Microsoft Graph overage lookups and a trusted proxy `group_header`. Groups you
assign directly in `user_groups`, `permissions.people` or a `resolve_groups`
callback are not dropped. Target group names listed in `group_map` also appear
as suggestions in the sharing dialog and Admin pickers before anyone from those
groups signs in.

---

## Okta (OIDC)

Panel ships a built-in `okta` OAuth provider (`--oauth-provider okta`).

### 1. Include groups in the Okta ID token

Panel decodes the OIDC `id_token` first when the token endpoint returns one and
populates `pn.state.user_info` from its claims, so Okta must include the
`groups` claim in the **ID token**:

- **Org Authorization Server**: in your Okta OIDC application's **Sign On** tab,
  add a **Groups claim filter** named `groups` (for example, matching prefix
  `flowdash-` or regex `.*`).
- **Custom Authorization Server** (such as `default`): under **Security -> API
  -> Authorization Servers -> Claims**, add a claim named `groups`, set
  **Include in token type** to **ID Token** (Always) and **Value type** to
  **Groups**.

### 2. Serve FlowDash with Okta

```bash
export PANEL_OAUTH_SCOPE="openid,email,profile,groups"
flowdash serve my_project/ \
  --oauth-provider okta \
  --oauth-key "$OKTA_CLIENT_ID" \
  --oauth-secret "$OKTA_CLIENT_SECRET" \
  --oauth-extra-params '{"url": "company.okta.com", "server": "default"}' \
  --cookie-secret "$PANEL_COOKIE_SECRET" \
  --oauth-encryption-key "$PANEL_OAUTH_ENCRYPTION_KEY"
```

If you use Okta's Org Authorization Server instead of a custom one, pass
`"server": ""` in `--oauth-extra-params`. With multiple processes, every process
must receive the same `--cookie-secret` and `--oauth-encryption-key`.

### 3. Map Okta group names

Okta emits human-readable group names. You can use them directly (with the
default `unmapped_groups: pass`), or normalize them to short internal names and
drop unrelated corporate groups:

```yaml
# flowdash.yaml
permissions:
  admin_groups: [admins]
  group_map:
    "Okta - FlowDash Admins": [admins, analysts]
    "Okta - Data Analysts": analysts
    "Okta - Finance Viewers": finance
  unmapped_groups: drop
```

---

## Microsoft Entra ID (OIDC)

Panel ships a built-in `azurev2` provider for Microsoft Entra ID v2.0 endpoints
(`--oauth-provider azurev2`).

### 1. Emit groups in the Entra ID token

In the Azure portal, open your **App registration**:

1. Under **Authentication**, add the redirect URI for your FlowDash server.
2. Under **Token configuration**, select **Add groups claim**, choose the group
   types to include (typically **Security groups** or **Groups assigned to the
   application**) and ensure **Group ID** is enabled for the **ID** token.

By default, Entra ID emits each group as its object-ID GUID (lowercase UUID),
not its display name.

### 2. Serve FlowDash with Entra ID

```bash
export AAD_TENANT_ID="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
flowdash serve my_project/ \
  --oauth-provider azurev2 \
  --oauth-key "$ENTRA_CLIENT_ID" \
  --oauth-secret "$ENTRA_CLIENT_SECRET" \
  --cookie-secret "$PANEL_COOKIE_SECRET" \
  --oauth-encryption-key "$PANEL_OAUTH_ENCRYPTION_KEY"
```

### 3. Map Entra object-ID GUIDs to FlowDash groups

Map the Entra group object IDs to readable FlowDash group names and set
`unmapped_groups: drop` so raw GUIDs for unrelated directory groups are ignored:

```yaml
# flowdash.yaml
permissions:
  default_allow: false
  admin_groups: [admins]
  group_map:
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": analysts
    "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": [analysts, admins]
    "7a2b0b09-3e8d-4b9c-8a19-333333333333": finance
  unmapped_groups: drop
```

### 4. Handle Entra ID group overage (>200 groups)

When a signed-in user belongs to more than 200 Entra ID groups, Entra omits the
`groups` array from the ID token and adds `_claim_names` (naming `groups`)
and/or `hasgroups: true` instead.

Without extra configuration, FlowDash detects the overage, logs a warning and
leaves the user with no groups from that claim (sign-in is never blocked). You
have two ways to handle users in more than 200 groups:

#### Option A: Fetch overage groups from Microsoft Graph

Grant an Entra App Registration the **Microsoft Graph application permission**
`GroupMember.Read.All` (with admin consent), export its client secret in an
environment variable and add `entra_graph` under `permissions` in
`flowdash.yaml`:

```yaml
# flowdash.yaml
permissions:
  admin_groups: [admins]
  group_map:
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": analysts
    "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": admins
  unmapped_groups: drop
  entra_graph:
    tenant_id: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
    client_id: 11111111-2222-3333-4444-555555555555
    client_secret: ${ENTRA_GRAPH_CLIENT_SECRET}
    timeout: 5        # total seconds for a Graph lookup (default: 5)
    cache_ttl: 3600   # seconds to cache per login (default: 3600)
```

You can also pass `entra_graph` as a `panel_flowdash.EntraGraphConfig` (or
mapping) on `AuthConfig` or in `__init__.py`. In `flowdash.yaml`,
`client_secret` must be a `${VARIABLE}` reference or a Fernet-encrypted secret;
plain-text secrets are rejected at startup.

How overage lookups behave at runtime:

- **Only on overage**: users whose ID token already includes `groups` never
  trigger a Graph call.
- **Once per login**: FlowDash requests transitive group IDs from
  `GET /v1.0/users/{oid}/transitiveMemberOf/microsoft.graph.group?$select=id`
  (following `@odata.nextLink` pages on `graph.microsoft.com`), runs the IDs
  through `group_map` and `unmapped_groups`, and caches the result per login
  (keyed by the ID token's login claims) for `cache_ttl` seconds. Signing out
  and back in fetches fresh memberships.
- **Fail-safe on errors**: all HTTP requests for a lookup (token exchange plus
  pagination) share the `timeout` budget, HTTP redirects are refused so bearer
  tokens never leave Microsoft's endpoints, and timeouts, HTTP errors or missing
  credentials are logged (never printing secrets) and fall back to no overage
  groups so sign-in is never blocked. Failed calls are not cached, so recovery
  takes effect on the next request.

#### Option B: Avoid overage with App Roles or assigned-group filtering

If you prefer not to grant `GroupMember.Read.All`:

- Configure **Groups assigned to the application** in Entra ID so the token only
  carries groups assigned to FlowDash (staying well under 200).
- Or define **App Roles** on the Entra App Registration (for example `analysts`,
  `admins`) and restrict `group_claims` to `["roles"]`:

```yaml
# flowdash.yaml
permissions:
  group_claims: [roles]
  admin_groups: [admins]
```

When `"groups"` is not in `group_claims`, FlowDash skips overage detection and
never warns or calls Microsoft Graph.

---

## SAML identity providers

Panel does not include a built-in SAML 2.0 authentication provider. Two routes are
supported when your organization uses SAML:

### Recommended: put an OIDC bridge in front of SAML

Expose an OIDC client to Panel while federating SAML upstream:

- **Okta and Microsoft Entra ID** both support OIDC natively for the same
  directory and groups as SAML. Prefer registering FlowDash as an OIDC app as
  shown above.
- **SAML-only IdPs** (such as AD FS, Shibboleth or legacy enterprise IdPs) can
  be bridged with an OIDC broker such as **Keycloak** or **Dex**, then connected
  to FlowDash with Panel's `--oauth-provider generic`.

This gives FlowDash full per-user identity (`pn.state.user`), group claims,
dashboard ownership, admin access and per-person spend limits.

### Alternative: reverse proxy passing a groups header

If a reverse proxy already terminates SAML (or enriches group membership
alongside Panel sign-in) and forwards a comma- or semicolon-separated header
such as `X-Forwarded-Groups`, FlowDash can read groups from that header when
the proxy's IP address is listed in `trusted_proxies`:

```python
# my_project/__init__.py
trusted_proxies = ["127.0.0.1"]
group_header = "X-Forwarded-Groups"
group_map = {
    "CN=Analytics,OU=Groups,DC=example,DC=com": "analysts",
    "CN=Admins,OU=Groups,DC=example,DC=com": "admins",
}
unmapped_groups = "drop"
```

You can also set `group_header`, `group_map` and `unmapped_groups` in
`flowdash.yaml`'s `permissions` section while listing the proxy in
`trusted_proxies` in `__init__.py` (or `FlowDashApp(trusted_proxies=[...])`).

Security requirements for `group_header`:

- **Trusted peers only**: FlowDash reads `group_header` from the real HTTP
  request (never from Bokeh's session-token payload) and ignores it completely
  unless the TCP socket peer IP is in `trusted_proxies`. If `group_header` is
  set without `trusted_proxies`, FlowDash logs a warning and ignores the header.
- **Strip incoming client headers at the proxy**: configure your proxy (for
  example nginx `proxy_set_header X-Forwarded-Groups $auth_groups;`) to
  overwrite or clear the header on every incoming request so clients cannot
  inject groups.
- **Groups only, not sign-in**: `group_header` supplies group membership only;
  it never sets the signed-in user or bypasses FlowDash's sign-in checks. Panel
  still requires an authentication provider (OAuth, a basic-auth users file or a
  custom Panel `AuthProvider`) for distinct user identities, private dashboards,
  admin access and per-person spend limits.
