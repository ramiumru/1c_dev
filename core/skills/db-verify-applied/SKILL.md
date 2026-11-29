---
name: db-verify-applied
description: Проверка фактического состояния ИБ после прерванного apply (только чтение). Вызывается только из safe_apply.py --confirm-applied
argument-hint: "--task <TASK-ID> --db <id>"
allowed-tools:
  - Bash
  - Read
---

# /db-verify-applied — сверка применённой правки

Навык не запускается напрямую: его вызывает `python scripts/safe_apply.py --task <TASK-ID> --db <id> --confirm-applied`
(процедура — `rules/apply-procedure.md`, раздел «Подтверждение уже применённой правки»).

Только чтение, `LoadConfigFromFiles` и `UpdateDBCfg` не выполняются:

1. отказ до запуска, если на этой машине есть процесс с этой ИБ в командной строке или процесс 1С с нечитаемой командной строкой;
2. `/DumpConfigToFiles -listFile <объекты>` — основная конфигурация;
3. `/DumpDBCfg` → `CREATEINFOBASE /UseTemplate` во временную файловую ИБ → `/DumpConfigToFiles` — конфигурация БД;
4. копии файлов задачи из обеих выгрузок и `verify.json` — в `-EvidenceDir`; сравнение с исходниками выполняет `safe_apply`.

| Параметр | Описание |
|----------|----------|
| `-V8Path`, `-InfoBasePath` / `-InfoBaseServer` + `-InfoBaseRef` | ИБ (только 1cv8) |
| `-UserName` / `-UserNameEnv`, `-PasswordEnv` | учётные данные ИБ (имена переменных) |
| `-RepositoryPath`, `-RepositoryUserEnv`, `-RepositoryPasswordEnv` | подключение к хранилищу (имена переменных) |
| `-ConfigDir`, `-Files` | исходники и файлы задачи (относительно `ConfigDir`) |
| `-ObjectNames` | объекты задачи (`ОбщийМодуль.Имя`, через запятую) |
| `-EvidenceDir` | каталог evidence |

Учётные данные в выводе и логах заменены на `***`. Exit: 0 — шаги платформы выполнены,
2 — отказ до запуска, 5 — ИБ занята процессом, 1 — шаг не подтверждён.
