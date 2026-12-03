"""Starting a team with `up`, and restarting its agents with `respawn`."""

import os
import subprocess
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase
import team


class UpTest(JourneyCase):
    def shell(self):
        return self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))

    def up(self, pane, *argv, detached=True):
        """`up` as the background process does it, or as typed in `pane`."""
        with mock.patch.dict(os.environ):
            if not detached:
                os.environ.pop("HORCHESTRA_DETACHED")  # the tests set it, so nothing forks by accident
            return self.ok("up", *argv, pane=pane)

    def test_up_starts_the_orchestrator_in_the_shell_it_was_typed_in(self):
        pane = self.shell()
        out = self.up(pane)
        self.assertIn("team ready", out)
        self.assertEqual(self.pane_of("orchestrator")["pane_id"], pane)
        self.assertEqual(self.herdr.pane(pane)["agent"], "claude")
        self.assertEqual(self.team_data()["orchestrator"]["kind"], "claude")
        self.assertEqual(len(self.herdr.map_panes(self.ws)), 1)
        self.assertIn(self.team_file, self.registry())

    def test_up_again_changes_nothing(self):
        pane = self.shell()
        self.up(pane)
        self.assertEqual(len(self.herdr.launches), 1)
        self.up(pane)
        self.assertEqual(len(self.herdr.launches), 1)

    def test_up_typed_in_a_shell_finishes_in_the_background(self):
        pane = self.shell()
        with mock.patch.object(subprocess, "Popen") as popen:
            out = self.up(pane, "--no-map", detached=False)
        self.assertIn("starting the orchestrator in this pane", out)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-2:], ["up", "--no-map"])
        self.assertEqual(popen.call_args.kwargs["env"]["HORCHESTRA_DETACHED"], "1")
        self.assertIsNone(self.herdr.pane(pane)["agent"])

    def test_up_with_another_kind_is_refused_while_the_orchestrator_runs(self):
        pane = self.shell()
        self.up(pane)
        code, _, err = self.run_team("up", "--kind", "agy", pane=pane)
        self.assertEqual(code, 1)
        self.assertIn("already running", err)


class RespawnTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.hire("fe", "frontend")
        self.hire("be", "backend")
        self.ok("hire", "verifier", "--kind", "agy", "--task", "check")

    def test_all_restarts_every_claude_member_with_its_conversation(self):
        before = {r: self.member(r)["session"] for r in ("fe", "be")}
        self.herdr.launches.clear()
        out = self.ok("respawn", "--all")
        self.assertEqual(len(self.herdr.launches), 2)
        for launch, role in zip(self.herdr.launches, ("fe", "be")):
            args = launch["args"]
            self.assertEqual(args[args.index("--resume") + 1], before[role])
        self.assertNotIn("respawned verifier", out)
        self.assertNotIn("respawned orchestrator", out)

    def test_an_orchestrator_restarting_itself_finishes_in_the_background(self):
        with mock.patch.dict(os.environ), mock.patch.object(subprocess, "Popen") as popen:
            os.environ.pop("HORCHESTRA_DETACHED")
            out = self.ok("respawn", "orchestrator")
        self.assertIn("respawning in the background", out)
        self.assertEqual(popen.call_args.args[0][-2:], ["respawn", "orchestrator"])

    def test_a_folder_question_shown_after_the_start_is_answered(self):
        # Herdr reported the agent ready before Claude asked about the kit folder.
        fe = self.pane_of("fe")["pane_id"]
        self.herdr.screen_on_start = ADD_DIR_SCREEN.format(folder=os.path.join(self.state, "kit", "member"))
        self.herdr.sent_keys.clear()
        self.ok("respawn", "fe")
        fe = self.pane_of("fe")["pane_id"]
        self.assertEqual([k for p, k in self.herdr.sent_keys if p == fe][-2:], [["down"], ["enter"]])
        self.assertEqual(self.herdr.panes[fe]["screen"], "")

    def test_a_working_member_is_not_restarted_without_force(self):
        self.herdr.set_status(self.pane_of("fe")["pane_id"], "working")
        code, _, err = self.run_team("respawn", "fe")
        self.assertEqual(code, 1)
        self.assertIn("is working", err)
        self.ok("respawn", "fe", "--force")


class RestrictionTest(JourneyCase):
    """A member's limits hold from team.toml to its launch."""

    def args_for(self, **member):
        self.init_team()
        space = team.Space(self.ws, self.team_file, self.team_data())
        member = {"role": "fe", "kind": "claude", "task": "x", **member}
        return team.member_args(space, member, team.load_profile(space, member))

    def settings(self, args):
        with open(args[args.index("--settings") + 1]) as fh:
            return fh.read()

    def test_write_limits_reach_the_agents_hook(self):
        self.assertIn("writes_guard.py", self.settings(self.args_for(writes=["src/*"])))

    def test_an_mcp_that_cannot_be_read_stops_the_start(self):
        with self.assertRaises(team.TeamError):
            self.args_for(mcps=["missing"])


ADD_DIR_SCREEN = """ Adding a new directory:

 {folder}

 This session hasn't worked here before. Is this a directory you created or one you trust?
 Claude Code'll be able to read, edit, and execute files here.

 Security guide

 ❯ No, exit
   Yes, add it

 Enter to confirm · Esc to cancel"""


AGY_WORKSPACE_SCREEN = """Accessing workspace:

{folder}

Do you trust the contents of this project?

Antigravity CLI requires permission to read, edit, and execute files here.

> Yes, I trust this folder
  No, exit

  ↑/↓ Navigate · enter Confirm"""


class FolderQuestionTest(JourneyCase):
    """Claude asks once per session about the kit folder a hire adds with
    --add-dir; Antigravity asks about the member worktree it starts in."""

    def asked(self, folder, screen=ADD_DIR_SCREEN):
        pane = self.herdr.root_pane(self.herdr.add_tab(self.ws, "x"))
        self.herdr.add_agent(pane, session="sess-x", name="x")
        self.herdr.set_screen(pane, screen.format(folder=folder))
        team.wait_until_ready("x", pane, log=lambda _m: None)
        asks = [n for n in self.herdr.notifications if n["title"] == "Horchestra: your answer is needed"]
        return [keys for p, keys in self.herdr.sent_keys if p == pane], asks, self.herdr.panes[pane]["screen"]

    def test_the_question_about_the_kit_is_answered_yes(self):
        keys, asks, screen = self.asked(os.path.join(self.state, "kit", "member"))
        self.assertEqual(keys, [["down"], ["enter"]], "one key at a time: Claude ignores Enter sent with the arrow")
        self.assertEqual(screen, "", "the question is gone")
        self.assertEqual(asks, [], "the human is not asked")

    def test_a_kit_path_that_wraps_on_screen_is_still_the_kit(self):
        keys, _, _ = self.asked(os.path.join(self.state, "ki") + "\n t/member")
        self.assertEqual(keys, [["down"], ["enter"]])

    def test_any_other_folder_is_left_to_the_human(self):
        for folder in (self.project, os.path.join(self.state, "kitchen"),
                       os.path.join(self.state, "kit", "..", "settings")):
            with self.subTest(folder=folder):
                self.herdr.notifications.clear()
                keys, asks, _ = self.asked(folder)
                self.assertEqual(keys, [])
                self.assertEqual(len(asks), 1)

    def worktree(self, project, where=(".worktrees", "verifier")):
        path = os.path.join(project, *where)
        os.makedirs(path)
        with open(os.path.join(path, ".git"), "w") as fh:
            fh.write("gitdir: elsewhere\n")
        return path

    def test_antigravity_s_question_about_a_team_worktree_is_answered_yes(self):
        self.init_team()
        keys, asks, screen = self.asked(self.worktree(self.project), AGY_WORKSPACE_SCREEN)
        self.assertEqual(keys, [["enter"]], "the cursor is on Yes already")
        self.assertEqual(screen, "")
        self.assertEqual(asks, [])

    def test_a_worktree_outside_a_started_team_is_left_to_the_human(self):
        self.init_team()
        other = self.mkdir("other")
        for folder in (self.worktree(other), self.worktree(self.project, ("vendor", "lib")),
                       os.path.join(self.project, ".worktrees"),
                       os.path.join(self.project, ".worktrees", "not-a-worktree")):
            with self.subTest(folder=folder):
                os.makedirs(folder, exist_ok=True)
                self.herdr.notifications.clear()
                keys, asks, _ = self.asked(folder, AGY_WORKSPACE_SCREEN)
                self.assertEqual(keys, [])
                self.assertEqual(len(asks), 1)
