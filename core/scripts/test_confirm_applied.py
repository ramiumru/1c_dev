#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""safe_apply --confirm-applied: an interrupted apply is closed only by the ACTUAL infobase state.

Fictional fixtures. A stateful fake 1cv8 keeps a "main configuration" and a "database
configuration" per infobase directory: LoadConfigFromFiles writes the main one, UpdateDBCfg copies
it to the database one, DumpConfigToFiles / DumpDBCfg / CREATEINFOBASE /UseTemplate read them.
The real db-verify-applied.ps1 runs through safe_apply.main(). No real 1C platform is started.
"""
import io
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_apply
import repository_support

SCRIPTS = Path(__file__).resolve().parent
TASK = 'TASK-DEMO'
SRC = 'projects/demo/src'
PLAN = SRC + '/CommonModules/Demo/Ext/Module.bsl'
OBJECTS = ['ОбщийМодуль.Demo']
DB_SECRET = 'fixture-db-secret-42'
REPO_USER = 'fixture-repo-user'
REPO_SECRET = 'repo-"quoted"-secret-7'

FAKE_V8 = r'''
import os, sys, time, pathlib, shutil, zipfile
args = sys.argv[1:]
def val(key):
    return args[args.index(key) + 1] if key in args else None
pathlib.Path(os.environ['FAKE_V8_CAPTURE']).open('a', encoding='utf-8').write(repr(args) + '\n')
ib = None
if '/F' in args:
    ib = pathlib.Path(val('/F'))
for a in args:
    if a.startswith('File='):
        ib = pathlib.Path(a[5:].strip('"').rstrip(';'))
main, dbcfg = ib / '.fake-main', ib / '.fake-db'
stage = ('load' if '/LoadConfigFromFiles' in args else 'update' if '/UpdateDBCfg' in args else
         'dump' if '/DumpConfigToFiles' in args else 'dumpdbcfg' if '/DumpDBCfg' in args else
         'create' if 'CREATEINFOBASE' in args else 'other')
temp = 'verify-ib' in str(ib)
mode = os.environ.get('FAKE_V8_' + stage.upper() + ('_TEMP' if temp else ''), 'ok')
hang = float(os.environ.get('FAKE_V8_HANG_SECONDS', '30'))
if stage == 'load':
    src = pathlib.Path(val('/LoadConfigFromFiles'))
    for rel in pathlib.Path(val('-listFile')).read_text(encoding='utf-8-sig').splitlines():
        if rel.strip():
            dst = main / rel.strip(); dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel.strip(), dst)
elif stage == 'update':
    if mode in ('ok', 'hang_applied') and main.exists():
        shutil.copytree(main, dbcfg, dirs_exist_ok=True)
    if mode in ('hang', 'hang_applied'):
        time.sleep(hang)
elif stage == 'dump':
    out = pathlib.Path(val('/DumpConfigToFiles'))
    if main.exists():
        shutil.copytree(main, out, dirs_exist_ok=True)
    if mode == 'drop':
        for f in out.rglob('*.bsl'):
            f.unlink()
elif stage == 'dumpdbcfg':
    with zipfile.ZipFile(val('/DumpDBCfg'), 'w') as z:
        for f in (dbcfg.rglob('*') if dbcfg.exists() else []):
            if f.is_file():
                z.write(f, f.relative_to(dbcfg).as_posix())
elif stage == 'create':
    ib.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(val('/UseTemplate')) as z:
        z.extractall(main)
    (ib / '1Cv8.1CD').write_bytes(b'fake')
if val('/Out'):
    pathlib.Path(val('/Out')).write_text('', encoding='utf-8-sig')
if val('/DumpResult'):
    pathlib.Path(val('/DumpResult')).write_text('0', encoding='utf-8')
sys.exit(0)
'''


def _skill_source(name):
    path = SCRIPTS.parent / 'skills' / name / 'scripts' / f'{name}.ps1'
    if not path.exists():  # installed layout
        path = safe_apply.find_skills_dir(SCRIPTS.parent) / name / 'scripts' / f'{name}.ps1'
    return path


def _processes_referring(needle):
    found = []
    for proc in Path('/proc').iterdir():
        if proc.name.isdigit():
            try:
                line = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace')
            except OSError:
                continue
            if needle in line and str(os.getpid()) != proc.name:
                found.append(int(proc.name))
    return found


@unittest.skipIf(os.name == 'nt', 'fake 1cv8 is a POSIX script')
@unittest.skipUnless(shutil.which('pwsh'), 'PowerShell 7 required')
class ConfirmAppliedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        bin_dir = self.root / 'Program Files/1cv8/8.3.27.1111/bin'
        bin_dir.mkdir(parents=True)
        fake = bin_dir / '1cv8'
        fake.write_text('#!' + sys.executable + '\n' + FAKE_V8, encoding='utf-8')
        fake.chmod(0o755)
        self.ib = self.root / 'demo-base'
        self.ib.mkdir()
        self.db = {'id': 'demo-test', 'type': 'file', 'path': str(self.ib), 'environment': 'test',
                   'password_mode': 'env', 'username': 'fixture-user', 'password_env': 'DEMO_DB_PASSWORD',
                   'configSrc': SRC, 'v8path': str(fake),
                   'repository': {'enabled': True, 'path': 'http://repo.invalid/demo_repo', 'environment': 'dev',
                                  'allow_write': True, 'binding_confirmed': True, 'username_env': 'DEMO_REPO_USER',
                                  'password_mode': 'env', 'password_env': 'DEMO_REPO_PASSWORD'}}
        self._save_profile()
        for skill in ('db-load-xml', 'db-update', safe_apply.VERIFY_SKILL):
            dst = self.root / '.kilo/skills' / skill / 'scripts' / f'{skill}.ps1'
            dst.parent.mkdir(parents=True)
            shutil.copyfile(_skill_source(skill), dst)
        self._write(PLAN, '// fixture module v2\r\nПроцедура Демо() КонецПроцедуры\r\n')
        self._write(f'specs/{TASK}/03_solution_spec.md', '# spec\n')
        self._write(f'specs/{TASK}/06_change_report.md', '## Изменённые файлы\n- ' + PLAN + '\n')
        self._write(f'pilot-control/{TASK}/review.md', 'verdict: approved\n')
        self.capture = self.root / 'v8-calls.txt'
        self.env = patch.dict(os.environ, {'PWSH': shutil.which('pwsh'), 'TEMP': str(self.root / 'tmp'),
                                           'FAKE_V8_CAPTURE': str(self.capture), 'DEMO_DB_PASSWORD': DB_SECRET,
                                           'DEMO_REPO_USER': REPO_USER, 'DEMO_REPO_PASSWORD': REPO_SECRET})
        (self.root / 'tmp').mkdir()
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self._kill_leftovers)
        self.capture_receipt = self._receipt('20261101T000000000000Z-0001', {
            'operation': 'lock', 'state': 'succeeded', 'objects': OBJECTS, 'acquired_now': OBJECTS,
            'lock_kind': 'acquire', 'started_at': '2026-11-01T00:00:00+00:00'})

    # --- fixture helpers ------------------------------------------------------------------
    def _write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def _save_profile(self):
        (self.root / '.v8-project.json').write_text(json.dumps({'databases': [self.db]}), encoding='utf-8')

    def _repo_db(self):
        return repository_support.profile(self.root, 'demo-test', 'commit')

    def _receipt(self, stamp, entry):
        path = self.root / 'pilot-control' / TASK / 'repository' / stamp / 'receipt.json'
        path.parent.mkdir(parents=True)
        entry = dict({'db': 'demo-test', 'profile_hash': repository_support.fingerprint(self._repo_db())}, **entry)
        path.write_text(json.dumps(entry, ensure_ascii=False), encoding='utf-8')
        return path

    def _kill_leftovers(self):
        for pid in _processes_referring(str(self.ib)):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def _wait_gone(self, seconds=20):
        end = time.monotonic() + seconds
        while _processes_referring(str(self.ib)) and time.monotonic() < end:
            time.sleep(0.2)
        self.assertEqual(_processes_referring(str(self.ib)), [])

    def _infobase_state(self, main=True, db=True):
        """What a load (main) and an update (db) leave in the fake infobase."""
        for flag, name in ((main, '.fake-main'), (db, '.fake-db')):
            if flag:
                dst = self.ib / name / PLAN[len(SRC) + 1:]
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / PLAN, dst)

    def _interrupted_run(self, task=TASK, scope=True, load='succeeded'):
        """Journal of a run whose load is confirmed and whose update was killed mid-stage."""
        journal = safe_apply.ApplyJournal(self.root, task, 'demo-test')
        recorded = safe_apply.run_scope(self.root, task, self._repo_db(), SRC, [PLAN]) if scope else None
        journal.begin_run(recorded)
        journal.start('db-load-xml', 540)
        if load == 'succeeded':
            journal.finish(0, 'platform-started')
            journal.start('db-update', 540)  # runner killed: outcome stays "started"
        return journal

    def run_safe_apply(self, extra=(), guard=0, **modes):
        argv = ['safe_apply.py', '--task', TASK, '--db', 'demo-test', '--project-root', str(self.root), *extra]
        out, err = io.StringIO(), io.StringIO()
        env = {f'FAKE_V8_{k.upper()}': v for k, v in modes.items()}
        with patch.dict(os.environ, env), patch.object(sys, 'argv', argv), \
             patch.object(safe_apply, 'run_guard', return_value=guard), redirect_stdout(out), redirect_stderr(err):
            code = safe_apply.main()
        return code, out.getvalue() + err.getvalue()

    def confirm(self, **kw):
        return self.run_safe_apply(('--confirm-applied',), **kw)

    def calls(self):
        return self.capture.read_text(encoding='utf-8').splitlines() if self.capture.exists() else []

    def journal_run(self):
        data = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))
        return data['runs'][-1]

    def publication(self):
        return repository_support.check_publication_evidence(self.root, TASK, self._repo_db(), OBJECTS, False)

    def assertBlocked(self, code, output, text):
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn(text, output)
        self.assertNotIn('resolution', self.journal_run())
        self.assertFalse((self.root / 'pilot-control' / TASK / 'repository' / 'apply.json').exists())
        with self.assertRaisesRegex(ValueError, 'unfinished apply'):
            self.publication()

    # --- the scenario ---------------------------------------------------------------------
    def test_interrupted_update_is_confirmed_without_reload_or_update(self):
        import safe_repository
        # real interrupted apply: load confirmed, UpdateDBCfg applied the change, shell timeout killed it
        with patch.object(safe_repository, 'before_apply', return_value=None), \
             patch.object(safe_apply, 'stage_timeout_seconds', return_value=3):
            code, output = self.run_safe_apply(update='hang_applied', hang_seconds='5')
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        with self.assertRaisesRegex(ValueError, 'unfinished apply'):
            self.publication()
        self._wait_gone()
        before = len(self.calls())
        code, output = self.confirm()
        self.assertEqual(code, 0, output)
        new = self.calls()[before:]
        self.assertFalse(any('/LoadConfigFromFiles' in c or '/UpdateDBCfg' in c for c in new), new)
        self.assertEqual(sum('/DumpConfigToFiles' in c for c in new), 2)
        self.assertEqual(sum('/DumpDBCfg' in c for c in new), 1)
        self.assertEqual(sum('CREATEINFOBASE' in c for c in new), 1)
        run = self.journal_run()
        self.assertEqual(run['resolution']['method'], 'platform-verified-after-interrupted-apply')
        self.assertEqual(run['verifications'][-1]['state'], 'verified')
        apply = json.loads((self.root / 'pilot-control' / TASK / 'repository' / 'apply.json').read_text(encoding='utf-8'))
        self.assertEqual(apply['confirmation']['run_id'], run['run_id'])
        self.assertEqual(apply['method'], 'platform-verified-after-interrupted-apply')
        self.assertIn('confirmed after interrupted run', self.publication())
        with self.assertRaisesRegex(ValueError, 'fresh diff'):  # diff → помещение: a fresh diff is still required
            repository_support.find_diff_receipt(self.root, TASK, self._repo_db(), OBJECTS)
        self.assertEqual(safe_apply.unresolved_for_database(self.root, 'demo-test'), [])
        evidence = self.root / run['resolution']['evidence']
        texts = [output] + [p.read_text(encoding='utf-8', errors='replace') for p in evidence.rglob('*') if p.is_file()]
        for secret in (DB_SECRET, REPO_SECRET, REPO_SECRET.replace('"', '""'), REPO_USER):
            self.assertFalse(any(secret in t for t in texts), secret)

    def test_database_configuration_without_the_change_blocks(self):
        self._infobase_state(main=True, db=False)      # loaded, UpdateDBCfg never applied it
        self._interrupted_run()
        code, output = self.confirm()
        self.assertBlocked(code, output, 'не совпадает с исходником в db')
        self.assertEqual(self.journal_run()['verifications'][-1]['state'], 'not_verified')

    def test_main_configuration_missing_the_module_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm(dump='drop')       # incomplete dump: the module is not there
        self.assertBlocked(code, output, 'нет в выгрузке')

    def test_live_process_of_the_infobase_blocks_before_platform(self):
        import subprocess
        self._infobase_state()
        self._interrupted_run()
        holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', '/F', str(self.ib)])
        self.addCleanup(holder.kill)
        before = len(self.calls())
        code, output = self.confirm()
        self.assertBlocked(code, output, 'refers to this infobase')
        self.assertEqual(self.calls()[before:], [])

    def test_changed_profile_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        self.db['path'] = str(self.root / 'other-base')
        (self.root / 'other-base').mkdir()
        self._save_profile()
        code, output = self.confirm()
        self.assertBlocked(code, output, 'профиль базы/хранилища отличается')
        self.assertEqual(self.calls(), [])

    def test_changed_source_after_the_run_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        self._write(PLAN, '// fixture module v3\n')
        code, output = self.confirm()
        self.assertBlocked(code, output, 'изменены: ' + PLAN)
        self.assertEqual(self.calls(), [])

    def test_changed_review_after_the_run_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        self._write(f'pilot-control/{TASK}/review.md', 'verdict: approved (edited)\n')
        code, output = self.confirm()
        self.assertBlocked(code, output, 'review.md')

    def test_widened_scope_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        extra = SRC + '/CommonModules/Other/Ext/Module.bsl'
        self._write(extra, '// other\n')
        self._write(f'specs/{TASK}/06_change_report.md', f'## Изменённые файлы\n- {PLAN}\n- {extra}\n')
        code, output = self.confirm()
        self.assertBlocked(code, output, 'состав файлов/объектов задачи отличается')

    def test_released_capture_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        self._receipt('20261102T000000000000Z-0002', {'operation': 'unlock', 'state': 'succeeded',
                                                       'objects': OBJECTS, 'result': {'unlocked': OBJECTS}})
        code, output = self.confirm()
        self.assertBlocked(code, output, 'not held by this task')

    def test_failed_guard_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm(guard=1)
        self.assertBlocked(code, output, 'guard не пройден')

    def test_unconfirmed_load_blocks(self):
        self._infobase_state()
        self._interrupted_run(load='started')
        code, output = self.confirm()
        self.assertBlocked(code, output, 'загрузка прогона')

    def test_run_of_another_task_blocks(self):
        self._infobase_state()
        for rel, text in ((f'specs/TASK-OTHER/06_change_report.md', '## Изменённые файлы\n- ' + PLAN + '\n'),
                          (f'specs/TASK-OTHER/03_solution_spec.md', '# spec\n'),
                          (f'pilot-control/TASK-OTHER/review.md', 'verdict: approved\n')):
            self._write(rel, text)
        self._interrupted_run(task='TASK-OTHER')
        code, output = self.confirm()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('задачи TASK-OTHER', output)
        self.assertEqual(self.calls(), [])

    def test_publication_after_confirmation_still_checks_profile_and_sources(self):
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm()
        self.assertEqual(code, 0, output)
        self._write(PLAN, '// edited after confirmation\n')
        with self.assertRaisesRegex(ValueError, 'changed after apply'):
            self.publication()

    def test_legacy_run_uses_the_lock_refresh_receipt_of_the_same_call(self):
        self._infobase_state()
        refresh = self._receipt('20261103T000000000000Z-0003', {
            'operation': 'lock', 'state': 'succeeded', 'objects': OBJECTS, 'acquired_now': [],
            'lock_kind': 'refresh', 'refresh_of': str(self.capture_receipt),
            'lock_assessment': 'refresh_confirmed', 'started_at': '2026-11-03T00:00:00+00:00'})
        self._interrupted_run(scope=False)              # written by a Harness without scope recording
        code, output = self.confirm()
        self.assertEqual(code, 0, output)
        apply = json.loads((self.root / 'pilot-control' / TASK / 'repository' / 'apply.json').read_text(encoding='utf-8'))
        self.assertIn(refresh.parent.name, apply['confirmation']['scope_basis'])

    def test_legacy_run_without_any_record_of_its_profile_blocks(self):
        self._infobase_state()
        self._interrupted_run(scope=False)
        code, output = self.confirm()
        self.assertBlocked(code, output, 'без scope')

    def test_nothing_to_confirm(self):
        code, output = self.confirm()
        self.assertEqual(code, 2, output)
        self.assertIn('подтверждать нечего', output)


if __name__ == '__main__':
    unittest.main()
