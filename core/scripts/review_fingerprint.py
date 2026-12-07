#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""review_fingerprint.py — отпечаток проверенного содержимого для review.md (content_hash).

Положительное review относится к точному списку файлов из `06_change_report.md`
(раздел «Изменённые файлы») и к содержимому этих файлов на момент проверки. Ревьюер
выполняет команду и переносит строку `content_hash: <64 hex>` в yaml-блок заключения;
`1c-do` сохраняет заключение дословно. Harness отпечаток за ревьюера не пишет: guard и
safe_apply только пересчитывают его и сравнивают.

Алгоритм review-content-v1:
  строки "<путь>\\t<sha256 байтов файла>" для каждого файла плана, пути — как их выдаёт
  plan_parser (projects/..., разделитель "/"), отсортированы; перед ними строка
  "review-content-v1"; всё соединено "\\n" и хешировано SHA-256 (UTF-8).
Любое изменение списка (добавление, удаление, переименование) или байтов файла меняет
отпечаток. Отпечаток не зависит от порядка строк в 06 и от описательного текста 06.

CLI: python scripts/review_fingerprint.py --task <TASK-ID> [--project-root <путь>]
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan_parser import parse_plan_from_file  # noqa: E402

ALGORITHM = "review-content-v1"


def from_hashes(plan_files: list[str], file_hashes: dict) -> str:
    """Fingerprint from already computed raw SHA-256 values (keys: the plan paths)."""
    lines = [ALGORITHM]
    for path in sorted(plan_files):
        digest = file_hashes.get(path)
        if not digest:
            raise ValueError(f"review fingerprint: файл отсутствует: {path}")
        lines.append(f"{path}\t{digest}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def file_hashes(root: Path, plan_files: list[str]) -> dict:
    result = {}
    for rel in plan_files:
        path = Path(root) / rel
        result[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return result


def compute(root: Path, plan_files: list[str]) -> str:
    return from_hashes(plan_files, file_hashes(root, plan_files))


def plan_for_task(root: Path, task: str) -> list[str]:
    files, errors = parse_plan_from_file(Path(root) / "specs" / task / "06_change_report.md", "", Path(root))
    if errors:
        raise ValueError("; ".join(errors))
    return files


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="review_fingerprint.py", allow_abbrev=False,
                                     description="content_hash для review.md: точный список файлов 06 и их содержимое")
    parser.add_argument("--task", required=True)
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()
    root = Path(args.project_root).resolve()
    try:
        files = plan_for_task(root, args.task.strip())
        value = compute(root, files)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"# {ALGORITHM}: {len(files)} файл(ов) из specs/{args.task.strip()}/06_change_report.md")
    for path in sorted(files):
        print(f"#   {path}")
    print(f"content_hash: {value}")
    return 0


if __name__ == "__main__":
    from harness_exit import run_cli

    run_cli(main)
