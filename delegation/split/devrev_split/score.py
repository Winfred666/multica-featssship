"""Run the pinned Reviewer driver against the submitted solution directory."""
import os
from pathlib import Path
import subprocess
import tempfile

from exp_layout import COMMON


def evaluate(context):
    state, binding = context['state'], context['binding']
    entry = binding['experiment']['test_entry']

    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', '--literal-pathspecs', '-C', state['worktree'], *args],
                                       stderr=subprocess.DEVNULL)

    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script, solution = root / entry, root / binding['scope']
            solution.mkdir(parents=True)
            entries = git('ls-tree', '-rz', state['base'], '--', entry, *COMMON)
            entries += git('ls-tree', '-rz', state['commit'], '--', binding['scope'])
            links = []
            for row in entries.split(b'\0')[:-1]:
                header, name = row.split(b'\t', 1)
                mode, kind, oid = header.split()
                if kind != b'blob':
                    continue
                path = root / os.fsdecode(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                data = git('cat-file', 'blob', oid)
                if mode == b'120000':
                    path.symlink_to(os.fsdecode(data))
                    if path.is_relative_to(solution):
                        links.append(path)
                else:
                    path.write_bytes(data)
                    path.chmod(int(mode, 8) & 0o777)
            for link in links:
                link.resolve().relative_to(solution)

            script.chmod(0o700)
            command = ['python3', script] if entry.endswith('.py') else [script]
            result = subprocess.run([*command, solution], cwd='/', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError):
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.',
                               'Repair setup and retry measure on this commit without changing rules, data or solution. '
                               'If blocked, report the benchmark fault and leave review pending.') from None
    return result.returncode == 0
