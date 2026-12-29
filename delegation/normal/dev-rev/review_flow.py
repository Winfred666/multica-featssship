"""Attach the shared Typst Daily Report release to a reviewed revision."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from featssship import cli, run


def project_label(issue):
    project = cli('project', 'get', issue['project_id'])
    return project['title'] + ' ' + issue['title']


def report_instructions(context):
    return ('Use `typst-daily-report` to answer the review questions in a publication-ready horizontal report.\n'
            'Keep private inputs, scoring details and diagnostics local.\n'
            'One-sentence conclusion → Visual evidence → D2 route → Appendix\n'
            'Prove the conclusion using only public evidence comparing baseline and candidate on matched inputs.\n'
            'If a 2D render comparison against ground truth (GT) is critical and publishable, '
            'use `dense-visual-grid` to show baseline, candidate and GT side by side. '
            'Otherwise, follow the evidence questions in `typst-daily-report`.\n'
            'For substantial statistical comparisons, include a chart in addition to the D2 route.\n'
            'Route: Draw the full data flow from input to output in D2 and highlight the changed variant.\n'
            f'Use exactly one project named `{project_label(context["issue"])}`.\n'
            f'Cite an official publication or commit. Include the reviewed revision `{context["state"]["commit"]}` '
            'in the reference label or URL.\n'
            'Pass only the submitted PDF path here.')


def verified_pdf(context, path):
    pdf = Path(path).expanduser().absolute()
    if not pdf.is_file():
        raise ValueError('Provide the submitted Typst Daily Report release/report.pdf with its sibling files.')
    skills = json.loads(run('multica', 'sop', 'list'))
    skill = next((Path(s['path']) for s in skills if s['name'] == 'typst-daily-report'), None)
    if not skill:
        raise ValueError('The shared typst-daily-report skill must be available to Reviewer.')
    project = project_label(context['issue'])
    receipt = json.loads(run('python3', '-B', str(skill / 'publish.py'), '--verify', str(pdf),
                             '--issue', context['issue_id'], '--project', project))
    if receipt['author'] != context['binding']['reviewer_id']:
        raise ValueError('Submit the assigned Reviewer’s Typst Daily Report.')
    commit = context['state']['commit']
    if not any(commit in ref['label'] or commit in ref['url'] for ref in receipt.get('references', [])):
        raise ValueError(f'Include the current submission {commit} in a reference label or URL and submit a fresh report.')
    return pdf.read_bytes(), receipt['pdf']


def publish_report(context, path):
    content, digest = verified_pdf(context, path)
    state = context['state']
    if state.get('report_id') and state.get('report_digest') == digest:
        return
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        report = Path(directory) / 'review.pdf'
        report.write_bytes(content)
        row = cli('attachment', 'upload', str(report), '--issue', context['issue_id'], '--replace', '--artifact-key', digest)
    if (not row.get('id') or not row.get('artifact_revision') or row.get('filename') != report.name
            or row.get('issue_id') != context['issue_id'] or row.get('uploader_id') != context['binding']['reviewer_id']):
        raise ValueError('Multica did not confirm publication of the Reviewer’s PDF.')
    state.update(report_id=row['id'], report_digest=digest)
