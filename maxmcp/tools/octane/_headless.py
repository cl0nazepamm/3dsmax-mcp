"""A windowless Octane Standalone that maxmcp starts, feeds and stops.

Adapted from PowerOCS (powerocs/headless.py, commit a712e81).
Process, GPU, JSON and job-id helpers live in _runner.py.
"""

from __future__ import annotations

import glob
import os
import re
import tempfile
import time
from typing import Any, Callable, Optional, Sequence

from . import _lua_jobs as lua_jobs
from . import _runner as runner

QUEUE = os.path.join(tempfile.gettempdir(), "3dsmax-mcp", "octane-headless")
SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "job_server.lua")
SEARCH = (r"C:\Program Files\OTOY\*\octane-cli.exe",)
FORMATS = ("png8", "png16", "exr16", "exr32")
BUSY_GPU_PERCENT = runner.BUSY_GPU_PERCENT


class HeadlessError(RuntimeError):
    pass


# A job id is joined into the queue's folders, so it is a plain name and never a path. The ids
# submit() makes have the second, stricter form: start() clears only files named like them.
_JOB_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
_OWN_JOB = re.compile(r"\d{19}-[a-z0-9]+-[0-9a-f]{6}")


def _job_name(job_id: Any) -> str:
    if not isinstance(job_id, str) or not _JOB_NAME.fullmatch(job_id):
        raise HeadlessError(f"not a headless job id: {job_id!r}")
    return job_id


# ---- finding Octane ---------------------------------------------------------

def _version_key(path: str) -> tuple[int, int, int, int]:
    """Sort key from the install folder: newest version first, release over beta over alpha."""
    folder = os.path.basename(os.path.dirname(path))
    found = re.search(r"(\d{4})[._ ](\d+)", folder)
    major, minor = (int(found.group(1)), int(found.group(2))) if found else (0, 0)
    stage = re.search(r"(alpha|beta)[ _]*(\d*)", folder, re.I)
    rank = (0 if stage.group(1).lower() == "alpha" else 1, int(stage.group(2) or 0)) if stage else (2, 0)
    return (major, minor) + rank


def find_executables() -> list[str]:
    """Every octane-cli.exe in the usual install folders, newest first."""
    found: set[str] = set()
    for pattern in SEARCH:
        found.update(os.path.normpath(p) for p in glob.glob(pattern))
    return sorted(found, key=_version_key, reverse=True)


def find_executable() -> Optional[str]:
    found = find_executables()
    return found[0] if found else None


def manifest_timing(ocs_path: str) -> tuple[float, float, Optional[tuple[int, int]]]:
    """(fps, frame at time 0, (first, last) or None) from the manifest beside a file."""
    manifest = runner.read_json(ocs_path + ".json") or {}
    fps = float(manifest.get("fps") or 30.0)
    if "start_frame" in manifest:            # written by bake
        frames = manifest.get("frames") or [manifest["start_frame"]] * 2
        return fps, float(manifest["start_frame"]), (int(frames[0]), int(frames[-1]))
    if "frame" in manifest:                  # written by export
        f = float(manifest["frame"])
        return fps, f, (int(f), int(f))
    return fps, 0.0, None


class Headless:
    def __init__(self, queue: str = QUEUE) -> None:
        self.queue = os.path.abspath(queue or QUEUE)

    def _path(self, *parts: str) -> str:
        return os.path.join(self.queue, *parts)

    # ---- the process --------------------------------------------------------

    def process(self) -> Optional[dict[str, Any]]:
        """What start() recorded about the process, or None."""
        return runner.read_json(self._path("process.json"))

    def running(self) -> bool:
        proc = self.process()
        if not proc:
            return False
        image = runner.process_image(proc["pid"])
        return bool(image) and os.path.normcase(image) == os.path.normcase(proc["executable"])

    def state(self) -> Optional[dict[str, Any]]:
        """state.json as the server last wrote it, with its age in seconds, or None."""
        path = self._path("state.json")
        data = runner.read_json(path)
        if data is not None:
            try:
                data["age"] = round(time.time() - os.path.getmtime(path), 1)
            except OSError:
                data["age"] = None
        return data

    def log_tail(self, lines: int = 12) -> list[str]:
        try:
            with open(self._path("octane.log"), encoding="utf-8", errors="replace") as fh:
                return [line.rstrip() for line in fh.readlines()[-lines:]]
        except OSError:
            return []

    def status(self) -> dict[str, Any]:
        proc = self.process() or {}
        running = self.running()
        state = self.state() if running else None
        jobs_dir = self._path("jobs")
        queued = sorted(f[:-5] for f in os.listdir(jobs_dir) if f.endswith(".json")) if os.path.isdir(jobs_dir) else []
        out: dict[str, Any] = {
            "running": running,
            "ready": bool(running and state and state.get("started", 0) >= proc.get("started", 0) - 2),
            "pid": proc.get("pid") if running else None,
            "executable": proc.get("executable"),
            "queue": self.queue,
            "queued": queued,
        }
        if state:
            out.update({
                "version": state.get("version"),
                "devices": state.get("devices"),
                "job": state.get("job"),
                "progress": state.get("progress"),
                "project": state.get("project"),
                "jobs_done": state.get("jobsDone"),
                "heartbeat_age": state.get("age"),
                "idle_seconds": state.get("idleSeconds"),
                "last_error": state.get("lastError"),
            })
        return out

    def start(
        self,
        executable: Optional[str] = None,
        gpus: Optional[Sequence[int]] = None,
        idle_minutes: float = 30.0,
        wait: float = 0.0,
        pump: Optional[Callable[[float], None]] = None,
    ) -> dict[str, Any]:
        """Launch octane-cli with the job server. Returns status(); with wait, once it answers."""
        if self.running():
            st = self.status()
            if st["ready"] or wait <= 0:
                return st
            deadline = time.time() + wait
            while time.time() < deadline:
                st = self.status()
                if st["ready"]:
                    return st
                if not st["running"]:
                    break
                (pump or time.sleep)(0.25)
            return st
        executable = executable or find_executable()
        if not executable or not os.path.isfile(executable):
            raise HeadlessError(
                "no octane-cli.exe found; install Octane Standalone / Studio or pass its octane-cli.exe"
            )
        for sub in ("jobs", "results", "cancel"):
            os.makedirs(self._path(sub), exist_ok=True)
        for sub in ("jobs", "cancel"):
            for name in os.listdir(self._path(sub)):
                # Only what an earlier server left: a queue folder is the caller's to name, and
                # anything else in it is not ours to delete.
                if not _OWN_JOB.fullmatch(name[:-5] if sub == "jobs" and name.endswith(".json") else name):
                    continue
                try:
                    os.remove(self._path(sub, name))
                except OSError:
                    pass
        for name in ("stop", "state.json"):
            p = self._path(name)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        args = [executable, "--no-gui", "--script", SERVER, "-a", self.queue, "-a", str(int(idle_minutes * 60))]
        for gpu in gpus or ():
            args += ["-g", str(int(gpu))]
        pid = runner.spawn_detached(args, cwd=os.path.dirname(executable), log_path=self._path("octane.log"))
        runner.write_json(self._path("process.json"), {
            "pid": pid,
            "executable": os.path.normpath(executable),
            "started": time.time(),
            "gpus": list(gpus or ()),
            "idle_minutes": idle_minutes,
            "command": args,
        })
        deadline = time.time() + wait
        while time.time() < deadline:
            status = self.status()
            if status["ready"]:
                return status
            if not status["running"]:
                raise HeadlessError("Octane quit while starting:\n" + "\n".join(self.log_tail()))
            (pump or time.sleep)(0.25)
        return self.status()

    def ensure_ready(
        self,
        executable: Optional[str] = None,
        gpus: Optional[Sequence[int]] = None,
        idle_minutes: float = 30.0,
        wait: float = 30.0,
        pump: Optional[Callable[[float], None]] = None,
    ) -> dict[str, Any]:
        """Start headless Octane on demand if not running and wait until ready."""
        st = self.status()
        if st["ready"]:
            return st
        st = self.start(executable=executable, gpus=gpus, idle_minutes=idle_minutes, wait=wait, pump=pump)
        if not st["ready"]:
            tail = "\n".join(self.log_tail())
            raise HeadlessError(f"headless Octane did not become ready within {wait:g} s" + (f"\n{tail}" if tail else ""))
        return st

    def stop(
        self,
        wait: float = 20.0,
        force: bool = True,
        pump: Optional[Callable[[float], None]] = None,
    ) -> dict[str, Any]:
        """Ask the server to end (cancelling a running job); kill it if it has not after wait seconds."""
        proc = self.process()
        if not self.running() or not proc:
            return {"stopped": True, "how": "was not running"}
        state = self.state() or {}
        if state.get("age") is not None and state["age"] > 10 and force:
            runner.terminate_process(proc["pid"])
            (pump or time.sleep)(0.5)
            return {"stopped": not self.running(), "how": f"killed (no word from it for {state['age']:.0f} s)"}
        if state.get("job"):
            try:
                self.cancel(state["job"])
            except HeadlessError:  # the stop file below ends the server whatever it is running
                pass
        with open(self._path("stop"), "w", encoding="utf-8"):
            pass
        deadline = time.time() + wait
        while time.time() < deadline:
            if not self.running():
                return {"stopped": True, "how": "asked"}
            (pump or time.sleep)(0.25)
        if force:
            runner.terminate_process(proc["pid"])
            (pump or time.sleep)(0.5)
            return {"stopped": not self.running(), "how": "killed"}
        return {"stopped": False, "how": "still running"}

    # ---- jobs ---------------------------------------------------------------

    def submit(
        self,
        script: str,
        args: Sequence[Any] = (),
        timeout: int = 600,
        kind: str = "lua",
    ) -> str:
        """Queue a Lua job. Returns its id at once."""
        if not self.running():
            raise HeadlessError("headless Octane is not running; start it first")
        job_id = runner.new_job_id(kind)
        runner.write_json(
            self._path("jobs", job_id + ".json"),
            {"script": script, "args": [str(a) for a in args], "timeout": int(timeout)},
        )
        return job_id

    def result(self, job_id: str) -> Optional[dict[str, Any]]:
        """The finished job's result dict, or None."""
        return runner.read_json(self._path("results", _job_name(job_id) + ".json"))

    def job_state(self, job_id: str) -> str:
        if self.result(job_id) is not None:
            return "done"
        if os.path.exists(self._path("jobs", job_id + ".json")):
            return "queued"
        state = self.state() or {}
        if state.get("job") == job_id and self.running():
            return "running"
        return "lost" if not self.running() else "starting"

    def wait(
        self,
        job_id: str,
        seconds: float,
        pump: Optional[Callable[[float], None]] = None,
    ) -> Optional[dict[str, Any]]:
        """The result once the job is done, or None after `seconds`."""
        deadline = time.time() + seconds
        while True:
            r = self.result(job_id)
            if r is not None:
                return r
            if time.time() >= deadline or not self.running():
                return self.result(job_id)
            (pump or time.sleep)(0.1)

    def cancel(self, job_id: Optional[str] = None) -> Optional[str]:
        """Cancel a job (default: the running one). A queued job is dropped before it starts."""
        if job_id is None:
            job_id = (self.state() or {}).get("job")
            if not job_id:
                return None
        job_id = _job_name(job_id)
        queued = self._path("jobs", job_id + ".json")
        if os.path.exists(queued):
            os.remove(queued)
            runner.write_json(
                self._path("results", job_id + ".json"),
                {"id": job_id, "ok": False, "error": "cancelled before it started", "output": "", "cancelled": True},
            )
        else:
            os.makedirs(self._path("cancel"), exist_ok=True)
            with open(self._path("cancel", job_id), "w", encoding="utf-8"):
                pass
        return job_id

    def run(
        self,
        script: str,
        args: Sequence[Any] = (),
        timeout: int = 600,
        kind: str = "lua",
        pump: Optional[Callable[[float], None]] = None,
    ) -> dict[str, Any]:
        """Submit and wait. Raises HeadlessError when the job fails or does not finish in time."""
        job_id = self.submit(script, args, timeout, kind)
        r = self.wait(job_id, timeout + 30, pump)
        if r is None:
            raise HeadlessError(f"job {job_id} did not finish within {timeout} s")
        if not r.get("ok"):
            raise HeadlessError(f"job {job_id} failed: {r.get('error')}\n{r.get('output', '')}".rstrip())
        return r

    # ---- Octane jobs --------------------------------------------------------

    def info(self, pump: Optional[Callable[[float], None]] = None) -> dict[str, Any]:
        return lua_jobs.fields(self.run(lua_jobs.STATUS, timeout=60, kind="status", pump=pump)["output"])

    def submit_load(self, path: str) -> str:
        return self.submit(lua_jobs.LOAD, [os.path.abspath(path).replace("\\", "/"), "1"], timeout=1800, kind="load")

    def load(self, path: str, pump: Optional[Callable[[float], None]] = None) -> dict[str, Any]:
        job = self.submit_load(path)
        r = self.wait(job, 1830, pump)
        return describe(job, r)

    def submit_check(self, path: str) -> str:
        return self.submit(lua_jobs.CHECK, [os.path.abspath(path).replace("\\", "/")], timeout=1800, kind="check")

    def render(
        self,
        out_dir: str,
        first: int,
        last: int,
        step: int = 1,
        size: Optional[tuple[int, int]] = None,
        samples: int = 256,
        max_seconds: int = 300,
        image_format: str = "png8",
        prefix: Optional[str] = None,
        project: Optional[str] = None,
        fps: Optional[float] = None,
        start_frame: Optional[float] = None,
        frames: Optional[Sequence[int]] = None,
    ) -> str:
        """Queue a frame range, or exactly `frames` when given (first, last and step then only
        label the job). Returns the job id at once; poll() reports progress and the result."""
        if image_format not in FORMATS:
            raise HeadlessError(f"image format must be one of {', '.join(FORMATS)}")
        project = project or (self.state() or {}).get("project") or ""
        if not project:
            raise HeadlessError("nothing is loaded; load an .ocs or .orbx first")
        m_fps, m_start, _ = manifest_timing(project)
        use_fps = float(fps) if fps is not None else m_fps
        use_start = float(start_frame) if start_frame is not None else m_start
        step_i = max(1, int(step))
        exact = [int(f) for f in frames] if frames is not None else None
        count = len(exact) if exact is not None else len(range(int(first), int(last) + 1, step_i))
        if count == 0:
            raise HeadlessError("no frames to render" if exact is not None else f"no frames between {first} and {last}")
        w, h = size or (0, 0)
        prefix = prefix or os.path.splitext(os.path.basename(project))[0]
        args = [
            os.path.abspath(out_dir).replace("\\", "/"),
            prefix,
            image_format,
            int(first),
            int(last),
            step_i,
            use_start,
            use_fps,
            int(samples),
            int(max_seconds),
            int(w),
            int(h),
        ]
        if exact is not None:
            args.append(",".join(str(f) for f in exact))
        return self.submit(
            lua_jobs.RENDER_FRAMES,
            args,
            timeout=count * (int(max_seconds) + 120) + 300,
            kind="render",
        )

    def poll(self, job_id: Optional[str] = None) -> dict[str, Any]:
        """One look at the server and an optional job."""
        status = self.status()
        out: dict[str, Any] = {
            "running": status["running"],
            "ready": status["ready"],
            "busy": bool(status.get("job")),
            "line": "",
            "job_line": "",
            "percent": 0.0,
            "image": "",
            "done": False,
            "result": None,
        }
        if not status["running"]:
            out["line"] = "not running"
        elif not status["ready"]:
            out["line"] = "starting (pid %s)..." % status["pid"]
        else:
            project = os.path.basename(status.get("project") or "") or "nothing loaded"
            out["line"] = f"{status.get('version')}, pid {status['pid']}: {project}"
            p = status.get("progress") or {}
            if status.get("job"):
                kind = status["job"].split("-")[1] if "-" in status["job"] else "job"
                if p.get("frames"):
                    frames = p["frames"]
                    part = (p.get("samples") or 0) / p["maxSamples"] if p.get("maxSamples") else 0.0
                    out["percent"] = 100.0 * min(1.0, (p.get("done", 0) + part) / frames)
                    out["job_line"] = f"{kind}: frame {p.get('frame')} ({p.get('index')} of {frames})"
                    if p.get("maxSamples"):
                        out["job_line"] += f", {int(p.get('samples') or 0)}/{int(p['maxSamples'])} samples"
                    if p.get("samplesPerSecond"):
                        out["job_line"] += f", {p['samplesPerSecond']:.0f} samples/s"
                    out["image"] = p.get("last") or ""
                else:
                    out["job_line"] = f"{kind} running"
            elif status.get("queued"):
                out["job_line"] = f"{len(status['queued'])} job(s) queued"
        if job_id:
            r = self.result(job_id)
            if r is not None:
                out["done"] = True
                out["result"] = describe(job_id, r)
                if job_id.split("-")[1:2] == ["render"]:
                    frames_f = lua_jobs.fields(r.get("output", "")).get("frame")
                    frames_list = frames_f if isinstance(frames_f, list) else ([frames_f] if frames_f else [])
                    if frames_list:
                        out["image"] = frames_list[-1].split(" ", 2)[-1]
                    out["percent"] = 100.0 if r.get("ok") and not r.get("cancelled") else out["percent"]
        return out


def describe(job_id: str, r: Optional[dict[str, Any]]) -> dict[str, Any]:
    """A finished job as {"ok", "text", "fields"} for people to read."""
    kind = job_id.split("-")[1] if job_id and "-" in job_id else "lua"
    if r is None:
        return {"ok": False, "text": f"{kind} job {job_id}: no result", "fields": {}}
    f = lua_jobs.fields(r.get("output", ""))
    if not r.get("ok"):
        text = f"{kind} failed: {r.get('error')}"
        if r.get("output"):
            text += "\n" + r["output"]
        return {"ok": False, "text": text, "fields": f}
    seconds = r.get("seconds", 0)
    if kind == "load":
        ok = f.get("loaded") == "true"
        lines = [
            f"{'loaded' if ok else 'could not load'} in {seconds:.1f} s: {f.get('items')} items, "
            f"{f.get('missing')} missing file(s), time {float(f.get('time_start', 0)):.3f} "
            f"to {float(f.get('time_end', 0)):.3f} s"
        ]
        missing = f.get("missing_file") or []
        for m in (missing if isinstance(missing, list) else [missing])[:10]:
            lines.append(f"  missing: {m}")
        return {"ok": ok, "text": "\n".join(lines), "fields": f}
    if kind == "render":
        frames_val = f.get("frame") or []
        frames = frames_val if isinstance(frames_val, list) else [frames_val]
        lines = [f"rendered {f.get('done', 0)} of {f.get('frames', '?')} frame(s) in {seconds:.1f} s"]
        if f.get("stopped"):
            lines[0] += f" ({f['stopped']})"
        if f.get("error"):
            lines.append(f"  error: {f['error']}")
        for line in frames[:3]:
            frame, secs, path = line.split(" ", 2)
            lines.append(f"  frame {frame}: {float(secs):.1f} s  {path}")
        if len(frames) > 4:
            lines.append("  ...")
        if len(frames) > 3:
            frame, secs, path = frames[-1].split(" ", 2)
            lines.append(f"  frame {frame}: {float(secs):.1f} s  {path}")
        ok = not f.get("error") and f.get("stopped") is None
        return {"ok": ok, "text": "\n".join(lines), "fields": f}
    if kind == "check" and f.get("skipped"):
        missing_val = f.get("missing_file") or []
        missing_list = missing_val if isinstance(missing_val, list) else [missing_val]
        lines = [f"{f.get('missing')} referenced file(s) missing; {f['skipped']}"]
        lines += [f"  missing: {m}" for m in missing_list[:10]]
        return {"ok": False, "text": "\n".join(lines), "fields": f}
    if kind == "check":
        text = (
            f"Octane read it in {seconds:.1f} s: version {f.get('version')}, {f.get('items')} items, "
            f"time {float(f.get('time_start', 0)):.3f} to {float(f.get('time_end', 0)):.3f} s, "
            f"render target {f.get('render_target') or 'none'}"
        )
        cams = [f"{k[len('camera_at_'):]} s: {v}" for k, v in f.items() if k.startswith("camera_at_")]
        if cams:
            text += "\n  camera at " + "; ".join(cams)
        return {"ok": bool(f.get("render_target")), "text": text, "fields": f}
    return {"ok": True, "text": (r.get("output") or "(no output)") + f"\n({seconds:.2f} s)", "fields": f}
