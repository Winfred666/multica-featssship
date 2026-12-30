"""Isolate public EXP commands and the DEV benchmark from Reviewer files."""
import os
from pathlib import Path
import shutil

from featssship import git, ignore_directory_link, ignored
from project_python import main_root

EXP_SOLUTION = 'solution/'
DATA = 'benchmark/data'
SCRIPT_DIR = 'benchmark/scripts'
REV, DEV = SCRIPT_DIR + '/rev', SCRIPT_DIR + '/dev'
RESULTS = 'benchmark/results/rev'
LOCAL = (DATA, SCRIPT_DIR, RESULTS)


def link_benchmarks(worktree, destination=None, *, dev=False):
    """Copy public scripts from MAIN. Only staged checks need Reviewer files."""
    main, root = main_root(worktree), destination or worktree
    if root == main:
        return
    scripts = main / SCRIPT_DIR
    if scripts.is_dir() and ignored(main, SCRIPT_DIR):
        def skip(folder, names):
            return [n for n in names if n in ('rev', '__pycache__') or (Path(folder) / n).is_symlink()]

        shutil.copytree(scripts, root / SCRIPT_DIR, ignore=skip, dirs_exist_ok=True)
    names = (DATA, REV, RESULTS) if destination else (DATA + '/dev', DATA + '/common')
    if dev:
        if not scripts.is_dir():
            names = (DATA,)
        names += ('benchmark/result', 'result', 'data')
    for name in names:
        source, target = main / name, root / name
        ignore_path = DATA if name.startswith(DATA + '/') and (main / DATA).is_symlink() else name
        if not source.is_dir() or not ignored(main, ignore_path):
            continue
        if not destination:
            if target.exists() or target.is_symlink() or not ignored(worktree, name + '/'):
                continue
            ignore_directory_link(worktree, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(source, target_is_directory=True)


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
