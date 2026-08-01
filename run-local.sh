#!/usr/bin/env bash
# Arranca myredis + la demo-api en local (sin Docker), para probar la terminal
# de la web. Todo con python3, cero dependencias.
#
#   ./run-local.sh
#
# Luego arranca la web con el endpoint apuntando aquí:
#   PUBLIC_DEMO_API=http://localhost:8099 npm run dev   (en ../portfolio)
set -euo pipefail

# Ruta al código de myredis (repo hermano ../myredis-python; ajústala si lo mueves).
MYREDIS_SERVER="${MYREDIS_SERVER:-$(cd "$(dirname "$0")" && pwd)/../myredis-python/server}"

export MYREDIS_HOST="${MYREDIS_HOST:-127.0.0.1}"
export MYREDIS_PORT="${MYREDIS_PORT:-6380}"
export API_HOST="${API_HOST:-127.0.0.1}"
export API_PORT="${API_PORT:-8099}"   # 8080 lo usa el homelab (Quartz); usamos 8099
export ALLOWED_ORIGIN="${ALLOWED_ORIGIN:-*}"

HERE="$(cd "$(dirname "$0")" && pwd)"

echo "▶ myredis   → ${MYREDIS_HOST}:${MYREDIS_PORT}"
( cd "$MYREDIS_SERVER" && exec python3 -m myredis ) &
MR=$!

echo "▶ demo-api  → http://${API_HOST}:${API_PORT}"
python3 "$HERE/api/demo_api.py" &
API=$!

trap 'echo; echo "parando..."; kill "$MR" "$API" 2>/dev/null || true' INT TERM EXIT
wait
