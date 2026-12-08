---
name: 3dsmax-mcp
description: Tool choices, workflows, and MAXScript pitfalls for controlling 3ds Max via MCP.
---

# 3ds Max MCP — Agent Guide

Each tool's manual (`mx.help`) documents its parameters, modes and limits, and its errors say what to
do next. This guide holds only what no single tool says: rules of conduct, cross-tool workflows and
MAXScript pitfalls.

## Calling Tools

- A tool this guide names is a Python function: call it inside a `run_python` script as `mx.tools.<name>(**arguments)`, unless your tool list shows it as a tool of its own.

## Principles

- Match the user's request. Do not run setup, discovery or scene analysis by habit, and do not call `get_bridge_status` or `get_session_context` as a preamble.
- Prefer a dedicated tool over raw MAXScript whenever one clearly matches.
- Do not render or start an interactive preview (`render_setup(render=...)`, `agent_viewport(action="render")`) unless the user asks. Viewport capture is fine when visual proof helps.
- Verify meaningful edits with `query_scene(action="delta")`, re-inspection or a capture.
- Keep mutating calls sequential. Concurrent writes interleave undo transactions: a crash, then persistent corruption such as phantom successes and wrong handles.
- Reset the scene with `manage_scene`, which keeps the save prompt. Before a script that loads, fetches or quits, ask the user.
- Node handles are stable only within the loaded scene. Cross-check cached handles with `name` or `path`, and refresh after a reset or load.
- A guarded edit takes its token (`expected_mesh`, `expected_view`, `expected_controller`, ...) from a fresh inspection. A refused token means inspect again, never bypass the guard.

## Workflows

### Inspection and parameters
- Run `analyze_node_orientation` before rig, vehicle or camera transforms.
- Arnold materials such as `ai_standard_surface` may be missing from class discovery; use `inspect_plugin_class` or `introspect_osl`.
- Old-style and scripted plugins (Lathe, Twist; source `maxscript`) publish no choice names or ranges: pass their integers only when the plugin's documentation pins the meaning. Never infer what an integer means.
- Token-guarded plugin edits (shared or animated resources, concurrent sessions): `inspect_plugin_class` or `inspect_plugin_instance` with `schema_version=2`, then `plugin_patch` with the returned schema and state tokens.

### Modeling
- Reach for the dedicated modeling tools (`curve_model`, `loft_mesh`, `mesh_edit`, `boolean_operation`) for curved, profiled, recessed or hero forms instead of approximating them with stacked primitives.
- Polygon edits: `inspect_mesh` or an AGENT VIEWPORT capture → `pick_component` with the capture's `view_token` as `expected_view` → `mesh_edit(expected_mesh=...)` → verify with `inspect_mesh`, `geometry_qa` or a capture.
- Construction: `create_mesh` for computed vertex/face arrays; `loft_mesh` for parameterized section lofts; `curve_model`, `inspect_curve` and `edit_curve` for curve-driven forms (read [curve-construction.md](curve-construction.md) first); `draw_spline` plus Lathe/Extrude/Bevel_Profile/Sweep through `add_modifier`, refined with spline knot edits or `edit_vertices` conform.
- `boolean_operation`: prefer inline `cutters`, and never consume a node other tools still reference by name.
- After placing parts that should sit on or join each other, run `contact_check` and judge reported depth against the design intent.

### Materials
- OSL: `write_osl_shader`, then `introspect_osl` before wiring. The shader name must match `shader_name`; OSLMap lowercases parameter names.
- `material_class` is the material's own class name: `PhysicalMaterial`, not `Physical` (the camera).
- Before wiring or translating PBR materials (OpenPBR, glTF, USD), read `maxscript-materials-textures.md`: the verified OpenPBR_Material names and the weights that gate its maps, which textures must load raw, and the channel-split form exporters understand.

### Lighting and rendering
- Read the `notes` in `mx.render_setup()` once per renderer before lighting: they hold what differs (which units exist, how the sun is placed, what a kind cannot do).
- Use real photometric units (`lm`, `cd`, `nits` or `preset="led_bulb"|"studio_key"|...`) on lights and `ev` (EV100, `"auto"`, or `"sunny"|"overcast"|"studio"|"interior"|...`) + `white_balance` (K) on the camera so exposure matches across V-Ray, Arnold, Octane, FStorm, Corona and ART.
- Glowing geometry (bulbs, strips, screens) is a `render_setup` light of kind `emitter` on the objects' names, in `lm` or `nits`; an interior or a studio with no sky takes `environment={"kind": "none"}`. Never hand-tune an emissive material's power.
- When the user asks for look-dev or preview renders, use `agent_viewport` (`action="open"`, then `action="render"` with `mode="octane_vfb"|"arnold"|"vray_vfb"|"corona_vfb"`, `action="capture"`, and `action="stop_capture"` when done; in `run_python`: `mx.open_viewport()`, `mx.viewport_render(mode)`, `mx.show(mx.viewport_capture())`, `mx.show(mx.viewport_stop_capture())`). The matching renderer must be active first, and Octane reports `converged=True` once done.
- `AGENT VIEWPORT` is always a free perspective view, not a scene camera: live previews do not reflect a scene camera's `ev`, `white_balance` or framing. Use `render_setup(render={"camera": "Cam", ...})` to verify camera exposure/framing, for final stills, or on renderers without a live preview mode (FStorm, ART).
- An over- or underexposed camera render is fixed on the camera (`ev` or `exposure_comp`) rather than distorting physical light intensities, then verified with `render_setup(render={"camera": ...})`.
- Octane Standalone bridge: use `mx.octane.send()` (`method="orbx"` default, `nodes`/`layers` for selective geo export, loads into a clean `.ocs` workspace as a `GT_REFERENCE` node by default; `"ocs"` opt-in for iterative 3-way `mx.octane.sync()`), `mx.octane.compare()`, `mx.octane.status()`, and `mx.octane.render()` / `job()` / `cancel()`. Pass `into="append"` only when asked to keep the open Studio scene, and `discard=True` only after the user agrees to replace an open project.

### Viewport
- Open `agent_viewport(action="open")` before inspection captures, so they never move the user's view. Release and reopen it after a scene load.

### Animation
- Pass `list_wireable_params` paths, including their `[#Parameters]` levels, to `wire_params` unchanged.
- `keyframe_tracks`: parent `numKeys` is often 0 because keys live on Bezier Float sub-controllers. `bake` and `resample` skip list, constraint, expression, script and motion-capture controllers. Use `loop`, or `match` with `order=hierarchy`, for parented rigs. `tracks` takes exact tokens only: `all`, `position`/`pos`, `rotation`/`rot`, `scale`/`scl`, `transform`/`tm`.

### Plugins
- tyFlow graph work: read [tyflow-graphs.md](tyflow-graphs.md) completely before acting.
- RailClone: [railclone.md](railclone.md) is its MAXScript reference (properties, exported parameters, base and Segment arrays, methods).
- Data Channel and Max Creation Graph: read [procedural-graphs.md](procedural-graphs.md) completely before acting.
- Forest Pack: after `scatter_forest_pack`, hide the source meshes.
- Plugin surfaces: `discover_plugin_surface`, `get_plugin_manifest`, and `resource://3dsmax-mcp/plugins/{name}/manifest|guide|recipes|gotchas`.

## Results and Errors

- `AMBIGUOUS`: several objects share the name. Retry with a candidate's `handle`, or rename them first; never guess.
- `TRANSFORM_IGNORED`: a controller drives that part of the transform. Edit the controller, or ask before replacing it; repeating the move changes nothing.
- `USER_BUSY`: Max has an open undo operation and nothing changed. Retry after it finishes; never bypass it with MAXScript.
- `status: "partial"`: only part of the request applied. Read `warnings` and the skipped items (`notFound`, `ambiguous`, `ignored`) before continuing.

## MAXScript Pitfalls

- Before writing unfamiliar MAXScript, read the matching bundled reference: `maxscript-<topic>.md` for `core-syntax`, `common-patterns`, `3dsmax-objects`, `mesh-poly-ops`, `materials-textures`, `animation-controllers`, `rendering-cameras`, `splines-shapes`, `scripted-plugins` or `ui-rollouts`.
- Inside a `run_python` script use `gc light:true`, never a full `gc()`: a full collection discards the script's undo records.
- No parentheses with keyword arguments: `Box width:10`, not `Box() width:10`. Box `width` is X, `length` is Y, `height` is Z.
- Wrap risky code: `try (...) catch (ex) (ex)`.
- `Noise` is a texture map; `Noisemodifier` is the modifier.
- `getDir #temp` is Max's temp folder, not the OS temp folder.
- Convert .NET strings to MAXScript strings before using string methods.
- `snapshotAsMesh` returns a world-space TriMesh: read vertices in `coordsys world` without reapplying `node.objectTransform`, then delete it. Base-cage poly vertices still need the object transform.
- Normalize controller and wire display tokens: `[#Z Position]` becomes `[#z_position]`.
- `getClassInstances Material` is invalid because Material is not a MAXClass; use `sceneMaterials`.
- `getHandleByAnim` returns values like `12345P`; quote them when building JSON.
- Open Unwrap UVW with `$Box001.modifiers[#Unwrap_UVW].edit()`, not only the `OpenUnwrapUI` macro.
- TCP fallback is opt-in. If viewport interaction stutters while it runs, stop it and use the native bridge.
