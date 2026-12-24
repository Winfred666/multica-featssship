"""Use the target MAIN checkout's locked Python from every worktree."""
import os
from pathlib import Path
import subprocess
import sys


def main_root(worktree=None):
    from featssship import git
    package = Path(__file__).resolve().parent
    root = worktree or (package if package.parent.name == 'skills' else Path.cwd())
    return Path(git(root, 'worktree', 'list', '--porcelain', '-z').split('\0', 1)[0].removeprefix('worktree '))


def python(repo):
    return str(repo / '.venv/bin/python')


def python_script(path):
    if path.suffix == '.py':
        return True
    if not path.is_file():
        return False
    with path.open('rb') as script:
        line = script.readline(256)
    return line.startswith(b'#!') and any(
        os.path.basename(arg).rstrip(b'.0123456789') == b'python' for arg in line[2:].split())


def uses_python(repo, config):
    return config.get('tech_stack') == 'python' or any(
        python_script(repo / entry) for item in (config, *config.get('directions', []))
        if (entry := item.get('experiment', {}).get('test_entry')))


def runtime(repo, config):
    return python(repo) if uses_python(repo, config) else sys.executable


def detect_stack(repo):
    for name, stack in (('uv.lock', 'python'), ('package.json', 'node'),
                        ('pyproject.toml', 'python'), ('requirements.txt', 'python')):
        if (repo / name).is_file():
            return stack
    return 'python' if any(path.is_file() for path in repo.glob('*.py')) else 'other'


def check_python(repo, config=None):
    if config is not None and not uses_python(repo, config):
        return None
    venv = repo / '.venv'
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE')}
    env.update(VIRTUAL_ENV=str(venv), PATH=str(venv / 'bin') + os.pathsep + env['PATH'])
    try:
        if not (repo / 'uv.lock').is_file() or not (venv / 'pyvenv.cfg').is_file() or not os.access(python(repo), os.X_OK):
            raise ValueError
        subprocess.run(['uv', 'sync', '--check', '--locked', '--offline', '--no-python-downloads', '--python', python(repo)],
                       cwd=repo, env=dict(env, UV_PROJECT_ENVIRONMENT=str(venv)), capture_output=True, check=True)
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise ValueError(f'Incomplete project Python setup. In {repo}, run uv lock && uv sync --locked.') from None
    return env
