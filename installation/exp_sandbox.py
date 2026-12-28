"""Isolate public EXP commands and the DEV benchmark from Reviewer files."""
import os
from pathlib import Path

from featssship import git

EXP_SOLUTION = 'solution/'
DATA = 'benchmark/data'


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
