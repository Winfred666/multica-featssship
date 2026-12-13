"""Coordinator actions. Run from the target root using the pinned installation."""
import json
from pathlib import Path
import re
import subprocess
import sys

from environment import git, prepare_environment
from forms import HERE, check_target, strings
from native import Run, encode, form, orca, require


def sha(repo='.'):
    return git(repo, 'rev-parse', 'HEAD')


def clean(repo):
    require(not git(repo, 'status', '--porcelain'), 'Preserve staged, unstaged and untracked changes')
    for name in ('rebase-merge', 'rebase-apply', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'sequencer'):
        require(not (Path(repo) / git(repo, 'rev-parse', '--git-path', name)).exists(),
                'Preserve interrupted Git operation: ' + name)


def contains(tip, commit):
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', commit, tip])
    require(result.returncode in (0, 1), 'Cannot verify ancestry')
    return result.returncode == 0


def upstream(parent):
    ref = 'origin/' + parent
    git('.', 'fetch', 'origin', 'refs/heads/' + parent + ':refs/remotes/' + ref)
    return git('.', 'rev-parse', ref)


def remote(ref):
    return (git('.', 'ls-remote', 'origin', ref).split() or [''])[0]


def lease(ref, previous, revision):
    live = remote(ref)
    if live != revision:
        require(live == previous, 'Remote feature lease changed')
        git('.', 'push', '--force-with-lease=' + ref + ':' + previous, 'origin', revision + ':' + ref)


def changed(commit):
    return set(git('.', 'diff', '--no-renames', '--name-only', '-z', commit + '^', commit).rstrip('\0').split('\0')) - {''}


def check_delta(item, commit):
    require(len(git('.', 'rev-list', '--parents', '-1', commit).split()) == 2, 'Require one non-merge commit')
    require(git('.', 'show', '-s', '--format=%s', commit) == item['title'], 'Commit subject must match the confirmed title')
    paths = changed(commit)
    require(paths and all(any(Path(path).is_relative_to(p) for p in item['scope']) for path in paths),
            'Empty change or changes outside scope')
    if item.get('amends'):
        require(paths <= changed(item['amends']), 'Amendment exceeds shipped feature')
    git('.', 'diff', '--check', commit + '^', commit)


def replay(repo, approved, base):
    head = sha(repo)
    require(len(git(repo, 'rev-list', '--parents', '-1', head).split()) == 2, 'Not a single-parent feature')
    if head != approved:
        parent = git(repo, 'rev-parse', head + '^')
        require(contains(base, parent), 'Unrelated branch history')
        expected = git(repo, 'merge-tree', '--write-tree', '--merge-base=' + approved + '^', parent, approved)
        require(git(repo, 'rev-parse', head + '^{tree}') == expected.splitlines()[0],
                'Source changed: resubmit and renew approvals')
    if git(repo, 'rev-parse', head + '^') != base:
        git(repo, 'rebase', '--onto', base, head + '^', '--empty=stop')
        head = sha(repo)
        expected = git(repo, 'merge-tree', '--write-tree', '--merge-base=' + approved + '^', base, approved)
        require(git(repo, 'rev-parse', head + '^{tree}') == expected.splitlines()[0],
                'Replay differs: resubmit and renew approvals')
    return head


def trees():
    result = orca('worktree', 'list', '--repo', 'path:' + str(Path.cwd()))
    require(not result['truncated'], 'Inspect full worktree list')
    return result['worktrees']


def owned(branch, owner):
    matches = [w for w in trees() if w['branch'] == 'refs/heads/' + branch or w['comment'] == owner]
    if matches:
        row, = matches
        require(row['comment'] == owner and row['branch'] == 'refs/heads/' + branch
                and not row['isMainWorktree'], 'Workspace ownership mismatch')
        return row


def resource(item, phase, path, revision):
    command = item.get('resources', {}).get(phase)
    if command:
        subprocess.run([*command, str(path), revision], cwd=path, check=True)


def test(item, path, revision):
    check_delta(item, revision)
    resource(item, 'check', path, revision)
    subprocess.run(item['test'], cwd=path, shell=True, check=True)
    clean(path)
    require(sha(path) == revision, 'Checks changed HEAD')


def context(run, batch, name):
    config = json.loads((HERE / 'install.json').read_text())
    check_target(config)
    spec = run.confirmed(batch)
    require(spec['kind'] == 'batch' and spec['installation'] == HERE.name, 'Use the original pinned installation')
    item, = [i for i in spec['items'] if i['name'] == name]
    return config['parent'], item


def feature(run, task):
    spec = form(run.tasks[task])
    parent, item = context(run, spec['batch'], spec['name'])
    row = owned(item['branch'], spec['owner'])
    require(row and row['id'] == spec['workspace'] and row['instanceId'] == spec['instance'], 'Wrong worktree')
    return parent, item, Path(row['path']), spec


def related(run, batch, name):
    for t in run.tasks.values():
        if not (t['task_title'] or '').startswith('orca-featssship '):
            continue
        data = form(t)
        if data.get('batch') == batch and data.get('name') == name:
            yield t, data


def develop(run, batch, name, after=None):
    parent, item = context(run, batch, name)
    owner = f'orca-featssship {batch}/{name}'
    title = owner + ' develop' + (' after ' + after if after else '')
    prior = list(related(run, batch, name))
    for t, data in prior:
        if t['task_title'] == title:
            return run.start(t, data['workspace'], item['developer'])
    require(bool(after) == bool(prior), 'Resume the existing dispatch')
    deps = [batch]
    base = upstream(parent)
    for other in item['needs']:
        published, = [t for t, d in related(run, batch, other) if d['kind'] == 'land' and t['status'] == 'completed']
        require(contains(base, json.loads(published['result'])['published']), 'Dependency not on parent')
        deps.append(published['id'])
    for commit in item.get('evidence', {}).values():
        require(contains(base, commit), 'Prerequisite no longer published')
    if item.get('amends'):
        require(re.fullmatch('[0-9a-f]{40}', item['amends']) and contains(base, item['amends']), 'Not shipped')
    branch = item['branch']
    ref = 'refs/heads/' + branch
    row = owned(branch, owner)
    if not row:
        require(not prior and not remote(ref) and not git('.', 'for-each-ref', '--format=%(refname)', ref),
                'Branch claimed or already closed')
        orca('worktree', 'create', '--name', name + '-' + batch, '--branch', branch, '--comment', owner,
             '--parent-worktree', 'path:' + str(Path.cwd()), '--base-branch', 'origin/' + parent, '--setup', 'skip')
        row = owned(branch, owner)
    path = Path(row['path'])
    previous = base
    if after:
        require(all(t['status'] in ('completed', 'failed') for t, _ in prior)
                and not any(d['kind'] in ('cancel', 'land') and t['status'] == 'completed' for t, d in prior),
                'Resolve open work first; never reopen a closed feature')
        old = form(run.tasks[after])
        require(old['kind'] in ('review', 'recovery', 'correction') and old['instance'] == row['instanceId']
                and run.tasks[after]['status'] == 'completed', 'Require correction request on this feature')
        if old['kind'] == 'correction':
            result = json.loads(run.tasks[after]['result'])
            require(result['decision'] == 'rework ' + old['revision'], 'No correction decision')
        else:
            _, result = run.report(after, old['kind'], item['reviewer'], row['id'])
            require(result['verdict'] == 'REJECT' and result['revision'] == old['revision'], 'No rework requested')
        previous = old['revision']
        deps.append(after)
    else:
        clean(path)
        require(sha(path) == base, 'Worktree is not at the published base')
        if item['type'] != 'exp':
            prepare_environment(Path.cwd(), path)
            resource(item, 'prepare', path, base)
            if item['manual'] and item['type'] == 'dev':
                lease(ref, '', base)
    spec = dict(kind='develop', batch=batch, name=name, owner=owner, workspace=row['id'], instance=row['instanceId'],
                base=base, previous=previous, request=item, skill=str(HERE / 'SKILL.md'),
                instruction='Read skill. Implement and test only the request here. Commit once using request.title; amend corrections. '
                            'No push. Return only JSON in worker_done body: revision (full HEAD), summary, tests. '
                            'For exp also pipeline and visual (committed filenames).')
    if after:
        spec['corrections'] = result
    task = run.task(title, spec, deps)
    return run.start(task, row['id'], item['developer'])


def review(run, dev):
    parent, item, path, spec = feature(run, dev)
    existing = [t for t, d in related(run, spec['batch'], spec['name'])
                if d['kind'] in ('review', 'evaluate') and d['developer'] == dev]
    if existing:
        task, = existing
        if item['type'] == 'exp':
            return dict(task=task['id'])
        return run.start(task, spec['workspace'], item['reviewer'])
    dispatch, submission = run.report(dev, 'develop', item['developer'], spec['workspace'])
    revision = submission['revision']
    clean(path)
    require(sha(path) == revision and git(path, 'rev-parse', 'HEAD^') == spec['base']
            and strings([submission['summary'], submission['tests']]), 'Submit one tested commit on the assigned base')
    check_delta(item, revision)
    if item['type'] == 'exp':
        from score import candidate
        return candidate(run, dev, item, spec, submission)
    test(item, path, revision)
    if item['manual'] and item['type'] == 'dev':
        lease('refs/heads/' + item['branch'], spec['previous'], revision)
    data = spec | dict(kind='review', developer=dev, revision=revision, submitted_by=dispatch['id'],
                       instruction='Independent read-only review of HEAD^..HEAD. Read skill. Run required tests yourself. '
                                   'Answer every question in order. No edits or push. Return only JSON in worker_done body: '
                                   'revision, verdict (APPROVE or REJECT), answers (string array), tests (string).')
    task = run.task(spec['owner'] + ' review ' + dev, data, [dev])
    return run.start(task, spec['workspace'], item['reviewer'])


def approval(run, review):
    spec = form(run.tasks[review])
    parent, item = context(run, spec['batch'], spec['name'])
    require(item['type'] != 'exp', 'Experiments cannot integrate')
    dev = spec['developer']
    author, submission = run.report(dev, 'develop', item['developer'], spec['workspace'])
    reviewer, result = run.report(review, 'review', item['reviewer'], spec['workspace'])
    require(all(author[k] != reviewer[k] for k in ('id', 'assigneeHandle', 'processIncarnation')), 'Self-review')
    require(author['id'] == spec['submitted_by'] and json.loads(run.tasks[review]['deps']) == [dev]
            and result['revision'] == submission['revision'] == spec['revision'], 'Stale review')
    require(result['verdict'] == 'APPROVE' and strings(result['answers'])
            and len(result['answers']) == len(item['questions']) and strings([result['tests']]),
            'Require affirmative review, all answers and tests')
    return spec, item, reviewer['id']


def correction(run, key, evidence=None):
    _, item, _, spec = feature(run, key)
    require(spec['kind'] in ('land', 'recovery'), 'Need integration gate or ambiguous conflict')
    if spec['kind'] == 'recovery':
        _, result = run.report(key, 'recovery', item['reviewer'], spec['workspace'])
        require(result['verdict'] == 'INTENT', 'No unresolved intent')
    task = run.task(spec['owner'] + ' correction ' + key, spec | dict(kind='correction'))
    revision = spec['revision']
    if not evidence:
        return run.gate(task, 'Which behavior should Developer implement? ' + revision)
    decision = run.decision(task, 'rework ' + revision, evidence)
    if spec['kind'] == 'land':
        run.finish(run.tasks[key], decision, 'failed')
    return run.finish(task, decision)


def recover(run, key, problem):
    _, item, path, spec = feature(run, key)
    require(item['type'] != 'exp' and problem.strip(), 'Describe the Git failure')
    source = run.tasks[key]
    if spec['kind'] == 'land':
        run.finish(source, dict(stopped=problem), 'failed')
    else:
        require(source['status'] == 'completed', 'Settle the worker first')
    revision = spec.get('revision', sha(path))
    data = spec | dict(kind='recovery', revision=revision, problem=problem,
                       instruction='Read-only diagnosis. Preserve Git operations. Return worker_done JSON: '
                                   'revision, verdict RETRY (unchanged) or REJECT (Developer corrections) or '
                                   'INTENT (human choice), findings. No edits or push.')
    task = run.task(spec['owner'] + ' recovery ' + key, data, [spec.get('review', key)])
    return run.start(task, spec['workspace'], item['reviewer'])


def gate(run, review, recovery=None):
    spec, item, receipt = approval(run, review)
    require(item['type'] == 'dev', 'Research stops at review')
    _, _, path, _ = feature(run, review)
    clean(path)
    require(sha(path) == spec['revision'], 'HEAD changed since review')
    deps = [review]
    if recovery:
        _, decision = run.report(recovery, 'recovery', item['reviewer'], spec['workspace'])
        require(decision['verdict'] == 'RETRY' and decision['revision'] == spec['revision'], 'Not retryable')
        deps.append(recovery)
    task = run.task(spec['owner'] + ' integrate ' + ' '.join(deps),
                    spec | dict(kind='land', review=review, approved_by=receipt), deps)
    who = 'Human' if item['manual'] else 'Coordinator after verifying review'
    decision = run.gate(task, who + ': integrate ' + spec['revision'] + '?')
    return dict(task=task['id'], gate=decision['id'], manual=item['manual'], revision=spec['revision'])


def land(run, key, human=None):
    task = run.tasks[key]
    if task['status'] == 'completed':
        return cleanup(run, key)
    parent, item, path, data = feature(run, key)
    spec, _, receipt = approval(run, data['review'])
    approved = spec['revision']
    require(item['type'] == 'dev' and task['status'] != 'failed', 'No integration')
    require(data['kind'] == 'land' and data['approved_by'] == receipt and data['revision'] == approved, 'Wrong gate')
    require(bool(human) == item['manual'], 'Need the configured decision for this revision')
    run.decision(task, 'integrate ' + approved, human or receipt)
    clean(path)
    base = upstream(parent)
    ref = 'refs/heads/' + item['branch']
    if item['manual'] and item['type'] == 'dev':
        require(remote(ref) == approved, 'Manual submission changed')
    head = sha(path)
    if contains(base, head):
        if head != approved:
            require(replay(path, approved, git(path, 'rev-parse', head + '^')) == head, 'Not the published replay')
    else:
        require(not contains(base, approved), 'Already integrated; inspect divergent feature')
        clean('.')
        require(contains(base, sha()), 'Preserve local parent commits')
        head = replay(path, approved, base)
        test(item, path, head)
        git(path, 'push', 'origin', head + ':refs/heads/' + parent)
        base = upstream(parent)
        require(contains(base, head), 'Publication unconfirmed')
    run.finish(task, dict(published=head))
    return cleanup(Run(), key)


def cleanup(run, key):
    task = run.tasks[key]
    data = form(task)
    parent, item = context(run, data['batch'], data['name'])
    require(task['status'] == 'completed' and data['kind'] == 'land', 'Not integrated')
    head = json.loads(task['result'])['published']
    base = upstream(parent)
    require(contains(base, head), 'Publication not on origin')
    clean('.')
    require(contains(base, sha()), 'Preserve local commits on parent')
    git('.', 'merge', '--ff-only', '--no-overwrite-ignore', base)
    remove(data, item, head)
    return dict(published=head, branch=item['branch'], closed=True)


def remove(data, item, head):
    branch = item['branch']
    ref = 'refs/heads/' + branch
    row = owned(branch, data['owner'])
    if row:
        require(row['instanceId'] == data['instance'], 'Replaced workspace')
        path = Path(row['path'])
        clean(path)
        require(sha(path) == head, 'Preserve unexpected commits')
        resource(item, 'cleanup', path, head)
        clean(path)
        for entry in git(path, 'ls-files', '-z', '--others', '--ignored', '--exclude-standard', '--directory').split('\0'):
            if entry and entry.rstrip('/') != 'node_modules':
                link = path / entry
                require(entry.startswith('.env') and link.is_symlink() and
                        link.resolve() == (Path.cwd() / entry).resolve(), 'Preserve ignored files before cleanup: ' + entry)
        if item['manual'] and item['type'] == 'dev':
            lease(ref, data['revision'], '')
        orca('worktree', 'rm', '--worktree', 'id:' + row['id'])
    if git('.', 'for-each-ref', '--format=%(refname)', ref):
        require('branch ' + ref + '\n' not in git('.', 'worktree', 'list', '--porcelain') + '\n', 'Still checked out')
        git('.', 'update-ref', '-d', ref, head)
    require(not owned(branch, data['owner']) and not remote(ref), 'Cleanup incomplete')


def conclude(run, key):
    from score import numeric_score
    task = run.tasks[key]
    data = form(task)
    parent, item = context(run, data['batch'], data['name'])
    dev = data['developer']
    _, _, path, spec = feature(run, dev)
    revision = data['revision']
    require(sha(path) == revision, 'Candidate changed')
    if item['type'] == 'research':
        approval(run, key)
        result = dict(revision=revision, review=json.loads(json.loads(task['result'])['body']))
    else:
        require(item['type'] == 'exp' and task['status'] == 'completed' and data['kind'] == 'evaluate',
                'Need isolated evaluation')
        author, submission = run.report(dev, 'develop', item['developer'], spec['workspace'])
        reviewer, result = run.report(key, 'evaluate', item['reviewer'], item['evaluation']['workspace'])
        host = item['evaluation']['host']
        scope = reviewer['hostScope']
        require(host != 'local' and scope['kind'] != 'local' and scope['hostId'] == host
                and orca('status', environment=host)['runtime']['runtimeId'] == data['reviewer_runtime']
                == item['evaluation']['runtime'] != data['developer_runtime']
                and reviewer['assigneeHandle'] != author['assigneeHandle'] and revision == submission['revision'],
                'Require independent private Reviewer on the approved host')
        require(set(result) == {'score', 'review'} and strings([result['review']]), 'Score and review only')
        numeric_score(encode(dict(score=result['score'])))
    archive('research/' + key, revision)
    remove(spec | dict(revision=revision), item, revision)
    return result


def archive(tag, head):
    if not git('.', 'tag', '--list', tag):
        git('.', 'tag', tag, head)
    require(git('.', 'rev-parse', tag) == head, 'Archive tag changed')


def cancel(run, key, evidence=None):
    spec = form(run.tasks[key])
    _, item = context(run, spec['batch'], spec['name'])
    require(all(t['status'] not in ('dispatched', 'ready', 'blocked') and
                not (d['kind'] == 'land' and t['status'] == 'completed')
                for t, d in related(run, spec['batch'], spec['name']) if d['kind'] != 'cancel'),
            'Stop and settle workers and open tasks first')
    title = spec['owner'] + ' cancel'
    existing = [t for t in run.tasks.values() if t['task_title'] == title]
    if existing:
        task, = existing
        data = form(task)
        require(data['source'] == key, 'Resume with original cancellation task')
        if task['status'] == 'completed':
            return json.loads(task['result'])
        head = data['head']
    else:
        _, _, path, _ = feature(run, key)
        clean(path)
        head = sha(path)
        task = run.task(title, spec | dict(kind='cancel', head=head, source=key))
    if evidence is None:
        return run.gate(task, 'Cancel and archive this exact HEAD without integration? ' + head)
    decision = run.decision(task, 'cancel ' + head, evidence)
    if head != spec['base']:
        archive('cancelled/' + key, head)
    remove(spec | dict(revision=spec.get('revision', spec['previous'])), item, head)
    return run.finish(task, decision)


if __name__ == '__main__':
    command, *args = sys.argv[1:]
    actions = {f.__name__: f for f in (develop, review, gate, land, cleanup, recover, cancel, conclude, correction)}
    print(encode(actions[command](Run(), *args)))
