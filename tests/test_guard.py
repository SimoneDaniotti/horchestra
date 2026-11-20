import subprocess
import sys
import unittest

from tests import helpers  # noqa: F401
from tests.test_memory import MemoryCase
import guard


class GuardTest(unittest.TestCase):
    def test_blocks_publishing_and_destroying_commands(self):
        for command in ("git push", "git push --force origin main", "git -C x push", "cd a && git push",
                        "git reset --hard HEAD~1", "git clean -fd", "git clean -xdf", "git branch -D old",
                        "git checkout .", "git checkout -- .", "git restore .", "git worktree remove x",
                        "git stash drop", "FOO=1 git push", "env A=b git push"):
            self.assertIsNotNone(guard.reason(command), command)

    def test_lets_normal_work_through(self):
        for command in ('git commit -m "push the fix"', "git status", "git merge main", "git branch -d done",
                        "git checkout -b new", "git restore src/a.py", "git reset HEAD a.py",
                        "echo git push", "grep -r 'git push' docs", "git log --grep=reset"):
            self.assertIsNone(guard.reason(command), command)

    def test_hook_exits_2_with_the_reason(self):
        run = lambda c: subprocess.run([sys.executable, guard.__file__], input=c,  # noqa: E731
                                       capture_output=True, text=True)
        blocked = run('{"tool_input": {"command": "git push"}}')
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("BLOCKED by Horchestra: git push", blocked.stderr)
        self.assertEqual(run('{"tool_input": {"command": "git status"}}').returncode, 0)
        self.assertEqual(run("not json").returncode, 0)


class GitGuardLaunchTest(MemoryCase):
    def test_members_get_the_guard_and_a_space_can_turn_it_off(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        hook = self.settings_of(self.last_launch(fe))["hooks"]["PreToolUse"][0]
        self.assertEqual(hook["matcher"], "Bash")
        self.assertIn("guard.py", hook["hooks"][0]["command"])
        with open(self.team_file) as fh:
            text = fh.read()
        with open(self.team_file, "w") as fh:
            fh.write("git_guard = false\n" + text)
        be = self.hire("be", "backend")
        self.assertNotIn("hooks", self.settings_of(self.last_launch(be)) or {})
