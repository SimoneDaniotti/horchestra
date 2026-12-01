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
import writes_guard

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def seed_role(path, name="econ", **card):
    write(os.path.join(path, "roles", name, "ROLE.md"), f"You are the {name}. Codeword HERON.")
    data = {"purpose": "verdict rows", "kind": "claude", "model": "opus", "writes": ["outputs/"],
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
        card, ver = factory.install_role(self.path, "econ", dest)
        self.assertEqual((card["model"], card["writes"]), ("opus", ["outputs/"]))
        self.assertTrue(os.path.isfile(os.path.join(dest, ".claude", "skills", "deck-check", "SKILL.md")))
        with open(os.path.join(dest, factory.MARKER)) as fh:
            self.assertEqual(fh.read().strip(), f"econ@{ver}")
        self.assertTrue(os.path.isfile(os.path.join(dest, "ROLE.local.md")))  # project facts kept

    def test_install_refuses_a_project_role_of_its_own(self):
        seed_role(self.path)
        dest = os.path.join(self.tmp, "proj", ".orchestra", "roles", "econ")
        write(os.path.join(dest, "ROLE.md"), "mine")
        with self.assertRaises(factory.FactoryError):
            factory.install_role(self.path, "econ", dest)

    def test_import_catalog_mcp_and_record(self):
        folder = os.path.join(self.tmp, "proj", ".orchestra", "roles", "audit")
        write(os.path.join(folder, "ROLE.md"), "Blind replication.")
        factory.import_role(self.path, os.path.join(self.tmp, "proj"), folder, "audit",
                            {"role": "audit", "kind": "agy", "args": ["--model", "gemini"],
                             "call_when": "finished results", "agy_allow": ["uv run"]}, "proj")
        card = factory.read_role(self.path, "audit")
        self.assertEqual((card["kind"], card["model"], card["agy_allow"]), ("agy", "gemini", ["uv run"]))
        factory.add_record(self.path, "audit", {"cycle": "001", "subtasks": 4, "verified_first_try": 3})
        text = factory.catalog(self.path)
        self.assertIn("## audit", text)
        self.assertIn("1 cycle, 4 subtasks, 75% verified first try", text)
        write(os.path.join(self.path, "mcps", "zotero.json"), json.dumps({"mcpServers": {"zotero": {"command": "z"}}}))
        out = factory.mcp_config(self.path, ["zotero"], os.path.join(self.tmp, "m.json"))
        with open(out) as fh:
            self.assertEqual(json.load(fh), {"mcpServers": {"zotero": {"command": "z"}}})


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
        self.assertEqual((member["args"], member["writes"], member["call_when"]),
                         (["--model", "opus"], ["outputs/"], "results tables"))
        agent = self.agent_file("analyst")
        self.assertIn("Codeword HERON", agent)
        self.assertIn("## In this project", agent)
        self.assertIn("Data on /Volumes/X.", agent)
        settings = [p for p in os.listdir(os.path.join(self.state, "settings")) if "analyst" in p]
        with open(os.path.join(self.state, "settings", sorted(settings)[0])) as fh:
            hooks = json.load(fh)["hooks"]["PreToolUse"]
        self.assertTrue(any("writes_guard.py" in h["hooks"][0]["command"] for h in hooks))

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
        out = self.ok("cycle", "verify", "1", "ok")  # light: the last verify closes the cycle
        self.assertIn("track record updated in the factory for: econ", out)
        # The retro proposes a factory change: an uncommitted edit.
        self.ok("retro", "start")
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\nAlways name the row id in error messages.\n")
        fill(self.project, retros.active(self.project), project="001 s1: row ids; cause: role prompt")
        self.assertIn("uncommitted proposals", self.refused("retro", "close"))
        self.assertIn("only the human", self.refused("factory", "accept", "x"))  # from the orchestrator
        self.ok("factory", "accept", "📝 docs: econ names row ids in errors", pane=self.human)
        self.assertFalse(factory.dirty(self.factory))
        self.ok("retro", "close")
        rows = factory.record_rows(self.factory, "econ")
        self.assertEqual((rows[0]["subtasks"], rows[0]["verified_first_try"], rows[0]["reopens"]), ("1", "0", "1"))
        log = subprocess.run(["git", "-C", self.factory, "log", "--format=%s"], capture_output=True, text=True).stdout
        self.assertIn("econ names row ids in errors", log)
        self.assertIn("record cycle 001", log)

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
        with open(os.path.join(self.factory, "roles", "econ", "ROLE.md"), "a") as fh:
            fh.write("\npending proposal\n")
        self.hire("analyst", "first task", "--from-factory", "econ")
        index = factory.read_index(self.factory, "proj")
        self.assertTrue(index["analyst"].startswith("econ@"))
        self.assertEqual(factory.users(self.factory, "econ")[0][:2], ("proj", "analyst"))
        with open(os.path.join(self.factory, "CATALOG.md")) as fh:
            self.assertIn("Used by: proj (as analyst) @", fh.read())
        self.assertIn("roles/econ/ROLE.md", factory.dirty(self.factory))  # still uncommitted
        log = subprocess.run(["git", "-C", self.factory, "log", "--format=%s"], capture_output=True, text=True).stdout
        self.assertIn("proj uses econ@", log)
        self.ok("factory", "reject", pane=self.human)
        self.ok("fire", "analyst")
        self.assertEqual(factory.read_index(self.factory, "proj"), {})
        self.assertIn("used by: no project yet", self.ok("factory"))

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
        self.assertIn("factory notes for orchestrators", self.ok("flow"))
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
