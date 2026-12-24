"""Renew the installed issue pair through the installer's native questionnaire."""
import json
from pathlib import Path

from featssship import active_pair, attachment, cli, config_ref, link_config, merge_patch, read_config, run
from guardrails import preflight
from install import activate, bind, defaults, resolve_roles, validate
from thread import handoff_on_save, reply_parent, write_config
from upgrade import INSTALLER, checkouts, sync


def available_settings(issue, reference):
    try:
        return read_config(reference, issue)
    except (KeyError, ValueError):
        return {}


def previous_settings(issue):
    ref = config_ref(issue) or {}
    return available_settings(issue, ref) if ref.get('attachment_id') else {}


def start(args, context):
    """```dot
    digraph next_stage { originals -> draft [label="Copy issue text and effective settings"]; }
    ```"""
    checkouts(context)
    state = context['state']
    state.pop('reply_parent', None)
    if not reply_parent(context):
        raise ValueError('Use --thread with the stage request on the active Install issue.')
    saved = state.get('main_issue_id')
    try:
        main = cli('issue', 'get', saved) if saved else {}
    except ValueError:
        main = {}
    if main and (main['project_id'], main['workspace_id']) != (context['issue']['project_id'], context['workspace_id']):
        main = {}
    draft = {key: {field: issue.get(field) or '' for field in ('title', 'description')}
             for key, issue in (('install', context['issue']), ('main', main))}
    config = available_settings(context['issue'], context['reference']) or defaults(context['issue'])
    preflight(context['repo'], config)
    path = active_pair(context['repo'], context['issue']['project_id']).with_suffix('.draft.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(draft, settings=config, stage=args.stage), ensure_ascii=False, indent=2))
    state.pop('change_request', None)
    state['stage'] = dict(name=args.stage, previous=main.get('id'), draft=str(path), reference={
        'issue_id': context['issue_id'], 'filename': 'featssship-next-stage.json'})


def view(context):
    state = context['state']
    stage = state['stage']
    return {'instruction': f"Draft {stage['name']!r} from the current pair and settings in {stage['draft']}. "
            'Tailor install.title, install.description, main.title and main.description to this stage. '
            'Edit settings including repository, role IDs and directions. Omit secrets. '
            'Edit that file and publish --patch \'{}\', or pass a JSON merge patch. Arrays replace whole lists.\n'
            + state.get('change_request', '')}


def publish(context, patch):
    stage = context['state']['stage']
    path = Path(stage['draft'])
    draft = merge_patch(json.loads(path.read_text()), patch)
    if set(draft) != {'install', 'main', 'stage', 'settings'} or draft['stage'] != stage['name']:
        raise ValueError('Keep the requested stage name.')
    for key in ('install', 'main'):
        if not all(draft[key].get(field, '').strip() for field in ('title', 'description')):
            raise ValueError('Supply the title and description for ' + key + '.')
    preflight(context['repo'], draft['settings'])
    validate(draft['settings'])
    ref = stage['reference']
    comment = write_config(context, ref, draft, context['state'].get('change_request', 'Proposed Install, MAIN and settings.'))
    ref['attachment_id'] = comment['attachments'][0]['id']
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2))
    return draft['settings']


def review(context):
    if proposal := context['state'].get('stage'):
        row = attachment(proposal['reference'])
        return {'instruction': f"Confirm the new Install, MAIN and settings for {proposal['name']}. "
                f"[Review the draft]({row['markdown_url']})"}
    row = attachment(context['reference'])
    return {'instruction': f"Confirm [featssship-config.json]({row['markdown_url']}). This creates MAIN."}


def repair(context):
    return {'instruction': context['state']['stage']['error'] +
            '\nInstaller: resolve this error and resume. Preserve the originals and saved successors.'}


def successors(context):
    stage = context['state']['stage']
    draft = context['draft']
    config = draft['settings']
    saved = stage.get('roles')
    previous = config | saved if saved else context['previous']
    roles = stage['roles'] = resolve_roles(context, config, previous, keep=saved)
    project = context['issue']['project_id']
    pair = {}
    for role, assignee in (('install', context['agent_id']), ('main', roles['installed_delegator_id'])):
        entry = draft[role]
        if role not in stage:
            created = cli('issue', 'create', '--project', project, '--status', 'backlog', '--allow-duplicate',
                          '--assignee-id', assignee, '--title', entry['title'],
                          '--description-stdin', input=entry['description'])
            stage[role] = created['id']
            context['save_state']()
        issue = pair[role] = cli('issue', 'get', stage[role])
        if issue['project_id'] != project or issue['assignee_id'] != assignee or issue['status'] in ('cancelled', 'done'):
            raise ValueError(f"Check the saved successor {issue['id']}.")
    installer, main = pair['install'], pair['main']
    ref = dict(context['reference'], issue_id=installer['id'])
    if 'attachment_id' not in stage:
        comment = write_config(context, ref, config, 'Confirmed stage settings.')
        stage['attachment_id'] = comment['attachments'][0]['id']
    context['binding'] = dict(ref, attachment_id=stage['attachment_id'], **roles)
    return config, installer, main


def retire(history, pair):
    """Move earlier marks too. Multica accepts only one level of duplicates."""
    for previous in history:
        for role in ('main', 'install'):
            if old := previous.get(role):
                cli('issue', 'update', old, '--duplicate-of', pair[role], '--no-start')


def advance(args, context):
    """```dot
    digraph advance { sync -> successors -> install -> verify -> retire;
        sync -> repair; successors -> repair; install -> repair; verify -> repair; retire -> repair; }
    ```"""
    state = context['state']
    stage = state['stage']
    history = [*state.get('history', []), dict(install=context['issue_id'], main=stage['previous'])]
    try:
        if not stage.get('activated'):
            context['draft'] = read_config(stage['reference'])
            preflight(context['repo'], context['draft']['settings'])
            context['previous'] = previous_settings(context['issue'])
            with sync(context, lambda: successors(context)) as (issue, main, undo):
                activate(context, issue, main)
                undo.callback(bind, context, context['issue'], stage['previous'])
                retained = dict(status='finished', workdir=str(context['repo']), main_issue_id=main['id'],
                                history=history, runtime=['multica', 'sop', 'run', context['skill']])
                link_config(issue['id'], retained, 'sop.' + INSTALLER)
                result = json.loads(run('multica', 'sop', 'run', INSTALLER, '--issue', issue['id'], cwd=context['repo']))
                if result['status'] != 'finished':
                    raise ValueError('The new Install did not load its retained workflow.')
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
