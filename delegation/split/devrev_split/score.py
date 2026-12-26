"""Run MAIN's local driver and guide the Reviewer through measurement and reporting."""
from shipping import REPORT_GUIDANCE
from pathlib import Path

from exp_layout import run_pair

RESCUE = ('If a valid-format solution halts abnormally, rescue the review pipeline and run measure on the same '
          'commit without weakening the rules, changing data or editing the solution.')

REWORK_GUIDANCE = 'Use rework --finding with a public reason for an invalid format or a measured target miss.'
REVIEW_GUIDANCE = (
    'outer_decide already authorized scoring. Inspect the pinned solution without editing it. Run measure. '
    f'{RESCUE} {REWORK_GUIDANCE} Keep private inputs, logs and results protected. '
    'Submit only after a pass. ' + REPORT_GUIDANCE)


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
