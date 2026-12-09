#!/usr/bin/env bash
# One test of the capacity plan against the load-test instance (tools/loadtest/README.md):
#
#   run.sh <smoke|load|stress|spike|uploads|soak> [L]
#
# L is the learner count the profile is built on (default 30). Results go to results/<time>-<profile>/: Locust's
# CSV and HTML report, samples.csv from sampler.sh, and STOP when a stop rule ended the run.
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROFILE=${1:?profile: smoke, load, stress, spike, uploads or soak}
L=${2:-30}
API=${LOADTEST_API:-http://127.0.0.1:4418}
MCP=${LOADTEST_MCP:-http://127.0.0.1:4419}
ACCOUNTS=${LOADTEST_ACCOUNTS:?set LOADTEST_ACCOUNTS to the accounts.json seed.py wrote}

for url in "$API" "$MCP"; do # never anything but this computer
  case "$url" in http://127.0.0.1:*) ;; *) echo "refused: $url is not on 127.0.0.1" >&2; exit 1 ;; esac
done
LIVE=${LOADTEST_LIVE:-http://127.0.0.1:4318} # the live instance: watched by sampler.sh, never loaded
[ "${API%/}" != "${LIVE%/}" ] || { echo "refused: $API is the live instance" >&2; exit 1; }
curl -fs -o /dev/null --max-time 5 "$API/api/v1/health/ready" || { echo "the test instance at $API is not ready" >&2; exit 1; }
[ -r "$ACCOUNTS" ] || { echo "cannot read $ACCOUNTS" >&2; exit 1; }
command -v locust >/dev/null || { echo "locust is not installed (README step 2)" >&2; exit 1; }

case "$PROFILE" in
  uploads) CLASSES="Uploader" ;;
  smoke|load|stress|spike|soak) CLASSES="AssistantLearner WebLearner Uploader" ;;
  *) echo "unknown profile $PROFILE" >&2; exit 1 ;;
esac

OUT="$HERE/results/$(date +%Y%m%d-%H%M)-$PROFILE-L$L"
mkdir -p "$OUT"
export LOADTEST_PROFILE=$PROFILE LOADTEST_L=$L LOADTEST_API=$API LOADTEST_MCP=$MCP LOADTEST_ACCOUNTS=$ACCOUNTS LOADTEST_OUT=$OUT
PIN=""
command -v taskset >/dev/null && PIN="taskset -c ${LOADTEST_CPUS:-$(($(nproc) - 2)),$(($(nproc) - 1))}" # the generator's share stays the same

echo "$(date -Is) start $PROFILE L=$L -> $OUT"
# shellcheck disable=SC2086
$PIN locust -f "$HERE/locustfile.py" --headless --only-summary --csv "$OUT/locust" --html "$OUT/report.html" \
  --stop-timeout 60 $CLASSES > "$OUT/locust.log" 2>&1 &
GEN=$!
"$HERE/sampler.sh" "$OUT" "$GEN" &
SAMPLER=$!
wait "$GEN" || true
kill "$SAMPLER" 2>/dev/null || true
echo "$(date -Is) done"
[ -f "$OUT/STOP" ] && { echo "stopped by a rule:"; cat "$OUT/STOP"; }
[ -f "$OUT/stress-limit.txt" ] && cat "$OUT/stress-limit.txt"
tail -25 "$OUT/locust.log"
