# multica-featssship

MAIN delegates; Developer implements and tests; Reviewer reviews and ships.

## Install

Requires Python 3.11+, Git and authenticated `multica` with `sop run` support.
Assign an Install issue in the target project. Give the installer the target
repository, directions and known role IDs. Review `featssship-config.json` and
choose `confirm` or `request_edit`. Confirmation checks the checkout and live
agents, creates MAIN, subscribes CEO and installs local skills. MAIN and
Developer may share an agent. Reviewer must be distinct from both.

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

Reusing an agent preserves instructions and existing tools. Confirmation adds
only missing defaults to readable configurations. Redacted configurations stay
untouched: verify server names with a member and check the agent's live tools.

### Installer agent

Use two separate persistent Git checkouts outside Multica task workspaces,
one for featssship source and one for target MAIN. This also applies when
installing featssship for itself. Keep MAIN on its configured parent branch.
Give both runtimes access to the same paths across issues.

```bash
cd /persistent/source/installation
python3 -c "from packages import build; build('installation', '/persistent/target/.agents/skills/multica-featssship-installation')"
cd /persistent/target
multica sop list
multica sop run multica-featssship-installation
```

On comments add `--thread <trigger UUID>`. Callbacks need the saved `workdir`
and local `.agents/skills/` on every runtime. Shell-only paths do not persist.
When running directly from `installation/`, the source Git checkout serves as
the upstream. Sync uses a private clone under `.multica/featssship/`.

Until MAIN is created, use `request_edit` to revise any setting, including after
a failed attempt. In `edit`, the installer sends the draft for human confirmation
with `publish --patch '{"delegator":{"id":"AGENT_UUID"}}'`. Use the target origin
for `repository` and the complete `directions` list. Replace archived IDs or use
`null` to clear an ID and supply the new agent's settings.

### Project customization

Configure [directions](#configuration) first with `scope`, `test_command` and
review `questions`. Return unsupported delivery modes to the owner. Never
fabricate commits or patch generated bundles or issue-local controllers.

Preserve native questionnaires, routing, role separation and human decisions.
Manual approval offers only **Approve, Rework, Cancel**. No diff, transcript
or extra prompts. Keep the explained diff table only in the Developer report.

Set `project_extension` to a persistent script or keep `project.py` beside the
installed `install.py`. Add repository links or hooks in `install(repo, config)`.
Every deployment passes `install_issue_id` and `main_issue_id`. Make setup safe to repeat with
new or previous IDs. Initial install can use an optional
`main_description(description, config)` unless `preserve_main_content` is true.

Use small project scripts only to prepare or release issue-owned resources.
Before setup or recycling, verify the repository’s `origin` and remote parent tip.
Use `git worktree list --porcelain` to match the assigned branch to
`<git-common-dir>/featsship/<issue-id>`. Stop on mismatch. Preserve shared resources.

### Existing installations

On Install, choose `update`, `next_stage` or `uninstall`. Run the first two
from the active shared target root.

#### Update

`multica sop run multica-featssship-installation update` merges featssship
`upstream/main` (or `origin/main`) and applies the current `featssship-config.json`
immediately. Append `--patch '{"manual":false}'` to change a setting. MAIN, role
IDs, child worktrees and local `config.json` files stay in place. An unusable
MAIN or incompatible edit returns you to the menu for [next_stage](#next-stage).

#### Next stage

```bash
multica sop run multica-featssship-installation next_stage --stage 'Release 2 / 客户验收' --thread REQUEST_UUID
```

To replace or recover MAIN, edit both issues and their `settings` in `stage_edit`.
Change the repository, roles or directions as needed. Match the checkout to the
new origin and branch. Run `publish --patch '{}'` for review. One human `confirm`
syncs upstream, deploys a new Install and MAIN, then retires the originals.

On a merge conflict, resolve the reported files in the indicated worktree and
stage them with `git add`. From the target root, repeat `update` or use `resume`
in stage repair to reuse the confirmed draft and saved issue IDs.

#### Uninstall

Run on the original installer host as the assigned installer. Use the **old
Install ID**, including for unbound OKF-brain, superseded Pop!_OS RSI or
cancelled Ding_FI. The separate featssship source can run the installer even
when the target bundle is outdated or already gone:

```bash
cd /persistent/source
export MULTICA_SOP_SKILL_ROOTS="$PWD"
multica sop run multica-featssship-installation uninstall --issue INSTALL_ID
```

Check the saved target and MAIN ID. Back up anything you need, including
uncommitted changes. **`remove` deletes the entire managed local checkout**,
including its Git hooks and `.git/featsship/` worktrees.

```bash
multica sop run multica-featssship-installation remove --issue INSTALL_ID
```

For a legacy cancelled pair without installer metadata, first run the bare
command with `--issue INSTALL_ID` to initialize it. Enter `uninstall`, then add
`--state '{"workdir":"/original/target","main_issue_id":"MAIN_ID"}'` to `remove`.
MAIN must link back to Install. The local pair record or legacy delegation
`installation.json` must identify both issues. An installed skill alone does
not prove ownership. A cancelled draft that never created MAIN can retire
Install alone if a replacement owns the checkout. If ownership is unclear,
stop and preserve the checkout. No project lookup or settings download is required.

Removal checks Git ownership and refuses unrelated worktrees. A replacement
pair keeps its shared checkout. Otherwise the installer checkpoints and renames
the target and removes its source link. Before deleting the renamed tree, it
records the installer host and parent directory identity. If deletion finishes
but saving the result fails, retry `remove` from the separate source on that
host with the same Install ID. A missing checkout alone is not proof of cleanup.
The installer verifies both paths are absent before marking MAIN and Install
`done`. The separate source, remote and external project hooks stay intact.
Only `uninstalled` confirms completion.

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

Each batch keeps its `featssship-config.json` attachment and role IDs from the
first draft through review, dispatch and child execution. `update` applies to new
batches. Existing children keep their settings when `next_stage` replaces MAIN.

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

The batch item's `developer_id` takes precedence over the direction's
`developer_id`, which takes precedence over the installation-wide Developer.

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
