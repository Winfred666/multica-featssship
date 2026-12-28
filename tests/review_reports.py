"""Exercise both packaged report flows against the disposable issue transport."""
from base64 import b64decode
from datetime import UTC, datetime
import json
import shutil

from featssship import config_ref


class ReviewReports:
    def report_path(self, issue):
        tree = self.repo / '.git/featsship' / issue
        return (tree if tree.is_dir() else self.repo) / '.multica/featssship/results' / issue / 'review.html'

    def review_report(self, env, skill, *, challenge=False):
        issue = env['MULTICA_ISSUE_ID']
        state = config_ref(self.db()['issues'][issue], 'sop.' + skill)
        report = self.report_path(issue)
        target = state.get('submission') or state['feature'].rsplit('](', 1)[1][:-1]
        publish = 'submit' if state.get('submission') else 'approve'

        def step(*args, reject=False):
            process = self.call(shutil.which('multica'), 'sop', 'run', skill, *args, cwd=state['workdir'], env=env, ok=not reject)
            if reject:
                self.assertNotEqual(process.returncode, 0, process.stdout)
            return json.loads(process.stdout)['status']

        self.assertNotIn('preview_time', state)
        self.assertNotIn('report_id', state)
        visual = bool(state.get('visual'))
        if challenge or report.exists():
            self.assertEqual(step(publish, reject=True), state['status'])
        start = ('conclusion', '--verdict', 'Pass.', '--result', 'One case verified.', '--meaning', 'Ready to use.',
                 '--failures', 'yes' if challenge and visual else 'no', '--work')
        if challenge and visual:
            step(*start, 'nonvisual', reject=True)
        self.assertEqual(step(*start, 'visual' if visual else 'nonvisual'), 'show_evidence')
        path = self.base / 'evidence.json'
        evidence = ('evidence', '--data-file', path, '--caption', 'Verified outputs')
        if challenge:
            path.write_text('"<table><tr><td>Passed</td></tr></table>"')
            self.assertEqual(step(*evidence, reject=True), 'show_evidence')
            self.assertEqual(step(publish, reject=True), 'show_evidence')
        path.write_text('{"Before":99,"After":100}')
        if visual:
            if challenge:
                step(*evidence, reject=True)
            transparent_rgb = ('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAABnRSTlMAAAAAAABupgeR'
                               'AAAAFklEQVR4nGNgwAVm/seORjWMahi+GgBlQswBvsyzXwAAAABJRU5ErkJggg==')
            (self.base / 'sample.png').write_bytes(b64decode(transparent_rgb))
            cases = [dict(label='Case A', outcome='pass', reference='sample.png', actual='sample.png')]
            path.write_text(json.dumps(cases))
            if challenge:
                step(*evidence, reject=True)
                cases.append(dict(label='Case B', outcome='fail', reference='sample.png', actual='failed.png'))
                path.write_text(json.dumps(cases))
                step(*evidence, reject=True)
                (self.base / 'failed.png').write_bytes(b64decode(
                    'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAF0lEQVR4nGP4P5OBJESa6lENoxqGlAYA5q+YEDuXkncAAAAASUVORK5CYII='))
        self.assertEqual(step(*evidence), 'draw_route')
        if challenge:
            self.assertEqual(step(publish, reject=True), 'draw_route')
            self.assertEqual(step('preview', reject=True), 'draw_route')
        self.assertEqual(step('route', '--input', 'Case A', '--method', 'Read', '--settings', 'UTF-8',
                              '--output', 'Message', '--evaluation', 'Exact match'), 'free_form')
        if challenge:
            self.assertEqual(step(publish, reject=True), 'free_form')
            step('preview')
            page = report.read_text()
            draft = report.with_suffix('.json')
            saved = draft.read_bytes()
            draft.write_text('{}')
            self.assertEqual(step(publish, reject=True), 'free_form')
            draft.write_bytes(saved)
            for replacement in ('<table>Pass</table>', page.replace('<ol', '<ol hidden'),
                                page.replace('<figure>', '<figure hidden>'), page.replace(target, '#')):
                report.write_text(replacement)
                self.assertEqual(step(publish, reject=True), 'free_form')
            report.write_text(page)
            step('edit', '--layout', 'wide', '--note', 'Limit <script> to plain text.')
            self.assertEqual(step(publish, reject=True), 'free_form')
            self.assertFalse(any(row['filename'] == 'review.html' for row in self.db()['attachments'].values()))
        self.assertEqual(step('preview'), 'free_form')
        page = report.read_text()
        self.assertIn(f'<a href="https://app.fixture.invalid/fixture/issues/{issue}">{issue}</a>', page)
        stamp = datetime.fromisoformat(page.split('<time datetime="')[1].split('"')[0])
        self.assertEqual(stamp.tzinfo, UTC)
        self.assertIn(stamp.strftime('%Y-%m-%d %H:%M UTC'), page)
        self.assertIn(f'href="{target}"', page)
        if visual:
            self.assertEqual(page.count('src="data:image/png;base64,'), 2 * len(cases))
            self.assertIn('src="data:image/png;base64,' + transparent_rgb + '"', page)
            self.assertNotIn('sample.png', page)
        else:
            self.assertIn('<svg ', page)
        self.assertIn('<li><b>Settings</b>UTF-8</li>', page)
        if challenge:
            self.assertIn('Limit &lt;script&gt;', page)
        return report

    def published_report(self, issue, previous=None):
        report, = [row for row in self.db()['attachments'].values()
                   if row.get('issue_id') == issue and row['filename'] == 'review.html']
        self.assertEqual(report['data'], self.report_path(issue).read_text())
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
