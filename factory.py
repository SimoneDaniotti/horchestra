"""The factory: the human's home repo of role prompts, skills and MCPs.

Every new team is staffed from it, and every retro improves it. It is a git
repo the human owns (default `~/factory`, or $HORCHESTRA_FACTORY):

    CATALOG.md                 generated: one card per role
    roles/<role>/ROLE.md       the role's system prompt
    roles/<role>/role.toml     purpose, use_when, kind, model, skills, mcps, ...
    roles/<role>/CHANGELOG.md  every change, with the evidence behind it
    roles/<role>/CLAUDE.md     optional extra memory
    roles/<role>/.claude/skills/<skill>/   skills only this role has
    skills/<skill>/            shared skills a role.toml can list
    mcps/<name>.json           MCP server configs ({"mcpServers": {...}})
    rules/ orchestrator/ overlays/          shared instructions
    projects/<project>.toml    which roles each project uses: member = "role@commit"
    record/<role>.csv          track record per role version

`hire --from-factory` copies a role into the project's `.orchestra/roles/`
and records its version (`<role>@<commit>`); project facts go in the
project's `ROLE.local.md`, never into the factory. Retro proposals are left
as uncommitted changes for the human to accept or reject.
"""

import csv
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib

FOLDERS = ("roles", "projects", "skills", "mcps", "rules", "orchestrator", "overlays", "record")
LOCAL_MD = "ROLE.local.md"
MARKER = "FACTORY"  # in a project role folder: "<role>@<commit>"
ROLE_FIELDS = ("purpose", "use_when", "avoid", "kind", "model", "verifier", "skills", "uses_skills",
               "only_skills", "deny_skills", "mcps", "agy_allow", "writes",
               "call_when", "handoff", "reporting")
LIST_FIELDS = ("skills", "uses_skills", "only_skills", "deny_skills", "mcps", "agy_allow", "writes")
RECORD_COLUMNS = ("date", "project", "cycle", "size", "version", "subtasks", "verified_first_try", "reopens")
GLITCH_SKILLS = "https://github.com/Glitch-Cat-Club/glitch-skills.git"
NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")


class FactoryError(Exception):
    pass


def root():
    return os.path.abspath(os.path.expanduser(os.environ.get("HORCHESTRA_FACTORY") or "~/factory"))


def exists(path=None):
    return os.path.isdir(os.path.join(path or root(), "roles"))


def git(path, *args, check=True):
    result = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise FactoryError((result.stderr or result.stdout).strip() or f"git {' '.join(args)} failed")
    return result


def version(path=None):
    out = git(path or root(), "rev-parse", "--short", "HEAD", check=False)
    return out.stdout.strip() or "uncommitted"


def dirty(path=None):
    """Uncommitted changes in the factory (retro proposals waiting for the human)."""
    return git(path or root(), "status", "--porcelain", check=False).stdout.strip()


def commit(path, message, files=None):
    """Commit everything, or only `files` (Horchestra's own bookkeeping), never a proposal with them."""
    if files:
        files = [os.path.relpath(f, path) if os.path.isabs(f) else f for f in files]
        git(path, "add", "-A", "--", *files)
        if git(path, "diff", "--cached", "--quiet", "--", *files, check=False).returncode == 0:
            return False
        git(path, "commit", "-q", "-m", message, "--", *files)
        return True
    git(path, "add", "-A")
    if git(path, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    git(path, "commit", "-q", "-m", message)
    return True


def _require(path):
    if not exists(path):
        raise FactoryError(f"no factory at {path}: create it with `horchestra-team factory init`")


def check_name(name):
    if not NAME_RE.fullmatch(name or ""):
        raise FactoryError(f"invalid role name {name!r}")
    return name


# ---- roles ------------------------------------------------------------------


def role_dir(path, name):
    return os.path.join(path, "roles", check_name(name))


def roles(path=None):
    path = path or root()
    try:
        names = sorted(os.listdir(os.path.join(path, "roles")))
    except OSError:
        return []
    return [n for n in names if os.path.isfile(os.path.join(path, "roles", n, "ROLE.md"))]


def read_role(path, name):
    """The role's role.toml as a dict (empty when it has none)."""
    toml = os.path.join(role_dir(path, name), "role.toml")
    if not os.path.isfile(os.path.join(role_dir(path, name), "ROLE.md")):
        raise FactoryError(f"the factory has no role {name!r} (see `horchestra-team factory`)")
    try:
        with open(toml, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FactoryError(f"cannot read {toml}: {exc}") from exc
    for key in LIST_FIELDS:
        if isinstance(data.get(key), str):
            data[key] = [data[key]]
    return data


def write_role_toml(path, name, data):
    lines = [f"# Role card for {name}: read by `hire --from-factory` and CATALOG.md."]
    for key in ROLE_FIELDS:
        value = data.get(key)
        if value in (None, "", []):
            continue
        lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    with open(os.path.join(role_dir(path, name), "role.toml"), "w") as fh:
        fh.write("\n".join(lines) + "\n")


def _copy_tree(src, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))


def _copy_profile(src, dst, keep=(LOCAL_MD,)):
    """Copy ROLE.md, CLAUDE.md and .claude/skills from src to dst (dst's `keep` files survive)."""
    os.makedirs(dst, exist_ok=True)
    for name in ("ROLE.md", "CLAUDE.md"):
        if os.path.isfile(os.path.join(src, name)):
            shutil.copy2(os.path.join(src, name), os.path.join(dst, name))
        elif name not in keep and os.path.isfile(os.path.join(dst, name)):
            os.remove(os.path.join(dst, name))
    skills = os.path.join(src, ".claude", "skills")
    if os.path.isdir(skills):
        _copy_tree(skills, os.path.join(dst, ".claude", "skills"))


def changelog(path, name, line, now=None):
    log = os.path.join(role_dir(path, name), "CHANGELOG.md")
    head = "" if os.path.isfile(log) else f"# {name}: changes\n\n"
    with open(log, "a") as fh:
        fh.write(head + f"- {time.strftime('%Y-%m-%d', time.localtime(now))}: {line}\n")


def import_role(path, project_root, folder, name, member, project):
    """Copy a project role into the factory, with a role.toml from its team.toml entry."""
    _require(path)
    if not os.path.isfile(os.path.join(folder, "ROLE.md")):
        raise FactoryError(f"{folder} has no ROLE.md to import")
    dst = role_dir(path, name)
    existed = os.path.isdir(dst)
    _copy_profile(folder, dst, keep=())
    args = [str(a) for a in member.get("args") or []]
    model = args[args.index("--model") + 1] if "--model" in args[:-1] else None
    data = read_role(path, name) if existed else {}
    data.update({k: v for k, v in {
        "purpose": data.get("purpose") or member.get("call_when") or member.get("task", "")[:200],
        "kind": member.get("kind"), "model": model, "verifier": member.get("verifier"),
        "uses_skills": member.get("uses_skills"), "only_skills": member.get("only_skills"),
        "deny_skills": member.get("deny_skills"), "agy_allow": member.get("agy_allow"),
        "writes": member.get("writes"), "mcps": member.get("mcps"),
        "call_when": member.get("call_when"), "handoff": member.get("handoff"),
        "reporting": member.get("reporting")}.items() if v})
    write_role_toml(path, name, data)
    changelog(path, name, f"{'updated' if existed else 'imported'} from {project} "
                          f"(.orchestra/roles/{os.path.basename(folder)}); review it for project-specific facts")
    return dst


def install_role(path, name, dest):
    """Copy a factory role into a project role folder; returns (role.toml dict, version).

    Shared skills the role lists under `skills` are copied in as the role's
    own; the project's ROLE.local.md is kept.
    """
    _require(path)
    data = read_role(path, name)
    if os.path.isfile(os.path.join(dest, "ROLE.md")) and not os.path.isfile(os.path.join(dest, MARKER)):
        raise FactoryError(f"{dest} holds a project role that did not come from the factory; "
                           "pick another role name, or move that folder first")
    _copy_profile(role_dir(path, name), dest)
    missing = []
    for skill in data.get("skills") or []:
        src = os.path.join(path, "skills", skill)
        if os.path.isfile(os.path.join(src, "SKILL.md")):
            _copy_tree(src, os.path.join(dest, ".claude", "skills", skill))
        else:
            missing.append(skill)
    ver = version(path)
    with open(os.path.join(dest, MARKER), "w") as fh:
        fh.write(f"{name}@{ver}\n")
    if missing:
        data["_missing_skills"] = missing
    return data, ver


# ---- projects ---------------------------------------------------------------


def index_path(path, project):
    return os.path.join(path, "projects", f"{re.sub(r'[^A-Za-z0-9_.-]', '-', project)}.toml")


def read_index(path, project):
    """{member role: "factory_role@commit"} for one project."""
    try:
        with open(index_path(path, project), "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FactoryError(f"cannot read {index_path(path, project)}: {exc}") from exc
    roles_ = data.get("roles")
    return {k: v for k, v in roles_.items() if isinstance(v, str)} if isinstance(roles_, dict) else {}


def write_index(path, project, members, root=None):
    file = index_path(path, project)
    os.makedirs(os.path.dirname(file), exist_ok=True)
    lines = [f"# Factory roles used by {project}" + (f" ({root})" if root else "") + ".",
             "# Kept by Horchestra: hire --from-factory, factory upgrade and fire update it.", "",
             "[roles]"]
    lines += [f"{json.dumps(member)} = {json.dumps(ref)}" for member, ref in sorted(members.items())]
    with open(file, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    return file


def use(path, project, member, ref, root=None):
    """Record that `project`'s `member` runs factory role `ref` ("role@commit"); None removes it."""
    members = read_index(path, project)
    if ref is None:
        if member not in members:
            return None
        members.pop(member)
    else:
        members[member] = ref
    return write_index(path, project, members, root)


def users(path, name):
    """[(project, member, version)] of every project using factory role `name`."""
    out = []
    try:
        files = sorted(os.listdir(os.path.join(path, "projects")))
    except OSError:
        return out
    for file in files:
        if not file.endswith(".toml"):
            continue
        project = file[:-5]
        for member, ref in read_index(path, project).items():
            role, _, ver = ref.partition("@")
            if role == name:
                out.append((project, member, ver))
    return out


def mcp_config(path, names, out):
    """Merge the factory's mcps/<name>.json files into one --mcp-config file."""
    servers = {}
    for name in names:
        file = os.path.join(path, "mcps", f"{check_name(name)}.json")
        try:
            with open(file) as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise FactoryError(f"MCP {name!r}: cannot read {file}: {exc}") from exc
        servers.update(data.get("mcpServers", data))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as fh:
        json.dump({"mcpServers": servers}, fh, indent=2)
    return out


# ---- catalog and record -----------------------------------------------------


def record_rows(path, name):
    try:
        with open(os.path.join(path, "record", f"{name}.csv")) as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def add_record(path, name, row):
    file = os.path.join(path, "record", f"{name}.csv")
    os.makedirs(os.path.dirname(file), exist_ok=True)
    new = not os.path.isfile(file)
    with open(file, "a", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=RECORD_COLUMNS)
        if new:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in RECORD_COLUMNS})


def track_line(rows):
    if not rows:
        return "no cycles yet"
    subtasks = sum(int(r.get("subtasks") or 0) for r in rows)
    first = sum(int(r.get("verified_first_try") or 0) for r in rows)
    rate = f", {round(100 * first / subtasks)}% verified first try" if subtasks else ""
    return f"{len(rows)} cycle{'s' * (len(rows) != 1)}, {subtasks} subtasks{rate}"


def catalog(path=None):
    """Regenerate CATALOG.md from the role cards; returns its text."""
    path = path or root()
    _require(path)
    out = ["# Factory catalog", "",
           "Generated by `horchestra-team factory catalog`. One card per role; orchestrators read this",
           "to staff a cycle (`hire ROLE --from-factory`).", ""]
    for name in roles(path):
        data = read_role(path, name)
        out += [f"## {name}", ""]
        for key, label in (("purpose", "Purpose"), ("use_when", "Use when"), ("avoid", "Avoid")):
            if data.get(key):
                out.append(f"- {label}: {data[key]}")
        seat = " ".join(x for x in (data.get("kind"), data.get("model")) if x)
        if seat:
            out.append(f"- Seat: {seat}")
        skills = (data.get("skills") or []) + (data.get("uses_skills") or [])
        if skills:
            out.append(f"- Skills: {', '.join(dict.fromkeys(skills))}")
        if data.get("mcps"):
            out.append(f"- MCPs: {', '.join(data['mcps'])}")
        if data.get("writes"):
            out.append(f"- Writes only: {', '.join(data['writes'])}")
        used = users(path, name)
        out.append("- Used by: " + (", ".join(f"{p}" + (f" (as {m})" if m != name else "") + f" @ {v}"
                                              for p, m, v in used) if used else "no project yet"))
        out.append(f"- Track record: {track_line(record_rows(path, name))}")
        out.append("")
    text = "\n".join(out)
    with open(os.path.join(path, "CATALOG.md"), "w") as fh:
        fh.write(text)
    return text


# ---- init -------------------------------------------------------------------


README = """# Factory

Role prompts, skills and MCPs for Horchestra teams. Every new team is staffed
from here (`horchestra-team hire ROLE --from-factory`), and every cycle's retro
proposes improvements, which you accept (`horchestra-team factory accept "..."`)
or reject (`horchestra-team factory reject`).

Keep project facts out of here: they belong in the project's
`.orchestra/roles/<role>/ROLE.local.md`.
"""


IGNORE = "__pycache__/\n*.pyc\n.DS_Store\n"


def ensure_ignore(path):
    """Keep caches that skills' scripts leave behind from looking like proposals; True if written."""
    file = os.path.join(path, ".gitignore")
    have = open(file).read() if os.path.isfile(file) else ""
    missing = [line for line in IGNORE.splitlines() if line not in have.splitlines()]
    if not missing:
        return False
    with open(file, "a") as fh:
        fh.write(("" if not have or have.endswith("\n") else "\n") + "\n".join(missing) + "\n")
    return True


def fetch_glitch_walk(path):
    """Copy glitch-walk (MIT, Glitch Cat Club) into skills/; a note on failure."""
    dest = os.path.join(path, "skills", "glitch-walk")
    if os.path.isfile(os.path.join(dest, "SKILL.md")):
        return "glitch-walk: already there"
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(["git", "clone", "-q", "--depth", "1", GLITCH_SKILLS, tmp + "/g"],
                                capture_output=True, text=True, timeout=120)
        src = os.path.join(tmp, "g", "glitch-walk")
        if result.returncode != 0 or not os.path.isfile(os.path.join(src, "SKILL.md")):
            return "glitch-walk: could not fetch it (offline?); add it later to skills/glitch-walk"
        _copy_tree(src, dest)
        lic = os.path.join(tmp, "g", "LICENSE")
        if os.path.isfile(lic):
            shutil.copy2(lic, os.path.join(dest, "LICENSE"))
    with open(os.path.join(dest, "SOURCE"), "w") as fh:
        fh.write(f"{GLITCH_SKILLS} (MIT, Glitch Cat Club)\n")
    return "glitch-walk: added to skills/"


def init(path=None, fetch=True):
    path = path or root()
    if exists(path):
        raise FactoryError(f"a factory already exists at {path}")
    for folder in FOLDERS:
        os.makedirs(os.path.join(path, folder), exist_ok=True)
        keep = os.path.join(path, folder, ".gitkeep")
        if not os.listdir(os.path.join(path, folder)):
            open(keep, "w").close()
    with open(os.path.join(path, "README.md"), "w") as fh:
        fh.write(README)
    ensure_ignore(path)
    if not os.path.isdir(os.path.join(path, ".git")):
        git(path, "init", "-q")
    notes = [fetch_glitch_walk(path)] if fetch else []
    return notes
