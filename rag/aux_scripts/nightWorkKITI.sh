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
dump_dir="$(realpath -m -- "${KITI_DUMP_DIR:-$repo/data/KITIdump}")"
runner="$campaign/aux_scripts/run_experiments.sh"
repetitions=5

# El primer experimento de cada grupo identifica el log del trabajador.
literal_groups=(
    "F300 F301 F302 F303 F304 F305 F306 F307 F308 F309 F310 F311 F312 F313 F314 K301 K302"
    "F400 F401 F402 F403 F404 F405"
    "F406 F407 F408 F409 F410 F411"
    "F412 F413 F414 K401 K402"
    "F500 F501 F502"
    "F503 F504"
    "F505 F506"
    "F507 F508"
    "F509 F510"
    "F511 F512"
    "F513 F514"
    "K501 K502"
)
textual_group=(F7{00..14})

if [[ ! -x "$runner" ]]; then
    echo "Falta el ejecutor en $runner." >&2
    exit 1
fi

# Validar toda la tanda antes de detener Neo4j.
literal_experiments=()
for group in "${literal_groups[@]}"; do
    read -r -a experiments <<< "$group"
    literal_experiments+=("${experiments[@]}")
done
python3 - "$campaign" "${literal_experiments[@]}" -- "${textual_group[@]}" <<'PY'
from configparser import ConfigParser, Error
from pathlib import Path
import sys

campaign = Path(sys.argv[1])
common = campaign / 'common'
questions_by_mode = {
    'literal': common / 'questions.KITI.literal.2.txt',
    'naturallanguage': common / 'questionsKITI.2.txt',
}
for questions in questions_by_mode.values():
    if not questions.is_file() or not questions.resolve().is_relative_to(common):
        sys.exit(f'Falta una copia local del corpus KITI: {questions}')

models = {
    '3': 'meta-llama/llama-3.1-70b-instruct',
    '4': 'meta-llama/llama-3.1-8b-instruct',
    '5': 'qwen/qwen3-32b',
    '7': 'meta-llama/llama-3.1-70b-instruct',
}
seen = set()
mode = 'literal'
for code in sys.argv[2:]:
    if code == '--':
        mode = 'naturallanguage'
        continue
    directory = campaign / code
    config = directory / 'config.txt'
    if code in seen or directory.is_symlink() or config.is_symlink():
        sys.exit(f'Configuración duplicada o fuera de la campaña: {config}')
    seen.add(code)
    try:
        settings = ConfigParser()
        with config.open(encoding='utf-8') as stream:
            settings.read_file(stream)
        params = settings['CONFIG']
        method = {'01': 'kaping', '02': 'structgpt'}[code[2:]] if code.startswith('K') else 'knowrag'
        limits = [params.getint(key) for key in
                  ('extractTerms', 'nHitsKG', 'extractLoopTerms', 'nLoopsExtra')]
        uses_kg = method != 'knowrag' or code[2:] != '00'
        if (params['DModuleAnswer'].strip().lower() != mode
                or Path(params['QuestionsFile']).resolve() != questions_by_mode[mode].resolve()
                or Path(params['OutputFile']).resolve() != directory / 'output.txt'
                or params['LLMModel'] != models[code[1]]
                or params.get('method', 'knowrag').strip().lower() != method
                or params['KG'] != ('Yes' if uses_kg else 'No')
                or any(limit < 0 for limit in limits)
                or (uses_kg and limits[1] < 1)
                or (method != 'knowrag' and params.get('entityLinker') != 'embedding')):
            sys.exit(f'Modalidad, corpus, salida, modelo o parámetros incompatibles: {config}')
    except (Error, OSError, KeyError, ValueError) as exc:
        sys.exit(f'Configuración inválida en {config}: {exc}')
print(f'Configuraciones KITI verificadas: {len(seen)}')
PY

if "$dry_run"; then
    printf 'Dump KITI: %s/neo4j.dump\n' "$dump_dir"
    printf 'Ejecuciones por configuración: %s\n' "$repetitions"
    printf 'Literal: %s\n' "${literal_groups[@]}"
    printf 'Textual: %s\n' "${textual_group[*]}"
fi

if [[ ! -s "$dump_dir/neo4j.dump" ]]; then
    echo "Falta el dump de KITI: $dump_dir/neo4j.dump. Puedes indicar KITI_DUMP_DIR." >&2
    exit 1
fi

if "$dry_run"; then
    exit 0
fi

# Compartir el bloqueo con rag/aux_scripts/nightWork.sh porque ambos usan Neo4j.
exec 9>"$repo/rag/.nightWork.lock"
if ! flock -n 9; then
    echo "Ya hay una tanda nightWork en ejecución." >&2
    exit 1
fi

log_dir="$campaign/night_logs/KITI_$(date +%Y%m%d_%H%M%S)_$$"
mkdir -p "$log_dir"
echo "Logs de esta tanda: $log_dir"
echo "Restaurando KITI en la base neo4j desde $dump_dir."
sudo neo4j stop
if ! sudo neo4j-admin database load --from-path="$dump_dir" neo4j --overwrite-destination=true; then
    echo "Falló la carga de KITI. Neo4j queda detenido." >&2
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
