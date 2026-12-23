"""MAIN publishes the measured change. Both outcomes reuse dev-rev's owned worktree cleanup."""
import os
from pathlib import Path

import shipping
from featssship import cli, config_ref, git, link_config

EVALUATION_KEY = 'featssship.experiment_evaluation'


def publish(context):
    """Save the exact revision before push so a lost response only needs verification."""
    repo, binding, state = Path.cwd(), context['binding'], context['state']
    branch, approved = binding['parent_branch'], state['commit']
    evidence = config_ref(context['issue'], EVALUATION_KEY)
    if not evidence or (evidence['commit'], evidence['base']) != (approved, state['base']):
        raise ValueError('The measured candidate changed after approval.')

    def current_main():
        git(repo, 'fetch', '--no-recurse-submodules', 'origin', branch)
        return git(repo, 'rev-parse', 'origin/' + branch)

    def replay(tip):
        return shipping.replay_tree(repo, state['base'], tip, approved)

    tip = current_main()
    commit = state.get('integrated', approved)
    if git(repo, 'rev-list', '-1', tip + '..' + commit):
        commit = approved
        if tip != state['base']:
            subject = git(repo, 'log', '-1', '--format=%s', approved)
            commit = git(repo, 'commit-tree', replay(tip), '-p', tip, '-m', subject)
        state['integrated'] = commit
        context['save_state']()
        shipping.push_parent(repo, branch, commit, '--no-recurse-submodules')
        tip = current_main()
        git(repo, 'merge-base', '--is-ancestor', commit, tip)
    if commit != tip and replay(tip) != git(repo, 'rev-parse', tip + '^{tree}'):
        raise ValueError('Current main no longer contains the approved experiment changes.')
    shipping.advance_parent(repo, binding, tip)
    link_config(context['issue_id'], {**evidence, 'integrated': commit}, EVALUATION_KEY)
    return commit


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
        commit = publish(context) if status == 'done' else None
        if status == 'cancelled':
            delivery['state'] = dict(state, cancel_reason=args.reason)
        cli('issue', 'update', context['issue_id'], '--status', status, '--no-start')
        state['closing'] = status
        context['save_state']()
        shipping.finish(delivery, integrated=commit, published=True)
    finally:
        os.chdir(cwd)
    return {'this_round_reply_guidance': 'End this turn silently.'}
