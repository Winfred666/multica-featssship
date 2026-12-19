"""Develop and review in the issue's shared folder and branch; report to MAIN."""
import json
from pathlib import Path
import re

from featssship import check_repo, check_subject, cli, feature_config, git, test
from integration import amend, handoff, merge_approved, push, verdict, wake_recovery
from shipping import FINAL_DONE, diff_report, feature_link, final_note, parent_worktrees, retained_rebase, shared_repo
from thread import deliver_handoff, handoff_on_save, post, reply_parent
from sop import Branch, Completed, Option, Parameter, State, Workflow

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


def review_view(context):
    return {'instruction': REVIEW_PROMPT +
            '\nPrerequisites: ' + json.dumps(context['binding'].get('prerequisites', [])) + '\n\nReview questions:\n' + '\n'.join(f'Q{i}: {q}' for i, q in enumerate(context['binding']['questions'], 1))}


def integration_view(context):
    stage = ('Main publication and feature checks must succeed before review. Retry preparation, not approval.\n\n'
             if context['state'].get('submission') else '')
    return {'instruction': stage + INTEGRATION_PROMPT + '\n\n' + context['state']['integration_error'] +
            '\n\n' + context['state'].get('conflict_decision', '')}


def artifacts(context):
    if ((thread := context.get('pending_delivery_thread'))
            and context['state'].get('questionnaire', {}).get('forwarded_comment_id')):
        cli('issue', 'comment', 'resolve', thread)
    return deliver_handoff(context)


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
    return handoff_on_save(context, context['binding']['reviewer_id'],
                           decision + ' Resolve only the reported conflict, preserve Git state and run required checks. '
                           'Do not treat this content decision as approval of unrelated edits or alter approval checkpoints. '
                           'If the resolved revision needs fresh review, use the existing rework/submission path.')


def observed(context):
    issue = cli('issue', 'get', context['issue_id'])
    context.update(issue=issue, binding=feature_config(issue))
    if issue['status'] == 'cancelled' or (issue['status'] == 'done' and context['phase'] not in ('done', 'amending')):
        raise Completed(FINAL_DONE, target=Workflow.FINISHED)
    state = context['state']
    child_thread = state.get('reply_parent') or state.get('questionnaire', {}).get('que_comment_id')
    context['args'].thread = ((context['native_comment_id'] or reply_parent(context))
                              if context['native_issue_id'] == context['issue_id'] else child_thread)
    if state.get('questionnaire') or context['args'].event == 'final_approve':
        state['reply_parent'] = child_thread
    elif context['args'].thread:
        state['reply_parent'] = context['args'].thread


def enter_develop(context):
    """Initial entry runs after the runtime's state-owner check."""
    if not context['state'].get('status'):
        cli('issue', 'status', context['issue_id'], 'in_progress')
    return {}


def publish_main(repo, binding, subject):
    """Commit product paths only; leave excluded edits and index entries intact."""
    branch = binding['parent_branch']
    parents = parent_worktrees(repo, binding)
    git(repo, 'fetch', 'origin', branch)
    remote = 'origin/' + branch
    if parents:
        parent = parents[0]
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
    check_subject(repo, binding, feature)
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
        state['commit'] = git(repo, 'rev-parse', 'HEAD')
        git(repo, 'rebase', 'origin/' + binding['parent_branch'])
        feature = git(repo, 'rev-parse', 'HEAD')
        state.update(commit=feature, feature=feature_link(repo, binding, feature), diff=diff_report(repo, binding, changes=state['changes']))
        revisions = 'origin/' + binding['parent_branch'] + '..HEAD'
        if git(repo, 'rev-list', '--count', revisions) != '1' or git(repo, 'rev-list', '--merges', revisions):
            raise ValueError('Keep one feature commit; amend corrections. Do not create merge commits.')
        check_subject(repo, binding, feature)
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


def done_view(context):
    return {'instruction': final_note(context) + '\n\nRequest rework only to revise this delivered feature.'}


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
