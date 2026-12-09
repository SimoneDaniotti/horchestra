import contextlib
import io

from tests import helpers  # noqa: F401
from tests.test_memory import MemoryCase


class HireCardTest(MemoryCase):
    def setUp(self):
        super().setUp()
        self.init_team()

    def test_a_hire_shows_what_the_orchestrator_chose_for_the_member(self):
        self.make_user_skill("tdd")
        out = self.ok("hire", "fe", "--task", "Build the page. Then the tests.", "--goal", "Builds the viewer",
                      "--model", "sonnet", "--effort", "high", "--uses-skill", "tdd", "--deny-skill", "prototype")
        self.assertIn("Hire card: fe\n"
                      "  goal    Builds the viewer\n"
                      "  agent   Claude Code\n"
                      "  model   sonnet\n"
                      "  effort  high\n"
                      "  skills  must use tdd; blocked: prototype\n"
                      "  MCPs    none\n", out)
        self.assertEqual(self.last_launch(self.pane_of("fe")["pane_id"])["args"][-4:],
                         ["--model", "sonnet", "--effort", "high"])
        self.assertEqual(self.member("fe")["goal"], "Builds the viewer")

    def test_a_choice_left_open_is_shown_as_the_default(self):
        out = self.ok("hire", "be", "--task", "Build the API. Then document it.")
        self.assertIn("  goal    Build the API.\n", out, "with no goal, the first sentence of the brief")
        self.assertIn("  model   not chosen: the default of the human's Claude Code\n", out)
        self.assertIn("  effort  not chosen: the default of the human's Claude Code\n", out)
        self.assertIn("  skills  the project's own\n", out)

    def test_the_card_of_a_member_can_be_shown_again(self):
        self.ok("hire", "fe", "--task", "t", "--goal", "Builds the viewer", "--model", "sonnet")
        self.ok("hire", "ver", "--task", "t", "--kind", "agy", "--effort", "medium")
        one = self.ok("card", "fe")
        self.assertIn("Hire card: fe\n  goal    Builds the viewer\n", one)
        self.assertNotIn("ver", one)
        both = self.ok("card")
        self.assertIn("Hire card: ver\n", both)
        self.assertIn("  agent   Antigravity\n  model   not chosen: Antigravity's default\n  effort  medium\n", both)

    def test_an_effort_no_agent_knows_is_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_team("hire", "fe", "--task", "t", "--effort", "huge")
        code, _, err = self.run_team("hire", "fe", "--task", "t", "--model", "sonnet", "--arg=--model", "--arg", "opus")
        self.assertEqual(code, 1)
        self.assertIn("--model is given twice", err)
        code, _, err = self.run_team("hire", "cx", "--task", "t", "--kind", "codex", "--effort", "high")
        self.assertEqual(code, 1)
        self.assertIn("--effort works for Claude and Antigravity members only", err)
