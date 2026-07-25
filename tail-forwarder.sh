#!/bin/bash
# Container log sidecar: tails every container's stdout/stderr on this
# host and forwards batches to Log Tunnel's /logs/batch endpoint.

set -uo pipefail

# --- Configuration & Constants ---
: "${LOG_TUNNEL_API_KEY:?Set LOG_TUNNEL_API_KEY before running this script}"
readonly API_URL="${LOG_TUNNEL_API_URL:-http://localhost:5001/logs/batch}"
readonly LOG_DIR="${LOG_DIR:-/var/lib/docker/containers}"
readonly FLUSH_INTERVAL_SECONDS="${FLUSH_INTERVAL_SECONDS:-2}"
readonly MAX_BATCH_SIZE="${MAX_BATCH_SIZE:-500}"

if ! command -v jq >/dev/null 2>&1; then
  echo "Error: jq is required (apt-get install -y jq / apk add jq)." >&2
  exit 1
fi

# --- Helper Functions ---

classify_level() {
  local line="$1"
  local lower
  lower=$(printf '%s' "$line" | tr '[:upper:]' '[:lower:]')
  
  if printf '%s' "$lower" | grep -qE '"level"\s*:\s*"(error|fatal|panic)"'; then
    echo "error"
  elif printf '%s' "$lower" | grep -qE '"level"\s*:\s*"(warn|warning)"'; then
    echo "warning"
  elif printf '%s' "$lower" | grep -qE 'error|exception|traceback|fatal|panic'; then
    echo "error"
  elif printf '%s' "$lower" | grep -qE 'warn'; then
    echo "warning"
  else
    echo "info"
  fi
}

service_name_for() {
  local container_id="$1"
  if command -v docker >/dev/null 2>&1; then
    docker inspect --format '{{.Name}}' "$container_id" 2>/dev/null | sed 's#^/##' || echo "$container_id"
  else
    echo "$container_id"
  fi
}

# --- Batch Processing ---
declare -a BATCH=()

flush_batch() {
  if [ "${#BATCH[@]}" -eq 0 ]; then
    return
  fi
  
  local payload
  payload=$(printf '%s\n' "${BATCH[@]}" | jq -s '.')
  BATCH=()
  
  curl -s -o /dev/null -X POST "$API_URL" \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer $LOG_TUNNEL_API_KEY" \
    -d "$payload" &
}

trap 'flush_batch; exit 0' SIGTERM SIGINT

tail_container_log() {
  local logfile="$1"
  local container_id
  container_id=$(basename "$(dirname "$logfile")")
  
  local service
  service=$(service_name_for "$container_id")

  tail -F -n 0 "$logfile" 2>/dev/null | while read -r raw_line; do
    local message
    message=$(printf '%s' "$raw_line" | jq -r '.log // empty' 2>/dev/null)
    
    if [ -z "$message" ]; then
      continue
    fi
    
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

# --- Main Execution ---
echo "Log Tunnel sidecar: watching $LOG_DIR, flushing to $API_URL every ${FLUSH_INTERVAL_SECONDS}s"

# Periodic background flush
( while true; do sleep "$FLUSH_INTERVAL_SECONDS"; flush_batch; done ) &

declare -A WATCHED

while true; do
  for logfile in "$LOG_DIR"/*/*-json.log; do
    if [ ! -e "$logfile" ]; then
      continue
    fi
    
    if [ -z "${WATCHED[$logfile]:-}" ]; then
      WATCHED[$logfile]=1
      tail_container_log "$logfile" &
    fi
  done
  sleep 5
done