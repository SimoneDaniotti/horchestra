"""End-to-end journeys: real `team.main([...])` commands against a stateful fake Herdr.

Each test drives the plugin the way a human or an orchestrator would and
checks only observable results: the fake Herdr's state (panes, tabs, agent
names, tokens, launches, prompts), files on disk, and team.toml.
"""

import contextlib
import io
import glob
import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.fakeherdr import FakeClock, FakeHerdr
import herdr_client as hc
import team

HASHED_NAME = r"^{project}-[0-9a-f]{{4}}-{role}$"


def arg_after(args, flag):
    """The value following `flag` in an argv list (None when absent)."""
    return args[args.index(flag) + 1] if flag in args else None


class JourneyCase(unittest.TestCase):
    """A temp home, Claude config, state dir and git project, plus a fake Herdr
    with one space ("proj") whose first pane runs the orchestrator's Claude."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="horchestra-journey-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.mkdir("home")
        self.state = self.mkdir("state")
        self.claude = self.mkdir("claude")
        self.project = self.make_project("proj")

        card_first = mock.patch.object(team, "CARD_FIRST", False)  # one run per hire, except where the card is tested
        card_first.start()
        self.addCleanup(card_first.stop)
        env = mock.patch.dict(os.environ, {
            "HOME": self.home,
            "HORCHESTRA_STATE_DIR": self.state,
            "CLAUDE_CONFIG_DIR": self.claude,
            "HORCHESTRA_DETACHED": "1",  # never fork background helpers
        })
        env.start()
        self.addCleanup(env.stop)
        for key in ("HERDR_PLUGIN_ID", "HERDR_PLUGIN_CONTEXT_JSON", "HORCHESTRA_TEAM_FILE",
                    "AGENTMAP_TEAM_FILE", "AGENTMAP_STATE_DIR", "HERDR_SOCKET_PATH",
                    "HERDR_PANE_ID", "HERDR_WORKSPACE_ID", "HORCHESTRA_WIDTH", "AGENTMAP_WIDTH"):
            os.environ.pop(key, None)
        for name, value in (("STATE_DIR", self.state),
                            ("REGISTRY", os.path.join(self.state, "teams.json")),
                            ("TERMINALS", os.path.join(self.state, "terminals.json"))):
            patcher = mock.patch.object(team, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clock = FakeClock()
        patcher = mock.patch.object(team, "time", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

        # `install.py install` would have put the orchestrator session agent here.
        os.makedirs(os.path.join(self.claude, "agents"))
        shutil.copy(os.path.join(team.PLUGIN_ROOT, "agents", "orchestrator.md"),
                    os.path.join(self.claude, "agents", "horchestra-orchestrator.md"))

        self.herdr = FakeHerdr(claude_config_dir=self.claude).install(self)
        # Never read this machine's real processes: a fake pane id can match a
        # real one. A pane's command is the last launch there, or one a test set.
        self.commands = {}
        patcher = mock.patch.object(team, "agent_commands", self.fake_commands)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ws = self.herdr.add_workspace("proj", self.project)
        self.orch = self.herdr.add_agent(self.herdr.root_pane(self.ws), session="sess-orch")

        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.project)

    # ---- helpers ---------------------------------------------------------

    def fake_commands(self, pane_id):
        if pane_id in self.commands:
            return self.commands[pane_id]
        launches = self.herdr.launches_of(pane_id)
        return ["claude " + " ".join(launches[-1]["args"])] if launches else []

    def mkdir(self, *parts):
        path = os.path.join(self.tmp, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def make_project(self, *parts):
        path = self.mkdir(*parts)
        os.makedirs(os.path.join(path, ".git"), exist_ok=True)
        return path

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def run_team(self, *argv, pane=None, cwd=None):
        """Run `horchestra-team <argv>` as if typed in `pane` (default: orchestrator)."""
        pane = pane or self.orch
        info = self.herdr.pane(pane)
        os.environ["HERDR_PANE_ID"] = pane
        os.environ["HERDR_WORKSPACE_ID"] = info["workspace_id"] if info else self.ws
        if cwd:
            os.chdir(cwd)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = team.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, **kw):
        code, out, err = self.run_team(*argv, **kw)
        self.assertEqual(code, 0, f"`{' '.join(argv)}` failed:\n{out}\n{err}")
        return out

    def restore(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(team.main(["restore"]), 0)
        return out.getvalue()

    @property
    def team_file(self):
        return os.path.join(self.project, "team.toml")

    def team_data(self, path=None):
        return team.load(path or self.team_file)

    def member(self, role, path=None):
        return next(m for m in self.team_data(path)["member"] if m["role"] == role)

    def registry(self):
        try:
            with open(os.path.join(self.state, "teams.json")) as fh:
                return json.load(fh)
        except OSError:
            return []

    def pane_of(self, role, workspace=None):
        """The live pane labelled team:<role> in a workspace."""
        found = [p for p in self.herdr.panes_in(workspace or self.ws) if p["label"] == "team:" + role]
        self.assertEqual(len(found), 1, f"expected one pane for {role}: {found}")
        return found[0]

    def tab_label(self, tab_id):
        return self.herdr.tabs[tab_id]["label"]

    def make_profile(self, role, role_md="Build the UI with care."):
        folder = os.path.join(self.project, ".orchestra", "roles", role)
        self.write(os.path.join(folder, "ROLE.md"), role_md)
        self.write(os.path.join(folder, ".claude", "skills", f"{role}-skill", "SKILL.md"),
                   f"---\nname: {role}-skill\n---\nRole skill.\n")
        return folder

    def make_user_skill(self, name):
        self.write(os.path.join(self.claude, "skills", name, "SKILL.md"), f"---\nname: {name}\n---\n")

    def init_team(self):
        self.ok("init")

    def hire(self, role, task, *extra, **kw):
        self.ok("hire", role, "--task", task, *extra, **kw)
        return self.pane_of(role, kw.get("workspace"))["pane_id"]


class SetupJourneyTest(JourneyCase):
    def test_init_scan_adopt_status_builds_a_tagged_team_from_running_agents(self):
        stray_tab = self.herdr.add_tab(self.ws, "2")
        stray = self.herdr.add_agent(self.herdr.root_pane(stray_tab), session="sess-stray")

        out = self.ok("init")
        self.assertIn("you are the orchestrator", out)
        self.assertIn(self.team_file, self.registry())
        data = self.team_data()
        self.assertEqual(data["orchestrator"]["session"], "sess-orch")
        orch = self.herdr.pane(self.orch)
        self.assertEqual(orch["label"], "team:orchestrator")
        self.assertEqual(orch["tokens"][hc.TOKEN_ROLE], "orchestrator")
        self.assertRegex(self.herdr.agent_name_of(self.orch), HASHED_NAME.format(project="proj", role="orchestrator"))
        self.assertEqual(self.tab_label(orch["tab_id"]), "orchestrator")
        self.assertEqual(len(self.herdr.map_panes(self.ws)), 1, "init opens the agent map")

        out = self.ok("scan")
        self.assertIn(stray, out)
        self.assertNotIn(self.orch + " ", out)

        self.ok("adopt", stray, "--role", "research", "--task", "dig into the logs")
        member = self.member("research")
        self.assertEqual(member["session"], "sess-stray")
        self.assertTrue(member["adopted"])
        p = self.herdr.pane(stray)
        self.assertEqual(p["label"], "team:research")
        self.assertEqual(p["tokens"][hc.TOKEN_ROLE], "research")
        self.assertEqual(p["tokens"][hc.TOKEN_TASK], "dig into the logs")
        self.assertEqual(p["tokens"][hc.TOKEN_PROFILE], "no profile")
        self.assertEqual(p["tokens"][hc.TOKEN_PARENT], orch["terminal_id"])
        self.assertEqual(self.tab_label(stray_tab), "research")
        self.assertRegex(self.herdr.agent_name_of(stray), HASHED_NAME.format(project="proj", role="research"))
        self.assertEqual({m["tab_id"] for m in self.herdr.map_panes(self.ws)},
                         {orch["tab_id"], stray_tab}, "every team tab shows a map")
        self.assertEqual(self.herdr.launches, [], "adopting never restarts an agent")

        self.assertIn("no unmanaged agents", self.ok("scan"))
        status = self.ok("status")
        rows = {line.split()[0]: line for line in status.splitlines()[2:] if line.strip() and not line.startswith(" ")}
        self.assertIn("orchestrator", rows)
        self.assertIn(stray, rows["research"])
        self.assertIn("no profile", rows["research"])
        self.assertIn(self.herdr.agent_name_of(stray), rows["research"])


class HireJourneyTest(JourneyCase):
    def test_hire_starts_profile_member_in_own_tab_with_profile_flags_and_brief(self):
        folder = self.make_profile("fe")
        self.make_user_skill("frontend-design")
        self.make_user_skill("other-skill")
        self.init_team()

        fe = self.hire("fe", "build the login page", "--only-skill", "frontend-design")

        p = self.herdr.pane(fe)
        self.assertNotEqual(p["tab_id"], self.herdr.pane(self.orch)["tab_id"])
        self.assertEqual(self.tab_label(p["tab_id"]), "fe")
        self.assertEqual(p["agent"], "claude")
        self.assertEqual(p["tokens"][hc.TOKEN_ROLE], "fe")
        self.assertEqual(p["tokens"][hc.TOKEN_TASK], "build the login page")
        self.assertTrue(p["tokens"][hc.TOKEN_PROFILE].startswith("fe · 1 own skill"))
        self.assertRegex(self.herdr.agent_name_of(fe), HASHED_NAME.format(project="proj", role="fe"))

        (launch,) = self.herdr.launches_of(fe)
        args = launch["args"]
        self.assertEqual(launch["name"], self.herdr.agent_name_of(fe))
        self.assertEqual(arg_after(args, "--name"), "fe")
        self.assertEqual(arg_after(args, "--agent"), "horchestra-fe")
        self.assertEqual(arg_after(args, "--add-dir"), folder)
        with open(arg_after(args, "--settings")) as fh:
            settings = json.load(fh)
        self.assertIn("Skill(other-skill)", settings["permissions"]["deny"])
        self.assertNotIn("Skill(frontend-design)", settings["permissions"]["deny"])

        with open(os.path.join(self.project, ".claude", "agents", "horchestra-fe.md")) as fh:
            agent = fh.read()
        self.assertIn("You are the fe member", agent)
        self.assertIn(self.herdr.agent_name_of(self.orch), agent, "names the orchestrator agent")
        self.assertIn("horchestra-team report", agent)
        self.assertIn("horchestra-team message orchestrator", agent)
        self.assertIn("Build the UI with care.", agent)
        self.assertIn("Use ONLY these skills", agent)
        self.assertIn("`frontend-design`", agent)

        (brief,) = self.herdr.prompts_to(fe)
        self.assertIn("build the login page", brief)

        member = self.member("fe")
        self.assertEqual(member["session"], launch["session"])
        self.assertEqual(member["only_skills"], ["frontend-design"])
        self.assertTrue(member["profile_applied"])
        self.assertIn(p["tab_id"], {m["tab_id"] for m in self.herdr.map_panes(self.ws)})

    def test_hire_non_claude_member_gets_task_and_report_instructions_in_first_prompt(self):
        self.init_team()
        be = self.hire("be", "add the /login endpoint", "--kind", "codex")

        (launch,) = self.herdr.launches_of(be)
        self.assertEqual(launch["kind"], "codex")
        self.assertNotIn("--agent", launch["args"])
        (brief,) = self.herdr.prompts_to(be)
        self.assertIn("add the /login endpoint", brief)
        self.assertIn("horchestra-team report", brief)
        self.assertIn("horchestra-team message orchestrator", brief)
        self.assertEqual(self.member("be")["kind"], "codex")


class FireJourneyTest(JourneyCase):
    def test_fire_closes_only_the_members_verified_pane_and_refuses_orchestrator_or_strangers(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        be = self.hire("be", "backend")

        out = self.ok("fire", "fe")
        self.assertIn("fired fe", out)
        self.assertEqual(self.herdr.closed_panes(), [fe])
        self.assertEqual([m["role"] for m in self.team_data()["member"]], ["be"])
        self.assertIsNotNone(self.herdr.pane(be))
        self.assertIsNotNone(self.herdr.pane(self.orch))

        for role in ("orchestrator", "ghost"):
            code, _, err = self.run_team("fire", role)
            self.assertEqual(code, 1, role)
            self.assertIn("horchestra-team:", err)
        self.assertEqual(self.herdr.closed_panes(), [fe], "refused fires close nothing")
        self.assertEqual([m["role"] for m in self.team_data()["member"]], ["be"])

    def test_fire_leaves_a_label_only_lookalike_pane_open(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        # The human closes fe's pane; another agent's pane happens to carry its label.
        self.herdr._remove_pane(fe)
        tab = self.herdr.add_tab(self.ws, "misc")
        lookalike = self.herdr.add_agent(self.herdr.root_pane(tab), session="sess-someone-else")
        self.herdr.panes[lookalike]["label"] = "team:fe"

        out = self.ok("fire", "fe")
        self.assertIn("left pane", out)
        self.assertEqual(self.herdr.closed_panes(), [])
        self.assertIsNotNone(self.herdr.pane(lookalike))
        self.assertEqual(self.team_data()["member"], [])


class ReportMessageJourneyTest(JourneyCase):
    def test_report_sets_status_needs_you_notifies_and_message_reaches_the_orchestrator(self):
        self.init_team()
        fe = self.hire("fe", "frontend")

        self.ok("report", "tests 3/5 passing", pane=fe)
        tokens = self.herdr.pane(fe)["tokens"]
        self.assertEqual(tokens[hc.TOKEN_STATUS], "tests 3/5 passing")
        self.assertNotIn(hc.TOKEN_NEEDS, tokens)

        self.ok("report", "--needs-you", "Postgres or SQLite?", pane=fe)
        tokens = self.herdr.pane(fe)["tokens"]
        self.assertEqual(tokens[hc.TOKEN_STATUS], "Postgres or SQLite?")
        self.assertEqual(tokens[hc.TOKEN_NEEDS], "1")
        self.assertEqual(self.herdr.notifications,
                         [{"title": "fe needs you", "body": "Postgres or SQLite?", "sound": "request"}])
        self.assertIn("NEEDS YOU: Postgres or SQLite?", self.ok("status"))

        self.ok("report", "x" * 200, pane=fe)
        tokens = self.herdr.pane(fe)["tokens"]
        self.assertEqual(tokens[hc.TOKEN_STATUS], "x" * 80)
        self.assertNotIn(hc.TOKEN_NEEDS, tokens, "a plain report clears needs-you")

        self.ok("message", "orchestrator", "login", "page", "done", pane=fe)
        self.assertEqual(self.herdr.prompts_to(self.orch)[-1], "[horchestra] message from fe: login page done")
        self.ok("message", "fe", "please add tests")
        self.assertEqual(self.herdr.prompts_to(fe)[-1],
                         "[horchestra] message from orchestrator: please add tests")
        code, _, err = self.run_team("message", "fe", "talking to myself", pane=fe)
        self.assertEqual(code, 1)
        self.assertIn("that is you", err)

    def test_reports_and_messages_leave_a_signal_the_map_animates(self):
        self.init_team()
        fe = self.hire("fe", "frontend")

        def signal(pane):
            return hc.parse_signal(self.herdr.pane(pane)["tokens"].get(hc.TOKEN_SIGNAL))

        self.ok("report", "tests 3/5 passing", pane=fe)
        self.assertEqual(signal(fe)[:2], ("report", None))  # None: toward its parent
        self.ok("report", "--needs-you", "Postgres or SQLite?", pane=fe)
        self.assertEqual(signal(fe)[:2], ("needs", None))
        self.ok("message", "orchestrator", "login", "done", pane=fe)
        self.assertEqual(signal(fe)[:2], ("msg", self.orch))
        self.ok("message", "fe", "please add tests")
        self.assertEqual(signal(self.orch)[:2], ("msg", fe))
        self.ok("report", "--clear", pane=fe)
        self.assertEqual(signal(fe)[:2], ("msg", self.orch), "clearing the status sends nothing")


class RespawnJourneyTest(JourneyCase):
    def test_respawn_keeps_the_conversation_applies_profile_and_waits_for_idle(self):
        folder = self.make_profile("fe")
        self.init_team()
        fe = self.hire("fe", "frontend")
        name = self.herdr.agent_name_of(fe)
        session = self.member("fe")["session"]

        self.herdr.set_status(fe, "working")
        code, _, err = self.run_team("respawn", "fe")
        self.assertEqual(code, 1)
        self.assertIn("working", err)
        self.assertEqual(len(self.herdr.launches_of(fe)), 1, "a working member is not restarted")
        self.assertEqual(self.herdr.sent_keys, [])

        self.ok("respawn", "fe", "--force")
        launch = self.herdr.launches_of(fe)[-1]
        self.assertEqual(len(self.herdr.launches_of(fe)), 2)
        self.assertEqual(self.herdr.sent_keys, [(fe, ["ctrl+c", "ctrl+c"])])
        args = launch["args"]
        self.assertEqual(args[:4], ["--resume", session, "--system-prompt-snapshot", "off"])
        self.assertEqual(arg_after(args, "--agent"), "horchestra-fe")
        self.assertEqual(arg_after(args, "--name"), "fe")
        self.assertEqual(arg_after(args, "--add-dir"), folder)
        self.assertIn("--settings", args)
        p = self.herdr.pane(fe)
        self.assertEqual(p["agent_session"]["value"], session)
        self.assertEqual(self.herdr.agent_name_of(fe), name)
        self.assertEqual(self.member("fe")["session"], session)
        self.assertEqual(p["tokens"][hc.TOKEN_ROLE], "fe")


class RestartJourneyTest(JourneyCase):
    def build_team(self):
        self.make_profile("fe")
        self.init_team()
        fe = self.hire("fe", "frontend")
        be = self.hire("be", "backend")
        return fe, be

    def test_restart_restores_names_tags_profiles_maps_and_briefs_the_orchestrator(self):
        fe, be = self.build_team()
        names = {pid: self.herdr.agent_name_of(pid) for pid in (self.orch, fe, be)}
        sessions = {pid: self.herdr.pane(pid)["agent_session"]["value"] for pid in (self.orch, fe, be)}
        old_maps = [m["pane_id"] for m in self.herdr.map_panes(self.ws)]
        self.assertEqual(len(old_maps), 3)

        self.herdr.simulate_restart()
        self.assertTrue(all(self.herdr.agent_name_of(pid) is None for pid in names))
        self.assertEqual(self.herdr.map_panes(self.ws), [])

        log = self.restore()
        self.assertIn("restored", log)
        for pid, name in names.items():
            self.assertEqual(self.herdr.agent_name_of(pid), name, f"{pid} gets its name back")
            self.assertEqual(self.herdr.pane(pid)["agent_session"]["value"], sessions[pid])
        for role, pid in (("orchestrator", self.orch), ("fe", fe), ("be", be)):
            p = self.herdr.pane(pid)
            self.assertEqual(p["label"], "team:" + role)
            self.assertEqual(p["tokens"][hc.TOKEN_ROLE], role)
        self.assertEqual(self.herdr.pane(fe)["tokens"][hc.TOKEN_TASK], "frontend")

        # Herdr's plain resume dropped the profile flags; restore re-applied them.
        fe_launches = self.herdr.launches_of(fe)
        self.assertEqual([launch["plain_resume"] for launch in fe_launches], [False, True, False])
        args = fe_launches[-1]["args"]
        self.assertEqual(args[:4], ["--resume", sessions[fe], "--system-prompt-snapshot", "off"])
        self.assertEqual(arg_after(args, "--agent"), "horchestra-fe")
        self.assertIn("--add-dir", args)
        self.assertEqual(arg_after(self.herdr.launches_of(be)[-1]["args"], "--agent"), "horchestra-be")
        orch_args = self.herdr.launches_of(self.orch)[-1]["args"]
        self.assertEqual(orch_args[:2], ["--resume", sessions[self.orch]])
        self.assertEqual(arg_after(orch_args, "--agent"), "horchestra-orchestrator")

        notes = [t for t in self.herdr.prompts_to(self.orch) if t.startswith("[horchestra] Herdr restarted")]
        self.assertEqual(len(notes), 1)
        self.assertIn("Role profiles were re-applied to: fe, be", notes[0])
        self.assertTrue(any(p["wait"] for p in self.herdr.prompts if p["pane_id"] == self.orch))

        for pid in old_maps:
            self.assertIsNone(self.herdr.pane(pid), "dead map shells are closed")
        team_tabs = {self.herdr.pane(pid)["tab_id"] for pid in names}
        self.assertEqual({m["tab_id"] for m in self.herdr.map_panes(self.ws)}, team_tabs)
        self.assertEqual(len(self.herdr.map_panes(self.ws)), 3)

    def test_restart_resumes_a_member_herdr_did_not_from_team_toml(self):
        fe, be = self.build_team()
        session = self.member("be")["session"]
        self.herdr.simulate_restart(not_resumed=[be])

        log = self.restore()
        self.assertIn("resuming be's conversation", log)
        p = self.herdr.pane(be)
        self.assertEqual((p["agent"], p["agent_session"]["value"]), ("claude", session), "same conversation")
        args = self.herdr.launches_of(be)[-1]["args"]
        self.assertEqual(args[:4], ["--resume", session, "--system-prompt-snapshot", "off"])
        self.assertEqual(arg_after(args, "--agent"), "horchestra-be", "with its profile")
        self.assertEqual(len(self.herdr.launches_of(be)), 2, "hire, then this resume: never twice")
        notes = [t for t in self.herdr.prompts_to(self.orch) if t.startswith("[horchestra] Herdr restarted")]
        self.assertEqual(len(notes), 1)
        self.assertIn("Resumed from team.toml (Herdr had not): be", notes[0])
        self.assertNotIn("did not resume", notes[0])

    def test_a_member_whose_conversation_is_gone_is_reported_not_started(self):
        fe, be = self.build_team()
        session = self.member("be")["session"]
        for path in glob.glob(os.path.join(self.claude, "projects", "*", session + ".jsonl")):
            os.remove(path)
        self.herdr.simulate_restart(not_resumed=[be])

        log = self.restore()
        self.assertIn("not resumed: be", log)
        self.assertIsNone(self.herdr.pane(be)["agent"], "nothing to resume: never a fresh member")
        self.assertEqual(len(self.herdr.launches_of(be)), 1)
        notes = [t for t in self.herdr.prompts_to(self.orch) if t.startswith("[horchestra] Herdr restarted")]
        self.assertIn("did not resume", notes[0])
        self.assertEqual(self.member("be")["session"], session, "kept for reopen")


class ResumeFromRecordTest(JourneyCase):
    """After a restart in which Herdr resumed little or nothing of a team."""

    def starts_in(self, pane_id, since=None):
        """`agent start` calls aimed at `pane_id` after call number `since` (default: the restart)."""
        calls = self.herdr.calls[self.restarted_at if since is None else since:]
        return [c for c in calls if list(c[:2]) == ["agent", "start"] and pane_id in c]

    def restore(self):
        self.restarted_at = len(self.herdr.calls)
        return super().restore()

    def build_team(self):
        self.make_profile("fe")
        self.init_team()
        return self.hire("fe", "frontend"), self.hire("be", "backend")

    def test_a_team_herdr_resumed_nothing_of_comes_back_whole_with_its_conversations(self):
        fe, be = self.build_team()
        sessions = {pid: self.herdr.pane(pid)["agent_session"]["value"] for pid in (self.orch, fe, be)}
        self.herdr.simulate_restart(resume=False)
        log = self.restore()
        for pid, session in sessions.items():
            p = self.herdr.pane(pid)
            self.assertEqual((p["agent"], p["agent_session"]["value"]), ("claude", session), pid)
        orch_args = self.herdr.launches_of(self.orch)[-1]["args"]
        self.assertEqual(orch_args[:2], ["--resume", sessions[self.orch]], "not a blank orchestrator")
        self.assertNotIn("starting a fresh one", log)
        notes = [t for t in self.herdr.prompts_to(self.orch) if t.startswith("[horchestra] Herdr restarted")]
        self.assertEqual(len(notes), 1)
        self.assertIn("Resumed from team.toml (Herdr had not): orchestrator, fe, be", notes[0])
        self.assertEqual(len(self.herdr.map_panes(self.ws)), 3, "maps come back too")

    def test_an_orchestrator_without_a_saved_conversation_starts_fresh(self):
        self.build_team()
        session = self.team_data()["orchestrator"]["session"]
        for path in glob.glob(os.path.join(self.claude, "projects", "*", session + ".jsonl")):
            os.remove(path)
        self.herdr.simulate_restart(not_resumed=[self.orch])
        log = self.restore()
        self.assertIn("no saved conversation); starting a fresh one", log)
        self.assertNotIn("--resume", self.herdr.launches_of(self.orch)[-1]["args"])

    def test_a_conversation_already_running_elsewhere_is_not_started_again(self):
        fe, be = self.build_team()
        session = self.member("be")["session"]
        self.herdr.simulate_restart(not_resumed=[be])
        elsewhere = self.herdr.add_workspace("copy", self.home)  # e.g. resumed by hand in another space
        self.herdr.add_agent(self.herdr.root_pane(elsewhere), session=session)
        self.restore()
        self.assertIsNone(self.herdr.pane(be)["agent"])
        self.assertEqual(self.starts_in(be), [], "never a second copy of the conversation")

    def test_a_busy_pane_is_never_used(self):
        fe, be = self.build_team()
        self.herdr.simulate_restart(not_resumed=[be])
        self.herdr.panes[be]["process"] = "vim"
        log = self.restore()
        self.assertIn("not resumed: be", log)
        self.assertIsNone(self.herdr.pane(be)["agent"])
        self.assertEqual(self.starts_in(be), [], "nothing is typed into a pane running something else")

    def test_a_trust_question_is_announced_with_the_folder(self):
        fe, be = self.build_team()
        self.herdr.simulate_restart(not_resumed=[be])
        self.herdr.set_screen(be, "Quick safety check: Is this a project you created or one you trust?\n"
                                  "  1. Yes, I trust this folder\n  2. No, exit")
        self.herdr.inject_error(("agent", "start"), "agent_not_ready", "waiting on the user")
        self.restore()
        asks = [n for n in self.herdr.notifications if n["title"] == "Horchestra: your answer is needed"]
        self.assertEqual(len(asks), 1)
        self.assertIn(f"Claude asks whether to trust {self.project}: answer in pane {be}", asks[0]["body"])


class MovedProjectTest(JourneyCase):
    def test_a_team_registered_through_a_symlink_is_followed_to_its_real_folder(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        link = os.path.join(self.tmp, "old-place")
        os.symlink(self.project, link)
        linked = os.path.join(link, "team.toml")
        with open(os.path.join(self.state, "teams.json"), "w") as fh:
            json.dump([linked], fh)
        with open(os.path.join(self.state, "terminals.json"), "w") as fh:
            json.dump({linked: {"orchestrator": "term-old"}}, fh)

        log = self.restore()
        self.assertIn("the project moved here from", log)
        self.assertIn("Claude Code will ask once whether to trust", log)
        self.assertEqual(self.registry(), [self.team_file])
        with open(os.path.join(self.state, "terminals.json")) as fh:
            self.assertIn(self.team_file, json.load(fh))

    def test_the_idle_task_notice_works_for_a_team_registered_through_a_symlink(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        link = os.path.join(self.tmp, "old-place")
        os.symlink(self.project, link)
        with open(os.path.join(self.state, "teams.json"), "w") as fh:
            json.dump([os.path.join(link, "team.toml")], fh)
        event = {"data": {"pane_id": fe, "agent_status": "idle"}}
        with mock.patch.dict(os.environ, {"HERDR_PLUGIN_EVENT_JSON": json.dumps(event)}):
            self.ok("hook-status", pane=fe)
        self.assertTrue(any("went idle with open task" in t for t in self.herdr.prompts_to(self.orch)))

    def test_registering_and_forgetting_use_the_real_path(self):
        link = os.path.join(self.tmp, "old-place")
        os.symlink(self.project, link)
        team.register(os.path.join(link, "team.toml"))
        self.assertEqual(self.registry(), [self.team_file])
        self.assertEqual(team.unregister([os.path.join(link, "team.toml")]), [self.team_file])
        self.assertEqual(self.registry(), [])


class ReopenJourneyTest(JourneyCase):
    def test_reopen_recreates_the_space_resuming_every_agent_in_team_order(self):
        self.init_team()
        self.hire("fe", "frontend")
        self.hire("be", "backend")
        sessions = {"orchestrator": self.team_data()["orchestrator"]["session"],
                    "fe": self.member("fe")["session"], "be": self.member("be")["session"]}
        other = self.herdr.add_workspace("scratch", self.home)
        caller = self.herdr.root_pane(other)

        code, _, err = self.run_team("reopen", pane=caller)
        self.assertEqual(code, 1, "reopen refuses while the team is still open")
        self.assertIn("still has panes", err)
        self.assertEqual(len(self.herdr.workspaces), 2)

        self.herdr.close_workspace(self.ws)
        before = len(self.herdr.launches)
        out = self.ok("reopen", pane=caller)
        self.assertIn("resumed 3, fresh 0, failed 0", out)

        (new_ws,) = [w for w in self.herdr.workspaces if w not in (self.ws, other)]
        self.assertEqual(self.herdr.workspaces[new_ws]["label"], "proj")
        self.assertEqual([t["label"] for t in self.herdr.tabs_in(new_ws)], ["orchestrator", "fe", "be"])
        for role, session in sessions.items():
            p = self.pane_of(role, new_ws)
            self.assertEqual(p["agent_session"]["value"], session)
            (launch,) = self.herdr.launches_of(p["pane_id"])
            self.assertEqual(launch["args"][:4], ["--resume", session, "--system-prompt-snapshot", "off"])
            self.assertEqual(p["tokens"][hc.TOKEN_ROLE], role)
        self.assertEqual(len(self.herdr.launches) - before, 3, "each agent started exactly once")
        self.assertEqual(arg_after(self.herdr.launches_of(self.pane_of("fe", new_ws)["pane_id"])[0]["args"],
                                   "--agent"), "horchestra-fe")
        self.assertEqual({m["tab_id"] for m in self.herdr.map_panes(new_ws)},
                         {t["tab_id"] for t in self.herdr.tabs_in(new_ws)})
        orch = self.pane_of("orchestrator", new_ws)["pane_id"]
        self.assertTrue(self.herdr.prompts_to(orch)[-1].startswith("[horchestra] This space was reopened"))
        self.assertIn("Resumed with their conversations: orchestrator, fe, be", self.herdr.prompts_to(orch)[-1])


class NamingJourneyTest(JourneyCase):
    def test_two_projects_with_the_same_folder_name_can_both_hire_the_same_role(self):
        proj_a = self.make_project("a", "api")
        proj_b = self.make_project("b", "api")
        ws_a = self.herdr.add_workspace("api", proj_a)
        ws_b = self.herdr.add_workspace("api", proj_b)
        orch_a = self.herdr.add_agent(self.herdr.root_pane(ws_a))
        orch_b = self.herdr.add_agent(self.herdr.root_pane(ws_b))

        self.ok("init", pane=orch_a, cwd=proj_a)
        self.ok("hire", "fe", "--task", "frontend A", pane=orch_a, cwd=proj_a)
        self.ok("init", pane=orch_b, cwd=proj_b)
        self.ok("hire", "fe", "--task", "frontend B", pane=orch_b, cwd=proj_b)

        fe_a, fe_b = self.pane_of("fe", ws_a)["pane_id"], self.pane_of("fe", ws_b)["pane_id"]
        names = [self.herdr.agent_name_of(p) for p in (orch_a, orch_b, fe_a, fe_b)]
        self.assertEqual(len(set(names)), 4, names)
        for name in names[2:]:
            self.assertRegex(name, HASHED_NAME.format(project="api", role="fe"))
        self.assertEqual(self.member("fe", os.path.join(proj_a, "team.toml"))["task"], "frontend A")
        self.assertEqual(self.member("fe", os.path.join(proj_b, "team.toml"))["task"], "frontend B")

    def test_existing_team_with_plain_agent_names_keeps_them(self):
        fe_tab = self.herdr.add_tab(self.ws, "fe")
        fe = self.herdr.add_agent(self.herdr.root_pane(fe_tab), session="sess-fe", name="proj-fe")
        self.herdr.panes[self.orch]["name"] = "proj-orchestrator"
        self.herdr.panes[self.orch]["label"] = "team:orchestrator"
        self.herdr.panes[fe]["label"] = "team:fe"
        self.write(self.team_file,
                   'default_kind = "claude"\n\n[orchestrator]\nkind = "claude"\nsession = "sess-orch"\n\n'
                   '[[member]]\nrole = "fe"\nkind = "claude"\ntask = "frontend"\nsession = "sess-fe"\n')

        out = self.ok("status")
        self.assertIn("proj-fe ", out)
        self.assertEqual(self.herdr.agent_name_of(fe), "proj-fe")
        self.assertEqual(self.herdr.agent_name_of(self.orch), "proj-orchestrator")
        self.assertEqual(self.herdr.calls_of("agent", "rename"), [])

        self.ok("respawn", "fe")
        self.assertEqual(self.herdr.launches_of(fe)[-1]["name"], "proj-fe")
        self.assertEqual(self.herdr.agent_name_of(fe), "proj-fe", "respawn keeps the plain name")
        self.assertEqual(self.herdr.pane(fe)["agent_session"]["value"], "sess-fe")


class RestoreRobustnessTest(JourneyCase):
    """What went wrong in a real restart, replayed: no agent may be left stopped."""

    def build_team(self):
        self.make_profile("fe")
        self.init_team()
        return self.hire("fe", "frontend"), self.hire("be", "backend")

    def test_a_name_left_on_the_emptied_pane_moves_the_agent_to_a_fresh_pane(self):
        fe, be = self.build_team()
        orch_session = self.herdr.pane(self.orch)["agent_session"]["value"]
        orch_name = self.herdr.agent_name_of(self.orch)
        orch_tab = self.herdr.pane(self.orch)["tab_id"]
        self.herdr.simulate_restart(keep_names=True)
        self.herdr.sticky_names = {self.orch}  # Herdr keeps the name after the agent exits

        log = self.restore()
        self.assertIn("moving orchestrator to a fresh pane", log)
        self.assertIsNone(self.herdr.pane(self.orch), "the dead pane is closed")
        new = self.pane_of("orchestrator")
        self.assertEqual(new["tab_id"], orch_tab)
        self.assertEqual(new["agent"], "claude")
        self.assertEqual(new["agent_session"]["value"], orch_session, "same conversation")
        self.assertEqual(self.herdr.agent_name_of(new["pane_id"]), orch_name)
        self.assertEqual(self.member_session("orchestrator"), orch_session)
        notes = [t for t in self.herdr.prompts_to(new["pane_id"]) if t.startswith("[horchestra] Herdr restarted")]
        self.assertEqual(len(notes), 1, "the orchestrator in its new pane is briefed")

    def test_respawn_by_hand_survives_a_stuck_name_too(self):
        fe, _ = self.build_team()
        session = self.herdr.pane(fe)["agent_session"]["value"]
        self.herdr.sticky_names = {fe}
        self.ok("respawn", "fe")
        new = self.pane_of("fe")
        self.assertNotEqual(new["pane_id"], fe)
        self.assertEqual((new["agent"], new["agent_session"]["value"]), ("claude", session))
        self.assertEqual(arg_after(self.herdr.launches_of(new["pane_id"])[-1]["args"], "--agent"), "horchestra-fe")

    def test_a_pane_id_that_goes_stale_during_startup_is_retried(self):
        fe, be = self.build_team()
        self.herdr.simulate_restart()
        self.herdr.inject_error(("pane", "send-keys"), "pane_not_found", "pane not found")
        log = self.restore()
        self.assertIn("retrying", log)
        self.assertNotIn("could not re-apply", log)
        for pid in (fe, be):
            self.assertFalse(self.herdr.launches_of(pid)[-1]["plain_resume"], "profile re-applied")

    def test_restore_waits_for_the_team_to_settle_before_restarting_anyone(self):
        fe, be = self.build_team()
        self.herdr.simulate_restart()
        start = self.clock.now
        restarted_at = []
        real = team.respawn
        with mock.patch.object(team, "respawn",
                               lambda *a, **k: (restarted_at.append(self.clock.now), real(*a, **k))[1]):
            self.restore()
        self.assertTrue(restarted_at)
        # Herdr needs several seconds to finish its own resumes after startup.
        self.assertGreaterEqual(restarted_at[0] - start, 10)

    def test_names_survive_a_restart_that_drops_them(self):
        fe_tab = self.herdr.add_tab(self.ws, "fe")
        fe = self.herdr.add_agent(self.herdr.root_pane(fe_tab), session="sess-fe", name="proj-fe")
        self.herdr.panes[self.orch]["name"] = "proj-orchestrator"
        self.herdr.panes[self.orch]["label"] = "team:orchestrator"
        self.herdr.panes[fe]["label"] = "team:fe"
        self.write(self.team_file,
                   'default_kind = "claude"\n\n[orchestrator]\nkind = "claude"\nsession = "sess-orch"\n\n'
                   '[[member]]\nrole = "fe"\nkind = "claude"\ntask = "frontend"\nsession = "sess-fe"\n')
        self.ok("init")  # registers the team; sync records the names it finds
        self.assertEqual(self.member("fe")["agent_name"], "proj-fe")
        self.herdr.simulate_restart()  # names dropped
        self.restore()
        self.assertEqual(self.herdr.agent_name_of(fe), "proj-fe", "not renamed to the hashed form")
        self.assertEqual(self.herdr.agent_name_of(self.orch), "proj-orchestrator")

    def member_session(self, role):
        data = self.team_data()
        return (data["orchestrator"] if role == "orchestrator" else self.member(role)).get("session")


class ForgetJourneyTest(JourneyCase):
    def test_forget_sticks_when_members_later_run_status_and_message(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        self.assertIn(self.team_file, self.registry())

        self.assertIn("forgot", self.ok("forget"))
        self.assertNotIn(self.team_file, self.registry())

        self.ok("status")
        self.ok("message", "orchestrator", "still", "here", pane=fe)
        self.ok("report", "working on it", pane=fe)
        self.ok("sync")
        self.assertNotIn(self.team_file, self.registry())
        self.assertEqual(self.herdr.prompts_to(self.orch)[-1], "[horchestra] message from fe: still here")
        self.assertTrue(os.path.isfile(self.team_file), "forget keeps team.toml")

        # Nothing registered: a restart restores nothing.
        self.herdr.simulate_restart()
        self.restore()
        self.assertIsNone(self.herdr.agent_name_of(fe))
        self.assertEqual(self.herdr.prompts_to(self.orch)[-1], "[horchestra] message from fe: still here")


if __name__ == "__main__":
    unittest.main()


class UnresumableKindTest(JourneyCase):
    """Starting an agent Herdr cannot bring back after a restart says so, and how to fix it."""

    def test_an_antigravity_member_without_herdrs_integration_gets_a_warning(self):
        self.init_team()
        self.herdr.integrations["antigravity-cli"] = "not installed"
        out = self.ok("hire", "check", "--task", "verify", "--kind", "agy")
        self.assertIn("WARNING", out)
        self.assertIn("herdr integration install antigravity-cli", out)

    def test_no_warning_when_the_integration_is_current(self):
        self.init_team()
        out = self.ok("hire", "check", "--task", "verify", "--kind", "agy")
        self.assertNotIn("WARNING", out)

    def test_an_unreadable_status_is_not_a_warning(self):
        self.init_team()
        self.herdr.inject_error(("integration", "status"), "timeout")
        out = self.ok("hire", "check", "--task", "verify", "--kind", "agy")
        self.assertNotIn("WARNING", out)


class KeptConversationTest(JourneyCase):
    """An agent that is not running is started with its recorded conversation, never a new one."""

    def build_team(self):
        self.make_profile("fe")
        self.init_team()
        return self.hire("fe", "frontend")

    def test_a_member_whose_restart_failed_comes_back_with_its_conversation(self):
        fe = self.build_team()
        session = self.member("fe")["session"]
        for _ in range(2):  # with its profile, then without
            self.herdr.inject_error(("agent", "start"), "timeout", "claude did not start")
        code, _, err = self.run_team("respawn", "fe")
        self.assertEqual(code, 1)
        self.assertIn("could not start", err)

        out = self.ok("sync")
        self.assertIn("resuming fe's conversation", out)
        p = self.herdr.pane(fe)
        self.assertEqual((p["agent"], p["agent_session"]["value"]), ("claude", session), "same conversation")
        args = self.herdr.launches_of(fe)[-1]["args"]
        self.assertEqual(args[:2], ["--resume", session])
        self.assertEqual(arg_after(args, "--agent"), "horchestra-fe", "with its profile")
        self.assertEqual(self.member("fe")["session"], session, "team.toml still points at it")
        self.assertEqual([t for t in self.herdr.prompts_to(fe) if t.startswith("Your brief")][1:], [],
                         "its brief is in the conversation already")

    def test_a_member_cleared_before_a_restart_is_still_this_teams(self):
        fe = self.build_team()
        hc.call("agent", "prompt", self.herdr.agent_name_of(fe), "/clear")
        cleared = self.herdr.pane(fe)["agent_session"]["value"]
        self.assertNotEqual(self.member("fe")["session"], cleared, "nothing told Horchestra yet")
        self.herdr.simulate_restart()

        log = self.restore()
        self.assertNotIn("could not re-apply", log)
        self.assertEqual(self.member("fe")["session"], cleared, "team.toml follows the cleared conversation")
        p = self.herdr.pane(fe)
        self.assertEqual(p["tokens"].get(hc.TOKEN_ROLE), "fe", "and the map shows it in the team")
        self.assertEqual(arg_after(self.herdr.launches_of(fe)[-1]["args"], "--agent"), "horchestra-fe")

    def test_one_sync_records_a_cleared_members_conversation(self):
        fe = self.build_team()
        hc.call("agent", "prompt", self.herdr.agent_name_of(fe), "/clear")
        self.herdr.simulate_restart()
        self.ok("sync")
        self.assertEqual(self.member("fe")["session"], self.herdr.pane(fe)["agent_session"]["value"])

    def test_a_pane_that_only_shares_the_label_is_still_left_alone(self):
        fe = self.build_team()
        recorded = self.member("fe")["session"]
        self.herdr.panes[fe]["session"] = "someone-elses-conversation"
        self.herdr.simulate_restart()
        self.restore()
        self.assertEqual(self.member("fe")["session"], recorded)

    def test_a_failed_restart_leaves_the_member_running_when_it_can(self):
        fe = self.build_team()
        session = self.member("fe")["session"]
        self.herdr.inject_error(("agent", "start"), "timeout", "unknown option")
        code, _, err = self.run_team("respawn", "fe")
        self.assertEqual(code, 1)
        self.assertIn("runs without its current profile", err)
        p = self.herdr.pane(fe)
        self.assertEqual((p["agent"], p["agent_session"]["value"]), ("claude", session))
        self.assertEqual(self.herdr.launches_of(fe)[-1]["args"], ["--resume", session])
        self.assertTrue(self.member("fe")["profile_applied"], "so the next Herdr restart tries again")

    def test_a_member_with_limits_is_never_restarted_without_them(self):
        fe = self.build_team()
        data = self.team_data()
        next(m for m in data["member"] if m["role"] == "fe")["writes"] = ["src/**"]
        team.save(self.team_file, data)
        self.ok("respawn", "fe")
        launches = len(self.herdr.launches_of(fe))
        self.herdr.inject_error(("agent", "start"), "timeout", "unknown option")
        code, _, err = self.run_team("respawn", "fe")
        self.assertEqual(code, 1)
        self.assertIsNone(self.herdr.pane(fe)["agent"], "stopped, not running unlimited")
        self.assertEqual(len(self.herdr.launches_of(fe)), launches)
        self.assertIn("horchestra-team sync", err)

    def test_up_resumes_an_orchestrator_that_quit(self):
        self.build_team()
        session = self.team_data()["orchestrator"]["session"]
        self.herdr._exit_agent(self.herdr.panes[self.orch])
        self.ok("up", "--no-map")
        p = self.herdr.pane(self.orch)
        self.assertEqual((p["agent"], p["agent_session"]["value"]), ("claude", session), "same conversation")
        self.assertEqual(self.team_data()["orchestrator"]["session"], session)

    def restart_note(self, failures):
        fe = self.build_team()
        self.herdr.simulate_restart()
        for _ in range(failures):
            self.herdr.inject_error(("agent", "start"), "timeout", "unknown option")
        self.restore()
        note = [t for t in self.herdr.prompts_to(self.orch) if t.startswith("[horchestra] Herdr restarted")][0]
        return fe, note

    def test_after_a_herdr_restart_the_orchestrator_hears_which_members_are_down(self):
        fe, note = self.restart_note(failures=2)
        self.assertIsNone(self.herdr.pane(fe)["agent"])
        self.assertIn("Not running, because their restart failed: fe", note)
        self.assertNotIn("Could not re-apply", note)

    def test_and_which_only_run_without_their_profile(self):
        fe, note = self.restart_note(failures=1)
        self.assertEqual(self.herdr.pane(fe)["agent"], "claude")
        self.assertIn("Could not re-apply role profiles to: fe", note)
        self.assertNotIn("Not running", note)
