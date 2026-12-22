"""td_mcp_bridge — the MCP server that runs inside TouchDesigner.

Verify every change here in a real TouchDesigner before trusting it:
`python scripts/td_live.py deploy` then `python scripts/live_smoke.py`
(AGENTS.md). Most of the defects fixed in this file were invisible to the
unit suite and obvious in the first live call.

Do not paste this by hand. Run the builder once in the Textport and it creates
a `/td_mcp` component wired to load this file:

    TD_MCP_REPO = r'C:/path/to/TD_MCP'
    exec(open(TD_MCP_REPO + '/bridge/bootstrap.py').read())

That gives you a Text DAT synced to this file (edit and TouchDesigner reloads),
an Execute DAT that starts it on Start *and* Create, and a parameter page for
port / token / exec gate. `TD_MCP_SAVE_TOX = 1` also emits a drag-and-drop
`td_mcp.tox`. See docs/TOUCHDESIGNER_COMPONENT.md.

Manual control, if you need it:
    Start:  op('/project1/td_mcp/bridge').module.start()
    Stop:   op('/project1/td_mcp/bridge').module.stop()

Serves JSON-RPC over HTTP on TD_MCP_PORT (default 9980):
  POST /mcp            {"tool": "...", "args": {...}}
  GET  /api/status     health check
  GET  /api/resource?uri=td://node/<path>   td:// resource read

Hardening (from axysar / superdwayne / TrueFiasco):
  * Auth token  - TD_MCP_AUTH_TOKEN (auto-generated if unset, printed
    to the TD textport). Client must send `Authorization: Bearer <token>`.
  * CORS         - loopback-only; the old `*` wildcard is removed (CSRF).
  * Exec gate    - TD_MCP_ALLOW_EXEC=0 / TD_MCP_EXEC_MODE=off disables *every*
    route that hands TouchDesigner caller-supplied code, not just
    execute_python: parameter expressions, bind_parameter_expression, DAT
    text, a DAT's file parameter, Script/Execute/GLSL/Expression operator
    creation, exec_node_method, and import_recipe blueprints carrying any of
    those (tdmcp #143).
  * Threading    - execute_python / set_dat_text statically lint submitted
    Python and return a THREADING WARNING when a thread target reaches TD's
    global run(), which corrupts TD silently instead of raising
    (Embody v6.0.251, Derivative-confirmed 2026-08-17). Advisory: the write
    still lands.
  * Versioning   - BRIDGE_VERSION is stamped here and returned by
    project_info/describe so the live server can spot a stale pasted-in
    bridge instead of reporting its tools as unknown (quentinR2 #8).
  * Protected     - TD_MCP_PROTECTED_PATHS (comma list) shields listed
    paths/descendants from delete / RCE (superdwayne).
  * Detail level  - every read tool takes detailLevel (brief/normal/full)
    to keep token output lean (8beeeaaat).
  * Recovery     - every error carries {cause, action, next_tools} hints
    (Embody) so an agent can self-correct.
  * Viewport     - capture_viewport returns the file + an is_black/is_flat
    quality verdict so the agent knows if output is empty (Embody).
   * Batch        - `batch` collapses N ops into one round-trip (benoitliard).
   * Constant-time auth - token compare via hmac.compare_digest to avoid
     timing leaks (bottobot / axysar); WebSocket requires an auth handshake.
   * Auto-layout   - `create_node` auto-places nodes in family lanes when no
     explicit x/y is given (benoitliard); `auto_layout` tidies a whole COMP.
   * Topology      - `map_network` emits a Graphviz DOT graph of connections,
     positions and topology for agent spatial reasoning (nested `map` tool).
   * Annotation    - `set_node_color` / `set_node_comment` (comment + tags)
     visually organise and document generated subgraphs (TD-Codex style).
   * Recipes       - `export_recipe` / `import_recipe` serialize + rebuild a
     subnetwork as a portable JSON blueprint for repeatable builds (tdmcp).
   * Live events   - tool activity is pushed to connected WebSocket clients
     (chat UI) in real time (tdmcp event stream).

Every tool call runs inside a named undo block (ui.undo.startBlock /
endBlock) so one Ctrl+Z reverts a whole agent batch.
"""

import ast as _ast
import base64
import difflib
import fnmatch
import hashlib
import hmac
import json
import math
import os
import queue
import re
import secrets
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import unquote

# The bridge imports NOTHING from td_mcp. It runs inside TouchDesigner as a
# Text DAT, where this package is not on sys.path, so any such import fails --
# and until v1.12.0 one did. `from td_mcp.streamable_http import
# StreamableHTTPMixin` sat in a try/except that set a flag on failure, and the
# handler class then inherited from the missing name unconditionally:
#
#     NameError: name 'StreamableHTTPMixin' is not defined
#
# The bridge had never compiled inside TouchDesigner. Nothing noticed because
# pytest runs with td_mcp importable; the double now blocks it (see
# tests/td_double.py::block_td_mcp) and scripts/check_bridge_stale.py refuses
# the import outright. The mixin contributed nothing in any case -- the handler
# below overrides every method it defined -- but the handler DID call three
# session helpers that were neither imported nor defined. They live here now.

# --- MCP sessions (Streamable HTTP `Mcp-Session-Id`) ------------------------
_sessions = {}
_sessions_lock = threading.Lock()
SESSION_TTL = 3600.0


def _generate_session_id():
    return secrets.token_urlsafe(16)


def _purge_sessions(now=None):
    """Drop sessions idle past SESSION_TTL. Runs on every touch, so the store
    stays bounded without a sweeper thread to start, stop and forget."""
    now = time.time() if now is None else now
    with _sessions_lock:
        stale = [sid for sid, s in _sessions.items()
                 if now - s.get("last_seen", 0.0) > SESSION_TTL]
        for sid in stale:
            del _sessions[sid]
    return len(stale)


def _touch_session(session_id, auth_token=None):
    now = time.time()
    _purge_sessions(now)
    with _sessions_lock:
        session = _sessions.get(session_id)
        if session is None:
            session = {"created": now, "auth_token": auth_token}
            _sessions[session_id] = session
        session["last_seen"] = now
        return session


def _get_session(session_id):
    with _sessions_lock:
        session = _sessions.get(session_id)
    if session is None:
        return None
    if time.time() - session.get("last_seen", 0.0) > SESSION_TTL:
        with _sessions_lock:
            _sessions.pop(session_id, None)
        return None
    return session


def _bridge_dir_from_file():
    """The folder of a `__file__` that exists on disk, or "" -- reads no TD object."""
    try:
        if os.path.isfile(__file__):  # noqa: F821 - undefined under exec()
            return os.path.dirname(os.path.abspath(__file__))  # noqa: F821
    except Exception:  # noqa: BLE001
        pass
    return ""


def _locate_bridge_dir():
    """The folder this bridge was loaded from, so the chat UI beside it loads.

    `__file__` is unreliable here. Inside a Text DAT it is the DAT's *operator
    path* (`/project1/td_mcp/bridge`), not a file, and abspath() turns that
    into a folder that never existed. Prefer the DAT's own File parameter (set
    in link mode), then a `__file__` that actually exists on disk, else give up
    quietly -- only `GET /` (the chat UI) depends on it.

    It reads `me`, a TD object: call it on the main thread only (start() does,
    through _remember_bridge_dir).
    """
    try:
        dat_file = str(me.par.file.eval())  # noqa: F821 - TD global
        if dat_file and os.path.isfile(dat_file):
            return os.path.dirname(os.path.abspath(dat_file))
    except Exception:  # noqa: BLE001
        pass
    return _bridge_dir_from_file()


#: The folder the bridge was loaded from, found on the main thread when the
#: server starts. The HTTP thread may not read a TD object: reading
#: `me.par.file` there made TouchDesigner raise its THREAD CONFLICT dialog
#: whenever something asked for the chat page (1.18.0, met 2026-12-02).
_BRIDGE_DIR = None


def _remember_bridge_dir():
    """Finds and keeps the bridge's folder. Main thread only (start() calls it)."""
    global _BRIDGE_DIR
    _BRIDGE_DIR = _locate_bridge_dir()


# Path to the chat UI HTML (beside this file when running in TD)
def _chat_ui_path():
    """The folder found on the main thread at start, never read at import (module-level
    code runs while the DAT is still compiling, and reading a TD object there is how
    1.13.3's first build broke; tests/test_bridge_wave13.py enforces it) and never on the
    HTTP thread that serves this page; before start, only a `__file__` on disk."""
    folder = _BRIDGE_DIR if _BRIDGE_DIR is not None else _bridge_dir_from_file()
    return os.path.join(folder, "chat_ui.html")

# WebSocket connected clients set (for future push events)
_ws_clients = set()
_ws_lock = threading.Lock()
_sse_clients = set()


def debug(*args):
    """Bridge log helper (used by start/stop); overridable by the host."""
    print("[td_mcp]", *args)


class _undo_block:
    """``with _undo_block(name):`` -- one TouchDesigner undo step per tool call.

    TD's ``ui.undo`` is NOT a context manager. It is an ``Undo`` object with
    ``startBlock(name)`` / ``endBlock()`` (Undo_Class). The bridge shipped
    ``with ui.undo:`` at every dispatch site, so every tool call -- read-only
    ones included -- died with "'td.Undo' object does not support the context
    manager protocol" before reaching its handler. The test double had
    modelled ui.undo as a context manager, which is why 665 tests disagreed
    with the first real session.

    Tolerant on purpose: a host without ``ui.undo`` still runs the tool; it
    just gets no undo step.
    """

    def __init__(self, name="td_mcp"):
        self.name = "td_mcp: %s" % name if name else "td_mcp"
        self._open = False

    def __enter__(self):
        try:
            ui.undo.startBlock(self.name)  # noqa: F821 - TD global
            self._open = True
        except Exception:  # noqa: BLE001
            self._open = False
        return self

    def __exit__(self, *exc):
        if self._open:
            try:
                ui.undo.endBlock()  # noqa: F821
            except Exception:  # noqa: BLE001
                pass
        return False


def _orphaned_servers(port):
    """Servers on `port` started by a *previous* load of this DAT.

    In link mode TouchDesigner recompiles this module whenever the file on
    disk changes -- but the old module's ``serve_forever`` thread keeps
    running and keeps the port. The new module's ``_server`` is None, so
    ``stop()`` would do nothing and ``start()`` would fail with "address
    already in use". The server thread is the durable handle: its target is
    the bound method ``server.serve_forever``, so the server is reachable
    through ``threading.enumerate()`` without touching TD storage (which is
    saved into the .toe and must not hold a socket).
    """
    if not port:
        return []
    found = []
    for t in threading.enumerate():
        srv = getattr(getattr(t, "_target", None), "__self__", None)
        if isinstance(srv, HTTPServer) and srv is not _server:
            try:
                if srv.server_address[1] == port:
                    found.append(srv)
            except Exception:  # noqa: BLE001
                continue
    return found


def _shutdown_server(srv):
    for step in (srv.shutdown, srv.server_close):
        try:
            step()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Main-thread marshalling
#
# The HTTP server runs on its own thread. TouchDesigner objects cannot be
# touched from any thread but the main one -- the first live session got
# "TouchDesigner objects cannot be accessed outside the main thread" on every
# call and a dialog warning that the application "may behave unpredictably or
# terminate". Nor is `run()` an answer: called off the main thread it does not
# raise, it corrupts TD silently (Embody v6.0.251, Derivative-confirmed).
#
# The sanctioned pattern is a queue drained from the main thread. The HTTP
# thread enqueues a job and waits; the component's `startup` Execute DAT calls
# `pump()` on every Frame Start and runs the job there. Latency is at most one
# frame. Nothing here imports anything beyond the standard library.
# ---------------------------------------------------------------------------
_JOBS = queue.Queue()
_MAIN_THREAD = threading.main_thread()
_last_pump = 0.0
#: `root.time.play` as of the last pump. The HTTP thread may not read TD, so
#: the pump leaves this behind for the stall diagnosis -- a paused timeline is
#: by far the most likely reason frames stopped, and the fix is one keystroke.
_last_pump_playing = None
#: How long a request waits for the main thread when the pump is healthy.
MAIN_THREAD_TIMEOUT = float(os.environ.get("TD_MCP_MAIN_THREAD_TIMEOUT", "30"))
#: Jobs per frame are bounded by time, not count, so one slow capture cannot
#: be followed by a second in the same frame (Embody: keep sweeps under ~8ms).
PUMP_BUDGET_MS = float(os.environ.get("TD_MCP_PUMP_BUDGET_MS", "8"))
#: A pump that has not ticked for this long is stalled or absent; requests
#: then fail fast with a diagnosis instead of waiting MAIN_THREAD_TIMEOUT.
PUMP_STALL_SECONDS = 2.0


def on_main_thread():
    return threading.current_thread() is _MAIN_THREAD


class _Job:
    __slots__ = ("fn", "args", "kwargs", "done", "result", "error")

    def __init__(self, fn, args, kwargs):
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.done = threading.Event()
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001 - re-raised on the caller's thread
            self.error = exc
        finally:
            self.done.set()


def _pump_diagnosis():
    if not _last_pump:
        return ("the main-thread pump has never run. The component's `startup` "
                "Execute DAT must have Frame Start on and call "
                "op('bridge').module.pump() -- re-run bridge/bootstrap.py to "
                "rebuild it.")
    age = time.time() - _last_pump
    if _last_pump_playing is False:
        return ("the TouchDesigner timeline is PAUSED, so no frames are "
                "starting and the main-thread pump (Frame Start) has not run "
                "for %.1fs. Press Play in TouchDesigner and this request will "
                "be serviced immediately." % age)
    return ("the main-thread pump last ran %.1fs ago -- TouchDesigner's main "
            "thread is stalled (a modal dialog or a long cook), the timeline "
            "was paused, or this bridge was replaced by a reload of the DAT: "
            "press Play, or pulse Restart Bridge on the component." % age)


def _call_on_main(fn, *args, **kwargs):
    """Run ``fn`` on TouchDesigner's main thread and return its result.

    Inline when already there (a tool calling a tool, a Textport call); via
    the job queue from anywhere else. Raises TimeoutError with a diagnosis
    when nothing is draining the queue.
    """
    if on_main_thread():
        return fn(*args, **kwargs)
    job = _Job(fn, args, kwargs)
    stalled = (not _last_pump) or (time.time() - _last_pump > PUMP_STALL_SECONDS)
    _JOBS.put(job)
    if not job.done.wait(PUMP_STALL_SECONDS if stalled else MAIN_THREAD_TIMEOUT):
        raise TimeoutError("main thread did not service the request: "
                           + _pump_diagnosis())
    if job.error is not None:
        raise job.error
    return job.result


def pump():
    """Drain queued jobs. Called on every frame by the component's Execute DAT.

    Whichever thread calls this *is* the main thread as far as the bridge is
    concerned -- TouchDesigner runs Execute DAT callbacks on its main thread,
    and the test double's frame loop stands in for it.
    """
    global _MAIN_THREAD, _last_pump, _last_pump_playing
    _MAIN_THREAD = threading.current_thread()
    _last_pump = time.time()
    try:
        _last_pump_playing = bool(root.time.play)  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        _last_pump_playing = None
    if _PENDING_PLACEMENTS:
        _service_placements()
    deadline = time.perf_counter() + PUMP_BUDGET_MS / 1000.0
    ran = 0
    while True:
        try:
            job = _JOBS.get_nowait()
        except queue.Empty:
            break
        job.run()
        ran += 1
        if time.perf_counter() >= deadline:
            break
    return ran


#: Mutating tools and the argument naming what they change. ``True`` also
#: fences the bridge's ancestors (deleting /project1 deletes the bridge).
#: Cosmetic tools (position, colour, comment, layout) are deliberately absent.
_SELF_GUARDED = {
    "create_node": ("path", False),
    "delete_node": ("path", True),
    "set_parameters": ("path", False),
    "pulse_parameter": ("path", False),
    "bind_parameter_expression": ("path", False),
    "set_dat_text": ("path", False),
    "edit_table": ("path", False),
    "load_tox": ("parent_path", False),
    "rename_node": ("path", False),
    "set_flags": ("path", True),
    "exec_node_method": ("path", True),
    "copy_node": ("new_parent", False),
    "connect_nodes": ("to_path", False),
    "disconnect_nodes": ("to_path", False),
    "import_recipe": ("target_parent", False),
    "build_network": ("target_parent", False),
    "restore_network": ("target_parent", False),
    "edit_custom_parameters": ("path", False),
    "reinit_extensions": ("path", False),
    "wire_insert": ("to_path", False),
    "annotate": ("path", False),
    # Unfenced before 1.17: build_and_verify creates in `path`, the rest move,
    # recolour or comment an operator -- the bridge's own included.
    "build_and_verify": ("path", False),
    "auto_layout": ("path", False),
    "set_node_color": ("path", False),
    "set_node_comment": ("path", False),
    "set_node_position": ("path", False),
}

#: Risk classes of the bridge's tools that are not WRITE_ADDITIVE. The bridge
#: cannot import td_mcp, so this is a copy of td_mcp/tools/risk.py, held equal
#: to it by tests/test_bridge_wave16.py.
_RISK = {
    "bind_parameter_expression": "DESTRUCTIVE", "delete_node": "DESTRUCTIVE",
    "exec_node_method": "DESTRUCTIVE", "execute_python": "DESTRUCTIVE",
    "set_dat_text": "DESTRUCTIVE",
    "edit_table": "DESTRUCTIVE",
    "load_tox": "DESTRUCTIVE",
    "clear_script_errors": "WRITE_CHECKPOINT",
    "reinit_extensions": "WRITE_CHECKPOINT",
    "clear_textport": "WRITE_CHECKPOINT",
    "undo": "WRITE_CHECKPOINT",
    "save_project": "WRITE_CHECKPOINT",
    "dismiss_dialog": "DESTRUCTIVE",
    "capture_viewport": "READ_ONLY", "capture_grid": "READ_ONLY",
    "describe_op_type": "READ_ONLY",
    "describe_td_tools": "READ_ONLY", "diff_chop": "READ_ONLY", "find_nodes": "READ_ONLY",
    "get_connections": "READ_ONLY", "get_dependencies": "READ_ONLY",
    "get_errors": "READ_ONLY", "get_node": "READ_ONLY",
    "get_parameter_info": "READ_ONLY", "get_parameters": "READ_ONLY",
    "get_performance": "READ_ONLY", "get_resource": "READ_ONLY", "health": "READ_ONLY",
    "introspect_python": "READ_ONLY",
    "list_dialogs": "READ_ONLY", "list_palette": "READ_ONLY",
    "list_nodes": "READ_ONLY", "map_network": "READ_ONLY", "observe": "READ_ONLY",
    "project_info": "READ_ONLY", "read_chop": "READ_ONLY", "read_dat": "READ_ONLY",
    "read_pop": "READ_ONLY", "read_textport": "READ_ONLY", "read_top": "READ_ONLY",
    "scan_network": "READ_ONLY",
    "screenshot": "READ_ONLY", "search_network": "READ_ONLY",
    "ui_state": "READ_ONLY", "validate_network": "READ_ONLY",
}
_RISK_ORDER = ("READ_ONLY", "WRITE_ADDITIVE", "WRITE_CHECKPOINT", "DESTRUCTIVE")


def effective_risk(tool, args=None):
    """The class of one call (``td_mcp.tools.risk.effective_class``)."""
    a = args if isinstance(args, dict) else {}
    if tool == "build_network" and a.get("replace"):
        return "DESTRUCTIVE"
    if tool == "annotate" and str(a.get("action", "")).lower() == "delete":
        return "DESTRUCTIVE"
    if tool == "save_tox" and a.get("overwrite"):
        return "DESTRUCTIVE"
    if tool == "edit_custom_parameters" and str(a.get("action", "")).lower() in ("remove", "remove_page"):
        return "DESTRUCTIVE"
    if tool == "undo" and str(a.get("action", "")).lower() in ("undo", "redo"):
        return "DESTRUCTIVE"
    if tool == "save_project" and a.get("overwrite"):
        return "DESTRUCTIVE"
    return _RISK.get(tool, "WRITE_ADDITIVE")


def policy_refusal(tool, args=None, env=None):
    """``TD_MCP_MAX_RISK`` / ``TD_BUILDER_LIVE_READONLY`` read from
    TouchDesigner's environment -- the same rule the MCP servers apply, so a
    client talking to the bridge directly meets it too. A batch is judged by
    its steps; a ceiling that is not a risk class fails closed."""
    env = os.environ if env is None else env
    if str(env.get("TD_BUILDER_LIVE_READONLY", "")).strip().lower() in ("1", "true", "yes", "on"):
        ceiling, why = "READ_ONLY", "TD_BUILDER_LIVE_READONLY=1"
    else:
        raw = env.get("TD_MCP_MAX_RISK")
        if raw is None or not str(raw).strip():
            return None
        ceiling = str(raw).strip().upper()
        why = "TD_MCP_MAX_RISK=%s" % ceiling
        if ceiling not in _RISK_ORDER:
            ceiling, why = "READ_ONLY", ("TD_MCP_MAX_RISK=%r is not one of %s, so only read-only "
                                         "tools run" % (raw, ", ".join(_RISK_ORDER)))
    steps = [(tool, args)]
    if tool == "batch" and isinstance(args, dict) and isinstance(args.get("ops"), list):
        steps = [(o.get("tool"), o.get("args") or {}) for o in args["ops"] if isinstance(o, dict)]
    limit = _RISK_ORDER.index(ceiling)
    for name, step_args in steps:
        cls = effective_risk(name, step_args)
        if _RISK_ORDER.index(cls) > limit:
            where = "" if name == tool else " (a step of %s)" % tool
            return {"ok": False, "error_code": "policy", "tool": name, "risk": cls,
                    "ceiling": ceiling, "error": "%s%s is %s; refused by %s" % (name, where, cls, why)}
    return None


#: Follow the work in the user's network editor (user rule, 2026-11-23: "always
#: adjust the editor view to see and look at what node you edit"). After a
#: successful edit the editor moves into the edited operator's network and
#: makes it current/selected; read-only tools never move the view.
FOLLOW_EDITS = os.environ.get("TD_MCP_FOLLOW", "1") != "0"

#: tool -> (args, result) -> (path, is_network). is_network: show INSIDE that COMP.
_FOLLOW = {
    "create_node": lambda a, r: (r.get("path"), False),
    "set_parameters": lambda a, r: (a.get("path"), False),
    "pulse_parameter": lambda a, r: (a.get("path"), False),
    "bind_parameter_expression": lambda a, r: (a.get("path"), False),
    "set_dat_text": lambda a, r: (a.get("path"), False),
    "set_flags": lambda a, r: (a.get("path"), False),
    "connect_nodes": lambda a, r: (a.get("to_path"), False),
    "disconnect_nodes": lambda a, r: (a.get("to_path"), False),
    "rename_node": lambda a, r: (r.get("path") or r.get("new_path"), False),
    "copy_node": lambda a, r: (r.get("path"), False),
    "set_node_position": lambda a, r: (a.get("path"), False),
    "set_node_color": lambda a, r: (a.get("path"), False),
    "set_node_comment": lambda a, r: (a.get("path"), False),
    "build_network": lambda a, r: (r.get("parent"), True),
    "import_recipe": lambda a, r: (a.get("target_parent"), True),
}


def _follow(tool, args, result):
    """Move the user's network editor to what ``tool`` just changed. Never
    raises, never shows the bridge's own component; returns the view or None."""
    if not FOLLOW_EDITS or tool not in _FOLLOW or not isinstance(result, dict) \
            or result.get("ok") is False:
        return None
    try:
        path, is_network = _FOLLOW[tool](args or {}, result)
        node = _op(path) if path else None
        pane = _network_editor()
        if node is None or pane is None or _inside_bridge(node.path):
            return None
        network = node if is_network else node.parent()
        if network is None:
            return None
        pane.owner = network
        for child in list(getattr(network, "selectedChildren", None) or []):
            child.selected = False
        if is_network:
            built = [_op(v.get("path")) for v in (result.get("operators") or {}).values()
                     if isinstance(v, dict) and v.get("path")]
            for child in [b for b in built if b is not None]:
                child.selected = True
        else:
            node.current = True
            node.selected = True
        try:
            pane.homeSelected(zoom=False)
        except Exception:  # noqa: BLE001
            pass
        return {"network": network.path, "current": None if is_network else node.path}
    except Exception:  # noqa: BLE001 - following is a courtesy, never a failure
        return None


def _guard_call(tool, args):
    spec = _SELF_GUARDED.get(tool)
    if spec is None:
        return None
    key, ancestors = spec
    target = (args or {}).get(key)
    if not target:
        return None  # path-less defaults never resolve into the bridge
    return _self_guard(target, tool, ancestors=ancestors)


# ---------------------------------------------------------------------------
# Call journal: every change, with what was there before it
# ---------------------------------------------------------------------------
# One JSON line per mutating tool call in <TD_MCP_HOME>/journal/calls.jsonl
# (default ~/.td_mcp), with the state the call was about to change -- the
# parameter's mode, constant, expression and bind; the flags; the DAT text
# (kept in journal/blobs/ by hash); the wiring; the name; a deleted COMP as a
# .tox. Undo in TouchDesigner forgets all of it on restart; the journal does
# not. ``td_journal`` (offline) reads it and turns entries back into calls.
# Read-only calls are not recorded (TD_MCP_JOURNAL_READS=1 records them too).
# Capturing reads state the way the read tools do: it never looks up a
# sequence parameter past its last block and never cooks anything.
JOURNAL_ENABLED = os.environ.get("TD_MCP_JOURNAL", "1") != "0"
JOURNAL_READS = os.environ.get("TD_MCP_JOURNAL_READS", "0") == "1"
JOURNAL_MAX_BYTES = int(os.environ.get("TD_MCP_JOURNAL_MAX_MB", "8")) * 1024 * 1024
JOURNAL_BLOBS_MAX_BYTES = int(os.environ.get("TD_MCP_JOURNAL_BLOBS_MB", "64")) * 1024 * 1024
JOURNAL_BLOB_MAX = 4 * 1024 * 1024       # one DAT text or one deleted COMP
JOURNAL_VALUE_CHARS = 1000
JOURNAL_LINE_MAX = 32 * 1024
_journal_lock = threading.Lock()
_JOURNAL_BOOT = secrets.token_hex(4)      # one per module load: entries of one session
_journal_seq = [0]

#: Tools whose calls change the project (or the UI) and are recorded.
_JOURNAL_SKIP = {"batch"}                 # its steps are recorded one by one


def journal_dir():
    base = os.environ.get("TD_MCP_HOME") or os.path.join(os.path.expanduser("~"), ".td_mcp")
    return os.path.join(base, "journal")


def _jtrim(value, limit=JOURNAL_VALUE_CHARS):
    """A JSON-safe copy of ``value`` with long strings cut and home paths
    redacted (both separator forms)."""
    v = _json_safe(value)
    if isinstance(v, str):
        v = _redact_home(v)
        return v if len(v) <= limit else v[:limit] + "... [%d chars]" % len(v)
    if isinstance(v, dict):
        return {str(k): _jtrim(x, limit) for k, x in list(v.items())[:200]}
    if isinstance(v, (list, tuple)):
        return [_jtrim(x, limit) for x in list(v)[:200]]
    return v


def _redact_home(text):
    home = os.path.expanduser("~")
    if not home or home in ("", "/"):
        return text
    for form in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
        text = text.replace(form, "~")
    return text


def _par_state(par):
    """What one parameter holds -- enough to put it back."""
    state = {"mode": _par_mode_name(par) or "CONSTANT"}
    try:
        state["val"] = _json_safe(par.val)
    except Exception:  # noqa: BLE001
        pass
    expr = getattr(par, "expr", "") or ""
    bind = getattr(par, "bindExpr", "") or ""
    if expr:
        state["expr"] = expr
    if bind:
        state["bind"] = bind
    return state


def _tuplet_members(node, name):
    try:
        return [p for p in node.pars() if getattr(p, "tupletName", None) == name]
    except Exception:  # noqa: BLE001
        return []


def _blob(data, suffix, name=None):
    """Store ``data`` (bytes) under journal/blobs/<sha256><suffix> -- or
    blobs/<sha256>/<name><suffix> for a COMP, so a restore loads it under its
    own name -- and return that relative name."""
    if data is None or len(data) > JOURNAL_BLOB_MAX:
        return None
    digest = hashlib.sha256(data).hexdigest()
    folder = os.path.join(journal_dir(), "blobs")
    if name:
        folder = os.path.join(folder, digest)
    try:
        os.makedirs(folder, exist_ok=True)
        _prune_blobs()
        target = os.path.join(folder, (name or digest) + suffix)
        if not os.path.exists(target):
            with open(target, "wb") as fh:  # noqa: SIM115 - bridge-internal file
                fh.write(data)
        return ("%s/%s%s" % (digest, name, suffix)) if name else digest + suffix
    except OSError:
        return None


def _prune_blobs():
    """Keep journal/blobs under JOURNAL_BLOBS_MAX_BYTES, oldest out first."""
    root = os.path.join(journal_dir(), "blobs")
    files = []
    for folder, _dirs, names in os.walk(root):
        for n in names:
            f = os.path.join(folder, n)
            try:
                files.append((os.path.getmtime(f), os.path.getsize(f), f))
            except OSError:
                pass
    total = sum(size for _t, size, _f in files)
    for _t, size, f in sorted(files):
        if total <= JOURNAL_BLOBS_MAX_BYTES:
            break
        try:
            os.remove(f)
            total -= size
        except OSError:
            pass


def _wiring(node):
    out = []
    try:
        for conn in node.inputConnectors:
            srcs = [getattr(c.owner, "path", None) for c in (conn.connections or [])]
            out.append(srcs[0] if srcs else None)
    except Exception:  # noqa: BLE001
        return None
    while out and out[-1] is None:
        out.pop()
    return out


def _journal_before(tool, args):
    """The state ``tool`` is about to change. Main thread; reads only."""
    a = args or {}
    node = _op(a.get("path")) if isinstance(a.get("path"), str) else None
    try:
        if tool == "set_parameters" and node is not None:
            pars = {}
            for name in list((a.get("params") or {}).keys())[:200]:
                par = _read_par(node, name)
                if par is not None:
                    pars[name] = _par_state(par)
                    continue
                members = _tuplet_members(node, name)
                if members:
                    for m in members:
                        pars[m.name] = _par_state(m)
                else:
                    pars[name] = {"missing": True}  # an unknown name, or a block not there yet
            return {"pars": pars}
        if tool == "bind_parameter_expression" and node is not None:
            par = _read_par(node, a.get("param"))
            return {"pars": {a.get("param"): _par_state(par)}} if par is not None else None
        if tool == "set_flags" and node is not None:
            flags = {}
            for k in (a.get("flags") or {}):
                if k in _NODE_FLAGS:
                    try:
                        flags[k] = bool(getattr(node, k))
                    except Exception:  # noqa: BLE001
                        pass
            return {"flags": flags}
        if tool == "set_dat_text" and node is not None:
            text = getattr(node, "text", None)
            if text is None:
                return None
            data = text.encode("utf-8")
            return {"text_sha256": hashlib.sha256(data).hexdigest(), "text_lines": text.count("\n"),
                    "text_blob": _blob(data, ".txt")}
        if tool == "rename_node" and node is not None:
            return {"name": node.name}
        if tool == "set_node_position" and node is not None:
            return {"x": node.nodeX, "y": node.nodeY}
        if tool == "set_node_color" and node is not None:
            return {"color": [round(float(c), 4) for c in node.color]}
        if tool == "set_node_comment" and node is not None:
            return {"comment": node.comment, "tags": sorted(node.tags)}
        if tool in ("connect_nodes", "disconnect_nodes"):
            dst = _op(a.get("to_path")) if isinstance(a.get("to_path"), str) else None
            return {"inputs": _wiring(dst)} if dst is not None else None
        if tool == "delete_node" and node is not None:
            rec = {"type": _op_type(node), "parent": node.parent().path if node.parent() else None,
                   "name": node.name, "x": node.nodeX, "y": node.nodeY, "inputs": _wiring(node)}
            pars = {}
            try:
                for par in node.pars():
                    if not par.isDefault and not getattr(par, "readOnly", False):
                        pars[par.name] = _par_state(par)
                    if len(pars) >= 300:
                        break
            except Exception:  # noqa: BLE001
                pass
            rec["pars"] = pars
            if getattr(node, "isCOMP", False):
                import tempfile
                tmp = os.path.join(tempfile.gettempdir(), "td_mcp_journal_%s.tox" % secrets.token_hex(4))
                try:
                    node.save(tmp)
                    with open(tmp, "rb") as fh:  # noqa: SIM115
                        rec["tox_blob"] = _blob(fh.read(), ".tox", name=node.name)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            elif getattr(node, "text", None) is not None:
                rec["text_blob"] = _blob(node.text.encode("utf-8"), ".txt")
            return rec
        if tool == "build_network" and a.get("replace"):
            parent = _op(a.get("target_parent")) if a.get("target_parent") else None
            spec = a.get("spec") if isinstance(a.get("spec"), dict) else {}
            names = [o.get("name") for o in spec.get("operators") or [] if isinstance(o, dict)]
            if parent is not None:
                return {"replaced": [parent.op(n).path for n in names if n and parent.op(n)]}
        if tool == "timeline":
            return {"play": bool(root.time.play), "frame": root.time.frame}  # noqa: F821
    except Exception as exc:  # noqa: BLE001 - recording must never break a call
        return {"capture_error": str(exc)[:200]}
    return None


def _journal_created(tool, result):
    """Operators a successful call created (what undoing it deletes)."""
    if not isinstance(result, dict) or result.get("ok") is False:
        return None
    if tool in ("create_node", "copy_node", "restore_network", "build_and_verify"):
        return [result["path"]] if result.get("path") else None
    if tool == "build_network":
        return [o.get("path") for o in (result.get("operators") or {}).values()
                if isinstance(o, dict) and o.get("path") and o.get("ok") is not False]
    if tool == "import_recipe":
        made = result.get("created") or result.get("paths")
        return list(made) if isinstance(made, list) else None
    return None


def _journal_write(entry):
    line = json.dumps(entry, ensure_ascii=False, default=str)
    if len(line) > JOURNAL_LINE_MAX:
        entry = dict(entry)
        entry["args"] = {"truncated": True}
        entry.pop("result", None)
        line = json.dumps(entry, ensure_ascii=False, default=str)[:JOURNAL_LINE_MAX]
    folder = journal_dir()
    path = os.path.join(folder, "calls.jsonl")
    with _journal_lock:
        try:
            os.makedirs(folder, exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > JOURNAL_MAX_BYTES:
                older = os.path.join(folder, "calls.1.jsonl")
                if os.path.exists(older):
                    os.remove(older)
                os.replace(path, older)
            with open(path, "a", encoding="utf-8") as fh:  # noqa: SIM115
                fh.write(line + "\n")
        except OSError:
            pass


def _journal_project():
    try:
        return {"name": project.name}  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        return None


def _journaled(tool, args, run, parent=None, undoes=None):
    """Run ``run()`` and record it with the state from just before.
    ``undoes``: the journal entry this call reverts (a revert-plan step)."""
    if not JOURNAL_ENABLED or tool in _JOURNAL_SKIP:
        return run()
    reading = effective_risk(tool, args) == "READ_ONLY"
    if reading and not JOURNAL_READS:
        return run()
    before = None if reading else _journal_before(tool, args)
    t0 = time.perf_counter()
    result = run()
    _journal_seq[0] += 1
    entry = {"id": "%s-%d" % (_JOURNAL_BOOT, _journal_seq[0]), "ts": round(time.time(), 3),
             "boot": _JOURNAL_BOOT, "tool": tool, "risk": effective_risk(tool, args),
             "ok": not (isinstance(result, dict) and result.get("ok") is False),
             "ms": round((time.perf_counter() - t0) * 1000.0, 1),
             "args": _jtrim(args or {})}
    if parent:
        entry["batch"] = parent
    if undoes:
        entry["undoes"] = str(undoes)[:64]
    proj = _journal_project()
    if proj:
        entry["project"] = proj
    if before is not None:
        entry["before"] = before
    created = _journal_created(tool, result)
    if created:
        entry["created"] = created
    if isinstance(result, dict):
        for key in ("error", "error_code", "path", "new_path", "deleted", "rewired", "notes"):
            if key in result:
                entry.setdefault("result", {})[key] = _jtrim(result[key], 400)
    _journal_write(entry)
    return result


def _run_tool(tool, args):
    """Execute one tool inside its undo block. Main thread only."""
    fn = _DISPATCH.get(tool)
    if fn is None:
        return _wrap({"ok": False, "error": f"unknown tool: {tool}"})
    refused = (policy_refusal(tool, args) or path_argument_error(tool, args)
               or _guard_call(tool, args))
    if refused is not None:
        return _wrap(refused)
    if tool == "undo":
        result = _journaled(tool, args, lambda: _wrap(fn(args or {})))
    else:
        with _undo_block(tool):
            result = _journaled(tool, args, lambda: _wrap(fn(args or {})))
    view = _follow(tool, args, result)
    if view is not None:
        result["view"] = view
    return result


_HTTP_THREAD_TOOLS = {"list_dialogs", "dismiss_dialog", "read_textport", "clear_textport"}


def _invoke(tool, args):
    """Run a tool on the main thread, whatever thread this is called from.

    HTTP-thread tools (dialog inspection/dismissal) bypass the main thread so
    they still answer when a modal dialog blocks TD's frame loop. Multi-frame
    tools marshal each step themselves so frames can pass.
    """
    a = args or {}
    if tool in _HTTP_THREAD_TOOLS:
        refused = policy_refusal(tool, a)
        if refused is not None:
            return _wrap(refused)
        fn = _DISPATCH.get(tool)
        if fn is None:
            return _wrap({"ok": False, "error": f"unknown tool: {tool}"})
        return _wrap(fn(a))
    multi = _MULTI_FRAME_TOOLS.get(tool)
    if multi is not None and not on_main_thread():
        refused = policy_refusal(tool, a) or path_argument_error(tool, a)
        if refused is not None:
            return _wrap(refused)
        return multi(a)
    return _call_on_main(_run_tool, tool, a)


def _tool_description(name):
    """First-line docstring of the ``_do_*`` handler backing dispatch key *name*.

    The dispatch lambdas each call a single ``_do_*`` function; we find it by
    scanning the lambda's ``co_names`` for a ``_do_`` global, then read that
    function's docstring.  This keeps descriptions in one place (the handler
    docstrings) instead of a second hardcoded table that drifts.  Falls back to
    a placeholder when no docstring is found.
    """
    lam = _DISPATCH.get(name)
    if lam is not None:
        for ref in lam.__code__.co_names:
            if ref.startswith("_do_"):
                fn = globals().get(ref)
                if fn is not None and fn.__doc__:
                    return fn.__doc__.strip().split("\n", 1)[0].strip()
    return "Bridge tool: " + name


def _ws_push(event):
    """Proactively notify connected WebSocket clients (chat UI) of tool activity
    or errors, so the agent's actions are visible in real time (tdmcp event stream)."""
    if not _ws_clients:
        return
    frame = _ws_make_frame(json.dumps({"type": "event", "event": event}))
    drop = []
    with _ws_lock:
        for client in list(_ws_clients):
            try:
                client.wfile.write(frame)
                client.wfile.flush()
            except Exception:  # noqa: BLE001
                drop.append(client)
        for client in drop:
            _ws_clients.discard(client)

# Bridge/server version handshake (quentinR2 #8): the bridge is pasted into a
# .toe by hand, so it drifts from the installed td-mcp package silently and
# only shows up as "unknown tool" on a tool added since the paste. Stamping the
# version lets the live server say so on the first call instead. Keep in sync
# with pyproject.toml [project].version -- scripts/check_bridge_stale.py fails
# CI when they diverge.
BRIDGE_VERSION = "1.23.0"


# Server identity lives ON THE SERVER OBJECT (td_mcp_started_at / td_mcp_version),
# never in module globals: TouchDesigner reloads a file-synced DAT by
# re-executing its module code in place, which resets every global while the
# old server thread keeps answering (traced live 2026-11-23: started_at read
# None from a running server). scripts/td_live.py deploy waits for a newer
# td_mcp_started_at to prove the server it talks to was restarted on new code.
# (A source hash read from the DAT at import was tried first and broke the
# module: never touch TD objects at module level.)


def _server_identity(srv):
    return {"bridge_version": getattr(srv, "td_mcp_version", BRIDGE_VERSION),
            "started_at": getattr(srv, "td_mcp_started_at", None)}

TD_MCP_PORT = int(os.environ.get("TD_MCP_PORT", "9980"))

ALLOW_EXEC = os.environ.get("TD_MCP_ALLOW_EXEC", "1") != "0"
# Two-tier exec mode (simplified): "off" disables execute_python entirely;
# "on" (default) allows it but always refuses obvious dangerous builtins.
# Legacy aliases restricted/standard/full map to "on"; old "off" still works.
EXEC_MODE = os.environ.get("TD_MCP_EXEC_MODE", "on")
if EXEC_MODE in ("restricted", "standard", "full"):
    EXEC_MODE = "on"
if EXEC_MODE not in ("off", "on"):
    EXEC_MODE = "on"
if EXEC_MODE == "off":
    ALLOW_EXEC = False
# Always-refused builtins when exec is on (defensive, not a separate mode).
PROTECTED = [p.strip() for p in os.environ.get("TD_MCP_PROTECTED_PATHS", "").split(",") if p.strip()]
AUTH_TOKEN = os.environ.get("TD_MCP_AUTH_TOKEN") or secrets.token_urlsafe(24)


def reload_settings(env=None):
    """Re-read port, exec gate, protected paths and token from the environment.

    The component's panel writes them into ``os.environ`` and restarts the
    bridge -- but the module read them once, at import, so a restart kept the
    old values. Verified on 2025.33230 (2026-11-28): with **Allow Python
    Execution** switched off, ``/api/status`` still said ``allow_exec: true``
    and ``execute_python`` still ran. ``start()`` calls this first.
    """
    global TD_MCP_PORT, ALLOW_EXEC, EXEC_MODE, PROTECTED, AUTH_TOKEN
    env = os.environ if env is None else env
    TD_MCP_PORT = int(env.get("TD_MCP_PORT", "9980"))
    mode = env.get("TD_MCP_EXEC_MODE", "on")
    if mode in ("restricted", "standard", "full") or mode not in ("off", "on"):
        mode = "on"
    EXEC_MODE = mode
    ALLOW_EXEC = env.get("TD_MCP_ALLOW_EXEC", "1") != "0" and mode != "off"
    PROTECTED = [p.strip() for p in env.get("TD_MCP_PROTECTED_PATHS", "").split(",") if p.strip()]
    token = env.get("TD_MCP_AUTH_TOKEN")
    if token:
        AUTH_TOKEN = token

# Bounded operations (dcc-mcp pattern, §6.1): cap the size/scope of reads and
# writes so an agent cannot balloon the context or freeze the bridge. All caps
# are env-tunable and enforced server-side in the relevant handlers.
MAX_BATCH_SIZE = int(os.environ.get("TD_MCP_MAX_BATCH", "64"))
MAX_PARAMS = int(os.environ.get("TD_MCP_MAX_PARAMS", "256"))
#: Most blocks one set_parameters call may add to a sequence: naming
#: const400value on a Constant CHOP creates 400 channels.
MAX_SEQUENCE_GROWTH = int(os.environ.get("TD_MCP_MAX_SEQUENCE_GROWTH", "64"))
MAX_DEPTH = int(os.environ.get("TD_MCP_MAX_DEPTH", "4"))
MAX_SAMPLES = int(os.environ.get("TD_MCP_MAX_SAMPLES", "4096"))
MAX_ROWS = int(os.environ.get("TD_MCP_MAX_ROWS", "10000"))
MAX_DAT_BYTES = int(os.environ.get("TD_MCP_MAX_DAT_BYTES", "1048576"))  # 1 MiB
MAX_BODY_BYTES = int(os.environ.get("TD_MCP_MAX_BODY_BYTES", str(32 * 1024 * 1024)))


def _cap(value, limit):
    """Clamp a numeric value to [0, limit]; returns int."""
    try:
        return max(0, min(int(value), limit))
    except (TypeError, ValueError):
        return limit


# ===========================================================================
# BEGIN PURE HELPERS (no TouchDesigner dependency; exercised by
# tests/bridge_pure.py, which slices this block out of the source and execs
# it, so the bridge is tested as shipped rather than re-implemented.)
# ===========================================================================

#: Builtins `execute_python` refuses even when exec is enabled. Matched as
#: *names*, never as substrings -- see `forbidden_builtins`.
FORBIDDEN_BUILTINS = ("__import__", "open", "exec", "eval", "compile",
                      "globals", "locals")

# --- Code-bearing route guard (tdmcp #143, 2026-08-11) ---------------------
#
# Disabling `execute_python` is not the same as disabling code execution.
# TouchDesigner runs caller-supplied Python from many other places: a
# parameter expression, an Execute/Script DAT's text, a GLSL TOP's shader,
# a DAT pointed at a file on disk. Before this guard, TD_MCP_EXEC_MODE=off
# blocked exactly one route and left all of those open, so "exec is off"
# was not a claim the bridge could actually honour.
#
# The detector matches on the *trailing* identifier so scriptCHOP,
# glslmultiTOP and textDAT all resolve without an operator-type table.

_EXECUTABLE_OP_FRAGMENTS = (
    "script", "execute", "expression", "evaluate", "glsl", "shaderpark",
)
_CODE_PARAM_PREFIXES = ("callback", "python", "script", "glsl", "shader")
_CODE_PARAM_NAMES = frozenset(("code", "expr", "expression", "bindexpr"))
# Filter/format params that TD evaluates as Python on specific op types.
_TYPE_SPECIFIC_CODE_PARAMS = {
    "groupsop": frozenset(("filter",)),
    "deletesop": frozenset(("filter",)),
    "grouppop": frozenset(("filter",)),
    "deletepop": frozenset(("filter",)),
    "textcomp": frozenset(("customformatting",)),
}
# Pointing a DAT at a file loads that file's contents as the DAT's text --
# for an Execute/Script DAT that is code execution by another name.
_DAT_FILE_PARAMS = frozenset(("file", "syncfile", "loadonstart", "loadonstartpulse"))


def _normalized_ident(value):
    """Lowercase, strip to [a-z0-9]: 'GLSL Multi TOP' -> 'glslmultitop'."""
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _is_code_param(normalized_type, normalized_name):
    if normalized_name in _CODE_PARAM_NAMES:
        return True
    if normalized_name.endswith("expr"):
        return True
    if re.match(r"^ext\d+object$", normalized_name):
        return True
    if any(normalized_name.startswith(p) for p in _CODE_PARAM_PREFIXES):
        return True
    return normalized_name in _TYPE_SPECIFIC_CODE_PARAMS.get(normalized_type, ())


def code_bearing_sources(op_type=None, params=None, text=None):
    """Every way this call could hand TouchDesigner caller-supplied code.

    Returns a list of human-readable source labels (empty = no code route).
    Pure: types/dicts/strings in, list of strings out.
    """
    sources = []
    normalized_type = _normalized_ident(op_type)
    if normalized_type and any(f in normalized_type for f in _EXECUTABLE_OP_FRAGMENTS):
        sources.append("operator type %s" % (op_type,))
    for name in (params or {}):
        normalized_name = _normalized_ident(name)
        value = (params or {}).get(name)
        # A {"expr": ...} or {"bind": ...} form evaluates Python regardless of par name.
        is_expr_form = isinstance(value, dict) and ("expr" in value or "bind" in value)
        is_dat_file = (normalized_type.endswith("dat")
                       and normalized_name in _DAT_FILE_PARAMS)
        if is_expr_form or is_dat_file or _is_code_param(normalized_type, normalized_name):
            sources.append("parameter %s" % (name,))
        elif isinstance(value, (list, tuple)):
            for idx, item in enumerate(value):
                if not isinstance(item, dict):
                    continue
                for subk, subv in item.items():
                    sub_norm = _normalized_ident(subk)
                    sub_expr = isinstance(subv, dict) and ("expr" in subv or "bind" in subv)
                    if sub_expr or _is_code_param(normalized_type, sub_norm):
                        sources.append("parameter %s[%d].%s" % (name, idx, subk))
    if text is not None:
        # Any DAT's text can be executed (Execute/Script DATs run it directly,
        # and a Text DAT is one op('...').run() away), so a text write is a
        # code route unless the type is known and is not a DAT.
        if not normalized_type or normalized_type.endswith("dat"):
            sources.append("DAT text")
    seen, ordered = set(), []
    for s in sources:
        if s not in seen:
            seen.add(s)
            ordered.append(s)
    return ordered


def code_route_denied(action, sources):
    """Uniform refusal for a code-bearing call while exec is off."""
    return {
        "ok": False,
        "error": (
            "%s is refused because it carries caller-supplied code (%s) and "
            "execution is disabled (TD_MCP_EXEC_MODE=off / TD_MCP_ALLOW_EXEC=0). "
            "Disabling execution blocks every code route, not just "
            "execute_python. Re-enable exec only for code you trust."
            % (action, ", ".join(sources))
        ),
        "code_sources": list(sources),
        "exec_mode": EXEC_MODE,
    }


# --- Worker-thread run() lint (Embody v6.0.251, 2026-08-17) ----------------
#
# Derivative confirmed on 2026-08-17 that calling TouchDesigner's global
# run() from a worker thread does NOT raise on current builds: it silently
# corrupts TD state and crashes later, far from the call site. Nothing
# catches it at runtime, so the bridge catches it at WRITE time and rides a
# warning back on the response. Advisory only -- the write still lands.
#
# Bounded up front: oversized sources and sources with no "run(" at all skip
# the parse entirely, and each distinct thread target is scanned once.

_THREAD_CTORS = ("Thread", "TDTask")
_THREAD_DISPATCHERS = ("EnqueueTask", "submit")
_THREAD_TARGET_KWARGS = ("target", "task")
_THREAD_BASES = ("Thread", "TDThread", "TDTask", "Timer")
_WORKER_RUN_MAX_BYTES = 131072
_WORKER_RUN_MAX_FINDINGS = 64


def _called_name(node):
    """Trailing callable name of a Call: 'Thread' for threading.Thread(...) too."""
    func = node.func
    if isinstance(func, _ast.Name):
        return func.id
    if isinstance(func, _ast.Attribute):
        return func.attr
    return None


def _module_bound_names(tree):
    """Names bound at MODULE scope only -- a method or local named `run` must
    not silence the lint on exactly the threading-heavy code it exists for."""
    bound = set()
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
            bound.add(node.name)
            continue  # do not descend into the body
        if isinstance(node, (_ast.Import, _ast.ImportFrom)):
            for alias in node.names:
                bound.add((alias.asname or alias.name).split(".")[0])
            continue
        if isinstance(node, _ast.Name) and isinstance(node.ctx, _ast.Store):
            bound.add(node.id)
        stack.extend(_ast.iter_child_nodes(node))
    return bound


def _run_calls_in(node, run_shadowed):
    """(label, lineno) for every worker-hostile run() call inside `node`.

    Only TD's global run() is the hazard: bare run(...) and td.run(...).
    subprocess.run and every other x.run() are deliberately not matched.
    """
    out = []
    for child in _ast.walk(node):
        if not isinstance(child, _ast.Call):
            continue
        func = child.func
        if isinstance(func, _ast.Name) and func.id == "run" and not run_shadowed:
            out.append(("run()", child.lineno))
        elif (isinstance(func, _ast.Attribute) and func.attr == "run"
                and isinstance(func.value, _ast.Name) and func.value.id == "td"):
            out.append(("td.run()", child.lineno))
    return out


def _direct_callees(node, defs):
    """Names called inside `node` that are defined in the same source -- a
    helper the thread target calls runs on the worker thread too."""
    names = []
    for child in _ast.walk(node):
        if isinstance(child, _ast.Call):
            name = _called_name(child)
            if name in defs and name not in names:
                names.append(name)
    return names


def worker_run_findings(source):
    """Findings for code a *thread* will execute that calls TD's global run().

    Covers functions handed to a thread as a target (plus one level of
    helpers they call in the same source) and the run() override of a
    threading.Thread subclass.

    Pure: source string in, list of {function, call, line, via} out.
    Unparseable source lints to nothing -- submitted code may be a fragment,
    and a lint must never be the thing that fails a write.
    """
    if not isinstance(source, str) or not source:
        return []
    if len(source) > _WORKER_RUN_MAX_BYTES or "run(" not in source:
        return []
    try:
        tree = _ast.parse(source)
    except Exception:  # noqa: BLE001
        return []

    defs = {}
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            defs.setdefault(node.name, node)

    run_shadowed = "run" in _module_bound_names(tree)

    resolved = []
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Call):
            name = _called_name(node)
            if name not in _THREAD_CTORS and name not in _THREAD_DISPATCHERS:
                continue
            expr = None
            for kw in node.keywords:
                if kw.arg in _THREAD_TARGET_KWARGS:
                    expr = kw.value
                    break
            # EnqueueTask(fn, ...) / executor.submit(fn, ...) pass the callable
            # positionally; Thread's first positional is `group`, so positional
            # targets are read for dispatchers only.
            if expr is None and name in _THREAD_DISPATCHERS and node.args:
                expr = node.args[0]
            if expr is None:
                continue
            if isinstance(expr, _ast.Lambda):
                resolved.append(("<lambda>", expr))
            elif isinstance(expr, (_ast.Name, _ast.Attribute)):
                key = expr.id if isinstance(expr, _ast.Name) else expr.attr
                body = defs.get(key)
                if body is not None:
                    resolved.append((key, body))
        elif isinstance(node, _ast.ClassDef):
            bases = set()
            for b in node.bases:
                if isinstance(b, _ast.Name):
                    bases.add(b.id)
                elif isinstance(b, _ast.Attribute):
                    bases.add(b.attr)
            if not bases.intersection(_THREAD_BASES):
                continue
            for stmt in node.body:
                if (isinstance(stmt, (_ast.FunctionDef, _ast.AsyncFunctionDef))
                        and stmt.name == "run"):
                    resolved.append((node.name + ".run", stmt))

    # Scan each distinct target once -- N spawn sites of one worker is one scan.
    scan, scanned = [], set()
    for label, body in resolved:
        key = (label, id(body))
        if key in scanned:
            continue
        scanned.add(key)
        scan.append((label, body, None))
        for callee in _direct_callees(body, defs):
            if defs[callee] is not body:
                scan.append((label, defs[callee], callee))

    findings = []
    for label, body, via in scan:
        for call, line in _run_calls_in(body, run_shadowed):
            findings.append({"function": label, "call": call,
                             "line": line, "via": via})
            if len(findings) >= _WORKER_RUN_MAX_FINDINGS:
                return findings
    return findings


def forbidden_builtins(code, forbidden=None):
    """Names from `forbidden` that `code` uses as **builtins**, not attributes.

    The check used to be ``if name in code`` -- a substring test over the raw
    source. ``par.eval()`` is the single most common call in TouchDesigner
    Python, and it contains "eval", so `execute_python` refused most
    legitimate scripts: reading any parameter, ``str(d.par.file.eval())``,
    a variable called ``retrieval``, even the word "open" in a comment. It
    cost two silent failures in one live session before anyone noticed the
    error text.

    Substring matching was also never a real defence -- ``getattr(__builtins__,
    'ev' + 'al')`` walks straight past it. This parses instead and matches a
    bare ``Name``, which is what a builtin call actually looks like:
    ``eval(...)`` and ``f = eval`` are caught; ``par.eval()`` and ``'eval'``
    in a string are not.

    A guard-rail against an obvious mistake, not a sandbox. With exec enabled,
    a caller holding the token can reach anything TouchDesigner can --
    ``docs/SECURITY.md`` says so plainly.

    Returns a sorted list of offending names. Raises SyntaxError for code that
    does not parse, so the caller can report that rather than run it.
    """
    forbidden = set(forbidden if forbidden is not None else FORBIDDEN_BUILTINS)
    tree = _ast.parse(code)
    hits = set()
    for node in _ast.walk(tree):
        # A bare name in any load/store position: eval(...), f = eval,
        # [eval][0](). An ast.Attribute (par.eval) is deliberately not a Name,
        # which is the whole distinction this function exists to make.
        if isinstance(node, _ast.Name) and node.id in forbidden:
            hits.add(node.id)
    return sorted(hits)


def threading_warning(source, where):
    """THREADING WARNING string for `source`, or None when it is clean."""
    findings = worker_run_findings(source)
    if not findings:
        return None
    detail = "; ".join(
        '"%s" reaches %s at line %d%s'
        % (f["function"], f["call"], f["line"],
           (" (via %s)" % f["via"]) if f["via"] else "")
        for f in findings[:5])
    return (
        "THREADING WARNING: %s -- thread target %s. TouchDesigner's global "
        "run() called off the main thread does not raise; it corrupts TD "
        "state and crashes later, far from the call site "
        "(Derivative-confirmed 2026-08-17). Queue the work to the main "
        "thread instead (e.g. append to a list a CHOP Execute drains)."
        % (where, detail)
    )


def touchdesigner_release(version, build):
    """Public TD release id from app.version/app.build (dcc-mcp #5).

    ``app.version`` still reports the legacy generation ("099"); the public
    year.build identifier lives on ``app.build``. Version-compat checks that
    compare against "2023.11000"-style corpus builds need the latter.
    """
    version = str(version).strip() if version is not None else ""
    build = str(build).strip() if build is not None else ""
    if build:
        if "." in build or not version:
            return build
        return "%s.%s" % (version, build)
    return version or "unknown"


#: How TouchDesigner opens a diagnostic message (optionally path-prefixed).
_DIAG_START = re.compile(r"^(?:/\S*:)?\s*(?:Error|Warning):")


def group_diagnostics(text):
    """Split one of TD's diagnostic strings into individual messages.

    ``errors()``/``warnings()``/``scriptErrors()`` each return a *single*
    newline-joined string (``OP_Class``), not a list. Splitting naively on
    newlines turns one Python traceback into a dozen "errors", which is how
    a single failing ``onCook`` comes back looking like a catastrophe.

    A traceback is therefore kept whole: it opens at
    ``Traceback (most recent call last):`` and closes on the next
    non-indented line, which is the exception line that terminates it
    (Embody v6.0.265 -- "counting one traceback as one error rather than one
    per line").
    """
    if not text:
        return []
    lines = [ln.rstrip() for ln in str(text).splitlines() if ln.strip()]
    if any(_DIAG_START.match(ln) for ln in lines):
        # TouchDesigner opens every message with "Error:" / "Warning:" (after a
        # "<path>:" prefix when read recursively) and continues it on lines
        # that are not always indented. Verified on 2025.33230:
        #   "  Error: NameError: name 'X' is not defined \n<string>, line 1, in
        #    <module>\nContext:(Extension 1) (/project1/c)"
        # is ONE error on three lines, and a traceback ends with its operator
        # path on a line of its own. Splitting on indentation made three
        # errors of the first and two of the second.
        groups, current = [], []
        for line in lines:
            if _DIAG_START.match(line) and current:
                groups.append("\n".join(current))
                current = []
            current.append(line)
        if current:
            groups.append("\n".join(current))
        return groups
    groups, current, in_traceback = [], [], False
    for line in lines:
        indented = line[:1].isspace()
        if not indented and not in_traceback and current:
            groups.append("\n".join(current))
            current = []
        current.append(line)
        if "Traceback (most recent call last)" in line:
            in_traceback = True
        elif in_traceback and not indented:
            in_traceback = False
            groups.append("\n".join(current))
            current = []
    if current:
        groups.append("\n".join(current))
    return groups


# A docked Info DAT carries plenty of routine text (resolution, format, cook
# time). Only lines that actually read as a compile failure are diagnostics.
_SHADER_ERROR_HINT = re.compile(
    r"\berror\b|\bfailed\b|\bundeclared\b|\bunresolved\b|\bsyntax\b|"
    r"\bcannot\b|\binvalid\b|\breserved\b", re.I)


def shader_error_lines(info_text):
    """Compile errors out of a GLSL operator's docked Info DAT text.

    ``op.errors()`` reports "(none)" for a shader that failed to compile: TD
    emits only a vague warning and writes the real message to the auto-docked
    Info DAT (Embody v6.0.264). Blank lines and the DAT's routine
    ``key: value`` telemetry are dropped so a healthy shader yields ``[]``.
    """
    out = []
    for line in group_diagnostics(info_text):
        first = line.splitlines()[0]
        if not _SHADER_ERROR_HINT.search(first):
            continue
        # "Cook Time: 0.4" style telemetry can contain the word "error" only
        # as part of a key like "Errors: 0" -- a zero count is not an error.
        if re.match(r"^\s*\w[\w ]*:\s*0\s*$", first):
            continue
        out.append(line)
    return out


#: Severity for each diagnostic kind. Script and shader failures are what the
#: network paints red, so they count as errors, not as a softer third thing.
_DIAGNOSTIC_SEVERITY = {
    "cook": "error",
    "script": "error",
    "shader": "error",
    "warning": "warning",
}


def split_diagnostics(errors, warnings, script_errors=None, shader_errors=None):
    """Every diagnostic as one severity- and kind-tagged list, plus counts.

    tdmcp #146: the bridge used to return only ``errors``, so a caller
    counting them read warnings as errors (or never saw them at all).

    Wave 12: TouchDesigner reports on *three* surfaces --- ``errors()``,
    ``warnings()`` and ``scriptErrors()`` --- plus GLSL compile text that
    appears on none of them. Reading two of the four meant an operator could
    sit red in the network while this bridge called it clean. ``kind``
    distinguishes them; ``severity`` keeps the old two-way split intact.
    """
    items = []
    for kind, messages in (("cook", errors),
                           ("script", script_errors),
                           ("shader", shader_errors),
                           ("warning", warnings)):
        for m in messages or []:
            items.append({"message": str(m),
                          "severity": _DIAGNOSTIC_SEVERITY[kind],
                          "kind": kind})
    return {
        "diagnostics": items,
        "total": len(items),
        "error_count": sum(1 for i in items if i["severity"] == "error"),
        "warning_count": sum(1 for i in items if i["severity"] == "warning"),
    }

# --- Data reduction (Embody's "never a blind dump" contract) ---------------
#
# A read tool exists to answer "what did this chain do to my data", and a raw
# dump answers that badly: it costs a caller thousands of tokens to look at
# 4,096 numbers and conclude "the values are between 0 and 1". Every reader
# below reduces by default and offers the raw form only on request.


def summarize_series(values, precision=4):
    """min/max/mean/std over a numeric series, skipping non-finite entries.

    Population standard deviation (the ``numpy`` default), so a single-sample
    channel reports ``std: 0.0`` rather than dividing by zero.
    """
    nums = []
    for v in values or []:
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            nums.append(f)
    if not nums:
        return {"count": 0, "min": None, "max": None, "mean": None, "std": None}
    n = len(nums)
    mean = sum(nums) / n
    variance = sum((x - mean) ** 2 for x in nums) / n
    return {"count": n,
            "min": round(min(nums), precision),
            "max": round(max(nums), precision),
            "mean": round(mean, precision),
            "std": round(math.sqrt(variance), precision)}


def summarize_column(cells, max_sample=5):
    """Per-column stats for a DAT column.

    A fully numeric column reduces to a stats block; anything else reports how
    many distinct values it holds plus a short sample, which is what a caller
    actually needs to know about a table of names or paths.
    """
    values = ["" if c is None else str(c) for c in (cells or [])]
    out = {"count": len(values),
           "empty": sum(1 for v in values if not v.strip())}
    if not values:
        return out
    stats = summarize_series(values)
    if stats["count"] == len(values):
        out["numeric"] = stats
        return out
    seen, sample = set(), []
    for v in values:
        if v not in seen:
            seen.add(v)
            if len(sample) < max_sample:
                sample.append(v)
    out["distinct"] = len(seen)
    out["sample"] = sample
    return out


def edge_rows(rows, edge=3):
    """First and last `edge` rows, with a marker for what was elided.

    Measured by Embody at ~17x smaller than a full dump for a real table, and
    it keeps the two things a caller reads a table for -- the header and the
    shape of the data -- instead of the middle nobody looks at.
    """
    rows = list(rows or [])
    if len(rows) <= edge * 2:
        return {"rows": rows, "elided": 0}
    return {"rows": rows[:edge] + rows[-edge:],
            "elided": len(rows) - edge * 2,
            "note": f"{len(rows) - edge * 2} middle rows elided; "
                    f"pass format='rows' for the full table"}


# --- TDN capture policy (mirrors td_mcp/tdn; the bridge cannot import it) --
#
# The bridge is pasted into a Text DAT, so it cannot import td_mcp. These two
# policies therefore live in both places and must agree; the offline module
# `td_mcp/tdn/__init__.py` is the authority and carries the full rationale.

def suggest_parameter(name, available, cutoff=0.6):
    """The closest real parameter name to `name`, or None.

    TouchDesigner parameter names are case-sensitive and inconsistent between
    built-ins (lowercase: `period`) and custom parameters (capitalised:
    `Port`), so a case-insensitive pass runs after the exact-case one --
    `port` should find `Port`.
    """
    candidates = [str(c) for c in (available or [])]
    if not name or not candidates:
        return None
    hit = difflib.get_close_matches(str(name), candidates, n=1, cutoff=cutoff)
    if hit:
        return hit[0]
    lowered = {c.lower(): c for c in candidates}
    hit = difflib.get_close_matches(str(name).lower(), list(lowered), n=1,
                                    cutoff=cutoff)
    return lowered[hit[0]] if hit else None


#: Mean per-tile luminance change below which consecutive frames are "the same
#: picture". Comfortably above sampling jitter, well below any real animation.
STATIC_THRESHOLD = 1.0


def motion_verdict(signatures, threshold=STATIC_THRESHOLD):
    """Whether a sequence of frame signatures shows any movement.

    Mirrors ``td_mcp.vision.motion_verdict`` (the bridge cannot import it).
    A single-frame verdict cannot tell "renders correctly" from "renders
    correctly and is frozen" -- the most common silent failure in a feedback
    or audio-reactive network. Fewer than two usable frames yields
    ``is_static: None``: unknown, not false, because claiming a network
    animates on the strength of one frame is the error being fixed.
    """
    usable = [s for s in signatures or [] if s]
    if len(usable) < 2:
        return {"frames": len(usable), "is_static": None,
                "max_delta": None, "mean_delta": None,
                "caption": "not enough frames to judge motion"}
    width = min(len(s) for s in usable)
    deltas = []
    for a, b in zip(usable, usable[1:]):
        deltas.append(sum(abs(a[i] - b[i]) for i in range(width)) / width)
    max_delta = max(deltas)
    mean_delta = sum(deltas) / len(deltas)
    is_static = max_delta < threshold
    return {
        "frames": len(usable),
        "is_static": is_static,
        "max_delta": round(max_delta, 4),
        "mean_delta": round(mean_delta, 4),
        "caption": (f"Viewport is static across {len(usable)} frames - the "
                    f"render is frozen (max tile delta {max_delta:.3f})."
                    if is_static else
                    f"Viewport is animating across {len(usable)} frames "
                    f"(max tile delta {max_delta:.3f})."),
    }


#: Operator family suffixes, longest first so `POP` cannot shadow `TOP`.
_OP_FAMILIES = ("COMP", "CHOP", "SOP", "TOP", "MAT", "DAT", "POP")


def normalize_op_type(op_type):
    """A TouchDesigner opType string from either spelling of an operator name.

    ``COMP.create`` takes a *type*, and the only string it accepts is the
    camel form: ``noiseTOP``, ``moviefileinTOP``, ``glslmultiTOP``. The
    documentation and this project's own corpus use display names --
    ``Noise TOP``, ``Movie File In TOP``, ``GLSL Multi TOP`` -- and passing one
    of those to ``create`` fails as an unknown type. Lowercase every word,
    concatenate, and restore the family suffix in the case TD expects.

    An unrecognised string is returned unchanged: this normalizes, it does not
    validate, and TD's own error message for a genuinely unknown type is
    better than any this could invent.
    """
    if not isinstance(op_type, str):
        return op_type
    text = op_type.strip()
    if not text:
        return text
    parts = text.split()
    if len(parts) > 1:
        family = parts[-1].upper()
        if family in _OP_FAMILIES:
            return "".join(p.lower() for p in parts[:-1]) + family
        return "".join(parts)
    for family in _OP_FAMILIES:
        if text.upper().endswith(family) and len(text) > len(family):
            # TD class names have an all-lowercase prefix: 'NoiseTOP' -> 'noiseTOP'.
            return text[:-len(family)].lower().replace("_", "") + family
    return text


def _is_op_class(attr_name, obj):
    """True if ``obj`` is a concrete TouchDesigner operator class (built-in or C++ custom OP)."""
    if not isinstance(obj, type):
        return False
    return any(attr_name.endswith(fam) and len(attr_name) > len(fam) for fam in _OP_FAMILIES)


def _resolve_op_type(op_type):
    """Resolve an operator type name to ``(canonical_name, td_class_or_None)``.

    Built-in TouchDesigner classes have lowercase prefixes (``noiseTOP``), while
    installed C++ Custom Operators always start with an uppercase letter
    (``FftcustomCHOP``, ``EssentiaspectrumCHOP``). ``normalize_op_type``
    lowercases the prefix for built-ins; this helper also resolves custom OP
    classes from the live ``td`` module so ``create_node``, ``describe_op_type``,
    ``build_network``, and ``import_recipe`` all work on custom operators.
    """
    raw = (op_type or "").strip() if isinstance(op_type, str) else ""
    norm = normalize_op_type(raw)
    try:
        import td as _td
    except Exception:  # noqa: BLE001 - outside TD (the test double)
        return norm, None
    # 1. Built-in fast path (exact normalized name, e.g. noiseTOP).
    cls = getattr(_td, norm, None)
    if _is_op_class(norm, cls):
        return norm, cls
    # 2. Exact caller spelling (e.g. FftcustomCHOP, MyCustomTOP).
    if raw and raw != norm:
        cls = getattr(_td, raw, None)
        if _is_op_class(raw, cls):
            return raw, cls
    # 3. Capitalized custom-OP form from display/lower spelling
    #    (e.g. "fftcustomCHOP" or "Fft Custom CHOP" -> "FftcustomCHOP").
    if norm:
        cap = norm[0].upper() + norm[1:]
        cls = getattr(_td, cap, None)
        if _is_op_class(cap, cls):
            return cap, cls
    # 4. Case-insensitive fallback across installed custom/built-in OP classes.
    want = norm.lower()
    if want:
        for attr in dir(_td):
            if attr.lower() == want:
                obj = getattr(_td, attr, None)
                if _is_op_class(attr, obj):
                    return attr, obj
    return norm, None


#: Tag prefix marking one parameter as runtime state, not configuration.
EXCLUDE_TAG_PREFIX = "tdn_exclude:"


def excluded_parameter_names(tags):
    """Parameter names an operator's tags mark as runtime state.

    ``tdn_exclude:Port`` means "export this operator, its wiring and its other
    parameters, but not this parameter's constant value" -- for a negotiated
    port, a session file path, a live readout. The tag lives on the operator so
    it reaches parameters on non-COMP operators, which is exactly where `Port`
    and `file` live.
    """
    out = []
    for tag in tags or []:
        text = str(tag)
        if text.startswith(EXCLUDE_TAG_PREFIX):
            name = text[len(EXCLUDE_TAG_PREFIX):].strip()
            if name:
                out.append(name)
    return out


def dat_text_policy(text, file_backed=False, externalized=False):
    """Whether a DAT's text is embedded in an export. ``(embed, source)``.

    "Skip what a file already holds", never "throw authored code away": if the
    content lives in a file that travels with the project, embedding only
    duplicates it; if it does not, the export is the ONLY copy. Any doubt
    embeds -- a wrong call here loses a shader or a callback permanently.
    """
    if not text:
        return False, "empty"
    if file_backed or externalized:
        return False, "file"
    return True, "embedded"


# --- MCP protocol version negotiation ---------------------------------------
#
# Lived in td_mcp/streamable_http.py until v1.12.0 -- a module the bridge could
# not import inside TouchDesigner and whose `_handle_jsonrpc` the bridge's own
# copy shadowed anyway, so the negotiation there never ran. It runs here.

#: Newest first: every version whose request/response surface this transport
#: implements. None of them requires a feature it lacks.
SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-06-18", "2024-11-05")

#: MCP: a server that does not support the requested version "SHOULD respond
#: with the latest version it supports" -- the newest, not the oldest.
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


def negotiate_protocol_version(requested):
    """The protocol version to answer an `initialize` with.

    Echo the client's version when we speak it; otherwise answer with our
    newest and let the client decide. Returns ``(version, is_exact_match)``.
    """
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested, True
    return DEFAULT_PROTOCOL_VERSION, False


def server_capabilities(protocol_version=None):
    """Capabilities to advertise: exactly the methods `_handle_jsonrpc` serves.

    No `logging` -- the bridge implements no `logging/setLevel`, and
    advertising a capability that is not there invites a call that fails.
    """
    return {"tools": {}, "resources": {}, "prompts": {}}


# ===========================================================================
# END PURE HELPERS
# ===========================================================================

# Recovery-hint rules (Embody-style): (compiled regex, cause, action, next_tools)
RECOVERY_HINT_RULES = [
    # Specific rules first: matching is first-hit, and the generic `par\b`
    # rule below used to claim the forbidden-builtin error because its text
    # mentions `par.eval()`.
    (re.compile(r"forbids the builtin", re.I),
     "execute_python refused a builtin it blocks (open/eval/exec/compile/"
     "globals/locals/__import__).",
     "Use import statements, pathlib.Path(...).read_text()/write_text(), and "
     "TD's own methods (op(), par.eval()); set optional inputs with try/except "
     "NameError instead of globals().",
     ["execute_python"]),
    (re.compile(r"contains a wildcard|must be an operator path string", re.I),
     "A path argument was a pattern or a number; op() would resolve it to an "
     "operator nobody named.",
     "Pass one exact path. find_nodes(query='noise*') lists what a pattern matches.",
     ["find_nodes", "list_nodes"]),
    (re.compile(r"different networks", re.I),
     "Wires only join operators inside the same COMP.",
     "Reference the far operator with a Select operator, or pass it through "
     "In/Out operators of the COMP.",
     ["create_node", "set_parameters"]),
    (re.compile(r"'NoneType' object has no attribute", re.I),
     "An op() lookup returned None: a path in the code or expression does not "
     "exist (annotations and other utility operators are also invisible to op()).",
     "Check the path with list_nodes / find_nodes; guard with `if n is not None`.",
     ["find_nodes", "list_nodes"]),
    (re.compile(r"TD_MCP_ALLOW_EXEC|TD_MCP_EXEC_MODE|code-bearing", re.I),
     "This bridge runs with code execution disabled.",
     "Use the typed tools (create_node, set_parameters, connect_nodes) or ask "
     "the user to enable exec on the td_mcp component.",
     ["describe_td_tools", "set_parameters"]),
    (re.compile(r"protected|bridge component|self[_ ]path", re.I),
     "The target is the TD_MCP bridge itself (or a protected path).",
     "Work in /project1 or another COMP; the bridge refuses edits that would "
     "cut the connection you are using.",
     ["list_nodes"]),
    (re.compile(r"cook|not cooked|invalid operation", re.I),
     "The operator could not cook or the operation was invalid.",
     "Check the operator exists and is cooked; verify parameter names with td_docs_parameter.",
     ["td_docs_parameter", "get_errors"]),
    (re.compile(r"no such|not found|unknown operator", re.I),
     "The path or operator type was not found.",
     "List nodes under the parent with list_nodes and confirm the type spelling.",
     ["list_nodes", "td_docs_family"]),
    (re.compile(r"parameter|par\b", re.I),
     "A parameter name was invalid for this operator.",
     "Read the exact names with describe_op_type (type) or "
     "get_parameter_info (existing node) before setting values.",
     ["describe_op_type", "get_parameter_info"]),
    (re.compile(r"python|exec|syntax", re.I),
     "The Python snippet failed to execute.",
     "Fix the Python (check op() paths and imports) and retry.",
     ["td_docs_python", "get_errors"]),
    (re.compile(r"timeout|timed out", re.I),
     "The request timed out (likely a heavy cook).",
     "Retry with a smaller network or raise the client timeout.",
     ["get_errors"]),
]


def recovery_hints(message):
    for rx, cause, action, next_tools in RECOVERY_HINT_RULES:
        if rx.search(message or ""):
            return {"cause": cause, "action": action, "next_tools": next_tools[:2]}
    return None


def _resolve_path(path):
    if not path:
        return ""
    # resolve *here or *this using TD's ui API
    here_path = "/project1"
    this_path = ""
    try:
        import ui
        curr = ui.panes.current
        if curr and hasattr(curr, "owner") and curr.owner:
            here_path = curr.owner.path
            sel = curr.owner.selectedOps
            if sel:
                this_path = sel[0].path
        else:
            for p in ui.panes:
                if hasattr(p, "owner") and p.owner:
                    here_path = p.owner.path
                    sel = p.owner.selectedOps
                    if sel:
                        this_path = sel[0].path
                        break
                    break
    except Exception:
        pass

    path = path.replace("*here", here_path)
    if this_path:
        path = path.replace("*this", this_path)
    else:
        path = path.replace("*this", here_path)
    return path


#: Arguments that name ONE operator. (``find_nodes.query`` is a pattern and is
#: deliberately not here.)
_PATH_ARGS = ("path", "from_path", "to_path", "other_path", "new_parent",
              "target_parent")
_PATH_WILDCARDS = "*?["


def path_argument_error(tool, args):
    """Refuse a path argument that is not one exact operator path. Pure.

    Verified on 2025.33230: ``td.op()`` resolves a pattern to ONE arbitrary
    match (``op('.../glob_*')`` returned ``glob_beta`` although ``glob_alpha``
    was created first and sorts first) and resolves a number to the operator
    with that id (``op(5)`` is ``/sys/drag``). Either way a tool would act --
    delete, rewire, overwrite -- on an operator nobody named, and report
    success. ``*here`` / ``*this`` are this bridge's own pointers and stay.
    """
    for key in _PATH_ARGS:
        value = (args or {}).get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            return {"ok": False, "error_code": "bad_path",
                    "error": "%s: `%s` must be an operator path string, got %s"
                             % (tool, key, type(value).__name__)}
        bare = value.replace("*here", "").replace("*this", "")
        if any(ch in bare for ch in _PATH_WILDCARDS):
            return {"ok": False, "error_code": "wildcard_path",
                    "error": "%s: `%s`=%r contains a wildcard. TouchDesigner would "
                             "resolve it to one arbitrary match, so it is refused; pass "
                             "the exact path (find_nodes lists what a pattern matches)"
                             % (tool, key, value),
                    "next_tools": ["find_nodes", "list_nodes"]}
    return None


def _op(path):
    if not isinstance(path, str):
        return None  # op(5) is the operator with id 5, never what was meant
    resolved = _resolve_path(path)
    if not resolved or any(ch in resolved for ch in _PATH_WILDCARDS):
        return None
    return op(resolved)


def _start_node(path):
    """Where a listing or scan starts: ``path``, or the root when none is given.

    None when a path WAS given and nothing is there. Seven readers used to say
    ``_op(path) or root``, so a mistyped path listed the whole project and came
    back looking like an answer.
    """
    if path:
        return _op(path)
    return root  # noqa: F821 - TD global


def _current_parent():
    """TD's global ``parent()`` -- the COMP this bridge DAT lives in.

    Reached through a helper on purpose. Three handlers used to read
    ``parent = _op(path) or parent()``: assigning ``parent`` makes it local
    for the whole function, so the fallback call raised UnboundLocalError.
    Only on the error path -- a valid path short-circuits the ``or`` -- which
    is how it survived. A bad parent path now says "parent not found".

    And not ``parent()`` itself: evaluated in this DAT that is the bridge's own
    COMP (``/project1/td_mcp``), so every path-less ``create_node`` landed
    inside the bridge. The default is the network the user is looking at
    (``*here``), never the bridge, else ``/project1``.
    """
    home = _bridge_home()
    node = _op("*here")
    if node is not None and _inside_bridge(node.path, home):
        node = None
    if node is None:
        node = op("/project1")  # noqa: F821 - TD global
    return node if node is not None else parent()  # noqa: F821


def _inside_bridge(path, home=None):
    home = _bridge_home() if home is None else home
    if not home or home == "/" or not path:
        return False
    return path == home or path.startswith(home + "/")


def _op_type(node):
    """``OP.OPType`` ('noiseTOP'): the name ``COMP.create()`` accepts.

    ``OP.type`` is the family-less short form ('noise') and cannot rebuild an
    operator -- a recipe that recorded it failed on import with "Unknown
    operator type. Value:'constant'".
    """
    return getattr(node, "OPType", None) or getattr(node, "type", "")


def _int_of(node, name, default=0):
    """An int attribute that some operator families expose as a method."""
    value = getattr(node, name, default)
    if callable(value):
        try:
            value = value()
        except Exception:  # noqa: BLE001
            return default
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _input_sources(node):
    """``[(input_index, upstream_op, upstream_output_index), ...]``.

    Connector_Class: a connector's ``connections`` is the list of *connectors*
    on the far end, and the operator there is ``connector.owner``. There is no
    ``outputOP``/``inputOP``; reading those raised AttributeError inside a
    bare except at six sites, so every wiring read -- get_node,
    get_connections, export_recipe, map_network -- came back empty in the
    first live session that got that far.
    """
    out = []
    try:
        for i, ic in enumerate(node.inputConnectors):
            for c in (ic.connections or []):
                owner = getattr(c, "owner", None)
                if owner is not None:
                    out.append((i, owner, int(getattr(c, "index", 0) or 0)))
    except Exception:  # noqa: BLE001
        pass
    return out


def _output_targets(node):
    """``[(output_index, downstream_op, downstream_input_index), ...]``."""
    out = []
    try:
        for i, oc in enumerate(node.outputConnectors):
            for c in (oc.connections or []):
                owner = getattr(c, "owner", None)
                if owner is not None:
                    out.append((i, owner, int(getattr(c, "index", 0) or 0)))
    except Exception:  # noqa: BLE001
        pass
    return out


def _is_protected(path):
    if not PROTECTED:
        return False
    node = _op(path)
    for p in PROTECTED:
        if path == p or (node is not None and node.path.startswith(p + "/")):
            return True
    return False


def _bridge_home():
    """Path of the COMP this bridge DAT lives in (``/project1/td_mcp``), or None
    outside TouchDesigner."""
    try:
        home = me.parent()  # noqa: F821 - TD global: the bridge Text DAT
        return home.path if home is not None else None
    except Exception:  # noqa: BLE001
        return None


def _self_guard(path, tool, ancestors=False):
    """Refuse a mutation aimed at the bridge itself.

    Derivative's TDMCP 1.1.57 fences every mutating tool off its own component
    after finding `set_parameters` could switch its authentication off; Embody
    v6.2.49 refuses a call that would destroy its own host. Same rule here: the
    connection the agent is using must not be editable through itself.
    ``ancestors=True`` (delete) also refuses a parent of the bridge -- deleting
    ``/project1`` deletes the server answering the call. Read-only tools are not
    fenced; ``execute_python`` is not either, and is documented as such.
    """
    home = _bridge_home()
    if home == "/":
        home = None  # a bridge loaded bare (no component) has no home to fence
    node = _op(path) if path else None
    target = node.path if node is not None else (path or "")
    if home and target:
        inside = _inside_bridge(target, home)
        above = ancestors and (target == "/" or home.startswith(target.rstrip("/") + "/"))
        if inside or above:
            return {"ok": False, "error_code": "self_path",
                    "error": "%s refused: %s %s the TD_MCP bridge component (%s); "
                             "editing it would cut this connection"
                             % (tool, target, "contains" if above and not inside else "is inside", home)}
    if _is_protected(target or path):
        return {"ok": False, "error_code": "protected",
                "error": "%s refused: path is protected: %s" % (tool, target or path)}
    if ancestors and target:
        # Deleting /project1 deletes every protected path inside it.
        base = target.rstrip("/") + "/"
        inner = [p for p in PROTECTED if target == "/" or p.startswith(base)]
        if inner:
            return {"ok": False, "error_code": "protected",
                    "error": "%s refused: %s contains protected path(s) %s"
                             % (tool, target, ", ".join(inner[:5]))}
    return None


def _family_of(node):
    try:
        return node.family
    except Exception:  # noqa: BLE001
        return ""


def _auto_position(parent_node, family):
    """Lane-based auto placement (benoitliard): same-family siblings share a
    horizontal row; a new family gets its own fresh row beneath the network."""
    spacing = 220
    siblings = list(parent_node.children)
    row_y = None
    max_x = 0
    for c in siblings:
        if _family_of(c) == family:
            row_y = getattr(c, "nodeY", 0)
            max_x = max(max_x, c.nodeX)
    if row_y is None:
        row_y = (min((getattr(c, "nodeY", 0) for c in siblings), default=0) - spacing) if siblings else 0
        new_x = 0
    else:
        new_x = max_x + spacing
    return [new_x, row_y]


def _do_create(path, type, name=None, nodeX=None, nodeY=None):
    """Create a node of the given operator type at ``path`` (or *here*)."""
    if not ALLOW_EXEC:
        sources = code_bearing_sources(op_type=type)
        if sources:
            return code_route_denied("create_node", sources)
    parent = _op(path) if path else _current_parent()
    if parent is None:
        return {"ok": False, "error": f"parent not found: {path}"}
    # COMP.create(opType, name) -- type FIRST. The arguments were reversed
    # here, so every create asked TouchDesigner for an operator whose type was
    # the caller's chosen *name*; with no name given it asked for a type of
    # "TOP", the last word of the display name. `create_node` and everything
    # built on it (build_and_verify, import_recipe, the scaffolds) could not
    # have worked against a real TouchDesigner.
    op_name, op_cls = _resolve_op_type(type)
    op_arg = op_cls if op_cls is not None else op_name
    node = parent.create(op_arg, name) if name else parent.create(op_arg)
    if name and getattr(node, "name", name) != name:
        # Verified on 2025.33230: create('annotateCOMP', 'my_note') comes back
        # as 'annotate1'; the name has to be assigned afterwards.
        try:
            node.name = name
        except Exception:  # noqa: BLE001 - reported through the returned path
            pass
    try:
        if nodeX is not None and nodeY is not None:
            node.nodeX, node.nodeY = nodeX, nodeY
        else:
            node.nodeX, node.nodeY = _auto_position(parent, getattr(node, "family", ""))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "path": node.path,
            "position": [getattr(node, "nodeX", 0), getattr(node, "nodeY", 0)]}


def _do_delete(path):
    """Delete the node at ``path`` (refuses protected paths)."""
    if _is_protected(path):
        return {"ok": False, "error": f"path is protected from deletion: {path}"}
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    # Verified on 2025.33230: destroying an operator in the middle of a chain
    # does not leave a gap -- TouchDesigner wires its first input straight into
    # everything it fed. Usually wanted, never announced; so say what happened.
    deleted = node.path
    fed_from = [o.path for _i, o, _oi in _input_sources(node)]
    feeding = [(o.path, i) for _oi, o, i in _output_targets(node)]
    node.destroy()
    out = {"ok": True, "deleted": deleted}
    rewired, unwired = [], []
    for target_path, index in feeding:
        target = _op(target_path)
        if target is None:
            continue
        now = [o.path for i, o, _ in _input_sources(target) if i == index]
        if now:
            rewired.append({"to": "%s[%d]" % (target_path, index), "now_from": now[0]})
        else:
            unwired.append("%s[%d]" % (target_path, index))
    if rewired:
        out["rewired"] = rewired
        out["note"] = ("TouchDesigner connected the deleted operator's input (%s) to what "
                       "it was feeding" % (fed_from[0] if fed_from else "?"))
    if unwired:
        out["left_unwired"] = unwired
    return out


def _json_safe(value):
    """Recursively convert a TD Python value to JSON-safe form (TDPilot exec shape).

    Handles non-finite floats (inf / -inf / nan -> None, since those produce
    invalid JSON tokens) and numpy scalars/arrays so TouchDesigner's numpyArray()
    output serializes to valid JSON (mrinalghosh: emit valid values for
    non-finite floats and serialize numpy scalars as numbers, not str()).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        # Non-finite floats produce invalid JSON (Infinity / NaN tokens).
        if not math.isfinite(value):
            return None
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value
    # numpy scalars (np.float64, np.int32, np.bool_, ...) → native Python.
    try:
        import numpy as _np
        if isinstance(value, _np.generic):
            return _json_safe(value.item())
        if isinstance(value, _np.ndarray):
            return [_json_safe(v) for v in value.tolist()]
    except ImportError:
        pass
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in list(value)]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    # TD objects: prefer .path/.name, then x/y/z vector-ish attributes.
    if hasattr(value, "path") and hasattr(value, "name"):
        return {"path": str(value.path), "name": str(value.name),
                "type": str(getattr(value, "type", type(value).__name__))}
    if all(hasattr(value, a) for a in ("x", "y")):
        return [_json_safe(value.x), _json_safe(value.y),
                _json_safe(getattr(value, "z", None)),
                _json_safe(getattr(value, "w", None))]
    return str(value)


def _serialize_exec_result(value):
    structured_types = (type(None), bool, int, float, str, dict, list, tuple, set)
    return {
        "result": _json_safe(value),
        "result_type": type(value).__name__,
        "result_is_structured": isinstance(value, structured_types),
    }


def _sequences(node):
    """The sequences of ``node`` that can be reached without cooking it.

    Verified on 2025.33230: ITERATING ``OP.seq`` cooks an operator that has
    never cooked -- totalCooks 0 -> 1 for a Constant CHOP, a Noise TOP and an
    Alembic SOP alike, even inside /sys/quiet with cooking off (the Alembic SOP
    read its file; a device operator would open its device). On an operator
    that has cooked it adds no cook. So a never-cooked operator's sequences are
    found through its visible parameters (``Par.sequence``), which cooks
    nothing; a sequence none of whose parameters exist yet (Primitive POP
    ``pt``) stays out of sight until the operator first cooks.
    """
    try:
        cooked = int(getattr(node, "totalCooks", 1) or 0) > 0
    except (TypeError, ValueError):
        cooked = True
    if cooked:
        try:
            return list(node.seq)
        except Exception:  # noqa: BLE001 - no sequences, or a build without OP.seq
            return []
    found = {}
    try:
        for par in node.pars():
            seq = getattr(par, "sequence", None)
            if seq is not None:
                found.setdefault(str(getattr(seq, "name", seq)), seq)
    except Exception:  # noqa: BLE001
        pass
    return list(found.values())


def _sequence_sizes(node):
    """``{sequence name: block count}`` for an operator."""
    out = {}
    for seq in _sequences(node):
        try:
            out[str(seq.name)] = int(seq.numBlocks)
        except Exception:  # noqa: BLE001
            continue
    return out


def _materialize_sequences(node):
    """Make an operator's sequence parameters visible to ``node.par`` / ``pars()``.

    Verified on 2025.33230: block parameters exist lazily. A Primitive POP
    reports one ``pt`` block while ``pars()`` lists no ``pt*`` parameter at all
    -- they appear only once something touches them. Walking
    ``seq.blocks[i].par`` does that without adding a block (unlike
    ``par[name]``, see :func:`_grows_sequence`) and, through
    :func:`_sequences`, without cooking anything.
    """
    for seq in _sequences(node):
        try:
            for block in seq.blocks:
                for _par in block.par:
                    pass
        except Exception:  # noqa: BLE001
            continue


def _grows_sequence(node, name):
    """The ``(sequence name, blocks)`` a LOOKUP of ``name`` would grow, else None.

    Verified on 2025.33230: reading a sequence parameter that is past the last
    block creates it. ``op.par['const4value']`` on a one-channel Constant CHOP
    returned a parameter and left the operator with five channels; so did
    ``getattr(op.par, 'const7value')``. A read-only tool must not look such a
    name up -- checking that it exists would change the network.
    """
    if not isinstance(name, str):
        return None
    for seq in _sequences(node):
        try:
            prefix, blocks = str(seq.name), int(seq.numBlocks)
        except Exception:  # noqa: BLE001
            continue
        match = re.match(r"%s(\d+)" % re.escape(prefix), name)
        if match and int(match.group(1)) >= blocks:
            return prefix, blocks
    return None


def _read_par(node, name):
    """``node.par[name]`` for read-only tools: None instead of growing a sequence."""
    if not name or _grows_sequence(node, name) is not None:
        return None
    try:
        return node.par[name]
    except Exception:  # noqa: BLE001
        return getattr(node.par, name, None)


def _par_mode_name(par):
    mode = getattr(par, "mode", None)
    name = getattr(mode, "name", None) or str(mode or "")
    return name.split(".")[-1].upper()


def _par_reading(par):
    """``(value, mode_info_or_None)`` for one parameter, read the way TD shows it.

    ``Par.val`` is the CONSTANT slot only: verified on 2025.33230, a parameter
    whose expression is ``1.5 + 1.5`` reads ``val`` 1.0 and ``eval()`` 3.0, and
    a bound one reads its stale constant instead of its master. So the value is
    ``eval()``; the mode, expression, bind master or export source ride along
    for anything not CONSTANT (Embody v6.3.8, issue #201); and an expression
    that cannot evaluate reports ``<eval error: ...>`` instead of failing the
    whole read.
    """
    mode = _par_mode_name(par)
    info = None
    try:
        value = _json_safe(par.eval())
    except Exception as exc:  # noqa: BLE001 - a broken expression is data
        value = "<eval error: %s>" % str(exc)[:160]
        info = {"mode": mode, "eval_error": True}
    if mode and mode != "CONSTANT":
        info = dict(info or {}, mode=mode)
        if mode == "EXPRESSION":
            info["expr"] = str(getattr(par, "expr", "") or "")
        elif mode == "BIND":
            info["bindExpr"] = str(getattr(par, "bindExpr", "") or "")
            master = getattr(par, "bindMaster", None)
            if master is not None:
                owner = getattr(master, "owner", None)
                info["bindMaster"] = ("%s:%s" % (owner.path, master.name)
                                      if owner is not None and hasattr(master, "name")
                                      else str(master))
        elif mode == "EXPORT":
            src = getattr(par, "exportSource", None)
            if src is not None:
                info["exportSource"] = _json_safe(src)
            exp_op = getattr(par, "exportOP", None)
            if exp_op is not None:
                info["exportOP"] = getattr(exp_op, "path", str(exp_op))
    return value, info


def _do_get_parameters(path, detail="normal", names=None, non_default=False):
    """Read a node's parameter values as TD shows them (eval, not the constant slot).

    ``names``: comma list or glob(s) to filter; ``non_default``: only values
    that differ from the operator's defaults (the token-efficient read). Up to
    40 by default; all on detailLevel='full'. Non-constant parameters are also
    described under ``modes`` (expression / bind master / export source).
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    _materialize_sequences(node)
    pars = list(node.par)
    if names:
        pats = [n.strip() for n in (names.split(",") if isinstance(names, str) else names)
                if str(n).strip()]
        pars = [p for p in pars if any(fnmatch.fnmatchcase(p.name, pat) for pat in pats)]
    if non_default:
        pars = [p for p in pars if not getattr(p, "isDefault", False)]
    params, modes = {}, {}
    for p in pars:
        value, info = _par_reading(p)
        params[p.name] = value
        if info:
            modes[p.name] = info
    total = len(params)
    if detail == "brief":
        return {"ok": True, "count": total, "non_constant": len(modes)}
    if detail != "full" and total > 40:
        keep = list(params)[:40]
        params = {k: params[k] for k in keep}
        modes = {k: v for k, v in modes.items() if k in params}
    out = {"ok": True, "params": params}
    if modes:
        out["modes"] = modes
    if len(params) < total:
        out["truncated"] = True
        out["total"] = total
        out["hint"] = "pass detailLevel='full', a names filter, or non_default=true"
    return out


def _do_get_parameter_info(path, names=None):
    """Full per-parameter schema (touch_mcp `td_get_parameter_info` idea).

    ``names`` is a comma-separated string or list of parameter names; empty
    means "all". Returns per-parameter label/value/mode/default/page/style and
    bounds/menu info where available.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if isinstance(names, str):
        names = [n.strip() for n in names.split(",") if n.strip()]
    _materialize_sequences(node)
    if not names:
        names = [p.name for p in node.par]
    out, missing = {}, {}
    for nm in names:
        grows = _grows_sequence(node, nm)
        if grows is not None:
            missing[nm] = ("sequence %r has %d block(s); reading this name would add "
                           "blocks, so it was not looked up" % grows)
            continue
        par = _read_par(node, nm)
        if par is None:
            missing[nm] = (suggest_parameter(nm, [p.name for p in node.par])
                           or "no such parameter")
            continue
        entry = {
            "name": par.name,
            "label": getattr(par, "label", nm),
            "value": _json_safe(par.eval() if hasattr(par, "eval") else par.val),
            "mode": str(getattr(par, "mode", "")),
            # The expression IS the configuration; `value` is one momentary
            # reading of it. Without this an agent could see mode=EXPRESSION
            # and had no way to learn, preserve or repair the expression.
            "expr": str(getattr(par, "expr", "") or ""),
            "bindExpr": str(getattr(par, "bindExpr", "") or ""),
            "isDefault": bool(getattr(par, "isDefault", False)),
            "default": _json_safe(getattr(par, "default", None)),
            "page": str(getattr(getattr(par, "page", None), "name", None) or ""),
            "style": str(getattr(par, "style", "")),
            "enable": bool(getattr(par, "enable", True)),
            "readOnly": bool(getattr(par, "readOnly", False)),
            "isCustom": bool(getattr(par, "isCustom", False)),
        }
        for attr in ("min", "max", "clampMin", "clampMax"):
            try:
                entry[attr] = _json_safe(getattr(par, attr))
            except Exception:  # noqa: BLE001
                pass
        try:
            if str(getattr(par, "style", "")) in ("Menu", "MenuIndex", "StrMenu", "Str"):
                entry["menuNames"] = [str(x) for x in getattr(par, "menuNames", [])]
                entry["menuLabels"] = [str(x) for x in getattr(par, "menuLabels", [])]
        except Exception:  # noqa: BLE001
            pass
        out[nm] = entry
    result = {"ok": True, "parameters": out}
    if missing:
        result["missing"] = missing
    sizes = _sequence_sizes(node)
    if sizes:
        result["sequences"] = sizes
    return result


def _do_bind_parameter_expression(path, param, expression):
    """Bind a parameter expression with eval-error reporting (mrinalghosh idea).

    Sets ``par.expr``, snaps ``par.mode`` to EXPRESSION, evals, and returns any
    *new* cook errors so a bad expression never silently no-ops.
    """
    if not ALLOW_EXEC:
        return code_route_denied("bind_parameter_expression",
                                 ["parameter expression %s" % (param,)])
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    par = getattr(node.par, param, None)
    if par is None:
        return {"ok": False, "error": f"unknown parameter {param!r}"}
    # A bad expression shows up as a *new* cook error (or a new traceback on a
    # DAT's callback), so snapshot before and diff after. This used to read
    # `node.errors` as an attribute inside a bare except, so `before` and
    # `after` were both always `[]` -- `op_errors` could never be non-empty and
    # the whole "eval-error reporting" contract was dead on arrival.
    before = _node_errors(node)
    try:
        par.expr = expression
        mode_cls = type(par.mode)
        par.mode = getattr(mode_cls, "EXPRESSION", par.mode)
        value = _json_safe(par.eval() if hasattr(par, "eval") else par.val)
        err = None
    except Exception as e:  # noqa: BLE001
        value = None
        err = f"{type(e).__name__}: {e}"
    after = _node_errors(node)
    new_errors = [e for e in after if e not in before]
    return {"ok": True, "path": node.path, "param": param,
            "expression": expression, "mode": str(par.mode),
            "value": value, "error": err, "op_errors": new_errors}


def _diag_call(node, method_name, recurse=False):
    """Call one of TD's diagnostic accessors and split it into messages.

    ``errors``/``warnings``/``scriptErrors`` are **methods returning str**
    (``OP_Class``), not iterable attributes. Reading them as attributes yields
    a bound method: truthy, so an ``or []`` fallback never fires, and
    ``list(...)`` raises ``TypeError: 'method' object is not iterable``. That
    is what this bridge did at six call sites, so ``get_errors`` always failed
    and every other reader swallowed the exception and reported a clean
    network. Call, don't index.
    """
    accessor = getattr(node, method_name, None)
    if not callable(accessor):
        return []
    try:
        return group_diagnostics(accessor(recurse=recurse))
    except Exception:  # noqa: BLE001 - a diagnostic read must never mask the
        return []      # diagnostic it was called to fetch


def _info_dat_for(node):
    """The Info DAT docked to `node`, or None.

    Discovery is by ``dat.type == 'info'``, never by name: TouchDesigner keeps
    the OLD dock name after the host is renamed, so name matching silently
    stops working exactly when a project gets tidied up (Embody v6.0.264).
    """
    for docked in (getattr(node, "docked", None) or []):
        try:
            if docked.type == "info":
                return docked
        except Exception:  # noqa: BLE001
            continue
    return None


def _shader_errors_for(node):
    """GLSL compile errors for `node`, read from its docked Info DAT.

    Reading an Info DAT **cooks** it, so this is never run project-wide off a
    write: Embody measured a whole-project shader pass at 3.36s against a
    0.25s budget, which tripped a one-way disable latch and killed the feature
    for the session. Callers scope it to the operators a write actually
    touched; an explicit ``get_errors`` is a deliberate request and may walk.
    """
    # `compileResult` is the compiler's own output, on the operator itself
    # (verified on glslTOP, 2025.33230: "ERROR: /…/gl_pixel:3: 'x' : undeclared
    # identifier"). It needs no cook and survives a deleted Info DAT, so it is
    # read first; the Info DAT stays as the fallback for types without it.
    result = getattr(node, "compileResult", None)
    if isinstance(result, str) and result.strip():
        try:
            lines = shader_error_lines(result)
        except Exception:  # noqa: BLE001
            lines = []
        if lines:
            return lines
    info = _info_dat_for(node)
    if info is None:
        return []
    try:
        return shader_error_lines(info.text)
    except Exception:  # noqa: BLE001
        return []


def _docked_script_errors(node, already=()):
    """Script errors that live on ``node``'s docked DATs.

    Verified on 2025.33230: a Script CHOP whose ``onCook`` raises reports
    nothing through its own ``errors()``, ``warnings()`` or ``scriptErrors()``
    -- recursive or not. The traceback is on the docked callbacks DAT
    (``scr_callbacks.scriptErrors()``). Asking the Script operator alone came
    back clean while its viewer was red.
    """
    out = []
    for docked in (getattr(node, "docked", None) or []):
        for message in _diag_call(docked, "scriptErrors", False):
            if message not in already and message not in out:
                out.append(message)
    return out


def _diag_host(node):
    """The operator a diagnostic belongs to.

    A GLSL TOP's shader lives in a docked child (``<name>_pixel``); editing it
    must still report the *host's* compile error, so walk `dock` up to the
    operator that owns the failure.
    """
    seen = 0
    while getattr(node, "dock", None) is not None and seen < 8:
        node = node.dock
        seen += 1
    return node


def _op_diagnostics(node, include_warnings=True, include_shader=True,
                    recurse=False):
    """All four of TouchDesigner's diagnostic surfaces for one operator.

    ``errors()`` / ``warnings()`` / ``scriptErrors()`` are the three the API
    exposes; GLSL compile failures appear on none of them and are read from
    the docked Info DAT. ``errorCount``/``hasErrors`` therefore mean "what the
    network shows red" rather than "what two of four surfaces admit to".
    """
    errors = _diag_call(node, "errors", recurse)
    warnings = _diag_call(node, "warnings", recurse) if include_warnings else []
    script = _diag_call(node, "scriptErrors", recurse)
    script = script + _docked_script_errors(node, script)
    shader = _shader_errors_for(node) if include_shader else []
    if include_shader and recurse and getattr(node, "isCOMP", False):
        # A compile failure is on none of the three recursive surfaces, so a
        # recursive read of a COMP missed every shader inside it (verified:
        # only the GLSL TOP's vague *warning* came back). compileResult is a
        # property and costs no cook; capped like every other walk.
        try:
            inner = node.findChildren(maxDepth=MAX_DEPTH)
        except Exception:  # noqa: BLE001
            inner = []
        for child in inner[:2000]:
            if isinstance(getattr(child, "compileResult", None), str):
                for line in _shader_errors_for(child):
                    if line not in shader:
                        shader.append(line)
    split = split_diagnostics(errors, warnings, script, shader)
    return {
        "errors": errors + script + shader,
        "cook_errors": errors,
        "script_errors": script,
        "shader_errors": shader,
        "warnings": warnings,
        "diagnostics": split["diagnostics"],
        "total": split["total"],
        "error_count": split["error_count"],
        "warning_count": split["warning_count"],
        "errorCount": split["error_count"],
        "hasErrors": split["error_count"] > 0,
    }


def _node_errors(node):
    """Flat error list for a node -- cook + script + shader, never a raise.

    The read-only scanners (`scan_network`, `get_node`, `validate_network`)
    call this. They used to inline ``[str(e) for e in node.errors]`` inside a
    bare ``except: pass``, which turned the TypeError above into silence:
    every one of them reported zero errors for every network, forever.
    """
    if node is None:
        return []
    try:
        diag = _op_diagnostics(node, include_warnings=False,
                               include_shader=False)
        return diag["errors"]
    except Exception:  # noqa: BLE001
        return []


def _do_get_errors(path, include_warnings=True, include_shader=True,
                   recurse=False):
    """Diagnostics for a node, split by severity and kind (tdmcp #146).

    ``errors`` stays a flat list of error strings for backwards compatibility
    -- now correctly populated, and including script tracebacks and GLSL
    compile failures, because those are what the network paints red. Warnings
    are reported separately with counts so a caller cannot mistake a warning
    for an error (or miss it entirely, as before).
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    out = {"ok": True, "path": node.path}
    out.update(_op_diagnostics(node, include_warnings=include_warnings,
                               include_shader=include_shader,
                               recurse=bool(recurse)))
    return out


def _do_clear_script_errors(path, recurse=False):
    """Clear script errors on a node (``OP.clearScriptErrors``).

    Script errors persist until explicitly cleared, so a single cook inside an
    extension re-init window -- where the extension object is briefly the
    previous one -- badges a node long after the code is correct again
    (Embody v6.0.265). Without this, an agent that has already fixed the code
    sees a stale traceback and "fixes" working code.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    before = _diag_call(node, "scriptErrors", bool(recurse))
    fn = getattr(node, "clearScriptErrors", None)
    if not callable(fn):
        return {"ok": False, "error": "operator has no clearScriptErrors"}
    fn(recurse=bool(recurse))
    after = _diag_call(node, "scriptErrors", bool(recurse))
    return {"ok": True, "path": node.path, "cleared": len(before) - len(after),
            "remaining": after}


def _do_execute_python(code):
    """Execute arbitrary Python in the TouchDesigner main thread (gated by the exec flag)."""
    if not ALLOW_EXEC:
        return {"ok": False, "error": "execute_python is disabled (TD_MCP_ALLOW_EXEC=0 / TD_MCP_EXEC_MODE=off)"}
    try:
        offenders = forbidden_builtins(code)
    except SyntaxError as e:
        return {"ok": False, "error": f"could not parse the submitted Python: {e}"}
    if offenders:
        return {"ok": False,
                "error": "execute_python forbids the builtin(s) %s. Note this "
                         "matches the BUILTIN only -- TouchDesigner methods "
                         "that share the name, like par.eval(), are fine."
                         % ", ".join(repr(n) for n in offenders),
                "forbidden": offenders}
    # Lint BEFORE running: a worker-thread run() does not raise, so the only
    # moment we can warn is the write itself (Embody v6.0.251).
    warning = threading_warning(code, "execute_python")
    ns = {}
    for gname in ("op", "ops", "root", "project", "me", "parent", "app", "ui", "tdu", "absTime", "mod"):
        if gname in globals():
            ns[gname] = globals()[gname]
    import sys as _sys
    buf = []
    buf_len = [0]
    truncated = [False]
    orig_stdout = _sys.stdout

    class _StdoutCapture:
        def write(self, data):
            s = data if isinstance(data, str) else str(data)
            if s and not truncated[0]:
                rem = MAX_DAT_BYTES - buf_len[0]
                if rem <= 0:
                    truncated[0] = True
                elif len(s) > rem:
                    buf.append(s[:rem])
                    buf_len[0] += rem
                    truncated[0] = True
                else:
                    buf.append(s)
                    buf_len[0] += len(s)
            try:
                return orig_stdout.write(data)
            except Exception:  # noqa: BLE001
                return len(s)

        def flush(self):
            try:
                orig_stdout.flush()
            except Exception:  # noqa: BLE001
                pass

        def __getattr__(self, attr):
            return getattr(orig_stdout, attr)

    _sys.stdout = _StdoutCapture()
    try:
        exec(code, ns)  # noqa: S102 - intentional in-TD RCE, gated by host/exec flag
    finally:
        _sys.stdout = orig_stdout
    value = ns.get("__result__", ns.get("result", None))
    out = {"ok": True, "exec_mode": EXEC_MODE}
    out.update(_serialize_exec_result(value))
    captured = "".join(buf)
    if captured:
        out["stdout"] = captured
        if truncated[0]:
            out["stdout_truncated"] = True
    if warning:
        out["warning"] = warning
    return out


def _do_list_nodes(path, detail="normal"):
    """List the children of a node (defaults to the root COMP when path is empty)."""
    node = _start_node(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    kids = [{"name": c.name, "type": c.type, "op_type": _op_type(c), "path": c.path}
            for c in node.children]
    hidden = len([a for a in _annotations_in(node) if getattr(a, "utility", False)])
    if detail == "brief":
        out = {"ok": True, "count": len(kids)}
    else:
        out = {"ok": True, "nodes": kids}
    if hidden:
        # Comments and network boxes are utility operators: `children`, `ops()`
        # and op(path) all skip them (verified 2025.33230).
        out["annotations"] = hidden
        out["annotations_hint"] = "annotate(action='list', path=...) reads them"
    return out


def _do_scan_network(path, depth=3):
    """Traverse a subnetwork: every node, connection, and non-default parameter."""
    start_node = _start_node(path)
    if start_node is None:
        return {"ok": False, "error": "not found"}
    scanned = []

    def traverse(node, current_depth):
        if node is None or current_depth > depth:
            return
        inputs = []
        try:
            inputs = [i.path for i in node.inputs if i is not None]
        except Exception:
            pass
        non_defaults = {}
        try:
            for p in node.par:
                if not p.isDefault:
                    non_defaults[p.name] = p.val
        except Exception:
            pass
        errors = _node_errors(node)
        scanned.append({
            "path": node.path,
            "name": node.name,
            "type": node.type,
            "op_type": _op_type(node),
            "inputs": inputs,
            "params": non_defaults,
            "errors": errors
        })
        try:
            for child in node.children:
                traverse(child, current_depth + 1)
        except Exception:
            pass

    traverse(start_node, 1)
    return {"ok": True, "nodes": scanned}


def _do_build_and_verify(path, op_type, name=None, params=None):
    """Create a node, optionally set parameters, then verify errors and viewport verdict."""
    r = _do_create(path, op_type, name)
    if not r.get("ok"):
        return r
    node_path = r["path"]
    if params:
        _do_set_parameters(node_path, params)
    # The shader pass is scoped to the one operator this call created, so the
    # Info DAT cook it costs is bounded -- never the project-wide sweep that
    # blew Embody's write-effect budget.
    errs = _do_get_errors(node_path)
    vp = _do_capture_viewport(node_path, "brief")
    return {
        "ok": True,
        "path": node_path,
        "errors": errs.get("errors", []),
        "script_errors": errs.get("script_errors", []),
        "shader_errors": errs.get("shader_errors", []),
        "warnings": errs.get("warnings", []),
        "errorCount": errs.get("errorCount", 0),
        "hasErrors": errs.get("hasErrors", False),
        "diagnostics": errs.get("diagnostics", []),
        "viewport": vp.get("verdict"),
    }

def _do_connect_nodes(from_path, to_path, from_output=0, to_input=0):
    """Wire from_path's output[from_output] into to_path's input[to_input]."""
    src = _op(from_path)
    dst = _op(to_path)
    if src is None:
        return {"ok": False, "error": f"source not found: {from_path}"}
    if dst is None:
        return {"ok": False, "error": f"destination not found: {to_path}"}
    # A wire only exists between siblings. Verified on 2025.33230: connecting
    # across networks raises nothing, makes no connection, AND removes the wire
    # that was on that input -- a "successful" call that breaks the network.
    src_parent, dst_parent = _parent_path(src), _parent_path(dst)
    if src_parent is not None and dst_parent is not None and src_parent != dst_parent:
        family = _family_of(src) or "TOP"
        select_par = _SELECT_PAR.get(family)
        how = ("a select%s in %s with %s=%r" % (family, dst_parent, select_par, src.path)
               if select_par else "a Select operator in %s" % dst_parent)
        return {"ok": False, "error_code": "cross_network",
                "error": "%s and %s are in different networks (%s vs %s); a wire only "
                         "joins siblings. Nothing was changed. Reference it instead with "
                         "%s, or bring it in through an In operator inside the COMP."
                         % (src.path, dst.path, src_parent, dst_parent, how),
                "next_tools": ["create_node", "set_parameters"]}
    try:
        from_output, to_input = int(from_output or 0), int(to_input or 0)
        ins, outs = dst.inputConnectors, src.outputConnectors
        if not 0 <= to_input < len(ins):
            return {"ok": False,
                    "error": "%s has %d input connector(s); to_input=%d does not exist%s"
                             % (dst.path, len(ins), to_input,
                                " (a COMP gets one per In operator inside it)"
                                if getattr(dst, "isCOMP", False) else "")}
        if not 0 <= from_output < len(outs):
            return {"ok": False,
                    "error": "%s has %d output connector(s); from_output=%d does not exist%s"
                             % (src.path, len(outs), from_output,
                                " (a COMP gets one per Out operator inside it)"
                                if getattr(src, "isCOMP", False) else "")}
        ins[to_input].connect(outs[from_output])
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    fed_by = [o.path for i, o, _ in _input_sources(dst) if i == to_input]
    if fed_by and src.path not in fed_by:
        return {"ok": False, "error": "TouchDesigner accepted the call but %s[%d] is fed by %s, "
                                      "not %s" % (dst.path, to_input, ", ".join(fed_by), src.path),
                "fed_by": fed_by}
    return {"ok": True, "connected": f"{src.path}[{from_output}] -> {dst.path}[{to_input}]"}


#: The parameter of select<FAMILY> that names its source (from the catalog).
_SELECT_PAR = {"TOP": "top", "CHOP": "chops", "SOP": "sops", "DAT": "dat", "POP": "pop"}


def _parent_path(node):
    """Path of ``node``'s network, or None when it cannot be told."""
    try:
        parent = node.parent()
        return parent.path if parent is not None else None
    except Exception:  # noqa: BLE001
        return None


def _do_rename_node(path, new_name):
    """Rename a TouchDesigner node."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if _is_protected(path):
        return {"ok": False, "error": "path is protected"}
    old_name = node.name
    try:
        node.name = new_name
        return {"ok": True, "old_name": old_name, "new_name": node.name, "path": node.path}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_copy_node(path, new_parent, new_name=None):
    """Copy a node to a new parent COMP."""
    node = _op(path)
    parent_node = _op(new_parent)
    if node is None:
        return {"ok": False, "error": f"source not found: {path}"}
    if parent_node is None:
        return {"ok": False, "error": f"parent not found: {new_parent}"}
    try:
        pasted = parent_node.copy(node, name=new_name)
        return {"ok": True, "path": pasted.path}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_auto_layout(path, direction="left-right", spacing_x=200, spacing_y=200):
    """Auto-arrange all children of a COMP in a left-to-right or top-down grid."""
    node = _start_node(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        children = list(node.children)
        for idx, child in enumerate(children):
            if direction == "left-right":
                child.nodeX = idx * spacing_x
                child.nodeY = 0
            else:
                child.nodeX = 0
                child.nodeY = -(idx * spacing_y)
        return {"ok": True, "arranged": len(children)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_get_node(path):
    """Get detailed info about a single node: type, path, errors, non-default params, and connections."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    non_defaults, modes = {}, {}
    try:
        for p in node.par:
            if not p.isDefault:
                # eval(), not val: val is the stale constant slot (see _par_reading)
                non_defaults[p.name], info = _par_reading(p)
                if info:
                    modes[p.name] = info
    except Exception:  # noqa: BLE001
        pass
    inputs = [src.path for _i, src, _o in _input_sources(node)]
    outputs = [dst.path for _o, dst, _i in _output_targets(node)]
    errors = _node_errors(node)
    flags = {}
    for flag in ("display", "render", "bypass", "lock", "viewer", "allowCooking"):
        try:
            value = getattr(node, flag)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(value, bool):
            flags[flag] = value
    out = {
        "ok": True,
        "name": node.name,
        "type": node.type,
        "op_type": _op_type(node),
        "path": node.path,
        "inputs": inputs,
        "outputs": outputs,
        "params": non_defaults,
        "errors": errors,
        "position": [getattr(node, 'nodeX', 0), getattr(node, 'nodeY', 0)],
        # Layout needs the real tile size: spacing by a fixed step overlaps
        # wide tiles (COMPs), so placement is nodeX + nodeWidth + gap.
        "size": [getattr(node, 'nodeWidth', None), getattr(node, 'nodeHeight', None)],
        "flags": flags,
    }
    if modes:
        out["modes"] = modes
    return out


def _do_set_node_color(path, r, g, b):
    """Set the display color of a node (0..1 per channel)."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        node.color = (r, g, b)
        return {"ok": True, "color": [r, g, b]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_set_node_comment(path, comment=None, tags=None):
    """Annotate a node with a comment and/or tags for documentation/visual grouping."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        if comment is not None:
            node.comment = comment
        if tags is not None:
            node.tags = tags if isinstance(tags, list) else [t.strip() for t in str(tags).split(",") if t.strip()]
        return {"ok": True, "comment": getattr(node, "comment", ""), "tags": list(getattr(node, "tags", []) or [])}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _free_file(path):
    """``path`` if nothing is there, else ``stem-2.ext``, ``stem-3.ext`` ..."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists("%s-%d%s" % (stem, n, ext)):
        n += 1
    return "%s-%d%s" % (stem, n, ext)


def _open_project_file():
    try:
        return os.path.normcase(os.path.abspath(os.path.join(project.folder, project.name)))  # noqa: F821
    except Exception:  # noqa: BLE001
        return None


def _do_save_tox(path, file_path=None, overwrite=False):
    """Save a COMP as a .tox file. Refuses anything but a .tox, and an
    existing file unless ``overwrite=true`` (before 1.17 any path was written,
    the open project's .toe included)."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if not getattr(node, "isCOMP", False):
        return {"ok": False, "error": "%s is not a COMP; only a COMP saves as a .tox" % node.path}
    import tempfile
    if file_path:
        out = os.path.abspath(os.path.expanduser(str(file_path)))
    else:
        folder = os.path.join(tempfile.gettempdir(), "td_mcp_tox")
        os.makedirs(folder, exist_ok=True)
        out = _free_file(os.path.join(folder, "%s.tox" % node.name))
    if not out.lower().endswith(".tox"):
        return {"ok": False, "error_code": "bad_path",
                "error": "file_path must end in .tox (got %s)" % os.path.basename(out)}
    if os.path.normcase(out) == _open_project_file():
        return {"ok": False, "error_code": "bad_path", "error": "that is the open project file"}
    replaced = os.path.exists(out)
    if replaced and not overwrite:
        return {"ok": False, "error_code": "exists",
                "error": "%s already exists; pass overwrite=true to replace it, or another name "
                         "(free: %s)" % (os.path.basename(out), os.path.basename(_free_file(out)))}
    try:
        node.save(out)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    result = {"ok": True, "file": out}
    if replaced:
        result["replaced"] = True
    return result


def _force_cook(node):
    """Recursively force-cook a node so captures/captures are not stale
    (nested github-mcp `_force_cook_chain`)."""
    try:
        node.cook(force=True, recurse=True)
    except Exception:  # noqa: BLE001
        try:
            node.cook(force=True)
        except Exception:  # noqa: BLE001
            pass


def _do_set_parameters(path, params, detail="normal"):
    """Set one or more parameters on a node; reports unknown params and suggestions."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if len(params) > MAX_PARAMS:
        return {"ok": False,
                "error": f"too many parameters: {len(params)} > {MAX_PARAMS} "
                          "(TD_MCP_MAX_PARAMS)"}
    if not ALLOW_EXEC:
        sources = code_bearing_sources(op_type=getattr(node, "OPType", None),
                                       params=params)
        if sources:
            return code_route_denied("set_parameters", sources)
    applied = {}
    notes = {}
    # An unknown parameter used to be a silent `continue`, so a misspelling
    # came back as {"ok": true, "applied": {}} and the caller carried on
    # believing the network was configured. Report it, and say what was meant.
    unknown = {}
    blocks_before = _sequence_sizes(node)
    runaway = {}
    for k in params:
        grows = _grows_sequence(node, k)
        if grows is not None:
            index = int(re.match(r"%s(\d+)" % re.escape(grows[0]), k).group(1))
            if index - grows[1] >= MAX_SEQUENCE_GROWTH:
                runaway[k] = "sequence %r has %d block(s)" % grows
    if runaway:
        return {"ok": False,
                "error": "refused: %s would add %d or more blocks to a sequence in one "
                         "call (TD_MCP_MAX_SEQUENCE_GROWTH). Check the block index."
                         % (", ".join(sorted(runaway)), MAX_SEQUENCE_GROWTH),
                "sequences": _sequence_sizes(node)}
    _materialize_sequences(node)
    all_pars = list(node.par)
    available = [p.name for p in all_pars]
    tuplets = {}
    for p in all_pars:
        tn = getattr(p, "tupletName", None)
        if tn and tn != p.name:
            tuplets.setdefault(tn, []).append(p)
    # A tuplet name with a list value: resolution=[1280, 720] -> resolutionw/h.
    # A sequence name with a list of dicts: const=[{"name": "a", "value": 1}]
    # resizes seq.numBlocks and expands into const0name/const0value (verified 2025.33550).
    expanded = {}
    op_seq = getattr(node, "seq", None)
    for k, v in params.items():
        if node.par[k] is None and k in tuplets and isinstance(v, (list, tuple)):
            for comp, cv in zip(tuplets[k], v):
                expanded[comp.name] = cv
            notes[k] = "tuplet expanded to %s" % ", ".join(
                c.name for c in tuplets[k][:len(v)])
        elif (isinstance(v, list) and all(isinstance(item, dict) for item in v)
              and op_seq is not None):
            seq = getattr(op_seq, k, None)
            if seq is None:
                try:
                    seq = op_seq[k]
                except Exception:  # noqa: BLE001
                    seq = None
            if seq is None or not hasattr(seq, "numBlocks"):
                expanded[k] = v
                continue
            cur_blocks = int(getattr(seq, "numBlocks", 0) or 0)
            want_blocks = len(v)
            if want_blocks - cur_blocks >= MAX_SEQUENCE_GROWTH:
                return {"ok": False,
                        "error": "refused: sequence %r would add %d or more blocks in one "
                                 "call (TD_MCP_MAX_SEQUENCE_GROWTH)." % (k, MAX_SEQUENCE_GROWTH),
                        "error_code": "limit_exceeded",
                        "sequences": _sequence_sizes(node)}
            if want_blocks == 0:
                try:
                    seq.numBlocks = 0
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": "cannot shrink sequence %r to 0 blocks: %s" % (k, exc)}
                applied[k] = []
                notes[k] = "sequence resized to 0 blocks"
                continue
            try:
                seq.numBlocks = want_blocks
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": "cannot resize sequence %r to %d blocks: %s" % (k, want_blocks, exc)}
            all_pars = list(node.par)
            available = [p.name for p in all_pars]
            tuplets = {}
            for p in all_pars:
                tn = getattr(p, "tupletName", None)
                if tn and tn != p.name:
                    tuplets.setdefault(tn, []).append(p)
            for idx, bdict in enumerate(v):
                prefix = "%s%d" % (k, idx)
                for subk, subv in bdict.items():
                    full_name = subk if subk.startswith(prefix) else (prefix + subk)
                    if node.par[full_name] is None and full_name in tuplets and isinstance(subv, (list, tuple)):
                        for comp, cv in zip(tuplets[full_name], subv):
                            expanded[comp.name] = cv
                    else:
                        expanded[full_name] = subv
            notes[k] = "sequence set to %d block(s)" % want_blocks
        else:
            expanded[k] = v
    params = expanded
    for k in params:
        if node.par[k] is None:
            unknown[k] = suggest_parameter(k, available)
    invalid = {}
    failed = {}
    for k, v in params.items():
        if node.par[k] is None:
            continue
        par = node.par[k]
        try:
            was_mode = _par_mode_name(par)
            if isinstance(v, dict):
                if v.get("reset"):
                    if callable(getattr(par, "reset", None)):
                        par.reset()
                    else:
                        par.mode = getattr(type(par.mode), "CONSTANT", par.mode)
                        par.val = par.default
                    applied[k] = {"reset": True, "val": _json_safe(par.eval())}
                    continue
                if v.get("unbind"):
                    try:
                        keep_val = par.eval()
                    except Exception:  # noqa: BLE001
                        keep_val = getattr(par, "val", None)
                    par.mode = getattr(type(par.mode), "CONSTANT", par.mode)
                    if "val" not in v and keep_val is not None:
                        try:
                            par.val = keep_val
                        except Exception:  # noqa: BLE001
                            pass
                if "mode" in v:
                    wanted = str(v["mode"]).strip().upper()
                    if wanted not in ("CONSTANT", "EXPRESSION", "BIND"):
                        raise ValueError("mode must be constant, expression or bind")
                    par.mode = getattr(type(par.mode), wanted)
                if "expr" in v:
                    par.expr = v["expr"]
                if "bind" in v:
                    # Assigning bindExpr switches the mode to BIND (verified).
                    par.bindExpr = v["bind"]
                if v.get("pulse"):
                    _pulse_par(par, v.get("frames"))
                if "val" in v:
                    par.val = v["val"]
                applied[k] = v
            elif getattr(par, "isPulse", False) or getattr(par, "isMomentary", False):
                # Writing True to a pulse/momentary par is accepted and does nothing.
                if v:
                    hold = _pulse_par(par, None)
                    applied[k] = f"pulsed ({hold}f)" if hold is not None else "pulsed"
                else:
                    applied[k] = "not pulsed (false)"
            else:
                token = _menu_token(par, v)
                if token is not None and token != v:
                    notes[k] = {"menu_label": "%r -> token %r" % (v, token)}
                    v = token
                if token is None and isinstance(v, str) and _is_strict_menu(par):
                    # Verified on 2025.33230 (six menus, six operator types):
                    # an unknown token does not raise and does not keep the
                    # old value -- the menu jumps to its FIRST item. So it is
                    # never written.
                    names = [str(n) for n in (par.menuNames or [])]
                    invalid[k] = {"kept": _json_safe(par.eval()), "menu": names,
                                  "not_written": "TouchDesigner would have reset it to its first "
                                                 "item (%s)" % (names[0] if names else "?")}
                    continue
                par.val = v
                applied[k] = v
                note = _write_readback(par, v, was_mode)
                if note is not None:
                    if note.pop("invalid", False):
                        invalid[k] = note
                    else:
                        notes[k] = note
        except Exception as e:  # noqa: BLE001
            # Used to be recorded as applied[k] = "error: ..." under ok:true --
            # a failed write reported as a success with a footnote.
            message = "%s: %s" % (type(e).__name__, e)
            if (_par_mode_name(par) == "BIND" and getattr(par, "bindMaster", None) is None
                    and not isinstance(v, dict)):
                # Verified on 2025.33230: a parameter bound to something that
                # does not exist raises "'NoneType' object has no attribute
                # 'par'" on write and keeps its old value.
                message = ("bound to %r, which does not resolve, so the write raised (%s). "
                           "Fix the bind, or unbind while setting: {%r: {'mode': 'constant', "
                           "'val': %r}}" % (str(getattr(par, "bindExpr", "")), e, k, v))
            failed[k] = message
    grown = {name: "%d -> %d blocks" % (blocks_before.get(name, 0), size)
             for name, size in _sequence_sizes(node).items()
             if size != blocks_before.get(name, size)}
    if grown:
        # Naming const2value on a one-channel Constant CHOP adds the blocks in
        # between: that is how a sequence is extended, and worth saying.
        notes["sequences_grown"] = grown
    if invalid:
        # TD does not raise on a bad menu token: it resets the menu to its first
        # item. The token was not written; the failure lists the valid ones.
        return {"ok": False,
                "error": "invalid menu value(s) on %s: %s" % (
                    getattr(node, "OPType", node.type),
                    "; ".join("%s=%r (valid: %s)" % (k, params[k], ", ".join(n["menu"][:12]))
                              for k, n in invalid.items())),
                "invalid": invalid, "applied": applied}
    if failed:
        return {"ok": False,
                "error": "could not set %s on %s" % (
                    "; ".join("%s (%s)" % (k, m) for k, m in sorted(failed.items())),
                    getattr(node, "OPType", node.type)),
                "failed": failed, "applied": applied}
    if unknown:
        # Partial application is a failure, not a success with a footnote: the
        # caller has to know the network is not in the state it asked for.
        detail_lines = []
        for name, guess in sorted(unknown.items()):
            detail_lines.append("%s (did you mean %s?)" % (name, guess)
                                if guess else name)
        out = {"ok": False,
               "error": "unknown parameter(s) on %s: %s"
                        % (getattr(node, "OPType", node.type),
                           ", ".join(detail_lines)),
               "unknown": unknown,
               "applied": applied,
               "available_count": len(available)}
        if detail == "full":
            out["available"] = sorted(available)
        return out
    if detail == "brief":
        out = {"ok": True, "applied_count": len(applied)}
    else:
        out = {"ok": True, "applied": applied}
    if notes:
        out["notes"] = notes
    return out


def _is_strict_menu(par):
    """A Menu parameter, whose value must be one of its tokens. A StrMenu
    (Select CHOP ``channames``, Rename CHOP ``renamefrom``) also reports
    ``isMenu`` True, but its menu is only a list of suggestions: verified on
    2025.33230, ``channames = 'tx ty'`` is kept as written (and ``= 0`` is
    stored as the text '0', not as an index)."""
    return bool(getattr(par, "isMenu", False)) and str(getattr(par, "style", "")) != "StrMenu"


def _menu_token(par, value):
    """A menu *label* ('Clamp [0-1]') or case variant mapped to its token
    ('clamp'); None when ``par`` is not a menu or nothing matches."""
    if not getattr(par, "isMenu", False) or not isinstance(value, str):
        return None
    names = [str(n) for n in (getattr(par, "menuNames", None) or [])]
    if value in names:
        return value
    labels = [str(n) for n in (getattr(par, "menuLabels", None) or [])]
    low = value.strip().lower()
    for i, name in enumerate(names):
        if name.lower() == low or (i < len(labels) and labels[i].strip().lower() == low):
            return name
    return None


def _write_readback(par, requested, was_mode):
    """What TD actually did with a plain-value write, when it is not what was
    asked. Verified on 2025.33230: a bad menu token resets the menu to its first
    item (so set_parameters never writes one -- this is the backstop); a
    value past a hard clamp is silently clamped (resolutionw=-5 -> 1); a write
    to an EXPRESSION parameter switches it to CONSTANT (the expression text
    stays, inactive -- it is saved that way too); a write to a BOUND parameter
    stays bound and lands on its bind master, so another operator changed.
    Returns None when the write landed as asked."""
    try:
        got = par.eval()
    except Exception:  # noqa: BLE001
        return None
    if _is_strict_menu(par):
        names = [str(n) for n in (getattr(par, "menuNames", None) or [])]
        if isinstance(requested, str) and names and requested not in names:
            return {"invalid": True, "kept": _json_safe(got), "menu": names}
        return None
    note = {}
    now_mode = _par_mode_name(par)
    if was_mode not in ("", "CONSTANT"):
        if now_mode == "BIND" and was_mode == "BIND":
            master = getattr(par, "bindMaster", None)
            owner = getattr(master, "owner", None)
            note["written_through_bind"] = (
                "still bound: the value was written to its bind master%s"
                % (" %s:%s" % (owner.path, master.name)
                   if owner is not None and hasattr(master, "name") else ""))
        elif now_mode != was_mode:
            note["mode_changed"] = ("%s -> %s (the expression text is kept but no longer "
                                    "drives the value)" % (was_mode, now_mode or "CONSTANT"))
    if (isinstance(requested, (int, float)) and not isinstance(requested, bool)
            and isinstance(got, (int, float)) and not isinstance(got, bool)
            and abs(float(got) - float(requested)) > 1e-9):
        note["clamped_to"] = _json_safe(got)
    return note or None


_OPTYPE_CACHE = {}
_DESCRIBE_NUMERIC = {"Float", "Int", "XY", "XYZ", "XYZW", "WH", "UV", "UVW", "RGB", "RGBA"}
_DESCRIBE_REFS = {"OP", "COMP", "OBJ", "PanelCOMP", "TOP", "CHOP", "SOP", "DAT",
                  "MAT", "POP", "Object", "Python"}


def _describe_par(p):
    style = str(getattr(p, "style", ""))
    try:
        created = p.val if style in _DESCRIBE_REFS else p.eval()
    except Exception:  # noqa: BLE001
        created = p.val
    row = {"name": p.name, "label": getattr(p, "label", p.name), "style": style,
           "page": p.page.name if getattr(p, "page", None) is not None else None,
           "default": _json_safe(created)}
    try:
        declared = _json_safe(p.default)
        if declared != row["default"]:
            row["declared_default"] = declared
    except Exception:  # noqa: BLE001
        pass
    tn = getattr(p, "tupletName", None)
    if tn and tn != p.name:
        row["tuplet"] = tn
    if getattr(p, "isMenu", False):
        row["menu"] = [str(n) for n in (p.menuNames or [])]
        labels = [str(n) for n in (p.menuLabels or [])]
        if labels and labels != row["menu"]:
            row["menu_labels"] = labels
    if style in _DESCRIBE_NUMERIC:
        lo = _json_safe(p.min) if getattr(p, "clampMin", False) else None
        hi = _json_safe(p.max) if getattr(p, "clampMax", False) else None
        if lo is not None or hi is not None:
            row["clamp"] = [lo, hi]
    if getattr(p, "readOnly", False):
        row["read_only"] = True
    seq = getattr(p, "sequence", None)
    if seq is not None:
        row["sequence"] = str(getattr(seq, "name", seq))
    return row


def _do_describe_op_type(op_type, pattern=None, page=None, include_menus=True):
    """Parameter names, labels, styles, creation defaults and menus of an
    operator TYPE, read off a throwaway instance in /sys/quiet (cooking off,
    outside the project) and cached per type for the session.

    The look-before-you-guess read (Embody v6.2.65, Derivative TDMCP
    ``get_help``). ``default`` is the value a fresh operator holds, because
    ``Par.default`` lies for some menus (Text DAT ``language`` declares
    ``input``, a new DAT holds ``text`` -- verified 2025.33230).
    """
    name, cls = _resolve_op_type(op_type or "")
    try:
        import td as _td
    except Exception:  # noqa: BLE001 - outside TD (the double)
        _td = None
    if cls is None and _td is not None:
        known = [n for n in dir(_td) if _is_op_class(n, getattr(_td, n, None))]
        return {"ok": False, "error": "unknown operator type %r" % op_type,
                "did_you_mean": difflib.get_close_matches(name, known, n=5, cutoff=0.6),
                "hint": "Use the TD class name: noiseTOP, lfoCHOP, gridPOP, textDAT."}
    cached = name in _OPTYPE_CACHE
    if not cached:
        quiet = op("/sys/quiet")  # noqa: F821 - TD global
        if quiet is None:
            return {"ok": False, "error": "/sys/quiet is not available; create the "
                    "operator and use get_parameter_info instead"}
        probe = None
        try:
            probe = quiet.create(cls if cls is not None else name, "td_mcp_describe")
            _materialize_sequences(probe)
            _OPTYPE_CACHE[name] = {
                "family": getattr(probe, "family", ""),
                "label": getattr(probe, "label", ""),
                "inputs": [_int_of(probe, "minInputs"), _int_of(probe, "maxInputs")],
                "pages": [pg.name for pg in getattr(probe, "pages", [])],
                "parameters": [_describe_par(p) for p in probe.par
                               if not (p.name == "pageindex" and getattr(p, "page", None) is None)],
                "sequences": _sequence_sizes(probe),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "could not instantiate %s: %s" % (name, exc)}
        finally:
            if probe is not None:
                try:
                    probe.destroy()
                except Exception:  # noqa: BLE001
                    pass
    entry = _OPTYPE_CACHE[name]
    rows = entry["parameters"]
    if page:
        rows = [r for r in rows if (r.get("page") or "").lower() == page.lower()]
    if pattern:
        pat = pattern.lower()
        if not any(ch in pat for ch in "*?["):
            pat = "*%s*" % pat
        rows = [r for r in rows if fnmatch.fnmatchcase(r["name"].lower(), pat)
                or fnmatch.fnmatchcase((r.get("label") or "").lower(), pat)]
    if not include_menus:
        rows = [{k: v for k, v in r.items() if k not in ("menu", "menu_labels")} for r in rows]
    out = {"ok": True, "op_type": name, "family": entry["family"],
           "display_name": ("%s %s" % (entry["label"], entry["family"])).strip(),
           "inputs": entry["inputs"], "pages": entry["pages"], "count": len(rows),
           "total": len(entry["parameters"]), "parameters": rows, "cached": cached}
    if entry.get("sequences"):
        # const0name is block 0 of sequence `const`; const1name is block 1 and
        # comes into being when it is first set.
        out["sequences"] = entry["sequences"]
    if (pattern or page) and not rows:
        out["hint"] = ("No parameter matched -- the name guess is wrong, not the "
                       "operator. Retry without filters and match by label.")
    return out


def _pulse_par(par, frames=None):
    """Pulse a Pulse or Momentary parameter; returns held frame count or None."""
    hold_frames = None
    if frames is not None:
        hold_frames = max(1, min(int(frames), 60))
    elif getattr(par, "isMomentary", False):
        hold_frames = 1
    if hold_frames is not None:
        try:
            par.pulse(frames=hold_frames)
            return hold_frames
        except TypeError:
            par.pulse()
            return None
    par.pulse()
    return None


def _do_pulse_parameter(path, param, frames=None):
    """Pulse a pulse or momentary parameter (Momentary defaults to frames=1)."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    par = _read_par(node, param) if param else None
    if par is None:
        pulses = [p.name for p in node.par
                  if getattr(p, "isPulse", False) or getattr(p, "isMomentary", False)]
        return {"ok": False, "error": "unknown parameter %r on %s" % (param, node.path),
                "pulse_parameters": pulses}
    if not getattr(par, "isPulse", False) and not getattr(par, "isMomentary", False):
        return {"ok": False, "error": "%s.%s is a %s parameter, not a pulse"
                % (node.path, param, getattr(par, "style", "?"))}
    held = _pulse_par(par, frames=frames)
    out = {"ok": True, "path": node.path, "pulsed": param}
    if held is not None:
        out["frames"] = held
    return out


def _do_disconnect_nodes(from_path, to_path, to_input=0):
    """Break the wire from from_path into to_path's input[to_input]."""
    src = _op(from_path)
    dst = _op(to_path)
    if dst is None:
        return {"ok": False, "error": f"destination not found: {to_path}"}
    try:
        target = src.path if src else None
        ic = dst.inputConnectors[to_input]
        # Disconnecting the INPUT connector drops exactly this wire. The old
        # code disconnected the far-end connector, which is the upstream
        # OUTPUT and would drop every wire that output feeds -- and it never
        # got that far, because it read `.outputOP` on it first.
        wired_from = [getattr(c, "owner", None) for c in (ic.connections or [])]
        if target is not None and not any(o is not None and o.path == target
                                          for o in wired_from):
            return {"ok": False,
                    "error": f"{to_path}[{to_input}] is not fed by {from_path}",
                    "fed_by": [o.path for o in wired_from if o is not None]}
        ic.disconnect()
        return {"ok": True, "disconnected": f"{from_path} -x-> {to_path}[{to_input}]"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_get_connections(path):
    """Return a normalized wiring map (inputs + outputs) for a node."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    ins = [{"input": i, "from": src.path, "from_output": oi}
           for i, src, oi in _input_sources(node)]
    outs = [{"output": o, "to": dst.path, "to_input": ii}
            for o, dst, ii in _output_targets(node)]
    return {"ok": True, "inputs": ins, "outputs": outs}


# Methods that only ever recompute or reset an operator -- safe to keep
# available when exec is off, since none of them evaluate caller text.
_SAFE_NODE_METHODS = frozenset((
    "cook", "reset", "pulse", "destroy", "save", "openViewer", "closeViewer",
    "resetPars", "copy", "collapseSelected",
))


def _do_exec_node_method(path, method, args=None):
    """Call a method on a node (e.g. cook, reset, pulse a parameter)."""
    if not ALLOW_EXEC and method not in _SAFE_NODE_METHODS:
        return code_route_denied("exec_node_method",
                                 ["node method %s" % (method,)])
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        fn = getattr(node, method)
        res = fn(*(args or []))
        return {"ok": True, "result": repr(res)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_snapshot_network(path):
    """Durable checkpoint: save a COMP to a temp .tox (survives the undo stack)."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    import tempfile
    folder = os.path.join(tempfile.gettempdir(), "td_mcp_snapshots")
    os.makedirs(folder, exist_ok=True)
    # Milliseconds + a free-name suffix: two snapshots in one second used to
    # share a file name, the second silently replacing the first.
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
    out = _free_file(os.path.join(folder, "%s_%s.tox" % (node.name, stamp)))
    try:
        node.save(out)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    pruned = _prune_snapshots(folder, SNAPSHOT_KEEP)
    result = {"ok": True, "snapshot": out}
    if pruned:
        result["pruned_oldest"] = pruned
    return result


#: Snapshots kept in the temp folder; older ones are deleted (oldest first).
SNAPSHOT_KEEP = int(os.environ.get("TD_MCP_SNAPSHOT_KEEP", "50"))


def _prune_snapshots(folder, keep):
    try:
        files = sorted((os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".tox")),
                       key=os.path.getmtime)
    except OSError:
        return 0
    gone = 0
    for f in files[:max(0, len(files) - keep)]:
        try:
            os.remove(f)
            gone += 1
        except OSError:
            pass
    return gone


def _do_restore_network(snapshot, target_parent="*here"):
    """Restore a checkpoint .tox (from snapshot_network) into a parent COMP."""
    parent = _op(target_parent) if target_parent else _current_parent()
    if parent is None:
        return {"ok": False, "error": "parent not found"}
    if not snapshot or not os.path.exists(snapshot):
        return {"ok": False, "error": f"snapshot not found: {snapshot}"}
    if not ALLOW_EXEC:
        # A .tox can carry Execute DATs that run on load, so loading an
        # arbitrary one is a code route: with the exec gate closed only the
        # bridge's own snapshots load.
        import tempfile
        real = os.path.realpath(snapshot)
        homes = [os.path.realpath(os.path.join(tempfile.gettempdir(), "td_mcp_snapshots")),
                 os.path.realpath(os.path.join(journal_dir(), "blobs"))]

        def inside(home):
            try:
                return os.path.commonpath([home, real]) == home
            except ValueError:  # another drive
                return False

        if not any(inside(h) for h in homes):
            return code_route_denied("restore_network",
                                     ["a .tox outside the snapshot folder (it may run code on load)"])
    try:
        loaded = parent.loadTox(snapshot)
        return {"ok": True, "path": loaded.path}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _now_abs_frame():
    try:
        return int(absTime.frame)  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        return None


def _do_get_performance(path, max_age_frames=10, depth=None, limit=25, include_system=False):
    """Rank cook times (ms, CPU+GPU) to find what is slowing a network down.

    ``cookTime`` is the duration of the LAST cook, however long ago: an
    operator that cooked once at creation would top the list forever
    (Derivative TDMCP #14). Anything that has not cooked within
    ``max_age_frames`` (from ``cookAbsFrame`` vs ``absTime.frame``) is marked
    ``stale``, gets no budget share and sorts after the live cooks.
    ``budget_pct`` is CPU+GPU against one frame at the project cook rate.
    A non-COMP path profiles that one operator. When scanning root ``/`` or an
    empty path, ``/sys``, ``/ui``, and ``/local`` are excluded unless
    ``include_system=True``.
    """
    is_root_scan = not path or str(path).strip() == "/"
    start = _op(path) if path else root  # noqa: F821
    if start is None:
        return {"ok": False, "error": "not found"}
    try:
        fps = float(project.cookRate) or 60.0  # noqa: F821
    except Exception:  # noqa: BLE001
        fps = 60.0
    frame_ms = 1000.0 / fps
    now = _now_abs_frame()
    eff_depth = (min(4, MAX_DEPTH) if is_root_scan else 1) if depth is None else max(1, min(int(depth), MAX_DEPTH))
    if getattr(start, "isCOMP", False):
        try:
            nodes = start.findChildren(maxDepth=eff_depth)
        except Exception:  # noqa: BLE001 - older doubles: direct children only
            nodes = list(getattr(start, "children", []))
    else:
        nodes = [start]
    if is_root_scan and not include_system:
        nodes = [c for c in nodes if not _is_system_path(getattr(c, "path", ""))]
    rows, stale = [], 0
    for c in nodes:
        cpu = float(getattr(c, "cpuCookTime", 0) or 0)
        gpu = float(getattr(c, "gpuCookTime", 0) or 0)
        last = float(getattr(c, "cookTime", 0) or 0)
        row = {"path": c.path, "type": _op_type(c), "cpu_ms": round(cpu, 4),
               "gpu_ms": round(gpu, 4), "cook_ms": round(last, 4)}
        cooked_at = getattr(c, "cookAbsFrame", None)
        if now is not None and isinstance(cooked_at, (int, float)):
            age = int(now - cooked_at)
            row["frames_since_cook"] = age
            if age > int(max_age_frames):
                row["stale"] = True
                stale += 1
        if not row.get("stale"):
            row["budget_pct"] = round(100.0 * (cpu + gpu) / frame_ms, 2)
        rows.append(row)
    rows.sort(key=lambda r: (bool(r.get("stale")), -(r["cpu_ms"] + r["gpu_ms"])))
    live = [r for r in rows if not r.get("stale")]
    out = {"ok": True, "fps": fps, "frame_budget_ms": round(frame_ms, 3),
           "units": "ms", "depth": eff_depth, "count": len(rows),
           "cooking_count": len(live), "stale_count": stale,
           "live_total_budget_pct": round(sum(r.get("budget_pct", 0) for r in live), 2),
           "hotspots": live[:5], "cooks": rows[:int(limit or 25)]}
    try:
        out["timeline_playing"] = bool(root.time.play)  # noqa: F821
    except Exception:  # noqa: BLE001
        pass
    try:
        rt = getattr(project, "realTime", None)  # noqa: F821
        if isinstance(rt, bool):
            out["real_time"] = rt
    except Exception:  # noqa: BLE001
        pass
    return out


def _is_system_path(path):
    p = str(path or "")
    return any(p == pref or p.startswith(pref + "/") for pref in ("/sys", "/ui", "/local"))


def _do_validate_network(path, depth=2):
    """Scene-contract check (TD-Codex): unplaced/overlapping nodes and cook errors."""
    start = _start_node(path)
    if start is None:
        return {"ok": False, "error": "not found"}
    home = _bridge_home()
    issues = []
    positions = {}

    def traverse(node, d):
        if node is None or d > depth:
            return
        if _inside_bridge(node.path, home):
            return
        nx, ny = getattr(node, "nodeX", 0), getattr(node, "nodeY", 0)
        if nx == 0 and ny == 0:
            issues.append({"severity": "warn", "path": node.path,
                           "issue": "node sits at the origin (0,0) - likely unplaced"})
        parent_path = node.path.rsplit("/", 1)[0] if "/" in node.path else ""
        key = (parent_path, nx, ny)
        if key in positions:
            issues.append({"severity": "warn", "path": node.path,
                           "issue": f"overlaps {positions[key]} at {(nx, ny)}"})
        else:
            positions[key] = node.path
        for e in _node_errors(node):
            issues.append({"severity": "error", "path": node.path,
                           "issue": f"cook error: {e}"})
        try:
            for child in node.children:
                traverse(child, d + 1)
        except Exception:  # noqa: BLE001
            pass

    traverse(start, 1)
    sev = {"error": 0, "warn": 0}
    for it in issues:
        sev[it["severity"]] = sev.get(it["severity"], 0) + 1
    return {"ok": True, "issue_count": len(issues), "by_severity": sev, "issues": issues}


# TouchDesigner node flag attributes that can be toggled from the server.
#: Settable OP flags. `display`/`render` (what the network background and the
#: render show) and `lock` were missing, so the commonest flag change in a
#: build -- "turn the output's display flag on" -- was impossible.
_NODE_FLAGS = ("bypass", "viewer", "excludeFromCook", "allowCooking",
               "forceCooking", "cloneImmune", "pickable", "display", "render",
               "lock", "expose", "activeViewer", "current", "selected")


def _do_set_flags(path, flags=None):
    """Toggle node flags (bypass, viewer, excludeFromCook, allowCooking, ...)."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    flags = flags or {}
    applied = {}
    for k, v in flags.items():
        if k in _NODE_FLAGS:
            # Verified on TD 2025.33230: allowCooking=False raises on a
            # non-COMP (=True is accepted anywhere), so a mixed-type gate
            # would pass its enable pass and abort on disable. Gate a
            # non-COMP with the bypass flag or remove its demand instead.
            if k == "allowCooking" and not bool(v) and not node.isCOMP:
                applied[k] = ("skipped: allowCooking is COMP-only; gate a "
                              "non-COMP with the bypass flag or remove its "
                              "demand")
                continue
            try:
                setattr(node, k, bool(v))
                applied[k] = bool(v)
            except Exception as e:  # noqa: BLE001
                applied[k] = f"error: {e}"
    return {"ok": True, "applied": applied}


def _do_find_nodes(path, query=None, op_type=None, depth=4):
    """Search descendants by name substring and/or operator type (touch_mcp find)."""
    start = _start_node(path)
    if start is None:
        return {"ok": False, "error": "not found"}
    q = (query or "").lower()
    want_type = (op_type or "").lower()
    matches = []
    seen = set()

    def name_matches(name):
        # A query with a wildcard is a glob ("noise*"); otherwise a substring.
        # "noise*" used to be a substring test and matched nothing.
        if not q:
            return False
        if any(ch in q for ch in "*?["):
            return fnmatch.fnmatchcase(name.lower(), q)
        return q in name.lower()

    def type_matches(node):
        if not want_type:
            return False
        return (want_type in str(node.type).lower()
                or want_type in str(_op_type(node)).lower())

    def traverse(node, d):
        if node is None or d > depth:
            return
        if (name_matches(node.name) or type_matches(node)) and node.path not in seen:
            seen.add(node.path)
            matches.append({"path": node.path, "name": node.name,
                            "type": node.type, "op_type": _op_type(node)})
        try:
            for child in node.children:
                traverse(child, d + 1)
        except Exception:  # noqa: BLE001
            pass

    traverse(start, 1)
    return {"ok": True, "count": len(matches), "matches": matches}


def _do_set_node_position(path, x, y):
    """Move a single node to an explicit grid position."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        node.nodeX, node.nodeY = x, y
        return {"ok": True, "path": node.path, "position": [node.nodeX, node.nodeY]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _do_timeline(action, value=None, force=False):
    """Control the global timeline: play / pause / toggle / frame / rate / seek.

    The timeline is the Time COMP at ``root.time`` (TimeCOMP_Class: frame,
    seconds, rate, play, start, end). This used to address ``project.cook``,
    which does not exist -- every timeline call failed with "'td.Project'
    object has no attribute 'cook'" in the first live session.
    """
    try:
        tl = root.time
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"no timeline: {e}"}

    def state():
        return {"ok": True, "play": bool(tl.play), "frame": float(tl.frame),
                "seconds": float(tl.seconds), "rate": float(tl.rate),
                "start": float(tl.start), "end": float(tl.end)}

    try:
        if action in ("play", "pause", "toggle"):
            want = (True if action == "play" else
                    False if action == "pause" else not bool(tl.play))
            if not want and not force:
                # Pausing stops frames, and the main-thread pump runs on Frame
                # Start -- so a pause issued through the bridge disables the
                # bridge, including the call that would resume it. Only a
                # human at the keyboard can undo it. Learned the hard way:
                # `timeline pause` wedged a live session and cost a restart.
                return {"ok": False,
                        "error": "refusing to pause: the main-thread pump runs "
                                 "on Frame Start, so pausing the timeline stops "
                                 "this bridge answering -- including a later "
                                 "`timeline play`. Only someone at the "
                                 "TouchDesigner keyboard could resume it. Pass "
                                 "force=true if that is acceptable.",
                        "would_set_play": False,
                        "state": state()}
            tl.play = want
            return state()
        if action == "frame":
            tl.frame = float(value)
            return state()
        if action == "seek":
            tl.frame = max(float(tl.start), float(tl.frame) + float(value))
            return state()
        if action == "rate":
            tl.rate = float(value)
            return state()
        if action in (None, "", "status"):
            return state()
        return {"ok": False, "error": f"unknown timeline action: {action}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _capture_parameters(node):
    """Non-default parameters, expressions and tag-excluded names.

    A parameter in EXPRESSION or BIND mode is non-default, so a value-only
    capture writes down whatever it currently evaluates to and the rebuilt
    network is dead -- the expression is the configuration, the value is a
    momentary reading of it. Both are captured, separately.
    """
    params, expressions = {}, {}
    excluded = excluded_parameter_names(getattr(node, "tags", None))
    unknown = list(excluded)
    _materialize_sequences(node)
    try:
        pars = list(node.par)
    except Exception:  # noqa: BLE001
        return params, expressions, [], []
    for p in pars:
        try:
            name = p.name
            if name in excluded:
                if name in unknown:
                    unknown.remove(name)
                # Expressions still travel: an excluded parameter is excluded
                # from its *session value*, not from its definition.
            # Par.isDefault covers value, expression AND mode, so a parameter
            # TouchDesigner itself ships with an expression (a container's
            # `resizecomp = me`) is default and stays out of the recipe.
            if p.isDefault:
                continue
            mode = str(getattr(p, "mode", "")).upper()
            expr = getattr(p, "expr", "") or ""
            bind = getattr(p, "bindExpr", "") or ""
            if "BIND" in mode and bind:
                # A bound parameter's own `expr` is empty and its `val` is a
                # stale constant: the bind expression is what has to travel.
                expressions[name] = {"bind": bind}
                continue
            if expr and ("EXPRESSION" in mode or "BIND" in mode):
                expressions[name] = expr
                continue
            if name in excluded:
                continue
            if not p.isDefault:
                params[name] = p.val
        except Exception:  # noqa: BLE001
            continue
    return params, expressions, sorted(set(excluded) - set(unknown)), sorted(unknown)


def _capture_dat_text(node):
    """A DAT's text under the embed policy. ``(text_or_None, source)``."""
    text = getattr(node, "text", None)
    if text is None:
        return None, None
    file_backed = False
    try:
        file_par = getattr(node.par, "file", None)
        file_backed = bool(file_par is not None and str(file_par.val).strip())
    except Exception:  # noqa: BLE001
        file_backed = False
    embed, source = dat_text_policy(text, file_backed=file_backed)
    return (text if embed else None), source


def _do_export_recipe(path, depth=3):
    """Serialize a subnetwork into a portable JSON blueprint (tdmcp recipe gallery).

    Records each node's name, type, non-default params, **expressions**, any
    **authored DAT text**, position and input wiring so import_recipe can
    rebuild it elsewhere.

    Two things used to be lost here. Expressions were exported as the constant
    they happened to evaluate to, and a DAT's text was not exported at all --
    so a recipe of a GLSL or callback-driven network rebuilt as an empty shell.
    Wiring was recorded as the source operator's *path* while the importer
    looked source operators up by *name*, so no wire was ever reconnected and
    nothing said so.
    """
    start = _start_node(path)
    if start is None:
        return {"ok": False, "error": "not found"}
    nodes = []
    warnings = []

    def traverse(node, d):
        if node is None or d > depth:
            return
        params, expressions, excluded, unknown = _capture_parameters(node)
        # The importer resolves sources by name.
        inputs = {str(i): src.name for i, src, _o in _input_sources(node)}
        spec = {
            "name": node.name,
            # OPType ('noiseTOP') rebuilds; the short `type` ('noise') does not.
            "type": _op_type(node),
            "family": getattr(node, "family", ""),
            "position": [getattr(node, "nodeX", 0), getattr(node, "nodeY", 0)],
            "params": params,
            "inputs": inputs,
            "children": [c.name for c in node.children],
        }
        if expressions:
            spec["expressions"] = expressions
        if excluded:
            # Visible in the artifact: a silently omitted parameter is
            # indistinguishable from one sitting at its default.
            spec["excluded_parameters"] = excluded
        if unknown:
            warnings.append(
                f"{node.path}: tdn_exclude names no such parameter: "
                + ", ".join(unknown))
        text, source = _capture_dat_text(node)
        if source:
            spec["text_source"] = source
        if text is not None:
            spec["text"] = text
        nodes.append(spec)
        try:
            for child in node.children:
                traverse(child, d + 1)
        except Exception:  # noqa: BLE001
            pass

    traverse(start, 1)
    out = {"ok": True, "root": start.path, "node_count": len(nodes),
           "recipe": nodes}
    if warnings:
        out["warnings"] = warnings
    return out


def _build_layout(specs, origin=(0, 0), step_x=200, step_y=-160):
    """Left-to-right positions by wiring depth for specs without a position."""
    by_name = {s.get("name"): s for s in specs if s.get("name")}
    depth = {}

    def depth_of(name, seen=()):
        if name in depth:
            return depth[name]
        if name in seen or name not in by_name:
            return 0  # cycle or external source
        srcs = [s for s in (by_name[name].get("inputs") or []) if s]
        d = 0 if not srcs else 1 + max(depth_of(s, seen + (name,)) for s in srcs)
        depth[name] = d
        return d

    rows, out = {}, {}
    for name in by_name:
        d = depth_of(name)
        row = rows.get(d, 0)
        rows[d] = row + 1
        out[name] = [origin[0] + d * step_x, origin[1] + row * step_y]
    return out


def _do_build_network(spec, target_parent=None, replace=False):
    """Create, configure and wire a whole network in ONE call (one Ctrl+Z).

    ``spec`` is the format ``td_validate_build`` checks offline:
    ``{"operators": [{"name", "type", "parameters": {...}, "inputs": [src|null],
    "position": [x, y], "flags": {...}, "text": "..."}], "connections": [...]}``.
    Parameters go through set_parameters (read-back, tuplets, menu tokens,
    ``{"expr": ...}``), so nothing is silently dropped the way import_recipe
    drops an unknown name. Returns a per-operator report plus the cook errors
    of everything created.
    """
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "bad spec json: %s" % exc}
    if not isinstance(spec, dict) or not isinstance(spec.get("operators"), list):
        return {"ok": False, "error": "spec must be {'operators': [...], 'connections': [...]}"}
    specs = [s for s in spec["operators"] if isinstance(s, dict)]
    if not ALLOW_EXEC:
        sources = []
        for s in specs:
            merged_params = {**(s.get("params") or {}), **(s.get("parameters") or {})}
            sources.extend("%s on %s" % (f, s.get("name")) for f in code_bearing_sources(
                op_type=s.get("type"), params=merged_params, text=s.get("text")))
        if sources:
            return code_route_denied("build_network", sources[:10])
    parent = _op(target_parent) if target_parent else _current_parent()
    if parent is None or not getattr(parent, "isCOMP", False):
        return {"ok": False, "error": "target_parent is not a COMP: %s" % target_parent}

    report, created, issues = {}, {}, []
    layout = _build_layout(specs)
    for s in specs:
        name, op_type = s.get("name"), s.get("type")
        if not name or not op_type:
            issues.append("operator without name/type skipped: %r" % (s,))
            continue
        existing = parent.op(name)
        if existing is not None:
            if not replace:
                report[name] = {"ok": False, "error": "already exists (pass replace=true)"}
                issues.append("%s already exists" % name)
                continue
            existing.destroy()
        try:
            op_name, op_cls = _resolve_op_type(op_type)
            node = parent.create(op_cls if op_cls is not None else op_name, name)
        except Exception as exc:  # noqa: BLE001
            report[name] = {"ok": False, "error": "create failed: %s" % exc}
            issues.append("%s: create failed (%s)" % (name, exc))
            continue
        created[name] = node
        x, y = s.get("position") or layout.get(name, [0, 0])
        node.nodeX, node.nodeY = int(x), int(y)
        report[name] = {"ok": True, "path": node.path, "type": _op_type(node)}

    for s in specs:
        node = created.get(s.get("name"))
        if node is None:
            continue
        entry = report[s["name"]]
        params = {**(s.get("params") or {}), **(s.get("parameters") or {})}
        if params:
            res = _do_set_parameters(node.path, params)
            if not res.get("ok"):
                entry["ok"] = False
                entry["error"] = res.get("error")
                issues.append("%s: %s" % (s["name"], res.get("error")))
            if res.get("notes"):
                entry["notes"] = res["notes"]
        if s.get("text") is not None and hasattr(node, "text"):
            try:
                node.text = s["text"]
            except Exception as exc:  # noqa: BLE001
                entry["ok"] = False
                issues.append("%s: text not set (%s)" % (s["name"], exc))
        if s.get("flags"):
            res = _do_set_flags(node.path, s["flags"])
            if not res.get("ok"):
                entry["ok"] = False
                issues.append("%s: flags (%s)" % (s["name"], res.get("error")))

    edges = []
    for s in specs:
        for i, src in enumerate(s.get("inputs") or []):
            if src:
                edges.append((src, s.get("name"), 0, i))
    for c in spec.get("connections") or []:
        edges.append((c.get("from"), c.get("to"), int(c.get("from_output", 0)),
                      int(c.get("to_input", 0))))
    wired, unwired = 0, []
    for src, dst, out_i, in_i in edges:
        a, b = created.get(src) or parent.op(src or ""), created.get(dst)
        if a is None or b is None:
            unwired.append("%s -> %s" % (src, dst))
            continue
        try:
            b.inputConnectors[in_i].connect(a.outputConnectors[out_i])
            wired += 1
        except Exception as exc:  # noqa: BLE001
            unwired.append("%s -> %s[%d]: %s" % (src, dst, in_i, exc))
    if unwired:
        issues.append("unwired: %s" % "; ".join(unwired))

    # Pull the network once so first-cook errors exist to be read: cooking
    # every leaf demands everything upstream of it.
    for node in created.values():
        if not _output_targets(node):
            _force_cook(node)
    cook_errors = {}
    for name, node in created.items():
        errs = _node_errors(node)
        if errs:
            cook_errors[name] = errs
    return {"ok": not issues, "parent": parent.path, "created": len(created),
            "wired": wired, "operators": report, "issues": issues,
            "cook_errors": cook_errors,
            "note": "one undo step: Ctrl+Z in TouchDesigner removes the whole build"}


def _do_import_recipe(recipe, target_parent="*here"):
    """Rebuild a blueprint produced by export_recipe under target_parent."""
    parent = _op(target_parent) if target_parent else _current_parent()
    if parent is None:
        return {"ok": False, "error": "parent not found"}
    if isinstance(recipe, str):
        try:
            recipe = json.loads(recipe)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"bad recipe json: {e}"}
    nodes = recipe if isinstance(recipe, list) else recipe.get("recipe", [])
    if not isinstance(nodes, list):
        return {"ok": False, "error": "recipe must be a list of node specs"}
    if not ALLOW_EXEC:
        sources = []
        for spec in nodes:
            if not isinstance(spec, dict):
                continue
            found = code_bearing_sources(op_type=spec.get("type"),
                                         params=spec.get("params"))
            label = spec.get("name")
            sources.extend("%s on %s" % (f, label) if label else f
                           for f in found)
        if sources:
            return code_route_denied("import_recipe", sources[:10])
    # 1) create all nodes under target_parent (flatten hierarchy into one level
    #    of uniquely-named ops for reliable rewiring).
    created = {}
    for spec in nodes:
        name = spec.get("name")
        op_type = spec.get("type")
        if not name or not op_type:
            continue
        op_name, op_cls = _resolve_op_type(op_type)
        node = parent.create(op_cls if op_cls is not None else op_name, name)
        created[name] = node
        try:
            node.nodeX, node.nodeY = spec.get("position", [0, 0])
        except Exception:  # noqa: BLE001
            pass
        for k, v in spec.get("params", {}).items():
            if node.par[k] is not None:
                try:
                    node.par[k].val = v
                except Exception:  # noqa: BLE001
                    pass
        # Restore expressions after constants, so an expression always wins
        # over a stale captured value for the same parameter.
        for k, expr in (spec.get("expressions") or {}).items():
            if node.par[k] is not None:
                try:
                    par = node.par[k]
                    if isinstance(expr, dict) and "bind" in expr:
                        par.bindExpr = expr["bind"]
                        par.mode = getattr(type(par.mode), "BIND", par.mode)
                        continue
                    par.expr = expr
                    par.mode = getattr(type(par.mode), "EXPRESSION", par.mode)
                except Exception:  # noqa: BLE001
                    pass
        # Authored DAT text (GLSL, callbacks, tables). Omitted from the recipe
        # only when a file already holds it; when present it is the only copy.
        text = spec.get("text")
        if text is not None and hasattr(node, "text"):
            try:
                node.text = text
            except Exception:  # noqa: BLE001
                pass
    # 2) wire inputs using the original source node names (now under target_parent).
    wired = 0
    unresolved = []
    for spec in nodes:
        dst = created.get(spec.get("name"))
        if dst is None:
            continue
        for idx, src_name in spec.get("inputs", {}).items():
            # Older recipes recorded a full path here while this lookup has
            # always been by name, so every wire silently failed to reconnect.
            # Accept both, and say so when a source cannot be found at all.
            src = created.get(src_name) or created.get(
                str(src_name).rsplit("/", 1)[-1])
            if src is None:
                unresolved.append(f"{spec.get('name')}[{idx}] <- {src_name}")
                continue
            try:
                dst.inputConnectors[int(idx)].connect(src.outputConnectors[0])
                wired += 1
            except Exception as e:  # noqa: BLE001
                unresolved.append(f"{spec.get('name')}[{idx}] <- {src_name}: {e}")
    out = {"ok": True, "created": len(created), "wired": wired,
           "paths": [n.path for n in created.values()]}
    if unresolved:
        out["unwired"] = unresolved
    return out


def _do_project_info():
    """Report the TouchDesigner build, bridge version, FPS, project path, and editor context."""
    # app.version still reports the legacy generation ("099"); the public
    # year.build identifier lives on app.build (dcc-mcp #5). Version-compat
    # checks compare against "2023.11000"-style builds, so they need the
    # latter -- td_build was previously unusable for that.
    proj_folder = str(getattr(project, "folder", "") or "")  # noqa: F821
    proj_name = str(getattr(project, "name", "") or "")  # noqa: F821
    proj_path = os.path.join(proj_folder, proj_name).replace("\\", "/") if proj_folder else proj_name
    out = {"ok": True,
           "td_build": touchdesigner_release(getattr(app, "version", None),
                                             getattr(app, "build", None)),
           "td_version": str(getattr(app, "version", "")),
           "bridge_version": BRIDGE_VERSION,
           "server_started_at": _server_identity(_server)["started_at"],
           "fps": project.cookRate,
           "file": proj_name,
           "project_folder": proj_folder,
           "project_path": proj_path}
    try:
        out["playing"] = bool(root.time.play)  # noqa: F821
    except Exception:  # noqa: BLE001
        pass
    try:
        out["frame"] = _json_safe(absTime.frame)  # noqa: F821
    except Exception:  # noqa: BLE001
        pass
    try:
        ne = _network_editor()
        owner = getattr(ne, "owner", None) if ne is not None else None
        out["active_network"] = owner.path if owner is not None else None
    except Exception:  # noqa: BLE001
        out["active_network"] = None
    return out



# --- Any-family capture through a transient OP Viewer TOP ------------------
# A CHOP/SOP/POP/DAT/COMP has no pixels of its own; its network-editor viewer
# does. Verified 2025.33230: an OP Viewer TOP aimed with a RELATIVE path and
# outputresolution='custom' renders within ~40 frames and is all-zero before
# that -- so the capture cannot be same-frame. It runs on the HTTP thread
# (see _invoke), polling the main thread between frames, and the viewer is
# always destroyed. Undo is suspended so no helper operator lands in the
# user's Ctrl+Z history. Technique after Embody `capture_op` (v6.2.19).
VIEWER_PREFIX = "td_mcp_viewer_"
VIEWER_WAIT_SECONDS = float(os.environ.get("TD_MCP_VIEWER_WAIT", "4"))


class _undo_off:
    def __enter__(self):
        self._prev = None
        try:
            self._prev = ui.undo.state  # noqa: F821 - TD global
            ui.undo.state = False  # noqa: F821
        except Exception:  # noqa: BLE001
            self._prev = None
        return self

    def __exit__(self, *exc):
        if self._prev is not None:
            try:
                ui.undo.state = self._prev  # noqa: F821
            except Exception:  # noqa: BLE001
                pass
        return False


def _viewer_host():
    home = _bridge_home()
    host = op(home) if home and home != "/" else None  # noqa: F821
    return host if host is not None else op("/project1")  # noqa: F821


def _viewer_prepare(path, width=960):
    """Main thread: ``{'is_top': True}``, ``{'viewer': path, ...}`` or an error."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found: %s" % path}
    if _family_of(node) == "TOP":
        return {"ok": True, "is_top": True}
    host = _viewer_host()
    if host is None:
        return {"ok": False, "error": "no COMP to host a viewer in"}
    with _undo_off():
        for child in list(getattr(host, "children", [])):
            if str(child.name).startswith(VIEWER_PREFIX):
                try:
                    child.destroy()  # a capture interrupted mid-wait
                except Exception:  # noqa: BLE001
                    pass
        viewer = host.create("opviewerTOP", VIEWER_PREFIX + secrets.token_hex(3))
        try:
            viewer.nodeX, viewer.nodeY = -4000, -4000
            try:
                viewer.par.opviewer = viewer.relativePath(node)
            except Exception:  # noqa: BLE001 - older builds: absolute path
                viewer.par.opviewer = node.path
            w = max(320, int(width or 960))
            viewer.par.outputresolution = "custom"
            viewer.par.resolutionw = w
            viewer.par.resolutionh = int(round(w * 9 / 16))
            try:
                viewer.par.outputaspect = "resolution"
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            viewer.destroy()
            return {"ok": False, "error": "could not aim a viewer at %s: %s" % (node.path, exc)}
    return {"ok": True, "viewer": viewer.path, "family": _family_of(node),
            "op_type": _op_type(node)}


def _viewer_has_content(viewer_path):
    try:
        arr = op(viewer_path).numpyArray()  # noqa: F821
        return arr is not None and arr.size > 0 and float(arr.max()) > 0.0
    except Exception:  # noqa: BLE001
        return False


def _viewer_destroy(viewer_path):
    with _undo_off():
        try:
            node = op(viewer_path)  # noqa: F821
            if node is not None:
                node.destroy()
        except Exception:  # noqa: BLE001
            pass
    return True


def _capture_any_family(args):
    """HTTP thread: capture a TOP directly, anything else through a viewer."""
    path = args.get("path")
    prep = _call_on_main(_viewer_prepare, path, args.get("width", 960))
    if not prep.get("ok"):
        return _wrap(prep)
    if prep.get("is_top"):
        return _call_on_main(_run_tool, "capture_viewport", args)
    viewer = prep["viewer"]
    waited, rendered = 0.0, False
    try:
        start = time.time()
        while time.time() - start < VIEWER_WAIT_SECONDS:
            time.sleep(0.05)
            if _call_on_main(_viewer_has_content, viewer):
                rendered = True
                break
        waited = round(time.time() - start, 2)
        res = _call_on_main(_run_tool, "capture_viewport", dict(args, path=viewer))
    finally:
        _call_on_main(_viewer_destroy, viewer)
    if isinstance(res, dict):
        res = dict(res)
        res.update({"source": path, "captured_via": "opviewerTOP",
                    "family": prep.get("family"), "op_type": prep.get("op_type"),
                    "viewer_wait_s": waited})
        if not rendered:
            res["warning"] = ("the viewer had not rendered after %.1fs; the image "
                              "is probably blank (is the timeline playing?)" % waited)
        else:
            res["note"] = ("viewer capture: is_black/is_flat judge the editor's "
                           "viewer (a CHOP graph or SOP viewport), not a render")
    return res


# --- Seeing what the user sees, and showing them -----------------------------
# Verified on TouchDesigner 2025.33230 (2026-11-23):
#   * OP.openViewer(unique=False, borders=True) opens -- or brings to the front
#     -- the floating viewer the network editor's "View..." opens; the window
#     is titled "<op path> (<w>,<h>) ...". closeViewer() closes it.
#   * A Screen Grab TOP's `source` menu lists displays ('0' = whole desktop,
#     '1', '2' ...) and window titles. A window capture is a capture of the
#     SCREEN REGION under that window: anything overlapping it -- including
#     other applications -- is in the picture. A display driven by another
#     GPU captures black.
#   * A viewer can apply a display mode (a letter badge in its corner): on the
#     demo the viewer window showed white/grey while the TOP's pixels were
#     colourful mid-tones. Pixels (capture_viewport) are the ground truth for
#     content; a screenshot is the ground truth for what is ON SCREEN.
#   * ui.panes[*].owner / homeSelected(zoom=True), OP.current / .selected and
#     ui.status are all settable: an agent can point the user at an operator.
GRAB_PREFIX = "td_mcp_grab_"


def _network_editor():
    for pane in getattr(ui, "panes", []) or []:  # noqa: F821
        if "NETWORK" in str(getattr(pane, "type", "")).upper():
            return pane
    return None


def _do_ui_state():
    """What the user is looking at: the network in each editor pane, the
    current and selected operators there, the operator under the mouse, the
    main window and monitors, perform mode, the status bar and the timeline."""
    panes = []
    for pane in getattr(ui, "panes", []) or []:  # noqa: F821
        owner = getattr(pane, "owner", None)
        row = {"name": pane.name, "type": str(pane.type).split(".")[-1],
               "network": getattr(owner, "path", None)}
        if owner is not None and getattr(owner, "isCOMP", False):
            cur = getattr(owner, "currentChild", None)
            row["current"] = getattr(cur, "path", None)
            row["selected"] = [o.path for o in (getattr(owner, "selectedChildren", None) or [])][:20]
        panes.append(row)
    out = {"ok": True, "panes": panes,
           "window": {"x": ui.windowX, "y": ui.windowY,  # noqa: F821
                      "width": ui.windowWidth, "height": ui.windowHeight},  # noqa: F821
           "rollover": getattr(getattr(ui, "rolloverOp", None), "path", None),  # noqa: F821
           "perform_mode": bool(getattr(ui, "performMode", False)),  # noqa: F821
           "status": str(getattr(ui, "status", "") or "")}  # noqa: F821
    try:
        out["displays"] = _win32_monitors()  # with refresh rates (Windows)
    except Exception:  # noqa: BLE001
        out["displays"] = []
    if not out["displays"]:
        try:
            import td as _td
            out["displays"] = [{"index": m.index, "width": m.width, "height": m.height,
                                "left": m.left, "top": m.top, "primary": bool(m.isPrimary)}
                               for m in _td.monitors]
        except Exception:  # noqa: BLE001
            pass
    out["windows_go_to"] = TD_MCP_MONITOR or None
    try:
        out["td_on_display"] = _td_display()
    except Exception:  # noqa: BLE001
        out["td_on_display"] = None
    try:
        out["timeline"] = {"playing": bool(root.time.play), "frame": root.time.frame}  # noqa: F821
    except Exception:  # noqa: BLE001
        pass
    return out


# --- Window placement: keep TouchDesigner on the screen the user chose --------
# User rule (2026-11-23): TD and every viewer open on the laptop's internal
# 165 Hz screen, never the 240 Hz main screen the user works on. TD_MCP_MONITOR
# names the screen ("165hz", "primary", "secondary", "DISPLAY1", "index:1");
# unset = never move anything. Windows only (user32 via ctypes, run inside TD
# so screen coordinates and DPI scaling are TouchDesigner's own).
TD_MCP_MONITOR = os.environ.get("TD_MCP_MONITOR", "").strip()
_PENDING_PLACEMENTS = []   # [{"prefix": str|None, "main": bool, "deadline": t, "monitor": spec}]


def _win32_monitors():
    """[{device, rect, work, primary, hz}] for every display, or [] off Windows."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                    ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
                    ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
                    ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                    ("dmDisplayOrientation", wintypes.DWORD),
                    ("dmDisplayFixedOutput", wintypes.DWORD), ("dmColor", ctypes.c_short),
                    ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                    ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short),
                    ("dmFormName", wintypes.WCHAR * 32), ("dmLogPixels", wintypes.WORD),
                    ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
                    ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                    ("dmDisplayFrequency", wintypes.DWORD)]

    found = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def each(hmon, _hdc, _rect, _data):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        mode = DEVMODEW()
        mode.dmSize = ctypes.sizeof(DEVMODEW)
        user32.EnumDisplaySettingsW(info.szDevice, -1, ctypes.byref(mode))
        r, w = info.rcMonitor, info.rcWork
        found.append({"device": info.szDevice.replace("\\\\.\\", ""),
                      "rect": [r.left, r.top, r.right, r.bottom],
                      "work": [w.left, w.top, w.right, w.bottom],
                      "primary": bool(info.dwFlags & 1), "hz": int(mode.dmDisplayFrequency)})
        return 1

    user32.EnumDisplayMonitors(None, None, proc(each), 0)
    return found


def pick_monitor(spec, monitors):
    """The display ``spec`` names, or None. Pure: '165hz', 'primary',
    'secondary' (first non-primary), 'DISPLAY1', 'index:1'."""
    if not spec or not monitors:
        return None
    s = str(spec).strip().lower()
    if s.endswith("hz") and s[:-2].isdigit():
        return next((m for m in monitors if m.get("hz") == int(s[:-2])), None)
    if s == "primary":
        return next((m for m in monitors if m.get("primary")), None)
    if s in ("secondary", "non-primary", "other"):
        return next((m for m in monitors if not m.get("primary")), None)
    if s.startswith("index:") and s[6:].isdigit():
        i = int(s[6:])
        return monitors[i] if i < len(monitors) else None
    return next((m for m in monitors if m.get("device", "").lower() == s), None)


def _win32_windows(prefix=None, main=False):
    """Visible top-level windows of THIS process: TD's main window, or the ones
    whose title starts with ``prefix``. Never looks at other processes."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    me_pid, hits = os.getpid(), []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != me_pid or not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        title = buf.value
        if (main and title.startswith("TouchDesigner")) or (prefix and title.startswith(prefix)):
            hits.append((hwnd, title))
        return True

    user32.EnumWindows(proc(each), 0)
    return hits


def _place(hwnd, monitor, maximize):
    """Move a window onto ``monitor``: maximized (main window) or centred in
    its work area at its current size (viewers)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    left, top, right, bottom = monitor["work"]
    if maximize:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE: a maximized window ignores moves
        user32.SetWindowPos(hwnd, None, left + 40, top + 40, 0, 0, 0x0001 | 0x0004 | 0x0010)
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE on the new screen
        return
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    x = left + max(0, (right - left - w) // 2)
    y = top + max(0, (bottom - top - h) // 2)
    user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)  # NOSIZE|NOZORDER|NOACTIVATE


def _window_display(hwnd, monitors):
    """The display holding the centre of ``hwnd`` (Win32 coordinates on both
    sides -- TD's ui.windowX/Y use a different, Y-up system)."""
    import ctypes
    from ctypes import wintypes
    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    for m in monitors:
        left, top, right, bottom = m["rect"]
        if left <= cx < right and top <= cy < bottom:
            return m
    return None


def _td_display():
    """{device, hz, primary} of the display TouchDesigner's main window is on."""
    wins = _win32_windows(None, True)
    if not wins:
        return None
    m = _window_display(wins[0][0], _win32_monitors())
    return {k: m[k] for k in ("device", "hz", "primary")} if m else None


def _place_now(prefix=None, main=False, monitor_spec=None, only_if_elsewhere=False):
    """Main thread: place matching windows of this process now. Returns what moved."""
    spec = monitor_spec or TD_MCP_MONITOR
    monitor = pick_monitor(spec, _win32_monitors()) if spec else None
    if monitor is None:
        return {"ok": False, "moved": [], "monitor": None,
                "error": "no display matches %r" % spec if spec else "no monitor configured"}
    moved, found = [], 0
    monitors = _win32_monitors() if only_if_elsewhere else None
    for hwnd, title in _win32_windows(prefix, main):
        found += 1
        if only_if_elsewhere:
            on = _window_display(hwnd, monitors)
            if on is not None and on["device"] == monitor["device"]:
                continue  # already there
        _place(hwnd, monitor, maximize=main)
        moved.append(title)
    return {"ok": found > 0, "found": found, "moved": moved, "monitor": monitor["device"],
            "hz": monitor["hz"]}


def _queue_placement(prefix=None, main=False, seconds=5.0, monitor_spec=None):
    """Place a window that does not exist yet (a viewer opens a frame later,
    the main window after startup): pump() retries until it appears."""
    if (monitor_spec or TD_MCP_MONITOR) and os.name == "nt":
        _PENDING_PLACEMENTS.append({"prefix": prefix, "main": main, "monitor": monitor_spec,
                                    "deadline": time.time() + seconds})


def _service_placements():
    """pump() hook, twice a second: (re)place queued windows on their display.

    A job is kept until its deadline, not dropped at the first success:
    verified 2026-11-23, TouchDesigner restores its saved window layout a
    moment AFTER startup and moved the main window back to the primary
    screen. Each pass only moves a window that is not already there.
    """
    now = time.time()
    keep = []
    for job in _PENDING_PLACEMENTS:
        if now < job.get("next", 0):
            keep.append(job)
            continue
        job["next"] = now + 0.5
        try:
            _place_now(job["prefix"], job["main"], job["monitor"], only_if_elsewhere=True)
        except Exception:  # noqa: BLE001 - placement is a courtesy
            continue
        if now < job["deadline"]:
            keep.append(job)
    _PENDING_PLACEMENTS[:] = keep


def _do_move_window(window="td", monitor=None):
    """Move TouchDesigner's main window (window='td') or an operator's viewer
    window (window=<operator path>) to a display ('165hz', 'primary',
    'secondary', 'DISPLAY1', 'index:N'); defaults to TD_MCP_MONITOR."""
    spec = monitor or TD_MCP_MONITOR
    if not spec:
        return {"ok": False, "error": "say which display: monitor='165hz' | 'primary' | "
                "'secondary' | 'DISPLAY1' | 'index:N'", "monitors": _win32_monitors()}
    main = not window or window == "td"
    prefix = None if main else (_op(window).path if _op(window) is not None else window)
    out = _place_now(prefix, main, spec)
    if not out.get("ok"):
        out["monitors"] = _win32_monitors()
    return out


def _screenshot_needs_frames(path=None, target=None, keep_open=False, detail=None,
                             allow_other_apps=False):
    """Main-thread fallback (inside `batch`): a screen grab needs frames to pass."""
    return {"ok": False, "error_code": "needs_frames",
            "error": "screenshot needs a few frames: call it directly, not inside batch"}


def _do_open_viewer(path, close=False, borders=True):
    """Open (or bring to the front) the floating viewer of an operator -- what
    right-click > View... opens -- so the user sees the result; close=true
    closes it."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found: %s" % path}
    if close:
        node.closeViewer()
        return {"ok": True, "path": node.path, "closed": True}
    node.openViewer(unique=False, borders=bool(borders))
    _queue_placement(prefix=node.path, seconds=3.0)  # onto TD_MCP_MONITOR once it exists
    return {"ok": True, "path": node.path, "opened": True,
            "note": "the window is titled with the operator path; screenshot(path=...) "
                    "captures it, close with open_viewer(close=true)"}


def _do_show_in_editor(path, message=None, frame=True):
    """Point the user at an operator: move the network editor to its network,
    make it current and selected, frame it, and put ``message`` in TD's status
    bar. Changes only what the user is looking at, never the network."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found: %s" % path}
    pane = _network_editor()
    if pane is None:
        return {"ok": False, "error": "no network editor pane is open"}
    network = node.parent() if node.parent() is not None else node
    pane.owner = network
    # Clear the old selection first: otherwise homeSelected frames everything
    # that was selected (verified live: all 11 built operators after a
    # build_network) instead of pointing at this one.
    for child in list(getattr(network, "selectedChildren", None) or []):
        child.selected = False
    node.current = True
    node.selected = True
    if frame:
        try:
            pane.homeSelected(zoom=True)
        except Exception:  # noqa: BLE001
            pass
    if message:
        ui.status = "TD_MCP: %s" % message  # noqa: F821
    return {"ok": True, "network": network.path, "current": node.path,
            "status": str(getattr(ui, "status", "") or "")}  # noqa: F821


def _grab_prepare(target, path=None):
    """Main thread: a transient Screen Grab TOP for ``target``; for an operator
    viewer, also open the viewer (its window appears a frame or two later)."""
    host = _viewer_host()
    if host is None:
        return {"ok": False, "error": "no COMP to host a screen grab in"}
    if path:
        node = _op(path)
        if node is None:
            return {"ok": False, "error": "not found: %s" % path}
        node.openViewer(unique=False, borders=True)
    with _undo_off():
        for child in list(getattr(host, "children", [])):
            if str(child.name).startswith(GRAB_PREFIX):
                try:
                    child.destroy()
                except Exception:  # noqa: BLE001
                    pass
        grab = host.create("screengrabTOP", GRAB_PREFIX + secrets.token_hex(3))
        grab.nodeX, grab.nodeY = -4000, -4400
    out = {"ok": True, "grab": grab.path}
    if path:
        out["window_prefix"] = _op(path).path
    elif target == "td":
        out["window_prefix"] = "TouchDesigner 20"
    else:
        index = "0" if target in ("desktop", "screen") else target.split(":", 1)[-1]
        names = [str(n) for n in grab.par.source.menuNames]
        if index not in names:
            _viewer_destroy(grab.path)
            return {"ok": False, "error": "no display %r; displays: %s"
                    % (index, [n for n in names if n.isdigit()])}
        grab.par.source = index
        out["source"] = index
    return out


def _grab_select_window(grab_path, prefix):
    """Main thread: refresh the window list and aim at the first title starting
    with ``prefix``. Returns only that title -- other applications' window
    titles never leave TouchDesigner."""
    grab = op(grab_path)  # noqa: F821
    try:
        grab.par.refreshsource.pulse()
    except Exception:  # noqa: BLE001
        pass
    for name in grab.par.source.menuNames:
        if str(name).startswith(prefix):
            grab.par.source = name
            return str(name)
    return None


def _screenshot(args):
    """HTTP thread: see what is on screen (see the block comment above)."""
    path = args.get("path")
    target = (args.get("target") or ("viewer" if path else "td")).lower()
    if target == "viewer" and not path:
        return _wrap({"ok": False, "error": "target 'viewer' needs a path"})
    wide = target in ("td", "desktop", "screen") or target.startswith("monitor")
    if wide and not args.get("allow_other_apps"):
        # Verified 2026-11-23: with TouchDesigner not in front, a 'td' capture
        # was almost entirely OTHER applications -- including the text of the
        # user's other conversations. Opt-in only.
        return _wrap({"ok": False, "error_code": "consent_needed",
                      "error": "target %r captures whatever is on that part of the screen, "
                               "including other applications. Ask the user to bring "
                               "TouchDesigner to the front and agree, then call again with "
                               "allow_other_apps=true. Without a picture: ui_state says what "
                               "they are looking at; screenshot(path=...) or capture_viewport "
                               "shows an operator." % target})
    prep = _call_on_main(_grab_prepare, target, path)
    if not prep.get("ok"):
        return _wrap(prep)
    grab = prep["grab"]
    window = None
    try:
        prefix = prep.get("window_prefix")
        if prefix:
            start = time.time()
            while window is None and time.time() - start < VIEWER_WAIT_SECONDS:
                time.sleep(0.1)
                window = _call_on_main(_grab_select_window, grab, prefix)
            if window is None:
                return _wrap({"ok": False, "error": "no window titled %r appeared" % prefix})
            if path and TD_MCP_MONITOR:
                # Move the viewer onto the user's chosen screen BEFORE grabbing
                # it. `prefix` is the operator path, resolved on the main thread.
                _call_on_main(_place_now, prefix)
                time.sleep(0.1)
        start, seen = time.time(), 0
        while time.time() - start < VIEWER_WAIT_SECONDS and seen < 3:
            time.sleep(0.05)
            seen += 1 if _call_on_main(_viewer_has_content, grab) else 0
        res = _call_on_main(_do_capture_viewport, grab, args.get("detailLevel", "normal"))
    finally:
        _call_on_main(_viewer_destroy, grab)
        if path and not args.get("keep_open"):
            _call_on_main(lambda: _op(path).closeViewer())
    res = dict(res or {})
    res.update({"target": target, "captured_via": "screengrabTOP"})
    if window:
        res["window"] = window
    # Every target is a capture of a SCREEN REGION. The viewer is brought to
    # the front first, but menus and always-on-top windows still land on it:
    # verified 2026-11-23, a Windows taskbar context menu over the demo viewer.
    res["warning"] = ("screen capture: anything over this area is in the picture -- "
                      + ("menus or always-on-top windows can cover the viewer"
                         if target == "viewer" else "including other applications"))
    if (res.get("verdict") or {}).get("is_black"):
        res["hint"] = ("black capture: the window may be minimised or on a display driven "
                       "by another GPU")
    res["note"] = ("what is ON SCREEN, display modes included; for an operator's own "
                   "pixels use capture_viewport")
    return res


#: Tools that must span frames. They run on the HTTP thread and marshal each
#: step to the main thread themselves; called ON the main thread (a batch, the
#: Textport) they fall back to the single-frame handler.
_MULTI_FRAME_TOOLS = {"capture_viewport": _capture_any_family,
                      "observe": lambda a: _observe_across_frames(a),
                      "get_performance": lambda a: _perf_across_frames(a),
                      "screenshot": lambda a: _screenshot(a)}


def _capture_dir():
    import tempfile
    d = os.path.join(tempfile.gettempdir(), "td_mcp_captures")
    os.makedirs(d, exist_ok=True)
    return d


def _prune_captures(cap_dir, protect=None):
    try:
        keep = max(1, int(os.environ.get("TD_MCP_CAPTURE_KEEP", "30")))
    except ValueError:
        keep = 30
    protect_abs = os.path.abspath(protect) if protect else None
    try:
        files = []
        for fn in os.listdir(cap_dir):
            if fn.startswith("capture_") and fn.endswith(".png"):
                full = os.path.join(cap_dir, fn)
                if protect_abs and os.path.abspath(full) == protect_abs:
                    continue
                try:
                    files.append((os.path.getmtime(full), full))
                except OSError:
                    pass
        allowed_others = max(0, keep - (1 if protect_abs else 0))
        if len(files) > allowed_others:
            files.sort(key=lambda x: x[0])
            for _mt, old in files[:len(files) - allowed_others]:
                try:
                    os.remove(old)
                except OSError:
                    pass
    except OSError:
        pass


def _downscale_png_width(path, target_width):
    """Resize PNG in place preserving aspect ratio when wider than target_width."""
    try:
        tw = int(target_width)
    except (TypeError, ValueError):
        return None
    if tw <= 0:
        return None
    try:
        import cv2
    except Exception:  # noqa: BLE001
        return "cv2 not available; saved at full resolution"
    try:
        img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
        if img is None:
            return "could not read saved capture for downscaling"
        h, w = img.shape[:2]
        if w <= tw:
            return None
        th = max(1, int(round(h * (tw / float(w)))))
        resized = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        if not cv2.imwrite(path, resized):
            return "cv2 failed to write downscaled capture"
        return None
    except Exception as exc:  # noqa: BLE001
        return "downscale skipped: %s" % exc


def _do_capture_viewport(path, detail="normal", width=None):
    """Save a TOP/viewer to a unique PNG and compute a quality verdict."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    family = _family_of(node)
    if family and family != "TOP":
        # Reached on the main thread (inside `batch`, the in-TD agent, the
        # Textport), where frames cannot pass: the OP Viewer route needs them.
        # Saving the operator itself would write a .bchan/.tog, not a PNG.
        return {"ok": False, "error_code": "needs_frames",
                "error": "%s is a %s: capturing it needs a few frames, so call "
                         "capture_viewport directly, not inside batch" % (node.path, family)}
    _force_cook(node)
    cap_dir = _capture_dir()
    out = os.path.join(cap_dir, "capture_%s.png" % secrets.token_hex(6))
    try:
        node.save(out)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"capture failed: {e}"}
    note = _downscale_png_width(out, width) if width else None
    _prune_captures(cap_dir, protect=out)
    verdict = {"is_black": None, "is_flat": None}
    try:
        arr = node.numpyArray()
        import numpy as np
        flat = _pixels_0_255(np, arr.reshape(-1, arr.shape[-1])[:, :3])
        mean = float(flat.mean())
        std = float(flat.std())
        verdict = {"is_black": mean < 4.0, "is_flat": std < 1.5,
                   "mean": round(mean, 2), "std": round(std, 2)}
    except Exception:  # noqa: BLE001
        pass
    res = {"ok": True, "file": out, "verdict": verdict}
    if note:
        res["note"] = note
    if detail == "brief":
        return {"ok": True, "verdict": verdict}
    return res


_MOTION_GRID = 8


def _pixels_0_255(np, arr):
    """Pixel data on a 0..255 scale, whatever TouchDesigner handed back.

    ``TOP.numpyArray()`` returns floats in 0..1 for float TOPs -- and for the
    default 8-bit Noise TOP in the first live session, which came back with
    mean 0.46 and was judged ``is_black`` because the thresholds assumed
    0..255. Every healthy render was scoring -20 for "black". Integer arrays
    are already on that scale; float arrays whose maximum does not exceed 1
    are rescaled.
    """
    data = arr.astype(float)
    if np.issubdtype(arr.dtype, np.floating) and data.size and float(data.max()) <= 1.0:
        data = data * 255.0
    return data
#: Frames sampled by `observe` by default. Each costs one forced cook, so this
#: stays small: enough to tell motion from stillness, not a recording.
_MOTION_FRAMES = 3
_MOTION_MAX_FRAMES = 12


def _frame_signature(node):
    """An 8x8 mean-luminance fingerprint of the node's current output.

    Comparing whole frames is expensive and comparing scalar means is useless:
    a pattern that scrolls across the canvas holds its mean exactly constant
    while every pixel changes. A coarse spatial grid catches that cheaply.
    """
    try:
        import numpy as np
        arr = node.numpyArray()
    except Exception:  # noqa: BLE001
        return []
    try:
        rgb = _pixels_0_255(np, arr[..., :3])
        luma = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1]
                + 0.0722 * rgb[..., 2])
        h, w = luma.shape[0], luma.shape[1]
        if h < _MOTION_GRID or w < _MOTION_GRID:
            return [float(luma.mean())]
        ys = np.linspace(0, h, _MOTION_GRID + 1).astype(int)
        xs = np.linspace(0, w, _MOTION_GRID + 1).astype(int)
        return [round(float(luma[ys[r]:ys[r + 1], xs[c]:xs[c + 1]].mean()), 3)
                for r in range(_MOTION_GRID) for c in range(_MOTION_GRID)]
    except Exception:  # noqa: BLE001
        return []


def _do_observe(path, frames=_MOTION_FRAMES, detail="normal", strip=False):
    """Capture a still (or filmstrip with strip=True) *and* judge whether the render is moving.

    `capture_viewport` answers "is there a picture"; this answers "is anything
    happening". A feedback or audio-reactive network that renders a correct
    single frame and never changes is structurally valid, visually plausible
    and completely broken -- and no single-frame verdict can see it.

    Each frame costs one forced cook, so the frame count is capped: this is a
    motion check, not a recording.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    # Reached on the main thread (inside `batch`, the in-TD agent). All samples
    # here land in ONE frame: absTime does not advance and feedback does not
    # step, so a working animation reads as frozen (verified 2025.33230: max
    # tile delta 0.000 on a live feedback network). Say so instead of guessing;
    # `observe` called directly samples across real frames (_observe_across_frames).
    still = _do_capture_viewport(path, detail)
    verdict = dict(still.get("verdict") or {})
    verdict.update({"is_static": None,
                    "motion_caption": "motion needs frames to pass: call observe "
                                      "directly, not inside batch"})
    return {"ok": True, "path": node.path, "verdict": verdict,
            "motion": {"is_static": None, "frames": 0}, "file": still.get("file"),
            "strip": bool(strip),
            "note": "same-frame call: motion not judged"}


def perf_summary(snapshots, fps=60.0, limit=25):
    """Median per-operator cost over several per-frame snapshots. Pure.

    ``snapshots`` is a list of ``{path: (type, cpu_ms, gpu_ms)}``. A single
    reading is the LAST cook, and right after a build that includes one-off
    costs (first GPU allocation): verified 2025.33230, one snapshot of a fresh
    9-operator network read 167% of a frame while its steady state is ~2.4%.
    """
    frame_ms = 1000.0 / (fps or 60.0)
    per = {}
    for snap in snapshots:
        for path, (op_type, cpu, gpu) in snap.items():
            per.setdefault(path, [op_type, [], []])
            per[path][1].append(float(cpu or 0))
            per[path][2].append(float(gpu or 0))

    def median(xs):
        xs = sorted(xs)
        n = len(xs)
        return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0

    rows = []
    for path, (op_type, cpus, gpus) in per.items():
        cpu, gpu = median(cpus), median(gpus)
        peak = max(c + g for c, g in zip(cpus, gpus))
        rows.append({"path": path, "type": op_type, "cpu_ms": round(cpu, 4),
                     "gpu_ms": round(gpu, 4), "peak_ms": round(peak, 4),
                     "budget_pct": round(100.0 * (cpu + gpu) / frame_ms, 2)})
    rows.sort(key=lambda r: -(r["cpu_ms"] + r["gpu_ms"]))
    return {"ok": True, "fps": fps, "frame_budget_ms": round(frame_ms, 3), "units": "ms",
            "samples": len(snapshots), "statistic": "median per frame (peak = worst frame)",
            "count": len(rows),
            "live_total_budget_pct": round(sum(r["budget_pct"] for r in rows), 2),
            "hotspots": rows[:5], "cooks": rows[:int(limit or 25)]}


def _perf_sample(path, depth=None, include_system=False):
    """Main thread: cook ``path``'s network once (its leaves pull everything
    upstream) and read each operator's cook times for that frame."""
    is_root_scan = not path or str(path).strip() == "/"
    start = _op(path) if path else root  # noqa: F821
    if start is None:
        return None
    eff_depth = (min(4, MAX_DEPTH) if is_root_scan else 1) if depth is None else max(1, min(int(depth), MAX_DEPTH))
    if getattr(start, "isCOMP", False):
        try:
            nodes = start.findChildren(maxDepth=eff_depth)
        except Exception:  # noqa: BLE001
            nodes = list(getattr(start, "children", []))
    else:
        nodes = [start]
    if is_root_scan and not include_system:
        nodes = [c for c in nodes if not _is_system_path(getattr(c, "path", ""))]
    for node in nodes:
        if not _output_targets(node):
            _force_cook(node)
    return {n.path: (_op_type(n), getattr(n, "cpuCookTime", 0) or 0,
                     getattr(n, "gpuCookTime", 0) or 0) for n in nodes}


def _perf_across_frames(args):
    """HTTP thread: ``get_performance`` with ``samples`` > 1 -- one cook per real
    frame, median per operator. ``samples`` 1 (default) is the classic
    single-frame read with stale marking."""
    samples = max(1, min(int(args.get("samples") or 1), 60))
    if samples == 1:
        return _call_on_main(_run_tool, "get_performance", args)
    path, depth = args.get("path"), args.get("depth")
    include_system = bool(args.get("include_system", False))
    snapshots = []
    for _ in range(samples):
        snap = _call_on_main(_perf_sample, path, depth, include_system)
        if snap is None:
            return _wrap({"ok": False, "error": "not found: %s" % path})
        snapshots.append(snap)
        time.sleep(0.05)  # > one frame at 60 fps
    try:
        fps = float(_call_on_main(lambda: project.cookRate))  # noqa: F821
    except Exception:  # noqa: BLE001
        fps = 60.0
    out = perf_summary(snapshots, fps, args.get("limit", 25))
    out["note"] = ("each sample forced one cook of the network, so this is the "
                   "cost of cooking it every frame -- an upper bound for parts "
                   "that would not recook on their own")
    return out


def _observe_sample(path):
    """Main thread: one forced cook and an 8x8 luma signature of ``path``."""
    node = _op(path)
    if node is None:
        return None
    _force_cook(node)
    return _frame_signature(node)


def _observe_sample_frame(path, want_bgr=False):
    """Main thread: one forced cook, 8x8 luma signature, and optional BGR thumbnail."""
    node = _op(path)
    if node is None:
        return None
    _force_cook(node)
    sig = _frame_signature(node)
    thumb = None
    if want_bgr:
        try:
            import numpy as np
            arr = node.numpyArray()
            if arr is not None and arr.ndim == 3 and arr.shape[2] >= 3:
                rgb = _pixels_0_255(np, arr[..., :3])
                # TOP.numpyArray() is bottom-to-top in TD; flip vertically for display.
                bgr = np.ascontiguousarray(np.clip(rgb[::-1, :, ::-1], 0, 255).astype(np.uint8))
                thumb = bgr
        except Exception:  # noqa: BLE001
            thumb = None
    return {"sig": sig, "thumb": thumb}


def _save_filmstrip(thumbs):
    """Stitch BGR frames horizontally with frame labels into a PNG in td_mcp_captures."""
    valid = [(i, t) for i, t in enumerate(thumbs) if t is not None]
    if not valid:
        return None, "no frame pixels captured for filmstrip"
    try:
        import cv2
        import numpy as np
    except Exception:  # noqa: BLE001
        return None, "cv2/numpy not available for filmstrip"
    target_w = 240
    tiles = []
    # Normalize height across all tiles so hconcat never fails.
    first_h, first_w = valid[0][1].shape[:2]
    target_h = max(1, int(round(first_h * (target_w / float(max(1, first_w))))))
    for idx, img in valid:
        tile = cv2.resize(img, (target_w, target_h), interpolation=cv2.INTER_AREA)
        bar = np.zeros((22, target_w, 3), dtype=np.uint8)
        cv2.putText(bar, f"f{idx}", (6, 15), cv2.FONT_HERSHEY_SIMPLEX,
                    0.45, (235, 235, 235), 1, cv2.LINE_AA)
        tiles.append(cv2.vconcat([bar, tile]))
    strip_img = cv2.hconcat(tiles)
    cap_dir = _capture_dir()
    out = os.path.join(cap_dir, "observe_strip_%s.png" % secrets.token_hex(6))
    if not cv2.imwrite(out, strip_img):
        return None, "cv2 failed to write filmstrip"
    _prune_captures(cap_dir, protect=out)
    return out, None


def _observe_across_frames(args):
    """HTTP thread: sample ``frames`` signatures with a real frame between each.

    When ``strip=True``, stitches the sampled frames into a labelled filmstrip PNG.
    """
    path = args.get("path")
    detail = args.get("detailLevel", "normal")
    want_strip = bool(args.get("strip", False))
    count = max(2, _cap(args.get("frames", _MOTION_FRAMES), _MOTION_MAX_FRAMES))
    first = _call_on_main(_observe_sample_frame, path, want_strip)
    if first is None:
        return _wrap({"ok": False, "error": "not found: %s" % path})
    signatures = [first["sig"]] if first["sig"] else []
    thumbs = [first["thumb"]] if want_strip else []
    for _ in range(count - 1):
        time.sleep(0.05)  # > one frame at 60 fps: let the timeline advance
        sample = _call_on_main(_observe_sample_frame, path, want_strip)
        if sample:
            if sample["sig"]:
                signatures.append(sample["sig"])
            if want_strip:
                thumbs.append(sample["thumb"])
    motion = motion_verdict(signatures)
    still = _call_on_main(_do_capture_viewport, path, detail)
    verdict = dict(still.get("verdict") or {})
    verdict.update({"is_static": motion["is_static"], "motion_caption": motion["caption"]})
    out = {"ok": True, "path": path, "verdict": verdict, "motion": motion,
           "is_static": motion["is_static"]}
    strip_note = None
    if want_strip:
        strip_file, strip_note = _save_filmstrip(thumbs)
        if strip_file:
            out["file"] = strip_file
            out["strip"] = True
            out["strip_frames"] = sum(1 for t in thumbs if t is not None)
        elif still.get("file"):
            out["file"] = still["file"]
    elif still.get("file"):
        out["file"] = still["file"]
    if strip_note:
        out["note"] = strip_note
    elif not signatures:
        out["note"] = ("no pixel data available on this operator; motion "
                       "could not be judged")
    return out


def _do_map_network(path, depth=2):
    """Emit a Graphviz DOT graph of the network (nested github-mcp `map` tool).

    Shows node connections, positions and non-default param counts so an
    agent can reason about topology spatially. Rendered by `dot -Tpng/-Tsvg`."""
    start_node = _start_node(path)
    if start_node is None:
        return {"ok": False, "error": "not found"}
    nodes = []
    edges = []
    seen = set()

    def traverse(node, d):
        if node is None or d > depth or node.path in seen:
            return
        seen.add(node.path)
        ndef = (f'  "{node.path}" [label="{node.name}\\n{node.type}", '
                f'pos="{getattr(node, "nodeX", 0)},{getattr(node, "nodeY", 0)}!"];')
        nodes.append(ndef)
        for _o, dst, _i in _output_targets(node):
            edges.append(f'  "{node.path}" -> "{dst.path}";')
        try:
            for child in node.children:
                traverse(child, d + 1)
        except Exception:  # noqa: BLE001
            pass

    traverse(start_node, 1)
    dot = "digraph td_network {\n  rankdir=LR;\n  node [shape=box, style=rounded];\n"
    dot += "\n".join(nodes) + "\n" + "\n".join(edges) + "\n}\n"
    return {"ok": True, "format": "dot", "dot": dot, "node_count": len(nodes)}


def _do_get_resource(uri):
    """td:// resources: chop/<path>, node/<path>, errors/<path>, project."""
    m = re.match(r"td://([^/]+)/(.*)", uri or "")
    if not m:
        return {"ok": False, "error": "bad td:// uri"}
    kind, rest = m.group(1), m.group(2)
    # td://node/project1/x arrives without its leading slash; a relative path
    # would resolve against the bridge DAT and find nothing.
    if rest and not rest.startswith(("/", "*")):
        rest = "/" + rest
    if kind == "project":
        return _do_project_info()
    if kind == "errors":
        return _do_get_errors(rest)
    if kind == "chop":
        node = _op(rest)
        if node is None:
            return {"ok": False, "error": "not found"}
        return {"ok": True, "channels": [c.name for c in node.chans()]}
    if kind == "node":
        node = _op(rest)
        if node is None:
            return {"ok": False, "error": "not found"}
        return {"ok": True, "name": node.name, "type": node.type,
                "op_type": _op_type(node), "path": node.path,
                "children": len(node.children)}
    return {"ok": False, "error": f"unknown resource: {kind}"}


def _do_batch(ops):
    """Collapse N tool calls into one round-trip (benoitliard)."""
    if len(ops) > MAX_BATCH_SIZE:
        return {"ok": False,
                "error": f"batch too large: {len(ops)} > {MAX_BATCH_SIZE} "
                          "(TD_MCP_MAX_BATCH)"}
    results = []
    batch_id = "batch-%s" % secrets.token_hex(3)
    for call in ops:
        tool = call.get("tool")
        fn = _DISPATCH.get(tool)
        if fn is None:
            results.append({"tool": tool, "ok": False, "error": "unknown tool"})
            continue
        refused = (policy_refusal(tool, call.get("args", {}))
                   or path_argument_error(tool, call.get("args", {}))
                   or _guard_call(tool, call.get("args", {})))
        if refused is not None:
            results.append({"tool": tool, "result": _wrap(refused)})
            continue
        try:
            with _undo_block(tool):
                res = _journaled(tool, call.get("args", {}),
                                 lambda: fn(call.get("args", {})), parent=batch_id,
                                 undoes=call.get("undoes"))
            results.append({"tool": tool, "result": res})
            _follow(tool, call.get("args", {}), res)
        except Exception as e:  # noqa: BLE001
            results.append({"tool": tool, "ok": False, "error": str(e),
                          "recovery_hints": recovery_hints(str(e))})
    return {"ok": True, "batch": results}


def _do_describe():
    """Self-documenting tool manifest (8beeeaaat)."""
    return {"ok": True, "auth_required": True, "allow_exec": ALLOW_EXEC,
            "exec_mode": EXEC_MODE, "bridge_version": BRIDGE_VERSION,
            "protected_paths": PROTECTED, "tools": sorted(_DISPATCH.keys())}


# --- data readers (benoitliard) -------------------------------------------
def _do_read_chop(path, channel=None, samples=10, format="stats"):
    """Read a CHOP. Reduces per channel by default; raw values on request.

    ``format='stats'`` (default) returns min/max/mean/std per channel -- the
    answer to "what did this chain do to my data" in four numbers instead of
    `samples` of them. ``format='values'`` restores the old raw slice for the
    cases that genuinely need sample-level detail.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    try:
        # CHOP_Class: chans() / chan() are methods, not attributes. Reading
        # `node.chans` gives a bound method, and iterating that is the
        # "'builtin_function_or_method' object is not iterable" the first live
        # session returned. chan() answers None for a name it does not have.
        chans = list(node.chans()) if channel is None else [node.chan(channel)]
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"unknown channel {channel!r}: {e}"}
    if channel is not None and (not chans or chans[0] is None):
        return {"ok": False, "error": f"unknown channel {channel!r}"}
    num_samples = getattr(node, "numSamples", None)
    if format == "values":
        samples = _cap(samples, MAX_SAMPLES)
        out = {}
        for c in chans:
            out[c.name] = [round(float(v), 4) for v in c.vals[:samples]]
        return {"ok": True, "format": "values", "numSamples": num_samples,
                "channels": out}
    stats = {c.name: summarize_series(c.vals) for c in chans}
    return {"ok": True, "format": "stats", "numSamples": num_samples,
            "numChannels": len(chans), "channels": stats}


def _do_diff_chop(path, other_path, channel=None):
    """Compare two CHOPs channel by channel.

    The read an agent actually wants after inserting a filter: not "what are
    the values" but "what changed". Channels present on only one side are
    reported rather than silently dropped.
    """
    a = _do_read_chop(path, channel, format="stats")
    if not a.get("ok"):
        return a
    b = _do_read_chop(other_path, channel, format="stats")
    if not b.get("ok"):
        return b
    ca, cb = a["channels"], b["channels"]
    deltas = {}
    for name in sorted(set(ca) & set(cb)):
        deltas[name] = {
            k: (None if ca[name][k] is None or cb[name][k] is None
                else round(cb[name][k] - ca[name][k], 4))
            for k in ("min", "max", "mean", "std")}
    return {"ok": True, "from": path, "to": other_path, "deltas": deltas,
            "only_in_from": sorted(set(ca) - set(cb)),
            "only_in_to": sorted(set(cb) - set(ca))}


def _pop_attributes(node):
    """POP attribute metadata, by class.

    The API is ``pointAttributes`` / ``primAttributes`` / ``vertAttributes``:
    **properties**, each an iterable ``Attributes`` collection whose members
    carry ``name`` / ``size`` / ``type`` / ``vals``. There is no
    ``attributes()`` method -- the bridge called one, so `read_pop` reported
    `attributes: {}` for a sphere with 252 points and two attributes.
    """
    out = {}
    for cls, holder in (("point", "pointAttributes"),
                        ("prim", "primAttributes"),
                        ("vert", "vertAttributes")):
        collection = getattr(node, holder, None)
        if collection is None:
            continue
        entries = {}
        try:
            for attr in collection:
                entries[str(attr.name)] = {
                    "size": _int_of(attr, "size", 1),
                    "type": str(getattr(attr, "type", "")),
                    "isArray": bool(getattr(attr, "isArray", False)),
                    "arraySize": _int_of(attr, "arraySize", 0),
                }
        except Exception:  # noqa: BLE001
            continue
        if entries:
            out[cls] = entries
    return out


def _pop_values(node, name):
    """Values for one POP attribute. ``Attribute.vals`` first, ``points()``
    as the fallback for older builds."""
    for cls in ("pointAttributes", "primAttributes", "vertAttributes"):
        collection = getattr(node, cls, None)
        if collection is None:
            continue
        try:
            for attr in collection:
                if str(attr.name) == name:
                    vals = getattr(attr, "vals", None)
                    if vals is not None:
                        return list(vals)
        except Exception:  # noqa: BLE001
            pass
    return list(node.points(name))


def _do_read_pop(path, attribute=None, format="stats", max_points=None):
    """Read a POP: attribute metadata always, values only when affordable.

    ``POP.points(attr, start, count)`` accepts both slicing arguments and
    **ignores them** -- TouchDesigner returns the whole attribute either way,
    and Embody measured a 4,096-point "slice" off a 160k POP as *slower*
    (80ms) than reading all of it. So there is no cheap partial read to fall
    back on: either the point count is small enough to read whole, or the
    values are not read at all. Metadata costs ~0.02ms at any point count.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    # `numPoints` is a property and `numPrims` a bound method on the same
    # object -- TD is not consistent here, so read both tolerantly.
    # GPU-only POPs in TD 2025.32460+ report -1 when count is unknown on CPU.
    num_points = _int_of(node, "numPoints")
    num_prims = _int_of(node, "numPrims")
    attrs = _pop_attributes(node)
    out = {"ok": True, "path": node.path,
           "numPoints": None if (num_points is not None and num_points < 0) else num_points,
           "numPrims": None if (num_prims is not None and num_prims < 0) else num_prims,
           "attributes": attrs}
    notes = []
    if num_points is not None and num_points < 0:
        out["numPoints_unknown"] = True
        notes.append("numPoints reported -1 (GPU-only count not synced to CPU)")
    if num_prims is not None and num_prims < 0:
        out["numPrims_unknown"] = True
        notes.append("numPrims reported -1 (GPU-only count not synced to CPU)")
    if not attrs:
        notes.append("no point/prim/vertex attributes -- is this a POP? "
                     "(TOPs, CHOPs and SOPs have none)")
    if notes:
        out["note"] = "; ".join(notes)
    if format == "meta":
        return out
    if num_points is not None and num_points < 0:
        out["values_skipped"] = "numPoints is unknown (-1); cannot safely read back GPU-only POP attributes"
        return out

    ceiling = _cap(max_points if max_points is not None else MAX_SAMPLES,
                   MAX_SAMPLES)
    if num_points > ceiling:
        out["values_skipped"] = (
            f"{num_points} points exceeds the {ceiling}-point readback ceiling; "
            f"POP.points() cannot slice, so a partial read is not available. "
            f"Raise max_points deliberately if the stall is acceptable.")
        return out

    names = ([attribute] if attribute
             else [n for cls in attrs.values() for n in cls])
    values = {}
    for name in names:
        try:
            raw = _pop_values(node, name)
        except Exception as e:  # noqa: BLE001
            values[name] = {"error": str(e)}
            continue
        if format == "values":
            values[name] = [_json_safe(v) for v in raw]
        else:
            # A vector attribute (P, N, Cd) summarises per component.
            if raw and isinstance(raw[0], (list, tuple)):
                width = len(raw[0])
                values[name] = [summarize_series([r[i] for r in raw])
                                for i in range(width)]
            else:
                values[name] = summarize_series(raw)
    out["format"] = format
    out["values"] = values
    return out


def _do_read_top(path, detail="brief"):
    """Read a TOP's pixel dimensions (and aspect ratio when detail != 'brief')."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    info = {"ok": True, "width": getattr(node, "width", None),
            "height": getattr(node, "height", None)}
    if detail != "brief":
        try:
            info["aspect"] = getattr(node, "aspect", None)
        except Exception:  # noqa: BLE001
            pass
    return info


def _do_read_dat(path, rows=10, format="stats", start_line=1, end_line=None):
    """Read a Table DAT (stats or rows) or Text DAT (line-numbered text slice + sha256).

    ``format='stats'`` (default for tables) returns per-column stats plus edge rows.
    ``format='rows'`` returns the first ``rows`` table rows verbatim.
    ``format='text'`` (auto-selected for non-table Text DATs) returns UTF-8
    ``sha256``, ``total_lines``, and a 1-based inclusive ``[start_line, end_line]`` slice.
    """
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    num_rows = int(getattr(node, "numRows", 0) or 0)
    num_cols = int(getattr(node, "numCols", 0) or 0)
    is_table = getattr(node, "isTable", None)
    raw_text = getattr(node, "text", None)
    if format == "text" or is_table is False or (
            format != "rows" and num_rows == 0 and num_cols == 0 and isinstance(raw_text, str) and raw_text):
        text = raw_text if isinstance(raw_text, str) else (
            raw_text.decode("utf-8", errors="replace") if isinstance(raw_text, (bytes, bytearray)) else "")
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        all_lines = text.splitlines()
        total = len(all_lines)
        s_line = max(1, int(start_line or 1))
        if end_line is None:
            e_line = min(total, s_line + MAX_ROWS - 1) if total else 0
        else:
            e_line = min(total, max(s_line - 1, int(end_line)))
        sliced = all_lines[s_line - 1:e_line] if total and s_line <= total and e_line >= s_line else []
        truncated = e_line < total
        out = {
            "ok": True, "path": node.path, "format": "text",
            "total_lines": total, "start_line": s_line if sliced else 0,
            "end_line": e_line if sliced else 0,
            "bytes": len(text.encode("utf-8")), "sha256": sha,
            "text": "\n".join(sliced),
            "lines": [{"line": s_line + i, "text": ln} for i, ln in enumerate(sliced)],
        }
        if truncated:
            out["truncated"] = True
        return out
    if format == "rows":
        rows = _cap(rows, MAX_ROWS)
        data = [[node[r, c].val for c in range(num_cols)]
                for r in range(min(rows, num_rows))]
        return {"ok": True, "format": "rows", "numRows": num_rows,
                "numCols": num_cols, "rows": data}

    capped = _cap(num_rows, MAX_ROWS)
    table = [[node[r, c].val for c in range(num_cols)] for r in range(capped)]
    # A table whose first row is non-numeric while the rest are numeric is a
    # header; summarising it into the column stats would poison every one.
    header, body = None, table
    if table and num_cols and any(
            summarize_series([table[0][c]])["count"] == 0
            for c in range(num_cols)):
        header, body = table[0], table[1:]
    columns = {}
    for c in range(num_cols):
        name = str(header[c]) if header else f"col{c}"
        columns[name] = summarize_column([row[c] for row in body])
    edges = edge_rows(table)
    return {"ok": True, "format": "stats", "numRows": num_rows,
            "numCols": num_cols, "header": header, "columns": columns,
            "rows": edges["rows"], "elided": edges["elided"]}


def _glsl_errors_for_dat(node):
    """Collect compile errors from sibling GLSL operators referencing ``node``."""
    errs = []
    parent = getattr(node, "parent", lambda: None)()
    if parent is None:
        return errs
    names = {node.name, node.path}
    for sib in (getattr(parent, "children", None) or []):
        op_type = _op_type(sib)
        if op_type not in ("glslTOP", "glslmultiTOP", "glslMAT", "glslPOP"):
            continue
        par_obj = getattr(sib, "par", None)
        if par_obj is None:
            continue
        matched = False
        for pname in ("pixeldat", "vertexdat", "computedat", "geometrydat"):
            p = getattr(par_obj, pname, None)
            if p is None:
                continue
            try:
                val = p.eval()
            except Exception:  # noqa: BLE001
                val = getattr(p, "val", "")
            ref = getattr(val, "path", None) or getattr(val, "name", None) or str(val or "")
            if ref in names:
                matched = True
                break
        if not matched:
            continue
        cr = getattr(sib, "compileResult", None) or ""
        node_err = ""
        try:
            er = sib.errors(recurse=False)
            node_err = er if isinstance(er, str) else "\n".join(str(x) for x in (er or []))
        except Exception:  # noqa: BLE001
            pass
        cr_low = cr.lower() if isinstance(cr, str) else ""
        has_compile_issue = any(tok in cr_low for tok in ("error", "failed", "warning"))
        if node_err or has_compile_issue:
            errs.append({
                "op": sib.path,
                "errors": node_err.strip() if isinstance(node_err, str) else str(node_err),
                "compile_result": cr.strip() if isinstance(cr, str) else "",
            })
    return errs


def _register_dat_undo(node_path, old_text, new_text):
    """Register a ui.undo callback because TD does not record DAT text writes natively."""
    try:
        undo_obj = getattr(ui, "undo", None)  # noqa: F821 - TD global
        add_cb = getattr(undo_obj, "addCallback", None)
        if not callable(add_cb):
            return False

        def _cb(isUndo, info):
            target = _op(info["path"])
            if target is not None:
                target.text = info["old"] if isUndo else info["new"]

        add_cb(_cb, {"path": node_path, "old": old_text, "new": new_text})
        return True
    except Exception:  # noqa: BLE001
        return False


def _do_set_dat_text(path, text="", expected_sha256=None, mode="replace", find=None, replace=None,
                     start_line=None, end_line=None):
    """Set, append, patch, or replace line range of a DAT's text with CAS, undo callback, and GLSL checks."""
    if not ALLOW_EXEC:
        return code_route_denied("set_dat_text", ["DAT text"])
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    current = getattr(node, "text", "") or ""
    if not isinstance(current, str):
        current = current.decode("utf-8", errors="replace")
    if expected_sha256:
        actual = hashlib.sha256(current.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(actual, str(expected_sha256).lower()):
            return {"ok": False,
                    "error": "DAT text changed since the expected_sha256 was "
                             "computed; re-read and retry",
                    "expected_sha256": str(expected_sha256).lower(),
                    "actual_sha256": actual}
    eol = "\r\n" if "\r\n" in current else "\n"
    mode_norm = str(mode or "replace").strip().lower()
    if mode_norm == "replace":
        new_text = text
    elif mode_norm == "append":
        add_s = text if isinstance(text, str) else str(text)
        if eol == "\r\n":
            add_s = add_s.replace("\r\n", "\n").replace("\n", "\r\n")
        new_text = current + add_s
    elif mode_norm == "patch":
        if not find:
            return {"ok": False, "error": "mode='patch' requires non-empty 'find'"}
        if replace is None:
            return {"ok": False, "error": "mode='patch' requires 'replace'"}
        f_s, r_s = find, replace
        if eol == "\r\n":
            f_s = f_s.replace("\r\n", "\n").replace("\n", "\r\n")
            r_s = r_s.replace("\r\n", "\n").replace("\n", "\r\n")
        if f_s not in current:
            return {"ok": False, "error": f"patch target not found in {node.path}: {find!r}"}
        new_text = current.replace(f_s, r_s)
    elif mode_norm == "lines":
        if start_line is None:
            return {"ok": False, "error": "mode='lines' requires 'start_line' (1-based)"}
        s_ln = int(start_line)
        e_ln = s_ln if end_line is None else int(end_line)
        lines = current.splitlines()
        if s_ln < 1 or e_ln < s_ln or s_ln > len(lines) + 1:
            return {"ok": False,
                    "error": f"invalid line range {s_ln}..{e_ln} for {len(lines)} line(s)"}
        rep_s = text if isinstance(text, str) else str(text)
        rep_lines = rep_s.replace("\r\n", "\n").split("\n") if rep_s != "" else []
        trailing_eol = current.endswith(("\n", "\r\n"))
        lines[s_ln - 1:min(e_ln, len(lines))] = rep_lines
        new_text = eol.join(lines) + (eol if trailing_eol and lines else "")
    else:
        return {"ok": False, "error": f"unknown mode {mode!r}; use replace, append, patch, or lines"}
    encoded = new_text.encode("utf-8") if isinstance(new_text, str) else new_text
    if len(encoded) > MAX_DAT_BYTES:
        return {"ok": False,
                "error": f"DAT text too large: {len(encoded)} > {MAX_DAT_BYTES} bytes "
                          "(TD_MCP_MAX_DAT_BYTES)"}
    warning = threading_warning(new_text if isinstance(new_text, str) else "",
                                "set_dat_text %s" % (path,))
    try:
        node.text = new_text
        # Hash what TouchDesigner STORES, not what was sent. A table DAT
        # re-normalises its text (tab-delimited columns, newline-delimited
        # rows), so a sha of the input never matched on the next CAS write.
        stored = getattr(node, "text", new_text)
        stored_bytes = stored.encode("utf-8") if isinstance(stored, str) else stored
        new_sha = hashlib.sha256(stored_bytes).hexdigest()
        _register_dat_undo(node.path, current, stored if isinstance(stored, str) else new_text)
        out = {"ok": True, "path": node.path, "mode": mode_norm, "sha256": new_sha,
               "normalized": stored_bytes != encoded}
        if warning:
            out["warning"] = warning
        shader_errors = _glsl_errors_for_dat(node)
        if shader_errors:
            out["shader_errors"] = shader_errors
        return out
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


# --- Annotations (comments, network boxes) ---------------------------------
# Verified on 2025.33230. An annotation is an annotateCOMP (a clone of
# op.TDAnnotate's master). The ones made in the UI carry `utility = True`,
# and a utility operator is invisible to almost everything: `op(path)` returns
# None, `parent.op(name)`, `ops('*')`, `children` and `findChildren()` all skip
# it. Only `findChildren(includeUtility=True)` returns it. So no other tool
# here can see, edit or delete one. `create('annotateCOMP', name)` also
# ignores the name (it comes back as annotate1).
_ANNOTATE_MODES = ("annotate", "comment", "networkbox")
_ANNOTATE_MARGIN = 40
_ANNOTATE_TITLE = 60


def _annotations_in(parent):
    """Every annotation directly inside ``parent``, utility ones included."""
    try:
        found = parent.findChildren(depth=1, includeUtility=True)
    except Exception:  # noqa: BLE001 - a build/double without includeUtility
        try:
            found = list(parent.children)
        except Exception:  # noqa: BLE001
            return []
    return [c for c in found if _op_type(c) == "annotateCOMP"]


def _find_annotation(path):
    """An annotation by path -- found by listing its network, because op()
    cannot return a utility operator."""
    resolved = _resolve_path(path) if isinstance(path, str) else ""
    if not resolved or any(ch in resolved for ch in _PATH_WILDCARDS):
        return None
    parent_path, _, name = resolved.rstrip("/").rpartition("/")
    parent = op(parent_path or "/")  # noqa: F821 - TD global
    if parent is None:
        return None
    for found in _annotations_in(parent):
        if found.name == name:
            return found
    return None


def _annotation_view(node):
    out = {"path": node.path, "name": node.name, "utility": bool(getattr(node, "utility", False)),
           "rect": [getattr(node, "nodeX", 0), getattr(node, "nodeY", 0),
                    getattr(node, "nodeWidth", 0), getattr(node, "nodeHeight", 0)]}
    for key, par_name in (("mode", "Mode"), ("title", "Titletext"), ("body", "Bodytext")):
        par = getattr(node.par, par_name, None)
        if par is not None:
            try:
                out[key] = _json_safe(par.eval())
            except Exception:  # noqa: BLE001
                pass
    try:
        out["encloses"] = sorted(o.name for o in node.enclosedOPs)
    except Exception:  # noqa: BLE001
        pass
    return out


def annotation_rect(boxes, margin=_ANNOTATE_MARGIN, title=_ANNOTATE_TITLE):
    """The rectangle that frames ``boxes`` (``[(x, y, w, h), ...]``, y up) with
    room for a title bar above. Pure. Returns ``(x, y, w, h)``."""
    if not boxes:
        return None
    x0 = min(b[0] for b in boxes) - margin
    y0 = min(b[1] for b in boxes) - margin
    x1 = max(b[0] + b[2] for b in boxes) + margin
    y1 = max(b[1] + b[3] for b in boxes) + margin + title
    return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


def _apply_annotation(node, mode=None, title=None, body=None, rect=None, color=None):
    notes = {}
    if mode is not None:
        token = str(mode).strip().lower().replace(" ", "")
        if token not in _ANNOTATE_MODES:
            return {"ok": False, "error": "mode must be one of %s" % ", ".join(_ANNOTATE_MODES)}
        node.par.Mode = token
    if title is not None:
        node.par.Titletext = str(title)
    if body is not None:
        node.par.Bodytext = str(body)
    if color is not None:
        try:
            r, g, b = (float(c) for c in list(color)[:3])
            node.par.Backcolorr, node.par.Backcolorg, node.par.Backcolorb = r, g, b
        except Exception as exc:  # noqa: BLE001
            notes["color"] = "ignored: %s" % exc
    if rect is not None:
        try:
            x, y, w, h = (int(v) for v in list(rect)[:4])
            node.nodeX, node.nodeY = x, y
            node.nodeWidth, node.nodeHeight = max(40, w), max(40, h)
        except Exception as exc:  # noqa: BLE001
            notes["rect"] = "ignored: %s" % exc
    return notes


def _do_annotate(action="list", path=None, mode=None, title=None, body=None,
                 around=None, rect=None, color=None, name=None):
    """List, create, update or delete network annotations (comments, network boxes).

    ``list``: ``path`` is a network. ``create``: ``path`` is the network;
    ``around`` (operator names in it) frames those operators, or pass
    ``rect=[x, y, w, h]``. ``update`` / ``delete``: ``path`` is the annotation.
    ``mode``: annotate (title + body) | comment (body only) | networkbox.
    """
    action = str(action or "list").strip().lower()
    if action == "list":
        parent = _op(path) if path else _current_parent()
        if parent is None or not getattr(parent, "isCOMP", False):
            return {"ok": False, "error": "not a network (COMP): %s" % path}
        found = [_annotation_view(a) for a in _annotations_in(parent)]
        return {"ok": True, "network": parent.path, "count": len(found), "annotations": found}
    if action == "create":
        parent = _op(path) if path else _current_parent()
        if parent is None or not getattr(parent, "isCOMP", False):
            return {"ok": False, "error": "not a network (COMP): %s" % path}
        missing, boxes = [], []
        for ref in ([around] if isinstance(around, str) else list(around or [])):
            target = parent.op(str(ref).rsplit("/", 1)[-1])
            if target is None:
                missing.append(str(ref))
            else:
                boxes.append((target.nodeX, target.nodeY, target.nodeWidth, target.nodeHeight))
        if missing:
            return {"ok": False, "error": "`around` names operators that are not in %s: %s"
                                          % (parent.path, ", ".join(missing))}
        node = parent.create("annotateCOMP")
        if name:
            try:
                node.name = name
            except Exception:  # noqa: BLE001 - keeps the generated name
                pass
        notes = _apply_annotation(node, mode or "annotate", title, body,
                                  rect if rect is not None else annotation_rect(boxes), color)
        if isinstance(notes, dict) and notes.get("ok") is False:
            node.destroy()
            return notes
        try:
            node.utility = True  # as the editor makes them: out of ops()/children
        except Exception:  # noqa: BLE001
            pass
        out = {"ok": True, "annotation": _annotation_view(node)}
        if notes:
            out["notes"] = notes
        return out
    if action in ("update", "delete"):
        node = _find_annotation(path)
        if node is None:
            return {"ok": False, "error": "no annotation at %s" % path,
                    "hint": "annotate(action='list', path=<its network>) shows their paths"}
        if action == "delete":
            where = node.path
            node.destroy()
            return {"ok": True, "deleted": where}
        notes = _apply_annotation(node, mode, title, body, rect, color)
        if isinstance(notes, dict) and notes.get("ok") is False:
            return notes
        if name and name != node.name:
            node.name = name
        out = {"ok": True, "annotation": _annotation_view(node)}
        if notes:
            out["notes"] = notes
        return out
    return {"ok": False, "error": "action must be list, create, update or delete"}


# --- Health: what TouchDesigner does not report ----------------------------
# `get_errors` covers what TouchDesigner calls an error. A network can be
# broken in ways it never calls one: an expression that raises until the next
# cook, a bypassed operator, a COMP with cooking switched off, a branch nothing
# pulls, a timeline that is not running. One call collects those. The idea of
# a "what it stays quiet about" report is grigabyte/td-atlas's `td_health`;
# each finding here was reproduced on 2025.33230 before it was written.
HEALTH_MAX_OPS = int(os.environ.get("TD_MCP_HEALTH_MAX_OPS", "2000"))
HEALTH_SCAN_MS = float(os.environ.get("TD_MCP_HEALTH_SCAN_MS", "400"))
_HEALTH_PATHS = 8
_DIAG_PATH = re.compile(r"\((/[^()\s]*)\)\s*$")
_DATAFLOW = ("TOP", "CHOP", "SOP", "POP", "MAT")


def _finding(severity, kind, message, paths=None, **extra):
    paths = list(paths or [])
    out = {"severity": severity, "kind": kind, "message": message, "count": len(paths)}
    if paths:
        out["paths"] = paths[:_HEALTH_PATHS]
        if len(paths) > _HEALTH_PATHS:
            out["more"] = len(paths) - _HEALTH_PATHS
    out.update(extra)
    return out


def health_report(raw):
    """Findings from one health sample. Pure.

    ``raw``: ``{"fps_target", "seconds", "frames_advanced", "playing",
    "realtime", "partial", "errors": {path: [msg]}, "warnings": {path: [msg]},
    "ops": [{"path", "family", "cooks_before", "cooks_after", "cook_ms",
    "bypass", "cooking_off", "dead_expressions": [par], "dead_binds": [par],
    "failed_extensions": [n]}]}``.
    """
    findings = []
    fps_target = float(raw.get("fps_target") or 60.0)
    seconds = float(raw.get("seconds") or 0.0)
    advanced = raw.get("frames_advanced")
    playing = raw.get("playing")
    ops = raw.get("ops") or []
    measured = (advanced / seconds) if (advanced is not None and seconds > 0) else None
    judged = True  # can "did it cook" be told from this sample?
    if playing is False:
        judged = False
        findings.append(_finding(
            "note", "paused", "the timeline is paused: nothing time-driven advances, and "
            "whether an operator is being cooked cannot be told from this sample"))
    elif measured is not None and advanced < max(2, 0.25 * fps_target * seconds):
        judged = False
        findings.append(_finding(
            "warning", "stalled", "only %d frame(s) passed in %.2f s at a %g fps target: "
            "TouchDesigner is not drawing (minimised, or in the background). There is no "
            "evidence either way about cooking or cost until it runs"
            % (advanced, seconds, fps_target), measured_fps=round(measured, 1)))
    elif measured is not None and measured < 0.6 * fps_target:
        findings.append(_finding(
            "warning", "slow", "running at %.0f of %g fps" % (measured, fps_target),
            measured_fps=round(measured, 1)))
    if raw.get("realtime") is False:
        findings.append(_finding(
            "note", "not-realtime", "Realtime is off: every frame is cooked however long it "
            "takes, so the frame rate says nothing about cost"))

    errors = raw.get("errors") or {}
    if errors:
        first = next(iter(errors.values()))[0]
        findings.append(_finding(
            "error", "errors", "%d operator(s) report an error; first: %s"
            % (len(errors), first.strip().splitlines()[0][:200]), sorted(errors)))
    dead = sorted(o["path"] for o in ops if o.get("dead_expressions"))
    if dead:
        detail = {o["path"]: o["dead_expressions"][:6] for o in ops if o.get("dead_expressions")}
        findings.append(_finding(
            "error", "dead-expression", "%d operator(s) hold a parameter expression that "
            "raises. Until the operator next cooks errors() stays empty, so get_errors can "
            "call it clean" % len(dead), dead,
            parameters={k: detail[k] for k in list(detail)[:_HEALTH_PATHS]}))
    binds = sorted(o["path"] for o in ops if o.get("dead_binds"))
    if binds:
        findings.append(_finding(
            "warning", "dead-bind", "%d operator(s) have a parameter bound to something that "
            "does not exist; it reads its last value and reports no error" % len(binds), binds))
    failed = sorted(o["path"] for o in ops if o.get("failed_extensions"))
    if failed:
        findings.append(_finding(
            "error", "extension-failed", "%d COMP(s) have an extension that did not "
            "initialise (the object is None); every call into it fails later as a plain "
            "AttributeError. scriptErrors on the COMP has the reason" % len(failed), failed))
    off = sorted(o["path"] for o in ops if o.get("cooking_off"))
    if off:
        findings.append(_finding(
            "warning", "cooking-off", "%d COMP(s) have cooking switched off: nothing inside "
            "them runs, and nothing reports it" % len(off), off))
    bypassed = sorted(o["path"] for o in ops if o.get("bypass"))
    if bypassed:
        findings.append(_finding(
            "note", "bypassed", "%d operator(s) are bypassed: each passes its first input "
            "through unchanged" % len(bypassed), bypassed))
    warnings = raw.get("warnings") or {}
    if warnings:
        first = next(iter(warnings.values()))[0]
        findings.append(_finding(
            "warning", "warnings", "%d operator(s) carry a warning; first: %s"
            % (len(warnings), first.strip().splitlines()[0][:200]), sorted(warnings)))

    cooked = [o for o in ops if o.get("cooks_after", 0) != o.get("cooks_before", 0)]
    if judged:
        never = sorted(o["path"] for o in ops if o.get("family") in _DATAFLOW
                       and not o.get("cooks_after") and not o.get("bypass"))
        if never:
            findings.append(_finding(
                "warning", "never-cooked", "%d operator(s) have never cooked: nothing asks "
                "for their output (no viewer, no display flag, nothing downstream that is "
                "itself pulled). Wire them into what is shown, or turn a viewer on"
                % len(never), never))
        idle = sorted(o["path"] for o in ops if o.get("family") in _DATAFLOW
                      and o.get("cooks_after") and o.get("cooks_after") == o.get("cooks_before")
                      and not o.get("bypass"))
        if idle:
            findings.append(_finding(
                "note", "idle", "%d operator(s) have cooked before but did not cook during the "
                "check. Normal when nothing they depend on changes; for a network that should "
                "animate it means nothing is pulling it -- no viewer, no display flag, no output "
                "reading it" % len(idle), idle))
        frame_ms = 1000.0 / fps_target
        heavy = sorted((o for o in cooked if float(o.get("cook_ms") or 0) > 0.5 * frame_ms),
                       key=lambda o: -float(o.get("cook_ms") or 0))
        if heavy:
            findings.append(_finding(
                "warning", "expensive", "%d operator(s) cooked during the check and each "
                "took more than half a frame (%.1f ms)" % (len(heavy), 0.5 * frame_ms),
                ["%s (%.1f ms)" % (o["path"], float(o["cook_ms"])) for o in heavy]))
    if raw.get("partial"):
        findings.append(_finding(
            "note", "partial", "the scan stopped at its time or size budget (%s); narrow "
            "`path` for a complete answer" % raw["partial"]))
    order = {"error": 0, "warning": 1, "note": 2}
    findings.sort(key=lambda f: order.get(f["severity"], 3))
    counts = {k: sum(1 for f in findings if f["severity"] == k) for k in order}
    summary = "%d operator(s) checked" % len(ops)
    if judged and ops:
        summary += ", %d cooked during the check" % len(cooked)
    if measured is not None and judged:
        summary += ", %.0f/%g fps" % (measured, fps_target)
    return {"ok": True, "summary": summary, "counts": counts,
            "clean": counts["error"] == 0 and counts["warning"] == 0,
            "findings": findings}


def _health_scope(path):
    """``(start, operators)`` for a health check, or ``(None, error)``."""
    if path:
        start = _op(path)
        if start is None:
            return None, "not found: %s" % path
    else:
        start = op("/project1")  # noqa: F821 - TD global
        if start is None:
            start = root  # noqa: F821
    if getattr(start, "isCOMP", False):
        try:
            nodes = list(start.findChildren())
        except Exception:  # noqa: BLE001
            nodes = list(getattr(start, "children", []))
    else:
        nodes = [start]
    home = _bridge_home()
    nodes = [n for n in nodes if not _inside_bridge(n.path, home)]
    return start, nodes


def _health_first(path):
    """Main thread, cheap: the clock and every operator's cook count."""
    start, nodes = _health_scope(path)
    if start is None:
        return {"error": nodes}
    return {"t": time.time(), "frame": _now_abs_frame(),
            "cooks": {n.path: int(getattr(n, "totalCooks", 0) or 0)
                      for n in nodes[:HEALTH_MAX_OPS]}}


def _diagnostics_by_path(start, method):
    """``{operator path: [messages]}`` from one recursive diagnostic read."""
    out = {}
    for message in _diag_call(start, method, True):
        match = _DIAG_PATH.search(message.strip())
        out.setdefault(match.group(1) if match else start.path, []).append(message)
    return out


#: Cook-time context expressions (selectDAT rowexpr/colexpr, evalDAT, pointSOP,
#: expressionCHOP) reference ``me.<attr>`` members that only exist while the
#: operator is cooking a cell, sample, or point. Calling ``par.eval()`` outside
#: a cook raises AttributeError even on TouchDesigner's own defaults
#: (selectDAT ``colexpr = re.match('.*',me.inputCell.val) != None``).
_COOK_CONTEXT_ATTRS = frozenset((
    "inputCell", "inputRow", "inputCol", "inputVal", "inputIndex",
    "inputPoint", "inputPrim", "inputColor", "inputNormal", "inputTexture",
    "inputWeight", "chanIndex", "sampleIndex", "curPoint", "curSample",
    "curPrim", "curVert",
))
_COOK_CONTEXT_EXPR_RE = re.compile(
    r"\bme\.(?:" + "|".join(sorted(_COOK_CONTEXT_ATTRS)) + r"|var)\b"
)
_EXT_SEQ_RE = re.compile(r"ext(\d+)object\Z")
_EXT_LEGACY_RE = re.compile(r"extension([1-4])\Z")


def _health_second(path, first):
    """Main thread: the second sample and the static scan, as raw material
    for :func:`health_report`."""
    start, nodes = _health_scope(path)
    if start is None:
        return {"error": nodes}
    partial = None
    if len(nodes) > HEALTH_MAX_OPS:
        partial = "%d of %d operators" % (HEALTH_MAX_OPS, len(nodes))
        nodes = nodes[:HEALTH_MAX_OPS]
    now_frame = _now_abs_frame()
    seconds = max(0.0, time.time() - first["t"])
    try:
        playing = bool(root.time.play)  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        playing = None
    try:
        fps_target, realtime = float(project.cookRate), bool(project.realTime)  # noqa: F821
    except Exception:  # noqa: BLE001
        fps_target, realtime = 60.0, None
    errors = _diagnostics_by_path(start, "errors")
    for path_, messages in _diagnostics_by_path(start, "scriptErrors").items():
        errors.setdefault(path_, []).extend(messages)
    warnings = _diagnostics_by_path(start, "warnings")
    deadline = time.perf_counter() + HEALTH_SCAN_MS / 1000.0
    ops, scanned = [], 0
    for node in nodes:
        row = {"path": node.path, "family": _family_of(node),
               "cooks_before": first["cooks"].get(node.path, 0),
               "cooks_after": int(getattr(node, "totalCooks", 0) or 0),
               "cook_ms": float(getattr(node, "cpuCookTime", 0) or 0)
                          + float(getattr(node, "gpuCookTime", 0) or 0),
               "bypass": bool(getattr(node, "bypass", False))}
        if getattr(node, "isCOMP", False):
            if getattr(node, "allowCooking", True) is False:
                row["cooking_off"] = True
            try:
                exts = list(node.extensions)
                # Inspect only already-present pars (never node.seq) so we do
                # not cook an uncooked COMP or grow sequence blocks. TD 2025
                # uses sequence pars `ext0object`, `ext1object`, ...; older
                # builds used `extension1`..`extension4`.
                wanted_slots = []
                for p in node.pars():
                    m_seq = _EXT_SEQ_RE.match(p.name)
                    if m_seq:
                        idx = int(m_seq.group(1))
                        if str(p.eval() or "").strip():
                            wanted_slots.append(idx)
                        continue
                    m_leg = _EXT_LEGACY_RE.match(p.name)
                    if m_leg:
                        idx = int(m_leg.group(1)) - 1
                        if str(p.eval() or "").strip():
                            wanted_slots.append(idx)
                failed = sorted({idx + 1 for idx in wanted_slots
                                 if idx < len(exts) and exts[idx] is None})
                if failed:
                    row["failed_extensions"] = failed
            except Exception:  # noqa: BLE001
                pass
        if time.perf_counter() < deadline:
            scanned += 1
            dead, binds = [], []
            try:
                for par in node.pars():
                    mode = _par_mode_name(par)
                    if mode == "EXPRESSION":
                        if not getattr(par, "enable", True):
                            continue
                        expr_text = str(getattr(par, "expr", "") or "")
                        if _COOK_CONTEXT_EXPR_RE.search(expr_text):
                            continue
                        try:
                            par.eval()
                        except Exception as exc:  # noqa: BLE001 - that IS the finding
                            if isinstance(exc, AttributeError) and any(
                                attr in str(exc) for attr in _COOK_CONTEXT_ATTRS
                            ):
                                continue
                            dead.append(par.name)
                    elif mode == "BIND" and getattr(par, "bindMaster", None) is None:
                        binds.append(par.name)
            except Exception:  # noqa: BLE001
                pass
            if dead:
                row["dead_expressions"] = dead
            if binds:
                row["dead_binds"] = binds
        ops.append(row)
    if scanned < len(nodes):
        note = "expressions read on %d of %d operators" % (scanned, len(nodes))
        partial = "%s; %s" % (partial, note) if partial else note
    return {"fps_target": fps_target, "realtime": realtime, "playing": playing,
            "seconds": seconds,
            "frames_advanced": (now_frame - first["frame"]
                                if now_frame is not None and first.get("frame") is not None
                                else None),
            "partial": partial, "errors": errors, "warnings": warnings, "ops": ops,
            "scope": start.path}


def _health_across_frames(args):
    """HTTP thread: ``health`` -- two samples with real frames between them."""
    path = args.get("path")
    try:
        seconds = min(3.0, max(0.2, float(args.get("seconds") or 0.5)))
    except (TypeError, ValueError):
        seconds = 0.5
    first = _call_on_main(_health_first, path)
    if first.get("error"):
        return _wrap({"ok": False, "error": first["error"]})
    time.sleep(seconds)
    raw = _call_on_main(_health_second, path, first)
    if raw.get("error"):
        return _wrap({"ok": False, "error": raw["error"]})
    out = health_report(raw)
    out["path"] = raw["scope"]
    return _wrap(out)


def _do_health(path=None, seconds=0.5):
    """Report what TouchDesigner does not call an error: dead expressions and
    binds, failed extensions, COMPs with cooking off, bypassed and never-cooked
    operators, a paused or stalled timeline, plus errors and warnings."""
    first = _health_first(path)
    if first.get("error"):
        return {"ok": False, "error": first["error"]}
    raw = _health_second(path, first)
    if raw.get("error"):
        return {"ok": False, "error": raw["error"]}
    # Same thread, same frame: no frames passed, so cooking cannot be judged.
    raw["playing"] = False if raw["frames_advanced"] in (0, None) else raw["playing"]
    out = health_report(raw)
    out["path"] = raw["scope"]
    return out


_CUSTOM_PAR_NAME_RE = re.compile(r"^[A-Z][a-z0-9]*$")
_CUSTOM_PAR_STYLES = {
    "float": "Float", "int": "Int", "str": "Str", "toggle": "Toggle",
    "menu": "Menu", "strmenu": "StrMenu", "pulse": "Pulse",
    "momentary": "Momentary", "file": "File", "folder": "Folder",
    "rgb": "RGB", "rgba": "RGBA", "xy": "XY", "xyz": "XYZ", "uv": "UV",
    "op": "OP", "top": "TOP", "chop": "CHOP", "sop": "SOP",
    "dat": "DAT", "comp": "COMP", "mat": "MAT", "pop": "POP",
}


def _is_primitive_default(v):
    return v is None or isinstance(v, (bool, int, float, str))


def _do_edit_custom_parameters(path, action="list", page=None, name=None, style="Float",
                               label=None, default=None, val=None, min_val=None, max_val=None,
                               menu_names=None, menu_labels=None):
    """List, add, update, or remove custom parameters and pages on a COMP."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if not getattr(node, "isCOMP", False):
        return {"ok": False, "error": f"{node.path} is not a COMP"}
    act = str(action or "list").strip().lower()
    pages = list(getattr(node, "customPages", None) or [])

    if act == "list":
        out_pages = []
        for pg in pages:
            pars = []
            for p in (getattr(pg, "pars", None) or []):
                pars.append({
                    "name": p.name, "label": getattr(p, "label", p.name),
                    "style": getattr(p, "style", None),
                    "default": _json_safe(getattr(p, "default", None)),
                    "val": _json_safe(getattr(p, "val", None)),
                })
            out_pages.append({"name": pg.name, "pars": pars})
        return {"ok": True, "path": node.path, "pages": out_pages}

    if act == "remove_page":
        if not page:
            return {"ok": False, "error": "action='remove_page' requires 'page'"}
        target = next((pg for pg in pages if pg.name == page), None)
        if target is None:
            return {"ok": False, "error": f"custom page {page!r} not found"}
        target.destroy()
        return {"ok": True, "path": node.path, "removed_page": page}

    if act == "add":
        if not page or not name:
            return {"ok": False, "error": "action='add' requires 'page' and 'name'"}
        if not _CUSTOM_PAR_NAME_RE.match(str(name)):
            return {"ok": False,
                    "error": f"invalid custom parameter name {name!r}: must match ^[A-Z][a-z0-9]*$"}
        if not _is_primitive_default(default):
            return {"ok": False,
                    "error": f"default must be a primitive (str, int, float, bool, or None), got {type(default).__name__}"}
        style_key = str(style or "Float").strip().lower()
        canonical_style = _CUSTOM_PAR_STYLES.get(style_key)
        if canonical_style is None:
            return {"ok": False, "error": f"unsupported style {style!r}; valid: {sorted(_CUSTOM_PAR_STYLES.values())}"}
        pg = next((p for p in pages if p.name == page), None)
        if pg is None:
            pg = node.appendCustomPage(page)
        appender = getattr(pg, "append" + canonical_style, None)
        if appender is None:
            return {"ok": False, "error": f"page does not support append{canonical_style}"}
        group = list(appender(name, label=label or name))
        created_names = []
        for p in group:
            if default is not None:
                p.default = default
                if val is None:
                    p.val = default
            if val is not None:
                p.val = val
            if min_val is not None:
                p.min = min_val
                p.normMin = min_val
            if max_val is not None:
                p.max = max_val
                p.normMax = max_val
            if menu_names is not None:
                p.menuNames = list(menu_names)
            if menu_labels is not None:
                p.menuLabels = list(menu_labels)
            created_names.append(p.name)
        return {"ok": True, "path": node.path, "page": pg.name,
                "style": canonical_style, "created": created_names}

    if act in ("update", "remove"):
        if not name:
            return {"ok": False, "error": f"action={act!r} requires 'name'"}
        custom_pars = list(getattr(node, "customPars", None) or [])
        matches = [p for p in custom_pars if p.name == name or getattr(p, "tupletName", None) == name]
        if page:
            matches = [p for p in matches if getattr(getattr(p, "page", None), "name", None) == page]
        if not matches:
            return {"ok": False, "error": f"custom parameter {name!r} not found"}
        if act == "remove":
            removed = [p.name for p in matches]
            for p in matches:
                p.destroy()
            return {"ok": True, "path": node.path, "removed": removed}
        if not _is_primitive_default(default):
            return {"ok": False,
                    "error": f"default must be a primitive (str, int, float, bool, or None), got {type(default).__name__}"}
        for p in matches:
            if label is not None:
                p.label = label
            if default is not None:
                p.default = default
            if val is not None:
                p.val = val
            if min_val is not None:
                p.min = min_val
                p.normMin = min_val
            if max_val is not None:
                p.max = max_val
                p.normMax = max_val
            if menu_names is not None:
                p.menuNames = list(menu_names)
            if menu_labels is not None:
                p.menuLabels = list(menu_labels)
        return {"ok": True, "path": node.path, "updated": [p.name for p in matches]}

    return {"ok": False, "error": f"unknown action {action!r}; use list, add, update, remove, or remove_page"}


def _do_search_network(path="/project1", pattern="", scope="all", depth=4,
                       ignore_case=True, max_hits=100):
    """Zero-cook search across operator names, comments, parameters, DAT text, and tags."""
    root_node = _op(path or "/project1")
    if root_node is None:
        return {"ok": False, "error": "not found"}
    if not pattern:
        return {"ok": False, "error": "pattern is required"}
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern, flags)
    except re.error as exc:
        return {"ok": False, "error": f"invalid regex pattern: {exc}"}
    sc = str(scope or "all").strip().lower()
    cap_depth = _cap(depth, MAX_DEPTH)
    cap_hits = max(1, min(int(max_hits or 100), 500))
    # Walk children recursively up to cap_depth (TD's findChildren(depth=N)
    # matches EXACTLY depth N, not 1..N).
    nodes = []
    stack = [(root_node, 0)]
    while stack:
        cur, d = stack.pop(0)
        if d >= cap_depth:
            continue
        for child in (getattr(cur, "children", None) or []):
            nodes.append(child)
            if getattr(child, "isCOMP", False):
                stack.append((child, d + 1))
    hits = []
    truncated = False
    for node in nodes:
        if len(hits) >= cap_hits:
            truncated = True
            break
        if sc in ("all", "name") and rx.search(node.name):
            hits.append({"path": node.path, "kind": "name", "match": node.name})
            if len(hits) >= cap_hits:
                truncated = True
                break
        if sc in ("all", "comment"):
            cmt = str(getattr(node, "comment", "") or "")
            if cmt and rx.search(cmt):
                hits.append({"path": node.path, "kind": "comment", "match": cmt[:200]})
                if len(hits) >= cap_hits:
                    truncated = True
                    break
        if sc in ("all", "tags"):
            for tag in sorted(getattr(node, "tags", None) or ()):
                if rx.search(str(tag)):
                    hits.append({"path": node.path, "kind": "tag", "match": str(tag)})
                    if len(hits) >= cap_hits:
                        truncated = True
                        break
        if len(hits) >= cap_hits:
            truncated = True
            break
        if sc in ("all", "par"):
            for p in (getattr(node, "par", None) or []):
                expr = str(getattr(p, "expr", "") or "")
                val_s = str(getattr(p, "val", "") or "")
                if (expr and rx.search(expr)) or (val_s and rx.search(val_s)):
                    hits.append({
                        "path": node.path, "kind": "par", "param": p.name,
                        "match": (expr or val_s)[:200],
                    })
                    if len(hits) >= cap_hits:
                        truncated = True
                        break
        if len(hits) >= cap_hits:
            truncated = True
            break
        if sc in ("all", "dat") and _family_of(node) == "DAT":
            txt = getattr(node, "text", None)
            if isinstance(txt, str) and txt:
                chunk = txt[:65536]
                for lineno, line in enumerate(chunk.splitlines(), 1):
                    if rx.search(line):
                        hits.append({
                            "path": node.path, "kind": "dat", "line": lineno,
                            "match": line[:200],
                        })
                        if len(hits) >= cap_hits:
                            truncated = True
                            break
    return {"ok": True, "path": root_node.path, "pattern": pattern, "scope": sc,
            "count": len(hits), "truncated": truncated, "hits": hits}


def _do_reinit_extensions(path):
    """Reinitialize extensions on a COMP and report any script errors."""
    if not ALLOW_EXEC:
        return code_route_denied("reinit_extensions", ["Python extensions"])
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if not hasattr(node, "initializeExtensions"):
        return {"ok": False, "error": f"{node.path} does not support initializeExtensions()"}
    raised = None
    try:
        node.initializeExtensions()
    except Exception as exc:  # noqa: BLE001
        raised = str(exc)
    err = ""
    try:
        raw_err = node.scriptErrors()
        err = raw_err if isinstance(raw_err, str) else "\n".join(str(x) for x in (raw_err or []))
    except Exception:  # noqa: BLE001
        pass
    if raised:
        err = (raised + ("\n" + err if err else "")).strip()
    exts = [type(e).__name__ for e in (getattr(node, "extensions", None) or ())]
    return {"ok": not bool(err), "path": node.path, "errors": err.strip(),
            "extensions": exts}


def _enumerate_pid_dialogs():
    """List non-main, non-viewer top-level windows for os.getpid() on Windows."""
    import sys
    if sys.platform != "win32":
        return {"ok": True, "supported": False, "dialogs": []}
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    pid = os.getpid()
    raw = []

    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value != pid:
            return True
        tlen = user32.GetWindowTextLengthW(hwnd)
        tbuf = ctypes.create_unicode_buffer(tlen + 1)
        user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
        cbuf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cbuf, 256)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        owner = int(user32.GetWindow(hwnd, 4) or 0)  # GW_OWNER = 4
        raw.append({
            "hwnd": int(hwnd),
            "title": tbuf.value,
            "class_name": cbuf.value,
            "width": int(rect.right - rect.left),
            "height": int(rect.bottom - rect.top),
            "owner_hwnd": owner,
        })
        return True

    user32.EnumWindows(EnumProc(_cb), 0)
    viewer_re = re.compile(r"^/.*\(\d+,\d+\)")
    largest_hwnd = None
    if raw:
        largest_hwnd = max(raw, key=lambda w: w["width"] * w["height"])["hwnd"]
    dialogs = []
    for w in raw:
        title = w["title"] or ""
        t_low = title.lower()
        if w["hwnd"] == largest_hwnd and w["owner_hwnd"] == 0:
            continue
        if ("touchdesigner" in t_low or ".toe" in t_low) and w["owner_hwnd"] == 0:
            continue
        if viewer_re.match(title) or title.startswith("/"):
            continue
        dialogs.append(w)
    return {"ok": True, "supported": True, "pid": pid, "dialogs": dialogs}


def _do_list_dialogs():
    """List non-main, non-viewer dialog windows owned by this TouchDesigner process."""
    return _enumerate_pid_dialogs()


def _do_dismiss_dialog(hwnd=None, title=None, action="close"):
    """Post close, ok, or cancel to a dialog window owned by this TouchDesigner process."""
    import sys
    if sys.platform != "win32":
        return {"ok": False, "supported": False, "error": "Windows only"}
    listing = _enumerate_pid_dialogs()
    dialogs = listing.get("dialogs") or []
    target = None
    if hwnd is not None:
        try:
            hw_int = int(hwnd)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"invalid hwnd: {hwnd!r}"}
        target = next((d for d in dialogs if d["hwnd"] == hw_int), None)
    elif title:
        tl = str(title).lower()
        target = next((d for d in dialogs if tl in (d["title"] or "").lower()), None)
    else:
        return {"ok": False, "error": "hwnd or title is required"}
    if target is None:
        return {"ok": False, "error": "target not found among dismissible dialogs (main window and viewers are protected)"}
    import ctypes
    user32 = ctypes.windll.user32
    act = str(action or "close").strip().lower()
    hw = int(target["hwnd"])
    if act == "close":
        user32.PostMessageW(hw, 0x0010, 0, 0)  # WM_CLOSE
    elif act == "ok":
        user32.PostMessageW(hw, 0x0111, 1, 0)  # WM_COMMAND, IDOK
    elif act == "cancel":
        user32.PostMessageW(hw, 0x0111, 2, 0)  # WM_COMMAND, IDCANCEL
    else:
        return {"ok": False, "error": f"unknown action {action!r}; use close, ok, or cancel"}
    return {"ok": True, "hwnd": hw, "title": target["title"], "action": act}


_DISPATCH = {
    "create_node": lambda a: _do_create(a.get("path"), a.get("type"), a.get("name"),
                                         a.get("nodeX"), a.get("nodeY")),
    "delete_node": lambda a: _do_delete(a.get("path")),
    "set_parameters": lambda a: _do_set_parameters(a.get("path"), a.get("params", {}), a.get("detailLevel", "normal")),
    "get_parameters": lambda a: _do_get_parameters(a.get("path"), a.get("detailLevel", "normal"),
                                                   a.get("names"), a.get("non_default", False)),
    "pulse_parameter": lambda a: _do_pulse_parameter(a.get("path"), a.get("param"), a.get("frames")),
    "describe_op_type": lambda a: _do_describe_op_type(a.get("op_type") or a.get("type"),
                                                       a.get("pattern"), a.get("page"),
                                                       a.get("include_menus", True)),
    "get_parameter_info": lambda a: _do_get_parameter_info(a.get("path"), a.get("names")),
    "bind_parameter_expression": lambda a: _do_bind_parameter_expression(a.get("path"), a.get("param"), a.get("expression")),
    "get_errors": lambda a: _do_get_errors(a.get("path"), a.get("include_warnings", True),
                                           a.get("include_shader", True), a.get("recurse", False)),
    "clear_script_errors": lambda a: _do_clear_script_errors(a.get("path"), a.get("recurse", False)),
    "execute_python": lambda a: _do_execute_python(a.get("code")),
    "list_nodes": lambda a: _do_list_nodes(a.get("path"), a.get("detailLevel", "normal")),
    "project_info": lambda a: _do_project_info(),
    "capture_viewport": lambda a: _do_capture_viewport(a.get("path"), a.get("detailLevel", "normal"),
                                                       a.get("width")),
    "observe": lambda a: _do_observe(a.get("path"), a.get("frames", 3),
                                     a.get("detailLevel", "normal"),
                                     bool(a.get("strip", False))),
    "get_resource": lambda a: _do_get_resource(a.get("uri")),
    "describe_td_tools": lambda a: _do_describe(),
    "batch": lambda a: _do_batch(a.get("ops", [])),
    "read_chop": lambda a: _do_read_chop(a.get("path"), a.get("channel"), a.get("samples", 10),
                                         a.get("format", "stats")),
    "diff_chop": lambda a: _do_diff_chop(a.get("path"), a.get("other_path"), a.get("channel")),
    "read_pop": lambda a: _do_read_pop(a.get("path"), a.get("attribute"),
                                       a.get("format", "stats"), a.get("max_points")),
    "read_top": lambda a: _do_read_top(a.get("path"), a.get("detailLevel", "brief")),
    "read_dat": lambda a: _do_read_dat(a.get("path"), a.get("rows", 10), a.get("format", "stats"),
                                       a.get("start_line", 1), a.get("end_line")),
    "set_dat_text": lambda a: _do_set_dat_text(a.get("path"), a.get("text", ""),
                                               a.get("expected_sha256"), a.get("mode", "replace"),
                                               a.get("find"), a.get("replace"),
                                               a.get("start_line"), a.get("end_line")),
    "scan_network": lambda a: _do_scan_network(a.get("path"), _cap(a.get("depth", 3), MAX_DEPTH)),
    "build_and_verify": lambda a: _do_build_and_verify(a.get("path"), a.get("type"), a.get("name"), a.get("params")),
    "connect_nodes": lambda a: _do_connect_nodes(a.get("from_path"), a.get("to_path"), a.get("from_output", 0), a.get("to_input", 0)),
    "rename_node": lambda a: _do_rename_node(a.get("path"), a.get("new_name")),
    "copy_node": lambda a: _do_copy_node(a.get("path"), a.get("new_parent"), a.get("new_name")),
    "auto_layout": lambda a: _do_auto_layout(a.get("path"), a.get("direction", "left-right"), a.get("spacing_x", 200), a.get("spacing_y", 200)),
    "get_node": lambda a: _do_get_node(a.get("path")),
    "set_node_color": lambda a: _do_set_node_color(a.get("path"), a.get("r", 0), a.get("g", 0), a.get("b", 0)),
    "set_node_comment": lambda a: _do_set_node_comment(a.get("path"), a.get("comment"), a.get("tags")),
    "map_network": lambda a: _do_map_network(a.get("path"), a.get("depth", 2)),
    "disconnect_nodes": lambda a: _do_disconnect_nodes(a.get("from_path"), a.get("to_path"), a.get("to_input", 0)),
    "get_connections": lambda a: _do_get_connections(a.get("path")),
    "exec_node_method": lambda a: _do_exec_node_method(a.get("path"), a.get("method"), a.get("args")),
    "snapshot_network": lambda a: _do_snapshot_network(a.get("path")),
    "restore_network": lambda a: _do_restore_network(a.get("snapshot"), a.get("target_parent", "*here")),
    "get_performance": lambda a: _do_get_performance(a.get("path"), a.get("max_age_frames", 10),
                                                     a.get("depth"), a.get("limit", 25),
                                                     bool(a.get("include_system", False))),
    "validate_network": lambda a: _do_validate_network(a.get("path"), a.get("depth", 2)),
    "set_flags": lambda a: _do_set_flags(a.get("path"), a.get("flags")),
    "find_nodes": lambda a: _do_find_nodes(a.get("path"), a.get("query"), a.get("type"), _cap(a.get("depth", 4), MAX_DEPTH)),
    "set_node_position": lambda a: _do_set_node_position(a.get("path"), a.get("x", 0), a.get("y", 0)),
    "timeline": lambda a: _do_timeline(a.get("action"), a.get("value"), a.get("force", False)),
    "export_recipe": lambda a: _do_export_recipe(a.get("path"), _cap(a.get("depth", 3), MAX_DEPTH)),
    "import_recipe": lambda a: _do_import_recipe(a.get("recipe"), a.get("target_parent", "*here")),
    "ui_state": lambda a: _do_ui_state(),
    "move_window": lambda a: _do_move_window(a.get("window", "td"), a.get("monitor")),
    "open_viewer": lambda a: _do_open_viewer(a.get("path"), a.get("close", False),
                                             a.get("borders", True)),
    "show_in_editor": lambda a: _do_show_in_editor(a.get("path"), a.get("message"),
                                                   a.get("frame", True)),
    "screenshot": lambda a: _screenshot_needs_frames(a.get("path"), a.get("target"),
                                                     a.get("keep_open", False),
                                                     a.get("detailLevel"),
                                                     a.get("allow_other_apps", False)),
    "build_network": lambda a: _do_build_network(a.get("spec"), a.get("target_parent"),
                                                 a.get("replace", False)),
    "save_tox": lambda a: _do_save_tox(a.get("path"), a.get("file_path"), bool(a.get("overwrite"))),
    "annotate": lambda a: _do_annotate(a.get("action", "list"), a.get("path"), a.get("mode"),
                                       a.get("title"), a.get("body"), a.get("around"),
                                       a.get("rect"), a.get("color"), a.get("name")),
    "edit_custom_parameters": lambda a: _do_edit_custom_parameters(
        a.get("path"), a.get("action", "list"), a.get("page"), a.get("name"),
        a.get("style", "Float"), a.get("label"), a.get("default"), a.get("val"),
        a.get("min"), a.get("max"), a.get("menu_names"), a.get("menu_labels")),
    "search_network": lambda a: _do_search_network(
        a.get("path", "/project1"), a.get("pattern", ""), a.get("scope", "all"),
        a.get("depth", 4), a.get("ignore_case", True), a.get("max_hits", 100)),
    "reinit_extensions": lambda a: _do_reinit_extensions(a.get("path")),
    "list_dialogs": lambda a: _do_list_dialogs(),
    "dismiss_dialog": lambda a: _do_dismiss_dialog(a.get("hwnd"), a.get("title"), a.get("action", "close")),
    "read_textport": lambda a: _do_read_textport(a.get("tail", 100), a.get("stream", "all"), a.get("pattern")),
    "clear_textport": lambda a: _do_clear_textport(),
    "undo": lambda a: _do_undo(a.get("action", "status"), a.get("steps", 1)),
    "get_dependencies": lambda a: _do_get_dependencies(a.get("path"), a.get("direction", "both"),
                                                       a.get("depth", 3), a.get("scope", "/project1")),
    "save_project": lambda a: _do_save_project(a.get("path"), bool(a.get("incremental")),
                                               bool(a.get("overwrite"))),
    "capture_grid": lambda a: _do_capture_grid(a.get("paths"), a.get("cols"), a.get("tile_width", 320)),
    "wire_insert": lambda a: _do_wire_insert(a.get("from_path"), a.get("to_path"), a.get("op_type"),
                                             a.get("name"), a.get("to_input", 0)),
    "edit_table": lambda a: _do_edit_table(a.get("path"), a.get("action", "set_cell"), a.get("row"),
                                           a.get("col"), a.get("value"), a.get("values"),
                                           a.get("expected_sha256")),
    "introspect_python": lambda a: _do_introspect_python(a.get("target"), a.get("pattern"),
                                                         bool(a.get("include_dunder", False)),
                                                         a.get("limit", 80)),
    "list_palette": lambda a: _do_list_palette(a.get("query"), a.get("folder"), a.get("limit", 50)),
    "load_tox": lambda a: _do_load_tox(a.get("parent_path", "/project1"), a.get("file_path"),
                                       a.get("palette"), a.get("name"), a.get("nodeX"), a.get("nodeY")),
    "health": lambda a: _do_health(a.get("path"), a.get("seconds", 0.5)),
}
_MULTI_FRAME_TOOLS["health"] = _health_across_frames


def _redact_paths(text):
    """Redact user paths and the bridge's own home dir from error messages.

    TDPilot H-1: ``/Users/<user>/...`` → ``~/...`` and ``~/.td_mcp/...`` →
    ``<TD_MCP_HOME>/...`` so 500s don't leak the operator's username or repo
    layout to an agent log.
    """
    if not text:
        return text
    out = str(text)
    home = os.path.expanduser("~")
    if home and home not in ("", "/"):
        out = out.replace(home, "~")
    mcp_home = os.path.join("~", ".td_mcp").replace("\\", "/")
    out = out.replace(os.path.join(os.path.expanduser("~"), ".td_mcp").replace("\\", "/"),
                      "<TD_MCP_HOME>")
    out = out.replace(mcp_home, "<TD_MCP_HOME>")
    return out


def _classify_error_code(result):
    """Derive a stable machine-readable error_code for any failed bridge envelope."""
    existing = result.get("error_code")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    if result.get("code_sources"):
        return "exec_disabled"
    if result.get("forbidden"):
        return "forbidden_builtin"
    if "expected_sha256" in result:
        return "cas_conflict"
    if result.get("invalid"):
        return "invalid_menu"
    if result.get("unknown"):
        return "unknown_parameter"
    low = str(result.get("error") or "").lower()
    if "unknown tool" in low:
        return "unknown_tool"
    if "not found" in low or "does not exist" in low:
        return "not_found"
    if "allow_exec" in low or "exec_mode=off" in low or "execution is disabled" in low or "is disabled" in low:
        return "exec_disabled"
    if any(tok in low for tok in ("too many", "too large", "exceeds", "at most", "refused:")):
        return "limit_exceeded"
    if "could not parse" in low or "syntax" in low:
        return "syntax_error"
    if "already exists" in low:
        return "exists"
    if "not currently connected" in low or "no input connector" in low:
        return "not_wired"
    if "cannot connect" in low or "incompatible" in low:
        return "type_mismatch"
    if any(tok in low for tok in ("must be", "requires", "unknown mode", "invalid ", "unknown action")):
        return "invalid_argument"
    return "runtime_error"


def _wrap(result):
    """Attach stable error_code and recovery hints to any failed result, redacting user paths."""
    if isinstance(result, dict) and result.get("ok") is False:
        result.setdefault("error_code", _classify_error_code(result))
        if "recovery_hints" not in result:
            hints = recovery_hints(result.get("error", ""))
            if hints:
                result["recovery_hints"] = hints
        if result.get("error"):
            result["error"] = _redact_paths(result["error"])
    return result


# ---------------------------------------------------------------------------
# Pure-Python WebSocket helpers (RFC 6455)
# ---------------------------------------------------------------------------
_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_handshake_key(key):
    return base64.b64encode(
        hashlib.sha1((key + _WS_MAGIC).encode("utf-8")).digest()
    ).decode("utf-8")


def _ws_read_frame(rfile):
    """Read one WebSocket data frame from the socket. Returns (opcode, payload bytes)."""
    header = rfile.read(2)
    if len(header) < 2:
        return None, None
    b0, b1 = header
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack(">H", rfile.read(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", rfile.read(8))[0]
    mask_key = rfile.read(4) if masked else b"\x00\x00\x00\x00"
    data = bytearray(rfile.read(length))
    if masked:
        for i in range(len(data)):
            data[i] ^= mask_key[i % 4]
    return opcode, bytes(data)


def _ws_make_frame(payload, opcode=0x1):
    """Create a server-side (unmasked) WebSocket text frame."""
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    length = len(data)
    if length <= 125:
        header = bytes([0x80 | opcode, length])
    elif length <= 65535:
        header = bytes([0x80 | opcode, 126]) + struct.pack(">H", length)
    else:
        header = bytes([0x80 | opcode, 127]) + struct.pack(">Q", length)
    return header + data


#: Seconds between keep-alive pings on an SSE stream.
SSE_PING_SECONDS = float(os.environ.get("TD_MCP_SSE_PING", "15"))
#: Long-lived streams (SSE, WebSocket) allowed at once. Each holds a thread.
MAX_STREAMS = int(os.environ.get("TD_MCP_MAX_STREAMS", "8"))
_streams_lock = threading.Lock()
_open_streams = [0]


class _BridgeServer(ThreadingMixIn, HTTPServer):
    """One thread per connection.

    Verified on 2025.33230 (2026-11-28): with the plain single-threaded
    ``HTTPServer``, one ``GET`` with ``Accept: text/event-stream`` -- sent with
    no token -- held the only request thread, every tool call after it timed
    out, and the bridge never recovered (the stream loop ignored the failed
    writes after the client left). Tool calls still run one at a time on
    TouchDesigner's main thread through the job queue; only the waiting is
    parallel.
    """

    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    AUTH_TOKEN = None  # set at runtime in start()
    DISPATCH = _DISPATCH
    _wrap = staticmethod(_wrap)
    _ws_push = staticmethod(_ws_push)

    def _check_dns_rebind(self):
        """DNS-rebind guard: only allow localhost Host header."""
        host = self.headers.get("Host", "").split(":")[0].lower()
        if host not in ("localhost", "127.0.0.1", "::1"):
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"jsonrpc": "2.0", "error": {"code": -32600, "message": "Forbidden: DNS-rebind protection"}}).encode())
            return False
        return True

    def _get_or_create_session(self):
        session_id = self.headers.get("Mcp-Session-Id")
        if session_id:
            session = _get_session(session_id)
            if session:
                return session_id, session
        session_id = _generate_session_id()
        session = _touch_session(session_id, self.AUTH_TOKEN)
        return session_id, session

    def _send_jsonrpc_response(self, request_id, result=None, error=None):
        resp = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            resp["error"] = error
        else:
            resp["result"] = result
        body = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", self._current_session_id)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        """Consume the request body -- always, before any response.

        Answering a request (a 401, a 403) and closing the connection while
        its body is still unread makes Windows send a RST, and the client
        sees "[WinError 10053] An established connection was aborted" instead
        of the status code. Bounded, because this is loopback but not
        unlimited.
        """
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        length = max(0, min(length, MAX_BODY_BYTES))
        return self.rfile.read(length) if length else b"{}"

    def do_POST(self):
        raw = self._read_body()

        # DNS rebind protection
        if not self._check_dns_rebind():
            return

        # Legacy /mcp endpoint (backward compatible)
        if self.path == "/mcp":
            if not self._auth_ok():
                self._send({"ok": False, "error": "unauthorized"}, 401)
                return
            try:
                req = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                self._send({"ok": False, "error": "bad json"}, 400)
                return
            tool = req.get("tool")
            fn = _DISPATCH.get(tool)
            if fn is None:
                self._send({"ok": False, "error": f"unknown tool: {tool}"}, 404)
                return
            try:
                result = _invoke(tool, req.get("args", {}))
                ok = result.get("ok") if isinstance(result, dict) else True
                _ws_push({"tool": tool, "ok": ok})
                self._send(result or {"ok": True})
            except Exception as e:
                _ws_push({"tool": tool, "ok": False, "error": str(e)})
                self._send(_wrap({"ok": False, "error": str(e)}), 500)
            return

        # Streamable HTTP JSON-RPC endpoint (root path)
        if self.path in ("/", "/stream", "/rpc"):
            self._handle_jsonrpc_post(raw)
            return

        self._send({"ok": False, "error": "not found"}, 404)

    # ---------------------------------------------------------------------------
    # JSON-RPC 2.0 (MCP Streamable HTTP) handling
    # ---------------------------------------------------------------------------
    @staticmethod
    def _jsonrpc_result(req_id, result):
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _jsonrpc_error(req_id, code, message):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def _handle_jsonrpc(self, payload, session_id, session):
        """Process a JSON-RPC request (or batch) into response envelope(s).

        Returns:
          * None for notifications (no HTTP body is written -> 202 Accepted)
          * a single response dict for a request
          * a list of response dicts for a batch
        """
        if isinstance(payload, list):
            out = []
            for item in payload:
                r = self._handle_jsonrpc(item, session_id, session)
                if r is not None:
                    out.append(r)
            return out if out else None

        if not isinstance(payload, dict):
            return None

        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params") or {}

        # Notifications carry no id and expect no response.
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            # Answer with the client's protocol version when we speak it,
            # rather than asserting one version at every client forever.
            version, exact = negotiate_protocol_version(
                params.get("protocolVersion"))
            result = {
                "protocolVersion": version,
                "capabilities": server_capabilities(version),
                "serverInfo": {"name": "td-mcp-bridge",
                               "version": BRIDGE_VERSION},
            }
            if not exact:
                result["instructions"] = (
                    "td-mcp bridge speaks "
                    + ", ".join(SUPPORTED_PROTOCOL_VERSIONS)
                    + "; answering with " + version + ".")
            return self._jsonrpc_result(req_id, result)
        if method == "ping":
            return self._jsonrpc_result(req_id, {})
        if method == "tools/list":
            tools = [
                {
                    "name": name,
                    "description": _tool_description(name),
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": True,
                    },
                }
                for name in _DISPATCH
            ]
            return self._jsonrpc_result(req_id, {"tools": tools})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if name not in _DISPATCH:
                return self._jsonrpc_error(req_id, -32601, f"unknown tool: {name}")
            try:
                result = _invoke(name, arguments)
            except Exception as e:  # noqa: BLE001 - surfaces main-thread timeouts too
                result = {"ok": False, "error": str(e)}
            return self._jsonrpc_result(req_id, {
                "content": [
                    {"type": "text", "text": json.dumps(result, indent=2, default=str)}
                ]
            })
        if method == "resources/list":
            return self._jsonrpc_result(req_id, {"resources": []})
        if method == "resources/read":
            return self._jsonrpc_result(req_id, {"content": []})
        if method == "prompts/list":
            return self._jsonrpc_result(req_id, {"prompts": []})
        return self._jsonrpc_error(req_id, -32601, f"method not found: {method}")

    def _handle_jsonrpc_post(self, raw):
        # Session management
        self._current_session_id, session = self._get_or_create_session()
        if not self._auth_ok_for_session(session):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"jsonrpc": "2.0", "error": {"code": -32600, "message": "Unauthorized"}}).encode())
            return

        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            self._send_jsonrpc_response(None, error={"code": -32700, "message": "Parse error"})
            return

        # Process JSON-RPC (may be a single request, a batch, or a notification)
        response = self._handle_jsonrpc(payload, self._current_session_id, session)
        if response is None:
            # Notification (e.g. notifications/initialized): accept, no body.
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", self._current_session_id)
            self.end_headers()
        elif isinstance(response, list):
            self._send_jsonrpc_response(None, result=response)
        else:
            self._send_jsonrpc_response(response.get("id"), response.get("result"), response.get("error"))

    def _auth_ok_for_session(self, session):
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {session.get('auth_token', self.AUTH_TOKEN)}"
        return hmac.compare_digest(supplied, expected)

    def _stream_slot(self):
        """Reserve one long-lived stream, or answer 503 and return False."""
        with _streams_lock:
            if _open_streams[0] >= MAX_STREAMS:
                busy = True
            else:
                _open_streams[0] += 1
                busy = False
        if busy:
            self._send({"ok": False, "error": "too many open streams (TD_MCP_MAX_STREAMS=%d)"
                        % MAX_STREAMS}, 503)
            return False
        return True

    def _stream_done(self):
        with _streams_lock:
            _open_streams[0] = max(0, _open_streams[0] - 1)

    def do_GET(self):
        # Every GET answers localhost only (DNS-rebind guard), like POST.
        if not self._check_dns_rebind():
            return
        # WebSocket upgrade (authenticates with its first message)
        if self.headers.get("Upgrade", "").lower() == "websocket":
            if not self._stream_slot():
                return
            try:
                self._handle_websocket()
            finally:
                self._stream_done()
            return

        # SSE stream (Accept: text/event-stream): token required -- it holds a
        # connection open and announces every tool call.
        if self.headers.get("Accept", "").find("text/event-stream") >= 0:
            if not self._auth_ok():
                self._send({"ok": False, "error": "unauthorized"}, 401)
                return
            if not self._stream_slot():
                return
            try:
                self._handle_sse()
            finally:
                self._stream_done()
            return

        if self.path in ("/", "/ui", "/chat"):
            try:
                with open(_chat_ui_path(), "rb") as f:
                    self._send_html(f.read())
            except FileNotFoundError:
                self._send({"ok": False, "error": "chat_ui.html not found"})
            return
        if self.path == "/api/status":
            self._send({"ok": True, "status": "running", "port": TD_MCP_PORT,
                        "auth": True, "allow_exec": ALLOW_EXEC,
                        **_server_identity(self.server)})
        elif self.path.startswith("/api/resource?"):
            # Reads the project: same token as a tool call (it was open to any
            # local process before 1.17).
            if not self._auth_ok():
                self._send({"ok": False, "error": "unauthorized"}, 401)
                return
            m = re.search(r"uri=([^&]+)", self.path)
            uri = _urldecode(m.group(1)) if m else ""
            self._send(_call_on_main(lambda: _wrap(_do_get_resource(uri))))
        else:
            self._send({"ok": False, "error": "not found"}, 404)

    def _handle_sse(self):
        """Server-Sent Events stream for real-time tool events."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.wfile.flush()

        # Register this client for SSE
        client_id = _generate_session_id()
        _sse_clients.add(self)
        try:
            # Send initial event
            self._send_sse({"type": "connected", "client_id": client_id}, event="open")
            self.wfile.flush()
            # Keep the connection alive until a write fails: the client left.
            while True:
                time.sleep(SSE_PING_SECONDS)
                if not self._send_sse({"type": "ping"}, event="ping"):
                    break
        except Exception:
            pass
        finally:
            _sse_clients.discard(self)

    def _send_sse(self, data, event=None):
        out = []
        if event:
            out.append(f"event: {event}")
        out.append(f"data: {json.dumps(data)}")
        out.append("")
        frame = "\n".join(out) + "\n"
        try:
            self.wfile.write(frame.encode("utf-8"))
            self.wfile.flush()
            return True
        except Exception:  # noqa: BLE001 - the client went away
            return False
    def _send(self, obj, code=200):
        if isinstance(obj, dict) and obj.get("ok") is False:
            obj = _wrap(obj)
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        # Loopback-only CORS (CSRF-safe): reflect a localhost/127.0.0.1 Origin,
        # never the old `*` wildcard.
        self.send_header("Access-Control-Allow-Origin", _cors_origin(self.headers.get("Origin", "")))
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_bytes, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.end_headers()
        self.wfile.write(html_bytes)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", _cors_origin(self.headers.get("Origin", "")))
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def _auth_ok(self):
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {AUTH_TOKEN}"
        # Constant-time compare (bottobot / axysar) to avoid token timing leaks.
        return hmac.compare_digest(supplied, expected)

    def _handle_websocket(self):
        """Upgrade connection to WebSocket and dispatch tool calls."""
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = _ws_handshake_key(key)
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()
        with _ws_lock:
            _ws_clients.add(self)
        try:
            # Authenticate via first message
            opcode, raw = _ws_read_frame(self.rfile)
            if opcode is None:
                return
            try:
                auth_msg = json.loads(raw.decode("utf-8"))
            except Exception:
                auth_msg = {}
            if auth_msg.get("type") == "auth":
                if not hmac.compare_digest(str(auth_msg.get("token", "")), AUTH_TOKEN):
                    self.wfile.write(_ws_make_frame(json.dumps({"ok": False, "error": "unauthorized"})))
                    self.wfile.flush()
                    return
                self.wfile.write(_ws_make_frame(json.dumps({"ok": True, "status": "authenticated"})))
                self.wfile.flush()
            else:
                # First frame must be an auth handshake.
                self.wfile.write(_ws_make_frame(json.dumps({"ok": False, "error": "auth required"})))
                self.wfile.flush()
                return
            # Main dispatch loop
            while True:
                opcode, raw = _ws_read_frame(self.rfile)
                if opcode is None or opcode == 0x8:  # None or close frame
                    break
                try:
                    req = json.loads(raw.decode("utf-8"))
                except Exception:
                    continue
                msg_id = req.get("id")
                tool = req.get("tool")
                fn = _DISPATCH.get(tool)
                if fn is None:
                    resp = {"id": msg_id, "ok": False, "error": f"unknown tool: {tool}"}
                else:
                    try:
                        result = _invoke(tool, req.get("args", {}))
                        ok = result.get("ok") if isinstance(result, dict) else True
                        _ws_push({"tool": tool, "ok": ok})
                        resp = {"id": msg_id, "ok": True, "result": result}
                    except Exception as e:  # noqa: BLE001
                        _ws_push({"tool": tool, "ok": False, "error": str(e)})
                        resp = {"id": msg_id, "ok": False, "error": str(e)}
                self.wfile.write(_ws_make_frame(json.dumps(resp)))
                self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass
        finally:
            with _ws_lock:
                _ws_clients.discard(self)

    def log_message(self, *args):
        pass


def _urldecode(s):
    return unquote(s)  # module-level import (line 83)


def _cors_origin(request_origin):
    """Reflect a *loopback* Origin (CSRF-safe); deny everything else.

    The old `*` wildcard let any page that could persuade the user's browser to
    hit 127.0.0.1 reach the bridge. We only echo back an Origin that is itself
    localhost/127.0.0.1, otherwise fall back to a fixed loopback value so
    same-origin Chat-UI requests still work."""
    if not request_origin:
        return "http://127.0.0.1"
    host = request_origin.split("://", 1)[-1].split("/", 1)[0].split(":")[0].lower()
    if host in ("localhost", "127.0.0.1", "::1", "[::1]"):
        return request_origin
    return "http://127.0.0.1"


_server = None
_thread = None


# ---------------------------------------------------------------------------
# Wave 19: Textport tee, Undo/Redo, Dependencies, Safe Save, Grid, Wire Insert,
# and Live Instance Registry.
# ---------------------------------------------------------------------------
import collections as _collections  # noqa: E402

_TEXTPORT_MAX_LINES = max(50, int(os.environ.get("TD_MCP_TEXTPORT_MAX_LINES", "500")))
_textport_lock = threading.Lock()
_textport_buf = _collections.deque(maxlen=_TEXTPORT_MAX_LINES)
_orig_streams = {"stdout": None, "stderr": None}
_registry_lock = threading.Lock()


class _TextportTee:
    """Forwards stdout/stderr to TD's Textport while keeping a bounded ring buffer."""

    _TDMCP_TEE = True

    def __init__(self, target, stream_name):
        self._target = target
        self._stream_name = stream_name

    def write(self, data):
        if data:
            txt = data if isinstance(data, str) else str(data)
            if txt:
                with _textport_lock:
                    for line in txt.splitlines():
                        _textport_buf.append({
                            "ts": round(time.time(), 3),
                            "stream": self._stream_name,
                            "text": line[:1000],
                        })
        return self._target.write(data)

    def flush(self):
        return self._target.flush()

    def __getattr__(self, name):
        return getattr(self._target, name)


def _install_textport_tee():
    import sys as _sys
    for sname in ("stdout", "stderr"):
        cur = getattr(_sys, sname, None)
        if cur is None:
            continue
        while getattr(cur, "_TDMCP_TEE", False) and hasattr(cur, "_target"):
            cur = cur._target
        _orig_streams[sname] = cur
        setattr(_sys, sname, _TextportTee(cur, sname))


def _remove_textport_tee():
    import sys as _sys
    for sname in ("stdout", "stderr"):
        orig = _orig_streams.get(sname)
        if orig is not None:
            setattr(_sys, sname, orig)
            _orig_streams[sname] = None


def _do_read_textport(tail=100, stream="all", pattern=None):
    """Read recent buffered stdout/stderr lines from TouchDesigner's Textport."""
    try:
        n = max(1, min(int(tail or 100), _TEXTPORT_MAX_LINES))
    except (TypeError, ValueError):
        n = 100
    st = str(stream or "all").strip().lower()
    rx = None
    if pattern:
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            return {"ok": False, "error": f"invalid regex pattern: {exc}"}
    with _textport_lock:
        total = len(_textport_buf)
        rows = list(_textport_buf)
    if st in ("stdout", "stderr"):
        rows = [r for r in rows if r["stream"] == st]
    if rx is not None:
        rows = [r for r in rows if rx.search(r["text"])]
    lines = rows[-n:]
    return {"ok": True, "count": len(lines), "total_buffered": total,
            "stream": st, "lines": lines}


def _do_clear_textport():
    """Clear the bridge's buffered Textport ring buffer."""
    with _textport_lock:
        cleared = len(_textport_buf)
        _textport_buf.clear()
    return {"ok": True, "cleared": cleared}


def _do_undo(action="status", steps=1):
    """Inspect or step TouchDesigner's global undo/redo stack (status | undo | redo)."""
    try:
        u = ui.undo  # noqa: F821 - TD global
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"ui.undo unavailable: {exc}"}
    act = str(action or "status").strip().lower()
    try:
        n = max(1, min(int(steps or 1), 10))
    except (TypeError, ValueError):
        n = 1

    def _snapshot():
        us = [str(x) for x in list(getattr(u, "undoStack", None) or [])]
        rs = [str(x) for x in list(getattr(u, "redoStack", None) or [])]
        return {
            "state": bool(getattr(u, "state", False)),
            "undo_stack": us[-20:],
            "redo_stack": rs[-20:],
            "can_undo": bool(us),
            "can_redo": bool(rs),
        }

    if act == "status":
        return {"ok": True, "action": "status", **_snapshot()}
    if act == "undo":
        performed = 0
        for _ in range(n):
            if not list(getattr(u, "undoStack", None) or []):
                break
            u.undo()
            performed += 1
        return {"ok": True, "action": "undo", "performed": performed, **_snapshot()}
    if act == "redo":
        performed = 0
        for _ in range(n):
            if not list(getattr(u, "redoStack", None) or []):
                break
            u.redo()
            performed += 1
        return {"ok": True, "action": "redo", "performed": performed, **_snapshot()}
    return {"ok": False, "error": f"unknown action {action!r}; use status, undo, or redo"}


def _walk_subtree(root_node, max_depth):
    out = []
    stack = [(root_node, 0)]
    while stack:
        cur, d = stack.pop(0)
        if d >= max_depth:
            continue
        for child in (getattr(cur, "children", None) or []):
            out.append(child)
            if getattr(child, "isCOMP", False):
                stack.append((child, d + 1))
    return out


def _do_get_dependencies(path, direction="both", depth=3, scope="/project1"):
    """Zero-cook impact analysis: upstream/downstream wires, docking, and param/expr/bind references."""
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    dir_norm = str(direction or "both").strip().lower()
    if dir_norm not in ("upstream", "downstream", "both"):
        return {"ok": False, "error": f"unknown direction {direction!r}; use upstream, downstream, or both"}
    cap_depth = _cap(depth, MAX_DEPTH)

    def _bfs_wires(start, attr):
        seen = {start.path}
        q = [(start, 0)]
        out = []
        while q:
            cur, d = q.pop(0)
            if d >= cap_depth:
                continue
            neighbors = list(getattr(cur, attr, None) or [])
            for nb in neighbors:
                if nb is None or getattr(nb, "path", None) in seen:
                    continue
                seen.add(nb.path)
                out.append({"path": nb.path, "type": _op_type(nb), "depth": d + 1})
                q.append((nb, d + 1))
        return out

    upstream = _bfs_wires(node, "inputs") if dir_norm in ("upstream", "both") else []
    downstream = _bfs_wires(node, "outputs") if dir_norm in ("downstream", "both") else []
    dock_parent = getattr(node, "dock", None)
    docked = [d.path for d in (getattr(node, "docked", None) or []) if d is not None]

    target_path = node.path
    target_name = node.name
    parent_path = node.parent().path if node.parent() else ""
    ref_re = re.compile(
        r"(?:^|[^A-Za-z0-9_/])(?:" + re.escape(target_path) + r")(?:$|[^A-Za-z0-9_])"
        r"|op\(\s*['\"]" + re.escape(target_path) + r"['\"]\s*\)"
    )
    rel_re = re.compile(r"op\(\s*['\"](?:\./)?" + re.escape(target_name) + r"['\"]\s*\)")

    referenced_by = []
    if dir_norm in ("downstream", "both"):
        scope_node = _op(scope or "/project1")
        if scope_node is not None:
            for other in _walk_subtree(scope_node, MAX_DEPTH):
                if other.path == target_path:
                    continue
                same_parent = bool(other.parent() and other.parent().path == parent_path)
                for p in (getattr(other, "par", None) or []):
                    for attr, kind in (("expr", "expr"), ("bindExpr", "bind"), ("val", "par")):
                        raw = getattr(p, attr, "")
                        if not isinstance(raw, str) or not raw:
                            continue
                        hit = (raw == target_path or (same_parent and raw == target_name)
                               or bool(ref_re.search(raw))
                               or (same_parent and bool(rel_re.search(raw))))
                        if hit:
                            referenced_by.append({
                                "path": other.path, "param": p.name,
                                "kind": kind, "value": raw[:160],
                            })
                            break

    references = []
    if dir_norm in ("upstream", "both"):
        for p in (getattr(node, "par", None) or []):
            for attr, kind in (("expr", "expr"), ("bindExpr", "bind"), ("val", "par")):
                raw = getattr(p, attr, "")
                if not isinstance(raw, str) or not raw:
                    continue
                if kind in ("expr", "bind") and ("op(" in raw or "/" in raw):
                    references.append({"param": p.name, "kind": kind, "value": raw[:160]})
                    break
                if kind == "par" and p.name in ("top", "chop", "sop", "dat", "pop", "comp",
                                                "camera", "lights", "geometry", "material",
                                                "pixeldat", "vertexdat", "computedat",
                                                "instancetop", "instanceop", "envlightmap"):
                    references.append({"param": p.name, "kind": "par", "value": raw[:160]})
                    break

    return {
        "ok": True,
        "path": target_path,
        "direction": dir_norm,
        "upstream": upstream,
        "downstream": downstream,
        "dock": dock_parent.path if dock_parent is not None else None,
        "docked": docked,
        "referenced_by": referenced_by[:200],
        "references": references[:200],
    }


def _next_incremental_toe(base_path):
    folder, fname = os.path.split(base_path)
    stem, ext = os.path.splitext(fname)
    if not ext:
        ext = ".toe"
    m = re.match(r"^(.*)\.(\d+)$", stem)
    if m:
        prefix, num = m.group(1), int(m.group(2)) + 1
    else:
        prefix, num = stem, 1
    while True:
        cand = os.path.join(folder, f"{prefix}.{num}{ext}")
        if not os.path.exists(cand):
            return cand
        num += 1


def _do_save_project(path=None, incremental=False, overwrite=False):
    """Save the active TouchDesigner project safely (incremental numbering or explicit .toe path)."""
    try:
        proj = project  # noqa: F821 - TD global
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"project object unavailable: {exc}"}
    cur_folder = str(getattr(proj, "folder", "") or "")
    cur_name = str(getattr(proj, "name", "") or "untitled.toe")
    cur_path = os.path.normcase(os.path.abspath(os.path.join(cur_folder, cur_name))) if cur_folder else ""

    if path:
        target = os.path.abspath(str(path))
        if not target.lower().endswith(".toe"):
            return {"ok": False, "error": f"project path must end with .toe: {path!r}"}
        if incremental:
            target = _next_incremental_toe(target)
        elif os.path.exists(target) and os.path.normcase(target) != cur_path and not overwrite:
            return {"ok": False, "error_code": "exists",
                    "error": f"file already exists: {target} (pass overwrite=true or incremental=true)"}
    elif incremental:
        if not cur_folder:
            return {"ok": False, "error": "project has no folder yet; pass an explicit path"}
        target = _next_incremental_toe(os.path.join(cur_folder, cur_name))
    else:
        if not cur_folder:
            return {"ok": False, "error": "project has no folder yet; pass an explicit path"}
        target = os.path.join(cur_folder, cur_name)

    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        proj.save(target, saveExternalToxs=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"project.save failed: {exc}"}
    return {
        "ok": True,
        "file": target,
        "incremental": bool(incremental),
        "project_name": str(getattr(proj, "name", "")),
        "project_folder": str(getattr(proj, "folder", "")),
        "note": "project.save() switches the open session's project.name/folder to the saved file",
    }


def _stitch_capture_grid(tiles, cols=None, tile_width=320):
    """Stitch captured tile dicts ({path, ok, file, verdict, error}) into a labelled grid PNG."""
    import math
    if not tiles:
        return None, "no tiles to stitch"
    try:
        import cv2
        import numpy as np
    except Exception:  # noqa: BLE001
        return None, "cv2/numpy not available for capture_grid"
    tw = max(64, min(int(tile_width or 320), 640))
    n = len(tiles)
    c_count = max(1, min(int(cols), n)) if cols else max(1, int(math.ceil(math.sqrt(n))))
    r_count = int(math.ceil(n / float(c_count)))
    th = max(48, int(round(tw * 9.0 / 16.0)))
    hdr_h = 24
    cell_h = th + hdr_h
    canvas = np.full((r_count * cell_h, c_count * tw, 3), 24, dtype=np.uint8)
    for idx, t in enumerate(tiles):
        r, c = divmod(idx, c_count)
        y0, x0 = r * cell_h, c * tw
        label = (t.get("path") or "").rsplit("/", 1)[-1] or (t.get("path") or f"#{idx}")
        if t.get("ok") and t.get("file") and os.path.exists(t["file"]):
            img = cv2.imread(t["file"], cv2.IMREAD_COLOR)
            if img is not None:
                ih, iw = img.shape[:2]
                scale = min(tw / float(max(1, iw)), th / float(max(1, ih)))
                nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
                resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
                oy = y0 + hdr_h + (th - nh) // 2
                ox = x0 + (tw - nw) // 2
                canvas[oy:oy + nh, ox:ox + nw] = resized
            v = t.get("verdict") or {}
            badge = "BLK" if v.get("is_black") else ("FLT" if v.get("is_flat") else "OK")
            color = (80, 90, 240) if badge == "BLK" else ((60, 200, 240) if badge == "FLT" else (110, 220, 120))
            title = f"{idx + 1}. {label[:22]} [{badge}]"
        else:
            color = (80, 80, 240)
            title = f"{idx + 1}. {label[:22]} [ERR]"
        cv2.rectangle(canvas, (x0, y0), (x0 + tw - 1, y0 + hdr_h - 1), (40, 42, 48), -1)
        cv2.putText(canvas, title, (x0 + 6, y0 + 16), cv2.FONT_HERSHEY_SIMPLEX,
                    0.42, color, 1, cv2.LINE_AA)
    cap_dir = _capture_dir()
    out = os.path.join(cap_dir, "capture_grid_%s.png" % secrets.token_hex(6))
    if not cv2.imwrite(out, canvas):
        return None, "cv2 failed to write grid image"
    _prune_captures(cap_dir, protect=out)
    return out, None


def _do_capture_grid(paths, cols=None, tile_width=320):
    """Capture 1..9 operators and stitch them into a single labelled PNG contact sheet."""
    if not isinstance(paths, (list, tuple)) or not paths:
        return {"ok": False, "error": "paths must be a non-empty list of 1..9 operator paths"}
    if len(paths) > 9:
        return {"ok": False, "error": f"capture_grid supports at most 9 paths, got {len(paths)}"}
    tiles = []
    for p in paths:
        res = _do_capture_viewport(p, detail="normal", width=tile_width)
        tiles.append({
            "path": p, "ok": bool(res.get("ok")), "file": res.get("file"),
            "verdict": res.get("verdict"), "error": res.get("error"),
        })
    grid_file, note = _stitch_capture_grid(tiles, cols=cols, tile_width=tile_width)
    out = {
        "ok": any(t["ok"] for t in tiles),
        "count": len(tiles),
        "tiles": [{k: t[k] for k in ("path", "ok", "verdict", "error") if t.get(k) is not None} for t in tiles],
    }
    if grid_file:
        out["file"] = grid_file
    if note:
        out["note"] = note
    return out


def _capture_grid_multi(args):
    """HTTP thread: capture 1..9 operators (any family) and stitch into one PNG grid."""
    paths = args.get("paths")
    if not isinstance(paths, (list, tuple)) or not paths:
        return _wrap({"ok": False, "error": "paths must be a non-empty list of 1..9 operator paths"})
    if len(paths) > 9:
        return _wrap({"ok": False, "error": f"capture_grid supports at most 9 paths, got {len(paths)}"})
    tw = args.get("tile_width", 320)
    cols = args.get("cols")
    tiles = []
    temp_files = []
    grid_file = None
    note = None
    try:
        for p in paths:
            res = _capture_any_family({"path": p, "detailLevel": "normal", "width": tw})
            tf = res.get("file")
            if tf:
                temp_files.append(tf)
            tiles.append({
                "path": p, "ok": bool(res.get("ok")), "file": tf,
                "verdict": res.get("verdict"), "error": res.get("error"),
            })
        grid_file, note = _stitch_capture_grid(tiles, cols=cols, tile_width=tw)
    finally:
        for tf in temp_files:
            if tf and tf != grid_file:
                try:
                    os.remove(tf)
                except OSError:
                    pass
    out = {
        "ok": any(t["ok"] for t in tiles),
        "count": len(tiles),
        "tiles": [{k: t[k] for k in ("path", "ok", "verdict", "error") if t.get(k) is not None} for t in tiles],
    }
    if not out["ok"]:
        out["error"] = "all %d grid capture(s) failed" % len(tiles)
    if grid_file:
        out["file"] = grid_file
    if note:
        out["note"] = note
    return _wrap(out)


_MULTI_FRAME_TOOLS["capture_grid"] = _capture_grid_multi


def _do_wire_insert(from_path, to_path, op_type, name=None, to_input=0):
    """Create a new operator and splice it into an existing wire between two siblings."""
    src = _op(from_path)
    dst = _op(to_path)
    if src is None:
        return {"ok": False, "error": f"source not found: {from_path}"}
    if dst is None:
        return {"ok": False, "error": f"destination not found: {to_path}"}
    sp = src.parent()
    dp = dst.parent()
    if sp is None or dp is None or sp.path != dp.path:
        return {"ok": False, "error": "wire_insert requires sibling operators in the same COMP"}
    idx = int(to_input or 0)
    conns = list(getattr(dst, "inputConnectors", None) or [])
    if idx < 0 or idx >= len(conns):
        return {"ok": False, "error": f"{dst.path} has no input connector {idx}"}
    current_src = None
    from_out = 0
    in_ops = list(getattr(conns[idx], "connections", None) or [])
    if in_ops:
        current_src = getattr(in_ops[0], "owner", None)
        from_out = int(getattr(in_ops[0], "index", 0) or 0)
    if current_src is None or current_src.path != src.path:
        return {"ok": False,
                "error": f"{dst.path}[{idx}] is not currently connected to {src.path}"}
    mx = int((int(getattr(src, "nodeX", 0)) + int(getattr(dst, "nodeX", 0))) / 2)
    my = int((int(getattr(src, "nodeY", 0)) + int(getattr(dst, "nodeY", 0))) / 2)
    created = _do_create(sp.path, op_type, name=name, nodeX=mx, nodeY=my)
    if not created.get("ok"):
        return created
    new_path = created["path"]
    c1 = _do_connect_nodes(src.path, new_path, from_out, 0)
    if not c1.get("ok"):
        node_new = _op(new_path)
        if node_new is not None:
            try:
                node_new.destroy()
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "error": f"wire_insert failed src->new wire ({c1.get('error')}); removed {new_path}"}
    c2 = _do_connect_nodes(new_path, dst.path, 0, idx)
    if not c2.get("ok"):
        node_new = _op(new_path)
        if node_new is not None:
            try:
                node_new.destroy()
            except Exception:  # noqa: BLE001
                pass
        try:
            _do_connect_nodes(src.path, dst.path, from_out, idx)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "error": f"wire_insert failed new->dst wire ({c2.get('error')}); restored original wire"}
    return {"ok": True, "path": new_path, "from": src.path, "from_output": from_out,
            "to": dst.path, "to_input": idx, "position": [mx, my]}


def _do_edit_table(path, action="set_cell", row=None, col=None, value=None, values=None,
                   expected_sha256=None):
    """Edit Table DAT cells or rows (set_cell | append_row | delete_row | set_rows | clear) with optional CAS."""
    if not ALLOW_EXEC:
        return code_route_denied("edit_table", ["DAT text"])
    node = _op(path)
    if node is None:
        return {"ok": False, "error": "not found"}
    if not (getattr(node, "isTable", False) or callable(getattr(node, "appendRow", None))):
        return {"ok": False, "error": f"{node.path} is not a Table DAT"}
    current = getattr(node, "text", "") or ""
    if not isinstance(current, str):
        current = current.decode("utf-8", errors="replace")
    if expected_sha256:
        actual = hashlib.sha256(current.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(actual, str(expected_sha256).lower()):
            return {"ok": False,
                    "error": "DAT text changed since the expected_sha256 was computed; re-read and retry",
                    "expected_sha256": str(expected_sha256).lower(),
                    "actual_sha256": actual}
    act = str(action or "set_cell").strip().lower()
    try:
        if act == "set_cell":
            if row is None or col is None:
                return {"ok": False, "error": "action='set_cell' requires 'row' and 'col'"}
            if value is None:
                return {"ok": False, "error": "action='set_cell' requires 'value'"}
            r_key = int(row) if isinstance(row, int) and not isinstance(row, bool) else row
            c_key = int(col) if isinstance(col, int) and not isinstance(col, bool) else col
            node[r_key, c_key] = str(value)
        elif act == "append_row":
            if not isinstance(values, list):
                return {"ok": False, "error": "action='append_row' requires list 'values'"}
            if int(getattr(node, "numRows", 0) or 0) + 1 > MAX_ROWS:
                return {"ok": False, "error": f"table would exceed MAX_ROWS ({MAX_ROWS})"}
            node.appendRow([str(x) for x in values])
        elif act == "delete_row":
            if row is None:
                return {"ok": False, "error": "action='delete_row' requires 'row'"}
            r_key = int(row) if isinstance(row, int) and not isinstance(row, bool) else row
            node.deleteRow(r_key)
        elif act == "set_rows":
            if not isinstance(values, list) or not all(isinstance(r, list) for r in values):
                return {"ok": False, "error": "action='set_rows' requires 2D list 'values'"}
            if len(values) > MAX_ROWS:
                return {"ok": False, "error": f"too many rows: {len(values)} > {MAX_ROWS} (TD_MCP_MAX_ROWS)"}
            est_bytes = sum(len("\t".join(str(x) for x in r).encode("utf-8")) + 1 for r in values)
            if est_bytes > MAX_DAT_BYTES:
                return {"ok": False, "error": f"table data too large: {est_bytes} > {MAX_DAT_BYTES} bytes"}
            node.clear()
            for r in values:
                node.appendRow([str(x) for x in r])
        elif act == "clear":
            node.clear()
        else:
            return {"ok": False, "error": f"unknown action {action!r}; use set_cell, append_row, delete_row, set_rows, or clear"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"edit_table failed: {exc}"}
    stored = getattr(node, "text", "") or ""
    if not isinstance(stored, str):
        stored = stored.decode("utf-8", errors="replace")
    sha = hashlib.sha256(stored.encode("utf-8")).hexdigest()
    _register_dat_undo(node.path, current, stored)
    return {
        "ok": True, "path": node.path, "action": act,
        "numRows": int(getattr(node, "numRows", 0) or 0),
        "numCols": int(getattr(node, "numCols", 0) or 0),
        "sha256": sha,
    }


_INTROSPECT_ALLOWLIST = ("td", "tdu", "app", "project", "ui", "absTime", "root")


def _do_introspect_python(target, pattern=None, include_dunder=False, limit=80):
    """Inspect Python members and docstrings on an allowlisted TD runtime object, class, or operator."""
    import inspect as _inspect
    import sys as _sys
    tgt = str(target or "").strip()
    if not tgt:
        return {"ok": False, "error": "target is required (operator path, td/tdu/app/project/ui/absTime/root, or TD class name)"}
    obj = None
    extra = {}
    if tgt.startswith("/") or tgt in ("*here", "*this"):
        node = _op(tgt)
        if node is None:
            return {"ok": False, "error": f"not found: {tgt}"}
        obj = type(node)
        extra["path"] = node.path
    elif tgt in _INTROSPECT_ALLOWLIST:
        if tgt in globals():
            obj = globals()[tgt]
        elif tgt in _sys.modules:
            obj = _sys.modules[tgt]
    else:
        td_mod = _sys.modules.get("td")
        if td_mod is not None and hasattr(td_mod, tgt):
            obj = getattr(td_mod, tgt)
        else:
            tdu_obj = globals().get("tdu")
            if tdu_obj is not None and hasattr(tdu_obj, tgt):
                obj = getattr(tdu_obj, tgt)
    if obj is None:
        return {"ok": False,
                "error": f"invalid introspection target {target!r}; use an operator path, "
                         f"one of {', '.join(_INTROSPECT_ALLOWLIST)}, or a class on td/tdu"}
    cls = obj if _inspect.isclass(obj) or _inspect.ismodule(obj) else type(obj)
    pat = str(pattern).lower() if pattern else ""
    lim = max(1, min(int(limit or 80), 200))
    members = []
    for name in sorted(dir(obj)):
        if not include_dunder and name.startswith("__") and name.endswith("__"):
            continue
        if pat and pat not in name.lower():
            continue
        attr = getattr(cls, name, None)
        if _inspect.isclass(attr):
            kind = "class"
        elif isinstance(attr, property) or type(attr).__name__ in ("getset_descriptor", "member_descriptor"):
            kind = "property"
        elif callable(attr):
            kind = "method"
        else:
            kind = "attribute"
        sig = None
        if kind in ("method", "class"):
            try:
                sig = str(_inspect.signature(attr))
            except Exception:  # noqa: BLE001
                sig = None
        doc = ""
        raw_doc = getattr(attr, "__doc__", None)
        if isinstance(raw_doc, str) and raw_doc.strip():
            doc = raw_doc.strip().splitlines()[0][:200]
        row = {"name": name, "kind": kind}
        if sig:
            row["signature"] = sig
        if doc:
            row["doc"] = doc
        members.append(row)
        if len(members) >= lim:
            break
    out = {"ok": True, "target": tgt, "class_name": getattr(cls, "__name__", type(obj).__name__),
           "count": len(members), "members": members}
    if _inspect.isclass(cls):
        out["mro"] = [c.__name__ for c in cls.__mro__[:8]]
    out.update(extra)
    return out


def _palette_dir():
    """Locate TouchDesigner's built-in Samples/Palette directory."""
    try:
        sf = str(getattr(app, "samplesFolder", "") or "")  # noqa: F821
    except Exception:  # noqa: BLE001
        sf = ""
    if sf:
        cand = os.path.join(sf, "Palette")
        if os.path.isdir(cand):
            return cand
    return None


def _scan_palette_toxes(pal_dir):
    items = []
    for root_d, _dirs, files in os.walk(pal_dir):
        for fn in sorted(files):
            if not fn.lower().endswith(".tox"):
                continue
            full = os.path.join(root_d, fn)
            rel = os.path.relpath(full, pal_dir).replace("\\", "/")
            folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
            stem = fn[:-4]
            pal_id = rel[:-4]
            try:
                size = os.path.getsize(full)
            except OSError:
                size = None
            items.append({"palette": pal_id, "name": stem, "folder": folder,
                          "file": full.replace("\\", "/"), "size_bytes": size})
    items.sort(key=lambda x: x["palette"].lower())
    return items


def _do_list_palette(query=None, folder=None, limit=50):
    """List built-in TouchDesigner Palette .tox components from app.samplesFolder/Palette."""
    pal_dir = _palette_dir()
    if not pal_dir:
        return {"ok": False, "error": "TouchDesigner Palette folder not found (app.samplesFolder unavailable)"}
    items = _scan_palette_toxes(pal_dir)
    if folder:
        fl = str(folder).strip().lower()
        items = [it for it in items if fl in it["folder"].lower()]
    if query:
        ql = str(query).strip().lower()
        items = [it for it in items if ql in it["palette"].lower() or ql in it["name"].lower()]
    lim = max(1, min(int(limit or 50), 200))
    total = len(items)
    return {"ok": True, "palette_dir": pal_dir.replace("\\", "/"),
            "total": total, "count": min(total, lim), "items": items[:lim]}


def _do_load_tox(parent_path="/project1", file_path=None, palette=None, name=None,
                 nodeX=None, nodeY=None):
    """Load a local .tox file or built-in Palette component into parent_path (requires ALLOW_EXEC=1)."""
    if not ALLOW_EXEC:
        return code_route_denied("load_tox", ["external .tox"])
    if not file_path and not palette:
        return {"ok": False, "error": "either file_path or palette is required"}
    source_label = ""
    if palette:
        pal_str = str(palette).strip().replace("\\", "/")
        if ".." in pal_str.split("/") or os.path.isabs(pal_str):
            return {"ok": False, "error": f"invalid palette identifier: {palette!r}"}
        pal_dir = _palette_dir()
        if not pal_dir:
            return {"ok": False, "error": "TouchDesigner Palette folder not found"}
        if pal_str.lower().endswith(".tox"):
            pal_str = pal_str[:-4]
        items = _scan_palette_toxes(pal_dir)
        match = next((it for it in items if it["palette"].lower() == pal_str.lower()), None)
        if match is None:
            match = next((it for it in items if it["name"].lower() == pal_str.lower()), None)
        if match is None:
            return {"ok": False, "error": f"palette component not found: {palette!r}"}
        resolved = match["file"]
        source_label = "palette:" + match["palette"]
    else:
        resolved = os.path.abspath(str(file_path))
        if not resolved.lower().endswith(".tox"):
            return {"ok": False, "error": f"file_path must end with .tox: {file_path!r}"}
        if not os.path.isfile(resolved):
            return {"ok": False, "error": f".tox file not found: {resolved}"}
        source_label = resolved.replace("\\", "/")
    parent = _op(parent_path)
    if parent is None or not getattr(parent, "isCOMP", False):
        return {"ok": False, "error": f"parent not found or not a COMP: {parent_path}"}
    before = {c.name: c for c in (getattr(parent, "children", None) or [])}
    try:
        loaded = parent.loadTox(resolved)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"loadTox failed: {exc}"}
    if loaded is None:
        after = [c for c in (getattr(parent, "children", None) or []) if c.name not in before]
        loaded = after[0] if after else None
    if loaded is None:
        return {"ok": False, "error": f"loadTox returned no operator for {source_label}"}
    if name:
        try:
            loaded.name = str(name)
        except Exception:  # noqa: BLE001
            pass
    if nodeX is not None or nodeY is not None:
        try:
            if nodeX is not None:
                loaded.nodeX = int(nodeX)
            if nodeY is not None:
                loaded.nodeY = int(nodeY)
        except Exception:  # noqa: BLE001
            pass
    return {
        "ok": True, "path": loaded.path, "name": loaded.name,
        "op_type": _op_type(loaded), "source": source_label,
        "child_count": len(list(getattr(loaded, "children", None) or [])),
    }


def _instances_file():
    base = os.environ.get("TD_MCP_HOME") or os.path.join(os.path.expanduser("~"), ".td_mcp")
    return os.path.join(base, "instances.json")


def _register_instance(port):
    fp = _instances_file()
    key = f"127.0.0.1:{int(port)}"
    try:
        td_build = str(app.build)  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        td_build = None
    try:
        proj_name = os.path.join(str(project.folder), str(project.name)) if project.folder else str(project.name)  # noqa: F821
    except Exception:  # noqa: BLE001
        proj_name = None
    now = time.time()
    entry = {
        "host": "127.0.0.1", "port": int(port), "pid": os.getpid(),
        "project": proj_name, "td_build": td_build,
        "bridge_version": BRIDGE_VERSION, "started_at": now, "updated_at": now,
    }
    with _registry_lock:
        try:
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            data = {}
            if os.path.exists(fp):
                try:
                    with open(fp, encoding="utf-8") as fh:
                        loaded = json.load(fh)
                    if isinstance(loaded, dict):
                        data = loaded
                except (OSError, ValueError):
                    data = {}
            data[key] = entry
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, fp)
        except OSError:
            pass


def _unregister_instance(port):
    fp = _instances_file()
    key = f"127.0.0.1:{int(port)}"
    with _registry_lock:
        try:
            if not os.path.exists(fp):
                return
            with open(fp, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or key not in data:
                return
            del data[key]
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, fp)
        except (OSError, ValueError):
            pass


def start():
    global _server, _thread
    if _server is not None:
        debug("td_mcp already running")
        return
    reload_settings()
    # A previous load of this DAT may still hold the port (link-mode reload).
    for srv in _orphaned_servers(TD_MCP_PORT):
        debug("stopping a bridge left running by a previous load of this DAT")
        _shutdown_server(srv)
    global _MAIN_THREAD
    # start() is called from the Execute DAT or the Textport: this IS the
    # main thread. pump() re-asserts it on every frame.
    _MAIN_THREAD = threading.current_thread()
    # Read here, on the main thread, what the HTTP thread needs later.
    _remember_bridge_dir()
    _install_textport_tee()
    try:
        host = f"TouchDesigner {app.build}"  # noqa: F821 - TD global
    except Exception:  # noqa: BLE001
        host = "an unknown host"
    print(f"[td_mcp] bridge v{BRIDGE_VERSION} on {host}")
    print(f"[td_mcp] auth token: {AUTH_TOKEN}")
    if PROTECTED:
        print(f"[td_mcp] protected paths: {PROTECTED}")
    if not ALLOW_EXEC:
        print("[td_mcp] execute_python DISABLED (TD_MCP_ALLOW_EXEC=0)")
    _server = _BridgeServer(("127.0.0.1", TD_MCP_PORT), _Handler)
    _Handler.AUTH_TOKEN = AUTH_TOKEN  # set auth token on handler class
    # Put TouchDesigner's main window on the chosen screen once it exists.
    _queue_placement(main=True, seconds=20.0)
    # Stamp before serving, so no request can read an unstamped server.
    _server.td_mcp_started_at = time.time()
    _server.td_mcp_version = BRIDGE_VERSION
    _register_instance(TD_MCP_PORT)
    _thread = threading.Thread(target=_server.serve_forever, daemon=True)
    _thread.start()
    debug(f"td_mcp bridge v{BRIDGE_VERSION} started on http://127.0.0.1:{_server.server_address[1]}")


def stop():
    global _server, _thread
    # `_server` is None after a link-mode reload even though a server from
    # the previous module load is still up; adopt it so Restart works.
    targets = [_server] if _server is not None else _orphaned_servers(TD_MCP_PORT)
    if not targets:
        _unregister_instance(TD_MCP_PORT)
        _remove_textport_tee()
        return
    for srv in targets:
        _shutdown_server(srv)
    _server = None
    _thread = None
    _unregister_instance(TD_MCP_PORT)
    _remove_textport_tee()
    debug("td_mcp bridge stopped")


def status():
    pump_age = (time.time() - _last_pump) if _last_pump else None
    return {"running": _server is not None, "port": TD_MCP_PORT,
            "version": BRIDGE_VERSION,
            "auth_token": AUTH_TOKEN, "allow_exec": ALLOW_EXEC,
            "exec_mode": EXEC_MODE,
            "pump_alive": pump_age is not None and pump_age < PUMP_STALL_SECONDS,
            "timeline_playing": _last_pump_playing,
            "pump_age_seconds": None if pump_age is None else round(pump_age, 3),
            "queued": _JOBS.qsize()}
