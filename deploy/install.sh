#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k() { kubectl -n ckb-faucet "$@"; }
kubectl config current-context
if [[ ! -f configmap.local.yml ]]; then
  echo 'Copy configmap.yml to configmap.local.yml and set both public ckt addresses.' >&2
  exit 1
fi
if grep -q REPLACE_ configmap.local.yml; then
  echo 'Fill in CKB_ADDRESS and CWBTC_ADDRESS first.' >&2
  exit 1
fi
# Update the monitor Pod template when its environment changes.
digest=$(sha256sum configmap.local.yml | cut -d' ' -f1)
k apply -f configmap.local.yml
sed "s/CONFIG_HASH/$digest/" deployment.yml | k apply -f -
k rollout status deployment/ckb-faucet-monitor --timeout=300s
k apply -f service.yml
