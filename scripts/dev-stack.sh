#!/usr/bin/env bash
# Spin up Me-Mex local stack: FastAPI backend + Vite frontend (voice-in / text-out).
# MongoDB is NOT started here — use your existing local instance (e.g. brew services).
#
# Usage:
#   ./scripts/dev-stack.sh          # start (foreground; Ctrl+C stops all)
#   ./scripts/dev-stack.sh stop     # stop without starting
#   ./scripts/dev-stack.sh restart  # stop then start
#
# Prerequisites: uv, node/npm, backend/.env (COLAB_INFERENCE_BASE_URL, MONGO_URI).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${ROOT}/.dev-stack"
LOG_DIR="${STATE_DIR}/logs"
PID_FILE="${STATE_DIR}/pids.env"

BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"

SHUTTING_DOWN=0

mkdir -p "${LOG_DIR}"

log() { printf '[dev-stack] %s\n' "$*"; }

load_backend_env() {
  local env_file="${ROOT}/backend/.env"
  if [[ -f "${env_file}" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "${env_file}"
    set +a
  else
    log "WARN: ${env_file} missing — copy from backend/.env.example"
  fi
}

port_in_use() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"${port}" -sTCP:LISTEN >/dev/null 2>&1
  else
    nc -z 127.0.0.1 "${port}" >/dev/null 2>&1
  fi
}

kill_port_listeners() {
  local port="$1"
  command -v lsof >/dev/null 2>&1 || return 0
  local pids
  pids="$(lsof -tiTCP:"${port}" -sTCP:LISTEN 2>/dev/null || true)"
  [[ -n "${pids}" ]] || return 0
  log "Releasing port ${port}"
  # shellcheck disable=SC2086
  kill -TERM ${pids} 2>/dev/null || true
  sleep 0.4
  # shellcheck disable=SC2086
  kill -KILL ${pids} 2>/dev/null || true
}

kill_tree() {
  local pid="$1"
  [[ -n "${pid}" ]] || return 0
  if ! kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  if command -v pgrep >/dev/null 2>&1; then
    local child
    while IFS= read -r child; do
      [[ -n "${child}" ]] && kill_tree "${child}"
    done < <(pgrep -P "${pid}" 2>/dev/null || true)
  fi
  kill -TERM "${pid}" 2>/dev/null || true
}

reap_pid() {
  local pid="$1"
  [[ -n "${pid}" ]] || return 0
  local tries=0
  while kill -0 "${pid}" 2>/dev/null && (( tries < 30 )); do
    sleep 0.2
    tries=$((tries + 1))
  done
  if kill -0 "${pid}" 2>/dev/null; then
    kill_tree "${pid}"
    kill -KILL "${pid}" 2>/dev/null || true
    if command -v pkill >/dev/null 2>&1; then
      pkill -KILL -P "${pid}" 2>/dev/null || true
    fi
  fi
  wait "${pid}" 2>/dev/null || true
}

kill_pidfile() {
  [[ -f "${PID_FILE}" ]] || return 0
  # shellcheck disable=SC1090
  source "${PID_FILE}"
  local key pid
  for key in backend frontend; do
    pid="${!key:-}"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
      log "Stopping ${key} (pid ${pid})"
      kill_tree "${pid}"
      reap_pid "${pid}"
    fi
  done
  rm -f "${PID_FILE}"
  kill_port_listeners "${BACKEND_PORT}"
  kill_port_listeners "${FRONTEND_PORT}"
}

warn_mongo_docker() {
  if docker ps --format '{{.Names}}' 2>/dev/null | grep -Eiq 'mongo'; then
    log "WARN: A MongoDB *Docker* container is running. This stack expects local MongoDB only (no Docker)."
  fi
}

check_mongo() {
  if command -v mongosh >/dev/null 2>&1; then
    if ! mongosh --quiet "${MONGO_URI:-mongodb://localhost:27017}" --eval 'db.runCommand({ ping: 1 })' >/dev/null 2>&1; then
      log "WARN: MongoDB not reachable at ${MONGO_URI:-mongodb://localhost:27017} — start brew services / your existing DB"
    fi
  fi
}

start_backend() {
  if port_in_use "${BACKEND_PORT}"; then
    log "ERROR: port ${BACKEND_PORT} in use — run: ./scripts/dev-stack.sh stop"
    exit 1
  fi
  (
    cd "${ROOT}"
    export CHAT_LLM_MODE="${CHAT_LLM_MODE:-live}"
    export DECISION_SCORER_MODE="${DECISION_SCORER_MODE:-live}"
    exec uv run uvicorn main:app --app-dir backend --host 127.0.0.1 --port "${BACKEND_PORT}" --reload
  ) >>"${LOG_DIR}/backend.log" 2>&1 &
  echo "backend=$!" >"${PID_FILE}"
  log "Backend http://127.0.0.1:${BACKEND_PORT} (log: ${LOG_DIR}/backend.log)"
}

start_frontend() {
  if port_in_use "${FRONTEND_PORT}"; then
    log "ERROR: port ${FRONTEND_PORT} in use — run: ./scripts/dev-stack.sh stop"
    exit 1
  fi
  if [[ ! -d "${ROOT}/frontend/node_modules" ]]; then
    log "Installing frontend npm deps…"
    (cd "${ROOT}/frontend" && npm install)
  fi
  (
    cd "${ROOT}/frontend"
    export VITE_API_BASE_URL="${VITE_API_BASE_URL:-http://127.0.0.1:${BACKEND_PORT}}"
    exec ./node_modules/.bin/vite --host 127.0.0.1 --port "${FRONTEND_PORT}"
  ) >>"${LOG_DIR}/frontend.log" 2>&1 &
  echo "frontend=$!" >>"${PID_FILE}"
  log "Frontend http://127.0.0.1:${FRONTEND_PORT} (log: ${LOG_DIR}/frontend.log)"
}

wait_for_backend() {
  local i
  for i in $(seq 1 40); do
    if curl -sf "http://127.0.0.1:${BACKEND_PORT}/" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  log "WARN: backend health check timed out — see ${LOG_DIR}/backend.log"
}

shutdown_all() {
  if (( SHUTTING_DOWN )); then
    exit 130
  fi
  SHUTTING_DOWN=1
  log "Shutting down…"
  kill_pidfile
  exit 0
}

cmd_stop() {
  SHUTTING_DOWN=1
  kill_pidfile
  log "Stopped."
}

cmd_start() {
  warn_mongo_docker
  load_backend_env
  check_mongo
  kill_pidfile

  if [[ -z "${COLAB_INFERENCE_BASE_URL:-}" ]]; then
    log "WARN: COLAB_INFERENCE_BASE_URL unset — voice STT / LLM will fail until Colab gateway is reachable"
  fi

  start_backend
  wait_for_backend
  start_frontend

  trap shutdown_all INT TERM

  log ""
  log "Ready:"
  log "  App:  http://127.0.0.1:${FRONTEND_PORT}"
  log "  API:  http://127.0.0.1:${BACKEND_PORT}/docs"
  log ""
  log "Tail logs: tail -f ${LOG_DIR}/*.log"
  log "Press Ctrl+C to stop all services."

  # Sleep in a subshell job so Ctrl+C hits this script's trap (not bare `wait` on background PIDs).
  while (( ! SHUTTING_DOWN )); do
    if [[ -f "${PID_FILE}" ]]; then
      # shellcheck disable=SC1090
      source "${PID_FILE}"
      local any_alive=0
      [[ -n "${backend:-}" ]] && kill -0 "${backend}" 2>/dev/null && any_alive=1
      [[ -n "${frontend:-}" ]] && kill -0 "${frontend}" 2>/dev/null && any_alive=1
      if (( any_alive == 0 )); then
        log "Services exited"
        shutdown_all
      fi
    fi
    sleep 1
  done
}

main() {
  local cmd="${1:-start}"
  case "${cmd}" in
    start) cmd_start ;;
    stop) cmd_stop ;;
    restart) cmd_stop; SHUTTING_DOWN=0; cmd_start ;;
    -h | --help)
      sed -n '2,9p' "$0"
      ;;
    *)
      log "Unknown command: ${cmd} (use start | stop | restart)"
      exit 1
      ;;
  esac
}

main "$@"
