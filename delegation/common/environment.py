"""Prepare ignored inputs and independent Node and uv environments for DEV."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

from featssship import git, ignore_directory_link, ignored, run
from project_python import python, uv_environment, uv_project


def present(path):
    return path.exists() or path.is_symlink()


def prepare_environment(repo, worktree):
    for source in set(repo.glob('.env*')).union(repo.glob('*.env')):
        target = worktree / source.name
        if source.is_file() and not present(target) and ignored(repo, source.name) and ignored(worktree, source.name):
            target.symlink_to(source.resolve())
    prepare_node(repo, worktree)
    if uv_project(worktree):
        env = uv_environment(worktree)
        try:
            run('uv', 'sync', '--locked', cwd=worktree, env=env)
        except (OSError, ValueError) as error:
            raise ValueError(f'uv sync --locked failed in {worktree}: {error}') from error
        return python(worktree)


def prepare_node(repo, worktree):
    """Reuse a snapshot for identical inputs or run an isolated branch install."""
    modules = worktree / 'node_modules'
    if present(modules) or not ignored(worktree, 'node_modules/'):
        return
    inputs = ('package.json', 'package-lock.json', '.npmrc')
    if not all((worktree / name).is_file() for name in inputs[:2]):
        return
    signature = lambda root: [(root / name).read_bytes() if (root / name).is_file() else b'' for name in inputs]
    wanted = signature(worktree)
    if wanted != signature(repo) or not (repo / 'node_modules').is_dir():
        result = subprocess.run(['npm', 'ci', '--include=dev'], cwd=worktree, capture_output=True, text=True)
        if result.returncode:
            raise ValueError('Branch npm ci failed; repair its isolated environment and retry: ' + result.stderr)
        return
    key = hashlib.sha256(b'\0'.join(wanted)).hexdigest()
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    cache = common / 'featsship-envs'
    cache.mkdir(exist_ok=True)
    snapshot = cache / key
    if not snapshot.exists():
        with tempfile.TemporaryDirectory(dir=cache) as temporary:
            staged = Path(temporary) / key
            shutil.copytree(repo / 'node_modules', staged, symlinks=True)
            if signature(repo) != wanted:
                raise ValueError('MAIN dependency inputs changed during environment preparation; retry dispatch.')
            if not snapshot.exists():
                staged.rename(snapshot)
    ignore_directory_link(worktree, 'node_modules')
    modules.symlink_to(snapshot, target_is_directory=True)
