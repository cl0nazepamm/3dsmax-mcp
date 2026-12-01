"""Lua snippets run inside Octane (through Studio's MCP endpoint or the headless job server).

Adapted from PowerOCS (powerocs/lua_jobs.py, commit a712e81).

Each snippet reads arg[1]..arg[n] and prints key=value lines. Under the job server
a global `job` exists (see data/job_server.lua); through Studio's MCP endpoint it
is nil, so the snippets check for it before reporting progress.
"""

from __future__ import annotations

from typing import Any

PICK_TARGET = """
local function pickTarget(sg)
  local top = sg:findNodes(octane.NT_RENDERTARGET, false)
  for _, rt in ipairs(top) do
    if rt:getInputNode(octane.P_MESH) then return rt end
  end
  if top[1] then return top[1] end
  local found = sg:findNodes(octane.NT_RENDERTARGET, true)
  for _, rt in ipairs(found) do
    if rt:getInputNode(octane.P_MESH) then return rt end
  end
  return found[1]
end
"""

STATUS = PICK_TARGET + """
local info = octane.apiinfo.getSystemInfo()
local sg = octane.project.getSceneGraph()
local span = sg:getAnimationTimeSpan()
local rt = pickTarget(sg)
print("version=" .. tostring(info.octaneVersionName or ""))
print("project=" .. tostring(octane.project.getCurrentProject() or ""))
print("loaded_from_package=" .. tostring(octane.project.loadedFromPackage()))
print("items=" .. #sg:getOwnedItems())
print("time_start=" .. span[1])
print("time_end=" .. span[2])
print("render_target=" .. (rt and rt.name or ""))
if rt then
  local film = rt:getInputNode(octane.P_FILM_SETTINGS)
  if film then
    local res = film:getPinValue(octane.P_RESOLUTION)
    if res then print("resolution=" .. table.concat(res, "x")) end
  end
end
print("devices=" .. octane.render.getDeviceCount())
"""

# arg[1] path, arg[2] "1" to replace a different, non-empty project.
LOAD = """
local path, replace = arg[1], arg[2] == "1"
local sg = octane.project.getSceneGraph()
local current = (octane.project.getCurrentProject() or ""):gsub("\\\\", "/"):lower()
if #sg:getOwnedItems() > 0 and current ~= path:gsub("\\\\", "/"):lower() and not replace then
  print("refused=the open project has " .. #sg:getOwnedItems() .. " items and is not this file")
  return 0
end
local missing = {}
local ok = octane.project.load(path, function(f) missing[#missing + 1] = f; return nil end)
print("loaded=" .. tostring(ok))
print("missing=" .. #missing)
for i = 1, math.min(#missing, 20) do print("missing_file=" .. missing[i]) end
sg = octane.project.getSceneGraph()
local span = sg:getAnimationTimeSpan()
print("items=" .. #sg:getOwnedItems())
print("time_start=" .. span[1])
print("time_end=" .. span[2])
"""

# Reads a file into a detached root graph. The open project is not touched and
# the graph is destroyed when the script ends. Scans .ocs for missing files first
# because importFromFile pops a file dialog per missing file even under --no-gui.
CHECK = PICK_TARGET + r"""
local path = arg[1]
if path:lower():match("%.ocs$") then
  local fh = io.open(path, "rb")
  if not fh then print("error=cannot read " .. path) return 1 end
  local text = fh:read("a")
  fh:close()
  local base = path:match("^(.*)[/\\]") or "."
  local function unescape(s)
    return (s:gsub("&lt;", "<"):gsub("&gt;", ">"):gsub("&quot;", '"'):gsub("&apos;", "'"):gsub("&amp;", "&"))
  end
  local missing, seen = {}, {}
  for name in text:gmatch([[<attr name=["']filename["'][^>]*>([^<]+)</attr>]]) do
    local file = unescape(name)
    if not seen[file] then
      seen[file] = true
      local full = file
      if not (file:match("^%a:[/\\]") or file:match("^[/\\][/\\]")) then full = base .. "/" .. file end
      if not octane.file.exists(full) then missing[#missing + 1] = file end
    end
  end
  if #missing > 0 then
    print("missing=" .. #missing)
    for i = 1, math.min(#missing, 20) do print("missing_file=" .. missing[i]) end
    print("skipped=not imported: Octane would ask for each missing file in a dialog")
    return 0
  end
end
local g = octane.nodegraph.createRootGraph("maxmcp check")
local version = g:importFromFile(arg[1])
local span = g:getAnimationTimeSpan()
print("version=" .. tostring(version))
print("items=" .. #g:getOwnedItems())
print("time_start=" .. span[1])
print("time_end=" .. span[2])
local rt = pickTarget(g)
print("render_target=" .. (rt and rt.name or ""))
local cam = rt and rt:getInputNode(octane.P_CAMERA)
if cam then
  for _, t in ipairs({span[1], span[2]}) do
    g:updateTime(t)
    local p = cam:getInputNode(octane.P_POSITION):getAttribute(octane.A_VALUE)
    print(string.format("camera_at_%.4f=%.6f %.6f %.6f", t, p[1], p[2], p[3]))
  end
end
"""

# One frame through Studio's MCP endpoint. Switches real-time mode off first
# because Studio+ 2027.1 Beta 1 crashes if render.start runs with real-time on.
RENDER_FRAME = PICK_TARGET + """
local out, t, samples, seconds, w, h, format = arg[1], tonumber(arg[2]), tonumber(arg[3]), tonumber(arg[4]), tonumber(arg[5]), tonumber(arg[6]), arg[7] or "png8"
local kinds = {
  png8 = octane.imageSaveType.PNG8,
  png16 = octane.imageSaveType.PNG16,
  exr16 = octane.imageSaveType.EXR16,
  exr32 = octane.imageSaveType.EXR,
}
local kind = kinds[format]
if not kind then print("error=unknown image format " .. tostring(format)) return 1 end
octane.render.setRealTime(false)
local sg = octane.project.getSceneGraph()
local rt = pickTarget(sg)
if not rt then print("error=no render target") return 0 end
local film = rt:getInputNode(octane.P_FILM_SETTINGS)
local before = film and film:getPinValue(octane.P_RESOLUTION)
if w > 0 and film then film:setPinValue(octane.P_RESOLUTION, {w, h}) end
sg:updateTime(t)
local t0 = octane.util.getCurrentMillis()
octane.render.start{ renderTargetNode = rt, maxSamples = samples, maxRenderTime = seconds }
print("seconds=" .. (octane.util.getCurrentMillis() - t0) / 1000)
print("saved=" .. tostring(octane.render.saveImage(out, kind, false)))
if w > 0 and film and before then film:setPinValue(octane.P_RESOLUTION, before) end
"""

# A frame range, for the job server. Arguments:
#   1 output folder   2 file name prefix   3 png8 | png16 | exr16 | exr32
#   4 first frame     5 last frame         6 step
#   7 the frame at time 0                  8 frames per second
#   9 max samples    10 max seconds per frame
#  11 width          12 height (0 keeps the file's resolution; restored afterwards)
RENDER_FRAMES = PICK_TARGET + """
local outDir, prefix, format = arg[1], arg[2], arg[3]
local first, last, step = tonumber(arg[4]), tonumber(arg[5]), tonumber(arg[6])
local startFrame, fps = tonumber(arg[7]), tonumber(arg[8])
local samples, seconds = tonumber(arg[9]), tonumber(arg[10])
local w, h = tonumber(arg[11]), tonumber(arg[12])
local kinds = {
  png8 = {octane.imageSaveType.PNG8, "png"},
  png16 = {octane.imageSaveType.PNG16, "png"},
  exr16 = {octane.imageSaveType.EXR16, "exr"},
  exr32 = {octane.imageSaveType.EXR, "exr"},
}
local kind = kinds[format]
if not kind then print("error=unknown image format " .. tostring(format)) return 1 end
octane.render.setRealTime(false)
local sg = octane.project.getSceneGraph()
local rt = pickTarget(sg)
if not rt then print("error=no render target") return 1 end
local film = rt:getInputNode(octane.P_FILM_SETTINGS)
local before = film and film:getPinValue(octane.P_RESOLUTION)
if w > 0 and film then film:setPinValue(octane.P_RESOLUTION, {w, h}) end
octane.file.createDirectory(outDir)

-- arg[13], when given, is the exact frames to render ("1,5,20"): a list need not be a range.
local frames = {}
if arg[13] and #arg[13] > 0 then
  for token in arg[13]:gmatch("[^,]+") do frames[#frames + 1] = tonumber(token) end
else
  for f = first, last, step do frames[#frames + 1] = f end
end
local done, lastPath, stopped = 0, "", nil
for i, f in ipairs(frames) do
  if job and job.cancelled() then stopped = "cancelled" break end
  sg:updateTime((f - startFrame) / fps)
  local t0 = octane.util.getCurrentMillis()
  octane.render.start{
    renderTargetNode = rt, maxSamples = samples, maxRenderTime = seconds,
    callback = function(r)
      if not job then return end
      job.progress{frame = f, index = i, frames = #frames, done = done, samples = r.samples,
                   maxSamples = r.maxSamples, renderTime = r.renderTime, samplesPerSecond = r.samplesSec,
                   last = lastPath}
      if job.cancelled() then
        stopped = "cancelled"
        octane.render.callbackStop()
      elseif job.timedOut() then
        stopped = "timed out"
        octane.render.callbackStop()
      end
    end,
  }
  if stopped then break end
  local path = string.format("%s/%s_%04d.%s", outDir, prefix, math.floor(f + 0.5), kind[2])
  if not octane.render.saveImage(path, kind[1], false) then
    print("error=could not save " .. path)
    stopped = "save failed"
    break
  end
  done = done + 1
  lastPath = path
  print(string.format("frame=%s %.2f %s", tostring(f), (octane.util.getCurrentMillis() - t0) / 1000, path))
  if job then job.progress{frame = f, index = i, frames = #frames, done = done, last = lastPath} end
end
if w > 0 and film and before then film:setPinValue(octane.P_RESOLUTION, before) end
print("done=" .. done)
print("frames=" .. #frames)
if stopped then print("stopped=" .. stopped) end
"""


def fields(output: str) -> dict[str, Any]:
    """'key=value' lines as a dict; a repeated key becomes a list."""
    out: dict[str, Any] = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(value)
        else:
            out[key] = value
    return out


# ---- Phase 2: send (into="new" and into="append") ---------------------------

# arg[1]: path (.orbx or .ocs)
# arg[2]: "1" to allow discarding an unrelated non-empty project
# arg[3]: JSON array of paths this link previously sent (allowed without discard=True)
SEND_NEW = PICK_TARGET + r"""
local path, discard, allowedJson = arg[1], arg[2] == "1", arg[3] or "[]"
local sg = octane.project.getSceneGraph()
local current = (octane.project.getCurrentProject() or "")
local currentNorm = current:gsub("\\", "/"):lower()
local pathNorm = path:gsub("\\", "/"):lower()
local curItems = #sg:getOwnedItems()

local allowed = {[pathNorm] = true}
local okDec, list = pcall(octane.json.decode, allowedJson)
if okDec and type(list) == "table" then
  for _, p in ipairs(list) do
    if type(p) == "string" and #p > 0 then
      allowed[p:gsub("\\", "/"):lower()] = true
    end
  end
end

if curItems > 0 and not allowed[currentNorm] and not discard then
  local projLabel = (#current > 0) and current or "(unsaved project)"
  print("refused=Studio has " .. projLabel .. " open with " .. curItems .. " items; ask before discarding it (pass discard=True to replace)")
  return 0
end

local missing = {}
local ok = octane.project.load(path, function(f) missing[#missing + 1] = f; return nil end)
print("loaded=" .. tostring(ok))
print("missing=" .. #missing)
for i = 1, math.min(#missing, 20) do print("missing_file=" .. missing[i]) end
sg = octane.project.getSceneGraph()
local items = sg:getOwnedItems()
local span = sg:getAnimationTimeSpan()
local rt = pickTarget(sg)
local summary = {}
for _, it in ipairs(items) do
  summary[#summary + 1] = { name = tostring(it.name or ""), type = tonumber(it.type) or 0, is_graph = it.isGraph == true }
end
print("project=" .. tostring(octane.project.getCurrentProject() or ""))
print("items=" .. #items)
print("time_start=" .. span[1])
print("time_end=" .. span[2])
print("render_target=" .. (rt and rt.name or ""))
print("imported_json=" .. octane.json.encode(summary))
"""


# arg[1]: path (.orbx or .ocs)
# arg[2]: JSON array of parts to import, or "" for all (skipping duplicate RT if sg already has one)
SEND_APPEND = PICK_TARGET + r"""
local path, partsJson = arg[1], arg[2] or ""
local sg = octane.project.getSceneGraph()
local beforeItems = #sg:getOwnedItems()
local hadRT = #sg:findNodes(octane.NT_RENDERTARGET, true) > 0

local parts = nil
if #partsJson > 0 then
  local okDec, decoded = pcall(octane.json.decode, partsJson)
  if okDec and type(decoded) == "table" and #decoded > 0 then
    parts = {}
    for _, p in ipairs(decoded) do parts[tostring(p):lower()] = true end
  end
end

local tmp = octane.nodegraph.createRootGraph("maxmcp_append_tmp")
local version = tmp:importFromFile(path)
local tmpItems = tmp:getOwnedItems()

local function classify(item)
  if item.isGraph then
    if item.type == octane.GT_GEOMETRYARCHIVE then return "geometry" end
    return "geometry"
  end
  local t = tonumber(item.type) or 0
  local name = tostring(item.name or "")
  if t == octane.NT_RENDERTARGET or t == octane.NT_POSTPROCESSING or t == octane.NT_RENDER_AOV_GROUP
     or t == octane.NT_OUTPUT_AOV_GROUP or t == octane.NT_IMAGER_CAMERA or t == octane.NT_FILM_SETTINGS
     or t == octane.NT_KERN_PATHTRACING or t == octane.NT_KERN_DIRECTLIGHTING or t == octane.NT_KERN_PMC
     or t == octane.NT_KERN_INFO or t == octane.NT_KERN_PHOTONTRACING then
    return "render_settings"
  end
  if t == octane.NT_CAM_THINLENS or t == octane.NT_CAM_UNIVERSAL or t == octane.NT_CAM_PANORAMIC
     or t == octane.NT_CAM_BAKING or t == octane.NT_CAM_OSL or t == octane.NT_CAM_SIMULATED_LENS then
    return "camera"
  end
  if t == octane.NT_ENV_TEXTURE or t == octane.NT_ENV_DAYLIGHT or t == octane.NT_ENV_PLANETARY
     or t == octane.NT_LIGHT_QUAD or t == octane.NT_LIGHT_SPHERE or t == octane.NT_LIGHT_VOLUME_SPOT
     or t == octane.NT_LIGHT_ANALYTIC or t == octane.NT_LIGHT_ANALYTIC_INTERNAL or t == octane.NT_LIGHT_DIRECTIONAL
     or t == octane.NT_TOON_POINT_LIGHT or t == octane.NT_TOON_DIRECTIONAL_LIGHT
     or t == octane.NT_EMIS_BLACKBODY or t == octane.NT_EMIS_TEXTURE or t == octane.NT_SUN_DIRECTION
     or name:match("^swLgt%-") then
    return "lights"
  end
  if t == octane.NT_GEO_MESH or t == octane.NT_GEO_GROUP or t == octane.NT_GEO_PLACEMENT
     or t == octane.NT_GEO_SCATTER or t == octane.NT_OBJECTLAYER_MAP or t == octane.NT_OBJECTLAYER
     or t == octane.NT_GEO_VOLUME or t == octane.NT_GEO_PLANE or t == octane.NT_GEO_OBJECT
     or t == octane.NT_GEO_DECAL or t == octane.NT_GEO_GAUSSIAN_SPLAT then
    return "geometry"
  end
  return "materials"
end

local wantRT = parts and (parts["render_settings"] or parts["render_target"])
local skippedRT = false
local selected = {}
for _, it in ipairs(tmpItems) do
  local cat = classify(it)
  local isRT = (not it.isGraph) and (tonumber(it.type) == octane.NT_RENDERTARGET)
  if isRT and hadRT and not wantRT then
    skippedRT = true
  elseif parts == nil or parts[cat] then
    selected[#selected + 1] = it
  end
end

local copied = {}
if #selected > 0 then
  if parts == nil and not skippedRT then
    sg:copyFromGraph(tmp)
    copied = selected
  else
    copied = sg:copyFrom(selected)
  end
end

local summary = {}
for _, it in ipairs(copied) do
  summary[#summary + 1] = { name = tostring(it.name or ""), type = tonumber(it.type) or 0, is_graph = it.isGraph == true }
end
local afterItems = #sg:getOwnedItems()
local span = sg:getAnimationTimeSpan()
local rt = pickTarget(sg)
print("version=" .. tostring(version))
print("project=" .. tostring(octane.project.getCurrentProject() or ""))
print("items_before=" .. beforeItems)
print("items_after=" .. afterItems)
print("imported_count=" .. #summary)
print("skipped_render_target=" .. tostring(skippedRT))
print("time_start=" .. span[1])
print("time_end=" .. span[2])
print("render_target=" .. (rt and rt.name or ""))
print("imported_json=" .. octane.json.encode(summary))
"""


# ---- GT_REFERENCE workspace send (keeps Studio in a clean .ocs, never trapped in .orbx) ----

# arg[1]: path to .orbx / .ocs file to reference
# arg[2]: reference node name (e.g. "test_oct_sauber" or "speaker")
# arg[3]: mode: "new" | "append" | "update"
# arg[4]: workspace .ocs path (loaded on mode=="new" so Studio starts in a clean .ocs, not inside .orbx)
# arg[5]: "1" to discard an unrelated non-empty project on mode=="new"
# arg[6]: JSON array of allowed project paths (this link's own workspace/exports)
# arg[7]: resolution width (0 to skip)
# arg[8]: resolution height (0 to skip)
# arg[9]: "1" when the caller itself passed discard=True: only then may mode=="new" start over a
#         workspace file that Octane saved (an "update" opens that file instead, never blanks it)
SEND_REFERENCE = PICK_TARGET + r"""
local path, refName, mode, wsPath = arg[1], arg[2], arg[3], arg[4]
local discard, allowedJson = arg[5] == "1", arg[6] or "[]"
local resW, resH = tonumber(arg[7]) or 0, tonumber(arg[8]) or 0
-- arg[5] lets the open project go (always, on our own headless Octane); only the caller's own
-- discard=True, arg[9], lets a workspace file that was saved with lookdev be started over.
local replaceWorkspace = arg[9] == "1"

local sg = octane.project.getSceneGraph()
local current = (octane.project.getCurrentProject() or "")
local currentNorm = current:gsub("\\", "/"):lower()
local curItems = #sg:getOwnedItems()
local wsNorm = (wsPath or ""):gsub("\\", "/"):lower()
local BLANK = "<?xml version='1.0' encoding='utf-8'?>\n<OCS2 version='15050000'>\n <graph id='1' type='1' name='Scene'/>\n</OCS2>\n"

-- True when the workspace file holds more than the blank scene a first send writes: Octane saved
-- it, so it carries the user's lookdev.
local function workspaceSaved()
  local fh = io.open(wsPath, "rb")
  if not fh then return false end
  local data = fh:read("*a") or ""
  fh:close()
  return #data > 0 and data ~= BLANK
end

local allowed = {}
if wsPath and #wsPath > 0 then allowed[wsPath:gsub("\\", "/"):lower()] = true end
local okDec, list = pcall(octane.json.decode, allowedJson)
if okDec and type(list) == "table" then
  for _, p in ipairs(list) do
    if type(p) == "string" and #p > 0 then
      allowed[p:gsub("\\", "/"):lower()] = true
    end
  end
end

-- An open project that is not one of this link's is the user's: it goes only with discard.
local function refuseOpenProject()
  if curItems > 0 and not allowed[currentNorm] and not discard then
    local projLabel = (#current > 0) and current or "(unsaved project)"
    print("refused=Studio has " .. projLabel .. " open with " .. curItems .. " items; ask before discarding it (pass discard=True to replace)")
    return true
  end
  return false
end

local function findRefByName(graph, name)
  for _, it in ipairs(graph:getOwnedItems()) do
    if it.isGraph and tonumber(it.type) == octane.GT_REFERENCE and tostring(it.name or "") == name then
      return it
    end
  end
  return nil
end

local function findGeoGroup(graph)
  -- Prefer "Max Sources", else the NT_GEO_GROUP wired to the render target's P_MESH
  for _, it in ipairs(graph:getOwnedItems()) do
    if (not it.isGraph) and tonumber(it.type) == octane.NT_GEO_GROUP and tostring(it.name or "") == "Max Sources" then
      return it
    end
  end
  local rt = pickTarget(graph)
  if rt then
    local mesh = rt:getInputNode(octane.P_MESH)
    if mesh and tonumber(mesh.type) == octane.NT_GEO_GROUP then return mesh end
  end
  return nil
end

local function connectRefToGeoGroup(geoGrp, ref)
  local outs = ref:getOutputNodes()
  local geoOut = nil
  for _, o in ipairs(outs) do
    if tonumber(o.type) == octane.NT_OUT_GEOMETRY or tonumber(o.type) == 30012 then
      geoOut = o
      break
    end
  end
  geoOut = geoOut or outs[1]
  if not geoOut then return false end
  local count = tonumber(geoGrp:getAttribute(octane.A_PIN_COUNT)) or 0
  -- Check if already connected
  for i = 1, count do
    if geoGrp:getConnectedNodeIx(i) == geoOut then return true end
  end
  geoGrp:setAttribute(octane.A_PIN_COUNT, count + 1, true)
  geoGrp:connectToIx(count + 1, geoOut, true)
  return true
end

-- In-place update when updating an existing reference node in the open scene
if mode == "update" then
  local existing = findRefByName(sg, refName)
  if not existing then
    if currentNorm == wsNorm and curItems > 0 then
      -- The workspace is already open with live items (saved or not): keep it and put the
      -- reference back beside what is there instead of starting over.
      mode = "append"
    elseif workspaceSaved() then
      -- The reference is not in the open scene, and its workspace was saved with lookdev: that
      -- file is where the reference goes back, never started over.
      if currentNorm ~= wsNorm then
        if refuseOpenProject() then return 0 end
        if not octane.project.load(wsPath, function() return nil end) then
          print("loaded=false")
          return 0
        end
        sg = octane.project.getSceneGraph()
        existing = findRefByName(sg, refName)
      end
      -- Renamed or deleted in Octane: a new reference node goes in beside what is there.
      if not existing then mode = "append" end
    end
  end
  if existing then
    existing:setAttribute(octane.A_EXTERNAL_REFERENCE_PATH, path, false)
    existing:setAttribute(octane.A_LOAD_REFERENCE, true, true)
    if existing:hasAttribute(octane.A_RELOAD) then
      existing:setAttribute(octane.A_RELOAD, true, true)
    end
    local geoGrp = findGeoGroup(sg)
    if geoGrp then connectRefToGeoGroup(geoGrp, existing) end
    local span = sg:getAnimationTimeSpan()
    local rt = pickTarget(sg)
    local items = sg:getOwnedItems()
    local summary = {}
    for _, it in ipairs(items) do
      summary[#summary + 1] = { name = tostring(it.name or ""), type = tonumber(it.type) or 0, is_graph = it.isGraph == true }
    end
    print("loaded=true")
    print("action=updated")
    print("ref_node=" .. refName)
    print("project=" .. tostring(octane.project.getCurrentProject() or ""))
    print("items=" .. #items)
    print("time_start=" .. span[1])
    print("time_end=" .. span[2])
    print("render_target=" .. (rt and rt.name or ""))
    print("imported_json=" .. octane.json.encode(summary))
    return 0
  end
  -- No reference node and no saved workspace to bring it back into: start the workspace
  if mode == "update" then mode = "new" end
end

if mode == "new" then
  if refuseOpenProject() then return 0 end
  if workspaceSaved() and not replaceWorkspace then
    print("refused_kind=workspace")
    print("refused=" .. wsPath .. " is a saved Octane workspace: a new send would start it over and lose its lookdev")
    return 0
  end
  -- Load a clean blank .ocs workspace so Studio is NEVER trapped inside an .orbx package
  local fh = assert(io.open(wsPath, "wb"))
  fh:write(BLANK)
  fh:close()
  local okLoad = octane.project.load(wsPath, function() return nil end)
  if not okLoad then
    print("loaded=false")
    return 0
  end
  sg = octane.project.getSceneGraph()

  local ref = octane.nodegraph.create{ type = octane.GT_REFERENCE, name = refName, graphOwner = sg }
  ref:setAttribute(octane.A_EXTERNAL_REFERENCE_PATH, path, false)
  ref:setAttribute(octane.A_LOAD_REFERENCE, true, true)
  ref.position = { 0, 0 }

  local geoGrp = octane.node.create{ type = octane.NT_GEO_GROUP, name = "Max Sources", graphOwner = sg }
  geoGrp.position = { 0, 120 }
  geoGrp:setAttribute(octane.A_PIN_COUNT, 0, true)
  connectRefToGeoGroup(geoGrp, ref)

  local rt = octane.node.create{ type = octane.NT_RENDERTARGET, name = "Studio Render Target", graphOwner = sg }
  rt.position = { 0, 240 }
  rt:connectTo(octane.P_MESH, geoGrp, true)
  if resW > 0 and resH > 0 then
    local film = rt:getInputNode(octane.P_FILM_SETTINGS)
    if film then film:setPinValue(octane.P_RESOLUTION, { resW, resH }) end
  end

  -- Copy camera and environment from inside the reference so Studio starts framed & lit like Max
  local refRTs = ref:findNodes(octane.NT_RENDERTARGET, true)
  if refRTs[1] then
    local srcCam = refRTs[1]:getInputNode(octane.P_CAMERA)
    if srcCam then
      local camCopy = sg:copyItemTree(srcCam)
      camCopy.position = { -220, 120 }
      rt:connectTo(octane.P_CAMERA, camCopy, true)
    end
    local srcEnv = refRTs[1]:getInputNode(octane.P_ENVIRONMENT)
    if srcEnv then
      local envCopy = sg:copyItemTree(srcEnv)
      envCopy.position = { 220, 120 }
      rt:connectTo(octane.P_ENVIRONMENT, envCopy, true)
    end
  end

  local items = sg:getOwnedItems()
  local span = sg:getAnimationTimeSpan()
  local summary = {}
  for _, it in ipairs(items) do
    summary[#summary + 1] = { name = tostring(it.name or ""), type = tonumber(it.type) or 0, is_graph = it.isGraph == true }
  end
  print("loaded=true")
  print("action=created")
  print("ref_node=" .. refName)
  print("project=" .. tostring(octane.project.getCurrentProject() or ""))
  print("items=" .. #items)
  print("time_start=" .. span[1])
  print("time_end=" .. span[2])
  print("render_target=" .. rt.name)
  print("imported_json=" .. octane.json.encode(summary))
  return 0
end

-- mode == "append": add a GT_REFERENCE node beside what is open (or update if same refName exists)
local beforeItems = #sg:getOwnedItems()
local ref = findRefByName(sg, refName)
local action = "updated"
if ref then
  ref:setAttribute(octane.A_EXTERNAL_REFERENCE_PATH, path, false)
  ref:setAttribute(octane.A_LOAD_REFERENCE, true, true)
  if ref:hasAttribute(octane.A_RELOAD) then
    ref:setAttribute(octane.A_RELOAD, true, true)
  end
else
  action = "appended"
  -- Space new reference nodes horizontally so they don't stack on top of each other
  local refCount = 0
  for _, it in ipairs(sg:getOwnedItems()) do
    if it.isGraph and tonumber(it.type) == octane.GT_REFERENCE then refCount = refCount + 1 end
  end
  ref = octane.nodegraph.create{ type = octane.GT_REFERENCE, name = refName, graphOwner = sg }
  ref:setAttribute(octane.A_EXTERNAL_REFERENCE_PATH, path, false)
  ref:setAttribute(octane.A_LOAD_REFERENCE, true, true)
  ref.position = { refCount * 220, 0 }
end

local geoGrp = findGeoGroup(sg)
local wired = false
if geoGrp then
  wired = connectRefToGeoGroup(geoGrp, ref)
end

local items = sg:getOwnedItems()
local span = sg:getAnimationTimeSpan()
local rt = pickTarget(sg)
local summary = { { name = refName, type = octane.GT_REFERENCE, is_graph = true } }
print("loaded=true")
print("action=" .. action)
print("ref_node=" .. refName)
print("wired=" .. tostring(wired))
print("project=" .. tostring(octane.project.getCurrentProject() or ""))
print("items_before=" .. beforeItems)
print("items_after=" .. #items)
print("imported_count=1")
print("skipped_render_target=true")
print("time_start=" .. span[1])
print("time_end=" .. span[2])
print("render_target=" .. (rt and rt.name or ""))
print("imported_json=" .. octane.json.encode(summary))
"""



# ---- Phase 4: inspect live Octane scene for compare -------------------------

INSPECT_SCENE = PICK_TARGET + r"""
local sg = octane.project.getSceneGraph()
local rt = pickTarget(sg)

local function safePinVal(node, pinName)
  local ok, v = pcall(function() return node:getPinValue(pinName) end)
  if ok then return v end
  return nil
end

local function safeAttr(node, attrId)
  local ok, v = pcall(function() return node:getAttribute(attrId) end)
  if ok then return v end
  return nil
end

local rtInfo = {}
local camInfo = nil
if rt then
  rtInfo.name = tostring(rt.name or "")
  local film = rt:getInputNode(octane.P_FILM_SETTINGS)
  if film then
    local res = safePinVal(film, octane.P_RESOLUTION)
    if type(res) == "table" then rtInfo.resolution = {res[1], res[2]} end
  end
  local kern = rt:getInputNode(octane.P_KERNEL)
  if kern then
    rtInfo.kernel_type = tonumber(kern.type) or 0
    local kNames = {
      [octane.NT_KERN_DIRECTLIGHTING] = "directlighting",
      [octane.NT_KERN_PATHTRACING] = "pathtracing",
      [octane.NT_KERN_PMC] = "pmc",
      [octane.NT_KERN_INFO] = "info",
      [octane.NT_KERN_PHOTONTRACING] = "photontracing",
    }
    rtInfo.kernel = kNames[kern.type] or tostring(kern.name or kern.type)
    local ms = safePinVal(kern, octane.P_MAX_SAMPLES)
    if ms ~= nil then rtInfo.max_samples = tonumber(ms) end
  end
  local cam = rt:getInputNode(octane.P_CAMERA)
  if cam then
    camInfo = {
      name = tostring(cam.name or ""),
      type = tonumber(cam.type) or 0,
      position = safePinVal(cam, octane.P_POSITION),
      target = safePinVal(cam, octane.P_TARGET),
      up = safePinVal(cam, octane.P_UP),
      fov = safePinVal(cam, octane.P_FOV),
    }
  end
end

local matTypes = {
  [octane.NT_MAT_DIFFUSE] = "NT_MAT_DIFFUSE",
  [octane.NT_MAT_GLOSSY] = "NT_MAT_GLOSSY",
  [octane.NT_MAT_SPECULAR] = "NT_MAT_SPECULAR",
  [octane.NT_MAT_MIX] = "NT_MAT_MIX",
  [octane.NT_MAT_METAL] = "NT_MAT_METAL",
  [octane.NT_MAT_UNIVERSAL] = "NT_MAT_UNIVERSAL",
  [octane.NT_MAT_STANDARD_SURFACE] = "NT_MAT_STANDARD_SURFACE",
  [octane.NT_MAT_OPEN_PBR_SURFACE] = "NT_MAT_OPEN_PBR_SURFACE",
  [octane.NT_MAT_TOON] = "NT_MAT_TOON",
  [octane.NT_MAT_HAIR] = "NT_MAT_HAIR",
  [octane.NT_MAT_PORTAL] = "NT_MAT_PORTAL",
  [octane.NT_MAT_SHADOW_CATCHER] = "NT_MAT_SHADOW_CATCHER",
  [octane.NT_MAT_COMPOSITE] = "NT_MAT_COMPOSITE",
}

local lightTypes = {
  [octane.NT_LIGHT_QUAD] = "NT_LIGHT_QUAD",
  [octane.NT_LIGHT_SPHERE] = "NT_LIGHT_SPHERE",
  [octane.NT_LIGHT_VOLUME_SPOT] = "NT_LIGHT_VOLUME_SPOT",
  [octane.NT_LIGHT_ANALYTIC] = "NT_LIGHT_ANALYTIC",
  [octane.NT_LIGHT_DIRECTIONAL] = "NT_LIGHT_DIRECTIONAL",
  [octane.NT_TOON_POINT_LIGHT] = "NT_TOON_POINT_LIGHT",
  [octane.NT_TOON_DIRECTIONAL_LIGHT] = "NT_TOON_DIRECTIONAL_LIGHT",
}

local function readColorOrFloatPin(node, pinName)
  local inp = nil
  local okIn, resIn = pcall(function() return node:getInputNode(pinName) end)
  if okIn then inp = resIn end
  if inp then
    if inp.type == octane.NT_TEX_RGB then
      return safeAttr(inp, octane.A_VALUE)
    elseif inp.type == octane.NT_TEX_FLOAT then
      local v = safeAttr(inp, octane.A_VALUE)
      if type(v) == "table" then return v[1] end
      return v
    end
  end
  local v = safePinVal(node, pinName)
  if type(v) == "table" and #v == 1 then return v[1] end
  return v
end

local materials = {}
local lights = {}
local items = sg:getOwnedItems()
for _, it in ipairs(items) do
  if not it.isGraph then
    local t = tonumber(it.type) or 0
    if matTypes[t] then
      local pins = {}
      for _, pn in ipairs({"albedo", "diffuse", "roughness", "metallic", "specular", "ior", "opacity"}) do
        if it:hasPin(pn) then
          local v = readColorOrFloatPin(it, pn)
          if v ~= nil then pins[pn] = v end
        end
      end
      materials[#materials + 1] = { name = tostring(it.name or ""), type = matTypes[t], pins = pins }
    elseif lightTypes[t] then
      local entry = { name = tostring(it.name or ""), type = lightTypes[t] }
      local em = it:hasPin("emission") and it:getInputNode("emission") or nil
      if em then
        entry.power = safePinVal(em, "power")
        entry.temperature = safePinVal(em, "temperature")
      end
      lights[#lights + 1] = entry
    end
  end
end

-- Also read light scatters (Sct-<light>) for world position
for _, sc in ipairs(sg:findNodes(octane.NT_GEO_SCATTER, true)) do
  local geoIn = sc:getInputNode(octane.P_GEOMETRY)
  if geoIn and lightTypes[tonumber(geoIn.type) or 0] then
    local mats = safeAttr(sc, octane.A_TRANSFORMS)
    local pos = nil
    if type(mats) == "table" and type(mats[1]) == "table" then
      local m = mats[1]
      if type(m[1]) == "table" then
        pos = {m[1][4], m[2][4], m[3][4]}
      elseif #m >= 12 then
        pos = {m[4], m[8], m[12]}
      end
    end
    local em = geoIn:hasPin("emission") and geoIn:getInputNode("emission") or nil
    lights[#lights + 1] = {
      name = tostring(sc.name or ""),
      type = lightTypes[tonumber(geoIn.type) or 0],
      position = pos,
      power = em and safePinVal(em, "power") or nil,
    }
  end
end

print(octane.json.encode({
  render_target = rtInfo,
  camera = camInfo,
  materials = materials,
  lights = lights,
  item_count = #items,
}))
"""


# ---- Phase 5: export live XML and apply non-atomic sync operations ----------

# arg[1]: path to write the current scene graph's OCS2 XML (avoids stdout size limits)
EXPORT_SG_XML = r"""
local outPath = arg[1]
local sg = octane.project.getSceneGraph()
local xml = sg:exportToString()
local fh, err = io.open(outPath, "wb")
if not fh then error("cannot write " .. tostring(outPath) .. ": " .. tostring(err)) end
fh:write(xml)
fh:close()
print("bytes=" .. #xml)
"""

# arg[1]: path to JSON plan file {fresh_ocs, changes, added, removed, remove}
SYNC_APPLY = r"""
local planPath = arg[1]
local fh = assert(io.open(planPath, "rb"))
local plan = octane.json.decode(fh:read("a"))
fh:close()

local sg = octane.project.getSceneGraph()

local function findUnique(graph, name, typeId)
  local found = {}
  for _, it in ipairs(graph:getOwnedItems()) do
    if (not it.isGraph) and tostring(it.name or "") == name and tonumber(it.type) == tonumber(typeId) then
      found[#found + 1] = it
    end
  end
  if #found == 1 then return found[1], nil end
  if #found == 0 then return nil, "node not found in Octane" end
  return nil, "ambiguous: " .. #found .. " matching nodes in Octane"
end

local applied = {}
local skipped = {}

-- 1. Apply pin/attribute changes non-atomically (each isolated in pcall)
for _, ch in ipairs(plan.changes or {}) do
  local ok, err = pcall(function()
    local node, ferr = findUnique(sg, ch.node, ch.type_id)
    if not node then error(ferr) end
    local spec = ch.spec
    local cur = node
    for _, pinName in ipairs(spec.pin_chain or {}) do
      local nxt = cur:getInputNode(pinName)
      if not nxt then error("pin '" .. pinName .. "' is not connected") end
      cur = nxt
    end
    if spec.kind == "attr_float" then
      local vals = spec.values
      local v = (#vals == 1) and vals[1] or vals
      cur:setAttribute(spec.attr, v, true)
    elseif spec.kind == "attr_int" then
      local vals = spec.values
      local v = (#vals == 1) and vals[1] or vals
      cur:setAttribute(spec.attr, v, true)
    elseif spec.kind == "attr_bool" then
      cur:setAttribute(spec.attr, spec.value == true, true)
    elseif spec.kind == "attr_string" then
      cur:setAttribute(spec.attr, tostring(spec.value or ""), true)
      if spec.attr == "filename" and cur:hasAttribute(octane.A_RELOAD) then
        cur:setAttribute(octane.A_RELOAD, true, true)
      end
    elseif spec.kind == "attr_matrices" then
      local mats = {}
      for i, m in ipairs(spec.matrices or {}) do
        mats[i] = {
          {m[1], m[2], m[3], m[4]},
          {m[5], m[6], m[7], m[8]},
          {m[9], m[10], m[11], m[12]},
        }
      end
      cur:setAttribute(octane.A_TRANSFORMS, mats, true)
    elseif spec.kind == "attr_value" then
      local vals = spec.values
      local v = (#vals == 1) and vals[1] or vals
      cur:setAttribute(spec.attr, v, true)
    elseif spec.kind == "connect" then
      local target, terr = findUnique(sg, spec.target_name, spec.target_type)
      if not target then error("target " .. tostring(spec.target_name) .. ": " .. terr) end
      cur:connectTo(spec.pin, target, true)
    else
      error("unsupported spec kind: " .. tostring(spec.kind))
    end
  end)
  if ok then
    applied[#applied + 1] = { node = ch.node, type = ch.type, pin = ch.pin, before = ch.before, after = ch.after }
  else
    skipped[#skipped + 1] = { node = ch.node, type = ch.type, pin = ch.pin, reason = tostring(err) }
  end
end

-- 2. Import added top-level nodes from fresh_ocs
local addedDone = {}
if #(plan.added or {}) > 0 and plan.fresh_ocs and #plan.fresh_ocs > 0 then
  local tmp = octane.nodegraph.createRootGraph("maxmcp_sync_add")
  tmp:importFromFile(plan.fresh_ocs)
  local toCopy = {}
  local meta = {}
  for _, add in ipairs(plan.added) do
    local src, serr = findUnique(tmp, add.node, add.type_id)
    if src then
      toCopy[#toCopy + 1] = src
      meta[#meta + 1] = add
    else
      skipped[#skipped + 1] = { node = add.node, type = add.type, pin = nil, reason = "add: " .. tostring(serr) }
    end
  end
  if #toCopy > 0 then
    local rootGeo = nil
    for _, g in ipairs(sg:findNodes(octane.NT_GEO_GROUP, false)) do
      if g.name == "Root Geometry Group" then rootGeo = g break end
    end
    for i, src in ipairs(toCopy) do
      local ok, res = pcall(function() return sg:copyItemTree(src) end)
      if ok and res then
        addedDone[#addedDone + 1] = { node = meta[i].node, type = meta[i].type }
        -- Connect newly added scatter into Root Geometry Group if available
        if rootGeo and tonumber(res.type) == octane.NT_GEO_SCATTER then
          pcall(function()
            local count = rootGeo:getAttribute(octane.A_PIN_COUNT) or 0
            rootGeo:setAttribute(octane.A_PIN_COUNT, count + 1, true)
            rootGeo:connectToIx(count + 1, res, true)
          end)
        end
      else
        skipped[#skipped + 1] = { node = meta[i].node, type = meta[i].type, pin = nil, reason = tostring(res) }
      end
    end
  end
end

-- 3. Remove nodes deleted in Max (ONLY when plan.remove == true)
local removedDone = {}
if plan.remove == true then
  for _, rem in ipairs(plan.removed or {}) do
    local ok, err = pcall(function()
      local node, ferr = findUnique(sg, rem.node, rem.type_id)
      if not node then error(ferr) end
      node:destroy()
    end)
    if ok then
      removedDone[#removedDone + 1] = { node = rem.node, type = rem.type }
    else
      skipped[#skipped + 1] = { node = rem.node, type = rem.type, pin = nil, reason = "remove: " .. tostring(err) }
    end
  end
end

print(octane.json.encode({
  applied = applied,
  added = addedDone,
  removed = removedDone,
  skipped = skipped,
}))
"""
