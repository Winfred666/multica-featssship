"""Exercise PDF handoff in packaged workflows with a disposable external verifier."""
from base64 import b64decode
import json
import shutil

from featssship import config_ref


class ReviewReports:
    def report_path(self, issue):
        return self.base / issue / 'release/report.pdf'

    def review_report(self, env, skill, *, challenge=False):
        issue = env['MULTICA_ISSUE_ID']
        db = self.db()
        row = db['issues'][issue]
        state = config_ref(row, 'sop.' + skill)
        project = db['projects'][row['project_id']]['title'] + ' ' + row['title']
        report = self.report_path(issue)
        report.parent.mkdir(parents=True, exist_ok=True)
        verifier = self.base / 'skills/typst-daily-report'
        verifier.mkdir(parents=True, exist_ok=True)
        env['MULTICA_SOP_SKILL_ROOTS'] = str(verifier.parent)
        (verifier / 'SKILL.md').write_text('---\nname: typst-daily-report\nmetadata: {sop: symbolic}\n---\n')
        (verifier / 'controller.py').touch()
        (verifier / 'publish.py').write_text(f"""import sys
from pathlib import Path
assert sys.argv[1:] == ['--verify', {str(report)!r}, '--issue', {issue!r}, '--project', {project!r}]
print(Path(sys.argv[2]).with_name('rules.json').read_text())
""")
        self.assertNotIn('report_id', state)
        action = 'submit' if state.get('submission') else 'approve'

        def step(*args, ok=True):
            process = self.call(shutil.which('multica'), 'sop', 'run', skill, *args,
                                cwd=state['workdir'], env=env, ok=ok)
            self.assertEqual(process.returncode == 0, ok)
            response = json.loads(process.stdout)
            self.assertEqual(response['status'], state['status'])
            return response

        instruction = step()['instruction']
        self.assertIn(project, instruction)
        if challenge:
            step(action, ok=False)
            step(action, '--pdf', report, ok=False)
        if report.exists() and any(a.get('issue_id') == issue and a['filename'] == 'review.pdf'
                                   for a in db['attachments'].values()):
            stale = step(action, '--pdf', report, ok=False)
            self.assertIn('current submission', stale['error']['message'])
        report.write_bytes(b'%PDF-1.7\n%\xff' + state['commit'].encode())
        url = 'https://github.com/org/repo'
        ref = (dict(label='Revision', url=url + '/commit/' + state['commit']) if challenge
               else dict(label='Revision ' + state['commit'], url=url))
        if action == 'submit':
            outcome = 'pass' if state['passed'] else 'budget_exhausted'
            ref['label'] = f"EXP {outcome} {state['commit']}"
            self.assertIn(ref['label'], instruction)
        rules = dict(author=env['MULTICA_AGENT_ID'], pdf='fixture-digest-' + state['commit'])
        receipt = report.with_name('rules.json')
        if challenge:
            receipt.write_text(json.dumps(dict(rules, author='other', references=[ref])))
            step(action, '--pdf', report, ok=False)
            wrong = dict(label='Old revision', url=url + '/commit/' + '0' * 40)
            invalid_reports = [rules, dict(rules, references=[]), dict(rules, references=[wrong])]
            if action == 'submit':
                opposite = 'budget_exhausted' if state['passed'] else 'pass'
                mismatch = dict(ref, label=f"EXP {opposite} {state['commit']}")
                invalid_reports.append(dict(rules, references=[mismatch]))
            for invalid in invalid_reports:
                receipt.write_text(json.dumps(invalid))
                rejected = step(action, '--pdf', report, ok=False)
                self.assertIn('current submission', rejected['error']['message'])
            for key, row in self.db()['attachments'].items():
                if row['filename'] == 'review.pdf':
                    self.assertEqual(row, db['attachments'].get(key))
        receipt.write_text(json.dumps(dict(rules, references=[ref])))
        return report

    def published_report(self, issue, previous=None):
        report, = [row for row in self.db()['attachments'].values()
                   if row.get('issue_id') == issue and row['filename'] == 'review.pdf']
        self.assertEqual(b64decode(report['data']), self.report_path(issue).read_bytes())
        if previous:
            self.assertEqual((report['id'], report['markdown_url']), (previous['id'], previous['markdown_url']))
            self.assertGreater(report['artifact_revision'], previous['artifact_revision'])
            self.assertNotEqual(report['data'], previous['data'])
        return report

    def assert_approval_attachment(self, issue, skill, row, before):
        db = self.db()
        question = config_ref(db['issues'][issue], 'sop.' + skill)['questionnaire']
        card, forward = db['comments'][before:]
        self.assertEqual(card['id'], question['que_comment_id'])
        self.assertEqual(forward['id'], question['forwarded_comment_id'])
        self.assertIn('#comment-' + card['id'], forward['content'])
        self.assertEqual(json.loads(card['content'].split('\n', 1)[1])['attachment_id'], row['id'])
        self.assertNotIn(row['markdown_url'], card['content'] + forward['content'])
        self.assertGreater(row['artifact_revision'], 0)
        return card, forward
