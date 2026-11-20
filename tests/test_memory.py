import json
import os

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase, arg_after
import team


class MemoryCase(JourneyCase):
    def install_claude_mem(self):
        folder = os.path.join(self.claude, "plugins")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "installed_plugins.json"), "w") as fh:
            json.dump({"version": 2, "plugins": {team.MEMORY_PLUGIN: [{"scope": "user"}]}}, fh)

    def settings_of(self, launch):
        path = arg_after(launch["args"], "--settings")
        if path is None:
            return None
        with open(path) as fh:
            return json.load(fh)

    def orchestrator_settings(self):
        args = team.orchestrator_settings(team.Space(self.ws, self.team_file, self.team_data()), self.team_data())
        return self.settings_of({"args": args})

    def last_launch(self, pane):
        return self.herdr.launches_of(pane)[-1]


class InventoryHookTest(MemoryCase):
    def test_orchestrator_lists_its_skills_and_mcps_after_start_resume_and_compaction(self):
        import subprocess
        self.init_team()
        hooks = self.orchestrator_settings()["hooks"]["SessionStart"]
        self.assertEqual(hooks[0]["matcher"], "startup|resume|compact|clear")
        out = subprocess.run(hooks[0]["hooks"][0]["command"], shell=True, capture_output=True, text=True).stdout
        self.assertEqual(out, team.INVENTORY_NOTE + "\n")

    def test_members_do_not_get_it(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        hooks = (self.settings_of(self.last_launch(fe)) or {}).get("hooks", {})
        self.assertNotIn("SessionStart", hooks)


class MemoryChoiceTest(MemoryCase):
    def test_not_installed_changes_nothing(self):
        self.init_team()
        fe = self.hire("fe", "frontend")
        self.assertNotIn("enabledPlugins", self.settings_of(self.last_launch(fe)) or {})
        self.assertNotIn("enabledPlugins", self.orchestrator_settings())
        self.assertIn("not chosen yet", self.ok("memory"))
        self.assertIn("not installed", self.ok("memory"))

    def test_on_without_claude_mem_installed_shows_the_install_steps_and_saves_nothing(self):
        self.init_team()
        code, _, err = self.run_team("memory", "on")
        self.assertEqual(code, 1)
        self.assertIn("npx claude-mem install --ide claude-code --provider claude", err)
        self.assertIn("telemetry disable", err)
        self.assertNotIn("memory", self.team_data()["orchestrator"])

    def test_members_never_load_it_even_if_the_human_enabled_it_globally(self):
        self.install_claude_mem()
        self.init_team()
        fe = self.hire("fe", "frontend")
        self.assertEqual(self.settings_of(self.last_launch(fe))["enabledPlugins"], {team.MEMORY_PLUGIN: False})

    def test_on_restarts_the_orchestrator_with_it_and_keeps_the_conversation(self):
        self.install_claude_mem()
        self.init_team()
        out = self.ok("memory", "on")
        self.assertIn("on (saved in team.toml)", out)
        self.assertEqual(self.team_data()["orchestrator"]["memory"], "on")
        launch = self.last_launch(self.orch)
        self.assertEqual(arg_after(launch["args"], "--resume"), "sess-orch")
        self.assertEqual(self.settings_of(launch)["enabledPlugins"], {team.MEMORY_PLUGIN: True})
        self.assertIn("claude-mem memory for the orchestrator: on; installed", self.ok("memory"))

        self.ok("memory", "off")
        self.assertEqual(self.settings_of(self.last_launch(self.orch))["enabledPlugins"],
                         {team.MEMORY_PLUGIN: False})

    def test_choosing_off_first_needs_no_restart(self):
        self.install_claude_mem()
        self.init_team()
        before = len(self.herdr.launches_of(self.orch))
        self.ok("memory", "off")
        self.assertEqual(len(self.herdr.launches_of(self.orch)), before)
        self.assertEqual(self.team_data()["orchestrator"]["memory"], "off")

    def test_a_bad_value_in_team_toml_is_rejected(self):
        self.init_team()
        with open(self.team_file) as fh:
            text = fh.read()
        with open(self.team_file, "w") as fh:
            fh.write(text.replace("[orchestrator]\n", '[orchestrator]\nmemory = "maybe"\n'))
        code, _, err = self.run_team("status")
        self.assertEqual(code, 1)
        self.assertIn("memory must be one of on, off", err)


class MemoryQuestionTest(MemoryCase):
    def space(self):
        return team.Space(self.ws, self.team_file, self.team_data())

    def test_restart_and_reopen_notes_ask_until_the_human_answers(self):
        self.init_team()
        self.assertIn("ask them now", team.memory_note(self.space()))
        self.install_claude_mem()
        self.ok("memory", "off")
        self.assertEqual(team.memory_note(self.space()), "")

    def test_the_restart_note_carries_the_question(self):
        self.init_team()
        self.hire("fe", "frontend")
        self.herdr.simulate_restart()
        self.restore_until_done()
        notes = [p for p in self.herdr.prompts_to(self.orch) if p.startswith("[horchestra] Herdr restarted")]
        self.assertTrue(notes, self.herdr.prompts_to(self.orch))
        self.assertIn("horchestra-team memory on", notes[-1])

    def test_the_orchestrator_instructions_explain_the_question(self):
        with open(os.path.join(team.PLUGIN_ROOT, "agents", "orchestrator.md")) as fh:
            text = fh.read()
        self.assertIn("Run `horchestra-team memory`", text)
        self.assertIn("stay on this Mac", text)
        self.assertIn("do not run them yourself", text)

    def restore_until_done(self):
        for _ in range(200):
            self.restore()
            if any(p.startswith("[horchestra] Herdr restarted") for p in self.herdr.prompts_to(self.orch)):
                return
            self.clock.sleep(5)
