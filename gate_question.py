"""Approving a cycle gate by answering a question, e.g. in the Claude phone app.

`horchestra-team cycle ask` prints the question the orchestrator must put to
the human with AskUserQuestion, word for word. Claude Code shows it wherever
the session is open (terminal, or the phone through Remote Control). The model
only asks; after the human answers, the orchestrator's PostToolUse hook starts
`cycle approve --answered <call>`, which waits for Claude Code's own record of
the answer in the orchestrator's transcript (written once the hook has ended)
and approves from that alone, so a made-up call has nothing to point at.

The question ends with a fingerprint of what is approved, so an answer about
a plan that changed meanwhile counts for nothing. Chat text can't be trusted
this way: agents' messages reach the orchestrator as typed input.

Pure functions: team.py finds the team and records the approval.
"""

import hashlib
import json
import re

import cycles

TOOL = "AskUserQuestion"
HEADER = "Cycle gate"
APPROVE, NOT_YET = "Approve", "Not yet"
QUESTION_RE = re.compile(r"^Approve .*\bcycle \d{3,}\b.*\[[0-9a-f]{8}\]\?$", re.S)


class GateQuestionError(Exception):
    pass


def fingerprint(root, state):
    """Short hash of what an approval now would cover."""
    parts = [state["id"], state["phase"], cycles.size(state), cycles.sections(root, state), state["subtasks"],
             state["amendments"]]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:8]


def question(root, state):
    """The exact question for the cycle's gate or pending amendment, or None."""
    number, mark = f"cycle {state['id']:03d}", fingerprint(root, state)
    pending = cycles.pending_amendment(state)
    if pending:
        text = " ".join(pending["text"].split())
        return f"Approve amendment A{pending['n']} of {number}: {text} [{mark}]?"
    gate = cycles.human_gate(state)
    return f"Approve {gate} of {number} [{mark}]?" if gate else None


def tool_input(text):
    return {"questions": [{"question": text, "header": HEADER, "multiSelect": False, "options": [
        {"label": APPROVE, "description": "Opens the gate."},
        {"label": NOT_YET, "description": "The gate stays shut; say what should change."}]}]}


def gate_text(tool_input):
    """The gate question among a call's questions, or None when it is about something else."""
    for q in (tool_input or {}).get("questions") or []:
        text = q.get("question") if isinstance(q, dict) else None
        if isinstance(text, str) and QUESTION_RE.match(text):
            return text
    return None


def _blocks(path, tool_use_id):
    """(transcript entry, block) for every block about one tool call."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if tool_use_id not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and tool_use_id in (block.get("id"), block.get("tool_use_id")):
                    yield entry, block


def recorded_answer(path, tool_use_id):
    """(question, answer) as the transcript records them; None while it doesn't yet.

    Raises when the call is not the gate question as `cycle ask` gives it.
    """
    given = result = None
    try:
        for entry, block in _blocks(path, tool_use_id):
            if block.get("type") == "tool_use" and block.get("name") == TOOL:
                given = block.get("input") or {}
            elif block.get("type") == "tool_result":
                result = entry.get("toolUseResult")
                result = result if isinstance(result, dict) and not block.get("is_error") else {}
    except OSError:
        return None  # not written yet
    if given is None or result is None:
        return None
    text = gate_text(given)
    if text is None or given != tool_input(text):
        raise GateQuestionError("ask with exactly the input `cycle ask` gives, nothing added")
    if ((result.get("annotations") or {}).get(text) or {}).get("notes"):
        raise GateQuestionError("the human added a note to the answer: settle it, then ask again")
    return text, (result.get("answers") or {}).get(text)
