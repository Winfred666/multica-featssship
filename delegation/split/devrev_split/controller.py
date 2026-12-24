"""Reviewer measures a candidate. Only MAIN can publish a human-approved result."""
import shlex
import shutil
from pathlib import Path

from featssship import (DELEGATION_KEY, bind_direction, check_feature_diff, check_main, check_repo, check_subject,
                       clean, cli, comment, config_ref, feature_config, git, index_worktree, link_config, mention, repo_root)
from adoption import EVALUATION_KEY, finish, locked_issue, reserve
from exp_layout import public_checks
from shipping import approval_options, require_replay
from thread import deliver_handoff as artifacts, handoff_on_save, require_member_answer
from score import evaluate
from sop import Completed, Option, Parameter, State, Workflow

DEVELOPER_REPLY_GUIDANCE = (
    'Edit only the prepared variant folder. Never import from REV. '
    'Leave infrastructure and gitlink recovery to MAIN. Commit on the prepared branch. No Markdown writes. '
    'Update any linked image in place. Answer candidate_ready with --summary only. MAIN receives your short '
    'paragraph on the method and public checks verbatim. Omit pipeline source, paths and links. '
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
    folder, template = worktree / binding['scope'], worktree / (settings := binding['experiment'])['solution_template']
    if folder != template and (not state.get('worktree') or not folder.is_dir()):
        if folder.is_dir():
            shutil.rmtree(folder)
        shutil.copytree(template, folder, symlinks=True,
                        ignore=lambda _, names: [n for n in names if n.lower().endswith(('.md', '.markdown'))])
    state.update(worktree=str(worktree), base=base)
    context['save_state']()
    index_worktree(worktree)
    requirements = [public_checks(binding)]
    if settings.get('pipeline') or settings.get('require_pipeline'):
        requirements.append('Commit the pipeline required by the project.')
    if settings.get('visual_attachment') or settings.get('require_visual'):
        requirements.append('Link the required visual image to this issue.')
    description = (binding['request'] + '\n\nScope: ' + binding['scope'] + '\n\nVariant: ' + binding['name'] +
                   f'\n\nWork in {folder} on the prepared branch. Commit with `git commit -m {shlex.quote(binding["title"])}`. '
                   'No integration or push-to-main.\n\n' + '\n'.join([*requirements, DEVELOPER_REPLY_GUIDANCE]))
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
                       public_checks(binding) + ' ' + DEVELOPER_REPLY_GUIDANCE}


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
        raise ValueError('Set experiment.pipeline to a file committed in the candidate.')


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
    child = cli('issue', 'get', state['developer_issue_id'])
    settings = binding.get('experiment', {})
    validate_pipeline(repo, commit, child, settings)
    visual = visual_reference(child, settings, args)
    issue = context['issue'].get('identifier') or context['issue_id']
    state.update(commit=commit, route=paragraph(args.summary), visual=visual,
                 variant=binding['name'], submission=f'./{issue}#comment-{question}')
    state.pop('finding', None)
    return handoff_on_save(context, binding['reviewer_id'], 'Candidate ready: ' + state['variant'] + '.',
                           parent=state['review_thread'])


def review(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], state['route']]
    if state['visual']:
        details.append(state['visual']['url'])
    details.extend(context['binding']['questions'])
    if state.get('passed') is False:
        details.append('Measurement failed. Check protected logs for a benchmark fault. For a failed candidate, run rework --finding with a public reason this turn. '
                       'Respect the five-submission limit. Report any block from rework and stop.\nFor setup faults, try one repair and retry measure once on the same commit '
                       'without changing rules, data or solution. If repair is impossible or the retry fails, stop with the exact setup error. Keep inputs and logs private.')
    else:
        details.append('Human confirmation at outer_decide authorizes private scoring. In every review, run measure (score.py) on the pinned candidate without editing it. '
                       'Do not ask for scoring approval again or stop at an unmeasured comment. On pass (exit 0 only), continue through report and submit --review this turn.\n'
                       'On candidate failure, run rework --finding now. Allow one setup repair and retry on this commit. Never loop, wait silently, invent scores or share private inputs or logs.')
    return {'instruction': '\n'.join(details)}


def measure(args, context):
    """```dot
    digraph measure { pinned_solution_dir -> local_driver -> save_pass; local_driver -> diagnose_failure; }
    ```"""
    state = context['state']
    if not state.get('passed'):
        state['passed'] = evaluate(context)
        if not state['passed']:
            return {'phase': 'review'}
        context['save_state']()
    evidence = {key: state[key] for key in ('variant', 'base', 'commit', 'route', 'submission', 'visual', 'passed')}
    settings = context['binding'].get('experiment', {})
    baseline = context['issue']['metadata'].get('baseline_score', settings.get('baseline_score'))
    if baseline is not None:
        state['baseline_score'] = evidence['baseline_score'] = baseline
    link_config(context['issue_id'], evidence, EVALUATION_KEY)
    return {'phase': 'report'}


def report(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], state['route']]
    if 'baseline_score' in state:
        details.append(f"Baseline {state['baseline_score']}")
    return {'instruction': '\n'.join([*details,
            *context['binding']['questions'], 'Use protected results to answer in one self-contained, conclusion-first paragraph. Give the strongest measured comparison and material tradeoff. '
            'Disclose gaps. Omit private inputs, logs, raw output and the Developer route. Run submit --review now to send MAIN the scored comparison artifact and manual_approve questionnaire.'])}


def delivery(conclusion, context):
    state = context['state']
    evidence = config_ref(context['issue'], EVALUATION_KEY)
    if not evidence or not evidence.get('passed') or any(evidence[key] != state[key] for key in ('commit', 'variant')):
        raise ValueError('Measure this candidate before reporting.')
    paragraph(conclusion)
    reviewer = context['issue'].get('identifier') or context['issue_id']
    links = [f"[candidate {evidence['commit'][:12]}](./{reviewer})"]
    if evidence['visual']:
        links.append('[visual](' + evidence['visual']['url'] + ')')
    return (f"/note {conclusion}\n\n[Developer’s route]({evidence['submission']}): {evidence['route']} "
            + ' · '.join(links))


def submit(args, context):
    """```dot
    digraph submit { saved_evidence -> two_paragraph_note -> human_decision; }
    ```"""
    require_replay(context)
    state, binding = context['state'], context['binding']
    if not state.get('delivered'):
        note = delivery(args.review, context)
        main, thread = binding['main_issue_id'], binding['dispatch_thread']
        if state.get('publishing'):
            replies = cli('issue', 'comment', 'list', main, '--thread', thread, '--full')
            state['delivered'] = next((row['id'] for row in replies if f"[Developer’s route]({state['submission']})" in row['content']
                                       and row.get('parent_id') == thread), None)
        else:
            state['publishing'] = True
            context['save_state']()
        if not state.get('delivered'):
            state['delivered'] = comment(main, note, thread)['id']
        context['save_state']()
    pair_status(context, 'in_review')
    return {'this_round_reply_guidance': 'End this turn silently.'}


def pair_status(context, status):
    for issue_id in (context['state']['developer_issue_id'], context['issue_id']):
        cli('issue', 'update', issue_id, '--status', status, '--no-start')


def human(context):
    binding, state = context['binding'], context['state']
    report = f"./{binding['main_issue_id']}#comment-{state['delivered']}"
    return {'issue_id': binding['main_issue_id'], 'thread': binding['dispatch_thread'],
            'id': None, 'content': f"/note [Review {state['variant']}]({report})."}


def decide(args, context):
    """```dot
    digraph decide { failed_review -> rework; member -> approve -> reserve -> MAIN; member -> rework -> Developer;
        member -> cancel -> release; }
    ```"""
    state, binding = context['state'], context['binding']
    if context['phase'] == 'review':
        if args.event != 'rework' or state.get('passed') is not False:
            raise ValueError('Only return a failed submission for rework after measurement.')
    else:
        require_member_answer(context, state)
    if args.event == 'approve':
        reserve(context)
        return handoff_on_save(context, binding['delegator_id'],
                               f"Publish approved variant {state['variant']} at `{state['commit']}` on this issue pair.",
                               issue_id=binding['main_issue_id'], parent=binding['dispatch_thread'])
    if args.event == 'rework':
        pair_status(context, 'in_progress')
        state['previous_commit'] = state.pop('commit')
        state['finding'] = args.finding
        for key in ('passed', 'baseline_score', 'delivered', 'publishing', 'submission', 'route', 'visual'):
            state.pop(key, None)
        return {'this_round_reply_guidance': 'End this turn silently.'}
    return finish(args, context)


workflow = Workflow(
    State('ready', 'Prepare one Developer child from MAIN’s pinned base. Never fetch or manage submodules. Keep the benchmark script, data and diagnostics private. '
          'You may edit common and rev for setup. Preserve the lock-in gate. Run `prepare` this turn. '
          'If blocked, run `setup_fault --reason` now to tell MAIN in one short sentence what failed and what help you need.', initial=True, precheck=observed, owner=reviewer),
    Option('prepare', 'Address development to Developer.', prepare),
    Option('setup_fault', 'Request project setup from MAIN before development.', setup_fault,
           params=(Parameter('--reason', 'Public setup problem. Omit private inputs and logs.'),)),
    State('develop', DEVELOPER_REPLY_GUIDANCE, precheck=observed, owner=developer),
    Option('candidate_ready', 'Submit the committed candidate and public route.', submitted,
           params=(Parameter('--summary', 'One verbatim method and public checks paragraph'),
                   Parameter('--commit', 'Optional full HEAD assertion', required=False),
                   Parameter('--visual-attachment', 'Disambiguate linked image', required=False))),
    State('review', 'Inspect the pinned variant.', precheck=observed, owner=reviewer,
          view=review, preview='Inspect {variant}, its route and questions before measurement.'),
    Option('measure', 'Run the Reviewer command on the pinned candidate.', measure),
    State('report', 'Write the measured conclusion.', precheck=observed, owner=reviewer,
          view=report, preview='Explain the measured comparison and tradeoff.'),
    Option('submit', 'Send the conclusion and original route to MAIN.', submit,
           params=(Parameter('--review', 'One conclusion-first measured comparison and tradeoff paragraph'),)),
    State('manual_approve', 'Adopt this variant and cancel its module competitors after integration?', precheck=observed, owner=human),
    *approval_options('approve', decide, decide),
    State('integration', 'MAIN: integrate the approved candidate. Preserve the experiment on failure and retry integrate.',
          precheck=observed),
    Option('integrate', 'Publish and verify the approved candidate on current main.', finish),
    edges=(('ready', 'setup_fault'), ('setup_fault', 'ready'), ('ready', 'prepare'), ('prepare', 'develop'),
           ('develop', 'candidate_ready'), ('candidate_ready', 'review'),
           ('review', 'measure'), ('measure', 'review'), ('review', 'rework'), ('measure', 'report'),
           ('report', 'submit'), ('submit', 'manual_approve'),
           ('manual_approve', 'approve'), ('approve', 'integration'), ('integration', 'integrate'),
           ('integrate', Workflow.FINISHED), ('integrate', 'manual_approve'), ('manual_approve', 'rework'),
           ('rework', 'develop'), ('manual_approve', 'cancel'), ('cancel', Workflow.FINISHED)),
    params=(Parameter('--thread', 'Reviewer experiment thread from its issue description', required=False),),
)
