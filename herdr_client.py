"""Thin, tolerant wrapper around the public Herdr CLI and event socket.

Only documented surfaces are used: the `herdr` CLI (via HERDR_BIN_PATH) for
reads and writes, and `events.subscribe` on the JSON socket purely as a
"something changed" signal. Event payloads are never parsed for state, and
unknown response fields are ignored, so new Herdr releases can add fields or
events without breaking this plugin.
"""

import json
import os
import socket
import subprocess
import threading
import time

HERDR = os.environ.get("HERDR_BIN_PATH") or "herdr"
SOURCE = "agentmap"

# Pane token contract (written by the orchestrator through `horchestra-tag`).
TOKEN_PARENT = "agentmap_parent"  # parent terminal_id (or pane_id)
TOKEN_ROLE = "agentmap_role"  # short display label, e.g. "FE"
TOKEN_VIEW = "agentmap_view"  # marks a pane running the map itself
TOKEN_TASK = "agentmap_task"  # member's task from team.toml (written by sync)
TOKEN_STATUS = "agentmap_status"  # member-reported progress line
TOKEN_NEEDS = "agentmap_needs"  # "1" while a member waits on the human
TOKEN_PROFILE = "agentmap_profile"  # member's role profile summary (written by sync)
TOKEN_SIGNAL = "agentmap_signal"  # "<report|needs|msg> <to pane or -> <epoch>": last report/message sent


class HerdrError(Exception):
    """A failed herdr call; `code` is Herdr's error code when it sent one."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _error_doc(text):
    """Herdr's `{"error": {...}}` line in CLI output, or None."""
    for line in reversed(text.strip().splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("error"), dict):
            return doc["error"]
    return None


def _raise_error(err):
    code = str(err.get("code") or "error")
    message = str(err.get("message") or "").strip()
    raise HerdrError(f"{code}: {message}" if message else code, code=code)


def call(*args, timeout=5.0):
    """Run a herdr CLI command and return its JSON `result` object."""
    try:
        proc = subprocess.run(
            [HERDR, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        # Herdr did not answer in time: same meaning as its own timeout error.
        raise HerdrError(f"timeout: herdr {' '.join(args[:2])} took over {timeout:g}s", code="timeout") from exc
    except OSError as exc:
        raise HerdrError(str(exc)) from exc
    out = proc.stdout.strip()
    if not out and proc.returncode == 0:
        return {}  # some write commands print nothing on success
    if not out:
        # Herdr reports failures as one JSON error line on stderr.
        err = _error_doc(proc.stderr)
        if err is not None:
            _raise_error(err)
        raise HerdrError(proc.stderr.strip() or f"exit {proc.returncode}")
    try:
        doc = json.loads(out.splitlines()[-1])
    except ValueError as exc:
        raise HerdrError(f"unparseable output: {out[:200]}") from exc
    if not isinstance(doc, dict):
        raise HerdrError("unexpected response")
    if "error" in doc:
        _raise_error(doc.get("error") if isinstance(doc.get("error"), dict) else {})
    result = doc.get("result")
    return result if isinstance(result, dict) else {}


def read_text(pane_id, lines=40, timeout=5.0, source="recent", fmt=None):
    """Recent plain-text output of a pane ('' on any failure).

    source="detection" reads the bottom screen whatever the human scrolled
    to; fmt="ansi" keeps the styling.
    """
    argv = [HERDR, "pane", "read", pane_id, "--source", source, "--lines", str(lines)]
    argv += ["--format", fmt] if fmt else []
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def call_quiet(*args, timeout=5.0):
    try:
        return call(*args, timeout=timeout)
    except HerdrError:
        return None


def integration_states():
    """{"claude": "current (v11)", "codex": "not installed", …} from `herdr integration status`; {} when it fails."""
    try:
        proc = subprocess.run([HERDR, "integration", "status"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    states = {}
    for line in proc.stdout.splitlines() if proc.returncode == 0 else ():
        name, sep, rest = line.partition(":")
        if sep:
            states[name.split()[0] if name.split() else ""] = rest.split("(/")[0].strip()
    return states


def get_pane(pane_id):
    return (call("pane", "get", pane_id).get("pane")) or {}


def list_panes(workspace_id):
    panes = call("pane", "list", "--workspace", workspace_id).get("panes")
    return [p for p in panes or [] if isinstance(p, dict)]


def get_workspace(workspace_id):
    return (call("workspace", "get", workspace_id).get("workspace")) or {}


def set_tokens(pane_id, tokens=None, clear=()):
    args = ["pane", "report-metadata", pane_id, "--source", SOURCE]
    for key, value in (tokens or {}).items():
        args += ["--token", f"{key}={value}"]
    for key in clear:
        args += ["--clear-token", key]
    return call(*args)


def focus_pane(pane_id):
    """Focus a pane; prefer the agent helper, fall back to plugin pane focus."""
    if call_quiet("agent", "focus", pane_id) is not None:
        return True
    return call_quiet("plugin", "pane", "focus", pane_id) is not None


# Lifecycle events that can change what the map shows. Unknown names are
# dropped automatically if a future server rejects them.
GLOBAL_EVENTS = [
    "pane.created",
    "pane.closed",
    "pane.updated",
    "pane.moved",
    "pane.exited",
    "pane.agent_detected",
    "pane.focused",
    "workspace.renamed",
    "workspace.closed",
    "tab.closed",
]


class EventWatcher(threading.Thread):
    """Keeps an events.subscribe stream open and flags `changed` on any event.

    Reconnects with backoff when the server restarts, hands off, or updates.
    Per-pane `pane.agent_status_changed` subscriptions are rebuilt whenever
    the watched pane set changes.
    """

    def __init__(self):
        super().__init__(daemon=True)
        self.changed = threading.Event()
        self._lock = threading.Lock()
        self._panes = frozenset()
        self._panes_dirty = threading.Event()
        self._global = list(GLOBAL_EVENTS)
        self._per_pane_ok = True

    def watch_panes(self, pane_ids):
        pane_ids = frozenset(pane_ids)
        with self._lock:
            if pane_ids != self._panes:
                self._panes = pane_ids
                self._panes_dirty.set()

    def _subscriptions(self):
        subs = [{"type": t} for t in self._global]
        if self._per_pane_ok:
            with self._lock:
                panes = sorted(self._panes)
            subs += [
                {"type": "pane.agent_status_changed", "pane_id": p} for p in panes
            ]
        return subs

    def run(self):
        path = os.environ.get("HERDR_SOCKET_PATH")
        if not path or not hasattr(socket, "AF_UNIX"):
            return  # polling only
        backoff = 1.0
        while self._global or self._per_pane_ok:
            try:
                self._stream(path)
                backoff = 1.0
            except (OSError, ValueError):
                pass
            self.changed.set()  # force a refresh after reconnecting
            time.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    def _stream(self, path):
        self._panes_dirty.clear()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        try:
            sock.connect(path)
            request = {
                "id": "agentmap",
                "method": "events.subscribe",
                "params": {"subscriptions": self._subscriptions()},
            }
            sock.sendall((json.dumps(request) + "\n").encode())
            buf = b""
            acked = False
            while not self._panes_dirty.is_set():
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not acked:
                        acked = True
                        if not self._accept_ack(line):
                            return
                        continue
                    self.changed.set()
        finally:
            sock.close()

    def _accept_ack(self, line):
        """Degrade the subscription set if the server rejects it."""
        try:
            doc = json.loads(line)
        except ValueError:
            return False
        if "error" not in doc:
            return True
        if self._per_pane_ok:
            self._per_pane_ok = False
        elif len(self._global) > 3:
            self._global = ["pane.created", "pane.closed", "pane.updated"]
        else:
            self._global = []
        return False


def signal_value(kind, to=None, now=None):
    """TOKEN_SIGNAL value: the map animates `kind` from this pane to `to` (- = parent)."""
    return f"{kind} {to or '-'} {int(now if now is not None else time.time())}"


def parse_signal(value):
    """(kind, to or None, epoch) from a TOKEN_SIGNAL value, or None if malformed."""
    parts = value.split() if isinstance(value, str) else []
    if len(parts) != 3 or parts[0] not in ("report", "needs", "msg") or not parts[2].isdigit():
        return None
    return parts[0], (None if parts[1] == "-" else parts[1]), int(parts[2])
