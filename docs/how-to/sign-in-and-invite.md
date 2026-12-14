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

or, when the project file is baked into an image or shared between
deployments, in the environment:

```bash
export FLOWDASH_ADMINS=you@example.com     # several: a comma-separated list
```

`FLOWDASH_ADMINS` reads plain addresses as `auth:` names. The name must be
what the provider signs the person in as; for Google that is their address.
Admins named either way show a lock in Admin › Users, on the person who signs
in as that name: they can't be demoted or revoked there. Admins made in Admin ›
Users are kept in the user directory and can be changed there. Who is admin is
read again when a page opens and before every change in Admin › Users, so
taking someone out of `general.admins`, `FLOWDASH_ADMINS` or the directory
applies to their next page and their next change.

Without any admin, `flowdash serve` prints a one-time admin link instead: the
first person who opens it while signed in becomes the admin, recorded in
`general.admins`. The link is only offered, and only accepted, when every
place an admin could be named (the project file, `FLOWDASH_ADMINS` and the
user directory) can be read and names no one.
`flowdash serve --admin-link` offers it even when admins exist, but still not
while one of those places can't be read.
Admin groups (`permissions.admin_groups`, or `admin_groups` in code) work as
before: they make the people in them admins once they are in, but they don't
let anyone in, and they don't let anyone change Admin › Users. With invites
on, invite them or name them as above. Admin groups also stop the admin link
from being offered, as before.

## Choose who can sign in

Open Admin › Users and click **Change** on the summary bar:

- **Invited people only**: someone who signs in without an invite sees a
  "You haven't been invited" page that names who to ask, with buttons to sign
  in with another account or sign out.
- **Anyone with an email at these domains**: for example `example.com`. You
  can still invite people at other addresses, to give them a role up front.
- **Anyone who signs in**: everyone with an account at the provider. People
  still show up in Admin › Users, as visitors, where you can make them admin,
  revoke them or invite them.

The project file can set the mode instead, and a value set there shows locked
in the dialog:

```yaml
users:
  access: invited            # invited, domains or signed_in
  domains: [example.com]     # for access: domains
  contact: Ana Ruiz <ana@example.com>   # named on the "not invited" page
```

The check runs on the server in Panel's `authorize_callback`, whenever a page
of the app, its `autoload.js` or its websocket is opened, so a link to a
dashboard does not get around it. Any `authorize_callback` your own code sets
must let the person in too, and an invite is only used up once it has.
Someone given access another way before their first sign-in (restored, or
made admin in Users) keeps that access: the invite is used up at their
first sign-in without changing their role.
Everything the check reads (the project file's `general`, `users` and
`database` sections, the saved settings and the people) is read again for
every request, so a change in Admin or by another process applies to the next
page load.

If the `users` or `database` section, the saved settings or the directory
can't be read, everyone is refused until they can, except the admins the
project file and `FLOWDASH_ADMINS` name, so an admin can still get in to
repair it. Invalid settings, something other than a file where the directory's
file belongs (a folder, a link to nothing) or a database that can't be reached
count as unreadable; a local store not made yet does not. Admin › Users then
shows the error rather than a mode, and nothing in it can be changed until the
settings can be read again. The admin link is not offered or accepted
meanwhile.

No project file is fine, but when the project file itself can't be read,
everyone is refused, admins included, since who they are can't be told. The
same holds for a project file the server has read or written, including one
it found in the project directory or one made after it started, that has
since been deleted: it counts as unreadable until it is back or the server
restarts, so deleting it doesn't lift the limits it set.

A person whose saved row can't be read (an invalid stored role, say) is
refused. Since nobody can then tell who the admins are, Users changes nothing
and the admin link is refused too, while everyone else still gets in as the
mode says.

The `permissions` section is not part of this check.

An account whose sign-in comes without a verified email gets in only while
anyone who signs in may, and not at all with Google, which always gives one.
It is refused if the same account of that provider was seen before and its
access revoked. An admin named by sign-in name in `general.admins` or
`FLOWDASH_ADMINS` gets in without an email, but not when the provider says
their email is unverified.

Importing a project archive never changes the `users` or `database` sections,
since either could change who can sign in.

One process serves one app with sign-in limits. If a process builds the
routes of a second app with another project or database, both refuse everyone
and the server log says why; serve each app in its own process.

## Invite people

Click **Invite people**, paste one or more addresses (commas, spaces or new
lines between them), pick **Member** or **Admin**, optionally add a note, and
click **Create invites and copy links**. The dialog lists one link per person
to send them, and a message to paste into an email.

The link only explains who invited them and starts the sign-in. The invite
belongs to the address: whoever signs in with that address (in any letter
case) gets in, with or without the link, and a forwarded link lets no one else
in; the invite page shows who invited them, and the note, only to that
address. Invites don't expire; Pending invites shows how old each one is, with
buttons to copy the link again or remove it. Inviting an address again
replaces its pending invite.

## Change roles and revoke access

Each person's row has a menu to make them admin or member and to revoke
access. The last admin can't be demoted or revoked.

Revoking applies at the person's next page load: they then see "Your access
was removed". A page they already have open keeps working until it is
reloaded or its connection drops, after which it can't reconnect. The same
holds for a demotion: an
admin made member keeps the Admin pages they have open until they reload, but
every change in Admin › Users checks the admin's rights again first, so they
can't change anything there.

Revoking also withdraws an invite they had not used yet, so only an invite
made after the revocation lets them back in. Their dashboards, reports and
chats stay theirs, and private chats stay private. A revoked person stays in
the list, with **Restore access** to let them back in with the role they had.
**Remove from list** hides them but keeps them refused, whatever the mode;
only a new invite lets them back in. Someone an open mode let in has no
membership: when you limit the mode later they need an invite like anyone
else.

Every change goes to the Audit section as an **Access** entry, one per invited
address, and so does a refused sign-in, once per account per day across the
processes that share the directory. If a change is saved but the audit log
can't be written, Admin › Users says so.

## Where people and invites are kept

FlowDash keeps people, invites, roles and the access mode in the project's
database (`database.url` or `FLOWDASH_DATABASE_URL`, SQLite or PostgreSQL), so
all processes and hosts share them. Without one it makes `.flowdash/users.db`
beside the project file the first time someone signs in. `users.url` or
`FLOWDASH_USERS_DATABASE_URL` put the directory in a database of its own.
Projects pointed at the same database and table prefix share the whole
directory: people, roles, invites and the access mode alike. Give each project
its own `users.prefix` to keep them apart. A configured database that can't be
opened is an error; FlowDash never falls back to `.flowdash/users.db` instead.
The user directory needs the `sql` extra (`pip install "panel-flowdash[sql]"`).

## Switching a deployment from an allow list to invites

For a deployment that let people in with its own `authorize_callback` and a
list of addresses, the order is:

1. Name yourself admin with `FLOWDASH_ADMINS` (or `general.admins`) and deploy.
2. Sign in, open Admin › Users and invite the people on the old list,
   including anyone listed as a visitor: they got in while access was open
   and need an invite to keep it.
3. Set the access mode to **Invited people only** in Admin › Users, or with
   `users: {access: invited}` in the project file, then drop the old callback.
