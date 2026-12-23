"""Install EXP defaults. For a pre-EXP installer, filter its update patch through this file first."""
import json
from pathlib import Path
import sys

from featssship import EXP_INPUTS, EXP_SCRIPTS, EXP_SOLUTION, exclude_local, git

PATHS = {
    'solution': EXP_SOLUTION,
    'data': {'dev': 'benchmark/data/dev/', 'rev': 'benchmark/data/rev/'},
    'scripts': {'dev': 'benchmark/scripts/dev/', 'rev': EXP_SCRIPTS},
    'results': {'rev': 'benchmark/results/rev/'},
}
POLICY = {
    'read_only_paths': [PATHS[k]['dev'] for k in ('data', 'scripts')],
    'deny_paths': [PATHS[k]['rev'] for k in ('data', 'scripts', 'results')],
}
FOLDERS = {Path(p) for p in [PATHS['solution'], *PATHS['data'].values(), *PATHS['scripts'].values()]}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
TEMPLATE = 'featssship.exp.json'
SUBJECT = 'chore: initialize EXP layout'


def defaults(config):
    if not (directions := [d for d in config.get('directions', []) if d.get('type') == 'exp']):
        return []
    for settings in (config, *directions):
        experiment = settings.get('experiment', {})
        if not isinstance(experiment, dict):
            raise ValueError('EXP experiment must be an object.')
        for key, paths in PATHS.items():
            if experiment.get(key, paths) != paths:
                raise ValueError(f'EXP experiment.{key} must use {paths}.')
        if any(source.get('sandbox', POLICY) != POLICY for source in (settings, experiment)):
            raise ValueError('Keep the EXP Bubblewrap read-only and denied paths.')
    config['sandbox'] = {key: paths.copy() for key, paths in POLICY.items()}
    return [{'issues': [dict(direction=d['name'], scope=PATHS['solution'], experiment={**PATHS, **EXP_INPUTS}, sandbox=POLICY)]}
            for d in directions]


def layout(repo, config, *, create=False):
    if not (templates := defaults(config)):
        return
    head = git(repo, 'rev-parse', '--revs-only', 'HEAD')
    legacy = PATHS['results']['rev'] + '.gitkeep'
    entries = git(repo, 'ls-tree', '-t', '-z', '--format=%(path) %(objectmode)',
                  head, '--', *DIRECTORIES, TEMPLATE, legacy) if head else ''
    tracked = dict(entry.rsplit(' ', 1) for entry in entries.split('\0') if entry)
    files = {}
    for folder in DIRECTORIES:
        path = repo / folder
        if tracked.get(str(folder), '040000') != '040000':
            raise ValueError(f'Commit a directory at HEAD:{folder} before installing EXP.')
        if path.is_symlink() or (path.exists() or str(folder) in tracked) and not path.is_dir():
            raise ValueError(f'EXP requires a real directory at {path}.')
        if folder in FOLDERS and str(folder) not in tracked:
            marker = path / '.gitkeep'
            if marker.is_symlink() or marker.exists() and (not marker.is_file() or marker.stat().st_size):
                raise ValueError(f'Move the conflicting EXP placeholder {marker}.')
            files[marker] = ''
    path = repo / TEMPLATE
    if (path.is_symlink() or tracked.get(TEMPLATE, '100644') not in ('100644', '100755')
            or (path.exists() or TEMPLATE in tracked) and not path.is_file()):
        raise ValueError(f'EXP requires a regular file at {path}.')
    try:
        documents = [json.loads(path.read_bytes())] if path.exists() else []
        if TEMPLATE in tracked:
            documents.append(json.loads(git(repo, 'cat-file', 'blob', head + ':' + TEMPLATE)))
        else:
            files[path] = json.dumps(templates[0], indent=2) + '\n'
        for document in documents:
            for item in document['issues']:
                item['experiment'].update(EXP_INPUTS)
            if document not in templates:
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'Restore the default EXP template at {path}.') from None
    if files and (changes := git(repo, 'diff', '--name-only', '--', *files)):
        raise ValueError('Preserve pending EXP layout edits before installing: ' + changes)
    if not create:
        return
    exclude_local(repo, ['/' + PATHS['results']['rev']])
    for path, content in files.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x') as output:
                output.write(content)
    if (tracked.get(legacy) == '100644' and git(repo, 'cat-file', '-s', 'HEAD:' + legacy) == '0'
            and (repo / legacy).is_file() and not (repo / legacy).lstat().st_size
            and not git(repo, 'status', '--porcelain', '--', legacy)
            and git(repo, 'log', '-1', '--format=%s', '--', legacy) == SUBJECT):
        (repo / legacy).unlink()
        files[repo / legacy] = None
    if files:
        git(repo, 'add', '--force', '--', *files)
        git(repo, 'commit', '--only', '-m', SUBJECT, '--', *files)


if __name__ == '__main__':
    patch = json.load(sys.stdin)
    defaults(patch)
    print(json.dumps(patch))
