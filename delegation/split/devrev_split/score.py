"""Route experiment checks, handoffs and reporting."""
import os
import shlex
from pathlib import Path

from exp_layout import BenchmarkMiss, DEFAULT_MAX_ATTEMPTS, run_pair
from featssship import cli, repo_root
from review_flow import report_instructions
from thread import handoff_on_save, send_handoff

LOG_RESULT = ('If you received a measured score and can share it, log only that score and, if possible, the OpenList '
              'URI for the result folder on the variant node in work/Project/Solutions/<module>. Keep private results local.')
AUDIT = ('Target met. Inspect the pinned commit against the task and review questions without editing it. '
         'Check for shortcuts, hardcoded answers, leakage and overfitting to benchmark cases. '
         'If suspect, use rework --finding with a public explanation and required correction. '
         'Otherwise submit the adoption report this turn for human approval.')


def mutation_guidance(binding):
    lines = ['Record each variant’s parent, change, DEV evidence and comparison with the parent in the solutions tree. '
             'Use only public information with outside tools or researchers.']
    for step in binding.get('mutation_recipe', []):
        label = 'Required' if step['required'] else 'Optional'
        lines.append(f"- {label}: {step['hint'].strip()}")
    return '\n'.join(lines)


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


def revise(context, finding, *, public_commit=None):
    state = context['state']
    state['previous_commit'] = public_commit or state.pop('commit')
    if not public_commit and state.get('failure_count'):
        finding = f"Attempt {state['failure_count']} of {attempt_limit(context)}. {finding}"
    state['finding'] = finding
    if context['phase'] == 'develop':
        state['miss'] = dict(reply=context['native_comment_id'], question=state['questionnaire']['que_comment_id'])
    for key in ('passed', 'baseline_score', 'report_id', 'report_digest', 'submission', 'route', 'visual'):
        state.pop(key, None)


def recover_forward(state):
    """A lost forward receipt must not wake Developer a second time on recall."""
    card = state.get('questionnaire', {})
    if 'args' in card or card.get('forwarded_comment_id') or not (question := card.get('que_comment_id')):
        return
    thread = state['developer_thread']
    replies = cli('issue', 'comment', 'list', state['developer_issue_id'], '--thread', thread, '--full')
    for row in replies:
        if (row.get('parent_id') == thread and '[Question](' in row['content']
                and row['content'].endswith(f'#comment-{question})')):
            card['forwarded_comment_id'] = row['id']
            break


def retry_question(context, message, *, reviewer=False):
    """Keep the same question open without turning an expected correction into a failed remote task."""
    state, binding = context['state'], context['binding']
    card = state['questionnaire']
    notice = [card['que_comment_id'], message]
    if state.get('notice') != notice:
        if reviewer:
            owner, issue, parent = binding['reviewer_id'], context['issue_id'], state['review_thread']
            resume = f"Then ask Developer on [DEV](mention://issue/{state['developer_issue_id']}) to retry the same question."
        else:
            owner, issue, parent = binding['developer_id'], state['developer_issue_id'], card['forwarded_comment_id']
            resume = 'Answer the same linked candidate_ready question.'
        send_handoff(context, owner, message, parent=parent, issue_id=issue, resume=resume)
        state['notice'] = notice
    return {'accepted': False, 'returncode': 0, 'this_round_reply_guidance': 'End this turn silently.'}


def public_repair(context, commit):
    script = repo_root() / context['binding']['experiment']['benchmark_dev']
    if not script.is_file() or script.resolve() != script or not os.access(script, os.X_OK):
        return retry_question(context, 'Restore benchmark_dev as a local executable on MAIN.', reviewer=True)
    return retry_question(context, f'DEV returned no score on {commit[:12]}. Run the public check from the DEV issue. '
                          'Fix the variant or ask Reviewer to repair the checker.')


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


def approval_view(context):
    state = context['state']
    if context['phase'] == 'manual_heal':
        return {'instruction': f"{state['variant']} missed the target. See the attached failure report.",
                'attachment_id': state['report_id']}
    reviewer = context['issue'].get('identifier') or context['issue_id']
    content = (f"Review {state['variant']}\n\n[Developer’s route]({state['submission']}): {state['route']} "
               f"[candidate {state['commit'][:12]}](./{reviewer})")
    if state['visual']:
        content += ' · [visual](' + state['visual']['url'] + ')'
    return {'instruction': content, 'attachment_id': state['report_id']}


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
