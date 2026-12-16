#!/bin/sh
set -eu
exec "$(dirname -- "$0")/run-server.sh" "$@"
