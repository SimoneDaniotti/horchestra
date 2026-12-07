import collections
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_cycles import REVIEWED, fill
from tests.test_journeys import JourneyCase
import agentmap
import board
import cycles
import tasks


class BoardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "proj")
        os.makedirs(os.path.join(self.root, "sub"))
        with open(os.path.join(self.root, "team.toml"), "w") as fh:
            fh.write('[[member]]\nrole = "econ"\n[[member]]\nrole = "audit"\n')
        self.panes = [{"pane_id": "w1:p1", "label": "team:econ", "cwd": os.path.join(self.root, "sub")},
                      {"pane_id": "w1:p2", "label": "team:orchestrator", "cwd": self.root}]

    def board(self):
        b = board.Board()
        b.refresh(self.panes)
        return b

    def test_finds_the_team_from_its_panes(self):
        self.assertEqual(board.find_root(self.panes), self.root)
        self.assertIsNone(board.find_root([{"pane_id": "x", "cwd": self.root}]))  # no team label

    def test_the_gate_is_not_offered_while_an_owner_is_off_the_team(self):
        cycles.start(self.root, "q")
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "ghost", "rows", "tests", files=["a.py"])
        self.assertIn("owner ghost is not on the team", self.board().gate()[0])

    def test_ages_are_right_in_summer_and_winter(self):
        before = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Rome"
        time.tzset()
        try:
            for stamp, epoch in (("2026-07-01T10:00:00Z", 1782900000), ("2026-12-01T10:00:00Z", 1796119200)):
                self.assertEqual(board.age(stamp, now=epoch + 60), "1m")
                self.assertEqual(cycles._when(stamp), epoch)
        finally:
            os.environ.pop("TZ") if before is None else os.environ.__setitem__("TZ", before)
            time.tzset()

    def test_tasks_list_open_first_then_recent(self):
        tasks.add(self.root, "econ", "rows")
        tasks.add(self.root, "audit", "replicate")
        tasks.close(self.root, 1, "done", "ok")
        items = self.board().task_items()
        self.assertEqual([t["id"] for t in items], [2, 1])
        tasks.add(self.root, "econ", "a long brief " * 12)
        block = board.task_block(self.board().task_items()[1], 40, 4)
        self.assertEqual(len(block), 4)
        self.assertTrue(block[-1].endswith("…"))
        self.assertTrue(all(len(line) <= 40 for line in block))

    def test_the_gate_and_a_subtasks_fields(self):
        cycles.start(self.root, "q-values")  # light: starts in plan
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "econ", "qvals.py", "tests pass", check_cmd="pytest", files=["qvals.py"])
            cycles.add_subtask(st, "audit", "replicate", "match", needs=[1], files=["audit/*"])
            cycles.review(st, dict.fromkeys(("goal", "complete", "safe", "buildable"), "yes"), "fresh eyes")
            cycles.answer(st, 1, "econ", True)
        b = self.board()
        gate, human = b.gate()
        self.assertFalse(human)
        self.assertIn("subtask 2 is proposed", gate)
        with cycles.editing(self.root, 1) as st:
            cycles.answer(st, 2, "audit", True)
        fill(self.root, cycles.load(self.root, 1), goal="g", decisions="d", team="econ, audit")
        gate, human = self.board().gate()
        self.assertEqual((gate, human), ("ready for you to approve the plan (this freezes it)", True))
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "implement")
        fields = dict(board.subtask_fields(self.board(), 1))
        self.assertEqual((fields["check"], fields["cmd"]), ("tests pass", "pytest"))

    def test_a_pending_amendment_is_the_humans_gate(self):
        cycles.start(self.root, "q-values")
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "econ", "qvals.py", "tests pass")
            cycles.set_phase(st, "implement")
        self.assertEqual(self.board().gate()[1], False)  # implement has no gate of its own
        with cycles.editing(self.root, 1) as st:
            cycles.amend(st, "add a robustness subtask")
        b = self.board()
        self.assertEqual(b.gate(), ("ready for you to approve amendment A1: add a robustness subtask", True))
        self.assertEqual(agentmap.cycles_gate(b.cycle), "amendment A1")

        app = agentmap.App(None)
        app.board, app.refresh = b, lambda: None
        done = mock.Mock(stdout="amendment A1 approved\n", stderr="")
        with mock.patch.object(agentmap.subprocess, "run", return_value=done) as run:
            app.approve()
            self.assertIn("press y again to approve: amendment A1", app.notice[1])
            run.assert_not_called()
            app.approve()
        self.assertEqual(run.call_args.args[0][-2:], ["cycle", "approve"])
        self.assertEqual(app.notice[1], "amendment A1 approved")

        with cycles.editing(self.root, 1) as st:
            cycles.pending_amendment(st)["approved"] = cycles.stamp()
        self.assertEqual(self.board().gate()[1], False)

    def test_cycle_graph_stacks_when_narrow_and_runs_across_when_wide(self):
        import views
        cycles.start(self.root, "q-values")
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "econ", "qvals.py", "tests pass")
        phases = board.cycle_phases(self.board())
        self.assertEqual([p["status"] for p in phases], ["now", "next", "next"])
        self.assertIn("orch grill", phases[0]["chips"])
        self.assertIn("econ 1?", phases[0]["chips"])
        narrow, boxes = views.render_cycle(phases, 32, "phase:verify")
        self.assertIn("◉ PLAN", narrow.text())
        self.assertIn("▼", narrow.text())
        self.assertEqual([k for k, _ in narrow.edges], ["phase:implement", "phase:verify"])
        self.assertLess(boxes["phase:plan"][0], boxes["phase:verify"][0])  # stacked
        wide, boxes = views.render_cycle(phases, 120)
        self.assertIn("───▶", wide.text())
        self.assertEqual(boxes["phase:plan"][0], boxes["phase:verify"][0])  # one row
        fill(self.root, cycles.load(self.root, 1), goal="Add BH q-values per family.", decisions="D1 stdlib only")
        fields = dict(board.phase_fields(self.board(), "plan"))
        self.assertIn("approve the plan", fields["you"])
        self.assertEqual((fields["goal"], fields["decide"]), ("Add BH q-values per family.", "D1 stdlib only"))
        self.assertEqual(board.plan_rel(self.board()), os.path.join("docs", "cycles", "001-q-values", "plan.md"))
        self.assertIn("econ · proposed · qvals.py", fields["#1"])

    def test_the_retro_line_counts_waiting_cycles_and_the_time_left(self):
        import time
        import retros
        self.assertEqual(board.retro_text(self.root), "")
        cycles.start(self.root, "q")
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "closed")
        self.assertEqual(board.retro_text(self.root, now=time.time() + 3600),
                         "retro: 1 closed cycle waiting · due in 3.0h")
        self.assertIn("due now", board.retro_text(self.root, now=time.time() + 5 * 3600))
        retros.start(self.root)
        self.assertEqual(board.retro_text(self.root), "retro 001 open over 1 cycle")

    def test_map_draws_the_sections_and_details_follow_focus(self):
        tasks.add(self.root, "econ", "rows")
        cycles.start(self.root, "q-values")
        app = agentmap.App(None)
        app.styles = collections.defaultdict(int)
        app.board.refresh(self.panes)
        text = "\n".join("".join(r[1] for r in line[1]) if line[0] == "runs" else line[0]
                          for line in app.board_lines(70))
        self.assertNotIn("TASKS", text)  # hidden until `o`
        self.assertNotIn("needs:", text)  # the gate only when it is the human's turn
        self.assertFalse(app.show_details or app.show_activity)
        self.assertIn("CYCLE 001 · light", text)
        self.assertIn("◉ PLAN", text)
        app.handle(ord("c"))
        self.assertEqual(app.focus, "cycle")
        app.board_lines(70)  # picks the current phase
        self.assertEqual(app.cycle_phase, "phase:plan")
        app.handle(ord("j"))
        self.assertEqual(app.cycle_phase, "phase:implement")
        app.handle(27)
        self.assertEqual(app.focus, "map")
        app.handle(ord("o"))
        self.assertEqual(app.focus, "tasks")
        # Clicks: every task line and phase box is a target.
        targets = {line[2] for line in app.board_lines(70) if len(line) > 2 and isinstance(line[2], str)}
        self.assertIn("task:0", targets)
        boxes = [k for line in app.board_lines(70) if line[0] == "runs" for _, _, k in line[2]]
        self.assertIn("phase:verify", boxes)
        with mock.patch.object(app, "view") as view:
            app.click_board("phase:verify", double=True)
            view.assert_called_once()  # double-click: plan.md in the file viewer
        self.assertEqual(app.view_args(), [board.plan_rel(app.board), "--heading", "Verification log"])
        app.click_board("phase:plan", double=False)
        self.assertEqual(app.view_args()[-1], "Goal")  # light: align happens inside plan
        self.assertTrue(app.click_board("phase:verify", double=False))
        self.assertEqual((app.focus, app.cycle_phase, app.cycle_sub), ("cycle", "phase:verify", False))
        app.click_board("task:0", double=False)
        self.assertEqual((app.focus, app.board_sel["tasks"]), ("tasks", 0))
        self.assertFalse(app.click_board("w1:p2", double=False))  # an agent: the map handles it
        app.handle(27)
        self.assertFalse(app.show_tasks)

    def test_the_map_asks_for_the_approval_only_when_it_waits(self):
        cycles.start(self.root, "q", size="full")
        app = agentmap.App(None)
        app.styles = collections.defaultdict(int)

        def text():
            app.board.refresh(self.panes)
            return "\n".join("".join(r[1] for r in line[1]) if line[0] == "runs" else line[0]
                             for line in app.board_lines(34))
        self.assertNotIn("approve", text())
        self.assertIn("agreeing goal and decisions", text().split("ALIGN")[1].splitlines()[1])
        fill(self.root, cycles.load(self.root, 1), goal="g", decisions="d")
        self.assertIn("! approve the alignment: y y", text())
        self.assertIn("! your approval: y y", text().split("ALIGN")[1].splitlines()[1])
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "plan")
            cycles.add_subtask(st, "econ", "a", "c")
            cycles.add_subtask(st, "econ", "b", "c")
            cycles.set_phase(st, "implement")
            st["subtasks"][0]["status"] = "done"
        self.assertIn("building · 1/2 done", text().split("IMPLEMENT")[1].splitlines()[1])

    def test_a_blocked_task_marks_its_agent(self):
        tasks.add(self.root, "econ", "rows")
        tasks.close(self.root, 1, "blocked", "no data")
        app = agentmap.App(None)
        app.own_pane = ""  # the tests may run inside a Herdr pane with one of these ids
        app.panes = [dict(p, agent="claude", tokens={"agentmap_role": p["label"][5:]}) for p in self.panes]
        app.board.refresh(self.panes)
        app.rebuild()
        self.assertEqual({n.name: n.alert for n in app.order}, {"econ": "blocked #1", "orchestrator": ""})
        self.assertIn("! blocked #1", agentmap.views.render_cards(app.roots, 34)[0].text())


class ViewTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.calls = []
        real = __import__("herdr_client").call

        def call(*argv, **kw):
            if argv[:3] == ("plugin", "pane", "open"):
                self.calls.append(argv)
                return {}
            return real(*argv, **kw)
        patcher = mock.patch("herdr_client.call", call)
        patcher.start()
        self.addCleanup(patcher.stop)

    def env_of(self, argv):
        return dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--env")

    def test_view_opens_beside_the_orchestrator_on_the_right_root(self):
        self.write(os.path.join(self.project, "README.md"), "x")
        self.ok("view", "README.md:3")
        argv = self.calls[-1]
        self.assertEqual(argv[argv.index("--target-pane") + 1], self.orch)
        self.assertNotIn("--workspace", argv)
        env = self.env_of(argv)
        self.assertEqual((env["HERDR_FILE_VIEWER_ROOT"], env["HERDR_FILE_VIEWER_OPEN"]),
                         (self.project, "README.md:3"))
        self.ok("view", "README.md", "--heading", "Goal")
        self.assertEqual(self.env_of(self.calls[-1])["HERDR_FILE_VIEWER_HEADING"], "Goal")
        self.ok("view", "econ")
        self.assertNotIn("HERDR_FILE_VIEWER_OPEN", self.env_of(self.calls[-1]))
        self.assertIn("not a member, `factory`", self.run_team("view", "nope.txt")[2])

    def test_map_f_key_views_the_selection(self):
        app = agentmap.App(None)
        app.focus = "cycle"
        app.cycle_sub = True
        app.board.cycle = {"subtasks": [{"n": 2, "owner": "econ"}]}
        self.assertEqual(app.view_args(), ["subtask", "2"])
        app.focus = "tasks"
        app.board.tasks = [{"id": 1, "role": "econ", "state": "open", "text": "x"}]
        self.assertEqual(app.view_args(), ["econ"])


class ApproveRoutesTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "ok", pane=self.econ)
        self.ok("cycle", "start", "q")
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, cycles.active(self.project), goal="g", decisions="d", team="econ")

    def test_the_approve_key_works_from_any_pane_but_only_through_herdr(self):
        code, _, err = self.run_team("cycle", "approve", "--via-key")  # typed in the orchestrator
        self.assertEqual(code, 1)
        self.assertIn("for Herdr's approve key", err)
        with mock.patch.dict(os.environ, {"HERDR_PLUGIN_ID": "horchestra"}):
            self.ok("cycle", "approve", "--via-key")  # focus is on the orchestrator pane
        state = cycles.active(self.project)
        self.assertEqual((state["phase"], state["approvals"][0]["route"]), ("implement", "key"))

    def test_the_map_approves_with_its_own_route(self):
        tab = self.herdr.add_tab(self.ws, "map")
        mappane = self.herdr.root_pane(tab)
        with mock.patch.dict(os.environ, {"HORCHESTRA_APPROVE_ROUTE": "map"}):
            self.ok("cycle", "approve", pane=mappane)
        self.assertEqual(cycles.active(self.project)["approvals"][0]["route"], "map")


class ReworkInImplementTest(JourneyCase):
    """A done subtask whose review finds fixes goes back to its owner as the same subtask."""

    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "ok", pane=self.econ)
        self.ok("cycle", "start", "q")
        for files in ("out/*", "more/*"):
            self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", files, "--deliverable", "rows",
                    "--check", "tests")
        for n in ("1", "2"):
            self.ok("cycle", "agree", n, pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, cycles.active(self.project), goal="g", decisions="d", team="econ")
        mappane = self.herdr.root_pane(self.herdr.add_tab(self.ws, "map"))
        self.ok("cycle", "approve", pane=mappane)
        self.ok("assign", "econ", "--subtask", "1")
        self.ok("done", "2", "rows written", "--evidence", "pytest: 3 passed", pane=self.econ)

    def test_a_done_subtask_is_reopened_and_assigned_again_while_implementing(self):
        state = cycles.active(self.project)
        self.assertEqual((state["phase"], cycles.subtask(state, 1)["status"]), ("implement", "done"))
        self.ok("cycle", "reopen", "1", "the review found two fixes")
        self.assertEqual(cycles.subtask(cycles.active(self.project), 1)["status"], "reopened")
        self.assertIn("assigned to econ", self.ok("assign", "econ", "--subtask", "1", "fix a and b"))

    def test_a_subtask_that_was_never_done_is_not_reopened(self):
        self.assertIn("subtask 2 is agreed", self.run_team("cycle", "reopen", "2", "why")[2])


if __name__ == "__main__":
    unittest.main()
