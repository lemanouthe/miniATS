#!/bin/sh
set -e

python manage.py migrate --noinput

if [ "${SEED_DEMO:-0}" = "1" ]; then
    python manage.py seed_demo
fi

# ASGI (workers uvicorn) : nécessaire au serveur MCP sur /api/mcp/
exec gunicorn config.asgi:application \
    --worker-class uvicorn_worker.UvicornWorker \
    --bind "0.0.0.0:${PORT:-8000}" \
    --workers "${GUNICORN_WORKERS:-3}" \
    --timeout 60 \
    --access-logfile - \
    --error-logfile -
