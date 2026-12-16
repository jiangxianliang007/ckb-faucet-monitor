#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k() { kubectl -n ckb-faucet "$@"; }
kubectl config current-context
# Avoid replacing the only running faucet with an unpullable image.
image=$(awk '/^ +image: /{print $2}' sidecar.patch.yml)
pull=$(k get deployment ckb-faucet -o jsonpath='{.spec.template.spec.imagePullSecrets}')
sa=$(k get deployment ckb-faucet -o jsonpath='{.spec.template.spec.serviceAccountName}')
check="faucet-monitor-check-${RANDOM}-$$"
preflight() {
  k run "$check" --image="$image" --restart=Never --image-pull-policy=Always \
    --overrides="{\"spec\":{\"serviceAccountName\":\"${sa:-default}\",\"automountServiceAccountToken\":false,\"imagePullSecrets\":${pull:-[]},\"activeDeadlineSeconds\":150,\"securityContext\":{\"runAsNonRoot\":true,\"seccompProfile\":{\"type\":\"RuntimeDefault\"}}}}" \
    --command -- python -IB -c 'import time; time.sleep(120)'
  trap 'k delete pod "$check" --ignore-not-found --wait=false' EXIT
  k wait --for=condition=Ready "pod/$check" --timeout=90s || {
    k describe pod "$check" | tail -20
    exit 1
  }
  k delete pod "$check" --wait=false
  trap - EXIT
}
# Prefer an operator-maintained copy when logs have rotated.
if [[ -f configmap.local.yml ]]; then
  config=$(cat configmap.local.yml)
else
  wallets=$(k logs deployment/ckb-faucet -c faucet --tail=-1 | grep 'ckb_wallet .*cwbtc_wallet ' | tail -1) || {
    echo 'No startup wallet line. Fill deploy/configmap.local.yml as described in README.' >&2
    exit 1
  }
  [[ $wallets =~ ckb_wallet[[:space:]]+(ckt1[a-z0-9]{42}),[[:space:]]+cwbtc_wallet[[:space:]]+(ckt1[a-z0-9]{42}) ]] || {
    echo 'Unexpected wallet format. Check configmap.local.yml instructions.' >&2
    exit 1
  }
  config=$(sed -e "s/REPLACE_CKB_ADDRESS/${BASH_REMATCH[1]}/" \
               -e "s/REPLACE_CWBTC_ADDRESS/${BASH_REMATCH[2]}/" configmap.yml)
fi
if [[ $config == *REPLACE_* ]]; then echo "Set both addresses" >&2; exit 1; fi
k patch deployment ckb-faucet --type=strategic --patch-file sidecar.patch.yml --dry-run=server >/dev/null
preflight
printf '%s\n' "$config" | k apply -f -
k apply -f service.yml
k patch deployment ckb-faucet --type=strategic --patch-file sidecar.patch.yml
k rollout status deployment/ckb-faucet --timeout=300s
