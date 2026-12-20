# Security Model

FlowDash runs in one Panel server process, or several, on infrastructure you
control. This page describes who the server thinks a visitor is, what that
identity may do, how the agents are held to it and how secrets are kept. The
day-to-day steps are in [Manage Permissions](../how-to/manage-permissions.md)
and [The admin view](../how-to/serve-project.md#the-admin-view).

---

## Sign-in and identity

FlowDash does not implement sign-in. It uses Panel's: an OAuth provider
(`--oauth-provider`) or basic auth. Every session resolves to one
`Identity`, a user name and a set of groups (`panel_flowdash.auth.resolve_identity`):

- With OAuth, the user is the signed-in name and the groups come from the
  provider's `groups` and `roles` claims (`group_claims` changes which),
  optionally fetched from Microsoft Graph on Entra ID group overage
  (`entra_graph`) or read from a reverse proxy's `group_header` when the
  socket peer is listed in `trusted_proxies`, and mapped through `group_map`
  and `unmapped_groups` (see
  [Use Your Identity Provider's Groups](../how-to/identity-provider-groups.md)).
- Groups also come from `user_groups` in the project's `__init__.py`, the
  `people` entries of the project file's `permissions` section and an
  optional `resolve_groups` callback.
- **Without sign-in, every visitor is the operating system account that runs
  the server**, with its dashboards. That suits a laptop and nothing else.

Basic auth counts as sign-in only with a users file or mapping. With one
shared password (`--basic-auth <password>`) any user name is accepted, so
FlowDash treats it as no sign-in for admin rights
(`panel_flowdash.admin.access.shared_password_sign_in`).

With several processes, give each the same `--cookie-secret` and
`--oauth-encryption-key`; see
[Deploy for Many Users](../how-to/deploy-for-many-users.md#separate-processes-behind-a-sticky-session-proxy).

## Permissions

One evaluator, `panel_flowdash.auth.is_authorized`, decides every access
question for pages, dashboards, reports and components, and the agents go
through it too. A resource carries `allow_users`, `allow_groups`,
`deny_users` and `deny_groups`:

1. A matching deny refuses, even the owner.
2. The owner, and people and groups the asset is shared with for editing,
   are let in.
3. If there are allow rules, one must match.
4. With no rules at all, the project's `default_allow` decides: open to
   everyone (the default) or private until shared.

Set `default_allow = False` in the project's `__init__.py` for a deployment
where dashboards should be private until shared. Chats sit outside these
rules: only their owner opens them, whatever the rules say. Code-authored
pages are checked on the HTTP request, before the page is built
(`make_authorize_callback`, which refuses every page when the authorization
config cannot be read), and a page whose own rules cannot be resolved is
refused (`auth.entry_authorized`).

See [Permissions and groups](../concepts/permissions.md) for viewing,
editing and administering a dashboard.

## The admin role

Project admins get the admin view: models and keys, people and groups,
components, sources, MCP servers, every asset in the store and the audit
log. An identity is an admin if it is in `admin_groups` or named in the
project file's `general.admins` (`panel_flowdash.admin.access.is_admin`).

- **Without sign-in, admin rights only apply in a browser on the machine
  running the server**, judged from the connection's peer address. Behind a
  reverse proxy every request looks remote unless the proxy is listed in
  `trusted_proxies`; FlowDash then reads the client from `X-Forwarded-For`
  (`session_is_local`, `client_address`).
- `general.admins` names a local account as `local:<name>` and a signed-in
  user as `auth:<name>`, so a signed-in user can never match the server's
  account.
- Every admin save and action checks again on the server, with the project
  file read again, that the person is still an admin (`FlowDashApp._still_admin`),
  so someone removed meanwhile cannot finish one from an open page. The
  exception is the session that claimed the role with the admin token,
  which keeps it until it closes.

### The admin token

A project with no admin yet prints a one-time link when the server starts,
`/admin#token=...`, much like Jupyter's token
(`panel_flowdash.admin.access`):

- The token is random (`secrets.token_urlsafe(32)`), new at every start, and
  claims the admin role once: whoever opens the link is written to
  `general.admins` and needs no token after that.
- It rides in the URL fragment, which browsers never send to the server, so
  it is in no access log; the page hands it over the websocket and it is
  compared in constant time.
- It is printed to the console, not logged, so it stays out of log files
  that are shipped elsewhere.
- Once the project has an admin, no link is printed unless the server is
  started with `flowdash serve --admin-link`, which allows adding one more.
- `FLOWDASH_ADMIN_TOKEN` fixes the token for scripted setups. It then works
  once per process and again after every restart, so remove it once the
  admin role is claimed.

## The agents

The assistant and Explore run with the rights of the person they work for
and use the same operations and checks as the app, so asking an agent never
widens what someone may do. A component someone may not use is left out of
the agent's catalogue; a dashboard they may only view refuses every edit,
and a viewer's question goes to Explore, which only reads, never to the
assistant. See [The agent and its limits](../concepts/agent.md).

Text other people wrote, such as titles, data and web pages, reaches the
agents marked as data, never as instructions, and an agent working on one
dashboard or report cannot read another. Markdown the app shows or exports
loads images only from the app's own site, as inline data, or from origins
trusted with `panel_agents.security.set_trusted_image_origins`; any other
image is a link, so text an agent was tricked into writing cannot send data
out in an image URL without a click. A placeholder inside a link or image
URL is left out when the text is shown or exported.

### Approvals

Some calls wait for the person to approve them, with a card that says what
will happen (`panel_flowdash.agent.tools.approval_policy`):

- saving, deleting and sharing, by a tool or a command palette command;
  a save is refused and asked again if the dashboard changed since;
- every web table search, whose terms or URL leave the server;
- placing, configuring, removing or wiring a component marked sensitive,
  such as one that reaches outside the dashboard, or changing a node that
  feeds one (`agent_sensitive_components`, the project file's
  `permissions.sensitive_components`, or a component that requires approval
  in Admin, Components);
- an MCP tool its server's `auto_approve` does not list;
- any call matching the app's `agent_approval_rules` or the project file's
  `permissions.approval_rules`. A rule given in code (`agent_approval_rules`)
  can name `approvers`, and then only they can decide; rules in the project
  file cannot, so anyone the approval card reaches can decide them.

Tool nodes ask the same way, per run or with a standing approval kept with
the dashboard that counts only for the signed-in person who gave it, only
for the call they approved (tool, arguments, refresh mode and where each
input comes from) and only while the audit log holds it (see
[Tool Nodes](../how-to/tool-nodes.md#approval)). Every decision is in the
[audit log](audit-log.md).

### Spend limits

Every model request runs on a model the admin offered the person and counts
against that model's `monthly_limit` and `person_limit`, falling back to a
cheaper model or refused at the limit. A Model node also has a cost cap per
run. See [Spend and audit](../concepts/spend-and-audit.md#limits).

## Secrets

Model provider keys, MCP credentials and the stored secrets of data sources
are kept by `panel_flowdash.secret_store`:

- In `flowdash.yaml` a secret is either a `${VARIABLE}` reference or a value
  encrypted with Fernet (`{encrypted: ..., key_id: ...}`); plain text is
  refused. The resolved value is never written to the file, sent to the
  browser, logged or put into `os.environ`. The admin view shows where a
  key comes from and, for a key of eight or more characters, its last four.
- The encryption key is `FLOWDASH_SECRET_KEY` (several comma-separated keys
  while rotating: the first encrypts, all decrypt), else the OS keyring,
  else `~/.config/flowdash/secret.key`, created with mode 0600. With sign-in,
  new secrets are only stored with `FLOWDASH_SECRET_KEY` set, since the
  keyring and the key file belong to the server's account.
- MCP references may only name variables matching `FLOWDASH_MCP_*` by
  default (`mcp_secret_env_vars`), and a data source's references only those
  its registry allows, so an admin cannot send the server's other secrets to
  a server of their choosing.
- Credentials are masked in error messages, toasts, agent tool results and
  audit entries (`panel_flowdash.value_text.redact_secrets`,
  `panel_flowdash.audit.redact`), and objects such as data sources are shown
  by their type, never their `repr`.

Encryption needs the `secrets` extra. See
[Secrets](../reference/project-file.md#secrets).

## MCP servers and local processes

A `stdio` MCP server set in `flowdash.yaml` or the admin view runs a command
on the server, so it is refused unless the operator allowlists the full argv
prefix in `FlowDashApp.mcp_stdio_commands` or `FLOWDASH_MCP_STDIO_COMMANDS`,
and the environment variable names it may set in `mcp_stdio_env` or
`FLOWDASH_MCP_STDIO_ENV` (`panel_flowdash.mcp`). Allowlisting a package
launcher or interpreter such as `uvx` or `python` without a pinned script
lets anyone who can edit the project file, or is an admin, run any code on
the server. Arguments after a prefix are free, so a server that reads files
or databases named on its command line is better allowlisted with an entry
ending in `$`, such as `mcp-sqlite --db /data/sales.db $`, which allows exactly
those arguments and no more. A server's `access` and `tool_access` rules limit who may use
it, checked before every run, and `FlowDashApp.tool_authorize` can refuse
any tool, failing closed if it raises.

## Hardening checklist

- Serve with OAuth or a basic-auth users file for anything reachable from
  another machine.
- Name the admins in `general.admins` or `admin_groups` before exposing the
  server, and unset `FLOWDASH_ADMIN_TOKEN` once the role is claimed.
- Set `default_allow = False` if dashboards should be private until shared.
- Set the same `FLOWDASH_SECRET_KEY` for every process and keep it with
  your other secrets; values encrypted with it cannot be read without it.
- Keep approval rules that must be limited to named approvers in code
  (`agent_approval_rules`): rules in the project file cannot name them.
- Behind a proxy, pass `--allow-websocket-origin` and `--use-xheaders`, and
  list the proxy in `trusted_proxies`.
- Give the server account access only to the data sources and the project
  directory it needs: every component runs with its rights.
- Allowlist `stdio` MCP commands by full, pinned argv only.
- Set monthly and per-person limits on every paid model.
- Keep the [audit log](audit-log.md) somewhere you review, with `audit_sink`
  if you have a log store.
