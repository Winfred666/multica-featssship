"""MAIN drafts a batch; outer confirms dispatch or requests changes."""
import atexit
import json
from pathlib import Path
import tempfile
from urllib.parse import quote
import uuid

from exp_layout import EXP_PROMPT
from experiment import validate_experiment
from featssship import (DELEGATION_KEY, check_main, cli, config_ref, delegation_config, docs_direction,
                        download_config, git, link_config, read_config)

from thread import dispatch_lock, handoff_on_save, write_config
from sop import Completed, FINISHED
from wrapper import save_state, state_key

FIELDS = {**dict.fromkeys(('name', 'request', 'direction', 'title', 'module', 'action', 'scope', 'github_issue',
                           'branch', 'review_question_profile', 'parent_branch', 'developer_id'), str),
          'manual': bool, 'experiment': dict, 'sandbox': dict, 'questions': list}
DRAFT_PROMPT = ('Read <file path>. Edit only issues offline. Use refresh --config-file PATH for outer confirmation '
                'or hotpatch for one explicitly requested short patch. '
                f'{EXP_PROMPT} '
                'Supply exact shared module and variant action for exp(<module>): <action>. Live rev-exp titles group variants '
                'across MAIN batches and directions. One winner per module. '
                'If possible, consult the D2 solutions tree at work/Project/Solutions/<module> before proposing '
                'a variant. Identify its parent and reuse lessons from earlier attempts, including cancelled ones. '
                'Route only explicitly requested documentation to DEV direction "<docs direction>". Split mixed requests into separate '
                'code and docs issues. No other direction may write Markdown. Keep READMEs brief and link to detailed docs.')
OUTER_PROMPT = ('Members, external agents and other authorized respondents can confirm this batch here or request changes. '
                'MAIN can only request changes.')
BATCH_CHANGED = ('stale_batch', 'This batch changed or was already dispatched.', 'Reload MAIN before continuing.')
REPLY_GUIDANCE = ('Reply in this thread in one short paragraph naming only fields changed in this draft or revision. '
                  'Omit unchanged settings and questions. End the turn after linking the current full config: ')


def lock_main(context):
    """Finish any interrupted create/link pair before another writer uses MAIN's single state."""
    lock = dispatch_lock(context['common'], context['issue_id'])
    atexit.register(lock.close)
    main = cli('issue', 'get', context['issue_id'])
    current = config_ref(main, state_key(context)) or {}
    if pending := current.pop('creating', None):
        rows = cli('issue', 'children', main['id'])['unstaged']
        matches = [child for child in rows if child['number'] > pending['after']
                   and child['creator_id'] == context['agent_id'] and child['status'] == 'backlog']
        if len(matches) > 1:
            raise ValueError('Multiple new backlog children. Reconcile the interrupted dispatch before retrying.')
        if matches and not config_ref(matches[0], DELEGATION_KEY):
            attachment_id = pending.get('attachment_id') or current['attachment_id']
            row = next(row for row in main['attachments'] if row['id'] == attachment_id)
            link_config(matches[0]['id'], dict(reference(main, row), index=pending['index']), DELEGATION_KEY)
        save_state(context, current)
    return main, current, lock


def hotpatch_filename(thread):
    return 'featssship.delegation-hotpatch-' + quote(thread, safe='') + '.json'


def reference(main, row):
    return {'issue_id': main['id'], 'filename': row['filename'], 'attachment_id': row['id']}


def batch_children(main, attachment_id):
    rows = cli('issue', 'children', main['id'])['unstaged']
    children = {}
    for child in rows:
        link = config_ref(child, DELEGATION_KEY)
        if link and link.get('attachment_id') == attachment_id:
            children[link['index']] = child
    return children, max((child['number'] for child in rows), default=0)


def batch_config(batch, context, *, hotpatch=False):
    envelope = {'source': context['source'], 'main_issue_id': context['issue_id'], 'dispatch_thread': context['thread']}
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
    if request['type'] == 'exp' and supplied:
        config['issues'][0]['questions'] = request['questions'] = supplied
    if request['type'] == 'dev' and any(not isinstance(q, str) or len(q.split()) > 30 for q in supplied + request['questions']):
        raise context['error']('invalid_input', 'Shorten each hotpatch question to 30 words or fewer.')
    if request['developer_id'] == request['reviewer_id']:
        raise context['error']('invalid_input', 'Choose a Developer distinct from the Reviewer.')
    return config


def publish(context, filename, config):
    for index, item in enumerate(config['resolved']):
        if item['type'] == 'exp':
            if any(not isinstance(q, str) or not q.strip() for q in item['questions']):
                raise context['error']('invalid_input', 'EXP questions must be nonblank strings.')
            title = item.get('title', '')
            if not title or any(c in title for c in '\r\n\0') or title != title.rstrip():
                raise ValueError(f'issues[{index}] needs an EXP module and variant action on one line.')
    target = {'issue_id': context['issue_id'], 'filename': filename}
    return write_config(dict(context, state={}), target, config)['attachments'][0]


def load_batch(context, state):
    main, args = context['main'], context['args']
    source = config_ref(main)
    if not state:
        if not args.thread:
            raise ValueError('Start with --thread <original MAIN request comment>.')
        context.update(thread=args.thread, source=source, installed=read_config(source))
        batch = json.loads(args.config) if args.config is not None else {'issues': [{}]}
        path = Path(tempfile.mkdtemp(prefix='featssship-delegation-')) / f'featssship.delegation-{uuid.uuid4()}.json'
        path.write_text(json.dumps(batch_config(batch, context), indent=2) + '\n')
        context['config_path'] = str(path)
        args.config, context['argv'] = None, []
        return
    if draft := state.get('draft'):
        path = Path(draft['path'])
        if 'attachment_id' in draft:
            source = dict(source, attachment_id=draft['attachment_id'])
        context.update(thread=draft['thread'], source=source, config=json.loads(path.read_text()))
    else:
        if args.config is not None:
            raise ValueError('Use refresh to edit the current batch.')
        row = next((row for row in main['attachments'] if row['id'] == state['attachment_id']), None)
        if not row:
            raise context['error'](*BATCH_CHANGED)
        path = download_config(reference(main, row), tempfile.mkdtemp(prefix='featssship-delegation-'), main)
        config = json.loads(path.read_text())
        context.update(attachment=row, config=config, thread=config['dispatch_thread'], source=config['source'])
    context.update(config_path=str(path), installed=read_config(context['source']))


def configured(context):
    """Only hand the engine a writable state for the current, locked batch."""
    if 'main' in context:
        return
    state, context['state'] = context['state'], {}
    main, args = cli('issue', 'get', context['issue_id']), context['args']
    if main.get('duplicate_of') or main['status'] in ('done', 'cancelled') or main.get('status_category') == 'closed':
        raise Completed('MAIN is closed. End this turn silently.', target=FINISHED)
    check_main(dict(context, state={}), main)
    if not config_ref(main) or main['workspace_id'] != context['workspace_id'] or main['assignee_id'] != context['agent_id']:
        raise context['error']('wrong_agent', 'Use the configured MAIN and its native assignee.')
    context['main'] = main
    load_batch(context, state)
    thread = args.thread if args.event == 'hotpatch' and args.thread else context['thread']
    trigger = context['native_comment_id'] if context['native_issue_id'] == context['issue_id'] else None
    args.thread = trigger or args.thread or thread
    context['common'] = git(Path(__file__).resolve().parent, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if state:
        atexit.register(dispatch_lock(context['common'], 'thread-' + thread).close)
    main, current, context['main_lock'] = lock_main(context)
    state.pop('creating', None)
    context['batch_state'] = current
    context['main'] = main
    context['patch_thread'] = thread
    filename = hotpatch_filename(thread)
    context['patch'] = next((row for row in main.get('attachments', []) if row['filename'] == filename), None)
    if any(current.get(key) != state.get(key) for key in ('status', 'draft', 'attachment_id', 'questionnaire')):
        if args.event == 'hotpatch' and context['patch']:
            return
        raise context['error'](*BATCH_CHANGED)
    if thread != context['thread']:
        return
    if args.event in ('refresh', 'request_changes', 'confirm') and context['patch']:
        raise ValueError('Resume the hotpatch on this request thread.')
    if args.event == 'request_changes' and 'attachment_id' in state:
        children, _ = batch_children(main, state['attachment_id'])
        if children:
            raise ValueError('Children exist; resume dispatch instead of editing this batch.')
    if args.event in ('confirm', 'hotpatch'):
        return state
    if not state:
        state['draft'] = {'thread': thread, 'path': context['config_path']}
        if 'attachment_id' in context['source']:
            state['draft']['attachment_id'] = context['source']['attachment_id']
    context['state'] = state


def view(context):
    docs = docs_direction(context['installed']['directions'])
    return {'instruction': DRAFT_PROMPT.replace('<file path>', context['config_path']).replace('<docs direction>', docs) +
            ('\n\nRequested changes: ' + context['state']['change_request']
             if context['state'].get('change_request') else '')}


def outer_owner(context):
    return {'issue_id': context['issue_id'], 'thread': context['args'].thread,
            'id': None, 'content': '/note'}


def outer_view(context):
    row = context['attachment']
    return {'instruction': OUTER_PROMPT + '\n\n[' + row['filename'] + '](' + row['markdown_url'] + ').'}


def require_outer_answer(context):
    question = context['initial'].get('questionnaire', {}).get('que_comment_id')
    if question and context['native_comment_id'] and context['native_issue_id'] == context['issue_id']:
        replies = cli('issue', 'comment', 'list', context['issue_id'], '--thread', question, '--full')
        answer = next((row for row in replies if row['id'] == context['native_comment_id']
                       and row.get('parent_id') == question), None)
        if answer and answer.get('author_id') == context['main']['assignee_id']:
            raise ValueError('MAIN cannot confirm its own batch. Ask an external respondent to confirm.')
        prefix = '!sop-remote ' + context['skill'] + ' '
        if answer and answer['content'].startswith(prefix):
            payload = json.loads(answer['content'][len(prefix):])
            if (isinstance(payload, dict) and payload.get('que_comment_id', question) == question
                    and payload.get('args') == context['argv']):
                return
    raise ValueError('Confirm by replying to the current delegation questionnaire.')


def request_changes(args, context):
    context['state']['change_request'] = args.change_request
    return handoff_on_save(context, context['main']['assignee_id'], 'Batch changes requested.',
                           parent=context['thread'])


def refresh(args, context):
    """```dot
    digraph refresh { node [shape=box]; read [label="Read offline JSON and validate issues"];
        upload [label="Publish batch attachment"]; read -> upload; }
    ```"""
    config = batch_config(json.loads(Path(args.config_file).read_text()), context)
    bases = {}
    for item in config['resolved']:
        if item['type'] == 'exp':
            validate_experiment(item, bases, context['main'])
    row = publish(context, Path(context['config_path']).name, config)
    context['attachment'] = row
    context['state']['attachment_id'] = row['id']
    context['state'].pop('exp_bases', None)
    context['state'].pop('draft', None)
    context['state'].pop('change_request', None)
    context['argv'] = []
    return {'this_round_reply_guidance': REPLY_GUIDANCE + row['markdown_url']}
