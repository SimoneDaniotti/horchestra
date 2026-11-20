import os
import subprocess
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_journeys import arg_after
from tests.test_memory import MemoryCase
import kit
import team

UPSTREAM = {
    "engineering": ["code-review", "domain-modeling", "pr", "grill-with-docs", "to-spec", "to-tickets",
                    "retro", "wayfinder", "setup-matt-pocock-skills", "tdd", "diagnosing-bugs",
                    "prototype", "research", "codebase-design", "implement-spec"],
    "productivity": ["grilling", "writing-for-agents", "teach"],
    "in-progress": ["chief-of-staff"],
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


class KitCase(MemoryCase):
    def setUp(self):
        super().setUp()
        self.upstream = make_upstream(self.mkdir("upstream"))
        os.environ["HORCHESTRA_KIT_REPO"] = self.upstream
        self.addCleanup(os.environ.pop, "HORCHESTRA_KIT_REPO", None)

    def fetch(self):
        return kit.fetch(self.state)

    def orchestrator_add_dirs(self):
        args = team.orchestrator_args(team.Space(self.ws, self.team_file, self.team_data()), self.team_data())
        return args[args.index("--add-dir") + 1:] if "--add-dir" in args else []


class KitFetchTest(KitCase):
    def test_splits_skills_between_orchestrator_and_members_and_leaves_out_hidden_subagent_ones(self):
        self.assertEqual(self.fetch(), "skills kit: up to date")
        self.assertEqual(kit.names(self.state, "orchestrator"), list(kit.ORCHESTRATOR_SKILLS))
        self.assertEqual(kit.names(self.state, "member"), list(kit.MEMBER_SKILLS))
        linked = os.listdir(kit.skills_dir(self.state, "orchestrator")) + os.listdir(kit.skills_dir(self.state, "member"))
        self.assertNotIn("implement-spec", linked)
        self.assertNotIn("chief-of-staff", linked)

    def test_update_pulls_upstream_changes_and_reports_skills_that_went_away(self):
        self.fetch()
        subprocess.run(["git", "-C", self.upstream, "rm", "-rqf", "skills/engineering/retro"], check=True)
        subprocess.run(["git", "-C", self.upstream, "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "drop retro"], check=True)
        self.assertIn("no longer upstream: retro", self.fetch())
        self.assertNotIn("retro", kit.names(self.state, "orchestrator"))
        self.assertFalse(os.path.lexists(os.path.join(kit.skills_dir(self.state, "orchestrator"), "retro")))

    def test_a_bad_repo_is_reported_not_raised(self):
        self.assertIn("could not fetch", kit.fetch(self.state, repo=os.path.join(self.tmp, "nope")))


class KitLaunchTest(KitCase):
    def test_orchestrator_and_members_each_load_their_own_kit(self):
        self.fetch()
        self.init_team()
        self.assertEqual(self.orchestrator_add_dirs(), [kit.folder(self.state, "orchestrator")])
        fe = self.hire("fe", "frontend")
        args = self.last_launch(fe)["args"]
        self.assertEqual(arg_after(args, "--add-dir"), kit.folder(self.state, "member"))

    def test_nothing_is_added_before_the_kit_is_downloaded(self):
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

    def test_the_skills_plugin_already_gives_claude_agents_everything(self):
        self.fetch()
        os.makedirs(os.path.join(self.claude, "plugins"))
        with open(os.path.join(self.claude, "plugins", "installed_plugins.json"), "w") as fh:
            fh.write('{"version": 2, "plugins": {"mattpocock-skills@claude-plugins-official": []}}')
        self.init_team()
        self.assertEqual(self.orchestrator_add_dirs(), [])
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


class KitRefreshTest(KitCase):
    def setUp(self):
        super().setUp()
        os.environ["HORCHESTRA_KIT_AUTO"] = "1"
        self.addCleanup(os.environ.__setitem__, "HORCHESTRA_KIT_AUTO", "0")

    def test_first_session_downloads_it_before_starting(self):
        out = []
        team.refresh_kit({}, log=out.append)
        self.assertEqual(out, ["skills kit: up to date"])
        self.assertTrue(kit.names(self.state, "orchestrator"))

    def test_later_sessions_update_in_the_background_at_most_hourly(self):
        self.fetch()
        with mock.patch("subprocess.Popen") as popen:
            team.refresh_kit({})
            popen.assert_not_called()
            os.utime(os.path.join(kit.root(self.state), "fetched"), (0, 0))
            team.refresh_kit({})
            self.assertEqual(popen.call_args[0][0][-2:], ["kit", "update"])

    def test_off_for_the_space_means_no_fetch(self):
        out = []
        team.refresh_kit({"kit": False}, log=out.append)
        self.assertEqual(out, [])
        self.assertFalse(kit.has_source(self.state))
