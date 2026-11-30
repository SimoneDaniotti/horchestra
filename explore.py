"""Explorations: the team tries ideas outside any cycle.

An exploration runs beside the cycle, with members that have no open cycle
work. Nothing it finds is decided: each finding is a claim, unconfirmed until
a full cycle started from it (`cycle start --from-explore N`) confirms it with
an acceptance check. Code written while exploring goes in the exploration's
scratch folder and is never imported by the project; a cycle rewrites what it
keeps, test first.

State lives in `.orchestra/explore/<NNN>.json`; `docs/explore/<NNN>-<slug>/findings.md`
is rendered from it, with free-text sections (Question, Notes) between the
same markers plan.md uses. Pure state and files, like cycles.py: team.py runs
the commands and tells the agents.
"""

import contextlib
import fcntl
import json
import os
import re

import cycles

FOLDER = os.path.join(".orchestra", "explore")
DOCS = os.path.join("docs", "explore")
SCRATCH = "scratch"
SECTIONS = (("question", "Question"), ("notes", "Notes"))
HINTS = {
    "question": "What we are exploring and why: the idea, the doubt, or the lead.",
    "notes": "Dead ends, leads not followed yet, and what a cycle would need to settle.",
}
SCRATCH_README = """# Scratch

Code written while exploring. It is never imported, run by tests or
deployed from here: nothing in this folder is decided. A cycle started from
this exploration (`horchestra-team cycle start --from-explore N`) rewrites
what it keeps, test first.
"""


class ExploreError(Exception):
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
        raise ExploreError(f"no exploration {number:03d}") from None
    except (OSError, ValueError) as exc:
        raise ExploreError(f"cannot read exploration {number:03d}: {exc}") from exc
    if not isinstance(state, dict) or "findings" not in state:
        raise ExploreError(f"{_path(root, number)} is not a Horchestra exploration file")
    return state


def open_ones(root):
    return [s for s in (load(root, n) for n in numbers(root)) if not s.get("closed")]


def pick(root, number=None, open_only=True):
    """Exploration `number`, or the only open one when none is given."""
    if number is not None:
        state = load(root, number)
        if open_only and state.get("closed"):
            raise ExploreError(f"exploration {number:03d} is closed")
        return state
    found = open_ones(root)
    if not found:
        raise ExploreError("no open exploration (`horchestra-team explore start \"<title>\"`)")
    if len(found) > 1:
        raise ExploreError("several explorations are open (" + ", ".join(f"{s['id']:03d}" for s in found)
                           + "); give its number")
    return found[0]


def folder(root, state):
    return os.path.join(root, DOCS, f"{state['id']:03d}-{state['slug']}")


def doc_path(root, state):
    return os.path.join(folder(root, state), "findings.md")


def scratch_path(root, state):
    return os.path.join(folder(root, state), SCRATCH)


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


@contextlib.contextmanager
def editing(root, number):
    """Load, let the caller change, and write back under the lock."""
    with _locked(root):
        state = load(root, number)
        yield state
        _write(root, state)


def log(state, event, now=None):
    state.setdefault("log", []).append({"at": cycles.stamp(now), "event": event})


def start(root, title, now=None):
    title = " ".join(str(title).split())
    if not title:
        raise ExploreError("an exploration needs a title")
    with _locked(root):
        found = numbers(root)
        state = {"id": (found[-1] + 1) if found else 1, "title": title, "slug": cycles.slug(title),
                 "started": cycles.stamp(now), "closed": None, "findings": [], "tasks": [], "cycles": []}
        log(state, "started", now)
        _write(root, state)
    scratch = scratch_path(root, state)
    os.makedirs(scratch, exist_ok=True)
    with open(os.path.join(scratch, "README.md"), "w") as fh:
        fh.write(SCRATCH_README)
    return state


def add_finding(state, text, evidence="", by="", now=None):
    if state.get("closed"):
        raise ExploreError(f"exploration {state['id']:03d} is closed")
    text = " ".join(str(text).split())
    if not text:
        raise ExploreError("say what the finding is")
    n = len(state["findings"]) + 1
    state["findings"].append({"n": n, "text": text, "evidence": " ".join(str(evidence or "").split()),
                              "by": by or "human", "at": cycles.stamp(now)})
    log(state, f"finding F{n} by {by or 'human'}", now)
    return n


def drop_finding(state, n, why, now=None):
    """Mark a finding as wrong or not worth a cycle (kept in the record)."""
    finding = next((f for f in state["findings"] if f["n"] == n), None)
    if finding is None:
        raise ExploreError(f"exploration {state['id']:03d} has no finding F{n}")
    finding["dropped"] = " ".join(str(why).split()) or "dropped"
    log(state, f"finding F{n} dropped", now)


def chosen(state, wanted=None):
    """The findings a cycle takes: `wanted` numbers, or every one not dropped."""
    live = [f for f in state["findings"] if not f.get("dropped")]
    if not wanted:
        if not live:
            raise ExploreError(f"exploration {state['id']:03d} has no findings to carry into a cycle")
        return live
    by_n = {f["n"]: f for f in state["findings"]}
    missing = [n for n in wanted if n not in by_n]
    if missing:
        raise ExploreError(f"exploration {state['id']:03d} has no finding " + ", ".join(f"F{n}" for n in missing))
    return [by_n[n] for n in wanted]


def close(state, now=None):
    state["closed"] = cycles.stamp(now)
    log(state, "closed", now)


# ---- findings.md -------------------------------------------------------------


def sections(root, state):
    try:
        with open(doc_path(root, state)) as fh:
            return cycles.read_sections(fh.read())
    except OSError:
        return {}


def finding_line(f, seeded=()):
    status = (f"dropped: {f['dropped']}" if f.get("dropped") else
              "carried into cycle " + ", ".join(f"{c:03d}" for c in seeded) if seeded else "unconfirmed")
    line = f"- **F{f['n']}** ({status}; {f['by']}, {f['at']}): {f['text']}"
    return line + (f" Evidence: {f['evidence']}" if f.get("evidence") else "")


def render(root, state, kept):
    when = f"Started: {state['started']}" + (f" · Closed: {state['closed']}" if state.get("closed") else "")
    out = [f"# Exploration {state['id']:03d}: {state['title']}", "", when, "",
           "Exploratory: nothing here is decided. Each finding is a claim until a full cycle "
           f"started from it (`horchestra-team cycle start --from-explore {state['id']}`) confirms it. "
           f"Code lives in [{SCRATCH}/]({SCRATCH}/) and is never imported.", "",
           "<!-- Generated by Horchestra from .orchestra/explore/"
           f"{state['id']:03d}.json. Edit only inside the section markers; add findings with "
           "`horchestra-team explore finding`. -->", ""]

    def section(key, heading):
        body = kept.get(key)
        if body is None:
            body = f"<!-- {HINTS[key]} -->"
        return [f"## {heading}", cycles.MARK.format(key), body, cycles.END, ""]

    out += section("question", "Question")
    out += ["## Findings", ""]
    seeded = {}
    for c in state.get("cycles", []):
        for n in c.get("findings", []):
            seeded.setdefault(n, []).append(c["cycle"])
    out += [finding_line(f, seeded.get(f["n"], ())) for f in state["findings"]] or [
        "None yet (`horchestra-team explore finding \"...\" --evidence \"...\"`)."]
    out.append("")
    out += section("notes", "Notes")
    out += ["## Tasks", ""]
    out += [f"- #{t}" for t in state["tasks"]] or ["None."]
    out += ["", "## Cycles started from it", ""]
    out += [f"- cycle {c['cycle']:03d}: " + ", ".join(f"F{n}" for n in c["findings"])
            for c in state.get("cycles", [])] or ["None yet."]
    out.append("")
    return "\n".join(out)


def write_doc(root, state):
    path = doc_path(root, state)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = render(root, state, sections(root, state))
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write(text)
    os.replace(tmp, path)


def summary(state):
    live = sum(1 for f in state["findings"] if not f.get("dropped"))
    return (f"exploration {state['id']:03d} \"{state['title']}\": {live} finding{'s' * (live != 1)}, "
            f"{len(state['tasks'])} task{'s' * (len(state['tasks']) != 1)}")
