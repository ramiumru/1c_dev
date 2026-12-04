#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Detached keeper of one platform stage (internal: started only by safe_apply, never by agents).

Pilot TASK-123125847 (Windows): the platform finished (/DumpResult 0) but safe_apply waited on the
stdout/stderr pipes that a lingering descendant had inherited, hit the stage limit (exit 124) and
never read the "platform-finished" signal the PowerShell had written. The keeper:
- runs the PowerShell skill and waits for the PowerShell process itself; its stdout/stderr are read
  by reader threads that MASK credential values (and redact()) before anything reaches the
  persistent stdout.log/stderr.log. After PowerShell exits the readers get DRAIN_SECONDS to
  finish; a descendant that inherited the pipes cannot delay the result (output_truncated);
- claims the stage once (keeper.claim, O_EXCL, after its liveness lock and the launch deadline of
  keeper.request): an operator resolution poisons an unclaimed request, a late keeper refuses;
- is bounded by the platform limit, not by the waiting shell; it outlives the shell;
- writes result.json (exit, timed_out, signal, times) atomically into the stage directory of the
  original run, so the run can later prove how the stage ended.

stdin: one JSON object {"cmd": [...], "cwd": str, "dir": str, "limit": int, "marker": str,
"mask": [credential values]} — the values travel only through this pipe, never to disk.
"""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from os_lock import Busy, FileLock  # noqa: E402
from safe_apply import mask_values, redact  # noqa: E402

DRAIN_SECONDS = 3

ALLOWED_SCRIPTS = {"db-load-xml.ps1"}
SHELLS = {"pwsh", "pwsh.exe", "powershell", "powershell.exe"}
PROTOCOL_TOKEN = "HARNESS_STAGE_PROTOCOL: 1"
TIMEOUT_EXIT = 124


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def validate(job: dict) -> str:
    cmd = job.get("cmd")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd):
        return "cmd must be a list of strings"
    if Path(cmd[0]).name.lower() not in SHELLS:
        return "only a PowerShell host may be started"
    if "-File" not in cmd or cmd.index("-File") + 1 >= len(cmd):
        return "a skill script (-File) is required"
    script = Path(cmd[cmd.index("-File") + 1])
    if script.name not in ALLOWED_SCRIPTS or script.parent.name != "scripts":
        return f"script {script.name} is not a stage skill"
    try:
        if PROTOCOL_TOKEN not in script.read_text(encoding="utf-8-sig", errors="replace"):
            return "the skill does not speak the stage protocol"
    except OSError as exc:
        return f"skill unreadable: {exc}"
    if not isinstance(job.get("limit"), int) or not 60 <= job["limit"] <= 86400:
        return "limit must be an integer 60..86400"
    folder = Path(str(job.get("dir", "")))
    if not folder.is_dir() or not (folder / "keeper.request").is_file():
        return "no stage request directory"
    if not isinstance(job.get("mask", []), list):
        return "mask must be a list"
    return ""


def claim(folder: Path, by: str) -> bool:
    """One-shot claim of the stage request (also the operator's poison). True when created."""
    try:
        fd = os.open(str(folder / "keeper.claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"by": by, "pid": os.getpid(), "at": _now()}))
    return True


def deadline_passed(folder: Path) -> bool:
    try:
        due = json.loads((folder / "keeper.request").read_text(encoding="utf-8")).get("deadline", "")
    except (OSError, ValueError):
        return True
    return not due or datetime.now(timezone.utc) > datetime.fromisoformat(due)


def _pump(pipe, target: Path, secrets) -> None:
    """Mask line by line, then append to the persistent log (nothing unmasked is written)."""
    with open(target, "ab") as fh:
        for raw in iter(pipe.readline, b""):
            fh.write(redact(mask_values(raw.decode("utf-8", errors="replace"), secrets)).encode("utf-8"))
            fh.flush()


def main() -> int:
    try:
        job = json.loads(sys.stdin.read())
    except ValueError:
        print("stage keeper: no job on stdin (internal command)", file=sys.stderr)
        return 2
    problem = validate(job)
    if problem:
        print(f"stage keeper: refused — {problem}", file=sys.stderr)
        return 2
    folder = Path(job["dir"])
    try:
        alive = FileLock(folder / "keeper.alive", 0).__enter__()  # held while the stage runs
    except Busy:
        print("stage keeper: another keeper of this stage is alive — refused", file=sys.stderr)
        return 2
    try:
        if deadline_passed(folder):
            print("stage keeper: launch deadline passed — refused", file=sys.stderr)
            return 2
        if not claim(folder, "keeper"):
            print("stage keeper: stage already claimed (by a keeper or an operator resolution) — refused",
                  file=sys.stderr)
            return 2
        started = _now()
        secrets = sorted({str(v) for v in job.get("mask", []) if v}, key=len, reverse=True)
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no console for PowerShell
        code, timed_out = 2, False
        try:
            proc = subprocess.Popen(job["cmd"], cwd=job.get("cwd") or None, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
        except OSError as exc:
            with open(folder / "stderr.log", "ab") as err:
                err.write(redact(f"stage keeper: PowerShell not started: {exc}\n").encode("utf-8"))
            _write_json(folder / "result.json", {"exit": 2, "timed_out": False, "started_at": started,
                                                 "finished_at": _now(), "signal": "incompatible",
                                                 "launch_error": redact(str(exc))})
            return 2
        readers = [threading.Thread(target=_pump, args=(proc.stdout, folder / "stdout.log", secrets), daemon=True),
                   threading.Thread(target=_pump, args=(proc.stderr, folder / "stderr.log", secrets), daemon=True)]
        for reader in readers:
            reader.start()
        try:
            code = proc.wait(timeout=job["limit"])   # the PowerShell process itself, not its pipes
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
            code = TIMEOUT_EXIT
        # a descendant that inherited the pipes may keep them open: read what is there, never wait for it
        for reader in readers:
            reader.join(DRAIN_SECONDS)
        truncated = any(reader.is_alive() for reader in readers)
        marker = Path(str(job.get("marker") or ""))
        signal = None
        if job.get("marker") and marker.is_file():
            text = marker.read_text(encoding="utf-8-sig", errors="replace").strip()
            signal = text if text in ("ack", "platform-started", "platform-finished") else "missing"
        elif job.get("marker"):
            signal = "missing"
        _write_json(folder / "result.json", {"exit": code, "timed_out": timed_out, "started_at": started,
                                             "finished_at": _now(), "signal": signal, "pid": proc.pid,
                                             "output_truncated": truncated})
        return 0
    finally:
        alive.__exit__(None, None, None)


if __name__ == "__main__":
    raise SystemExit(main())
