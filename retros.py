"""Retros: one look back over every cycle closed since the last retro.

A cycle ends at verify; its retro comes later, together with the other
cycles closed in the same stretch of work (by default, every four hours).
State lives in `.orchestra/retros/<NNN>.json`; `docs/retros/<NNN>-<date>/retro.md`
is rendered from it, with free-text sections (Project, Factory, Lessons)
between the same markers plan.md uses. The retro's evidence, the passages it
quotes from the conversations, goes in `evidence.md` next to it.

Pure state and files, like cycles.py: team.py runs the commands and tells
the agents.
"""

import contextlib
import fcntl
import json
import os
import re
import time

import cycles

FOLDER = os.path.join(".orchestra", "retros")
DOCS = os.path.join("docs", "retros")
EVERY_HOURS = 4  # default time between retros (team.toml `retro_every_hours`)
SECTIONS = (("project", "Project"), ("factory", "Factory"), ("horchestra", "Horchestra"), ("lessons", "Lessons"))
REQUIRED = ("project",)
HINTS = {
    "project": "Per cycle: what went wrong per subtask, its one cause, and the fix in this project.",
    "factory": "The factory proposals made (roles to add, role edits, orchestrator rules) and what the "
               "human accepted or rejected.",
    "horchestra": "Friction in Horchestra itself, and factory rules for orchestrators proposed to move into "
                  "Horchestra: the numbers of the reports made (`horchestra-team friction`), or none.",
    "lessons": "Where the human seemed unsure: the topics offered as a lesson or a walk, which they "
               "chose, and where each one is.",
}


class RetroError(Exception):
    pass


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
        raise RetroError(f"no retro {number:03d}") from None
    except (OSError, ValueError) as exc:
        raise RetroError(f"cannot read retro {number:03d}: {exc}") from exc
    if not isinstance(state, dict) or "cycles" not in state:
        raise RetroError(f"{_path(root, number)} is not a Horchestra retro file")
    return state


def active(root):
    for number in reversed(numbers(root)):
        state = load(root, number)
        if not state.get("closed"):
            return state
    return None


def latest(root):
    found = numbers(root)
    return load(root, found[-1]) if found else None


def folder(root, state):
    return os.path.join(root, DOCS, f"{state['id']:03d}-{state['started'][:10]}")


def doc_path(root, state):
    return os.path.join(folder(root, state), "retro.md")


def evidence_path(root, state):
    return os.path.join(folder(root, state), "evidence.md")


# ---- which cycles wait for a retro --------------------------------------------


def closed_at(state):
    return next((e["at"] for e in reversed(state.get("log", [])) if e["event"] == "phase closed"), None)


def covered(state):
    """True when a retro has looked at this cycle (or it ran the old in-cycle retro)."""
    events = {e["event"] for e in state.get("log", [])}
    return bool(state.get("retro")) or {"phase retro", "phase closed"} <= events


def pending(root):
    """Closed cycles no retro has covered yet, oldest first."""
    out = []
    for n in cycles.numbers(root):
        state = cycles.load(root, n)
        if state["phase"] == "closed" and not covered(state):
            out.append(state)
    return out


def last_closed(root):
    """When the last retro closed, or None."""
    for number in reversed(numbers(root)):
        state = load(root, number)
        if state.get("closed"):
            return state["closed"]
    return None


def due(root, hours=EVERY_HOURS, now=None):
    """(cycles waiting, hours since the clock started, due?).

    The clock starts at the last retro, or at the first waiting cycle's close
    when there has been no retro yet.
    """
    waiting = pending(root)
    if not waiting:
        return [], 0.0, False
    since = last_closed(root) or closed_at(waiting[0]) or waiting[0]["started"]
    elapsed = max(0.0, ((time.time() if now is None else now) - cycles._when(since)) / 3600)
    return waiting, elapsed, elapsed >= hours


# ---- state -------------------------------------------------------------------


@contextlib.contextmanager
def _locked(root):
    os.makedirs(os.path.join(root, FOLDER), exist_ok=True)
    with open(os.path.join(root, FOLDER, ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(root, state):
    path = _path(root, state["id"])
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)
    write_doc(root, state)


def start(root, now=None):
    """Open a retro over every closed cycle waiting for one."""
    with _locked(root):
        current = active(root)
        if current:
            raise RetroError(f"retro {current['id']:03d} is still open; close it first")
        waiting = pending(root)
        if not waiting:
            raise RetroError("no closed cycle waits for a retro")
        found = numbers(root)
        state = {"id": (found[-1] + 1) if found else 1, "started": cycles.stamp(now), "closed": None,
                 "cycles": [c["id"] for c in waiting]}
        _write(root, state)
    return state


def close(root, state, now=None):
    """Close the retro and mark its cycles as covered."""
    with _locked(root):
        state = load(root, state["id"])
        state["closed"] = cycles.stamp(now)
        _write(root, state)
    for n in state["cycles"]:
        with cycles.editing(root, n) as c:
            c["retro"] = state["id"]
            cycles.log(c, f"covered by retro {state['id']:03d}", now)
    return state


# ---- retro.md ----------------------------------------------------------------


def sections(root, state):
    try:
        with open(doc_path(root, state)) as fh:
            return cycles.read_sections(fh.read())
    except OSError:
        return {}


def render(root, state, kept):
    head = [f"# Retro {state['id']:03d}: {len(state['cycles'])} cycle{'s' * (len(state['cycles']) != 1)}", "",
            f"Started: {state['started']}" + (f" · Closed: {state['closed']}" if state.get("closed") else ""), "",
            "<!-- Generated by Horchestra from .orchestra/retros/"
            f"{state['id']:03d}.json. Edit only inside the section markers; the quoted passages "
            "the retro relies on go in evidence.md next to this file. -->", "",
            "## Cycles", ""]
    for n in state["cycles"]:
        try:
            c = cycles.load(root, n)
        except cycles.CycleError:
            head.append(f"- cycle {n:03d}: missing")
            continue
        plan = os.path.relpath(cycles.plan_path(root, c), folder(root, state))
        head.append(f"- [{c['title']}]({plan}): {cycles.cost_line(c)}")
    head.append("")
    for key, heading in SECTIONS:
        body = kept.get(key)
        if body is None:
            body = f"<!-- {HINTS[key]} -->"
        head += [f"## {heading}", cycles.MARK.format(key), body, cycles.END, ""]
    return "\n".join(head)


def write_doc(root, state):
    path = doc_path(root, state)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = render(root, state, sections(root, state))
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)


def missing(root, state, extra=()):
    """What the retro still lacks before it can close."""
    kept, out = sections(root, state), []
    for key, heading in SECTIONS:
        if key in REQUIRED and not cycles.filled(kept.get(key)):
            out.append(f"the {heading} section of retro.md is empty")
    try:
        with open(evidence_path(root, state)) as fh:
            has_evidence = bool(fh.read().strip())
    except OSError:
        has_evidence = False
    if not has_evidence:
        out.append(f"{os.path.relpath(evidence_path(root, state), root)} is missing: the quoted passages "
                   "the retro relied on, each tied to a cycle, a subtask and a cause")
    return out + list(extra)
