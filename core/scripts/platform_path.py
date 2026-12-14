#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Single rule for choosing the 1C platform executable for one database.

Order (same for safe_apply, safe_backup and the repository wrapper):
  1. databases[].v8path of the selected database;
  2. root v8path of .v8-project.json;
  3. nothing — the skill keeps its previous behaviour (project lookup / auto-select).

An explicitly configured path (1 or 2) must point to an existing 1cv8/ibcmd executable or
to a bin directory that contains 1cv8.exe/1cv8; otherwise a clear error is returned and no
other installed release is substituted. The chosen value is passed unchanged as -V8Path.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

EXECUTABLES = ('1cv8.exe', '1cv8')


def resolve_v8path(cfg: dict, db: dict, check_exists: bool = True) -> tuple[str, str]:
    """Return (path, source) where source is 'database', 'root' or '' (not configured).
    Raises ValueError for an invalid explicit choice. check_exists=False keeps only the
    priority and syntax checks (repository dry-run on a machine without the platform)."""
    for source, owner in (('database', db), ('root', cfg)):
        if not isinstance(owner, dict) or 'v8path' not in owner or owner.get('v8path') is None:
            continue
        value = owner.get('v8path')
        if not isinstance(value, str):
            raise ValueError(f"v8path ({_label(source, db)}) must be a string")
        value = value.strip()
        if not value:
            continue  # empty = not configured, keep the previous fallback
        _validate(value, source, db, check_exists)
        return value, source
    return '', ''


def _label(source: str, db: dict) -> str:
    return f"databases[{db.get('id')!r}].v8path" if source == 'database' else 'root v8path'


def _validate(value: str, source: str, db: dict, check_exists: bool = True) -> None:
    label = _label(source, db)
    if any(c == '"' or ord(c) < 32 for c in value):
        raise ValueError(f'{label}: invalid character (quote/control) in {value!r}')
    if not check_exists:
        return
    path = Path(value)
    if path.is_dir():
        if not any((path / exe).is_file() for exe in EXECUTABLES):
            raise ValueError(f'{label}: no 1cv8 executable in {value!r}; '
                             'another installed release is NOT substituted automatically')
        return
    if not path.is_file():
        raise ValueError(f'{label}: platform not found at {value!r}; '
                         'another installed release is NOT substituted automatically')


_VERSION = r'\d+(?:\.\d+){1,3}'


def read_dev_platform(path: Path) -> tuple[str, str]:
    """Read only the platform settings, without expanding environment variables."""
    settings = {}
    for line in path.read_text(encoding='utf-8-sig', errors='replace').splitlines():
        key, separator, value = line.partition('=')
        if separator and key.strip() in ('PLATFORM_VERSION', 'PLATFORM_PATH'):
            settings[key.strip()] = value.strip().strip('"').strip("'")
    return settings.get('PLATFORM_VERSION', ''), settings.get('PLATFORM_PATH', '')


def platform_version_warning(requested: str, path: str, label: str) -> str:
    """Diagnose a mismatch for the standard <version>/bin/1cv8.exe layout."""
    match = re.search(rf'(?:^|[\\/])({_VERSION})[\\/]bin(?:[\\/]1cv8(?:\.exe)?)?$',
                      path, re.IGNORECASE)
    if not re.fullmatch(_VERSION, requested) or not match:
        return ''
    actual = match[1]
    if actual == requested or actual.startswith(requested + '.'):
        return ''

    best = None
    for key in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)'):
        program_files = os.environ.get(key)
        if not program_files:
            continue
        try:
            for directory in (Path(program_files) / '1cv8').iterdir():
                version = directory.name
                if not re.fullmatch(_VERSION, version):
                    continue
                if version != requested and not version.startswith(requested + '.'):
                    continue
                executable = directory / 'bin' / '1cv8.exe'
                if executable.is_file():
                    candidate = tuple(map(int, version.split('.'))), executable
                    if best is None or candidate[0] > best[0]:
                        best = candidate
        except OSError:
            continue
    hint = (f'Подходящая установленная сборка: {best[1]}' if best else
            f'Подходящая сборка не найдена. Укажите установленный 1cv8.exe версии {requested}.')
    return f'{label}: версия {actual} не соответствует PLATFORM_VERSION={requested}. {hint}'
