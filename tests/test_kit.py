import os
import shutil
import subprocess
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import arg_after
from tests.test_memory import MemoryCase
import kit
import team

# The real lookup: test cases replace team.agent_commands with a fake.
REAL_AGENT_COMMANDS = team.agent_commands

UPSTREAM = {
    "engineering": ["code-review", "domain-modeling", "pr", "grill-with-docs", "to-spec", "to-tickets",
                    "retro", "wayfinder", "setup-matt-pocock-skills", "tdd", "diagnosing-bugs",
                    "prototype", "research", "codebase-design", "implement-spec", "wizard",
                    "improve-codebase-architecture", "triage"],
    "productivity": ["grilling", "writing-for-agents", "teach", "to-questionnaire", "wait-what"],
    "in-progress": ["chief-of-staff"],
    "horchestra": ["prove-checks", "read-through", "simple-code", "find-skills"],  # Horchestra's own, in its copy
}


def make_upstream(path, groups=UPSTREAM):
    for group, names in groups.items():
        for name in names:
            folder = os.path.join(path, "skills", group, name)
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "SKILL.md"), "w") as fh:
                fh.write(f"---\nname: {name}\ndescription: {name}\n---\nbody\n")
    run = lambda *a: subprocess.run(["git", "-C", path, *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "skills")
    return path


def git(path, *args):
    return subprocess.run(["git", "-C", path, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def edit(path, old, new):
    with open(path) as fh:
        text = fh.read()
    with open(path, "w") as fh:
        fh.write(text.replace(old, new))


class KitCase(MemoryCase):
    """Horchestra's copy (`skills-kit/` in a host repo) made from an upstream repo."""

    def setUp(self):
        super().setUp()
        self.upstream = make_upstream(self.mkdir("upstream"))
        self.host = self.mkdir("host")
        git(self.host, "init", "-q")
        self.copy = os.path.join(self.host, "skills-kit")
        shutil.copytree(os.path.join(self.upstream, "skills"), os.path.join(self.copy, "skills"))
        with open(os.path.join(self.copy, kit.UPSTREAM_FILE), "w") as fh:
            fh.write(f'repo = "{self.upstream}"\ncommit = "{git(self.upstream, "rev-parse", "HEAD")}"\n')
        git(self.host, "add", ".")
        git(self.host, "commit", "-qm", "copy")
        os.environ["HORCHESTRA_KIT_SOURCE"] = self.copy
        self.addCleanup(os.environ.pop, "HORCHESTRA_KIT_SOURCE", None)

    def fetch(self):
        return kit.link(self.state)

    def skill(self, base, group, name):
        return os.path.join(base, "skills", group, name, "SKILL.md")

    def orchestrator_add_dirs(self):
        args = team.orchestrator_args(team.Space(self.ws, self.team_file, self.team_data()), self.team_data())
        return args[args.index("--add-dir") + 1:] if "--add-dir" in args else []


class OrchestratorModelTest(KitCase):
    def model(self, **orchestrator):
        self.init_team()
        data = self.team_data()
        data["orchestrator"].update(orchestrator)
        args = team.orchestrator_args(team.Space(self.ws, self.team_file, data), data)
        return [args[i + 1] for i, a in enumerate(args) if a == "--model"]

    def test_the_orchestrator_runs_on_the_most_capable_model_by_default(self):
        self.assertEqual(self.model(), ["fable"])

    def test_the_agent_file_is_the_one_up_starts(self):
        with open(os.path.join(team.PLUGIN_ROOT, "agents", "orchestrator.md")) as fh:
            head = fh.read().split("---")[1]
        self.assertIn(f"\nname: {team.ORCHESTRATOR_AGENT}\n", head)
        self.assertIn(f"\nmodel: {team.ORCHESTRATOR_MODEL}\n", head)
        self.assertEqual(os.path.basename(team.agent_file()), f"{team.ORCHESTRATOR_AGENT}.md")

    def test_args_in_team_toml_choose_another_model(self):
        self.assertEqual(self.model(args=["--model", "opus"]), ["opus"])
        self.assertEqual(self.model(args=["--model=opus"]), [])
        self.assertEqual(self.model(kind="agy"), [])


class KitFetchTest(KitCase):
    def test_splits_skills_between_orchestrator_and_members_and_leaves_out_hidden_subagent_ones(self):
        self.assertEqual(self.fetch(), "skills kit: linked from " + self.copy)
        self.assertEqual(kit.names(self.state, "orchestrator"), list(kit.AUDIENCES["orchestrator"]))
        self.assertEqual(kit.names(self.state, "member"), list(kit.AUDIENCES["member"]))
        linked = os.listdir(kit.skills_dir(self.state, "orchestrator")) + os.listdir(kit.skills_dir(self.state, "member"))
        self.assertNotIn("implement-spec", linked)
        self.assertNotIn("chief-of-staff", linked)
        tdd = os.path.join(kit.skills_dir(self.state, "member"), "tdd")
        self.assertEqual(os.path.realpath(tdd), os.path.realpath(os.path.dirname(self.skill(self.copy, "engineering", "tdd"))))

    def test_update_merges_upstream_changes_and_keeps_horchestras_edits(self):
        self.assertEqual(kit.update(self.state)[0], "current")
        edit(self.skill(self.copy, "engineering", "retro"), "body", "body, as Horchestra runs it")
        git(self.host, "commit", "-qam", "our retro")
        edit(self.skill(self.upstream, "engineering", "tdd"), "body", "red, green, refactor")
        edit(self.skill(self.upstream, "engineering", "retro"), "description: retro", "description: look back")
        git(self.upstream, "commit", "-qam", "upstream changes")
        status, line = kit.update(self.state)
        self.assertEqual(status, "updated", line)
        self.assertIn("2 files updated", line)
        with open(self.skill(self.copy, "engineering", "tdd")) as fh:
            self.assertIn("red, green, refactor", fh.read())
        with open(self.skill(self.copy, "engineering", "retro")) as fh:
            retro = fh.read()
        self.assertIn("as Horchestra runs it", retro)  # ours kept
        self.assertIn("description: look back", retro)  # theirs merged in
        self.assertEqual(kit.upstream_base()[1], git(self.upstream, "rev-parse", "HEAD"))

    def test_both_changing_the_same_line_is_a_conflict(self):
        edit(self.skill(self.copy, "engineering", "tdd"), "body", "ours")
        git(self.host, "commit", "-qam", "ours")
        edit(self.skill(self.upstream, "engineering", "tdd"), "body", "theirs")
        git(self.upstream, "commit", "-qam", "theirs")
        status, line = kit.update(self.state)
        self.assertEqual(status, "conflict")
        self.assertIn("tdd/SKILL.md", line)
        with open(self.skill(self.copy, "engineering", "tdd")) as fh:
            self.assertIn("<<<<<<< Horchestra", fh.read())

    def test_uncommitted_edits_wait_and_a_skill_gone_upstream_is_kept(self):
        edit(self.skill(self.copy, "engineering", "tdd"), "body", "draft")
        self.assertEqual(kit.update(self.state)[0], "dirty")
        git(self.host, "commit", "-qam", "draft")
        git(self.upstream, "rm", "-rqf", "skills/engineering/retro")
        git(self.upstream, "commit", "-qm", "drop retro")
        status, line = kit.update(self.state)
        self.assertIn("no longer upstream (kept here): retro", line)
        self.assertTrue(os.path.isfile(self.skill(self.copy, "engineering", "retro")))

    def test_a_bad_repo_is_reported_not_raised(self):
        self.assertEqual(kit.update(self.state, repo=os.path.join(self.tmp, "nope"))[0], "error")

    def test_the_push_hook_commits_the_merge_and_stops_the_push(self):
        hook = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "pre-push")
        env = {**os.environ, "HORCHESTRA_STATE_DIR": self.state, "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        run = lambda: subprocess.run(["sh", hook], cwd=self.host, env=env, capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run().returncode, 0)  # nothing new upstream: the push goes ahead
        edit(self.skill(self.upstream, "engineering", "tdd"), "body", "red, green")
        git(self.upstream, "commit", "-qam", "tdd")
        result = run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("push again", result.stderr)
        self.assertIn("take mattpocock/skills", git(self.host, "log", "-1", "--format=%s"))
        self.assertEqual(git(self.host, "status", "--porcelain"), "")
        self.assertEqual(run().returncode, 0)


class KitLaunchTest(KitCase):
    def test_orchestrator_and_members_each_load_their_own_kit(self):
        self.fetch()
        self.init_team()
        self.assertEqual(self.orchestrator_add_dirs(), [kit.folder(self.state, "orchestrator")])
        fe = self.hire("fe", "frontend")
        args = self.last_launch(fe)["args"]
        self.assertEqual(arg_after(args, "--add-dir"), kit.folder(self.state, "member"))

    def test_nothing_is_added_before_the_kit_is_linked(self):
        self.init_team()
        self.assertEqual(self.orchestrator_add_dirs(), [])
        self.assertNotIn("--add-dir", self.last_launch(self.hire("fe", "frontend"))["args"])

    def test_a_space_can_opt_out(self):
        self.fetch()
        self.init_team()
        with open(self.team_file) as fh:
            text = fh.read()
        with open(self.team_file, "w") as fh:
            fh.write("kit = false\n" + text)
        self.assertEqual(self.orchestrator_add_dirs(), [])
        self.assertIn("off for this space", self.ok("kit"))

    def test_with_the_skills_plugin_agents_get_only_horchestras_own_skills(self):
        self.fetch()
        os.makedirs(os.path.join(self.claude, "plugins"))
        with open(os.path.join(self.claude, "plugins", "installed_plugins.json"), "w") as fh:
            fh.write('{"version": 2, "plugins": {"mattpocock-skills@claude-plugins-official": []}}')
        self.init_team()
        dirs = self.orchestrator_add_dirs()
        self.assertEqual(dirs, [kit.folder(self.state, "orchestrator-own")])
        self.assertEqual(sorted(os.listdir(os.path.join(dirs[0], ".claude", "skills"))), ["find-skills"])
        self.assertIn("plugin is installed", self.ok("kit"))

    def test_an_allowlist_blocks_kit_skills_it_does_not_name(self):
        self.fetch()
        self.init_team()
        fe = self.hire("fe", "frontend", "--only-skill", "tdd")
        deny = self.settings_of(self.last_launch(fe))["permissions"]["deny"]
        self.assertIn("Skill(research)", deny)
        self.assertNotIn("Skill(tdd)", deny)

    def test_antigravity_agents_list_the_kit_skills_by_path(self):
        self.fetch()
        self.init_team()
        space = team.Space(self.ws, self.team_file, self.team_data())
        member = {"role": "fe", "kind": "agy", "task": "frontend"}
        team.member_args(space, member, team.load_profile(space, member))
        with open(os.path.join(self.project, ".agents", "agents", "horchestra-fe", "agent.md")) as fh:
            agent = fh.read()
        self.assertIn(os.path.join(kit.skills_dir(self.state, "member"), "tdd"), agent)


class SkillGroupsTest(KitCase):
    """Who may have which kit skill: the orchestrator's, members' by default, members' on request."""

    def setUp(self):
        super().setUp()
        self.fetch()
        self.init_team()

    def add_dirs(self, pane):
        args = self.last_launch(pane)["args"]
        i = args.index("--add-dir")
        return [a for a in args[i + 1:] if not a.startswith("-")]

    def test_the_groups(self):
        for name in ("grilling", "grill-with-docs", "domain-modeling", "to-spec", "retro", "wayfinder",
                     "improve-codebase-architecture", "to-questionnaire", "triage", "find-skills"):
            self.assertIn(name, kit.ORCHESTRATOR_ONLY)
        self.assertNotIn("code-review", kit.ORCHESTRATOR_ONLY)  # the orchestrator's, and a reviewer's on request
        self.assertNotIn("teach", kit.names(self.state, "member"))
        self.assertIn("wizard", kit.names(self.state, "orchestrator"))
        for audience in kit.AUDIENCES:
            self.assertIn("wait-what", kit.names(self.state, audience))

    def test_a_role_that_names_an_on_request_skill_gets_it_alone(self):
        reviewer = self.hire("reviewer", "review", "--uses-skill", "code-review")
        extra = [d for d in self.add_dirs(reviewer) if "/extra/" in d]
        self.assertEqual(len(extra), 1)
        self.assertEqual(os.listdir(os.path.join(extra[0], ".claude", "skills")), ["code-review"])
        plain = self.hire("fe", "frontend")
        self.assertFalse([d for d in self.add_dirs(plain) if "/extra/" in d])

    def test_a_member_never_gets_the_orchestrators_skills(self):
        for skill in ("grilling", "domain-modeling", "retro"):
            code, _, err = self.run_team("hire", "pm", "--task", "t", "--uses-skill", skill)
            self.assertEqual(code, 1)
            self.assertIn("the orchestrator's skill", err)
        self.assertNotIn("pm", [m["role"] for m in self.team_data()["member"]])

    def test_an_unknown_skill_is_noted_not_refused(self):
        out = self.ok("hire", "viz", "--task", "t", "--uses-skill", "dataviz")
        self.assertIn("dataviz not found", out)

    def test_antigravity_gets_its_on_request_skills_by_path(self):
        space = team.Space(self.ws, self.team_file, self.team_data())
        member = {"role": "ops", "kind": "agy", "task": "t", "uses_skills": ["wizard"]}
        team.member_args(space, member, team.load_profile(space, member))
        with open(os.path.join(self.project, ".agents", "agents", "horchestra-ops", "agent.md")) as fh:
            self.assertIn(os.path.join("engineering", "wizard"), fh.read())

    def test_kit_lists_each_group_with_what_each_skill_does(self):
        out = self.ok("kit")
        self.assertIn("orchestrator only", out)
        self.assertIn("a member on request", out)
        self.assertIn("    wizard: wizard", out)  # the fake copy's description is the name


class KitRefreshTest(KitCase):
    def setUp(self):
        super().setUp()
        os.environ["HORCHESTRA_KIT_AUTO"] = "1"
        self.addCleanup(os.environ.__setitem__, "HORCHESTRA_KIT_AUTO", "0")

    def test_every_session_links_the_copy_without_downloading(self):
        out = []
        with mock.patch("subprocess.run") as run:
            team.refresh_kit({}, log=out.append)
            run.assert_not_called()
        self.assertEqual(out, [])
        self.assertTrue(kit.names(self.state, "orchestrator"))

    def test_a_hire_gets_skills_added_since_the_orchestrator_started(self):
        self.init_team()
        # As if read-through had been added to Horchestra after `init` linked the kit.
        os.remove(os.path.join(kit.skills_dir(self.state, "verifier"), "read-through"))
        self.ok("hire", "verifier", "--kind", "agy", "--task", "check it")
        with open(os.path.join(self.project, ".agents", "agents", "horchestra-verifier", "agent.md")) as fh:
            self.assertIn(os.path.join(kit.skills_dir(self.state, "verifier"), "read-through"), fh.read())

    def test_a_first_task_is_checked_to_have_started(self):
        self.init_team()
        for role, kind in (("fe", "claude"), ("verifier", "agy"), ("docs", "codex")):
            self.ok("hire", role, "--kind", kind, "--task", f"work of {role}")
            first = [p for p in self.herdr.prompts if f"work of {role}" in p["text"]]
            self.assertEqual([p["wait"] for p in first], [True], kind)

    def test_off_for_the_space_means_no_links(self):
        out = []
        team.refresh_kit({"kit": False}, log=out.append)
        self.assertEqual(out, [])
        self.assertEqual(kit.names(self.state, "orchestrator"), [])


class HandStartedOrchestratorTest(KitCase):
    """An orchestrator Horchestra did not start (`init` in a plain `claude`): no kit --add-dir, so no kit slash commands."""

    def setUp(self):
        super().setUp()
        self.fetch()
        self.commands[self.orch] = ["claude"]

    def kit_prompts(self):
        return [p for p in self.herdr.prompts_to(self.orch) if p.startswith(("/grill-with-docs", "/retro"))]

    def test_init_registers_it_but_warns_and_names_the_restart(self):
        out = self.ok("init")
        self.assertIn("you are the orchestrator", out)
        self.assertIn("warning: the orchestrator in", out)
        self.assertIn("horchestra-team respawn orchestrator", out)

    def test_flow_says_the_kit_is_not_loaded(self):
        self.init_team()
        self.assertIn("skills kit: NOT loaded", self.ok("flow"))

    def test_cycle_start_refuses_before_typing_a_kit_command(self):
        self.init_team()
        code, _, err = self.run_team("cycle", "start", "c1 firm size")
        self.assertNotEqual(code, 0)
        self.assertIn("not starting a cycle", err)
        self.assertIn("respawn orchestrator", err)
        self.assertEqual(self.kit_prompts(), [])
        self.assertFalse(os.path.isdir(os.path.join(self.project, "docs", "cycles")))

    def test_retro_and_slash_refuse_the_same_way(self):
        self.init_team()
        code, _, err = self.run_team("retro", "start")
        self.assertNotEqual(code, 0)
        self.assertIn("not starting a retro", err)
        code, _, err = self.run_team("slash", "retro")
        self.assertNotEqual(code, 0)
        self.assertIn("not typing /retro", err)
        self.assertEqual(self.kit_prompts(), [])

    def test_respawn_loads_the_kit_and_the_cycle_starts(self):
        self.init_team()
        del self.commands[self.orch]  # from now on: what Horchestra launched there
        self.ok("respawn", "orchestrator")
        self.assertNotIn("NOT loaded", self.ok("flow"))
        self.ok("cycle", "start", "c1 firm size")
        self.assertTrue(self.herdr.prompts_to(self.orch)[-1].startswith("/grill-with-docs"))

    def test_an_orchestrator_whose_process_is_not_found_is_not_blocked(self):
        self.commands[self.orch] = []
        self.init_team()
        self.assertNotIn("warning:", self.ok("init"))
        self.ok("cycle", "start", "c1 firm size")
        self.assertTrue(self.herdr.prompts_to(self.orch)[-1].startswith("/grill-with-docs"))



class AgentCommandsTest(unittest.TestCase):
    """Finding a pane's Claude process with BSD ps (macOS)."""

    def test_finds_only_the_claude_processes_of_that_pane(self):
        env = "HOME=/x HERDR_PANE_ID=w9:p1 TERM=xterm"
        listing = (f"  101 claude --agent orchestrator {env}\n"
                   f"  102 /usr/bin/python3 server.py {env}\n"
                   "  103 claude --agent orchestrator HERDR_PANE_ID=w9:p10\n")
        args = {"101": "claude --agent orchestrator", "102": "/usr/bin/python3 server.py",
                "103": "claude --agent orchestrator"}
        real_isdir = os.path.isdir

        def fake_run(argv, **kw):
            out = listing if argv[1] == "-Eww" else args.get(argv[-1], "")
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

        with mock.patch("os.path.isdir", lambda p: False if p == "/proc/self" else real_isdir(p)), \
                mock.patch("subprocess.run", fake_run):
            self.assertEqual(REAL_AGENT_COMMANDS("w9:p1"), ["claude --agent orchestrator"])
            self.assertEqual(REAL_AGENT_COMMANDS("w9:p2"), [])
