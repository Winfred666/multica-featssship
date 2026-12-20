"""MAIN drafts and dispatches shipping features."""
import json
from pathlib import Path
import shlex
import shutil

from featssship import (DELEGATION_KEY, DISPATCH_KEY, bind_direction, check_repo, cli, config_ref, docs_work, entry_command,
                       git, has_manual, index_worktree, link_config, read_config, request_config)
from github_issue import issue_link
from experiment import dispatch_experiment
from environment import prepare_environment
from thread import deliver_handoff as artifacts, require_member_answer, write_config
from batch import (batch_config, configured, delegation_ref, dispatch_checkpoint, dispatch_lock, view, outer_owner, outer_view,
                   refresh, request_changes, save_progress, DRAFT_PROMPT, OUTER_PROMPT, REPLY_GUIDANCE)
from sop import FINISHED, Option, Parameter, State, Workflow

SOP_DISPLAY_NAME = 'multica-featssship-delegation'


def validate_requests(batch, installed):
    for index, request in enumerate(batch):
        missing = [key for key in ('name', 'request', 'direction', 'scope') if not (request.get(key) or '').strip()]
        if missing or request['direction'] not in {direction['name'] for direction in installed['directions']}:
            raise ValueError('issues[' + str(index) + '] needs an installed direction and: ' + ', '.join(missing))


def hotpatch(args, context):
    """```dot
    digraph hotpatch { validate [label="Validate one short request and its questions"];
        dispatch [label="Dispatch once per thread with default review and no manual label"]; validate -> dispatch; }
    ```"""
    thread = args.thread or context['record']['thread']
    patch = dict(context, state={'reply_parent': thread}, dispatch_key=DISPATCH_KEY + '.' + thread,
                 record={'thread': thread})
    batch = json.loads(Path(args.config_file).read_text()) if args.config_file else context['config']
    with dispatch_checkpoint(context, thread) as (pending, saved):
        if pending.get('thread') == thread and pending.get('items'):
            raise ValueError('Resume the approved batch instead of starting a hotpatch.')
        if saved:
            patch['record'] = saved
            original = read_config(saved['reference'])
            patch['batch_source'] = original['source']
            if original['source'] != config_ref(context['main']):
                patch['installed'] = read_config(original['source'])
        config = batch_config(batch, patch, hotpatch=True)
        validate_requests(config['resolved'], patch['installed'])
        if saved:
            prior = batch_config(original, patch, hotpatch=True)
            if prior['issues'] != config['issues']:
                raise ValueError('Retry this hotpatch unchanged or use a new request thread.')
            config = prior
        else:
            patch['record']['reference'] = delegation_ref(context['issue_id'])
            write_config(patch, patch['record']['reference'], config)
        patch['reference'] = patch['record']['reference']
        dispatch_requests(patch, config['resolved'])


def dispatch(args, context):
    """```dot
    digraph dispatch { gate [label="Check human confirmation and current batch revision"];
        items [label="Create/resume children and branches; skip successes"]; report [label="All dispatched: finish; partial failures: report and allow retry"];
        gate -> items -> report; }
    ```"""
    require_member_answer(context, context['initial'])
    config, thread = context['config'], context['record']['thread']
    batch = [request_config(config, context['installed'], index=index) for index in range(len(config['issues']))]
    validate_requests(batch, context['installed'])
    with dispatch_checkpoint(context, thread) as (pending, patch):
        if patch:
            raise ValueError('Resume the hotpatch on this request thread.')
        context['record'] = pending
        dispatch_requests(context, batch)


def dispatch_requests(context, batch):
    progress = context['record'].setdefault('items', [{} for _ in batch])
    failures = []
    for index, (request, item) in enumerate(zip(batch, progress)):
        try:
            if request['type'] == 'exp':
                dispatch_experiment(context, request, item, index)
            else:
                dispatch_item(context, request, item, index)
            item.pop('branch_base', None)
            item.pop('remote_reserved', None)
        except ValueError as error:
            failures.append('issues[' + str(index) + '] ' + request['name'] + ': ' + str(error))
    if failures:
        save_progress(context)
        if 'dispatch_key' in context:
            raise ValueError('Retry hotpatch with the same draft after fixing: ' + failures[0])
        message = ('Dispatch incomplete. Preserve this approved batch and its child/worktree checkpoints. '
                   'Diagnose the errors below; for a connection failure check connectivity and retry confirm once. '
                   'Fetch remote main before preparing any remaining branch; do not reset existing feature work, '
                   'replay approval or create duplicate children. If still blocked, report the exact blocker.\n\n' +
                   '\n'.join(failures))
        raise ValueError(message)


def dispatch_item(context, request, record, index):
    if record.get('issue_id'):
        child = cli('issue', 'get', record['issue_id'])
        if config_ref(child, DELEGATION_KEY) and child['status'] != 'backlog':
            return
    branch = request['branch']
    title = request['title']
    url = issue_link(request.get('github_issue'))
    if not record.get('issue_id'):
        child = cli('issue', 'create', '--title', title, '--description-stdin', '--parent', context['issue_id'],
                    '--project', context['main']['project_id'], '--assignee-id', request['developer_id'],
                    '--status', 'backlog', input=request['request'])
        record['issue_id'] = child['id']
        save_progress(context)
    child = cli('issue', 'get', record['issue_id'])
    repo = Path(git(Path(__file__).resolve().parent, 'rev-parse', '--show-toplevel')).resolve()
    check_repo(repo, context['installed'])
    parent_branch = request['parent_branch']
    ref = 'refs/heads/' + branch
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    worktree = common / 'featsship' / child['id']
    if not record.get('branch_base'):
        parent = 'refs/remotes/origin/' + parent_branch
        with dispatch_lock(common, parent):
            git(repo, 'fetch', '--no-write-fetch-head', 'origin', '+refs/heads/' + parent_branch + ':' + parent)
            base = git(repo, 'rev-parse', parent + '^{commit}')
        if not worktree.exists():
            if git(repo, 'for-each-ref', '--format=%(refname)', ref):
                raise ValueError('Feature branch is already claimed: ' + branch)
            git(repo, 'worktree', 'add', '-b', branch, str(worktree), base)
        if git(worktree, 'branch', '--show-current') != branch:
            raise ValueError('The feature worktree belongs to another branch.')
        labels = cli('label', 'list')
        labels = labels.get('labels', []) if isinstance(labels, dict) else labels
        cli('issue', 'label', 'add', child['id'], next(label['id'] for label in labels if label['name'] == 'dev'))
        if request['manual'] and not has_manual(child):
            label = next((label for label in labels if label['name'] == 'manual'), None)
            label = label or cli('label', 'create', '--name', 'manual', '--color', '#64748b')
            cli('issue', 'label', 'add', child['id'], label['id'])
        record['branch_base'] = git(worktree, 'rev-parse', 'HEAD')
        save_progress(context)
    bind_direction(worktree, request)
    prepare_environment(repo, worktree)
    index_worktree(worktree)
    skill = Path('.agents/skills/multica-featssship-develop-review')
    if not (worktree / skill).exists():
        shutil.copytree(repo / skill, worktree / skill,
                        ignore=shutil.ignore_patterns('.state', '__pycache__', '.errors'))
    if not record.get('remote_reserved') and has_manual({'labels': cli('issue', 'label', 'list', child['id'])}):
        if git(repo, 'ls-remote', 'origin', ref):
            raise ValueError('Feature branch is already claimed: ' + branch)
        try:
            git(repo, 'push', '--force-with-lease=' + ref + ':', 'origin', record['branch_base'] + ':' + ref)
        except ValueError as error:
            raise ValueError('Delegator: reconcile freshly fetched remote main and the target repository push policy, '
                             'then retry this saved dispatch. Preserve the child and worktree; do not bypass hooks. ' + str(error)) from error
        record['remote_reserved'] = True
        save_progress(context)
    cli('issue', 'metadata', 'set', child['id'], '--key', 'git_base_commit',
        '--value', record['branch_base'], '--type', 'string')
    if record.get('remote_reserved'):
        cli('issue', 'metadata', 'set', child['id'], '--key', 'git_remote_branch', '--value', branch, '--type', 'string')
    link_config(child['id'], {**context['reference'], 'index': index}, DELEGATION_KEY)
    commit = shlex.join(['git', 'commit', '-m', title])
    guidance = ('Write only the requested documentation. Keep READMEs brief and link to detailed docs.'
                if docs_work(request) else f"Leave Markdown writes to the {request['docs_direction']} direction.")
    description = (request['request'] + (f'\n\nGitHub issue: {url}' if url else '') +
                   '\n\n' + guidance +
                   '\n\nScope: ' + request['scope'] + f'\n\nFeature commit: `{commit}`' +
                   '\n\nTest: `' + request['test_command'] + '`' +
                   '\n\nBefore dependency changes/npm install, unlink a linked node_modules and run npm ci --include=dev for a private install. Never mutate the shared snapshot. Detach linked .env before branch-specific edits.' +
                   '\n\nUse the prepared feature worktree: ' + str(worktree) + '\n\n' +
                   entry_command('multica-featssship-develop-review'))
    cli('issue', 'update', child['id'], '--title', title, '--description-stdin', '--no-start', input=description)
    if child['status'] == 'backlog':
        cli('issue', 'status', child['id'], 'todo')


workflow = Workflow(
    State('edit', DRAFT_PROMPT, initial=True, precheck=configured, view=view, preview=DRAFT_PROMPT,
          owner=lambda context: {'id': context['main']['assignee_id'], 'name': 'MAIN'}),
    State('outer_decide', OUTER_PROMPT, precheck=configured, view=outer_view,
          preview=OUTER_PROMPT, owner=outer_owner),
    Option('refresh', prompt='Validate and publish the whole offline batch for outer confirmation.', action=refresh,
           this_round_reply_guidance_preview=REPLY_GUIDANCE,
           params=(Parameter('--config-file', 'Path to the complete batch JSON'),)),
    Option('hotpatch', prompt='Hotpatch one issue with default review questions and no manual label.', action=hotpatch,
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
