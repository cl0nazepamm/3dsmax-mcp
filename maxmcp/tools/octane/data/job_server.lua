-- job_server.lua  --  keeps a windowless Octane Standalone alive and runs Lua jobs in it.
-- Copied from PowerOCS (powerocs/data/job_server.lua, commit a712e81).
--
--   octane-cli.exe --no-gui --script job_server.lua -a <queue folder> -a <idle seconds>
--
-- With --no-gui, Octane quits when its script ends, and its MCP server refuses calls
-- while a script runs ("A script is already running", Octane 2027.1 Beta 1). So this
-- script is the server: _headless.py writes jobs as files and reads the results.
--
-- <queue>/jobs/<id>.json      {"script": "...", "args": ["..."], "timeout": 600}
-- <queue>/results/<id>.json   {"id", "ok", "exitCode", "error", "output", "truncated",
--                              "seconds", "cancelled"}
-- <queue>/cancel/<id>         asks the running job to stop
-- <queue>/stop                ends the server after the current job
-- <queue>/state.json          rewritten about twice a second: version, current job,
--                              progress, loaded project, jobs done
--
-- A job runs like an octane_lua call: its own globals, arg[1]..arg[n], print captured,
-- and an optional integer return value as exitCode. It also sees `job`:
--   job.progress(table)   shown in state.json while the job runs
--   job.cancelled()       true once cancel/<id> exists
--   job.timedOut()        true once the job's timeout has passed
-- The server ends after <idle seconds> without a job.

local dir = (arg[1] or ""):gsub("\\", "/")
local idleLimit = (tonumber(arg[2]) or 1800) * 1000
if dir == "" then error("usage: job_server.lua <queue folder> [idle seconds]") end

local now = octane.util.getCurrentMillis
local json = octane.json

local function join(...) return table.concat({...}, "/") end

local function exists(path)
  local f = io.open(path, "rb")
  if f then f:close() return true end
  return false
end

local function readAll(path)
  local f = io.open(path, "rb")
  if not f then return nil end
  local text = f:read("a")
  f:close()
  return text
end

-- Readers never see a half-written file: write beside it, then rename.
local function writeAll(path, text)
  local tmp = path .. ".tmp"
  local f = assert(io.open(tmp, "wb"))
  f:write(text)
  f:close()
  os.remove(path)
  assert(os.rename(tmp, path))
end

for _, sub in ipairs({"jobs", "results", "cancel"}) do octane.file.createDirectory(join(dir, sub)) end

local info = octane.apiinfo.getSystemInfo()
local state = {
  version = info.octaneVersionName,
  versionNumber = info.octaneVersionNumber,
  devices = octane.render.getDeviceCount(),
  idleSeconds = idleLimit / 1000,
  started = os.time(),
  jobsDone = 0,
  project = "",
}

local lastBeat = 0
local function beat(force)
  local t = now()
  if not force and t - lastBeat < 500 then return end
  lastBeat = t
  state.heartbeat = os.time()
  writeAll(join(dir, "state.json"), json.encode(state))
end

local function runJob(id, request)
  local out, bytes, cut = {}, 0, false
  local env = setmetatable({}, {__index = _G})
  env.print = function(...)
    local parts = {}
    for i = 1, select("#", ...) do parts[i] = tostring((select(i, ...))) end
    local line = table.concat(parts, "\t")
    if bytes + #line > 1048576 then cut = true return end
    out[#out + 1] = line
    bytes = bytes + #line + 1
  end
  local args = {[0] = id}
  for i, v in ipairs(request.args or {}) do args[i] = tostring(v) end
  env.arg = args

  local started = now()
  local deadline = started + (tonumber(request.timeout) or 600) * 1000
  local cancelPath = join(dir, "cancel", id)
  env.job = {
    id = id,
    cancelled = function() return exists(cancelPath) end,
    timedOut = function() return now() > deadline end,
    progress = function(p) state.progress = p beat() end,
  }
  state.job = id
  state.jobStarted = os.time()
  state.progress = nil
  beat(true)

  -- Stops runaway Lua (an endless loop) once the timeout has passed. A blocking call
  -- such as octane.render.start is not interrupted: its callback has to check job.timedOut().
  debug.sethook(function()
    if now() > deadline then error("job timed out", 2) end
    beat()
  end, "", 1000000)
  local ok, value
  local fn, err = load(request.script or "", "=" .. id, "t", env)
  if fn then
    ok, value = xpcall(fn, debug.traceback)
  else
    ok, value = false, err
  end
  debug.sethook()

  local result = {
    id = id,
    ok = ok,
    output = table.concat(out, "\n"),
    truncated = cut,
    seconds = (now() - started) / 1000,
    cancelled = exists(cancelPath),
  }
  if ok then result.exitCode = math.tointeger(value) or 0 else result.error = tostring(value) end
  writeAll(join(dir, "results", id .. ".json"), json.encode(result))
  os.remove(cancelPath)
  state.job = nil
  state.jobStarted = nil
  state.progress = nil
  state.jobsDone = state.jobsDone + 1
  state.project = octane.project.getCurrentProject() or ""
  beat(true)
end

local function nextJob()
  local files = octane.file.listDirectory(join(dir, "jobs"), true, false, true, false, "*.json")
  if #files == 0 then return nil end
  table.sort(files)
  local path = files[1]:gsub("\\", "/")
  local id = path:match("([^/]+)%.json$")
  local text = readAll(path)
  os.remove(path)
  return id, text
end

print("maxmcp Octane job server: " .. dir .. " (" .. state.version .. ")")
beat(true)
local lastWork = now()
while true do
  if exists(join(dir, "stop")) then
    os.remove(join(dir, "stop"))
    state.stopping = "asked to stop"
    break
  end
  local id, text = nextJob()
  if id then
    local request, err = json.tryDecode(text or "")
    if type(request) ~= "table" then
      writeAll(join(dir, "results", id .. ".json"),
               json.encode({id = id, ok = false, error = "unreadable job file: " .. tostring(err), output = ""}))
    else
      local ok, err2 = pcall(runJob, id, request)
      if not ok then
        state.lastError = tostring(err2)
        state.job = nil
        state.progress = nil
      end
    end
    lastWork = now()
  elseif now() - lastWork > idleLimit then
    state.stopping = "idle for " .. math.floor(idleLimit / 1000) .. " s"
    break
  else
    -- Also lets Octane handle its own events between jobs.
    octane.gui.dispatchGuiEvents(100)
    beat()
  end
end
state.job = nil
state.stopped = os.time()
beat(true)
print("maxmcp Octane job server stopped: " .. state.stopping)
