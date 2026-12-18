#!/usr/bin/env python3
"""Featssship staged policy. Runs from Git's working directory with its index."""
import io
from pathlib import PurePosixPath
import re
import subprocess
import sys
import tokenize

PYTHON = {'.py', '.pyi', '.pyw'}
SOURCE = {'.c', '.cc', '.cpp', '.cxx', '.cu', '.m', '.mm'}
HEADER = {'.h', '.hh', '.hpp', '.hxx', '.cuh', '.inl'}
SCRIPT = {'.js', '.jsx', '.cjs', '.mjs', '.ts', '.tsx', '.cts', '.mts'}
BRACES = SOURCE | HEADER | SCRIPT | {'.go', '.rs', '.java', '.cs', '.kt', '.swift', '.scss'}
SHELL = {'.sh', '.bash', '.zsh'}
LIMITS = {**dict.fromkeys(PYTHON, 350), **dict.fromkeys(BRACES, 300),
          **dict.fromkeys(HEADER, 200), '.tsx': 400, '.jsx': 400, '.mjs': 500}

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
QUOTED = r'''"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*' '''
RAW = r'R"([^\s()\\]{0,16})\(.*?\)\1"'
CPP_NUMBER = r"\b[0-9]\w*(?:'\w+)+"
C_LITERAL = re.compile('|'.join((RAW, CPP_NUMBER, QUOTED)), re.S | re.X)
GO_LITERAL = re.compile(r'`[^`]*`|' + QUOTED, re.X)
JS_REGEX = (r'(?:^|(?<=[=(:,!?;{&|>\[])|\b(?:return|case|throw)\b)\s*'
            r'/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\[\n])+/[a-z]*')
JS_CODE = re.compile('|'.join((QUOTED, JS_REGEX, r'\\/|//|/\*|[{}`]')), re.S | re.X)
JS_TEMPLATE = re.compile(r'\\.|`|\$\{', re.S)


def limit(path):
    if path.suffix.lower() in SCRIPT:
        if path.parts[:2] == ('src', 'contracts'):
            return 60
        if set(path.parts) & {'test', 'tests', '__tests__', 'spec', 'specs', '__specs__'} or re.search(r'\.(test|spec)\.', path.name):
            return 500
    return LIMITS.get(path.suffix.lower(), 500)


def script_comment(text):
    closing = []
    offset = 0
    while True:
        pattern = JS_TEMPLATE if closing and closing[-1] == '`' else JS_CODE
        match = pattern.search(text, offset)
        if not match:
            return False
        offset = match.end()
        delimiter = match[0]
        if delimiter in ('//', '/*'):
            return True
        if closing and delimiter == closing[-1]:
            closing.pop()
        elif delimiter == '`':
            closing.append('`')
        elif delimiter in ('{', '${'):
            closing.append('}')


def comment(path, text):
    ext = path.suffix.lower()
    if ext in PYTHON:
        for item in tokenize.generate_tokens(io.StringIO(text).readline):
            if item.type == tokenize.COMMENT and not (item.start == (1, 0) and item.string.startswith('#!')):
                return True
    if ext in SCRIPT:
        return script_comment(text)
    if ext in BRACES:
        literals = GO_LITERAL if ext == '.go' else C_LITERAL
        code = literals.sub(' ', re.sub(r'\\\r?\n', '', text))
        return '//' in code or '/*' in code
    if ext in SHELL:
        code = re.sub(QUOTED, ' ', text, flags=re.X)
        return bool(re.search(r'(?:^|\s)#', re.sub(r'^#![^\n]*', '', code)))
    if ext == '.css':
        return '/*' in re.sub(QUOTED, ' ', text, flags=re.X)
    if ext in {'.html', '.htm'}:
        return '<!--' in text
    return False


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True).stdout


def reject(message):
    sys.exit(f'{message}\nUpdate the index and retry with `git hook run pre-commit`.')


def check():
    changes = git('diff', '--cached', '--raw', '-z', '--no-abbrev', '--no-renames', '--diff-filter=ACMT')
    entries = iter(changes.split(b'\0')[:-1])
    for index, (record, name) in enumerate(zip(entries, entries, strict=True), 1):
        label = f'Staged file {index}'
        path = PurePosixPath(name.decode())
        if PRIVATE_FILE.fullmatch(path.name) or PRIVATE.search('/' + str(path)):
            reject(f'{label} has a private path. Unstage it and keep it outside version control.')
        _, mode, _, oid, _ = record.split()
        if mode == b'160000':
            continue
        raw = git('cat-file', 'blob', oid)
        text = raw.decode(errors='replace')
        if match := PRIVATE.search(text):
            line = text.count('\n', 0, match.start()) + 1
            reject(f'{label}, line {line} may contain private data or credentials. '
                   'Remove personal details and load secrets from the environment.')
        if b'\0' in raw and path.suffix.lower() not in BRACES | PYTHON | SHELL:
            continue
        if b'\0' in raw or '\ufffd' in text:
            reject(f'{label} has invalid source encoding. Save it as UTF-8 without NUL bytes.')
        label = repr(str(path))
        lines = len(text.splitlines())
        cap = limit(path)
        if lines > cap:
            reject(f'{label} has {lines} staged lines. The limit is {cap}, including blanks. '
                   'Split the file into smaller modules.')
        if comment(path, text):
            reject(f'{label} contains source comments. Remove them and express the intent in code. '
                   'Comment markers inside strings are allowed.')
    if subprocess.run(['git', 'diff', '--cached', '--check'], capture_output=True).returncode:
        reject('Check staged changes for whitespace errors and unresolved conflict markers. '
               'Remove trailing spaces and resolve conflicts.')


if __name__ == '__main__':
    try:
        check()
    except (OSError, ValueError, subprocess.CalledProcessError, tokenize.TokenError, SyntaxError):
        reject('Cannot inspect the index. Check staged file encoding, syntax and Git access.')
