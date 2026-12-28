"""Install and enforce the shared EXP layout."""
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from exp_sandbox import DATA, EXP_SOLUTION, bubblewrap
from project_python import check_python, main_root, python, uses_python, uv_project
from featssship import active_pair, cli, config_ref, exclude_local, git, ignore_directory_link, ignored, read_config, run

REV = 'benchmark/scripts/rev/'
DEV = 'benchmark/scripts/dev/'
SCRIPTS = ('benchmark_rev', 'benchmark_dev')
LOCAL = (DATA, REV.rstrip('/'), 'benchmark/results/rev')
TRACKED = {Path(EXP_SOLUTION), Path(DEV)}
FOLDERS = TRACKED | set(map(Path, LOCAL)) | {Path(DATA) / part for part in ('dev', 'common', 'rev')}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
MAP = 'bench_solution_maps.json'
DEFAULT_MAX_ATTEMPTS = 5
EXP_PROMPT = (f'For each EXP issue, copy its chosen {MAP} row (benchmark_rev, benchmark_dev, solution) into experiment. '
              f'Optional issues[].experiment.max_attempts limits scored misses (positive integer, default {DEFAULT_MAX_ATTEMPTS}). '
              'Rows may differ within one batch. One confirmation covers the batch. '
              'Write the research goal, deliverable and shared disqualifiers in request. '
              'Use the questions list for the exact gate, prohibited shortcuts and authorized panels, controls and budgets. '
              'Keep Reviewer scoring instructions out of request. Leave standard workflow guidance to the templates. '
              'Dispatch derives each variant path from its name and checks both scripts offline with BENCH_DEBUG=1. Developer starts first. '
              'After benchmark_dev passes, the callback runs benchmark_rev privately. Reviewer starts on pass or exhausted attempts. Only a human can approve EXP integration.')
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
        raise ValueError(f'{MAP} must be a nonempty list of EXP rows.')
    main = main_root(repo)
    result = {}
    for number, row in enumerate(rows, 1):
        label = f'{MAP} row {number}'
        if not isinstance(row, dict) or row.keys() != {*SCRIPTS, 'solution'}:
            raise ValueError(f'{label} needs exactly benchmark_rev, benchmark_dev and solution.')
        for field, value in row.items():
            if not isinstance(value, str) or not value.strip() or '\0' in value or '..' in Path(value).parts:
                raise ValueError(f'{label}: invalid {field} path.')
        rev, dev, solution = (Path(row[field]) for field in (*SCRIPTS, 'solution'))
        if Path(REV) not in rev.parents or not ignored(main, rev):
            raise ValueError(f'{label}: benchmark_rev must name an ignored Reviewer entry in {REV}.')
        mode = git(repo, '--no-replace-objects', 'ls-tree', '--format=%(objectmode)', base, '--',
                   ':(literal)' + str(dev)) if Path(DEV) in dev.parents else None
        if mode != '100755':
            raise ValueError(f'{label}: benchmark_dev must name a tracked executable in {DEV} at {base}.')
        if Path(EXP_SOLUTION) not in solution.parents:
            raise ValueError(f'{label}: solution must name a directory under {EXP_SOLUTION}.')
        pair = dict(benchmark_rev=row['benchmark_rev'], benchmark_dev=row['benchmark_dev'], args=[row['solution']])
        key = row_key(pair)
        if key in result:
            raise ValueError(f'{label}: duplicate EXP row {key}.')
        result[key] = pair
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


def row_key(settings):
    args = settings['args']
    if not args or not args[0] or not all(settings.get(k) for k in SCRIPTS):
        raise ValueError(f'Choose a {MAP} row with benchmark_rev, benchmark_dev and solution for this EXP issue.')
    return settings['benchmark_rev'], settings['benchmark_dev'], args[0].rstrip('/')


def declared_pair(repo, base, settings):
    key = row_key(settings)
    pair = pairs(repo, base).get(key)
    if not pair:
        raise ValueError(f'Undeclared EXP row {key} in {base}:{MAP}. Choose one row and retry.')
    pair['args'].extend(settings['args'][1:])
    return pair


def benchmark_env(root, env):
    return dict(env if env is not None else os.environ, PYTHONPATH=os.pathsep.join(map(str, (root / 'benchmark', root))))


def bench_data(root, role, entry):
    script = Path(entry).relative_to(DEV if role == 'dev' else REV)
    name = script.parts[0] if script.parent.parts else script.stem
    return str(root / DATA / role / name)


def run_pair(worktree, base, pair, scope, *, commit=None, mode='debug'):
    """Stage once. Run both offline probes, the public gate or Reviewer scoring."""
    if commit:
        declared_pair(worktree, commit, pair)
    main = main_root(worktree)
    baseline, *extra = pair['args']
    debug = mode == 'debug'
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        try:
            solution = restore_experiment(worktree, root, base, scope, commit=commit,
                                          baseline=None if commit else baseline)
        except (OSError, RuntimeError) as error:
            raise ValueError(f'Cannot stage EXP {scope}: {error}') from None
        env = benchmark_env(root, check_python(main) if uv_project(main) else None)
        timeout = None
        if debug:
            env['BENCH_DEBUG'] = '1'
            timeout = float(env.get('BENCH_DEBUG_TIMEOUT', '15'))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError('Set BENCH_DEBUG_TIMEOUT to positive seconds.')
        else:
            env.pop('BENCH_DEBUG', None)
        failures = []
        for role in ('dev', 'rev') if debug else (mode,):
            entry = pair['benchmark_' + role]
            label = f'EXP {entry} on {scope}'
            hint = 'Correct the committed variant and retry the public check.'
            if debug:
                label = f'Automatic offline BENCH_DEBUG=1 connectivity check (not scoring): {label}'
                hint = 'Check the local debug case with the absolute solution path as argv[1].'
            command = [root / entry, solution, *extra]
            env['BENCH_DATA'] = bench_data(root, role, entry)
            script_env = env
            if role == 'dev':
                script_env = {k: env[k] for k in ('HOME', 'PATH', 'LANG', 'PYTHONPATH', 'VIRTUAL_ENV',
                                                  'BENCH_DATA', 'BENCH_DEBUG') if k in env}
                sandbox = bubblewrap(main, root, scope)
                if debug:
                    sandbox.extend(['--unshare-net', '--ro-bind', solution, solution])
                command = [*sandbox, '--', *command]
            elif debug:
                if not (root / entry).is_file() or not os.access(root / entry, os.X_OK):
                    action = 'Grant execute permission to' if (root / entry).is_file() else 'Restore'
                    raise ValueError(f'{label}. {action} the mapped ignored Reviewer executable in the project checkout.')
                command = ['bwrap', '--unshare-net', '--bind', '/', '/', '--', *command]
            try:
                result = subprocess.run(command, cwd=root, env=script_env, timeout=timeout, stdout=subprocess.DEVNULL,
                                        stderr=None if mode == 'rev' else subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                failures.append(f'{label} timed out after {timeout:g}s. {hint}')
            except OSError as error:
                raise ValueError(f'{label}: {error}') from None
            else:
                if mode == 'rev':
                    return result.returncode
                if result.returncode:
                    failures.append(f'{label} exited {result.returncode} (expected 0). {hint}')
        if failures:
            raise ValueError('\n'.join(failures))
        return 0


def check_pairs(repo, commit, issue, binding=None):
    """Check every declared row against the revision awaiting approval or publication."""
    if not installed_exp(repo, issue):
        return
    failures = []
    rows = pairs(repo, commit)
    if binding and binding.get('type') == 'exp':
        selected = binding['experiment']
        key = row_key(selected)
        if key not in rows:
            raise ValueError(f'Undeclared EXP row {key} in {commit}:{MAP}.')
        rows[key]['args'] = [binding['scope'], *selected['args'][1:]]
    for pair in rows.values():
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
    scripts = {k: selection.get(k, '') for k in SCRIPTS}
    args = [selection['solution']] if 'solution' in selection else selection.get('args', [])
    if (not all(isinstance(v, str) for v in scripts.values()) or not isinstance(args, list)
            or not all(isinstance(arg, str) and '\0' not in arg for arg in args)):
        raise ValueError(f'Choose a {MAP} row with benchmark_rev, benchmark_dev and solution paths.')
    checks = ('pipeline', 'require_pipeline', 'visual_attachment', 'require_visual', 'baseline_score')
    experiment = {k: v for k, v in selected.get('experiment', {}).items() if k in checks}
    experiment.update(scripts, args=args)
    if 'max_attempts' in selection:
        experiment['max_attempts'] = selection['max_attempts']
    return dict(experiment=experiment, scope=variant_scope(experiment, config.get('name')))


def public_checks(config, worktree):
    repo = main_root()
    needs_python = uses_python(repo, config)
    executable, mode = (python(repo), '--public-python') if needs_python else (sys.executable, '--public')
    launch = shlex.join([executable, '-E', str(Path(__file__).resolve()), mode, config['scope']])
    pair = config['experiment']
    entry = pair['benchmark_dev']
    command = shlex.join(['env', '-u', 'BENCH_DEBUG', 'BENCH_DATA=' + bench_data(worktree, 'dev', entry),
                          entry, str(worktree / config['scope']), *pair['args'][1:]])
    return (f'From the worktree root run Developer commands with `{launch} COMMAND ...`. '
            f'Run the easy public check with `{launch} {command}`. '
            'candidate_ready repeats it on the committed variant. On failure, fix it and retry the same question.')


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
