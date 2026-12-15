#!/usr/bin/env python3
"""README installer: edit one config, then install after human confirmation."""
import re
from pathlib import Path
import shlex

from featssship import check_repo, cli, config_ref, exclude_local, feature_branch, link_config, repo_root
from packages import build, skill_name

START, END = '<!-- featssship:installation -->', '<!-- /featssship:installation -->'


def section(original, text):
    addition = START + '\n' + text + '\n' + END
    pattern = re.escape(START) + r'.*?' + re.escape(END)
    return re.sub(pattern, lambda _: addition, original or '', flags=re.S) if START in (original or '') else (original or '').rstrip() + '\n\n' + addition


def defaults(issue):
    source = cli('agent', 'get', issue['assignee_id'])
    settings = {key: source.get(key, '') for key in ('runtime_id', 'model', 'thinking_level')}
    return {'repository': '', 'parent_branch': 'main', 'manual': True,
            'review_question_profiles': {
                'minimal': 'What can be removed while still meeting the request and preserving existing behavior?',
                'simplify': 'Which paths or concepts became simpler, and what evidence shows behavior is unchanged?'},
            **{role: {'name': 'Featssship ' + label, **settings}
               for role, label in (('delegator', 'Delegator'), ('developer', 'Developer'), ('reviewer', 'Reviewer'))},
            'directions': [{'name': 'main', 'type': 'dev', 'scope': '.', 'questions': [],
                            'test_command': '', 'branch_prefix': 'feat/main'}]}


def validate(config):
    if not isinstance(config.get('manual', True), bool):
        raise ValueError('manual must be true or false.')
    def required(data, key):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(key + ' is required; fill the installation config before confirming.')
    required(config, 'repository')
    if not isinstance(config.get('directions'), list) or not config['directions']:
        raise ValueError('Configure at least one direction.')
    names = set()
    for direction in config['directions']:
        if direction.get('type', 'dev') not in ('dev', 'exp'):
            raise ValueError('Direction type must be dev or exp.')
        for key in ('name', 'scope', 'test_command'):
            required(direction, key)
        if 'developer_id' in direction:
            required(direction, 'developer_id')
        questions = direction.get('questions')
        if not isinstance(questions, list) or not questions or any(not isinstance(q, str) or not q.strip() for q in questions):
            raise ValueError('Direction questions must be a nonempty list of strings.')
        direction.setdefault('branch_prefix', 'feat/' + direction['name'])
        feature_branch(direction, 'example')
        if direction['name'] in names:
            raise ValueError('Direction names must be distinct.')
        names.add(direction['name'])
    for role in ('delegator', 'developer', 'reviewer'):
        if not (config.get('installed_' + role + '_id') or config.get(role, {}).get('id')):
            for key in ('name', 'runtime_id'):
                required(config.get(role, {}), key)
            if not isinstance(config[role].get('model'), str):
                raise ValueError(role + '.model must be a string; blank inherits the runtime default.')
    ids = [config.get('installed_' + role + '_id') or config.get(role, {}).get('id') for role in ('delegator', 'developer', 'reviewer')]
    main, developer, reviewer = ids
    if reviewer and reviewer in (main, developer):
        raise ValueError('Select distinct MAIN and Reviewer agents, and distinct Developer and Reviewer agents.')


def agent(config, role, issue):
    key = 'installed_' + role + '_id'
    selected = config.get(key) or config.get(role, {}).get('id')
    if not selected:
        settings = config[role]
        instructions = {'delegator': 'Only draft and delegate features with the repository-local featssship skill, then receive results.',
                        'developer': 'Own only development: implement, test, correct and submit via the selected repository-local workflow. In experiments, answer the addressed development questionnaire when finished; do not run the Reviewer SoP.',
                        'reviewer': 'Own review and completion via the selected repository-local workflow; return shipping source corrections to Developer. Experiment issues use only the Reviewer-owned split SoP, one private score and review to MAIN, never integration or push-to-main.'}
        words = ['agent', 'create', '--name', settings['name'], '--runtime-id', settings['runtime_id'],
                 '--model', settings['model'], '--instructions', instructions[role]]
        if settings.get('thinking_level'):
            words += ['--thinking-level', settings['thinking_level']]
        created = cli(*words)
        selected = created['id']
    if config.get(key) != selected:
        reference = {**config_ref(issue), key: selected}
        link_config(issue['id'], reference)
        issue['metadata']['featssship.config'] = reference
    data = cli('agent', 'get', selected)
    if not data.get('runtime_id') or data.get('workspace_id') != issue['workspace_id']:
        raise ValueError('Select an agent bound to a runtime in the target workspace.')
    return selected


def main_root(config, issue, state, save_state):
    if state.get('main_issue_id'):
        root = cli('issue', 'get', state['main_issue_id'])
        config['installed_delegator_id'] = root['assignee_id']
        agent(config, 'delegator', issue)
    else:
        main = agent(config, 'delegator', issue)
        root = cli('issue', 'create', '--title', 'MAIN DEV: ' + config['repository'].rstrip('/').rsplit('/', 1)[-1].removesuffix('.git') + ' feature ship',
                   '--description-stdin', '--project', issue['project_id'], '--allow-duplicate',
                   '--assignee-id', main, '--status', 'backlog',
                   input='MAIN delegates features and receives verified results.')
        state['main_issue_id'] = root['id']
        save_state()
    cli('issue', 'subscriber', 'add', root['id'], '--user', 'CEO')
    return root


def execute(config, issue, state, save_state):
    validate(config)
    repo = repo_root()
    check_repo(repo, config)
    if not issue.get('project_id'):
        state['project_id'] = state.get('project_id') or cli('project', 'create', '--title', config['repository'].rstrip('/').rsplit('/', 1)[-1].removesuffix('.git'), '--repo', config['repository'])['id']
        save_state()
        cli('issue', 'update', issue['id'], '--project', state['project_id'], '--no-start')
        issue['project_id'] = state['project_id']
    root = main_root(config, issue, state, save_state)
    developer = agent(config, 'developer', issue)
    reviewer = agent(config, 'reviewer', issue)
    if reviewer in (developer, root['assignee_id']):
        raise ValueError('Select distinct MAIN and Reviewer agents, and distinct Developer and Reviewer agents.')
    command = deploy(config, issue, root)
    return {'root_issue_id': root['id'], 'developer_id': developer, 'reviewer_id': reviewer,
            'command': command, 'inputs': '--thread REQUEST_UUID --config <batch-issues-JSON>'}


def update(config, issue, state):
    main_id = state.get('main_issue_id')
    if not main_id:
        raise ValueError('The installation checkpoint has no MAIN issue ID; do not create another MAIN.')
    root = cli('issue', 'get', main_id)
    deploy(config, issue, root, refresh_split=False)


def deploy(config, issue, root, *, refresh_split=True):
    extension = Path(config.get('project_extension') or Path(__file__).with_name('project.py')).expanduser()
    if config.get('project_extension') and not extension.is_file():
        raise ValueError('Configured project extension is missing; refusing an uncustomized installation: ' + str(extension))
    repo = repo_root()
    check_repo(repo, config)
    project = cli('project', 'get', issue['project_id'])
    if root['workspace_id'] != issue['workspace_id'] or root['project_id'] != issue['project_id'] or project['workspace_id'] != issue['workspace_id']:
        raise ValueError('The selected root and project must belong to the target workspace/project.')
    if root.get('assignee_type') != 'agent':
        raise ValueError('The MAIN root must be assigned to a MAIN agent.')
    link_config(root['id'], config_ref(issue))
    exclude_local(repo)
    destination = repo / '.agents' / 'skills'
    name = 'multica-featssship-' + issue['project_id'][:8]
    command_name = config.get('delegation_sop', name)
    build('delegation', destination / name, name=command_name)
    # Shipping children run their own copies. Split runs use the shared entrypoint.
    build('feature', destination / skill_name('feature'))
    split = destination / skill_name('split-feature')
    if refresh_split or not split.exists():
        build('split-feature', split)
    if extension.exists():
        import importlib.util
        spec = importlib.util.spec_from_file_location('featssship_project', extension)
        project_hooks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(project_hooks)
        project_hooks.install(repo, config)
    if not config.get('preserve_main_content', False):
        # Replace only this installer's context block, preserving project context.
        project_text = re.sub(re.escape(START) + r'.*?' + re.escape(END), '', project.get('description') or '', flags=re.S)
        if project_text != (project.get('description') or ''):
            cli('project', 'update', project['id'], '--description', project_text)
        root_text = section(root.get('description'),
                            'MAIN drafts and delegates through the installed workflow and receives results.\n\nRun `' + shlex.join(['multica', 'sop', 'run', command_name]) + '` from the target repository root.')
        if extension.exists() and hasattr(project_hooks, 'main_description'):
            root_text = project_hooks.main_description(root.get('description'), config)
        title = 'MAIN DEV: ' + re.sub(r'^(?:MAIN DEV:\s*)+', '', root['title'])
        cli('issue', 'update', root['id'], '--title', title, '--description-stdin', '--no-start', input=root_text)
    return shlex.join(['multica', 'sop', 'run', command_name])
