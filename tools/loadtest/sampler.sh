#!/usr/bin/env bash
# Samples the load-test instance every 5 s into a CSV and enforces the stop rules (tools/loadtest/README.md):
# the live instance's health check fails twice in a row (checked every 30 s), CPU over LOADTEST_MAX_TEMP_C (90),
# or under LOADTEST_MIN_FREE_GB (10) free on /. On a stop it writes the reason to STOP and interrupts the load
# generator (its pid in $2).
#
#   sampler.sh <out folder> <load generator pid>
set -u
OUT=${1:?out folder}
GEN=${2:?load generator pid}
PROJECT=recallspring-loadtest
LIVE="${LOADTEST_LIVE:-http://127.0.0.1:4318}/api/v1/health/ready"
MAX_TEMP=${LOADTEST_MAX_TEMP_C:-90}
MIN_FREE_GB=${LOADTEST_MIN_FREE_GB:-10}
CSV="$OUT/samples.csv"

temp_c() { # the hottest CPU sensor in whole degrees, or empty
  local best=""
  for f in /sys/class/hwmon/hwmon*/temp*_input; do
    [ -r "$f" ] || continue
    grep -qiE 'coretemp|k10temp|zenpower' "$(dirname "$f")/name" 2>/dev/null || continue
    local v=$(( $(cat "$f") / 1000 ))
    [ -z "$best" ] || [ "$v" -gt "$best" ] && best=$v
  done
  printf '%s' "$best"
}

stop() {
  printf '%s %s\n' "$(date -Is)" "$1" >> "$OUT/STOP"
  printf 'STOP: %s\n' "$1" >&2
  kill -INT "$GEN" 2>/dev/null
  exit 0
}

db=$(docker ps --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.service=db" -q)
echo "time,container,cpu_pct,mem,db_connections,jobs_queued,oldest_queued_s,cpu_temp_c,free_gb,live_ok" > "$CSV"
fails=0
i=0
while kill -0 "$GEN" 2>/dev/null; do
  now=$(date -Is)
  conns=""; queued=""; oldest=""
  if [ -n "$db" ]; then
    read -r conns queued oldest < <(docker exec "$db" psql -U recallspring -d recallspring -tA -F' ' -c \
      "select (select count(*) from pg_stat_activity where datname = current_database()),
              (select count(*) from jobs where state = 'queued'),
              (select coalesce(extract(epoch from now() - min(run_after))::int, 0) from jobs where state = 'queued')" \
      2>/dev/null)
  fi
  t=$(temp_c)
  free=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
  live=""
  if [ $((i % 6)) -eq 0 ]; then
    if curl -fs -o /dev/null --max-time 5 "$LIVE"; then live=1; fails=0; else live=0; fails=$((fails + 1)); fi
  fi
  docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}}' \
    $(docker ps --filter "label=com.docker.compose.project=$PROJECT" -q) 2>/dev/null |
    while IFS=, read -r name cpu mem; do
      echo "$now,$name,${cpu%\%},\"$mem\",$conns,$queued,$oldest,$t,$free,$live" >> "$CSV"
    done
  [ "$fails" -ge 2 ] && stop "the live instance's health check failed twice"
  [ -n "$t" ] && [ "$t" -ge "$MAX_TEMP" ] && stop "CPU at ${t} C"
  [ -n "$free" ] && [ "$free" -lt "$MIN_FREE_GB" ] && stop "only ${free} GB free on /"
  i=$((i + 1))
  sleep 5
done
