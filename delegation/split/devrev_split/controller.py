"""Reviewer owns one experiment; Developer answers an addressed questionnaire."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

from featssship import (DELEGATION_KEY, check_repo, clean, cli, comment, config_ref,
                       feature_config, git, index_worktree, link_config, mention, repo_root, run)
from thread import deliver_handoff as artifacts, handoff_on_save
from score import evaluate, numeric_score
from sop import Completed, Option, Parameter, State, Workflow

SUBMITTED_KEY = 'featssship.experiment_submitted'
EVALUATION_KEY = 'featssship.experiment_evaluation'
DEVELOPER_REPLY_GUIDANCE = (
    'Commit the candidate on the prepared branch. Follow project requirements for a committed pipeline '
    'and linked visual; update any image in place. Answer candidate_ready with --summary only: one short '
    'route paragraph describing the method and relevant public test evidence. It goes to MAIN verbatim. '
    'Do not run the Reviewer SoP or hidden evaluation.')


def observed(context):
    issue = cli('issue', 'get', context['issue_id'])
    binding = feature_config(issue)
    if issue['assignee_id'] != binding['reviewer_id'] or context['agent_id'] != binding['reviewer_id']:
        raise ValueError('Only the assigned Reviewer runs this experiment SoP. Developer answers its questionnaire.')
    context.update(issue=issue, binding=binding)
    # An active delivery may still need the last status update after the receipt was saved.
    finished = issue['metadata'].get(SUBMITTED_KEY) and not context['state'].get('delivered')
    if finished or issue['status'] in ('in_review', 'done', 'cancelled'):
        raise Completed('Experiment already submitted or closed. End this turn silently.', target=Workflow.FINISHED)
    if context['args'].thread:
        context['state'].setdefault('review_thread', context['args'].thread)
    elif context['native_issue_id'] == context['issue_id'] and context['native_comment_id']:
        context['state'].setdefault('review_thread', context['native_comment_id'])


def reviewer(context):
    return {'id': context['binding']['reviewer_id'], 'name': 'Reviewer'}


def label_exp(issue_id):
    labels = cli('label', 'list')
    labels = labels.get('labels', []) if isinstance(labels, dict) else labels
    label = next((row for row in labels if row['name'] == 'exp'), None)
    label = label or cli('label', 'create', '--name', 'exp', '--color', '#8b5cf6')
    cli('issue', 'label', 'add', issue_id, label['id'])


def prepare(args, context):
    """```dot
    digraph prepare { child [label="Create/resume Developer exp child"];
        tree [label="Prepare candidate-only branch/worktree"]; child -> tree -> questionnaire; }
    ```"""
    state, binding = context['state'], context['binding']
    if not state.get('review_thread'):
        raise ValueError('Start the Reviewer SoP with --thread from the experiment issue description.')
    context['args'].thread = state['review_thread']
    repo = repo_root()
    check_repo(repo, binding)
    if not state.get('developer_issue_id'):
        child = cli('issue', 'create', '--title', 'Develop: ' + context['issue']['title'],
                    '--description-stdin', '--parent', context['issue_id'],
                    '--project', context['issue']['project_id'], '--assignee-id', binding['developer_id'],
                    '--status', 'backlog', input=binding['request'])
        state['developer_issue_id'] = child['id']
        context['save_state']()
    child_id = state['developer_issue_id']
    if not state.get('developer_thread'):
        state['developer_thread'] = comment(child_id, '/note Development questionnaire thread.')['id']
        context['save_state']()
    label_exp(child_id)
    link_config(child_id, config_ref(context['issue'], DELEGATION_KEY), DELEGATION_KEY)
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    worktree = common / 'featsship' / child_id
    if not worktree.exists():
        git(repo, 'fetch', 'origin', binding['parent_branch'])
        git(repo, 'worktree', 'add', '-b', binding['branch'], str(worktree), 'FETCH_HEAD')
    if git(worktree, 'branch', '--show-current') != binding['branch']:
        raise ValueError('The candidate worktree belongs to another branch.')
    index_worktree(worktree)
    state['worktree'] = str(worktree)
    state.setdefault('base', git(worktree, 'rev-parse', 'HEAD'))
    settings = binding.get('experiment', {})
    requirements = []
    if settings.get('pipeline') or settings.get('require_pipeline'):
        requirements.append('Commit the pipeline: ' + (settings.get('pipeline') or 'identify its path in issue metadata.'))
    if settings.get('visual_attachment') or settings.get('require_visual'):
        requirements.append('Link the required visual image to this issue.')
    description = (binding['request'] + '\n\nScope: ' + binding['scope'] + '\n\nVariant: ' + binding['name'] +
                   '\n\nDevelop the candidate/idea in ' + str(worktree) +
                   '. Keep the prepared branch; commit the finished candidate. '
                   'No integration or push-to-main.\n\n' + '\n'.join([*requirements, DEVELOPER_REPLY_GUIDANCE]))
    cli('issue', 'update', child_id, '--description-stdin', '--no-start', input=description)
    cli('issue', 'update', child_id, '--status', 'in_progress', '--no-start')
    return {'this_round_reply_guidance':
            'End this turn silently. The native questionnaire forwards this Developer reply guidance:\n' +
            DEVELOPER_REPLY_GUIDANCE}


def developer(context):
    state, binding = context['state'], context['binding']
    return {'id': binding['developer_id'], 'issue_id': state['developer_issue_id'], 'thread': state['developer_thread'],
            'content': mention(binding['developer_id']) + ' Develop variant ' + binding['name'] + ' in ' +
                       state['worktree'] + '.\n\n' + DEVELOPER_REPLY_GUIDANCE}


def paragraph(text):
    if (not text.strip() or '\n' in text or '\r' in text or '```' in text
            or text.lstrip().startswith(('{', '!sop-', '/note'))):
        raise ValueError('Supply one short prose paragraph.')
    return text


def references(repo, commit, child, settings, args):
    metadata = child.get('metadata', {})
    pipeline = args.pipeline or metadata.get('pipeline') or settings.get('pipeline')
    if not pipeline:
        paths = git(repo, 'ls-tree', '-r', '--name-only', commit).splitlines()
        matches = [path for path in paths if Path(path).stem.lower() == 'pipeline']
        if len(matches) == 1:
            pipeline = matches[0]
    if pipeline:
        if git(repo, 'cat-file', '-t', commit + ':' + pipeline) != 'blob':
            raise ValueError('Pipeline must name a committed file.')
    elif settings.get('require_pipeline'):
        raise ValueError('Identify the required committed pipeline in Developer metadata.')

    linked = config_ref(child, 'independent_artifacts') or []
    attached = {row['id'] for row in child.get('attachments', [])}
    selected = args.visual_attachment or metadata.get('visual_attachment') or settings.get('visual_attachment')
    for key in ([selected] if selected else [*reversed(linked), *sorted(attached)]):
        image = json.loads(run('multica', 'attachment', 'get', key))
        if image.get('issue_id') != child['id'] and key not in linked and key not in attached:
            raise ValueError('Link the visual to the Developer issue.')
        if image.get('content_type', '').startswith('image/'):
            return pipeline, {'id': key, 'url': image['markdown_url']}
    if selected or settings.get('require_visual'):
        raise ValueError('Link the required image to the Developer issue.')
    return pipeline, None


def submitted(args, context):
    state, binding = context['state'], context['binding']
    # The CLI folds the Developer answer into the Reviewer question and removes the command.
    question = state.get('questionnaire', {}).get('que_comment_id')
    if not question or not context['native_comment_id'] or context['native_issue_id'] != context['issue_id']:
        raise ValueError('Answer the native questionnaire on the Reviewer issue.')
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
    if not git(repo, 'diff', '--name-only', state['base'], commit, '--'):
        raise ValueError('Complete and commit a candidate with actual changes before answering.')
    child = cli('issue', 'get', state['developer_issue_id'])
    settings = binding.get('experiment', {})
    pipeline, visual = references(repo, commit, child, settings, args)
    issue = context['issue'].get('identifier') or context['issue_id']
    state.update(commit=commit, route=paragraph(args.summary), pipeline=pipeline, visual=visual,
                 variant=binding['name'], submission=f'./{issue}#comment-{question}')
    return handoff_on_save(context, binding['reviewer_id'], 'Candidate ready: ' + state['variant'] + '.',
                           parent=state['review_thread'])


def review(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], state['route']]
    if path := state['pipeline']:
        details.extend([path, git(Path(state['worktree']), 'show', state['commit'] + ':' + path)])
    if state['visual']:
        details.append(state['visual']['url'])
    return {'instruction': '\n'.join([*details, *context['binding']['questions'],
            'Inspect the pinned candidate without editing. Run measure before writing your conclusion.'])}


def snapshot_pipeline(state):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / (state['commit'] + '-' + Path(state['pipeline']).name)
        with path.open('wb') as output:
            subprocess.run(['git', '-C', state['worktree'], 'cat-file', 'blob', state['commit'] + ':' + state['pipeline']],
                           stdout=output, check=True)
        return json.loads(run('multica', 'attachment', 'upload', str(path), '--independent'))['markdown_url']


def measure(args, context):
    """```dot
    digraph measure { policy -> evaluate_once -> save_evidence; }
    ```"""
    state = context['state']
    settings = context['binding'].get('experiment', {})
    baseline = context['issue']['metadata'].get('baseline_score', settings.get('baseline_score'))
    if baseline is None:
        raise ValueError('Supply a measured baseline_score on the Reviewer issue before reporting.')
    state['baseline_score'] = numeric_score(json.dumps({'score': baseline}))
    if 'score' not in state:
        evaluate(context)
    if state['pipeline'] and not state.get('pipeline_url'):
        state['pipeline_url'] = snapshot_pipeline(state)
        context['save_state']()
    evidence = {key: state[key] for key in ('variant', 'base', 'commit', 'route', 'submission', 'pipeline',
                                            'pipeline_url', 'visual', 'score', 'baseline_score') if key in state}
    link_config(context['issue_id'], evidence, EVALUATION_KEY)
    return {}


def comparison(state):
    return f"Baseline {state['baseline_score']} → candidate {state['score']}"


def report(context):
    state = context['state']
    return {'instruction': '\n'.join([state['variant'] + ' @ ' + state['commit'], comparison(state), state['route'],
            *context['binding']['questions'], 'Answer the questions in one self-contained, conclusion-first paragraph. '
            'Name the variant, strongest measured baseline-to-candidate comparison and material tradeoff. '
            'Use the measured values; disclose missing evidence rather than inventing it. Do not repeat the route.'])}


def delivery(conclusion, context):
    state = context['state']
    evidence = config_ref(context['issue'], EVALUATION_KEY)
    if not evidence or any(evidence[key] != state[key] for key in ('commit', 'variant', 'score')):
        raise ValueError('Measure this candidate before reporting.')
    if 'baseline_score' not in evidence:
        raise ValueError('A measured baseline_score is required before reporting.')
    paragraph(conclusion)
    numbers = [float(value) for value in re.findall(r'(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', conclusion)]
    if any(evidence[key] not in numbers for key in ('score', 'baseline_score')):
        raise ValueError('Include the measured comparison: ' + comparison(evidence))
    reviewer = context['issue'].get('identifier') or context['issue_id']
    links = [f"[candidate {evidence['commit'][:12]}](./{reviewer})"]
    if evidence['pipeline']:
        links.append('[pipeline](' + evidence['pipeline_url'] + ')')
    if evidence['visual']:
        links.append('[visual](' + evidence['visual']['url'] + ')')
    return (f"/note {conclusion}\n\n[Developer’s route]({evidence['submission']}): {evidence['route']} "
            + ' · '.join(links))


def submit(args, context):
    """```dot
    digraph submit { saved_evidence -> two_paragraph_note -> finished; }
    ```"""
    state, binding = context['state'], context['binding']
    if not state.get('delivered'):
        note = delivery(args.review, context)
        main, thread = binding['main_issue_id'], binding['dispatch_thread']
        if state.get('publishing'):
            # A lost response may have left the note on MAIN without a saved comment ID.
            replies = cli('issue', 'comment', 'list', main, '--thread', thread, '--full')
            state['delivered'] = next((row['id'] for row in replies if f"[Developer’s route]({state['submission']})" in row['content']
                                       and row.get('parent_id') == thread), None)
        else:
            state['publishing'] = True
            context['save_state']()
        if not state.get('delivered'):
            state['delivered'] = comment(main, note, thread)['id']
        context['save_state']()
    cli('issue', 'update', state['developer_issue_id'], '--status', 'in_review', '--no-start')
    cli('issue', 'metadata', 'set', context['issue_id'], '--key', SUBMITTED_KEY, '--value', 'true', '--type', 'string')
    cli('issue', 'update', context['issue_id'], '--status', 'in_review', '--no-start')
    return {'this_round_reply_guidance': 'End this turn silently.'}


workflow = Workflow(
    State('ready', 'Prepare one Developer experiment child.', initial=True, precheck=observed, owner=reviewer),
    Option('prepare', 'Address development to Developer.', prepare),
    State('develop', DEVELOPER_REPLY_GUIDANCE, precheck=observed, owner=developer),
    Option('candidate_ready', 'Submit the committed candidate and public route.', submitted,
           params=(Parameter('--summary', 'One verbatim method and public checks paragraph'),
                   Parameter('--commit', 'Optional full HEAD assertion', required=False),
                   Parameter('--pipeline', 'Disambiguate committed pipeline', required=False),
                   Parameter('--visual-attachment', 'Disambiguate linked image', required=False))),
    State('review', 'Inspect the pinned variant.', precheck=observed, owner=reviewer,
          view=review, preview='Inspect {variant}, references and questions before measurement.'),
    Option('measure', 'Evaluate the pinned candidate once.', measure),
    State('report', 'Write the measured conclusion.', precheck=observed, owner=reviewer,
          view=report, preview='Compare {baseline_score} to {score} and explain the tradeoff.'),
    Option('submit', 'Send the conclusion and original route to MAIN.', submit,
           params=(Parameter('--review', 'One conclusion-first measured comparison and tradeoff paragraph'),)),
    State('finished', 'Report sent to MAIN. End this turn silently.', final=True),
    edges=(('ready', 'prepare'), ('prepare', 'develop'), ('develop', 'candidate_ready'), ('candidate_ready', 'review'),
           ('review', 'measure'), ('measure', 'report'), ('report', 'submit'), ('submit', 'finished')),
    params=(Parameter('--thread', 'Reviewer experiment thread from its issue description', required=False),),
)
