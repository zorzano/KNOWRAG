"""Evaluate literal answers offline using normalized set recall and precision."""

import argparse
import csv
import json
import re
import unicodedata
from RAGTokenUsage import RESOURCE_FIELDS, parse_token_lines


def normalize(value):
    return re.sub(r'[^A-Za-z0-9]', '', value).lower()


def normalize_without_accents(value):
    return normalize(unicodedata.normalize('NFD', value))


def literal_groups(values):
    groups = {}
    for value in values:
        primary = normalize_without_accents(value)
        if primary:
            variants = groups.setdefault(primary, set())
            strict = normalize(value)
            if strict:
                variants.add(strict)
    return groups


def count_fallback_hits(literals, targets, exact):
    candidates = {
        literal: [target for target in targets.keys() - exact
                  if literals[literal] & targets[target]]
        for literal in literals.keys() - exact
    }
    matched = {}

    def assign(literal, visited):
        for target in candidates[literal]:
            if target in visited:
                continue
            visited.add(target)
            if target not in matched or assign(matched[target], visited):
                matched[target] = literal
                return True
        return False

    for literal in candidates:
        assign(literal, set())
    return len(matched)


def parse_question_answer_file(file_path, include_tokens=False, *, missing_as_none=False):
    """Read Q/R/A sections, excluding prompts and other tagged sections."""
    records = []
    record = None
    section = None
    with open(file_path, encoding='utf-8') as source:
        for line in source:
            line = line.rstrip('\r\n')
            if line.startswith('<Q>'):
                if record is not None:
                    records.append(record)
                record = {'Q': [], 'R': [], 'A': [], 'T': []}
                section = 'Q'
                record[section].append(line[3:])
            elif line.startswith(('<R>', '<A>', '<T>')):
                section = line[1]
                if record is not None:
                    record[section].append(line[3:])
            elif line.startswith('<'):
                section = None
            elif record is not None and section is not None:
                record[section].append(line)
    if record is not None:
        records.append(record)
    return [
        tuple(None if missing_as_none and not record[key] else '\n'.join(record[key]).strip()
              for key in ('Q', 'A', 'R'))
        + ((parse_token_lines(record['T']),) if include_tokens else ())
        for record in records
    ]


def extract_literals(answer):
    """Find a JSON object despite surrounding prose or Markdown fences."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(answer):
        if char != '{':
            continue
        try:
            value, _ = decoder.raw_decode(answer, index)
        except json.JSONDecodeError:
            continue
        except RecursionError as exc:
            raise ValueError('JSON nesting exceeds the decoder limit') from exc
        if not isinstance(value, dict) or 'literals' not in value:
            continue
        literals = value['literals']
        if not isinstance(literals, list) or any(
            not isinstance(item, str) for item in literals
        ):
            raise ValueError('literals must be a list of strings')
        return literals
    raise ValueError('No JSON object containing literals found')


def rate_answers(answer, reference):
    items = extract_literals(answer)
    references = reference.split('|')
    targets = literal_groups(references)

    if len(items) >= 2:
        joined = ''.join(items)
        for transform in (normalize_without_accents, normalize):
            first = transform(items[0])
            combined = transform(joined)
            if first and len(first) < len(combined) and first in combined:
                if any(combined == transform(target) for target in references):
                    return 1 / len(targets), 1

    literals = literal_groups(items)
    exact = literals.keys() & targets.keys()
    hits = len(exact) + count_fallback_hits(literals, targets, exact)
    recall = hits / len(targets) if targets else 0
    precision = hits / len(literals) if literals else 0
    return recall, precision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-filename1', required=True, help='Input Q/R/A file')
    parser.add_argument('-resultfile', default='rateresults.txt', help='Output TSV file')
    args = parser.parse_args()
    records = parse_question_answer_file(args.filename1, include_tokens=True)
    with open(args.resultfile, 'w', encoding='utf-8', newline='') as output:
        writer = csv.writer(output, delimiter='\t')
        writer.writerow(['Recall', 'Precision', *RESOURCE_FIELDS, 'Pregunta'])
        for question, answer, reference, resources in records:
            try:
                recall, precision = rate_answers(answer, reference)
            except ValueError:
                recall = precision = 'ERROR'
            writer.writerow([recall, precision, *resources, question])


if __name__ == '__main__':
    main()
