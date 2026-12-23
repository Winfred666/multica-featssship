"""Install staged checks and project hook forwarding in Git's common directory."""
from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shlex
from subprocess import CalledProcessError, run
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import venv

from featssship import exclude_local, git

ROOT = Path(__file__).resolve().parent
POLICY = Path('.githooks/featssship-check.py')
SOURCE = ROOT / POLICY if (ROOT / POLICY).is_file() else ROOT.parent / POLICY
GRAMMARS = '0.13.0'
RUNTIME = Path.home() / '.local/share/featssship' / f'parsers-{GRAMMARS}-{sys.implementation.cache_tag}'
IGNORES = ('.env', '.env.*', '*.pem', '*.key', '*.p12', '*.pfx', '.netrc', 'id_rsa', 'id_ed25519')


def write(path, content, executable=False):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Guardrails cannot replace a symlink.')
    if not path.exists() or path.read_bytes() != content:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    if executable and not os.access(path, os.X_OK):
        path.chmod(0o755)


def hooks(repo):
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    managed = common / 'featssship-hooks'
    active = git(repo, 'config', '--path', '--default', str(common / 'hooks'), '--get', 'core.hooksPath')
    if active == str(managed):
        active = git(repo, 'config', '--local', '--get', 'featssship.projectHooks')
    project = repo / active
    if project.exists() and not project.is_dir():
        raise ValueError('Guardrails require an enabled Git hooks directory.')
    return managed, active, project


def policy_python():
    python = RUNTIME / 'bin/python'

    def ready():
        return os.access(python, os.X_OK) and not run([python, '-I', SOURCE, '--check-parsers'], capture_output=True).returncode

    if ready():
        return python
    try:
        venv.create(RUNTIME, symlinks=True, with_pip=find_spec('ensurepip') is not None)
        with TemporaryDirectory() as directory:
            pip = ['-m', 'pip']
            if not (RUNTIME / 'bin/pip').is_file():
                archive = Path(directory) / 'pip.pyz'
                with urlopen('https://bootstrap.pypa.io/pip/zipapp/pip-26.3.1.pyz', timeout=30) as response:
                    data = response.read()
                if sha256(data).hexdigest() != 'a1e3e6878955272f7daf728958b7a7f63b0439e5e1197c42aa5c1f0424eacf29':
                    raise ValueError('Cannot verify the Python installer for guardrails.')
                archive.write_bytes(data)
                pip = [archive]
            result = run([python, '-I', *pip, '--isolated', '--disable-pip-version-check', 'install',
                          '--only-binary=:all:', '--force-reinstall',
                          f'tree-sitter-language-pack=={GRAMMARS}', 'tree-sitter==0.25.2',
                          'tree-sitter-c-sharp==0.25.0', 'tree-sitter-embedded-template==0.25.0',
                          'tree-sitter-yaml==0.7.2'], cwd=directory, capture_output=True)
    except (OSError, CalledProcessError):
        raise ValueError('Cannot prepare the private guardrail environment. Check Python venv and PyPA access.') from None
    if result.returncode or not ready():
        raise ValueError('Cannot load guardrail parsers. Check Python wheel availability and PyPI access, then retry installation.')
    return python


def project_policy(repo):
    policy = SOURCE.read_bytes()
    ignore = repo / '.gitignore'
    if not ignore.is_file():
        return policy
    paths = []
    for template in re.findall(rb'(?m)^!((?:[^\r\n]*/)?\.env\.[\w.-]+)\r?$', ignore.read_bytes()):
        pattern = template.decode()
        prefix = '(.*/)?' if '/' not in pattern or pattern.startswith('**/') else ''
        paths.append(prefix + re.escape(pattern.removeprefix('**/').removeprefix('/')))
    if not paths:
        return policy
    condition = b'PRIVATE_FILE.fullmatch(path.name)'
    if policy.count(condition) != 1:
        raise ValueError('Cannot apply project public templates to the staged policy.')
    allowed = repr('|'.join(paths)).encode()
    return policy.replace(condition, b'(' + condition + b' and not re.fullmatch(' + allowed + b', str(path)))')


def push_python(repo):
    """Prefer the base venv at 3.11+, otherwise rank candidates by sys.hexversion down to 3.10."""
    return f'''venv={shlex.quote(str(repo.resolve() / '.venv/bin'))}
python=
best=0
saved_ifs=$IFS
IFS=:
for dir in "$venv" $PATH; do
    for candidate in "$dir"/python3 "$dir"/python "$dir"/python3.[0-9]*; do
        test -x "$candidate" || continue
        case "${{candidate##*/}}" in python3.*[!0-9]*) continue ;; esac
        version=$("$candidate" -c 'import sys; print(sys.hexversion)' </dev/null 2>/dev/null) || continue
        test "$version" -ge $((0x030a0000)) 2>/dev/null || continue
        if test "$version" -gt "$best"; then
            python=$candidate
            best=$version
        fi
    done
    if test "$dir" = "$venv" && test "$best" -ge $((0x030b0000)); then break; fi
done
IFS=$saved_ifs
if test -z "$python"; then
    echo 'Release rejected: Python 3.10+ required in the base checkout .venv or on PATH.' >&2
    exit 1
fi
'''


def activate(repo, managed, active, project, skills=()):
    entries = git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0')
    paths = (Path(entry[9:]) for entry in entries if entry.startswith('worktree '))
    trees = [path for path in paths if path.is_dir()]
    for tree in trees:
        setting = git(tree, 'config', '--show-scope', '--path', '--default', active, '--get', 'core.hooksPath')
        scope, _, path = setting.partition('\t')
        if path != str(managed) and (scope == 'worktree' or path != active):
            raise ValueError('A checkout has a separate core.hooksPath. Reconcile its hooks before installing guardrails.')
    python = policy_python()
    write(managed / 'policy.py', project_policy(repo))
    exclude_local(repo, IGNORES)
    forward = f'#!/bin/sh\nhook={shlex.quote(active)}/"${{0##*/}}"\n'
    delegate = 'if test -x "$hook"; then exec "$hook" "$@"; fi\n'
    if project.exists():
        for path in project.iterdir():
            if path.name != 'pre-commit' and path.is_file() and os.access(path, os.X_OK) and not path.name.endswith('.sample'):
                write(managed / path.name, (forward + delegate).encode(), True)
    if (repo / 'installation/release.py').is_file() and (repo / 'delegation/normal/dev-rev/controller.py').is_file():
        check = 'exec "$python" installation/release.py --pre-push "$hook" "$@"\n'
        write(managed / 'pre-push', (forward + push_python(repo) + check).encode(), True)
    elif skills:
        origin = skills[0] / 'source.json'
        source = Path(json.loads(origin.read_text())['path']) / 'installation' if origin.is_file() else skills[0]
        check = '"$python" ' + shlex.join([str(source / 'release.py'), '--installed', *map(str, skills)])
        write(managed / 'pre-push', (forward + push_python(repo) + check + ' </dev/null || exit 1\n' + delegate).encode(), True)
    check = '"$python" -I "$policy"'
    command = forward + f'''python={shlex.quote(str(python))}
policy={shlex.quote(str(managed / 'policy.py'))}
if ! test -x "$python" || ! test -r "$policy"; then
    echo 'Guardrail runtime is missing. Run the installer update to restore it.' >&2
    exit 1
fi
if test -x "$hook"; then
    {check} || exit 1
    if ! "$hook" "$@" >/dev/null 2>&1; then
        echo 'Project pre-commit hook rejected staged changes. Locate its rules with git config --get featssship.projectHooks.' >&2
        exit 1
    fi
fi
exec {check}
'''
    write(managed / 'pre-commit', command.encode(), True)
    if git(repo, 'config', '--default', '', '--get', 'core.hooksPath') != str(managed):
        git(repo, 'config', '--local', 'featssship.projectHooks', active)
        git(repo, 'config', '--local', 'core.hooksPath', str(managed))
    for tree in trees:
        if git(tree, 'rev-parse', '--path-format=absolute', '--git-path', 'hooks/pre-commit') != str(managed / 'pre-commit'):
            raise ValueError('A worktree core.hooksPath overrides the shared pre-commit hook.')


def equip(repo, config):
    github = r'(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)[\w.-]+/[\w.-]+/?'
    if re.fullmatch(github, config.get('repository', ''), re.I):
        activate(repo, *hooks(repo), config.get('skills', ()))
