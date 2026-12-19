"""Retire the saved Install/MAIN pair without loading project settings."""
import json
import os
from pathlib import Path
import shutil

from featssship import active_pair, cli, config_ref, git, lock_installation


def closed(issue):
    return bool(issue.get('duplicate_of')) or issue['status'] == 'cancelled' or issue.get('status_category') == 'closed'


def inactive(issue, state):
    if closed(issue) or state.get('successors') or state.get('status') == 'retired':
        return True
    if not issue.get('project_id'):
        return bool(state.get('main_issue_id')) or state.get('status') == 'finished'
    if state.get('status') != 'finished':
        return False
    if state.get('target'):
        record = active_pair(Path(state['target']), issue['project_id'])
        if record.is_file() and json.loads(record.read_text())['install'] != issue['id']:
            return True
    try:
        return bool(state.get('main_issue_id')) and closed(cli('issue', 'get', state['main_issue_id']))
    except ValueError:
        return False


def view(context):
    state = context['state']
    if not state.get('target'):
        return {'instruction': 'Legacy Install: supply remove --state with the original workdir and main_issue_id as JSON.'}
    if state.get('status') in ('edit', 'outer_decide') and not state.get('main_issue_id'):
        state['cancelled_draft'] = True
    return {'instruction': f"Install {context['issue_id']}, MAIN {state.get('main_issue_id') or 'not created'}. "
            f"Remove the entire managed checkout {state['target']} including hooks and worktrees. "
            'Run remove only on the original installer host. A replacement pair keeps its checkout.'}


def linked_main(issue, state, legacy):
    identifier = legacy.get('main_issue_id') or state.get('main_issue_id')
    if not identifier and state.get('cancelled_draft'):
        return None
    if not identifier or identifier == issue['id']:
        raise ValueError('Missing or invalid linked MAIN ID.')
    main = cli('issue', 'get', identifier)
    owner = (config_ref(main) or {}).get('issue_id')
    if (main['id'] != identifier or main['workspace_id'] != issue['workspace_id']
            or (issue.get('project_id') and main.get('project_id') and main['project_id'] != issue['project_id'])
            or ((legacy or owner) and owner != issue['id'])):
        raise ValueError('MAIN does not belong to this Install issue.')
    return main


def binding(repo, issue, state):
    directory = repo / '.multica/featssship'
    if directory.resolve() != directory:
        raise ValueError('Refusing a linked installation directory.')
    records = [path for path in directory.glob('*.json') if not path.name.endswith('.draft.json')]
    if not records:
        legacy = list((repo / '.agents/skills').glob('multica-featssship-*/installation.json'))
        if len(legacy) == 1 and legacy[0].resolve() == legacy[0] and not state.get('successors'):
            owner = json.loads(legacy[0].read_text())
            if (owner.get('installation_issue_id') == issue['id'] and state.get('main_issue_id')
                    and owner.get('root_issue_id') == state['main_issue_id']):
                return None, None
        raise ValueError('Cannot verify checkout ownership for this Install and MAIN. Preserve the checkout.')
    if len(records) != 1 or records[0].is_symlink():
        raise ValueError('The checkout is shared with another installation.')
    path, = records
    pair = json.loads(path.read_text())
    if pair['target'] != str(repo) or not pair['install'] or not pair['main']:
        raise ValueError('The active pair does not identify this checkout.')
    return path.stem, pair


def worktrees(repo):
    fields = git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0')
    return {Path(field.removeprefix('worktree ')) for field in fields if field.startswith('worktree ')}


def check_worktrees(repo):
    common = repo / '.git'
    if (common.is_symlink() or not common.is_dir() or
            git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir') != str(common)):
        raise ValueError('The saved checkout must own its Git directory.')
    for tree in worktrees(repo) - {repo}:
        if tree.parent != common / 'featsship' or tree.resolve() != tree:
            raise ValueError(f'Preserve the unrelated Git worktree before uninstalling: {tree}')


def release_source(repo, saved):
    if not saved.get('source'):
        return
    source = Path(saved['source'])
    record = active_pair(repo, saved['project'])
    scratch = record.with_suffix('.merge')
    if (source / '.git').exists() and scratch in worktrees(source):
        git(source, 'worktree', 'remove', str(scratch))
        if scratch in worktrees(source):
            raise ValueError('The installer merge worktree is still registered.')
    link = active_pair(source, saved['project'])
    if link.is_symlink() and link.parent / link.readlink() == record:
        link.unlink()
        if link.is_symlink():
            raise ValueError('The installation link still exists in the source checkout.')


def identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [info.st_dev, info.st_ino]


def detach(context, repo, staged):
    state, issue = context['state'], context['issue']
    project, pair = binding(repo, issue, state)
    if pair and (pair['install'], pair['main']) != (issue['id'], state.get('main_issue_id')):
        if pair['install'] == issue['id'] or pair['main'] == state.get('main_issue_id') or identity(staged):
            raise ValueError('The active pair conflicts with the saved installation.')
        return False
    saved = state.get('removal')
    if (saved and (saved.get('removed') or identity(repo) != saved['identity'])) or identity(staged):
        raise ValueError('The checkout changed during removal. Preserve both paths.')
    with lock_installation(repo, project or issue.get('project_id') or issue['id'], switching=True):
        if binding(repo, issue, state) != (project, pair):
            raise ValueError('The active pair changed during removal.')
        check_worktrees(repo)
        state['removal'] = dict(identity=identity(repo), project=project, source=pair and pair.get('source'))
        context['save_state']()
        if Path.cwd().is_relative_to(repo):
            os.chdir(repo.parent)
        repo.rename(staged)
    return True


def cleanup(context):
    state = context['state']
    repo = Path(state['target'])
    if not repo.is_absolute() or repo.resolve() != repo or repo == Path.home() or not repo.parent.is_dir():
        raise ValueError('Check the saved absolute checkout path on the original installer host.')
    staged = repo.with_name('.' + repo.name + '.uninstall-' + context['issue']['id'])
    location = dict(host=os.uname().nodename, parent=identity(repo.parent))
    pending = state.get('removal', {}).get('deleting')
    if pending and pending != location:
        raise ValueError('Retry on the original installer host with the original checkout parent.')
    if identity(repo) and not detach(context, repo, staged):
        return 'The replacement installation retains the shared checkout.'
    saved = state.get('removal', {})
    if staged_id := identity(staged):
        if saved.get('removed') or staged_id != saved.get('identity'):
            raise ValueError('The pending removal is not this installation.')
        release_source(repo, saved)
        saved['deleting'] = location
        context['save_state']()
        shutil.rmtree(staged)
    elif not saved.get('removed') and pending != location:
        raise ValueError('No verified removal for this checkout. Retry on the original installer host.')
    if identity(repo) or identity(staged):
        raise ValueError('Checkout removal is incomplete. Retry remove.')
    if not saved.get('removed'):
        saved.pop('deleting', None)
        saved['removed'] = True
        context['save_state']()
    return 'The managed checkout, hooks and worktrees are absent.'


def remove(args, context):
    """```dot
    digraph remove { pair -> lock -> verify -> checkpoint -> rename -> release_source -> deleting -> delete -> removed -> MAIN -> Install; }
    ```"""
    state, issue = context['state'], context['issue']
    legacy = json.loads(args.state) if args.state else {}
    if legacy and (state.get('target') or state.get('main_issue_id')):
        if legacy['workdir'] != state.get('target') or legacy['main_issue_id'] != state.get('main_issue_id'):
            raise ValueError('Do not override saved installation state.')
        legacy = {}
    main = linked_main(issue, state, legacy)
    if legacy:
        if not Path(legacy['workdir']).is_dir():
            raise ValueError('Locate the original legacy checkout before removing it.')
        state.update(target=legacy['workdir'], main_issue_id=main['id'])
    result = cleanup(context)
    for row in (main, issue):
        if row and row['status'] != 'done':
            cli('issue', 'status', row['id'], 'done', '--no-start')
        if row and cli('issue', 'get', row['id'])['status'] != 'done':
            raise ValueError(f"Issue {row['id']} is not done. Retry remove.")
    return {'instruction': result + ' Retirement complete.'}
