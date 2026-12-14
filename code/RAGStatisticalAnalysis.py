"""Paired offline analysis of the article's archived evaluation runs."""

import configparser
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re

import scipy
from scipy.stats import friedmanchisquare, wilcoxon

from RAGModuleAnalysis import MODELS, QUESTION_FILES, records


RUN_COUNT = 5
ALPHA = 0.05
REFERENCE = (5, 5, 5, 8)
MODEL_ORDER = ('70B', '8B', 'QWEN')
FIELDS = ('benchmark modality model metric baseline_config compared_config n_pairs '
          'n_nonzero baseline_mean compared_mean delta_mean wilcoxon_statistic p_value '
          'p_holm significant_holm p_method status').split()
DETAIL = re.compile(r'^(\d+) Grade: ([0-5]) Question: (.*?)(?=\t|^\d+ Grade:|\Z)', re.M | re.S)
SCALE = 10**14


def run_config(path):
    config = configparser.ConfigParser(interpolation=None)
    with path.open(encoding='utf-8-sig') as stream:
        config.read_file(stream)
    params = config['CONFIG']
    n = params.getint('extractLoopTerms', 0)
    cap = max(0, params.getint('nLoopsExtra', 0) - 1)
    factors = (params.getint('extractTerms', 0), params.getint('nHitsKG', 0),
               n if cap else 0, cap if n else 0) if params.get('KG') == 'Yes' else (0, 0, 0, 0)
    return (Path(params['QuestionsFile']).name, params['LLMModel'].strip().lower(),
            params.get('DModuleAnswer', '').lower(),
            params.get('method', 'knowrag').lower(), factors)


def qa_keys(path):
    return [(row['Q'], ''.join(row['R'].split())) for row in records(path)]


def literal_scores(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream, delimiter='\t'))
    scores = []
    for row in rows:
        values = [row[field] for field in ('Precision', 'Recall')]
        scores.append(None if 'ERROR' in values else tuple(Decimal(value) for value in values))
    if any(not value.is_finite() or not 0 <= value <= 1
           for pair in scores if pair is not None for value in pair):
        raise ValueError('métrica literal inválida')
    return [row['Pregunta'] for row in rows], scores


def textual_scores(path):
    detail = re.split(r'^Detalle(?:\t[^\n]*)?$', path.read_text(encoding='utf-8-sig'),
                      flags=re.M)
    if len(detail) != 2:
        raise ValueError('se requiere una sección Detalle')
    matches = DETAIL.findall(detail[1])
    if [int(index) for index, _, _ in matches] != list(range(1, len(matches) + 1)):
        raise ValueError('índices del juez incompletos o duplicados')
    return [question.strip() for _, _, question in matches], [
        (Decimal(grade),) for _, grade, _ in matches]


def close(left, right):
    return abs(left - right) <= Decimal('1e-14')


def selection(config, inventory, root):
    """Resolve configurations and provide a coverage diagnosis for optional series."""
    for benchmark in ('IRN', 'KITI'):
        table = next(table['rows'] for table in config['tables']
                     if table['label'] == f'table{benchmark}Results')
        factors = [tuple(map(int, re.findall(r'\d+', row['label'])))
                   for row in table if re.fullmatch(r'\$\(\d+,\d+,\d+,\d+\)\$', row['label'])]
        baseline_index = factors.index(REFERENCE)
        for modality in ('literal', 'textual'):
            for model in MODEL_ORDER:
                if modality == 'literal':
                    codes = config['module_analysis']['experiments'][benchmark][model]
                    methods = config['open_models_comparison']['baselines'][benchmark]
                    expected = dict(zip(codes, (('knowrag', factor) for factor in factors), strict=True))
                    expected.update((by_model[model], (method, None))
                                    for method, by_model in methods.items())
                    yield benchmark, modality, model, expected, codes[baseline_index], None
                    continue

                question_files = QUESTION_FILES[benchmark] | (
                    {'questions.txt', 'questionsKITI.2.txt'} if benchmark == 'KITI' else set())
                available = defaultdict(set)
                for code, execution in inventory[modality]:
                    if not re.fullmatch(r'[FK]\d{3}', code):
                        continue
                    path = root / code / execution / 'config.txt'
                    if not path.is_file():
                        continue
                    corpus, provider, mode, method, factor = run_config(path)
                    if corpus in question_files and provider == MODELS[model] and mode == 'naturallanguage':
                        available[method, factor if code.startswith('F') else None].add(code)

                if model == '70B':
                    codes = [row['textual'] for row in table[:len(factors)]]
                    expected = dict(zip(codes, (('knowrag', factor) for factor in factors), strict=True))
                    baseline = codes[baseline_index]
                else:
                    expected = {}
                    baseline = None
                missing = []
                for factor in factors:
                    key = ('knowrag', factor)
                    candidates = available.get(key, set())
                    if model == '70B':
                        if candidates - expected.keys():
                            raise ValueError(f'{benchmark}/{model}: configuraciones textuales ambiguas {key}')
                    elif len(candidates) == 1:
                        code = next(iter(candidates))
                        expected[code] = key
                        if factor == REFERENCE:
                            baseline = code
                    else:
                        missing.append(f'{factor}: {len(candidates)} configuraciones identificadas')
                for (method, factor), codes in available.items():
                    if factor is None:
                        expected.update((code, (method, None)) for code in codes)
                counts = Counter(code for code, _ in inventory[modality])
                missing.extend(f'{code}: {counts[code]}/{RUN_COUNT} ejecuciones'
                               for code in sorted(expected) if counts[code] < RUN_COUNT)
                yield benchmark, modality, model, expected, baseline, '; '.join(missing) or None


def load_scores(benchmark, modality, model, expected, inventory, root, *, audit_details=None):
    allowed = QUESTION_FILES[benchmark] | (
        {'questions.txt', 'questionsKITI.2.txt'} if benchmark == 'KITI' and modality == 'textual' else set())
    corpus = None
    data = {}
    audit = []
    for code, (method, factors) in sorted(expected.items()):
        runs = sorted((run, row) for (experiment, run), row in inventory.items()
                      if experiment == code)[-RUN_COUNT:]
        if len(runs) != RUN_COUNT:
            raise ValueError(f'{code}: {len(runs)}/{RUN_COUNT} ejecuciones')
        accum = defaultdict(list)
        for run, summary in runs:
            directory = root / code / run
            try:
                filename, provider, mode, actual_method, actual_factors = run_config(directory / 'config.txt')
                if (filename not in allowed or provider != MODELS[model]
                        or mode != ('literal' if modality == 'literal' else 'naturallanguage')
                        or method != actual_method or factors is not None and factors != actual_factors):
                    raise ValueError('configuración archivada incompatible')
                if corpus is None:
                    corpus = root / 'common' / filename
                    expected_keys = Counter(qa_keys(corpus))
                    corpus_hash = sha256(corpus.read_bytes()).hexdigest()
                    if audit_details is not None:
                        audit_details['corpus'] = {'filename': filename, 'sha256': corpus_hash}
                    audit.append(f'corpus={filename} sha256={corpus_hash} '
                                 f'registros={expected_keys.total()} '
                                 f'registros_con_identidad_duplicada={sum(n for n in expected_keys.values() if n > 1)}')
                if filename != corpus.name:
                    raise ValueError('versiones del corpus distintas en el grupo')
                keys = qa_keys(directory / 'output.txt')
                if Counter(keys) != expected_keys:
                    raise ValueError('las identidades Q/R de la ejecución difieren del corpus')
                if modality == 'literal':
                    evaluation = directory / 'rateresults_literal.tsv'
                    questions, scores = literal_scores(evaluation)
                    fields = ('precision', 'recall')
                else:
                    evaluation = directory / 'rateresults.txt'
                    questions, scores = textual_scores(evaluation)
                    fields = ('score',)
                if questions != [question for question, _ in keys] or len(scores) != summary['questions']:
                    raise ValueError('Detalle/evaluación, output e inventario no coinciden')
                valid = [score for score in scores if score is not None]
                errors = len(scores) - len(valid)
                if (errors != summary.get('errors', 0) or not valid
                        or any(not close(sum(score[i] for score in valid) / len(valid), summary[field])
                               for i, field in enumerate(fields))):
                    raise ValueError('medias o recuentos incompatibles con el inventario')
                for key, score in zip(keys, scores):
                    if expected_keys[key] == 1 and score is not None:
                        accum[key].append(score)
                evaluation_hash = sha256(evaluation.read_bytes()).hexdigest()
                if audit_details is not None:
                    audit_details.setdefault('runs', []).append({
                        'configuration': code, 'execution': run,
                        'evaluation': evaluation.name, 'sha256': evaluation_hash,
                    })
                audit.append(f'{code}/{run} errores_evaluación={errors} '
                             f'sha256_evaluación={evaluation_hash}')
            except (OSError, ValueError, KeyError, ArithmeticError, configparser.Error) as exc:
                # Parser diagnostics may include private data. Report only our controlled errors.
                message = str(exc) if type(exc) is ValueError else type(exc).__name__
                raise ValueError(f'{code}/{run}: {message}') from None
        data[code] = {key: tuple(sum(values) / len(values) for values in zip(*scores))
                      for key, scores in accum.items()}
        coverage = Counter(len(values) for values in accum.values())
        coverage[0] = sum(n == 1 for n in expected_keys.values()) - len(accum)
        audit.append(f'{code} preguntas_por_número_de_ejecuciones_válidas={dict(sorted(coverage.items()))}')
    return data, audit


def holm(rows):
    maximum = 0.0
    valid = sorted((row for row in rows if 'p_value' in row), key=lambda row: row['p_value'])
    for remaining, row in zip(range(len(valid), 0, -1), valid):
        maximum = max(maximum, min(1.0, row['p_value'] * remaining))
        row['p_holm'] = maximum
        row['significant_holm'] = str(maximum <= ALPHA).lower()


def contrasts(data, baseline, identifiers, index):
    columns = {code: {key: metrics[index] for key, metrics in scores.items()}
               for code, scores in data.items()}
    common = sorted(set.intersection(*(set(column) for column in columns.values())))
    vectors = [[round(column[key] * SCALE) for key in common] for column in columns.values()]
    friedman = (f'configuraciones={",".join(columns)} k={len(columns)} n={len(common)} '
                f'gl={len(columns)-1} p_method=chi_square')
    if not common or len(columns) < 3:
        friedman += ' status=insufficient_data'
    elif all(len(set(block)) == 1 for block in zip(*vectors)):
        friedman += ' status=all_tied'
    else:
        statistic, p = friedmanchisquare(*vectors)
        friedman += f' statistic={statistic:.16e} p={p:.16e} status=ok'

    rows = []
    reference = columns[baseline]
    for code, column in columns.items():
        if code == baseline:
            continue
        keys = sorted(reference.keys() & column.keys())
        row = dict(zip(FIELDS[:4], identifiers), baseline_config=baseline,
                   compared_config=code, n_pairs=len(keys), n_nonzero=0, status='no_pairs')
        if keys:
            baseline_mean = sum(reference[key] for key in keys) / len(keys)
            compared_mean = sum(column[key] for key in keys) / len(keys)
            differences = [round((column[key] - reference[key]) * SCALE) for key in keys]
            row.update(baseline_mean=baseline_mean, compared_mean=compared_mean,
                       delta_mean=compared_mean - baseline_mean,
                       n_nonzero=sum(value != 0 for value in differences))
            if row['n_nonzero']:
                w, p = wilcoxon(differences, alternative='two-sided', zero_method='wilcox',
                                correction=False, method='approx')
                row.update(wilcoxon_statistic=w, p_value=p, p_method='normal_asymptotic', status='ok')
            else:
                row.update(wilcoxon_statistic=0, p_value=1.0, p_method='convention', status='all_zero')
        rows.append(row)
    holm(rows)
    return friedman, rows


def validated_groups(config, inventory, root, *, bootstrap=False):
    for benchmark, modality, model, expected, baseline, missing in selection(config, inventory, root):
        label = f'{benchmark}/{modality}/{MODELS[model]}'
        details = {} if bootstrap else None
        try:
            if missing:
                raise ValueError(missing)
            data, audit = load_scores(benchmark, modality, model, expected, inventory[modality], root,
                                      audit_details=details)
        except ValueError as exc:
            if modality != 'textual' or model == '70B' or (bootstrap and expected):
                raise ValueError(f'{label}: {exc}') from None
            yield benchmark, modality, model, baseline, None, None, f'{label}: {exc}'
            continue
        yield benchmark, modality, model, baseline, data, details if bootstrap else audit, None


def analyze(config, inventory, base, *, config_hash=None):
    root = (base / config['module_analysis']['runs_root']).resolve()
    report = [f'SciPy {scipy.__version__}; referencia={REFERENCE}; ejecuciones={RUN_COUNT} últimas.',
              'Friedman: rangos y corrección de empates, p por chi-cuadrado.',
              'Wilcoxon bilateral: ceros descartados (wilcox), rangos medios para empates, '
              'aproximación normal con ajuste de varianza por empates, sin corrección de continuidad.',
              'Escala de comparación: 1e-14, redondeo al par; medias CSV antes de redondeo.',
              'Holm por grupo, alfa=0.05, incluidos los p=1 convencionales.',
              'Identidad Q/R (referencia sin espacios en blanco); se excluyen todas las '
              'apariciones de identidades Q/R indistinguibles.',
              'Cada media por pregunta usa las ejecuciones válidas; ERROR literal excluye ambas '
              'métricas; el score 0 del juez se conserva según el inventario.']
    pending = []
    count = 0
    stream = StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator='\n')
    writer.writeheader()
    for benchmark, modality, model, baseline, data, audit, pending_reason in validated_groups(config, inventory, root):
        if pending_reason:
            pending.append(pending_reason)
            continue
        for index, metric in enumerate(('Precision', 'Recall') if modality == 'literal' else ('score',)):
            identifiers = (benchmark, modality, MODELS[model], metric)
            friedman, rows = contrasts(data, baseline, identifiers, index)
            report.extend(('', '/'.join(identifiers), f'referencia={baseline} {friedman}',
                           'pares_por_comparador=' + ', '.join(
                               f'{row["compared_config"]}:{row["n_pairs"]}' for row in rows), *audit))
            writer.writerows(rows)
            count += 1
    report.extend(('', f'Grupos calculados: {count}', 'Grupos pendientes:', *pending))
    wilcoxon_report = stream.getvalue()
    if config_hash is not None:
        report.insert(1, f'config_sha256={config_hash} '
                         f'wilcoxon_sha256={sha256(wilcoxon_report.encode("utf-8")).hexdigest()}')
    return '\n'.join(report) + '\n', wilcoxon_report
