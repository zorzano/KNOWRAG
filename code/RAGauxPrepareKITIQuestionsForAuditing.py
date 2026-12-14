#!/usr/bin/env python3

import sys
import os
import re


def load_rateresults(filename):
    """
    Lee un fichero rateresults.txt y devuelve un diccionario:

        numero_pregunta -> (grade, pregunta)
    """
    results = {}

    # Ejemplo:
    # 17 Grade: 3 Question: Horario de reuniones
    pattern = re.compile(
        r'^\s*(\d+)\s+Grade:\s*(\d+)\s+Question:\s*(.*)$'
    )

    with open(filename, "r", encoding="utf-8") as f:
        for line in f:
            match = pattern.match(line.rstrip("\n"))

            if match:
                question_number = int(match.group(1))
                grade = match.group(2)
                question = match.group(3).strip()

                results[question_number] = (grade, question)

    return results


def main():
    if len(sys.argv) != 2:
        print(
            f"Uso: {sys.argv[0]} fichero_entrada",
            file=sys.stderr
        )
        sys.exit(1)

    input_filename = sys.argv[1]

    # Para no releer varias veces el mismo rateresults.txt
    cache = {}

    with open(input_filename, "r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            line = line.strip()

            if not line:
                continue

            fields = line.split("\t")

            if len(fields) != 2:
                print(
                    f"ERROR: línea {line_number} inválida: {line}",
                    file=sys.stderr
                )
                continue

            directory = fields[0]

            try:
                question_number = int(fields[1])
            except ValueError:
                print(
                    f"ERROR: número de pregunta inválido en línea "
                    f"{line_number}: {fields[1]}",
                    file=sys.stderr
                )
                continue

            if directory not in cache:
                results_filename = os.path.join(
                    directory,
                    "rateresults.txt"
                )

                if not os.path.isfile(results_filename):
                    print(
                        f"ERROR: no existe {results_filename}",
                        file=sys.stderr
                    )
                    cache[directory] = {}
                else:
                    cache[directory] = load_rateresults(
                        results_filename
                    )

            results = cache[directory]

            if question_number not in results:
                print(
                    f"ERROR: pregunta {question_number} no encontrada "
                    f"en {directory}/rateresults.txt",
                    file=sys.stderr
                )
                continue

            grade, question = results[question_number]

            print(
                f"{directory}\t"
                f"{question_number}\t"
                f"{grade}\t"
                f"{question}"
            )


if __name__ == "__main__":
    main()
