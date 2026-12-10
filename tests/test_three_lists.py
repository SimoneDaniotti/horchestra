"""The factory as three independent lists: prompts, agent types and skills, put together at the hire."""
import os
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_factory import GIT_ENV, seed_role, write
from tests.test_journeys import JourneyCase
import factory

AGENTS = '''
[sonnet-high]
kind = "claude"
model = "sonnet"
effort = "high"
note = "Fast. For builders whose subtasks have a check command."

[opus-medium]
kind = "claude"
model = "opus"
effort = "medium"

[antigravity]
kind = "agy"
note = "Another model family: for verifiers."

[sonnet]
kind = "claude"
model = "sonnet"
'''


class ThreeListsCase(JourneyCase):
    def setUp(self):
        super().setUp()
        self.factory = os.path.join(self.tmp, "factory")
        patcher = mock.patch.dict(os.environ, {"HORCHESTRA_FACTORY": self.factory, **GIT_ENV})
        patcher.start()
        self.addCleanup(patcher.stop)
        factory.init(self.factory, fetch=False)
        seed_role(self.factory, skills=[], kind=None, model=None)
        write(os.path.join(self.factory, "skills", "deck-check", "SKILL.md"),
              "---\nname: deck-check\ndescription: Checks a deck against its data.\n---\nBody.\n")
        write(os.path.join(self.factory, factory.AGENTS_FILE), AGENTS)
        factory.commit(self.factory, "seed")
        self.init_team()

    def refused(self, *argv):
        code, _, err = self.run_team(*argv)
        self.assertEqual(code, 1, err)
        return err

    def launch_of(self, role):
        return self.herdr.launches_of(self.pane_of(role)["pane_id"])[-1]


class AgentTypesTest(ThreeListsCase):
    def test_only_the_list_the_human_accepted_counts(self):
        self.assertEqual(list(factory.agent_types(self.factory)), ["sonnet-high", "opus-medium", "antigravity", "sonnet"])
        write(os.path.join(self.factory, factory.AGENTS_FILE), AGENTS + '\n[haiku]\nkind = "claude"\nmodel = "haiku"\n')
        self.assertNotIn("haiku", factory.agent_types(self.factory), "a proposal is not on the list yet")
        factory.commit(self.factory, "accept haiku")
        self.assertIn("haiku", factory.agent_types(self.factory))

    def test_a_type_no_agent_can_run_is_refused(self):
        for bad in ('[x]\nkind = "gpt"\n', '[x]\nkind = "claude"\neffort = "huge"\n', '[x]\nmodel = "sonnet"\n'):
            write(os.path.join(self.factory, factory.AGENTS_FILE), bad)
            factory.commit(self.factory, "bad")
            with self.assertRaises(factory.FactoryError):
                factory.agent_types(self.factory)

    def test_a_hire_takes_its_agent_from_the_list(self):
        out = self.ok("hire", "fe", "--task", "t", "--agent", "sonnet-high")
        self.assertEqual(self.launch_of("fe")["args"][-4:], ["--model", "sonnet", "--effort", "high"])
        self.assertEqual(self.member("fe")["agent_type"], "sonnet-high")
        self.assertIn("  agent   sonnet-high (Claude Code)\n  model   sonnet\n  effort  high\n", out)
        self.ok("hire", "ver", "--task", "t", "--agent", "antigravity")
        self.assertEqual((self.member("ver")["kind"], self.launch_of("ver")["kind"]), ("agy", "agy"))

    def test_with_a_list_nothing_else_can_be_chosen(self):
        for extra in (["--model", "opus"], ["--kind", "agy"], []):
            err = self.refused("hire", "fe", "--task", "t", *extra)
            self.assertIn("pick the agent with --agent, from the list the human keeps", err)
            self.assertIn("sonnet-high: Claude Code, sonnet, high. Fast.", err)
        for extra in (["--model", "opus"], ["--kind", "agy"], ["--arg=--model", "--arg", "opus"]):
            err = self.refused("hire", "fe", "--task", "t", "--agent", "sonnet-high", *extra)
            self.assertIn("--kind and --model are set by it", err)
        self.assertIn("no agent type `turbo`", self.refused("hire", "fe", "--task", "t", "--agent", "turbo"))
        self.assertEqual(self.team_data()["member"], [])

    def test_a_type_that_leaves_the_effort_open_lets_the_hire_choose_it(self):
        out = self.ok("hire", "fe", "--task", "t", "--agent", "sonnet", "--effort", "medium")
        self.assertEqual(self.launch_of("fe")["args"][-4:], ["--model", "sonnet", "--effort", "medium"])
        self.assertIn("  agent   sonnet (Claude Code)\n  model   sonnet\n  effort  medium\n", out)
        self.ok("hire", "be", "--task", "t", "--agent", "sonnet")
        self.assertEqual(self.launch_of("be")["args"][-2:], ["--model", "sonnet"], "no effort: the agent's default")
        err = self.refused("hire", "x", "--task", "t", "--agent", "sonnet-high", "--effort", "low")
        self.assertIn("sonnet-high fixes the effort at high", err)

    def test_the_list_is_shown_on_request(self):
        out = self.ok("factory", "agents")
        self.assertIn("sonnet-high", out)
        self.assertIn("antigravity   Antigravity, effort chosen at the hire. Another model family: for verifiers.", out)


class PromptTest(ThreeListsCase):
    def test_a_prompt_brings_its_usual_agent_and_the_hire_may_choose_another(self):
        seed_role(self.factory, skills=[], kind=None, model=None, usual_agent="opus-medium")
        factory.commit(self.factory, "usual")
        self.ok("hire", "econ", "--task", "t", "--from-factory")
        self.assertEqual(self.member("econ")["agent_type"], "opus-medium")
        self.ok("hire", "analyst", "--task", "t", "--from-factory", "econ", "--agent", "sonnet-high")
        self.assertEqual(self.member("analyst")["agent_type"], "sonnet-high")

    def test_the_usual_skills_are_a_recommendation_the_hire_may_replace(self):
        self.make_user_skill("tdd")
        self.make_user_skill("research")
        seed_role(self.factory, skills=[], kind=None, model=None, uses_skills=["tdd"])
        factory.commit(self.factory, "usually tdd")
        out = self.ok("hire", "econ", "--task", "t", "--from-factory", "--agent", "sonnet-high")
        self.assertEqual(self.member("econ")["uses_skills"], ["tdd"], "nothing chosen: the usual ones")
        self.assertIn("  prompt  econ@", out)
        self.ok("hire", "analyst", "--task", "t", "--from-factory", "econ", "--agent", "sonnet-high",
                "--skill", "research")
        self.assertEqual(self.member("analyst")["uses_skills"], ["research"], "chosen: exactly those")


class SkillsTest(ThreeListsCase):
    def test_a_factory_skill_chosen_at_the_hire_is_copied_to_the_member(self):
        self.ok("hire", "econ", "--task", "t", "--from-factory", "--agent", "sonnet-high", "--skill", "deck-check")
        skill = os.path.join(self.project, ".orchestra", "roles", "econ", ".claude", "skills", "deck-check", "SKILL.md")
        self.assertTrue(os.path.isfile(skill))
        self.assertEqual(self.member("econ")["factory_skills"], ["deck-check"])
        self.ok("factory", "upgrade", "econ")
        self.assertTrue(os.path.isfile(skill), "an upgrade keeps the skills the hire chose")

    def test_a_factory_skill_needs_a_prompt_from_the_factory(self):
        err = self.refused("hire", "fe", "--task", "t", "--agent", "sonnet-high", "--skill", "deck-check")
        self.assertIn("deck-check is a factory skill: it is copied with a prompt from the factory", err)

    def test_one_list_holds_the_factory_and_the_kit(self):
        out = self.ok("factory", "skills")
        self.assertIn("deck-check", out)
        self.assertIn("Checks a deck against its data.", out)
        self.assertIn("factory", out)
        self.assertIn("kit", out)

    def test_a_skill_is_proposed_on_its_own(self):
        write(os.path.join(self.project, ".claude", "skills", "row-audit", "SKILL.md"),
              "---\nname: row-audit\ndescription: Audits rows.\n---\nBody.\n")
        out = self.ok("factory", "add-skill", "row-audit")
        self.assertIn("proposed skills/row-audit in the factory (uncommitted)", out)
        self.assertEqual(factory.pending(self.factory), {"roles": ["skills/row-audit/SKILL.md"]})
        self.assertNotIn("row-audit", factory.skills(self.factory, accepted=True))
        self.assertIn("no skill row-audit2", self.refused("factory", "add-skill", "row-audit2"))


class CatalogTest(ThreeListsCase):
    def test_the_catalog_has_the_three_lists(self):
        text = factory.catalog(self.factory)
        for heading in ("## Prompts", "## Agent types", "## Skills"):
            self.assertIn(heading, text)
        self.assertLess(text.index("## Prompts"), text.index("### econ"))
        self.assertIn("- sonnet-high: Claude Code, sonnet, high. Fast.", text)
        self.assertIn("- deck-check: Checks a deck against its data.", text)
