"""Join survey ratings and judge grades locally, without personal metadata."""
import argparse
import csv
from pathlib import Path
import re

from RAGPollToJudge import extract_cases


def read_judge_grades(results, questions):
    # Questions can span lines; resource columns occupy the end of the last line.
    summary, marker, detail = results.read_text(encoding="utf-8").partition("Detalle\t")
    if not marker:
        raise ValueError(f"{results}: no se encuentra el detalle de notas del juez")
    matches = list(re.finditer(
        r"^(\d+) Grade: (\d+) Question: (.*?)(?=^\d+ Grade:|\Z)",
        detail, re.MULTILINE | re.DOTALL,
    ))
    if len(matches) != len(questions):
        raise ValueError(f"{results}: el número de notas del juez no coincide con los casos")

    grades = []
    for index, (question, match) in enumerate(zip(questions, matches), 1):
        judge_index, grade, question_resources = match.groups()
        judge_question = question_resources.rstrip("\r\n").rsplit("\t", 4)[0]
        if int(judge_index) != index or judge_question != question:
            raise ValueError(f"{results}: el caso {index} no coincide con el detalle del juez")
        if int(grade) not in range(1, 6):
            raise ValueError(f"{results}: nota del juez fuera de escala en caso {index}")
        grades.append(int(grade))
    return summary, grades


def merge(source, mapping, results, output):
    cases = extract_cases(source)
    with source.open(encoding="utf-8-sig", newline="") as stream:
        survey = list(csv.reader(stream, delimiter="\t"))
    if len(survey) < 2:
        raise ValueError("La encuesta no contiene participantes")
    if any(len(row) != len(survey[0]) for row in survey[1:]):
        raise ValueError("Hay filas de encuesta con un número de columnas incorrecto")
    with mapping.open(encoding="utf-8", newline="") as stream:
        mapped = list(csv.DictReader(stream, delimiter="\t"))
    expected = [(i, case[0]) for i, case in enumerate(cases, 1)]
    actual = [(int(row["case_index_1based"]), int(row["tsv_column_1based"]))
              for row in mapped]
    if actual != expected:
        raise ValueError("La correspondencia no coincide con los casos del TSV")

    _, grades = read_judge_grades(results, [case[1] for case in cases])

    rows = []
    seen = set()
    for index, ((column, question, reference, answer), grade) in enumerate(zip(cases, grades), 1):
        ratings = []
        identifiers = set()
        for participant, row in enumerate(survey[1:], 1):
            human = re.search(r"\[(C\d{3}-\d+)-([1-5])\]\s*$", row[column - 1])
            if not human:
                raise ValueError(f"Nota humana ausente o inválida: caso {index}, participante {participant}")
            identifiers.add(human[1])
            ratings.append(int(human[2]))
        if len(identifiers) != 1:
            raise ValueError(f"Identificadores humanos inconsistentes en caso {index}")
        identifier = identifiers.pop()
        if identifier in seen:
            raise ValueError(f"Identificador de caso duplicado: {identifier}")
        seen.add(identifier)
        rows.append([identifier, question, reference, answer, grade, *ratings])

    # Exclusive creation preserves previous results if the command is repeated.
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["caso_id", "pregunta", "referencia", "respuesta", "llm",
                         *[f"humano_{i:02d}" for i in range(1, len(survey))]])
        writer.writerows(rows)
    print(f"Tabla generada: {len(rows)} casos, {len(survey) - 1} participantes: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "mapping", "results", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    merge(args.source, args.mapping, args.results, args.output)


if __name__ == "__main__":
    main()
