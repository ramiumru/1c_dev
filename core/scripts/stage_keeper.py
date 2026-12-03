#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Detached keeper of one platform stage (internal: started only by safe_apply, never by agents).

Pilot TASK-123125847 (Windows): the platform finished (/DumpResult 0) but safe_apply waited on the
stdout/stderr pipes that a lingering descendant had inherited, hit the stage limit (exit 124) and
never read the "platform-finished" signal the PowerShell had written. The keeper:
- runs the PowerShell skill with stdout/stderr redirected to FILES of the run (no pipes: an
  inherited handle cannot hold anything) and waits for the PowerShell process itself;
- is bounded by the platform limit, not by the waiting shell; it outlives the shell;
- writes result.json (exit, timed_out, signal, times) atomically into the stage directory of the
  original run, so the run can later prove how the stage ended.

stdin: one JSON object {"cmd": [...], "cwd": str, "dir": str, "limit": int, "marker": str}.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from os_lock import Busy, FileLock  # noqa: E402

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
    return ""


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
        if (folder / "result.json").exists() or (folder / "keeper.started").exists():
            print("stage keeper: this stage was already run — refused", file=sys.stderr)
            return 2
        (folder / "keeper.started").write_text(_now(), encoding="utf-8")
        started = _now()
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no console for PowerShell
        code, timed_out = 2, False
        with open(folder / "stdout.log", "wb") as out, open(folder / "stderr.log", "wb") as err:
            try:
                proc = subprocess.Popen(job["cmd"], cwd=job.get("cwd") or None, stdin=subprocess.DEVNULL,
                                        stdout=out, stderr=err, creationflags=flags)
            except OSError as exc:
                err.write(f"stage keeper: PowerShell not started: {exc}\n".encode("utf-8"))
                _write_json(folder / "result.json", {"exit": 2, "timed_out": False, "started_at": started,
                                                     "finished_at": _now(), "signal": "incompatible",
                                                     "launch_error": str(exc)})
                return 2
            try:
                code = proc.wait(timeout=job["limit"])   # the PowerShell process itself, not its pipes
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                proc.wait()
                code = TIMEOUT_EXIT
        marker = Path(str(job.get("marker") or ""))
        signal = None
        if job.get("marker") and marker.is_file():
            text = marker.read_text(encoding="utf-8-sig", errors="replace").strip()
            signal = text if text in ("ack", "platform-started", "platform-finished") else "missing"
        elif job.get("marker"):
            signal = "missing"
        _write_json(folder / "result.json", {"exit": code, "timed_out": timed_out, "started_at": started,
                                             "finished_at": _now(), "signal": signal, "pid": proc.pid})
        return 0
    finally:
        alive.__exit__(None, None, None)


if __name__ == "__main__":
    raise SystemExit(main())
