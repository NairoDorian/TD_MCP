# Changelog

All notable changes to this project will be documented in this file.

---

## [1.23.0] - 2026-12-22 — 4 new live tools, error_code & is_error parity, sequence/DAT undo, navbox-free KB, parallel discover

### Added
- **4 new live tools** (73 live tools total: 72 bridge handlers + `get_non_default_params`; 139 tools across both servers):
  - `edit_table`: cell/row editing (`set_cell | append_row | delete_row | set_rows | clear`) on Table DATs with optional `expected_sha256` CAS and `ui.undo` callback registration (`DESTRUCTIVE`, self-guarded, gated by `TD_MCP_ALLOW_EXEC`).
  - `introspect_python`: read-only Python inspection (`getattr`/`dir`/`inspect.signature`/docstrings) on an operator path, allowlisted TD globals (`td`, `tdu`, `app`, `project`, `ui`, `absTime`, `root`), or classes on `td`/`tdu` (refuses arbitrary modules like `os`).
  - `list_palette`: enumerates built-in TouchDesigner Palette `.tox` components from `app.samplesFolder/Palette` (280 `.tox` files verified on TD 2025.33550).
  - `load_tox`: loads a local `.tox` file or Palette ID (e.g. `Generators/checker`, with path-traversal refusal) into `parent_path` (`DESTRUCTIVE`, self-guarded, gated by `TD_MCP_ALLOW_EXEC`).
- **Live bridge enhancements**:
  - `set_parameters`: added `{"reset": true}`, `{"unbind": true}`, `{"pulse": true, "frames": N}`, Momentary parameter handling, and declarative **sequence block lists** (e.g. `const: [{"name": "a", "value": 0.5}]`, `vec: [{"name": "uA", "value": [1,2,3,4]}]`, resizing `seq.numBlocks` and rebuilding tuplet maps after growth).
  - `pulse_parameter`: added `frames` argument and auto `frames=1` default for `Momentary` parameters (verified live on `triggerCHOP.par.trigger`).
  - `execute_python`: captures `stdout` (bounded by `MAX_DAT_BYTES`, forwarded to Textport) and exposes standard TD globals (`op`, `ops`, `root`, `project`, `me`, `parent`, `app`, `ui`, `tdu`, `absTime`, `mod`).
  - `read_dat`: auto-detects Text DATs (`isTable == False`) and returns 1-based line-numbered slices (`start_line`/`end_line`) + UTF-8 `sha256`.
  - `set_dat_text`: added `mode="lines"` (1-based line range replacement), CRLF preservation across `append`/`patch`/`lines`, and `ui.undo.addCallback` registration because TD 2025.33550 does not record DAT text writes natively.
  - `read_pop`: handles GPU-only `-1` counts on `numPoints`/`numPrims` (`null` + `*_unknown: true`, skips unsafe readback).
  - `project_info`: adds `project_folder`, `project_path`, `playing`, `frame`, and `active_network`.
  - `get_performance`: project-wide scans (`path="/"`) default to `depth=min(4, MAX_DEPTH)` and exclude `/sys`, `/ui`, and `/local` unless `include_system=true`; adds `cooking_count`, `timeline_playing`, and `real_time`.
- **8 new TD 2025.33550 RAG eval queries** (`td_mcp/rag/eval.py`, 52 → 60 queries; `ORIGINAL_QUERY_COUNT = 46` preserved).
- **New test suite**: `tests/test_bridge_wave20.py` (13 tests) and expanded `tests/td_double.py` (`FakePar.reset()`/`last_pulse_frames`, `_FakeSeqList`/`tuplet_map`, `FakeDAT.isTable` + table mutation methods, `FakeUI.undo.addCallback`, `FakeApp.samplesFolder`).

### Security & Bug Fixes
- **Closed `ALLOW_EXEC=0` bypasses**: `code_bearing_sources()` now blocks `{"bind": ...}` dict forms and sequence-block list items containing `{"expr": ...}`, `{"bind": ...}`, or code-bearing fields.
- **Stable machine-readable `error_code` everywhere**: added `_classify_error_code()` in bridge `_wrap()`, `error_code` on every rule in `td_mcp/tools/recovery.py` (`classify_error_code()`), and wrapped unknown-tool errors in `_run_tool()`.
- **MCP `is_error=True` parity**: `td_mcp/server_live.py::_live_call_tool` now returns `CallToolResult(is_error=True)` whenever `result.get("ok") is False` (matching `server_offline.py`).
- **Fixed `_capture_grid_multi`**: now wraps errors with `_wrap()` and deletes temporary per-tile PNGs after stitching so 9-tile grids do not evict older captures.
- **Fixed `_do_wire_insert`**: preserves non-zero upstream `from_output`, destroys orphaned nodes on splice failure, and restores the original wire if the second connection fails.
- **Eliminated all 505 MediaWiki navbox leaks**: `td_mcp/kb/wiki_ingest.py` now skips `navBox`, `catList`, and `navigation-not-searchable` elements plus residual pipe/bullet-only rows (**12,211 → 11,823 chunks**, **navbox leaks 505 → 0**).
- **Eliminated all 29 pytest `ResourceWarning`s** across 10 test files and removed the last host-skipped test (`test_capture_grid_caps_and_stitches` now tests stitching + graceful no-`cv2` fallback via fake `cv2`/`numpy` modules).

### Performance
- **Discovery `td_discover`**: **6.37 s → 0.26 s (24× faster)** via `DEFAULT_HOSTS = ["127.0.0.1"]` (removing duplicate `localhost`), parallel `ThreadPoolExecutor` probing with dedup, Windows-safe `pid_alive()` (`OpenProcess`/`GetExitCodeProcess`, never `os.kill(pid, 0)`), and `prune_stale_registry()` wired into `td_discover()` and `scripts/td_live.py close`.
- **RAG `Index` loading**: single-pass `Index.__init__`, exposed `Retriever.integrity_issues`, and mtime/size/receipt-keyed `_INDEX_CACHE` in `build_retriever()` (`clear_retriever_cache()` for tests).

### Verified (TouchDesigner 2025.33550 + Offline CI)
- `scripts/check_bridge_stale.py`: **ok** (`72 bridge handlers match live registry (version 1.23.0); no forked copies`).
- `td_mcp.rag.eval --name-integrity` (11,823 chunks, 60 queries): `k=1` 0.725/0.833/0.833, `k=3` 0.947/0.875/0.873, `k=5` **1.000**/0.883/0.899, `version_violations=0`, `resolved=11823/11823`, `unresolved=0`.
- `pytest -q -W default`: **1,242 passed, 0 failed, 0 skipped, 0 warnings** (was 1,219 passed, 1 skipped, 43 warnings).
- `scripts/live_smoke.py`: **61/61 passed** (up from 51/51), including all new v1.23.0 tools, `save_project` session-pointer restore, `error_code="not_found"`, and MCP `is_error=True`.
- `scripts/demo_build.py`: **9/9 OK** (`210 ms` build, `3.53%` of 16.667 ms frame, `0` errors).
- `scripts/live_journal.py`: **9/9 passed**.
- `scripts/live_toe_edit.py`: **18/18 passed**.
- Clean close verified: `td_live.py close` saved `NewProject.31.toe`, exited cleanly, and left `instances.json` empty (`[]`).

---

## [1.22.0] - 2026-12-22 — 7 new live tools, filmstrip observe, live discovery, multi-client config, 15 skills

### Added
- **7 new live tools** (69 live tools total: 68 bridge handlers + `get_non_default_params`; 135 tools across both servers):
  - `read_textport` / `clear_textport`: `_TextportTee` ring buffer wrapping `sys.stdout`/`sys.stderr` (no double-wrap on reload, restores cleanly on `stop()`, runs on `_HTTP_THREAD_TOOLS` so Textport output stays readable even when the main thread is paused or stalled).
  - `undo` (`status | undo | redo`): reads `ui.undo.undoStack`/`redoStack` and steps `ui.undo.undo()`/`redo()` outside `_undo_block` (`DESTRUCTIVE` for `undo`/`redo`).
  - `get_dependencies`: zero-cook impact analysis tracing upstream/downstream wires, docking (`dock`/`docked`), and parameter/expression/bind references across a COMP scope.
  - `save_project`: safe `.toe` save with incremental numbering (`Show.1.toe -> Show.2.toe`) and overwrite protection (`error_code: "exists"` unless `overwrite=true`, `DESTRUCTIVE`). Notes that `project.save()` switches the open session's `project.name`/`project.folder`.
  - `capture_grid`: captures 1..9 operators (any family via `_MULTI_FRAME_TOOLS`) and stitches them into a labelled PNG contact sheet returned as an MCP image block (`cv2` + `numpy`).
  - `wire_insert`: splices a new operator at the midpoint between two connected sibling operators (refuses non-connected and cross-COMP pairs; self-guarded).
- **Filmstrip mode on `observe(strip=True)`**: stitches sampled frames horizontally with `f0..fN` labels into `observe_strip_<hex>.png` returned as an MCP image block.
- **Live instance registry & real `td_discover`**: bridge writes/removes `~/.td_mcp/instances.json` (`$TD_MCP_HOME/instances.json`) atomically on `start()`/`stop()`; `td_mcp/discover.py` adds `read_registry()`, `http_probe()` (loopback `/api/status`), and `include_registry=True` wired into `td_discover()`.
- **Multi-client `config_gen` upgrade**: fixed `generate_skill()` / `write_configs()` to pass `project_dir`, `auth_token`, and `tool_profile`; added `antigravity` (`mcp_config.json`), `opencode` (`opencode.json`), and `codex` (`generate_codex_toml()`).
- **4 new catalog-checked skills** (15 skills total, 100% original prose verified by `tests/test_skills.py`): `td-mat-family`, `td-comp-architecture`, `td-geometry-instancing`, and `td-review-network`, plus updated `td-workflow`.
- **New tests**: `tests/test_bridge_wave19.py` and expanded `tests/td_double.py` (`FakeUndo` stacks/undo/redo, `FakeProject.save`).

### Verified Live (TouchDesigner 2025.33550)
- `scripts/live_smoke.py`: **51/51 passed** (up from 42/42), including `read_textport`, `clear_textport`, `undo`, `get_dependencies`, `wire_insert`, `capture_grid`, `observe(strip=True)`, `save_project`, and `discover`.
- `scripts/demo_build.py`: **9/9 OK** (`146 ms` build, `2.37%` of 16.667 ms frame, `0` errors).
- `scripts/live_journal.py`: **9/9 passed**.
- `scripts/live_toe_edit.py`: **18/18 passed**.

---

## [1.21.0] - 2026-12-22 — TD 2025.33550 parity, 19x faster RAG, 5 new live tools, KB & generator overhaul

### Added
- **5 new live tools** (62 live tools total: 61 bridge handlers + `get_non_default_params`; 128 tools across both servers):
  - `edit_custom_parameters` (`list | add | update | remove | remove_page`): enforces `^[A-Z][a-z0-9]*$`, rejects non-primitive `default` values, sets `default` + `val`, self-guarded against `td_mcp`, `DESTRUCTIVE` for `remove`/`remove_page`.
  - `search_network`: zero-cook regex search across `name`, `comment`, `par`, `dat`, and `tags` using an explicit BFS walk (avoiding TD's exact-depth `findChildren(depth=N)` trap).
  - `reinit_extensions`: calls `initializeExtensions()` and reads `scriptErrors()` (gated by `ALLOW_EXEC`, `WRITE_CHECKPOINT`, self-guarded).
  - `list_dialogs` / `dismiss_dialog`: HTTP-thread Win32 `EnumWindows`/`PostMessageW` tools that remain reachable when a modal dialog blocks TD's main thread; protect main windows and floating operator viewers.
- **Tool profiles (`TD_MCP_TOOL_PROFILE=core|build|full`, default `full`)** on both `server_live` and `server_offline`.
- **Enhanced `set_dat_text`**: added `mode="replace"|"append"|"patch"` (`find`/`replace`), instant sibling GLSL `shader_errors` reporting, and synced-DAT disk-write/re-run warning in tool metadata.
- **Collision-free `capture_viewport`**: writes to `<temp>/td_mcp_captures/capture_<hex>.png`, protects the just-written capture during pruning (`TD_MCP_CAPTURE_KEEP`, default `30`), and downscales TOP captures to `width` preserving aspect ratio via `cv2` (with graceful fallback).
- **MCP resources & titles**: human-readable `title` on every live and offline tool; `_live_list_resources` / `_live_read_resource` expose `td://project/`, `td://errors/project1`, and `td://node/project1`; `_classify_transport_error()` classifies transport failures cleanly.
- **New test suites**: `tests/test_kb_truth.py`, `tests/test_generators_valid.py`, `tests/test_tool_profiles.py`, and `tests/test_bridge_wave18.py`.
- **Upstream sync report**: `UPSTREAM_SYNC_2026-12-22.md` covering 57 pulled sibling repos + 2 newly cloned (`touchdesigner-mcp-tests`, `tdmcp-gri-i`).

### Fixed
- **Security (`bridge/td_mcp_bridge.py`)**: closed `ALLOW_EXEC=0` bypass in `_do_build_network` where `params` (vs `parameters`) bypassed `code_bearing_sources`.
- **Duplicate chunk IDs in `td_mcp/kb/build_kb.py`**: `rec = {"id": cid}; rec.update(r)` silently overwrote deduplicated IDs with `r["id"]`, producing 46 duplicate wiki IDs that doubled RRF scores (e.g. TouchEngine Unreal feedback beating `feedback_trails_recipe`). Fixed to `rec = dict(r); rec["id"] = cid` and added `test_chunks_jsonl_has_unique_ids`.
- **Curated KB overhaul (`td_mcp/kb/build_kb.py`)**: fixed all 37 wrong-family/missing/Houdini operator records (added `MAT` family, replaced 7 Houdini POPs with real TD POPs including `colormixPOP` and `delaunayPOP`, converted `POPs family overview` to `tut()`) plus 8 factual/prose bugs (`Blur TOP`, `Composite TOP`, `Feedback TOP`, `Level TOP`, `OP_Class`, GLSL templates/uniforms, `Timeline control`, `Perform Mode / Windowing`).
- **Generators, templates & GLSL patterns (`td_mcp/generators.py`, `td_mcp/glsl_patterns.py`)**: fixed all 10 generators (including removing bogus `Geometry COMP` SOP inputs exposed by live TD verification and filling `sdCircle` SDF), all 4 `NETWORK_TEMPLATES`, and all 6 `GLSL_PATTERNS` (no `sTD2DInputs` redeclarations).
- **Validator & resolver (`td_mcp/validation.py`, `td_mcp/param_resolver.py`)**: validate merged `params`+`parameters`, tighten `_COMPAT`, add Stage 5 `INPUT_OUT_OF_RANGE`, alias `filterCHOP.filter -> type`, `lightCOMP.color -> c`, and list-valued `position -> t` before scalar label `pos`.
- **Memory, activity, agent, server parity & recovery**: fixed `memory.py` FTS5 tag indexing, Porter-stemmed recall, recency/tie sorting, `project` scoping, `delete()`, legacy migration; `activity.py` timestamps & comparable scores; `bridge/td_mcp_agent.py` mojibake, session dict/str handling, and `step_results` accumulation; `server_offline.py` `td_build_3d_scene` dispatch (66 listed == 66 dispatched), `is_error`, `MCP_AVAILABLE` guard, `docs_version` reuse; `server_live.py` `_anchor_pr` cache and `create_server()` kwargs; `scripts/generate_summary.py` offline tool counting; `td_mcp/tools/recovery.py` transport/auth/paused-timeline rules.
- **Wiki auto-detect (`td_mcp/kb/wiki_ingest.py`)**: sorts `TouchDesigner*` OfflineHelp roots newest-first (auto-selects `2025.33550`, 2,096 pages -> 11,066 wiki chunks).

### Changed & Measured
- **Param catalog (`2025.33230 -> 2025.33550`, sanitized)**: `659 -> 661` ops (+2: `colormixPOP`, `delaunayPOP`), `21,820 -> 21,887` pars (+67), `0` failures.
- **RAG latency & quality** (inverted index + sparse BM25/title + corpus `_JSON_CACHE` + per-wiki-page dedup):
  - Eval runtime: `51.988s -> 2.744s` (**19x faster**).
  - Full-wiki KB (`9,642 -> 12,211` chunks, 52 queries):
    - `k=1`: recall `0.676 -> 0.702`, MRR `0.769 -> 0.808`, nDCG `0.769 -> 0.808`
    - `k=3`: recall `0.910 -> 0.949`, MRR `0.817 -> 0.856`, nDCG `0.825 -> 0.861`
    - `k=5`: recall `1.000 -> 1.000`, MRR `0.836 -> 0.864`, nDCG `0.866 -> 0.886`, `version_violations=0`, `resolved=12211/12211`, `unresolved=0`.
  - No-wiki KB (CI, 1,145 chunks, 45 queries): `k=5` recall `1.000`, MRR `0.859`, nDCG `0.882`, `version_violations=0`.
- **Live TD 2025.33550 verification**: `live_smoke.py` 42/42, `demo_build.py` 9/9, `live_journal.py` 9/9, `live_toe_edit.py` 18/18, live generators (`feedback`, `3d_scene`, `glsl`) 3/3 (`0` errors, non-black).

---

## [1.20.1] - 2026-12-02 — The study runs its own TouchDesigner

### Fixed
- **`scripts/td_study.py` could load a file into someone else's TouchDesigner.**
  `td_live` reuses whatever bridge answers on its port, so a study on 9980
  attached to another session's TouchDesigner and loaded a component there.
  The study now serves on a port of its own (9987, `TD_STUDY_PORT`). It sets
  the bridge component's own `Port` parameter in each copy it opens (the
  component writes that parameter into the environment when it starts, over
  what `td_live` passes). It refuses to run when a bridge already answers on
  its port, and gives each port its own host folder, so a TouchDesigner left
  open by an older run cannot block a new one. Verified: a component and a
  project studied on 9987 while another TouchDesigner served 9980; tests
  1,127 passed. `HOW_TO_USE.md` §7 says so.

---

## [1.20.0] - 2026-12-02 — Custom C++ operators, accurate health & validate checks, sibling study

Found and live-verified on TouchDesigner 2025.33230 while inspecting `PluginBuilder_V2` and `Plugin_FFT`.

### Added
- **`scripts/td_study.py --with-siblings`**: links sibling directories (such as `__Plugins__/` for C++ custom operators or external media/scripts) into the temporary study folder via NTFS junctions (symlinks on POSIX) and unlinks them safely (`_safe_rmtree`) before cleanup so projects with relative DLLs and assets run live without modifying the original folder.
- **`get_parameter_info`** (bridge): now includes `enable`, `readOnly`, and `isCustom` on every parameter entry, and returns `menuNames`/`menuLabels` for `StrMenu` parameters in addition to `Menu`/`MenuIndex`/`Str`.

### Fixed
- **C++ Custom Operators in `describe_op_type`, `create_node`, `build_network`, `import_recipe`** (bridge): TouchDesigner requires installed C++ custom operator classes to begin with an uppercase letter (`FftcustomCHOP`, `EssentiaspectrumCHOP`). `normalize_op_type` lowercased the prefix and `describe_op_type` rejected uppercase names outright. Added `_resolve_op_type` to resolve both built-in and installed custom OP classes across exact, normalized, capitalized, and case-insensitive spellings.
- **`health` false-positive `dead-expression` on cook-context and disabled expressions** (bridge): evaluating `par.eval()` outside cook raised `AttributeError` on per-cell/per-point/per-sample cook-time attributes (`me.inputCell`, `me.inputVal`, `me.curPoint`, etc.) and raised on disabled default expressions (`selectDAT.rowindexend`/`colindexend` when `extractrows='byexpr'`), flagging every `selectDAT` as a broken expression. Disabled and cook-context expressions are now skipped while genuinely broken active expressions are still reported.
- **`health` `failed_extensions` check on TD 2025** (bridge): checked legacy `extension1..4` parameters instead of TouchDesigner 2025's `ext` sequence (`ext0object`, `ext1object`, ...). Now inspects already-present `ext<N>object` (and legacy `extension1..4`) parameters via `node.pars()` without cooking or growing sequences.
- **`validate_network` self-warnings and cross-COMP false overlaps** (bridge): now skips the bridge's own component subtree (`_inside_bridge`) and scopes position-overlap checks per parent COMP `(parent_path, x, y)` instead of globally across unrelated containers.

### Verified
- Live in `TEST-01` (TouchDesigner 2025.33230): `live_smoke.py` + live probes of `selectDAT` in `health`, broken `ext0object` detection, `validate_network` skipping `td_mcp`, `describe_op_type('FftcustomCHOP')`, and `get_parameter_info` (`enable`/`readOnly`/`isCustom`/`StrMenu`).
- Unit tests: `tests/test_bridge_wave17.py` (+6 tests).

---

## [1.19.0] - 2026-12-02 — Read anyone's project from inside TouchDesigner

### Added
- **`scripts/td_study.py`**: studies downloaded `.toe`/`.tox` files from
  inside TouchDesigner with no mouse. A `.toe` copy gets the bridge inserted
  offline (into `/project1`, or the project's own top component) and is
  opened through `td_live`; a `.tox` is loaded into a TEST-01 host. Every
  operator is dumped to JSON: type, wires, non-default parameters with
  evaluated values and expressions, DAT text and tables, errors and
  warnings, cook times, TOP sizes, CHOP channels, POP points, custom pages;
  output TOPs as PNG. First used on 79 files from Patreon creators (78
  dumped, 36,712 operators, 17,246 DATs).
- **`HOW_TO_USE.md` §7, Studying a Downloaded `.toe` or `.tox`**: the
  workflow and what to expect (scripts run on open, compiled plugins
  missing, `loadTox` needing an absolute path, encrypted components, case
  twins, POP introspection through `points()`/`prims()`/`verts()` and why
  vertex counts are not strip sizes).

### Fixed
- **THREAD CONFLICT dialog** (bridge): asking the bridge for its chat page
  (`/`, `/ui`, `/chat`) read the bridge DAT's File parameter on the HTTP
  thread, and TouchDesigner raised a modal THREAD CONFLICT dialog naming
  `/project1/td_mcp/bridge`. The folder is now read once on the main
  thread in `start()` (`_remember_bridge_dir`); the HTTP thread reads only
  that string. TouchDesigner raises the dialog only when its main thread is
  busy at that instant (a batch loading heavy components met it; on an idle
  TEST-01 the old bridge served `/ui` with no dialog), so no live probe shows
  it on demand: the test proves no operator is read off the main thread
  (`tests/test_bridge_wave13.py` `TestTheChatPageOffTheMainThread`); live,
  1.19.0 deployed to TEST-01 passed `live_smoke.py` (35/35).
- **Case twins offline** (`toe_reader`, `toe_writer`): two operators of
  one component whose names differ only in case (`LENSDIRT`, `LensDirt`)
  share file names on a case-blind disk, so toeexpand writes the second
  one's colliding files with a suffix (`LensDirt.n.2`, listed `LensDirt.n 2`
  in the `.toc`). The reader missed that operator entirely and, on
  Windows, could read the other twin's `.parm`; it now finds both and
  resolves every file by exact name. The writer's tree check refused every
  edit of such a project; it now knows the convention, and an edit that
  touches a twin is refused with a clear message (edit it live) instead of
  risking the other twin's files. Tests: `test_toe_reader.py`,
  `test_toe_writer.py`.

### Cleaned
- `SUMMARY.md` regenerated; `README.md`, `HOW_TO_USE.md`, `AGENTS.md`
  brought up to date.

---

## [1.18.0] - 2026-11-28 — A journal of every change, and its undo

### Added
- **Call journal** (bridge): one JSON line per mutating tool call -- batch
  steps one by one -- in `<TD_MCP_HOME>/journal/calls.jsonl` (default
  `~/.td_mcp`), with the state the call was about to change: each
  parameter's mode, constant, expression and bind; flags; the previous DAT
  text (kept by hash in `journal/blobs/`); the wiring of the input it
  touched; the old name, position, colour, comment; a deleted operator's
  type, non-default parameters, position and inputs, and a deleted COMP as a
  `.tox` saved under its own name. Capturing reads the way the read tools
  read: no sequence parameter is looked up past its last block, nothing is
  cooked. Arguments are cut at 1,000 characters with the home folder
  replaced by `~`; the log rotates at 8 MB, blobs are capped at 64 MB.
  Read-only calls are not recorded (`TD_MCP_JOURNAL_READS=1`);
  `TD_MCP_JOURNAL=0` switches it off. TouchDesigner's undo stack forgets
  everything when it closes; the journal does not.
- **`td_journal`** (offline, read-only): `action="list"` -- the newest
  changes, filtered by tool, operator path (and below), `since` (`30m`,
  `2h`, `1d`), failures, session. `action="revert"` -- the calls that undo
  the newest `n` changes (touching `path`), as `ops` for the live `batch`;
  nothing is sent. It stops at a change it cannot invert
  (`execute_python`, a pulse, a method call), because what came after may
  depend on it. It works like an undo stack: each step of a plan carries
  `undoes`, the bridge records it, and the next plan skips the revert and
  what it undid -- asking twice walks further back instead of undoing the
  undo (found by running the live check twice). New `td_mcp/journal.py`.
- `scripts/live_journal.py`: changes a network through the bridge
  (parameters with an expression, a flag, a wire, DAT text, a deleted COMP,
  a rename), sends the journal's revert plan and reads every value back --
  9/9 in TEST-01, twice in one session; reverting the setup deletes what it
  created.
- `tests/conftest.py`: every test runs with its own `TD_MCP_HOME`, so the
  suite never writes into the developer's `~/.td_mcp`.

### Changed
- `restore_network` with the exec gate closed also loads from
  `journal/blobs/` (files the bridge wrote), so a deleted COMP can come back.
- Tools: offline 66, live 57. Tests: 1,117.

---

## [1.17.0] - 2026-11-28 — The safety controls the docs promised, enforced

A code review (UPSTREAM_SYNC_2026-11-28.md) listed controls that the
documentation described and no code applied. Each was reproduced in TEST-01
on 2025.33230 before it was fixed, and each fix was checked there.

### Fixed (each verified live)
- **One request could stop the bridge for good.** A `GET` with
  `Accept: text/event-stream` -- no token needed -- held the bridge's only
  thread (the server was single-threaded); every tool call after it timed
  out, and the bridge never recovered, because the stream loop ignored the
  failed writes after the client left. An MCP Streamable HTTP client opens
  exactly that stream. The bridge now serves each connection on its own
  thread (tool calls still run one at a time on TouchDesigner's main thread),
  needs the token for a stream, ends a stream when its client leaves, and
  caps open streams (`TD_MCP_MAX_STREAMS`, 8). Live: a call answers in 0.03 s
  while a stream is open.
- **`GET /api/resource` read the project without a token**; it needs one now,
  and every GET passes the `Host` check.
- **`TD_MCP_MAX_RISK` / `TD_BUILDER_LIVE_READONLY` did nothing**: the policy
  function had no caller. Now enforced by the live server, the offline server
  (its file-writing tools too) and the bridge, from TouchDesigner's own
  environment; a batch is judged by its steps; an unknown value fails closed
  to read-only. `build_network(replace=true)`, `annotate(action="delete")`
  and `save_tox(overwrite=true)` count as destructive; `exec_node_method`
  (any method, `destroy()` included) is DESTRUCTIVE, it was additive. Live:
  `delete_node` and `execute_python`, alone or in a batch, refused under
  `WRITE_ADDITIVE`.
- **Switching Allow Python Execution off did not switch execution off**: the
  panel restarts the bridge, but the module read the setting (and Protected
  Paths, Port, Token) only at import. `start()` re-reads them. Live: toggle
  off -> `allow_exec: false`, `execute_python` refused.
- **`restore_network` loaded any `.tox` with the exec gate closed** -- a
  `.tox` can run Execute DATs on load. With exec off it loads only the
  bridge's own snapshots (real-path containment). SECURITY.md claimed this
  containment already; it did not exist.
- **`save_tox` wrote any path**, the open `.toe` included: now only a `.tox`,
  never the open project, an existing file only with `overwrite=true`
  (`replaced` reported); the default is a free name in `<temp>/td_mcp_tox/`.
- **Two snapshots in one second shared a file name**: millisecond stamps and
  free-name suffixes in `<temp>/td_mcp_snapshots/`, newest 50 kept
  (`TD_MCP_SNAPSHOT_KEEP`).
- **Deleting the parent of a protected path was allowed**; refused now.
  `build_and_verify`, `auto_layout` and `set_node_color/comment/position`
  are fenced off the bridge's own component like every other writer.

### Changed
- `docs/SECURITY.md` corrected (token, streams, risk ceiling, files the
  bridge writes and loads), TOOLS.md, TROUBLESHOOTING.md. Tests: 1,107
  (+14 in `tests/test_bridge_wave16.py`, one running the real HTTP server).

---

## [1.16.0] - 2026-11-28 — Edit saved projects with TouchDesigner closed; menus re-measured

See `UPSTREAM_SYNC_2026-11-28.md`. Every fact below was measured on
TouchDesigner 2025.33230 in TEST-01 first; edited files were loaded back into
TouchDesigner and read (`scripts/live_toe_edit.py` 18/18), and
`live_smoke.py` passes 35/35 through real MCP stdio clients.

### Added
- **`td_project_edit`** (offline): change a saved `.toe`/`.tox` with
  TouchDesigner closed -- `set_params` (values, `{expr}`, `{bind}`,
  `{mode, val}`, `null` = default, tuplets), `reset_params`, `set_text`,
  `replace_text`, `set_table`, `set_cells`, `replace` (code, values,
  expressions, binds, tables, comments), `relink` (media folders),
  `set_flags`, `set_node`, `connect`, `disconnect`, `rename` (wires, docks
  and `.network` follow; text mentions listed), `delete`, `add`, `build`
  (the `build_network` spec), `insert` (a `.tox`), `set_project` (cook rate,
  realtime); `new="name"` starts an empty component. The result is a **new**
  file packed by TD's own `toecollapse`; the source is never written, no file
  is ever replaced, one bad edit writes nothing, and the produced file is
  expanded again and compared byte for byte before it is delivered. Names and
  menu tokens are checked against the catalog the way `set_parameters`
  checks them. New `td_mcp/toe_writer.py`; the writer re-renders all 806,301
  parameter records of the 768 shipped components byte for byte
  (`python -m td_mcp.toe_writer --selftest DIR`).
- **`td_project_extract`** (offline): one COMP of a saved file as its own
  `.tox`, with the parameters that point outside it listed.
- `scripts/live_toe_edit.py`: builds a component in TouchDesigner, edits the
  saved file offline, loads it back and checks every change.

### Fixed (each verified live)
- **An unknown Menu token resets the menu to its first item** (six menus on
  six operator types) -- it was documented as "silently ignored". The bridge
  now never writes one (`not_written`, the value stays); docs, instructions,
  the workflow skill and the test double say what TD does.
- **StrMenu parameters take free text**: Select CHOP `channames = 'tx ty'`
  was reported as an invalid menu token by `set_parameters`, flagged by
  `td_validate_build` and reset to `*` by `td_self_heal` (1,685 catalog
  parameters are StrMenus).
- The reader unescaped quoted fields only: 1,545 shipped expressions and 559
  values with a `\"` or `\\` in a bare field were read with the escapes in.
- Custom parameter definitions: every style code is decoded (25, measured
  from every `Page.append*` method), and the component naming -- `Pos` is an
  XYZ with `Posx Posy Posz`, a Float of size 2 `Size1 Size2` -- was misread.
- The knowledge base described `project.cook.play/rate/frame`, which does not
  exist (`root.time.*`, `project.cookRate`, `project.realTime` do).
- The render-pipeline gotcha said a Geometry COMP starts empty: one made in
  the editor or by `create()` holds a Torus POP that renders.
- `scripts/bump_version.py` rewrote the top changelog heading whatever it
  was, so bumping 1.14.0 -> 1.15.0 renamed the 1.14.0 entry; it now adds a
  heading and only rewrites an `[Unreleased]` placeholder.

### Changed
- Tools: offline 65, live 57. Tests: 1,093 (+32 editor, +4 menus).
- `docs/PROJECT_FILES.md` gains the editing rules and the corrected format;
  TOOLS.md, README, ECOSYSTEM, PICKED_FROM, the MCP instructions and the
  `td-workflow` skill updated. AGENTS.md: probe from a state that would show
  the difference.

---

## [1.15.0] - 2026-11-27 — Saved projects, silent failures, and paths that name one operator

24 new reference repos cloned and the rest pulled (see
`UPSTREAM_SYNC_2026-11-27.md`). Everything below about TouchDesigner was
reproduced on 2025.33230 in TEST-01 before it was coded: 47 live checks
through the bridge's tool layer, and `live_smoke.py` 30/30 through real MCP
stdio clients.

### Added
- **Read saved `.toe` / `.tox` files with TouchDesigner closed**: new
  `td_mcp/toe_reader.py` and four offline tools -- `td_project_read`
  (summary, then any network with real opTypes, wires, flags, non-default
  parameters, DAT code; `format="spec"` feeds `build_network`),
  `td_project_grep` (code, expressions, tables, names inside the file),
  `td_project_diff` (two saves by meaning; moves counted apart),
  `td_project_check` (unknown types, renamed parameters, bad menu values,
  missing files against this build's catalog). A copy is expanded with TD's
  own `toeexpand` into `~/.td_mcp/cache/toe/`; the original is never touched.
  The grammar was measured over all 768 components that ship with the install
  (93,153 operators): the parameter mode is `flags & 3` (`0x10` only means an
  expression is stored -- 22,394 shipped constants keep an inactive one),
  tables are rows-then-columns, quoted values span lines.
  `python -m td_mcp.toe_reader --selftest DIR` re-measures. New
  `docs/PROJECT_FILES.md`.
- **`health`** (live): what TouchDesigner does not call an error, sampled
  across real frames -- expressions that raise (`errors()` stays empty until
  the next cook), dead binds, extensions that failed to initialise, COMPs with
  cooking off, bypassed / never-cooked / idle operators, operators over half a
  frame, a paused or stalled timeline, plus every error and warning. Paused or
  stalled means "no evidence", never "dead".
- **`annotate`** (live): list / create / update / delete network boxes and
  comments. They are utility operators -- invisible to `op()`, `children`,
  `findChildren()` and so to every other tool; `list_nodes` now counts them.
- `set_parameters` takes `{"bind": ...}` and `{"mode": "constant", "val": ...}`;
  recipes carry binds (they exported the stale constant).

### Fixed (each verified live)
- **Paths name one operator.** `op()` resolves `glob_*` to one arbitrary match
  and `op(5)` to the operator with id 5; a wildcard or non-string path is now
  refused on every tool and batch step. A path that names nothing is "not
  found" -- seven readers fell back to the project root.
- **Wiring across networks** raised nothing, connected nothing and removed the
  existing wire: refused, with the Select operator to use. Out-of-range
  connector indexes are explained; the wire is read back.
- `delete_node` reports TouchDesigner's automatic rewire of a deleted
  mid-chain operator (`rewired`, `left_unwired`).
- A **Script operator's** traceback is on its docked callbacks DAT, not on the
  operator: `get_errors` reads it. GLSL errors come from `compileResult` (no
  cook, survives a deleted Info DAT), also recursively under a COMP. One
  message is one diagnostic (an extension error split into three).
- Writes: a value written to a **bound** parameter lands on its bind master --
  reported as `written_through_bind`, not "mode changed"; a write over an
  expression keeps the text (the note said it was discarded); a write that
  **raised** (a dead bind) is `ok: false` instead of `ok: true` with
  `"error: ..."` under `applied`.
- **Sequence parameters**: looking up `const4value` on a one-channel Constant
  CHOP creates the blocks, so read tools never look such a name up
  (`missing`); `set_parameters` reports `sequences_grown` and refuses 64+
  blocks in one call. Block parameters exist lazily (a fresh Primitive POP has
  no `pt*`): listings show them once the operator has cooked, and the live
  `describe_op_type` adds them from the catalog (`from_catalog`).
- **Iterating `OP.seq` cooks a never-cooked operator**, even in `/sys/quiet`
  with cooking off: the bridge reaches sequences through `Par.sequence`
  instead, which cooks nothing.
- `create_node` honours the name for an Annotate COMP (TD ignores it).

### Changed
- Parameter catalog re-probed: 21,820 parameters (+24 that exist only after a
  first cook, `after_cook`), `sequences` on 111 types. The probe records before
  it cooks and never cooks a hardware or network type; time-dependent defaults
  keep their committed reading so a same-build re-probe does not churn.
- MCP `instructions`, `td-workflow` and `td-network-layout` skills, TOOLS.md,
  README, ECOSYSTEM.md and the reference index updated; AGENTS.md gains "a
  probe or a read must not change what it reads". `SUMMARY.md` regenerated.
- Tools: offline 63, live 57. Tests: 1,057 (was 989), 64 of them new.

---

## [1.14.0] — 2026-11-23 — See what the user sees, show them, stay on their chosen screen

The agent can now look at the screen -- an operator's viewer window, or with
consent TouchDesigner's window -- and point the user at things in their own
editor. Built and checked live; three things only looking revealed are below.

### Added
- **`screenshot`**: what is ON SCREEN, as an image block the model sees.
  `path=<op>` opens that operator's floating viewer (right-click > View...),
  captures the window and closes it (`keep_open` leaves it up).
  `target='td'|'desktop'|'monitor:N'` need `allow_other_apps=true`.
- **`open_viewer`**, **`show_in_editor`** (editor to the operator, selected,
  framed, status-bar message), **`ui_state`** (the user's network, selection,
  operator under the mouse, window, monitors).
- **The editor follows the work** (user rule): after any edit the user's
  network editor moves into the edited operator's network and selects it;
  `build_network` shows the inside of the built COMP with everything
  selected. Results carry `view`; reads never move it; `TD_MCP_FOLLOW=0`
  turns it off.
- **TouchDesigner stays on the screen the user chose** (user rule):
  `TD_MCP_MONITOR` / `td_live.py monitor 165hz` puts TD's main window and every
  viewer the bridge opens on that display (picked by refresh rate, primary,
  device or index). Verified: TD restores its saved layout a moment after
  startup and moved itself back to the primary screen, so placement is
  re-checked for a while instead of applied once; TD's `ui.windowX/Y` are
  Y-up and not comparable with screen rectangles, so `ui_state.td_on_display`
  is computed from Win32 rectangles. New tool `move_window`. Windows only.
- **`td-guide-user` skill**: see, point, show, and the screen-capture privacy
  rules. `td-workflow` gains "See and show".
- The template gets real outputs: `out1` (Out TOP, `trails`) and `out_ctrl`
  (Out CHOP, `drift`); the demo ends by showing the user (9 stages, all pass).
- **Close what you open** (user rule): `screenshot` closes the viewer it opened
  and the demo no longer leaves one up -- a window going away tells the user
  the step is done. `scripts/td_live.py close` saves the project and quits
  TouchDesigner when the work is finished. Verified: `project.quit(force=True)`
  called through the bridge returns and does nothing, so after a confirmed
  save `close` ends the TouchDesigner process that reported its own pid. A
  save writes `NewProject.toe` and an identical numbered copy, so the next
  `launch` continues the saved work (the template survived the round trip).

### Found by looking
- **Screen captures are screen REGIONS.** A capture of TouchDesigner's window
  with TD behind other windows was almost entirely other applications,
  including the text of another conversation; a taskbar menu landed on a
  viewer capture. Those images were deleted and are not described. Wide
  targets are now opt-in (`allow_other_apps`), every result carries a warning,
  and other applications' window titles never leave TouchDesigner.
- **A viewer window displays an image differently from its pixels**: a
  colourful TOP (mean RGB ~0.59/0.50/0.58, no white pixels) looked white/grey,
  then bright and washed out, in its viewer. Colour is judged from
  `capture_viewport`; screenshots show what the user sees. (An apparent
  "trails saturate to white" bug was this display difference; the decay now
  uses `brightness1`, measured to keep more colour than `opacity`.)
- **TouchDesigner re-executes a reloaded DAT's module in place**, resetting
  globals while the old server keeps running: the start stamp read `None` from
  a live server and `deploy` reported "NOT confirmed". Server identity now
  lives on the server object, stamped before it serves; 6/6 deploys confirmed.
- The catalog recorded `td_mcp_probe` (the probe's own name) as the default of
  13 parameters such as Out TOP `label`; the sanitizer now writes
  `<operator name>`.

## [1.13.3] — 2026-11-23 — A built-in demo, built and verified as an agent

From scratch: TouchDesigner launched on TEST-01 and a template network built
through MCP the way an agent would. Every fix below came out of doing that.

### Added
- **`build_network`**: a whole network in one call and one Ctrl+Z -- create,
  parameters (through set_parameters' read-back), wires, flags, DAT text,
  left-to-right placement, per-operator report, cook errors. It takes the
  spec `td_validate_build` checks offline, and the live server resolves
  parameter names against the catalog before the bridge sees them.
  (`import_recipe` silently skipped unknown names and swallowed errors.)
- **`examples/feedback_trails.json`** and **`scripts/demo_build.py`**: plan
  (offline validate) -> build (one call) -> verify (errors, capture, motion,
  median cost) over MCP; 7/7 stages on TD 2025.33230. `tests/test_examples.py`
  keeps examples valid in CI.
- `get_performance samples=N`: one cook per real frame, median per operator
  with `peak_ms`.

### Fixed
- **`observe` could never see motion.** It cooked N times inside one
  main-thread job, i.e. in ONE frame: time did not advance and feedback did
  not step, so a working animation always read "frozen (max tile delta
  0.000)". It now samples across real frames (verified: delta ~10.5 on the
  demo); inside `batch` it says it cannot judge instead of guessing.
- **A single performance reading right after a build read 167% of a frame**
  for a network whose steady state is ~2.4% (first-cook costs). Use
  `samples`; the demo does.
- **The first 1.13.3 build broke the bridge in TouchDesigner**: a source
  fingerprint read the bridge DAT's text at import, the module stopped
  part-way and every POST failed (`NameError: MAX_BODY_BYTES`). Caught live,
  replaced by a start timestamp; `tests/test_bridge_wave13.py` now fails on
  any TD access at module level, and the one existing case (`chat_ui.html`
  path) is resolved lazily.
- `scripts/td_live.py deploy` confirmed a restart by version alone (the old
  server reports the same version) and could restart before TD re-read the
  file. It now pulses Load File, waits for a newer `started_at`, then for a
  working tool call: 7/7 deploys confirmed.

## [1.13.2] — 2026-11-23 — Tested the way an agent uses it

New standing rule, recorded in `AGENTS.md`, the README, `docs/TESTING.md`,
`COMMIT.md` and code comments: **verify in TouchDesigner — doing beats
guessing** — and verify through the MCP path an agent actually uses.

### Added
- `scripts/td_live.py`: `launch` the TEST-01 project with a known token,
  `status`, `deploy` the repo's bridge into it (deferred restart, version
  confirmed), `call` any tool, `py` for one-off probes.
- `scripts/live_smoke.py`: an MCP stdio client that drives `td-mcp-offline`
  and `td-mcp-live` -> bridge -> TouchDesigner, building, inspecting,
  capturing and cleaning up a scratch network (17 checks; `--offline-only`).
- `AGENTS.md` (+ `CLAUDE.md` importing it): rules for agents working here.

### Fixed — found only by testing as an agent
- **`td_validate_build` / `td_validate_live` / `td_self_heal` hid their
  findings.** Over MCP an agent got "1 error, 1 warning" but not which
  operator, parameter or valid values. `validation.findings` now carries
  severity, code, target and message.
- **Validation recovery hints were generic** ("Unrecognized error from the
  bridge") for every finding; each code now has a specific cause, action and
  next tools.
- **`server_live`'s docstring named the no-argument form as the stdio MCP
  server.** That form is the legacy CLI and exits, so a client launched that
  way gets "Connection closed" at initialize. Documented `--mcp`
  (the shipped configs already used it).
- **`client_configs/.mcp.json` held a developer's absolute path** (published
  since 2026-08-16); now `<REPO_DIR>` placeholders like the README. A test
  that asserted against that literal path now checks the derivation instead.

## [1.13.1] — 2026-11-23 — CI runs again; the suite is green with a local wiki

### Fixed
- **CI never ran the tests.** The workflow called `uv pip install` without an
  environment and failed at the install step ("No virtual environment found")
  on every push since at least v1.11.0. It now runs `uv venv` first; the exact
  steps were reproduced in a fresh clone (944 passed) before pushing.
- **`uv.lock` still recorded 1.12.0** after the 1.13.0 bump; re-locked.
- **The suite failed on any machine with TouchDesigner installed.** With the
  local OfflineHelp wiki in the KB, "feedback trails recipe" lost `level_top`
  from the top five. Cause: the 40 experimental `technique` chunks (2026-09-14)
  had their own per-category RRF voter, which votes on every query. They now
  rank on merit only, like the parameter tables: wiki build recall@5
  0.994 -> 1.000, nDCG 0.862 -> 0.866; the wiki-less (CI) build is unchanged.
  Weighting all category voters down (0.75 / 0.5 / 0.35) was measured and
  rejected: 0.5 cost recall@5 (0.994 -> 0.974).
- **`capture_viewport` on a non-TOP inside `batch`** (main thread, so no
  frames can pass) saved the operator itself -- a CHOP writes a channel file,
  not a PNG. It now refuses with `error_code: needs_frames`; the `batch`
  description no longer claims an undo behaviour that was never verified.
- Removed a duplicate `unquote` import (bridge), an unused `suggest_repairs`
  call in `auto_repair`, and a dead test helper.

---

## [1.13.0] — 2026-11-22 — Wave 13: ground truth

Parameter knowledge now comes from TouchDesigner itself, and every live
behaviour below was verified on 2025.33230 before it was coded. Also ships the
2026-09-14 items listed under [Unreleased] further down. Full account:
[`UPSTREAM_SYNC_2026-11-22.md`](UPSTREAM_SYNC_2026-11-22.md).

### Added
- **Live-probed parameter catalog** (`td_mcp/kb/corpus/param_catalog/`, 659
  operators, 21,796 parameters, generated by `scripts/probe_param_catalog_td.py`
  inside TD) and `td_mcp.kb.param_catalog` to read it. A raw probe records
  machine state (local IP addresses, device GUIDs, open-window titles, fonts,
  the project path); `python -m td_mcp.kb.param_catalog --sanitize` strips it
  and a test fails until it has run.
- **`describe_op_type`** (live) and **`td_describe_op_type`** (offline): exact
  parameter names, menu tokens and creation defaults for an operator type.
- **`pulse_parameter`**; `set_parameters` also pulses a pulse par given `true`.
- **Any-family `capture_viewport`** through a transient OP Viewer TOP, run
  across frames on the HTTP thread.
- **MCP `instructions`** from both servers; JSON-Schema `required` and rewritten
  descriptions for all 49 live tools.
- **Nine skills** (`td-workflow`, `td-top-family`, `td-chop-family`,
  `td-pop-family`, `td-sop-render`, `td-dat-python`, `td-glsl`,
  `td-performance`, `td-network-layout`), checked by `tests/test_skills.py`.
- `get_node` reports `size` and `flags`; `set_flags` accepts `display`,
  `render`, `lock`, `expose`, `activeViewer`, `current`, `selected`.

### Fixed
- **The resolver rewrote correct names into labels** (`brightness1` ->
  `'Brightness 1'`) and ignored opType spellings; **validation flagged every
  correctly typed operator `UNKNOWN_TYPE`** and missed invalid menu values.
  Both now use the catalog; auto-repair renames, expands tuplets and resets
  unrescuable menu values.
- **`get_parameters` / `get_node` returned the constant slot** (`par.val`), not
  the live value, for expression/bind/export parameters.
- **`set_parameters` reported success for a menu token TD silently ignored**;
  it now fails with the valid tokens, maps labels to tokens, expands tuplets,
  and reports silent clamps and discarded expressions.
- **Path-less `create_node` created operators inside the bridge component.**
  Mutating tools now refuse the bridge (and delete/set_flags/exec its
  ancestors) with `error_code: self_path`.
- `get_performance` ranked stale cook times and returned nothing for a
  non-COMP path; now ms CPU+GPU, `stale`, `budget_pct`, single-op profiling.
- The live registry dropped arguments (`nodeX/nodeY`, `detailLevel`, filters);
  it now forwards them unchanged.
- Forbidden-builtin errors got a "parameter name" recovery hint.
- `normalize_op_type('NoiseTOP')` returned `NoiseTOP`.
- RAG eval matched expectations greedily, so recall depended on tie order.
- `experimental_technique_chunks` called `.strip()` on a dict.

### Changed
- Live-probed parameter chunks are opt-in for the RAG index
  (`TD_MCP_PARAM_CHUNKS=1`): measured MRR +0.022 but recall@5 -0.013 in the
  CI-like build.

---

## [1.12.0] — 2026-08-26 — Wave 12: the bridge can see

The live bridge could not read TouchDesigner's errors. Not "read them
incompletely" — at all, at every call site, for the whole life of the project.
Everything built on top of that signal was being validated against an empty
list, so this release is mostly repair, and the repair is mostly about making
the failure impossible to reintroduce.

Found by pulling the reference library to upstream and reading what Embody
fixed in v6.0.252 → v6.0.280. Full survey in
[`UPSTREAM_SYNC_2026-08-26.md`](UPSTREAM_SYNC_2026-08-26.md).

### Fixed — the bridge was blind

- **`get_errors` never worked in a real TouchDesigner.** `OP_Class` documents
  `errors(recurse=False) -> str`: a **method returning a string**. The bridge
  read `node.errors` as an iterable *attribute* at six call sites. A bound
  method is truthy, so the `or []` fallback never fired and `list(...)` raised
  `TypeError: 'method' object is not iterable` — and the four sites wrapped in
  `except: pass` swallowed it, so `scan_network`, `get_node` and
  `validate_network` reported **zero errors for every network, always**.
  `bind_parameter_expression`'s `op_errors` was structurally unable to be
  non-empty, which made its entire "eval-error reporting" contract dead on
  arrival. `build_and_verify` → `td_validate_live` → `score_build` →
  `td_self_heal` all inherited it: the self-healing pipeline was healing
  against nothing.
- **TouchDesigner reports on three surfaces, and the bridge read two of them.**
  `scriptErrors()` — a DAT whose `onCook` raises, a Script SOP/CHOP/TOP, a
  Replicator callback — is the single most common failure in a TD project and
  was invisible to the whole toolchain. GLSL compile errors appear on *none* of
  the three: TD writes them to the auto-docked Info DAT. Both are now read.
  Info-DAT discovery is by `dat.type == 'info'`, never by name, because TD
  keeps the old dock name after a host rename. A traceback counts as one error,
  not one per line. `clear_script_errors` is exposed as a recovery action —
  script errors persist until cleared, so a transient failure keeps badging an
  operator whose code is already correct.
- **`COMP.create(opType, name)` takes the type first.** Both call sites passed
  `(name, type)`, so every create asked TouchDesigner for an operator whose
  *type* was the caller's chosen name; with no name given it asked for a type
  of `"TOP"`, the last word of the display name. `create_node` and everything
  built on it could not have worked. Added `normalize_op_type` so a display
  name (`"GLSL Multi TOP"`) resolves to the opType `create` actually accepts
  (`glslmultiTOP`).
- **`import_recipe` never reconnected a single wire.** `export_recipe` wrote
  the source operator's *path* into `inputs` while the importer looked sources
  up by *name*, and the failed lookup was a silent `continue`. Both spellings
  now resolve, and an unresolvable source is reported in `unwired` rather than
  dropped.
- **The live↔offline loop had both edges cut.** `build_and_verify` captured
  `get_errors` and never passed it to the scorer, and passed the whole
  `capture_viewport` envelope where its inner `verdict` was expected — so
  `is_black`/`is_flat` read as absent and no viewport penalty could fire
  either. Both signals now reach `score_build`.
- **A stale editable install made the bridge look stale.** `__version__` came
  from installed distribution metadata, which an editable install does not
  refresh on a version bump; the live server compared it against the bridge's
  stamp and told users to re-paste a correct bridge. In a checkout the source
  is now the truth.

### Fixed — TDN was lossy

Guided by Embody's `docs/reports/tdn-exporter-fidelity-moonshine.md`.

- **Code was silently dropped.** TDN had no field for a DAT's text at all, so
  `checkpoint()` round-tripped a network while discarding every line of GLSL
  and every callback. Adopted Embody's rule whole: the omission flag means
  "skip what a file already holds", never "discard" — a file-backed DAT is
  omitted, an unbacked one is *always* embedded. **Any doubt embeds.**
- **Expressions were frozen into constants.** A parameter in EXPRESSION mode is
  non-default, so a value-only exporter wrote down its current evaluation and
  the rebuilt network was dead. `expressions` now travel separately, on every
  export path, and are restored after constants so an expression always wins.
- **A rewire diffed as equal.** `diff_tdn` compared parameters and type and
  nothing else, in a format whose entire selling point is diffability. It now
  compares `inputs`, `position`, `size`, `color`, `comment`, `tags`, `flags`,
  `text` and `expressions`.
- **Same-named children collided.** `_index_ops` keyed on the bare name, so two
  operators called `noise1` under different parents were one entry. Keys are
  path-qualified.
- **Runtime state leaked into committed files.** Tag an operator
  `tdn_exclude:<parname>` and that parameter's constant value is omitted — and
  *recorded* in the file, because a silently omitted parameter is
  indistinguishable from one sitting at its default. A typo'd name warns rather
  than silently excluding nothing.
- **A relative `output_file` escaped the project.** `resolve_output_path`
  anchors to `project.folder`; `relative_to_project` returns `None` for a file
  outside the project instead of raising into a broad `except`.

### Added

- **`tests/td_double.py` — a deterministic TouchDesigner API double**, and a
  loader that execs the *entire* shipped bridge against it. Before this, the
  only tested part of a 2,191-line file was the ~90-line "pure helpers" block;
  every `_do_*` handler was unexecuted. That is the blind spot every bug above
  lived in. The double models the API as TD documents it — error accessors are
  methods returning strings, `create` refuses an unknown opType, `findChildren`
  matches an *exact* depth, `POP.points()` ignores its slicing arguments — so a
  handler that mistakes the contract fails here instead of in a live session.
  It has already caught two of its own gaps (`par.mode` must be a real enum for
  `type(par.mode).EXPRESSION` to resolve; `Connector.connect` accepts an OP *or*
  a connector).
- **`observe`** — captures a still *and* judges whether the render is moving.
  A feedback or audio-reactive network that renders one correct frame and then
  freezes is structurally valid, visually plausible and completely broken, and
  no single-frame verdict can see it. Compares 8×8 luminance grids across
  frames, because a pattern that scrolls holds its mean exactly constant while
  every pixel changes. `is_static` is `None` when too few frames were captured
  to judge — unknown, not false. Feeds `score_build`.
- **Reader reductions** (Embody's "never a blind dump"). `read_chop` defaults
  to per-channel `count/min/max/mean/std`; `read_dat` to per-column stats plus
  edge rows; new `diff_chop` reports what a filter actually changed; new
  `read_pop` returns attribute metadata free and gates value readback on point
  count — because `POP.points(attr, start, count)` accepts both slicing
  arguments and **ignores them**, so there is no cheap partial read to fall
  back on. Raw forms remain available via `format`.
- **`td_mcp/install.py` — Install SOP v1** (adapted from
  dcc-mcp-touchdesigner 0.1.2), and a `td-mcp-install` entry point. Verbs
  `install | status | verify | uninstall | upgrade`, all accepting `--json`;
  mutating verbs require `--yes`; `--dry-run` never writes. A receipt at
  `~/.td_mcp/receipts/touchdesigner.json` records a SHA-256 per staged
  artifact, so drift is detectable. Distinct exit codes per stage (`10`
  preflight, `20` acquire, `30` install, `40` verify, `50` requires_restart)
  so a caller can tell "your Python is too old" from "the copy failed" without
  parsing prose. The honest part: an external process cannot create a Text DAT
  inside a running project, so `install` returns `requires_restart` plus one
  machine-executable `next_steps` entry, and `verify` reports
  `directly_usable` only after a real read-only probe succeeds.
- **UTF-8 stdio pinning** (`td_mcp/util/stdio.py`), from `main()` and never at
  import. MCP clients send UTF-8 JSON-RPC; Python binds the standard streams to
  the locale codepage, which is CP1252 on Western Windows and US-ASCII on a
  GUI-launched macOS process. Pinning at import would mutate TouchDesigner's own
  Textport streams, since the in-TD tests exec this package inside TD.
- **Protocol version negotiation** for the in-TD transport. It hard-coded
  `2024-11-05` into every `initialize` reply regardless of what the client
  asked for; it now echoes any version it can speak and says which it supports
  when it cannot. `logging` is no longer advertised to 2026-07-28 clients,
  where it is deprecated. (The SDK-based servers migrated in Phase 2; this
  transport's session layer remains deliberately deferred.)

### Changed

- **`score_build` weighs live diagnostics.** A structurally perfect description
  can still be red in TouchDesigner — a DAT whose `onCook` raises is a
  perfectly well-formed description. Script and shader errors are weighted
  above cook errors, because TD reports neither on `errors()` and both
  routinely go unnoticed. A frozen render costs 15.
- **Every advertised tool carries an explicit risk class**, enforced by a test.
  Five were relying on the permissive default, including `set_dat_text` and
  `bind_parameter_expression` — both of which hand TouchDesigner
  caller-supplied Python by another name, and are now `DESTRUCTIVE` alongside
  `execute_python`.
- **`.mcpb` bundles are installable.** `bundle.py` wrote a member named
  `server.json` carrying a schema of its own invention: a correctly-named zip
  no MCP host could read. It now writes `manifest.json` with
  `manifest_version`, a `server` block and `mcp_config`, validates before
  writing, and refuses a manifest with an absolute path baked in at build time.
- `install_all.py` hands off to the Install SOP instead of ending with
  "Done. td-mcp-offline + td-mcp-live are ready." — true of the servers, and
  quietly untrue of the bridge.

### Verified, not changed

- **`findChildren(depth=N)` matches an exact relative depth**, which made an
  entire repair path in Embody a silent no-op. Audited: `td-mcp` does not use
  `findChildren` in code, and its own walkers use "up to N" semantics
  correctly. The double models the exact-depth behaviour so a future use fails
  loudly.
- **No per-write project-wide sweep exists.** Reading an Info DAT *cooks* it,
  and Embody's project-wide shader pass took 3.36 s against a 0.25 s budget and
  tripped a one-way disable latch. `td-mcp`'s write path performs no sweep;
  the shader pass added here is scoped to the operator a write touched, and
  `observe` caps its frame count.

### Packaging — what actually goes into TouchDesigner

- **`bridge/bootstrap.py` is now a builder, not a fork.** It contained a
  *second, complete copy of the bridge* — 1,000+ lines pasted in and left
  behind. By the time it was found it had drifted to 39 tools against the
  bridge's 46, held `COMP.create` calls with reversed arguments at three sites,
  and carried every blind `node.errors` read this release fixes. Anyone who ran
  it installed a broken bridge. Nothing caught it, because
  `check_bridge_stale.py` only ever compared `td_mcp_bridge.py`. It now also
  fails if any other file under `bridge/` declares a `_DISPATCH` table or
  `_do_*` handlers, and `test_bootstrap.py::test_no_forked_bridge_logic`
  asserts the same. **One bridge, one copy.**
- **It builds a real component.** `/td_mcp` Base COMP with a `bridge` Text DAT,
  a `startup` Execute DAT and a `control` Parameter Execute DAT, plus a
  parameter page (Active, Port, Auth Token, Allow Python Execution, Protected
  Paths, Restart, Print Auth Token). Idempotent, and it preserves values you
  have set.
- **`Create` as well as `Start`.** A dragged-in `.tox` never fires `Start`, so a
  component wired only for startup looks inert until the next restart — the most
  confusing thing a drop-in can do.
- **`link` vs `embed`.** `link` points the Text DAT at the `.py` with *Sync to
  File*, so TouchDesigner reloads on save and the file stays the single source
  of truth. `embed` pastes the source for a component that travels. Saving a
  `.tox` forces `embed`, because a file-linked DAT on a machine without the repo
  loads *empty* and fails as "no module named start".
- **`TD_MCP_SAVE_TOX = 1` emits `td_mcp.tox`** — the drag-and-drop artifact. A
  `.tox` is opaque compressed binary that only TouchDesigner can author, so the
  script is the source and the `.tox` is a build artifact.
- **Every offline tool now carries an explicit risk class.** They were relying
  on the `WRITE_ADDITIVE` fallback, so a client running a read-only policy
  refused plain documentation lookups.

### Fixed — the builder could not find the bridge (field-reported)

The first run in a real TouchDesigner failed immediately, and the error pointed
at a folder that never existed:

```
RuntimeError: cannot embed the bridge:
C:\project1\td_mcp_bridge.py is not readable.
```

Three bugs behind it, none of which a test against the API double could have
caught, because all three are about how TouchDesigner supplies `__file__`:

- **`__file__` inside a Text DAT is the DAT's *operator path*.** Running
  `os.path.abspath('/project1/bootstrap')` turns it into
  `C:\project1ootstrap`, so the lookup beside it named a folder on no disk.
  `_real_file_dir()` now checks `os.path.isfile` before trusting it.
- **The documented `exec(open(...).read())` invocation was equally broken** — it
  inherits the Textport's globals, where `__file__` is undefined, so `build()`
  raised `NameError` before reaching any of this. Every doc showing the
  one-liner has been corrected to name `TD_MCP_REPO` first.
- **`resolve_mode` fell back to `embed` when the source was unreadable** — the
  one mode that cannot work without the text, guaranteeing a failure one step
  later. It falls back to `link` now.

`locate_bridge()` replaces the single guess with an ordered search: an explicit
`TD_MCP_BRIDGE_PATH`, `TD_MCP_REPO`, **the builder's own DAT File parameter**,
a verified `__file__`, `project.folder`, then the working directory — accepting
either a repo root or its `bridge/` folder at each. Not finding it now prints
the folders searched and the exact lines to fix it, instead of a misleading
"not readable".

The DAT-File lookup makes a new install path work with zero configuration:
**drag `bootstrap.py` into the network, right-click → Run Script.**

### Fixed — parameter names, guessed and wrong (field-reported)

The second real run got further — the component built — and then died setting a
parameter that does not exist:

```
td.tdAttributeError: 'td.ParCollection' object has no attribute 'pulse'
Context:/project1/td_mcp/control
```

TouchDesigner calls it **`onpulse`**. Transcribed the Parameter Execute DAT and
Execute DAT parameter pages from the operator help rather than guessing again:
`active`, `op`, `pars`, `valuechange`, `valueschanged`, `onpulse`,
`expressionchange`, `exportchange`, `enablechange`. Two of those were missing
entirely and mattered — `pars` was never set, and an empty **Parameters** field
watches nothing, so every callback on that DAT would have been dead even once
the name was right.

- **The double had agreed with the bug.** `_DEFAULT_PARS_BY_TYPE` listed
  `"pulse"` because the *builder* set `control.par.pulse` — the table was
  written from the code under test instead of from TouchDesigner's
  documentation, which is the one thing a double must never do. It is now
  transcribed from `Text_DAT.htm`, `Execute_DAT.htm` and
  `Parameter_Execute_DAT.htm`, with the sources named in a comment.
- **`FakeParCollection` now raises on assignment to an unknown parameter**,
  with TouchDesigner's own message. It used to create the attribute silently,
  so a typo was a no-op in tests and an exception in the field. Turning this on
  reproduced the reported failure in 16 tests.
- **`set_pars()` collects failures instead of aborting.** A wrong name used to
  kill the build midway and leave a half-configured component with a traceback
  and no other output. Failures are now reported at the end, named, with the
  component intact — and a test asserts the list is empty, so this stays loud.

### Fixed — `set_parameters` silently succeeded on a misspelling

Found while writing the first handler test for it. `set_parameters` is among
the most-used tools in the server and had **no test at all** — the double could
not express one until it modelled `op.par['name']`, the form the bridge uses at
three call sites.

Setting an unknown parameter was a bare `continue`, so:

```jsonc
set_parameters("/project1/noise1", {"perriod": 4.0})
→ {"ok": true, "applied": {}}          // nothing was set. Caller carries on.
```

For an agent this is the worst possible shape: it believes the network is
configured and debugs the wrong thing. Unknown parameters now come back as
`ok: false` with what *did* apply, the names that did not, and a close match
for each (`suggest_parameter`, case-insensitive second pass because TD
built-ins are lowercase and custom parameters are capitalised). The
close-match suggestion was a documented feature that existed only in the
offline `param_resolver`; the live path never had it.

### Fixed — the bridge had never compiled inside TouchDesigner (field-reported)

The third real run built the component and then, on `Active`:

```
DAT compile error: /project1/td_mcp/bridge
NameError: name 'StreamableHTTPMixin' is not defined
```

followed by six stacked `Module compilation error` tracebacks as every
callback on the component hit the same wall.

`from td_mcp.streamable_http import StreamableHTTPMixin` sat at the top of the
bridge in a `try/except` that set `STREAMABLE_HTTP_AVAILABLE = False` on
failure — and the handler class then inherited from the missing name
unconditionally. Inside TouchDesigner `td_mcp` is never on `sys.path`, so
**the bridge had never compiled there, in any version.** Every "paste it into
a Text DAT" instruction this project ever shipped led to this error. Pytest
runs with `td_mcp` importable, which is how 640 tests said otherwise.

Pulling the thread found three more problems in the same transport:

- **The mixin contributed nothing.** `_Handler` overrode every method it
  defined, including `_handle_jsonrpc` — so the protocol negotiation this
  release added to `streamable_http.py` never ran; the bridge kept answering
  `2026-07-28` to every client.
- **The bridge called three session helpers it never defined** —
  `_generate_session_id`, `_touch_session`, `_get_session` — a `NameError`
  waiting on the first JSON-RPC request.
- **`parent = _op(path) or parent()`** at three handlers. Assigning `parent`
  makes it a local for the whole function, so the fallback call raised
  `UnboundLocalError`. Only on the error path, which is how it survived: a
  bad parent path now says "parent not found".

`td_mcp/streamable_http.py` is deleted. The session store and negotiation
live in the bridge, which now imports **nothing** from `td_mcp`. Two guards
make that permanent: `scripts/check_bridge_stale.py` refuses any `td_mcp`
import under `bridge/`, and the test double **blocks `td_mcp` imports** the
way TouchDesigner does, so a dependent bridge fails in CI instead of in the
field. `_locate_bridge_dir` no longer trusts `__file__` either, so the chat UI
can be found beside a file-linked DAT.

- **The double now models `DAT.module`**: the DAT's text compiled lazily on
  first access with `me`, `parent` and an *operator-path* `__file__`, raising
  TouchDesigner's own "Module compilation error" on failure. Turning **Sync to
  File** on loads the file immediately, as the Text DAT docs say. That is
  enough to run the whole chain — startup DAT → environment applied → bridge
  DAT compiled with `td_mcp` blocked → **a real server bound on an ephemeral
  port** — and four new tests drive the real handler over HTTP: the legacy
  `/mcp` tool call, a 401, a JSON-RPC `initialize` that negotiates, and a
  JSON-RPC `tools/call` that reaches the double.
- **The builder starts the bridge at build time.** The token prints
  immediately, and a bridge that will not compile fails *there*, as one line
  that says which DAT to open, with the component intact — instead of six
  tracebacks after clicking `Active`.

### Fixed — every tool call died on `with ui.undo:` (field-reported, first live session)

The bridge compiled, started, printed its token — and then answered every
request with:

```
{"ok": false, "error": "'td.Undo' object does not support the context manager protocol"}
```

TouchDesigner's `ui.undo` is an `Undo` object with `startBlock(name)` /
`endBlock()` (Undo_Class). It is not a context manager, and `with ui.undo:`
sat at all three dispatch sites — legacy `/mcp`, `batch`, WebSocket — so
every tool, read-only ones included, failed before reaching its handler. The
README's headline claim, "every mutation is wrapped in `ui.undo` so one Ctrl+Z
reverts a whole agent batch", had never once been true in a real session.

The double had modelled `ui.undo` **as a context manager** — written from the
bridge rather than from the docs, the same mistake as `pulse`/`onpulse`. It
now models the real object, refuses the `with` protocol, and counts named
blocks, so a test asserts that a tool call opens exactly one block named
`td_mcp: <tool>` and closes it. `_undo_block` is tolerant: a host with no
`ui.undo` still runs the tool.

### Fixed — link-mode reload left the old server holding the port

Found while fixing the above. In link mode TouchDesigner recompiles the DAT's
module when the file changes — but the **previous** module's `serve_forever`
thread keeps running and keeps port 9980. The new module's `_server` is
`None`, so `stop()` did nothing and `start()` would fail with "address already
in use"; **Restart Bridge** could never have worked after an edit.

The server thread is the durable handle: its target is the bound method
`server.serve_forever`, so `_orphaned_servers(port)` finds a previous load's
server through `threading.enumerate()` and `start()`/`stop()` adopt it. No TD
storage involved — that is saved into the `.toe` and must never hold a socket.
Two tests reload the module against a real port and prove the adoption.

### Fixed — every handler touched TouchDesigner from the HTTP thread (field-reported)

With `ui.undo` fixed, the second live pass reached the handlers, and
TouchDesigner answered every one of them:

```
TouchDesigner objects cannot be accessed outside the main thread.
```

and put up a dialog: *"TouchDesigner objects cannot be referenced from
separate threads. Application may behave unpredictably or terminate."*

This is the cost the docs had flagged for not using a Web Server DAT: the
bridge's `HTTPServer` runs on its own thread, and every `_do_*` handler ran
there. Nor is `run()` a way back — called off the main thread it does not
raise, it corrupts TD silently (Embody v6.0.251, Derivative-confirmed). The
sanctioned pattern is a queue drained from the main thread, and that is what
the bridge does now:

- **The HTTP/WebSocket/JSON-RPC threads only enqueue.** `_invoke(tool, args)`
  puts a job on a queue and waits; nothing on those threads touches a TD
  object any more, including `GET /api/resource`.
- **The component's `startup` Execute DAT drains the queue on Frame Start**,
  on the main thread, calling `bridge.module.pump()` under an 8 ms time
  budget (`TD_MCP_PUMP_BUDGET_MS`). Latency is at most one frame. Calls that
  are already on the main thread — a tool calling a tool, the Textport — run
  inline, so nothing deadlocks on its own queue.
- **A missing or stalled pump fails fast with a diagnosis** ("the main-thread
  pump has never run … re-run bridge/bootstrap.py", or "… pulse Restart
  Bridge" after a link-mode reload) instead of hanging for the full timeout.
- The pump must not import the bridge before `start_bridge()` has applied
  the environment — a Text DAT imports on first `.module` access and the
  bridge reads its config at import — so `onFrameStart` checks a `_started`
  flag first. A test pins it.
- `start()` now prints **`bridge v<version> on TouchDesigner <build>`**, and
  `status()` reports `version`, `pump_alive`, `pump_age_seconds` and the
  queue depth.

The double gained a **frame loop** (`TDEnv.frame_loop()`) that calls
`onFrameStart` on every Execute DAT with Frame Start on, from a dedicated
thread — so the real handler is now exercised over a real socket *from the
wrong thread*, the way TouchDesigner will call it, and a test asserts the
tool ran on the pumping thread and not the HTTP one. Existing components
need the builder re-run once to gain the Frame Start callback.

### Fixed — `project.cook` does not exist

`project_info`, `get_performance` and `timeline` addressed `project.cook`
(`'td.Project' object has no attribute 'cook'`). Per Project_Class the frame
rate is `project.cookRate`; per TimeCOMP_Class the global timeline is the
Time COMP at `root.time` with `frame` / `seconds` / `rate` / `play` /
`start` / `end`. `timeline` now speaks that API and returns the full state;
`seek` clamps to `start`. The double had modelled `project.cook` — because
the bridge used it — and is now transcribed from the docs.

### Fixed — the first live session that got past the transport (31 of 34)

With the main-thread pump in place the bridge ran real tools inside a real
TouchDesigner 2025.33070 for the first time: create, wire, expressions,
GLSL compile errors read from the actual docked Info DAT, capture, observe,
export, snapshot, delete, JSON-RPC negotiation — and a real MCP client
spawning `td-mcp-live` over stdio, listing 47 tools and reading live project
data. Three calls failed, and the failures were all API-shape bugs the double
had been unable to see because it had been written from the bridge:

- **`'opacity' in node.par` is always False.** ParCollection has no
  name-based membership; iteration yields Par objects, so a string is never
  "in" it. `set_parameters` refused every real call with *"unknown
  parameter(s): opacity (did you mean opacity?)"*. Per ParCollection_Class,
  `par['name']` returns the Par **or None**; the bridge and `import_recipe`
  now use that, and the double answers `in` and `[]` the way TouchDesigner
  does.
- **`node.chans` is a method.** CHOP_Class: `chans(*patterns)` and
  `chan(nameOrIndex)` are methods; iterating the bound method is the
  *"'builtin_function_or_method' object is not iterable"* both `read_chop`
  calls returned. The double's `chans` property became a method too.
- **Default expressions were exported as configuration.** A container COMP
  ships with `resizecomp = me`; `export_recipe` was writing it into every
  recipe. Par_Class defines `isDefault` over value, expression *and* mode, so
  `_capture_parameters` now skips default parameters first, and the double's
  `isDefault` matches the definition.

Two more came out of the same session:

- **`capture_viewport` called a healthy Noise TOP black.** `TOP.numpyArray()`
  returns floats in 0..1 and the thresholds assumed 0..255, so a mid-grey
  render (mean 0.46) was `is_black` and every good build lost 20 points to a
  "black" viewport. Pixel data is now normalised to 0..255 before the
  thresholds, for the still verdict and for `observe`'s motion grid (where a
  full-scale change in 0..1 data sat *below* the static threshold). The
  double gained `FakeTOP.numpyArray()` returning float32 0..1, and `numpy`
  joins the `[test]` extra so the regression runs in CI.
- **A refused request RST'd the socket.** The handler answered 401/403 before
  reading the request body; on Windows, closing with unread bytes sends a
  reset and the client sees *"[WinError 10053] connection aborted"* instead
  of the status. It surfaced as a flaky test. The body is now consumed first,
  bounded by `TD_MCP_MAX_BODY_BYTES` (32 MiB).

And one that was the test client's fault but exposed a gap:
`build_and_verify`'s MCP schema said `op_type` where every other tool says
`type`. It now advertises `type` (and accepts `op_type`), passes `name`
through, and **`tests/test_argument_parity.py`** proves, by AST, that for all
47 tools the schema's properties are exactly the keys the registry lambda
reads, and that every key `TDClient` sends is a key the bridge handler reads.

### Verified — live in TouchDesigner 2025.33070

The third live pass: **37 of 37** smoke calls against a running session —
read-only inspection, then inside one scratch container: create by display
name and by opType, wire, `set_parameters` (and a close-match refusal),
`bind_parameter_expression` (good and bad), `read_chop` stats and values,
`diff_chop`, a GLSL TOP with a broken pixel shader whose compile error came
back from the real docked Info DAT, `clear_script_errors`,
`capture_viewport` (a mid-grey render correctly *not* black), `observe`,
`scan_network`, `validate_network`, `export_recipe` (expressions and DAT
text embedded, default expressions absent), `execute_python` confirming
`main_thread: True`, `snapshot_network`, `delete_node`, and a JSON-RPC
`initialize` + `tools/call` on the Streamable HTTP path. The project held
only `td_mcp` and `bootstrap` afterwards.

And the path an AI client takes: a real MCP client spawned `td-mcp-live
--mcp` over stdio, negotiated `2025-06-18`, listed 47 tools, read live
project data, ran `build_and_verify` (created, zero errors on all four
surfaces, offline score **100 A**) and cleaned up. **PASS.**

The last two bugs, from the pass before that:

- **`root` is an OP, not a function.** Nine `_op(path) or root()` fallbacks
  raised *"'td.baseCOMP' object is not callable"* whenever a path did not
  resolve; `timeline` hit it first. The double had supplied a callable.
- **`clearScriptErrors` is keyword-only** (*"Call contains unexpected
  positional arguments: Value:(False,)"*). Every OP diagnostic call now
  passes `recurse=` by keyword.

The bridge can also now be restarted from outside without a hand in
TouchDesigner: `execute_python` runs on the main thread, so a client can
schedule `stop_bridge(); start_bridge()` through TD's own `run(...,
delayFrames=10)` — it fires after the request completes, the new module
adopts the old server's port, and the token survives via the environment.

### Fixed — a deep pass through the MCP protocol found nine more (field-reported)

77 tool calls driven **through MCP** against the live session -- one client
speaking JSON-RPC to `td-mcp-live`, another to `td-mcp-offline` -- plus an
end-to-end loop where the offline server authors a network and the live server
materialises it. First run: 62/77. Now **77/77**.

**No MCP client had ever seen the offline server's tools.** `tools/list`
answered *"Handler returned an invalid result"* -- every one of the 57 tools
declared `inputSchema` as a bare property map (`{"spec": {"type": "string"}}`)
where MCP requires a JSON Schema *object* (`{"type": "object", "properties":
{...}}`). The SDK validates on the way out, so the in-process tests passed and
the wire was empty. `_input_schema()` now wraps them and turns the
non-standard `"optional": True` marker into a real `required` list.
`td_validate_live` -- the whole point of the live↔offline loop -- was also
never advertised or dispatched at all; it is now both (58 tools).

**`Connector.connections` holds connectors, not operators.** Per
Connector_Class the far end is `connector.owner`; there is no
`outputOP`/`inputOP`. Six sites read those inside a bare `except`, so
`get_connections`, `get_node`, `map_network` and `export_recipe` all reported
**empty wiring for every network**. `disconnect_nodes` failed outright, and it
was disconnecting the far-end (upstream *output*) connector, which would have
dropped every wire that output fed rather than the one asked for.

**`OP.type` cannot rebuild an operator.** It is the short, family-less form
(`'noise'`, `'constant'`); `OP.OPType` (`'noiseTOP'`) is what `COMP.create()`
takes. `export_recipe` recorded `type`, so re-importing a recipe died with
*"Unknown operator type. Value:'constant'"*. Recipes now carry `OPType`, and
every read reports both. The double had returned the full form for both, which
is why a round-trip looked sound in tests.

**`read_pop` reported no attributes for a 252-point sphere.** The API is
`pointAttributes` / `primAttributes` / `vertAttributes` -- *properties*, each
an iterable of Attribute objects with `name`/`size`/`type`/`vals`. There is no
`attributes()` method. Attributes are now grouped by class, values read from
`Attribute.vals`, and `numPrims` (a **method**, where `numPoints` is a
property) is reported too.

**Optimistic concurrency never worked on a table DAT.** `set_dat_text` hashed
the text it *sent*; TouchDesigner re-normalises a table's text on assignment,
so the returned sha never matched the next write and every CAS write was
refused. It now hashes what TD stores, and reports `normalized`.

**`find_nodes` treated a glob as a substring**, so the natural `noise*`
matched nothing. It now globs when the query contains `* ? [`, matches short
type or OPType, and de-duplicates.

**`get_resource` could not resolve any path.** `td://node/project1/x` arrives
without its leading slash, so the lookup was relative to the bridge DAT and
found nothing. Also `node.chans` was read as a property.

**`get_parameter_info` hid the expression.** It reported `mode=EXPRESSION` and
no `expr`, so an agent could see that a parameter was driven and had no way to
read, preserve or repair what drove it. `expr`, `bindExpr` and `isDefault` are
now included.

**`capture_viewport` returned base64 as prose.** The PNG was already attached
to the payload, but the MCP layer serialised the whole thing into one text
block -- kilobytes of base64 no model can use, and no image a client can
render. It now emits a real `ImageContent` block alongside a text block with
the base64 stripped out and a byte count in its place.

### Fixed — pausing the timeline wedged the bridge (field-reported)

`timeline pause` succeeded; every call after it timed out, and recovery took a
TouchDesigner restart. Pausing stops frames, the main-thread pump runs on
**Frame Start**, so a pause issued through the bridge disables the bridge --
including the `timeline play` that would undo it. Only someone at the keyboard
could recover it.

`timeline` now **refuses to pause** unless `force=true`, and says why. The
pump records `root.time.play` on every run so the stall message can name the
cause -- *"the TouchDesigner timeline is PAUSED ... Press Play"* -- rather than
offering a generic stall. The component's Execute DAT also gains
`playstatechange`, so pressing Play drains the backlog immediately instead of
on the next frame. **Existing components need `bridge/bootstrap.py` re-run
once to pick that up**; the refusal itself is in the bridge and is live as
soon as the bridge file is updated.

This is the sharpest edge of not using a Web Server DAT (whose callbacks are
network-driven and would not care about the timeline). The trade is documented
in `docs/TOUCHDESIGNER_COMPONENT.md`.

### Fixed — the exec guard refused most legitimate TouchDesigner Python

`execute_python` checked its forbidden builtins with `if name in code` -- a
substring test over the raw source. `par.eval()` is the commonest call in
TouchDesigner Python and it contains "eval", so **reading any parameter was
refused**: `str(d.par.file.eval())`, `me.par.Tx.eval()`, a variable named
`retrieval`, even the word "open" in a comment. It cost two silent probe
failures in one live session before the error text was actually read.

Substring matching was never a defence either -- `getattr(__builtins__,
'ev' + 'al')` walks straight past it. `forbidden_builtins()` now parses the
submitted code and matches a bare `ast.Name`, which is what a builtin call
actually looks like: `eval(...)` and `f = eval` are caught, `par.eval()` and
`"eval"` in a string are not. Code that does not parse is reported rather
than run, and the refusal names what is still allowed.

It remains a guard-rail against an obvious mistake, not a sandbox -- with
exec enabled a caller holding the token can reach anything TouchDesigner can,
as `docs/SECURITY.md` has always said.

### Documentation

Nine new pages under [`docs/`](docs/README.md), and the root docs updated to
match reality:

- **[TOUCHDESIGNER_COMPONENT.md](docs/TOUCHDESIGNER_COMPONENT.md)** — what goes
  into TouchDesigner and why, including a survey of how all 30 projects in the
  reference library package themselves (13 ship a binary `.tox`; mintiasaikoh
  and benoitliard generate theirs; dcc-mcp and superdwayne stage files and load
  them from a stub DAT).
- **[DIAGNOSTICS.md](docs/DIAGNOSTICS.md)** — the four error surfaces, in depth.
- **[INSTALL.md](docs/INSTALL.md)**, **[TOOLS.md](docs/TOOLS.md)**,
  **[AGENT_GUIDE.md](docs/AGENT_GUIDE.md)**,
  **[TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)**,
  **[TDN_FORMAT.md](docs/TDN_FORMAT.md)**, **[TESTING.md](docs/TESTING.md)**,
  **[SECURITY.md](docs/SECURITY.md)**, **[RAG.md](docs/RAG.md)**,
  **[ECOSYSTEM.md](docs/ECOSYSTEM.md)**.
- `ARCHITECTURE.md` §6 claimed the live loop did not call validate/score/heal.
  It does now; the section is rewritten and its remaining limitations are real
  ones — starting with the honest one: **none of this has been smoke-tested
  against a live TouchDesigner.**

### Tests

**803 collected, 803 passing, 0 skipped** (was 389 — the 6 numpy-gated skips now run, since `numpy` joined the `[test]` extra). Nine new suites:
`test_bridge_handlers`, `test_bridge_readers`, `test_tdn_fidelity`,
`test_motion`, `test_install_lifecycle`, `test_bootstrap`, `test_stdio_utf8`,
`test_protocol_negotiation` and `test_version_truth`.

---

## [1.11.0] — 2026-08-20 — Structured wiki KB (full official docs, offline)

The knowledge base grows from 1,091 curated chunks to **9,602** by ingesting a
complete local mirror of `docs.derivative.ca` — the tree TouchDesigner already
ships as *OfflineHelp*, or any saved dump. No network, no API keys, ~17 s to
parse 1,775 pages.

### Added
- **`td_mcp/kb/wiki_ingest.py`** — structured MediaWiki ingestion, standard
  library only. Reads each page's `RLCONF` metadata block (`wgPageName`,
  `wgTitle`, `wgCategories`), `og:url`, and `article:modified_time`, then walks
  the body with a subtree-skipping `HTMLParser` that drops navigation chrome
  (TOC, `mw-editsection`, `catlinks`, lingo tooltips) instead of flattening it
  into the text. Produces **one chunk per section**, so a retrieval hit points
  at *Blur TOP § Parameters - Blur Page*, not a whole page.
  - **Deep-link citations.** Every chunk carries the section's MediaWiki anchor
    as `url#anchor`, so a cited answer opens at the exact section.
  - **Title-prefixed text.** Each chunk begins `"<Page> — <Section>"`; a bare
    parameter description is meaningless without the operator it belongs to.
  - **Parameter names harvested into tags.** `<code>` runs inside Parameters /
    Members / Methods sections become chunk tags, so lexical retrieval matches
    the *internal* name an agent must actually write (`size`, `horzandvert`) —
    not just the human label.
  - **Family + page type from wiki categories.** `TOPs` → TOP operator,
    `TOP Classes` → TOP Python class, for all seven families incl. POP; falls
    back to the title suffix, then `concept`.
  - **Inherited class sections dropped.** Every `*_Class` page re-embeds the
    full `OP Class` / `TOP Class` docs; those blocks are skipped in favour of
    the canonical pages, and a class whose members are entirely inherited still
    gets one resolvable chunk rather than vanishing.
  - **Boilerplate deduplicated across pages.** "Parameters - Common Page" and
    "Common Operator Info Channels" are byte-identical on ~150 operator pages;
    they are emitted once (first page in sorted order wins) so the same 9 KB of
    text cannot drown lexical ranking.
  - **Experimental twins skipped.** `Experimental-X` is dropped when the
    released `X` page exists in the same mirror, and POP/experimental pages are
    stamped `min_version = 2023.10000` so version-filtered queries exclude them.
  - **Deterministic.** Sorted walk and stable ids, so the build is reproducible
    and the KB integrity receipt stays valid.
- **`build_kb --wiki-root / --no-wiki / --wiki-limit`** — wiki ingestion is now
  part of the deterministic KB build, auto-detecting `TD_MCP_WIKI_ROOT`, the TD
  install's OfflineHelp tree, or a sibling `TD HELP` dump. A fresh clone with no
  mirror builds exactly as before.
- **Version reconciliation in `build_kb`** — curated seeds are the authority on
  build gates (PBR MAT ≥ 2022.20000, POPs ≥ 2023.10000). Their `min_version` now
  propagates onto imported corpus/wiki chunks of the same title, closing a leak
  where a version-filtered query could still surface a gated operator through an
  unstamped twin chunk.
- **Exact-alias nickname boost** — a one- or two-word query that exactly matches
  a curated chunk's alias (`"movie"` → Movie File In TOP) boosts that chunk,
  which a 9,602-chunk lexical index would otherwise bury.
- **`tests/test_wiki_ingest.py`** — 19 tests over hand-written MediaWiki-shaped
  fixtures; no TouchDesigner install or docs mirror required.

### Fixed
- **Eval over-counted recall and reported nDCG above 1.0.** A retrieved chunk
  was credited against the expectation set as a flat membership test, so one
  expectation could be satisfied twice — `render_top` and its `corpus_render_top`
  twin each counted — and a query missing a genuine expectation still scored
  1.000. Each expectation is now credited to at most one retrieved chunk. This
  **lowers the previously reported figure**: measured honestly, the curated-only
  KB scores recall@5 **0.991**, and the wiki-backed KB **1.000**.
- **`offline_import` bricked the KB it was meant to grow.** It appended
  naively tag-stripped, 4,000-char-truncated pages to `chunks.jsonl` *after* the
  build, which invalidated `kb_receipt.json` — and the retriever then refused the
  whole KB as corrupted, degrading to zero documents. It is now a thin wrapper
  that rebuilds through `build_kb`, so the receipt covers the wiki content.
- **Strategy-count test asserted a magic number.** `test_six_strategies`
  hardcoded 6, but the count is one per chunk category plus two; a KB built with
  a wiki mirror legitimately has 7. It now asserts the composition.

### Changed
- `td_docs_search` renders `Page § Section` headings, `td_docs_read_page`
  filters on the structured `section` field and cites its source URL, and
  `td_docs_browse` lists sections rather than only page titles.
- The eval set gains 7 wiki-coverage queries, marked `needs: "wiki"` and skipped
  automatically when the KB was built without a mirror, so CI stays green.
- Eval expectations accept OR-groups (a nested list) for queries where more than
  one document is a correct canonical answer.

---

## [1.10.0] — 2026-08-19 — Ecosystem sweep (last-15-days commits)

Absorbed from reference repos that moved between 2026-08-04 and 2026-08-19.
All 28 repos under `github-mcp/` were re-pulled; 6 had new commits, and each
item below traces to one. See `PICKED_FROM.md` for the full provenance table.

### Security
- **Code-bearing route guard** (Pantani/tdmcp #143, 2026-08-11). `TD_MCP_EXEC_MODE=off`
  previously disabled `execute_python` and nothing else, while five other routes
  still handed caller-supplied Python to TouchDesigner: parameter expressions
  (`set_parameters` with `{"expr": ...}`), `bind_parameter_expression`, a DAT's
  text (`set_dat_text`), executable operator types (`create_node` of a
  Script/Execute/GLSL/Expression op), a DAT's `file` parameter, arbitrary
  `exec_node_method` calls, and `import_recipe` blueprints carrying any of the
  above. Exec-off now refuses **every** code route, naming which one it caught;
  `exec_node_method` keeps an allowlist of recompute/reset methods that evaluate
  no caller text. Detection is on the trailing identifier, so `scriptCHOP`,
  `glslmultiTOP` and `textDAT` resolve without an operator-type table.

### Added
- **Worker-thread `run()` lint** (dylanroscover/Embody v6.0.251, 2026-08-17).
  Derivative confirmed on 2026-08-17 that calling TD's global `run()` off the
  main thread does **not** raise on current builds — it silently corrupts TD
  state and crashes later, far from the call site. `execute_python` and
  `set_dat_text` now statically lint submitted Python and ride a
  `THREADING WARNING` back on the response at **write** time, since nothing
  catches it at runtime. Advisory only: the write still lands. Bounded up
  front (128 KB cap, `run(` prefilter before parsing, per-target dedupe,
  64-finding cap), and unparseable source lints to nothing so a fragment is
  never failed by its own lint.
- **Bridge/server version handshake** (quentinR2/TouchDesignerMcp #8, 2026-08-18).
  The bridge is installed by pasting a file into a `.toe`, so it goes stale
  invisibly — the project keeps working until the server calls a tool added
  after the paste, which fails as an unknown tool with no hint why. The bridge
  now stamps `BRIDGE_VERSION`, returns it from `project_info`/`describe_td_tools`,
  and `TDClient` resolves it once per client and attaches a warning naming both
  versions and the fix. `scripts/check_bridge_stale.py` fails CI when the stamp
  drifts from `pyproject.toml`, so the signal cannot silently rot.
- **Snapshot provenance on doc lookups** (Pantani/tdmcp #150, 2026-08-11). The
  corpus is an imported snapshot, not the running build, so a miss was being
  read as proof an operator does not exist. `corpus.operator_lookup` now returns
  `found` / `lookup_status` / `data_version`, and `td_docs_operator` prints an
  explicit "not in the documentation snapshot — this does not prove it is absent
  from your build" notice plus the nearest real operator names. Hits cite the
  snapshot they came from.
- **Close-match operator suggestions**: `corpus.nearest_operator_names` (difflib,
  with a leading-word fallback so a wrong family suffix like "Blur COP" still
  suggests "Blur TOP"), surfaced on every lookup miss.
- **`tests/bridge_pure.py`**: execs the bridge's pure-helper block straight out
  of the shipped source instead of re-typing it into the tests, so bridge tests
  can no longer drift from the bridge.

### Fixed
- **`td_build` reported the legacy generation, not the release** (dcc-mcp #5,
  2026-08-13). `project_info` returned `app.version`, which still reports `099`;
  the public `year.build` identifier lives on `app.build`. Every version-compat
  check compares against `2023.11000`-style corpus builds, so `td_build` was
  unusable for the one job it had. Now derived from both, with the raw
  generation kept as `td_version`.
- **Warnings were invisible, or counted as errors** (Pantani/tdmcp #146,
  2026-08-11). `get_errors` returned only `node.errors` as bare strings.
  It now returns severity-tagged `diagnostics` plus `error_count` /
  `warning_count` (and `warnings`), with `errors` unchanged for compatibility,
  so a caller cannot mistake a warning for a failure.
- **`version_mismatch_warning` froze the server version at import**: binding
  `__version__` as a default argument ignored the installed package's real
  version; it is now resolved at call time.

### Changed
- Version bumped to **1.10.0**; `BRIDGE_VERSION` tracks it, enforced by
  `scripts/check_bridge_stale.py`.
- Test suite: 288 → 367 passing.

---

## [Unreleased]

### Added
- **Custom C++ operator knowledge base** (`docs/CPP_CUSTOM_OPERATORS.md`): the
  compiled-operator SDK (CPlusPlus CHOP/TOP/DAT/SOP/POP) distilled from the
  Plugin_FFT and PluginBuilder_V2 reference projects — C-ABI exports, cook
  callbacks, parameter discipline, CHOP/TOP-CPU/CUDA buffer patterns, the
  TripleBuffer hard-real-time cook-thread architecture, FFTW planner hazards,
  and the PluginBuilder build/hot-reload workflow. The `td-building` skill
  links to it.
- **Field-verified API traps** (from Embody v6.2.51, probed on TD
  2025.33230) in `skills/td-building/SKILL.md`: `Par.default` never sets a
  value; the Extension Object parameter is a constant-mode Str par (never
  `.expr`); `findChildren(depth=N)` matches exactly; a Timer CHOP ships with
  `cyclelimit` on / `maxcycles` 4; a CHOP Execute DAT demands its CHOP every
  frame (and Execute DAT `framestart` defaults off); `allowCooking=False` is
  COMP-only. Upstream account: `UPSTREAM_SYNC_2026-09-14.md`.

### Fixed
- **`set_flags` guidance for `allowCooking`**: setting `allowCooking=False` on
  a non-COMP raises `tdError` in TouchDesigner (while `=True` is accepted
  anywhere, so a mixed-type gate passes its enable pass and aborts on
  disable). The bridge now returns actionable guidance ("gate a non-COMP with
  the bypass flag or remove its demand") instead of a raw error string, and
  the API double models the raising behavior.
- **Empty-index crash**: when `chunks.jsonl` is missing (fresh clone, no KB build),
  the RAG `Index` no longer raises `IndexError` — scorers return `[]` and
  `Retriever.search` degrades to "no docs" instead of crashing. Added
  `tests/test_retriever.py` regression suite (§IMPROVEMENT_PLAN 4.1).
- **CI green on fresh clone**: the GitHub Actions workflow now installs `.[test]`
  (includes `networkx` + `pytest`), builds `chunks.jsonl` via
  `python -m td_mcp.kb.build_kb` before running pytest, and `pyproject.toml`
  declares `test` extra + `[dependency-groups] dev` so `uv run pytest` works
  standalone (§IMPROVEMENT_PLAN 4.2).
- **Packaging**: switched to `find` package discovery so `td_mcp.util` (previously
  missing from the explicit packages list) is included in built distributions.

### Added
- **Citable retrieval**: every KB chunk now carries a `url` permalink
  (`https://docs.derivative.ca/<op>`) from the merged MIT corpus and curated
  records; `td_docs_*` responses print a `link:` citation (§IMPROVEMENT_PLAN 2.1).
- **Family disambiguation**: looking up a bare operator name that is ambiguous
  across families (e.g. "Noise" → Noise TOP/CHOP/SOP/POP) now emits a warning
  listing all matches and the families involved, in `td_docs_operator`,
  `td_docs_parameter`, and `td_docs_search` (§IMPROVEMENT_PLAN 2.1).
- **SQLite-backed session memory** (§2.3): `td_mcp.memory.SessionMemory` now
  stores turns in a stdlib `sqlite3` FTS5 table instead of JSONL. Recall ranks
  by `trust_tier` (`official > bundled > personal > community > experimental`)
  first, then keyword overlap, then recency. `td_memory_save` accepts an
  optional `trust_tier` argument; the `td_memory_save`/`td_memory_recall` tool
  surface is unchanged. Path overridable via `TD_MCP_MEMORY_DB`.
- **Opt-in observability sink** (§2.3): `td_mcp.observability.TraceLog` records
  LLM-style span rows (tool calls, LLM calls, timed contexts) to a SQLite
  trace log. Gated behind `TD_MCP_OBSERVE` (unset = zero-overhead no-op).
  Every `call_tool` in the offline server is now traced when enabled.
- **Wiki-index fusion** (§2.2): `SqliteWikiStrategy` consumes a
  `touchdesigner-wiki-rag` SQLite FTS5 index (`manual.db`) and fuses its hits
  into the RRF pool with a `wiki:` document URI. Opt-in via `TD_MCP_WIKI_DB`
  (path to the wiki-rag DB) or the `wiki_db` arg on `ParallelRetriever`.
  No chromadb/sentence-transformers needed for this path.
- **Live↔offline verification loop** (§3.1): `TDClient.build_and_verify` now
  feeds the created network + `capture_viewport` verdict into the offline
  `td_validate_live` orchestrator, so a black/flat/transparent render lowers
  the score and produces recovery hints. `score_build` accepts a
  `viewport_verdict` field with `black`/`flat`/`transparent` penalties.
- **MCP 2026-07-28 migration plan** (§5.1): added `MCP_2026_MIGRATION.md`
  auditing the SDK 2.0.0 upgrade, stateless Streamable HTTP removal, and
  auth middleware changes needed for protocol revision 2026-07-28.
- **Bounded operations** (§6.1): env-tunable caps in the bridge — batch size
  (`TD_MCP_MAX_BATCH`), parameter count (`TD_MCP_MAX_PARAMS`), traversal depth
  (`TD_MCP_MAX_DEPTH`), CHOP samples (`TD_MCP_MAX_SAMPLES`), DAT rows
  (`TD_MCP_MAX_ROWS`), DAT text bytes (`TD_MCP_MAX_DAT_BYTES`) — all enforced
  server-side.
- **`set_dat_text` with optimistic concurrency** (§6.1): new live tool writes a
  DAT's text and accepts an `expected_sha256` guard; concurrent clobbers are
  refused with the actual hash.
- **Traceback/path redaction** (§6.2 TDPilot H-1): bridge error responses
  redact user home paths (`~/...`) and `.td_mcp` (`<TD_MCP_HOME>`) so 500s
  don't leak the operator's layout.
- **Schema↔handler parity tests** (§6.2 TDPilot): `tests/test_parity.py` asserts
  the live tool registry, `tools/list` metadata, HTTP schema surface, and TD
  bridge dispatch stay in lockstep. Caught a real drift: `build_and_verify`
  was advertised but missing from the bridge dispatch.
- **Adaptive HyDE** (wiki-rag): HyDE now fires only when the base fused pass
  scores below a threshold (`hyde_trigger`), and the hypothetical-doc result is
  kept only if strictly better. Always-on HyDE remains available via explicit
  opt-in.
- **Operator-aware intent boost** (TrueFiasco, MIT-safe reimpl): when a query
  names a known operator, its chunks get a hard RRF boost, so
  "noise top amplitude" surfaces the Noise TOP parameter chunks over generic
  matches.
- **Freshness banner** (wiki-rag): opt-in `TD_MCP_FRESHNESS=1` checks the wiki
  `recentchanges` feed against a `fetch-manifest.json` (cached hourly,
  offline-silent) and prepends a "⚠ STALE INDEX" banner to doc results.
- **L0/L1/L2 doc tiering** (wiki-rag): new `td_docs_browse` (L0 section map),
  `td_docs_read_page` (L2 full page), and `manual://index` +
  `manual://operators/{family}` MCP resources.
- **Token-efficient reads** (vedant1317): `get_non_default_params` live tool
  returns only non-default params (the bridge's `get_node` already emits them;
  this exposes them directly).
- **Exec-mode tiers** (TDPilot): `TD_MCP_EXEC_MODE` supports
  `off|restricted|standard|full`; restricted refuses `exec`/`eval`/`open`/
  `__import__` and other dangerous builtins before execution.
- **Image-block viewport** (mintiasaikoh): `capture_viewport` attaches base64
  PNG image content so MCP clients can render the render output directly.
- **KB integrity receipt** (TrueFiasco): optional `kb_receipt.json` pins the
  SHA-256 of `chunks.jsonl`/`embeddings.jsonl`; on mismatch the retriever
  refuses to load and degrades loudly instead of silently serving a bad index.
- **`td_scaffold_show`** (ai-brain): three opinionated show scaffolds (`vj`,
  `audio_reactive`, `installation`) with ai-brain's canonical section layout
  (audio_in/analysis/bus/scene_bank/fx_rack/mixer/mapper/monitor/safety).
- **Name-integrity eval gate** (TrueFiasco): `rag/eval.py --name-integrity`
  verifies every expected chunk id in the eval set resolves to a real KB chunk
  (0 unresolved / 0 retokenized) and reports per-family corpus coverage.
- **KB receipt generator**: `build_kb` now writes `kb_receipt.json` alongside
  `chunks.jsonl` so the integrity check is populated automatically.
- **Bridge staleness guard** (quentinR2): `scripts/check_bridge_stale.py` fails
  CI if the bridge's `_DISPATCH` surface drifts from the live tool registry;
  wired into `.github/workflows/ci.yml`.
- **Param-family expansion** (TrueFiasco AGPL reimpl, MIT-safe): list-valued
  params expand to TD's flat suffix params (t → tx/ty/tz, color → colorr/g/b,
  fromrange → fromrange1/2); `param_resolver.expand_params()`.
- **Conversation compaction** (TDPilot): `memory.compact_messages()` summarizes
  older turns into one text-only synthetic message, keeps recent N verbatim,
  pure local heuristics, no LLM call.
- **Technique memory cycle** (TDPilot): `memory.TechniqueStore` with validation
  ladder (candidate → validated_local → validated_portable), replay auto-
  promote/demote, scope promotion (project → global), SQLite-backed.
- **Structured exec results** (TDPilot): bridge `execute_python` returns
  `result`/`result_type`/`result_is_structured` with JSON-safe conversion of
  TD objects.
- **`get_parameter_info`** (touch_mcp): full per-parameter schema — label,
  value, mode, default, page, style, bounds, menu names/labels.
- **`bind_parameter_expression`** (mrinalghosh): sets par.expr, snaps mode to
  EXPRESSION, evals, and returns *new* cook errors so bad expressions never
  silently no-op.
- **Gotcha-annotated templates** (mrinalghosh/quentinR2): 5 templates with
  encoded gotchas (`chop_source_with_null`, `glsl_top_vec4_uniform`,
  `audio_in_with_analyze`, `feedback_loop_top`, `render_pipeline`) exposed via
  `td_gotcha_template`.
- **Source registry + show-readiness checklist** (ai-brain):
  `td_source_registry` (license/TD-version-vetted sources) and
  `td_show_readiness` (before_automation/before_show/asset_intake).
- **Activity log + history recall** (TDPilot): `activity.ActivityLog` ring
  buffer (200 entries) with `td_activity_log`; `td_history_recall` searches
  across session memory + technique store; `memory.pre_turn_injection()` for
  ambient pre-turn context.
- **Per-operator version compat** (bottobot): `td_docs_version_compat` reports
  addedIn/removedIn/changedIn compatibility against a target build, using the
  corpus compatibility manifests.
- **Catalog refresh** (§7.1): `TouchDesigner_MCP_Servers.md` TD_MCP row rewritten
  from placeholder to v1.9+ ultimate status; README documents the `chunks.jsonl`
  build step + fresh-clone note.
- **One-command install** (§7.3): `scripts/install_all.py` installs the package,
  builds the KB, writes client configs + skill, and prints registration JSON.
- **Activity log wired** (TDPilot): every offline `call_tool` now records a
  duration + ok status in the activity ring buffer (was previously exposed but
  not integrated).
- **Score-floor abstention** (TrueFiasco): `ParallelRetriever(score_floor=N)`
  returns `[]` when the best fused score falls below N, so out-of-domain
  queries abstain instead of surfacing weak garbage.
- **Local OfflineHelp ingestion**: `kb/offline_import.py` walks TouchDesigner's
  bundled `Samples/Learn/OfflineHelp/https.docs.derivative.ca` mirror and
  appends pages to `chunks.jsonl` — full wiki coverage with zero network.
- **`td_tool_batch`** (TDPilot): run multiple offline tools in one bounded
  round-trip; dispatcher late-bound after all tool functions are defined.
- **Name-integrity as pytest** (TrueFiasco): `tests/test_wave7.py` asserts the
  gate passes, not just via CLI flag.
- **Experimental techniques KB** (bottobot): 7 category files copied into
  `kb/corpus/experimental/` (glsl, gpu-compute, machine-learning,
  generative-systems, audio-visual, networking, python-advanced) and exposed
  via `td_docs_experimental` with category/technique aliases and code toggling.
- **Skills pack expanded** (cacheflowe): `skills/td-building/SKILL.md` now
  carries the pull-based philosophy, family map, critical conventions (par
  names, geometryCOMP, Feedback wiring, GLSL Vectors page), Python essentials,
  and the common-mistakes list.
- **RAG wave 9**: perfect eval recall (1.000 at k=5, up from 0.966) via
  plural stemming ("pops"→"pop"), precise full-name operator boost (only
  whole operator names or 2+ word aliases, both curated + corpus chunks),
  family-overview boost for workflow queries, audio-reactive tutorial boost,
  sibling-operator disambiguation in search output (wiki-rag guardrail:
  "Noise TOP" flags Noise CHOP/SOP/POP), and a new `td_kb_stats` tool.
  MRR 0.795 / nDCG 0.802 (up from 0.776 / 0.775).
- **Simplification wave**: exec mode reduced from 4 tiers to 2 (`on`/`off`
  with legacy aliases mapping to `on`); dead code removed from
  `td_docs_experimental`; `PICKED_FROM.md` created to trace every technique
  merged from the reference repos.
- **Tool parity bug fixed**: 13 tools were advertised in `list_tools` but
  missing from the `_OFFLINE_DISPATCH` used by `td_tool_batch`. Fixed — all
  56 tools now dispatch correctly.

### Fixed — 2026-09-14 RAG hardening
- **Experimental techniques were search-invisible.** The 7 bottobot technique
  categories lived only in `kb/corpus/experimental/` and were read by
  `td_docs_experimental` but never emitted into `chunks.jsonl` — they were
  invisible to BM25/RRF, score-floor abstention, version reconciliation and
  `kb_receipt`. `corpus_chunks()` now calls `experimental_technique_chunks()`
  (added a `_clean` helper in `corpus.py` for compact tokenization), so each
  technique becomes a `category: technique` chunk reachable via
  `td_docs_search`. `tests/test_retriever.py` guards this.
- **`build_index` dense path left `embeddings.jsonl` unpinned.** Re-pin
  `kb_receipt.json` from `build_index.py` after writing embeddings so the
  integrity receipt covers the dense vectors too.
- **`td_kb_stats` under-reported.** Now also returns a `techniques` count and
  includes technique chunks in the per-category breakdown.
- **Eval was wiki-hostile on wiki-less builds.** `test_full_eval_recall`
  iterated raw `QUERIES` (including `needs: "wiki"` ones) and failed when no
  wiki mirror was present (fresh clone / Ubuntu CI). It now filters through
  `applicable_queries`, matching the helper's documented intent — wiki queries
  still run where a mirror exists.
- **`scrape.py` presented as viable.** It is no longer wired into `build_kb`
  or CI and can corrupt the receipt if run; README/README tree now mark it
  DEPRECATED in favor of `wiki_ingest.py`.

---

## [1.9.0] - 2026-07-10

Ultimate-merge pass: features mined from the 13 reference TD-MCP repos
(`github-mcp/`) and folded into the Python codebase.

### Added
- **`td_analyze_build`** — liveness/dead-weight analysis of a network description
  (tdmcp idea): flags isolated nodes, only-fed nodes, empty COMPs, and broken
  file/path dependencies (ISOLATED / NO_OUTPUT / EMPTY_COMP / BROKEN_FILE_DEP).
- **`td_diff_networks`** — structural A/B diff of two builds (twozero /
  TD_Builder idea): added/removed/changed operators with parameter deltas and
  connection deltas.
- **`td_optimize_layout`** — deterministic, collision-free node placement
  (tdmcp / Embody idea) so generated nodes never pile up at the origin.
- **`td_resolve_params`** — normalizes friendly parameter names (`freq`) and
  loose menu values (`0`) to exact TD codes via the corpus schema
  (TD_Builder `param_name_resolver`); prevents silent no-op params.
- **`td_docs_combos`** — operators that commonly work *together* with a given
  one, from corpus `workflowPatterns` co-occurrence (relationship expansion).
- **Output budgeting** (`td_mcp/util/output_budget.py`): doc-search responses
  are capped by `TD_MCP_OUTPUT_MAX_CHARS` and report an explicit omission marker
  instead of silently truncating (TD_Builder `output_budget` idea).
- **MCP `prompts` are now first-class** in both the offline and live servers:
  `prompts/list` + `prompts/get` expose the expert personas and phase prompts.
- **Knowledge-graph co-occurrence** (`rag/knowledge_graph.combo_related`) for
  workflow/relationship queries.

### Changed
- Offline tool catalog is now **45** tools (was 40); live server unchanged at 39.

---

## [1.8.0] - 2026-07-10

Review pass: fix runtime crashes found during a full code + docs review.

### Fixed
- **In-TD bridge JSON-RPC was completely broken.** `td_mcp_bridge.py` called
  `self._handle_jsonrpc(...)` which was never defined, so every request to the
  `/jsonrpc` (Streamable HTTP) endpoint raised `AttributeError`. Implemented a
  real JSON-RPC 2.0 handler (`_handle_jsonrpc`) supporting `initialize`, `ping`,
  `tools/list`, `tools/call`, `resources/*`, `prompts/list`, JSON-RPC **batches**,
  and **notifications** (no longer hangs / 500s).
- **Live stdio MCP server never started.** `TD_MCP_MODE=mcp` / `--mcp` discarded
  the `Server` returned by `_run_stdio_server()` and exited. It now runs the
  server over stdio via `mcp.server.stdio`.
- **Agent recovery crashed on every tool failure.** `_execute_with_recovery`
  referenced an undefined `ErrorRecovery.apply_fallback`, and `_execute_parallel`
  referenced an undefined `_PARALLEL_EXECUTOR` (so the `execute_parallel` tool
  also crashed). Both now work: parallel calls run through a `ThreadPoolExecutor`
  and failures attach a structured recovery hint from `td_mcp.tools.recovery`.
- **`build_kb.py` mis-assigned a knowledge-base field.** A stray `"stream"`
  positional for *Touch Out TOP* was captured as `min_version` instead of being
  dropped; removed.
- **`bootstrap.py`** had a duplicated module header (executed at import) and a
  dead tail that redefined `AUTH_TOKEN` at import time; both cleaned up.

### Changed
- Live stdio MCP server now reports `td_mcp.__version__` in `serverInfo`
  (already done for the HTTP transport), so both transports are consistent.
- Removed an unused import (`python_class_for_operator`) from `server_offline.py`.

---

## [1.7.4] - 2026-07-10

Server improvement + master-plan cleanup.

### Added
- **`scripts/bump_version.py`** — bumps `pyproject.toml` + the top `CHANGELOG.md`
  heading in one step; warns on any stale version mentions. Single source of truth
  for the version (`td_mcp.__version__`).
- Cleaned and brought **`TD_MCP_Master_Plan.md`** up to date: accurate file layout,
  shipped/pending roadmap table (incl. hygiene/self-heal items), and removed
  references to the deleted `TaskPlanner` / `InteractiveClarifier` classes.

### Changed
- Offline MCP server (`td-mcp-offline`) now reports its version via
  `td_mcp.__version__` in `serverInfo` (consistent with the live server).
- `COMMIT.md` documents the simplified, single-command version bump.

---

## [1.7.3] - 2026-07-10

Repository review pass: consistency, dead-code removal, and public-repo hygiene.

### Added
- **`.github/workflows/ci.yml`** — GitHub Actions running `uv run pytest` on push/PR.
- **`.gitattributes`** — normalize line endings to LF across OSes.
- **`CONTRIBUTING.md`** — contribution guide pointing at `COMMIT.md`.

### Changed
- `pyproject.toml` version bumped to `1.7.3` (now matches the changelog head).
- `ARCHITECTURE.md` layout tree completed (skills/, scripts/, tests/, docs, configs);
  test count described as "150+"; dead-scaffolding limitation note updated (removed).
- `README.md` layout tree + docs table updated (CI badge, COMMIT/CONTRIBUTING, .github).

### Fixed
- `td_mcp/config_gen.py` gained a `main()` / `__main__` block so
  `uv run python -m td_mcp.config_gen` actually writes configs (was a silent no-op).
- Removed dead `TaskPlanner` / `InteractiveClarifier` classes from
  `bridge/td_mcp_agent.py` (unused; `chat` uses `_plan_task` / `_ask_user`).

### Cleaned
- `td_mcp/kb/chunks.jsonl` (generated) untracked and added to `.gitignore`.

---

## [1.7.2] - 2026-07-10

### Added
- **`COMMIT.md`** — pre-commit checklist: regenerate `SUMMARY.md`, full Markdown
  documentation pass (edit all `.md` to match current code), sync `pyproject.toml`,
  update this changelog, run tests, then explicit stage / commit / push.

---

## [1.7.1] - 2026-07-10

Repository cleanup and a code-free summary generator.

### Added
- **Code-free repository summary generator** (`scripts/generate_summary.py`) — walks the
  repo and emits `SUMMARY.md` (overview, architecture, directory tree, and a short
  description of every tracked file) with **no source code inlined**. A `repomix.config.json`
  is provided for anyone who wants a full source pack via `npx repomix` (off by default).
- **`LICENSE`** (MIT) — previously only referenced in the docs.
- **`td_mcp/tools/__init__.py`** — explicit package marker; `td_mcp.tools` added to the
  `pyproject.toml` `packages` list.

### Changed
- `README.md` rewritten: accurate layout tree, full 40/39 tool catalog, relative doc
  links, fixed the stale chunk count (216 → 1,091) and recall figure.
- `HOW_TO_USE.md` hardcoded absolute repo paths replaced with `<REPO_DIR>`.
- `pyproject.toml` version bumped `0.1.0` → `1.7.0` to match this changelog.

### Cleaned
- `.gitignore` extended (`repomix-output.md`, `.td_mcp/`).

---

## [1.7.0] - 2026-07-10

Third inspiration sweep — orchestration / continuity / packaging ideas from the
survey, plus exposing them as offline MCP tools.

### Added
- **Multi-instance discovery (twozero)**: `td_mcp.discover` — `discover_instances()`
  probes known TD-MCP ports (9980/9988/9870/8053/40404/8765) with an injectable
  probe, so an agent can pick which open TD to target. Exposed as `td_discover`.
- **Session memory (tdmcp Obsidian / AI session memory, Embody)**: `td_mcp.memory`
  — local JSONL memory of interaction turns with keyword-overlap `recall()` and
  `summarize()`. Gives an agent continuity across sessions with no vector DB.
  Exposed as `td_memory_save` / `td_memory_recall`.
- **Spatial pointer resolver (twozero `*here`/`*this`)**: `td_mcp.spatial` —
  `resolve_pointer()` / `resolve_args()` turn `*here` (current network) and
  `*this op` (selected operator) into concrete paths for the live client.
- **Progress reporting (touchdesigner_agent_mcp `report_progress`)**:
  `td_mcp.progress` — structured `{step, total, percent, label}` updates for long
  builds.
- **Project bundling `.mcpb` (tdmcp multi-client packaging)**: `td_mcp.bundle` —
  `package()` zips the project with a `server.json` manifest (excluding
  `.venv`/`__pycache__`/etc.), `read_manifest()` reads it back.
- **Recipe scaffolding from a network** (tdmcp `scaffoldRecipeFromNetwork`):
  `td_scaffold_recipe` turns a TDN/operator description into a reusable recipe
  blueprint via `recipe_vault.draft_recipe_from_chain`.
- **4 new offline MCP tools** (READ_ONLY): `td_discover`, `td_memory_save`,
  `td_memory_recall`, `td_scaffold_recipe`. Offline server now exposes 35 tools.
- **Tests**: `tests/test_discover.py`, `tests/test_memory.py`, `tests/test_spatial.py`,
  `tests/test_progress.py`, `tests/test_bundle.py`, `tests/test_offline_more_tools.py`
  (19 new cases; suite now 137 passing).

## [1.6.0] - 2026-07-10

Second full inspiration sweep — more high-value, implementable ideas, plus
exposing them as **callable offline MCP tools** so an agent can actually use
them.

### Added
- **Macro recorder / replay (tdmcp)**: `td_mcp.macro` — `MacroRecorder`
  records tool calls (tool/args/result), dedupes, serializes, and replays via
  any dispatcher (e.g. the live `batch`).
- **Version compatibility + error cache (8beeeaaat)**: `td_mcp.compat` —
  `check_compat()` (MAJOR=error / MINOR=warning / PATCH=tolerated) and an
  `ErrorCache` (TTL) so a flapping bridge doesn't spam identical transport
  errors.
- **Expert prompts (TD_Builder `get_expert_prompt`)**: `td_mcp.prompts` — phase
  personas (td_designer, network_builder, td_glsl_expert, td_python_expert,
  ui_expert, critic) routed per build phase (plan/build/self_improve).
- **Performance analyzer (TD-Codex)**: `td_mcp.perf` — classifies fps, ranks
  slowest cooks, and emits concrete optimization suggestions from a snapshot.
- **Media-server connectors (TD-Codex)**: `td_mcp.showcontrol.media_server()`
  plans Millumin / Resolume / Notch / Disguise / QLab / MadMapper connectors
  (transport + endpoint + target operator).
- **7 new offline MCP tools** (all READ_ONLY, risk-tiered): `td_glsl_pattern`,
  `td_network_template`, `td_expert_prompt`, `td_compat_check`, `td_score_build`,
  `td_mediaserver`, `td_analyze_performance`. The offline server now exposes 31
  tools.
- **Tests**: `tests/test_macro.py`, `tests/test_compat.py`, `tests/test_prompts.py`,
  `tests/test_perf.py`, `tests/test_offline_new_tools.py` (25 new cases, now 118
  total passing).

## [1.5.0] - 2026-07-10

Full inspiration sweep across the entire `github-mcp` ecosystem — implementing
the remaining high-value, implementable ideas (not the placeholder/mock stubs).

### Added
- **Vision / histogram caption (tdmcp `captionTop`)**: `td_mcp.vision` —
  `analyze_pixels()` computes deterministic pixel stats (`mean_luma`,
  `near_black_fraction`, `saturation_mean`, `classification`) and a viewport
  verdict (`is_black`/`is_flat`/`fully_transparent`/`pass`) with NO vision LLM
  required; `caption_from_stats()` emits a text caption + `viewport_verdict()`
  bridges to the agent loop. A blind agent can now "see" the render.
- **Build scoring + self-repair loop (tdmcp `scoreBuild`/`repairNetwork`)**:
  `td_mcp.scoring` — `score_build()` grades a network 0..100 (A–F) from
  validity, typed/wired completeness and corpus backing; `repair_network()`
  iteratively applies `auto_repair` until clean (the `autoRepairLoop`).
- **Token-efficient logs (Embody discipline)**: `td_mcp.tools.logs` — a bounded
  `LogRing` plus `attach_piggyback()` that only attaches WARNING/ERROR `_logs`
  to a result, keeping successful runs quiet within context budgets.
- **GLSL pattern library + network templates (bottobot `get_glsl_pattern` /
  `get_network_template`)**: `td_mcp.glsl_patterns` — 6 named, paste-ready
  fragment shaders and 4 ready-to-build network templates (audio-reactive,
  feedback, render-scene, LED wall) emitting TDN operator lists.
- **Per-client config + skill generation (Embody / twozero)**: `td_mcp.config_gen`
  — generates the exact `.mcp.json` / `claude_desktop_config.json` and a tailored
  `CLAUDE.md` skill doc for td-mcp's two servers, for a one-step client install.
- **TDN idle auto-checkpoint (Embody)**: `tdn.checkpoint()` / `restore_checkpoint()`
  persist a git-diffable `.tdn` snapshot to disk (volatile headers ignored by
  `diff_tdn`) for crash recovery / auto-restore on project open.
- **Security hardening — Origin pinning (Embody)**: `server_live` now enforces a
  configured `TD_MCP_ALLOWED_ORIGINS` allowlist (Host-pinning / CSRF defense) on
  top of the existing DNS-rebind Host check, in the Streamable-HTTP server.
- **Tests**: `tests/test_vision.py`, `tests/test_scoring.py`, `tests/test_logs.py`,
  `tests/test_glsl.py`, `tests/test_config_gen.py` (23 new cases, all passing).

## [1.4.0] - 2026-07-10

Agent self-healing & build-quality improvements, inspired by surveying the
full `github-mcp` ecosystem (Embody, tdmcp, TD_Builder_alpha, touch_mcp,
twozero_td_mcp, bottobot, …).

### Added
- **Recovery hints (Embody)**: `td_mcp.tools.recovery` — a pure error-signature
  catalog that returns `{cause, action, next_tools}` for every common TD/bridge
  failure (unreachable bridge, node-not-found, unknown param, family mismatch,
  cook error, read-only/auth blocks, …). Wired into `TDClient._call` so **every
  failed live tool response now carries a `recovery` block**, letting an agent
  self-correct instead of retrying blindly.
- **Staged build validator + auto-repair (TD_Builder 5-stage + tdmcp
  `autoRepairLoop`)**: `td_mcp.validation` — `validate_build()` runs five staged
  passes (schema → semantic → reference → logical → td_rules/family-compat),
  `suggest_repairs()` turns findings into actions, and `auto_repair()` returns a
  corrected description (drops dangling inputs/connections, auto-names unnamed
  nodes, removes typeless nodes). Corpus-aware: uses real operator families and
  parameter schemas when available.
- **Layout lint (Embody)**: `td_mcp.tools.layout` — `lint_layout()` flags nodes
  at (0,0), overlaps, zero-size, stray/orphan docks, and unnamed operators;
  `placement_hint()` gives a deterministic next-free position to stop the
  classic node pile-up.
- **Recipe vault upgrade (tdmcp)**: `recipe_vault` now stores tdmcp-style
  design-file metadata (`difficulty`, `td_version_min`, `technique`) and ships
  `draft_recipe_from_chain()` to auto-skeleton a reusable blueprint from an
  operator chain. Listings surface the new fields.
- **Tests**: `tests/test_recovery.py`, `tests/test_validation.py`,
  `tests/test_layout.py`, `tests/test_recipe.py` (23 new cases, all passing).

## [1.3.0] - 2026-07-10

Improvements informed by reviewing sibling TouchDesigner MCP projects
(`github-mcp/Embody` Envoy, `DOCUMENTATION/`) in the parent folder.

### Fixed
- **Bridge `do_GET`/`do_POST` were defined twice** (`td_mcp_bridge.py`). The
  second (stub) definitions shadowed the real ones, silently killing SSE
  streaming and root JSON-RPC — two headline features advertised by the
  Streamable-HTTP transport. Removed the dead stubs so the real handlers
  (WebSocket upgrade, SSE, `/` JSON-RPC, chat UI, status, resources) are active.
  Added `tests/test_scan_ws.py::test_single_do_get_post` to lock this in.
- **CORS `*` wildcard was still live despite the docstring claiming it was
  removed for CSRF** (`td_mcp_bridge.py` `_send` + `do_OPTIONS`). Replaced with
  `_cors_origin()`, which only echoes back a *loopback* Origin and downgrades
  everything else to `http://127.0.0.1`. Added
  `tests/test_scan_ws.py::test_cors_reflects_loopback_blocks_external`.
- **Undefined `debug` helper** (`td_mcp_bridge.py`): `start()`/`stop()`
  referenced `debug(...)` which was never defined, raising `NameError` on a
  second `start()` or on `stop()`. Added a `debug` log helper.
- **Redundant duplicate WebSocket-upgrade check** in the bridge `do_GET`.

### Changed
- **`skills/td-building/SKILL.md`** gained a *Connectivity (do this first)*
  section and a *Self-correction* section distilled from Embody's
  `td-connectivity` / `mcp-safety` rules: check reachability first, resolve
  `*here`/`*this`, treat `capture_viewport` quality verdicts as the source of
  truth for visual work, and follow `recovery_hints` instead of retrying.

---

## [1.2.0] - 2026-07-10

### Fixed
- **Rerank score misassignment**: `ParallelRetriever` now keeps each doc's own
  RRF score attached through the cross-encoder reordering (previously scores
  were reassigned by position, so the wrong score landed on the wrong doc after
  reranking). Added `tests/test_rag.py::test_rerank_keeps_scores`.
- **Streamable-HTTP `tools/list` exposed empty schemas**: the HTTP MCP server
  now emits the full input schema, description, and risk annotations for every
  tool (previously it sent `{"properties": {}}` with `fn.__doc__` which was
  `None` for the lambda-registered tools, making HTTP clients blind to tool
  parameters).
- **Legacy CLI was dead**: `td-mcp-live` subcommands (`status`, `create`,
  `set`, `exec`, `list`, `batch`, `read`, `scan`, `find`, ...) were
  commented out, so the README quick-start commands did nothing. Reimplemented
  a typed argparse CLI that dispatches to the bridge client.

### Changed
- **Unified tool metadata**: both the stdio and Streamable-HTTP servers now
  derive their tool descriptions, input schemas, and risk annotations from a
  single `_TOOL_META` source, eliminating duplicated schema definitions.
- **Risk classification** (`td_mcp/tools/risk.py`) now covers all 39 live
  bridge tools, so `READ_ONLY` / `WRITE_ADDITIVE` / `DESTRUCTIVE` hints are
  consistent across the live server, the offline server, and any bridge policy
  enforcement (`TD_MCP_MAX_RISK`, `TD_MCP_ALLOW_EXEC`, `TD_BUILDER_LIVE_READONLY`).

### Cleaned
- Removed a duplicated `_json_loads` helper in `server_offline.py`.

---

## [1.1.0] - 2026-07-09

### Added
- **Live Project RAG (Network Context Scanner)**: Implemented `_do_scan_network()` in `bridge/td_mcp_bridge.py`. Recursively walks the active TouchDesigner COMP graph up to configurable `depth`, collecting node paths, types, wiring inputs, non-default parameters, and cook errors into a structured JSON snapshot.
- **Agent Context Injection**: Updated `bridge/td_mcp_agent.py` to automatically call `scan_network` at the start of every chat session and inject the live topology into the LLM system prompt so the model is always aware of what already exists in the project.
- **`scan_network` MCP Tool**: Registered the new tool in `td_mcp/server_live.py` (`list_tools` schema + `call_tool` handler + `TDClient.scan_network` method).
- **Natively Embedded Chat UI Panel** (`bridge/chat_ui.html`): A self-contained, zero-dependency HTML/CSS/JS chat interface with a premium glassmorphic dark-mode design. Features include: provider selector (Ollama / Gemini / OpenAI), persistent credential storage via `localStorage`, a live network node sidebar panel, health status indicator, and a full multi-step autonomous agent loop communicating directly with the bridge.
- **Chat UI served on `GET /`**: Dropped a Web Render TOP at `http://localhost:9980/` loads the chat panel directly inside TouchDesigner.
- **Pure-Python WebSocket Bi-directional Streaming**: Implemented RFC 6455 WebSocket support in `bridge/td_mcp_bridge.py` with no external dependencies — includes handshake key derivation (`_ws_handshake_key`), frame encoder (`_ws_make_frame`), frame decoder (`_ws_read_frame`), token-authenticated connection upgrade, and a tool-dispatch loop (`_handle_websocket`) that streams results back in real time.
- **New Test Module** (`tests/test_scan_ws.py`): 6 tests covering WebSocket RFC 6455 handshake key derivation, small/medium payload frame roundtrips, close frame encoding, offline `scan_network` graceful failure, and agent tool schema validation.

### Changed
- Bridge `do_OPTIONS` now returns proper CORS headers for cross-origin access from the Chat UI.
- `Access-Control-Allow-Origin` updated to `*` to allow the embedded HTML panel to communicate freely on localhost.

---

## [1.0.0] - 2026-07-09

This is the initial release of the TouchDesigner MCP (TD_MCP) "Ultimate" Super-Server, uniting the best features of the TouchDesigner MCP ecosystem (including parallel-RAG search, live network control, and autonomous in-app building) under a clean, unified structure.

### Added
- **Live stdio MCP Server**: Graduated `td_mcp.server_live` from a CLI client to a fully compliant standard stdio Model Context Protocol (MCP) server (via `--mcp` flag) exposing 16 live control tools (e.g. `create_node`, `set_parameters`, `get_errors`, `capture_viewport`).
- **Autonomous in-TouchDesigner Agent**: Created `bridge/td_mcp_agent.py`, a zero-dependency OpenAI-compatible agent script designed to run natively inside TouchDesigner Text DATs. It supports 13 function-calling tool schemas and interacts with local Ollama, Gemini, or OpenAI to edit networks autonomously.
- **Spatial Context Pointers**: Implemented `*here` and `*this` path resolution inside the TouchDesigner bridge `bridge/td_mcp_bridge.py` utilizing the TouchDesigner Python `ui` API at runtime.
- **New Unit Tests**:
  - `tests/test_live_server.py` to verify the live server's wiring and tool registration.
  - `tests/test_agent.py` to assert autonomous agent schemas compile and fail gracefully when offline.
- **Documentation**: Created `HOW_TO_USE.md` mapping out installation, starting the bridge, configuring Claude/Cursor clients, and using the autonomous agent loop.

### Fixed
- **Setuptools Packaging**: Fixed a build error by removing the non-existent `"td_mcp.bridge"` from `packages` in `pyproject.toml` (since `bridge` is a top-level workspace directory and not a python subpackage).

### Changed
- **Dependencies**: Upgraded all project dependencies in `uv.lock` to their latest compatible versions via `uv lock --upgrade`.
- **Test Suite**: Expanded test coverage to 30 tests (all passing).
- **README Updates**: Updated `README.md` to document the unified layout, live MCP server setups, new tools, and updated recall metrics (0.966).
