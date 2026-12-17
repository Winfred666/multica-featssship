"""Renew the installed issue pair through the installer's native questionnaire."""
import json
from pathlib import Path

from featssship import active_pair, attachment, cli, config_ref, link_config, merge_patch, read_config
from install import validate
from thread import handoff_on_save, reply_parent, write_config
from upgrade import upgrade

ROLES = ('delegator', 'developer', 'reviewer')


def originals(context):
    issue, ref = context['issue'], context['reference']
    main = cli('issue', 'get', context['state']['main_issue_id'])
    if main.get('duplicate_of') or main['status'] in ('done', 'cancelled') or main.get('status_category') == 'closed':
        raise ValueError('The saved MAIN is closed.')
    if (main['project_id'] != issue['project_id'] or main['workspace_id'] != issue['workspace_id']
            or main['assignee_id'] != ref['installed_delegator_id'] or config_ref(main) != ref
            or ref['issue_id'] != issue['id']):
        raise ValueError('Check the saved Install and MAIN project, role and settings bindings.')
    return {'install': issue, 'main': main}


def start(args, context):
    """```dot
    digraph next_stage { originals -> draft [label="Copy issue text and effective settings"]; }
    ```"""
    state = context['state']
    state.pop('reply_parent', None)
    if not reply_parent(context):
        raise ValueError('Use --thread with the stage request on the active Install issue.')
    draft = {key: {field: issue.get(field) or '' for field in ('title', 'description')}
             for key, issue in originals(context).items()}
    settings = dict(context['config'])
    for role in ROLES:
        settings[role] = dict(settings[role], id=settings.pop('installed_' + role + '_id'))
    path = active_pair(context['repo'], context['issue']['project_id']).with_suffix('.draft.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(draft, settings=settings, stage=args.stage), ensure_ascii=False, indent=2))
    state.pop('change_request', None)
    state['stage'] = dict(name=args.stage, draft=str(path), reference={
        'issue_id': context['issue_id'], 'filename': 'featssship-next-stage.json'})


def view(context):
    state = context['state']
    stage = state['stage']
    return {'instruction': f"Draft {stage['name']!r} from the current pair and settings in {stage['draft']}. "
            'Tailor install.title, install.description, main.title and main.description to this stage. '
            'Preserve roles, project duties, E2E, resource setup and local guidance. Omit secrets. '
            'Edit that file and publish --patch \'{}\', or pass a JSON merge patch. Arrays replace whole lists.\n'
            + state.get('change_request', '')}


def publish(context, patch):
    stage = context['state']['stage']
    path = Path(stage['draft'])
    draft = merge_patch(json.loads(path.read_text()), patch)
    if set(draft) != {'install', 'main', 'stage', 'settings'} or draft['stage'] != stage['name']:
        raise ValueError('Keep the requested stage name.')
    for key, original in originals(context).items():
        if not isinstance(draft[key], dict) or set(draft[key]) != {'title', 'description'}:
            raise ValueError('Supply the title and description for ' + key + '.')
        for field in ('title', 'description'):
            value = draft[key].get(field)
            if not isinstance(value, str) or not value.strip() or value == original.get(field):
                raise ValueError(f'Draft a new {key}.{field} for this stage.')
    settings = draft['settings']
    validate(settings)
    for key in ('repository', 'parent_branch'):
        if settings.get(key) != context['config'].get(key):
            raise ValueError('Keep the current MAIN checkout and ' + key + '.')
    for role in ROLES:
        key = 'installed_' + role + '_id'
        if settings[role].get('id') != context['reference'][key] or key in settings:
            raise ValueError('Keep the installed ' + role + ' ID.')
    if context['issue']['status'] == 'done':
        cli('issue', 'status', context['issue_id'], 'in_progress', '--no-start')
    write_config(context, stage['reference'], draft, context['state'].get('change_request', 'Proposed Install, MAIN and settings.'))
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2))
    stage['revision'] = attachment(stage['reference'])['id']


def review(context):
    if proposal := context['state'].get('stage'):
        row = attachment(proposal['reference'])
        return {'instruction': f"Confirm the new pair, settings and upgrade for {proposal['name']}. "
                f"[Review the draft]({row['markdown_url']})"}
    return {'instruction': 'Confirm configuration.'}


def repair(context):
    return {'instruction': context['state']['stage']['error'] +
            '\nInstaller: resolve this error and resume. Preserve the originals and saved successors.'}


def successors(context, history):
    stage = context['state']['stage']
    if attachment(stage['reference'])['id'] != stage['revision']:
        raise ValueError('The published stage draft changed after review.')
    draft = read_config(stage['reference'])
    pair = {}
    for role, original in originals(context).items():
        entry = draft[role]
        if role not in stage:
            created = cli('issue', 'create', '--project', original['project_id'], '--status', 'backlog',
                          '--assignee-id', original['assignee_id'], '--title', entry['title'],
                          '--description-stdin', input=entry['description'])
            stage[role] = created['id']
            context['save_state']()
        issue = pair[role] = cli('issue', 'get', stage[role])
        expected = {k: original[k] for k in ('assignee_type', 'assignee_id', 'project_id', 'workspace_id')}
        for field, value in (expected | entry).items():
            if issue.get(field) != value:
                raise ValueError(f"Successor {issue['id']} has unexpected {field}.")
        if issue.get('parent_issue_id') or issue.get('duplicate_of') or issue['status'] in ('cancelled', 'done'):
            raise ValueError(f"Successor {issue['id']} must be an open independent issue.")
    installer, main = pair['install'], pair['main']
    ref = dict(context['reference'], issue_id=installer['id'])
    if not any(row['filename'] == ref['filename'] for row in installer.get('attachments', [])):
        write_config(context, ref, draft['settings'], 'Confirmed stage settings.')
    link_config(installer['id'], ref)
    cli('issue', 'subscriber', 'add', main['id'], '--user', 'CEO')
    key = 'sop.' + context['skill']
    retained = dict(status='finished', workdir=str(context['repo']), main_issue_id=main['id'], history=history,
                    runtime=['multica', 'sop', 'run', context['skill']])
    link_config(installer['id'], retained, key)
    installer = cli('issue', 'get', installer['id'])
    config = read_config(ref)
    if config_ref(installer) != ref or config_ref(installer, key) != retained:
        raise ValueError('Check the successor Install settings and MAIN binding.')
    if config != draft['settings'] | {k: v for k, v in ref.items() if k.startswith('installed_')}:
        raise ValueError('The new Install attachment does not match the confirmed settings.')
    return config, installer, main


def retire(history, pair):
    """Move earlier marks too. Multica accepts only one level of duplicates."""
    for role in ('main', 'install'):
        for previous in history:
            old = cli('issue', 'get', previous[role])
            target = (old.get('duplicate_of') or {}).get('id')
            if target == pair[role]:
                continue
            if target != (None if previous == history[-1] else history[-1][role]):
                raise ValueError('Unexpected duplicate target on ' + old['id'])
            cli('issue', 'update', old['id'], '--duplicate-of', pair[role], '--no-start')
            if (cli('issue', 'get', old['id']).get('duplicate_of') or {}).get('id') != pair[role]:
                raise ValueError('Duplicate mark was not recorded on ' + old['id'])


def advance(args, context):
    """```dot
    digraph advance { upgrade -> successors -> install -> verify -> retire;
        upgrade -> repair; successors -> repair; install -> repair; verify -> repair; retire -> repair; }
    ```"""
    state = context['state']
    stage = state['stage']
    history = [*state.get('history', []), dict(install=context['issue_id'], main=state['main_issue_id'])]
    try:
        if not stage.get('activated'):
            upgrade(args, context, lambda: successors(context, history))
            stage['activated'] = True
            context['save_state']()
            Path(stage['draft']).unlink(missing_ok=True)
        retire(history, stage)
    except (ValueError, OSError, RuntimeError) as error:
        stage['error'] = str(error)
        if args.event == 'confirm':
            handoff_on_save(context, context['agent_id'], 'Stage repair: ' + ' '.join(str(error).splitlines()))
        return {'phase': 'repair'}
    state['successors'] = {key: stage[key] for key in ('install', 'main')}
    state.pop('stage')
    return {'phase': 'retired', 'this_round_reply_guidance': 'End this turn silently.'}
