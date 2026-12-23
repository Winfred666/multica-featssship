"""Native CLI, comment records and Git operations shared by the local skills."""
import atexit
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

CONFIG_KEY = 'featssship.config'
ROLE_IDS = {role: 'installed_' + role + '_id' for role in ('delegator', 'developer', 'reviewer')}
DELEGATION_KEY = 'featssship.delegation'
DISPATCH_KEY = 'featssship.dispatch'
EXP_INPUTS = {'test_entry': '', 'solution_template': ''}
EXP_SCRIPTS = 'benchmark/scripts/rev/'
EXP_SOLUTION = 'solution/'


def active_pair(repo, project):
    return repo / '.multica/featssship' / (project + '.json')


def lock_installation(repo, project, *, switching=False):
    """Lock beside the pair record so publishing a new record never replaces the lock."""
    path = active_pair(repo, project).with_suffix('.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a')
    try:
        fcntl.flock(handle, fcntl.LOCK_NB | (fcntl.LOCK_EX if switching else fcntl.LOCK_SH))
    except BlockingIOError as error:
        handle.close()
        message = ('The installation is busy. Resume after MAIN finishes.' if switching
                   else 'Stage activation in progress. MAIN actions are paused.')
        raise ValueError(message) from error
    return handle


def check_active(issue, role):
    """Use the installed bundle even when a callback runs from another workdir."""
    folder = Path(__file__).resolve().parent
    if folder.parent.name == 'skills':
        path = active_pair(folder.parent.parent.parent, issue['project_id'])
        if path.exists() and json.loads(path.read_text())[role] != issue['id']:
            raise ValueError('This issue is outside the active Install and MAIN pair.')


def check_main(context, main):
    """Lock MAIN and keep the draft's settings for the lifetime of its batch."""
    if 'installation_lock' not in context:
        context['installation_lock'] = lock_installation(context['sop_dir'].parents[2], main['project_id'])
        atexit.register(context['installation_lock'].close)
    check_active(main, 'main')
    if context['issue_id'] == main['id']:
        state, args = context['state'], context['args']
        batch = state.get('draft') or config_ref(main, DISPATCH_KEY) or {}
        if args.event != 'hotpatch' or not args.thread or args.thread == batch.get('thread'):
            main['metadata'][CONFIG_KEY] = state.setdefault('batch_source', config_ref(main))


def config_ref(issue, key=CONFIG_KEY):
    value = issue.get('metadata', {}).get(key)
    return json.loads(value) if isinstance(value, str) else value


def link_config(issue_id, reference, key=CONFIG_KEY):
    cli('issue', 'metadata', 'set', issue_id, '--key', key,
        '--value', json.dumps(reference), '--type', 'string')


def attachment(reference, owner=None):
    owner = owner or cli('issue', 'get', reference['issue_id'])
    rows = [row for row in owner.get('attachments', []) if row['filename'] == reference['filename']]
    if 'attachment_id' in reference:
        rows = [row for row in rows if row['id'] == reference['attachment_id']]
    if not rows:
        raise ValueError('Configuration attachment is missing: ' + json.dumps(reference))
    return max(rows, key=lambda row: (row.get('created_at', ''), row['id']))


def download_config(reference, directory, owner=None):
    row = attachment(reference, owner)
    downloaded = json.loads(run('multica', 'attachment', 'download', row['id'], '--output-dir', str(directory)))
    return Path(downloaded['path'])


def docs_direction(directions):
    names = set()
    for direction in directions:
        name = direction.get('name')
        if direction.get('type', 'dev') == 'dev' and direction.get('is_docs') is True:
            return name
        names.add(name)
    name, suffix = ('docs' if 'docs' not in names else 'docs-dev'), 2
    while name in names:
        name, suffix = f'docs-dev-{suffix}', suffix + 1
    return name


def with_docs(directions):
    if not directions:
        return directions
    name = docs_direction(directions)
    if any(d.get('name') == name for d in directions):
        return directions
    return [*directions, {
        'name': name, 'type': 'dev', 'is_docs': True, 'branch_prefix': 'feat/' + name,
        'scope': 'Explicitly requested Markdown documentation anywhere in the repository.',
        'test_command': 'git diff --check',
        'questions': ['Is every documentation change requested? Are READMEs brief entry points linking to detailed docs?'],
    }]


def read_config(reference, owner=None):
    with tempfile.TemporaryDirectory(prefix='.featssship-', dir=Path.cwd()) as directory:
        config = json.loads(download_config(reference, directory, owner).read_text())
    if set(ROLE_IDS.values()) <= reference.keys():
        config['directions'] = with_docs(config['directions'])
        for role, key in ROLE_IDS.items():
            config[key] = config[role].get('id') or reference[key]
    return config


def merge_patch(config, patch):
    """Merge draft settings, replacing tool maps and discarding generated IDs."""
    if not isinstance(patch, dict):
        raise ValueError('--patch must be a JSON object.')
    result = dict(config)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and key != 'mcp_config':
            result[key] = merge_patch(result.get(key, {}) if isinstance(result.get(key), dict) else {}, value)
        else:
            result[key] = value
    return {k: v for k, v in result.items() if k not in ROLE_IDS.values()}


def request_config(batch, installed=None, *, index):
    """Resolve one batch item against its MAIN's confirmed settings."""
    config = {key: value for key, value in batch.items() if key not in ('issues', 'resolved')} | batch['issues'][index]
    installed = installed if installed is not None else read_config(config['source'])
    docs = docs_direction(directions := installed['directions'])
    project = [d['name'] for d in directions if d['name'] != docs]
    name = config.get('direction', project[0] if len(project) == 1 else None)
    selected = next((d for d in directions if d['name'] == name), {})
    result = {key: installed[key] for key in ('repository', 'sandbox') if key in installed}
    result.update(parent_branch=installed.get('parent_branch', 'main'), manual=installed.get('manual', True),
                  **{role + '_id': installed.get(key) for role, key in ROLE_IDS.items()},
                  direction=name, scope=selected.get('scope', ''), test_command=selected.get('test_command', ''),
                  questions=selected.get('questions', []))
    result['developer_id'] = selected.get('developer_id', result['developer_id'])
    result.update(config, docs_direction=docs, prerequisites=selected.get('prerequisites', []), type=selected.get('type', 'dev'))
    if selected and result['type'] == 'dev':
        title = re.sub(r'^(?:(?:dev-|rev-|Develop:)\s*)+', '', ' '.join(config.get('title', '').splitlines()).strip())
        prefix = re.fullmatch(r'([a-z]+)(?:\([^()]*\))?:\s*(.*)', title)
        kind, action = prefix.groups() if prefix else ('feat', title)
        if subject := action or config.get('name', '').replace('-', ' '):
            result['title'] = f'{kind}({name}): {subject}'
        if profiles := installed.get('review_question_profiles'):
            default = 'simplify' if kind in ('refactor', 'simplify') else 'minimal'
            if (profile := config.get('review_question_profile', default)) not in profiles:
                raise ValueError('Select a configured review question profile.')
            questions = list(dict.fromkeys([profiles[profile], *result['questions']]))
            result.update(review_question_profile=profile, questions=questions)
    if result['type'] == 'exp':
        module, action = result.pop('module', ''), result.pop('action', '')
        result['title'] = f'exp({module}): {action}' if module.strip() and action.strip() else ''
        result.pop('review_question_profile', None)
        result['questions'] = config.get('questions') or ['HARD GATE: Did a clean solution pass the locked test within five '
                                                         'submissions without modifying or bypassing it, or did all five submissions fail?']
        experiment = {**selected.get('experiment', {}), **EXP_INPUTS, **config.get('experiment', {})}
        entry, template = experiment['test_entry'], experiment['solution_template']
        if not isinstance(entry, str) or not isinstance(template, str):
            raise ValueError('EXP test_entry and solution_template must be paths.')
        scope = str(Path(template).with_name(config['name'])) + '/' if template and config.get('name') else template
        command = ['python3', entry] if entry.endswith('.py') else [entry]
        result.update(experiment=experiment, scope=scope, test_command=shlex.join(command) if entry else '')
    elif result['type'] == 'dev':
        result.pop('sandbox', None)
        if 'experiment' in result:
            result['experiment'] = {k: v for k, v in result['experiment'].items() if k != 'sandbox'}
    else:
        raise ValueError('Direction type must be dev or exp.')
    if selected and result.get('name'):
        result.setdefault('branch', feature_branch(selected, result['name']))
    return result


def delegation_config(installed, batch, source, main_issue_id, dispatch_thread):
    document = {'source': source, 'main_issue_id': main_issue_id,
                'dispatch_thread': dispatch_thread, 'issues': [dict(item) for item in batch['issues']], 'resolved': []}
    for index, item in enumerate(document['issues']):
        document['resolved'].append(resolved := request_config(document, installed, index=index))
        if resolved['type'] == 'exp':
            item.update(questions=resolved['questions'], experiment={**EXP_INPUTS, **item.get('experiment', {})})
        else:
            item.pop('sandbox', None)
            if 'experiment' in item:
                item['experiment'] = resolved['experiment']
        item.update({key: resolved[key] for key in ('direction', 'branch', 'title') if resolved.get(key)})
    return document


def feature_config(issue):
    if not (reference := config_ref(issue, DELEGATION_KEY)):
        raise ValueError('MAIN must link the delegation configuration before development.')
    config = request_config(read_config(reference), index=reference['index'])
    if not config['test_command'].strip():
        raise ValueError('Installation config needs a test_command for direction ' + str(config['direction']))
    return config


def run(*words, cwd=None, input=None):
    result = subprocess.run(words, cwd=cwd, input=input, text=True, capture_output=True)
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or str(words)
        if len(message.encode('utf-8')) > 1200:
            with tempfile.NamedTemporaryFile(mode='w', prefix='featssship-error-', suffix='.log', delete=False) as log:
                log.write(result.stdout + result.stderr)
            message = 'Full command output: ' + log.name + '\n' + message.encode('utf-8')[-1200:].decode('utf-8', errors='ignore')
        raise ValueError(message)
    return result.stdout.strip()


def cli(*words, input=None):
    return json.loads(run('multica', *words, '--output', 'json', input=input))


def comment(issue_id, content, parent=None):
    words = ['issue', 'comment', 'add', issue_id, '--content-stdin']
    if parent:
        words += ['--parent', parent]
    return cli(*words, input=content)


def mention(agent_id):
    name = cli('agent', 'get', agent_id)['name']
    return f'[@{name}](mention://agent/{agent_id})'


def repo_root():
    return Path(run('git', 'rev-parse', '--show-toplevel')).resolve()


def git(repo, *words):
    return run('git', '-C', str(repo), *words)


def check_subject(repo, binding, commit):
    if git(repo, 'log', '-1', '--format=%s', commit) != binding['title']:
        raise ValueError('Use this exact commit subject before submitting: ' + binding['title'])


def docs_work(binding):
    return binding.get('type') == 'dev' and binding['direction'] == binding['docs_direction']


def bind_direction(worktree, binding):
    directory = Path(git(worktree, 'rev-parse', '--absolute-git-dir'))
    policy = {'allowed': docs_work(binding), 'docs_direction': binding['docs_direction']}
    (directory / 'featssship-markdown').write_text(json.dumps(policy))


def check_feature_diff(repo, binding, base, commit):
    diff = git(repo, 'diff', '--name-status', '-z', '--no-renames', base, commit, '--').split('\0')
    paths = diff[1::2]
    if not docs_work(binding):
        for status, path in zip(diff[::2], paths):
            if status != 'D' and path.lower().endswith(('.md', '.markdown')):
                raise ValueError(f"{path!r} is a Markdown write. Move it to a separate {binding['docs_direction']} direction issue.")
    if binding.get('type') == 'exp' and binding['scope']:
        scope, template = binding['scope'], binding['experiment']['solution_template'].rstrip('/') + '/'
        if template != scope and any(path.startswith(template) for path in paths):
            raise ValueError('Keep the reference unchanged. Edit ' + scope + ' instead.')
        if not any(path.startswith(scope) for path in paths):
            return False
        return scope == template or bool(git(repo, 'diff', '--name-only', base + ':' + template[:-1], commit + ':' + scope[:-1],
                                             '--', ':(exclude,icase)*.md', ':(exclude,icase)*.markdown'))
    return bool(paths)


def feature_branch(direction, name):
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name):
        raise ValueError('Give a short kebab-case feature name, such as tree-horizontal-more.')
    branch = (direction.get('branch_prefix') or 'feat/' + direction['name']) + '/' + name
    run('git', 'check-ref-format', '--branch', branch)
    return branch


def clean(repo):
    if git(repo, 'status', '--porcelain'):
        raise ValueError('Commit or preserve working-tree changes before this action.')


def check_repo(repo, binding, *, parent=False):
    def slug(url):
        return url.removesuffix('.git').replace('git@github.com:', 'https://github.com/').rstrip('/')
    if slug(git(repo, 'remote', 'get-url', 'origin')) != slug(binding['repository']):
        raise ValueError('Run from the configured target repository root.')
    if parent and git(repo, 'branch', '--show-current') != binding.get('parent_branch', 'main'):
        raise ValueError('Run from the configured MAIN branch of the shared checkout.')


def index_worktree(worktree):
    binding = git(worktree, 'config', '--local', '--default', '', '--get', 'featssship.codegraph')
    if not binding or (worktree / '.codegraph/codegraph.db').exists():
        return
    command, node_dir = json.loads(binding)
    env = dict(os.environ, PATH=node_dir + os.pathsep + os.environ['PATH'])
    result = subprocess.run([command, 'init', '-y', worktree], env=env, capture_output=True)
    if result.returncode or not (worktree / '.codegraph/codegraph.db').is_file():
        raise ValueError(f'CodeGraph did not create a local index in {worktree} (exit {result.returncode}).')


def exclude_local(repo, patterns=('/.codegraph/', '/.multica/featssship/', '/.agents/skills/multica-featssship*/')):
    path = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')) / 'info/exclude'
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Cannot add local exclusions through a symlink.')
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_bytes() if path.exists() else b''
    rules = set(existing.splitlines())
    missing = [rule for rule in map(str.encode, patterns) if rule not in rules]
    if missing:
        with path.open('ab') as output:
            if existing and not existing.endswith(b'\n'):
                output.write(b'\n')
            output.write(b'\n'.join(missing) + b'\n')


def test(repo, command):
    result = subprocess.run(command, shell=True, cwd=repo, text=True, capture_output=True)
    evidence = {'command': command, 'exit_code': result.returncode,
                'output': (result.stdout + result.stderr)[-4000:]}
    if result.returncode:
        raise ValueError('Configured check failed: ' + json.dumps(evidence))
    if not result.returncode:
        del evidence['output']
    clean(repo)
    return evidence


def has_manual(issue):
    return any(label['name'] == 'manual' for label in issue.get('labels', []))


def entry_command(name):
    command = shlex.join(['multica', 'sop', 'run', name])
    return f'Run `{command}` from the prepared issue worktree.'
