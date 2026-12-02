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
        self.assertIn('ещё выполняет фоновый исполнитель', output)
        self.assertNotIn('resolution', self.journal()['runs'][-1])
        # a second runner for the same request
        runner = subprocess.run([sys.executable, str(SCRIPTS / 'safe_apply.py'), '--task', 'TASK-DEMO', '--db',
                                 'demo-test', '--project-root', str(self.root), '--run-update-job', run_id],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(runner.returncode, 1)
        log = (self.root / self.update_stage()['runner_dir'] / 'runner.log').read_text(encoding='utf-8')
        self.assertIn('another runner of this request is alive', log)
        self.wait_for(lambda: 'update' in self.done(), what='platform finished')
        self.assertEqual(self.status(wait=30)[0], 0)
        runner = subprocess.run([sys.executable, str(SCRIPTS / 'safe_apply.py'), '--task', 'TASK-DEMO', '--db',
                                 'demo-test', '--project-root', str(self.root), '--run-update-job', run_id],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(runner.returncode, 1)
        log = (self.root / self.update_stage()['runner_dir'] / 'runner.log').read_text(encoding='utf-8')
        self.assertIn('request already claimed', log)
        self.assertEqual(self.platform_updates(), 1)
        self.assertEqual(sum('/LoadConfigFromFiles' in c for c in self.stages()), loads)

    # --- boundaries of the hand-over --------------------------------------------------------
    def _requested_only(self):
        """A load succeeded and the update was requested, but no runner was started."""
        self._repo_profile()
        with patch.object(safe_apply, '_spawn_update_runner', return_value=None), \
             patch.object(safe_apply, 'wait_update',
                          side_effect=lambda r, t, d, run_id, s: safe_apply.update_state(r, t, d, run_id)):
            code, output = self.apply()
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('"state"', self.status()[1])
        return self.update_stage()

    def test_unclaimed_request_after_deadline_never_starts(self):
        stage = self._requested_only()
        self.assertEqual(stage['outcome'], 'requested')
        data = self.journal()
        data['runs'][-1]['stages'][-1]['launch_deadline'] = '2000-01-01T00:00:00+00:00'
        self.journal_file().write_text(json.dumps(data), encoding='utf-8')
        code, output = self.status()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('"state": "not_launched"', output)
        # a late runner finds the poisoned claim and starts nothing
        self.assertEqual(safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', data['runs'][-1]['run_id']), 1)
        self.assertEqual(self.platform_updates(), 0)

    def test_runner_refuses_when_profile_changed_after_request(self):
        stage = self._requested_only()
        self.db['username'] = 'another-user'
        (self.root / '.v8-project.json').write_text(json.dumps({'databases': [self.db]}), encoding='utf-8')
        run_id = self.journal()['runs'][-1]['run_id']
        self.assertEqual(safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id), 1)
        stage = self.update_stage()
        self.assertEqual(stage['outcome'], 'not_started')
        self.assertIn('profile changed', stage['reason'])
        self.assertEqual(self.platform_updates(), 0)

    def test_operator_resolution_poisons_an_unstarted_request(self):
        stage = self._requested_only()
        run_id = self.journal()['runs'][-1]['run_id']
        code, output = self.apply(extra=('--resolve-unknown-outcome', 'checked: update never started'))
        self.assertEqual(code, 0, output)                               # the new run of the task
        self.assertIn('resolution', self.journal()['runs'][0])
        self.assertEqual(safe_apply.run_update_job(self.root, 'TASK-DEMO', 'demo-test', run_id), 1)
        first = [s for s in self.journal()['runs'][0]['stages'] if s['name'] == 'db-update'][-1]
        self.assertEqual(first['outcome'], 'requested')                 # the old request never ran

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
        self.assertIn('не запрашивалось', output)
        out = io.StringIO()
        argv = ['safe_apply.py', '--task', 'TASK-DEMO', '--db', 'demo-test', '--project-root', str(self.root),
                '--apply-status', '--dry-run']
        with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(safe_apply.main(), 2)

    def test_update_limit_is_validated(self):
        self.assertEqual(safe_apply.update_timeout_seconds({}), safe_apply.DEFAULT_UPDATE_TIMEOUT_SECONDS)
        self.assertEqual(safe_apply.update_timeout_seconds({'apply_update_timeout_seconds': 7200}), 7200)
        for bad in (59, 86401, '600', 600.0, True):
            with self.assertRaises(ValueError):
                safe_apply.update_timeout_seconds({'apply_update_timeout_seconds': bad})


if __name__ == '__main__':
    unittest.main(verbosity=2)
