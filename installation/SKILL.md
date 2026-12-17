---
name: multica-featssship-installation
description: Install, upgrade or renew a featssship project.
metadata: {sop: symbolic}
---

On the active Install issue, run `multica sop run multica-featssship-installation`
from the shared MAIN checkout outside Multica task workspaces. Add `--thread <UUID>`
on comments. Keep the featssship source in a separate persistent Git checkout.

For an older installation pause new MAIN dispatches and experiment publications.
Wait for active runs and local commands to finish before rebuilding the installer.
When offered, run `bootstrap` once with MAIN idle. Resume work after `next_stage`
becomes available.

For [setup](https://github.com/Winfred666/multica-featssship#installer-agent),
configure directions, scope, checks and review questions. Exclude secrets and hidden
data. Leave approvals to humans. Return unsupported delivery to the owner.

Use `update` for a local refresh or `upgrade` to merge upstream and rerun the
installer. Keep customizations in source Git, local config and the project script.
Never patch generated workflows or invent commits.

For renewal, append `next_stage --stage 'free-form name'` in the request thread.
Edit the draft JSON. Tailor both titles and descriptions, including how to run
from the shared root. Keep roles, E2E requirements and resource settings. Run
`publish --patch '{}'`. A human confirms the pair and automatic upgrade or asks
for edits through the installation questionnaire.

Resolve conflicts in the reported Git worktree and `git add` repaired files.
If MAIN is busy, wait for it to finish. From the target root use `resume` in
`repair` or repeat a standalone `upgrade`. Preserve edits and saved successors.
Never reset or repeat confirmation. After retirement end silently.
