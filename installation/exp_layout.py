"""Install EXP defaults. For a pre-EXP installer, filter its update patch through this file first."""
import json
from pathlib import Path
import sys

from featssship import EXP_INPUTS, EXP_SCRIPTS, EXP_SOLUTION, git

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
FOLDERS = {Path(p) for p in [PATHS['solution'], *POLICY['read_only_paths'], *POLICY['deny_paths']]}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
TEMPLATE = 'featssship.exp.json'


def defaults(config):
    directions = [d for d in config.get('directions', []) if d.get('type') == 'exp']
    if not directions:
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


def check_template(source, content, templates):
    try:
        document = json.loads(content)
        for item in document['issues']:
            item['experiment'].update(EXP_INPUTS)
        if document in templates:
            return
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError(f'Restore the default EXP template at {source}.')


def layout(repo, config, *, create=False):
    templates = defaults(config)
    if not templates:
        return
    head = git(repo, 'rev-parse', '--revs-only', 'HEAD')
    entries = git(repo, 'ls-tree', '-t', '-z', '--format=%(path) %(objectmode)',
                  head, '--', *DIRECTORIES, TEMPLATE) if head else ''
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
    if path.is_symlink() or (path.exists() or TEMPLATE in tracked) and not path.is_file():
        raise ValueError(f'EXP requires a regular file at {path}.')
    if path.exists():
        check_template(path, path.read_bytes(), templates)
    if TEMPLATE in tracked:
        if tracked[TEMPLATE] not in ('100644', '100755'):
            raise ValueError(f'EXP requires a regular file at HEAD:{TEMPLATE}.')
        check_template('HEAD:' + TEMPLATE, git(repo, 'cat-file', 'blob', head + ':' + TEMPLATE), templates)
    else:
        files[path] = json.dumps(templates[0], indent=2) + '\n'
    if not files:
        return
    if changes := git(repo, 'diff', '--name-only', '--', *files):
        raise ValueError('Preserve pending EXP layout edits before installing: ' + changes)
    if not create:
        return
    for path, content in files.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x') as output:
                output.write(content)
    git(repo, 'add', '--force', '--', *files)
    git(repo, 'commit', '--only', '-m', 'chore: initialize EXP layout', '--', *files)


if __name__ == '__main__':
    patch = json.load(sys.stdin)
    defaults(patch)
    print(json.dumps(patch))
