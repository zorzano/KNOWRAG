#!/usr/bin/env python3

import sys
import re
from collections import defaultdict
import numpy as np
from scipy.stats import friedmanchisquare


EXPECTED_RUNS = 5


def parse_line(line):
    """
    Ejemplo:
    C001/execution_2608180906/rateresults.txt: 112111...
    """

    match = re.match(
        r"(C\d+)/execution_[^/]+/rateresults\.txt:\s*([1-5]+)",
        line.strip()
    )

    if not match:
        raise ValueError(f"Línea no válida: {line}")

    config = match.group(1)
    scores = [int(ch) for ch in match.group(2)]

    return config, scores


def main():
    if len(sys.argv) != 2:
        print(f"Uso: {sys.argv[0]} fichero_resultados.txt")
        sys.exit(1)

    # config -> lista de ejecuciones
    data = defaultdict(list)

    with open(sys.argv[1], "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                config, scores = parse_line(line)
                data[config].append(scores)

    if len(data) < 3:
        print("ERROR: Friedman requiere al menos 3 configuraciones.")
        sys.exit(1)

    #
    # Comprobar número de ejecuciones
    #
    errors = False

    for config, runs in sorted(data.items()):
        if len(runs) != EXPECTED_RUNS:
            print(
                f"ERROR: {config} tiene {len(runs)} ejecuciones; "
                f"se esperaban {EXPECTED_RUNS}."
            )
            errors = True

    if errors:
        sys.exit(1)

    #
    # Comprobar que todas las ejecuciones tienen
    # el mismo número de preguntas
    #
    all_lengths = set()

    for config, runs in data.items():

        lengths = {len(scores) for scores in runs}

        if len(lengths) != 1:
            print(
                f"ERROR: las ejecuciones de {config} "
                f"no tienen el mismo número de preguntas: {sorted(lengths)}"
            )
            sys.exit(1)

        all_lengths.add(next(iter(lengths)))

    if len(all_lengths) != 1:
        print(
            "ERROR: las configuraciones no tienen "
            "el mismo número de preguntas."
        )

        for config, runs in sorted(data.items()):
            print(f"  {config}: {len(runs[0])}")

        sys.exit(1)

    n_questions = next(iter(all_lengths))

    #
    # Calcular, para cada configuración,
    # la media de las 5 ejecuciones PARA CADA PREGUNTA
    #
    averaged_scores = {}

    print("Configuraciones analizadas:")
    print()

    for config in sorted(data):

        runs = np.array(data[config], dtype=float)

        # Shape:
        #   filas    = ejecuciones
        #   columnas = preguntas
        #
        # Obtenemos una media por pregunta.
        question_means = np.mean(runs, axis=0)

        averaged_scores[config] = question_means

        overall_mean = np.mean(question_means)

        print(
            f"  {config}: "
            f"runs={len(runs)}, "
            f"preguntas={n_questions}, "
            f"media={overall_mean:.4f}"
        )

    print()

    #
    # Friedman
    #
    # Cada vector contiene una observación por pregunta.
    #
    score_lists = [
        averaged_scores[config]
        for config in sorted(averaged_scores)
    ]

    statistic, p_value = friedmanchisquare(*score_lists)

    print("=== Friedman Test ===")
    print(f"Statistic = {statistic:.6f}")
    print(f"p-value   = {p_value:.6g}")
    print()

    if p_value < 0.05:
        print(
            "Resultado: existen diferencias estadísticamente "
            "significativas entre las configuraciones."
        )
    else:
        print(
            "Resultado: no se han detectado diferencias "
            "estadísticamente significativas."
        )


if __name__ == "__main__":
    main()