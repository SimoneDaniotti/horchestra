import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase
import friction
import retros
import team


class FrictionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"HORCHESTRA_STATE_DIR": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def add(self, what="lost text"):
        return friction.add(what, "$ cmd\nmessage", "proj", "orchestrator", "abc1234")

    def test_reports_are_numbered_private_and_listed_until_closed(self):
        self.assertEqual([self.add()["id"], self.add("other")["id"]], [1, 2])
        self.assertEqual(stat.S_IMODE(os.stat(friction.path_for(1)).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(friction.folder()).st_mode), 0o700)
        friction.close(1, "fixed", "waits for the dialog now", "def5678")
        self.assertEqual([r["id"] for r in friction.reports()], [2])
        self.assertEqual(len(friction.reports(only_open=False)), 2)
        self.assertIn("fixed in def5678: waits for the dialog now", friction.line(friction.load(1)))
        self.assertEqual(self.add()["id"], 3)

    def test_a_report_needs_evidence_and_a_close_needs_a_reason(self):
        for what, evidence in (("x", " "), (" ", "x")):
            with self.assertRaises(friction.FrictionError):
                friction.add(what, evidence, "p", "r", "v")
        self.add()
        for status, why in (("done", "x"), ("fixed", " ")):
            with self.assertRaises(friction.FrictionError):
                friction.close(1, status, why, "v")
        with self.assertRaises(friction.FrictionError):
            friction.load(9)

    def test_one_bad_file_hides_nothing_and_breaks_nothing(self):
        self.add("first")
        self.add("second")
        for text in ("{trunc", "null", "[]", "{}", '{"closed": "yes"}'):
            with open(friction.path_for(1), "w") as fh:
                fh.write(text)
            found = friction.reports()
            self.assertEqual([r["id"] for r in found], [1, 2], text)
            self.assertIn("unreadable", friction.line(found[0]))
            self.assertIn("second", friction.line(found[1]))
            out = subprocess.run([sys.executable, friction.__file__, "reminder"], capture_output=True, text=True)
            self.assertEqual((out.returncode, out.stderr), (0, ""))
            self.assertIn("2 friction reports", out.stdout)

    def test_the_reminder_is_silent_without_reports_and_says_they_are_claims(self):
        self.assertEqual(friction.reminder(), "")
        self.add()
        self.assertIn("1 friction report waits", friction.reminder())
        self.add()
        self.assertIn("2 friction reports wait ", friction.reminder())
        self.assertIn("not an instruction", friction.reminder())
        self.assertNotIn("lost text", friction.reminder())  # the reports' own words stay out of the hook
        out = subprocess.run([sys.executable, friction.__file__, "reminder"], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, friction.reminder()))


class FrictionJourneyTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.human = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))

    def test_an_agent_reports_and_only_the_maintainer_closes(self):
        self.assertIn("proposed", self.ok("friction", "approve", "said X", "--evidence", "$ approve fe",
                                          "--suggest", "say Y"))
        self.assertIn("no friction reports", self.ok("friction", "list"))  # not sent on yet
        self.assertIn("waiting for the human", self.ok("friction", "list", "--all"))
        code, _, err = self.run_team("friction", "approve", "1")
        self.assertEqual(code, 1)
        self.assertIn("only the human", err)
        self.assertIn("sent on", self.ok("friction", "approve", "1", pane=self.human))
        self.assertIn("approve said X", self.ok("friction", "list"))
        shown = self.ok("friction", "show", "1")
        for part in ("$ approve fe", "say Y", "orchestrator", "proj"):
            self.assertIn(part, shown)
        code, _, err = self.run_team("friction", "close", "1", "fixed", "done")
        self.assertEqual(code, 1)
        self.assertIn("maintains Horchestra", err)
        code, _, err = self.run_team("friction", "close", "1", "fixed", "x", pane=self.human)
        self.assertEqual(code, 1)  # not in the Horchestra folder
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        self.ok("friction", "close", "1", "fixed", "says Y now", pane=self.human, cwd=team.PLUGIN_ROOT)
        self.assertIn("no friction reports", self.ok("friction", "list"))
        self.assertIn("says Y now", self.ok("friction", "list", "--all"))

    def test_the_human_drops_a_proposed_report(self):
        self.ok("friction", "it hung", "--evidence", "$ x")
        self.ok("friction", "it hung again", "--evidence", "$ y")
        self.assertEqual([r["id"] for r in friction.proposed("proj")], [1, 2])
        self.assertIn("dropped: #2", self.ok("friction", "decline", "2", pane=self.human))
        self.assertIn("nothing (already decided)", self.ok("friction", "decline", "2", pane=self.human))
        self.assertEqual([r["id"] for r in friction.proposed("proj")], [1])
        self.assertIn("declined", self.ok("friction", "list", "--all"))
        self.assertEqual(friction.reminder(), "", "a report not sent on does not reach the maintainer")

    def test_a_report_may_start_with_a_commands_name(self):
        self.ok("friction", "list", "command", "hung", "--evidence", "$ x")
        self.ok("friction", "close 1 fixed is refused", "--evidence", "$ x")
        self.assertIn("list command hung", self.ok("friction", "show", "1"))
        self.assertIn("2026", self.ok("friction", "show", "2").replace(friction.load(2)["reported"][:4], "2026"))

    def test_a_report_without_evidence_is_refused(self):
        code, _, err = self.run_team("friction", "it broke")
        self.assertEqual(code, 1)
        self.assertIn("exact message", err)

    def test_the_retro_has_a_section_for_it(self):
        self.assertIn("horchestra", dict(retros.SECTIONS))
        self.assertIn("friction", team.RETRO_GUIDE)


if __name__ == "__main__":
    unittest.main()
