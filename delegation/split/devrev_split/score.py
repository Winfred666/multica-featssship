"""Run MAIN's local Reviewer driver against the submitted solution directory."""
from pathlib import Path
import subprocess
import tempfile

from exp_layout import PATHS, driver_command, link_benchmarks
from featssship import git


def evaluate(context):
    state, binding = context['state'], context['binding']
    worktree = Path(state['worktree'])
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
            command = driver_command(root / binding['experiment']['test_entry'])
            result = subprocess.run([*command, solution], cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, RuntimeError):
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.',
                               'Repair setup and retry measure on this commit without changing rules, data or solution. '
                               'If blocked, report the benchmark fault and leave review pending.') from None
    return result.returncode == 0
