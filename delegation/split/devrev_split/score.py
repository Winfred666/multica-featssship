"""Run MAIN's local driver and guide the Reviewer through audit and reporting."""
from pathlib import Path

from exp_layout import DEFAULT_MAX_ATTEMPTS, run_pair
from review_flow import report_instructions

LOG_RESULT = ('If you received a measured score and can share it, log only that score and, if possible, the OpenList '
              'URI for the result folder on the variant node in work/Project/Solutions/<module>. Keep private results local.')
AUDIT = ('Target met. Inspect the pinned commit against the task and review questions without editing it. '
         'Check for shortcuts, hardcoded answers, leakage and overfitting to benchmark cases. '
         'If suspect, use rework --finding with a public explanation and required correction. '
         'Otherwise submit the adoption report this turn for human approval.')


def attempt_limit(context):
    return context['binding']['experiment'].get('max_attempts', DEFAULT_MAX_ATTEMPTS)


def needs_heal(context):
    state = context['state']
    return state.get('passed') is False and state.get('failure_count', 0) >= attempt_limit(context)


def submission(context):
    state = context['state']
    details = [state['variant'] + ' @ ' + state['commit'], 'Submission: ' + state['submission'], state['route']]
    if state['visual']:
        details.append('Visual evidence: ' + state['visual']['url'])
    if 'baseline_score' in state:
        details.append(f"Baseline {state['baseline_score']}")
    details.extend(context['binding']['questions'])
    return details


def evaluate(context):
    state, binding = context['state'], context['binding']
    retry = 'Retry the same question' if context['phase'] == 'develop' else 'Retry measure'
    hint = retry + ' on the pinned commit after repair. Keep the rules, data and solution unchanged.'
    try:
        code = run_pair(Path(state['worktree']), state['base'], binding['experiment'], binding['scope'],
                        commit=state['commit'], mode='rev')
    except ValueError:
        raise context['error']('benchmark_setup', 'Cannot submit to the private benchmark.', hint) from None
    if code not in (0, 10):
        raise context['error']('benchmark_unscored', 'The private benchmark did not return a score.', hint)
    return code == 0


def report_context(context):
    """Use one outcome-qualified revision in the shared report prompt and reference check."""
    state = context['state']
    if state.get('passed') is True:
        outcome = 'pass'
    elif needs_heal(context):
        outcome = 'budget_exhausted'
    else:
        raise ValueError(f'Measure a pass or reach the scored miss limit ({attempt_limit(context)}) before reporting.')
    reference = f"EXP {outcome} {state['commit']}"
    return dict(context, state=dict(state, commit=reference))


def report(context):
    state = context['state']
    publication = report_context(context)
    conclusion = AUDIT if state['passed'] else (
        f"Target missed on attempt {state['failure_count']}. Assess rework or cancellation.")
    return {'instruction': '\n'.join([
        *submission(context), LOG_RESULT, conclusion, report_instructions(publication),
        'Compare the measured candidate with the control (baseline) and at least one alternative. '
        'Summarize the attempt history, identify the best pin and distinguish it from the current revision. '
        'Explain the failure diagnosis and tradeoffs. Flag missing evidence and unsupported gains.',
        'For the report, run submit --pdf release/report.pdf.'
    ])}
