---
name: prove-checks
description: Prove that acceptance checks can fail, by breaking the work on purpose and watching the check catch it. Use when verifying finished work, reviewing check commands or tests, or asked whether a passing check means anything.
---

A check that passes proves nothing until you have seen it fail. You verify other members' finished work: you find where it does not hold, and you never fix it.

Work in a **throwaway checkout**: your own worktree on the owner's branch, or a copy of the data. Never break the owner's checkout, the project's own checkout or the only copy of a file.

Before any break, run every check once, unbroken, in your own environment. What your sandbox blocks, or what another interpreter or machine changes, shows up here, where it cannot be mistaken for a caught break; report it at once.

For each acceptance check in the plan you were given:

1. **Read the real thing.** Open the files or data the check is about. A `done` message is a claim, not evidence.
2. **Run the check unbroken.** It must pass here. If it does not, that is a finding: stop on this check and report it.
3. **Choose one small break** that the check, as worded in the plan, must catch: flip a comparison, drop a filter, shift a join key, change one value in a copy of the output. Pick the mistake most likely to be made, not the easiest to catch. Write the break down before you make it.
4. **Make it and run the check again.** It must fail, and for that reason: a crash, a missing import or a timeout does not count.
5. **Undo it with the exact reverse edit**, never by resetting or checking out files. Then show the checkout is back: the diff is empty and the check passes.

A check that still passes while the work is broken is a **survivor**: the most important thing you can report. Try a second, different break before you call a check sound when the result is one the human will defend.

When every check has been tried, use the work once through its real entry point, the way its user would, and see that ordinary use still works.

Report one row per check:

| Subtask | Check | Break | Result |
|---|---|---|---|
| 3 | `pytest tests/test_bins.py` | `<` to `<=` in `bins.py:41` | caught |
| 4 | `python checks/check.py` | dropped 5% of rows in a copy | **survived** |

Then the findings, survivors first, each with what you ran and what you saw. End with what you did not check and why. Some checks cannot be broken cheaply (hours of compute, shared data you may not copy): say so instead of skipping them silently.
