"""team.toml: find it, check it, read it and write it back.

A save merges with what another command saved since this one read the file.
Imports nothing from team.py: Herdr runs that file as __main__.
"""

import contextlib
import copy
import fcntl
import json
import os
import re
import tomllib

import worktree
TEAM_FILE = "team.toml"
ORCHESTRATOR = "orchestrator"
ROLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")
SKILL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]{0,63}")
MEMORY_CHOICES = ("on", "off")
# Claude flags Horchestra sets itself; user args must not override them.
RESERVED_CLAUDE_FLAGS = frozenset({
    "--agent", "--settings", "--add-dir", "--resume", "-r", "--continue", "-c",
    "--system-prompt-snapshot", "--name", "-n", "--append-system-prompt",
    "--append-system-prompt-file", "--system-prompt", "--system-prompt-file",
})
# Antigravity flags Horchestra sets itself for an agy member.
RESERVED_AGY_FLAGS = frozenset({"--agent", "--settings", "--conversation", "--continue", "-c"})
# Kinds whose role profile is applied at launch (a generated agent file), not
# pasted into their first message.
PROFILE_KINDS = ("claude", "agy")
STRING_FIELDS = ("role", "kind", "task", "session", "cwd", "profile", "reports_to", "brief",
                 "call_when", "handoff", "reporting", "agent_name", "memory", "factory", "goal", "agent_type")
SKILL_FIELDS = ("uses_skills", "only_skills", "deny_skills")


class TeamError(Exception):
    pass


def find_team_file(start):
    """Walk up from `start` looking for team.toml.

    A member's git worktree holds its own copy of a tracked team.toml, so
    from inside `<project>/.worktrees/` the project's own file wins.
    """
    owner = worktree.owner_root(start)
    if owner and os.path.isfile(os.path.join(owner, TEAM_FILE)):
        return os.path.join(owner, TEAM_FILE)
    path = os.path.abspath(start)
    while True:
        candidate = os.path.join(path, TEAM_FILE)
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def project_root(start):
    """Git root of `start` if there is one, else `start` itself.

    A .git in the home folder or at / (a dotfiles repo) is not a project.
    """
    path = os.path.abspath(start)
    walk = path
    while True:
        if os.path.exists(os.path.join(walk, ".git")) and not is_unsafe_root(walk):
            return walk
        parent = os.path.dirname(walk)
        if parent == walk:
            return path
        walk = parent


def is_unsafe_root(folder):
    """The home folder or the filesystem root: never a team's project folder.

    A team.toml there is found from every project below it and registered
    for the restart hook, so it is only created when asked for with --file.
    """
    folder = os.path.realpath(folder)
    return folder == os.path.realpath(os.path.expanduser("~")) or os.path.dirname(folder) == folder


class Team(dict):
    """team.toml as read, with a copy of what was read (`base`) so a save only writes its own changes."""

    base = None


def load(path):
    data = read_team(path)
    validate(data, os.path.dirname(os.path.abspath(path)), path)
    team = Team(data)
    team.base = copy.deepcopy(data)
    return team


def read_team(path):
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError) as exc:
        # TOMLDecodeError and UnicodeDecodeError (a file that is not UTF-8)
        # are both ValueErrors: a bad team.toml is a TeamError, not a crash.
        raise TeamError(f"cannot read {path}: {exc}") from exc
    orch = data.get("orchestrator")
    data["orchestrator"] = orch if isinstance(orch, dict) else {}
    data["orchestrator"].setdefault("kind", "claude")
    members = data.get("member")
    members = [m for m in members if isinstance(m, dict)] if isinstance(members, list) else []
    seen = set()
    for m in members:
        role = m.get("role")
        if not isinstance(role, str) or not ROLE_RE.match(role):
            raise TeamError(f"invalid member role {role!r} in {path}")
        if role.lower() in seen or role.lower() == ORCHESTRATOR:
            raise TeamError(f"duplicate member role {role!r} in {path}")
        seen.add(role.lower())
    data["member"] = members
    for entry in (data["orchestrator"], *members):
        if isinstance(entry.get("args"), str):
            entry["args"] = [entry["args"]]  # one string is one argument
    return data


def validate(team, root, path="team.toml"):
    """Check field types so a bad team.toml fails here, with the field named.

    `args` may be a single string, which is one argument (not split on spaces).
    """
    if "default_kind" in team and not isinstance(team["default_kind"], str):
        raise TeamError(f"{path}: default_kind must be a string")
    for key in ("git_guard",):
        if key in team and not isinstance(team[key], bool):
            raise TeamError(f"{path}: {key} must be true or false")
    if "integration_branch" in team and not isinstance(team["integration_branch"], str):
        raise TeamError(f"{path}: integration_branch must be a string")
    if "name_tabs" in team and not isinstance(team["name_tabs"], bool):
        raise TeamError(f"{path}: name_tabs must be true or false")
    if "kit" in team and not isinstance(team["kit"], bool):
        raise TeamError(f"{path}: kit must be true or false")
    if "commit_skill" in team and not isinstance(team["commit_skill"], str):
        raise TeamError(f"{path}: commit_skill must be a string (\"\" turns the rule off)")
    if "cycles" in team and not isinstance(team["cycles"], bool):
        raise TeamError(f"{path}: cycles must be true or false")
    if "deny_skills" in team:
        _check_strings(team["deny_skills"], f"{path}: deny_skills")
    if "agy_allow" in team:
        _check_allow(team["agy_allow"], f"{path}: agy_allow")
    entries = [("orchestrator", team["orchestrator"])]
    entries += [(f"member[{i}] ({m['role']})", m) for i, m in enumerate(team["member"])]
    for where, entry in entries:
        validate_entry(team, entry, root, f"{path}: {where}")


def validate_entry(team, entry, root, where):
    for key in STRING_FIELDS:
        if key in entry and not isinstance(entry[key], str):
            raise TeamError(f"{where}.{key} must be a string")
    if "worktree" in entry and not isinstance(entry["worktree"], bool):
        raise TeamError(f"{where}.worktree must be true or false")
    if entry.get("repo_setup") not in (None, "declined"):
        raise TeamError(f"{where}.repo_setup must be \"declined\" when set")
    if entry.get("memory") not in (None, *MEMORY_CHOICES):
        raise TeamError(f"{where}.memory must be one of {', '.join(MEMORY_CHOICES)}")
    if "args" in entry:
        _check_strings(entry["args"], f"{where}.args", allow_one=False)
    for key in SKILL_FIELDS:
        if key in entry:
            _check_strings(entry[key], f"{where}.{key}")
    if "agy_allow" in entry:
        _check_allow(entry["agy_allow"], f"{where}.agy_allow")
    for key in ("writes", "mcps", "factory_skills"):
        if key in entry:
            _check_strings(entry[key], f"{where}.{key}", allow_one=False)
    cwd = entry.get("cwd")
    if cwd:
        inside = os.path.realpath(os.path.join(root, cwd))
        base = os.path.realpath(root)
        if os.path.isabs(cwd) or os.path.commonpath([inside, base]) != base:
            raise TeamError(f"{where}.cwd must be a folder inside {root} (relative to team.toml)")
    kind = entry.get("kind") or team.get("default_kind", "claude")
    if kind in PROFILE_KINDS:
        clash = reserved_args(entry.get("args") or [], kind)
        if clash:
            raise TeamError(f"{where}.args: {', '.join(clash)} is set by Horchestra itself; "
                            "remove it (use a role profile for instructions and skill rules)")


def _check_strings(value, where, allow_one=True):
    if allow_one and isinstance(value, str):
        return
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise TeamError(f"{where} must be a list of strings")


def _check_allow(value, where):
    _check_strings(value, where, allow_one=False)
    for prefix in value:
        if not prefix.strip() or ")" in prefix:
            raise TeamError(f"{where}: {prefix!r} must be a command prefix such as \"uv run\"")


def agy_allow(team, entry):
    """Command prefixes an agy agent runs without asking: team-wide, then its own."""
    return [*team.get("agy_allow", []), *entry.get("agy_allow", [])]


def reserved_args(args, kind="claude"):
    """User args that would override a flag Horchestra sets (flag or flag=value)."""
    reserved = RESERVED_AGY_FLAGS if kind == "agy" else RESERVED_CLAUDE_FLAGS
    return [a for a in args if isinstance(a, str) and a.split("=", 1)[0] in reserved]


def _value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    # JSON string escapes are valid TOML basic-string escapes.
    return json.dumps(str(value), ensure_ascii=False)


def _table(lines, header, table):
    lines.append(header)
    for key, value in table.items():
        if value is None or isinstance(value, dict):
            continue
        lines.append(f"{key} = {_value(value)}")
    lines.append("")


def dump(team):
    lines = [
        "# Agent team for this space, managed by `horchestra-team`.",
        "# The orchestrator hires and fires members; edit by hand, then run",
        "# `horchestra-team sync` to apply.",
        "",
    ]
    for key, value in team.items():
        if key not in ("orchestrator", "member") and value is not None and not _is_table(value):
            lines.append(f"{key} = {_value(value)}")
    if lines[-1] != "":
        lines.append("")
    _table(lines, "[orchestrator]", team["orchestrator"])
    for member in team["member"]:
        _table(lines, "[[member]]", member)
    return "\n".join(lines)


def _is_table(value):
    return isinstance(value, dict) or (isinstance(value, list) and any(isinstance(v, dict) for v in value))


@contextlib.contextmanager
def team_lock(path):
    """Held only while team.toml is read and written back, never while an agent starts."""
    folder = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)  # the folder itself: no lock file to leave
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)


def merge_fields(base, mine, disk):
    """`disk` with the fields that changed from `base` to `mine`."""
    out = dict(disk)
    for key in {**base, **mine}:
        if key not in mine:
            if disk.get(key) == base[key]:  # changed by another command meanwhile: theirs stays
                out.pop(key, None)
        elif key not in base or base[key] != mine[key]:
            out[key] = mine[key]
    return out


def merge_team(base, mine, disk):
    """`disk` with this command's own changes: another command may have saved meanwhile."""
    def top(team):
        return {k: v for k, v in team.items() if k not in ("orchestrator", "member")}

    def by_role(team):
        return {m["role"]: m for m in team["member"]}

    out = merge_fields(top(base), top(mine), top(disk))
    out["orchestrator"] = merge_fields(base["orchestrator"], mine["orchestrator"], disk["orchestrator"])
    was, now, saved = by_role(base), by_role(mine), by_role(disk)
    added = [r for r in now if r not in was]
    taken = {r.lower() for r in saved}
    for role in added:
        if role.lower() in taken:
            raise TeamError(f"{role} was added to {TEAM_FILE} by another command meanwhile")
    # A member this command fired is gone; one another command fired stays gone.
    out["member"] = [merge_fields(was[r], now[r], m) if r in now and r in was else m
                     for r, m in saved.items() if r in now or r not in was]
    out["member"] += [now[r] for r in added]
    return out


def save(path, team):
    """Write team.toml; a team that was loaded from it keeps what others saved since."""
    with team_lock(path):
        if getattr(team, "base", None) is not None and os.path.exists(path):
            merged = merge_team(team.base, team, read_team(path))
            # In place: callers hold on to the member entries of this team.
            entries = {m["role"]: m for m in team["member"]}
            members = []
            for fresh in merged["member"]:
                entry = entries.get(fresh["role"], fresh)
                if entry is not fresh:
                    entry.clear()
                    entry.update(fresh)
                members.append(entry)
            orch = team["orchestrator"]
            fresh_orch = dict(merged["orchestrator"])
            orch.clear()
            orch.update(fresh_orch)
            team.clear()
            team.update(merged)
            team["orchestrator"], team["member"] = orch, members
            team.base = copy.deepcopy(dict(team))
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            fh.write(dump(team))
        os.replace(tmp, path)


def create_team(path):
    """Write a new team.toml unless another command has just written one."""
    with team_lock(path):
        if not os.path.exists(path):
            with open(path, "w") as fh:
                fh.write(dump(new_team()))


def new_team(kind="claude"):
    return {"default_kind": kind, "orchestrator": {"kind": kind}, "member": []}
