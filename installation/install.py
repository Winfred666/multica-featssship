"""README installer: edit one config, then install after human confirmation."""
from contextlib import ExitStack
import json
from pathlib import Path
import shlex
import subprocess
import sys

import exp_layout
from featssship import (ROLE_IDS, active_pair, attachment, check_active, check_repo, cli, config_ref, exclude_local,
                        feature_branch, git, link_config, read_config, repo_root, run, with_docs)
from guardrails import equip, preflight
from project_python import check_python, link_feature, runtime
from packages import build, bundles, declared_name, skill_name
from role_tools import provision, runtime_path
from thread import save_update
from uninstall import worktrees

DUTIES = {'delegator': 'Draft and delegate features with the repository-local featssship skill and receive results. For human-approved experiments, run the MAIN integration handoff on the existing pair.',
          'developer': 'Own only development: implement, test, correct and submit via the selected repository-local workflow. In experiments, answer the addressed development questionnaire when finished; do not run the Reviewer SoP.',
          'reviewer': 'Own review and completion via the selected repository-local workflow. Return shipping corrections to Developer. For experiments, diagnose failed checks and report passing submissions to MAIN. Never accept tampering as a pass. Never integrate or push experiments to main.'}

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


def defaults(issue):
    source = cli('agent', 'get', issue['assignee_id'])
    settings = {key: source.get(key, '') for key in ('runtime_id', 'model', 'thinking_level')}
    minimal = ('Does this use native OS/library primitives rather than DIY parsers or ad-hoc glue? '
               'If a workaround leaks, demand a simpler mechanism—never edge-case patches. '
               'Delete superseded code and docs; keep only minimal contract tests and self-explanatory code.')
    return {'repository': '', 'parent_branch': 'main', 'manual': True,
            'review_question_profiles': {
                'minimal': minimal,
                'simplify': minimal + ' Require full-diff line counts (deletions>additions). Reject unrelated churn.'},
            **{role: {'name': 'Featssship ' + label, **settings, **ROLE_DEFAULTS.get(role, {})}
               for role, label in (('delegator', 'Delegator'), ('developer', 'Developer'), ('reviewer', 'Reviewer'))},
            'directions': with_docs([{'name': 'main', 'type': 'dev', 'scope': '.', 'questions': [],
                                      'test_command': '', 'branch_prefix': 'feat/main'}])}


def validate(config):
    if not isinstance(config.get('manual', True), bool):
        raise ValueError('manual must be true or false.')
    def required(data, key):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(key + ' is required; fill the installation config before confirming.')
    required(config, 'repository')
    if 'verify_command' in config:
        required(config, 'verify_command')
    if not isinstance(config.get('directions'), list) or not config['directions']:
        raise ValueError('Configure at least one direction.')
    config['directions'] = with_docs(config['directions'])
    exp_layout.defaults(config)
    names = set()
    for direction in config['directions']:
        required(direction, 'name')
        if direction.get('type', 'dev') == 'dev':
            required(direction, 'scope')
            required(direction, 'test_command')
            questions = direction.get('questions')
            if not isinstance(questions, list) or not questions or any(not isinstance(q, str) or not q.strip() for q in questions):
                raise ValueError('DEV questions must be a nonempty list of strings.')
        elif direction['type'] != 'exp':
            raise ValueError('Direction type must be dev or exp.')
        elif 'reviewer_id' in direction:
            required(direction, 'reviewer_id')
        if 'developer_id' in direction:
            required(direction, 'developer_id')
        direction.setdefault('branch_prefix', 'feat/' + direction['name'])
        feature_branch(direction, 'example')
        if direction['name'] in names:
            raise ValueError('Direction names must be distinct.')
        names.add(direction['name'])
    for role in ROLE_IDS:
        if not config.get(role, {}).get('id'):
            for key in ('name', 'runtime_id'):
                required(config.get(role, {}), key)
            if not isinstance(config[role].get('model'), str):
                raise ValueError(role + '.model must be a string; blank inherits the runtime default.')


def managed_servers(role, settings):
    defaults = ROLE_DEFAULTS.get(role, {}).get('mcp_config', {})
    requested = settings.get('mcp_config', defaults).get('mcpServers', {})
    return {k: v for k, v in defaults.get('mcpServers', {}).items() if requested.get(k) == v}


def missing_servers(role, settings, existing):
    servers = managed_servers(role, settings)
    if not servers or not existing:
        return servers
    if existing.get('mcp_config_redacted'):
        return {}
    saved = (existing.get('mcp_config') or {}).get('mcpServers', {})
    assigned = {s['name'] for s in cli('agent', 'mcp', 'list', existing['id'])}
    return {name: spec for name, spec in servers.items() if name not in saved and name not in assigned}


def role_tools(role, settings, issue, existing=None):
    missing = missing_servers(role, settings, existing)
    if not missing:
        return None if existing else settings.get('mcp_config')
    runtime = (existing or settings)['runtime_id']
    if runtime != cli('agent', 'get', issue['assignee_id'])['runtime_id']:
        raise ValueError(f'{role}: cannot provision remote runtime {runtime} from the installer. Run on that runtime or supply an explicit MCP configuration.')
    resolved = provision(repo_root(), missing, issue.get('runtime_path'))
    config = (existing or settings).get('mcp_config') or {}
    return {**config, 'mcpServers': config.get('mcpServers', {}) | resolved}


def live_agent(selected, issue, *, required=True):
    data = cli('agent', 'get', selected)
    if (data['id'] == selected and data['workspace_id'] == issue['workspace_id']
            and data.get('runtime_id') and not data.get('archived_at')):
        return data
    if required:
        raise ValueError(f'{selected} is archived or unavailable. Select a live agent on a runtime in this workspace.')


def agent(role, settings, issue, existing):
    settings = ROLE_DEFAULTS.get(role, {}) | settings
    fields = {'model': settings.get('model'), 'instructions': settings.get('instructions', DUTIES[role])}
    if role in ROLE_DEFAULTS:
        fields['description'] = DUTIES[role]
    if settings.get('thinking_level'):
        fields['thinking_level'] = settings['thinking_level']
    tools = role_tools(role, settings, issue, existing)
    if existing:
        fields = {key: value for key, value in fields.items() if value and key in existing and not existing[key]}
        if not fields and tools is None:
            return existing['id']
        words = ['agent', 'update', existing['id']]
    else:
        words = ['agent', 'create', '--name', settings['name'], '--runtime-id', settings['runtime_id']]
    for key, value in fields.items():
        words += ['--' + key.replace('_', '-'), value]
    if tools is not None:
        words.append('--mcp-config-stdin')
    result = cli(*words, input=json.dumps(tools) if tools is not None else None)
    return existing['id'] if existing else live_agent(result['id'], issue)['id']


def existing_agents(issue, config, previous, *, overrides=frozenset(), keep=None):
    selected = {role: config[role].get('id') for role in ROLE_IDS if role in config}
    live = {uid: live_agent(uid, issue) for uid in overrides | set(selected.values()) if uid}
    existing = {role: live.get(uid) for role, uid in selected.items()}
    for role in selected:
        key = ROLE_IDS[role]
        if not existing[role] and previous.get(key) and config[role] == previous[role]:
            existing[role] = live_agent(previous[key], issue, required=bool(keep))
    return existing


def provisioning_path(issue, config, previous):
    roles = {role: config.get(role, {}) for role in ROLE_DEFAULTS}
    existing = existing_agents(issue, roles, previous)
    if any(missing_servers(role, settings, existing[role]) for role, settings in roles.items()):
        return runtime_path()


def resolve_roles(context, config, previous, *, keep=None):
    validate(config)
    issue, repo = context['issue'], context['repo']
    check_repo(repo, config, parent=True)
    exp_layout.layout(repo, config)
    issue['runtime_path'] = context['state'].get('runtime_path')
    developers = {d['developer_id'] for d in config['directions'] if 'developer_id' in d}
    exp = [d for d in config['directions'] if d.get('type') == 'exp' and 'reviewer_id' in d]
    existing = existing_agents(issue, config, previous, overrides=developers | {d['reviewer_id'] for d in exp}, keep=keep)
    main, developer, reviewer = ((existing[role] or {}).get('id') for role in ROLE_IDS)
    if (reviewer and reviewer in developers | {main, developer}
            or any(d['reviewer_id'] in (main, d.get('developer_id', developer)) for d in exp)):
        raise ValueError('Select distinct MAIN and Reviewer agents, and distinct Developer and Reviewer agents.')
    if keep:
        if any(not existing[role] or existing[role]['id'] != keep[key] for role, key in ROLE_IDS.items()):
            raise ValueError('The configuration changes the installed roles.')
        return keep
    roles = {ROLE_IDS['delegator']: main} if main and main == developer else {}
    for role, key in ROLE_IDS.items():
        if key not in roles:
            roles[key] = agent(role, config[role], issue, existing[role])
    if 'codegraph' not in managed_servers('developer', config['developer']) and git(
            repo, 'config', '--local', '--default', '', '--get', 'featssship.codegraph'):
        git(repo, 'config', '--local', '--unset', 'featssship.codegraph')
    return roles


def installed_main(context, config):
    issue, saved = context['issue'], context['state'].get('main_issue_id')
    main = cli('issue', 'get', saved) if saved else {}
    binding = config_ref(main) or {}
    if (not binding.get('attachment_id') or not context['reference'].items() <= binding.items()
            or main['project_id'] != issue['project_id'] or main['workspace_id'] != issue['workspace_id']
            or not set(ROLE_IDS.values()) <= binding.keys() or main['status'] in ('failed', 'done', 'cancelled', 'archived')
            or main.get('archived_at') or main.get('duplicate_of') or main.get('status_category') == 'closed'
            or main.get('assignee_type') != 'agent' or main.get('assignee_id') != binding['installed_delegator_id']):
        raise ValueError('No usable saved MAIN.')
    check_active(main, 'main')
    context['previous'] = read_config(binding, issue)
    check_repo(context['repo'], context['previous'], parent=True)
    resolve_roles(context, config, context['previous'], keep=binding)
    return main


def create_main(context, config):
    issue, state = context['issue'], context['state']
    ref = context['reference']
    context['binding'] = dict(ref, attachment_id=attachment(ref, issue)['id'], **resolve_roles(context, config, {}))
    name = config['repository'].rstrip('/').rsplit('/', 1)[-1].removesuffix('.git')
    if not issue.get('project_id'):
        state['project_id'] = state.get('project_id') or cli('project', 'create', '--title', name, '--repo', config['repository'])['id']
        context['save_state']()
        cli('issue', 'update', issue['id'], '--project', state['project_id'], '--no-start')
        issue['project_id'] = state['project_id']
    main = context['binding']['installed_delegator_id']
    command = shlex.join(['multica', 'sop', 'run', bundles(issue['project_id'], config)['delegation'][1]])
    root = cli('issue', 'create', '--title', f'MAIN DEV: {name} feature ship',
               '--description-stdin', '--parent', issue['id'], '--project', issue['project_id'], '--allow-duplicate',
               '--assignee-id', main, '--status', 'backlog',
               input=f'MAIN delegates features and receives results. Run `{command}` from the target repository root.')
    state['main_issue_id'] = root['id']
    context['save_state']()
    return root


def bind(context, issue, main_id):
    repo, source = context['repo'], context['source']
    path = active_pair(repo, issue['project_id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    link = active_pair(source, issue['project_id']) if source else None
    if link and link.resolve() != path:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(install=issue['id'], main=main_id, target=str(repo), source=str(source) if source else None)))
    temporary.replace(path)


def activate(context, issue, main):
    cli('issue', 'subscriber', 'add', main['id'], '--user', 'CEO')
    link_config(main['id'], context['binding'])
    link_config(issue['id'], context['binding'])
    bind(context, issue, main['id'])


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


def launch(repo, script, config, issue, main, *args):
    run(runtime(repo, config), '-E', str(script), *args, cwd=repo, input=json.dumps([config, issue, main]))


def deploy(config, issue, root, *, installer=None):
    installation = installer or Path(__file__).parent
    hooks = project_hooks(config, installation)
    repo = repo_root()
    check_repo(repo, config, parent=True)
    project = cli('project', 'get', issue['project_id'])
    if root['workspace_id'] != issue['workspace_id'] or root['project_id'] != issue['project_id'] or project['workspace_id'] != issue['workspace_id']:
        raise ValueError('The selected root and project must belong to the target workspace/project.')
    if root.get('assignee_type') != 'agent':
        raise ValueError('The MAIN root must be assigned to a MAIN agent.')
    exclude_local(repo)
    directory = repo / '.agents/skills'
    workflows = bundles(issue['project_id'], config, installed=directory if installer else None)
    folder, command_name = workflows['delegation']
    guide = directory / folder / 'SKILL.md'
    if installer and config_ref(root) and guide.is_file() and declared_name(guide) != command_name:
        raise ValueError('An update cannot rename the active delegation command.')
    skills = [installation]
    for role, (folder, name) in workflows.items():
        skills.append(build(role, directory / folder, name=name if role == 'delegation' else None))
    settings = dict(config, install_issue_id=issue.get('id'), main_issue_id=root['id'])
    if command := config.get('verify_command'):
        result = subprocess.run(command, shell=True, cwd=repo, env=check_python(repo, config),
                                input=json.dumps(settings), text=True, capture_output=True)
        if result.returncode:
            raise ValueError(f'Project verification failed (exit {result.returncode}).')
    equip(repo, dict(config, skills=skills))
    if hooks:
        hooks.install(repo, settings)
        if not installer and not config.get('preserve_main_content') and hasattr(hooks, 'main_description'):
            cli('issue', 'update', root['id'], '--description-stdin', '--no-start',
                input=hooks.main_description(root.get('description'), config))
    exp_layout.layout(repo, config, create=True)
    if installer:
        feature = Path('.agents/skills') / workflows['feature'][0]
        for tree in worktrees(repo):
            if tree.parent == repo / '.git/featsship' and (tree / feature / 'SKILL.md').is_file():
                link_feature(repo / feature, tree)
    return shlex.join(['multica', 'sop', 'run', command_name])


if __name__ == '__main__':
    config, issue, main = json.load(sys.stdin)
    repo = repo_root()
    if sys.argv[1:] == ['--restore']:
        if hooks := project_hooks(config, repo / '.agents/skills' / skill_name('installation')):
            hooks.install(repo, dict(config, install_issue_id=issue, main_issue_id=main))
        sys.exit()
    if sys.argv[1:] == ['--initial']:
        preflight(repo, config)
        deploy(config, issue, main)
    else:
        updated = dict(config, directions=with_docs(config['directions']))
        exp_layout.defaults(updated)
        previous = config_ref(main) if updated != config else None
        if previous:
            ref = dict(issue_id=issue['id'], filename=previous['filename'])
            current = read_config(ref, issue)
            for direction in current['directions']:
                direction.setdefault('branch_prefix', 'feat/' + direction['name'])
            if attachment(ref, issue)['id'] != previous['attachment_id'] or current != config:
                command = shlex.join(['multica', 'sop', 'run', skill_name('installation'), 'update', '--issue', issue['id']])
                sys.exit('The installed controller would overwrite the settings migration. From the merged featssship '
                         f'source root, run `MULTICA_SOP_SKILL_ROOTS="$PWD" {command}` with the same patch.')
        installer = build('installation', repo / '.agents/skills' / skill_name('installation'), settings=config)
        deploy(dict(updated), issue, main, installer=installer)
        if previous:
            with ExitStack() as undo:
                save_update(issue, main, undo, updated)
                undo.pop_all()
