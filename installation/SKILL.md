---
name: multica-featssship-installation
description: Install featssship, update MAIN, start a new stage or retire an installation.
metadata: {sop: symbolic}
---

Prepare the callback environment to pass [`preflight()`](./guardrails.py)
and its Python check, [`check_python()`](./project_python.py).

On the active Install issue, run `multica sop run multica-featssship-installation`
from the shared MAIN checkout outside Multica task workspaces. Add `--thread <UUID>`
on comments. Keep the featssship source in a separate persistent Git checkout.

In `edit`, use `publish --patch '<JSON>'` to propose changes to
`featssship-config.json` attachment. Set the repository, live role IDs or creation settings
and full directions list with scope, checks and review questions. Exclude secrets
and hidden data. See the [Install controller](./controller.py) for draft actions.

For EXP projects, include `bench_anchor` as a normal `dev` direction.

After installation choose one action on request.

- `update` merges upstream and applies the current settings immediately. Use
  `--patch '<JSON>'` for compatible edits. Keep MAIN and all three role IDs.
  If update stops, report the reason and offer `next_stage` for recovery.
- `next_stage --stage 'free-form name'` starts a replacement in the request
  thread. Edit both issues and settings in the draft, including any changes to
  repository, roles or directions. Run `publish --patch '{}'` in `stage_edit`.
  One human confirmation syncs upstream and replaces the Install and MAIN pair.
- `uninstall` on the original Install shows the target and linked MAIN. Use it
  for unbound, cancelled or superseded installations, not `update`. Only on
  an explicit removal request, run `remove` on the installer host to delete
  the owned checkout, hooks and worktrees and close the original issues.
  Retry `remove --issue INSTALL_ID` from the separate source checkout with
  `MULTICA_SOP_SKILL_ROOTS="$PWD"` if interrupted. Preserve replacement pairs.

Resolve conflicts in the reported Git worktree and `git add` repaired files.
From the target root use `resume` in `repair` or repeat `update` from the menu.
Keep customizations in source Git, local config and the project script.
Preserve edits and saved successors. Never reset or repeat confirmation.
Report incomplete removal. Only `uninstalled` confirms cleanup.
