---
name: read-through
description: Read a finished diff as a newcomer and report where it is hard to understand. Use when verifying finished code, or when asked whether code is simple or readable.
---

You check whether a person can understand the code by reading it. You report; you never edit.

Read only the diff you were given and what it calls, **before** its plan, its `done` message or its author's explanation: those would tell you what the code should have told you. The project's written standards (`CODING_STANDARDS.md`, AGENTS.md or CLAUDE.md) outrank your taste.

1. Read each changed function once, at normal speed. Note every place you stopped, reread, or had to look elsewhere.
2. Write one sentence per function: what goes in, what comes out, what one row means if it is data.
3. Now open the plan's subtask and compare. A sentence that disagrees is either unclear code or a wrong result: report it first, and say you cannot tell which when you cannot.
4. Look for code the subtask did not need: unused options, single-use layers, changes outside its files.

A finding needs a place, what you misread or could not tell, and the smallest change that fixes it. **No finding without a real stumble**: no scores, no style preferences, nothing a formatter does. A fix must not change behaviour or results; if it might, say so. Untouched old code is out of scope.

| Where | What stopped me | Smallest fix | Kind |
|---|---|---|---|
| `bins.py:41` | `<` or `<=`? `limit` does not say if it is included | rename to `first_excluded_year` | misleading |
| `load.py:12-60` | three tasks interleaved, read it three times | move the dedup after the join checks | slow |
| `cli.py:8` | `--engine` has one value | remove the option | not needed |

**misleading** means a reader would come away with a wrong idea; list these first. Finding nothing is a fine result: say so in one line. End with what you did not read.
