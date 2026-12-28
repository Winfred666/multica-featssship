"""Run MAIN's local driver and guide the Reviewer through measurement and reporting."""
from pathlib import Path

from exp_layout import run_pair
from review_flow import report_instructions

RESCUE = ('If a valid-format solution halts abnormally, rescue the review pipeline and run measure on the same '
          'commit without weakening the rules, changing data or editing the solution.')

LOG_RESULT = ('If you received a measured score and can share it, log only that score and, if possible, the OpenList '
              'URI for the result folder on the variant node in work/Project/Solutions/<module>. Keep private results local.')
REWORK_GUIDANCE = 'Use rework --finding with a public reason for an invalid format or a measured target miss.'
REVIEW_GUIDANCE = (
    'outer_decide already authorized scoring. Inspect the pinned solution without editing it. Run measure. '
    f'{RESCUE} {REWORK_GUIDANCE} Keep private inputs, logs and results protected.')


def needs_heal(state):
    return state.get('passed') is False and state.get('failure_count', 0) >= 5


def submission(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], 'Submission: ' + state['submission'], state['route']]
    if state['visual']:
        details.append('Visual evidence: ' + state['visual']['url'])
    if 'baseline_score' in state:
        details.append(f"Baseline {state['baseline_score']}")
    details.extend(context['binding']['questions'])
    return details


def review(context):
    state = context['state']
    details = submission(context)
    if state.get('passed') is False and not needs_heal(state):
        details.extend((LOG_RESULT, 'Target missed. ' + REWORK_GUIDANCE))
    else:
        if 'passed' in state and state['passed'] is None:
            details.append('Unscored.')
        details.append(REVIEW_GUIDANCE)
    return {'instruction': '\n'.join(details)}


def evaluate(context):
    state, binding = context['state'], context['binding']
    try:
        code = run_pair(Path(state['worktree']), state['base'], binding['experiment'], binding['scope'],
                        commit=state['commit'], mode='rev')
    except ValueError:
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.', RESCUE) from None
    return {0: True, 10: False}.get(code)


def report_context(context):
    """Use one outcome-qualified revision in the shared report prompt and reference check."""
    state = context['state']
    if state.get('passed') is True:
        outcome = 'pass'
    elif needs_heal(state):
        outcome = 'budget_exhausted'
    else:
        raise ValueError('Measure a pass or at least five misses before reporting.')
    reference = f"EXP {outcome} {state['commit']}"
    return dict(context, state=dict(state, commit=reference))


def report(context):
    state = context['state']
    conclusion = (f"Target missed after {state['failure_count']} attempts. Assess rework or cancellation."
                  if needs_heal(state) else 'Target met. Assess adoption.')
    return {'instruction': '\n'.join([
        *submission(context), LOG_RESULT, conclusion, report_instructions(report_context(context)),
        'Compare the measured candidate with the control (baseline) and at least one alternative. '
        'Summarize the attempt history, identify the best pin and distinguish it from the current revision. '
        'Explain the failure diagnosis and tradeoffs. Flag missing evidence and unsupported gains.',
        'Run submit --pdf release/report.pdf.'
    ])}
