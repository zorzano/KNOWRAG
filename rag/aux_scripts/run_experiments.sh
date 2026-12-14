#!/usr/bin/env bash
set -euo pipefail

show_help() {
    cat <<EOF
Uso: $0 [-l] [-o] N EXPERIMENTO [EXPERIMENTO ...]

  N             Número de ejecuciones (entero positivo).
  EXPERIMENTO   Una letra seguida de números, por ejemplo E000, o rango como E111-E119.
  -l            Evalúa con RAGRateAnswersLiteral.py (rateresults_literal.tsv).
                Sin -l usa RAGRateAnswers.py (rateresults.txt).
  -o            Reutiliza EXPERIMENTO/output.txt; no ejecuta RAGAskQuestions.
                Con N mayor que 1 evalúa el mismo output.txt N veces.
  -h, --help    Muestra esta ayuda.

Ejemplos (ejecutar desde rag/):
  $0 1 D509
  $0 -l -o 1 D309
  $0 -l 5 D509-D517
EOF
}

if [ "$#" -eq 0 ]; then
    show_help
    exit 0
fi

literal_mode=false
output_only=false
positional_args=()
for arg in "$@"; do
    case "$arg" in
        -l) literal_mode=true ;;
        -o) output_only=true ;;
        -h|--help) show_help; exit 0 ;;
        -*) echo "ERROR: opción desconocida: $arg"; show_help; exit 1 ;;
        *) positional_args+=("$arg") ;;
    esac
done
set -- "${positional_args[@]}"

if [ "$#" -lt 2 ]; then
    show_help
    exit 1
fi

N="$1"
shift

if [[ ! "$N" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: N debe ser un entero positivo"
    exit 1
fi

run_experiment() {
    local exp="$1"

    echo "========================================"
    echo "Ejecutando experimento $exp"
    echo "========================================"

    if [ ! -d "$exp" ]; then
        echo "ERROR: no existe el directorio $exp"
        exit 1
    fi

    if ! "$output_only" && [ ! -f "$exp/config.txt" ]; then
        echo "ERROR: no existe $exp/config.txt"
        exit 1
    fi

    if "$output_only" && [ ! -f "$exp/output.txt" ]; then
        echo "ERROR: no existe $exp/output.txt para reutilizar con -o"
        exit 1
    fi

    for ((execution=1; execution<=N; execution++)); do

        echo "----------------------------------------"
        echo "Ejecución $execution de $N para $exp"
        echo "----------------------------------------"
        
        if ! "$output_only"; then
            local ask_log="RAGAskQuestions.$(date +%M%S).$$.log"
    
            python3 ../code/RAGAskQuestions.py \
                -filename="$exp/config.txt" \
                -logfile="$ask_log"
    

        fi

        if "$literal_mode"; then
            python3 ../code/RAGRateAnswersLiteral.py \
                -filename1="$exp/output.txt" \
                -resultfile="$exp/rateresults_literal.tsv"
        else
            local compare_log="RAGCompareAnswers.$(date +%M%S).$$.log"
            python3 ../code/RAGRateAnswers.py \
                -filename1="$exp/output.txt" \
                -resultfile="$exp/rateresults.txt" \
                -logfile="$compare_log"
        fi
	    
#	python3 ../code/RAGRateAnswers4D.py \
#            -filename1="$exp/reflexion.out.txt" \
#            -resultfile="$exp/rateresults4D.txt"

        if ! "$literal_mode"; then
        if [ -f "$compare_log" ]; then
            mv "$compare_log" "$exp/$compare_log"
        else
            echo "AVISO: no se encontró $compare_log para $exp"
        fi
        fi

        if ! "$output_only"; then
            if [ -f "$ask_log" ]; then
                mv "$ask_log" "$exp/$ask_log"
            else
                echo "AVISO: no se encontró $ask_log para $exp"
            fi
        fi



        #
        # Guardar todos los .txt y .tsv de esta ejecución
        #
        timestamp=$(date +"%y%m%d%H%M")
        execution_dir="$exp/execution_$timestamp"

        # Evitar colisiones si hay varias ejecuciones en el mismo minuto
        if [ -d "$execution_dir" ]; then
            suffix=2
            while [ -d "${execution_dir}_$suffix" ]; do
                ((suffix++))
            done
            execution_dir="${execution_dir}_$suffix"
        fi

        mkdir "$execution_dir"

        # Conservar la configuración para las siguientes ejecuciones.
        if [ -f "$exp/config.txt" ]; then
            cp "$exp/config.txt" "$execution_dir/"
        fi

        # En modo -o, el mismo output se necesita hasta la última repetición.
        if "$output_only" && (( execution < N )); then
            cp "$exp/output.txt" "$execution_dir/"
        fi

        while IFS= read -r -d '' file; do
            if "$output_only" && (( execution < N )) && [[ "$file" == "$exp/output.txt" ]]; then
                continue
            fi
            mv "$file" "$execution_dir/"
        done < <(find "$exp" -maxdepth 1 -type f \( -name "*.txt" -o -name "*.tsv" -o -name "*.log" \) \
            ! -name "config.txt" \
            ! -name "result.txt" ! -name "results.txt" ! -name "reflexion.out.txt" -print0)

        echo "Resultados guardados en $execution_dir"

    done

    echo "Experimento $exp terminado ($N ejecuciones)"
}

expand_range() {
    local range="$1"
    local start="${range%-*}"
    local end="${range#*-}"

    if [[ ! "$start" =~ ^[a-zA-Z][0-9]+$ || ! "$end" =~ ^[a-zA-Z][0-9]+$ ]]; then
        echo "ERROR: rango no válido: $range"
        exit 1
    fi

    local prefix_start="${start:0:1}"
    local prefix_end="${end:0:1}"

    if [ "$prefix_start" != "$prefix_end" ]; then
        echo "ERROR: los rangos deben tener el mismo prefijo: $range"
        exit 1
    fi

    local start_num="${start:1}"
    local end_num="${end:1}"
    local width="${#start_num}"

    # Forzar base 10 para evitar problemas con ceros iniciales
    start_num=$((10#$start_num))
    end_num=$((10#$end_num))

    if [ "$start_num" -gt "$end_num" ]; then
        echo "ERROR: rango descendente no permitido: $range"
        exit 1
    fi

    for ((i=start_num; i<=end_num; i++)); do
        printf "%s%0${width}d\n" "$prefix_start" "$i"
    done
}

for arg in "$@"; do
    if [[ "$arg" == *"-"* ]]; then
        while IFS= read -r exp; do
            run_experiment "$exp"
        done < <(expand_range "$arg")
    else
        if [[ ! "$arg" =~ ^([a-zA-Z0-9_]+/)?[a-zA-Z][0-9]+$ ]]; then
            echo "ERROR: experimento no válido: $arg"
            exit 1
        fi

        run_experiment "$arg"
    fi
done
