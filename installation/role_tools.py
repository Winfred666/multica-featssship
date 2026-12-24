"""Resolve installer-owned MCP commands in the local Multica runtime."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess

from featssship import exclude_local, git


def runtime_path():
    if not os.environ.get('MULTICA_TASK_ID'):
        return os.environ['PATH']
    pid = os.getppid()
    while pid > 1:
        process = Path('/proc') / str(pid)
        if not process.exists():
            break
        if (process / 'comm').read_text().strip() in ('codex', 'claude'):
            for entry in (process / 'environ').read_bytes().split(b'\0'):
                if entry.startswith(b'PATH='):
                    return os.fsdecode(entry[5:])
        pid = int((process / 'status').read_text().split('PPid:')[1].split()[0])
    raise ValueError('Cannot determine the agent launcher PATH. Run confirmation in the selected Linux Codex or Claude runtime.')


def provision(repo, servers, path=None):
    if not servers:
        return {}
    root = Path.home() / '.local/share/featssship'
    env = dict(os.environ, PATH=path or runtime_path())

    def find(name):
        return shutil.which(name, path=env['PATH'])

    def run(label, *args):
        result = subprocess.run(args, cwd=Path.home(), env=env, capture_output=True)
        if result.returncode:
            code = re.search(rb'\b(?:EACCES|ENOSPC|ENOTFOUND|ECONNRESET|ETIMEDOUT|EAI_AGAIN|E\d{3})\b', result.stderr)
            reason = code[0].decode() if code else f'exit {result.returncode}'
            raise ValueError(f'{label} failed in the runtime user account ({reason}).')

    if not all(map(find, ('node', 'npm', 'npx'))):
        raise ValueError('Install Node.js with npm and npx in the agent runtime before provisioning MCP tools.')

    resolved = {}
    for name, spec in servers.items():
        args = list(spec['args'])
        if name == 'codegraph':
            command = find('codegraph') or str(root / 'bin/codegraph')
            if not os.access(command, os.X_OK):
                run('CodeGraph installation', 'npm', 'install', '-g', '--prefix', root, '@colbymchenry/codegraph@1.6.2')
            exclude_local(repo)
            if (repo / '.codegraph/codegraph.db').exists():
                run('CodeGraph sync', command, 'sync', repo)
            else:
                run('CodeGraph indexing', command, 'init', '-y', repo)
            git(repo, 'config', '--local', 'featssship.codegraph', json.dumps([command, str(Path(find('node')).parent)]))
        else:
            command = find('context7-mcp' if name == 'context7' else 'playwright-mcp')
            if command:
                args = args[2:]
                prefix = []
            else:
                command = find('npx')
                prefix = args[:2]
            run(name + ' MCP startup', command, *prefix, '--version')
            if name == 'playwright':
                chrome = find('google-chrome') or find('chromium') or find('chromium-browser')
                if not chrome:
                    cache = Path(env.get('PLAYWRIGHT_BROWSERS_PATH', Path.home() / '.cache/ms-playwright'))
                    chrome = next((str(p) for p in cache.glob('chromium-*/chrome-*/chrome') if os.access(p, os.X_OK)), None)
                if chrome:
                    args += ['--executable-path', chrome]
                else:
                    run('Playwright Chromium download', command, *prefix, 'install-browser', 'chromium', '--no-shell', '--no-remove')
                    args += ['--browser', 'chromium']
        resolved[name] = {'command': command, 'args': args}
    return resolved
