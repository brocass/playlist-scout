#!/bin/sh
set -e

PORT="${PORT:-8080}"
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
  groupadd -o -g "$PGID" scout 2>/dev/null || true
  useradd -o -u "$PUID" -g "$PGID" -M -s /bin/sh scout 2>/dev/null || true
  mkdir -p "$DATA_DIR"
  chown -R "$PUID:$PGID" "$DATA_DIR"
  exec gosu "$PUID:$PGID" \
    python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
      --proxy-headers --forwarded-allow-ips="*"
fi

exec python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
      --proxy-headers --forwarded-allow-ips="*"
