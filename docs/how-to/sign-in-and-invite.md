# Sign In with Google and Invite People

With sign-in turned on, everyone who opens the app signs in first. The access
mode then decides who gets in: anyone who signs in (the default), only people
an admin invited, or anyone whose email is at one of your domains. Admins
invite people, change their role and revoke access in Admin › Users.

This guide uses Google. Any OAuth provider Panel supports works the same way
for invites and domains as long as it vouches for the email address: with an
`email_verified` claim (Google and most OpenID Connect providers), or GitHub
and GitLab, which only hand out verified addresses. An account whose provider
says its address is not verified is refused. Accounts without a verified
address can still sign in while the mode is "Anyone who signs in".

## Create a Google OAuth client

1. In the Google Cloud console, open **APIs & Services › Credentials** and
   create an **OAuth client ID** of type **Web application**.
2. Add `https://<host>/login` as an **Authorized redirect URI**, where
   `<host>` is the address people open the app at (add the path too if you
   serve under `--prefix`, e.g. `https://<host>/dashboards/login`). For a
   local test, add `http://localhost:5006/login`.
3. Keep the client ID and client secret. If the consent screen is in testing
   mode, add the accounts that should be able to sign in as test users, or
   publish it.

## Serve with sign-in

Panel needs the client, a cookie secret and an encryption key for the tokens
it keeps in the cookie. Make the last two once and keep them with your other
secrets; every process of a deployment needs the same values.

```bash
export PANEL_OAUTH_KEY=<client id>
export PANEL_OAUTH_SECRET=<client secret>
export PANEL_COOKIE_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
export PANEL_OAUTH_ENCRYPTION=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")

flowdash serve my_project --oauth-provider google \
  --oauth-redirect-uri https://<host>/login
```

`PANEL_OAUTH_PROVIDER=google` works in place of `--oauth-provider`, which is
how a host that builds its routes with `FlowDashApp.build_routes` and calls
`pn.serve` itself turns it on.

## Name the first admin

Admins always get in, whatever the access mode. Name the first one before you
turn invites on, either in the project file:

```yaml
general:
  admins: [auth:you@example.com]
```

or, when the project file is shared between deployments, in the environment:

```bash
export FLOWDASH_ADMINS=you@example.com     # several: a comma-separated list
```

`FLOWDASH_ADMINS` reads plain addresses as `auth:` names. Admins named either
way, and members of `admin_groups` through groups set in code, the project file
or Admin › Users, show a lock in Admin › Users: they can't be demoted or
revoked there. So does someone whose last sign-in brought an admin group from
the identity provider; remove them from that group at the provider. Users only
knows the provider's groups from that last sign-in, so a group added at the
provider since shows once they sign in again. Admins made in Admin › Users are
kept in the user directory and can be changed there.

## Choose who can sign in

Open Admin › Users and click **Change** on the summary bar:

- **Invited people only**: someone who signs in without an invite sees a
  "You haven't been invited" page that names who to ask, with buttons to sign
  in with another account or sign out.
- **Anyone with an email at these domains**: for example `example.com`. You
  can still invite people at other addresses.
- **Anyone who signs in**: everyone with an account at the provider. People
  still show up in Admin › Users, where you can make them admin or revoke them.

The project file can set the mode instead, and a value set there shows locked
in the dialog:

```yaml
users:
  access: invited            # invited, domains or signed_in
  domains: [example.com]     # for access: domains
  contact: Ana Ruiz <ana@example.com>   # named on the "not invited" page
```

The check runs on the server when a page of the app or its websocket opens,
again before each change or click an open page sends, and for the MCP sign-in
handlers, so a link to a dashboard does not get around it. Any
`authorize_callback` your own code sets must let the person in too. If the
user directory or the project file can't be read (a missing file is fine, but
one that can't be read, a directory where the file belongs or a folder on the
way that can't be opened is not), everyone is refused until it can, except
admins named in `FLOWDASH_ADMINS` (and in the project file, while it can be
read), and the first-admin link is not offered or accepted. Admin › Users then
shows the error rather than a mode, and the mode can't be changed until the
settings can be read again.

Each app in a process needs routes of its own: building a second app that
could answer any of the first's paths (the same routes, or a prefix such as
`/admin` that the first app serves) raises, also when the two share a project
but differ in the admins or groups set in code. `url_prefix` only tells the
sign-in gate which paths are the app's; the routes it returns are not prefixed,
so mount them under the prefix yourself:

```python
main = FlowDashApp.build_routes(project_dir="main")
other = FlowDashApp.build_routes(project_dir="other", url_prefix="/other")
pn.serve({
    **main,
    **{("/other" + route).rstrip("/") or "/": app for route, app in other.items()},
})
```

A server with only one app can use the server's own prefix instead
(`flowdash serve --prefix other`), which mounts everything.

The MCP sign-in routes of an app belong to the app whose prefix they sit under;
with several apps and no such prefix they refuse signed-in requests rather than
guess.

## Invite people

Click **Invite people**, paste one or more addresses (commas, spaces or new
lines between them), pick **Member** or **Admin**, optionally some groups and
a note, and click **Create invites and copy links**. The dialog lists one link
per person to send them, and a message to paste into an email. With email set
up (`delivery.smtp` in the project file, see
[Schedule Reports and Alerts](schedule-reports.md)) the button reads **Send
invites** and FlowDash emails the links.

The link only explains who invited them and starts the sign-in. The invite
belongs to the address: whoever signs in with that address (in any letter
case) gets in, with or without the link, and a forwarded link lets no one else
in. Invites don't expire; Pending invites shows how old each one is, with
buttons to copy the link again or remove it.

## Change roles and revoke access

Each person's row has a menu to make them admin or member, open their activity
in Audit and revoke access. Revoking ends their open sessions of the app: the next change or click their page
sends is dropped, the page's timers stop and the page is sent to the "not
invited" page; an idle tab follows within about 15 seconds. If you choose, you become the owner of
their dashboards and reports. Revoking also withdraws an invite they had not
used yet, so only an invite made after the revocation lets them back in.
Their private chats stay private. A revoked person stays in the list, with
**Restore access** to let them back in. **Remove from list** hides them but
keeps them refused, whatever the mode; only a new invite or a restore lets them
back in. Someone an open mode let in is not a member: when you limit the mode
later they need an invite like anyone else.

Groups picked for a person add to the groups their identity provider sends, so
the same group names grant sharing, components and models as in
[Manage Permissions](manage-permissions.md). Taking a group away retires
their open pages at their next change or check: that change is dropped and the
page reloads with the groups they have now. Groups for someone without a
membership (an open mode let them in) are kept in the project file's
permissions instead.

Every change goes to the Audit section as an **Access** entry, one per invited
address, and so does a refused sign-in, once per account per day across the
processes that share the directory (a process without one counts its own).

## Where people and invites are kept

FlowDash keeps people, invites, roles and the access mode in the project's
database (`database.url` or `FLOWDASH_DATABASE_URL`, SQLite or Postgres), so
all processes and hosts share them. Without one it makes
`.flowdash/users.db` beside the project file the first time someone signs in.
Projects pointed at the same database and table prefix (with
`FLOWDASH_USERS_DATABASE_URL` or `users.url` in the project file) share the
whole directory for now: people, roles, invites and the access mode alike,
since all of them use the `default` workspace. Give each project its own
`users.prefix` to keep them apart. Memberships, invites and the access mode
carry a workspace key for later; the table of people itself is shared by every
project using the same database and prefix. A configured database that can't be opened
is an error; FlowDash never falls back to `.flowdash/users.db` instead. The
`database` and `users` settings are read from the project file on every
request, so pointing them elsewhere, from Admin or another process, applies at
once. An import that changes their URL or table prefix asks first whether you
would still be an admin without the groups the old directory gives you. The user
directory needs the `sql` extra (`pip install "panel-flowdash[sql]"`).
