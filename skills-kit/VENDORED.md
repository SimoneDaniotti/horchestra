# The skills kit in Horchestra

The skills Horchestra gives its agents (22 of upstream's, plus 4 of its own), copied from
[mattpocock/skills](https://github.com/mattpocock/skills) by Matt Pocock, MIT
licensed (see `LICENSE`, which must stay with them). Only the skills
Horchestra uses are here, at their upstream paths (`skills/<group>/<name>/`).

- `skills/horchestra/` holds Horchestra's own skills, not Matt's: `kit update`
  never touches them. `prove-checks` and
  `read-through` go to verifiers only, `simple-code` to every member and
  `find-skills` to the orchestrator. They are written for Horchestra; the idea
  of `find-skills` comes from vercel-labs/skills, that of `simple-code` from
  *The Art of Readable Code* and andrej-karpathy-skills.
- Edit them here like the rest of Horchestra; agents load them from this
  folder (linked under `~/.local/state/horchestra/kit/`) and nothing
  downloads them any more.
- Who gets which is set in `kit.py`: the orchestrator's (they work with the
  human, so a member never gets one), every member's, a member's on request
  (`code-review`, `teach`, `wizard`: only a role that names them), and
  `wait-what` for everyone. `horchestra-team kit` lists them by group.
- Left out on purpose: `implement`, `implement-spec`, `chief-of-staff` and
  `claude-handoff` (they hand work to hidden subagents, which a team does
  with visible members), `grill-me` (a one-line wrapper of `grilling`),
  `handoff` (the orchestrator has `horchestra-team handover`), `ask-matt`
  (routes through that solo flow), and everything in-progress or misc.
- `UPSTREAM.toml` records the upstream commit this copy was last brought
  level with. Copied from `6f7f783` on 26 Nov 2026.
- `horchestra-team kit update` merges upstream's changes since that commit,
  file by file: what upstream changed and Horchestra did not comes in,
  Horchestra's edits stay, and lines both changed get conflict markers.
  A skill upstream deletes is kept here.
- `hooks/pre-push` runs that update before every push: nothing new, offline,
  or uncommitted edits here → the push goes ahead; upstream changes → they
  are committed on their own (`⬆️ chore: take mattpocock/skills ...`) and the
  push stops so you can look and push again; a conflict → the push stops.
  Install the hook once with `ln -sf ../../hooks/pre-push .git/hooks/pre-push`.
