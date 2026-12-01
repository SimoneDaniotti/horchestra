"""The map's board: the space's task flow and its cycle, as lines of text.

Read-only: it reads `.orchestra/tasks.json` and `.orchestra/cycles/*.json`
of the team whose orchestrator runs in this space, and returns lines the
agent map draws under the agents. Nothing here writes state.
"""

import calendar
import os
import time
import tomllib

import cycles
import explore
import retros
import tasks

TEAM_FILE = "team.toml"
PHASE_SHORT = {"align": "align", "plan": "plan", "implement": "impl", "verify": "verify"}
# Where a subtask sits in the phase grid, and its glyph.
SUBTASK_CELL = {"proposed": ("plan", "?"), "countered": ("plan", "!"), "agreed": ("plan", "✓"),
                "assigned": ("implement", "●"), "reopened": ("implement", "↺"),
                "done": ("verify", "◌"), "verified": ("verify", "✓")}
# What the orchestrator itself does in each phase (members' skills are in their cells).
ORCH_CELL = {"align": "grill", "plan": "tickets", "implement": "assigns", "verify": "review"}
TASK_GLYPH = {"open": "●", "blocked": "!", "done": "✓", "cancelled": "×"}
RECENT_TASKS = 3  # closed tasks shown after the open ones


def find_root(panes):
    """The project root of this space's team: from its orchestrator pane's folder."""
    labelled = [p for p in panes if isinstance(p.get("label"), str) and p["label"].startswith("team:")]
    labelled.sort(key=lambda p: p["label"] != "team:orchestrator")
    for pane in labelled:
        path = os.path.abspath(pane.get("cwd") or pane.get("foreground_cwd") or "")
        while path and path != os.path.dirname(path):
            if os.path.isfile(os.path.join(path, TEAM_FILE)):
                return path
            path = os.path.dirname(path)
    return None


def member_roles(team_file):
    with open(team_file, "rb") as fh:
        return [m["role"] for m in tomllib.load(fh).get("member", []) if isinstance(m, dict) and m.get("role")]


class Board:
    def __init__(self):
        self.root = None
        self.cycle = None
        self.tasks = []
        self.members = []
        self.retro = ""
        self.explorations = []
        self.error = ""

    def refresh(self, panes):
        self.root = find_root(panes) or self.root
        if not self.root:
            return
        try:
            self.cycle = cycles.active(self.root) or cycles.latest(self.root)
            self.tasks = tasks.load(self.root)["tasks"]
            self.members = member_roles(self.team_file)
            self.retro = retro_text(self.root)
            self.explorations = explore.open_ones(self.root)
            self.error = ""
        except (cycles.CycleError, retros.RetroError, explore.ExploreError, tasks.TaskError, OSError, ValueError) as exc:
            self.error = str(exc)[:100]

    @property
    def team_file(self):
        return os.path.join(self.root, TEAM_FILE) if self.root else None

    # ---- tasks --------------------------------------------------------------

    def task_items(self):
        """Open and blocked tasks first, then the most recent closed ones."""
        active = [t for t in self.tasks if t.get("state") in tasks.ACTIVE]
        closed = sorted((t for t in self.tasks if t.get("state") not in tasks.ACTIVE),
                        key=lambda t: t.get("updated", ""), reverse=True)[:RECENT_TASKS]
        return active + closed

    def tasks_for(self, role):
        return [t for t in self.tasks if t.get("role") == role and t.get("state") in tasks.ACTIVE]

    # ---- cycle --------------------------------------------------------------

    def phases(self):
        if not self.cycle:
            return []
        shown = [p for p in cycles.PHASES if p != "closed"]
        return shown[1:] if cycles.size(self.cycle) == "light" else shown

    def gate(self):
        """(text, needs_human) for the cycle's current gate."""
        state = self.cycle
        if not state or state["phase"] == "closed":
            return "closed", False
        amendment = cycles.pending_amendment(state)
        if amendment:  # the frozen plan's phases have no gate of their own, but this one is the human's
            return f"ready for you to approve amendment A{amendment['n']}: {amendment['text']}", True
        todo = cycles.missing(self.root, state, self.members)
        human = cycles.human_gate(state)
        if todo:
            return "needs: " + "; ".join(todo), False
        if human and not cycles.approved(state, state["phase"]):
            return f"ready for you to approve {human}", True
        return "moving on", False

    def subtask_items(self):
        return list(self.cycle["subtasks"]) if self.cycle else []


EXPLORE_GLYPH = {"exploring": "◉", "handed off": "→", "in cycle": "●"}


def explorers(board, number):
    """Who works on an exploration now."""
    return list(dict.fromkeys(t.get("role", "?") for t in board.tasks
                              if t.get("explore") == number and t.get("state") in tasks.ACTIVE))


def explore_items(board):
    """One dict per open exploration, for the map's EXPLORE block."""
    out = []
    for state in board.explorations:
        stage = explore.stage(state)
        live = sum(1 for f in state["findings"] if not f.get("dropped"))
        if stage == "exploring":
            who = ", ".join(explorers(board, state["id"])) or "nobody on it"
            note = f"{who} · {live} finding{'s' * (live != 1)}"
        elif stage == "handed off":
            note = "handed off · needs a cycle"
        else:
            note = f"being checked in cycle {explore.current_cycles(state)[-1]:03d}"
        out.append({"key": f"explore:{state['id']}", "title": f"{state['id']:03d} {state['title']}",
                    "status": "now" if stage == "exploring" else "next", "glyph": EXPLORE_GLYPH[stage],
                    "note": note, "human": False})
    return out


def explore_fields(board, number):
    """(label, text) pairs for the details box of one exploration."""
    state = next((s for s in board.explorations if s["id"] == number), None)
    if state is None:
        return []
    fields = [("stage", f"{explore.stage(state)} · nothing here is final"),
              ("who", ", ".join(explorers(board, number)) or "nobody")]
    kept = explore.sections(board.root, state)
    for key, label in (("question", "asks"), ("handoff", "handoff")):
        text = " ".join(cycles.COMMENT_RE.sub("", kept.get(key) or "").split())
        if text:
            fields.append((label, text))
    return fields + [(f"F{f['n']}", f["text"]) for f in state["findings"] if not f.get("dropped")]


def explore_view(board, number):
    """`horchestra-team view` arguments for an exploration's findings.md."""
    state = next((s for s in board.explorations if s["id"] == number), None)
    if state is None:
        return []
    heading = "Findings" if explore.stage(state) == "exploring" else "Handoff"
    return [os.path.relpath(explore.doc_path(board.root, state), board.root), "--heading", heading]


def retro_text(root, now=None):
    """The map's retro line: the open retro, or the cycles waiting and when one is due."""
    current = retros.active(root)
    if current:
        n = len(current["cycles"])
        return f"retro {current['id']:03d} open over {n} cycle{'s' * (n != 1)}"
    every = retros.EVERY_HOURS
    try:
        import tomllib
        with open(os.path.join(root, TEAM_FILE), "rb") as fh:
            every = tomllib.load(fh).get("retro_every_hours", every)
    except (OSError, ValueError, ImportError):
        pass
    waiting, hours, due = retros.due(root, every, now)
    if not waiting:
        return ""
    n = len(waiting)
    if due:
        return f"retro due now · {n} cycle{'s' * (n != 1)}"
    left = f"due in {max(0.0, every - hours):.1f}h"
    return f"retro: {n} closed cycle{'s' * (n != 1)} waiting · {left}"


def age(stamp, now=None):
    try:
        then = calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return ""
    minutes = max(0, int(((time.time() if now is None else now) - then) // 60))
    return f"{minutes}m" if minutes < 60 else f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // 1440}d"


def fit(text, width):
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def task_words(task):
    """What a task line says: the result once it is closed, else the brief."""
    if task.get("state") in ("done", "blocked", "cancelled") and task.get("summary"):
        return task["summary"]
    return task.get("text", "")


def task_head(task, now=None):
    glyph = TASK_GLYPH.get(task.get("state"), "?")
    sub = f" s{task['subtask']}" if task.get("subtask") else ""
    return f"{glyph} #{task['id']:<3} {task.get('role', '?'):<10}{age(task.get('updated'), now):>4}{sub} "


def task_line(task, width, now=None):
    return fit(task_head(task, now) + task_words(task), width)


def task_block(task, width, rows, now=None):
    """The selected task: its head, then its words wrapped over up to `rows` lines."""
    head = task_head(task, now)
    words, lines, line = task_words(task).split(), [], head
    for word in words:
        if len(line) + len(word) + (1 if line.strip() else 0) > width and line.strip():
            lines.append(line)
            line = " " * 6 + word
        else:
            line = (line + " " + word) if line and not line.endswith(" ") else line + word
    lines.append(line)
    if len(lines) > rows:
        lines = lines[:rows]
        lines[-1] = fit(lines[-1] + " …", width)
    return [fit(x, width) for x in lines]


def strip(board, width):
    """The phase strip: ● done ─ ◉ current ─ ○ to come."""
    if not board.cycle:
        return ""
    current = board.cycle["phase"]
    order = board.phases()
    index = order.index(current) if current in order else len(order)
    parts = [("●" if i < index else "◉" if i == index else "○") + " " + PHASE_SHORT[p]
             for i, p in enumerate(order)]
    return fit(" ─ ".join(parts), width)


def phase_cells(board):
    """{phase: [(owner, "1✓"), ...]} plus the orchestrator's job in the current phase."""
    state = board.cycle
    order = board.phases()
    cells = {p: [] for p in order}
    started = state["phase"] in ("implement", "verify", "closed")
    for s in state["subtasks"]:
        phase, glyph = SUBTASK_CELL.get(s["status"], ("plan", "?"))
        if started and s["status"] == "agreed":
            phase, glyph = "implement", "·"
        if phase not in cells:
            phase = order[0]
        cells[phase].append((s["owner"], f"{s['n']}{glyph}"))
    return cells


PLAN_HEADING = {"align": "Goal", "plan": "Subtasks", "implement": "Subtasks", "verify": "Verification log"}


def plan_heading(board, phase):
    """Where in plan.md a phase's part starts."""
    if phase == "plan" and cycles.size(board.cycle) == "light":
        return "Goal"  # align happens inside plan
    return PLAN_HEADING.get(phase)


def phase_progress(state, phase):
    """How far the subtasks are through `phase`, e.g. "5/7" ("" when that says nothing)."""
    reached = {"plan": ("agreed", "assigned", "done", "verified", "reopened"),
               "implement": ("done", "verified"), "verify": ("verified",)}.get(phase)
    subs = state["subtasks"]
    if not reached or not subs:
        return ""
    return f"{sum(1 for s in subs if s['status'] in reached)}/{len(subs)}"


def phase_note(board, phase):
    """One short line on what the current phase is doing (it fits a narrow map)."""
    state = board.cycle
    if board.gate()[1]:
        return "! your approval: y y"
    if phase == "align":
        return "agreeing goal and decisions"
    progress = phase_progress(state, phase)
    if phase == "plan":
        if progress and not progress.startswith("0/"):
            return f"subtasks · {progress} agreed"
        return "agreeing goal and subtasks" if cycles.size(state) == "light" else "splitting into subtasks"
    text, word = {"implement": ("building", "done"), "verify": ("reviewing", "verified")}.get(phase, ("", ""))
    return f"{text} · {progress} {word}" if progress else text


def cycle_phases(board):
    """One dict per phase for the cycle graph: title, state, skill line, chips, gate."""
    state = board.cycle
    if not state:
        return []
    order = board.phases()
    current = state["phase"]
    index = order.index(current) if current in order else len(order)
    cells = phase_cells(board)
    gate, human = board.gate()
    out = []
    for i, phase in enumerate(order):
        status = "done" if i < index else "now" if i == index else "next"
        light_plan = cycles.size(state) == "light" and phase == "plan"
        skill = "grill-with-docs + to-tickets" if light_plan else cycles.SKILLS[phase][0]
        chips = {}
        for owner, mark in cells[phase]:
            chips.setdefault(owner, []).append(mark)
        line = "  ".join(f"{o} {' '.join(m)}" for o, m in chips.items())
        if status == "now":
            job = "grill" if light_plan else ORCH_CELL[phase]
            line = (f"orch {job}" + (f"  {line}" if line else ""))
        approve = cycles.human_gate(state, phase)
        out.append({"key": "phase:" + phase, "phase": phase, "title": phase.upper(),
                    "status": status, "skill": skill, "chips": line,
                    "note": phase_note(board, phase) if status == "now" else "",
                    "human": status == "now" and human, "approves": approve,
                    "gate": gate if status == "now" else ""})
    return out


def phase_fields(board, phase):
    """(label, text) pairs for the details box of one phase."""
    item = next((p for p in cycle_phases(board) if p["phase"] == phase), None)
    if item is None:
        return []
    state = board.cycle
    fields = [("phase", f"{phase} · {item['status']} · double-click: read plan.md"), ("skill", item["skill"])]
    kept = cycles.sections(board.root, state)
    merged = cycles.size(state) == "light" and phase == "plan"
    for key, label, owner in cycles.SECTIONS:
        if owner == phase or (merged and owner == "align"):
            text = " ".join(cycles.COMMENT_RE.sub("", kept.get(key) or "").split())
            if text:
                fields.append(({"decisions": "decide"}.get(key, key), text))
    if item["approves"]:
        when = next((a for a in state["approvals"] if a["phase"] == phase), None)
        fields.append(("you", f"approve {item['approves']}" + (f" (done {when['at']} via {when['route']})" if when else "")))
    if item["gate"]:
        fields.append(("gate", item["gate"] + (" · y y approves" if item["human"] else "")))
    for owner, mark in phase_cells(board).get(phase, []):
        n = int("".join(ch for ch in mark if ch.isdigit()))
        sub = next(s for s in state["subtasks"] if s["n"] == n)
        fields.append((f"#{n}", f"{owner} · {sub['status']} · {sub['deliverable']}"))
    return fields


def plan_rel(board):
    """plan.md relative to the project root, for the file viewer."""
    return os.path.relpath(cycles.plan_path(board.root, board.cycle), board.root) if board.cycle else None


def grid(board, width):
    """Agent × phase rows: which subtask each agent holds in which phase."""
    state = board.cycle
    if not state:
        return []
    order = board.phases()
    col = max(5, min(8, (width - 11) // max(1, len(order))))
    rows = [" " * 11 + "".join(fit(PHASE_SHORT[p], col - 1).ljust(col) for p in order)]
    owners = ["orchestrator"] + list(dict.fromkeys(s["owner"] for s in state["subtasks"]))
    started = state["phase"] in ("implement", "verify", "closed")
    for owner in owners:
        cells = {p: "" for p in order}
        if owner == "orchestrator":
            if state["phase"] in cells:
                light_plan = cycles.size(state) == "light" and state["phase"] == "plan"
                cells[state["phase"]] = "grill" if light_plan else ORCH_CELL[state["phase"]]
        for s in state["subtasks"]:
            if s["owner"] != owner:
                continue
            phase, glyph = SUBTASK_CELL.get(s["status"], ("plan", "?"))
            if started and s["status"] == "agreed":
                phase, glyph = "implement", "·"  # agreed, waiting for its turn
            if phase not in cells:
                phase = order[0]
            cells[phase] = (cells[phase] + " " if cells[phase] else "") + f"{s['n']}{glyph}"
        label = "orch" if owner == "orchestrator" else owner
        rows.append(fit(label, 10).ljust(11) + "".join(fit(cells[p], col - 1).ljust(col) for p in order))
    return [fit(r, width) for r in rows]


def subtask_fields(board, n):
    """(label, text) pairs for the details box."""
    state = board.cycle
    s = next((x for x in state["subtasks"] if x["n"] == n), None) if state else None
    if s is None:
        return []
    fields = [("owner", f"{s['owner']} · {s['status']}"), ("does", s["deliverable"]), ("check", s["check"])]
    if s.get("check_cmd"):
        fields.append(("cmd", s["check_cmd"]))
    if s.get("evidence"):
        fields.append(("proof", s["evidence"]))
    log = [v["text"] for v in state["verification"] if v["n"] == n]
    if log:
        fields.append(("review", log[-1]))
    if s.get("tasks"):
        fields.append(("tasks", ", ".join(f"#{t}" for t in s["tasks"])))
    return fields


def task_fields(task):
    fields = [("owner", f"{task.get('role', '?')} · {task.get('state', '?')}"), ("task", task.get("text", ""))]
    if task.get("summary"):
        fields.append(("result", task["summary"]))
    return fields
