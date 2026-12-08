import json
import os
import subprocess

from tests import helpers  # noqa: F401
from tests.test_journeys import arg_after
from tests.test_memory import MemoryCase
import team
import worktree


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout


class WorktreeCase(MemoryCase):
    def setUp(self):
        super().setUp()
        for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            os.environ[key] = "t@t" if "EMAIL" in key else "t"
            self.addCleanup(os.environ.pop, key, None)
        git(self.project, "init", "-q", "-b", "main")
        with open(os.path.join(self.project, "app.py"), "w") as fh:
            fh.write("one\n")
        git(self.project, "add", "app.py")
        git(self.project, "commit", "-qm", "start")

    def member_commit(self, role, name, text):
        path = worktree.path_for(self.project, role)
        with open(os.path.join(path, name), "w") as fh:
            fh.write(text)
        git(path, "add", name)
        git(path, "commit", "-qm", f"work on {name}")


class WorktreeTest(WorktreeCase):
    def test_hire_gives_the_member_its_own_branch_and_checkout(self):
        self.init_team()
        fe = self.hire("fe", "frontend", "--worktree")
        path = worktree.path_for(self.project, "fe")
        self.assertTrue(os.path.isfile(os.path.join(path, "app.py")))
        self.assertEqual(worktree.current_branch(path), "horchestra/fe")
        data = self.team_data()
        self.assertEqual(data["integration_branch"], "main")
        member = data["member"][0]
        self.assertEqual((member["worktree"], member["cwd"]), (True, os.path.join(".worktrees", "fe")))
        agent = arg_after(self.last_launch(fe)["args"], "--agent")
        with open(os.path.join(path, ".claude", "agents", agent + ".md")) as fh:
            self.assertIn("on branch `horchestra/fe`", fh.read())
        with open(os.path.join(self.project, ".git", "info", "exclude")) as fh:
            self.assertIn("/.worktrees/", fh.read())
        self.assertEqual(git(self.project, "status", "--porcelain", "--untracked-files=no").strip(), "")
        self.assertEqual(git(path, "status", "--porcelain").strip(), "")

    def test_an_antigravity_member_in_a_worktree_can_reach_the_main_checkout_from_its_sandbox(self):
        self.init_team()
        fe = self.hire("fe", "frontend", "--worktree", "--kind", "agy")
        with open(arg_after(self.last_launch(fe)["args"], "--settings")) as fh:
            allow = json.load(fh)["permissions"]["allow"]
        root = os.path.realpath(self.project)
        self.assertIn(f"write_file({os.path.join(root, '.git')})", allow, "git keeps the worktree's records there")
        self.assertIn(f"read_file({root})", allow, "tools look for the project's files above the worktree")
        with open(os.path.join(worktree.path_for(self.project, "fe"), ".agents", "agents", "horchestra-fe",
                               "agent.md")) as fh:
            body = fh.read()
        self.assertIn("outside the sandbox", body)
        self.assertIn("127.0.0.1", body, "a test that needs a local server fails inside the sandbox")

    def test_an_antigravity_member_without_a_worktree_gets_no_extra_paths(self):
        self.init_team()
        be = self.hire("be", "backend", "--kind", "agy")
        with open(arg_after(self.last_launch(be)["args"], "--settings")) as fh:
            self.assertEqual(json.load(fh)["permissions"]["allow"], ["command(horchestra-team)", "command(unset)"])

    def test_merge_brings_the_members_commits_into_the_integration_branch(self):
        self.init_team()
        self.hire("fe", "frontend", "--worktree")
        self.member_commit("fe", "ui.py", "ui\n")
        self.assertIn("1 commit not merged", self.ok("integration"))
        out = self.ok("merge", "fe")
        self.assertIn("merged 1 commit from horchestra/fe into main", out)
        self.assertTrue(os.path.isfile(os.path.join(self.project, "ui.py")))
        self.assertIn("🔀 merge: fe work from horchestra/fe", git(self.project, "log", "-1", "--format=%s"))
        self.assertIn("nothing that is not already on main", self.ok("merge", "fe"))

    def test_merge_is_not_stopped_by_what_horchestra_itself_wrote(self):
        self.init_team()
        self.hire("fe", "frontend", "--worktree")
        git(self.project, "add", ".orchestra", "team.toml")
        git(self.project, "commit", "-qm", "team state")
        self.member_commit("fe", "ui.py", "ui\n")
        self.ok("assign", "fe", "more")  # rewrites .orchestra/tasks.json, now tracked
        self.assertIn(".orchestra/tasks.json", git(self.project, "status", "--porcelain", "--untracked-files=no"))
        self.assertIn("merged 1 commit", self.ok("merge", "fe"))

        self.member_commit("fe", "more.py", "x\n")
        with open(os.path.join(self.project, "app.py"), "w") as fh:
            fh.write("my own edit\n")
        self.assertIn("uncommitted changes; commit or stash them first (1 file)", self.run_team("merge", "fe")[2])

    def test_merge_refuses_conflicts_dirty_work_and_the_wrong_branch(self):
        self.init_team()
        self.hire("fe", "frontend", "--worktree")
        self.member_commit("fe", "app.py", "member\n")
        with open(os.path.join(self.project, "app.py"), "w") as fh:
            fh.write("main\n")
        git(self.project, "commit", "-qam", "main edit")
        code, _, err = self.run_team("merge", "fe")
        self.assertEqual(code, 1)
        self.assertIn("conflicts (app.py); ask fe to run `git merge main`", err)
        self.assertEqual(git(self.project, "status", "--porcelain", "--untracked-files=no").strip(), "")

        with open(os.path.join(worktree.path_for(self.project, "fe"), "draft.py"), "w") as fh:
            fh.write("x\n")
        self.assertIn("uncommitted changes in", self.run_team("merge", "fe")[2])

        git(self.project, "switch", "-q", "-c", "other")
        self.assertIn("`git switch main` there first", self.run_team("merge", "fe")[2])

    def test_fire_removes_a_merged_worktree_but_keeps_unmerged_work(self):
        self.init_team()
        self.hire("fe", "frontend", "--worktree")
        self.member_commit("fe", "ui.py", "ui\n")
        self.ok("merge", "fe")
        out = self.ok("fire", "fe")
        self.assertIn("removed .worktrees/fe; deleted branch horchestra/fe", out)
        self.assertFalse(os.path.exists(worktree.path_for(self.project, "fe")))

        self.hire("be", "backend", "--worktree")
        self.member_commit("be", "api.py", "api\n")
        out = self.ok("fire", "be")
        self.assertIn("kept branch horchestra/be: it has commits not merged into main", out)
        self.assertTrue(worktree.branch_exists(self.project, "horchestra/be"))

    def test_commands_run_inside_a_worktree_use_the_projects_team_file(self):
        self.init_team()
        git(self.project, "add", "team.toml")
        git(self.project, "commit", "-qm", "track the team")
        self.hire("fe", "frontend", "--worktree")
        path = worktree.path_for(self.project, "fe")
        self.assertTrue(os.path.isfile(os.path.join(path, "team.toml")))
        self.assertEqual(team.find_team_file(path), self.team_file)

    def test_a_folder_without_git_fails_before_team_toml_changes(self):
        subprocess.run(["rm", "-rf", os.path.join(self.project, ".git")], check=True)
        self.init_team()
        before = self.team_data()
        code, _, err = self.run_team("hire", "fe", "--task", "x", "--worktree")
        self.assertEqual(code, 1)
        self.assertIn("project is not on a branch", err)
        self.assertEqual(self.team_data(), before)

    def test_integration_creates_and_saves_a_branch(self):
        self.init_team()
        out = self.ok("integration", "feature/thumbs")
        self.assertIn("created branch feature/thumbs from main", out)
        self.assertIn("`git switch feature/thumbs` before merging", out)
        self.assertEqual(self.team_data()["integration_branch"], "feature/thumbs")
