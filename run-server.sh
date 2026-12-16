#!/bin/sh
set -eu
CDPATH= cd -- "$(dirname -- "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "Install uv and add it to PATH before starting the server." >&2
    exit 1
fi
if [ ! -f config.yaml ]; then
    echo "Run run-admin.sh to whitelist an instrument or configure config.yaml manually." >&2
    exit 1
fi
if [ -z "${DAW_API_TOKEN:-}" ]; then
    echo "Set DAW_API_TOKEN before starting the server. See README.md." >&2
    exit 1
fi

exec uv run --locked --no-dev uvicorn server:app --host 127.0.0.1 --port 8765 "$@" \
    --workers 1 --no-proxy-headers --limit-concurrency 16
