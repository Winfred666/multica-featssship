#!/usr/bin/env python3
"""README installer: edit one config, then install after human confirmation."""
import json
import re
from pathlib import Path
import shlex
import sys

from featssship import check_repo, cli, config_ref, exclude_local, feature_branch, git, link_config, repo_root
from guardrails import equip
from packages import build, skill_name
from role_tools import provision

START, END = '<!-- featssship:installation -->', '<!-- /featssship:installation -->'


DUTIES = {'delegator': 'Draft and delegate features with the repository-local featssship skill and receive results. For human-approved experiments, run the MAIN integration handoff on the existing pair.',
          'developer': 'Own only development: implement, test, correct and submit via the selected repository-local workflow. In experiments, answer the addressed development questionnaire when finished; do not run the Reviewer SoP.',
          'reviewer': 'Own review and completion via the selected repository-local workflow. Return shipping corrections to Developer. For experiments, measure each revision once and report to MAIN. Never integrate or push experiments to main.'}

ROLE_DEFAULTS = {
    'developer': {
        'instructions': 'Use CodeGraph to understand the repository.',
        'mcp_config': {'mcpServers': {
            'codegraph': {'command': 'codegraph', 'args': ['serve', '--mcp']},
            'context7': {'command': 'npx', 'args': ['-y', '@upstash/context7-mcp@4.9.9']},
        }},
    },
    'reviewer': {
        'instructions': 'Use Playwright and visualization tools for thorough live end-to-end testing. '
                        'Provide visual artifacts and keep test code in the repository clean.',
        'mcp_config': {'mcpServers': {
            'playwright': {'command': 'npx', 'args': ['-y', '@playwright/mcp@0.0.87',
                                                      '--headless', '--isolated', '--caps', 'vision,pdf']},
        }},
    },
}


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
            **{role: {'name': 'Featssship ' + label, **settings, **ROLE_DEFAULTS.get(role, {})}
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


def managed_servers(role, settings):
    defaults = ROLE_DEFAULTS[role]['mcp_config']['mcpServers']
    servers = settings.get('mcp_config', ROLE_DEFAULTS[role]['mcp_config']).get('mcpServers', {})
    return {k: v for k, v in defaults.items() if servers.get(k) == v}


def role_tools(role, settings, issue, existing=None):
    requested = settings.get('mcp_config', ROLE_DEFAULTS[role]['mcp_config'])
    servers = requested.get('mcpServers', {})
    managed = managed_servers(role, settings)
    if not managed:
        return requested
    if existing:
        assigned = {s['name'] for s in cli('agent', 'mcp', 'list', existing['id'])}
        saved = existing.get('mcp_config') or {}
        servers = saved.get('mcpServers', {})
        managed = {k: v for k, v in managed.items() if k == 'codegraph' or (k not in assigned and servers.get(k, v) == v)}
    runtime = (existing or settings)['runtime_id']
    if managed and runtime != cli('agent', 'get', issue['assignee_id'])['runtime_id']:
        raise ValueError(f'{role}: cannot provision remote runtime {runtime} from the installer. Run on that runtime or supply an explicit MCP configuration.')
    resolved = provision(repo_root(), managed, issue.get('runtime_path'))
    if not existing:
        return {**requested, 'mcpServers': servers | resolved}
    if existing.get('mcp_config_redacted'):
        return
    resolved = {k: v for k, v in resolved.items() if k not in assigned and k not in servers}
    if resolved:
        payload = {**saved, 'mcpServers': resolved | servers}
        cli('agent', 'update', existing['id'], '--mcp-config-stdin', input=json.dumps(payload))


def agent(config, role, issue):
    key = 'installed_' + role + '_id'
    selected = config.get(key) or config.get(role, {}).get('id')
    reused = bool(selected)
    if not selected:
        settings = ROLE_DEFAULTS.get(role, {}) | config[role]
        words = ['agent', 'create', '--name', settings['name'], '--runtime-id', settings['runtime_id'],
                 '--model', settings['model'], '--instructions', settings.get('instructions', DUTIES[role])]
        if role in ROLE_DEFAULTS:
            words += ['--description', DUTIES[role]]
        payload = None
        if 'mcp_config' in settings:
            words.append('--mcp-config-stdin')
            payload = json.dumps(role_tools(role, settings, issue) if role in ROLE_DEFAULTS else settings['mcp_config'])
        if settings.get('thinking_level'):
            words += ['--thinking-level', settings['thinking_level']]
        created = cli(*words, input=payload)
        selected = created['id']
    if config.get(key) != selected:
        reference = {**config_ref(issue), key: selected}
        link_config(issue['id'], reference)
        issue['metadata']['featssship.config'] = reference
    data = cli('agent', 'get', selected)
    if not data.get('runtime_id') or data.get('workspace_id') != issue['workspace_id']:
        raise ValueError('Select an agent bound to a runtime in the target workspace.')
    if reused and role in ROLE_DEFAULTS:
        role_tools(role, config.get(role, {}), issue, data)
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
    check_repo(repo, config, parent=True)
    if not issue.get('project_id'):
        state['project_id'] = state.get('project_id') or cli('project', 'create', '--title', config['repository'].rstrip('/').rsplit('/', 1)[-1].removesuffix('.git'), '--repo', config['repository'])['id']
        save_state()
        cli('issue', 'update', issue['id'], '--project', state['project_id'], '--no-start')
        issue['project_id'] = state['project_id']
    root = main_root(config, issue, state, save_state)
    issue['runtime_path'] = state.get('runtime_path')
    developer = agent(config, 'developer', issue)
    reviewer = agent(config, 'reviewer', issue)
    if reviewer in (developer, root['assignee_id']):
        raise ValueError('Select distinct MAIN and Reviewer agents, and distinct Developer and Reviewer agents.')
    if 'codegraph' not in managed_servers('developer', config.get('developer', {})):
        if git(repo, 'config', '--local', '--default', '', '--get', 'featssship.codegraph'):
            git(repo, 'config', '--local', '--unset', 'featssship.codegraph')
    command = deploy(config, issue, root)
    return {'root_issue_id': root['id'], 'developer_id': developer, 'reviewer_id': reviewer,
            'command': command, 'inputs': '--thread REQUEST_UUID --config <batch-issues-JSON>'}


def update(config, issue, state):
    main_id = state.get('main_issue_id')
    if not main_id:
        raise ValueError('The installation checkpoint has no MAIN issue ID; do not create another MAIN.')
    root = cli('issue', 'get', main_id)
    deploy(config, issue, root, refresh_split=False)


def project_hooks(config, directory):
    extension = Path(config.get('project_extension') or directory / 'project.py').expanduser()
    if config.get('project_extension') and not extension.is_file():
        raise ValueError('Configured project extension is missing; refusing an uncustomized installation: ' + str(extension))
    if extension.is_file():
        import importlib.util
        spec = importlib.util.spec_from_file_location('featssship_project', extension)
        hooks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hooks)
        return hooks


def bundles(project_id, config):
    name = 'multica-featssship-' + project_id[:8]
    return {'delegation': (name, config.get('delegation_sop', name)),
            **{role: (skill_name(role), skill_name(role)) for role in ('feature', 'split-feature')}}


def prepare_repository(config, issue, root):
    repo = repo_root()
    check_repo(repo, config, parent=True)
    project = cli('project', 'get', issue['project_id'])
    if root['workspace_id'] != issue['workspace_id'] or root['project_id'] != issue['project_id'] or project['workspace_id'] != issue['workspace_id']:
        raise ValueError('The selected root and project must belong to the target workspace/project.')
    if root.get('assignee_type') != 'agent':
        raise ValueError('The MAIN root must be assigned to a MAIN agent.')
    exclude_local(repo)
    equip(repo, config)
    return repo, project


def deploy(config, issue, root, *, refresh_split=True, installer=None):
    hooks = project_hooks(config, installer or Path(__file__).parent)
    repo, project = prepare_repository(config, issue, root)
    link_config(root['id'], config_ref(issue))
    workflows = bundles(issue['project_id'], config)
    command_name = workflows['delegation'][1]
    for role, (folder, name) in workflows.items():
        destination = repo / '.agents/skills' / folder
        if role != 'split-feature' or refresh_split or not destination.exists():
            build(role, destination, name=name if role == 'delegation' else None)
    if hooks:
        hooks.install(repo, dict(config, install_issue_id=issue.get('id'), main_issue_id=root['id']))
    if not installer and not config.get('preserve_main_content', False):
        project_text = re.sub(re.escape(START) + r'.*?' + re.escape(END), '', project.get('description') or '', flags=re.S)
        if project_text != (project.get('description') or ''):
            cli('project', 'update', project['id'], '--description', project_text)
        root_text = section(root.get('description'),
                            'MAIN drafts and delegates through the installed workflow and receives results.\n\nRun `' + shlex.join(['multica', 'sop', 'run', command_name]) + '` from the target repository root.')
        if hasattr(hooks, 'main_description'):
            root_text = hooks.main_description(root.get('description'), config)
        title = 'MAIN DEV: ' + re.sub(r'^(?:MAIN DEV:\s*)+', '', root['title'])
        cli('issue', 'update', root['id'], '--title', title, '--description-stdin', '--no-start', input=root_text)
    return shlex.join(['multica', 'sop', 'run', command_name])


if __name__ == '__main__':
    config, issue, main = json.load(sys.stdin)
    installer = build('installation', repo_root() / '.agents/skills' / skill_name('installation'))
    deploy(config, issue, main, installer=installer)
