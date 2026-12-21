"""Review, integrate or amend a normal feature."""
import json
import os
from pathlib import Path

from featssship import bind_direction, check_repo, cli, git, has_manual, test
from shipping import (FINAL_DONE, advance_parent, approved_rebase_tree, diff_report, feature_link,
                      feature_repo, finish, require_replay, retained_rebase, shared_repo, verify_approved_revision)
from thread import handoff_on_save


def handoff(context, role, message):
    state = context['state']
    return handoff_on_save(context, context['binding'][role + '_id'],
                           message + f'\n\nSubmitted revision: {state["feature"]}\n\n{state["diff"]}')


def wake_recovery(context):
    return {'phase': 'integration_error',
            **handoff_on_save(context, context['binding']['reviewer_id'], context['state']['integration_error'])}


def manual_required(context):
    labels = cli('issue', 'label', 'list', context['issue_id'])
    if not isinstance(labels, list) or any(not isinstance(label, dict) or not isinstance(label.get('name'), str)
                                           or not label['name'].strip() for label in labels):
        raise ValueError('Cannot verify the child labels. Retry before integration.')
    return has_manual({'labels': labels})


def wait_for_approval(context):
    state = context['state']
    command = f"multica sop run {context['skill']} final_approve --on-label-change {state['commit']}"
    guidance = 'Briefly explain the reviewed changes. The human approval questionnaire goes to MAIN’s dispatch thread.'
    try:
        wakeup = cli('issue', 'wakeup', 'create', context['issue_id'], '--event', 'issue.labels_changed',
                     '--mode', 'continuous', '--agent-id', context['binding']['reviewer_id'],
                     '--parent', state['reply_parent'], '--instruction',
                     f"Child labels changed. In {state['workdir']} run only `{command}`. "
                     'If still waiting or the review has ended, exit silently. Never answer for the human.')
        if not wakeup.get('id') or not wakeup.get('enabled'):
            raise ValueError(wakeup.get('last_error') or 'Label wakeup was not enabled.')
        state['label_wakeup'] = wakeup['id']
    except ValueError as error:
        guidance += f' Report that automatic resumption is unavailable ({error}). After label removal Reviewer can run `{command}`.'
    return {'phase': 'manual_approve', 'this_round_reply_guidance': guidance + ' End this turn.'}


def stop_label_wakeup(context):
    if wakeup := context['state'].get('label_wakeup'):
        cli('issue', 'wakeup', 'delete', context['issue_id'], wakeup)
        del context['state']['label_wakeup']


def verdict(args, context):
    """```dot
    digraph verdict { node [shape=box]; inspect [label="Read submitted revision"];
        rework [label="Return corrections to Developer"];
        approve [label="Read live child labels for approval"];
        inspect -> rework [label="rework"]; inspect -> approve [label="approve"]; }
    ```"""
    if context['phase'] == 'manual_approve':
        stop_label_wakeup(context)
    if args.event == 'cancel':
        context['state']['cancel_reason'] = args.reason
        return finish(context)
    binding, state = context['binding'], context['state']
    if not (context['phase'] in ('manual_approve', 'integration_error') and args.event == 'rework') and git(shared_repo(context), 'rev-parse', 'HEAD') != state['commit']:
        raise ValueError('Review the exact submitted revision; changed code needs a new submission.')
    if args.event == 'approve':
        if context['agent_id'] != binding['reviewer_id'] or context['agent_id'] == binding['developer_id']:
            raise ValueError('Only the assigned Reviewer can approve the submitted revision.')
        require_replay(context)
        return wait_for_approval(context) if manual_required(context) else {'phase': 'final_approve'}
    if args.event == 'rework':
        if context['phase'] == 'integration_error':
            state.pop('integration_error', None)
            state.pop('submission', None)
        cli('issue', 'status', context['issue_id'], 'in_progress')
        if context['phase'] == 'manual_approve':
            return handoff_on_save(context, binding['developer_id'], 'Corrections requested: ' + args.finding)
        return handoff(context, 'developer', args.finding)
    return {}


def merge_approved(args, context):
    """```dot
    digraph merge_approved { node [shape=box]; check [label="Reviewer: verify approved HEAD"];
        rebase [label="Rebase feature onto latest main; continue retained rebase"];
        finish [label="Test, advance main, push and clean up"];
        judge [label="Reviewer: quick-judge integration error"];
        check -> rebase -> finish;
        rebase -> judge [label="error"]; finish -> judge [label="error"]; }
    ```"""
    label_revision = getattr(args, 'on_label_change', None)
    if context['phase'] == 'manual_approve':
        if label_revision is not None:
            if context['agent_id'] != context['binding']['reviewer_id'] or label_revision != context['state']['commit']:
                raise ValueError('Only Reviewer can resume the approved revision on a label change.')
            if manual_required(context):
                return {'accepted': False, 'this_round_reply_guidance': FINAL_DONE}
        stop_label_wakeup(context)
    repo, binding, state = feature_repo(context), context['binding'], context['state']
    commit = state.get('integrated', state['commit'])
    stage = 'Approved revision verification'
    try:
        check_repo(repo, binding)
        git(repo, 'fetch', 'origin', binding['parent_branch'])
        upstream = git(repo, 'rev-parse', 'origin/' + binding['parent_branch'])
        boundary = git(repo, 'rev-parse', commit + '^')
        previous_main = getattr(args, 'previous_main', None)
        if previous_main and previous_main != boundary:
            raise ValueError('The explicit previous-main boundary must be the approved replay revision\'s parent.')
        verify_approved_revision(repo, binding, state['commit'], commit)
        ref = 'refs/heads/' + binding['branch']
        if state.get('remote_lease') and git(repo, 'ls-remote', 'origin', ref).split() != [state['commit'], ref]:
            raise ValueError('The remote feature branch changed after submission.')
        rebase = retained_rebase(repo)
        if rebase:
            if ((rebase / 'orig-head').read_text().strip() != commit or
                    (rebase / 'head-name').read_text().strip() != 'refs/heads/' + binding['branch']):
                raise ValueError('The retained rebase does not belong to the approved revision and MAIN branch. Preserve it for Reviewer judgment.')
            if rebase.name == 'rebase-merge':
                rows = [line.split() for name in ('done', 'git-rebase-todo')
                        for line in (rebase / name).read_text().splitlines()
                        if line.strip() and not line.lstrip().startswith('#')]
                if any(len(row) < 2 or row[0] != 'pick' for row in rows):
                    raise ValueError('Preserve the custom retained rebase for Reviewer judgment.')
                replay = [git(repo, 'rev-parse', row[1]) for row in rows]
                if replay != [commit]:
                    if not previous_main or not replay or replay[-1] != commit:
                        raise ValueError('Retained rebase includes unowned history; retry environment_repaired --previous-main ' + boundary)
                    for revision in replay[:-1]:
                        git(repo, 'merge-base', '--is-ancestor', revision, boundary)
                    git(repo, 'rebase', '--abort')
                    rebase = None
            if rebase:
                approved_rebase_tree(repo, binding, state['commit'], (rebase / 'onto').read_text().strip())
        if not rebase:
            shared_repo(context)
            if (context['phase'] == 'integration_error' and state.get('integrated')
                    and not git(repo, 'rev-list', '-n', '1', upstream + '..' + commit)):
                git(repo, 'merge-base', '--is-ancestor', commit, 'HEAD')
                git(repo, 'merge-base', '--is-ancestor', 'HEAD', upstream)
                state.pop('integration_error', None)
                return finish(context, integrated=commit, published=True)
            verify_approved_revision(repo, binding, state['commit'])
            stage = 'Required checks before rebase'
            test(repo, binding['test_command'])
        stage = 'Feature rebase'
        if rebase:
            git(repo, 'rebase', '--continue')
        git(repo, 'rebase', '--onto', upstream, git(repo, 'rev-parse', 'HEAD^'))
        shared_repo(context)
        verify_approved_revision(repo, binding, state['commit'])
        commit = git(repo, 'rev-parse', 'HEAD')
        state.update(integrated=commit, feature=feature_link(repo, binding, commit), diff=diff_report(repo, binding, changes=state['changes']))
        stage = 'Required checks after rebase'
        test(repo, binding['test_command'])
        stage = 'Local parent update'
        warning = advance_parent(repo, binding, commit, approved=state['commit'])
        if warning:
            state['main_restore_warning'] = warning
        state.pop('integration_error', None)
        stage = 'Publication cleanup'
        result = finish(context)
    except ValueError as error:
        detail = str(error)
        if len(detail) > 1200:
            detail = detail[:200] + ' ... ' + detail[-1000:]
        state['integration_error'] = f'{stage} failed.\n{detail}'
        result = {'phase': 'integration_error'}
    if result['phase'] == 'integration_error' and context['phase'] == 'manual_approve' and label_revision is None:
        return wake_recovery(context)
    return result


def checkout(context, common, commit):
    repo = common / 'featsship' / context['issue_id']
    git(common, 'worktree', 'add', '-b', context['binding']['branch'], str(repo), commit)
    bind_direction(repo, context['binding'])
    os.chdir(repo)


def amend(args, context):
    repo = Path.cwd()
    check_repo(repo, context['binding'])
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    checkout(context, common, context['state']['integrated'])
    cli('issue', 'status', context['issue_id'], 'in_progress')
    return handoff_on_save(context, context['binding']['developer_id'], 'Amend the delivered feature: ' + args.finding)


def push(args, context):
    repo, binding, state = Path.cwd(), context['binding'], context['state']
    if context['phase'] == 'amending':
        state['changes'] = json.loads(args.changes)
    try:
        check_repo(repo, binding)
        if retained_rebase(repo):
            git(repo, 'rebase', '--continue')
        shared_repo(context)
        commit = git(repo, 'rev-parse', 'HEAD')
        if not state.get('amend_draft'):
            diff_report(repo, binding, state['integrated'], state['changes'])
            state.update(amend_draft=commit, feature=feature_link(repo, binding, commit))
            base = state['integrated']
            commit = git(repo, 'commit-tree', commit + '^{tree}', '-p', base,
                         '-m', git(repo, 'log', '-1', '--format=%s', commit))
            git(repo, 'reset', '--keep', commit)
            state['amend_base'] = base
        ref = 'refs/heads/' + binding['parent_branch']
        while True:
            base = state['amend_base']
            git(repo, 'fetch', 'origin', binding['parent_branch'])
            remote = git(repo, 'rev-parse', 'origin/' + binding['parent_branch'])
            parent = git(repo, 'rev-parse', binding['parent_branch'])
            try:
                git(repo, 'merge-base', '--is-ancestor', parent, remote)
                upstream = remote
            except ValueError:
                try:
                    git(repo, 'merge-base', '--is-ancestor', remote, parent)
                    upstream = parent
                except ValueError:
                    if parent != state['integrated']:
                        raise ValueError('Local main and remote main diverged; preserve both for recovery.')
                    upstream = remote
            if base != upstream:
                state['amend_base'] = upstream
                git(repo, 'rebase', '--onto', upstream, base)
            commit = git(repo, 'rev-parse', 'HEAD')
            test(repo, binding['test_command'])
            amendment_diff = diff_report(repo, binding, upstream, state['changes'])
            try:
                git(repo, 'push', '--force-with-lease=' + ref + ':' + remote, 'origin', commit + ':' + ref)
                break
            except ValueError:
                git(repo, 'fetch', 'origin', binding['parent_branch'])
                if git(repo, 'rev-parse', 'origin/' + binding['parent_branch']) == remote:
                    raise
        state.update(feature=feature_link(repo, binding, commit), diff=amendment_diff)
        state.pop('integration_error', None)
        warning = advance_parent(repo, binding, commit, parent)
        if warning:
            state['main_restore_warning'] = warning
        return finish(context, commit, published=True)
    except ValueError as error:
        if not state.get('amend_draft'):
            raise
        state['integration_error'] = 'Amendment publication stopped; preserve the draft and retained rebase: ' + str(error)
        if context['phase'] == 'amending':
            return wake_recovery(context)
        return {'phase': 'integration_error'}
