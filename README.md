# multica-featssship

MAIN delegates; Developer implements and tests; Reviewer reviews and ships.

## Install

Requires Python 3.11+, Git and authenticated `multica` with `sop run` support.
Assign an installation issue in the target project with the target repository,
directions and known role/runtime choices. Review the saved JSON in the native
questionnaire: `confirm` installs; `request_edit` returns to drafting.
Confirmation creates/reuses the MAIN issue, sets up roles/local skills and subscribes CEO.
MAIN and Developer may reuse the same agent; Reviewer must be distinct from both.

### Role tools

Review `instructions` and `mcp_config` before confirming. For a new role,
replace either field independently. Supply the complete `mcp_config` object
(`mcpServers` keyed by name), or `{}` to opt out. Never put credentials in
shared settings. The installer passes MCP settings via stdin.

Confirmation uses the drafting agent's runtime PATH. Run the installer on the
same Linux Codex or Claude runtime as the roles. It reuses installed commands,
otherwise uses the runtime user's npm and Playwright caches. Missing Node/npm
use a private Python venv with `nodejs-wheel`; missing CodeGraph installs under
`~/.local/share/featssship`. Downloads require registry access. No sudo or
workspace MCP library changes.

- Developer: CodeGraph and Context7. Confirmation indexes or syncs the confirmed
  checkout and excludes `.codegraph/` locally. Dispatch uses the checkout’s local
  Git setting `featssship.codegraph` to index each new Developer worktree separately.
- Reviewer: Playwright with vision, screenshots and PDF export. Uses local
  Chrome or Chromium, downloading Chromium if absent.

Reusing an agent preserves instructions and existing bindings. Confirmation adds
only missing defaults to readable configurations. Redacted configurations stay
untouched: verify server names with a member and check the agent's live tools.
`update` does not change agents or provision tools.

### Installer agent

Build from the persistent source into the target checkout. Substitute your
paths and verify the destination in `multica sop list` before running the SoP.

```bash
cd /persistent/source/installation
python3 -c "from packages import build; build('installation', '/persistent/target/.agents/skills/multica-featssship-installation')"
cd /persistent/target
multica sop list
multica sop run multica-featssship-installation
```

On comments add `--thread <trigger UUID>`. Callbacks need the saved `workdir`
and local `.agents/skills/` on every runtime. Shell-only paths do not persist.

### Project customization

Configure [directions](#configuration) first with `scope`, `test_command` and
review `questions`. Return unsupported delivery modes to the owner. Never
fabricate commits or patch generated bundles or issue-local controllers.

Preserve native questionnaires, routing, role separation and human decisions.
Manual approval offers only **Approve, Rework, Cancel**. No diff, transcript
or extra prompts. Keep the explained diff table only in the Developer report.

Set `project_extension` to an existing file or omit it to use an optional
`project.py` beside [install.py](installation/install.py). Install and update
call `install(repo, config)`. Optional `main_description(description, config)`
sets MAIN text unless `preserve_main_content` is true. Neither runs per branch.

Use small project scripts only to prepare or release issue-owned resources.
Before setup or recycling, verify the repository’s `origin` and remote parent tip.
Use `git worktree list --porcelain` to match the assigned branch to
`<git-common-dir>/featsship/<issue-id>`. Stop on mismatch. Preserve shared resources.

### Update

1. After approval and merge, use each runtime’s original installer issue and
   target root. Stop if the installer lacks a saved MAIN or rebuilding would
   overwrite local integrations. Never create another MAIN.
2. Fast-forward the clean source checkout to published `main` with
   `git -C /persistent/source pull --ff-only origin main`. Verify the tip and
   [rebuild in place](#installer-agent). From the target root run
   `multica sop run multica-featssship-installation update`.
3. Compare the installer, delegation and dev template from `multica sop list`
   with published source. Verify [dispatch](delegation/normal/controller.py)
   copies the target’s `.agents/skills/multica-featssship-develop-review/`
   into new worktrees with the three choices above. Confirm IDs, settings,
   integrations, active worktrees and checkpoints stayed intact. Report the
   verified revision and paths or a blocker per target.

## Shipping overview

Describe a batch of issues on MAIN. MAIN drafts one `{"issues":[...]}` config
(default: one item). Download and edit the whole JSON, then use
`refresh --config-file PATH` to publish it. The native questionnaire in the same
issue thread lets a human confirm dispatch directly or submit one batch-change
request to MAIN for drafting. Partial batches retry with `confirm` without
recreating children; do not edit a batch once a child exists.
Reviewer approves or requests corrections in the same feature issue, then owns
approved integration, push and completion. Developer handles source corrections.

DEBUG mode publishes HTML state graphs during runs. See [workflow details](docs/workflow.md)
for development and protocol documentation.

## Configuration

The installer owns `featssship-config.json`: repository, parent branch, roles,
directions, manual default and optional sandbox settings. Batch items contain
request-specific overrides; universal defaults still come from the installer.
For dev children, `manual` sets the initial `manual` label. An item boolean
overrides the installation default of `true`. You can add or remove the label
on the child even after submission. When Reviewer approves, a labelled child
waits for a human decision. Otherwise integration starts immediately.
Both paths require independent review and the configured checks.
[Removing it while waiting](docs/workflow.md#live-manual-approval) wakes Reviewer
to resume the approved revision. Experiments always require human approval.

Fresh installs provide `review_question_profiles`: `simplify` for `simplify:`
and `refactor:` titles, `minimal` otherwise. Set `review_question_profile` on
an item to select another configured preset. Q1 precedes direction questions.
Updates preserve existing profiles and questions. Edit `issues` only: each
publication rebuilds the attachment's `resolved` snapshot for review.

Installation, batch and manual review questionnaires remain human-addressed.
[The installed CLI cannot authorize agents for individual choices](docs/workflow.md#outer-authorization).

Set `directions[].developer_id` to an existing agent UUID in the installer config:

```json
{"directions": [{
  "name": "frontend", "type": "dev", "developer_id": "DEVELOPER_UUID", "scope": "src/ui/",
  "questions": ["Does the UI match the requested behavior?"],
  "test_command": "git diff --check", "branch_prefix": "feat/frontend"
}]}
```

Precedence: delegation-item `developer_id` > selected direction `developer_id` >
installation-wide Developer. Submit with `publish --patch '<JSON>'`; outer still
confirms installation. The directions array replaces the whole list, so retain
existing directions, scopes and questions.

Draft publication writes config revisions; confirmation checkpoints role IDs in
metadata without publishing config. Use the latest draft and serialize edits.

### Split experiments

Set `directions[].type` to `exp` for experiments or `dev` for shipping (the default).
Both types can share one installation and batch. Direction names, scopes and review
questions still apply. For exp directions, `test_command: "evaluate.py"` names the canonical private
score script rather than a public shell test.

MAIN creates one Reviewer `exp` issue per named variant. Reviewer prepares a
Developer child. Developer commits on the prepared branch and answers the native
`candidate_ready` questionnaire with `--summary` only. Describe the method and
public checks in one short paragraph. The callback pins HEAD and keeps the
linked image when available. Any required pipeline stays in Git.

Supply a measured `baseline_score` in the experiment settings or Reviewer issue
metadata. Reviewer runs `measure` once per revision, then `submit --review TEXT`
with a conclusion-first paragraph comparing measured results and the tradeoff.
MAIN receives that paragraph, the original Developer route, the candidate record
and any linked visual. Raw scores stay in Reviewer metadata.

The original MAIN thread shows the report followed by one human decision.
**Approve** asks MAIN to publish the measured candidate and verify it on current
main before closing both issues. **Rework** sends the same pair back for a
revision and fresh approval. **Cancel** closes both without publication.
Only MAIN integrates. [Retry a failed publication](docs/workflow.md#split-experiment-flow)
without repeating measurement or creating a DEV issue.

Real evaluation code/data and a dedicated Unix-account boundary must be supplied
before scoring. Different agent IDs or folders are not isolation. See the
[private evaluation contract](docs/workflow.md#private-evaluation-boundary).

感谢 [LINUX DO](https://linux.do/) 社区的支持。

## Branch environments

Normal dispatch preserves existing branch environments. It links missing ignored
`.env*` files to MAIN's ignored originals; tracked examples and existing files stay
untouched. No secret values enter the delegation config or tracked files.

For identical package.json, package-lock.json and .npmrc, installed MAIN npm
modules seed one reusable snapshot in Git's common `featsship-envs/` directory.
New children link to that snapshot, not mutable MAIN node_modules. Different
inputs or missing MAIN modules run isolated `npm ci --include=dev` using npm's
normal cache. Installation failure retains the child/worktree for dispatch retry.
Existing Python environments are not changed.

**Before changing dependencies or running npm install/ci in a linked child:**
check `test -L node_modules`, unlink only that symlink (`unlink node_modules`),
then run `npm ci --include=dev` for the current lockfile before npm install.
Never install into or edit the shared snapshot. MAIN installs use MAIN's own
node_modules, so cannot invalidate an existing snapshot. Detach a linked .env
before branch-specific edits; otherwise edits intentionally affect MAIN's file.
