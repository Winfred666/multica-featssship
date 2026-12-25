"""MAIN drafts and dispatches shipping features."""
import json
from pathlib import Path
import shlex
import shutil

from featssship import (DELEGATION_KEY, bind_direction, check_repo, cli, config_ref, docs_work, entry_command,
                       git, has_manual, index_worktree, link_config, read_config)
from github_issue import issue_link
from experiment import dispatch_experiment, validate_experiment
from environment import prepare_environment
from project_python import main_root, python, uses_python
from thread import deliver_handoff as artifacts, require_member_answer
from batch import (batch_children, batch_config, configured, dispatch_lock, hotpatch_filename, lock_main, outer_owner,
                   outer_view, publish, reference, refresh, request_changes, view, DRAFT_PROMPT, OUTER_PROMPT, REPLY_GUIDANCE)
from sop import FINISHED, Option, Parameter, State, Workflow
from wrapper import delete_state, save_state

SOP_DISPLAY_NAME = 'multica-featssship-delegation'


def validate_requests(batch, installed, state):
    directions = {direction['name'] for direction in installed['directions']}
    for index, request in enumerate(batch):
        if request['type'] == 'exp':
            request['git_base_commit'] = validate_experiment(request, state.setdefault('exp_bases', {}), dispatch=True)
        missing = [key for key in ('name', 'request', 'direction', 'scope') if not (request.get(key) or '').strip()]
        if missing or request['direction'] not in directions:
            raise ValueError('issues[' + str(index) + '] needs an installed direction and: ' + ', '.join(missing))
        if request['type'] == 'dev':
            issue_link(request.get('github_issue'))


def hotpatch(args, context):
    """```dot
    digraph hotpatch { validate [label="Validate one short request and its questions"];
        dispatch [label="Dispatch once per thread without a manual label"]; validate -> dispatch; }
    ```"""
    thread = args.thread
    main, row = context['main'], context['patch']
    batch = json.loads(Path(args.config_file).read_text()) if args.config_file else context['config']
    source = context['source'] if thread == context['thread'] else config_ref(main)
    if row:
        original = read_config(reference(main, row), main)
        source = original['source']
    if source != context['source']:
        context['installed'] = read_config(source)
    context.update(thread=thread, source=source)
    config = batch_config(batch, context, hotpatch=True)
    if row:
        if original['issues'] != config['issues']:
            raise ValueError('Retry this hotpatch unchanged or use a new request thread.')
        config = original
    else:
        validate_requests(config['resolved'], context['installed'], {})
        row = publish(context, hotpatch_filename(thread), config)
    context['attachment'] = row
    dispatch_requests(context, config['resolved'])


def dispatch(args, context):
    """```dot
    digraph dispatch { gate [label="Check human confirmation and current batch revision"];
        items [label="Create/resume children and branches; skip successes"]; report [label="All dispatched: finish; partial failures: report and allow retry"];
        gate -> items -> report; }
    ```"""
    require_member_answer(context, context['initial'])
    batch = context['config']['resolved']
    validate_requests(batch, context['installed'], context['batch_state'])
    dispatch_requests(context, batch)


def claim_children(context, batch):
    """Serialize only creation and linking; worktree preparation runs outside the MAIN lock."""
    main = context['main']
    ref = reference(main, context['attachment'])
    children, last = batch_children(main, ref['attachment_id'])
    state = context['batch_state']
    for index, request in enumerate(batch):
        if index in children:
            continue
        if not state:
            raise context['error']('stale_batch', 'Reload MAIN before dispatching.')
        experiment = request['type'] == 'exp'
        state['creating'] = dict(index=index, after=last)
        if context['args'].event == 'hotpatch':
            state['creating']['attachment_id'] = ref['attachment_id']
        save_state(context, state)
        child = cli('issue', 'create', '--title', ('rev-' if experiment else '') + request['title'],
                    '--description-stdin', '--parent', main['id'], '--project', main['project_id'],
                    '--assignee-id', request['reviewer_id' if experiment else 'developer_id'],
                    '--status', 'backlog', input=request['request'])
        link_config(child['id'], dict(ref, index=index), DELEGATION_KEY)
        children[index] = child
        last = child['number']
    if state.pop('creating', None):
        save_state(context, state)
    context['main_lock'].close()
    return children


def dispatch_requests(context, batch):
    state = context['initial'] or {}
    hotpatch = context['args'].event == 'hotpatch'
    failures = []
    children = claim_children(context, batch)
    for index, request in enumerate(batch):
        try:
            child = children[index]
            if child['status'] != 'backlog':
                continue
            if request['type'] == 'exp':
                dispatch_experiment(child, request)
            else:
                dispatch_item(child, request)
            cli('issue', 'status', child['id'], 'todo')
        except ValueError as error:
            failures.append('issues[' + str(index) + '] ' + request['name'] + ': ' + str(error))
    if failures:
        if hotpatch:
            raise ValueError('Retry hotpatch with the same draft after fixing: ' + failures[0])
        message = ('Dispatch incomplete. Preserve this approved batch and its child/worktree checkpoints. '
                   'Diagnose the errors below; for a connection failure check connectivity and retry confirm once. '
                   'Fetch remote main before preparing any remaining branch; do not reset existing feature work, '
                   'replay approval or create duplicate children. If still blocked, report the exact blocker.\n\n' +
                   '\n'.join(failures))
        raise ValueError(message)
    if state:
        lock_main(context)
        if 'questionnaire' in state:
            state['questionnaire']['args'] = context['argv']
        delete_state(dict(context, state=state))


def reserve_branch(child, worktree, branch, base):
    ref = 'refs/heads/' + branch
    upstream = git(worktree, 'for-each-ref', '--format=%(upstream)', ref)
    reserved = upstream == 'refs/remotes/origin/' + branch
    if not reserved and not has_manual({'labels': cli('issue', 'label', 'list', child['id'])}):
        return
    if git(worktree, 'branch', '--show-current') != branch or git(worktree, 'rev-parse', 'HEAD') != base:
        raise ValueError('The feature worktree is not on the assigned branch at its base.')
    remote = git(worktree, 'ls-remote', 'origin', ref).split()
    if remote:
        if not reserved or remote != [base, ref]:
            raise ValueError('Feature branch is already claimed: ' + branch)
    else:
        try:
            git(worktree, 'push', '--set-upstream', '--force-with-lease=' + ref + ':', 'origin', ref + ':' + ref)
        except ValueError as error:
            raise ValueError('Delegator: reconcile freshly fetched remote main and the target repository push policy, '
                             'then retry this saved dispatch. Preserve the child and worktree; do not bypass hooks. ' + str(error)) from error
    cli('issue', 'metadata', 'set', child['id'], '--key', 'git_remote_branch', '--value', branch, '--type', 'string')


def dispatch_item(child, request):
    branch = request['branch']
    title = request['title']
    url = request.get('github_issue')
    repo = main_root()
    check_repo(repo, request)
    parent_branch = request['parent_branch']
    ref = 'refs/heads/' + branch
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    worktree = common / 'featsship' / child['id']
    metadata = child.get('metadata') or {}
    base = metadata.get('git_base_commit')
    if not base:
        parent = 'refs/remotes/origin/' + parent_branch
        with dispatch_lock(common, parent):
            git(repo, 'fetch', '--no-write-fetch-head', 'origin', '+refs/heads/' + parent_branch + ':' + parent)
            base = git(repo, 'rev-parse', parent + '^{commit}')
        if not worktree.exists():
            if git(repo, 'for-each-ref', '--format=%(refname)', ref):
                raise ValueError('Feature branch is already claimed: ' + branch)
            git(repo, 'worktree', 'add', '--no-track', '-b', branch, str(worktree), base)
        if git(worktree, 'branch', '--show-current') != branch:
            raise ValueError('The feature worktree belongs to another branch.')
        labels = cli('label', 'list')
        labels = labels.get('labels', []) if isinstance(labels, dict) else labels
        cli('issue', 'label', 'add', child['id'], next(label['id'] for label in labels if label['name'] == 'dev'))
        if request['manual'] and not has_manual(child):
            label = next((label for label in labels if label['name'] == 'manual'), None)
            label = label or cli('label', 'create', '--name', 'manual', '--color', '#64748b')
            cli('issue', 'label', 'add', child['id'], label['id'])
        base = git(worktree, 'rev-parse', 'HEAD')
        cli('issue', 'metadata', 'set', child['id'], '--key', 'git_base_commit', '--value', base, '--type', 'string')
    bind_direction(worktree, request)
    interpreter = prepare_environment(repo, worktree)
    if not interpreter and uses_python(repo, request):
        interpreter = python(repo)
    index_worktree(worktree)
    skill = Path('.agents/skills/multica-featssship-develop-review')
    if not (worktree / skill).exists():
        shutil.copytree(repo / skill, worktree / skill,
                        ignore=shutil.ignore_patterns('.state', '__pycache__', '.errors'))
    if not metadata.get('git_remote_branch'):
        reserve_branch(child, worktree, branch, base)
    commit = shlex.join(['git', 'commit', '-m', title])
    guidance = ('Write only the requested documentation. Keep READMEs brief and link to detailed docs.'
                if docs_work(request) else f"Leave Markdown writes to the {request['docs_direction']} direction.")
    description = (request['request'] + (f'\n\nGitHub issue: {url}' if url else '') +
                   '\n\n' + guidance +
                   '\n\nScope: ' + request['scope'] + f'\n\nFeature commit: `{commit}`' +
                   '\n\nTest: `' + request['test_command'] + '`' +
                   (f'\n\nUse `{shlex.quote(interpreter)}` for Python in this worktree.' if interpreter else '') +
                   '\n\nBefore dependency changes/npm install, unlink a linked node_modules and run npm ci --include=dev for a private install. Never mutate the shared snapshot. Detach linked `.env*` and `*.env` files before branch-specific edits.' +
                   '\n\nUse the prepared feature worktree: ' + str(worktree) + '\n\n' +
                   entry_command('multica-featssship-develop-review'))
    cli('issue', 'update', child['id'], '--title', title, '--description-stdin', '--no-start', input=description)


workflow = Workflow(
    State('edit', DRAFT_PROMPT, initial=True, precheck=configured, view=view, preview=DRAFT_PROMPT,
          owner=lambda context: {'id': context['main']['assignee_id'], 'name': 'MAIN'}),
    State('outer_decide', OUTER_PROMPT, precheck=configured, view=outer_view,
          preview=OUTER_PROMPT, owner=outer_owner),
    Option('refresh', prompt='Validate and publish the whole offline batch for outer confirmation.', action=refresh,
           this_round_reply_guidance_preview=REPLY_GUIDANCE,
           params=(Parameter('--config-file', 'Path to the complete batch JSON'),)),
    Option('hotpatch', prompt='Hotpatch one issue without a manual label.', action=hotpatch,
           params=(Parameter('--config-file', 'Single-issue JSON. Add --thread UUID for a separate request.', required=False),)),
    Option('confirm', prompt='confirm', action=dispatch),
    Option('request_changes', prompt='edit', action=request_changes,
           params=(Parameter('--change-request', 'Changes to apply to the batch'),)),
    edges=(('edit', 'refresh'), ('refresh', 'outer_decide'),
           ('edit', 'hotpatch'), ('hotpatch', FINISHED),
           ('outer_decide', 'confirm'), ('confirm', FINISHED),
           ('outer_decide', 'request_changes'), ('request_changes', 'edit')),
    params=(Parameter('--thread', 'Native trigger UUID; original request when starting a batch', required=False),
            Parameter('--config', 'Initial {"issues": [{}]} JSON; omit to resume', required=False)),
)
