"""team.toml keeps what a command did not change, and what another command saved meanwhile."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase
import team
import teamfile

TOML = '''default_kind = "claude"
deny_skills = ["legacy-*", "openspec-*"]
agy_allow = ["git status"]

[orchestrator]
kind = "claude"

[[member]]
role = "fe"
task = "frontend"
'''


class SaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "team.toml")
        with open(self.path, "w") as fh:
            fh.write(TOML)

    def roles(self):
        return [m["role"] for m in team.load(self.path)["member"]]

    def test_team_wide_lists_survive_a_save(self):
        team.save(self.path, team.load(self.path))
        saved = team.load(self.path)
        self.assertEqual(saved["deny_skills"], ["legacy-*", "openspec-*"])
        self.assertEqual(saved["agy_allow"], ["git status"])

    def test_two_commands_that_each_add_a_member_keep_both(self):
        first, second = team.load(self.path), team.load(self.path)
        first["member"].append({"role": "be", "task": "backend"})
        team.save(self.path, first)
        second["member"].append({"role": "docs", "task": "docs"})
        team.save(self.path, second)
        self.assertEqual(self.roles(), ["fe", "be", "docs"])
        first["member"][0]["session"] = "s-fe"  # the first command goes on with its older copy
        team.save(self.path, first)
        self.assertEqual(self.roles(), ["fe", "be", "docs"])
        self.assertEqual(team.load(self.path)["member"][0]["session"], "s-fe")

    def test_changes_to_different_fields_of_one_member_are_both_kept(self):
        first, second = team.load(self.path), team.load(self.path)
        entry = second["member"][0]
        first["member"][0]["session"] = "s-fe"
        team.save(self.path, first)
        entry["agent_name"] = "proj-fe"
        team.save(self.path, second)
        saved = team.load(self.path)["member"][0]
        self.assertEqual((saved["session"], saved["agent_name"]), ("s-fe", "proj-fe"))
        self.assertIs(second["member"][0], entry, "callers hold on to the entry")
        self.assertEqual(entry["session"], "s-fe")

    def test_a_member_fired_meanwhile_does_not_come_back(self):
        slow, quick = team.load(self.path), team.load(self.path)
        quick["member"].clear()
        team.save(self.path, quick)
        slow["member"][0]["session"] = "s-fe"
        slow["integration_branch"] = "main"
        team.save(self.path, slow)
        self.assertEqual(self.roles(), [])
        self.assertEqual(team.load(self.path)["integration_branch"], "main")

    def test_one_string_of_args_stays_one_argument(self):
        with open(self.path, "a") as fh:
            fh.write('args = "--verbose"\n')
        loaded = team.load(self.path)
        team.save(self.path, loaded)
        self.assertEqual(loaded["member"][0]["args"], ["--verbose"])

    def test_undoing_a_field_keeps_what_another_command_set_it_to(self):
        failing = team.load(self.path)
        failing["integration_branch"] = "main"
        team.save(self.path, failing)
        other = team.load(self.path)
        other["integration_branch"] = "release"
        team.save(self.path, other)
        failing.pop("integration_branch")
        team.save(self.path, failing)
        self.assertEqual(team.load(self.path)["integration_branch"], "release")

    def test_a_team_file_created_meanwhile_is_kept(self):
        team.create_team(self.path)
        self.assertEqual(self.roles(), ["fe"])

    def test_a_removed_field_stays_removed(self):
        loaded = team.load(self.path)
        loaded["member"][0].pop("task")
        team.save(self.path, loaded)
        self.assertNotIn("task", team.load(self.path)["member"][0])

    def test_a_save_waits_for_the_one_before_it(self):
        with teamfile.team_lock(self.path):
            script = f"import sys; sys.path.insert(0, {os.path.dirname(team.__file__)!r}); import team; " \
                     f"t = team.load({self.path!r}); t['integration_branch'] = 'main'; team.save({self.path!r}, t)"
            other = subprocess.Popen([sys.executable, "-c", script])
            with self.assertRaises(subprocess.TimeoutExpired):
                other.wait(timeout=1)
        self.assertEqual(other.wait(timeout=10), 0)
        self.assertEqual(team.load(self.path)["integration_branch"], "main")

    def test_the_same_role_added_twice_is_refused(self):
        first, second = team.load(self.path), team.load(self.path)
        for loaded in (first, second):
            loaded["member"].append({"role": "be", "task": "backend"})
        team.save(self.path, first)
        with self.assertRaises(team.TeamError):
            team.save(self.path, second)


class HireSaveTest(JourneyCase):
    def test_a_hire_during_a_hire_keeps_both(self):
        self.init_team()
        start, nested = team.start_agent, []

        def start_and_hire(name, kind, pane_id, args):
            if not nested:
                nested.append(True)
                other = team.load(self.team_file)  # another command hires while this agent starts
                other["member"].append({"role": "be", "kind": "claude", "task": "backend"})
                team.save(self.team_file, other)
            return start(name, kind, pane_id, args)

        with mock.patch.object(team, "start_agent", start_and_hire):
            self.hire("fe", "frontend")
        self.assertEqual(sorted(m["role"] for m in self.team_data()["member"]), ["be", "fe"])

    def test_a_failed_hire_removes_only_itself(self):
        self.init_team()

        def fail(*_args):
            other = team.load(self.team_file)
            other["member"].append({"role": "be", "kind": "claude", "task": "backend"})
            team.save(self.team_file, other)
            raise team.TeamError("no agent")

        with mock.patch.object(team, "start_agent", fail), \
                mock.patch.object(team, "hire_left_behind", return_value=None):
            code, _, _ = self.run_team("hire", "fe", "--task", "frontend")
        self.assertEqual(code, 1)
        self.assertEqual([m["role"] for m in self.team_data()["member"]], ["be"])

    def test_respawn_finds_a_role_in_any_case(self):
        self.init_team()
        self.hire("FE", "frontend")
        self.ok("respawn", "fe")
