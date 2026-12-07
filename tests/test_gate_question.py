import io
import json
import os
import sys
from unittest import mock

from tests import helpers  # noqa: F401
from tests import test_cycles
from tests.test_cycles import fill
from tests.test_journeys import JourneyCase
import cycles
import team


class GateQuestionTest(JourneyCase):
    def setUp(self):
        super().setUp()
        self.init_team()
        self.human = self.herdr.root_pane(self.herdr.add_tab(self.ws, "shell"))
        self.ok("cycle", "start", "c9", "--size", "full", pane=self.human)
        self.transcript = os.path.join(self.claude, "projects", "p", "sess-orch.jsonl")
        os.makedirs(os.path.dirname(self.transcript), exist_ok=True)
        fill(self.project, self.cyc(), goal="g", decisions="d")
        self.launch_settings()

    def launch_settings(self):
        """What launching the orchestrator now would write."""
        return team.orchestrator_settings(team.resolve_space()[0], self.team_data())[1]

    cyc = test_cycles.CycleJourneyTest.cyc
    refused = test_cycles.CycleJourneyTest.refused

    def ask(self):
        out = self.ok("cycle", "ask")
        return json.loads(out[out.index("{"):])

    def write(self, *blocks):
        with open(self.transcript, "w") as fh:
            for b in blocks:
                fh.write(json.dumps({"message": {"content": [b]}}) + "\n")

    def answer(self, given, label="Approve", call="toolu_1", notes=None, result=True, error=False, later=()):
        """Record the question and its answer, and run what the hook starts; returns what it said."""
        text = given["questions"][0]["question"]
        blocks = [{"message": {"content": [{"type": "tool_use", "id": "toolu_1", "name": "AskUserQuestion",
                                            "input": given}]}}]
        if result:
            blocks.append({"message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                                    "is_error": error, "content": "..."}]},
                           "toolUseResult": {"answers": {text: label},
                                             "annotations": {text: {"notes": notes}} if notes else {}}})
        blocks += list(later)
        with open(self.transcript, "w") as fh:
            fh.writelines(json.dumps(b) + "\n" for b in blocks)
        with mock.patch.object(team, "ANSWER_WAIT", 0):
            _, out, err = self.run_team("cycle", "approve", "--answered", call)
        return out + err

    def test_approve_opens_the_gate_and_is_logged(self):
        self.assertIn("approved the alignment", self.answer(self.ask()))
        self.assertEqual(self.cyc()["phase"], "plan")
        self.assertEqual(self.cyc()["approvals"][0]["route"], "question")
        self.assertTrue([p for p in self.herdr.prompts_to(self.orch) if "is now in plan" in p])
        with mock.patch.object(team, "ANSWER_WAIT", 0):  # the same answer opens nothing more
            self.assertIn("changed since", self.refused("cycle", "approve", "--answered", "toolu_1"))
        self.assertIn("only the human", self.refused("cycle", "approve"))

    def test_a_copy_of_the_answer_later_in_the_transcript_does_not_hide_it(self):
        # Claude Code also stores the request it sends next: the same answer block, without the record.
        copy = {"type": "api-request-blob", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "..."}]}}
        self.assertIn("approved the alignment", self.answer(self.ask(), later=[copy]))
        self.assertEqual(self.cyc()["phase"], "plan")

    def test_no_question_from_a_session_without_the_hook(self):
        path = self.launch_settings()
        with open(path, "w") as fh:
            json.dump({"hooks": {"SessionStart": []}}, fh)  # launched before the hook existed
        self.assertIn("respawn orchestrator", self.refused("cycle", "ask"))
        os.remove(path)  # started by hand
        self.assertIn("press y twice", self.refused("cycle", "ask"))
        self.launch_settings()
        self.ask()

    def test_the_question_only_comes_when_the_gate_is_ready(self):
        fill(self.project, self.cyc(), goal="")
        self.assertIn("Goal section of plan.md is empty", self.refused("cycle", "ask"))

    def test_everything_but_a_clean_approve_leaves_the_gate_shut(self):
        given = self.ask()
        text = given["questions"][0]["question"]
        pre = dict(given, answers={text: "Approve"})
        extra = json.loads(json.dumps(given))
        extra["questions"][0]["options"].append({"label": "Other"})
        for why, out in [
                ("did not pick Approve", self.answer(given, label="Not yet")),
                ("did not pick Approve", self.answer(given, label="approved")),
                ("did not pick Approve", self.answer(given, error=True)),
                ("added a note", self.answer(given, notes="but drop subtask 2")),
                ("exactly the input", self.answer(extra)),
                ("exactly the input", self.answer(pre)),
                ("not in the orchestrator's transcript", self.answer(given, call="toolu_made_up")),
                ("not in the orchestrator's transcript", self.answer(given, result=False))]:
            self.assertIn(why, out)
        self.assertEqual(self.cyc()["phase"], "align")
        self.assertEqual(self.cyc()["approvals"], [])
        self.assertTrue([p for p in self.herdr.prompts_to(self.orch) if "gate still shut" in p])

    def test_the_note_about_a_shut_gate_says_what_was_answered_and_what_is_recorded(self):
        self.answer(self.ask(), label="Not yet")
        note = [p for p in self.herdr.prompts_to(self.orch) if "gate still shut" in p][-1]
        self.assertIn('the human picked "Not yet"', note)
        self.assertIn("Recorded approvals of this cycle: none", note)

    def test_a_plan_changed_after_the_question_is_not_approved(self):
        given = self.ask()
        fill(self.project, self.cyc(), decisions="d2 something else")
        self.assertIn("changed since", self.answer(given))
        self.assertEqual(self.cyc()["phase"], "align")
        self.assertIn("approved", self.answer(self.ask()))

    def test_an_amendment_is_approved_the_same_way(self):
        with cycles.editing(self.project, 1) as st:
            cycles.set_phase(st, "implement")
            st["amendments"].append({"n": 1, "text": 'use "log" wages', "by": "x", "at": cycles.stamp()})
        given = self.ask()
        self.assertIn('amendment A1 of cycle 001: use "log" wages', given["questions"][0]["question"])
        self.assertIn("amendment A1 approved", self.answer(given))
        self.assertTrue(self.cyc()["amendments"][0]["approved"])

    def hook(self, tool_input):
        payload = {"tool_name": "AskUserQuestion", "tool_use_id": "toolu_1", "tool_input": tool_input}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(team, "start_answer_worker") as worker:
            out = self.ok("cycle", "approve", "--via-question")
        return out, [c.args[0] for c in worker.call_args_list]

    def test_the_hook_hands_on_gate_questions_only(self):
        self.assertEqual(self.hook({"questions": [{"question": "Which colour?", "options": []}]}), ("", []))
        out, calls = self.hook(self.ask())
        self.assertEqual(calls, ["toolu_1"])
        self.assertIn("being checked", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.cyc()["phase"], "align")  # the hook itself approves nothing

    def test_the_hook_is_set(self):
        with open(team.orchestrator_settings(team.resolve_space()[0], self.team_data())[1]) as fh:
            hook = json.load(fh)["hooks"]["PostToolUse"][0]
        self.assertEqual(hook["matcher"], "AskUserQuestion")
        self.assertIn("cycle approve --via-question", hook["hooks"][0]["command"])
