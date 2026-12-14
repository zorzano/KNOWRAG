"""Offline module analysis for the factorial KNOWRAG experiments."""
import configparser
from collections import Counter, defaultdict
import csv
from decimal import Decimal as D
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
import re
import sys

from RAGRateAnswersLiteral import rate_answers


GROUPS = tuple((dataset, model) for dataset in ('IRN', 'KITI')
               for model in ('8B', '70B', 'QWEN'))
C_GROUPS = (GROUPS[1], GROUPS[0], *GROUPS[2:])
BINS = ('1', '2–4', '5', '6–9', '10–14', '15–20', '>20')
C_LABELS = ('Correct Termination', 'Incorrect Continuation',
            'Correct Continuation', 'Incorrect Termination')
C_HEADINGS = ('Gold complete', 'Gold partial or absent')
D_FREQUENCY = 'N (% of answers)'
D_LABELS = ('Correct Answer', 'Partially Correct Answer', 'Incorrect Answer', 'Abstention')
GOLD_STATUS = ('Gold Present', 'Gold Absent', 'Gold Partially Present')
MODELS = {
    '8B': 'meta-llama/llama-3.1-8b-instruct',
    '70B': 'meta-llama/llama-3.1-70b-instruct',
    'QWEN': 'qwen/qwen3-32b',
}
QUESTION_FILES = {
    'IRN': {'questionsIRN.txt', 'questionsIRN.2.txt'},
    'KITI': {'questions.KITIliteral.txt', 'questions.KITI.literal.2.txt'},
}
TAG = re.compile(r'^<([QRGPATH])>[ \t]*', re.M)
EVENT = re.compile(
    r'^TERMINOS ENCONTRADOS EN EL KNOWLEDGE GRAPH:[ \t]*$'
    r'|^ITERACION (\d+)\. (EL LLM RENUNCIA\b|EL LLM PIDE BUSCAR\b|TERMINOS ENCONTRADOS\b)[^\n]*'
    r'|^RESPUESTA FINAL(?: GENERADA|, NO GENERADA) POR EL LLM:|^ERROR:', re.M
)
CARD = re.compile(r'^-+Beginning of Element-+[ \t]*\n(.*?)^-+End of Element-+[ \t]*$',
                  re.M | re.S)


def records(path):
    fields = None
    data = path.read_text(encoding='utf-8-sig')
    markers = list(TAG.finditer(data))
    for marker, end in zip(markers, [m.start() for m in markers[1:]] + [len(data)]):
        key = marker[1]
        if key == 'Q':
            if fields is not None:
                yield fields
            fields = {}
        if fields is not None:
            fields[key] = data[marker.end():end].strip()
    if fields is not None:
        yield fields


def gold_alternatives(value):
    return frozenset(names for part in value.split('|')
                     if (names := frozenset(item.strip().replace(r'\n', '\n')
                                            for item in part.split('#') if item.strip())))


def coverage(gold, nodes):
    return max(Fraction(len(names & nodes), len(names)) for names in gold)


def node_names(context):
    cards = CARD.findall(context)
    if (context.count('------------Beginning of Element----------------') != len(cards)
            or context.count('------------End of Element----------------') != len(cards)):
        raise ValueError('fichas con delimitadores incompletos')
    names = set()
    for card in cards:
        if card.lstrip().startswith('{'):
            item = json.loads(card)
            name = item.get('Name') if isinstance(item, dict) else None
        else:
            match = re.search(r'^\s*Name\s*:[ \t]*(.*)$', card, re.M)
            name = match[1] if match else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError('ficha sin nombre')
        names.add(name.strip())
    return names


def trace_stages(trace, kg, diagnostics):
    """Return initial nodes, the snapshots at C, and context on D completion."""
    nodes = set() if not kg else None
    if trace is None:
        return nodes, [], None
    initial = nodes
    decisions = []
    final = None
    matches = list(EVENT.finditer(trace))
    for event, end in zip(matches, [m.start() for m in matches[1:]] + [len(trace)]):
        text = event[0]
        if text.startswith('TERMINOS') or event[2] and event[2].startswith('TERMINOS'):
            try:
                found = node_names(trace[event.end():end])
            except ValueError:
                diagnostics['invalid_node_records'] += 1
                found = None
            if text.startswith('TERMINOS'):
                initial = nodes = found
            elif found is None or nodes is None:
                nodes = None
            else:
                nodes = nodes | found
        elif event[2]:
            decisions.append((nodes, event[2].startswith('EL LLM RENUNCIA')))
        elif text.startswith('RESPUESTA FINAL GENERADA'):
            final = nodes
    return initial, decisions, final


def node_bin(count):
    if not count:
        return None
    return next((label for limit, label in zip((1, 4, 5, 9, 14, 20), BINS) if count <= limit),
                BINS[-1])


def reject_json_constant(value):
    raise ValueError(f'constante JSON inválida: {value}')


def answer_category(answer, reference):
    if not answer.strip():
        return 3
    output = json.loads(answer, parse_constant=reject_json_constant)
    if not isinstance(output, dict):
        raise ValueError('la respuesta JSON debe ser un objeto')
    literals = output.get('literals', [])
    if not isinstance(literals, list) or not all(isinstance(item, str) for item in literals):
        raise ValueError('literals debe ser una lista de cadenas')
    if not any(item.strip() for item in literals):
        return 3
    recall, precision = rate_answers(answer, reference)
    if recall == precision == 1:
        return 0
    return 1 if recall > 0 and precision > 0 else 2


def ratio(value):
    return D(value.numerator) / D(value.denominator)


def statistics(values):
    if not values:
        return None, None
    mean = sum(values) / len(values)
    sd = None
    if len(values) > 1:
        sd = ratio(sum((value - mean)**2 for value in values) / (len(values) - 1)).sqrt()
    return mean, sd


def report_run(path, group, gold_rows, expected_questions):
    dataset, model = group
    cfg = configparser.ConfigParser(interpolation=None)
    with path.with_name('config.txt').open(encoding='utf-8-sig') as stream:
        cfg.read_file(stream)
    params = cfg['CONFIG']
    if (params['LLMModel'].strip().lower() != MODELS[model]
            or params.get('DModuleAnswer', '').lower() != 'literal'
            or params.get('method', 'knowrag').lower() != 'knowrag'
            or Path(params['QuestionsFile']).name not in QUESTION_FILES[dataset]):
        raise ValueError('configuración archivada incompatible con dataset, modelo o modo literal')
    kg = params.get('KG') == 'Yes'
    pair = (params.getint('extractTerms'), params.getint('nHitsKG')) if kg else (0, 0)
    cap = max(0, params.getint('nLoopsExtra', 0) - 1)
    rows = list(records(path))
    if len(rows) != expected_questions:
        raise ValueError('el número de preguntas del output difiere del inventario literal')
    diag = Counter(questions=len(rows))
    if [row['Q'] for row in rows] == [question for question, _, _ in gold_rows]:
        annotations = [gold for _, _, gold in gold_rows]
    else:
        # Archived revisions can order questions differently or include additional questions.
        # Only exact question identities with an unambiguous Gold annotation can be joined.
        by_question = defaultdict(set)
        references = defaultdict(set)
        repeats = Counter(row['Q'] for row in rows)
        for question, reference, gold in gold_rows:
            by_question[question].add(gold)
            references[question, reference].add(gold)
        annotations = []
        for row in rows:
            question = row['Q']
            choices = by_question[question]
            if len(choices) > 1 or repeats[question] > 1:
                choices = references[question, row.get('R')]
            if len(choices) == 1:
                annotations.append(next(iter(choices)))
            else:
                diag['ambiguous_gold_identity' if by_question[question] else 'missing_gold_identity'] += 1
                annotations.append(None)
        diag['gold_sequence_differs'] = 1
    a = []
    c = defaultdict(Counter)
    d = defaultdict(Counter)
    for row, gold in zip(rows, annotations):
        if gold is not None and 'G' in row and gold_alternatives(row['G']) != gold:
            raise ValueError('el Gold incorporado y la revisión configurada discrepan')
        if not gold:
            diag['unannotated_questions'] += 1
        if 'H' not in row or kg and not row['H']:
            diag['missing_trace'] += 1
        initial, decisions, final = trace_stages(row.get('H'), kg, diag)
        if initial is None:
            diag['missing_initial_context'] += 1
        elif gold:
            a.append(coverage(gold, initial))
        if cap and decisions and len(decisions) == cap and not decisions[-1][1]:
            diag['iteration_cap_without_stop_decision'] += 1
        if len(decisions) > cap:
            raise ValueError('la traza contiene más decisiones C que el límite archivado')
        for nodes, stop in decisions:
            diag['c_calls'] += 1
            if not gold:
                diag['c_unannotated'] += 1
            if nodes is None:
                diag['c_unclassifiable'] += 1
                continue
            bin_label = node_bin(len(nodes))
            if bin_label is None:
                diag['c_zero_nodes'] += 1
            elif gold:
                complete = coverage(gold, nodes) == 1
                category = (0 if stop else 1) if complete else (3 if stop else 2)
                c[bin_label][category] += 1
        # The prompt is archived after D completes and contains its actual literal context.
        if 'A' not in row or 'P' not in row or row['A'] == 'ERROR':
            diag['d_missing_or_failed'] += 1
            continue
        try:
            category = answer_category(row['A'], row.get('R', ''))
        except ValueError:
            diag['d_invalid_output'] += 1
            continue
        if category != 3 and 'R' not in row:
            diag['d_missing_literal_reference'] += 1
            continue
        prompt = row['P'].rpartition('\nFICHAS JSON:')
        if prompt[1]:
            try:
                prompt_nodes = node_names(prompt[2])
            except ValueError:
                diag['d_invalid_context'] += 1
                continue
            if final is not None and final != prompt_nodes:
                diag['d_context_differs_from_trace'] += 1
            final = prompt_nodes
        if final is None:
            diag['d_missing_context'] += 1
        elif gold:
            level = coverage(gold, final)
            status = GOLD_STATUS[0 if level == 1 else 1 if level == 0 else 2]
            d[status][category] += 1
    diag['a_eligible'] = len(a)
    diag['c_eligible'] = sum(sum(counts.values()) for counts in c.values())
    diag['d_eligible'] = sum(sum(counts.values()) for counts in d.values())
    for label, counts in c.items():
        diag[f'C[{label}, complete]'] = counts[0] + counts[1]
        diag[f'C[{label}, partial or absent]'] = counts[2] + counts[3]
    diag.update({f'D[{label}]': sum(counts.values()) for label, counts in d.items()})
    return pair, a, c, d, diag


def selection(base, config, generator):
    root = (base / config['runs_root']).resolve()
    gold_paths = {dataset: (base / config['gold'][dataset]).resolve() for dataset in ('IRN', 'KITI')}
    runs = []
    seen = set()
    for dataset, model in GROUPS:
        experiments = config['experiments'][dataset][model]
        if not isinstance(experiments, list) or not experiments:
            raise ValueError(f'Module analysis {dataset}/{model}: se requiere una lista de experimentos')
        for code in experiments:
            if code in seen:
                raise ValueError(f'Module analysis: experimento duplicado {code}')
            seen.add(code)
            for run, result in generator.runs('literal', code, five=True):
                runs.append(((dataset, model), root / code / run / 'output.txt', result['questions']))
    return gold_paths, runs


def analyze(gold_paths, runs):
    gold = {dataset: [(row['Q'], row.get('R'), gold_alternatives(row.get('G', '')))
                      for row in records(path)]
            for dataset, path in gold_paths.items()}
    a_values, c_values, d_values = defaultdict(list), defaultdict(Counter), defaultdict(Counter)
    pairs = set()
    for group, path, questions in runs:
        context = '/'.join((*group, *path.parts[-3:-1]))
        try:
            pair, a, c, d, diag = report_run(path, group, gold[group[0]], questions)
        except (OSError, ValueError, KeyError, configparser.Error) as error:
            raise ValueError(f'Module analysis {context}: {error}') from None
        print(f'Module analysis {context}: ' + ', '.join(f'{k}={v}' for k, v in sorted(diag.items())),
              file=sys.stderr)
        pairs.add(pair)
        if a:
            a_values[pair, group].append(sum(a) / len(a))
        for label, counts in c.items():
            c_values[group, label].update(counts)
        for label, counts in d.items():
            d_values[group, label].update(counts)
    a_rows = {pair: [statistics(a_values[pair, group]) for group in GROUPS] for pair in sorted(pairs)}
    return a_rows, c_rows(c_values), d_rows(d_values)


def c_rows(pooled):
    rows = {}
    for group in C_GROUPS:
        for label in BINS:
            counts = pooled[group, label]
            rows[group, label] = [
                (counts[i], counts[j] + counts[j + 1])
                for j in (0, 2) for i in (j, j + 1)
            ]
    return rows


def d_rows(pooled):
    rows = {}
    for group in GROUPS:
        totals = {label: sum(pooled[group, label].values()) for label in GOLD_STATUS}
        group_total = sum(totals.values())
        for label, total in totals.items():
            rows[group, label] = ((total, group_total),
                                  [(pooled[group, label][i], total) for i in range(4)])
    return rows


def render_module_tables(analysis, fixed):
    a, c, d = analysis

    def recall_cell(item, latex=False):
        central, sd = item
        if central is None:
            return '--' if latex else ''
        text = fixed(ratio(central), 3)
        if sd is not None:
            dispersion = fixed(sd, 3)
            text = (rf'\shortstack{{{text}\\$\pm$ {dispersion}}}' if latex
                    else f'{text} ± {dispersion}')
        return text

    def outcome_cell(item, latex=False, show_denominator=True):
        count, total = item
        if not total:
            return '--' if latex else ''
        percent = fixed(ratio(Fraction(100 * count, total)), 2)
        symbol = r'\%' if latex else '%'
        tally = f'{count}/{total}' if show_denominator else str(count)
        return f'{tally} ({percent}{symbol})'

    def csv_bytes(header, rows, formatter):
        stream = StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(header)
        for prefix, values in rows:
            writer.writerow([*prefix, *(formatter(item) for item in values)])
        return stream.getvalue().encode('utf-8')

    def grid(name, headings, rows, group_heading=()):
        columns = 'l' + 'c' * (len(headings) - 1)
        return '\n'.join([
            rf'\newcommand{{\tablaModule{name}}}{{%', r'{\small',
            r'\setlength{\tabcolsep}{2pt}',
            r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}' + columns + '@{}}',
            r'\hline', *group_heading, ' & '.join(headings) + r' \\', r'\hline',
            *rows, r'\hline', r'\end{tabular*}\par', '}', '}', '',
        ])

    def row(prefix, values, formatter, bold):
        formatted = [formatter(item, latex=True) for item in values]
        return formatted_row(prefix, formatted, bold)

    def formatted_row(prefix, formatted, bold):
        for index in bold:
            if formatted[index] != '--':
                formatted[index] = r'\textbf{' + formatted[index] + '}'
        return ' & '.join([*prefix, *formatted]) + r' \\'

    display_models = (('70B', 'Llama 70B'), ('8B', 'Llama 8B'), ('QWEN', 'Qwen3-32B'))
    columns = [GROUPS.index((dataset, model))
               for dataset in ('IRN', 'KITI') for model, _ in display_models]
    best = [max((items[i][0] for items in a.values() if items[i][0] is not None), default=None)
            for i in columns]
    a_grid = grid('A', ['$(k,m)$', *([label for _, label in display_models] * 2)], [
        row([f'$({k},{m})$'], [items[i] for i in columns], recall_cell,
            [j for j, i in enumerate(columns) if items[i][0] == best[j]])
        for (k, m), items in sorted(a.items())
    ], (r' & \multicolumn{3}{c}{IRN} & \multicolumn{3}{c}{KITI} \\',
        r'\cline{2-4}\cline{5-7}'))

    def grouped_grid(name, title, headings, rows):
        is_c = name == 'C'
        width = len(headings) + 1
        lines = []
        for dataset in ('IRN', 'KITI'):
            if lines:
                lines.append(r'\hline')
            lines.append(rf'\multicolumn{{{width}}}{{l}}{{\textbf{{{dataset}}}}} \\')
            dataset_rows = [(label, values) for (group, label), values in rows.items()
                            if group == (dataset, '70B')]
            if is_c:
                best_by_column = [
                    max((Fraction(values[i][0], values[i][1])
                         for _, values in dataset_rows if values[i][1]), default=None)
                    for i in range(len(headings))
                ]
            for label, values in dataset_rows:
                label = label.replace('–', '--')
                if label.startswith('>'):
                    label = '$' + label + '$'
                if is_c:
                    bold = [i for i, (count, total) in enumerate(values)
                            if total and Fraction(count, total) == best_by_column[i]]
                    lines.append(row([label], values, outcome_cell, bold))
                else:
                    frequency, outcomes = values
                    formatted = [outcome_cell(frequency, latex=True, show_denominator=False)]
                    formatted.extend(
                        outcome_cell(item, latex=True, show_denominator=False) for item in outcomes
                    )
                    lines.append(formatted_row([label], formatted, [1]))
        wrapped = [r'\shortstack{' + heading.replace(' ', r'\\', 1) + '}'
                   for heading in headings]
        group_heading = (
            ' & ' + ' & '.join(r'\multicolumn{2}{c}{' + group + '}' for group in C_HEADINGS) + r' \\',
        ) if is_c else ()
        return grid(name, [title, *wrapped], lines, group_heading)

    c_headers = [f'{group} / {category}' for group, labels in zip(C_HEADINGS, (C_LABELS[:2], C_LABELS[2:]))
                 for category in labels]
    d_csv = StringIO(newline='')
    writer = csv.writer(d_csv)
    writer.writerow(['Dataset', 'Model', 'Gold status', D_FREQUENCY, *D_LABELS])
    for (group, label), (frequency, values) in d.items():
        writer.writerow([*group, label, outcome_cell(frequency, show_denominator=False),
                         *(outcome_cell(item, show_denominator=False) for item in values)])
    contents = {
        'module_a': csv_bytes(['k', 'm', *('/'.join(group) for group in GROUPS)], a.items(), recall_cell),
        'module_c': csv_bytes(['Dataset', 'Model', 'Node count', *c_headers],
                              [((*group, label), items) for (group, label), items in c.items()], outcome_cell),
        'module_d': d_csv.getvalue().encode('utf-8'),
    }
    return contents, a_grid + grouped_grid('C', 'Node count', C_LABELS, c) + grouped_grid(
        'D', 'Gold status', (D_FREQUENCY.replace('%', r'\%'), *D_LABELS), d)
