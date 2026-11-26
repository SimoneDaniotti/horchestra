"""The map's board: the space's task flow and its cycle, as lines of text.

Read-only: it reads `.orchestra/tasks.json` and `.orchestra/cycles/*.json`
of the team whose orchestrator runs in this space, and returns lines the
agent map draws under the agents. Nothing here writes state.
"""

import os
import time

import cycles
import tasks

TEAM_FILE = "team.toml"
PHASE_SHORT = {"align": "align", "plan": "plan", "implement": "impl", "verify": "verify", "retro": "retro"}
# Where a subtask sits in the phase grid, and its glyph.
SUBTASK_CELL = {"proposed": ("plan", "?"), "countered": ("plan", "!"), "agreed": ("plan", "✓"),
                "assigned": ("implement", "●"), "reopened": ("implement", "↺"),
                "done": ("verify", "◌"), "verified": ("verify", "✓")}
# What the orchestrator itself does in each phase (members' skills are in their cells).
ORCH_CELL = {"align": "grill", "plan": "tickets", "implement": "assigns", "verify": "review", "retro": "retro"}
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


class Board:
    def __init__(self):
        self.root = None
        self.cycle = None
        self.tasks = []
        self.error = ""

    def refresh(self, panes):
        self.root = find_root(panes) or self.root
        if not self.root:
            return
        try:
            self.cycle = cycles.active(self.root) or cycles.latest(self.root)
            self.tasks = tasks.load(self.root)["tasks"]
            self.error = ""
        except (cycles.CycleError, tasks.TaskError, OSError, ValueError) as exc:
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
        todo = cycles.missing(self.root, state, sorted({s["owner"] for s in state["subtasks"]}))
        human = cycles.human_gate(state)
        if todo:
            return "needs: " + "; ".join(todo), False
        if human and not cycles.approved(state, state["phase"]):
            return f"ready for you to approve {human}", True
        return "moving on", False

    def subtask_items(self):
        return list(self.cycle["subtasks"]) if self.cycle else []


def age(stamp, now=None):
    try:
        then = time.mktime(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except (TypeError, ValueError):
        return ""
    minutes = max(0, int(((time.time() if now is None else now) - then) // 60))
    return f"{minutes}m" if minutes < 60 else f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // 1440}d"


def fit(text, width):
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def task_line(task, width, now=None):
    glyph = TASK_GLYPH.get(task.get("state"), "?")
    sub = f" s{task['subtask']}" if task.get("subtask") else ""
    head = f"{glyph} #{task['id']:<3} {task.get('role', '?'):<10}{age(task.get('updated'), now):>4}{sub} "
    return fit(head + task.get("text", ""), width)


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


def grid(board, width):
    """Agent × phase rows: which subtask each agent holds in which phase."""
    state = board.cycle
    if not state:
        return []
    order = board.phases()
    col = max(5, min(8, (width - 11) // max(1, len(order))))
    rows = [" " * 11 + "".join(fit(PHASE_SHORT[p], col - 1).ljust(col) for p in order)]
    owners = ["orchestrator"] + list(dict.fromkeys(s["owner"] for s in state["subtasks"]))
    started = state["phase"] in ("implement", "verify", "retro", "closed")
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
