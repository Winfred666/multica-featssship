"""Featssship staged policy. Runs from Git's working directory with its index."""
from functools import cache
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tokenize

RULES = (
    ('cpp', 200, 'h hh hpp hxx h++ inl ipp tpp'),
    ('cuda', 200, 'cuh'),
    ('c', 300, 'c'),
    ('cpp', 300, 'cc cpp cxx c++ cppm ixx mm'),
    ('cuda', 300, 'cu'),
    ('objc', 300, 'm'),
    ('python', 350, 'py pyi pyw'),
    ('javascript', 300, 'js cjs tss'),
    ('javascript', 400, 'jsx'),
    ('javascript', 500, 'mjs'),
    ('typescript', 300, 'ts cts mts'),
    ('tsx', 400, 'tsx'),
    ('go', 300, 'go'),
    ('rust', 300, 'rs'),
    ('java', 300, 'java'),
    ('kotlin', 300, 'kt kts'),
    ('scala', 300, 'scala sc'),
    ('csharp', 300, 'cs csx'),
    ('swift', 300, 'swift'),
    ('dart', 300, 'dart'),
    ('zig', 300, 'zig'),
    ('ruby', 300, 'rb rake gemspec'),
    ('php', 300, 'php phtml'),
    ('lua', 300, 'lua'),
    ('elixir', 300, 'ex exs'),
    ('haskell', 300, 'hs'),
    ('r', 300, 'r'),
    ('julia', 300, 'jl'),
    ('bash', 300, 'sh bash zsh'),
    ('fish', 300, 'fish'),
    ('powershell', 300, 'ps1 psm1'),
    ('css', 300, 'css'),
    ('scss', 300, 'scss'),
    ('html', 400, 'htm html'),
    ('vue', 400, 'vue'),
    ('svelte', 400, 'svelte'),
    ('sql', 300, 'sql'),
    ('proto', 300, 'proto'),
    ('cmake', 300, 'cmake'),
    ('make', 300, 'mk'),
)
EXTENSIONS = {'.' + ext: (lang, cap) for lang, cap, group in RULES for ext in group.split()}
FILENAMES = {'makefile': 'make', 'gnumakefile': 'make', 'cmakelists.txt': 'cmake', 'dockerfile': 'dockerfile'}
INTERPRETERS = {'sh': 'sh', 'bash': 'bash', 'zsh': 'zsh', 'fish': 'fish', 'python': 'py', 'python3': 'py',
                'node': 'js', 'ruby': 'rb', 'php': 'php', 'lua': 'lua'}
TEST_DIRS = {'test', 'tests', '__tests__', 'spec', 'specs', '__specs__'}
TEST_NAME = re.compile(r'^(?:test|spec)_|[._-](?:test|spec)$|(?:Test|Tests|Spec)$')
TEXT_LIMIT = 500
TODO = re.compile(rb'[^\w\s]+[ \t]*TODO\b')

PRIVATE_FILE = re.compile(
    r'(?i)^(?:\.env(?:\..*)?|\.netrc|\.npmrc|\.pypirc|id_(?:dsa|rsa|ecdsa|ed25519)|'
    r'.*\.(?:pem|key|p12|pfx)|(?:credentials|secrets?)\.(?:json|ya?ml|toml))$')
PRIVATE = re.compile(
    r'(?i)(?:/(?:users|home)/[^/\s]+|[a-z]:[\\/]users[\\/]|siyuan:/{2}|'
    r'\b(?:10\.\d+|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b|'
    r'(?<![\w.+-])(?!git@github\.com:)[\w.+-]+@(?!users\.noreply\.github\.com\b|multica\.ai\b)[\w.-]+\.[a-z]{2,}\b|'
    r'-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:gh[pousr]_|github_pat_|sk-|mat_|Bearer\s+)[\w.-]{8,}|'
    r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|xox[baprs]-[\w-]{10,}|'
    r'(?:api[_-]?key|access[_-]?key|secret|password|passwd|token)["\']?\s*[:=]\s*'
    r'["\']?[\w./+~-]{4,}(?![\w.(])|\b[a-z]+://[^/\s]+:[^/\s]+@)')


def rule(path, raw):
    name = path.name.lower()
    if name in FILENAMES:
        return FILENAMES[name], 300
    suffix = '.cpp' if path.suffix == '.C' else path.suffix.lower()
    if not suffix and raw.startswith(b'#!'):
        words = raw[2:].split(b'\n', 1)[0].decode().split()
        for word in words:
            program = PurePosixPath(word).name
            if program in INTERPRETERS:
                suffix = '.' + INTERPRETERS[program]
                break
    language, cap = EXTENSIONS.get(suffix, (None, TEXT_LIMIT))
    if language in {'javascript', 'typescript', 'tsx'} and path.parts[:2] == ('src', 'contracts'):
        return language, 60
    if cap != 200 and (TEST_DIRS.intersection(path.parts[:-1]) or TEST_NAME.search(path.stem)):
        return language, 500
    return language, cap


@cache
def parser(language):
    try:
        from tree_sitter_language_pack import get_parser
        return get_parser(language)
    except (ImportError, LookupError, ValueError, OSError):
        sys.exit(f'Guardrail parsers unavailable. Install tree-sitter-language-pack==0.13.0 for {sys.executable}. '
                 'For Python projects run uv add tree-sitter-language-pack==0.13.0 && uv sync --locked.')


def embedded_language(node):
    if node.type == 'shell_text':
        return 'bash'
    if node.type != 'raw_text' or node.parent.type not in {'script_element', 'style_element'}:
        return
    attributes = {attr.named_child(0).text.lower(): attr.named_child(1).text.strip(b"'\"").lower()
                  for attr in node.parent.child(0).named_children if attr.type == 'attribute' and attr.named_child_count > 1}
    lang = attributes.get(b'lang', b'')
    if node.parent.type == 'style_element':
        return 'scss' if lang == b'scss' else 'css'
    if attributes.get(b'type', b'') in {b'', b'module', b'text/javascript', b'application/javascript'}:
        return {b'ts': 'typescript', b'tsx': 'tsx'}.get(lang, 'javascript')


def comment(language, raw):
    if language == 'python':
        for item in tokenize.generate_tokens(io.StringIO(raw.decode()).readline):
            if item.type != tokenize.COMMENT or TODO.match(item.string.encode()):
                continue
            if not (item.start == (1, 0) and item.string.startswith('#!')):
                return True
        return False
    if language in {'c', 'cpp', 'cuda', 'objc'}:
        raw = re.sub(rb'\\\r?\n', b'', raw)
        raw = re.sub(rb'(?m)^[ \t]*#[ \t]*(?:define|pragma|error|warning)\b', b'', raw)
    nodes = [parser(language).parse(raw).root_node]
    while nodes:
        node = nodes.pop()
        if node.type == 'comment' or node.type.endswith('_comment'):
            if node.start_byte == 0 and raw.startswith(b'#!') and language in {'bash', 'fish', 'ruby', 'r'}:
                continue
            if not TODO.match(node.text):
                return True
        if (embedded := embedded_language(node)) and comment(embedded, node.text):
            return True
        nodes.extend(node.named_children)
    return False


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True).stdout


def reject(message):
    sys.exit(f'{message}\nUpdate the index and retry with `git hook run pre-commit`.')


@cache
def markdown_policy():
    path = Path(git('rev-parse', '--absolute-git-dir').decode().rstrip('\n')) / 'featssship-markdown'
    return json.loads(path.read_text()) if path.is_file() else {'allowed': False, 'docs_direction': 'docs'}


def check():
    changes = git('diff', '--cached', '--raw', '-z', '--no-abbrev', '--no-renames', '--diff-filter=ACMT')
    entries = iter(changes.split(b'\0')[:-1])
    for index, (record, name) in enumerate(zip(entries, entries, strict=True), 1):
        label = f'Staged file {index}'
        path = PurePosixPath(name.decode())
        if PRIVATE_FILE.fullmatch(path.name) or PRIVATE.search('/' + str(path)):
            reject(f'{label} has a private path. Unstage it and keep it outside version control.')
        if name.lower().endswith((b'.md', b'.markdown')):
            policy = markdown_policy()
            if not policy['allowed']:
                reject(f"{str(path)!r} is a Markdown write. Move it to a separate {policy['docs_direction']} direction issue.")
        _, mode, _, oid, _ = record.split()
        if mode == b'160000':
            continue
        raw = git('cat-file', 'blob', oid)
        text = raw.decode(errors='replace')
        if match := PRIVATE.search(text):
            line = text.count('\n', 0, match.start()) + 1
            reject(f'{label}, line {line} may contain private data or credentials. '
                   'Remove personal details and load secrets from the environment.')
        language, cap = rule(path, raw)
        if b'\0' in raw and not language:
            continue
        if b'\0' in raw or '\ufffd' in text:
            reject(f'{label} has invalid source encoding. Save it as UTF-8 without NUL bytes.')
        label = repr(str(path))
        lines = len(text.splitlines())
        if lines > cap:
            reject(f'{label} has {lines} staged lines. The limit is {cap}, including blanks. '
                   'Split the file into smaller modules.')
        if language and comment(language, raw):
            reject(f'{label} contains source comments. Only TODO comments are allowed. '
                   'Comment markers inside strings are allowed.')
    if subprocess.run(['git', 'diff', '--cached', '--check'], capture_output=True).returncode:
        reject('Check staged changes for whitespace errors and unresolved conflict markers. '
               'Remove trailing spaces and resolve conflicts.')


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--check-parsers']:
            for language in {lang for lang, _, _ in RULES} | set(FILENAMES.values()):
                if language != 'python':
                    parser(language)
        else:
            check()
    except (OSError, ValueError, subprocess.CalledProcessError, tokenize.TokenError, SyntaxError):
        reject('Cannot inspect the index. Check staged file encoding, syntax and Git access.')
