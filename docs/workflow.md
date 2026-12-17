# Developing the shipping SoPs

## Source layout and packages

```text
installation/                  Installer and shared config/CLI helpers
delegation/common/             Shared dispatch, batch drafting and GitHub links
delegation/normal/             Normal delegation controller and SKILL.md
  dev-rev/                     Developer and Reviewer shipping procedure
delegation/split/              Experiment context
  devrev_split/                Experiment review, score adapter and MAIN handoff
```

From `installation/`, use `packages.build('installation', destination)`,
`packages.build('delegation', destination)` or `packages.build('feature', destination)`.
[packages.build](../installation/packages.py) copies helpers/child bundles and validates with
`multica sop dev validate DIRECTORY`. Build the installer at the persistent target's
`.agents/skills/multica-featssship-installation/` using the [README commands](../README.md#installer-agent).
[install.deploy](../installation/install.py) then installs MAIN/shipping bundles under `.agents/skills/`.
Dispatch copies dev-rev into each shipping worktree. Local `update` refreshes future copies and preserves the split entrypoint.
`upgrade` rebuilds all four workflows. Both preserve local `config.json` and
existing shipping worktrees.
Installation deploys `split-feature` alongside `feature`; delegation selects the child workflow from each direction type.
The CLI supplies the engine; each SKILL.md declares `metadata: {sop: symbolic}`.

[DiscoverSOPs](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/cli/sop.go#L43-L99)
finds repository-local `.agents/skills/` from the command working directory.
[save_state](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/cli/sop/wrapper.py#L182-L187)
saves that directory in `sop.<name>.workdir`;
[runRemoteSOP](https://github.com/Winfred666/multica-RSI/blob/396df1773ea3629146b3556fd87e4d2c85e868a7/server/internal/daemon/remote_sop.go#L51-L78)
reruns `multica sop run NAME` there with the daemon environment, not the caller's shell.
Keep the recorded directory/bundles accessible to that runtime. Moving a bundle does
not migrate `workdir`; fresh checkouts do not inherit these local files.

## Outer authorization

Multica 0.8.5 (`945d2f35b`) supports one `State.owner` per questionnaire.
`wrapper.state_owner` keeps only `issue_id`, `thread`, `id` and `content` for
addressed states. `Option` has no responder policy. The native callback does
not supply a trusted per-choice respondent identity to the action. A second
agent owner cannot receive only a subset of the pending question's options.

Keep the agent ID blank for installer `confirm`/`request_edit`, batch
`confirm`/`request_changes` and manual `final_approve`/`rework`/`cancel`.
Agent requests need native per-option authorization or a separate restricted
callback into the same pending state. Do not infer human authority from CLI
arguments, the executing agent or comment text. Human addressing alone does
not prove the identity of a direct local CLI caller.

## Shipping flow

Installation separates agent drafting, outer confirmation and retained installation:

```dot
digraph installation {
  rankdir=LR; node [shape=box];
  edit [label="edit: align config with the requested workflow"];
  outer_decide [label="outer_decide: outer decides in this installation issue/current thread"];
  finished [label="finished: retain the active pair"];
  stage_edit [label="stage_edit: tailor two issues and settings"];
  repair [label="repair: installer resolves the reported error"];
  retired [label="retired: history only"];
  edit -> outer_decide [label="publish JSON merge patch; attach config and change context; end turn silently"];
  outer_decide -> edit [label="request_edit: one change request for agent drafting"];
  outer_decide -> finished [label="confirm: validate, set up roles/local skills and create/reuse MAIN"];
  finished -> finished [label="bootstrap: install locking on an idle existing pair"];
  finished -> finished [label="update: refresh saved MAIN's local delegation and owned context"];
  finished -> finished [label="upgrade: merge upstream and redeploy"];
  finished -> stage_edit [label="next_stage: seed a separate draft"];
  stage_edit -> outer_decide [label="publish"];
  outer_decide -> stage_edit [label="request_edit for a stage"];
  outer_decide -> retired [label="confirm stage: verify and switch pair"];
  outer_decide -> repair [label="stage error"];
  repair -> retired [label="resume"];
  repair -> repair [label="unresolved"];
}
```

Installer `edit` drafts the saved JSON; ask one human question only for unresolved choices.
`publish` attaches the config/change request and enters the native questionnaire in
this installation issue/current thread, then ends the turn silently. Outer `confirm`
executes installation; `request_edit --change-request` returns to drafting.
Drafting creates no roles, local skills or MAIN. The JSON role key is `delegator`.
Independent MAIN receives only the `featssship.config` owner/filename reference;
CEO is subscribed. Saved MAIN/agent IDs survive retries. In `finished`,
[update](../README.md#update) preserves settings, MAIN identity, delegation progress
and in-flight dev-rev copies. Installation does not publish
platform skills or change agent skill assignments. MAIN runs from the persistent
target root; shipping roles use their prepared issue worktree.

Attachment revisions temporarily replace unavailable native mutable deliverables.
`featssship.py` isolates upload and authenticated download/read, with TODOs for native
update/preview. Draft publications carry the change request beside the attachment;
other revisions render empty. The engine publishes the outer questionnaire after the final action. Readers select the latest matching owner/filename. References
remain valid after edits, across issues. Serialize edits; immutable attachments
provide no compare-and-swap. Old revisions remain history.
See [README](../README.md#configuration) for editing.
The installer action graphs live in [its controller](../installation/controller.py).

An [older installation](../README.md#existing-installations) with a rebuilt
installer has no local pair binding. It offers only `bootstrap` until all four
workflows pass verification. The installer checks active MAIN runs. Operators
keep new work paused because old commands cannot acquire the project lock.

For a [next stage](../README.md#next-stage), the installer publishes the proposal
under a separate filename. Confirmation checkpoints the two independent backlog
issues, installs the confirmed JSON on the new Install and links both successors
to it. Each retains its original agent. The successor installer starts in
`finished` with the new MAIN and target workdir, without an old question or thread.

[Upgrade](../installation/upgrade.py) merges the source recorded in the
installer’s `source.json`. Only divergent source histories need a temporary
Git worktree. The shared target remains in place outside task workspaces.
Both paths call [install.deploy](../installation/install.py) and the same project
script. MAIN actions hold a shared project lock. Upgrade holds it exclusively
through installed workflow checks or rollback. Both checkouts read the same
`.multica/featssship/<project-id>.json` binding. Retirement moves older duplicate
links to the latest pair because Multica allows one level of duplicates.

MAIN runs one sequential batch with `--thread <request UUID>` and optional
`--config '{"issues":[{}]}'` (one default item). Agent-owned `edit` shows a JSON
working copy. `refresh --config-file PATH` validates and publishes the whole batch,
including its first publication, then enters addressed-owner `outer_decide`. The final
refresh action requests one short paragraph naming only fields changed in this
revision and linking the current attachment. Edit only `issues`; `resolved` is
regenerated from installation settings and item overrides, never consumed as
input. The engine publishes the questionnaire in the current MAIN thread.
Outer `confirm` dispatches the batch. `request_changes --change-request TEXT`
saves the request in `edit` and wakes MAIN once in the original batch thread.
The revised batch still needs human confirmation. Partial failures retain
checkpoints so `confirm` can retry without restarting successful children.
Once a child exists, resume dispatch rather than editing or refreshing.

MAIN passes a short name;
the configured direction prefix formats the feature branch. The child uses its
prepared issue worktree for one shared [procedure](../delegation/normal/dev-rev/controller.py).

The controller registers each action once and binds routing with native
`Workflow(edges=((source, destination), ...))` pairs as the sole topology.
Branch selectors return outgoing destination names; the integration-result
diamond uses the preceding action’s phase. No target, route-map or static-choice
declarations duplicate the pairs. The CLI compiles the DEBUG HTML from this graph,
including the nested approval and integration-result diamonds.
State retry loops pause normally; no local graph adapter or renderer is used.

Both roles use the current issue folder and the same metadata record. The native
agent ID guards each phase. MAIN's `name: tree-horizontal-more` plus installed
`branch_prefix: feat/frontend` binds `feat/frontend/tree-horizontal-more` before dispatch.
Developer owns develop; Reviewer owns review and integration recovery. Manual approval
is addressed to MAIN's delegator. Neither role names or creates the branch.
Later actions reject another branch or repository; review rejects a changed submitted HEAD.
Integration accepts the approved revision or its scripted rebase checkpoint, not unrelated source edits.
Dispatch prepares the selected local branch and one issue-owned worktree.
For dev, the item’s `manual` boolean overrides the installation default of true.
MAIN uses it once to set the initial child label. At dispatch MAIN reserves a
remote branch for children carrying `manual` and records it in `git_remote_branch`.
The first push leases the base and corrections lease the prior remote submission.
Integration verifies that submission and deletes the owned ref with a lease,
even if the label was removed. Adding the label later creates no remote branch.

### Live manual approval

Change the child’s `manual` label during development or review, including after
submission. No JSON edit or redispatch is needed. Reviewer approves the exact
submitted revision. One `issue label list` result controls both routing and reply
guidance. A failed read stops approval. With the label, MAIN’s delegator receives
the human questionnaire. Without it, the same `final_approve` action runs directly.

While waiting, Multica’s [`issue.labels_changed` trigger](https://github.com/Winfred666/multica-RSI/blob/8bc16cbb3faa9d9f0d0021064e1b905b83481d41/server/migrations/520_collaboration_wakeup_events.up.sql#L153-L162)
wakes Reviewer on any child label addition or removal. It starts an agent run,
so Reviewer runs `multica sop run multica-featssship-develop-review final_approve --on-label-change <approved-commit>`
in the prepared worktree. The command checks the Reviewer, saved revision and
current labels. An unrelated edit leaves the same question pending. Removal
resumes integration with the usual verification and checks. Leaving the wait
removes the wakeup. Multica can pause a rule after 12 runs in an hour and
defaults to 20 runs per continuous event rule. If the rule pauses or permissions
prevent registration, Reviewer can run the same command after removal.
The human questionnaire remains available.

### Integration and recovery

The feature saves its original child reply thread, creating one on first submission
if needed. Native callbacks run in that thread; approval, conflict and completion
cards display separately under MAIN's linked `dispatch_thread`.
Outer approval directly runs the same action; outer rework mentions Developer in
the saved child thread. The engine runs the action and the
integration-result diamond until a State is reached. Integration checks the exact approved HEAD, rebases/tests,
and fast-forwards local main in its clean existing worktree (or atomically advances
its unoccupied ref). A clean rebase hash change alone retains approval and updates
the integrated revision. No feature worktree changes branch. The integration-result
diamond routes all unsuccessful outcomes, including conflicts and rejected pushes,
to Reviewer evaluation and recovery. `rework` selected by Reviewer or outer returns to develop
for fresh submission, review and any required outer approval. Rebase conflicts retain
the interrupted rebase; Reviewer chooses rework when Developer corrections are
needed. Success continues directly through parent push, local feature cleanup and MAIN delivery, then retains `done`
for an explicit outer-requested amendment without another review loop. Completion
reply guidance only requests silent exit; later `done` guidance states the feature
is already pushed and offers amendment.
A rejected push leaves the local feature branch, worktree and bundle intact for
Reviewer recovery. There is no reported state, final-state action or finish command.

Cancellation is available in develop and review for scope, Git/version
infrastructure or edit-budget blockers, and in manual_approve for outer
cancellation. Preserve or commit edits first. The script deletes the local
feature tree/branch, marks the issue cancelled and enters finished without tests,
integration or pushes. Reviewer may invoke this fixed cleanup but remains
read-only for source; approved integration runs the scripted checks. Human acceptance owns done.

State owners resolve native `{id, name}` in the wrapper for actor checks,
handoffs and tiny HTML labels.

The CLI saves the destination and closes the answered questionnaire before the
[`artifacts` hook](../installation/thread.py) delivers the handoff. Submission and
rework send one ordinary mention to the other agent. The sender ends the turn.
Multica [suppresses a task's self-mention on its own issue](https://github.com/Winfred666/multica-RSI/blob/8bc16cbb3faa9d9f0d0021064e1b905b83481d41/server/internal/handler/comment.go#L3439-L3445).
When both the executing agent and issue match the destination, the hook creates
one `at` wakeup in the saved thread with the workdir and bare SoP command.
A failed manual publication wakes Reviewer in `integration_error`. A Reviewer
already running integration receives those choices directly. A refused
wakeup or mention fails the command with the reason and leaves the saved state
available for resumption.

The final review action entering addressed approval returns minimal
reply guidance to explain the changes and end the turn. The engine publishes and
forwards its ordinary questionnaire; no separate wait comment, comment-scanning
approval gate or responder restriction is added. Amendment still requires a separate
explicit outer request. Completion reports to MAIN remain receipt-only `/note`
comments under the original dispatch thread, without mentions or steering. Failures remain errors.
Wrong-role calls exit nonzero on stderr without JSON or writes.

Select `review` to inspect the request, scope and selected questions.
The installation direction's `questions` apply by default; a delegation `questions`
list replaces them. Fresh installs prepend the configured Q1 once: `simplify`
for refactor/simplify titles, `minimal` otherwise, unless the item selects a
`review_question_profile`. Existing installations without profiles retain their
questions. Reviewer returns one `--finding` with `approve` or `rework`.
Question order is presentation order, not per-question stepping or parallel tasks.

The HTML graph comes from `Workflow`; action docstrings explain local logic.
`DEBUG` defaults to `true` in the source bundles and newly built packages' `config.json`.
During native runs, each state change or completion publishes an HTML graph
highlighting the actual resulting state. Selecting a node only inspects its
guidance; it does not advance the workflow. Package rebuilds retain existing
settings, including `DEBUG: false`, so enable `DEBUG` explicitly in older packages.
The CLI uploads the config and graph as independent artifacts, soft-linked via
issue metadata `independent_artifacts`, not ordinary issue-owned attachments.
The graph updates on state changes/completion, not every recall. Publication
failures are written to stderr and do not by themselves fail the SoP. No renderer service
is required. Callbacks use `multica sop run NAME`; the CLI resolves repository-local
skills before installed skills.

Implementation note: delegation declares `edit` and `outer_decide`; runtime-owned `FINISHED`
is the ringed-circle target that deletes only its SOP key and emits callback-free
exit guidance. See `multica sop dev docs` for completion modes.

## Split experiment flow

```text
MAIN: delegation (same native batch confirmation)
  -> Reviewer exp issue: ready -> prepare -> develop (addressed to Developer)
       -> Developer exp issue: commit variant -> candidate_ready --summary TEXT
     -> review -> measure -> report -> submit --review TEXT -> manual_approve
          Approve -> MAIN integration -> verified publication -> both done
          Rework  -> develop on the same branch
          Cancel  -> both cancelled
```

MAIN supplies the Reviewer thread via `--thread`. Reviewer prepares a Developer
thread. The engine publishes the questionnaire on the Reviewer issue and
forwards the link with a Developer mention. Developer answers `candidate_ready`
via `!sop-remote` on the linked question. Multica executes the callback as
Reviewer on the Reviewer issue. The callback pins the Developer commit, links
the answered question and wakes Reviewer once in the original thread. Reviewer
resumes `review` in the saved SoP workdir. The candidate stays in the Developer
worktree.

Reviewer submits the measured report before the engine forwards a single
human questionnaire to the original MAIN thread. Both issues stay `in_review`.
The card contains only the decision. Resuming reuses the report and question.
The callback checks the native member reply to the active question on the
Reviewer issue. The `manual` label has no effect on experiments.

**Approve** hands the pinned commit to MAIN after the decision is saved.
From the MAIN issue, its assigned delegator runs the following command in
the target checkout. The Reviewer issue still owns the checkpoint.

```sh
multica sop run multica-featssship-devrev-split integrate --issue "$REVIEWER_ISSUE_ID"
```

The split package reuses dev-rev's worktree checks, push, local parent update
and cleanup. If main advanced, MAIN replays the measured change from its
original base, keeping the candidate branch intact. It saves the publication
commit before pushing, fetches main again and verifies the commit and its
changes are still present. Only then does it record `integrated` in the
evaluation, close both issues and release the worktree and branch. On conflict,
rejection or failed verification, preserve the pair and retry the same command
after resolving the blocker. An already published revision skips the push.
No DEV issue or new evaluation is needed.

**Rework** returns both issues to `in_progress` and asks the same Developer for a
changed candidate. Reviewer measures the revision once and submits a new report
for a fresh decision. **Cancel** closes both as cancelled and releases the local
experiment without changing main.

The existing owner/filename/index config links resolve installation roles,
directions, scope and questions. Developer receives the same public reference,
not a copy containing hidden data. No evaluator path, inputs, command output or
credential is published in those attachments, comments, candidate worktrees or
SoP state. Public direction `test_command` must be `evaluate.py`; no shared
shell command is executed for scoring. Existing normal test commands are unchanged.

The callback checks the saved Developer worktree, configured branch and clean
status, then pins the full HEAD. The prepared base must be an ancestor and its
tree must differ. Each variant keeps its own candidate, route and measurement.

An exp direction can provide an `experiment` object. An individual batch item
can override its fields. Set `pipeline` to a repository-relative path only if
the project requires that file. With `require_pipeline: true` and no configured
path, the callback uses the Developer issue's existing `pipeline` metadata.
It checks the file type at the pinned commit without reading or uploading the
source. The path stays out of workflow state and reports. Other projects skip
this check entirely.

Set `visual_attachment` in the experiment settings or Developer issue metadata
to select a linked image. Otherwise the callback looks for one among the issue's
independent artifacts and attachments. Set `require_visual` to require an image.

Set `experiment.baseline_score` to a measured numeric baseline for this comparison,
or record `baseline_score` on the Reviewer issue. `measure` requires this baseline
before reporting and reuses a saved candidate score. It shows both scores,
route and direction questions before Reviewer writes `--review`. The durable
`featssship.experiment_evaluation` metadata retains the raw result, measured
baseline, base and candidate commits, variant, route, link to the Developer
answer and any visual.

MAIN gets one `/note` in the original dispatch thread. Follow the
[corrected B1 report](/research/issues/R-939#comment-01a27976-8c0e-76a2-8275-451f1af3d7b7):
lead with the conclusion, strongest measured comparison and material tradeoff
in one self-contained paragraph. The second links the native Developer answer,
copies the Developer's method and public checks verbatim, and links the candidate
record and any visual. Keep pipeline source, paths and links out of both paragraphs.
Omit raw JSON and protocol transcripts.

### Private evaluation boundary

The current daemon task credential is **not** a filesystem sandbox. Distinct
agents on the same Unix UID can read each other's known paths, including 0600
files. A second folder/runtime ID or instructions alone cannot hide inputs.
Scoring therefore fails closed until an operator provisions dedicated,
unprivileged Developer and Reviewer Unix accounts and binds their existing
agents to runtimes running under those accounts. Neither account may switch to
the other, use sudo/docker/host-admin access, or share private mounts. Do not
reconfigure agents automatically. Native task API scopes and issue visibility
are not used to store secrets.

On the Reviewer's host the operator supplies
`/etc/multica-featssship/split/<reviewer-agent-UUID>.json`:

```json
{
  "reviewer_uid": 1201,
  "developer_uid": 1202,
  "developer_id": "<actual Developer agent UUID>",
  "reviewer_runtime_id": "<actual Reviewer runtime UUID>",
  "developer_runtime_id": "<actual Developer runtime UUID>",
  "evaluators": {"<installed direction>": "/private/reviewer/evaluation"}
}
```

These are schema examples, not configured identities. The two policy directories
and file must be root-owned and not group/world writable. Do not put hidden
inputs in the policy. It binds actual runtime accounts, not their display names;
the operator must verify and maintain those bindings. The adapter checks the
calling UID, distinct non-root Developer UID, agent/runtime bindings and private
directory ownership/mode. The CLI cannot attest a remote process's Unix UID;
root-owned host policy is the trust anchor. The existing same-user runtime
layout does not satisfy this policy and is not claimed to be isolated.

Each evaluator directory is Reviewer-owned mode **0700**; Unix DAC denies the
Developer account traversal regardless of group membership. It contains the
real hidden inputs and trusted Reviewer-owned `evaluate.py`, not group/world
writable. Keep the directory outside repositories and Developer-accessible
mounts. No hidden assets are included in a built bundle. There is no connection
to any deleted hidden-test repository.

The canonical invocation, in that private directory, is:

```text
python3 evaluate.py --candidate /private/temporary/candidate.tar
stdout: {"score": <finite JSON number>}
```

`score.py` exports the exact submitted Git commit as a tar archive, never the
mutable working tree. `evaluate.py` is trusted evaluation code, not candidate
code. It may inspect the archive directly. If it executes candidate code, the
operator-provided evaluator must run that code in an OS sandbox with **no hidden
files, Reviewer credentials, host access or network** and pass only public test
inputs. The adapter does not execute candidate code or provide that sandbox.
Do not enable executable candidates without that boundary. Reviewer runs the
adapter in `measure`, which accepts only `{"score": <finite number>}`, excluding
booleans and extra fields. Only that score leaves the evaluator;
private stdout/stderr and failures are withheld.

The action saves `evaluation_attempted` before starting the canonical process.
No retries after evaluator failure, malformed output or interruption. Missing
policy/inputs can be supplied before the first attempt. An interrupted attempt
without a saved score has no result. Neither experiment role merges or pushes
to main. MAIN publication never invokes the private evaluator.
