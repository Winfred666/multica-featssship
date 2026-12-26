"""Disposable native-CLI fixture; never calls a workspace server."""
import fcntl
import json
import os
from pathlib import Path
import socket
import sys
import uuid


def main():
    path = Path(os.environ['FEATSSSHIP_FAKE_DB'])
    db = json.loads(path.read_text())
    args = sys.argv[1:]
    def option(name, default=None):
        return args[args.index('--' + name) + 1] if '--' + name in args else default
    def text(name):
        if '--' + name + '-stdin' in args:
            return sys.stdin.read()
        if option(name + '-file'):
            return Path(option(name + '-file')).read_text()
        return option(name, '')
    def new():
        return str(uuid.uuid4())
    db['calls'].append(args)
    if args[:2] == ['agent', 'get']:
        result = db['agents'][args[2]]
    elif args[:3] == ['agent', 'mcp', 'list']:
        result = []
    elif args[:2] == ['agent', 'update']:
        result = db['agents'][args[2]]
        result['mcp_config'] = json.loads(text('mcp-config'))
    elif args[:2] == ['agent', 'create']:
        result = {'id': new(), 'name': option('name'), 'runtime_id': option('runtime-id'),
                  'workspace_id': db['workspace_id'], 'instructions': option('instructions'),
                  'model': option('model', ''), 'thinking_level': option('thinking-level', '')}
        if '--mcp-config-stdin' in args:
            result['mcp_config'] = json.loads(text('mcp-config'))
        db['agents'][result['id']] = result
    elif args[:2] == ['project', 'create']:
        result = {'id': new(), 'workspace_id': db['workspace_id'], 'title': option('title'), 'description': '', 'repository': option('repo')}
        db['projects'][result['id']] = result
    elif args[:2] == ['project', 'get']:
        result = db['projects'][args[2]]
    elif args[:2] == ['project', 'update']:
        result = db['projects'][args[2]]
        result['description'] = option('description')
    elif args[:2] == ['attachment', 'download']:
        row = db['attachments'][args[2]]
        destination = Path(option('output-dir')) / row['filename']
        destination.write_text(row['data'])
        result = {'path': str(destination)}
    elif args[:2] == ['attachment', 'get']:
        result = db['attachments'][args[2]]
    elif args[:2] == ['attachment', 'upload']:
        if os.environ.get('FEATSSSHIP_FAIL_UPLOAD'):
            raise ValueError('Interrupted before attachment publication')
        file = Path(args[2])
        issue_id = option('issue')
        replace = '--replace' in args
        key = option('artifact-key') or ''
        existing = None
        if issue_id and replace:
            existing = next((row for row in db.setdefault('attachments', {}).values()
                             if row.get('issue_id') == issue_id and row.get('filename') == file.name
                             and row.get('artifact_revision')), None)
        if existing is not None:
            if key and existing.get('artifact_key') == key:
                result = existing
            else:
                result = dict(existing, data=file.read_text(), created_at=new(),
                              uploader_type='agent', uploader_id=os.environ.get('MULTICA_AGENT_ID', ''),
                              artifact_revision=existing['artifact_revision'] + 1)
                if key:
                    result['artifact_key'] = key
                else:
                    result.pop('artifact_key', None)
                db['attachments'][result['id']] = result
                issue = db['issues'].get(issue_id)
                if issue is not None and not file.name.endswith('-state.html'):
                    rows = issue.setdefault('attachments', [])
                    issue['attachments'] = [result if row.get('id') == result['id'] else row for row in rows]
        else:
            attachment_id = option('attachment-id') or new()
            result = {'id': attachment_id, 'filename': file.name, 'data': file.read_text(),
                      'markdown_url': 'http://fixture.invalid/attachments/' + attachment_id + '/download',
                      'created_at': new(),
                      'content_type': 'text/html; charset=utf-8' if file.suffix.lower() in ('.html', '.htm')
                      else 'application/octet-stream', 'size_bytes': len(file.read_bytes())}
            if issue_id:
                result.update(issue_id=issue_id, uploader_type='agent',
                              uploader_id=os.environ.get('MULTICA_AGENT_ID', ''))
            if replace:
                result['artifact_revision'] = 1
                if key:
                    result['artifact_key'] = key
            db.setdefault('attachments', {})[result['id']] = result
            if issue_id and not file.name.endswith('-state.html'):
                issue = db['issues'].get(issue_id)
                if issue is not None:
                    issue.setdefault('attachments', []).append(result)
    elif args[:2] == ['issue', 'runs'] and args[3] == '--active':
        result = db.get('active_runs', {}).get(args[2], [])
    elif args[:2] == ['issue', 'get']:
        result = db['issues'][args[2]]
    elif args[:2] == ['issue', 'timeline']:
        result = db.get('timeline', {}).get(args[2], [])
    elif args[:2] == ['issue', 'children']:
        children = [row for row in db['issues'].values() if row.get('parent_issue_id') == args[2]]
        result = {'unstaged': children, 'total': len(children), 'stages': []}
    elif args[:2] == ['label', 'list']:
        result = db.setdefault('labels', [{'id': name, 'name': name} for name in ('dev', 'manual')])
    elif args[:2] == ['label', 'create']:
        result = {'id': new(), 'name': option('name')}
        db.setdefault('labels', []).append(result)
    elif args[:3] == ['issue', 'label', 'list']:
        result = db['issues'][args[3]]['labels']
    elif args[:3] == ['issue', 'wakeup', 'create']:
        result = {'id': new(), 'enabled': True, 'event': option('event'), 'mode': option('mode'),
                  'agent_id': option('agent-id'), 'instruction': option('instruction'), 'parent': option('parent')}
        db.setdefault('wakeups', {})[result['id']] = result
    elif args[:3] == ['issue', 'wakeup', 'delete']:
        result = db['wakeups'].pop(args[4])
    elif args[:3] == ['issue', 'label', 'add']:
        result = db['issues'][args[3]]
        label = next(row for row in db['labels'] if row['id'] == args[4])
        if label not in result['labels']:
            result['labels'].append(label)
    elif args[:2] == ['issue', 'assign']:
        result = db['issues'][args[2]]
        result['assignee_id'] = option('to-id')
    elif args[:3] == ['issue', 'subscriber', 'add']:
        users = db.setdefault('subscribers', {}).setdefault(args[3], [])
        if option('user') not in users:
            users.append(option('user'))
        result = {'ok': True}
    elif args[:2] == ['issue', 'metadata']:
        if args[2] == 'set' and os.environ.get('FEATSSSHIP_FAIL_KEY') == option('key'):
            writes = sum(call[:3] == args[:3] and call[4:6] == args[4:6] for call in db['calls'])
            if 'FEATSSSHIP_FAIL_AT' not in os.environ or writes == int(os.environ['FEATSSSHIP_FAIL_AT']):
                raise ValueError('Interrupted before metadata write')
        result = db['issues'][args[3]]
        metadata = result.setdefault('metadata', {})
        if args[2] == 'set':
            metadata[option('key')] = option('value')
        elif args[2] == 'delete':
            metadata.pop(option('key'), None)
        else:
            raise ValueError('Unsupported metadata action')
    elif args[:2] == ['issue', 'create']:
        result = {'id': new(), 'revision': 1, 'title': option('title'), 'description': text('description'),
                  'number': len(db['issues']) + 1, 'creator_id': os.environ['MULTICA_AGENT_ID'],
                  'project_id': option('project'), 'workspace_id': db['workspace_id'],
                  'parent_issue_id': option('parent'), 'assignee_id': option('assignee-id'),
                  'assignee_type': 'agent', 'labels': [], 'status': option('status'), 'metadata': {}}
        db['issues'][result['id']] = result
    elif args[:2] == ['issue', 'update']:
        result = db['issues'][args[2]]
        if target := option('duplicate-of'):
            result.update(status='cancelled', status_category='closed', duplicate_of={'id': target})
        if option('project'):
            result['project_id'] = option('project')
        if option('title'):
            result['title'] = option('title')
            result['revision'] = result.get('revision', 0) + 1
        if option('status'):
            result['status'] = option('status')
        if '--description-stdin' in args:
            result['description'] = text('description')
    elif args[:2] == ['issue', 'status']:
        if os.environ.get('FEATSSSHIP_FAIL_STATUS') == args[3]:
            raise ValueError('Interrupted before status change')
        result = db['issues'][args[2]]
        result.update(status=args[3], status_category=args[3])
    elif args[:3] == ['issue', 'comment', 'add']:
        parent = option('parent')
        result = {'id': new(), 'issue_id': args[3], 'parent_id': parent, 'content': text('content'), 'revision': 1,
                  'author_type': 'agent', 'author_id': os.environ.get('MULTICA_AGENT_ID'),
                  'source_task_id': os.environ.get('MULTICA_TASK_ID')}
        if 'mention://agent/' in result['content']:
            target = result['content'].split('mention://agent/')[1].split(')')[0]
            result['trigger_outcomes'] = [{'target_id': target, 'status': 'queued'}]
        if option('attachment'):
            file = Path(option('attachment'))
            attachment = {'id': new(), 'filename': file.name, 'data': file.read_text(),
                          'markdown_url': 'http://fixture.invalid/' + file.name,
                          'created_at': str(len(db.setdefault('attachments', {}))).zfill(10)}
            db['attachments'][attachment['id']] = attachment
            result['attachments'] = [attachment]
            db['issues'][args[3]].setdefault('attachments', []).append(attachment)
        db['comments'].append(result)
    elif args[:3] == ['issue', 'comment', 'list']:
        rows = [row for row in db['comments'] if row['issue_id'] == args[3]]
        index = {row['id']: row for row in rows}
        def root(row):
            while row.get('parent_id'):
                row = index[row['parent_id']]
            return row['id']
        if option('thread'):
            target = root(index[option('thread')])
            rows = [row for row in rows if root(row) == target]
            rows = rows[:1] + rows[1:][-int(option('tail', '30')):]
        result = rows
    elif args[:3] == ['issue', 'comment', 'delete']:
        db['comments'] = [row for row in db['comments'] if row['id'] != args[3]]
        result = {'ok': True}
    elif args[:3] == ['issue', 'comment', 'resolve']:
        result = next(row for row in db['comments'] if row['id'] == args[3])
        result['resolved'] = True
    elif args[:3] == ['issue', 'comment', 'update']:
        result = next(row for row in db['comments'] if row['id'] == args[3])
        if str(result['revision']) != option('expected-revision'):
            raise ValueError('Comment revision mismatch')
        result['content'] = text('content')
        result['revision'] += 1
    else:
        raise ValueError('Unsupported CLI call: ' + str(args))
    path.write_text(json.dumps(db))
    print(json.dumps(result))


if __name__ == '__main__':
    try:
        if port := os.environ.get('FEATSSSHIP_PORT'):
            pause = Path(os.environ['FEATSSSHIP_FAKE_DB']).with_name(port)
            if pause.exists() and pause.read_text() in ' '.join(sys.argv[1:]):
                with socket.create_connection(('127.0.0.1', int(port)), timeout=15) as gate:
                    gate.recv(1)
        with Path(os.environ['FEATSSSHIP_FAKE_DB']).open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
