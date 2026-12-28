"""Reviewer measures a candidate. Only MAIN can publish a human-approved result."""
import shlex
import shutil
from pathlib import Path

from diff_report import CHANGES_GUIDANCE, diff_table, parse_changes
from featssship import (DELEGATION_KEY, bind_direction, check_feature_diff, check_main, check_repo, check_subject,
                       clean, cli, comment, config_ref, feature_config, git, index_worktree, link_config, mention, repo_root)
from adoption import EVALUATION_KEY, amend, finish, locked_issue, pair_status, push, request_integration, reserve
from exp_layout import check_pairs, public_checks, run_pair
from review_flow import publish_report
from shipping import COMPLETION_EDGES, approval_options, completion_nodes, require_replay
from thread import deliver_handoff as artifacts, handoff_on_save, require_member_answer
from score import REVIEW_GUIDANCE, evaluate, needs_heal, report, report_context, review
from sop import Branch, Completed, Option, Parameter, State, Workflow

DEVELOPER_REPLY_GUIDANCE = (
    'Edit only the prepared variant folder. Never import from REV. '
    'Leave infrastructure and gitlink recovery to MAIN. Commit on the prepared branch. No Markdown writes. '
    'Update any linked image in place. Before each reply, if possible, you must use `route-pipeline-method-d2` '
    'to draw this variant against the baseline pipeline in a new notebook document under work/Project/Solutions/<content>/. '
    'If possible, maintain the D2 solutions tree without that skill at work/Project/Solutions/<direction>, '
    'where direction is the module in rev-exp(<direction>). Link the new node to the document and draw an arrow '
    'from the parent this variant derives from. '
    'Answer candidate_ready with --summary and --changes, including on rework. '
    'MAIN receives --summary verbatim. Use one short paragraph on the method and public checks, '
    'omitting pipeline source, paths and links. '
    f'{CHANGES_GUIDANCE} '
    'Do not run the Reviewer SoP or hidden evaluation.')


def observed(context):
    issue = context.get('issue') or locked_issue(context)
    state, args = context['state'], context['args']
    if not state and (issue['status'] in ('done', 'cancelled') or EVALUATION_KEY in issue['metadata']):
        raise Completed('Experiment already closed. End this turn silently.', target=Workflow.FINISHED)
    binding = feature_config(issue)
    if binding['type'] != 'exp' or issue['assignee_id'] != binding['reviewer_id']:
        raise ValueError('Use the assigned Reviewer experiment issue.')
    if binding['developer_id'] == binding['reviewer_id']:
        raise ValueError('Choose a Developer distinct from the Reviewer.')
    if state.get('status') == 'integration':
        main = cli('issue', 'get', binding['main_issue_id'])
        if (context['native_issue_id'] != main['id'] or
                context['agent_id'] != main['assignee_id'] or main['assignee_id'] != binding['delegator_id']):
            raise ValueError('Only the assigned MAIN agent on MAIN can integrate this experiment.')
        check_main(context, main)
    elif context['agent_id'] != binding['reviewer_id']:
        raise ValueError('Only the assigned Reviewer runs this experiment SoP. Developer answers its questionnaire.')
    context.update(issue=issue, binding=binding)
    trigger = context['native_comment_id'] if context['native_issue_id'] == context['issue_id'] else None
    if args.thread or trigger:
        state.setdefault('review_thread', args.thread or trigger)
    args.thread = trigger or state.get('review_thread')
    if not args.thread and args.event in ('prepare', 'setup_fault'):
        raise ValueError('Start the Reviewer SoP with --thread from the experiment issue description.')


def reviewer(context):
    return {'id': context['binding']['reviewer_id'], 'name': 'Reviewer'}


def label_exp(issue_id):
    labels = cli('label', 'list')
    labels = labels.get('labels', []) if isinstance(labels, dict) else labels
    label = next((row for row in labels if row['name'] == 'exp'), None)
    label = label or cli('label', 'create', '--name', 'exp', '--color', '#8b5cf6')
    cli('issue', 'label', 'add', issue_id, label['id'])


def setup_fault(args, context):
    binding = context['binding']
    thread = f"./{context['issue_id']}#comment-{context['state']['review_thread']}"
    return handoff_on_save(context, binding['delegator_id'],
                           f"EXP setup for {binding['name']} is blocked. {args.reason}\n"
                           "Handle any gitlink recovery in the project and prepare the dependencies and local benchmark.",
                           issue_id=binding['main_issue_id'], parent=binding['dispatch_thread'],
                           resume=f"Once ready, notify Reviewer in the [experiment thread]({thread}) to retry `prepare`.")


def prepare(args, context):
    """```dot
    digraph prepare { child -> worktree -> variant_folder -> questionnaire; }
    ```"""
    state, binding, repo = context['state'], context['binding'], repo_root()
    check_repo(repo, binding)
    if not (child_id := state.get('developer_issue_id')):
        child = cli('issue', 'create', '--title', 'dev-' + binding['title'], '--description-stdin',
                    '--parent', context['issue_id'], '--project', context['issue']['project_id'],
                    '--assignee-id', binding['developer_id'], '--status', 'backlog', input=binding['request'])
        state['developer_issue_id'] = child_id = child['id']
        context['save_state']()
    if not state.get('developer_thread'):
        state['developer_thread'] = comment(child_id, '/note Development questionnaire thread.')['id']
        context['save_state']()
    label_exp(child_id)
    link_config(child_id, config_ref(context['issue'], DELEGATION_KEY), DELEGATION_KEY)
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    worktree = common / 'featsship' / child_id
    base = context['issue']['metadata']['git_base_commit']
    if not worktree.exists():
        git(repo, 'worktree', 'add', '-b', binding['branch'], str(worktree), base)
    if git(worktree, 'branch', '--show-current') != binding['branch']:
        raise ValueError('The candidate worktree belongs to another branch.')
    bind_direction(worktree, binding)
    folder, baseline = worktree / binding['scope'], worktree / (settings := binding['experiment'])['args'][0]
    if folder != baseline and (not state.get('worktree') or not folder.is_dir()):
        if folder.is_dir():
            shutil.rmtree(folder)
        shutil.copytree(baseline, folder, symlinks=True,
                        ignore=lambda _, names: [n for n in names if n.lower().endswith(('.md', '.markdown'))])
    state.update(worktree=str(worktree), base=base)
    context['save_state']()
    index_worktree(worktree)
    notes = ['Prefer a module dictionary naming responsibilities, inputs and outputs. '
             'Connect the modules in a local pipeline using the project’s format.']
    if settings.get('pipeline') or settings.get('require_pipeline'):
        notes.append('Commit the pipeline required by the project.')
    if settings.get('visual_attachment') or settings.get('require_visual'):
        notes.append('Link the required visual image to this issue.')
    description = (binding['request'] + '\n\n' + ' '.join(notes) +
                   f'\n\nWorkspace: `{worktree}` · Scope: {binding["scope"]}\n\n'
                   f'Commit with `git commit -m {shlex.quote(binding["title"])}`. '
                   f'For each submission, inspect `git diff --numstat {base} HEAD`. '
                   'No integration or push-to-main.\n\n' + public_checks(binding, worktree))
    cli('issue', 'update', child_id, '--description-stdin', '--no-start', input=description)
    cli('issue', 'update', child_id, '--status', 'in_progress', '--no-start')
    return {'this_round_reply_guidance': 'End this turn silently.'}


def developer(context):
    state, binding = context['state'], context['binding']
    task = 'Revise' if state.get('previous_commit') else 'Develop'
    corrections = f"\n\nCorrections requested: {state['finding']}" if state.get('finding') else ''
    return {'id': binding['developer_id'], 'issue_id': state['developer_issue_id'], 'thread': state['developer_thread'],
            'content': f"{mention(binding['developer_id'])} {task} variant {binding['name']} in " +
                       str(Path(state['worktree']) / binding['scope']) + '.' + corrections + '\n\n' +
                       public_checks(binding, Path(state['worktree'])) + ' ' + DEVELOPER_REPLY_GUIDANCE}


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


def current_question(context):
    question = context['state'].get('questionnaire', {}).get('que_comment_id')
    if not question or not context['native_comment_id'] or context['native_issue_id'] != context['issue_id']:
        raise ValueError('Answer the native questionnaire on the Reviewer issue.')
    return question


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
    question = current_question(context)
    repo = Path(state['worktree'])
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    if (repo != common / 'featsship' / state['developer_issue_id']
            or git(repo, 'branch', '--show-current') != binding['branch']):
        raise ValueError('Submit from the prepared Developer worktree and branch.')
    clean(repo)
    commit = git(repo, 'rev-parse', '--verify', 'HEAD^{commit}')
    if (args.commit and args.commit != commit) or state.get('commit', commit) != commit:
        raise ValueError('Submit the full current candidate commit.')
    git(repo, 'merge-base', '--is-ancestor', state['base'], commit)
    if not check_feature_diff(repo, binding, state['base'], commit):
        raise ValueError('Commit actual changes in the prepared variant folder before answering.')
    if state.get('previous_commit') and not check_feature_diff(repo, binding, state['previous_commit'], commit):
        raise ValueError('Revise the prepared variant before resubmitting it.')
    check_subject(repo, binding, commit)
    diff = diff_table(repo, state['base'], commit, parse_changes(args.changes))
    child = cli('issue', 'get', state['developer_issue_id'])
    validate_pipeline(repo, commit, child, settings := binding['experiment'])
    visual = visual_reference(child, settings, args)
    try:
        run_pair(repo, state['base'], settings, binding['scope'], commit=commit, mode='dev')
    except ValueError as error:
        raise context['error']('benchmark_dev', str(error), public_checks(binding, repo)) from None
    state.update(commit=commit, route=paragraph(args.summary), visual=visual,
                 variant=binding['name'], submission=f"{review_issue_url(context)}#comment-{question}")
    comment(context['issue_id'], f"{state['route']}\n\nCandidate `{commit}`\n\n{diff}", context['native_comment_id'])
    state.pop('finding', None)
    return handoff_on_save(context, binding['reviewer_id'], 'Candidate ready: ' + state['variant'] + '.',
                           parent=state['review_thread'])


def measure(args, context):
    """```dot
    digraph measure { pinned_commit -> driver -> measurement;
        measurement -> report [label="pass or fifth and later miss"];
        measurement -> review [label="unscored halt or misses 1-4"]; }
    ```"""
    state = context['state']
    if state.get('passed') is None:
        state['passed'] = evaluate(context)
        if state['passed'] is None:
            return {'phase': 'review'}
        state['failure_count'] = 0 if state['passed'] else state.get('failure_count', 0) + 1
        context['save_state']()
    if not state['passed'] and not needs_heal(state):
        return {'phase': 'review'}
    evidence = {key: state[key] for key in ('variant', 'base', 'commit', 'route', 'submission', 'visual',
                                           'passed', 'failure_count')}
    settings = context['binding'].get('experiment', {})
    baseline = context['issue']['metadata'].get('baseline_score', settings.get('baseline_score'))
    if baseline is not None:
        state['baseline_score'] = evidence['baseline_score'] = baseline
    link_config(context['issue_id'], evidence, EVALUATION_KEY)
    return {'phase': 'report'}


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


def human(context):
    binding, state = context['binding'], context['state']
    owner = {'issue_id': binding['main_issue_id'], 'thread': binding['dispatch_thread'], 'id': None,
             'attachment_id': state['report_id']}
    if context['phase'] == 'manual_heal':
        return dict(owner, content=f"/note {state['variant']} missed the target. See the attached failure report.")
    reviewer = context['issue'].get('identifier') or context['issue_id']
    content = (f"/note Review {state['variant']}\n\n[Developer’s route]({state['submission']}): {state['route']} "
               f"[candidate {state['commit'][:12]}](./{reviewer})")
    if state['visual']:
        content += ' · [visual](' + state['visual']['url'] + ')'
    return dict(owner, content=content)


def decide(args, context):
    """```dot
    digraph decide { failed_review -> rework; member -> approve -> reserve -> MAIN; member -> rework -> Developer;
        member -> cancel -> release; }
    ```"""
    state = context['state']
    if context['phase'] == 'review':
        if args.event != 'rework' or state.get('passed', True) or needs_heal(state):
            raise ValueError('Run measure before requesting corrections.')
    else:
        require_member_answer(context, state)
    if args.event == 'approve':
        reserve(context)
        return request_integration(context)
    if args.event == 'rework':
        pair_status(context, 'in_progress')
        state['previous_commit'] = state.pop('commit')
        state['finding'] = args.finding
        for key in ('passed', 'baseline_score', 'report_id', 'report_digest', 'submission', 'route', 'visual'):
            state.pop(key, None)
        return {'this_round_reply_guidance': 'End this turn silently.'}
    return finish(args, context)


workflow = Workflow(
    State('ready', 'Prepare one Developer child from MAIN’s pinned base. Never fetch or manage submodules. Keep the REV script, data and diagnostics private. '
          'You may edit common and rev for setup. Preserve the lock-in gate. Run `prepare` this turn. '
          'If blocked, run `setup_fault --reason` now to tell MAIN in one short sentence what failed and what help you need.', initial=True, precheck=observed, owner=reviewer),
    Option('prepare', 'Address development to Developer.', prepare),
    Option('setup_fault', 'Request project setup from MAIN before development.', setup_fault,
           params=(Parameter('--reason', 'Public setup problem. Omit private inputs and logs.'),)),
    State('develop', DEVELOPER_REPLY_GUIDANCE, precheck=observed, owner=developer),
    Option('candidate_ready', 'Pass benchmark_dev on the commit and submit the public route.', submitted,
           params=(Parameter('--summary', 'One verbatim method and public checks paragraph'),
                   Parameter('--changes', CHANGES_GUIDANCE),
                   Parameter('--commit', 'Optional full HEAD assertion', required=False),
                   Parameter('--visual-attachment', 'Disambiguate linked image', required=False))),
    State('review', 'Inspect the pinned variant.', precheck=observed, owner=reviewer,
          view=review, preview=REVIEW_GUIDANCE),
    Option('measure', 'Score the pinned candidate with benchmark_rev.', measure),
    Branch('measurement', 'Report a pass or miss 5+? Return unscored runs and misses 1-4 to review.'),
    State('manual_heal', 'Review the attached failure report. Request rework or cancel?',
          precheck=observed, owner=human),
    State('report', 'Write the measured conclusion.', precheck=observed, owner=reviewer,
          view=report, preview='Reviewer: report the pass or exhausted budget.'),
    Option('submit', 'Verify and publish the Typst Daily Report for human review.', submit,
           params=(Parameter('--pdf', 'Submitted release/report.pdf'),)),
    State('manual_approve', 'Adopt this variant and cancel its module competitors after integration?', precheck=observed, owner=human),
    *approval_options('approve', decide, decide),
    State('integration', 'MAIN: integrate the approved candidate. Preserve the experiment on failure and retry integrate.',
          precheck=observed),
    Option('integrate', 'Publish and verify the approved candidate on current main.', finish),
    *completion_nodes(observed, amend, reviewer,
                      'Reviewer: amend only the delivered variant outside Developer Bubblewrap. Commit the correction. '
                      'Run push for the public check, then measure and request fresh approval.'),
    Option('push', 'Check the committed amendment with benchmark_dev before measurement.', push),
    edges=(('ready', 'setup_fault'), ('setup_fault', 'ready'), ('ready', 'prepare'), ('prepare', 'develop'),
           ('develop', 'candidate_ready'), ('candidate_ready', 'review'),
           ('review', 'measure'), ('measure', 'measurement'), ('review', 'rework'),
           ('measurement', 'report'), ('measurement', 'review'),
           ('report', 'submit'), ('submit', 'manual_approve'), ('submit', 'manual_heal'),
           ('manual_heal', 'rework'), ('manual_heal', 'cancel'),
           ('manual_approve', 'approve'), ('approve', 'integration'), ('integration', 'integrate'),
           ('integrate', 'merge_result'), ('merge_result', 'manual_approve'),
           *COMPLETION_EDGES, ('push', 'review'), ('manual_approve', 'rework'),
           ('rework', 'develop'), ('manual_approve', 'cancel'), ('cancel', Workflow.FINISHED)),
    params=(Parameter('--thread', 'Reviewer experiment thread from its issue description', required=False),),
)
