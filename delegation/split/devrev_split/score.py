"""Run MAIN's local driver and guide the Reviewer through measurement and reporting."""
from pathlib import Path

from exp_layout import run_pair

RESCUE = ('If a valid-format solution halts abnormally, rescue the review pipeline and run measure on the same '
          'commit without weakening the rules, changing data or editing the solution.')

REWORK_GUIDANCE = 'Use rework --finding with a public reason for an invalid format or a measured target miss.'
REVIEW_GUIDANCE = (
    'outer_decide already authorized scoring. Inspect the pinned solution without editing it. Run measure. '
    f'{RESCUE} {REWORK_GUIDANCE} Keep private inputs, logs and results protected. '
    'After a pass, write your self-contained HTML report to a local file for submit --report.')
REPORT_GUIDANCE = (
    'Before submit, write your self-contained HTML report to a local file and pass its path with --report. '
    'The SoP uploads it as review.html and replaces the prior report on every report round; do not upload or link it manually. '
    'Include the pinned submission permalink in the report. '
    'Write the page directly or use `multica sop run one-page-report` if available in SiYuan or the skill hub. '
    'Lead with the conclusion, show visual evidence of '
    'the measured baseline-to-candidate comparison and material tradeoff, then explain the Developer route.\n'
    'MAIN receives exactly two paragraphs: one self-contained, conclusion-first Reviewer paragraph with the '
    'strongest measured baseline-to-candidate comparison and material tradeoff; then the Developer route copied '
    'verbatim with traceable links. Do not dump raw score JSON, repeated branch/worktree identifiers or internal '
    'protocol records into the delivery prose.\n'
    'Use the protected comparison to answer the questions. In --review, submit only the Reviewer paragraph. '
    'Keep private inputs and logs out of both the page and the review. The SoP appends the linked Developer route.')


def needs_heal(state):
    return state.get('passed') is False and state['failure_count'] >= 5


def review(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], 'Submission: ' + state['submission'], state['route']]
    if state['visual']:
        details.append(state['visual']['url'])
    details.extend(context['binding']['questions'])
    if state.get('passed') is False and not needs_heal(state):
        details.append('Target missed. ' + REWORK_GUIDANCE)
    else:
        if 'passed' in state and state['passed'] is None:
            details.append('Unscored. Inspect the protected diagnostics before proceeding.')
        details.append(REVIEW_GUIDANCE)
    return {'instruction': '\n'.join(details)}


def evaluate(context):
    state, binding = context['state'], context['binding']
    try:
        code = run_pair(Path(state['worktree']), state['base'], binding['experiment'], binding['scope'],
                        commit=state['commit'], debug=False)
    except ValueError:
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.', RESCUE) from None
    return {0: True, 10: False}.get(code)


def report(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], 'Submission: ' + state['submission'], state['route']]
    if 'baseline_score' in state:
        details.append(f"Baseline {state['baseline_score']}")
    return {'instruction': '\n'.join([*details, *context['binding']['questions'], REPORT_GUIDANCE])}
