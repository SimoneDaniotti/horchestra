"""The human's decisions after a retro, one block per kind, taken from the agent map."""

import collections
import os
import subprocess
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_factory import GIT_ENV, seed_role, write
from tests.test_journeys import JourneyCase
import agentmap
import board
import factory
import friction
import team


class DecideTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.factory = os.path.join(self.tmp, "factory")
        patcher = mock.patch.dict(os.environ, {"HORCHESTRA_FACTORY": self.factory, **GIT_ENV})
        patcher.start()
        self.addCleanup(patcher.stop)
        factory.init(self.factory, fetch=False)
        seed_role(self.factory, skills=[])
        factory.commit(self.factory, "seed")
        self.init_team()
        self.human = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))

    def propose(self):
        """What a retro leaves: a new role, an edited one, two rule files, a report for Horchestra."""
        seed_role(self.factory, "bench", skills=[])
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\nName the break each test failed on.\n")
        write(os.path.join(self.factory, "orchestrator", "checks.md"), "# Checks\n\n- Break each check first.\n")
        write(os.path.join(self.factory, "orchestrator", "plans.md"), "# Plans\n\n- Walk the demo through.\n")
        factory.catalog(self.factory)  # Horchestra's bookkeeping: not a proposal of its own
        self.ok("friction", "candidate for Horchestra: walk the demo", "--evidence", "plans.md; cycle 1")

    def blocks(self):
        return {d["key"]: d for d in board.decisions(self.project)}

    def test_the_map_shows_one_block_per_kind(self):
        self.assertEqual(self.blocks(), {})
        self.propose()
        blocks = self.blocks()
        self.assertEqual(list(blocks), ["roles", "rules", "horchestra"])
        self.assertEqual(board.decision_line(blocks["roles"]), "Roles (2): bench, econ")
        self.assertEqual(board.decision_line(blocks["rules"]), "Orchestrator rules (2): checks.md, plans.md")
        self.assertEqual(board.decision_line(blocks["horchestra"]), "Horchestra (1 report): #1")

    def test_each_kind_is_accepted_or_rejected_on_its_own(self):
        self.propose()
        self.assertIn("accepted: ♻️ refactor: accept proposed roles: bench, econ",
                      self.ok("factory", "accept", "--kind", "roles", pane=self.human))
        self.assertEqual(list(factory.pending(self.factory)), ["rules"])
        self.assertIn("rejected orchestrator/checks.md, orchestrator/plans.md",
                      self.ok("factory", "reject", "--kind", "rules", pane=self.human))
        self.assertEqual(factory.dirty(self.factory), "", "nothing left to hold the retro open, not even CATALOG.md")
        self.assertEqual(team.factory_problems(), [])
        self.assertIn("bench", open(os.path.join(self.factory, "CATALOG.md")).read())

    def test_rejecting_the_roles_puts_the_catalog_back(self):
        self.propose()
        self.ok("factory", "reject", "--kind", "roles", pane=self.human)
        self.assertNotIn("CATALOG.md", factory.dirty(self.factory))
        self.ok("factory", "accept", "--kind", "rules", pane=self.human)
        self.assertEqual(factory.dirty(self.factory), "")
        self.assertNotIn("bench", open(os.path.join(self.factory, "CATALOG.md")).read())

    def test_an_agent_decides_nothing(self):
        self.propose()
        for argv in (["factory", "accept", "--kind", "roles"], ["factory", "reject", "--kind", "rules"],
                     ["friction", "approve", "1"]):
            code, _, err = self.run_team(*argv)  # typed in the orchestrator's pane
            self.assertEqual(code, 1)
            self.assertIn("only the human", err)
        self.assertEqual(list(factory.pending(self.factory)), ["roles", "rules"])

    def test_the_map_runs_the_decision_after_a_second_press(self):
        self.propose()
        app = agentmap.App(None)
        app.styles = collections.defaultdict(int)
        app.board.root = self.project
        app.board.decisions = board.decisions(self.project)
        app.refresh = lambda: None
        lines = [line[0] for line in app.board_lines(80)]
        self.assertTrue(lines[0].startswith("── DECIDE  m"))
        self.assertIn(" ! Roles (2): bench, econ", lines)
        ran = []
        with mock.patch.object(subprocess, "run", lambda argv, **kw: ran.append(argv) or
                               subprocess.CompletedProcess(argv, 0, "accepted", "")):
            app.handle(ord("m"))
            app.handle(curses_down())
            app.handle(ord("y"))
            self.assertEqual(ran, [], "one press only asks again")
            app.handle(ord("n"))  # a different decision starts over
            app.handle(ord("y"))
            app.handle(ord("y"))
        self.assertEqual(ran[-1][-4:], ["factory", "accept", "--kind", "rules"])
        self.assertEqual(len(ran), 1)

    def test_f_opens_the_blocks_files(self):
        self.propose()
        self.assertEqual(self.blocks()["roles"]["view"][:1], ["factory"])
        root, target, _ = team.view_target(team.Space(self.ws, self.team_file, team.load(self.team_file)),
                                           self.blocks()["roles"]["view"])
        self.assertEqual(root, self.factory)
        self.assertTrue(os.path.exists(os.path.join(root, target)))
        root, target, _ = team.view_target(team.Space(self.ws, self.team_file, team.load(self.team_file)),
                                           ["friction"])
        with open(os.path.join(root, target)) as fh:
            page = fh.read()
        self.assertIn("candidate for Horchestra: walk the demo", page)
        self.assertIn("plans.md; cycle 1", page)

    def test_a_report_the_human_sends_on_reaches_the_maintainer(self):
        self.propose()
        self.assertEqual(friction.reminder(), "")
        self.ok("friction", "approve", "1", pane=self.human)
        self.assertIn("1 friction report waits", friction.reminder())
        self.assertNotIn("horchestra", self.blocks())


def curses_down():
    import curses
    return curses.KEY_DOWN
