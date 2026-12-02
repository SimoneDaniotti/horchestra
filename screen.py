"""Reading a permission prompt off an agent's screen."""

import re

# A permission menu line: optional cursor, number, label ("> 1. Yes, run command").
PROMPT_OPTION_RE = re.compile(r"^\s*(?:│\s*)?([>❯›])?\s*(\d)\.\s+(\S.*?)\s*│?\s*$")

PROMPT_CONTEXT = 80  # lines above the menu searched for the request
PROMPT_CHARS = 500  # longer requests go to a file, which the notice names
# A line of the request that stands for lines the screen does not show, e.g. "⋯ (59 lines hidden)" or "… +12 lines".
HIDDEN_RE = re.compile(r"[\[(]?([…⋯.]+ ?)?[\[(]*([+…⋯.]+ ?)?[\d,]+ (more |hidden )?lines?"
                       r"( (hidden|omitted|collapsed|not shown|truncated|more))?[\])]*(\s*\(.*to .*\))?"
                       r"|[\[(…⋯ .]*(truncated|output omitted)[\])…⋯ .]*", re.I)

BOX_TOP_RE = re.compile(r"[╭┌].*|[─━═]{20,}")


def permission_prompt(text):
    """(request, options, cursor, unseen) when `text` ends on a permission prompt, else None.

    `unseen` says why part of the request is not on screen ("" when all of it
    is): then nobody can judge it from here, so it is never approved from here.

    A prompt is a numbered menu whose first option is "Yes" (Claude and
    Antigravity both draw one); `options` maps number -> label, `cursor` is
    the highlighted number and `request` the lines above the menu.
    """
    lines = text.rstrip().splitlines()
    options, cursor, first = {}, None, None
    for i, line in enumerate(lines):
        m = PROMPT_OPTION_RE.match(line)
        if not m:
            continue
        number = int(m.group(2))
        if number == 1:
            options, cursor, first = {}, None, i  # the last menu on screen wins
        if first is None:
            continue
        options[number] = m.group(3).strip()
        if m.group(1):
            cursor = number
    if first is None or not options.get(1, "").lower().startswith("yes"):
        return None
    above, unseen = [], "its start is not on screen"
    for line in reversed(lines[max(0, first - PROMPT_CONTEXT):first]):
        line = line.strip().strip("│").strip()
        if BOX_TOP_RE.fullmatch(line):  # the prompt's own box: a command's --- or === does not end the request
            if above:
                unseen = ""
                break
            continue
        above.insert(0, line)
    if not unseen and any(HIDDEN_RE.fullmatch(line) for line in above):
        unseen = "lines of it are hidden"
    return " ".join(part for part in above if part), options, cursor or 1, unseen


def _always_option(options):
    return next((n for n, label in sorted(options.items())
                 if n > 1 and label.lower().startswith("yes") and ("always" in label.lower()
                                                                   or "don't ask" in label.lower())), None)



# An agent asking whether it may use a folder: Claude when --add-dir names
# one it has not worked in, Antigravity for any new workspace folder.
FOLDER_TITLES = ("Adding a new directory:", "Accessing workspace:")
FOLDER_OPTION_RE = re.compile(r"^([>❯›])?\s*(?:\d\.\s+)?((?:No|Yes)\b.*)$")


def folder_question(text):
    """(folder, moves) when `text` ends on a folder-trust question, else None.

    `moves` are the arrow keys that bring the cursor to "Yes" ([] when it
    is there). Claude ignores an Enter sent together with them, so the
    caller presses Enter on its own once the cursor is seen on "Yes".
    A long folder may wrap over lines, so they are joined.
    """
    lines = [line.strip().strip("│").strip() for line in text.rstrip().splitlines()]
    starts = [i for i, line in enumerate(lines) if line in FOLDER_TITLES]
    if not starts:
        return None
    rest = lines[starts[-1] + 1:]
    while rest and not rest[0]:
        rest.pop(0)
    folder = []
    while rest and rest[0]:  # the folder, up to the first blank line
        folder.append(rest.pop(0))
    options, cursor = [], None
    for line in rest:
        m = FOLDER_OPTION_RE.match(line)
        if m:
            if m.group(1):
                cursor = len(options)
            options.append(m.group(2).lower())
    yes = next((i for i, label in enumerate(options) if label.startswith("yes")), None)
    if not folder or yes is None or cursor is None:
        return None
    step = "down" if yes > cursor else "up"
    return "".join(folder), [step] * abs(yes - cursor)
