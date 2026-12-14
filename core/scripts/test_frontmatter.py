#!/usr/bin/env python3
"""YAML regression tests: python core/scripts/test_frontmatter.py [-h].

Requires requirements-dev.txt and PowerShell. Tests real installer output,
including all metadata and substituted agent bodies, without contacting 1C.
"""
import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from validate import _parse_frontmatter

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ('1c-do', '1c-analyst', '1c-developer', '1c-reviewer',
          '1c-applier', '1c-tools', '1c-git-reviewer', '1c-repository')
PATHS = {
    'kilo': ('.kilo/agent', '.kilo/context', '.kilo/logs', '.kilo/skills'),
    'openworks': ('.opencode/agents', '.opencode/context', '.opencode/logs', '.opencode/skills'),
    'claude': ('.claude/agents', '.claude/context', '.claude/logs', '.claude/skills'),
}


def source_metadata(path):
    text = path.read_text(encoding='utf-8-sig').strip()
    # Some Claude source fragments include delimiters; installer strips them.
    if text.startswith('---\n'):
        text = text[4:]
    if text.endswith('\n---'):
        text = text[:-4]
    return yaml.safe_load(text)


def expected_kilo_permissions(metadata, target):
    """Independent expected mapping for installer metadata comparison."""
    from test_permission_paths import permission_root
    # .NET GetFullPath on Windows expands 8.3 ancestors (RUNNER~1).
    # Compare against that same physical directory, not its short-name spelling.
    if os.name == 'nt':
        target = Path(target).resolve()
    prefix = os.path.relpath(os.path.abspath(target), permission_root(target)).replace(os.sep, '/')
    prefix = '' if prefix == '.' else prefix.rstrip('/') + '/'
    for section in ('read', 'edit'):
        rules = metadata.get('permission', {}).get(section)
        if not isinstance(rules, dict):
            continue
        scoped = {}
        for key, value in rules.items():
            if key == '*':
                scoped[key] = value
                continue
            while key.startswith('**/'):
                key = key[3:]
            scoped[prefix + key] = value
        metadata['permission'][section] = scoped
    return metadata


def check_installed_agents(repo, target, tool):
    """Raise with file context on invalid YAML or installer data loss."""
    agents, context, logs, skills = PATHS[tool]
    for name in AGENTS:
        path = target / agents / (name + '.md')
        assert path.is_file(), f'{path}: missing agent'
        text = path.read_text(encoding='utf-8-sig')
        actual = _parse_frontmatter(text)
        assert actual, f'{path}: invalid YAML frontmatter'
        assert isinstance(actual.get('description'), str), f'{path}: description must be a string'
        assert actual['description'].strip(), f'{path}: empty description'
        expected = source_metadata(repo / 'adapters' / tool / 'frontmatter' / (name + '.yml'))
        if tool == 'kilo':
            expected = expected_kilo_permissions(expected, target)
        assert actual == expected, f'{path}: metadata changed (model/permissions/tools included)'
        if name == '1c-developer':
            assert 'status: approved' in actual['description'], f'{path}: gate text lost'
            assert '// ++ #<номер задачи> / // -- #<номер задачи>' in actual['description'], f'{path}: description truncated'
        lines = text.splitlines(keepends=True)
        close = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
        body = ''.join(lines[close + 1:]).lstrip('\n')
        expected_body = (repo / 'core/agents' / (name + '.md')).read_text(encoding='utf-8-sig')
        for key, value in [('AGENTS_DIR', agents), ('CONTEXT_DIR', context),
                           ('LOGS_DIR', logs), ('SKILLS_DIR', skills)]:
            expected_body = expected_body.replace('{{' + key + '}}', value)
        assert body == expected_body, f'{path}: agent body changed'


class FrontmatterTests(unittest.TestCase):
    def test_original_colon_space_is_rejected(self):
        # Includes the second original hazard: # starts a comment in plain scalars.
        bad = '---\ndescription: gate, status: approved, // ++ #<номер задачи> / // -- #<номер задачи>.\nmode: all\n---\nbody'
        with self.assertRaises(yaml.YAMLError):
            yaml.safe_load(bad.split('---')[1])
        self.assertEqual(_parse_frontmatter(bad), {})

    def test_quoted_description_preserves_colon_and_hash(self):
        value = 'gate, status: approved, // ++ #<номер задачи> / // -- #<номер задачи>.'
        for newline in ('\n', '\r\n'):
            text = "\ufeff---\ndescription: '" + value + "'\nmode: all\n---\nbody"
            self.assertEqual(_parse_frontmatter(text.replace('\n', newline))['description'], value)

    def test_missing_empty_or_nonmapping_is_rejected(self):
        for text in ('body', '---\n---\nbody', '---\n- item\n---',
                     '---\ndescription: text', '---oops\ndescription: text\n---'):
            with self.subTest(text=text):
                self.assertEqual(_parse_frontmatter(text), {})

    def test_all_source_fragments(self):
        for tool in PATHS:
            for name in AGENTS:
                with self.subTest(tool=tool, agent=name):
                    data = source_metadata(ROOT / 'adapters' / tool / 'frontmatter' / (name + '.yml'))
                    self.assertIsInstance(data, dict)
                    self.assertIsInstance(data['description'], str)

    def test_openwork_path_allows_have_no_catch_all_deny(self):
        folder = ROOT / 'adapters/openworks/frontmatter'
        for path in sorted(folder.glob('*.yml')):
            permission = source_metadata(path)['permission']
            for section in ('edit', 'read', 'grep'):
                with self.subTest(agent=path.stem, section=section):
                    rules = permission.get(section)
                    if isinstance(rules, dict) and any(
                        pattern != '*' and action == 'allow' for pattern, action in rules.items()
                    ):
                        self.assertNotEqual(rules.get('*'), 'deny', 'section catch-all deny')
                        if section in ('edit', 'read'):
                            self.assertNotEqual(permission.get('*'), 'deny', 'top-level catch-all deny')

    def test_openwork_read_only_roles_use_scalar_file_permissions(self):
        folder = ROOT / 'adapters/openworks/frontmatter'
        for name in ('1c-repository', '1c-git-reviewer'):
            with self.subTest(agent=name):
                permission = source_metadata(folder / (name + '.yml'))['permission']
                self.assertEqual(permission['*'], 'deny')
                self.assertEqual(permission['read'], 'allow')
                self.assertEqual(permission['edit'], 'deny')
                self.assertEqual(permission['grep'], 'allow')
                self.assertLess(list(permission).index('*'), list(permission).index('grep'))
                self.assertLess(list(permission).index('*'), list(permission).index('read'))
                self.assertLess(list(permission).index('*'), list(permission).index('edit'))

    def test_openwork_roles_with_top_level_deny_use_scalar_grep(self):
        folder = ROOT / 'adapters/openworks/frontmatter'
        for path in sorted(folder.glob('*.yml')):
            permission = source_metadata(path)['permission']
            if permission.get('*') == 'deny':
                with self.subTest(agent=path.stem):
                    self.assertIn(permission.get('grep'), ('allow', 'ask', 'deny'))

    def test_installer_selects_latest_build_of_requested_platform_version(self):
        pwsh = shutil.which('pwsh') or shutil.which('powershell')
        self.assertIsNotNone(pwsh, 'PowerShell required')
        with tempfile.TemporaryDirectory(prefix='install_platform_') as td:
            root = Path(td).resolve()
            program_files = root / 'Program Files'
            program_files_x86 = root / 'Program Files (x86)'
            for location, version in (
                (program_files, '8.5.1.1'),
                (program_files, '8.3.270.1'),
                (program_files, '8.3.27.9'),
                (program_files_x86, '8.3.27.10'),
            ):
                exe = location / '1cv8' / version / 'bin/1cv8.exe'
                exe.parent.mkdir(parents=True)
                exe.touch()
            expected = program_files_x86 / '1cv8/8.3.27.10/bin/1cv8.exe'
            env = {**os.environ, 'ProgramFiles': str(program_files),
                   'ProgramW6432': str(program_files), 'ProgramFiles(x86)': str(program_files_x86)}
            for requested, platform in (('8.3.27', str(expected)), ('8.3.28', '')):
                with self.subTest(requested=requested):
                    target = root / requested
                    if requested != '8.3.27':
                        config = target / 'projects/example/src/Configuration.xml'
                        config.parent.mkdir(parents=True)
                        config.write_text(f'<CompatibilityMode>{requested}</CompatibilityMode>', encoding='utf-8')
                    result = subprocess.run(
                        [pwsh, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                         str(ROOT / 'install/install.ps1'), '-Tool', 'openworks', '-Target', str(target)],
                        cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=180,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    settings = (target / '.dev.env').read_text(encoding='utf-8-sig').splitlines()
                    self.assertIn(f'PLATFORM_VERSION={requested}', settings)
                    self.assertIn(f'PLATFORM_PATH={platform}', settings)

            target = root / '8.3.27'
            dev_env = target / '.dev.env'
            incorrect = program_files / '1cv8/8.5.1.1/bin/1cv8.exe'
            dev_env.write_text(f'PLATFORM_VERSION=8.3.27\nPLATFORM_PATH={incorrect}\n', encoding='utf-8-sig')
            before = dev_env.read_bytes()
            update = subprocess.run(
                [pwsh, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                 str(ROOT / 'install/install.ps1'), '-Tool', 'openworks', '-Target', str(target), '-Mode', 'update'],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=180,
            )
            self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
            self.assertIn('8.5.1.1 не соответствует PLATFORM_VERSION=8.3.27', update.stdout)
            self.assertIn('8.3.27.10', update.stdout)
            self.assertEqual(dev_env.read_bytes(), before)

            diagnostic = subprocess.run(
                [sys.executable, str(target / 'scripts/doctor.py'), '--root', str(target), '--no-network'],
                cwd=target, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30,
            )
            warning = '[WARN] PLATFORM_PATH: версия 8.5.1.1 не соответствует PLATFORM_VERSION=8.3.27.'
            self.assertIn(warning, diagnostic.stdout)
            self.assertIn(str(expected), diagnostic.stdout)
            self.assertIn("[..]   LICENSE отсутствует (необязателен в установленном проекте)", diagnostic.stdout)
            self.assertEqual(dev_env.read_bytes(), before)

    def test_real_installs_all_agents(self):
        pwsh = shutil.which('pwsh') or shutil.which('powershell')
        self.assertIsNotNone(pwsh, 'PowerShell required; installed-file tests must not silently skip')
        for tool in PATHS:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory(prefix='yaml_install_') as td:
                result = subprocess.run(
                    [pwsh, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                     str(ROOT / 'install/install.ps1'), '-Tool', tool, '-Target', td],
                    cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8', timeout=180)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                check_installed_agents(ROOT, Path(td), tool)
                # Exercise delivered resolver/module without touching any real repository.
                gate = subprocess.run([sys.executable, str(Path(td) / 'scripts/git_readonly.py'),
                                       'resolve', '--workspace', td,
                                       '--task-url', 'https://git.example.invalid/team/extension/-/issues/731'],
                                      capture_output=True, text=True, encoding='utf-8', timeout=30)
                self.assertEqual(gate.returncode, 1, gate.stdout + gate.stderr)
                self.assertEqual(json.loads(gate.stdout)['status'], 'not_found_in_scope')
                self.assertTrue((Path(td) / 'examples/git-repositories.example.json').is_file())
                # Run the delivered setup module/CLI against disposable profiles.
                setup_test = subprocess.run([sys.executable, str(Path(td) / 'scripts/test_repository_setup.py')],
                                            cwd=td, capture_output=True, text=True, encoding='utf-8', timeout=90)
                self.assertEqual(setup_test.returncode, 0, setup_test.stdout + setup_test.stderr)
                self.assertTrue((Path(td) / 'scripts/set-repository-credentials.ps1').is_file())
                # Verify the read-only workflow and its imports after installation.
                installed_test = Path(td) / 'scripts' / 'test_development_preflight.py'
                preflight = subprocess.run([sys.executable, str(installed_test)], cwd=td,
                                           capture_output=True, text=True, encoding='utf-8', timeout=30)
                self.assertEqual(preflight.returncode, 0, preflight.stdout + preflight.stderr)

    def test_generators_preserve_all_roles_and_valid_fragments(self):
        pwsh = shutil.which('pwsh') or shutil.which('powershell')
        self.assertIsNotNone(pwsh, 'PowerShell required')
        with tempfile.TemporaryDirectory(prefix='agent_generators_') as td:
            repo = Path(td)
            shutil.copytree(ROOT / 'adapters/kilo', repo / 'adapters/kilo')
            (repo / 'adapters/claude/frontmatter').mkdir(parents=True)
            (repo / 'adapters/openworks/frontmatter').mkdir(parents=True)
            (repo / 'install').mkdir()
            for script, tool in [('gen-claude-fm.ps1', 'claude'), ('gen-openworks-fm.ps1', 'openworks')]:
                shutil.copyfile(ROOT / 'install' / script, repo / 'install' / script)
                result = subprocess.run([pwsh, '-NoProfile', '-File', str(repo / 'install' / script)],
                                        capture_output=True, text=True, encoding='utf-8', timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                folder = repo / 'adapters' / tool / 'frontmatter'
                self.assertEqual({p.stem for p in folder.glob('*.yml')}, set(AGENTS))
                for name in AGENTS:
                    fragment = (folder / (name + '.yml')).read_text(encoding='utf-8-sig')
                    self.assertFalse(fragment.lstrip().startswith('---'), (tool, name))
                    meta = yaml.safe_load(fragment)
                    description = source_metadata(repo / 'adapters/kilo/frontmatter' / (name + '.yml'))['description']
                    if tool == 'openworks':
                        description = description.replace('.kilo/agent/', '.opencode/agents/').replace('.kilo/', '.opencode/')
                    self.assertEqual(meta['description'], description)
                    if tool == 'claude':
                        self.assertEqual(meta['name'], name)
                        self.assertTrue(meta['tools'])
                    elif name == '1c-repository':
                        self.assertEqual(meta['permission']['edit'], {'*': 'deny'})
                        self.assertIn('.opencode/agents/1c-repository.md', meta['permission']['read'])



if __name__ == '__main__':
    unittest.main(verbosity=2)
