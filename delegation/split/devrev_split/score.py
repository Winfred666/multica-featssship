"""Send the submitted Git blobs to the Reviewer's protected benchmark client."""
import os
import shlex
import subprocess
import tarfile
import tempfile


def export(state, output):
    """Read raw objects so .gitattributes cannot omit or rewrite the submission."""
    git = ['git', '--no-replace-objects', '-C', state['worktree']]
    entries = subprocess.check_output([*git, 'ls-tree', '-rz', state['commit']], stderr=subprocess.DEVNULL)
    with tarfile.open(fileobj=output, mode='w') as archive, subprocess.Popen(
            [*git, 'cat-file', '--batch'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as blobs:
        for entry in entries.split(b'\0')[:-1]:
            header, name = entry.split(b'\t', 1)
            mode, kind, oid = header.split()
            if mode == b'160000':
                continue
            if kind != b'blob':
                raise ValueError('Expected a committed file.')
            blobs.stdin.write(oid + b'\n')
            blobs.stdin.flush()
            _, _, size = blobs.stdout.readline().split()
            member = tarfile.TarInfo(os.fsdecode(name))
            member.mode = int(mode, 8) & 0o777
            if mode == b'120000':
                member.type = tarfile.SYMTYPE
                member.linkname = os.fsdecode(blobs.stdout.read(int(size)))
            else:
                member.size = int(size)
            archive.addfile(member, blobs.stdout)
            if blobs.stdout.read(1) != b'\n':
                raise ValueError('Incomplete submission.')


def evaluate(context):
    try:
        with tempfile.TemporaryFile() as candidate:
            export(context['state'], candidate)
            candidate.seek(0)
            result = subprocess.run(shlex.split(context['binding']['test_command']), cwd='/', stdin=candidate,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.',
                               'Repair setup and retry measure on this commit without changing rules, data or solution. '
                               'If blocked, report the benchmark fault and leave review pending.') from None
    return result.returncode == 0
