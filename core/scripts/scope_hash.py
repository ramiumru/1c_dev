#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scope_hash.py — единый канонический алгоритм вычисления scope_hash.

Используется guard, validation, reviewer-процессом, документацией и шаблонами.
Единая реализация — не создавать несколько несовместимых.

Алгоритм:
  1. Из 03_solution_spec.md извлекаются секции «Границы изменения» и «Затрагиваемые файлы».
  2. Текст нормализуется детерминированно:
     - одинаковые переводы строк (LF);
     - обрезка концевых пробелов;
     - стабильный порядок файлов (сортировка);
     - исключение служебных полей (yaml-блок status/risk/scope_hash/...).
  3. Вычисляется SHA-256.
  4. Результат — 64 шестнадцатеричных символа.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


class AmbiguousScopeError(ValueError):
    """The active specification contains multiple candidate sections."""


def _extract_section(text: str, header: str) -> str:
    """Refuse competing headings, then extract the canonical level-two section."""
    candidate = rf"^ {{0,3}}(?:#{{1,6}}[ \t]+|##(?=[^# \t])){re.escape(header)}(?=$|[ \t(—–:\-\r])"
    count = len(re.findall(candidate, text, flags=re.M))
    if count > 1:
        raise AmbiguousScopeError(
            f"в 03_solution_spec.md несколько заголовков «{header}» ({count}). "
            "Оставьте один сценарий, предыдущую спецификацию перенесите целиком в архивный файл."
        )
    pattern = rf"^##\s*{re.escape(header)}\s*\r?\n(.*?)(?=^##\s|\Z)"
    match = re.search(pattern, text, re.S | re.M)
    return match.group(1) if match else ""


def _normalize(text: str) -> str:
    """Нормализация текста: LF, обрезка пробелов, удаление пустых строк, сортировка строк."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Обрезка концевых пробелов + удаление markdown-разметки списков
    stripped = []
    for line in lines:
        line = line.rstrip()
        if line.strip():
            # Убираем маркеры списков для канонизации
            line = re.sub(r"^\s*[-*]\s+", "", line)
            stripped.append(line.strip())
    # Стабильный порядок (сортировка)
    stripped.sort()
    return "\n".join(stripped)


def _compute_scope_hash(spec_text: str) -> str:
    """Вычислить SHA-256 от канонизированных секций «Границы изменения» + «Затрагиваемые файлы».

    Аргумент: полный текст 03_solution_spec.md.
    Возвращает: 64 hex-символа (пустая строка при ошибке).
    """
    if not spec_text:
        return ""
    # Исключить yaml-блок (служебные поля) из текста перед извлечением секций
    clean_text = re.sub(r"```yaml\s*\r?\n.*?```", "", spec_text, flags=re.S)

    boundaries = _extract_section(clean_text, "Границы изменения")
    affected = _extract_section(clean_text, "Затрагиваемые файлы")

    if not boundaries and not affected:
        return ""

    normalized = _normalize(boundaries) + "\n" + _normalize(affected)
    return hashlib.sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()


def compute_scope_hash(spec_text: str) -> str:
    """Return the canonical hash or an empty string on a missing or ambiguous scope."""
    try:
        return _compute_scope_hash(spec_text)
    except AmbiguousScopeError:
        # Guard and preflight already refuse when no canonical hash can be computed.
        return ""


def compute_scope_hash_from_file(spec_path: Path) -> str:
    """Вычислить scope_hash из файла 03_solution_spec.md."""
    try:
        text = spec_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    return compute_scope_hash(text)


def validate_hash_format(value: str) -> bool:
    """Проверить, что значение — 64 hex-символа."""
    if not value or len(value) != 64:
        return False
    try:
        int(value, 16)
        return True
    except ValueError:
        return False


def main() -> int:
    """CLI: python scripts/scope_hash.py --spec <путь-к-спецификации>

    Выводит вычисленный хеш в stdout.
    Возвращает ненулевой код при отсутствующем файле или невозможности вычисления.
    """
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="scope_hash.py",
        description="Вычисление канонического scope_hash из 03_solution_spec.md.",
    )
    parser.add_argument("--spec", required=True,
                        help="путь к файлу спецификации (03_solution_spec.md)")
    args = parser.parse_args()

    spec_path = Path(args.spec)
    if not spec_path.exists():
        print(f"ERROR: файл не найден: {spec_path}", file=sys.stderr)
        return 1

    try:
        h = _compute_scope_hash(spec_path.read_text(encoding="utf-8", errors="replace"))
    except (AmbiguousScopeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if not h:
        print("ERROR: не удалось вычислить scope_hash — отсутствуют секции "
              "«Границы изменения» и/или «Затрагиваемые файлы»", file=sys.stderr)
        return 1

    print(h)
    return 0


if __name__ == "__main__":
    from harness_exit import run_cli

    run_cli(main)
