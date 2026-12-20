"""MAIN drafts a batch; outer confirms dispatch or requests changes."""
import atexit
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import tempfile
from urllib.parse import quote
import uuid

from featssship import (DELEGATION_KEY, DISPATCH_KEY, attachment, check_main, cli, config_ref,
                        delegation_config, docs_direction, download_config, git, link_config, read_config)

from thread import handoff_on_save, write_config
from sop import Completed, FINISHED
from wrapper import delete_state

SOP_DISPLAY_NAME = 'multica-featssship-delegation'

FIELDS = {**dict.fromkeys(('name', 'request', 'direction', 'title', 'scope', 'github_issue', 'branch', 'review_question_profile', 'parent_branch', 'developer_id'), str),
          'manual': bool, 'experiment': dict, 'sandbox': dict, 'questions': list}
DRAFT_PROMPT = ('Read <file path>. Edit only issues offline. Use refresh --config-file PATH for human confirmation '
                'or hotpatch for one explicitly requested short patch. '
                'Route only explicitly requested documentation to DEV direction "<docs direction>". Split mixed requests into separate '
                'code and docs issues. No other direction may write Markdown. Keep READMEs brief and link to detailed docs.')
OUTER_PROMPT = 'Only a human can confirm. A human or MAIN can request changes.'
BATCH_CHANGED = ('stale_batch', 'This batch changed or was already dispatched.', 'Reload MAIN before continuing.')
REPLY_GUIDANCE = ('Reply in this thread in one short paragraph naming only fields changed in this draft or revision. '
                  'Omit unchanged settings and questions. End the turn after linking the current full config: ')


def dispatch_lock(common, name):
    locks = Path(common) / 'featsship' / 'locks'
    locks.mkdir(parents=True, exist_ok=True)
    lock = (locks / quote(name, safe='')).open('a')
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def request_lock(thread):
    common = git(Path(__file__).resolve().parent, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    return dispatch_lock(common, 'thread-' + thread)


def same_batch(main, context, state):
    current = config_ref(main, 'sop.' + context['skill']) or {}
    if any(current.get(key) != state.get(key) for key in ('status', 'draft', 'questionnaire')):
        return False
    pending = config_ref(main, DISPATCH_KEY) or {}
    return 'draft' in state or pending.get('draft_attachment_id') == context['revision']


def lock_current_batch(context, state):
    """Hold the request lock until the CLI saves the transition and its questionnaire."""
    thread = context['record']['thread']
    context['batch_lock'] = request_lock(thread)
    atexit.register(context['batch_lock'].close)
    main = cli('issue', 'get', context['issue_id'])
    if not same_batch(main, context, state):
        raise context['error'](*BATCH_CHANGED)
    if context['args'].event in ('refresh', 'request_changes'):
        if config_ref(main, DISPATCH_KEY + '.' + thread):
            raise ValueError('Resume the hotpatch on this request thread.')
        pending = config_ref(main, DISPATCH_KEY) or {}
        if pending.get('thread') == thread and any(item.get('issue_id') for item in pending.get('items', [])):
            raise ValueError('Children exist; resume dispatch instead of editing this batch.')


@contextmanager
def dispatch_checkpoint(context, thread):
    """Close the original batch under its request lock without publishing a transient FINISHED state."""
    state = context['initial']
    active = thread == context['record']['thread']
    with request_lock(thread):
        main = cli('issue', 'get', context['issue_id'])
        pending = config_ref(main, DISPATCH_KEY) or {}
        patch = config_ref(main, DISPATCH_KEY + '.' + thread)
        if active and not same_batch(main, context, state):
            if not patch or context['args'].event != 'hotpatch':
                raise context['error'](*BATCH_CHANGED)
            active = False
        yield pending, patch
        if active and same_batch(cli('issue', 'get', context['issue_id']), context, state):
            if 'revision' in context:
                cli('issue', 'metadata', 'delete', context['issue_id'], '--key', DISPATCH_KEY)
            if 'questionnaire' in state:
                state['questionnaire']['args'] = context['argv']
            delete_state(dict(context, state=state))


def save_progress(context):
    link_config(context['issue_id'], context['record'], context.get('dispatch_key', DISPATCH_KEY))


def batch_config(batch, context, *, hotpatch=False):
    envelope = {'source': context.get('batch_source') or config_ref(context['main']), 'main_issue_id': context['issue_id'],
                'dispatch_thread': context['record']['thread']}
    if (not isinstance(batch, dict) or set(batch) - {'issues', 'resolved', *envelope}
            or not isinstance(batch.get('issues'), list) or not batch['issues']
            or any(key in batch and batch[key] != value for key, value in envelope.items())):
        raise ValueError('Use {"issues": [{...}]} and keep source/owner/thread references unchanged.')
    if any(not isinstance(item, dict) or set(item) - set(FIELDS)
           or any(not isinstance(value, FIELDS[key]) for key, value in item.items()) for item in batch['issues']):
        raise ValueError('Each issues item accepts typed request fields: ' + ', '.join(FIELDS))
    if not hotpatch:
        return delegation_config(context['installed'], batch, **envelope)
    if len(batch['issues']) != 1:
        raise context['error']('invalid_input', 'Provide exactly one issue for hotpatch.')
    item = dict(batch['issues'][0], manual=False)
    supplied = item.pop('questions', [])
    item.pop('review_question_profile', None)
    config = delegation_config(context['installed'], {'issues': [item]}, **envelope)
    request, = config['resolved']
    if len(request.get('request', '').split()) > 80:
        raise context['error']('invalid_input', 'Shorten the hotpatch request to 80 words or fewer.')
    if any(not isinstance(q, str) or len(q.split()) > 30 for q in supplied + request['questions']):
        raise context['error']('invalid_input', 'Shorten each hotpatch question to 30 words or fewer.')
    if request['developer_id'] == request['reviewer_id']:
        raise context['error']('invalid_input', 'Choose a Developer distinct from the Reviewer.')
    return config


def delegation_ref(issue_id):
    return {'issue_id': issue_id, 'filename': 'featssship.delegation-' + str(uuid.uuid4()) + '.json'}


def publish(batch, context):
    config = batch_config(batch, context)
    write_config(context, context['reference'], config)
    link_config(context['issue_id'], context['reference'], DELEGATION_KEY)
    context['record'] = {'thread': config['dispatch_thread'],
                         'draft_attachment_id': attachment(context['reference'])['id']}
    save_progress(context)


def configured(context):
    """Pass dispatch its initial state without letting a rejected command overwrite the saved batch."""
    main, args = cli('issue', 'get', context['issue_id']), context['args']
    if main.get('duplicate_of') or main['status'] in ('done', 'cancelled') or main.get('status_category') == 'closed':
        raise Completed('MAIN is closed. End this turn silently.', target=FINISHED)
    check_main(context, main)
    source = config_ref(main)
    if not source or main['workspace_id'] != context['workspace_id'] or main['assignee_id'] != context['agent_id']:
        raise context['error']('wrong_agent', 'Use the configured MAIN and its native assignee.')
    context.update(main=main, reference=config_ref(main, DELEGATION_KEY), record=config_ref(main, DISPATCH_KEY) or {})
    state, context['state'] = context['state'], {}
    if state.get('status') and 'draft' not in state and not context['record']:
        raise context['error'](*BATCH_CHANGED)
    context['installed'] = read_config(source)
    if not state.get('status'):
        context['record'] = {}
    if (args.config is not None or not context['record']) and not state.get('draft'):
        if context['record']:
            raise ValueError('Use refresh to edit the current batch.')
        if not args.thread:
            raise ValueError('Start with --thread <original MAIN request comment>.')
        batch = json.loads(args.config) if args.config is not None else {'issues': [{}]}
        context.update(record={'thread': args.thread}, reference=delegation_ref(main['id']))
        path = Path(tempfile.mkdtemp(prefix='featssship-delegation-')) / context['reference']['filename']
        path.write_text(json.dumps(batch_config(batch, context), indent=2) + '\n')
        state['draft'] = {'thread': args.thread, 'reference': context['reference'], 'path': str(path)}
        args.config, context['argv'] = None, []
    if draft := state.get('draft'):
        context.update(record={'thread': draft['thread']}, reference=draft['reference'])
        path = Path(draft['path'])
    else:
        path = download_config(context['reference'], tempfile.mkdtemp(prefix='featssship-delegation-'))
        context['attachment'] = attachment(context['reference'])
        context['revision'] = context['attachment']['id']
    context.update(config=json.loads(path.read_text()), config_path=str(path))
    if args.event in ('hotpatch', 'confirm'):
        return state
    if state.get('status') and 'batch_lock' not in context:
        lock_current_batch(context, state)
    context['state'] = state


def view(context):
    docs = docs_direction(context['installed']['directions'])
    return {'instruction': DRAFT_PROMPT.replace('<file path>', context['config_path']).replace('<docs direction>', docs) +
            ('\n\nRequested changes: ' + context['state']['change_request']
             if context['state'].get('change_request') else '')}


def outer_owner(context):
    return {'issue_id': context['issue_id'], 'thread': context['record']['thread'],
            'id': None, 'content': '/note'}


def outer_view(context):
    row = context['attachment']
    return {'instruction': OUTER_PROMPT + '\n\n[' + row['filename'] + '](' + row['markdown_url'] + ').'}


def request_changes(args, context):
    context['state']['change_request'] = args.change_request
    return handoff_on_save(context, context['main']['assignee_id'], 'Batch changes requested.',
                           parent=context['record']['thread'])


def refresh(args, context):
    """```dot
    digraph refresh { node [shape=box]; read [label="Read offline JSON and validate issues"];
        upload [label="Publish batch attachment"]; read -> upload; }
    ```"""
    publish(json.loads(Path(args.config_file).read_text()), context)
    context['state'].pop('draft', None)
    context['state'].pop('change_request', None)
    context['argv'] = []
    configured(context)
    return {'this_round_reply_guidance': REPLY_GUIDANCE + context['attachment']['markdown_url']}
