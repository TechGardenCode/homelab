#!/usr/bin/env bash
# Checks automountServiceAccountToken. Run: bash helm-charts/generic-service/tests/service-account-token.sh
set -euo pipefail
chart="$(cd "$(dirname "$0")/.." && pwd)"
get() { helm template app "$chart" --set image.repository=x --set-string image.tag=v1 "$@" \
  | yq -o=json 'select(.kind == "Deployment")' | jq -c '.spec.template.spec | if has("automountServiceAccountToken") then .automountServiceAccountToken else "unset" end'; }
[ "$(get)" = '"unset"' ] || { echo "FAIL default"; exit 1; }
[ "$(get --set automountServiceAccountToken=false)" = 'false' ] || { echo "FAIL false"; exit 1; }
echo ok
