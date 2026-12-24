"""Install staged checks and project hook forwarding in Git's common directory."""
import json
import os
from pathlib import Path
import re
import shlex

from featssship import exclude_local, git, run
from project_python import check_python, detect_stack, runtime

ROOT = Path(__file__).resolve().parent
POLICY = Path('.githooks/featssship-check.py')
SOURCE = ROOT / POLICY if (ROOT / POLICY).is_file() else ROOT.parent / POLICY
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


def activate(repo, managed, active, project, config):
    skills = config.get('skills', ())
    entries = git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0')
    paths = (Path(entry[9:]) for entry in entries if entry.startswith('worktree '))
    trees = [path for path in paths if path.is_dir()]
    for tree in trees:
        setting = git(tree, 'config', '--show-scope', '--path', '--default', active, '--get', 'core.hooksPath')
        scope, _, path = setting.partition('\t')
        if path != str(managed) and (scope == 'worktree' or path != active):
            raise ValueError('A checkout has a separate core.hooksPath. Reconcile its hooks before installing guardrails.')
    write(managed / 'policy.py', project_policy(repo))
    exclude_local(repo, IGNORES)
    forward = f'#!/bin/sh\nhook={shlex.quote(active)}/"${{0##*/}}"\n'
    delegate = 'if test -x "$hook"; then exec "$hook" "$@"; fi\n'
    if project.exists():
        for path in project.iterdir():
            if path.name != 'pre-commit' and path.is_file() and os.access(path, os.X_OK) and not path.name.endswith('.sample'):
                write(managed / path.name, (forward + delegate).encode(), True)
    forward += f'python={shlex.quote(runtime(repo, config))}\n'
    if (repo / 'installation/release.py').is_file() and (repo / 'delegation/normal/dev-rev/controller.py').is_file():
        check = 'exec "$python" -E installation/release.py --pre-push "$hook" "$@"\n'
        write(managed / 'pre-push', (forward + check).encode(), True)
    elif skills:
        origin = skills[0] / 'source.json'
        source = Path(json.loads(origin.read_text())['path']) / 'installation' if origin.is_file() else skills[0]
        check = '"$python" -E ' + shlex.join([str(source / 'release.py'), '--installed', *map(str, skills)])
        write(managed / 'pre-push', (forward + check + ' </dev/null || exit 1\n' + delegate).encode(), True)
    check = '"$python" -I "$policy"'
    command = forward + f'''policy={shlex.quote(str(managed / 'policy.py'))}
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


def github(config):
    github = r'(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)[\w.-]+/[\w.-]+/?'
    return re.fullmatch(github, config.get('repository', ''), re.I)


def preflight(repo, config):
    if 'tech_stack' not in config:
        config['tech_stack'] = detect_stack(repo)
    check_python(repo, config)
    if github(config):
        run(runtime(repo, config), '-I', str(SOURCE), '--check-parsers')


def equip(repo, config):
    if github(config):
        activate(repo, *hooks(repo), config)
