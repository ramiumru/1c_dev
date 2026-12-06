#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Detached UpdateDBCfg (pilot 123125840, fictional fixtures).

The agent shell ends after the update started; the platform finishes later. The outcome must
reach the journal of the same run, without a second launch, and only a confirmed update may lead
to apply.json. Real db-load-xml.ps1 / db-update.ps1 run against the fake 1cv8 of
test_apply_batch; the foreground safe_apply runs in its own process group and is killed with
SIGKILL like a shell that ran out of budget. No real 1C platform is started.
"""
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_apply
import test_apply_batch


def _fixture(name):
    """A fixture method of test_apply_batch.ApplyBatchTests (its tests are not collected here)."""
    return getattr(test_apply_batch.ApplyBatchTests, name)

SCRIPTS = Path(__file__).resolve().parent

IBCMD = r'''
import os, sys, pathlib
args = sys.argv[1:]
pathlib.Path(os.environ['FAKE_V8_CAPTURE']).open('a', encoding='utf-8').write(repr(args) + '\n')
creds = [os.environ.get('DEMO_DB_PASSWORD', ''), 'fixture-user']
print('credentials: ' + ' | '.join(creds) + ' joined: ' + ''.join(creds))
print('argv: ' + ' '.join(args))
sys.stderr.write('stderr ibcmd: ' + ' '.join(creds) + '\n')
if 'apply' in args:
    pathlib.Path(os.environ['FAKE_V8_CAPTURE'] + '.done').open('a', encoding='utf-8').write('update\n')
sys.exit(0)
'''

DRIVER = r'''
import sys
sys.path.insert(0, {scripts!r})
from unittest.mock import patch
import safe_apply, safe_repository
argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', {root!r}]
with patch.object(safe_apply, 'run_guard', return_value=0), \
     patch.object(safe_repository, 'before_apply', return_value=None), \
     patch.object(sys, 'argv', argv):
    raise SystemExit(safe_apply.main())
'''


@unittest.skipIf(os.name == 'nt', 'fake 1cv8 is a POSIX script; the Windows detach path is not covered here')
@unittest.skipUnless(shutil.which('pwsh'), 'PowerShell 7 required')
class DetachedUpdateTests(unittest.TestCase):
    stages = _fixture('stages')
    journal = _fixture('journal')
    journal_file = _fixture('journal_file')

    def setUp(self):
        _fixture('setUp')(self)
        spec = self.root / 'specs/TASK-DEMO/03_solution_spec.md'   # part of the apply evidence
        spec.write_text('## Затрагиваемые файлы\n- ' + test_apply_batch.PLAN + '\n', encoding='utf-8')

    def _repo_profile(self):
        _fixture('_repo_profile')(self)

    def apply(self, extra=(), **modes):
        import safe_repository   # lock-refresh is test_repository's subject; here it is a fixture
        with patch.object(safe_repository, 'before_apply', return_value=None):
            return _fixture('apply')(self, extra, **modes)

    # --- helpers ---------------------------------------------------------------------------
    def foreground(self, **modes):
        """safe_apply in its own process group, as the agent shell would start it."""
        self.apply_review()
        driver = self.root / 'driver.py'
        driver.write_text(DRIVER.format(scripts=str(SCRIPTS), root=str(self.root)), encoding='utf-8')
        env = dict(os.environ, **{f'FAKE_V8_{k.upper()}': str(v) for k, v in modes.items()})
        proc = subprocess.Popen([sys.executable, str(driver)], cwd=self.root, env=env, start_new_session=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(self._reap, proc)
        return proc

    def _reap(self, proc):
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()

    def apply_review(self):
        review = self.root / 'pilot-control/TASK-DEMO/review.md'
        if not review.exists():
            import review_fingerprint
            review.parent.mkdir(parents=True, exist_ok=True)
            review.write_text('```yaml\nverdict: approved\ncontent_hash: '
                              + review_fingerprint.compute(self.root, [test_apply_batch.PLAN]) + '\n```\n',
                              encoding='utf-8')

    def update_stage(self):
        if not self.journal_file().exists():
            return None
        stages = [s for s in self.journal()['runs'][-1]['stages'] if s['name'] == 'db-update']
        return stages[-1] if stages else None

    def wait_for(self, predicate, seconds=60, what=''):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(0.2)
        self.fail(f'timed out waiting for {what}')

    def kill_shell_after_update_started(self, proc):
        self.wait_for(lambda: (self.update_stage() or {}).get('outcome') == 'started', what='update started')
        self.wait_for(lambda: any('/UpdateDBCfg' in c for c in self.stages()), what='platform launched')
        os.killpg(proc.pid, signal.SIGKILL)   # the shell ends: safe_apply and its group are gone
        proc.wait(10)

    def status(self, wait=0):
        out, err = io.StringIO(), io.StringIO()
        argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root),
                '--apply-status', '--wait-seconds', str(wait)]
        with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
            code = safe_apply.main()
        return code, out.getvalue() + err.getvalue()

    def runner_pid(self):
        return self.update_stage()['runner_pid']

    def apply_json(self):
        import repository_support
        path = repository_support.receipt_root(self.root, 'TASK-DEMO') / 'apply.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def platform_updates(self):
        return sum('/UpdateDBCfg' in c for c in self.stages())

    def done(self):
        path = Path(str(self.capture) + '.done')
        return path.read_text(encoding='utf-8').split() if path.exists() else []

    # --- 1. the shell ends after the start, the platform succeeds later --------------------
    def test_shell_killed_after_start_platform_success_reaches_same_run(self):
        self._repo_profile()
        proc = self.foreground(update_sleep=4)
        self.kill_shell_after_update_started(proc)
        run_id = self.journal()['runs'][-1]['run_id']
        self.assertIsNone(self.apply_json())                          # no evidence before the outcome
        self.wait_for(lambda: 'update' in self.done(), what='platform finished')
        code, output = self.status(wait=30)
        self.assertEqual(code, 0, output)
        stage = self.update_stage()
        self.assertEqual((stage['outcome'], stage['exit'], stage['signal']), ('succeeded', 0, 'platform-finished'))
        self.assertEqual(self.journal()['runs'][-1]['run_id'], run_id)  # the same run, no new one
        self.assertEqual(len(self.journal()['runs']), 1)
        self.assertEqual(self.platform_updates(), 1)                    # launched exactly once
        evidence = self.apply_json()
        self.assertEqual((evidence['run_id'], evidence['state']), (run_id, 'applied'))
        self.assertEqual(stage['timeout_seconds'], safe_apply.DEFAULT_UPDATE_TIMEOUT_SECONDS)
        # nothing is pending any more: a new apply of the task is allowed again
        self.assertEqual(safe_apply.unresolved_for_database(self.root, 'demo-test'), [])
        # secrets stay out of the runner log and the journal
        log = (self.root / stage['runner_dir'] / 'runner.log').read_text(encoding='utf-8')
        self.assertIn('/UpdateDBCfg', log)
        for text in (log, self.journal_file().read_text(encoding='utf-8')):
            for secret in (test_apply_batch.SECRET, test_apply_batch.REPO_SECRET):
                self.assertNotIn(secret, text)

    # --- 2. the platform reports an error -------------------------------------------------
    def test_platform_error_after_shell_end_is_failure_and_blocks(self):
        self._repo_profile()
        proc = self.foreground(update='error', update_sleep=2)
        self.kill_shell_after_update_started(proc)
        self.wait_for(lambda: 'update' in self.done(), what='platform finished')
        code, output = self.status(wait=30)
        self.assertEqual(code, 1, output)
        self.assertIn('update завершился с ошибкой', output)
        stage = self.update_stage()
        self.assertEqual((stage['outcome'], stage['signal']), ('failed_after_launch', 'platform-finished'))
        self.assertNotEqual(stage['exit'], 0)
        self.assertIsNone(self.apply_json())
        loads = len(self.stages())
        code, output = self.apply()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('обновление БД не подтверждено (failed_after_launch)', output)
        self.assertEqual(len(self.stages()), loads)                      # nothing reloaded

    # --- 3. the runner is lost, the platform result is not proven -------------------------
    def test_lost_runner_is_unknown_even_if_platform_later_exits_zero(self):
        self._repo_profile()
        proc = self.foreground(update_sleep=4)
        self.kill_shell_after_update_started(proc)
        os.kill(self.runner_pid(), signal.SIGKILL)   # the runner dies; PowerShell/1cv8 run on as orphans
        self.wait_for(lambda: 'update' in self.done(), what='orphaned platform finished with 0')
        code, output = self.status(wait=5)
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('исполнитель остановился без записанного итога', output)
        self.assertIn('"state": "unknown"', output)
        self.assertEqual(self.update_stage()['outcome'], 'started')      # nothing invented
        self.assertIsNone(self.apply_json())
        code, output = self.apply()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        # the standard recovery path stays: an operator resolution is accepted (runner gone)
        code, output = self.apply(extra=('--resolve-unknown-outcome', 'checked: no 1cv8, DB config compared'))
        self.assertEqual(code, 0, output)
        self.assertIn('resolution', self.journal()['runs'][0])

    # --- 4. repeated status requests launch nothing ---------------------------------------
    def test_repeated_status_never_launches_and_records_evidence_once(self):
        self._repo_profile()
        proc = self.foreground(update_sleep=5)
        self.kill_shell_after_update_started(proc)
        claim = (self.root / self.update_stage()['runner_dir'] / 'runner.claim').read_text(encoding='utf-8')
        for _ in range(3):
            code, output = self.status()
            self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
            self.assertIn('"state": "running"', output)
        self.assertIsNone(self.apply_json())
        self.wait_for(lambda: 'update' in self.done(), what='platform finished')
        code, output = self.status(wait=30)
        self.assertEqual(code, 0, output)
        first = self.apply_json()
        code, output = self.status()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.apply_json(), first)                       # not rewritten
        self.assertEqual(self.platform_updates(), 1)
        self.assertEqual((self.root / self.update_stage()['runner_dir'] / 'runner.claim').read_text(encoding='utf-8'),
                         claim)

    # --- 5. a second launch is refused --------------------------------------------------------
    def test_second_launch_refused_while_running_and_after(self):
        self._repo_profile()
        proc = self.foreground(update_sleep=5)
        self.kill_shell_after_update_started(proc)
        run_id = self.journal()['runs'][-1]['run_id']
        loads = sum('/LoadConfigFromFiles' in c for c in self.stages())
        # another apply on the database: refused before any stage
        code, output = self.apply()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('фоновому исполнителю', output)
        # the operator cannot close the run while the runner is alive
        code, output = self.apply(extra=('--resolve-unknown-outcome', 'trying to close a running update'))
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertNotIn('resolution', self.journal()['runs'][-1])
        code, output = self.apply(extra=('--confirm-applied',))
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('ещё выполняет или может запустить фоновый исполнитель', output)
        self.assertNotIn('resolution', self.journal()['runs'][-1])
        # the runner command is internal: without the launch token nothing is read, claimed or written
        run_dir = self.root / self.update_stage()['runner_dir']
        claim = (run_dir / 'runner.claim').read_text(encoding='utf-8')
        log_before = (run_dir / 'runner.log').read_text(encoding='utf-8')
        base_env = {k: v for k, v in os.environ.items() if k != safe_apply.RUNNER_TOKEN_ENV}
        cmd = [sys.executable, str(SCRIPTS / 'safe_apply.py'), '--task', 'TASK-DEMO', '--db', 'demo-test',
               '--project-root', str(self.root), '--run-update-job', run_id]
        no_token = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=base_env)
        self.assertEqual(no_token.returncode, 2)
        self.assertIn('внутренняя команда', no_token.stderr)
        self.assertEqual((run_dir / 'runner.log').read_text(encoding='utf-8'), log_before)  # nothing written
        wrong = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                               env=dict(base_env, **{safe_apply.RUNNER_TOKEN_ENV: 'f' * 64}))
        self.assertEqual(wrong.returncode, 1)
        self.assertEqual((run_dir / 'runner.claim').read_text(encoding='utf-8'), claim)
        self.assertIn('no valid launch token', (run_dir / 'runner.log').read_text(encoding='utf-8')[len(log_before):])
        self.wait_for(lambda: 'update' in self.done(), what='platform finished')
        self.assertEqual(self.status(wait=30)[0], 0)
        self.assertEqual(self.platform_updates(), 1)
        self.assertEqual(sum('/LoadConfigFromFiles' in c for c in self.stages()), loads)

    def test_apply_status_wait_uses_the_remaining_call_budget(self):
        stage = self._requested_only()
        run = self.journal()['runs'][-1]
        expired = safe_apply.ShellBudget(time.monotonic() - 600, 570)
        with patch.object(safe_apply, 'ShellBudget', return_value=expired), \
             patch.object(safe_apply, 'wait_update', return_value=('starting', run, stage)) as wait:
            code, output = self.status(wait=500)
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertEqual(wait.call_args.args[-1], 0)
        self.assertEqual(self.platform_updates(), 0)

    def test_runner_with_the_token_still_launches_only_once(self):
        stage = self._requested_only()
        run_id, token = self.journal()['runs'][-1]['run_id'], self.tokens[-1]
        import threading
        results = []
        with patch.dict(os.environ, {'FAKE_V8_UPDATE_SLEEP': '3'}):
            first = threading.Thread(target=lambda: results.append(
                safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id, token)))
            first.start()
            self.wait_for(lambda: (self.update_stage() or {}).get('outcome') == 'started', what='first runner')
            out = io.StringIO()
            with redirect_stderr(out):
                second = safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id, token)
            self.assertEqual(second, 1)
            self.assertIn('another runner of this request is alive', out.getvalue())
            first.join(60)
        self.assertEqual(results, [0])
        with redirect_stderr(io.StringIO()) as out:
            self.assertEqual(safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id, token), 1)
        self.assertIn('request already claimed', out.getvalue())
        self.assertEqual(self.platform_updates(), 1)
        self.assertEqual(self.update_stage()['outcome'], 'succeeded')

    # --- boundaries of the hand-over --------------------------------------------------------
    def _requested_only(self, repo=True):
        """A load succeeded and the update was requested, but no runner was started (its token kept)."""
        if repo:
            self._repo_profile()
        self.tokens = []
        with patch.object(safe_apply, '_spawn_update_runner',
                          side_effect=lambda r, t, d, run_id, token: self.tokens.append(token)), \
             patch.object(safe_apply, 'wait_update',
                          side_effect=lambda r, t, d, run_id, s: safe_apply.update_state(r, t, d, run_id)):
            code, output = self.apply()
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        stage = self.update_stage()
        self.assertEqual(stage['outcome'], 'requested')
        self.assertNotIn(self.tokens[-1], self.journal_file().read_text(encoding='utf-8'))  # only its hash
        return stage

    def launch_late(self):
        run_id = self.journal()['runs'][-1]['run_id']
        with redirect_stderr(io.StringIO()) as out:
            code = safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id, self.tokens[-1])
        return code, out.getvalue()

    def save_profile(self):
        (self.root / '.v8-project.json').write_text(json.dumps({'databases': [self.db]}), encoding='utf-8')

    def test_unclaimed_request_after_deadline_never_starts(self):
        self._requested_only()
        data = self.journal()
        data['runs'][-1]['stages'][-1]['launch_deadline'] = '2000-01-01T00:00:00+00:00'
        self.journal_file().write_text(json.dumps(data), encoding='utf-8')
        run_dir = self.root / self.update_stage()['runner_dir']
        code, output = self.status()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('"state": "not_launched"', output)
        self.assertFalse((run_dir / 'runner.claim').exists())           # status claims/poisons nothing
        code, output = self.launch_late()                               # the fence refuses: too late
        self.assertEqual(code, 1, output)
        self.assertIn('launch deadline passed', self.update_stage()['reason'])
        self.assertEqual(self.platform_updates(), 0)

    def test_runner_refuses_when_profile_changed_after_request(self):
        self._requested_only()
        self.db['username'] = 'another-user'
        self.save_profile()
        self.assertEqual(self.launch_late()[0], 1)
        stage = self.update_stage()
        self.assertEqual(stage['outcome'], 'not_started')
        self.assertIn('профиль базы изменился', stage['reason'])
        self.assertEqual(self.platform_updates(), 0)

    def test_runner_refuses_when_environment_became_production(self):
        self._requested_only()
        self.db['environment'] = 'production'
        self.save_profile()
        self.assertEqual(self.launch_late()[0], 1)
        stage = self.update_stage()
        self.assertEqual(stage['outcome'], 'not_started')
        self.assertIn('production', stage['reason'])
        self.assertEqual(self.platform_updates(), 0)
        self.assertIsNone(self.apply_json())

    def test_runner_refuses_when_allow_apply_revoked(self):
        self.db.update(type='server', server='fixture-server', ref='fixture_ib', allow_apply=True)
        self.db.pop('path', None)
        self.save_profile()
        self._requested_only(repo=False)
        self.db['allow_apply'] = False
        self.save_profile()
        self.assertEqual(self.launch_late()[0], 1)
        stage = self.update_stage()
        self.assertEqual(stage['outcome'], 'not_started')
        self.assertIn('allow_apply', stage['reason'])
        self.assertEqual(self.platform_updates(), 0)

    def test_runner_refuses_when_review_no_longer_matches(self):
        self._requested_only()
        review = self.root / 'pilot-control/TASK-DEMO/review.md'
        review.write_text(review.read_text(encoding='utf-8').replace('approved', 'changes_requested'), encoding='utf-8')
        self.assertEqual(self.launch_late()[0], 1)
        self.assertIn('review', self.update_stage()['reason'])
        self.assertEqual(self.platform_updates(), 0)

    def test_failed_attestation_leaves_request_and_claim_untouched(self):
        self._requested_only()
        run_dir = self.root / self.update_stage()['runner_dir']
        before = self.journal_file().read_bytes()
        for reason in ('введён неверный код', 'нет интерактивного терминала', 'оператор отклонил действие'):
            out, err = io.StringIO(), io.StringIO()
            argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root),
                    '--resolve-unknown-outcome', 'checked: no 1cv8, update never started']
            with patch.object(sys, 'argv', argv), patch.object(safe_apply, 'run_guard', return_value=0), \
                 patch.object(safe_apply.operator_confirm, 'require',
                              side_effect=safe_apply.operator_confirm.NotConfirmed(reason)), \
                 redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(safe_apply.main(), safe_apply.OPERATOR_EXIT)
            self.assertEqual(self.journal_file().read_bytes(), before, reason)
            self.assertFalse((run_dir / 'runner.claim').exists(), reason)
            self.assertFalse((run_dir / 'runner.alive').exists(), reason)
        # the request is still launchable by its own runner
        self.assertEqual(self.launch_late()[0], 0)
        self.assertEqual(self.update_stage()['outcome'], 'succeeded')

    def test_attested_resolution_retires_the_request_then_runner_refuses(self):
        self._requested_only()
        run_id = self.journal()['runs'][-1]['run_id']
        code, output = self.apply(extra=('--resolve-unknown-outcome', 'checked: update never started'))
        self.assertEqual(code, 0, output)                               # the new run of the task
        old = self.journal()['runs'][0]
        self.assertEqual(old['run_id'], run_id)
        self.assertIn('resolution', old)
        claim = json.loads((self.root / old['stages'][-1]['runner_dir'] / 'runner.claim').read_text(encoding='utf-8'))
        self.assertIn('operator resolution (attested)', claim['by'])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id, self.tokens[0]), 1)
        first = [s for s in self.journal()['runs'][0]['stages'] if s['name'] == 'db-update'][-1]
        self.assertEqual(first['outcome'], 'requested')                 # the old request never ran

    def test_attested_resolution_rechecks_runner_under_the_lock(self):
        """A runner that appears between the read-only check and the attested write still blocks."""
        self._requested_only()
        run_dir = self.root / self.update_stage()['runner_dir']
        before = self.journal_file().read_bytes()
        with safe_apply.FileLock(run_dir / 'runner.alive', 0), \
             patch.object(safe_apply, 'update_blocker', return_value=''):
            code, output = self.apply(extra=('--resolve-unknown-outcome', 'checked: racing with a runner'))
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('фоновый исполнитель обновления жив', output)
        self.assertEqual(self.journal_file().read_bytes(), before)

    def test_confirm_applied_waits_while_the_request_can_still_start(self):
        self._requested_only()
        before = self.journal_file().read_bytes()
        code, output = self.apply(extra=('--confirm-applied',))
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertEqual(self.journal_file().read_bytes(), before)
        self.assertFalse((self.root / self.update_stage()['runner_dir'] / 'runner.claim').exists())

    def test_late_result_belongs_only_to_its_own_run(self):
        stage = self._requested_only()
        data = self.journal()
        run = data['runs'][-1]
        run['stages'][-1]['outcome'] = 'started'
        run['resolution'] = {'at': 'x', 'reason': 'closed by the operator meanwhile'}
        self.journal_file().write_text(json.dumps(data), encoding='utf-8')
        outcome = safe_apply._finalize_update(self.root, 'TASK-DEMO', 'demo-test', run['run_id'],
                                              stage['request_id'], 0, 'platform-finished')
        self.assertEqual(outcome, 'late')
        after = self.update_stage()
        self.assertEqual(after['outcome'], 'started')                   # not turned into success
        self.assertEqual(after['late_results'][0]['would_be'], 'succeeded')
        outcome = safe_apply._finalize_update(self.root, 'TASK-DEMO', 'demo-test', run['run_id'],
                                              'another-request', 0, 'platform-finished')
        self.assertEqual(outcome, 'late')
        self.assertIsNone(self.apply_json())

    def test_start_signal_alone_is_not_success(self):
        fake = self.root / '.kilo/skills/db-update/scripts/db-update.ps1'
        fake.write_text("# HARNESS_STAGE_PROTOCOL: 1\n# HARNESS_UPDATE_FINISH_SIGNAL: 1\n"
                        "[System.IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'platform-started')\nexit 0\n",
                        encoding='utf-8')
        code, output = self.apply()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        stage = self.update_stage()
        self.assertEqual((stage['outcome'], stage['exit'], stage['signal']), ('unknown', 0, 'platform-started'))

    def test_update_skill_without_finish_signal_refused_before_load(self):
        fake = self.root / '.kilo/skills/db-update/scripts/db-update.ps1'
        fake.write_text(fake.read_text(encoding='utf-8-sig').replace('HARNESS_UPDATE_FINISH_SIGNAL', 'OLD'),
                        encoding='utf-8')
        code, output = self.apply()
        self.assertEqual(code, safe_apply.INCOMPATIBLE_EXIT, output)
        self.assertIn('HARNESS_UPDATE_FINISH_SIGNAL', output)
        self.assertEqual(self.stages(), [])                             # no load either

    def test_status_without_request_and_option_limits(self):
        code, output = self.status()
        self.assertEqual(code, 2, output)
        self.assertIn('прогонов apply нет', output)
        out = io.StringIO()
        argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root),
                '--apply-status', '--dry-run']
        with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(safe_apply.main(), 2)

    # --- binding to the profile admitted for the load -----------------------------------------
    def profile_b(self, **changes):
        """Database B under the same id: another infobase (and whatever else the test changes)."""
        cfg = json.loads((self.root / '.v8-project.json').read_text(encoding='utf-8'))
        db = cfg['databases'][0]
        db['path'] = str(self.root / 'other-base')
        db.update(changes)
        return json.dumps(cfg)

    def platform_bases(self, stage):
        """The /F argument the fake platform received for each call of a stage."""
        import ast
        calls = [ast.literal_eval(line) for line in self.stages()]
        return [c[c.index('/F') + 1] for c in calls if stage in c]

    def test_profile_swapped_between_load_and_request_never_reaches_the_runner_args(self):
        self._repo_profile()
        a_path = str(self.root / 'demo-base')
        swapped = self.profile_b()
        real = safe_apply.request_update

        def swap_then_request(journal, root, task, db, plan_files):
            (self.root / '.v8-project.json').write_text(swapped, encoding='utf-8')  # window 1
            return real(journal, root, task, db, plan_files)
        with patch.object(safe_apply, 'request_update', side_effect=swap_then_request):
            code, output = self.apply()
        state = self.wait_for(lambda: self.update_stage()['outcome'] not in ('requested', 'started')
                              and self.update_stage(), what='runner decision')
        self.assertEqual(self.platform_bases('/LoadConfigFromFiles'), [a_path])
        self.assertEqual(self.platform_bases('/UpdateDBCfg'), [])     # no launch at all (never B)
        self.assertEqual(state['outcome'], 'not_started', output)
        self.assertIn('привязка прогона не совпадает', state['reason'])
        binding = self.journal()['runs'][-1]['scope']['profile_binding']
        self.assertEqual(state['admission_digest'], binding)           # inherited, not re-read
        code, output = self.status()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIsNone(self.apply_json())

    def test_profile_swapped_after_runner_check_launches_on_the_checked_snapshot(self):
        self._requested_only()
        a_path = str(self.root / 'demo-base')
        swapped = self.profile_b(environment='production')
        real = safe_apply.review_content_hash

        def last_check_then_swap(root, task):
            value = real(root, task)          # the last step of the admission check
            (self.root / '.v8-project.json').write_text(swapped, encoding='utf-8')  # window 2
            return value
        with patch.object(safe_apply, 'review_content_hash', side_effect=last_check_then_swap):
            code, output = self.launch_late()
        self.assertEqual(code, 0, output)
        # the arguments come from the snapshot that was checked: base A, never production B
        self.assertEqual(self.platform_bases('/UpdateDBCfg'), [a_path])
        self.assertNotIn(str(self.root / 'other-base'), '\n'.join(self.stages()))

    def test_profile_swapped_during_preparation_stops_before_the_load(self):
        self._repo_profile()
        swapped = self.profile_b()

        def guard_then_swap(*args, **kwargs):
            (self.root / '.v8-project.json').write_text(swapped, encoding='utf-8')
            return 0
        import safe_repository
        out = io.StringIO()
        argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root)]
        self.apply_review()
        report = self.root / 'specs/TASK-DEMO/06_change_report.md'
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text('## Изменённые файлы\n- ' + test_apply_batch.PLAN + '\n', encoding='utf-8')
        with patch.object(sys, 'argv', argv), patch.object(safe_apply, 'run_guard', side_effect=guard_then_swap), \
             patch.object(safe_repository, 'before_apply', return_value=None), \
             redirect_stdout(out), redirect_stderr(out):
            code = safe_apply.main()
        self.assertEqual(code, 2, out.getvalue())
        self.assertIn('профиль базы изменился во время подготовки apply', out.getvalue())
        self.assertEqual(self.stages(), [])                              # the infobase was not touched
        self.assertFalse(self.journal_file().exists())

    # --- masking of the persistent runner.log ---------------------------------------------------
    def assert_log_masked(self, values):
        stage = self.update_stage()
        log = (self.root / stage['runner_dir'] / 'runner.log').read_text(encoding='utf-8')
        self.assertIn('credentials:', log)                               # the diagnostics stay
        self.assertIn('stderr', log)
        for value in values:
            self.assertNotIn(value, log)
        return log

    def test_designer_out_and_stderr_masked_in_runner_log(self):
        self._repo_profile()
        code, output = self.apply(update='leak')
        self.assertEqual(code, 0, output)
        log = self.assert_log_masked([test_apply_batch.SECRET, test_apply_batch.REPO_SECRET,
                                      test_apply_batch.REPO_USER, test_apply_batch.REPO_SECRET_SUFFIX])
        self.assertIn('--- Log ---', log)                                # /Out reached the log, masked

    def test_ibcmd_output_masked_with_overlapping_credentials(self):
        fake = self.root / 'bin' / 'ibcmd'
        fake.parent.mkdir(exist_ok=True)
        fake.write_text('#!' + sys.executable + '\n' + IBCMD, encoding='utf-8')
        fake.chmod(0o755)
        self.db['v8path'] = str(fake)
        self.save_profile()
        password = 'fixture-user' + '-pw-77'                            # starts with the user name
        with patch.dict(os.environ, {'DEMO_DB_PASSWORD': password}):
            code, output = self.apply()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.update_stage()['signal'], 'platform-finished')
        log = self.assert_log_masked([password, 'fixture-user', '-pw-77'])
        self.assertIn('infobase config apply', log)

    def test_mask_values_merges_overlapping_and_nested_spans(self):
        text = 'a=SECRET12345 b=12345XY c=SECRET d=345'
        masked = safe_apply.mask_values(text, ['SECRET12', '12345XY', 'SECRET', '345'])
        for fragment in ('SECRET', '12345', 'XY', '345'):
            self.assertNotIn(fragment, masked)
        self.assertEqual(masked, 'a=*** b=*** c=*** d=***')

    # --- status of the current run; evidence only for it ---------------------------------------
    def test_status_reports_the_current_run_not_an_older_success(self):
        self._repo_profile()
        self.assertEqual(self.apply()[0], 0)
        first = self.apply_json()
        old_run = self.journal()['runs'][-1]['run_id']
        code, output = self.apply(load='error')                         # a newer run fails in the load
        self.assertNotEqual(code, 0, output)
        code, output = self.status()
        self.assertEqual(code, 1, output)
        new_run = self.journal()['runs'][-1]['run_id']
        self.assertNotEqual(new_run, old_run)
        self.assertIn(f'"run_id": "{new_run}"', output)
        self.assertIn('"phase": "load"', output)
        self.assertEqual(self.apply_json(), first)                       # nothing rewritten

    def test_status_of_a_newer_run_still_loading_is_running(self):
        self._repo_profile()
        self.assertEqual(self.apply()[0], 0)
        data = self.journal()
        data['runs'].append({'run_id': 'f' * 12, 'db': 'demo-test', 'task': 'TASK-DEMO',
                             'stages': [{'name': 'db-load-xml', 'outcome': 'started'}]})
        self.journal_file().write_text(json.dumps(data), encoding='utf-8')
        with safe_apply.FileLock(safe_apply.apply_lock_path(self.root, 'demo-test'), 0):
            code, output = self.status()
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('"run_id": "ffffffffffff"', output)
        code, output = self.status()                                     # the apply is gone: unknown
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)

    def test_older_success_never_overwrites_a_newer_apply_json(self):
        self._repo_profile()
        self.assertEqual(self.apply()[0], 0)
        old = self.journal()['runs'][-1]
        self.assertEqual(self.apply()[0], 0)
        newer = self.apply_json()
        self.assertEqual(newer['run_id'], self.journal()['runs'][-1]['run_id'])
        with redirect_stderr(io.StringIO()) as err:
            code = safe_apply.settle_update(self.root, 'TASK-DEMO', 'demo-test', self.db_with_repo(), old,
                                            [st for st in old['stages'] if st['name'] == 'db-update'][-1])
        self.assertEqual(code, 1)
        self.assertIn('актуальный прогон задачи', err.getvalue())
        self.assertEqual(self.apply_json(), newer)

    def db_with_repo(self):
        return json.loads((self.root / '.v8-project.json').read_text(encoding='utf-8'))['databases'][0]

    def test_current_run_changes_between_status_read_and_evidence_write(self):
        self._requested_only()
        self.assertEqual(self.launch_late()[0], 0)                       # confirmed, no evidence yet
        self.assertIsNone(self.apply_json())
        real = safe_apply.wait_update

        def read_then_new_run(root, task, db_id, run_id, seconds):
            result = real(root, task, db_id, run_id, seconds)
            data = self.journal()                                       # a new apply begins meanwhile
            data['runs'].append({'run_id': 'e' * 12, 'db': 'demo-test', 'task': 'TASK-DEMO', 'stages': []})
            self.journal_file().write_text(json.dumps(data), encoding='utf-8')
            return result
        with patch.object(safe_apply, 'wait_update', side_effect=read_then_new_run):
            code, output = self.status()
        self.assertEqual(code, 1, output)
        self.assertIn('актуальный прогон задачи — eeeeeeeeeeee', output)
        self.assertIsNone(self.apply_json())

    def test_invalid_update_limit_stops_before_refresh_and_load(self):
        self._repo_profile()
        self.db = self.db_with_repo()
        self.db['apply_update_timeout_seconds'] = 59
        self.save_profile()
        import safe_repository
        with patch.object(safe_repository, 'before_apply') as refresh, \
             patch.object(safe_apply, 'run_guard', return_value=0) as guard:
            out, err = io.StringIO(), io.StringIO()
            argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root)]
            with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
                code = safe_apply.main()
        self.assertEqual(code, 2, out.getvalue() + err.getvalue())
        self.assertIn('apply_update_timeout_seconds', err.getvalue())
        refresh.assert_not_called()
        guard.assert_not_called()
        self.assertEqual(self.stages(), [])                              # no platform call at all
        self.assertFalse(self.journal_file().exists())

    def test_update_limit_is_validated(self):
        self.assertEqual(safe_apply.update_timeout_seconds({}), safe_apply.DEFAULT_UPDATE_TIMEOUT_SECONDS)
        self.assertEqual(safe_apply.update_timeout_seconds({'apply_update_timeout_seconds': 7200}), 7200)
        for bad in (59, 86401, '600', 600.0, True):
            with self.assertRaises(ValueError):
                safe_apply.update_timeout_seconds({'apply_update_timeout_seconds': bad})


if __name__ == '__main__':
    unittest.main(verbosity=2)
