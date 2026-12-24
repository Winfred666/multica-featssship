"""Run MAIN's local Reviewer driver against the submitted solution directory."""
from pathlib import Path
import subprocess
import tempfile

from exp_layout import PATHS, driver_command, link_benchmarks
from featssship import git
from project_python import check_python, main_root


def evaluate(context):
    state, binding = context['state'], context['binding']
    worktree = Path(state['worktree'])
    repo = main_root(worktree)
    try:
        env = check_python(repo, binding)
    except ValueError as error:
        raise context['error']('benchmark_setup', str(error)) from None
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for revision, path in ((state['base'], PATHS['scripts']['common']), (state['commit'], binding['scope'])):
                git(worktree, '--no-replace-objects', '--literal-pathspecs', '--work-tree', directory,
                    'restore', '--source', revision, '--worktree', '--', path)
            solution = root / binding['scope']
            for link in solution.rglob('*'):
                if link.is_symlink():
                    link.resolve().relative_to(solution)
            link_benchmarks(worktree, root)
            command = driver_command(repo, root / binding['experiment']['test_entry'])
            result = subprocess.run([*command, solution], cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, RuntimeError):
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.',
                               'If repair is impossible or this was the retry, stop and report the exact setup error. '
                               'Otherwise attempt one setup repair without changing rules, data or solution and retry '
                               'measure once on the same commit. Never loop, wait silently, invent scores or disclose '
                               'private inputs or logs.') from None
    return result.returncode == 0
