"""Assemble the offline review page from public text and verified figures."""
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from math import isfinite
from pathlib import Path
from string import Template
import struct
import zlib

from featssship import git


def review_issue_url(context):
    from common import request

    config = request('/api/config')
    app = 'https://multica.ai' if config.get('daemon_setup_target') == 'cloud' else config.get('daemon_app_url')
    if not app or not app.startswith(('https://', 'http://')):
        raise ValueError('Configure the Multica app URL to link the review issue.')
    slug = request('/api/workspaces/' + context['workspace_id'])['slug']
    return f"{app.rstrip('/')}/{slug}/issues/{context['issue_identifier']}"


def brief(value, limit=160):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or len(value.splitlines()) != 1:
        raise ValueError(f'Use one nonempty line of at most {limit} characters.')
    return escape(value.strip())


def public_png(path):
    """Check the pixels and keep only rendering chunks, excluding metadata and trailing files."""
    try:
        data = path.read_bytes()
        image = bytearray(data[:8])
        if image != b'\x89PNG\r\n\x1a\n' or data[8:16] != b'\0\0\0\rIHDR':
            raise ValueError
        width, height, depth, color, compression, method, interlace = struct.unpack('>IIBBBBB', data[16:29])
        if (min(width, height) < 2 or depth != 8 or color not in (2, 6) or compression or method or interlace):
            raise ValueError
        offset = 8
        pixels = bytearray()
        while True:
            size, tag = struct.unpack('>I4s', data[offset:offset + 8])
            end = offset + size + 12
            chunk = data[offset:end]
            if len(chunk) != size + 12 or zlib.crc32(chunk[4:-4]) != int.from_bytes(chunk[-4:], 'big'):
                raise ValueError
            if tag == b'IDAT':
                pixels.extend(chunk[8:-4])
            if tag == b'tRNS' and (color != 2 or size != 6):
                raise ValueError
            if tag in (b'IHDR', b'tRNS', b'IDAT', b'IEND'):
                image.extend(chunk)
            if tag == b'IEND':
                break
            offset = end
        stride = 1 + width * (3 if color == 2 else 4)
        rows = zlib.decompress(pixels)
        if len(rows) != stride * height or max(rows[::stride]) > 4:
            raise ValueError
    except (OSError, ValueError, struct.error, zlib.error):
        raise ValueError('Use released, non-interlaced 8-bit RGB or RGBA PNGs for both images.') from None
    return 'data:image/png;base64,' + b64encode(image).decode()


def grid(cases, directory, failures):
    if not isinstance(cases, list) or not cases:
        raise ValueError('Supply representative reference and actual image pairs.')
    figures = []
    outcomes = set()
    for case in cases:
        if (not isinstance(case, dict) or case.get('outcome') not in ('pass', 'fail')
                or not all(isinstance(case.get(key), str) for key in ('reference', 'actual'))):
            raise ValueError('Each case needs a label, reference, actual and pass/fail outcome.')
        label, outcome = brief(case.get('label'), 72), case['outcome']
        reference = public_png(directory / case['reference'])
        actual = public_png(directory / case['actual'])
        if outcome == 'fail' and reference == actual:
            raise ValueError('Show the difference in the failed case.')
        outcomes.add(outcome)
        figures.append(f'<div class="pair"><b class="{outcome}">{label} · {outcome}</b>'
                       '<span class="label">Reference</span><span class="label">Actual</span>'
                       f'<img alt="{label} reference" src="{reference}">'
                       f'<img alt="{label} actual" src="{actual}"></div>')
    if failures != ('fail' in outcomes):
        raise ValueError('Include a failed case when failures were observed. Check the declared outcomes.')
    return ''.join(figures)


def plot(values):
    if (not isinstance(values, dict) or len(values) < 2
            or not all(type(v) in (float, int) and isfinite(v) and v >= 0 for v in values.values())
            or not max(values.values())):
        raise ValueError('Compare at least two nonnegative measurements with one positive value.')
    peak = max(values.values())
    return ''.join(f'<div class="bar"><span>{brief(label, 48)}</span><svg aria-hidden="true">'
                   f'<rect width="{100 * (value / peak):.3f}%" height="100%"/></svg><b>{value}</b></div>'
                   for label, value in values.items())


def report_path(context):
    return Path(context['state']['workdir']) / '.multica/featssship/results' / context['issue_id'] / 'review.html'


def save_draft(context, **fields):
    path = report_path(context).with_suffix('.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.resolve() != path.parent or git(path.parent, 'ls-files', '--', '.'):
        raise ValueError('Keep the local report in its untracked results directory.')
    content = json.dumps(fields, ensure_ascii=False).encode()
    path.unlink(missing_ok=True)
    path.write_bytes(content)
    context['state']['review_draft'] = sha256(content).hexdigest()
    context['state'].pop('preview_time', None)
    context['state'].pop('report_id', None)


def draft(context):
    path = report_path(context).with_suffix('.json')
    if not path.is_file() or sha256(content := path.read_bytes()).hexdigest() != context['state'].get('review_draft'):
        raise ValueError('The draft changed outside the workflow. Restart with conclusion.')
    return json.loads(content)


def render(context, target, timestamp):
    fields = draft(context)
    now = datetime.fromisoformat(timestamp)
    template = Template(Path(__file__).with_name('review.html').read_text(encoding='utf-8'))
    return template.substitute(fields, issue=escape(context['issue_identifier']), target=escape(target),
                               commit=escape(context['state']['commit'][:12]), timestamp=timestamp,
                               date=now.strftime('%Y-%m-%d %H:%M UTC'))


def preview(context, target):
    timestamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    page = render(context, target, timestamp)
    path = report_path(context)
    path.unlink(missing_ok=True)
    path.write_text(page, encoding='utf-8')
    context['state'].pop('report_id', None)
    context['state']['preview_time'] = timestamp


def validated_page(context, target):
    timestamp = context['state'].get('preview_time')
    path = report_path(context)
    if not timestamp or not path.is_file():
        raise ValueError('Preview the assembled report and inspect it offline first.')
    page = render(context, target, timestamp)
    if path.read_bytes() != page.encode():
        raise ValueError('The page differs from the workflow preview. Run preview again.')
    return page
