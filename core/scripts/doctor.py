#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
doctor.py — безопасная диагностика локальной установки агентской схемы 1С Dev.

Не подключается к 1С, не изменяет пользовательские данные, не выводит секреты.

Проверяет:
  - версию Python;
  - обязательные каталоги (core/agents, core/skills, core/context, core/scripts, adapters, install);
  - наличие всех агентов (включая 1c-reviewer) в core/agents и в установленной раскладке;
  - согласованность адаптеров (kilo, claude, codex, openworks: frontmatter/шаблоны, 1c-reviewer);
  - доступность skills (счётчик core/skills/*/SKILL.md);
  - корректность ключевых путей (плейсхолдеры {{CONTEXT_DIR}} и др. подставляются установщиком);
  - конфигурацию .v8-project.json без вывода секретов (environment, env-переменные секретов);
  - допустимость environment (local|test|staging — ok; production/отсутствие — блокирует изменяющие операции);
  - SDD-статусы (specs/*/03_solution_spec.md содержат машиночитаемый блок status/risk);
  - готовность локальной установки (наличие скриптов: bsl-check.py, build_summaries.py,
    applier_guard.py, validate.py, doctor.py; наличие PowerShell — опционально);
  - capability model (готовность по уровням):
      Analysis-ready   — агенты + контекст + скрипты (source checkout и БД НЕ требуются);
      Development-ready — Analysis-ready + локальный project source (projects/<src>/src/**);
      Apply-ready      — Development-ready + корректная запись БД в .v8-project.json
                         (допустимый environment + зарегистрированная база) + safety requirements.
      Отсутствие source/БД — не FAIL: соответствующая capability = NO (WARN). Установка без
      projects/ и .v8-project.json легитимна (режим analysis/artifact);
  - внешний standards MCP `v8std` (https://ai.v8std.ru/mcp, публичный сторонний сервис):
      configured + reachable → OK; NOT CONFIGURED → info (опционален);
      configured + временно недоступен → WARN (DEGRADED), harness остаётся установленным.
      Внешний сервис не является частью установки: его недоступность НЕ даёт FAIL и
      не «чинится» автоматически. Сетевая проверка выполняется только если v8std
      сконфигурирован; отключается флагом --no-network.

Запуск:
  python scripts/doctor.py
  python scripts/doctor.py --root <путь к установленной раскладке>  (диагностика целевого каталога)
  python scripts/doctor.py --no-network  (без сетевой проверки v8std)

Exit codes:
  0 — проверка пройдена (или только предупреждения)
  1 — есть ошибки
  2 — ошибка запуска/аргументов
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

# Импорт общего модуля детекции корня
import sys as _sys
_sys.path.insert(0, str(SCRIPT_DIR))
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
    return SCRIPT_DIR.parent.parent


from platform_path import platform_version_warning, read_dev_platform


DEFAULT_ROOT = _find_root(SCRIPT_DIR)

AGENTS = ["1c-do", "1c-analyst", "1c-developer", "1c-reviewer", "1c-applier", "1c-tools", "1c-git-reviewer", "1c-repository"]
ADAPTERS = {
    "kilo": {"agents_dir": ".kilo/agent"},
    "claude": {"agents_dir": ".claude/agents"},
    "openworks": {"agents_dir": ".opencode/agents"},
    "codex": {"agents_dir": "agents"},
}
ALLOWED_ENVS = {"local", "test", "staging"}

V8STD_URL = "https://ai.v8std.ru/mcp"
V8STD_PROBE_TIMEOUT = 5.0
# Root-config файлы, в которых может быть зарегистрирован v8std (mcp-секция).
# opencode.json — настоящий root config OpenWork/OpenCode; openworks.json — legacy-имя
# прошлых установок (остаётся для обратной совместимости, активным config не считается).
V8STD_CONFIG_CANDIDATES = (
    "kilo.json", "kilo.jsonc", "opencode.json", "opencode.jsonc",
    ".kilo/kilo.json", ".kilo/kilo.jsonc",
    ".opencode/opencode.json", ".opencode/opencode.jsonc",
    "openworks.json",
)


def v8std_status(configured: bool, probe: str) -> tuple:
    """Статус внешнего standards MCP v8std. Pure-функция (без сети).

    configured: зарегистрирован ли v8std в root-config (mcp-секция).
    probe: 'ok' | 'down' | 'skipped' (сетевая проверка отключена/не выполнялась).
    Возвращает (level, message): level — 'ok' | 'warn' | 'info'.
    Семантика: внешний сторонний сервис опционален; его недоступность — WARN
    (DEGRADED), никогда FAIL: harness остаётся установленным.
    """
    if not configured:
        return ("info", "v8std: NOT CONFIGURED (опциональный внешний standards MCP; "
                       "регистрируется в root-config инструмента, mcp-секция)")
    if probe == "ok":
        return ("ok", "v8std: OK (configured + reachable)")
    if probe == "skipped":
        return ("ok", "v8std: CONFIGURED (network probe skipped)")
    return ("warn", "v8std: DEGRADED — внешний MCP временно недоступен; "
                    "harness остаётся установленным (WARN, не FAIL)")


def _v8std_configured(root: Path) -> bool:
    """v8std зарегистрирован в root-config (строковый поиск — работает и для jsonc)."""
    for rel in V8STD_CONFIG_CANDIDATES:
        p = root / rel
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if "v8std" in text and "ai.v8std.ru" in text:
            return True
    return False


def _v8std_probe(url: str = V8STD_URL, timeout: float = V8STD_PROBE_TIMEOUT) -> str:
    """Сетевая reachability-проверка v8std. Возвращает 'ok' | 'down'.

    HTTPError (4xx/5xx) трактуется как 'ok': сервер отвечает — сервис жив,
    метод/авторизация не относятся к reachability. Сетевые/timeout-ошибки → 'down'.
    """
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return "ok" if 0 < getattr(resp, "status", 200) < 600 else "down"
    except urllib.error.HTTPError:
        return "ok"
    except Exception:
        return "down"


class Doc:
    def __init__(self):
        self.errors = 0
        self.warns = 0
        self.lines: list[str] = []

    def ok(self, m: str) -> None:
        self.lines.append(f"  [OK]   {m}")

    def warn(self, m: str) -> None:
        self.warns += 1
        self.lines.append(f"  [WARN] {m}")

    def err(self, m: str) -> None:
        self.errors += 1
        self.lines.append(f"  [FAIL] {m}")

    def info(self, m: str) -> None:
        self.lines.append(f"  [..]   {m}")

    def section(self, m: str) -> None:
        self.lines.append(f"\n{m}")


def doctor(root: Path, d: Doc, no_network: bool = False) -> None:
    # --- Python ---
    d.section("Python")
    d.info(f"python {platform.python_version()} ({sys.executable})")
    v = sys.version_info
    if v < (3, 8):
        d.err("требуется Python 3.8+")
    else:
        d.ok("версия Python поддерживается")

    # --- Обязательные каталоги ---
    d.section("Обязательные каталоги")
    for sub in ["core/agents", "core/skills", "core/context", "core/scripts", "adapters", "install"]:
        p = root / sub
        if p.is_dir():
            d.ok(f"{sub}/")
        else:
            # В целевой установке core/ может не быть (раскладка по .kilo/...) — предупреждаем
            d.warn(f"{sub}/ не найден (для исходного репо — ошибка; для целевой установки может быть нормой)")

    # --- Корневые файлы (LICENSE, AGENT-INSTALL.md) ---
    d.section("Корневые файлы")
    for rf in ["LICENSE", "AGENT-INSTALL.md"]:
        p = root / rf
        if p.exists():
            d.ok(f"{rf}")
        elif rf == "LICENSE" and not (root / "core" / "agents").is_dir():
            d.info("LICENSE отсутствует (необязателен в установленном проекте)")
        else:
            # В установленной раскладке может не быть — warn, не err
            d.warn(f"{rf} не найден (создаётся install.ps1 при установке)")

    # Установленная раскладка: ищем агентов по известным путям адаптеров
    d.section("Установленная раскладка (агенты)")
    installed_layout_found = False
    for tool, meta in ADAPTERS.items():
        adir = root / meta["agents_dir"]
        if adir.is_dir():
            installed_layout_found = True
            missing = [a for a in AGENTS if not (adir / f"{a}.md").exists()]
            if missing:
                d.err(f"{tool}: отсутствуют агенты: {', '.join(missing)}")
            else:
                d.ok(f"{tool}: все {len(AGENTS)} агентов (включая 1c-reviewer)")
    # канонический core/agents (исходный репо)
    core_agents = root / "core" / "agents"
    if core_agents.is_dir():
        missing = [a for a in AGENTS if not (core_agents / f"{a}.md").exists()]
        if missing:
            d.err(f"core/agents: отсутствуют: {', '.join(missing)}")
        else:
            d.ok("core/agents: все агенты (включая 1c-reviewer)")
    if not installed_layout_found and not core_agents.is_dir():
        d.err("не найдено ни core/agents, ни установленной раскладки адаптеров")

    # --- Согласованность адаптеров ---
    d.section("Согласованность адаптеров")
    adapters_dir = root / "adapters"
    if adapters_dir.is_dir():
        for tool in ADAPTERS:
            tdir = adapters_dir / tool
            if not tdir.is_dir():
                d.err(f"adapters/{tool}: каталог отсутствует")
                continue
            fm_dir = tdir / "frontmatter"
            if tool == "codex":
                tpl = tdir / "AGENTS.md.tpl"
                if tpl.exists() and "1c-reviewer" in tpl.read_text(encoding="utf-8", errors="replace"):
                    d.ok("codex: AGENTS.md.tpl упоминает 1c-reviewer")
                else:
                    d.err("codex: AGENTS.md.tpl без 1c-reviewer")
            else:
                fm_missing = [a for a in AGENTS
                              if not (fm_dir / f"{a}.yml").exists()]
                if fm_dir.is_dir() and not fm_missing:
                    d.ok(f"{tool}: frontmatter: все {len(AGENTS)} агентов")
                else:
                    d.err(f"{tool}: frontmatter отсутствует: {', '.join(fm_missing)}")
        if (adapters_dir / "opencode").exists():
            d.err("adapters/opencode: устаревший каталог (переименован в openworks)")
        else:
            d.ok("нет устаревшего adapters/opencode")
    else:
        d.info("adapters/ не найден (целевая установка — норма)")

    # --- Skills ---
    d.section("Skills")
    skills = root / "core" / "skills"
    if skills.is_dir():
        n = len([p for p in skills.iterdir() if (p / "SKILL.md").exists()])
        d.ok(f"core/skills: {n} скиллов с SKILL.md")
    else:
        # целевая установка
        for tool, meta in {"kilo": ".kilo/skills", "claude": ".claude/skills", "openworks": ".opencode/skills", "codex": ".agents/skills"}.items():
            sp = root / meta
            if sp.is_dir():
                n = len([p for p in sp.iterdir() if (p / "SKILL.md").exists()])
                d.ok(f"{meta}: {n} скиллов")

    if (root / ".codex/agents").is_dir():
        from codex_layout import check_layout
        try:
            issues = check_layout(root)
        except ImportError as exc:
            d.warn(str(exc))
        else:
            if issues:
                for issue in issues:
                    d.err(issue)
            else:
                d.ok("Codex: 8 native TOML agents and .agents/skills ready")
    elif (root / "agents/1c-do.md").is_file() and (root / "AGENTS.md").is_file():
        d.warn("Codex legacy layout: update with the current -Tool codex installer for native skills/subagents")

    # --- Скрипты ---
    d.section("Скрипты")
    for s in ["bsl-check.py", "build_summaries.py", "applier_guard.py", "safe_apply.py", "validate.py", "doctor.py", "_root.py"]:
        p = SCRIPT_DIR / s
        if p.exists():
            d.ok(f"scripts/{s}")
        else:
            d.err(f"scripts/{s} отсутствует")
    if shutil.which("powershell") or shutil.which("pwsh"):
        d.ok("PowerShell доступен (скиллы .ps1)")
    else:
        d.warn("PowerShell не найден в PATH (скиллы .ps1 не запустятся)")

    # --- .v8-project.json ---
    d.section("Конфигурация .v8-project.json")
    cfg_path = root / ".v8-project.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig", errors="replace"))
            env = str(cfg.get("environment", "")).strip()
            if env in ALLOWED_ENVS:
                d.ok(f"environment = '{env}' (изменяющие операции разрешены guard-ом при прочих условиях)")
            elif env == "production":
                d.err("environment = 'production' — изменяющие операции ЗАБЛОКИРОВАНЫ (всегда)")
            elif not env:
                d.err("environment отсутствует/пуст — изменяющие операции ЗАБЛОКИРОВАНЫ")
            else:
                d.err(f"environment = '{env}' неизвестно — изменяющие операции ЗАБЛОКИРОВАНЫ")
            dbs = cfg.get("databases") or []
            d.info(f"зарегистрировано баз: {len(dbs)} (детали не выводятся — безопасность)")
            for db in dbs:
                if isinstance(db, dict) and ("user" in db or "password" in db):
                    d.err(f"база '{db.get('id', '?')}': plaintext user/password — мигрируйте на username_env/password_env")
        except Exception as e:
            d.err(f".v8-project.json не читается: {e}")
    else:
        d.warn(".v8-project.json не найден (создайте из examples/v8-project.example.json)")

    # --- .dev.env ---
    d.section("Параметры проекта (.dev.env)")
    dev_env_path = root / ".dev.env"
    if dev_env_path.exists():
        try:
            requested_version, platform_path = read_dev_platform(dev_env_path)
            if platform_path:
                if (root / platform_path).exists():
                    d.ok(f"PLATFORM_PATH={platform_path} (1cv8.exe найден)")
                else:
                    d.warn(f"PLATFORM_PATH={platform_path} (1cv8.exe не найден по указанному пути)")
                warning = platform_version_warning(requested_version, platform_path, "PLATFORM_PATH")
                if warning:
                    d.warn(warning)
            else:
                d.info("PLATFORM_PATH пуст — скиллы db-* используют автопоиск")
            d.ok(".dev.env найден")
        except Exception as e:
            d.err(f".dev.env не читается: {e}")
    else:
        # В исходном репо проверяем шаблон
        env_example = root / "core" / "context" / ".dev.env.example"
        if env_example.exists():
            d.ok("core/context/.dev.env.example (шаблон; .dev.env создаётся при установке)")
        else:
            d.warn(".dev.env не найден (создаётся install.ps1 при установке)")

    # --- .ai-rules.json ---
    d.section("Манифест установки (.ai-rules.json)")
    manifest_path = root / ".ai-rules.json"
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig", errors="replace"))
            files = manifest.get("files") or []
            user_mod = sum(1 for f in files if f.get("userModified"))
            d.ok(f".ai-rules.json: {len(files)} файлов, {user_mod} user-modified")
        except Exception as e:
            d.err(f".ai-rules.json не читается: {e}")
    else:
        d.info(".ai-rules.json не найден (создаётся install.ps1 при установке)")

    # --- On-demand правила ---
    d.section("On-demand правила (rules/)")
    rules_dirs = [
        root / "core" / "rules",
        root / ".kilo" / "context" / "rules",
        root / ".claude" / "context" / "rules",
        root / ".opencode" / "context" / "rules",
        root / "context" / "rules",
    ]
    rules_found = False
    for rd in rules_dirs:
        if rd.is_dir():
            rules_found = True
            n = len(list(rd.glob("*.md")))
            d.ok(f"{rd.relative_to(root) if rd.is_relative_to(root) else rd}: {n} правил")
    if not rules_found:
        d.warn("rules/ не найден (core/rules/ в исходном репо или {{CONTEXT_DIR}}/rules/ после установки)")

    # --- SDD ---
    d.section("SDD-статусы (specs/)")
    specs = root / "specs"
    if specs.is_dir():
        task_dirs = [p for p in specs.iterdir() if p.is_dir()]
        if not task_dirs:
            d.info("specs/: задач нет")
        for td in task_dirs:
            spec = td / "03_solution_spec.md"
            if not spec.exists():
                d.warn(f"{td.name}: нет 03_solution_spec.md")
                continue
            text = spec.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"```yaml\s*\r?\n(.*?)```", text, re.S)
            if not m:
                d.warn(f"{td.name}: spec без машиночитаемого yaml-блока (считается неподтверждённой)")
                continue
            status = ""
            risk = ""
            for line in m.group(1).splitlines():
                if line.startswith("status:"):
                    status = line.split(":", 1)[1].strip()
                if line.startswith("risk:"):
                    risk = line.split(":", 1)[1].strip()
            d.info(f"{td.name}: status={status or '?'}, risk={risk or '?'}")
            if status == "approved" and risk == "high":
                rv = td / "review.md"
                if rv.exists() and "verdict: approved" in rv.read_text(encoding="utf-8", errors="replace"):
                    d.ok(f"{td.name}: high-risk подтверждён review verdict approved")
                else:
                    d.warn(f"{td.name}: high-risk без review verdict approved — apply будет заблокирован")
    else:
        d.info("specs/ не найден (задач нет)")

    # --- Capability model (Analysis / Development / Apply) ---
    # Три независимые capability (generic, не привязан к проекту/компании).
    # Отсутствие source/БД — НЕ FAIL: соответствующая capability = NO (WARN),
    # чтобы существующие сценарии установки без этих ресурсов не ломались.
    d.section("Capability model (Analysis / Development / Apply)")

    def _agents_present() -> bool:
        for meta in ADAPTERS.values():
            adir = root / meta["agents_dir"]
            if adir.is_dir() and all((adir / f"{a}.md").exists() for a in AGENTS):
                return True
        ca = root / "core" / "agents"
        return ca.is_dir() and all((ca / f"{a}.md").exists() for a in AGENTS)

    def _context_present() -> bool:
        for cd in ("core/context", ".kilo/context", ".claude/context", ".opencode/context", "context"):
            if (root / cd).is_dir():
                return True
        return False

    def _scripts_present() -> bool:
        required = ["bsl-check.py", "build_summaries.py", "applier_guard.py", "validate.py", "doctor.py", "_root.py"]
        return all((SCRIPT_DIR / s).exists() for s in required)

    def _source_present() -> bool:
        projects = root / "projects"
        if not projects.is_dir():
            return False
        return any(p.is_dir() and (p / "src").is_dir() for p in projects.iterdir())

    def _db_ready() -> bool:
        """Apply-ready precondition: .v8-project.json с допустимым environment и хотя бы одной базой."""
        cfg_p = root / ".v8-project.json"
        if not cfg_p.exists():
            return False
        try:
            c = json.loads(cfg_p.read_text(encoding="utf-8-sig", errors="replace"))
        except Exception:
            return False
        dbs = c.get("databases") or []
        if not isinstance(dbs, list) or not dbs:
            return False
        global_env = str(c.get("environment", "")).strip()
        for db in dbs:
            if not isinstance(db, dict):
                continue
            env = str(db.get("environment", "")).strip() or global_env
            if env in ALLOWED_ENVS:
                return True
        return False

    analysis_ready = _agents_present() and _context_present() and _scripts_present()
    source_present = _source_present()
    db_ready = _db_ready()
    development_ready = analysis_ready and source_present
    apply_ready = development_ready and db_ready

    if analysis_ready:
        d.ok("Analysis-ready: YES (агенты + контекст + скрипты; source checkout и БД не требуются)")
    else:
        d.warn("Analysis-ready: NO — отсутствуют агенты/контекст/скрипты (см. разделы выше)")
    # Явные строки ресурсов (installed без source/БД — легитимная MCP-only analysis-установка)
    d.info(f"Local source: {'CONFIGURED (projects/<источник>/src/)' if source_present else 'NOT CONFIGURED'}")
    d.info(f"Database: {'CONFIGURED (.v8-project.json)' if db_ready else 'NOT CONFIGURED'}")
    if development_ready:
        d.ok("Development-ready: YES (найден локальный project source: projects/<источник>/src/)")
    else:
        d.warn("Development-ready: NO — локальный project source (projects/<источник>/src/) не найден: "
               "analysis/artifact работают, implementation (правка исходников) невозможен")
    if apply_ready:
        d.ok("Apply-ready: YES (.v8-project.json: допустимый environment + зарегистрированная база; "
             "прочие safety requirements проверяет applier_guard.py при apply)")
    elif db_ready:
        if not source_present:
            d.warn("Apply-ready: NO — локальный project source (projects/<источник>/src/) не найден")
        else:
            d.warn("Apply-ready: NO — Development-ready: NO (см. раздел диагностики выше)")
    else:
        d.warn("Apply-ready: NO — нет .v8-project.json с допустимым environment и зарегистрированной базой: "
               "apply заблокирован (analysis/development не затронуты)")

    # --- External MCP: v8std (публичный сторонний standards-сервис) ---
    # Недоступность внешнего сервиса — WARN (DEGRADED), не FAIL; harness остаётся установленным.
    # Сетевая проверка — только если v8std сконфигурирован; --no-network её отключает.
    d.section("External MCP (v8std)")
    configured = _v8std_configured(root)
    probe = "skipped"
    if configured and not no_network:
        probe = _v8std_probe(V8STD_URL, V8STD_PROBE_TIMEOUT)
    level, msg = v8std_status(configured, probe)
    if level == "ok":
        d.ok(msg)
    elif level == "warn":
        d.warn(msg)
    else:
        d.info(msg)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="doctor.py", description="Безопасная диагностика локальной установки 1C Dev (без 1С, без секретов).")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="Корень раскладки (по умолчанию — рядом со скриптом)")
    parser.add_argument("--no-network", action="store_true",
                        help="Не выполнять сетевую проверку внешнего v8std MCP (офлайн-режим)")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    d = Doc()
    print(f"=== doctor: {root} ===")
    doctor(root, d, no_network=args.no_network)
    print("\n".join(d.lines))
    print(f"\n=== Итог: FAIL={d.errors}, WARN={d.warns} ===")
    if d.errors:
        print("РЕЗУЛЬТАТ: ЕСТЬ ОШИБКИ (exit 1)")
        return 1
    print("РЕЗУЛЬТАТ: OK (exit 0)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\nПрервано пользователем.", file=sys.stderr)
        raise SystemExit(130)
    except Exception as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        raise SystemExit(2)
