#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""operator_confirm.py — подтверждение оператора для шагов, которые заменяют решение человека.

Шаги-подтверждения (attestation): снять барьер неизвестного исхода apply
(--resolve-unknown-outcome), подтвердить baseline (--baseline confirmed), освободить базу
после проверки процессов (--reconcile), опубликовать изменение вне Harness
(--existing-change), подтвердить привязку ИБ к хранилищу или разрешить запись
(repository_setup save с binding_confirmed / allow_write).

Правило `ask` в правах агента и токен, который агент сам получает из вывода `plan`, не
доказывают участия человека: Task-субагент Kilo выполняет `ask` без запроса, а вывод
команды агент читает сам. Поэтому подтверждение требует интерактивного терминала:
стандартный ввод — консоль, и оператор вводит код, показанный на экране. Инструменты
агентов (Kilo/OpenWork bash, Claude Code Bash, Codex) запускают команды без консольного
ввода — шаг отклоняется до каких-либо изменений.

Проверка терминала — техническая граница для штатных клиентов, а не криптографическая:
она не защищает от агента, которому разрешено запускать произвольные программы
(псевдотерминал). Поэтому в правах агентов эти флаги дополнительно запрещены (deny).
"""
from __future__ import annotations

import getpass
import os
import secrets
import sys
from datetime import datetime, timezone


class NotConfirmed(Exception):
    """Подтверждение оператора не получено; ничего не изменено."""


def _windows_console(fd: int) -> bool:
    """Windows: isatty() is True for any character device, including NUL. Only a console input
    handle answers GetConsoleMode."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    try:
        handle = msvcrt.get_osfhandle(fd)
    except OSError:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    mode = wintypes.DWORD()
    return bool(kernel32.GetConsoleMode(wintypes.HANDLE(handle), ctypes.byref(mode)))


def _interactive(stream=None) -> bool:
    """True only when standard input is a console the operator can type into:
    POSIX — a terminal (isatty); Windows — a console input handle (GetConsoleMode), so NUL, pipes
    and files are not interactive."""
    stream = sys.stdin if stream is None else stream
    try:
        if not stream:
            return False
        fd = stream.fileno()
        if os.name == "nt":
            return _windows_console(fd)
        return os.isatty(fd)
    except (AttributeError, ValueError, OSError):
        return False


def _read_line() -> str:
    return input()


def require(action: str, details: list[str] | tuple = ()) -> dict:
    """Запросить подтверждение оператора в терминале. Возвращает запись для квитанции/журнала.
    NotConfirmed — если ввод не интерактивный или код не совпал."""
    if not _interactive():
        raise NotConfirmed(
            f"«{action}» — решение оператора. Агент эту операцию не выполняет: запустите ту же "
            "команду в своём терминале (интерактивно) и введите показанный код.")
    code = secrets.token_hex(3).upper()
    err = sys.stderr
    print(f"\n=== Подтверждение оператора: {action} ===", file=err)
    for line in details:
        print(f"  {line}", file=err)
    print(f"Подтвердите, что проверили это лично. Введите код {code}: ", end="", file=err, flush=True)
    try:
        entered = _read_line().strip().upper()
    except EOFError:
        entered = ""
    if entered != code:
        raise NotConfirmed(f"«{action}»: код не совпал — ничего не изменено")
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - user name is diagnostic only
        user = ""
    return {"by": "operator-terminal", "action": action, "at": datetime.now(timezone.utc).isoformat(),
            "os_user": user}
