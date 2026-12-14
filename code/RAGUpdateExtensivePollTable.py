"""Actualiza la columna llm de la encuesta extensa con cinco ejecuciones de P001."""
import argparse
import csv
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import re
from stat import S_IMODE
from tempfile import NamedTemporaryFile

from RAGPollMergeGrades import read_judge_grades


INPUT = Path("rag/P001/extensivePoll.judge-input.txt")
TABLE = Path("rag/poll/extensivePoll.comparison.tsv")
RESULTS = "extensivePoll.judge-results.txt"
RUN_COUNT = 5


def normalize(text):
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def update(root, run_names):
    experiment = root / INPUT.parent
    if run_names:
        if any(not re.fullmatch(r"judge-run\.[A-Za-z0-9]+", name) for name in run_names):
            raise ValueError("Indica nombres de directorios judge-run.* de P001")
        runs = [experiment / name for name in run_names]
    else:
        runs = sorted(path for path in experiment.glob("judge-run.*")
                      if (path / RESULTS).is_file())
    if len(runs) != RUN_COUNT or len({run.resolve() for run in runs}) != RUN_COUNT:
        raise ValueError("Se necesitan cinco ejecuciones distintas; usa --runs para seleccionarlas")

    table = root / TABLE
    original = table.read_bytes()
    with StringIO(original.decode("utf-8"), newline="") as stream:
        header, *rows = csv.reader(stream, delimiter="\t", strict=True)
    columns = ("caso_id", "pregunta", "referencia", "respuesta", "llm")
    if len(set(header)) != len(header) or not set(columns) <= set(header):
        raise ValueError(f"{table}: cabeceras ausentes o duplicadas")
    if not rows or any(len(row) != len(header) for row in rows):
        raise ValueError(f"{table}: tabla sin casos o con filas incompletas")
    case_id, question, reference, answer, llm = map(header.index, columns)
    ids = [row[case_id].strip() for row in rows]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError(f"{table}: identificadores de caso vacíos o duplicados")

    cases = [tuple(normalize(row[index]) for index in (question, reference, answer))
             for row in rows]
    input_path = root / INPUT
    input_data = input_path.read_bytes()
    markers = re.split(r"(?m)^<([QRA])>", input_data.decode("utf-8"))
    if (markers[0].strip() or markers[1::2] != ["Q", "R", "A"] * len(cases)
            or [normalize(field) for field in markers[2::2]] != [
                field for case in cases for field in case
            ]):
        raise ValueError(f"{input_path}: los casos no coinciden en contenido y orden con {table}")

    digest = sha256(input_data).hexdigest()
    questions = [case[0] for case in cases]
    runs_grades = []
    for run in runs:
        manifest = run / "provenance.txt"
        if f"{digest}  {INPUT.as_posix()}" not in manifest.read_text(encoding="utf-8").splitlines():
            raise ValueError(f"{manifest}: el hash de la entrada no coincide")
        results = run / RESULTS
        summary, grades = read_judge_grades(results, questions)
        summary_lines = summary.splitlines()
        if (f"File 1:{INPUT.as_posix()}" not in summary_lines
                or "".join(map(str, grades)) not in summary_lines):
            raise ValueError(f"{results}: el resumen no coincide con la entrada o el detalle")
        runs_grades.append(grades)

    for row, grades in zip(rows, zip(*runs_grades)):
        row[llm] = f"{sum(grades) / RUN_COUNT:.1f}"
    with StringIO(newline="") as stream:
        csv.writer(stream, delimiter="\t").writerows([header, *rows])
        updated = stream.getvalue().encode("utf-8")
    if updated != original:
        with NamedTemporaryFile(dir=table.parent, delete=False) as stream:
            temp = Path(stream.name)
            try:
                stream.write(updated)
                stream.close()
                temp.chmod(S_IMODE(table.stat().st_mode))
                if table.read_bytes() != original:
                    raise ValueError(f"{table}: la tabla cambió durante el cálculo")
                os.replace(temp, table)
            finally:
                temp.unlink(missing_ok=True)
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", nargs=RUN_COUNT, metavar="DIRECTORIO",
                        help="nombres de cinco directorios judge-run.*; por defecto, los cinco completos")
    args = parser.parse_args()
    try:
        count = update(Path(__file__).resolve().parents[1], args.runs)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"Error: {exc}\n")
    print(f"{TABLE}: verificadas {count} medias de {RUN_COUNT} ejecuciones")


if __name__ == "__main__":
    main()
