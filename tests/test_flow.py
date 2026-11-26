import os

from tests import helpers  # noqa: F401
from tests.test_journeys import JourneyCase
import tasks
import team


class FlowTest(JourneyCase):
    def test_asks_about_repo_setup_once_and_remembers_a_no(self):
        self.init_team()
        self.assertIn("repo setup: not done -> ask the human", self.ok("flow"))
        self.assertIn("declined", self.ok("flow", "setup-declined"))
        self.assertEqual(self.team_data()["orchestrator"]["repo_setup"], "declined")
        self.assertIn("do not ask again", self.ok("flow"))
        self.assertIn("not done -> ask", self.ok("flow", "setup-ask"))

    def test_a_set_up_repo_is_not_asked_about(self):
        self.init_team()
        os.makedirs(os.path.join(self.project, "docs", "agents"))
        open(os.path.join(self.project, team.SETUP_DOC), "w").close()
        self.assertIn("repo setup: done", self.ok("flow"))

    def test_without_cycles_offers_retro_after_enough_done_tasks(self):
        self.init_team()
        with open(self.team_file) as fh:
            text = fh.read()
        with open(self.team_file, "w") as fh:
            fh.write("cycles = false\n" + text)
        for i in range(team.RETRO_AFTER):
            task = tasks.add(self.project, "fe", f"t{i}", now=1000 + i)
            tasks.close(self.project, task["id"], "done", now=2000 + i)
        self.assertIn(f"retro: {team.RETRO_AFTER} tasks done and no retro yet -> offer /retro", self.ok("flow"))
        out = self.ok("flow", "retro-done")
        self.assertIn("retro: 0 tasks done since the last retro", out)
        self.assertNotIn("offer /retro", out)

    def test_names_the_tutor(self):
        self.init_team()
        self.assertIn("tutor: none", self.ok("flow"))
        self.hire("tutor", "teach the human")
        self.assertIn("tutor: tutor (offer /teach there", self.ok("flow"))


class SlashTest(JourneyCase):
    def test_types_the_skill_into_its_own_pane_and_records_the_retro(self):
        self.init_team()
        out = self.ok("slash", "retro")
        self.assertIn("when its current turn ends", out)
        self.assertEqual(self.herdr.prompts_to(self.orch)[-1], "/retro")
        self.assertIn("last_retro", self.team_data()["orchestrator"])

    def test_teach_goes_to_the_tutor_with_its_topic(self):
        self.init_team()
        tutor = self.hire("tutor", "teach the human")
        self.ok("slash", "teach", "--to", "tutor", "staggered", "DiD,", "for", "Q14")
        self.assertEqual(self.herdr.prompts_to(tutor)[-1], "/teach staggered DiD, for Q14")

    def test_rejects_odd_names_and_unknown_roles(self):
        self.init_team()
        code, _, err = self.run_team("slash", "retro; rm -rf /")
        self.assertEqual(code, 1)
        self.assertIn("not a skill name", err)
        code, _, err = self.run_team("slash", "teach", "--to", "nobody")
        self.assertIn("not on the team", err)
