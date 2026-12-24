"""Install and enforce the shared EXP layout."""
import json
import os
from pathlib import Path
import shlex
import sys

from featssship import EXP_INPUTS, EXP_SCRIPTS, EXP_SOLUTION, exclude_local, git

PATHS = {
    'solution': EXP_SOLUTION,
    'data': {'dev': 'benchmark/data/dev/', 'common': 'benchmark/data/common/', 'rev': 'benchmark/data/rev/'},
    'scripts': {'dev': 'benchmark/scripts/dev/', 'common': 'benchmark/scripts/common/', 'rev': EXP_SCRIPTS},
    'results': {'rev': 'benchmark/results/rev/'},
}
COMMON = (PATHS['data']['common'], PATHS['scripts']['common'])
POLICY = {
    'read_only_paths': [PATHS['data']['dev'], PATHS['scripts']['dev'], *COMMON],
    'deny_paths': [PATHS[k]['rev'] for k in ('data', 'scripts', 'results')],
}
FOLDERS = {Path(p) for p in [PATHS['solution'], *PATHS['data'].values(), *PATHS['scripts'].values()]}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
TEMPLATE = 'featssship.exp.json'
SUBJECT = 'chore: initialize EXP layout'


def sandbox(*sources):
    for source in sources:
        policy = source.get('sandbox', POLICY)
        if policy != POLICY and policy != dict(POLICY, read_only_paths=POLICY['read_only_paths'][:2]):
            raise ValueError('Keep the EXP Bubblewrap read-only and denied paths.')
    return {key: paths.copy() for key, paths in POLICY.items()}


def shared_paths(experiment):
    for key in ('data', 'scripts'):
        if key in experiment:
            experiment[key] = {'common': PATHS[key]['common'], **experiment[key]}


def resolve(installed, selected, config):
    experiment = {**selected.get('experiment', {}), **EXP_INPUTS, **config.get('experiment', {})}
    shared_paths(experiment)
    policy = sandbox(installed, selected, config, experiment)
    experiment.pop('sandbox', None)
    entry, template = experiment['test_entry'], experiment['solution_template']
    if not isinstance(entry, str) or not isinstance(template, str):
        raise ValueError('EXP test_entry and solution_template must be paths.')
    scope = str(Path(template).with_name(config['name'])) + '/' if template and config.get('name') else template
    command = ['python3', entry] if entry.endswith('.py') else [entry]
    return dict(experiment=experiment, scope=scope, test_command=shlex.join(command) if entry else '', sandbox=policy)


def public_checks():
    launch = shlex.join(['python3', str(Path(__file__).resolve()), '--public'])
    return f'Run public checks with `{launch} COMMAND ...`.'


def prepare_public(worktree):
    """Keep REV out of the Developer checkout, including tracked Reviewer drivers."""
    git(worktree, 'sparse-checkout', 'set', '--no-cone', '/*', *('!/' + name for name in POLICY['deny_paths']))
    for name in COMMON:
        for path in (worktree / name).rglob('*'):
            if not path.is_symlink() and path.is_file():
                path.chmod(path.stat().st_mode & ~0o222)


def public(command):
    """Launch the public role and its shells with the installed checkout policy."""
    args = ['bwrap', '--die-with-parent', '--unshare-user', '--unshare-pid', '--cap-drop', 'ALL',
            '--bind', '/', '/', '--proc', '/proc', '--dev', '/dev']
    for row in git(Path(__file__).resolve().parent, 'worktree', 'list', '--porcelain', '-z').split('\0'):
        if not row.startswith('worktree '):
            continue
        root = Path(row[9:])
        for name in POLICY['deny_paths']:
            if (path := root / name).exists():
                args.extend(['--tmpfs', path, '--remount-ro', path])
        for name in POLICY['read_only_paths']:
            if (path := root / name).exists():
                args.extend(['--ro-bind', path, path])
    os.execvp('bwrap', [*args, '--', *command])


def defaults(config):
    if not (directions := [d for d in config.get('directions', []) if d.get('type') == 'exp']):
        return []
    for settings in (config, *directions):
        experiment = settings.get('experiment', {})
        if not isinstance(experiment, dict):
            raise ValueError('EXP experiment must be an object.')
        shared_paths(experiment)
        for key, paths in PATHS.items():
            if experiment.get(key, paths) != paths:
                raise ValueError(f'EXP experiment.{key} must use {paths}.')
        for source in (settings, experiment):
            if source is config or 'sandbox' in source:
                source['sandbox'] = sandbox(source)
    return [{'issues': [dict(direction=d['name'], scope=PATHS['solution'], experiment={**PATHS, **EXP_INPUTS}, sandbox=POLICY)]}
            for d in directions]


def layout(repo, config, *, create=False):
    if not (templates := defaults(config)):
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
    if (path.is_symlink() or tracked.get(TEMPLATE, '100644') not in ('100644', '100755')
            or (path.exists() or TEMPLATE in tracked) and not path.is_file()):
        raise ValueError(f'EXP requires a regular file at {path}.')
    try:
        documents = [json.loads(path.read_bytes())] if path.exists() else []
        if TEMPLATE in tracked:
            documents.append(json.loads(git(repo, 'cat-file', 'blob', head + ':' + TEMPLATE)))
        else:
            files[path] = path.read_text() if documents else json.dumps(templates[0], indent=2) + '\n'
        for document in documents:
            for item in document['issues']:
                if item['sandbox'] != POLICY:
                    item['sandbox'] = sandbox(item)
                    shared_paths(item['experiment'])
                    files[path] = json.dumps(document, indent=2) + '\n'
                item['experiment'].update(EXP_INPUTS)
            if document not in templates:
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'Restore the default EXP template at {path}.') from None
    if files and (changes := git(repo, 'status', '--porcelain', '--untracked-files=no', '--', *files)):
        raise ValueError('Preserve pending EXP layout edits before installing: ' + changes)
    if not create:
        return
    exclude_local(repo, ['/' + PATHS['results']['rev']])
    for path, content in files.items():
        if path.name == TEMPLATE:
            path.write_text(content)
        elif not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x') as output:
                output.write(content)
    if files:
        git(repo, 'add', '--force', '--', *files)
        git(repo, 'commit', '--only', '-m', SUBJECT, '--', *files)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--public']:
        public(sys.argv[2:])
    patch = json.load(sys.stdin)
    defaults(patch)
    print(json.dumps(patch))
