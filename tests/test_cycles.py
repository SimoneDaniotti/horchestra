import contextlib
import io
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase
import cycles
import herdr_client as hc
import retros
import tasks
import team

REVIEWED = ["--goal", "yes", "--complete", "yes", "--safe", "yes", "--buildable", "yes"]


def fill(root, state, evidence_free=False, **bodies):
    """Write free text into plan.md (or retro.md) sections, as an agent would."""
    is_retro = "cycles" in state
    path = retros.doc_path(root, state) if is_retro else cycles.plan_path(root, state)
    with open(path) as fh:
        text = fh.read()
    for key, body in bodies.items():
        start = text.index(cycles.MARK.format(key)) + len(cycles.MARK.format(key))
        end = text.index(cycles.END, start)
        text = text[:start] + "\n" + body + "\n" + text[end:]
    with open(path, "w") as fh:
        fh.write(text)
    if is_retro and not evidence_free:
        evidence = retros.evidence_path(root, state)
        os.makedirs(os.path.dirname(evidence), exist_ok=True)
        with open(evidence, "w") as fh:
            fh.write("- subtask 1, cause plan: \"quoted line\"\n")


class CycleStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def test_start_renders_plan_and_refuses_a_second_open_cycle(self):
        state = cycles.start(self.root, "C9 firm-size heterogeneity!", size="full")
        self.assertEqual((state["id"], state["slug"], state["phase"]), (1, "c9-firm-size-heterogeneity", "align"))
        path = cycles.plan_path(self.root, state)
        self.assertTrue(path.endswith(os.path.join("docs", "cycles", "001-c9-firm-size-heterogeneity", "plan.md")))
        with open(path) as fh:
            text = fh.read()
        self.assertIn("# Cycle 001: C9 firm-size heterogeneity!", text)
        self.assertIn("Skill: grill-with-docs", text)
        with self.assertRaises(cycles.CycleError):
            cycles.start(self.root, "another")

    def test_free_text_survives_re_rendering_and_hints_do_not_count(self):
        state = cycles.start(self.root, "q")
        self.assertIn("the Goal section of plan.md is empty", cycles.missing(self.root, state, []))
        fill(self.root, state, goal="Does size moderate the gap? Done = 12 verdict rows.")
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "plan")
        kept = cycles.sections(self.root, cycles.load(self.root, 1))
        self.assertEqual(kept["goal"], "Does size moderate the gap? Done = 12 verdict rows.")
        self.assertFalse(cycles.filled(kept["team"]))  # only its hint comment

    def test_plan_gate_needs_agreed_subtasks_owned_by_members(self):
        state = cycles.start(self.root, "q")
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "plan")
            cycles.add_subtask(st, "econ", "12 verdict rows", "audit replicates within 5%")
            cycles.add_subtask(st, "ghost", "slides", "numbers match", needs=[1])
        state = cycles.load(self.root, 1)
        fill(self.root, state, team="econ, ghost")
        todo = cycles.missing(self.root, state, ["econ"])
        self.assertIn("subtask 1 is proposed, not agreed by econ", todo)
        self.assertIn("subtask 2: owner ghost is not on the team", todo)
        with self.assertRaises(cycles.CycleError):
            cycles.answer(state, 1, "designer", True)  # not the owner
        cycles.answer(state, 1, "econ", True)
        self.assertEqual(cycles.subtask(state, 1)["status"], "agreed")
        cycles.edit_subtask(state, 1, check="audit replicates within 1%")
        self.assertEqual(cycles.subtask(state, 1)["status"], "proposed")  # agree again

    def test_frozen_plan_changes_only_through_an_approved_amendment(self):
        state = cycles.start(self.root, "q")
        state["phase"] = "implement"
        with self.assertRaises(cycles.CycleError):
            cycles.add_subtask(state, "econ", "x", "y")
        n = cycles.amend(state, "add a robustness subtask")
        with self.assertRaises(cycles.CycleError):
            cycles.add_subtask(state, "econ", "x", "y", amendment=n)  # not approved yet
        self.assertIn("amendment A1 awaits the human's approval", cycles.missing(self.root, state, []))
        state["amendments"][0]["approved"] = cycles.stamp()
        self.assertEqual(cycles.add_subtask(state, "econ", "x", "y", amendment=n), 1)

    def test_assign_order_follows_needs_and_phase(self):
        state = cycles.start(self.root, "q")
        state["phase"] = "plan"
        cycles.add_subtask(state, "econ", "rows", "tests pass")
        cycles.add_subtask(state, "audit", "replicate", "match", needs=[1])
        for s in state["subtasks"]:
            s["status"] = "agreed"
        with self.assertRaises(cycles.CycleError):
            cycles.ready_to_assign(state, 1, "econ")  # still planning
        state["phase"] = "implement"
        cycles.ready_to_assign(state, 1, "econ")
        with self.assertRaisesRegex(cycles.CycleError, "needs 1 done first"):
            cycles.ready_to_assign(state, 2, "audit")
        cycles.finished(state, 1, "outputs/rows.csv; pytest 4 passed")
        cycles.ready_to_assign(state, 2, "audit")


class CycleJourneyTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "warmed up", pane=self.econ)
        tab = self.herdr.add_tab(self.ws, "shell")
        self.human = self.herdr.root_pane(tab)  # a plain shell: the human

    def cyc(self):
        return cycles.active(self.project) or cycles.latest(self.project)

    def orch_prompts(self, text):
        return [p for p in self.herdr.prompts_to(self.orch) if text in p]

    def refused(self, *argv, pane=None):
        code, _, err = self.run_team(*argv, pane=pane)
        self.assertEqual(code, 1, err)
        return err

    def test_a_full_cycle_is_enforced_from_align_to_close(self):
        out = self.ok("cycle", "start", "c9 firm size", "--size", "full", pane=self.human)
        self.assertIn("cycle 001 (full) started", out)
        self.assertTrue(self.orch_prompts("/grill-with-docs cycle 001: c9 firm size"))
        self.assertIn("cycle 001 \"c9 firm size\" (full): phase align", self.ok("flow"))

        # Align: gate needs the sections, then the human.
        self.assertIn("Goal section of plan.md is empty", self.refused("cycle", "advance"))
        fill(self.project, self.cyc(), goal="Does size moderate the gap?", decisions="D1 size = seats")
        self.assertIn("needs the human to approve the alignment", self.refused("cycle", "advance"))
        self.assertIn("only the human approves", self.refused("cycle", "approve"))  # orchestrator pane
        self.ok("cycle", "approve", pane=self.human)
        self.assertEqual(self.cyc()["phase"], "plan")
        self.assertTrue(self.orch_prompts("/to-tickets cycle 001"))

        # Plan: subtasks, owner agreement, assign refused before the freeze.
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "12 verdict rows",
                "--check", "pytest tests/test_c9.py passes")
        self.assertIn("is open (plan)", self.refused("assign", "econ", "start early"))
        self.ok("cycle", "propose")
        ask = self.herdr.prompts_to(self.econ)[-1]
        self.assertIn("subtask 1 is proposed for you", ask)
        self.assertIn("horchestra-team cycle agree 1", ask)
        self.assertIn("only it agrees", self.refused("cycle", "agree", "1"))  # the orchestrator cannot
        self.ok("cycle", "counter", "1", "need the codebook first", pane=self.econ)
        self.assertTrue(self.orch_prompts("econ countered subtask 1"))
        self.ok("cycle", "subtask", "edit", "1", "--check", "pytest tests/test_c9.py passes; matches codebook")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        self.assertTrue(self.orch_prompts("All subtasks are agreed"))
        self.assertIn("Team section of plan.md is empty", self.refused("cycle", "approve", pane=self.human))
        fill(self.project, self.cyc(), team="econ: verdict rows")
        self.ok("cycle", "approve", pane=self.human)
        self.assertEqual((self.cyc()["phase"], self.cyc()["frozen_at"]), ("implement", None))  # no git here

        # Implement: assign by subtask, tdd brief, done needs evidence.
        self.assertIn("--subtask N", self.refused("assign", "econ", "something else"))
        self.ok("assign", "econ", "--adhoc", "fix a typo")
        self.ok("assign", "econ", "--subtask", "1")
        brief = self.herdr.prompts_to(self.econ)[-1]
        self.assertIn("Cycle 001, subtask 1: 12 verdict rows", brief)
        self.assertIn("Use the tdd skill", brief)
        self.assertIn("simple-code", brief)
        task = [t for t in tasks.load(self.project)["tasks"] if t.get("subtask") == 1][0]
        self.assertIn("--evidence", self.refused("done", str(task["id"]), "rows done", pane=self.econ))
        self.ok("done", str(task["id"]), "rows done", "--evidence", "outputs/c9.csv; pytest 3 passed",
                pane=self.econ)
        self.assertEqual(self.cyc()["phase"], "verify")  # the last done subtask moves it on

        # Verify: reopen, redo, verify, the human accepts.
        self.ok("cycle", "reopen", "1", "codebook bins off by one")
        self.ok("assign", "econ", "--subtask", "1", "fix the bins")
        task = tasks.load(self.project)["tasks"][-1]
        self.ok("done", str(task["id"]), "fixed", "--evidence", "pytest 4 passed", pane=self.econ)
        self.assertIn("not verified", self.refused("cycle", "approve", pane=self.human))
        self.ok("cycle", "verify", "1", "Spec ok vs acceptance check; Standards ok")
        self.ok("cycle", "approve", pane=self.human)
        self.assertEqual(self.cyc()["phase"], "closed")  # the results approval closes it
        with open(cycles.plan_path(self.project, self.cyc())) as fh:
            plan = fh.read()
        for expected in ("## Process cost", "cycle 001 (full):", "3 approvals", "1 reopen",
                         "| 1 | econ | 12 verdict rows |", "REOPENED: codebook bins off by one",
                         "fix a typo", "alignment approved", "results approved", "D1 size = seats",
                         "Waits for the next retro"):
            self.assertIn(expected, plan)
        flow = self.ok("flow")
        self.assertIn("cycle: none open", flow)
        self.assertIn("retro: 1 closed cycle waits (001)", flow)
        self.ok("assign", "econ", "no cycle, plain task")

    def test_a_hire_brief_during_a_cycle_is_listed_as_adhoc(self):
        self.ok("cycle", "start", "c9", pane=self.human)
        self.hire("audit", "read the plan")
        adhoc = self.cyc()["adhoc"]
        self.assertEqual([a["role"] for a in adhoc], ["audit"])
        self.assertIn("(hire brief) read the plan", adhoc[0]["text"])

    def test_agents_never_get_prompt_suggestions(self):
        import json
        import team
        with open(team.orchestrator_settings(team.resolve_space()[0], self.team_data())[1]) as fh:
            self.assertIs(json.load(fh)["promptSuggestionEnabled"], False)

    def test_a_light_cycle_needs_one_approval_and_a_passing_check(self):
        self.ok("cycle", "start", "q-values", pane=self.human)
        self.assertEqual((self.cyc()["size"], self.cyc()["phase"]), ("light", "plan"))
        self.assertTrue(self.orch_prompts("/grill-with-docs cycle 001 (light)"))
        check = "python3 -c \"import pathlib,sys; sys.exit(0 if pathlib.Path('ok.txt').exists() else 3)\""
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "ok.txt",
                "--check", "ok.txt exists", "--check-cmd", check)
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), team="econ")
        self.assertIn("Goal section of plan.md is empty", self.refused("cycle", "approve", pane=self.human))
        fill(self.project, self.cyc(), goal="g", decisions="d")
        self.ok("cycle", "approve", pane=self.human)  # the only approval
        self.ok("assign", "econ", "--subtask", "1")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        err = self.refused("done", str(task), "wrote it", pane=self.econ)
        self.assertIn("not done: the acceptance check fails", err)
        self.assertIn("exit 3", err)
        self.assertEqual(self.cyc()["phase"], "implement")
        with open(os.path.join(self.project, "ok.txt"), "w") as fh:
            fh.write("ok")
        self.ok("done", str(task), "wrote it", pane=self.econ)  # no --evidence: the check is the evidence
        self.assertIn("check passed", cycles.subtask(self.cyc(), 1)["evidence"])
        self.assertEqual(self.cyc()["phase"], "verify")
        os.remove(os.path.join(self.project, "ok.txt"))
        self.assertIn("check command fails", self.refused("cycle", "verify", "1", "looks fine"))
        with open(os.path.join(self.project, "ok.txt"), "w") as fh:
            fh.write("ok")
        self.ok("cycle", "verify", "1", "Spec ok")
        self.assertEqual(self.cyc()["phase"], "closed")  # no results approval in a light cycle
        self.assertFalse(self.orch_prompts("/retro"))  # the retro comes later, over several cycles
        self.assertEqual([a["phase"] for a in self.cyc()["approvals"]], ["plan"])
        with open(cycles.plan_path(self.project, self.cyc())) as fh:
            self.assertIn("Size: light", fh.read())

    def test_everyone_commits_through_the_commit_skill(self):
        import team
        space = team.resolve_space()[0]
        self.assertNotIn("commit_custom", team.commit_rule(space.team))  # not installed here
        self.write(os.path.join(self.claude, "commands", "commit_custom.md"), "# Commit Command\n")
        rule = team.commit_rule(space.team)
        self.assertIn("Always commit through the `commit_custom` skill", rule)
        self.assertIn("the failing test first", rule)
        agy = team.commit_rule(space.team, "agy")
        self.assertIn(os.path.join(self.claude, "commands", "commit_custom.md"), agy)
        self.assertIn("commit_custom` skill", team.team_context(space, "econ"))
        self.assertIn("GLOSSARY.md", team.team_context(space, "econ"))
        self.assertIn("commits: everyone, you included, commits only through the `commit_custom` skill",
                      self.ok("flow"))
        space.team["commit_skill"] = ""
        self.assertIsNone(team.commit_skill(space.team))

    def test_a_reopened_subtask_is_reassigned_with_its_fixes(self):
        self.ok("cycle", "start", "q", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), goal="g", decisions="d", team="econ")
        self.ok("cycle", "approve", pane=self.human)
        self.ok("assign", "econ", "--subtask", "1")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        self.ok("done", str(task), "rows", "--evidence", "pytest ok", pane=self.econ)
        self.ok("cycle", "reopen", "1", "errors lack the row id")
        self.assertIn("say what to fix", self.refused("assign", "econ", "--subtask", "1"))
        self.ok("assign", "econ", "--subtask", "1", "name the row id in every error")
        self.assertIn("name the row id in every error", tasks.load(self.project)["tasks"][-1]["text"])

    def to_verify(self):
        self.ok("cycle", "start", "q", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), goal="g", decisions="d", team="econ")
        self.ok("cycle", "approve", pane=self.human)
        self.ok("assign", "econ", "--subtask", "1")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        self.ok("done", str(task), "rows", "--evidence", "pytest ok", pane=self.econ)
        self.assertEqual(self.cyc()["phase"], "verify")

    def test_a_subtask_whose_task_was_not_delivered_can_be_assigned_again(self):
        self.to_verify()
        self.ok("cycle", "reopen", "1", "errors lack the row id")
        with mock.patch.object(team, "prompt", side_effect=hc.HerdrError("pane_not_found", "gone")):
            self.assertIn("could not send", self.refused("assign", "econ", "--subtask", "1", "name the row"))
        self.assertEqual(cycles.subtask(self.cyc(), 1)["status"], "reopened")
        self.ok("assign", "econ", "--subtask", "1", "name the row")

    def test_cancelling_a_subtasks_task_lets_it_be_assigned_again(self):
        self.to_verify()
        self.ok("cycle", "reopen", "1", "errors lack the row id")
        self.ok("assign", "econ", "--subtask", "1", "name the row")
        self.ok("cancel", str(tasks.load(self.project)["tasks"][-1]["id"]), "wrong brief")
        self.assertEqual(cycles.subtask(self.cyc(), 1)["status"], "reopened")
        self.ok("assign", "econ", "--subtask", "1", "name the row")

    def test_a_failed_assignment_does_not_undo_a_later_one(self):
        state = {"subtasks": [{"n": 1, "status": "reopened", "tasks": []}]}
        before = cycles.assigned(state, 1, 7)
        cycles.assigned(state, 1, 8)
        cycles.unassigned(state, 1, 7, before)
        self.assertEqual((state["subtasks"][0]["status"], state["subtasks"][0]["tasks"]), ("assigned", [8]))

    def test_a_cycle_leaves_only_the_phase_whose_gate_was_checked(self):
        self.ok("cycle", "start", "q", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), goal="g", decisions="d", team="econ")
        self.ok("cycle", "approve", pane=self.human)
        with cycles.editing(self.project, 1) as st:
            st["subtasks"][0]["status"] = "verified"  # meets the gates of implement and verify
        stale = self.cyc()
        space = team.Space(self.ws, self.team_file, self.team_data())
        me = {"pane_id": self.orch}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(team.auto_advance(space, me, stale))
            self.assertFalse(team.auto_advance(space, me, stale))  # the same check, a moment later
        self.assertEqual(self.cyc()["phase"], "verify")

    def test_a_subtask_reopened_meanwhile_keeps_the_cycle_in_verify(self):
        self.to_verify()
        with cycles.editing(self.project, 1) as st:
            st["subtasks"][0]["status"] = "verified"
        checked = self.cyc()
        with cycles.editing(self.project, 1) as st:
            st["subtasks"][0]["status"] = "reopened"
        space = team.Space(self.ws, self.team_file, self.team_data())
        with self.assertRaises(team.TeamError):
            team.cycle_transition(space, {"pane_id": self.orch}, checked)
        self.assertEqual(self.cyc()["phase"], "verify")

    def test_a_wrong_subtask_number_is_a_message_not_a_crash(self):
        self.to_verify()
        self.assertIn("99", self.refused("cycle", "verify", "99", "ok"))

    def test_a_factory_problem_does_not_stop_a_cycle_from_closing(self):
        self.to_verify()
        with mock.patch.object(team, "record_track", side_effect=team.factory.FactoryError("no git")):
            out = self.ok("cycle", "verify", "1", "ok")
        self.assertIn("track record was not updated", out)
        self.assertEqual(self.cyc()["phase"], "closed")

    def test_conversations_are_held_until_the_retro_and_released_at_close(self):
        import team
        econ_session = self.member("econ")["session"]
        transcript = os.path.join(self.claude, "projects", "-proj", econ_session + ".jsonl")
        self.write(transcript, '{"type": "assistant"}\n')
        self.write(os.path.join(transcript[:-6], "subagents", "agent-1.jsonl"), "{}\n")
        self.ok("cycle", "start", "q", pane=self.human)
        roles = [r["role"] for r in self.cyc()["sessions"]]
        self.assertEqual(roles, ["orchestrator", "econ"])
        audit = self.hire("audit", "read the plan")
        self.assertIn("audit", [r["role"] for r in self.cyc()["sessions"]])
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), goal="g", decisions="d", team="econ, audit")
        self.ok("cycle", "approve", pane=self.human)
        held = team.held_dir(team.resolve_space()[0], self.cyc())
        copy = os.path.join(held, f"econ-{econ_session}")
        self.assertTrue(os.path.isfile(os.path.join(copy, econ_session + ".jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(copy, "subagents", "agent-1.jsonl")))
        self.ok("fire", "audit")
        row = next(r for r in self.cyc()["sessions"] if r["role"] == "audit")
        self.assertIn("ended", row)  # a fired member's conversation stays listed
        with open(os.path.join(cycles.folder(self.project, self.cyc()), "sessions.toml")) as fh:
            self.assertIn('role = "audit"', fh.read())
        listing = self.ok("cycle", "sessions")
        self.assertIn(copy, listing)
        self.assertIn("audit", listing)
        self.ok("assign", "econ", "--subtask", "1")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        self.ok("done", str(task), "rows", "--evidence", "pytest ok", pane=self.econ)
        self.ok("cycle", "verify", "1", "ok")
        self.assertEqual(self.cyc()["phase"], "closed")
        self.assertTrue(os.path.isdir(held))  # kept after the cycle closes, until a retro reads them
        self.ok("retro", "start")
        retro = retros.active(self.project)
        self.assertIn(copy, self.ok("retro", "sessions"))
        fill(self.project, retro, project="001: fine")
        self.assertIn("released the transcript copies", self.ok("retro", "close"))
        self.assertFalse(os.path.isdir(held))
        self.assertTrue(os.path.isfile(transcript))  # originals are never touched

    def close_a_cycle(self, title):
        self.ok("cycle", "start", title, pane=self.human)
        with cycles.editing(self.project, cycles.active(self.project)["id"]) as st:
            cycles.set_phase(st, "closed")
        return cycles.latest(self.project)

    def test_the_retro_covers_every_cycle_closed_since_the_last_one(self):
        import team
        self.write(os.path.join(self.claude, "projects", "-proj", self.member("econ")["session"] + ".jsonl"), "{}\n")
        first, second = self.close_a_cycle("q"), self.close_a_cycle("r")
        self.assertIn("retro: 2 closed cycles wait (001, 002)", self.ok("flow"))
        self.assertIn("not due yet", self.ok("retro"))
        with mock.patch("time.time", return_value=time.time() + 5 * 3600):
            self.assertIn("-> offer the retro now", self.ok("retro"))
        self.assertIn("not a member", self.refused("retro", "start", pane=self.econ))
        self.ok("retro", "start")
        self.assertTrue(self.orch_prompts("/retro cycles 001, 002"))
        retro = retros.active(self.project)
        with open(retros.doc_path(self.project, retro)) as fh:
            doc = fh.read()
        self.assertIn("[q](../../cycles/001-q/plan.md): cycle 001 (light)", doc)
        self.assertIn("Project section of retro.md is empty", self.refused("retro", "close"))
        fill(self.project, retro, evidence_free=True, project="001: fine")
        self.assertIn("evidence.md is missing", self.refused("retro", "close"))
        fill(self.project, retro, project="001: fine; 002: fine")
        self.assertIn("kept the transcript copies", self.ok("retro", "close", "--keep-transcripts"))
        self.assertTrue(os.path.isdir(team.held_dir(team.resolve_space()[0], first)))
        self.assertEqual((cycles.load(self.project, 1)["retro"], cycles.load(self.project, 2)["retro"]), (1, 1))
        with open(cycles.plan_path(self.project, second)) as fh:
            self.assertIn("Covered by retro 001", fh.read())
        self.assertIn("retro: no closed cycle waits", self.ok("flow"))
        self.close_a_cycle("s")
        self.assertIn("retro: 1 closed cycle waits (003)", self.ok("flow"))  # the clock restarts

    def test_a_cycle_left_in_the_old_retro_phase_waits_for_a_retro(self):
        self.ok("cycle", "start", "q", pane=self.human)
        path = os.path.join(self.project, cycles.FOLDER, "001.json")
        with open(path) as fh:
            text = fh.read().replace('"phase": "plan"', '"phase": "retro"')
        with open(path, "w") as fh:
            fh.write(text)
        self.assertIsNone(cycles.active(self.project))
        self.assertEqual([c["id"] for c in retros.pending(self.project)], [1])

    def test_members_cannot_steer_the_cycle(self):
        self.assertIn("not a member", self.refused("cycle", "start", "x", pane=self.econ))
        self.ok("cycle", "start", "x")
        self.assertIn("only the human approves", self.refused("cycle", "approve", pane=self.econ))
        self.assertIn("not a member", self.refused("cycle", "advance", pane=self.econ))

    def test_cycles_can_be_turned_off(self):
        with open(self.team_file) as fh:
            text = fh.read()
        with open(self.team_file, "w") as fh:
            fh.write("cycles = false\n" + text)
        self.assertIn("cycles are off", self.refused("cycle", "start", "x"))
        self.assertNotIn("cycle:", self.ok("flow"))

    def test_plan_is_tagged_when_frozen_in_a_git_repo(self):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        os.rmdir(os.path.join(self.project, ".git"))
        git = lambda *a: subprocess.run(["git", "-C", self.project, *a], env=env, check=True,  # noqa: E731
                                        capture_output=True)
        git("init", "-q")
        self.ok("cycle", "start", "c9", "--size", "full", pane=self.human)
        fill(self.project, self.cyc(), goal="g", decisions="d")
        self.ok("cycle", "approve", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, self.cyc(), team="econ")
        self.assertIn("plan.md and the cycle's JSON are not committed yet",
                      self.refused("cycle", "approve", pane=self.human))
        git("add", "-A")
        git("commit", "-qm", "plan")
        space = team.Space(self.ws, self.team_file, self.team_data())
        checked = self.cyc()
        with cycles.editing(self.project, 1) as st:
            st["subtasks"][0]["status"] = "countered"  # changed between the check and the move
        git("add", "-A")
        git("commit", "-qm", "changed")
        with self.assertRaises(team.TeamError):
            team.cycle_transition(space, {"pane_id": self.orch}, checked, route="test")
        with cycles.editing(self.project, 1) as st:
            st["subtasks"][0]["status"] = "agreed"
        git("add", "-A")
        git("commit", "-qm", "agreed again")
        self.assertEqual(subprocess.run(["git", "-C", self.project, "tag"], capture_output=True).stdout, b"")
        self.ok("cycle", "approve", pane=self.human)  # no leftover tag in the way
        self.assertEqual(self.cyc()["frozen_at"], "prereg/001-c9")
        tags = subprocess.run(["git", "-C", self.project, "tag"], capture_output=True, text=True).stdout
        self.assertIn("prereg/001-c9", tags)


if __name__ == "__main__":
    unittest.main()
