"""Draft configuration, collect native outer confirmation and retain installation."""
import json

import exp_layout
from featssship import check_active, cli, link_config, merge_patch, read_config, with_docs
from thread import deliver_handoff as artifacts, handoff_on_save, reply_parent, save_update, write_config
from sop import Option, Parameter, State, Workflow

CACHE_VIEW = False

from guardrails import preflight
from install import activate, create_main, defaults, installed_main, launch, provisioning_path
import stage
import uninstall
from upgrade import checkouts, sync

PROMPT = ('Revise the shared featssship-config.json attachment with publish --patch. Objects merge, arrays replace and null removes a field. '
          'Assess the target project and set tech_stack (python, node or another stack). Supply the Git URL. '
          'For each DEV direction, set scope, questions and test_command. The docs DEV direction is automatic. '
          f'EXP adds the bench_anchor DEV direction for setup per `{exp_layout.ANCHOR_GUIDE}` and installs bench_solution_maps.json. '
          'Each row has exactly benchmark_rev (ignored executable under '
          'benchmark/scripts/rev/), benchmark_dev (ignored executable under benchmark/scripts/dev/) '
          'and solution (baseline or adapter directory under solution/). '
          'Both take the same absolute variant directory as argv[1] and identical remaining arguments. '
          'BENCH_DEBUG=1 runs one offline case through the real connection without APIs, training, private inputs or scoring. '
          'Exit 0 within BENCH_DEBUG_TIMEOUT seconds (default 30). Normally benchmark_dev runs an easy public check '
          'and must exit 0 before the private benchmark_rev check (0 pass, 10 miss). '
          'Keep data, all of benchmark/scripts/ and Reviewer results local to MAIN. Run DEV inside Bubblewrap. '
          'Optional verify_command reads settings as JSON on stdin and must pass before local hooks are installed. '
          'Set role.id to reuse a live agent or remove it to create one. Reviewer must be distinct from MAIN and Developer. '
          'For EXP only, set directions[].reviewer_id to override the installation Reviewer. '
          'Use mcp_config: {} to opt out of default tools. Keep secrets and private experiments out of this attachment. '
          'Confirmation installs tools and workflows and creates MAIN. GitHub projects also get local Git hooks.')


def observed(context):
    issue = cli('issue', 'get', context['issue_id'])
    state = context['state']
    if 'workdir' in state:
        state.setdefault('target', state['workdir'])
    if issue['workspace_id'] != context['workspace_id'] or not issue.get('assignee_id'):
        raise context['error']('wrong_issue', 'Use the assigned installation issue in this workspace.')
    context['issue'] = issue
    if context['phase'] == 'uninstall':
        return
    context['retire_only'] = uninstall.inactive(issue, state)
    if context['retire_only']:
        state.setdefault('target', None)
        return
    if context['phase'] != 'finished':
        checkouts(context)
    if issue.get('project_id') and not context['state'].get('stage', {}).get('activated'):
        check_active(issue, 'install')
    reference = {'issue_id': issue['id'], 'filename': 'featssship-config.json'}
    if context['phase'] == 'edit':
        saved = any(row['filename'] == reference['filename'] for row in issue.get('attachments', []))
        if saved and context['args'].event != 'publish':
            preflight(context['repo'], read_config(reference, issue))
        if not saved:
            config = defaults(issue)
            preflight(context['repo'], config)
            write_config(context, reference, config)
            issue = cli('issue', 'get', issue['id'])
    context.update(reference=reference, issue=issue)


def view(context):
    return {'instruction': PROMPT + '\n\nRead the latest configuration attachment: ' + json.dumps(context['reference']) +
            '\nRequested changes: ' + context['state'].get('change_request', 'Prepare the initial configuration.')}


def installer(context):
    return context['issue']['assignee_id']


def confirmation_delivery(context):
    if not context.get('retire_only'):
        context['args'].thread = reply_parent(context)
        return 'member'


def publish(args, context):
    patch = json.loads(args.patch)
    previous = {}
    if 'stage' in context['state']:
        config = stage.publish(context, patch)
        previous = stage.previous_settings(context['issue'])
    else:
        ref = context['reference']
        config = merge_patch(read_config(ref, context['issue']), patch)
        config['directions'] = with_docs(config.get('directions'))
        preflight(context['repo'], config)
        exp_layout.defaults(config)
        write_config(context, ref, config, context['state'].get('change_request', 'Installation settings.'))
        link_config(context['issue_id'], ref)
    context['state']['runtime_path'] = provisioning_path(context['issue'], config, previous)
    if context['issue']['status'] == 'done':
        cli('issue', 'status', context['issue_id'], 'in_progress', '--no-start')
    return {'this_round_reply_guidance': 'End this turn silently.'}


def request_edit(args, context):
    context['state']['change_request'] = args.change_request
    return {'phase': 'stage_edit' if 'stage' in context['state'] else 'edit',
            **handoff_on_save(context, context['issue']['assignee_id'], 'Configuration changes requested.')}


def confirm(args, context):
    if 'stage' in context['state']:
        return stage.advance(args, context)
    if context['state'].get('main_issue_id'):
        return {'phase': 'finished'}
    issue = context['issue']
    config = read_config(context['reference'], issue)
    preflight(context['repo'], config)
    root = create_main(context, config)
    try:
        launch(context['repo'], context['sop_dir'] / 'install.py', config, issue, root, '--initial')
        activate(context, issue, root)
        cli('issue', 'status', context['issue_id'], 'in_review')
    except (ValueError, OSError, RuntimeError) as error:
        context['notice'] = f'MAIN was created but installation stopped. {error} Use next_stage to recover.'
        return {'phase': 'finished'}
    return {'phase': 'finished', 'this_round_reply_guidance': 'End this turn silently.'}


MENU = ('Use update to sync upstream and apply compatible settings in place. Use next_stage to replace or recover MAIN. '
        'Use uninstall to retire the installation.')


def menu(context):
    return {'instruction': context.get('notice', MENU)}


def update(args, context):
    """```dot
    digraph update { validate -> sync -> deploy -> finished; validate -> finished [label="Use next_stage if incompatible"]; }
    ```"""
    issue, ref = context['issue'], context['reference']
    try:
        checkouts(context)
        current = read_config(ref, issue)
        config = merge_patch(current, json.loads(args.patch or '{}'))
        preflight(context['repo'], config)
        main = installed_main(context, config)
        with sync(context, lambda: (config, issue, main)) as (_, _, undo):
            save_update(issue, main, undo, None if config == current else config, context=context)
    except (ValueError, OSError, RuntimeError, LookupError, TypeError, AttributeError) as error:
        context['notice'] = f'Update stopped. {error} Use next_stage to recover or replace MAIN.'


RETIRED = 'This installation is inactive. Use uninstall to check and retire its local resources and issues.'


def choices(context):
    if context.get('retire_only'):
        return ['uninstall']
    phase = context['phase']
    return [name for name in workflow.adjacency[phase] if name != 'uninstall' or phase == 'finished']


def active(render):
    return lambda context: {'instruction': RETIRED} if context.get('retire_only') else render(context)


workflow = Workflow(
    State('edit', PROMPT, initial=True, precheck=observed, view=active(view), options=choices,
          preview='Draft {reference}; requested changes: {change_request}.'),
    Option('publish', 'Publish the draft for outer confirmation.', publish, owner=installer,
           params=(Parameter('--patch', 'JSON merge patch for the settings to change'),)),
    State('outer_decide', 'Confirm configuration.', view=active(stage.review), options=choices, preview='Confirm the published draft.',
          precheck=observed, delivery=confirmation_delivery),
    Option('confirm', 'confirm', confirm, owner='member'),
    Option('request_edit', 'edit', request_edit, owner=('member', installer),
           params=(Parameter('--change-request', 'Changes to make to the configuration'),)),
    State('finished', MENU, precheck=observed, view=active(menu), options=choices, preview=MENU),
    Option('update', 'Sync upstream and apply settings to the current MAIN.', update, owner=installer,
           params=(Parameter('--patch', 'Optional JSON merge patch', required=False),)),
    Option('next_stage', 'Draft the next Install and MAIN pair from the current installation.', stage.start, owner=installer,
           params=(Parameter('--stage', 'Free-form stage name'),)),
    State('stage_edit', 'Draft the successor pair.', precheck=observed, view=active(stage.view), options=choices,
          preview='Tailor both titles, descriptions and settings from the current pair.'),
    State('repair', 'Repair the confirmed stage.', precheck=observed, view=active(stage.repair), options=choices,
          preview='Resolve the reported error and resume the confirmed stage.'),
    Option('resume', 'Resume the confirmed stage after repair.', stage.advance, owner=installer),
    State('retired', RETIRED, precheck=observed),
    State('uninstall', 'Retire this Install and its MAIN.', precheck=observed, view=uninstall.view,
          preview='Check the saved checkout and issue IDs before removing the installation.'),
    Option('remove', 'Delete the owned checkout and mark the saved issues done.', uninstall.remove, owner=installer,
           params=(Parameter('--state', 'Only for a legacy pair without saved installer state: JSON with workdir and main_issue_id.', required=False),)),
    State('uninstalled', 'This installation has been removed.'),
    edges=(
        ('edit', 'publish'), ('publish', 'outer_decide'),
        ('outer_decide', 'confirm'), ('confirm', 'finished'), ('confirm', 'repair'), ('confirm', 'retired'),
        ('outer_decide', 'request_edit'), ('request_edit', 'edit'), ('request_edit', 'stage_edit'),
        ('finished', 'update'), ('update', 'finished'),
        ('finished', 'next_stage'), ('next_stage', 'stage_edit'), ('stage_edit', 'publish'),
        ('repair', 'resume'), ('resume', 'repair'), ('resume', 'retired'),
        ('finished', 'uninstall'), ('retired', 'uninstall'), ('edit', 'uninstall'), ('outer_decide', 'uninstall'),
        ('stage_edit', 'uninstall'), ('repair', 'uninstall'), ('uninstall', 'remove'), ('remove', 'uninstalled'),
    ),
    params=(Parameter('--thread', 'Native trigger comment (optional)', required=False),),
)
