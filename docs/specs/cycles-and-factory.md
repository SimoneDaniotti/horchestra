# Spec: cycles, the factory, and the cycle map

Status: draft for approval · 25 Nov 2026

**Change, 26 Nov 2026: the retro leaves the cycle.** A cycle is about an
hour, a subtask about ten minutes, so a retro per cycle cost more than it
found. A cycle is now align → plan → implement → verify → closed. One retro
(`horchestra-team retro start | sessions | close`, state in
`.orchestra/retros/<NNN>.json`, document `docs/retros/<NNN>-<date>/retro.md`
with `evidence.md`) covers every cycle closed since the last retro, and is
due every `retro_every_hours` (default 4). Its three layers, gate (Project
section plus evidence, factory proposals answered) and transcript holding
are as below, moved from the cycle to the retro. The project's words stay
in the project's GLOSSARY.md, which every member is told to read. Where
the text below says "the retro phase", read "the next retro".

## Why

A team today follows the align → plan → implement → verify flow only when the
orchestrator remembers to offer it (`horchestra-team flow`). Nothing records
which step a piece of work is in, nothing stops work before the plan is
agreed, and verification and retros happen ad hoc. Role prompts and skills
live per project, so what one team learns does not reach the next.

This spec adds:

1. **Cycles**: one macro task runs through five enforced phases, recorded in
   one `plan.md`.
2. **The factory**: a home repo of role prompts, skills and MCPs that every
   new team is staffed from, and that every retro improves.
3. **A two-layer retro**: project fixes, factory changes, and lessons offered
   to the human.
4. **The cycle map**: the agent map shows tasks moving between agents, and
   below it which phase the cycle is in and who works on which subtask.

## Terms

- **Cycle**: one macro task (a research question, a feature), from align to
  retro. One active cycle per team at a time.
- **Phase**: `align`, `plan`, `implement`, `verify`, `retro`, then `closed`.
- **Gate**: the condition to leave a phase. Some gates need the human's
  approval.
- **Subtask**: one row of the plan, owned by one member: deliverable,
  acceptance check, dependencies, status.
- **Task**: the existing numbered task (`assign`, `done`, `blocked`). In a
  cycle every task belongs to a subtask.
- **Factory**: `~/factory`, a git repo the human owns, separate from
  Horchestra.

## 1. Cycles

### Files

```
docs/cycles/007-c9-firm-size/
  plan.md           the working record (rendered by Horchestra, see below)
  sessions.toml     every conversation that took part in the cycle
  retro/
    evidence.md     quoted passages the retro relied on
.orchestra/cycles/007.json   machine state: phase, gates, subtasks, approvals
```

`007.json` is the source of truth for state. Horchestra renders `plan.md`
from it on every change. The free-text sections (Goal, Decisions, Retro) live
in `plan.md` between `<!-- horchestra:section NAME -->` markers. Agents edit
those directly, and Horchestra keeps them when it re-renders. Everything else
in `plan.md` is generated, so state cannot drift from the file.

### plan.md

```markdown
# Cycle 007: c9 firm-size heterogeneity
Phase: implement · Gate: all subtasks verified (2/4) · Factory: a3f9c1
Spec issue: #61 (optional) · Frozen at: prereg/007-c9-firm-size

## Goal                      (align; free text)
## Decisions                 (align; free text, links to ADRs)
## Team                      (plan; role, factory version, why)
## Subtasks                  (plan; generated table)
| # | Owner | Deliverable | Acceptance check | Needs | Status |
## Amendments                (generated; changes after the freeze)
## Verification log          (generated)
## Ad-hoc work               (generated; `assign --adhoc` during the cycle)
## Retro                     (retro; free text)
## Lessons                   (generated; offered, chosen, made)
```

### Phases, skills, gates

| Phase | Enforced skill | Run by | Gate to leave | Human approves |
|---|---|---|---|---|
| align | `grill-with-docs` | orchestrator with the human | Goal and Decisions not empty | yes |
| plan | `to-tickets` (factory overlay: writes the subtask table) | orchestrator | Team set; ≥1 subtask; every subtask has owner, deliverable, acceptance check, and is `agreed` by its owner | yes (freezes the plan) |
| implement | `tdd` | members | every subtask `done` with evidence | no |
| verify | `code-review` (Standards + Spec vs the frozen plan) | orchestrator | every subtask `verified` with a log line | yes (accepts results) |
| retro | `retro`, then the lesson offer | orchestrator | Retro not empty; factory proposals answered | no |

`teach` is not a phase. It runs when the human parks a question, or after
the retro when they choose a lesson.

Horchestra starts the skills the model cannot start itself, by typing them
into the orchestrator's input:
- `/grill-with-docs` on `cycle start`;
- `/to-tickets` on entering plan;
- `/retro` on entering retro;
- `/teach <topic>` in the tutor's pane.

The orchestrator calls `tdd` and `code-review` itself. Every cycle task's
brief says "use the tdd skill on the acceptance check". Entering verify tells
the orchestrator to review each `done` subtask.

### Subtask states

`proposed → agreed → assigned → done → verified`, plus `countered`
(the owner objects) and `reopened` (review failed, back to assigned).

- `cycle agree N` and `cycle counter N "<why>"` are run by the owner. The
  orchestrator settles a counter by editing the subtask, which returns it to
  `proposed`.
- `done` for a cycle task requires `--evidence "<files, test output>"`.
- `cycle verify N "<log line>"` and `cycle reopen N "<why>"` are run by the
  orchestrator.

### Commands

```
cycle start "<title>"        open a cycle (refuses if one is active)
cycle                        show phase, gate, subtasks (also in the inventory)
cycle subtask add|edit|rm    orchestrator, in plan
cycle agree N | counter N    owner
cycle advance                leave the phase if its gate is met
cycle approve                human only (see "Human approval")
cycle verify N | reopen N    orchestrator, in verify
cycle amend "<what, why>"    after the freeze: logs an amendment, needs approval
cycle close                  after retro
assign <role> --subtask N    in implement
assign <role> --adhoc "…"    any phase; listed in the retro
```

### Enforcement

| Rule | Where |
|---|---|
| Phases in order | `cycle advance` checks the gate, and refuses with what is missing |
| No cycle work before the freeze | `assign` refuses outside implement unless `--adhoc` |
| Work belongs to the plan | `assign --subtask N` needs an `agreed` subtask of the active cycle |
| Evidence | `done` on a cycle task needs `--evidence` |
| Verification | verify cannot be left while a subtask is only `done` |
| Retro | `cycle close` refuses with an empty Retro |
| The orchestrator knows where it is | the session inventory and `flow` print the cycle, phase and next gate after start and compaction |

### Human approval

`cycle approve` refuses when run from an agent's pane. The human approves
with a plugin action bound to a key (*Approve this space's cycle gate*), or
with `a` in the map's cycle section. Each approval is logged in `007.json`
and `plan.md`, with the gate, time and route. This raises the bar: an agent
cannot press a key in the map pane by running a command. But it is not a
cryptographic guarantee. An agent could still send keys to the map pane, so
the log makes it visible.

### Sizes (added after the first simulation)

- **light** (default): align happens inside plan, and the human approves
  once, the plan.
- **full**: the human also approves the alignment and accepts the results.

In both sizes, implement moves on by itself when every subtask is done.
A light cycle's verify also moves on by itself.

### Proven done (slice 2b)

A subtask may carry `--check-cmd`: a shell command that passes only when its
acceptance check holds.
- `done` runs it in the member's folder and refuses while it fails; its
  passing output is the evidence.
- `cycle verify` runs it again in the project.

There is deliberately no Stop hook: `done` already refuses a false done, and
the idle nudge catches a member that stops without running it. A blocked
cycle task reminds the orchestrator to ask the human before rescoping, since
agents tend to call hard work infeasible too early.

### No cycle

Small fixes go through `assign --adhoc` and need no cycle. Teams can work
without cycles at all (`cycles = false` in team.toml); then today's behaviour
holds.

## 2. Conversations held until the retro

- **Recording.** Every agent that works in a cycle gets a row in
  `sessions.toml`: role, kind, conversation id, factory version, start and
  end. This includes fired members and a respawned member's earlier
  conversation. Fixes today's loss of fired members' ids.
- **Holding.** On `cycle advance` into verify, and whenever a member is fired
  mid-cycle, Horchestra copies the transcripts to
  `~/.local/state/horchestra/cycles/<project>/007/`. Claude Code deletes
  transcripts after `cleanupPeriodDays` (30 by default), so this keeps them
  for long cycles. `install` warns when the setting is below 60.
- **Distilling.** The retro writes `retro/evidence.md`: the quoted passages
  it used, each tied to a subtask and a cause.
- **Releasing.** `cycle close` deletes the held copies. The originals of
  running members are never touched. `cycle close --keep-transcripts` keeps
  them, for example for a paper.

## 3. The factory

### Layout

```
~/factory/                   git repo
  CATALOG.md                 generated: one card per role
  roles/<role>/
    ROLE.md                  system prompt
    role.toml                purpose, use_when, avoid, kind, model, skills,
                             mcps, agy_allow, writes
    CHANGELOG.md             each change and the retro evidence behind it
  skills/<skill>/SKILL.md    the human's own skills
  mcps/<name>.json           MCP server configs
  rules/*.md                 shared instructions (git, reporting, research)
  orchestrator/*.md          addenda to the orchestrator protocol
  overlays/<skill>.md        additions to external skills (e.g. to-tickets → plan.md)
  kits.toml                  external kits, pinned (mattpocock/skills @ commit)
  record/<role>.csv          track record per role version
  (role.toml also holds `writes`, enforced by a member hook, plus `model`
  and `max_turns`; the tutor role carries `teach` and `glitch-walk`)
```

### Using it

- **Hiring.** `hire <role> --from factory[:<role>]` copies the role into
  `.orchestra/roles/<role>/` and records `factory = "<role>@<commit>"` in
  team.toml.
- **Pinning.** A cycle runs on the versions it started with.
  `factory upgrade [<role>]` pulls newer versions between cycles, and
  `respawn` applies them.
- **Project overlay.** `ROLE.local.md` in the project role folder is appended
  after the factory prompt. The project's own facts go there, never into the
  factory.
- **MCPs.** A Claude member gets `--mcp-config` from its role's `mcps`.
  `agy_allow` and `writes` from `role.toml` feed the existing settings.
- **Staffing.** In plan, the orchestrator reads `CATALOG.md` and fills the
  Team section, with role, version, why, and track record. When no role
  fits, it drafts one in the project, and the retro may promote it.
- **Seeding.** `factory init --from <project>` creates `~/factory` from a
  project's roles, splitting project facts into `ROLE.local.md` drafts for
  the human to check. The first seed is asana_final_results: analyst, econ,
  designer, audit, tutor. Three new skills start as drafts:
  `blind-replication` (from the audit brief), `numbers-check`, and
  `factory-retro`.

## 4. The retro, in two layers plus lessons

Input: `plan.md`, the verification log, `tasks.json`, messages, permission
prompts, nudges, and the transcripts in `sessions.toml`.

Every retro prints the process's own cost, for example
`cycle 004 (light): 41 min, 1 approval, 0 rework, 2 human pulls`. It must
propose at least one simplification for every rule it adds: a gate that
never caught anything, an instruction nobody needed.

1. **Project.** For each subtask, what went wrong, classified by one cause:
   plan, brief, role prompt, skill, tools, model or kind, project-specific.
   Fixes for the project go into the Retro section and the next cycle.
2. **Factory.** Causes in role prompt, skill, tools, model or orchestrator
   become proposals: a diff against `~/factory` plus the quoted evidence. The
   human approves each one (one question per proposal). An approved change
   is committed to the factory, with a CHANGELOG line, a version bump, and a
   track-record row:
   `audit@a3f9 · 007 · subtasks 2 · verified first try 2 · rework 0 · human pulls 3 · permission stalls 5`.
3. **Lessons.** The retro reads the human's side of align, the plan
   approval, and verify, looking for:
   - questions about terms;
   - consequential choices handed back ("whatever is standard");
   - reversed decisions;
   - surprise at results;
   - amendments accepted without discussion;
   - parked `/teach` questions still open.

   Each topic is offered as a lesson (`teach`, for a concept) or a walk
   (`glitch-walk`, for how this project's own code produces a result).

   Each finding is quoted with why it matters for the research. The
   orchestrator offers up to three topics plus "none" as a multiple-choice
   question.
   - **On a pick:** it hires a tutor from the factory if there is none. The
     brief contains the topic, the quotes, `plan.md`, and the learning folder
     `~/Learning/<project>/`. Horchestra types `/teach <topic>` into the
     tutor's pane, and the tutor reports when the lesson is ready.
   - **The cycle doesn't wait:** it closes without waiting for the lesson.
   - **Next cycle:** at the next align, the orchestrator reads the learning
     records.

## 5. The map

The map tab gets three stacked sections; the activity plot stays at the
bottom and can be collapsed with `p`.

### Task flow (the existing agent view, extended)

- Every task is an edge between two agents. On `assign` it pulses from
  orchestrator to member, labelled `#68`. On `done`, `blocked`, `message`
  and permission notices it pulses back, in the existing signal styles.
- Each member's node shows its open tasks (`#68 ●`) and, in a cycle, its
  subtask number.
- `t` focuses a task list (open first, then recent). The arrow keys move
  through it, and Enter shows the text, owner, age, subtask and the last
  report in the details box. The edge of the selected task stays lit.

### Cycle

```
Cycle 007 · c9 firm-size heterogeneity
 ● align ──── ● plan ──── ◉ implement ──── ○ verify ──── ○ retro
 gate: all subtasks done with evidence (2/4) · next approval: results

            align     plan      implement          verify    retro
 orch       grill ✓   tickets ✓                     review
 analyst              agreed ✓  #1 ✓ verified
 econ                 agreed ✓  #2 ● working
 audit                agreed ✓  #3 ◌ waits on #2
 designer             agreed ✓  #4 ◌ waits on #2
```

- Rows are agents and columns are phases. A cell shows that agent's subtask
  in that phase, with its state.
- `c` focuses the section. The arrow keys move between cells, and Enter
  shows the subtask: deliverable, acceptance check, evidence, verification
  line, and its tasks.
- `a` approves the current gate when it needs the human; the map asks for
  confirmation first.
- With no active cycle, the section shows the last closed cycle and how to
  start one.

### Data

The map reads `.orchestra/cycles/<active>.json` and `tasks.json` on its
existing poll (3 s), and keeps watching pane tokens for the live pulses. It
reads only; nothing in the map writes state except `a`, which runs
`cycle approve`.

## Slices (build order)

Each slice is a commit set with tests, and each is usable on its own.

1. **Cycle core**: `007.json`, the plan.md renderer with preserved sections,
   `cycle start/advance/approve/close`, gates, the inventory and `flow`
   lines, and the orchestrator protocol section.
2. **Subtasks and enforcement**: subtask commands, agree/counter,
   `assign --subtask/--adhoc`, `done --evidence`, verify/reopen, amendments.
   2b. **Proven done and sizes**: `--check-cmd`, light and full cycles,
   auto-advance. (Done.)
3. **Skill driving**: typing the enforced skills at phase entry, the
   `to-tickets` overlay, and task briefs naming `tdd`.
4. **Sessions**: `sessions.toml`, holding and releasing transcripts, keeping
   fired members' ids, and the `cleanupPeriodDays` warning. (Done: copies are
   taken at every phase change, not only at verify.)
5. **Map: task flow**: task edges, the task list, details (look at
   chief-of-staff-crew's flow board first). (Done: assign/done already pulse
   along the edges; TASKS section with `o`, open tasks in agent details.)
6. **Map: cycle section**: the phase strip, the agent × phase grid, cell
   details, approve with `a`, and the approve plugin action. (Done: `c` moves
   into subtasks, approval is `y y`, since `a` already moves in the map.)
7. **Factory**: `factory init --from`, `hire --from factory`, pinning and
   upgrade, `ROLE.local.md`, per-member MCPs, and `CATALOG.md`. (Done:
   `hire --from-factory`; proposals are uncommitted edits the human accepts
   or rejects; `max_turns` is left out, since interactive Claude has no such
   flag.)
8. **Retro layers**: evidence.md, cause classification, factory proposals
   and commits, the track record, the lesson offer and tutor handoff, and
   learning records read at align. (Done: Horchestra enforces evidence.md,
   pending proposals, the process cost and the track record; classification,
   the lesson offer and reading learning records are the orchestrator's
   instructions.)

## Out of scope

- Several active cycles per team.
- Sharing the factory between people.
- Hard security against an agent forging an approval (logged, not prevented).
- Measuring prompt changes statistically. The track record is descriptive.

## Risks

- **The orchestrator's own safety check may refuse some actions**, such as
  `approve` for a member's permission prompt. In that case it tells the
  human instead.
- **Gate checks look for filled sections, not good ones.** Quality still
  rests on the human approvals at align, plan and results.
- **`tdd` for non-code subtasks** (slides, writing) needs scripted acceptance
  checks such as `numbers-check`; until those exist, the orchestrator writes
  the check as a checklist and verifies by hand.
