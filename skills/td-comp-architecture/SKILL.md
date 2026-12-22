---
name: td-comp-architecture
description: Structuring reusable TouchDesigner components (COMPs) via TD_MCP - Base vs Container vs Widget vs Window vs Replicator vs Engine COMPs, extensions, external .tox workflows, and custom parameter interfaces.
---

# COMP architecture

## Picking the container
- `baseCOMP`: headless logic, reusable modules, and extension hosts (default choice for
  non-UI subsystems).
- `containerCOMP`: 2D panel UI layout container (`display`, `bgcolorr`, `bgcolorg`,
  `bgcolorb`, `bgalpha`, `fixedaspect`, `aspect`, `clickthrough`).
- `widgetCOMP`: parameter-driven modern UI controls.
- `replicatorCOMP`: creates sibling copies dynamically from a template Table DAT
  (`template`, `numreplicants`).
- `windowCOMP`: opens OS output windows or drives Perform Mode (`performance`,
  `setperform`, `drawwindow`, `windowpixelformat`).
- `engineCOMP`: runs an isolated external `.tox` in a separate TouchDesigner process.

## Clean public interface
- Expose knobs via `edit_custom_parameters` (names must match `^[A-Z][a-z0-9]*$`,
  primitive defaults only). Bind internal operators to parent custom parameters instead
  of scattering hardcoded literals.
- Keep extension objects on `ext0object` as constant-mode strings (e.g.
  `op('./myExt').module.MyExt(me)`), promote capitalized members with `ext0promote`,
  and call `reinit_extensions` after editing code (check `scriptErrors()` — broken
  `__init__` does not raise).
- For externalized `.tox` components, check `enableexternaltox` and `externaltox`.
  Save standalone components with `save_tox` (never overwrites without `overwrite=true`).

## Verify
- Run `get_dependencies` before renaming, moving, or deleting a COMP so external
  parameter, expression, bind, and docking references are accounted for.
- Run `health` to confirm cooking is enabled (`allowCooking`) and extensions initialized cleanly.
