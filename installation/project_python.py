"""Select and verify project Python environments for MAIN and its worktrees."""
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main_root(worktree=None):
    from featssship import git
    package = Path(__file__).resolve().parent
    root = worktree or (package if package.parent.name == 'skills' else Path.cwd())
    return Path(git(root, 'worktree', 'list', '--porcelain', '-z').split('\0', 1)[0].removeprefix('worktree '))


def link_feature(skill, worktree):
    """Share the installed DEV runtime while keeping each child's settings local."""
    target = worktree / '.agents/skills' / skill.name
    if not target.exists():
        shutil.copytree(skill, target, ignore=shutil.ignore_patterns('*.py', '.state', '__pycache__', '.errors'))
    for script in skill.glob('*.py'):
        link = target / script.name
        if link.resolve() != script:
            link.unlink(missing_ok=True)
            link.symlink_to(script)


def python(repo):
    return str(repo / '.venv/bin/python')


def uv_project(repo):
    return (repo / 'pyproject.toml').is_file() and (repo / 'uv.lock').is_file()


def uv_environment(worktree):
    from featssship import git
    venv = worktree / '.venv'
    if venv.is_symlink():
        raise ValueError(f'Unlink {venv} before preparing a private worktree environment.')
    env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(venv), VIRTUAL_ENV=str(venv))
    common = Path(git(worktree, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    env.setdefault('UV_CACHE_DIR', str(common / 'featsship-envs/uv'))
    return env


def uses_python(repo, config):
    return config.get('tech_stack') == 'python' or config.get('type') == 'exp' and uv_project(repo)


def runtime(repo, config):
    return python(repo) if uses_python(repo, config) else sys.executable


def detect_stack(repo):
    for name, stack in (('uv.lock', 'python'), ('package.json', 'node'),
                        ('pyproject.toml', 'python'), ('requirements.txt', 'python')):
        if (repo / name).is_file():
            return stack
    return 'python' if any(path.is_file() for path in repo.glob('*.py')) else 'other'


def check_worktree_python(worktree, binding):
    if binding.get('type') == 'dev' and uv_project(worktree):
        return check_python(worktree, env=uv_environment(worktree))
    return check_python(main_root(worktree), binding)


def check_python(repo, config=None, *, env=os.environ):
    if config is not None and not uses_python(repo, config):
        return None
    venv = repo / '.venv'
    env = {k: v for k, v in env.items() if k not in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONUSERBASE')}
    env.update(VIRTUAL_ENV=str(venv), PATH=str(venv / 'bin') + os.pathsep + env['PATH'])
    try:
        if not (repo / 'uv.lock').is_file() or not (venv / 'pyvenv.cfg').is_file() or not os.access(python(repo), os.X_OK):
            raise ValueError
        subprocess.run(['uv', 'sync', '--check', '--locked', '--offline', '--no-python-downloads', '--python', python(repo)],
                       cwd=repo, env=dict(env, UV_PROJECT_ENVIRONMENT=str(venv)), capture_output=True, check=True)
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise ValueError(f'Incomplete project Python setup. In {repo}, run uv lock && uv sync --locked.') from None
    return env
