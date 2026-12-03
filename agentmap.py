#!/usr/bin/env python3
"""Agent map pane: an interactive view of the agents in this workspace.

Runs as a Herdr plugin pane. Parent/child edges come from pane tokens written
by `horchestra-team` (or `horchestra-tag`); untagged agents are listed as roots.
Three views (compact rows, cards, top-down graph) live in views.py; this
module owns data, input, the details box, and drawing to curses.
"""

import curses
import locale
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import activity  # noqa: E402
import board  # noqa: E402
import herdr_client as hc  # noqa: E402
import skillset  # noqa: E402
import views  # noqa: E402

POLL_SECONDS = 3.0
DEBOUNCE_SECONDS = 0.15
HEADER_ROWS = 4
FOOTER_ROWS = 2
DETAILS_ROWS = 8
GRAPH_MIN_WIDTH = 60
MODES = ["auto", "cards", "graph", "compact"]
FRAME_SECONDS = 0.12  # edge animation step
SIGNAL_SHOW = 6.0  # seconds a report/message pulse runs once seen
SIGNAL_FRESH = 30.0  # older signals (e.g. from before the map opened) are not replayed
SIGNAL_STYLES = {"report": "reply", "needs": "alert", "msg": "message"}
MAP_MIN_ROWS = 8  # the activity plot never squeezes the map below this
MIN_LANES = 2
NOTICE_SECONDS = 6.0
ZOOM_KINDS = ("claude", "codex")  # agents zoetrope can draw
DOCK_KEYS = {ord("W"): "top", ord("A"): "left", ord("S"): "bottom", ord("D"): "right"}
TOGGLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toggle.py")
TEAM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "team.py")
BOARD_TASK_ROWS = 6  # task lines shown in the tasks section
BOARD_SUBTASK_ROWS = 6
BOARD_EXPLORE_BOXES = 3  # explorations shown at once
BOARD_TASK_OPEN_ROWS = 6  # lines the selected task may wrap over
BOARD_TASK_LINES = 3  # lines every other task may wrap over
CONFIRM_SECONDS = 5.0  # the second `y` must come within this to approve
CODE_DIR = os.path.dirname(os.path.abspath(__file__))
RESTART = "restart"  # App.run's result when Horchestra's code changed under it


def code_stamp(folder=CODE_DIR):
    """(file, mtime) of every Python module the map runs, to notice an update."""
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".py"))
    except OSError:
        return ()
    stamp = []
    for name in names:
        try:
            stamp.append((name, os.stat(os.path.join(folder, name)).st_mtime_ns))
        except OSError:
            continue
    return tuple(stamp)


def compiles(folder=CODE_DIR):
    """Whether every module in `folder` compiles, so a restart cannot break the map."""
    for name, _ in code_stamp(folder):
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                compile(fh.read(), name, "exec")
        except (OSError, SyntaxError, ValueError):
            return False
    return True


# ---- data -----------------------------------------------------------------


def tokens_of(pane):
    tokens = pane.get("tokens")
    return tokens if isinstance(tokens, dict) else {}


def build_forest(panes, own_pane_id, tab_id, collapsed, selected):
    """Turn a flat pane list into NodeView roots (parents from tokens)."""
    nodes, by_terminal, raw = {}, {}, {}
    for pane in panes:
        pane_id = pane.get("pane_id")
        tokens = tokens_of(pane)
        if not pane_id or pane_id == own_pane_id or tokens.get(hc.TOKEN_VIEW):
            continue
        tagged = hc.TOKEN_PARENT in tokens or hc.TOKEN_ROLE in tokens
        if not pane.get("agent") and not tagged:
            continue
        kind = pane.get("agent") or "shell"
        status = pane.get("agent_status")
        needs = bool(tokens.get(hc.TOKEN_NEEDS)) and status != "working"
        detail = (tokens.get(hc.TOKEN_STATUS) or ("needs you" if needs else "")
                  or tokens.get(hc.TOKEN_TASK) or pane.get("terminal_title_stripped") or "")
        node = views.NodeView(
            pane_id, tokens.get(hc.TOKEN_ROLE) or kind, kind, status, detail,
            needs=needs, here=bool(tab_id) and pane.get("tab_id") == tab_id,
        )
        node.collapsed = pane_id in collapsed
        node.selected = pane_id == selected
        nodes[pane_id] = node
        raw[pane_id] = pane
        if pane.get("terminal_id"):
            by_terminal[pane["terminal_id"]] = node

    for key, node in nodes.items():
        ref = tokens_of(raw[key]).get(hc.TOKEN_PARENT)
        parent = (by_terminal.get(ref) or nodes.get(ref)) if ref else None
        if parent is None or parent is node:
            continue
        walk = parent  # refuse edges that would close a cycle
        while walk is not None and walk is not node:
            walk = walk.parent
        if walk is node:
            continue
        node.parent = parent
        parent.children.append(node)

    def order(n):
        return (n.name.lower(), n.key)

    for node in nodes.values():
        node.children.sort(key=order)
    roots = [n for n in nodes.values() if n.parent is None]
    roots.sort(key=lambda n: (not n.children, order(n)))
    return roots, raw


def build_overview(panes, workspaces, own_pane_id, own_workspace, collapsed, selected):
    """One root per space (workspace), with that space's agent tree under it."""
    by_ws = {}
    for pane in panes:
        by_ws.setdefault(pane.get("workspace_id"), []).append(pane)
    roots, raw = [], {}
    for ws in sorted(workspaces, key=lambda w: w.get("number") or 0):
        wid = ws.get("workspace_id")
        if not wid:
            continue
        team, team_raw = build_forest(by_ws.get(wid, []), own_pane_id, None, collapsed, selected)
        count = len(visible_order(team))
        key = "ws:" + wid
        node = views.NodeView(key, ws.get("label") or wid, "space", ws.get("agent_status"),
                              f"{count} agent{'s' * (count != 1)}" if count else "no agents",
                              here=wid == own_workspace)
        node.collapsed = key in collapsed
        node.selected = key == selected
        for child in team:
            child.parent = node
        node.children = team
        roots.append(node)
        raw.update(team_raw)
    return roots, raw


def animation_enabled():
    """Edge animation: HORCHESTRA_ANIMATE, else the plugin config file `animate`."""
    raw = os.environ.get("HORCHESTRA_ANIMATE")
    config_dir = os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if raw is None and config_dir:
        try:
            with open(os.path.join(config_dir, "animate")) as fh:
                raw = fh.read()
        except OSError:
            pass
    return (raw or "1").strip().lower() not in ("0", "off", "false", "no")


def herdr_prefix():
    """The user's Herdr prefix key, for the help overlay (best effort)."""
    path = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                        "herdr", "config.toml")
    try:
        import tomllib

        with open(path, "rb") as fh:
            prefix = (tomllib.load(fh).get("keys") or {}).get("prefix")
        return prefix if isinstance(prefix, str) and prefix else "ctrl+b"
    except (OSError, ValueError, ImportError):
        return "ctrl+b"


def help_lines(overview):
    prefix = herdr_prefix()
    return [
        ("KEYS IN THIS MAP", None),
        ("w s  ↑ ↓  k j", "move selection"),
        ("a d  ← →  h l", "parent / child"),
        ("Enter, 2×click", "go to space / agent" if overview else "focus agent's pane"),
        ("click, wheel", "select / move"),
        ("Space", "fold / unfold"),
        ("v", "cycle views"),
        ("e", "what the agent runs with: system prompt, skills, MCPs (or click its [+])"),
        ("i", "details box: show / hide"),
        ("t", "activity plot: show / hide"),
        ("o", "tasks: show the list and move in it (Esc hides)"),
        ("c", "cycle graph: arrows pick a phase, Enter its subtasks (Esc back)"),
        ("x", "explorations: arrows pick one, Enter reads its findings (Esc back)"),
        ("click", "a task, a phase box (double: its part of plan.md) or a subtask (double: its files)"),
        ("y y", "approve the cycle's gate when it waits for you"),
        ("m", "decisions waiting for you (factory roles, orchestrator rules, Horchestra reports): "
              "↑↓ pick, y y accept, n n reject, f its files (Esc back)"),
        ("f", "file viewer on the selected subtask, task or agent"),
        ("b", "cycle, explore (and tasks) sections: show / hide"),
        ("[ ]", "activity: shorter / longer"),
        ("z", "zoom into agent (zoetrope)"),
        ("W A S D (shift)", "dock " + ("overview" if overview else "maps") + ": top / left / bottom / right"),
        ("r", "refresh"),
        ("q", "close this map"),
        ("?", "show / hide help"),
        ("", None),
        (f"HERDR KEYS (prefix = {prefix})", None),
        ("prefix m", "maps in this space"),
        ("prefix M", "all-spaces overview"),
        ("prefix z", "zoom: wide graph"),
    ]


def visible_order(roots):
    out = []

    def walk(node):
        out.append(node)
        for child in node.shown_children():
            walk(child)

    for root in roots:
        walk(root)
    return out


CHROME = re.compile(r"^(❯|>|⏵|\?|esc|ctrl|shift|tab to|↑|↓|─|━|═|\$|%)", re.I)
SHELL_PROMPT = re.compile(r"^\S+@\S+.*[%$#]\s*$")


def last_message(text):
    """Best-effort last thing the agent said, from its recent screen."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for line in reversed(lines):
        if line[:1] in ("⏺", "•", "●") and len(line) > 2:
            return line[1:].strip()
    for line in reversed(lines):
        letters = sum(ch.isalnum() for ch in line)
        if letters >= 8 and letters / max(1, len(line)) > 0.5 and not CHROME.match(line) \
                and not SHELL_PROMPT.match(line) and "tokens" not in line.lower():
            return line
    return ""


def ago(seconds):
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}"


def wrap(text, width, lines):
    words, out, cur = text.split(), [], ""
    for word in words:
        if not cur:
            cur = word if len(word) <= width else word[: max(1, width - 1)] + "…"
        elif len(cur) + len(word) + 1 <= width:
            cur = f"{cur} {word}"
        else:
            out.append(cur)
            cur = word[:width]
        if len(out) == lines:
            break
    if cur and len(out) < lines:
        out.append(cur)
    if len(out) == lines and len(" ".join(out)) < len(text):
        out[-1] = out[-1][: max(0, width - 1)] + "…"
    return out


# ---- app --------------------------------------------------------------------


class App:
    def __init__(self, screen, overview=False):
        self.screen = screen
        self.overview = overview
        self.workspaces = []
        self.show_help = False
        self.own_pane = os.environ.get("HERDR_PANE_ID", "")
        self.workspace_id = os.environ.get("HERDR_WORKSPACE_ID", "")
        self.tab_id = os.environ.get("HERDR_TAB_ID", "")
        self.workspace_label = ""
        self.panes = []
        self.raw = {}
        self.tabs = {}
        self.roots = []
        self.order = []
        self.selected = None
        self.collapsed = set()
        self.mode = "graph" if overview else "auto"
        self.show_details = overview  # the map shows only agents and cycle until asked
        self.scroll_y = 0
        self.scroll_x = 0
        self.hits = []  # [(y0, y1, x0, x1, key)] in screen coordinates
        self.error = ""
        self.last_refresh = 0.0
        self.last_click = (0.0, None)
        self.since = {}  # pane_id -> (status, monotonic time first seen)
        self.messages = {}  # pane_id -> (monotonic time, text)
        self.styles = {}
        self.watcher = hc.EventWatcher()
        self.activity = activity.Activity()
        self.show_activity = overview
        self.window = 1  # index into activity.WINDOWS
        self.animate = animation_enabled()
        self.animating = False
        self.last_draw = 0.0
        self.notice = (0.0, "")
        self._lanes_cache = (None, [])
        self.signals = {}  # pane_id -> epoch of the last signal seen
        self.flows = []  # [(from key, to key or None for the parent, style, monotonic end)]
        self.board = board.Board()
        self.show_board = True
        self.show_tasks = False
        self.focus = "map"  # or "tasks" / "cycle" / "explore" / "decide": arrows move in that section
        self.board_sel = {"tasks": 0, "cycle": 0, "explore": 0, "decide": 0}
        self.confirm = 0.0  # when `y` was first pressed
        self.confirm_what = None  # the decision a first `y` or `n` was for
        self.cycle_phase = None  # selected phase box ("phase:<name>") in the cycle graph
        self.cycle_sub = False  # Enter on a phase: arrows move through its subtasks
        self.listings = {}  # (pane_id, session) -> skillset.Listing
        self.skills_of = None  # the agent whose skills panel is open
        self.skills_all = False  # the panel also lists what everyone has
        self.skills_top = 0
        self.code_dir = CODE_DIR
        self.code = code_stamp(self.code_dir)  # the code this process runs
        self.code_new = None  # a changed stamp seen once: restart if it holds
        self.code_bad = None  # a changed stamp that does not compile
        self.code_checked = time.monotonic()

    # ---- data ---------------------------------------------------------------

    def refresh(self):
        self.last_refresh = time.monotonic()
        try:
            if self.own_pane:
                # Resolve our location each time: the pane may move.
                me = hc.get_pane(self.own_pane)
                self.workspace_id = me.get("workspace_id") or self.workspace_id
                self.tab_id = me.get("tab_id") or self.tab_id
                view = "all" if self.overview else "1"
                if tokens_of(me).get(hc.TOKEN_VIEW) != view:
                    hc.set_tokens(self.own_pane, {hc.TOKEN_VIEW: view})
            if self.overview:
                self.workspaces = [w for w in hc.call("workspace", "list").get("workspaces") or []
                                   if isinstance(w, dict)]
                self.workspace_label = f"all spaces ({len(self.workspaces)})"
                self.panes = [p for p in hc.call("pane", "list").get("panes") or [] if isinstance(p, dict)]
                self.tabs = {}
                self.error = ""
                self._after_refresh()
                return
            if not self.workspace_id:
                raise hc.HerdrError("no workspace context")
            ws = hc.get_workspace(self.workspace_id)
            self.workspace_label = ws.get("label") or self.workspace_id
            self.panes = hc.list_panes(self.workspace_id)
            tabs = hc.call_quiet("tab", "list", "--workspace", self.workspace_id) or {}
            self.tabs = {t.get("tab_id"): t.get("label") or "" for t in tabs.get("tabs") or []}
            self.board.refresh(self.panes)
            self.error = ""
        except hc.HerdrError as exc:
            self.error = str(exc)[:120]
            return
        self._after_refresh()

    def _after_refresh(self):
        now = time.monotonic()
        for pane in self.panes:
            key, status = pane.get("pane_id"), pane.get("agent_status")
            if key and self.since.get(key, (None,))[0] != status:
                self.since[key] = (status, now)
        self.watcher.watch_panes(
            p["pane_id"] for p in self.panes if p.get("agent") and p.get("pane_id")
        )
        self.collect_signals()
        try:
            self.activity.update(self.panes)
        except (OSError, ValueError, TypeError):
            pass  # the plot is a nicety; never let it take the map down
        try:
            self.update_listings()
        except (OSError, ValueError, TypeError):
            pass  # same: the skills panel must not take the map down
        self.messages.pop(self.selected, None)  # refetch the selected agent's output
        self.rebuild()

    def update_listings(self):
        """Follow the skills and MCP servers each Claude agent's transcript records."""
        live = {}
        for pane in self.panes:
            ref = self.activity.session_of.get(pane.get("pane_id"))
            src = self.activity.sources.get(ref) if ref and pane.get("agent") == "claude" else None
            if ref and ref[0] == "claude" and src and src["main"]:
                key = (pane["pane_id"], ref[1])
                live[key] = self.listings.get(key) or skillset.Listing(src["main"])
                live[key].poll()
        self.listings = live

    def listing(self, pane_id):
        return next((l for (pane, _), l in self.listings.items() if pane == pane_id), None)

    def about_lines(self, w):
        """The panel's first lines: what runs, where, and what it is told."""
        node, pane, have = self.node(self.skills_of), self.raw.get(self.skills_of, {}), self.listing(self.skills_of)
        out = [(" · ".join(p for p in (node.kind if node else "", have.model if have else "",
                                       node.status if node else "") if p), "dim")]
        cwd = pane.get("foreground_cwd") or pane.get("cwd") or ""
        if cwd:
            cwd = cwd.replace(os.path.expanduser("~"), "~", 1)
            out.append((cwd if len(cwd) <= w - 2 else "…" + cwd[-(w - 3):], "dim"))
        text, files = self.prompt_of(self.skills_of)
        if text:
            count = f"{len(text.splitlines())} lines"
            out.append((f"SYSTEM PROMPT{count:>{max(len(count) + 1, w - 17)}} ▸", "prompt"))
            out += [(" + " + os.path.basename(path), None) for path, _ in files]
        else:
            out.append(("system prompt not recorded", "dim"))
        return out

    def prompt_of(self, key):
        """(system prompt, [(path, text)]) of an agent: as recorded, else as Horchestra wrote it."""
        have = self.listing(key)
        if have and have.prompt:
            return have.prompt, have.files
        pane = self.raw.get(key, {})
        role, cwd = tokens_of(pane).get(hc.TOKEN_ROLE, ""), pane.get("cwd") or self.board.root or ""
        if not role or not cwd:
            return "", []
        name = skillset.roles.agent_name(role)
        paths = [os.path.join(cwd, ".agents", "agents", name, "agent.md"),
                 os.path.join(cwd, ".claude", "agents", name + ".md")]
        for path in paths[::1 if pane.get("agent") == "agy" else -1]:
            try:
                with open(path) as fh:
                    return fh.read(), []
            except OSError:
                continue
        return "", []

    def view_prompt(self):
        """Open the agent's system prompt and instruction files in the file viewer."""
        node, (text, files) = self.node(self.skills_of), self.prompt_of(self.skills_of)
        if not text or node is None:
            self.flash("no system prompt recorded")
            return
        try:
            import team
            os.makedirs(team.PROMPTS_DIR, exist_ok=True)
            path = os.path.join(team.PROMPTS_DIR, re.sub(r"[^A-Za-z0-9_-]+", "-", f"{node.name}-{node.key}") + ".md")
            with open(path, "w") as fh:
                fh.write(skillset.prompt_document(node.name, text, files))
        except OSError as exc:
            self.flash(f"system prompt: {exc}")
            return
        self.view([path, "--heading", skillset.PROMPT_HEADING])

    def skill_lines(self, w):
        """The panel of the agent `skills_of`: [(text, style)]."""
        pane = self.raw.get(self.skills_of, {})
        role = tokens_of(pane).get(hc.TOKEN_ROLE, "")
        have = self.listing(self.skills_of)
        others = [l.skills for (key, _), l in self.listings.items()
                  if key != self.skills_of and l.skills is not None]
        root = self.board.root or pane.get("foreground_cwd") or pane.get("cwd") or ""
        given = assigned_skills(root, role)
        if have is None or have.skills is None:
            names = list(dict.fromkeys(given["own"] + given["uses"] + given["kit"]))
            found = skillset.groups(names, kit=names, typed=given["typed"], denied=given["denied"])
            return skillset.lines(found, have.servers() if have else [], True, self.skills_all, w - 2)
        # The kit counts only when the session loaded it (it may be older than the kit).
        loaded = [n for n in given["kit"] if n in have.skills]
        found = skillset.groups(
            have.skills, others, loaded, given["typed"] if loaded else (), given["own"],
            skillset.on_disk(os.path.join(root, ".claude", "skills")) if root else (),
            skillset.on_disk(os.path.join(skillset.roles.claude_config_dir(), "skills")), given["denied"])
        return skillset.lines(found, have.servers(), False, self.skills_all, w - 2)

    def open_skills(self):
        node = self.node(self.selected)
        if node is None or node.key.startswith("ws:"):
            self.flash("select an agent first")
            return
        self.skills_of, self.skills_all, self.skills_top = node.key, False, 0

    def draw_skills(self, top, bottom, w):
        node = self.node(self.skills_of)
        self.put(top, 1, node.name if node else "", self.styles["accent"] | curses.A_BOLD)
        rows = [(part, style) for text, style in self.about_lines(w) + self.skill_lines(w)
                for part in (wrap(text, w - 2, 3) if len(text) > w - 2 else [text])]
        room = max(1, bottom - top - 2)
        self.skills_top = max(0, min(self.skills_top, len(rows) - room))
        for i, (text, style) in enumerate(rows[self.skills_top:self.skills_top + room]):
            attr = self.styles["accent" if style in ("fold", "prompt") else style] if style else 0
            self.put(top + 1 + i, 1, text, attr)
            if style in ("fold", "prompt"):
                self.hits.append((top + 1 + i, top + 1 + i, 0, w - 1, "skills:" + style))
        more = " · ↑↓ more" if len(rows) > room else ""
        self.put(bottom - 1, 1, "Esc back · p prompt · Enter all" + more, self.styles["dim"])

    def handle_skills(self, key):
        """Keys while the skills panel is open; False for the ones it leaves alone."""
        if key in (27, ord("e"), ord("q")):
            self.skills_of = None
        elif key == ord("p"):
            self.view_prompt()
        elif key in (curses.KEY_ENTER, 10, 13, ord(" ")):
            self.skills_all = not self.skills_all
        elif key in (curses.KEY_UP, ord("w"), ord("k")):
            self.skills_top -= 1  # drawing keeps it in range
        elif key in (curses.KEY_DOWN, ord("s"), ord("j")):
            self.skills_top += 1
        elif key == curses.KEY_MOUSE:
            self.on_mouse()
        elif key == curses.KEY_RESIZE:
            self.sync_size()
        elif key in (ord("?"), ord("r")):
            return False
        return True

    def collect_signals(self, now=None):
        """Turn new report/message signals on panes into short-lived flows."""
        now = time.time() if now is None else now
        for pane in self.panes:
            key = pane.get("pane_id")
            signal = hc.parse_signal(tokens_of(pane).get(hc.TOKEN_SIGNAL))
            if not key or not signal or self.signals.get(key) == signal[2]:
                continue
            self.signals[key] = signal[2]
            kind, to, epoch = signal
            if now - epoch <= SIGNAL_FRESH:
                self.flows.append((key, to, SIGNAL_STYLES[kind], time.monotonic() + SIGNAL_SHOW))

    def draw_flows(self, canvas, frame):
        """Pulses from a reporting/messaging agent to its parent or receiver."""
        now = time.monotonic()
        self.flows = [f for f in self.flows if f[3] > now]
        shown = False
        for src, dst, style, _ in self.flows:
            node = self.node(src)
            target = (node.parent if node else None) if dst is None else self.node(dst)
            if node and target:
                shown |= views.animate_path(canvas, views.route(canvas, node, target), frame, style)
        return shown

    def rebuild(self):
        if self.overview:
            self.roots, self.raw = build_overview(
                self.panes, self.workspaces, self.own_pane, self.workspace_id,
                self.collapsed, self.selected)
        else:
            self.roots, self.raw = build_forest(
                self.panes, self.own_pane, self.tab_id, self.collapsed, self.selected
            )
        self.order = visible_order(self.roots)
        self.mark_blocked_tasks()
        keys = [n.key for n in self.order]
        if self.selected not in keys:
            here = [n.key for n in self.order if n.here]
            self.selected = (here or keys or [None])[0]
            for node in self.order:
                node.selected = node.key == self.selected

    def mark_blocked_tasks(self):
        """A member with a blocked task shows it in red (the task list is hidden by default)."""
        if self.overview:
            return
        blocked = {}
        for t in self.board.tasks:
            if t.get("state") == "blocked":
                blocked.setdefault(t.get("role", "").lower(), []).append(t["id"])
        for node in self.order:
            ids = blocked.get(tokens_of(self.raw.get(node.key, {})).get(hc.TOKEN_ROLE, "").lower())
            have = self.listing(node.key)
            failed = have.failures() if have else []
            node.alert = ("blocked " + " ".join(f"#{n}" for n in ids)) if ids else \
                ("MCP failed: " + ", ".join(failed)) if failed else ""

    def node(self, key):
        return next((n for n in self.order if n.key == key), None)

    def message_for(self, key):
        if key.startswith("ws:"):
            return ""
        cached = self.messages.get(key)
        if cached and time.monotonic() - cached[0] < POLL_SECONDS:
            return cached[1]
        text = last_message(hc.read_text(key, lines=40))
        self.messages[key] = (time.monotonic(), text)
        return text

    def lanes(self, width):
        """[(node, counts or None)] for the activity plot."""
        window = activity.WINDOWS[self.window]
        now = time.time()
        stamp = (window, width, int(now), id(self.roots), self.selected)
        if self._lanes_cache[0] == stamp:
            return self._lanes_cache[1]  # animation frames redraw far more often than this changes
        if self.overview:
            groups = [(root, [n.key for n in self._subtree(root)]) for root in self.roots]
        else:
            groups = [(n, [n.key]) for n in self.order]
        nodes = [g[0] for g in groups]
        count = views.activity_spark_width([(n, None) for n in nodes], width) or 1
        out = []
        for node, keys in groups:
            if not any(self.activity.has_history(k) for k in keys):
                out.append((node, None))
                continue
            times = [t for k in keys for t in self.activity.times(k)]
            out.append((node, activity.buckets(times, now, window, count)))
        self._lanes_cache = (stamp, out)
        return out

    def _subtree(self, node):
        out = []
        for child in node.children:
            out.append(child)
            out.extend(self._subtree(child))
        return out

    def flash(self, text):
        self.notice = (time.monotonic(), text)

    # ---- drawing ------------------------------------------------------------

    def put(self, y, x, text, attr=0):
        h, w = self.screen.getmaxyx()
        if y < 0 or y >= h or x >= w or x < 0:
            return
        text = text[: max(0, w - x - (1 if y == h - 1 else 0))]
        try:
            self.screen.addstr(y, x, text, attr)
        except curses.error:
            pass

    def effective_mode(self, width):
        if self.mode != "auto":
            return self.mode
        if self.overview:
            return "graph"  # spaces side by side; scrolls horizontally
        if width >= GRAPH_MIN_WIDTH and views.graph_width(self.roots) <= width:
            return "graph"
        return "cards"

    def draw(self):
        self.screen.erase()
        h, w = self.screen.getmaxyx()
        attr = self.styles
        mode = self.effective_mode(w)

        self.put(0, 1, "ALL SPACES" if self.overview else "AGENT MAP", curses.A_BOLD)
        tag = f"[{mode}]" if self.mode == "auto" else f"[{mode}*]"
        self.put(0, w - len(tag) - 1, tag, attr["dim"])
        self.put(1, 1, self.workspace_label, attr["accent"] | curses.A_BOLD)
        x = 1
        counts = {}
        for node in self.order:
            counts[node.status] = counts.get(node.status, 0) + 1
        needs = sum(1 for n in self.order if n.needs)
        if needs:
            self.put(2, x, f"!{needs}", attr["needs"])
            x += len(str(needs)) + 2
        for status in ("blocked", "working", "done", "idle"):
            if counts.get(status):
                text = f"{views.STATUS[status][0]}{counts[status]}"
                self.put(2, x, text, attr["status:" + status])
                x += len(text) + 1
        self.put(3, 0, "─" * w, attr["dim"])

        details = DETAILS_ROWS if self.show_details and h >= HEADER_ROWS + FOOTER_ROWS + DETAILS_ROWS + 8 else 0
        footer = FOOTER_ROWS if h > 12 else 0
        lanes, plot = [], 0
        boardl = self.board_lines(w) if not self.show_help and not self.error else []
        board_h = min(len(boardl), max(0, h - HEADER_ROWS - footer - details - MAP_MIN_ROWS))
        if self.show_activity and self.order and not self.show_help and not self.error:
            lanes = self.lanes(w)
            spare = h - HEADER_ROWS - footer - details - board_h - MAP_MIN_ROWS - 3  # title, axis, rule
            if spare >= min(MIN_LANES, len(lanes)):
                lanes = self._lane_window(lanes, spare)
                plot = len(lanes) + 3
            else:
                lanes = []
        top, bottom = HEADER_ROWS, h - footer - details - plot - board_h
        view_h = max(0, bottom - top)
        self.hits = []
        self.animating = False

        if self.skills_of and not self.node(self.skills_of):
            self.skills_of = None  # that agent is gone
        panel = self.skills_of and not self.show_help and not self.error
        if panel:
            details = plot = board_h = 0
            self.draw_skills(top, h - footer, w)
        elif self.show_help:
            details = 0
            self.draw_help(top, h - footer, w)
        elif self.error:
            self.put(top, 1, "herdr unavailable, retrying…", attr["status:blocked"])
            self.put(top + 1, 1, self.error, attr["dim"])
        elif not self.order:
            self.put(top, 1, "no spaces" if self.overview else "no agents in this space", attr["dim"])
            self.put(top + 2, 1, "start one with:", attr["dim"])
            self.put(top + 3, 1, "horchestra-team up", attr["dim"])
        else:
            renderer = {"cards": views.render_cards, "graph": views.render_graph,
                        "compact": views.render_compact}[mode]
            canvas, boxes = renderer(self.roots, w)
            frame = int(time.monotonic() / FRAME_SECONDS) if self.animate else 0
            if self.animate:
                working = {n.key for n in self.order if n.status == "working"}
                self.animating = views.animate_edges(canvas, working, frame)
            # Drawn over the working pulses: replies are rarer and short-lived.
            # Still shown (without motion) when animation is off, until they expire.
            flowing = self.draw_flows(canvas, frame)
            self.animating = self.animating or flowing
            self.blit(canvas, boxes, top, view_h, w)

        if board_h:
            self.draw_board(boardl, bottom, board_h)
        if plot:
            self.draw_activity(lanes, bottom + board_h, w)
        if details and not self.show_help:
            self.draw_details(h - footer - details, details, w)
        if footer:
            self.put(h - 2, 0, "─" * w, attr["dim"])
            self.put(h - 1, 0, "▌", attr["here"])
            stamp, notice = self.notice
            if notice and time.monotonic() - stamp < NOTICE_SECONDS:
                self.put(h - 1, 1, notice, attr["status:blocked"])
            else:
                self.put(h - 1, 1, "this space  ? keys" if self.overview else "this tab  ? keys", attr["dim"])
        self.last_draw = time.monotonic()
        self.screen.noutrefresh()
        curses.doupdate()

    def blit(self, canvas, boxes, top, view_h, w):
        """Draw the canvas, scrolled so the selected node is visible."""
        box = boxes.get(self.selected)
        if box:
            y0, y1, x0, x1 = box
            if y0 < self.scroll_y:
                self.scroll_y = y0
            elif y1 >= self.scroll_y + view_h:
                self.scroll_y = y1 - view_h + 1
            if x0 < self.scroll_x:
                self.scroll_x = x0
            elif x1 >= self.scroll_x + w:
                self.scroll_x = x1 - w + 1
        self.scroll_y = max(0, min(self.scroll_y, max(0, len(canvas.rows) - view_h)))
        self.scroll_x = max(0, min(self.scroll_x, max(0, canvas.width - w)))
        for row in range(view_h):
            cy = self.scroll_y + row
            for x, text, style in canvas.runs(cy, self.scroll_x, self.scroll_x + w):
                self.put(top + row, x - self.scroll_x, text, self.styles.get(style, 0))
        for key, (y, x0, x1) in canvas.buttons.items():  # before the cards: the first hit wins
            if 0 <= y - self.scroll_y < view_h:
                self.hits.append((top + y - self.scroll_y, top + y - self.scroll_y,
                                  x0 - self.scroll_x, x1 - self.scroll_x, "info:" + key))
        for key, (y0, y1, x0, x1) in boxes.items():
            self.hits.append((top + y0 - self.scroll_y, top + y1 - self.scroll_y,
                              x0 - self.scroll_x, x1 - self.scroll_x, key))

    def _lane_window(self, lanes, rows):
        """At most `rows` lanes, keeping the selected one in view."""
        if len(lanes) <= rows:
            return lanes
        keys = [n.key for n, _ in lanes]
        sel = self.selected
        if self.overview:
            node = self.node(sel)
            while node is not None and node.parent is not None:
                node = node.parent
            sel = node.key if node else sel
        i = keys.index(sel) if sel in keys else 0
        start = max(0, min(i - rows // 2, len(lanes) - rows))
        return lanes[start:start + rows]

    def board_lines(self, w):
        """[(text, attr)] for the tasks and cycle sections, under the agents."""
        attr, b, out = self.styles, self.board, []
        if self.overview or not b.root:
            return out
        out += self.decision_lines(w)
        if not self.show_board:
            return out
        items = b.task_items()
        if items and self.show_tasks:
            title = "TASKS" + ("  ↑↓ move · Esc hide" if self.focus == "tasks" else "  o")
            out.append(("── " + title + " " + "─" * w, attr["accent"] if self.focus == "tasks" else attr["dim"],
                        "board:tasks"))
            sel = min(self.board_sel["tasks"], len(items) - 1)
            start = max(0, min(sel - BOARD_TASK_ROWS + 1, len(items) - BOARD_TASK_ROWS))
            for i, task in enumerate(items[start:start + BOARD_TASK_ROWS], start):
                style = attr.get("status:" + {"open": "working", "blocked": "blocked"}.get(task.get("state"), "idle"), 0)
                if self.focus == "tasks" and i == sel:
                    # The selected task opens up over several lines, the rest stay one line each.
                    for part in board.task_block(task, w - 2, BOARD_TASK_OPEN_ROWS):
                        out.append((" " + part, curses.A_REVERSE, f"task:{i}"))
                else:
                    for part in board.task_block(task, w - 2, BOARD_TASK_LINES):
                        out.append((" " + part, style, f"task:{i}"))
        if b.cycle:
            c = b.cycle
            title = f"CYCLE {c['id']:03d} · {board.cycles.size(c)}" + (" · closed" if c["phase"] == "closed" else "")
            out.append(("── " + board.fit(title, w - 4) + " " + "─" * w,
                        attr["accent"] if self.focus == "cycle" else attr["dim"], "board:cycle"))
            if b.gate()[1]:
                # Above the graph: a short pane cuts the bottom, never this.
                what = cycles_gate(c).split(" (")[0]
                out.append((" " + board.fit(f"! approve {what}: y y", w - 2), attr["needs"]))
            if b.retro and "due in" not in b.retro:
                out.append((" " + board.fit(b.retro, w - 2), attr["dim"]))
            phases = board.cycle_phases(b)
            keys = [p["key"] for p in phases]
            if self.cycle_phase not in keys:
                current = next((p["key"] for p in phases if p["status"] == "now"), keys[-1] if keys else None)
                self.cycle_phase = current
            selected = self.cycle_phase if self.focus == "cycle" and not self.cycle_sub else None
            canvas, boxes = views.render_cycle(phases, w, selected)
            now = next((p["key"] for p in phases if p["status"] == "now"), None)
            if self.animate and now:
                frame = int(time.monotonic() / FRAME_SECONDS)
                self.animating = views.animate_edges(canvas, {now}, frame) or self.animating
            for y in range(len(canvas.rows)):
                spots = [(x0, x1, key) for key, (y0, y1, x0, x1) in boxes.items() if y0 <= y <= y1]
                out.append(("runs", canvas.runs(y), spots))
            if self.focus == "cycle" and self.cycle_sub:
                subs = b.subtask_items()
                sel = min(self.board_sel["cycle"], max(0, len(subs) - 1))
                for i, s in enumerate(subs[:BOARD_SUBTASK_ROWS]):
                    line = board.fit(f"{s['n']} {s['owner']:<10}{s['status']:<9}{s['deliverable']}", w - 2)
                    out.append((" " + line, curses.A_REVERSE if i == sel else 0, f"sub:{i}"))
        items = board.explore_items(b)
        title = "EXPLORE" + (" · not decided" if items else " · none open")
        out.append(("── " + board.fit(title, w - 4) + " " + "─" * w,
                    attr["accent"] if self.focus == "explore" else attr["dim"], "board:explore"))
        sel = max(0, min(self.board_sel["explore"], len(items) - 1))
        start = max(0, sel - BOARD_EXPLORE_BOXES + 1)
        shown = items[start:start + BOARD_EXPLORE_BOXES]
        selected = items[sel]["key"] if items and self.focus == "explore" else None
        canvas, boxes = views.render_explore(shown, w, selected)
        for y in range(len(canvas.rows)):
            spots = [(x0, x1, key) for key, (y0, y1, x0, x1) in boxes.items() if y0 <= y <= y1]
            out.append(("runs", canvas.runs(y), spots))
        if len(items) > len(shown):
            out.append((f" +{len(items) - len(shown)} more: x, then ↑ ↓", attr["dim"], "board:explore"))
        if b.error:
            out.append((" " + board.fit(b.error, w - 2), attr["status:blocked"]))
        return out

    def draw_board(self, lines, y, rows):
        """Draw the sections and register their click targets in self.hits."""
        w = self.screen.getmaxyx()[1]
        for i, line in enumerate(lines[:rows]):
            text, style = line[0], line[1]
            target = line[2] if len(line) > 2 else None
            if text == "runs":  # a row of the cycle graph: [(x, text, style name)]
                for x, part, name in style:
                    self.put(y + i, x, part, self.styles.get(name, 0))
                for x0, x1, key in target or []:
                    self.hits.append((y + i, y + i, x0, x1, key))
            else:
                self.put(y + i, 0, text, style)
                if target:
                    self.hits.append((y + i, y + i, 0, w - 1, target))

    def draw_activity(self, lanes, y, w):
        self.put(y, 0, "─" * w, self.styles["dim"])
        canvas, boxes = views.render_activity(
            lanes, w, activity.window_label(activity.WINDOWS[self.window]), activity.sparkline)
        for row in range(len(canvas.rows)):
            for x, text, style in canvas.runs(row):
                self.put(y + 1 + row, x, text, self.styles.get(style, 0))
        for key, (y0, y1, x0, x1) in boxes.items():
            self.hits.append((y + 1 + y0, y + 1 + y1, x0, x1, key))

    def draw_help(self, top, bottom, w):
        """Key list; descriptions that do not fit beside a key wrap below it."""
        attr = self.styles
        lines = help_lines(self.overview)
        key_w = max(len(k) for k, t in lines if t) + 2
        desc_x = 2 + key_w
        row = top
        for key, text in lines:
            if row >= bottom:
                break
            if text is None:
                self.put(row, 1, key, attr["accent"] | curses.A_BOLD)
                row += 1
                continue
            self.put(row, 2, key, curses.A_BOLD)
            if len(text) <= w - desc_x - 1:
                self.put(row, desc_x, text, attr["dim"])
                row += 1
                continue
            row += 1
            for part in wrap(text, max(8, w - 7), 2):
                if row >= bottom:
                    break
                self.put(row, 6, part, attr["dim"])
                row += 1

    def draw_details(self, y, rows, w):
        attr = self.styles
        if self.focus in ("tasks", "cycle", "explore"):
            return self.draw_board_details(y, rows, w)
        node = self.node(self.selected)
        pane = self.raw.get(self.selected, {})
        title = f" {node.name} " if node else " "
        self.put(y, 0, "─" * w, attr["dim"])
        self.put(y, 2, title, attr["accent"] | curses.A_BOLD)
        if not node:
            return
        if node.key.startswith("ws:"):
            self.put(y + 1, 1, f"space · {node.detail} · Enter to switch to it"[: w - 2], attr["dim"])
            return
        tokens = tokens_of(pane)
        status, since = self.since.get(node.key, (node.status, time.monotonic()))
        tab = self.tabs.get(pane.get("tab_id"), "") or pane.get("tab_id", "")
        line = f"{node.kind} · {views.STATUS[node.status][1]} {ago(time.monotonic() - since)} · tab {tab}"
        self.put(y + 1, 1, line[: w - 2], attr["dim"])
        row = y + 2
        label_w = 7
        fields = []
        if node.needs:
            fields.append(("needs", tokens.get(hc.TOKEN_STATUS) or "needs you", "needs"))
        elif tokens.get(hc.TOKEN_STATUS):
            fields.append(("status", tokens[hc.TOKEN_STATUS], "name"))
        if tokens.get(hc.TOKEN_TASK):
            fields.append(("task", tokens[hc.TOKEN_TASK], None))
        if tokens.get(hc.TOKEN_PROFILE):
            fields.append(("role", tokens[hc.TOKEN_PROFILE], None))
        role = tokens.get(hc.TOKEN_ROLE)
        if role and not self.overview:
            mine = self.board.tasks_for(role)
            if mine:
                fields.append(("tasks", "  ".join(f"#{t['id']} {t['text']}" for t in mine), None))
        message = self.message_for(node.key)
        if message:
            fields.append(("last", message, None))
        for label, text, style in fields:
            budget = y + rows - row
            if budget <= 0:
                break
            chunk = wrap(text, max(8, w - label_w - 2), min(2, budget))
            self.put(row, 1, label, attr["dim"])
            for i, part in enumerate(chunk):
                self.put(row + i, label_w + 1, part, attr.get(style, 0) if style else 0)
            row += len(chunk)

    def draw_board_details(self, y, rows, w):
        attr = self.styles
        if self.focus == "tasks":
            items = self.board.task_items()
            item = items[min(self.board_sel["tasks"], len(items) - 1)] if items else None
            title, fields = (f" task #{item['id']} ", board.task_fields(item)) if item else (" tasks ", [])
        elif self.focus == "explore":
            n = self.explore_selected()
            title = f" exploration {n:03d} · double-click: findings.md " if n else " explore "
            fields = board.explore_fields(self.board, n) or [("", "no open exploration")]
        elif not self.cycle_sub:
            phase = (self.cycle_phase or "phase:").split(":", 1)[1]
            title = f" {phase} · double-click: plan.md · Enter: subtasks "
            fields = board.phase_fields(self.board, phase) or [("", "no cycle")]
        else:
            subs = self.board.subtask_items()
            item = subs[min(self.board_sel["cycle"], len(subs) - 1)] if subs else None
            title = f" subtask {item['n']} " if item else " cycle "
            fields = board.subtask_fields(self.board, item["n"]) if item else [("", "no subtasks yet")]
        self.put(y, 0, "─" * w, attr["dim"])
        self.put(y, 2, title, attr["accent"] | curses.A_BOLD)
        row, label_w = y + 1, 7
        for n, (label, text) in enumerate(fields):
            budget = y + rows - row
            if budget <= 0:
                break
            # The last fields keep a line each; this one may use the rest of the box.
            keep = max(0, min(len(fields) - n - 1, budget - 1))
            chunk = wrap(text, max(8, w - label_w - 2), max(1, budget - keep))
            self.put(row, 1, label, attr["dim"])
            for i, part in enumerate(chunk):
                self.put(row + i, label_w + 1, part)
            row += len(chunk)

    # ---- input --------------------------------------------------------------

    def select(self, key):
        self.selected = key
        for node in self.order:
            node.selected = node.key == key

    def move(self, delta):
        keys = [n.key for n in self.order]
        if keys:
            i = keys.index(self.selected) if self.selected in keys else 0
            self.select(keys[max(0, min(len(keys) - 1, i + delta))])

    def toggle_fold(self):
        node = self.node(self.selected)
        if node and node.children:
            self.collapsed ^= {node.key}
            self.rebuild()

    def to_parent(self):
        node = self.node(self.selected)
        if node and node.parent:
            self.select(node.parent.key)

    def to_child(self):
        node = self.node(self.selected)
        if node and node.collapsed:
            self.toggle_fold()
        elif node and node.children:
            self.select(node.children[0].key)

    def activate(self):
        if not self.selected:
            return
        if self.selected.startswith("ws:"):
            hc.call_quiet("workspace", "focus", self.selected[3:])
        else:
            hc.focus_pane(self.selected)

    def zoom(self):
        """Open the selected agent's session in zoetrope, over its pane."""
        pane = self.raw.get(self.selected) or {}
        ref = pane.get("agent_session") if isinstance(pane.get("agent_session"), dict) else {}
        kind, session = pane.get("agent"), ref.get("value") if ref.get("kind") == "id" else None
        if not pane:
            self.flash("select an agent to zoom into")
            return
        if kind not in ZOOM_KINDS:
            self.flash("zoom works for Claude and Codex agents")
            return
        if not session:
            self.flash(f"no session id yet: herdr integration install {kind}")
            return
        base = ("plugin", "pane", "open",
                "--plugin", os.environ.get("HERDR_PLUGIN_ID", "horchestra"),
                "--entrypoint", "zoom",
                "--env", f"HORCHESTRA_ZOOM_KIND={kind}",
                "--env", f"HORCHESTRA_ZOOM_SESSION={session}")
        # An overlay covers the active pane (this map, since its key was just
        # pressed) and closing it returns here. Herdr refuses an overlay when
        # this pane is not the active one; a tab beside the agent still works.
        if hc.call_quiet(*base, "--placement", "overlay", "--focus") is not None:
            return
        workspace = pane.get("workspace_id") or self.workspace_id
        if hc.call_quiet(*base, "--placement", "tab", "--workspace", workspace, "--focus") is None:
            self.flash("could not open the zoom pane")

    def decision_lines(self, w):
        """The decisions waiting for the human: one block per kind, above everything else on the board."""
        attr, items = self.styles, self.board.decisions
        if not items:
            return []
        focused = self.focus == "decide"
        title = "DECIDE  ↑↓ · y y accept · n n reject · f files · Esc" if focused else "DECIDE  m"
        out = [("── " + board.fit(title, w - 4) + " " + "─" * w, attr["accent"] if focused else attr["needs"],
                "board:decide")]
        sel = min(self.board_sel["decide"], len(items) - 1)
        for i, item in enumerate(items):
            style = curses.A_REVERSE if focused and i == sel else attr["needs"]
            out.append((" " + board.fit("! " + board.decision_line(item), w - 2), style, f"decide:{i}"))
        return out

    def selected_decision(self):
        items = self.board.decisions
        return items[max(0, min(self.board_sel["decide"], len(items) - 1))] if items else None

    def decide(self, accept):
        """`y y` accepts, `n n` rejects the selected block: the human's decision, run as a command."""
        item = self.selected_decision()
        if item is None:
            self.flash("nothing waits for you to decide")
            return
        verb = "accept" if accept else "reject"
        what = (item["key"], verb)
        now = time.monotonic()
        if self.confirm_what != what or now - self.confirm > CONFIRM_SECONDS:
            self.confirm, self.confirm_what = now, what
            self.flash(f"press {'y' if accept else 'n'} again to {verb}: {board.decision_line(item)}")
            return
        self.confirm, self.confirm_what = 0.0, None
        try:
            proc = subprocess.run([sys.executable, TEAM, "--file", self.board.team_file, *item[verb]],
                                  capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.flash(f"{verb} failed: {exc}")
            return
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        self.flash((lines[-1] if lines else f"{verb}ed")[:200])
        self.board.decisions_at = 0.0  # look again now
        self.refresh()

    def approve(self):
        """`y` twice: the human approves the cycle's gate from the map."""
        b = self.board
        gate, human = b.gate()
        if not human:
            self.flash("nothing to approve: " + gate)
            return
        now = time.monotonic()
        if now - self.confirm > CONFIRM_SECONDS:
            self.confirm = now
            self.flash(f"press y again to approve: {cycles_gate(b.cycle)}")
            return
        self.confirm = 0.0
        env = {**os.environ, "HORCHESTRA_APPROVE_ROUTE": "map"}
        try:
            proc = subprocess.run([sys.executable, TEAM, "--file", b.team_file, "cycle", "approve"],
                                  capture_output=True, text=True, timeout=60, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.flash(f"approve failed: {exc}")
            return
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        self.flash((lines[-1] if lines else "approved")[:200])
        self.refresh()

    def explore_selected(self):
        """The number of the selected exploration, or None."""
        found = self.board.explorations
        return found[max(0, min(self.board_sel["explore"], len(found) - 1))]["id"] if found else None

    def view_args(self):
        """What `horchestra-team view` should open for the current selection."""
        b = self.board
        if self.focus == "cycle" and self.cycle_sub:
            subs = b.subtask_items()
            if subs:
                return ["subtask", str(subs[min(self.board_sel["cycle"], len(subs) - 1)]["n"])]
        elif self.focus == "cycle":
            plan = board.plan_rel(b)
            heading = board.plan_heading(b, (self.cycle_phase or "").partition(":")[2]) if plan else None
            return [plan] + (["--heading", heading] if heading else []) if plan else []
        elif self.focus == "explore":
            return board.explore_view(b, self.explore_selected())
        elif self.focus == "tasks":
            items = b.task_items()
            if items:
                return [items[min(self.board_sel["tasks"], len(items) - 1)].get("role", "")]
        else:
            role = tokens_of(self.raw.get(self.selected, {})).get(hc.TOKEN_ROLE)
            if role and role != "orchestrator":
                return [role]
        return []

    def view(self, what=None):
        """`f`: open herdr-file-viewer on the selection (diffs of what changed)."""
        if not self.board.team_file:
            self.flash("no team in this space")
            return
        try:
            proc = subprocess.run([sys.executable, TEAM, "--file", self.board.team_file, "view",
                                   *(self.view_args() if what is None else what)],
                                  capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.flash(f"file viewer: {exc}")
            return
        lines = (proc.stdout + proc.stderr).strip().splitlines()
        self.flash((lines[-1] if lines else "opened the file viewer")[:200])

    def redock(self, side):
        """Move this view (every map in the space, or the overview) to `side`.

        A detached toggle does the move: it closes this pane on the way.
        """
        mine = [p for p in self.panes if p.get("tab_id") == self.tab_id
                and p.get("pane_id") != self.own_pane and not tokens_of(p).get(hc.TOKEN_VIEW)]
        env = dict(os.environ, HERDR_WORKSPACE_ID=self.workspace_id,
                   HERDR_PANE_ID=(mine[0]["pane_id"] if mine else self.own_pane))
        argv = [sys.executable, TOGGLE, "--dock", side] + (["--overview"] if self.overview else [])
        try:
            subprocess.Popen(argv, env=env, cwd=os.path.dirname(TOGGLE), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.flash(f"could not move: {exc}")
            return
        self.flash(f"moving to the {side}…")

    def on_mouse(self):
        try:
            _, mx, my, _, bstate = curses.getmouse()
        except curses.error:
            return
        for button, step in (("BUTTON4_PRESSED", -1), ("BUTTON5_PRESSED", 1)):
            if bstate & getattr(curses, button, 0):
                if self.skills_of:
                    self.skills_top += step
                else:
                    self.move(step)
                return
        if not bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED):
            return
        key = next((k for y0, y1, x0, x1, k in self.hits if y0 <= my <= y1 and x0 <= mx <= x1), None)
        if key == "skills:fold":
            self.skills_all = not self.skills_all
            return
        if key == "skills:prompt":
            self.view_prompt()
            return
        if key is None or self.skills_of:
            return
        if key.startswith("info:"):
            self.focus = "map"
            self.select(key[5:])
            self.open_skills()
            return
        now = time.monotonic()
        repeat = self.last_click[1] == key and now - self.last_click[0] < 0.4
        self.last_click = (now, key)
        double = bool(bstate & curses.BUTTON1_DOUBLE_CLICKED) or repeat
        if self.click_board(key, double):
            return
        self.focus = "map"
        self.select(key)
        if double:
            self.activate()

    def click_board(self, key, double):
        """A click in the tasks or cycle section; False when `key` is an agent."""
        kind, _, value = key.partition(":")
        if kind == "board":
            self.focus = "map" if self.focus == value else value
            self.cycle_sub = False
        elif kind == "task":
            self.focus = "tasks"
            self.board_sel["tasks"] = int(value)
        elif kind == "decide":
            self.focus = "decide"
            self.board_sel["decide"] = int(value)
            if double:
                self.view(self.selected_decision()["view"])  # its files, in the file viewer
        elif kind == "phase":
            self.focus = "cycle"
            self.cycle_phase = key
            self.cycle_sub = False
            if double:
                self.view()  # the plan, rendered in the file viewer
        elif kind == "explore":
            self.focus = "explore"
            self.cycle_sub = False
            ids = [s["id"] for s in self.board.explorations]
            self.board_sel["explore"] = ids.index(int(value)) if int(value) in ids else 0
            if double:
                self.view()  # its findings, rendered in the file viewer
        elif kind == "sub":
            self.focus = "cycle"
            self.cycle_sub = True
            self.board_sel["cycle"] = int(value)
            if double:
                self.view()
        else:
            return False
        return True

    def handle(self, key):
        if self.show_help and key in (ord("?"), ord("q"), 27):
            self.show_help = False
            return True
        if self.skills_of and not self.show_help and self.handle_skills(key):
            return True
        if key == ord("?"):
            self.show_help = True
            return True
        if key == ord("q"):
            return False
        if key in (ord("o"), ord("c"), ord("x"), ord("m")):
            section = {ord("o"): "tasks", ord("c"): "cycle", ord("x"): "explore", ord("m"): "decide"}[key]
            self.focus = "map" if self.focus == section else section
            if section == "tasks":
                self.show_tasks = self.focus == "tasks"
            self.cycle_sub = False
            self.show_board = True
            return True
        if key == 27 and self.focus != "map":
            if self.focus == "cycle" and self.cycle_sub:
                self.cycle_sub = False
            else:
                if self.focus == "tasks":
                    self.show_tasks = False
                self.focus = "map"
            return True
        if self.focus == "cycle" and not self.cycle_sub:
            keys = [p["key"] for p in board.cycle_phases(self.board)] if self.board.cycle else []
            arrows = {curses.KEY_UP: -1, curses.KEY_LEFT: -1, ord("w"): -1, ord("a"): -1, ord("k"): -1,
                      ord("h"): -1, curses.KEY_DOWN: 1, curses.KEY_RIGHT: 1, ord("s"): 1, ord("d"): 1,
                      ord("j"): 1, ord("l"): 1}
            if key in arrows and keys:
                i = keys.index(self.cycle_phase) if self.cycle_phase in keys else 0
                self.cycle_phase = keys[max(0, min(len(keys) - 1, i + arrows[key]))]
                return True
            if key in (curses.KEY_ENTER, 10, 13) and self.board.subtask_items():
                self.cycle_sub = True
                return True
        if self.focus == "explore" and key in (curses.KEY_ENTER, 10, 13):
            self.view()
            return True
        if self.focus == "decide" and key in (ord("y"), ord("n")):
            self.decide(key == ord("y"))
            return True
        if self.focus == "decide" and key == ord("f"):
            item = self.selected_decision()
            if item:
                self.view(item["view"])
            return True
        if key == ord("y"):
            self.approve()
            return True
        if key == ord("f"):
            self.view()
            return True
        if key == ord("b"):
            self.show_board = not self.show_board
            self.focus = "map"
            return True
        if self.focus != "map" and key in (curses.KEY_UP, curses.KEY_DOWN, ord("w"), ord("s"), ord("k"), ord("j")):
            step = -1 if key in (curses.KEY_UP, ord("w"), ord("k")) else 1
            count = len({"tasks": self.board.task_items, "cycle": self.board.subtask_items,
                         "explore": lambda: self.board.explorations,
                         "decide": lambda: self.board.decisions}[self.focus]())
            self.board_sel[self.focus] = max(0, min(count - 1, self.board_sel[self.focus] + step))
            return True
        if key in (curses.KEY_UP, ord("w"), ord("k")):
            self.move(-1)
        elif key in (curses.KEY_DOWN, ord("s"), ord("j")):
            self.move(1)
        elif key in (curses.KEY_LEFT, ord("a"), ord("h")):
            self.to_parent()
        elif key in (curses.KEY_RIGHT, ord("d"), ord("l")):
            self.to_child()
        elif key in (curses.KEY_HOME, ord("g")):
            self.move(-len(self.order))
        elif key in (curses.KEY_END, ord("G")):
            self.move(len(self.order))
        elif key in (curses.KEY_ENTER, 10, 13):
            self.activate()
        elif key == ord(" "):
            self.toggle_fold()
        elif key == ord("v"):
            self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
            self.scroll_x = self.scroll_y = 0
        elif key == ord("e"):
            self.open_skills()
        elif key == ord("i"):
            self.show_details = not self.show_details
        elif key == ord("t"):
            self.show_activity = not self.show_activity
        elif key == ord("["):
            self.window = max(0, self.window - 1)
        elif key == ord("]"):
            self.window = min(len(activity.WINDOWS) - 1, self.window + 1)
        elif key == ord("z"):
            self.zoom()
        elif key in DOCK_KEYS:
            self.redock(DOCK_KEYS[key])
        elif key == ord("r"):
            self.refresh()
        elif key == curses.KEY_MOUSE:
            self.on_mouse()
        elif key == curses.KEY_RESIZE:
            self.sync_size()
        return True

    # ---- loop ---------------------------------------------------------------

    def sync_size(self):
        """Follow pane resizes even if SIGWINCH never reaches curses."""
        try:
            size = os.get_terminal_size(sys.__stdout__.fileno())
        except OSError:
            return False
        if (size.lines, size.columns) == self.screen.getmaxyx():
            return False
        curses.resizeterm(size.lines, size.columns)
        return True

    def code_updated(self):
        """True once Horchestra's code changed and settled, and the new code compiles.

        A running map keeps the code it started with, so after an update it
        would miss new sections and keys. A stamp must hold for one poll (a
        `git pull` writes many files) before the map restarts on it.
        """
        now = code_stamp(self.code_dir)
        if now == self.code or now == self.code_bad:
            self.code_new = None
            return False
        if now != self.code_new:
            self.code_new = now
            return False
        if not compiles(self.code_dir):
            self.code_bad = now
            return False
        return True

    def run(self):
        self.watcher.start()
        self.refresh()
        self.draw()
        while True:
            key = self.screen.getch()
            if key != -1:
                if not self.handle(key):
                    return None
                self.draw()
                continue
            if time.monotonic() - self.code_checked >= POLL_SECONDS:
                self.code_checked = time.monotonic()
                if self.code_updated():
                    return RESTART
            if self.sync_size():
                self.draw()
            if self.animating and time.monotonic() - self.last_draw >= FRAME_SECONDS:
                self.draw()
            if self.watcher.changed.is_set():
                time.sleep(DEBOUNCE_SECONDS)
                self.watcher.changed.clear()
                self.refresh()
                self.draw()
            elif time.monotonic() - self.last_refresh >= POLL_SECONDS:
                self.refresh()
                self.draw()


def assigned_skills(root, role):
    """What Horchestra gives `role`: its kit and profile skills, and the ones it is denied."""
    out = {"kit": [], "typed": [], "own": [], "uses": [], "denied": []}
    if not role or not root:
        return out
    try:
        import kit
        import roles
        import team
        data = team.load(os.path.join(root, board.TEAM_FILE))
        member = next((m for m in data.get("member", []) if m.get("role") == role), None)
        audience = "orchestrator" if role == team.ORCHESTRATOR else team.audience_of(member or {})
        if team.kit_dirs(data, audience):
            base = kit.skills_dir(team.STATE_DIR, audience)
            for name in kit.names(team.STATE_DIR, audience):
                typed = skillset.typed_only(os.path.join(base, name))
                out["typed" if typed else "kit"].append(name)
        if member:
            profile = roles.load(root, data, member, extra_skills=out["kit"])
            out.update(own=profile.own_skills, uses=profile.allowed, denied=profile.all_denied)
    except Exception:  # a broken team.toml or role must not take the map down
        pass
    return out


def cycles_gate(state):
    amendment = board.cycles.pending_amendment(state)
    if amendment:
        return f"amendment A{amendment['n']}"
    return board.cycles.human_gate(state) or "the gate"


def make_styles():
    """Map views.py style names to curses attributes."""
    rich = curses.COLORS >= 256
    palette = {
        1: curses.COLOR_YELLOW,   # working
        2: curses.COLOR_RED,      # blocked / needs you
        3: curses.COLOR_GREEN,    # done, codex
        4: -1,                    # idle / default
        5: curses.COLOR_CYAN,     # this tab, accent
        6: 208 if rich else curses.COLOR_RED,      # claude orange
        7: curses.COLOR_BLUE,     # gemini
        8: curses.COLOR_MAGENTA,  # pi
    }
    for pair, color in palette.items():
        curses.init_pair(pair, color, -1)
    cp, bold, dim = curses.color_pair, curses.A_BOLD, curses.A_DIM
    return {
        None: 0,
        "dim": dim,
        "name": bold,
        "selname": bold | curses.A_REVERSE,
        "selrow": curses.A_REVERSE,
        "rail": dim,
        "border": dim,
        "here": cp(5),
        "sel": bold,
        "sel_here": cp(5) | bold,
        "accent": cp(5),
        "needs": cp(2) | bold,
        "status:working": cp(1) | bold,
        "status:blocked": cp(2) | bold,
        "status:done": cp(3) | bold,
        "status:idle": dim,
        "status:unknown": dim,
        "flow": cp(1),
        "pulse": cp(1) | bold,
        "reply": cp(3),
        "reply_pulse": cp(3) | bold,
        "alert": cp(2),
        "alert_pulse": cp(2) | bold,
        "message": cp(8),
        "message_pulse": cp(8) | bold,
        "kind:claude": cp(6) | bold,
        "kind:codex": cp(3) | bold,
        "kind:gemini": cp(7) | bold,
        "kind:pi": cp(8) | bold,
        "kind:other": bold,
    }


def setup(screen, overview=False):
    curses.curs_set(0)
    curses.use_default_colors()
    curses.mousemask(curses.ALL_MOUSE_EVENTS)
    curses.mouseinterval(0)
    screen.timeout(int(FRAME_SECONDS * 1000))
    screen.keypad(True)
    app = App(screen, overview=overview)
    app.styles = make_styles()
    return app.run()


def main():
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    # Inherited LINES/COLUMNS would pin curses to the launch size and make it
    # ignore pane resizes; always ask the terminal instead.
    os.environ.pop("LINES", None)
    os.environ.pop("COLUMNS", None)
    curses.use_env(False)
    try:
        result = curses.wrapper(setup, "--all" in sys.argv[1:])
    except KeyboardInterrupt:
        return
    if result == RESTART:
        # curses has restored the terminal; start over on the new code, in
        # the same pane (sockets close on exec).
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]])


if __name__ == "__main__":
    main()
