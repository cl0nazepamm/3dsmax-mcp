---
name: 3dsmax-mcp
description: Tool choices, workflows, and MAXScript pitfalls for controlling 3ds Max via MCP.
---

# 3ds Max MCP

The `run_python` description lists the everyday helpers, `mx.help(name)` prints a tool's manual, and errors say
what to do next. This guide holds only what they do not. A tool named here is `mx.<name>(...)` in a script.

## Conduct

- Do what was asked: no setup, discovery or scene analysis by habit, and a follow-up changes only what it names.
- Render or start a live preview only when the user asks. Captures are always fine.
- Ask the user before a script resets, loads, fetches or quits.
- Send your own mutating calls one at a time. Several agents can build one scene side by side: give each a part of it and a name to pass as `run_python(agent=...)`.
- Handles and guard tokens (`expected_mesh`, `expected_view`, ...) hold for the scene state they came from. When one is refused, inspect again.
- Working from pictures, drawings or files, say what in them does not match or could not be read.

## Choices

- Curved, profiled, recessed or hero forms: `curve_model`, `loft_mesh`, `mesh_edit` and `boolean_operation`, not stacked primitives.
- Rigs, vehicles, cameras: check their axes with `analyze_node_orientation` before turning them.
- Lights in real units, exposure on the camera (`ev`). Never fix a dark or bright picture with light intensities or a material's power.
- Old-style and scripted plugins (Lathe, Twist) publish no names for their integer choices: never guess what an integer means.
- Octane Standalone: `mx.octane`. Replace an open Studio project (`discard=True`) only when the user agrees.

## Read first

| Before | Read |
| --- | --- |
| curves and surfaces from curves | [curve-construction.md](curve-construction.md) |
| PBR materials (OpenPBR, glTF, USD) and their textures | [maxscript-materials-textures.md](maxscript-materials-textures.md) |
| tyFlow graphs | [tyflow-graphs.md](tyflow-graphs.md) |
| Data Channel, Max Creation Graph | [procedural-graphs.md](procedural-graphs.md) |
| RailClone | [railclone.md](railclone.md) |
| other plugins | `resource://3dsmax-mcp/plugins/{name}/guide`, also `manifest`, `recipes`, `gotchas` |
| unfamiliar MAXScript | [maxscript-common-patterns.md](maxscript-common-patterns.md), and `maxscript-<topic>.md`: `core-syntax`, `3dsmax-objects`, `mesh-poly-ops`, `animation-controllers`, `rendering-cameras`, `splines-shapes`, `scripted-plugins`, `ui-rollouts` |
