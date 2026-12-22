# ADR-0009: Cilium with default-deny network policies

**Status:** Accepted · 2026-12

## Context

Public sites, internal tools, operators and databases share the same clusters. Each pod should reach only what it needs, and that list should be in git next to the app, reviewed like any other change.

The network layer has to:

- keep enforcing its rules while its own agent restarts or upgrades,
- hold a new pod back until its rules are loaded,
- show what a rule would block before it blocks anything,
- allow outside sites by name, not only by address,
- set a default for a whole cluster in one place,
- send its flow logs to the telemetry store we already run.

## Decision

Run **Cilium as the pod network on every cluster**, with **every pod outside `kube-system` closed by default** in both directions. Cilium also replaces kube-proxy.

Rules only add permissions. They come in three layers:

- **Baseline.** One cluster-wide policy in `kubernetes/bases/cilium-policies/baseline/`. It allows DNS lookups, metric scrapes and calls from the API server.
- **Namespace.** Hand-written rules for operators and upstream charts, in a `cilium-policies/` folder in the namespace.
- **App.** `generic-service` writes the policy from values the app already has: in from its gateway on its own ports, out to its own database. Anything else is listed under `networkPolicy:`.

Internet access is written as site names, or as public addresses only. `world`, Cilium's word for everything outside the cluster, isn't used for it, because it includes the internal network.

Every cluster went through audit mode first. Cilium logged what the rules would block, the rules were completed, and then enforcement was switched on. A new cluster does the same.

Each cluster has its own values in `kube-system/cilium/`, so upgrades go one cluster at a time, dev first. Renovate opens those PRs and never merges them itself.

## Consequences

**Positive:**
- An app's connections can be read in its values file, and a new one is a reviewed change.
- A simple site needs one line, `networkPolicy.enabled: true`.
- Blocked connections show up in Overwatch with the pod and the destination, so a missing rule is quick to find.
- One component does the pod network, Service routing and policy.

**Negative:**
- A new dependency needs a rule before it works.
- Upstream charts need their rules written by hand, and checked again when the chart changes.
- Cilium supports upgrades one minor version at a time, so it can't be left to fall behind.
- The agent uses more memory on each node than a plain network plugin.

**Rejected alternatives:**
- **Calico:** its rules by site name are a paid feature, and its flow logs would have needed a bridge into ClickHouse.
- **kube-network-policies:** no audit mode, and no rules by site name.
