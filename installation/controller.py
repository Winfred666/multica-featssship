"""Draft configuration, collect native outer confirmation and retain installation."""
import json

from featssship import check_active, cli, config_ref, link_config, merge_patch, read_config
from thread import deliver_handoff as artifacts, handoff_on_save, reply_parent, write_config
from sop import Completed, Option, Parameter, State, Workflow

CACHE_VIEW = False

from install import ROLE_DEFAULTS, defaults, execute, managed_servers, update
from role_tools import runtime_path
import stage
from upgrade import bind, checkouts, installed_options, upgrade

PROMPT = ('Adjust the config to match the requested workflow. Keep what already fits. '
          'Ask the human one question only if the context leaves something unclear. ')
COMMENTS = ('Defaults: repository is the target Git URL, not the featssship source. '
            'Each directions entry owns type (dev or exp, default dev), name, scope (paths), Reviewer questions (string list), test_command and branch_prefix; '
            'optional developer_id selects an existing developer agent UUID for that direction. '
            'Developer precedence: delegation item developer_id, then direction developer_id, then the installed global Developer. '
            'replace the list to set all concurrent directions. Missing acceptance questions/test_command must be filled from context. '
            'Roles default to new agents using the installer runtime/model; set role.id to reuse one. MAIN and Developer may share an agent; Reviewer must be distinct from both. '
            'Confirmation installs missing user-local MCP prerequisites and indexes the checkout. Reuse preserves instructions and existing tools. Use mcp_config: {} to opt out. '
            'Each deployment installs private Python parsers for offline Git hooks and pushes changed lint rules to the configured GitHub parent branch. '
            'Blank model inherits the runtime default. Installation creates one MAIN issue; retries and updates use its saved ID. CEO is subscribed. '
            'Keep direction questions separate from review_question_profiles. Preserve custom presets. '
            'For dev, manual defaults to true and seeds the child’s manual label. Only the live label gates human approval. '
            'Experiment directions retain scope/questions; set test_command to evaluate.py, the private canonical score script, not a public shell command. '
            'Never put hidden data, evaluator code or credentials in this shared attachment. '
            'Use a JSON merge patch: objects merge, arrays replace, null removes a field.')


def observed(context):
    issue = cli('issue', 'get', context['issue_id'])
    if issue.get('duplicate_of') or issue['status'] == 'cancelled' or issue.get('status_category') == 'closed':
        raise Completed(RETIRED, target='retired')
    if issue['workspace_id'] != context['workspace_id'] or issue.get('assignee_id') != context['agent_id']:
        raise context['error']('wrong_agent', 'Use the assigned installation issue and installer identity.')
    checkouts(context)
    if issue.get('project_id') and not context['state'].get('stage', {}).get('activated'):
        check_active(issue, 'install')
    reference = config_ref(issue)
    if not reference:
        reference = {'issue_id': issue['id'], 'filename': 'featssship-config.json'}
        if not any(row['filename'] == reference['filename'] for row in issue.get('attachments', [])):
            write_config(context, reference, defaults(issue))
        link_config(issue['id'], reference)
        issue['metadata']['featssship.config'] = reference
    context.update(config=read_config(reference), reference=reference, issue=issue)


def view(context):
    return {'instruction': PROMPT + COMMENTS + '\n\nRead the latest configuration attachment: ' + json.dumps(context['reference']) +
            '\nRequested changes: ' + context['state'].get('change_request', 'Prepare the initial configuration.')}


def outer_owner(context):
    return {'issue_id': context['issue_id'], 'thread': reply_parent(context),
            'id': None, 'content': '/note'}


def publish(args, context):
    patch = json.loads(args.patch)
    if not isinstance(patch, dict):
        raise context['error']('invalid_input', '--patch must be a JSON object.')
    if 'stage' in context['state']:
        stage.publish(context, patch)
        return {'this_round_reply_guidance': 'End this turn silently.'}
    if any(key.startswith('installed_') or key.endswith('_id') for key in patch):
        raise context['error']('invalid_input', 'Use role.id to select an agent; installed_* IDs are maintained by installation.')
    config = merge_patch(context['config'], patch)
    for role in ('developer', 'reviewer', 'delegator'):
        if isinstance(patch.get(role), dict) and patch[role].get('mcp_config') is not None:
            config[role]['mcp_config'] = patch[role]['mcp_config']
    if any(managed_servers(role, config.get(role, {})) for role in ROLE_DEFAULTS):
        context['state']['runtime_path'] = runtime_path()
    else:
        context['state'].pop('runtime_path', None)
    write_config(context, context['reference'], config,
                 context['state'].get('change_request', 'Initial configuration.'))
    return {'this_round_reply_guidance': 'End this turn silently.'}


def request_edit(args, context):
    context['state']['change_request'] = args.change_request
    return {'phase': 'stage_edit' if 'stage' in context['state'] else 'edit',
            **handoff_on_save(context, context['issue']['assignee_id'], 'Configuration changes requested.')}


def confirm(args, context):
    if 'stage' in context['state']:
        return stage.advance(args, context)
    execute(context['config'], context['issue'], context['state'], context['save_state'])
    bind(context, context['issue'], context['state']['main_issue_id'])
    cli('issue', 'status', context['issue_id'], 'done')
    return {'phase': 'finished', 'this_round_reply_guidance': 'End this turn silently.'}


def refresh(args, context):
    update(context['config'], context['issue'], context['state'])


RETIRED = 'This installation is closed. End this turn silently.'


workflow = Workflow(
    State('edit', PROMPT, initial=True, precheck=observed, view=view,
          preview='Draft {reference}; requested changes: {change_request}.'),
    Option('publish', 'Publish the draft for outer confirmation.', publish,
           params=(Parameter('--patch', 'JSON merge patch for the settings to change'),)),
    State('outer_decide', 'Confirm configuration.', view=stage.review, preview='Confirm the published draft.',
          precheck=observed, owner=outer_owner),
    Option('confirm', 'confirm', confirm),
    Option('request_edit', 'edit', request_edit,
           params=(Parameter('--change-request', 'Changes to make to the configuration'),)),
    State('finished', 'Installation retained. Updates and upgrades push changed GitHub lint rules. Act only on an explicit request. Otherwise end this turn.',
          precheck=observed, options=installed_options),
    Option('bootstrap', 'Pause MAIN, wait for running commands to finish, then rebuild all workflows for the saved pair.', upgrade),
    Option('update', 'Refresh the saved MAIN’s delegation, shipping template and installation-managed context; keep in-flight dev-rev copies.', refresh),
    Option('upgrade', 'Merge upstream featssship and run the installer for the active pair.', upgrade),
    Option('next_stage', 'Draft the next Install and MAIN pair from the current installation.', stage.start,
           params=(Parameter('--stage', 'Free-form stage name'),)),
    State('stage_edit', 'Draft the successor pair.', precheck=observed, view=stage.view,
          preview='Tailor both titles, descriptions and settings from the current pair.'),
    State('repair', 'Repair the confirmed stage.', precheck=observed, view=stage.repair,
          preview='Resolve the reported error and resume the confirmed stage.'),
    Option('resume', 'Resume the confirmed stage after repair.', stage.advance),
    State('retired', RETIRED),
    edges=(
        ('edit', 'publish'), ('publish', 'outer_decide'),
        ('outer_decide', 'confirm'), ('confirm', 'finished'), ('confirm', 'repair'), ('confirm', 'retired'),
        ('outer_decide', 'request_edit'), ('request_edit', 'edit'), ('request_edit', 'stage_edit'),
        ('finished', 'bootstrap'), ('bootstrap', 'finished'),
        ('finished', 'update'), ('update', 'finished'),
        ('finished', 'upgrade'), ('upgrade', 'finished'),
        ('finished', 'next_stage'), ('next_stage', 'stage_edit'), ('stage_edit', 'publish'),
        ('repair', 'resume'), ('resume', 'repair'), ('resume', 'retired'),
    ),
    params=(Parameter('--thread', 'Native trigger comment (optional)', required=False),),
)
