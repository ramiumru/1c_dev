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
import test_apply_batch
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
out_text, dump_result, exit_code = '', '0', 0
if stage == 'load':
    src = pathlib.Path(val('/LoadConfigFromFiles'))
    if mode == 'hang':
        time.sleep(hang)
    if '-updateConfigDumpInfo' in args:            # the platform rewrites the service file in -ConfigDir
        (src / 'ConfigDumpInfo.xml').write_text('<ConfigDumpInfo updated="by-load"/>', encoding='utf-8')
    tamper = os.environ.get('FAKE_V8_TAMPER')       # the working file is edited during the load ...
    original = pathlib.Path(tamper).read_bytes() if tamper else None
    if tamper:
        pathlib.Path(tamper).write_bytes(b'// tampered while the platform was loading\n')
    for rel in pathlib.Path(val('-listFile')).read_text(encoding='utf-8-sig').splitlines():
        if rel.strip():
            dst = main / rel.strip(); dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel.strip(), dst)  # what the loader saw under the actual -ConfigDir
    if tamper:
        pathlib.Path(tamper).write_bytes(original)   # ... and put back before safe_apply re-reads it
elif stage == 'update':
    if mode in ('ok', 'hang_applied') and main.exists():
        shutil.copytree(main, dbcfg, dirs_exist_ok=True)
    if mode in ('hang', 'hang_applied'):
        time.sleep(hang)
elif stage == 'dump':
    if mode == 'hang':
        time.sleep(hang)
    if mode == 'orphan':
        import signal
        os.kill(os.getppid(), signal.SIGKILL)     # the PowerShell runner crashes ...
        for fd in (0, 1, 2):
            os.close(fd)                          # ... the Designer detaches and keeps running
        time.sleep(hang)
        sys.exit(0)
    out = pathlib.Path(val('/DumpConfigToFiles'))
    if main.exists():
        shutil.copytree(main, out, dirs_exist_ok=True)
    if mode == 'drop':
        for f in out.rglob('*.bsl'):
            f.unlink()
    if mode == 'repo_conn':      # the dump went on but the repository connection failed
        out_text = 'Соединение с хранилищем конфигурации не установлено\n'
    if mode == 'auth_out':       # a line the skill does not classify; exit 0, /DumpResult 0
        out_text = 'Ошибка аутентификации пользователя хранилища конфигурации\n'
    if mode == 'auth_repo':      # TASK-123125847 as the installer saw it: exit 0, /DumpResult 0,
        out_text = ('Authentication error!\n'    # files dumped, ok=false / completed=false
                    'Соединение с хранилищем конфигурации не установлено\n')
    if mode == 'auth_en_upper':  # the skill does not classify it: its report says completed=true
        out_text = 'AUTHENTICATION ERROR!\n'
    if mode == 'incomplete':     # files were written, the step did not complete
        dump_result, exit_code = '1', 1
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
    pathlib.Path(val('/Out')).write_text(out_text, encoding='utf-8-sig')
if val('/DumpResult'):
    pathlib.Path(val('/DumpResult')).write_text(dump_result, encoding='utf-8')
sys.exit(exit_code)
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
        self._write_sdd(TASK)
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
    def _write_sdd(self, task, files=(PLAN,)):
        """Approved spec, change report and independent review that the real applier_guard accepts."""
        from scope_hash import compute_scope_hash
        body = ('# Spec\n\n## Границы изменения\nТолько модуль Demo.\n\n## Затрагиваемые файлы\n'
                + ''.join(f'- {f}\n' for f in files))
        h = compute_scope_hash(body)
        self._write(f'specs/{task}/03_solution_spec.md',
                    '```yaml\nstatus: approved\nrisk: low\napproved_by: user\napproved_at: 2026-11-20T10:00:00+03:00\n'
                    f'spec_version: 1\nscope_hash: {h}\n```\n' + body)
        self._write(f'specs/{task}/06_change_report.md', f'```yaml\nspec_version: 1\nscope_hash: {h}\n```\n'
                    '## Изменённые файлы\n' + ''.join(f'- {f}\n' for f in files))
        import review_fingerprint
        content = review_fingerprint.compute(self.root, list(files))
        self._write(f'pilot-control/{task}/review.md', '```yaml\nverdict: approved\nreviewed_by: 1c-reviewer\n'
                    f'reviewed_at: 2026-11-20T11:00:00+03:00\nspec_version: 1\nscope_hash: {h}\n'
                    f'content_hash: {content}\n```\n')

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
        """guard=None runs the real applier_guard against the SDD fixture."""
        argv = ['safe_apply.py', '--task', TASK, '--db', 'demo-test', '--project-root', str(self.root), *extra]
        out, err = io.StringIO(), io.StringIO()
        env = {f'FAKE_V8_{k.upper()}': v for k, v in modes.items()}
        from contextlib import nullcontext
        guard_patch = nullcontext() if guard is None else patch.object(safe_apply, 'run_guard', return_value=guard)
        with patch.dict(os.environ, env), patch.object(sys, 'argv', argv), \
             guard_patch, redirect_stdout(out), redirect_stderr(err):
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
             patch.object(safe_apply, 'stage_timeout_seconds', return_value=3), \
             test_apply_batch.lose_update_runner():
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
        self.assertEqual(sum('/DumpConfigToFiles' in c for c in new), 1)     # one point dump of the main configuration
        self.assertEqual(len(new), 1, new)
        run = self.journal_run()
        self.assertEqual(run['resolution']['method'], safe_apply.CONFIRM_METHOD)
        self.assertEqual(run['verifications'][-1]['state'], 'verified')
        apply = json.loads((self.root / 'pilot-control' / TASK / 'repository' / 'apply.json').read_text(encoding='utf-8'))
        self.assertEqual(apply['confirmation']['run_id'], run['run_id'])
        self.assertEqual(apply['method'], safe_apply.CONFIRM_METHOD)
        self.assertIn('confirmed after interrupted run', self.publication())
        with self.assertRaisesRegex(ValueError, 'fresh diff'):  # diff → помещение: a fresh diff is still required
            repository_support.find_diff_receipt(self.root, TASK, self._repo_db(), OBJECTS)
        self.assertEqual(safe_apply.unresolved_for_database(self.root, 'demo-test'), [])
        # confirm-applied -> fresh diff -> publication: a diff run after apply.json is accepted
        time.sleep(0.01)
        diff = self._receipt('29991231T000000000000Z-0009', {'operation': 'diff', 'state': 'succeeded',
                                                              'objects': OBJECTS, 'repository_version': 7})
        (diff.parent / 'report.txt').write_text('diff', encoding='utf-8')
        self.assertEqual(repository_support.find_diff_receipt(self.root, TASK, self._repo_db(), OBJECTS), str(diff))
        repository_support.find_lock_receipt(self.root, TASK, self._repo_db(), OBJECTS)
        self.assertIn('confirmed after interrupted run', self.publication())
        evidence = self.root / run['resolution']['evidence']
        texts = [output] + [p.read_text(encoding='utf-8', errors='replace') for p in evidence.rglob('*') if p.is_file()]
        for secret in (DB_SECRET, REPO_SECRET, REPO_SECRET.replace('"', '""'), REPO_USER):
            self.assertFalse(any(secret in t for t in texts), secret)

    def test_main_configuration_without_the_change_blocks(self):
        self._infobase_state(main=False, db=True)
        self._interrupted_run()
        code, output = self.confirm()
        self.assertBlocked(code, output, 'не совпадает с исходником в основной конфигурации')
        self.assertEqual(self.journal_run()['verifications'][-1]['state'], 'not_verified')

    # --- owner requirements 2026-11-29: main configuration only ------------------------------
    FORBIDDEN = ('/LoadConfigFromFiles', '/UpdateDBCfg', '/DumpDBCfg', '/DumpCfg', '/DumpIB',
                 'CREATEINFOBASE', '/UseTemplate')

    def assertMainConfigurationOnly(self, calls):
        self.assertEqual(len(calls), 1, calls)
        self.assertIn('/DumpConfigToFiles', calls[0])
        self.assertIn('-listFile', calls[0])               # point dump, never the whole configuration
        self.assertFalse([c for c in calls for f in self.FORBIDDEN if f in c], calls)

    def test_publication_without_database_update_backup_or_temporary_infobase(self):
        # pilot: change loaded into the main configuration, db-update left "started", the database
        # configuration does NOT have the change, no backup, no backup policy in the profile
        self._infobase_state(main=True, db=False)
        self._interrupted_run()
        self.assertNotIn('backup_mode', self.db)
        self.assertFalse((self.root / 'pilot-control' / TASK / 'backup.md').exists())
        code, output = self.run_safe_apply(('--confirm-applied',), guard=None)   # real applier_guard
        self.assertEqual(code, 0, output)
        self.assertIn('verify-loaded', output)
        self.assertMainConfigurationOnly(self.calls())
        self.assertFalse(list(self.root.rglob('*.cf')) + list(self.root.rglob('*.dt')))
        self.assertFalse(list(self.root.rglob('1Cv8.1CD')))
        apply = json.loads(self.apply_json().read_text(encoding='utf-8'))
        self.assertEqual(apply['confirmation']['database_configuration'], 'not verified; not required for publication')
        self.assertIn('confirmed after interrupted run', self.publication())
        evidence = self.root / apply['confirmation']['evidence']
        self.assertFalse((evidence / 'db').exists())
        self.assertTrue((evidence / 'main' / PLAN[len(SRC) + 1:]).is_file())

    def test_backup_gate_still_applies_to_a_load(self):
        # the read-only route does not switch the backup gate off for real loads
        code, output = self.run_safe_apply(('--dry-run',), guard=None)
        self.assertEqual(code, 1, output)
        self.assertIn('backup.md отсутствует', output)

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
        self._write_sdd(TASK, files=(PLAN, extra))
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
        self._write_sdd('TASK-OTHER')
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

    # --- review of 16561f6 -------------------------------------------------------------------
    def apply_json(self):
        return self.root / 'pilot-control' / TASK / 'repository' / 'apply.json'

    def test_source_changed_between_comparison_and_evidence_blocks(self):
        self._infobase_state()
        self._interrupted_run()
        original = safe_apply.compare_verified_files

        def compare_then_edit(*a, **k):
            rows = original(*a, **k)              # the dumps matched the verified snapshot ...
            self._write(PLAN, '// edited while the evidence was being written\n')  # ... then the source moved
            return rows
        with patch.object(safe_apply, 'compare_verified_files', side_effect=compare_then_edit):
            code, output = self.confirm()
        self.assertBlocked(code, output, 'во время сверки изменились ' + PLAN)
        self.assertEqual(self.journal_run()['verifications'][-1]['state'], 'changed_during_verification')

    def test_dumps_are_compared_with_the_snapshot_not_with_a_later_source(self):
        self._infobase_state()
        self._interrupted_run()
        original = safe_apply.compare_verified_files

        def edit_then_compare(*a, **k):
            # a source edit after the snapshot must not make the dumps "match" the new text
            self._write(PLAN, '// fixture module v2\r\nПроцедура Демо() КонецПроцедуры\r\n'.replace('v2', 'v9'))
            return original(*a, **k)
        with patch.object(safe_apply, 'compare_verified_files', side_effect=edit_then_compare):
            code, output = self.confirm()
        self.assertBlocked(code, output, 'во время сверки изменились')

    def test_record_apply_writes_the_verified_snapshot_and_refuses_a_moved_one(self):
        repo_db = self._repo_db()
        paths = safe_apply.scope_paths(TASK, [PLAN])
        snap, _ = safe_apply.read_snapshot(self.root, paths)
        snapshot = {'profile_hash': repository_support.fingerprint(repo_db), 'file_hashes': snap}
        self._write(PLAN, '// moved after verification\n')
        with self.assertRaisesRegex(ValueError, 'changed after verification'):
            repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC, snapshot=snapshot)
        self.assertFalse(self.apply_json().exists())
        self._write(PLAN, '// fixture module v2\r\nПроцедура Демо() КонецПроцедуры\r\n')
        repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC, snapshot=snapshot)
        self.assertEqual(json.loads(self.apply_json().read_text(encoding='utf-8'))['file_hashes'], snap)

    def test_long_verification_is_a_call_parameter_and_keeps_legacy_binding(self):
        self._infobase_state()
        self._receipt('20261103T000000000000Z-0003', {
            'operation': 'lock', 'state': 'succeeded', 'objects': OBJECTS, 'acquired_now': [],
            'lock_kind': 'refresh', 'refresh_of': str(self.capture_receipt),
            'lock_assessment': 'refresh_confirmed', 'started_at': '2026-11-03T00:00:00+00:00'})
        self._interrupted_run(scope=False)          # old journal: profile bound only by the lock-refresh
        profile_before = (self.root / '.v8-project.json').read_bytes()
        code, output = self.run_safe_apply(('--confirm-applied', '--verify-timeout-seconds', '1500',
                                            '--shell-budget-seconds', '3600'))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.journal_run()['verifications'][-1]['timeout_seconds'], 1500)
        self.assertEqual((self.root / '.v8-project.json').read_bytes(), profile_before)
        self.assertIn('lock-refresh', json.loads(self.apply_json().read_text(encoding='utf-8'))['confirmation']['scope_basis'])

    def test_verify_timeout_needs_confirm_and_a_sane_value(self):
        for extra in (('--verify-timeout-seconds', '1500'), ('--confirm-applied', '--verify-timeout-seconds', '30')):
            code, output = self.run_safe_apply(extra)
            self.assertEqual(code, 2, output)

    def _fake_cim(self, extra_rows):
        """Windows path of the process check: Get-CimInstance Win32_Process, with real rows for the
        processes of this machine plus the given ones."""
        mod = self.root / 'psmods' / 'FakeCim'
        mod.mkdir(parents=True)
        (mod / 'FakeCim.psd1').write_text("@{ ModuleVersion = '1.0'; RootModule = 'FakeCim.psm1'; "
                                          "FunctionsToExport = @('Get-CimInstance') }", encoding='utf-8')
        (mod / 'FakeCim.psm1').write_text(r'''
function Get-CimInstance {
    [CmdletBinding()] param([Parameter(Position = 0)][string]$ClassName)
    $rows = @(Get-Process | ForEach-Object {
        $parent = 0; try { if ($_.Parent) { $parent = $_.Parent.Id } } catch { }
        [pscustomobject]@{ ProcessId = $_.Id; ParentProcessId = $parent; Name = "$($_.ProcessName)"; CommandLine = $_.CommandLine } })
    $rows + @($env:FAKE_CIM_EXTRA | ConvertFrom-Json)
}
''', encoding='utf-8')
        return patch.dict(os.environ, {'PSModulePath': str(self.root / 'psmods') + os.pathsep + os.environ.get('PSModulePath', ''),
                                       'FAKE_CIM_EXTRA': json.dumps(extra_rows)})

    def test_windows_1cv8_with_unreadable_command_line_refuses(self):
        self._infobase_state()
        self._interrupted_run()
        rows = [{'ProcessId': 999991, 'ParentProcessId': 1, 'Name': '1cv8.exe', 'CommandLine': None}]
        with self._fake_cim(rows):                 # other command lines ARE readable
            code, output = self.confirm()
        self.assertBlocked(code, output, '999991 1cv8.exe: command line is not readable')
        self.assertEqual(self.calls(), [])

    def test_windows_unreadable_non_1c_and_readable_foreign_1cv8_do_not_block(self):
        self._infobase_state()
        self._interrupted_run()
        rows = [{'ProcessId': 999992, 'ParentProcessId': 1, 'Name': 'svchost.exe', 'CommandLine': None},
                {'ProcessId': 999993, 'ParentProcessId': 1, 'Name': '1cv8.exe',
                 'CommandLine': '1cv8.exe DESIGNER /F "C:\\Bases\\Unrelated"'}]
        with self._fake_cim(rows):
            code, output = self.confirm()
        self.assertEqual(code, 0, output)

    # --- review of cfff275: P1 compatibility marker of the point-dump check -----------------------
    def test_verify_skill_of_c204304_in_the_project_is_not_started(self):
        self._infobase_state()
        self._interrupted_run()
        installed = self.root / '.kilo/skills' / safe_apply.VERIFY_SKILL / 'scripts' / f'{safe_apply.VERIFY_SKILL}.ps1'
        shutil.copyfile(SCRIPTS / 'test_fixtures' / 'db-verify-applied.c204304.ps1', installed)
        text = installed.read_text(encoding='utf-8-sig')
        self.assertIn(safe_apply.STAGE_PROTOCOL_TOKEN, text)      # speaks the stage protocol ...
        self.assertIn('/DumpDBCfg', text)                         # ... but is the full-DB check
        with patch.object(safe_apply, 'run_skill') as run_skill:
            code, output = self.confirm()
        run_skill.assert_not_called()                             # PowerShell never started
        self.assertBlocked(code, output, 'не поддерживает точечную сверку')
        self.assertEqual(self.calls(), [])
        self.assertNotIn('verifications', self.journal_run())
        self.assertIsNone(__import__('safe_repository').db_lock_holder(self.root, 'demo-test'))

    def test_shipped_verify_skill_is_the_point_dump_one(self):
        text = _skill_source(safe_apply.VERIFY_SKILL).read_text(encoding='utf-8-sig')
        self.assertIn(safe_apply.VERIFY_PROTOCOL_TOKEN, text)
        self.assertIn(safe_apply.STAGE_PROTOCOL_TOKEN, text)
        steps = [l for l in text.splitlines() if "Invoke-Step '" in l]
        self.assertEqual(len(steps), 1, steps)
        self.assertIn("'/DumpConfigToFiles'", steps[0])
        self.assertIn("$tail = @('-listFile'", text)
        for forbidden in ('/DumpDBCfg', 'CREATEINFOBASE', '/UseTemplate', '/LoadConfigFromFiles', '/UpdateDBCfg', '/DumpCfg', '/DumpIB'):
            self.assertNotIn(forbidden, text)
        # and at run time: exactly one platform call, a -listFile point dump
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm()
        self.assertEqual(code, 0, output)
        self.assertMainConfigurationOnly(self.calls())

    # --- review of cfff275: P2 confirm-applied vs repository operations on the same database -----
    def _unlock_via_entry_point(self):
        import safe_repository
        argv = ['safe_repository.py', '--project-root', str(self.root), '--db', 'demo-test', '--operation', 'unlock',
                '--objects', ','.join(OBJECTS), '--task', TASK, '--intent', 'release']
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
            code = safe_repository.main()
        return code, out.getvalue() + err.getvalue()

    def _holds(self):
        return sorted((self.root / 'pilot-control' / TASK / 'repository-holds').glob('*/receipt.json'))

    def _repository_receipts(self):
        return sorted((self.root / 'pilot-control' / TASK / 'repository').glob('*/receipt.json'))

    def test_parallel_unlock_cannot_pass_before_evidence_and_resolution(self):
        import safe_repository
        self._infobase_state()
        self._interrupted_run()
        receipts = self._repository_receipts()
        seen = {}
        original = repository_support.record_apply

        def unlock_then_record(*a, **k):
            # capture already checked, apply.json and resolution not written yet
            seen['unlock'] = self._unlock_via_entry_point()
            seen['holder'] = safe_repository.db_lock_holder(self.root, 'demo-test')
            return original(*a, **k)
        with patch.object(repository_support, 'record_apply', side_effect=unlock_then_record):
            code, output = self.confirm()
        self.assertEqual(code, 0, output)
        unlock_code, unlock_output = seen['unlock']
        self.assertEqual(unlock_code, 2, unlock_output)
        self.assertIn('database is busy', unlock_output)
        self.assertEqual(seen['holder']['operation'], 'confirm-applied')
        self.assertEqual(self._repository_receipts(), receipts)          # unlock never started
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))   # released after success
        self.assertEqual(json.loads(self._holds()[-1].read_text(encoding='utf-8'))['state'], 'released')
        self.assertEqual(self.journal_run()['resolution']['method'], safe_apply.CONFIRM_METHOD)

    def test_hold_is_released_on_every_refusal(self):
        import safe_repository
        for name, setup, text in (
                ('mismatch', lambda: self._infobase_state(main=False, db=True), 'основной конфигурации'),
                ('released capture', lambda: (self._infobase_state(), self._receipt(
                    '20261102T000000000000Z-0002', {'operation': 'unlock', 'state': 'succeeded',
                                                    'objects': OBJECTS, 'result': {'unlocked': OBJECTS}})),
                 'not held by this task')):
            with self.subTest(name):
                self.tearDown_state()
                setup()
                self._interrupted_run()
                code, output = self.confirm()
                self.assertBlocked(code, output, text)
                self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
                self.assertEqual(json.loads(self._holds()[-1].read_text(encoding='utf-8'))['state'], 'released')

    def tearDown_state(self):
        for path in (self.ib / '.fake-main', self.ib / '.fake-db', self.root / 'pilot-control' / TASK / 'apply-verify'):
            shutil.rmtree(path, ignore_errors=True)
        for path in self.root.glob('pilot-control/*/apply-run*.json'):
            path.unlink()
        for path in self._repository_receipts():
            if path.parent.name.startswith('20261102'):
                shutil.rmtree(path.parent)

    def test_running_repository_operation_blocks_confirm_and_keeps_its_lock(self):
        import safe_repository
        self._infobase_state()
        self._interrupted_run()
        other = safe_repository.database_hold(self.root, 'demo-test', TASK, 'fixture: a running repository operation')
        other.__enter__()
        self.addCleanup(other.__exit__, None, None, None)
        code, output = self.confirm()
        self.assertBlocked(code, output, 'database is busy')
        self.assertEqual(safe_repository.db_lock_holder(self.root, 'demo-test')['token'], other.token)

    def test_exited_unreaped_1cv8_is_not_a_live_process(self):
        # Linux: a killed runner leaves its 1cv8 child as a zombie (no command line) until reaped
        import subprocess
        self._infobase_state()
        self._interrupted_run()
        fake = self.root / 'Program Files/1cv8/8.3.27.1111/bin/1cv8'
        parent = subprocess.Popen([sys.executable, '-c',
                                   'import subprocess, sys, time; subprocess.Popen([sys.argv[1]], stderr=subprocess.DEVNULL); time.sleep(30)',
                                   str(fake)])
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        end = time.monotonic() + 10
        while time.monotonic() < end and not any(
                (p / 'stat').read_text().split(') ')[-1].startswith('Z') and (p / 'comm').read_text().strip() == '1cv8'
                for p in Path('/proc').glob('[0-9]*') if (p / 'stat').exists()):
            time.sleep(0.1)
        code, output = self.confirm()
        self.assertEqual(code, 0, output)

    # --- review of 1fcb52a: crash safety of the hold, timeout, --wait -----------------------------
    def _repo_main(self, *argv):
        import safe_repository
        out, err = io.StringIO(), io.StringIO()
        operator = {'by': 'operator-terminal', 'action': 'fixture', 'at': '2026-11-30T00:00:00+00:00', 'os_user': 'fixture'}
        with patch.object(sys, 'argv', ['safe_repository.py', '--project-root', str(self.root), *argv]), \
             patch.object(safe_repository.operator_confirm, 'require', return_value=operator), \
             redirect_stdout(out), redirect_stderr(err):
            code = safe_repository.main()
        return code, out.getvalue() + err.getvalue()

    def _child_hold(self, body):
        """Run database_hold in a separate process that stops abruptly (os._exit)."""
        import subprocess
        code = ('import os, sys; sys.path.insert(0, sys.argv[1]); import safe_repository\n'
                f'h = safe_repository.database_hold(sys.argv[2], "demo-test", "{TASK}", "fixture")\n' + body)
        r = subprocess.run([sys.executable, '-c', code, str(SCRIPTS), str(self.root)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_failed_hold_record_write_leaves_the_database_free(self):
        import safe_repository
        self._infobase_state()
        self._interrupted_run()
        with patch.object(safe_repository, '_write_json', side_effect=OSError('disk full (fixture)')):
            code, output = self.confirm()
        self.assertBlocked(code, output, 'disk full')
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        code, output = self.confirm()                       # nothing left behind: the next attempt works
        self.assertEqual(code, 0, output)

    def _assert_free_after_stop(self):
        import safe_repository
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        record = self._holds()[-1]
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'holding')
        code, output = self._repo_main('--wait', str(record), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_FAILED, output)
        self.assertIn('not_held', output)
        code, output = self._unlock_via_entry_point()      # free: not refused as busy
        self.assertNotIn('database is busy', output)

    def test_stop_inside_the_owner_lock_write_leaves_the_database_free(self):
        self._child_hold('import builtins\n'
                         'class Half:\n'
                         '    def __init__(self, fh): self.fh = fh\n'
                         '    def __enter__(self): return self\n'
                         '    def __exit__(self, *a): return False\n'
                         '    def write(self, text): self.fh.write(text[: len(text) // 2]); self.fh.flush(); os._exit(0)\n'
                         'def stop_open(path, *a, **k):\n'
                         '    fh = builtins.open(path, *a, **k)\n'
                         '    return Half(fh) if ".lock." in str(path) and str(path).endswith(".tmp") else fh\n'
                         'safe_repository.open = stop_open\n'
                         'h.__enter__()\n')
        self.assertTrue(list((self.root / 'logs' / 'repository-locks').glob('*.lock.*.tmp')))  # half-written temp only
        self._assert_free_after_stop()

    def test_stop_before_owner_lock_publication_leaves_the_database_free(self):
        self._child_hold('real_replace = os.replace\n'
                         'def stop(src, dst):\n'
                         '    if str(dst).endswith(".lock"): os._exit(0)\n'
                         '    return real_replace(src, dst)\n'
                         'safe_repository.os.replace = stop\n'
                         'h.__enter__()\n')
        self._assert_free_after_stop()

    def test_stop_right_after_owner_lock_publication_is_reconcilable(self):
        import safe_repository
        self._child_hold('real_replace = os.replace\n'
                         'def stop(src, dst):\n'
                         '    real_replace(src, dst)\n'
                         '    if str(dst).endswith(".lock"): os._exit(0)\n'
                         'safe_repository.os.replace = stop\n'
                         'h.__enter__()\n')
        holder = safe_repository.db_lock_holder(self.root, 'demo-test')
        record = self._holds()[-1]
        self.assertEqual((holder['receipt'], holder['token']),
                         (str(record), json.loads(record.read_text(encoding='utf-8'))['lock_token']))
        code, output = self._repo_main('--reconcile', str(record), '--reason', 'checked: holder process gone, no 1cv8')
        self.assertEqual(code, 0, output)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))

    # --- release: --wait checks real ownership; repeated --reconcile --------------------------
    def test_stop_between_released_and_lock_removal_is_not_a_finished_release(self):
        import safe_repository
        self._child_hold('h.__enter__()\n'
                         'safe_repository._release_owner = lambda *a: os._exit(0)\n'
                         'h.__exit__(None, None, None)\n')
        record = self._holds()[-1]
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'released')
        self.assertIsNotNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        code, output = self._repo_main('--wait', str(record), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_STALE, output)
        self.assertNotIn('"state": "released"', output)
        code, output = self._unlock_via_entry_point()
        self.assertIn('database is busy', output)
        code, output = self._repo_main('--reconcile', str(record), '--reason', 'checked: holder process gone, no 1cv8')
        self.assertEqual(code, 0, output)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))

    def test_stop_between_reconciled_and_lock_removal_is_reconciled_again(self):
        import subprocess
        import safe_repository
        self._child_hold('h.__enter__()\nos._exit(0)\n')            # holder dies holding
        record = self._holds()[-1]
        r = subprocess.run([sys.executable, '-c',
                            'import os, sys; sys.path.insert(0, sys.argv[1]); import safe_repository\n'
                            'safe_repository._release_owner = lambda *a: os._exit(0)\n'
                            'safe_repository.reconcile(sys.argv[2], sys.argv[3], "checked: no 1cv8 alive (1)")\n',
                            str(SCRIPTS), str(self.root), str(record)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'reconciled')
        self.assertIsNotNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        code, output = self._repo_main('--wait', str(record), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_STALE, output)
        code, output = self._repo_main('--reconcile', str(record), '--reason', 'checked again: no 1cv8 alive (2)')
        self.assertEqual(code, 0, output)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        self.assertEqual(len(json.loads(record.read_text(encoding='utf-8'))['reconciliations']), 2)
        # a new owner is never touched by a reconcile of the old receipt
        new = safe_repository.database_hold(self.root, 'demo-test', TASK, 'fixture: new owner')
        new.__enter__()
        self.addCleanup(new.__exit__, None, None, None)
        code, output = self._repo_main('--reconcile', str(record), '--reason', 'checked again: no 1cv8 alive (3)')
        self.assertEqual(code, 2, output)
        self.assertEqual(safe_repository.db_lock_holder(self.root, 'demo-test')['token'], new.token)

    # --- Designer outcome unknown: keep the database held ------------------------------------
    def _assert_held_after_unknown(self, code=None, output=''):
        import safe_repository
        holder = safe_repository.db_lock_holder(self.root, 'demo-test')
        self.assertIsNotNone(holder, output)
        record = self._holds()[-1]
        self.assertEqual(holder['receipt'], str(record))
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'outcome_unknown')
        self.assertEqual(self.journal_run()['verifications'][-1]['state'], 'unknown')
        self.assertNotIn('resolution', self.journal_run())
        self.assertFalse(self.apply_json().exists())
        c, out = self._unlock_via_entry_point()
        self.assertIn('database is busy', out)
        c, out = self.confirm()
        self.assertBlocked(c, out, 'database is busy')
        return record

    def _reconcile_and_confirm(self, record):
        import safe_repository
        self._wait_gone()
        code, out = self._repo_main('--reconcile', str(record), '--reason', 'checked: no 1cv8 for this base is alive')
        self.assertEqual(code, 0, out)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        code, out = self.confirm()
        self.assertEqual(code, 0, out)

    def test_keyboard_interrupt_during_the_point_dump_keeps_the_database_held(self):
        self._infobase_state()
        self._interrupted_run()

        def interrupted(*a, **k):
            Path(safe_apply.STAGE_MARKER).write_text('platform-started', encoding='utf-8')
            raise KeyboardInterrupt
        with patch.object(safe_apply, 'run_skill', side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            self.confirm()
        record = self._assert_held_after_unknown()
        self._reconcile_and_confirm(record)

    def test_powershell_crash_with_a_surviving_designer_keeps_the_database_held(self):
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm(dump='orphan', hang_seconds='5')
        self.assertBlocked(code, output, 'without confirming that the Designer finished')
        self.assertTrue(_processes_referring(str(self.ib)))         # the Designer outlived its shell
        record = self._assert_held_after_unknown()
        self._reconcile_and_confirm(record)

    def test_stop_after_lock_is_released_by_reconcile(self):
        import safe_repository
        self._child_hold('h.__enter__()\nos._exit(0)\n')     # holder dies while holding
        holder = safe_repository.db_lock_holder(self.root, 'demo-test')
        self.assertEqual(holder['operation'], 'confirm-applied')
        record = self._holds()[-1]
        self.assertEqual(holder['receipt'], str(record))
        code, output = self._unlock_via_entry_point()
        self.assertEqual(code, 2, output)
        self.assertIn('database is busy', output)
        code, output = self._repo_main('--wait', str(record), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_STALE, output)
        code, output = self._repo_main('--reconcile', str(record), '--reason', 'checked: no confirm-applied and no 1cv8 alive')
        self.assertEqual(code, 0, output)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'reconciled')

    def test_long_point_dump_stops_at_the_shared_shell_deadline(self):
        self._infobase_state()
        self._interrupted_run()
        budget_type = safe_apply.ShellBudget
        started = time.monotonic()

        def short_budget(call_started, _seconds):
            return budget_type(call_started, safe_apply.EXIT_MARGIN_SECONDS + 5)

        with patch.object(safe_apply, 'ShellBudget', side_effect=short_budget), \
             patch.object(safe_apply, 'MIN_STAGE_SECONDS', 1):
            code, output = self.confirm(dump='hang', hang_seconds='12')
        self.assertLess(time.monotonic() - started, 8)
        self.assertBlocked(code, output, '--reconcile')
        self.assertIn('--apply-status', output)
        self.assertEqual(self.journal_run()['verifications'][-1]['state'], 'unknown')

    def test_point_dump_timeout_keeps_the_database_held_until_reconcile(self):
        import safe_repository
        self._infobase_state()
        self._interrupted_run()
        with patch.object(safe_apply, 'stage_timeout_seconds', return_value=3):
            code, output = self.confirm(dump='hang', hang_seconds='6')
        self.assertBlocked(code, output, '--reconcile')                     # no apply.json, no resolution
        attempt = self.journal_run()['verifications'][-1]
        self.assertEqual(attempt['state'], 'unknown')
        record = self.root / attempt['hold']
        holder = safe_repository.db_lock_holder(self.root, 'demo-test')
        self.assertEqual(holder['receipt'], str(record))                    # lock and record kept
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['state'], 'outcome_unknown')
        code, out = self._unlock_via_entry_point()
        self.assertEqual(code, 2, out)
        self.assertIn('database is busy', out)
        code, out = self._repo_main('--wait', str(record), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_STALE, out)
        code, out = self.confirm()                                          # a retry is busy as well
        self.assertBlocked(code, out, 'database is busy')
        # operator: the Designer has finished -> audited reconcile releases the database
        self._wait_gone()
        code, out = self._repo_main('--reconcile', str(record), '--reason', 'checked: no 1cv8 for this base is alive')
        self.assertEqual(code, 0, out)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        code, out = self.confirm()                                          # the run can now be confirmed
        self.assertEqual(code, 0, out)
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))

    def test_refusal_before_launch_releases_the_hold(self):
        import safe_repository, subprocess
        self._infobase_state()
        self._interrupted_run()
        holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', '/F', str(self.ib)])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        code, output = self.confirm()
        self.assertBlocked(code, output, 'refers to this infobase')
        self.assertIsNone(safe_repository.db_lock_holder(self.root, 'demo-test'))
        self.assertEqual(json.loads(self._holds()[-1].read_text(encoding='utf-8'))['state'], 'released')

    def test_wait_reports_a_released_hold_as_terminal(self):
        import safe_repository
        self._infobase_state()
        self._interrupted_run()
        code, output = self.confirm()
        self.assertEqual(code, 0, output)
        code, out = self._repo_main('--wait', str(self._holds()[-1]), '--max-wait', '0')
        self.assertEqual(code, safe_repository.WAIT_DONE, out)
        self.assertNotIn('still working', out)
        self.assertIn('"state": "released"', out)

    def test_nothing_to_confirm(self):
        code, output = self.confirm()
        self.assertEqual(code, 2, output)
        self.assertIn('подтверждать нечего', output)


if __name__ == '__main__':
    unittest.main()
