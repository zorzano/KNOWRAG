#!/usr/bin/env python3

import sys
import re
from collections import OrderedDict
import numpy as np
from scipy.stats import wilcoxon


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


def holm_correction(p_values):
    """
    Corrección Holm-Bonferroni.

    Devuelve los p-values ajustados en el mismo orden
    que los p-values originales.
    """
    n = len(p_values)

    order = np.argsort(p_values)
    sorted_p = np.array(p_values)[order]

    adjusted_sorted = np.empty(n)

    previous = 0.0

    for i, p in enumerate(sorted_p):
        adjusted = (n - i) * p

        # Holm requiere monotonía
        adjusted = max(adjusted, previous)
        adjusted = min(adjusted, 1.0)

        adjusted_sorted[i] = adjusted
        previous = adjusted

    adjusted = np.empty(n)

    for i, idx in enumerate(order):
        adjusted[idx] = adjusted_sorted[i]

    return adjusted


def main():
    if len(sys.argv) != 2:
        print(f"Uso: {sys.argv[0]} fichero_resultados.txt")
        sys.exit(1)

    input_file = sys.argv[1]

    # OrderedDict para conservar el orden de aparición.
    # La primera configuración será el baseline.
    data = OrderedDict()

    with open(input_file, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                config, scores = parse_line(line)

                if config not in data:
                    data[config] = []

                data[config].append(scores)

    if len(data) < 2:
        print("ERROR: hacen falta al menos dos configuraciones.")
        sys.exit(1)

    #
    # Comprobar 5 ejecuciones por configuración
    #
    for config, runs in data.items():
        if len(runs) != EXPECTED_RUNS:
            print(
                f"ERROR: {config} tiene {len(runs)} ejecuciones; "
                f"se esperaban {EXPECTED_RUNS}."
            )
            sys.exit(1)

    #
    # Comprobar número de preguntas
    #
    n_questions = None

    for config, runs in data.items():

        lengths = {len(scores) for scores in runs}

        if len(lengths) != 1:
            print(
                f"ERROR: las ejecuciones de {config} "
                f"no tienen la misma longitud: {sorted(lengths)}"
            )
            sys.exit(1)

        current_length = next(iter(lengths))

        if n_questions is None:
            n_questions = current_length
        elif current_length != n_questions:
            print(
                f"ERROR: {config} tiene {current_length} preguntas "
                f"y se esperaban {n_questions}."
            )
            sys.exit(1)

    #
    # Media de las cinco ejecuciones, pregunta a pregunta
    #
    averaged_scores = OrderedDict()

    for config, runs in data.items():
        runs_array = np.array(runs, dtype=float)

        # Una media por pregunta
        averaged_scores[config] = np.mean(runs_array, axis=0)

    #
    # Primera configuración = baseline
    #
    baseline_name = next(iter(averaged_scores))
    baseline_scores = averaged_scores[baseline_name]

    print(f"Baseline: {baseline_name}")
    print(f"Runs por configuración: {EXPECTED_RUNS}")
    print(f"Preguntas: {n_questions}")
    print()

    results = []

    #
    # Wilcoxon baseline vs cada configuración
    #
    for config_name, scores in list(averaged_scores.items())[1:]:

        statistic, p_value = wilcoxon(
            baseline_scores,
            scores,
            alternative="two-sided",
            zero_method="wilcox"
        )

        mean_baseline = np.mean(baseline_scores)
        mean_config = np.mean(scores)

        results.append({
            "config": config_name,
            "mean_baseline": mean_baseline,
            "mean_config": mean_config,
            "diff": mean_config - mean_baseline,
            "statistic": statistic,
            "p": p_value
        })

    #
    # Holm correction
    #
    raw_p_values = [r["p"] for r in results]
    adjusted_p_values = holm_correction(raw_p_values)

    for result, p_holm in zip(results, adjusted_p_values):
        result["p_holm"] = p_holm

    #
    # Mostrar resultados
    #
    for r in results:

        print(f"{baseline_name} vs {r['config']}")
        print(f"  mean {baseline_name}: {r['mean_baseline']:.4f}")
        print(f"  mean {r['config']}: {r['mean_config']:.4f}")
        print(f"  diff: {r['diff']:.4f}")
        print(f"  Wilcoxon statistic: {r['statistic']}")
        print(f"  p-value:      {r['p']:.6g}")
        print(f"  p-value Holm: {r['p_holm']:.6g}")

        if r["p_holm"] < 0.05:
            print("  Significant after Holm: YES")
        else:
            print("  Significant after Holm: NO")

        print()


if __name__ == "__main__":
    main()