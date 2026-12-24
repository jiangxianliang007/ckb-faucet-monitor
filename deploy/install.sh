#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k() { kubectl -n ckb-faucet "$@"; }
kubectl config current-context
config=configmap.yml
if [[ -f configmap.local.yml ]]; then
  config=configmap.local.yml
fi
echo "Using $config"
if grep -q REPLACE_ "$config"; then
  echo 'Fill in CKB_ADDRESS and CWBTC_ADDRESS first.' >&2
  exit 1
fi
# Update the monitor Pod template when its environment changes.
digest=$(sha256sum "$config" | cut -d' ' -f1)
k apply -f "$config"
sed "s/CONFIG_HASH/$digest/" deployment.yml | k apply -f -
k rollout status deployment/ckb-faucet-monitor --timeout=300s
k apply -f service.yml
