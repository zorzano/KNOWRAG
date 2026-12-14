#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -eq 0 ]; then
    echo "Uso: $0 directorio1 [directorio2 ...]"
    exit 1
fi

for dir in "$@"; do

    if [ ! -d "$dir" ]; then
        echo "ERROR: no existe el directorio $dir"
        continue
    fi

    for execution_dir in "$dir"/execution_*; do

        # Si no existe ningún execution_*, el patrón queda sin expandir
        [ -d "$execution_dir" ] || continue

        echo "Procesando $execution_dir"

        python3 ../code/RAGRateAnswers4D.py \
            -filename1="$execution_dir/reflexion.out.txt" \
            -resultfile="$execution_dir/rateresults4D.txt"

    done
done
