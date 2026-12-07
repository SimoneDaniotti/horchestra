"""The texts agents are given: how tasks work, and what each phase asks for."""

# The project's words, settled with the human during /grill-with-docs.
GLOSSARY_RULE = ("Words: the project's terms are defined in GLOSSARY.md at the project root (and its "
                 "decisions in docs/adr/), written with the human while aligning each cycle. Read it before "
                 "your first task and again when it changes; use its terms in code, tests and reports. When a "
                 "brief uses a word it does not define, or uses one differently, ask the orchestrator instead "
                 "of guessing. ")

# Said in the task, so it does not depend on the skill's description being noticed.
SIMPLE_CODE = "For any code you write, follow the simple-code skill if you have it."
TASK_HOWTO = (
    "Work arrives as numbered tasks (`[horchestra] task #N ...`). When task #N is "
    "finished, run `horchestra-team done N \"<one-line summary>\"`; it tells the "
    "orchestrator and updates the map, so there is no need to message it as well. "
    "If you cannot finish it (missing access, a decision outside your role), run "
    "`horchestra-team blocked N \"<why>\"` and stop. "
    "Run every `horchestra-team` command on its own, never joined to another with && or ;: "
    "a joined command needs a permission that the plain one does not. "
)

REPORT_HOWTO = (
    "Keep the human's agent map current: at each milestone run "
    "`horchestra-team report \"<short status, e.g. tests 3/5 passing>\"`. If you "
    "need a decision from the human, run "
    "`horchestra-team report --needs-you \"<the question>\"`, ask it, and stop. "
    "`report` only updates the map; to tell the orchestrator something (you "
    "finished, committed, or are blocked), run "
    "`horchestra-team message orchestrator \"<message>\"`. "
)

RESUME_NOTE = (
    "[horchestra] Herdr restarted and resumed this session. {missing}Run "
    "`horchestra-team status` before continuing; do not redo finished work."
)

FRESH_NOTE = (
    "[horchestra] Herdr restarted and your previous orchestrator conversation "
    "could not be resumed, so you are a fresh orchestrator for the existing "
    "team in team.toml. {missing}Run `horchestra-team status`, read members' "
    "recent output with `herdr agent read`, and continue coordinating."
)

# What the orchestrator does in each phase ({plan} is the plan.md path).
REVIEW_HOW = ("give a fresh subagent, or a member that wrote none of it, only the path of plan.md; it changes nothing "
              "and answers four questions: does the plan serve the goal, is it complete, is it safe, can it be "
              "built first time. Write every finding into the plan or a subtask, then record the answers with "
              "`horchestra-team cycle review --goal \"...\" --complete \"...\" --safe \"...\" --buildable \"...\" "
              "--by \"...\"`")

PHASE_GUIDE = {
    "align": ("Grill the human with /grill-with-docs (typed in for you) and write the Goal and "
              "Decisions sections of {plan}. If the team has a tutor, read the human's learning records "
              "first (its ROLE.md names the folder): explain less where they have shown they know, check "
              "more where they did not. When both are written, ask the human to approve the alignment."),
    "plan": ("Run /to-tickets (typed in for you), but record each subtask with `horchestra-team "
             "cycle subtask add --owner ROLE --deliverable \"...\" --check \"...\" --check-cmd \"...\" "
             "[--needs N,M]`: they render into {plan}; do not open GitHub issues for them. "
             "Give each --files \"a.py,tests/x/*\": what it may write. Two subtasks of different owners may "
             "share a file only when one needs the other. "
             "--check-cmd is a shell command that passes only when the acceptance check holds "
             "(tests, a replication script within tolerance); `done` and `cycle verify` run it. "
             "Staff from the factory when it has a fitting role (read its CATALOG.md; `hire ROLE "
             "--from-factory [FACTORY_ROLE]` brings its agreement, so skip the onboarding interview "
             "unless it does not fit). Fill the Team section with role, factory version and why. "
             "Before proposing, have the plan reviewed by fresh eyes (" + REVIEW_HOW + "). "
             "Then `horchestra-team cycle propose` sends each owner its subtasks to agree or "
             "counter. When all agree, commit {plan} and ask the human to approve the plan; "
             "approving freezes it."),
    "implement": ("Assign each agreed subtask with `horchestra-team assign ROLE --subtask N` once "
                  "the subtasks it needs are done. Members use the tdd skill on the acceptance "
                  "check; `done` runs the subtask's check command and refuses while it fails. "
                  "When your review of a done subtask finds fixes, `cycle reopen N \"<why>\"` and assign "
                  "it again with the fixes. "
                  "When every subtask is done, the cycle moves to verify by itself. A change of "
                  "plan is `horchestra-team cycle amend \"<what, why>\"`, approved by the human. "
                  "If a member reports a subtask infeasible or blocked, ask the human before you "
                  "rescope or drop it."),
    "verify": ("Review each done subtask with the code-review skill: Standards, and Spec against "
               "the frozen plan and its acceptance check; its diff touches only the subtask's files. With a "
               "verifier on the team, first have it run read-through, then prove-checks, on the subtasks it does "
               "not own (`assign VERIFIER --adhoc \"use read-through, then prove-checks, on subtasks 1-4\"`); it "
               "runs every check unbroken in its own environment before it breaks anything: code "
               "that misleads its reader, or a check that survives its break, is a reason to reopen; give "
               "the human the other readability findings. Then `horchestra-team cycle verify N "
               "\"<what you checked>\"` (it re-runs the check command), or `cycle reopen N \"<why>\"` "
               "and assign it again. Offer the human `horchestra-team view subtask N` to see what a "
               "subtask changed. {after_verify}"),
    "closed": ("The cycle is closed; its retro comes later, with the other cycles closed since the last "
               "retro (`horchestra-team retro` says when one is due). Start the next cycle with "
               "`horchestra-team cycle start \"<title>\"`."),
}

RETRO_GUIDE = ("Run the retro (/retro typed in for you) over cycles {cycles}, in four layers (see \"Retro\" "
               "in your instructions): (1) project: per cycle, what went wrong per subtask and its one "
               "cause, in the Project section of {doc}, with the quoted passages you relied on in "
               "evidence.md next to it; (2) factory: always prepare proposals, uncommitted: `factory add "
               "ROLE` for roles made here that worked, edits to factory roles that caused problems, and "
               "rules for orchestrators in orchestrator/<topic>.md (orchestrator/<project>/ when one is only about "
               "this project); without a factory, write them in {doc} only. The human decides each kind: summarise them in "
               "chat, run `horchestra-team retro ask` and ask with exactly the input it prints (they can answer "
               "in the Claude app; the agent map's `m` works too; never ask them to type a command), and note "
               "the outcome in the Factory section; (3) Horchestra: report friction whose cause is Horchestra "
               "itself with `horchestra-team friction` (each waits in the map until the human sends it on), and "
               "note the numbers in the Horchestra section; (4) lessons: where the human seemed unsure, offer up to three topics as a lesson "
               "(teach) or a walk (glitch-walk), and note them in the Lessons section. Each cycle's Process "
               "cost line is in {doc}; propose one simplification for every rule you add. `horchestra-team "
               "retro sessions` lists every conversation of these cycles. Then `horchestra-team retro close`.")

LIGHT_PLAN_GUIDE = ("This is a light cycle: align and plan are one conversation. Run /grill-with-docs "
                    "(typed in for you) briefly, write Goal and Decisions in {plan}, staff from the factory "
                    "when a role fits (`hire ROLE --from-factory`, no interview needed), then record the "
                    "subtasks yourself in to-tickets form with `horchestra-team cycle subtask add --owner "
                    "ROLE --deliverable \"...\" --check \"...\" --check-cmd \"...\" --files \"...\"` (not GitHub "
                    "issues), fill Team, have the plan reviewed (" + REVIEW_HOW + "), and `cycle propose`. When all agree, commit plan.md and the cycle's JSON "
                    "and ask the human to approve the plan: their only approval in a light cycle.")

APPROVE_HOW = ("ask with the question `horchestra-team cycle ask` gives (the human can tap it in the Claude "
               "app), or the human presses y twice in the agent map's cycle section, uses Herdr's \"Approve this "
               "space's cycle gate\" action, or runs `horchestra-team cycle approve` in a plain terminal; "
               "a typed reply in chat does not count")

EXPLORE_GUIDE = ("Exploration {n:03d} \"{title}\" is open: {doc}. Write the Question section first. Staff it "
                 "with members that have no open cycle work, or hire for it (`hire ROLE --explore {n} --task "
                 "\"...\"`), and assign with `horchestra-team assign ROLE --explore {n} \"...\"`. Code goes in "
                 "{scratch} and is never imported. Each finding is recorded with `horchestra-team explore "
                 "finding {n} \"<claim>\" --evidence \"...\"` and stays a claim: nothing found here is decided. "
                 "When the question is answered enough, write the Handoff section and run `horchestra-team "
                 "explore handoff {n}`: exploring stops there. Then ask the human which findings go into a full "
                 "cycle (`horchestra-team cycle start \"<title>\" --from-explore {n} [--findings 1,3]`), where the "
                 "alignment decides what to do with each and the cycle confirms it with an acceptance check.")
