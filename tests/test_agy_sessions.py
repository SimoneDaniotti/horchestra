import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from tests import helpers  # noqa: F401
import team

START = "2026-12-01T10:00:00Z"
START_MS = 1796119200000


class AgyConversationTest(unittest.TestCase):
    """Antigravity conversations Herdr did not report, found in Antigravity's history."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.member = {"role": "verifier", "kind": "agy", "cwd": ".worktrees/verifier"}
        self.space = SimpleNamespace(root=self.root, team={"orchestrator": {}, "member": [self.member]})
        self.folder = os.path.join(self.root, ".worktrees/verifier")
        self.history = os.path.join(self.root, "history.jsonl")
        patch = mock.patch.object(team, "AGY_HISTORY", self.history)
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, *rows):
        with open(self.history, "w") as fh:
            for display, after_ms, folder, conversation in rows:
                fh.write(json.dumps({"display": display, "timestamp": START_MS + after_ms,
                                     "workspace": folder, "conversationId": conversation}) + "\n")
            fh.write("not json\n[]\n")

    def test_the_latest_horchestra_conversation_in_the_members_folder(self):
        self.write(("[horchestra] task #1", 10, self.folder, "first"),
                   ("[horchestra] task #2", 20, self.folder, "second"),
                   ("[horchestra] task #3", 30, "/elsewhere", "other folder"),
                   ("typed by the human", 40, self.folder, "not ours"))
        self.assertEqual(team.team_sessions(self.space, START), [("verifier", "agy", "second")])

    def test_a_conversation_from_before_the_cycle_does_not_count(self):
        self.write(("[horchestra] task #1", -10, self.folder, "old"))
        self.assertEqual(team.team_sessions(self.space, START), [])

    def test_a_folder_two_agy_members_share_is_ambiguous(self):
        self.space.team["member"].append({"role": "second", "kind": "agy", "cwd": ".worktrees/verifier"})
        self.write(("[horchestra] task #1", 10, self.folder, "whose"))
        self.assertEqual(team.team_sessions(self.space, START), [])

    def test_a_folder_shared_with_an_agy_orchestrator_is_ambiguous(self):
        self.member.pop("cwd")
        self.write(("[horchestra] task #1", 10, self.root, "whose"))
        self.assertEqual(len(team.team_sessions(self.space, START)), 1)
        self.space.team["orchestrator"] = {"kind": "agy"}
        self.assertEqual(team.team_sessions(self.space, START), [])

    def test_codex_conversations_are_found_where_codex_home_points(self):
        folder = os.path.join(self.root, "codex", "sessions", "2026")
        os.makedirs(folder)
        open(os.path.join(folder, "rollout-abc.jsonl"), "w").close()
        with mock.patch.dict(os.environ, {"CODEX_HOME": os.path.join(self.root, "codex")}):
            self.assertTrue(team.session_on_disk("codex", "abc"))
            self.assertFalse(team.session_on_disk("codex", "*"))

    def test_without_history_or_start_nothing_is_guessed(self):
        self.assertEqual(team.team_sessions(self.space, START), [])
        self.write(("[horchestra] task #1", 10, self.folder, "first"))
        self.assertEqual(team.team_sessions(self.space), [])
