"""Developer explanations for the largest changes in a committed diff."""
import json

from featssship import git

CHANGES_GUIDANCE = 'Map the three largest changed paths to behavior summaries in --changes JSON.'


def parse_changes(value):
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError('Supply --changes as a JSON object mapping changed file paths to behavior explanations, not prose.') from error


def diff_table(repo, base, head, changes, link=''):
    rows = [line.split('\t', 2) for line in git(repo, 'diff', '--numstat', base, head).splitlines()]
    sizes = [(int(added) if added != '-' else 0, int(deleted) if deleted != '-' else 0, path)
             for added, deleted, path in rows]
    totals = f'+{sum(a for a, _, _ in sizes)} / -{sum(d for _, d, _ in sizes)} lines across {len(rows)} files'
    totals += link
    largest = sorted(sizes, key=lambda row: row[0] + row[1], reverse=True)[:3]
    if not isinstance(changes, dict) or any(not isinstance(changes.get(path), str) or not changes[path].strip() for _, _, path in largest):
        raise ValueError('Supply --changes as a JSON object mapping each of the three largest changed paths to its behavior explanation.')
    table = ['| File | Added / deleted | Change |', '| --- | --- | --- |']
    table += [f"| `{path}` | +{added} / -{deleted} | {changes[path].replace('|', chr(92) + '|').replace(chr(10), ' ')} |"
              for added, deleted, path in largest]
    return totals + ('\n\n' + '\n'.join(table) if rows else '')
