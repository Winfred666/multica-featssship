"""Run the private driver and guide experiment handoffs and reporting."""
import shlex
from pathlib import Path

from exp_layout import DEFAULT_MAX_ATTEMPTS, run_pair
from review_flow import report_instructions
from thread import handoff_on_save

SUBMISSION = ('After benchmark_dev passes, answer the linked candidate_ready question directly. '
              'Do not mention Reviewer or wait for clearance.')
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
    try:
        code = run_pair(Path(state['worktree']), state['base'], binding['experiment'], binding['scope'],
                        commit=state['commit'], mode='rev')
    except (ValueError, OSError):
        return None
    return {0: True, 10: False}.get(code)


def to_reviewer(context, phase, message):
    result = {'phase': phase}
    if context['phase'] == 'develop':
        state = context['state']
        command = shlex.join(['multica', 'sop', 'run', context['skill']])
        result.update(handoff_on_save(context, context['binding']['reviewer_id'],
                                      f"{message} for {state['variant']}.", parent=state['review_thread'],
                                      resume=f"Run `cd {shlex.quote(state['workdir'])} && {command}`."))
    return result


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
