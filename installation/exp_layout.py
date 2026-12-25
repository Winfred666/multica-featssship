"""Install and enforce the shared EXP layout."""
import json
import os
from pathlib import Path
import shlex
import sys

from project_python import check_python, main_root, python, python_script, uses_python
from featssship import EXP_INPUTS, EXP_SCRIPTS, EXP_SOLUTION, exclude_local, git, ignore_directory_link, ignored

PATHS = {
    'solution': EXP_SOLUTION,
    'data': {'dev': 'benchmark/data/dev/', 'common': 'benchmark/data/common/', 'rev': 'benchmark/data/rev/'},
    'scripts': {'dev': 'benchmark/scripts/dev/', 'common': 'benchmark/scripts/common/', 'rev': EXP_SCRIPTS},
    'results': {'rev': 'benchmark/results/rev/'},
}
DATA = 'benchmark/data'
LOCAL = (DATA, EXP_SCRIPTS.rstrip('/'), PATHS['results']['rev'].rstrip('/'))
POLICY = {
    'type': 'bubblewrap', 'role': 'developer',
    'read_only_paths': [DATA + '/'],
    'deny_paths': [PATHS[k]['rev'] for k in ('data', 'scripts', 'results')],
}
TRACKED = {Path(name) for name in (EXP_SOLUTION, PATHS['scripts']['dev'], PATHS['scripts']['common'])}
FOLDERS = TRACKED | {Path(name) for name in (*LOCAL, *PATHS['data'].values())}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
TEMPLATE = 'featssship.exp.json'
SUBJECT = 'chore: initialize EXP layout'


def link_benchmarks(worktree, destination=None, *, dev=False):
    """Share MAIN's ignored directories with a branch or a measurement directory."""
    main = main_root(worktree)
    names = (*LOCAL, 'benchmark/result', 'result', 'data') if dev else LOCAL
    for name in names:
        source, target = main / name, (destination or worktree) / name
        if not source.is_dir() or not ignored(main, name):
            continue
        if dev:
            if target.exists() or target.is_symlink() or not ignored(worktree, name + '/'):
                continue
            ignore_directory_link(worktree, name)
        elif target.resolve() == source:
            continue
        elif target.exists() or target.is_symlink():
            raise ValueError(f'Preserve the existing {target} before linking MAIN’s benchmarks.')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(source, target_is_directory=True)


def driver_command(repo, path):
    if path.is_file() and not path.is_symlink():
        if python_script(path):
            return [python(repo), path]
        with path.open('rb') as script:
            line = script.readline()
        if line.startswith(b'#!') and line[2:].strip():
            return [*os.fsdecode(line[2:]).strip().split(maxsplit=1), path]
    raise ValueError('experiment.test_entry must be a local Python or shebang script in MAIN.')


def shared_paths(experiment):
    for key in ('data', 'scripts'):
        if key in experiment:
            experiment[key] = {'common': PATHS[key]['common'], **experiment[key]}


def resolve(selected, config):
    experiment = {**selected.get('experiment', {}), **EXP_INPUTS, **config.get('experiment', {})}
    shared_paths(experiment)
    experiment.pop('sandbox', None)
    entry, template = experiment['test_entry'], experiment['solution_template']
    if not isinstance(entry, str) or not isinstance(template, str):
        raise ValueError('EXP test_entry and solution_template must be paths.')
    scope = str(Path(template).with_name(config['name'])) + '/' if template and config.get('name') else template
    command = [entry]
    if entry and python_script((repo := main_root()) / entry):
        command.insert(0, python(repo))
    return dict(experiment=experiment, scope=scope, test_command=shlex.join(command) if entry else '', sandbox=POLICY)


def public_checks(config):
    repo = main_root()
    executable, mode = (python(repo), '--public-python') if uses_python(repo, config) else (sys.executable, '--public')
    launch = shlex.join([executable, '-E', str(Path(__file__).resolve()), mode])
    return f'Run EXP Developer commands and public checks with `{launch} COMMAND ...`.'


def public(command, *, require_python):
    """Use MAIN's real mount points so the same rules apply through branch links."""
    main = main_root()
    env = check_python(main) if require_python else os.environ
    data = (main / DATA).resolve(strict=True)
    args = ['bwrap', '--die-with-parent', '--unshare-user', '--unshare-pid', '--cap-drop', 'ALL',
            '--bind', '/', '/', '--proc', '/proc', '--dev', '/dev', '--ro-bind', data, data]
    for name in POLICY['deny_paths']:
        args.extend(['--tmpfs', (main / name).resolve(strict=True)])
    os.execvpe('bwrap', [*args, '--', *command], env)


def defaults(config):
    if not (directions := [d for d in config.get('directions', []) if d.get('type') == 'exp']):
        config.pop('sandbox', None)
        return []
    for settings in (config, *directions):
        experiment = settings.get('experiment', {})
        if not isinstance(experiment, dict):
            raise ValueError('EXP experiment must be an object.')
        shared_paths(experiment)
        for key, paths in PATHS.items():
            if experiment.get(key, paths) != paths:
                raise ValueError(f'EXP experiment.{key} must use {paths}.')
        settings.pop('sandbox', None)
        experiment.pop('sandbox', None)
    config['sandbox'] = POLICY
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
        if folder in TRACKED and str(folder) not in tracked:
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
                if item.get('sandbox') != POLICY:
                    item['sandbox'] = POLICY
                    shared_paths(item['experiment'])
                    files[path] = json.dumps(document, indent=2) + '\n'
                item['experiment'].update(EXP_INPUTS)
            if document not in templates:
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'Restore the default EXP template at {path}.') from None
    if files and (changes := git(repo, 'status', '--porcelain', '--untracked-files=no', '--', *files)):
        raise ValueError('Preserve pending EXP layout edits before installing: ' + changes)
    untrack = any(name in tracked for name in LOCAL)
    if untrack and git(repo, 'diff', '--cached', '--name-only'):
        raise ValueError('Preserve staged changes before untracking local benchmarks.')
    if not create:
        return
    exclude_local(repo, ['/' + name for name in LOCAL])
    for folder in FOLDERS:
        (repo / folder).mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        if path.name == TEMPLATE:
            path.write_text(content)
        elif not path.exists():
            with path.open('x') as output:
                output.write(content)
    if files:
        git(repo, 'add', '--force', '--', *files)
    if untrack:
        git(repo, 'rm', '-r', '--cached', '--ignore-unmatch', '--', *LOCAL)
        git(repo, 'commit', '-m', SUBJECT)
    elif files:
        git(repo, 'commit', '--only', '-m', SUBJECT, '--', *files)


if __name__ == '__main__' and sys.argv[1:2] in (['--public'], ['--public-python']):
    public(sys.argv[2:], require_python=sys.argv[1] == '--public-python')
