"""Install the shared staged policy and publish only repository guardrails."""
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

ROOT = Path(__file__).resolve().parent
POLICY = Path('.githooks/featssship-check.py')
SOURCE = ROOT / POLICY if (ROOT / POLICY).is_file() else ROOT.parent / POLICY
GRAMMARS = '0.13.0'
RUNTIME = Path.home() / '.local/share/featssship' / f'parsers-{GRAMMARS}-{sys.implementation.cache_tag}'
SUBJECT = 'chore: enforce staged repository guardrails'
IGNORES = ('.env', '.env.*', '*.pem', '*.key', '*.p12', '*.pfx', '.netrc', 'id_rsa', 'id_ed25519')
MAKE_CHECK = b"""
.PHONY: check-staged
check-staged:
	git diff --cached --check >/dev/null
	git hook run pre-commit"""
MAKE_PIN = b' || { echo "See https://github.com/Winfred666/multica-featssship/blob/%s/' + bytes(POLICY) + b'" >&2; exit 1; }'


def published_base():
    if not (ROOT.parent / '.git').exists():
        return ''
    remote = 'upstream' if 'upstream' in git(ROOT.parent, 'remote').splitlines() else 'origin'
    base = run(['git', 'merge-base', 'HEAD', f'refs/remotes/{remote}/main'], cwd=ROOT.parent, capture_output=True, text=True)
    return base.stdout.strip() if not base.returncode else ''


def policy_revision():
    if SOURCE == ROOT / POLICY:
        return SOURCE.with_suffix('.rev').read_text().partition('\n')[0]
    base = published_base()
    revision = base and git(ROOT.parent, 'log', '-1', '--format=%H', base, '--', str(POLICY))
    if revision and git(ROOT.parent, 'show', f'{revision}:{POLICY}') == SOURCE.read_text().rstrip('\n'):
        return revision
    return ''


def published_blobs():
    if SOURCE == ROOT / POLICY:
        return SOURCE.with_suffix('.rev').read_text().splitlines()[1:]
    base = published_base()
    if not base:
        return []
    objects = git(ROOT.parent, 'rev-list', '--objects', '--first-parent', base, '--', str(POLICY))
    return [line.split()[0] for line in objects.splitlines() if line.endswith(f' {POLICY}')]


def git(repo, *words):
    result = run(['git', *words], cwd=repo, capture_output=True)
    if result.returncode:
        if words[0] == 'push':
            raise ValueError('Guardrail push rejected. Check branch protection and write access. The local commit is retained.')
        if words[0] == 'commit':
            raise ValueError('Guardrail commit failed. Run `git hook run pre-commit` to inspect the staged checks.')
        raise ValueError(f'Guardrails: git {words[0]} failed. Check the target, project hooks and Git access.')
    return result.stdout.decode().rstrip('\n')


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


def public_templates(ignore):
    return re.findall(rb'(?m)^!((?:[^\r\n]*/)?\.env\.[\w.-]+)\r?$', ignore)


def project_policy(repo):
    policy = SOURCE.read_bytes()
    ignore = repo / '.gitignore'
    paths = []
    for template in public_templates(ignore.read_bytes() if ignore.is_file() else b''):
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
    forward = f'#!/bin/sh\nhook={shlex.quote(active)}/"${{0##*/}}"\n'
    delegate = 'if test -x "$hook"; then exec "$hook" "$@"; fi\n'
    if project.exists():
        for path in project.iterdir():
            if path.name != 'pre-commit' and path.is_file() and os.access(path, os.X_OK) and not path.name.endswith('.sample'):
                write(managed / path.name, (forward + delegate).encode(), True)
    if (repo / 'installation/release.py').is_file() and (repo / 'delegation/normal/dev-rev/controller.py').is_file():
        write(managed / 'pre-push', (forward + 'exec python3 installation/release.py --pre-push "$hook" "$@"\n').encode(), True)
    elif skills:
        origin = skills[0] / 'source.json'
        source = Path(json.loads(origin.read_text())['path']) / 'installation' if origin.is_file() else skills[0]
        check = shlex.join(['python3', str(source / 'release.py'), '--installed', *map(str, skills)])
        write(managed / 'pre-push', (forward + check + ' </dev/null || exit 1\n' + delegate).encode(), True)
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


def additions(repo):
    ignore = repo / '.gitignore'
    existing = ignore.read_bytes() if ignore.exists() else b''
    original = existing
    if public_templates(existing):
        existing = b'.env.*\n' + re.sub(rb'(?m)^\.env\.\*\r?(?:\n|$)', b'', existing)
    patterns = set(existing.splitlines())
    missing = [rule for rule in IGNORES if rule.encode() not in patterns]
    changes = {}
    if missing:
        if existing and not existing.endswith(b'\n'):
            existing += b'\n'
        existing += ('\n'.join(missing) + '\n').encode()
    if original != existing:
        changes['.gitignore'] = existing
    make = repo / 'Makefile'
    current = make.read_bytes() if make.is_file() else b''
    target = repo / POLICY
    if not target.exists() and MAKE_CHECK in current:
        revision = policy_revision()
        if not re.fullmatch('[0-9a-f]{40}', revision):
            raise ValueError('Rebuild the installer from the published checker to pin its source.')
        before, _, rest = current.partition(MAKE_CHECK)
        suffix, _, after = rest.partition(b'\n')
        if suffix and not re.fullmatch(re.escape(MAKE_PIN) % b'[0-9a-f]{40}', suffix):
            raise ValueError('Preserve the customized check-staged recipe. Review the project hook.')
        updated = before + MAKE_CHECK + MAKE_PIN % revision.encode() + b'\n' + after
        if updated != current:
            changes['Makefile'] = updated
        return changes
    policy = SOURCE.read_bytes()
    if target.exists():
        current = target.read_bytes()
        if current == policy:
            return changes
        if git(repo, 'ls-files', '--format=%(objectname)', '--', str(POLICY)) not in published_blobs():
            raise ValueError('Preserve the existing project policy. Review the conflicting guardrail file.')
    changes[str(POLICY)] = policy
    return changes


def github(url):
    match = re.fullmatch(r'(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)', url.rstrip('/'), re.I)
    return match[1].removesuffix('.git').lower() if match else None


def equip(repo, config):
    target = github(config.get('repository', ''))
    if not target:
        return
    ref = 'refs/heads/' + config.get('parent_branch', 'main')
    if git(repo, 'symbolic-ref', 'HEAD') != ref:
        raise ValueError('Install guardrails from the configured parent branch.')
    for options in ((), ('--push',)):
        if github(git(repo, 'remote', 'get-url', *options, '--all', 'origin')) != target:
            raise ValueError('Guardrail fetch and push must use the configured GitHub repository.')
    if git(repo, 'status', '--porcelain'):
        raise ValueError('Preserve unrelated work. Install guardrails from a clean parent checkout.')

    def remote():
        tip, name = git(repo, 'ls-remote', '--exit-code', 'origin', ref).split()
        if name != ref:
            raise ValueError('Cannot verify the configured guardrail branch.')
        return tip

    base = remote()
    head = git(repo, 'rev-parse', 'HEAD')
    managed, active, project = hooks(repo)
    changes = additions(repo)
    pending = git(repo, 'config', '--local', '--default', '', '--get', 'featssship.pendingGuardrails')
    if base != head and (changes or head != pending or git(repo, 'rev-parse', 'HEAD^') != base):
        raise ValueError('Synchronize the parent checkout with the configured remote before installation.')
    activate(repo, managed, active, project, config.get('skills', ()))
    if changes:
        for name, content in changes.items():
            write(repo / name, content)
        git(repo, 'add', '--', *changes)
        git(repo, 'diff', '--cached', '--check')
        if set(git(repo, 'diff', '--cached', '--name-only', '-z').split('\0')[:-1]) != changes.keys():
            raise ValueError('Only guardrail files may be staged for publication.')
        tree = git(repo, 'write-tree')
        git(repo, 'commit', '--only', '-m', SUBJECT, '--', *changes)
        head = git(repo, 'rev-parse', 'HEAD')
        if git(repo, 'log', '-1', '--format=%P%n%T') != base + '\n' + tree:
            raise ValueError('The project hook changed the guardrail commit. Review before publication.')
    if head != base:
        git(repo, 'config', '--local', 'featssship.pendingGuardrails', head)
        git(repo, 'push', '--no-follow-tags', 'origin', head + ':' + ref)
        if remote() != head:
            raise ValueError('Guardrail publication could not be verified.')
    if head != base or pending == head:
        git(repo, 'config', '--local', '--unset', 'featssship.pendingGuardrails')
    return head
