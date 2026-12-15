#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
validate.py — единая переносимая локальная проверка агентской схемы 1С Dev.

Не требует платформы 1С, подключения к базе, корпоративной сети или секретов.
Только локальные read-only проверки.

Проверки:
  1. Синтаксис Python через compileall (core/scripts, core/skills/**/*.py).
  2. Наличие обязательных файлов (адаптируется: исходный репо или установленная раскладка).
  3. Внутренние Markdown-ссылки в README.md и docs/.
  4. Пути в документации и шаблонах адаптеров (базовая проверка install.ps1).
  5. Наличие всех агентов (core/agents/*.md или установленная раскладка).
  6. Наличие 1c-reviewer во всех адаптерах.
  7. Smoke-тест установщика (парсит frontmatter установленных агентов, не existence).
  8. SDD-статусы и risk gates.
  9. Guards для 1c-applier (applier_guard.py + safe_apply.py).
  10. Безопасность .v8-project.example.json.
  11. Отсутствие секретов в примерах.
  12. Отсутствие ошибочных упоминаний OpenCode.
  13. Adversarial-тесты guard (direct-bypass, review-missing, formal-approval,
      scope-hash-drift, self-approval, env-per-db) — должны падать на сломанных данных.
  14. Консистентность путей frontmatter (self-path каждого агента).
  15. Отсутствие избыточных прав 1c-do (нет meta-*/form-*/cf-*/cfe-* в bash/skill).
  16. Overlay contract: add/override/update/orphan/path-traversal/manifest/dry-run
      через реальные запуски install.ps1 -OverlayPath (без PowerShell пропускается).

Запуск:
  python scripts/validate.py
  python scripts/validate.py --timeout-scale 2  (или HARNESS_TIMEOUT_SCALE=2)
  python scripts/validate.py --skip-smoke   (пропустить smoke-тест установщика)
  python scripts/validate.py --skip-suite apply-batch   (служебно: пропустить тяжёлый
      регрессионный набор, уже прогнанный вызывающей проверкой; пропуск даёт WARN)

Exit codes:
  0 — все проверки пройдены
  1 — есть ошибки (FAIL) или таймауты дочерних проверок (TIMEOUT)
  2 — ошибка запуска/аргументов
"""

from __future__ import annotations

import argparse
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

# Импорт общего модуля детекции корня
sys.path.insert(0, str(SCRIPT_DIR))
try:
    from _root import find_root as _find_root_shared
except ImportError:
    _find_root_shared = None


def _find_root(start: Path) -> Path:
    """Автоопределение корня через общий модуль _root или fallback."""
    if _find_root_shared is not None:
        root = _find_root_shared(start)
        if root is not None:
            return root
    cur = start.resolve()
    return cur.parent.parent


ROOT = _find_root(SCRIPT_DIR)
# Определить режим: исходный репо (есть core/) или установленная раскладка (есть .kilo/agent или scripts/)
IS_SOURCE_REPO = (ROOT / "core" / "agents").is_dir()

EXPECTED_AGENTS = ["1c-do", "1c-analyst", "1c-developer", "1c-reviewer", "1c-applier", "1c-tools", "1c-git-reviewer", "1c-repository"]
ADAPTERS = ["kilo", "claude", "codex", "openworks"]

REQUIRED_FILES_SOURCE = [
    "README.md",
    "NOTICE.md",
    "THIRD_PARTY_LICENSES.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "AGENT-INSTALL.md",
    "examples/v8-project.example.json",
    "examples/project-context.example.md",
    "examples/git-repositories.example.json",
    "examples/overlay/README.md",
    "core/sdd/README.md",
    "core/scripts/applier_guard.py",
    "core/scripts/safe_apply.py",
    "core/scripts/stage_keeper.py",
    "core/scripts/xml_equivalence.py",
    "core/scripts/test_xml_equivalence.py",
    "core/scripts/safe_repository.py",
    "core/scripts/repository_support.py",
    "core/scripts/test_repository.py",
    "core/scripts/repository_setup.py",
    "core/scripts/test_repository_setup.py",
    "core/scripts/set-repository-credentials.ps1",
    "core/scripts/test_repository_credentials.ps1",
    "core/scripts/test_python_runtime.py",
    "core/scripts/git_repository.py",
    "core/scripts/test_git_repository.py",
    "core/scripts/check-python.ps1",
    "core/scripts/safe_backup.py",
    "core/scripts/scope_hash.py",
    "core/scripts/harness_exit.py",
    "core/scripts/test_cli_contract.py",
    "core/scripts/plan_parser.py",
    "core/scripts/test_plan_parser.py",
    "core/scripts/test_confirmed_regressions.py",
    "core/scripts/test_guard_hardening.py",
    "core/scripts/platform_path.py",
    "core/scripts/test_v8path.py",
    "core/scripts/test_apply_batch.py",
    "core/scripts/test_update_detached.py",
    "core/scripts/test_continue_run.py",
    "core/scripts/test_confirm_applied.py",
    "core/scripts/operator_confirm.py",
    "core/scripts/test_operator_confirm.py",
    "core/scripts/review_fingerprint.py",
    "core/scripts/test_review_binding.py",
    "core/scripts/test_agent_permissions.py",
    "core/scripts/os_lock.py",
    "docs/experiments/repository-load-probe.ps1",
    "core/scripts/test_development_preflight.py",
    "core/scripts/development_preflight.py",
    "core/scripts/bsl-check.py",
    "core/scripts/build_summaries.py",
    "core/scripts/validate.py",
    "core/scripts/doctor.py",
    "core/scripts/_root.py",
    "install/install.ps1",
    "install/permission-paths.ps1",
    "install/codex-adapter.ps1",
    "adapters/codex/roles.json",
    "adapters/codex/runtime.md",
    "adapters/codex/config.toml.example",
    "docs/codex-setup.md",
    "core/scripts/codex_layout.py",
    "core/scripts/test_codex_adapter.py",
    "core/scripts/test_permission_paths.py",
    "core/context/.dev.env.example",
    ".gitlab-ci.yml",
    ".github/workflows/ci.yml",
]

EXPECTED_RULES = [
    "bsl-standards.md",
    "bsl-strings.md",
    "repository-workflow.md",
    "bsl-design-and-queries.md",
    "sdd-implementation.md",
    "skill-reference.md",
    "developer-verification.md",
    "sdd-orchestration.md",
    "summaries-auto-update.md",
    "task-brief.md",
    "sdd-spec-authoring.md",
    "review-checklist.md",
    "apply-procedure.md",
    "triage.md",
    "project-sources.md",
]

REQUIRED_FILES_INSTALLED = [
    "examples/git-repositories.example.json",    "examples/v8-project.example.json",
    "specs/README.md",
    "scripts/applier_guard.py",
    "scripts/safe_apply.py",
    "scripts/stage_keeper.py",
    "scripts/xml_equivalence.py",
    "scripts/test_xml_equivalence.py",
    "scripts/safe_repository.py",
    "scripts/repository_support.py",
    "scripts/test_repository.py",
    "scripts/repository_setup.py",
    "scripts/test_repository_setup.py",
    "scripts/set-repository-credentials.ps1",
    "scripts/test_repository_credentials.ps1",
    "scripts/test_python_runtime.py",
    "scripts/git_repository.py",
    "scripts/test_git_repository.py",
    "scripts/check-python.ps1",
    "scripts/safe_backup.py",
    "scripts/scope_hash.py",
    "scripts/harness_exit.py",
    "scripts/test_cli_contract.py",
    "scripts/plan_parser.py",
    "scripts/test_plan_parser.py",
    "scripts/test_confirmed_regressions.py",
    "scripts/test_guard_hardening.py",
    "scripts/platform_path.py",
    "scripts/test_v8path.py",
    "scripts/test_apply_batch.py",
    "scripts/test_update_detached.py",
    "scripts/test_continue_run.py",
    "scripts/test_confirm_applied.py",
    "scripts/operator_confirm.py",
    "scripts/test_operator_confirm.py",
    "scripts/review_fingerprint.py",
    "scripts/test_review_binding.py",
    "scripts/os_lock.py",
    "scripts/test_development_preflight.py",
    "scripts/development_preflight.py",
    "scripts/bsl-check.py",
    "scripts/build_summaries.py",
    "scripts/validate.py",
    "scripts/doctor.py",
    "scripts/_root.py",
    "scripts/codex_layout.py",
    "scripts/test_mock_apply.py",
]

ALLOWED_ENVS = {"local", "test", "staging"}


TIMEOUT_SCALE_ENV = "HARNESS_TIMEOUT_SCALE"


def parse_timeout_scale(value: str) -> float:
    try:
        scale = float(value)
    except ValueError:
        scale = 0
    if not 1 <= scale <= 10:
        raise argparse.ArgumentTypeError(f"{TIMEOUT_SCALE_ENV}: ожидается число от 1 до 10")
    return scale


class Report:
    def __init__(self, timeout_scale: float = 1) -> None:
        self.timeout_scale = timeout_scale
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.oks: list[str] = []
        self.timeouts: list[str] = []

    def error(self, m: str) -> None:
        self.errors.append(m)

    def warn(self, m: str) -> None:
        self.warnings.append(m)

    def ok(self, m: str) -> None:
        self.oks.append(m)

    def run(self, command, *, timeout, env=None, **kwargs):
        child_env = dict(os.environ if env is None else env)
        child_env[TIMEOUT_SCALE_ENV] = str(self.timeout_scale)
        return subprocess.run(command, timeout=timeout * self.timeout_scale, env=child_env, **kwargs)

    def check(self, check, *args) -> None:
        try:
            check(self, *args)
        except subprocess.TimeoutExpired as exc:
            script = next((Path(arg).name for arg in exc.cmd[1:]
                           if Path(arg).suffix.lower() in (".py", ".ps1")), Path(exc.cmd[0]).name)
            self.timeouts.append(
                f"{check.__name__} ({script}): проверка не уложилась в {exc.timeout:g} с — "
                f"повторите на разгруженной машине или задайте {TIMEOUT_SCALE_ENV}. "
                f"Хвост вывода: {_timeout_tail(exc)}"
            )

    def print_summary(self) -> int:
        print("\n=== VALIDATION REPORT ===")
        for prefix, messages in (("OK", self.oks), ("WARN", self.warnings),
                                 ("FAIL", self.errors), ("TIMEOUT", self.timeouts)):
            for message in messages:
                print(f"{prefix:<4} {message}")
        print(f"\nИтог: OK={len(self.oks)}, WARN={len(self.warnings)}, "
              f"FAIL={len(self.errors)}, TIMEOUT={len(self.timeouts)}")
        if self.errors:
            print("РЕЗУЛЬТАТ: НЕ ПРОЙДЕНО (есть ERROR)")
            return 1
        if self.timeouts:
            print("РЕЗУЛЬТАТ: НЕ ПРОЙДЕНО (есть TIMEOUT)")
            return 1
        print("РЕЗУЛЬТАТ: ПРОЙДЕНО")
        return 0


def check_python_syntax(rep: Report) -> None:
    targets = []
    if (ROOT / "core" / "scripts").is_dir():
        targets.append(ROOT / "core" / "scripts")
    if (ROOT / "scripts").is_dir():
        targets.append(ROOT / "scripts")
    total = 0
    failed = 0
    for t in targets:
        for py in t.rglob("*.py"):
            total += 1
            try:
                py_compile.compile(str(py), doraise=True)
            except py_compile.PyCompileError as e:
                failed += 1
                rep.error(f"py-compile FAIL {py.relative_to(ROOT)}: {e}")
    skills_dirs = []
    if (ROOT / "core" / "skills").is_dir():
        skills_dirs.append(ROOT / "core" / "skills")
    for tool, sdir in [("kilo", ".kilo/skills"), ("claude", ".claude/skills"),
                        ("openworks", ".opencode/skills"), ("codex", ".agents/skills")]:
        sp = ROOT / sdir
        if sp.is_dir():
            skills_dirs.append(sp)
    for sd in skills_dirs:
        for py in sd.rglob("*.py"):
            total += 1
            try:
                py_compile.compile(str(py), doraise=True)
            except py_compile.PyCompileError as e:
                failed += 1
                rep.error(f"py-compile FAIL {py.relative_to(ROOT)}: {e}")
    if failed == 0:
        rep.ok(f"Python compileall: {total} файлов OK")
    else:
        rep.error(f"Python compileall: {failed}/{total} файлов с ошибками")


def check_required_files(rep: Report) -> None:
    req = REQUIRED_FILES_SOURCE if IS_SOURCE_REPO else REQUIRED_FILES_INSTALLED
    for f in req:
        p = ROOT / f
        if p.exists() and p.stat().st_size > 0:
            rep.ok(f"required: {f}")
        else:
            rep.error(f"required: отсутствует/пуст: {f}")


def check_md_links(rep: Report) -> None:
    md_files = []
    if (ROOT / "README.md").exists():
        md_files.append(ROOT / "README.md")
    docs = ROOT / "docs"
    if docs.is_dir():
        md_files += list(docs.rglob("*.md"))
    link_re = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
    for md in md_files:
        if not md.exists():
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        for m in link_re.finditer(text):
            label, target = m.group(1), m.group(2)
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (md.parent / path_part).resolve()
            if not resolved.exists():
                rep.warn(f"md-link: {md.relative_to(ROOT)} -> {target} (не найден)")


def check_install_paths(rep: Report) -> None:
    ip = ROOT / "install" / "install.ps1"
    if not ip.exists():
        if not IS_SOURCE_REPO:
            return  # установленная раскладка без install/
        rep.error("install.ps1 отсутствует")
        return
    text = ip.read_text(encoding="utf-8", errors="replace")
    for needle in ["openworks", "ValidateSet", "adapters\\$Tool", "examples\\v8-project.example.json"]:
        if needle not in text:
            rep.error(f"install.ps1: отсутствует фрагмент '{needle}'")
    if "opencode" in text and ".opencode" not in text:
        rep.error("install.ps1: содержит 'opencode' без .opencode/ (некорректное использование)")
    else:
        rep.ok("install.ps1: opencode usage (только .opencode/ пути для openworks)")
    # 8.9: install.ps1 должен удалять существующие --- delimiters из frontmatter
    if "---`r`n$fm" in text or "$fm -replace" in text:
        rep.ok("install.ps1: defense-in-depth для frontmatter delimiters")
    else:
        rep.error("install.ps1: нет защиты от двойного frontmatter (8.9)")


def check_agents(rep: Report) -> None:
    agents_dir = ROOT / "core" / "agents" if IS_SOURCE_REPO else None
    # Установленная раскладка: ищем по путям адаптеров
    adapter_dirs = {
        "kilo": ".kilo/agent",
        "claude": ".claude/agents",
        "openworks": ".opencode/agents",
        "codex": "agents",
    }
    if IS_SOURCE_REPO:
        for a in EXPECTED_AGENTS:
            p = agents_dir / f"{a}.md"
            if p.exists() and p.stat().st_size > 0:
                rep.ok(f"agent: {a}.md")
            else:
                rep.error(f"agent: отсутствует/пуст: core/agents/{a}.md")
    else:
        for tool, adir in adapter_dirs.items():
            ap = ROOT / adir
            if ap.is_dir():
                missing = [a for a in EXPECTED_AGENTS if not (ap / f"{a}.md").exists()]
                if missing:
                    rep.error(f"{tool} ({adir}): отсутствуют: {', '.join(missing)}")
                else:
                    rep.ok(f"{tool} ({adir}): все {len(EXPECTED_AGENTS)} агентов")


def check_reviewer_in_adapters(rep: Report) -> None:
    for ad in ADAPTERS:
        ad_dir = ROOT / "adapters" / ad if IS_SOURCE_REPO else None
        if not ad_dir or not ad_dir.is_dir():
            continue
        found = False
        fm = ad_dir / "frontmatter" / "1c-reviewer.yml"
        if fm.exists():
            found = True
        tpl = ad_dir / "AGENTS.md.tpl"
        if tpl.exists() and "1c-reviewer" in tpl.read_text(encoding="utf-8", errors="replace"):
            found = True
        if found:
            rep.ok(f"adapter {ad}: 1c-reviewer присутствует")
        else:
            rep.error(f"adapter {ad}: 1c-reviewer отсутствует")


def check_sdd_risk_gates(rep: Report) -> None:
    spec_readme = ROOT / "core" / "sdd" / "README.md" if IS_SOURCE_REPO else ROOT / "specs" / "README.md"
    if not spec_readme.exists():
        rep.error("SDD README не найден")
        return
    text = spec_readme.read_text(encoding="utf-8", errors="replace")
    for needle in ["status:", "risk:", "approved_by", "approved_at", "scope_hash", "1c-reviewer", "review.md"]:
        if needle not in text:
            rep.error(f"SDD README: отсутствует риск-gate элемент '{needle}'")
    if "```yaml" not in text or "approved" not in text:
        rep.error("SDD README: шаблон spec не содержит машиночитаемый yaml-блок status/risk")
    rep.ok("SDD README: risk gates присутствуют")


def check_applier_guards(rep: Report) -> None:
    g = ROOT / "core" / "scripts" / "applier_guard.py" if IS_SOURCE_REPO else ROOT / "scripts" / "applier_guard.py"
    if not g.exists():
        rep.error("applier_guard.py отсутствует")
        return
    # Проверка блокировки production
    with tempfile.TemporaryDirectory(prefix="applier_guard_") as td:
        tdpath = Path(td)
        cfg = {"environment": "production", "databases": [{"id": "db1", "type": "file", "path": "x", "environment": "production"}]}
        (tdpath / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
        r = rep.run(
            [sys.executable, str(g), "--task", "T1", "--db", "db1", "--op", "update", "--config", str(tdpath / "cfg.json")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if r.returncode != 0 and "production" in (r.stdout + r.stderr).lower():
            rep.ok("applier_guard: блокирует production")
        else:
            rep.error(f"applier_guard: НЕ блокирует production (exit={r.returncode})")
        # Отсутствие environment -> блок
        cfg2 = {"databases": [{"id": "db1", "type": "file", "path": "x"}]}
        (tdpath / "cfg2.json").write_text(json.dumps(cfg2), encoding="utf-8")
        r2 = rep.run(
            [sys.executable, str(g), "--task", "T1", "--db", "db1", "--op", "update", "--config", str(tdpath / "cfg2.json")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if r2.returncode != 0:
            rep.ok("applier_guard: блокирует отсутствие environment")
        else:
            rep.error("applier_guard: НЕ блокирует отсутствие environment")
    # safe_apply.py существует
    sa = ROOT / "core" / "scripts" / "safe_apply.py" if IS_SOURCE_REPO else ROOT / "scripts" / "safe_apply.py"
    if sa.exists():
        rep.ok("safe_apply.py: существует (wrapper для опасных операций)")
    else:
        rep.error("safe_apply.py: отсутствует (8.5 — единый wrapper не найден)")

    # scope_hash.py CLI существует и работает
    sh = ROOT / "core" / "scripts" / "scope_hash.py" if IS_SOURCE_REPO else ROOT / "scripts" / "scope_hash.py"
    if sh.exists():
        r = rep.run([sys.executable, str(sh), "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if r.returncode == 0 and "--spec" in r.stdout:
            rep.ok("scope_hash.py: CLI --help работает")
        else:
            rep.error(f"scope_hash.py: CLI не работает (exit={r.returncode})")
    else:
        rep.error("scope_hash.py: отсутствует")


def check_kilo_tools_field(rep: Report) -> None:
    """Проверка: Kilo frontmatter НЕ содержит tools: field (не в схеме Kilo — вызывает ошибку)."""
    if not IS_SOURCE_REPO:
        return
    fm_dir = ROOT / "adapters" / "kilo" / "frontmatter"
    if not fm_dir.is_dir():
        return
    for agent in EXPECTED_AGENTS:
        yml = fm_dir / f"{agent}.yml"
        if not yml.exists():
            continue
        text = yml.read_text(encoding="utf-8", errors="replace")
        if "tools:" in text:
            rep.error(f"kilo-tools: {agent}.yml содержит tools: — Kilo schema не поддерживает это поле (Expected object | undefined)")
        else:
            rep.ok(f"kilo-tools: {agent}.yml без tools: (корректно для Kilo schema)")


def check_kilo_permission_order(rep: Report) -> None:
    """Проверка: в Kilo frontmatter общий deny ("*": deny) должен предшествовать
    специфичным allow в каждой карте permissions (bash, skill, edit).
    Правило Kilo: последнее совпавшее правило определяет результат.
    Если deny стоит после allow, он перекрывает исключения.
    MCP tool permissions — flat keys под permission: (см. check_mcp_permissions_flat)."""
    if not IS_SOURCE_REPO:
        return
    fm_dir = ROOT / "adapters" / "kilo" / "frontmatter"
    if not fm_dir.is_dir():
        return
    import re as _re

    # Простая модель сопоставления glob-паттернов для тестирования
    def glob_match(pattern: str, value: str) -> bool:
        """Простое сопоставление glob: * = любой символ, ? = один символ."""
        # Конвертируем glob в regex
        regex = _re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
        return bool(_re.match(f"^{regex}$", value))

    def evaluate_permission(rules: list[tuple[str, str]], command: str) -> str:
        """Вычислить результат permission по правилам Kilo: последнее совпадение побеждает.
        rules: [(pattern, action)] в порядке объявления.
        Возвращает: 'allow', 'deny', или 'default' если нет совпадений."""
        result = "default"
        for pattern, action in rules:
            if glob_match(pattern, command):
                result = action
        return result

    # Тестовые команды для каждой роли
    test_cases = {
        "1c-applier": [
            ("bash", "python scripts/safe_apply.py --task TASK-1 --db test", "allow"),
            ("bash", "python scripts/safe_backup.py --task TASK-1 --db test", "allow"),
            ("bash", "python scripts/applier_guard.py --help", "allow"),
            ("bash", "python scripts/bsl-check.py file.bsl", "allow"),
            ("bash", "python scripts/evil_script.py", "deny"),
            ("bash", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .kilo/skills/db-dump-xml/scripts/db-dump-xml.ps1 -ConfigDir x", "allow"),
            ("bash", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .kilo/skills/db-load-xml/scripts/db-load-xml.ps1", "deny"),
            ("bash", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .kilo/skills/db-dump-xml/scripts/../../db-load-xml/scripts/db-load-xml.ps1", "deny"),
            ("bash", "python scripts/safe_apply.py --task TASK-1 --db test --confirm-applied", "allow"),
            ("bash", "python scripts/safe_apply.py --task TASK-1 --db test --resolve-unknown-outcome x", "deny"),
            ("bash", "python scripts/safe_apply.py --task TASK-1 --db test --baseline confirmed", "deny"),
            ("edit", ".v8-project.json", "deny"),
            ("edit", "pilot-control/TASK-1/review.md", "deny"),
            ("skill", "db-list", "allow"),
            ("skill", "db-load-xml", "deny"),
            ("skill", "meta-info", "deny"),
        ],
        "1c-reviewer": [
            ("bash", "python scripts/scope_hash.py --spec file.md", "allow"),
            ("bash", "python scripts/bsl-check.py file.bsl", "allow"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("bash", "python scripts/evil_script.py", "deny"),
            ("edit", "projects/test/src/file.bsl", "deny"),
            ("edit", "pilot-control/TASK-1/review.md", "deny"),
            ("edit", ".kilo/logs/1c-reviewer/log.md", "allow"),
            ("edit", "specs/TASK-1/03_solution_spec.md", "deny"),
            ("skill", "meta-info", "deny"),
        ],
        "1c-do": [
            ("bash", "python scripts/build_summaries.py --project test", "allow"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("bash", "python scripts/evil_script.py", "deny"),
            ("edit", "specs/TASK-1/00_request.md", "allow"),
            ("edit", "nested/specs/TASK-1/00_request.md", "allow"),
            ("edit", "sub/dir/specs/TASK-2/00_request.md", "allow"),
            ("edit", "pilot-control/TASK-1/review.md", "allow"),
            ("edit", "nested/pilot-control/TASK-1/review.md", "allow"),
            ("edit", ".kilo/logs/1c-do/2026-01-01/x.md", "allow"),
            ("edit", "sub/.kilo/logs/1c-do/2026-01-01/x.md", "allow"),
            ("read", "sub/specs/TASK-1/03_solution_spec.md", "allow"),
            ("read", "nested/.kilo/logs/1c-do/2026-01-01/x.md", "allow"),
            ("edit", "projects/test/src/file.bsl", "deny"),
            ("edit", ".v8-project.json", "deny"),
            ("edit", "INSTRUCTIONS.md", "deny"),
            ("skill", "meta-info", "deny"),
            ("task", "", "allow"),
        ],
        "1c-developer": [
            ("bash", "python scripts/bsl-check.py file.bsl", "allow"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("bash", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .kilo/skills/form-add/scripts/form-add.ps1 -FormName X", "allow"),
            ("bash", "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .kilo/skills/form-add/../db-load-xml/scripts/db-load-xml.ps1", "deny"),
            ("edit", "projects/test/src/file.bsl", "allow"),
            ("edit", ".v8-project.json", "deny"),
        ],
        "1c-analyst": [
            ("bash", "python scripts/scope_hash.py --spec file.md", "allow"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("edit", "specs/TASK-1/03_solution_spec.md", "allow"),
            ("edit", "projects/test/src/file.bsl", "deny"),
            ("skill", "meta-info", "allow"),
            ("skill", "db-list", "default"),
        ],
        "1c-tools": [
            ("bash", "python scripts/build_summaries.py --project test", "allow"),
            ("bash", "python scripts/build_summaries.py --project test --context-dir .opencode/context/projects", "allow"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("skill", "meta-info", "deny"),
            ("edit", "projects/test/src/file.bsl", "deny"),
        ],
        "1c-git-reviewer": [
            ("bash", "python scripts/git_readonly.py --repo . log origin/dev --oneline --grep=123456", "allow"),
            ("bash", "python scripts/git_readonly.py --repo . fetch origin dev prod", "allow"),
            ("bash", "python scripts/bsl-check.py file.bsl", "allow"),
            ("bash", "git push origin dev", "deny"),
            ("bash", "git fetch origin dev", "deny"),
            ("bash", "git status", "deny"),
            ("bash", "python scripts/safe_apply.py --help", "deny"),
            ("bash", "python scripts/build_summaries.py --project test", "deny"),
            ("edit", "projects/test/src/file.bsl", "deny"),
            ("edit", ".kilo/logs/1c-git-reviewer/log.md", "allow"),
            ("edit", "specs/TASK-1/03_solution_spec.md", "deny"),
            ("skill", "meta-info", "deny"),
        ],
    }

    for agent, cases in test_cases.items():
        yml_path = fm_dir / f"{agent}.yml"
        if not yml_path.exists():
            continue
        text = yml_path.read_text(encoding="utf-8", errors="replace")

        # Парсим permission блоки (простой парсер)
        perm_maps: dict[str, list[tuple[str, str]]] = {}
        current_map = None
        for line in text.splitlines():
            stripped = line.strip()
            # Заголовок карты (read:, bash:, edit:, skill:, mcp:, task:)
            m = _re.match(r"^(\w+):\s*$", stripped)
            if m and m.group(1) in ("read", "glob", "grep", "list", "edit", "bash", "skill", "task"):
                current_map = m.group(1)
                perm_maps[current_map] = []
                continue
            # Правило: "pattern": action
            if current_map:
                m2 = _re.match(r'^"([^"]+)":\s*(allow|deny|ask)$', stripped)
                if m2:
                    perm_maps[current_map].append((m2.group(1), m2.group(2)))

        for perm_type, command, expected in cases:
            if perm_type not in perm_maps:
                continue
            result = evaluate_permission(perm_maps[perm_type], command)
            if result == expected:
                rep.ok(f"perm-order: {agent}/{perm_type} '{command[:40]}' → {result}")
            else:
                rep.error(f"perm-order: {agent}/{perm_type} '{command[:40]}' → {result} (ожидался {expected})")


def check_scope_hash_permissions(rep: Report) -> None:
    """Проверка: analyst и reviewer имеют scope_hash.py в bash whitelist."""
    if not IS_SOURCE_REPO:
        return
    for tool in ("kilo", "openworks"):
        fm_dir = ROOT / "adapters" / tool / "frontmatter"
        if not fm_dir.is_dir():
            continue
        for agent in ("1c-analyst", "1c-reviewer"):
            yml = fm_dir / f"{agent}.yml"
            if not yml.exists():
                continue
            text = yml.read_text(encoding="utf-8", errors="replace")
            if "scope_hash.py" in text:
                rep.ok(f"scope-hash-perm: {tool}/{agent}.yml разрешает scope_hash.py")
            else:
                rep.error(f"scope-hash-perm: {tool}/{agent}.yml НЕ разрешает scope_hash.py")


def check_finding_address_format(rep: Report) -> None:
    """Проверка: обязательная адресация замечаний (finding address format).

    Канонический формат описан в общем on-demand правиле review-checklist.md
    (загружается и 1c-reviewer, и 1c-git-reviewer). Требуется, чтобы:
    1. review-checklist.md содержит раздел «Формат замечаний (адресация)» с
       обязательными полями (Конфигуратор / Файл / Место / Замечание), правилами
       версий (новая/старая/родитель), «не выдумывать», «отдельный адрес» для
       модуля и макета, и явным «не удалось определить»;
    2. 1c-git-reviewer.md содержит секцию адресации, ссылку на review-checklist.md,
       git-специфичное правило версии (<SHA>~1), «не удалось определить» и запрет
       «неполным» замечаниям «только объект + SHA»;
    3. 1c-reviewer.md Findings требуют точный адрес и ссылаются на тот же формат.
    """
    if not IS_SOURCE_REPO:
        return

    rule = ROOT / "core" / "rules" / "review-checklist.md"
    if not rule.exists():
        rep.error("finding-address: core/rules/review-checklist.md не найден")
        return
    rtext = rule.read_text(encoding="utf-8", errors="replace")
    rule_markers = [
        "Формат замечаний (адресация)",
        "Конфигуратор:",
        "Файл:",
        "Место:",
        "Замечание:",
        "1c-git-reviewer",
        "<SHA>~1",
        "Не выдумывать",
        "отдельный адрес",
        "не удалось определить",
    ]
    for m in rule_markers:
        if m in rtext:
            rep.ok(f"finding-address: review-checklist.md содержит «{m}»")
        else:
            rep.error(f"finding-address: review-checklist.md не содержит «{m}»")

    gr = ROOT / "core" / "agents" / "1c-git-reviewer.md"
    if not gr.exists():
        rep.error("finding-address: core/agents/1c-git-reviewer.md не найден")
        return
    gtext = gr.read_text(encoding="utf-8", errors="replace")
    gr_markers = [
        "Формат замечаний (адресация)",
        "review-checklist.md",
        "<SHA>~1",
        "не удалось определить",
        "неполным",
        "отдельный адрес",
    ]
    for m in gr_markers:
        if m in gtext:
            rep.ok(f"finding-address: 1c-git-reviewer.md содержит «{m}»")
        else:
            rep.error(f"finding-address: 1c-git-reviewer.md не содержит «{m}»")

    rv = ROOT / "core" / "agents" / "1c-reviewer.md"
    if not rv.exists():
        rep.error("finding-address: core/agents/1c-reviewer.md не найден")
        return
    rvtext = rv.read_text(encoding="utf-8", errors="replace")
    rv_markers = [
        "review-checklist.md",
        "не удалось определить",
        "неполным",
    ]
    for m in rv_markers:
        if m in rvtext:
            rep.ok(f"finding-address: 1c-reviewer.md содержит «{m}»")
        else:
            rep.error(f"finding-address: 1c-reviewer.md не содержит «{m}»")


def check_git_review_contract(rep: Report) -> None:
    """Contract checks + real Git evidence across multiple task commits."""
    if not IS_SOURCE_REPO:
        return
    test_path = ROOT / "core/scripts/test_git_review_contract.py"
    if not test_path.exists():
        rep.error("git-review-contract: test_git_review_contract.py отсутствует")
        return
    result = rep.run([sys.executable, str(test_path)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("git-review-contract: формат/права/MCP + multi-commit evidence: PASS")
    else:
        rep.error(f"git-review-contract: exit={result.returncode}: {result.stderr[-2000:]}")


def check_git_reviewer_agent(rep: Report) -> None:
    """Проверки агента 1c-git-reviewer (прямой Git code review, вне SDD-pipeline).

    1. Frontmatter существует во всех адаптерах (kilo, openworks, claude);
    2. mode: all (прямой выбор пользователем) в kilo + openworks; без model: override;
    3. bash whitelist: ТОЛЬКО git_readonly.py + bsl-check.py; raw git не разрешён;
    4. Тело агента содержит маркеры режимов и read-only Git политики;
    5. git_readonly.py существует, --help работает, мутирующий subcommand отвергается;
    6. Детерминированный набор test_git_reviewer.py → exit 0.
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    agent_md = ROOT / "core" / "agents" / "1c-git-reviewer.md"
    if not agent_md.exists():
        rep.error("git-reviewer: core/agents/1c-git-reviewer.md отсутствует")
        return
    body = agent_md.read_text(encoding="utf-8", errors="replace")
    for label, marker in [
        ("режим Code Review", "# Режим Code Review"),
        ("режим Dev vs Prod", "# Режим Dev vs Prod"),
        ("статусы PRESENT/UNCERTAIN", "- **UNCERTAIN**"),
        ("read-only wrapper", "git_readonly.py"),
        ("явные ветки fetch", "fetch <remote> dev prod"),
        ("запрет общего diff веток", "НЕ diff задачи"),
        ("отсутствие SHA не равно отсутствию переноса", "≠ отсутствие переноса"),
        ("on-demand чек-листы", "On-demand правила"),
    ]:
        if marker in body:
            rep.ok(f"git-reviewer: 1c-git-reviewer.md содержит «{label}»")
        else:
            rep.error(f"git-reviewer: 1c-git-reviewer.md не содержит «{label}» (marker: {marker[:40]})")

    fm_expect = {
        "kilo": ROOT / "adapters" / "kilo" / "frontmatter" / "1c-git-reviewer.yml",
        "openworks": ROOT / "adapters" / "openworks" / "frontmatter" / "1c-git-reviewer.yml",
        "claude": ROOT / "adapters" / "claude" / "frontmatter" / "1c-git-reviewer.yml",
    }
    for tool, p in fm_expect.items():
        if not p.exists():
            rep.error(f"git-reviewer: frontmatter {tool}/1c-git-reviewer.yml отсутствует")
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        rep.ok(f"git-reviewer: frontmatter {tool}/1c-git-reviewer.yml существует")
        if tool in ("kilo", "openworks"):
            if _re.search(r"(?m)^mode:\s*all\s*$", text):
                rep.ok(f"git-reviewer: {tool} mode: all (прямой выбор пользователем)")
            else:
                rep.error(f"git-reviewer: {tool}/1c-git-reviewer.yml без mode: all")
            if _re.search(r"(?m)^model:", text):
                rep.error(f"git-reviewer: {tool}/1c-git-reviewer.yml содержит model: override (public — model-neutral)")
            else:
                rep.ok(f"git-reviewer: {tool}/1c-git-reviewer.yml без model: (model-neutral)")
            if '"python scripts/git_readonly.py *": allow' in text:
                rep.ok(f"git-reviewer: {tool} bash whitelist содержит git_readonly.py")
            else:
                rep.error(f"git-reviewer: {tool}/1c-git-reviewer.yml не разрешает git_readonly.py")
            # raw git не разрешён: ни один bash-паттерн не начинается с "git
            raw_git = [m.group(1) for m in _re.finditer(r'"(git[^"]*)":\s*allow', text)]
            if raw_git:
                rep.error(f"git-reviewer: {tool} разрешает raw git: {raw_git[:3]}")
            else:
                rep.ok(f"git-reviewer: {tool} raw git-команды не разрешены (только wrapper)")
            if "safe_apply" in text or "db-load" in text:
                rep.error(f"git-reviewer: {tool}/1c-git-reviewer.yml содержит лишние права (safe_apply/db-load)")
            else:
                rep.ok(f"git-reviewer: {tool}/1c-git-reviewer.yml без apply/db-прав")

    # OpenWork must leave the startup agent to the user/OpenCode defaults.
    ocj = ROOT / "adapters" / "openworks" / "opencode.json.tpl"
    if ocj.exists():
        data = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
        if "default_agent" not in data:
            rep.ok("git-reviewer: OpenWork не навязывает default_agent")
        else:
            rep.error("git-reviewer: OpenWork шаблон навязывает default_agent")

    # wrapper: существует, help работает, мутирующая команда отвергается
    wrapper = ROOT / "core" / "scripts" / "git_readonly.py"
    if not wrapper.exists():
        rep.error("git-reviewer: core/scripts/git_readonly.py отсутствует")
        return
    rep.ok("git-reviewer: core/scripts/git_readonly.py существует")
    r = rep.run([sys.executable, str(wrapper), "--help"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode == 0 and "read-only" in r.stdout:
        rep.ok("git-reviewer: git_readonly.py --help работает")
    else:
        rep.error(f"git-reviewer: git_readonly.py --help не работает (exit={r.returncode})")
    r = rep.run([sys.executable, str(wrapper), "--repo", ".", "push", "origin", "dev"],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode == 2:
        rep.ok("git-reviewer: git_readonly.py отвергает мутирующий subcommand (push → exit 2)")
    else:
        rep.error(f"git-reviewer: git_readonly.py НЕ отверг push (exit={r.returncode})")

    # детерминированные Git-тесты (временные репозитории + локальный mock remote)
    test_path = ROOT / "core" / "scripts" / "test_git_reviewer.py"
    if not test_path.exists():
        rep.error("git-reviewer: test_git_reviewer.py не найден")
        return
    r = rep.run([sys.executable, str(test_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    if r.returncode == 0:
        m = _re.search(r"Итог: PASS=(\d+), FAIL=(\d+)", r.stdout)
        if m and m.group(2) == "0":
            rep.ok(f"git-reviewer: test_git_reviewer.py → PASS={m.group(1)}, FAIL=0")
        elif "SKIP" in r.stdout:
            rep.warn("git-reviewer: test_git_reviewer.py → SKIP (git не найден в PATH)")
        else:
            rep.ok("git-reviewer: test_git_reviewer.py → exit 0")
    else:
        rep.error(f"git-reviewer: test_git_reviewer.py → exit {r.returncode}")
        for line in (r.stdout or "").strip().split("\n")[-5:]:
            if line.strip():
                rep.error(f"  git-reviewer: {line.strip()}")


def check_bsl_comment_regression(rep: Report) -> None:
    """Проверка: bsl-check.py не ложно срабатывает на комментариях с ключевыми словами."""
    bsl_check = ROOT / "core" / "scripts" / "bsl-check.py" if IS_SOURCE_REPO else ROOT / "scripts" / "bsl-check.py"
    if not bsl_check.exists():
        rep.error("bsl-comment: bsl-check.py не найден")
        return
    # Создать тестовый BSL с "Цикл" в комментарии (сбалансированный)
    test_bsl_ok = """\ufeff// Тест: Цикл в комментарии
\u041f\u0440\u043e\u0446\u0435\u0434\u0443\u0440\u0430 \u0422\u0435\u0441\u0442()\r
\r
\t// \u042d\u0442\u043e \u0426\u0438\u043a\u043b \u043f\u043e \u044d\u043b\u0435\u043c\u0435\u043d\u0442\u0430\u043c\r
\t\u0414\u043b\u044f \u041a\u0430\u0436\u0434\u043e\u0433\u043e \u042d\u043b\u0435\u043c\u0435\u043d\u0442 \u0418\u0437 \u041a\u043e\u043b\u043b\u0435\u043a\u0446\u0438\u0438 \u0426\u0438\u043a\u043b\r
\t\t\u0421\u043e\u043e\u0431\u0449\u0438\u0442\u044c(\u042d\u043b\u0435\u043c\u0435\u043d\u0442);\r
\t\u041a\u043e\u043d\u0435\u0446\u0426\u0438\u043a\u043b\u0430;\r
\t// \u041a\u043e\u043d\u0435\u0446\u0426\u0438\u043a\u043b\u0430 \u0432 \u043a\u043e\u043c\u043c\u0435\u043d\u0442\u0430\u0440\u0438\u0438\r
\u041a\u043e\u043d\u0435\u0446\u041f\u0440\u043e\u0446\u0435\u0434\u0443\u0440\u044b\r
"""
    # Создать тестовый BSL с несбалансированным циклом
    test_bsl_bad = """\ufeff// Тест: несбалансированный цикл
\u041f\u0440\u043e\u0446\u0435\u0434\u0443\u0440\u0430 \u0422\u0435\u0441\u0442()\r
\r
\t\u0414\u043b\u044f \u041a\u0430\u0436\u0434\u043e\u0433\u043e \u042d\u043b\u0435\u043c\u0435\u043d\u0442 \u0418\u0437 \u041a\u043e\u043b\u043b\u0435\u043a\u0446\u0438\u0438 \u0426\u0438\u043a\u043b\r
\t\t\u0421\u043e\u043e\u0431\u0449\u0438\u0442\u044c(\u042d\u043b\u0435\u043c\u0435\u043d\u0442);\r
\t// \u041d\u0435\u0445\u0432\u0430\u0442\u0430\u0435\u0442 \u041a\u043e\u043d\u0435\u0446\u0426\u0438\u043a\u043b\u0430\r
\u041a\u043e\u043d\u0435\u0446\u041f\u0440\u043e\u0446\u0435\u0434\u0443\u0440\u044b\r
"""
    with tempfile.TemporaryDirectory(prefix="bsl_reg_") as td:
        tdpath = Path(td)
        ok_file = tdpath / "test_ok.bsl"
        ok_file.write_text(test_bsl_ok, encoding="utf-8")
        bad_file = tdpath / "test_bad.bsl"
        bad_file.write_text(test_bsl_bad, encoding="utf-8")

        # Force a non-UTF8 locale: CLI output must remain UTF-8 (Windows CI regression).
        bsl_env = dict(os.environ, PYTHONIOENCODING="ascii")
        # Положительный: 0 ERROR (исключаем итоговую строку с ERROR=0)
        r_ok = rep.run([sys.executable, str(bsl_check), str(ok_file)], env=bsl_env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        ok_error_lines = [l for l in r_ok.stdout.splitlines() if l.startswith("ERROR ")]
        if r_ok.returncode == 0 and not ok_error_lines:
            rep.ok("bsl-comment: комментарий с Цикл не вызывает ложный ERROR")
        else:
            rep.error(f"bsl-comment: ложное срабатывание на комментарии с Цикл (exit={r_ok.returncode}, errors={ok_error_lines})")

        # Негативный: ERROR присутствует (исключаем итоговую строку)
        r_bad = rep.run([sys.executable, str(bsl_check), str(bad_file)], env=bsl_env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        bad_error_lines = [l for l in r_bad.stdout.splitlines() if l.startswith("ERROR ")]
        if r_bad.returncode != 0 and bad_error_lines:
            rep.ok("bsl-comment: несбалансированный цикл детектируется (ERROR)")
        else:
            rep.error(f"bsl-comment: несбалансированный цикл НЕ детектируется (exit={r_bad.returncode})")


def check_development_preflight(rep: Report) -> None:
    script_dir = ROOT / "core" / "scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    r = rep.run([sys.executable, str(script_dir / "test_development_preflight.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode == 0:
        rep.ok("development-preflight: regression passed")
    else:
        rep.error(f"development-preflight: {r.stdout[-2000:]} {r.stderr[-2000:]}")


def check_cli_contract(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_cli_contract.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode:
        rep.error(f"cli-contract: {(result.stdout + result.stderr)[-2000:]}")
    else:
        rep.ok("cli-contract: final exit line and single-scenario scope hash")


# Полный тест установки Codex: шесть тестов, четыре прогона установщика и вложенный
# validate --skip-smoke установленной копии без дублированных тяжёлых наборов.
CODEX_ADAPTER_TIMEOUT = 480

# Тяжёлые регрессионные наборы, которые вызывающая проверка может пропустить через
# --skip-suite, если сама доказала, что тот же набор уже прогнан на тех же байтах.
SKIPPABLE_SUITES = ("apply-batch", "confirm-applied", "review-binding", "repository", "update-detached",
                    "continue-run")


def _timeout_tail(exc: subprocess.TimeoutExpired, limit: int = 3000) -> str:
    out = exc.stdout or ""
    err = exc.stderr or ""
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    if isinstance(err, bytes):
        err = err.decode("utf-8", "replace")
    tail = (out + err)[-limit:].strip()
    return tail or "(вывода нет)"


def check_codex_adapter(rep: Report, skip_smoke: bool) -> None:
    if IS_SOURCE_REPO:
        cmd = [sys.executable, str(ROOT / "core/scripts/test_codex_adapter.py")]
        if skip_smoke:
            cmd.append("--source-only")
        result = rep.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=CODEX_ADAPTER_TIMEOUT)
        if result.returncode == 0:
            rep.ok("codex-adapter: source contracts" if skip_smoke else
                   "codex-adapter: native skills/agents, migration, repeated update and user-file protection")
        else:
            rep.error(f"codex-adapter: {result.stdout[-1000:]} {result.stderr[-3000:]}")
    elif (ROOT / ".codex/agents").is_dir():
        from codex_layout import check_layout
        try:
            errors = check_layout(ROOT)
        except ImportError as exc:
            rep.error(str(exc))
            return
        if errors:
            for error in errors:
                rep.error(error)
        else:
            rep.ok("Codex: eight native agent TOML files and .agents/skills present")


def check_confirmed_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_confirmed_regressions.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("confirmed-regressions: native skills, async BSL, report aliases and strict explicit object lists")
    else:
        rep.error(f"confirmed-regressions: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_guard_hardening_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_guard_hardening.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("guard-hardening: streaming backup hash, no self-review, extension profile fail-closed")
    else:
        rep.error(f"guard-hardening: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_v8path_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_v8path.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("v8path: database path wins over root for load/update/backup; no silent substitution")
    else:
        rep.error(f"v8path: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_apply_batch_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_apply_batch.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    if result.returncode == 0:
        rep.ok("apply-batch: repository connection line blocks update; stage timeout journaled as unknown")
    else:
        rep.error(f"apply-batch: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_xml_equivalence_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_xml_equivalence.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("xml-equivalence: only indentation tabs/spaces and CRLF/LF may differ; query, field, order, namespace placement, comments/PIs outside the root, mixed text, UTF-16/DOCTYPE are refused")
    else:
        rep.error(f"xml-equivalence: {(result.stdout + result.stderr)[-3000:]}")


def check_continue_run_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_continue_run.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    tail = (result.stdout + result.stderr)[-3000:]
    if result.returncode != 0:
        rep.error(f"continue-run: {tail}")
    elif "OK (skipped" in tail:
        rep.warn(f"continue-run: тесты пропущены — {tail.strip().splitlines()[-1]}")
    else:
        rep.ok("continue-run: kept load result survives the shell; unknown load confirmed on the main configuration, one update, no reload")


def check_update_detached_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_update_detached.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    tail = (result.stdout + result.stderr)[-3000:]
    if result.returncode != 0:
        rep.error(f"update-detached: {tail}")
    elif "OK (skipped" in tail:
        rep.warn(f"update-detached: тесты пропущены — {tail.strip().splitlines()[-1]}")
    else:
        rep.ok("update-detached: UpdateDBCfg survives the shell, outcome journaled in its run, single launch, status launches nothing")


def check_confirm_applied_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_confirm_applied.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    if result.returncode == 0:
        rep.ok("confirm-applied: interrupted apply closed only by main+DB configuration check; scope/profile/capture enforced")
    else:
        rep.error(f"confirm-applied: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_operator_steps(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    tests = ["test_operator_confirm.py"] + (["test_agent_permissions.py"] if IS_SOURCE_REPO else [])
    for name in tests:
        result = rep.run([sys.executable, str(scripts / name)], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=360)
        tail = (result.stdout + result.stderr)[-3000:]
        if result.returncode != 0:
            rep.error(f"operator-steps: {name}: {tail}")
        elif "skipped" in tail and "OK (skipped" in tail:
            rep.warn(f"operator-steps: {name}: часть проверок пропущена — {tail.strip().splitlines()[-1]}")
        else:
            rep.ok(f"operator-steps: {name}: agent route refused, operator terminal route works, bash rules checked")


def check_review_binding_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_review_binding.py")], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=360)
    tail = (result.stdout + result.stderr)[-3000:]
    if result.returncode != 0:
        rep.error(f"review-binding: {tail}")
    elif "OK (skipped" in tail or "Ran 0 tests" in tail:
        rep.warn(f"review-binding: тесты пропущены — {tail.strip().splitlines()[-1]}")
    else:
        rep.ok("review-binding: 06 within spec, review content_hash, reviewed snapshot loaded and recorded")


def check_load_probe_masking(rep: Report) -> None:
    if not IS_SOURCE_REPO:
        return  # the operator probe ships with the harness sources only
    test = ROOT / "docs/experiments/test_repository_load_probe.py"
    result = rep.run([sys.executable, str(test)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=240)
    if result.returncode == 0:
        rep.ok("load-probe: diagnostic command built masked; quoted credentials never in artifacts")
    else:
        rep.error(f"load-probe: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_repository_setup_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_repository_setup.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("repository-setup: scoped profile transactions and approval regressions passed")
    else:
        rep.error(f"repository-setup: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_repository_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_repository.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if result.returncode == 0:
        rep.ok("repository: profile/env/comment/receipt/publication regressions passed")
    else:
        rep.error(f"repository: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_git_repository_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_git_repository.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("git-repository: early identity gate, missing clone and bounded discovery regressions passed")
    else:
        rep.error(f"git-repository: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_python_runtime_regressions(rep: Report) -> None:
    scripts = ROOT / "core/scripts" if IS_SOURCE_REPO else ROOT / "scripts"
    result = rep.run([sys.executable, str(scripts / "test_python_runtime.py")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode == 0:
        rep.ok("python-runtime: diagnostics and warning-free Git fixtures passed")
    else:
        rep.error(f"python-runtime: {result.stdout[-1000:]} {result.stderr[-3000:]}")


def check_plan_parser(rep: Report) -> None:
    """Запуск регрессионных тестов парсера apply-плана."""
    test_path = ROOT / "core" / "scripts" / "test_plan_parser.py" if IS_SOURCE_REPO else ROOT / "scripts" / "test_plan_parser.py"
    if not test_path.exists():
        rep.error("plan-parser: test_plan_parser.py не найден")
        return
    r = rep.run([sys.executable, str(test_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode == 0:
        rep.ok("plan-parser: test_plan_parser.py → exit 0")
    else:
        rep.error(f"plan-parser: test_plan_parser.py → exit {r.returncode}")


# ==================== ADVERSARIAL TESTS ====================

try:
    sys.path.insert(0, str(ROOT / "core" / "scripts") if IS_SOURCE_REPO else str(ROOT / "scripts"))
    from scope_hash import compute_scope_hash
except ImportError:
    compute_scope_hash = None

import hashlib as _hashlib

# Canary secrets для проверки redaction
CANARY_SECRET = "TEST_SECRET_MUST_NOT_APPEAR"
CANARY_USERNAME = "TEST_USERNAME_MUST_NOT_APPEAR"


def _run_guard(rep: Report, guard_path: Path, project_root: Path, cfg: dict,
               specs_dir: Path, control_dir: Path,
               task: str, db: str, op: str, mode: str = "Partial",
               files: str = "") -> int:
    """Запустить guard с явным project-root и control-dir."""
    with tempfile.TemporaryDirectory(prefix="adv_guard_") as td:
        cfg_path = Path(td) / "cfg.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        cmd = [sys.executable, str(guard_path), "--config", str(cfg_path),
               "--specs-dir", str(specs_dir), "--control-dir", str(control_dir),
               "--project-root", str(project_root), "--mode", mode]
        if task:
            cmd += ["--task", task]
        if files:
            cmd += ["--files", files]
        cmd += ["--db", db, "--op", op]
        r = rep.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        return r.returncode


def _make_spec_file(specs_dir: Path, task: str, **yaml_fields) -> str:
    task_dir = specs_dir / task
    task_dir.mkdir(parents=True, exist_ok=True)
    # Вычислить hash из секций БЕЗ yaml-блока (scope_hash исключается из hash)
    # Сначала создаём контент БЕЗ scope_hash в yaml
    yaml_lines = []
    for k, v in yaml_fields.items():
        if v is None:
            yaml_lines.append(f"{k}: null")
        else:
            yaml_lines.append(f"{k}: {v}")
    yaml_block_no_hash = "\n".join(yaml_lines)
    content_no_hash = f"""# Solution Spec: {task}

```yaml
{yaml_block_no_hash}
```

## Границы изменения
- тестовый scope A
- тестовый scope B

## Затрагиваемые файлы
- projects/test/src/test.bsl

## Критерии приёмки
- тест
"""
    # Вычислить hash из контента (scope_hash.py исключает yaml-блок)
    if compute_scope_hash:
        h = compute_scope_hash(content_no_hash)
    else:
        h = "abc123"
    # Теперь записать spec с scope_hash в yaml-блоке
    if "scope_hash" not in yaml_fields:
        yaml_fields["scope_hash"] = h
    yaml_lines2 = []
    for k, v in yaml_fields.items():
        if v is None:
            yaml_lines2.append(f"{k}: null")
        else:
            yaml_lines2.append(f"{k}: {v}")
    yaml_block2 = "\n".join(yaml_lines2)
    content = f"""# Solution Spec: {task}

```yaml
{yaml_block2}
```

## Границы изменения
- тестовый scope A
- тестовый scope B

## Затрагиваемые файлы
- projects/test/src/test.bsl

## Критерии приёмки
- тест
"""
    (task_dir / "03_solution_spec.md").write_text(content, encoding="utf-8")
    return h


def _make_report_file(specs_dir: Path, task: str, scope_hash: str, spec_version: str = "1") -> Path:
    task_dir = specs_dir / task
    report = f"""# Отчёт об изменениях: {task}

```yaml
scope_hash: {scope_hash}
spec_version: {spec_version}
```

## Изменённые файлы
- projects/test/src/test.bsl

## Что сделано
Тестовая реализация
"""
    report_path = task_dir / "06_change_report.md"
    report_path.write_text(report, encoding="utf-8")
    return report_path


def _make_review_file(control_dir: Path, task: str, scope_hash: str,
                      spec_version: str = "1", verdict: str = "approved",
                      reviewed_by: str = "1c-reviewer",
                      reviewed_at: str = "2026-01-01T12:00:00+00:00") -> Path:
    task_dir = control_dir / task
    task_dir.mkdir(parents=True, exist_ok=True)
    content_line = ""
    try:  # reviewer's content_hash of the 06 file list (review_fingerprint.py) when the fixture has one
        import review_fingerprint
        root = control_dir.parent
        content_line = "content_hash: " + review_fingerprint.compute(root, review_fingerprint.plan_for_task(root, task)) + "\n"
    except (ImportError, OSError, ValueError):
        pass
    review = f"""# Review: {task}

```yaml
verdict: {verdict}
reviewed_by: {reviewed_by}
reviewed_at: {reviewed_at}
spec_version: {spec_version}
scope_hash: {scope_hash}
{content_line}```
"""
    review_path = task_dir / "review.md"
    review_path.write_text(review, encoding="utf-8")
    return review_path


def _make_backup_file(control_dir: Path, task: str, db_id: str, env: str,
                      project_root: Path, artifact_rel: str = "backups/test.dt",
                      status: str = "success",
                      created_at: str = "2026-01-01T12:00:00+00:00") -> Path:
    """Создать backup.md с artifact_sha256."""
    task_dir = control_dir / task
    task_dir.mkdir(parents=True, exist_ok=True)
    # Создать artifact файл
    artifact_path = project_root / artifact_rel
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_content = b"fake backup content for testing"
    artifact_path.write_bytes(artifact_content)
    artifact_sha = _hashlib.sha256(artifact_content).hexdigest()
    backup = f"""# Backup: {task}

```yaml
backup_version: 1
database_id: {db_id}
environment: {env}
created_at: {created_at}
artifact: {artifact_rel}
artifact_sha256: {artifact_sha}
status: {status}
```
"""
    backup_path = task_dir / "backup.md"
    backup_path.write_text(backup, encoding="utf-8")
    return backup_path


def _setup_positive_env(tdpath: Path, task: str = "TOK") -> tuple:
    """Создать полное окружение для позитивного теста. Возвращает (specs_dir, control_dir, hash, cfg)."""
    specs_dir = tdpath / "specs"
    control_dir = tdpath / "pilot-control"
    # Создать план-файл
    proj_dir = tdpath / "projects" / "test" / "src"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "test.bsl").write_text("// test\n", encoding="utf-8")
    # Создать spec с реальным hash
    h = _make_spec_file(specs_dir, task, status="approved", risk="low",
                        approved_by="user", approved_at="2026-01-01T12:00:00+00:00",
                        spec_version="1")
    _make_report_file(specs_dir, task, h, "1")
    _make_review_file(control_dir, task, h, "1", reviewed_by="1c-reviewer")
    _make_backup_file(control_dir, task, "local-demo", "local", tdpath)
    cfg = {
        "environment": "local", "v8path": "C:\\fake",
        "databases": [{"id": "local-demo", "type": "file", "path": ".\\base",
                       "environment": "local",
                       "username_env": "V8_USER", "password_env": "V8_PASS"}],
    }
    return specs_dir, control_dir, h, cfg


def check_adversarial_guard(rep: Report) -> None:
    """Все негативные + позитивные тесты guard."""
    g = ROOT / "core" / "scripts" / "applier_guard.py" if IS_SOURCE_REPO else ROOT / "scripts" / "applier_guard.py"
    if not g.exists():
        rep.error("adversarial: applier_guard.py не найден")
        return

    base_cfg = {
        "environment": "local", "v8path": "C:\\fake",
        "databases": [{"id": "local-demo", "type": "file", "path": ".\\base",
                       "environment": "local",
                       "username_env": "V8_USER", "password_mode": "none"}],
    }

    def _test(name: str, expected_fail: bool, func) -> None:
        with tempfile.TemporaryDirectory(prefix="adv_") as td:
            tdpath = Path(td)
            specs_dir = tdpath / "specs"
            control_dir = tdpath / "pilot-control"
            rc = func(tdpath, specs_dir, control_dir)
            if expected_fail:
                rep.ok(f"adversarial: {name} заблокирован") if rc != 0 else rep.error(f"adversarial: {name} НЕ заблокирован")
            else:
                rep.ok(f"adversarial: {name} → exit 0") if rc == 0 else rep.error(f"adversarial: {name} НЕ прошёл (exit {rc})")

    def _setup_and_guard(tdpath, specs_dir, control_dir, spec_kwargs, report_hash=None,
                         review=True, backup=True, op="update", mode="Partial", files="",
                         cfg=None, task_id="TASK-T"):
        """Создать SDD окружение и запустить guard. Возвращает exit code."""
        cfg = cfg or base_cfg
        # Создать план-файл (projects/test/src/test.bsl) относительно tdpath
        proj_dir = tdpath / "projects" / "test" / "src"
        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "test.bsl").write_text("// test\n", encoding="utf-8")
        h = _make_spec_file(specs_dir, task_id, **spec_kwargs)
        sv = spec_kwargs.get("spec_version", "1")
        _make_report_file(specs_dir, task_id, report_hash or h, sv)
        if review:
            _make_review_file(control_dir, task_id, h, sv)
        if backup:
            # Использовать свежий timestamp (текущее время)
            now_ts = datetime.now(timezone.utc).isoformat()
            _make_backup_file(control_dir, task_id, "local-demo", "local", tdpath, created_at=now_ts)
        return _run_guard(rep, g, tdpath, cfg, specs_dir, control_dir, task_id, "local-demo", op, mode, files)

    # --- Негативные тесты ---

    _test("direct-bypass без --task", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "", "local-demo", "update"))

    _test("review-missing", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"}, review=False))

    _test("empty approved_at", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "", "spec_version": "1"}))

    _test("self-approval high-risk", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "high", "approved_by": "1c-developer",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"}))

    _test("scope-hash drift", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"},
              report_hash="FAKE_HASH"))

    _test("independence violation", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "1c-reviewer",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"}))

    _test("server DB без per-db env", True,
          lambda td, sd, cd: _run_guard(rep, g, td,
              {"environment": "local", "v8path": "C:\\fake",
               "databases": [{"id": "srv1", "type": "server", "server": "srv", "ref": "db",
               "username_env": "V8_USER", "password_env": "V8_PASS"}]},
              sd, cd, "TASK-T", "srv1", "update"))

    _test("production", True,
          lambda td, sd, cd: _run_guard(rep, g, td,
              {"environment": "production", "v8path": "C:\\fake",
               "databases": [{"id": "prod1", "type": "file", "path": ".\\prod",
               "environment": "production"}]}, sd, cd, "TASK-T", "prod1", "update"))

    _test("unknown DB", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "nonexistent", "update"))

    _test("load-dt заблокирована", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "local-demo", "load-dt"))

    _test("create заблокирована", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "local-demo", "create"))

    _test("load-cf заблокирована", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "local-demo", "load-cf"))

    _test("Full mode заблокирован", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "local-demo", "load-xml", "Full"))

    _test("web-publish заблокирована", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "TASK-T", "local-demo", "web-publish"))

    _test("path traversal TASK-ID", True,
          lambda td, sd, cd: _run_guard(rep, g, td, base_cfg, sd, cd, "../etc/passwd", "local-demo", "update"))

    _test("backup-missing", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"}, backup=False))

    _test("invalid timestamp (no timezone)", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01", "spec_version": "1"}))

    _test("unknown risk", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "critical", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"}))

    _test("missing spec_version", True,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00"}))

    # --- Позитивные тесты (MUST pass with exit 0) ---

    _test("позитивный load-xml Partial", False,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"},
              op="load-xml", mode="Partial", files="projects/test/src/test.bsl"))

    _test("позитивный update", False,
          lambda td, sd, cd: _setup_and_guard(td, sd, cd,
              {"status": "approved", "risk": "low", "approved_by": "user",
               "approved_at": "2026-01-01T12:00:00+00:00", "spec_version": "1"},
              op="update"))


def check_applier_self_path(rep: Report) -> None:
    """8.7: парсить frontmatter каждого агента, сверить self-path с путём установки."""
    if not IS_SOURCE_REPO:
        return  # только для исходного репо
    adapter_dirs = {
        "kilo": (".kilo/agent", "adapters/kilo/frontmatter"),
        "claude": (".claude/agents", "adapters/claude/frontmatter"),
        "openworks": (".opencode/agents", "adapters/openworks/frontmatter"),
    }
    for tool, (install_dir, fm_dir) in adapter_dirs.items():
        fm_path = ROOT / fm_dir
        if not fm_path.is_dir():
            continue
        for agent in EXPECTED_AGENTS:
            yml = fm_path / f"{agent}.yml"
            if not yml.exists():
                continue
            text = yml.read_text(encoding="utf-8", errors="replace")
            # Ищем self-path: install_dir/agent.md
            expected = f"{install_dir}/{agent}.md"
            # Проверяем, что нет путей с другим регистром/числом каталога
            wrong_patterns = []
            # Для openworks: .openworks/ — устаревший путь, должен быть .opencode/agents/
            if tool == "openworks":
                if f".openworks/agents/{agent}.md" in text:
                    wrong_patterns.append(f".openworks/agents/{agent}.md (ожидалось .opencode/agents/)")
                if f".openworks/agent/{agent}.md" in text:
                    wrong_patterns.append(f".openworks/agent/{agent}.md (ожидалось .opencode/agents/)")
            # Для kilo: .kilo/agents/ (множественное) — должно быть .kilo/agent/
            if tool == "kilo":
                if f".kilo/agents/{agent}.md" in text:
                    wrong_patterns.append(f".kilo/agents/{agent}.md (ожидалось .kilo/agent/)")
            if wrong_patterns:
                rep.error(f"self-path {tool}/{agent}: {'; '.join(wrong_patterns)}")
            else:
                rep.ok(f"self-path {tool}/{agent}: корректен")


def check_kilo_readme_path(rep: Report) -> None:
    """8.8: README не должен содержать .kilo/agents (множественное)."""
    readme = ROOT / "README.md"
    if not readme.exists():
        return
    text = readme.read_text(encoding="utf-8", errors="replace")
    # .kilo/agents (множественное) — ошибка; .kilo/agent (единственное) — ок
    matches = re.findall(r"\.kilo/agents[/\s\"']", text)
    if matches:
        rep.error(f"kilo-path 8.8: README содержит '.kilo/agents' (ожидалось '.kilo/agent') — {len(matches)} вхождений")
    else:
        rep.ok("kilo-path 8.8: README использует '.kilo/agent' (единственное)")


def check_do_rights(rep: Report) -> None:
    """8.6: 1c-do не должен иметь изменяющие skills (meta-*/form-*/cf-*/cfe-*) в bash/skill."""
    if not IS_SOURCE_REPO:
        return
    changing_skill_patterns = [
        "meta-*", "form-*", "cf-*", "cfe-*", "mxl-*", "skd-*", "role-*",
        "subsystem-*", "xdto-*", "interface-*", "template-*", "help-*",
        "support-*", "epf-", "erf-",
    ]
    for tool in ["kilo", "openworks"]:
        fm = ROOT / "adapters" / tool / "frontmatter" / "1c-do.yml"
        if not fm.exists():
            continue
        text = fm.read_text(encoding="utf-8", errors="replace")
        offenders = []
        for pat in changing_skill_patterns:
            # Ищем в bash и skill секциях
            if f'"{pat}"' in text or f'"{pat.replace("*", "")}' in text:
                # Проверяем, что это не в deny списке
                lines = text.splitlines()
                for i, line in enumerate(lines):
                    stripped = line.strip()
                    if pat in stripped and "allow" in stripped:
                        offenders.append(f"'{pat}' in line: {stripped[:80]}")
        if offenders:
            rep.error(f"do-rights 8.6 ({tool}): 1c-do имеет изменяющие skills: {'; '.join(offenders[:3])}")
        else:
            rep.ok(f"do-rights 8.6 ({tool}): 1c-do не имеет изменяющих skills в bash/skill")


def check_example_security(rep: Report) -> None:
    ex = ROOT / "examples" / "v8-project.example.json"
    if not ex.exists():
        return
    try:
        data = json.loads(ex.read_text(encoding="utf-8-sig"))
    except Exception as e:
        rep.error(f"example json не парсится: {e}")
        return
    # Проверяем per-db environment (8.4)
    dbs = data.get("databases") or []
    for d in dbs:
        db_env = str(d.get("environment", "")).strip()
        db_type = str(d.get("type", "")).strip().lower()
        if not db_env:
            rep.error(f"example: база {d.get('id')} без per-db environment (8.4)")
        elif db_env not in ALLOWED_ENVS and db_env != "production":
            rep.error(f"example: база {d.get('id')} environment='{db_env}' недопустимо")
        # Серверная база должна иметь allow_apply
        if db_type == "server":
            allow = d.get("allow_apply")
            if not (allow is True or str(allow).strip().lower() == "true"):
                rep.warn(f"example: серверная база {d.get('id')} без allow_apply: true (рекомендуется)")
        if "user" in d or "password" in d:
            rep.error(f"example: база {d.get('id')} содержит plaintext user/password")
    env = str(data.get("environment", "")).strip()
    if env in ("local", "test", "staging"):
        rep.ok(f"example: global environment={env}")
    raw = ex.read_text(encoding="utf-8-sig")
    if re.search(r'"password"\s*:\s*"', raw):
        rep.error("example: найден plaintext 'password' (не password_env)")


def check_no_opencode_refs(rep: Report) -> None:
    """Проверка: нет устаревших упоминаний OpenCode, КРОМЕ легитимных путей .opencode/ для адаптера openworks.
    OpenWork построен на OpenCode primitives и читает .opencode/agents/*.md.
    Разрешены: .opencode/agents, .opencode/skills, .opencode/context, .opencode/logs.
    Запрещены: adapters/opencode (каталог адаптера), OpenCode как название продукта (вместо OpenWork)."""
    offenders = []
    # Легитимные пути .opencode/ для openworks адаптера
    legit_opencode = re.compile(r"\.opencode/(agents|skills|context|logs)")
    # Запрещённые паттерны: каталог adapters/opencode, "OpenCode" как название
    forbidden = re.compile(r"adapters[/\\]opencode")
    search_paths = [ROOT / "README.md", ROOT / "docs", ROOT / "NOTICE.md",
                    ROOT / "install", ROOT / "adapters"]
    if IS_SOURCE_REPO:
        search_paths += [ROOT / "core" / "agents", ROOT / "core" / "context"]
    for p in search_paths:
        if not p.exists():
            continue
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"opencode", text, re.IGNORECASE):
                start = max(0, m.start() - 5)
                context = text[start:m.end()+20]
                if not legit_opencode.search(context) and forbidden.search(context):
                    offenders.append(f"{p.relative_to(ROOT)}: ...{context}...")
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and f.suffix in (".md", ".ps1", ".py", ".tpl", ".yml", ".json", ".toml"):
                    text = f.read_text(encoding="utf-8", errors="replace")
                    for m in re.finditer(r"opencode", text, re.IGNORECASE):
                        start = max(0, m.start() - 5)
                        context = text[start:m.end()+20]
                        if not legit_opencode.search(context) and forbidden.search(context):
                            offenders.append(f"{f.relative_to(ROOT)}: ...{context}...")
    if offenders:
        for item in offenders[:5]:
            rep.error(f"OpenCode-упоминание (запрещённое): {item}")
    else:
        rep.ok("opencode: только легитимные .opencode/ пути (openworks адаптер)")


def check_claude_frontmatter_parse(rep: Report) -> None:
    """8.9: Claude .yml не должны содержать --- delimiters (install.ps1 добавляет их)."""
    if not IS_SOURCE_REPO:
        return
    fm_dir = ROOT / "adapters" / "claude" / "frontmatter"
    if not fm_dir.is_dir():
        return
    for yml in fm_dir.glob("*.yml"):
        text = yml.read_text(encoding="utf-8", errors="replace")
        stripped = text.strip()
        if stripped.startswith("---"):
            rep.error(f"claude-fm 8.9: {yml.name} содержит --- delimiter (install.ps1 добавит второй)")
        else:
            rep.ok(f"claude-fm 8.9: {yml.name} без --- (install.ps1 добавит корректно)")


def check_summaries_line_numbers(rep: Report) -> None:
    """Проверка: summaries (если есть) должны содержать номера строк для процедур/функций.
    Формат: `- имя (путь:L<номер>)`. Проверяет рабочую раскладку (.kilo/context/projects/...)."""
    import re as _re
    checked = 0
    for sdir in [ROOT / ".kilo" / "context" / "projects",
                 ROOT / ".claude" / "context" / "projects",
                 ROOT / ".opencode" / "context" / "projects",
                 ROOT / "context" / "projects"]:
        if not sdir.is_dir():
            continue
        for proj in sdir.iterdir():
            sm = proj / "summaries"
            if not sm.is_dir():
                continue
            for sf in sm.glob("*.md"):
                if sf.name.startswith("."):
                    continue
                text = sf.read_text(encoding="utf-8", errors="replace")
                # Проверяем секции «Процедуры» и «Функции»
                for section in ("Процедуры", "Функции"):
                    sec_re = _re.search(rf"## {section}\s*\n(.*?)(?=^##\s|\Z)", text, _re.S | _re.M)
                    if not sec_re:
                        continue
                    body = sec_re.group(1)
                    items = _re.findall(r"^- `([^`]+)`", body, _re.M)
                    if not items:
                        continue  # пустая секция — ок
                    checked += 1
                    # Каждый элемент должен содержать :L<номер> в той же строке
                    lines = body.splitlines()
                    without_line = []
                    for line in lines:
                        m = _re.match(r"^- `([^`]+)`", line)
                        if m and ":L" not in line:
                            without_line.append(m.group(1))
                    if without_line:
                        rep.error(f"summaries 1: {sf.name} [{section}]: без номера строки: {without_line[:3]}")
                    else:
                        rep.ok(f"summaries 1: {sf.name} [{section}]: номера строк присутствуют")
    if checked == 0:
        rep.ok("summaries 1: нет summaries для проверки (ожидаемо в исходном репо)")


def check_installer_smoke(rep: Report, skip_smoke: bool) -> None:
    if skip_smoke:
        rep.warn("smoke: пропущен (--skip-smoke)")
        return
    # install.ps1 существует только в исходном репо, не в установленной раскладке
    install_ps1 = ROOT / "install" / "install.ps1"
    if not install_ps1.exists():
        rep.ok("smoke: пропущен (install.ps1 недоступен — установленная раскладка)")
        return
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        # 8.11: отсутствие PowerShell = ERROR, а не warn+OK
        rep.error("smoke: PowerShell не найден — smoke-тест пропущен, но успех не объявляется (8.11)")
        return
    try:
        import yaml
    except ImportError:
        rep.error("smoke: требуется PyYAML: python -m pip install -r requirements-dev.txt")
        return
    path_test = ROOT / "core/scripts/test_permission_paths.py"
    if not path_test.exists():
        rep.error("permission-paths: test_permission_paths.py отсутствует")
    else:
        result = rep.run([sys.executable, str(path_test)], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=360)
        if result.returncode == 0:
            rep.ok("permission-paths: non-Git/Git/nested/worktree/update + sibling isolation: PASS")
        else:
            rep.error(f"permission-paths: exit={result.returncode}: {result.stderr[-2000:]}")
    for tool in ADAPTERS:
        with tempfile.TemporaryDirectory(prefix=f"install_smoke_{tool}_") as td:
            r = rep.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "install" / "install.ps1"), "-Tool", tool, "-Target", td],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600,
            )
            if r.returncode != 0:
                rep.error(f"smoke install -Tool {tool}: exit={r.returncode}; stderr={r.stderr[:500]}")
                continue
            tdp = Path(td)
            issues = []
            if tool in ("kilo", "claude", "openworks"):
                try:
                    from test_frontmatter import check_installed_agents
                    check_installed_agents(ROOT, tdp, tool)
                except (ImportError, AssertionError, ValueError) as exc:
                    issues.append(f"YAML regression: {exc}")
            if tool == "kilo":
                reviewer = tdp / ".kilo" / "agent" / "1c-reviewer.md"
                if not reviewer.exists():
                    issues.append("нет .kilo/agent/1c-reviewer.md")
                else:
                    content = reviewer.read_text(encoding="utf-8-sig", errors="replace")
                    if not _parse_frontmatter(content):
                        issues.append("frontmatter .kilo/agent/1c-reviewer.md пустой/двойной (8.9)")
            elif tool == "claude":
                reviewer = tdp / ".claude" / "agents" / "1c-reviewer.md"
                if not reviewer.exists():
                    issues.append("нет .claude/agents/1c-reviewer.md")
                else:
                    content = reviewer.read_text(encoding="utf-8-sig", errors="replace")
                    if not _parse_frontmatter(content):
                        issues.append("frontmatter .claude/agents/1c-reviewer.md пустой/двойной (8.9)")
            elif tool == "openworks":
                reviewer = tdp / ".opencode" / "agents" / "1c-reviewer.md"
                if not reviewer.exists():
                    issues.append("нет .opencode/agents/1c-reviewer.md")
                else:
                    content = reviewer.read_text(encoding="utf-8-sig", errors="replace")
                    if not _parse_frontmatter(content):
                        issues.append("frontmatter .opencode/agents/1c-reviewer.md пустой/двойной (8.9)")
                # E: opencode.json — настоящий root config OpenWork/OpenCode (не openworks.json)
                ocj = tdp / "opencode.json"
                if not ocj.exists():
                    issues.append("нет opencode.json (root config OpenWork)")
                else:
                    try:
                        ocj_data = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
                    except Exception as e:
                        issues.append(f"opencode.json не парсится: {e}")
                        ocj_data = {}
                    if "default_agent" in ocj_data:
                        issues.append("opencode.json навязывает default_agent")
                    instr = ocj_data.get("instructions") or []
                    if not instr or not all(str(i).startswith(".opencode/context/") for i in instr):
                        issues.append("opencode.json instructions не указывают на .opencode/context/")
                    mcp_v8std = ((ocj_data.get("mcp") or {}).get("v8std") or {})
                    if mcp_v8std.get("url") != "https://ai.v8std.ru/mcp" or not mcp_v8std.get("enabled"):
                        issues.append("opencode.json без корректной регистрации v8std MCP")
                if (tdp / "openworks.json").exists():
                    issues.append("install создал openworks.json (legacy-имя; активный root config — opencode.json)")
                # E: повторная установка идемпотентна (protected root config не ломает install)
                r2 = rep.run(
                    [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                     str(ROOT / "install" / "install.ps1"), "-Tool", "openworks", "-Target", td],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600,
                )
                if r2.returncode != 0:
                    issues.append(f"повторная установка не идемпотентна (exit={r2.returncode})")
                elif not (tdp / ".opencode" / "agents" / "1c-do.md").exists():
                    issues.append("повторная установка потеряла .opencode/agents/1c-do.md")
                elif not (tdp / "opencode.json").exists():
                    issues.append("повторная установка потеряла opencode.json")
            elif tool == "codex":
                from codex_layout import check_layout
                try:
                    issues.extend(check_layout(tdp))
                except ImportError as exc:
                    issues.append(str(exc))
            if issues:
                rep.error(f"smoke {tool}: " + "; ".join(issues))
            else:
                rep.ok(f"smoke install -Tool {tool}: OK (frontmatter проверен)")


def check_openworks_user_config_protection(rep: Report, skip: bool) -> None:
    """OpenWork protected root config (opencode.json) — safety-семантика installer-а.

    1. install без -Force поверх существующего пользовательского opencode.json —
       конфиг не затирается, backup не создаётся;
    2. install -Force — создаётся backup пользовательского конфига, затем
       устанавливается harness config без default_agent;
    3. update после пользовательской модификации (user-modified) — изменения сохранены.
    """
    if skip:
        rep.warn("openworks-user-config: пропущен (--skip-smoke)")
        return
    install_ps1 = ROOT / "install" / "install.ps1"
    if not IS_SOURCE_REPO or not install_ps1.exists():
        rep.ok("openworks-user-config: пропущен (не source repo / нет install.ps1)")
        return
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        rep.error("openworks-user-config: PowerShell не найден — проверка пропущена, успех не объявляется")
        return
    USER_MARKER = "openworks-user-config-protected-marker"
    user_cfg = {"default_agent": "build", "custom": USER_MARKER}
    with tempfile.TemporaryDirectory(prefix="ow_usercfg_") as td:
        tdp = Path(td)
        ocj = tdp / "opencode.json"
        ocj.write_text(json.dumps(user_cfg, indent=2), encoding="utf-8")

        def _run(*extra):
            return rep.run(
                [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1),
                 "-Tool", "openworks", "-Target", str(tdp), *extra],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=str(ROOT), timeout=600)

        # 1. install без -Force: пользовательский конфиг нетронут
        r = _run()
        try:
            kept = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception:
            kept = {}
        if r.returncode == 0 and kept.get("custom") == USER_MARKER and kept.get("default_agent") == "build":
            rep.ok("openworks-user-config: install без -Force сохраняет пользовательский opencode.json")
        else:
            rep.error(f"openworks-user-config: install без -Force затёр/сломал конфиг (exit={r.returncode})")
        if list(tdp.glob("opencode.json.bak*")):
            rep.error("openworks-user-config: backup создан без -Force (не должно быть)")
        else:
            rep.ok("openworks-user-config: без -Force backup не создаётся (конфиг не тронут)")

        # 2. -Force: backup пользовательского конфига + harness config
        r2 = _run("-Force")
        baks = sorted(tdp.glob("opencode.json.bak*"))
        harness_ok = False
        try:
            new_cfg = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
            expected_cfg = json.loads((ROOT / "adapters/openworks/opencode.json.tpl").read_text(encoding="utf-8-sig"))
            harness_ok = new_cfg == expected_cfg and "default_agent" not in new_cfg
        except Exception:
            harness_ok = False
        backup_ok = False
        if baks:
            try:
                bak = json.loads(baks[0].read_text(encoding="utf-8-sig", errors="replace"))
                backup_ok = bak.get("custom") == USER_MARKER
            except Exception:
                backup_ok = False
        if r2.returncode == 0 and harness_ok and baks and backup_ok:
            rep.ok("openworks-user-config: -Force → backup пользовательского конфига + harness config")
        else:
            rep.error(f"openworks-user-config: -Force некорректен "
                      f"(exit={r2.returncode}, harness={harness_ok}, backup={backup_ok}, baks={len(baks)})")

        # 3. update после пользовательской модификации — изменения сохранены
        try:
            cur = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception:
            cur = {}
        cur["user_tweak"] = "keep-me"
        cur["default_agent"] = "plan"
        ocj.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        r3 = _run("-Mode", "update")
        try:
            after = json.loads(ocj.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception:
            after = {}
        if r3.returncode == 0 and after == cur:
            rep.ok("openworks-user-config: update сохраняет user-modified opencode.json")
        else:
            rep.error(f"openworks-user-config: update затёр user-modified конфиг (exit={r3.returncode})")


    # A pre-existing JSONC config is a user-owned file too. New opencode.json
    # must not override its startup-agent choice, regardless of merge order.
    for choice in ("build", "plan", "my-agent"):
        with tempfile.TemporaryDirectory(prefix="ow_jsonc_choice_") as td:
            target = Path(td)
            jsonc = target / "opencode.jsonc"
            saved = ('// User startup agent\n{ "default_agent": ' + json.dumps(choice) + ', }\n').encode("utf-8")
            jsonc.write_bytes(saved)
            for mode in ("install", "update"):
                result = rep.run(
                    [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1),
                     "-Tool", "openworks", "-Target", str(target), "-Mode", mode],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
                generated = target / "opencode.json"
                try:
                    config = json.loads(generated.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    config = {"default_agent": "INVALID"}
                if result.returncode == 0 and jsonc.read_bytes() == saved and "default_agent" not in config:
                    rep.ok(f"openworks-user-config: {mode} сохраняет JSONC default_agent={choice}")
                else:
                    rep.error(f"openworks-user-config: {mode} изменил JSONC выбор {choice} (exit={result.returncode})")


def _parse_frontmatter(content: str) -> dict:
    """Parse actual YAML; malformed/empty/non-mapping frontmatter is rejected."""
    import yaml

    lines = content.lstrip('\ufeff').splitlines()
    if not lines or lines[0] != "---":
        return {}
    try:
        close = lines.index("---", 1)
        data = yaml.safe_load("\n".join(lines[1:close]))
    except (ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def check_rules_directory(rep: Report) -> None:
    """Проверка: core/rules/ существует и содержит ожидаемые файлы."""
    if IS_SOURCE_REPO:
        rules_dir = ROOT / "core" / "rules"
    else:
        # Установленная раскладка: ищем rules/ в context dirs
        rules_dir = None
        for d in [".kilo/context/rules", ".claude/context/rules", ".opencode/context/rules", "context/rules"]:
            rp = ROOT / d
            if rp.is_dir():
                rules_dir = rp
                break
    if rules_dir is None or not rules_dir.is_dir():
        rep.error("rules: каталог rules/ не найден (core/rules/ или {{CONTEXT_DIR}}/rules/)")
        return
    for rule in EXPECTED_RULES:
        rp = rules_dir / rule
        if rp.exists() and rp.stat().st_size > 0:
            rep.ok(f"rules: {rule}")
        else:
            rep.error(f"rules: отсутствует/пуст: {rule}")


def check_agent_trigger_tables(rep: Report) -> None:
    """Проверка: тела агентов (кроме 1c-tools) содержат секцию 'On-demand правила'."""
    if IS_SOURCE_REPO:
        agents_dir = ROOT / "core" / "agents"
    else:
        agents_dir = None
        for d in [".kilo/agent", ".claude/agents", ".opencode/agents", "agents"]:
            ap = ROOT / d
            if ap.is_dir():
                agents_dir = ap
                break
    if agents_dir is None or not agents_dir.is_dir():
        return
    for agent in EXPECTED_AGENTS:
        p = agents_dir / f"{agent}.md"
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if agent == "1c-tools":
            if "On-demand правила" in text:
                rep.warn(f"trigger-table: {agent} содержит on-demand секцию (ожидалось отсутствие)")
            else:
                rep.ok(f"trigger-table: {agent} без on-demand (корректно)")
        else:
            if "On-demand правила" in text:
                rep.ok(f"trigger-table: {agent} имеет секцию on-demand")
            else:
                rep.error(f"trigger-table: {agent} не имеет секции 'On-demand правила'")


def check_triage(rep: Report) -> None:
    """Проверка: triage.md существует и содержит ключевые слова; 1c-do routing содержит triage-уровни."""
    triage_found = False
    for d in ["core/rules", ".kilo/context/rules", ".claude/context/rules", ".opencode/context/rules", "context/rules"]:
        tp = ROOT / d / "triage.md"
        if tp.exists():
            triage_found = True
            text = tp.read_text(encoding="utf-8", errors="replace")
            for kw in ["quick-fix", "promotion", "QUICKFIX_MAX_LINES", "docs-fix"]:
                if kw not in text:
                    rep.error(f"triage: triage.md не содержит '{kw}'")
            else:
                rep.ok("triage: triage.md содержит ключевые слова")
            break
    if not triage_found:
        rep.error("triage: triage.md не найден")
    # 1c-do routing table
    do_path = None
    for d in ["core/agents", ".kilo/agent", ".claude/agents", ".opencode/agents", "agents"]:
        dp = ROOT / d / "1c-do.md"
        if dp.exists():
            do_path = dp
            break
    if do_path:
        text = do_path.read_text(encoding="utf-8", errors="replace")
        for kw in ["docs-fix", "quick-fix"]:
            if kw in text:
                rep.ok(f"triage: 1c-do.md содержит '{kw}'")
            else:
                rep.error(f"triage: 1c-do.md не содержит '{kw}'")


def check_dev_env(rep: Report) -> None:
    """Проверка: .dev.env.example (source) или .dev.env (installed) существует."""
    if IS_SOURCE_REPO:
        env_ex = ROOT / "core" / "context" / ".dev.env.example"
        if env_ex.exists() and env_ex.stat().st_size > 0:
            rep.ok("dev-env: core/context/.dev.env.example существует")
            text = env_ex.read_text(encoding="utf-8", errors="replace")
            for kw in ["PREFIX=", "COMPANY=", "PLATFORM_VERSION=", "PLATFORM_PATH=", "QUICKFIX_MAX_LINES="]:
                if kw in text:
                    rep.ok(f"dev-env: .dev.env.example содержит '{kw}'")
                else:
                    rep.error(f"dev-env: .dev.env.example не содержит '{kw}'")
        else:
            rep.error("dev-env: core/context/.dev.env.example отсутствует/пуст")
    else:
        env_path = ROOT / ".dev.env"
        if env_path.exists():
            rep.ok("dev-env: .dev.env найден (установленная раскладка)")
        else:
            rep.warn("dev-env: .dev.env не найден (создаётся install.ps1)")


def check_manifest(rep: Report) -> None:
    """Проверка: .ai-rules.json (если существует) имеет корректную структуру."""
    manifest_path = ROOT / ".ai-rules.json"
    if not manifest_path.exists():
        rep.ok("manifest: .ai-rules.json не найден (создаётся install.ps1 — норма для source repo)")
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig", errors="replace"))
        if "protocolVersion" not in manifest:
            rep.error("manifest: .ai-rules.json без 'protocolVersion'")
        else:
            rep.ok(f"manifest: protocolVersion={manifest['protocolVersion']}")
        files = manifest.get("files") or []
        if not files:
            rep.warn("manifest: .ai-rules.json с пустым списком files")
        else:
            missing = []
            for f in files:
                fp = f.get("path", "")
                if fp and not (ROOT / fp).exists():
                    missing.append(fp)
            if missing:
                rep.error(f"manifest: файлы из манифеста отсутствуют: {missing[:5]}")
            else:
                rep.ok(f"manifest: {len(files)} файлов, все существуют")
    except Exception as e:
        rep.error(f"manifest: .ai-rules.json не читается: {e}")


def check_license_and_copyright(rep: Report) -> None:
    """Проверка: LICENSE существует и содержит MIT + Kirill Pulyavin."""
    license_path = ROOT / "LICENSE"
    if not license_path.exists():
        rep.error("license: LICENSE не найден")
        return
    text = license_path.read_text(encoding="utf-8", errors="replace")
    if "MIT License" in text:
        rep.ok("license: LICENSE содержит MIT License")
    else:
        rep.error("license: LICENSE не содержит 'MIT License'")
    if "Kirill Pulyavin" in text:
        rep.ok("license: LICENSE содержит Copyright Kirill Pulyavin")
    else:
        rep.error("license: LICENSE не содержит 'Kirill Pulyavin'")


def check_agent_install(rep: Report) -> None:
    """Проверка: AGENT-INSTALL.md существует и содержит протокол + {GITHUB_URL}."""
    ai_path = ROOT / "AGENT-INSTALL.md"
    if not ai_path.exists():
        rep.error("agent-install: AGENT-INSTALL.md не найден")
        return
    text = ai_path.read_text(encoding="utf-8", errors="replace")
    checks = {
        "GITHUB_URL or https": "{GITHUB_URL}" in text or "https://github.com/" in text,
        "протокол установки": "Протокол установки" in text,
        "install.ps1": "install.ps1" in text,
        "doctor.py": "doctor.py" in text,
        "validate.py": "validate.py" in text,
        "Что НЕ делать": "Что НЕ делать" in text,
        "no OpenCode": "OpenCode" not in text or "OpenCode primitives" in text,
        "OpenWork": "OpenWork" in text,
    }
    for label, ok in checks.items():
        if ok:
            rep.ok(f"agent-install: содержит '{label}'")
        else:
            rep.error(f"agent-install: AGENT-INSTALL.md не содержит '{label}'")
    # README agent-first blockquote
    readme = ROOT / "README.md"
    if readme.exists():
        rm = readme.read_text(encoding="utf-8", errors="replace")
        if "Если ты ИИ-агент" in rm or "AGENT-INSTALL.md" in rm:
            rep.ok("agent-install: README содержит ссылку на AGENT-INSTALL.md")
        else:
            rep.error("agent-install: README не содержит ссылку на AGENT-INSTALL.md")


def check_no_update_db(rep: Report) -> None:
    """Проверка: --update-db не должен присутствовать в действующих инструкциях."""
    import re as _re
    scan_dirs = []
    if IS_SOURCE_REPO:
        scan_dirs = [ROOT / "core" / "agents", ROOT / "core" / "rules", ROOT / "core" / "sdd",
                     ROOT / "adapters", ROOT / "docs"]
    else:
        for d in [".kilo/agent", ".kilo/context", ".claude/agents", ".claude/context",
                   ".opencode/agents", ".opencode/context", "agents", "context"]:
            sp = ROOT / d
            if sp.is_dir():
                scan_dirs.append(sp)
    found = []
    for sd in scan_dirs:
        if not sd.is_dir():
            continue
        for f in sd.rglob("*"):
            if not f.is_file() or f.suffix not in (".md", ".py", ".ps1", ".yml"):
                continue
            if f.name == "validate.py":
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            if _re.search(r"--update-db", text):
                found.append(str(f.relative_to(ROOT)))
    if found:
        for item in found[:5]:
            rep.error(f"update-db: '{item}' содержит --update-db")
    else:
        rep.ok("update-db: --update-db отсутствует в действующих инструкциях")


def check_no_old_review_path(rep: Report) -> None:
    """Проверка: specs/<TASK-ID>/review.md не должен использоваться как действующий путь."""
    import re as _re
    scan_dirs = []
    if IS_SOURCE_REPO:
        scan_dirs = [ROOT / "core" / "agents", ROOT / "core" / "rules", ROOT / "core" / "sdd",
                     ROOT / "core" / "context", ROOT / "adapters", ROOT / "docs"]
    else:
        for d in [".kilo/agent", ".kilo/context", ".claude/agents", ".claude/context",
                   ".opencode/agents", ".opencode/context", "agents", "context"]:
            sp = ROOT / d
            if sp.is_dir():
                scan_dirs.append(sp)
    found = []
    for sd in scan_dirs:
        if not sd.is_dir():
            continue
        for f in sd.rglob("*"):
            if not f.is_file() or f.suffix not in (".md", ".py", ".yml"):
                continue
            if f.name == "validate.py":
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            matches = _re.findall(r"specs/<TASK-ID>/review\.md", text)
            if matches:
                found.append(str(f.relative_to(ROOT)))
    if found:
        for item in found[:5]:
            rep.error(f"old-review-path: '{item}' использует specs/<TASK-ID>/review.md вместо pilot-control/")
    else:
        rep.ok("old-review-path: specs/<TASK-ID>/review.md не используется в действующих инструкциях")


def check_mock_apply(rep: Report) -> None:
    """Запуск mock apply end-to-end теста."""
    test_path = ROOT / "core" / "scripts" / "test_mock_apply.py" if IS_SOURCE_REPO else ROOT / "scripts" / "test_mock_apply.py"
    if not test_path.exists():
        rep.error("mock-apply: test_mock_apply.py не найден")
        return
    r = rep.run([sys.executable, str(test_path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=360)
    if r.returncode == 0:
        rep.ok("mock-apply: test_mock_apply.py → exit 0")
    else:
        rep.error(f"mock-apply: test_mock_apply.py → exit {r.returncode}")
        # Print last few lines for context
        lines = (r.stdout or "").strip().split("\n")
        for line in lines[-5:]:
            if line.strip():
                rep.error(f"  mock-apply: {line.strip()}")


def check_no_corporate_markers(rep: Report) -> None:
    """P1-11: проверка отсутствия корпоративных маркеров в публичной части core/."""
    import re as _re
    markers = [
        r"демо_",
        r"бит_",
        r"БИТ\.",
        r"БИТ:",
        r"company-standards\.md",
        r"z-ai",
        r"glm-5",
    ]
    scan_dirs = []
    if IS_SOURCE_REPO:
        scan_dirs = [ROOT / "core" / "agents", ROOT / "core" / "context", ROOT / "core" / "sdd",
                     ROOT / "core" / "rules", ROOT / "core" / "scripts"]
    else:
        for d in [".kilo/agent", ".kilo/context", ".claude/agents", ".claude/context",
                   ".opencode/agents", ".opencode/context", "agents", "context", "scripts"]:
            sp = ROOT / d
            if sp.is_dir():
                scan_dirs.append(sp)
    found = []
    for sd in scan_dirs:
        if not sd.is_dir():
            continue
        for f in sd.rglob("*"):
            if not f.is_file() or f.suffix not in (".md", ".py", ".ps1", ".yml", ".json"):
                continue
            # validate.py сам содержит паттерны проверки — исключаем
            if f.name == "validate.py":
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            for pat in markers:
                if _re.search(pat, text):
                    found.append(f"{f.relative_to(ROOT)}: /{pat}/")
    if found:
        for item in found[:10]:
            rep.error(f"corporate-marker: {item}")
        if len(found) > 10:
            rep.error(f"corporate-marker: ... и ещё {len(found) - 10} совпадений")
    else:
        rep.ok("corporate-markers: публичный core не содержит корпоративных маркеров")


def check_project_sources_example(rep: Report) -> None:
    """Проверка examples/project-context.example.md: универсальная схема sources без корпоративных параметров.

    Гарантирует: (1) файл существует; (2) содержит maшиночитаемый yaml-блок sources с типами
    local/metadata/code/platform_help/standards; (3) НЕ содержит корпоративных URL/IP/UUID/credentials —
    только placeholders и env-переменные; (4) MCP sources по умолчанию enabled: false (публичный репо).
    """
    if not IS_SOURCE_REPO:
        return
    ex = ROOT / "examples" / "project-context.example.md"
    if not ex.exists():
        rep.error("project-sources-example: examples/project-context.example.md не найден")
        return
    text = ex.read_text(encoding="utf-8", errors="replace")
    # (2) yaml-блок sources с типами
    import re as _re
    yaml_match = _re.search(r"```yaml\s*\r?\n(.*?)```", text, _re.S)
    if not yaml_match:
        rep.error("project-sources-example: нет maшиночитаемого yaml-блока sources")
        return
    yaml_block = yaml_match.group(1)
    for src_type in ("local", "metadata", "code", "platform_help", "standards"):
        if f"{src_type}:" not in yaml_block:
            rep.error(f"project-sources-example: в yaml-блоке отсутствует тип источника '{src_type}'")
        else:
            rep.ok(f"project-sources-example: тип источника '{src_type}' присутствует")
    # (3) отсутствие корпоративных параметров: реальные URL/IP/UUID/credentials
    # Запрещённые паттерны: http(s):// с конкретным хостом (не placeholder), IP, UUID, password/token/secret
    forbidden_patterns = [
        (r"https?://[a-zA-Z0-9][a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", "конкретный URL (не placeholder/env)"),
        (r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", "IP-адрес"),
        (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "UUID"),
        (r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*['\"]?[^\s${'\"]+", "plaintext credential"),
    ]
    offenders = []
    for pat, label in forbidden_patterns:
        for m in _re.finditer(pat, text):
            offenders.append(f"{label}: ...{m.group(0)[:40]}...")
    if offenders:
        for item in offenders[:5]:
            rep.error(f"project-sources-example: корпоративный параметр в public файле — {item}")
    else:
        rep.ok("project-sources-example: нет корпоративных URL/IP/UUID/credentials (только placeholders/env)")
    # (4) MCP sources enabled: false по умолчанию (публичный репо)
    # Проверяем, что нет mcp-источников с enabled: true
    mcp_enabled_true = _re.findall(r"(metadata|code|platform_help|standards):\s*\r?\n\s*type:\s*mcp\s*\r?\n\s*enabled:\s*true", yaml_block)
    if mcp_enabled_true:
        rep.error(f"project-sources-example: MCP sources включены в public файле ({mcp_enabled_true}) — должны быть enabled: false")
    else:
        rep.ok("project-sources-example: MCP sources disabled в public файле (enabled: false)")
    # Проверка: есть указание на политику project-sources.md
    if "project-sources.md" in text:
        rep.ok("project-sources-example: ссылается на rules/project-sources.md")
    else:
        rep.error("project-sources-example: нет ссылки на rules/project-sources.md (политика приоритета)")


def check_source_policy_consistency(rep: Report) -> None:
    """Regression assertions: конфликтные старые формулировки, противоречащие project-sources.md.

    Проверяет отсутствие конкретных конфликтных фраз (не NLP-анализ — точные маркеры регрессии):
    - analyst: абсолютный запрет MCP при наличии project-sources support;
    - developer: «только local» / абсолютный запрет project MCP;
    - reviewer: «исходники не нужны для сверки» / approved без реализации в MCP-only;
    - INSTRUCTIONS: «единственный источник анализа — local» рядом с project MCP support;
    - BslChecklists: старая фраза «запросы ... на больших объёмах».
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    # Конфликтные фразы (точные подстроки), которые НЕ должны присутствовать
    # после согласования с project-sources.md.
    conflict_checks = [
        # analyst: абсолютный запрет MCP / «только локальные файлы»
        ("core/agents/1c-analyst.md", r"MCP, интернет, `lsp`, `semantic_search` — запрещены",
         "analyst: абсолютный запрет MCP (заменён на разрешение объявленных project MCP)"),
        ("core/agents/1c-analyst.md", r"Выводы только по прочитанным файлам",
         "analyst: абсолютное «только по прочитанным файлам» (заменено на «по подтверждённым данным»)"),
        ("core/agents/1c-analyst.md", r"Не могу подтвердить по текущей локальной конфигурации",
         "analyst: старая фраза unconfirmed (заменена на «по доступным источникам»)"),
        ("core/agents/1c-analyst.md", r"unconfirmed-by-local-config",
         "analyst: старый slug лога unconfirmed-by-local-config"),
        # developer: «работаешь только с локальными» / «сторонние MCP запрещены; разрешён только v8std»
        ("core/agents/1c-developer.md", r"Работаешь только с локальными исходниками",
         "developer: «только локальные» в инвариантах (заменено на source of truth + project MCP)"),
        ("core/agents/1c-developer.md", r"сторонние MCP — запрещены\. Разрешён только MCP `v8std_\*`",
         "developer: абсолютный запрет project MCP (заменён на разрешение объявленных)"),
        # reviewer: «исходники не нужны для сверки»
        ("core/rules/project-sources.md", r"исходники не нужны для сверки",
         "project-sources: «исходники не нужны для сверки» (заменено на no-approved-without-implementation)"),
        # INSTRUCTIONS: «единственный источник анализа — локальные исходники»
        ("core/context/INSTRUCTIONS.md", r"Единственный источник анализа конфигурации — локальные исходники",
         "INSTRUCTIONS: «единственный источник — local» (устранено противоречие с project MCP)"),
        # BslChecklists: старая фраза «запросы на больших объёмах»
        ("core/context/BslChecklists.md", r"запросы на больших объёмах",
         "BslChecklists: старая фраза «запросы на больших объёмах» (заменена на архитектурный выбор)"),
    ]

    for rel_path, pattern, label in conflict_checks:
        fp = ROOT / rel_path
        if not fp.exists():
            rep.error(f"source-policy-consistency: файл не найден — {rel_path}")
            continue
        text = fp.read_text(encoding="utf-8", errors="replace")
        if _re.search(pattern, text):
            rep.error(f"source-policy-consistency: КОНФЛИКТ — {label} (в {rel_path})")
        else:
            rep.ok(f"source-policy-consistency: {rel_path} — конфликтная фраза отсутствует ({label[:50]})")

    # Обязательные маркеры (должны присутствовать — подтверждение новой политики)
    required_markers = [
        ("core/agents/1c-analyst.md", "project-sources.md", "analyst ссылается на project-sources.md"),
        ("core/agents/1c-developer.md", "project-sources.md", "developer ссылается на project-sources.md"),
        ("core/agents/1c-reviewer.md", "project-sources.md", "reviewer ссылается на project-sources.md"),
        ("core/rules/project-sources.md", "не выдавать `approved`", "project-sources: no-approved-without-implementation"),
    ]
    for rel_path, marker, label in required_markers:
        fp = ROOT / rel_path
        if not fp.exists():
            continue
        text = fp.read_text(encoding="utf-8", errors="replace")
        if marker in text:
            rep.ok(f"source-policy-consistency: {label} присутствует")
        else:
            rep.error(f"source-policy-consistency: обязательный маркер отсутствует — {label} (в {rel_path})")


def check_task5_regression(rep: Report) -> None:
    """Regression checks для polishing-итерации (task_5.md).

    Проверяет конкретные утверждения (не NLP):
    1. reviewer нигде не обязан писать review.md (возвращает текст через Task);
    2. canonical путь review — pilot-control/<TASK-ID>/review.md;
    3. 1c-do имеет транспортную роль (сохраняет review.md дословно);
    4. frontmatter descriptions не содержат «только локальными исходниками»;
    5. MCP profile example не содержит ${ENV} переменных;
    6. spec approval workflow содержит draft → user approval → approved_by → timezone-aware approved_at;
    7. MCP-only developer имеет explicit blocked status;
    8. .gitignore содержит per-project context rules;
    9. .gitignore не содержит .openworks/logs/ (устаревший путь);
    10. 1c-do.md содержит шаг 5.5 (human approval flow).
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    # 1. reviewer не пишет review.md — проверяем frontmatter descriptions
    for adapter in ("kilo", "claude", "openworks"):
        for agent in ("1c-reviewer",):
            fp = ROOT / "adapters" / adapter / "frontmatter" / f"{agent}.yml"
            if not fp.exists():
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
            # Ищем "пишет pilot-control" или "пишет review.md" в description
            if _re.search(r"пишет\s+(pilot-control|review\.md)", text):
                rep.error(f"task5-regression: {adapter}/{agent}.yml description говорит «пишет review.md» — должен «возвращает через Task»")
            else:
                rep.ok(f"task5-regression: {adapter}/{agent}.yml — reviewer не пишет review.md")

    # 2. canonical путь review — pilot-control/
    do_md = ROOT / "core" / "agents" / "1c-do.md"
    if do_md.exists():
        text = do_md.read_text(encoding="utf-8", errors="replace")
        if "pilot-control/<TASK-ID>/review.md" in text:
            rep.ok("task5-regression: canonical review path — pilot-control/<TASK-ID>/review.md")
        else:
            rep.error("task5-regression: 1c-do.md не содержит pilot-control/<TASK-ID>/review.md")

    # 3. 1c-do имеет транспортную роль
    if do_md.exists():
        if "транспорт" in text and "review.md" in text:
            rep.ok("task5-regression: 1c-do имеет транспортную роль для review.md")
        else:
            rep.error("task5-regression: 1c-do.md не описывает транспортную роль для review.md")

    # 4. frontmatter descriptions не содержат «только локальными исходниками»
    for adapter in ("kilo", "claude", "openworks"):
        for agent in ("1c-analyst", "1c-developer"):
            fp = ROOT / "adapters" / adapter / "frontmatter" / f"{agent}.yml"
            if not fp.exists():
                continue
            text = fp.read_text(encoding="utf-8", errors="replace")
            if "только с локальными исходниками" in text or "только локальными исходниками" in text:
                rep.error(f"task5-regression: {adapter}/{agent}.yml содержит «только локальными исходниками»")
            else:
                rep.ok(f"task5-regression: {adapter}/{agent}.yml — нет «только локальными исходниками»")

    # 5. MCP profile example не содержит ${ENV}
    ex = ROOT / "examples" / "project-context.example.md"
    if ex.exists():
        text = ex.read_text(encoding="utf-8", errors="replace")
        env_vars = _re.findall(r"\$\{[A-Z_]+\}", text)
        if env_vars:
            rep.error(f"task5-regression: project-context.example.md содержит ${{ENV}} переменные: {env_vars}")
        else:
            rep.ok("task5-regression: project-context.example.md не содержит ${ENV} переменных")

    # 6. spec approval workflow (draft → user approval → approved_by → timezone-aware approved_at)
    if do_md.exists():
        text = do_md.read_text(encoding="utf-8", errors="replace")
        checks = [
            ("Human approval flow", "5.5. **Human approval flow"),
            ("approved_by: user", "approved_by: user"),
            ("timezone", "timezone-aware"),
            ("draft сохраняется", "статус остаётся `draft`"),
        ]
        for label, marker in checks:
            if marker in text:
                rep.ok(f"task5-regression: 1c-do.md содержит «{label}»")
            else:
                rep.error(f"task5-regression: 1c-do.md не содержит «{label}» (marker: {marker[:40]})")

    # 7. MCP-only developer explicit blocked status
    dev_md = ROOT / "core" / "agents" / "1c-developer.md"
    if dev_md.exists():
        text = dev_md.read_text(encoding="utf-8", errors="replace")
        if "blocked: writable local workspace отсутствует" in text:
            rep.ok("task5-regression: developer MCP-only explicit blocked status")
        else:
            rep.error("task5-regression: 1c-developer.md не содержит MCP-only blocked status")

    # 8. .gitignore содержит per-project context rules
    gi = ROOT / ".gitignore"
    if gi.exists():
        text = gi.read_text(encoding="utf-8", errors="replace")
        if ".kilo/context/projects/" in text and ".opencode/context/projects/" in text:
            rep.ok("task5-regression: .gitignore содержит per-project context rules")
        else:
            rep.error("task5-regression: .gitignore не содержит per-project context rules")

    # 9. .gitignore не содержит .openworks/logs/
    if gi.exists():
        if ".openworks/logs/" in text:
            rep.error("task5-regression: .gitignore содержит устаревший .openworks/logs/ (должен быть .opencode/logs/)")
        else:
            rep.ok("task5-regression: .gitignore не содержит .openworks/logs/")

    # 10. no .openworks/ in Python scripts (excluding validate.py self-checks)
    for py_file in (ROOT / "core" / "scripts").glob("*.py"):
        if py_file.name == "validate.py":
            continue  # validate.py contains .openworks/ in self-check patterns
        text = py_file.read_text(encoding="utf-8", errors="replace")
        if ".openworks/" in text:
            rep.error(f"task5-regression: {py_file.name} содержит устаревший .openworks/ путь")


def check_mcp_permissions_flat(rep: Report) -> None:
    """Проверка: MCP permissions как flat keys под permission: (Kilo runtime model).

    Kilo docs: MCP tool permissions are flat keys like {server}_{tool} with glob patterns,
    NOT a nested mcp: category. Last match wins.

    Agent access:
    - analyst: metadata_*, code_*, platform_help_*, v8std_*, standards_*
    - developer: code_*, platform_help_*, v8std_*, standards_*
    - reviewer: metadata_*, code_*, platform_help_*, v8std_*, standards_*
    - do/tools/applier: NO project MCP patterns (implicit deny/default)
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    fm_dir = ROOT / "adapters" / "kilo" / "frontmatter"
    if not fm_dir.is_dir():
        return

    # Expected MCP aliases per agent
    mcp_expected = {
        "1c-analyst": {"metadata_*", "code_*", "platform_help_*", "v8std_*", "standards_*"},
        "1c-developer": {"code_*", "platform_help_*", "v8std_*", "standards_*"},
        "1c-reviewer": {"metadata_*", "code_*", "platform_help_*", "v8std_*", "standards_*"},
    }
    no_mcp_agents = {"1c-do", "1c-tools", "1c-applier", "1c-git-reviewer", "1c-repository"}

    for agent in EXPECTED_AGENTS:
        yml = fm_dir / f"{agent}.yml"
        if not yml.exists():
            continue
        text = yml.read_text(encoding="utf-8", errors="replace")

        # 1. deprecated mcp: nested key should NOT exist
        if _re.search(r'^\s*mcp:\s*$', text, _re.M):
            rep.error(f"mcp-perm-flat: {agent}.yml содержит deprecated nested mcp: key — должен быть flat keys")
        else:
            rep.ok(f"mcp-perm-flat: {agent}.yml — нет deprecated mcp: key")

        # 2. Check for flat MCP patterns (lines like "metadata_*": allow)
        flat_mcp = set()
        for m in _re.finditer(r'^\s*"([a-z0-9_]+\_\*)":\s*(allow|deny)\s*$', text, _re.M):
            flat_mcp.add(m.group(1))

        if agent in mcp_expected:
            expected = mcp_expected[agent]
            missing = expected - flat_mcp
            extra = flat_mcp - expected
            if not missing and not extra:
                rep.ok(f"mcp-perm-flat: {agent}.yml — все ожидаемые MCP aliases присутствуют ({len(flat_mcp)})")
            else:
                if missing:
                    rep.error(f"mcp-perm-flat: {agent}.yml — отсутствуют MCP aliases: {missing}")
                if extra:
                    rep.error(f"mcp-perm-flat: {agent}.yml — лишние MCP aliases: {extra}")
        elif agent in no_mcp_agents:
            if flat_mcp:
                rep.error(f"mcp-perm-flat: {agent}.yml — не должен иметь MCP aliases, но имеет: {flat_mcp}")
            else:
                rep.ok(f"mcp-perm-flat: {agent}.yml — нет project MCP aliases (correct)")


def check_task6_regression(rep: Report) -> None:
    """Regression checks для corrective-итерации (task_6.md).

    Проверяет конкретные утверждения:
    - Approval: orchestration НЕ требует approved до user approval; explicit user approval step
    - MCP-first: sdd-spec-authoring не содержит абсолютного local-only правила
    - Review: reviewer не пишет review.md; canonical path pilot-control/<TASK-ID>/review.md
    - 1c-do: transport edit разрешён; canonical readback разрешён
    - Permissions: MCP permissions соответствуют flat Kilo format (без nested mcp:)
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    # --- Approval ---
    orch = ROOT / "core" / "rules" / "sdd-orchestration.md"
    if orch.exists():
        text = orch.read_text(encoding="utf-8", errors="replace")
        # orchestration НЕ требует approved до user approval
        if "status: approved`**" in text and "5.5" not in text:
            rep.error("task6-regression: sdd-orchestration требует approved без human approval step")
        else:
            rep.ok("task6-regression: sdd-orchestration имеет human approval step (5.5)")
        # explicit user approval step
        if "question" in text.lower() and "approved_by: user" in text:
            rep.ok("task6-regression: sdd-orchestration содержит question tool + approved_by: user")
        else:
            rep.error("task6-regression: sdd-orchestration не содержит question tool или approved_by: user")

    # --- MCP-first ---
    spec_auth = ROOT / "core" / "rules" / "sdd-spec-authoring.md"
    if spec_auth.exists():
        text = spec_auth.read_text(encoding="utf-8", errors="replace")
        if "сначала локальные индексы" in text and "project-sources.md" not in text:
            rep.error("task6-regression: sdd-spec-authoring содержит абсолютное local-only правило без ссылки на project-sources.md")
        else:
            rep.ok("task6-regression: sdd-spec-authoring ссылается на project-sources.md (MCP-first)")
        if "Выводы — только по прочитанным файлам" in text:
            rep.error("task6-regression: sdd-spec-authoring содержит «только по прочитанным файлам» (absolute local-only)")
        else:
            rep.ok("task6-regression: sdd-spec-authoring не содержит «только по прочитанным файлам»")

    # --- Review path ---
    # specs/<TASK-ID>/ tree should NOT contain review.md
    sdd_readme = ROOT / "core" / "sdd" / "README.md"
    if sdd_readme.exists():
        text = sdd_readme.read_text(encoding="utf-8", errors="replace")
        # Check that review.md is NOT in specs/ tree block
        specs_tree = _re.search(r'specs/\s*\r?\n.*?(?=pilot-control/|\Z)', text, _re.S)
        if specs_tree and "review.md" in specs_tree.group(0):
            rep.error("task6-regression: SDD README specs/ tree содержит review.md (должен быть в pilot-control/)")
        else:
            rep.ok("task6-regression: SDD README specs/ tree не содержит review.md")
        # pilot-control/ tree should contain review.md
        if "pilot-control/" in text and "review.md" in text:
            rep.ok("task6-regression: SDD README содержит pilot-control/<TASK-ID>/review.md")
        else:
            rep.error("task6-regression: SDD README не содержит pilot-control/<TASK-ID>/review.md")

    # --- 1c-do permissions ---
    do_yml = ROOT / "adapters" / "kilo" / "frontmatter" / "1c-do.yml"
    if do_yml.exists():
        text = do_yml.read_text(encoding="utf-8", errors="replace")
        # transport edit allowed
        if '"pilot-control/**/review.md": allow' in text:
            rep.ok("task6-regression: 1c-do has transport edit allow on pilot-control/**/review.md")
        else:
            rep.error("task6-regression: 1c-do missing transport edit allow on pilot-control/**/review.md")
        # canonical readback allowed
        read_block = _re.search(r'read:\s*\r?\n(.*?)(?=\n\s*\w+:|\Z)', text, _re.S)
        if read_block and "pilot-control/**/review.md" in read_block.group(1):
            rep.ok("task6-regression: 1c-do has read allow on pilot-control/**/review.md (readback)")
        else:
            rep.error("task6-regression: 1c-do missing read allow on pilot-control/**/review.md (readback)")
        # question tool allowed
        if "question" in text and ("question: allow" in text or '"question": allow' in text):
            rep.ok("task6-regression: 1c-do has question tool permission")
        else:
            rep.error("task6-regression: 1c-do missing question tool permission")

    # --- Permissions: no deprecated mcp: nested key ---
    for agent in EXPECTED_AGENTS:
        yml = ROOT / "adapters" / "kilo" / "frontmatter" / f"{agent}.yml"
        if not yml.exists():
            continue
        text = yml.read_text(encoding="utf-8", errors="replace")
        if _re.search(r'^\s*mcp:\s*$', text, _re.M):
            rep.error(f"task6-regression: {agent}.yml содержит deprecated nested mcp: key")
        # ok is checked in check_mcp_permissions_flat


def check_task7_regression(rep: Report) -> None:
    """Regression checks для final consistency-итерации (task_7.md).

    Проверяет конкретные stale contradictions:
    1. INSTRUCTIONS.md не содержит «Иные MCP и внешние инструменты — не используются»;
    2. дерево specs/<TASK-ID> в INSTRUCTIONS.md не содержит review.md;
    3. project-sources.md не содержит nested mcp: permission example/policy;
    4. project-context.example.md не утверждает наличие ${ENV}/env substitutions;
    5. canonical review path pilot-control/<TASK-ID>/review.md присутствует в INSTRUCTIONS.md.
    """
    if not IS_SOURCE_REPO:
        return
    import re as _re

    # 1. INSTRUCTIONS.md: no «Иные MCP ... не используются»
    instr = ROOT / "core" / "context" / "INSTRUCTIONS.md"
    if instr.exists():
        text = instr.read_text(encoding="utf-8", errors="replace")
        if "Иные MCP и внешние инструменты — не используются" in text or "Иные MCP и внешние инструменты — не используются" in text:
            rep.error("task7-regression: INSTRUCTIONS.md содержит «Иные MCP ... не используются» (устаревший запрет)")
        else:
            rep.ok("task7-regression: INSTRUCTIONS.md не содержит устаревший запрет project MCP")

    # 2. INSTRUCTIONS.md: specs/<TASK-ID> tree does NOT contain review.md
    if instr.exists():
        # Extract the specs/ tree block
        specs_block = _re.search(r'specs/.*?(?=├──|└──|\Z)', text, _re.S)
        if specs_block and "review.md" in specs_block.group(0):
            rep.error("task7-regression: INSTRUCTIONS.md specs/ tree содержит review.md (должен быть в pilot-control/)")
        else:
            rep.ok("task7-regression: INSTRUCTIONS.md specs/ tree не содержит review.md")

    # 3. project-sources.md: no nested mcp: permission example/policy
    ps = ROOT / "core" / "rules" / "project-sources.md"
    if ps.exists():
        text = ps.read_text(encoding="utf-8", errors="replace")
        # Look for lines like "  mcp:" or "mcp: {" in the Permissions section
        perm_section = _re.search(r'## Permissions.*?(?=## |\Z)', text, _re.S)
        if perm_section:
            perm_text = perm_section.group(0)
            # Check for deprecated nested mcp: key (not as a word in prose, but as a permission key)
            if _re.search(r'^\s*mcp:\s*$', perm_text, _re.M) or "mcp: {" in perm_text or 'mcp: "*": deny' in perm_text:
                rep.error("task7-regression: project-sources.md Permissions содержит deprecated nested mcp: policy")
            else:
                rep.ok("task7-regression: project-sources.md Permissions не содержит nested mcp: policy")
            # Check for flat keys
            if '"metadata_*": allow' in perm_text or '"code_*": allow' in perm_text:
                rep.ok("task7-regression: project-sources.md Permissions содержит flat MCP keys")
            else:
                rep.error("task7-regression: project-sources.md Permissions не содержит flat MCP keys")

    # 4. project-context.example.md: no ${ENV} / env substitution claims
    ex = ROOT / "examples" / "project-context.example.md"
    if ex.exists():
        text = ex.read_text(encoding="utf-8", errors="replace")
        if "placeholders и env-переменные" in text or "${" in text:
            rep.error("task7-regression: project-context.example.md утверждает наличие ${ENV}/env substitutions")
        else:
            rep.ok("task7-regression: project-context.example.md не содержит ${ENV}/env substitution claims")

    # 5. canonical review path present in INSTRUCTIONS.md
    if instr.exists():
        text = instr.read_text(encoding="utf-8", errors="replace")
        if "pilot-control" in text and "review.md" in text:
            rep.ok("task7-regression: INSTRUCTIONS.md содержит canonical review path (pilot-control/<TASK-ID>/review.md)")
        else:
            rep.error("task7-regression: INSTRUCTIONS.md не содержит canonical review path (pilot-control/)")


# ==================== TASK: три режима / capability / baseline / permissions / model ====================


def _parse_permission_blocks(text: str) -> dict:
    """Простой парсер permission-блоков Kilo frontmatter: {block: [(pattern, action), ...]}."""
    import re as _re
    perm_maps: dict[str, list[tuple[str, str]]] = {}
    current_map = None
    for line in text.splitlines():
        stripped = line.strip()
        m = _re.match(r"^(\w+):\s*$", stripped)
        if m and m.group(1) in ("read", "glob", "grep", "list", "edit", "bash", "skill", "task"):
            current_map = m.group(1)
            perm_maps[current_map] = []
            continue
        if current_map:
            m2 = _re.match(r'^"([^"]+)":\s*(allow|deny|ask)$', stripped)
            if m2:
                perm_maps[current_map].append((m2.group(1), m2.group(2)))
    return perm_maps


def check_do_recursive_paths(rep: Report) -> None:
    """Regression (1c-do permissions): recursive specs/log paths (runtime fix в public source).

    Для specs и собственных логов 1c-do должны поддерживаться как relative, так и recursive
    paths (аналогично review): specs/**, **/specs/**, <logs>/**, **/<logs>/** — в картах
    read/glob/grep/list/edit. В Kilo общий deny идёт первым в edit. В OpenWork
    общий deny несовместим с путевыми allow в edit/read. Паттерны для projects/**
    у 1c-do отсутствуют.
    """
    if not IS_SOURCE_REPO:
        return
    for tool, logs_pat in (("kilo", ".kilo/logs/1c-do/**"), ("openworks", ".opencode/logs/1c-do/**")):
        fm = ROOT / "adapters" / tool / "frontmatter" / "1c-do.yml"
        if not fm.exists():
            continue
        text = fm.read_text(encoding="utf-8", errors="replace")
        blocks = _parse_permission_blocks(text)
        required = {
            "read": {"specs/**", "**/specs/**", logs_pat, f"**/{logs_pat}"},
            "glob": {"specs/**", "**/specs/**", logs_pat, f"**/{logs_pat}"},
            "grep": {"specs/**", "**/specs/**", logs_pat, f"**/{logs_pat}"},
            "list": {"specs/**", "**/specs/**", logs_pat, f"**/{logs_pat}"},
            "edit": {"specs/**", "**/specs/**", logs_pat, f"**/{logs_pat}"},
        }
        for block, need in required.items():
            patterns = {p for p, _ in blocks.get(block, [])}
            missing = need - patterns
            if missing:
                rep.error(f"do-recursive-paths: {tool}/1c-do.yml блок {block}: отсутствуют {sorted(missing)}")
            else:
                rep.ok(f"do-recursive-paths: {tool}/1c-do.yml блок {block}: recursive paths присутствуют")
        if tool == "kilo":
            edit_rules = blocks.get("edit", [])
            if edit_rules and edit_rules[0] == ("*", "deny"):
                rep.ok(f"do-recursive-paths: {tool}/1c-do.yml edit: \"*\": deny перед narrow allow")
            else:
                rep.error(f"do-recursive-paths: {tool}/1c-do.yml edit: \"*\": deny должен идти первым")
        else:
            conflicting_blocks = []
            for block in ("edit", "read"):
                rules = blocks.get(block, [])
                if ("*", "deny") in rules and any(
                    pattern != "*" and action == "allow" for pattern, action in rules
                ):
                    conflicting_blocks.append(block)
            if conflicting_blocks:
                rep.error(f"do-recursive-paths: {tool}/1c-do.yml: общий deny и путевые allow в {conflicting_blocks}")
            else:
                rep.ok(f"do-recursive-paths: {tool}/1c-do.yml edit/read без конфликта deny и allow")
        # 1c-do не имеет прав на projects/**
        if '"projects/' in text:
            rep.error(f"do-recursive-paths: {tool}/1c-do.yml содержит паттерн \"projects/...\" (не должно быть)")
        else:
            rep.ok(f"do-recursive-paths: {tool}/1c-do.yml без прав на projects/**")


def check_intent_modes(rep: Report) -> None:
    """Regression (три режима использования): intent-классификация в 1c-do и исполнителях.

    Проверяет точные маркеры (не NLP):
    1. 1c-do.md: секция «Три режима использования (intent)» + три режима;
    2. 1c-do.md: чистый BLOCKED-статус implementation без writable source;
    3. task-brief.md: поле Intent + флаг artifact-only;
    4. 1c-developer.md: artifact-режим read-only (без правок исходников и apply);
    5. 1c-analyst.md: analysis — самостоятельный завершённый результат;
    6. INSTRUCTIONS.md: секция трёх режимов;
    7. developer artifact-режим реализован поведением брифа, а не расширением прав.
    """
    if not IS_SOURCE_REPO:
        return

    do_md = ROOT / "core" / "agents" / "1c-do.md"
    if do_md.exists():
        text = do_md.read_text(encoding="utf-8", errors="replace")
        markers = [
            ("секция intent", "Три режима использования (intent)"),
            ("intent analysis", "ANALYSIS / CONSULTATION"),
            ("intent artifact", "ARTIFACT / CODE ADVICE"),
            ("intent implementation", "IMPLEMENTATION"),
            ("intent в брифе", "intent: artifact"),
            ("artifact-only флаг", "artifact-only: true"),
            ("BLOCKED-статус", "Reason: writable project source is not available"),
            ("BLOCKED-секция", "Implementation без writable source (BLOCKED)"),
            ("продолжение analysis→implementation", "теперь сделай это"),
            ("baseline в 6.6", "DB baseline (для high-risk apply)"),
        ]
        for label, marker in markers:
            if marker in text:
                rep.ok(f"intent-modes: 1c-do.md содержит «{label}»")
            else:
                rep.error(f"intent-modes: 1c-do.md не содержит «{label}» (marker: {marker[:60]})")
    else:
        rep.error("intent-modes: core/agents/1c-do.md не найден")

    brief = ROOT / "core" / "rules" / "task-brief.md"
    if brief.exists():
        text = brief.read_text(encoding="utf-8", errors="replace")
        for label, marker in [
            ("поле Intent", "**Intent**"),
            ("artifact-only", "artifact-only: true"),
            ("artifact read-only", "НЕ редактирует `projects/**/src/**`"),
            ("implementation требует source", "требуется writable локальный source"),
        ]:
            if marker in text:
                rep.ok(f"intent-modes: task-brief.md содержит «{label}»")
            else:
                rep.error(f"intent-modes: task-brief.md не содержит «{label}» (marker: {marker[:60]})")
    else:
        rep.error("intent-modes: core/rules/task-brief.md не найден")

    dev_md = ROOT / "core" / "agents" / "1c-developer.md"
    if dev_md.exists():
        text = dev_md.read_text(encoding="utf-8", errors="replace")
        for label, marker in [
            ("artifact-режим", "Artifact / Code advice режим (read-only)"),
            ("artifact read-only", "НЕ редактировать** `projects/**/src/**`"),
            ("artifact без apply", "НЕ запускать** apply/DB-скиллы"),
            ("отсутствие src — не ошибка", "не ошибка"),
        ]:
            if marker in text:
                rep.ok(f"intent-modes: 1c-developer.md содержит «{label}»")
            else:
                rep.error(f"intent-modes: 1c-developer.md не содержит «{label}» (marker: {marker[:60]})")
    else:
        rep.error("intent-modes: core/agents/1c-developer.md не найден")

    an_md = ROOT / "core" / "agents" / "1c-analyst.md"
    if an_md.exists():
        text = an_md.read_text(encoding="utf-8", errors="replace")
        marker = "Analysis/consultation — самостоятельный завершённый результат"
        if marker in text:
            rep.ok("intent-modes: 1c-analyst.md — analysis как завершённый результат")
        else:
            rep.error("intent-modes: 1c-analyst.md не фиксирует analysis как завершённый результат")

    instr = ROOT / "core" / "context" / "INSTRUCTIONS.md"
    if instr.exists():
        text = instr.read_text(encoding="utf-8", errors="replace")
        for label, marker in [
            ("секция intent", "Три режима использования (intent)"),
            ("capability секция", "Capability model (готовность по уровням)"),
        ]:
            if marker in text:
                rep.ok(f"intent-modes: INSTRUCTIONS.md содержит «{label}»")
            else:
                rep.error(f"intent-modes: INSTRUCTIONS.md не содержит «{label}»")

    # artifact-режим developer — поведенческий (бриф), права frontmatter не расширялись
    for tool in ("kilo", "openworks"):
        dev_yml = ROOT / "adapters" / tool / "frontmatter" / "1c-developer.yml"
        if not dev_yml.exists():
            continue
        text = dev_yml.read_text(encoding="utf-8", errors="replace")
        if "artifact" in text:
            rep.error(f"intent-modes: {tool}/1c-developer.yml упоминает artifact — режим должен быть "
                      "поведенческим (бриф), а не расширением прав")
        else:
            rep.ok(f"intent-modes: {tool}/1c-developer.yml — artifact-режим без расширения прав")


def check_sdd_gate_artifact_exception(rep: Report) -> None:
    """Regression (SDD-gate × artifact): инвариант 1c-do не противоречит artifact-режиму.

    Проверяет точные маркеры (не NLP):
    1. 1c-do.md: инвариант скоупится на implementation («SDD-gate прежде implementation») и
       содержит явное исключение `intent: artifact` (developer без SDD spec, read-only,
       без apply); старая абсолютная формулировка «SDD-gate прежде разработки» отсутствует;
       в «Запретах» — «на implementation» + исключение artifact;
    2. INSTRUCTIONS.md: gate-секция содержит исключение artifact;
    3. README.md / task-brief.md / 1c-developer.md: artifact не требует SDD spec;
    4. implementation нетривиальной правки по-прежнему требует approved spec (маркеры
       approved в 1c-do SDD-шаге, INSTRUCTIONS и developer gate);
    5. docs-fix/quick-fix не сломаны (маркеры triage в 1c-do).
    """
    if not IS_SOURCE_REPO:
        return

    do_md = ROOT / "core" / "agents" / "1c-do.md"
    if not do_md.exists():
        rep.error("sdd-gate-artifact: core/agents/1c-do.md не найден")
        return
    do_text = do_md.read_text(encoding="utf-8", errors="replace")

    # Новая скоупленная формулировка присутствует, старая абсолютная — отсутствует
    if "SDD-gate прежде implementation" in do_text:
        rep.ok("sdd-gate-artifact: инвариант скоуплен на implementation («SDD-gate прежде implementation»)")
    else:
        rep.error("sdd-gate-artifact: 1c-do.md не содержит «SDD-gate прежде implementation»")
    if "SDD-gate прежде разработки" in do_text:
        rep.error("sdd-gate-artifact: 1c-do.md содержит старую абсолютную формулировку «SDD-gate прежде разработки»")
    else:
        rep.ok("sdd-gate-artifact: старая абсолютная формулировка удалена")

    # Явное исключение artifact в инварианте и в Запретах
    if "Явное исключение" in do_text and "без SDD spec" in do_text:
        rep.ok("sdd-gate-artifact: инвариант содержит явное исключение artifact (developer без SDD spec)")
    else:
        rep.error("sdd-gate-artifact: инвариант не содержит исключение artifact «без SDD spec»")
    if "на implementation без непустого" in do_text and "SDD spec не требуется" in do_text:
        rep.ok("sdd-gate-artifact: «Запреты» — gate скоуплен на implementation + исключение artifact")
    else:
        rep.error("sdd-gate-artifact: «Запреты» 1c-do.md не отражают implementation-scope + artifact-исключение")

    # implementation по-прежнему требует approved spec (не ослаблен)
    if "обязательно, `status: approved`" in do_text:
        rep.ok("sdd-gate-artifact: implementation SDD-шаг по-прежнему требует `status: approved`")
    else:
        rep.error("sdd-gate-artifact: 1c-do.md SDD-шаг не требует `status: approved` (gate ослаблен!)")

    # docs-fix / quick-fix не сломаны
    if "docs-fix" in do_text and "quick-fix" in do_text:
        rep.ok("sdd-gate-artifact: docs-fix/quick-fix маршруты на месте (не сломаны)")
    else:
        rep.error("sdd-gate-artifact: 1c-do.md потерял docs-fix/quick-fix маршруты")

    instr = ROOT / "core" / "context" / "INSTRUCTIONS.md"
    if instr.exists():
        t = instr.read_text(encoding="utf-8", errors="replace")
        if "Явное исключение — `intent: artifact`" in t:
            rep.ok("sdd-gate-artifact: INSTRUCTIONS gate-секция содержит исключение artifact")
        else:
            rep.error("sdd-gate-artifact: INSTRUCTIONS gate-секция не содержит исключение artifact")
        if "только `approved`" in t and "не начинает реализацию" in t:
            rep.ok("sdd-gate-artifact: INSTRUCTIONS — implementation по-прежнему только по approved")
        else:
            rep.error("sdd-gate-artifact: INSTRUCTIONS ослабил approved-требование для implementation")

    readme = ROOT / "README.md"
    if readme.exists():
        t = readme.read_text(encoding="utf-8", errors="replace")
        if "read-only артефакт без spec" in t:
            rep.ok("sdd-gate-artifact: README — artifact без spec (read-only)")
        else:
            rep.error("sdd-gate-artifact: README не отражает artifact-без-spec")

    brief = ROOT / "core" / "rules" / "task-brief.md"
    if brief.exists():
        t = brief.read_text(encoding="utf-8", errors="replace")
        if "SDD spec/task-папка не требуются" in t:
            rep.ok("sdd-gate-artifact: task-brief — artifact не требует SDD spec/task-папки")
        else:
            rep.error("sdd-gate-artifact: task-brief не фиксирует «artifact без SDD spec»")

    dev_md = ROOT / "core" / "agents" / "1c-developer.md"
    if dev_md.exists():
        t = dev_md.read_text(encoding="utf-8", errors="replace")
        if "SDD spec/task-папка в этом режиме не требуются" in t:
            rep.ok("sdd-gate-artifact: 1c-developer — artifact-режим без SDD spec")
        else:
            rep.error("sdd-gate-artifact: 1c-developer не фиксирует «artifact без SDD spec»")
        # developer gate остаётся scoped на task-папку (implementation)
        if "Если задача делегирована с task-папкой" in t and "status ≠ approved" in t:
            rep.ok("sdd-gate-artifact: developer gate по-прежнему требует approved для task-папки")
        else:
            rep.error("sdd-gate-artifact: developer gate изменён (не требует approved)")


def check_capability_model(rep: Report) -> None:
    """Regression (capability model): Analysis/Development/Apply-ready в doctor + README;
    отсутствие source/БД — не FAIL (существующие сценарии установки не ломаются)."""
    if not IS_SOURCE_REPO:
        return
    doctor = ROOT / "core" / "scripts" / "doctor.py"
    if not doctor.exists():
        rep.error("capability-model: doctor.py не найден")
        return
    text = doctor.read_text(encoding="utf-8", errors="replace")
    for marker in ("Analysis-ready", "Development-ready", "Apply-ready"):
        if marker in text:
            rep.ok(f"capability-model: doctor.py содержит «{marker}»")
        else:
            rep.error(f"capability-model: doctor.py не содержит «{marker}»")

    readme = ROOT / "README.md"
    if readme.exists():
        rm = readme.read_text(encoding="utf-8", errors="replace")
        for marker in ("Analysis-ready", "Development-ready", "Apply-ready", "Capability model"):
            if marker in rm:
                rep.ok(f"capability-model: README.md содержит «{marker}»")
            else:
                rep.error(f"capability-model: README.md не содержит «{marker}»")
    instr = ROOT / "core" / "context" / "INSTRUCTIONS.md"
    if instr.exists():
        it = instr.read_text(encoding="utf-8", errors="replace")
        if "Analysis-ready" in it and "Apply-ready" in it:
            rep.ok("capability-model: INSTRUCTIONS.md описывает capability model")
        else:
            rep.error("capability-model: INSTRUCTIONS.md не описывает capability model")

    # Behavioral: doctor на source repo (без projects/ и .v8-project.json) — exit 0,
    # Analysis-ready YES, Development/Apply-ready NO (WARN), не FAIL
    r = rep.run([sys.executable, str(doctor)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        rep.ok("capability-model: doctor на source repo → exit 0 (без src/БД — не FAIL)")
    else:
        rep.error(f"capability-model: doctor на source repo → exit {r.returncode} (ожидался 0)")
    for marker, label in (
        ("Analysis-ready: YES", "analysis работает без src/БД"),
        ("Development-ready: NO", "отсутствие source → NO (WARN)"),
        ("Apply-ready: NO", "отсутствие БД → NO (WARN)"),
        ("Local source: NOT CONFIGURED", "явная строка local source (no-source установка легитимна)"),
        ("Database: NOT CONFIGURED", "явная строка database (no-DB установка легитимна)"),
        ("v8std: NOT CONFIGURED", "v8std не настроен → info (опционален, не FAIL)"),
    ):
        if marker in out:
            rep.ok(f"capability-model: doctor выводит «{marker}» ({label})")
        else:
            rep.error(f"capability-model: doctor не выводит «{marker}» ({label})")

    # A configured database still needs a source checkout before apply.
    import doctor as doctor_module

    with tempfile.TemporaryDirectory(prefix="doctor_db_without_source_") as td:
        root = Path(td)
        (root / ".v8-project.json").write_text(
            json.dumps({"databases": [{"id": "test", "environment": "test"}]}), encoding="utf-8",
        )
        diagnostic = doctor_module.Doc()
        doctor_module.doctor(root, diagnostic, no_network=True)
    apply_lines = [line for line in diagnostic.lines if "Apply-ready:" in line]
    if (any("Database: CONFIGURED" in line for line in diagnostic.lines)
            and len(apply_lines) == 1
            and "Apply-ready: NO" in apply_lines[0]
            and "project source" in apply_lines[0]
            and ".v8-project.json" not in apply_lines[0]):
        rep.ok("capability-model: doctor указывает на отсутствие исходников при настроенной БД")
    else:
        rep.error(f"capability-model: doctor неверно объяснил отказ при настроенной БД: {apply_lines}")


def check_baseline_policy(rep: Report) -> None:
    """Regression (repository source of truth / DB baseline policy).

    1. guard: --baseline {unknown,confirmed,stale}; risk — из фактической 03_solution_spec.md:
       low/medium + UNKNOWN → WARN (exit 0, существующий Partial workflow не ломается);
       high + UNKNOWN → FAIL «high-risk apply BLOCKED» (hard gate);
       high + confirmed → проходит baseline gate (exit 0 + OK note);
       stale (любой risk) → FAIL (task apply BLOCKED);
    2. guard/safe_apply/agents/rules/skills содержат политику repository → DB;
    3. db-dump-xml запрещает выгрузку БД поверх projects/**/src/** (нет DB→repo overwrite);
    4. автоматической DB→repo-синхронизации нигде не появилось (нет dump→src инструкций).
    """
    if not IS_SOURCE_REPO:
        return
    g = ROOT / "core" / "scripts" / "applier_guard.py"
    if not g.exists():
        rep.error("baseline: applier_guard.py не найден")
        return
    text = g.read_text(encoding="utf-8", errors="replace")
    for marker in ("--baseline", "DB baseline state: UNKNOWN", "DB baseline state: STALE",
                   "DB baseline state: CONFIRMED", "high-risk apply BLOCKED", "_spec_risk"):
        if marker in text:
            rep.ok(f"baseline: applier_guard.py содержит «{marker}»")
        else:
            rep.error(f"baseline: applier_guard.py не содержит «{marker}»")

    sa = ROOT / "core" / "scripts" / "safe_apply.py"
    if sa.exists():
        t = sa.read_text(encoding="utf-8", errors="replace")
        if "--baseline" in t:
            rep.ok("baseline: safe_apply.py пробрасывает --baseline в guard")
        else:
            rep.error("baseline: safe_apply.py не пробрасывает --baseline в guard")

    # Behavioral guard tests: risk-aware baseline matrix
    def _run_baseline(baseline: str, risk: str = "low") -> tuple:
        with tempfile.TemporaryDirectory(prefix="baseline_guard_") as td:
            tdpath = Path(td)
            specs_dir = tdpath / "specs"
            control_dir = tdpath / "pilot-control"
            proj_dir = tdpath / "projects" / "test" / "src"
            proj_dir.mkdir(parents=True, exist_ok=True)
            (proj_dir / "test.bsl").write_text("// test\n", encoding="utf-8")
            h = _make_spec_file(specs_dir, "TASK-BL", status="approved", risk=risk,
                                approved_by="user", approved_at="2026-01-01T12:00:00+00:00",
                                spec_version="1")
            _make_report_file(specs_dir, "TASK-BL", h, "1")
            _make_review_file(control_dir, "TASK-BL", h, "1", reviewed_by="1c-reviewer")
            _make_backup_file(control_dir, "TASK-BL", "db1", "local", tdpath,
                              created_at=datetime.now(timezone.utc).isoformat())
            cfg = {"environment": "local", "v8path": "C:\\fake",
                   "databases": [{"id": "db1", "type": "file", "path": ".\\base",
                                  "environment": "local",
                                  "username_env": "V8_USER", "password_mode": "none"}]}
            cfg_path = tdpath / "cfg.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            cmd = [sys.executable, str(g), "--config", str(cfg_path),
                   "--specs-dir", str(specs_dir), "--control-dir", str(control_dir),
                   "--project-root", str(tdpath), "--mode", "Partial",
                   "--task", "TASK-BL", "--db", "db1", "--op", "update"]
            if baseline:
                cmd += ["--baseline", baseline]
            r = rep.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=180)
            return r.returncode, (r.stdout or "") + (r.stderr or "")

    # 1. low-risk + baseline unknown (default) → exit 0 + WARN (не FAIL, не CONFIRMED)
    rc, out = _run_baseline("", risk="low")
    if rc == 0 and "DB baseline state: UNKNOWN" in out and "CONFIRMED" not in out \
            and "BLOCKED" not in out:
        rep.ok("baseline: low-risk + unknown → exit 0 + WARN (Partial workflow не ломается)")
    else:
        rep.error(f"baseline: low-risk + unknown некорректен (exit={rc})")

    # 2. medium-risk + baseline unknown → exit 0 + WARN
    rc, out = _run_baseline("", risk="medium")
    if rc == 0 and "DB baseline state: UNKNOWN" in out and "CONFIRMED" not in out \
            and "BLOCKED" not in out:
        rep.ok("baseline: medium-risk + unknown → exit 0 + WARN")
    else:
        rep.error(f"baseline: medium-risk + unknown некорректен (exit={rc})")

    # 3. high-risk + baseline unknown → exit 1 (hard gate)
    rc, out = _run_baseline("", risk="high")
    if rc != 0 and "high-risk apply BLOCKED" in out and "--baseline confirmed" in out:
        rep.ok("baseline: high-risk + unknown → exit 1 (high-risk apply BLOCKED; hard gate)")
    else:
        rep.error(f"baseline: high-risk + unknown НЕ заблокирован технически (exit={rc})")

    # 4. high-risk + baseline confirmed → проходит baseline gate (exit 0)
    rc, out = _run_baseline("confirmed", risk="high")
    if rc == 0 and "DB baseline state: CONFIRMED" in out:
        rep.ok("baseline: high-risk + confirmed → проходит baseline gate (exit 0)")
    else:
        rep.error(f"baseline: high-risk + confirmed некорректен (exit={rc})")

    # 5. high-risk + baseline stale → exit 1 (STALE message)
    rc, out = _run_baseline("stale", risk="high")
    if rc != 0 and "baseline" in out and "STALE" in out:
        rep.ok("baseline: high-risk + stale → exit 1 (task apply BLOCKED)")
    else:
        rep.error(f"baseline: high-risk + stale не заблокирован (exit={rc})")

    # 6. safe_apply не определяет risk сам — только пробрасывает --baseline
    sa_text = sa.read_text(encoding="utf-8", errors="replace") if sa.exists() else ""
    if "risk" not in sa_text.lower() or "--baseline" in sa_text:
        rep.ok("baseline: safe_apply.py не определяет risk (только проброс --baseline)")
    else:
        rep.error("baseline: safe_apply.py самостоятельно определяет risk — не должно")

    # Policy markers: agents / rules / skills
    applier = ROOT / "core" / "agents" / "1c-applier.md"
    if applier.exists():
        t = applier.read_text(encoding="utf-8", errors="replace")
        for label, marker in [
            ("UNKNOWN policy", "DB baseline state: UNKNOWN"),
            ("high-risk hard gate", "high-risk apply BLOCKED"),
            ("stale BLOCKED", "--baseline stale"),
            ("confirmed из подтверждения пользователя", "--baseline confirmed"),
            ("направление repository → БД", "repository → БД"),
        ]:
            if marker in t:
                rep.ok(f"baseline: 1c-applier.md содержит «{label}»")
            else:
                rep.error(f"baseline: 1c-applier.md не содержит «{label}» (marker: {marker[:60]})")

    proc = ROOT / "core" / "rules" / "apply-procedure.md"
    if proc.exists():
        t = proc.read_text(encoding="utf-8", errors="replace")
        if "Repository — source of truth (DB baseline policy)" in t and "baseline sync" in t:
            rep.ok("baseline: apply-procedure.md содержит DB baseline policy")
        else:
            rep.error("baseline: apply-procedure.md не содержит DB baseline policy")

    for skill, marker in (
        ("db-load-xml", "Направление — repository → БД"),
        ("db-load-git", "Направление — repository (Git) → БД"),
        ("db-dump-xml", "НЕ выгружайте БД поверх"),
    ):
        sk = ROOT / "core" / "skills" / skill / "SKILL.md"
        if not sk.exists():
            rep.error(f"baseline: skills/{skill}/SKILL.md не найден")
            continue
        t = sk.read_text(encoding="utf-8", errors="replace")
        if marker in t:
            rep.ok(f"baseline: skills/{skill}/SKILL.md — направление source of truth зафиксировано")
        else:
            rep.error(f"baseline: skills/{skill}/SKILL.md не содержит «{marker}»")

    # Никакой автоматической DB→repo-синхронизации: db-dump-xml не инструктирует
    # выгрузку поверх projects/**/src/**
    dump = ROOT / "core" / "skills" / "db-dump-xml" / "SKILL.md"
    if dump.exists():
        t = dump.read_text(encoding="utf-8", errors="replace")
        if "не должно затирать repository" in t or "Source of truth — repository, не БД" in t:
            rep.ok("baseline: db-dump-xml запрещает DB→repo overwrite (source of truth — repository)")
        else:
            rep.error("baseline: db-dump-xml не запрещает DB→repo overwrite")


def check_no_hardcoded_model(rep: Report) -> None:
    """Regression (provider/model-neutral): public repo не содержит hard-coded GLM-выбор.

    Public 1c_dev — model-neutral: агенты наследуют default/inherited модель инструмента.
    Запрещены упоминания конкретной корпоративной модели (GLM/z-ai/company-...) в adapters/,
    core/agents/, core/context/, install/, docs/, examples/, README, AGENT-INSTALL.
    """
    import re as _re
    if not IS_SOURCE_REPO:
        return
    pattern = _re.compile(r"(glm[-_ ]?5|z-ai)", _re.IGNORECASE)
    scan: list = [ROOT / "adapters", ROOT / "core" / "agents", ROOT / "core" / "context",
                  ROOT / "install", ROOT / "docs", ROOT / "examples",
                  ROOT / "README.md", ROOT / "AGENT-INSTALL.md", ROOT / "CONTRIBUTING.md",
                  ROOT / "NOTICE.md", ROOT / "SECURITY.md"]
    suffixes = (".md", ".yml", ".ps1", ".py", ".tpl", ".toml", ".json", ".example", ".jsonc")
    offenders = []
    for p in scan:
        if not p.exists():
            continue
        targets = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file() and f.suffix in suffixes]
        for f in targets:
            if f.name == "validate.py":
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            m = pattern.search(text)
            if m:
                offenders.append(f"{f.relative_to(ROOT)}: /{m.group(0)}/")
    if offenders:
        for item in offenders[:10]:
            rep.error(f"hardcoded-model: корпоративный model ID в public — {item}")
    else:
        rep.ok("hardcoded-model: public repo не содержит GLM/z-ai model references (model-neutral)")


# ==================== PILOT RELEASE REGRESSION (task_1: 6 разделов) ====================


def check_pilot_release_regression(rep: Report) -> None:
    """Regression checks релизной итерации public harness по результатам пилота.

    Статические инварианты конфигурации/instructions (не NLP, точные маркеры):
    A. Developer: generic self-verification step (implementation + artifact-only), без
       SDD-требования для artifact и без расширения прав;
    B. Routing-first у 1c-do: intent → исполнитель → делегирование → orchestration,
       раннее делегирование analyst для analysis, известный контекст сохранён;
    C. v8std: registration в public tool-конфигах, доступ только нужным агентам,
       офлайн-семантика WARN (DEGRADED), не FAIL (pure v8std_status, без сети);
    D. no-source/no-DB readiness — статические маркеры doctor (behavioral — в
       check_capability_model);
    E. OpenWork default agent: install.ps1 rootConfig=opencode.json (настоящий OpenCode
       project config), tpl opencode.json.tpl не навязывает default_agent
       (smoke/идемпотентность — в check_installer_smoke; protected/Force/update —
       в check_openworks_user_config_protection);
    F. summary/context — не исчерпывающий каталог (см. project-sources.md + analyst).
    """
    if not IS_SOURCE_REPO:
        return

    # --- A. Developer self-verification step ---
    dv = ROOT / "core" / "rules" / "developer-verification.md"
    dv_text = dv.read_text(encoding="utf-8", errors="replace") if dv.exists() else ""
    dv_checks = [
        ("generic-секция", "Self-verification перед выдачей результата"),
        ("применимо к artifact-only", "artifact-only"),
        ("реальные сигнатуры (не память)", "не по памяти"),
        ("обязательные параметры", "Обязательные параметры"),
        ("Экспорт/доступность", "`Экспорт`"),
        ("клиент/сервер", "Клиент/сервер"),
        ("конструкции языка запросов", "языка запросов"),
        ("справочные источники при неуверенности", "Не уверен в API/конструкции"),
        ("не превращать в review-flow", "не разворачивать в отдельный"),
    ]
    for label, marker in dv_checks:
        if marker in dv_text:
            rep.ok(f"pilot-release A: developer-verification.md содержит «{label}»")
        else:
            rep.error(f"pilot-release A: developer-verification.md не содержит «{label}» (marker: {marker[:50]})")

    dev = ROOT / "core" / "agents" / "1c-developer.md"
    dev_text = dev.read_text(encoding="utf-8", errors="replace") if dev.exists() else ""
    for label, marker in [
        ("self-verification в implementation (шаг 10)", "Self-verification перед выдачей результата (generic)"),
        ("self-verification в artifact-режиме", "Self-verification перед выдачей артефакта"),
        ("artifact-режим без SDD не сломан", "SDD spec/task-папка в этом режиме не требуются"),
        ("implementation flow: сверка 3 уровня", "Сверка BSL (3 уровня, project обязателен всегда)"),
        ("implementation flow: bsl-check на месте", "bsl-check.py"),
        ("gate: approved для task-папки не ослаблен", "status ≠ approved"),
    ]:
        if marker in dev_text:
            rep.ok(f"pilot-release A: 1c-developer.md содержит «{label}»")
        else:
            rep.error(f"pilot-release A: 1c-developer.md не содержит «{label}» (marker: {marker[:50]})")

    # A: developer-verification не расширяет права (без DB/apply-инструкций и новых bash-команд)
    if "safe_apply" in dv_text or "db-load" in dv_text:
        rep.error("pilot-release A: developer-verification.md содержит правки-вне-scope (safe_apply/db-load)")
    else:
        rep.ok("pilot-release A: developer-verification.md без расширения прав (safe_apply/db-load отсутствуют)")

    # A: developer не получил лишних MCP-прав — flat aliases ровно code/platform_help/v8std/standards
    # (полная матрица — в check_mcp_permissions_flat; здесь защита от случайного добавления v8std-соседей)
    for tool in ("kilo", "openworks"):
        yml = ROOT / "adapters" / tool / "frontmatter" / "1c-developer.yml"
        if not yml.exists():
            continue
        t = yml.read_text(encoding="utf-8", errors="replace")
        if '"metadata_*"' in t:
            rep.error(f"pilot-release A: {tool}/1c-developer.yml получил metadata_* (лишние права)")
        else:
            rep.ok(f"pilot-release A: {tool}/1c-developer.yml без metadata_* (права не расширены)")

    # --- B. Routing-first у 1c-do ---
    do_md = ROOT / "core" / "agents" / "1c-do.md"
    do_text = do_md.read_text(encoding="utf-8", errors="replace") if do_md.exists() else ""
    for label, marker in [
        ("секция Routing-first", "Routing-first (порядок работы оркестратора)"),
        ("порядок intent → исполнитель → делегирование → orchestration", "затем orchestration"),
        ("analysis: раннее делегирование analyst", "делегирование `1c-analyst`"),
        ("не исследовать домен самостоятельно", "не «знакомится с"),
        ("известный контекст сохранён", "уже известный контекст"),
        ("лишние Task-вызовы не добавляются", "лишние Task-вызовы не добавляются"),
    ]:
        if marker in do_text:
            rep.ok(f"pilot-release B: 1c-do.md содержит «{label}»")
        else:
            rep.error(f"pilot-release B: 1c-do.md не содержит «{label}» (marker: {marker[:50]})")

    # --- C. v8std registration + семантика ---
    for rel in ("adapters/kilo/kilo.json.tpl", "adapters/openworks/opencode.json.tpl"):
        p = ROOT / rel
        if not p.exists():
            rep.error(f"pilot-release C: {rel} не найден")
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception as e:
            rep.error(f"pilot-release C: {rel} не парсится: {e}")
            continue
        v8 = (data.get("mcp") or {}).get("v8std") or {}
        if v8.get("type") == "remote" and v8.get("url") == "https://ai.v8std.ru/mcp" and v8.get("enabled") is True:
            rep.ok(f"pilot-release C: {rel} регистрирует v8std (remote, ai.v8std.ru/mcp, enabled)")
        else:
            rep.error(f"pilot-release C: {rel} без корректной регистрации v8std MCP")

    # C: v8std-прав нет у do/tools/applier (не раздаём MCP всем)
    for agent in ("1c-do", "1c-tools", "1c-applier"):
        for tool in ("kilo", "openworks"):
            yml = ROOT / "adapters" / tool / "frontmatter" / f"{agent}.yml"
            if not yml.exists():
                continue
            t = yml.read_text(encoding="utf-8", errors="replace")
            if "v8std" in t:
                rep.error(f"pilot-release C: {tool}/{agent}.yml упоминает v8std (MCP не для этого агента)")
            else:
                rep.ok(f"pilot-release C: {tool}/{agent}.yml без v8std-доступа")

    # C: офлайн-семантика v8std_status (pure, без сети) — недоступность = WARN, не FAIL
    doctor_path = ROOT / "core" / "scripts" / "doctor.py"
    try:
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("_doctor_mod_pilot", doctor_path)
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        status_cases = [
            (False, "skipped", "info", "not configured → info"),
            (False, "down", "info", "not configured (probe не выполнялся) → info"),
            (True, "ok", "ok", "configured + reachable → OK"),
            (True, "skipped", "ok", "configured + probe skipped → OK"),
            (True, "down", "warn", "configured + unreachable → WARN (DEGRADED)"),
        ]
        for configured, probe, expected, label in status_cases:
            level, msg = _mod.v8std_status(configured, probe)
            if level == expected:
                rep.ok(f"pilot-release C: v8std_status {label}")
            else:
                rep.error(f"pilot-release C: v8std_status {label} → level={level} (ожидался {expected})")
        level, msg = _mod.v8std_status(True, "down")
        if "DEGRADED" in msg and "не FAIL" in msg:
            rep.ok("pilot-release C: unreachable → DEGRADED/WARN, harness остаётся установленным")
        else:
            rep.error("pilot-release C: unreachable-сообщение не фиксирует WARN/не-FAIL семантику")
        # probe — функция с timeout и try/except (внешний сервис не обязателен для установки)
        src = doctor_path.read_text(encoding="utf-8", errors="replace")
        if "--no-network" in src and "urllib" in src:
            rep.ok("pilot-release C: doctor.py поддерживает --no-network и timeout-probe")
        else:
            rep.error("pilot-release C: doctor.py без --no-network/probe (офлайн-режим)")
    except Exception as e:
        rep.error(f"pilot-release C: не удалось импортировать doctor.py для v8std-тестов: {e}")

    # --- D. no-source / no-DB readiness (статические маркеры) ---
    doctor_src = doctor_path.read_text(encoding="utf-8", errors="replace") if doctor_path.exists() else ""
    for label, marker in [
        ("явная строка Local source", "Local source: "),
        ("явная строка Database", "Database: "),
        ("no-source — WARN-семантика capability", "не FAIL: соответствующая capability = NO (WARN)"),
        ("v8std недоступность — WARN (DEGRADED), не FAIL", "harness остаётся установленным (WARN, не FAIL)"),
    ]:
        if marker in doctor_src:
            rep.ok(f"pilot-release D: doctor.py содержит «{label}»")
        else:
            rep.error(f"pilot-release D: doctor.py не содержит «{label}» (marker: {marker[:50]})")

    # --- E. OpenWork default agent (статические; smoke — в check_installer_smoke) ---
    ips = ROOT / "install" / "install.ps1"
    ips_text = ips.read_text(encoding="utf-8", errors="replace") if ips.exists() else ""
    if 'rootConfig="opencode.json"' in ips_text:
        rep.ok("pilot-release E: install.ps1 устанавливает opencode.json (rootConfig)")
    else:
        rep.error("pilot-release E: install.ps1 не устанавливает opencode.json (rootConfig не задан)")
    if 'rootConfig="openworks.json"' in ips_text:
        rep.error("pilot-release E: install.ps1 всё ещё использует openworks.json как rootConfig (legacy-имя)")
    oc_tpl = ROOT / "adapters" / "openworks" / "opencode.json.tpl"
    if oc_tpl.exists():
        rep.ok("pilot-release E: opencode.json.tpl существует (exact template для rootConfig.tpl)")
    else:
        rep.error("pilot-release E: opencode.json.tpl не найден (installer упадёт в fallback 'первый *.tpl')")
    ow_tpl_legacy = ROOT / "adapters" / "openworks" / "openworks.json.tpl"
    if ow_tpl_legacy.exists():
        rep.error("pilot-release E: legacy openworks.json.tpl остался (двусмысленность имён)")
    else:
        rep.ok("pilot-release E: legacy openworks.json.tpl удалён")
    if oc_tpl.exists():
        try:
            ow = json.loads(oc_tpl.read_text(encoding="utf-8-sig", errors="replace"))
            if "default_agent" not in ow:
                rep.ok("pilot-release E: OpenWork сохраняет выбор default_agent пользователя")
            else:
                rep.error("pilot-release E: OpenWork шаблон навязывает default_agent")
        except Exception as e:
            rep.error(f"pilot-release E: opencode.json.tpl не парсится: {e}")
    # kilo.json.tpl тоже остаётся с default agent (не сломан)
    kilo_tpl = ROOT / "adapters" / "kilo" / "kilo.json.tpl"
    if kilo_tpl.exists():
        try:
            kj = json.loads(kilo_tpl.read_text(encoding="utf-8-sig", errors="replace"))
            if kj.get("default_agent") == "1c-do":
                rep.ok("pilot-release E: kilo.json.tpl default_agent = 1c-do (не сломан)")
            else:
                rep.error("pilot-release E: kilo.json.tpl потерял default_agent = 1c-do")
        except Exception as e:
            rep.error(f"pilot-release E: kilo.json.tpl не парсится: {e}")

    # --- F. summary/context — не исчерпывающий каталог ---
    ps = ROOT / "core" / "rules" / "project-sources.md"
    ps_text = ps.read_text(encoding="utf-8", errors="replace") if ps.exists() else ""
    for label, marker in [
        ("секция о неполноте каталога", "не исчерпывающий каталог"),
        ("отсутствие в summary ≠ отсутствие объекта", "не является доказательством отсутствия"),
        ("MCP-поиск до «не найдено»", "для поиска объекта до вывода «не найдено»"),
        ("generic-формулировка источников", "configured project MCP"),
        ("MCP-only analysis без src", "не требуется для MCP-only analysis"),
    ]:
        if marker in ps_text:
            rep.ok(f"pilot-release F: project-sources.md содержит «{label}»")
        else:
            rep.error(f"pilot-release F: project-sources.md не содержит «{label}» (marker: {marker[:50]})")
    an = ROOT / "core" / "agents" / "1c-analyst.md"
    an_text = an.read_text(encoding="utf-8", errors="replace") if an.exists() else ""
    if "не считать, что объекта нет вообще" in an_text and "не исчерпывающий каталог" in an_text:
        rep.ok("pilot-release F: 1c-analyst.md не делает вывод «объекта нет» по отсутствию в summary")
    else:
        rep.error("pilot-release F: 1c-analyst.md не ссылается на принцип неполного каталога")


# ==================== OVERLAY CONTRACT (task_8) ====================

_OVERLAY_TOOL_PATHS = {
    "kilo":      {"ctx": ".kilo/context",     "logs": ".kilo/logs",     "skills": ".kilo/skills",     "agents": ".kilo/agent"},
    "claude":    {"ctx": ".claude/context",   "logs": ".claude/logs",   "skills": ".claude/skills",   "agents": ".claude/agents"},
    "openworks": {"ctx": ".opencode/context", "logs": ".opencode/logs", "skills": ".opencode/skills", "agents": ".opencode/agents"},
    "codex":     {"ctx": "context",           "logs": "logs",           "skills": ".agents/skills",   "agents": "agents"},
}


def _overlay_assert_tool(rep: Report, t1: Path, tool: str, readf, sha256f, mark: str) -> list:
    """Общие post-install assertions для overlay-установки tool (add/override/manifest/protected)."""
    paths = _OVERLAY_TOOL_PATHS[tool]
    ctx, agd = paths["ctx"], paths["agents"]
    issues = []
    # add
    if not (t1 / ctx / "rules" / "example-rule.md").exists():
        issues.append("add rule не установлен")
    elif mark not in readf(t1 / ctx / "rules" / "example-rule.md"):
        issues.append("add rule содержимое не из overlay")
    if not (t1 / ctx / "projects" / "example_project" / "context.md").exists():
        issues.append("add project context не установлен")
    if not (t1 / agd / "example-agent.md").exists():
        issues.append("add agent не установлен")
    # placeholder substitution
    ph = t1 / ctx / "placeholder-test.md"
    if not ph.exists():
        issues.append("placeholder-test.md не установлен")
    elif readf(ph).strip() != f"path={ctx}/x":
        issues.append(f"плейсхолдер {{{{CONTEXT_DIR}}}} не подставлен: {readf(ph)!r}")
    # override
    if mark not in readf(t1 / ctx / "rules" / "sdd-implementation.md"):
        issues.append("override rule не применился (base-копия осталась)")
    if mark not in readf(t1 / agd / "1c-do.md"):
        issues.append("override agent не применился (base-копия осталась)")
    # never-write: LICENSE
    if (t1 / "LICENSE").exists():
        issues.append("LICENSE записан overlay (never-write нарушен)")
    # protected root config: содержимое base (tpl), не overlay.
    # base пишет rootConfig для всех 4 адаптеров (kilo.json, CLAUDE.md, AGENTS.md,
    # opencode.json — OpenWork/OpenCode project config, startup agent chosen by user);
    # overlay override только с -Force
    base_root_config = {"kilo": "kilo.json", "claude": "CLAUDE.md", "codex": "AGENTS.md",
                        "openworks": "opencode.json"}.get(tool)
    if base_root_config:
        tpl = ROOT / "adapters" / tool / f"{base_root_config}.tpl"
        if tpl.exists() and (t1 / base_root_config).exists():
            if readf(t1 / base_root_config) != readf(tpl):
                issues.append(f"protected {base_root_config} заменён overlay без -Force")
    # kilo tool-config add
    if tool == "kilo":
        kjsonc = t1 / ".kilo" / "kilo.jsonc"
        if not kjsonc.exists() or "KJSONC" not in readf(kjsonc):
            issues.append("tool-config .kilo/kilo.jsonc не установлен")
    # manifest
    om_path = t1 / ".install-manifest-overlay.json"
    if not om_path.exists():
        issues.append(".install-manifest-overlay.json не создан")
    else:
        try:
            om = json.loads(readf(om_path))
        except Exception as e:
            issues.append(f"overlay-манифест не парсится: {e}")
            om = {"files": []}
        files = om.get("files") or []
        by_path = {f.get("path"): f for f in files}
        rule_ov_path = f"{ctx}/rules/sdd-implementation.md"
        rule_add_path = f"{ctx}/rules/example-rule.md"
        if rule_ov_path not in by_path or by_path[rule_ov_path].get("operation") != "override":
            issues.append(f"manifest: нет override-записи для {rule_ov_path}")
        elif rule_add_path not in by_path or by_path[rule_add_path].get("operation") != "add":
            issues.append(f"manifest: нет add-записи для {rule_add_path}")
        else:
            h = by_path[rule_ov_path].get("installedHash", "")
            actual = sha256f(t1 / ctx / "rules" / "sdd-implementation.md")
            if str(h).lower() != actual:
                issues.append("manifest: installedHash не совпадает с файлом")
        for f in files:
            if not (t1 / str(f.get("path", ""))).exists():
                issues.append(f"manifest: файл отсутствует: {f.get('path')}")
    return issues


def check_overlay_contract(rep: Report, skip: bool) -> None:
    """Overlay contract (task_8): add/override/update/orphan/traversal/manifest/dry-run.

    Проверяет через реальные запуски install.ps1 во временные каталоги:
      - no-overlay install: .install-manifest-overlay.json отсутствует (поведение
        без OverlayPath не изменилось);
      - add: новый private-файл появляется в target (для всех 4 адаптеров);
      - override: overlay-файл заменяет установленную base-копию;
      - reinstall/update: base обновляется, overlay накладывается снова и выигрывает;
      - orphan cleanup: файлы, исчезнувшие из overlay, удаляются/восстанавливаются;
      - path traversal (junction → absolute target) блокируется (exit != 0);
      - запись в .git блокируется (exit != 0);
      - OverlayPath без каталога блокируется (exit != 0);
      - OverlayDryRun: файлы не записываются, манифест не создаётся;
      - protected/never-write: LICENSE не появляется, корневой конфиг не заменяется;
      - manifest: корректные add/override records с hash;
      - public source install.ps1/core не модифицируется.
    """
    if skip:
        rep.warn("overlay-contract: пропущен (--skip-smoke)")
        return
    install_ps1 = ROOT / "install" / "install.ps1"
    if not IS_SOURCE_REPO or not install_ps1.exists():
        rep.ok("overlay-contract: пропущен (не source repo / нет install.ps1)")
        return
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if not pwsh:
        rep.warn("overlay-contract: PowerShell не найден — проверка пропущена")
        return
    is_win = os.name == "nt"

    def run_install(tool: str, target: Path, extra: list) -> subprocess.CompletedProcess:
        cmd = [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1),
               "-Tool", tool, "-Target", str(target)] + extra
        return rep.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=str(ROOT), timeout=600)

    MARK = "OVERLAY-TEST-MARKER"

    def make_overlay(od: Path, tool: str, extra_git: bool = False) -> None:
        (od / "rules").mkdir(parents=True)
        (od / "rules" / "example-rule.md").write_text(f"# Example rule\n{MARK}-ADD-RULE\n", encoding="utf-8")
        (od / "rules" / "sdd-implementation.md").write_text(f"# Override\n{MARK}-OVERRIDE-RULE\n", encoding="utf-8")
        proj = od / "projects" / "example_project"
        proj.mkdir(parents=True)
        (proj / "context.md").write_text(f"# Project\n{MARK}-ADD-PROJECT\n", encoding="utf-8")
        (od / "agents").mkdir(parents=True)
        (od / "agents" / "example-agent.md").write_text(f"# Example agent\n{MARK}-ADD-AGENT\n", encoding="utf-8")
        (od / "agents" / "1c-do.md").write_text(f"# Override do\n{MARK}-OVERRIDE-AGENT\n", encoding="utf-8")
        (od / "LICENSE").write_text(f"PRIVATE {MARK}\n", encoding="utf-8")
        (od / "context").mkdir(parents=True)
        (od / "context" / "placeholder-test.md").write_text("path={{CONTEXT_DIR}}/x\n", encoding="utf-8")
        prot = {"kilo": "kilo.json", "claude": "CLAUDE.md", "openworks": "opencode.json", "codex": "AGENTS.md"}[tool]
        tool_dir = od / "tool" / tool
        tool_dir.mkdir(parents=True)
        (tool_dir / prot).write_text(f'{{ "marker": "{MARK}-PROTECTED" }}\n', encoding="utf-8")
        if tool == "kilo":
            (tool_dir / ".kilo").mkdir()
            (tool_dir / ".kilo" / "kilo.jsonc").write_text('{ "marker": "KJSONC" }\n', encoding="utf-8")
        if extra_git:
            (tool_dir / ".git").mkdir()
            (tool_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    def readf(p: Path) -> str:
        return p.read_text(encoding="utf-8-sig", errors="replace")

    def sha256f(p: Path) -> str:
        return _hashlib.sha256(p.read_bytes()).hexdigest()

    def base_manifest_hashes(target: Path) -> dict:
        mpath = target / ".ai-rules.json"
        out = {}
        if mpath.exists():
            try:
                data = json.loads(readf(mpath))
                for f in data.get("files") or []:
                    out[f.get("path", "")] = f.get("installedHash", "")
            except Exception:
                pass
        return out

    def overlay_manifest(target: Path) -> dict:
        mpath = target / ".install-manifest-overlay.json"
        if not mpath.exists():
            return {}
        try:
            return json.loads(readf(mpath))
        except Exception as e:
            rep.error(f"overlay-contract: .install-manifest-overlay.json не парсится: {e}")
            return {"_broken": True}

    # Public source не должен измениться
    tracked = [install_ps1,
               ROOT / "core" / "rules" / "sdd-implementation.md",
               ROOT / "core" / "agents" / "1c-do.md"]
    before_hashes = {str(p): sha256f(p) for p in tracked}

    # --- 1. No overlay: манифест overlay не создаётся ---
    with tempfile.TemporaryDirectory(prefix="ov_none_") as td:
        t0 = Path(td) / "t"
        r = run_install("kilo", t0, [])
        if r.returncode != 0:
            rep.error(f"overlay-contract: no-overlay install exit={r.returncode}; stderr={r.stderr[-400:]}")
        else:
            if (t0 / ".install-manifest-overlay.json").exists():
                rep.error("overlay-contract: no-overlay install создал .install-manifest-overlay.json")
            elif not (t0 / ".kilo" / "agent" / "1c-do.md").exists():
                rep.error("overlay-contract: no-overlay install не установил агентов")
            else:
                rep.ok("overlay-contract: no-overlay install — overlay-манифест отсутствует, base установлен")

    # --- 2. Add/Override/manifest: claude/openworks/codex (kilo — отдельный scope ниже) ---
    for tool in [t for t in ADAPTERS if t != "kilo"]:
        with tempfile.TemporaryDirectory(prefix=f"ov_{tool}_") as td:
            tdp = Path(td)
            od = tdp / "overlay"
            make_overlay(od, tool)
            t1 = tdp / "t"
            r = run_install(tool, t1, ["-OverlayPath", str(od)])
            if r.returncode != 0:
                rep.error(f"overlay-contract: {tool} overlay install exit={r.returncode}; stderr={r.stderr[-400:]}")
                continue
            issues = _overlay_assert_tool(rep, t1, tool, readf, sha256f, MARK)
            if issues:
                rep.error(f"overlay-contract: {tool}: " + "; ".join(issues))
            else:
                rep.ok(f"overlay-contract: {tool} add/override/manifest/protected — OK")

    # --- 3/4/5/6. Kilo: install + update + no-overlay guard + orphan cleanup ---
    with tempfile.TemporaryDirectory(prefix="ov_kilo_") as td:
        tdp = Path(td)
        od = tdp / "overlay"
        make_overlay(od, "kilo")
        kilo_target = tdp / "t"
        r = run_install("kilo", kilo_target, ["-OverlayPath", str(od)])
        if r.returncode != 0:
            rep.error(f"overlay-contract: kilo overlay install exit={r.returncode}; stderr={r.stderr[-400:]}")
        else:
            issues = _overlay_assert_tool(rep, kilo_target, "kilo", readf, sha256f, MARK)
            if issues:
                rep.error("overlay-contract: kilo: " + "; ".join(issues))
            else:
                rep.ok("overlay-contract: kilo add/override/manifest/protected — OK")
        # update с тем же overlay: overlay снова выигрывает
        r = run_install("kilo", kilo_target, ["-Mode", "update", "-OverlayPath", str(od)])
        if r.returncode == 0 and MARK in readf(kilo_target / ".kilo" / "context" / "rules" / "sdd-implementation.md"):
            rep.ok("overlay-contract: update — overlay reapply выигрывает (override сохранён)")
        else:
            rep.error(f"overlay-contract: update с overlay: exit={r.returncode}, override не применился")
        # update без OverlayPath при существующем overlay-манифесте — ошибка
        r = run_install("kilo", kilo_target, ["-Mode", "update"])
        if r.returncode != 0:
            rep.ok("overlay-contract: update без -OverlayPath при overlay-манифесте блокируется")
        else:
            rep.error("overlay-contract: update без -OverlayPath при overlay-манифесте НЕ блокируется")
        # orphan cleanup: overlay B содержит только example-rule
        odb = tdp / "overlay-b"
        (odb / "rules").mkdir(parents=True)
        (odb / "rules" / "example-rule.md").write_text(f"# Example rule\n{MARK}-ADD-RULE\n", encoding="utf-8")
        r = run_install("kilo", kilo_target, ["-Mode", "update", "-OverlayPath", str(odb)])
        if r.returncode != 0:
            rep.error(f"overlay-contract: orphan update exit={r.returncode}; stderr={r.stderr[-400:]}")
        else:
            ctx = ".kilo/context"
            issues = []
            if MARK not in readf(kilo_target / ctx / "rules" / "example-rule.md"):
                issues.append("example-rule.md не переприменён из overlay B")
            bm = base_manifest_hashes(kilo_target)
            f_rule = kilo_target / ctx / "rules" / "sdd-implementation.md"
            if MARK in readf(f_rule):
                issues.append("orphan override rule не восстановлен из base")
            elif bm.get(f"{ctx}/rules/sdd-implementation.md", "").lower() != sha256f(f_rule):
                issues.append("orphan override rule hash != base manifest")
            f_agent = kilo_target / ".kilo" / "agent" / "1c-do.md"
            if MARK in readf(f_agent):
                issues.append("orphan override agent не восстановлен из base")
            elif bm.get(".kilo/agent/1c-do.md", "").lower() != sha256f(f_agent):
                issues.append("orphan override agent hash != base manifest")
            for gone in [kilo_target / ctx / "projects" / "example_project" / "context.md",
                         kilo_target / ".kilo" / "agent" / "example-agent.md",
                         kilo_target / ".kilo" / "context" / "placeholder-test.md",
                         kilo_target / ".kilo" / "kilo.jsonc"]:
                if gone.exists():
                    issues.append(f"orphan add не удалён: {gone.name}")
            om = overlay_manifest(kilo_target)
            files = om.get("files") or []
            if len(files) != 1 or (files[0].get("path") != f"{ctx}/rules/example-rule.md"):
                issues.append(f"overlay manifest после orphan update содержит {len(files)} записей (ожидалась 1)")
            if issues:
                rep.error("overlay-contract: orphan cleanup: " + "; ".join(issues))
            else:
                rep.ok("overlay-contract: orphan cleanup — adds удалены, overrides восстановлены из base")

    # --- 6. Dry-run ---
    with tempfile.TemporaryDirectory(prefix="ov_dry_") as td:
        tdp = Path(td)
        od = tdp / "overlay"
        make_overlay(od, "kilo")
        t1 = tdp / "t"
        r = run_install("kilo", t1, ["-OverlayPath", str(od), "-OverlayDryRun"])
        issues = []
        if r.returncode != 0:
            issues.append(f"exit={r.returncode}; stderr={r.stderr[-300:]}")
        if (t1 / ".kilo" / "context" / "rules" / "example-rule.md").exists():
            issues.append("dry-run записал add-файл")
        if (t1 / ".kilo" / "context" / "rules" / "sdd-implementation.md").exists() and MARK in readf(t1 / ".kilo" / "context" / "rules" / "sdd-implementation.md"):
            issues.append("dry-run записал override")
        if (t1 / ".install-manifest-overlay.json").exists():
            issues.append("dry-run записал overlay-манифест")
        if issues:
            rep.error("overlay-contract: dry-run: " + "; ".join(issues))
        else:
            rep.ok("overlay-contract: dry-run — файлы и манифест не записаны")

    # --- 7. Negatives ---
    # 7a. OverlayPath не существует
    with tempfile.TemporaryDirectory(prefix="ov_missing_") as td:
        r = run_install("kilo", Path(td) / "t", ["-OverlayPath", str(Path(td) / "no-such-overlay")])
        if r.returncode != 0:
            rep.ok("overlay-contract: несуществующий OverlayPath блокируется")
        else:
            rep.error("overlay-contract: несуществующий OverlayPath НЕ блокируется")
    # 7b. OverlayDryRun без OverlayPath
    with tempfile.TemporaryDirectory(prefix="ov_drynopath_") as td:
        r = run_install("kilo", Path(td) / "t", ["-OverlayDryRun"])
        if r.returncode != 0:
            rep.ok("overlay-contract: OverlayDryRun без OverlayPath блокируется")
        else:
            rep.error("overlay-contract: OverlayDryRun без OverlayPath НЕ блокируется")
    # 7c. запись в .git
    with tempfile.TemporaryDirectory(prefix="ov_git_") as td:
        tdp = Path(td)
        od = tdp / "overlay"
        make_overlay(od, "kilo", extra_git=True)
        r = run_install("kilo", tdp / "t", ["-OverlayPath", str(od)])
        if r.returncode != 0:
            rep.ok("overlay-contract: запись в .git блокируется (exit != 0)")
        else:
            rep.error("overlay-contract: запись в .git НЕ блокируется")
    # 7d. path traversal через junction/symlink (Windows; junction target — absolute path)
    if is_win:
        with tempfile.TemporaryDirectory(prefix="ov_trav_") as td:
            tdp = Path(td)
            od = tdp / "overlay"
            make_overlay(od, "kilo")
            outside = tdp / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("SECRET", encoding="utf-8")
            junction = od / "agents" / "evil-junction"
            jr = rep.run(
                [pwsh, "-NoProfile", "-Command",
                 f"New-Item -ItemType Junction -Path '{junction}' -Target '{outside}' | Out-Null"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            if jr.returncode != 0:
                rep.warn("overlay-contract: не удалось создать junction — traversal-тест пропущен")
            else:
                r = run_install("kilo", tdp / "t", ["-OverlayPath", str(od)])
                if r.returncode != 0:
                    rep.ok("overlay-contract: path traversal (junction/absolute) блокируется (exit != 0)")
                else:
                    rep.error("overlay-contract: path traversal (junction/absolute) НЕ блокируется")

    # --- 8. Публичный пример examples/overlay применим ---
    ex_overlay = ROOT / "examples" / "overlay"
    if ex_overlay.is_dir():
        with tempfile.TemporaryDirectory(prefix="ov_example_") as td:
            r = run_install("kilo", Path(td) / "t", ["-OverlayPath", str(ex_overlay)])
            if r.returncode == 0:
                rep.ok("overlay-contract: examples/overlay применяется без ошибок")
            else:
                rep.error(f"overlay-contract: examples/overlay падает: exit={r.returncode}; stderr={r.stderr[-300:]}")
    else:
        rep.error("overlay-contract: examples/overlay не найден")

    # --- 9. Public source не изменён ---
    changed = [p for p in tracked if sha256f(p) != before_hashes[str(p)]]
    if changed:
        rep.error("overlay-contract: public source изменён: " + ", ".join(str(c) for c in changed))
    else:
        rep.ok("overlay-contract: public source (install.ps1/core) не модифицировался")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="validate.py", description="Единая локальная проверка агентской схемы 1С Dev.")
    parser.add_argument("--skip-smoke", action="store_true", help="Пропустить smoke-тест установщика")
    parser.add_argument("--skip-suite", action="append", default=[], choices=SKIPPABLE_SUITES,
                        help="Служебно: пропустить тяжёлый набор, уже прогнанный вызывающей проверкой (даёт WARN)")
    parser.add_argument("--timeout-scale", type=parse_timeout_scale, default=os.environ.get(TIMEOUT_SCALE_ENV, "1"),
                        help=f"Множитель таймаутов дочерних проверок (1..10, по умолчанию {TIMEOUT_SCALE_ENV} или 1)")
    return parser.parse_args(argv)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()
    skipped = set(args.skip_suite)

    def suite(name, check):
        if name in skipped:
            rep.warn(f"{name}: пропущен по --skip-suite; результат этого набора здесь не получен")
        else:
            rep.check(check)

    rep = Report(args.timeout_scale)
    print(f"=== validate: ROOT={ROOT} (mode: {'source' if IS_SOURCE_REPO else 'installed'}) ===")
    rep.check(check_python_syntax)
    rep.check(check_required_files)
    rep.check(check_md_links)
    if IS_SOURCE_REPO:
        rep.check(check_install_paths)
        rep.check(check_reviewer_in_adapters)
    rep.check(check_agents)
    rep.check(check_sdd_risk_gates)
    rep.check(check_applier_guards)
    rep.check(check_example_security)
    if IS_SOURCE_REPO:
        rep.check(check_no_opencode_refs)
    # Adversarial tests
    rep.check(check_adversarial_guard)
    if IS_SOURCE_REPO:
        rep.check(check_applier_self_path)
        rep.check(check_kilo_readme_path)
        rep.check(check_do_rights)
        rep.check(check_claude_frontmatter_parse)
    rep.check(check_summaries_line_numbers)
    # Phase 1 checks
    rep.check(check_rules_directory)
    rep.check(check_agent_trigger_tables)
    rep.check(check_triage)
    rep.check(check_dev_env)
    rep.check(check_manifest)
    # Source-only checks (не требуются от установленного проекта)
    if IS_SOURCE_REPO:
        rep.check(check_license_and_copyright)
        rep.check(check_agent_install)
        rep.check(check_no_corporate_markers)
        rep.check(check_project_sources_example)
        rep.check(check_source_policy_consistency)
        rep.check(check_task5_regression)
        rep.check(check_mcp_permissions_flat)
        rep.check(check_task6_regression)
        rep.check(check_task7_regression)
        rep.check(check_do_recursive_paths)
        rep.check(check_intent_modes)
        rep.check(check_sdd_gate_artifact_exception)
        rep.check(check_capability_model)
        rep.check(check_baseline_policy)
        rep.check(check_no_hardcoded_model)
        rep.check(check_pilot_release_regression)
    else:
        rep.ok("license/corporate: пропущено (установленный проект — не требуется)")
    rep.check(check_no_update_db)
    rep.check(check_no_old_review_path)
    rep.check(check_mock_apply)
    rep.check(check_plan_parser)
    rep.check(check_development_preflight)
    rep.check(check_cli_contract)
    rep.check(check_confirmed_regressions)
    rep.check(check_guard_hardening_regressions)
    rep.check(check_v8path_regressions)
    suite("apply-batch", check_apply_batch_regressions)
    suite("update-detached", check_update_detached_regressions)
    suite("continue-run", check_continue_run_regressions)
    rep.check(check_xml_equivalence_regressions)
    suite("confirm-applied", check_confirm_applied_regressions)
    rep.check(check_operator_steps)
    suite("review-binding", check_review_binding_regressions)
    rep.check(check_load_probe_masking)
    rep.check(check_repository_setup_regressions)
    suite("repository", check_repository_regressions)
    rep.check(check_python_runtime_regressions)
    rep.check(check_codex_adapter, args.skip_smoke)
    rep.check(check_kilo_tools_field)
    rep.check(check_kilo_permission_order)
    rep.check(check_scope_hash_permissions)
    rep.check(check_git_reviewer_agent)
    rep.check(check_finding_address_format)
    rep.check(check_git_review_contract)
    rep.check(check_git_repository_regressions)
    rep.check(check_bsl_comment_regression)
    rep.check(check_installer_smoke, args.skip_smoke)
    rep.check(check_openworks_user_config_protection, args.skip_smoke)
    rep.check(check_overlay_contract, args.skip_smoke)

    return rep.print_summary()


if __name__ == "__main__":
    import traceback as _tb
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\nПрервано пользователем.", file=sys.stderr)
        raise SystemExit(130)
    except Exception:
        _tb.print_exc()
        raise SystemExit(1)
