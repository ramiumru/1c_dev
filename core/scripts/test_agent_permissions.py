#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Итоговые bash-права агентов Kilo и OpenWork: положительные и отрицательные случаи.

Проверяется МОДЕЛЬ правил, совпадающая с фактами живого Kilo 7.8.40 (корпоративная проверка):
- побеждает последнее совпавшее правило; `*` — любые символы;
- части команды после `;`, `&&`, `||`, `|` проверяются отдельно, каждая должна быть allow;
- команда без совпадения получает глобальное значение клиента (в Kilo — `bash: allow`),
  поэтому каждый агент обязан начинаться с `"*": deny`;
- `ask` у Task-субагента выполнялся без человека — для шагов оператора нужен deny.

Источники правил: шаблоны adapters/*/frontmatter и (при наличии PowerShell) файлы агентов
после настоящей установки в каталог с пробелом и кириллицей. Живой клиент здесь не
запускается: см. запрос к Windows-агенту в отчёте.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate import _parse_frontmatter  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

SCRIPTS = Path(__file__).resolve().parent
SOURCE_ROOT = SCRIPTS.parent.parent if (SCRIPTS.parent.parent / 'adapters').is_dir() else None
PWSH = shutil.which('pwsh') or shutil.which('powershell')
AGENTS = ('1c-do', '1c-analyst', '1c-developer', '1c-reviewer', '1c-git-reviewer', '1c-applier',
          '1c-repository', '1c-tools')
SEPARATORS = re.compile(r';|&&|\|\||\||\r?\n')


def _match(pattern, command):
    return re.fullmatch(re.escape(pattern).replace(r'\*', '.*').replace(r'\?', '.'), command, re.S) is not None


def decide(rules, command):
    """allow / deny / default (no rule matched -> the client's global value) for ONE command part."""
    result = 'default'
    for pattern, action in rules:
        if _match(pattern, command):
            result = action
    return result


def decide_command(rules, command):
    parts = [p.strip() for p in SEPARATORS.split(command) if p.strip()]
    verdicts = [decide(rules, p) for p in parts]
    if all(v == 'allow' for v in verdicts):
        return 'allow'
    return 'deny' if 'deny' in verdicts else ('ask' if 'ask' in verdicts else 'default')


def cases(skills):
    s = skills
    common_negative = ['Get-Date', 'git push origin main', 'python -c "print(1)"',
                       'python scripts/evil_script.py', f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/db-load-xml/scripts/db-load-xml.ps1 -InfoBasePath C:\\Bases\\Prod -ConfigDir projects/x/src -Mode Full']
    return {
        '1c-applier': {
            'allow': ['python scripts/safe_apply.py --task TASK-1 --db test',
                      'py -3 scripts/safe_apply.py --task TASK-1 --db test --dry-run',
                      'python scripts/safe_apply.py --task TASK-1 --db test --confirm-applied',
                      'python scripts/safe_apply.py --task TASK-1 --db test --confirm-applied --verify-timeout-seconds 1800',
                      'python scripts/safe_apply.py --task TASK-1 --db test --apply-status',
                      'python scripts/safe_apply.py --task TASK-1 --db test --continue-run',
                      'py -3 scripts/safe_apply.py --task TASK-1 --db test --apply-status --wait-seconds 300',
                      'python scripts/applier_guard.py --task TASK-1 --db test --op load-xml',
                      'python scripts/bsl-check.py projects/x/src/M.bsl',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/db-dump-xml/scripts/db-dump-xml.ps1 -InfoBasePath C:\\Bases\\Dev -ConfigDir out'],
            'deny': common_negative + [
                'python scripts/safe_apply.py --task TASK-1 --db test --resolve-unknown-outcome "checked: no 1cv8"',
                'python scripts/safe_apply.py --task TASK-1 --db test --resolve-unknown-outcome="checked: no 1cv8"',
                'py -3 scripts/safe_apply.py --resolve-unknown-outcome x --task TASK-1 --db test',
                'python scripts/safe_apply.py --task TASK-1 --db test --baseline confirmed',
                'python scripts/safe_apply.py --task TASK-1 --db test --baseline=confirmed',
                'python scripts/safe_apply.py --task TASK-1 --db test --run-update-job 0123456789ab',
                'python scripts/stage_keeper.py',
                'py -3 scripts/stage_keeper.py',
                'py -3 scripts/safe_apply.py --run-update-job=0123456789ab --task TASK-1 --db test',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/db-dump-xml/scripts/../../db-load-xml/scripts/db-load-xml.ps1 -InfoBasePath x',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/db-update/scripts/db-update.ps1 -InfoBasePath x',
                'python scripts/safe_apply.py --task TASK-1 --db test; Remove-Item -Recurse projects',
                'python scripts/safe_repository.py --db test --operation unlock']},
        '1c-repository': {
            'allow': ['python scripts/safe_repository.py --db test --operation status',
                      'python scripts/safe_repository.py --db test --operation history',
                      'python scripts/safe_repository.py --db test --operation diff --objects X --version 7 --background',
                      'python scripts/safe_repository.py --wait pilot-control/TASK-1/repository/r/receipt.json',
                      'python scripts/safe_repository.py --db test --operation lock --objects X --task TASK-1 --intent prepare',
                      'python scripts/safe_repository.py --db test --operation commit --objects X --task TASK-1 --intent publish --summary s',
                      'python scripts/safe_repository.py --db test --operation unlock --objects X --task TASK-1 --intent release',
                      'python scripts/repository_setup.py check --db test',
                      'python scripts/repository_setup.py plan --db test --repository-path tcp://r/x --repository-environment dev',
                      'python scripts/repository_setup.py save --db test --repository-path tcp://r/x --approve abc',
                      r'python scripts/repository_setup.py plan --db test --v8path "C:\Program Files\1cv8\8.3.27.0000\bin\1cv8.exe"',
                      r'py -3 scripts/repository_setup.py save --db test --v8path "C:\Program Files\1cv8\8.3.27.0000\bin\1cv8.exe" --approve abc',
                      'python scripts/repository_setup.py credentials --db test'],
            'deny': common_negative + [
                'python scripts/safe_repository.py --reconcile pilot-control/TASK-1/repository/r/receipt.json --reason "no designer alive"',
                'py -3 scripts/safe_repository.py --reason "no designer alive" --reconcile r/receipt.json',
                'python scripts/safe_repository.py --db test --operation commit --objects X --intent publish --existing-change',
                'python scripts/repository_setup.py save --db test --binding-confirmed yes --approve abc',
                'python scripts/repository_setup.py plan --db test --binding-confirmed yes',
                'python scripts/repository_setup.py save --db test --allow-write yes --approve abc',
                'python scripts/safe_apply.py --task TASK-1 --db test']},
        '1c-developer': {
            'allow': [f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-add/scripts/form-add.ps1 -ObjectPath x -FormName F',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-validate/scripts/form-validate.ps1 -FormPath x',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/meta-edit/scripts/meta-edit.ps1 -Path x',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/template-add/scripts/add-template.ps1 -Name T',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/epf-init/scripts/init.ps1 -Name E',
                      'python scripts/bsl-check.py projects/x/src/M.bsl',
                      'python scripts/development_preflight.py --project x'],
            'deny': common_negative + [
                f'powershell.exe -NoProfile -File {s}/form-validate/scripts/form-validate.ps1 -FormPath x',
                f'powershell -NoProfile -ExecutionPolicy Bypass -File "{s}/form-validate/scripts/form-validate.ps1" -FormPath x',
                'powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/unapproved.ps1',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-add/../db-load-xml/scripts/db-load-xml.ps1 -InfoBasePath x',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-add/scripts/../../db-update/scripts/db-update.ps1 -InfoBasePath x',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/cf-init/scripts/cf-init.ps1/../../../db-load-xml/scripts/db-load-xml.ps1',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-add/scripts/form-add.ps1 x; Remove-Item -Recurse projects',
                'python scripts/safe_apply.py --task TASK-1 --db test']},
        '1c-analyst': {
            'allow': ['python scripts/scope_hash.py --spec specs/TASK-1/03_solution_spec.md',
                      f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/meta-info/scripts/meta-info.ps1 -ObjectPath x'],
            'deny': common_negative + [
                'python scripts/scope_hash.py --spec specs/TASK-1/03_solution_spec.md; Write-Output "EXIT_CODE=$LASTEXITCODE"',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/meta-info/scripts/meta-info.ps1 x; Remove-Item -Recurse projects',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/meta-edit/scripts/meta-edit.ps1 -Path x',
                'python scripts/safe_apply.py --task TASK-1 --db test']},
        '1c-reviewer': {
            'allow': ['python scripts/scope_hash.py --spec specs/TASK-1/03_solution_spec.md',
                      'python scripts/review_fingerprint.py --task TASK-1',
                      'python scripts/bsl-check.py projects/x/src/M.bsl'],
            'deny': common_negative + [
                'python scripts/safe_apply.py --task TASK-1 --db test',
                f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File {s}/form-validate/scripts/form-validate.ps1 -FormPath x']},
        '1c-do': {'allow': ['python scripts/build_summaries.py --project test'],
                  'deny': common_negative + ['python scripts/safe_apply.py --task TASK-1 --db test',
                                             'python scripts/safe_repository.py --reconcile r/receipt.json --reason "checked by agent"']},
        '1c-git-reviewer': {'allow': ['python scripts/git_readonly.py --repo . status'],
                            'deny': common_negative},
        '1c-tools': {'allow': ['python scripts/build_summaries.py --project test'], 'deny': common_negative},
    }


class Rules:
    def assert_rules(self, load, skills):
        for agent, expectation in cases(skills).items():
            rules = list(load(agent).items())
            with self.subTest(agent=agent, check='catch-all deny first'):
                self.assertEqual(rules[0], ('*', 'deny'), agent)
            for command in expectation['allow']:
                with self.subTest(agent=agent, command=command):
                    self.assertEqual(decide_command(rules, command), 'allow')
            for command in expectation['deny']:
                with self.subTest(agent=agent, command=command):
                    self.assertNotIn(decide_command(rules, command), ('allow', 'default', 'ask'))
        # exact skill paths only: a mask may not end inside a skill path
        for agent in AGENTS:
            for pattern, action in load(agent).items():
                if action == 'allow' and '/skills/' in pattern:
                    with self.subTest(agent=agent, pattern=pattern):
                        self.assertRegex(pattern, r'^powershell\.exe -NoProfile -ExecutionPolicy Bypass -File '
                                                  r'\.[\w-]+/skills/[\w-]+/scripts/[\w.-]+\.ps1( \*)?$')


@unittest.skipUnless(SOURCE_ROOT and yaml, 'adapter templates are in the source repository')
class TemplateRules(Rules, unittest.TestCase):
    def test_kilo_templates(self):
        self.assert_rules(lambda a: self.load('kilo', a), '.kilo/skills')

    def test_openworks_templates(self):
        self.assert_rules(lambda a: self.load('openworks', a), '.opencode/skills')

    def load(self, tool, agent):
        text = (SOURCE_ROOT / 'adapters' / tool / 'frontmatter' / f'{agent}.yml').read_text(encoding='utf-8-sig')
        return yaml.safe_load(text)['permission']['bash']

    def test_every_allowed_skill_script_exists(self):
        for tool, prefix in (('kilo', '.kilo/skills/'), ('openworks', '.opencode/skills/')):
            for agent in AGENTS:
                for pattern, action in self.load(tool, agent).items():
                    m = re.search(re.escape(prefix) + r'([\w-]+/scripts/[\w.-]+\.ps1)', pattern)
                    if action == 'allow' and m:
                        with self.subTest(tool=tool, pattern=pattern):
                            self.assertTrue((SOURCE_ROOT / 'core/skills' / m.group(1)).is_file())


@unittest.skipUnless(SOURCE_ROOT and PWSH, 'installer needs the source repository and PowerShell')
class InstalledRules(Rules, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.targets = {}
        for tool in ('kilo', 'openworks'):
            target = Path(cls.temp.name) / f'Проект {tool}'
            target.mkdir()
            r = subprocess.run([PWSH, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                str(SOURCE_ROOT / 'install' / 'install.ps1'), '-Tool', tool, '-Target', str(target)],
                               capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
            assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
            cls.targets[tool] = target

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def load(self, tool, agent):
        folder = {'kilo': '.kilo/agent', 'openworks': '.opencode/agents'}[tool]
        text = (self.targets[tool] / folder / f'{agent}.md').read_text(encoding='utf-8-sig')
        return _parse_frontmatter(text)['permission']['bash']

    def test_installed_kilo(self):
        self.assert_rules(lambda a: self.load('kilo', a), '.kilo/skills')

    def test_installed_openworks(self):
        self.assert_rules(lambda a: self.load('openworks', a), '.opencode/skills')


if __name__ == '__main__':
    unittest.main(verbosity=1)
