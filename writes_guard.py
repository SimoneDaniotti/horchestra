#!/usr/bin/env python3
"""PreToolUse hook for members: file edits only inside the member's `writes` paths.

Run as `writes_guard.py <base> <path> [<path> ...]`: <base> is the folder the
member works in, each <path> is relative to it (a folder or a file). Claude
Code passes the Edit/Write call as JSON on stdin; exit 2 blocks it and shows
the reason to the agent. Only file-editing tools are checked: a shell command
can still write elsewhere, so this keeps honest agents in their lane rather
than stopping a determined one.
"""

import json
import os
import sys


def target(call):
    tool = call.get("tool_input") or {}
    return tool.get("file_path") or tool.get("notebook_path") or tool.get("path")


def allowed(path, base, prefixes):
    base = os.path.realpath(base)
    full = os.path.realpath(os.path.join(base, path))
    for prefix in prefixes:
        root = os.path.realpath(os.path.join(base, prefix))
        if full == root or full.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


def main(argv, stdin=sys.stdin):
    if len(argv) < 3:
        return 0
    base, prefixes = argv[1], argv[2:]
    try:
        call = json.load(stdin)
    except ValueError:
        return 0
    path = target(call)
    if not path:
        return 0
    if not os.path.isabs(path):
        path = os.path.join(call.get("cwd") or base, path)
    if allowed(path, base, prefixes):
        return 0
    sys.stderr.write(
        f"BLOCKED by Horchestra: your role writes only under {', '.join(prefixes)} (relative to {base}); "
        f"{path} is outside. If this file really needs changing, ask the orchestrator: "
        "`horchestra-team message orchestrator \"<file and why>\"`.\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
