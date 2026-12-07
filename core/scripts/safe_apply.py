#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
safe_apply.py — единая безопасная точка входа для apply.

Единственный пользовательский вход:
  python scripts/safe_apply.py --task <TASK-ID> --db <database-id>

Wrapper сам:
  1. Находит базу и её configSrc из .v8-project.json.
  2. Запускает guard (approved SDD, scope_hash, review, environment, backup_mode).
  3. Читает изменённые файлы из 06_change_report.md.
  4. Проверяет существование файлов и соответствие scope.
  5. Вызывает db-load-xml.ps1 в режиме Partial.
  6. При exit code 0 вызывает db-update.ps1 для UpdateDBCfg.
  7. При любой ошибке останавливается и возвращает ненулевой exit code.

Безопасность секретов:
  - Пароль НИКОГДА не передаётся как аргумент PowerShell.
  - username передаётся как -UserName (прямое значение) или -UserNameEnv (env-имя).
  - password_mode: none — параметры пароля не передаются.
  - password_mode: env — передаётся -PasswordEnv (env-имя).
  - Единая redact() маскирует чувствительные значения.

Exit codes: 0 = OK, 1 = guard failed / skill error, 2 = config error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_PROCESS_STARTED = time.monotonic() if __name__ == "__main__" else None

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from _root import find_root as _find_root_shared
except ImportError:
    _find_root_shared = None
from platform_path import resolve_v8path
from os_lock import FileLock, Busy
from shell_runtime import (DEFAULT_SHELL_SECONDS, EXIT_MARGIN_SECONDS, MIN_STAGE_SECONDS, ShellBudget,
                           InsufficientShellBudget, child_launch_metadata, run_captured, spawn_detached)
import operator_confirm
try:
    from plan_parser import parse_plan_from_file, normalize_files_for_powershell
except ImportError:
    parse_plan_from_file = None
    normalize_files_for_powershell = None


def _find_root(start: Path) -> Path:
    if _find_root_shared is not None:
        root = _find_root_shared(start)
        if root is not None:
            return root
    return start.resolve().parent.parent


ROOT = _find_root(Path(__file__).resolve())

SENSITIVE_PARAMS = {"-Password", "/P", "--password", "-PasswordEnv", "-UserName", "-UserNameEnv", "-V8Path"}


def redact(text: str) -> str:
    if not text:
        return text
    for param in SENSITIVE_PARAMS:
        text = re.sub(rf"({re.escape(param)}\s+)([^\s-]+)", r"\1***REDACTED***", text)
    text = re.sub(r"(Password=)[^;\s]+", r"\1***REDACTED***", text, flags=re.IGNORECASE)
    text = re.sub(r"(Usr=)[^;\s]+", r"\1***REDACTED***", text, flags=re.IGNORECASE)
    return text


def find_skills_dir(root: Path) -> Path:
    for c in [root / ".kilo" / "skills", root / ".claude" / "skills",
              root / ".opencode" / "skills", root / ".agents" / "skills", root / "skills"]:
        if c.is_dir():
            return c
    return root / ".kilo" / "skills"


def load_db_config(db_id: str, project_root: Path = None) -> dict:
    return load_db_snapshot(db_id, project_root)[0]


class ProfileSnapshot:
    """ONE read of .v8-project.json for the whole pre-load route: the exact bytes (handed to
    applier_guard as its --config), the parsed profile (handed to the repository lock-refresh and
    to the load arguments) and its digest (the run's profile_binding)."""

    def __init__(self, raw: bytes, cfg: dict, digest: str):
        self.raw, self.cfg, self.digest = raw, cfg, digest


def load_db_snapshot(db_id: str, project_root: Path = None):
    """ONE read of .v8-project.json: (database record with the resolved platform path, digest of
    that same read, ProfileSnapshot of that read). The digest binds the run to the profile it was
    admitted with; every pre-load step that starts the platform builds from the snapshot."""
    root = project_root or ROOT
    cfg_path = root / ".v8-project.json"
    if not cfg_path.exists():
        print(f"ERROR: .v8-project.json не найден: {cfg_path}", file=sys.stderr)
        return {}, "", None
    try:
        raw = cfg_path.read_bytes()
        cfg = json.loads(raw.decode("utf-8-sig", errors="replace"))
    except Exception as e:
        print(f"ERROR: .v8-project.json не читается: {redact(str(e))}", file=sys.stderr)
        return {}, "", None
    dbs = cfg.get("databases") or []
    matches = [d for d in dbs if isinstance(d, dict) and d.get("id") == db_id]
    if not matches:
        print(f"ERROR: база '{db_id}' не найдена в реестре", file=sys.stderr)
        return {}, "", None
    try:
        digest = profile_digest(cfg, db_id)
        db = snapshot_db(cfg, db_id)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return {}, "", None
    return db, digest, ProfileSnapshot(raw, cfg, digest)


def write_guard_profile(root: Path, snapshot: "ProfileSnapshot") -> Path:
    """The exact bytes of the admitted profile for applier_guard --config (no secret values:
    the profile holds variable names only). Removed right after the guard."""
    import uuid
    folder = root / "logs" / "apply-profiles"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}.json"
    path.write_bytes(snapshot.raw)
    return path


def profile_digest(cfg: dict, db_id: str) -> str:
    """Digest of every admission fact of ONE parsed profile: the whole database record as stored
    (environment, allow_apply, connection, credential NAMES, platform, limits, repository) plus
    workspace environment/v8path. No secret values: the profile holds only variable names."""
    import hashlib
    entries = [d for d in (cfg.get("databases") or []) if isinstance(d, dict) and d.get("id") == db_id]
    if len(entries) != 1:
        raise ValueError(f"база '{db_id}' не найдена в реестре однозначно")
    data = {"database": entries[0], "environment": cfg.get("environment"), "v8path": cfg.get("v8path")}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def snapshot_db(cfg: dict, db_id: str) -> dict:
    """The database record of this parsed profile (a copy) with the platform path resolved from
    the same profile: load-xml and update get the same -V8Path."""
    import copy
    entries = [d for d in (cfg.get("databases") or []) if isinstance(d, dict) and d.get("id") == db_id]
    if len(entries) != 1:
        raise ValueError(f"база '{db_id}' не найдена в реестре однозначно")
    db = copy.deepcopy(entries[0])
    db["__v8path"], db["__v8path_source"] = resolve_v8path(cfg, db)
    return db


def read_profile_snapshot(root: Path):
    """The parsed .v8-project.json from ONE read (the runner checks and builds from it)."""
    return json.loads((root / ".v8-project.json").read_text(encoding="utf-8-sig"))


def read_change_report_files(specs_dir: Path, task: str, config_src: str = "",
                            project_root: Path = None) -> list[str]:
    """Прочитать 06_change_report.md и извлечь файлы через общий парсер plan_parser."""
    report_path = specs_dir / task / "06_change_report.md"
    if parse_plan_from_file is not None:
        plan_files, errors = parse_plan_from_file(report_path, config_src, project_root)
        if errors:
            for e in errors:
                print(f"ERROR: {e}", file=sys.stderr)
            return []
        return plan_files
    # Fallback (не должно использоваться — план-парсер должен быть установлен)
    if not report_path.exists():
        print(f"ERROR: 06_change_report.md не найден: {report_path}", file=sys.stderr)
        return []
    text = report_path.read_text(encoding="utf-8", errors="replace")
    raw_paths = re.findall(r"(projects/[^\s`]+?/src/[^\s`]+)", text)
    return [p.rstrip(",.;:—-") for p in raw_paths]


def normalize_files(config_src: str, plan_files: list[str]) -> list[str]:
    """Убрать префикс configSrc из путей для передачи как -Files в db-load-xml.ps1.

    Путь в change report: projects/collector/src/Documents/X/Ext/ObjectModule.bsl
    configSrc:             projects/collector/src
    Files для PowerShell:  Documents/X/Ext/ObjectModule.bsl
    """
    normalized = []
    prefix = config_src.replace("\\", "/").rstrip("/") + "/"
    for p in plan_files:
        p_norm = p.replace("\\", "/")
        if p_norm.startswith(prefix):
            normalized.append(p_norm[len(prefix):])
        else:
            normalized.append(p_norm)
    return normalized


def build_ps_args(db: dict, config_src: str, files_rel: list[str], is_update: bool = False) -> list[str]:
    """Построить аргументы для db-load-xml.ps1 или db-update.ps1."""
    ps_args: list[str] = []
    v8path = db.get("__v8path", "")
    if v8path:
        ps_args.extend(["-V8Path", v8path])
    db_type = str(db.get("type", "")).strip().lower()
    if db_type == "server":
        if db.get("server"): ps_args.extend(["-InfoBaseServer", str(db["server"])])
        if db.get("ref"): ps_args.extend(["-InfoBaseRef", str(db["ref"])])
    else:
        if db.get("path"): ps_args.extend(["-InfoBasePath", str(db["path"])])
    # Credentials
    username = str(db.get("username", "")).strip()
    username_env = str(db.get("username_env", "")).strip()
    password_mode = str(db.get("password_mode", "")).strip().lower()
    password_env = str(db.get("password_env", "")).strip()
    if username_env:
        ps_args.extend(["-UserNameEnv", username_env])
    elif username:
        ps_args.extend(["-UserName", username])
    if password_mode == "env" and password_env:
        ps_args.extend(["-PasswordEnv", password_env])
    # password_mode == "none" — не передаём password

    if is_update:
        if db.get("extension"): ps_args.extend(["-Extension", str(db["extension"])])
    else:
        ps_args.extend(["-ConfigDir", config_src])
        ps_args.extend(["-Mode", "Partial"])
        if files_rel:
            ps_args.extend(["-Files", ",".join(files_rel)])
    return ps_args


def repository_load_args(repo: dict) -> list[str]:
    """db-load-xml arguments for the repository connection: address and env NAMES only."""
    args = ["-RepositoryPath", str(repo["path"]), "-RepositoryUserEnv", str(repo["username_env"])]
    if str(repo.get("password_mode", "env")).lower() == "env" and repo.get("password_env"):
        args += ["-RepositoryPasswordEnv", str(repo["password_env"])]
    return args


def run_guard(task: str, db: str, config_src: str, files_rel: list[str], project_root: str,
              baseline: str = "unknown", op: str = "load-xml", config_path: Path = None,
              budget: ShellBudget = None) -> int:
    """Запустить applier_guard.py для load-xml Partial."""
    guard = ROOT / "scripts" / "applier_guard.py"
    if not guard.exists():
        guard = ROOT / "core" / "scripts" / "applier_guard.py"
    root_path = Path(project_root).resolve() if project_root else ROOT
    cmd = [
        sys.executable, str(guard),
        "--task", task,
        "--db", db,
        "--op", op,
        "--mode", "Partial",
        "--baseline", baseline,
        "--specs-dir", str(root_path / "specs"),
        "--control-dir", str(root_path / "pilot-control"),
        "--config", str(config_path or root_path / ".v8-project.json"),
    ]
    if project_root:
        cmd += ["--project-root", project_root]
    print("=== safe_apply: preflight guard ===")
    print(f"  cmd: {redact(' '.join(cmd))}")
    try:
        r = run_captured(cmd, timeout=budget.timeout(float("inf")) if budget else None)
    except subprocess.TimeoutExpired:
        raise InsufficientShellBudget("guard did not finish within the shell budget") from None
    if r.stdout:
        print(r.stdout, end="")
    if r.stderr:
        print(r.stderr, end="", file=sys.stderr)
    if r.returncode != 0:
        print(f"=== safe_apply: GUARD ЗАБЛОКИРОВАЛ операцию (exit {r.returncode}) ===")
    else:
        print("=== safe_apply: guard пройден, продолжаем ===")
    return r.returncode


# --- Stage timeout and durable stage journal (pilot incident 2026-11-28) ---------------------
# An agent shell kills commands after <=600 s; a stage that outlives it leaves no answer.
# The journal pilot-control/<TASK>/apply-run.<db-hash>.json (one file per task AND database — the
# same scope as the database apply lock) records each stage before and after it runs,
# so a later look shows which stage started and whether its completion was confirmed.
DEFAULT_STAGE_TIMEOUT_SECONDS = 540
STAGE_TIMEOUT_SECONDS = DEFAULT_STAGE_TIMEOUT_SECONDS
STAGE_TIMEOUT_EXIT = 124
SKILL_CWD = None  # project root: configSrc and plan paths are relative to it
BUSY_EXIT = 5
STAGE_MARKER = None      # file the skill writes: "ack" at its start, "platform-started" before 1cv8
LAST_STAGE_SIGNAL = None # after a real run_skill: "ack" | "platform-started" | "missing" | "incompatible"
STAGE_PROTOCOL_TOKEN = "HARNESS_STAGE_PROTOCOL: 1"
# db-load-xml writes "platform-finished" after the platform process returned (Start-Process -Wait /
# ibcmd WaitForExit). "platform-started" plus a PowerShell exit does NOT prove that: a Designer may
# outlive its shell. A load skill without this marker is refused before it runs.
LOAD_FINISH_TOKEN = "HARNESS_LOAD_FINISH_SIGNAL: 1"
# db-update writes "platform-finished" the same way; the detached update runner requires it.
UPDATE_FINISH_TOKEN = "HARNESS_UPDATE_FINISH_SIGNAL: 1"
REQUIRED_SKILL_TOKENS = {"db-load-xml": (LOAD_FINISH_TOKEN,), "db-update": (UPDATE_FINISH_TOKEN,)}
INCOMPATIBLE_EXIT = 6
UNRESOLVED_EXIT = 3
OPERATOR_EXIT = 7  # a step that needs the operator's own terminal was requested by an agent
BUDGET_EXIT = 4
# --- Detached UpdateDBCfg (pilot 123125840: UpdateDBCfg ran ~95 min, the agent shell ended long
# before, the journal kept "started"). The update runs in a runner detached from the agent shell;
# the shell budget bounds only how long one call WAITS, the update has its own limit.
DEFAULT_UPDATE_TIMEOUT_SECONDS = 14400  # profile: apply_update_timeout_seconds (60..86400)
# --- Kept load (pilot TASK-123125847: the platform finished, the shell waited on inherited output
# handles until its 540 s limit, the journal got unknown/124 without reading the signal). The load
# runs under stage_keeper.py: output to files, wait on the PowerShell process, its own platform limit,
# result.json in the run's stage directory. The shell only waits (stage limit / shell budget).
DEFAULT_LOAD_TIMEOUT_SECONDS = 3600     # profile: apply_load_timeout_seconds (60..86400)
KEEPER_DIR = None                       # set for the load stage: the run's stage directory
KEEPER_LIMIT = DEFAULT_LOAD_TIMEOUT_SECONDS
KEEPER_JOURNAL = None                   # apply journal for the foreground keeper handoff
KEEPER_SHELL_END = None                 # absolute foreground deadline, not sent to the keeper
KEEPER_MASK = []                        # credential values the keeper masks (sent only through its stdin)
KEEPER_LAUNCH_GRACE_SECONDS = 120       # an unclaimed keeper request past this never starts
UPDATE_LAUNCH_GRACE_SECONDS = 120       # a requested update that no runner claimed by then never starts
UPDATE_REQUEST_MIN_SECONDS = 15         # shell budget left to request the update and start its runner
UPDATE_RUNNING_EXIT = 8                 # the update runs on; ask --apply-status
STATUS_WAIT_LIMIT_SECONDS = 540         # one --apply-status call must fit the agent shell limit
JOURNAL_MUTEX_WAIT_SECONDS = 30


def load_timeout_seconds(db: dict) -> int:
    """Limit of the kept load on the platform side — independent of how long the shell waits."""
    value = db.get("apply_load_timeout_seconds", DEFAULT_LOAD_TIMEOUT_SECONDS)
    if type(value) is not int or not 60 <= value <= 86400:
        raise ValueError("apply_load_timeout_seconds must be an integer 60..86400")
    return value


def load_stage_dir(root: Path, task: str, run_id: str) -> Path:
    return root / "pilot-control" / task / "stage-runs" / run_id / "db-load-xml"


def load_keeper_state(root: Path, stage: dict) -> dict:
    """What the kept load of a stage left. Reads only (probing creates nothing):
    {"alive", "claimed", "launchable" (request not claimed, deadline not passed), "result"}."""
    rel = (stage or {}).get("keeper_dir")
    if not rel:
        return {"alive": False, "claimed": False, "launchable": False, "result": None}
    folder = root / rel
    alive = False
    if (folder / "keeper.alive").exists():
        try:
            with FileLock(folder / "keeper.alive", 0):
                alive = False
        except Busy:
            alive = True
    result = None
    try:
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    claimed = (folder / "keeper.claim").exists()
    launchable = False
    if not claimed and result is None and (folder / "keeper.request").exists():
        try:
            due = json.loads((folder / "keeper.request").read_text(encoding="utf-8")).get("deadline", "")
            from datetime import datetime, timezone
            launchable = bool(due) and datetime.now(timezone.utc) <= datetime.fromisoformat(due)
        except (OSError, ValueError):
            launchable = False
    return {"alive": alive, "claimed": claimed, "launchable": launchable, "result": result}


def _load_stage(run: dict):
    found = [st for st in (run or {}).get("stages", []) if st.get("name") == "db-load-xml"]
    return found[-1] if found else None


def keeper_blocker(root: Path, run: dict, launchable_blocks: bool) -> str:
    """Read-only (before any attestation): the kept load of this run is alive — or, with
    launchable_blocks, its request may still start. '' when the load cannot run any more."""
    state = load_keeper_state(root, _load_stage(run))
    if state["alive"] or (launchable_blocks and state["launchable"]):
        return (f"загрузка прогона {run.get('run_id')} ещё выполняется или может стартовать под хранителем стадии "
                f"— дождитесь её итога: safe_apply.py --task {run.get('task')} --db {run.get('db')} --apply-status")
    return ""


def retire_load_keeper(root: Path, run: dict) -> None:
    """Called by ApplyJournal.resolve under the journal mutex, AFTER the attestation: poison an
    unclaimed keeper request (a late keeper refuses) and refuse while a keeper lives."""
    stage = _load_stage(run)
    if not stage or not stage.get("keeper_dir"):
        return  # an older run without a kept load (e.g. 6e9d03e15fca)
    folder = root / stage["keeper_dir"]
    if load_keeper_state(root, stage)["alive"]:
        raise UpdateRunnerBusy(f"прогон {run.get('run_id')}: хранитель загрузки жив")
    if (folder / "keeper.request").exists():
        try:
            fd = os.open(str(folder / "keeper.claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"by": "operator resolution (attested)", "pid": os.getpid(), "at": _utc_now()}))
        except FileExistsError:
            pass
    if load_keeper_state(root, stage)["alive"]:   # took its liveness lock in between: it can no longer claim
        raise UpdateRunnerBusy(f"прогон {run.get('run_id')}: хранитель загрузки жив")


def _spawn_keeper(job: dict, env: dict) -> dict:
    """Keep the job on stdin: the arguments carry the user name."""
    cmd = [sys.executable, str(Path(__file__).resolve().parent / "stage_keeper.py")]
    proc, launch = spawn_detached(cmd, cwd=job.get("cwd") or None, stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                 windows_relay_default=True)
    with proc.stdin:
        proc.stdin.write(json.dumps(job).encode("utf-8"))
    _DETACHED.append(proc)
    return launch


def _run_kept(skill_name: str, cmd: list, env: dict) -> int:
    """The load under stage_keeper.py; this call waits at most STAGE_TIMEOUT_SECONDS for result.json."""
    global LAST_STAGE_SIGNAL
    folder = Path(KEEPER_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    from datetime import datetime, timezone, timedelta
    (folder / "keeper.request").write_text(json.dumps({
        "requested_at": _utc_now(),
        "deadline": (datetime.now(timezone.utc) + timedelta(seconds=KEEPER_LAUNCH_GRACE_SECONDS)).isoformat()}),
        encoding="utf-8")
    job = {"cmd": cmd, "cwd": SKILL_CWD, "dir": str(folder), "limit": KEEPER_LIMIT, "marker": STAGE_MARKER,
           "mask": list(KEEPER_MASK)}
    try:
        launch = _spawn_keeper(job, env)
    except OSError as exc:
        print(f"ERROR: хранитель стадии не запущен: {redact(str(exc))} — платформа не запускалась", file=sys.stderr)
        LAST_STAGE_SIGNAL = "incompatible"
        return 2
    if launch and KEEPER_JOURNAL:
        KEEPER_JOURNAL.stage["background_launch"] = launch
        try:
            KEEPER_JOURNAL._save()
        except OSError as exc:
            print(f"WARN: диагностика запуска хранителя не записана: {redact(str(exc))}", file=sys.stderr)
    end = time.monotonic() + STAGE_TIMEOUT_SECONDS
    if KEEPER_SHELL_END is not None:
        end = min(end, KEEPER_SHELL_END)
    result = None
    while True:
        try:
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            left = end - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(0.2, left))
    for name, stream in (("stdout.log", sys.stdout), ("stderr.log", sys.stderr)):
        try:
            text = (folder / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if text:
            print(redact(text), end="" if text.endswith("\n") else "\n", file=stream)
    if result is None:
        marker = Path(STAGE_MARKER) if STAGE_MARKER else None
        seen = marker.read_text(encoding="utf-8-sig", errors="replace").strip() if marker and marker.exists() else ""
        LAST_STAGE_SIGNAL = seen if seen in ("ack", "platform-started", "platform-finished") else "missing"
        print(f"\n=== safe_apply: этап '{skill_name}' запущен, ЗАВЕРШЕНИЕ НЕ ПОДТВЕРЖДЕНО за {STAGE_TIMEOUT_SECONDS} с "
              f"ожидания (сигнал сейчас: {LAST_STAGE_SIGNAL}). Платформа работает под хранителем стадии (лимит {KEEPER_LIMIT} с); "
              f"её итог сохранится в {folder.relative_to(Path(SKILL_CWD)) if SKILL_CWD else folder}/result.json "
              "этого прогона. Автоматический повтор не выполняется. ===", flush=True)
        return STAGE_TIMEOUT_EXIT
    LAST_STAGE_SIGNAL = result.get("signal") or "missing"
    if result.get("timed_out"):
        print(f"\n=== safe_apply: этап '{skill_name}': лимит платформы {KEEPER_LIMIT} с исчерпан — PowerShell "
              "остановлен, исход неизвестен ===", flush=True)
        return STAGE_TIMEOUT_EXIT
    return int(result.get("exit", 2))


def update_timeout_seconds(db: dict) -> int:
    """Limit of the detached UpdateDBCfg itself — independent of any shell budget."""
    value = db.get("apply_update_timeout_seconds", DEFAULT_UPDATE_TIMEOUT_SECONDS)
    if type(value) is not int or not 60 <= value <= 86400:
        raise ValueError("apply_update_timeout_seconds must be an integer 60..86400")
    return value


def stage_timeout_seconds(db: dict) -> int:
    value = db.get("apply_stage_timeout_seconds", DEFAULT_STAGE_TIMEOUT_SECONDS)
    if type(value) is not int or not 60 <= value <= 7200:
        raise ValueError("apply_stage_timeout_seconds must be an integer 60..7200")
    return value


def _utc_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def unresolved_for_database(project_root: Path, db_id: str):
    """Unresolved apply runs on this database in the whole workspace — every TASK-ID.
    Returns [(journal, run, why)]."""
    found = []
    paths = [p for p in (project_root / "pilot-control").glob("*/apply-run*.json") if p.is_file()]
    for path in sorted(paths):
        task = path.parent.name
        try:
            journal = ApplyJournal(project_root, task, db_id, path=path)
        except (OSError, ValueError) as exc:
            # an unreadable journal of this workspace is itself an unknown state
            found.append((None, {"run_id": "?", "task": task}, f"журнал {path} не читается: {exc}"))
            continue
        for run, why in journal.unresolved():
            found.append((journal, dict(run, task=task), why))
    return found


NOT_LAUNCHED = ("failed_before_launch", "not_started")


def _task_runs(project_root: Path, task: str, db_id: str) -> list:
    runs = []
    for path in (journal_path(project_root, task, db_id), project_root / "pilot-control" / task / LEGACY_JOURNAL):
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            runs += [r for r in data.get("runs", []) if r.get("db") == db_id]
    return runs


def evidence_run_problem(project_root: Path, task: str, db_id: str, run_id: str, confirmation=None) -> str:
    """'' when run run_id of this task/database exists and established what apply.json claims:
    load and update succeeded with unchanged sources, or (confirm-applied) its resolution is the
    same confirmation. Otherwise the reason."""
    found = [r for r in _task_runs(project_root, task, db_id) if r.get("run_id") == run_id]
    if not found:
        return f"run {run_id} is not in the apply journal of this task/database"
    run = found[-1]
    if run.get("sources_changed_during_apply"):
        return f"run {run_id} recorded a source change during apply"
    if confirmation:
        resolution = run.get("resolution") or {}
        if resolution.get("method") != confirmation.get("method") or resolution.get("evidence") != confirmation.get("evidence"):
            return f"run {run_id} has no matching confirm-applied resolution"
        return ""
    stages = {st.get("name"): st.get("outcome") for st in run.get("stages", [])}
    if stages.get("db-load-xml") != "succeeded" or stages.get("db-update") != "succeeded":
        return f"run {run_id} did not complete load and update ({stages})"
    return ""


def latest_launched_run(project_root: Path, task: str, db_id: str):
    """The latest run of this task on this database whose load could have changed the infobase
    (any load stage except a confirmed refusal before launch / not started). None if there is none."""
    candidates = []
    for path in (journal_path(project_root, task, db_id), project_root / "pilot-control" / task / LEGACY_JOURNAL):
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for run in data.get("runs", []):
            if run.get("db") != db_id:
                continue
            load = [st for st in run.get("stages", []) if st.get("name") == "db-load-xml"]
            if load and load[-1].get("outcome") not in NOT_LAUNCHED:
                candidates.append(run)
    return max(candidates, key=lambda r: str(r.get("started_at", ""))) if candidates else None


def journal_path(project_root: Path, task: str, db_id: str) -> Path:
    import hashlib
    digest = hashlib.sha256(db_id.encode("utf-8")).hexdigest()[:16]
    return project_root / "pilot-control" / task / f"apply-run.{digest}.json"


LEGACY_JOURNAL = "apply-run.json"  # one file per task shared by all databases (before per-db files)


class ApplyJournal:
    def __init__(self, project_root: Path, task: str, db_id: str, path: Path = None):
        self.path = Path(path) if path else journal_path(project_root, task, db_id)
        self.root = Path(project_root)
        self.db_id = db_id
        self.data = {"runs": []}
        if self.path.is_file():
            self.data = json.loads(self.path.read_text(encoding="utf-8-sig"))

    @property
    def legacy(self) -> bool:
        return self.path.name == LEGACY_JOURNAL

    def _save(self) -> None:
        if self.legacy:
            raise ValueError("legacy shared journal is read-only except for resolution")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def unresolved(self):
        """Earlier runs whose infobase state is not established, judged on the whole operation:
        - a stage started but its completion was never confirmed (timeout, runner killed);
        - load succeeded but update was not confirmed (failed, not started, interrupted
          between stages) — the main configuration may differ from the database configuration.
        - load ran the platform and failed without confirmation (exit != 0, no /DumpResult, ...).
        Only a refusal before the platform started (failed_before_launch) leaves the IB untouched."""
        found = []
        for run in self.data.get("runs", []):
            if run.get("resolution") or run.get("db") != self.db_id:
                continue
            stages = {st.get("name"): st for st in run.get("stages", [])}
            for stage in run.get("stages", []):
                if stage.get("runner_dir") and stage.get("outcome") in ("requested", "started"):
                    found.append((run, f"обновление БД передано фоновому исполнителю {stage.get('requested_at')}; "
                                       "итог ещё не записан — состояние: safe_apply.py --task "
                                       f"{self.path.parent.name} --db {self.db_id} --apply-status"))
                elif stage.get("outcome") in ("started", "unknown", "requested"):
                    found.append((run, f"этап '{stage.get('name')}' запущен {stage.get('started_at')}, "
                                       "завершение не подтверждено"))
            load, update = stages.get("db-load-xml"), stages.get("db-update")
            if load and load.get("outcome") in ("failed_after_launch", "failed_no_signal", "unconfirmed_without_launch"):
                found.append((run, f"загрузка запускалась {load.get('started_at')} и завершилась без "
                                   f"подтверждения (exit {load.get('exit')}): ИБ могла измениться"))
            if load and load.get("outcome") == "succeeded" and not (update and update.get("outcome") == "succeeded"):
                if not (update and update.get("outcome") in ("started", "unknown", "requested")):
                    state = update.get("outcome") if update else "не запускался"
                    found.append((run, f"загрузка выполнена {load.get('finished_at')}, обновление БД "
                                       f"не подтверждено ({state})"))
        return found

    def resolve(self, reason: str, by_task: str = "", operator: dict = None) -> None:
        if self.legacy:
            # shared by databases: serialise with other resolvers and re-read before writing
            with FileLock(self.path.with_name(self.path.name + ".lock"), 10):
                self.data = json.loads(self.path.read_text(encoding="utf-8-sig"))
                for run, _why in self.unresolved():
                    run["resolution"] = {"at": _utc_now(), "reason": reason, "resolved_from_task": by_task,
                                         "confirmed_by": operator}
                tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self.path)
            return
        with journal_mutex(self.path):
            self.reload()
            runs = [run for run, _why in self.unresolved()]
            # after the attestation and under the mutex the launch fence also takes: retire every
            # update request of these runs (poisoned claim) — refused while a runner lives,
            # then nothing is written
            for run in runs:
                retire_load_keeper(self.root, run)
                retire_update_request(self.root, run)
            for run in runs:
                run["resolution"] = {"at": _utc_now(), "reason": reason, "resolved_from_task": by_task,
                                     "confirmed_by": operator}
            self._save()

    def reload(self) -> None:
        if self.path.is_file():
            self.data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if getattr(self, "run", None) is not None:
            for run in self.data.get("runs", []):
                if run.get("run_id") == self.run.get("run_id"):
                    self.run = run

    def begin_run(self, scope: dict = None) -> None:
        import uuid
        self.run = {"run_id": uuid.uuid4().hex[:12], "db": self.db_id, "started_at": _utc_now(), "stages": []}
        if scope:
            self.run["scope"] = scope  # what this run applies: profile, files, objects, file hashes
        self.data.setdefault("runs", []).append(self.run)
        self._save()

    def start(self, name: str, timeout: int) -> None:
        self.stage = {"name": name, "started_at": _utc_now(), "timeout_seconds": timeout, "outcome": "started"}
        self.run["stages"].append(self.stage)
        self._save()

    def skip(self, name: str, reason: str) -> None:
        self.run["stages"].append({"name": name, "outcome": "not_started", "reason": reason, "at": _utc_now()})
        self._save()

    def finish(self, code: int, signal=None, require_finish: bool = False) -> str:
        """signal: None = untracked (test doubles); otherwise the stage marker content.
        require_finish: the skill reports "platform-finished"; "platform-started" without it means
        the shell ended while the platform process may still run -> unknown."""
        self.stage["finished_at"] = _utc_now()
        self.stage["exit"] = code
        self.stage["signal"] = signal
        outcome = stage_outcome(code, signal, require_finish)
        self.stage["outcome"] = outcome
        self._save()
        return outcome


def stage_outcome(code: int, signal, require_finish: bool = False) -> str:
    """The verdict of one stage from its exit code and protocol signal (shared by the in-shell
    load and the detached update runner)."""
    if code == STAGE_TIMEOUT_EXIT:
        return "unknown"
    if signal == "missing":
        return "failed_no_signal"           # no protocol signal at all: nothing is confirmed
    if require_finish and signal == "platform-started":
        return "unknown"                    # shell ended, platform end not proven (may outlive it)
    if code == 0 and signal == "ack":
        return "unconfirmed_without_launch"  # "success" without platform-started: not success
    if code == 0:
        return "succeeded"                  # platform-finished (or untracked test double)
    if signal in ("ack", "incompatible"):
        return "failed_before_launch"       # explicit refusal before 1cv8 started: IB untouched
    return "failed_after_launch"            # 1cv8 ran (or may have run): result not confirmed


def journal_mutex(path: Path, wait: float = JOURNAL_MUTEX_WAIT_SECONDS):
    """Short critical sections on one journal file: the detached update runner and the operator's
    resolution re-read the file under it before they write (file updates only, never a platform run)."""
    path = Path(path)
    return FileLock(path.with_name(path.name + ".mutex"), wait)


# --- Detached UpdateDBCfg: request -> runner -> recorded outcome -> evidence -------------------
# Launch and wait:
#   safe_apply (agent shell, holds the database apply lock)
#     load (in shell, as before) -> journal: db-update "requested" {request_id, plan files,
#     profile digest, update limit, launch deadline, runner_dir} -> start the detached runner
#     (new session / DETACHED_PROCESS + breakaway) -> wait while the shell budget lasts
#   runner (safe_apply.py --run-update-job <run_id>, outlives the shell)
#     liveness lock runner.alive (whole life) -> one-shot claim runner.claim (O_EXCL)
#     -> fence under the journal mutex: same run, same request, still "requested", no
#        resolution, deadline not passed, same profile -> "started" (the only launch point)
#     -> db-update.ps1 (limit = apply_update_timeout_seconds) -> fence under the mutex: exit
#        code + protocol signal ("platform-finished" required) recorded into THIS run only;
#        success re-reads the task files (sources_changed_during_apply)
#   --apply-status (any time, any shell; launches nothing)
#     reads the stage, the claim and the liveness lock; after a confirmed update writes
#     apply.json through the usual record_apply checks (sources, profile, review).
def update_run_dir(root: Path, task: str, run_id: str) -> Path:
    return root / "pilot-control" / task / "update-runs" / run_id


RUNNER_TOKEN_ENV = "HARNESS_UPDATE_RUNNER_TOKEN"


def _sha256_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def admission_problem(root: Path, task: str, db_id: str, run: dict, stage: dict, cfg: dict) -> str:
    """Re-check, right before the deferred UpdateDBCfg, on ONE parsed profile snapshot `cfg` (the
    same snapshot the launch arguments are then built from): the binding to the profile admitted
    for the load, the environment policy of the guard (production refused, server bases need
    allow_apply, credential model, no extension) and the review. '' when admitted."""
    binding = (run.get("scope") or {}).get("profile_binding")
    try:
        current = profile_digest(cfg, db_id)
    except ValueError as exc:
        return str(exc)
    import applier_guard
    guard = applier_guard.Guard(config=root / ".v8-project.json", specs_dir=root / "specs",
                                control_dir=root / "pilot-control", project_root=root)
    guard.check_environment(cfg, db_id)
    if guard.failures:
        return "допуск базы: " + "; ".join(guard.failures)
    if not binding or stage.get("admission_digest") != binding:
        return "запрос обновления не привязан к профилю, допущенному для загрузки"
    if current != binding:
        return "профиль базы изменился после загрузки (привязка прогона не совпадает)"
    review_path = root / "pilot-control" / task / "review.md"
    try:
        verdict = str(applier_guard._parse_yaml_block(review_path.read_text(encoding="utf-8-sig"))
                      .get("verdict", "")).strip().lower()
    except OSError:
        verdict = ""
    if verdict != "approved":
        return f"review: verdict='{verdict}' — требуется 'approved'"
    # the review that admitted the run still stands: same content fingerprint as recorded at the
    # load (a re-issued review of other content, or none, stops the update). Live source edits are
    # not a launch question: the update applies the loaded (reviewed) snapshot; they are caught
    # when the evidence is written (sources_changed_during_apply).
    if review_content_hash(root, task) != run.get("scope", {}).get("review_content_hash"):
        return "review: content_hash в review.md отличается от проверенного в этом прогоне"
    return ""


def credential_values(db: dict) -> list:
    """Credential values this run can see (database and repository), for masking runner output."""
    values = []
    for section in (db, db.get("repository") or {}):
        for key in ("password_env", "username_env"):
            name = str(section.get(key) or "").strip()
            if name and os.environ.get(name):
                values.append(os.environ[name])
        if section.get("username"):
            values.append(str(section["username"]))
    return sorted({v for v in values if v}, key=len, reverse=True)


def mask_values(text: str, secrets) -> str:
    """Replace every occurrence of every secret with ***, also where values overlap or nest
    (all matched spans are merged before replacing, so no fragment of a value stays)."""
    if not text or not secrets:
        return text
    spans = []
    for secret in secrets:
        start = text.find(secret)
        while start != -1:
            spans.append((start, start + len(secret)))
            start = text.find(secret, start + 1)
    if not spans:
        return text
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, pos = [], 0
    for a, b in merged:
        out.append(text[pos:a])
        out.append("***")
        pos = b
    out.append(text[pos:])
    return "".join(out)


class MaskedLog:
    """Line-buffered writer for runner.log: stdout, stderr and platform diagnostics are masked
    (credential values and redact()) BEFORE they reach the persistent file."""

    def __init__(self, fh, secrets):
        self.fh, self.secrets, self.pending = fh, list(secrets), ""

    def write(self, text):
        self.pending += text
        if "\n" in self.pending:
            done, self.pending = self.pending.rsplit("\n", 1)
            self.fh.write(redact(mask_values(done + "\n", self.secrets)))
            self.fh.flush()
        return len(text)

    def flush(self):
        pass

    def close(self):
        if self.pending:
            self.fh.write(redact(mask_values(self.pending, self.secrets)))
            self.pending = ""
        self.fh.flush()


def _update_stage(run: dict):
    found = [st for st in run.get("stages", []) if st.get("name") == "db-update"]
    return found[-1] if found else None


def _read_runs(root: Path, task: str, db_id: str) -> list:
    path = journal_path(root, task, db_id)
    if not path.is_file():
        return []
    return [r for r in json.loads(path.read_text(encoding="utf-8-sig")).get("runs", []) if r.get("db") == db_id]


def _read_run(root: Path, task: str, db_id: str, run_id: str):
    return next((r for r in _read_runs(root, task, db_id) if r.get("run_id") == run_id), None)


def _claim(run_dir: Path, by: str) -> bool:
    """OS-atomic one-shot claim of a requested update: exactly one runner ever, or a poison that
    makes every later runner refuse. True when this call created the claim."""
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(run_dir / "runner.claim"), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"by": by, "pid": os.getpid(), "at": _utc_now()}))
    return True


def _runner_alive(run_dir: Path) -> bool:
    if not (run_dir / "runner.alive").exists():
        return False  # no runner ever took the liveness lock (probing creates nothing)
    try:
        with FileLock(run_dir / "runner.alive", 0):
            return False
    except Busy:
        return True


def _deadline_passed(stage: dict) -> bool:
    from datetime import datetime, timezone
    due = stage.get("launch_deadline", "")
    return bool(due) and datetime.now(timezone.utc) > datetime.fromisoformat(due)


def update_state(root: Path, task: str, db_id: str, run_id: str, fence_wait=JOURNAL_MUTEX_WAIT_SECONDS):
    """(state, run, stage). state: succeeded | failed | unknown | not_launched | running | starting
    | absent. Reads only: never starts, claims or poisons anything. A request past its launch
    deadline (read under the journal mutex, where the launch fence decides) can never start."""
    path = journal_path(root, task, db_id)
    for _attempt in range(2):
        run = _read_run(root, task, db_id, run_id)
        stage = _update_stage(run) if run else None
        if not stage:
            return "absent", run, stage
        outcome = stage.get("outcome")
        if outcome == "succeeded":
            return "succeeded", run, stage
        if outcome in ("failed_after_launch", "failed_before_launch", "failed_no_signal", "unconfirmed_without_launch"):
            return "failed", run, stage
        if outcome == "unknown":
            return "unknown", run, stage
        if outcome == "not_started" or not stage.get("runner_dir"):
            return ("not_launched" if outcome == "not_started" else "unknown"), run, stage
        run_dir = root / stage["runner_dir"]
        if _runner_alive(run_dir):
            return ("starting" if outcome == "requested" else "running"), run, stage
        if outcome == "requested":
            claimed = (run_dir / "runner.claim").exists()
            try:
                with journal_mutex(path, fence_wait):  # inspect the launch fence under the same mutex
                    again = _update_stage(_read_run(root, task, db_id, run_id) or {})
                    if again and again.get("outcome") != outcome:
                        continue
                    if claimed or _deadline_passed(again or stage):
                        return "not_launched", run, stage
            except Busy:
                pass  # the request may still start; try again on the next poll
            return "starting", run, stage
        # started, runner gone: re-read once — it may have recorded its result just before exiting
        again = _update_stage(_read_run(root, task, db_id, run_id) or {})
        if again and again.get("outcome") != outcome:
            continue
        return "unknown", run, stage
    return "unknown", run, stage


def update_blocker(root: Path, task: str, db_id: str, run: dict, launchable_blocks: bool) -> str:
    """Read-only (before any operator attestation): a reason this pending run cannot be closed
    now, or ''. Blocks while its runner lives; with launchable_blocks also while the request can
    still be started (no poisoning allowed — e.g. --confirm-applied without attestation)."""
    stage = _update_stage(run)
    if not stage or not stage.get("runner_dir") or stage.get("outcome") not in ("requested", "started"):
        return ""
    state, _run, _stage = update_state(root, run.get("task") or task, db_id, run.get("run_id"))
    if state == "running" or (state == "starting" and (launchable_blocks or _runner_alive(root / stage["runner_dir"]))):
        return (f"обновление БД прогона {run.get('run_id')} ещё выполняет или может запустить фоновый исполнитель "
                f"— дождитесь итога: safe_apply.py --task {run.get('task')} --db {db_id} --apply-status")
    return ""


class UpdateRunnerBusy(RuntimeError):
    pass


def retire_update_request(root: Path, run: dict) -> None:
    """Called by ApplyJournal.resolve under the journal mutex, AFTER the operator attestation:
    poison the request (no runner may start it any more) and refuse while a runner lives."""
    stage = _update_stage(run)
    if not stage or not stage.get("runner_dir") or stage.get("outcome") not in ("requested", "started"):
        return
    run_dir = root / stage["runner_dir"]
    if _runner_alive(run_dir):
        raise UpdateRunnerBusy(f"прогон {run.get('run_id')}: фоновый исполнитель обновления жив")
    _claim(run_dir, "operator resolution (attested): no runner may start this request any more")
    if _runner_alive(run_dir):  # a runner took its liveness lock in between: it can no longer claim
        raise UpdateRunnerBusy(f"прогон {run.get('run_id')}: фоновый исполнитель обновления жив")


def request_update(journal, root: Path, task: str, db: dict, plan_files: list):
    """Journal the update request (before any runner exists). Returns (stage, launch token):
    only the hash of the token is stored; the token goes to the runner this call starts."""
    import uuid
    import secrets as _secrets
    from datetime import datetime, timezone, timedelta
    run_id = journal.run["run_id"]
    request_id = uuid.uuid4().hex
    # one directory per request: claim and liveness of an abandoned request never touch a new one
    run_dir = update_run_dir(root, task, run_id) / request_id[:12]
    run_dir.mkdir(parents=True, exist_ok=True)
    token = _secrets.token_hex(32)
    stage = {"name": "db-update", "outcome": "requested", "requested_at": _utc_now(),
             "request_id": request_id, "timeout_seconds": update_timeout_seconds(db),
             "launch_deadline": (datetime.now(timezone.utc) + timedelta(seconds=UPDATE_LAUNCH_GRACE_SECONDS)).isoformat(),
             "runner_dir": str(run_dir.relative_to(root)).replace("\\", "/"),
             "plan_files": list(plan_files),
             # inherited from the run (fixed before the load), never re-read from the profile here
             "admission_digest": journal.run["scope"]["profile_binding"],
             "token_sha256": _sha256_text(token)}
    journal.run["stages"].append(stage)
    journal.stage = stage
    journal._save()
    return stage, token


def _spawn_update_runner(root: Path, task: str, db_id: str, run_id: str, token: str) -> None:
    """Detach the update runner. The launch token travels only in the child's environment."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "--task", task, "--db", db_id,
           "--project-root", str(root), "--run-update-job", run_id]
    proc, _launch = spawn_detached(cmd, cwd=str(root), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=dict(os.environ, **{RUNNER_TOKEN_ENV: token}), windows_relay_default=True)
    _DETACHED.append(proc)


_DETACHED = []


def run_update_job(root: Path, task: str, db_id: str, run_id: str, token: str) -> int:
    """The detached runner: launches the requested UpdateDBCfg at most once and records its
    outcome into its own run. Only the process started by the requesting apply knows the token;
    a call without it is refused before the claim (the claim stays for the real runner)."""
    root = Path(root).resolve()
    run = _read_run(root, task, db_id, run_id)
    stage = _update_stage(run) if run else None
    # the token must belong to the LATEST request of the run: a runner of a superseded request
    # (abandoned before its start) is refused here, before any claim
    if not stage or not token or _sha256_text(token) != stage.get("token_sha256"):
        print("update runner: no valid launch token for this request — refused (internal command)", file=sys.stderr)
        return 1
    run_dir = root / stage["runner_dir"]
    if not run_dir.is_dir():
        print(f"update runner: no request directory for run {run_id}", file=sys.stderr)
        return 1
    try:
        alive = FileLock(run_dir / "runner.alive", 0).__enter__()  # held until this process ends
    except Busy:
        print("update runner: another runner of this request is alive — refused", file=sys.stderr)
        return 1
    try:
        if not _claim(run_dir, "runner"):
            print("update runner: request already claimed (by a runner or poisoned) — refused", file=sys.stderr)
            return 1
        return _run_update_claimed(root, task, db_id, run_id, run_dir)
    finally:
        alive.__exit__(None, None, None)


def _record_not_started(path: Path, run_id: str, request_id: str, reason: str) -> None:
    with journal_mutex(path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for run in data.get("runs", []):
            stage = _update_stage(run) if run.get("run_id") == run_id else None
            if stage and stage.get("request_id") == request_id and stage.get("outcome") == "requested":
                stage.update(outcome="not_started", reason=reason, at=_utc_now())
        _write_journal(path, data)


def _write_journal(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run_update_claimed(root: Path, task: str, db_id: str, run_id: str, run_dir: Path) -> int:
    global STAGE_MARKER, STAGE_TIMEOUT_SECONDS, SKILL_CWD, LAST_STAGE_SIGNAL
    path = journal_path(root, task, db_id)
    # 1. launch fence: the single point where this request may become a platform run
    with journal_mutex(path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        run = next((r for r in data.get("runs", []) if r.get("run_id") == run_id and r.get("db") == db_id), None)
        stage = _update_stage(run) if run else None
        if not stage or stage.get("runner_dir") != str(run_dir.relative_to(root)).replace("\\", "/"):
            print("update runner: the journal has no update request for this run — refused", file=sys.stderr)
            return 1
        request_id = stage.get("request_id")
        launch = child_launch_metadata()
        if launch:
            stage["background_launch"] = launch
        reason = ""
        from datetime import datetime, timezone
        if stage.get("outcome") != "requested":
            reason = f"stage is {stage.get('outcome')}, not requested"
        elif run.get("resolution"):
            reason = "run was resolved by the operator"
        elif datetime.now(timezone.utc) > datetime.fromisoformat(stage["launch_deadline"]):
            reason = "launch deadline passed"
        else:
            # ONE read of the profile: the binding and the admission are checked on it, and the
            # launch arguments are built from it (no second read between check and launch)
            db = {}
            try:
                cfg = read_profile_snapshot(root)
            except (OSError, ValueError) as exc:
                cfg, reason = None, f"реестр баз не читается: {exc}"
            if cfg is not None:
                reason = admission_problem(root, task, db_id, run, stage, cfg)
                if not reason:
                    try:
                        db = snapshot_db(cfg, db_id)
                    except ValueError as exc:
                        reason = str(exc)
                    if not reason and isinstance(sys.stdout, MaskedLog):
                        sys.stdout.secrets = sorted(set(sys.stdout.secrets) | set(credential_values(db)),
                                                    key=len, reverse=True)
            try:
                if not reason and (not db or db.get("configSrc") is None):
                    reason = "database profile unavailable"
                elif not reason and update_timeout_seconds(db) != stage.get("timeout_seconds"):
                    reason = "update limit changed after the request"
            except ValueError as exc:
                reason = str(exc)
        if reason:
            if stage.get("outcome") == "requested":
                stage.update(outcome="not_started", reason=f"runner refused to launch: {reason}", at=_utc_now())
                _write_journal(path, data)
            print(f"update runner: launch refused — {reason}", file=sys.stderr)
            return 1
        stage.update(outcome="started", started_at=_utc_now(), runner_pid=os.getpid())
        _write_journal(path, data)
    # 2. the update itself (limit: apply_update_timeout_seconds, not the shell budget)
    saved = (STAGE_MARKER, STAGE_TIMEOUT_SECONDS, SKILL_CWD)
    STAGE_MARKER = str(run_dir / "stage.marker")
    STAGE_TIMEOUT_SECONDS = stage["timeout_seconds"]
    SKILL_CWD = str(root)
    code, signal = 2, "missing"
    try:
        skills_dir = find_skills_dir(root)
        if not skills_dir.is_dir():
            skills_dir = find_skills_dir(ROOT)
        LAST_STAGE_SIGNAL = None  # set by run_skill only; never a value left by an earlier stage
        code = run_skill("db-update", build_ps_args(db, str(db.get("configSrc")), [], is_update=True), skills_dir)
        signal = LAST_STAGE_SIGNAL
    finally:
        STAGE_MARKER, STAGE_TIMEOUT_SECONDS, SKILL_CWD = saved
        _finalize_update(root, task, db_id, run_id, request_id, code, signal)
    return 0 if code == 0 else 1


def _finalize_update(root: Path, task: str, db_id: str, run_id: str, request_id: str, code: int, signal) -> str:
    """Record fence: the outcome goes into THIS run's started stage of THIS request only. Anything
    else (resolved meanwhile, another request) keeps its state; the late result is attached for
    diagnosis and never becomes success."""
    path = journal_path(root, task, db_id)
    outcome = stage_outcome(code, signal, require_finish=True)
    with journal_mutex(path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        run = next((r for r in data.get("runs", []) if r.get("run_id") == run_id and r.get("db") == db_id), None)
        stage = _update_stage(run) if run else None
        if (not stage or stage.get("request_id") != request_id or stage.get("outcome") != "started"
                or run.get("resolution")):
            if stage is not None:
                stage.setdefault("late_results", []).append(
                    {"at": _utc_now(), "request_id": request_id, "exit": code, "signal": signal,
                     "would_be": outcome})
                _write_journal(path, data)
            return "late"
        stage.update(finished_at=_utc_now(), exit=code, signal=signal, outcome=outcome)
        if outcome == "succeeded":
            # were the task files changed while the stages ran? (as the in-shell apply did)
            plan = stage.get("plan_files") or run.get("scope", {}).get("files", [])
            recorded = run.get("scope", {}).get("file_hashes", {})
            again, _ = read_snapshot(root, scope_paths(task, plan))
            moved = sorted(k for k in recorded if again.get(k) != recorded[k])
            if moved:
                run["sources_changed_during_apply"] = moved
        _write_journal(path, data)
        return outcome


def settle_update(root: Path, task: str, db_id: str, db: dict, run: dict, stage: dict) -> int:
    """After a confirmed UpdateDBCfg: the checks of the in-shell apply, then apply.json (repository
    profiles). Only for the CURRENT run of the task on the database, decided again under the
    journal mutex right before the write (an older success never overwrites a newer record).
    Idempotent: a record of this run is not written twice."""
    moved = run.get("sources_changed_during_apply")
    if moved:
        print(f"ERROR: во время apply изменились {', '.join(moved)}: загружена может быть любая версия. "
              "Evidence для помещения не записано. Верните проверенную версию или пройдите повторный "
              "review, затем повторите apply.", file=sys.stderr)
        return 1
    if not db.get("repository", {}).get("enabled"):
        return 0
    from repository_support import record_apply, receipt_root
    scope = run.get("scope", {})
    plan = stage.get("plan_files") or scope.get("files", [])
    existing = receipt_root(root, task) / "apply.json"
    with journal_mutex(journal_path(root, task, db_id)):
        runs = _read_runs(root, task, db_id)
        current = runs[-1] if runs else None
        if not current or current.get("run_id") != run.get("run_id"):
            print(f"ERROR: evidence для прогона {run.get('run_id')} не записано: актуальный прогон задачи — "
                  f"{current.get('run_id') if current else '?'}; его состояние — --apply-status", file=sys.stderr)
            return 1
        fresh = _update_stage(current)
        if not fresh or fresh.get("request_id") != stage.get("request_id") or fresh.get("outcome") != "succeeded" \
                or current.get("resolution") or current.get("sources_changed_during_apply"):
            print(f"ERROR: evidence для прогона {run.get('run_id')} не записано: состояние обновления изменилось",
                  file=sys.stderr)
            return 1
        try:
            if existing.is_file() and json.loads(existing.read_text(encoding="utf-8-sig")).get("run_id") == run.get("run_id"):
                return 0
        except (OSError, ValueError):
            pass
        try:
            record_apply(root, task, db_id, plan, str(db.get("configSrc")),
                         snapshot={"profile_hash": scope.get("profile_hash"), "file_hashes": scope.get("file_hashes")},
                         review_content_hash=scope.get("review_content_hash", ""), run_id=run.get("run_id"),
                         load_confirmation=current.get("load_confirmation"))
        except (OSError, ValueError) as exc:
            print(f"ERROR: БД обновлена, но запись evidence не удалась: {redact(str(exc))}. "
                  "Не повторять apply автоматически; помещение требует диагностики.", file=sys.stderr)
            return 1
    return 0


def report_update(root: Path, task: str, db_id: str, db: dict, state: str, run, stage) -> int:
    """One verdict for the waiting apply and for --apply-status."""
    run_id = run.get("run_id") if run else "?"
    status_cmd = f"python scripts/safe_apply.py --task {task} --db {db_id} --apply-status"
    if state == "succeeded":
        code = settle_update(root, task, db_id, db, run, stage)
        if code == 0:
            print(f"\n=== safe_apply: обновление БД подтверждено (run {run_id}, exit 0, platform-finished); "
                  "apply выполнен успешно (load-xml + update) ===")
        return code
    if state == "failed":
        print(f"=== safe_apply: update завершился с ошибкой (run {run_id}, {stage.get('outcome')}, "
              f"exit {stage.get('exit')}) ===")
        print("Восстановление — ручная процедура (внешний backup).")
        return 1
    if state in ("running", "starting"):
        print(f"=== safe_apply: обновление БД выполняется в фоне (run {run_id}, {state}, "
              f"лимит {stage.get('timeout_seconds')} с); оболочку можно закрыть. Состояние: {status_cmd} ===")
        return UPDATE_RUNNING_EXIT
    if state == "not_launched":
        print(f"=== safe_apply: загрузка выполнена, обновление БД НЕ запускалось (run {run_id}: "
              f"{stage.get('reason') or 'исполнитель не стартовал до срока'}); следующий apply потребует "
              "сверки (--resolve-unknown-outcome / --confirm-applied) ===")
        return UNRESOLVED_EXIT
    print(f"=== safe_apply: update — исход неизвестен (run {run_id}): "
          + ("фоновый исполнитель остановился без записанного итога; " if stage and stage.get("outcome") == "started" else "")
          + "загрузка выполнена, обновление БД не подтверждено. Сверьте процессы 1cv8 и состояние ИБ, затем "
            "--confirm-applied или --resolve-unknown-outcome ===")
    return UNRESOLVED_EXIT


def report_deferred_evidence(task: str, db_id: str) -> int:
    print("=== safe_apply: итог обновления записан, бюджет оболочки истёк до оформления evidence; "
          f"состояние: python scripts/safe_apply.py --task {task} --db {db_id} --apply-status ===")
    return UPDATE_RUNNING_EXIT


def wait_update(root: Path, task: str, db_id: str, run_id: str, seconds: float):
    end = time.monotonic() + max(0.0, seconds)
    while True:
        state, run, stage = update_state(root, task, db_id, run_id, fence_wait=0)
        remaining = end - time.monotonic()
        if state not in ("running", "starting") or remaining <= 0:
            return state, run, stage
        time.sleep(min(0.5, remaining))


def apply_lock_path(root: Path, db_id: str) -> Path:
    import hashlib
    return root / "logs" / "apply-locks" / (hashlib.sha256(db_id.encode("utf-8")).hexdigest()[:16] + ".lock")


def _apply_in_progress(root: Path, db_id: str) -> bool:
    """Is a safe_apply holding the database apply lock right now? (probe; creates nothing)"""
    lock = apply_lock_path(root, db_id)
    if not lock.exists():
        return False
    try:
        with FileLock(lock, 0):
            return False
    except Busy:
        return True


def run_phase_state(root: Path, db_id: str, run: dict):
    """State of a run that has not reached the update stage."""
    stages = run.get("stages", [])
    load = next((st for st in reversed(stages) if st.get("name") == "db-load-xml"), None)
    if _apply_in_progress(root, db_id) and not run.get("resolution"):
        return "running", load
    if load is None:
        return "not_launched", None
    outcome = load.get("outcome")
    if outcome in ("started", "unknown"):
        return "unknown", load
    if outcome == "succeeded":
        return "not_launched", load    # loaded, the update was never requested
    if outcome == "failed_before_launch":
        return "not_launched", load
    return "failed", load


def apply_status(root: Path, task: str, db_id: str, db: dict, wait_seconds: int, budget: ShellBudget = None) -> int:
    """--apply-status: the state of the CURRENT (latest) run of this task on this database —
    also while that run has not reached the update. Starts, claims and poisons nothing; after a
    confirmed update of the current run writes apply.json (same checks as the in-shell apply)."""
    runs = _read_runs(root, task, db_id)
    if not runs:
        print(f"=== safe_apply: по задаче {task} и базе '{db_id}' прогонов apply нет ===")
        return 2
    run = runs[-1]
    run_id = run["run_id"]
    if not _update_stage(run):
        state, load = run_phase_state(root, db_id, run)
        keeper = load_keeper_state(root, load) if load else {"alive": False, "launchable": False, "result": None}
        if (keeper.get("alive") or keeper.get("launchable")) and state != "running":
            state = "running"                   # the kept load still runs after its shell stopped waiting
        print(json.dumps({"run_id": run_id, "state": state, "phase": "load",
                          "load_outcome": load.get("outcome") if load else None,
                          "load_keeper": {"alive": keeper["alive"], "launchable": keeper.get("launchable"),
                                          "result": keeper["result"]}}, ensure_ascii=False))
        if state == "unknown" and not keeper["alive"]:
            print("  продолжение без повторной загрузки: safe_apply.py --task "
                  f"{task} --db {db_id} --continue-run (сверка основной конфигурации, затем UpdateDBCfg один раз)")
        if run.get("resolution"):
            print(f"=== safe_apply: прогон {run_id} закрыт оператором; обновление не запускалось ===")
            return UNRESOLVED_EXIT
        if state == "running":
            print(f"=== safe_apply: прогон {run_id} ещё выполняется (загрузка или подготовка обновления) ===")
            return UPDATE_RUNNING_EXIT
        if state == "failed":
            print(f"=== safe_apply: загрузка прогона {run_id} завершилась с ошибкой ({load.get('outcome')}) ===")
            return 1
        print(f"=== safe_apply: прогон {run_id}: обновление БД не запускалось, исход загрузки — "
              f"{load.get('outcome') if load else 'нет'}; см. журнал и шаги восстановления ===")
        return UNRESOLVED_EXIT
    wait = min(max(wait_seconds, 0), STATUS_WAIT_LIMIT_SECONDS)
    state, run, stage = wait_update(root, task, db_id, run_id, min(wait, budget.remaining()) if budget else wait)
    if budget and budget.remaining() <= 0:
        if state in ("running", "starting"):
            return report_update(root, task, db_id, db, state, run, stage)
        if state == "succeeded":
            return report_deferred_evidence(task, db_id)
    kept = settle_continued_snapshot(root, task, db_id, run_id)
    if kept:
        print(f"ERROR: очистка снимка после --continue-run не выполнена: {kept}", file=sys.stderr)
        return 2
    if run.get("resolution"):
        print(f"=== safe_apply: прогон {run_id} закрыт оператором ({run['resolution'].get('method') or run['resolution'].get('reason')}); "
              f"обновление: {stage.get('outcome')} ===")
        return 0 if state == "succeeded" else UNRESOLVED_EXIT
    print(json.dumps({"run_id": run_id, "state": state, "phase": "update", "outcome": stage.get("outcome"),
                      "requested_at": stage.get("requested_at"), "started_at": stage.get("started_at"),
                      "finished_at": stage.get("finished_at"), "exit": stage.get("exit"),
                      "signal": stage.get("signal"), "timeout_seconds": stage.get("timeout_seconds")},
                     ensure_ascii=False))
    return report_update(root, task, db_id, db, state, run, stage)


# --- Confirmation of an already applied change after an interrupted run --------------------
# A run whose load is confirmed but whose update outcome is unknown (shell killed, timeout,
# budget). Publication to the repository takes objects from the MAIN configuration, so the
# database configuration is neither required nor checked: --confirm-applied closes the run only
# after a read-only point dump (DumpConfigToFiles -listFile <task objects>) of the main
# configuration in which every task file equals the verified source snapshot. No
# LoadConfigFromFiles / UpdateDBCfg, no backup, no DumpDBCfg / CF / DT, no temporary infobase.
CONFIRM_METHOD = "main-configuration-verified-after-interrupted-apply"
# Separate compatibility marker of the point-dump check: an installed db-verify-applied.ps1 from an
# earlier Harness also speaks HARNESS_STAGE_PROTOCOL: 1 but runs DumpDBCfg / a temporary
# infobase; without this marker --confirm-applied does not start PowerShell at all.
VERIFY_PROTOCOL_TOKEN = "HARNESS_VERIFY_PROTOCOL: main-config-point-dump/1"
VERIFY_SKILL = "db-verify-applied"
SCOPE_SERVICE_FILES = ("ConfigDumpInfo.xml", "VERSION")


def scope_paths(task: str, plan_files: list[str]) -> list[str]:
    return list(plan_files) + [f"specs/{task}/03_solution_spec.md", f"specs/{task}/06_change_report.md",
                               f"pilot-control/{task}/review.md"]


def _normalize(data: bytes) -> bytes:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.replace(b"\r\n", b"\n")


def read_snapshot(root: Path, paths: list[str], blobs: dict = None):
    """One read per file: raw SHA-256 (evidence) and BOM/EOL-normalised SHA-256 (comparison with
    platform dumps) of the SAME bytes. Missing file -> None. blobs: filled with those bytes."""
    import hashlib
    raw, norm = {}, {}
    for rel in paths:
        path = root / rel
        if path.is_file():
            data = path.read_bytes()
            raw[rel] = hashlib.sha256(data).hexdigest()
            norm[rel] = hashlib.sha256(_normalize(data)).hexdigest()
            if blobs is not None:
                blobs[rel] = data
        else:
            raw[rel] = norm[rel] = None
    return raw, norm


LOAD_SERVICE_FILE = "ConfigDumpInfo.xml"


def build_load_snapshot(root: Path, task: str, config_src: str, plan_files: list[str], blobs: dict) -> Path:
    """Directory the platform loads from: exactly the plan files, written from the bytes that
    matched the review (not re-read from configSrc), in the same layout relative to configSrc, so
    db-load-xml keeps its usual partial-load list (-ConfigDir <snapshot> -Mode Partial -Files ...).
    ConfigDumpInfo.xml of configSrc is copied as the platform's service file (-updateConfigDumpInfo
    writes it); it is not part of the reviewed scope and never loaded as an object."""
    import hashlib, uuid
    prefix = config_src.replace("\\", "/").rstrip("/") + "/"
    folder = root / "logs" / "apply-snapshots" / f"{task}-{uuid.uuid4().hex[:8]}"
    src = folder / "src"
    for rel in plan_files:
        target = src / rel[len(prefix):]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blobs[rel])
        if hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(blobs[rel]).hexdigest():
            raise OSError(f"snapshot write mismatch: {rel}")
    service = root / config_src / LOAD_SERVICE_FILE
    if service.is_file() and not (src / LOAD_SERVICE_FILE).exists():
        (src / LOAD_SERVICE_FILE).write_bytes(service.read_bytes())
    return src


# Load outcomes after which no Designer started by this stage can still be running:
# the platform finished (PowerShell returned from Start-Process -Wait) or was proven not started.
LOAD_ENDED = ("succeeded", "failed_after_launch", "failed_before_launch", "unconfirmed_without_launch")


def remove_load_snapshot(root: Path, snapshot_rel: str):
    """(removed, error). removed is True only when the snapshot folder really is absent."""
    import shutil
    if not snapshot_rel:
        return True, ""
    folder = (root / snapshot_rel).parent
    if folder.parent != (root / "logs" / "apply-snapshots"):
        return False, f"путь снимка вне logs/apply-snapshots: {snapshot_rel}"
    error = ""
    if folder.exists():
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            error = str(exc)
    if folder.exists():
        return False, error or "каталог остался"
    return True, ""


def _record_removal(run: dict, root: Path, reason: str) -> bool:
    rel = run.get("scope", {}).get("load_snapshot", "")
    removed, error = remove_load_snapshot(root, rel)
    if removed:
        run["load_snapshot_state"] = f"removed: {reason}"
        run.pop("load_snapshot_error", None)
    else:
        run["load_snapshot_state"] = f"remove_failed: {reason}"
        run["load_snapshot_error"] = error
        print(f"WARN: снимок загрузки {rel} не удалён ({error}). Путь сохранён в журнале; повторная "
              "очистка — при следующем safe_apply по этой задаче и базе.", file=sys.stderr)
    return removed


def settle_load_snapshot(journal, root: Path, config_src: str, snapshot_dir: Path, outcome: str,
                         plan_files: list[str] = ()) -> None:
    """The snapshot lives until the load outcome is established. Ended -> ConfigDumpInfo.xml goes
    back to configSrc only after a confirmed successful load, then the snapshot is removed.
    Unknown (timeout, no protocol signal) -> the Designer may still read it: kept, referenced in
    the journal until the run is resolved (--resolve-unknown-outcome / --confirm-applied)."""
    if outcome not in LOAD_ENDED:
        journal.run["load_snapshot_state"] = f"kept: load outcome {outcome}"
        journal._save()
        return
    service = snapshot_dir / LOAD_SERVICE_FILE
    in_plan = (config_src.replace("\\", "/").rstrip("/") + "/" + LOAD_SERVICE_FILE) in plan_files
    if outcome == "succeeded" and service.is_file() and not in_plan:
        try:
            (root / config_src / LOAD_SERVICE_FILE).write_bytes(service.read_bytes())
        except OSError as exc:
            print(f"WARN: {LOAD_SERVICE_FILE} не перенесён из снимка: {exc}", file=sys.stderr)
    _record_removal(journal.run, root, f"load {outcome}")
    journal._save()


def release_resolved_snapshots(journal) -> None:
    """Remove the snapshots that nothing can read any more; nothing is loaded.
    - resolved runs (operator --resolve-unknown-outcome / --confirm-applied) — also when the runner
      stopped before it recorded "kept" (snapshot referenced, stage started, no state);
    - runs whose load ended or never started but whose earlier removal failed (retry).
    Unresolved runs with an unknown load outcome keep their snapshot."""
    changed = False
    root = journal.path.parent.parent.parent
    for run in journal.data.get("runs", []):
        state = str(run.get("load_snapshot_state", ""))
        if not run.get("scope", {}).get("load_snapshot") or state.startswith("removed"):
            continue
        load = [st for st in run.get("stages", []) if st.get("name") == "db-load-xml"]
        ended = bool(load) and load[-1].get("outcome") in LOAD_ENDED + ("not_started",)
        if run.get("resolution"):
            reason = "run resolved"
        elif state.startswith("remove_failed") and (ended or not load):
            reason = "retry"
        else:
            continue
        _record_removal(run, root, reason)
        changed = True
    if changed and not journal.legacy:
        journal._save()


def snapshot_config_dir(ps_args: list[str], snapshot_dir: Path) -> list[str]:
    """Replace -ConfigDir <configSrc> by the snapshot directory."""
    out = list(ps_args)
    out[out.index("-ConfigDir") + 1] = str(snapshot_dir)
    return out


def scope_hashes(root: Path, paths: list[str]) -> dict:
    return read_snapshot(root, paths)[0]


def review_content_hash(root: Path, task: str) -> str:
    """content_hash written by the reviewer in pilot-control/<TASK>/review.md ('' when absent)."""
    path = root / "pilot-control" / task / "review.md"
    if not path.is_file():
        return ""
    m = re.search(r"```yaml\s*\n(.*?)```", path.read_text(encoding="utf-8-sig", errors="replace"), re.S)
    if not m:
        return ""
    hit = re.search(r"^content_hash:\s*([0-9a-fA-F]{64})\s*$", m.group(1), re.M)
    return hit.group(1).lower() if hit else ""


def check_reviewed_snapshot(root: Path, task: str, plan_files: list[str], snap_raw: dict):
    """The snapshot about to be loaded/confirmed must be exactly what the review approved.
    Returns (fingerprint, error text or '')."""
    import review_fingerprint
    stored = review_content_hash(root, task)
    if not stored:
        return "", ("review.md без content_hash — требуется повторный review "
                    f"(python scripts/review_fingerprint.py --task {task}); Harness отпечаток за ревьюера не пишет")
    try:
        actual = review_fingerprint.from_hashes(plan_files, snap_raw)
    except ValueError as exc:
        return "", str(exc)
    if actual != stored:
        return actual, "список файлов 06 или их содержимое отличаются от проверенных в review (content_hash)"
    return actual, ""


def run_scope(root: Path, task: str, repo_db: dict, config_src: str, plan_files: list[str],
              file_hashes: dict = None) -> dict:
    from repository_support import fingerprint, required_objects
    return {"profile_hash": fingerprint(repo_db), "files": sorted(plan_files),
            "objects": required_objects(config_src, plan_files),
            "file_hashes": file_hashes if file_hashes is not None else scope_hashes(root, scope_paths(task, plan_files))}


def normalized_text_hash(path: Path):
    """Content hash that ignores a UTF-8 BOM and CRLF/LF: the platform writes both its own way."""
    import hashlib
    if not path.is_file():
        return None
    return hashlib.sha256(_normalize(path.read_bytes())).hexdigest()


def compare_verified_files(source_hashes: dict, config_src: str, evidence: Path, files_rel: list[str],
                           source_blobs: dict = None) -> list[dict]:
    """source_hashes: normalised hashes of the snapshot taken BEFORE the platform check,
    keyed by project-relative path — the dumps are compared with that snapshot, not with
    whatever the source files contain at comparison time. source_blobs: the bytes of that same
    read; an .xml dump whose normalised hash differs is then compared by xml_equivalence, which
    allows only CRLF/LF and the spaces/tabs of indentation between elements of element-only
    content; everything else, and anything it cannot confirm, is a difference. Called only after
    verification_failure found the dump complete."""
    prefix = config_src.replace("\\", "/").rstrip("/") + "/"
    rows = []
    for rel in files_rel:
        if Path(rel).name in SCOPE_SERVICE_FILES:
            rows.append({"file": rel, "skipped": "service file, not part of a partial load"})
            continue
        row = {"file": rel, "source": source_hashes.get(prefix + rel),
               "main": normalized_text_hash(evidence / "main" / rel)}
        row["equal"] = bool(row["source"]) and row["source"] == row["main"]
        if row["equal"]:
            row["equal_by"] = "bytes (BOM/EOL normalised)"
        elif row["source"] and row["main"] and rel.lower().endswith(".xml") and source_blobs \
                and (prefix + rel) in source_blobs:
            from xml_equivalence import equivalent
            same, reason, stats = equivalent(source_blobs[prefix + rel], (evidence / "main" / rel).read_bytes())
            row["equal"] = same
            if same:
                row["equal_by"] = (f"xml: only indentation ({stats['whitespace']} inter-element runs) "
                                   f"and line ends ({stats['crlf']} CRLF/LF) differ")
            else:
                row["difference"] = reason
        rows.append(row)
    return rows


# matched case-insensitively (casefold) against every line of every /Out of the point check
REPOSITORY_FAILURE_LINES = ("Соединение с хранилищем конфигурации не установлено",
                            "Ошибка соединения с хранилищем конфигурации", "Не удалось подключиться к хранилищу",
                            "Ошибка работы с хранилищем конфигурации", "Ошибка аутентификации",
                            "Идентификация пользователя не выполнена", "Authentication error",
                            "Authentication failed")
_FAILURE_MARKERS = tuple(m.casefold() for m in REPOSITORY_FAILURE_LINES)


def verification_failure(evidence: Path, report: dict, code: int, signal) -> str:
    """The precise reason a point check is not complete, '' if the platform side is complete.
    Checked before (and independently of) the file comparison: a matching XML never makes an
    incomplete or failed dump acceptable."""
    if not report:
        return "verify.json отсутствует или не читается — итог шагов платформы неизвестен"
    for name in sorted(p.name for p in evidence.glob("*.out.txt")) if evidence.is_dir() else []:
        try:
            text = (evidence / name).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if any(marker in line.casefold() for marker in _FAILURE_MARKERS):
                return f"в /Out ({name}) зафиксирована ошибка подключения: {redact(line.strip())[:200]}"
    failed = [st for st in report.get("steps") or [] if isinstance(st, dict) and st.get("ok") is False]
    if report.get("completed") is not True or failed:
        steps = "; ".join(f"{st.get('step')}: exit {st.get('exit')}, /DumpResult {st.get('dump_result')}, "
                          f"ok {str(st.get('ok')).lower()}"
                          for st in report.get("steps") or [] if isinstance(st, dict)) or "шаги не записаны"
        return f"verify.json: completed={str(report.get('completed')).lower()} ({steps})"
    if code != 0 or signal != "platform-finished":
        return f"проверка завершилась с exit {code}, сигнал {signal}"
    return ""


def legacy_scope(root: Path, task: str, run: dict, repo_db: dict, objects: list[str]):
    """Runs recorded before scope recording: the lock-refresh receipt written by the same safe_apply
    call right before the run is the record of its profile and objects."""
    from repository_support import receipt_root, read_json
    best = None
    for path in sorted(receipt_root(root, task).glob("*/receipt.json")):
        try:
            entry = read_json(path)
        except (OSError, ValueError):
            continue
        if entry.get("operation") == "lock" and entry.get("lock_kind") == "refresh" \
                and entry.get("state") == "succeeded" and str(entry.get("started_at", "")) <= str(run.get("started_at", "")):
            best = (path, entry)
    if best is None:
        raise ValueError("прогон записан без scope, и перед ним нет подтверждённого lock-refresh этой задачи")
    path, entry = best
    return {"profile_hash": entry.get("profile_hash"), "objects": entry.get("objects", []),
            "basis": str(path.relative_to(root)).replace("\\", "/")}


def confirm_applied(root: Path, task: str, db_id: str, db: dict, config_src: str, journal, pending, args,
                    stage_budget, budget: ShellBudget, mode: str = "confirm", admitted_profile: str = "") -> int:
    """mode confirm: --confirm-applied (closes a run whose load is confirmed; update not repeated).
    mode continue: --continue-run (a run whose load outcome is unknown: the load is confirmed on the
    main configuration, then UpdateDBCfg runs once under the same run_id; no second load)."""
    global STAGE_TIMEOUT_SECONDS
    label = "continue-run" if mode == "continue" else "confirm-applied"

    def block(msg: str) -> int:
        print(f"ERROR {label}: {msg}. "
              + ("Продолжение не записано, обновление не запускалось; помещение остаётся заблокированным."
                 if mode == "continue" else "Подтверждение не записано; помещение остаётся заблокированным."),
              file=sys.stderr)
        return UNRESOLVED_EXIT

    if args.resolve_unknown_outcome:
        print("ERROR: --confirm-applied и --resolve-unknown-outcome несовместимы", file=sys.stderr)
        return 2
    if not db.get("repository", {}).get("enabled"):
        print(f"ERROR: --{label} — только для ИБ с хранилищем (продолжение diff → помещение); "
              "для остальных — --resolve-unknown-outcome и повторный apply", file=sys.stderr)
        return 2
    if not pending:
        print(f"ERROR: по базе '{db_id}' нет незавершённого apply — подтверждать нечего", file=sys.stderr)
        return 2
    # 1. the unfinished run belongs to this task and this database, and is the only one
    for j, run, why in pending:
        if j is None or j.legacy or j.path != journal.path:
            return block(f"незавершённый apply задачи {run.get('task')} (run {run.get('run_id')}): {why} — "
                         "это не прогон этой задачи по этой базе")
    run_ids = {run.get("run_id") for _j, run, _w in pending}
    runs = journal.data.get("runs", [])
    if len(run_ids) != 1 or not runs or runs[-1].get("run_id") not in run_ids:
        return block("незавершённых прогонов несколько или незавершённый прогон не последний в журнале")
    run = runs[-1]
    stages = {st.get("name"): st for st in run.get("stages", [])}
    load = stages.get("db-load-xml")
    if mode == "continue":
        state = load.get("outcome") if load else "не запускалась"
        if state not in ("unknown", "started") and not (state == "succeeded" and load.get("confirmed")):
            return block(f"продолжение — только для прогона с неизвестным исходом загрузки; у прогона "
                         f"{run.get('run_id')} загрузка: {state}"
                         + (" (используйте --confirm-applied или --apply-status)" if state == "succeeded" else ""))
        if "db-update" in stages:
            state, _r, _s = update_state(root, task, db_id, run.get("run_id"))
            if state != "not_launched":
                return block(f"обновление прогона {run.get('run_id')} уже запрашивалось ({stages['db-update'].get('outcome')}, "
                             f"{state}): исполнитель мог начать UpdateDBCfg — второй запуск не выполняется; "
                             "состояние: --apply-status")
        keeper = load_keeper_state(root, load)
        if keeper["alive"] or keeper["launchable"]:
            return block("загрузка ещё выполняется или может стартовать под хранителем стадии — дождитесь её "
                         "итога (--apply-status)")
        scope = run.get("scope") or {}
        if not scope.get("profile_binding") or not scope.get("load_snapshot"):
            return block("прогон записан без привязки профиля или проверенного снимка — продолжение невозможно, "
                         "только --resolve-unknown-outcome")
        if not admitted_profile or admitted_profile != scope["profile_binding"]:
            return block("профиль базы отличается от профиля, допущенного для загрузки этого прогона")
        if not (root / scope["load_snapshot"]).is_dir():
            return block(f"проверенный снимок загрузки {scope['load_snapshot']} не найден")
    elif not load or load.get("outcome") != "succeeded":
        state = load.get("outcome") if load else "не запускалась"
        return block(f"загрузка прогона {run.get('run_id')} не подтверждена ({state}): основная конфигурация "
                     "могла не получить правку")
    # 2. sources of the task
    plan_files = read_change_report_files(root / "specs", task, config_src, root)
    if not plan_files:
        return block(f"не найдены файлы в 06_change_report.md задачи {task}")
    for p in plan_files:
        if not (root / p).is_file():
            return block(f"файл плана отсутствует: {p}")
    files_rel = (normalize_files_for_powershell(config_src, plan_files) if normalize_files_for_powershell
                 else normalize_files(config_src, plan_files))
    # 2a. the installed verification skill must be the point-dump one
    skills_dir = find_skills_dir(root)
    if not skills_dir.is_dir():
        skills_dir = find_skills_dir(ROOT)
    verify_script = skills_dir / VERIFY_SKILL / "scripts" / f"{VERIFY_SKILL}.ps1"
    try:
        compatible = VERIFY_PROTOCOL_TOKEN in verify_script.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        compatible = False
    if not compatible:
        return block(f"навык {verify_script} не поддерживает точечную сверку ({VERIFY_PROTOCOL_TOKEN}) — "
                     "обновите Harness; PowerShell не запускался")
    # 3. spec, review and the rest of the guard
    if run_guard(task, db_id, config_src, files_rel, str(root), baseline=str(args.baseline), op="verify-loaded", budget=budget) != 0:
        return block("guard не пройден (spec/review/scope/окружение)")
    # 4..8 hold the database against repository operations: a parallel unlock/commit cannot pass
    # between the capture check and the evidence/resolution written below
    from safe_repository import database_hold
    hold = database_hold(root, db_id, task, f"confirm-applied run {run.get('run_id')}")
    try:
        hold.__enter__()
    except (ValueError, OSError) as exc:
        return block(redact(str(exc)))
    try:
        code = _confirm_held(root, task, db_id, db, config_src, journal, run, args, stage_budget,
                             plan_files, files_rel, skills_dir, block, hold, budget, mode)
    finally:
        hold.__exit__(None, None, None)
    if mode != "continue" or code != "continue":
        return code
    return _continue_with_update(root, task, db_id, db, journal, run, plan_files, budget)


CONTINUE_METHOD = "main-configuration-verified-after-unknown-load"


def _confirm_load(root, run, journal, attempt, basis, lock_basis, config_src, plan_files):
    """--continue-run: the unknown load of THIS run is confirmed by the point dump of the main
    configuration (== the reviewed snapshot the run loaded); the keeper's result, when present,
    is recorded as well. The stage keeps its original outcome next to the confirmation."""
    load = [st for st in run.get("stages", []) if st.get("name") == "db-load-xml"][-1]
    keeper = load_keeper_state(root, load)["result"]
    proves_end = bool(keeper) and keeper.get("exit") == 0 and keeper.get("signal") == "platform-finished" \
        and not keeper.get("timed_out")
    confirmation = {
        "method": CONTINUE_METHOD, "run_id": run.get("run_id"), "verified_at": attempt["finished_at"],
        "evidence": attempt["evidence"], "scope_basis": basis,
        "lock_basis": str(Path(lock_basis).relative_to(root)).replace("\\", "/"),
        "keeper_result": ({k: keeper.get(k) for k in ("exit", "signal", "timed_out", "finished_at")}
                          if keeper else None),
        "keeper_proves_platform_end": proves_end,
        "checks": ["no process refers to the infobase", "profile == run's profile_binding", "scope and capture",
                   "review content == run's review", "task files == the run's verified snapshot",
                   "main configuration (point dump of task objects) == verified snapshot"]}
    if load.get("outcome") != "succeeded":
        load["original_outcome"], load["original_exit"] = load.get("outcome"), load.get("exit")
    load.update(outcome="succeeded", confirmed=confirmation)
    run["load_confirmation"] = confirmation
    journal.run = run
    journal._save()
    # the verified snapshot stays until the update request is journaled: a stop or a missing budget
    # here leaves everything a repeated --continue-run needs (it re-verifies, same run_id)
    print(f"=== safe_apply: загрузка прогона {run.get('run_id')} подтверждена по основной конфигурации "
          f"({CONTINUE_METHOD}{'; хранитель стадии: exit 0, platform-finished' if proves_end else ''}) ===")
    return "continue"


def _continue_with_update(root, task, db_id, db, journal, run, plan_files, budget) -> int:
    """UpdateDBCfg of the SAME run, requested once (the run has no db-update stage), through the
    detached update runner; apply.json only after its confirmed outcome (settle_update)."""
    journal.run = run
    try:
        with journal_mutex(journal.path, min(JOURNAL_MUTEX_WAIT_SECONDS, budget.remaining())):
            journal.reload()
            budget.timeout(float("inf"), UPDATE_REQUEST_MIN_SECONDS)
            old = _update_stage(journal.run)
            if old is not None:
                # an earlier request of this run: only one that provably never started is superseded
                proof = abandoned_request_proof(root, old)
                if not proof:
                    print(f"ERROR continue-run: прежний запрос обновления прогона {journal.run['run_id']} мог запустить "
                          "UpdateDBCfg — повтор не выполняется; состояние: --apply-status", file=sys.stderr)
                    return UNRESOLVED_EXIT
                old.update(outcome="not_started", superseded_at=_utc_now(),
                           reason=f"superseded by --continue-run: {proof}")
            stage, token = request_update(journal, root, task, db, plan_files)
    except InsufficientShellBudget:
        print("=== safe_apply: загрузка подтверждена, но бюджета оболочки не хватает на запрос обновления; "
              "повторите --continue-run (обновление ещё не запрашивалось) ===")
        return BUDGET_EXIT
    except (OSError, ValueError, KeyError, Busy) as exc:
        print(f"ERROR: запрос обновления не записан: {redact(str(exc))}; обновление БД не запускалось", file=sys.stderr)
        return UNRESOLVED_EXIT
    run_id = run["run_id"]
    print(f"=== safe_apply: продолжение прогона {run_id}: UpdateDBCfg передан фоновому исполнителю "
          f"(лимит {stage['timeout_seconds']} с), LoadConfigFromFiles не повторяется ===", flush=True)
    try:
        _spawn_update_runner(root, task, db_id, run_id, token)
    except OSError as exc:
        _claim(root / stage["runner_dir"], "continue-run: runner could not be started")
        _record_not_started(journal.path, run_id, stage["request_id"], f"runner could not be started: {exc}")
        print(f"ERROR: фоновый исполнитель обновления не запущен: {redact(str(exc))}", file=sys.stderr)
        return UNRESOLVED_EXIT
    state, run, stage = wait_update(root, task, db_id, run_id, min(stage_timeout_seconds(db), budget.remaining()))
    if budget.remaining() <= 0:
        if state in ("running", "starting"):
            return report_update(root, task, db_id, db, state, run, stage)
        if state == "succeeded":
            return report_deferred_evidence(task, db_id)
    kept = settle_continued_snapshot(root, task, db_id, run_id)
    code = report_update(root, task, db_id, db, state, run, stage)
    if kept:
        print(f"ERROR: очистка снимка после --continue-run не выполнена: {kept}", file=sys.stderr)
        return code or 2
    return code


def abandoned_request_proof(root: Path, stage: dict) -> str:
    """Why this update request can never start the platform any more ('' if it might). Called under
    the journal mutex, where the runner's launch fence decides: not_started was recorded; or the
    request is still 'requested', no runner of it is alive, and its launch deadline passed (the
    fence refuses) or its claim was used by a runner that died before the fence."""
    outcome = stage.get("outcome")
    if outcome == "not_started":
        return f"not_started ({stage.get('reason', '')})"
    if outcome != "requested" or not stage.get("runner_dir"):
        return ""
    run_dir = root / stage["runner_dir"]
    if _runner_alive(run_dir):
        return ""
    if _deadline_passed(stage):
        return "never started: launch deadline passed, no runner alive"
    if (run_dir / "runner.claim").exists():
        return "never started: claimed by a runner that died before the launch fence"
    return ""


def settle_continued_snapshot(root: Path, task: str, db_id: str, run_id: str) -> str:
    """--continue-run keeps the verified snapshot until the hand-over is durable: the runner passed
    its launch fence (the update is started or finished), so no repeat can re-verify any more.
    Before ConfigDumpInfo.xml is copied back and the snapshot removed, the CURRENT profile is read
    once and must equal the run's profile_binding; configSrc comes from that same checked read.
    Returns '' (settled or nothing to do) or the reason the snapshot was kept."""
    with journal_mutex(journal_path(root, task, db_id)):
        journal = ApplyJournal(root, task, db_id)
        run = next((r for r in journal.data.get("runs", []) if r.get("run_id") == run_id), None)
        stage = _update_stage(run) if run else None
        if not run or not run.get("load_confirmation") or not stage:
            return ""
        if stage.get("outcome") in ("requested", "not_started"):
            return ""                   # not handed over yet: a repeat may still need the snapshot
        snapshot = (run.get("scope") or {}).get("load_snapshot")
        if not snapshot or str(run.get("load_snapshot_state", "")).startswith("removed"):
            return ""
        binding = (run.get("scope") or {}).get("profile_binding")
        try:
            cfg = read_profile_snapshot(root)
            current = profile_digest(cfg, db_id)
            config_src = str(snapshot_db(cfg, db_id).get("configSrc") or "").strip()
        except (OSError, ValueError) as exc:
            return f"профиль базы не читается ({redact(str(exc))}) — снимок {snapshot} сохранён"
        if not binding or current != binding:
            return (f"профиль базы '{db_id}' отличается от профиля, допущенного для прогона {run_id} "
                    f"(scope.profile_binding) — снимок {snapshot} сохранён, ConfigDumpInfo.xml не копируется")
        if not config_src:
            return f"configSrc не задан в проверенном профиле — снимок {snapshot} сохранён"
        journal.run = run
        settle_load_snapshot(journal, root, config_src, root / snapshot, "succeeded",
                             stage.get("plan_files") or (run.get("scope") or {}).get("files", []))
        return ""


def _confirm_held(root, task, db_id, db, config_src, journal, run, args, stage_budget,
                  plan_files, files_rel, skills_dir, block, hold, budget, mode="confirm"):
    global STAGE_TIMEOUT_SECONDS
    # 4. profile, scope and capture
    try:
        from repository_support import profile as repository_profile, required_objects, confirmed_lock_basis, fingerprint
        repo_db = repository_profile(root, db_id, "commit")
        # the snapshot that the platform check is compared with and that apply.json records
        snap_blobs = {}
        snap_raw, snap_norm = read_snapshot(root, scope_paths(task, plan_files), snap_blobs)
        current = run_scope(root, task, repo_db, config_src, plan_files, file_hashes=snap_raw)
        recorded = run.get("scope")
        if recorded:
            basis = "scope записан прогоном"
            if recorded.get("profile_hash") != current["profile_hash"]:
                return block("профиль базы/хранилища отличается от профиля прерванного прогона")
            if recorded.get("files") != current["files"] or recorded.get("objects") != current["objects"]:
                return block("состав файлов/объектов задачи отличается от прерванного прогона")
            changed = sorted(k for k in current["file_hashes"] if current["file_hashes"][k] != recorded.get("file_hashes", {}).get(k))
            review_rel = f"pilot-control/{task}/review.md"
            if review_rel in changed:
                # a new review of the SAME files (old run, old review format, re-issued verdict) is no
                # change of what was loaded: accepted only when its content_hash matches the snapshot
                _rh, review_error = check_reviewed_snapshot(root, task, plan_files, snap_raw)
                if not review_error and all(current["file_hashes"][p] == recorded.get("file_hashes", {}).get(p)
                                            for p in plan_files):
                    changed.remove(review_rel)
                    basis += "; review переиздан для того же содержимого"
            if changed:
                return block("после прерванного прогона изменены: " + ", ".join(changed))
        else:
            legacy = legacy_scope(root, task, run, repo_db, current["objects"])
            basis = f"прогон без scope; профиль и объекты — по lock-refresh {legacy['basis']}"
            if legacy["profile_hash"] != current["profile_hash"]:
                return block("профиль базы/хранилища отличается от профиля lock-refresh прерванного прогона")
            if not set(current["objects"]) <= set(legacy["objects"]):
                return block("объекты задачи шире объектов lock-refresh прерванного прогона")
        lock_basis = confirmed_lock_basis(root, task, repo_db, current["objects"])
        reviewed_hash, review_error = check_reviewed_snapshot(root, task, plan_files, snap_raw)
        if review_error:
            return block(review_error)
    except (ValueError, OSError) as exc:
        return block(redact(str(exc)))
    if mode == "continue" and current["file_hashes"] != (run.get("scope") or {}).get("file_hashes"):
        return block("файлы задачи отличаются от проверенного снимка, загруженного этим прогоном")
    if args.dry_run:
        print(f"=== safe_apply: --dry-run — проверки {'continue-run' if mode == 'continue' else 'confirm-applied'} "
              "пройдены, платформа не запускалась ===")
        return 0
    # 5. actual state of the infobase (read-only platform steps)
    from datetime import datetime, timezone
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    evidence = root / "pilot-control" / task / "apply-verify" / f"{run.get('run_id')}-{stamp}"
    verify_args = build_ps_args(db, config_src, files_rel, is_update=True)
    verify_args += ["-ConfigDir", config_src, "-Files", ",".join(files_rel),
                    "-ObjectNames", ",".join(current["objects"]), "-EvidenceDir", str(evidence)]
    verify_args += repository_load_args(repo_db["repository"])
    # call parameter, never a profile key: a profile change would change its fingerprint and break
    # the binding to the run's scope / lock-refresh receipt
    limit = args.verify_timeout_seconds or stage_timeout_seconds(db)
    STAGE_TIMEOUT_SECONDS = stage_budget(VERIFY_SKILL, limit)
    if not STAGE_TIMEOUT_SECONDS:
        return BUDGET_EXIT
    attempt = {"started_at": _utc_now(), "evidence": str(evidence.relative_to(root)).replace("\\", "/"),
               "timeout_seconds": STAGE_TIMEOUT_SECONDS, "state": "started"}
    if getattr(args, "baseline_confirmation", None):
        attempt["baseline_confirmation"] = args.baseline_confirmation
    run.setdefault("verifications", []).append(attempt)
    journal._save()
    hold_rel = str(hold.receipt_file.relative_to(root)).replace("\\", "/")

    def keep_hold(why: str) -> None:
        # the Designer may still be alive: the database stays held until the operator check + --reconcile
        hold.keep(f"point dump of run {run.get('run_id')}: {why}; a 1cv8 Designer may still be running")
        attempt.update(state="unknown", hold=hold_rel, finished_at=attempt.get("finished_at") or _utc_now())
        journal._save()

    try:
        code = run_skill(VERIFY_SKILL, verify_args, skills_dir)
    except BaseException:                       # KeyboardInterrupt, SystemExit, ...: completion unknown
        keep_hold("interrupted while the verification stage was running")
        raise
    attempt.update(finished_at=_utc_now(), exit=code, signal=LAST_STAGE_SIGNAL)
    # Completion of the Designer is known only from the skill's own markers: "platform-finished"
    # (Start-Process -Wait returned) or a refusal before launch ("ack" / "incompatible").
    if LAST_STAGE_SIGNAL not in ("platform-finished", "ack", "incompatible"):
        why = (f"timed out after {STAGE_TIMEOUT_SECONDS} s" if code == STAGE_TIMEOUT_EXIT
               else f"PowerShell ended (exit {code}, signal {LAST_STAGE_SIGNAL}) without confirming that the Designer finished")
        keep_hold(why)
        if code == STAGE_TIMEOUT_EXIT and STAGE_TIMEOUT_SECONDS < limit:
            print("=== safe_apply: точечная сверка исчерпала общий бюджет; "
                  f"состояние прогона: python scripts/safe_apply.py --task {task} --db {db_id} --apply-status ===")
        return block(f"точечная выгрузка: {why}; 1cv8 мог остаться. База остаётся занятой: убедитесь, что "
                     "Designer по этой базе не работает, затем "
                     f"python scripts/safe_repository.py --reconcile {hold.receipt_file} --reason \"<что проверено>\"")
    report = {}
    try:
        report = json.loads((evidence / "verify.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    if not isinstance(report, dict):
        report = {}
    # the outcome of the dump is checked BEFORE any dumped file is read or parsed: a failed or
    # unconfirmed dump is refused whatever the files contain
    platform_failure = ("" if LAST_STAGE_SIGNAL == "ack"
                        else verification_failure(evidence, report, code, LAST_STAGE_SIGNAL))
    rows = ([] if platform_failure or LAST_STAGE_SIGNAL == "ack"
            else compare_verified_files(snap_norm, config_src, evidence, files_rel, snap_blobs))
    checked = [r for r in rows if "skipped" not in r]
    complete = (not platform_failure and code == 0 and LAST_STAGE_SIGNAL == "platform-finished"
                and report.get("completed") is True and checked and all(r["equal"] for r in checked))
    attempt["files"] = rows
    attempt["state"] = "verified" if complete else "not_verified"
    if platform_failure:
        attempt["failure"] = platform_failure
    journal._save()
    if not complete:
        if LAST_STAGE_SIGNAL == "ack":
            return block(f"проверка отказала до запуска платформы (exit {code})")
        if platform_failure:
            # the dump is not trustworthy: whatever the files show, they confirm nothing
            return block(f"точечная выгрузка не завершена: {platform_failure}. Совпадение файлов в этом случае "
                         "ничего не подтверждает")
        for r in checked:
            if not r["equal"]:
                print(f"  {r['file']}: не совпадает с исходником в основной конфигурации"
                      f"{' (нет в выгрузке)' if r['main'] is None else ''}"
                      f"{' — ' + r['difference'] if r.get('difference') else ''}", file=sys.stderr)
        return block("фактическое состояние не подтверждено: каждый файл задачи в основной конфигурации "
                     "должен совпасть со сверенным исходником")
    # 6. the snapshot that passed the check must still be the current state
    try:
        again_raw, _ = read_snapshot(root, scope_paths(task, plan_files))
        again_profile = fingerprint(repository_profile(root, db_id, "commit"))
    except (ValueError, OSError) as exc:
        return block(f"профиль после сверки не читается: {redact(str(exc))}")
    moved = sorted(k for k in snap_raw if again_raw.get(k) != snap_raw[k])
    if moved or again_profile != current["profile_hash"]:
        attempt["state"] = "changed_during_verification"
        journal._save()
        return block("во время сверки изменились " + (", ".join(moved) if moved else "профиль базы/хранилища")
                     + ": сверенный снимок больше не текущий")
    if mode == "continue":
        return _confirm_load(root, run, journal, attempt, basis, lock_basis, config_src, plan_files)
    budget.timeout(float("inf"))
    # 7. evidence first (bound to the verified snapshot), then the journal resolution
    confirmation = {"method": CONFIRM_METHOD, "run_id": run.get("run_id"),
                    "verified_at": attempt["finished_at"], "evidence": attempt["evidence"],
                    "scope_basis": basis, "lock_basis": str(Path(lock_basis).relative_to(root)).replace("\\", "/"),
                    "checks": ["main configuration (point dump of task objects) == verified sources",
                               "no process refers to the infobase", "guard", "profile", "scope", "capture"],
                    "database_configuration": "not verified; not required for publication"}
    if getattr(args, "baseline_confirmation", None):
        confirmation["baseline_confirmation"] = args.baseline_confirmation
    try:
        from repository_support import record_apply
        record_apply(root, task, db_id, plan_files, config_src, confirmation=confirmation,
                     snapshot={"profile_hash": current["profile_hash"], "file_hashes": snap_raw},
                     review_content_hash=reviewed_hash, run_id=run.get("run_id"))
        (evidence / "confirmation.json").write_text(json.dumps(confirmation, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError) as exc:
        return block(f"запись evidence не удалась: {redact(str(exc))}")
    run["resolution"] = {"at": _utc_now(), "method": confirmation["method"], "evidence": attempt["evidence"],
                         "reason": "основная конфигурация содержит сверенную версию файлов задачи; "
                                   "конфигурация БД не проверялась (для помещения не требуется)",
                         "resolved_from_task": task}
    journal._save()
    release_resolved_snapshots(journal)
    print(f"\n=== safe_apply: правка подтверждена по основной конфигурации ИБ ({len(checked)} файл(ов)); "
          "LoadConfigFromFiles/UpdateDBCfg не повторялись. Дальше: свежий diff, затем помещение ===")
    return 0


def run_skill(skill_name: str, ps_args: list[str], skills_dir: Path) -> int:
    """Запустить PowerShell skill-скрипт."""
    skill_script = skills_dir / skill_name / "scripts" / f"{skill_name}.ps1"
    if not skill_script.exists():
        print(f"ERROR: skill-скрипт не найден: {skill_script}", file=sys.stderr)
        return 2
    pwsh = os.environ.get("PWSH", "powershell")
    cmd = [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(skill_script)] + ps_args
    global LAST_STAGE_SIGNAL
    LAST_STAGE_SIGNAL = None
    env = None
    if STAGE_MARKER:
        try:
            text = skill_script.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            text = ""
        missing = [t for t in (STAGE_PROTOCOL_TOKEN,) + REQUIRED_SKILL_TOKENS.get(skill_name, ()) if t not in text]
        if missing:
            LAST_STAGE_SIGNAL = "incompatible"
            print(f"\n=== safe_apply: этап '{skill_name}' НЕ запущен: навык {skill_script} не поддерживает "
                  f"протокол этапов ({', '.join(missing)}) — обновите Harness; платформа не запускалась ===",
                  flush=True)
            return INCOMPATIBLE_EXIT
        marker = Path(STAGE_MARKER)
        marker.parent.mkdir(parents=True, exist_ok=True)
        if marker.exists():
            marker.unlink()
        env = dict(os.environ, HARNESS_STAGE_MARKER=str(marker))
    print(f"\n=== safe_apply: этап '{skill_name}' ЗАПУЩЕН — до подтверждения исход неизвестен ===", flush=True)
    print(f"  script: {skill_script}")
    print(f"  args: {redact(' '.join(ps_args))}", flush=True)
    try:
        if KEEPER_DIR:
            code = _run_kept(skill_name, cmd, env)
            if code == STAGE_TIMEOUT_EXIT:
                return code
            r = subprocess.CompletedProcess(cmd, code, "", "")
            r.kept = True
        else:
            r = None
        try:
            if r is None:
                r = run_captured(cmd, timeout=STAGE_TIMEOUT_SECONDS, cwd=SKILL_CWD, env=env)
        except subprocess.TimeoutExpired as exc:
            for chunk in (exc.stdout, exc.stderr):
                if chunk:
                    print(redact(chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")), end="")
            print(f"\n=== safe_apply: этап '{skill_name}' запущен, ЗАВЕРШЕНИЕ НЕ ПОДТВЕРЖДЕНО за "
                  f"{STAGE_TIMEOUT_SECONDS} с. Процесс 1cv8 может продолжать работу; состояние базы неизвестно. "
                  "Автоматический повтор не выполняется. ===", flush=True)
            return STAGE_TIMEOUT_EXIT
        if r.stdout:
            print(r.stdout, end="")
        if r.stderr:
            print(r.stderr, end="", file=sys.stderr)
        if STAGE_MARKER and not getattr(r, "kept", False):
            marker = Path(STAGE_MARKER)
            content = marker.read_text(encoding="utf-8-sig", errors="replace").strip() if marker.exists() else ""
            LAST_STAGE_SIGNAL = content if content in ("ack", "platform-started", "platform-finished") else "missing"
        if LAST_STAGE_SIGNAL == "missing":
            print(f"\n=== safe_apply: этап '{skill_name}' не прислал сигнал протокола (exit {r.returncode}) — "
                  "результат НЕ подтверждён, платформа могла запускаться ===")
        elif LAST_STAGE_SIGNAL == "platform-started" and skill_name in REQUIRED_SKILL_TOKENS:
            print(f"\n=== safe_apply: этап '{skill_name}' завершился (exit {r.returncode}) без сигнала "
                  "platform-finished — завершение платформы НЕ подтверждено ===")
        elif r.returncode == 0 and LAST_STAGE_SIGNAL == "ack":
            print(f"\n=== safe_apply: этап '{skill_name}' вернул exit 0 без сигнала platform-started — "
                  "результат НЕ подтверждён ===")
        elif r.returncode != 0:
            when = ("явный отказ до запуска платформы" if LAST_STAGE_SIGNAL == "ack"
                    else "после запуска платформы — результат не подтверждён")
            print(f"\n=== safe_apply: skill '{skill_name}' завершился с ошибкой (exit {r.returncode}), {when} ===")
        return r.returncode
    except FileNotFoundError:
        print(f"ERROR: PowerShell не найден ({pwsh})", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"ERROR: {redact(str(e))}", file=sys.stderr)
        return 2


def validate_task_id_simple(task: str) -> bool:
    return bool(re.fullmatch(r"TASK-[A-Za-z0-9]+(-[A-Za-z0-9]+)*", task or ""))


def main() -> int:
    held = []  # per call: the apply lock lives exactly as long as this call
    try:
        return _main(held, _PROCESS_STARTED if _PROCESS_STARTED is not None else time.monotonic())
    except InsufficientShellBudget as exc:
        print(f"ERROR: {exc}; следующий этап не запрошен. Состояние: --apply-status", file=sys.stderr)
        return BUDGET_EXIT
    finally:
        for lock in held:
            lock.__exit__(None, None, None)


def _main(held: list, started: float) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        allow_abbrev=False,  # permission masks match exact option names
        prog="safe_apply.py",
        description="Единая безопасная точка входа для apply (load-xml Partial → update).",
    )
    parser.add_argument("--task", required=True, help="TASK-ID (строгий формат TASK-<alnum>)")
    parser.add_argument("--db", required=True, help="id базы из .v8-project.json")
    parser.add_argument("--project-root", default="", help="явный корень проекта (для тестов)")
    parser.add_argument("--dry-run", action="store_true", help="только проверки, без вызова skill")
    parser.add_argument("--shell-budget-seconds", type=int, default=DEFAULT_SHELL_SECONDS,
                        help=f"общий срок оболочки от входа в safe_apply (по умолчанию {DEFAULT_SHELL_SECONDS} с); "
                             "включает подготовку и ожидание фоновой операции")
    parser.add_argument("--resolve-unknown-outcome", default="",
                        help="после проверки человеком: что установлено о незавершённом этапе прошлого apply")
    parser.add_argument("--confirm-applied", action="store_true",
                        help="после прерванного apply: проверить фактическое состояние ИБ (основная конфигурация "
                             "и конфигурация БД) без повторных LoadConfigFromFiles/UpdateDBCfg и при совпадении "
                             "закрыть прогон и записать evidence для помещения")
    parser.add_argument("--verify-timeout-seconds", type=int, default=0,
                        help="--confirm-applied: лимит сверки (60..7200 с; по умолчанию = лимит этапа профиля). "
                             "Параметр вызова, а не профиля: профиль и его хеш не меняются")
    parser.add_argument("--continue-run", action="store_true",
                        help="продолжить незавершённый прогон, чей исход загрузки неизвестен: подтвердить загрузку "
                             "по основной конфигурации (точечная выгрузка) и запустить UpdateDBCfg один раз под тем же "
                             "run_id, без повторной загрузки (ИБ с хранилищем)")
    parser.add_argument("--apply-status", action="store_true",
                        help="состояние обновления БД последнего прогона этой задачи по этой базе; ничего не "
                             "запускает. После подтверждённого обновления записывает evidence (apply.json)")
    parser.add_argument("--wait-seconds", type=int, default=0,
                        help=f"--apply-status: сколько ждать итога в этом вызове (0..{STATUS_WAIT_LIMIT_SECONDS})")
    parser.add_argument("--run-update-job", default="", help=argparse.SUPPRESS)  # internal: detached runner
    parser.add_argument("--baseline", default="unknown", choices=["unknown", "confirmed", "stale"],
                        help="DB baseline state: unknown (default, WARN в guard) | confirmed "
                             "(явное подтверждение пользователя baseline sync repository → DB) | "
                             "stale (guard заблокирует apply)")
    args = parser.parse_args()
    if args.verify_timeout_seconds and (not (args.confirm_applied or args.continue_run)
                                        or not 60 <= args.verify_timeout_seconds <= 7200):
        print("ERROR: --verify-timeout-seconds: только с --confirm-applied, 60..7200", file=sys.stderr)
        return 2
    if args.shell_budget_seconds < MIN_STAGE_SECONDS + EXIT_MARGIN_SECONDS:
        print(f"ERROR: --shell-budget-seconds < {MIN_STAGE_SECONDS + EXIT_MARGIN_SECONDS}", file=sys.stderr)
        return 2
    budget = ShellBudget(started, args.shell_budget_seconds)

    def stage_budget(name: str, limit: int = 0) -> int:
        """Timeout for the next stage, or 0 when the shell budget cannot cover a stage start.
        limit: this stage's own limit (default: the profile's apply stage limit)."""
        limit = limit or stage_limit
        remaining = int(budget.remaining())
        if remaining < MIN_STAGE_SECONDS:
            print(f"=== safe_apply: этап '{name}' НЕ запущен: остаток бюджета оболочки {max(remaining, 0)} с "
                  f"меньше {MIN_STAGE_SECONDS} с ===", flush=True)
            return 0
        return min(limit, remaining)

    task = args.task.strip()
    db_id = args.db.strip()
    project_root = args.project_root.strip()
    if args.wait_seconds and not args.apply_status:
        print("ERROR: --wait-seconds: только с --apply-status", file=sys.stderr)
        return 2
    others = (args.dry_run, args.confirm_applied, bool(args.resolve_unknown_outcome), args.baseline != "unknown")
    if args.continue_run and (args.confirm_applied or args.resolve_unknown_outcome or args.apply_status
                              or args.run_update_job or args.baseline != "unknown"):
        print("ERROR: --continue-run не сочетается с --confirm-applied/--resolve-unknown-outcome/--apply-status/--baseline",
              file=sys.stderr)
        return 2
    if (args.apply_status or args.run_update_job) and (any(others) or (args.apply_status and args.run_update_job)):
        print("ERROR: --apply-status / --run-update-job не сочетаются с другими режимами", file=sys.stderr)
        return 2
    if args.run_update_job:
        # internal: only the process started by the requesting apply has the launch token (in its
        # environment, never in argv); without it nothing is read, claimed or written
        token = os.environ.pop(RUNNER_TOKEN_ENV, "")
        if not token:
            print("ERROR: --run-update-job — внутренняя команда фонового исполнителя; состояние прогона: "
                  "--apply-status", file=sys.stderr)
            return 2
        if not validate_task_id_simple(task) or not re.fullmatch(r"[0-9a-f]{12}", args.run_update_job):
            print("ERROR: --run-update-job: неверные task/run", file=sys.stderr)
            return 2
        root = Path(project_root).resolve() if project_root else ROOT
        latest = _update_stage(_read_run(root, task, db_id, args.run_update_job) or {})
        run_dir = root / latest["runner_dir"] if latest and latest.get("runner_dir") else None
        if run_dir is None or not run_dir.is_dir():
            print("ERROR: --run-update-job: нет запроса обновления для этого прогона", file=sys.stderr)
            return 2
        secrets = credential_values(load_db_config(db_id, root) or {})
        with open(run_dir / "runner.log", "a", encoding="utf-8") as fh:
            log = MaskedLog(fh, secrets)  # masked before anything reaches the persistent file
            sys.stdout = sys.stderr = log  # detached: no console; output stays next to the request
            try:
                return run_update_job(root, task, db_id, args.run_update_job, token)
            finally:
                log.close()

    # 1. Найти базу и configSrc
    project_root_path = Path(project_root).resolve() if project_root else ROOT
    db, admitted_profile, profile_snapshot = load_db_snapshot(db_id, project_root_path)
    if not db:
        return 2
    if not isinstance(db.get("repository", {}), dict):
        print("ERROR: repository profile must be an object", file=sys.stderr)
        return 2
    if "enabled" in db.get("repository", {}) and type(db["repository"]["enabled"]) is not bool:
        print("ERROR: repository.enabled must be boolean", file=sys.stderr)
        return 2
    config_src = str(db.get("configSrc", "")).strip()
    if not config_src:
        print(f"ERROR: configSrc не задан для базы '{db_id}'", file=sys.stderr)
        return 2
    if args.apply_status:
        if not validate_task_id_simple(task):
            print("ERROR: неверный TASK-ID", file=sys.stderr)
            return 2
        if not 0 <= args.wait_seconds <= STATUS_WAIT_LIMIT_SECONDS:
            print(f"ERROR: --wait-seconds: 0..{STATUS_WAIT_LIMIT_SECONDS}", file=sys.stderr)
            return 2
        # no apply lock: the apply that requested the update may still hold it while it waits
        return apply_status(project_root_path, task, db_id, db, args.wait_seconds, budget)

    # 1a. Незавершённый apply: проверяется ДО guard и lock-refresh (платформа не запускается)
    global STAGE_TIMEOUT_SECONDS, SKILL_CWD, STAGE_MARKER, KEEPER_DIR, KEEPER_LIMIT, KEEPER_MASK
    global KEEPER_JOURNAL, KEEPER_SHELL_END
    # one apply per database at a time: held until this process exits (kernel lock)
    import hashlib
    lock_path = apply_lock_path(project_root_path, db_id)
    lock = FileLock(lock_path, 0)
    try:
        lock.__enter__()
    except Busy:
        print(f"ERROR: для базы '{db_id}' уже выполняется другой safe_apply — эта попытка ничего не меняет",
              file=sys.stderr)
        return BUSY_EXIT
    held.append(lock)
    SKILL_CWD = str(project_root_path)
    if validate_task_id_simple(task):
        STAGE_MARKER = str(project_root_path / "pilot-control" / task / "stage-platform-started.marker")
    try:
        STAGE_TIMEOUT_SECONDS = stage_timeout_seconds(db)
        stage_limit = STAGE_TIMEOUT_SECONDS
        update_timeout_seconds(db)  # before guard, lock-refresh and load: a bad limit starts nothing
        load_timeout_seconds(db)
        journal = ApplyJournal(project_root_path, task, db_id)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    # --baseline confirmed replaces the user's decision: operator terminal only, before EITHER
    # executable branch (apply or --confirm-applied), before any resolution or platform start
    args.baseline_confirmation = None
    if str(getattr(args, "baseline", "unknown")) == "confirmed" and not args.dry_run:
        try:
            args.baseline_confirmation = operator_confirm.require(
                "подтвердить baseline (--baseline confirmed)",
                [f"база: {db_id}", f"задача: {task}",
                 "конфигурация ИБ совместима с repository (baseline sync выполнен или подтверждён)"])
        except operator_confirm.NotConfirmed as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return OPERATOR_EXIT
    # under the database lock: every task's journal of this workspace counts
    pending = unresolved_for_database(project_root_path, db_id)
    if pending and (args.confirm_applied or args.resolve_unknown_outcome or args.continue_run):
        # read-only before any attestation: a living runner blocks closing the run. Poisoning an
        # unclaimed request happens only inside ApplyJournal.resolve (after the attestation);
        # --confirm-applied never poisons, so it also waits while the request can still start.
        for j, run, _why in pending:
            launchable_blocks = bool(args.confirm_applied or args.continue_run)
            busy = (keeper_blocker(project_root_path, run, launchable_blocks)
                    or update_blocker(project_root_path, task, db_id, run, launchable_blocks=launchable_blocks)) if j else ""
            if busy:
                print(f"ERROR: {busy}. Закрытие прогона не записано.", file=sys.stderr)
                return UPDATE_RUNNING_EXIT
    if args.confirm_applied or args.continue_run:
        return confirm_applied(project_root_path, task, db_id, db, config_src, journal, pending, args, stage_budget, budget,
                               mode="continue" if args.continue_run else "confirm",
                               admitted_profile=admitted_profile)
    if pending and not args.resolve_unknown_outcome:
        for _journal, run, why in pending:
            print(f"ERROR: незавершённый apply по базе '{db_id}' (задача {run.get('task')}, run {run.get('run_id')}): "
                  f"{why}. Повторная загрузка не выполняется: "
                  "сверьте состояние ИБ (процессы 1cv8, основная конфигурация против конфигурации БД), затем "
                  "запустите с --resolve-unknown-outcome \"<что проверено>\".", file=sys.stderr)
        return UNRESOLVED_EXIT
    if pending:
        if len(args.resolve_unknown_outcome.strip()) < 10:
            print("ERROR: --resolve-unknown-outcome: опишите, что проверено (не менее 10 символов)", file=sys.stderr)
            return 2
        if any(j is None for j, _r, _w in pending):
            print("ERROR: нечитаемый журнал apply нельзя закрыть ключом — восстановите или уберите его вручную",
                  file=sys.stderr)
            return UNRESOLVED_EXIT
        if args.dry_run:
            print("=== safe_apply: --dry-run — решение по незавершённому apply НЕ записано ===")
        else:
            try:
                operator = operator_confirm.require(
                    "закрыть незавершённый apply (--resolve-unknown-outcome)",
                    [f"база: {db_id}", f"что проверено: {args.resolve_unknown_outcome.strip()}"]
                    + [f"прогон {run.get('run_id')} задачи {run.get('task')}: {why}" for _j, run, why in pending])
            except operator_confirm.NotConfirmed as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return OPERATOR_EXIT
            for journal_with_pending in {id(j): j for j, _r, _w in pending}.values():
                try:
                    journal_with_pending.resolve(args.resolve_unknown_outcome.strip(), by_task=task, operator=operator)
                except UpdateRunnerBusy as exc:
                    print(f"ERROR: {exc} — закрытие прогона не записано; состояние: --apply-status", file=sys.stderr)
                    return UPDATE_RUNNING_EXIT
                release_resolved_snapshots(journal_with_pending)
            journal = ApplyJournal(project_root_path, task, db_id)  # re-read: resolutions were written
    if not args.dry_run:
        release_resolved_snapshots(journal)  # retry of a failed snapshot removal; loads nothing

    # 2. Прочитать файлы из 06_change_report.md через общий парсер
    specs_dir = project_root_path / "specs"
    plan_files = read_change_report_files(specs_dir, task, config_src, project_root_path)
    if not plan_files:
        print(f"ERROR: не найдены файлы в 06_change_report.md для задачи '{task}'", file=sys.stderr)
        return 1

    # 3. Проверить существование файлов
    base_root = project_root_path
    for p in plan_files:
        if not (base_root / p).exists():
            print(f"ERROR: файл плана отсутствует: '{p}'", file=sys.stderr)
            return 1

    # 4. Нормализовать пути (strip configSrc prefix)
    if normalize_files_for_powershell is not None:
        files_rel = normalize_files_for_powershell(config_src, plan_files)
    else:
        files_rel = normalize_files(config_src, plan_files)
    print(f"=== safe_apply: configSrc={config_src}, files={len(files_rel)} ===")

    baseline_confirmation = args.baseline_confirmation

    # 5. Guard (load-xml Partial) — on the exact bytes of the profile read at the start: the guard
    # admits the same profile the lock-refresh, the repository connection and the load use
    try:
        guard_profile = write_guard_profile(project_root_path, profile_snapshot)
    except OSError as exc:
        print(f"ERROR: снимок профиля для guard не записан: {exc}", file=sys.stderr)
        return 2
    try:
        guard_exit = run_guard(task, db_id, config_src, files_rel, project_root,
                               baseline=str(getattr(args, "baseline", "unknown")), config_path=guard_profile, budget=budget)
    finally:
        try:
            guard_profile.unlink()
        except OSError:
            pass
    if guard_exit != 0:
        return 1

    # 5a. The snapshot that is checked against the review is the one loaded and recorded:
    # read once now; after the stages the files are read again (evidence only if unchanged).
    snap_blobs = {}
    snap_raw, _snap_norm = read_snapshot(project_root_path, scope_paths(task, plan_files), snap_blobs)
    reviewed_hash, review_error = check_reviewed_snapshot(project_root_path, task, plan_files, snap_raw)
    if review_error:
        print(f"ERROR: {review_error}. Загрузка не запускается.", file=sys.stderr)
        return 1

    if db.get("repository", {}).get("enabled"):
        from safe_repository import before_apply
        try:
            before_apply(project_root_path, db_id, task, plan_files, config_src, args.dry_run,
                         config=profile_snapshot.cfg, budget=budget)
        except (ValueError, OSError) as exc:
            print(f"ERROR repository preflight: {exc}", file=sys.stderr)
            return 1

    if args.dry_run:
        print("=== safe_apply: --dry-run — guard пройден, skill не запускается ===")
        return 0

    # 6. db-load-xml Partial
    skills_dir = find_skills_dir(project_root_path)
    if not skills_dir.is_dir():
        # Fallback: harness skills (for development)
        skills_dir = find_skills_dir(ROOT)
    # the detached update needs "platform-finished" from db-update: an old skill would turn every
    # load into an unconfirmed update, so it is refused BEFORE the load (platform not started)
    update_script = skills_dir / "db-update" / "scripts" / "db-update.ps1"
    try:
        update_text = update_script.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        update_text = ""
    missing = [t for t in (STAGE_PROTOCOL_TOKEN, UPDATE_FINISH_TOKEN) if t not in update_text]
    if missing:
        print(f"\n=== safe_apply: apply НЕ запущен: навык {update_script} не поддерживает протокол фонового "
              f"обновления ({', '.join(missing)}) — обновите Harness; платформа не запускалась ===")
        return INCOMPATIBLE_EXIT
    ps_args_load = build_ps_args(db, config_src, files_rel, is_update=False)
    scope = {"files": sorted(plan_files), "file_hashes": snap_raw, "review_content_hash": reviewed_hash}
    if db.get("repository", {}).get("enabled"):
        # The load into a repository-bound infobase gets the same validated repository profile as
        # the lock-refresh (address + names of credential variables; windows-user-env values are
        # refreshed into this process by profile()). Values never appear in arguments or output.
        try:
            from repository_support import profile as repository_profile
            repo_db = repository_profile(project_root_path, db_id, "lock", config=profile_snapshot.cfg)
            scope = dict(run_scope(project_root_path, task, repo_db, config_src, plan_files, file_hashes=snap_raw),
                         review_content_hash=reviewed_hash)
        except (ValueError, OSError) as exc:
            print(f"ERROR repository profile for load: {redact(str(exc))}", file=sys.stderr)
            return 2
        if any((repo_db.get("repository") or {}).get(k) != (db.get("repository") or {}).get(k)
               for k in ("path", "username_env", "password_env", "credential_source")):
            print("ERROR: профиль хранилища для загрузки отличается от допущенного профиля базы; "
                  "загрузка не запускалась", file=sys.stderr)
            return 2
        ps_args_load += repository_load_args(repo_db["repository"])
    # the platform reads the reviewed bytes, never the live configSrc
    try:
        snapshot_dir = build_load_snapshot(project_root_path, task, config_src, plan_files, snap_blobs)
    except OSError as exc:
        print(f"ERROR: снимок для загрузки не сформирован: {exc}", file=sys.stderr)
        return 2
    ps_args_load = snapshot_config_dir(ps_args_load, snapshot_dir)
    scope["load_snapshot"] = str(snapshot_dir.relative_to(project_root_path)).replace("\\", "/")
    # binding to the admitted profile, fixed BEFORE the first change of the infobase: the profile
    # read at the start (guard, arguments) must still be the profile on disk now; the update
    # request inherits this binding and the runner launches only on a profile equal to it
    try:
        current_profile = profile_digest(read_profile_snapshot(project_root_path), db_id)
    except (OSError, ValueError) as exc:
        current_profile = f"unreadable: {exc}"
    if not admitted_profile or current_profile != admitted_profile:
        remove_load_snapshot(project_root_path, scope["load_snapshot"])
        print("ERROR: профиль базы изменился во время подготовки apply (после проверки допуска); "
              "загрузка не запускалась — повторите apply", file=sys.stderr)
        return 2
    scope["profile_binding"] = admitted_profile
    try:
        journal.begin_run(scope)
        if baseline_confirmation:
            journal.run["baseline_confirmation"] = baseline_confirmation
            journal._save()
    except (OSError, ValueError):
        remove_load_snapshot(project_root_path, scope["load_snapshot"])  # nothing was started
        raise
    STAGE_TIMEOUT_SECONDS = stage_budget("db-load-xml")
    if not STAGE_TIMEOUT_SECONDS:
        journal.skip("db-load-xml", "shell budget exhausted before start")
        _record_removal(journal.run, project_root_path, "not started (shell budget)")
        journal._save()
        return BUDGET_EXIT
    journal.start("db-load-xml", STAGE_TIMEOUT_SECONDS)
    # the load runs under the stage keeper: its result stays with this run even when this call
    # stops waiting (shell budget / stage limit); the platform has its own limit
    stage_dir = load_stage_dir(project_root_path, task, journal.run["run_id"])
    KEEPER_DIR, KEEPER_LIMIT = str(stage_dir), load_timeout_seconds(db)
    KEEPER_MASK = credential_values(db)
    KEEPER_JOURNAL = journal
    KEEPER_SHELL_END = budget.work_until
    STAGE_MARKER = str(stage_dir / "stage.marker")
    journal.stage.update(keeper_dir=str(stage_dir.relative_to(project_root_path)).replace("\\", "/"),
                         platform_limit_seconds=KEEPER_LIMIT)
    journal._save()
    try:
        load_exit = run_skill("db-load-xml", ps_args_load, skills_dir)
    finally:
        KEEPER_DIR = KEEPER_SHELL_END = KEEPER_JOURNAL = None
    load_outcome = journal.finish(load_exit, LAST_STAGE_SIGNAL, require_finish=True)
    settle_load_snapshot(journal, project_root_path, config_src, snapshot_dir, load_outcome, plan_files)
    if load_outcome == "unknown" and load_exit != STAGE_TIMEOUT_EXIT:
        print(f"=== safe_apply: load-xml — PowerShell завершился (exit {load_exit}) без сигнала "
              "platform-finished: Designer мог остаться; снимок сохранён, update НЕ запускался, "
              "продолжение — после сверки ===")
        return UNRESOLVED_EXIT
    if load_outcome in ("failed_no_signal", "unconfirmed_without_launch") and load_exit == 0:
        load_exit = 1  # success needs exit 0 AND the platform-started signal
    if load_exit == STAGE_TIMEOUT_EXIT:
        if STAGE_TIMEOUT_SECONDS < stage_limit:
            keeper = load_keeper_state(project_root_path, journal.stage)
            if keeper["result"] is None and (keeper["alive"] or keeper["launchable"]):
                print("=== safe_apply: загрузка выполняется в фоне; состояние: "
                      f"python scripts/safe_apply.py --task {task} --db {db_id} --apply-status ===")
                return UPDATE_RUNNING_EXIT
        print("=== safe_apply: load-xml — исход неизвестен; update НЕ запускался ===")
        return UNRESOLVED_EXIT
    if load_exit != 0:
        print("=== safe_apply: load-xml не прошёл — update не запускается ===")
        print("Восстановление — ручная процедура (внешний backup).")
        return 1

    # 7. db-update (UpdateDBCfg) — detached from the agent shell (see "Detached UpdateDBCfg").
    # The shell budget only decides whether the request can be made and how long this call waits;
    # the update itself is bounded by apply_update_timeout_seconds.
    if budget.remaining() < UPDATE_REQUEST_MIN_SECONDS:
        journal.skip("db-update", "shell budget exhausted before the update request")
        print("=== safe_apply: загрузка выполнена, обновление БД НЕ запускалось; следующий apply потребует "
              "сверки (--resolve-unknown-outcome) ===")
        return BUDGET_EXIT
    try:
        stage, token = request_update(journal, project_root_path, task, db, plan_files)
    except (OSError, ValueError) as exc:
        print(f"ERROR: запрос обновления не записан: {redact(str(exc))}; обновление БД не запускалось", file=sys.stderr)
        return UNRESOLVED_EXIT
    run_id = journal.run["run_id"]
    print(f"\n=== safe_apply: этап 'db-update' ПЕРЕДАН фоновому исполнителю (run {run_id}, лимит обновления "
          f"{stage['timeout_seconds']} с) — до записи итога исход неизвестен ===", flush=True)
    try:
        _spawn_update_runner(project_root_path, task, db_id, run_id, token)
    except OSError as exc:
        # no runner exists: poison the claim so none can start later, then record the known non-launch
        _claim(project_root_path / stage["runner_dir"], "apply: runner could not be started")
        _record_not_started(journal.path, run_id, stage["request_id"], f"runner could not be started: {exc}")
        print(f"ERROR: фоновый исполнитель обновления не запущен: {redact(str(exc))}", file=sys.stderr)
        return UNRESOLVED_EXIT
    # from here on the runner owns the journal of this run: this call only reads it
    state, run, stage = wait_update(project_root_path, task, db_id, run_id, min(stage_limit, budget.remaining()))
    if state == "succeeded" and budget.remaining() <= 0:
        return report_deferred_evidence(task, db_id)
    return report_update(project_root_path, task, db_id, db, state, run, stage)


if __name__ == "__main__":
    from harness_exit import run_cli

    run_cli(main)
