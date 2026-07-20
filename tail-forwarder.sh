#!/bin/bash
# Container log sidecar: tails every container's stdout/stderr on this
# host and forwards batches to Log Tunnel's /logs/batch endpoint.
#
# Apps don't need to change anything -- they just print to stdout/stderr
# like normal. This script (or Fluent Bit/Vector, see sidecar/fluent-bit.conf
# for the production-grade equivalent) does the harvesting.
#
# Works against Docker's json-file log driver output, which lives at:
#   /var/lib/docker/containers/<container-id>/<container-id>-json.log
# On Kubernetes with containerd/CRI-O, /var/log/pods/**/*.log symlinks to
# the same underlying json-file format, so this also works unmodified if
# you mount that path instead (see LOG_DIR below).
#
# Requires: bash, jq, curl, inotifywait (inotify-tools) or just polls if
# inotifywait isn't available.

set -uo pipefail

: "${LOG_TUNNEL_API_KEY:?Set LOG_TUNNEL_API_KEY before running this script}"
API_URL="${LOG_TUNNEL_API_URL:-http://localhost:5001/logs/batch}"
LOG_DIR="${LOG_DIR:-/var/lib/docker/containers}"
FLUSH_INTERVAL_SECONDS="${FLUSH_INTERVAL_SECONDS:-2}"
MAX_BATCH_SIZE="${MAX_BATCH_SIZE:-500}"

if ! command -v jq >/dev/null 2>&1; then
  echo "Error: jq is required (apt-get install -y jq / apk add jq)." >&2
  exit 1
fi

# --- Severity classification -------------------------------------------
# Same heuristic as the original macOS forward_logs.sh: look for obvious
# keywords. Real setups should prefer structured (JSON) app logs where the
# level is already a field -- see classify_line's json fast-path below.
classify_level() {
  local line="$1"
  local lower
  lower=$(printf '%s' "$line" | tr '[:upper:]' '[:lower:]')
  if printf '%s' "$lower" | grep -qE '"level"\s*:\s*"(error|fatal|panic)"'; then
    echo "error"; return
  elif printf '%s' "$lower" | grep -qE '"level"\s*:\s*"(warn|warning)"'; then
    echo "warning"; return
  elif printf '%s' "$lower" | grep -qE 'error|exception|traceback|fatal|panic'; then
    echo "error"
  elif printf '%s' "$lower" | grep -qE 'warn'; then
    echo "warning"
  else
    echo "info"
  fi
}

# --- Service name from the container ------------------------------------
# Docker json-file logs live under a directory named after the container
# ID; ask the docker daemon for its human-readable name. Falls back to the
# raw ID if the docker CLI/socket isn't available (e.g. inside a minimal
# sidecar container without docker.sock mounted).
service_name_for() {
  local container_id="$1"
  if command -v docker >/dev/null 2>&1; then
    docker inspect --format '{{.Name}}' "$container_id" 2>/dev/null | sed 's#^/##' || echo "$container_id"
  else
    echo "$container_id"
  fi
}

# --- Batch buffer --------------------------------------------------------
declare -a BATCH=()

flush_batch() {
  [ "${#BATCH[@]}" -eq 0 ] && return
  local payload
  payload=$(printf '%s\n' "${BATCH[@]}" | jq -s '.')
  BATCH=()
  curl -s -o /dev/null -X POST "$API_URL" \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer $LOG_TUNNEL_API_KEY" \
    -d "$payload" &
}

trap 'flush_batch; exit 0' SIGTERM SIGINT

# --- Tail one container's json-file log ----------------------------------
tail_container_log() {
  local logfile="$1"
  local container_id
  container_id=$(basename "$(dirname "$logfile")")
  local service
  service=$(service_name_for "$container_id")

  tail -F -n 0 "$logfile" 2>/dev/null | while read -r raw_line; do
    # Docker json-file format: {"log":"actual line\n","stream":"stdout","time":"..."}
    local message
    message=$(printf '%s' "$raw_line" | jq -r '.log // empty' 2>/dev/null)
    [ -z "$message" ] && continue
    message="${message%$'\n'}"

    local level
    level=$(classify_level "$message")

    BATCH+=("$(jq -n --arg svc "$service" --arg lvl "$level" --arg msg "$message" \
      '{service:$svc, level:$lvl, message:$msg}')")

    if [ "${#BATCH[@]}" -ge "$MAX_BATCH_SIZE" ]; then
      flush_batch
    fi
  done
}

echo "Log Tunnel sidecar: watching $LOG_DIR, flushing to $API_URL every ${FLUSH_INTERVAL_SECONDS}s"

# Periodic flush so low-volume containers don't sit buffered forever.
( while true; do sleep "$FLUSH_INTERVAL_SECONDS"; flush_batch; done ) &

# Tail every existing container log, then pick up new containers as they
# start (poll every 5s for new log files -- cheap and container churn is
# infrequent compared to log volume).
declare -A WATCHED
while true; do
  for logfile in "$LOG_DIR"/*/*-json.log; do
    [ -e "$logfile" ] || continue
    if [ -z "${WATCHED[$logfile]:-}" ]; then
      WATCHED[$logfile]=1
      tail_container_log "$logfile" &
    fi
  done
  sleep 5
done
