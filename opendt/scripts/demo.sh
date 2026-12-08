#!/usr/bin/env bash
# Demo of the closed loop (CLAUDE.md phase 5).
#
#   scripts/demo.sh live      the FNS cluster, manual approval (needs Docker and secrets/kubeconfig)
#   scripts/demo.sh offline   the stand-in cluster, twin policy, one 10-minute cycle (no Docker)
#
# live: starts Kafka, the shadow twin (simulator, API, Grafana), sampler, decision loop, actuator and
# recorder. Then start an FNS capture with --control-arm none on the first physical host (FNS README,
# "Capture a matched policy comparison") and answer the actuator's y/n prompts.
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-.venv/bin/python}
[ -x "$PYTHON" ] || PYTHON=.venv/Scripts/python  # Windows venv

case "${1:-offline}" in
  live)
    grep -q "actuator_mode: manual" config/closed-loop.yaml \
      || { echo "Set closed_loop.actuator_mode: manual in config/closed-loop.yaml for the demo"; exit 1; }
    make up-closed-loop scenario=demo policy=twin
    echo
    echo "1. Start the FNS capture (control arm none) on the first physical host."
    echo "2. Watch the decisions:   make logs-closed-loop"
    echo "3. Approve or reject:     docker attach opendt-actuator   (detach: Ctrl-P Ctrl-Q)"
    echo "4. Shadow twin:           http://localhost:3000"
    echo "5. Afterwards:            make down-closed-loop && make analyze"
    ;;
  offline)
    "$PYTHON" scripts/closed_loop_testrun.py --scenario A --policy twin --cycles 1 --warmup 120 --verbose
    ;;
  *)
    echo "usage: $0 live|offline"; exit 2 ;;
esac
