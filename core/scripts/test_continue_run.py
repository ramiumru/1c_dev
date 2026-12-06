#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""--continue-run and the kept load (pilot TASK-123125847, fictional fixtures).

The load of a run ended with an unknown outcome (the shell stopped waiting: exit 124), the platform
had finished. The run is continued: its load is confirmed on the main configuration (point dump ==
the run's verified snapshot), then UpdateDBCfg runs ONCE under the same run_id, no second load.
Real db-load-xml / db-update / db-verify-applied skills against the fake 1cv8 of test_confirm_applied.
"""
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_confirm_applied as base  # noqa: E402
from test_confirm_applied import PLAN, SRC, TASK, OBJECTS  # noqa: E402
import safe_apply  # noqa: E402


class ContinueRunTests(base.ConfirmAppliedTests):

    # --- helpers -------------------------------------------------------------------------------
    def apply_until_load_unknown(self, hang='4'):
        """A real apply whose shell stops waiting during the load; the kept load finishes later."""
        import safe_repository
        with patch.object(safe_repository, 'before_apply', return_value=None), \
             patch.object(safe_apply, 'stage_timeout_seconds', return_value=2):
            code, output = self.run_safe_apply(load='hang', hang_seconds=hang)
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        load = self.load_stage()
        self.assertEqual((load['outcome'], load['exit']), ('unknown', safe_apply.STAGE_TIMEOUT_EXIT))
        return load

    def load_stage(self):
        return [st for st in self.journal_run()['stages'] if st['name'] == 'db-load-xml'][-1]

    def keeper_result(self, seconds=60):
        folder = self.root / self.load_stage()['keeper_dir']
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if (folder / 'result.json').exists() and not safe_apply.load_keeper_state(self.root, self.load_stage())['alive']:
                return json.loads((folder / 'result.json').read_text(encoding='utf-8'))
            time.sleep(0.2)
        self.fail('the kept load did not record its result')

    def continue_run(self, **kw):
        return self.run_safe_apply(('--continue-run',), **kw)

    def platform(self, calls, what):
        return [c for c in calls if what in c]

    def apply_json(self):
        path = self.root / 'pilot-control' / TASK / 'repository' / 'apply.json'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def pilot_shaped_run(self):
        """As in the pilot journal: load unknown / exit 124, no signal, no keeper, no update stage;
        profile binding, capture and the verified snapshot kept."""
        snapshot = self.root / 'logs' / 'apply-snapshots' / f'{TASK}-pilot' / 'src'
        (snapshot / Path(PLAN).relative_to(SRC)).parent.mkdir(parents=True)
        (snapshot / Path(PLAN).relative_to(SRC)).write_bytes((self.root / PLAN).read_bytes())
        journal = safe_apply.ApplyJournal(self.root, TASK, 'demo-test')
        scope = safe_apply.run_scope(self.root, TASK, self._repo_db(), SRC, [PLAN])
        scope['profile_binding'] = safe_apply.profile_digest(safe_apply.read_profile_snapshot(self.root), 'demo-test')
        scope['load_snapshot'] = str(snapshot.relative_to(self.root))
        scope['review_content_hash'] = safe_apply.review_content_hash(self.root, TASK)
        journal.begin_run(scope)
        journal.start('db-load-xml', 540)
        journal.finish(safe_apply.STAGE_TIMEOUT_EXIT, None, require_finish=True)
        journal.run['load_snapshot_state'] = 'kept: load outcome unknown'
        journal._save()
        self._infobase_state(main=True, db=False)          # the platform did load; the owner saw it
        return journal.run['run_id']

    # --- 1. the long load keeps its result after the waiting shell stopped ---------------------
    def test_kept_load_result_survives_the_waiting_shell(self):
        self.apply_until_load_unknown()
        code, output = self.run_safe_apply(('--apply-status',))
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)   # the load still runs
        self.assertIn('"phase": "load"', output)
        result = self.keeper_result()
        self.assertEqual((result['exit'], result['signal'], result['timed_out']), (0, 'platform-finished', False))
        code, output = self.run_safe_apply(('--apply-status',))
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('"signal": "platform-finished"', output)
        self.assertIn('--continue-run', output)

    # --- 2. continuation: confirmed load, one update, same run, no reload ----------------------
    def test_continue_confirms_the_load_and_updates_once_under_the_same_run(self):
        self.apply_until_load_unknown()
        run_id = self.journal_run()['run_id']
        self.keeper_result()
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertEqual(code, 0, output)
        new = self.calls()[before:]
        self.assertEqual(self.platform(new, '/LoadConfigFromFiles'), [])     # no second load
        self.assertEqual(len(self.platform(new, '/DumpConfigToFiles')), 1)  # the point dump
        self.assertEqual(len(self.platform(new, '/UpdateDBCfg')), 1)        # the update, once
        data = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))
        self.assertEqual([r['run_id'] for r in data['runs']], [run_id])     # the same run
        load = self.load_stage()
        self.assertEqual((load['outcome'], load['original_outcome'], load['original_exit']),
                         ('succeeded', 'unknown', safe_apply.STAGE_TIMEOUT_EXIT))
        self.assertEqual(load['confirmed']['method'], safe_apply.CONTINUE_METHOD)
        self.assertTrue(load['confirmed']['keeper_proves_platform_end'])
        update = [st for st in self.journal_run()['stages'] if st['name'] == 'db-update'][-1]
        self.assertEqual((update['outcome'], update['signal']), ('succeeded', 'platform-finished'))
        evidence = self.apply_json()
        self.assertEqual((evidence['run_id'], evidence['method']), (run_id, 'safe_apply load+update succeeded'))
        self.assertEqual(evidence['load_confirmation']['method'], safe_apply.CONTINUE_METHOD)
        self.assertEqual(safe_apply.unresolved_for_database(self.root, 'demo-test'), [])
        # publication: the usual checks — the evidence of this run passes, a fresh diff is still required
        import repository_support
        self.assertIn('unchanged Harness apply', self.publication())
        with self.assertRaisesRegex(ValueError, 'fresh diff'):
            repository_support.find_diff_receipt(self.root, TASK, self._repo_db(), OBJECTS)
        time.sleep(0.01)
        diff = self._receipt('29991231T000000000000Z-0009', {'operation': 'diff', 'state': 'succeeded',
                                                              'objects': OBJECTS, 'repository_version': 7})
        (diff.parent / 'report.txt').write_text('diff', encoding='utf-8')
        self.assertEqual(repository_support.find_diff_receipt(self.root, TASK, self._repo_db(), OBJECTS), str(diff))
        # a second continuation launches nothing
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.calls()[before:], [])

    def test_pilot_shaped_run_without_keeper_is_confirmed_by_the_point_dump(self):
        run_id = self.pilot_shaped_run()
        code, output = self.continue_run()
        self.assertEqual(code, 0, output)
        load = self.load_stage()
        self.assertEqual(load['confirmed']['keeper_result'], None)
        self.assertFalse(load['confirmed']['keeper_proves_platform_end'])
        self.assertEqual(self.platform(self.calls(), '/LoadConfigFromFiles'), [])
        self.assertEqual(len(self.platform(self.calls(), '/UpdateDBCfg')), 1)
        self.assertEqual(self.apply_json()['run_id'], run_id)
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: load succeeded')

    # --- 2b. the confirmed transition survives a stop and a missing budget ---------------------
    def assert_continued_once(self, run_id, before):
        new = self.calls()[before:]
        self.assertEqual(self.platform(self.calls(), '/LoadConfigFromFiles'), [])
        self.assertEqual(len(self.platform(new, '/UpdateDBCfg')), 1)
        data = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))
        self.assertEqual([r['run_id'] for r in data['runs']], [run_id])
        self.assertEqual(len([st for st in data['runs'][0]['stages'] if st['name'] == 'db-update']), 1)
        self.assertEqual(self.apply_json()['run_id'], run_id)
        self.assertEqual(self.load_stage()['original_outcome'], 'unknown')

    def test_budget_exhausted_after_confirmation_repeat_updates_once(self):
        run_id = self.pilot_shaped_run()
        snapshot = self.root / self.journal_run()['scope']['load_snapshot']
        before = len(self.calls())
        with patch.object(safe_apply, 'UPDATE_REQUEST_MIN_SECONDS', 10 ** 6):
            code, output = self.run_safe_apply(('--continue-run', '--shell-budget-seconds', '600'))
        self.assertEqual(code, safe_apply.BUDGET_EXIT, output)
        self.assertEqual(self.load_stage()['outcome'], 'succeeded')          # confirmation recorded
        self.assertNotIn('db-update', [st['name'] for st in self.journal_run()['stages']])
        self.assertTrue(snapshot.is_dir())                                  # kept for the repeat
        self.assertEqual(self.platform(self.calls()[before:], '/UpdateDBCfg'), [])
        code, output = self.continue_run()
        self.assertEqual(code, 0, output)
        self.assert_continued_once(run_id, before)
        self.assertFalse(snapshot.exists())                                 # settled after the request

    def test_verification_and_update_wait_share_the_default_shell_deadline(self):
        import os
        run_id = self.pilot_shaped_run()
        new_budget = safe_apply.ShellBudget
        run_skill = safe_apply.run_skill
        budgets = []

        def remember_budget(started, seconds):
            budget = new_budget(started, seconds)
            budgets.append(budget)
            return budget

        def verify_with_elapsed_time(name, args, directory):
            code = run_skill(name, args, directory)
            if name == safe_apply.VERIFY_SKILL:
                # Simulate the verification using up all but two seconds of the shared deadline.
                budgets[0].work_until = time.monotonic() + 2
            return code

        with patch.object(safe_apply, 'ShellBudget', side_effect=remember_budget), \
             patch.object(safe_apply, 'run_skill', side_effect=verify_with_elapsed_time), \
             patch.object(safe_apply, 'UPDATE_REQUEST_MIN_SECONDS', 1), \
             patch.dict(os.environ, {'FAKE_V8_UPDATE': 'hang_applied', 'FAKE_V8_HANG_SECONDS': '6'}):
            code, output = self.continue_run()
        self.assertLess(time.monotonic(), budgets[0].work_until + 2)
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('--apply-status', output)
        self.assertFalse((self.root / 'pilot-control' / TASK / 'repository' / 'apply.json').exists())
        code, output = self.run_safe_apply(('--apply-status', '--wait-seconds', '30', '--shell-budget-seconds', '120'))
        self.assertEqual(code, 0, output)
        run = self.journal_run()
        self.assertEqual(run['run_id'], run_id)
        update = next(stage for stage in run['stages'] if stage['name'] == 'db-update')
        self.assertEqual((update['outcome'], update['signal']), ('succeeded', 'platform-finished'))
        self.assertEqual(update['background_launch']['method'], 'posix_session')
        self.assertEqual(len(self.platform(self.calls(), '/UpdateDBCfg')), 1)

    def test_stop_after_confirmation_repeat_updates_once(self):
        run_id = self.pilot_shaped_run()
        before = len(self.calls())
        with patch.object(safe_apply, '_continue_with_update', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):                      # the shell is gone here
                self.continue_run()
        self.assertEqual(self.load_stage()['outcome'], 'succeeded')
        self.assertTrue((self.root / self.journal_run()['scope']['load_snapshot']).is_dir())
        code, output = self.continue_run()
        self.assertEqual(code, 0, output)
        self.assert_continued_once(run_id, before)

    # --- 2d. stop between the journaled update request and the runner process -----------------
    def stop_before_runner(self, grace=None):
        """--continue-run is interrupted right after the request is journaled, before the runner
        process exists; the request's token is kept to play the late old runner later."""
        tokens = []

        def journaled_then_gone(root, task, db_id, run_id, token):
            tokens.append(token)
            raise KeyboardInterrupt            # the shell is gone: no runner was started
        patches = [patch.object(safe_apply, '_spawn_update_runner', side_effect=journaled_then_gone)]
        if grace is not None:
            patches.append(patch.object(safe_apply, 'UPDATE_LAUNCH_GRACE_SECONDS', grace))
        for p in patches:
            p.start()
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.continue_run()
        finally:
            for p in patches:
                p.stop()
        return tokens[0]

    def update_stages(self):
        return [st for st in self.journal_run()['stages'] if st['name'] == 'db-update']

    def test_stop_between_request_and_runner_then_continue_once(self):
        run_id = self.pilot_shaped_run()
        snapshot = self.root / self.journal_run()['scope']['load_snapshot']
        before = len(self.calls())
        old_token = self.stop_before_runner(grace=0)          # its launch deadline is already over
        self.assertEqual([st['outcome'] for st in self.update_stages()], ['requested'])
        self.assertTrue(snapshot.is_dir())                    # kept: the hand-over did not happen
        self.assertEqual(self.platform(self.calls()[before:], '/UpdateDBCfg'), [])
        code, output = self.continue_run()
        self.assertEqual(code, 0, output)
        new = self.calls()[before:]
        self.assertEqual(self.platform(self.calls(), '/LoadConfigFromFiles'), [])
        self.assertEqual(len(self.platform(new, '/UpdateDBCfg')), 1)
        data = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))
        self.assertEqual([r['run_id'] for r in data['runs']], [run_id])
        stages = self.update_stages()
        self.assertEqual([st['outcome'] for st in stages], ['not_started', 'succeeded'])
        self.assertIn('superseded by --continue-run', stages[0]['reason'])
        self.assertNotEqual(stages[0]['runner_dir'], stages[1]['runner_dir'])
        self.assertEqual(self.apply_json()['run_id'], run_id)
        self.assertFalse(snapshot.exists())                   # settled after the runner's fence
        # the late runner of the abandoned request starts nothing
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(safe_apply.run_update_job(self.root, TASK, 'demo-test', run_id, old_token), 1)
        self.assertIn('no valid launch token', err.getvalue())
        self.assertEqual(len(self.platform(self.calls()[before:], '/UpdateDBCfg')), 1)
        self.assertEqual([st['outcome'] for st in self.update_stages()], ['not_started', 'succeeded'])

    def test_request_that_may_still_start_blocks_the_repeat(self):
        run_id = self.pilot_shaped_run()
        old_token = self.stop_before_runner()                 # deadline 120 s ahead: may still start
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('может запустить фоновый исполнитель', output)
        self.assertEqual([st['outcome'] for st in self.update_stages()], ['requested'])
        self.assertEqual(self.calls()[before:], [])
        # the late old runner of that request is still the only one allowed: it runs it once
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            self.assertEqual(safe_apply.run_update_job(self.root, TASK, 'demo-test', run_id, old_token), 0)
        self.assertEqual(len(self.platform(self.calls()[before:], '/UpdateDBCfg')), 1)
        code, output = self.continue_run()                    # finished: nothing more to continue
        self.assertNotEqual(code, 0, output)
        self.assertEqual(len(self.platform(self.calls()[before:], '/UpdateDBCfg')), 1)

    def test_runner_that_passed_its_fence_blocks_the_repeat(self):
        run_id = self.pilot_shaped_run()
        before = len(self.calls())
        self.stop_before_runner(grace=0)
        path = safe_apply.journal_path(self.root, TASK, 'demo-test')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['runs'][-1]['stages'][-1].update(outcome='started', started_at='2026-12-04T00:00:00+00:00')
        path.write_text(json.dumps(data), encoding='utf-8')   # it may have begun UpdateDBCfg, then died
        code, output = self.continue_run()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('мог начать UpdateDBCfg', output)
        self.assertEqual(self.platform(self.calls()[before:], '/UpdateDBCfg'), [])
        self.assertEqual([st['outcome'] for st in self.update_stages()], ['started'])

    # --- 2e. snapshot cleanup after the hand-over: bound to the run's admitted profile ---------
    def updated_but_not_settled(self):
        """--continue-run stopped before its runner; the runner of that request then ran the update
        (no cleanup happened yet): the snapshot with its ConfigDumpInfo.xml waits for --apply-status."""
        run_id = self.pilot_shaped_run()
        snapshot = self.root / self.journal_run()['scope']['load_snapshot']
        (snapshot / safe_apply.LOAD_SERVICE_FILE).write_text('<dump>A after load</dump>', encoding='utf-8')
        token = self.stop_before_runner()
        import io
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            self.assertEqual(safe_apply.run_update_job(self.root, TASK, 'demo-test', run_id, token), 0)
        self.assertEqual(self.update_stages()[-1]['outcome'], 'succeeded')
        self.assertTrue(snapshot.is_dir())
        return run_id, snapshot

    def test_status_keeps_the_snapshot_when_the_profile_changed_to_b(self):
        run_id, snapshot = self.updated_but_not_settled()
        a_text = (self.root / '.v8-project.json').read_text(encoding='utf-8')
        b_src = 'projects/other/src'
        b_dump = self.root / b_src / safe_apply.LOAD_SERVICE_FILE
        b_dump.parent.mkdir(parents=True)
        b_dump.write_text('<dump>B</dump>', encoding='utf-8')
        a_dump = self.root / SRC / safe_apply.LOAD_SERVICE_FILE
        a_before = a_dump.read_bytes() if a_dump.exists() else None
        self.db['configSrc'] = b_src                              # profile A -> B
        self._save_profile()
        code, output = self.run_safe_apply(('--apply-status',))
        self.assertEqual(code, 2, output)
        self.assertIn('отличается от профиля, допущенного для прогона', output)
        self.assertTrue(snapshot.is_dir())                        # kept
        self.assertEqual(b_dump.read_text(encoding='utf-8'), '<dump>B</dump>')   # B untouched
        self.assertEqual(a_dump.read_bytes() if a_dump.exists() else None, a_before)
        self.assertNotEqual(self.journal_run().get('load_snapshot_state', ''), 'removed: load succeeded')
        self.assertIsNone(self.apply_json())
        # profile A again: the regular cleanup and the evidence go through
        (self.root / '.v8-project.json').write_text(a_text, encoding='utf-8')
        code, output = self.run_safe_apply(('--apply-status',))
        self.assertEqual(code, 0, output)
        self.assertFalse(snapshot.exists())
        self.assertEqual(a_dump.read_text(encoding='utf-8'), '<dump>A after load</dump>')
        self.assertEqual(b_dump.read_text(encoding='utf-8'), '<dump>B</dump>')
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: load succeeded')
        self.assertEqual(self.apply_json()['run_id'], run_id)

    def test_status_cleans_up_with_an_unchanged_profile(self):
        run_id, snapshot = self.updated_but_not_settled()
        code, output = self.run_safe_apply(('--apply-status',))
        self.assertEqual(code, 0, output)
        self.assertFalse(snapshot.exists())
        self.assertEqual((self.root / SRC / safe_apply.LOAD_SERVICE_FILE).read_text(encoding='utf-8'),
                         '<dump>A after load</dump>')
        self.assertEqual(self.apply_json()['run_id'], run_id)

    # --- 2c. operator recovery and the load keeper ---------------------------------------------
    def operator(self):
        return {'by': 'operator-terminal', 'action': 'x', 'at': 'y', 'os_user': 'z'}

    def resolve(self, side_effect=None):
        with patch.object(safe_apply.operator_confirm, 'require',
                          side_effect=side_effect or (lambda *a, **k: self.operator())):
            return self.run_safe_apply(('--resolve-unknown-outcome', 'checked: owner verified'))

    def launchable_keeper_request(self):
        """The pilot-shaped run plus a kept load whose keeper has not claimed its request yet."""
        run_id = self.pilot_shaped_run()
        folder = safe_apply.load_stage_dir(self.root, TASK, run_id)
        folder.mkdir(parents=True)
        from datetime import datetime, timedelta, timezone
        (folder / 'keeper.request').write_text(json.dumps(
            {'deadline': (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()}), encoding='utf-8')
        path = safe_apply.journal_path(self.root, TASK, 'demo-test')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['runs'][-1]['stages'][0]['keeper_dir'] = str(folder.relative_to(self.root))
        path.write_text(json.dumps(data), encoding='utf-8')
        return run_id, folder

    def assertNothingClosed(self, before_calls, snapshot):
        self.assertNotIn('resolution', self.journal_run())
        self.assertTrue(snapshot.is_dir())
        self.assertEqual(self.calls()[before_calls:], [])                   # no new apply started
        self.assertEqual(len(json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test')
                                        .read_text(encoding='utf-8'))['runs']), 1)

    def test_resolve_refused_while_the_kept_load_runs_then_allowed_after_its_stop(self):
        self.apply_until_load_unknown(hang='8')
        snapshot = self.root / self.journal_run()['scope']['load_snapshot']
        before = len(self.calls())
        attested = []
        code, output = self.resolve(side_effect=lambda *a, **k: attested.append(1) or self.operator())
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertEqual(attested, [])                                      # refused before any attestation
        self.assertNothingClosed(before, snapshot)
        self.keeper_result()
        import safe_repository
        with patch.object(safe_repository, 'before_apply', return_value=None):
            code, output = self.resolve()
        self.assertEqual(code, 0, output)
        self.assertIn('resolution', json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test')
                                               .read_text(encoding='utf-8'))['runs'][0])

    def test_keeper_starting_during_attestation_blocks_the_resolution(self):
        run_id, folder = self.launchable_keeper_request()
        snapshot = self.root / self.journal_run()['scope']['load_snapshot']
        before = len(self.calls())
        holder = []

        def keeper_starts_while_operator_types(*a, **k):
            holder.append(safe_apply.FileLock(folder / 'keeper.alive', 0).__enter__())
            return self.operator()
        try:
            code, output = self.resolve(side_effect=keeper_starts_while_operator_types)
        finally:
            for lock in holder:
                lock.__exit__(None, None, None)
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('хранитель загрузки жив', output)
        self.assertNothingClosed(before, snapshot)

    def test_attested_resolution_poisons_an_unclaimed_keeper_request(self):
        run_id, folder = self.launchable_keeper_request()
        code, output = self.run_safe_apply(('--confirm-applied',))          # no attestation: waits
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertFalse((folder / 'keeper.claim').exists())
        import safe_repository
        with patch.object(safe_repository, 'before_apply', return_value=None):
            code, output = self.resolve()
        self.assertEqual(code, 0, output)
        self.assertIn('operator resolution', (folder / 'keeper.claim').read_text(encoding='utf-8'))
        before = len(self.calls())
        skill = self.root / '.kilo/skills/db-load-xml/scripts/db-load-xml.ps1'
        job = {'cmd': ['pwsh', '-NoProfile', '-File', str(skill)], 'dir': str(folder), 'limit': 60, 'marker': ''}
        late = subprocess.run([sys.executable, str(Path(safe_apply.__file__).with_name('stage_keeper.py'))],
                              input=json.dumps(job), capture_output=True, text=True, timeout=60)
        self.assertEqual(late.returncode, 2)
        self.assertIn('already claimed', late.stderr)
        self.assertFalse((folder / 'result.json').exists())
        self.assertEqual(self.calls()[before:], [])

    # --- 3. refusals: nothing is started ----------------------------------------------------
    def assertRefused(self, code, output, text, before):
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn(text, output)
        self.assertNotIn('db-update', [st['name'] for st in self.journal_run()['stages']])
        self.assertEqual(self.platform(self.calls()[before:], '/UpdateDBCfg'), [])
        self.assertEqual(self.platform(self.calls()[before:], '/LoadConfigFromFiles'), [])
        self.assertIsNone(self.apply_json())
        self.assertEqual(self.load_stage()['outcome'], 'unknown')

    def test_refused_while_the_kept_load_still_runs(self):
        self.apply_until_load_unknown(hang='8')
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertEqual(code, safe_apply.UPDATE_RUNNING_EXIT, output)
        self.assertIn('ещё выполняется или может стартовать под хранителем стадии', output)
        self.assertEqual(self.load_stage()['outcome'], 'unknown')
        self.assertEqual(self.calls()[before:], [])                     # not even a dump
        self.keeper_result()

    def test_refused_when_the_task_files_differ_from_the_snapshot(self):
        self.pilot_shaped_run()
        self._write(PLAN, '// edited after the interrupted run\r\n')
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertRefused(code, output, 'изменены', before)
        self.assertEqual(self.calls()[before:], [])

    def test_refused_when_the_main_configuration_differs(self):
        run_id = self.pilot_shaped_run()
        import shutil
        shutil.rmtree(self.ib / '.fake-main')                           # the change is not in the main config
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertRefused(code, output, 'не совпадает с исходником', before)
        self.assertEqual(len(self.platform(self.calls()[before:], '/DumpConfigToFiles')), 1)
        self.assertEqual(self.journal_run()['run_id'], run_id)

    def test_refused_while_a_process_refers_to_the_infobase(self):
        self.pilot_shaped_run()
        holder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', '/F', str(self.ib)])
        self.addCleanup(holder.kill)
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertRefused(code, output, 'refers to this infobase', before)
        self.assertEqual(self.calls()[before:], [])

    def test_refused_when_the_profile_is_not_the_admitted_one(self):
        self.pilot_shaped_run()
        self.db['allow_apply'] = True                                   # any change of the record
        self._save_profile()
        before = len(self.calls())
        code, output = self.continue_run()
        self.assertRefused(code, output, 'отличается от профиля, допущенного', before)

    def test_refused_when_the_load_outcome_is_known(self):
        self.pilot_shaped_run()
        data = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))
        data['runs'][-1]['stages'][0]['outcome'] = 'failed_after_launch'
        safe_apply.journal_path(self.root, TASK, 'demo-test').write_text(json.dumps(data), encoding='utf-8')
        code, output = self.continue_run()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('только для прогона с неизвестным исходом загрузки', output)
        self.assertEqual(self.platform(self.calls(), '/UpdateDBCfg'), [])

    # --- 3b. a matching dump proves nothing when the platform reported a failure -----------------
    def assert_platform_failure_refused(self, mode, reason, args=('--continue-run',)):
        before = len(self.calls())
        code, output = self.run_safe_apply(args, dump=mode)
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, output)
        self.assertIn('точечная выгрузка не завершена', output)
        self.assertIn(reason, output)
        self.assertIn('Совпадение файлов в этом случае ничего не подтверждает', output)
        self.assertNotIn('не совпадает с исходником', output)        # the precise reason, not a file mismatch
        new = self.calls()[before:]
        self.assertEqual(len(self.platform(new, '/DumpConfigToFiles')), 1)
        self.assertEqual(self.platform(new, '/UpdateDBCfg'), [])
        self.assertEqual(self.platform(new, '/LoadConfigFromFiles'), [])
        self.assertIsNone(self.apply_json())
        attempt = sorted((self.root / 'pilot-control' / TASK / 'apply-verify').glob('*/verify.json'))[-1]
        dumped = attempt.parent / 'main' / Path(PLAN).relative_to(SRC)
        self.assertEqual(dumped.read_bytes(), (self.root / PLAN).read_bytes())   # the file itself matched
        last = self.journal_run()['verifications'][-1]
        self.assertEqual(last['state'], 'not_verified')
        self.assertIn(reason, last['failure'])
        self.assertEqual(last['files'], [])          # the outcome is checked before any file is compared
        return output, json.loads(attempt.read_text(encoding='utf-8-sig'))

    def test_continue_refused_when_verify_reports_a_repository_connection_failure(self):
        self.pilot_shaped_run()
        self.assert_platform_failure_refused('repo_conn', 'ошибка подключения')
        self.assertEqual(self.load_stage()['outcome'], 'unknown')
        self.assertNotIn('db-update', [st['name'] for st in self.journal_run()['stages']])

    def test_continue_refused_when_the_dump_did_not_complete(self):
        self.pilot_shaped_run()
        self.assert_platform_failure_refused('incomplete', 'completed=false')
        self.assertEqual(self.load_stage()['outcome'], 'unknown')

    def test_continue_refused_on_an_out_failure_the_skill_did_not_classify(self):
        self.pilot_shaped_run()
        self.assert_platform_failure_refused('auth_out', 'Ошибка аутентификации')
        self.assertEqual(self.load_stage()['outcome'], 'unknown')

    def test_continue_refused_in_the_installer_scenario_of_task_123125847(self):
        # dump-main: exit 0, /DumpResult 0, file dumped; /Out: "Authentication error!" and the
        # repository connection line; the skill's report: ok=false, completed=false
        self.pilot_shaped_run()
        _, report = self.assert_platform_failure_refused('auth_repo', 'Authentication error!')
        step = [st for st in report['steps'] if st['step'] == 'dump-main'][0]
        self.assertEqual((step['exit'], step['dump_result'], step['ok']), (0, 0, False))
        self.assertIs(report['completed'], False)
        self.assertEqual(self.load_stage()['outcome'], 'unknown')

    def test_english_authentication_error_any_case_refused_even_when_verify_is_completed(self):
        self.pilot_shaped_run()
        _, report = self.assert_platform_failure_refused('auth_en_upper', 'AUTHENTICATION ERROR!')
        self.assertIs(report['completed'], True)      # the skill missed it; safe_apply does not
        self.assertEqual(self.load_stage()['outcome'], 'unknown')

    def test_confirm_applied_refused_on_a_connection_failure_with_matching_files(self):
        self._interrupted_run()
        self._infobase_state(main=True, db=False)
        self.assert_platform_failure_refused('repo_conn', 'ошибка подключения', args=('--confirm-applied',))
        self.assertNotIn('resolution', self.journal_run())

    # --- 4. existing recovery stays available -------------------------------------------------
    def test_resolve_still_closes_an_unknown_load(self):
        self.pilot_shaped_run()
        with patch.object(safe_apply.operator_confirm, 'require',
                          return_value={'by': 'operator-terminal', 'action': 'x', 'at': 'y', 'os_user': 'z'}):
            code, output = self.run_safe_apply(('--resolve-unknown-outcome', 'checked: owner verified', '--dry-run'))
        self.assertEqual(code, 0, output)


def load_tests(loader, tests, pattern):
    """Only the tests defined here; the fixture's own tests run in test_confirm_applied."""
    suite = unittest.TestSuite()
    for name in sorted(vars(ContinueRunTests)):
        if name.startswith('test_'):
            suite.addTest(ContinueRunTests(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=2)
