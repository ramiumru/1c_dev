#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Шаги оператора выполняются только из его терминала (operator_confirm.py).

Через штатные точки входа (отдельный процесс, как запускает агент):
- без консольного ввода --resolve-unknown-outcome, --baseline confirmed, --reconcile,
  --existing-change и repository_setup save с привязкой/записью отклоняются (exit 7),
  журнал, блокировка и профиль не меняются;
- сокращённые имена флагов не принимаются (маски прав сравнивают точные имена);
- в псевдотерминале (POSIX) с верным кодом шаг выполняется и записывает confirmed_by,
  с неверным — отклоняется.
Фикстуры вымышленные; 1С не запускается.
"""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import operator_confirm  # noqa: E402
import safe_apply  # noqa: E402
import safe_repository  # noqa: E402

TASK = 'TASK-OPS'
PLAN = 'projects/demo/src/CommonModules/Demo/Ext/Module.bsl'
HAS_PTY = os.name != 'nt'


STDIN_KINDS = ('nul', 'pipe', 'file')
PROMPT = 'Введите код'


def run_agent(script, args, cwd, stdin_kind='nul'):
    """Run a Harness script as an agent tool does: stdin is NUL (DEVNULL), a pipe or a regular
    file — never a console. Returns (code, stdout, stderr)."""
    cmd = [sys.executable, str(SCRIPTS / script), *args]
    kwargs = dict(cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)
    if stdin_kind == 'nul':
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, **kwargs)
    elif stdin_kind == 'pipe':
        r = subprocess.run(cmd, input='ABC123\n', **kwargs)     # a guessed code on a pipe is not typing
    else:
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as answer:
            answer.write('ABC123\n')
        try:
            with open(answer.name, encoding='utf-8') as stream:
                r = subprocess.run(cmd, stdin=stream, **kwargs)
        finally:
            os.unlink(answer.name)
    return r.returncode, r.stdout, r.stderr


def run_cli(script, args, cwd, tty_answer=None):
    """Run a Harness script as an agent does (stdin not a console) or, with tty_answer, in a
    pseudo-terminal where the 'operator' types tty_answer(code)."""
    cmd = [sys.executable, str(SCRIPTS / script), *args]
    if tty_answer is None:
        code, out, err = run_agent(script, args, cwd)
        return code, out + err
    import pty
    master, slave = pty.openpty()
    p = subprocess.Popen(cmd, cwd=cwd, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.close(slave)
    err = bytearray()
    def pump():
        for chunk in iter(lambda: p.stderr.read(1), b''):
            err.extend(chunk)
    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    end = time.monotonic() + 30
    code = None
    while time.monotonic() < end and p.poll() is None:
        m = re.search(r'Введите код ([0-9A-F]{6})', err.decode('utf-8', 'replace'))
        if m:
            code = m.group(1)
            os.write(master, (tty_answer(code) + '\n').encode())
            break
        time.sleep(0.05)
    out = p.stdout.read().decode('utf-8', 'replace')
    p.wait(timeout=60)
    reader.join(timeout=5)
    os.close(master)
    return p.returncode, out + err.decode('utf-8', 'replace')


class InteractiveDetection(unittest.TestCase):
    """NUL, pipes and regular files are never interactive (on Windows NUL passes isatty())."""

    def test_nul_device(self):
        with open(os.devnull, encoding='utf-8') as stream:
            self.assertFalse(operator_confirm._interactive(stream))

    def test_pipe(self):
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(read_fd, encoding='utf-8') as stream:
                self.assertFalse(operator_confirm._interactive(stream))
        finally:
            os.close(write_fd)

    def test_regular_file(self):
        with tempfile.TemporaryFile('w+', encoding='utf-8') as stream:
            self.assertFalse(operator_confirm._interactive(stream))

    def test_isatty_alone_is_not_trusted(self):
        # the Windows trap, portable: a stream that claims isatty() on a non-console handle
        class ClaimsTty(io.TextIOWrapper):
            def isatty(self):
                return True
        with open(os.devnull, 'rb') as raw:
            stream = ClaimsTty(raw, encoding='utf-8')
            try:
                self.assertTrue(stream.isatty())
                self.assertFalse(operator_confirm._interactive(stream))
            finally:
                stream.detach()

    def test_closed_or_missing_stream(self):
        self.assertFalse(operator_confirm._interactive(io.StringIO('x')))   # no file descriptor

    @unittest.skipUnless(os.name == 'nt', 'Windows console API')
    def test_windows_nul_is_a_character_device_but_not_a_console(self):
        with open('NUL', encoding='utf-8') as stream:
            self.assertTrue(stream.isatty())                    # the trap: isatty() says yes
            self.assertFalse(operator_confirm._windows_console(stream.fileno()))

    @unittest.skipUnless(HAS_PTY, 'pseudo-terminal: POSIX only')
    def test_posix_terminal_is_interactive(self):
        import pty
        master, slave = pty.openpty()
        try:
            with os.fdopen(slave, encoding='utf-8', closefd=False) as stream:
                self.assertTrue(operator_confirm._interactive(stream))
        finally:
            os.close(slave)
            os.close(master)


class RequireUnit(unittest.TestCase):
    def test_non_interactive_is_refused(self):
        with patch.object(operator_confirm, '_interactive', return_value=False):
            with self.assertRaisesRegex(operator_confirm.NotConfirmed, 'своём терминале'):
                operator_confirm.require('x')

    def test_code_must_match(self):
        with patch.object(operator_confirm, '_interactive', return_value=True), \
             patch.object(operator_confirm.secrets, 'token_hex', return_value='abc123'), redirect_stderr(io.StringIO()):
            with patch.object(operator_confirm, '_read_line', return_value='ABC124'), \
                 self.assertRaises(operator_confirm.NotConfirmed):
                operator_confirm.require('x')
            with patch.object(operator_confirm, '_read_line', return_value=' abc123 '):
                record = operator_confirm.require('x', ['detail'])
        self.assertEqual(record['by'], 'operator-terminal')


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        fake = self.root / 'Program Files/1cv8/8.3.27.1111/bin/1cv8'
        fake.parent.mkdir(parents=True)
        fake.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        fake.chmod(0o755)
        (self.root / 'ib').mkdir()
        self.db = {'id': 'demo-test', 'type': 'file', 'path': str(self.root / 'ib'), 'environment': 'test',
                   'password_mode': 'none', 'configSrc': 'projects/demo/src', 'v8path': str(fake),
                   'repository': {'enabled': True, 'path': 'http://repo.invalid/demo', 'environment': 'dev',
                                  'allow_write': False, 'binding_confirmed': False,
                                  'username_env': 'OPS_REPO_USER', 'password_mode': 'env',
                                  'password_env': 'OPS_REPO_PASSWORD'}}
        self.profile = self.root / '.v8-project.json'
        self.profile.write_text(json.dumps({'databases': [self.db]}), encoding='utf-8')
        module = self.root / PLAN
        module.parent.mkdir(parents=True)
        module.write_text('// demo', encoding='utf-8')
        report = self.root / 'specs' / TASK / '06_change_report.md'
        report.parent.mkdir(parents=True)
        report.write_text('## Изменённые файлы\n- ' + PLAN + '\n', encoding='utf-8')
        env = patch.dict(os.environ, {'OPS_REPO_USER': 'fixture-user', 'OPS_REPO_PASSWORD': 'fixture-pass',
                                      'TEMP': str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def pending_run(self):
        journal = safe_apply.ApplyJournal(self.root, TASK, 'demo-test')
        journal.begin_run()
        journal.start('db-load-xml', 540)          # outcome never confirmed
        return safe_apply.journal_path(self.root, TASK, 'demo-test')

    def held_database(self):
        """A database lock left by a stopped holder (record + lock, no live process)."""
        code = ('import os, sys; sys.path.insert(0, sys.argv[1]); import safe_repository\n'
                f'h = safe_repository.database_hold(sys.argv[2], "demo-test", "{TASK}", "fixture")\n'
                'h.__enter__(); os._exit(0)\n')
        subprocess.run([sys.executable, '-c', code, str(SCRIPTS), str(self.root)], check=True)
        return sorted((self.root / 'pilot-control' / TASK / 'repository-holds').glob('*/receipt.json'))[-1]


class AgentRoute(Fixture):
    """stdin is not a console: the steps are refused before any change."""

    def assertRefusedWithoutPrompt(self, code, out, err):
        self.assertEqual(code, safe_apply.OPERATOR_EXIT, out + err)
        self.assertNotIn(PROMPT, err)
        self.assertNotIn(PROMPT, out)
        self.assertIn('своём терминале', out + err)

    def test_every_non_console_input_is_refused_without_a_prompt(self):
        journal = self.pending_run()
        record = self.held_database()
        steps = [
            ('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                               '--resolve-unknown-outcome', 'checked by the agent itself']),
            ('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                               '--baseline', 'confirmed']),
            ('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                               '--confirm-applied', '--baseline', 'confirmed']),
            ('safe_repository.py', ['--project-root', str(self.root), '--reconcile', str(record),
                                    '--reason', 'agent says nothing runs']),
        ]
        journal_before, profile_before = journal.read_bytes(), self.profile.read_bytes()
        for kind in STDIN_KINDS:
            for script, args in steps:
                with self.subTest(stdin=kind, step=args[-2:]):
                    code, out, err = run_agent(script, args, self.root, kind)
                    if script == 'safe_repository.py':
                        self.assertEqual(code, 7, out + err)
                        self.assertNotIn(PROMPT, err)
                    else:
                        self.assertRefusedWithoutPrompt(code, out, err)
                    self.assertEqual(journal.read_bytes(), journal_before)
                    self.assertEqual(self.profile.read_bytes(), profile_before)
                    self.assertEqual(safe_repository.db_lock_holder(self.root, 'demo-test')['receipt'], str(record))

    def test_resolve_unknown_outcome(self):
        journal = self.pending_run()
        before = journal.read_bytes()
        code, out = run_cli('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                                              '--resolve-unknown-outcome', 'checked by the agent itself'], self.root)
        self.assertEqual(code, safe_apply.OPERATOR_EXIT, out)
        self.assertIn('своём терминале', out)
        self.assertEqual(journal.read_bytes(), before)

    def test_baseline_confirmed(self):
        code, out = run_cli('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                                              '--baseline', 'confirmed'], self.root)
        self.assertEqual(code, safe_apply.OPERATOR_EXIT, out)
        self.assertNotIn('preflight guard', out)                 # refused before guard and any stage
        self.assertFalse(safe_apply.journal_path(self.root, TASK, 'demo-test').exists())

    def test_baseline_confirmed_with_confirm_applied(self):
        journal = self.pending_run()
        before = journal.read_bytes()
        code, out = run_cli('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                                              '--confirm-applied', '--baseline', 'confirmed'], self.root)
        self.assertEqual(code, safe_apply.OPERATOR_EXIT, out)
        self.assertNotIn('preflight guard', out)                 # before the guard and any platform step
        self.assertEqual(journal.read_bytes(), before)           # no verification attempt, no resolution
        self.assertFalse((self.root / 'pilot-control' / TASK / 'repository-holds').exists())

    def test_abbreviated_options_are_not_accepted(self):
        self.pending_run()
        for flag in ('--resolve-unknown', '--resolve', '--base'):
            code, out = run_cli('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                                                  flag, 'confirmed'], self.root)
            self.assertEqual(code, 2, (flag, out))
        code, out = run_cli('safe_repository.py', ['--project-root', str(self.root), '--reconc', 'x/receipt.json',
                                                   '--reason', 'agent says nothing runs'], self.root)
        self.assertEqual(code, 2, out)

    def test_reconcile(self):
        record = self.held_database()
        code, out = run_cli('safe_repository.py', ['--project-root', str(self.root), '--reconcile', str(record),
                                                   '--reason', 'agent says nothing runs'], self.root)
        self.assertEqual(code, 7, out)
        self.assertEqual(safe_repository.db_lock_holder(self.root, 'demo-test')['receipt'], str(record))

    def test_existing_change(self):
        code, out = run_cli('safe_repository.py', ['--project-root', str(self.root), '--db', 'demo-test',
                                                   '--operation', 'commit', '--objects', 'ОбщийМодуль.Demo',
                                                   '--intent', 'publish', '--summary', 'x', '--existing-change'], self.root)
        self.assertEqual(code, 7, out)
        self.assertFalse((self.root / 'pilot-control').exists())

    def setup_args(self, *extra):
        return ['--db', 'demo-test', '--repository-path', 'http://repo.invalid/demo', '--repository-environment', 'dev',
                '--username-env', 'OPS_REPO_USER', '--password-env', 'OPS_REPO_PASSWORD', *extra]

    def test_repository_setup_binding_and_write(self):
        for flags in (['--binding-confirmed', 'yes'], ['--binding-confirmed', 'yes', '--allow-write', 'yes']):
            for kind in STDIN_KINDS:
                with self.subTest(flags=flags, stdin=kind):
                    code, out, err = run_agent('repository_setup.py', ['plan'] + self.setup_args(*flags), self.root, kind)
                    self.assertEqual(code, 0, out + err)           # planning is allowed
                    token = json.loads(out)['approval_token']      # stdout is exactly one JSON document
                    before = self.profile.read_bytes()
                    code, out, err = run_agent('repository_setup.py',
                                               ['save'] + self.setup_args(*flags, '--approve', token), self.root, kind)
                    self.assertEqual(code, 7, out + err)
                    report = json.loads(out)
                    self.assertEqual((report['status'], report['operator_required']), ('blocked', True))
                    self.assertNotIn(PROMPT, err)                  # no code was offered
                    self.assertNotIn(PROMPT, out)
                    self.assertEqual(self.profile.read_bytes(), before)
                    self.assertFalse((self.root / 'logs' / 'repository-setup').exists())

    def test_repository_setup_without_attestation_still_saves(self):
        code, out = run_cli('repository_setup.py', ['plan'] + self.setup_args('--repository-environment', 'test'), self.root)
        token = json.loads(out[out.index('{'):])['approval_token']
        code, out = run_cli('repository_setup.py', ['save'] + self.setup_args('--repository-environment', 'test',
                                                                              '--approve', token), self.root)
        self.assertEqual(code, 0, out)


@unittest.skipUnless(HAS_PTY, 'pseudo-terminal: POSIX only')
class OperatorRoute(Fixture):
    """The same entry points in the operator's terminal."""

    def test_reconcile_with_the_right_code(self):
        record = self.held_database()
        code, out = run_cli('safe_repository.py', ['--project-root', str(self.root), '--reconcile', str(record),
                                                   '--reason', 'operator: no 1cv8, no runner'], self.root,
                            tty_answer=lambda c: c)
        self.assertEqual(code, 0, out)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        entry = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual(entry['reconciliations'][-1]['confirmed_by']['by'], 'operator-terminal')

    def test_reconcile_with_a_wrong_code(self):
        record = self.held_database()
        code, out = run_cli('safe_repository.py', ['--project-root', str(self.root), '--reconcile', str(record),
                                                   '--reason', 'operator: no 1cv8, no runner'], self.root,
                            tty_answer=lambda c: '000000')
        self.assertEqual(code, 7, out)
        self.assertIsNotNone(safe_repository.db_lock_holder(self.root, 'demo-test'))

    def test_resolve_unknown_outcome(self):
        journal = self.pending_run()
        code, out = run_cli('safe_apply.py', ['--task', TASK, '--db', 'demo-test', '--project-root', str(self.root),
                                              '--resolve-unknown-outcome', 'operator: no 1cv8, configs compared'],
                            self.root, tty_answer=lambda c: c)
        run = json.loads(journal.read_text(encoding='utf-8'))['runs'][-1]
        self.assertEqual(run['resolution']['confirmed_by']['by'], 'operator-terminal', out)

    def test_repository_setup_binding(self):
        args = ['--db', 'demo-test', '--repository-path', 'http://repo.invalid/demo', '--repository-environment', 'dev',
                '--username-env', 'OPS_REPO_USER', '--password-env', 'OPS_REPO_PASSWORD', '--binding-confirmed', 'yes']
        code, out = run_cli('repository_setup.py', ['plan'] + args, self.root)
        token = json.loads(out[out.index('{'):])['approval_token']
        code, out = run_cli('repository_setup.py', ['save'] + args + ['--approve', token], self.root,
                            tty_answer=lambda c: c)
        self.assertEqual(code, 0, out)
        saved = json.loads(self.profile.read_text(encoding='utf-8'))['databases'][0]['repository']
        self.assertIs(saved['binding_confirmed'], True)
        report = json.loads(out[out.index('{'):out.rindex('}') + 1])
        self.assertEqual(report['operator_confirmation']['by'], 'operator-terminal')
        audit = (self.root / 'logs' / 'repository-setup' / 'operator-confirmations.jsonl').read_text(encoding='utf-8')
        entry = json.loads(audit.splitlines()[-1])
        self.assertEqual((entry['db'], entry['status'], entry['changes']),
                         ('demo-test', 'saved', {'repository.binding_confirmed': True}))
        self.assertNotIn('operator', json.dumps(saved))          # never inside the profile (fingerprint)


if __name__ == '__main__':
    unittest.main(verbosity=1)
