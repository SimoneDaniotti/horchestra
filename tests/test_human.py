"""The human's decisions are refused when an agent runs them, however it dresses up."""

import contextlib
import io
import os
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_board import REVIEWED, fill
from tests.test_journeys import JourneyCase
import cycles
import human
import team

CLAUDE = {10: (9, "/bin/zsh -c horchestra-team cycle approve"), 9: (8, "/opt/x/claude --permission-mode auto"),
          8: (1, "-zsh"), 1: (0, "/sbin/launchd")}


class AncestorTest(unittest.TestCase):
    def test_a_command_under_an_agent_cli_has_that_ancestor(self):
        self.assertEqual(human.agent_ancestor(CLAUDE, 10), "claude")
        self.assertEqual(human.agent_ancestor({5: (4, "sh -c x"), 4: (1, "node /usr/lib/bin/codex resume")}, 5), "codex")

    def test_a_shell_in_a_terminal_has_none(self):
        table = {5: (4, "-zsh"), 4: (3, "/opt/homebrew/bin/herdr server"), 3: (1, "login -fpl me"), 1: (0, "launchd")}
        self.assertIsNone(human.agent_ancestor(table, 5))
        self.assertIsNone(human.agent_ancestor({}, 5))
        self.assertIsNone(human.agent_ancestor({5: (5, "-zsh")}, 5), "a table that loops ends")

    def test_a_folder_named_like_an_agent_is_not_one(self):
        self.assertIsNone(human.agent_ancestor({5: (1, "vim /Users/me/claude/notes.md --clean claude")}, 5))


class HumanOnlyTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.shell = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))  # the human's own pane
        # A cycle whose plan waits for the human's approval.
        self.econ = self.hire("econ", "warm-up")
        self.ok("done", "1", "ok", pane=self.econ)
        self.ok("cycle", "start", "q")
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows",
                "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.econ)
        self.ok("cycle", "review", *REVIEWED)
        fill(self.project, cycles.active(self.project), goal="g", decisions="d", team="econ")

    def run_unidentified(self, *argv):
        """Run a command with no pane id, as `env -u HERDR_PANE_ID` does."""
        os.environ.pop("HERDR_PANE_ID", None)
        os.environ["HERDR_WORKSPACE_ID"] = self.ws
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = team.main(["--file", self.team_file, *argv])
        return code, err.getvalue()

    HUMAN_ONLY = (("cycle", "approve"), ("factory", "accept", "--kind", "roles"),
                  ("factory", "reject", "--kind", "roles"), ("friction", "approve", "1"), ("factory", "init"))

    def test_an_agent_that_hides_its_pane_is_still_refused(self):
        with mock.patch.object(human, "process_table", lambda: CLAUDE), \
                mock.patch.object(human.os, "getppid", lambda: 10):
            for argv in self.HUMAN_ONLY:
                code, err = self.run_unidentified(*argv)
                self.assertEqual((code, "only the human" in err), (1, True), f"{argv}: {err}")
                code, _, err = self.run_team(*argv, pane=self.shell)
                self.assertEqual((code, "only the human" in err), (1, True), f"{argv} from a plain pane: {err}")

    def test_a_caller_with_no_pane_and_no_terminal_is_refused(self):
        with mock.patch.object(human, "at_terminal", lambda: False):
            for argv in self.HUMAN_ONLY:
                code, err = self.run_unidentified(*argv)
                self.assertEqual((code, "only the human" in err), (1, True), f"{argv}: {err}")

    def test_a_pane_herdr_does_not_know_is_refused(self):
        os.environ["HERDR_WORKSPACE_ID"] = self.ws
        self.assertFalse(human.is_human("w9:p9"))
        self.assertTrue(human.is_human(self.shell))
        self.assertFalse(human.is_human(self.orch))

    def test_the_approve_key_is_refused_under_an_agent(self):
        with mock.patch.dict(os.environ, {"HERDR_PLUGIN_ID": "horchestra"}), \
                mock.patch.object(human, "process_table", lambda: CLAUDE), \
                mock.patch.object(human.os, "getppid", lambda: 10):
            code, _, err = self.run_team("cycle", "approve", "--via-key")
        self.assertEqual((code, "only the human approves" in err), (1, True), err)

    def test_a_member_that_drops_its_role_tag_cannot_act_for_the_orchestrator(self):
        self.herdr.panes[self.econ]["tokens"] = {}
        code, _, err = self.run_team("cycle", "advance", pane=self.econ)
        self.assertEqual((code, "for the orchestrator or the human" in err), (1, True), err)
        with mock.patch.object(human, "process_table", lambda: CLAUDE), \
                mock.patch.object(human.os, "getppid", lambda: 10):
            code, err = self.run_unidentified("cycle", "advance")
        self.assertEqual((code, "for the orchestrator or the human" in err), (1, True), err)

    def notices(self):
        return [" ".join(c) for c in self.herdr.calls_of("notification", "show")]

    def test_the_human_sees_every_approval_as_a_notification(self):
        self.ok("cycle", "approve", pane=self.shell)
        self.assertTrue(any("plan approved via terminal" in n for n in self.notices()), self.notices())

    def test_and_every_friction_report_sent_on(self):
        self.ok("friction", "the map froze", "--evidence", "`horchestra-team status`: no answer", pane=self.econ)
        self.ok("friction", "approve", "1", pane=self.shell)
        self.assertTrue(any("friction reports sent on to Horchestra: #1" in n for n in self.notices()), self.notices())
