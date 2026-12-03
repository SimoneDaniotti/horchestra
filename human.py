"""Who runs this command: the human, or an agent.

Approving a gate, accepting factory proposals and sending friction reports on
are the human's decisions. These checks are a guard-rail, not a lock: an
agent with a shell can still change the files behind them. They stop the easy
routes, and Horchestra shows every such decision as a Herdr notification, so
the human sees one they did not make.
"""

import os
import subprocess
import sys

import herdr_client as hc

AGENT_CLIS = ("claude", "codex", "agy")


def process_table():
    """{pid: (parent pid, command line)} for every process; {} when `ps` cannot say."""
    try:
        listing = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for line in listing.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            table[int(fields[0])] = (int(fields[1]), fields[2])
    return table


def agent_ancestor(table=None, pid=None):
    """The agent CLI this command runs under ("claude"), or None.

    A command an agent runs is a child of the agent, whatever its
    environment says.
    """
    table = process_table() if table is None else table
    pid = os.getppid() if pid is None else pid
    for _ in range(64):  # deeper than any real chain; stops a loop in a bad table
        if pid not in table:
            return None
        parent, command = table[pid]
        # The CLI is the program, or the script an interpreter runs.
        for word in command.split()[:2]:
            if os.path.basename(word) in AGENT_CLIS:
                return os.path.basename(word)
        pid = parent
    return None


def at_terminal():
    return sys.stdin.isatty()


def is_human(pane_id, by_key=False):
    """Whether the human runs this command, from the pane `pane_id` (None: outside Herdr).

    `by_key`: Herdr runs it for a key the human pressed. It has no pane of
    its own, and the focused one may well be an agent's.
    """
    if agent_ancestor():
        return False
    if by_key:
        return True
    if not pane_id:
        return at_terminal()  # a plain terminal outside Herdr; an agent's shell has none
    pane = (hc.call_quiet("pane", "get", pane_id) or {}).get("pane")
    return bool(pane) and not pane.get("agent")
