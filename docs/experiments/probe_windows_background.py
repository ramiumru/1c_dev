#!/usr/bin/env python3
"""Probe the Harness launcher under the real Windows/Kilo tool timeout, without 1C.

From a Harness source checkout, run both commands below with the tool timeout set
to 15 s. Use two different, new folders, outside the checkout:

    python docs/experiments/probe_windows_background.py start <direct-directory> --mode direct
    python docs/experiments/probe_windows_background.py start <relay-directory> --mode relay

Both commands deliberately stay alive until Kilo reports a timeout. After 45 s,
run `python docs/experiments/probe_windows_background.py check <directory>` for
each folder. A valid run has a heartbeat before the timeout. A completed probe
with elapsed_seconds >= 40 proves the worker survived that particular timeout.
A missing initial heartbeat is inconclusive. This script never opens an infobase,
signals another process or uses a preexisting result folder.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core" / "scripts"))
from shell_runtime import RELAY_ENV, child_launch_metadata, spawn_detached


def worker(folder):
    started = time.monotonic()
    payload = sys.stdin.read()
    if payload != "harness-probe":
        return 2
    launch = child_launch_metadata()
    with (folder / "heartbeat.jsonl").open("x", encoding="utf-8") as stream:
        for _ in range(41):
            elapsed = time.monotonic() - started
            stream.write(json.dumps({"pid": os.getpid(), "elapsed_seconds": elapsed}) + "\n")
            stream.flush()
            if elapsed >= 40:
                break
            time.sleep(1)
    (folder / "result.json").write_text(
        json.dumps({"elapsed_seconds": elapsed, "background_launch": launch}), encoding="utf-8")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "worker", "check"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mode", choices=("direct", "relay"), default="direct")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this probe must run on Windows")
    folder = args.directory.resolve()
    if args.action == "worker":
        return worker(folder)
    if args.action == "check":
        heartbeat = folder / "heartbeat.jsonl"
        if heartbeat.is_file():
            last = heartbeat.read_text(encoding="utf-8").splitlines()
            if last:
                print("First heartbeat:", last[0], "Latest heartbeat:", last[-1])
        result = folder / "result.json"
        if not result.is_file():
            print("No final result. Compare the heartbeats with the actual Kilo timeout.")
            return 1
        data = json.loads(result.read_text(encoding="utf-8"))
        print(json.dumps(data))
        return 0 if data["elapsed_seconds"] >= 40 else 1

    folder.mkdir()  # refuse previous evidence
    proc, launch = spawn_detached([sys.executable, str(Path(__file__).resolve()), "worker", str(folder)],
                                  env=dict(os.environ, **{RELAY_ENV: "1" if args.mode == "relay" else "0"}),
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with proc.stdin:
        proc.stdin.write(b"harness-probe")
    print("Launcher:", json.dumps(launch), flush=True)
    time.sleep(90)  # Kilo, not this script, must end the command in this experiment
    print("Kilo did not stop this command at the requested 15s timeout. Result is inconclusive.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
