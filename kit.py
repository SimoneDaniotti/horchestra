"""Skills kit: Matt Pocock's engineering skills, split between orchestrator and members.

Horchestra keeps a clone of github.com/mattpocock/skills (MIT) under its state
dir and builds two folders of links into it:

    <state>/kit/orchestrator/.claude/skills/<skill>  -> the clone
    <state>/kit/member/.claude/skills/<skill>        -> the clone

A Claude agent gets its folder with `--add-dir`, which loads those skills for
that session only, so the human's own skill list is untouched. An
Antigravity agent gets the skill paths in its agent.md. `implement-spec` and
`chief-of-staff` stay out on purpose: they run work as hidden subagents,
which the team does with visible members.

When the human installed the skills as a Claude Code plugin, every agent has
them already, so the kit adds nothing. A space opts out with `kit = false`
at the top of team.toml.
"""

import json
import os
import subprocess
import time

REPO = "https://github.com/mattpocock/skills.git"
PLUGIN = "mattpocock-skills"  # its Claude Code plugin name (any marketplace)
STALE_SECONDS = 3600  # new sessions pull upstream changes at most hourly

ORCHESTRATOR_SKILLS = (
    # it uses these itself
    "grilling", "writing-for-agents", "code-review", "domain-modeling", "pr",
    # the human types these in its pane
    "grill-with-docs", "to-spec", "to-tickets", "retro", "wayfinder", "setup-matt-pocock-skills",
)
MEMBER_SKILLS = ("tdd", "diagnosing-bugs", "prototype", "research",
                 "codebase-design",  # tdd leans on codebase-design
                 "teach")  # typed in a tutor member's pane
AUDIENCES = {"orchestrator": ORCHESTRATOR_SKILLS, "member": MEMBER_SKILLS}


def root(state_dir):
    return os.path.join(state_dir, "kit")


def source(state_dir):
    return os.path.join(root(state_dir), "mattpocock-skills")


def folder(state_dir, audience):
    return os.path.join(root(state_dir), audience)


def skills_dir(state_dir, audience):
    return os.path.join(folder(state_dir, audience), ".claude", "skills")


def _stamp(state_dir):
    return os.path.join(root(state_dir), "fetched")


def plugin_installed(claude_dir):
    """Whether the skills are installed as a Claude Code plugin already."""
    try:
        with open(os.path.join(claude_dir, "plugins", "installed_plugins.json")) as fh:
            plugins = json.load(fh).get("plugins")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(plugins, dict) and any(k.split("@", 1)[0] == PLUGIN for k in plugins)


def _find_skills(src):
    """{name: dir} for every skill in the clone (skills/<group>/<name>/SKILL.md)."""
    found = {}
    base = os.path.join(src, "skills")
    for group in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        group_dir = os.path.join(base, group)
        if group == "in-progress" or not os.path.isdir(group_dir):
            continue
        for name in sorted(os.listdir(group_dir)):
            if os.path.isfile(os.path.join(group_dir, name, "SKILL.md")):
                found.setdefault(name, os.path.join(group_dir, name))
    return found


def build(state_dir):
    """(Re)link each audience's skills from the clone; returns names missing upstream."""
    available = _find_skills(source(state_dir))
    missing = []
    for audience, names in AUDIENCES.items():
        target = skills_dir(state_dir, audience)
        os.makedirs(target, exist_ok=True)
        for entry in os.listdir(target):
            path = os.path.join(target, entry)
            if os.path.islink(path) and (entry not in names or entry not in available):
                os.remove(path)
        for name in names:
            if name not in available:
                missing.append(name)
                continue
            link = os.path.join(target, name)
            if os.path.islink(link) and os.readlink(link) == available[name]:
                continue
            if os.path.lexists(link):
                os.remove(link)
            os.symlink(available[name], link)
    return list(dict.fromkeys(missing))


def fetch(state_dir, repo=None, timeout=120):
    """Clone or update the skills repo and relink; returns a short report line."""
    repo = repo or os.environ.get("HORCHESTRA_KIT_REPO") or REPO
    src = source(state_dir)
    os.makedirs(root(state_dir), exist_ok=True)
    if os.path.isdir(os.path.join(src, ".git")):
        cmd = ["git", "-C", src, "pull", "--ff-only", "--quiet"]
    else:
        cmd = ["git", "clone", "--depth", "1", "--quiet", repo, src]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"skills kit: could not fetch {repo} ({exc})"
    if result.returncode != 0:
        return f"skills kit: could not fetch {repo}: {(result.stderr or result.stdout).strip()[:300]}"
    with open(_stamp(state_dir), "w") as fh:
        fh.write(str(int(time.time())) + "\n")
    missing = build(state_dir)
    line = "skills kit: up to date"
    if missing:
        line += "; no longer upstream: " + ", ".join(missing)
    return line


def has_source(state_dir):
    return os.path.isdir(os.path.join(source(state_dir), ".git"))


def is_stale(state_dir):
    try:
        return time.time() - os.path.getmtime(_stamp(state_dir)) > STALE_SECONDS
    except OSError:
        return True


def names(state_dir, audience):
    """The kit skills an audience has right now."""
    target = skills_dir(state_dir, audience)
    if not os.path.isdir(target):
        return []
    return [n for n in AUDIENCES[audience] if os.path.isfile(os.path.join(target, n, "SKILL.md"))]


def active_folder(state_dir, audience, claude_dir, enabled=True):
    """The folder to --add-dir for this audience, or None when the kit adds nothing."""
    if not enabled or plugin_installed(claude_dir) or not names(state_dir, audience):
        return None
    return folder(state_dir, audience)


def skill_paths(state_dir, audience, enabled=True):
    """Skill folder paths for an Antigravity agent.md (Claude plugins do not reach agy)."""
    if not enabled:
        return []
    target = skills_dir(state_dir, audience)
    return [os.path.join(target, n) for n in names(state_dir, audience)]
