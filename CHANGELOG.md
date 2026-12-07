# Changelog

## Unreleased

- From friction reports (agent-terrarium, cycles 001 and 002):
  - `cycle reopen N` works in implement as well as verify, so fixes from the
    orchestrator's review go back to the owner as the same subtask instead
    of as ad-hoc tasks.
  - The `--evidence` of `done` and `blocked` is kept and sent to the
    orchestrator for every task, not only for cycle subtasks.
  - `merge ROLE` no longer refuses because of files Horchestra itself
    rewrote in the project checkout (`.orchestra/`, `docs/cycles/`,
    `team.toml`).
  - The note that a member went idle with an open task says when its pane
    shows a shell still running, so the orchestrator need not read the pane
    to rule out a stall.
  - `handover` works between cycles: the note goes into
    `.orchestra/handover.md` and the fresh session is sent there.
  - `status` and `tasks` print one line per task (100 characters);
    `tasks N` prints task N in full.
  - The note "gate still shut" says which answer was received and which
    approvals the cycle has recorded.
  - The verifier runs every check unbroken in its own environment before it
    breaks anything (the prove-checks skill and the verify guide say so).
  - An Antigravity member in a worktree can use git and read the project's
    files from inside Antigravity's sandbox: its session settings name the
    main checkout's `.git` (writable) and the project folder (readable).
    Antigravity members are told to run `horchestra-team` outside the
    sandbox, which cannot start it.
- A member whose conversation was cleared (`/clear`) is still recognised
  after a Herdr restart: Claude Code records which conversation the new one
  came from, and `sync` and the restore follow it. Before, the member kept
  running without its role tag, its link in the map and its profile, and
  team.toml pointed at the old conversation.
- Starting an agent whose Herdr integration is missing or outdated (for
  example an Antigravity member without `antigravity-cli`) prints a warning
  with the command to install it: without the integration its conversation
  is not recorded and cannot be resumed after a restart.
- An approval given by answering the question is no longer lost when Claude
  Code has already stored its next request: that entry repeats the answer
  without the record of what was picked, and Horchestra read it as "not
  Approve".
- The human's decisions (`cycle approve`, `factory init`, `accept` and
  `reject`, `friction approve` and `decline`) share one check, in `human.py`.
  It refuses a command that an agent started, whatever pane the command says
  it runs in, and a caller with neither a known pane nor a terminal. An agent
  with no role in the team can no longer run the orchestrator's cycle
  commands. Each decision recorded as the human's is shown as a Herdr
  notification.
- An agent that is not running is started with its recorded conversation:
  `up` for an orchestrator that quit, `sync` for a member. Before, both started
  a new conversation and team.toml lost the old one. When `respawn` cannot
  start an agent with its current profile, it resumes the conversation as it
  was (a member with write limits or MCPs stays stopped instead) and says so.
- Tasks: `assign` gives a member a numbered task, `done` / `blocked` close it
  and tell the orchestrator, `tasks` and `cancel` manage them. `hire --task`
  records task #1. Stored in `.orchestra/tasks.json`, under a lock.
- A Herdr event hook notes the orchestrator when a member goes idle with a
  task still open. Restart and reopen notes list open tasks.
- Onboarding interview: the orchestrator proposes, and the human picks, when
  to call each member, how it receives work and when it reports back
  (`hire --call-when/--handoff/--reporting`, `onboard`). The agreement and a
  teammate roster go into the member's agent file; `status` lists them.
- Antigravity (`agy`) members get their role profile like Claude members: a
  generated `.agents/agents/horchestra-<role>/agent.md` with the team
  context, ROLE.md, the role's own skills and CLAUDE.md, and the full
  toolset. After a Herdr restart or on `reopen` their conversation is resumed
  from team.toml (`agy --conversation`). Setup suggests Herdr's
  `antigravity-cli` integration when `agy` is installed.
- The orchestrator can be Antigravity too: `horchestra-team up --kind agy`
  starts `agy --agent horchestra-orchestrator`, a generated custom agent
  holding the orchestrator instructions, and resumes it after a restart.
- Skills kit: setup clones mattpocock/skills and gives the orchestrator its
  planning and review skills (grilling, writing-for-agents, code-review,
  domain-modeling, pr, grill-with-docs, to-spec, to-tickets, retro,
  wayfinder, setup-matt-pocock-skills) and members theirs (tdd,
  diagnosing-bugs, prototype, research, codebase-design), per session.
  Starting an orchestrator updates it; `horchestra-team kit [update]`;
  `kit = false` in team.toml opts a space out.
- The file viewer is part of Horchestra: `viewer/` is a copy of
  herdr-file-viewer v1.18.0 (MIT), built from source by `viewer/build.sh`
  and declared in Horchestra's manifest (pane `file-viewer`, actions
  `open-file-viewer[-tab|-at|-at-tab]`). `setup` binds `prefix+f` /
  `prefix+shift+f` to it once built; the separate plugin is no longer needed.
- The skills kit is Horchestra's own copy in `skills-kit/` (17 skills from
  mattpocock/skills, MIT), editable and never downloaded over.
  `horchestra-team kit update` merges upstream's changes since the commit in
  `skills-kit/UPSTREAM.toml`, keeping local edits (conflicts get markers);
  `hooks/pre-push` runs it before each push and commits the merge on its own.
- Approve a cycle gate or amendment by answering a question, also from the
  Claude phone app: `horchestra-team cycle ask` gives the orchestrator the
  question, and the human's *Approve* is read from the orchestrator's transcript
  and checked against the plan's fingerprint. Typed chat still never counts.
  `cycle ask` refuses in a session launched before the hook existed.
- Plans: each subtask names the files it may write (`--files`), and the gate
  refuses overlaps between owners that could run at once; a fresh reviewer's
  answers are recorded with `cycle review` before the human approves.
- `prove-checks`, a skill for verifier members: break the work on purpose and
  report the acceptance checks that do not notice.
- Explore is a mode beside the cycle with its own block on the map (`x`). It
  ends in `explore handoff` (`explore resume` undoes it), which a cycle needs
  before `--from-explore`; closing that cycle closes the exploration. A member
  with exploration work gets no cycle subtask.
- Simple code: members get `simple-code` (named in every cycle and ad hoc
  task) and verifiers `read-through`, which reports code that is hard to
  understand. Orchestrators get `find-skills`: search and propose only.
- A message waits while a dialog is open in the agent's pane, so its Enter no
  longer answers the dialog for the human.
- Hiring, respawning and resuming refresh the skills kit, so new skills reach
  an agent without a new `up`.
- A member's first task is sent once its screen is drawn, and checked to have
  started a turn. A task typed but not sent is submitted, or the orchestrator
  is told.
- Antigravity conversations are recorded for the retro even without Herdr's
  `antigravity-cli` integration.
- The orchestrator runs on Claude's most capable model (`fable`) unless
  `[orchestrator] args` names another.
- team.toml keeps team-wide lists (`deny_skills`, `agy_allow`) on every save,
  and commands that save at the same time keep each other's changes.
- A cycle only leaves the phase whose gate was checked, and a subtask whose
  task never arrived can be assigned again.
- A restart note waits for a draft as well as a dialog.
- Permission requests reach the orchestrator whole; one whose command is
  partly hidden on screen cannot be approved from there.
- The factory holds role prompts, skills, cards and orchestrator rules (general
  and per project). MCPs, write paths and permissions are the project's
  (`hire --mcp / --writes / --agy-allow`), and a member that could not enforce
  them does not start. `factory upgrade` takes the new card and keeps the
  project's own skills and choices. No track record or changelog files.
- `horchestra-team up` is the only way to start an orchestrator. `claude --agent
  orchestrator`, which started one without its kit and hooks, is gone: setup
  removes its agent file, and the map no longer suggests it.
- Factory roles are short and general; the orchestrator adapts each to the
  project in ROLE.local.md, which the human sees at the hire.
- Hiring a new kind of role, the orchestrator checks the factory, the kit and
  the project for its method, and only then may propose one public skill, in
  the same message as the role.
- Folder questions a new agent asks about what Horchestra made are answered
  yes by Horchestra, before the first brief goes in: Claude's about the
  skills-kit folder, Antigravity's about the member worktree it starts in.
  A question about any other folder is still left to the human. Every start
  waits for it, restarts too, also when Claude asks after Herdr already
  reported the agent ready.
- `hire --from-factory` refuses a role whose files or skills have changes the
  human has not accepted yet: its recorded version would name a commit that
  does not hold what was copied. Pending changes elsewhere in the factory
  do not block it.
- The file viewer wraps long lines in diffs, as it does in rendered
  Markdown, instead of cutting them at the pane's edge; `w` unwraps them.
- A Claude orchestrator starts with the factory folder added, so a retro can
  leave its proposals there (Horchestra answers Claude's question about that
  folder). The guide states the factory's goal: general roles and skills,
  made the project's own in ROLE.local.md; `factory add` says to rewrite
  the copy it makes until it would hold in any project.
- The retro proposes moving into Horchestra the factory's orchestrator rules
  that held up a second time and fit any team, as friction reports marked
  "candidate for Horchestra", so the factory keeps only unproven lessons and
  the human's own preferences.
- The skills kit carries five more of Matt Pocock's skills and gives each
  skill to the right agents: the orchestrator's (grilling, domain-modeling,
  to-spec, retro, wayfinder, and new: improve-codebase-architecture,
  to-questionnaire, triage, wizard) never go to a member, and a hire asking
  for one is refused; members keep tdd, diagnosing-bugs, prototype,
  research and codebase-design; code-review, teach and wizard reach a
  member only when its role names them (`hire --uses-skill`, or uses_skills
  in a factory card), loaded for it alone; wait-what is in every pane.
  `horchestra-team kit` lists the groups with what each skill does. With
  Matt's Claude Code plugin installed, agents still get Horchestra's own
  skills. The copy is level with upstream fe3b143.
- The agent map has a DECIDE section for what waits on the human after a
  retro, one block per kind: the factory's Roles, its Orchestrator rules,
  and Horchestra (the reports agents made). `m` selects it, `f` opens a
  block's files, `y y` accepts and `n n` rejects; nobody has to type
  `factory accept` any more. `factory accept|reject --kind roles|rules|other`
  do the same from a terminal, and keep CATALOG.md in step.
- The same decisions can be answered in the Claude app: `retro ask` gives
  the orchestrator one question per kind (Accept / Reject / Not yet, or Send
  on / Drop for reports); the gate hook notices the answer and Horchestra
  carries it out from the transcript's own record, only if nothing changed
  since the question was written.
- A report an agent makes with `horchestra-team friction` now waits for the
  human to send it on (`friction approve N` / `decline N`, or the map's
  Horchestra block) before it reaches whoever maintains Horchestra.
- `horchestra-team friction` records what did not work in Horchestra itself, from
  any project, in a private folder; the retro has a layer for it.
- team.py is smaller: `teamfile.py`, `guides.py` and `screen.py` are their own
  files, and unused code is gone.
- Times are right in summer; `CODEX_HOME` is honoured; `respawn fe` finds `FE`;
  wrong numbers print a message instead of a traceback.
- `horchestra-team handover`: at half context the orchestrator's conversation
  is cleared and a fresh one continues from plan.md.
- A calmer map: agents and cycle only. Cards show name and status (a second
  line only when blocked or needing you), phase boxes shrink to a frame (the
  current one says what it is doing, e.g. `building · 5/7 done`), and tasks (`o`), details (`i`) and activity (`t`) are
  hidden until asked for. Double-clicking a phase opens its part of plan.md,
  rendered instead of as a diff (`view PATH --heading "..."`).
- Explore mode: `horchestra-team explore start|finding|drop|close` runs an
  exploration beside the cycle, with members that own no open cycle work
  (`assign --explore N`, `hire --explore N`). Findings go in
  `docs/explore/<NNN>-<slug>/findings.md`, unconfirmed, and code in its
  `scratch/` folder. `cycle start --from-explore N [--findings 1,3]` starts
  a full cycle whose align must say what happens to each claim. `flow` and
  the map show open explorations.
- The orchestrator may propose `/grill-with-docs` on its own when a decision
  should be recorded for good, and starts it when the human asks for a
  thorough grilling. It still never starts one without the human's yes.
- The map's `y y` approves a pending cycle amendment. Before, the map saw
  no human gate in implement or verify and said "nothing to approve"; the
  cycle line now reads "ready for you to approve amendment A<n>: …".
- A running map (and the overview) restarts itself on Horchestra's new
  code once an update has settled and compiles. Before, a map opened before
  an update kept the old code: no tasks or cycle section, so `y y` did nothing.
- An orchestrator started by hand (`claude --agent orchestrator`) lacks the
  kit's `--add-dir`, so its kit slash commands are unknown. `init` and `flow`
  now say so and name `horchestra-team respawn orchestrator`; `cycle start`,
  `retro start` and `slash` refuse instead of typing a command that fails, and
  a phase change says the skill was not typed in. The Quick start, setup and
  the agent's description now start it with `horchestra-team up`.
- Retros left the cycle: a cycle is align, plan, implement, verify, and
  closes at verify. `horchestra-team retro [start | sessions | close]` looks
  back over every cycle closed since the last retro, writing
  `docs/retros/<NNN>-<date>/retro.md` (Project, Factory, Lessons) and
  `evidence.md`; `flow` and the map say when one is due (every
  `retro_every_hours`, default 4). Transcript copies are kept until a retro
  closes; factory proposals block `retro close`. A cycle left in the old
  retro phase counts as closed and waits for a retro.
- Members are told to read the project's GLOSSARY.md, written while
  aligning, and to use its terms.
- `horchestra-team view [factory | ROLE | subtask N | PATH[:LINE]]` opens
  herdr-file-viewer beside the orchestrator (diffs, rendered Markdown, code);
  `f` in the map does the same for the selection. `setup` binds `prefix+a`
  (approve the cycle gate) and, with the viewer installed, `prefix+f` /
  `prefix+shift+f`.
- Map: a TASKS section (open first, then recent; `o` to move in) and a
  CYCLE section (phase strip, gate, agent × phase grid; `c` to move into
  subtasks) under the agents, with details for the selected item. `y y`
  approves a gate that waits for the human, as does the new Herdr action
  *Approve this space's cycle gate*.
- Factory project index: `projects/<project>.toml` records which roles each
  project uses (kept by hire, upgrade and fire; shown as "Used by" in the
  catalog). Horchestra's own factory commits only touch their own files.
- The factory (`factory init/show/catalog/add/accept/reject/upgrade`): a home
  git repo of roles (ROLE.md + role.toml card), skills, MCPs and a track
  record. `hire --from-factory` copies a role with its version and agreement;
  `ROLE.local.md` holds project facts; `writes` is enforced by a hook and
  `mcps` become `--mcp-config`. `init` adds glitch-walk.
- Three-layer retro: the gate needs `retro/evidence.md` and no pending
  factory proposals; plan.md gets a Process cost line and a Lessons section;
  closing a cycle adds each factory role's results to its track record.
- Cycle conversations: every agent's conversation in a cycle (fired members'
  too) is listed in `sessions.toml`, copied at each phase change so Claude's
  cleanup cannot delete it before the retro, shown by `cycle sessions`, and
  released by `cycle close` (`--keep-transcripts` keeps it). `install` advises
  raising `cleanupPeriodDays` when it is below 60.
- Everyone commits through one commit skill (`commit_custom` by default,
  `commit_skill` in team.toml): in members' instructions, agy members' too,
  and in `flow` for the orchestrator. Members commit their own work, test
  first. Reassigning a reopened subtask needs the fixes as the task text.
- Cycle sizes: `light` (default; one approval, the plan) and `full`.
  Subtasks take `--check-cmd`: `done` runs it in the member's folder and
  refuses while it fails, `cycle verify` re-runs it. Implement (and a light
  cycle's verify) move on by themselves once every subtask passes. A blocked
  cycle task reminds the orchestrator to ask the human before rescoping.
- Agents start with prompt suggestions off; Claude members may `git add` and
  `git commit` without asking. The plan freeze needs the cycle's JSON
  committed too; a hire brief during a cycle counts as ad-hoc work; lock
  files are kept out of `git status`.
- Cycles: `cycle start/advance/approve/close` run one macro task through
  align, plan, implement, verify and retro, each with one skill typed in for
  the orchestrator and a gate. Subtasks need their owner's agreement; the
  approved plan is tagged; `assign --subtask/--adhoc`, `done --evidence`,
  `cycle verify/reopen/amend`. Recorded in `docs/cycles/<NNN>-<slug>/plan.md`.
- Permission prompts: a member waiting on one gets the orchestrator a note
  with the request; `approve <role> [--always]` and `deny <role>` answer it.
- `agy_allow` in team.toml (team-wide or per agent): command prefixes an
  Antigravity agent runs without asking, so a failed auto-mode safety check
  no longer stalls it.
- Worktrees: `hire --worktree` gives a member its own git worktree and
  branch from the integration branch; `horchestra-team merge <role>` merges
  it after review, `integration [branch]` shows or sets the target, and
  `fire` cleans up only what is merged. Claude members get a git guard hook
  blocking push, `reset --hard`, `clean -f`, `branch -D` and similar
  (`git_guard = false` opts out).
- Flow prompts: the orchestrator offers type-only skills at the right moment
  (repo setup once, grilling for big work, spec and tickets after it, retro
  after 8 done tasks, teach when you park a question). `horchestra-team
  flow` shows what is due and records answers; `horchestra-team slash
  <skill> [--to ROLE]` types the command in after you agree. `teach` joins
  the members' kit.
- A `[+]` on each agent in the map (or `e`) shows what it runs with: model,
  system prompt, skills (what sets it apart first) and MCP servers, read from
  its transcript; a failed server marks its card.
  The orchestrator no longer prints them in its replies.
- Optional claude-mem memory for orchestrators: a new or restarted
  orchestrator asks the human once, `horchestra-team memory on|off` records
  the answer in team.toml, and members never load it.

Fixed:

- A report or message sent while you were typing to an agent was typed into
  your draft and submitted with it. It now waits until the input box is
  empty, then goes in on its own. Claude's grey suggestion in an idle input
  box does not count as a draft.

- A restart could leave the orchestrator stopped: restore restarted it to
  refresh its instructions while Herdr was still resuming it, and Herdr kept
  its name on the empty pane, so starting it again failed. Restore now waits
  for the team to settle first, and `respawn` moves an agent whose name is
  stuck to a fresh pane instead of leaving it stopped.
- Re-applying member profiles after a restart failed with `pane_not_found`
  when Herdr was still restoring panes; it is now retried.
- Agent names are recorded in team.toml and reused, so a restart no longer
  renames some agents to the hashed form.
- After a restart, agents Herdr did not resume (it had lost their session
  references) were left as empty shells and the orchestrator was started
  blank. Restore now resumes them from the conversations in team.toml, in
  their own idle panes, never twice; a fresh orchestrator is started only
  when no conversation is saved.
- A starting agent waiting on a question (such as Claude's folder trust) now
  raises a Herdr notification naming the folder and pane.
- Moved projects: the team registry stores real paths and follows symlinked
  entries to the new folder. The idle-task notice ignored teams registered
  through a symlink; it now finds them.

## 0.2.0 — 2026-10-06

- Live edges: the edge into a working agent lights up and a pulse runs from
  parent to child, in every map view (an `animate` config file set to `off`
  turns it off). Reports run a green pulse back up to the parent (red for
  needs-you), and `message` runs a magenta pulse from sender to receiver.
- Activity plot under the map (`t`, window with `[` `]`): one sparkline per
  agent, or per space in the overview, read from Claude and Codex session
  transcripts.
- `z` zooms into the selected agent's session with zoetrope, over the map.
- Shift+W/A/S/D in a map docks every map in the space at the top, left,
  bottom or right (and moves the overview the same way); the side is
  remembered. The footer now suggests `z zoom`.
- Herdr errors are shown as `code: message` instead of raw JSON, and error
  codes are matched exactly.

## 0.1.0 — 2026-10-05

First version, published as Horchestra (plugin id `horchestra`; commands
`horchestra-team` / `horchestra-tag`; `agentmap-team` / `agentmap-tag` remain
as deprecated aliases for this version). Requires Herdr 0.9.3+ and, for Claude features, Claude Code 2.1+.

- `horchestra-team reopen`: rebuild a closed space with every agent's
  conversation (Claude and Codex).
- All-spaces overview (`prefix+M`) and an in-map key list (`?`).
- Agent map pane in every agent tab: cards, top-down graph (auto when wide),
  and compact views; current-tab highlight; details box; mouse and keyboard.
- `claude --agent orchestrator` session agent that registers itself, adopts
  agents already running in the space, and hires/fires members.
- `team.toml` per project as the team's source of truth (`horchestra-team`
  `init`, `scan`, `adopt`, `hire`, `fire`, `sync`, `status`, `report`).
- Member status lines and "needs you" flags with Herdr notifications, and
  `horchestra-team message` for agent-to-agent messages by role.
- Startup hook that repairs teams after a Herdr restart using recorded
  agent session ids.
- `horchestra.setup` / `horchestra.teardown` for the machine-level pieces.
- Role profiles (`.orchestra/roles/<role>/`): per-member instructions and
  role-only skills, plus `only_skills` (allowlist), `uses_skills` and
  `deny_skills` in team.toml.
- `horchestra-team respawn`: apply a profile to a running Claude agent without
  losing its conversation; the startup hook re-applies profiles after a
  Herdr restart.
- Tabs and Claude conversations named after each role (`--name`), kept in
  step on hire, adopt, respawn and restart.
- Safer setup/teardown: symlinks in `~/.local/bin` and `~/.claude/agents` are
  replaced or removed only if they point into a Horchestra plugin directory
  (yours are SKIPPED/kept); `config.toml` edits are atomic, keep permissions,
  write through a symlink, and are refused (ERROR, file unchanged) if they
  would produce invalid TOML.
- Role files: `.claude/agents/horchestra-<role>.md` is rewritten only if it
  carries the generated marker; the user skills directory follows
  `CLAUDE_CONFIG_DIR`.
- Agent names are `<folder>-<hash>-<role>`; existing plain names are kept
  until the next Herdr restart. `scan`/`roles` and other read commands never
  create team.toml; `up`/`init`/`adopt` refuse your home folder or `/` without
  `--file`. team.toml is type-checked with field-named errors; reserved Claude
  flags are rejected in `args`; `CLAUDE_CONFIG_DIR` is honoured.
- `fire` refuses `orchestrator` and closes only a pane that runs the member's
  recorded session (or carries both label and role tag, uniquely); `respawn`
  and restore never act on a pane matched by label alone, and `sync`/`status`
  never record a label-matched pane's session.
- Restore repairs each team independently (3 retries; an unreadable or
  non-UTF-8 team.toml is skipped), gives sessions shared by a copied project
  to the team whose folder the agents run in (skipping both when unclear), and closes map/overview panes only with the view title,
  no agent and an idle foreground shell. Tabs are renamed only for a lone
  running agent of that role.
- `hire` failures after pane creation keep the member for `sync`; `reopen`
  refuses while any pane still runs the team; new `horchestra-team forget`.
