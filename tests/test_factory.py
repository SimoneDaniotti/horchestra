import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_cycles import REVIEWED, fill
from tests.test_journeys import JourneyCase
import cycles
import retros
import factory
import tasks
import team
import writes_guard

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def seed_role(path, name="econ", **card):
    write(os.path.join(path, "roles", name, "ROLE.md"), f"You are the {name}. Codeword HERON.")
    data = {"purpose": "verdict rows", "kind": "claude", "model": "opus",
            "call_when": "results tables", "skills": ["deck-check"], **card}
    factory.write_role_toml(path, name, data)


class FactoryModuleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.path = os.path.join(self.tmp, "factory")
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        factory.init(self.path, fetch=False)

    def test_init_lays_out_the_repo(self):
        for folder in factory.FOLDERS:
            self.assertTrue(os.path.isdir(os.path.join(self.path, folder)))
        self.assertTrue(os.path.isdir(os.path.join(self.path, ".git")))
        with self.assertRaises(factory.FactoryError):
            factory.init(self.path, fetch=False)

    def test_caches_left_by_skill_scripts_are_not_proposals(self):
        factory.commit(self.path, "init")
        write(os.path.join(self.path, "skills", "glitch-walk", "src", "__pycache__", "build.cpython-311.pyc"), "x")
        self.assertEqual(factory.dirty(self.path), "")

    def test_install_copies_the_role_its_skills_and_a_version_marker(self):
        seed_role(self.path)
        write(os.path.join(self.path, "skills", "deck-check", "SKILL.md"), "---\nname: deck-check\n---\n")
        factory.commit(self.path, "seed")
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "analyst")
        write(os.path.join(dest, "ROLE.local.md"), "Data is on /Volumes/ACASIS.")
        card, ver, notes = factory.install_role(self.path, "econ", dest)
        self.assertEqual((card["model"], notes), ("opus", []))
        self.assertTrue(os.path.isfile(os.path.join(dest, ".claude", "skills", "deck-check", "SKILL.md")))
        self.assertEqual(factory.read_marker(dest)["role"], f"econ@{ver}")
        self.assertTrue(os.path.isfile(os.path.join(dest, "ROLE.local.md")))  # project facts kept

    def test_install_refuses_a_project_role_of_its_own(self):
        seed_role(self.path)
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        write(os.path.join(dest, "ROLE.md"), "mine")
        with self.assertRaises(factory.FactoryError):
            factory.install_role(self.path, "econ", dest)

    def test_an_upgrade_replaces_only_what_the_factory_brought(self):
        skill = lambda base, name, text="v1": write(os.path.join(base, name, "SKILL.md"), text)  # noqa: E731
        shared = os.path.join(self.path, "skills")
        for name in ("deck-check", "stats", "ours"):
            skill(shared, name)
        seed_role(self.path, skills=["deck-check", "stats"])
        write(os.path.join(self.path, "roles", "econ", "CLAUDE.md"), "general")
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        own = os.path.join(dest, ".claude", "skills")
        factory.commit(self.path, "accepted")
        factory.install_role(self.path, "econ", dest)
        skill(own, "project-only")
        skill(own, "ours", "the project's version")
        skill(shared, "deck-check", "v2")
        seed_role(self.path, skills=["deck-check", "ours"])
        os.remove(os.path.join(self.path, "roles", "econ", "CLAUDE.md"))
        factory.commit(self.path, "accepted")
        _, _, notes = factory.install_role(self.path, "econ", dest)
        self.assertEqual(factory.skill_names(dest), ["deck-check", "ours", "project-only"])  # stats left the card
        with open(os.path.join(own, "deck-check", "SKILL.md")) as fh:
            self.assertEqual(fh.read(), "v2")
        with open(os.path.join(own, "ours", "SKILL.md")) as fh:
            self.assertEqual(fh.read(), "the project's version")
        self.assertIn("kept the project's own ours", notes)
        self.assertFalse(os.path.exists(os.path.join(dest, "CLAUDE.md")))
        factory.commit(self.path, "accepted")
        factory.install_role(self.path, "econ", dest)  # and again: the project's skills still stay
        self.assertEqual(factory.skill_names(dest), ["deck-check", "ours", "project-only"])

    def test_what_the_project_edited_stays(self):
        write(os.path.join(self.path, "skills", "stats", "SKILL.md"), "v1")
        seed_role(self.path, skills=["stats"])
        write(os.path.join(self.path, "roles", "econ", "CLAUDE.md"), "v1")
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        factory.commit(self.path, "accepted")
        factory.install_role(self.path, "econ", dest)
        edited = [os.path.join(dest, "CLAUDE.md"), os.path.join(dest, ".claude", "skills", "stats", "SKILL.md")]
        for file in edited:
            write(file, "edited here")
        write(os.path.join(self.path, "skills", "stats", "SKILL.md"), "v2")
        os.remove(os.path.join(self.path, "roles", "econ", "CLAUDE.md"))
        for _ in range(2):
            factory.commit(self.path, "accepted")
            _, _, notes = factory.install_role(self.path, "econ", dest)
            for file in edited:
                with open(file) as fh:
                    self.assertEqual(fh.read(), "edited here")
        write(os.path.join(dest, "ROLE.md"), "my own prompt")
        with self.assertRaisesRegex(factory.FactoryError, "ROLE.local.md"):
            factory.commit(self.path, "accepted")
            factory.install_role(self.path, "econ", dest)

    def test_undo_survives_read_only_files_and_refuses_links(self):
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        write(os.path.join(dest, "locked", "keep.md"), "keep")
        write(os.path.join(dest, "ROLE.local.md"), "facts")
        os.chmod(os.path.join(dest, "locked"), 0o500)
        self.addCleanup(lambda: os.chmod(os.path.join(dest, "locked"), 0o700))
        with self.assertRaises(ValueError), factory.undo_on_error(dest):
            write(os.path.join(dest, "ROLE.md"), "half done")
            raise ValueError
        self.assertEqual(sorted(os.listdir(dest)), ["ROLE.local.md", "locked"])
        self.assertTrue(os.path.isfile(os.path.join(dest, "locked", "keep.md")))
        self.assertEqual(os.listdir(os.path.dirname(os.path.dirname(dest))), ["roles"])
        link = os.path.join(os.path.dirname(dest), "linked")
        os.symlink(dest, link)
        with self.assertRaises(factory.FactoryError), factory.undo_on_error(link):
            pass

    def test_links_the_project_added_count_as_its_edits(self):
        write(os.path.join(self.path, "skills", "stats", "SKILL.md"), "v1")
        seed_role(self.path, skills=["stats"])
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        factory.commit(self.path, "accepted")
        factory.install_role(self.path, "econ", dest)
        skill = os.path.join(dest, ".claude", "skills", "stats")
        os.symlink(self.tmp, os.path.join(skill, "data"))
        os.symlink("/nowhere", os.path.join(skill, "broken"))
        os.symlink("/nowhere", os.path.join(dest, "CLAUDE.md"))
        write(os.path.join(self.path, "roles", "econ", "CLAUDE.md"), "general")
        factory.commit(self.path, "accepted")
        _, _, notes = factory.install_role(self.path, "econ", dest)
        self.assertTrue(os.path.islink(os.path.join(skill, "data")))
        self.assertTrue(os.path.islink(os.path.join(dest, "CLAUDE.md")))
        self.assertEqual(len(notes), 2)

    def test_a_second_import_drops_what_the_role_no_longer_has(self):
        folder = os.path.join(self.tmp, "proj", "odd")
        write(os.path.join(folder, "ROLE.md"), "odd")
        skill = os.path.join(folder, ".claude", "skills", "stats", "SKILL.md")
        write(skill, "same")
        factory.import_role(self.path, folder, "odd", {"role": "odd", "only_skills": ["stats"], "verifier": True})
        write(skill, "different now")
        factory.import_role(self.path, folder, "odd", {"role": "odd"})
        card = factory.read_role(self.path, "odd")
        self.assertFalse({"skills", "only_skills", "verifier"} & set(card))

    def test_an_old_marker_is_refused(self):
        seed_role(self.path, skills=[])
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        write(os.path.join(dest, "ROLE.md"), "old")
        write(os.path.join(dest, factory.MARKER), "econ@abc1234\n")
        with self.assertRaisesRegex(factory.FactoryError, "older Horchestra"):
            factory.install_role(self.path, "econ", dest)

    def test_a_skill_that_matches_again_is_shared_again(self):
        folder = os.path.join(self.tmp, "proj", "odd")
        write(os.path.join(folder, "ROLE.md"), "odd")
        skill = os.path.join(folder, ".claude", "skills", "stats", "SKILL.md")
        write(os.path.join(self.path, "skills", "stats", "SKILL.md"), "shared")
        write(skill, "differs")
        factory.import_role(self.path, folder, "odd", {"role": "odd"})
        self.assertEqual(factory.skill_names(os.path.join(self.path, "roles", "odd")), ["stats"])
        self.assertIn("Usual skills: stats", factory.catalog(self.path))
        write(skill, "shared")
        factory.import_role(self.path, folder, "odd", {"role": "odd"})
        self.assertEqual(factory.skill_names(os.path.join(self.path, "roles", "odd")), [])
        self.assertEqual(factory.read_role(self.path, "odd")["skills"], ["stats"])

    def test_a_projects_own_claude_md_stays(self):
        seed_role(self.path, skills=[])
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        write(os.path.join(dest, "CLAUDE.md"), "project")
        write(os.path.join(self.path, "roles", "econ", "CLAUDE.md"), "general")
        factory.commit(self.path, "accepted")
        factory.install_role(self.path, "econ", dest)
        with open(os.path.join(dest, "CLAUDE.md")) as fh:
            self.assertEqual(fh.read(), "project")

    def test_a_card_with_project_settings_is_refused_not_ignored(self):
        for key, value in (("writes", ["outputs/"]), ("mcps", ["zotero"]), ("agy_allow", ["uv run"])):
            seed_role(self.path, skills=[])
            with open(os.path.join(self.path, "roles", "econ", "role.toml"), "a") as fh:
                fh.write(f"{key} = {json.dumps(value)}\n")
            with self.assertRaisesRegex(factory.FactoryError, key):
                factory.install_role(self.path, "econ", os.path.join(self.tmp, "proj", "econ"))

    def test_import_shares_skills_and_leaves_project_settings_behind(self):
        def project_role(name, skill_text):
            folder = os.path.join(self.tmp, "proj", ".orchestra", "roles", name)
            write(os.path.join(folder, "ROLE.md"), f"You are {name}.")
            write(os.path.join(folder, ".claude", "skills", "stats", "SKILL.md"), skill_text)
            return folder

        member = {"role": "audit", "kind": "agy", "args": ["--model", "gemini"], "call_when": "finished results",
                  "agy_allow": ["uv run"], "mcps": ["z"], "writes": ["out/"], "verifier": True}
        for name, text in (("audit", "same"), ("econ", "same"), ("odd", "different")):
            factory.import_role(self.path, project_role(name, text), name, member)
        card = factory.read_role(self.path, "audit")
        self.assertEqual((card["kind"], card["model"], card["verifier"], card["skills"]),
                         ("agy", "gemini", True, ["stats"]))
        self.assertFalse(set(card) & set(factory.PROJECT_FIELDS))
        self.assertEqual(os.listdir(os.path.join(self.path, "skills")).count("stats"), 1)
        self.assertEqual(factory.skill_names(os.path.join(self.path, "roles", "econ")), [])
        self.assertEqual(factory.skill_names(os.path.join(self.path, "roles", "odd")), ["stats"])
        self.assertIn("## audit", factory.catalog(self.path))

    def test_rules_are_the_general_ones_and_this_projects(self):
        for name in ("checks.md", os.path.join("proj", "scans.md"), os.path.join("other", "theirs.md")):
            write(os.path.join(self.path, "orchestrator", name), "rule")
        found = [os.path.relpath(p, self.path) for p in factory.rules(self.path, "proj")]
        self.assertEqual(found, ["orchestrator/checks.md", "orchestrator/proj/scans.md"])


class WritesGuardTest(unittest.TestCase):
    def run_guard(self, path, base="/proj", prefixes=("outputs/audit",)):
        stdin = io.StringIO(json.dumps({"tool_input": {"file_path": path}, "cwd": base}))
        with mock.patch("sys.stderr", io.StringIO()) as err:
            code = writes_guard.main(["writes_guard.py", base, *prefixes], stdin)
        return code, err.getvalue()

    def test_edits_inside_the_writes_paths_pass(self):
        self.assertEqual(self.run_guard("/proj/outputs/audit/c8/report.md")[0], 0)
        self.assertEqual(self.run_guard("outputs/audit/x.csv")[0], 0)

    def test_edits_elsewhere_are_blocked(self):
        code, err = self.run_guard("/proj/chain5/model.py")
        self.assertEqual(code, 2)
        self.assertIn("writes only under outputs/audit", err)
        self.assertEqual(self.run_guard("/proj/outputs/audit/../../x")[0], 2)
        self.assertEqual(self.run_guard("/proj/outputs/auditx/y")[0], 2)


class FactoryJourneyTest(JourneyCase):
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
        tab = self.herdr.add_tab(self.ws, "shell")
        self.human = self.herdr.root_pane(tab)

    def agent_file(self, role):
        import roles
        with open(os.path.join(self.project, ".claude", "agents", roles.agent_name(role) + ".md")) as fh:
            return fh.read()

    def refused(self, *argv, pane=None):
        code, _, err = self.run_team(*argv, pane=pane)
        self.assertEqual(code, 1, err)
        return err

    def test_hiring_from_the_factory_sets_the_seat_and_skips_the_interview(self):
        write(os.path.join(self.project, ".orchestra", "roles", "analyst", "ROLE.local.md"), "Data on /Volumes/X.")
        self.hire("analyst", "first task", "--from-factory", "econ")
        member = self.member("analyst")
        self.assertTrue(member["factory"].startswith("econ@"))
        self.assertEqual((member["args"], member["call_when"]), (["--model", "opus"], "results tables"))
        agent = self.agent_file("analyst")
        self.assertIn("Codeword HERON", agent)
        self.assertIn("## In this project (this comes first where it differs)", agent)
        self.assertIn("Data on /Volumes/X.", agent)

    def test_a_hire_without_an_adaptation_says_to_write_one(self):
        out = self.ok("hire", "econ", "--from-factory", "--task", "t")
        self.assertIn("write how it works here in .orchestra/roles/econ/ROLE.local.md", out)
        write(os.path.join(self.project, ".orchestra", "roles", "analyst", "ROLE.local.md"), "here")
        self.assertNotIn("write how it works here", self.ok("hire", "analyst", "--from-factory", "econ", "--task", "t"))

    def test_a_projects_limits_come_from_the_hire_and_reach_the_launch(self):
        write(os.path.join(self.project, ".orchestra", "mcps", "zotero.json"),
              json.dumps({"mcpServers": {"zotero": {"command": "z"}}}))
        self.hire("econ", "first task", "--from-factory", "--writes", "outputs/", "--mcp", "zotero")
        self.assertEqual((self.member("econ")["writes"], self.member("econ")["mcps"]), (["outputs/"], ["zotero"]))
        launch = self.herdr.launches[-1]["args"]
        with open(launch[launch.index("--mcp-config") + 1]) as fh:
            self.assertEqual(json.load(fh), {"mcpServers": {"zotero": {"command": "z"}}})
        with open(launch[launch.index("--settings") + 1]) as fh:
            self.assertIn("writes_guard.py", fh.read())

    def test_limits_that_cannot_hold_stop_the_hire(self):
        for kind in ("agy", "codex"):
            for flag, value in (("--writes", "outputs/"), ("--mcp", "zotero")):
                self.assertIn("only work for Claude members",
                              self.refused("hire", "x", "--kind", kind, "--task", "t", flag, value))
        self.assertIn("cannot read", self.refused("hire", "x", "--task", "t", "--mcp", "missing"))
        self.assertEqual(self.team_data()["member"], [])
        self.assertEqual(self.herdr.launches, [])

    def test_a_failed_hire_leaves_the_role_folder_as_it_was(self):
        seed_role(self.factory, skills=[], kind="agy")
        folder = os.path.join(self.project, ".orchestra", "roles", "econ")
        self.refused("hire", "econ", "--from-factory", "--task", "t", "--writes", "out/")
        self.assertFalse(os.path.exists(folder))
        write(os.path.join(folder, "ROLE.local.md"), "facts")
        self.refused("hire", "econ", "--from-factory", "--task", "t", "--writes", "out/")
        self.assertEqual(os.listdir(folder), ["ROLE.local.md"])

    def test_an_upgrade_that_clashes_with_the_team_changes_nothing(self):
        self.hire("econ", "t", "--from-factory", "--deny-skill", "tdd")
        before = self.member("econ")
        seed_role(self.factory, skills=[], uses_skills=["tdd"], call_when="new")
        factory.commit(self.factory, "clash")
        self.refused("factory", "upgrade", "econ")
        self.assertEqual(self.member("econ"), before)

    def test_an_mcp_file_of_the_wrong_shape_is_a_message(self):
        write(os.path.join(self.project, ".orchestra", "mcps", "odd.json"), "[]")
        self.assertIn("must hold", self.refused("hire", "x", "--task", "t", "--mcp", "odd"))

    def test_a_hand_edited_member_never_starts_without_its_limits(self):
        with open(self.team_file, "a") as fh:
            fh.write('\n[[member]]\nrole = "x"\nkind = "agy"\ntask = "t"\nwrites = ["outputs/"]\n')
        panes = len(self.herdr.panes)
        self.assertIn("only work for Claude members", self.refused("sync"))
        self.assertEqual(self.herdr.launches, [])
        self.assertEqual(len(self.herdr.panes), panes)

    def test_a_codex_conversation_is_not_resumed_without_its_limits(self):
        space = team.Space(self.ws, self.team_file, self.team_data())
        space.team["member"].append({"role": "x", "kind": "codex", "writes": ["out/"]})
        with self.assertRaises(team.TeamError):
            team.resume_launch(space, "x", "codex", "abc")

    def limit(self, **fields):
        """Give the running econ these limits in team.toml, as a hand edit does."""
        space = team.Space(self.ws, self.team_file, self.team_data())
        space.entry("econ").update(fields)
        team.save(self.team_file, space.team)
        return team.Space(self.ws, self.team_file, self.team_data())

    def finish(self, space, respawn):
        with mock.patch.object(team, "respawn", respawn), mock.patch.object(team, "quit_agent") as quit_agent, \
                mock.patch.object(team, "deliver"):
            team.finish_restore(space, {"orchestrator"}, {"terminals": {}, "orch_resumed": False}, log=lambda _m: None)
        return quit_agent

    def test_a_restart_puts_limits_back_or_stops_the_member(self):
        pane = self.hire("econ", "t")
        space = self.limit(writes=["out/"])
        calls = []
        ok = lambda space, role, force=False, log=None: calls.append((role, force))  # noqa: E731
        self.finish(space, ok).assert_not_called()
        self.assertEqual(calls, [("econ", True)])  # although Herdr's status did not list it as live

        def fail(*_args, **_kw):
            raise team.TeamError("MCP missing")

        self.finish(space, fail).assert_called_once_with(pane)
        with mock.patch.object(team.Space, "verified_pane", return_value=(None, "only its label matches")):
            self.finish(space, fail).assert_not_called()
        self.finish(self.limit(writes=[]), fail).assert_not_called()

    def test_limits_are_read_off_the_running_process(self):
        write(os.path.join(self.project, ".orchestra", "mcps", "z.json"), json.dumps({"mcpServers": {"z": {"command": "z"}}}))
        pane = self.hire("econ", "t", "--writes", "out/", "--mcp", "z")
        launch = " ".join(["claude", *self.herdr.launches[-1]["args"]])
        space = team.Space(self.ws, self.team_file, self.team_data())
        for command, held in ((launch, True), ("claude --resume x", False), (None, False)):
            with mock.patch.object(team, "agent_commands", return_value=[command] if command else []):
                self.assertEqual(team.without_limits(space), [] if held else ["econ"], command)
        with mock.patch.object(team, "agent_commands", return_value=[launch]):
            self.assertEqual(team.without_limits(self.limit(writes=["other/"])), ["econ"])  # edited since it started
            space = self.limit(writes=["out/"])
            self.assertEqual(team.without_limits(space), [])
            write(os.path.join(self.project, ".orchestra", "mcps", "z.json"), json.dumps({"mcpServers": {}}))
            self.assertEqual(team.without_limits(space), ["econ"])
        out = self.ok("sync")
        self.assertIn("WARNING: econ runs without", out)
        self.assertTrue(pane)

    def test_a_hire_that_started_keeps_its_role_whatever_fails_after(self):
        folder = os.path.join(self.project, ".orchestra", "roles", "econ")
        with mock.patch.object(team, "show_maps", side_effect=team.TeamError("herdr busy")):
            self.refused("hire", "econ", "--from-factory", "--task", "t")
        self.assertTrue(os.path.isfile(os.path.join(folder, "ROLE.md")))
        self.assertEqual(self.member("econ")["role"], "econ")

    def test_a_role_folder_spelled_differently_is_not_taken_over(self):
        write(os.path.join(self.project, ".orchestra", "roles", "ECON", "ROLE.local.md"), "facts")
        self.assertIn("ECON", self.refused("hire", "econ", "--from-factory", "--task", "t"))
        self.assertEqual(os.listdir(os.path.join(self.project, ".orchestra", "roles")), ["ECON"])

    def test_an_upgrade_takes_the_new_card_and_keeps_the_projects_choices(self):
        self.hire("econ", "t", "--from-factory", "--reporting", "only when done")
        seed_role(self.factory, skills=[], model="sonnet", call_when="any table", reporting="daily",
                  uses_skills=["tdd"])
        factory.commit(self.factory, "new card")
        self.ok("factory", "upgrade", "econ")
        member = self.member("econ")
        self.assertEqual((member["args"], member["call_when"], member["uses_skills"], member["reporting"]),
                         (["--model", "sonnet"], "any table", ["tdd"], "only when done"))

    def test_proposals_wait_for_the_human_and_block_the_retro(self):
        self.hire("econ", "warm-up", "--from-factory")
        self.ok("done", "1", "ok", pane=self.pane_of("econ")["pane_id"])
        self.ok("cycle", "start", "q", pane=self.human)
        self.ok("cycle", "subtask", "add", "--owner", "econ", "--files", "out/*", "--deliverable", "rows", "--check", "tests")
        self.ok("cycle", "agree", "1", pane=self.pane_of("econ")["pane_id"])
        self.ok("cycle", "review", *REVIEWED)
        state = cycles.active(self.project)
        fill(self.project, state, goal="g", decisions="d", team="econ")
        self.ok("cycle", "approve", pane=self.human)
        self.ok("assign", "econ", "--subtask", "1")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        self.ok("done", str(task), "rows", "--evidence", "ok", pane=self.pane_of("econ")["pane_id"])
        self.ok("cycle", "reopen", "1", "missing row ids")
        self.ok("assign", "econ", "--subtask", "1", "add row ids")
        task = tasks.load(self.project)["tasks"][-1]["id"]
        self.ok("done", str(task), "fixed", "--evidence", "ok", pane=self.pane_of("econ")["pane_id"])
        self.ok("cycle", "verify", "1", "ok")  # light: the last verify closes the cycle
        self.assertEqual(factory.dirty(self.factory), "")  # a cycle writes nothing to the factory
        # The retro proposes a factory change: an uncommitted edit.
        self.ok("retro", "start")
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\nAlways name the row id in error messages.\n")
        fill(self.project, retros.active(self.project), project="001 s1: row ids; cause: role prompt")
        self.assertIn("in the agent map", self.refused("retro", "close"))
        self.assertIn("only the human", self.refused("factory", "accept", "x"))  # from the orchestrator
        self.ok("factory", "accept", "📝 docs: econ names row ids in errors", pane=self.human)
        self.assertFalse(factory.dirty(self.factory))
        self.ok("retro", "close")
        log = subprocess.run(["git", "-C", self.factory, "log", "--format=%s"], capture_output=True, text=True).stdout
        self.assertIn("econ names row ids in errors", log)

    def test_reject_sets_proposals_aside_and_upgrade_waits_for_the_cycle(self):
        self.hire("econ", "warm-up", "--from-factory")
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\nproposal\n")
        self.ok("factory", "reject", pane=self.human)
        self.assertFalse(factory.dirty(self.factory))
        stash = subprocess.run(["git", "-C", self.factory, "stash", "list"], capture_output=True, text=True).stdout
        self.assertIn("rejected proposals", stash)
        self.assertIn("now uses econ@", self.ok("factory", "upgrade", "econ"))

    def test_the_index_shows_which_project_uses_which_role(self):
        # A retro proposal is pending: Horchestra's bookkeeping must not commit it.
        write(os.path.join(self.factory, "orchestrator", "pending.md"), "pending proposal\n")
        self.hire("analyst", "first task", "--from-factory", "econ")
        index = factory.read_index(self.factory, "proj")
        self.assertTrue(index["analyst"].startswith("econ@"))
        self.assertEqual(factory.users(self.factory, "econ")[0][:2], ("proj", "analyst"))
        with open(os.path.join(self.factory, "CATALOG.md")) as fh:
            self.assertIn("Used by: proj (as analyst) @", fh.read())
        self.assertIn("orchestrator/pending.md", factory.dirty(self.factory))  # still uncommitted
        log = subprocess.run(["git", "-C", self.factory, "log", "--format=%s"], capture_output=True, text=True).stdout
        self.assertIn("proj uses econ@", log)
        self.ok("factory", "reject", pane=self.human)
        self.ok("fire", "analyst")
        self.assertEqual(factory.read_index(self.factory, "proj"), {})
        self.assertIn("used by: no project yet", self.ok("factory"))

    def test_adding_a_project_role_says_to_make_it_general(self):
        write(os.path.join(self.project, ".orchestra", "roles", "writer", "ROLE.md"), "Writes docs/explore/002.")
        self.hire("writer", "t")
        out = self.ok("factory", "add", "writer")
        self.assertIn("proposed roles/writer", out)
        self.assertIn("so they hold in any project", out)

    def test_the_orchestrator_may_write_its_proposals_in_the_factory(self):
        space = team.Space(self.ws, self.team_file, team.load(self.team_file))
        args = team.orchestrator_args(space, space.team)
        self.assertIn(self.factory, args[args.index("--add-dir") + 1:])
        self.assertTrue(team.is_own_folder(self.factory))
        self.assertFalse(team.is_own_folder(os.path.join(self.factory, "roles")))
        with mock.patch.dict(os.environ, {"HORCHESTRA_FACTORY": os.path.join(self.tmp, "none")}):
            args = team.orchestrator_args(space, space.team)
            self.assertNotIn(os.path.join(self.tmp, "none"), args)
            self.assertFalse(team.is_own_folder(os.path.join(self.tmp, "none")))

    def test_a_role_with_unaccepted_changes_is_not_hired(self):
        # Its version would name a commit that does not hold what gets copied.
        for change in ("ROLE.md", os.path.join(".claude", "skills", "new", "SKILL.md")):
            with self.subTest(change=change):
                write(os.path.join(self.factory, "roles", "econ", change), "not accepted yet")
                self.assertIn("Roles block in the agent map", self.refused("hire", "econ", "--from-factory", "--task", "t"))
                self.assertNotIn("econ", [m["role"] for m in self.team_data()["member"]])
                self.ok("factory", "reject", pane=self.human)
        self.hire("econ", "t", "--from-factory")

    def test_reject_one_file_keeps_the_others_and_notes_reach_orchestrators(self):
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\nproposal A\n")
        write(os.path.join(self.factory, "orchestrator", "file-rewrites.md"),
              "When a deliverable rewrites a file, ask about its permissions.\n")
        out = self.ok("factory", "reject", "roles/econ/ROLE.md", pane=self.human)
        self.assertIn("rejected roles/econ/ROLE.md", out)
        self.assertIn("orchestrator/", factory.dirty(self.factory))
        self.assertNotIn("roles/econ", factory.dirty(self.factory))
        self.ok("factory", "accept", "📝 docs: ask about file permissions", pane=self.human)
        self.assertIn("factory rules for orchestrators", self.ok("flow"))
        self.assertIn("file-rewrites.md", self.ok("flow"))

    def test_init_from_a_project_seeds_its_roles(self):
        other = os.path.join(self.tmp, "other-factory")
        self.make_profile("designer", "Design the slides.")
        self.hire("designer", "slides")
        with mock.patch.dict(os.environ, {"HORCHESTRA_FACTORY": other}):
            out = self.ok("factory", "init", "--from", self.team_file, "--no-fetch", pane=self.human)
        self.assertIn("with roles: designer", out)
        self.assertTrue(os.path.isfile(os.path.join(other, "roles", "designer", "ROLE.md")))
        self.assertTrue(os.path.isfile(os.path.join(other, "CATALOG.md")))


if __name__ == "__main__":
    unittest.main()
