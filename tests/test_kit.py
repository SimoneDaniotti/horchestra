import os
import shutil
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


class KitFetchTest(KitCase):
    def test_splits_skills_between_orchestrator_and_members_and_leaves_out_hidden_subagent_ones(self):
        self.assertEqual(self.fetch(), "skills kit: linked from " + self.copy)
        self.assertEqual(kit.names(self.state, "orchestrator"), list(kit.ORCHESTRATOR_SKILLS))
        self.assertEqual(kit.names(self.state, "member"), list(kit.MEMBER_SKILLS))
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

    def test_every_session_links_the_copy_without_downloading(self):
        out = []
        with mock.patch("subprocess.run") as run:
            team.refresh_kit({}, log=out.append)
            run.assert_not_called()
        self.assertEqual(out, [])
        self.assertTrue(kit.names(self.state, "orchestrator"))

    def test_off_for_the_space_means_no_links(self):
        out = []
        team.refresh_kit({"kit": False}, log=out.append)
        self.assertEqual(out, [])
        self.assertEqual(kit.names(self.state, "orchestrator"), [])
