# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Changed

- **What changed in the scene is told as the net result, and completely.** `query_scene(action="delta", unchanged_since=N)` groups the objects with the same changes: `what`, `count`, `names` up to `limit`. 5,000 hidden boxes are one group beside the one that was moved, and asking again gives the same answer. The journal kept its last 256 events and lost the rest. Without `unchanged_since` the reply is only `sceneSeq`, the number to ask with later; one kept from an earlier 3ds Max session is recognized as such. It needs the native bridge: the MAXScript snapshot that stood in for it, and also hid its errors, is gone.
- **`sdk.changes(mark)` gives one `Change` per object**, with `what` (`["transform", "material"]`, `["added"]`) in place of `type`, `seq` and `scene_seq`. A `Mark` has `scene_seq` only. After the scene was replaced it raises instead of returning part of the changes.
- **`scene_patch` and `resolve_node_refs` no longer return `activitySeq`, `journal` and `journalEventCount`.** `sceneSeq` stays, and a refused patch lists what changed in the same groups.

### Fixed

- **The bridge no longer slows down 3ds Max while you work** (#46). The scene journal evaluated the whole modifier stack of every object an edit touched, hidden ones included, also with no agent connected. The journal is gone: 3ds Max gathers the changes itself, the bridge asks for them only when an agent does, and nothing is evaluated.
- **The first `query_scene(action="delta")` no longer evaluates every object in the scene.**

## [2.2.0] — 2026-12-22

### Added

- **Several agents can build one scene.** Each passes its name, `run_python(code, agent="chairs")`, and has its own variables, undo steps and checks. A reply's `others` says what an agent did to another's objects, to both of them, and which names clash; `mx.agents()` gives the objects each one made. Scripts that ran side by side under one name are told to use two.
- **Esc in 3ds Max stops a long script.** After two seconds the title bar says who is working and for how long. The line that was running is undone, and the agent is told to ask before it goes on.
- **Helpers for what a script does most**: `mx.cone`, `torus`, `tube`, `text`, `dummy`, `group`, `extrude`, `lathe`, `sweep`, `array` (row, grid, ring), `mirror`, `scatter`, `drop`, `align`, `measure`, `bbox`, `raycast`, `uv_map`, `light`, `camera`, `sun`, `render`, `keyframes`, `import_file`, `export`, `undo` and `rollback`. `mx.<tool>()` runs any tool, and a name `mx` does not have names the nearest one.
- **`sdk.raycast(origin, direction, nodes)`** and **`node.drop(onto, gap)`**.
- **A script's reply checks what it built.** `check` lists meshes the script made or moved that touch nothing, go into each other, or share a face with another part so that the two flicker, or says there are none. Imported and opened files are left alone.
- **`mx.material(name="Steel", metalness=1)`** makes a material that is on no object yet, for `material=steel` or `material="Steel"` later.
- **`sdk.nodes.new(..., color="#8a5a33")`** and **`sdk.scene_color("#8a5a33")`**, the linear value a screen color has in a parameter. `sdk.contacts` pairs count `coplanar_faces`.
- **`mx.mesh("Panels", polygons)`** takes polygons as lists of points, no numbering, and joins the points that coincide. `uvs=100` maps at real size, `smooth=30` sets smoothing groups by angle; `weld`, `material_ids` and `pivot` as well. `create_mesh` and `sdk.create_mesh` take the same. The mesh is built natively from shared memory: 250,000 quads in about 0.3 s.
- **`render_setup` settings `device`, `denoise`, `background` and `background_color` on Arnold**, and **`tone_mapping`** (`"aces"`, `"none"` or a view's name) on every renderer whose pictures 3ds Max saves (3ds Max 2025 and later; 2024 reads textures wrongly with OCIO on). The denoiser goes behind the imagers there are.
- **An emitter shows a picture** (`path`): screens and signs that light the scene, on Arnold, ART and the photometric renderers.
- **A camera's `roll`** in degrees, positive clockwise. Aimed elsewhere, a camera keeps it.
- **Arnold's integer parameters have names**: `subsurface_type="randomwalk"`, `swrap="mirror"`, and `mx.params` lists them.
- **A map given for an Arnold color or number** (`base_color`, `specular`) goes into its map slot and switches it on.
- **`mx.show(shot, "photo.jpg")`** puts a render or capture beside its reference in one picture, and `crop=(left, top, right, bottom)` enlarges the same part of both, or one part of a drawing.
- **`mx.overlay("photo.jpg")`** draws the scene's visible edges over a reference photo, seen through the scene's camera, so an agent sees where the model is off without a render: a room of 18 million triangles in 0.7 s. `mx.overlay("photo.jpg", "Cam", ["Table", "Chair*"])` draws some objects only, and `crop` enlarges a part. Neither the scene nor the views change, and `left_out` says what has no line and why.
- **A render can be ended.** `mx.render(..., time_limit=60)` stops there, a render ends with its script's own `timeout_s`, and `render_automations(action="cancel")` stops one from another call. The reply says `stopped`, why, after how many `seconds`, and keeps the picture so far (`partial`).
- **`mx.capture(chair, "front", isolate=True)`** hides everything else while the picture is taken.
- **`image_max_edge`** in `mcp_config.ini`: the longest side of an image the model is shown (256 to 4096, default 1280).

### Changed

- **A running server follows an update.** When the installed source changes, the next request is answered by the new code and the client is told to list the tools again; the selected 3ds Max and running jobs stay, and scripts' variables begin anew. A server started before this version needs one last restart.
- **Manuals are read without 3ds Max.** A script that only calls `mx.help` or `mx.find_tools` is answered by the server in milliseconds, also while 3ds Max is busy, rendering or closed.
- **Calls wait for a render started by hand** in 3ds Max; they used to run inside it. Live previews, such as Arnold's viewport, hold nothing up. A call that got no turn says what 3ds Max was busy with and that nothing ran, and one that waited long says for how long (`waited`).
- **3ds Max stays usable while agents work.** Its window gets a turn between calls, however many are queued, and longer while the user is working in it; calls that followed each other closely left it none. During a long script Windows no longer calls it "Not Responding". A script that kept Max for more than 10 s is told to send its work in shorter ones.
- **A call waits its turn** for up to 50 s behind another one that 3ds Max is at work on, instead of failing with `MAX_BUSY` after 10.
- **The agent skill is a quarter of its former length.** What concerns one tool is in that tool's manual, and the MAXScript pitfalls are in the MAXScript reference.
- **`mx.params` lists an Arnold input once.** `base_color`, `base_color.connected` and `base_color.shader` are one entry with the map's name; a Standard Surface went from 275 entries to 67. Values read `0.8`, not `0.800000011920929`, and ranges without a real limit are left out.
- **`check` says each fault once**, until it is mended or the scene is begun anew, and counts what was told before.
- **`mx.tools.<name>` calls are about fifteen times faster** (1 ms for one parameter instead of 18 ms), and the viewports repaint once per script.
- **A failing line no longer undoes the whole script.** Only that line is undone. What ran before it stays in the scene as one undo step, and the reply says which line to go on from (`details.kept`, `details.state`). `mx.rollback()` undoes everything.
- **Variables, imports and functions stay for the next script**, whether the last one succeeded or failed. Each MCP client has its own.
- **`"#rrggbb"` is the color a screen shows.** In a material, map or light it is converted to the scene-linear value, through 3ds Max's color management; it was stored as it is and came out too pale. Three numbers are linear and used as given. Wire and layer colors are unchanged.
- **An import or a merge ends the script's undo step.** 3ds Max records neither for undo and drops its undo history on an import. A rollback now deletes what the file brought in and answers `rolled_back: "partly"` when something from before it stays.
- **FBX files imported through `mx` or `sdk` always add nodes.** The importer's remembered mode, by default "add and update", rewrote scene nodes of the same name. That setting is put back afterwards.
- **Makers take what a script would write.** `pos`, `rot`, `scale`, `parent`, `layer`, `material`, `color` and any parameter of the class work on each of them, `size=(x, y, z)` too. Everyday names (`position`, `location`, `rotation`, ...) map to the class's own. `mx.add_modifier(node, "Bend", angle=30)`, `mx.material(node, base_color="#cc2222")` (a PhysicalMaterial) and `mx.boolean(a, b)` do too, and a list goes wherever a node does.
- **`mx.mesh` counts face vertices from 0.** Faces that use the vertex count and no 0 are still read as counting from 1.
- **sdk nodes** take a color, a material and a parent by name or value, read and set their object's own parameters (`node.radius = 12`), have `size` settable, `move` and `rotate` by axis, and answer a wrong name with the right one.
- **Captures show themselves and leave the user's view alone.** `mx.capture()` opens the agent viewport when it is not open. `show=False` keeps the image out of the reply. It takes objects by themselves or by name, several at once, together with `views=`, and `shading="realistic"` and other everyday words.
- **`mx.light("Key", intensity=2500)`** and `render_setup(lights=[{"name": "Key", ...}])` change a light that exists without its `kind`.
- **`for node in mx.scene()`** goes over the scene's nodes; the overview's keys work as before.
- **`contact_check` calls flush faces touching.** Parts that share a face were reported as intersecting. A duplicate left in the same place counts as penetrating. Inside 3ds Max it measures with `sdk.contacts`, in the same report. `names` and `against` may share nodes.
- **`mx.tools.smart_import` is `sdk.smart_import`**, with its arguments and report; the older importer behind it is gone.
- **`mx.find` and `mx.selection` return the nodes themselves**, also where several share a name, and `mx.find` returns every match (it stopped at 100).
- A script's reply lists its calls in one line of text (`calls`). An error's `code` is at the top level, beside `error`.
- **`sdk.smart_import` imports an asset with its materials.** It takes a file or a folder (`path`, was `folder`), and gives every material slot the importer made a `material_class` material (OpenPBR by default; Physical, Arnold, Redshift, V-Ray, Corona, FStorm and Octane too, or `"keep"`). Each slot is built from its own texture set: the maps it references, plus the maps of that set the format dropped (metalness, roughness or a packed ORM, normal, bump, opacity); else a set its name matches; else the file's own match. A camera's body, lens and strap each get their own maps, and Multi/Sub-Object slots stay in place.
  - `grid_spacing` is optional and off by default (`None` keeps the files' positions).
  - `bindings={"*_lens": "glass", "Body*": "<set>"}` routes slots by name. `dry_run=True` lists each file's importer and texture sets. The report gives every slot's decision, reason and the live `Material` now in it.
  - `.gltf`/`.glb` import with Khronos' `KHRglTFImporter` and keep the materials it builds.
  - USD files with MaterialX surfaces authored in them (`standard_surface`, `open_pbr_surface`: KitBash3D kits, Houdini exports) get `OpenPBR_Material`s; 3ds Max's USD importer left those meshes without a material. Standard Surface follows MaterialX's own translation to OpenPBR. Colour images load as sRGB and data images raw, normal maps go through a Normal_Bump, and lengths convert to scene units. What has no translation (an untranslated node, a constant opacity, emission strength) is listed in `warnings`. UsdPreviewSurface and a referenced `.mtlx` still come in as the importer makes them, and `material_class="keep"` runs the plain importer.
  - A USD or glTF mesh that arrives without a material is named in `warnings` instead of passing silently.
  - `material_class="MaterialX"` is back, as `palette_laydown` had it: an `OpenPBR_Material` whose textures are the MaterialX OSL nodes USD for 3ds Max ships (`tiledimage`, `extract` for packed ORM maps, `invert` for glossiness). A USD file's MaterialX images come in the same way. Normal maps go through MaterialX's `normalmap_float` node into `geometry_normal_map`, which renderers ignore while `bump_map` is set, so a bump map beside a normal map is left out. Colour images read as `sRGB` and data/linear `.exr`/`.hdr` images as `Raw` (fixed in the Python MaterialX builder too, where `srgb_texture` read raw and `normalmap.osl` did not exist in 3ds Max 2027).
  - A file is skipped when nodes imported from it (user property `mx_import_source`) are in the scene, not when an object shares its name.
  - Data maps load raw; colour maps follow 3ds Max's input colour rules. AO is not multiplied into the base colour, and a Megascans Specular (F0) map beside roughness or metalness is left out. Glass slots are transmissive. Height maps are wired only with `displacement=True`.
- **Variant meshes share their maps.** `Grass_VarA_LOD0`, `Grass_VarB_LOD0` and `Grass_VarC_LOD0` all take the `Grass` set; before, only the first did and the rest came out untextured.

### Removed

- **The `full` tool profile, and `tool_docs` with it.** Code Mode is now the only mode: a client lists `run_python` and the four tools that choose a 3ds Max, and scripts reach every tool as `mx.tools.<name>`. The installers no longer ask, and `--tool-profile` and `/TOOLPROFILE` are gone. A `tool_profile` or `tool_docs` left in `mcp_config.ini`, or `MCP_TOOL_PROFILE` in a client's settings, does nothing.

### Fixed

- **A script never runs in the server because 3ds Max is busy.** It answers `MAX_BUSY`, to be sent again.
- **Materials made for later stay.** One made by `mx.material(name=...)` or `sdk.materials.new` is found by name until another scene is loaded, on an object or not; 3ds Max dropped it once nothing wore it.
- Renders without a file name of their own no longer overwrite each other's picture.
- `mx.qa` checks meshes of any size inside 3ds Max; it stopped at 500,000 faces.
- Parameters shown as percentages (a camera's `vertical_shift`) say that 1 is 100%, and a wrong `sdk` name gets the nearest right one.
- `scripts/dev/mcpcall.py` runs `run_python`, from an argument, a file or stdin.
- **A picture rewritten on disk renders as it is now.** Arnold keeps textures by file name for the whole session, on CPU and GPU, and showed the old one; the render's `note` names the pictures it read again.
- **pymxs values** (nodes, materials, maps, colors, points, angles and arrays) work wherever `mx` and `sdk` take their own, and `mx.material` and `mx.params` take a map itself for a map slot. A pymxs object given where numbers belong is refused; it froze 3ds Max.
- **A call waiting behind another one is no longer reported as blocked by a window that holds nothing**, such as the Security Messages 3ds Max opens at startup.
- **A render or an OBJ import is no longer reported as blocked by a dialog.** The rendered frame window, Arnold's RenderView, a renderer's messages and the OBJ importer's progress window were taken for dialogs waiting for an answer (`BLOCKED_BY_DIALOG`) while the work went on.
- **`render_setup` says when every pixel of a render is black**, as when Arnold's GPU mode fails on an unsupported driver; it reported the render as done and nothing more.
- A light's `rgb` and `settings.background_color` take `"#rrggbb"`.
- An emitter warmer than its material reaches (2700 K on a PhysicalMaterial, which starts at 3000 K) takes the blackbody color instead of being refused.
- The note about open dialogs comes once per script, not once per call.
- Classes are found by their MAXScript names (`Bitmaptexture`, `Physical_Camera`) wherever a class is asked for, and by everyday kinds (`texture`, `maps`, `materials`).
- Materials made by a line that was undone no longer stay in the scene's material list.
- `mx.help("render_setup")` prints the tool's manual too; an error of the script itself no longer comes with a hint about tools.
- Light kinds `rect`, `area`, `quad`, `plane` and `disc` are understood.
- Hiding a node and renaming a material or map through `sdk` can be undone, by 3ds Max and by a rollback.
- The agent viewport opens again by itself after a reset or a file open; the first capture failed until it was released.
- A rollback after an FBX import that updated existing nodes could crash 3ds Max.
- A mesh named after its folder (`cassette_player/cassette_player_2k.fbx`) is no longer read as a Megascans bundle whose id is the folder's last word.
- Arnold's auto-generated `.tx` caches next to the images are no longer scanned as textures.

## [2.1.0] — 2026-12-11

### Added

- **`mx.octane` bridge for Octane Standalone** (`maxmcp/tools/octane/`): send the 3ds Max scene (or selective `nodes`/`layers` subsets) to Octane Studio (via Otoy's MCP) or a managed headless `octane-cli` job server (`orbx` default, `ocs` PowerOCS option). ORBX to Studio defaults to a clean `.ocs` workspace with `GT_REFERENCE` nodes wired into a `Max Sources` geometry group so multiple ORBX exports combine cleanly and re-sends swap in place without losing Studio lookdev. Also includes `into="new"` / `into="append"`, `discard` / missing-file / file-lock safety guards, `compare`, 3-way OCS `sync`, and `render` / `job` / `cancel` with GPU and Max Octane viewport checks.
  - A workspace Octane saved is never started over unasked: a re-send with `link=` opens it when it is not the open project and puts the reference back (a node renamed or deleted in Octane returns as a new one beside the lookdev), and a new send over it is refused until `discard=True`.
  - An export lands beside the scene file, also under a `name=`; an unsaved scene exports to the temp folder.
  - `frames` is one frame, a range, `{"start": 0, "end": 100, "step": 5}` or a list of exact frames, and both targets render exactly those. `mx.octane.render(link, frames=(0, 100, 5))` is that stepped range.
  - `sync` moves its base on only for what reached Octane: a conflict, a skipped change and a removal without `remove=True` are offered again by the next sync. A preview keeps no export and leaves Max's Octane IPR open.
  - `octane_status(target="headless", stop=True)` ends the headless server, which otherwise holds its GPU memory and licence until it idles out.
- **Real light units and camera exposure in `render_setup`, the same on every renderer.** Lights take `lm`, `cd` and `nits`, converted through the emitter's shape and, where a renderer has only its own number (Arnold, FStorm, Octane), through a measured calibration; `preset="led_bulb"|"studio_key"|"candle"|...` gives a real source's lumens and Kelvin. A camera takes `ev` (EV100, `"auto"`, or `"sunny"|"overcast"|"studio"|"interior"|...`), or `iso`, `f_number` and `shutter`, plus `exposure_comp` and `white_balance`, with one sensor calibration across renderers. A camera made without `ev` is exposed for the sun and lights of the call and of the scene.
  - Where the EV100 needs the scene's exposure control (Physical camera) or the renderer's tone mapping (Corona) to follow, `render_setup` sets them undoably and the camera's notes name what was replaced; the reply's `undo` says when that took a second step.
  - A kind with a colour and no Kelvin (V-Ray and Corona emitters, Corona's moon, FStorm's suns) takes `kelvin`, or a light preset's, as its blackbody colour.
- **`render_setup` kind `emitter`** makes existing geometry glow, in `lm` (per object) or `nits`: `{"kind": "emitter", "objects": ["Globe_*"], "intensity": 800, "unit": "lm"}` gives the objects the renderer's emissive material.
- **`render_setup(environment={"kind": "none"})`** binds a black environment, for an interior or a studio lit by its lights alone.
- **`render_setup` builds more of V-Ray, Corona and FStorm**: each renderer's own camera with exposure and white balance, a V-Ray sun, and `samples`, `noise` (and Corona's `time_limit_s`) with draft, preview and final levels on V-Ray and Corona.
- **`render_setup` builds for Arnold**: rectangle, disk, sphere and cylinder Arnold Lights, a skydome HDRI with an Arnold image map, a sun (Sun Positioner with Physical Sun & Sky), the Physical camera and Camera (AA) samples with draft, preview and final levels.
- **`agent_viewport(action="render", mode="arnold")`** switches on Arnold's GPU viewport renderer in the agent view only; captures read its image. `shaded` switches it off.
- **`agent_viewport(action="render", mode="octane_vfb")`** opens Octane's viewer locked to the agent view as a quick preview (256 samples, denoised; both restored on stop). A capture after the agent view moved locks the viewer to the new view first, and `converged` turns true when the viewer reports done. `capture_screen` takes `target="octane_vfb"`.
- **Check for updates in About 3dsmax-mcp.** **CHECK UPDATES** compares the installed version with the latest GitHub release. When a newer one is out it says so, and the button opens that release's download page.
- **`pbr_palette_maxscript_for_folder`** (`maxmcp/tools/materials/_pbr_material_builder.py`) returns the script `palette_laydown(slot_content="pbr_material")` sends for a folder, built without an MCP session. CloneTools' Texture Folder Palette builds its grouped PBR materials with it, so both tools make the same material from the same folder.

### Changed

- **A light made without an intensity is 1500 lm on every renderer.** It was 1 of FStorm's own units, 100 W on Octane and 1500 cd on the photometric lights. `unit="renderer"`, or the renderer's id in `intensity={"fstorm": 30, "lm": 800}`, still gives a renderer its own number.
- **The Octane sun's `intensity` is its whole daylight**, sun and sky, with 1 the physical sun (it scaled only the sun, against a sky set by `sky_intensity`). A `sky_intensity` other than 1 is refused on Octane, whose DayLight has no sky multiplier; `native={"SunIntensity": ...}` weakens the sun under the same sky.
- **The Scanline preset is the generic preset.** It serves Scanline and every renderer without a preset of its own with 3ds Max photometric lights and the Physical camera, so `render_setup` builds lights and cameras on any renderer. Such a renderer used to be refused.
- **ActiveShade is gone from the agent viewport**: `mode="activeshade"` and `renderer_source` are refused, and `sdk`'s `agent_viewport().render()` takes the mode only. Previews are the renderers' own: Arnold's viewport renderer and the V-Ray and Corona frame buffers.
- **The server runs on the mcp 2.x Python SDK** (`mcp[cli]>=2.3.0,<3.0.0`, `MCPServer` in place of FastMCP), whose 1.x line gets only critical fixes. Tools, profiles and replies are unchanged. A call the client cancels now gets no reply at all, as the MCP spec asks; it used to be answered with an error.
- **A translucency map is reported as skipped on OpenPBR, MaterialX and Physical.** It was wired to the transmission or transparency color, whose weight is 0, so it did nothing while the reply listed it as wired.
- **Material hints name `OpenPBR_Material`**, the class 3ds Max 2027 has. `OpenPBRMaterial` is still accepted.

### Fixed

- `render_setup` and `plugin_patch` edit an existing Arnold Light, and a sun's sky while Arnold's viewport renderer runs. MAXtoA's renderer keeps a reference to every Arnold Light and the viewport renderer one to the environment map, and both counted as a second use, so every such edit failed with `SHARED_RESOURCE`. References a renderer holds, and ones nothing in the scene reaches, no longer count.
- `mx.show` returns `agent_viewport` captures and `render_setup` renders with the reply. Both keep their image one level down (`capture`, `render`), so it returned `False` and attached nothing.
- Data textures load raw on V-Ray, Physical, Redshift and OpenPBR materials, as they already did on Corona: roughness, metalness, normal, AO, opacity, height and packed channel maps. A plain Bitmaptexture reads an 8-bit file as sRGB with gamma 2.2, which bent normals and shifted roughness and metalness. A packed ORM split through UberBitmap2 reads its file as Raw; its "auto" color space read it as sRGB.
- OpenPBR materials wire an opacity map to `geometry_opacity_map`; none of the slots tried before exists on `OpenPBR_Material`, so opacity was always skipped. An emission map sets `emission_weight` to 1, whose default of 0 hid it. Each channel tries the exact OpenPBR slot first.
- Physical materials take a normal map at full strength: `bump_map_amt` is set to 1.0, from the material's default of 0.3.

## [2.0.1] — 2026-11-20

### Changed

- **`core` and `progressive` are gone**, with progressive's `find_tools`, `list_toolsets`, `describe_toolset` and `call_tool`. A config or `MCP_TOOL_PROFILE` that names one gets `code`. `install.py` and the Windows setup offer `code` and `full`.
- **Safe mode is gone.** It refused MAXScript that named one of six functions (`DOSCommand`, `ShellLaunch`, `deleteFile`, ...), which a script got around by building the name as a string, through .NET or through `python.import`, and it kept `run_python` scripts out of 3ds Max. A `safe_mode` line left in `mcp_config.ini` is ignored, and the `SAFE_MODE` error code and the `safeMode` field of bridge replies are gone. tyFlow, Data Channel and MCG script operators still need `allow_executable=true`.
- `sdk.classes` takes the pattern first, like every other collection: `sdk.classes("OpenPBR*", kind="material")` failed. An old `sdk.classes("modifier", "*Bend*")` is refused as an unknown kind instead of listing nothing.
- `run_python`'s manual says when a script should reach for `mx.tools.<name>`, `sdk` or `rt`, and that `rt`'s `.rotation` turns a node about the scene origin.
- The Windows setup and `install.py` connect Antigravity, editor and CLI (`~/.gemini/config/mcp_config.json`), in place of Gemini CLI. Uninstalling still removes an entry an earlier install left in Gemini CLI's `settings.json`.

### Fixed

- **The server keeps answering while a call waits on 3ds Max.** A call that arrives while Max is busy gets `MAX_BUSY` within about 10 seconds, with what Max is doing. The server read nothing else until the waiting call returned, so the client's cancel went unanswered and every later call timed out, which looked like a dropped connection.
- A script that calls `sys.exit()`, `exit()` or `quitMax` gets `SystemExit` back as an error; it ended 3ds Max on the spot, without a shutdown. After `quitMax`, 3ds Max closes by itself once the script has returned.
- A 3ds Max that ends through `exit()`, from a script or another plug-in, no longer aborts in the bridge's dialog monitor.
- `boolean_operation` works while the Modify panel shows another object, as it does after `mesh_edit`; BooleanMod refused every operand there. The panel's sub-object level is kept.
- `cosmos_import` leaves the selection out of the import: an empty selection was not cleared, so the material landed on whatever was selected. A material whose name differs from the asset's is found and reported as `imported`, without the 30 second wait.
- Scene tools report an object's class as MAXScript does (`Forest_Pro`, `Editable_Poly`, `Plane`). Forest Pack and RailClone objects read `ReferenceTarget`, so `inspect_plugin_instance` did not recognize them and `mx.find(class_name="Forest_Pro")` found nothing. Class filters take that name or the UI label (`Editable Poly`).
- `render_setup` refuses a quality level, a kind or a renderer its preset does not have before it switches the renderer, and a call that fails after the switch gets the renderer it replaced back, with its settings. A refused call used to leave the scene on the new renderer.
- `create_material_from_textures`, `palette_laydown` and `smart_import` fail with `PLUGIN_MISSING` when the renderer's material class is not installed, and report a script that failed as an error. Both came back as a result. A folder without images or matching textures is an error too.
- `plugin_patch` names the field an edit lacks, a stale MCG graph hash is `STALE_GRAPH` (it was `AMBIGUOUS`), `write_osl_shader` names the file it wrote, and `modify_tyflow_operator` says why a property was not set.
- `query_scene(action="delta")` sees a change the call before it made. 3ds Max reports new, deleted and changed nodes only when it next idles, so a delta read right behind an edit said `unchanged`.
- A sample MCG tool forks and compiles: 37 of the 43 bundled tools do on 3ds Max 2027, and the other six use operators the safety policy blocks. Their compounds ship only in the sample pack, so 3ds Max did not know them and validation failed with "Only sub-graphs used as function can have unconnected inputs". The fork now takes them along (`pack_compounds` in the reply) and each compile loads them into the session.
- `render_setup` runs on one renderer after another without naming its sun or camera: where another renderer's object holds the default name, this renderer's own goes beside it as `Sun_<preset>` (`Sun_octane`) and the reply says so. It failed with `KIND_MISMATCH`, which a name the caller gives still does.
- `add_tyflow_event`, and `add_event` in `tyflow_apply_patch`, put a new event right of the rightmost one when no position is given, and `add_tyflow_event` reports where. Every new event landed on top of the first.
- `smart_import` and `palette_laydown` fail with `NOT_FOUND` when a folder is missing or holds nothing to import, and `palette_laydown` with `BAD_PARAM` for an unknown `slot_content`. They answered with a sentence that read as a result.
- A material made with `sdk.materials.new` draws in the viewport once it is assigned through `node.material`, `set_sub_material` or `replace_with`. It drew black until it was next edited: the viewport builds a material's shader on its first change report, and assigning one sent none.
- Every `handle` a tool reports is the one tools take. `pulze_inspect` gives each setup camera as `camera.node` {handle, name}; it showed Scene Manager's stored MAXScript node handle as `camera.handle`, a different number. `replace_material` without the native bridge reported skipped objects by that node handle too.
- `mx.Node` compares and hashes on its handle, as `sdk.Node` does, so a renamed node stays in the sets and dicts that hold it and still equals another reference to the same node.
- A renderer switch that 3ds Max refuses (`VERIFY_MISMATCH`) no longer keeps the replaced renderer and the new one alive.

## [2.0] — 2026-11-14

2.0 changes how an agent works with 3ds Max: it writes Python scripts against one API instead of picking from a list of 180 tools.

### Scripts

- **`run_python` and the `mx` API.** One script does a whole step. `mx.box`, `mx.boolean`, `mx.render_setup`, `mx.capture` and other helpers return nodes with live readback, and `mx.tools.<name>(**arguments)` reaches every tool through the same validation and guards. `mx.help()` lists the tools by group, `mx.find_tools("boolean subtract")` searches them and `mx.help("<name>")` prints one manual. A wrong argument name or type raises `mx.MaxToolError` before anything reaches 3ds Max. `print()` output, a `result` variable, images (`mx.show`) and the list of tool calls come back with the reply.
- **Scripts run inside 3ds Max**, 2023 to 2027, when `safe_mode` is off. There `rt`/`pymxs` and `sdk` are in scope, and everything a script changes (tool calls, `sdk` and `rt` edits) is one undo step, rolled back if the script raises; the reply says when a rollback was incomplete. With safe mode on, a script runs sandboxed in the server and each tool call is its own undo step.
- **`sdk`, the scene object model bound from the 3ds Max SDK**, with calls in microseconds. What the scene has many of is a collection that answers like `bpy.data`: `sdk.nodes["Ball"]`, `sdk.nodes("Wall*", cls="Box")`, `sdk.nodes.new("Sphere", "Ball", radius=10)`, and the same for `selection`, `materials`, `texmaps`, `layers`, `groups`, `selection_sets`, `classes`, `plugins` and more. Nodes have `pos`, `rot`, `scale`, `transform`, `params`, modifiers, tracks and keys; `with sdk.at(10):` and `with sdk.animate():` set the time and key. Every signature is typed. `mx.help("sdk")` is the index and `docs/mx-sdk-reference.md` the reference.
- **One node type.** The `mx` helpers return sdk nodes inside 3ds Max and `mx.Node` outside it, with the same core under the same names: `handle`, `name`, `exists`, `class_name`, `pos`, `bbox`, `hidden`, `delete()`.

### Tool profiles

- **`code` is the default profile** ([#38](https://github.com/cl0nazepamm/3dsmax-mcp/issues/38)): the server lists `run_python` and the four tools that choose which 3ds Max it talks to. Their definitions take about 2k Claude tokens of every request, where the tool list of 1.7.8 took about 103k.
- **`full`, `core` and `progressive` stay as a choice**, through `MCP_TOOL_PROFILE`, `[mcp] tool_profile` in `mcp_config.ini`, `install.py --tool-profile` or the Windows setup's profile page (`/TOOLPROFILE=`). An update keeps the profile that is installed. Both installers mark the three as deprecated.
- **Listed tools take 63% less context**: full is about 28k tokens, core 19k. The 14 most used tools keep their full description and JSON Schema; every other tool is its first line plus a Python-style signature, and `tool_help(name)` returns the full manual. `[mcp] tool_docs = complete` lists everything in full, `signature` nothing in full.
- **Progressive** lists the 14 common tools, `run_python` and the discovery tools, about 7k tokens. `find_tools(query)` returns the best matches with their schemas and `call_tool` runs one.

### New tools

- **`render_setup`**: lights, sun, environment, camera, render settings and renders in one command, the same on every renderer. A script names what it wants in neutral terms (`{"kind": "sphere", "radius": 4, "intensity": 800, "unit": "lm", "kelvin": 2700}`, `sun={"elevation": 40, "azimuth": 220}`) and the renderer's preset turns it into that renderer's classes and parameters. A name that exists is updated with only the fields given, in one undo step, and a render comes back as an image with the reply. Presets are JSON files for Octane, FStorm, V-Ray, Corona, Scanline and ART; one in `%LOCALAPPDATA%\3dsmax-mcp\renderers` adds or replaces a renderer.
- **`parameters`** (`mx.params`): describes, reads and sets the parameters of any object, modifier, material, map or controller by name, or describes a class before an instance exists, with types, ranges and named choices. Maps and sub-materials are built in place from the same dictionary, which is also the `params` of `create_object`, `add_modifier` and `assign_material`.
- `plugin_patch` plans can create cameras, move existing nodes and hand a created node to a node parameter, and reach plugins that keep their parameter blocks as unreported references (Octane's renderer).
- `inspect_object` takes `handle` as well as `name`, for objects that share a name.

### Changed

- `lighting_capabilities`, `create_lights`, `inspect_lights`, `edit_lights` and `render_scene` are gone; `render_setup` replaces them.
- Tools listed as a signature, and `call_tool`, refuse an argument name the tool does not take instead of dropping it.
- `transform_object` and `scene_patch` rotate like MAXScript's `rotate node (eulerAngles x y z)`: `rotate=[0, 0, 90]` turns +X to +Y. They turned the other way.
- With several 3ds Max instances the default is the one the user can see, not the one that registered last, and `list_max_instances` reports each window's title, `minimized` and `foreground`.
- A fresh install has `safe_mode = false`, so scripts run inside 3ds Max out of the box. An update keeps the installed `mcp_config.ini`: a config from 1.x still says `safe_mode = true`, and scripts stay in the server's sandbox until that line is changed.
- The server and the Windows setup run Python 3.13.
- The source is reorganized: one folder per subject under `maxmcp/tools`, shared code in `maxmcp/core`, files that are not Python in `maxmcp/assets`. Code that imports `maxmcp` modules directly needs the new paths; tool names are unchanged.
- The repository carries no built bridges. A release ships them with their `_mx`; a checkout builds its own with CMake before `install.py`.
- `install.py` copies the agent skill folder itself; the `.skill` archive and `scripts/release/build_skill.py` are gone. It no longer removes the copies that installs before the ApplicationPlugins bundle left in the 3ds Max folder (`plugins\mcp_bridge.gup`); `uninstall.py` still does.
- Tools that edit the scene through MAXScript alone (Data Channel stacks, `draw_spline`, `scatter_forest_pack`) run in an undo step. tyFlow graph tools stay outside undo.

### Fixed

- `query_scene` patterns match `*` and `?` anywhere, without regard to case; only leading and trailing `*` worked.
- `create_object` finds deferred-load plug-in classes (RailClone_Pro) and MAXScript class spellings. Class names that several classes share resolve to the one with that MAXScript name (`Box` the object, `Bend` the modifier).
- Controller tools share one track resolver: paths with spaces, with or without `[#Parameters]`, transform shorthands (`pos.x`, `rotation.z`) and base-object parameter names all work.
- `wire_params` refuses an expression that does not evaluate instead of reporting "wired", and `unwire_params` keeps the value the driven track showed.
- `keyframe_tracks(action="set")` refuses a `value` it cannot write at every time.
- `get_material_slots` reported 0 map slots on a Physical Material with the defaults.
- `contact_check` reports parts that overlap with coplanar faces as penetrating instead of touching.
- `select_objects` applies `pattern` and `class_name` together.
- `manage_selection_sets(action="create")` replaces a set of that name instead of adding a second one.
- `manage_data_channel_stack(action="reorder")` works; it always failed.
- `set_tyflow_physx` changes only the settings passed; it reset the others.
- `capture_tyflow_editor` captures the tyFlow editor window alone, not the desktop.
- `get_effects` and `delete_effect` report the effect's own name, not its class.
- `execute_maxscript` returns Point3, color, array and other values as MAXScript prints them instead of `OK`, and `execute_python` has `rt` in scope.
- `render_automations(action="status")` reports an unknown job as `NOT_FOUND`.
- Octane's HDRI environment rendered black.

## [1.7.8] — 2026-11-07

- Added `tyflow_script` for tyFlow Script operators (C#). tyFlow compiles a Script operator once and ignores later code changes, and reports neither compile errors nor runtime exceptions, so this tool gives the full loop: `api` returns the installed tyFlow's script API; `check` compiles the code against that API with line and column diagnostics and enforces the required callbacks; `set` refuses code with errors and replaces an already compiled operator in place (name, position, settings and wiring kept) so the new code compiles; `run` resets and simulates, then reports whether tyFlow compiled the operator, its `Print()` output and any exceptions the callbacks threw. `set` needs safe mode off and `allow_executable=true`. `tyflow_apply_patch` refuses script changes through `set_properties`, which tyFlow ignored on compiled operators.
- `tyflow_script` refuses a `%` in `Print`/`PrintAll` text (`TYFLOW002`): tyFlow formats it printf-style and 3ds Max crashes.
- tyFlow 2.101 adds operators from MAXScript only to a flow whose editor is open, so `create_tyflow`, `tyflow_apply_patch` and `tyflow_script` failed with "tyFlow has no operator type". Adding an operator now opens the flow's editor when needed and closes it again only if it was closed; `tyflow_event_census` and the manifest probe do the same, and a harvest in which tyFlow added no operator is not cached.
- `tyflow_script` works on 3ds Max 2023-2025, which ship neither Max's C# compile helper nor Roslyn: the checker comes prebuilt with its own Roslyn (`helpers/tyflow_checker/lib`) and reads tyFlow's in-memory API assembly the .NET Framework way. 3ds Max 2026 and later still compile it with the Roslyn that ships with Max.
- `get_tyflow_graph` reads the wiring and each operator's type from the flow itself (`wiring_source: "scene"`), so wires drawn in the tyFlow editor and renamed operators are reported as they are; the MCP ledger remains only for older bridges. `graph_hash` covers the wiring but not event positions, which tyFlow moves by itself, so patches are no longer refused for a change nobody made.
- tyFlow tools reach every operator: Shape, Birth Burst, Actor and Spline Paths can now be renamed, enabled and removed. An operator of the wrong family for its event (particle, terrain, VDB, Inferno) is refused instead of reported as added, and the manifest records each type's family.
- `cosmos_search(image_path=...)` finds Cosmos assets that resemble a local image, best match first, through Chaos's Cosmos MCP endpoint (Cosmos Browser 2026.11.04 or later); `sizes=true` adds each model's bounding box in centimeters and scene units. Without the endpoint, image search reports `COSMOS_MCP_UNAVAILABLE` and the rest of the search is unaffected.
- `cosmos_search(thumbnails=true)` returns one labeled contact sheet of the page's previews instead of full-size images. Adds Pillow to the dependencies.
- Cosmos tools find the importer when a second Cosmos instance holds the default port, and report duplicate importers instead of guessing.
- `cosmos_import` detects the nodes a V-Ray model import created (Chaos importers do not tag them), instead of waiting 30 s and returning `imported_unverified`, and reports plain node handles that other tools accept.
- The call right after a dialog is answered no longer fails with "Named pipe ... not found". The bridge has no pipe instance for a moment while the calls queued behind the dialog finish, so the client retries the connect for up to 0.25 s before it calls the bridge gone.
- The agent skill's tyFlow reference covers VDB events, the Script operator (reading meshes, surfaces through VDB or `tyParticleSkin`), Spline Paths and tySplines, cloth setup, and the settings that crashed or stalled 3ds Max.
- Rebuilt bridges for Max 2023-2027.

## [1.7.7] — 2026-10-31

- `capture_multi_view` captures animation: `frames` (up to 12 frame numbers) or `frame_count` (2 to 12 frames spread over the animation range) give one view over time in a single image. The camera is framed once over everything the subject covers on those frames and held, so motion reads across the tiles; the time slider comes back afterwards.
- `capture_multi_view` takes more views: `three_quarter`, `current` (the view as it is) and `[x, y, z]` directions from the subject toward the eye, framed like the named views. `shading` (`smooth`, `flat`, `wireframe` or `clay`, any letter case) and `edges` apply to that capture only, and the view's own settings come back afterwards. A view name it does not know is an error instead of being skipped.
- `capture_multi_view` lists only each tile's camera in `agent_views` (one entry for a frame strip); the panel's full state comes once, in `restored_agent_viewport`. A 12-frame strip's reply is about 2k characters instead of 10k. A native bridge older than this release refuses the new options instead of returning a different capture.
- Long calls no longer hold up the agent: `render_scene` and `capture_multi_view` wait up to `wait_seconds` (50 at most), then return `{"status": "running", "job": ...}` while 3ds Max keeps working, and `capture_multi_view` adds its progress. Call the same tool with `job=` to wait again; the work is never sent twice. Jobs belong to the MCP server process that started them.
- `agent_viewport(action="open")` works on the first try in a freshly started 3ds Max. Showing a floating viewport for the first time rebuilds it, so open failed with "unavailable or its layout changed" or "has not redrawn" and left the panel half-open; it now opens in smooth shading as intended. Status names every visual style (`realistic`, `smooth`, `facets`, `flat`, `hidden_line`, `wireframe`, `bounding_box`, `clay`, `model_assist`, `stylized`) instead of `other`.
- A missing bridge pipe (`BRIDGE_DOWN`, "Named pipe ... not found") hints at `list_max_instances` and starting 3ds Max instead of a missing scene object.
- `replace_material` and `batch_replace_materials` take `include_sub_materials` (default true; false replaces objects' own materials only) and `source_from`, which limits the source search to one place: `node`, `sub_material`, `material_editor`, `scene_materials` or `material_library`. The source can now also come from the scene materials or the current material library, and the reply reports where it was found (`source_found_in`). A batch entry can carry its own `source_from`, and a native batch reports `total_replaced_slots`. The MAXScript fallback supports both options; a native bridge older than this release ignores them, and the reply then warns that `source_from` or `include_sub_materials=false` may not have applied.
- `replace_material` with `preview=true` lists the target's matches even when the source doesn't exist yet (`source_exists: false`, with a warning). Results explain the argument direction (source = the material to apply): `no_match` and `no_objects` warn that the arguments may be reversed, and `blocked` says they are not. A batch preview without the native bridge marks entries whose real run can differ with `depends_on_entries`.
- Material graphs (`inspect_material_network`, `material_roles`) read Autodesk Bitmap paths from Revit/ATF materials, resolving relative paths through the 3ds Max search paths. A hidden VRayBitmap parameter is no longer reported as a second texture file, which raised a false `FILE_MISSING`. Both need the native bridge from this release.
- `material_roles` reports file-bearing maps whose path can't be read with `FILE_PATH_UNREADABLE` and `complete: false`, and maps with no file assigned with `FILE_NOT_ASSIGNED` (native bridge from this release; an older bridge reports them as `FILE_PATH_UNREADABLE`).
- A busy or hung 3ds Max now gives `MAX_BUSY` or `MAX_NOT_RESPONDING`, with window and CPU evidence, instead of a bare timeout. The pipe lock has a 10 s timeout (`MAX_BUSY`, `request_sent: false`, retryable: nothing was sent). A sent request still ends at the 1.7.6 reply deadline, and Max is checked first: a main thread that stays blocked gives `MAX_NOT_RESPONDING`, and a hung Max then fails fast until it recovers. A Max that is still working gives `MAX_BUSY` (sent, not retryable) as before, and a Max that exits ends the call at once. Only windows on Max's main-window thread count, so a modeless window stuck on another thread does not make Max look hung. `request_sent` and `retryable` tell the two `MAX_BUSY` cases apart. A request whose reply was lost after it was sent gives `REQUEST_OUTCOME_UNKNOWN` instead of `BAD_PARAM`, and a request that may have run is never replayed.
- `get_bridge_status` answers while Max is hung and says what holds the main thread: this server's request, another MCP client's, a modal dialog (`blocked_by_dialog`) or work outside the bridge. It uses the bridge's new `health` command, which a pipe thread answers without touching Max's main thread, and falls back to `ping` with an older bridge.
- Added `capture_hang_diagnostics`: native thread stacks of a hung Max, read from the OS without sending anything to Max, with a summary of what blocks the main thread. Each thread is suspended for a few milliseconds while its stack is read. Captures are saved under `%LOCALAPPDATA%\3dsmax-mcp\diagnostics\`.
- The stdio server exits when its client process exits, and always after its stdin closes, so a crashed client no longer leaves a server connected to Max. `MAXMCP_PARENT_WATCHDOG=0` turns off the client-process check.
- Scripts that mention `resetMaxFile`, `loadMaxFile`, `fetchMaxFile`, `quitMax`, `checkForSave`, `max reset file`, `max file new`, `max file open`, `max fetch` or the Interface's `FileReset`, `FileFetch` or `LoadFromFile` no longer run in quiet mode, so a "save changes?" prompt reaches the agent as `BLOCKED_BY_DIALOG` instead of discarding unsaved work. `execute_maxscript(quiet=True)` on such a script needs `allow_discard=True` too. Replies say when quiet mode was off for this reason (`transport.quiet_override` and a warning). `manage_scene` fetch and reset keep their prompt even if something left Max quiet. `execute_maxscript` sends `quiet=False` for such scripts, so an older bridge shows the prompt too. `execute_maxscript` and `execute_python` refuse such a script with `UNSAVED_CHANGES`, before it runs, while the scene has unsaved changes (`loadMaxFile` never asks to save), unless `allow_discard=True`. A dialog that holds this check gives a retryable `BLOCKED_BY_DIALOG`: the script was not sent. Edits made with undo off, as plain `execute_maxscript` edits are by default, don't mark the scene modified, in Max too. Tool edits (create, transform, material, clone, delete) and `undo on` scripts do.
- `execute_maxscript` no longer reports an interrupted script (one that calls `quitMax` or `exit`, or an Esc abort) as a parse error: it gets `MAXSCRIPT_INTERRUPTED`, with Max's own error text when it gives any. Real syntax errors include the compiler's message.
- Dialog monitor: a hung Max with a dialog on screen gives `MAX_NOT_RESPONDING`, not `BLOCKED_BY_DIALOG`, which now needs Max's main thread to keep pumping. Dialogs on other threads are listed but never read or pressed (`DIALOG_NOT_ON_MAIN_THREAD`), and Qt dialogs are read only while the main thread pumps. The Cosmos browser, the Material Editor and floating viewports are never treated as dialogs. A transacted native call with an acknowledged MAXScript error box is always rolled back, never committed first; a Qt button press reported as failed never clicks afterwards, and one Max had already started reports `DIALOG_OUTCOME_UNKNOWN`; the agent viewport's render cleanup finishes after an error box. `max_dialogs` reports a call whose connection broke as `status: "lost"`, and gives `BRIDGE_OUTDATED` on a bridge without the dialog monitor.
- Every tool except the four routing tools takes an optional `expected_pid`: a call that would reach another 3ds Max fails with `TARGET_MISMATCH` and nothing is sent. The selection belongs to the MCP server process, which several sessions may share; `selection_generation` in every reply's transport changes on each select, release or re-resolve.
- A target the server picked by itself (default or claimed) follows its 3ds Max's restart, and the reply warns: every tool, including `get_bridge_status`, `reload_native_core`, `max_dialogs` and `capture_hang_diagnostics`, moves to the one Max that started after the old one stopped answering. A Max that was already open is never taken over: until the restart is up, calls fail with `TARGET_UNAVAILABLE` (retryable) and nothing is sent. Several new instances give `AMBIGUOUS`, and a claimed instance wins. Explicit and environment targets still fail with `TARGET_UNAVAILABLE` until you select or release.
- Rebuilt bridges for Max 2023-2027.

## [1.7.6] — 2026-10-14

- Faster mesh tools: `inspect_mesh` on a 288k-face mesh takes about 11 ms instead of 4.7 s (72k faces: 7 ms instead of 1 s), whatever the `limit`. `inspect_mesh`, `mesh_edit`, `create_mesh`, `pick_component` and `loft_mesh` get `mesh_token` from the native bridge, which hashes the Editable Poly base cage in the same main-thread step as the tool's script, instead of formatting every vertex, edge and face in MAXScript for a SHA-256. Tokens from earlier versions no longer match; inspect again. `mesh_edit` and `create_mesh` started inside another 3ds Max undo operation fail with `USER_BUSY` (retryable). These tools require the native bridge.
- Faster repeated `mesh_edit`: it updates the Modify panel only where it differs, so repeated edits on one object take a few milliseconds instead of about 400 ms.
- Faster `geometry_qa`: 8k triangles take 32 ms (was 265 ms) and 72k take 0.3 s (was 2.4 s). The native bridge exports the evaluated mesh and the analysis builds issue rows only for reported samples. It also works with safe mode on (the default); its MAXScript export used `createFile`, which safe mode blocks.
- Tools that take object names no longer act on an arbitrary object when several share a name. Single-object tools fail with `AMBIGUOUS` and list the candidates with their handles; batch tools (selection, visibility, layers, groups, selection sets, `set_parent`, `batch_rename_objects`, `set_modifier_property`, keyframes, `replicate_material`, `add_tyflow_collision` colliders, `assign_to` of texture and Shell materials) skip shared names and report them in `ambiguous` with `status: "partial"`. A name with no exact match matches by letter case alone, as MAXScript does.
- tyFlow, MCG, Data Channel and Boolean tools report what applied. Edits, collisions, PhysX settings, patches, census and manifest runs that applied in part return `status: "partial"` with warnings; edits that applied nothing are errors. `add_tyflow_collision` with only unknown names no longer clears the operator's colliders, an interrupted `harvest_tyflow_manifest` no longer replaces the cached manifest, and a failed `tyflow_apply_patch` returns `PATCH_APPLY_FAILED`. `load_dc_preset` rejects unknown presets before touching the stack. These tools keep `BLOCKED_BY_DIALOG`, `MAX_BUSY` and `TARGET_UNAVAILABLE` errors instead of flattening them.
- `transform_object` and `set_object_property(position)` fail with `TRANSFORM_IGNORED` when a constraint, script or expression controller ignores the edit, instead of reporting success for an object that did not move. A `transform_object` call that moved only some parts returns `status: "partial"` with `ignored`. `set_object_property` names `transform_object` for rotation and scale instead of reporting the property missing.
- `scene_patch` warns when no operation changed the scene, and `scene_qa` without the native bridge returns an error. Transforms that a constraint, script or expression controller ignored are reported in `ignored` with the controller (`status: "partial"`); a patch in which nothing took effect fails with `PATCH_APPLY_FAILED` and leaves no undo entry.
- A call that 3ds Max does not answer no longer freezes the MCP server. After its deadline (about 130 s for ordinary calls, the exact timeout for probes, longer timeouts honored) it returns `MAX_BUSY`, not retryable; the call keeps running in Max and `max_dialogs(action="inspect")` reports its result once it finishes.
- Mutating tools report what actually happened. A MAXScript error inside a native edit fails the call and rolls back its undo step instead of returning success. Requests that matched nothing are errors; requests that applied only in part return `status: "partial"` with the skipped names and warnings. This covers objects, selection, visibility, modifiers, layers, groups, selection sets, `set_parent`, `batch_rename_objects`, `manage_scene` save, materials, texture maps, controllers, wires, keyframes, effects and render.
- `replace_material` and `batch_replace_materials` also replace materials inside sub-material slots (Multi/Sub and other material trees), find the source in sub-material slots and the Material Editor, refuse slots that would create a reference loop, and report `replaced_slots`, `skipped` and a status of `replaced`, `no_match`, `no_objects`, `blocked` or `unchanged`. Batch entries apply in order.
- `contact_check` takes `time_budget_s` (default 20 s): it measures pairs with the fewest faces first and returns `complete: false` with what it measured when time runs out. Named group heads, dummies, shapes, lights, empty meshes and meshes over `max_faces` are returned in `skipped` instead of failing the call.
- The agent viewport restores its preview settings (temporary denoiser, render elements, VFB denoiser layer, render view lock) when a V-Ray or Corona preview is stopped from the renderer's own UI.
- MAXScript reached from a read handler that runs off Max's main thread now runs on the main thread; `inspect_properties` on modifiers without parameter blocks (Normal, Surface) no longer evaluated MAXScript off it.
- `set_modifier_property` matches `modifier_class` by the MAXScript class name (`Bend`) as well as the SDK name (`BendMod`).
- `add_tyflow_event` returns the new event instead of a parse error.
- Removed `inspect_modifier_properties`, a compatibility alias. Call `inspect_properties(name, target="modifier", modifier_index=N)`.
- Removed `refresh_plugin_manifest`. `get_plugin_manifest` already rebuilds the manifest from the live runtime on every call; the removed tool only added `"refreshed": true`.
- `create_tyflow` takes `preset` (rain, snow, fountain, burst, debris) with `amount` and `speed`, replacing `create_tyflow_preset`. Presets build the same operators, flow name and event name as before; `event_name` now overrides the preset's event name.
- `connect_tyflow_operator` takes `create_if_missing` to add a missing Send Out, replacing `connect_tyflow_events`. Call `connect_tyflow_operator(name, from_event, from_operator="Send Out", to_event, create_if_missing=true)`; the reply reports `created_send_out`.
- Removed `list_tyflow_operator_types`. It probed a fixed list of 34 operator names; `harvest_tyflow_manifest` probes the documented catalog the same way and caches it per tyFlow version, and `list_tyflow_operators` reports each type's `available` flag. Pass `operator_names` to `harvest_tyflow_manifest` to probe specific types live.
- tyFlow particle reads (`get_tyflow_info`, `get_tyflow_particle_count`, `get_tyflow_particles`) refuse objects that are not tyFlow and report a failed read instead of 0 particles; a frame update or attribute read that failed is a warning.
- A `tyflow_apply_patch` whose applied operations were kept records them in the wiring ledger, and a tyFlow edit whose ledger update failed says so in `warnings`.
- `add_data_channel` checks `order` and `expected_operator_count` before it adds a modifier or operator, so a rejected request leaves the stack unchanged. `list_dc_presets` escapes preset names.
- `mcg_search_operators` warns when it falls back to the offline catalog, and `mcg_create_graph` no longer treats a class-name probe that could not run as proof the name is free.
- `scene_qa` fix runs that had nothing to repair return `status: "noop"` with a warning.
- `create_lights` and `edit_lights` warn when a committed light could not be inspected afterwards.
- 3ds Max now quits while an MCP client is connected. The bridge waited for every connected client to disconnect, so Max kept running in the background after its window closed. Requests still queued when Max exits now fail at once instead of waiting out their timeout.
- After the selected 3ds Max exits or restarts, calls fail with `TARGET_UNAVAILABLE`, not retryable, and point to `list_max_instances`, `select_max_instance` and `release_max_instance`, instead of a retryable bridge error with a scene-search hint.
- `get_state_sets`, `get_camera_sequence`, `get_wired_params` and `introspect_instance` run on Max's main thread. They ran MAXScript on a pipe thread.
- `inspect_curve` and `edit_curve` accept Line objects, and `draw_spline` edits a Line in place instead of converting it, or collapsing its modifiers with `convert=true`.
- `contact_check` no longer misreads a whole-number `tolerance` or `near_gap` as almost zero.
- `clone_objects` refuses a member of a closed group and names the group, instead of cloning the whole group on top of the original. Clone the group, or open it to clone the member alone.
- `replace_material` returns `no_objects` with a warning when no object uses the target material, instead of reporting success.
- Agent viewport V-Ray previews (`vray_ipr`, `vray_vfb`) start on V-Ray GPU; they were refused.
- `execute_maxscript` and the agent skill warn that quiet mode skips the save prompt: `checkForSave()` returns true and `resetMaxFile()` discards unsaved work.
- Added Pulze Scene Manager tools: `pulze_inspect`, `pulze_preflight`, and guarded, undoable `pulze_set` edits with `pulze_restore` from a backup (#26).
- A Boolean forced to the modifier backend on 3ds Max 2023, which has no Boolean modifier, now fails with a script error naming the working backends instead of a bridge error.
- The native bridge is split into a permanent shell and a core. Installed bridges still ship as one plugin; development builds rebuild the core and reload it into a running Max with `reload_native_core`, and `scripts/mcpcall.py` runs a tool from current source without restarting the MCP server.
- Removed the Tool Playground GUI (`Tool Playground.bat`, `scripts/tool_playground.py`) and its generated catalog.
- Rebuilt bridges for Max 2023-2027.

## [1.7.5] — 2026-10-01

- Agents can read and answer any dialog blocking 3ds Max, Win32 or Qt. A call that opens or waits behind a dialog now returns `BLOCKED_BY_DIALOG` with the title, text and buttons instead of hanging; `max_dialogs` presses a chosen button and returns the interrupted call's result. Other tool replies warn while a dialog is open. Agents ask the user before save, overwrite, discard, Fetch, Reset or licensing choices unless told to proceed.
- MAXScript run by MCP calls now uses Max's quiet mode, so prompts take their default answer instead of stalling the call. `execute_maxscript(quiet=False)` shows them to the agent instead. MAXScript errors are returned as text rather than shown in a dialog.
- Recognized MAXScript error boxes during an MCP call are acknowledged and fail that call with `MAX_DIALOG_ERROR` and the error text. Script Controller Exception boxes are closed automatically and recorded.
- Added `script_controller`: inspect, validate and apply script controllers with typed inputs, frame sampling, token-guarded assignment and rollback.
- A queued bridge request that times out before starting no longer runs later.
- The agent skill is shorter and leaves per-tool detail to tool descriptions.
- `inspect_material_network` now reads 6 levels deep by default (up to 16), so typical wrapper chains no longer report `replicateReady: false` from depth alone. Compact output keeps `complete`. Rebuilt bridges for Max 2023-2027.
- `install.py` now updates an existing Claude Code registration instead of skipping it, keeping its environment variables such as `MCP_TOOL_PROFILE`. Registration failures show the agent CLI's error.
- `install.py` no longer replaces Claude Desktop, Cursor or Gemini settings it cannot parse (comments, invalid JSON), which previously deleted the other MCP servers in that file. It reads files saved with a BOM and writes settings atomically.
- `install.py` no longer breaks the plugin package when 3ds Max is running. It used to delete the package, then fail to copy past the loaded bridge, leaving out `mcp_server.ms` (a missing-component warning at Max startup) while reporting success. It now stops with the plugin package untouched until Max is closed, and verifies every installed file.

## [1.7.3] — 2026-09-23

- Added OpenCode client registration with preserved JSONC settings.
- Added `importFile #noPrompt` guidance to prevent import dialogs from blocking MCP calls.
- Fixed UTF-8 paths in material texture remapping.
- Added `material_roles` for texture sources across shared maps, composites and submaterials, with missing-file checks, advisory filename mismatches and paged scene scans.
- Material graph inspection now preserves every connection and reports depth/node/edge truncation.
- Added `contact_check`, a read-only pairwise check for parts that penetrate, cross, touch or float just short of contact, with depth, gap and world-space sample points.

## [1.7.2] — 2026-09-15

- Replaced `get_railclone_style_graph` with complete XML style read/write and generated-output tools for RailClone 7.3.5+.
- Added guarded, undoable RailClone style replacement and output inspection for source segments, transforms, bounds, and tags.
- Added RailClone modeling guidance for single-footprint buildings, clipping, and embedded geometry.
- Added a guarded ProBoolean fallback for Boolean operations in Max 2023, with explicit backend selection.

## [1.7.1] — 2026-09-14

- Added FStorm and FStormPBR material workflows, area lights, solar sun controls and cropped IPR capture.
- Added Windows window capture for agent viewports and FStorm, V-Ray and Corona frame buffers without desktop occlusion.
- Fixed plugin class-name aliases across discovery, lookup and material inspection.
- Fixed Phoenix detection, including false positives from Octane compatibility maps.
- Fixed FStorm palette warnings and stale light guards.
- Fixed spline tangent overshoot with bounded handles and backtracking checks.

## [1.7.0] — 2026-09-13

- Added Corona lights and environment support, plus Corona PBR materials for palette laydown, smart import and texture-folder workflows.
- Added Chaos Cosmos search, download and import tools for models, materials and HDRIs through Corona and V-Ray.
- Added `execute_python` with captured output, JSON results, tracebacks and undo rollback.
- Added Corona VFB interactive previews from the agent viewport and cropped captures across monitors.

## [1.6.8] — 2026-09-11

- Added a Windows installer with Python, dependencies, native bridges and agent skills included.
- Simplified uninstall and migration cleanup while preserving preferences and backups.
- Removed MCP Smoke from the Max UI and renamed the fallback controls to MCP Start (TCP) and MCP Stop (TCP).
- Simplified the installation instructions and added a warning to close AI clients before setup.

## [1.6.7] — 2026-09-07

### Added

- Sticky per-process Max routing with instance selection, release and startup PID
  pinning in every profile. Existing clients stay on their target when another Max
  is started or claimed; unavailable targets never silently fall back (#19).

- Renderer-agnostic lighting discovery, creation, inspection and guarded editing,
  with provider-specific emitters, output units and environment bindings.
- Plugin inspection schema v2 with exact identities, bounded queries, declared
  limits, sourced enums, linked maps and state tokens; atomic typed `plugin_patch`.

### Fixed

- Physical Material colors use the correct SDK parameter type; failed material
  parameters report errors instead of silently keeping defaults.
- Concurrent fallback viewport and identification captures use unique output paths.

- Guarded light edits distinguish actual sharing from script, undo and renderer
  bookkeeping. Corrected photometric initialization/dimensions and Octane shape IDs.
- Agent viewport framing supports light rigs; light vectors use numeric arrays
  and vertical aiming has a stable default orientation.
- Failed object parameters propagate errors instead of leaving default objects.
- Lost native responses are not replayed as new mutations or fallback constructors.
- SDK introspection distinguishes declared defaults/ranges from uninitialized
  metadata, and the new inspector discovers deferred classes through Max's registry.

## [1.6.6] — 2026-09-05

**Astra Special Release** — an agent modeling workspace with independent vision,
precise component editing and persistent curve construction.

### Added

- **AGENT VIEWPORT:** an owned floating viewport for orbiting, framing, projection,
  visual targeting and captures while the user keeps their working view. Its title
  asks users not to close or minimize it while the agent is working.
- `create_mesh`, `inspect_mesh`, `mesh_edit` and `pick_component` for editable quad
  cages, labeled component inspection, image-to-geometry targeting and guarded,
  undoable vertex/edge/face edits that preserve modifiers.
- `curve_model` for named curves, local construction planes, tangent arcs, rounded
  profiles, sweeps and resampled quad lofts. Numeric controls and source recipes
  persist in the `.max` file and support guarded parameter updates.
- `inspect_curve` and `edit_curve` for world-space knots and Bezier handles,
  labeled captures, visual picking and atomic topology edits with stale-token checks.
- `loft_mesh` for parameterized matched-section quad lofts, plus `geometry_qa` for
  evaluated mesh boundaries, winding conflicts, degeneracy and connected components.
- Basic V-Ray preview controls through the agent viewport, with viewport/VFB capture,
  cropped screen capture and a separate render-cancellation channel. (This might change)

### Fixed

- Spline construction and edits dispatch on the scene node in local coordinates
  and refresh through `updateShape`, preserving modifiers and correct world-space
  targeting under rotation, nonuniform scale and object offsets.

### Changed

- Full remains the default MCP profile. Full, core and progressive discovery expose
  the new modeling tools; native diagnostic schemas exclude Python-only orchestration.
- The portable usage skill includes curve recipes and inspect/edit/verify workflows.

### Removed

- `build_floor_plan` tool and its progressive discovery toolset.
- Standalone chat

### Additional Notes

- Keep the agent viewport visible for Nitrous captures as it cannot update when it's minimized. Exact surface-intersection/thickness checks and an assembly-wide parameter graph
  are not yet added. Curve QA uses sampled geometry. ActiveShade/V-Ray IPR is experimental.

## [1.5.5] — 2026-08-31

Progressive tool discovery, atomic scene operations, and expanded native animation tooling.

### Added

- **Progressive MCP profile.** Advertises only `list_toolsets`, `describe_toolset`, and `call_tool`, then loads exact operational schemas on demand. The installer now offers progressive, full, and core profiles and persists the choice in user configuration.
- Native canonical NodeRefs and `scene_patch` for preflighted rename, relative-transform, flag, and parenting operations committed as one undo step with mutation-only stale-scene guards.
- Deterministic, non-mesh `scene_qa` checks and narrowly scoped naming repairs.
- Native keyframe timeline, delete/move/scale, bake/resample, tangent-normalization, hierarchy-aware match, and loop operations.

### Changed

- Scene journaling separates persistent mutation sequence changes from selection activity, so normal viewport interaction does not invalidate guarded scene patches.
- Native mutation dispatch defers nested work arriving during an active main-thread item, and node flag edits now have explicit undo/redo restore records.
- Generated tool registries, smoke cases, documentation, and the bundled agent skill include the new discovery, scene, and animation surfaces.

## [1.5.1] — 2026-08-04

Packaging fixes and Chinese docs.

### Fixed

- `mcp[cli]` now pinned `<2.0.0`. mcp 2.0 removed `mcp.server.fastmcp` (it is `mcp.server.mcpserver` now), so any resolve that skipped `uv.lock` — `pip install`, a fresh `uv pip install` — pulled 2.x and crashed on import.
- The package directory is renamed `src/` → `maxmcp/`, so the wheel no longer installs a top-level package called `src` — that name collides with any other distribution shipping the same layout, and made the import surface hostage to whatever `src/` happened to be on `sys.path`. Imports inside the package are relative; imports elsewhere (`tests/`, `scripts/`) are now `maxmcp.*`. Console script entry point is `maxmcp.server:main`. Distribution name on PyPI is unchanged (`3dsmax-mcp`); `3dsmax_mcp` is not a legal Python identifier, hence `maxmcp` as the import name.
- Tool-profile counts in ADVANCED.md corrected to 151 full / 87 core (were 114/77), and the specialty module list now includes `mcg`, `render_automations`, and the four `tyflow_*` modules.

### Added

- **Installable from PyPI.** The wheel now carries the whole Max-side payload — the five per-year `.gup` binaries, `mcp_server.ms`, the PackageContents template, `mcp_config.ini`, `.env.example` and the agent skill — plus a `3dsmax-mcp-install` console script, so `pip install 3dsmax-mcp` followed by `3dsmax-mcp-install` is a complete install with no checkout. Assets are shipped at the same relative paths the repo uses, so `install.py` runs unmodified either way (`ROOT` is the repo root from a checkout, the package directory from a wheel); only MCP client registration differs, using the console script's absolute path where there is no repo to point `uv run --directory` at. Matters most for users behind slow GitHub access, who can now install via a domestic PyPI mirror.
- `README.zh-CN.md` — Chinese documentation written for the domestic stack: Cline + DeepSeek as the primary client config (Qwen/GLM via OpenAI-compatible endpoints), archviz and MMD/animation walkthroughs, and TUNA/Aliyun pip mirrors for installs behind slow GitHub access.

## [1.5.0] — 2026-08-01

Modeling tools, faster native inspection/material workflows, and a new install format.

### Added

- `boolean_operation`: Boolean modifier (BooleanMod) workflows — apply union/subtract/intersect/merge/attach/insert/split operands (imprint/cookie options, mesh/OpenVDB method, live references), list/retune/rename/disable operands, remove or extract them. Non-live operands are consumed and keep their node names in the operand list. Extract handles the Modify-panel context requirement internally.
- `boolean_operation action=apply`: inline `cutters` — scratch primitives defined in-call ({name, shape: box|cylinder|sphere, size, pos (bbox center), rot, operation?}), created, named, and consumed atomically; failed appends are deleted on the spot, so no scene litter on any path. `repeat` {count, axis, spacing} arrays every cutter along an axis (`vent_1..N` naming) for vents, ribs, and window grids. `operands` is optional when `cutters` is given.
- `draw_spline`: spline authoring from world-space points (corner/smooth/bezier knots, closed loops, multi-spline holes via add_spline), knot readback with length-uniform samples, knot edits (bezier handles dragged along by default), insert/delete knots, renderable thickness.
- `edit_vertices`: Editable_Poly vertex reads (index/bbox/radius filters), moves with soft (1-d/r)² falloff, explicit sets, and conform — pull verts onto a spline (axis-masked, e.g. fit the xz silhouette while preserving width) or ray-project onto geometry. World-space; edits the poly base beneath live modifiers.

### Changed

- Install format: ApplicationPlugins bundle at `%ProgramData%\Autodesk\ApplicationPlugins\3dsmax-mcp\` (PackageContents.xml + per-year GUPs + `mcp_server.ms` as post-start-up script) replaces copying into the Max install directory. `python install.py` migrates automatically — it removes old-format files from every detected Max install before deploying, and elevates when ProgramData or legacy paths need admin rights. One bundle serves Max 2023–2027; the per-version prompt is gone. (PR #17, hardened: uninstall now removes the bundle, elevation fallbacks, staged bundle outputs gitignored.)
- `native/build.bat` finds the SDK via `ADSK_3DSMAX_SDK_<year>` (falls back to the default SDK path) and stages GUPs into `bundle/Contents/bin/`; `deploy` now defers to `install.py`. New `scripts/stage_bundle.py` + `ADSK_APPLICATION_PLUGINS` for testing a staged bundle without installing.
- `get_plugin_capabilities`, `get_material_library`, `backup_material_library`, `isolate_and_capture_selected`, and existing-material `create_shell_material` use native SDK routes when available, with compatibility fallback for older bridges.
- New `DictValue` coerced type (stringified JSON objects absorbed, same spirit as the list coercions).
- `build_skill.py` bundles `tyflow-graphs.md` into the deployed skill and rewrites its AGENTS.md link.

### Fixed

- `assign_material` access violation (0xC0000005) on a non-material `material_class`. The native handler's class lookup fell back to an unfiltered `FindClassDescByName` across every superclass and blind-cast the result to `Mtl*`; `material_class="Physical"` therefore instantiated the Physical *Camera* and dispatched `SetName`/`SetMtl`/redraw through the wrong vtable. The lookup now stays inside `MATERIAL_CLASS_ID` and raises a structured `BAD_PARAM` with `hint.didYouMean` (`Physical` → `PhysicalMaterial`). Requires a native redeploy; the same unguarded pattern remains in the modifier and object handlers.
- Native compatibility fixes cover Max 2023–2027 SDK differences in scene-node filtering, material-library paths, class enumeration, reference cloning, class labels, persistent object ownership, and GDI+ capture lifetime.

### Removed

- `maxscript/startup/mcp_autostart.ms` — the bundle manifest starts `mcp_server.ms` directly.

## [1.3.1] — 2026-07-20

### Fixed

- Tool replies never inline base64: captures always return the saved file path (`return_image` is deprecated and ignored), and the envelope spills any image or oversized binary payload to `%TEMP%\3dsmax-mcp\payloads` as an `image_file`/`bytes_file` reference.

## [1.3.0] — 2026-07-19

Agentic Max Creation Graph authoring, robust Data Channel control, and portable MCG references.

### Added

- End-to-end MCG tools for context discovery, graph/operator search, temporary graph creation, structured patching, compilation, instance inspection, modifier application, testing, checkpoint restore, and workspace cleanup.
- A bounded MCG iteration transaction with expected-hash concurrency checks, safety checkpoints, compile diagnostics, disposable semantic verification, automatic rollback, and compact proof-of-change.
- Native MCG handlers for deterministic Viper validation/compilation, exact generated-class resolution, safe modifier application, typed parameter assignment, instance readback, and UI error text capture.
- A read-only Autodesk 3ds Max 2017 MCG reference corpus containing 43 `.maxtool` and 282 `.maxcompound` XML graphs, pinned to its MIT-licensed upstream commit and shipped without scenes or packages.
- Data Channel operator discovery, preset discovery/loading, modifier inspection, operator editing, and validated stack management.

### Changed

- Data Channel builds now use the live Max operator catalog, explicit Replace mode for the first Input operator, complete reorder validation, and UI error readback instead of version-fragile hardcoded IDs.
- MCG graphs compile and verify only from process-scoped temporary workspaces; installed graphs and bundled samples remain read-only fork sources.
- MCG executable surfaces and impure operators fail closed under safe mode, while graph UUID/version identity, source ports, named destination ports, and generated plug-in classes are preserved or resolved explicitly.
- Procedural graph guidance moved into a dedicated skill reference so the normal 3ds Max MCP prompt remains compact.

### Fixed

- Native bridge error codes survive Python wrapper failures instead of degrading to generic `BAD_PARAM` responses.
- MCG compilation returns actual Viper diagnostics and generated wrapper details instead of relying on undocumented or nonexistent reload-message APIs.
- Data Channel's first operator no longer remains in the invalid unset blend mode that causes `First operator must be an Input Operator and in Replace`.

## [1.2.0] — 2026-07-09

Structured tool envelopes, centralized error hints, atomic undo, and handle addressing.

### Changed

- MCP tools return a structured `ToolEnvelope` object (`ok`/`result`/`error`/`hint`) with an advertised output schema, replacing JSON-string tripbacks.
- Errors carry a closed `code` enum (`NOT_FOUND`, `AMBIGUOUS`, `PLUGIN_MISSING`, `BRIDGE_DOWN`, `RENDER_BUSY`, `SAFE_MODE`, `BAD_PARAM`) plus `retryable`; native structured errors propagate instead of falling back to MAXScript.
- Mutating native handlers run inside a `theHold` transaction: one MCP call = one undo step, and mid-operation failures roll back atomically.
- Mutating tools return compact post-state proof (new transform/bbox, modifier stack order, resolved material class) so agents don't need a verify round trip.
- MAXScript intent-suggestion rules moved to `src/helpers/error_hints.py` and now apply at the envelope layer, so exceptions from `execute_maxscript` get intent hints too.
- Tool docstrings gained "Use when / Not when" guidance to steer agents toward dedicated tools.

### Added

- `undo_last` — reverts the previous MCP-initiated scene change.
- Anim-handle addressing: tripbacks include `handle`, node tools accept name or handle, and ambiguous names return candidate lists (handle + class + layer) in the hint.
- NodeEvent scene journal in the native bridge; `query_scene(action=delta)` reads seq-numbered changes and answers `unchanged_since` cheaply instead of rescanning.
- MCP tool annotations (`readOnlyHint`/`destructiveHint`/`idempotentHint`), `dry_run` on destructive tools, and explicit scene units in `get_session_context`.
- Auto-resolved error hints when the tool authored none: not-found → `query_scene`, safe-mode → don't retry, bridge/pipe failures → `get_bridge_status`. Tool-authored hints always win.
- Hint normalization: string, plural `hints`, and list hints coerce to a canonical `{message, suggested_tools, next}` shape.
- `scripts/benchmark_agent_ergonomics.py` — measures round trips and approximate tokens per canonical task against a live Max.

## [1.1.0] — 2026-07-06

Render automation (done-signal) and material-library tooling.

### Added

- `render_automations` — arms a render done-signal at 3ds Max's `NOTIFY_POST_RENDER` and reports completion (with the real `frames_rendered` count) through an event-driven file watcher (`scripts/render_signal_wait.ps1`); no polling, never blocks the bridge. Includes `cancel` to abort a render in flight from the pipe thread.
- Native `render_start` / `render_cancel` handlers and an always-on render-completion pinger.
- `get_material_library` — inspects the volatile material scratchpads (`currentMaterialLibrary` and the Compact Material Editor slots) that aren't saved with the scene, and warns when the current library has no backing `.mat` file.
- `backup_material_library` — saves those scratchpads to timestamped `.mat` files without touching the scene.

### Changed

- The bridge is a render *listener*, not a trigger: `render_automations(start)` only arms the done-signal, and the render is fired externally (Render button, or `max quick render` via `execute_maxscript`). Launching the render from inside the bridge caused 3ds Max to auto-start a second render on completion and loop; keeping the trigger outside the bridge avoids it.
- `execute_maxscript` suggests the material-library tools when raw MAXScript touches the material library.
- `SKILL.md` trimmed to Max-usage gotchas only.

## [1.0.6] — 2026-06-24

Keyframing and installer release draft with the package version bumped to `1.0.6`.

### Added

- `keyframe_tracks` for native key inspection, setting, endpoint matching, loop closure, tangent styling, and out-of-range behavior edits.
- Compact, budgeted keyframe summaries for baked animation and mocap-heavy controllers.
- Keyed `value` and `move` writes so animation edits can avoid `transform_object` offset side effects.

### Changed

- Keyframe result counters distinguish logical track edits from raw sub-controller edits.
- Installer discovery covers classic and Microsoft Store Claude Desktop config paths.

### Fixed

- Composite Position/Euler/Scale controllers now create and style explicit-frame keys through their child tracks.
- Keyframe styling reports stable candidate counts on first set-and-style calls.
- Track-path matching is exact so narrow keyframe edits do not leak into similarly named tracks.

## [1.0.5] — 2026-06-01

Material-network release draft with the package version bumped to `1.0.5`.

### Added

- `inspect_material_network` for native semantic material graph reads: wired slots, nested maps, file manifests, health issues, and compact mode.
- `replicate_material` for preview-first graph cloning, texture remapping, verification, and explicit apply.
- Material-network tool catalog, smoke input coverage, in-Max chat registry entries, and user-facing docs/spec.

### Changed

- Viewport capture tools now return saved-file metadata by default, with `return_image=true` preserving inline image behavior.
- Native viewport captures accept max dimensions and report source/final image sizes.
- Tool surface is streamlined around `inspect_properties(target="modifier")`; `inspect_modifier_properties` remains as a compatibility alias but is hidden from the playground and default smoke pass.
- `get_object_properties` and `inspect_object` descriptions now distinguish compact readback from deep exploratory inspection.

### Fixed

- Material replication now blocks missing source textures and non-texture graph dependencies unless explicitly allowed.
- OSL shader source is no longer misclassified as a remappable file path; OSL file paths remain visible in inspection output.
- Wired material slots are deduplicated in graph inspection output.

## [1.0.0] — 2026-05-28

First stable release. Production-ready MCP bridge for 3ds Max 2023–2027 with prebuilt native plugins shipped in the repo.

> **Patched in place (2026-05-28)** — binaries rebuilt, no version bump: fixed a native main-thread deadlock in the **MCP Smoke** macro, a `palette_laydown` crash on flat texture folders, invalid spatial JSON from `create_object` on TCP transport, Forest Pack dropping zero-footprint items, unescaped names in `query_scene` MAXScript fallbacks, and `query_scene(delta)` mis-tracking duplicate-named nodes.

### Highlights

- **114 MCP tools** (77 in `core` profile) — scene reads, objects, modifiers, materials, controllers, viewport capture, plugin introspection, and specialty modules (tyFlow, Forest Pack, RailClone, Data Channel, and more).
- **Native bridge** — named-pipe transport by default; prebuilt `mcp_bridge_20XX.gup` for Max 2023–2027 in `native/bin/`.
- **`query_scene`** — unified scene reads (`overview`, `filter`, `class`, `property`, `selection`, `delta`) replacing scattered snapshot tools.
- **`smart_import`** — folder-aware mesh + PBR import (per-subfolder asset packs, shared atlases, multi-variant bundles).
- **`create_shell_material`** — dual render/export pipeline wrapper for any two materials or texture-built PBR pair (OpenPBR, Physical, Arnold, Octane, etc.).
- **`scatter_forest_pack`** — per-geometry footprint sizing for multi-variant Forest Pack scatters.
- **Spatial placement** — `create_object` / `clone_objects` ground-contact placement with rich tripback (`bbox`, `placement`, `groundContact`).
- **Tool Inspector** — `Tool Playground.bat` GUI for manual one-tool-at-a-time testing with full tripback.
- **Live smoke harness** — `run_tool_smoke`, `run_live_tool_smoke.py`, in-Max **MCP Smoke** macro.
- **Multi-Max** — **MCP Claim This Max** routes clients to the correct instance.
- **Agent skill** — bundled Max usage guide + MAXScript reference files; installer deploys automatically.
- **Docs** — user-facing README + [Advanced configuration](ADVANCED.md).

### Breaking changes (from 0.8.x)

- **`create_shell_material`** — new API: wrap existing materials by name or build from `texture_folder` + `render_material_class` / `export_material_class`. Old UberBitmap-only parameters removed.
- **Scene reads** — prefer `query_scene(action=…)` over removed `get_scene_snapshot` / legacy snapshot modules.
- **Standalone in-Max chat** — still experimental (WIP); external MCP recommended for production.

### Install / upgrade

```powershell
git pull
uv sync
uv run python install.py
```

Restart 3ds Max after install.

---

## [0.8.5] and earlier

Pre-1.0 development releases. See git history for details.
