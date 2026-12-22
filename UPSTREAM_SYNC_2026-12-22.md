# Upstream Sync — 2026-12-22 (`TD_MCP` v1.21.0)

Pulled all 57 sibling reference repositories in `github-mcp/` (excluding `TD_MCP/`) and cloned 2 new public repositories. Every adopted idea is clean-room reimplemented in stdlib Python under MIT; TouchDesigner facts were re-probed live on **TouchDesigner 2025.33550**.

## Repository sync summary

- **Total sibling git repos pulled**: 57
  - **Updated (6)**:
    - `acro-td-mcp` (`2236ab2 -> 333f04f`, +5 commits, AcroMCP 2.0.1)
    - `dcc-mcp-touchdesigner` (`55e41b4 -> f3ffe56`, +16 commits, v0.1.8)
    - `Embody` (`66735ef0 -> 1f952400`, +23 commits, v6.3.23 / TD 2025.33550)
    - `TD_Builder_alpha` (`156376c -> 0ee8f49`, +301 commits)
    - `tdmcp` (`b2a31e7 -> 160f06b`, +13 commits, v0.15.0 + audit #176/#177)
    - `TDMCP_official` (`d92a6fd -> 90025f0`, +1 commit, v1.1.64 on `2025.30000`)
  - **Unchanged (48)**: includes `TDMCPSkills_official` (`a74e1c7`, v1.4.5).
  - **Skipped / diverged / unavailable (3)**:
    - `touchDesigner-MCP-vedant1317` — force-pushed diverged history (`ec8ec40` vs `f4dbe78`); left untouched.
    - `touchdesigner_mcp_server` — ahead 2 / behind 38 with local commits (`d20a25a`, `c4d89e6`); left untouched.
    - `touchdesigner_agent_mcp` — upstream remote (`axysar/touchdesigner-agent-mcp`) returned HTTP 404.
- **Newly cloned (2)**:
  - `touchdesigner-mcp-tests` (`TrueFiasco/touchdesigner-mcp-tests`)
  - `tdmcp-gri-i` (`gri-i/tdmcp`)

## Clean-room ideas adopted into `TD_MCP` v1.21.0

| Source repo | License wall | Idea adopted (clean-room) | Target in `TD_MCP` |
|---|---|---|---|
| `gri-i/tdmcp` | Studied (MIT-safe concepts) | Live `search_network`, `reinit_extensions`, `set_dat_text` patch mode + instant GLSL compile errors, `Momentary` `pulse(frames=1)` probe | `bridge/td_mcp_bridge.py`, `td_mcp/server_live.py` |
| `TDMCP_official` (1.1.64) | Shared Use (ideas only) | Human-readable tool `title`, `edit_custom_parameters` rejecting non-primitive defaults, synced-DAT write/re-run warning | `td_mcp/server_live.py`, `td_mcp/server_offline.py`, `bridge/td_mcp_bridge.py` |
| `Embody` (v6.3.23) | Studied (MIT-safe concepts) | Paused-timeline probe (confirmed `run(..., delayMilliSeconds=...)` does NOT fire while paused on 2025.33550 — not shipped), HTTP-thread Win32 dialog tools (`list_dialogs`/`dismiss_dialog`) | `bridge/td_mcp_bridge.py`, `td_mcp/tools/recovery.py` |
| `dcc-mcp-touchdesigner` (0.1.8) | MIT | Preserving diagnostics warning capability, capture/storage bounding (`td_mcp_captures/` + `TD_MCP_CAPTURE_KEEP`) | `bridge/td_mcp_bridge.py` |
| `TDMCPSkills_official` (1.4.5) | Shared Use (ideas only) | Guidance on TD 2025.33550 operator traps & companion DATs in own words | `skills/td-*` |
| `Pantani/tdmcp` (v0.15.0) | MIT | Verified loopback-only binding + bearer auth; noted wildcard HTTP warning | `docs/SECURITY.md` |

## Live-verified on TouchDesigner 2025.33550

- `param_catalog` re-probed and sanitized: **661 ops (+2), 21,887 pars (+67), 0 failures** (`colormixPOP` and `delaunayPOP` added; `quadreprojsop` -> `quadreprojop` across 5 COMPs).
- `executeDAT` `.text` overwrite keeps `onFrameStart` firing continuously (`1066 -> 1956`).
- `run(..., delayMilliSeconds=...)` does **not** fire while `root.time.play = False` (so no fake backup ticker was added).
- `findChildren(type=geometryCOMP)` includes `nullCOMP` (`["g1", "n1"]`); `findChildren(depth=N)` matches exact depth `N`, not `1..N`.
- `initializeExtensions()` uses `ext0object`/`ext0promote` and does **not** raise on broken `__init__` — tracebacks appear in `scriptErrors()`.
- Custom parameter names enforce `^[A-Z][a-z0-9]*$`; sequences cannot end with digits.
- Defaults verified: `toptoCHOP.crop='row'`, `dattoCHOP.firstcolumn='names'`, `tableDAT=[1,1]`, `compositeTOP.operand='multiply'`, `ndioutTOP` creates `active=True` in `/sys/quiet`.
