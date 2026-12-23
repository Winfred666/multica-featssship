"""Reserve one measured variant per MAIN module and release its competitors after publication."""
import atexit
from contextlib import chdir
import json
import os
import re
import shlex
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from featssship import DELEGATION_KEY, cli, config_ref, feature_config, git, link_config
from thread import dispatch_lock

EVALUATION_KEY = 'featssship.experiment_evaluation'


def reviewer_module(issue):
    match = re.fullmatch(r'rev-exp\((.+?)\): (.+)', issue.get('title', ''))
    if match and all(part.strip() for part in match.groups()):
        return match[1]


def variants(context):
    rows = cli('issue', 'children', context['binding']['main_issue_id'])
    groups = [rows['unstaged'], *(stage['issues'] for stage in rows['stages'])]
    children = {row['id']: row for group in groups for row in group}
    return children.pop(context['issue_id'], {}), children.values()


def locked_issue(context):
    """Serialize callbacks with MAIN cleanup through the wrapper's final state write."""
    state, context['state'] = context['state'], {}
    context['common'] = git(context['sop_dir'], 'rev-parse', '--path-format=absolute', '--git-common-dir')
    atexit.register(dispatch_lock(context['common'], context['issue_id']).close)
    issue = cli('issue', 'get', context['issue_id'])
    if (config_ref(issue, 'sop.' + context['skill']) or {}) != state:
        raise ValueError('This experiment changed. Reload its current state.')
    context['state'] = state
    return issue


def reserve(context):
    """Hold MAIN's dispatch lock only while checking and recording the first approval."""
    with dispatch_lock(context['common'], context['binding']['main_issue_id']):
        issue, rows = variants(context)
        if issue.get('status') != 'in_review' or not (module := reviewer_module(issue)):
            raise ValueError('Approve a live Reviewer issue titled rev-exp(<module>): <action> under this MAIN.')
        evidence = config_ref(issue, EVALUATION_KEY)
        if not evidence or not evidence.get('passed') or evidence['commit'] != context['state']['commit']:
            raise ValueError('The measured candidate changed before approval.')
        for row in rows:
            other = config_ref(row, EVALUATION_KEY) or {}
            if other.get('approved_module') == module and (row['status'] != 'cancelled' or other.get('integrated')):
                raise ValueError(f"EXP module {module} already has an approved variant on this MAIN.")
        link_config(issue['id'], dict(evidence, approved_module=module), EVALUATION_KEY)


def prepare_hook(repo, directory, context, module):
    """Run the project's checks first, then re-read the approval just before Git sends the update."""
    original = git(repo, 'rev-parse', '--path-format=absolute', '--git-path', 'hooks/pre-push')
    check = shlex.join([sys.executable, str(Path(__file__).resolve()), context['issue_id'],
                        context['binding']['main_issue_id'], module, context['state']['commit']])
    hook = Path(directory) / 'pre-push'
    hook.write_text(f'#!/bin/sh\nset -e\noriginal={shlex.quote(original)}\n'
                    'if test -x "$original"; then "$original" "$@"; fi\n'
                    f'exec {check}\n')
    hook.chmod(0o700)
    return directory


def claim(issue_id, main, module, expected_revision=None):
    """Cancel at the observed title revision and verify the persisted result even if the reply was lost."""
    issue = cli('issue', 'get', issue_id)
    revision = issue.get('revision')
    if (not revision or expected_revision not in (None, revision)
            or issue.get('parent_issue_id') != main or reviewer_module(issue) != module
            or issue['status'] in ('done', 'cancelled')):
        return False
    try:
        request = Request(os.environ['MULTICA_SERVER_URL'].rstrip('/') + '/api/issues/' + issue['id'],
                          method='PUT', headers={'Authorization': 'Bearer ' + os.environ['MULTICA_TOKEN'],
                                                 'X-Workspace-ID': os.environ['MULTICA_WORKSPACE_ID'],
                                                 'Content-Type': 'application/json'},
                          data=json.dumps(dict(status='cancelled', expected_revision=revision, suppress_run=True)).encode())
        urlopen(request, timeout=30).close()
    except HTTPError as error:
        error.close()
        if error.code == 409 and cli('issue', 'get', issue_id).get('revision', 0) > revision:
            return False
        raise
    except KeyError:
        return False
    result = cli('issue', 'get', issue_id)
    return (result.get('id') == issue_id and result.get('parent_issue_id') == main and result.get('status') == 'cancelled'
            and result.get('revision') == revision + 1 and result.get('title') == issue['title'])


def cancel_competitors(context, module):
    winner, rows = variants(context)
    if reviewer_module(winner) != module:
        raise ValueError('The published Reviewer changed modules. Restore its approved title before cleanup.')
    blocked = []
    for row in rows:
        if reviewer_module(row) != module or not config_ref(row, 'sop.' + context['skill']):
            continue
        try:
            with dispatch_lock(context['common'], row['id']), chdir(Path.cwd()):
                cancel_pair(context, row['id'], module)
        except (OSError, ValueError) as error:
            blocked.append(f"{row['id']}: {error}")
    if blocked:
        raise ValueError('Winner published. Resolve the cleanup blockers and retry integrate.\n' + '\n'.join(blocked))


def cancel_pair(context, issue_id, module):
    import shipping

    main, key = context['binding']['main_issue_id'], 'sop.' + context['skill']
    issue = cli('issue', 'get', issue_id)
    state = config_ref(issue, key)
    if not state or not state.get('worktree') or issue.get('parent_issue_id') != main or reviewer_module(issue) != module:
        return
    revision = issue.get('revision')
    if not revision or issue['status'] == 'done':
        return
    claims = context['state'].setdefault('cancelled_revisions', {})
    cancelled = issue['status'] == 'cancelled'
    if cancelled:
        if claims.get(issue_id) != revision:
            return
        changes = cli('issue', 'timeline', issue_id, '--action', 'status_changed', '--tail', '1')
        if (not changes or changes[0].get('actor_id') != context['agent_id']
                or changes[0].get('details', {}).get('to') != 'cancelled'):
            return
    elif issue_id in claims and claims[issue_id] != revision + 1:
        return
    if state.get('integrated'):
        raise ValueError('Verify pending publication before cancelling this Reviewer.')
    binding = feature_config(issue)
    child = cli('issue', 'get', state['developer_issue_id'])
    if (binding['type'] != 'exp' or binding['main_issue_id'] != main or child.get('parent_issue_id') != issue['id']
            or config_ref(child, DELEGATION_KEY) != config_ref(issue, DELEGATION_KEY)):
        return
    if cancelled and not Path(state['worktree']).exists():
        cli('issue', 'status', child['id'], 'cancelled')
    else:
        delivery = dict(issue_id=child['id'], issue=child, binding=binding,
                        state=dict(state, cancel_reason=f"MAIN integrated another variant of {module}."))
        if str(shipping.shared_repo(delivery)) != state['worktree']:
            raise ValueError('Preserve the worktree. Its owner changed.')
        if not cancelled:
            claims[issue_id] = revision + 1
            context['save_state']()
            if not claim(issue_id, main, module, revision):
                return
        shipping.finish(delivery)
    cli('issue', 'metadata', 'delete', issue_id, '--key', key)


def finish(args, context):
    """```dot
    digraph finish { MAIN -> check_title -> publish -> verify -> cancel_competitors -> close_reviewer;
        check_title -> manual_approve [label="unpublished module changed"]; cancel -> close_reviewer;
        close_reviewer -> release_and_close_developer; }
    ```"""
    import shipping
    from sop import FINISHED

    state, cwd = context['state'], Path.cwd()
    done = {'phase': FINISHED, 'this_round_reply_guidance': 'End this turn silently.'}
    child = cli('issue', 'get', state['developer_issue_id'])
    status = 'done' if args.event == 'integrate' else 'cancelled'
    if state.get('closing') == status and not Path(state['worktree']).exists():
        cli('issue', 'status', child['id'], status)
        return done
    delivery = {**context, 'issue_id': child['id'], 'issue': child}
    try:
        tree = shipping.shared_repo(delivery)
        if str(tree) != state['worktree'] or git(tree, 'rev-parse', 'HEAD') != state['commit']:
            raise ValueError('Preserve the worktree and restore the exact measured candidate.')
        os.chdir(cwd)
        commit = None
        if status == 'done':
            issue = context['issue']
            if issue.get('parent_issue_id') != context['binding']['main_issue_id'] or not (module := reviewer_module(issue)):
                raise ValueError('Restore the Reviewer title rev-exp(<module>): <action> under this MAIN.')
            evidence = config_ref(issue, EVALUATION_KEY)
            if not evidence or (evidence['commit'], evidence['base']) != (state['commit'], state['base']):
                raise ValueError('The measured candidate changed after approval.')
            approved = evidence['approved_module']
            if module != approved and evidence.get('integrated'):
                raise ValueError('Restore the published Reviewer to its approved module before cleanup.')
            with TemporaryDirectory() as directory:
                hooks = prepare_hook(cwd, directory, context, approved)
                commit = shipping.integrate_approved(cwd, context, state['base'], hooks=hooks, allow_push=module == approved)
            if not commit:
                del evidence['approved_module']
                link_config(context['issue_id'], evidence, EVALUATION_KEY)
                return {'phase': 'manual_approve', 'instruction': f'The Reviewer moved to {module}. Approve for this module?'}
            link_config(context['issue_id'], {**evidence, 'integrated': commit}, EVALUATION_KEY)
            cancel_competitors(context, approved)
        else:
            delivery['state'] = dict(state, cancel_reason=args.reason)
        cli('issue', 'update', context['issue_id'], '--status', status, '--no-start')
        state['closing'] = status
        context['save_state']()
        shipping.finish(delivery, integrated=commit)
    finally:
        os.chdir(cwd)
    return done


if __name__ == '__main__':
    issue_id, main, module, commit = sys.argv[1:]
    issue = cli('issue', 'get', issue_id)
    evidence = config_ref(issue, EVALUATION_KEY) or {}
    if (issue.get('parent_issue_id') != main or issue['status'] != 'in_review' or reviewer_module(issue) != module
            or evidence.get('approved_module') != module or evidence.get('commit') != commit):
        sys.exit('EXP approval changed during publication. Retry integrate for a fresh decision.')
