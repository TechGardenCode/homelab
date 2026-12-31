# Keycloak — Topology & Operations

**Live:** `keycloak` namespace · **official Keycloak Operator @ 26.8.2** · `quay.io/keycloak/keycloak:26.8.2`
· 2 replicas (prod) / 1 (dev) · serves `sso.techgarden.gg` (prod), `sso.dev.techgarden.gg` (dev)
· external CNPG DB `keycloak-db`. Operator + CRDs are vendored per-cluster under
`keycloak/keycloak/base/operator/` (pinned 26.8.2) and bundled into the `keycloak` app — sync-waves
order CRD/operator (wave 0) → `Keycloak` CR (wave 5); CRDs apply under the ApplicationSet's
ServerSideApply. In-cluster service is now `keycloak-service:8080` (was `keycloak-http:80`).

## Identity model — hub & spoke

`accounts` is the single user store. Every other realm federates **into** it via an
`accounts` OIDC identity provider; users never live in the product (spoke) realms.

```
              accounts  (users + broker-<spoke> clients)   ← the hub
                   |              \
         IdP "accounts"      IdP "accounts"   (master: broker client exists,
         hausparty          kian-coffee        IdP not wired → unused)
         hausparty          api.blog, kian-coffee-web
```

- **accounts** (hub) — the people, and one confidential `broker-<spoke>` client per spoke.
  Roles: `infra-admin` (infrastructure and Overwatch), `app-admin` (hausparty `site_admin`,
  kian.coffee `blog-writer`), `audiobookshelf`, `jellyfin`. Groups `admins` and `family` hold
  the usual ones. A user without a role opens nothing. Passkeys are on; "Remember me" keeps a
  session for 30 days; "Forgot password" is off.
- **The client scope `groups`** in `accounts` sends a user's roles as a flat list, in the claim
  `groups` (ID token, access token, userinfo). Give it to every client that has to check a role.
- **spokes** (`hausparty`, `kian-coffee`) — each has an `accounts` IdP (syncMode FORCE), an IdP
  mapper that gives its role to users whose claim `groups` contains `app-admin`, and its app
  clients. No local users. The mappers are still called `hardcoded-…`: the import never deletes,
  so a new name would have left the old mapper in place, giving its role to everyone.
- **Signing out:** ending a session in `accounts` ends it in the spokes too (back-channel logout).
  A spoke refuses that while one of its clients has `frontchannelLogout` on, so keep it off.
- **New people** get an invite mail (user > Credentials > Credential reset, action "Webauthn
  Register Passwordless") and never have a password.
- **master** — admin-console realm. A `broker-master` client exists in `accounts` but master
  has **no** `accounts` IdP, so `broker-master` is currently unused cruft; admin login uses
  the local bootstrap admin.

> **Realm = product/tenant boundary.** Homelab/internal apps share the hub's identity; each
> public product gets its own spoke realm (a spoke may host several app clients). New homelab
> app = a new client in an existing realm; new product = a new spoke realm. **Onboard either
> with the `add-keycloak-client` skill** (`.claude/skills/` in kian.sh) — it emits the client/
> realm JSON, audience scope, ExternalSecret key, config-cli env wiring, and BWS secret in one PR.

## Custom clients (Keycloak system clients omitted)

| Realm | Client | Type | Notes |
|---|---|---|---|
| accounts | `broker-{hausparty,kian-coffee,master}` | confidential | broker-in clients |
| hausparty | `hausparty` | confidential, std flow | NextAuth; redirect `hausparty.techgarden.gg/*` |
| kian-coffee | `kian-coffee-web` | public + PKCE | Angular SPA; redirect `kian.coffee/admin/blog` |
| kian-coffee | `api.blog` | confidential / bearer | resource server; tokens carry `aud=api.blog` |

## Audience pattern (reuse for every new resource server)

`kian-coffee-web` tokens carry `aud=api.blog` via:
1. a custom client scope **`api.blog-audience`** holding an `oidc-audience-mapper`
   (`included.client.audience = api.blog`);
2. that scope added to `kian-coffee-web`'s **defaultClientScopes**.

→ Onboarding a resource server = create `<app>-audience` scope + attach it to each caller's
default scopes. The `add-keycloak-client` skill emits this template (see §Audience there).

## Admin page

`/admin` and the `master` realm open only from Trusted, Tailscale and the two jump hosts: the
route `keycloak-admin` with its SecurityPolicy takes every path the sign-in routes don't list.
**A new realm that people sign in to needs its path on the sign-in routes**, internal and public.
The `admin` password differs between dev and prod (since 2026-12-23).

## Config management

- **Source of truth:** realm-JSON seeds in `keycloak/base/realms/*.json`, **per cluster** —
  dev seeds carry dev hostnames + `localhost`; prod seeds carry prod hostnames. Secrets use
  config-cli `$(env:NAME)` placeholders injected from the `keycloak-realm-secrets` ExternalSecret (BWS).
- **Apply mechanism:** **keycloak-config-cli** (`base/config-cli-job.yaml`, ArgoCD **PostSync
  hook**) reconciles the seeds into the running Keycloak via the Admin API on every sync — git
  is the *enforced* source of truth. All managed policies = `no-delete` (purely additive/update,
  never prunes — so minimal seeds can't drop Keycloak defaults). **Users are NOT managed**
  (stripped from seeds; they live in the DB + backups). Pinned
  `adorsys/keycloak-config-cli:6.6.0-26.8.1`, the build for our Keycloak version. An older build
  refuses settings it doesn't know (passkeys) or gets a 403, so the two move together. Stays as the
  drift reconciler — the operator's `KeycloakRealmImport` is create-only and never re-applies.
- **A PR that only changes the job doesn't run it:** Argo CD doesn't count a hook as out of sync.
  Start one sync by hand.
- **The import skips files it has already imported**, by checksum. After a server upgrade the hook
  can also run before the new version is up. So run it once more by hand with the cache off:
  copy the hook job, set `IMPORT_CACHE_ENABLED=false`, and check that it completes.
- **`kc-admin-api`** (a client scope new in 26.8) must be in the default scopes of `admin-cli` and
  `security-admin-console` wherever a seed lists those clients, which is only `kian-coffee`.
  The import fails on a server that doesn't have the scope yet.
- **Realm roles named `admin` are skipped** by config-cli 6.6.0 without an error. To manage one, see
  `import.protected-roles.*`.
- **Gotcha removed:** invalid `"openid"` entries in client `defaultClientScopes` were stripped —
  `--import-realm` silently ignored them, but config-cli does a strict client-scope lookup and
  NPEs on them.
- **Audit 2026-06-26:** a redacted live `partial-export` of all realms (dev **and** prod) was
  diffed against the git seeds → **no meaningful drift.** The realm config was faithfully
  maintained as code; what was missing was the reconcile loop — now provided by config-cli.

## Backups

- `keycloak-backup/realm-export-cronjob.yaml` — daily partial-export of all realms to the
  `keycloak-backups` PVC, 30-day retention.
- `keycloak-backup/db-backup-cronjob.yaml` — daily CNPG `pg_dump`, 7-day retention.

## Known cleanups (tracked)

- `kian-coffee` prod seed has duplicate redirect URIs (cosmetic — dedupe; config-cli will apply).
- `broker-master` client in `accounts` is unused (master has no `accounts` IdP) — remove or wire.
- `kian-coffee` seeds are bloated full-realm exports — slim to managed fields.
- broker/hausparty clients carry a cosmetic `"optionalClientScopes": null` (config-cli-safe).

> **Stage 1 done (2026-06-26):** `techgarden` realm + `broker-techgarden` client deleted live
> (dev + prod) and from git; dead techgarden app tree removed across 1276-prod / 1501-prod /
> 1276-dev + the ApplicationSet exclude. The never-running Bitnami keycloak went with it.
>
> **Stage 2 done (2026-06-26):** config-cli reconcile live on dev + prod; `--import-realm`
> dropped; users stripped from seeds (preserved in DB — verified); techgarden secret plumbing
> swept; OIDC healthy. Found & fixed the `openid` strict-lookup gotcha on dev before prod.
>
> **Stage 3 done (2026-06-26):** `add-keycloak-client` skill shipped (kian.sh `.claude/skills/`)
> — one-shot onboarding for spa / confidential / resource-server / m2m clients and new product
> realms. Templates derived from the live seeds; validated by jq-splice + `kustomize build`.
> Onboard friction is now ~5 min: edit seed(s) + wire one secret + dev dry-run + push.
>
> **Stage 4 done (2026-06-27):** migrated codecentric/keycloakx 26.2 → **official Keycloak
> Operator @ 26.6.3** on dev then prod. `Keycloak` CR → existing external `keycloak-db`
> (compute-layer swap, DB untouched); service renamed `keycloak-http:80` → `keycloak-service:8080`
> across both HTTPRoutes + config-cli + the realm-export cronjob. Pinned **26.6.3 not 26.6.4**
> (26.6.4 was day-1). One-way 26.2→26.6.3 Liquibase migration ran cleanly behind a fresh DB
> backup. config-cli (6.5.1-26.1.0) verified compatible with 26.6.3. Op note: the chart/operator
> StatefulSet name clash self-resolves — ArgoCD prunes the old SS before the CR applies, so **no
> manual `kubectl delete statefulset` was needed**.
>
> **26.8.2 (2026-12-20):** operator files, two new CRDs (OIDC and SAML clients) and config-cli 6.6.0,
> on dev 2026-12-18 and then prod. The database change is one-way: going back means the dump taken
> before the upgrade together with the old operator files.

_See the upgrade/management plan: `.ai/plans/keycloak-operator-cutover/` (Stage 4) and
`.ai/plans/tool-currency-upgrade/`. config-cli reconcile = Stage 2 ✅; onboarding skill = Stage 3 ✅
(`add-keycloak-client`); official-Operator + 26.6.3 upgrade = Stage 4 ✅._
