"""Install and enforce the shared EXP layout."""
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from project_python import check_python, main_root, python, uses_python, uv_project
from featssship import active_pair, cli, config_ref, exclude_local, git, ignore_directory_link, ignored, read_config, run

EXP_SCRIPTS = 'benchmark/scripts/rev/'
EXP_SOLUTION = 'solution/'
DATA = 'benchmark/data'
LOCAL = (DATA, EXP_SCRIPTS.rstrip('/'), 'benchmark/results/rev')
TRACKED = {Path(EXP_SOLUTION), Path('benchmark/scripts/dev')}
FOLDERS = TRACKED | set(map(Path, LOCAL)) | {Path(DATA) / part for part in ('dev', 'common', 'rev')}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
MAP = 'bench_solution_maps.json'
EXP_PROMPT = (f'For each EXP issue, copy its chosen {MAP} row (benchmark and solution) into experiment. '
              'Rows may differ within one batch. One confirmation covers the batch. '
              'Dispatch derives each variant path from its name and checks connectivity offline with BENCH_DEBUG=1. '
              'Reviewer owns scoring. Only a human can approve EXP integration.')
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


def public_path(path):
    return path.is_relative_to('benchmark') and '..' not in path.parts and not any(path.is_relative_to(p) for p in LOCAL)


def restore_experiment(worktree, root, base, scope, *, commit=None, baseline=None):
    """Stage the public base and just the baseline or submitted variant."""
    def restore(tree, *paths):
        run('git', '--no-replace-objects', '--work-tree', root, 'restore', '--worktree', '--source', tree, '--', *paths,
            cwd=worktree, env=dict(os.environ, GIT_INDEX_FILE=str(root / '.index')))
    restore(base, 'benchmark/', *(':(exclude)' + path for path in LOCAL))
    source = Path(baseline or scope)
    restore(commit or base, ':(literal)' + str(source))
    solution = root / scope
    if source != Path(scope):
        (root / source).rename(solution)
    for directory in (root / 'benchmark', solution):
        if not directory.is_dir() or directory.resolve() != directory:
            raise ValueError('Expected a real directory at ' + str(directory))
        for link in directory.rglob('*'):
            if link.is_symlink():
                target = link.resolve()
                if directory == solution:
                    target.relative_to(solution)
                elif not public_path(target.relative_to(root)):
                    raise ValueError(f'Expected a public benchmark target for {link.relative_to(root)}.')
    link_benchmarks(worktree, root)
    return solution


def pairs(repo, base):
    try:
        rows = json.loads(git(repo, '--no-replace-objects', 'cat-file', 'blob', f'{base}:{MAP}'))
    except ValueError as error:
        raise ValueError(f'{MAP}: {error}') from None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'{MAP} must be a nonempty list of benchmark and solution pairs.')
    main = main_root(repo)
    result = {}
    for number, row in enumerate(rows, 1):
        label = f'{MAP} row {number}'
        if not isinstance(row, dict) or row.keys() != {'benchmark', 'solution'}:
            raise ValueError(f'{label} needs exactly benchmark and solution.')
        for field, value in row.items():
            if not isinstance(value, str) or not value.strip() or '\0' in value or '..' in Path(value).parts:
                raise ValueError(f'{label}: invalid {field} path.')
        benchmark, solution = Path(row['benchmark']), Path(row['solution'])
        if Path(EXP_SCRIPTS) not in benchmark.parents or not ignored(main, benchmark):
            raise ValueError(f'{label}: benchmark must name an ignored Reviewer entry in {EXP_SCRIPTS}.')
        if Path(EXP_SOLUTION) not in solution.parents:
            raise ValueError(f'{label}: solution must name a directory under {EXP_SOLUTION}.')
        key = row['benchmark'], row['solution'].rstrip('/')
        if key in result:
            raise ValueError(f'{label}: duplicate pair {key}.')
        result[key] = dict(benchmark=row['benchmark'], args=[row['solution']])
    return result


def installed_exp(repo, issue):
    """Follow the active MAIN's installer attachment, even for an older batch."""
    if not (project := issue.get('project_id')):
        return False
    path = active_pair(main_root(repo), project)
    main_id = json.loads(path.read_text())['main']
    main = issue if issue['id'] == main_id else cli('issue', 'get', main_id)
    return enabled(read_config(config_ref(main)))


def select_pair(repo, base, settings, issue):
    if not installed_exp(repo, issue):
        raise ValueError('Enable EXP in the installed project configuration before selecting a benchmark.')
    return declared_pair(repo, base, settings)


def declared_pair(repo, base, settings):
    args = settings['args']
    if not args or not args[0]:
        raise ValueError(f'Choose a {MAP} row for this EXP issue.')
    key = settings['benchmark'], args[0].rstrip('/')
    pair = pairs(repo, base).get(key)
    if not pair:
        raise ValueError(f'Undeclared EXP pair {key} in {base}:{MAP}. Choose one row and retry.')
    pair['args'].extend(args[1:])
    return pair


def benchmark_env(root, env):
    return dict(env if env is not None else os.environ, PYTHONPATH=os.pathsep.join(map(str, (root / 'benchmark', root))))


def run_pair(worktree, base, pair, scope, *, commit=None, debug=True):
    if commit:
        declared_pair(worktree, commit, pair)
    entry = pair['benchmark']
    label = f'EXP {entry} on {scope}'
    if debug:
        label = f'Automatic offline BENCH_DEBUG=1 connectivity check (not scoring): {label}'
    hint = 'Check the local debug case with the absolute solution path as argv[1].'
    root = None
    try:
        main = main_root(worktree)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline, *extra = pair['args']
            solution = restore_experiment(worktree, root, base, scope, commit=commit,
                                          baseline=None if commit else baseline)
            env = benchmark_env(root, check_python(main) if uv_project(main) else None)
            benchmark = Path(entry).relative_to(EXP_SCRIPTS)
            name = benchmark.parts[0] if benchmark.parent.parts else benchmark.stem
            env['BENCH_DATA'] = str(root / DATA / 'rev' / name)
            timeout = None
            if debug:
                env['BENCH_DEBUG'] = '1'
                timeout = float(env.get('BENCH_DEBUG_TIMEOUT', '15'))
                if not math.isfinite(timeout) or timeout <= 0:
                    raise ValueError('Set BENCH_DEBUG_TIMEOUT to positive seconds.')
            else:
                env.pop('BENCH_DEBUG', None)
            result = subprocess.run([root / entry, solution, *extra], cwd=root, env=env, timeout=timeout,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL if debug else None)
    except subprocess.TimeoutExpired:
        raise ValueError(f'{label} timed out after {timeout:g}s. {hint}') from None
    except (ValueError, OSError, RuntimeError) as error:
        if debug and root and isinstance(error, OSError) and str(error.filename) == str(root / entry):
            action = 'Grant execute permission to' if isinstance(error, PermissionError) else 'Restore'
            error = f'{error.strerror}. {action} the mapped ignored Reviewer executable in the project checkout.'
        raise ValueError(f'{label}: {error}') from None
    if debug and result.returncode:
        raise ValueError(f'{label} exited {result.returncode} (expected 0). {hint}')
    return result.returncode


def check_pairs(repo, commit, issue):
    """Check every declared pair against the revision awaiting approval or publication."""
    if not installed_exp(repo, issue):
        return
    failures = []
    for pair in pairs(repo, commit).values():
        try:
            run_pair(repo, commit, pair, pair['args'][0])
        except ValueError as error:
            failures.append(str(error))
    if failures:
        raise ValueError('\n'.join([*failures, 'After repair, retry approval.']))


def variant_scope(experiment, name):
    solution = experiment['args'][0] if experiment['args'] else ''
    return str(Path(solution).with_name(name)) + '/' if solution and name else solution


def resolve(selected, config):
    selection = config.get('experiment', {})
    benchmark = selection.get('benchmark', '')
    args = [selection['solution']] if 'solution' in selection else selection.get('args', [])
    if (not isinstance(benchmark, str) or not isinstance(args, list)
            or not all(isinstance(arg, str) and '\0' not in arg for arg in args)):
        raise ValueError(f'Choose a {MAP} row with benchmark and solution paths.')
    checks = ('pipeline', 'require_pipeline', 'visual_attachment', 'require_visual', 'baseline_score')
    experiment = {k: v for k, v in selected.get('experiment', {}).items() if k in checks}
    experiment.update(benchmark=benchmark, args=args)
    return dict(experiment=experiment, scope=variant_scope(experiment, config.get('name')))


def public_checks(config):
    repo = main_root()
    needs_python = uses_python(repo, config)
    executable, mode = (python(repo), '--public-python') if needs_python else (sys.executable, '--public')
    launch = shlex.join([executable, '-E', str(Path(__file__).resolve()), mode, config['scope']])
    return f'From the worktree root run Developer commands with `{launch} COMMAND ...`. Reviewer checks the submitted variant.'


def reviewer_dirs(roots):
    """Mask real directories so symlinks cannot expose the same files elsewhere."""
    pending = [root for root in roots if root.is_dir()]
    seen = set()
    while pending:
        directory = pending.pop()
        if directory in seen:
            continue
        seen.add(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name == 'rev' and entry.is_dir():
                    yield Path(entry.path).resolve(strict=True)
                elif entry.is_symlink():
                    target = Path(entry.path).resolve()
                    if 'rev' in target.parts:
                        yield from (p for p in (target, *target.parents) if p.name == 'rev' and p.is_dir())
                    elif target.is_dir():
                        pending.append(target)
                elif entry.name != '.git' and entry.is_dir():
                    pending.append(Path(entry.path))


def bubblewrap(main, root, scope):
    """Mask solutions in each checkout, then expose only the selected variant."""
    solution = root / scope
    if (not solution.is_relative_to(root / EXP_SOLUTION) or solution == root / EXP_SOLUTION or 'rev' in Path(scope).parts
            or not solution.is_dir() or solution.resolve() != solution):
        raise ValueError('Select a real variant directory under solution/.')
    args = ['bwrap', '--die-with-parent', '--unshare-user', '--unshare-pid', '--cap-drop', 'ALL',
            '--bind', '/', '/', '--proc', '/proc', '--dev', '/dev']
    rows = git(main, 'worktree', 'list', '--porcelain', '-z').split('\0')
    trees = {Path(row.removeprefix('worktree ')) for row in rows if row.startswith('worktree ')} | {root}
    data = {(tree / DATA).resolve() for tree in trees if (tree / DATA).is_dir()}
    for path in data:
        args.extend(['--ro-bind', path, path])
    for tree in trees:
        folder = tree / EXP_SOLUTION
        if folder.is_dir():
            args.extend(['--tmpfs', folder])
            if tree == root:
                args.extend(['--bind', solution, solution])
            args.extend(['--remount-ro', folder])
    for path in sorted(set(reviewer_dirs(trees | data)), reverse=True):
        if not path.is_relative_to(solution) and any(path.is_relative_to(tree / EXP_SOLUTION) for tree in trees):
            continue
        args.extend(['--tmpfs', path, '--remount-ro', path])
    return args


def public(scope, command, *, require_python):
    main = main_root()
    root = Path(git(Path.cwd(), 'rev-parse', '--show-toplevel'))
    env = benchmark_env(root, check_python(main) if require_python else None)
    os.execvpe('bwrap', [*bubblewrap(main, root, scope), '--', *command], env)


def enabled(config):
    return config.get('exp_enabled') is True


def defaults(config):
    config.pop('sandbox', None)
    if any(d.get('type') == 'exp' for d in config.get('directions', [])):
        config['exp_enabled'] = True
    else:
        config.pop('exp_enabled', None)


def layout(repo, config, *, create=False):
    if not enabled(config):
        return
    old = 'featssship.exp.json'
    head = git(repo, 'rev-parse', '--revs-only', 'HEAD')
    entries = git(repo, 'ls-tree', '-t', '-z', '--format=%(path) %(objectmode)',
                  head, '--', *DIRECTORIES, MAP, old) if head else ''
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
    path = repo / MAP
    if (path.is_symlink() or tracked.get(MAP, '100644') not in ('100644', '100755')
            or (path.exists() or MAP in tracked) and not path.is_file()):
        raise ValueError(f'EXP requires a regular file at {path}.')
    if MAP not in tracked:
        files[path] = '[]\n'
    paths = list(files)
    if old in tracked:
        paths.append(old)
    if paths and (changes := git(repo, 'status', '--porcelain', '--untracked-files=no', '--', *paths)):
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
        if not path.exists():
            path.write_text(content)
    if files:
        git(repo, 'add', '--force', '--', *files)
    if old in tracked:
        git(repo, 'rm', '--', old)
    if untrack:
        git(repo, 'rm', '-r', '--cached', '--ignore-unmatch', '--', *LOCAL)
        git(repo, 'commit', '-m', SUBJECT)
    elif paths:
        git(repo, 'commit', '--only', '-m', SUBJECT, '--', *paths)


if __name__ == '__main__' and sys.argv[1:2] in (['--public'], ['--public-python']):
    public(sys.argv[2], sys.argv[3:], require_python=sys.argv[1] == '--public-python')
