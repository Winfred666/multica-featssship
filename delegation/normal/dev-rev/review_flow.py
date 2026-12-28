"""Reviewer-only authoring shared by DEV and EXP."""
import json
from pathlib import Path

from review_html import brief, draft, grid, plot, preview, report_path, review_issue_url, save_draft
from sop import Option, Parameter, State

REPORT_GUIDANCE = (
    'Answer all review questions. Keep detailed verification records, private inputs and diagnostics local. '
    'Use only public findings and released images. Start with a short verdict, measurement or verified behavior, '
    'and its practical meaning. For visual tasks choose visual, even with numeric metrics. Declare any failures.')
STAGES = ('show_evidence', 'draw_route', 'free_form')
ROUTE = ('Input', 'Method', 'Settings', 'Output', 'Evaluation')


def conclusion(args, context):
    state = context['state']
    if (state.get('visual') or context['binding'].get('experiment', {}).get('require_visual')) and args.work != 'visual':
        raise ValueError('Use visual evidence for this submission.')
    url = state['submission'].partition('#')[0] if state.get('submission') else review_issue_url(context)
    save_draft(context, verdict=brief(args.verdict, 60), result=brief(args.result), meaning=brief(args.meaning),
               url=brief(url, 2048), visual=args.work == 'visual', failures=args.failures == 'yes',
               layout='standard', note='')


def evidence_view(context):
    if draft(context)['visual']:
        guidance = ('Verify representative actual outputs against the reference. Include a failure when present. '
                    'Use a local JSON array like [{"label":"Case A","reference":"a.png","actual":"b.png",'
                    '"outcome":"pass"}]. Use pass or fail, and released RGB/RGBA PNGs relative to the JSON file.')
    else:
        guidance = ('Provide a local JSON object of comparable nonnegative measurements, e.g. '
                    '{"Before":12,"After":4}. Explain units and significance in the caption.')
    return {'instruction': guidance}


def evidence(args, context):
    fields = draft(context)
    path = Path(args.data_file).expanduser()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise ValueError('Supply a readable local JSON evidence file.') from None
    fields['evidence'] = grid(data, path.parent, fields['failures']) if fields['visual'] else plot(data)
    save_draft(context, **fields, caption=brief(args.caption))


def route(args, context):
    steps = ''.join(f'<li><b>{label}</b>{brief(getattr(args, label.lower()), 100)}</li>' for label in ROUTE)
    save_draft(context, **draft(context), route=steps)


def edit(args, context):
    fields = draft(context)
    if not args.layout and args.note is None:
        raise ValueError('Use --layout or --note to adjust the report.')
    if args.layout:
        fields['layout'] = args.layout
    if args.note is not None:
        fields['note'] = f'<p><small>{brief(args.note, 120)}</small></p>' if args.note else ''
    save_draft(context, **fields)


def free_form(context):
    path = report_path(context)
    action = f'Inspect {path} offline before publishing.' if context['state'].get('preview_time') else 'Run preview.'
    return {'instruction': f'{action} Check both visuals and the exact submission. Never edit the HTML. '
            'Use edit --layout standard|compact|wide or --note for a brief clarification, then preview again. '
            'For substantive corrections restart from conclusion.'}


def report_nodes(observed, reviewer, target):
    def stage(name, prompt, view=None):
        return State(name, prompt, precheck=observed, owner=reviewer, view=view, preview=prompt)

    def render_preview(args, context):
        preview(context, target(context))

    return (
        Option('conclusion', 'Start a fresh draft. Set --work visual or nonvisual and --failures yes or no.', conclusion,
               params=(Parameter('--verdict'), Parameter('--result'), Parameter('--meaning'),
                       Parameter('--work', choices=['visual', 'nonvisual']), Parameter('--failures', choices=['yes', 'no']))),
        stage('show_evidence', 'Show a measured comparison or verified output pairs.', evidence_view),
        Option('evidence', 'Render the evidence from released data.', evidence,
               params=(Parameter('--data-file'), Parameter('--caption'))),
        stage('draw_route', 'Trace one concrete input case through the method and settings to its output and evaluation.'),
        Option('route', 'Draw the case and evaluation.', route,
               params=tuple(Parameter('--' + label.lower()) for label in ROUTE)),
        stage('free_form', 'Adjust layout or clarify briefly. Preview and inspect offline before publishing.', free_form),
        Option('edit', 'Adjust layout or add a short note. This invalidates the preview.', edit,
               params=(Parameter('--layout', required=False, choices=['standard', 'compact', 'wide']),
                       Parameter('--note', required=False))),
        Option('preview', 'Render review.html locally for offline inspection.', render_preview),
    )


REPORT_EDGES = (
    ('conclusion', 'show_evidence'), ('show_evidence', 'evidence'), ('evidence', 'draw_route'),
    ('draw_route', 'route'), ('route', 'free_form'), ('free_form', 'preview'), ('preview', 'free_form'),
    ('free_form', 'edit'), ('edit', 'free_form'), *((stage, 'conclusion') for stage in STAGES),
)
