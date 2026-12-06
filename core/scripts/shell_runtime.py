"""One deadline for an agent shell, separate from detached platform lifetimes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

DEFAULT_SHELL_SECONDS = 570
EXIT_MARGIN_SECONDS = 35  # allow for a 30s finalization mutex and durable writes
MIN_STAGE_SECONDS = 60
RELAY_ENV = "HARNESS_WINDOWS_BACKGROUND_RELAY"
DETACHED_FLAGS = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
BREAKAWAY_FLAG = 0x01000000             # CREATE_BREAKAWAY_FROM_JOB
LAUNCH_ENV = "HARNESS_BACKGROUND_LAUNCH"

# This short-lived process passes the original stdin to the worker (including keeper jobs).
# It never parses the payload, joins the worker or opens a console for it.
_RELAY = """\
import os, subprocess, sys
subprocess.Popen(sys.argv[1:], stdin=0, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 close_fds=True, creationflags=%d)
os._exit(0)
""" % DETACHED_FLAGS


class InsufficientShellBudget(Exception):
    pass


class ShellBudget:
    def __init__(self, started: float, seconds: int):
        self.work_until = started + seconds - EXIT_MARGIN_SECONDS

    def remaining(self) -> float:
        return max(0.0, self.work_until - time.monotonic())

    def timeout(self, limit: float, minimum: float = 0) -> float:
        remaining = self.remaining()
        if remaining <= 0 or remaining < minimum:
            raise InsufficientShellBudget(f"shell budget exhausted (remaining {remaining:.0f}s)")
        return min(limit, remaining)


def run_captured(cmd, *, timeout, **kwargs):
    """On Windows, inherited pipe handles must not delay subprocess.run's timeout cleanup."""
    text = {"encoding": "utf-8", "errors": "replace"}
    if os.name != "nt":
        return subprocess.run(cmd, timeout=timeout, capture_output=True, **text, **kwargs)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    chunks = ([], [])
    readers = [threading.Thread(target=_drain, args=(pipe, output), daemon=True)
               for pipe, output in zip((proc.stdout, proc.stderr), chunks)]
    for reader in readers:
        reader.start()
    failure = None
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        code = proc.wait()
        failure = exc
    # A surviving descendant may still hold these handles. Collect what is available
    # without waiting for it or putting unmasked platform output on disk.
    end = time.monotonic() + 1
    for reader in readers:
        reader.join(max(0.0, end - time.monotonic()))
    stdout, stderr = (b"".join(output[:]).decode("utf-8", errors="replace") for output in chunks)
    if failure is not None:
        failure.stdout, failure.stderr = stdout, stderr
        raise failure
    return subprocess.CompletedProcess(cmd, code, stdout, stderr)


def _drain(pipe, output):
    with pipe:
        for chunk in iter(lambda: pipe.read1(65536), b""):
            output.append(chunk)


def spawn_detached(cmd, *, env=None, windows_relay_default=False, **kwargs):
    """Return the process and launch metadata. A breakaway flag accepted by CreateProcess
    does not establish that the process is outside all jobs or safe from a client tree kill.
    """
    env = dict(os.environ if env is None else env)

    def launch(argv, metadata, **options):
        child_env = dict(env, **{LAUNCH_ENV: json.dumps(metadata)})
        return subprocess.Popen(argv, env=child_env, close_fds=True, **options, **kwargs), metadata

    if os.name != "nt":
        return launch(cmd, {"method": "posix_session", "fallback": False}, start_new_session=True)
    relay = env.get(RELAY_ENV, "1" if windows_relay_default else "0") == "1"
    argv = [sys.executable, "-c", _RELAY, *cmd] if relay else cmd

    def windows_launch(flags, fallback):
        metadata = {"method": "relay" if relay else "direct",
                    "creation_flags": DETACHED_FLAGS if relay else flags,
                    "breakaway_flag_accepted": not fallback, "fallback": fallback}
        if relay:
            metadata["relay_creation_flags"] = flags
        return launch(argv, metadata, creationflags=flags)

    try:
        return windows_launch(DETACHED_FLAGS | BREAKAWAY_FLAG, False)
    except OSError:
        print("WARN: Windows CREATE_BREAKAWAY_FROM_JOB refused; starting without breakaway", file=sys.stderr, flush=True)
        return windows_launch(DETACHED_FLAGS, True)


def child_launch_metadata():
    """Read launch diagnostics, never admission data."""
    raw = os.environ.pop(LAUNCH_ENV, "")
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("method") not in ("direct", "relay", "posix_session"):
        return None
    result = {"method": data["method"]}
    for key in ("creation_flags", "relay_creation_flags"):
        if type(data.get(key)) is int and data[key] in (DETACHED_FLAGS, DETACHED_FLAGS | BREAKAWAY_FLAG):
            result[key] = data[key]
    for key in ("breakaway_flag_accepted", "fallback"):
        if type(data.get(key)) is bool:
            result[key] = data[key]
    return result
