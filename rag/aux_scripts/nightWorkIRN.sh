#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
    '') dry_run=false ;;
    --dry-run) dry_run=true ;;
    *) echo "Uso: $0 [--dry-run]" >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    echo "Uso: $0 [--dry-run]" >&2
    exit 2
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
campaign="$PWD"
repo="$(dirname -- "$campaign")"
dump_dir="$repo/data/IRNdump"
runner="$campaign/aux_scripts/run_experiments.sh"
repetitions=5

# El primer experimento de cada grupo identifica el log del trabajador.
literal_groups=(
    "F000 F001 F002 F003 F004 F005 F006 F007 F008 F009 F010 F011 F012 F013 F014 K001 K002"
    "F100 F101 F102 F103 F104 F105"
    "F106 F107 F108 F109 F110 F111"
    "F112 F113 F114 K101 K102"
    "F200 F201 F202"
    "F203 F204"
    "F205 F206"
    "F207 F208"
    "F209 F210"
    "F211 F212"
    "F213 F214"
    "K201 K202"
)
textual_group=(F6{00..14})

if [[ ! -s "$dump_dir/neo4j.dump" || ! -x "$runner" ]]; then
    echo "Falta el dump de IRN en $dump_dir o el ejecutor en $runner." >&2
    exit 1
fi

# Validar toda la tanda antes de detener Neo4j.
literal_experiments=()
for group in "${literal_groups[@]}"; do
    read -r -a experiments <<< "$group"
    literal_experiments+=("${experiments[@]}")
done
python3 - "$campaign" "${literal_experiments[@]}" -- "${textual_group[@]}" <<'PY'
from configparser import ConfigParser
from pathlib import Path
import sys

campaign = Path(sys.argv[1])
questions = campaign / 'common' / 'questionsIRN.2.txt'
if not questions.is_file() or not questions.resolve().is_relative_to(campaign / 'common'):
    sys.exit(f'Falta una copia local del corpus de IRN: {questions}')
seen = set()
mode = 'literal'
for code in sys.argv[2:]:
    if code == '--':
        mode = 'naturallanguage'
        continue
    directory = campaign / code
    config = directory / 'config.txt'
    if code in seen or directory.is_symlink() or not config.is_file():
        sys.exit(f'Configuración ausente, duplicada o fuera de la campaña: {config}')
    seen.add(code)
    settings = ConfigParser(interpolation=None)
    with config.open(encoding='utf-8-sig') as stream:
        settings.read_file(stream)
    params = settings['CONFIG']
    if (params['DModuleAnswer'].strip().lower() != mode
            or Path(params['QuestionsFile']).resolve() != questions.resolve()
            or Path(params['OutputFile']).resolve() != directory / 'output.txt'):
        sys.exit(f'Modalidad, corpus o salida incompatibles: {config}')
PY

if "$dry_run"; then
    printf 'Dump IRN: %s/neo4j.dump\n' "$dump_dir"
    printf 'Ejecuciones por configuración: %s\n' "$repetitions"
    printf 'Literal: %s\n' "${literal_groups[@]}"
    printf 'Textual: %s\n' "${textual_group[*]}"
    exit 0
fi

# Compartir el bloqueo con rag/aux_scripts/nightWork.sh porque ambos usan Neo4j.
exec 9>"$repo/rag/.nightWork.lock"
if ! flock -n 9; then
    echo "Ya hay una tanda nightWork en ejecución." >&2
    exit 1
fi

log_dir="$campaign/night_logs/IRN_$(date +%Y%m%d_%H%M%S)_$$"
mkdir -p "$log_dir"
echo "Logs de esta tanda: $log_dir"
echo "Restaurando IRN en la base neo4j desde $dump_dir."
sudo neo4j stop
if ! sudo neo4j-admin database load --from-path="$dump_dir" neo4j --overwrite-destination=true; then
    echo "Falló la carga de IRN. Neo4j queda detenido." >&2
    exit 1
fi
sudo neo4j start
if ! timeout 120 bash -c 'until (true >/dev/tcp/127.0.0.1/7687) 2>/dev/null; do sleep 2; done'; then
    echo "Neo4j no abrió el puerto Bolt 7687 tras la restauración." >&2
    exit 1
fi

pids=()
labels=()
run_group() {
    local mode="$1" experiment status=0
    local options=()
    shift
    if [[ "$mode" == literal ]]; then
        options=(-l)
    fi
    for experiment in "$@"; do
        if ! "$runner" "${options[@]}" "$repetitions" "$experiment"; then
            echo "Falló $experiment. Continuando con el resto del grupo." >&2
            status=1
        fi
    done
    return "$status"
}

launch() {
    local mode="$1"
    shift
    labels+=("$1")
    run_group "$mode" "$@" > "$log_dir/$1.log" 2>&1 &
    pids+=("$!")
}

for group in "${literal_groups[@]}"; do
    read -r -a experiments <<< "$group"
    launch literal "${experiments[@]}"
done
launch textual "${textual_group[@]}"

status=0
for i in "${!pids[@]}"; do
    if ! wait "${pids[i]}"; then
        echo "Hubo fallos en el grupo ${labels[i]}. Revisar $log_dir/${labels[i]}.log." >&2
        status=1
    fi
done
exit "$status"
