import collections
import json
import os
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_cycles import fill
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
        open(os.path.join(self.root, "team.toml"), "w").close()
        self.panes = [{"pane_id": "w1:p1", "label": "team:econ", "cwd": os.path.join(self.root, "sub")},
                      {"pane_id": "w1:p2", "label": "team:orchestrator", "cwd": self.root}]

    def board(self):
        b = board.Board()
        b.refresh(self.panes)
        return b

    def test_finds_the_team_from_its_panes(self):
        self.assertEqual(board.find_root(self.panes), self.root)
        self.assertIsNone(board.find_root([{"pane_id": "x", "cwd": self.root}]))  # no team label

    def test_tasks_list_open_first_then_recent(self):
        tasks.add(self.root, "econ", "rows")
        tasks.add(self.root, "audit", "replicate")
        tasks.close(self.root, 1, "done", "ok")
        items = self.board().task_items()
        self.assertEqual([t["id"] for t in items], [2, 1])
        self.assertTrue(board.task_line(items[0], 60).startswith("● #2   audit"))
        self.assertTrue(board.task_line(items[1], 60).startswith("✓ #1"))

    def test_cycle_strip_grid_and_gate(self):
        cycles.start(self.root, "q-values")  # light: starts in plan
        with cycles.editing(self.root, 1) as st:
            cycles.add_subtask(st, "econ", "qvals.py", "tests pass", check_cmd="pytest")
            cycles.add_subtask(st, "audit", "replicate", "match", needs=[1])
            cycles.answer(st, 1, "econ", True)
        b = self.board()
        self.assertEqual(board.strip(b, 80), "◉ plan ─ ○ impl ─ ○ verify ─ ○ retro")
        gate, human = b.gate()
        self.assertFalse(human)
        self.assertIn("subtask 2 is proposed", gate)
        rows = board.grid(b, 60)
        self.assertIn("plan", rows[0])
        self.assertTrue(rows[1].startswith("orch"))
        self.assertIn("grill", rows[1])
        self.assertIn("1✓", next(r for r in rows if r.startswith("econ")))
        self.assertIn("2?", next(r for r in rows if r.startswith("audit")))
        with cycles.editing(self.root, 1) as st:
            cycles.answer(st, 2, "audit", True)
        fill(self.root, cycles.load(self.root, 1), goal="g", decisions="d", team="econ, audit")
        gate, human = self.board().gate()
        self.assertEqual((gate, human), ("ready for you to approve the plan (this freezes it)", True))
        with cycles.editing(self.root, 1) as st:
            cycles.set_phase(st, "implement")
        rows = board.grid(self.board(), 60)
        self.assertIn("assigns", rows[1])
        self.assertIn("2·", next(r for r in rows if r.startswith("audit")))  # agreed, waiting
        fields = dict(board.subtask_fields(self.board(), 1))
        self.assertEqual((fields["check"], fields["cmd"]), ("tests pass", "pytest"))

    def test_map_draws_the_sections_and_details_follow_focus(self):
        tasks.add(self.root, "econ", "rows")
        cycles.start(self.root, "q-values")
        app = agentmap.App(None)
        app.styles = collections.defaultdict(int)
        app.board.refresh(self.panes)
        text = "\n".join(t for t, _ in app.board_lines(70))
        self.assertIn("TASKS", text)
        self.assertIn("CYCLE 001 · light · q-values", text)
        self.assertIn("◉ plan", text)
        app.handle(ord("c"))
        self.assertEqual(app.focus, "cycle")
        app.handle(27)
        self.assertEqual(app.focus, "map")
        app.handle(ord("o"))
        self.assertEqual(app.focus, "tasks")


class ApproveRoutesTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "ok", pane=self.econ)
        self.ok("cycle", "start", "q")
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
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


if __name__ == "__main__":
    unittest.main()
