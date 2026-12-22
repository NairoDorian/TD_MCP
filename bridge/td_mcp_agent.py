"""td_mcp_agent — run an autonomous building agent directly inside TouchDesigner.

This script runs a zero-dependency OpenAI-compatible agent loop (supporting
Gemini, Ollama, and OpenAI). It allows a Text DAT inside TouchDesigner to
send natural-language requests, get tool-calling decisions from the model,
and execute those decisions locally via the bridge.

New in v2.0:
- Task planning & decomposition (plan → execute → verify → replan)
- Interactive clarification (asks questions when ambiguous)
- Session memory & persistence (save/load session state)
- Parallel tool execution for independent operations
- Smarter error recovery with fallback strategies

Requirements:
- The bridge must be running (e.g. start it in your session).
- For Gemini: Set GEMINI_API_KEY environment variable.
- For Ollama: Ensure Ollama is running on localhost:11434.
"""

import os
import json
import base64
import time
import uuid
import threading
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Any

# Default connection settings to the local bridge
DEFAULT_BRIDGE_PORT = 9980
DEFAULT_HOST = "127.0.0.1"

# Session persistence
SESSION_DIR = os.path.join(os.path.expanduser("~"), ".td_mcp", "sessions")
os.makedirs(SESSION_DIR, exist_ok=True)

# Parallel executor for independent bridge tool calls
_PARALLEL_EXECUTOR = ThreadPoolExecutor(max_workers=8)

# Recovery hints (self-healing guidance on tool failure). Falls back to a
# minimal inline implementation if td_mcp is not importable.
try:
    from td_mcp.tools.recovery import recovery_hint as _recovery_hint
except Exception:  # pragma: no cover - td_mcp may be unavailable in some TD contexts
    def _recovery_hint(tool, error):
        return {
            "cause": "Unrecognized error from the bridge or TouchDesigner.",
            "action": "Inspect the raw error, then use describe_td_tools / get_errors to gather context before retrying.",
            "next_tools": ["describe_td_tools", "get_errors"],
        }


# ---------------------------------------------------------------------------
# Tool Schemas (OpenAI-compatible function definitions)
# ---------------------------------------------------------------------------
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "create_node",
            "description": "Create a TouchDesigner node of a specific type at a path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Parent path (e.g., /project1 or *here)"},
                    "type": {"type": "string", "description": "Operator type (e.g., CircleTOP, NoiseTOP, WaveCHOP)"},
                    "name": {"type": "string", "description": "Optional custom name"},
                    "nodeX": {"type": "integer", "description": "Optional explicit X position (auto-laid-out if omitted)"},
                    "nodeY": {"type": "integer", "description": "Optional explicit Y position (auto-laid-out if omitted)"}
                },
                "required": ["path", "type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_node",
            "description": "Delete a TouchDesigner node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node to delete"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_parameters",
            "description": "Set parameters for a TouchDesigner node. Values are normally scalars, but a parameter can also be a dict: {\"expr\": \"me.time\"} to set an expression, or {\"pulse\": true} to pulse a button parameter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "params": {"type": "object", "description": "Key-value map of parameters to set (e.g., {'post': 0.95})"}
                },
                "required": ["path", "params"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_parameters",
            "description": "Get parameter names and values for a node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_errors",
            "description": "Get compilation or cook errors for a node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "execute_python",
            "description": "Execute arbitrary python code in TouchDesigner. Use this when high-level tools do not suffice.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Python code block to execute"}
                },
                "required": ["code"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_nodes",
            "description": "List child nodes of a path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the parent COMP (e.g., /project1)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "project_info",
            "description": "Get global TouchDesigner project version, FPS, and file name.",
            "parameters": {
                "type": "object",
                "properties": {}
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "capture_viewport",
            "description": "Capture node viewport and return is_black/is_flat verdict.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node to capture"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_chop",
            "description": "Read channel values from a CHOP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the CHOP"},
                    "channel": {"type": "string", "description": "Optional single channel name"},
                    "samples": {"type": "integer", "description": "Max samples to read (default 10)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_top",
            "description": "Read resolution from a TOP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the TOP"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_dat",
            "description": "Read text/rows from a DAT.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the DAT"},
                    "rows": {"type": "integer", "description": "Max rows to read (default 10)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "build_and_verify",
            "description": "Create -> verify (errors) -> preview (viewport verdict) loop for a node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Parent path"},
                    "op_type": {"type": "string", "description": "Operator type (e.g., MovieFileInTOP)"},
                    "params": {"type": "object", "description": "Optional parameters to set"}
                },
                "required": ["path", "op_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "scan_network",
            "description": "Recursively scan the TouchDesigner network topology, collecting connections and parameters.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Start path to scan (e.g. *here)"},
                    "depth": {"type": "integer", "description": "Max depth to scan (default 3)"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "connect_nodes",
            "description": "Wire one TouchDesigner node's output into another node's input.",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_path": {"type": "string", "description": "Path to the source node"},
                    "to_path": {"type": "string", "description": "Path to the destination node"},
                    "from_output": {"type": "integer", "description": "Source output index (default 0)"},
                    "to_input": {"type": "integer", "description": "Destination input index (default 0)"}
                },
                "required": ["from_path", "to_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "rename_node",
            "description": "Rename a TouchDesigner node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "new_name": {"type": "string", "description": "New name for the node"}
                },
                "required": ["path", "new_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "copy_node",
            "description": "Copy a node into another parent COMP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node to copy"},
                    "new_parent": {"type": "string", "description": "Path to the destination COMP"},
                    "new_name": {"type": "string", "description": "Optional new name"}
                },
                "required": ["path", "new_parent"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "auto_layout",
            "description": "Automatically arrange all child nodes in a COMP in a clean left-to-right or top-down grid.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the parent COMP"},
                    "direction": {"type": "string", "description": "'left-right' (default) or 'top-down'"},
                    "spacing_x": {"type": "integer", "description": "Horizontal spacing in pixels (default 200)"},
                    "spacing_y": {"type": "integer", "description": "Vertical spacing in pixels (default 200)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_node",
            "description": "Get detailed info about one node: type, path, connections, non-default params, errors, and position.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_node_color",
            "description": "Set the display color of a node to visually organise the network.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "r": {"type": "number", "description": "Red channel 0..1"},
                    "g": {"type": "number", "description": "Green channel 0..1"},
                    "b": {"type": "number", "description": "Blue channel 0..1"}
                },
                "required": ["path", "r", "g", "b"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "save_tox",
            "description": "Save a COMP operator as a reusable .tox component file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the COMP to save"},
                    "file_path": {"type": "string", "description": "Optional output .tox path (defaults to a free name in the temp dir)"},
                    "overwrite": {"type": "boolean", "description": "Replace an existing file (refused otherwise)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_node_comment",
            "description": "Annotate a node with a comment and/or tags for documentation and visual grouping.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "comment": {"type": "string", "description": "Comment text to attach"},
                    "tags": {"type": "string", "description": "Comma-separated tags or a list of tags"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "map_network",
            "description": "Emit a Graphviz DOT graph of the active network showing node connections, positions, and topology for spatial reasoning.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the parent COMP (*here for current)"},
                    "depth": {"type": "integer", "description": "Max depth to traverse (default 2)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "disconnect_nodes",
            "description": "Break the wire from one node's output into another node's input.",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_path": {"type": "string", "description": "Path to the source node"},
                    "to_path": {"type": "string", "description": "Path to the destination node"},
                    "to_input": {"type": "integer", "description": "Destination input index (default 0)"}
                },
                "required": ["from_path", "to_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_connections",
            "description": "Return a normalized wiring map (inputs + outputs) for a node.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "exec_node_method",
            "description": "Call a method on a node (e.g. cook, reset, or pulse a parameter). Accepts optional positional args.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "method": {"type": "string", "description": "Method name to call"},
                    "args": {"type": "array", "description": "Optional positional arguments"}
                },
                "required": ["path", "method"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "snapshot_network",
            "description": "Durable checkpoint: save a COMP to a temp .tox that survives the undo stack.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the COMP to checkpoint"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "restore_network",
            "description": "Restore a checkpoint .tox (from snapshot_network) into a parent COMP.",
            "parameters": {
                "type": "object",
                "properties": {
                    "snapshot": {"type": "string", "description": "Snapshot .tox path returned by snapshot_network"},
                    "target_parent": {"type": "string", "description": "Parent COMP to load into (default *here)"}
                },
                "required": ["snapshot"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_performance",
            "description": "Rank child cook times (CPU/GPU) to surface performance hotspots.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the parent COMP"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "validate_network",
            "description": "Scene-contract check: flags nodes left at the origin (0,0), overlapping nodes, and cook errors.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the parent COMP (*here for current)"},
                    "depth": {"type": "integer", "description": "Max depth to traverse (default 2)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_flags",
            "description": "Toggle node flags like bypass, viewer, or excludeFromCook.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "flags": {"type": "object", "description": "Map of flag name to bool, e.g. {\"bypass\": true}"}
                },
                "required": ["path", "flags"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "find_nodes",
            "description": "Search the network descendants by name substring and/or operator type.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Parent path to search under (*here)"},
                    "query": {"type": "string", "description": "Substring to match in node names"},
                    "type": {"type": "string", "description": "Operator type substring to match (e.g. 'CHOP')"},
                    "depth": {"type": "integer", "description": "Max search depth (default 4)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_node_position",
            "description": "Move a single node to an explicit grid position (x, y).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "x": {"type": "integer", "description": "Grid X position"},
                    "y": {"type": "integer", "description": "Grid Y position"}
                },
                "required": ["path", "x", "y"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "timeline",
            "description": "Control the global timeline: play / pause / toggle / frame / seek / rate.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "One of play, pause, toggle, frame, seek, rate"},
                    "value": {"type": "number", "description": "Frame number, seconds to seek, or FPS for rate"}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "export_recipe",
            "description": "Serialize a subnetwork into a portable JSON blueprint for repeatable builds.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the root COMP to export"},
                    "depth": {"type": "integer", "description": "Max depth to export (default 3)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "import_recipe",
            "description": "Rebuild a blueprint (from export_recipe) under a parent COMP to clone a network.",
            "parameters": {
                "type": "object",
                "properties": {
                    "recipe": {"type": "object", "description": "The JSON blueprint returned by export_recipe"},
                    "target_parent": {"type": "string", "description": "Parent COMP to build into (default *here)"}
                },
                "required": ["recipe"]
            }
        }
    },
    # ------------------------------------------------------------------
    # Bridge tools the agent could previously not see/call.
    # Argument names match the bridge _DISPATCH keys exactly so the
    # LLM's args reach the handler unmodified.
    # ------------------------------------------------------------------
    {
        "type": "function",
        "function": {
            "name": "batch",
            "description": "Execute multiple bridge tool calls in a single round-trip.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ops": {"type": "array", "description": "List of {tool, args} objects to run"}
                },
                "required": ["ops"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "bind_parameter_expression",
            "description": "Bind a parameter expression and report eval errors.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "param": {"type": "string", "description": "Parameter name"},
                    "expression": {"type": "string", "description": "Python expression to bind"}
                },
                "required": ["path", "param", "expression"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "clear_script_errors",
            "description": "Clear a node's script errors. They persist until cleared, so call this after fixing code before re-verifying.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "recurse": {"type": "boolean", "description": "Recurse into children"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "describe_td_tools",
            "description": "List bridge capabilities, version, and configuration.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "diff_chop",
            "description": "Compare two CHOPs channel-by-channel and report min/max/mean/std deltas.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the first CHOP"},
                    "other_path": {"type": "string", "description": "Path to the second CHOP"},
                    "channel": {"type": "string", "description": "Optional channel name"}
                },
                "required": ["path", "other_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "describe_op_type",
            "description": "Parameter names, styles, defaults and menu tokens for an operator TYPE "
                           "before creating it. Call once per unfamiliar type instead of guessing "
                           "names (Blur TOP amount is 'size', Noise TOP monochrome is 'mono').",
            "parameters": {
                "type": "object",
                "properties": {
                    "op_type": {"type": "string", "description": "TD class name, e.g. noiseTOP, lfoCHOP"},
                    "pattern": {"type": "string", "description": "Optional name/label glob, e.g. 'resol' or '*color*'"},
                    "page": {"type": "string", "description": "Optional parameter page, e.g. 'Noise'"}
                },
                "required": ["op_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ui_state",
            "description": "What the user is looking at: network per editor pane, current/selected operators, operator under the mouse, window, monitors.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "move_window",
            "description": "Move TouchDesigner's window (window='td') or an operator's viewer to a display ('165hz', 'primary', 'secondary').",
            "parameters": {
                "type": "object",
                "properties": {"window": {"type": "string", "description": "'td' or an operator path"},
                               "monitor": {"type": "string", "description": "'165hz' | 'primary' | 'secondary' | 'DISPLAY1' | 'index:N'"}},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "open_viewer",
            "description": "Open (or bring to the front) an operator's floating viewer window so the user sees it; close=true closes it.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Operator path"}, "close": {"type": "boolean", "description": "Close instead of open"}},
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "show_in_editor",
            "description": "Move the network editor to an operator, select and frame it, and show a message in the status bar.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Operator path"}, "message": {"type": "string", "description": "Status bar text"}},
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot",
            "description": "Capture what is on screen: an operator's viewer window (path) or TouchDesigner's window (target='td'). Not available inside the in-TD agent's main-thread loop.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Operator whose viewer to capture"}, "target": {"type": "string", "description": "viewer | td | desktop | monitor:N"}},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "build_network",
            "description": "Build a whole network in one call (one undo step): create, set "
                           "parameters, wire, set flags, auto-place, report errors.",
            "parameters": {
                "type": "object",
                "properties": {
                    "spec": {"type": "object", "description": "{'operators': [{'name', 'type', "
                             "'parameters', 'inputs': [source|null], 'flags'}], 'connections': []}"},
                    "target_parent": {"type": "string", "description": "COMP to build in"},
                    "replace": {"type": "boolean", "description": "Overwrite same-named operators"}
                },
                "required": ["spec"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "health",
            "description": "What TouchDesigner does not call an error: dead expressions and binds, failed extensions, cooking off, bypassed and never-cooked operators, a paused timeline, plus errors and warnings. Run before saying a network works.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Network to check (default /project1)"},
                    "seconds": {"type": "number", "description": "Sampling window, default 0.5"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "annotate",
            "description": "List, create, update or delete network annotations (comments, network boxes). They are invisible to list_nodes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "create", "update", "delete"]},
                    "path": {"type": "string", "description": "The network (list/create) or the annotation (update/delete)"},
                    "mode": {"type": "string", "enum": ["annotate", "comment", "networkbox"]},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "around": {"type": "array", "items": {"type": "string"}, "description": "Operator names to frame"},
                    "rect": {"type": "array", "items": {"type": "number"}, "description": "[x, y, w, h]"},
                    "color": {"type": "array", "items": {"type": "number"}, "description": "[r, g, b] 0-1"},
                    "name": {"type": "string"}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "edit_custom_parameters",
            "description": "List, add, update, or remove custom parameters/pages on a COMP (names match ^[A-Z][a-z0-9]*$, primitive defaults only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "COMP path"},
                    "action": {"type": "string", "enum": ["list", "add", "update", "remove", "remove_page"]},
                    "page": {"type": "string"},
                    "name": {"type": "string"},
                    "style": {"type": "string"},
                    "label": {"type": "string"},
                    "default": {"type": ["number", "string", "boolean"]},
                    "val": {"type": ["number", "string", "boolean"]},
                    "min": {"type": "number"},
                    "max": {"type": "number"},
                    "menu_names": {"type": "array", "items": {"type": "string"}},
                    "menu_labels": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["path", "action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_network",
            "description": "Zero-cook search across operator names, comments, parameters, DAT text, and tags under path.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "pattern": {"type": "string"},
                    "scope": {"type": "string", "enum": ["all", "name", "comment", "par", "dat", "tags"]},
                    "depth": {"type": "integer"},
                    "ignore_case": {"type": "boolean"},
                    "max_hits": {"type": "integer"}
                },
                "required": ["pattern"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "reinit_extensions",
            "description": "Call initializeExtensions() on a COMP and report any scriptErrors(). Requires TD_MCP_ALLOW_EXEC=1.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "COMP path"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_dialogs",
            "description": "List non-main, non-viewer dialog windows owned by this TouchDesigner process (runs on HTTP thread even when main thread is stalled).",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "dismiss_dialog",
            "description": "Post close/ok/cancel to a modal dialog owned by this TouchDesigner process (runs on HTTP thread; refuses main window and viewers).",
            "parameters": {
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer"},
                    "title": {"type": "string"},
                    "action": {"type": "string", "enum": ["close", "ok", "cancel"]}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_textport",
            "description": "Read recent buffered stdout/stderr lines from TouchDesigner's Textport (HTTP-thread safe).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tail": {"type": "integer"},
                    "stream": {"type": "string", "enum": ["all", "stdout", "stderr"]},
                    "pattern": {"type": "string"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "clear_textport",
            "description": "Clear the bridge's buffered Textport ring buffer (HTTP-thread safe).",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "undo",
            "description": "Inspect or step TouchDesigner's global undo/redo stack (status | undo | redo).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "undo", "redo"]},
                    "steps": {"type": "integer"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_dependencies",
            "description": "Zero-cook impact analysis: upstream/downstream wires, docking, and parameter/expression/bind references.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "direction": {"type": "string", "enum": ["upstream", "downstream", "both"]},
                    "depth": {"type": "integer"},
                    "scope": {"type": "string"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "save_project",
            "description": "Save the active TouchDesigner project safely (.toe) with optional incremental numbering.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "incremental": {"type": "boolean"},
                    "overwrite": {"type": "boolean"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "capture_grid",
            "description": "Capture 1..9 operators and stitch them into a single labelled PNG contact sheet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "cols": {"type": "integer"},
                    "tile_width": {"type": "integer"}
                },
                "required": ["paths"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "wire_insert",
            "description": "Create an operator at the midpoint between two connected siblings and splice it into their wire.",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_path": {"type": "string"},
                    "to_path": {"type": "string"},
                    "op_type": {"type": "string"},
                    "name": {"type": "string"},
                    "to_input": {"type": "integer"}
                },
                "required": ["from_path", "to_path", "op_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "pulse_parameter",
            "description": "Pulse a pulse-type parameter (reset, reload, start).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "param": {"type": "string", "description": "Pulse parameter name, e.g. resetpulse"}
                },
                "required": ["path", "param"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_parameter_info",
            "description": "Full per-parameter schema: label/value/mode/default/page/style/bounds/menu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node"},
                    "names": {"type": "string", "description": "Comma-separated parameter names (empty = all)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_resource",
            "description": "Read a td:// resource (node, chop, errors, project).",
            "parameters": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string", "description": "Resource URI, e.g. td://node/project1/foo"}
                },
                "required": ["uri"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "observe",
            "description": "Capture a still AND judge whether the render is moving across frames (is_static verdict).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node/viewer"},
                    "frames": {"type": "integer", "description": "Frames to sample (default 3, max 12)"},
                    "strip": {"type": "boolean", "description": "If true, stitch sampled frames into a horizontal filmstrip PNG"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_pop",
            "description": "Read a POP: attribute metadata always; values only when point count is small enough.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the POP"},
                    "attribute": {"type": "string", "description": "Optional attribute name"},
                    "format": {"type": "string", "description": "stats (default), values, or meta"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_dat_text",
            "description": "Set a DAT's text with optional SHA-256 optimistic concurrency guard.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the DAT"},
                    "text": {"type": "string", "description": "Text to write"},
                    "expected_sha256": {"type": "string", "description": "Optional SHA-256 of current text for CAS"},
                    "mode": {"type": "string", "enum": ["replace", "append", "patch"]},
                    "find": {"type": "string", "description": "Substring to replace when mode='patch'"},
                    "replace": {"type": "string", "description": "Replacement text when mode='patch'"}
                },
                "required": ["path", "text"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "caption_viewport",
            "description": "Capture a node's viewport and use a vision-capable model to describe the render and detect problems (black/flat/broken/shader errors). Returns the caption text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the node/viewer to capture"},
                    "query": {"type": "string", "description": "What to look for (default: describe the render and report visual problems)"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_start",
            "description": "Start recording a macro (sequence of tool calls) for later replay.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_stop",
            "description": "Stop recording the current macro.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_save",
            "description": "Save the recorded macro to a JSON file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional output file path (defaults to temp dir)"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_load",
            "description": "Load a macro from a JSON file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the macro JSON file"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_replay",
            "description": "Replay a recorded macro by executing its steps sequentially.",
            "parameters": {
                "type": "object",
                "properties": {
                    "delay": {"type": "number", "description": "Optional delay between steps in seconds"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "macro_status",
            "description": "Get the current macro recorder status (recording/step count).",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "plan_task",
            "description": "Create a step-by-step execution plan for a complex task before executing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "High-level goal description"},
                    "context": {"type": "string", "description": "Current network context from scan_network"},
                    "max_steps": {"type": "integer", "description": "Maximum plan steps (default 10)", "default": 10}
                },
                "required": ["goal"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ask_clarification",
            "description": "Ask the user a clarifying question when the request is ambiguous.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "The clarifying question to ask"},
                    "options": {"type": "array", "items": {"type": "string"}, "description": "Predefined options for the user"},
                    "default": {"type": "integer", "description": "Default option index", "default": 0}
                },
                "required": ["question"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "save_session",
            "description": "Save the current agent session (history, macros, context) to a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Optional session ID"},
                    "path": {"type": "string", "description": "Optional output file path"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "load_session",
            "description": "Load a previously saved agent session.",
            "parameters": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "Session ID to load"},
                    "path": {"type": "string", "description": "Path to the session file"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "edit_table",
            "description": "Edit cells or rows of a Table DAT (set_cell | append_row | delete_row | set_rows | clear) with optional CAS and ui.undo callback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the Table DAT"},
                    "action": {"type": "string", "enum": ["set_cell", "append_row", "delete_row", "set_rows", "clear"]},
                    "row": {"type": ["integer", "string"], "description": "Row index or key"},
                    "col": {"type": ["integer", "string"], "description": "Column index or header"},
                    "value": {"type": ["string", "number", "boolean"], "description": "Cell value for set_cell"},
                    "values": {"type": "array", "description": "Row list (append_row) or 2D list (set_rows)"},
                    "expected_sha256": {"type": "string", "description": "Optional CAS SHA-256 of current DAT text"}
                },
                "required": ["path", "action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "introspect_python",
            "description": "Inspect Python members, signatures, and docstrings on an operator path, allowlisted TD global, or class on td/tdu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Operator path, td/tdu/app/project/ui/absTime/root, or TD class name"},
                    "pattern": {"type": "string", "description": "Optional substring filter"},
                    "include_dunder": {"type": "boolean", "description": "Include __dunder__ members"},
                    "limit": {"type": "integer", "description": "Maximum members to return (max 200)"}
                },
                "required": ["target"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_palette",
            "description": "List built-in TouchDesigner Palette .tox components from app.samplesFolder/Palette.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional substring filter on palette name"},
                    "folder": {"type": "string", "description": "Optional substring filter on folder"},
                    "limit": {"type": "integer", "description": "Maximum items to return (max 200)"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "load_tox",
            "description": "Load a local .tox file or built-in Palette component into parent_path (requires ALLOW_EXEC=1).",
            "parameters": {
                "type": "object",
                "properties": {
                    "parent_path": {"type": "string", "description": "Parent COMP path"},
                    "file_path": {"type": "string", "description": "Local .tox file path"},
                    "palette": {"type": "string", "description": "Palette component ID (e.g. Tools/probe)"},
                    "name": {"type": "string", "description": "Optional name for loaded COMP"},
                    "nodeX": {"type": "integer", "description": "Optional X position"},
                    "nodeY": {"type": "integer", "description": "Optional Y position"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "execute_parallel",
            "description": "Execute multiple independent tool calls in parallel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "calls": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "tool": {"type": "string"},
                                "args": {"type": "object"}
                            },
                            "required": ["tool", "args"]
                        }
                    }
                },
                "required": ["calls"]
            }
        }
    }
]


# ---------------------------------------------------------------------------
# Tool Execution Helper (talks to local bridge over HTTP)
# ---------------------------------------------------------------------------
def _execute_tool(name, args, port=DEFAULT_BRIDGE_PORT, auth_token=None):
    token = auth_token or os.environ.get("TD_MCP_AUTH_TOKEN")
    url = f"http://{DEFAULT_HOST}:{port}/mcp"
    payload = json.dumps({"tool": name, "args": args or {}}).encode("utf-8")
    headers = {
        "Content-Type": "application/json"
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read().decode('utf-8', 'ignore')}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Multimodal vision captioning (tdmcp copilot_vision / nested `observe`)
# ---------------------------------------------------------------------------
def _vision_request(base_url, api_key, model, text, image_b64, provider):
    """Send a text+image prompt to an OpenAI-compatible vision endpoint."""
    url = f"{base_url}/chat/completions"
    content = [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
    ]
    payload = {"model": model, "messages": [{"role": "user", "content": content}]}
    headers = {"Content-Type": "application/json"}
    if api_key:
        if provider == "gemini":
            headers["api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            resp = json.loads(r.read().decode("utf-8"))
        return resp.get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception as e:  # noqa: BLE001
        return f"[vision error] {e}"


def _caption_viewport(args, port=DEFAULT_BRIDGE_PORT, auth_token=None,
                      provider="gemini", api_key=None, base_url=None, model=None):
    """Capture a node viewer and ask a vision model to describe/critique it."""
    path = args.get("path")
    query = args.get("query") or (
        "Describe this TouchDesigner render. Is it black, flat/single-color, "
        "or visually broken? Report any obvious shader/geometry errors.")
    cap = _execute_tool("capture_viewport", {"path": path, "detail": "normal"},
                        port=port, auth_token=auth_token)
    if not cap.get("ok"):
        return cap
    img_path = cap.get("file")
    if not img_path or not os.path.exists(img_path):
        return {"ok": False, "error": "capture produced no image file"}
    try:
        with open(img_path, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode("ascii")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"image read failed: {e}"}
    caption = _vision_request(base_url, api_key, model, query, img_b64, provider)
    verdict = cap.get("verdict", {})
    return {"ok": True, "caption": caption, "verdict": verdict}


# ---------------------------------------------------------------------------
# Session Memory & Persistence
# ---------------------------------------------------------------------------
class SessionMemory:
    """Persists agent session state across runs (history, context, macros)."""

    def __init__(self, session_id: Optional[str] = None):
        self.session_id = session_id or str(uuid.uuid4())[:8]
        self.path = os.path.join(SESSION_DIR, f"{self.session_id}.json")
        self.history: List[Dict] = []
        self.context: Dict[str, Any] = {}
        self.macros: Dict[str, Any] = {}
        self.created = time.time()
        self.updated = time.time()
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r") as f:
                    data = json.load(f)
                self.history = data.get("history", [])
                self.context = data.get("context", {})
                self.macros = data.get("macros", {})
                self.created = data.get("created", self.created)
                self.updated = data.get("updated", self.updated)
            except Exception:
                pass

    def save(self):
        self.updated = time.time()
        data = {
            "session_id": self.session_id,
            "history": self.history,
            "context": self.context,
            "macros": self.macros,
            "created": self.created,
            "updated": self.updated,
        }
        with open(self.path, "w") as f:
            json.dump(data, f, indent=2)

    def add_interaction(self, user_prompt: str, tool_calls: List[Dict], results: List[Dict]):
        self.history.append({
            "timestamp": time.time(),
            "prompt": user_prompt,
            "tool_calls": tool_calls,
            "results": results,
        })
        if len(self.history) > 50:  # keep last 50
            self.history = self.history[-50:]
        self.save()

    def get_recent_context(self, max_items: int = 5) -> str:
        """Return recent interaction summary for context injection."""
        if not self.history:
            return ""
        items = self.history[-max_items:]
        lines = []
        for h in items:
            lines.append(f"User: {h['prompt'][:100]}")
            for tc in h.get("tool_calls", []):
                lines.append(f"  â†’ {tc.get('name')}({tc.get('args', {})})")
        return "\n".join(lines)


# Global session memory (lazy init)
_SESSION_MEMORY: Optional[SessionMemory] = None


def get_session_memory(session_id: Optional[str] = None) -> SessionMemory:
    global _SESSION_MEMORY
    if _SESSION_MEMORY is None or (session_id and _SESSION_MEMORY.session_id != session_id):
        _SESSION_MEMORY = SessionMemory(session_id)
    return _SESSION_MEMORY


def clear_session_memory():
    global _SESSION_MEMORY
    _SESSION_MEMORY = None

# ---------------------------------------------------------------------------
# Macro Recorder â€” record/replay agent tool sequences (tdmcp macro_recorder)
# ---------------------------------------------------------------------------
class MacroRecorder:
    """Record a sequence of tool calls and replay them deterministically."""

    def __init__(self):
        self.recording = False
        self.steps = []  # list of {"tool": name, "args": {...}}
        self.start_time = None

    def start(self):
        self.recording = True
        self.steps = []
        self.start_time = time.time()
        return {"ok": True, "status": "recording"}

    def stop(self):
        self.recording = False
        duration = time.time() - self.start_time if self.start_time else 0
        return {"ok": True, "status": "stopped", "step_count": len(self.steps), "duration_sec": round(duration, 2)}

    def record(self, tool_name: str, args: dict):
        if not self.recording:
            return
        self.steps.append({"tool": tool_name, "args": args, "ts": time.time() - (self.start_time or time.time())})

    def get_macro(self):
        return {"steps": self.steps, "created": self.start_time}

    def save(self, path=None):
        import tempfile
        out = path or os.path.join(tempfile.gettempdir(), f"td_macro_{int(time.time())}.json")
        with open(out, "w") as f:
            json.dump(self.get_macro(), f, indent=2)
        return {"ok": True, "file": out, "step_count": len(self.steps)}

    def load(self, path):
        with open(path) as f:
            data = json.load(f)
        self.steps = data.get("steps", [])
        return {"ok": True, "step_count": len(self.steps)}

    def replay(self, port=DEFAULT_BRIDGE_PORT, auth_token=None, delay=0.0):
        """Replay recorded steps sequentially."""
        results = []
        for step in self.steps:
            if delay:
                time.sleep(delay)
            res = _execute_tool(step["tool"], step["args"], port=port, auth_token=auth_token)
            results.append({"tool": step["tool"], "args": step["args"], "result": res})
        return {"ok": True, "replayed": len(results), "results": results}


# Global recorder instance
_MACRO_RECORDER = MacroRecorder()


def _macro_start():
    return _MACRO_RECORDER.start()


def _macro_stop():
    return _MACRO_RECORDER.stop()


def _macro_save(path=None):
    return _MACRO_RECORDER.save(path)


def _macro_load(path):
    return _MACRO_RECORDER.load(path)


def _macro_replay(port=DEFAULT_BRIDGE_PORT, auth_token=None, delay=0.0):
    return _MACRO_RECORDER.replay(port=port, auth_token=auth_token, delay=delay)


def _macro_status():
    return {
        "recording": _MACRO_RECORDER.recording,
        "step_count": len(_MACRO_RECORDER.steps),
        "start_time": _MACRO_RECORDER.start_time,
    }


# ---------------------------------------------------------------------------
# New Agent Tool Handlers
# ---------------------------------------------------------------------------
def _plan_task(args, port=DEFAULT_BRIDGE_PORT, auth_token=None,
               provider="gemini", api_key=None, base_url=None, model=None):
    """Generate a task plan using the LLM."""
    goal = args.get("goal", "")
    if not goal:
        return {"ok": False, "error": "goal is required"}

    # Get current network context
    context = ""
    try:
        scan_res = _execute_tool("scan_network", {"path": "*here", "depth": 2}, port=port, auth_token=auth_token)
        if scan_res.get("ok"):
            context = json.dumps(scan_res.get("nodes", []), indent=2)
    except Exception:
        pass

    # Build planning prompt
    tool_list = "\n".join([f"- {t['function']['name']}: {t['function']['description']}" for t in TOOLS_SCHEMA])
    prompt = f"""You are a TouchDesigner network architect. Given a user goal, output a JSON plan.

Each step must be one of the available tool calls. Only use tools from the provided schema.

Output format (JSON only):
{{
  "plan": [
    {{"tool": "tool_name", "args": {{...}}, "reason": "why this step"}},
    ...
  ],
  "estimated_steps": 3,
  "risk_level": "low|medium|high"
}}

Available tools (abbreviated):
{chr(10).join([f"- {t['function']['name']}: {t['function']['description']}" for t in TOOLS_SCHEMA])}

User goal: {goal}

Active network context: {context or "No active network context"}"""

    # Call LLM
    try:
        # Reuse the LLM call logic from chat function
        # Simplified - just use the provider config
        llm_provider = provider.lower()
        if llm_provider == "gemini":
            api_key = api_key or os.environ.get("GEMINI_API_KEY")
            base_url = base_url or "https://generativelanguage.googleapis.com/v1beta/openai"
            model = model or "gemini-2.5-flash"
        elif llm_provider == "ollama":
            base_url = base_url or "http://127.0.0.1:11434/v1"
            model = model or "qwen2.5:3b"
        elif llm_provider == "openai":
            api_key = api_key or os.environ.get("OPENAI_API_KEY")
            base_url = base_url or "https://api.openai.com/v1"
            model = model or "gpt-4o-mini"
        else:
            return {"ok": False, "error": f"Unknown provider {provider}"}

        headers = {"Content-Type": "application/json"}
        if api_key:
            if llm_provider == "gemini":
                headers["api-key"] = api_key
            else:
                headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2
        }
        url = f"{base_url}/chat/completions"
        if llm_provider == "gemini" and "api-key" not in headers:
            url += f"?key={api_key}"

        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            resp = json.loads(r.read().decode("utf-8"))

        content = resp.get("choices", [{}])[0].get("message", {}).get("content", "{}")
        plan = json.loads(content)
        return {"ok": True, "plan": plan}
    except Exception as e:
        return {"ok": False, "error": f"Planning failed: {e}"}


def _ask_clarification(args):
    """Ask the user a clarifying question (blocks until answer)."""
    question = args.get("question", "")
    options = args.get("options")  # optional list of options
    if not question:
        return {"ok": False, "error": "question is required"}

    print(f"\n=== Clarification Needed ===")
    print(f"Question: {question}")
    if options:
        for i, opt in enumerate(options, 1):
            print(f"  {i}. {opt}")
    print("Enter your answer (or option number):")
    try:
        answer = input("> ").strip()
        if options and answer.isdigit():
            idx = int(answer) - 1
            if 0 <= idx < len(options):
                answer = options[idx]
        return {"ok": True, "answer": answer}
    except Exception as e:
        return {"ok": False, "error": f"Input failed: {e}"}


def _save_session(args):
    """Save current session to disk."""
    if isinstance(args, str):
        args = {"session_id": args}
    elif not isinstance(args, dict):
        args = {}
    session_id = args.get("session_id")
    path = args.get("path")
    memory = get_session_memory(session_id)
    if path:
        memory.path = path
    memory.save()
    return {"ok": True, "session_id": memory.session_id, "path": memory.path}


def _load_session(args):
    """Load a session from disk."""
    if isinstance(args, str):
        args = {"session_id": args}
    elif not isinstance(args, dict):
        args = {}
    session_id = args.get("session_id")
    path = args.get("path")
    if not session_id and not path:
        return {"ok": False, "error": "session_id or path required"}
    try:
        if path and not session_id:
            session_id = os.path.splitext(os.path.basename(path))[0]
        memory = get_session_memory(session_id)
        if path:
            memory.path = path
            memory._load()
        return {"ok": True, "session_id": memory.session_id, "history": memory.history, "context": memory.context}
    except Exception as e:
        return {"ok": False, "error": f"Failed to load session: {e}"}


def _execute_parallel(args, port=DEFAULT_BRIDGE_PORT, auth_token=None):
    """Execute multiple independent tool calls in parallel."""
    calls = args.get("calls", [])
    if not calls:
        return {"ok": False, "error": "calls array required"}

    def _run(call):
        tool = call.get("tool")
        try:
            return {"tool": tool, "result": _execute_tool(tool, call.get("args", {}), port=port, auth_token=auth_token)}
        except Exception as e:  # pragma: no cover - _execute_tool surfaces errors as dicts
            return {"tool": tool, "error": str(e)}

    # Preserve call order in the results.
    results = list(_PARALLEL_EXECUTOR.map(_run, calls))
    return {"ok": True, "results": results}


def _execute_with_recovery(tool_name: str, args: Dict, port: int, auth_token: str, max_retries: int = 2) -> Dict:
    """Execute a bridge tool, retrying on failure and attaching a recovery hint."""
    last = None
    for attempt in range(max_retries + 1):
        res = _execute_tool(tool_name, args, port=port, auth_token=auth_token)
        if res.get("ok"):
            return res
        last = res
        if attempt < max_retries:
            print(f"  Tool {tool_name} failed (attempt {attempt + 1}/{max_retries + 1}): "
                  f"{res.get('error')}, retrying...")
    # Final failure: enrich with a structured self-healing hint.
    try:
        last["recovery"] = _recovery_hint(tool_name, last.get("error", ""))
    except Exception:
        pass
    return last


def chat(prompt, provider="gemini", api_key=None, model=None, base_url=None,
         port=DEFAULT_BRIDGE_PORT, auth_token=None, session_id=None):
    """Start an autonomous agent chat session that builds TouchDesigner networks.

    Args:
        prompt: Natural language building request.
        provider: 'gemini' (default), 'ollama' (offline), or 'openai'.
        api_key: LLM API key (if needed; fallbacks to env variables).
        model: Specific model name to override the default.
        base_url: Custom API completion endpoint base URL.
        port: TouchDesigner bridge HTTP port (default 9980).
        auth_token: Authorization token for the bridge.
    """
    # 1. Resolve LLM configuration based on provider
    provider = provider.lower()
    if provider == "gemini":
        api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            print("Error: GEMINI_API_KEY environment variable or api_key parameter is required for Gemini.")
            return
        base_url = base_url or "https://generativelanguage.googleapis.com/v1beta/openai"
        model = model or "gemini-2.5-flash"
    elif provider == "ollama":
        base_url = base_url or "http://127.0.0.1:11434/v1"
        model = model or "qwen2.5:3b"
    elif provider == "openai":
        api_key = api_key or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            print("Error: OPENAI_API_KEY environment variable or api_key parameter is required for OpenAI.")
            return
        base_url = base_url or "https://api.openai.com/v1"
        model = model or "gpt-4o-mini"
    else:
        print(f"Error: Unknown provider {provider}. Supported providers: gemini, ollama, openai")
        return

    # Initialize session memory
    memory = get_session_memory(session_id)
    session_id = memory.session_id
    print(f"Session ID: {session_id}")

    # Load previous context if available
    context_summary = memory.get_recent_context(5)

    # 2. Get active network RAG context (scan_network)
    active_graph = ""
    try:
        scan_res = _execute_tool("scan_network", {"path": "*here", "depth": 2}, port=port, auth_token=auth_token)
        if scan_res.get("ok"):
            active_graph = json.dumps(scan_res.get("nodes"), indent=2)
    except Exception:
        pass

    # 3. System Instructions
    system_prompt = (
        "You are an expert TouchDesigner developer agent. Your goal is to help the user build "
        "and edit their node networks. You have access to real TouchDesigner live-control tools.\n"
        "Rules:\n"
        "1. Prioritize clean layout and wire connections.\n"
        "2. Set parameter values accurately. Common param names are lowercased.\n"
        "3. When referring to the active network, use spatial marker '*here' as the path.\n"
        "4. Always call get_errors on newly created or modified nodes to verify they cook without errors.\n"
        "5. Be concise in your explanations. State clearly what you created.\n"
        "6. After creating multiple nodes, always call auto_layout to arrange them cleanly.\n"
        "7. Use connect_nodes to wire nodes after creating them â€” never leave wires disconnected.\n"
        "8. Use set_node_color to color-code nodes by role: blue for inputs, orange for effects, green for output.\n"
        "9. Use map_network to sanity-check topology/wiring before declaring a task complete.\n"
        "10. After finishing, run validate_network to catch unplaced/overlapping nodes or cook errors.\n"
        "11. For exact wiring, call get_connections; to change a parameter via expression use "
        "set_parameters with a value like {\"expr\": \"me.time\"}, or {\"pulse\": true} to pulse.\n\n"
    )
    if active_graph:
        system_prompt += f"CURRENT ACTIVE NETWORK TOPOLOGY (*here):\n{active_graph}\n\nUse this context to understand existing nodes, their parameter states, and wire connections."
    if context_summary:
        system_prompt += f"\nRECENT SESSION CONTEXT:\n{context_summary}\n"

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt}
    ]

    print(f"\n=== Starting Agent Session [Provider: {provider}, Model: {model}] ===")
    print(f"Prompt: {prompt}")

    # Maximum loop iterations to prevent runaway agents
    max_steps = 20
    for step in range(max_steps):
        print(f"\n--- Agent Loop Step {step + 1} ---")

        # Build payload
        payload = {
            "model": model,
            "messages": messages,
            "tools": TOOLS_SCHEMA
        }

        headers = {
            "Content-Type": "application/json"
        }
        if api_key:
            if provider == "gemini":
                headers["api-key"] = api_key
            else:
                headers["Authorization"] = f"Bearer {api_key}"

        url = f"{base_url}/chat/completions"
        if provider == "gemini" and "api-key" not in headers:
            url += f"?key={api_key}"

        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        resp = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                err_body = e.read().decode('utf-8', 'ignore')
                if e.code in (429, 503) and attempt < 2:
                    import time
                    print(f"LLM rate-limited (HTTP {e.code}), retrying in {2 ** attempt}s...")
                    time.sleep(2 ** attempt)
                    continue
                print(f"LLM API Error (HTTP {e.code}): {err_body}")
                return
            except Exception as e:
                print(f"Connection Error: {e}")
                return
        if resp is None:
            return

        choice = resp.get("choices", [{}])[0]
        message = choice.get("message", {})

        # Append assistant response to message history (including tool_calls list if any)
        messages.append(message)

        if message.get("content"):
            print(f"Agent: {message['content']}")

        tool_calls = message.get("tool_calls")

        # Dedup: skip tool calls that are identical to the immediately preceding call
        if tool_calls:
            seen_calls = set()
            unique_calls = []
            for tc in tool_calls:
                fn = tc.get("function", {})
                key = (fn.get("name"), fn.get("arguments", "{}"))
                if key not in seen_calls:
                    seen_calls.add(key)
                    unique_calls.append(tc)
            tool_calls = unique_calls

        if not tool_calls:
            print("\n=== Agent Task Finished Successfully ===")
            break

        # Process each tool call sequentially
        step_calls = []
        step_results = []
        for tool_call in tool_calls:
            tc_id = tool_call.get("id")
            fn = tool_call.get("function", {})
            name = fn.get("name")
            arguments_str = fn.get("arguments", "{}")

            try:
                args = json.loads(arguments_str)
            except Exception:
                args = {}

            print(f"Tool Call: {name}({args})")

            # Execute tool call (caption_viewport is a client-side vision tool; macro_* are client-side recorder tools)
            if name == "caption_viewport":
                res = _caption_viewport(args, port=port, auth_token=auth_token,
                                        provider=provider, api_key=api_key,
                                        base_url=base_url, model=model)
            elif name == "macro_start":
                res = _macro_start()
            elif name == "macro_stop":
                res = _macro_stop()
            elif name == "macro_save":
                res = _macro_save(args.get("path"))
            elif name == "macro_load":
                res = _macro_load(args.get("path"))
            elif name == "macro_replay":
                res = _macro_replay(port=port, auth_token=auth_token, delay=args.get("delay", 0.0))
            elif name == "macro_status":
                res = _macro_status()
            elif name == "plan_task":
                res = _plan_task(args, port=port, auth_token=auth_token,
                                provider=provider, api_key=api_key,
                                base_url=base_url, model=model)
            elif name == "ask_clarification":
                res = _ask_clarification(args)
            elif name == "execute_parallel":
                res = _execute_parallel(args, port=port, auth_token=auth_token)
            elif name == "save_session":
                res = _save_session(args)
            elif name == "load_session":
                res = _load_session(args)
            else:
                # Use error recovery for bridge tools
                res = _execute_with_recovery(name, args, port=port, auth_token=auth_token)
            print(f"Tool Result: {json.dumps(res)}")

            # Record macro step if recording
            if _MACRO_RECORDER.recording:
                _MACRO_RECORDER.record(name, args)

            step_calls.append({"name": name, "arguments": arguments_str})
            step_results.append({"name": name, "result": res})

            # Append tool response
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": name,
                "content": json.dumps(res)
            })

        # Persist session after each step
        memory.add_interaction(prompt if step == 0 else "", step_calls, step_results)
        memory.save()

    # Save final session state
    memory.save()
