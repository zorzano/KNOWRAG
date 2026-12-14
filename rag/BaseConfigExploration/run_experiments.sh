#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

runner=./aux_scripts/run_experiments.sh
baseline=BaseConfigExploration/E000
shopt -s nullglob

experiments=()
for config in BaseConfigExploration/*/config.txt; do
    experiment=${config%/config.txt}
    if [[ "$experiment" != "$baseline" ]]; then
        experiments+=("$experiment")
    fi
done

"$runner" -l 1 "$baseline"

if (( ${#experiments[@]} > 0 )); then
    printf '%s\0' "${experiments[@]}" | xargs -0 -n 1 -P 10 "$runner" -l 1
fi
