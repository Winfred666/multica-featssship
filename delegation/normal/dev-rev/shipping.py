"""Verify and publish approved work from the prepared worktree."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from time import sleep

from exp_layout import check_pairs
from featssship import bind_direction, check_repo, clean, cli, comment, git, run
from sop import Branch, Option, Parameter, State, Workflow

FINAL_DONE = 'directly and silently end this turn'
COMPLETION_EDGES = (('merge_result', 'done'), ('done', 'amend'), ('amend', 'amending'), ('amending', 'push'))
REVIEW_HTML = 'review.html'


def publish_review_html(context, path):
    """Publish the reviewer's local HTML report as one replaced issue attachment."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValueError(f'Review report is not a local HTML file: {path}')
    with TemporaryDirectory(prefix='.featssship-', dir=Path.cwd()) as directory:
        try:
            shutil.copyfile(source, Path(directory) / REVIEW_HTML)
        except OSError as error:
            raise ValueError(f'Cannot read the local HTML report {source}: {error}') from error
        output = run('multica', 'attachment', 'upload', REVIEW_HTML, '--issue', context['issue_id'],
                     '--replace', '--output', 'json', cwd=directory)
    try:
        row = json.loads(output)
    except json.JSONDecodeError as error:
        raise ValueError('Reviewer HTML publication returned invalid JSON.') from error
    if (not isinstance(row, dict)
            or not row.get('id') or not row.get('markdown_url')
            or row.get('issue_id') != context['issue_id']
            or row.get('filename') != REVIEW_HTML
            or row.get('uploader_type') != 'agent'
            or row.get('uploader_id') != context['binding']['reviewer_id']
            or not isinstance(row.get('artifact_revision'), int) or row['artifact_revision'] < 1):
        raise ValueError('Reviewer HTML publication did not return the expected replaced issue attachment.')
    report = {'id': row['id'], 'url': row['markdown_url'], 'revision': row['artifact_revision']}
    previous = context['state'].get('review_report')
    if previous:
        if (report['id'], report['url']) != (previous.get('id'), previous.get('url')):
            raise ValueError('Replacing the reviewer HTML changed its attachment ID or URL.')
        if report['revision'] <= previous.get('revision', 0):
            raise ValueError('Replacing the reviewer HTML did not advance its artifact revision.')
    context['state']['review_report'] = report
    return report


def approval_options(approve_name, approve, respond, *, approve_params=()):
    return (
        Option(approve_name, 'Approve', approve, params=approve_params),
        Option('rework', 'Rework', respond,
               params=(Parameter('--finding', 'Quick diagnosis and required Developer corrections'),)),
        Option('cancel', 'Cancel', respond,
               params=(Parameter('--reason', 'Concrete cancellation blocker'),)),
    )


def done_owner(context):
    binding = context['binding']
    return {'issue_id': binding['main_issue_id'], 'thread': binding['dispatch_thread'],
            'id': None, 'content': '/note sub-issue DONE'}


def done_view(context):
    state = context['state']
    if context['binding'].get('type') == 'exp':
        note = f"Published {state['variant']} at `{state['integrated']}`."
    else:
        note = final_note(context)
    return {'instruction': note + '\n\nUse amend only to revise this delivery.'}


def completion_nodes(precheck, amend, editor, instructions):
    return (
        Branch('merge_result', 'Publication successful?'),
        State('done', 'Already pushed to the parent branch. Use amend to request corrections.',
              precheck=precheck, view=done_view, owner=done_owner, preview='Published. Request an amendment only for this delivery.'),
        Option('amend', 'Request rework of the delivered change.', amend,
               params=(Parameter('--finding', 'Required corrections to this delivery'),)),
        State('amending', instructions, precheck=precheck, owner=editor),
    )


def reopen(context, issue_id):
    """Restore the same issue branch at its verified publication after cleanup."""
    binding, state = context['binding'], context['state']
    check_repo(Path.cwd(), binding)
    common = Path(git(Path.cwd(), 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    repo = common / 'featsship' / issue_id
    git(common, 'worktree', 'add', '-b', binding['branch'], str(repo), state['integrated'])
    bind_direction(repo, binding)
    return repo


def amended_commit(repo, base, draft):
    """Turn a local commit --amend into a delta from the delivered revision for replay."""
    if git(repo, 'rev-list', '--parents', '-1', draft).split() == [draft, base]:
        return draft
    commit = git(repo, 'commit-tree', draft + '^{tree}', '-p', base,
                 '-m', git(repo, 'log', '-1', '--format=%s', draft))
    git(repo, 'reset', '--keep', commit)
    return commit


def feature_repo(context):
    common = Path(git(Path.cwd(), 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    repo = common / 'featsship' / context['issue_id']
    if not repo.is_dir():
        raise ValueError('The prepared issue feature worktree is missing: ' + str(repo))
    os.chdir(repo)
    return repo


def shared_repo(context):
    repo = feature_repo(context)
    clean(repo)
    check_repo(repo, context['binding'])
    if git(repo, 'branch', '--show-current') != context['binding']['branch']:
        raise ValueError('Use the one feature branch selected by MAIN in this issue folder.')
    return repo


def parent_worktrees(repo, binding):
    ref = 'refs/heads/' + binding['parent_branch']
    paths = [block.splitlines()[0][9:] for block in git(repo, 'worktree', 'list', '--porcelain').split('\n\n')
             if '\nbranch ' + ref + '\n' in '\n' + block + '\n']
    return [Path(path) for path in paths if git(path, 'rev-parse', '--is-inside-work-tree') == 'true']


def final_note(context):
    state, binding = context['state'], context['binding']
    if state.get('cancel_reason'):
        return '/note sub-issue CANCELLED: ' + state['cancel_reason']
    note = '/note sub-issue DONE: ' + state['feature'] + '.'
    source = binding.get('github_issue')
    if source:
        issue = json.loads(run('gh', 'issue', 'view', source, '--json', 'state,title,url'))
        if issue['state'] == 'CLOSED':
            note += f" GitHub issue [{issue['title']}]({issue['url']}) solved and closed."
    return note + '\n\nVerified: `' + binding['test_command'] + '` passed.\n\n' + state['diff'] + ('\n\n' + state['main_restore_warning'] if state.get('main_restore_warning') else '')


def retained_rebase(repo):
    return next((repo / git(repo, 'rev-parse', '--git-path', name)
                 for name in ('rebase-merge', 'rebase-apply')
                 if (repo / git(repo, 'rev-parse', '--git-path', name)).is_dir()), None)


def replay_tree(repo, base, upstream, commit):
    return git(repo, 'merge-tree', '--write-tree', '--merge-base=' + base, upstream, commit).splitlines()[0]


def require_replay(context):
    try:
        replay_tree('.', 'HEAD', 'HEAD', 'HEAD')
    except ValueError as error:
        hint = 'Put Git with `merge-tree --write-tree --merge-base=<commit>` support on the workflow PATH and retry this action.'
        raise context.get('error', ValueError)('git_prerequisite', f'{hint} {error}', hint) from error


def verify_approved_revision(repo, approved, base, upstream, revision):
    if revision == approved:
        return
    parents = git(repo, 'rev-list', '--parents', '-n', '1', revision).split()
    if len(parents) == 2:
        git(repo, 'merge-base', '--is-ancestor', parents[1], upstream)
        if git(repo, 'rev-parse', revision + '^{tree}') == replay_tree(repo, base, parents[1], approved):
            return
    raise ValueError(f'Revision {revision} is not a clean replay of the approved change. Preserve it for review.')


def advance_parent(repo, binding, integrated, previous=None):
    ref = 'refs/heads/' + binding['parent_branch']
    parents = parent_worktrees(repo, binding)
    old = git(repo, 'for-each-ref', '--format=%(objectname)', ref)
    if previous and old not in (previous, integrated):
        raise ValueError('The local parent changed during publication; preserve it and retry against its latest tip.')
    if old == integrated:
        return ''
    warning = ''
    if parents:
        parent = parents[0]
        if retained_rebase(parent) or any((parent / git(parent, 'rev-parse', '--git-path', name)).exists()
                                         for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD')):
            raise ValueError('Main has an interrupted Git operation; preserve it for Reviewer recovery.')
        if git(parent, 'ls-files', '--unmerged'):
            raise ValueError('Preserve local main and its conflicts for recovery.')
        stash = None
        if git(parent, 'status', '--porcelain'):
            git(parent, 'stash', 'push', '--include-untracked', '-m', 'featssship: preserve main working edits')
            stash = git(parent, 'rev-parse', 'refs/stash')
        command = ('reset', '--keep') if previous else ('merge', '--ff-only')
        try:
            git(parent, *command, integrated)
        finally:
            if stash:
                try:
                    git(parent, 'stash', 'apply', '--index', stash)
                except ValueError as error:
                    warning = f'Main edits could not be restored automatically in {parent}; stash {stash} retained. {error}'
                    print(warning, file=sys.stderr)
                else:
                    if git(parent, 'rev-parse', 'refs/stash') == stash:
                        git(parent, 'stash', 'drop', 'stash@{0}')
    else:
        if old and not previous:
            git(repo, 'merge-base', '--is-ancestor', old, integrated)
        git(repo, 'update-ref', ref, integrated, old)
    return warning


def transient_push_failure(error):
    message = str(error).lower()
    if re.search(r'failed to push some refs|rejected|\bhook\b|denied|authentication|protected branch|'
                 r'non-fast-forward|policy violation|(?:http |returned error: )4\d\d\b', message):
        return False
    return bool(re.search(r'could not resolve host|temporary failure in name resolution|failed to connect to|'
                          r'connection (?:reset|refused|timed out)|operation timed out|network is unreachable|'
                          r'empty reply from server|remote end hung up unexpectedly|(?:http |returned error: )50[234]\b',
                          message))


def push_parent(repo, branch, commit, *options, hooks=None):
    ref = 'refs/heads/' + branch
    config = ('-c', 'core.hooksPath=' + str(hooks)) if hooks else ()
    for delay in (1, 2, None):
        try:
            git(repo, *config, 'push', *options, 'origin', commit + ':' + ref)
            return
        except ValueError as error:
            if not transient_push_failure(error):
                raise
            if delay:
                sleep(delay)
            tip = git(repo, 'ls-remote', 'origin', ref).split()
            if tip == [commit, ref]:
                return
            if delay is None or tip != [git(repo, 'rev-parse', commit + '^'), ref]:
                raise


def integrate_approved(repo, context, base, *, prepare=None, check_replay=None, allow_push=True, hooks=None):
    """Replay only the approved delta, advance local main first and verify publication before cleanup."""
    binding, state = context['binding'], context['state']
    branch, approved = binding['parent_branch'], state['commit']

    def fetch():
        git(repo, 'fetch', '--no-recurse-submodules', 'origin', branch)
        return git(repo, 'rev-parse', 'FETCH_HEAD')

    def advance(target, previous=None):
        if warning := advance_parent(repo, binding, target, previous):
            state['main_restore_warning'] = warning

    upstream = fetch()
    checkpoint = state.get('integrated')
    commit = checkpoint or approved
    verify_approved_revision(repo, approved, base, upstream, commit)
    published = not git(repo, 'rev-list', '-1', upstream + '..' + commit)
    local = git(repo, 'for-each-ref', '--format=%(objectname)', 'refs/heads/' + branch)
    previous = None
    if local and git(repo, 'rev-list', '-1', upstream + '..' + local):
        if local not in (checkpoint, state.get('replacing')):
            raise ValueError(f'Local {branch} has unpublished work. Reconcile it with origin/{branch} and retry.')
        if local != checkpoint:
            verify_approved_revision(repo, approved, base, upstream, local)
        previous = local

    if prepare:
        prepare(upstream, published)
    if not published and not allow_push:
        if previous:
            advance(upstream, previous)
        state.pop('integrated', None)
        return None
    if not published:
        if upstream == base:
            commit = approved
        elif git(repo, 'rev-parse', commit + '^') != upstream:
            try:
                tree = replay_tree(repo, base, upstream, approved)
            except ValueError:
                if check_replay:
                    git(repo, 'rebase', '--onto', upstream, git(repo, 'rev-parse', 'HEAD^'))
                raise
            message = git(repo, 'log', '-1', '--format=%B', approved)
            commit = git(repo, 'commit-tree', tree, '-p', upstream, '-m', message)
        original = check_replay(upstream, commit) if check_replay else None
        if context['phase'] != 'review' or commit != approved:
            check_pairs(repo, commit)
        if previous and previous != commit:
            state['replacing'] = previous
        state['integrated'] = commit
        try:
            context['save_state']()
        except Exception:
            if original and original != commit and git(repo, 'rev-parse', 'HEAD') == commit:
                git(repo, 'reset', '--keep', original)
            raise
        advance(commit, previous)
        state.pop('replacing', None)
        local = commit
        try:
            push_parent(repo, branch, commit, '--no-recurse-submodules', hooks=hooks)
        except ValueError as error:
            raise ValueError(f'Push to {branch} failed.\n{error}') from error
        upstream = fetch()
        git(repo, 'merge-base', '--is-ancestor', commit, upstream)
    if commit != upstream and replay_tree(repo, base, upstream, approved) != git(repo, 'rev-parse', upstream + '^{tree}'):
        raise ValueError(f'Current {branch} no longer contains the approved changes.')
    if local != upstream:
        advance(upstream)
    return commit


def finish(context, integrated=None):
    """Release the owned worktree after verified publication or cancellation."""
    repo, binding, state = shared_repo(context), context['binding'], context['state']
    common = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    if repo.resolve() != (common / 'featsship' / context['issue_id']).resolve():
        raise ValueError('Finish from this issue’s prepared feature worktree.')
    cancelled = state.get('cancel_reason')
    if not cancelled and (lease := state.get('remote_lease')):
        ref = 'refs/heads/' + binding['branch']
        if git(repo, 'ls-remote', 'origin', ref):
            git(repo, 'push', '--force-with-lease=' + ref + ':' + lease, 'origin', ':' + ref)
        state.pop('remote_lease')
    os.chdir(common)
    run('git', '--git-dir', str(common), 'worktree', 'remove', str(repo))
    run('git', '--git-dir', str(common), 'branch', '-D', binding['branch'])
    if not cancelled:
        state['integrated'] = integrated
        state.pop('amend_draft', None)
        state.pop('amend_base', None)
    if cancelled:
        comment(binding['main_issue_id'], final_note(context), binding['dispatch_thread'])
    cli('issue', 'metadata', 'delete', context['issue_id'], '--key', 'git_base_commit')
    if context['issue']['metadata'].get('git_remote_branch'):
        cli('issue', 'metadata', 'delete', context['issue_id'], '--key', 'git_remote_branch')
    cli('issue', 'status', context['issue_id'], 'cancelled' if cancelled else 'done')
    if not cancelled:
        context['pending_delivery_thread'] = binding['dispatch_thread']
    return completion_result(cancelled)


def completion_result(cancelled):
    return {'phase': Workflow.FINISHED if cancelled else 'done',
            'this_round_reply_guidance': FINAL_DONE}
