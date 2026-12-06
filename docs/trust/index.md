# Trust

These pages are for whoever has to decide whether FlowDash may run in their
organisation: security reviewers, data protection officers and the people
who will operate it. They say what FlowDash does with data, who may do
what, what is recorded, how far one host goes and what an upgrade may
change, and they name the modules that do it so each claim can be checked
against the code.

- [Data handling](data-handling.md): what each role sees, what is sent to a
  model provider and when, and what is stored where
- [Security model](security-model.md): sign-in, the admin role and its
  token, permissions, the agent's approvals and secrets
- [Audit log](audit-log.md): what is recorded, where, for how long, and how
  to export it
- [Deployment sizing](deployment-sizing.md): users per process, one host or
  several, and memory
- [Upgrade policy](upgrade-policy.md): what a release may change before 1.0,
  the deprecation schedule and the stored formats

The short version: FlowDash keeps everything people make in one asset store
on your server. It sends data only to the model providers and MCP servers
your admin configures and to the tools and sources your host app provides,
and it has no telemetry. How much of a table reaches a model is set
per Model node, the agents never have more rights than the person they work
for, and saving, deleting and sharing wait for that person's approval. Run
it with sign-in for anything reachable from another machine.
