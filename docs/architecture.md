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
  end

  ARGO -.->|ApplicationSet<br/>git generator| DEV
  ARGO -.->|ApplicationSet<br/>git generator| PR1
  ARGO -.->|ApplicationSet<br/>git generator| hub

  classDef staged stroke-dasharray: 5 5,color:#888
```

All three clusters are Talos. ArgoCD runs only on `1276-core`, targeting the other clusters via registered cluster credentials. Workload clusters never host GitOps tooling — a blast-radius decision (see [ADR-0006](adr/0006-separate-core-hub-cluster.md)).

## ApplicationSet wiring

The root `argocd-apps` chart ([`kubernetes/clusters/1276-core/argocd/apps/`](../kubernetes/clusters/1276-core/argocd/apps/)) defines three active ApplicationSets:

| ApplicationSet | Target              | Generator paths                                                                 |
| -------------- | ------------------- | ------------------------------------------------------------------------------- |
| `1276-core`    | `in-cluster`        | `shared/**/*` + explicit `1276-core/{argocd,metallb,envoy-gateway,storage,pki,cluster-ops,platform,observability}/*` |
| `1276-dev`     | remote `1276-dev`   | `shared/**/*` + `1276-dev/**/*`                                                 |
| `1276-prod`    | remote `1276-prod`  | `shared/**/*` + `1276-prod/**/*` (excluding `1276-prod/techgarden/*`)          |

The generator derives Application names as `{cluster}.{namespace}.{basenameNormalized}` where `{namespace}` is the 4th path segment (`kubernetes/clusters/<cluster>/<namespace>/<app>`). Namespace is passed to the `kustomize-helm` plugin so all resources land in the right namespace even without an explicit `namespace:` in `kustomization.yaml`.

Sync policy is uniform: `automated`, `selfHeal: true`, `prune: true`, `ApplyOutOfSyncOnly=true`, `ServerSideApply=true`.

## Networking & gateway

```mermaid
flowchart LR
  Internet((Internet)) --> CF[Cloudflare]
  CF -->|proxied DNS<br/>+ tunnel| CFD[cloudflared]
  CFD --> EG[Envoy Gateway<br/>per cluster]

  subgraph internal["Internal LAN"]
    direction LR
    CLIENT[Internal client] --> TECH[Technitium DNS]
    TECH -->|resolves<br/>*.internal.kian.sh| MLB[MetalLB VIP]
    MLB --> EG
  end

  EG -->|HTTPRoute| WORKLOAD[app]
```

- Public traffic ingresses via Cloudflare → cloudflared tunnel → Envoy Gateway.
- Internal traffic resolves through Technitium (3 replicas, AXFR-replicated) → MetalLB L2 VIPs → Envoy Gateway.
- `external-dns` writes records from `HTTPRoute` + `Service` annotations to both providers (Cloudflare for public hostnames, Technitium via RFC 2136 TSIG for internal).

## PKI

```mermaid
flowchart LR
  STEPCA[step-ca<br/>root] --> STEPISS[step-issuer]
  STEPISS --> CM[cert-manager]
  CM -->|Certificate| GW[Gateway / HTTPRoute]
  CM -->|Certificate| WORKLOAD[workload TLS]
  LE[Let's Encrypt] --> CM
```

- `step-ca` on `1276-core` issues certs for `*.internal.kian.sh` (internal CA).
- `cert-manager` routes: `step-issuer` for internal hostnames, ACME (Let's Encrypt DNS-01 via Cloudflare) for public.
- Root CA distributed to Talos nodes via machine config.

## Storage

```mermaid
flowchart LR
  subgraph nas["NAS"]
    NFS_SSD[NFS pool SSD]
    NFS_HDD[NFS pool HDD]
    ISCSI_SSD[iSCSI pool SSD]
    ISCSI_HDD[iSCSI pool HDD]
  end

  subgraph csi["democratic-csi (per cluster)"]
    D1[nfs-ssd]
    D2[nfs-hdd]
    D3[iscsi-ssd]
    D4[iscsi-hdd]
  end

  D1 --> NFS_SSD
  D2 --> NFS_HDD
  D3 --> ISCSI_SSD
  D4 --> ISCSI_HDD

  PVC[PVC] -->|StorageClass| csi
```

Four `StorageClass`es per cluster (nfs-ssd, nfs-hdd, iscsi-ssd, iscsi-hdd). RWX workloads use NFS; databases and single-writer workloads use iSCSI. Critical services (step-ca) have historically gone read-only on NAS power loss — a known iSCSI semantics issue tracked in runbooks.

## Data plane

- **Postgres**: CloudNativePG operator in `cnpg-system` (shared). Per-app `Cluster` resources in the app's namespace. Backups to NFS.
- **Dragonfly** (Redis-compatible): Operator v1.5.0 in `db-operators`. Small instances pin `--proactor_threads=1`.
- **MySQL/MariaDB**: operator-managed, currently only Pelican uses it.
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

  AGENT -->|logs + metrics| GW
  KSM --> COLL
  COLL -->|metrics + logs| GW
  GW --> CH
  OW --> CH
```

Collectors on every cluster and host ship metrics and logs over OTLP to a gateway in front of ClickHouse, which runs on a VM outside K8s to keep monitoring independent of cluster failures. Overwatch (on `1276-core`, with a dev copy on `1276-dev`) is the UI. Traces are not collected, there is no client error tracking or product analytics, and alerting currently runs only on the dev Overwatch.

## Identity

Keycloak runs per workload cluster (dev + prod) via the official Keycloak operator. All realms and clients are managed declaratively via Keycloak Config CLI.

## Bootstrap order

New clusters hit a well-known chicken-and-egg: cert-manager and external-secrets both depend on the other's CRDs being present before their own controllers can reconcile. The `shared/cert-manager` and `shared/external-secrets` kustomizations use ArgoCD sync waves and PreSync hooks to break the cycle (see [`feedback_argocd_hook_externalsecret_race`](https://github.com/techgardencode/kian.sh) in the parent repo's tooling).

Bootstrap sealed secret for ArgoCD cluster-access + BSM credentials lives in `kubernetes/bootstrap/` and is applied once via `kubectl apply -k`. After that, ArgoCD self-manages.
