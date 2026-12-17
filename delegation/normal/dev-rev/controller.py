"""Develop and review in the issue's shared folder and branch; report to MAIN."""
from pathlib import Path
import os
import json
import re
import sys
from time import sleep

from featssship import check_repo, clean, cli, comment, feature_config, git, has_manual, run, test
from thread import post, reply_parent, wake_callback
from sop import Branch, Completed, Option, Parameter, State, Workflow

FINAL_DONE = 'directly and silently end this turn'

REVIEW_PROMPT = ('Reviewer: inspect the submitted diff in this issue\'s shared folder and branch '
                 'without source edits or tests. '
                 'Answer the selected review questions in --finding. Approve or return corrections.')

INTEGRATION_PROMPT = ('Reviewer, preserve interrupted Git operations, main edits and stashes. '
                      'Repair within your authority without editing tracked code or bypassing checks, then run environment_repaired. '
                      'Clean rebases retain approval. Use rework for source changes requiring fresh review and approval. '
                      'Use report_conflict only if upstream and incoming intent are ambiguous.')


def owner(role):
    return lambda context: cli('agent', 'get', context['binding'][role + '_id'])


def outer_owner(context):
    binding = context['binding']
    return {'issue_id': binding['main_issue_id'], 'thread': binding['dispatch_thread'],
            'id': None, 'content': ('/note sub-issue DONE' if context['phase'] == 'done' else
                                  'Resolve upstream versus incoming feature intent.' if context['phase'] == 'conflict_decide'
                                  else 'Review passed. Approve integration or return corrections to Developer.')}


def handoff(context, role, message):
    state = context['state']
    return handoff_on_save(context, role,
                           message + f'\n\nSubmitted revision: {state["feature"]}\n\n{state["diff"]}')


def review_view(context):
    return {'instruction': REVIEW_PROMPT +
            '\nPrerequisites: ' + json.dumps(context['binding'].get('prerequisites', [])) + '\n\nReview questions:\n' + '\n'.join(f'Q{i}: {q}' for i, q in enumerate(context['binding']['questions'], 1))}


def integration_view(context):
    stage = ('Main publication and feature checks must succeed before review. Retry preparation, not approval.\n\n'
             if context['state'].get('submission') else '')
    return {'instruction': stage + INTEGRATION_PROMPT + '\n\n' + context['state']['integration_error'] +
            '\n\n' + context['state'].get('conflict_decision', '')}


def wake_recovery(context):
    return {'phase': 'integration_error',
            **handoff_on_save(context, 'reviewer', context['state']['integration_error'])}


def resume_reviewer(args, context):
    # Multica suppresses self-mentions and the creating task's own completion
    # event. A one-time wakeup queues behind the Reviewer callback.
    state = context['state']
    stage = state['integration_error'].splitlines()[0]
    resume = f"Resume integration_error in {state['workdir']} with `multica sop run {context['skill']}`."
    try:
        if not state.get('reply_parent'):
            raise ValueError('No saved child thread for Reviewer recovery.')
        wakeup = cli('issue', 'wakeup', 'create', context['issue_id'], '--kind', 'at', '--after', '1s', '--mode', 'once',
                     '--agent-id', context['binding']['reviewer_id'], '--parent', state['reply_parent'],
                     '--instruction', f'{stage} {resume}')
        if not wakeup.get('id') or not wakeup.get('enabled'):
            raise ValueError(wakeup.get('last_error') or 'Multica did not enable the Reviewer wakeup.')
    except ValueError as error:
        comment(context['issue_id'], f'/note {stage} Reviewer wakeup failed ({error}).', args.thread)


def handoff_on_save(context, role, message):
    context['pending_handoff'] = (context['binding'][role + '_id'], message)
    return {'this_round_reply_guidance': FINAL_DONE}


def artifacts(context):
    # The native publication hook runs after forwarding the addressed questionnaire.
    if ((thread := context.get('pending_delivery_thread'))
            and context['state'].get('questionnaire', {}).get('forwarded_comment_id')):
        cli('issue', 'comment', 'resolve', thread)
    if handoff := context.get('pending_handoff'):
        wake_callback(context, *handoff)
    return {}


def report_conflict(args, context):
    context['state']['conflict_comparison'] = args.comparison
    return {'this_round_reply_guidance': 'Explain upstream versus incoming with one minimal visual in the MAIN dispatch thread. '
            'Use the actual feature descriptions and conflicting files; do not infer newer intent from timestamps. '
            'The native questionnaire forwards the decision to MAIN. End this turn without choosing for outer.'}


def conflict_view(context):
    return {'instruction': 'Which feature should survive? Upstream = main; incoming = this feature. '
            'Custom supplies resolution instructions to Reviewer.\n\n' + context['state']['conflict_comparison']}


def choose_conflict(args, context):
    decision = {'use_upstream': 'Keep upstream main in the reported conflict.',
                'use_incoming': 'Keep the incoming feature in the reported conflict.',
                'custom_resolution': getattr(args, 'steer', '')}[args.event]
    context['state']['conflict_decision'] = 'Outer conflict decision: ' + decision
    return handoff_on_save(context, 'reviewer',
                           decision + ' Resolve only the reported conflict, preserve Git state and run required checks. '
                           'Do not treat this content decision as approval of unrelated edits or alter approval checkpoints. '
                           'If the resolved revision needs fresh review, use the existing rework/submission path.')


def observed(context):
    issue = cli('issue', 'get', context['issue_id'])
    context.update(issue=issue, binding=feature_config(issue))
    if issue['status'] == 'cancelled' or (issue['status'] == 'done' and context['phase'] not in ('done', 'amending')):
        raise Completed(FINAL_DONE, target=Workflow.FINISHED)
    state = context['state']
    # The daemon removes the approval command after completion. Keep the durable
    # child thread for recovery while replying to the native trigger this round.
    child_thread = state.get('reply_parent') or state.get('questionnaire', {}).get('que_comment_id')
    context['args'].thread = ((context['native_comment_id'] or reply_parent(context))
                              if context['native_issue_id'] == context['issue_id'] else child_thread)
    if context['args'].event == 'final_approve':
        state['reply_parent'] = child_thread
    elif context['args'].thread:
        state['reply_parent'] = context['args'].thread


def enter_develop(context):
    """Initial entry runs after the runtime's state-owner check."""
    if not context['state'].get('status'):
        cli('issue', 'status', context['issue_id'], 'in_progress')
    return {}


def feature_repo(context):
    common = Path(git(Path.cwd(), 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    repo = common / 'featsship' / context['issue_id']
    if not repo.is_dir():
        raise ValueError('The prepared issue feature worktree is missing: ' + str(repo))
    os.chdir(repo)
    return repo


def shared_repo(context):
    repo = feature_repo(context)
    clean(repo)
    check_repo(repo, context['binding'])
    branch = git(repo, 'branch', '--show-current')
    if branch != context['binding']['branch']:
        raise ValueError('Use the one feature branch selected by MAIN in this issue folder.')
    return repo


def checkout(context, common, commit):
    repo = common / 'featsship' / context['issue_id']
    git(common, 'worktree', 'add', '-b', context['binding']['branch'], str(repo), commit)
    os.chdir(repo)


def feature_link(repo, binding, commit):
    remote = binding['repository'].removesuffix('.git').replace('git@github.com:', 'https://github.com/').rstrip('/')
    return f'[{git(repo, "log", "-1", "--format=%s", commit)}]({remote}/commit/{commit})'


def parent_worktrees(repo, binding):
    ref = 'refs/heads/' + binding['parent_branch']
    paths = [block.splitlines()[0][9:] for block in git(repo, 'worktree', 'list', '--porcelain').split('\n\n')
             if '\nbranch ' + ref + '\n' in '\n' + block + '\n']
    return [Path(path) for path in paths if git(path, 'rev-parse', '--is-inside-work-tree') == 'true']


def publish_main(repo, binding, subject):
    """Commit product paths only; leave excluded edits and index entries intact."""
    branch = binding['parent_branch']
    parents = parent_worktrees(repo, binding)
    git(repo, 'fetch', 'origin', branch)
    remote = 'origin/' + branch
    if parents:
        parent = parents[0]
        # Git ignores plus these private/local paths also protect already-staged files.
        exclusions = ('.env*', '*credentials*', '*secret*', '*.pem', '*.key',
                      '.agents/**', '.multica/**', '.state/**', '.venv/**',
                      '__pycache__/**', '*.pyc', 'build/**', 'dist/**', 'generated/**',
                      'logs/**', 'workdirs/**', 'config.local.*')
        paths = ('.', *(':(glob,exclude)**/' + pattern for pattern in exclusions))
        pending = set(git(parent, 'diff', '--name-only', '-z', 'HEAD', '--', *paths).split('\0'))
        pending.update(git(parent, 'ls-files', '--others', '--exclude-standard', '-z', '--', *paths).split('\0'))
        pending.difference_update(git(parent, 'ls-files', '--cached', '--ignored', '--exclude-standard', '-z').split('\0'))
        pending.discard('')
        if pending:
            if not subject or not re.fullmatch(r'[a-z]+(?:\([^()\n]+\))?!?: [^\n]+', subject):
                raise ValueError('Inspect pending main product changes and supply --main-subject with a meaningful semantic subject, usually simplify(<scope>): <change>.')
            literals = [':(literal)' + path for path in sorted(pending)]
            git(parent, 'add', '--all', '--', *literals)
            git(parent, 'commit', '--only', '-m', subject, '--', *literals)
        git(parent, 'merge', '--ff-only', remote)
    else:
        local = git(repo, 'rev-parse', branch)
        base = git(repo, 'merge-base', local, remote)
        if base == local:
            git(repo, 'update-ref', 'refs/heads/' + branch, git(repo, 'rev-parse', remote), local)
        else:
            git(repo, 'merge-base', '--is-ancestor', remote, local)
    ref = 'refs/heads/' + branch
    if git(repo, 'rev-parse', branch) != git(repo, 'rev-parse', remote):
        git(repo, 'push', 'origin', ref + ':' + ref)


def submit(args, context):
    """```dot
    digraph submit { node [shape=box]; main [label="Commit main product edits; push all local main commits"];
        prepare [label="Rebase feature; verify one commit; run required checks"];
        review [label="Push reserved branch if owned; request Reviewer"];
        recover [label="Reviewer: recover Git failure; source conflicts to Developer"];
        main -> prepare -> review; main -> recover [label="error"]; prepare -> recover [label="error"]; }
    ```"""
    repo, binding, state = shared_repo(context), context['binding'], context['state']
    feature = git(repo, 'rev-parse', 'HEAD')
    try:
        changes = json.loads(args.changes)
    except json.JSONDecodeError as error:
        raise ValueError('Supply --changes as a JSON object mapping changed file paths to behavior explanations, not prose.') from error
    report = diff_report(repo, binding, changes=changes)
    metadata = context['issue']['metadata']
    if metadata.get('git_remote_branch') == binding['branch']:
        state.setdefault('remote_lease', metadata['git_base_commit'])
    published = getattr(args, 'published_revision', None)
    if published:
        if not state.get('remote_lease'):
            raise ValueError('Recovery requires a remote branch reserved by MAIN.')
        ref = 'refs/heads/' + binding['branch']
        if (git(repo, 'ls-remote', 'origin', ref).split() != [published, ref]
                or git(repo, 'rev-parse', 'refs/remotes/origin/' + binding['branch']) != published):
            raise ValueError('The recovery revision must exactly match the live and tracked feature branch.')
    if not args.thread:
        args.thread = state['reply_parent'] = post(context, args.summary + '\n\n' + report)['id']
    state['changes'] = changes
    if published:
        state['remote_lease'] = published
    state.pop('integrated', None)
    state.update(commit=feature, feature=feature_link(repo, binding, feature), diff=report,
                 submission={'main_subject': args.main_subject})
    context['save_state']()
    result = prepare_review(args, context)
    if result['phase'] == 'integration_error':
        return wake_recovery(context)
    message = args.summary + '\n\nVerified: `' + binding['test_command'] + '` passed.'
    result.update(handoff(context, 'reviewer', message))
    return result


def prepare_review(args, context):
    repo, binding, state = Path.cwd(), context['binding'], context['state']
    submission = state['submission']
    if getattr(args, 'main_subject', None):
        submission['main_subject'] = args.main_subject
    try:
        check_repo(repo, binding)
        rebase = retained_rebase(repo)
        if rebase:
            if ((rebase / 'orig-head').read_text().strip() != state['commit'] or
                    (rebase / 'head-name').read_text().strip() != 'refs/heads/' + binding['branch']):
                raise ValueError('Preserve the unrelated retained rebase for Reviewer judgment.')
            git(repo, 'rebase', '--continue')
        shared_repo(context)
        publish_main(repo, binding, submission['main_subject'])
        # Retain the original revision until a failed rebase has been continued.
        state['commit'] = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'rebase', 'origin/' + binding['parent_branch'])
        feature = git(repo, 'rev-parse', 'HEAD')
        state.update(commit=feature, feature=feature_link(repo, binding, feature), diff=diff_report(repo, binding, changes=state['changes']))
        revisions = 'origin/' + binding['parent_branch'] + '..HEAD'
        if git(repo, 'rev-list', '--count', revisions) != '1' or git(repo, 'rev-list', '--merges', revisions):
            raise ValueError('Keep one feature commit; amend corrections. Do not create merge commits.')
        test(repo, binding['test_command'])
        if lease := state.get('remote_lease'):
            ref = 'refs/heads/' + binding['branch']
            git(repo, 'push', '--force-with-lease=' + ref + ':' + lease, 'origin', 'HEAD:' + ref)
            state['remote_lease'] = feature
        context['save_state']()
        state.pop('integration_error', None)
        cli('issue', 'status', context['issue_id'], 'in_review')
        state.pop('submission')
        return {'phase': 'review'}
    except ValueError as error:
        state['integration_error'] = 'Before review, publication/preparation stopped: ' + str(error)
        return {'phase': 'integration_error'}


def recover(args, context):
    if context['state'].get('submission'):
        return prepare_review(args, context)
    if context['state'].get('amend_draft'):
        return push(args, context)
    return merge_approved(args, context)


def diff_report(repo, binding, base=None, changes=None):
    base = base or git(repo, 'merge-base', 'origin/' + binding['parent_branch'], 'HEAD')
    rows = [line.split('\t', 2) for line in git(repo, 'diff', '--numstat', base, 'HEAD').splitlines()]
    sizes = [(int(added) if added != '-' else 0, int(deleted) if deleted != '-' else 0, path)
             for added, deleted, path in rows]
    totals = f'+{sum(a for a, _, _ in sizes)} / -{sum(d for _, d, _ in sizes)} lines across {len(rows)} files'
    remote = binding['repository'].removesuffix('.git').replace('git@github.com:', 'https://github.com/').rstrip('/')
    head = git(repo, 'rev-parse', 'HEAD')
    totals += f' · [Full diff]({remote}/compare/{base}...{head})'
    largest = sorted(sizes, key=lambda row: row[0] + row[1], reverse=True)[:3]
    if not isinstance(changes, dict) or any(not isinstance(changes.get(path), str) or not changes[path].strip() for _, _, path in largest):
        raise ValueError('Supply --changes as a JSON object mapping each of the three largest changed paths to its behavior explanation.')
    table = ['| File | Added / deleted | Change |', '| --- | --- | --- |']
    table += [f"| `{path}` | +{added} / -{deleted} | {changes[path].replace('|', chr(92) + '|').replace(chr(10), ' ')} |"
              for added, deleted, path in largest]
    return totals + ('\n\n' + '\n'.join(table) if rows else '')


def final_note(context):
    state, binding = context['state'], context['binding']
    if state.get('cancel_reason'):
        return '/note sub-issue CANCELLED: ' + state['cancel_reason']
    note = '/note sub-issue DONE: ' + state['feature'] + '.'
    source = binding.get('github_issue')
    if source:
        issue = json.loads(run('gh', 'issue', 'view', source, '--json', 'state,title,url'))
        if issue['state'] == 'CLOSED':
            note += f" GitHub issue [{issue['title']}]({issue['url']}) solved and closed."
    return note + '\n\nVerified: `' + binding['test_command'] + '` passed.\n\n' + state['diff'] + ('\n\n' + state['main_restore_warning'] if state.get('main_restore_warning') else '')


def manual_required(context):
    # Issue detail can silently return [] on a label read error. The labels endpoint fails explicitly.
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
        return wait_for_approval(context) if manual_required(context) else {'phase': 'final_approve'}
    if args.event == 'rework':
        if context['phase'] == 'integration_error':
            state.pop('integration_error', None)
            state.pop('submission', None)
        cli('issue', 'status', context['issue_id'], 'in_progress')
        if context['phase'] == 'manual_approve':
            return handoff_on_save(context, 'developer', 'Corrections requested: ' + args.finding)
        return handoff(context, 'developer', args.finding)
    return {}


def retained_rebase(repo):
    return next((repo / git(repo, 'rev-parse', '--git-path', name)
                 for name in ('rebase-merge', 'rebase-apply')
                 if (repo / git(repo, 'rev-parse', '--git-path', name)).is_dir()), None)


def approved_rebase_tree(repo, binding, approved, upstream):
    """Reconstruct a clean replay without touching the index or retained rebase."""
    try:
        if len(git(repo, 'rev-list', '--parents', '-n', '1', approved).split()) != 2:
            raise ValueError('The approved feature must be one non-merge commit.')
        git(repo, 'merge-base', '--is-ancestor', upstream, 'origin/' + binding['parent_branch'])
        return git(repo, 'merge-tree', '--write-tree', '--merge-base=' + approved + '^',
                   upstream, approved).splitlines()[0]
    except ValueError as error:
        raise ValueError('Cannot verify a clean replay of the approved feature onto main. '
                         'Preserve Git state; only corrections to the feature need Developer resubmission and fresh approval.') from error


def verify_approved_revision(repo, binding, approved, revision='HEAD'):
    candidate = git(repo, 'rev-parse', revision)
    if candidate == approved:
        return
    parents = git(repo, 'rev-list', '--parents', '-n', '1', candidate).split()
    if (len(parents) != 2 or
            git(repo, 'rev-parse', candidate + '^{tree}') != approved_rebase_tree(repo, binding, approved, parents[1])):
        raise ValueError(f'Revision {candidate} is not a clean replay of the approved feature; changed code needs Developer resubmission and fresh approval.')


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
                # Leave the existing human question unanswered on unrelated label edits.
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
        # The 8 KiB issue metadata includes both the error and its rendered view.
        detail = str(error)
        if len(detail) > 1200:
            detail = detail[:200] + ' ... ' + detail[-1000:]
        state['integration_error'] = f'{stage} failed.\n{detail}'
        result = {'phase': 'integration_error'}
    if result['phase'] == 'integration_error' and context['phase'] == 'manual_approve' and label_revision is None:
        return {'phase': 'resume_reviewer'}
    return result


def advance_parent(repo, binding, integrated, previous=None, approved=None):
    ref = 'refs/heads/' + binding['parent_branch']
    parents = parent_worktrees(repo, binding)
    old = git(repo, 'for-each-ref', '--format=%(objectname)', ref)
    if previous and old not in (previous, integrated):
        raise ValueError('The local parent changed during publication; preserve it and retry against its latest tip.')
    if old == integrated:
        return ''
    warning = ''
    if parents:
        parent = parents[0]
        if retained_rebase(parent) or any((parent / git(parent, 'rev-parse', '--git-path', name)).exists()
                                         for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD')):
            raise ValueError('Main has an interrupted Git operation; preserve it for Reviewer recovery.')
        if approved and git(parent, 'ls-files', '--unmerged'):
            try:
                verify_approved_revision(repo, binding, approved, old)
            except ValueError as error:
                raise ValueError('Cannot verify local main as the approved feature; preserve main and its conflicts for Reviewer recovery.') from error
            # Publication pushes the verified commit, not the checked-out main ref.
            warning = (f'Main conflict and existing stashes left untouched in {parent}; '
                       f'local main remains at {old}. Publishing verified {integrated} directly.')
            print(warning, file=sys.stderr)
            return warning
        stash = None
        if git(parent, 'status', '--porcelain'):
            git(parent, 'stash', 'push', '--include-untracked', '-m', 'featssship: preserve main working edits')
            stash = git(parent, 'rev-parse', 'refs/stash')
        command = ('reset', '--keep') if previous else ('merge', '--ff-only')
        try:
            git(parent, *command, integrated)
        finally:
            if stash:
                try:
                    git(parent, 'stash', 'apply', '--index', stash)
                except ValueError as error:
                    warning = f'Main edits could not be restored automatically in {parent}; stash {stash} retained. {error}'
                    print(warning, file=sys.stderr)
                else:
                    if git(parent, 'rev-parse', 'refs/stash') == stash:
                        git(parent, 'stash', 'drop', 'stash@{0}')
    else:
        if old and not previous:
            git(repo, 'merge-base', '--is-ancestor', old, integrated)
        git(repo, 'update-ref', ref, integrated, old)
    return warning


def done_view(context):
    return {'instruction': final_note(context) + '\n\nRequest rework only to revise this delivered feature.'}


def amend(args, context):
    repo = Path.cwd()
    check_repo(repo, context['binding'])
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    checkout(context, common, context['state']['integrated'])
    cli('issue', 'status', context['issue_id'], 'in_progress')
    return handoff_on_save(context, 'developer', 'Amend the delivered feature: ' + args.finding)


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
            # The amended feature is a sibling of the delivered commit. Create a
            # temporary delta commit so Git can replay only the correction.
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


def transient_push_failure(error):
    message = str(error).lower()
    # A failing pre-push hook can print its own network errors. Git appends
    # "failed to push some refs" when the hook rejects the push.
    if re.search(r'failed to push some refs|rejected|\bhook\b|denied|authentication|protected branch|'
                 r'non-fast-forward|policy violation|(?:http |returned error: )4\d\d\b', message):
        return False
    return bool(re.search(r'could not resolve host|temporary failure in name resolution|failed to connect to|'
                          r'connection (?:reset|refused|timed out)|operation timed out|network is unreachable|'
                          r'empty reply from server|remote end hung up unexpectedly|(?:http |returned error: )50[234]\b',
                          message))


def push_parent(repo, branch, commit):
    ref = 'refs/heads/' + branch
    for delay in (1, 2, None):
        try:
            git(repo, 'push', 'origin', commit + ':' + ref)
            return
        except ValueError as error:
            if not transient_push_failure(error):
                raise
            if delay:
                sleep(delay)
            # A lost reply can hide a successful push, even on the last attempt.
            tip = git(repo, 'ls-remote', 'origin', ref).split()
            if tip == [commit, ref]:
                return
            if delay is None or tip != [git(repo, 'rev-parse', commit + '^'), ref]:
                raise


def finish(context, integrated=None, published=False):
    """Reuse publication/cleanup for retained done; only cancellation finishes the SOP."""
    repo, binding, state = shared_repo(context), context['binding'], context['state']
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    if repo.resolve() != (common / 'featsship' / context['issue_id']).resolve():
        raise ValueError('Finish from this issue’s prepared feature worktree.')
    cancelled = state.get('cancel_reason')
    integrated = integrated or state.get('integrated')
    if not cancelled and not published:
        try:
            push_parent(repo, binding['parent_branch'], integrated)
        except ValueError as error:
            state['integration_error'] = f"Required checks passed. Push to {binding['parent_branch']} failed.\n{error}"
            return {'phase': 'integration_error'}
    if not cancelled and (lease := state.get('remote_lease')):
        ref = 'refs/heads/' + binding['branch']
        if git(repo, 'ls-remote', 'origin', ref):
            git(repo, 'push', '--force-with-lease=' + ref + ':' + lease, 'origin', ':' + ref)
        state.pop('remote_lease')
    os.chdir(common)
    run('git', '--git-dir', str(common), 'worktree', 'remove', str(repo))
    run('git', '--git-dir', str(common), 'branch', '-D', binding['branch'])
    if not cancelled:
        state['integrated'] = integrated
        state.pop('amend_draft', None)
        state.pop('amend_base', None)
    if cancelled:
        comment(binding['main_issue_id'], final_note(context), binding['dispatch_thread'])
    cli('issue', 'metadata', 'delete', context['issue_id'], '--key', 'git_base_commit')
    if context['issue']['metadata'].get('git_remote_branch'):
        cli('issue', 'metadata', 'delete', context['issue_id'], '--key', 'git_remote_branch')
    cli('issue', 'status', context['issue_id'], 'cancelled' if cancelled else 'done')
    if not cancelled:
        context['pending_delivery_thread'] = binding['dispatch_thread']
    return {'phase': Workflow.FINISHED if cancelled else 'done',
            'this_round_reply_guidance': FINAL_DONE}


workflow = Workflow(
    State('develop', 'Developer: implement the issue request on MAIN’s feature branch in the current issue folder. '
          'Keep one feature commit; amend corrections, never merge. Continue any retained rebase, then submit. '
          'Inspect main product edits and supply --main-subject, usually simplify(<scope>): <change>; '
          'submission publishes main, rebases the feature and runs required checks before review.',
          initial=True, precheck=observed, view=enter_develop, owner=owner('developer'), preview='Developer: implement, test and submit the feature.'),
    State('review', REVIEW_PROMPT,
          precheck=observed, owner=owner('reviewer'), view=review_view, preview='Reviewer: inspect the submitted revision and selected review questions.'),
    State('manual_approve', 'Approve integration?',
          precheck=observed, owner=outer_owner),
    State('integration_error', INTEGRATION_PROMPT, precheck=observed, view=integration_view, owner=owner('reviewer'), preview='Reviewer: diagnose integration failure and select recovery or rework.'),
    State('conflict_decide', 'Choose upstream, incoming or custom resolution.', precheck=observed,
          owner=outer_owner, view=conflict_view, preview='MAIN: decide unresolved upstream versus incoming feature intent.'),
    State('done', 'Feature commit already pushed to the parent branch. Use amend to revise that pushed feature.',
          precheck=observed, view=done_view, owner=outer_owner, preview='Feature pushed. Request rework only for this feature.'),
    State('amending', 'Developer: minimal inline replacements within the delivered feature only; reject another feature. '
          'Verify, then push for automatic replay/publication preserving newer main commits. No fresh review or approval.',
          precheck=observed, owner=owner('developer')),
    Option('submit', prompt='Request review. Map the three largest changed paths to behavior summaries in --changes JSON.', action=submit,
           params=(Parameter('--summary', 'Delivered behavior and evidence'),
                   Parameter('--changes', 'JSON object: changed file paths to behavior explanations'),
                   Parameter('--published-revision', 'Recovery only: verified live and tracked feature revision to lease', required=False),
                   Parameter('--main-subject', 'Meaningful semantic subject for pending main product changes', required=False))),
    Option('approve', prompt='Approve the revision. The child’s manual label requires human approval.', action=verdict,
           params=(Parameter('--finding', 'Review answers and evidence'),)),
    Option('rework', prompt='rework', action=verdict,
           params=(Parameter('--finding', 'Quick diagnosis and required Developer corrections'),)),
    Option('cancel', prompt='cancel', action=verdict,
           params=(Parameter('--reason', 'Concrete cancellation blocker'),)),
    Option('final_approve', prompt='approve', action=merge_approved,
           params=(Parameter('--on-label-change', 'Resume only if manual was removed from this approved revision.', required=False),)),
    Option('resume_reviewer', prompt='Wake Reviewer after a failed manual publication.', action=resume_reviewer),
    Option('environment_repaired', prompt='Reviewer recovery completed: retry publication with required checks.', action=recover,
           params=(Parameter('--main-subject', 'Semantic subject for pending main product changes', required=False),
                   Parameter('--previous-main', 'Explicit parent boundary to replace a verified history-wide replay', required=False))),
    Option('report_conflict', prompt='Cannot determine newer intent: ask MAIN.', action=report_conflict,
           params=(Parameter('--comparison', 'Minimal visual comparing actual upstream/incoming features and conflicted files'),)),
    Option('use_upstream', prompt='Keep upstream', action=choose_conflict),
    Option('use_incoming', prompt='Keep incoming', action=choose_conflict),
    Option('custom_resolution', prompt='Custom resolution', action=choose_conflict,
           params=(Parameter('--steer', 'Resolution instructions for Reviewer'),)),
    Option('amend', prompt='Request rework of the delivered feature.', action=amend,
           params=(Parameter('--finding', 'Required corrections to the delivered feature'),)),
    Option('push', prompt='Publish the amendment. Map the three largest changed paths to behavior summaries in --changes JSON.', action=push,
           params=(Parameter('--changes', 'JSON object: changed file paths to behavior explanations'),)),
    Branch('approval', 'Child has the manual label?'),
    Branch('merge_result', 'Publication successful?'),
    edges=(
        ('develop', 'submit'), ('develop', 'cancel'),
        ('submit', 'merge_result'),
        ('review', 'approve'), ('review', 'rework'), ('review', 'cancel'),
        ('approve', 'approval'),
        ('approval', 'manual_approve'), ('approval', 'final_approve'),
        ('manual_approve', 'rework'), ('manual_approve', 'final_approve'), ('manual_approve', 'cancel'),
        ('final_approve', 'merge_result'),
        ('merge_result', 'resume_reviewer'), ('resume_reviewer', 'integration_error'),
        ('merge_result', 'integration_error'), ('merge_result', 'done'), ('merge_result', 'review'),
        ('integration_error', 'environment_repaired'), ('integration_error', 'rework'),
        ('integration_error', 'report_conflict'), ('report_conflict', 'conflict_decide'),
        ('conflict_decide', 'use_upstream'), ('conflict_decide', 'use_incoming'), ('conflict_decide', 'custom_resolution'),
        ('use_upstream', 'integration_error'), ('use_incoming', 'integration_error'), ('custom_resolution', 'integration_error'),
        ('environment_repaired', 'merge_result'),
        ('rework', 'develop'), ('cancel', Workflow.FINISHED),
        ('done', 'amend'), ('amend', 'amending'),
        ('amending', 'push'), ('push', 'merge_result'),
    ),
    params=(Parameter('--thread', 'Original child thread (optional)', required=False),),
)
