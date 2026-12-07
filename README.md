# 1C Dev — агентская схема разработки 1С

> **Если ты ИИ-агент** и тебе нужно установить или обновить схему в проекте 1С —
> перейди к [`AGENT-INSTALL.md`](AGENT-INSTALL.md) и следуй протоколу.
> Текущий файл — обзор для разработчика.

Мультиагентная схема для разработки конфигураций 1С:Предприятие 8.3 (BSL + XML-метаданные)
поверх AI-кодинг-ассистентов. Tool-agnostic ядро + адаптеры под конкретный инструмент.

## Поддерживаемые инструменты

| Инструмент | Установка | Режим | Механика |
|---|---|---|---|
| **Kilo** | `install.ps1 -Tool kilo` | Multi-agent | `.kilo/agent`, `.kilo/skills`, `kilo.json` |
| **Claude Code** | `install.ps1 -Tool claude` | Multi-agent | `.claude/agents`, `.claude/skills`, `CLAUDE.md` |
| **OpenWork** | `install.ps1 -Tool openworks` | Multi-agent | `.opencode/agents`, `.opencode/skills`, `opencode.json` (выбор стартового агента сохраняется) |
| **Codex (VS Code / CLI)** | `install.ps1 -Tool codex` | Native subagents + skills | `AGENTS.md`, `.codex/agents/*.toml`, `.agents/skills/` |

## Архитектура

```
                    ┌──────────┐
        запрос ───▶ │  1c-do   │  маршрутизатор + SDD-оркестратор
                    └────┬─────┘
              ┌──────────┼──────────┬─────────────┐
              ▼          ▼          ▼             ▼
        ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐
        │ 1c-      │ │ 1c-      │ │ 1c-      │ │ 1c-tools │
        │ analyst  │ │developer │ │ applier  │ │ summaries│
        └──────────┘ └──────────┘ └──────────┘ └──────────┘
          анализ        код BSL     применение   регенерация
          структуры     + XML       в живую ИБ   индексов
```

- **1c-do** — точка входа: определяет проект, классифицирует запрос, ведёт SDD, делегирует.
- **1c-analyst** — анализ конфигурации по XML/BSL-исходникам (без правки кода).
- **1c-developer** — правка BSL/XML строго по спецификации (gate «нет кода без spec», `status: approved`); в `intent: artifact` — read-only артефакт без spec (без правок исходников, без apply).
- **1c-reviewer** — независимый review (соответствие spec/scope, регрессии, права/RLS, контракты); обязателен для `risk: high` и перед apply.
- **1c-applier** — применение правок в ИБ (db-load-xml → db-update, бэкап dt), только по явному запросу, после preflight `applier_guard.py`; не работает с `production`.
- **1c-tools** — исполнитель утилит (`build_summaries.py`), без самостоятельности.
- **1c-repository** — пилот основной конфигурации: status/history/diff, захват существующих объектов, помещение с public/private политикой комментария и отмена захватов задачи. [Настройка и границы](docs/repository-pilot.md).
- **1c-git-reviewer** — быстрый Git code review по номеру задачи: ревью изменений задачи в `dev` и сравнение `dev`/`prod` (PRESENT/MISSING/PARTIAL/DIFFERENT/UNCERTAIN). Запускается пользователем напрямую, без SDD/пайплайна и тестовой базы; Git — только через read-only wrapper `scripts/git_readonly.py`.

### Spec-Driven Development (SDD)

Нетривиальные правки проходят через спецификацию:

```
00_request → 01_context → 03_solution_spec (GATE, status: approved) → реализация → 05_test_scenarios → 06_change_report → review.md (verdict, для high-risk/перед apply)
```

TASK-ID задаёт папку спецификации. Для комментариев изменений BSL и текстов запросов
используется бизнес-номер задачи: `// ++ #<номер задачи>` / `// -- #<номер задачи>`.
Спецификация содержит машиночитаемый блок `status`/`risk`/`scope_hash`; разработка
допускается только при `status: approved`; для `risk: high` обязателен независимый
review (`1c-reviewer`, `pilot-control/<TASK-ID>/review.md`) перед применением. `1c-applier`
проверяет preflight через `scripts/applier_guard.py`. Шаблоны SDD-артефактов — в
`core/sdd/README.md`.

## Три режима использования (intent)

`1c-do` классифицирует запрос по требуемому результату:

| Режим | Примеры | Требуется | Завершение |
|---|---|---|---|
| **ANALYSIS / CONSULTATION** | «объясни, как работает реквизит», «какие регистры участвуют», «разбери механизм, ничего не менять» | Агенты/контекст (+ MCP при наличии); локальный `src` и БД НЕ обязательны | Ответ пользователю; developer/reviewer/applier принудительно не запускаются |
| **ARTIFACT / CODE ADVICE** | «дай текст запроса 1С», «напиши пример BSL» (пользователь выполнит сам) | Локальный `src` НЕ обязателен; DB apply не нужен | Текст запроса/BSL/алгоритма в ответе; `1c-developer` в этом режиме read-only (`artifact-only`) — без правок исходников и без apply |
| **IMPLEMENTATION** | «исправь», «реализуй»; после анализа — «теперь сделай это» | Writable локальный `projects/<источник>/src/**`; MCP не заменяет Git/source | Полный flow: analysis → spec → явное user approval → developer → reviewer → guard → явный apply |

В intent IMPLEMENTATION при отсутствии writable source flow завершается чистым статусом
`Analysis completed: YES` / `Implementation: BLOCKED` / `Reason: writable project source is
not available`, а не общим сбоем.

## Как провести Code Review

Быстрое ревью существующих Git-изменений — агент **1c-git-reviewer** (выбирается в списке
агентов напрямую, без `1c-do`/SDD/пайплайна и без тестовой базы). Нужно только: локальный
Git-репозиторий проекта с доступом к remote (SSH/HTTPS — уже настроенная авторизация
пользователя). Незакоммиченные изменения в рабочем дереве не трогаются и в review не
попадают; Git-доступ — только read-only через `scripts/git_readonly.py` (fetch обновляет
лишь remote-tracking refs).

Примеры запросов:

- «Проведи ревью задачи 100001» — code review изменений задачи в ветке `dev`
  (по умолчанию); также принимает ссылку на work item.
- «Сравни задачу 100001 между dev и prod» — какие изменения задачи попали в `prod`
  (статусы PRESENT/MISSING/PARTIAL/DIFFERENT/UNCERTAIN).
- «Проверь, полностью ли перенесена задача 100001 в prod» — перенос сверяется по
  содержимому, а не только по SHA: перенос вручную другим коммитом распознаётся.

Перед историей Git reviewer выполняет локальную проверку соответствия клона проекту
задачи через `git_readonly.py resolve`. Даже единственный клон должен совпасть по remote;
соседний проект не используется как fallback. [Настройка списка клонов](docs/git-repository-preflight.md).

Если remote недоступен, ревью выполняется по локальному снимку с явной пометкой об
устаревании. Тестовая база 1С не нужна.

Отчёт Git reviewer начинается с заметного статусного заголовка и проверяемого SHA. Далее — замечания
по важности с полным адресом объекта, путём файла, строками и последствием. Необязательные
рекомендации и ограничения отделены; пустые разделы и длинный пересказ проверок опускаются.
Каждое замечание имеет заголовок, адрес отдельным списком и при необходимости короткий
фрагмент bsl/xml. [Визуальный пример отчёта](docs/git-review-format.md).
Формат опирается на [Google Engineering Practices](https://google.github.io/eng-practices/review/reviewer/comments.html)
и [Conventional Comments](https://conventionalcomments.org/): причина замечания, ясная
важность и различие обязательных исправлений и предложений.

## Capability model (готовность)

Три независимые capability (generic, проверяются `scripts/doctor.py`):

- **Analysis-ready** — агенты + контекст + скрипты (+ MCP-конфигурация при наличии).
  НЕ требует source checkout и БД.
- **Development-ready** — Analysis-ready + локальный project source
  (`projects/<источник>/src/**`). Нет source → `Development-ready: NO` (WARN), не FAIL.
- **Apply-ready** — Development-ready + корректная запись БД в `.v8-project.json`
  (допустимый `environment` + зарегистрированная база) + safety requirements
  (guard/review/approval). Нет БД → `Apply-ready: NO` (WARN), не FAIL.

Установка без `projects/` и `.v8-project.json` легитимна: схема работает в режиме
analysis/artifact.

### Внешний standards MCP `v8std`

`v8std` (https://ai.v8std.ru/mcp) — публичный сторонний источник стандартов 1С; не
корпоративная зависимость. Регистрируется установщиком в tool-конфиге (`kilo.json` /
`opencode.json`, mcp-секция) и доступен только агентам, которым нужны стандарты
(`1c-analyst`, `1c-developer`, `1c-reviewer`). Семантика доступности (`doctor.py`):
configured + reachable → OK; временно недоступен → `v8std: DEGRADED` — WARN, не FAIL:
harness остаётся установленным, агенты работают по fallback (project-стандарт /
`AGENTS.md`-чеклист). Сетевую проверку отключает `python scripts/doctor.py --no-network`.

### Repository vs БД

При development/apply локальный repository — source of truth: направление доставки только
**repository → БД**; автоматическое выгружение состояния БД поверх repository и silent
БД→src reconciliation запрещены. Harness не имеет достоверного способа сверить baseline БД с
repository, поэтому действует explicit UNKNOWN/BLOCK-политика: `DB baseline state: UNKNOWN`
по умолчанию (guard: low/medium → WARN; `risk: high` → FAIL «high-risk apply BLOCKED» — hard
gate, risk из `03_solution_spec.md`); для `risk: high` apply UNKNOWN не считается
подтверждённым — требуется явное подтверждение/выполнение baseline sync repository → БД
пользователем (`--baseline confirmed`); известная stale/несовместимость → apply BLOCKED
(`--baseline stale`). Автоматическая полная загрузка конфигурации без явного действия
пользователя запрещена; Partial task apply — существующий механизм для совместимого baseline.

## Скиллы (79)

| Группа | Скиллы |
|---|---|
| Метаданные | meta-compile, meta-edit, meta-info, meta-validate, meta-remove, meta-decompile |
| Формы | form-compile, form-edit, form-info, form-validate, form-add, form-remove, form-decompile, form-patterns, form-data-types |
| Отчётность | skd-compile, skd-edit, skd-info, skd-validate, skd-decompile |
| Макеты | mxl-compile, mxl-decompile, mxl-info, mxl-validate |
| Роли | role-compile, role-info, role-validate |
| Подсистемы | subsystem-compile, subsystem-edit, subsystem-info, subsystem-validate |
| Конфигурация | cf-init, cf-edit, cf-info, cf-validate |
| Расширения | cfe-init, cfe-borrow, cfe-patch-method, cfe-diff, cfe-validate |
| Внешние обработки | epf-init, epf-build, epf-dump, epf-validate, epf-bsp-init, epf-bsp-add-command |
| Внешние отчёты | erf-init, erf-build, erf-dump, erf-validate |
| Информационные базы | db-create, db-list, db-run, db-update, db-dump-xml, db-dump-cf, db-dump-dt, db-load-xml, db-load-cf, db-load-dt, db-load-git |
| Веб | web-info, web-publish, web-stop, web-test, web-unpublish |
| XDTO | xdto-compile, xdto-decompile, xdto-edit, xdto-info, xdto-validate |
| Интерфейс | interface-edit, interface-validate |
| Прочее | img-grid, help-add, support-edit, template-add, template-remove |

Каждый скилл — `SKILL.md` (инструкция + параметры) + `scripts/*.ps1|py` (исполнение).
Пути к скриптам в `core/skills/` используют плейсхолдер `{{SKILL_DIR}}`, установщик
подставляет путь целевого инструмента.

## Структура репозитория

```
1c-dev/
├── core/                    — канонический источник (tool-agnostic)
│   ├── agents/              — 8 агентов: тела (без frontmatter) — 1c-do/analyst/developer/reviewer/applier/tools/git-reviewer/repository
│   ├── skills/              — 79 скиллов: <name>/{SKILL.md, scripts/}
│   ├── context/             — INSTRUCTIONS.md, BslChecklists.md, standards/, common/, projects/
│   ├── scripts/             — bsl-check.py, build_summaries.py, applier_guard.py, git_readonly.py, validate.py, doctor.py
│   └── sdd/                 — README.md (SDD-шаблоны)
├── adapters/                — per-tool обвязка
│   ├── kilo/                — kilo.json.tpl + frontmatter/*.yml
│   ├── claude/              — CLAUDE.md.tpl + frontmatter/*.yml
│   ├── codex/               — AGENTS.md.tpl + config.toml.example
│   └── openworks/           — opencode.json.tpl + frontmatter/*.yml
├── install/                 — install.ps1 + миграционные скрипты
├── examples/                — v8-project.example.json (безопасный, без секретов)
└── docs/                    — adding-skills.md
```

## Установка через ИИ-агента (рекомендуется)

Откройте проект 1С в вашем ИИ-агенте (Kilo, Claude Code, Codex CLI, Open Works) и отправьте:

> Установи схему 1C Dev из `{GITHUB_URL}` по `AGENT-INSTALL.md`.

Агент клонирует harness, определит инструмент, запустит `install.ps1` (детерминированный
движок), проверит через `doctor.py` + `validate.py` и сообщит следующие шаги.

## Установка через PowerShell (движок / fallback)

Если агент недоступен или нужен детерминированный CI-запуск:

## External overlays

Публичный репозиторий — **base installer**; overlay — опциональный private-слой
поверх базовой установки (project context, corporate rules/standards, skills,
tool-specific config) без форка public core:

```powershell
powershell -File install/install.ps1 -Tool kilo -Target C:\MyProject -OverlayPath C:\MyPrivateRepo\overlay
```

- применяется **после** базовой установки; `overlay > base installed copy`
  (override — явная замена файла, без слияния текста); public source не меняется;
- без `-OverlayPath` поведение установщика идентично установке без overlay;
- path traversal / symlink / `.git` / запись вне target root — блокируются
  ошибкой; `LICENSE`, `.dev.env`, `.v8-project.json`, манифесты не перезаписываются;
- установленный overlay фиксируется в `.install-manifest-overlay.json`
  (path / source / add|override / hash) — переустановка и update детерминированы;
- не копируйте unchanged public-файлы в overlay — только additions и
  intentional overrides;
- `-OverlayDryRun` показывает план без записи.

Структура, security boundaries и update-семантика —
[`docs/corporate-overlay-recommendations.md`](docs/corporate-overlay-recommendations.md);
generic-пример — [`examples/overlay/`](examples/overlay/README.md).

## Быстрый старт

Порядок работы разработчика — [руководство разработчика](docs/developer-guide.md).

1. Клонируйте репозиторий в рабочее пространство проекта 1С.
2. Установите схему под ваш инструмент:
   ```powershell
   powershell -File install/install.ps1 -Tool <kilo|claude|codex|openworks>
   ```
3. Создайте `.v8-project.json` из `examples/v8-project.example.json` (реестр баз; укажите
   `environment`; **НЕ коммитить**). Логин/пароль — через переменные окружения
   (`username_env`/`password_env`), не в файле.
4. Разместите исходники конфигурации в `projects/<источник>/src/` (DumpConfigToFiles).
5. Первичный индекс:
   ```powershell
   python scripts/build_summaries.py --project <имя> --scan --context-dir .kilo/context/projects
   ```
   (замените `.kilo/context/projects` на `.claude/context/projects`/`context/projects`/
   `.opencode/context/projects` для claude/codex/openworks)
6. Проверка окружения: `python scripts/doctor.py`.
7. Локальная валидация: `python scripts/validate.py`.

Для Codex в VS Code/CLI без корпоративного слоя —
[отдельная инструкция](docs/codex-setup.md).

## Требования окружения

- **1С:Предприятие 8.3.27+** (утилита `1cv8`/`ibcmd` в PATH или в реестре баз).
- **PowerShell 5.1+** (скиллы).
- **Python 3.x** (`bsl-check.py`, `build_summaries.py`, `applier_guard.py`, `validate.py`, `doctor.py`).
- Опционально: **BSL Language Server** (JAR) — скачать с
  https://github.com/1c-syntax/bsl-language-server/releases → `tools/bsl-language-server.jar`.

## Безопасность

- `.v8-project.json` (пути/учётки ИБ), `specs/TASK-*`, `logs/`, `summaries/` — **не коммитятся**.
- Секреты (логин/пароль) — только в переменных окружения; не в файлах, логах, отчётах, SDD-артефактах.
- `1c-applier` не работает с `production`; требует явное допустимое `environment`, однозначный
  выбор базы, `status: approved` spec, review verdict (для high-risk) и успешный preflight
  (`scripts/applier_guard.py`). Автоматическое восстановление DT запрещено.
- Текст запроса пользователя в логах — ненадёжные данные (защита от prompt-injection при разборе).
- Правка конфигурации самой схемы (`core/agents`, `adapters`) — только вручную вне сессии агента.
- См. `SECURITY.md` и `NOTICE.md`.

## Лицензия

Оригинальная часть harness (агенты, адаптеры, установщик, скрипты, SDD, правила, контекст,
документация) — **MIT License**, Copyright (c) 2025-2026 Kirill Pulyavin (см. `LICENSE`).

Скиллы в `core/skills/**` — адаптация материалов из upstream-проекта
[Nikolay-Shirokov/cc-1c-skills](https://github.com/Nikolay-Shirokov/cc-1c-skills) (лицензия MIT,
Copyright (c) 2025-2026 Nick Shirokov; выдержка — в `THIRD_PARTY_LICENSES.md`, атрибуция —
в `NOTICE.md`).

BSL Language Server (если используется) имеет лицензию LGPL-3.0.

Настройки хранилища можно заполнить через [мастер настройки](docs/repository-setup.md):
1c-do задаёт вопросы, показывает план и сохраняет подтверждённый профиль через
специальную утилиту. Пароль вводится локально вне чата.
