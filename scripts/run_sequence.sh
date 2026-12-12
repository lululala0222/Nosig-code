#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PYTHON="$ROOT/third_party/sequence-venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
    printf 'run scripts/setup_sequence.sh first\n' >&2
    exit 1
fi
exec "$PYTHON" "$ROOT/scripts/run_sequence.py" "$@"
