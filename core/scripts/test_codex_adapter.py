#!/usr/bin/env python3
"""Codex real-installer regressions; --source-only checks source contracts on Linux.

The clean-install test runs the installed validate.py --skip-smoke. The heavy
regression suites (apply-batch, confirm-applied, review-binding, repository,
update-detached, continue-run) are
skipped there only after the test proves that the installed copies of every script
and every skill script are byte-identical to the sources and that the Codex layout
resolves skills to .agents/skills. The source validate.py runs those suites on the
same bytes before this test, so the nested run would only repeat them.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from codex_layout import AGENT_NAMES, check_layout, load_toml

ROOT = Path(__file__).resolve().parents[2]
PWSH = shutil.which('pwsh') or shutil.which('powershell')

# Suites the source validate.py already runs on the same bytes; see module docstring.
DUPLICATED_SUITES = ('apply-batch', 'confirm-applied', 'review-binding', 'repository', 'update-detached',
                     'continue-run')
# Measured: the installed validate.py --skip-smoke takes about 20 s without the
# duplicated suites and about 260 s with them (Linux, 2 CPU).
NESTED_VALIDATE_TIMEOUT = 240
DOCTOR_TIMEOUT = 120


def run_bounded(args, timeout, label, **kwargs):
    """subprocess.run whose timeout is an assertion failure with the output tail."""
    try:
        return subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ''
        err = exc.stderr or ''
        if isinstance(out, bytes):
            out = out.decode('utf-8', 'replace')
        if isinstance(err, bytes):
            err = err.decode('utf-8', 'replace')
        tail = (out + err)[-4000:].strip() or '(no output)'
        raise AssertionError(f'{label}: exceeded the {timeout} s limit; output tail:\n{tail}') from None


def build_artifact(path):
    """Same rule as install.ps1: local Python caches are not installed resources."""
    return path.suffix in ('.pyc', '.pyo') or '__pycache__' in path.parts


def duplication_problems(target):
    """Why the installed suites are not byte-identical to the source run, or []."""
    target = Path(target)
    problems = []
    for installed in sorted((target / 'scripts').glob('*.py')):
        source = ROOT / 'core/scripts' / installed.name
        if not source.is_file():
            problems.append(f'scripts/{installed.name}: no source counterpart')
        elif installed.read_bytes() != source.read_bytes():
            problems.append(f'scripts/{installed.name}: differs from core/scripts')
    for source in sorted((ROOT / 'core/skills').glob('*/scripts/**/*')):
        if not source.is_file() or build_artifact(source):
            continue
        rel = source.relative_to(ROOT / 'core/skills')
        installed = target / '.agents/skills' / rel
        if not installed.is_file() or installed.read_bytes() != source.read_bytes():
            problems.append(f'.agents/skills/{rel.as_posix()}: missing or differs')
    import importlib.util
    spec = importlib.util.spec_from_file_location('_installed_safe_apply', target / 'scripts/safe_apply.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    resolved = module.find_skills_dir(target)
    if resolved != target / '.agents/skills':
        problems.append(f'find_skills_dir resolves {resolved}, not .agents/skills')
    return problems


def digest(data):
    return hashlib.sha256(data).hexdigest().upper()


def check_installed(target):
    target = Path(target)
    errors = check_layout(target)
    if errors:
        raise AssertionError('\n'.join(errors))
    replacements = {'{{CONTEXT_DIR}}': 'context', '{{LOGS_DIR}}': 'logs',
                    '{{SKILLS_DIR}}': '.agents/skills', '{{AGENTS_DIR}}': 'agents'}
    runtime = (ROOT / 'adapters/codex/runtime.md').read_bytes().decode('utf-8-sig')
    roles = json.loads((ROOT / 'adapters/codex/roles.json').read_text(encoding='utf-8'))
    for name in AGENT_NAMES:
        body = (ROOT / 'core/agents' / (name + '.md')).read_bytes().decode('utf-8-sig')
        for old, new in replacements.items():
            body = body.replace(old, new)
        actual = (target / 'agents' / (name + '.md')).read_bytes().decode('utf-8')
        if actual != body:
            raise AssertionError(f'{name}: changed canonical role instructions')
        native = load_toml(target / '.codex/agents' / (name + '.toml'))
        if native['description'] != roles[name] or native['developer_instructions'] != runtime + '\n\n' + body:
            raise AssertionError(f'{name}: wrong TOML instructions/escaping')
        if set(native) - {'name', 'description', 'developer_instructions', 'features'}:
            raise AssertionError(f'{name}: overrides model/permissions/provider/MCP')
    # Parse every installed skill and check that its command points to real files.
    for source in (ROOT / 'core/skills').glob('*/SKILL.md'):
        installed = target / '.agents/skills' / source.parent.name / 'SKILL.md'
        raw = installed.read_bytes()
        if raw.startswith(b'\xef\xbb\xbf'):
            raise AssertionError(f'{source.parent.name}: BOM before native frontmatter')
        text = raw.decode('utf-8')
        meta = yaml.safe_load(text.split('---', 2)[1])
        if meta.get('name') != source.parent.name or not meta.get('description'):
            raise AssertionError(f'{source.parent.name}: invalid discovery metadata')
        if '{{SKILL' in text:
            raise AssertionError(f'{source.parent.name}: unresolved command path')
        if (source.parent / 'scripts').is_dir():
            for script in (source.parent / 'scripts').iterdir():
                if script.is_file() and not (installed.parent / 'scripts' / script.name).is_file():
                    raise AssertionError(f'missing skill script {script.name}')


class SourceTests(unittest.TestCase):
    def test_configuration_example_uses_current_schema(self):
        data = load_toml(ROOT / 'adapters/codex/config.toml.example')
        self.assertEqual(data, {'approval_policy': 'on-request', 'sandbox_mode': 'workspace-write'})

    def test_all_roles_declared(self):
        roles = json.loads((ROOT / 'adapters/codex/roles.json').read_text(encoding='utf-8'))
        self.assertEqual(set(roles), set(AGENT_NAMES))
        self.assertTrue(all(isinstance(v, str) and v for v in roles.values()))


class BoundsTests(unittest.TestCase):
    """Timeouts are explicit failures; skipping a suite needs proof and stays visible."""

    def test_timeout_is_an_assertion_with_the_output_tail(self):
        child = [os.sys.executable, '-c', 'import sys,time; print("marker-before-hang", flush=True); time.sleep(30)']
        with self.assertRaises(AssertionError) as caught:
            run_bounded(child, 2, 'sleeping child')
        message = str(caught.exception)
        self.assertIn('sleeping child: exceeded the 2 s limit', message)
        self.assertIn('marker-before-hang', message)

    def test_outer_validate_reports_codex_timeout_separately(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('_validate_under_test', ROOT / 'core/scripts/validate.py')
        validate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validate)
        calls = []

        def hang(cmd, **kwargs):
            # No real child: the real command would start this test file again.
            calls.append(kwargs.get('timeout'))
            raise subprocess.TimeoutExpired(cmd, kwargs.get('timeout'), output='partial-adapter-output')

        from unittest import mock
        rep = validate.Report()
        with mock.patch.object(validate.subprocess, 'run', hang):
            rep.check(validate.check_codex_adapter, True)
        self.assertEqual(calls, [validate.CODEX_ADAPTER_TIMEOUT])
        self.assertEqual(rep.oks, [])
        self.assertEqual(rep.errors, [])
        self.assertEqual(len(rep.timeouts), 1)
        self.assertIn(f'test_codex_adapter.py): проверка не уложилась в {validate.CODEX_ADAPTER_TIMEOUT} с',
                      rep.timeouts[0])
        self.assertIn('partial-adapter-output', rep.timeouts[0])

    def fake_install(self, root):
        shutil.copytree(ROOT / 'core/scripts', root / 'scripts',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        shutil.copytree(ROOT / 'core/skills', root / '.agents/skills',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    def test_duplication_needs_identical_scripts_skills_and_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fake_install(root)
            self.assertEqual(duplication_problems(root), [])
            # A local bytecode cache in the sources (compileall, py_compile) is not a resource.
            cache = ROOT / 'core/skills/cf-edit/scripts/__pycache__'
            created = not cache.exists()
            cache.mkdir(exist_ok=True)
            marker = cache / 'codex-adapter-probe.cpython-0.pyc'
            marker.write_bytes(b'probe')
            try:
                self.assertEqual(duplication_problems(root), [])
            finally:
                marker.unlink()
                if created:
                    cache.rmdir()
            (root / 'scripts/safe_apply.py').write_bytes((root / 'scripts/safe_apply.py').read_bytes() + b'\n# local\n')
            skill = next(p for p in sorted((root / '.agents/skills').glob('*/scripts/*.ps1')))
            skill.write_bytes(skill.read_bytes() + b'\n# local\n')
            problems = duplication_problems(root)
            self.assertIn('scripts/safe_apply.py: differs from core/scripts', problems)
            self.assertTrue(any(skill.name in p for p in problems), problems)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fake_install(root)
            (root / '.kilo/skills').mkdir(parents=True)
            self.assertTrue(any('find_skills_dir' in p for p in duplication_problems(root)))

    def test_skip_suite_accepts_only_heavy_suites_and_warns(self):
        script = str(ROOT / 'core/scripts/validate.py')
        bad = subprocess.run([os.sys.executable, script, '--skip-suite', 'operator-steps'],
                             capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        import importlib.util
        spec = importlib.util.spec_from_file_location('_validate_choices', ROOT / 'core/scripts/validate.py')
        validate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validate)
        self.assertEqual(tuple(validate.SKIPPABLE_SUITES), DUPLICATED_SUITES)
        source = (ROOT / 'core/scripts/validate.py').read_text(encoding='utf-8-sig')
        self.assertIn('rep.warn(f"{name}: пропущен по --skip-suite', source)
        for name, check in (('apply-batch', 'check_apply_batch_regressions'),
                            ('confirm-applied', 'check_confirm_applied_regressions'),
                            ('review-binding', 'check_review_binding_regressions'),
                            ('repository', 'check_repository_regressions'),
                            ('update-detached', 'check_update_detached_regressions'),
                            ('continue-run', 'check_continue_run_regressions')):
            self.assertIn(f'suite("{name}", {check})', source)
            self.assertNotIn(f'    {check}(rep)\n', source)


class InstalledTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PWSH:
            raise AssertionError('PowerShell required; use --source-only explicitly for source contracts')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex_адаптер_')
        self.addCleanup(self.temp.cleanup)
        self.target = Path(self.temp.name) / 'pet project'
        self.target.mkdir()

    def install(self, *extra):
        result = subprocess.run([PWSH, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                 str(ROOT / 'install/install.ps1'), '-Tool', 'codex',
                                 '-Target', str(self.target), *extra], cwd=ROOT,
                                capture_output=True, text=True, encoding='utf-8', timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_clean_install_native_files_and_read_only_skill_command(self):
        self.install()
        check_installed(self.target)
        self.assertFalse((self.target / '.codex/config.toml').exists())
        self.assertFalse((self.target / 'skills').exists())
        self.assertFalse((self.target / '.v8-project.json').exists())
        command = self.target / '.agents/skills/meta-info/scripts/meta-info.ps1'
        xml = self.target / 'fixture.xml'
        xml.write_text('<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses"><CommonCommand><Properties><Name>Example</Name></Properties></CommonCommand></MetaDataObject>', encoding='utf-8')
        result = subprocess.run([PWSH, '-NoProfile', '-File', str(command), '-ObjectPath', str(xml)],
                                cwd=self.target, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        env = dict(os.environ, PYTHONPYCACHEPREFIX=str(Path(self.temp.name) / 'pycache'))
        from validate import TIMEOUT_SCALE_ENV, parse_timeout_scale
        timeout_scale = parse_timeout_scale(env.get(TIMEOUT_SCALE_ENV, '1'))
        result = run_bounded([os.sys.executable, str(self.target / 'scripts/doctor.py')],
                             DOCTOR_TIMEOUT * timeout_scale, 'installed doctor.py', cwd=self.target, env=env)
        self.assertEqual(result.returncode, 0, result.stdout[-6000:] + result.stderr)
        problems = duplication_problems(self.target)
        self.assertEqual(problems, [], 'installed copy differs from the sources; '
                         'the heavy suites are not proven duplicated')
        args = [os.sys.executable, str(self.target / 'scripts/validate.py'), '--skip-smoke']
        for name in DUPLICATED_SUITES:
            args += ['--skip-suite', name]
        result = run_bounded(args, NESTED_VALIDATE_TIMEOUT * timeout_scale, 'installed validate.py --skip-smoke',
                             cwd=self.target, env=env)
        self.assertEqual(result.returncode, 0, result.stdout[-6000:] + result.stderr)
        self.assertIn('mode: installed', result.stdout)
        for name in DUPLICATED_SUITES:
            self.assertIn(f'WARN {name}: пропущен по --skip-suite', result.stdout)
        self.assertIn('operator-steps:', result.stdout)
        self.assertIn('repository-setup:', result.stdout)
        manifest = json.loads((self.target / '.ai-rules.json').read_bytes().decode('utf-8-sig'))
        entries = {f['path']: f for f in manifest['files']}
        for rel in ('.codex/agents/1c-developer.toml', '.agents/skills/meta-info/SKILL.md'):
            self.assertEqual(entries[rel]['installedHash'], digest((self.target / rel).read_bytes()))

    def test_user_config_and_modifications_survive_repeated_updates(self):
        self.install()
        config = self.target / '.codex/config.toml'
        config.write_text('model = "personal-model"\n', encoding='utf-8')
        paths = ['AGENTS.md', '.codex/agents/1c-developer.toml',
                 'agents/1c-developer.md', '.agents/skills/meta-info/SKILL.md']
        for rel in paths:
            p = self.target / rel
            p.write_bytes(p.read_bytes() + b'\n# personal change\n')
        before = {rel: (self.target / rel).read_bytes() for rel in paths}
        for _ in range(2):
            self.install('-Mode', 'update')
            self.assertEqual(before, {rel: (self.target / rel).read_bytes() for rel in paths})
            self.assertEqual(config.read_text(), 'model = "personal-model"\n')
        self.install('-Mode', 'update', '-Force')
        self.assertTrue((self.target / '.codex/agents/1c-developer.toml.bak').exists())
        self.assertEqual(config.read_text(), 'model = "personal-model"\n')
        check_installed(self.target)

    def test_preexisting_files_are_not_adopted_as_public_content(self):
        values = {'AGENTS.md': b'Personal instructions', '.codex/agents/1c-developer.toml': b'personal = true\n',
                  '.agents/skills/meta-info/SKILL.md': b'Personal skill'}
        for rel, raw in values.items():
            path = self.target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        self.install()
        self.install('-Mode', 'update')
        self.install('-Mode', 'update')
        for rel, raw in values.items():
            self.assertEqual((self.target / rel).read_bytes(), raw)

    def test_legacy_install_migration_keeps_old_and_unrelated_files(self):
        legacy = self.target / 'skills/meta-info/SKILL.md'
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b'Legacy resource')
        guidance = self.target / 'AGENTS.md'
        guidance.write_bytes(b'Legacy managed instructions')
        (self.target / '.ai-rules.json').write_text(json.dumps({'files': [
            {'path': 'AGENTS.md', 'installedHash': digest(guidance.read_bytes())},
            {'path': 'skills/meta-info/SKILL.md', 'installedHash': digest(legacy.read_bytes())}]}))
        custom = self.target / '.codex/agents/personal.toml'
        custom.parent.mkdir(parents=True)
        custom.write_bytes(b'personal = true\n')
        self.install('-Mode', 'update')
        check_installed(self.target)
        self.assertEqual(legacy.read_bytes(), b'Legacy resource')
        self.assertEqual(custom.read_bytes(), b'personal = true\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-only', action='store_true')
    args = parser.parse_args()
    suite = unittest.TestSuite()
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SourceTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BoundsTests))
    if not args.source_only:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(InstalledTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
