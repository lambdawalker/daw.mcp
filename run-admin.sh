#!/bin/sh
set -eu
CDPATH= cd -- "$(dirname -- "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "Install uv and add it to PATH before starting the dashboard." >&2
    exit 1
fi
exec uv run --locked --no-dev admin.py "$@"
