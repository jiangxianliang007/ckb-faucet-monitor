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
k apply -f configmap.local.yml
k apply -f deployment.yml
k rollout status deployment/ckb-faucet-monitor --timeout=300s
k apply -f service.yml
