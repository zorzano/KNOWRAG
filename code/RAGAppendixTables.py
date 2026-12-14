"""Render the offline appendix tables (requires the LaTeX longtable package)."""

from collections import defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import re
from statistics import mean, stdev

import RAGModuleAnalysis as modules
import RAGStatisticalAnalysis as statistics
from RAGRateAnswersLiteral import extract_literals, literal_groups, parse_question_answer_file


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def escape(value):
    special = dict(zip(r'\{}#$%&_~^', (
        r'\textbackslash{}', r'\{', r'\}', r'\#', r'\$', r'\%', r'\&', r'\_',
        r'\textasciitilde{}', r'\textasciicircum{}',
    )))
    return ''.join(special.get(char, char) for char in str(value).replace('–', '--'))


def table(name, headers, rows, *, column_sep='1.5pt', group_heading=(),
          columns=None, row_spacing=''):
    heading = ' & '.join(headers) + r' \\'
    columns = columns or 'l' + 'c' * (len(headers) - 1)
    return '\n'.join([
        rf'\newcommand{{\appendixTable{name}}}{{%', r'\begingroup\small',
        rf'\setlength{{\tabcolsep}}{{{column_sep}}}',
        r'\begin{longtable}{@{}' + columns + '@{}}',
        r'\hline', *group_heading, heading, r'\hline\endhead', r'\hline\endfoot',
        *(' & '.join(row) + r' \\' + row_spacing for row in rows),
        r'\end{longtable}', r'\endgroup}', '',
    ])


MODEL_LABELS = {'70B': 'Llama 3.1 70B', '8B': 'Llama 3.1 8B', 'QWEN': 'Qwen3-32B'}
MODEL_GAP = r'@{\hspace{14pt}}'


def model_group_heading(models):
    labels = [rf'\multicolumn{{2}}{{c}}{{{MODEL_LABELS[model]}}}' for model in models]
    rules = [rf'\cline{{{2 + 2 * index}-{3 + 2 * index}}}' for index in range(len(models))]
    return ' & ' + ' & '.join(labels) + r' \\', ''.join(rules)


def probability(value):
    if not value:
        return '--'
    number = Decimal(value)
    if not 0 <= number <= 1:
        raise ValueError('Probabilidad estadística fuera de [0,1]')
    if 0 < number < Decimal('0.001'):
        mantissa, exponent = f'{number:.2E}'.split('E')
        return rf'${mantissa}\times 10^{{{int(exponent)}}}$'
    return f'{number:.3f}'


def statistical_tables(config, generator, base, config_path, report_paths):
    friedman_path, wilcoxon_path = report_paths
    recovery = f'python3 code/RAGGenerateLatexData.py --config {config_path} --statistics-only'
    try:
        friedman = friedman_path.read_text(encoding='utf-8')
        wilcoxon = wilcoxon_path.read_bytes()
        binding = (f'config_sha256={digest(config_path)} '
                   f'wilcoxon_sha256={sha256(wilcoxon).hexdigest()}')
        if binding not in friedman.splitlines():
            raise ValueError('el YAML o el par de informes no coincide')
        return render_statistics(config, generator, base, friedman, wilcoxon)
    except (OSError, ValueError, KeyError, csv.Error) as exc:
        raise ValueError(f'{friedman_path}, {wilcoxon_path}: {exc}. Regenerar con {recovery}') from None


def render_statistics(config, generator, base, friedman, wilcoxon):
    blocks = {}
    for block in friedman.split('\n\n'):
        lines = block.splitlines()
        if len(lines) > 1 and lines[1].startswith('referencia='):
            benchmark, modality, rest = lines[0].split('/', 2)
            model, metric = rest.rsplit('/', 1)
            key = benchmark, modality, model, metric
            if key in blocks:
                raise ValueError('grupo Friedman duplicado')
            blocks[key] = lines[1:]

    csv_rows = defaultdict(dict)
    reader = csv.DictReader(StringIO(wilcoxon.decode('utf-8')), strict=True)
    if reader.fieldnames != statistics.FIELDS:
        raise ValueError('cabecera Wilcoxon incompatible')
    for row in reader:
        key = tuple(row[field] for field in statistics.FIELDS[:4])
        code = row['compared_config']
        if code in csv_rows[key] or None in row or None in row.values():
            raise ValueError('fila Wilcoxon duplicada o incompleta')
        csv_rows[key][code] = row

    summary, tables = [], []
    root = (base / config['module_analysis']['runs_root']).resolve()
    for benchmark, modality, model, baseline, data, audit, pending in statistics.validated_groups(
        config, generator.data, root
    ):
        if pending:
            continue
        metrics = ('Precision', 'Recall') if modality == 'literal' else ('score',)
        comparators = [code for code in data if code != baseline]
        results = []
        for metric in metrics:
            key = benchmark, modality, modules.MODELS[model], metric
            if key not in blocks or key not in csv_rows:
                raise ValueError(f'falta el grupo {key}')
            header, pairs, *manifest = blocks.pop(key)
            report = dict(field.split('=', 1) for field in header.split())
            rows = csv_rows.pop(key)
            if (report['referencia'] != baseline or report['configuraciones'].split(',') != list(data)
                    or int(report['k']) != len(data) or int(report['gl']) != len(data) - 1
                    or manifest != audit or set(rows) != set(comparators)
                    or any(row['baseline_config'] != baseline for row in rows.values())
                    or pairs != 'pares_por_comparador=' + ', '.join(
                        f'{code}:{rows[code]["n_pairs"]}' for code in comparators)):
                raise ValueError(f'manifiesto o comparadores incompatibles para {key}')
            results.append(rows)
            summary.append([benchmark, modality, model, metric.title(), report['k'], report['n'],
                            report['gl'], f'{Decimal(report["statistic"]):.2f}' if 'statistic' in report else '--',
                            probability(report.get('p')), escape(report['status'].replace('_', ' '))])
        headings = [rf'\shortstack[l]{{vs. {baseline}\\${statistics.REFERENCE}$}}']
        for metric in metrics:
            headings.extend((rf'\shortstack{{{metric.title()}\\Pairs}}', r'$\Delta$',
                             r'$p_{\rm Holm}$', r'\shortstack{Holm\\Status}'))
        rendered = []
        for code in comparators:
            cells = [escape(code)]
            for rows in results:
                row = rows[code]
                decision = {'true': 'Yes', 'false': 'No', '': '--'}[row['significant_holm']]
                status = escape(row['status'].replace('_', ' '))
                cells.extend((row['n_pairs'],
                              f'{Decimal(row["delta_mean"]):.3f}' if row['delta_mean'] else '--',
                              probability(row['p_holm']),
                              rf'\shortstack{{{decision}\\{status}}}'))
            rendered.append(cells)
        label = benchmark + modality.title() + model.replace('70B', 'Seventy').replace('8B', 'Eight')
        tables.append(table('Wilcoxon' + label, headings, rendered))
    if blocks or csv_rows or not summary:
        raise ValueError('los grupos estadísticos no corresponden al inventario')
    return table('Friedman', ['Corpus', 'Mode', 'Model', 'Metric', 'Configs', 'Cases', 'df',
                             r'$\chi^2$', '$p$', 'Status'], summary) + ''.join(tables)


def complementary_metrics(evaluation, output, summary):
    try:
        questions, scores = statistics.literal_scores(evaluation)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, csv.Error) as exc:
        raise ValueError(f'{evaluation}: evaluación literal ilegible o inválida ({type(exc).__name__})') from None
    try:
        records = parse_question_answer_file(output, missing_as_none=True)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f'{output}: salida literal ilegible ({type(exc).__name__})') from None
    if len(records) != summary['questions'] or questions != [question for question, _, _ in records]:
        raise ValueError(f'{evaluation}, {output}: las preguntas o sus recuentos no coinciden')

    valid = [score for score in scores if score is not None]
    if not valid:
        raise ValueError(f'{evaluation}: ejecución sin preguntas evaluables')
    if (len(scores) - len(valid) != summary['errors']
            or any(not statistics.close(mean(values), summary[field])
                   for values, field in zip(zip(*valid), ('precision', 'recall'), strict=True))):
        raise ValueError(f'{evaluation}: las medias o el recuento de ERROR difieren del inventario')

    f1, exact_match = [], []
    for index, (score, (_, answer, reference)) in enumerate(zip(scores, records, strict=True), 1):
        if score is None:
            continue
        if answer is None or reference is None:
            raise ValueError(f'{output}: registro evaluable {index} sin respuesta o referencia')
        try:
            literals = literal_groups(extract_literals(answer))
        except ValueError:
            raise ValueError(f'{output}: respuesta literal inválida en el registro {index}') from None
        precision, recall = score
        total = precision + recall
        f1.append(2 * precision * recall / total if total else Decimal(0))
        exact_match.append(literals.keys() == literal_groups(reference.split('|')).keys())

    return mean(f1), Decimal(sum(exact_match)) / len(exact_match)


def factorial_tables(config, generator, base, expression, embedding_expression, fixed):
    mapping = config['module_analysis']
    root = (base / mapping['runs_root']).resolve()
    models = statistics.MODEL_ORDER
    pairs = config['appendix']['iteration_pairs']
    if not isinstance(pairs, list) or not pairs or any(
        not isinstance(pair, list) or len(pair) != 3
        or any(type(value) is not int or value <= 0 for value in pair) for pair in pairs
    ):
        raise ValueError('appendix.iteration_pairs exige una lista de tuplas positivas [k,m,n]')
    pairs = list(map(tuple, pairs))
    if len(set(pairs)) != len(pairs):
        raise ValueError('appendix.iteration_pairs contiene tuplas duplicadas')

    def format_measurement(average, deviation, *, stacked=False):
        central, sd = fixed(average, 3), fixed(deviation, 3)
        if stacked:
            return rf'\shortstack{{{central}\\$\pm$ {sd}}}'
        return rf'{central} $\pm$ {sd}'

    def measurement(code, metric, *, stacked=False):
        average, deviation = generator.table_statistics('literal', code, metric)
        if not 0 <= average <= 1:
            raise ValueError(f'{code}: {metric} fuera de [0,1]')
        return format_measurement(average, deviation, stacked=stacked)

    def headings(metrics):
        return [r'\shortstack[l]{Configuration\\$(k,m,n,i_{\max})$}',
                *(metric for _ in models for metric in metrics)]

    quality_layout = dict(column_sep='5pt', group_heading=model_group_heading(models),
                          columns='l' + MODEL_GAP.join(['cc'] * len(models)),
                          row_spacing='[2pt]')

    tables = []
    sources = set()
    comparisons = {}
    for benchmark in ('IRN', 'KITI'):
        comparison = config['open_models_comparison']
        labels, _, _ = generator.open_models_data(
            benchmark, config['tables'], mapping, base, source='literal', comparison=comparison)
        if len(labels) != 17:
            raise ValueError(f'{benchmark}: se requieren 17 filas en la comparación literal')
        factors = [tuple(map(int, re.findall(r'\d+', label))) for label in labels[:-2]]
        if len(set(factors)) != len(factors):
            raise ValueError(f'{benchmark}: tuplas factoriales duplicadas')
        baselines = comparison['baselines'][benchmark]
        per_model = {model: mapping['experiments'][benchmark][model] +
                     [baselines[method][model] for method in ('kaping', 'structgpt')]
                     for model in models}
        comparisons[benchmark] = labels, per_model
        comparison_rows = [
            [label, *(measurement(per_model[model][index], metric, stacked=True)
                      for model in models for metric in ('precision', 'recall'))]
            for index, label in enumerate(labels)
        ]
        tables.append(table('Literal' + benchmark, headings(('Precision', 'Recall')), comparison_rows,
                            **quality_layout))

        rows = []
        complementary = {}
        for model, codes in per_model.items():
            factorial = dict(zip(factors, codes[:-2], strict=True))
            for code in codes:
                metrics = []
                for run in generator.used['literal', code]:
                    directory = root / code / run
                    path = directory / 'config.txt'
                    filename, *_ = statistics.run_config(path)
                    evaluation, output = directory / 'rateresults_literal.tsv', directory / 'output.txt'
                    metrics.append(complementary_metrics(evaluation, output, generator.data['literal'][code, run]))
                    sources.update((path, root / 'common' / filename, evaluation, output))
                complementary[code] = [format_measurement(mean(values), stdev(values), stacked=True)
                                       for values in zip(*metrics)]
            for pair in pairs:
                try:
                    ends = [factorial[(*pair, limit)] for limit in (1, 8)]
                except KeyError:
                    raise ValueError(f'{benchmark}/{model}/{pair}: faltan extremos i_max=1 u 8') from None
                corpora = {
                    statistics.run_config(root / code / run / 'config.txt')[0]
                    for code in ends for run in generator.used['literal', code]
                }
                if len(corpora) != 1:
                    raise ValueError(f'{benchmark}/{model}/{pair}: versiones de corpus distintas')
                for limit, code in zip((1, 8), ends):
                    tokens, _ = generator.mean('literal', code, expression, five=True)
                    embeddings, _ = generator.mean('literal', code, embedding_expression, five=True)
                    rows.append([model, f'${pair}$', str(limit), escape(code), measurement(code, 'precision'),
                                 measurement(code, 'recall'), fixed(tokens, 2), fixed(embeddings, 2)])
        tables.append(table('LiteralFOneExactMatch' + benchmark, headings(('F1', 'Exact Match')),
                            ([label, *(cell for model in models
                                       for cell in complementary[per_model[model][index]])]
                             for index, label in enumerate(labels)), **quality_layout))
        tables.append(table('Iterations' + benchmark,
                            ['Model', '$(k,m,n)$', r'$i_{\max}$', 'Code', 'Precision', 'Recall',
                             r'\shortstack{LLM tokens\\per question}',
                             r'\shortstack{Embedding tokens\\per question}'], rows, column_sep='3pt'))
    return ''.join(tables), sources, comparisons


def textual_token_counts(path, questions):
    records = parse_question_answer_file(path, include_tokens=True)
    if len(records) != questions:
        return None, 'question count differs from the inventory'
    pairs = [resources[:2] for _, _, _, resources in records]
    if any('NA' in pair for pair in pairs):
        return None, 'missing per-question input or output tokens'
    return tuple(sum(map(int, values)) for values in zip(*pairs)), None


def token_tables(config, generator, root, comparisons, sources, fixed):
    """Use the result tables' run selection and reconcile each unrounded split."""
    metrics = [r'\shortstack{Input\\tokens}', r'\shortstack{Output\\tokens}']
    models = statistics.MODEL_ORDER
    missing = ('--', '--')
    notes, tables = [], []

    def cells(mode, code):
        rates = []
        complete = True
        for run, summary in generator.runs(mode, code, five=True):
            questions = summary['questions']
            if mode == 'literal':
                counts = summary['tokens_up'], summary['tokens_down']
                reason = 'missing consolidated input or output tokens' if None in counts else None
            else:
                path = root / code / run / 'output.txt'
                try:
                    counts, reason = textual_token_counts(path, questions)
                except (OSError, UnicodeError):
                    counts, reason = None, 'archived output unreadable'
                else:
                    sources.add(path)

            # Checking counts against the same denominator also checks their exact per-question sum.
            if reason is None and sum(counts) != summary['completion_tokens']:
                reason = 'input plus output differs from consolidated completion tokens'
            if reason is not None:
                notes.append(f'% Tokens {mode}/{code}/{run}: {reason}\n')
                complete = False
            else:
                rates.append(tuple(Decimal(count) / questions for count in counts))
        return tuple(fixed(mean(values), 2) for values in zip(*rates)) if complete else missing

    result_rows = {entry['label']: entry['rows'][:-2] for entry in config['tables']}
    irn_order = [row['label'] for row in result_rows['tableIRNResults']]
    for benchmark, (labels, per_model) in comparisons.items():
        literal_rows = [[label, *(value for model in statistics.MODEL_ORDER
                                  for value in cells('literal', per_model[model][index]))]
                        for index, label in enumerate(labels)]
        by_label = {row['label']: row['textual'] for row in result_rows[f'table{benchmark}Results']}
        if set(by_label) != set(irn_order):
            raise ValueError(f'{benchmark}: filas de tokens incompatibles con la tabla free-text')
        textual_rows = [[label, *cells('textual', by_label[label])]
                        for label in irn_order]
        tables.append(table('Tokens' + benchmark + 'Literal', ['Configuration', *(metrics * len(models))],
                            literal_rows, column_sep='3pt', group_heading=model_group_heading(models),
                            columns='l' + MODEL_GAP.join(['rr'] * len(models))))
        tables.append(table('Tokens' + benchmark + 'FreeText', ['Configuration', *metrics],
                            textual_rows, column_sep='3pt', group_heading=model_group_heading(('70B',)),
                            columns='lrr'))
    return ''.join(notes + tables)


def component_tables(analysis, fixed):
    _, c, d = analysis

    def outcome(item):
        count, total = item
        if not total:
            return '--'
        percent = fixed(100 * Decimal(count) / total, 2)
        return rf'\shortstack{{{count}/{total}\\({percent}\%)}}'

    gold_labels = {label: r'\shortstack[l]{' + r'\\'.join(map(escape, label.split())) + '}'
                   for label in modules.GOLD_STATUS}
    return (
        table('ModuleC', ['Corpus', 'Model', 'Nodes',
                           r'\shortstack{Gold complete\\Correct stop}',
                           r'\shortstack{Gold complete\\Incorrect\\continuation}',
                           r'\shortstack{Gold partial/\\absent\\Correct continue}',
                           r'\shortstack{Gold partial/\\absent\\Incorrect stop}'],
                ([dataset, model, escape(label), *map(outcome, items)]
                 for ((dataset, model), label), items in c.items() if model != '70B'),
              column_sep='3pt')
        + table('ModuleD', ['Corpus', 'Model', 'Gold status',
                           r'\shortstack{State\\frequency}', 'Correct',
                           r'\shortstack{Partially\\correct}', 'Incorrect', 'Abstention'],
                ([dataset, model, gold_labels[label], outcome(frequency), *map(outcome, items)]
                 for ((dataset, model), label), (frequency, items) in d.items() if model != '70B'),
              column_sep='3pt')
    )


def render(config, generator, base, config_path, inputs, reports, gold_paths, runs, analysis,
           expression, embedding_expression, fixed):
    statistical = statistical_tables(config, generator, base, config_path, reports)
    factorial, sources, comparisons = factorial_tables(
        config, generator, base, expression, embedding_expression, fixed)
    sources.update([config_path, *inputs.values(), *reports, *gold_paths.values()])
    sources.update(path for (_, model), path, _ in runs if model != '70B')
    root = (base / config['module_analysis']['runs_root']).resolve()
    tokens = token_tables(config, generator, root, comparisons, sources, fixed)

    def source_label(path):
        if path.is_relative_to(root):
            return f'runs_root/{path.relative_to(root)}'
        return path.name

    header = ''.join(f'% {source_label(path)}'
                     f' sha256={digest(path)}\n'
                     for path in sorted(sources))
    return (generator.provenance() + header + statistical + factorial +
            component_tables(analysis, fixed) + tokens).encode('utf-8')
