"""Extract judge cases from survey column headers, without reading participant rows."""
import argparse
import csv
from pathlib import Path
import re


def extract_cases(source):
    with source.open(encoding="utf-8-sig", newline="") as stream:
        headers = next(csv.reader(stream, delimiter="\t"))
    cases = []
    for column, header in enumerate(headers, start=1):
        if not header.strip().startswith("PREGUNTA:"):
            continue
        match = re.fullmatch(
            r"\s*PREGUNTA:\s*(.*?)\s+REFERENCIA:\s*(.*?)\s+RESPUESTA:\s*(.*?)\s*",
            header, flags=re.DOTALL,
        )
        if not match:
            raise ValueError(f"Cabecera de caso no reconocida en columna {column}")
        question, reference, answer = match.groups()
        if not question or not answer:
            raise ValueError(f"Pregunta o respuesta vacía en columna {column}")
        if any(line.startswith("<") for field in match.groups() for line in field.splitlines()):
            raise ValueError(f"Marcadores incompatibles en columna {column}")
        cases.append((column, question, reference, answer))
    if not cases:
        raise ValueError("No se encontraron casos en las cabeceras")
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    cases = extract_cases(args.source)
    mapping = args.output.with_suffix(args.output.suffix + ".columns.tsv")
    if args.output.exists() or mapping.exists():
        parser.error("La salida o su correspondencia ya existen; usa otro nombre.")
    with args.output.open("x", encoding="utf-8") as stream:
        for _, question, reference, answer in cases:
            stream.write(f"<Q>\n{question}\n<R>\n{reference}\n<A>\n{answer}\n")
    with mapping.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["case_index_1based", "tsv_column_1based"])
        writer.writerows((index, case[0]) for index, case in enumerate(cases, start=1))
    print(f"Generados {len(cases)} casos: {args.output}")
    print(f"Correspondencia de columnas: {mapping}")


if __name__ == "__main__":
    main()
