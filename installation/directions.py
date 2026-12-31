"""Installer directions and routing for pinned batches."""
import re
from pathlib import Path

ANCHOR = Path('benchmark/result/dev/bench_anchor/anchor.json')
ANCHOR_GUIDE = Path('.agents/skills/multica-featssship-installation/delegation/bench-anchor/SKILL.md')
LEGACY_SCOPE = 'Explicitly requested Markdown documentation anywhere in the repository.'
DOCS_SCOPE = 'Explicitly requested documentation in any format, including .md and .markdown anywhere in the repository.'


def with_bench_anchor(directions):
    for direction in directions:
        if direction.get('name') == 'bench_anchor':
            if direction.get('type', 'dev') != 'dev':
                raise ValueError('bench_anchor must be a DEV direction.')
            return directions
    return [*directions, {
        'name': 'bench_anchor', 'type': 'dev', 'branch_prefix': 'feat/bench_anchor',
        'scope': (f'Follow the bench_anchor setup in MAIN’s `{ANCHOR_GUIDE}`. '
                  f'Save the ignored public anchor at `{ANCHOR}` in the MAIN checkout.'),
        'test_command': 'git diff --check',
        'questions': ['Does the public anchor reproduce the matched ground truth and baseline with Variant blank?'],
    }]


def docs_direction(directions):
    marked = [d['name'] for d in directions if d.get('type', 'dev') == 'dev' and d.get('is_docs') is True]
    if marked:
        return 'docs' if 'docs' in marked else marked[0]
    names = {d.get('name') for d in directions}
    name, suffix = ('docs' if 'docs' not in names else 'docs-dev'), 2
    while name in names:
        name, suffix = f'docs-dev-{suffix}', suffix + 1
    return name


def default_docs(name, scope=DOCS_SCOPE):
    return {
        'name': name, 'type': 'dev', 'is_docs': True, 'branch_prefix': 'feat/' + name,
        'scope': scope, 'test_command': 'git diff --check',
        'questions': ['Is every documentation change requested? Are READMEs brief entry points linking to detailed docs?'],
    }


def generated_duplicate(direction):
    name = direction.get('name', '')
    return (re.fullmatch(r'docs-dev(?:-[2-9]|-[1-9][0-9]+)?', name)
            and direction in (default_docs(name, LEGACY_SCOPE), default_docs(name)))


def with_docs(directions, *, pinned=False):
    if not directions:
        return directions
    original = next((d for d in directions if d.get('name') == 'docs' and d.get('type', 'dev') == 'dev'), None)
    if original and not pinned:
        docs = dict(original, is_docs=True)
        if docs == default_docs('docs', LEGACY_SCOPE):
            docs['scope'] = DOCS_SCOPE
        return [docs if d is original else d for d in directions if not generated_duplicate(d)]
    name = docs_direction(directions)
    if any(d.get('name') == name for d in directions):
        return directions
    return [*directions, default_docs(name, LEGACY_SCOPE if pinned else DOCS_SCOPE)]
