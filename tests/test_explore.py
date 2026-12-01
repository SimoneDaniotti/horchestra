import collections
import contextlib
import io
import os
import tempfile
import unittest

from tests import helpers  # noqa: F401
from tests import test_cycles
from tests.test_cycles import fill
from tests.test_journeys import JourneyCase
import agentmap
import board
import cycles
import explore
import tasks
import team


def write_section(root, key, text, number=1):
    """Fill a section of findings.md by hand, as the orchestrator does."""
    path = explore.doc_path(root, explore.load(root, number))
    with open(path) as fh:
        doc = fh.read()
    mark = cycles.MARK.format(key)
    head, _, rest = doc.partition(mark)
    with open(path, "w") as fh:
        fh.write(head + mark + "\n" + text + "\n" + rest[rest.index(cycles.END):])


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
        with explore.editing(self.root, 2) as st:
            explore.hand_off(st)
        with self.assertRaisesRegex(explore.ExploreError, "no open exploration"):
            explore.pick(self.root, working=True)  # handed off: nothing to work on
        with self.assertRaisesRegex(explore.ExploreError, "is handed off.*explore resume 2"):
            explore.add_finding(explore.load(self.root, 2), "late")

    def test_a_handoff_needs_its_sections_findings_and_evidence(self):
        state = explore.start(self.root, "labels")
        todo = "; ".join(explore.missing(self.root, state))
        for want in ("Question section", "Handoff section", "no finding"):
            self.assertIn(want, todo)
        with explore.editing(self.root, 1) as st:
            explore.add_finding(st, "half repeat")
        self.write("question", "cheaper?")
        self.write("handoff", "check F1 on the full set")
        self.assertEqual(explore.missing(self.root, explore.load(self.root, 1)),
                         ["F1 without evidence (record it again with --evidence and drop the old one)"])
        with explore.editing(self.root, 1) as st:
            explore.drop_finding(st, 1, "no evidence")
            explore.add_finding(st, "half repeat", "dups.py")
        self.assertEqual(explore.missing(self.root, explore.load(self.root, 1)), [])

    def test_stages_run_from_exploring_to_a_cycle_and_a_resume_needs_a_new_handoff(self):
        explore.start(self.root, "labels")
        with explore.editing(self.root, 1) as st:
            self.assertEqual(explore.stage(st), "exploring")
            explore.hand_off(st)
            self.assertEqual(explore.stage(st), "handed off")
            explore.resume(st)
            explore.hand_off(st)
            st["cycles"].append({"cycle": 4, "round": 2, "findings": [1]})
            self.assertEqual(explore.stage(st), "in cycle")
            with self.assertRaisesRegex(explore.ExploreError, "in cycle 004"):
                explore.resume(st)
            explore.close(st)
            self.assertEqual(explore.stage(st), "closed")
            explore.resume(st)
            explore.hand_off(st)
            self.assertEqual(explore.stage(st), "handed off")  # cycle 4 checked the earlier one

    def test_the_map_has_an_explore_block_of_its_own(self):
        open(os.path.join(self.root, "team.toml"), "w").close()
        panes = [{"pane_id": "w1:p2", "label": "team:orchestrator", "cwd": self.root}]
        b = board.Board()
        app = agentmap.App(None)
        app.styles = collections.defaultdict(int)
        app.board = b

        def lines():
            b.refresh(panes)
            return "\n".join("".join(part for _, part, _ in l[1]) if l[0] == "runs" else l[0]
                             for l in app.board_lines(50))
        self.assertIn("EXPLORE · none open", lines())
        for title in ("cheaper labels", "b", "c", "d"):
            explore.start(self.root, title)
        tasks.add(self.root, "scout", "sample", explore=1)
        text = lines()
        self.assertIn("◉ 001 cheaper labels", text)
        self.assertIn("scout · 0 findings", text)
        self.assertIn("nobody on it", text)
        self.assertIn("+1 more", text)
        with explore.editing(self.root, 1) as st:
            explore.hand_off(st)
        self.assertIn("handed off · needs a cycle", lines())
        self.assertTrue(app.click_board("explore:1", False))
        self.assertEqual((app.focus, app.explore_selected()), ("explore", 1))
        self.assertEqual(app.view_args()[1:], ["--heading", "Handoff"])
        self.assertTrue(app.view_args()[0].endswith("001-cheaper-labels/findings.md"))
        for _ in range(9):
            app.handle(ord("s"))
        self.assertEqual(app.explore_selected(), 4)
        self.assertIn("004 d", lines())  # the block scrolls to the selected one
        app.handle(27)
        self.assertEqual(app.focus, "map")

    def write(self, key, text):
        write_section(self.root, key, text)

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

    def test_a_refused_exploration_hire_leaves_no_member_behind(self):
        self.ok("explore", "start", "labels", pane=self.human)
        self.ok("cycle", "start", "c9", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "r", "--check", "c")
        self.ok("fire", "econ")
        self.assertIn("open subtask", self.refused("hire", "econ", "--explore", "1", "--task", "look"))
        self.assertEqual(self.team_data()["member"], [])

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
        self.assertIn('exploration 001 "cheaper labels" (exploring): 2 findings', self.ok("flow"))
        self.assertIn("F2 (unconfirmed; orchestrator", self.ok("explore"))
        self.ok("explore", "drop", "--finding", "2", "test", "key")

        # One mode at a time: an exploring member gets no cycle work.
        self.ok("cycle", "subtask", "add", "--owner", "scout", "--files", "x/*", "--deliverable", "x", "--check", "c")
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "implement")
            st["subtasks"][-1]["status"] = "agreed"
        self.assertIn("scout is exploring", self.refused("assign", "scout", "--subtask", "2"))
        self.assertIn("open tasks #", self.refused("explore", "handoff"))
        self.assertIn("open tasks #", self.refused("explore", "close"))
        self.ok("done", str(scout_task["id"]), "sampled", pane=scout)  # no evidence needed
        self.assertIn("not handed off yet", self.start_from_1())
        self.assertIn("Handoff section of findings.md is empty", self.refused("explore", "handoff"))
        write_section(self.project, "question", "cheaper?")
        write_section(self.project, "handoff", "check F1")
        self.assertIn("for the orchestrator or the human", self.refused("explore", "handoff", pane=self.econ))
        self.ok("explore", "handoff", pane=self.human)
        self.assertTrue(self.orch_prompts("exploration 001 handed off"))
        self.assertIn("(handed off)", self.ok("flow"))
        self.assertIn("is handed off", self.refused("assign", "scout", "--explore", "1", "more"))
        self.assertIn("is handed off", self.refused("explore", "finding", "1", "late", pane=scout))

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
        with open(cycles.plan_path(self.project, c)) as fh:
            self.assertIn("Read its Handoff section: docs/explore/001-cheaper-labels/findings.md", fh.read())
        self.assertEqual(explore.stage(explore.load(self.project, 1)), "in cycle")

        # The cycle's close closes the exploration.
        with cycles.editing(self.project, 2) as st:
            cycles.set_phase(st, "closed")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            team.close_explored(team.Space(self.ws, self.team_file, self.team_data()), cycles.load(self.project, 2))
        self.assertIn("exploration 001 closed with it", out.getvalue())
        self.assertEqual(explore.stage(explore.load(self.project, 1)), "closed")
        self.assertNotIn("exploration 001", self.ok("flow"))

    def start_from_1(self):
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "closed")
        return self.refused("cycle", "start", "x", "--from-explore", "1", pane=self.human)
