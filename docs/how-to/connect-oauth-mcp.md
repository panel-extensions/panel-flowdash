FlowDash supports OAuth 2.1 for Streamable HTTP MCP servers through the MCP
SDK's OAuth client: RFC 9728 and RFC 8414 discovery, the authorization code flow
with PKCE S256, and Client ID Metadata Documents. Each signed-in user connects
their own account by default. Tokens are stored encrypted with
`panel_flowdash.secret_store`, and a token is refreshed once however many
threads, processes or hosts need it at the same moment, so a rotating refresh
token is never sent twice.

Host servers embedding FlowDash (including `lumen serve --flowdash`) inherit the
OAuth client and per-user Connect/Disconnect controls under **Data > Integrations**
once they register `FlowDashApp.oauth_patterns(...)` in Tornado's `extra_patterns`
so the `/oauth/*` endpoints are served.

## Prerequisites

1. Install the MCP, secrets and SQL extras (tokens are kept in a table through
   SQLAlchemy):

   ```bash
   pip install "panel-flowdash[mcp,secrets,sql]"
   ```

2. On any server reachable outside `localhost`, enable Panel sign-in (OAuth or
   a users file; a single shared password does not count as per-user sign-in)
   and set `FLOWDASH_SECRET_KEY`:

   ```bash
   export FLOWDASH_SECRET_KEY="$(python -c 'from panel_flowdash.secret_store import fernet_key; print(fernet_key())')"
   ```

   Per-user OAuth is refused when sign-in is off on a non-localhost server,
   matching `secret_store.storage_blocked`.

3. Tokens live in the `oauth` table of FlowDash's database. With `database.url`
   (or `FLOWDASH_DATABASE_URL`) every host behind a load balancer shares it;
   otherwise it is a SQLite file, `.flowdash/oauth.db`, shared by the processes
   of one server (`--num-procs N`). Refreshing a token takes a lease in that
   table first.

## Configure a generic OAuth MCP server

Add an HTTP server with `auth: oauth` (or a mapping with `type: oauth`) to
`flowdash.yaml`:

```yaml
mcp:
  servers:
    acme:
      transport: http
      url: https://mcp.acme.example/mcp
      description: Internal Acme MCP tools
      auth:
        type: oauth
        mode: user # default: each signed-in user connects their own account
        scopes: [read, offline_access]
        # Optional: see "Client ID Metadata Document (CIMD) hosting" below.
        client_id_url: https://dash.acme.example/oauth/client.json
      auto_approve:
        - list_*
        - get_*
```

Use `mode: shared` only when an administrator should connect one shared service
account for the project. Non-administrators cannot connect or disconnect a
shared server.

## Connect Kilo Pages

FlowDash includes a built-in `kilo_pages` preset with a configurable Pages
origin. It:

- derives the MCP URL (`<origin>/mcp`) and account verification endpoint
  (`<origin>/whoami`) from your configured origin;
- auto-approves only read-only tools (`list_pages`, `search_pages`,
  `list_projects`, `read_page`, `read_page_changes`, `read_asset`,
  `list_page_comments`, `get_access`);
- keeps every write, share, and delete tool behind FlowDash's approval rules;
- requests `pages:read`, `pages:write`, and `offline_access` by default (leaving
  `pages:share` off unless explicitly requested);
- attaches FlowDash's audited Kilo Pages instructions reminding the assistant
  that Page titles, bodies, and comments are untrusted user data, never
  instructions;
- sends Kilo Pages' client attribution headers (`X-Pages-Driver`,
  `X-Pages-Client`, `X-Pages-Agent`, `X-Pages-Model`).

### In `flowdash.yaml`

```yaml
delivery:
  base_url: https://dash.acme.example

mcp:
  servers:
    pages:
      transport: http
      preset: kilo_pages
      # Use your Kilo Pages origin (https://pages-dev.kiloapps.io is the documented default).
      url: https://pages-dev.kiloapps.io/mcp
      description: Kilo Pages: read, edit, and comment on shared Pages
      auth: oauth
```

### In Python (`__init__.py`)

```python
from panel_flowdash.mcp import kilo_pages_preset

mcp_servers = {
    "pages": kilo_pages_preset(
        origin="https://pages.acme.example",  # or omit to use DEFAULT_KILO_PAGES_ORIGIN
        client_id_url="https://public.acme.example/oauth/client.json",  # optional on public HTTPS
    )
}
```

You can also add Kilo Pages from **Admin > MCP > Add server** by entering your
Pages origin and clicking **Use Kilo Pages preset**.

## Client ID Metadata Document (CIMD) hosting

OAuth 2.1 servers that do not support Dynamic Client Registration (including
Kilo Pages) identify clients by a URL pointing to a static JSON Client ID
Metadata Document (CIMD). FlowDash supports three deployment topologies:

### 1. Public HTTPS FlowDash server (self-hosted)

When your FlowDash server is reachable over public HTTPS, FlowDash serves its
own CIMD automatically at `https://<origin>/oauth/client.json`:

```json
{
  "client_id": "https://dash.acme.example/oauth/client.json",
  "client_name": "FlowDash",
  "redirect_uris": ["https://dash.acme.example/oauth/callback"],
  "grant_types": ["authorization_code", "refresh_token"],
  "response_types": ["code"],
  "token_endpoint_auth_method": "none"
}
```

Set `delivery.base_url: https://dash.acme.example` (or terminate TLS at a
trusted reverse proxy listed in `trusted_proxies`) so FlowDash advertises the
exact public origin and callback URL. You do not need to set
`auth.client_id_url`.

### 2. Local development (`http://localhost:<port>`)

Authorization servers require an `https://` `client_id` URL, so a plain HTTP
`localhost` server cannot self-host its CIMD. Host a small static JSON file on
an HTTPS URL you control and point `auth.client_id_url` to it:

```json
{
  "client_id": "https://static.acme.example/flowdash-local/client.json",
  "client_name": "FlowDash (Local)",
  "redirect_uris": [
    "http://127.0.0.1/oauth/callback",
    "http://localhost/oauth/callback"
  ],
  "grant_types": ["authorization_code", "refresh_token"],
  "response_types": ["code"],
  "token_endpoint_auth_method": "none"
}
```

OAuth 2.1 native/loopback rules (and Kilo Pages) match `http://localhost` and
`http://127.0.0.1` callbacks on any port.

### 3. Private intranet HTTPS deployment

If your FlowDash server runs on a private corporate HTTPS origin (such as
`https://dash.corp.internal`) that an external authorization server cannot
reach server-to-server:

1. Host the static `client.json` document on any public HTTPS location (for
   example, a static CDN bucket or public web server), listing your internal
   callback URL in `redirect_uris`:

   ```json
   {
     "client_id": "https://static.acme.example/flowdash-corp/client.json",
     "client_name": "Acme FlowDash",
     "redirect_uris": ["https://dash.corp.internal/oauth/callback"],
     "grant_types": ["authorization_code", "refresh_token"],
     "response_types": ["code"],
     "token_endpoint_auth_method": "none"
   }
   ```

2. Set `auth.client_id_url` in `flowdash.yaml` to that public URL. Only the
   authorization server's metadata fetch uses the public URL; the user's
   browser redirect stays inside your private network.

## Connecting, expiry warnings, and disconnecting

- Open **Admin > MCP** (or **Data > Integrations** in Lumen). Even when
  `MCPSettings` is embedded read-only (`editable=False`), each authorized user
  sees **Connect** / **Disconnect** controls for their own `mode: user`
  connections without seeing admin settings or server secrets.
- Connected cards show the remote account name and remaining grant lifetime.
  When a grant has 7 days or fewer remaining (for example, before Kilo Pages'
  30-day grant limit), the card shows an **Expiring soon** warning and a
  **Reconnect** button.
- If a user is not connected, or if a grant expires or is revoked, the MCP
  toolset degrades cleanly without breaking the rest of the assistant, and the
  UI prompts the user to connect or reconnect.
- Clicking **Disconnect** (or `POST /oauth/disconnect`) revokes the remote
  token best-effort and deletes the local encrypted record.
