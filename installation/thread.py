"""Native thread replies and handoffs after the SoP saves its destination."""
import fcntl
import json
from pathlib import Path
import tempfile
from urllib.parse import quote

from featssship import attachment, cli, comment, config_ref, link_config, mention


def dispatch_lock(common, name):
    locks = Path(common) / 'featsship' / 'locks'
    locks.mkdir(parents=True, exist_ok=True)
    lock = (locks / quote(name, safe='')).open('a')
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def require_member_answer(context, state):
    question = state.get('questionnaire', {}).get('que_comment_id')
    if question and context['native_comment_id'] and context['native_issue_id'] == context['issue_id']:
        replies = cli('issue', 'comment', 'list', context['issue_id'], '--thread', question, '--full')
        authors = ('member', 'agent') if context['args'].event in ('rework', 'amend') else ('member',)
        answer = next((row for row in replies if row['id'] == context['native_comment_id']
                       and row.get('parent_id') == question and row.get('author_type') in authors), None)
        prefix = '!sop-remote ' + context['skill'] + ' '
        if answer and answer['content'].startswith(prefix):
            payload = json.loads(answer['content'][len(prefix):])
            if (isinstance(payload, dict) and payload.get('que_comment_id', question) == question
                    and payload.get('args') == context['argv']):
                return
    raise ValueError('Reply to the current questionnaire. Only a human answer can approve or cancel.')


def reply_parent(context):
    state = context['state']
    if context['native_issue_id'] == context['issue_id']:
        if parent := getattr(context['args'], 'thread', None) or context['native_comment_id']:
            state['reply_parent'] = parent
    return state.get('reply_parent')


def post(context, content, *, attachment=None):
    parent = reply_parent(context)
    if not parent and context['native_issue_id'] != context['issue_id']:
        raise ValueError('No saved reply thread on the SoP owner issue.')
    words = ['issue', 'comment', 'add', context['issue_id'], '--content-stdin']
    if parent:
        words += ['--parent', parent]
    if attachment:
        words += ['--attachment', str(attachment)]
    return cli(*words, input=content)


def handoff_on_save(context, agent_id, message, *, parent=None, issue_id=None, resume=None):
    context['pending_handoff'] = (agent_id, message, parent or context['state'].get('reply_parent'),
                                  issue_id or context['issue_id'], resume)
    return {'this_round_reply_guidance': 'End this turn silently.'}


def deliver_handoff(context):
    """The CLI calls artifacts after saving the new state and closing the question."""
    if not (handoff := context.get('pending_handoff')):
        return {}
    agent_id, message, parent, issue_id, resume = handoff
    state = context['state']
    if not resume:
        command = f"multica sop run {context['skill']}"
        if issue_id != context['issue_id']:
            action, = state['output']['next_step']
            command = action['command'] + ' --issue ' + context['issue_id']
        resume = f"Resume {state['status']} in {state['workdir']} with `{command}`."
    return send_handoff(context, agent_id, message, parent=parent, issue_id=issue_id, resume=resume)


def send_handoff(context, agent_id, message, *, parent, issue_id, resume):
    summary = message.partition('\n')[0]
    try:
        if not parent:
            raise ValueError('No saved reply thread on the SoP owner issue.')
        if (agent_id, issue_id) == (context['agent_id'], context['native_issue_id']):
            wakeup = cli('issue', 'wakeup', 'create', issue_id, '--kind', 'at', '--after', '1s', '--mode', 'once',
                         '--agent-id', agent_id, '--parent', parent, '--instruction', summary + ' ' + resume)
            if not wakeup.get('id') or not wakeup.get('enabled'):
                raise ValueError(wakeup.get('last_error') or 'Multica did not enable the wakeup.')
        else:
            if context['native_issue_id'] == issue_id:
                parent = context['native_comment_id'] or parent
            reply = comment(issue_id, f'{mention(agent_id)} {message}\n\n{resume}', parent)
            target = next((row for row in reply.get('trigger_outcomes', []) if row['target_id'] == agent_id), {})
            if target.get('status') not in ('queued', 'coalesced', 'deferred'):
                raise ValueError(target.get('reason_code') or 'Multica did not confirm the mention.')
    except ValueError as error:
        raise SystemExit(f'{summary} Handoff to {agent_id} failed ({error}). {resume}') from error
    return {}


def write_config(context, reference, config, message=' '):
    with tempfile.TemporaryDirectory(prefix='.featssship-', dir=Path.cwd()) as directory:
        path = Path(directory) / reference['filename']
        path.write_text(json.dumps(config, indent=2) + '\n')
        if context is None or reference['issue_id'] != context['issue_id']:
            return cli('issue', 'comment', 'add', reference['issue_id'], '--content-stdin',
                       '--attachment', str(path), input='/note ' + message)
        return post(context, message, attachment=path)


def save_update(issue, main, undo, config, *, context=None):
    """The fetched installer also saves migrations when the running controller predates them."""
    previous = config_ref(main)
    ref = dict(issue_id=issue['id'], filename=previous['filename'])
    owner = issue if config is None else write_config(context, ref, config, 'Updated installation settings.')
    binding = dict(previous, attachment_id=attachment(ref, owner)['id'])
    if binding != previous:
        for target in (main, issue):
            link_config(target['id'], binding)
            undo.callback(link_config, target['id'], previous)
