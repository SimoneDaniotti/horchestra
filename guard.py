#!/usr/bin/env python3
"""PreToolUse hook for members: block git commands that publish or destroy work.

Claude Code runs it before every Bash call of a member (Horchestra adds it to
the member's session settings) with the call as JSON on stdin. Exit 2 blocks
the call and shows the reason to the agent. Members commit; the orchestrator
merges and pushes. Adapted from mattpocock/skills' git-guardrails-claude-code,
but parsed by git subcommand, so `git commit -m "push fix"` still runs.
"""

import json
import os
import re
import shlex
import sys

# git options that take a separate value before the subcommand
VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}


def segments(command):
    """Split a shell command into simple commands (on ; && || | and newlines)."""
    for part in re.split(r"\|\||&&|[;|\n]", command):
        try:
            words = shlex.split(part, comments=True)
        except ValueError:
            words = part.split()
        if words:
            yield words


def git_call(words):
    """(subcommand, args) when `words` runs git, else None."""
    for i, word in enumerate(words):
        if os.path.basename(word) == "git":
            rest = words[i + 1:]
            break
        if "=" in word and not word.startswith("-"):
            continue  # VAR=value prefix
        if word in ("sudo", "command", "exec", "env", "nice", "time"):
            continue
        return None
    else:
        return None
    j = 0
    while j < len(rest) and rest[j].startswith("-"):
        j += 2 if rest[j] in VALUE_OPTS else 1
    return (rest[j], rest[j + 1:]) if j < len(rest) else None


def short_flags(args):
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def reason(command):
    """Why `command` is blocked, or None."""
    for words in segments(command):
        call = git_call(words)
        if not call:
            continue
        sub, args = call
        if sub == "push":
            return "git push (the orchestrator pushes)"
        if sub == "reset" and "--hard" in args:
            return "git reset --hard (throws away work)"
        if sub == "clean" and ("f" in short_flags(args) or "--force" in args):
            return "git clean -f (deletes untracked files)"
        if sub == "branch" and ("D" in short_flags(args) or ("--delete" in args and "--force" in args)):
            return "git branch -D (deletes unmerged work)"
        if sub in ("checkout", "restore") and "." in args:
            return f"git {sub} . (discards every uncommitted change)"
        if sub == "worktree" and args[:1] and args[0] in ("remove", "prune"):
            return "git worktree remove/prune (the orchestrator manages worktrees)"
        if sub == "stash" and args[:1] and args[0] in ("drop", "clear"):
            return f"git stash {args[0]} (throws away stashed work)"
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    command = ((data or {}).get("tool_input") or {}).get("command") or ""
    why = reason(command) if isinstance(command, str) else None
    if not why:
        return 0
    print(f"BLOCKED by Horchestra: {why}. Team members may not run this. If you really need it, "
          "ask the orchestrator: `horchestra-team message orchestrator \"<what and why>\"`.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
