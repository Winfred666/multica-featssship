---
name: multica-featssship-installation
description: Install or update featssship in an assigned installation issue.
metadata: {sop: symbolic}
---

In the original installer issue, run `multica sop run multica-featssship-installation`
from the target root. Add `--thread <UUID>` on comments.

For [setup](https://github.com/Winfred666/multica-featssship#installer-agent),
configure directions, scope, checks and review questions. Exclude secrets and hidden data.
Leave approvals to humans. Return unsupported delivery to the owner.
Never patch workflows or invent commits.

For updates, check the saved MAIN and integrations before rebuilding from published `main`.
Append `update` to the command. Verify loaded paths, new child template and three
choices. Report blockers. Never reinstall.
