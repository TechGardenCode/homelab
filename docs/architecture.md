# Architecture

Expanded view of the homelab's Kubernetes platform. Start with the [README](../README.md); this doc drills into each plane.

## Cluster topology

```mermaid
flowchart TB
  subgraph hub["1276-core (hub)"]
    direction LR
    ARGO[ArgoCD]
    PKI[step-ca]
    OBS[Overwatch]
    ETC[cluster-ops<br/>etcd-backup]
  end

  subgraph wk["Workload clusters"]
    direction LR
    DEV["1276-dev"]
    PR1["1276-prod"]
    PR2["1501-prod<br/>second site"]
  end

  ARGO -.->|ApplicationSet<br/>git generator| DEV
  ARGO -.->|ApplicationSet<br/>git generator| PR1
  ARGO -.->|ApplicationSet<br/>git generator| PR2
  ARGO -.->|ApplicationSet<br/>git generator| hub
```

All four clusters are Talos. ArgoCD runs only on `1276-core`, targeting the other clusters via registered cluster credentials. Workload clusters never host GitOps tooling — a blast-radius decision (see [ADR-0006](adr/0006-separate-core-hub-cluster.md)).

## ApplicationSet wiring

The root `argocd-apps` chart ([`kubernetes/clusters/1276-core/argocd/apps/`](../kubernetes/clusters/1276-core/argocd/apps/)) defines six ApplicationSets:

| ApplicationSet | Target              | Generator paths                                                                 |
| -------------- | ------------------- | ------------------------------------------------------------------------------- |
| `1276-core`    | `in-cluster`        | `shared/**/*` + an explicit list of `1276-core/<namespace>/*` folders; a new namespace has to be added to it |
| `1276-dev`     | remote `1276-dev`   | `shared/**/*` + `1276-dev/**/*`                                                 |
| `1276-prod`    | remote `1276-prod`  | `shared/**/*` + `1276-prod/**/*`                                                |
| `1501-prod`    | remote `1501-prod`  | `shared/**/*` + `1501-prod/**/*`                                                |
| `techgarden-dev` | remote `1276-dev` | `projects/*/deploy/overlays/dev` in the techgarden repo                        |
| `techgarden-prod` | remote `1276-prod` | `projects/*/deploy/overlays/prod` in the techgarden repo                     |

For this repo's folders, the generator derives Application names as `{cluster}.{namespace}.{basenameNormalized}` where `{namespace}` is the 4th path segment (`kubernetes/clusters/<cluster>/<namespace>/<app>`). Namespace is passed to the `kustomize-helm` plugin so all resources land in the right namespace even without an explicit `namespace:` in `kustomization.yaml`. The two techgarden sets use plain Kustomize, and their overlays carry their own namespaces.

Sync policy is uniform: `automated`, `selfHeal: true`, `prune: true`, `ApplyOutOfSyncOnly=true`, `ServerSideApply=true`.

## Networking & gateway

```mermaid
flowchart LR
  Internet((Internet)) --> CF[Cloudflare]
  CF --> PUB[eg-public]

  subgraph internal["Internal network"]
    direction LR
    CLIENT[Internal client] --> TECH[Technitium DNS]
    TECH -->|resolves to| MLB[MetalLB VIP]
  end

  MLB --> INT[eg-internal]
  PUB -->|HTTPRoute| WORKLOAD[app]
  INT -->|HTTPRoute| WORKLOAD
```

- Every cluster runs Envoy Gateway with two Gateways: `eg-public` for the internet and `eg-internal` for the internal network. An app attaches to one or both through its `HTTPRoute`s. Dev apps attach to `eg-internal` only.
- Public traffic comes in through Cloudflare. It reaches `eg-public` over a cloudflared tunnel or, for the sites that run at both locations, through an edge proxy. A separate tunnel on `1276-core` carries only GitHub's webhook to ArgoCD.
- Internal traffic resolves through Technitium, which runs outside Kubernetes, to a MetalLB L2 VIP on `eg-internal`.
- `external-dns` writes records from annotations on `HTTPRoute`s and `Service`s. `dns.kian.sh/provider` picks the provider: `cloudflare` for public names, `internal` for Technitium (RFC 2136 with TSIG).

### Pod network

Cilium is the pod network on every cluster. It also does kube-proxy's job. Its values are in `kube-system/cilium/` in each cluster's folder.

Every pod outside `kube-system` starts closed in both directions, and rules only add permissions. They come in three layers:

| Layer     | What it allows                                                                 | Where                                             |
| --------- | ------------------------------------------------------------------------------ | ------------------------------------------------- |
| Baseline  | DNS lookups, metric scrapes, calls from the API server                         | `kubernetes/bases/cilium-policies/baseline/`      |
| Namespace | What operators and upstream charts need                                        | `cilium-policies/` in the namespace's folder      |
| App       | In from the app's gateway, out to its database, plus what its values list      | `networkPolicy:` in the app's `values.yaml`       |

Hubble logs blocked connections and new connections to and from apps. The OpenTelemetry agent sends them to Overwatch. See [ADR-0009](adr/0009-cilium-default-deny.md).

## PKI

```mermaid
flowchart LR
  STEPCA[step-ca<br/>internal CA] --> STEPISS[step-issuer]
  STEPISS --> CM[cert-manager]
  CM -->|Certificate| GW[Gateway]
  CM -->|Certificate| WORKLOAD[workload TLS]
  LE[Let's Encrypt] --> CM
```

- `step-ca` on `1276-core` issues certs for `*.internal.kian.sh` (internal CA).
- `cert-manager` uses Let's Encrypt (DNS-01 via Cloudflare) for names on real domains, internal ones included, and `step-issuer` for `*.internal.kian.sh`.
- step-ca keeps its record of issued certificates in a CloudNativePG cluster in the same namespace.
- `1501-prod` uses Let's Encrypt only, so its certificates don't depend on the first site.

## Storage

```mermaid
flowchart LR
  DB[Database pods] -->|local-ssd| DISK[Disk of the node<br/>each copy runs on]
  JOB[Backup jobs] -->|freenas-nfs-csi| NAS[NAS, over NFS]
```

| StorageClass      | Provisioner            | Used for                                  | Clusters       |
| ----------------- | ---------------------- | ----------------------------------------- | -------------- |
| `local-ssd`       | local-path-provisioner | Databases                                 | all            |
| `freenas-nfs-csi` | democratic-csi         | Database backups and etcd snapshots       | the three 1276 clusters |

A `local-ssd` volume never leaves its node, so it's for apps that keep their own copies on several nodes. Databases do that: three copies in prod and core, two in dev, each on a different node. A node can restart, or the NAS can be away, and the databases stay up.

## Data plane

The operators run in `db-operators` and come from `shared/`.

- **Postgres**: CloudNativePG. Most apps have their own `Cluster` in their namespace; techgarden's is in `databases`. Backup jobs write dumps to the NAS, hourly in prod and core.
- **Dragonfly** (Redis-compatible): used by Pelican. Small instances pin `--proactor_threads=1`.
- **Mongo**: operator deployed, no workloads yet.

Dev DB hostnames follow `db.<app>.dev.<domain>` with per-DB MetalLB LB services (no port-forwarding required for dev tooling).

## Observability

```mermaid
flowchart LR
  subgraph clusters["All clusters"]
    AGENT[OTel agent<br/>per node]
    COLL[OTel collector<br/>per cluster]
    KSM[kube-state-metrics]
  end

  GW[OTLP gateway]
  CH[(ClickHouse VM)]
  OW[Overwatch<br/>UI + API]

  AGENT -->|logs, flows, metrics| GW
  KSM --> COLL
  COLL -->|metrics + logs| GW
  GW --> CH
  OW --> CH
```

Collectors on every cluster and host ship metrics and logs over OTLP to a gateway in front of ClickHouse, which runs on a VM outside K8s to keep monitoring independent of cluster failures. Overwatch (on `1276-core`, with a dev copy on `1276-dev`) is the UI. Traces are not collected.

## Identity

Keycloak runs on `1276-dev` and `1276-prod` via the official Keycloak operator. All realms and clients are managed declaratively via Keycloak Config CLI.

## Bootstrap order

A new cluster needs a few things before ArgoCD can take over. The parent repo's bootstrap playbook does them in order:

1. Install Cilium from the cluster's `kube-system/cilium/` folder. Nodes aren't `Ready` without a pod network.
2. Apply ArgoCD's access account from `kubernetes/bootstrap/shared/`.
3. Add the Bitwarden credential for External Secrets.
4. Install the first cert-manager, external-secrets and Gateway API CRDs. cert-manager and external-secrets each need the other's CRDs, so neither could go first.

After that, ArgoCD manages everything, Cilium included.
