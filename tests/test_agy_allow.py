import json
import unittest

from tests import helpers  # noqa: F401
from tests.test_journeys import arg_after
from tests.test_worktree import WorktreeCase
import roles
import team


class MatchingTest(unittest.TestCase):
    """How Antigravity 1.5.25 matched rules in a live test on 2026-12-08."""

    def test_a_rule_matches_whole_words_and_every_chained_part_needs_one(self):
        rules = ["bash tools/hello.sh", "git status"]
        for command, unallowed in [
                ("bash tools/hello.sh", []),
                ("bash tools/hello.sh one two", []),
                ("FOO=1 bash tools/hello.sh", []),
                ("git status --short && bash tools/hello.sh", []),
                ("unset FOO; bash tools/hello.sh", ["unset FOO"]),
                ("bash tools/other.sh", ["bash tools/other.sh"]),
                ("git statusx", ["git statusx"]),
                ("bash tools/hello.sh 'a; b' | wc -l", ["wc -l"]),
                ("echo 'unclosed", ["echo 'unclosed"])]:
            self.assertEqual(roles.agy_unallowed(command, rules), unallowed, command)
        self.assertEqual(roles.agy_unallowed("bash tools/hello.sh", ["bash tools/"]), ["bash tools/hello.sh"])

    def test_an_entry_that_ends_in_a_slash_is_named_as_one_that_matches_nothing(self):
        self.assertEqual(roles.agy_dead_rules(["uv run", "bash tools/", "bun "]), ["bash tools/"])


class AllowListTest(WorktreeCase):
    def allow_of(self, pane):
        with open(arg_after(self.last_launch(pane)["args"], "--settings")) as fh:
            return json.load(fh)["permissions"]["allow"]

    def test_an_antigravity_member_in_a_worktree_commits_and_merges_without_asking(self):
        self.init_team()
        allow = self.allow_of(self.hire("fe", "frontend", "--worktree", "--kind", "agy"))
        for rule in ("git add", "git commit", "git merge", "git rev-parse", "git status", "unset"):
            self.assertIn(f"command({rule})", allow)
        shared = self.allow_of(self.hire("be", "backend", "--kind", "agy"))
        self.assertNotIn("command(git commit)", shared, "it works in the checkout the human uses")

    def test_a_check_command_an_antigravity_member_would_ask_about_is_named(self):
        self.init_team()
        self.hire("verifier", "verify", "--worktree", "--kind", "agy", "--agy-allow", "bash tools/check.sh")
        self.hire("econ", "build")
        self.ok("cycle", "start", "q")
        add = ("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows",
               "--check", "tests", "--check-cmd")
        out = self.ok(*add, "env -u KEY bash tools/noskip.sh tests/a.py && git status")
        self.assertIn("note: verifier (Antigravity) may stop on a permission prompt for the check command of "
                      "subtask 1: `env -u KEY bash tools/noskip.sh tests/a.py` is not on its allow list", out)
        out = self.ok(*add, "unset KEY; N=1 bash tools/check.sh 2")
        self.assertNotIn("permission prompt", out)

    def test_an_entry_that_can_match_nothing_is_named_at_hire(self):
        self.init_team()
        _, out, err = self.run_team("hire", "ver", "--task", "verify", "--kind", "agy", "--agy-allow", "bash tools/")
        self.assertIn("`bash tools/` matches no command", out + err)

    def test_respawn_gives_an_antigravity_member_its_new_rules_in_the_same_conversation(self):
        self.init_team()
        fe = self.hire("fe", "frontend", "--kind", "agy")
        session = self.member("fe")["session"]
        data = self.team_data()
        data["member"][0]["agy_allow"] = ["uv run"]
        team.save(self.team_file, data)
        out = self.ok("respawn", "fe")
        self.assertIn("its profile stays the one its conversation started with", out)
        launch = self.last_launch(fe)
        self.assertEqual(launch["args"][:2], ["--conversation", session])
        self.assertIn("command(uv run)", self.allow_of(fe))
        p = self.herdr.pane(fe)
        self.assertEqual((p["agent"], p["agent_session"]["value"]), ("agy", session), "same conversation")
        self.assertEqual(self.member("fe")["session"], session)
