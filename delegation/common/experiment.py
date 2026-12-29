"""Start the Developer questionnaire from MAIN on the experiment pair."""

from exp_layout import run_pair, select_pair, variant_scope
from project_python import main_root
from featssship import check_repo, cli, comment, config_ref, git, label_exp, run

SPLIT = 'multica-featssship-devrev-split'


def validate_experiment(request, bases, main, *, dispatch=False):
    repo = main_root()
    check_repo(repo, request)
    branch = request['parent_branch']
    if branch not in bases:
        parent = 'refs/remotes/origin/' + branch
        git(repo, 'fetch', '--no-recurse-submodules', '--no-write-fetch-head', 'origin', '+refs/heads/' + branch + ':' + parent)
        bases[branch] = git(repo, 'rev-parse', parent + '^{commit}')
    base = bases[branch]
    pair = select_pair(repo, base, request['experiment'], main)
    if dispatch:
        run_pair(repo, base, pair, variant_scope(pair, request.get('name')))
    return base


def reviewer_brief(request):
    return ('## Gate / Audit\n\n' + '\n\n'.join(request['questions']) +
            '\n\n## Read-only target reference\n\n' + request['request'])


def start_experiment(child, request, repo, command):
    if not (child.get('metadata') or {}).get('git_base_commit'):
        cli('issue', 'metadata', 'set', child['id'], '--key', 'git_base_commit',
            '--value', request['git_base_commit'], '--type', 'string')
    label_exp(child['id'])
    message = '/note Experiment review thread.'
    roots = cli('issue', 'comment', 'list', child['id'], '--roots-only')
    thread = next((row for row in roots if row['content'] == message), None) or comment(child['id'], message)
    scope = variant_scope(request['experiment'], request['name'])
    description = (reviewer_brief(request) + f'\n\nWorkspace: `{repo}` · Scope: {scope}\n\n'
                   'After handoff, audit a pass, report exhausted attempts or repair the private benchmark. '
                   'No integration or push-to-main.')
    cli('issue', 'update', child['id'], '--description-stdin', '--no-start', input=description)
    run(*command, '--thread', thread['id'], cwd=repo)


def dispatch_experiment(child, request):
    state = config_ref(child, 'sop.' + SPLIT) or {}
    repo = main_root()
    command = ('multica', 'sop', 'run', SPLIT, '--issue', child['id'])
    if not state:
        if child['status'] != 'backlog':
            return
        start_experiment(child, request, repo, command)
    elif child['status'] not in ('backlog', 'in_progress') or child['assignee_id'] != request['delegator_id']:
        return
    if state.get('status', 'ready') == 'ready':
        run(*command, 'prepare', cwd=repo)
    elif state['status'] == 'develop' and not state.get('questionnaire', {}).get('forwarded_comment_id'):
        run(*command, cwd=repo)
