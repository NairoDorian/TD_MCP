---
name: td-mat-family
description: Choosing, configuring, and verifying TouchDesigner materials (MATs) via TD_MCP - PBR vs Phong vs Constant vs Point Sprite vs Line vs GLSL MAT, color/map parameter names, and alpha pitfalls.
---

# MAT family (materials)

## Choosing the right material
- `pbrMAT`: lit physically-based shading (pair with `environmentlightCOMP` for reflections).
  Core parameters: `basecolorr`, `basecolorg`, `basecolorb`, `metallic`, `roughness`,
  `specularlevel`, `basecolormap`.
- `phongMAT`: fast classic diffuse + specular lighting. Core parameters: `diffr`, `diffg`,
  `diffb`, `specr`, `specg`, `specb`, `shininess`, `colormap`.
- `constantMAT`: flat unlit color or texture (overlays, mattes, crisp UI quads). Core
  parameters: `colorr`, `colorg`, `colorb`, `alpha`, `colormap`, `applypointcolor`.
- `pointspriteMAT`: GPU point clouds and particle systems (`pointsize`,
  `pointscaleattrib`, `colormap`, `colorr`, `alpha`).
- `lineMAT`: stylized vector/wireframe curves with distance-scaled widths
  (`widthnear`, `widthfar`, `distancenear`, `distancefar`, `linenearcolorr`).
- `glslMAT`: fully custom vertex/fragment shading with scene lighting and alpha blending.

## Rules and pitfalls
- Assign the material on the `geometryCOMP` via its `material` parameter (path to the MAT).
  Look up unfamiliar map slots with `describe_op_type` before setting them.
- In TD 2025.33550, `phongMAT` uses `diffr` (not `diffcolorr`), while `pbrMAT` uses
  `basecolorr` and `constantMAT` / `pointspriteMAT` use `colorr`.
- When transparency clips or disappears, check `alphatest`, `alphafunc`, `alphathreshold`,
  and `postmultalpha` before rewriting geometry or shaders.

## Verify
- Run `get_errors` with `recurse=true` (catches `glslMAT` compile errors).
- Inspect the `renderTOP` with `capture_viewport` (and `capture_grid` to compare the
  texture map beside the rendered result).
