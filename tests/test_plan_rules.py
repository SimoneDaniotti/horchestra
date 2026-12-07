import json
import os
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests import test_cycles
from tests.test_cycles import REVIEWED
from tests.test_journeys import JourneyCase, arg_after
from tests.test_memory import MemoryCase
import cycles
import kit
import team


def sub(n, owner, files, needs=()):
    return {"n": n, "owner": owner, "files": files, "needs": list(needs), "status": "proposed"}


class FilesTest(unittest.TestCase):
    def test_which_paths_collide(self):
        for a, b, same in [("a.py", "a.py", True), ("a.py", "b.py", False), ("src", "src/a.py", True),
                           ("src", "src2/a.py", False), ("src/*.py", "src/a.py", True), ("src/*.py", "src/a.md", False),
                           ("src/*.py", "src/*.md", False), ("src/**", "src/x/*.py", True), (".", "x", True),
                           ("src", "src/x/*.py", True), ("out/a*", "out/b*", False)]:
            self.assertEqual(cycles._same_files(a, b), same, (a, b))
            self.assertEqual(cycles._same_files(b, a), same, (b, a))
        self.assertEqual(cycles.parse_files(" ./a.py, b/ ,,a.py"), ["a.py", "b"])

    def test_only_subtasks_that_can_run_at_once_conflict(self):
        self.assertEqual(cycles.file_conflicts([sub(1, "a", ["x"]), sub(2, "b", ["x"])]), [(1, 2, "x")])
        self.assertEqual(cycles.file_conflicts([sub(1, "a", ["x"]), sub(2, "A", ["x"])]), [])  # one owner
        chain = [sub(1, "a", ["x"]), sub(2, "b", ["y"], [1]), sub(3, "c", ["x"], [2])]
        self.assertEqual(cycles.file_conflicts(chain), [])  # 3 waits for 1 through 2


class GateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        cycles.start(self.root, "q")

    def missing(self):
        return [m for m in cycles.missing(self.root, cycles.load(self.root, 1), ["a", "b"]) if "section" not in m]

    def test_a_new_cycle_needs_files_and_a_review_that_saw_every_subtask(self):
        answers = {"goal": "yes", "complete": "missed the codebook; added", "safe": "yes", "buildable": "yes"}
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "a", "d", "c")
            cycles.answer(st, 1, "a", True)
        self.assertTrue(any("names no files" in m for m in self.missing()))
        self.assertTrue(any("covers subtask 1" in m for m in self.missing()))
        with cycles.editing(self.root, 1) as st:
            cycles.edit_subtask(st, 1, files=["x"])
            cycles.answer(st, 1, "a", True)
            with self.assertRaisesRegex(cycles.CycleError, "must answer: safe"):
                cycles.review(st, dict(answers, safe=" "), "eyes")
            cycles.review(st, answers, "eyes")
        self.assertEqual(self.missing(), [])
        with open(cycles.plan_path(self.root, cycles.load(self.root, 1))) as fh:
            plan = fh.read()
        self.assertIn("- 1 files: `x`", plan)
        self.assertIn("Complete? missed the codebook; added", plan)
        with cycles.editing(self.root, 1) as st:  # a later subtask was not reviewed
            cycles.add_subtask(st, "b", "d", "c", files=["x"])
            cycles.answer(st, 2, "b", True)
        self.assertEqual(self.missing(), [
            "subtasks 1 and 2 both write x; split it, or let one need the other",
            "no fresh review of the plan covers subtask 2 (`cycle review`)"])

    def test_a_cycle_started_before_the_rules_keeps_its_own(self):
        with cycles.editing(self.root, 1) as st:
            for key in ("rules", "reviews", "handovers"):
                del st[key]
            cycles.add_subtask(st, "a", "d", "c")
            cycles.answer(st, 1, "a", True)
        self.assertEqual(self.missing(), [])
        with open(cycles.plan_path(self.root, cycles.load(self.root, 1))) as fh:
            self.assertNotIn("Plan review", fh.read())


class HandoverTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.human = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))
        self.ok("cycle", "start", "c9", pane=self.human)

    cyc = test_cycles.CycleJourneyTest.cyc
    refused = test_cycles.CycleJourneyTest.refused

    def implement(self):
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "implement")

    def session(self):
        return self.herdr.pane(self.orch)["agent_session"]["value"]

    def test_a_fresh_session_takes_over_from_the_plan(self):
        self.assertIn("in plan the conversation", self.refused("handover", "x"))
        self.implement()
        self.assertIn("orchestrator or the human", self.refused("handover", "x", pane=self.econ))
        old = self.session()
        with mock.patch("subprocess.Popen") as popen:
            self.assertIn("End your turn", self.ok("handover", "1 verified;", "2 is next"))
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-3:], ["handover", "--run", old])
        self.ok("handover", "--run", old)
        self.assertNotEqual(self.session(), old)
        self.assertEqual(self.team_data()["orchestrator"]["session"], self.session())
        cleared, brief = self.herdr.prompts_to(self.orch)[-2:]
        self.assertEqual(cleared, "/clear")
        self.assertIn("taking over cycle 001", brief)
        self.assertIn(old, [r["session"] for r in self.cyc()["sessions"]])  # kept for the retro
        with open(cycles.plan_path(self.project, self.cyc())) as fh:
            self.assertIn("1 verified; 2 is next", fh.read())

    def test_between_cycles_a_fresh_session_takes_over_from_a_note(self):
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "closed")
        self.assertIn("say what is done", self.refused("handover"))
        old = self.session()
        with mock.patch("subprocess.Popen"):
            self.assertIn(".orchestra/handover.md", self.ok("handover", "cycle 001 closed;", "retro is next"))
        self.ok("handover", "--run", old)
        self.assertNotEqual(self.session(), old)
        brief = self.herdr.prompts_to(self.orch)[-1]
        self.assertIn("no cycle is open", brief)
        self.assertIn(".orchestra/handover.md", brief)
        with open(os.path.join(self.project, ".orchestra", "handover.md")) as fh:
            self.assertIn("cycle 001 closed; retro is next", fh.read())

    def test_nothing_is_cleared_while_the_orchestrator_is_busy_or_someone_types(self):
        self.implement()
        old = self.session()
        for status, draft in (("working", False), ("blocked", False), ("idle", True)):
            self.herdr.set_status(self.orch, status)
            with mock.patch.object(team.outbox, "input_taken", return_value=draft), \
                    mock.patch.object(team, "prompt") as told:
                self.assertIn("handover", self.refused("handover", "--run", old))
            self.assertIn("did not happen", told.call_args.args[1])
        self.assertEqual(self.session(), old)
        self.assertNotIn("/clear", self.herdr.prompts_to(self.orch))

    def test_half_full_context_is_told_once_and_only_while_building(self):
        path = os.path.join(self.claude, "projects", "p", self.session() + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)

        def used(tokens):
            for found in __import__("glob").glob(os.path.join(self.claude, "projects", "*", self.session() + ".jsonl")):
                os.remove(found)
            with open(path, "w") as fh:
                fh.write(json.dumps({"type": "assistant", "message": {"usage": {
                    "input_tokens": 2, "cache_read_input_tokens": tokens}}}) + "\n{}\n")

        def notices():
            team.context_notice(self.herdr.pane(self.orch))
            return len([p for p in self.herdr.prompts_to(self.orch) if "half full" in p])
        used(600_000)
        self.assertEqual(notices(), 0)  # still planning with the human
        self.implement()
        used(400_000)
        self.assertEqual(notices(), 0)
        used(600_000)
        self.assertEqual((notices(), notices()), (1, 1))


class VerifierKitTest(MemoryCase):
    def test_only_a_verifier_gets_prove_checks(self):
        self.assertTrue(team.is_verifier({"role": "verifier"}))
        self.assertTrue(team.is_verifier({"role": "audit", "verifier": True}))
        self.assertFalse(team.is_verifier({"role": "econ"}))
        self.assertIn("prove-checks", kit.AUDIENCES["verifier"])
        self.assertNotIn("prove-checks", kit.AUDIENCES["member"] + kit.AUDIENCES["orchestrator"])

    def test_only_the_orchestrator_searches_skills_and_every_member_writes_simple_code(self):
        self.assertIn("find-skills", kit.AUDIENCES["orchestrator"])
        self.assertNotIn("find-skills", kit.AUDIENCES["verifier"])
        for audience in ("member", "verifier"):
            self.assertIn("simple-code", kit.AUDIENCES[audience])
        self.assertIn("read-through", kit.AUDIENCES["verifier"])
        self.assertNotIn("read-through", kit.AUDIENCES["member"])

    def test_horchestras_copy_has_its_own_skills(self):
        found = kit._find_skills(kit.VENDOR)
        for name in ("prove-checks", "read-through", "simple-code", "find-skills"):
            self.assertIn(name, found)
