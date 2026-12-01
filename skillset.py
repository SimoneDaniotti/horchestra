"""What an agent runs with (system prompt, skills, MCP servers), for the map's `e` panel.

Claude Code writes each session's system prompt, instruction files, model,
skills and MCP servers (those that failed too) to the session's transcript; `Listing` follows it there, so no
agent has to print them. The format is Claude Code's own and undocumented:
whatever is not recognised is ignored, and without a list the panel shows
what Horchestra assigned instead, labelled so. Read-only.
"""

import json
import os
import re

import roles

MARKS = (b'"skill_listing"', b'"deferred_tools_delta"', b'"compact_boundary"', b'"prompt_snapshot"',
         b'"type":"instructions"', b'"type": "instructions"', b'"marketingName"')
SIGN_IN = {"authenticate", "complete_authentication"}  # a server with only these waits for a sign-in
PROMPT_HEADING = "System prompt"
TOOL_RE = re.compile(r"mcp__(.+?)__(.+)")


def _names(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def server_name(text):
    """One spelling for a server: the transcript has `claude.ai Gmail` and `claude_ai_Gmail`."""
    return re.sub(r"^claude[._]ai[ _]", "", text).replace("_", " ")


class Listing:
    """The skills and MCP servers one transcript records, read as it grows."""

    def __init__(self, path):
        self.path = path
        self.reset()

    def reset(self):
        self.offset = 0
        self.skills = None  # None until the transcript lists them
        self.tools = {}  # server -> its tool names
        self.failed, self.pending = [], []
        self.model = ""
        self.prompt = ""  # the system prompt as the model gets it
        self.files = []  # [(path, text)]: CLAUDE.md, AGENTS.md and the like

    def poll(self):
        try:
            size = os.path.getsize(self.path)
            if size < self.offset:
                self.reset()  # replaced or truncated
            if size == self.offset:
                return self
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                for line in fh:
                    if not line.endswith(b"\n"):
                        break  # still being written
                    self.offset += len(line)
                    if any(m in line for m in MARKS):
                        self._take(line)
        except OSError:
            pass
        return self

    def _take(self, line):
        try:
            doc = json.loads(line)
        except ValueError:
            return
        if not isinstance(doc, dict):
            return
        if doc.get("subtype") == "compact_boundary":
            self.tools = {}  # everything is listed again after a compaction
            return
        a = doc.get("attachment")
        if not isinstance(a, dict):
            return
        if a.get("type") == "skill_listing":
            kept = [] if a.get("isInitial") else self.skills or []
            self.skills = list(dict.fromkeys(kept + _names(a.get("names"))))
        elif a.get("type") == "prompt_snapshot":
            self.prompt = "\n\n".join(_names(a.get("systemPrompt"))) or self.prompt
        elif a.get("type") == "instructions":
            files = a.get("files") if isinstance(a.get("files"), list) else []
            self.files = [(f["path"], f["content"]) for f in files if isinstance(f, dict)
                          and isinstance(f.get("path"), str) and isinstance(f.get("content"), str)]
        elif a.get("type") == "model":
            identity = a.get("identity") if isinstance(a.get("identity"), dict) else {}
            self.model = str(identity.get("marketingName") or self.model)
        elif a.get("type") == "deferred_tools_delta":
            for name in _names(a.get("addedNames")):
                m = TOOL_RE.fullmatch(name)
                if m:
                    self.tools.setdefault(server_name(m[1]), set()).add(m[2])
            for name in _names(a.get("removedNames")):
                m = TOOL_RE.fullmatch(name)
                if m and m[1] and server_name(m[1]) in self.tools:
                    self.tools[server_name(m[1])].discard(m[2])
            if isinstance(a.get("failedMcpServers"), list):
                self.failed = [server_name(n) for n in _names(a["failedMcpServers"])]
            if isinstance(a.get("pendingMcpServers"), list):
                self.pending = [server_name(n) for n in _names(a["pendingMcpServers"])]

    def servers(self):
        """[(state, name)], failed first; state: failed, sign-in, pending or ok."""
        live = {n: t for n, t in self.tools.items() if t}
        rows = [("failed", n) for n in sorted(set(self.failed) - set(live))]
        rows += [("pending", n) for n in sorted(set(self.pending) - set(live) - set(self.failed))]
        rows += [("sign-in" if t <= SIGN_IN else "ok", n) for n, t in sorted(live.items(), key=lambda i: i[0].lower())]
        return rows

    def failures(self):
        return [n for state, n in self.servers() if state == "failed"]


def prompt_document(name, prompt, files):
    """A Markdown page with everything the agent is told when it starts."""
    parts = [f"# {PROMPT_HEADING}", "", f"What {name} is told, as recorded when its session started.", "", prompt]
    for path, text in files:
        parts += ["", f"# {os.path.basename(path)}", "", f"From `{path}`.", "", text]
    return "\n".join(parts) + "\n"


def typed_only(folder):
    """Whether only the human can call the skill in `folder`."""
    try:
        with open(os.path.join(folder, "SKILL.md")) as fh:
            head = re.match(r"---\s*\n(.*?)\n---", fh.read(4096), re.S)
    except OSError:
        return False
    return bool(head and re.search(r"^disable-model-invocation:\s*true\s*$", head[1], re.M))


def on_disk(base):
    """Skill names in a `.claude/skills` folder."""
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return []
    return [n for n in (roles.skill_name(os.path.join(base, e)) for e in entries) if n]


def collapse(names):
    """Names with a common prefix as one entry: `openspec ×6`."""
    heads = {}
    for n in names:
        heads.setdefault(re.split(r"[-:]", n)[0], []).append(n)
    out = []
    for n in names:
        head = re.split(r"[-:]", n)[0]
        group = heads.get(head)
        if group and len(group) >= 3:
            out.append(f"{head} ×{len(group)}")
            heads[head] = None
        elif group is not None:
            out.append(n)
    return out


def groups(skills, others=(), kit=(), typed=(), own=(), project=(), user=(), denied=()):
    """[(title, names)] for one agent, what sets it apart first; "EVERYONE" is last.

    `others` are the lists of the space's other agents. A skill some of them
    lack belongs to this agent's role even when it is the project's or yours.
    """
    blocked = [s for s in skills if any(roles._glob_match(p, s) for p in denied)]
    left = [s for s in skills if s not in blocked]
    apart = set(own) | set(kit) | {s for s in left if any(s not in o for o in others)}
    out = []
    for title, want in (("BY ROLE", apart), ("PROJECT", set(project)), ("YOURS", set(user))):
        took = [s for s in left if s in want]
        left = [s for s in left if s not in want]
        if title == "BY ROLE":
            took += ["/" + t for t in typed if t not in took
                     and not any(roles._glob_match(p, t) for p in denied)]
        if took:
            out.append((title, took))
    if blocked:
        out.append(("NOT ALLOWED", blocked))
    if left:
        out.append(("EVERYONE", left))
    return out


def lines(found, servers, assigned=False, unfolded=False, width=34):
    """[(text, style)] for the panel."""
    out = []
    if assigned:
        out.append(("assigned by Horchestra; this agent's own list is not recorded", "dim"))
    for title, names in found:
        if title == "EVERYONE" and not unfolded:
            count = str(len(names))
            out.append((title + " " * max(1, width - len(title) - len(count) - 2) + count + " ▸", "fold"))
            continue
        if title == "EVERYONE":
            out.append((title + " ▾", "fold"))
        else:
            out.append((title, "accent"))
            names = collapse(names)
        out.append((names, None))
    if not found:
        out.append(("no skills recorded", "dim"))
    if servers:
        out.append(("MCP", "accent"))
        for state, name in servers:
            mark, note, style = {"ok": ("✓", "", None), "failed": ("!", " failed", "needs"),
                                 "sign-in": ("·", " needs sign-in", "dim"),
                                 "pending": ("…", " connecting", "dim")}[state]
            out.append((f" {mark} {name}{note}", style))
    flat = []
    for text, style in out:
        if not isinstance(text, list):
            flat.append((text, style))
            continue
        row = ""
        for n in text:
            if row and len(row) + len(n) + 2 > width:
                flat.append((row, style))
                row = ""
            row += ("  " if row else " ") + n
        if row:
            flat.append((row, style))
    return flat
