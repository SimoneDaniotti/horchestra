import os
import tempfile
import unittest

from tests import helpers  # noqa: F401
from tests import test_cycles
from tests.test_cycles import fill
from tests.test_journeys import JourneyCase
import board
import cycles
import explore
import tasks


class ExploreStateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def test_findings_render_as_claims_and_free_text_survives(self):
        state = explore.start(self.root, "Cheaper labels?")
        self.assertTrue(os.path.isfile(os.path.join(explore.scratch_path(self.root, state), "README.md")))
        with explore.editing(self.root, 1) as st:
            explore.add_finding(st, "  half the labels   repeat ", "scratch/dups.py: 51%", by="econ")
            explore.add_finding(st, "the API caps at 100/s")
        path = explore.doc_path(self.root, state)
        with open(path) as fh:
            text = fh.read()
        self.assertIn("nothing here is decided", text)
        self.assertIn("**F1** (unconfirmed; econ,", text)
        self.assertIn("half the labels repeat Evidence: scratch/dups.py: 51%", text)
        text = text.replace(f"{cycles.MARK.format('question')}\n<!-- {explore.HINTS['question']} -->",
                            f"{cycles.MARK.format('question')}\nCan we label for less?")
        with open(path, "w") as fh:
            fh.write(text)
        with explore.editing(self.root, 1) as st:
            explore.drop_finding(st, 2, "it was the test key")
        with open(path) as fh:
            text = fh.read()
        self.assertIn("Can we label for less?", text)
        self.assertIn("**F2** (dropped: it was the test key", text)
        self.assertEqual([f["n"] for f in explore.chosen(explore.load(self.root, 1))], [1])
        with self.assertRaisesRegex(explore.ExploreError, "no finding F7"):
            explore.chosen(explore.load(self.root, 1), [7])

    def test_pick_needs_a_number_when_several_are_open(self):
        with self.assertRaisesRegex(explore.ExploreError, "no open exploration"):
            explore.pick(self.root)
        explore.start(self.root, "a")
        self.assertEqual(explore.pick(self.root)["id"], 1)
        explore.start(self.root, "b")
        with self.assertRaisesRegex(explore.ExploreError, "give its number"):
            explore.pick(self.root)
        with explore.editing(self.root, 1) as st:
            explore.close(st)
        self.assertEqual(explore.pick(self.root)["id"], 2)
        with self.assertRaisesRegex(explore.ExploreError, "closed"):
            explore.pick(self.root, 1)
        self.assertEqual(board.explore_text(self.root), "explore 002: 0 findings · b")
        explore.start(self.root, "c")
        self.assertEqual(board.explore_text(self.root), "explore: 2 open")

    def test_a_seeded_cycle_lists_the_claims_and_align_must_name_each(self):
        seed = {"explore": 3, "title": "labels", "findings": [{"n": 1, "text": "dups", "evidence": "x"},
                                                              {"n": 4, "text": "cap", "evidence": ""}]}
        state = cycles.start(self.root, "cheaper labels", size="full", seed=seed)
        with open(cycles.plan_path(self.root, state)) as fh:
            plan = fh.read()
        self.assertIn("## Claims from exploration 003", plan)
        self.assertIn("- **F4**: cap", plan)
        fill(self.root, state, goal="g", decisions="D1 F1 confirmed by a dedup test")
        self.assertEqual(cycles.missing(self.root, state, []),
                         ["Decisions does not say what happens to exploration claim F4"])
        fill(self.root, state, decisions="D1 F1 confirmed by a dedup test\nD2 F4 out of scope: vendor issue")
        self.assertEqual(cycles.missing(self.root, state, []), [])


class ExploreJourneyTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "warmed up", pane=self.econ)
        self.human = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))  # a plain shell: the human

    cyc = test_cycles.CycleJourneyTest.cyc
    orch_prompts = test_cycles.CycleJourneyTest.orch_prompts
    refused = test_cycles.CycleJourneyTest.refused

    def test_explore_runs_beside_the_cycle_and_seeds_a_full_one(self):
        out = self.ok("explore", "start", "cheaper", "labels", pane=self.human)
        self.assertIn("exploration 001 started: docs/explore/001-cheaper-labels/findings.md", out)
        self.assertTrue(self.orch_prompts("Exploration 001 \"cheaper labels\" is open"))
        self.assertIn("for the orchestrator or the human", self.refused("explore", "start", "x", pane=self.econ))

        # A cycle is open; econ owns its subtask, so econ cannot explore.
        self.ok("cycle", "start", "c9", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "c")
        self.assertIn("owns open subtask 1", self.refused("assign", "econ", "--explore", "1", "look"))
        scout = self.hire("scout", "sample 100 labels", "--explore", "1")
        brief = self.herdr.prompts_to(scout)[-1]
        self.assertIn("exploration 001, not cycle work", brief)
        self.assertIn("docs/explore/001-cheaper-labels/scratch/", brief)
        self.assertIn("horchestra-team explore finding 1", brief)
        self.assertEqual(self.cyc()["adhoc"], [])  # exploration work is not the cycle's
        scout_task = next(t for t in tasks.load(self.project)["tasks"] if t["role"] == "scout")
        self.assertEqual(scout_task["explore"], 1)

        self.ok("explore", "finding", "1", "half", "repeat", "--evidence", "scratch/dups.py", pane=scout)
        self.assertTrue(self.orch_prompts("scout recorded finding F1 in exploration 001: half repeat"))
        self.ok("explore", "finding", "rate", "cap", "100/s")  # the only open one
        self.assertIn('exploration 001 "cheaper labels": 2 findings', self.ok("flow"))
        self.assertIn("F2 (unconfirmed; orchestrator", self.ok("explore"))
        self.ok("explore", "drop", "--finding", "2", "test", "key")

        self.assertIn("open tasks #", self.refused("explore", "close"))
        self.ok("done", str(scout_task["id"]), "sampled", pane=scout)  # no evidence needed
        self.ok("explore", "close", "1")
        self.assertNotIn("exploration 001", self.ok("flow"))

        # Close the cycle in the way, then seed a new one from the exploration.
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "closed")
        self.assertIn("is full", self.refused("cycle", "start", "x", "--from-explore", "1", "--size", "light",
                                              pane=self.human))
        self.ok("cycle", "start", "cheaper labels", "--from-explore", "1", pane=self.human)
        c = self.cyc()
        self.assertEqual((c["size"], c["phase"]), ("full", "align"))
        self.assertEqual([f["n"] for f in c["seed"]["findings"]], [1])  # F2 was dropped
        self.assertTrue(self.orch_prompts("starts from exploration 001"))
        fill(self.project, c, goal="g", decisions="D1 dedup first")
        self.assertIn("claim F1", self.refused("cycle", "approve", pane=self.human))
        with open(explore.doc_path(self.project, explore.load(self.project, 1))) as fh:
            self.assertIn("**F1** (carried into cycle 002", fh.read())
