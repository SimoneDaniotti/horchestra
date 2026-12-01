"""Skills kit: Matt Pocock's engineering skills, split between orchestrator and members.

Horchestra keeps its own copy of the skills it uses from
github.com/mattpocock/skills (MIT) in `skills-kit/` of this repo, so they can
be edited like the rest of Horchestra, and builds two folders of links into
it under its state dir:

    <state>/kit/orchestrator/.claude/skills/<skill>  -> skills-kit/...
    <state>/kit/member/.claude/skills/<skill>        -> skills-kit/...

Nothing is downloaded when agents start. `horchestra-team kit update` copies
upstream's newer versions over the copy, for the human to review with git diff.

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
import re
import subprocess
import tempfile

REPO = "https://github.com/mattpocock/skills.git"
PLUGIN = "mattpocock-skills"  # its Claude Code plugin name (any marketplace)
VENDOR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "skills-kit")

ORCHESTRATOR_SKILLS = (
    # it uses these itself
    "grilling", "writing-for-agents", "code-review", "domain-modeling", "pr",
    # the human types these in its pane
    "grill-with-docs", "to-spec", "to-tickets", "retro", "wayfinder", "setup-matt-pocock-skills",
)
MEMBER_SKILLS = ("tdd", "diagnosing-bugs", "prototype", "research",
                 "codebase-design",  # tdd leans on codebase-design
                 "teach")  # typed in a tutor member's pane
# Horchestra's own skills (not from upstream, so `kit update` leaves them alone).
OWN_ORCHESTRATOR_SKILLS = ("find-skills",)
OWN_MEMBER_SKILLS = ("simple-code",)
VERIFIER_SKILLS = ("read-through", "prove-checks")
_MEMBER = MEMBER_SKILLS + OWN_MEMBER_SKILLS
AUDIENCES = {"orchestrator": ORCHESTRATOR_SKILLS + OWN_ORCHESTRATOR_SKILLS, "member": _MEMBER,
             "verifier": _MEMBER + VERIFIER_SKILLS}


def root(state_dir):
    return os.path.join(state_dir, "kit")


def source(state_dir=None):
    """Horchestra's copy of the skills (HORCHESTRA_KIT_SOURCE overrides it, for tests)."""
    return os.environ.get("HORCHESTRA_KIT_SOURCE") or VENDOR


def folder(state_dir, audience):
    return os.path.join(root(state_dir), audience)


def skills_dir(state_dir, audience):
    return os.path.join(folder(state_dir, audience), ".claude", "skills")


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
    """(Re)link each audience's skills from the copy; returns names missing from it."""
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


def link(state_dir):
    """Link each audience's skills from Horchestra's copy; returns a short report line."""
    if not has_source(state_dir):
        return f"skills kit: no copy at {source(state_dir)}"
    missing = build(state_dir)
    line = "skills kit: linked from " + source(state_dir)
    if missing:
        line += "; missing from the copy: " + ", ".join(missing)
    return line


UPSTREAM_FILE = "UPSTREAM.toml"  # in the copy: the upstream repo and the commit it matches


def upstream_base(state_dir=None):
    """(repo, commit) the copy was last brought level with, or (REPO, None)."""
    try:
        with open(os.path.join(source(state_dir), UPSTREAM_FILE)) as fh:
            text = fh.read()
    except OSError:
        return REPO, None
    found = dict(re.findall(r'^(\w+)\s*=\s*"([^"]*)"', text, re.M))
    return found.get("repo") or REPO, found.get("commit") or None


def _git(*args, cwd=None, timeout=120):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)


def _skill_dirs(clone, rev):
    """{name: dir} for every skill at `rev` of the clone."""
    out = _git("ls-tree", "-r", "--name-only", rev, "--", "skills", cwd=clone).stdout.split()
    found = {}
    for path in out:
        parts = path.split("/")
        if len(parts) == 4 and parts[3] == "SKILL.md" and parts[1] != "in-progress":
            found.setdefault(parts[2], "/".join(parts[:3]))
    return found


def _files(clone, rev, folder):
    if not folder:
        return {}
    out = _git("ls-tree", "-r", "--name-only", rev, "--", folder, cwd=clone).stdout.split("\n")
    return {os.path.relpath(p, folder): p for p in out if p}


def _blob(clone, rev, path):
    result = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=clone, capture_output=True)
    return result.stdout if result.returncode == 0 else None


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _merge3(ours, base, theirs):
    """(merged bytes, clean?) via `git merge-file`, keeping conflict markers."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, data in (("ours", ours), ("base", base or b""), ("theirs", theirs)):
            paths.append(os.path.join(tmp, name))
            with open(paths[-1], "wb") as fh:
                fh.write(data)
        result = subprocess.run(["git", "merge-file", "-p", "-L", "Horchestra", "-L", "base", "-L", "upstream",
                                 *paths], capture_output=True)
    return result.stdout, result.returncode == 0


def update(state_dir=None, repo=None, timeout=120):
    """Merge upstream's changes since the recorded commit into Horchestra's copy.

    Three-way, file by file: what upstream changed and Horchestra did not comes
    in; Horchestra's own edits stay; where both changed the same lines the file
    gets conflict markers. Returns (status, line); status is "current",
    "updated", "conflict", "dirty" or "error".
    """
    dest = source(state_dir)
    base_repo, base = upstream_base(state_dir)
    repo = repo or os.environ.get("HORCHESTRA_KIT_REPO") or base_repo
    status = _git("status", "--porcelain", "--", ".", cwd=dest)
    if status.returncode == 0 and status.stdout.strip():
        return "dirty", "skills kit: skills-kit/ has uncommitted edits; commit them first, then update"
    with tempfile.TemporaryDirectory() as tmp:
        clone = os.path.join(tmp, "skills")
        try:
            result = _git("clone", "--quiet", repo, clone, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "error", f"skills kit: could not fetch {repo} ({exc})"
        if result.returncode != 0:
            return "error", f"skills kit: could not fetch {repo}: {(result.stderr or result.stdout).strip()[:300]}"
        head = _git("rev-parse", "HEAD", cwd=clone).stdout.strip()
        if base == head:
            return "current", f"skills kit: up to date with upstream {head[:7]}"
        if base and _git("cat-file", "-e", base + "^{commit}", cwd=clone).returncode != 0:
            return "error", f"skills kit: upstream no longer has commit {base[:7]}; merge by hand"
        before, after, ours = (_skill_dirs(clone, base) if base else {}), _skill_dirs(clone, head), \
            _find_skills(dest)
        changed, conflicts, gone = [], [], []
        for name in dict.fromkeys(ORCHESTRATOR_SKILLS + MEMBER_SKILLS):
            if name not in after:
                if name in before:
                    gone.append(name)  # kept as it is: it is Horchestra's now
                continue
            here = ours.get(name) or os.path.join(dest, after[name])
            old, new = _files(clone, base, before.get(name)) if base else {}, _files(clone, head, after[name])
            for rel in sorted(set(old) | set(new)):
                b = _blob(clone, base, old[rel]) if rel in old else None
                t = _blob(clone, head, new[rel]) if rel in new else None
                if b == t:
                    continue
                path = os.path.join(here, rel)
                o = _read(path)
                if o == t:
                    continue
                if o == b:  # untouched here: take upstream's version
                    if t is None:
                        os.remove(path)
                    else:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as fh:
                            fh.write(t)
                    changed.append(f"{name}/{rel}")
                elif o is None or t is None:
                    conflicts.append(f"{name}/{rel} (deleted on one side, changed on the other; kept)")
                else:
                    merged, clean = _merge3(o, b, t)
                    with open(path, "wb") as fh:
                        fh.write(merged)
                    (changed if clean else conflicts).append(f"{name}/{rel}")
        license_text = _blob(clone, head, "LICENSE")
        if license_text and license_text != _read(os.path.join(dest, "LICENSE")):
            with open(os.path.join(dest, "LICENSE"), "wb") as fh:
                fh.write(license_text)
        with open(os.path.join(dest, UPSTREAM_FILE), "w") as fh:
            fh.write(f'repo = "{repo}"\ncommit = "{head}"\n')
    build(state_dir)
    line = f"skills kit: merged upstream {(base or 'start')[:7]}..{head[:7]}"
    line += f": {len(changed)} file{'s' * (len(changed) != 1)} updated" if changed else ": no kit skill changed"
    if gone:
        line += "; no longer upstream (kept here): " + ", ".join(gone)
    if conflicts:
        return "conflict", line + "; CONFLICTS to resolve in skills-kit/: " + ", ".join(conflicts)
    return "updated", line


def has_source(state_dir=None):
    return os.path.isdir(os.path.join(source(state_dir), "skills"))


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
