---
name: td-review-network
description: Auditing and reviewing an existing TouchDesigner network via TD_MCP - non-destructive scouting, dependency tracing, Textport inspection, multi-view visual verification, and cleanup recommendations.
---

# Reviewing an existing network

## Non-destructive audit pass
1. Start with `project_info` and `read_textport` to see the active build, FPS, bridge
   version, and any runtime console tracebacks.
2. Scout structure with `scan_network`, `map_network`, and `annotate(action='list')`.
   Use `search_network` for zero-cook regex hits across names, comments, parameters,
   DAT text, and tags (avoiding TD's exact-depth `findChildren(depth=N)` behavior).
3. Run `get_errors(recurse=true)` for all four error surfaces, then `health` to catch
   silent failures (expressions that raise, dead binds, failed extensions, cooking off,
   unpulled chains).
4. Run `validate_network` for overlaps, origin nodes, and layout hygiene.

## Impact & visual verification
- Before proposing renames, refactors, or deletions, call `get_dependencies` to inspect
  upstream/downstream wires, docking, and parameter/expression/bind references.
- Capture key outputs side by side with `capture_grid` (1..9 operators in one image)
  and verify live motion with `observe(strip=true)`.
- Profile suspected bottlenecks with `get_performance(samples=10)` so one-off first-cook
  spikes are separated from steady-state frame budgets.

## Reporting
- Separate proven defects (cook/script/shader errors, black/static outputs, broken binds)
  from structural suggestions (naming, annotations, idle nodes).
- Save a safe recovery point with `save_project(incremental=true)` or
  `snapshot_network` before executing risky cleanups; keep `undo` ready if rolling back.
