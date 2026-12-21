# Admin Path

You run a FlowDash project for other people: you decide who signs in, which
data and models they get, what they may spend and who may see what, and you
keep an eye on it afterwards. Most of it is done in the browser, in the admin
view, and saved to the project file `flowdash.yaml`. This path sets up the
[Wind Energy Explorer](../examples/wind-energy.md) in about ten minutes.

---

## 1. Serve the project and claim it

Start the [example server](index.md) if it is not already running. While a project has
no admin, it prints a one-time link; open it in a browser on the same
machine and you become the project's admin, recorded in `general.admins`.
**Admin** then appears at the bottom of the rail.

See [Basic usage](../how-to/serve-project.md#basic-usage) and
[Claiming a new project](../how-to/serve-project.md#claiming-a-new-project).

## 2. Decide how people sign in

Without sign-in, every visitor is the account that runs the server, and
admin rights only work in a browser on that machine. That suits a project
each person runs on their own laptop. Anything other machines can reach
needs sign-in, through Panel's OAuth options or a users file.

See [Two ways of working](../how-to/serve-project.md#two-ways-of-working) and
[How identity is resolved](../how-to/manage-permissions.md#how-identity-is-resolved).

## 3. Walk through the setup wizard

In a new project the first admin lands in the setup wizard. After **Welcome**
come Data (the served data folder, or
the sources an extension such as Lumen adds), AI (a provider, its key and a
model), Theme, People, and Review, which shows the lines it will write to
`flowdash.yaml` before anything is saved. Every step can be skipped and run
again later from **Admin** > **General** > **Setup wizard**.

See [The setup wizard](../how-to/serve-project.md#the-setup-wizard) and the
[Project File reference](../reference/project-file.md#built-in-sections).

## 4. Offer models and cap what they cost

Admin, AI lists the providers and the models people may pick in the
assistant and Explore. Store keys as `${VARIABLE}` references or encrypted.
Each model can be limited to some groups, given a monthly limit for everyone
and a limit per person, and a cheaper fallback to use when a limit is
reached.

See [Project File](../reference/project-file.md#built-in-sections),
[Secrets](../reference/project-file.md#secrets) and
[Spend and audit](../concepts/spend-and-audit.md).

## 5. Set up users and groups

With sign-in enabled, open **Admin** > **Users** to [invite people](../how-to/sign-in-and-invite.md#invite-people),
assign groups and revoke access. Groups can also come from the sign-in
provider's claims, from `user_groups` in the
project's `__init__.py`, from `people` in the `permissions` section and from
an optional callback. `admin_groups` names the groups that administer every
dashboard; `assistant_groups` names who gets the assistant.

See [Project-level configuration](../how-to/manage-permissions.md#project-level-configuration),
[Use Your Identity Provider's Groups](../how-to/identity-provider-groups.md)
and [Permissions and groups](../concepts/permissions.md).

## 6. Choose a default and restrict what needs it

With `default_allow` on, the default, anything nobody restricted is open to
everyone in the project; with it off, dashboards stay private until shared.
Pages and components carry their own allow and deny rules in code, as the
example's *Raw Data Export* does for the `analysts` group, and the
*Components* admin page turns components off or limits who may place them.

See [Choosing a default policy](../how-to/manage-permissions.md#choosing-a-default-policy),
[Restricting pages](../how-to/manage-permissions.md#restricting-pages) and
[Restricting components](../how-to/manage-permissions.md#restricting-components).

## 7. Understand sharing

An owner can share a dashboard or report with people and groups as
*Can view* or *Can edit*, or block them. Only the owner and members of
`admin_groups` can rename, delete or reshare it. Chats are never shared: an answer reaches
other people only when someone copies it onto a dashboard or report.

See [Restricting dashboards](../how-to/manage-permissions.md#restricting-dashboards)
and [Who can administer a dashboard](../how-to/manage-permissions.md#who-can-administer-a-dashboard).

## 8. Keep the assistant within bounds

The assistant always acts with the rights of the person using it, and asks
before it saves, deletes or shares. Mark components whose config reaches
outside the dashboard, such as a SQL source, as sensitive so placing or
changing them asks too, and add approval rules for other tools.

See [Rights](../how-to/enable-the-agent.md#rights),
[Untrusted text](../how-to/enable-the-agent.md#untrusted-text) and
[The agent and its limits](../concepts/agent.md).

## 9. Read the audit log

Every approval, tool call, model call and query a component reports goes to
one append-only log. Admin, Audit filters it by person, asset, kind, tool and
time, and exports CSV.

See [Audit log](../how-to/enable-the-agent.md#audit-log).

## 10. Scale out and back up

One process holds many sessions; for more, run several processes on the same
host, sharing the project directory and its SQLite store. Know what lives
where before you add processes or plan backups.

See [Deploy for Many Users](../how-to/deploy-for-many-users.md#what-the-processes-share)
and [Storage](../concepts/storage.md).

---

## Where to go next

- [Manage Permissions](../how-to/manage-permissions.md#recipes), for common setups
- [Serve a Project](../how-to/serve-project.md#project-configuration), for every
  option a project's `__init__.py` can set
- [Trust](../trust/index.md), for what to hand a security review: data handling,
  the security model, the audit log, sizing and the upgrade policy
- [Release notes](../releases.md#security), for security notes on each release
