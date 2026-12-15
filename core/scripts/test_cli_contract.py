"""CLI exit lines and scope checksum regressions using offline fixtures."""
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from safe_apply import journal_path
from scope_hash import compute_scope_hash, compute_scope_hash_from_file
from validate import Report, TIMEOUT_SCALE_ENV, parse_args, parse_timeout_scale

SCRIPTS = Path(__file__).resolve().parent
TASK = "TASK-FIXTURE"
SPEC = """# Спецификация
## Границы изменения
- Только модуль
## Затрагиваемые файлы
- projects/demo/src/CommonModules/Example/Ext/Module.bsl
## Другая секция
Ничего
"""
CLI_SCRIPTS = ("safe_apply.py", "safe_repository.py", "scope_hash.py", "review_fingerprint.py", "bsl-check.py")


class CliContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def cli(self, script, expected, *args):
        result = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                timeout=90 * parse_timeout_scale(os.environ.get(TIMEOUT_SCALE_ENV, "1")))
        self.assertEqual(result.returncode, expected, result.stdout)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[-1], f"HARNESS_EXIT={expected}", result.stdout)
        self.assertEqual([line for line in lines if line.startswith("HARNESS_EXIT=")], [lines[-1]])
        return lines[:-1]

    def test_validation_reports_scaled_timeout_separately_and_continues(self):
        slow_script = self.write("slow_child.py", "import time; time.sleep(60)")

        def slow(report):
            report.run([sys.executable, str(slow_script)], timeout=0.25, capture_output=True)

        def later(report):
            report.ok("следующая проверка выполнена")

        with patch.dict(os.environ, {TIMEOUT_SCALE_ENV: "2"}):
            env_scale = parse_args([]).timeout_scale
            cli_scale = parse_args(["--timeout-scale", "4"]).timeout_scale
        self.assertEqual(env_scale, 2)
        self.assertEqual(cli_scale, 4)
        for scale, limit in ((env_scale, "0.5"), (cli_scale, "1")):
            with self.subTest(scale=scale):
                report = Report(scale)
                report.check(slow)
                report.check(later)
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(report.print_summary(), 1)
                stdout = output.getvalue()
                self.assertIn(f"TIMEOUT slow (slow_child.py): проверка не уложилась в {limit} с", stdout)
                self.assertIn(f"задайте {TIMEOUT_SCALE_ENV}", stdout)
                self.assertIn("OK=1, WARN=0, FAIL=0, TIMEOUT=1", stdout)

    def test_validation_rejects_out_of_range_timeout_scale(self):
        for value in ("0.9", "10.1", "nan", "oops"):
            with self.subTest(value=value), patch.dict(os.environ, {TIMEOUT_SCALE_ENV: value}):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    parse_args([])
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(parse_args(["--timeout-scale", "1.5"]).timeout_scale, 1.5)

    def test_help_and_refusal_end_with_exit(self):
        for script in CLI_SCRIPTS:
            with self.subTest(script=script):
                self.cli(script, 0, "--help")
        self.cli("safe_apply.py", 2, "--task", TASK, "--db", "fixture", "--project-root", self.root)
        self.cli("safe_repository.py", 2, "--project-root", self.root)
        self.cli("review_fingerprint.py", 1, "--task", TASK)
        self.cli("scope_hash.py", 2)  # argparse diagnostic is followed by the exit line
        self.cli("bsl-check.py", 2, "missing.bsl")

    def test_scope_success_keeps_the_legacy_hash_and_responds_to_changes(self):
        path = self.write("03_solution_spec.md", SPEC.replace("\n", "\r\n"))
        before = hashlib.sha256("Только модуль\nprojects/demo/src/CommonModules/Example/Ext/Module.bsl".encode()).hexdigest()
        self.assertEqual(self.cli("scope_hash.py", 0, "--spec", path), [before])
        self.assertEqual(compute_scope_hash(SPEC), before)
        self.write("03_solution_spec.md", SPEC.replace("Только модуль", "Только форма"))
        self.assertNotEqual(self.cli("scope_hash.py", 0, "--spec", path), [before])

    def test_multiple_matching_sections_are_refused(self):
        for title in ("Границы изменения", "Затрагиваемые файлы"):
            for heading in (f"## {title}", f"## {title} (следующий сценарий)", f"### {title} (пилот)"):
                with self.subTest(heading=heading):
                    text = SPEC + f"{heading}\n- ещё\n"
                    path = self.write("03_solution_spec.md", text)
                    self.assertEqual(compute_scope_hash_from_file(path), "")
                    output = self.cli("scope_hash.py", 1, "--spec", path)
                    self.assertIn(f"несколько заголовков «{title}»", "\n".join(output))

    def test_two_complete_suffixed_scenarios_are_refused(self):
        first = SPEC.replace("Границы изменения", "Границы изменения (первый)").replace(
            "Затрагиваемые файлы", "Затрагиваемые файлы (первый)")
        second = first.replace("(первый)", "(второй)")
        path = self.write("03_solution_spec.md", first + second)
        output = self.cli("scope_hash.py", 1, "--spec", path)
        self.assertIn("несколько заголовков", "\n".join(output))

    def test_fingerprint_and_bsl_checks_end_after_their_result(self):
        module = "projects/demo/src/CommonModules/Example/Ext/Module.bsl"
        self.write(module, b"\xef\xbb\xbf// fixture\r\n")
        self.write(f"specs/{TASK}/06_change_report.md", f"## Изменённые файлы\n- {module}\n")
        fingerprint = self.cli("review_fingerprint.py", 0, "--task", TASK)
        self.assertRegex(fingerprint[-1], r"^content_hash: [0-9a-f]{64}$")
        lint = self.cli("bsl-check.py", 0, module)
        self.assertIn("ERROR=0", lint[-1])

    def test_real_apply_status_prints_background_exit(self):
        db_id = "fixture"
        self.write(".v8-project.json", json.dumps({"databases": [{"id": db_id, "configSrc": "projects/demo/src"}]}))
        stage = {"name": "db-update", "outcome": "requested", "runner_dir": "logs/runner",
                 "launch_deadline": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                 "timeout_seconds": 600}
        run = {"run_id": "0123456789ab", "db": db_id, "stages": [stage]}
        journal = journal_path(self.root, TASK, db_id)
        self.write(journal.relative_to(self.root), json.dumps({"runs": [run]}))
        output = self.cli("safe_apply.py", 8, "--task", TASK, "--db", db_id, "--project-root", self.root, "--apply-status")
        self.assertEqual(json.loads(output[0])["state"], "starting")


if __name__ == "__main__":
    unittest.main()
