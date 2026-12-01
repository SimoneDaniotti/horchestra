"""Cycles: one macro task through align, plan, implement and verify.

State lives in `.orchestra/cycles/<NNN>.json` and is changed under a lock,
like tasks.json. `docs/cycles/<NNN>-<slug>/plan.md` is rendered from it on
every change; only its free-text sections (Goal, Decisions, Team) are
written by agents, between markers that the renderer keeps. A closed cycle
waits for the next retro (retros.py), which covers every cycle closed since
the last one.

Pure state and files: no Herdr, no messaging. team.py runs the commands,
checks who may call them, and tells the agents.
"""

import calendar
import contextlib
import fcntl
import fnmatch
import json
import os
import re
import time

FOLDER = os.path.join(".orchestra", "cycles")
DOCS = os.path.join("docs", "cycles")
PHASES = ("align", "plan", "implement", "verify", "closed")
# Phases whose gate needs the human: what they approve.
HUMAN_GATES = {"align": "the alignment", "plan": "the plan (this freezes it)", "verify": "the results"}
# A light cycle (the default) merges align into plan and needs one approval,
# the plan; implement and verify then run on their own. A full cycle has all
# three approvals, for results the human will defend.
SIZES = ("light", "full")
LIGHT_GATES = ("plan",)
CHECK_TIMEOUT = 900  # seconds an acceptance check command may run
CHECK_TAIL = 15  # output lines kept from a check run
# The one skill each phase runs, and who runs it.
SKILLS = {"align": ("grill-with-docs", "orchestrator, with the human"),
          "plan": ("to-tickets", "orchestrator"),
          "implement": ("tdd", "members"),
          "verify": ("code-review", "orchestrator")}
# Free-text sections: (key, heading, phase that fills it).
SECTIONS = (("goal", "Goal", "align"), ("decisions", "Decisions", "align"),
            ("team", "Team", "plan"))
# What a fresh reviewer answers about the plan before the human sees it.
REVIEW = (("goal", "Serves the goal?"), ("complete", "Complete?"), ("safe", "Safe?"),
          ("buildable", "Buildable first time?"))
# Cycles started under these rules need files per subtask and a plan review;
# older ones (no "rules") keep the rules they were planned with.
RULES = 2
SUBTASK_STATES = ("proposed", "countered", "agreed", "assigned", "done", "verified", "reopened")
MARK = "<!-- horchestra:section {} -->"
END = "<!-- /horchestra:section -->"
SECTION_RE = re.compile(r"<!-- horchestra:section (\w+) -->\n?(.*?)<!-- /horchestra:section -->", re.S)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
HINTS = {
    "goal": "One paragraph: the question, and what counts as done.",
    "decisions": "One line per decision from the grilling (D1, D2, ...), with links to ADRs.",
    "team": "One line per role: role, where its profile comes from, why it is on this cycle.",
}


class CycleError(Exception):
    pass


def stamp(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def slug(title):
    words = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return words[:40].rstrip("-") or "cycle"


def _path(root, number):
    return os.path.join(root, FOLDER, f"{number:03d}.json")


def numbers(root):
    try:
        names = os.listdir(os.path.join(root, FOLDER))
    except OSError:
        return []
    return sorted(int(n[:-5]) for n in names if re.fullmatch(r"\d{3,}\.json", n))


def load(root, number):
    try:
        with open(_path(root, number)) as fh:
            state = json.load(fh)
    except FileNotFoundError:
        raise CycleError(f"no cycle {number:03d}") from None
    except (OSError, ValueError) as exc:
        raise CycleError(f"cannot read cycle {number:03d}: {exc}") from exc
    if not isinstance(state, dict) or state.get("phase") not in PHASES + ("retro",):
        raise CycleError(f"{_path(root, number)} is not a Horchestra cycle file")
    if state["phase"] == "retro":  # from before retros left the cycle: closed, awaiting a retro
        state["phase"] = "closed"
    return state


def active(root):
    """The open cycle (phase before `closed`), or None."""
    for number in reversed(numbers(root)):
        state = load(root, number)
        if state["phase"] != "closed":
            return state
    return None


def latest(root):
    found = numbers(root)
    return load(root, found[-1]) if found else None


def folder(root, state):
    return os.path.join(root, DOCS, f"{state['id']:03d}-{state['slug']}")


def plan_path(root, state):
    return os.path.join(folder(root, state), "plan.md")


@contextlib.contextmanager
def editing(root, number):
    """Lock, read the cycle, yield it for changes, write it and plan.md back."""
    path = _path(root, number)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(os.path.join(os.path.dirname(path), ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = load(root, number)
            yield state
            _write(root, state)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(root, state):
    path = _path(root, state["id"])
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)
    write_plan(root, state)
    write_sessions(root, state)


def log(state, event, now=None):
    state.setdefault("log", []).append({"at": stamp(now), "event": event})


def size(state):
    return state.get("size", "full")


def human_gate(state, phase=None):
    """What the human approves to leave `phase` (default: the current one), or None."""
    phase = phase or state["phase"]
    if size(state) == "light" and phase not in LIGHT_GATES:
        return None
    return HUMAN_GATES.get(phase)


def skill(state):
    """(skill, who) for the current phase."""
    if size(state) == "light" and state["phase"] == "plan":
        return "grill-with-docs, then subtasks in to-tickets form", "orchestrator, with the human"
    return SKILLS.get(state["phase"], ("-", "-"))


def start(root, title, now=None, size="light", seed=None):
    """Open a cycle. `seed` ({explore, title, findings}) carries an exploration's claims into align."""
    title = " ".join(str(title).split())
    if not title:
        raise CycleError("a cycle needs a title")
    if size not in SIZES:
        raise CycleError(f"size must be one of {', '.join(SIZES)}")
    os.makedirs(os.path.join(root, FOLDER), exist_ok=True)
    with open(os.path.join(root, FOLDER, ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            current = active(root)
            if current:
                raise CycleError(f"cycle {current['id']:03d} \"{current['title']}\" is still open "
                                 f"(phase {current['phase']}); close it first")
            found = numbers(root)
            state = {"id": (found[-1] + 1) if found else 1, "title": title, "slug": slug(title),
                     "size": size, "phase": "align" if size == "full" else "plan",
                     "started": stamp(now), "approvals": [], "subtasks": [],
                     "amendments": [], "adhoc": [], "verification": [], "frozen_at": None,
                     "rules": RULES, "reviews": [], "handovers": []}
            if seed:
                state["seed"] = seed
            log(state, f"started ({size})" + (f" from exploration {seed['explore']:03d}" if seed else ""), now)
            _write(root, state)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    return state


# ---- plan.md ----------------------------------------------------------------


def read_sections(text):
    return {key: body.strip("\n") for key, body in SECTION_RE.findall(text or "")}


def filled(text):
    """True when a section holds more than its hint comment and whitespace."""
    return bool(COMMENT_RE.sub("", text or "").strip())


def sections(root, state):
    try:
        with open(plan_path(root, state)) as fh:
            return read_sections(fh.read())
    except OSError:
        return {}


def _cell(text):
    return " ".join(str(text or "").split()).replace("|", "\\|") or "-"


def render(state, kept):
    phase = state["phase"]
    head = [f"# Cycle {state['id']:03d}: {state['title']}", ""]
    info = [f"Size: {size(state)}", f"Phase: {phase}"]
    if phase in SKILLS:
        name, who = skill(state)
        info.append(f"Skill: {name} ({who})")
    if state.get("frozen_at"):
        info.append(f"Frozen at: {state['frozen_at']}")
    head += [" · ".join(info), "",
             "<!-- Generated by Horchestra from .orchestra/cycles/"
             f"{state['id']:03d}.json. Edit only inside the section markers; "
             "change the rest with `horchestra-team cycle ...`. -->", ""]

    def section(key, heading):
        body = kept.get(key)
        if body is None:
            body = f"<!-- {HINTS[key]} -->"
        return [f"## {heading}", MARK.format(key), body, END, ""]

    seed = state.get("seed")
    if seed:
        head += [f"## Claims from exploration {seed['explore']:03d}", "",
                 f"Found while exploring \"{seed['title']}\" (docs/explore/), unconfirmed. "
                 + (f"Read its Handoff section: {seed['doc']}. " if seed.get("doc") else "") + "The alignment "
                 "says in Decisions, by number, what this cycle does with each one: an acceptance check "
                 "that confirms it, or out of scope and why.", ""]
        head += [f"- **F{f['n']}**: {f['text']}" + (f" Evidence: {f['evidence']}" if f.get("evidence") else "")
                 for f in seed["findings"]]
        head.append("")
    out = head + section("goal", "Goal") + section("decisions", "Decisions") + section("team", "Team")
    out += ["## Subtasks", ""]
    if state["subtasks"]:
        out += ["| # | Owner | Deliverable | Acceptance check | Needs | Status |",
                "|---|---|---|---|---|---|"]
        for s in state["subtasks"]:
            needs = ", ".join(str(n) for n in s.get("needs") or []) or "-"
            status = s["status"] + (f" (tasks {', '.join('#' + str(t) for t in s['tasks'])})"
                                    if s.get("tasks") else "")
            out.append(f"| {s['n']} | {_cell(s['owner'])} | {_cell(s['deliverable'])} | "
                       f"{_cell(s['check'])} | {needs} | {status} |")
        notes = [f"- {s['n']} countered by {s['owner']}: {s['counter']}"
                 for s in state["subtasks"] if s["status"] == "countered" and s.get("counter")]
        notes += [f"- {s['n']} check command: `{s['check_cmd']}`" for s in state["subtasks"] if s.get("check_cmd")]
        notes += [f"- {s['n']} files: " + ", ".join(f"`{p}`" for p in s["files"])
                  for s in state["subtasks"] if s.get("files")]
        notes += [f"- {s['n']} evidence: {s['evidence']}" for s in state["subtasks"] if s.get("evidence")]
        out += ([""] + notes) if notes else []
    else:
        out.append("None yet (`horchestra-team cycle subtask add`).")
    out.append("")
    if state.get("rules"):
        out += ["## Plan review", ""]
        for r in state.get("reviews") or []:
            out.append(f"- {r['at']} by {r['by']}, subtasks {', '.join(map(str, r['subtasks']))}")
            out += [f"  - {label} {r['answers'][key]}" for key, label in REVIEW]
        out += [] if state.get("reviews") else ["Not reviewed yet (`horchestra-team cycle review`)."]
        out.append("")
    if state.get("handovers"):
        out += ["## Handovers", ""]
        out += [f"- {h['at']}: {h['next']}" for h in state["handovers"]] + [""]
    out += ["## Amendments", ""]
    out += [f"- A{a['n']} ({'approved ' + a['approved'] if a.get('approved') else 'awaiting approval'}): "
            f"{a['text']}" for a in state["amendments"]] or ["None."]
    out += ["", "## Verification log", ""]
    out += [f"- {v['n']}: {v['text']} ({v['at']})" for v in state["verification"]] or ["Nothing verified yet."]
    out += ["", "## Ad-hoc work", ""]
    out += [f"- #{a['task']} {a['role']}: {a['text']}" for a in state["adhoc"]] or ["None."]
    out.append("")
    if phase == "closed":
        out += ["## Process cost", "", cost_line(state), ""]
        retro = state.get("retro")
        out += ["## Retro", "", f"Covered by retro {retro:03d} (docs/retros/)." if retro
                else "Waits for the next retro, with the other cycles closed since the last one.", ""]
    out += ["## Approvals", ""]
    out += [f"- {a['phase']}: {HUMAN_GATES.get(a['phase'], a['phase'])} approved {a['at']} "
            f"via {a['route']}" for a in state["approvals"]] or ["None yet."]
    out.append("")
    return "\n".join(out)


def write_plan(root, state):
    path = plan_path(root, state)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = render(state, sections(root, state))
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)


# ---- sessions ---------------------------------------------------------------


def note_sessions(state, current, now=None):
    """Add the team's current conversations [(role, kind, session)] to the record.

    A row is never dropped: a fired member's or a respawned member's earlier
    conversation stays listed until a retro has read it.
    """
    rows = state.setdefault("sessions", [])
    for role, kind, session in current:
        if not session:
            continue
        row = next((r for r in rows if r["session"] == session), None)
        if row is None:
            rows.append({"role": role, "kind": kind, "session": session,
                         "first_seen": stamp(now), "last_seen": stamp(now)})
        else:
            row["last_seen"] = stamp(now)
            row.pop("ended", None)


def end_sessions(state, role, now=None):
    for row in state.get("sessions", []):
        if row["role"] == role and not row.get("ended"):
            row["ended"] = stamp(now)


def sessions_path(root, state):
    return os.path.join(folder(root, state), "sessions.toml")


def write_sessions(root, state):
    rows = state.get("sessions") or []
    if not rows:
        return
    out = [f"# Conversations that took part in cycle {state['id']:03d}, for the retro that covers it.",
           "# Written by Horchestra; `horchestra-team cycle sessions` shows where each one is.", ""]
    for r in rows:
        out.append("[[session]]")
        for key in ("role", "kind", "session", "first_seen", "last_seen", "ended"):
            if r.get(key):
                out.append(f"{key} = {json.dumps(r[key])}")
        out.append("")
    path = sessions_path(root, state)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write("\n".join(out))
    os.replace(tmp, path)


# ---- gates ------------------------------------------------------------------


def _when(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def process_cost(state, now=None):
    """What the process itself cost: minutes per phase, approvals, reopens, tasks."""
    now = time.time() if now is None else now
    marks = [(_when(state["started"]), "align" if size(state) == "full" else "plan")]
    marks += [(_when(e["at"]), e["event"][6:]) for e in state.get("log", []) if e["event"].startswith("phase ")]
    end = next((t for t, p in marks if p == "closed"), now)
    phases = {}
    for (t, phase), (t2, _) in zip(marks, marks[1:] + [(end, None)]):
        if phase != "closed":
            phases[phase] = phases.get(phase, 0) + max(0, t2 - t)
    reopens = sum(1 for v in state["verification"] if v["text"].startswith("REOPENED"))
    tasks = sum(len(s.get("tasks") or []) for s in state["subtasks"])
    return {"minutes": round((end - marks[0][0]) / 60), "phases": {p: round(m / 60) for p, m in phases.items()},
            "approvals": len(state["approvals"]), "reopens": reopens, "subtasks": len(state["subtasks"]),
            "tasks": tasks, "adhoc": len(state["adhoc"])}


def cost_line(state, now=None):
    c = process_cost(state, now)
    phases = ", ".join(f"{p} {m}" for p, m in c["phases"].items())
    return (f"cycle {state['id']:03d} ({size(state)}): {c['minutes']} min ({phases}), "
            f"{c['approvals']} approval{'s' * (c['approvals'] != 1)}, {c['subtasks']} subtasks, "
            f"{c['tasks']} tasks, {c['reopens']} reopen{'s' * (c['reopens'] != 1)}, {c['adhoc']} ad hoc")


def approved(state, phase):
    return any(a["phase"] == phase for a in state["approvals"])


def pending_amendment(state):
    return next((a for a in state["amendments"] if not a.get("approved")), None)


def missing(root, state, members, extra=()):
    """What the current phase still lacks, apart from the human's approval."""
    phase, kept, out = state["phase"], sections(root, state), []
    merged = size(state) == "light" and phase == "plan"  # align happens inside plan
    for key, heading, owner_phase in SECTIONS:
        if (owner_phase == phase or (merged and owner_phase == "align")) and not filled(kept.get(key)):
            out.append(f"the {heading} section of plan.md is empty")
    seed = state.get("seed")
    if seed and (phase == "align" or merged):
        said = kept.get("decisions") or ""
        silent = [f"F{f['n']}" for f in seed["findings"] if not re.search(rf"\bF{f['n']}\b", said)]
        if silent:
            out.append("Decisions does not say what happens to exploration claim " + ", ".join(silent))
    subs = state["subtasks"]
    if phase == "plan":
        if not subs:
            out.append("no subtasks yet")
        if uncommitted(root, state):
            out.append("plan.md and the cycle's JSON are not committed yet (the orchestrator commits "
                       "them when the plan is final)")
        for s in subs:
            if s["owner"] not in members:
                out.append(f"subtask {s['n']}: owner {s['owner']} is not on the team")
            if s["status"] != "agreed":
                out.append(f"subtask {s['n']} is {s['status']}, not agreed by {s['owner']}")
        if state.get("rules"):
            out += [f"subtask {s['n']} names no files (`cycle subtask edit {s['n']} --files ...`)"
                    for s in subs if not s.get("files")]
            out += [f"subtasks {a} and {b} both write {p}; split it, or let one need the other"
                    for a, b, p in file_conflicts(subs)]
            seen = {n for r in state.get("reviews") or [] for n in r["subtasks"]}
            unseen = [str(s["n"]) for s in subs if s["n"] not in seen]
            if unseen:
                out.append("no fresh review of the plan covers subtask " + ", ".join(unseen)
                           + " (`cycle review`)")
    elif phase == "implement":
        out += [f"subtask {s['n']} is {s['status']}" for s in subs if s["status"] not in ("done", "verified")]
    elif phase == "verify":
        out += [f"subtask {s['n']} is {s['status']}, not verified" for s in subs if s["status"] != "verified"]
    if phase in ("implement", "verify") and pending_amendment(state):
        out.append(f"amendment A{pending_amendment(state)['n']} awaits the human's approval")
    return out + list(extra)


def uncommitted(root, state):
    """True when the cycle's plan files have changes git has not recorded (False outside git)."""
    import subprocess

    rel = [os.path.relpath(folder(root, state), root), os.path.join(FOLDER, f"{state['id']:03d}.json")]
    try:
        out = subprocess.run(["git", "-C", root, "status", "--porcelain", "--untracked-files=all", "--", *rel],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


def next_phase(phase):
    return PHASES[PHASES.index(phase) + 1]


def gate_line(root, state, members, extra=()):
    """One line: what the phase needs before it can be left."""
    phase = state["phase"]
    if phase == "closed":
        return "closed"
    todo = missing(root, state, members, extra)
    if todo:
        return f"needs: {'; '.join(todo)}"
    if human_gate(state) and not approved(state, phase):
        return f"ready for the human to approve {human_gate(state)}"
    return f"ready: `horchestra-team cycle advance` to {next_phase(phase)}"


def set_phase(state, phase, now=None):
    state["phase"] = phase
    log(state, f"phase {phase}", now)


# ---- subtasks ---------------------------------------------------------------


def subtask(state, n):
    found = next((s for s in state["subtasks"] if s["n"] == n), None)
    if found is None:
        raise CycleError(f"cycle {state['id']:03d} has no subtask {n}")
    return found


def _editable(state, amendment):
    if state["phase"] == "plan":
        return
    if state["phase"] not in ("implement", "verify"):
        raise CycleError(f"subtasks change in the plan phase (cycle is in {state['phase']})")
    found = next((a for a in state["amendments"] if a["n"] == amendment), None) if amendment else None
    if not found or not found.get("approved"):
        raise CycleError("the plan is frozen: record the change with `horchestra-team cycle amend "
                         "\"<what, why>\"`, have the human approve it, then pass --amendment N")


def parse_files(text):
    """Paths or globs from "a, b/*.py"; project-relative ones are normalised."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if part:
            out.append(os.path.normpath(part))
    return list(dict.fromkeys(out))


def _same_files(a, b):
    """Whether two paths or globs can name the same file (errs on the side of yes)."""
    wild = re.compile(r"[*?\[]")
    if not wild.search(a) and not wild.search(b):
        return a == b or a == "." or b == "." or a.startswith(b + os.sep) or b.startswith(a + os.sep)
    head_a, head_b = wild.split(a, maxsplit=1)[0], wild.split(b, maxsplit=1)[0]
    if not wild.search(a) or not wild.search(b):
        plain, glob, head = (a, b, head_b) if not wild.search(a) else (b, a, head_a)
        # A folder above the glob, or a file the glob matches (** is * to fnmatch).
        return plain == "." or head.startswith(plain + os.sep) or fnmatch.fnmatch(plain, glob)
    tail_a, tail_b = re.split(r"[*?\]]", a)[-1], re.split(r"[*?\]]", b)[-1]
    return (head_a.startswith(head_b) or head_b.startswith(head_a)) and (
        tail_a.endswith(tail_b) or tail_b.endswith(tail_a))


def file_conflicts(subs):
    """[(n, m, path)] for subtasks that could run at once and write the same file.

    Different owners only (a member works on one subtask at a time), and not
    when one needs the other, directly or through others.
    """
    needs = {s["n"]: set(s.get("needs") or []) for s in subs}

    def after(n):
        todo, seen = list(needs.get(n, ())), set()
        while todo:
            m = todo.pop()
            if m not in seen:
                seen.add(m)
                todo += needs.get(m, ())
        return seen

    out = []
    for i, a in enumerate(subs):
        for b in subs[i + 1:]:
            if a["owner"].lower() == b["owner"].lower() or b["n"] in after(a["n"]) or a["n"] in after(b["n"]):
                continue
            shared = next((p for p in a.get("files") or [] for q in b.get("files") or [] if _same_files(p, q)), None)
            if shared:
                out.append((a["n"], b["n"], shared))
    return out


def review(state, answers, by, now=None):
    """Record a fresh reviewer's four answers about the plan as it stands."""
    if state["phase"] != "plan":
        raise CycleError("the plan is reviewed in the plan phase, before the human approves it")
    if not state["subtasks"]:
        raise CycleError("no subtasks to review yet")
    clean = {key: " ".join(str(answers.get(key) or "").split()) for key, _ in REVIEW}
    empty = [key for key, text in clean.items() if not text]
    if empty:
        raise CycleError("the review must answer: " + ", ".join(empty))
    state.setdefault("reviews", []).append({"at": stamp(now), "by": " ".join(by.split()), "answers": clean,
                                            "subtasks": [s["n"] for s in state["subtasks"]]})
    log(state, f"plan reviewed by {by}", now)


def hand_over(state, text, now=None):
    """Note what a fresh orchestrator session does next."""
    text = " ".join(str(text).split())
    if not text:
        raise CycleError("say what is done and what comes next")
    if state["phase"] not in ("implement", "verify"):
        raise CycleError(f"a handover happens in implement or verify; in {state['phase']} the conversation "
                         "with the human is the work")
    if pending_amendment(state):
        raise CycleError(f"amendment A{pending_amendment(state)['n']} awaits the human; settle it first")
    state.setdefault("handovers", []).append({"at": stamp(now), "next": text})
    log(state, "handover", now)


def add_subtask(state, owner, deliverable, check, needs=(), amendment=None, check_cmd=None, files=()):
    _editable(state, amendment)
    if not deliverable.strip() or not check.strip():
        raise CycleError("a subtask needs a deliverable and an acceptance check")
    known = {s["n"] for s in state["subtasks"]}
    for n in needs:
        if n not in known:
            raise CycleError(f"needs: no subtask {n}")
    n = max(known | {0}) + 1
    state["subtasks"].append({"n": n, "owner": owner, "deliverable": " ".join(deliverable.split()),
                              "check": " ".join(check.split()), "needs": list(needs),
                              "status": "proposed", "tasks": []})
    if check_cmd and check_cmd.strip():
        state["subtasks"][-1]["check_cmd"] = check_cmd.strip()
    if files:
        state["subtasks"][-1]["files"] = list(files)
    return n


def edit_subtask(state, n, owner=None, deliverable=None, check=None, needs=None, amendment=None,
                 check_cmd=None, files=None):
    _editable(state, amendment)
    s = subtask(state, n)
    if s["status"] in ("done", "verified"):
        raise CycleError(f"subtask {n} is {s['status']}; add a new one instead")
    if check_cmd is not None:
        if check_cmd.strip():
            s["check_cmd"] = check_cmd.strip()
        else:
            s.pop("check_cmd", None)
    if files is not None:
        s["files"] = list(files)
    for key, value in (("owner", owner), ("deliverable", deliverable), ("check", check)):
        if value is not None:
            s[key] = " ".join(value.split())
    if needs is not None:
        bad = [m for m in needs if m == n or m not in {x["n"] for x in state["subtasks"]}]
        if bad:
            raise CycleError(f"needs: no subtask {bad[0]}")
        s["needs"] = list(needs)
    if s["status"] in ("agreed", "countered") or state["phase"] == "plan":
        s["status"] = "proposed"  # changed terms need the owner's agreement again
        s.pop("counter", None)
    return s


def remove_subtask(state, n):
    if state["phase"] != "plan":
        raise CycleError("subtasks are removed in the plan phase; later, amend the plan")
    subtask(state, n)
    if any(n in (s.get("needs") or []) for s in state["subtasks"]):
        raise CycleError(f"another subtask needs {n}; edit that one first")
    state["subtasks"] = [s for s in state["subtasks"] if s["n"] != n]


def answer(state, n, role, agree, why=""):
    s = subtask(state, n)
    if s["owner"].lower() != (role or "").lower():
        raise CycleError(f"subtask {n} belongs to {s['owner']}; only it agrees or counters")
    if s["status"] not in ("proposed", "countered", "agreed"):
        raise CycleError(f"subtask {n} is already {s['status']}")
    if agree:
        s["status"] = "agreed"
        s.pop("counter", None)
    else:
        if not why.strip():
            raise CycleError("say why: `horchestra-team cycle counter N \"<why>\"`")
        s["status"] = "countered"
        s["counter"] = " ".join(why.split())
    return s


def ready_to_assign(state, n, role):
    s = subtask(state, n)
    if s["owner"].lower() != role.lower():
        raise CycleError(f"subtask {n} belongs to {s['owner']}")
    if state["phase"] == "implement" and s["status"] in ("agreed", "assigned", "reopened"):
        pass
    elif state["phase"] == "verify" and s["status"] == "reopened":
        pass
    else:
        raise CycleError(f"subtask {n} is {s['status']} and the cycle is in {state['phase']}; "
                         "work is assigned in implement, on agreed subtasks")
    waiting = [m for m in s.get("needs") or [] if subtask(state, m)["status"] not in ("done", "verified")]
    if waiting:
        raise CycleError(f"subtask {n} needs {', '.join(str(m) for m in waiting)} done first")
    return s


def assigned(state, n, task_id):
    """Mark it assigned; returns its status before, for `unassigned`."""
    s = subtask(state, n)
    before, s["status"] = s["status"], "assigned"
    s.setdefault("tasks", []).append(task_id)
    return before


def unassigned(state, n, task_id, status):
    """Undo `assigned` when the task never reached its owner, unless it was assigned again since."""
    s = subtask(state, n)
    latest = (s.get("tasks") or [None])[-1] == task_id
    s["tasks"] = [t for t in s.get("tasks") or [] if t != task_id]
    if latest and s["status"] == "assigned":
        s["status"] = status


def cancelled(state, n, task_id):
    """Its task was cancelled: the subtask can be assigned again (the task stays listed)."""
    s = subtask(state, n)
    if s["status"] == "assigned" and (s.get("tasks") or [None])[-1] == task_id:
        again = any(v["n"] == n and v["text"].startswith("REOPENED") for v in state["verification"])
        s["status"] = "reopened" if again else "agreed"


def finished(state, n, evidence):
    s = subtask(state, n)
    s["status"] = "done"
    s["evidence"] = " ".join(evidence.split())


def run_check(command, cwd, timeout=CHECK_TIMEOUT):
    """Run an acceptance check command; (passed, last lines of output)."""
    import subprocess

    try:
        proc = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    except OSError as exc:
        return False, str(exc)
    lines = (proc.stdout + proc.stderr).strip().splitlines()
    tail = "\n".join(lines[-CHECK_TAIL:])
    return proc.returncode == 0, f"exit {proc.returncode}" + (f"\n{tail}" if tail else "")


def auto_next(state):
    """True when the phase can be left without anyone: gate met, no human approval."""
    return state["phase"] in ("implement", "verify") and not human_gate(state)


def verify(state, n, text, now=None):
    if state["phase"] != "verify":
        raise CycleError(f"subtasks are verified in the verify phase (cycle is in {state['phase']})")
    s = subtask(state, n)
    if s["status"] != "done":
        raise CycleError(f"subtask {n} is {s['status']}; only done subtasks are verified")
    s["status"] = "verified"
    state["verification"].append({"n": n, "text": " ".join(text.split()), "at": stamp(now)})


def reopen(state, n, why, now=None):
    if state["phase"] != "verify":
        raise CycleError(f"subtasks are reopened in the verify phase (cycle is in {state['phase']})")
    s = subtask(state, n)
    if s["status"] not in ("done", "verified"):
        raise CycleError(f"subtask {n} is {s['status']}")
    s["status"] = "reopened"
    state["verification"].append({"n": n, "text": "REOPENED: " + " ".join(why.split()), "at": stamp(now)})


def amend(state, text, now=None):
    if state["phase"] not in ("implement", "verify"):
        raise CycleError("amendments are for a frozen plan (implement or verify); "
                         "before the freeze, edit the plan directly")
    if pending_amendment(state):
        raise CycleError(f"amendment A{pending_amendment(state)['n']} still awaits approval")
    n = len(state["amendments"]) + 1
    state["amendments"].append({"n": n, "text": " ".join(text.split()), "at": stamp(now)})
    return n
