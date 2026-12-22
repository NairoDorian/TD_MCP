---
name: td-geometry-instancing
description: Building GPU-instanced 3D scenes in TouchDesigner via TD_MCP - Geometry COMP instancing parameters, TOP/CHOP/SOP/POP instance sources, render wiring, and performance checks.
---

# Geometry instancing

## Core setup
- Create a `geometryCOMP` holding the prototype mesh inside it (remember a fresh
  `geometryCOMP` already contains a default torus POP — delete or disable its render
  flag before placing custom geometry).
- Do NOT wire a SOP or POP into a `geometryCOMP` input connector from outside — its
  geometry lives inside the COMP, and `renderTOP` reads `geometry`, `camera`, and
  `lights` via path parameters.
- Turn on `instancing` on the `geometryCOMP`, then pick an instance source:
  - `instancetop`: fast GPU texture source (`choptoTOP` or `noiseTOP` in float format)
  - `instanceop`: CHOP / DAT / SOP / POP table or channel source (`instancefirstrow`)
  - Map channels onto `instancetx`, `instancety`, `instancetz`, `instancerx`,
    `instancery`, `instancerz`, `instancesx`, `instancesy`, `instancesz`, and
    `instanceactive`.

## Choosing count and format
- Keep `instancecountmode` and `numinstances` aligned with your source when overriding
  automatic counts.
- Use 16-bit or 32-bit float TOPs for position textures so coordinates are not clamped
  to `0..1`.

## Verify
- Check `get_errors` with `recurse=true` and `health` (confirms no broken instance
  references or idle source chains).
- Compare source data and render together with `capture_grid`, and confirm steady-state
  cost using `get_performance` with `samples=10`.
