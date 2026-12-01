"""Pure layouts for the agent map: compact rows, cards, and a top-down graph.

Renderers draw onto a Canvas of (char, style) cells and return the canvas
plus each node's bounding box. Styles are symbolic names that the curses
front end maps to attributes, so layouts can be tested as plain text.
"""

# kind -> (icon, style)
KINDS = {
    "claude": ("✻", "kind:claude"),
    "codex": ("◆", "kind:codex"),
    "gemini": ("✦", "kind:gemini"),
    "agy": ("✦", "kind:gemini"),
    "antigravity": ("✦", "kind:gemini"),
    "pi": ("π", "kind:pi"),
    "omp": ("π", "kind:pi"),
    "opencode": ("◇", "kind:other"),
    "cursor": ("◈", "kind:other"),
    "copilot": ("◎", "kind:other"),
    "shell": ("$", "dim"),
    "space": ("◼", "accent"),
}
DEFAULT_KIND = ("▪", "kind:other")

# status -> (glyph, short word)
STATUS = {
    "working": ("●", "working"),
    "blocked": ("▲", "blocked"),
    "done": ("✓", "done"),
    "idle": ("○", "idle"),
    "unknown": ("·", "?"),
}

GRAPH_GAP = 2
GRAPH_LEVEL = 6  # 4 box rows + 2 connector rows
CARD_INDENT = 3


class NodeView:
    """Display data for one agent, independent of Herdr's JSON."""

    __slots__ = ("key", "name", "kind", "status", "detail", "needs", "here",
                 "selected", "collapsed", "children", "parent", "alert")

    def __init__(self, key, name, kind, status, detail="", needs=False, here=False):
        self.key = key
        self.name = name
        self.kind = kind
        self.status = status if status in STATUS else "unknown"
        self.detail = detail
        self.needs = needs
        self.alert = ""  # e.g. a blocked task: shown in red
        self.here = here
        self.selected = False
        self.collapsed = False
        self.children = []
        self.parent = None

    @property
    def icon(self):
        return KINDS.get(self.kind, DEFAULT_KIND)

    def shown_children(self):
        return [] if self.collapsed else self.children

    def hidden_count(self):
        return sum(1 + c.hidden_count() for c in self.children) if self.collapsed else 0


def subtree_count(node):
    return sum(1 + subtree_count(c) for c in node.children)


class Canvas:
    def __init__(self, width):
        self.width = max(1, width)
        self.rows = []
        # [(child key, [(y, x), ...])]: each parent->child edge, parent end first.
        self.edges = []
        self.buttons = {}  # node key -> (y, x0, x1): its INFO_BUTTON

    def ensure(self, y):
        while len(self.rows) <= y:
            self.rows.append([[" ", None] for _ in range(self.width)])

    def put(self, y, x, text, style=None):
        if y < 0:
            return
        self.ensure(y)
        row = self.rows[y]
        for i, ch in enumerate(text):
            if 0 <= x + i < self.width:
                row[x + i] = [ch, style]

    def get(self, y, x):
        if 0 <= y < len(self.rows) and 0 <= x < self.width:
            return self.rows[y][x][0]
        return " "

    def runs(self, y, x0=0, x1=None):
        """[(x, text, style)] for row y between columns x0 and x1."""
        if y >= len(self.rows):
            return []
        row = self.rows[y][x0:x1]
        out = []
        for i, (ch, style) in enumerate(row):
            if out and out[-1][2] == style:
                out[-1][1] += ch
            else:
                out.append([x0 + i, ch, style])
        return [tuple(r) for r in out]

    def text(self):
        return "\n".join("".join(c[0] for c in row).rstrip() for row in self.rows)


def _fit(text, width):
    if width <= 0:
        return ""
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def shown_detail(node):
    """(text, style) worth showing unasked: only what someone has to act on."""
    if node.needs:
        return "! " + node.detail, "needs"
    if node.alert:
        return "! " + node.alert, "needs"
    if node.status == "blocked":
        return node.detail, "status:blocked"
    if node.kind == "space":
        return node.detail, "dim"
    return "", None


INFO_BUTTON = "[+]"  # opens what the agent runs with


def _info_button(canvas, node, y, x):
    if node.kind != "space":
        canvas.put(y, x, INFO_BUTTON, "accent")
        canvas.buttons[node.key] = (y, x, x + len(INFO_BUTTON) - 1)


def _border_style(node):
    if node.selected:
        return "sel_here" if node.here else "sel"
    return "here" if node.here else "border"


# ---- compact ---------------------------------------------------------------


def render_compact(roots, width):
    canvas, boxes, y = Canvas(width), {}, 0

    def walk(node, prefix, last, depth):
        nonlocal y
        if depth:
            rail, top = 1 + len(prefix), boxes[node.parent.key][0] + 1
            canvas.edges.append((node.key, [(ry, rail) for ry in range(top, y + 1)] + [(y, rail + 1)]))
        lead = "" if depth == 0 else prefix + ("└─ " if last else "├─ ")
        x = 1
        if node.selected:
            canvas.put(y, 0, " " * width, "selrow")
        if node.here:
            canvas.put(y, 0, "▌", "here")
        canvas.put(y, x, lead, "rail")
        x += len(lead)
        glyph, _ = STATUS[node.status]
        canvas.put(y, x, glyph, "status:" + node.status)
        icon, icon_style = node.icon
        canvas.put(y, x + 2, icon, icon_style)
        name = node.name + (f" +{node.hidden_count()}" if node.collapsed and node.children else "")
        canvas.put(y, x + 4, _fit(name, width - x - 4), "selname" if node.selected else "name")
        rest = width - (x + 5 + len(name))
        detail, style = shown_detail(node)
        if detail and rest > 3:
            canvas.put(y, x + 5 + len(name), _fit(detail, rest), style)
        boxes[node.key] = (y, y, 0, width - 1)
        y += 1
        child_prefix = "" if depth == 0 else prefix + ("   " if last else "│  ")
        kids = node.shown_children()
        for i, child in enumerate(kids):
            walk(child, child_prefix, i == len(kids) - 1, depth + 1)

    for root in roots:
        walk(root, "", True, 0)
    return canvas, boxes


# ---- cards -----------------------------------------------------------------


def _card(canvas, node, y, x, w):
    style = _border_style(node)
    inner = w - 2
    canvas.put(y, x, "╭" + "─" * inner + "╮", style)
    _info_button(canvas, node, y, x + w - 5)
    # Line 1: icon + name on the left, status on the right.
    glyph, word = STATUS[node.status]
    right = f"{glyph} {word}" if inner >= 20 else glyph
    icon, icon_style = node.icon
    canvas.put(y + 1, x, "│", style)
    canvas.put(y + 1, x + 1, " " * inner, None)
    canvas.put(y + 1, x + 2, icon, icon_style)
    name_w = inner - len(right) - 5
    canvas.put(y + 1, x + 4, _fit(node.name, name_w), "selname" if node.selected else "name")
    canvas.put(y + 1, x + w - 1 - len(right) - 1, right, "status:" + node.status)
    canvas.put(y + 1, x + w - 1, "│", style)
    # Line 2, only when someone has to act: needs-you, a blocked task or agent.
    detail, detail_style = shown_detail(node)
    rows = 4 if detail else 3
    if detail:
        canvas.put(y + 2, x, "│" + " " * inner + "│", style)
        canvas.put(y + 2, x + 2, _fit(detail, inner - 2), detail_style)
    # Bottom: a tee where the child rail leaves, or a folded count.
    bottom = "╰" + "─" * inner + "╯"
    if node.shown_children():
        bottom = "╰┬" + "─" * (inner - 1) + "╯"
    elif node.collapsed and node.children:
        tag = f" +{node.hidden_count()} "
        bottom = "╰─" + tag + "─" * max(0, inner - 1 - len(tag)) + "╯"
    canvas.put(y + rows - 1, x, bottom, style)
    return rows


def render_cards(roots, width):
    canvas, boxes = Canvas(width), {}

    def walk(node, x, y):
        w = max(12, width - x)
        rows = _card(canvas, node, y, x, w)
        boxes[node.key] = (y, y + rows - 1, x, x + w - 1)
        y += rows
        kids = node.shown_children()
        rail = x + 1
        last_join = y
        for child in kids:
            for ry in range(last_join, y + 1):
                canvas.put(ry, rail, "│", "rail")
            canvas.put(y, rail, "├─", "rail")
            top = boxes[node.key][1]
            canvas.edges.append((child.key, [(ry, rail) for ry in range(top, y + 1)] + [(y, rail + 1)]))
            last_join = y + 1
            y = walk(child, x + CARD_INDENT, y)
        if kids:
            # The last child's join becomes an elbow; clear the rail below it.
            join = boxes[kids[-1].key][0]
            canvas.put(join, rail, "└", "rail")
            for ry in range(join + 1, y):
                if canvas.get(ry, rail) == "│":
                    canvas.put(ry, rail, " ", None)
        return y

    y = 0
    for i, root in enumerate(roots):
        if i:
            y += 1
        y = walk(root, 0, y)
    return canvas, boxes


# ---- graph -----------------------------------------------------------------


def _box_width(node):
    glyph, word = STATUS[node.status]
    status = len("! needs you") if node.needs else len(word) + 2
    return max(12, min(22, max(len(node.name) + 6, status + 4)))


def graph_width(roots):
    widths = [_subtree_width(r) for r in roots]
    return sum(widths) + GRAPH_GAP * 2 * max(0, len(widths) - 1) + 2


def _subtree_width(node):
    kids = node.shown_children()
    own = _box_width(node)
    if not kids:
        return own
    return max(own, sum(_subtree_width(c) for c in kids) + GRAPH_GAP * (len(kids) - 1))


def render_graph(roots, width):
    total = graph_width(roots)
    canvas, boxes = Canvas(max(width, total)), {}

    def place(node, x0, depth):
        sw = _subtree_width(node)
        bw = _box_width(node)
        bx = x0 + (sw - bw) // 2
        y = depth * GRAPH_LEVEL
        _graph_box(canvas, node, y, bx, bw)
        boxes[node.key] = (y, y + 3, bx, bx + bw - 1)
        center = bx + bw // 2
        kids = node.shown_children()
        if not kids:
            return center
        kids_w = sum(_subtree_width(c) for c in kids) + GRAPH_GAP * (len(kids) - 1)
        cx = x0 + (sw - kids_w) // 2
        centers = []
        for child in kids:
            centers.append(place(child, cx, depth + 1))
            cx += _subtree_width(child) + GRAPH_GAP
        canvas.put(y + 3, center, "┬", _border_style(node))
        canvas.put(y + 4, center, "│", "rail")
        bar = y + 5
        lo, hi = min(centers + [center]), max(centers + [center])
        canvas.put(bar, lo, "─" * (hi - lo + 1), "rail")
        for c in centers:
            canvas.put(bar, c, "┬", "rail")
        if len(centers) == 1 and centers[0] == center:
            canvas.put(bar, center, "│", "rail")
        else:
            canvas.put(bar, lo, "┌" if lo in centers else "└", "rail")
            canvas.put(bar, hi, "┐" if hi in centers else "┘", "rail")
            canvas.put(bar, center, "┼" if center in centers else "┴", "rail")
        for child, c in zip(kids, centers):
            canvas.put(boxes[child.key][0], c, "┴", _border_style(child))
            step = 1 if c >= center else -1
            path = [(y + 3, center), (y + 4, center)]
            path += [(bar, bx_) for bx_ in range(center, c + step, step)]
            canvas.edges.append((child.key, path + [(boxes[child.key][0], c)]))
        return center

    x = 1 + max(0, (canvas.width - total) // 2)
    for root in roots:
        place(root, x, 0)
        x += _subtree_width(root) + GRAPH_GAP * 2
    return canvas, boxes


def _graph_box(canvas, node, y, x, w):
    style = _border_style(node)
    inner = w - 2
    canvas.put(y, x, "╭" + "─" * inner + "╮", style)
    _info_button(canvas, node, y, x + w - 4)
    icon, icon_style = node.icon
    name = _fit(node.name, inner - 4)
    label_x = x + 1 + (inner - len(name) - 2) // 2
    canvas.put(y + 1, x, "│" + " " * inner + "│", style)
    canvas.put(y + 1, label_x, icon, icon_style)
    canvas.put(y + 1, label_x + 2, name, "selname" if node.selected else "name")
    glyph, word = STATUS[node.status]
    status = f"{glyph} {word}"
    if node.needs:
        status = "! needs you"
    elif node.alert:
        status = "! " + node.alert
    elif node.collapsed and node.children:
        status += f" +{node.hidden_count()}"
    status = _fit(status, inner)
    canvas.put(y + 2, x, "│" + " " * inner + "│", style)
    canvas.put(y + 2, x + 1 + (inner - len(status)) // 2, status,
               "needs" if node.needs or node.alert else "status:" + node.status)
    canvas.put(y + 3, x, "╰" + "─" * inner + "╯", style)


# ---- cycle graph ------------------------------------------------------------

CYCLE_BOX_ROWS = 3  # side by side
CYCLE_STACK_ROWS = 2  # stacked: just the titled frame, plus the current phase's line
CYCLE_MIN_BOX = 18  # narrower than this per box, the phases stack vertically


def _cycle_box(canvas, item, y, x, w, selected, rows):
    """A phase: its name, and in the current one a line on what it is doing."""
    style = "sel_here" if selected and item["status"] == "now" else "sel" if selected else \
        "here" if item["status"] == "now" else "border"
    inner = w - 2
    glyph = item.get("glyph") or {"done": "✓", "now": "◉", "next": "○"}[item["status"]]
    canvas.put(y, x, "╭" + "─" * inner + "╮", style)
    title = _fit(f" {glyph} {item['title']} ", inner - 2)
    canvas.put(y, x + 2, title, "selname" if selected else "name")
    for i in range(1, rows - 1):
        canvas.put(y + i, x, "│" + " " * inner + "│", style)
    canvas.put(y + rows - 1, x, "╰" + "─" * inner + "╯", style)
    if item["note"]:
        canvas.put(y + 1, x + 2, _fit(item["note"], inner - 2), "needs" if item["human"] else "name")


def render_cycle(phases, width, selected=None):
    """Phase boxes joined by arrows: left to right when wide, stacked when narrow.

    canvas.edges holds the arrow into each phase (key "phase:<name>"), so the
    map can run a pulse into the current one.
    """
    canvas = Canvas(width)
    boxes = {}
    n = len(phases)
    if not n:
        return canvas, boxes
    gap = 4
    across = (width - 2 - gap * (n - 1)) // n
    if across >= CYCLE_MIN_BOX:
        for i, item in enumerate(phases):
            x = 1 + i * (across + gap)
            _cycle_box(canvas, item, 0, x, across, item["key"] == selected, CYCLE_BOX_ROWS)
            boxes[item["key"]] = (0, CYCLE_BOX_ROWS - 1, x, x + across - 1)
            if i:
                canvas.put(1, x - gap, "─" * (gap - 1) + "▶", "dim")
                canvas.edges.append((item["key"], [(1, x - gap + j) for j in range(gap)]))
        return canvas, boxes
    w = max(12, width - 2)
    y = 0
    for i, item in enumerate(phases):
        rows = CYCLE_STACK_ROWS + bool(item["note"])
        if i:
            mid = 1 + w // 2
            canvas.put(y - 1, mid, "▼", "dim")
            canvas.edges.append((item["key"], [(y - 1, mid)]))
        _cycle_box(canvas, item, y, 1, w, item["key"] == selected, rows)
        boxes[item["key"]] = (y, y + rows - 1, 1, w)
        y += rows  # the arrow sits in the bottom border
    return canvas, boxes


def render_explore(items, width, selected=None):
    """Explorations, one box each, stacked: they run beside each other, not in order."""
    canvas, boxes = Canvas(width), {}
    w = max(12, width - 2)
    for i, item in enumerate(items):
        y = i * CYCLE_BOX_ROWS
        _cycle_box(canvas, item, y, 1, w, item["key"] == selected, CYCLE_BOX_ROWS)
        boxes[item["key"]] = (y, y + CYCLE_BOX_ROWS - 1, 1, w)
    return canvas, boxes


# ---- live edges ------------------------------------------------------------

HEAVY = str.maketrans("│─┬┴┼┌┐└┘├┤╭╮╰╯", "┃━┳┻╋┏┓┗┛┣┫┏┓┗┛")
PULSE_PERIOD = 6  # cells between pulses
PULSE_LENGTH = 2


def route(canvas, src, dst):
    """Cells from node `src` to node `dst` along the drawn edges, or [].

    Climbs from `src` to the nearest common ancestor (edges walked child ->
    parent), then descends to `dst`. Empty when either end is hidden (a
    folded subtree draws no edge) or the two are not connected.
    """
    edges = dict(canvas.edges)
    above = []
    node = dst
    while node is not None:
        above.append(node)
        node = node.parent
    up, node = [], src
    while node is not None and node not in above:
        up.append(node)
        node = node.parent
    if node is None:
        return []
    down = above[: above.index(node)]
    cells = []
    for n in up:
        if n.key not in edges:
            return []
        cells += list(reversed(edges[n.key]))
    for n in reversed(down):
        if n.key not in edges:
            return []
        cells += edges[n.key]
    out = []
    for cell in cells:  # a shared joint appears once
        if not out or out[-1] != cell:
            out.append(cell)
    return out


def animate_path(canvas, path, frame, style):
    """Run pulses along `path` (first cell first) in `<style>` / `<style>_pulse`."""
    for i, (y, x) in enumerate(path):
        if 0 <= y < len(canvas.rows) and 0 <= x < canvas.width:
            ch = canvas.rows[y][x][0]
            if ch == " ":
                continue
            if (i - frame) % PULSE_PERIOD < PULSE_LENGTH:
                canvas.rows[y][x] = [ch.translate(HEAVY), style + "_pulse"]
            else:
                canvas.rows[y][x] = [ch, style]
    return bool(path)


def animate_edges(canvas, active, frame):
    """Light up the edges into `active` child keys; a pulse runs parent -> child.

    Edge cells take the "flow" style; every PULSE_PERIOD cells a short run
    turns heavy in "pulse" style, shifted one cell per frame.
    """
    lit = {}
    for key, path in canvas.edges:
        if key not in active:
            continue
        for i, cell in enumerate(path):
            pulse = (i - frame) % PULSE_PERIOD < PULSE_LENGTH
            lit[cell] = lit.get(cell, False) or pulse
    for (y, x), pulse in lit.items():
        if 0 <= y < len(canvas.rows) and 0 <= x < canvas.width:
            ch = canvas.rows[y][x][0]
            if ch == " ":
                continue
            canvas.rows[y][x] = [ch.translate(HEAVY), "pulse"] if pulse else [ch, "flow"]
    return bool(lit)


# ---- activity plot ---------------------------------------------------------


def render_activity(lanes, width, window_text, spark):
    """One row per lane: status, name, and an activity sparkline.

    `lanes` is [(node, counts or None)]: None means no history for that agent.
    `spark(counts, peak)` turns counts into characters; one peak is shared by
    every lane so their heights compare. Returns the canvas and lane boxes.
    """
    canvas, boxes = Canvas(width), {}
    canvas.put(0, 1, "ACTIVITY", "accent")
    hint = f"last {window_text}  [ ]"
    canvas.put(0, max(10, width - len(hint) - 1), hint, "dim")
    name_w, spark_x, spark_w = _activity_columns(lanes, width)
    peak = max([max(c) for _, c in lanes if c] + [0])
    for i, (node, counts) in enumerate(lanes):
        y = 1 + i
        glyph, _ = STATUS[node.status]
        canvas.put(y, 1, glyph, "status:" + node.status)
        canvas.put(y, 3, _fit(node.name, name_w), "selname" if node.selected else "name")
        if counts is None:
            canvas.put(y, spark_x, _fit("no history yet", spark_w), "dim")
        elif spark_w:
            canvas.put(y, spark_x, spark(counts[-spark_w:], peak), node.icon[1])
        boxes[node.key] = (y, y, 0, width - 1)
    axis = 1 + len(lanes)
    if spark_w >= 10:
        canvas.put(axis, spark_x, "-" + window_text, "dim")
        canvas.put(axis, spark_x + spark_w - 3, "now", "dim")
    return canvas, boxes


def _activity_columns(lanes, width):
    """(name width, sparkline x, sparkline width) for render_activity."""
    names = [len(node.name) for node, _ in lanes] or [4]
    name_w = max(4, min(max(names), 14, max(6, width // 4)))
    spark_x = 3 + name_w + 1
    return name_w, spark_x, max(0, width - spark_x - 1)


def activity_spark_width(lanes, width):
    """How many slices render_activity draws per lane at this width."""
    return _activity_columns(lanes, width)[2]
