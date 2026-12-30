"""Route experiment checks, handoffs and reporting."""
import shlex
from pathlib import Path

from exp_layout import BenchmarkMiss, DEFAULT_MAX_ATTEMPTS, run_pair
from review_flow import report_instructions
from thread import handoff_on_save, send_handoff

SUBMISSION = ('Answer the linked candidate_ready question to run the required scored benchmark_dev on your commit. '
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


def public_failure(context, commit, question, missed):
    """A rejected answer keeps its card open and cannot use the after-save handoff."""
    state, binding = context['state'], context['binding']
    if missed:
        owner, issue, parent = binding['developer_id'], state['developer_issue_id'], state['questionnaire']['forwarded_comment_id']
        message = f'Public DEV target missed on {commit[:12]}.'
        resume = 'Revise the variant, commit and retry the same candidate_ready question.'
    else:
        owner, issue, parent = binding['reviewer_id'], context['issue_id'], state['review_thread']
        message = f'Public DEV returned no verdict on {commit[:12]}.'
        resume = (f"Repair benchmark_dev without changing the rules, data or solution. Then mention Developer on "
                  f"[DEV](mention://issue/{state['developer_issue_id']}) to retry the same candidate_ready question.")
    notice = commit if missed else question
    notices = state.setdefault('public_notices', {})
    if notices.get(owner) != notice:
        send_handoff(context, owner, message, parent=parent, issue_id=issue, resume=resume)
        notices[owner] = notice
        context['save_state']()
    raise context['error']('benchmark_dev', message, resume) from None


def evaluate(context, *, public_commit=None):
    """Only a completed check can pass or miss. Setup and execution failures require repair."""
    state, binding = context['state'], context['binding']
    mode, commit = ('dev', public_commit) if public_commit else ('rev', state['commit'])
    try:
        run_pair(Path(state['worktree']), state['base'], binding['experiment'], binding['scope'], commit=commit, mode=mode)
    except BenchmarkMiss:
        return False
    except Exception:
        return None
    return True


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
        'For reconstruction quality, use dense-visual-grid with public GT, baseline and the pinned candidate. '
        'If only scores remain, recover matched DEV renders with the project renderer. '
        'Report a blocked replay rather than substituting a chart or schematic.',
        'Compare the measured candidate with the control (baseline) and at least one alternative. '
        'Summarize the attempt history, identify the best pin and distinguish it from the current revision. '
        'Explain the failure diagnosis and tradeoffs. Flag missing evidence and unsupported gains.',
        'For the report, run submit --pdf release/report.pdf.'
    ])}
