"""Select the documentation direction and retain the routing of pinned batches."""
import re

LEGACY_SCOPE = 'Explicitly requested Markdown documentation anywhere in the repository.'
DOCS_SCOPE = 'Explicitly requested documentation in any format, including .md and .markdown anywhere in the repository.'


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
