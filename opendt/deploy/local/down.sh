#!/usr/bin/env bash
# Delete the local kind cluster of deploy/local/up.sh (only that one) and its kubeconfig.
set -euo pipefail
cd "$(dirname "$0")/../.."
kind delete cluster --name fns-local
rm -f secrets/kubeconfig
