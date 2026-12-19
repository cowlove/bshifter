#!/usr/bin/env bash
set -euo pipefail
dir="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
exec python3 "$dir/onshapeAPI.py" "$@"