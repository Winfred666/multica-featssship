"""MAIN publishes the measured change. Both outcomes reuse dev-rev's owned worktree cleanup."""
import os
from pathlib import Path

import shipping
from featssship import cli, config_ref, git, link_config

EVALUATION_KEY = 'featssship.experiment_evaluation'


def finish(args, context):
    """```dot
    digraph finish { MAIN -> publish -> verify -> close_reviewer; cancel -> close_reviewer;
        close_reviewer -> release_and_close_developer; }
    ```"""
    state, cwd = context['state'], Path.cwd()
    child = cli('issue', 'get', state['developer_issue_id'])
    status = 'done' if args.event == 'integrate' else 'cancelled'
    if state.get('closing') == status and not Path(state['worktree']).exists():
        cli('issue', 'status', child['id'], status)
        return {'this_round_reply_guidance': 'End this turn silently.'}
    delivery = {**context, 'issue_id': child['id'], 'issue': child}
    try:
        tree = shipping.shared_repo(delivery)
        if str(tree) != state['worktree'] or git(tree, 'rev-parse', 'HEAD') != state['commit']:
            raise ValueError('Preserve the worktree and restore the exact measured candidate.')
        os.chdir(cwd)
        commit = None
        if status == 'done':
            evidence = config_ref(context['issue'], EVALUATION_KEY)
            if not evidence or (evidence['commit'], evidence['base']) != (state['commit'], state['base']):
                raise ValueError('The measured candidate changed after approval.')
            commit = shipping.integrate_approved(cwd, context, state['base'])
            link_config(context['issue_id'], {**evidence, 'integrated': commit}, EVALUATION_KEY)
        else:
            delivery['state'] = dict(state, cancel_reason=args.reason)
        cli('issue', 'update', context['issue_id'], '--status', status, '--no-start')
        state['closing'] = status
        context['save_state']()
        shipping.finish(delivery, integrated=commit)
    finally:
        os.chdir(cwd)
    return {'this_round_reply_guidance': 'End this turn silently.'}
