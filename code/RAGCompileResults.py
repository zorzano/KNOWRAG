import argparse
import os
import glob
import csv
import sys
from decimal import Decimal, InvalidOperation
from RAGTokenUsage import RESOURCE_FIELDS, parse_token_lines


def read_resources(execution_dir):
    """Read per-question resources, falling back to legacy run summaries."""
    resources = ['NA'] * 4
    result_path = os.path.join(execution_dir, 'result.txt')
    if os.path.isfile(result_path):
        fields = ('Total questions', 'Embedding Tokens', 'Completion Tokens', 'Seconds')
        with open(result_path, encoding='utf-8') as source:
            for line in source:
                key, separator, value = line.partition(':')
                if separator and key.strip() in fields:
                    resources[fields.index(key.strip())] = value.strip()

    output_path = os.path.join(execution_dir, 'output.txt')
    if not os.path.isfile(output_path):
        return resources

    questions = []
    token_lines = None
    has_tokens = False
    with open(output_path, encoding='utf-8') as source:
        for line in source:
            marker = line.strip()
            if marker.startswith('<') and marker.endswith('>'):
                if token_lines is not None:
                    questions[-1] = parse_token_lines(token_lines)
                    token_lines = None
                if marker == '<Q>':
                    questions.append(('NA',) * len(RESOURCE_FIELDS))
                elif marker == '<T>' and questions:
                    has_tokens = True
                    token_lines = []
            elif token_lines is not None:
                token_lines.append(line)
    if token_lines is not None:
        questions[-1] = parse_token_lines(token_lines)

    if questions:
        resources[0] = len(questions)
    if has_tokens:
        totals = []
        for index in range(len(RESOURCE_FIELDS)):
            values = [row[index] for row in questions]
            totals.append(sum(Decimal(value) for value in values)
                          if all(value != 'NA' for value in values) else 'NA')
        upload, download, embedding, seconds = totals
        completion = upload + download if upload != 'NA' and download != 'NA' else 'NA'
        resources[1:] = embedding, completion, seconds
    return resources


def execution_order(path):
    timestamp, _, suffix = os.path.basename(path)[len('execution_'):].partition('_')
    return timestamp, int(suffix) if suffix.isdecimal() else 0, path


def select_executions(root_dir):
    by_experiment = {}
    for path in sorted(glob.glob(os.path.join(root_dir, '*', 'execution_*'))):
        if os.path.isdir(path):
            by_experiment.setdefault(os.path.dirname(path), []).append(path)

    return {experiment: sorted(paths, key=execution_order)[-5:]
            for experiment, paths in by_experiment.items()}


def compile_literal_results(root_dir, execution_dirs=None):
    if execution_dirs is None:
        execution_dirs = [path for paths in select_executions(root_dir).values() for path in paths]
    writer = csv.writer(sys.stdout, delimiter='\t')
    writer.writerow(['Experimento', 'Ejecución', 'Preguntas', 'Recall', 'Precision',
                     'Errores', *RESOURCE_FIELDS])
    for execution_dir in execution_dirs:
        path = os.path.join(execution_dir, 'rateresults_literal.tsv')
        if not os.path.isfile(path):
            continue
        try:
            before = os.stat(path)
            with open(path, encoding='utf-8', newline='') as source:
                reader = csv.DictReader(source, delimiter='\t')
                if not {'Recall', 'Precision', 'Pregunta'}.issubset(reader.fieldnames or []):
                    raise ValueError('missing TSV header')
                rows = list(reader)
            after = os.stat(path)
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('evaluation is being written')
            if not rows:
                raise ValueError('empty evaluation')
            for row in rows:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError('incomplete TSV row')
                for field in ('Recall', 'Precision'):
                    if row[field] != 'ERROR':
                        value = Decimal(row[field])
                        if not value.is_finite() or not 0 <= value <= 1:
                            raise ValueError('invalid metric')
            valid = [row for row in rows if row['Recall'] != 'ERROR' and row['Precision'] != 'ERROR']
            means = [sum(Decimal(row[field]) for row in valid) / len(valid) if valid else 'NA'
                     for field in ('Recall', 'Precision')]
            totals = []
            for field in RESOURCE_FIELDS:
                values = [row.get(field, 'NA') for row in rows]
                numbers = [Decimal(value) for value in values if value not in ('NA', '')]
                if any(not value.is_finite() or value < 0 for value in numbers):
                    raise ValueError('invalid resource value')
                totals.append(sum(numbers) if len(numbers) == len(rows) else 'NA')
            output_path = os.path.join(execution_dir, 'output.txt')
            if os.path.isfile(output_path):
                with open(output_path, encoding='utf-8') as source:
                    question_count = sum(line.startswith('<Q>') for line in source)
                if question_count != len(rows):
                    raise ValueError('evaluation/output question count mismatch')
        except (OSError, ValueError, InvalidOperation, csv.Error, UnicodeError) as exc:
            print(f'AVISO: se omite {path}: {exc}', file=sys.stderr)
            continue
        writer.writerow([os.path.basename(os.path.dirname(execution_dir)),
                         os.path.basename(execution_dir), len(rows), *means,
                         len(rows) - len(valid), *totals])


parser = argparse.ArgumentParser()
parser.add_argument('-l', action='store_true', help='compilar evaluaciones literales')
parser.add_argument('--manifest', help='guardar las carpetas seleccionadas en un TSV')
args = parser.parse_args()

selected = select_executions('.')
execution_dirs = []
for experiment, paths in selected.items():
    execution_dirs.extend(paths)
    if len(paths) < 5:
        print(f'AVISO: {os.path.basename(experiment)} tiene {len(paths)} de 5 ejecuciones archivadas.',
              file=sys.stderr)

if args.manifest:
    with open(args.manifest, 'w', encoding='utf-8', newline='') as manifest:
        writer = csv.writer(manifest, delimiter='\t')
        writer.writerow(['Experimento', 'Ejecución'])
        for path in execution_dirs:
            writer.writerow([os.path.basename(os.path.dirname(path)), os.path.basename(path)])

if args.l:
    compile_literal_results('.', execution_dirs)
    sys.exit(0)

# Lista para almacenar las líneas de salida
output_lines = []
rates4D = [[0] * 6 for _ in range(4)]

labels = {
    "FC": 0,
    "EC": 1,
    "FF": 2,
    "PQ": 3
}

# Recorrer las ejecuciones seleccionadas
for execution_dir in execution_dirs:

    if os.path.isdir(execution_dir):
        experiment = os.path.basename(os.path.dirname(execution_dir))
        execution = os.path.basename(execution_dir)

        result_path = os.path.join(execution_dir, "result.txt")
        rateresults_path = os.path.join(execution_dir, "rateresults.txt")
        rateresults4D_path = os.path.join(execution_dir, "rateresults4D.txt")

        if not os.path.exists(rateresults_path):
           continue
        total_questions, embedding_tokens, completion_tokens, seconds = read_resources(execution_dir)
        rates = [0] * 6  # Para los valores de 0 a 5

        # Leer el archivo rateresults.txt
        with open(rateresults_path, 'r') as file:
            for line in file:
                if line[0].isdigit():
                    parts = line.split(':')
                    if len(parts) == 2:
                        rate = int(parts[0].strip())
                        count = int(parts[1].strip())
                        if 0 <= rate <= 5:
                            rates[rate] = count
        
        if os.path.isfile(rateresults4D_path):
            with open(rateresults4D_path, 'r') as file:
                for line in file:
                    line = line.strip()

                    if ':' not in line:
                        continue

                    label, values = line.split(':', 1)

                    if label in labels:
                        numbers = [int(x) for x in values.split(',')]

                        if len(numbers) == 6:
                            rates4D[labels[label]] = numbers
        else:
            for i in range(4):
                rates4D[i] = [0] * 6


        # Crear la línea de salida
        output_line = f"{experiment}\t{execution}\t{total_questions}\t{embedding_tokens}\t{completion_tokens}\t{seconds}"
        output_line += '\t' + '\t'.join(map(str, rates))
        for row in rates4D:
            output_line += '\t' + '\t'.join(map(str, row))

        # Añadir la línea a la lista de salida
        output_lines.append(output_line)

# Imprimir o guardar el resultado final
for line in output_lines:
    print(line)
