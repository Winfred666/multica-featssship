"""Native thread replies and handoffs after the SoP saves its destination."""
import json
from pathlib import Path
import tempfile

from featssship import cli, comment, mention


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


def handoff_on_save(context, agent_id, message, *, parent=None):
    context['pending_handoff'] = (agent_id, message, parent or context['state'].get('reply_parent'))
    return {'this_round_reply_guidance': 'End this turn silently.'}


def deliver_handoff(context):
    """The CLI calls artifacts after saving the new state and closing the question."""
    if not (handoff := context.get('pending_handoff')):
        return {}
    agent_id, message, parent = handoff
    issue_id, state = context['issue_id'], context['state']
    summary = message.partition('\n')[0]
    resume = f"Resume {state['status']} in {state['workdir']} with `multica sop run {context['skill']}`."
    try:
        if not parent:
            raise ValueError('No saved reply thread on the SoP owner issue.')
        # Multica suppresses mentions only when both the task agent and issue match.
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
        # Ordinary artifact exceptions are warnings. A nonzero exit makes the
        # daemon report the failure in the thread without a second trigger.
        raise SystemExit(f'{summary} Handoff to {agent_id} failed ({error}). {resume}') from error
    return {}


def write_config(context, reference, config, message=' '):
    # TODO: Replace immutable attachment revisions with native deliverable update.
    with tempfile.TemporaryDirectory(prefix='.featssship-', dir=Path.cwd()) as directory:
        path = Path(directory) / reference['filename']
        path.write_text(json.dumps(config, indent=2) + '\n')
        return post(context, message, attachment=path)
