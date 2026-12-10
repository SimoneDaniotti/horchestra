"""The factory: the human's home repo of role prompts, skills and orchestrator rules.

Every new team is staffed from it, and every retro improves it. It is a git
repo the human owns (default `~/factory`, or $HORCHESTRA_FACTORY), and it
holds only what is true in any project:

    CATALOG.md                 generated: one card per role
    roles/<role>/ROLE.md       the role's system prompt
    roles/<role>/role.toml     its card: purpose, use_when, kind, model, skills, working agreement
    roles/<role>/CLAUDE.md     optional extra memory
    roles/<role>/.claude/skills/<skill>/   skills only this role has
    skills/<skill>/            shared skills a role.toml can list, each stored once
    orchestrator/<topic>.md    rules every orchestrator reads
    orchestrator/<project>/<topic>.md      rules only that project's orchestrator reads
    projects/<project>.toml    which roles each project uses: member = "role@commit"

What depends on a project stays in the project: facts in the role's
`ROLE.local.md`, extra skills in its `.claude/skills/`, and MCPs, write paths
and permissions in team.toml and `.orchestra/mcps/`.

`hire --from-factory` copies a role into the project's `.orchestra/roles/`
and records its version (`<role>@<commit>`). Retro proposals are left as
uncommitted changes for the human to accept or reject.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib

FOLDERS = ("roles", "projects", "skills", "orchestrator")
LOCAL_MD = "ROLE.local.md"
MARKER = "FACTORY"  # in a project role folder: what came from the factory, as JSON
ROLE_FIELDS = ("purpose", "use_when", "avoid", "needs", "usual_agent", "kind", "model", "verifier", "skills",
               "uses_skills", "only_skills", "deny_skills", "call_when", "handoff", "reporting")
AGENTS_FILE = "agents.toml"  # the agent types a hire may choose from: the human keeps this list
AGENT_KINDS = {"claude": "Claude Code", "agy": "Antigravity", "codex": "Codex"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
STARTER_AGENTS = """# Agent types a hire may choose (`hire ROLE --agent NAME`). You keep this list:
# an entry counts once it is committed.
#   kind    claude, agy or codex
#   model   optional; left out, that agent's own default
#   effort  optional: low, medium, high, xhigh or max. Set it to fix the effort
#           for this type; leave it out and the orchestrator picks one at each
#           hire (`--effort`), shown on the hire card.

[sonnet]
kind = "claude"
model = "sonnet"
note = "Fast. The usual choice for a builder whose subtasks have a check command."

[opus]
kind = "claude"
model = "opus"
note = "Slower and heavier. For work that is judgement with nothing behind it to catch a mistake."

[antigravity]
kind = "agy"
note = "Another model family than Claude: for verifiers and judges."
"""
# The card fields a member takes over in team.toml (`skills` are copied, the rest is for choosing a role).
MEMBER_FIELDS = ("verifier", "uses_skills", "only_skills", "deny_skills", "call_when", "handoff", "reporting")
LIST_FIELDS = ("skills", "uses_skills", "only_skills", "deny_skills")
PROJECT_FIELDS = ("mcps", "writes", "agy_allow")  # a project's own limits and tools, never in a card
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


# What the human decides on, one kind at a time (the map shows one block per kind).
KINDS = (("roles", "Roles", ("roles/", "skills/")), ("rules", "Orchestrator rules", ("orchestrator/",)),
         ("other", "Other factory files", ("",)))
# Horchestra's own bookkeeping, regenerated or committed by it: never a proposal.
BOOKKEEPING = ("CATALOG.md", "projects/")


def pending(path=None):
    """{kind: [paths]} of the proposals waiting for the human, by KINDS (kinds with none left out)."""
    out = git(path or root(), "status", "--porcelain", "--untracked-files=all", check=False).stdout
    found = {}
    for row in out.splitlines():
        rel = row[3:].split(" -> ")[-1].strip().strip('"')
        if not rel or rel.startswith(BOOKKEEPING):
            continue
        kind = next(k for k, _, prefixes in KINDS if rel.startswith(prefixes))
        found.setdefault(kind, []).append(rel)
    return {kind: sorted(found[kind]) for kind, _, _ in KINDS if kind in found}


def kind_label(kind):
    return next(label for k, label, _ in KINDS if k == kind)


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
    misplaced = [key for key in PROJECT_FIELDS if data.get(key)]
    if misplaced:
        # Ignoring them would start the member without its limits.
        raise FactoryError(f"{toml} sets {', '.join(misplaced)}: these belong to the project (hire with "
                           "--writes, --mcp or --agy-allow); take them out of the card")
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


def skill_names(folder):
    base = os.path.join(folder, ".claude", "skills")
    try:
        return sorted(n for n in os.listdir(base) if os.path.isfile(os.path.join(base, n, "SKILL.md")))
    except OSError:
        return []


def tree_files(folder):
    """{relative path: path} of a folder's files and links, without caches."""
    found = {}
    for base, dirs, names in os.walk(folder):
        if "__pycache__" in base:
            continue
        links = [d for d in dirs if os.path.islink(os.path.join(base, d))]
        for name in [*names, *links]:
            if name != ".DS_Store":
                path = os.path.join(base, name)
                found[os.path.relpath(path, folder)] = path
    return found


def import_role(path, folder, name, member):
    """Propose a project role for the factory, with a card from its team.toml entry.

    Its skills go to skills/, each stored once; one that differs from the
    factory's skill of that name stays with the role. Project-only settings
    (MCPs, write paths, permissions) and the project's facts stay behind.
    """
    _require(path)
    if not os.path.isfile(os.path.join(folder, "ROLE.md")):
        raise FactoryError(f"{folder} has no ROLE.md to import")
    dst = role_dir(path, name)
    data = read_role(path, name) if os.path.isfile(os.path.join(dst, "ROLE.md")) else {}
    os.makedirs(dst, exist_ok=True)
    for file in ("ROLE.md", "CLAUDE.md"):
        if os.path.isfile(os.path.join(folder, file)):
            shutil.copy2(os.path.join(folder, file), os.path.join(dst, file))
    shared = list(data.get("skills") or [])
    for skill in skill_names(folder):
        src = os.path.join(folder, ".claude", "skills", skill)
        common = os.path.join(path, "skills", skill)
        if not os.path.isdir(common):
            _copy_tree(src, common)
        own = os.path.join(dst, ".claude", "skills", skill)
        if digest(src) == digest(common):
            shared.append(skill)
            shutil.rmtree(own, ignore_errors=True)  # a differing copy from an earlier import
        else:
            _copy_tree(src, own)
            shared = [s for s in shared if s != skill]
    args = [str(a) for a in member.get("args") or []]
    model = args[args.index("--model") + 1] if "--model" in args[:-1] else None
    found = {"purpose": data.get("purpose") or member.get("call_when") or member.get("task", "")[:200],
             "kind": member.get("kind"), "model": model, "skills": list(dict.fromkeys(shared))}
    found.update({key: member.get(key) for key in MEMBER_FIELDS})
    data.update({k: v or None for k, v in found.items()})  # what the member no longer has leaves the card
    write_role_toml(path, name, data)
    return dst


def read_marker(dest):
    """What a project role folder got from the factory last time ({} when nothing)."""
    try:
        with open(os.path.join(dest, MARKER)) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        # Written before the marker recorded files: what came from the factory cannot be told apart.
        raise FactoryError(f"{dest} was installed by an older Horchestra; move that folder away (keep its "
                           f"{LOCAL_MD}), fire the member and hire it again")
    return data


def digest(path):
    """A fingerprint of a file, a link, or everything in a folder; None when there is nothing."""
    if not os.path.lexists(path):
        return None
    files = {"": path}
    if os.path.isdir(path) and not os.path.islink(path):
        files = tree_files(path)
    out = hashlib.sha256()
    for rel, file in sorted(files.items()):
        if os.path.islink(file):
            data, what = os.readlink(file).encode(), "link"
        else:
            with open(file, "rb") as fh:
                data, what = fh.read(), "file"
        out.update(f"{rel}\0{what}\0{len(data)}\0".encode() + data)
    return out.hexdigest()


class Undo:
    """Set by the block once its changes must stay."""

    kept = False

    def keep(self):
        self.kept = True


@contextlib.contextmanager
def undo_on_error(dest):
    """Put a project role folder back as it was when the block fails, unless it called `keep()`.

    The copy is swapped in with renames, so a file that cannot be deleted
    never costs the others.
    """
    if os.path.islink(dest):
        raise FactoryError(f"{dest} is a link; Horchestra does not change what it points to")
    undo, existed = Undo(), os.path.isdir(dest)
    home = os.path.dirname(os.path.dirname(os.path.abspath(dest)))
    os.makedirs(home, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".undo-", dir=home)
    try:
        if existed:
            shutil.copytree(dest, os.path.join(tmp, "before"), symlinks=True)
        yield undo
    except BaseException:
        if not undo.kept:
            if os.path.isdir(dest):
                os.rename(dest, os.path.join(tmp, "failed"))
            if existed:
                os.rename(os.path.join(tmp, "before"), dest)
        raise
    finally:
        remove_tree(tmp)


def remove_tree(folder):
    """Delete a folder, also one with read-only files in it."""
    for base, _, _ in os.walk(folder):
        with contextlib.suppress(OSError):
            os.chmod(base, 0o700)
    shutil.rmtree(folder, ignore_errors=True)


def install_role(path, name, dest, chosen_skills=None):
    """Copy a factory role into a project role folder; returns (card, version, notes).

    `chosen_skills` are the factory skills the hire picked: they replace the
    ones the card recommends. None means the card's own.

    The marker records what came from the factory, with a fingerprint, so an
    upgrade replaces only that. The project's own layer survives:
    ROLE.local.md, files and skills it added, and ones it edited since.
    """
    _require(path)
    card = read_role(path, name)
    before = read_marker(dest)
    if os.path.isfile(os.path.join(dest, "ROLE.md")) and not before:
        raise FactoryError(f"{dest} holds a project role that did not come from the factory; "
                           "pick another role name, or move that folder first")
    notes, role = [], role_dir(path, name)
    sources = {"ROLE.md": os.path.join(role, "ROLE.md")}
    if os.path.isfile(os.path.join(role, "CLAUDE.md")):
        sources["CLAUDE.md"] = os.path.join(role, "CLAUDE.md")
    for skill in (card.get("skills") or []) if chosen_skills is None else chosen_skills:
        src = os.path.join(path, "skills", skill)
        if os.path.isfile(os.path.join(src, "SKILL.md")):
            sources[os.path.join(".claude", "skills", skill)] = src
        else:
            notes.append(f"the factory has no skills/{skill}; {name} starts without it")
    for skill in skill_names(role):
        sources[os.path.join(".claude", "skills", skill)] = os.path.join(role, ".claude", "skills", skill)
    unaccepted = git(path, "status", "--porcelain", "--untracked-files=all", "--",
                     *(os.path.relpath(src, path) for src in sources.values()), check=False).stdout.strip()
    if unaccepted:
        # The version would name a commit that does not hold what gets copied.
        raise FactoryError(f"the factory's {name} has changes the human has not accepted yet; ask them to "
                           "decide its Roles block in the agent map (`m`, then `y y` or `n n`), then hire again")
    brought = before.get("files", {})
    if before and digest(os.path.join(dest, "ROLE.md")) not in (None, brought.get("ROLE.md")):
        raise FactoryError(f"{os.path.join(dest, 'ROLE.md')} was edited in this project: move the changes to "
                           f"{LOCAL_MD} next to it, and put the factory's text back, then try again")
    installed = {}
    for rel in {**brought, **sources}:
        target = os.path.join(dest, rel)
        mine = digest(target)
        if mine is not None and mine != brought.get(rel):
            notes.append(f"kept the project's own {os.path.basename(rel)}")
            continue
        if os.path.isdir(target) and not os.path.islink(target):
            remove_tree(target)
        elif mine is not None:
            os.remove(target)
        if rel not in sources:
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(sources[rel]):
            _copy_tree(sources[rel], target)
        else:
            shutil.copy2(sources[rel], target)
        installed[rel] = digest(target)
    ver = version(path)
    with open(os.path.join(dest, MARKER), "w") as fh:
        json.dump({"role": f"{name}@{ver}", "files": installed, "card": card}, fh, indent=2)
    return card, ver, notes


def apply_card(entry, card, before=None):
    """Set a member's fields from a card; a field the project set differently from the old card stays."""
    for key in MEMBER_FIELDS:
        if before is None or entry.get(key) == before.get(key):
            if card.get(key):
                entry[key] = card[key]
            else:
                entry.pop(key, None)


# ---- agent types ------------------------------------------------------------


def accepted_text(path, rel):
    """The committed text of a factory file ('' when it is not committed): a proposal does not count yet."""
    out = git(path, "show", f"HEAD:{rel}", check=False)
    return out.stdout if out.returncode == 0 else ""


def agent_types(path=None):
    """{name: {kind, model, effort, note}} from the accepted agents.toml ({} when the factory has none)."""
    path = path or root()
    text = accepted_text(path, AGENTS_FILE) if exists(path) else ""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise FactoryError(f"cannot read {os.path.join(path, AGENTS_FILE)}: {exc}") from exc
    for name, entry in data.items():
        where = f"{os.path.join(path, AGENTS_FILE)}: [{name}]"
        if not isinstance(entry, dict) or entry.get("kind") not in AGENT_KINDS:
            raise FactoryError(f"{where} needs kind = one of {', '.join(AGENT_KINDS)}")
        if entry.get("effort") not in (None, *EFFORTS):
            raise FactoryError(f"{where}: effort must be one of {', '.join(EFFORTS)}")
        if any(not isinstance(entry.get(key, ""), str) for key in ("model", "note")):
            raise FactoryError(f"{where}: model and note must be text")
    return data


def describe_agent(name, entry):
    """One line for a list: `sonnet-high: Claude Code, sonnet, high. Fast.`"""
    effort = entry.get("effort") or ("effort chosen at the hire" if entry["kind"] in ("claude", "agy") else None)
    what = ", ".join(x for x in (AGENT_KINDS[entry["kind"]], entry.get("model"), effort) if x)
    return f"{name}: {what}." + (f" {entry['note']}" if entry.get("note") else "")


# ---- skills -----------------------------------------------------------------


def skill_description(folder):
    """The description in a skill's SKILL.md front matter ('' when it has none)."""
    try:
        with open(os.path.join(folder, "SKILL.md"), encoding="utf-8") as fh:
            head = fh.read(4000)
    except OSError:
        return ""
    found = re.search(r"^description:\s*(.+)$", head, re.MULTILINE)
    return found.group(1).strip().strip("\"'") if found else ""


def skills(path=None, accepted=False):
    """{name: description} of the factory's shared skills; with `accepted`, only committed ones."""
    path = path or root()
    base = os.path.join(path, "skills")
    try:
        names = sorted(n for n in os.listdir(base) if os.path.isfile(os.path.join(base, n, "SKILL.md")))
    except OSError:
        return {}
    if accepted:
        names = [n for n in names if accepted_text(path, f"skills/{n}/SKILL.md")]
    return {n: skill_description(os.path.join(base, n)) for n in names}


def import_skill(path, folder, name):
    """Propose one skill for the factory, on its own: a copy the human accepts or rejects."""
    _require(path)
    check_name(name)
    if not os.path.isfile(os.path.join(folder, "SKILL.md")):
        raise FactoryError(f"{folder} has no SKILL.md to import")
    dest = os.path.join(path, "skills", name)
    _copy_tree(folder, dest)
    return dest


# ---- projects ---------------------------------------------------------------


def project_key(project):
    return re.sub(r"[^A-Za-z0-9_.-]", "-", project)


def index_path(path, project):
    return os.path.join(path, "projects", f"{project_key(project)}.toml")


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


# ---- orchestrator rules ----------------------------------------------------


def rules(path, project):
    """Rule files this project's orchestrator reads: the general ones, then its own project's."""
    out = []
    if not exists(path):
        return out
    for folder in (os.path.join(path, "orchestrator"), os.path.join(path, "orchestrator", project_key(project))):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        out += [os.path.join(folder, n) for n in names if n.endswith(".md")]
    return out


# ---- catalog -----------------------------------------------------


def catalog(path=None):
    """Regenerate CATALOG.md: the three lists a hire is put together from; returns its text."""
    path = path or root()
    _require(path)
    out = ["# Factory catalog", "",
           "Generated by `horchestra-team factory catalog`. A hire puts a member together from three",
           "lists, each kept on its own: a prompt, an agent type and skills",
           "(`hire ROLE --from-factory PROMPT --agent TYPE --skill NAME`). What a prompt names as usual",
           "is a recommendation; the orchestrator picks what fits the work.", "",
           "## Prompts", ""]
    for name in roles(path):
        data = read_role(path, name)
        out += [f"### {name}", ""]
        for key, label in (("purpose", "Purpose"), ("use_when", "Use when"), ("avoid", "Avoid")):
            if data.get(key):
                out.append(f"- {label}: {data[key]}")
        seat = data.get("usual_agent") or " ".join(x for x in (data.get("kind"), data.get("model")) if x)
        if seat:
            out.append(f"- Usual agent: {seat}")
        usual = (data.get("skills") or []) + skill_names(role_dir(path, name)) + (data.get("uses_skills") or [])
        if usual:
            out.append(f"- Usual skills: {', '.join(dict.fromkeys(usual))}")
        if data.get("needs"):
            out.append(f"- Needs from the project: {data['needs']}")
        used = users(path, name)
        out.append("- Used by: " + (", ".join(f"{p}" + (f" (as {m})" if m != name else "") + f" @ {v}"
                                              for p, m, v in used) if used else "no project yet"))
        out.append("")
    types = agent_types(path)
    out += ["## Agent types", ""]
    out += [f"- {describe_agent(name, entry)}" for name, entry in types.items()] or [
        f"None listed: the human adds them in {AGENTS_FILE}. Until then a hire names --kind, --model and --effort."]
    out += ["", "## Skills", "", "Stored here; `horchestra-team factory skills` also lists the kit's.", ""]
    out += [f"- {name}: {text or '(no description)'}" for name, text in skills(path).items()] or ["None yet."]
    out.append("")
    text = "\n".join(out)
    with open(os.path.join(path, "CATALOG.md"), "w") as fh:
        fh.write(text)
    return text


# ---- init -------------------------------------------------------------------


README = """# Factory

Role prompts, skills and orchestrator rules for Horchestra teams. Every new team is staffed
from here (`horchestra-team hire ROLE --from-factory`), and every cycle's retro
proposes improvements, which you accept (`horchestra-team factory accept "..."`)
or reject (`horchestra-team factory reject`).

Only what is true in any project belongs here. If it names a path, a dataset, a
login or a deliverable, it belongs in the project: facts in
`.orchestra/roles/<role>/ROLE.local.md`; MCPs, write paths and permissions in
team.toml. Rules for one project's orchestrator go in `orchestrator/<project>/`.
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
