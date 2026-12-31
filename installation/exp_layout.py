"""Install and enforce the shared EXP layout."""
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

from directions import ANCHOR, ANCHOR_GUIDE, with_bench_anchor
from exp_sandbox import DATA, DEV, EXP_SOLUTION, LOCAL, REV, SCRIPT_DIR, bubblewrap, link_benchmarks
from project_python import check_python, main_root, python, uses_python, uv_project
from featssship import active_pair, cli, config_ref, exclude_local, git, ignored, read_config, run

SCRIPTS = ('benchmark_rev', 'benchmark_dev')
FOLDERS = set(map(Path, (*LOCAL, REV, DEV, EXP_SOLUTION))) | {Path(DATA) / part for part in ('dev', 'common', 'rev')}
DIRECTORIES = sorted({p for folder in FOLDERS for p in (folder, *folder.parents) if p.parts})
MAP = 'bench_solution_maps.json'
DEFAULT_MAX_ATTEMPTS = 5
SUBMISSION = ('Answer the linked candidate_ready question to run benchmark_dev on your commit. '
              'Contact Reviewer only if the public checker needs repair.')
EXP_PROMPT = (f'For each EXP issue, copy its chosen {MAP} row (benchmark_rev, benchmark_dev, solution) into experiment. '
              'Set issues[].mutation_recipe once per EXP as an ordered list of {"required": true, "hint": "public step"}. '
              'Set required to false for optional techniques. Each develop round repeats the hints, so omit them from request. '
              'Only on request for a new benchmark or GT + baseline script, delegate bench_anchor once as normal DEV. '
              f'Point its request to the absolute path of `{ANCHOR_GUIDE}` in MAIN. Reuse MAIN’s ignored public `{ANCHOR}` if present. '
              f'Optional issues[].experiment.max_attempts limits scored misses (positive integer, default {DEFAULT_MAX_ATTEMPTS}). '
              'Rows may differ within one batch. One confirmation covers the batch. '
              'Write the research goal, deliverable and shared disqualifiers in request. '
              'Use the questions list for the exact gate, prohibited shortcuts and authorized panels, controls and budgets. '
              'Keep Reviewer scoring instructions out of request. Leave standard workflow guidance to the templates. '
              'Dispatch derives each variant path from its name and checks both scripts offline with BENCH_DEBUG=1. Developer starts first. '
              'Scored checks return 0 for pass, 10 for miss. DEV must pass before private REV. Reviewer wakes on REV pass, '
              'exhaustion or an unscored check. Only a human can approve EXP integration.')
SUBJECT = 'chore: initialize EXP layout'


class BenchmarkMiss(ValueError):
    """The checker completed and the candidate missed the target."""


def public_path(path):
    return path.is_relative_to('benchmark') and '..' not in path.parts and not any(path.is_relative_to(p) for p in LOCAL)


def restore_experiment(worktree, root, base, scope, *, commit=None, baseline=None):
    """Stage the public base and just the baseline or submitted variant."""
    def restore(tree, *paths):
        run('git', '--no-replace-objects', '--work-tree', root, 'restore', '--worktree', '--source', tree, '--', *paths,
            cwd=worktree, env=dict(os.environ, GIT_INDEX_FILE=str(root / '.index')))
    entries = git(worktree, '--no-replace-objects', 'ls-tree', '-z', '--name-only', base, '--', 'benchmark/', 'benchmark/results/')
    public = [':(literal)' + name for name in entries.split('\0') if public_path(Path(name))]
    (root / 'benchmark').mkdir()
    if public:
        restore(base, *public)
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


def pairs(repo, base, *, scripts=SCRIPTS):
    try:
        rows = json.loads(git(repo, '--no-replace-objects', 'cat-file', 'blob', f'{base}:{MAP}'))
    except ValueError as error:
        raise ValueError(f'{MAP}: {error}') from None
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'{MAP} must be a nonempty list of EXP rows.')
    main = main_root(repo)
    if scripts and not ignored(main, SCRIPT_DIR):
        raise ValueError(f'Keep {SCRIPT_DIR}/ Git-ignored on MAIN.')
    result = {}
    for number, row in enumerate(rows, 1):
        label = f'{MAP} row {number}'
        if not isinstance(row, dict) or row.keys() != {*SCRIPTS, 'solution'}:
            raise ValueError(f'{label} needs exactly benchmark_rev, benchmark_dev and solution.')
        for field, value in row.items():
            if not isinstance(value, str) or not value.strip() or '\0' in value or '..' in Path(value).parts:
                raise ValueError(f'{label}: invalid {field} path.')
        rev, dev, solution = (Path(row[field]) for field in (*SCRIPTS, 'solution'))
        for field, path, folder in (('benchmark_dev', dev, DEV), ('benchmark_rev', rev, REV)):
            if Path(folder) not in path.parents or (field in scripts and not ignored(main, path)):
                raise ValueError(f'{label}: {field} must name an ignored executable in {folder}/.')
            if field not in scripts:
                continue
            entry = main / path
            local = entry.is_file() and entry.resolve() == entry
            if not local or not os.access(entry, os.X_OK):
                action = 'Grant execute permission to' if local else 'Restore'
                raise ValueError(f'{label}: {action} the mapped local {field} executable {path} in the project checkout.')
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


def select_pair(repo, base, settings, issue, *, scripts=SCRIPTS):
    if not installed_exp(repo, issue):
        raise ValueError('Enable EXP in the installed project configuration before selecting a benchmark.')
    return declared_pair(repo, base, settings, scripts=scripts)


def row_key(settings):
    args = settings['args']
    if not args or not args[0] or not all(settings.get(k) for k in SCRIPTS):
        raise ValueError(f'Choose a {MAP} row with benchmark_rev, benchmark_dev and solution for this EXP issue.')
    return settings['benchmark_rev'], settings['benchmark_dev'], args[0].rstrip('/')


def declared_pair(repo, base, settings, *, scripts=SCRIPTS):
    key = row_key(settings)
    pair = pairs(repo, base, scripts=scripts).get(key)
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
        declared_pair(worktree, commit, pair, scripts=SCRIPTS if mode == 'debug' else ('benchmark_' + mode,))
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
            timeout = float(env.get('BENCH_DEBUG_TIMEOUT', '30'))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError('Set BENCH_DEBUG_TIMEOUT to positive seconds.')
        else:
            env.pop('BENCH_DEBUG', None)
        failures = []
        for role in ('dev', 'rev') if debug else (mode,):
            entry = pair['benchmark_' + role]
            label = f'EXP {entry} on {scope}'
            hint = 'Check the local debug case with the absolute solution path as argv[1].'
            if debug:
                label = f'Automatic offline BENCH_DEBUG=1 connectivity check (not scoring): {label}'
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
            try:
                result = subprocess.run(command, cwd=root, env=script_env, timeout=timeout,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                failures.append(f'{label} timed out after {timeout:g}s. {hint}')
            except OSError as error:
                raise ValueError(f'{label}: {error}') from None
            else:
                if not result.returncode:
                    continue
                if debug:
                    failures.append(f'{label} exited {result.returncode} (expected 0). {hint}')
                elif result.returncode == 10:
                    raise BenchmarkMiss(f'{label} missed the target.')
                else:
                    raise ValueError(f'{label} exited {result.returncode} without a verdict.')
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
    command = shlex.join(['env', 'BENCH_DEBUG=1', 'BENCH_DATA=' + bench_data(worktree, 'dev', entry),
                          entry, str(worktree / config['scope']), *pair['args'][1:]])
    return (f'From the worktree root run Developer commands with `{launch} COMMAND ...`. '
            f'Optional offline connectivity check (not scored): `{launch} {command}`.')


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
        config['directions'] = with_bench_anchor(config['directions'])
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
        if folder == Path(EXP_SOLUTION) and str(folder) not in tracked:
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
    exclude_local(repo, [f'/{name}' for name in (*LOCAL, ANCHOR.parent)])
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
