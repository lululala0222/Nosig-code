#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

shopt -s nullglob
figures=(paper_figs/*.pdf)
tables=(paper_figs/tab_*.tex)
if (( ${#figures[@]} == 0 || ${#tables[@]} == 0 )) || [[ ! -f paper_figs/numbers.tex ]]; then
    echo "paper-sync requires generated figures, tables, and numbers.tex in paper_figs/" >&2
    exit 1
fi

mkdir -p paper/generated
cp -- "${figures[@]}" "${tables[@]}" paper/generated/
cp -- paper_figs/numbers.tex paper/numbers.tex
