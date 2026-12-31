"""Reviewer measures a candidate. Only MAIN can publish a human-approved result."""
from pathlib import Path

from diff_report import CHANGES_GUIDANCE, diff_table, parse_changes
from featssship import (check_feature_diff, check_main, check_subject, clean, cli, comment, config_ref,
                       feature_config, git, link_config, mention)
from adoption import EVALUATION_KEY, amend, finish, locked_issue, pair_status, push, request_integration, reserve
from exp_layout import SUBMISSION, check_pairs
from review_flow import publish_report
from shipping import (COMPLETION_EDGES, approval_options, completion_nodes, delegator, developer, main_thread,
                      require_replay, reviewer)
from thread import deliver_handoff as artifacts
from score import (approval_view, evaluate, mutation_guidance, needs_heal, public_repair, recover_forward, report, report_context,
                   retry_question, revise, to_reviewer)
from sop import Branch, Completed, Option, Parameter, State, Workflow


def observed(context):
    """Check the saved issue pair and source thread independently of the respondent."""
    issue = context.get('issue') or locked_issue(context)
    state, args = context['state'], context['args']
    if not state and (issue['status'] in ('done', 'cancelled') or EVALUATION_KEY in issue['metadata']):
        raise Completed('Experiment already closed. End this turn silently.', target=Workflow.FINISHED)
    binding = feature_config(issue)
    if binding['type'] != 'exp' or issue['parent_issue_id'] != binding['main_issue_id']:
        raise ValueError('Use the experiment issue under its dispatching MAIN.')
    if not state or issue['status'] == 'backlog':
        raise ValueError('Resume experiment setup from the MAIN dispatch.')
    phase = state['status']
    if issue['assignee_id'] != binding['reviewer_id'] and not (
            phase == 'develop' and issue['assignee_id'] == binding['delegator_id']):
        raise ValueError('Use the assigned Reviewer experiment issue.')
    if phase == 'integration':
        main = cli('issue', 'get', binding['main_issue_id'])
        if context['native_issue_id'] != main['id'] or main['assignee_id'] != binding['delegator_id']:
            raise ValueError('Integrate on the dispatching MAIN issue.')
        check_main(context, main)
    context.update(issue=issue, binding=binding)
    trigger = context['native_comment_id'] if context['native_issue_id'] == context['issue_id'] else None
    args.thread = trigger or state['review_thread']
    if phase == 'develop' and args.event == 'init':
        recover_forward(state)


def measure_owner(context):
    return developer(context) if context['phase'] == 'develop' else reviewer(context)


def developer_thread(context):
    state = context['state']
    return {'issue_id': state['developer_issue_id'], 'thread': state['developer_thread']}


def developer_view(context):
    state, binding = context['state'], context['binding']
    content = mention(binding['developer_id'])
    if state.get('finding'):
        content += f" ({state['previous_commit'][:12]}) {state['finding']}"
    instruction = content + '\n\n' + mutation_guidance(binding) + '\n\n' + SUBMISSION
    return {'instruction': instruction}


def paragraph(text):
    if (not text.strip() or '\n' in text or '\r' in text or '```' in text
            or text.lstrip().startswith(('{', '!sop-', '/note'))):
        raise ValueError('Supply one short prose paragraph.')
    return text


def validate_pipeline(repo, commit, child, settings):
    if not (settings.get('pipeline') or settings.get('require_pipeline')):
        return
    path = settings.get('pipeline') or child.get('metadata', {}).get('pipeline')
    try:
        committed = path and git(repo, 'cat-file', '-t', f'{commit}:{path}') == 'blob'
    except ValueError:
        committed = False
    if not committed:
        raise ValueError('Commit the required pipeline file or set its path in the Developer issue metadata.')


def visual_reference(child, settings, args):
    metadata = child.get('metadata', {})
    selected = args.visual_attachment or metadata.get('visual_attachment') or settings.get('visual_attachment')
    for image in child.get('attachments', []):
        if image.get('issue_id') != child['id'] or (selected and image['id'] != selected):
            continue
        if image.get('content_type', '').startswith('image/') and image.get('markdown_url'):
            return {'id': image['id'], 'url': image['markdown_url']}
    if selected or settings.get('require_visual'):
        raise ValueError('Link the required image to the Developer issue.')


def review_issue_url(context):
    from common import request

    config = request('/api/config')
    app = 'https://multica.ai' if config.get('daemon_setup_target') == 'cloud' else config.get('daemon_app_url')
    if not app or not app.startswith(('https://', 'http://')):
        raise ValueError('Configure the Multica app URL to link the review issue.')
    slug = request('/api/workspaces/' + context['workspace_id'])['slug']
    return f"{app.rstrip('/')}/{slug}/issues/{context['issue_identifier']}"


def submitted(args, context):
    state, binding = context['state'], context['binding']
    question = state['questionnaire']['que_comment_id']
    reply = context['native_comment_id'] if context['native_issue_id'] == context['issue_id'] else None
    if reply and reply == state.get('miss', {}).get('reply'):
        return
    if 'commit' in state:
        if args.commit and args.commit != state['commit']:
            raise ValueError('Retry the pinned candidate commit.')
        return
    repo = Path(state['worktree'])
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    if (repo != common / 'featsship' / state['developer_issue_id']
            or git(repo, 'branch', '--show-current') != binding['branch']):
        raise ValueError('Submit from the prepared Developer worktree and branch.')
    clean(repo)
    commit = git(repo, 'rev-parse', '--verify', 'HEAD^{commit}')
    if args.commit and args.commit != commit:
        raise ValueError('Submit the full current candidate commit.')
    git(repo, 'merge-base', '--is-ancestor', state['base'], commit)
    if not check_feature_diff(repo, binding, state['base'], commit):
        raise ValueError('Commit actual changes in the prepared variant folder before answering.')
    if state.get('previous_commit') and not check_feature_diff(repo, binding, state['previous_commit'], commit):
        return retry_question(context, 'Variant unchanged. Revise the variant and commit it before retrying.')
    check_subject(repo, binding, commit)
    diff = diff_table(repo, state['base'], commit, parse_changes(args.changes))
    child = cli('issue', 'get', state['developer_issue_id'])
    validate_pipeline(repo, commit, child, settings := binding['experiment'])
    visual = visual_reference(child, settings, args)
    route = paragraph(args.summary)
    passed = evaluate(context, public_commit=commit)
    if passed is None:
        return public_repair(context, commit)
    state.pop('notice', None)
    if passed is False:
        context['public_miss'] = commit
        return
    state.update(commit=commit, route=route, visual=visual,
                 variant=binding['name'], submission=f"{review_issue_url(context)}#comment-{question}")
    state.pop('finding', None)
    state.pop('miss', None)
    comment(context['issue_id'], f"{route}\n\nCandidate `{commit}`\n\n{diff}", reply or question)
    context['save_state']()


def measure(args, context):
    """```dot
    digraph measure { pinned_commit -> driver -> measurement; public_miss -> measurement; saved_miss -> measurement;
        measurement -> repair [label="setup failure or no score"];
        measurement -> report [label="pass"];
        measurement -> failure_report [label="miss at or beyond max_attempts"];
        measurement -> develop [label="public miss, saved miss or miss below max_attempts"]; }
    ```"""
    state = context['state']
    if commit := context.get('public_miss'):
        revise(context, 'Public DEV target missed. Revise the variant, commit and resubmit.', public_commit=commit)
    if state.get('miss'):
        return {'phase': 'develop', 'this_round_reply_guidance': 'End this turn silently.'}
    if 'passed' not in state:
        passed = evaluate(context)
        if passed is None:
            return to_reviewer(context, 'repair', 'Diagnose and repair the private benchmark')
        state['passed'] = passed
        state['failure_count'] = 0 if passed else state.get('failure_count', 0) + 1
        context['save_state']()
    if not state['passed'] and not needs_heal(context):
        revise(context, 'Target missed. Revise the variant, commit and resubmit.')
        return {'phase': 'develop', 'this_round_reply_guidance': 'End this turn silently.'}
    evidence = {key: state[key] for key in ('variant', 'base', 'commit', 'route', 'submission', 'visual',
                                           'passed', 'failure_count')}
    settings = context['binding'].get('experiment', {})
    baseline = context['issue']['metadata'].get('baseline_score', settings.get('baseline_score'))
    if baseline is not None:
        state['baseline_score'] = evidence['baseline_score'] = baseline
    link_config(context['issue_id'], evidence, EVALUATION_KEY)
    if state['passed']:
        return to_reviewer(context, 'report', 'Audit the passing candidate')
    return to_reviewer(context, 'failure_report', 'Submit a failure report')


def submit(args, context):
    """```dot
    digraph submit { saved_evidence -> verify_pdf -> publish;
        publish -> manual_approve [label="pass"];
        publish -> manual_heal [label="budget exhausted"]; }
    ```"""
    require_replay(context)
    state = context['state']
    check_pairs(Path(state['worktree']), state['commit'], context['issue'], context['binding'])
    evidence = config_ref(context['issue'], EVALUATION_KEY)
    if (not evidence or evidence.get('passed') is not state.get('passed')
            or any(evidence.get(key) != state[key] for key in ('base', 'commit', 'variant', 'submission', 'failure_count'))):
        raise ValueError('Measure this candidate before reporting.')
    publication = report_context(context)
    publish_report(publication, args.pdf)
    state.update(report_id=publication['state']['report_id'], report_digest=publication['state']['report_digest'])
    context['save_state']()
    pair_status(context, 'in_review')
    return {'phase': 'manual_approve' if state['passed'] else 'manual_heal',
            'this_round_reply_guidance': 'End this turn silently.'}


def decide(args, context):
    """```dot
    digraph decide { suspect_pass -> rework; member -> approve -> reserve -> MAIN; member -> rework -> Developer;
        member -> cancel -> release; }
    ```"""
    if args.event == 'approve':
        reserve(context)
        return request_integration(context)
    if args.event == 'rework':
        pair_status(context, 'in_progress')
        revise(context, args.finding)
        return {'phase': 'develop', 'this_round_reply_guidance': 'End this turn silently.'}
    return finish(args, context)


workflow = Workflow(
    State('develop', SUBMISSION, initial=True, precheck=observed, delivery=developer_thread, view=developer_view, preview=SUBMISSION),
    Option('candidate_ready', 'Submit the public route and run benchmark_dev on the commit.', submitted, owner=developer,
           params=(Parameter('--summary', 'One verbatim method and public checks paragraph'),
                   Parameter('--changes', CHANGES_GUIDANCE),
                   Parameter('--commit', 'Optional full HEAD assertion', required=False),
                   Parameter('--visual-attachment', 'Disambiguate linked image', required=False))),
    State('review', 'Run measure on the pinned amendment. Keep REV inputs, logs and results private.',
          precheck=observed),
    State('repair', 'REV returned no score. Diagnose and repair the benchmark privately. Keep the rules, data and '
          'solution unchanged. Only after repair, run measure on the pinned commit.', precheck=observed),
    Option('measure', 'Score the pinned candidate with benchmark_rev.', measure, owner=measure_owner),
    Branch('measurement', 'Pass, exhausted attempts, retry candidate, or repair benchmark?'),
    State('manual_heal', 'Review the attached failure report. Request rework or cancel?',
          precheck=observed, delivery=main_thread, view=approval_view, preview='Review the failure report.'),
    State('report', 'Audit the passing variant.', precheck=observed,
          view=report, preview='Reviewer: request rework for shortcuts or overfitting, otherwise report now.'),
    State('failure_report', 'Report the exhausted attempt budget.', precheck=observed,
          view=report, preview='Reviewer: submit the failure report for human review.'),
    Option('submit', 'Verify and publish the Typst Daily Report for human review.', submit, owner=reviewer,
           params=(Parameter('--pdf', 'Submitted release/report.pdf'),)),
    State('manual_approve', 'Adopt this variant and cancel its module competitors after integration?',
          precheck=observed, delivery=main_thread, view=approval_view, preview='Review the measured candidate.'),
    *approval_options('approve', decide, decide),
    State('integration', 'MAIN: integrate the approved candidate. Preserve the experiment on failure and retry integrate.',
          precheck=observed),
    Option('integrate', 'Publish and verify the approved candidate on current main.', finish, owner=delegator),
    *completion_nodes(observed, amend,
                      'Reviewer: amend only the delivered variant outside Developer Bubblewrap. Commit the correction. '
                      'Run push for the public check, then measure and request fresh approval.'),
    Option('push', 'Check the committed amendment with benchmark_dev before measurement.', push, owner=reviewer),
    edges=(('develop', 'candidate_ready'), ('candidate_ready', 'measure'),
           ('review', 'measure'), ('repair', 'measure'), ('measure', 'measurement'),
           ('measurement', 'repair'), ('measurement', 'develop'),
           ('measurement', 'report'), ('report', 'rework'),
           ('measurement', 'failure_report'), ('failure_report', 'submit'),
           ('report', 'submit'), ('submit', 'manual_approve'), ('submit', 'manual_heal'),
           ('manual_heal', 'rework'), ('manual_heal', 'cancel'),
           ('manual_approve', 'approve'), ('approve', 'integration'), ('integration', 'integrate'),
           ('integrate', 'merge_result'), ('merge_result', 'manual_approve'),
           *COMPLETION_EDGES, ('push', 'review'), ('manual_approve', 'rework'),
           ('rework', 'develop'), ('manual_approve', 'cancel'), ('cancel', Workflow.FINISHED)),
)
