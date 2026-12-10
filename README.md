# Horchestra

[![ci](https://github.com/SimoneDaniotti/horchestra/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/SimoneDaniotti/horchestra/actions/workflows/ci.yml) [![codecov](https://codecov.io/gh/SimoneDaniotti/horchestra/branch/main/graph/badge.svg)](https://codecov.io/gh/SimoneDaniotti/horchestra) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Run a team of coding agents in [Herdr](https://herdr.dev) and stay in charge of it.**
One orchestrator plans the work with you and hands it to members that build in
their own git worktrees. Nothing counts as done until its check passes, you
approve at the points that matter, and a live map in every tab shows who is
doing what.

```bash
herdr plugin install SimoneDaniotti/horchestra
herdr plugin action invoke horchestra.setup
horchestra-team up        # in your project folder
```

![A team at work: pulses run down the edges to working agents, reports run back up in green, a message crosses the tree in magenta, a needs-you flag turns red, and the activity plot fills in](docs/images/demo.gif)
<sub>Yellow: working · green: reported back · magenta: a message between agents · red: needs you. The activity plot underneath is read from each agent's own transcript. (A scripted demo team, sped up: `tools/demo/`.)</sub>

<table>
<tr>
<td><img src="docs/images/map-cards.png" alt="Agent map, cards view: an orchestrator, nested members, a needs-you flag and the details box" width="360"></td>
<td><img src="docs/images/map-graph.png" alt="Agent map, graph view of the same team" width="420"></td>
</tr>
<tr>
<td align="center"><sub>Map in every agent tab: cards and details box</sub></td>
<td align="center"><sub>Same team as a graph</sub></td>
</tr>
</table>

![All-spaces overview: every space side by side with its team](docs/images/overview.png)
<sub>`prefix+M`: the all-spaces overview along the bottom of a tab</sub>

Horchestra is two ideas: a **team** you can see, and a **cycle** that says
when work is done.

## The team

One orchestrator per space leads members that each have a role, their own
instructions and their own git worktree.

- **It forms itself.** The orchestrator adopts the agents already running in
  the space, hires new ones when the work needs them, and keeps the team in
  a `team.toml` you can read and edit.
- **You can see it.** Every agent tab has [the map](#the-map): who is
  working, who reported back, who needs you, and what each agent runs with.
  `prefix+M` shows every space at once.
- **It can be mixed.** Members can be any agent Herdr can start (Claude,
  Codex, Antigravity, …), so a second model family can verify the first
  one's work.
- **It is not lost.** After a Herdr restart, or a closed space, every agent
  comes back in its own conversation.
- **It gets better.** Roles come from your own
  [factory](#the-factory-roles-every-team-is-staffed-from), and each
  [retro](#retros-every-few-hours-over-several-cycles) turns what went wrong
  into better roles and rules for the next team.

## The cycle

A [cycle](#cycles-align-plan-implement-verify) takes one piece of work
through four phases. The map shows where it is:

```text
 ALIGN  ──▶  PLAN  ──▶  IMPLEMENT  ──▶  VERIFY
 goal and    subtasks,   members build   checks run again,
 decisions   reviewed    in worktrees,   diffs reviewed
             and agreed  test first      against the plan
    ▲           ▲                           ▲
   you         you                         you
 (full)     approve                      (full)
```

1. **Align.** The orchestrator questions you until the goal and the
   decisions are written down.
2. **Plan.** Every subtask gets an owner, the files it may write and a check
   command. A fresh reviewer reads the plan, and each owner agrees or
   counters. You approve, and the plan is frozen.
3. **Implement.** Members build, each in its own worktree. `done` refuses
   while the subtask's check fails. A change of plan is an amendment you
   approve.
4. **Verify.** Every check runs again, the diffs are reviewed against the
   frozen plan, and you see what changed in the built-in file viewer.

- **Only you approve.** One tap in the Claude app, `y y` in the map, or a
  command in your own terminal. A command an agent starts is refused.
- **Two sizes.** A light cycle asks you once, for the plan. A full cycle
  also asks for the goal and the results.
- **Not everything is a cycle.** `horchestra-team assign ROLE "..."` hands
  over a single task, and [explore](#explore-ideas-outside-the-cycle) tries
  an idea before it is planned.

## Contents

- [The team](#the-team) · [The cycle](#the-cycle)
- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [The map](#the-map)
- [Teams](#teams)
  - [Role profiles: each member's own instructions and skills](#role-profiles-each-members-own-instructions-and-skills)
  - [The hire card: model, effort, skills and MCPs of each member](#the-hire-card-model-effort-skills-and-mcps-of-each-member)
  - [Onboarding: when to call a member, how it gets work, when it reports](#onboarding-when-to-call-a-member-how-it-gets-work-when-it-reports)
  - [Tasks](#tasks)
  - [Status lines and "needs you"](#status-lines-and-needs-you)
  - [What each agent runs with](#what-each-agent-runs-with)
  - [Worktrees and merging](#worktrees-and-merging)
  - [Cycles: align, plan, implement, verify](#cycles-align-plan-implement-verify)
  - [Explore: ideas outside the cycle](#explore-ideas-outside-the-cycle)
  - [Showing diffs: the file viewer](#showing-diffs-the-file-viewer)
  - [The factory: roles every team is staffed from](#the-factory-roles-every-team-is-staffed-from)
  - [Retros: every few hours, over several cycles](#retros-every-few-hours-over-several-cycles)
  - [Friction reports: what did not work in Horchestra](#friction-reports-what-did-not-work-in-horchestra)
  - [Permission prompts go to the orchestrator](#permission-prompts-go-to-the-orchestrator)
  - [Skills kit](#skills-kit)
  - [When the orchestrator offers a skill](#when-the-orchestrator-offers-a-skill)
  - [Memory for the orchestrator (optional)](#memory-for-the-orchestrator-optional)
  - [After a Herdr restart](#after-a-herdr-restart)
  - [Closing and reopening a space](#closing-and-reopening-a-space)
- [Configuration](#configuration)
  - [Upgrading from the pre-0.1 names](#upgrading-from-the-pre-01-names)
- [Uninstall](#uninstall)
- [How it works](#how-it-works)
- [Security](#security)
- [Known limits](#known-limits)
- [Development](#development)
- [Credits](#credits)
- [License](#license)

## Requirements

- Herdr 0.9.3 or newer, on macOS or Linux (Windows is not supported yet)
- Python 3.11+ (standard library only; nothing to install)
- Claude Code 2.1 or newer for the orchestrator and for role profiles,
  `respawn`, and session names (tested with 2.1.289); members can be any
  agent Herdr can start (`claude`, `codex`, `gemini`, `pi`, …)
- Herdr's Claude/Codex integrations, so Herdr can resume agents after a
  restart (`herdr integration install claude`); for Antigravity members,
  `herdr integration install antigravity-cli`

## Install

```bash
herdr plugin install SimoneDaniotti/horchestra
herdr plugin action invoke horchestra.setup
```

`plugin install` clones the public repository over HTTPS and needs no
credentials. Installing from a private fork needs git credentials (for
example `gh auth setup-git`).

`setup` adds the pieces that live outside the plugin directory, and prints
what it did:

| What | Where |
| --- | --- |
| `horchestra-team`, `horchestra-tag` commands | symlinks in `~/.local/bin` |
| `orchestrator` Claude Code session agent | symlink in `~/.claude/agents` |
| `prefix+m` toggles the maps, `prefix+M` the all-spaces overview | marked block in `~/.config/herdr/config.toml`, only for keys that are free |

<details>
<summary>What setup will and will not touch</summary>

It never overwrites files it did not create. A symlink in `~/.local/bin` or
`~/.claude/agents` is replaced (setup) or removed (teardown) only if it points
into a Horchestra plugin directory (one whose `herdr-plugin.toml` has id
`horchestra`, or the legacy `agent-map`). Your own symlinks with the same
names (say, a `horchestra-team` from your dotfiles) are left alone: setup
reports them as SKIPPED and teardown as kept. Edits to Herdr's `config.toml`
are atomic and keep the file's permissions; a symlinked `config.toml` is
written through to its target. If an edit would make a valid config invalid
TOML, setup or teardown reports an ERROR and leaves the file unchanged. It also checks that Herdr's
Claude/Codex integrations (and Antigravity's, if `agy` is installed) are current (needed to resume agents after a Herdr
restart) and suggests turning on notifications if they are off.

</details>

## Quick start

In any space, open a tab in the project folder and run:

```bash
horchestra-team up
```

It starts the orchestrator in that pane with its skills, hooks and settings.
This is the only way to start one: `claude --agent orchestrator` no longer
exists. Later, in the project folder:

| To | Run |
| --- | --- |
| bring back a closed space, with every conversation | `horchestra-team reopen` |
| restart the running orchestrator, keeping its conversation | `horchestra-team respawn orchestrator` |

After a Herdr restart the team comes back by itself. When the orchestrator has
quit, `up` resumes its conversation; a member that is not running comes back
with its conversation on `sync`. A new conversation starts only when none is
recorded. Conversations are recorded through Herdr's integration for each
agent (see Requirements); starting an agent whose integration is missing
prints a warning with the command to install it. A member you `/clear` stays
on the team: its new conversation is followed.

Then tell it what you want, or just "set up the team". On its first turn it:

1. registers itself as the space's orchestrator and creates `team.toml` at
   the project's git root (`horchestra-team init`)
2. finds agents already running in the space (`horchestra-team scan`) and adopts
   them, naming roles after their tabs, without restarting or messaging them
3. opens a map in every agent tab and summarizes the team

From then on it hires and fires members itself. You can drive the same
commands by hand.

To run an Antigravity orchestrator instead, run `horchestra-team up --kind agy`
in the project folder. Horchestra writes the orchestrator instructions to
`.agents/agents/horchestra-orchestrator/agent.md` and starts `agy --agent
horchestra-orchestrator`; after a Herdr restart its conversation resumes
with them. claude-mem memory and `respawn` are Claude only.

## The map

`prefix+m` shows or hides a map in every tab of the space that runs an agent.
`prefix+M` (shift) shows or hides the **all-spaces overview**: a wide strip
along the bottom of the current tab with every space side by side, each with
its team underneath. Enter on a space switches to it; Enter on an agent jumps
to it. Press `?` in any map to see every key. A running map restarts
itself on Horchestra's new code a few seconds after an update (a `git pull`
in a linked checkout, or `herdr plugin update`), so new sections and keys
show up without closing it; if the new code does not compile, it keeps
running the old.

| Key / mouse | Action |
| --- | --- |
| `w` `s` / `↑` `↓` / `k` `j` / wheel | move selection up / down |
| `a` `d` / `←` `→` / `h` `l` | go to parent / first child |
| `Enter` / double-click | focus that agent's pane |
| `Space` | fold or unfold a subtree |
| `v` | cycle views: auto → cards → graph → compact |
| `e` / click `[+]` | what an agent runs with: system prompt, skills, MCP servers (`Esc` back) |
| `i` | show or hide the details box (info) |
| `t` | show or hide the activity plot |
| `o` | show the task list and move in it (`Esc` or `o` hides it) |
| `c` | move between the cycle's phases, `Enter` for subtasks (`Esc` back); with `i`, the details box shows the selected one |
| `x` | move between the explorations, `Enter` reads the selected one (`Esc` back) |
| `y` `y` | approve the cycle's gate when it waits for you (press twice) |
| `b` | show or hide the cycle, explore (and tasks) sections |
| `f` | open the file viewer on the selected subtask, task or agent |
| `[` `]` | activity plot: shorter / longer window (10m · 30m · 1h · 3h · 12h) |
| `z` | zoom into the selected agent's session with [zoetrope](https://github.com/furkankly/zoetrope) |
| `W` `A` `S` `D` (shift) | dock the maps (or the overview) at the top / left / bottom / right; remembered |
| `r` / `q` | refresh / close this map |
| `?` | show or hide the list of keys |

- **cards**: one card per agent: icon, name and status. A second line appears
  only when the agent is blocked, needs you or has a failed MCP server.
- **graph**: top-down tree. *auto* uses it whenever the pane is wide enough,
  e.g. when you zoom the map pane with `prefix+z`.
- **compact**: one line per agent.
- `▌` (cyan) marks agents in the map's own tab.
- **Live edges**, in every view (see Configuration to keep them still):
  - yellow, parent → child: the child is working;
  - green, child → parent: the child just reported (`horchestra-team report`);
  - red, child → parent: the child needs you (`report --needs-you`);
  - magenta, sender → receiver: a `horchestra-team message`; between two
    members it runs up to their common parent and down again.

  Report and message pulses run for about 6 seconds. Text the orchestrator
  types into a member with Herdr's own `agent prompt` shows only as the
  yellow working pulse.
- **CYCLE**, under the agents, is one box per phase (`✓` done, `◉` now, `○` to
  come). The current one says in a few words what it is doing (`building · 5/7
  done`). When a gate or an
  amendment waits for you, a red line says so and `y y` approves. So does
  Herdr's *Approve this space's cycle gate* action from any pane. Double-click
  a phase to read its part of plan.md: Goal and Decisions (align), Subtasks
  (plan, implement), Verification log (verify). A due retro takes one line.
- **EXPLORE**, under the cycle, has one box per open exploration: `◉` exploring
  (who is on it, how many findings), `→` handed off and waiting for a cycle, `●`
  being checked in a cycle. Double-click one to read its findings or handoff.
- Everything else is hidden until you ask: the task list (`o`), the details
  box (`i`) and the activity plot (`t`). A member with a blocked task is
  marked red on its card, so you don't need the list open to notice.
- **TASKS** (`o`) lists open and blocked tasks first, then the last few closed
  ones, each with its owner, age and subtask. Assigning a task pulses down
  the edge to the member, and `done`/`blocked` pulse back up.
- The **activity plot** (`t`) under the map has one line per agent (one per space
  in the overview): how busy it was over the last 30 minutes. For Claude and
  Codex agents it comes from their own session transcripts (Herdr reports
  each pane's session id), including Claude subagents, so it covers time
  before the map opened. Other agents are sampled while the map runs. The
  transcripts are only read, never sent anywhere.
- **Zoom** (`z`) opens the selected Claude or Codex agent's session in
  [zoetrope](https://github.com/furkankly/zoetrope) over the map: its
  subagents, tool calls and a scrubbable timeline, following live. Quit
  zoetrope (`q`) to return to the map. Needs `zoe` installed
  (`brew install furkankly/tap/zoetrope` or `cargo install zoetrope`) and the
  agent's Herdr integration (`herdr integration install claude`).
- The **details box** shows the selected agent's kind, state and for how
  long, tab, reported status, task, and the last thing it said.
- `?` lists every key, in the map itself:

  <img src="docs/images/help.png" alt="The key list shown by pressing ? in a map" width="360">

Icons: `✻` Claude · `◆` Codex · `✦` Gemini · `π` Pi.
Status: `●` working · `▲` blocked · `✓` done · `○` idle · `!` needs you.

## Teams

`team.toml` is the team's source of truth. It starts with only the
orchestrator and records each agent's session id so the team can be found
again after a Herdr restart:

```toml
default_kind = "claude"

[orchestrator]
kind = "claude"
session = "900a16f3-…"
# args = ["--model", "opus"]   # default: Claude's most capable model (fable)
# brief = "Optional standing goal for the orchestrator"

[[member]]
role = "slides"
kind = "claude"
task = "Designs the quarterly review deck in web/checkout/"
session = "a3ff62c9-…"
# reports_to = "research"   # nest under another member
# cwd = "web"               # relative folder inside the project
# args = ["--model", "sonnet"]
```

| Command | What it does |
| --- | --- |
| `horchestra-team init` | register the calling agent as orchestrator; open maps |
| `horchestra-team scan` | list running agents in the space that are not on the team |
| `horchestra-team adopt <pane> --role R [--task T]` | add a running agent, unchanged |
| `horchestra-team hire R --kind K --task T [--profile P] [--only-skill S] [--uses-skill S] [--deny-skill S]` | add a member: own tab named after the role, start the agent with its role profile, send its brief |
| `horchestra-team card [R]` | show the hire card of one member or of all: goal, agent, model, effort, skills, MCPs |
| `horchestra-team fire R` | remove a member from team.toml and close its pane (refused for `orchestrator`; see below) |
| `horchestra-team status` | show the team, with each member's latest reported line |
| `horchestra-team message R "text"` | send a message to a team agent by role (e.g. `orchestrator`); queued if it is busy |
| `horchestra-team sync` | apply a hand-edited team.toml: start missing members, repair names and map links |
| `horchestra-team roles` | list role profiles in `.orchestra/roles` and who uses them |
| `horchestra-team respawn R \| --all` | restart a Claude agent in place with its current profile, keeping its conversation |
| `horchestra-team reopen` | recreate a closed space from team.toml: one tab per role, every agent resumed with its conversation and profile |
| `horchestra-team forget` | stop restoring the current team after Herdr restarts (`up` registers it again) |
| `horchestra-team up [--kind K]` | start the orchestrator (or another kind, e.g. `agy`) in the current pane (also the `horchestra.team-up` action) |

Which commands create team.toml: only `up`, `init` and `adopt`, and they
refuse to do so directly in your home folder or at `/` unless you pass
`--file PATH` (a `.git` in your home folder, such as a dotfiles repo, does not
make it a project root). `scan` and `roles` work without a team.toml and never
create or register one; `status`, `sync`, `hire`, `fire`, `message` and
`respawn` never create one either.

team.toml is type-checked on load and errors name the field (e.g.
`member[0] (qa).args must be a list of strings`). `args = "x y"` (a single
string) is treated as one argument. `cwd` must be a relative folder inside the
project. Horchestra honours `CLAUDE_CONFIG_DIR`: it looks for the orchestrator
agent at `$CLAUDE_CONFIG_DIR/agents/horchestra-orchestrator.md` and for resumable
sessions in `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude`).

`fire R` works only for a member listed in team.toml (never `orchestrator`); a
pane that merely carries the `team:R` label is not closed. It closes the pane
only if that pane runs the session recorded in team.toml. If no session is
recorded yet, the pane must carry the `team:R` label and the map's role tag,
and no other pane may have the same label. Otherwise the member is still
removed from team.toml, the pane stays open, and a note names it. If `hire`
fails after the pane was created or the agent started (e.g. a folder-trust
prompt timed out), the member stays in team.toml: answer the prompt in the
named pane, then run `horchestra-team sync`. `sync` reports stray `team:*`
panes and tells you to close them by hand.

Names stay in step with roles:

- each hired member gets its own tab named after its role, and every
  `horchestra-team` command renames an agent's tab to its role when it is the
  only agent in that tab, and only when that role's own agent is running there (set `name_tabs = false` in team.toml to turn off)
- Claude members and the orchestrator are started with `--name <role>`, so the
  conversation (prompt box, `/resume` picker, terminal title) has the same
  name; `respawn` and the restart repair apply it again
- panes are labelled `team:<role>`, and Herdr agent names are
  `<folder>-<hash>-<role>` (e.g. `webshop-3f2a-slides`; the hash is a short
  digest of the project path, so two projects with the same folder name do not
  collide) for `herdr agent prompt <name> "…"`. A team whose pane already holds
  the old plain name (`<folder>-<role>`) keeps it; if Herdr drops the name on
  a restart, that member moves to the hashed name and restore re-applies it.
  `horchestra-team message <role>` works either way, since it goes by role

### Role profiles: each member's own instructions and skills

Give a role its own context with a folder in the project:

```text
.orchestra/roles/slides/
├── ROLE.md                      # the member's own instructions
├── CLAUDE.md                    # optional extra memory for this role
└── .claude/skills/deck-style/   # skills only this role gets
```

`hire slides` picks the folder up automatically (or `--profile <folder>`),
and team.toml can add skills to use or block:

```toml
deny_skills = ["legacy-*"]                # blocked for every hired member

[[member]]
role = "slides"
only_skills = ["deck-style"]             # allowlist (role-folder skills stay allowed)
# uses_skills = ["deck-style"]          # or: skills it must use, others still allowed
# deny_skills = ["chart-kit"]           # block specific names or patterns
```

`only_skills` puts "use only these skills" in the member's instructions and
blocks every other skill found in the user skills folder (`$CLAUDE_CONFIG_DIR/skills`, default `~/.claude/skills`) and the project's
`.claude/skills`. Skills from Claude Code plugins and built-ins cannot be
listed from disk, so for those only the instruction applies.

For a Claude member, hiring generates a session agent
`.claude/agents/horchestra-<role>.md` (team context + ROLE.md + skills to use)
and starts it with `claude --agent horchestra-<role> --settings <deny rules>
--add-dir <profile folder>`. The member still sees the project's own
CLAUDE.md and skills.

An Antigravity member (`--kind agy`) gets the same profile as a custom agent,
`.agents/agents/horchestra-<role>/agent.md`, started with `agy --agent
horchestra-<role>`. The file lists the role's own skills and its CLAUDE.md
(or AGENTS.md / GEMINI.md) by path and grants Antigravity's full toolset;
the member still sees the project's own rules and skills. Antigravity has no
per-session skill block, so `deny_skills` and `only_skills` are instructions
only for these members. A conversation keeps the profile it started with:
Herdr restarts and `reopen` resume it (`agy --conversation <id>`) with its
profile intact. `respawn` gives it its current permission rules and sandbox
paths, but cannot apply a changed profile: fire and re-hire the member for that. `args` may not contain `--agent`, `--conversation` or
`--continue`/`-c`.

Antigravity's auto mode asks you before a command whenever its safety check
cannot run (for example when the checking model is out of capacity), which
stalls the agent until you answer. Commands listed in `agy_allow` skip that
check: set it at the top of team.toml for every agy agent, or on one member
or the orchestrator for that agent only.

```toml
agy_allow = ["uv run", "ls", "bash tools/check.sh"]
```

How Antigravity matches an entry:

- An entry is the first words of a command, each one whole. `bash tools/`
  covers nothing; `bash tools/check.sh` covers `bash tools/check.sh 3`.
- A leading `VAR=value` is skipped.
- In a chain (`a && b`, `a; b`, `a | b`) every command needs an entry.

`horchestra-team` and `unset` are always allowed. A member with its own
worktree is also allowed `git status`, `diff`, `log`, `show`, `rev-parse`,
`add`, `commit` and `merge`. When a subtask's check command holds a command
that its owner or a verifier on Antigravity would ask about, `cycle subtask
add` says so: give the check one short script and list it here.

The list is passed with `--settings` at each start, so `horchestra-team
respawn <role>` (or a Herdr restart) applies a change in the same
conversation. Keep the rest of `git` off the list: for agy agents the git guard
is an instruction only.

Other agent kinds get the same instructions in their first message.
Horchestra rewrites `.claude/agents/horchestra-<role>.md` only
if it carries its `<!-- generated by horchestra` marker; if you wrote a file
with that name yourself, hire and respawn stop with an error asking you to
rename the file or the role.

For Claude agents, `args` (in team.toml or `hire --arg`) may not contain flags
Horchestra sets itself: `--agent`, `--settings`, `--add-dir`, `--resume`/`-r`,
`--continue`/`-c`, `--system-prompt-snapshot`, `--name`/`-n`,
`--append-system-prompt(-file)`, `--system-prompt(-file)`.

What is and is not guaranteed (tested with Claude Code 2.1):

| | |
| --- | --- |
| Role instructions | in the member's system prompt; kept by `claude --resume` |
| Role-only skills | available, from the profile folder |
| Denied skills | cannot be used (the call is refused), but are still listed |
| `only_skills` | instruction for all skills; hard block for skills on disk; plugin and built-in skills rely on the instruction |
| After a Herdr restart | the startup hook re-applies each member's profile (see below) |

Check a member from its pane with `/skills` and `/context`; `horchestra-team
status`, `horchestra-team roles`, and the map's details box show each member's
profile.

**Applying a profile to a running agent.** `horchestra-team respawn <role>`
quits the member's Claude session and restarts it in the same pane with
`claude --resume <its session> --system-prompt-snapshot off` plus its profile
flags. It keeps its whole conversation and gains the role instructions,
skills, and deny rules. Use it after adopting an agent, after editing a
ROLE.md, or with `--all` for the whole team. Wait until the member is idle
(or pass `--force`). It takes a few seconds per member. An Antigravity
member is restarted the same way (`agy --conversation <id>`) but keeps the
profile its conversation started with: it gains only its current permission
rules and sandbox paths.

### The hire card: model, effort, skills and MCPs of each member

The orchestrator chooses each member's model and effort for its work. For
a Claude member it starts from Sonnet, which is much faster, and picks Opus
only for work that is judgement, with its reason under the card. You see the choices before anybody is hired:
the first `hire` only prints a card, which the orchestrator shows you.

```
Hire card: fe (not hired yet)
  goal    Builds the viewer
  agent   Claude Code
  model   sonnet
  effort  high
  skills  must use tdd; blocked: prototype
  MCPs    none
```

It then asks you, in one dialog, whether to hire as shown, with another
model or effort, with other skills or MCPs, or not at all, together with
the questions of the working agreement below. The member starts only when
`hire` is run again with `--shown`.

```sh
horchestra-team hire fe --task "..." --model sonnet --effort high --goal "Builds the viewer"   # the card
horchestra-team hire fe --task "..." --model sonnet --effort high --goal "Builds the viewer" --shown
horchestra-team card        # every member's card; `card fe` for one
```

A model or effort that was not chosen shows as the agent's default. For a
Claude member that is the default of your own Claude Code. To change a
choice, edit the member's `args` in team.toml and run `horchestra-team
respawn <role>`. `--effort` works for Claude and Antigravity members.

### Onboarding: when to call a member, how it gets work, when it reports

Before hiring (or right after adopting) a member, the orchestrator runs a
short interview with you. For that member it proposes two or three concrete
options each for:

- **call when**: which work goes to it ("UI or CSS changes under web/");
- **handoff**: how it receives work ("one task at a time, under an hour each");
- **reporting**: when it reports back beyond finishing ("a status line at
  each milestone", "ask before deleting files").

In Claude Code these appear as multiple-choice questions; you can always
write your own answer. The answers become the member's working agreement:

```bash
horchestra-team hire fe --task "checkout page" \
  --call-when "UI or CSS changes under web/" \
  --handoff "one task at a time, under an hour each" \
  --reporting "a status line at each milestone"
horchestra-team onboard docs --call-when "anything user-facing changes"   # adopted or later
```

The agreement is saved in team.toml, written into the member's agent file
(with a list of its teammates and when to call each), sent to the member if
it is running, and listed by `horchestra-team status`, where the orchestrator
routes work from.

### Tasks

Work goes out as numbered tasks and comes back closed:

```bash
horchestra-team assign fe "add a coupon field"     # orchestrator: records and sends task #2
horchestra-team done 2 "coupon field added"        # member: closes it and tells the orchestrator
horchestra-team blocked 2 "need the API keys"      # member: cannot finish
horchestra-team tasks [N] [--all]                  # open and blocked tasks, one line each (N: that task in full)
horchestra-team cancel 2 "postponed"               # orchestrator
```

`hire --task` records task #1 the same way. `done` and `blocked` message the
orchestrator (`[horchestra] message from fe: task #2 done: …`) and update the
member's line in the map, so nobody has to poll. If a member goes idle while
it still has an open task (it never ran `done`), a Herdr event hook sends
the orchestrator a note to check its output, at most once every 10 minutes
per task. Restart and reopen notes list the tasks still open.

Tasks live in `.orchestra/tasks.json` in the project, written under a lock so
members finishing at the same time cannot lose an update.

### Status lines and "needs you"

Members keep their own line in the map:

```bash
horchestra-team report "tests 3/5 passing"
horchestra-team report --needs-you "Use v1 or v2 API docs?"
horchestra-team report --clear
```

`report` only updates the map (and `status`); to tell the orchestrator
something other than a finished task, a member runs
`horchestra-team message orchestrator "…"`, which
arrives in the orchestrator's conversation as
`[horchestra] message from <role>: …`. Hired and respawned members have both
commands in their instructions; the orchestrator tells adopted ones.

Messages, tasks and reports never land in the middle of something you are
typing. If an agent's input box holds your draft, the message waits and goes
in right after you send (or clear) it. The sender sees `queued: …`, and a
courier log is in `~/.local/state/horchestra/outbox.log`.

A needs-you report shows `!` until the agent works again and sends a Herdr
notification. Herdr's own "agent finished / needs input" alerts cover
the rest. Both follow `[ui.toast]` in Herdr's config, which is off by default:

```toml
[ui.toast]
delivery = "system"   # or "herdr" for in-app toasts
```

### What each agent runs with

Click the `[+]` on an agent in the map (or select it and press `e`). The panel
shows its model, folder, system prompt and instruction files (`p` or a click
opens them in the file viewer), then its skills, those that set it apart first (its kit and role skills, and what other agents of the
space lack), then the project's and yours. What every agent has is folded
(`Enter` opens it). MCP servers follow, with failed ones and those waiting for
a sign-in marked; a failed server also shows in red on the agent's card.
Skills only you can type are listed with a `/`.

For Claude agents this comes from what Claude Code records in the session's
transcript; for other agents, or when nothing is recorded, the panel shows
what Horchestra assigned and says so. Agents no longer print the list.

### Worktrees and merging

For parallel coding, `hire <role> --worktree` gives a member its own git
checkout, `.worktrees/<role>`, on branch `horchestra/<role>`, started from
the team's integration branch (`integration_branch` in team.toml; the first
`--worktree` hire saves the current branch, `horchestra-team integration
<branch>` sets or creates another). The member commits there and merges the
integration branch in before it reports done. The orchestrator reviews the
branch with `code-review`, then `horchestra-team merge <role>` merges it
with a merge commit; a conflict aborts the merge and goes back to the member.
`fire` removes the worktree and branch only when nothing would be lost.
`.worktrees/` and Horchestra's generated agent files are added to the repo's
`.git/info/exclude`, so no tracked file changes.

Claude members also get a git guard (adapted from Matt Pocock's
`git-guardrails-claude-code`): a hook blocks `git push`, `reset --hard`,
`clean -f`, `branch -D`, `checkout .`/`restore .`, `worktree remove` and
`stash drop/clear`, while `git commit -m "push fix"` still runs. The
orchestrator merges and pushes. `git_guard = false` at the top of team.toml
turns it off. Antigravity members get the rule as an instruction only.

### Cycles: align, plan, implement, verify

A cycle runs one macro task through four phases, recorded in one
`docs/cycles/<NNN>-<slug>/plan.md`. It comes in two sizes:

- **light**, the default: align happens inside plan, and you approve once,
  the plan;
- **full** (`--size full`): you also approve the alignment and accept the
  results. Each phase has one skill, typed in for the
orchestrator when the phase opens, and a gate that `horchestra-team cycle
advance` enforces:

| Phase | Skill | Leaves when |
|---|---|---|
| align | `/grill-with-docs` | Goal and Decisions are written, and you approve |
| plan | `/to-tickets` | every subtask has an owner, a deliverable, an acceptance check and the files it may write (no two owners share one at once), a fresh reviewer answered four questions about the plan (`cycle review`), its owner agreed (`cycle agree`), plan.md and `.orchestra/cycles/<NNN>.json` are committed, and you approve: that commit is tagged `prereg/<NNN>-<slug>` |
| implement | `tdd` (members) | every subtask is done: its `--check-cmd` passes (or, without one, `--evidence`); moves on by itself |
| verify | `code-review` | every subtask is verified, which re-runs its check; full: you accept the results, light: closes by itself |

A closed cycle waits for the next retro (below).

```sh
horchestra-team cycle start "c9 firm-size heterogeneity"
horchestra-team cycle subtask add --owner econ --deliverable "12 verdict rows" \
    --check "audit replicates within 5%" --check-cmd "uv run pytest tests/test_c9.py" --needs 1
horchestra-team cycle propose          # owners agree or counter
horchestra-team cycle approve          # you, in your own shell
horchestra-team assign econ --subtask 2
horchestra-team done 14 "rows written"     # runs the check command; refuses if it fails
horchestra-team cycle verify 2 "Spec ok vs check; Standards ok"
```

State lives in `.orchestra/cycles/<NNN>.json`, and plan.md is rendered from
it. Agents write only the free-text sections (Goal, Decisions, Team).
While a cycle is open:

- `assign` needs `--subtask N` (agreed, with its needs done) or `--adhoc`;
- `done` on cycle work needs `--evidence`;
- after the freeze, changes go through `cycle amend`, which you approve.

Every conversation that takes part in a cycle is listed in
`docs/cycles/<NNN>-<slug>/sessions.toml`, fired members' too. At each phase
change Horchestra copies the transcripts to its state folder, so Claude
Code's own cleanup (after `cleanupPeriodDays`, 30 by default) cannot delete
them before a retro reads them. `horchestra-team cycle sessions` shows
where each one is. `retro close` deletes the copies, and `retro close
--keep-transcripts` keeps them.

**Proving the checks.** A member named `verifier` (or hired with `--verifier`)
also gets Horchestra's own `prove-checks` skill. In its own checkout it breaks
each subtask's work on purpose and reports every acceptance check that still
passes. Before that, its `read-through` skill reads each diff as a newcomer and
reports where the code is hard to understand. It never fixes anything.

**Handover.** In implement and verify, when the orchestrator's context is half
full, Horchestra tells it once to run `horchestra-team handover "<done; next>"`.
The note goes into plan.md, its conversation is cleared (`/clear`, in the same
pane) and a fresh session continues from the plan. The old conversation stays
on disk for the retro. Nothing is cleared while it is busy, asks you something,
or you are typing. Between cycles (say, before a retro) a handover works too:
its note goes into `.orchestra/handover.md`. The window is taken as 1M tokens; set `context_window` under
`[orchestrator]` in team.toml for another.

Cycles started before these rules keep the ones they were planned with.

The words you settle during `/grill-with-docs` go into the project's
`GLOSSARY.md` (and decisions into `docs/adr/`). They last across cycles:
the next grilling starts from them, and every member is told to read the
glossary and use its terms.

You can approve from the Claude phone app: open the orchestrator's session to
Remote Control (`/remote-control`), and when a gate or an amendment is ready it
asks you a question with *Approve* and *Not yet*. Tapping *Approve* opens the
gate: Horchestra reads your answer from Claude Code's own record and logs it
(`approved via question`); the agent only asks. The question
carries a fingerprint of the plan, so an answer counts only if nothing changed
since it was written. An orchestrator started before this existed needs a
respawn first (`horchestra-team respawn orchestrator`).

`cycle approve` refuses when an agent runs it, so you run it in a plain
terminal; "approved" typed in chat does not count. The same holds for the
other decisions that are yours: `factory init`, `factory accept` and `reject`,
and `friction approve` and `decline`. Horchestra looks at what started the
command, not only at the pane it says it runs in, so a command an agent
starts is refused whatever its environment says. The approval is logged in
plan.md with how it was given, and each decision recorded as yours is shown
as a Herdr notification, so you see one you did not make. This makes it hard
for an agent to decide for you, but it doesn't make it impossible: an agent
with a shell can still change the files behind these commands. `cycles = false` in team.toml
turns cycles off.

Everyone commits through one commit skill: by default `commit_custom`, when
`~/.claude/commands/commit_custom.md` exists. Members are told so in their
instructions; agy members get the file's path to follow. The orchestrator
sees it in `horchestra-team flow`. `commit_skill = "<name>"` in team.toml
picks another skill, and `commit_skill = ""` turns the rule off. A reopened
subtask can only be reassigned with its fixes (`assign ROLE --subtask N
"<the fixes>"`), so they stay in the task history.

Agents Horchestra starts run with Claude Code's prompt suggestions off, so
an Enter on an empty-looking input box cannot send a guessed prompt as
yours. Claude members may run `git add` and `git commit` without asking;
cycle tasks ask them to commit the failing test before the code.

### Explore: ideas outside the cycle

The orchestrator runs the team in two modes: a cycle makes things final, an
exploration looks around first. An exploration is not a phase of the cycle. It
runs beside it, has its own EXPLORE block on the map, and decides nothing. Each
member is in one mode at a time:

```sh
horchestra-team explore start "cheaper labels"     # you or the orchestrator
horchestra-team hire scout --explore 1 --task "sample 100 labels"
horchestra-team assign econ --explore 1 "time the API"   # refused while econ owns open cycle work
horchestra-team explore finding 1 "half the labels repeat" --evidence "scratch/dups.py: 51%"
horchestra-team explore drop 1 --finding 2 "it was the test key"
horchestra-team explore handoff 1     # done exploring: what we found now needs a cycle
horchestra-team explore resume 1      # or go on exploring (then hand off again)
horchestra-team explore close 1       # or end it with nothing to hand off
```

It writes `docs/explore/<NNN>-<slug>/findings.md`: a Question and Notes
you or the orchestrator fill in, and the findings, each one marked
unconfirmed. Code goes in the `scratch/` folder next to it, which is
committed for reference and never imported. Members record their own
findings, and the orchestrator hears about each one.

It ends in a **handoff**: a section of findings.md that says what was found and
how sure it is, what a cycle must check, and what not to trust. `explore
handoff` refuses while that section or the Question is empty, a finding has no
evidence, or a task is open. A handoff is documentation: nothing in it is final
until a cycle has checked it.

A finding becomes part of the project only through a cycle:

```sh
horchestra-team cycle start "dedup labels" --from-explore 1 [--findings 1,3]
```

That cycle is always full, and needs the handoff first. Its plan.md points to
the handoff and lists the claims (by default, every finding not dropped). The alignment has to say in Decisions, by number,
what the cycle does with each one: an acceptance check that confirms it,
or out of scope and why. Align can't close until every claim is named.
You approve the alignment and accept the results.

### Showing diffs: the file viewer

Horchestra includes its own copy of
[herdr-file-viewer](https://github.com/smarzban/herdr-file-viewer) by Saeed
Marzban (MIT) in `viewer/`, so its details can be changed here; see
`viewer/VENDORED.md` for what changed and how to take upstream versions.
Installing Horchestra builds it with `viewer/build.sh`, which needs Rust
(`brew install rustup && rustup default stable`); `brew install git-delta glow
bat` adds diffs, Markdown and highlighting. `horchestra-team view` opens it
beside the orchestrator in the team's space. Changed files show as diffs,
Markdown renders, and code is highlighted:

- `view subtask N`: a subtask's owner's folder, at verify;
- `view factory`: the factory's pending retro proposals, before you
  accept or reject them;
- `view ROLE`: a worktree member's branch, before `merge`;
- `view PATH:LINE` (or `PATH:FROM-TO`): one spot, e.g. a line a review
  found.

The orchestrator offers it at those moments. `f` in the map opens it on the
selected subtask, task or agent. `setup` binds `prefix+f` (split) and
`prefix+shift+f` (tab) to the viewer, and `prefix+a` to *Approve this space's
cycle gate*, when those keys are free.

### The factory: roles every team is staffed from

The factory is your own git repo (`~/factory`, or `$HORCHESTRA_FACTORY`) of
what is true in any project. Every team is staffed from it, and every retro
proposes improvements to it. It holds three lists that are kept and changed
independently, and the orchestrator puts each member together from them:

| List | An entry | Who changes it |
| --- | --- | --- |
| Prompts | `roles/<name>/ROLE.md`, the system prompt, and `role.toml`, a recommendation of what usually goes with it | a retro or `factory add ROLE` proposes; you accept |
| Agent types | a named kind and model in `agents.toml`, such as `sonnet`, with the effort fixed or left to the hire | you |
| Skills | `skills/<name>/`, each stored once | `factory add-skill NAME` proposes; you accept |

```sh
horchestra-team factory init        # you, in a plain terminal (--from <team.toml> seeds it)
horchestra-team factory             # its prompts and who uses them
horchestra-team factory agents      # the agent types a hire may choose
horchestra-team factory skills      # the factory's skills and the kit's, in one list
horchestra-team hire econ --from-factory --agent sonnet --effort high --skill deck-check
horchestra-team hire analyst --from-factory econ      # another name; the prompt's usual agent and skills
horchestra-team factory add-skill row-audit           # propose one skill of this project
horchestra-team factory accept "📝 docs: econ names row ids in errors"   # you, after a retro
horchestra-team factory reject              # sets the proposals aside (git stash)
```

| In the factory | In the project |
| --- | --- |
| `roles/<role>/ROLE.md`: a short, general prompt, how the role works anywhere | `.orchestra/roles/<role>/ROLE.local.md`: the orchestrator's adaptation to this project, read after it |
| `skills/<skill>/`: shared skills, each stored once | `.orchestra/roles/<role>/.claude/skills/`: extra skills, kept by upgrades |
| `roles/<role>/role.toml`: purpose, when to use it, what it needs, and what usually goes with it (`usual_agent`, skills, working agreement) | team.toml: MCPs (`--mcp`, from `.orchestra/mcps/<name>.json`), `--writes` paths, `--agy-allow` |
| `orchestrator/<topic>.md`: rules every orchestrator reads | |
| `orchestrator/<project>/<topic>.md`: rules for that project's orchestrator | a role of its own in `.orchestra/roles/<role>/`, not from the factory |

- **Agent types:** once `agents.toml` is committed, a hire must name one of
  its entries (`--agent`, or the prompt's `usual_agent`), and `--kind` and
  `--model` are refused. An entry that sets `effort` fixes it; one that
  leaves it out lets the orchestrator choose `--effort` at each hire. An
  entry you have not committed does not count. Without the file, a hire
  names kind, model and effort itself.
- **Skills at the hire:** `--skill` names replace what the prompt usually
  comes with. A factory skill is copied into the member's role folder and
  kept by upgrades; any other name is a skill the member must use.
- **Hiring** copies the role into the project and records its version. An
  upgrade replaces only what the factory brought, and takes the card's new
  fields unless the project had changed them.
- **Limits always hold:** MCPs and write paths work for Claude members, and a
  member whose kind cannot enforce them is refused, as is a card that tries to
  set them.
- **Which project uses what:** `projects/<project>.toml` (member →
  `role@version`), kept current by Horchestra and shown in CATALOG.md.
- **Proposals:** the retro edits the factory but never commits. You accept
  or reject, and a retro cannot close before you do.
- **glitch-walk:** `factory init` adds the `glitch-walk` skill
  (Glitch Cat Club, MIT) for the tutor's walks through the project's own code.

### Retros: every few hours, over several cycles

A cycle is about an hour of work, so the retro is not part of it. One retro
looks back over every cycle closed since the last one, by default every
four hours (`retro_every_hours = 8` in team.toml for once a day of work).
`horchestra-team flow` and the map say how many cycles wait and when a
retro is due; the orchestrator offers it at a pause, and you can ask for one
sooner.

```sh
horchestra-team retro            # due? which cycles wait?
horchestra-team retro start      # opens docs/retros/<NNN>-<date>/retro.md, types /retro in
horchestra-team retro sessions   # the conversations of every cycle in it
horchestra-team retro close      # marks the cycles covered, deletes the transcript copies
```

A retro has four layers:
- **project:** causes per cycle and subtask, with quoted evidence in
  `evidence.md` next to retro.md, which the gate requires;
- **factory:** the proposals above;
- **Horchestra:** friction whose cause is Horchestra itself, reported with
  `horchestra-team friction` (see below);
- **lessons:** up to three topics where you seemed unsure, each offered as
  a lesson (`teach`) or a walk (`glitch-walk`).

Each cycle's Process cost line (minutes per phase, approvals, reopens) is
listed in retro.md, and the retro must propose one simplification for every
rule it adds.

### Friction reports: what did not work in Horchestra

```sh
horchestra-team friction "approve said X" --evidence "the command and the exact message"
horchestra-team friction list            # open ones; --all shows closed ones too
horchestra-team friction show 3
horchestra-team friction close 3 fixed "why, in one line"   # not from a team's agent
```

Reports from every project wait in `~/.local/state/horchestra/friction/`, with
the date, project and Horchestra's version. They stay on your Mac: they can
quote project work. A report is a claim to check against the code; closing it
records the answer, so later retros do not repeat it. To be reminded when you
open Claude Code in the Horchestra folder, add a SessionStart hook there that
runs `python3 friction.py reminder`.

### Permission prompts go to the orchestrator

When a member stops on a permission prompt (Herdr shows it as `blocked`),
Horchestra reads the request from its pane and sends it to the
orchestrator, which answers with `horchestra-team approve <role>` (`--always`
picks the prompt's "always allow in this conversation" option) or
`horchestra-team deny <role>`. Its instructions say to approve only what
fits the member's brief and to bring you anything destructive, a push, or
outside the project. Works for Claude and Antigravity members; you can run
the same commands yourself. Antigravity asks whenever its own safety check
cannot run (e.g. the checking model is out of capacity), so without this an
agy member stalls until you answer it in its pane.

### Skills kit

Horchestra gives every team Matt Pocock's engineering skills
([mattpocock/skills](https://github.com/mattpocock/skills), MIT), from its own
copy in `skills-kit/`, split by job:

| Who | Skills |
|---|---|
| Orchestrator, on its own | `grilling`, `writing-for-agents`, `code-review`, `domain-modeling`, `pr`, `find-skills` (Horchestra's own) |
| Orchestrator, you type them | `/grill-with-docs`, `/to-spec`, `/to-tickets`, `/retro`, `/wayfinder`, `/setup-matt-pocock-skills` |
| Members | `tdd`, `diagnosing-bugs`, `prototype`, `research`, `codebase-design`, `simple-code` (Horchestra's own), `/teach` (you type it, in a tutor's pane) |
| Verifiers, as well | `read-through`, `prove-checks` (Horchestra's own) |

`simple-code` is named in every cycle and ad hoc task: code a person
understands on the first read, and nothing the task did not ask for.
`find-skills` searches public skills, reads their source and proposes at most
one; it never runs an installer, and you approve each skill before its files
are copied into one role's folder.

`implement-spec` and `chief-of-staff` are left out: they run tickets as
hidden subagents, which the team does with visible members.

Edit a skill in `skills-kit/` like any other Horchestra file; nothing
downloads over it. Each agent loads its set for its own session
(`--add-dir`, or skill paths for agy), so your own skill list is untouched;
running agents pick up edits when they restart or `respawn`. Matt Pocock's
newer versions come in by merge, keeping your edits: `horchestra-team kit
update` does it now, and the `hooks/pre-push` git hook does it before every
push, committing the merge on its own and stopping the push so you can look
first (see `skills-kit/VENDORED.md`). `horchestra-team kit` shows the kit,
and `kit = false` at the top of team.toml turns it off for a space. If you installed the `mattpocock-skills` Claude
Code plugin, Claude agents have every skill already and the kit adds nothing
to them. A member's `--only-skill` allowlist also blocks kit skills it does
not name.

### When the orchestrator offers a skill

Skills like `/retro` only start when you type them, so the orchestrator
offers them at the right moment instead, and on your "yes" runs
`horchestra-team slash <skill>`, which types the command into its own input
(or a tutor's) for you:

| Skill | Offered when |
|---|---|
| `/setup-matt-pocock-skills` | the repo has no `docs/agents/issue-tracker.md` (a "no" is saved in team.toml) |
| `/grill-with-docs` | you bring new work that needs decisions or several members, the orchestrator judges a decision should be recorded for good (glossary, ADR), or you ask for a more thorough grilling; it never starts one without your yes |
| `/to-spec`, `/to-tickets`, then `/compact` | the grilling has no open questions left |
| the retro (`retro start`) | closed cycles wait and `retro_every_hours` (4) have passed; with `cycles = false`, `/retro` after 8 done tasks |
| `/teach` (in the tutor's pane) | you park a question or say you don't understand something |

`horchestra-team flow` shows what is due; the orchestrator runs it at the
start of each session.

### Memory for the orchestrator (optional)

[claude-mem](https://github.com/thedotmack/claude-mem) gives an agent memory
across sessions: it notes what the agent does and hands the relevant notes
back when a new or compacted session starts. Horchestra offers it to
orchestrators only. A new orchestrator, or one restarted before you chose,
asks you once; the answer is saved as `memory = "on"` or `"off"` under
`[orchestrator]` in team.toml. Members never load it.

Install it once yourself, kept on your Mac and off by default:

```bash
DO_NOT_TRACK=1 npx claude-mem install --ide claude-code --provider claude --no-auto-start
npx claude-mem telemetry disable
claude plugin disable claude-mem@thedotmack   # Horchestra turns it on per orchestrator
```

With `--provider claude` there is no claude-mem account: notes and their
search index stay on your Mac, and each note is written by Haiku through your
Claude subscription (it counts toward your usage limits). `horchestra-team
memory [on|off]` shows or changes the choice; switching restarts the
orchestrator, and its conversation continues.

### After a Herdr restart

Herdr resumes the agents' conversations itself when its Claude/Codex
integrations are current. The plugin's startup hook then:

- matches resumed agents to roles by session id and restores names, labels
  and map links
- sends a resumed orchestrator a short note listing who came back (not after
  a live handoff, where nothing restarted)
- resumes, from the conversations recorded in team.toml, any agent Herdr did
  not bring back (Herdr only resumes sessions its integration still knew
  about), with its role profile; this includes a team Herdr resumed nothing
  of, as long as its labelled panes are there. An agent is resumed only into
  its own `team:<role>` pane holding nothing but an idle shell, only if its
  conversation file exists, and never if another pane already runs it
- starts a fresh orchestrator only when it has no saved conversation
- closes and reopens map and overview panes, which come back as idle shells,
  only when they keep their `horchestra-map` / `horchestra-overview` title,
  run no agent, and have only an idle shell in the foreground (checked with
  `herdr pane process-info`); panes titled with the pre-0.1 `Agent map` name
  are never closed automatically
- respawns every Claude member launched with a profile, because Herdr's plain
  `claude --resume` would bring back the instructions recorded when the
  conversation began; the orchestrator is refreshed from the current
  `orchestrator.md` the same way

Restore waits until the team's panes and agent states have stopped changing
for about 12 seconds before it restarts anyone: right after startup Herdr is
still finishing its own resumes, and restarting an agent then can leave its
name stuck on an empty pane. If that happens anyway (on restore or a manual
`respawn`), the agent is started in a fresh pane in the same tab and the
empty pane is closed, so no role is left without its agent; a pane id that
goes stale during startup is retried. Each agent's name is recorded in
team.toml (`agent_name`) and reused, so names stay the same across restarts.

Restore repairs each team on its own: one broken team.toml, or a pane that
disappears mid-way, does not stop the other teams; a failing team is retried
and dropped after 3 failures. Registered team files that no longer exist are
dropped. If two registered team.toml files share the same agent sessions (a
copied project), only the team whose folder holds those agents' working
directory is restored; when that cannot be told, both are skipped with a log
message. Give the copy a fresh team.toml. `respawn` and the profile
re-apply and orchestrator re-brief never restart or message a pane matched by
label alone; two panes with the same `team:R` label are reported as ambiguous.
`sync`/`status` never record the session of a pane found only by its label:
a recorded session is replaced only by an agent Horchestra started, an
explicit `adopt`/`init`, or a new conversation in the role's own terminal.

Members whose conversation cannot be resumed (no saved conversation, no
pane, or a pane running something else) are reported to the orchestrator and
never started fresh. When a starting agent stops at a question, typically
Claude asking to trust a folder it has not seen, Horchestra never answers it:
it sends a Herdr notification naming the folder and pane, and waits.

Moved projects: the registry keeps real paths, so a team reached through a
symlink (for example `~/Desktop/proj` after moving it to `~/Projects/proj`)
is followed to its new folder on the next start. Claude Code then asks once
whether to trust the new folder. Results are in
`herdr plugin log list --plugin horchestra`.

### Closing and reopening a space

`team.toml` records every agent's conversation, so a team survives closing
its whole space. From a shell in any space:

```bash
cd ~/path/to/project
horchestra-team reopen
```

It creates a space named after the project, opens one tab per role in team
order, resumes each agent's own conversation with its profile and name
(`claude --resume …`, `codex resume …`, `agy --conversation …`), reopens the maps, and tells the
orchestrator who came back. A member whose conversation no longer exists on
disk starts fresh with its task. It refuses while any pane, in any space, still runs one of the team's
sessions or is a `team:<role>` pane inside the project folder; use `sync` in
that space, or close those panes first. Extra panes, splits and scrollback are not restored; work on disk
is untouched by closing a space, but an agent's in-progress turn is lost, so
close when agents are idle.

## Configuration

| Setting | Where | Default |
| --- | --- | --- |
| Map width (docked left/right) | a number in `$(herdr plugin config-dir horchestra)/width` | 32 |
| Map height (docked top/bottom) | a number in `…/height` | 14 |
| Map side | shift+W/A/S/D in a map, or `left`/`right`/`top`/`bottom` in `…/map_side` | `left` |
| Overview side | shift+W/A/S/D in the overview, or `…/overview_side` | `bottom` |
| Edge animation | `off` in `$(herdr plugin config-dir horchestra)/animate` (or `HORCHESTRA_ANIMATE=0`) | on |
| Map toggle key | the managed block in Herdr's config, or bind `horchestra.toggle` yourself | `prefix+m` |
| Overview key | the managed block, or bind `horchestra.overview` yourself | `prefix+M` (`prefix+shift+m`) |
| Team-start key | bind the `horchestra.team-up` action | none |
| Default member agent | `default_kind` in team.toml | `claude` |
| Plugin state | `HORCHESTRA_STATE_DIR` | `~/.local/state/horchestra` |

### Upgrading from the pre-0.1 names

Earlier builds were called `agent-map` with `agentmap-team` /
`agentmap-tag`. Re-run `horchestra.setup` after installing: it replaces the
old key binding, links the new commands, keeps `agentmap-team` /
`agentmap-tag` as deprecated aliases (running agents may still use them), and
the state folder moves to `~/.local/state/horchestra` on first use. Run
`horchestra-team respawn --all` and `respawn orchestrator` so running agents
get instructions with the new names.

## Uninstall

```bash
herdr plugin action invoke horchestra.teardown
herdr plugin uninstall horchestra
```

`teardown` removes only what `setup` added. `team.toml` files in your
projects and the state directory are left in place.

## How it works

- Uses only Herdr's public surfaces: the `herdr` CLI and the documented event
  socket. No private TUI protocol, no screen scraping for state. The screen
  is read only to see whether you are typing into an agent's input box or a
  trust prompt is waiting.
- Events only trigger a fresh read, and unknown fields are ignored, so new
  Herdr releases can add fields or events without breaking it.
- The map reconnects with backoff after server restarts and updates, and
  falls back to polling if subscriptions are rejected.
- Agent relationships are pane tokens (`agentmap_parent`, `agentmap_role`,
  …) shown by the map; `team.toml` and session ids make them durable.

## Security

The plugin runs as your user. `setup` writes symlinks into `~/.local/bin` and
`~/.claude/agents` and a marked block into Herdr's config; the startup hook
and `hire` start agents on your machine. Read `install.py` and
`herdr-plugin.toml` before installing, as with any Herdr plugin.

## Known limits

- An agent restarted before it ever replied has no saved conversation and
  cannot be resumed (a fresh orchestrator is started; such members are
  reported).
- Each map takes about 32 columns (or 14 rows) in its tab. Herdr moves panes
  only by keyboard or command, not by dragging, so maps are docked with
  shift+W/A/S/D; dragging a border still resizes them. Docked top or bottom
  in a tab split into columns, a map spans the pane it docks against, not
  the whole tab.
- `hire` and `fire` rewrite team.toml, dropping comments added by hand.
- Files in `~/.claude/agents` are also offered as subagents in every Claude
  session; the orchestrator's description asks Claude not to use it that way.
- Manually tagged panes (`horchestra-tag`) lose their tags on a Herdr restart.
- A Codex member running in a read-only sandbox cannot reach Herdr's socket,
  so it cannot `report` or `message`; the orchestrator can still message it
  and read its output.
- Hiring a Claude member writes `.claude/agents/horchestra-<role>.md` into the
  project; commit it or add `.claude/agents/horchestra-*.md` to `.gitignore`.

## Development

```bash
gh repo clone SimoneDaniotti/horchestra   # or git clone https://github.com/SimoneDaniotti/horchestra
cd horchestra
herdr plugin link .            # run your working copy
python3 install.py install     # same as the setup action
python3 -m unittest discover -s tests -t .
```

README screenshots are real map output: `herdr pane read <map-pane> --format ansi
> map.ansi`, then `python3 tools/ansi2html.py map.ansi map.html --squeeze` and a
headless-browser screenshot of the page. The animated demo is the real map
driven by a scripted team and a stand-in `herdr` (`tools/demo/`); record it
with [vhs](https://github.com/charmbracelet/vhs): `vhs tools/demo/demo.tape`.

## Credits

Horchestra is built on [Herdr](https://herdr.dev)'s plugin system and
public CLI. Several ideas came from other Herdr plugins; no code was copied
from them:

| Idea | From |
| --- | --- |
| Card-style agent nodes and a tree/graph view of agents | [herdr-world](https://github.com/IvoryHeart/herdr-world) |
| A details box for the selected item under the graph | [herdr-dagr](https://github.com/aemrebarut/herdr-dagr) |
| Agent-reported progress, "needs you" flags, adopting agent panes you already started | [herdr-projects](https://github.com/eliasstravik/herdr-projects) |
| Per-vendor agent icons and colours | [herdr-radar](https://github.com/hhdebb/herdr-radar), herdr-world |
| Nesting agents under the agent that spawned them | [herdr-pi-tree](https://github.com/edxeth/herdr-pi-tree) |
| A side panel that sits next to each agent tab | [agent-panel](https://github.com/flowy11/agent-panel) |
| Edges that light up while an agent runs, an activity sparkline from session transcripts; `z` opens zoetrope itself | [zoetrope](https://github.com/furkankly/zoetrope) |

## License

MIT
