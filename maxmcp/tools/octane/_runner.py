"""Renderer-agnostic process, GPU, job-queue, frame-time and output-naming helpers.

Shared infrastructure designed so future external renderers (e.g. Arnold kick.exe,
V-Ray Standalone vray.exe) can reuse process management, job tracking, GPU checks,
frame-to-time mapping and output naming without knowing which renderer they serve.

Process and GPU helpers adapted from PowerOCS (powerocs/headless.py, commit a712e81).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
import uuid
from typing import Any, Optional, Sequence

BUSY_GPU_PERCENT = 40

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

_last_stamp = [0]


# ---- process helpers --------------------------------------------------------

def process_image(pid: int) -> Optional[str]:
    """Full executable path of a running Windows process, or None if not running."""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    k32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    handle = k32.OpenProcess(0x1000, 0, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code = ctypes.c_uint32()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:   # STILL_ACTIVE
            return None
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint32(1024)
        return buf.value if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        k32.CloseHandle(handle)


def terminate_process(pid: int) -> None:
    """Force-terminate a Windows process by PID."""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.OpenProcess(0x0001, 0, int(pid))       # PROCESS_TERMINATE
    if handle:
        try:
            k32.TerminateProcess(handle, 1)
        finally:
            k32.CloseHandle(handle)


def spawn_detached(args: Sequence[str], cwd: str, log_path: str) -> int:
    """Launch a detached, windowless background process and return its PID."""
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            list(args),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        )
    return int(proc.pid)


# ---- GPU checks -------------------------------------------------------------

def gpu_load() -> Optional[list[dict[str, Any]]]:
    """[{index, name, percent, memory_used_mb, memory_total_mb}] from nvidia-smi, or None."""
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    gpus: list[dict[str, Any]] = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 5:
            try:
                gpus.append({
                    "index": int(parts[0]),
                    "name": parts[1],
                    "percent": int(parts[2]),
                    "memory_used_mb": int(parts[3]),
                    "memory_total_mb": int(parts[4]),
                })
            except ValueError:
                pass
    return gpus or None


def busy_gpus(gpus: Optional[Sequence[int]] = None, threshold: int = BUSY_GPU_PERCENT) -> list[str]:
    """Human-readable reasons for any GPU at or above threshold percent utilization."""
    reasons: list[str] = []
    for g in gpu_load() or []:
        if gpus and g["index"] not in gpus:
            continue
        if g["percent"] >= threshold:
            reasons.append(f"GPU {g['index']} ({g['name']}) is {g['percent']}% busy")
    return reasons


# ---- atomic JSON + job ids --------------------------------------------------

def read_json(path: str, tries: int = 3) -> Any:
    for _ in range(tries):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return None
        except (ValueError, PermissionError):
            time.sleep(0.05)
    return None


def write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def new_job_id(kind: str = "job") -> str:
    """Monotonically increasing job id that sorts in submission order."""
    stamp = max(time.time_ns(), _last_stamp[0] + 1)
    _last_stamp[0] = stamp
    clean = re.sub(r"[^a-z0-9]", "", kind.lower()) or "job"
    return "%019d-%s-%s" % (stamp, clean, uuid.uuid4().hex[:6])


# ---- frame-to-time mapping & output naming ----------------------------------

def frame_to_seconds(frame: float, start_frame: float, fps: float) -> float:
    """Convert a Max frame number to renderer time in seconds (time 0 = start_frame)."""
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps!r}")
    return (float(frame) - float(start_frame)) / float(fps)


def expand_frames(frames: Any) -> list[int]:
    """Normalize a frame specification into a list of integer frames.

    Accepts:
      - int: [frame]
      - (start, end) or [start, end]: inclusive range step 1
      - (start, end, step): inclusive range with positive step
      - {"start": s, "end": e, "step": n}: the same range where a tuple cannot travel (JSON
        turns it into a list of three, which reads as three explicit frames)
      - list of 3+ ints (explicit frames): used directly, in the order given
    """
    if isinstance(frames, bool):
        raise ValueError("frames cannot be a boolean")
    if isinstance(frames, int):
        return [frames]
    if isinstance(frames, dict):
        unknown = sorted(set(frames) - {"start", "end", "step"})
        if unknown or "start" not in frames or "end" not in frames:
            raise ValueError(f"a frames dict is {{'start': s, 'end': e, 'step': n}}, got {frames!r}")
        return expand_frames((frames["start"], frames["end"], frames.get("step", 1)))
    if isinstance(frames, (tuple, list)):
        if len(frames) == 0:
            raise ValueError("frames cannot be empty")
        if len(frames) == 2:
            first, last = int(frames[0]), int(frames[1])
            if last < first:
                raise ValueError(f"frame range end ({last}) is before start ({first})")
            return list(range(first, last + 1, 1))
        if isinstance(frames, tuple) and len(frames) == 3:
            first, last, step = int(frames[0]), int(frames[1]), int(frames[2])
            if step <= 0:
                raise ValueError(f"frame step must be positive, got {step}")
            if last < first:
                raise ValueError(f"frame range end ({last}) is before start ({first})")
            return list(range(first, last + 1, step))
        return [int(f) for f in frames]
    raise ValueError(f"unsupported frames specification: {frames!r}")


def frame_output_path(out_dir: str, prefix: str, frame: float, ext: str) -> str:
    """Canonical rendered frame file path: <out_dir>/<prefix>_<0000>.<ext>."""
    clean_ext = ext.lstrip(".")
    return os.path.join(os.path.abspath(out_dir), f"{prefix}_{int(round(frame)):04d}.{clean_ext}")
