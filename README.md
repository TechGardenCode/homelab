# homelab

GitOps source-of-truth for a multi-cluster Kubernetes homelab. ArgoCD reads this repo, reconciles four Talos clusters, and runs a stack of shared infrastructure (PKI, observability, storage, identity, data) alongside a handful of personal applications. Image promotions flow in automatically when a downstream app repo starts the image writer; prod changes are gated behind a promotion PR.

This repo is the "app of everything" root. The parent IaC repo ([kian.sh](https://github.com/techgardencode/kian.sh), private) handles the layer below this — Proxmox, Ansible, Talos config, DNS.

---

## Architecture

```mermaid
flowchart LR
  subgraph ext["External"]
    GH[(GitHub<br/>homelab repo)]
    GHCR[(GHCR<br/>container registry)]
    CF[Cloudflare<br/>public DNS + tunnel]
  end

  subgraph core["1276-core — hub"]
    ARGO[ArgoCD]
    CORE_NS["pki · overwatch · monitoring<br/>platform · storage · cluster-ops"]
    ARGO --- CORE_NS
  end

  subgraph dev["1276-dev"]
    DEV_NS["keycloak · databases<br/>hausparty · kian-coffee<br/>techgarden · wiki · overwatch · meadows"]
  end

  subgraph prod["1276-prod"]
    PROD_NS["keycloak · databases<br/>hausparty · kian-coffee · techgarden<br/>wiki · lizard · garibaldo · pelican · meadows"]
  end

  subgraph prod2["1501-prod — second site"]
    PROD2_NS["kian-coffee · wiki<br/>lizard · garibaldo · meadows"]
  end

  GH -->|webhook| CF
  CF -->|cloudflared tunnel| ARGO
  CF -->|public traffic| prod
  GHCR -.->|image pull| dev
  GHCR -.->|image pull| prod
  GHCR -.->|image pull| prod2
  ARGO -->|manages| core
  ARGO -->|manages| dev
  ARGO -->|manages| prod
  ARGO -->|manages| prod2
```

**Cluster roles:**

| Cluster      | Role                                                                  |
| ------------ | --------------------------------------------------------------------- |
| `1276-core`  | Hub. Runs ArgoCD, the internal CA and Overwatch.                      |
| `1276-dev`   | Dev workloads. First stop for every app change.                       |
| `1276-prod`  | Primary production. Receives image tags via promotion PR after dev verifies. |
| `1501-prod`  | Production at a second site. Runs kian.coffee, the wiki and the static sites, and keeps serving them if the first site is down. |

All four clusters are Talos. The `shared/` tree is applied to every cluster via each ApplicationSet's git generator — cross-cutting operators (external-secrets, CNPG, Dragonfly, reloader, kube-state-metrics, metrics-server) live there once, not per-cluster. Components that need per-cluster values (Cilium, cert-manager, external-dns, the OpenTelemetry collectors) have a folder in each cluster, and most of those build on `kubernetes/bases/`.

---

## What runs here

### Platform & infra

| Area          | Components                                                                                              |
| ------------- | ------------------------------------------------------------------------------------------------------- |
| GitOps        | ArgoCD + one ApplicationSet per cluster (self-managed)                                                  |
| Network       | Cilium (pod network, kube-proxy replacement, default-deny network policies, flow logs through Hubble)   |
| Gateway       | Envoy Gateway (Gateway API), with an `eg-public` and an `eg-internal` Gateway per cluster               |
| Load balancer | MetalLB (L2 mode)                                                                                       |
| DNS           | external-dns → Technitium (internal, RFC 2136 / TSIG) + Cloudflare (public)                             |
| Tunnel        | cloudflared (public ingress and the GitHub webhook, without exposing the home IP)                       |
| PKI           | cert-manager, with Let's Encrypt for real domains and step-ca (via step-issuer) for internal names      |
| Secrets       | external-secrets-operator + Bitwarden Secrets Manager                                                   |
| Storage       | local-path-provisioner (`local-ssd`, node disks) for databases; democratic-csi → NAS over NFS for backups |

### Data plane

| Operator       | Purpose                                        |
| -------------- | ---------------------------------------------- |
| CloudNativePG  | Postgres (techgarden, kian-coffee, Keycloak, Pelican, step-ca, Overwatch) |
| Dragonfly      | Redis-compatible KV (Pelican)                  |
| MongoDB        | Operator for future apps                       |

### Observability

| Component                    | Role                                      |
| ---------------------------- | ----------------------------------------- |
| OpenTelemetry collectors     | Per-node agent (pod logs, network flows, kubelet metrics) + per-cluster collector (scrapes, k8s events); no traces |
| ClickHouse                   | Telemetry store on a VM outside K8s, behind an OTLP gateway |
| Overwatch                    | Telemetry UI/API (`1276-core`, dev copy on `1276-dev`) |
| kube-state-metrics           | Cluster-state metrics, scraped by the cluster collector |

### Identity

Keycloak, one instance each for dev and prod, run by the official operator. Each has four realms: `accounts`, `hausparty`, `kian-coffee` and `techgarden`.

### Applications

| App             | Environments       | Source repo                          |
| --------------- | ------------------ | ------------------------------------ |
| kian-coffee     | dev, prod, 1501    | [kian.coffee](https://github.com/TechGardenCode/kian.coffee) |
| kian-coffee-blog | dev               | [kian-coffee-blog](https://github.com/TechGardenCode/kian-coffee-blog) |
| wiki            | dev, prod, 1501    | `wiki` (private)                     |
| hausparty       | dev, prod (switched off) | [hausparty](https://github.com/TechGardenCode/hausparty) |
| techgarden (web, api) | dev, prod    | `techgarden` (private)               |
| lizard          | prod, 1501         | [lizard](https://github.com/TechGardenCode/lizard) |
| garibaldo       | prod, 1501         | [garibaldo](https://github.com/TechGardenCode/garibaldo) |
| meadows         | dev, prod, 1501    | `meadows` (private)                  |
| Overwatch       | dev, core          | `overwatch` (private)                |
| pelican         | prod               | Upstream game server panel           |

> The techgarden repo owns its own deploy manifests. The `techgarden-dev` and `techgarden-prod` ApplicationSets point ArgoCD at the Kustomize overlays there (see [`argocd/apps/values.yaml`](kubernetes/clusters/1276-core/argocd/apps/values.yaml)). This repo keeps its login policy, database and Keycloak realm.

---

## GitOps & image promotion

App repositories own their source, CI and GHCR images. This repo owns the desired Kubernetes state. They meet at `ci/app-registry.yaml`, which lists each app's source repo and the values files that carry its image tag.

A single **writer** (`update-image-tag.yml` → `ci/writer.sh`) decides what runs. It doesn't replay events: every run, for every registered app, it finds the newest commit on the app repo's `main` that has an image, and moves the app to it.

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Developer
  participant AR as App repo
  participant CI as App CI
  participant GHCR
  participant W as Writer (update-image-tag.yml)
  participant HL as homelab main
  participant Argo as ArgoCD
  participant K8s as Target cluster

  Dev->>AR: git push (main)
  AR->>CI: trigger build
  CI->>GHCR: push image :<sha>
  CI->>W: nudge (workflow_dispatch)
  W->>AR: newest main commit with an image?
  W->>HL: commit — bump dev values.yaml
  W->>HL: open/update promote/<app> PR for prod
  Note over HL: Dev lands directly.<br/>Prod waits for PR review.
  HL->>Argo: GitHub webhook
  Argo->>K8s: sync → rollout
  K8s-->>Argo: Healthy
```

- **Dev** is committed directly to `main` by the writer's GitHub App.
- **Prod** gets one PR per app on `promote/<app>`, kept at dev's sha and closed once prod catches up. Apps marked `prod: auto` (no dev environment) are written directly.
- **Newest wins by history, not timing.** The writer also runs on registry changes, every 30 minutes and on demand, so a lost or out-of-order event heals on its own.
- **`main` is locked:** PR + green checks for everyone; the writer App is the only bypass. See [ADR-0008](docs/adr/0008-reconciling-image-writer.md).
- ArgoCD syncs within seconds via a Cloudflared-tunneled GitHub webhook; the 3-minute poll is a fallback.
- Image tags are bot-managed. The [`.claude/` tooling in the parent repo](https://github.com/techgardencode/kian.sh) blocks manual edits to `image:` / `tag:` / `newTag:` under registered paths.

---

## Design decisions

Decisions are documented in [`docs/adr/`](docs/adr/). Highlights:

- **Talos** — immutable, API-driven, no SSH. Declarative cluster config versioned alongside manifests. See [ADR-0001](docs/adr/0001-talos-over-kubeadm.md).
- **ArgoCD ApplicationSet with git generator** — one source-of-truth block per cluster; apps appear simply by adding a directory under `kubernetes/clusters/<cluster>/<namespace>/<app>/`. No per-app Application YAML to maintain. See [ADR-0002](docs/adr/0002-applicationset-git-generator.md).
- **Local `generic-service` chart** — every app deploys via the same chart in [`helm-charts/generic-service/`](helm-charts/generic-service/). No per-app Helm repo, no scattered templates. See [ADR-0003](docs/adr/0003-local-generic-service-chart.md).
- **Kustomize + inline `helmCharts`** — Kustomize at the top for layering, Helm at the leaf via `kustomize build --enable-helm`. ArgoCD runs a custom `kustomize-helm` plugin. See [ADR-0004](docs/adr/0004-kustomize-with-inline-helm.md).
- **Renovate over Dependabot** — Dependabot doesn't cover Helm charts in Kustomize blocks well; Renovate does, plus it supports custom managers and versioning schemes. See [ADR-0005](docs/adr/0005-renovate-over-dependabot.md).
- **Separate `core` hub cluster** — ArgoCD and shared-tier infra live on a dedicated cluster so workload cluster failures never take GitOps offline. See [ADR-0006](docs/adr/0006-separate-core-hub-cluster.md).
- **Model-enforced prod safety gate** — `kian.sh`'s Claude Code tooling blocks direct edits to `kubernetes/clusters/*-prod/**` without verifying dev is Synced+Healthy first. See [ADR-0007](docs/adr/0007-model-as-prod-safety-gate.md).
- **Reconciling image writer + locked `main`** — image tags follow each app repo's `main` history, prod moves by PR, and `main` requires PR + checks for everyone. See [ADR-0008](docs/adr/0008-reconciling-image-writer.md).
- **Cilium with default deny** — every app pod starts closed, and each app's allowed connections are written next to its manifests. See [ADR-0009](docs/adr/0009-cilium-default-deny.md).

---

## Repository layout

```
kubernetes/
├── bases/                  # Kustomize bases the clusters build on (Cilium policies, cert-manager, external-dns, OTel)
├── bootstrap/              # ArgoCD's access account, applied once to a new cluster
└── clusters/
    ├── shared/             # Cross-cluster operators (external-secrets, CNPG, Dragonfly, etc.)
    ├── 1276-core/          # Hub cluster — ArgoCD + PKI + Overwatch
    ├── 1276-dev/           # Dev workloads
    ├── 1276-prod/          # Primary prod workloads
    └── 1501-prod/          # Prod workloads at the second site

helm-charts/
├── generic-service/        # Standard app chart — deployment, service, HTTPRoute, HPA, network policy
└── namespace/              # Namespace and its labels

ci/
├── app-registry.yaml       # App name → source repo and manifest paths. Read by the writer.
├── writer.sh               # The image writer, run by update-image-tag.yml
└── site_check.py           # Fails if 1501-prod depends on the first site

.github/workflows/
├── validate-and-audit.yml  # Builds and checks on PR + push
├── update-image-tag.yml    # Runs the image writer
└── dependency-queue-age.yml # Weekly check that Renovate's PRs aren't piling up

docs/
├── architecture.md         # Expanded architecture per concern
├── adr/                    # Architecture decision records
└── runbooks/               # Operator procedures (links to parent-repo skills)

renovate.json               # Dependency updates (weekdays before 6am)
scripts/                    # Pre-push checks and manual utilities
```

---

## Operating model

### Adding a new app

1. Add directory: `kubernetes/clusters/<cluster>/<namespace>/<app>/`
2. Drop a `kustomization.yaml` (with `helmCharts:` referencing `helm-charts/generic-service/` or a remote chart) and `values.yaml`
3. Set `networkPolicy.enabled: true` and list any connections the app needs beyond its gateway and database.
4. (Optional) Register in `ci/app-registry.yaml` to enable CI-driven image tag bumps.
5. Open a PR. Once it merges, the ApplicationSet git generator discovers the app.

Full steps: [add-an-app](docs/runbooks/add-an-app.md).

### Prod safety gate

- ArgoCD auto-syncs prod from `main`. There is no manual gate at the cluster level.
- The gate is enforced upstream: the parent repo's tooling ensures dev is `Synced + Healthy` before a prod change can merge, and `update-image-tag.yml` opens a promotion PR rather than pushing to prod directly.

### Secrets

- No plaintext secrets in this repo.
- External Secrets Operator syncs from Bitwarden Secrets Manager (`ClusterSecretStore`).
- The parent repo's bootstrap playbook puts the first Bitwarden credential on a new cluster. Everything after that comes from Bitwarden.

### Validation

Every PR runs:

- `kustomize build --enable-helm` for every Application dir in every cluster (`1276-core`, `1276-dev`, `1276-prod`, `1501-prod` and `shared`)
- `helm template` for both local charts
- the image writer's self-check (`ci/writer_test.sh`)
- a check that nothing at `1501-prod` depends on the first site (`ci/site_check.py`)

If main breaks post-merge (e.g. Renovate auto-merge introduces an incompatibility), a GitHub issue is auto-created.

### Dependency updates (Renovate)

- Schedule: weekdays before 6am, for releases at least 7 days old.
- Auto-merged: patch updates of Helm charts and images, and digest and pin updates, under `1276-dev` and `1276-core`.
- Held for review (label `manual-review`): everything for prod and `shared/`, every minor or major bump, and Cilium on every cluster.
- Pinned: `redis < 1.0.0`.
- Left alone: `ghcr.io/techgardencode/*` images, which the writer manages.

See [`renovate.json`](renovate.json).

---

## Related

- [kian.sh](https://github.com/techgardencode/kian.sh) — parent IaC repo (Proxmox, Talos, Ansible, DNS). This repo is a submodule of it.
- [wiki.techgarden.gg](https://github.com/techgardencode/wiki) — long-form infra and architecture docs.

## License

[MIT](LICENSE).
