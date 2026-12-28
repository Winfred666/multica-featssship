"""Review, integrate or amend a normal feature."""
import json
import os
from pathlib import Path

from exp_layout import check_pairs
from featssship import check_feature_diff, check_repo, cli, git, has_manual, test
from project_python import link_feature
from shipping import (FINAL_DONE, advance_parent, amended_commit, feature_repo, finish,
                      integrate_approved, reopen, replay_tree, require_replay, require_review_html, retained_rebase, shared_repo,
                      verify_approved_revision)
from thread import handoff_on_save


def repository_url(binding):
    return binding['repository'].removesuffix('.git').replace('git@github.com:', 'https://github.com/').rstrip('/')


def commit_url(binding, commit):
    return f'{repository_url(binding)}/commit/{commit}'


def submission_url(context):
    return commit_url(context['binding'], context['state']['commit'])


def feature_link(repo, binding, commit):
    return f'[{git(repo, "log", "-1", "--format=%s", commit)}]({commit_url(binding, commit)})'


def diff_report(repo, binding, base=None, changes=None):
    base = base or git(repo, 'merge-base', 'origin/' + binding['parent_branch'], 'HEAD')
    check_feature_diff(repo, binding, base, 'HEAD')
    rows = [line.split('\t', 2) for line in git(repo, 'diff', '--numstat', base, 'HEAD').splitlines()]
    sizes = [(int(added) if added != '-' else 0, int(deleted) if deleted != '-' else 0, path)
             for added, deleted, path in rows]
    totals = f'+{sum(a for a, _, _ in sizes)} / -{sum(d for _, d, _ in sizes)} lines across {len(rows)} files'
    head = git(repo, 'rev-parse', 'HEAD')
    totals += f' · [Full diff]({repository_url(binding)}/compare/{base}...{head})'
    largest = sorted(sizes, key=lambda row: row[0] + row[1], reverse=True)[:3]
    if not isinstance(changes, dict) or any(not isinstance(changes.get(path), str) or not changes[path].strip() for _, _, path in largest):
        raise ValueError('Supply --changes as a JSON object mapping each of the three largest changed paths to its behavior explanation.')
    table = ['| File | Added / deleted | Change |', '| --- | --- | --- |']
    table += [f"| `{path}` | +{added} / -{deleted} | {changes[path].replace('|', chr(92) + '|').replace(chr(10), ' ')} |"
              for added, deleted, path in largest]
    return totals + ('\n\n' + '\n'.join(table) if rows else '')


def handoff(context, role, message):
    state = context['state']
    return handoff_on_save(context, context['binding'][role + '_id'],
                           message + f'\n\nSubmitted revision: {state["feature"]}\n\n{state["diff"]}')


def recovery_detail(state):
    detail = state['integration_error']
    if 'git rebase --continue' in detail and (paths := git('.', 'diff', '--name-only', '--diff-filter=U')):
        return state.get('conflict_comparison') or 'Rebase conflict in ' + ', '.join(paths.splitlines())
    return detail


def wake_recovery(context):
    return {'phase': 'integration_error',
            **handoff_on_save(context, context['binding']['reviewer_id'], recovery_detail(context['state']))}


def manual_required(context):
    labels = cli('issue', 'label', 'list', context['issue_id'])
    if not isinstance(labels, list) or any(not isinstance(label, dict) or not isinstance(label.get('name'), str)
                                           or not label['name'].strip() for label in labels):
        raise ValueError('Cannot verify the child labels. Retry before integration.')
    return has_manual({'labels': labels})


def wait_for_approval(context):
    state = context['state']
    command = f"multica sop run {context['skill']} final_approve --on-label-change {state['commit']}"
    guidance = 'End this turn silently.'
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
        guidance = f'Report that automatic resumption is unavailable ({error}). After label removal Reviewer can run `{command}`.'
    return {'phase': 'manual_approve', 'this_round_reply_guidance': guidance}


def stop_label_wakeup(context):
    if wakeup := context['state'].get('label_wakeup'):
        cli('issue', 'wakeup', 'delete', context['issue_id'], wakeup)
        del context['state']['label_wakeup']


def verdict(args, context):
    """```dot
    digraph verdict { node [shape=box]; inspect [label="Read submitted revision"];
        rework [label="Return corrections to Developer"];
        approve [label="Publish Reviewer HTML and read live child labels"];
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
        check_pairs(Path.cwd(), state['commit'], context['issue'])
        manual = manual_required(context)
        state['report_id'] = require_review_html(context, submission_url(context))
        return wait_for_approval(context) if manual else {'phase': 'final_approve'}
    if args.event == 'rework':
        for key in ('review_draft', 'preview_time', 'report_id'):
            state.pop(key, None)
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

    def prepare(upstream, published):
        nonlocal stage
        boundary = git(repo, 'rev-parse', commit + '^')
        previous_main = getattr(args, 'previous_main', None)
        if previous_main and previous_main != boundary:
            raise ValueError('The explicit previous-main boundary must be the approved replay revision\'s parent.')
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
                onto = (rebase / 'onto').read_text().strip()
                git(repo, 'merge-base', '--is-ancestor', onto, upstream)
                replay_tree(repo, base, onto, state['commit'])
                git(repo, 'rebase', '--continue')
        shared_repo(context)
        if published and state.get('integrated'):
            git(repo, 'merge-base', '--is-ancestor', commit, 'HEAD')
            git(repo, 'merge-base', '--is-ancestor', 'HEAD', upstream)
            return
        verify_approved_revision(repo, state['commit'], base, upstream, git(repo, 'rev-parse', 'HEAD'))
        stage = 'Required checks before rebase'
        test(repo, binding)
        stage = 'Feature rebase'
        if published:
            check_replay(base, commit)

    def check_replay(upstream, revision):
        nonlocal stage
        original = git(repo, 'rev-parse', 'HEAD')
        if original != revision:
            git(repo, 'reset', '--keep', revision)
        shared_repo(context)
        state.update(feature=feature_link(repo, binding, revision), diff=diff_report(repo, binding, upstream, state['changes']))
        stage = 'Required checks after rebase'
        test(repo, binding)
        stage = None
        return original

    try:
        check_repo(repo, binding)
        parents = git(repo, 'rev-list', '--parents', '-n', '1', state['commit']).split()
        if len(parents) != 2:
            raise ValueError('The approved feature must be one non-merge commit.')
        base = parents[1]
        integrated = integrate_approved(repo, context, base, prepare=prepare, check_replay=check_replay)
        state.pop('integration_error', None)
        stage = 'Publication cleanup'
        result = finish(context, integrated)
    except ValueError as error:
        detail = str(error)
        if len(detail) > 1200:
            detail = detail[:200] + ' ... ' + detail[-1000:]
        state['integration_error'] = f'{stage} failed.\n{detail}' if stage else detail
        result = {'phase': 'integration_error'}
    if result['phase'] == 'integration_error' and context['phase'] == 'manual_approve' and label_revision is None:
        return wake_recovery(context)
    return result


def amend(args, context):
    repo = reopen(context, context['issue_id'])
    link_feature(context['sop_dir'], repo)
    os.chdir(repo)
    cli('issue', 'status', context['issue_id'], 'in_progress')
    return handoff_on_save(context, context['binding']['developer_id'], 'Amend the delivered feature: ' + args.finding)


def push(args, context):
    repo, binding, state = Path.cwd(), context['binding'], context['state']
    if context['phase'] == 'amending':
        if context['agent_id'] != binding['developer_id']:
            raise ValueError('Only Developer can submit the amendment.')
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
            amended_commit(repo, base, commit)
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
            test(repo, binding)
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
        return finish(context, commit)
    except ValueError as error:
        if not state.get('amend_draft'):
            raise
        state['integration_error'] = 'Amendment publication stopped; preserve the draft and retained rebase: ' + str(error)
        if context['phase'] == 'amending':
            return wake_recovery(context)
        return {'phase': 'integration_error'}
