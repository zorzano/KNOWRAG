"""Question-level percentile bootstrap for the archived article evaluations."""

import csv
from decimal import Decimal
from io import StringIO
import json
import subprocess

import numpy as np

from RAGAppendixTables import MODEL_LABELS, escape, table
from RAGStatisticalAnalysis import MODELS, validated_groups


OUTPUT_KEYS = ('bootstrap_intervals_csv', 'bootstrap_tables', 'bootstrap_audit')
FIELDS = ('benchmark', 'modality', 'model', 'configuration', 'metric',
          'n_questions', 'mean', 'ci_low', 'ci_high')


def interval(values, confidence, resamples, rng):
    n = len(values)
    mean = sum(values) / n
    if all(value == values[0] for value in values):
        return mean, mean, mean

    values = np.asarray(values, dtype=np.float64)
    means = np.empty(resamples)
    for start in range(0, resamples, 256):
        batch = means[start:start + 256]
        indices = rng.integers(n, size=(len(batch), n))
        batch[:] = values[indices].mean(axis=1)
    tail = (1 - confidence) / 2
    low, high = np.quantile(means, [tail, 1 - tail], method='linear')
    return mean, Decimal(str(low)), Decimal(str(high))


def render_tables(rows, confidence, resamples, fixed):
    parts = [
        rf'\newcommand{{\bootstrapConfidenceLevel}}{{{confidence * 100:g}\%}}',
        rf'\newcommand{{\bootstrapResamples}}{{{resamples:,}}}',
    ]
    model_labels = {MODELS[key]: label for key, label in MODEL_LABELS.items()}
    for benchmark in ('IRN', 'KITI'):
        body = []
        for modality, title in [('literal', 'Literal answers'), ('textual', 'Free-text answers')]:
            body.append((rf'\multicolumn{{6}}{{@{{}}l}}{{\textbf{{{title}}}}}',))
            previous_model = None
            for row in rows:
                if (row['benchmark'], row['modality']) != (benchmark, modality):
                    continue
                mean, low, high = (fixed(row[key], 3) for key in ('mean', 'ci_low', 'ci_high'))
                model = row['model']
                separator = (r'\noalign{\vskip 2pt\hrule height .2pt\vskip 2pt}'
                             if previous_model is not None and model != previous_model else '')
                previous_model = model
                body.append((separator + escape(model_labels[model]), escape(row['configuration']),
                             escape(row['metric']), str(row['n_questions']), mean,
                             f'[{low}, {high}]'))
        parts.append(table(f'Bootstrap{benchmark}',
                           ('Model', 'Configuration', 'Metric', '$N$', 'Mean', 'CI'), body,
                           column_sep='4pt', columns=r'lccr@{\hspace{12pt}}r@{\hspace{12pt}}r'))
    return '\n'.join(parts)


def generate(config, inventory, base, fixed, config_hash):
    settings = config['bootstrap']
    confidence = settings['confidence_level']
    resamples = settings['resamples']
    seed = settings['seed']
    if type(confidence) not in (int, float) or not 0 < confidence < 1:
        raise ValueError('bootstrap.confidence_level debe estar entre 0 y 1')
    if type(resamples) is not int or resamples <= 0 or type(seed) is not int or seed < 0:
        raise ValueError('bootstrap requiere resamples entero positivo y seed entero no negativo')

    root = (base / config['module_analysis']['runs_root']).resolve()
    commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=base, check=False,
                            capture_output=True, text=True)
    if commit.returncode:
        raise ValueError('No se pudo determinar el commit del repositorio del artículo')
    audit = dict(commit=commit.stdout.strip(), config_sha256=config_hash, seed=seed,
                 confidence_level=confidence, resamples=resamples, numpy_version=np.__version__,
                 groups=[], pending_groups=[])
    rng = np.random.default_rng(seed)
    rows = []
    for benchmark, modality, model, _, data, details, pending in validated_groups(
            config, inventory, root, bootstrap=True):
        if pending:
            audit['pending_groups'].append(pending)
            continue
        identifiers = dict(benchmark=benchmark, modality=modality, model=MODELS[model])
        audit['groups'].append({**identifiers, **details})
        metrics = ('Precision', 'Recall') if modality == 'literal' else ('Score',)
        for code, questions in sorted(data.items()):
            if not questions:
                raise ValueError(f'{benchmark}/{modality}/{MODELS[model]}/{code}: sin preguntas evaluables')
            scores = [questions[key] for key in sorted(questions)]
            for index, metric in enumerate(metrics):
                mean, low, high = interval([score[index] for score in scores],
                                           confidence, resamples, rng)
                rows.append(dict(**identifiers, configuration=code, metric=metric,
                                 n_questions=len(scores), mean=mean, ci_low=low, ci_high=high))

    stream = StringIO(newline='')
    writer = csv.DictWriter(stream, FIELDS, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return dict(zip(OUTPUT_KEYS, (
        stream.getvalue(), render_tables(rows, confidence, resamples, fixed),
        json.dumps(audit, ensure_ascii=False, indent=2) + '\n',
    ), strict=True))
