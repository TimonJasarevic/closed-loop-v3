#!/usr/bin/env bash
# Send image batches to the local cluster's FNS adapter with FNS's own load generator (endpoint.py),
# the way FNS's capture tool runs it on the endpoint VM: batches of 4 images, at most 16 in flight.
#
#   deploy/local/load.sh A [seed]     Scenario A: periodic, 3 cycles of PERIOD s (default 600)
#   deploy/local/load.sh B [seed]     Scenario B: step, low / peak / low over 3 * PERIOD s
#   deploy/local/load.sh one          a single batch (smoke test)
#
# Rates (batches/s): MIN_RATE (0.02), PEAK_RATE (0.18), as FNS's teaching settings; scale them to
# the local cluster's slots. Command form from:
# https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/capture_run.py#L370-L406
# (MIT, Copyright (c) 2022 @Large Research, see LICENSES/continuum-MIT.txt); here on kind's network.
set -euo pipefail
SCENARIO=${1:-one}
SEED=${2:-42}
PERIOD=${PERIOD:-600}
MIN_RATE=${MIN_RATE:-0.02}
PEAK_RATE=${PEAK_RATE:-0.18}
case "$SCENARIO" in
  A) pattern=(--arrival-pattern periodic --period-seconds "$PERIOD" --arrival-cycles 3) ;;
  B) pattern=(--arrival-pattern step --period-seconds "$((PERIOD * 3))" --arrival-cycles 1) ;;
  one) pattern=(--arrival-pattern constant --batches 1) ;;
  *) echo "usage: $0 A|B|one [seed]"; exit 2 ;;
esac
MSYS_NO_PATHCONV=1 docker run --rm --name "fns-local-load-$SCENARIO-s$SEED" --network kind \
  continuum/image-batch-endpoint:fns-v1 python -u endpoint.py \
  --adapter-url http://fns-local-control-plane:30080 --images /images --batch-size 4 \
  "${pattern[@]}" --minimum-rate "$MIN_RATE" --peak-rate "$PEAK_RATE" \
  --max-concurrency 16 --random-seed "$SEED" --run-id "local-$SCENARIO-s$SEED"
