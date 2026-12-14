from pathlib import Path
import re
import sys

RESULTS_PATTERN = re.compile(r"^\s*(\d+)\s+Grade:\s*(\d+)")


def load_rateresults(base_dir: Path):
    """
    Devuelve un diccionario:
        (directorio, numero_pregunta) -> grado
    Ejemplo:
        ("C001", 3) -> 2
    """

    grades = {}

    for subdir in sorted(base_dir.iterdir()):
        if not subdir.is_dir():
            continue

        if not re.fullmatch(r"C\d{3}", subdir.name):
            continue

        result_file = subdir / "rateresults.txt"

        if not result_file.exists():
            continue

        with result_file.open("r", encoding="utf-8") as f:
            lines = f.readlines()

        for line in lines[1:]:
            match = RESULTS_PATTERN.search(line)
            if not match:
                continue

            question_number = int(match.group(1))
            grade = int(match.group(2))

            grades[(subdir.name, question_number)] = grade

    return grades


def main():
    if len(sys.argv) != 2:
        print(f"Uso: {sys.argv[0]} fichero_preguntas.txt")
        sys.exit(1)

    input_file = Path(sys.argv[1])
    grades = load_rateresults(Path("."))

    with input_file.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue

            experiment, question = line.split()
            question = int(question)

            grade = grades.get((experiment, question))

            if grade is None:
                print(f"{experiment}\t{question}\tNOT_FOUND")
            else:
                print(f"{experiment}\t{question}\t{grade}")


if __name__ == "__main__":
    main()
