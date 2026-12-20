#!/usr/bin/env bash
# Checks templates/cilium-network-policy.yaml. Run: bash helm-charts/generic-service/tests/network-policy.sh
set -euo pipefail
chart="$(cd "$(dirname "$0")/.." && pwd)"
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got '$2', want '$3'"; fail=1; fi; }
render() { helm template app "$chart" --set image.repository=x --set-string image.tag=v1 "$@" \
  | yq -o=json 'select(.kind == "CiliumNetworkPolicy")' | jq -s '.'; }

# 1. Defaults: no rules at all.
out=$(render)
check "default renders nothing" "$(jq length <<<"$out")" "0"

# 2. Published on both gateways, port 8080, internet on.
out=$(render --set networkPolicy.enabled=true --set httpRoute.enabled=true --set gateway.public.enabled=true \
  --set ports[0].name=http --set ports[0].containerPort=8080 --set networkPolicy.internet=true)
check "one policy" "$(jq length <<<"$out")" "1"
check "in from both gateways" "$(jq -c '[.[0].spec.ingress[].fromEndpoints[0].matchLabels["gateway.envoyproxy.io/owning-gateway-name"]]' <<<"$out")" '["eg-internal","eg-public"]'
check "in on 8080" "$(jq -r '.[0].spec.ingress[0].toPorts[0].ports[0].port' <<<"$out")" "8080"
check "internet excepts the 5 private ranges" "$(jq -c '.[0].spec.egress[0].toCIDRSet[0].except' <<<"$out")" \
  '["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","169.254.0.0/16","100.64.0.0/10"]'
check "never world" "$(grep -c world <<<"$out" || true)" "0"

# 3. Postgres database: app reaches it on 5432; the database reaches nothing else.
out=$(render --set networkPolicy.enabled=true --set database.enabled=true --set database.type=postgresql \
  --set database.rootPassword=x --set database.userPassword=x --set database.hostPath=/tmp/db)
check "app and database policies" "$(jq length <<<"$out")" "2"
check "app out to db on 5432" "$(jq -r '.[] | select(.metadata.name=="app") | .spec.egress[0].toPorts[0].ports[0].port' <<<"$out")" "5432"
check "db out only to itself" "$(jq -c '.[] | select(.metadata.name=="app-db") | [.spec.egress[].toEndpoints[0].matchLabels["app.kubernetes.io/name"]]' <<<"$out")" '["app-db"]'

# 4. Named sites.
out=$(render --set networkPolicy.enabled=true --set 'networkPolicy.fqdns[0].name=api.bitwarden.com' \
  --set 'networkPolicy.fqdns[1].pattern=*.example.com' --set 'networkPolicy.fqdns[1].port=8443')
check "fqdn by name" "$(jq -r '.[0].spec.egress[0].toFQDNs[0].matchName' <<<"$out")" "api.bitwarden.com"
check "fqdn by pattern on 8443" "$(jq -r '.[0].spec.egress[1] | .toFQDNs[0].matchPattern + ":" + .toPorts[0].ports[0].port' <<<"$out")" "*.example.com:8443"

exit $fail
