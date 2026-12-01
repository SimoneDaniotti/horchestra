import collections
import json
import os
import tempfile
import unittest
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_agentmap import app_with, pane
import agentmap
import skillset


def entry(**attachment):
    return json.dumps({"attachment": attachment}) + "\n"


def skills(*names, initial=True):
    return entry(type="skill_listing", isInitial=initial, names=list(names))


def tools(*names, **kw):
    return entry(type="deferred_tools_delta", addedNames=list(names), **kw)


class ListingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "s.jsonl")
        self.listing = skillset.Listing(self.path)

    def add(self, *lines, mode="a"):
        with open(self.path, mode) as fh:
            fh.writelines(lines)
        return self.listing.poll()

    def test_a_missing_or_unknown_transcript_lists_nothing(self):
        self.assertIsNone(self.listing.poll().skills)
        self.add("not json skill_listing\n", entry(type="skill_listing", names="x"), '["skill_listing"]\n')
        self.assertEqual((self.listing.skills, self.listing.servers()), ([], []))

    def test_listings_add_up_until_a_full_one_replaces_them(self):
        self.add(skills("a", "b"))
        self.add(skills("c", "a", initial=False))
        self.assertEqual(self.listing.skills, ["a", "b", "c"])
        half = skills("z")
        self.add(half[:20])  # still being written
        self.assertEqual(self.listing.skills, ["a", "b", "c"])
        self.add(half[20:])
        self.assertEqual(self.listing.skills, ["z"])
        self.add(skills("y"), mode="w")  # replaced by a shorter file
        self.assertEqual(self.listing.skills, ["y"])

    def test_servers_failed_first_and_cleared_once_their_tools_arrive(self):
        self.add(tools("mcp__zotero__search", "mcp__claude_ai_Google_Drive__authenticate", "Bash",
                       failedMcpServers=["claude.ai Canva"], pendingMcpServers=["claude.ai Gmail"]))
        self.assertEqual(self.listing.servers(), [("failed", "Canva"), ("pending", "Gmail"),
                                                  ("sign-in", "Google Drive"), ("ok", "zotero")])
        self.assertEqual(self.listing.failures(), ["Canva"])
        self.add(tools("mcp__claude_ai_Canva__copy"))
        self.assertEqual(self.listing.failures(), [])
        self.add(tools(removedNames=["mcp__zotero__search"]))
        self.assertNotIn(("ok", "zotero"), self.listing.servers())

    def test_a_compaction_lists_the_servers_again(self):
        self.add(tools("mcp__gone__x"), json.dumps({"subtype": "compact_boundary"}) + "\n", tools("mcp__zotero__x"))
        self.assertEqual(self.listing.servers(), [("ok", "zotero")])


class GroupsTest(unittest.TestCase):
    def test_what_sets_the_agent_apart_comes_first(self):
        found = skillset.groups(["pdf", "commit", "pony", "tdd", "stats", "bad"],
                                others=[["pdf", "commit", "pony", "tdd", "bad"]], kit=["tdd"], typed=["teach", "bake"],
                                project=["pony", "stats"], user=["commit"], denied=["ba*"])
        self.assertEqual(found, [("BY ROLE", ["tdd", "stats", "/teach"]), ("PROJECT", ["pony"]),
                                 ("YOURS", ["commit"]), ("NOT ALLOWED", ["bad"]), ("EVERYONE", ["pdf"])])

    def test_lines_fold_what_everyone_has_and_fit(self):
        found = [("PROJECT", ["os-a", "os-b", "os-c", "pony"]), ("EVERYONE", ["pdf", "docx"])]
        text = [t for t, _ in skillset.lines(found, [("failed", "Canva"), ("ok", "easel")], width=32)]
        self.assertIn(" os ×3  pony", text)
        self.assertTrue(any(t.startswith("EVERYONE") and t.endswith("2 ▸") for t in text))
        self.assertNotIn(" pdf  docx", text)
        self.assertIn(" ! Canva failed", text)
        self.assertLessEqual(max(map(len, text)), 32)
        self.assertIn(" pdf  docx", [t for t, _ in skillset.lines(found, [], unfolded=True, width=32)])


class PanelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = app_with([pane("w1:p1", term="t1", agentmap_role="orchestrator"),
                             pane("w1:p2", agentmap_parent="t1", agentmap_role="fe")])
        self.app.styles = collections.defaultdict(int)
        path = os.path.join(tmp.name, "s.jsonl")
        with open(path, "w") as fh:
            fh.write(skills("pdf", "tdd") + tools(failedMcpServers=["Canva"]))
        self.app.listings = {("w1:p2", "s"): skillset.Listing(path).poll()}

    def test_a_failed_server_marks_the_card(self):
        self.app.rebuild()
        self.assertEqual([n.alert for n in self.app.order], ["", "MCP failed: Canva"])

    def test_e_opens_the_selected_agent_and_escape_closes_it(self):
        self.app.selected = "w1:p2"
        self.app.handle(ord("e"))
        self.assertEqual(self.app.skills_of, "w1:p2")
        text = "\n".join(t for t, _ in self.app.skill_lines(34))
        self.assertIn("! Canva failed", text)
        self.assertNotIn("assigned by", text)
        self.app.handle(10)
        self.assertTrue(self.app.skills_all)
        self.assertTrue(self.app.handle(ord("q")))  # closes the panel, not the map
        self.assertIsNone(self.app.skills_of)
        self.app.handle(ord("e"))
        self.app.handle(27)
        self.assertIsNone(self.app.skills_of)

    def test_without_a_record_it_shows_what_horchestra_assigned(self):
        self.app.skills_of = "w1:p1"
        given = {"kit": ["grilling"], "typed": ["retro"], "own": [], "uses": [], "denied": []}
        with mock.patch.object(agentmap, "assigned_skills", return_value=given):
            text = [t for t, _ in self.app.skill_lines(34)]
        self.assertTrue(text[0].startswith("assigned by Horchestra"))
        self.assertIn(" grilling  /retro", text)

    def test_the_panel_says_what_the_agent_runs_with(self):
        with open(self.app.listings[("w1:p2", "s")].path, "a") as fh:
            fh.write(entry(type="prompt_snapshot", systemPrompt=["You are fe.", "Be brief."])
                     + entry(type="instructions", files=[{"path": "/x/AGENTS.md", "content": "rules"}])
                     + entry(type="model", identity={"marketingName": "Opus 5.5"}))
        self.app.listings[("w1:p2", "s")].poll()
        self.app.skills_of = "w1:p2"
        text = "\n".join(t for t, _ in self.app.about_lines(34))
        self.assertIn("Opus 5.5", text)
        self.assertIn("3 lines ▸", text)
        self.assertIn(" + AGENTS.md", text)
        with tempfile.TemporaryDirectory() as tmp, mock.patch("team.PROMPTS_DIR", tmp), \
                mock.patch.object(self.app, "view") as view:
            self.app.handle(ord("p"))
            path, flag, heading = view.call_args.args[0]
            with open(path) as fh:
                doc = fh.read()
        self.assertEqual((flag, heading), ("--heading", "System prompt"))
        self.assertIn("You are fe.\n\nBe brief.", doc)
        self.assertIn("# AGENTS.md\n\nFrom `/x/AGENTS.md`.\n\nrules", doc)

    def test_every_agent_has_a_button_that_opens_its_panel(self):
        for render in (agentmap.views.render_cards, agentmap.views.render_graph):
            canvas, _ = render(self.app.roots, 60)
            self.assertEqual(set(canvas.buttons), {"w1:p1", "w1:p2"})
            for y, x0, x1 in canvas.buttons.values():
                self.assertEqual("".join(canvas.get(y, x) for x in range(x0, x1 + 1)), "[+]")
        y, x0, x1 = canvas.buttons["w1:p2"]
        self.app.put = lambda *a: None
        self.app.blit(canvas, {"w1:p2": (y, y + 3, 0, 59)}, 4, 40, 60)
        with mock.patch.object(agentmap.curses, "getmouse", return_value=(
                0, x0, y + 4, 0, agentmap.curses.BUTTON1_CLICKED)):
            self.app.on_mouse()
        self.assertEqual((self.app.selected, self.app.skills_of), ("w1:p2", "w1:p2"))
