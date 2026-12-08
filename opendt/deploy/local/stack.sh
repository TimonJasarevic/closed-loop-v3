#!/usr/bin/env bash
# Our closed-loop stack against the local kind cluster (deploy/local/up.sh), without make.
#
#   deploy/local/stack.sh up [scenario]   new run: Kafka, sampler, decision, actuator, recorder
#   deploy/local/stack.sh logs            follow our services' logs
#   deploy/local/stack.sh down            stop the stack (the cluster keeps running)
#
# CONFIG (config/closed-loop-local.yaml) selects policy and actuator mode. SHADOW=1 also starts
# OpenDT's shadow twin (simulator, API, Grafana on http://localhost:3000); off by default because
# the laptop's Docker memory is small. Mirrors the Makefile's up-closed-loop target.
set -euo pipefail
cd "$(dirname "$0")/../.."
CONFIG=${CONFIG:-./config/closed-loop-local.yaml}
PYTHON=${PYTHON:-.venv/bin/python}
[ -x "$PYTHON" ] || PYTHON=.venv/Scripts/python
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.closed-loop.yml -f deploy/local/compose.yml)
SERVICES=(kafka kafka-init sampler decision actuator recorder)
[ "${SHADOW:-0}" = 1 ] && SERVICES+=(simulator api grafana)

case "${1:-}" in
  up)
    [ -f secrets/kubeconfig ] || { echo "No secrets/kubeconfig: run deploy/local/up.sh first"; exit 1; }
    # Fresh Kafka for every run, as the Makefile's up-closed-loop does (clean-volumes): otherwise
    # the new run's recorder reads the earlier runs' messages from offset 0.
    "${COMPOSE[@]}" down -v >/dev/null 2>&1 || true
    docker volume rm opendt-kafka-data >/dev/null 2>&1 || true
    "$PYTHON" scripts/opendt_cli.py init --config "$CONFIG"
    mkdir -p runs
    RUN_ID=$(cat .run_id)
    set -a; . "./data/$RUN_ID/.env"; set +a
    export GIT_COMMIT SCENARIO SYSTEM
    SYSTEM=${SYSTEM:-local kind cluster}
    GIT_COMMIT=$(git rev-parse HEAD)
    SCENARIO=${2:-local}
    "${COMPOSE[@]}" up -d --build "${SERVICES[@]}"
    echo "Run $RUN_ID started. Recorder output: runs/$RUN_ID/"
    echo "Manual approval (actuator_mode: manual): docker attach opendt-actuator (detach Ctrl-P Ctrl-Q)"
    ;;
  logs)
    "${COMPOSE[@]}" logs -f sampler decision actuator recorder
    ;;
  down)
    "${COMPOSE[@]}" down
    ;;
  *)
    echo "usage: $0 up [scenario] | logs | down"; exit 2 ;;
esac
