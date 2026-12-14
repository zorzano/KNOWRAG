#!/usr/bin/env python3
"""Offline LaTeX generation with PyYAML and optional Matplotlib output."""
import argparse
import ast
import configparser
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys
import tempfile
import os

import yaml


class DataError(ValueError):
    pass


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, (str, int, float, bool, type(None))):
            raise DataError('Clave YAML no escalar')
        if key in result:
            raise DataError(f'Clave YAML duplicada: {key}')
        result[key] = loader.construct_object(value_node)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
D = Decimal
RESOURCES = {'tokens_up', 'tokens_down', 'embedding_tokens', 'completion_tokens', 'seconds'}
COMMON = {'questions', 'embedding_tokens', 'completion_tokens', 'seconds', 'total_tokens',
          'seconds_per_question', 'tokens_per_question'}
SCHEMAS = {'literal': COMMON | {'recall', 'precision', 'errors', 'tokens_up', 'tokens_down'},
           'textual': COMMON | {'score'}}
HEADERS = ['Experimento', 'Ejecución', 'Preguntas', 'Recall', 'Precision', 'Errores',
           'Tokens de subida', 'Tokens de bajada', 'Tokens empleados en embeddings', 'Tiempo total (s)']
FIELDS = ['questions', 'recall', 'precision', 'errors', 'tokens_up', 'tokens_down',
          'embedding_tokens', 'seconds']
STATISTICAL_REPORTS = {'friedman_max': 'friedman.txt', 'wilcoxon_value': 'wilcoxon.csv'}
METRICS = [('precision', 3), ('recall', 3),
           ('seconds_per_question', 2), ('tokens_per_question', 2)]


def number(raw, field):
    raw = raw.strip()
    if raw in ('', 'NA') and field in RESOURCES:
        return None
    try:
        value = D(raw.replace(',', '.'))
    except InvalidOperation:
        raise DataError(f'{field}: número inválido {raw!r}') from None
    if not value.is_finite() or value < 0:
        raise DataError(f'{field}: valor no finito o negativo')
    if field in {'recall', 'precision'} and value > 1:
        raise DataError(f'{field}: tasa fuera de [0, 1]')
    if field not in {'recall', 'precision', 'seconds'} and value != value.to_integral_value():
        raise DataError(f'{field}: se requiere un recuento entero')
    if field == 'questions' and value == 0:
        raise DataError('questions: cero preguntas')
    return value


def add(a, b):
    return None if a is None or b is None else a + b


def read_source(path, source):
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.reader(stream, delimiter='\t')
        if source == 'literal':
            header = next(rows, [])
            if len(header) != len(set(header)) or set(header) != set(HEADERS):
                raise DataError(f'{path}: cabeceras literales inválidas')
        for line, row in enumerate(rows, 2 if source == 'literal' else 1):
            try:
                if len(row) != (10 if source == 'literal' else 36):
                    raise DataError(f'ancho de fila inválido: {len(row)}')
                if source == 'literal':
                    item = dict(zip(header, row))
                    code, execution = item['Experimento'], item['Ejecución']
                    values = {field: number(item[h], field) for h, field in zip(HEADERS[2:], FIELDS)}
                    values['completion_tokens'] = add(values['tokens_up'], values['tokens_down'])
                    if values['errors'] > values['questions']:
                        raise DataError('errors supera questions')
                else:
                    code, execution = row[:2]
                    values = {field: number(raw, field) for field, raw in zip(
                        ['questions', 'embedding_tokens', 'completion_tokens', 'seconds'], row[2:6])}
                    histogram = [number(raw, 'histogram') for raw in row[6:12]]
                    for raw in row[12:]:
                        number(raw, 'histogram4D')
                    if sum(histogram) != values['questions']:
                        raise DataError('la suma del histograma global no coincide con questions')
                    values['score'] = sum(D(i) * count for i, count in enumerate(histogram)) / values['questions']
                if not re.fullmatch(r'[A-Za-z]+[0-9]+', code):
                    raise DataError(f'experimento inválido: {code!r}')
                if not re.fullmatch(r'execution_[0-9]{10}', execution):
                    raise DataError(f'identificador de ejecución inválido: {execution!r}')
                datetime.strptime(execution[10:], '%y%m%d%H%M')
                key = (code, execution)
                if key in result:
                    raise DataError(f'fila duplicada: {code}/{execution}')
                values['total_tokens'] = add(values['completion_tokens'], values['embedding_tokens'])
                for metric, total in [('seconds_per_question', 'seconds'), ('tokens_per_question', 'completion_tokens')]:
                    values[metric] = None if values[total] is None else values[total] / values['questions']
                result[key] = values
            except (ValueError, InvalidOperation) as exc:
                raise DataError(f'{path}:{line}: {exc}') from None
    return result


class Expression:
    def __init__(self, text):
        if not isinstance(text, str) or len(text) > 1000:
            raise DataError('value debe ser una expresión de texto de hasta 1000 caracteres')
        self.text = text
        try:
            self.tree = ast.parse(text, mode='eval').body
        except (SyntaxError, RecursionError):
            raise DataError(f'expresión inválida: {text!r}') from None
        self.names = set()
        self.validate(self.tree)

    def validate(self, node):
        if isinstance(node, ast.Name) and node.id in set.union(*SCHEMAS.values()):
            self.names.add(node.id)
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float):
            token = ast.get_source_segment(self.text, node)
            if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', token):
                raise DataError('Solo se admiten constantes decimales sin exponentes')
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            self.validate(node.left)
            self.validate(node.right)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            self.validate(node.operand)
        else:
            raise DataError(f'expresión no permitida: {self.text!r}')

    def evaluate(self, values, context):
        def walk(node):
            if isinstance(node, ast.Name):
                value = values.get(node.id)
                if value is None:
                    raise DataError(f'{context}: dato requerido ausente: columna {node.id}')
                return value
            if isinstance(node, ast.Constant):
                return D(ast.get_source_segment(self.text, node))
            if isinstance(node, ast.UnaryOp):
                value = walk(node.operand)
                return -value if isinstance(node.op, ast.USub) else value
            a, b = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Div):
                if b == 0:
                    raise DataError(f'{context}: división por cero en {ast.get_source_segment(self.text, node.right)}')
                return a / b
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            return a * b
        return walk(self.tree)


def report_number(raw):
    try:
        value = D(raw)
    except (InvalidOperation, TypeError):
        raise DataError('valor vacío o no numérico') from None
    if not value.is_finite():
        raise DataError('valor no finito')
    return value


def human_judge_values(path, config):
    import numpy as np
    from scipy.stats import pearsonr

    try:
        runs = config['judge_runs']
        if type(runs) is not int or runs < 1:
            raise DataError('judge_runs debe ser un entero positivo')
        low, high = map(report_number, config['score_range'])
        if high <= low:
            raise DataError('score_range debe tener amplitud positiva')
        humans = config['human_columns']
        if not isinstance(humans, list) or len(humans) < 2:
            raise DataError('human_columns debe seleccionar al menos dos evaluadores')
        selected = [config['case_id'], config['judge_column'], *humans]
        if any(not isinstance(name, str) or not name.strip() for name in selected):
            raise DataError('nombres de columnas vacíos o inválidos')
        if len(set(selected)) != len(selected):
            raise DataError('columnas seleccionadas repetidas')

        seen = set()
        ratings = []
        with path.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream, delimiter='\t', strict=True)
            headers = reader.fieldnames or []
            if len(set(headers)) != len(headers):
                raise DataError('cabeceras duplicadas')
            missing = set(selected) - set(headers)
            if missing:
                raise DataError(f'columnas ausentes: {", ".join(sorted(missing))}')
            for index, row in enumerate(reader, 1):
                case = (row[selected[0]] or '').strip()
                if not case or case in seen:
                    raise DataError(f'caso {index}: identificador vacío o duplicado')
                seen.add(case)
                scores = []
                for column in selected[1:]:
                    try:
                        score = report_number(row[column])
                        if not low <= score <= high:
                            raise DataError('nota fuera de score_range')
                        if column in humans and score != score.to_integral_value():
                            raise DataError('la nota humana debe ser entera')
                        scores.append(float(score))
                    except DataError as exc:
                        raise DataError(f'caso {index}, columna {column}: {exc}') from None
                ratings.append(scores)
        if len(ratings) < 4:
            raise DataError('se requieren al menos cuatro casos para el IC de Fisher')

        data = np.asarray(ratings)
        if not np.isfinite(data).all():
            raise DataError('notas no representables como números finitos')
        judge, panel = data[:, 0], data[:, 1:]
        n, k = panel.shape
        case_means = panel.mean(axis=1)
        if np.ptp(judge) == 0 or np.ptp(case_means) == 0:
            raise DataError('Pearson requiere dos series no constantes')
        pearson = pearsonr(judge, case_means, alternative='two-sided')
        interval = pearson.confidence_interval(confidence_level=0.95)

        rater_means = panel.mean(axis=0)
        overall = panel.mean()
        residuals = panel - case_means[:, None] - rater_means + overall
        ms_r = k * np.sum((case_means - overall)**2) / (n - 1)
        ms_c = n * np.sum((rater_means - overall)**2) / (k - 1)
        ms_e = np.sum(residuals**2) / ((n - 1) * (k - 1))
        adjustment = (ms_c - ms_e) / n
        single = ms_r + (k - 1) * ms_e + k * adjustment
        mean = ms_r + adjustment
        if not all(np.isfinite(d) and d > 0 for d in (single, mean)):
            raise DataError('denominadores de ICC inválidos')

        return {key: report_number(str(value)) for key, value in {
            'case_count': n, 'rater_count': k, 'judge_runs': runs,
            'icc_single': (ms_r - ms_e) / single, 'icc_mean': (ms_r - ms_e) / mean,
            'pearson_r': pearson.statistic, 'pearson_p': pearson.pvalue,
            'pearson_ci_low': interval.low, 'pearson_ci_high': interval.high,
            'nmae': np.mean(np.abs(judge - case_means)) / float(high - low),
        }.items()}
    except (OSError, ValueError, KeyError, TypeError, csv.Error, ArithmeticError) as exc:
        raise DataError(f'{path}: {exc}') from None


def human_judge_macros(config, values, taken):
    lines = []
    for name, macro in config.items():
        try:
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z]+', name):
                raise DataError('nombre de macro: usar solo letras ASCII')
            if name in taken:
                raise DataError('nombre de macro duplicado')
            value = values[macro['field']]
            if set(macro) == {'field', 'decimals'}:
                digits = macro['decimals']
                if type(digits) is not int or digits < 0:
                    raise DataError('decimals debe ser un entero no negativo')
                rendered = fixed(value, digits)
            elif set(macro) == {'field', 'format', 'sigdigits'} and macro['format'] == 'scientific':
                rendered = significant(value, macro['sigdigits'], 'scientific')
            else:
                raise DataError('indicar decimals o format: scientific con sigdigits')
            lines.append(rf'\newcommand{{\{name}}}{{{rendered}}}' + '\n')
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise DataError(f'macro {name}: {exc}') from None
    return ''.join(lines)


def statistical_value(kind, macro, directory, cache):
    filename = STATISTICAL_REPORTS[kind]
    path = directory / filename if directory is not None else Path(filename)
    try:
        if directory is None:
            raise DataError('falta el directorio de salida de tables')
        if kind == 'friedman_max':
            if macro.get('field', 'p') != 'p':
                raise DataError('friedman_max requiere field: p')
            if kind not in cache:
                with path.open(encoding='utf-8-sig') as stream:
                    results = [dict(token.split('=', 1) for token in line.split() if '=' in token)
                               for line in stream if line.startswith('referencia=')]
                values = [report_number(row.get('p')) for row in results if row.get('status') == 'ok']
                if not values:
                    raise DataError('no hay resultados con status=ok')
                cache[kind] = max(values)
            return cache[kind]

        if kind not in cache:
            with path.open(encoding='utf-8-sig', newline='') as stream:
                reader = csv.DictReader(stream)
                cache[kind] = (reader.fieldnames or [], list(reader))
        columns, rows = cache[kind]
        match, field = macro['match'], macro['field']
        if not isinstance(match, dict) or not match:
            raise DataError('match debe ser un mapa no vacío')
        unknown = (set(match) | {field}) - set(columns)
        if unknown:
            raise DataError(f'columnas desconocidas: {unknown}')
        matches = [row for row in rows if all(row[key] == str(value) for key, value in match.items())]
        if len(matches) != 1:
            raise DataError(f'se esperaba una coincidencia única; encontradas: {len(matches)}')
        return report_number(matches[0][field])
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        raise DataError(f'{path}: {exc}') from None


class Generator:
    def __init__(self, data):
        self.data = data
        self.used = {}

    def runs(self, source, code, five=False):
        if source not in SCHEMAS:
            raise DataError(f'fuente inválida: {source}')
        rows = sorted((execution, values) for (experiment, execution), values in self.data[source].items()
                      if experiment == code)
        if not rows:
            raise DataError(f'{source}/{code}: falta el experimento; ejecutar o consolidar sus resultados')
        if five and len(rows) < 5:
            raise DataError(f'{source}/{code}: faltan {5-len(rows)} ejecuciones (hay {len(rows)}); completar y consolidar')
        rows = rows[-5:]
        self.used[source, code] = [execution for execution, _ in rows]
        return rows

    def mean(self, source, code, expression, five=False):
        rows = self.runs(source, code, five)
        values = [expression.evaluate(v, f'{source}/{code}/{run}') for run, v in rows]
        return sum(values) / len(values), values

    def table_statistics(self, source, code, metric):
        mean, values = self.mean(source, code, Expression(metric), five=True)
        sd = (sum((value - mean)**2 for value in values) / (len(values) - 1)).sqrt()
        return mean, sd

    def figure_rows(self, tables, source, metric):
        by_label = {table['label']: table['rows'] for table in tables}
        kiti, irn = (by_label[label] for label in ('tableKITIResults', 'tableIRNResults'))
        if source == 'textual':
            kiti, irn = kiti[:-2], irn[:-2]
        labels = [row['label'] for row in kiti]
        factorial_labels = labels if source == 'textual' else labels[:-2]
        if labels != [row['label'] for row in irn] or len(set(labels)) != len(labels) or any(
            not re.fullmatch(r'\$\(\d+,\d+,\d+,\d+\)\$', label) for label in factorial_labels
        ):
            raise DataError(f'figura de {metric}: configuraciones incompatibles entre KITI e IRN')
        for rows in (kiti, irn):
            for row in rows:
                if not row.get(source) or (source == 'textual' and metric in row.get('omit', [])):
                    raise DataError(f"figura de {metric}: falta {metric} de la fuente {source} para {row['label']}")
        return labels, (kiti, irn)

    def rating_data(self, tables, source, metric):
        labels, groups = self.figure_rows(tables, source, metric)
        return labels, [[self.table_statistics(source, row[source], metric) for row in rows]
                        for rows in groups]

    def open_models_data(self, dataset, tables, mapping, base, *, source, comparison=None):
        from RAGModuleAnalysis import MODELS, QUESTION_FILES

        rows = next(table['rows'] for table in tables if table['label'] == f'table{dataset}Results')
        if source == 'textual':
            rows = rows[:-2]
            baseline_methods = ()
            metric, mode = 'score', 'naturallanguage'
            question_files = {'IRN': {'questionsIRN.txt'}, 'KITI': {'questions.txt'}}[dataset]
        else:
            baseline_methods = ('kaping', 'structgpt')
            metric, mode = 'recall', 'literal'
            question_files = QUESTION_FILES[dataset]
        labels = [row['label'] for row in rows]
        models = ('70B', '8B', 'QWEN')
        factorial = mapping['experiments'][dataset]
        factorial_count = len(rows) - len(baseline_methods)
        methods = ('knowrag',) * factorial_count + baseline_methods
        baselines = comparison['baselines'][dataset] if baseline_methods else {}
        root = base / mapping['runs_root']
        if any(not re.fullmatch(r'\$\(\d+,\d+,\d+,\d+\)\$', label) for label in labels[:factorial_count]):
            raise DataError(f'{dataset}: se requieren tuplas factoriales (k,m,n,i_max)')
        if baseline_methods and labels[-2:] != ['KAPING*', 'StructGPT']:
            raise DataError(f'{dataset}: se esperan KAPING* y StructGPT al final de la tabla')
        series, provenance = [], []
        revisions = [set() for _ in rows]
        for model in models:
            codes = factorial[model] + [baselines[method][model] for method in baseline_methods]
            if len(codes) != len(rows) or len(set(codes)) != len(rows):
                raise DataError(f'{dataset}/{model}: se requiere un experimento distinto por fila')
            if model == '70B' and codes != [row.get(source) for row in rows]:
                raise DataError(f'{dataset}/{model}: los experimentos de la fuente {source} difieren de la tabla')
            values = []
            for index, (label, code) in enumerate(zip(labels, codes)):
                try:
                    statistics = self.table_statistics(source, code, metric)
                    method = methods[index]
                    expected = tuple(map(int, re.findall(r'\d+', label))) if method == 'knowrag' else None
                    sources = []
                    for run in self.used[source, code]:
                        if metric == 'recall' and not 0 <= self.data[source][code, run][metric] <= 1:
                            raise DataError(f'{run}: Recall fuera de [0,1]')
                        try:
                            question_file = comparison_run_config(
                                root / code / run / 'config.txt', MODELS[model],
                                question_files, method, expected, mode=mode)
                        except (OSError, ValueError, KeyError, configparser.Error) as exc:
                            raise DataError(f'{run}: {exc}') from None
                        revisions[index].add(question_file)
                        sources.append(f'{run} ({question_file})')
                    provenance.append(f'{dataset}/{model}/{label}/{code}: ' + ', '.join(sources))
                    values.append(statistics)
                except (ValueError, KeyError) as exc:
                    raise DataError(f'{dataset}/{model}/{label}/{code}: {exc}') from None
            series.append(values)
        for label, files in zip(labels, revisions):
            if len(files) > 1:
                note = f'{dataset}/{label}: distintas entradas de preguntas: {", ".join(sorted(files))}'
                print(note, file=sys.stderr)
                provenance.append(note)
        return labels, series, '\n'.join(provenance)

    def q_vs_tokens_data(self, tables):
        labels, groups = self.figure_rows(tables, 'literal', 'Recall vs tokens')
        coordinates = [Expression('tokens_per_question'), Expression('recall')]
        return [label.strip('$') for label in labels], [
            [tuple(self.mean('literal', row['literal'], expr, five=True)[0] for expr in coordinates)
             for row in rows]
            for rows in groups
        ]

    def operand(self, code, expression, source):
        if not isinstance(code, str):
            raise DataError('el selector de experimento debe ser un código')
        if source is None:
            candidates = [s for s in SCHEMAS if expression.names <= SCHEMAS[s]
                          and any(c == code for c, _ in self.data[s])]
            if not any(c == code for rows in self.data.values() for c, _ in rows):
                raise DataError(f'{code}: falta el experimento; ejecutar o consolidar sus resultados')
            if len(candidates) != 1:
                raise DataError(f'{code}: fuente ambigua o experimento/columnas no disponibles; indicar source')
            source = candidates[0]
        if source not in SCHEMAS or not expression.names <= SCHEMAS[source]:
            raise DataError(f'{code}: columnas no disponibles en fuente {source}')
        return self.mean(source, code, expression)[0]

    def macros(self, config, reports_dir=None, *, analysis=None):
        lines = []
        reports = {}
        for name, macro in config.items():
            try:
                if not re.fullmatch(r'[A-Za-z]+', name):
                    raise DataError('nombre de macro: usar solo letras ASCII')
                kind = macro['type']
                if kind == 'module_metric':
                    rendered = module_percentage(macro, analysis)
                    lines.append('\\newcommand{\\' + name + '}{' + rendered + '}')
                    continue
                if kind in STATISTICAL_REPORTS:
                    value = statistical_value(kind, macro, reports_dir, reports)
                else:
                    expression = Expression(macro['value'])
                    operand = lambda code: self.operand(code, expression, macro.get('source'))
                    if kind in ('max', 'min', 'avg'):
                        values = [operand(code) for code in expand(macro['experiments'])]
                        value = {'max': max, 'min': min, 'avg': lambda xs: sum(xs)/len(xs)}[kind](values)
                    elif kind in ('ratio', 'absolute_change', 'relative_change', 'subtraction'):
                        keys = {'ratio': ('numerator', 'denominator'),
                                'absolute_change': ('comparison', 'baseline'),
                                'relative_change': ('comparison', 'baseline'),
                                'subtraction': ('minuend', 'subtrahend')}[kind]
                        a, b = (operand(macro[key]) for key in keys)
                        if kind in ('ratio', 'relative_change') and b == 0:
                            raise DataError(f'{macro[keys[1]]}: denominador cero ({keys[1]})')
                        value = a/b if kind == 'ratio' else (a-b)/b if kind == 'relative_change' else a-b
                    else:
                        raise DataError(f'type desconocido: {kind}')
                rendered = significant(value, macro.get('sigdigits'), macro.get('format', 'raw'),
                                       kind in ('absolute_change', 'relative_change', 'subtraction'))
                lines.append('\\newcommand{\\' + name + '}{' + rendered + '}')
            except (KeyError, TypeError, ValueError) as exc:
                raise DataError(f'macro {name}: {exc}') from None
        return '\n'.join(lines) + '\n'

    def tables(self, tables):
        if sorted(t['label'] for t in tables) != ['tableIRNResults', 'tableKITIResults']:
            raise DataError('tables debe contener tableKITIResults y tableIRNResults una sola vez')
        blocks = []
        for table in sorted(tables, key=lambda table: table['label'], reverse=True):
            rows = []
            if len(table['rows']) != 17:
                raise DataError(f"{table['label']}: se requieren 15 filas del factorial y 2 referencias")
            references = table['rows'][-2:]
            if [row['label'] for row in references] != ['KAPING*', 'StructGPT'] or any(
                not row.get('literal') or row.get('textual') for row in references
            ):
                raise DataError(f"{table['label']}: las últimas filas deben ser KAPING* y StructGPT, con fuente literal")
            for row in table['rows']:
                code = row.get('literal')
                if not code:
                    raise DataError(f"{table['label']}: falta la referencia literal para {row['label']}")
                omitted = row.get('omit', [])
                if not isinstance(omitted, list) or set(omitted) - {m for m, _ in METRICS}:
                    raise DataError('omit contiene métricas inválidas')
                cells = []
                for metric, digits in METRICS:
                    if metric in omitted:
                        cells.append(None)
                        continue
                    mean, sd = self.table_statistics('literal', code, metric)
                    cells.append((fixed(mean, digits), fixed(sd, digits)))
                rows.append((row['label'], cells))
            command = {'tableKITIResults': 'tablaKITI', 'tableIRNResults': 'tablaIRN'}[table['label']]
            blocks.append(self.render_table(command, ('Precision', 'Recall', 'Time (s)', 'Tokens'),
                                            METRICS, rows))
        blocks.append(self.textual_comparison_table(tables))
        return '\n'.join(blocks)

    def textual_comparison_table(self, tables):
        irn, kiti = sorted(tables, key=lambda table: table['label'])
        irn_rows = irn['rows'][:-2]
        kiti_rows = {row['label']: row for row in kiti['rows'][:-2]}
        irn_labels = {row['label'] for row in irn_rows}
        command = 'tableIRNKITITextualResults'
        if len(irn_labels) != len(irn_rows) or irn_labels != kiti_rows.keys():
            raise DataError(f'{command}: configuraciones incompatibles entre IRN y KITI')

        metrics = (('score', 2), ('tokens_per_question', 2))
        rows = []
        for irn_row in irn_rows:
            label = irn_row['label']
            cells = []
            for dataset, row in (('IRN', irn_row), ('KITI', kiti_rows[label])):
                for metric, digits in metrics:
                    if not row.get('textual') or metric in row.get('omit', []):
                        raise DataError(f'{command}: falta {metric} de la fuente textual para {dataset} {label}')
                    mean, sd = self.table_statistics('textual', row['textual'], metric)
                    cells.append((fixed(mean, digits), fixed(sd, digits)))
            rows.append((label, cells))
        return self.render_table(command, ('Score IRN', 'Tokens IRN', 'Score KITI', 'Tokens KITI'),
                                 metrics * 2, rows)

    @staticmethod
    def render_table(command, headers, metrics, rows):
        best = []
        for i, (metric, _) in enumerate(metrics):
            values = [D(cells[i][0]) for _, cells in rows if cells[i] is not None]
            best.append((min if metric.endswith('_per_question') else max)(values) if values else None)
        lines = ['\\newcommand{\\' + command + '}{%', r'{\small',
                 r'\setlength{\tabcolsep}{2pt}',
                 r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}l' + 'c' * len(metrics) + '@{}}', r'\hline',
                 r'\shortstack[l]{Configuration\\$(k,m,n,i_{\max})$}'
                 ' & ' + ' & '.join(headers) + r' \\', r'\hline']
        for label, cells in rows:
            rendered = []
            for i, cell in enumerate(cells):
                text = '--' if cell is None else cell[0] + r' $\pm$ ' + cell[1]
                if cell is not None and D(cell[0]) == best[i]:
                    text = r'\textbf{' + text + '}'
                rendered.append(text)
            lines.append(label + ' & ' + ' & '.join(rendered) + r' \\')
        lines.extend([r'\hline', r'\end{tabular*}\par', '}', '}', ''])
        return '\n'.join(lines)

    def provenance(self):
        return '% Generated by RAGGenerateLatexData.py; do not edit.\n' + ''.join(
            f'% {source}/{code}: {", ".join(runs)}\n' for (source, code), runs in sorted(self.used.items()))


def comparison_run_config(path, model, question_files, method, expected, *, mode='literal'):
    config = configparser.ConfigParser(interpolation=None)
    with path.open(encoding='utf-8-sig') as stream:
        config.read_file(stream)
    params = config['CONFIG']
    question_file = Path(params['QuestionsFile']).name
    if (question_file not in question_files or params['LLMModel'].strip().lower() != model
            or params.get('DModuleAnswer', '').lower() != mode
            or params.get('method', 'knowrag').lower() != method):
        raise DataError(f'dataset, modelo, modo {mode} o método incompatible')
    if expected is not None:
        effective = (0, 0, 0, 0)
        if params.get('KG') == 'Yes':
            n = params.getint('extractLoopTerms', 0)
            cap = max(0, params.getint('nLoopsExtra', 0) - 1)
            effective = (params.getint('extractTerms'), params.getint('nHitsKG'),
                         n if cap else 0, cap if n else 0)
        if effective != expected:
            raise DataError(f'configuración {effective} incompatible con {expected}')
    return question_file


def expand(items):
    if not isinstance(items, list) or not items:
        raise DataError('experiments requiere una lista no vacía')
    codes = []
    for item in items:
        if not isinstance(item, str):
            raise DataError('experiments: código inválido')
        match = re.fullmatch(r'([A-Za-z]+)([0-9]+)(?:-([A-Za-z]+)([0-9]+))?', item)
        if not match:
            raise DataError(f'selección inválida: {item}')
        prefix, first, other, last = match.groups()
        if other is None:
            codes.append(item)
        else:
            if prefix != other or len(first) != len(last) or int(first) > int(last):
                raise DataError(f'rango inválido: {item}')
            if int(last)-int(first) > 10000:
                raise DataError(f'rango demasiado grande: {item}')
            codes.extend(f'{prefix}{i:0{len(first)}d}' for i in range(int(first), int(last)+1))
    return list(dict.fromkeys(codes))


def fixed(value, digits):
    return format(value.quantize(D(1).scaleb(-digits), rounding=ROUND_HALF_UP), f'.{digits}f')


def module_percentage(macro, analysis):
    from RAGModuleAnalysis import BINS, C_LABELS, D_LABELS, GOLD_STATUS, GROUPS, ratio

    if analysis is None:
        raise DataError('se requiere module_analysis')
    component = macro['component']
    selectors = {'A': {'k', 'm'}, 'C': set(), 'D': {'gold_status'}}
    if component not in selectors:
        raise DataError(f'component inválido: {component}')
    fields = {'type', 'component', 'dataset', 'model', 'metric', 'format', 'decimals'}
    unexpected = macro.keys() - fields - selectors[component]
    if unexpected:
        raise DataError(f'campos no admitidos en {component}: {", ".join(sorted(unexpected))}')
    group = macro['dataset'], macro['model']
    if group not in GROUPS:
        raise DataError(f'dataset/model inválido: {group}')
    digits = macro['decimals']
    if type(digits) is not int or digits < 0:
        raise DataError('decimals debe ser un entero no negativo')
    if macro['format'] != 'percentage':
        raise DataError('format debe ser percentage')

    a, c, d = analysis
    metric = macro['metric']
    if component == 'A':
        pair = macro['k'], macro['m']
        if any(type(n) is not int for n in pair) or pair not in a:
            raise DataError(f'k/m inválido: {pair}')
        if metric != 'evidence_recall':
            raise DataError(f'metric inválida para A: {metric}')
        value, _ = a[pair][GROUPS.index(group)]
        if value is None:
            raise DataError(f'denominador cero para dataset/model {group} y k/m {pair}')
    else:
        if component == 'C':
            if metric not in ('correct_termination', 'incorrect_termination', 'incorrect_continuation'):
                raise DataError(f'metric inválida para C: {metric}')
            column = C_LABELS.index(metric.replace('_', ' ').title())
            total, denominator = map(sum, zip(*(c[group, label][column] for label in BINS)))
        else:
            status = macro['gold_status']
            if status not in GOLD_STATUS:
                raise DataError(f'gold_status inválido: {status}')
            frequency, outcomes = d[group, status]
            if metric == 'state_frequency':
                total, denominator = frequency
            elif metric in ('correct_answer', 'abstention'):
                column = D_LABELS.index(metric.replace('_', ' ').title())
                total, denominator = outcomes[column]
            else:
                raise DataError(f'metric inválida para D: {metric}')
        if denominator == 0:
            raise DataError(f'denominador cero para {group}, {metric}')
        value = Fraction(total, denominator)
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, digits + 3)
        return fixed(ratio(100 * value), digits) + r'\%'


def significant(value, digits, style, signed=False):
    if type(digits) is not int or digits < 1:
        raise DataError('sigdigits debe ser un entero positivo')
    if style not in ('raw', 'percentage', 'percentage_points', 'scientific'):
        raise DataError(f'format inválido: {style}')
    suffix = {'raw': '', 'percentage': r'\%', 'percentage_points': r'\,\mathrm{p.p.}',
              'scientific': ''}[style]
    if style in ('percentage', 'percentage_points'):
        value *= 100
    if value == 0:
        return '0' + suffix.replace(r'\,\mathrm{p.p.}', r'\,\ensuremath{\mathrm{p.p.}}')
    exponent = value.copy_abs().adjusted()-digits+1
    with localcontext() as context:
        context.prec = max(context.prec, digits + 2)
        value = value.quantize(D(1).scaleb(exponent), rounding=ROUND_HALF_UP)
    if style == 'scientific':
        mantissa, exponent = format(value, f'.{digits-1}E').split('E')
        sign = '+' if signed and value > 0 else ''
        return rf'{sign}{mantissa}\times 10^{{{int(exponent)}}}'
    # Rounding may increase the number of integer digits (e.g. 9.99 -> 10).
    places = max(0, digits-1-value.copy_abs().adjusted())
    text = format(value, f'.{places}f')
    if signed and value > 0:
        text = '+' + text
    if style == 'percentage_points':
        suffix = r'\,\ensuremath{\mathrm{p.p.}}'
    return text + suffix


def matplotlib_figure(figsize, dpi=100):
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise DataError(f'La salida de figuras requiere Matplotlib: {exc}') from exc

    figure = Figure(figsize=figsize, dpi=dpi, facecolor='white', layout='constrained')
    FigureCanvasAgg(figure)
    return figure


def render_rating_figure(labels, series, ymax, ylabel, *, ymin=0, provenance=None):
    comparison = provenance is not None
    figure = matplotlib_figure((8.4, 4.0 if comparison else 3.5))
    axes = figure.subplots()
    positions = range(len(labels))
    width = 0.25 if comparison else 0.38
    styles = (
        [('Llama 3.1 70B', '#4477AA', '//'), ('Llama 3.1 8B', '#777777', ''),
         ('Qwen3-32B', '#BBBBBB', '..')]
        if comparison else [('KITI', '#4477AA', '//'), ('IRN', '#777777', '')]
    )
    for index, ((name, color, hatch), values) in enumerate(zip(styles, series)):
        offset = (index - (len(styles) - 1) / 2) * width
        means, deviations = zip(*values)
        axes.bar([x + offset for x in positions], list(map(float, means)),
                 width=width, yerr=list(map(float, deviations)), label=name,
                 color=color, hatch=hatch, edgecolor='#333333', linewidth=0.6,
                 error_kw={'ecolor': 'black', 'elinewidth': 0.7, 'capsize': 2, 'capthick': 0.7})
    axes.set(ylim=(ymin, ymax), ylabel=ylabel,
             xlabel=r'Configuration $(k, m, n, i_{\max})$')
    if ymin == 1 and ymax == 5:
        axes.set_yticks(range(1, 6))
    axes.set_xticks(positions, labels, rotation=45, ha='right')
    axes.set_axisbelow(True)
    axes.grid(axis='y', color='#dddddd', linewidth=0.7)
    axes.spines[['top', 'right']].set_visible(False)
    if comparison:
        figure.legend(loc='outside lower center', ncol=3, frameon=False)
    else:
        axes.legend(loc='upper left', ncol=2, frameon=False)
    with BytesIO() as stream:
        metadata = {'Description': provenance} if comparison else None
        figure.savefig(stream, format='png', dpi=300, metadata=metadata)
        return stream.getvalue()


def place_point_labels(axes, markers, legend):
    from matplotlib.path import Path as PlotPath
    from matplotlib.transforms import Bbox

    # At 72 dpi display units are points, as are the annotation offsets.
    renderer = axes.figure.canvas.get_renderer()
    bounds = axes.bbox.padded(-3)
    positions = [axes.transData.transform(point) for _, point, _ in markers]
    obstacles = [legend.get_window_extent(renderer).padded(4)]
    obstacles.extend(Bbox.from_bounds(x - 5, y - 5, 10, 10) for x, y in positions)
    guides = []

    for (label, point, color), (x, y) in zip(markers, positions):
        annotation = axes.annotate(label, point, xytext=(0, 0), textcoords='offset points',
                                   ha='center', va='center', fontsize=9, color=color, zorder=5)
        box = annotation.get_window_extent(renderer).padded(2)
        width, height = box.width, box.height
        # Search nearby positions first, with a preference for above and right.
        offsets = [(dx, dy) for dx in range(-144, 145, 8) for dy in range(-112, 113, 7)]
        offsets.sort(key=lambda p: max(abs(p[0]) - width / 2, 0)**2
                     + max(abs(p[1]) - height / 2, 0)**2
                     + 0.25 * ((p[0] - 8)**2 + (p[1] - 8)**2))
        best = None
        for dx, dy in offsets:
            candidate = box.translated(dx, dy)
            if (not bounds.contains(*candidate.min) or not bounds.contains(*candidate.max)
                    or any(candidate.overlaps(other) for other in obstacles)
                    or any(guide.intersects_bbox(candidate) for guide in guides)):
                continue
            edge_x = min(candidate.x1, max(candidate.x0, x))
            edge_y = min(candidate.y1, max(candidate.y0, y))
            guide = PlotPath([(x, y), (edge_x, edge_y)])
            crossings = sum(guide.intersects_path(other, filled=False) for other in guides
                            if tuple(other.vertices[0]) != (x, y))
            crossings += sum(guide.intersects_bbox(other) for other in obstacles
                             if not other.contains(x, y))
            if best is None or crossings < best[0]:
                best = crossings, dx, dy, candidate, guide
            if not crossings:
                break
        if best is None:
            raise DataError(f'FigQvsTokens: no hay espacio para la etiqueta {label}')
        _, dx, dy, candidate, guide = best
        annotation.set_position((dx, dy))
        obstacles.append(candidate)
        edge_x, edge_y = guide.vertices[1]
        if max(abs(edge_x - x), abs(edge_y - y)) > 4:
            guides.append(guide)
            axes.annotate('', point, xytext=(edge_x - x, edge_y - y),
                          textcoords='offset points',
                          arrowprops={'arrowstyle': '-', 'color': color, 'alpha': 0.55,
                                      'lw': 0.55, 'shrinkA': 0, 'shrinkB': 3},
                          zorder=2.5)


def render_q_vs_tokens_figure(labels, series):
    figure = matplotlib_figure((10, 6), dpi=72)
    axes = figure.subplots()
    markers = []
    for name, color, marker, text_color, values in zip(
        ('KITI', 'IRN'), ('#4477AA', '#777777'), ('o', 'D'), ('#315D87', '#414141'), series
    ):
        points = [tuple(map(float, pair)) for pair in values]
        axes.scatter(*zip(*points), label=name, marker=marker, color=color,
                     edgecolor='#333333', linewidth=0.6, s=37, zorder=3)
        markers.extend((label, point, text_color) for label, point in zip(labels, points))
    xmax = max(point[0] for _, point, _ in markers)
    axes.set(xlim=(0, max(1, xmax * 1.10)), ylim=(0, 1),
             xlabel='Mean input + output tokens per question', ylabel='Mean Recall')
    axes.set_axisbelow(True)
    axes.grid(color='#dddddd', linewidth=0.7)
    axes.spines[['top', 'right']].set_visible(False)
    legend = axes.legend(loc='upper right', frameon=False, ncol=2)
    figure.canvas.draw()
    figure.set_layout_engine('none')
    place_point_labels(axes, markers, legend)
    with BytesIO() as stream:
        figure.savefig(stream, format='png', dpi=300)
        return stream.getvalue()


GRAPH_STATS_BEGIN = '% BEGIN graph_stats\n'
GRAPH_STATS_END = '% END graph_stats\n'


def graph_stats_macros(paths, existing):
    taken = set(re.findall(r'\\newcommand\{\\([A-Za-z]+)\}', existing))
    lines = [GRAPH_STATS_BEGIN]
    for dataset, path in paths.items():
        try:
            stats = json.loads(path.read_text(encoding='utf-8'))
            allowed = {'KITI', 'KITIw'} if dataset == 'KITI' else {'IRN'}
            if stats['graph'] not in allowed:
                raise DataError(f'variante incompatible con {dataset}')
            if not isinstance(stats['version'], str) or not stats['version'].strip():
                raise DataError('falta la versión del grafo')
            nodes, isolated, relationships = (
                stats[field] for field in ('nodes', 'isolated_nodes', 'relationships')
            )
            if any(type(value) is not int or value < 0 for value in (nodes, isolated, relationships)):
                raise DataError('los recuentos deben ser enteros no negativos')
            if not nodes or isolated > nodes:
                raise DataError('grafo vacío o número de aislados inválido')
            values = {
                'GraphNodes': str(nodes),
                'GraphIsolatedPct': fixed(D(100) * isolated / nodes, 2) + r'\%',
                'GraphRelationships': str(relationships),
                'GraphMeanDegree': fixed(D(2) * relationships / nodes, 2),
            }
            for suffix, value in values.items():
                name = dataset + suffix
                if name in taken:
                    raise DataError(f'nombre de macro duplicado: {name}')
                lines.append(rf'\newcommand{{\{name}}}{{{value}}}' + '\n')
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise DataError(f'{path}: {exc}') from None
    return ''.join(lines) + GRAPH_STATS_END


def update_graph_stats_macros(path, paths):
    original = path.read_bytes().decode('utf-8')
    if GRAPH_STATS_BEGIN in original or GRAPH_STATS_END in original:
        before, _, block = original.partition(GRAPH_STATS_BEGIN)
        _, end, after = block.partition(GRAPH_STATS_END)
        if not end or original.count(GRAPH_STATS_BEGIN) != 1 or original.count(GRAPH_STATS_END) != 1:
            raise DataError(f'{path}: bloque graph_stats inválido')
    else:
        before, after = original, ''
        if before and not before.endswith('\n'):
            before += '\n'
    rendered = graph_stats_macros(paths, before + after)
    return write_outputs({'macros': path}, {'macros': (before + rendered + after).encode('utf-8')})


def generate(config_path, *, statistics_only=False, appendix_only=False, graph_stats_only=False,
             bootstrap_only=False):
    config_path = Path(config_path).resolve()
    config_bytes = config_path.read_bytes()
    config = yaml.load(config_bytes.decode('utf-8-sig'), Loader=UniqueLoader)
    appendix_enabled = 'appendix_tables' in config['outputs']
    if bootstrap_only and (statistics_only or appendix_only or graph_stats_only):
        raise DataError('--bootstrap-only excluye los demás modos')
    if appendix_only and (statistics_only or not appendix_enabled):
        raise DataError('--appendix-only requiere outputs.appendix_tables y excluye --statistics-only')
    base = config_path.parent
    inputs = {s: (base / config['inputs'][s]).resolve() for s in SCHEMAS}
    protected = set(inputs.values()) | {config_path}
    stats_paths = {}
    if 'graph_stats' in config:
        stats_config = config['graph_stats']
        if not isinstance(stats_config, dict) or set(stats_config) != {'IRN', 'KITI'}:
            raise DataError('graph_stats debe declarar las rutas IRN y KITI')
        stats_paths = {dataset: (base / stats_config[dataset]).resolve()
                       for dataset in ('IRN', 'KITI')}
        protected.update(stats_paths.values())
    human_config = config.get('human_judge_validation')
    if human_config is not None:
        human_path = (base / human_config['source']).resolve()
        protected.add(human_path)
    if bootstrap_only:
        import RAGBootstrapIntervals as bootstrap

        outputs = {key: (base / config['outputs'][key]).resolve()
                   for key in bootstrap.OUTPUT_KEYS}
        protected.update((base / path).resolve() for key, path in config['outputs'].items()
                         if key not in outputs)
        root = (base / config['module_analysis']['runs_root']).resolve()
        if (len(set(outputs.values())) != len(outputs)
                or set(outputs.values()) & protected
                or any(path.is_relative_to(root) for path in outputs.values())):
            raise DataError('Las salidas bootstrap deben ser únicas y quedar fuera del archivo de runs')
        inventory = {source: read_source(path, source) for source, path in inputs.items()}
        contents = bootstrap.generate(config, inventory, base, fixed,
                                      sha256(config_bytes).hexdigest())
        return write_outputs(outputs, {key: value.encode('utf-8') for key, value in contents.items()})
    if graph_stats_only:
        if not stats_paths or appendix_only or statistics_only:
            raise DataError('--graph-stats-only requiere graph_stats y excluye otros modos')
        path = (base / config['outputs']['macros']).resolve()
        protected.update((base / value).resolve() for key, value in config['outputs'].items()
                         if key != 'macros')
        if path in protected:
            raise DataError('La salida de macros debe ser distinta de las entradas y demás salidas')
        return update_graph_stats_macros(path, stats_paths)
    if statistics_only:
        from RAGStatisticalAnalysis import analyze

        output_dir = (base / config['outputs']['tables']).resolve().parent
        outputs = {name: output_dir / name for name in ('friedman.txt', 'wilcoxon.csv')}
        protected.update((base / path).resolve() for path in config['outputs'].values())
        if {path.resolve() for path in outputs.values()} & protected:
            raise DataError('Las salidas estadísticas deben ser distintas de las entradas/YAML')
        inventory = {source: read_source(path, source) for source, path in inputs.items()}
        reports = analyze(config, inventory, base,
                          config_hash=sha256(config_bytes).hexdigest() if appendix_enabled else None)
        return write_outputs(outputs, {name: report.encode('utf-8')
                                       for name, report in zip(outputs, reports, strict=True)})
    outputs = {key: (base / config['outputs'][key]).resolve() for key in ('tables', 'macros')}
    figure_specs = {
        'textual_rating_figure': ('textual', 'score', 1, 5, 'Mean answer score'),
    }
    comparison_specs = {
        'open_models_kiti_figure': ('KITI', 'literal'),
        'open_models_irn_figure': ('IRN', 'literal'),
        'textual_models_kiti_figure': ('KITI', 'textual'),
        'textual_models_irn_figure': ('IRN', 'textual'),
    }
    for key in (*figure_specs, 'q_vs_tokens_figure', *comparison_specs):
        if key in config['outputs']:
            outputs[key] = (base / config['outputs'][key]).resolve()
    module_config = config.get('module_analysis')
    macro_config = config.get('macros', {})
    if module_config is None and not appendix_only:
        for name, macro in macro_config.items():
            if isinstance(macro, dict) and macro.get('type') == 'module_metric':
                raise DataError(f'macro {name}: se requiere module_analysis')
    if module_config is not None:
        import RAGModuleAnalysis as module_analysis
        for key, filename in [('module_a', 'moduleA.csv'), ('module_c', 'moduleC.csv'),
                              ('module_d', 'moduleD.csv')]:
            outputs[key] = outputs['macros'].with_name(filename).resolve()
    data = {s: read_source(path, s) for s, path in inputs.items()}
    generator = Generator(data)
    reports_dir = outputs['tables'].parent
    protected.update((reports_dir / STATISTICAL_REPORTS[macro['type']]).resolve()
                     for macro in macro_config.values()
                     if isinstance(macro, dict) and macro.get('type') in STATISTICAL_REPORTS)
    if module_config is not None:
        gold_paths, runs = module_analysis.selection(base, module_config, generator)
        protected.update(gold_paths.values())
        protected.update(path.resolve() for _, path, _ in runs)
        protected.update(path.with_name('config.txt').resolve() for _, path, _ in runs)
        generator.used.clear()
    if appendix_enabled:
        from RAGAppendixTables import render as render_appendix

        if module_config is None:
            raise DataError('outputs.appendix_tables requiere module_analysis')
        outputs['appendix_tables'] = (base / config['outputs']['appendix_tables']).resolve()
        protected.update((base / path).resolve() for key, path in config['outputs'].items()
                         if key not in outputs)
        reports = tuple((reports_dir / name).resolve() for name in ('friedman.txt', 'wilcoxon.csv'))
        protected.update(reports)
        root = (base / module_config['runs_root']).resolve()
        for source, inventory in data.items():
            evaluation = 'rateresults_literal.tsv' if source == 'literal' else 'rateresults.txt'
            for experiment, run in inventory:
                protected.update((root / experiment / run / name).resolve()
                                 for name in ('config.txt', 'output.txt', evaluation))
        protected.update(path.resolve() for path in (root / 'common').glob('*.txt'))
    if len(set(outputs.values())) != len(outputs) or set(outputs.values()) & protected:
        raise DataError('Las salidas deben ser distintas entre sí y de las entradas/YAML')
    analysis = module_analysis.analyze(gold_paths, runs) if module_config is not None else None
    if appendix_enabled:
        appendix = render_appendix(
            config, Generator(data), base, config_path, inputs, reports, gold_paths, runs, analysis,
            Expression('tokens_per_question'), Expression('embedding_tokens / questions'), fixed,
        )
        if appendix_only:
            return write_outputs({'appendix_tables': outputs['appendix_tables']},
                                 {'appendix_tables': appendix})
    if human_config is not None:
        human_values = human_judge_values(human_path, human_config)
    tables = generator.tables(config['tables'])
    figures = {}
    for key, (source, metric, ymin, ymax, ylabel) in figure_specs.items():
        if key in outputs:
            labels, series = generator.rating_data(config['tables'], source, metric)
            figures[key] = render_rating_figure(labels, series, ymax, ylabel, ymin=ymin)
    if 'q_vs_tokens_figure' in outputs:
        labels, series = generator.q_vs_tokens_data(config['tables'])
        figures['q_vs_tokens_figure'] = render_q_vs_tokens_figure(labels, series)
    table_header = generator.provenance()
    for key, (dataset, source) in comparison_specs.items():
        if key in outputs:
            try:
                textual = source == 'textual'
                mapping = config['textual_models_comparison' if textual else 'module_analysis']
                labels, series, provenance = generator.open_models_data(
                    dataset, config['tables'], mapping, base, source=source,
                    comparison=config.get('open_models_comparison'))
            except (KeyError, TypeError) as exc:
                raise DataError(f'{dataset}: mapeo de comparación incompleto o inválido ({exc})') from None
            ymin, ymax, ylabel = (1, 5, 'Mean answer score') if textual else (0, 1, 'Mean Literal Recall')
            figures[key] = render_rating_figure(labels, series, ymax, ylabel,
                                                ymin=ymin, provenance=provenance)
    generator.used = {}
    macros = generator.macros(macro_config, reports_dir, analysis=analysis)
    module_outputs = {}
    if module_config is not None:
        module_outputs, module_macros = module_analysis.render_module_tables(analysis, fixed)
        macros += module_macros
        for _, path, _ in runs:
            code, run = path.parts[-3:-1]
            used = generator.used.setdefault(('literal', code), [])
            if run not in used:
                used.append(run)
    if human_config is not None:
        taken = set(re.findall(r'\\newcommand\{\\([A-Za-z]+)\}', macros + tables))
        macros += human_judge_macros(human_config['macros'], human_values, taken)
    if stats_paths:
        macros += graph_stats_macros(stats_paths, macros + tables)
    contents = {'tables': (table_header + tables).encode('utf-8'),
                'macros': (generator.provenance() + macros).encode('utf-8'),
                **figures, **module_outputs}
    if appendix_enabled:
        contents['appendix_tables'] = appendix
    return write_outputs(outputs, contents)


def write_outputs(outputs, contents):
    # Validate and render everything before staging the complete outputs.
    staged = []
    try:
        for key, path in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='wb', dir=path.parent, delete=False) as stream:
                staged.append((Path(stream.name), path))
                stream.write(contents[key])
        for temp, path in staged:
            os.replace(temp, path)
    finally:
        for temp, _ in staged:
            temp.unlink(missing_ok=True)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--statistics-only', action='store_true',
                        help='Generate only the paired statistical reports')
    modes.add_argument('--appendix-only', action='store_true',
                       help='Generate only the appendix tables')
    modes.add_argument('--graph-stats-only', action='store_true',
                       help='Update only the graph statistics block in the existing macro file')
    modes.add_argument('--bootstrap-only', action='store_true',
                       help='Generate only the question-level bootstrap CSV, tables and audit')
    args = parser.parse_args()
    try:
        with localcontext() as ctx:
            ctx.prec = 160
            outputs = generate(args.config, statistics_only=args.statistics_only,
                               appendix_only=args.appendix_only,
                               graph_stats_only=args.graph_stats_only,
                               bootstrap_only=args.bootstrap_only)
        for key, path in outputs.items():
            print(f'{key}: {path}')
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError, ArithmeticError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
