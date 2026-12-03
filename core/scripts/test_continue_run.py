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
        self.assertRefused(code, output, 'загрузка ещё выполняется', before)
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
