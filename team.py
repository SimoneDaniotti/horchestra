#!/usr/bin/env python3
"""Per-space agent teams declared in team.toml.

team.toml is the single source of truth for a space's team. It starts with
only an orchestrator; the orchestrator grows and shrinks the team with
`horchestra-team hire/fire`, or edits the file and runs `horchestra-team sync`.

Each member's agent session id is recorded in team.toml. Herdr persists
those ids and resumes the same sessions after a server restart, so `restore`
(run by the plugin's startup hook) can find every member again and repair
names, map tags, and the orchestrator's instructions. Pane labels
(`team:<role>`) are the fallback when a session did not resume; they are
used to find and tag panes, never on their own to close or restart one.
"""

import argparse
import contextlib
import copy
import datetime
import hashlib
import itertools
import json
import os
import re
import shlex
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import herdr_client as hc  # noqa: E402
import activity  # noqa: E402
import board  # noqa: E402
import cycles  # noqa: E402
import explore  # noqa: E402
import friction  # noqa: E402
import retros  # noqa: E402
import factory  # noqa: E402
import gate_question  # noqa: E402
import human  # noqa: E402
import kit  # noqa: E402
import outbox  # noqa: E402
import roles  # noqa: E402
import tasks  # noqa: E402
import worktree  # noqa: E402
from guides import (  # noqa: E402
    APPROVE_HOW, EXPLORE_GUIDE, FRESH_NOTE, GLOSSARY_RULE, LIGHT_PLAN_GUIDE, PHASE_GUIDE, REPORT_HOWTO,
    RESUME_NOTE, RETRO_GUIDE, SIMPLE_CODE, TASK_HOWTO,
)
from screen import PROMPT_CHARS, PROMPT_CONTEXT, _always_option, folder_question, permission_prompt  # noqa: E402
from teamfile import (  # noqa: E402
    TEAM_FILE, ORCHESTRATOR, ROLE_RE, SKILL_RE, MEMORY_CHOICES, PROFILE_KINDS, TeamError,
    find_team_file, project_root, is_unsafe_root, load, validate, validate_entry, agy_allow, dump, save, create_team, new_team,
)

PLUGIN_ROOT = os.path.dirname(os.path.realpath(__file__))
LABEL_PREFIX = "team:"
# Only Horchestra starts this agent: typed by hand it would lack the kit, the hooks and the settings.
ORCHESTRATOR_AGENT = "horchestra-orchestrator"
AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")  # Herdr agent names
START_TIMEOUT_MS = 90000
READY_WAIT_MS = 300000
RESTORE_SECONDS = 1800
IDLE_TEAM_SECONDS = 300
LEGACY_STATE_DIR = os.path.expanduser("~/.local/state/herdr-agent-map")
# Members' PreToolUse hook blocking git push, reset --hard and the like.
GUARD_COMMAND = "python3 " + shlex.quote(os.path.join(PLUGIN_ROOT, "guard.py"))
ANSWER_WAIT = 30.0  # seconds for Claude Code to write an answer to the transcript
# The orchestrator's PostToolUse hook recording a gate the human approved in a question.
GATE_COMMAND = shlex.quote(os.path.join(PLUGIN_ROOT, "bin", "horchestra-team")) + " cycle approve --via-question"
WRITES_GUARD = os.path.join(PLUGIN_ROOT, "writes_guard.py")
# Flow prompts: when the orchestrator offers the human a type-only skill.
SETUP_DOC = os.path.join("docs", "agents", "issue-tracker.md")  # /setup-matt-pocock-skills writes it
RETRO_AFTER = 8  # tasks done since the last retro before offering /retro
DEFAULT_COMMIT_SKILL = "commit_custom"
# claude-mem (github.com/thedotmack/claude-mem): optional memory across
# sessions, for the orchestrator only. Each orchestrator's human chooses once
# ([orchestrator] memory = "on" | "off"); members never load it.
MEMORY_PLUGIN = "claude-mem@thedotmack"
MEMORY_INSTALL = (
    "claude-mem is not installed. The human installs it once, in a terminal outside the agents:\n"
    "  DO_NOT_TRACK=1 npx claude-mem install --ide claude-code --provider claude --no-auto-start\n"
    "  npx claude-mem telemetry disable\n"
    "  claude plugin disable claude-mem@thedotmack   # off by default; Horchestra turns it on per orchestrator\n"
    "then runs `horchestra-team memory on` again."
)


def _state_dir():
    explicit = os.environ.get("HORCHESTRA_STATE_DIR") or os.environ.get("AGENTMAP_STATE_DIR")
    if explicit:
        return explicit
    path = os.path.expanduser("~/.local/state/horchestra")
    if not os.path.exists(path) and os.path.isdir(LEGACY_STATE_DIR):
        try:
            os.rename(LEGACY_STATE_DIR, path)  # one-time move from the pre-0.1 name
        except OSError:
            return LEGACY_STATE_DIR
    return path


STATE_DIR = _state_dir()
AGY_CONVERSATIONS = os.path.expanduser("~/.gemini/antigravity-cli/conversations")
AGY_HISTORY = os.path.expanduser("~/.gemini/antigravity-cli/history.jsonl")  # every prompt, with its folder
REGISTRY = os.path.join(STATE_DIR, "teams.json")
TERMINALS = os.path.join(STATE_DIR, "terminals.json")
PROMPTS_DIR = os.path.join(STATE_DIR, "prompts")  # system prompts the map opened in the viewer


def agent_file():
    """The installed orchestrator session agent (honours $CLAUDE_CONFIG_DIR)."""
    return os.path.join(roles.claude_config_dir(), "agents", f"{ORCHESTRATOR_AGENT}.md")


# The most capable Claude model: the alias follows its newest version. `args` in team.toml overrides it.
ORCHESTRATOR_MODEL = "fable"
# Kinds whose recorded conversation Horchestra can resume itself.
RESUMABLE_KINDS = ("claude", "codex", "agy")
# Onboarding agreements: (team.toml key, how the member's instructions phrase it).
ONBOARDING = (
    ("call_when", "The orchestrator brings you in for"),
    ("handoff", "How you receive work"),
    ("reporting", "When to report back"),
)
class CycleMoved(TeamError):
    """The cycle changed between checking its gate and moving it."""


# ---- team.toml ----------------------------------------------------------


# ---- herdr context ------------------------------------------------------


class Space:
    """The workspace a team lives in, plus a cached pane list."""

    def __init__(self, workspace_id, team_file, team):
        self.workspace_id = workspace_id
        self.team_file = team_file
        self.root = os.path.dirname(team_file)
        self.team = team
        self.refresh()

    def refresh(self):
        self.panes = hc.list_panes(self.workspace_id)
        self.names = {}
        self.by_label = {
            p.get("label"): p for p in self.panes if isinstance(p.get("label"), str)
        }
        self.labelled = {}
        for p in self.panes:
            if isinstance(p.get("label"), str):
                self.labelled.setdefault(p["label"], []).append(p)
        self.by_session = {session_of(p): p for p in self.panes if session_of(p)}

    def entry(self, role):
        name = (role or "").lower()
        if name == ORCHESTRATOR:
            return self.team["orchestrator"]
        return next((m for m in self.team["member"] if m["role"].lower() == name), None)

    def role_name(self, role):
        """`role` spelled as in team.toml (FE for fe), or unchanged when it is not on the team."""
        if (role or "").lower() == ORCHESTRATOR:
            return ORCHESTRATOR
        return (self.entry(role) or {}).get("role", role)

    def pane(self, role):
        """Find a role's pane by its recorded agent session, else its label."""
        entry = self.entry(role) or {}
        pane = self.by_session.get(entry.get("session"))
        return pane or self.by_label.get(LABEL_PREFIX + role)

    def verified_pane(self, role):
        """A role's pane for operations that close or restart it.

        Returns (pane, None), or (None, why). A label is free text any pane
        can carry, so it is not proof on its own: the pane must run the
        recorded session or, before a session is recorded, carry both the
        label and the role token that sync wrote.
        """
        entry = self.entry(role) or {}
        session = entry.get("session")
        if isinstance(session, str) and session:
            pane = self.by_session.get(session)
            if pane:
                return pane, None
            return None, f"no pane runs {role}'s recorded session"
        labelled = self.labelled.get(LABEL_PREFIX + role, [])
        if len(labelled) > 1:
            ids = ", ".join(p.get("pane_id", "?") for p in labelled)
            return None, f"{len(labelled)} panes are labelled {LABEL_PREFIX}{role} ({ids}); ambiguous"
        if labelled and tokens_of(labelled[0]).get(hc.TOKEN_ROLE) == role:
            return labelled[0], None
        return None, f"no pane is verifiably {role} (no recorded session)"

    def label_only(self, role, pane):
        """True when `pane` matched `role` only by label, against a recorded session.

        Such a pane may be another team's agent sharing the label, so sync
        must not record its session (which would make verified_pane trust it)
        nor tag or rename it.
        """
        recorded = (self.entry(role) or {}).get("session")
        if not (pane and isinstance(recorded, str) and recorded and session_of(pane) != recorded):
            return False
        return not (self.same_terminal(role, pane) or cleared_from(session_of(pane), recorded))

    def same_terminal(self, role, pane):
        """Whether `pane` is the terminal last recorded for `role` by this team.

        Terminals are recorded only for verified panes, and a terminal id is
        per pane, so a new session there (e.g. after /clear) is still ours.
        """
        terminal = pane.get("terminal_id") if pane else None
        return bool(terminal) and known_terminals(self.team_file).get(role) == terminal

    def agent_name(self, role):
        """The Herdr agent name for a role, unique across the whole server.

        Herdr agent names are global, so two projects with the same folder
        name (two "api" checkouts) would collide on `<folder>-<role>`. The
        name carries a short hash of the team root, except where this team's
        own pane already holds the plain name (teams named before the hash).
        """
        names = self.__dict__.setdefault("names", {})
        if role not in names:
            recorded = (self.entry(role) or {}).get("agent_name") if getattr(self, "team", None) else None
            plain = self.plain_agent_name(role)
            if isinstance(recorded, str) and AGENT_NAME_RE.match(recorded) and self.name_free_for(role, recorded):
                names[role] = recorded  # keep the name across restarts
            else:
                names[role] = plain if self.holds_name(role, plain) else self.hashed_agent_name(role)
        return names[role]

    def name_free_for(self, role, name):
        """Whether `name` is unused, or used by this role's own pane."""
        if getattr(self, "panes", None) is None:
            return True
        named = (hc.call_quiet("agent", "get", name) or {}).get("agent") or {}
        if not named.get("pane_id"):
            return True
        pane = self.pane(role)
        return bool(pane) and named.get("pane_id") == pane.get("pane_id")

    def holds_name(self, role, name):
        """Whether the agent called `name` runs in this role's own pane."""
        if getattr(self, "panes", None) is None:
            return False
        pane = self.pane(role)
        if not pane or not pane.get("agent"):
            return False
        named = (hc.call_quiet("agent", "get", name) or {}).get("agent") or {}
        return named.get("pane_id") == pane.get("pane_id")

    def plain_agent_name(self, role):
        # Derived from the project dir, not the workspace id, so names stay
        # the same after a Herdr restart renumbers workspaces. Kept exactly
        # as before so existing teams keep their names.
        project = re.sub(r"[^a-z0-9_-]", "-", os.path.basename(self.root).lower())
        role = re.sub(r"[^a-z0-9_-]", "-", role.lower())
        name = f"{project[: 31 - len(role) - 1]}-{role}"
        if not name[:1].isalpha():
            name = "t" + name
        return name[:32]

    def hashed_agent_name(self, role):
        """`<folder>-<hash>-<role>`, within Herdr's [a-z][a-z0-9_-]{0,31}."""
        digest = hashlib.sha1(os.path.abspath(self.root).encode()).hexdigest()[:4]
        suffix = f"-{digest}-" + re.sub(r"[^a-z0-9_-]", "-", role.lower())
        project = re.sub(r"[^a-z0-9_-]", "-", os.path.basename(self.root).lower())
        if not project[:1].isalpha():
            project = "t" + project
        return project[: 32 - len(suffix)] + suffix


def kind_of(pane):
    """The `--kind` that starts the agent in `pane` (Herdr may say "antigravity")."""
    agent = pane.get("agent")
    return "agy" if agent in ("antigravity", "antigravity-cli", "antigravity_cli") else agent


def session_of(pane):
    session = pane.get("agent_session")
    value = session.get("value") if isinstance(session, dict) else None
    return value if isinstance(value, str) and value else None


def cleared_from(session, recorded):
    """Whether Claude conversation `session` began as a /clear of `recorded`, directly or through others.

    Claude Code writes where a conversation came from at its top. Terminal
    ids do not survive a Herdr restart, so after one this is the only proof
    that a cleared member is still ours.
    """
    import glob

    for _ in range(8):  # a member cleared more often than this is adopted by hand
        if not session:
            return False
        pattern = os.path.join(glob.escape(roles.claude_config_dir()), "projects", "*", f"{glob.escape(session)}.jsonl")
        session = next((origin for path in glob.glob(pattern) for origin in [_origin(path)] if origin), None)
        if session == recorded:
            return True
    return False


def _origin(transcript):
    """The conversation a Claude transcript says it derives from, or None."""
    try:
        with open(transcript, encoding="utf-8", errors="replace") as fh:
            for line in itertools.islice(fh, 40):
                if '"derived-from"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                sessions = entry.get("sessions") if isinstance(entry, dict) and entry.get("type") == "derived-from" else None
                first = sessions[0] if isinstance(sessions, list) and sessions else None
                origin = first.get("id") if isinstance(first, dict) else None
                return origin if isinstance(origin, str) and origin else None
    except OSError:
        pass
    return None


def register(team_file):
    """Remember team files (by real path) so the startup hook can restore them."""
    team_file = os.path.realpath(team_file)
    teams = registered()
    if team_file not in teams:
        write_registry(set(teams) | {team_file})


def unregister(team_files):
    """Drop team files from the restart list; returns those that were on it."""
    gone = {os.path.realpath(t) for t in team_files} | set(team_files)
    teams = registered()
    dropped = [t for t in teams if t in gone or os.path.realpath(t) in gone]
    if dropped:
        write_registry(t for t in teams if t not in dropped)
    return dropped


def follow_moved_teams(log=print):
    """Registry entries reached through a symlink (a moved project) -> real paths.

    Returns the (old, new) pairs. Their recorded terminals move along, and
    the human is told Claude will ask once to trust the new folder.
    """
    moved = [(t, os.path.realpath(t)) for t in registered()
             if os.path.realpath(t) != t and os.path.isfile(os.path.realpath(t))]
    if not moved:
        return []
    write_registry({dict(moved).get(t, t) for t in registered()})
    data = _read_json(TERMINALS, {})
    if isinstance(data, dict) and any(old in data for old, _ in moved):
        for old, new in moved:
            if old in data:
                data.setdefault(new, data.pop(old))
        with open(TERMINALS, "w") as fh:
            json.dump(data, fh, indent=2)
    for old, new in moved:
        log(f"{new}: the project moved here from {os.path.dirname(old)}; Claude Code will ask "
            f"once whether to trust {os.path.dirname(new)} (answer in the agent's pane)")
    return moved


def write_registry(teams):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = REGISTRY + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(sorted(set(teams)), fh, indent=2)
    os.replace(tmp, REGISTRY)


def _read_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def known_terminals(team_file):
    data = _read_json(TERMINALS, {})
    entry = data.get(team_file) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}


def remember_terminals(team_file, terminals):
    """A restart gives every pane a new terminal_id; a live handoff keeps them."""
    data = _read_json(TERMINALS, {})
    data = data if isinstance(data, dict) else {}
    if data.get(team_file) == terminals:
        return
    data[team_file] = terminals
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(TERMINALS, "w") as fh:
        json.dump(data, fh, indent=2)


def registered():
    try:
        with open(REGISTRY) as fh:
            teams = json.load(fh)
    except (OSError, ValueError):
        return []
    return [t for t in teams if isinstance(t, str)] if isinstance(teams, list) else []


def plugin_context():
    try:
        ctx = json.loads(os.environ.get("HERDR_PLUGIN_CONTEXT_JSON") or "{}")
    except ValueError:
        ctx = {}
    return ctx if isinstance(ctx, dict) else {}


def caller_pane():
    ctx = plugin_context()
    for value in (os.environ.get("HERDR_PANE_ID"), ctx.get("pane_id"), ctx.get("focused_pane_id")):
        if isinstance(value, str) and value:
            return value
    return None


def resolve_space(team_file=None, create=False, read_only=False):
    """The caller's space and its team.

    Only `create` callers (up, init, adopt) may write a new team.toml, and
    never straight into the home folder or / unless the path is given with
    --file. `read_only` callers (scan, roles) work without a team.toml: they
    get an empty team that is neither saved nor registered.
    """
    pane_id = caller_pane()
    pane = hc.get_pane(pane_id) if pane_id else {}
    workspace = (
        pane.get("workspace_id")
        or os.environ.get("HERDR_WORKSPACE_ID")
        or plugin_context().get("workspace_id")
    )
    if not workspace:
        raise TeamError("run this inside a Herdr pane (no workspace context)")
    cwd = pane.get("foreground_cwd") or pane.get("cwd") or os.getcwd()
    explicit = team_file or os.environ.get("HORCHESTRA_TEAM_FILE") or os.environ.get("AGENTMAP_TEAM_FILE")
    path = explicit
    # Plugin actions run from the plugin root, so only trust the shell cwd
    # when invoked from a terminal (e.g. by the orchestrator).
    if not path and not os.environ.get("HERDR_PLUGIN_ID"):
        path = find_team_file(os.getcwd())
    path = path or find_team_file(cwd)
    if path and not os.path.isfile(path):
        if not create:
            raise TeamError(f"{path} does not exist; run `horchestra-team up --file {path}` to create it")
        if not os.path.isdir(os.path.dirname(os.path.abspath(path))):
            raise TeamError(f"cannot create {path}: its folder does not exist")
        create_team(path)
    elif not path:
        path = os.path.join(project_root(cwd), TEAM_FILE)
        if read_only:
            return Space(workspace, os.path.abspath(path), new_team()), pane
        if not create:
            raise TeamError(f"no {TEAM_FILE} found from {cwd}; run `horchestra-team up` "
                            "in the project folder first")
        if is_unsafe_root(os.path.dirname(path)):
            raise TeamError(f"not creating {path}: {os.path.dirname(path)} is your home folder or /, "
                            "not a project. cd into the project folder first, or pass "
                            f"`--file {path}` if you really want a team there")
        create_team(path)
    path = os.path.abspath(path)
    if create:
        # Only up/init/adopt (and reopen) put a team on the restart list, so
        # `forget` sticks when members later run status/message/sync.
        register(path)
    return Space(workspace, path, load(path)), pane


# ---- spawning -----------------------------------------------------------


# Herdr's integration for each kind: it reports the conversation id, without which nothing can resume it.
INTEGRATIONS = {"claude": "claude", "codex": "codex", "agy": "antigravity-cli"}


def lost_at_restart(kind):
    """A warning when Herdr cannot learn this kind's conversation ids, else ''."""
    integration = INTEGRATIONS.get(kind)
    state = hc.integration_states().get(integration, "")
    if not integration or not ("not installed" in state or "outdated" in state):
        return ""
    return (f"WARNING: Herdr's {integration} integration is {state}, so this agent's conversation is not recorded "
            f"and cannot be resumed after a Herdr restart. Ask the human to run `herdr integration install {integration}`.")


def start_agent(name, kind, pane_id, args):
    """Start an agent in a fresh shell pane, retrying while the shell boots."""
    lost = lost_at_restart(kind)
    if lost:
        print(lost)
    argv = ["agent", "start", name, "--kind", kind, "--pane", pane_id,
            "--timeout", str(START_TIMEOUT_MS)]
    if args:
        argv += ["--", *args]
    last = None
    for attempt in range(5):
        try:
            started = hc.call(*argv, timeout=START_TIMEOUT_MS / 1000 + 10)
            # Herdr can report an agent ready while it still draws or is about to
            # ask about a folder; this answers Horchestra's own folders meanwhile.
            wait_until_drawn(pane_id)
            return started
        except hc.HerdrError as exc:
            last = exc
            if exc.code == "agent_not_ready":
                return wait_until_ready(name, pane_id)
            if exc.code == "timeout":
                break
            time.sleep(1.0 + attempt)
    raise TeamError(f"could not start {kind} as {name}: {last}")


def is_kit_folder(folder):
    """Whether `folder` is Horchestra's own skills kit (which Horchestra writes itself)."""
    base = os.path.realpath(kit.root(STATE_DIR))
    path = os.path.realpath(os.path.expanduser(folder))
    return path == base or path.startswith(base + os.sep)


def is_team_worktree(folder):
    """Whether `folder` is a member worktree Horchestra made in a team's project.

    That is `<project>/.worktrees/<role>`, a git worktree, in a project
    whose team.toml is on the restart list (so the human started a team there).
    """
    path = os.path.realpath(os.path.expanduser(folder))
    parent = os.path.dirname(path)
    if os.path.basename(parent) != worktree.DIR or not os.path.isfile(os.path.join(path, ".git")):
        return False
    team_file = os.path.join(os.path.dirname(parent), "team.toml")
    return any(os.path.realpath(t) == team_file for t in registered())


def factory_dirs():
    """The factory folder for a Claude orchestrator's --add-dir ([] when there is none).

    A retro leaves its proposals there, uncommitted, for the human to accept;
    without the folder Claude Code refuses those writes as outside the project.
    """
    return [factory.root()] if factory.exists() else []


def is_factory_folder(folder):
    return bool(factory_dirs()) and os.path.realpath(os.path.expanduser(folder)) == os.path.realpath(factory.root())


def is_own_folder(folder):
    return is_kit_folder(folder) or is_team_worktree(folder) or is_factory_folder(folder)


def accept_own_folder(pane_id, log=print):
    """Answer an agent's folder-trust question when the folder is Horchestra's own.

    A new Claude agent asks once about the kit folder its launch adds (and
    an orchestrator about the factory, where its retro proposals go), and a
    new Antigravity agent about the member worktree it starts in. Horchestra
    made each of them, so the answer is yes. Any other
    folder is still the human's to answer. True when it answered.

    Claude takes the answer only one key at a time: the cursor is moved,
    seen on "Yes", and then Enter goes alone. It may ask again (for
    another folder, or when a key was lost), so this looks a few times.
    """
    answered = False
    for _ in range(6):
        found = folder_question(hc.read_text(pane_id, lines=40, source="detection"))
        if not found or not is_own_folder(found[0]):
            break
        folder, moves = found
        for key in moves:
            hc.call("pane", "send-keys", pane_id, key)
            time.sleep(0.5)
        if moves:
            time.sleep(1)
            continue  # read again: Enter only once the cursor is seen on "Yes"
        hc.call("pane", "send-keys", pane_id, "enter")
        if not answered:
            log(f"let the agent in pane {pane_id} use {folder} (Horchestra made it)")
        answered = True
        time.sleep(3)
    return answered


def wait_until_ready(name, pane_id, log=print):
    """The agent is up but asking the human something (e.g. folder trust).

    Only a question about a folder Horchestra made is answered here;
    anything else waits for the human, then this continues.
    """
    if accept_own_folder(pane_id, log):
        ready = hc.call_quiet("agent", "wait", name, "--until", "idle", "--until", "done",
                              "--timeout", "15000", timeout=25)
        if ready is not None:
            return ready
    screen = hc.read_text(pane_id, lines=30)
    if "trust this folder" in screen.lower():
        pane = hc.call_quiet("pane", "get", pane_id) or {}
        folder = ((pane.get("pane") or {}).get("cwd")) or "its folder"
        ask = f"Claude asks whether to trust {folder}: answer in pane {pane_id}"
    else:
        ask = f"{name} is asking you something in pane {pane_id}"
    log(f"{ask}; continuing once it is ready…")
    # Also as a Herdr notification: the startup hook's log is easy to miss.
    hc.call_quiet("notification", "show", "Horchestra: your answer is needed", "--body", ask,
                  "--sound", "request")
    try:
        return hc.call("agent", "wait", name, "--until", "idle", "--until", "done",
                       "--timeout", str(READY_WAIT_MS), timeout=READY_WAIT_MS / 1000 + 10)
    except hc.HerdrError as exc:
        raise TeamError(f"{name} is still not ready; answer its prompt, then run `horchestra-team sync`") from exc


def prompt(target, text):
    """Send `text` to the agent in pane `target`; False when it was queued.

    While the human has a draft in that agent's input box, or a dialog is
    open, the text waits (outbox.py) and goes in once the box is free,
    instead of landing in the draft or answering the dialog.
    """
    return outbox.send(target, text, outbox.herdr_prompt)


def held_note(role):
    return f" (queued: {role}'s input box holds a draft or a dialog is open; it goes in once that is gone)"


def new_member_pane(space, cwd, role):
    """Each member gets its own tab, named after its role."""
    created = hc.call("tab", "create", "--workspace", space.workspace_id,
                      "--label", role, "--cwd", cwd)
    return created["root_pane"]["pane_id"]


def name_tabs(space, log=print):
    """Keep each agent's tab named after its role.

    Only renames a tab when the role's own pane runs an agent and that is
    the only agent in it (plain shells and map panes do not count), since
    one tab cannot carry two names and a dead role pane must not name a tab
    after another agent.
    """
    if space.team.get("name_tabs") is False:
        return
    tabs = {t.get("tab_id"): t.get("label") for t in
            (hc.call_quiet("tab", "list", "--workspace", space.workspace_id) or {}).get("tabs") or []}
    agents_per_tab = {}
    for p in space.panes:
        if p.get("agent") and not tokens_of(p).get(hc.TOKEN_VIEW):
            agents_per_tab[p.get("tab_id")] = agents_per_tab.get(p.get("tab_id"), 0) + 1
    for role in [ORCHESTRATOR] + [m["role"] for m in space.team["member"]]:
        pane = space.pane(role)
        if not pane or not pane.get("agent") or tokens_of(pane).get(hc.TOKEN_VIEW):
            continue
        tab = pane.get("tab_id")
        if tab in tabs and agents_per_tab.get(tab) == 1 and tabs[tab] != role:
            if hc.call_quiet("tab", "rename", tab, role) is not None:
                tabs[tab] = role


def team_context(space, role):
    """Standing member instructions (a Claude member's session agent holds them)."""
    entry = space.entry(role) or {}
    text = (
        f"You are the {role} member of an agent team in this Herdr space, "
        f"coordinated by an orchestrator agent (Herdr agent "
        f"`{space.agent_name(ORCHESTRATOR)}`). Work only on your brief and do not "
        "edit team.toml. "
    )
    agreed = [f"{label}: {entry[key].rstrip('.')}." for key, label in ONBOARDING if entry.get(key)]
    if agreed:
        text += "\n\nAgreed when you were onboarded (follow these):\n" + "\n".join(
            f"- {a}" for a in agreed) + "\n\n"
    if entry.get("worktree"):
        into = integration_branch(space) or "the integration branch"
        text += (f"\n\nYou work in your own git worktree, {worktree.rel_path(role)}, on branch "
                 f"`{worktree.branch_for(role)}`; the team's integration branch is `{into}`. Commit "
                 "your work there in small commits (put the issue number in the message when there is "
                 f"one). Before you report a task done, run `git merge {into}`, resolve any conflicts, "
                 "run the tests, and commit. Never switch branches and never edit the main checkout; "
                 "the orchestrator reviews your branch and merges it.\n\n")
    kind = entry.get("kind") or space.team.get("default_kind", "claude")
    if kind == "agy":
        text += ("Your terminal runs in a sandbox that cannot start `horchestra-team`: run every "
                 "`horchestra-team` command outside the sandbox from the first try (Horchestra "
                 "pre-allows it). The sandbox also blocks every network connection, 127.0.0.1 "
                 "included, and no setting opens it: when a command needs a local server and fails "
                 "with \"Operation not permitted\", run that same command again outside the sandbox, "
                 "and say in your report which commands ran there. ")
    text += GLOSSARY_RULE
    text += commit_rule(space.team, kind)
    if git_guard_on(space.team):
        text += ("Git: never push, `reset --hard`, `clean -f`, delete branches or "
                 "discard changes; the orchestrator merges and pushes (Horchestra blocks these "
                 "commands for Claude members). ")
    mates = roster(space, exclude=role)
    if mates:
        text += ("\n\nYour teammates when you joined (`horchestra-team status` shows the "
                 "current team); message one with `horchestra-team message <role> \"...\"` "
                 "when your work affects theirs:\n" + mates + "\n\n")
    return (
        text
        + TASK_HOWTO
        + REPORT_HOWTO
        + "When you finish, end with a short summary of what you changed and "
        "anything the orchestrator must know."
    )


def roster(space, exclude=None):
    """One line per team agent: role, kind, what it does, when to call it."""
    lines = []
    for m in space.team["member"]:
        if exclude and m["role"].lower() == exclude.lower():
            continue
        kind = m.get("kind") or space.team.get("default_kind", "claude")
        line = f"- {m['role']} ({kind}): {m.get('task') or 'no task recorded'}"
        if m.get("call_when"):
            line += f". Call when: {m['call_when'].rstrip('.')}"
        lines.append(line)
    return "\n".join(lines)


def member_brief(member, task=None):
    text = "Your brief:\n\n" + (member.get("task") or "(wait for instructions from the orchestrator)")
    if task:
        text = (f"[horchestra] task #{task['id']} from the orchestrator. " + text
                + (f"\n\n{explore_rules(task)}" if task.get("explore") else "")
                + f"\n\nWhen it is finished, run `horchestra-team done {task['id']} \"<one-line summary>\"`"
                f" (or `horchestra-team blocked {task['id']} \"<why>\"`).")
    return text


def explore_rules(task):
    return (f"This is exploration {task['explore']:03d}, not cycle work: nothing you find is decided. "
            "Use the research or prototype skill when it fits. Put any code in "
            f"{task.get('scratch', 'the exploration scratch folder')} and never import it from the project. "
            f"Record each finding as you go with `horchestra-team explore finding {task['explore']} "
            "\"<the claim>\" --evidence \"<files, commands, numbers>\"`, dead ends too.")


def task_prompt(task):
    if task.get("explore"):
        return (f"[horchestra] task #{task['id']} from the orchestrator: {task['text']}\n\n"
                f"{explore_rules(task)} When it is finished, run `horchestra-team done {task['id']} "
                f"\"<one-line summary>\"`; if you cannot finish it, run `horchestra-team blocked {task['id']} "
                "\"<why>\"`.")
    if task.get("subtask"):
        return (f"[horchestra] task #{task['id']} from the orchestrator: {task['text']}\n\n"
                "Use the tdd skill: write the acceptance check as a failing test first, then make it pass; "
                "commit the test, then the code. "
                f"{SIMPLE_CODE} When it is finished, run `horchestra-team done {task['id']} \"<one-line summary>\" "
                "--evidence \"<files, test command and result>\"`; if you cannot finish it, run "
                f"`horchestra-team blocked {task['id']} \"<why>\"`.")
    return (f"[horchestra] task #{task['id']} from the orchestrator: {task['text']}\n\n"
            f"{SIMPLE_CODE} When it is finished, run `horchestra-team done {task['id']} \"<one-line summary>\"`; "
            f"if you cannot finish it, run `horchestra-team blocked {task['id']} \"<why>\"`.")


def check_member_skills(space, member):
    """Refuse a member the orchestrator's skills; note names Horchestra cannot find anywhere."""
    wanted = list(dict.fromkeys(list(member.get("uses_skills") or []) + list(member.get("only_skills") or [])))
    theirs = [n for n in wanted if n in kit.ORCHESTRATOR_ONLY]
    if theirs:
        raise TeamError(f"{', '.join(theirs)}: the orchestrator's skill{'s' * (len(theirs) > 1)}, which work with "
                        "the human (interview, plan, glossary, retro), so a member does not get "
                        f"{'them' if len(theirs) > 1 else 'it'}; `horchestra-team kit` lists what members can have")
    folder = os.path.join(roles.roles_root(space.root), member.get("profile") or member["role"])
    known = set(kit.describe()) | set(roles.skills_in(folder)) | set(roles.discover_skills(space.root))
    unknown = [n for n in wanted if n not in known and ":" not in n]
    if unknown:
        print(f"note: {', '.join(unknown)} not found in the kit, the role's folder, the project or your own "
              "skills; a plugin or claude.ai skill works if the member's session has it, otherwise check the name")


def load_profile(space, member):
    try:
        return roles.load(space.root, space.team, member,
                          extra_skills=(kit.names(STATE_DIR, audience_of(member)) + kit.requested(member))
                          if kit_dirs(space.team, audience_of(member)) else ())
    except roles.RoleError as exc:
        raise TeamError(str(exc)) from exc


def orchestrator_protocol(space, team):
    """The orchestrator instructions: orchestrator.md without its frontmatter."""
    with open(os.path.join(PLUGIN_ROOT, "agents", "orchestrator.md")) as fh:
        text = fh.read()
    if text.startswith("---"):
        text = text.split("---", 2)[2]
    brief = team["orchestrator"].get("brief")
    text = text.strip() + f"\n\nThis space's team file: {space.team_file}\n"
    return text + (f"\nProject brief from the human:\n{brief}\n" if brief else "")


def commit_skill(team):
    """(name, path) of the commit skill everyone must use, or None.

    team.toml `commit_skill` names it ("" turns the rule off); by default it
    is `commit_custom` when the human has ~/.claude/commands/commit_custom.md.
    """
    name = team.get("commit_skill", DEFAULT_COMMIT_SKILL)
    if not name:
        return None
    for folder in ("commands", "skills"):
        for path in (os.path.join(roles.claude_config_dir(), folder, f"{name}.md"),
                     os.path.join(roles.claude_config_dir(), folder, name, "SKILL.md")):
            if os.path.isfile(path):
                return name, path
    return None


def commit_rule(team, kind="claude"):
    """The instruction every agent gets about how to commit."""
    found = commit_skill(team)
    how = "Commit your own work: the failing test first, then the code that makes it pass. "
    if not found:
        return how
    name, path = found
    if kind == "claude":
        return how + (f"Always commit through the `{name}` skill (`/{name}`, or the Skill tool), "
                      "never with a hand-written `git commit`. ")
    return how + f"Always commit exactly as {path} describes; read it before your first commit. "


def memory_installed():
    """Whether Claude Code has the claude-mem plugin installed."""
    path = os.path.join(roles.claude_config_dir(), "plugins", "installed_plugins.json")
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    plugins = data.get("plugins") if isinstance(data, dict) else None
    return isinstance(plugins, dict) and MEMORY_PLUGIN in plugins


def memory_plugins(on):
    """enabledPlugins for one session: claude-mem on or off, once installed."""
    return {MEMORY_PLUGIN: bool(on)} if memory_installed() else None


def kit_enabled(team):
    return team.get("kit", True) is not False


def is_verifier(member):
    """A member that checks others' work: `verifier = true`, or named so."""
    return bool(member.get("verifier")) or "verifier" in (member.get("profile") or member.get("role") or "").lower()


def audience_of(member):
    return "verifier" if is_verifier(member) else "member"


def kit_dirs(team, audience):
    """Skills-kit folder for a Claude agent's --add-dir ([] when it adds nothing)."""
    path = kit.active_folder(STATE_DIR, audience, roles.claude_config_dir(), kit_enabled(team))
    return [path] if path else []


def agent_commands(pane_id):
    """Command lines of the Claude processes running in a Herdr pane ([] when none is found).

    Herdr does not report a pane's process, but every process in a pane has
    HERDR_PANE_ID in its environment.
    """
    import subprocess

    found = []
    if os.path.isdir("/proc/self"):
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    env = fh.read().split(b"\0")
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    argv = [a.decode(errors="replace") for a in fh.read().split(b"\0") if a]
            except OSError:
                continue
            if f"HERDR_PANE_ID={pane_id}".encode() in env and argv:
                found.append(" ".join(argv))
    else:
        # BSD ps: -E appends the environment to the command, so match the pane
        # there, then read the plain arguments of those processes.
        try:
            listing = subprocess.run(["ps", "-Eww", "-o", "pid=,command=", "-U", str(os.getuid())],
                                     capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        pids = [line.split(None, 1)[0] for line in listing.splitlines()
                if f" HERDR_PANE_ID={pane_id} " in line + " " and line.strip()]
        for pid in pids:
            try:
                argv = subprocess.run(["ps", "-ww", "-o", "args=", "-p", pid],
                                      capture_output=True, text=True, timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                continue
            if argv:
                found.append(argv)
    return [c for c in found if any(os.path.basename(word) == "claude" for word in c.split()[:2])]


def orchestrator_kit_problem(space, pane):
    """Why the running orchestrator cannot use the kit's slash commands, or None.

    An orchestrator that Horchestra did not start (a plain `claude`) lacks the
    kit's --add-dir, so /grill-with-docs, /to-tickets and /retro are unknown
    commands in it. None also when its process cannot be found.
    """
    if (space.team["orchestrator"].get("kind") or "claude") != "claude":
        return None
    if not pane or pane.get("agent") != "claude":
        return None
    dirs = kit_dirs(space.team, ORCHESTRATOR)
    if not dirs:
        return None
    commands = agent_commands(pane["pane_id"])
    if not commands or any(dirs[0] in command for command in commands):
        return None
    return (f"the orchestrator in {pane['pane_id']} was started without Horchestra's launch args, so the "
            f"skills kit is not loaded (no --add-dir {dirs[0]}) and /grill-with-docs, /to-tickets and /retro "
            "are unknown commands in it; restart it with `horchestra-team respawn orchestrator` "
            "(its conversation continues)")


def require_orchestrator_kit(space, what):
    """Refuse `what` (which types a kit command) while the orchestrator lacks the kit."""
    problem = orchestrator_kit_problem(space, space.pane(ORCHESTRATOR))
    if problem:
        raise TeamError(f"not {what}: {problem}")


def refresh_kit(team, log=print):
    """Link the skills kit from Horchestra's copy for a new session (no download)."""
    if not kit_enabled(team) or os.environ.get("HORCHESTRA_KIT_AUTO") == "0":
        return
    line = kit.link(STATE_DIR)
    if "missing" in line or "no copy" in line:
        log(line)


def orchestrator_settings(space, team):
    """--settings args for the orchestrator: the gate question hook, plus claude-mem on or off."""
    settings = {"promptSuggestionEnabled": False,  # never send a guessed prompt as the human's
                "hooks": {"PostToolUse": [{"matcher": gate_question.TOOL, "hooks": [
                    {"type": "command", "command": GATE_COMMAND, "timeout": 60}]}]}}
    plugins = memory_plugins(team["orchestrator"].get("memory") == "on")
    if plugins:
        settings["enabledPlugins"] = plugins
    path = roles.write_settings_file(STATE_DIR, space.agent_name(ORCHESTRATOR), settings)
    return ["--settings", path]


def memory_note(space):
    """Asks the orchestrator to put the memory question to the human, until answered."""
    orch = space.team["orchestrator"]
    if orch.get("kind", "claude") != "claude" or orch.get("memory") in MEMORY_CHOICES:
        return ""
    return ("The human has not chosen yet whether you use claude-mem memory: ask them now "
            "(see \"Memory\" in your instructions) and record the answer with "
            "`horchestra-team memory on` or `horchestra-team memory off`. ")


def orchestrator_args(space, team):
    """Launch args for the orchestrator (before any resume args)."""
    orch = team["orchestrator"]
    kind = orch.get("kind", "claude")
    args = [str(a) for a in orch.get("args", [])]
    protocol = orchestrator_protocol(space, team)
    if kind == "agy":
        # A custom agent carries the protocol; `agy --conversation` keeps it.
        try:
            return roles.agy_orchestrator_args(
                space.root, STATE_DIR, space.agent_name(ORCHESTRATOR), protocol,
                kit.skill_paths(STATE_DIR, "orchestrator", kit_enabled(team)),
                allow=agy_allow(team, orch)) + args
        except roles.RoleError as exc:
            raise TeamError(str(exc)) from exc
    if kind == "claude":
        chosen = any(a.split("=", 1)[0] == "--model" for a in args)
        model = [] if chosen else ["--model", ORCHESTRATOR_MODEL]
        # --add-dir is variadic, so the user's args (flags) follow it.
        dirs = kit_dirs(team, "orchestrator") + factory_dirs()
        args = orchestrator_settings(space, team) + model + (["--add-dir", *dirs] if dirs else []) + args
    if kind == "claude" and os.path.isfile(agent_file()):
        # The installed session agent carries the protocol, and
        # `claude --resume` keeps it.
        args = ["--name", ORCHESTRATOR, "--agent", ORCHESTRATOR_AGENT, *args]
    elif kind == "claude":
        # Multi-line text cannot be passed safely as a shell argument; hand
        # Claude a file instead so the protocol lives in its system prompt.
        os.makedirs(STATE_DIR, exist_ok=True)
        prompt_file = os.path.join(STATE_DIR, f"{space.agent_name(ORCHESTRATOR)}.md")
        with open(prompt_file, "w") as fh:
            fh.write(protocol)
        args = ["--name", ORCHESTRATOR, "--append-system-prompt-file", prompt_file, *args]
    return args


def start_orchestrator(space, team, near_pane):
    """Start the orchestrator in the caller's shell pane, or split beside it.

    One that only quit comes back with its recorded conversation.
    """
    if resume_from_record(space, ORCHESTRATOR):
        return space.pane(ORCHESTRATOR)
    kind = team["orchestrator"].get("kind", "claude")
    protocol = orchestrator_protocol(space, team)
    args = orchestrator_args(space, team)
    target = near_pane.get("pane_id") if near_pane else None
    if not target or near_pane.get("agent") or near_pane.get("workspace_id") != space.workspace_id:
        base = target if target and near_pane.get("workspace_id") == space.workspace_id else space.panes[0]["pane_id"]
        target = hc.call("pane", "split", base, "--direction", "right",
                         "--cwd", space.root, "--focus")["pane"]["pane_id"]
    hc.call("pane", "rename", target, LABEL_PREFIX + ORCHESTRATOR)
    start_agent(space.agent_name(ORCHESTRATOR), kind, target, args)
    if kind not in PROFILE_KINDS:
        prompt(target, protocol)
    pane = wait_for_session(space, target)
    record_started(space, ORCHESTRATOR, pane)
    return pane


def remember_name(space, role, name):
    """Record the agent name a role runs under, so restarts reuse it."""
    entry = space.entry(role)
    if entry is not None and entry.get("agent_name") != name:
        entry["agent_name"] = name
        save(space.team_file, space.team)


def record_started(space, role, pane):
    """Record the session of an agent we just started in `pane`.

    Starting a fresh agent means the recorded session no longer runs here,
    and only a session we started (or one the human adopted) is proof of
    identity, so this is the one place a recorded session is replaced.
    """
    entry = space.entry(role)
    if entry is None:
        return
    session = session_of(pane) if pane else None
    if session:
        entry["session"] = session
    else:
        entry.pop("session", None)  # stale; the label + role token covers the gap
    if pane and pane.get("agent"):
        entry["agent_name"] = space.agent_name(role)
    save(space.team_file, space.team)


def git_guard_on(team):
    return team.get("git_guard", True) is not False


def integration_branch(space):
    """The branch member worktrees start from and merge into."""
    return space.team.get("integration_branch") or worktree.current_branch(space.root)


def member_cwd(space, member):
    """A member's working folder; creates its git worktree when it has one."""
    if member.get("worktree"):
        base = integration_branch(space)
        if not base:
            raise TeamError("set an integration branch first: `horchestra-team integration <branch>`")
        try:
            return worktree.ensure(space.root, member["role"], base)
        except worktree.WorktreeError as exc:
            raise TeamError(f"{member['role']}: {exc}") from exc
    return os.path.join(space.root, member.get("cwd", "")) if member.get("cwd") else space.root


def spawn_member(space, team, member, task=None):
    """Start `member` in its pane: with its recorded conversation when it has one, else a new one."""
    role = member["role"]
    if resume_from_record(space, role):
        pane = space.pane(role)
        if task:  # its standing brief is in the conversation already
            deliver(pane["pane_id"], member_brief(member, task))
        return pane
    refresh_kit(team)
    cwd = member_cwd(space, member)
    kind = member.get("kind") or team.get("default_kind", "claude")
    profile = load_profile(space, member)
    args = member_args(space, member, profile)  # may refuse: before there is a pane
    pane = space.pane(role)
    if pane is None:
        pane_id = new_member_pane(space, cwd, role)
        hc.call("pane", "rename", pane_id, LABEL_PREFIX + role)
    else:
        pane_id = pane["pane_id"]
    if kind in PROFILE_KINDS:
        brief = member_brief(member, task)
        # Its team context and profile live in launch flags; restore re-applies them.
        member["profile_applied"] = True
    else:
        # Other agents get the same instructions in their first message.
        brief = roles.agent_body(profile, team_context(space, role)) + "\n" + member_brief(member, task)
    # start_agent waits until the screen settles: text sent while the agent
    # still draws or shows a startup question is lost, or typed and never submitted.
    start_agent(space.agent_name(role), kind, pane_id, args)
    delivered = deliver(pane_id, brief)
    if delivered == "queued":
        print(f"note: {role}'s first task goes in by itself once the draft or dialog in pane {pane_id} is gone")
    elif not delivered:
        print(f"note: {role} may not have its first task; look at pane {pane_id}. If the task is typed there "
              "unsent, press Enter (the human can); if it is missing, send it with `horchestra-team message`")
    pane = wait_for_session(space, pane_id)
    record_started(space, role, pane)
    return pane


def mcp_path(key):
    return os.path.join(STATE_DIR, "settings", f"{key}-mcp.json")


def limited(member):
    """The limits and tools team.toml gives this member that only its launch args carry."""
    return [key for key in ("writes", "mcps") if member.get(key)]


def holds_limits(space, member, pane):
    """Whether the agent in `pane` was started with this member's write limits and MCPs.

    Read off the running process and the files it was started with: Herdr
    resumes an agent without its launch args, and team.toml may have changed.
    """
    if (member.get("kind") or space.team.get("default_kind", "claude")) != "claude":
        return False
    key = space.agent_name(member["role"])
    settings = roles.settings_path(STATE_DIR, key)
    mcp_file = mcp_path(key)
    commands = agent_commands(pane["pane_id"])

    def started_with(path):
        return any(path in command for command in commands)

    try:
        if member.get("writes"):
            with open(settings) as fh:
                text = fh.read()
            paths = json.dumps(" ".join(shlex.quote(p) for p in member["writes"]))[1:-1]
            if not (started_with(settings) and WRITES_GUARD in text and paths in text):
                return False
        if member.get("mcps"):
            with open(mcp_file) as fh:
                servers = json.load(fh).get("mcpServers")
            if not started_with(mcp_file) or servers != roles.read_mcps(space.root, member["mcps"]):
                return False
    except (OSError, ValueError, roles.RoleError):
        return False
    return True


def without_limits(space):
    """Roles of members that run without the limits team.toml gives them."""
    found = []
    for member in space.team["member"]:
        pane = space.pane(member["role"])
        if limited(member) and pane and pane.get("agent") and not holds_limits(space, member, pane):
            found.append(member["role"])
    return found


def stop_member(space, role, log=print):
    """Quit a member that runs without its limits; "" when it stopped, else a warning to show.

    Only its own verified pane: never one that merely carries its label.
    """
    try:
        space.refresh()
        pane, problem = space.verified_pane(role)
        if pane is None:
            raise TeamError(problem)
        if pane.get("agent"):
            quit_agent(pane["pane_id"])
        return ""
    except (TeamError, hc.HerdrError) as exc:
        log(f"could not stop {role}, which runs without its limits: {exc}")
        return " (STILL RUNNING without its limits: the human should close its pane)"


def refuse_unenforced(member, kind=None):
    """A member never starts without the limits and tools team.toml gives it."""
    kind = kind or member["kind"]
    lost = limited(member)
    if lost and kind != "claude":
        raise TeamError(f"{member['role']}: {' and '.join(lost)} only work for Claude members, and it is a {kind} "
                        "member; drop them or use --kind claude")


def note_dead_rules(allow):
    """Say which `agy_allow` entries Antigravity can match against no command."""
    for prefix in roles.agy_dead_rules(allow):
        print(f"note: the agy_allow entry `{prefix}` matches no command: Antigravity matches whole words, "
              f"so name the script itself, such as `bash tools/check.sh`")


def check_command_notes(space, n):
    """Notes on subtask `n`'s check command: the commands in it an Antigravity member would ask the human about.

    Its owner runs it at `done` and a verifier runs it in the proof.
    """
    subtask = next((s for s in active_cycle(space)["subtasks"] if s["n"] == n), None)
    command = (subtask or {}).get("check_cmd")
    notes = []
    for member in space.team.get("member", []) if command else []:
        kind = member.get("kind") or space.team.get("default_kind", "claude")
        if kind != "agy" or not (is_verifier(member) or member["role"] == subtask["owner"]):
            continue
        allowed = roles.agy_prefixes(agy_allow(space.team, member), bool(member.get("worktree")))
        asked = roles.agy_unallowed(command, allowed)
        if asked:
            notes.append(f"note: {member['role']} (Antigravity) may stop on a permission prompt for the check "
                         f"command of subtask {n}: `{asked[0]}` is not on its allow list. Start every command in "
                         f"it with an allowed prefix (a script such as `bash tools/check.sh {n}`, listed in "
                         f"`agy_allow`), or the human answers each run")
    return notes


def member_args(space, member, profile):
    """Launch args for a member (before any resume args)."""
    args = [str(a) for a in member.get("args", [])]
    kind = member.get("kind") or space.team.get("default_kind", "claude")
    refuse_unenforced(member, kind)
    # A worktree member's agent looks for its agent file in its own checkout.
    agent_root = worktree.path_for(space.root, member["role"]) if member.get("worktree") else None
    if kind == "agy":
        note_dead_rules(agy_allow(space.team, member))
        try:
            return roles.agy_args(space.root, STATE_DIR, space.agent_name(member["role"]), profile,
                                  team_context(space, member["role"]),
                                  kit.skill_paths(STATE_DIR, audience_of(member), kit_enabled(space.team))
                                  + kit.extra_paths(STATE_DIR, member, kit_enabled(space.team)),
                                  agent_root=agent_root, allow=agy_allow(space.team, member)) + args
        except roles.RoleError as exc:
            raise TeamError(str(exc)) from exc
    if kind != "claude":
        return args
    # Profile -> session agent (+ role skills dir, deny settings). --add-dir is
    # variadic, so the user's args (flags) follow it.
    context = team_context(space, member["role"])
    key = space.agent_name(member["role"])
    writes = None
    if member.get("writes"):
        writes = " ".join(shlex.quote(a) for a in
                          ["python3", WRITES_GUARD, member_dir(space, member["role"]), *member["writes"]])
    mcp = None
    if member.get("mcps"):
        try:
            mcp = roles.mcp_config(space.root, member["mcps"],
                                   mcp_path(key))
        except roles.RoleError as exc:
            raise TeamError(f"{member['role']}: {exc}") from exc
    extra = kit.extra_folder(STATE_DIR, key, member, roles.claude_config_dir(), kit_enabled(space.team))
    try:
        launch = roles.claude_args(space.root, STATE_DIR, key, profile, context,
                                   plugins=memory_plugins(False),
                                   extra_dirs=kit_dirs(space.team, audience_of(member)) + ([extra] if extra else []),
                                   guard=GUARD_COMMAND if git_guard_on(space.team) else None,
                                   agent_root=agent_root, writes=writes, mcp_config=mcp)
    except roles.RoleError as exc:
        # e.g. the user's own .claude/agents/horchestra-<role>.md is in the way.
        raise TeamError(str(exc)) from exc
    # --name keeps the Claude conversation named after the role (and its tab).
    return ["--name", member["role"]] + launch + args


# ---- respawn ------------------------------------------------------------


def quit_agent(pane_id, seconds=20.0):
    """Exit the agent in a pane (Ctrl+C twice) and wait for its shell."""
    hc.call("pane", "send-keys", pane_id, "ctrl+c", "ctrl+c")
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(1.0)
        pane = hc.get_pane(pane_id)
        if not pane.get("agent"):
            time.sleep(0.5)  # let the shell print its prompt
            return
    raise TeamError(f"the agent in {pane_id} did not exit; quit it by hand and re-run respawn")


def respawn(space, role, force=False, log=print):
    """Restart a Claude or Antigravity agent in place, keeping its conversation.

    Claude takes its current profile; Antigravity only its permission rules.

    `claude --resume <session> --system-prompt-snapshot off` rebuilds the system
    prompt from the new --agent / --settings / --add-dir instead of reusing the
    one recorded when the conversation started.
    """
    is_orch = role == ORCHESTRATOR
    entry = space.entry(role)
    if entry is None:
        raise TeamError(f"{role} is not on the team")
    pane, problem = space.verified_pane(role)
    if pane is None:
        raise TeamError(f"not respawning {role}: {problem}")
    if not pane.get("agent"):
        raise TeamError(f"{role} has no running agent to respawn; use `sync` to start it")
    kind = entry.get("kind") or space.team.get("default_kind", "claude")
    if kind not in ("claude", "agy") or pane.get("agent") != kind:
        raise TeamError(f"{role} is not a Claude or Antigravity agent; respawn supports only those")
    session = session_of(pane) or entry.get("session")
    if not session:
        raise TeamError(f"{role} has no recorded session id to resume")
    if pane.get("agent_status") == "working" and not force:
        raise TeamError(f"{role} is working; wait until it is idle or pass --force")
    refresh_kit(space.team)
    if is_orch:
        launch = orchestrator_args(space, space.team)
    else:
        profile = load_profile(space, entry)
        launch = member_args(space, entry, profile)
    if kind == "agy":
        args = ["--conversation", session, *launch]
    else:
        args = ["--resume", session, "--system-prompt-snapshot", "off", *launch]
    # Decide the name while the agent still runs: once it has quit, nothing
    # holds the plain name any more and a pre-hash team would be renamed.
    name = space.agent_name(role)
    log(f"respawning {role} in {pane['pane_id']}…")
    quit_agent(pane["pane_id"])
    try:
        start_agent(name, kind, pane["pane_id"], args)
    except TeamError as exc:
        if not name_stuck_on(name, pane["pane_id"]):
            after = (after_failed_start(space, role, name, pane, session) if kind == "claude" else
                     f"{role} is stopped and its conversation is kept; `horchestra-team sync` resumes it")
            raise TeamError(f"{exc}. {after}") from exc
        # Herdr kept the name on this pane after its agent exited. Never
        # leave the role without its agent: start it in a fresh pane and
        # close the dead one, which releases the name.
        log(f"{name} is still bound to the empty pane {pane['pane_id']}; moving {role} to a fresh pane")
        pane = move_to_fresh_pane(space, role, pane)
        start_agent(name, kind, pane["pane_id"], args)
    remember_name(space, role, name)
    if kind == "agy":
        # Seen with agy 1.5.25: a resumed conversation takes the new --settings, and keeps its agent.
        log(f"{role} has its current permission rules and sandbox paths; its profile stays the one its "
            f"conversation started with (fire and re-hire to change that)")
    elif not is_orch:
        entry.pop("adopted", None)
        entry["profile_applied"] = True
    save(space.team_file, space.team)
    wait_for_session(space, pane["pane_id"])


def after_failed_start(space, role, name, pane, session):
    """What became of `role` after its restart with the current profile failed, as a sentence.

    The agent has quit by now. Bring the conversation back as it was, so the
    role is not left stopped; a member with limits stays stopped instead,
    because a plain resume would run it without them.
    """
    import toggle  # noqa: PLC0415 - only this failure path needs it

    kept = f"{role} is stopped and its conversation is kept; `horchestra-team sync` resumes it"
    if (role != ORCHESTRATOR and limited(space.entry(role))) or not toggle.is_plain_shell(pane["pane_id"]):
        return kept
    try:
        start_agent(name, "claude", pane["pane_id"], ["--resume", session])
    except (TeamError, hc.HerdrError):
        return kept
    return (f"{role} runs without its current profile, in the same conversation; fix the cause, then "
            f"`horchestra-team respawn {role}`")


def name_stuck_on(name, pane_id):
    """Whether Herdr still binds `name` to `pane_id` although no agent runs there."""
    agent = (hc.call_quiet("agent", "get", name) or {}).get("agent") or {}
    if agent.get("pane_id") != pane_id:
        return False
    pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {}
    return not pane.get("agent")


def move_to_fresh_pane(space, role, pane):
    """Replace `pane` (an empty shell we just emptied) with a new one in its tab."""
    cwd = pane.get("foreground_cwd") or pane.get("cwd") or space.root
    fresh = hc.call("pane", "split", pane["pane_id"], "--direction", "right", "--cwd", cwd, "--no-focus")
    fresh_id = (fresh.get("pane") or {}).get("pane_id")
    if not fresh_id:
        raise TeamError(f"could not open a fresh pane for {role}")
    hc.call("pane", "close", pane["pane_id"])
    hc.call_quiet("pane", "rename", fresh_id, LABEL_PREFIX + role)
    space.refresh()
    return space.pane(role) or hc.get_pane(fresh_id)


def wait_for_session(space, pane_id, seconds=10.0):
    """Give the integration a moment to report the new agent's session id."""
    deadline = time.monotonic() + seconds
    while True:
        space.refresh()
        pane = next((p for p in space.panes if p.get("pane_id") == pane_id), None)
        if pane is None or session_of(pane) or time.monotonic() >= deadline:
            return pane
        time.sleep(0.5)


# ---- reconcile ----------------------------------------------------------


def ordered_members(members):
    """Parents before children so reports_to edges resolve."""
    roles = {m["role"] for m in members}
    done, out = set(), []

    def visit(m, stack=()):
        if m["role"] in done or m["role"] in stack:
            return
        boss = m.get("reports_to")
        if boss in roles:
            visit(next(x for x in members if x["role"] == boss), stack + (m["role"],))
        done.add(m["role"])
        out.append(m)

    for m in members:
        visit(m)
    return out


def adopt(space, role, pane, log=print):
    """Make `pane` recognisable as `role`: session, label, and agent name."""
    entry = space.entry(role)
    session = session_of(pane)
    if entry is not None and session and entry.get("session") != session and (
            not entry.get("session") or space.same_terminal(role, pane)
            or cleared_from(session, entry["session"])):
        # Fill a missing session, or follow a new one in the role's own
        # terminal or cleared from the recorded one. A label match alone
        # never replaces a recorded session.
        entry["session"] = session
        space.dirty = True
    if pane.get("label") != LABEL_PREFIX + role:
        hc.call_quiet("pane", "rename", pane["pane_id"], LABEL_PREFIX + role)
    if not pane.get("agent"):
        return
    name = space.agent_name(role)
    named = (hc.call_quiet("agent", "get", name) or {}).get("agent") or {}
    if named.get("pane_id") == pane["pane_id"]:
        _note_name(space, entry, name)
        return
    if hc.call_quiet("agent", "rename", pane["pane_id"], name) is None:
        log(f"note: could not name {role} agent {name}")
    else:
        _note_name(space, entry, name)


def _note_name(space, entry, name):
    """Record the role's agent name in team.toml (saved by the caller via space.dirty)."""
    if entry is not None and entry.get("agent_name") != name:
        entry["agent_name"] = name
        space.dirty = True


def sync(space, near_pane=None, start_orch=False, spawn=True, only=None, log=print, briefs=None):
    team = space.team
    space.dirty = False
    orch = space.pane(ORCHESTRATOR)
    if start_orch and (orch is None or not orch.get("agent")):
        log("starting orchestrator…")
        # Reuse a known orchestrator pane whose agent has exited.
        orch = start_orchestrator(space, team, orch or near_pane)
    refs = {}
    if orch and space.label_only(ORCHESTRATOR, orch):
        log(f"note: pane {orch['pane_id']} is labelled {LABEL_PREFIX}{ORCHESTRATOR} but does not run "
            "the recorded orchestrator session; leaving it alone (run `horchestra-team init` "
            "from it if it is this team's orchestrator)")
        orch = None
    if orch:
        adopt(space, ORCHESTRATOR, orch, log=log)
        hc.set_tokens(orch["pane_id"], {hc.TOKEN_ROLE: ORCHESTRATOR,
                                        hc.TOKEN_TASK: "coordinates the team"}, clear=[hc.TOKEN_PARENT])
        refs[ORCHESTRATOR] = orch.get("terminal_id") or orch["pane_id"]

    for member in ordered_members(team["member"]):
        role = member["role"]
        pane = space.pane(role)
        if spawn and (only is None or role in only) and (pane is None or not pane.get("agent")):
            log(f"starting {role}…")
            pane = spawn_member(space, team, member, (briefs or {}).get(role))
        if not pane:
            continue
        if space.label_only(role, pane):
            log(f"note: pane {pane['pane_id']} is labelled {LABEL_PREFIX}{role} but does not run "
                f"{role}'s recorded session; leaving it alone (if it is {role}, "
                f"`fire {role}` then `adopt {pane['pane_id']} --role {role}`)")
            continue
        adopt(space, role, pane, log=log)
        refs[role] = pane.get("terminal_id") or pane["pane_id"]
        parent = refs.get(member.get("reports_to")) or refs.get(ORCHESTRATOR)
        tokens = {hc.TOKEN_ROLE: role, hc.TOKEN_PROFILE: profile_line(space, member)}
        if member.get("task"):
            tokens[hc.TOKEN_TASK] = " ".join(str(member["task"]).split())[:80]
        if parent:
            tokens[hc.TOKEN_PARENT] = parent
        hc.set_tokens(pane["pane_id"], tokens)

    for role in without_limits(space):
        log(f"WARNING: {role} runs without the write limits or MCPs in {TEAM_FILE}: "
            f"`horchestra-team respawn {role} --force` starts it with them")
    if space.dirty:
        save(space.team_file, team)
    name_tabs(space, log=log)
    remember_terminals(space.team_file, {
        role: pane.get("terminal_id")
        for role in [ORCHESTRATOR] + [m["role"] for m in team["member"]]
        for pane in [space.pane(role)]
        if pane and pane.get("agent") and pane.get("terminal_id") and not space.label_only(role, pane)
    })

    known = {p["pane_id"] for p in (space.pane(r) for r in [ORCHESTRATOR] + [m["role"] for m in team["member"]]) if p}
    for label, pane in space.by_label.items():
        if label.startswith(LABEL_PREFIX) and pane["pane_id"] not in known:
            log(f"note: pane {pane['pane_id']} ({label}) is not in team.toml "
                "(close it by hand or add the role back)")


def profile_line(space, member):
    try:
        line = roles.load(space.root, space.team, member).summary()
    except roles.RoleError as exc:
        line = f"profile error: {exc}"
    if member.get("adopted") and line != "no profile":
        kind = member.get("kind") or space.team.get("default_kind", "claude")
        line += " · not applied: " + ("re-hire" if kind == "agy" else "respawn")
    return line[:80]


def needs_reapply(space, member, st):
    """A profile-launched Claude member that was restarted (not handed off)."""
    kind = member.get("kind") or space.team.get("default_kind", "claude")
    pane = space.pane(member["role"]) or {}
    before = st.get("terminals", {}).get(member["role"])
    if kind != "claude" or not member.get("profile_applied"):
        return False
    return bool(before) and before != pane.get("terminal_id")


RESUMED_GRACE_SECONDS = 45  # once some agents resumed, wait this long for the rest
UNRESUMED_GRACE_SECONDS = 180  # when nothing resumed yet (client may attach late)
RESTORE_MAX_FAILURES = 3  # give up on one team after this many failed ticks
# Herdr is still resuming agents (and may renumber panes) right after startup;
# restarting an agent then can leave its name bound to an empty pane. Wait
# until the team's panes and agent states have stopped changing.
SETTLE_SECONDS = 12


def is_live(pane):
    return bool(pane and pane.get("agent") and pane.get("agent_status") not in (None, "unknown"))


def restore(log=print):
    """Startup hook: wait for Herdr to resume team agents, then repair them.

    Members are never started here: one whose session did not resume is left
    as a labelled shell and reported to the orchestrator, which can re-hire
    it. An orchestrator that could not resume is started fresh in its pane.
    Each team is repaired on its own, so one broken team.toml or a pane that
    vanishes mid-way never stops the others.
    """
    pending, state = {}, {}
    try:
        follow_moved_teams(log=log)
    except OSError as exc:
        log(f"could not update the team registry: {exc}")
    gone = [path for path in registered() if not os.path.isfile(path)]
    if gone:
        # Deleted or moved projects: stop looking for them on every start.
        try:
            unregister(gone)
            log(f"forgot team files that no longer exist: {', '.join(gone)}")
        except OSError as exc:
            log(f"could not update the team registry: {exc}")
    for path in registered():
        if os.path.isfile(path):
            try:
                pending[path] = load(path)
                state[path] = {"first_seen": None, "orch_resumed": None, "failures": 0,
                               "terminals": known_terminals(path)}
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the hook
                pending.pop(path, None)
                log(f"skip {path}: {exc}")
    rivals = shared_sessions(pending)
    claims = {}  # session id or pane id -> the team file that owns it this run
    started = time.monotonic()
    while pending and time.monotonic() < started + RESTORE_SECONDS:
        try:
            panes = hc.call("pane", "list").get("panes") or []
        except hc.HerdrError:
            time.sleep(5)
            continue
        by_session = {session_of(p): p for p in panes if isinstance(p, dict) and session_of(p)}
        now = time.monotonic()
        for path, team in list(pending.items()):
            st = state[path]
            try:
                done = restore_team(path, team, st, by_session, claims, started, now, log, rivals, panes)
            except Exception as exc:  # noqa: BLE001 - isolate teams in the startup hook
                st["failures"] += 1
                if st.get("finishing") or st["failures"] >= RESTORE_MAX_FAILURES:
                    # finish_restore restarts agents: never run it twice.
                    log(f"{path}: giving up: {type(exc).__name__}: {exc}")
                    done = True
                else:
                    log(f"{path}: will retry: {type(exc).__name__}: {exc}")
                    done = False
            if done:
                del pending[path]
        time.sleep(3)


def shared_sessions(teams):
    """Session ids recorded by more than one team file -> those files.

    A copied project carries its original's session ids in a second
    team.toml; both must not act on the same agents.
    """
    owners = {}
    for path, team in teams.items():
        for entry in [team["orchestrator"]] + team["member"]:
            session = entry.get("session")
            if isinstance(session, str) and session:
                owners.setdefault(session, set()).add(path)
    return {s: sorted(paths) for s, paths in owners.items() if len(paths) > 1}


def pane_owner(pane, paths):
    """The team file whose folder holds `pane`'s working directory, else None.

    The innermost team root wins (a copy nested inside the original), and
    None means it cannot be decided (no cwd, outside every root, or a tie).
    """
    cwd = pane.get("foreground_cwd") or pane.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    cwd = os.path.realpath(cwd)
    inside = []
    for path in paths:
        root = os.path.realpath(os.path.dirname(os.path.abspath(path)))
        if os.path.commonpath([cwd, root]) == root:
            inside.append((len(root), path))
    inside.sort(reverse=True)
    if not inside or (len(inside) > 1 and inside[0][0] == inside[1][0]):
        return None
    return inside[0][1]


def claim(claims, path, keys):
    """Claim session/pane ids for one team file; return those owned by another.

    A copied project carries the same session ids in two team.toml files;
    only the first file to see them may act on those agents.
    """
    taken = sorted({k for k in keys if claims.get(k, path) != path})
    if not taken:
        for key in keys:
            claims[key] = path
    return taken


def restore_team(path, team, st, by_session, claims, started, now, log=print, rivals=None, panes=None):
    """One restore tick for one team; True when it is finished (or skipped)."""
    entries = [team["orchestrator"]] + team["member"]
    sessions = [e["session"] for e in entries if isinstance(e.get("session"), str) and e.get("session")]
    found = [by_session[s] for s in sessions if s in by_session]
    for s in sessions:
        shared = (rivals or {}).get(s)
        if not shared or s not in by_session:
            continue
        # Decide by where the agent runs, not by which file came first.
        owner = pane_owner(by_session[s], shared)
        if owner != path:
            why = (f"its agents run in {os.path.dirname(owner)}" if owner else
                   f"it shares sessions with {', '.join(p for p in shared if p != path)} "
                   "and their folder cannot tell which team owns them")
            log(f"{path}: skipped: {why} (a copied project? give one copy a fresh team.toml)")
            return True
    if not found and st["first_seen"] is None:
        # Herdr resumed nothing of this team. Its labelled panes may still be
        # here (then the agents are resumed from team.toml); else it is old.
        labelled = [p for p in (panes or []) if isinstance(p, dict)
                    and str(p.get("label", "")).startswith(LABEL_PREFIX) and pane_owner(p, [path]) == path]
        if not labelled:
            return now - started > IDLE_TEAM_SECONDS
        found = labelled
    if found:
        workspaces = [p.get("workspace_id") for p in found]
        st["workspace"] = max(set(workspaces), key=workspaces.count)
    st["first_seen"] = st["first_seen"] or now
    space = Space(st["workspace"], path, team)
    roles = [ORCHESTRATOR] + [m["role"] for m in team["member"]]
    keys = [s for s in sessions if s in by_session]
    keys += ["pane:" + p["pane_id"] for p in (space.pane(r) for r in roles) if p and p.get("pane_id")]
    taken = claim(claims, path, keys)
    if taken:
        owners = sorted({claims[k] for k in taken})
        log(f"{path}: skipped: its agents already belong to {', '.join(owners)} "
            "(a copied project? give one copy a fresh team.toml)")
        return True
    live = {r for r in roles if is_live(space.pane(r))}

    orch = space.pane(ORCHESTRATOR)
    # Decide from terminals recorded before startup: a live handoff
    # keeps the orchestrator's terminal, a restart replaces it.
    if orch and orch.get("agent") and st["orch_resumed"] is None:
        before = st["terminals"].get(ORCHESTRATOR)
        st["orch_resumed"] = bool(before) and before != orch.get("terminal_id")
    if live:
        sync(space, spawn=False, log=lambda _msg: None)

    shape = tuple(sorted(
        (r, p.get("pane_id"), p.get("terminal_id"), p.get("agent"), p.get("agent_status"))
        for r, p in ((r, space.pane(r)) for r in roles) if p))
    if shape != st.get("shape"):
        st["shape"], st["settled_from"] = shape, now
    settled = now - st["settled_from"] >= SETTLE_SECONDS and not any(
        (space.pane(r) or {}).get("agent_status") == "unknown" for r in live)
    grace = RESUMED_GRACE_SECONDS if live else UNRESUMED_GRACE_SECONDS
    if (len(live) == len(roles) and settled) or now - st["first_seen"] > grace:
        st["finishing"] = True
        finish_restore(space, live, st, log=lambda msg, p=path: log(f"{p}: {msg}"))
        return True
    return False


def squeezed(text):
    return "".join(text.split())


def left_unsent(pane_id, text):
    """Whether a stalled `text` still sits on the pane's screen, or anything fills its input box."""
    ending = squeezed(text)[-30:]
    return (bool(ending) and ending in squeezed(hc.read_text(pane_id, lines=20))
            ) or bool(outbox.draft_in(outbox.read_box(pane_id)))


def submit_unsent(pane_id, text):
    """Press Enter on `text` typed but not submitted; True when a turn began.

    Only when the box visibly ends in our own text and no dialog is open:
    Enter must never submit the human's draft or answer a dialog.
    """
    screen = outbox.read_box(pane_id)
    ending = squeezed(text)[-30:]
    if not ending or outbox.dialog_in(screen) or not squeezed(outbox.draft_in(screen)).endswith(ending):
        return False
    hc.call("pane", "send-keys", pane_id, "enter")
    for _ in range(10):
        time.sleep(1)
        if (hc.call_quiet("pane", "get", pane_id) or {}).get("pane", {}).get("agent_status") == "working":
            return True
    return False


def wait_until_drawn(pane_id, seconds=30.0):
    """Wait for a just-started agent's screen to stop changing."""
    deadline = time.monotonic() + seconds
    before = None
    while time.monotonic() < deadline:
        if accept_own_folder(pane_id):
            before = None
            continue
        screen = hc.read_text(pane_id, lines=40)
        if screen and screen == before:
            return
        before = screen
        time.sleep(2)


def deliver(target, text, log=print, attempts=4):
    """Send a prompt to a just-(re)started agent and confirm a turn began.

    A resumed TUI can report idle before its input box is ready and drop the
    text, so wait for a turn to start and retry when Herdr reports a stall.
    Returns "sent", "queued" (a draft or dialog is in the way; it goes in once
    that is gone) or "" when it did not arrive.
    """
    time.sleep(5)
    for _ in range(attempts):
        if outbox.pending(target) or outbox.input_taken(target):
            outbox.enqueue(target, text)
            outbox.start_courier(target)
            log(f"{target} holds a draft or shows a dialog; the message goes in once that is gone")
            return "queued"
        try:
            hc.call("agent", "prompt", target, text, "--wait", "--timeout", "20000", timeout=90)
            return "sent"
        except hc.HerdrError as exc:
            if exc.code == "timeout":
                return "sent"  # the turn started and is still running
            if exc.code != "agent_prompt_stalled":
                log(f"could not message {target}: {exc}")
                return ""
            if left_unsent(target, text):
                # Sending again would add to what is already typed there.
                if submit_unsent(target, text):
                    return "sent"
                break
            time.sleep(10)
    log(f"could not message {target}: it never started a turn")
    return ""


def respawn_settled(space, role, log=print, wait=5.0, force=False):
    """respawn(), retried once on a fresh pane list if a pane id went stale."""
    try:
        respawn(space, role, force=force, log=log)
    except hc.HerdrError as exc:
        if exc.code != "pane_not_found":
            raise
        log(f"{role}: pane list changed under us ({exc}); retrying")
        time.sleep(wait)
        space.refresh()
        respawn(space, role, force=force, log=log)


def resumable(space, role, running):
    """(kind, session, pane) when `role` can be resumed from team.toml, else None.

    Only a recorded conversation that exists on disk and runs nowhere else,
    in the role's own labelled pane, which holds nothing but an idle shell.
    """
    import toggle  # noqa: PLC0415 - only the restore path needs it

    entry = space.entry(role) or {}
    kind = entry.get("kind") or space.team.get("default_kind", "claude")
    session = entry.get("session")
    pane = space.pane(role)
    if kind not in RESUMABLE_KINDS or not session or session in running:
        return None
    if not pane or pane.get("agent") or pane.get("label") != LABEL_PREFIX + role:
        return None
    if not session_on_disk(kind, session) or not toggle.is_plain_shell(pane["pane_id"]):
        return None
    return kind, session, pane


def resume_from_record(space, role, log=print):
    """Resume `role`'s recorded conversation in its pane; True when it started."""
    panes = hc.call("pane", "list").get("panes") or []
    running = {session_of(p) for p in panes if isinstance(p, dict) and p.get("agent")}
    found = resumable(space, role, running)
    if not found:
        return False
    kind, session, pane = found
    log(f"resuming {role}'s conversation {session} from team.toml…")
    start_agent(space.agent_name(role), kind, pane["pane_id"], resume_launch(space, role, kind, session))
    space.refresh()
    remember_name(space, role, space.agent_name(role))
    entry = space.entry(role)
    if role != ORCHESTRATOR and kind in PROFILE_KINDS:
        entry["profile_applied"] = True
        save(space.team_file, space.team)
    return True


def finish_restore(space, live, st, log=print):
    team = space.team
    # Herdr resumes only agents whose session its integration reported; bring
    # back the rest from the conversations recorded in team.toml.
    from_record = []
    for role in [ORCHESTRATOR] + [m["role"] for m in team["member"]]:
        if role in live:
            continue
        try:
            if resume_from_record(space, role, log=log):
                from_record.append(role)
        except (TeamError, hc.HerdrError) as exc:
            log(f"could not resume {role} from team.toml: {exc}")
    live = set(live) | set(from_record)
    if ORCHESTRATOR in from_record:
        st["orch_resumed"] = False  # started with its current instructions just now
    missing = [m["role"] for m in team["member"] if m["role"] not in live]
    note = (
        f"Members that did not resume (their panes are idle shells; fire and "
        f"re-hire them if still needed): {', '.join(missing)}. "
        if missing else ""
    )
    # Herdr resumes with a plain `claude --resume`, which reuses the system
    # prompt recorded when each conversation began: re-apply role profiles.
    reapplied, failed, stopped = [], [], []
    if from_record:
        note += f"Resumed from team.toml (Herdr had not): {', '.join(from_record)}. "
    for member in team["member"]:
        if member["role"] in live and member["role"] not in from_record and needs_reapply(space, member, st):
            try:
                respawn_settled(space, member["role"], log=log)
                reapplied.append(member["role"])
            except (TeamError, hc.HerdrError) as exc:
                log(f"could not re-apply {member['role']}'s profile: {exc}")
                failed.append(member["role"])
    # Herdr resumed these without their limits: put them back, even mid-turn, or stop them.
    space.refresh()
    for role in without_limits(space):
        try:
            respawn_settled(space, role, log=log, force=True)
            reapplied.append(role)
        except (TeamError, hc.HerdrError) as exc:
            log(f"could not restore {role}'s limits: {exc}")
            stopped.append(role + stop_member(space, role, log))
            failed = [r for r in failed if r != role]
    if reapplied:
        note += f"Role profiles were re-applied to: {', '.join(reapplied)}. "
    note += open_tasks_note(space)
    note += memory_note(space)
    if stopped:
        note += (f"Stopped, because their write limits or MCPs could not be restored: {', '.join(stopped)} "
                 "(fix team.toml or .orchestra/mcps, then `horchestra-team sync`). ")
    space.refresh()
    down = [role for role in failed if not (space.pane(role) or {}).get("agent")]
    plain = [role for role in failed if role not in down]
    if plain:
        note += (f"Could not re-apply role profiles to: {', '.join(plain)} (they run "
                 "without their role instructions and skill rules; try "
                 "`horchestra-team respawn <role>`). ")
    if down:
        note += (f"Not running, because their restart failed: {', '.join(down)} (their conversations "
                 "are kept; `horchestra-team sync` resumes them). ")
    if ORCHESTRATOR in from_record:
        orch, problem = space.verified_pane(ORCHESTRATOR)
        if orch:
            deliver(orch["pane_id"], RESUME_NOTE.format(missing=note), log=log)
        else:
            log(f"not briefing the orchestrator: {problem}")
    elif ORCHESTRATOR not in live:
        log("orchestrator could not be resumed (no saved conversation); starting a fresh one")
        try:
            orch = start_orchestrator(space, team, space.pane(ORCHESTRATOR))
            sync(space, spawn=False, log=lambda _msg: None)
            if orch:
                deliver(orch["pane_id"], FRESH_NOTE.format(missing=note), log=log)
            else:
                log("the new orchestrator's pane disappeared; not briefing it")
        except (TeamError, hc.HerdrError) as exc:
            log(f"could not start orchestrator: {exc}")
    elif st.get("orch_resumed"):
        log("re-briefing resumed orchestrator")
        if team["orchestrator"].get("kind", "claude") == "claude":
            try:
                # Refresh its instructions from the current orchestrator.md.
                respawn_settled(space, ORCHESTRATOR, log=log)
            except (TeamError, hc.HerdrError) as exc:
                log(f"could not refresh the orchestrator's instructions: {exc}")
        # Only brief a pane proven to be this team's orchestrator.
        orch, problem = space.verified_pane(ORCHESTRATOR)
        text = RESUME_NOTE.format(missing=note)
        if not os.path.isfile(agent_file()):
            # Started with --append-system-prompt-file, which resume drops.
            text += "\n\nYour orchestrator instructions:\n\n" + orchestrator_protocol(space, team)
        if orch:
            deliver(orch["pane_id"], text, log=log)
        else:
            log(f"not re-briefing the orchestrator: {problem}")
    replace_dead_maps(space, log=log)
    log("restored" + (f" (not resumed: {', '.join(missing)})" if missing else ""))


def open_tasks_note(space):
    try:
        lines = open_task_lines(space)
    except TeamError:
        return ""
    return f"Tasks still open: {'; '.join(lines)}. " if lines else ""


def team_tabs(space):
    roles = [ORCHESTRATOR] + [m["role"] for m in space.team["member"]]
    return {p.get("tab_id") for p in (space.pane(r) for r in roles) if p and p.get("tab_id")}


def show_maps(space, force=False, log=print):
    """Keep a map in every tab that holds a team agent.

    Only adds maps while the space already shows at least one (the human may
    have toggled them off), unless `force` is set.
    """
    import toggle

    space.refresh()
    if not force and not toggle.map_panes(space.panes):
        return
    try:
        toggle.ensure_maps(space.workspace_id, team_tabs(space))
    except hc.HerdrError as exc:
        log(f"could not open the agent map: {exc}")
    space.refresh()


def replace_dead_maps(space, log=print):
    """Map panes come back from a restart as idle shells; reopen them.

    toggle.dead_views only returns titled panes that are verifiably idle
    shells, so a pane the human reused (or merely titled alike) stays open.
    """
    import toggle

    space.refresh()
    # A restored overview is just an idle shell; prefix+M reopens it.
    for pane_id in toggle.dead_views(space.panes, toggle.OVERVIEW_LABEL):
        hc.call_quiet("pane", "close", pane_id)
    dead = toggle.dead_views(space.panes, toggle.MAP_LABEL)
    if not dead:
        return
    for pane_id in dead:
        hc.call_quiet("pane", "close", pane_id)
    show_maps(space, force=True, log=log)


# ---- commands -----------------------------------------------------------


def cmd_up(args):
    space, pane = resolve_space(args.file, create=True)
    orch = space.pane(ORCHESTRATOR)
    needs_start = orch is None or not orch.get("agent")
    if getattr(args, "kind", None) and args.kind != space.team["orchestrator"].get("kind", "claude"):
        if not needs_start:
            raise TeamError(f"the orchestrator is already running in {orch['pane_id']}; "
                            "quit it first to switch its kind")
        # A new kind starts a new conversation.
        space.team["orchestrator"] = {k: v for k, v in space.team["orchestrator"].items()
                                      if k not in ("session", "agent_name", "memory")}
        space.team["orchestrator"]["kind"] = args.kind
        validate(space.team, space.root, space.team_file)
        save(space.team_file, space.team)
    if (needs_start and not os.environ.get("HERDR_PLUGIN_ID") and not os.environ.get("HORCHESTRA_DETACHED")
            and pane.get("pane_id") and not pane.get("agent") and (orch is None or orch["pane_id"] == pane["pane_id"])):
        # Run from the very shell the orchestrator should take over: that
        # shell is busy running us, so finish in the background and return.
        detach_up(args, space)
        return
    if needs_start:
        refresh_kit(space.team)
    sync(space, near_pane=pane, start_orch=True)
    if not args.no_map:
        replace_dead_maps(space)
        show_maps(space, force=True)
    print(f"team ready: {space.team_file}")


def detach_up(args, space):
    import subprocess

    os.makedirs(STATE_DIR, exist_ok=True)
    log_path = os.path.join(STATE_DIR, "up.log")
    argv = [sys.executable, os.path.realpath(__file__), "--file", space.team_file, "up"]
    if args.no_map:
        argv.append("--no-map")
    if getattr(args, "kind", None):
        argv += ["--kind", args.kind]
    with open(log_path, "a") as log:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, env={**os.environ, "HORCHESTRA_DETACHED": "1"})
    print(f"starting the orchestrator in this pane… (team: {space.team_file}, log: {log_path})")


def cmd_adopt(args):
    """Bring an already running agent into the team without restarting it."""
    if not ROLE_RE.match(args.role) or args.role.lower() == ORCHESTRATOR:
        raise TeamError("role must match [A-Za-z][A-Za-z0-9_-]{0,23} and not be 'orchestrator'")
    space, _ = resolve_space(args.file, create=True)
    team = space.team
    pane = next((p for p in space.panes if p.get("pane_id") == args.pane), None)
    if pane is None:
        raise TeamError(f"pane {args.pane} is not in this space")
    if not pane.get("agent"):
        raise TeamError(f"pane {args.pane} has no running agent; use `hire` instead")
    if any(m["role"].lower() == args.role.lower() for m in team["member"]):
        raise TeamError(f"{args.role} is already on the team")
    member = {"role": args.role, "kind": kind_of(pane), "adopted": True,
              "task": args.task or "(adopted with its existing conversation)"}
    if args.reports_to:
        member["reports_to"] = args.reports_to
    if session_of(pane):
        member["session"] = session_of(pane)
    team["member"].append(member)
    save(space.team_file, team)
    # Label the pane now so it is found even before a session id is known.
    hc.call_quiet("pane", "rename", pane["pane_id"], LABEL_PREFIX + args.role)
    space.refresh()
    sync(space, spawn=False)
    show_maps(space)
    print(f"adopted {args.pane} as {args.role} (agent {space.agent_name(args.role)})")


def cmd_init(args):
    """Register the calling agent session as this space's orchestrator."""
    space, me = resolve_space(args.file, create=True)
    if not me.get("pane_id") or not me.get("agent"):
        raise TeamError("run `horchestra-team init` from the orchestrator's own agent session")
    team = space.team
    current = space.pane(ORCHESTRATOR)
    if current and current["pane_id"] != me["pane_id"]:
        if current.get("agent"):
            raise TeamError(f"this space already has a live orchestrator in pane {current['pane_id']}")
        hc.call_quiet("pane", "rename", current["pane_id"], "--clear")  # stale label
    refresh_kit(team)
    team["orchestrator"]["kind"] = kind_of(me)
    team["orchestrator"].pop("session", None)
    if session_of(me):
        team["orchestrator"]["session"] = session_of(me)
    save(space.team_file, team)
    hc.call_quiet("pane", "rename", me["pane_id"], LABEL_PREFIX + ORCHESTRATOR)
    space.refresh()
    sync(space, spawn=False)
    replace_dead_maps(space)
    show_maps(space, force=True)
    print(f"you are the orchestrator of {space.team_file} "
          f"(agent {space.agent_name(ORCHESTRATOR)}, pane {me['pane_id']}); "
          f"{len(team['member'])} member(s) on the team")
    problem = orchestrator_kit_problem(space, space.pane(ORCHESTRATOR))
    if problem:
        print(f"warning: {problem}")


def cmd_scan(args):
    """List agents in this space that are not on the team."""
    space, _ = resolve_space(args.file, read_only=True)
    team = space.team
    managed = {p["pane_id"] for p in (space.pane(r) for r in [ORCHESTRATOR] + [m["role"] for m in team["member"]]) if p}
    tabs = {t.get("tab_id"): t.get("label") for t in
            hc.call("tab", "list", "--workspace", space.workspace_id).get("tabs") or []}
    rows = [p for p in space.panes if p.get("agent") and p["pane_id"] not in managed]
    if not rows:
        print("no unmanaged agents in this space")
        return
    print(f"{'PANE':<9}{'TAB':<20}{'KIND':<9}{'STATE':<9}TITLE")
    for p in rows:
        title = p.get("terminal_title_stripped") or ""
        print(f"{p['pane_id']:<9}{str(tabs.get(p.get('tab_id'), '')):<20}{p['agent']:<9}{p.get('agent_status', ''):<9}{title}")


def cmd_message(args):
    """Send a message to another team agent by role."""
    space, me = resolve_space(args.file)
    target_role = next((r for r in [ORCHESTRATOR] + [m["role"] for m in space.team["member"]]
                        if r.lower() == args.role.lower()), None)
    if target_role is None:
        raise TeamError(f"{args.role} is not on the team (see `horchestra-team status`)")
    target = space.pane(target_role)
    if not target or not target.get("agent"):
        raise TeamError(f"{target_role} has no running agent")
    if me.get("pane_id") == target["pane_id"]:
        raise TeamError("that is you")
    sender = tokens_of(me).get(hc.TOKEN_ROLE) or me.get("agent") or "the human"
    text = " ".join(" ".join(args.text).split())
    if not text:
        raise TeamError("give a message")
    # agent prompt queues the text even while the target is working.
    sent = prompt(target["pane_id"], f"[horchestra] message from {sender}: {text}")
    if me.get("pane_id"):
        # Lets the agent map run a pulse from sender to receiver.
        try:
            hc.set_tokens(me["pane_id"], {hc.TOKEN_SIGNAL: hc.signal_value("msg", target["pane_id"])})
        except hc.HerdrError:
            pass  # the message itself went through
    print(f"sent to {target_role}" + ("" if sent else held_note(target_role)))


def cmd_report(args):
    """Set the calling agent's status line in the agent map."""
    pane_id = caller_pane()
    if not pane_id:
        raise TeamError("run `horchestra-team report` inside a Herdr pane")
    if args.clear:
        hc.set_tokens(pane_id, clear=[hc.TOKEN_STATUS, hc.TOKEN_NEEDS])
        print("status cleared")
        return
    text = " ".join(" ".join(args.text).split())[:80]
    if not text:
        raise TeamError("give a short status text (or --clear)")
    tokens = {hc.TOKEN_STATUS: text, hc.TOKEN_SIGNAL: hc.signal_value("needs" if args.needs_you else "report")}
    if args.needs_you:
        tokens[hc.TOKEN_NEEDS] = "1"
        hc.set_tokens(pane_id, tokens)
        pane = hc.get_pane(pane_id)
        role = tokens_of(pane).get(hc.TOKEN_ROLE) or pane.get("agent") or "an agent"
        # Delivered through the human's Herdr toast settings ([ui.toast]).
        hc.call_quiet("notification", "show", f"{role} needs you", "--body", text, "--sound", "request")
    else:
        hc.set_tokens(pane_id, tokens, clear=[hc.TOKEN_NEEDS])
    print("reported")


def tokens_of(pane):
    tokens = pane.get("tokens")
    return tokens if isinstance(tokens, dict) else {}


def cmd_roles(args):
    """List role profiles in this project and who uses them."""
    space, _ = resolve_space(args.file, read_only=True)
    names = roles.list_profiles(space.root)
    print(f"profiles in {roles.roles_root(space.root)}:")
    if not names:
        print("  (none) create .orchestra/roles/<role>/ROLE.md to add one")
    for name in names:
        folder = os.path.join(roles.roles_root(space.root), name)
        users = [m["role"] for m in space.team["member"] if (m.get("profile") or m["role"]) == name]
        has_md = "ROLE.md" if os.path.isfile(os.path.join(folder, "ROLE.md")) else "no ROLE.md"
        skills = roles.skills_in(folder)
        print(f"  {name:<16}{has_md:<12}skills: {', '.join(skills) or '-':<30} used by: {', '.join(users) or '-'}")


def cmd_respawn(args):
    space, me = resolve_space(args.file)
    roles_wanted = [m["role"] for m in space.team["member"]] if args.all else [args.role and space.role_name(args.role)]
    if not roles_wanted or roles_wanted == [None]:
        raise TeamError("give a role, or --all")
    targets = {(space.pane(r) or {}).get("pane_id") for r in roles_wanted}
    if me.get("pane_id") in targets and not os.environ.get("HORCHESTRA_DETACHED"):
        # Respawning the agent that runs this command: finish in the background.
        import subprocess

        argv = [sys.executable, os.path.realpath(__file__), "--file", space.team_file, "respawn"]
        argv += ["--all"] if args.all else [args.role]
        argv += ["--force"] if args.force else []
        log_path = os.path.join(STATE_DIR, "respawn.log")
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(log_path, "a") as log:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, env={**os.environ, "HORCHESTRA_DETACHED": "1"})
        print(f"respawning in the background (this session will restart); log: {log_path}")
        return
    for role in roles_wanted:
        if args.all and not (space.entry(role) or {}).get("kind", "claude") == "claude":
            continue
        respawn(space, role, force=args.force)
        print(f"respawned {role}")
    sync(space, spawn=False, log=lambda _msg: None)


# ---- reopen -------------------------------------------------------------


def session_on_disk(kind, session):
    """Whether the agent CLI still has this conversation to resume."""
    import glob

    if kind == "claude":
        pattern = os.path.join(glob.escape(roles.claude_config_dir()), "projects", "*", f"{glob.escape(session)}.jsonl")
        return bool(glob.glob(pattern))
    if kind == "codex":
        pattern = os.path.join(glob.escape(activity.codex_home()), "sessions", "**", f"*{glob.escape(session)}*.jsonl")
        return bool(glob.glob(pattern, recursive=True))
    if kind == "agy":
        return os.path.isfile(os.path.join(AGY_CONVERSATIONS, f"{os.path.basename(session)}.db"))
    return False


def resume_launch(space, role, kind, session):
    """Launch args that resume `session` with the role's current profile."""
    refresh_kit(space.team)
    entry = space.entry(role)
    if kind == "claude":
        launch = (orchestrator_args(space, space.team) if role == ORCHESTRATOR
                  else member_args(space, entry, load_profile(space, entry)))
        return ["--resume", session, "--system-prompt-snapshot", "off", *launch]
    if kind == "agy":
        # The conversation keeps the agent it started with; --agent only
        # matters if that agent file was removed in the meantime.
        launch = (orchestrator_args(space, space.team) if role == ORCHESTRATOR
                  else member_args(space, entry, load_profile(space, entry)))
        return ["--conversation", session, *launch]
    refuse_unenforced(entry, kind)
    # codex resume [OPTIONS] [SESSION_ID]
    return ["resume", *[str(a) for a in entry.get("args", [])], session]


def team_panes_anywhere(root, entries, panes):
    """Panes in any space that still belong to this team.

    A pane counts when it runs one of the team's sessions (even idle), or
    carries a team:<role> label for one of its roles while sitting in the
    project folder (labels alone are shared by every project's teams).
    """
    sessions = {e.get("session") for _, e in entries if e.get("session")}
    labels = {LABEL_PREFIX + role for role, _ in entries}
    base = os.path.realpath(root)

    def in_project(p):
        cwd = p.get("foreground_cwd") or p.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            return False
        cwd = os.path.realpath(cwd)
        return os.path.commonpath([cwd, base]) == base

    return [p for p in panes if isinstance(p, dict) and (
        session_of(p) in sessions or (p.get("label") in labels and in_project(p)))]


def cmd_reopen(args):
    """Recreate a closed space from team.toml, resuming every agent's conversation."""
    path = args.file or os.environ.get("HORCHESTRA_TEAM_FILE") or find_team_file(os.getcwd())
    if not path:
        raise TeamError(f"no {TEAM_FILE} found from {os.getcwd()}; cd into the project or pass --file")
    path = os.path.abspath(path)
    team = load(path)
    register(path)
    root = os.path.dirname(path)
    entries = [(ORCHESTRATOR, team["orchestrator"])] + [(m["role"], m) for m in team["member"]]
    everywhere = hc.call("pane", "list").get("panes") or []
    open_now = team_panes_anywhere(root, entries, everywhere)
    if open_now:
        where = sorted({p.get("workspace_id", "?") for p in open_now})
        ids = ", ".join(p.get("pane_id", "?") for p in open_now)
        raise TeamError(f"this team still has panes in space(s) {', '.join(where)} ({ids}); "
                        "run `horchestra-team sync` there to restart missing members, "
                        "or close those panes first")

    label = args.label or os.path.basename(root)
    created = hc.call("workspace", "create", "--label", label, "--cwd", root, "--focus")
    workspace = created["workspace"]["workspace_id"]
    first_pane = created["root_pane"]["pane_id"]
    hc.call_quiet("tab", "rename", created["tab"]["tab_id"], ORCHESTRATOR)
    space = Space(workspace, path, team)
    print(f"reopening {label} in space {workspace}…")

    resumed, fresh, failed = [], [], []
    for index, (role, entry) in enumerate(entries):
        kind = entry.get("kind") or team.get("default_kind", "claude")
        try:
            cwd = root if role == ORCHESTRATOR else member_cwd(space, entry)
            if index == 0:
                pane_id = first_pane
            else:
                pane_id = hc.call("tab", "create", "--workspace", workspace, "--label", role,
                                  "--cwd", cwd)["root_pane"]["pane_id"]
            hc.call("pane", "rename", pane_id, LABEL_PREFIX + role)
            session = entry.get("session")
            if session and kind in RESUMABLE_KINDS and session_on_disk(kind, session):
                print(f"  {role}: resuming its conversation…")
                start_agent(space.agent_name(role), kind, pane_id, resume_launch(space, role, kind, session))
                resumed.append(role)
            else:
                print(f"  {role}: no saved conversation; starting fresh…")
                space.refresh()
                if role == ORCHESTRATOR:
                    start_orchestrator(space, team, {"pane_id": pane_id, "workspace_id": workspace})
                else:
                    spawn_member(space, team, entry)
                fresh.append(role)
        except (TeamError, hc.HerdrError) as exc:
            print(f"  {role}: FAILED: {exc}")
            failed.append(role)

    space.refresh()
    sync(space, spawn=False, log=lambda _msg: None)
    show_maps(space, force=True)
    orch = space.pane(ORCHESTRATOR)
    if orch and orch.get("agent") and ORCHESTRATOR not in failed:
        note = "[horchestra] This space was reopened from team.toml. "
        note += f"Resumed with their conversations: {', '.join(resumed) or 'none'}. "
        if fresh:
            note += f"Started fresh (no saved conversation): {', '.join(fresh)}. "
        if failed:
            note += f"Could not start: {', '.join(failed)}. "
        note += open_tasks_note(space)
        note += memory_note(space)
        note += "Run `horchestra-team status` before continuing."
        deliver(orch["pane_id"], note)
    print(f"done: resumed {len(resumed)}, fresh {len(fresh)}, failed {len(failed)}")


def tutors(space):
    """Members that teach the human: a tutor role, or one told to use `teach`."""
    found = []
    for member in space.team["member"]:
        uses = member.get("uses_skills") or []
        if "tutor" in member["role"].lower() or "teach" in (uses if isinstance(uses, list) else [uses]):
            found.append(member["role"])
    return found


def flow_lines(space):
    """What the orchestrator should offer the human now, one line per prompt."""
    orch = space.team["orchestrator"]
    lines = cycle_lines(space) + explore_lines(space)
    problem = orchestrator_kit_problem(space, space.pane(ORCHESTRATOR))
    if problem:
        lines.insert(0, "skills kit: NOT loaded -> " + problem)
    notes = factory.rules(factory.root(), os.path.basename(space.root))
    if notes:
        lines.append("factory rules for orchestrators (read them now and follow them): " + ", ".join(notes))
    found = commit_skill(space.team)
    if found:
        lines.append(f"commits: everyone, you included, commits only through the `{found[0]}` skill; members "
                     "commit their own work (test first, then code); never tell a member not to commit")
    if os.path.isfile(os.path.join(space.root, SETUP_DOC)):
        lines.append(f"repo setup: done ({SETUP_DOC})")
    elif orch.get("repo_setup") == "declined":
        lines.append("repo setup: the human declined /setup-matt-pocock-skills; do not ask again")
    else:
        lines.append("repo setup: not done -> ask the human whether to run /setup-matt-pocock-skills "
                     "(yes: `horchestra-team slash setup-matt-pocock-skills`; "
                     "no: `horchestra-team flow setup-declined`)")
    if cycles_on(space.team):
        lines.append(retro_line(space))
    else:
        last = orch.get("last_retro")
        done = [t for t in tasks.load(space.root)["tasks"]
                if t.get("state") == "done" and (not last or t.get("updated", "") > last)]
        since = f"since the last retro ({last})" if last else "and no retro yet"
        line = f"retro: {len(done)} task{'s' * (len(done) != 1)} done {since}"
        if len(done) >= RETRO_AFTER:
            line += " -> offer /retro (yes: `horchestra-team slash retro`)"
        lines.append(line)
    found = tutors(space)
    lines.append("tutor: " + (", ".join(found) + " (offer /teach there: `horchestra-team slash teach "
                              "--to <ROLE> <topic and why>`)" if found
                              else "none (offer to hire one when the human wants to learn a topic)"))
    return lines


def cmd_flow(args):
    """Show the flow prompts due, or record the human's answer to one."""
    space, _ = resolve_space(args.file)
    orch = space.team["orchestrator"]
    if args.action == "setup-declined":
        orch["repo_setup"] = "declined"
    elif args.action == "setup-ask":
        orch.pop("repo_setup", None)
    elif args.action == "retro-done":
        orch["last_retro"] = tasks.stamp()
    if args.action:
        save(space.team_file, space.team)
    print("\n".join(flow_lines(space)))


def cmd_slash(args):
    """Type `/<skill> <text>` into a team agent's input, as if the human did.

    For skills only the human may start (e.g. /retro): the orchestrator runs
    this after the human said yes. Sent to itself, it lands when its current
    turn ends.
    """
    if not SKILL_RE.fullmatch(args.skill):
        raise TeamError(f"not a skill name: {args.skill!r}")
    space, me = resolve_space(args.file)
    target_role = next((r for r in [ORCHESTRATOR] + [m["role"] for m in space.team["member"]]
                        if r.lower() == (args.to or ORCHESTRATOR).lower()), None)
    if target_role is None:
        raise TeamError(f"{args.to} is not on the team (see `horchestra-team status`)")
    target = space.pane(target_role)
    if not target or not target.get("agent"):
        raise TeamError(f"{target_role} has no running agent")
    if target_role == ORCHESTRATOR and args.skill in kit.ORCHESTRATOR_SKILLS:
        require_orchestrator_kit(space, f"typing /{args.skill}")
    text = " ".join(" ".join(args.text or []).split())
    command = f"/{args.skill}" + (f" {text}" if text else "")
    sent = prompt(target["pane_id"], command)
    if args.skill == "retro" and target_role == ORCHESTRATOR:
        space.team["orchestrator"]["last_retro"] = tasks.stamp()
        save(space.team_file, space.team)
    when = "when its current turn ends" if me.get("pane_id") == target["pane_id"] else "now"
    print(f"typed {command} into {target_role}; it starts {when}" + ("" if sent else held_note(target_role)))


# ---- handover -------------------------------------------------------------


CONTEXT_WINDOW = 1_000_000  # tokens; `context_window` under [orchestrator] in team.toml overrides it
HANDOVER_WAIT = 180.0  # seconds for the orchestrator to end its turn


def context_tokens(path):
    """Tokens in the conversation at its last reply, from the transcript's tail (0 when unknown)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - (2 << 20)))
            lines = fh.read().split(b"\n")
    except OSError:
        return 0
    for line in reversed(lines):
        if b'"usage"' not in line or b'"assistant"' not in line:
            continue
        try:
            doc = json.loads(line)
            usage = doc["message"]["usage"]
            if doc.get("type") != "assistant" or doc.get("isSidechain"):
                continue
            return sum(int(usage.get(k) or 0) for k in
                       ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return 0


def context_notice(pane):
    """Tell the orchestrator once per session that its context is half full, when it can hand over."""
    path = find_team_file(pane.get("foreground_cwd") or pane.get("cwd") or "")
    if not path or os.path.realpath(path) not in {os.path.realpath(t) for t in registered()}:
        return
    space = Space(pane["workspace_id"], os.path.abspath(path), load(path))
    orch, session = space.pane(ORCHESTRATOR) or {}, session_of(pane)
    if orch.get("pane_id") != pane.get("pane_id") or not session or pane.get("agent") != "claude":
        return
    state = active_cycle(space) if cycles_on(space.team) else None
    if not state or state["phase"] not in ("implement", "verify") or cycles.pending_amendment(state):
        return
    window = space.team["orchestrator"].get("context_window") or CONTEXT_WINDOW
    used = context_tokens(activity.locate("claude", session) or "")
    marker = os.path.join(STATE_DIR, "handover", session)
    if used * 2 < window or os.path.exists(marker):
        return
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w"):
        pass
    prompt(pane["pane_id"], f"[horchestra] your context is half full ({used * 100 // window}%). Finish what is in "
                            "your hands (a review, a merge, a question to the human; no shell of yours still "
                            "running). Then write down what only this conversation knows, commit it, and run "
                            "`horchestra-team handover \"<done; next; open points>\"`: a fresh session continues "
                            "from plan.md. Tell the human in one line.")


HANDOVER_NOTE = os.path.join(".orchestra", "handover.md")  # handovers made while no cycle is open


def handover_note(space):
    return os.path.join(space.root, HANDOVER_NOTE)


def cmd_handover(args):
    """The orchestrator's conversation is cleared and a fresh one continues from the plan."""
    space, me = resolve_space(args.file)
    refuse_members(space, me, "a handover")
    orch = space.pane(ORCHESTRATOR) or {}
    if orch.get("agent") != "claude":
        raise TeamError("a handover needs a running Claude orchestrator")
    if space.label_only(ORCHESTRATOR, orch):
        raise TeamError(f"pane {orch['pane_id']} is labelled as the orchestrator but does not run its session")
    if args.run:
        return run_handover(space, orch["pane_id"], args.run)
    session = session_of(orch)
    if not session:
        raise TeamError("the orchestrator has no recorded session")
    current = team_sessions(space)
    text = " ".join(" ".join(args.text or []).split())
    if active_cycle(space) is None:
        # Between cycles there is no plan to carry the note: it goes in a file of its own.
        if not text:
            raise TeamError("say what is done and what comes next")
        os.makedirs(os.path.dirname(handover_note(space)), exist_ok=True)
        with open(handover_note(space), "a", encoding="utf-8") as fh:
            fh.write(f"- {cycles.stamp()}: {text}\n")
        where = HANDOVER_NOTE
    else:
        def note(st):
            cycles.hand_over(st, text)
            cycles.note_sessions(st, current)
        state, _ = cycle_edit(space, note)
        hold_transcripts(space, state)
        where = cycle_rel_plan(space, state)
    import subprocess
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, "handover.log"), "a") as out:
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "--file", space.team_file, "handover",
                          "--run", session], stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    print(f"handover noted in {where}. End your turn now: your conversation is cleared "
          "when it ends, and a fresh one continues from there")


def run_handover(space, pane_id, session):
    """Once the orchestrator is idle with an empty input box, clear it and brief the fresh session."""
    def give_up(why):
        prompt(pane_id, f"[horchestra] the handover did not happen: {why}. Your conversation goes on.")
        raise TeamError(f"handover: {why}")

    def look():
        return (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {}

    deadline, quiet = time.monotonic() + HANDOVER_WAIT, 0
    while quiet < 2:
        time.sleep(2)
        pane = look()
        if session_of(pane) not in (None, session):
            give_up("another conversation is already running")
        ready = (pane.get("agent_status") in IDLE_STATES and not tokens_of(pane).get(hc.TOKEN_NEEDS)
                 and not outbox.pending(pane_id) and not outbox.input_taken(pane_id))
        quiet = quiet + 1 if ready else 0
        if time.monotonic() > deadline:
            give_up("you were still busy, or a draft or dialog was in your input box")
    outbox.herdr_prompt(pane_id, "/clear")
    deadline = time.monotonic() + 30
    while session_of(look()) in (None, session):
        if time.monotonic() > deadline:
            give_up("/clear did not start a new conversation")
        time.sleep(0.5)
    team = load(space.team_file)  # as it is now: it may have changed while we waited
    team["orchestrator"]["session"] = session_of(look())
    save(space.team_file, team)
    state = active_cycle(space)
    if state is None:
        if os.path.isfile(handover_note(space)):
            prompt(pane_id, "[horchestra] you are a fresh session of this team's orchestrator; no cycle is open. "
                            f"Read {HANDOVER_NOTE}: its last line says what is done and next. Then run "
                            "`horchestra-team status`, `horchestra-team tasks`, `horchestra-team flow` and "
                            "`horchestra-team retro`, skip the start-of-session greeting, and continue from there. "
                            "What is not written down is not known: check it, or ask the human.")
        return
    prompt(pane_id, f"[horchestra] you are a fresh session of this team's orchestrator, taking over cycle "
                    f"{state['id']:03d} \"{state['title']}\" in {state['phase']}. Read {cycle_rel_plan(space, state)} "
                    "whole: its last Handovers line says what is done and next. Then run `horchestra-team status`, "
                    "`horchestra-team tasks` and `horchestra-team flow`, skip the start-of-session greeting, and "
                    "continue from there. What is not written down is not known: check it, or ask the human.")


def cmd_integration(args):
    """Show or set the integration branch, and what each worktree member has not merged."""
    space, _ = resolve_space(args.file)
    if args.branch:
        if not worktree.branch_exists(space.root, args.branch):
            try:
                worktree.git(space.root, "branch", args.branch)
            except worktree.WorktreeError as exc:
                raise TeamError(str(exc)) from exc
            print(f"created branch {args.branch} from {worktree.current_branch(space.root) or 'HEAD'}")
        space.team["integration_branch"] = args.branch
        save(space.team_file, space.team)
    into = integration_branch(space)
    print(f"integration branch: {into or '(none: the project is not on a branch)'}"
          + ("" if space.team.get("integration_branch") else " (the current branch; not saved yet)"))
    here = worktree.current_branch(space.root)
    if into and here != into:
        print(f"  the project checkout is on {here or 'a detached HEAD'}; `git switch {into}` before merging")
    for member in space.team["member"]:
        if member.get("worktree"):
            commits = worktree.ahead(space.root, member["role"], into) if into else []
            print(f"  {member['role']}: {worktree.branch_for(member['role'])}, "
                  f"{len(commits)} commit{'s' * (len(commits) != 1)} not merged")


def cmd_answer(args):
    """Answer a member's permission prompt: approve once, always, or deny."""
    space, me = resolve_space(args.file)
    caller = tokens_of(me).get(hc.TOKEN_ROLE) if me else None
    if caller and caller != ORCHESTRATOR and space.entry(caller):
        raise TeamError("only the orchestrator or the human answers a member's permission prompt")
    role = next((m["role"] for m in space.team["member"] if m["role"].lower() == args.role.lower()), None)
    if role is None:
        raise TeamError(f"{args.role} is not on the team (see `horchestra-team status`)")
    pane = space.pane(role)
    if not pane or not pane.get("agent"):
        raise TeamError(f"{role} has no running agent")
    found = permission_prompt(hc.read_text(pane["pane_id"], lines=PROMPT_CONTEXT + 10, source="detection"))
    if not found:
        raise TeamError(f"{role} is not waiting on a permission prompt")
    request, options, cursor, unseen = found
    if args.deny:
        keys, what = ["escape"], "denied"
    else:
        if unseen:
            raise TeamError(f"not all of {role}'s request can be seen ({unseen}), so it is not approved from here: deny it "
                            "and ask for a script file, or let the human answer in its pane")
        target = _always_option(options) if args.always else 1
        if target is None:
            raise TeamError(f"{role}'s prompt has no \"always allow\" option; approve it once instead")
        step = "down" if target > cursor else "up"
        keys = [step] * abs(target - cursor) + ["enter"]
        what = "approved (always in this conversation)" if args.always else "approved once"
    hc.call("pane", "send-keys", pane["pane_id"], *keys)
    print(f"{what}: {role}: {request or '(no request text)'}")


VIEWER_PLUGIN = "horchestra"  # the viewer is part of Horchestra (viewer/)


def proposed_reports_folder(space):
    """This team's proposed friction reports as Markdown pages, for the viewer (rewritten each time)."""
    folder = os.path.join(friction.folder(), "proposed", os.path.basename(space.root))
    os.makedirs(folder, mode=0o700, exist_ok=True)
    for name in os.listdir(folder):
        os.remove(os.path.join(folder, name))
    for report in friction.proposed(os.path.basename(space.root)):
        with open(os.path.join(folder, f"{report['id']:03d}.md"), "w") as fh:
            fh.write(f"# Report #{report['id']}\n\n{report['what']}\n\n**Reported by** {report['role']}, "
                     f"{report['reported']} (Horchestra {report['version']})\n\n## Evidence\n\n```\n"
                     f"{report['evidence']}\n```\n" + (f"\n## Suggestion\n\n{report['suggest']}\n"
                                                      if report.get("suggest") else ""))
    return folder


def view_target(space, words):
    """(root, file[:line] or None, label) for `horchestra-team view <words>`."""
    if not words:
        return space.root, None, "the project"
    if words[0] == "factory" and len(words) <= 2:
        if not factory.exists():
            raise TeamError(f"no factory at {factory.root()}")
        target = words[1] if len(words) == 2 else None
        if target and (target.startswith("..") or os.path.isabs(target)):
            raise TeamError("view factory takes a path inside the factory")
        return factory.root(), target, f"the factory ({factory.root()})"
    if words == ["friction"]:
        folder = proposed_reports_folder(space)
        first = sorted(os.listdir(folder))
        return folder, first[0] if first else None, "the reports waiting for you to send on to Horchestra"
    if words[0] == "subtask" and len(words) == 2 and words[1].isdigit():
        state = active_cycle(space) or cycles.latest(space.root)
        if state is None:
            raise TeamError("no cycle yet")
        try:
            owner = cycles.subtask(state, int(words[1]))["owner"]
        except cycles.CycleError as exc:
            raise TeamError(str(exc)) from exc
        return member_dir(space, owner), None, f"subtask {words[1]} ({owner}'s folder)"
    if len(words) == 1:
        role = next((m["role"] for m in space.team["member"] if m["role"].lower() == words[0].lower()), None)
        if role:
            return member_dir(space, role), None, f"{role}'s " + (
                "worktree" if (space.entry(role) or {}).get("worktree") else "folder")
        target = words[0]
        if os.path.dirname(target) == PROMPTS_DIR and os.path.isfile(target):
            return PROMPTS_DIR, os.path.basename(target), "the system prompt"
        path = target.split(":", 1)[0]
        if os.path.isabs(path):
            path = os.path.relpath(path, space.root)
            target = path + (":" + target.split(":", 1)[1] if ":" in target else "")
        if path.startswith("..") or not os.path.exists(os.path.join(space.root, path)):
            raise TeamError(f"{words[0]}: not a member, `factory`, `subtask N`, or a file in {space.root}")
        return space.root, target, target
    raise TeamError("usage: horchestra-team view [factory | ROLE | subtask N | PATH[:LINE[-LINE]]]")


def cmd_view(args):
    """Open the file viewer (diffs, rendered markdown, code) on a repo or a spot in it."""
    space, _ = resolve_space(args.file)
    root, target, label = view_target(space, args.what)
    # Beside the team's orchestrator, in the team's own space (not wherever the
    # human's focus happens to be).
    anchor = (space.pane(ORCHESTRATOR) or {}).get("pane_id") or (space.panes[0]["pane_id"] if space.panes else None)
    argv = ["plugin", "pane", "open", "--plugin", VIEWER_PLUGIN, "--entrypoint", "file-viewer",
            "--placement", "split", "--direction", "right", "--focus"] + (
            ["--target-pane", anchor] if anchor else ["--workspace", space.workspace_id]) + [
            "--env", f"HERDR_FILE_VIEWER_ROOT={os.path.abspath(root)}"]
    if target:
        argv += ["--env", f"HERDR_FILE_VIEWER_OPEN={target}"]
    heading = getattr(args, "heading", None)
    if heading:
        if not target:
            raise TeamError("--heading goes with a Markdown file")
        argv += ["--env", f"HERDR_FILE_VIEWER_HEADING={heading}"]
    try:
        hc.call(*argv, timeout=15)
    except hc.HerdrError as exc:
        built = os.access(os.path.join(os.path.dirname(os.path.realpath(__file__)), "viewer", "target",
                                       "release", "herdr-file-viewer"), os.X_OK)
        raise TeamError(f"could not open the file viewer ({exc})" + (
            "" if built else "; it is not built yet: run `sh viewer/build.sh` in Horchestra's folder")) from exc
    if heading:
        print(f"opened {label} at {heading}; v shows its changes")
        return
    print(f"opened the file viewer on {label}: changed files show as diffs. Keys: v whole file with the "
          "changes inline, D side-by-side, c changed files only, ]/[ next/previous change, b baseline "
          "branch/HEAD, a mark lines to send back")


def cmd_merge(args):
    """Merge a worktree member's branch into the integration branch."""
    space, _ = resolve_space(args.file)
    role = next((m["role"] for m in space.team["member"] if m["role"].lower() == args.role.lower()), None)
    if role is None:
        raise TeamError(f"{args.role} is not on the team (see `horchestra-team status`)")
    if not space.entry(role).get("worktree"):
        raise TeamError(f"{role} works in the project checkout, not a worktree; there is nothing to merge")
    into = integration_branch(space)
    branch = worktree.branch_for(role)
    try:
        commits = worktree.merge(space.root, role, into, f"🔀 merge: {role} work from {branch}")
    except worktree.WorktreeError as exc:
        raise TeamError(str(exc)) from exc
    if not commits:
        print(f"{branch} has nothing that is not already on {into}")
        return
    print(f"merged {len(commits)} commit{'s' * (len(commits) != 1)} from {branch} into {into}:")
    print("\n".join(f"  {c}" for c in commits))


def cmd_kit(args):
    """Show the skills kit, or copy upstream's newer versions over Horchestra's copy."""
    if args.action == "update":
        status, line = kit.update(STATE_DIR)
        print(line)
        if status in ("conflict", "error", "dirty"):
            raise SystemExit(1)
        return
    enabled = True
    try:
        space, _ = resolve_space(args.file)
        enabled = kit_enabled(space.team)
    except TeamError:
        pass
    print(f"skills kit: Horchestra's copy in {kit.source(STATE_DIR)} (from {kit.REPO}); edit it there")
    if not kit.has_source(STATE_DIR):
        print("  the copy is missing")
        return
    if kit.plugin_installed(roles.claude_config_dir()):
        print(f"  the {kit.PLUGIN} Claude Code plugin is installed, so Claude agents already have Matt's skills;"
              " the kit adds only Horchestra's own to them, and everything to Antigravity agents")
    if not enabled:
        print("  off for this space (kit = false in team.toml)")
    about = kit.describe(STATE_DIR)
    groups = (("orchestrator only (works with the human; never a member)", kit.ORCHESTRATOR_ONLY),
              ("every member, by default", kit.MEMBER_SKILLS + kit.OWN_MEMBER_SKILLS),
              ("verifiers also", kit.VERIFIER_SKILLS),
              ("a member on request (hire --uses-skill NAME, or uses_skills in a factory card)",
               kit.ON_REQUEST_SKILLS),
              ("everyone (the human types it in any pane)", kit.EVERYONE_SKILLS))
    for title, names in groups:
        print(f"  {title}:")
        for name in names:
            line = about.get(name)
            print(f"    {name}: {board.fit(line, 110) if line else '(missing from the copy)'}")
    print("  `kit update` copies upstream's newer versions over it, for review with git diff; restart or "
          "respawn running agents to load changes")


def cmd_memory(args):
    """Show or choose whether this team's orchestrator uses claude-mem."""
    space, _ = resolve_space(args.file)
    orch = space.team["orchestrator"]
    current = orch.get("memory")
    installed = memory_installed()
    kind = orch.get("kind", "claude")
    if args.choice is None and kind != "claude":
        print(f"claude-mem memory: not available for this {kind} orchestrator (Claude only); "
              "nothing to ask the human")
        return
    if args.choice is None:
        chosen = {"on": "on", "off": "off"}.get(current, "not chosen yet (ask the human)")
        print(f"claude-mem memory for the orchestrator: {chosen}; "
              f"{'installed' if installed else 'not installed'}")
        return
    if orch.get("kind", "claude") != "claude":
        raise TeamError("claude-mem memory is only for a Claude orchestrator")
    if args.choice == "on" and not installed:
        raise TeamError(MEMORY_INSTALL)
    orch["memory"] = args.choice
    save(space.team_file, space.team)
    print(f"claude-mem memory for the orchestrator: {args.choice} (saved in {TEAM_FILE})")
    pane = space.pane(ORCHESTRATOR)
    if (current == "on") == (args.choice == "on") or not installed:
        return
    if not pane or not pane.get("agent"):
        print("it applies when the orchestrator next starts")
        return
    # Plugins load at startup: restart the orchestrator; its conversation continues.
    cmd_respawn(argparse.Namespace(file=space.team_file, role=ORCHESTRATOR, all=False, force=True))


def cmd_forget(args):
    """Stop restoring this team after Herdr restarts (team.toml is kept)."""
    path = args.file or os.environ.get("HORCHESTRA_TEAM_FILE") or find_team_file(os.getcwd())
    if not path:
        raise TeamError(f"no {TEAM_FILE} found from {os.getcwd()}; cd into the project or pass --file")
    path = os.path.abspath(path)
    if unregister([path]):
        print(f"forgot {path}; it is no longer restored after a restart (`up` registers it again)")
    else:
        print(f"{path} was not on the restart list")


def cmd_sync(args):
    space, pane = resolve_space(args.file)
    sync(space, near_pane=pane)


# The human sees what is hired, and can change it, before anybody starts: the
# first `hire` only prints the card. An instruction to show it was not enough.
CARD_FIRST = True
CARD_FIRST_NOTE = (
    "{role} is not hired yet. Do these three things, in this order.\n"
    "1. Put the card above in your next message to the human, whole and unchanged, as a code block. A sentence "
    "about the card is not the card. Add one line on why you chose this model and effort.\n"
    "2. Then ask them with your multiple-choice question tool, in one dialog: \"Hire {role} as on this card?\" with "
    "the options \"Hire as shown\", \"Another model or effort\", \"Other skills or MCPs\" and \"Do not hire\"; and, "
    "unless the human told you to skip them, the three questions of the working agreement (call when, handoff, "
    "reporting).\n"
    "3. When they chose to hire, run this command again with their changes, the agreement, and --shown. If they "
    "changed the card, show the new one first by running it without --shown.")


class CardFirst(Exception):
    """Raised by the first run of a hire: its text is the card to show the human."""


def cmd_hire(args):
    """Add a member; a hire that fails leaves no role files from the factory behind."""
    try:
        return hire_keeping_role_files(args)
    except CardFirst as card:
        print(card)


def hire_keeping_role_files(args):
    if not getattr(args, "from_factory", None) or not ROLE_RE.match(args.role):
        return hire(args)
    space, _ = resolve_space(args.file)
    folder = roles.roles_root(space.root)
    same = [n for n in (os.listdir(folder) if os.path.isdir(folder) else [])
            if n.lower() == args.role.lower() and n != args.role]
    if same:
        raise TeamError(f"{folder} already has a role {same[0]!r}; use that spelling, or another name")
    with factory.undo_on_error(os.path.join(folder, args.role)) as undo:
        return hire(args, undo)


def hire(args, undo=None):
    if not ROLE_RE.match(args.role):
        raise TeamError("role must match [A-Za-z][A-Za-z0-9_-]{0,23}")
    if args.role.lower() == ORCHESTRATOR:
        raise TeamError("the orchestrator role is reserved")
    space, _ = resolve_space(args.file)
    team = space.team
    if any(m["role"].lower() == args.role.lower() for m in team["member"]):
        raise TeamError(f"{args.role} is already on the team (fire it first, or edit team.toml + sync)")
    cycle = active_cycle(space) if cycles_on(team) else None
    exploration = None
    if getattr(args, "explore", None) is not None:
        exploration = explore_for_task(space, args.role, args.explore, cycle)  # fail before team.toml changes
    member = {"role": args.role, "kind": args.kind or team.get("default_kind", "claude"), "task": args.task}
    from_factory = getattr(args, "from_factory", None)
    card = {}
    try:
        types = factory.agent_types()
        shared = factory.skills(accepted=True) if factory.exists() else {}
    except factory.FactoryError as exc:
        raise TeamError(str(exc)) from exc
    # The skills this hire chose replace what the prompt usually comes with.
    picked = getattr(args, "skill", None)
    from_shared = [s for s in picked if s in shared] if picked is not None else None
    if from_shared and not from_factory:
        raise TeamError(f"{from_shared[0]} is a factory skill: it is copied with a prompt from the factory "
                        "(--from-factory PROMPT); for a role written in this project, put the skill in its folder")
    if from_factory:
        name = args.role if from_factory is True else from_factory
        if args.profile:
            raise TeamError("--from-factory sets the member's profile; drop --profile")
        try:
            card, ver, notes = factory.install_role(factory.root(), name,
                                                    os.path.join(roles.roles_root(space.root), args.role),
                                                    chosen_skills=from_shared)
        except factory.FactoryError as exc:
            raise TeamError(str(exc)) from exc
        member["factory"] = f"{name}@{ver}"
        if not args.kind and card.get("kind") and not types:
            member["kind"] = card["kind"]
        if not args.arg and card.get("model") and not types:
            member["args"] = ["--model", card["model"]]
        factory.apply_card(member, card)
    if picked is not None:
        member["factory_skills"] = from_shared
        named = [s for s in picked if s not in shared]
        member.pop("uses_skills", None)
        if named:
            member["uses_skills"] = named
    model, effort = getattr(args, "model", None), getattr(args, "effort", None)
    if types:
        listed = "\n".join(f"  {factory.describe_agent(n, t)}" for n, t in types.items())
        choice = getattr(args, "agent", None) or card.get("usual_agent")
        own = [a for a in args.arg or [] if a.split("=", 1)[0] in ("--model", "--effort")]
        if args.kind or model or own or not choice:
            raise TeamError("pick the agent with --agent, from the list the human keeps in the factory "
                            f"({factory.AGENTS_FILE}); --kind and --model are set by it, and --effort too "
                            f"where the type fixes one:\n{listed}")
        if choice not in types:
            raise TeamError(f"no agent type `{choice}` in the factory's {factory.AGENTS_FILE}:\n{listed}")
        fixed = types[choice].get("effort")
        if effort and fixed:
            raise TeamError(f"{choice} fixes the effort at {fixed}; pick a type that leaves it open, or ask the "
                            f"human to add one:\n{listed}")
        member["kind"], member["agent_type"] = types[choice]["kind"], choice
        model, effort = types[choice].get("model"), fixed or effort
    elif getattr(args, "agent", None):
        raise TeamError(f"the factory lists no agent types yet ({factory.AGENTS_FILE}); name --kind, --model and "
                        "--effort, or ask the human to add the list")
    if from_factory:
        if not os.path.isfile(os.path.join(roles.roles_root(space.root), args.role, factory.LOCAL_MD)):
            notes.append(f"{name} is the general role: write how it works here in .orchestra/roles/{args.role}/"
                         f"{factory.LOCAL_MD}, show it to the human, then `horchestra-team respawn {args.role}`")
        for note in notes:
            print(f"note: {note}")
        if card.get("needs"):
            print(f"note: {name} needs from the project: {card['needs']}")
    if getattr(args, "verifier", False):
        member["verifier"] = True
    if args.reports_to:
        member["reports_to"] = args.reports_to
    use_worktree = getattr(args, "worktree", False)
    if args.cwd and use_worktree:
        raise TeamError("--worktree sets the member's folder; drop --cwd")
    if args.cwd:
        member["cwd"] = args.cwd
    if use_worktree:
        member["worktree"] = True
        member["cwd"] = worktree.rel_path(args.role)
    if args.arg:
        member["args"] = args.arg
    for flag, value in (("--model", model), ("--effort", effort)):
        if not value:
            continue
        if flag == "--effort" and member["kind"] not in ("claude", "agy"):
            raise TeamError("--effort works for Claude and Antigravity members only")
        own = [a for a in member.get("args", []) if a.split("=", 1)[0] == flag]
        if own and args.arg:
            raise TeamError(f"{flag} is given twice: once by itself and once with --arg")
        if own:  # the factory card's model: this hire chose another
            at = member["args"].index(flag)
            del member["args"][at:at + 2]
        member["args"] = [*member.get("args", []), flag, value]
    goal = getattr(args, "goal", None) or card.get("purpose")
    if goal:
        member["goal"] = " ".join(goal.split())
    if args.profile:
        member["profile"] = args.profile
    if args.uses_skill:
        member["uses_skills"] = list(dict.fromkeys([*member.get("uses_skills", []), *args.uses_skill]))
    if args.deny_skill:
        member["deny_skills"] = args.deny_skill
    if args.only_skill:
        member["only_skills"] = args.only_skill
    for key, _ in ONBOARDING:
        if getattr(args, key, None):
            member[key] = getattr(args, key)
    for flag, key in (("writes", "writes"), ("mcp", "mcps"), ("agy_allow", "agy_allow")):
        if getattr(args, flag, None):
            member[key] = getattr(args, flag)
    refuse_unenforced(member)
    try:
        roles.read_mcps(space.root, member.get("mcps") or [])
    except roles.RoleError as exc:
        raise TeamError(str(exc)) from exc
    validate_entry(team, member, space.root, f"hire {args.role}")
    refresh_kit(team)
    check_member_skills(space, member)
    load_profile(space, member)  # fail before touching team.toml
    if member["kind"] in PROFILE_KINDS:
        check = roles.check_agy_agent_file if member["kind"] == "agy" else roles.check_agent_file
        try:
            check(space.root, args.role)
        except roles.RoleError as exc:
            raise TeamError(str(exc)) from exc
    if CARD_FIRST and not getattr(args, "shown", False):
        card = member_card(space, member).replace("\n", " (not hired yet)\n", 1)
        raise CardFirst(card + "\n" + CARD_FIRST_NOTE.format(role=args.role))
    set_integration = bool(member.get("worktree")) and not team.get("integration_branch")
    if member.get("worktree"):
        if set_integration:
            if not worktree.current_branch(space.root):
                raise TeamError("the project is not on a branch; run `horchestra-team integration <branch>`")
            team["integration_branch"] = worktree.current_branch(space.root)
        member_cwd(space, member)  # create it now, so a git problem fails before team.toml changes
    existing = (space.pane(args.role) or {}).get("pane_id")
    team["member"].append(member)
    save(space.team_file, team)
    if exploration is not None:
        task = tasks.add(space.root, args.role, args.task, **explore_task_extra(space, exploration))
        explore_note_task(space, task["explore"], task)
    else:
        task = tasks.add(space.root, args.role, args.task)
    if cycle is not None and not task.get("explore"):
        # The first brief is unplanned work: the retro lists it with the ad-hoc tasks.
        cycle_edit(space, lambda st: st["adhoc"].append(
            {"task": task["id"], "role": args.role, "text": "(hire brief) " + task["text"]}))
    try:
        sync(space, only={args.role}, briefs={args.role: task})
    except (TeamError, hc.HerdrError) as exc:
        kept = hire_left_behind(space, args.role, existing)
        if kept is None:
            # Nothing was created: undo the team.toml change and the task.
            tasks.close(space.root, task["id"], "cancelled", "hire failed")
            team["member"] = [m for m in team["member"] if m["role"] != args.role]
            if set_integration:
                team.pop("integration_branch", None)
            save(space.team_file, team)
            raise
        if undo:
            undo.keep()
        raise TeamError(
            f"{args.role} stays on the team (pane {kept}) but did not finish starting: {exc}. "
            f"Answer the agent's prompt in pane {kept} if it shows one, then run "
            "`horchestra-team sync`") from exc
    if undo:
        undo.keep()  # it runs now: nothing after this takes its role away
    space.team = load(space.team_file)  # sync recorded the new member's session
    record_cycle_sessions(space)
    if member.get("factory"):
        factory_use(space, args.role, member["factory"])
    show_maps(space)
    pane = space.pane(args.role)
    print(f"hired {args.role}: agent {space.agent_name(args.role)} in pane {pane['pane_id'] if pane else '?'}"
          f" (task #{task['id']})")
    print(member_card(space, space.entry(args.role)))


KIND_NAMES = {"claude": "Claude Code", "agy": "Antigravity", "codex": "Codex"}


def member_card(space, member):
    """What was chosen for a member, for the human: its goal, agent, model, effort, skills and MCPs."""
    kind = member.get("kind") or space.team.get("default_kind", "claude")
    name = KIND_NAMES.get(kind, kind)
    default = f"not chosen: the default of the human's {name}" if kind == "claude" else f"not chosen: {name}'s default"
    args = member.get("args") or []

    def chosen(flag):
        for i, arg in enumerate(args):
            if arg == flag and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(flag + "="):
                return arg.split("=", 1)[1]
        return default

    goal = member.get("goal") or re.split(r"(?<=[.!?])\s", " ".join((member.get("task") or "").split()), maxsplit=1)[0]
    skills = [f"{label} {', '.join(member[key])}" for label, key in
              (("must use", "uses_skills"), ("only", "only_skills"), ("blocked:", "deny_skills")) if member.get(key)]
    own_skills = "the project's own"
    lines = [f"Hire card: {member['role']}",
             f"  goal    {tasks.brief(goal, 200) or '(none written)'}",
             f"  agent   {member['agent_type'] + ' (' + name + ')' if member.get('agent_type') else name}",
             f"  model   {chosen('--model')}",
             f"  effort  {chosen('--effort')}",
             f"  skills  {'; '.join(skills) or own_skills}",
             f"  MCPs    {', '.join(member.get('mcps') or []) or 'none'}"]
    if member.get("factory_skills"):
        skills.insert(0, f"from the factory {', '.join(member['factory_skills'])}")
        lines[5] = f"  skills  {'; '.join(skills)}"
    if member.get("factory"):
        lines.insert(2, f"  prompt  {member['factory']} (from the factory)")
    return "\n".join(lines) + "\n"


def cmd_card(args):
    space, _ = resolve_space(args.file)
    wanted = [space.role_name(args.role)] if args.role else [m["role"] for m in space.team["member"]]
    for role in wanted:
        entry = space.entry(role)
        if entry is None or role == ORCHESTRATOR:
            raise TeamError(f"{args.role} is not a member of the team")
        print(member_card(space, entry))


def hire_left_behind(space, role, existing):
    """The pane a failed hire created or started an agent in, else None.

    Rolling team.toml back then would orphan a running agent (e.g. one
    waiting on a folder-trust prompt), so the member is kept instead.
    """
    try:
        space.refresh()
    except hc.HerdrError:
        return None
    pane = space.pane(role)
    if pane and (pane.get("pane_id") != existing or pane.get("agent")):
        return pane["pane_id"]
    return None


def cmd_fire(args):
    if args.role.lower() == ORCHESTRATOR:
        raise TeamError("the orchestrator cannot be fired; only members can")
    space, _ = resolve_space(args.file)
    team = space.team
    role = next((m["role"] for m in team["member"] if m["role"].lower() == args.role.lower()), None)
    if role is None:
        raise TeamError(f"{args.role} is not on the team (see `horchestra-team status`)")
    # Resolve before saving: the verification needs the member's session.
    pane, problem = space.verified_pane(role)
    entry = space.entry(role)
    # Keep its conversation for the open cycle's retro before it leaves team.toml.
    record_cycle_sessions(space, ended=role, hold=True)
    if entry.get("factory"):
        factory_use(space, role, None)
    team["member"] = [m for m in team["member"] if m["role"] != role]
    save(space.team_file, team)
    if pane:
        hc.call_quiet("pane", "close", pane["pane_id"])
    elif space.pane(role):
        print(f"note: left pane {space.pane(role)['pane_id']} open ({problem}); "
              f"close it by hand if it is {role}'s")
    if entry.get("worktree"):
        try:
            note = worktree.remove(space.root, role, integration_branch(space))
        except worktree.WorktreeError as exc:
            note = f"could not remove its worktree: {exc}"
        if note:
            print(f"note: {note}")
    print(f"fired {role}")


# ---- cycles -------------------------------------------------------------

def cycles_on(team):
    return team.get("cycles", True) is not False


def member_roles(space):
    return [m["role"] for m in space.team["member"]]


def active_cycle(space):
    try:
        return cycles.active(space.root)
    except cycles.CycleError as exc:
        raise TeamError(str(exc)) from exc


def cycle_rel_plan(space, state):
    return os.path.relpath(cycles.plan_path(space.root, state), space.root)


def cycle_lines(space):
    """The flow line for the cycle: where it is and what it needs next."""
    if not cycles_on(space.team):
        return []
    state = active_cycle(space)
    if state is None:
        return ["cycle: none open -> for new macro work run `horchestra-team cycle start \"<title>\"`; "
                "small fixes go through `horchestra-team assign ROLE --adhoc \"...\"`"]
    skill, who = cycles.skill(state)
    gate = cycles.gate_line(space.root, state, member_roles(space))
    return [f"cycle {state['id']:03d} \"{state['title']}\" ({cycles.size(state)}): phase {state['phase']} "
            f"(skill {skill}, {who}); {gate}; plan: {cycle_rel_plan(space, state)}"]


def refuse_members(space, me, what):
    role = caller_role(space, me)
    if role == ORCHESTRATOR:
        return
    if role:
        raise TeamError(f"{what} is for the orchestrator or the human, not a member")
    if not human.is_human(me.get("pane_id")):  # an agent with no role here, or one that hides its own
        raise TeamError(f"{what} is for the orchestrator or the human (`horchestra-team status` shows "
                        "who you are in this team)")


def tell_orchestrator(space, me, text):
    orch = space.pane(ORCHESTRATOR)
    if orch and orch.get("agent") and orch.get("pane_id") != me.get("pane_id"):
        prompt(orch["pane_id"], text)


def enter_phase(space, me, state):
    """Start the phase's skill in the orchestrator and tell it what to do."""
    phase, plan = state["phase"], cycle_rel_plan(space, state)
    light = cycles.size(state) == "light"
    after_verify = ("When all are verified, the cycle closes by itself." if light else
                    "When all are verified, ask the human to accept the results (" + APPROVE_HOW + ").")
    text = LIGHT_PLAN_GUIDE if light and phase == "plan" else PHASE_GUIDE[phase]
    guide = (f"[horchestra] cycle {state['id']:03d} ({cycles.size(state)}) is now in {phase}. "
             + text.format(plan=plan, after_verify=after_verify))
    if phase == "align" and state.get("seed"):
        guide += (f" This cycle starts from exploration {state['seed']['explore']:03d}: {plan} lists its claims "
                  "(F1, F2, ...). They are unconfirmed. Grill the human on each, and say in Decisions, by "
                  "number, whether the cycle confirms it (and with what acceptance check) or leaves it out "
                  "and why; the gate checks that every claim is named.")
    orch = space.pane(ORCHESTRATOR)
    if not orch or not orch.get("agent"):
        print(guide)
        return
    texts = {"align": f"cycle {state['id']:03d}: {state['title']}. Write the outcome into {plan}.",
             "plan": f"cycle {state['id']:03d}: subtasks go into {plan} via `horchestra-team cycle subtask add`, "
                     "not GitHub issues; each needs an owner, a deliverable and an acceptance check."}
    if orch.get("pane_id") != me.get("pane_id"):
        prompt(orch["pane_id"], guide)
    else:
        print(guide)
    problem = orchestrator_kit_problem(space, orch)
    if problem and (phase in texts or (light and phase == "plan")):
        # The phase has moved on (an approval cannot wait), but its skill
        # would be an unknown command: say so instead of typing it.
        skill = "grill-with-docs" if light and phase == "plan" else cycles.SKILLS[phase][0]
        note = f"[horchestra] /{skill} was not typed in: {problem}"
        print(note)
        if orch.get("pane_id") != me.get("pane_id"):
            prompt(orch["pane_id"], note)
        return
    if light and phase == "plan":
        prompt(orch["pane_id"], f"/grill-with-docs cycle {state['id']:03d} (light): {state['title']}. Keep it "
                                f"short; then write Goal, Decisions and the subtasks into {plan}.")
    elif phase in texts:
        prompt(orch["pane_id"], f"/{cycles.SKILLS[phase][0]} {texts[phase]}")


def freeze_plan(space, state):
    """Tag the committed plan when leaving the plan phase; the tag, or None outside git."""
    if not worktree.is_repo(space.root):
        return None
    rel = os.path.relpath(cycles.folder(space.root, state), space.root)
    state_file = os.path.join(cycles.FOLDER, f"{state['id']:03d}.json")
    dirty = worktree.git(space.root, "status", "--porcelain", "--untracked-files=all", "--",
                         rel, state_file, check=False).stdout.strip()
    if dirty:
        raise TeamError(f"commit {rel}/plan.md and {state_file} first, so the frozen plan is in the tag")
    tag = f"prereg/{state['id']:03d}-{state['slug']}"
    result = worktree.git(space.root, "tag", tag, check=False)
    if result.returncode != 0:
        raise TeamError(f"could not tag {tag}: {(result.stderr or result.stdout).strip()}")
    return tag


def cycle_transition(space, me, checked, route=None):
    """Move the cycle to its next phase; `route` records the human's approval.

    `checked` is the cycle as the caller checked its gate: when it has moved
    or stopped meeting the gate since, nothing changes.

    Leaving plan tags the committed plan first, under the same lock, so a plan that is not
    committed records neither the approval nor the move.
    """
    number, phase = checked["id"], checked["phase"]

    def refuse_if_changed(state):
        if state["phase"] != phase:
            raise CycleMoved(f"cycle {number:03d} already moved to {state['phase']}")
        if state["subtasks"] != checked["subtasks"]:
            raise CycleMoved(f"the subtasks of cycle {number:03d} changed meanwhile; look at them and try again")
        team_now = [m["role"] for m in load(space.team_file)["member"]]
        todo = cycles.missing(space.root, state, team_now)
        if todo:
            raise CycleMoved(f"cycle {number:03d} cannot leave {phase} any more: " + "; ".join(todo))

    current = team_sessions(space, checked["started"])
    with cycles.editing(space.root, number) as state:
        refuse_if_changed(state)
        tag = freeze_plan(space, state) if phase == "plan" else None
        cycles.note_sessions(state, current)
        if route:
            state["approvals"].append({"phase": state["phase"], "at": cycles.stamp(), "route": route})
            cycles.log(state, f"{state['phase']} approved via {route}")
        if tag:
            state["frozen_at"] = tag
        cycles.set_phase(state, cycles.next_phase(state["phase"]))
    hold_transcripts(space, state)  # safe from Claude's own cleanup until a retro has read them
    print(f"cycle {number:03d}: now in {state['phase']}" + (f" (plan frozen at {tag})" if tag else ""))
    if state["phase"] == "closed":
        close_explored(space, state)
    enter_phase(space, me, state)
    return state


def cycle_edit(space, fn):
    """Apply `fn(state)` to the open cycle under its lock; returns (state, result)."""
    state = active_cycle(space)
    if state is None:
        raise TeamError("no open cycle (`horchestra-team cycle start \"<title>\"`)")
    try:
        with cycles.editing(space.root, state["id"]) as state:
            result = fn(state)
    except cycles.CycleError as exc:
        raise TeamError(str(exc)) from exc
    return state, result


def print_cycle(space, state):
    if state is None:
        print("no cycle yet (`horchestra-team cycle start \"<title>\"`)")
        return
    skill = " · skill " + cycles.skill(state)[0] if state["phase"] in cycles.SKILLS else ""
    print(f"cycle {state['id']:03d} \"{state['title']}\" · {cycles.size(state)} · phase {state['phase']}{skill}")
    print(f"  {cycles.gate_line(space.root, state, member_roles(space))}")
    print(f"  plan: {cycle_rel_plan(space, state)}" + (f" · frozen at {state['frozen_at']}"
                                                         if state.get("frozen_at") else ""))
    for s in state["subtasks"]:
        needs = f" (needs {', '.join(map(str, s['needs']))})" if s.get("needs") else ""
        print(f"  {s['n']:>2}. {s['owner']:<12}{s['status']:<10}{s['deliverable']}{needs}")
        if s.get("check_cmd"):
            print(f"      check: {s['check_cmd']}")


def parse_needs(text):
    if text is None:
        return None
    try:
        return [int(n) for n in re.split(r"[,\s]+", text.strip()) if n]
    except ValueError:
        raise TeamError(f"--needs takes subtask numbers, e.g. 1,2 (got {text!r})") from None


def team_sessions(space, since=None):
    """[(role, kind, session)] for every agent of the team with a recorded conversation.

    `since` (a cycle's start) also finds Antigravity conversations that Herdr
    did not report, from Antigravity's own history.
    """
    orch = space.team["orchestrator"]
    rows = [(ORCHESTRATOR, orch.get("kind", "claude"), orch.get("session"))]
    for member in space.team["member"]:
        kind = member.get("kind") or space.team.get("default_kind", "claude")
        session = member.get("session")
        if kind == "agy" and not session and since:
            session = agy_conversation(space, member, since)
        rows.append((member["role"], kind, session))
    return [r for r in rows if r[2]]


def member_folder(space, member):
    return os.path.realpath(os.path.join(space.root, member.get("cwd") or ""))


def agy_conversation(space, member, since):
    """The conversation Antigravity last used in this member's folder for a Horchestra message.

    None when another Antigravity agent shares the folder: the history does
    not say which of them it was. `since` is a UTC stamp like a cycle's start.
    """
    folder = member_folder(space, member)
    sharing = [m for m in (space.team["orchestrator"], *space.team["member"])
               if (m.get("kind") or space.team.get("default_kind")) == "agy" and member_folder(space, m) == folder]
    if len(sharing) > 1:
        return None
    start_ms = datetime.datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp() * 1000
    found = None
    try:
        with open(AGY_HISTORY, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                    ours = (str(row["display"]).startswith("[horchestra]") and row["timestamp"] >= start_ms
                            and os.path.realpath(row["workspace"]) == folder)
                    if ours and row.get("conversationId"):
                        found = row["conversationId"]
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        return None
    return found


def held_dir(space, state):
    """Where a cycle's transcripts are copied until its retro has read them."""
    key = hashlib.sha1(os.path.realpath(space.root).encode()).hexdigest()[:4]
    return os.path.join(STATE_DIR, "cycles", f"{os.path.basename(space.root)}-{key}", f"{state['id']:03d}")


def transcript_files(kind, session):
    """The files holding one conversation (main transcript plus Claude subagents)."""
    if kind == "agy":
        base = os.path.join(AGY_CONVERSATIONS, f"{os.path.basename(session)}.db")
        return [p for p in (base, base + "-wal", base + "-shm") if os.path.isfile(p)]
    main = activity.locate(kind, session)
    return ([main] + activity.subagent_files(kind, main)) if main else []


def hold_transcripts(space, state):
    """Copy every recorded conversation of the cycle; returns (copied, not found)."""
    import shutil

    copied, missing = 0, []
    for row in state.get("sessions") or []:
        files = transcript_files(row["kind"], row["session"])
        if not files:
            missing.append(f"{row['role']} {row['session']}")
            continue
        target = os.path.join(held_dir(space, state), f"{row['role']}-{row['session']}")
        for path in files:
            rel = os.path.basename(path) if os.path.dirname(path) == os.path.dirname(files[0]) \
                else os.path.join("subagents", os.path.basename(path))
            dest = os.path.join(target, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                shutil.copy2(path, dest)
                copied += 1
            except OSError:
                missing.append(path)
    return copied, missing


def record_cycle_sessions(space, ended=None, hold=False):
    """Note the team's conversations in the open cycle (and copy them when `hold`)."""
    if not cycles_on(space.team):
        return None
    state = active_cycle(space)
    if state is None:
        return None
    current = team_sessions(space, state["started"])
    with cycles.editing(space.root, state["id"]) as state:
        cycles.note_sessions(state, current)
        if ended:
            cycles.end_sessions(state, ended)
    if hold:
        hold_transcripts(space, state)
    return state


def release_transcripts(space, state):
    import shutil

    folder = held_dir(space, state)
    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)
        return True
    return False


def claude_cleanup_days():
    """Claude Code deletes transcripts older than this many days (its default is 30)."""
    try:
        with open(os.path.join(roles.claude_config_dir(), "settings.json")) as fh:
            value = json.load(fh).get("cleanupPeriodDays", 30)
    except (OSError, ValueError, AttributeError):
        return 30
    return value if isinstance(value, int) else 30


def factory_use(space, member, ref):
    """Keep the factory's index of which project uses which role, and commit just that."""
    if not factory.exists():
        return
    path = factory.root()
    project = os.path.basename(space.root)
    try:
        index = factory.use(path, project, member, ref, root=space.root)
        if index:
            factory.catalog(path)
            what = f"uses {ref} as {member}" if ref else f"no longer uses {member}"
            factory.commit(path, f"📝 docs: {project} {what}",
                           files=[index, os.path.join(path, "CATALOG.md")])
    except factory.FactoryError as exc:
        print(f"note: could not update the factory index: {exc}")


def factory_problems():
    """Retro gate: factory proposals must be accepted or rejected by the human first."""
    if not factory.exists():
        return []
    if factory.dirty():
        return [f"the factory ({factory.root()}) has proposals waiting: ask the human with the question "
                "`horchestra-team retro ask` gives, or they decide in the agent map (`m`, then `y y` or `n n`)"]
    return []


def human_only(what):
    if not human.is_human(caller_pane()):
        raise TeamError(f"only the human {what}; run it in a plain terminal, not inside an agent")


def own_version():
    """The commit this Horchestra runs at, marked when its files were edited since."""
    out = worktree.git(PLUGIN_ROOT, "describe", "--always", "--dirty", check=False).stdout.strip()
    return out or "unknown"


def decide_friction(numbers, approve):
    """Send proposed friction reports on to Horchestra, or drop them; returns the ones changed."""
    changed = friction.decide(numbers, approve, own_version())
    if changed:
        show_decision(f"friction reports {'sent on to Horchestra' if approve else 'dropped'}: "
                      + ", ".join(f"#{r['id']}" for r in changed))
    return changed


def cmd_friction(args):
    """Report, list or close what did not work in Horchestra itself."""
    words = args.what[1:]
    action = args.what[0] if args.evidence is None and args.what[0] in ("list", "show", "close", "approve",
                                                                         "decline") else "report"
    if action == "list":
        found = friction.reports(only_open=not args.all)
        print("\n".join(map(friction.line, found)) if found else "no friction reports")
        return
    if action == "show":
        print(friction.text(friction.load(friction_number(words))))
        return
    if action in ("approve", "decline"):
        human_only(f"{action}s friction reports")
        if not words or not all(w.lstrip("#").isdigit() for w in words):
            raise TeamError(f"friction {action} N [N ...]: the numbers of the reports waiting for you")
        changed = decide_friction([int(w.lstrip("#")) for w in words], action == "approve")
        done = "sent on to Horchestra" if action == "approve" else "dropped"
        print(f"{done}: " + (", ".join(f"#{r['id']}" for r in changed) if changed else "nothing (already decided)"))
        return
    pane_id = caller_pane()
    pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {} if pane_id else {}
    role = tokens_of(pane).get(hc.TOKEN_ROLE)
    if action == "close":
        here = os.path.realpath(os.getcwd())
        if role or os.path.commonpath([here, PLUGIN_ROOT]) != PLUGIN_ROOT:
            raise TeamError(f"a team's agent reports friction; whoever maintains Horchestra closes it, in {PLUGIN_ROOT}")
        if len(words) < 3:
            raise TeamError(f"friction close N {'|'.join(friction.STATUSES)} \"why\"")
        print(friction.line(friction.close(friction_number(words), words[1], " ".join(words[2:]), own_version())))
        return
    path = args.file or find_team_file(pane.get("foreground_cwd") or os.getcwd())
    project = os.path.basename(os.path.dirname(os.path.abspath(path))) if path else os.path.basename(os.getcwd())
    report = friction.add(" ".join(args.what), args.evidence or "", project, role or "human", own_version(),
                          args.suggest or "", proposed=bool(role))
    if report["proposed"]:
        print(f"friction report #{report['id']} proposed: the human sends it on to Horchestra from the agent map")
    else:
        print(f"friction report #{report['id']} recorded; the human has it looked at from the Horchestra folder")


def friction_number(words):
    if not words or not words[0].lstrip("#").isdigit():
        raise TeamError("give the report's number (`horchestra-team friction list`)")
    return int(words[0].lstrip("#"))


def cmd_factory(args):
    action = args.action or "show"
    path = factory.root()
    decision = {"init": "creates the factory", "accept": "accepts factory proposals",
                "reject": "rejects factory proposals"}.get(action)
    if decision:
        human_only(decision)
    if action != "init" and not factory.exists(path):
        raise TeamError(f"no factory at {path}: the human creates it with `horchestra-team factory init "
                        "[--from <team.toml>]` in a plain terminal")
    actions = {"show": factory_show, "init": factory_init, "catalog": factory_catalog, "add": factory_add,
               "accept": factory_accept, "reject": factory_reject, "upgrade": factory_upgrade,
               "agents": factory_agents, "skills": factory_skills, "add-skill": factory_add_skill}
    actions[action](args, path)


def factory_show(_args, path):
    print(f"factory: {path} @ {factory.version(path)}" + (" (uncommitted proposals)" if factory.dirty(path) else ""))
    for name in factory.roles(path):
        card = factory.read_role(path, name)
        used = ", ".join(sorted({p for p, _, _ in factory.users(path, name)})) or "no project yet"
        print(f"  {name:<14}{(card.get('purpose') or '')[:70]}")
        print(f"  {'':<14}used by: {used}")
    if not factory.roles(path):
        print("  no roles yet: orchestrators propose them with `horchestra-team factory add ROLE`")


def factory_agents(_args, path):
    """The agent types a hire may choose: the list the human keeps."""
    types = factory.agent_types(path)
    if not types:
        print(f"no agent types yet: the human lists them in {os.path.join(path, factory.AGENTS_FILE)} and commits it; "
              "until then a hire names --kind, --model and --effort")
    for name, entry in types.items():
        print(f"  {name:<14}{factory.describe_agent(name, entry).split(': ', 1)[1]}")


def factory_skills(_args, path):
    """One list of the skills a hire may choose: the factory's, then the kit's."""
    listed = [("factory", name, text) for name, text in factory.skills(path, accepted=True).items()]
    listed += [("kit", name, text) for name, text in sorted(kit.describe(STATE_DIR).items())
               if name not in kit.ORCHESTRATOR_ONLY]
    for where, name, text in listed:
        print(f"  {name:<24}{where:<9}{tasks.brief(text, 110)}")
    print("choose with `hire ROLE --skill NAME` (repeatable); a member's own project skills need no flag")


def factory_add_skill(args, path):
    """Propose one skill for the factory on its own, from the project or from a role's folder."""
    space, _ = resolve_space(args.file)
    places = [os.path.join(space.root, ".claude", "skills", args.role)]
    places += [os.path.join(roles.roles_root(space.root), m.get("profile") or m["role"], ".claude", "skills", args.role)
               for m in space.team["member"]]
    folder = next((p for p in places if os.path.isfile(os.path.join(p, "SKILL.md"))), None)
    if folder is None:
        raise TeamError(f"no skill {args.role} in this project's .claude/skills or in a role's folder")
    factory.import_skill(path, folder, args.role)
    print(f"proposed skills/{args.role} in the factory (uncommitted); the human accepts or rejects it")
    print("note: a factory skill holds in any project: take out this project's paths, data and names first")


def factory_init(args, path):
    notes = factory.init(path, fetch=not args.no_fetch)
    with open(os.path.join(path, factory.AGENTS_FILE), "w") as fh:
        fh.write(factory.STARTER_AGENTS)
    imported = []
    if args.from_team:
        team_file = os.path.abspath(os.path.expanduser(args.from_team))
        root = os.path.dirname(team_file)
        for member in load(team_file)["member"]:
            folder = os.path.join(roles.roles_root(root), member.get("profile") or member["role"])
            if os.path.isfile(os.path.join(folder, "ROLE.md")):
                factory.import_role(path, folder, member["role"], member)
                imported.append(member["role"])
        if "tutor" in imported and os.path.isdir(os.path.join(path, "skills", "glitch-walk")):
            card = factory.read_role(path, "tutor")
            card["skills"] = list(dict.fromkeys((card.get("skills") or []) + ["glitch-walk"]))
            factory.write_role_toml(path, "tutor", card)
    factory.catalog(path)
    factory.commit(path, "🎉 chore: create the factory" + (f" from {', '.join(imported)}" if imported else ""))
    print(f"factory created at {path}" + (f" with roles: {', '.join(imported)}" if imported else ""))
    for note in notes:
        print(note)
    if imported:
        print("next: have an agent move project-specific facts out of each ROLE.md (into the project's "
              "ROLE.local.md), then accept with `horchestra-team factory accept \"...\"`")


def factory_catalog(_args, path):
    factory.catalog(path)
    print(f"wrote {os.path.join(path, 'CATALOG.md')} (uncommitted)")


def factory_add(args, path):
    space, _ = resolve_space(args.file)
    entry = space.entry(args.role)
    if entry is None or entry.get("role") is None:
        raise TeamError(f"{args.role} is not a member")
    folder = os.path.join(roles.roles_root(space.root), entry.get("profile") or entry["role"])
    name = args.as_name or entry["role"]
    factory.import_role(path, folder, name, entry)
    factory.catalog(path)
    print(f"proposed roles/{name} in the factory (uncommitted); the human accepts or rejects it")
    print(f"note: this is a copy of the project's role as it is. Rewrite {os.path.join(path, 'roles', name)}/ROLE.md "
          "and role.toml so they hold in any project: this project's paths, data, tools and numbers stay in its "
          f"ROLE.local.md")
    left = [key for key in factory.PROJECT_FIELDS if entry.get(key)]
    if left:
        print(f"note: {', '.join(left)} stay in this project's {TEAM_FILE}")


def factory_accept(args, path):
    message = " ".join(args.message or [])
    if args.kind:
        print(accept_kind(path, args.kind, message))
        return
    if not factory.dirty(path):
        print("nothing to accept")
        return
    elif not message:
        raise TeamError("say what you accept in a few words, or pass --kind roles|rules|other")
    else:
        factory.catalog(path)
        paths = None
    print(commit_proposals(path, message, paths))


def accept_kind(path, kind, message=""):
    """Commit one kind of the factory's proposals (the human decided: map, question or terminal)."""
    paths = factory.pending(path).get(kind, [])
    if not paths:
        return f"no {factory.kind_label(kind).lower()} wait to be accepted"
    if kind == "roles":
        factory.catalog(path)
        paths = paths + ["CATALOG.md"]
    message = message or f"accept proposed {factory.kind_label(kind).lower()}: " + ", ".join(
        proposal_names(kind, paths))
    return commit_proposals(path, message, paths)


def commit_proposals(path, message, paths):
    if not re.match(r"^\S+ \w+(\(.+\))?: ", message):
        message = "♻️ refactor: " + message
    factory.commit(path, message, files=paths)
    settle_catalog(path)
    show_decision(f"factory proposals accepted: {message}")
    return f"accepted: {message}"


def reject_kind(path, kind):
    """Set one kind of the factory's proposals aside (git stash, so nothing is lost)."""
    only = factory.pending(path).get(kind, [])
    if not only:
        return f"no {factory.kind_label(kind).lower()} wait to be rejected"
    factory.git(path, "stash", "push", "-u", "-m", f"horchestra: rejected proposals {tasks.stamp()}", "--", *only)
    settle_catalog(path)
    return f"rejected {', '.join(only)}; kept in `git -C {path} stash list`"


def factory_reject(args, path):
    if not factory.dirty(path):
        print("nothing to reject")
        return
    only = [os.path.relpath(os.path.abspath(os.path.join(path, p)), path) if not os.path.isabs(p)
            else os.path.relpath(p, path) for p in (args.paths or [])]
    if any(p.startswith("..") for p in only):
        raise TeamError("reject takes paths inside the factory")
    if args.kind:
        print(reject_kind(path, args.kind))
        left = factory.dirty(path)
        if left:
            print(f"still pending:\n{left}")
        return
    factory.git(path, "stash", "push", "-u", "-m", f"horchestra: rejected proposals {tasks.stamp()}",
                *(["--"] + only if only else []))
    settle_catalog(path)
    left = factory.dirty(path)
    print(f"rejected {', '.join(only) if only else 'all proposals'}; kept in `git -C {path} stash list`"
          + (f"; still pending:\n{left}" if left else ""))


def proposal_names(kind, paths):
    """Short names for a commit message: roles and skills by folder, rule files by name."""
    names = []
    for rel in paths:
        parts = rel.split("/")
        name = parts[1] if kind == "roles" and len(parts) > 2 else parts[-1]
        if rel != "CATALOG.md" and name not in names:
            names.append(name)
    return names


def settle_catalog(path):
    """Keep CATALOG.md in step with the roles that are committed, as Horchestra's bookkeeping.

    It lists every role folder present, so once no role is pending it must
    match what was decided; then it is committed, leaving no stray change
    that would hold the retro open.
    """
    if factory.pending(path).get("roles"):
        return
    factory.catalog(path)
    factory.commit(path, "📝 docs: catalog follows the accepted roles", files=["CATALOG.md"])


def factory_upgrade(args, path):
    """Move a member to the factory's current role; what the project changed or added stays."""
    space, _ = resolve_space(args.file)
    entry = space.entry(args.role)
    if not entry or not entry.get("factory"):
        raise TeamError(f"{args.role} was not hired from the factory")
    state = active_cycle(space) if cycles_on(space.team) else None
    if state and state["phase"] in ("implement", "verify"):
        raise TeamError(f"cycle {state['id']:03d} is in {state['phase']}: upgrade between cycles, "
                        "so a cycle runs on the versions it started with")
    name = entry["factory"].partition("@")[0]
    dest = os.path.join(roles.roles_root(space.root), entry["role"])
    before = factory.read_marker(dest).get("card") or {}
    kind = entry.get("kind") or space.team.get("default_kind", "claude")
    with factory.undo_on_error(dest):
        card, ver, notes = factory.install_role(path, name, dest, chosen_skills=entry.get("factory_skills"))
        factory.apply_card(entry, card, before)
        if card.get("model") != before.get("model"):
            own = entry.get("args") or []
            if own == (["--model", before["model"]] if before.get("model") else []):
                entry["args"] = ["--model", card["model"]] if card.get("model") else []
            else:
                notes.append(f"the card's model is now {card.get('model') or 'not set'}; this project's args stay {own}")
        if card.get("kind") and card["kind"] != kind:
            notes.append(f"the card's kind is now {card['kind']}; fire and re-hire {entry['role']} to change it")
        entry["factory"] = f"{name}@{ver}"
        validate_entry(space.team, entry, space.root, f"upgrade {entry['role']}")
        load_profile(space, entry)  # a card that clashes with this team fails before anything is saved
        save(space.team_file, space.team)
    factory_use(space, entry["role"], entry["factory"])
    for note in notes:
        print(f"note: {note}")
    how = f"`horchestra-team respawn {entry['role']}`" if kind == "claude" else f"firing and re-hiring {entry['role']}"
    print(f"{entry['role']} now uses {name}@{ver}; {how} applies it")


def auto_advance(space, me, state):
    """Leave implement or verify on its own once the gate is met and needs no human."""
    if not cycles.auto_next(state) or cycles.missing(space.root, state, member_roles(space)):
        return False
    try:
        cycle_transition(space, me, state)
    except CycleMoved:
        return False  # another command moved it first
    return True


# ---- retros -------------------------------------------------------------


def retro_every(team):
    """Hours between retros (team.toml `retro_every_hours`, default 4)."""
    value = team.get("retro_every_hours", retros.EVERY_HOURS)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 \
        else retros.EVERY_HOURS


def retro_rel(space, state):
    return os.path.relpath(retros.doc_path(space.root, state), space.root)


def cycle_ids(numbers):
    return ", ".join(f"{n:03d}" for n in numbers)


def retro_line(space):
    """The flow line for retros: the open one, or how many cycles wait and whether one is due."""
    try:
        current = retros.active(space.root)
        if current:
            todo = retros.missing(space.root, current, factory_problems())
            gate = ("needs: " + "; ".join(todo)) if todo else "ready: `horchestra-team retro close`"
            return (f"retro {current['id']:03d} open over cycles {cycle_ids(current['cycles'])}; {gate}; "
                    f"doc: {retro_rel(space, current)}")
        every = retro_every(space.team)
        waiting, hours, due = retros.due(space.root, every)
    except (retros.RetroError, cycles.CycleError) as exc:
        raise TeamError(str(exc)) from exc
    if not waiting:
        return "retro: no closed cycle waits for one"
    line = (f"retro: {len(waiting)} closed cycle{'s' * (len(waiting) != 1)} wait{'s' * (len(waiting) == 1)} "
            f"({cycle_ids(c['id'] for c in waiting)}); {hours:.1f}h on the clock, one every {every:g}h")
    if due:
        return line + " -> offer the retro now (yes: `horchestra-team retro start`)"
    return line + "; not due yet (start it sooner only when the human asks)"


# ---- explorations -------------------------------------------------------------

def open_exploration(space, number):
    try:
        return explore.pick(space.root, number, working=True)
    except explore.ExploreError as exc:
        raise TeamError(str(exc)) from exc


def explore_rel(space, state):
    return os.path.relpath(explore.doc_path(space.root, state), space.root)


def explore_for_task(space, role, number, cycle):
    """The open exploration `number`, once `role` is free to work on it."""
    state = open_exploration(space, number)
    if cycle is not None:
        busy = [s["n"] for s in cycle["subtasks"] if s["owner"].lower() == role.lower()
                and s["status"] not in ("done", "verified")]
        if busy:
            raise TeamError(f"{role} owns open subtask{'s' * (len(busy) > 1)} "
                            f"{', '.join(str(n) for n in busy)} of cycle {cycle['id']:03d}; explore with a "
                            "member that has no open cycle work, or hire one (`hire ROLE --explore N`)")
    return state


def refuse_while_exploring(space, role):
    """A member works in one mode at a time: its exploration tasks end before cycle work starts."""
    busy = [t for t in load_tasks(space)["tasks"] if t.get("role", "").lower() == role.lower()
            and t.get("explore") and t["state"] in tasks.ACTIVE]
    if busy:
        raise TeamError(f"{role} is exploring (" + ", ".join(
            f"task #{t['id']}, exploration {t['explore']:03d}" for t in busy)
            + "); let it finish or `horchestra-team cancel` that first")


def explore_task_extra(space, state):
    scratch = os.path.relpath(explore.scratch_path(space.root, state), space.root) + "/"
    return {"explore": state["id"], "scratch": scratch}


def explore_note_task(space, number, task):
    try:
        with explore.editing(space.root, number) as st:
            st["tasks"].append(task["id"])
    except explore.ExploreError as exc:
        raise TeamError(str(exc)) from exc


def explore_lines(space):
    """The flow lines for explorations: one per open exploration."""
    try:
        found = explore.open_ones(space.root)
    except explore.ExploreError as exc:
        raise TeamError(str(exc)) from exc
    return [explore.summary(s) + f" (exploratory, nothing decided); doc: {explore_rel(space, s)}" for s in found]


def cmd_explore(args):
    action = args.action or "show"
    space, me = resolve_space(args.file, read_only=action == "show")
    try:
        _explore(space, me, action, args)
    except explore.ExploreError as exc:
        raise TeamError(str(exc)) from exc


def _explore(space, me, action, args):
    if action in ("finding", "drop"):
        args.n, rest = parse_task_args(args.text or [])
        args.text = rest.split()
    if action == "show":
        rows = ([explore.pick(space.root, args.n, open_only=False)] if args.n is not None
                else explore.open_ones(space.root))
        if not rows:
            print("no open exploration (`horchestra-team explore start \"<title>\"`)")
            return
        for state in rows:
            print(explore.summary(state) + f" · {explore_rel(space, state)}")
            for f in state["findings"]:
                print("  " + explore.finding_line(f).lstrip("- ").replace("**", ""))
        return
    if action == "finding":
        if not args.text:
            raise TeamError("say what the finding is: `explore finding [N] \"<claim>\" --evidence \"...\"`")
        state = explore.pick(space.root, args.n, working=True)
        by = caller_role(space, me) or "human"
        with explore.editing(space.root, state["id"]) as state:
            n = explore.add_finding(state, " ".join(args.text), args.evidence, by)
        print(f"exploration {state['id']:03d}: recorded F{n} (unconfirmed)")
        if by != ORCHESTRATOR:
            tell_orchestrator(space, me, f"[horchestra] {by} recorded finding F{n} in exploration "
                                         f"{state['id']:03d}: {' '.join(args.text)}")
        return
    refuse_members(space, me, f"`explore {action}`")
    if action == "start":
        state = explore.start(space.root, " ".join(args.text))
        if worktree.is_repo(space.root):
            worktree.exclude(space.root)  # lock files stay out of `git status`
        doc = explore_rel(space, state)
        print(f"exploration {state['id']:03d} started: {doc}")
        scratch = os.path.relpath(explore.scratch_path(space.root, state), space.root) + "/"
        guide = "[horchestra] " + EXPLORE_GUIDE.format(n=state["id"], title=state["title"], doc=doc,
                                                       scratch=scratch)
        orch = space.pane(ORCHESTRATOR)
        if orch and orch.get("agent") and orch.get("pane_id") != me.get("pane_id"):
            prompt(orch["pane_id"], guide)
        else:
            print(guide)
    elif action == "drop":
        state = explore.pick(space.root, args.n, working=True)
        if args.finding is None:
            raise TeamError("say which finding: `explore drop [N] --finding F \"<why>\"`")
        with explore.editing(space.root, state["id"]) as state:
            explore.drop_finding(state, args.finding, " ".join(args.text))
        print(f"exploration {state['id']:03d}: F{args.finding} dropped")
    elif action == "handoff":
        state = explore.pick(space.root, args.n, open_only=False, working=args.n is None)
        if explore.stage(state) in ("handed off", "in cycle"):
            raise TeamError(f"exploration {state['id']:03d} is already {explore.stage(state)}")
        refuse_open_explore_tasks(space, state)
        with explore.editing(space.root, state["id"]):
            pass  # writes the sections an older findings.md does not have yet
        with explore.editing(space.root, state["id"]) as state:
            todo = explore.missing(space.root, state)
            if todo:
                raise TeamError(f"exploration {state['id']:03d} cannot be handed off yet: " + "; ".join(todo)
                                + f" ({explore_rel(space, state)})")
            explore.hand_off(state)
        n = state["id"]
        line = (f"exploration {n:03d} handed off: {explore_rel(space, state)}. Nothing in it is final until a "
                f"cycle has checked it: ask the human which findings to take, then `horchestra-team cycle start "
                f"\"<title>\" --from-explore {n} [--findings 1,3]`")
        print(line)
        tell_orchestrator(space, me, f"[horchestra] {line}")
    elif action == "resume":
        state = explore.pick(space.root, args.n, open_only=False)
        with explore.editing(space.root, state["id"]) as state:
            explore.resume(state)
        print(f"exploration {state['id']:03d} is exploring again; it needs a new handoff before a cycle")
    elif action == "close":
        state = explore.pick(space.root, args.n)
        refuse_open_explore_tasks(space, state)
        with explore.editing(space.root, state["id"]) as state:
            explore.close(state)
        live = [f for f in state["findings"] if not f.get("dropped")]
        print(f"exploration {state['id']:03d} closed: {explore_rel(space, state)}")
        if live and not state["cycles"]:
            print(f"its {len(live)} finding{'s' * (len(live) != 1)} stay unconfirmed; `horchestra-team explore "
                  f"handoff {state['id']}` can still hand them to a cycle")


def refuse_open_explore_tasks(space, state):
    still = [t["id"] for t in load_tasks(space)["tasks"]
             if t.get("explore") == state["id"] and t["state"] in tasks.ACTIVE]
    if still:
        raise TeamError(f"exploration {state['id']:03d} still has open tasks "
                        + ", ".join(f"#{t}" for t in still) + " (`done`, `blocked` or `cancel` them first)")


def close_explored(space, cycle):
    """A closed cycle closes the exploration it came from; says which findings it did not take."""
    seed = cycle.get("seed")
    if not seed:
        return
    try:
        with explore.editing(space.root, seed["explore"]) as state:
            if explore.stage(state) != "in cycle" or cycle["id"] not in explore.current_cycles(state):
                return
            explore.close(state, f"closed by cycle {cycle['id']:03d}")
    except explore.ExploreError as exc:
        print(f"note: {exc}")
        return
    taken = {n for c in state["cycles"] for n in c["findings"]}
    left = [f"F{f['n']}" for f in state["findings"] if not f.get("dropped") and f["n"] not in taken]
    print(f"exploration {state['id']:03d} closed with it"
          + (f"; never taken into a cycle: {', '.join(left)}" if left else ""))


def cmd_retro(args):
    action = args.action or "show"
    space, me = resolve_space(args.file, read_only=action == "show")
    if not cycles_on(space.team):
        raise TeamError("retros run over cycles, and cycles are off for this team; use `slash retro`")
    try:
        _retro(space, me, action, args)
    except (retros.RetroError, cycles.CycleError) as exc:
        raise TeamError(str(exc)) from exc


def _retro(space, me, action, args):
    if action == "show":
        print(retro_line(space))
        state = retros.active(space.root) or retros.latest(space.root)
        if state:
            print(f"  last: retro {state['id']:03d} over cycles {cycle_ids(state['cycles'])} · "
                  + (f"closed {state['closed']}" if state.get("closed") else "open") + f" · {retro_rel(space, state)}")
        return
    if action == "sessions":
        state = retros.active(space.root) or retros.latest(space.root)
        if state is None:
            raise TeamError("no retro yet (`horchestra-team retro start`)")
        for n in state["cycles"]:
            c = cycles.load(space.root, n)
            print(f"cycle {n:03d} \"{c['title']}\"")
            print_sessions(space, c)
        return
    if action == "decide":
        decide_answered(space, args.answered)
        return
    refuse_members(space, me, f"`retro {action}`")
    if action == "ask":
        ask_decisions(space)
        return
    if action == "start":
        require_orchestrator_kit(space, "starting a retro")
        state = retros.start(space.root)
        if worktree.is_repo(space.root):
            worktree.exclude(space.root)  # lock files stay out of `git status`
        space.team["orchestrator"]["last_retro"] = tasks.stamp()
        save(space.team_file, space.team)
        doc = retro_rel(space, state)
        print(f"retro {state['id']:03d} started over cycles {cycle_ids(state['cycles'])}: {doc}")
        guide = "[horchestra] " + RETRO_GUIDE.format(cycles=cycle_ids(state["cycles"]), doc=doc)
        orch = space.pane(ORCHESTRATOR)
        if not orch or not orch.get("agent"):
            print(guide)
            return
        if orch.get("pane_id") != me.get("pane_id"):
            prompt(orch["pane_id"], guide)
        else:
            print(guide)
        prompt(orch["pane_id"], f"/retro cycles {cycle_ids(state['cycles'])}: read each plan.md and "
                                "verification log, `horchestra-team tasks --all` and the conversations listed by "
                                f"`horchestra-team retro sessions`; write {doc}.")
    elif action == "close":
        state = retros.active(space.root)
        if state is None:
            raise TeamError("no open retro")
        todo = retros.missing(space.root, state, factory_problems())
        if todo:
            raise TeamError(f"retro {state['id']:03d} cannot close yet: " + "; ".join(todo))
        state = retros.close(space.root, state)
        print(f"retro {state['id']:03d} closed: cycles {cycle_ids(state['cycles'])} covered")
        released = 0
        for n in state["cycles"]:
            c = cycles.load(space.root, n)
            if args.keep_transcripts:
                hold_transcripts(space, c)  # the final versions
            elif release_transcripts(space, c):
                released += 1
        if args.keep_transcripts:
            print("kept the transcript copies in " + os.path.dirname(held_dir(space, cycles.load(space.root, state["cycles"][0]))))
        elif released:
            print("released the transcript copies held for the retro")


def member_dir(space, role):
    """Where a member works: its worktree, its cwd, or the project root."""
    member = space.entry(role) or {}
    if member.get("worktree"):
        return worktree.path_for(space.root, role)
    return os.path.join(space.root, member.get("cwd") or "")


def print_sessions(space, state):
    rows = state.get("sessions") or []
    if not rows:
        print(f"cycle {state['id']:03d}: no conversations recorded yet")
    for r in rows:
        held = os.path.join(held_dir(space, state), f"{r['role']}-{r['session']}")
        files = transcript_files(r["kind"], r["session"])
        where = held if os.path.isdir(held) else (files[0] if files else "not found on disk")
        ended = f", ended {r['ended']}" if r.get("ended") else ""
        print(f"{r['role']:<14}{r['kind']:<8}{r['session']}  ({r['first_seen']} to {r['last_seen']}{ended})")
        print(f"{'':<22}{where}")


def approve_gate(space, me, state, route):
    """Record the human's approval of the pending amendment or the current gate."""
    pending = cycles.pending_amendment(state)
    if pending:
        def ok_amend(st):
            cycles.pending_amendment(st)["approved"] = cycles.stamp()
            cycles.log(st, f"amendment A{pending['n']} approved via {route}")
        cycle_edit(space, ok_amend)
        print(f"amendment A{pending['n']} approved; change the subtasks with --amendment {pending['n']}")
        show_decision(f"{os.path.basename(space.root)}, cycle {state['id']:03d}: amendment A{pending['n']} approved via {route}")
        tell_orchestrator(space, me, f"[horchestra] the human approved amendment A{pending['n']} of cycle "
                                     f"{state['id']:03d}; change the subtasks with --amendment {pending['n']}.")
        return
    gate = check_gate(space, state)
    cycle_transition(space, me, state, route=route)
    print(f"approved {gate}")
    show_decision(f"{os.path.basename(space.root)}, cycle {state['id']:03d}: {state['phase']} approved via {route}")


def show_decision(what):
    """Show a decision recorded as the human's, so that one they did not make is seen."""
    hc.call_quiet("notification", "show", "Horchestra", "--body", what[:300])


def check_gate(space, state):
    """What the human approves now; raises when there is nothing, or it is not ready."""
    gate = cycles.human_gate(state)
    if not gate:
        raise TeamError(f"nothing to approve: the {state['phase']} phase of this "
                        f"{cycles.size(state)} cycle has no human gate")
    todo = cycles.missing(space.root, state, member_roles(space))
    if todo:
        raise TeamError(f"not ready to approve {gate}: " + "; ".join(todo))
    return gate


def gate_hook_loaded(space):
    """Whether the orchestrator was launched with the hook that notices an answered gate question.

    Its settings file is written at each launch, so it tells what the running
    session has: none for one started by hand, an old one until a respawn.
    """
    try:
        with open(roles.settings_path(STATE_DIR, space.agent_name(ORCHESTRATOR))) as fh:
            return GATE_COMMAND in json.dumps(json.load(fh), ensure_ascii=False)
    except (OSError, ValueError):
        return False


def ask_gate(space):
    """Print the question that lets the human approve by answering it."""
    if space.team["orchestrator"].get("kind", "claude") != "claude":
        raise TeamError("only a Claude orchestrator can ask for an approval: use the map or Herdr's action")
    if not gate_hook_loaded(space):
        raise TeamError("this orchestrator session lacks the hook that notices the answer, so a question would "
                        "not open the gate: ask the human to press y twice in the agent map, or to have you "
                        "respawned first (`horchestra-team respawn orchestrator`)")
    state = active_cycle(space)
    if state is None:
        raise TeamError("no open cycle")
    if not cycles.pending_amendment(state):
        check_gate(space, state)
    print("Summarise in chat what the human approves (goal, decisions, subtasks, or the results): on the phone "
          f"they cannot open plan.md. Then call {gate_question.TOOL} with exactly this input, nothing added:\n"
          + json.dumps(gate_question.tool_input(gate_question.question(space.root, state)),
                       indent=2, ensure_ascii=False))


def start_answer_worker(tool_use_id, file, command=None):
    import subprocess
    argv = [os.path.join(PLUGIN_ROOT, "bin", "horchestra-team")] + (["--file", file] if file else [])
    subprocess.Popen([sys.executable] + argv + (command or ["cycle", "approve", "--answered", tool_use_id]),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def gate_hook(stdin, args):
    """PostToolUse hook: the human answered a question; when it is a gate's, have the answer recorded."""
    try:
        payload = json.load(stdin)
        text = gate_question.gate_text(payload["tool_input"])
        call = str(payload["tool_use_id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    if not text:
        if gate_question.decision_texts(payload["tool_input"]):
            start_answer_worker(call, args.file, ["retro", "decide", "--answered", call])
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
                  "[horchestra] The answers are being checked. End your turn: Horchestra tells you what was decided."}}))
        return  # some other question
    start_answer_worker(call, args.file)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
          "[horchestra] The answer is being checked. End your turn: Horchestra tells you whether the gate opened."}}))


def factory_read(rel):
    """A factory file's fingerprint for a decision question ("gone" once deleted)."""
    try:
        with open(os.path.join(factory.root(), rel), "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return "gone"


def ask_decisions(space):
    """Print the question with which the human decides the retro's proposals, e.g. in the Claude app."""
    if space.team["orchestrator"].get("kind", "claude") != "claude":
        raise TeamError("only a Claude orchestrator can ask: the human decides in the agent map (`m`)")
    if not gate_hook_loaded(space):
        raise TeamError("this orchestrator session lacks the hook that notices the answer: ask the human to "
                        "decide in the agent map (`m`), or to have you respawned first")
    blocks = board.decisions(space.root)
    if not blocks:
        raise TeamError("nothing waits for the human to decide")
    print("Summarise in chat what each proposal is and why (on the phone the human cannot open the files). "
          f"Then call {gate_question.TOOL} with exactly this input, nothing added:\n"
          + json.dumps(gate_question.decisions_input(blocks, factory_read), indent=2, ensure_ascii=False))


def decide_answered(space, call):
    """Apply the human's answers to a decision question, read from the orchestrator's transcript."""
    orch = space.pane(ORCHESTRATOR) or {}
    session = str((orch.get("agent_session") or {}).get("value") or "")
    try:
        blocks = board.decisions(space.root)
        expected = gate_question.decisions_input(blocks, factory_read)
        deadline, answers = time.monotonic() + ANSWER_WAIT, None
        while answers is None:
            path = activity.locate("claude", session)
            answers = gate_question.recorded_decisions(path, call, expected) if path else None
            if answers is None:
                if time.monotonic() > deadline:
                    raise TeamError("the answer is not in the orchestrator's transcript")
                time.sleep(0.2)
        done = []
        for block, q in zip(blocks, expected["questions"]):
            picked, (yes, no) = answers.get(q["question"]), gate_question.choices(block)
            if picked not in (yes, no):
                done.append(f"{block['label']}: not decided" + (" (a note was added: settle it, then ask again)"
                                                               if picked is None else ""))
                continue
            done.append(f"{block['label']}: " + apply_decision(space, block, picked == yes))
        report = "[horchestra] decisions: " + "; ".join(done)
    except (TeamError, gate_question.GateQuestionError, factory.FactoryError, friction.FrictionError) as exc:
        report = f"[horchestra] nothing decided: {exc}. Run `horchestra-team retro ask` and ask again."
    if orch.get("agent"):
        prompt(orch["pane_id"], report)
    print(report)


def apply_decision(space, block, accept):
    """Carry out one block's decision; the human's answer was checked before this runs."""
    if block["key"] == "horchestra":
        changed = decide_friction([int(n.lstrip("#")) for n in block["names"]], accept)
        return ("sent on " if accept else "dropped ") + (", ".join(f"#{r['id']}" for r in changed) or "nothing")
    if accept:
        return accept_kind(factory.root(), block["key"])
    return reject_kind(factory.root(), block["key"])


def recorded_approvals(space):
    """One line on what the open cycle has recorded as approved, for a note about a shut gate."""
    state = active_cycle(space)
    if state is None:
        return "No cycle is open."
    done = [f"{a['phase']} via {a['route']}" for a in state["approvals"]]
    done += [f"amendment A{a['n']}" for a in state["amendments"] if a.get("approved")]
    return f"Recorded approvals of this cycle: {', '.join(done) or 'none'}."


def approve_answered(space, call):
    """Approve from the orchestrator's transcript: the recorded answer to question `call`."""
    orch = space.pane(ORCHESTRATOR) or {}
    session = str((orch.get("agent_session") or {}).get("value") or "")
    try:
        deadline, answer = time.monotonic() + ANSWER_WAIT, None
        while answer is None:
            path = activity.locate("claude", session)
            answer = gate_question.recorded_answer(path, call) if path else None
            if answer is None:
                if time.monotonic() > deadline:
                    raise TeamError("the answer is not in the orchestrator's transcript")
                time.sleep(0.2)
        text, picked = answer
        if picked != gate_question.APPROVE:
            raise TeamError(f"the human picked \"{picked}\"; they did not pick Approve, so ask what should change"
                            if picked else "the human did not pick Approve; ask what should change")
        state = active_cycle(space)
        if state is None:
            raise TeamError("no open cycle")
        if text != gate_question.question(space.root, state):
            raise TeamError("the cycle changed since the question was written; run "
                            "`horchestra-team cycle ask` and ask again")
        # No pane of its own: what follows is sent to the orchestrator.
        approve_gate(space, {}, state, "question")
    except (TeamError, gate_question.GateQuestionError, cycles.CycleError) as exc:
        if orch.get("agent"):
            prompt(orch["pane_id"], f"[horchestra] gate still shut: {exc}. {recorded_approvals(space)}")
        raise TeamError(f"not approved: {exc}") from exc


def cmd_cycle(args):
    if getattr(args, "via_question", False):
        return gate_hook(sys.stdin, args)
    if getattr(args, "via_key", False) and os.environ.get("HERDR_PLUGIN_ID"):
        # Herdr's approve key has no terminal: report a refusal as a notification.
        import contextlib
        import io
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                _cycle(args)
        except TeamError as exc:
            hc.call_quiet("notification", "show", "Horchestra: not approved", "--body", str(exc)[:300])
            raise
        print(out.getvalue(), end="")  # the approval itself is shown by approve_gate
        return
    _cycle(args)


def _cycle(args):
    action = args.action or "show"
    space, me = resolve_space(args.file, read_only=action == "show")
    if not cycles_on(space.team):
        raise TeamError("cycles are off for this team (`cycles = false` in team.toml)")
    if action == "show":
        print_cycle(space, active_cycle(space) or cycles.latest(space.root))
        return
    if action == "start":
        refuse_members(space, me, "starting a cycle")
        require_orchestrator_kit(space, "starting a cycle")
        seed, size = None, args.size or "light"
        if getattr(args, "from_explore", None) is not None:
            if args.size == "light":
                raise TeamError("a cycle from an exploration is full: the human approves the alignment "
                                "and accepts the results; drop --size light")
            size = "full"
            try:
                source = explore.pick(space.root, args.from_explore, open_only=False)
                wanted = [int(n.strip().lstrip("Ff")) for n in (args.findings or "").split(",") if n.strip()]
                picked = explore.chosen(source, wanted)
                if not source.get("handed_off"):
                    raise TeamError(f"exploration {source['id']:03d} is not handed off yet: write its Handoff "
                                    f"section, then `horchestra-team explore handoff {source['id']}`")
            except ValueError:
                raise TeamError(f"--findings takes numbers, e.g. 1,3 (got {args.findings!r})") from None
            except explore.ExploreError as exc:
                raise TeamError(str(exc)) from exc
            seed = {"explore": source["id"], "title": source["title"], "doc": explore_rel(space, source),
                    "findings": [{k: f[k] for k in ("n", "text", "evidence")} for f in picked]}
        elif getattr(args, "findings", None):
            raise TeamError("--findings goes with --from-explore N")
        try:
            state = cycles.start(space.root, " ".join(args.title), size=size, seed=seed)
        except cycles.CycleError as exc:
            raise TeamError(str(exc)) from exc
        if seed:
            with explore.editing(space.root, seed["explore"]) as src:
                src["closed"] = None  # a second cycle can take what the first one left
                src["cycles"].append({"cycle": state["id"], "round": src.get("round"), "findings": [f["n"] for f in seed["findings"]]})
                explore.log(src, f"cycle {state['id']:03d} started from "
                                 + ", ".join(f"F{f['n']}" for f in seed["findings"]))
        if worktree.is_repo(space.root):
            worktree.exclude(space.root)  # lock files stay out of `git status`
        record_cycle_sessions(space)
        if claude_cleanup_days() < 60:
            print(f"note: Claude Code deletes transcripts after {claude_cleanup_days()} days "
                  "(cleanupPeriodDays); Horchestra copies this cycle's at each phase change, but "
                  "a phase longer than that can lose early conversations")
        print(f"cycle {state['id']:03d} ({state['size']}) started: {cycle_rel_plan(space, state)}")
        enter_phase(space, me, state)
    elif action in ("advance", "close"):
        refuse_members(space, me, f"`cycle {action}`")
        state = active_cycle(space)
        if state is None:
            raise TeamError("no open cycle")
        if action == "close" and state["phase"] != "verify":
            raise TeamError(f"a cycle closes after verify (it is in {state['phase']})")
        todo = cycles.missing(space.root, state, member_roles(space))
        if todo:
            raise TeamError(f"cycle {state['id']:03d} cannot leave {state['phase']} yet: " + "; ".join(todo))
        if cycles.human_gate(state):
            raise TeamError(f"leaving {state['phase']} needs the human to approve "
                            f"{cycles.human_gate(state)}: {APPROVE_HOW}")
        cycle_transition(space, me, state)
    elif action == "sessions":
        state = active_cycle(space) or cycles.latest(space.root)
        if state is None:
            raise TeamError("no cycle yet")
        if state["phase"] != "closed":
            state = record_cycle_sessions(space) or state
        print_sessions(space, state)
    elif action == "approve" and args.answered:
        approve_answered(space, args.answered)
    elif action == "approve":
        via_key = getattr(args, "via_key", False)
        if via_key and not os.environ.get("HERDR_PLUGIN_ID"):
            raise TeamError("--via-key is for Herdr's approve key, not for typing")
        if not human.is_human(me.get("pane_id"), by_key=via_key):
            raise TeamError("only the human approves: " + APPROVE_HOW)
        if via_key:
            os.environ["HORCHESTRA_APPROVE_ROUTE"] = "key"
        state = active_cycle(space)
        if state is None:
            raise TeamError("no open cycle")
        approve_gate(space, me, state, os.environ.get("HORCHESTRA_APPROVE_ROUTE", "terminal"))
    elif action == "ask":
        refuse_members(space, me, "asking for an approval")
        ask_gate(space)
    elif action == "subtask":
        refuse_members(space, me, "editing subtasks")
        if args.owner and args.owner not in member_roles(space):
            raise TeamError(f"{args.owner} is not a member (hire it first, or pick another owner)")
        needs = parse_needs(args.needs)
        files = cycles.parse_files(args.files) if args.files is not None else None
        if args.op == "add":
            if not (args.owner and args.deliverable and args.check):
                raise TeamError("`cycle subtask add` needs --owner, --deliverable and --check")
            state, n = cycle_edit(space, lambda st: cycles.add_subtask(
                st, args.owner, args.deliverable, args.check, needs or (), args.amendment, args.check_cmd,
                files or ()))
            print(f"subtask {n} added ({args.owner}, proposed)")
            args.n = n
        elif args.n is None:
            raise TeamError(f"`cycle subtask {args.op}` needs the subtask number")
        elif args.op == "edit":
            cycle_edit(space, lambda st: cycles.edit_subtask(st, args.n, args.owner, args.deliverable,
                                                             args.check, needs, args.amendment, args.check_cmd,
                                                             files))
            print(f"subtask {args.n} changed (back to proposed: its owner agrees again)")
        else:
            cycle_edit(space, lambda st: cycles.remove_subtask(st, args.n))
            print(f"subtask {args.n} removed")
        if args.op != "rm":
            for note in check_command_notes(space, args.n):
                print(note)
            for a, b, path in cycles.file_conflicts(active_cycle(space)["subtasks"]):
                print(f"note: subtasks {a} and {b} both write {path}; split it, or let one need the other")
    elif action == "review":
        refuse_members(space, me, "recording the plan review")
        answers = {key: getattr(args, key) for key, _ in cycles.REVIEW}
        state, _ = cycle_edit(space, lambda st: cycles.review(st, answers, args.by or "a fresh subagent"))
        print(f"plan review recorded for subtasks {', '.join(str(s['n']) for s in state['subtasks'])}; commit "
              "plan.md and the cycle's JSON before asking for the approval")
    elif action == "propose":
        refuse_members(space, me, "`cycle propose`")
        state = active_cycle(space)
        if state is None:
            raise TeamError("no open cycle")
        asked = []
        for s in state["subtasks"]:
            if s["status"] != "proposed":
                continue
            pane = space.pane(s["owner"])
            if not pane or not pane.get("agent"):
                print(f"subtask {s['n']}: {s['owner']} has no running agent; not asked")
                continue
            needs = f" It needs subtask(s) {', '.join(map(str, s['needs']))} first." if s.get("needs") else ""
            needs += f" It may write only: {', '.join(s['files'])}." if s.get("files") else ""
            prompt(pane["pane_id"], (
                f"[horchestra] cycle {state['id']:03d} \"{state['title']}\", subtask {s['n']} is proposed for you. "
                f"Deliverable: {s['deliverable']}. Acceptance check: {s['check']}.{needs} "
                f"The plan is in {cycle_rel_plan(space, state)}. If you can deliver it and the check is one you "
                f"can make pass, run `horchestra-team cycle agree {s['n']}`; otherwise "
                f"`horchestra-team cycle counter {s['n']} \"<what to change and why>\"`. Do not start the work yet."))
            asked.append(f"{s['n']} ({s['owner']})")
        print("asked: " + (", ".join(asked) if asked else "nothing (no proposed subtasks)"))
    elif action in ("agree", "counter"):
        role = caller_role(space, me)
        why = " ".join(args.why or [])
        state, s = cycle_edit(space, lambda st: cycles.answer(st, args.n, role, action == "agree", why))
        print(f"subtask {args.n}: {s['status']}")
        note = (f"[horchestra] {role} agreed to subtask {args.n} of cycle {state['id']:03d}."
                if action == "agree" else
                f"[horchestra] {role} countered subtask {args.n} of cycle {state['id']:03d}: {s['counter']}. "
                f"Settle it, then `horchestra-team cycle subtask edit {args.n} ...` and `cycle propose`.")
        if action == "agree" and all(x["status"] == "agreed" for x in state["subtasks"]):
            note += (" All subtasks are agreed: commit the plan, then ask the human to approve it ("
                     + APPROVE_HOW + ").")
        tell_orchestrator(space, me, note)
    elif action in ("verify", "reopen"):
        refuse_members(space, me, f"`cycle {action}`")
        text = " ".join(args.text)
        if not text:
            raise TeamError(f"say {'what you checked' if action == 'verify' else 'why'}")
        fn = cycles.verify if action == "verify" else cycles.reopen
        current = active_cycle(space)
        sub = cycles.subtask(current, args.n) if current else None
        if action == "verify" and sub and sub.get("check_cmd"):
            passed, output = cycles.run_check(sub["check_cmd"], space.root)
            if not passed:
                raise TeamError(f"subtask {args.n}'s check command fails in {space.root}, so it is not "
                                f"verified (reopen it?):\n$ {sub['check_cmd']}\n{output}")
            text += " · check passed"
        state, _ = cycle_edit(space, lambda st: fn(st, args.n, text))
        print(f"subtask {args.n} {'verified' if action == 'verify' else 'reopened'}")
        if action == "reopen":
            print(f"assign it again: `horchestra-team assign {cycles.subtask(state, args.n)['owner']} "
                  f"--subtask {args.n} \"<what to fix>\"`")
        elif all(x["status"] == "verified" for x in state["subtasks"]):
            if not auto_advance(space, me, state):
                print("all subtasks verified: ask the human to accept the results (" + APPROVE_HOW + ")")
    elif action == "amend":
        refuse_members(space, me, "`cycle amend`")
        state, n = cycle_edit(space, lambda st: cycles.amend(st, " ".join(args.text)))
        print(f"amendment A{n} recorded; it needs the human's approval: {APPROVE_HOW}")


# ---- tasks --------------------------------------------------------------


def load_tasks(space):
    try:
        return tasks.load(space.root)
    except tasks.TaskError as exc:
        raise TeamError(str(exc)) from exc


def open_task_lines(space):
    board = load_tasks(space)
    return [tasks.line(t) + ("" if t["state"] == "open" else f" [{t['state']}]")
            for t in board["tasks"] if t.get("state") in tasks.ACTIVE]


def caller_role(space, me):
    """The team role of the calling pane, or None (e.g. the human's shell)."""
    role = tokens_of(me).get(hc.TOKEN_ROLE)
    if not role or not me.get("pane_id"):
        return None
    pane = space.pane(role)
    return role if pane and pane.get("pane_id") == me["pane_id"] else None


def cmd_assign(args):
    """Give a member a numbered task and send it to them."""
    space, me = resolve_space(args.file)
    role = next((m["role"] for m in space.team["member"] if m["role"].lower() == args.role.lower()), None)
    if role is None:
        raise TeamError(f"{args.role} is not a member (see `horchestra-team status`)")
    target = space.pane(role)
    if not target or not target.get("agent"):
        raise TeamError(f"{role} has no running agent (`horchestra-team sync` starts it)")
    text, extra, cycle = " ".join(args.text or []), {}, None
    if cycles_on(space.team):
        cycle = active_cycle(space)
    if getattr(args, "subtask", None) is not None:
        if cycle is None:
            raise TeamError("no open cycle: --subtask needs one")
        refuse_while_exploring(space, role)
        try:
            sub = cycles.ready_to_assign(cycle, args.subtask, role)
        except cycles.CycleError as exc:
            raise TeamError(str(exc)) from exc
        if sub["status"] == "reopened" and not text:
            raise TeamError(f"subtask {sub['n']} was reopened: say what to fix, "
                            f"`horchestra-team assign {role} --subtask {sub['n']} \"<the fixes>\"`")
        text = (f"Cycle {cycle['id']:03d}, subtask {sub['n']}: {sub['deliverable']}. Acceptance check: "
                f"{sub['check']}." + (f" Write only: {', '.join(sub['files'])}; anything else goes through the "
                                      "orchestrator first." if sub.get("files") else "") + (f" {text}" if text else ""))
        extra = {"cycle": cycle["id"], "subtask": sub["n"]}
    elif getattr(args, "explore", None) is not None:
        state = explore_for_task(space, role, args.explore, cycle)
        extra = explore_task_extra(space, state)
    elif cycle is not None and not getattr(args, "adhoc", False):
        raise TeamError(f"cycle {cycle['id']:03d} is open ({cycle['phase']}): assign plan work with "
                        "--subtask N, or small unplanned work with --adhoc (listed in the retro)")
    if not text:
        raise TeamError("say what the task is")
    task = tasks.add(space.root, role, text, **extra)
    if extra.get("explore"):
        explore_note_task(space, extra["explore"], task)
    elif extra:
        _, status_before = cycle_edit(space, lambda st: cycles.assigned(st, extra["subtask"], task["id"]))
    elif cycle is not None:
        cycle_edit(space, lambda st: st["adhoc"].append({"task": task["id"], "role": role, "text": text}))
    try:
        sent = prompt(target["pane_id"], task_prompt(task))
    except hc.HerdrError as exc:
        tasks.close(space.root, task["id"], "cancelled", f"not delivered: {exc}")
        if extra.get("subtask"):
            with contextlib.suppress(cycles.CycleError), cycles.editing(space.root, extra["cycle"]) as st:
                cycles.unassigned(st, extra["subtask"], task["id"], status_before)
        raise TeamError(f"could not send task #{task['id']} to {role} (cancelled it): {exc}") from exc
    if me.get("pane_id"):
        try:
            hc.set_tokens(me["pane_id"], {hc.TOKEN_SIGNAL: hc.signal_value("msg", target["pane_id"])})
        except hc.HerdrError:
            pass
    print(f"task #{task['id']} assigned to {role}" + ("" if sent else held_note(role)))


def parse_task_args(words):
    """`[ID] text...` -> (id or None, text)."""
    if words and words[0].lstrip("#").isdigit():
        return int(words[0].lstrip("#")), " ".join(words[1:])
    return None, " ".join(words)


def cmd_finish(args):
    """`done` / `blocked`: close a task and tell the orchestrator."""
    state = args.command
    space, me = resolve_space(args.file)
    task_id, text = parse_task_args(args.text)
    text = " ".join(text.split())
    if not text:
        raise TeamError(f"give a one-line {'summary' if state == 'done' else 'reason'}")
    role = caller_role(space, me)
    board = load_tasks(space)
    if task_id is None:
        if role is None or role == ORCHESTRATOR:
            raise TeamError("give the task number, e.g. `horchestra-team done 3 \"...\"`")
        mine = tasks.open_for(board, role)
        if not mine:
            raise TeamError("you have no open task; tell the orchestrator with "
                            "`horchestra-team message orchestrator \"...\"`")
        if len(mine) > 1:
            listed = ", ".join(f"#{t['id']}" for t in mine)
            raise TeamError(f"you have several open tasks ({listed}); give the task number")
        task_id = mine[0]["id"]
    task = tasks.find(board, task_id)
    if task is None:
        raise TeamError(f"no task #{task_id} (see `horchestra-team tasks`)")
    if role != ORCHESTRATOR and (role or "").lower() != task["role"].lower():
        raise TeamError(f"task #{task_id} belongs to {task['role']}")
    if task["state"] not in tasks.ACTIVE:
        raise TeamError(f"task #{task_id} is already {task['state']}")
    evidence = " ".join((getattr(args, "evidence", None) or "").split())
    cycle = None
    if state == "done" and task.get("subtask"):
        try:
            sub = cycles.subtask(cycles.load(space.root, task["cycle"]), task["subtask"])
        except cycles.CycleError as exc:
            raise TeamError(str(exc)) from exc
        if sub.get("check_cmd"):
            where = member_dir(space, task["role"])
            passed, output = cycles.run_check(sub["check_cmd"], where)
            if not passed:
                raise TeamError(f"not done: the acceptance check fails in {where}\n$ {sub['check_cmd']}\n{output}\n"
                                "Fix it and run `done` again, or `blocked` if you cannot.")
            evidence = f"check passed: {sub['check_cmd']}" + (f"; {evidence}" if evidence else "")
        elif not evidence:
            raise TeamError(f"task #{task_id} is cycle work: add --evidence \"<files, test command and result>\"")
        try:
            with cycles.editing(space.root, task["cycle"]) as cycle:
                cycles.finished(cycle, task["subtask"], evidence)
        except cycles.CycleError as exc:
            raise TeamError(str(exc)) from exc
    if evidence:
        text = f"{text} (evidence: {evidence})"
    task = tasks.close(space.root, task_id, state, text)
    owner = space.pane(task["role"])
    if role and role != ORCHESTRATOR and owner:
        line = f"{state}: {text}"[:80]
        hc.set_tokens(owner["pane_id"], {hc.TOKEN_STATUS: line, hc.TOKEN_SIGNAL: hc.signal_value(
            "report" if state == "done" else "needs")}, clear=[hc.TOKEN_NEEDS])
        orch = space.pane(ORCHESTRATOR)
        if orch and orch.get("agent"):
            extra = (" If it says the subtask is infeasible, ask the human before you rescope or drop it."
                     if state == "blocked" and task.get("subtask") else "")
            prompt(orch["pane_id"], f"[horchestra] message from {role}: task #{task_id} {state}: {text}{extra}")
    print(f"task #{task_id} {state}")
    if cycle is not None:
        auto_advance(space, me, cycle)


def cmd_cancel(args):
    """Drop a task without it being done (orchestrator)."""
    space, _ = resolve_space(args.file)
    board = load_tasks(space)
    task = tasks.find(board, args.id)
    if task is None:
        raise TeamError(f"no task #{args.id}")
    if task["state"] not in tasks.ACTIVE:
        raise TeamError(f"task #{args.id} is already {task['state']}")
    tasks.close(space.root, args.id, "cancelled", " ".join(args.reason))
    if task.get("subtask"):
        with contextlib.suppress(cycles.CycleError), cycles.editing(space.root, task["cycle"]) as st:
            cycles.cancelled(st, task["subtask"], task["id"])
    print(f"task #{args.id} cancelled")


def cmd_tasks(args):
    """List tasks (open and blocked; --all for every task), or print one in full."""
    space, _ = resolve_space(args.file, read_only=True)
    board = load_tasks(space)
    if args.id is not None:
        task = tasks.find(board, args.id)
        if task is None:
            raise TeamError(f"no task #{args.id} (see `horchestra-team tasks --all`)")
        print(f"#{task['id']} {task.get('role', '?')} {task.get('state', '?')}\n{task.get('text', '')}"
              + (f"\n-> {task['summary']}" if task.get("summary") else ""))
        return
    shown = [t for t in board["tasks"] if args.all or t.get("state") in tasks.ACTIVE]
    if args.role:
        shown = [t for t in shown if t.get("role", "").lower() == args.role.lower()]
    if not shown:
        print("no open tasks" if not args.all else "no tasks yet")
        return
    for t in shown:
        extra = f"  -> {tasks.brief(t['summary'])}" if t.get("summary") else ""
        print(f"#{t['id']:<4}{t.get('role', '?'):<14}{t.get('state', '?'):<10}{tasks.brief(t.get('text', ''))}{extra}")
    if any(len(t.get("text", "")) > 100 or len(t.get("summary") or "") > 100 for t in shown):
        print("(cut to one line each; `horchestra-team tasks N` prints task N in full)")


# ---- idle-with-open-task notice (Herdr event hook) ----------------------

NUDGE_GRACE = 3.0  # seconds for a `done` run at the end of the turn to land
NUDGE_EVERY = 600  # at most one notice per task per this many seconds
IDLE_STATES = ("idle", "done")
# Claude Code's footer while a command the agent started in the background has not finished.
STILL_RUNNING = re.compile(r"\b(\d+ (?:shells?|background tasks?) still running)\b")
def event_pane_status(raw):
    """(pane_id, agent_status) from HERDR_PLUGIN_EVENT_JSON, or (None, None)."""
    try:
        doc = json.loads(raw or "{}")
    except ValueError:
        return None, None
    for part in (doc.get("data") if isinstance(doc, dict) else None, doc):
        if isinstance(part, dict) and isinstance(part.get("pane_id"), str):
            status = part.get("agent_status")
            return part["pane_id"], status if isinstance(status, str) else None
    return None, None


def team_of_pane(pane):
    """(Space, role) when `pane` is a registered team's member, else (None, None)."""
    role = tokens_of(pane).get(hc.TOKEN_ROLE)
    if not role or role == ORCHESTRATOR or not pane.get("workspace_id"):
        return None, None
    path = find_team_file(pane.get("foreground_cwd") or pane.get("cwd") or "")
    if not path or os.path.realpath(path) not in {os.path.realpath(t) for t in registered()}:
        return None, None
    space = Space(pane["workspace_id"], os.path.abspath(path), load(path))
    if not space.entry(role):
        return None, None
    mine = space.pane(role)
    if not mine or mine.get("pane_id") != pane.get("pane_id"):
        return None, None
    return space, role


def permission_file(pane_id):
    return os.path.join(STATE_DIR, "permissions", re.sub(r"[^A-Za-z0-9_-]", "_", pane_id) + ".txt")


def request_text(request, pane_id):
    """The request for the notice: whole when short, else its start and the file that holds all of it."""
    if len(request) <= PROMPT_CHARS:
        return request or "(see its pane)"
    path = permission_file(pane_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as fh:
        fh.write(request + "\n")
    os.replace(path + ".tmp", path)
    return f"{request[:PROMPT_CHARS]}… CUT SHORT, read all of it in {path}"


def blocked_notice(space, role, pane_id):
    """Tell the orchestrator that `role` waits on a permission prompt."""
    time.sleep(NUDGE_GRACE)
    pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {}
    if pane.get("agent_status") != "blocked":
        return
    found = permission_prompt(hc.read_text(pane_id, lines=PROMPT_CONTEXT + 10, source="detection"))
    orch = space.pane(ORCHESTRATOR)
    if not found or not orch or not orch.get("agent"):
        return
    request, options, _, unseen = found
    always = " (or `--always` to allow it for the rest of its conversation)" if _always_option(options) else ""
    if unseen:
        advice = (f"Not all of it can be seen ({unseen}), so `approve` refuses it: run `horchestra-team deny {role}` "
                  "and ask it to put the command in a script file you can read, or ask the human to answer in its pane.")
    else:
        advice = (f"If this is within {role}'s brief and safe, run `horchestra-team approve {role}`{always}; "
                  f"otherwise run `horchestra-team deny {role}` and message it why. Anything destructive, "
                  f"a push, or outside the project: ask the human with `horchestra-team report --needs-you`.")
    note = f"[horchestra] {role} is waiting for permission: {request_text(request, pane_id)}. {advice}"
    try:
        prompt(orch["pane_id"], note)
    except hc.HerdrError as exc:
        raise TeamError(f"could not tell the orchestrator that {role} waits for permission: {exc}") from exc
    print(f"told the orchestrator: {role} waits for permission")


def cmd_hook_status(_args):
    """Event hook: a member went idle with an open task, or waits for permission."""
    pane_id, status = event_pane_status(os.environ.get("HERDR_PLUGIN_EVENT_JSON"))
    if not pane_id or status not in (*IDLE_STATES, "blocked"):
        return
    if status == "blocked":
        pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {}
        space, role = team_of_pane(pane)
        if space:
            blocked_notice(space, role, pane_id)
        return
    pane = hc.call_quiet("pane", "get", pane_id)
    pane = (pane or {}).get("pane") or {}
    if tokens_of(pane).get(hc.TOKEN_ROLE) == ORCHESTRATOR:
        context_notice(pane)
        return
    space, role = team_of_pane(pane)
    if not space:
        return
    time.sleep(NUDGE_GRACE)
    pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane") or {}
    if pane.get("agent_status") not in IDLE_STATES or tokens_of(pane).get(hc.TOKEN_NEEDS):
        return  # back at work, or waiting on the human (who was already notified)
    stale = [t for t in tasks.open_for(load_tasks(space), role)
             if time.time() - (t.get("nudged") or 0) >= NUDGE_EVERY]
    orch = space.pane(ORCHESTRATOR)
    if not stale or not orch or not orch.get("agent"):
        return
    listed = "; ".join(f"#{t['id']} \"{t['text'][:80]}\"" for t in stale)
    first = stale[0]["id"]
    waiting = STILL_RUNNING.search(hc.read_text(pane_id, lines=15, source="detection"))
    note = (f"[horchestra] {role} went idle with open task(s): {listed}. "
            + (f"Its pane shows {waiting.group(1)}, so it may only be waiting for that: nothing to do unless "
               "it stays so. Otherwise read " if waiting else "Read ")
            + f"its output "
            f"(`herdr agent read {space.agent_name(role)} --lines 80`), then close the task with "
            f"`horchestra-team done {first} \"<summary>\"` (or `blocked {first} \"<why>\"`), or "
            f"message {role} if it is not finished.")
    try:
        prompt(orch["pane_id"], note)
    except hc.HerdrError as exc:
        raise TeamError(f"could not tell the orchestrator that {role} went idle: {exc}") from exc
    tasks.mark_nudged(space.root, {t["id"] for t in stale}, time.time())
    print(f"told the orchestrator: {role} idle with {', '.join('#' + str(t['id']) for t in stale)} open")


def cmd_status(args):
    space, _ = resolve_space(args.file)
    team = space.team
    sync(space, spawn=False, log=lambda _msg: None)  # records session ids
    rows = [(ORCHESTRATOR, team["orchestrator"].get("kind", "claude"), "")]
    rows += [(m["role"], m.get("kind") or team.get("default_kind", "claude"), m.get("reports_to", "")) for m in team["member"]]
    print(f"team file: {space.team_file}")
    board = load_tasks(space)
    name_w = max([26] + [len(space.agent_name(r)) + 2 for r, _, _ in rows])
    print(f"{'ROLE':<14}{'KIND':<9}{'AGENT':<{name_w}}{'PANE':<9}{'STATE':<9}{'REPORTS TO':<12}PROFILE / REPORTED")
    for role, kind, boss in rows:
        pane = space.pane(role) or {}
        name = space.agent_name(role) if pane.get("agent") else "-"
        state = pane.get("agent_status", "missing") if pane else "missing"
        member = space.entry(role) if role != ORCHESTRATOR else None
        profile = profile_line(space, member) if member else ""
        print(f"{role:<14}{kind:<9}{name:<{name_w}}{pane.get('pane_id', '-'):<9}{state:<9}{boss:<12}{profile}")
        reported = tokens_of(pane).get(hc.TOKEN_STATUS)
        if reported:
            flag = "NEEDS YOU: " if tokens_of(pane).get(hc.TOKEN_NEEDS) else ""
            print(f"{'':<14}↳ reported: {flag}{reported}")
        for key, _ in ONBOARDING:
            if member and member.get(key):
                print(f"{'':<14}↳ {key.replace('_', ' ')}: {member[key]}")
        for task in tasks.open_for(board, role, tasks.ACTIVE):
            print(f"{'':<14}↳ task #{task['id']} {task['state']}: {tasks.brief(task['text'])}"
                  + (f" ({task['summary']})" if task.get("summary") else ""))


def add_onboarding_flags(parser):
    parser.add_argument("--call-when", dest="call_when", help="when the orchestrator should bring this member in")
    parser.add_argument("--handoff", help="how the member receives work (task size, batching, review)")
    parser.add_argument("--reporting", help="when the member reports back (milestones, done only, ...)")


def cmd_onboard(args):
    """Record onboarding agreements for a member and tell it (orchestrator)."""
    space, _ = resolve_space(args.file)
    entry = next((m for m in space.team["member"] if m["role"].lower() == args.role.lower()), None)
    if entry is None:
        raise TeamError(f"{args.role} is not a member (hire or adopt it first)")
    changes = {key: getattr(args, key) for key, _ in ONBOARDING if getattr(args, key, None)}
    if not changes:
        agreed = [f"{label}: {entry[key]}" for key, label in ONBOARDING if entry.get(key)]
        print("\n".join(agreed) or f"no onboarding agreements for {entry['role']} yet")
        return
    entry.update(changes)
    validate_entry(space.team, entry, space.root, f"onboard {entry['role']}")
    save(space.team_file, space.team)
    role = entry["role"]
    kind = entry.get("kind") or space.team.get("default_kind", "claude")
    if kind == "claude":
        # Rewrite its agent file now, so a respawn or restart starts from it.
        member_args(space, entry, load_profile(space, entry))
    pane = space.pane(role)
    if pane and pane.get("agent"):
        lines = [f"- {label}: {entry[key]}" for key, label in ONBOARDING if entry.get(key)]
        prompt(pane["pane_id"], "[horchestra] Working agreement with the orchestrator, effective now:\n"
               + "\n".join(lines))
    print(f"onboarded {role}: " + ", ".join(sorted(changes)))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="horchestra-team", description="Manage this space's agent team (team.toml).")
    parser.add_argument("--file", help="path to team.toml (default: search upward from cwd)")
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="create team.toml if needed, start the orchestrator, open the map")
    up.add_argument("--no-map", action="store_true")
    up.add_argument("--kind", help="agent kind for the orchestrator (default: team.toml's, else claude)")
    up.set_defaults(func=cmd_up)

    sub.add_parser("init", help="register the calling agent as this space's orchestrator").set_defaults(func=cmd_init)
    sub.add_parser("scan", help="list running agents in this space that are not on the team").set_defaults(func=cmd_scan)
    sub.add_parser("sync", help="apply team.toml: start missing members, repair tags").set_defaults(func=cmd_sync)
    sub.add_parser("roles", help="list role profiles (.orchestra/roles) and who uses them").set_defaults(func=cmd_roles)
    reopen = sub.add_parser("reopen", help="recreate a closed space from team.toml, resuming every agent")
    reopen.add_argument("--label", help="space name (default: the project folder name)")
    reopen.set_defaults(func=cmd_reopen)
    resp = sub.add_parser("respawn", help="restart a Claude agent with its current profile, keeping its conversation")
    resp.add_argument("role", nargs="?")
    resp.add_argument("--all", action="store_true", help="every Claude member")
    resp.add_argument("--force", action="store_true", help="even if it is working")
    resp.set_defaults(func=cmd_respawn)
    sub.add_parser("status", help="show the team").set_defaults(func=cmd_status)
    memory = sub.add_parser("memory", help="show or choose claude-mem memory for the orchestrator")
    memory.add_argument("choice", nargs="?", choices=MEMORY_CHOICES)
    memory.set_defaults(func=cmd_memory)
    integ = sub.add_parser("integration", help="show or set the branch member worktrees merge into")
    integ.add_argument("branch", nargs="?")
    integ.set_defaults(func=cmd_integration)
    view_p = sub.add_parser("view", help="show the human a repo or a spot in the file viewer (diffs, markdown, code)")
    view_p.add_argument("what", nargs="*", help="factory [PATH] | friction | ROLE | subtask N | PATH[:LINE[-LINE]] (default: the project)")
    view_p.add_argument("--heading", help="open a Markdown file rendered, at this heading")
    view_p.set_defaults(func=cmd_view)
    merge_p = sub.add_parser("merge", help="merge a worktree member's branch into the integration branch")
    merge_p.add_argument("role")
    merge_p.set_defaults(func=cmd_merge)
    approve = sub.add_parser("approve", help="approve a member's waiting permission prompt")
    approve.add_argument("role")
    approve.add_argument("--always", action="store_true",
                         help="pick the prompt's \"always allow in this conversation\" option")
    approve.set_defaults(func=cmd_answer, deny=False)
    deny = sub.add_parser("deny", help="refuse a member's waiting permission prompt")
    deny.add_argument("role")
    deny.set_defaults(func=cmd_answer, deny=True, always=False)
    flow = sub.add_parser("flow", help="show which skills to offer the human now, or record an answer")
    flow.add_argument("action", nargs="?", choices=("setup-declined", "setup-ask", "retro-done"))
    flow.set_defaults(func=cmd_flow)
    slash = sub.add_parser("slash", help="type /<skill> into a team agent's input (after the human agreed)")
    slash.add_argument("skill")
    slash.add_argument("text", nargs="*")
    slash.add_argument("--to", help="role to type it into (default: orchestrator)")
    slash.set_defaults(func=cmd_slash)
    kit_p = sub.add_parser("kit", help="show the shared skills kit, or update it from upstream")
    kit_p.add_argument("action", nargs="?", choices=("update",))
    kit_p.set_defaults(func=cmd_kit)
    sub.add_parser("forget", help="stop restoring this team after Herdr restarts").set_defaults(func=cmd_forget)
    message = sub.add_parser("message", help="send a message to a team agent by role, e.g. orchestrator")
    message.add_argument("role")
    message.add_argument("text", nargs="+")
    message.set_defaults(func=cmd_message)
    report = sub.add_parser("report", help="set your status line in the agent map (run by members)")
    report.add_argument("text", nargs="*")
    report.add_argument("--needs-you", action="store_true", help="flag that you are waiting on the human")
    report.add_argument("--clear", action="store_true")
    report.set_defaults(func=cmd_report)
    sub.add_parser("restore", help="startup hook: repair teams after a Herdr restart").set_defaults(
        func=lambda _args: restore()
    )

    hire = sub.add_parser("hire", help="add a member and start it")
    hire.add_argument("role")
    hire.add_argument("--task", required=True, help="the member's brief")
    hire.add_argument("--explore", type=int, metavar="N", help="the brief is work for exploration N")
    hire.add_argument("--kind", help="agent kind (default: default_kind in team.toml)")
    hire.add_argument("--reports-to", help="parent role (default: orchestrator)")
    hire.add_argument("--cwd", help="working dir relative to team.toml")
    hire.add_argument("--from-factory", nargs="?", const=True, metavar="FACTORY_ROLE",
                      help="staff from the factory's role (default: the same name); its card sets kind, "
                           "model, skills and the working agreement")
    hire.add_argument("--worktree", action="store_true",
                      help="give the member its own git worktree and branch (merged with `merge`)")
    hire.add_argument("--writes", action="append", help="path a Claude member may edit; nothing else (repeatable)")
    hire.add_argument("--mcp", action="append", help="MCP from .orchestra/mcps/<name>.json, for a Claude member (repeatable)")
    hire.add_argument("--agy-allow", action="append", help="command prefix an Antigravity member runs without asking (repeatable)")
    hire.add_argument("--verifier", action="store_true",
                      help="it checks others' work: gets the prove-checks skill (implied when the role is named verifier)")
    hire.add_argument("--agent", help="an agent type from the factory's list (`factory agents`): it sets kind, "
                                      "model and effort")
    hire.add_argument("--skill", action="append",
                      help="a skill for this member, from `factory skills` (repeatable); given, they replace the "
                           "ones the prompt usually comes with")
    hire.add_argument("--model", help="the member's model, e.g. sonnet (default: the agent's own default)")
    hire.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"),
                      help="how hard a Claude or Antigravity member thinks (default: the agent's own default)")
    hire.add_argument("--goal", help="one line for the hire card: what this member is on the team for")
    hire.add_argument("--shown", action="store_true",
                      help="the human saw this hire's card and chose to hire: without it, hire prints the card and "
                           "hires nobody")
    hire.add_argument("--arg", action="append", help="extra agent CLI arg (repeatable)")
    hire.add_argument("--profile", help="role profile folder in .orchestra/roles (default: the role's own)")
    hire.add_argument("--uses-skill", action="append", help="skill the member must use (repeatable)")
    hire.add_argument("--deny-skill", action="append", help="skill name or pattern to block (repeatable)")
    hire.add_argument("--only-skill", action="append",
                      help="allowlist: the member may use only these skills (repeatable)")
    add_onboarding_flags(hire)
    hire.set_defaults(func=cmd_hire)

    card = sub.add_parser("card", help="show the hire card of a member, or of every member")
    card.add_argument("role", nargs="?")
    card.set_defaults(func=cmd_card)

    onboard = sub.add_parser("onboard", help="record when to call a member, how it gets work and reports back")
    onboard.add_argument("role")
    add_onboarding_flags(onboard)
    onboard.set_defaults(func=cmd_onboard)

    assign = sub.add_parser("assign", help="give a member a numbered task (orchestrator)")
    assign.add_argument("role")
    assign.add_argument("text", nargs="*")
    plan_work = assign.add_mutually_exclusive_group()
    plan_work.add_argument("--subtask", type=int, help="the open cycle's agreed subtask this task delivers")
    plan_work.add_argument("--adhoc", action="store_true", help="small work outside the open cycle's plan")
    plan_work.add_argument("--explore", type=int, metavar="N",
                           help="exploration work, outside any cycle (a member with no open subtask)")
    assign.set_defaults(func=cmd_assign)
    for name, what in (("done", "a one-line summary"), ("blocked", "why it cannot be finished")):
        finish = sub.add_parser(name, help=f"close your task as {name}: [ID] {what} (members)")
        finish.add_argument("text", nargs="+", help=f"[task id] {what}")
        if name == "done":
            finish.add_argument("--evidence", help="files, test command and result (required for cycle work)")
        finish.set_defaults(func=cmd_finish)
    fric = sub.add_parser("friction", help="report what did not work in Horchestra itself; list, show or close reports")
    fric.add_argument("what", nargs="+", help="what happened, or: list | show N | close N STATUS WHY | approve N.. | decline N..")
    fric.add_argument("--evidence", help="the command and the exact message or behaviour")
    fric.add_argument("--suggest", help="what would have helped")
    fric.add_argument("--all", action="store_true", help="list closed reports too")
    fric.set_defaults(func=cmd_friction)
    factory_p = sub.add_parser("factory", help="the home repo of role prompts, skills and orchestrator rules teams are staffed from")
    factory_sub = factory_p.add_subparsers(dest="action")
    factory_sub.add_parser("show", help="roles in the factory and who uses them")
    finit = factory_sub.add_parser("init", help="create the factory (human), optionally from a project's roles")
    finit.add_argument("--from", dest="from_team", help="a project's team.toml whose roles seed the factory")
    finit.add_argument("--no-fetch", action="store_true", help="do not download glitch-walk")
    factory_sub.add_parser("catalog", help="regenerate CATALOG.md from the role cards")
    fadd = factory_sub.add_parser("add", help="propose this project's role for the factory")
    fadd.add_argument("role")
    fadd.add_argument("--as", dest="as_name", help="name in the factory (default: the role)")
    faccept = factory_sub.add_parser("accept", help="the human commits the factory's pending proposals")
    faccept.add_argument("message", nargs="*", help="what you accept (optional with --kind)")
    faccept.add_argument("--kind", choices=[k for k, _, _ in factory.KINDS],
                         help="accept only this kind of proposal: roles (and skills), rules (orchestrator) or other")
    freject = factory_sub.add_parser("reject", help="the human sets pending proposals aside (git stash), all or by path")
    freject.add_argument("paths", nargs="*", help="files or folders in the factory (default: all proposals)")
    freject.add_argument("--kind", choices=[k for k, _, _ in factory.KINDS],
                         help="reject only this kind of proposal: roles (and skills), rules (orchestrator) or other")
    fup = factory_sub.add_parser("upgrade", help="move a member to the factory's current version of its role")
    fup.add_argument("role")
    factory_sub.add_parser("agents", help="the agent types a hire may choose (the human keeps the list)")
    factory_sub.add_parser("skills", help="the skills a hire may choose: the factory's and the kit's")
    fskill = factory_sub.add_parser("add-skill", help="propose one skill of this project for the factory")
    fskill.add_argument("role", metavar="skill")
    factory_p.set_defaults(func=cmd_factory, from_team=None, no_fetch=False, role=None, as_name=None, message=None,
                           paths=None)
    retro_p = sub.add_parser("retro", help="look back over the cycles closed since the last retro")
    retro_sub = retro_p.add_subparsers(dest="action")
    retro_sub.add_parser("show", help="whether a retro is open or due, and which cycles wait")
    retro_sub.add_parser("start", help="open a retro over every closed cycle waiting for one")
    retro_sub.add_parser("sessions", help="every conversation of the retro's cycles and where it is")
    retro_sub.add_parser("ask", help="the question with which the orchestrator asks the human to decide the proposals")
    rdecide = retro_sub.add_parser("decide", help=argparse.SUPPRESS)
    rdecide.add_argument("--answered", metavar="CALL", required=True)
    rclose = retro_sub.add_parser("close", help="close the retro (releases the transcript copies)")
    rclose.add_argument("--keep-transcripts", action="store_true", help="keep the copies, e.g. for a paper")
    retro_p.set_defaults(func=cmd_retro, keep_transcripts=False)
    cycle_p = sub.add_parser("cycle", help="one macro task through align, plan, implement, verify")
    cycle_sub = cycle_p.add_subparsers(dest="action")
    cycle_sub.add_parser("show", help="phase, gate and subtasks of the open (or last) cycle")
    start_p = cycle_sub.add_parser("start", help="open a cycle (orchestrator or human)")
    start_p.add_argument("title", nargs="+")
    start_p.add_argument("--size", choices=cycles.SIZES,
                         help="light (default): one approval, the plan; full: also the alignment and the results")
    start_p.add_argument("--from-explore", type=int, metavar="N",
                         help="carry exploration N's findings into align as claims to confirm (a full cycle)")
    start_p.add_argument("--findings", help="which findings, e.g. 1,3 (default: every one not dropped)")
    cycle_sub.add_parser("advance", help="leave the phase when its gate is met")
    approve_p = cycle_sub.add_parser("approve", help="the human approves the current gate or a pending amendment")
    approve_p.add_argument("--via-key", action="store_true", help=argparse.SUPPRESS)
    approve_p.add_argument("--via-question", action="store_true", help=argparse.SUPPRESS)
    approve_p.add_argument("--answered", metavar="CALL", help=argparse.SUPPRESS)
    cycle_sub.add_parser("ask", help="the question with which the orchestrator asks the human to approve the gate")
    cycle_sub.add_parser("close", help="close a cycle in verify whose gate is met (same as advance there)")
    cycle_sub.add_parser("sessions", help="every conversation of the cycle and where its transcript is")
    cycle_sub.add_parser("propose", help="send each owner its proposed subtasks to agree or counter")
    subtask_p = cycle_sub.add_parser("subtask", help="add, edit or remove a subtask (plan phase)")
    subtask_p.add_argument("op", choices=("add", "edit", "rm"))
    subtask_p.add_argument("n", nargs="?", type=int)
    subtask_p.add_argument("--owner")
    subtask_p.add_argument("--deliverable")
    subtask_p.add_argument("--check", help="the acceptance check: how we know it is right")
    subtask_p.add_argument("--check-cmd", help="shell command that passes only when the check holds; done and verify run it")
    subtask_p.add_argument("--files", help="what the subtask may write: paths or globs, comma separated")
    subtask_p.add_argument("--needs", help="subtasks to finish first, e.g. 1,2")
    subtask_p.add_argument("--amendment", type=int, help="the approved amendment allowing a change after the freeze")
    for name, arg, what in (("agree", None, "agree to your subtask (its owner)"),
                            ("counter", "why", "object to your subtask, saying what to change (its owner)"),
                            ("verify", "text", "mark a done subtask verified, saying what you checked"),
                            ("reopen", "text", "send a done subtask back, saying why")):
        p = cycle_sub.add_parser(name, help=what)
        p.add_argument("n", type=int)
        if arg:
            p.add_argument(arg, nargs="+")
    review_p = cycle_sub.add_parser("review", help="record a fresh reviewer's answers about the plan (plan phase)")
    for key, label in cycles.REVIEW:
        review_p.add_argument("--" + key, required=True, help=f"{label} the answer, and what was changed for it")
    review_p.add_argument("--by", help="who reviewed (default: a fresh subagent)")
    amend_p = cycle_sub.add_parser("amend", help="record a change to the frozen plan (needs the human)")
    amend_p.add_argument("text", nargs="+")
    explore_p = sub.add_parser("explore", help="try ideas outside any cycle; findings stay claims until a cycle confirms them")
    explore_sub = explore_p.add_subparsers(dest="action")
    eshow = explore_sub.add_parser("show", help="open explorations and their findings (or exploration N)")
    eshow.add_argument("n", nargs="?", type=int)
    estart = explore_sub.add_parser("start", help="open an exploration (orchestrator or human)")
    estart.add_argument("text", nargs="+", metavar="title")
    efind = explore_sub.add_parser("finding", help="record a finding: [N] \"<claim>\" --evidence \"...\" (anyone)")
    efind.add_argument("text", nargs="+", help="[N] the claim")
    efind.add_argument("--evidence", default="", help="files, commands and numbers behind it")
    edrop = explore_sub.add_parser("drop", help="mark a finding wrong or not worth a cycle: [N] --finding F \"<why>\"")
    edrop.add_argument("--finding", type=int, required=True)
    edrop.add_argument("text", nargs="*", help="[N] why")
    ehand = explore_sub.add_parser("handoff", help="stop exploring: the findings and the Handoff section wait for a cycle")
    ehand.add_argument("n", nargs="?", type=int)
    eresume = explore_sub.add_parser("resume", help="go on exploring after a handoff or close")
    eresume.add_argument("n", type=int)
    eclose = explore_sub.add_parser("close", help="close an exploration without a handoff")
    eclose.add_argument("n", nargs="?", type=int)
    explore_p.set_defaults(func=cmd_explore, n=None, text=[], evidence="", finding=None)
    cycle_p.set_defaults(func=cmd_cycle, title=None, why=None, text=None, op=None, n=None, owner=None,
                         deliverable=None, check=None, needs=None, amendment=None, check_cmd=None, size=None, files=None,
                         from_explore=None, findings=None)
    handover_p = sub.add_parser("handover", help="clear the orchestrator's conversation; a fresh one goes on from the plan")
    handover_p.add_argument("text", nargs="*", help="what is done, what comes next, open points")
    handover_p.add_argument("--run", metavar="SESSION", help=argparse.SUPPRESS)
    handover_p.set_defaults(func=cmd_handover)
    cancel = sub.add_parser("cancel", help="cancel a task (orchestrator)")
    cancel.add_argument("id", type=int)
    cancel.add_argument("reason", nargs="*")
    cancel.set_defaults(func=cmd_cancel)
    tasks_p = sub.add_parser("tasks", help="list open and blocked tasks")
    tasks_p.add_argument("id", nargs="?", type=int, help="print this task in full")
    tasks_p.add_argument("--all", action="store_true", help="include done and cancelled tasks")
    tasks_p.add_argument("--role")
    tasks_p.set_defaults(func=cmd_tasks)
    sub.add_parser("hook-status", help="event hook: notice members idle with open tasks or waiting for permission").set_defaults(
        func=cmd_hook_status)

    adopt_p = sub.add_parser("adopt", help="add an already running agent to the team (no restart)")
    adopt_p.add_argument("pane", help="pane id of the running agent, e.g. w7:p6")
    adopt_p.add_argument("--role", required=True)
    adopt_p.add_argument("--task", help="what it is working on (for the orchestrator)")
    adopt_p.add_argument("--reports-to", help="parent role (default: orchestrator)")
    adopt_p.set_defaults(func=cmd_adopt)

    fire = sub.add_parser("fire", help="remove a member and close its pane")
    fire.add_argument("role")
    fire.set_defaults(func=cmd_fire)

    args, extra = parser.parse_known_args(argv)
    # Text after an option (`assign fe --subtask 1 "the brief"`): Python 3.12+
    # puts it in the trailing text argument; 3.11 leaves it over, so add it there.
    if extra and isinstance(getattr(args, "text", None), list) and not any(e.startswith("-") for e in extra):
        args.text += extra
    elif extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    try:
        args.func(args)
    except (TeamError, roles.RoleError, tasks.TaskError, hc.HerdrError, cycles.CycleError, explore.ExploreError,
            retros.RetroError, factory.FactoryError, worktree.WorktreeError, friction.FrictionError) as exc:
        print(f"horchestra-team: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
