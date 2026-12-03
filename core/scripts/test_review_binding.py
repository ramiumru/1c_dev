#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Связь spec → review → apply через штатные точки входа (вымышленные фикстуры, подставной 1cv8).

- guard отклоняет файлы 06 вне «Затрагиваемых файлов» spec и неразбираемые границы spec;
- положительное review связано с точным списком файлов 06 и их содержимым (content_hash,
  review_fingerprint.py); изменение списка или содержимого после review требует повторного review;
- загружается и записывается в evidence тот снимок, который совпал с review; изменение
  исходника между guard и загрузкой или во время apply не даёт evidence;
- старый review.md без content_hash: новая загрузка и подтверждение старого прогона просят
  повторного review; Harness отпечаток за ревьюера не пишет; ранее записанный apply.json
  остаётся действительным.
Фикстура — из test_confirm_applied (её тесты здесь не повторяются).
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_confirm_applied as base  # noqa: E402
from test_confirm_applied import PLAN, SRC, TASK, OBJECTS  # noqa: E402
import repository_support  # noqa: E402
import review_fingerprint  # noqa: E402
import safe_apply  # noqa: E402
import test_apply_batch  # noqa: E402

EXTRA = SRC + '/CommonModules/Other/Ext/Module.bsl'


class ReviewBinding(base.ConfirmAppliedTests):
    # --- helpers -----------------------------------------------------------------------------
    def write_sdd(self, spec_files=(PLAN,), report_files=None, reviewed_files=None, content_hash=True,
                  spec_lines=None):
        """spec lists spec_files; 06 lists report_files; the reviewer fingerprinted reviewed_files."""
        from scope_hash import compute_scope_hash
        report_files = list(report_files or spec_files)
        reviewed_files = list(reviewed_files or report_files)
        lines = spec_lines if spec_lines is not None else ''.join(f'- {f}\n' for f in spec_files)
        body = '# Spec\n\n## Границы изменения\nТолько модули Demo/Other.\n\n## Затрагиваемые файлы\n' + lines
        h = compute_scope_hash(body)
        self._write(f'specs/{TASK}/03_solution_spec.md',
                    '```yaml\nstatus: approved\nrisk: low\napproved_by: user\napproved_at: 2026-11-20T10:00:00+03:00\n'
                    f'spec_version: 1\nscope_hash: {h}\n```\n' + body)
        self._write(f'specs/{TASK}/06_change_report.md', f'```yaml\nspec_version: 1\nscope_hash: {h}\n```\n'
                    '## Изменённые файлы\n' + ''.join(f'- {f}\n' for f in report_files))
        content = (f'content_hash: {review_fingerprint.compute(self.root, reviewed_files)}\n' if content_hash else '')
        self._write(f'pilot-control/{TASK}/review.md', '```yaml\nverdict: approved\nreviewed_by: 1c-reviewer\n'
                    f'reviewed_at: 2026-11-20T11:00:00+03:00\nspec_version: 1\nscope_hash: {h}\n{content}```\n')
        return h

    def apply_real_guard(self, **modes):
        import safe_repository
        self.db['backup_mode'] = 'external'           # the backup gate is not what is tested here
        self._save_profile()
        self.recapture()
        with patch.object(safe_repository, 'before_apply', return_value=None):
            return self.run_safe_apply(guard=None, **modes)

    def recapture(self):
        """The profile changed (backup_mode): the task's capture belongs to the new profile hash."""
        import uuid
        if not any(json.loads(p.read_text(encoding='utf-8')).get('profile_hash') ==
                   repository_support.fingerprint(self._repo_db()) for p in self._repository_receipts()):
            self._receipt('20261101T000001000000Z-' + uuid.uuid4().hex[:4], {
                'operation': 'lock', 'state': 'succeeded', 'objects': OBJECTS, 'acquired_now': OBJECTS,
                'lock_kind': 'acquire', 'started_at': '2026-11-01T00:00:01+00:00'})

    def guard_cli(self, op):
        r = subprocess.run([sys.executable, str(base.SCRIPTS / 'applier_guard.py'), '--task', TASK, '--db', 'demo-test',
                            '--op', op, '--project-root', str(self.root), '--config', str(self.root / '.v8-project.json'),
                            '--specs-dir', str(self.root / 'specs')], capture_output=True, text=True, encoding='utf-8')
        return r.returncode, r.stdout + r.stderr

    def assertNoPlatform(self):
        self.assertFalse([c for c in self.calls() if '/LoadConfigFromFiles' in c or '/UpdateDBCfg' in c])

    # --- spec boundaries -----------------------------------------------------------------------
    def test_file_outside_the_approved_spec_is_refused(self):
        self._write(EXTRA, '// other\n')
        self.write_sdd(spec_files=(PLAN,), report_files=(PLAN, EXTRA))
        for op in ('load-xml', 'verify-loaded'):
            code, out = self.guard_cli(op)
            self.assertEqual(code, 1, out)
            self.assertIn('файлы вне согласованной spec', out)
        code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertNoPlatform()

    def test_unparseable_spec_boundaries_are_refused_with_a_reason(self):
        self.write_sdd(spec_lines='- форма элемента справочника Demo\n- ' + PLAN + '\n')
        code, out = self.guard_cli('load-xml')
        self.assertEqual(code, 1, out)
        self.assertIn('не разбирается однозначно', out)

    def test_spec_subset_and_template_format_pass(self):
        self._write(EXTRA, '// other\n')
        # backticks + description, as in the public templates; 06 may list fewer files than the spec
        self.write_sdd(spec_lines=f'- `{PLAN}` — модуль\n- {EXTRA}\n', report_files=(PLAN,))
        code, out = self.guard_cli('verify-loaded')
        self.assertEqual(code, 0, out)

    # --- review fingerprint ---------------------------------------------------------------------
    def test_fingerprint_command(self):
        self.write_sdd()
        r = subprocess.run([sys.executable, str(base.SCRIPTS / 'review_fingerprint.py'), '--task', TASK,
                            '--project-root', str(self.root)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'content_hash: {review_fingerprint.compute(self.root, [PLAN])}', r.stdout)
        self.assertIn(PLAN, r.stdout)

    def test_list_changed_after_review_requires_a_new_review(self):
        self._write(EXTRA, '// other\n')
        self.write_sdd(spec_files=(PLAN, EXTRA), report_files=(PLAN, EXTRA), reviewed_files=(PLAN,))
        code, out = self.guard_cli('load-xml')
        self.assertEqual(code, 1, out)
        self.assertIn('изменены после review', out)
        code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertNoPlatform()

    def test_content_changed_after_review_requires_a_new_review(self):
        self.write_sdd()
        self._write(PLAN, '// edited after the review\n')
        code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertIn('изменены после review', out)
        self.assertNoPlatform()

    # --- the reviewed snapshot is what is loaded and recorded ----------------------------------
    def test_reviewed_snapshot_is_applied_and_recorded(self):
        self.write_sdd()
        reviewed = review_fingerprint.compute(self.root, [PLAN])
        code, out = self.apply_real_guard()
        self.assertEqual(code, 0, out)
        self.assertEqual(sum('/LoadConfigFromFiles' in c for c in self.calls()), 1)
        apply = json.loads(self.apply_json().read_text(encoding='utf-8'))
        self.assertEqual(apply['review_content_hash'], reviewed)
        self.assertEqual(review_fingerprint.from_hashes([PLAN], apply['file_hashes']), reviewed)
        self.assertEqual(self.journal_run()['scope']['review_content_hash'], reviewed)
        self.assertIn('unchanged Harness apply', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))

    def test_change_between_guard_and_load_is_refused(self):
        self.write_sdd()
        real_guard = safe_apply.run_guard

        def guard_then_edit(*a, **k):
            code = real_guard(*a, **k)
            self._write(PLAN, '// edited right after the guard\n')
            return code
        import safe_repository
        self.db['backup_mode'] = 'external'
        self._save_profile()
        with patch.object(safe_apply, 'run_guard', side_effect=guard_then_edit), \
             patch.object(safe_repository, 'before_apply', return_value=None):
            argv = ['safe_apply.py', '--task', TASK, '--db', 'demo-test', '--project-root', str(self.root)]
            import io
            from contextlib import redirect_stdout, redirect_stderr
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
                code = safe_apply.main()
        self.assertEqual(code, 1, out.getvalue() + err.getvalue())
        self.assertIn('отличаются от проверенных', err.getvalue())
        self.assertNoPlatform()

    def test_source_changed_during_apply_gives_no_evidence(self):
        self.write_sdd()
        real = safe_apply.run_skill

        def load_then_edit(name, args, skills_dir):
            code = real(name, args, skills_dir)
            if name == 'db-load-xml':
                self._write(PLAN, '// edited while the platform was loading\n')
            return code
        with patch.object(safe_apply, 'run_skill', side_effect=load_then_edit):
            code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertIn('во время apply изменились', out)
        self.assertFalse(self.apply_json().exists())
        self.assertEqual(self.journal_run()['sources_changed_during_apply'], [PLAN])

    # --- migration of the old review format ------------------------------------------------------
    def test_old_review_without_fingerprint_requests_a_new_review(self):
        self.write_sdd(content_hash=False)
        review = (self.root / 'pilot-control' / TASK / 'review.md').read_bytes()
        code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertIn('без content_hash', out)
        self.assertIn('review_fingerprint.py --task ' + TASK, out)
        self.assertNoPlatform()
        self.assertEqual((self.root / 'pilot-control' / TASK / 'review.md').read_bytes(), review)  # never written

    def test_old_unfinished_run_is_confirmed_after_a_new_review(self):
        self._infobase_state()
        self.write_sdd(content_hash=False)            # review.md of the old format ...
        self._interrupted_run()                       # ... and a run recorded with it
        self.assertNotIn('review_content_hash', self.journal_run()['scope'])
        code, out = self.run_safe_apply(('--confirm-applied',), guard=None)
        self.assertBlocked(code, out, 'без content_hash')
        self.write_sdd()                              # the reviewer re-issued the verdict with content_hash
        code, out = self.run_safe_apply(('--confirm-applied',), guard=None)
        self.assertEqual(code, 0, out)
        self.assertIn('review переиздан', json.loads(self.apply_json().read_text(encoding='utf-8'))['confirmation']['scope_basis'])
        self.assertEqual(json.loads(self.apply_json().read_text(encoding='utf-8'))['review_content_hash'],
                         review_fingerprint.compute(self.root, [PLAN]))

    def test_rereview_does_not_hide_a_changed_module_of_an_old_run(self):
        self._infobase_state()
        self.write_sdd(content_hash=False)
        self._interrupted_run()
        self._write(PLAN, '// edited after the run\n')
        self.write_sdd()                              # new review of the NEW content
        code, out = self.run_safe_apply(('--confirm-applied',), guard=None)
        self.assertBlocked(code, out, 'после прерванного прогона изменены')

    def test_published_evidence_of_the_old_format_stays_valid(self):
        self.write_sdd(content_hash=False)
        repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC)   # written before this change
        self.assertNotIn('review_content_hash', json.loads(self.apply_json().read_text(encoding='utf-8')))
        self.assertIn('unchanged Harness apply', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))


class ReviewBindingFollowUp(ReviewBinding):
    """Review of b9928fd: reviewed bytes are what the platform loads; publication follows the
    latest run that may have changed the base; --baseline confirmed on both branches."""

    OPERATOR = {'by': 'operator-terminal', 'action': 'fixture', 'at': '2026-11-30T00:00:00+00:00', 'os_user': 'fixture'}

    def reviewed_bytes(self):
        return (self.root / PLAN).read_bytes()

    # --- 1. the loader reads the reviewed snapshot, not the live configSrc --------------------
    def test_loader_sees_only_reviewed_bytes_while_the_working_file_flips(self):
        self.write_sdd()
        reviewed = self.reviewed_bytes()
        code, out = self.apply_real_guard(tamper=str(self.root / PLAN))
        self.assertEqual(code, 0, out)
        self.assertEqual((self.root / PLAN).read_bytes(), reviewed)            # put back by the fake loader
        load = next(eval(c) for c in self.calls() if '/LoadConfigFromFiles' in c)
        config_dir = Path(load[load.index('/LoadConfigFromFiles') + 1])
        self.assertNotEqual(config_dir.resolve(), (self.root / SRC).resolve())
        self.assertIn('apply-snapshots', str(config_dir))
        loaded = self.ib / '.fake-main' / PLAN[len(SRC) + 1:]
        self.assertEqual(loaded.read_bytes(), reviewed)                         # never the tampered bytes
        self.assertFalse(config_dir.exists())                                   # snapshot removed
        self.assertEqual(json.loads(self.apply_json().read_text(encoding='utf-8'))['file_hashes'][PLAN],
                         __import__('hashlib').sha256(reviewed).hexdigest())

    # --- 2. publication follows the latest run that may have changed the base --------------------
    def commit_entry(self):
        import io
        import safe_repository
        from contextlib import redirect_stdout, redirect_stderr
        argv = ['safe_repository.py', '--project-root', str(self.root), '--db', 'demo-test', '--operation', 'commit',
                '--objects', ','.join(OBJECTS), '--task', TASK, '--intent', 'publish', '--summary', 'fixture']
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
            code = safe_repository.main()
        return code, out.getvalue() + err.getvalue()

    def first_good_apply(self):
        self.write_sdd()
        code, out = self.apply_real_guard()
        self.assertEqual(code, 0, out)
        self.assertIn('unchanged Harness apply', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))
        return json.loads(self.apply_json().read_text(encoding='utf-8'))['run_id']

    def assertPublicationRefused(self, old_run):
        with self.assertRaisesRegex(ValueError, 'later run'):
            repository_support.check_publication_evidence(self.root, TASK, self._repo_db(), OBJECTS, False)
        code, out = self.commit_entry()
        self.assertEqual(code, 2, out)
        self.assertIn(old_run, out)
        self.assertFalse([c for c in self.calls() if 'ConfigurationRepositoryCommit' in c])

    def test_sources_changed_in_a_later_apply_then_restored(self):
        old_run = self.first_good_apply()
        reviewed = self.reviewed_bytes()
        real = safe_apply.run_skill

        def load_then_edit(name, args, skills_dir):
            code = real(name, args, skills_dir)
            if name == 'db-load-xml':
                self._write(PLAN, '// edited while the second apply was running\n')
            return code
        with patch.object(safe_apply, 'run_skill', side_effect=load_then_edit):
            code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        (self.root / PLAN).write_bytes(reviewed)                                # sources back as before
        self.assertPublicationRefused(old_run)

    def test_evidence_write_failure_after_successful_stages(self):
        old_run = self.first_good_apply()
        with patch.object(repository_support, 'record_apply', side_effect=OSError('disk full (fixture)')):
            code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertIn('запись evidence не удалась', out)
        self.assertPublicationRefused(old_run)

    def test_historical_record_without_run_id(self):
        self.write_sdd()
        repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC)   # old format, no run_id
        self.assertIn('unchanged', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))
        journal = safe_apply.ApplyJournal(self.root, TASK, 'demo-test')      # a refused-before-launch run
        journal.begin_run(); journal.start('db-load-xml', 540); journal.finish(2, 'ack')
        self.assertIn('unchanged', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))
        import time
        time.sleep(0.05)
        journal.begin_run(); journal.start('db-load-xml', 540); journal.finish(0, 'platform-started')
        journal.start('db-update', 540); journal.finish(0, 'platform-started')    # later run, launched
        with self.assertRaisesRegex(ValueError, 'predates run'):
            repository_support.check_publication_evidence(self.root, TASK, self._repo_db(), OBJECTS, False)

    # --- 3. --baseline confirmed on both executable branches --------------------------------------
    def test_baseline_confirmed_recorded_for_apply_and_confirm_applied(self):
        self.write_sdd()
        with patch.object(safe_apply.operator_confirm, 'require', return_value=self.OPERATOR) as require:
            code, out = self.apply_real_guard_args('--baseline', 'confirmed')
        self.assertEqual(code, 0, out)
        require.assert_called_once()
        self.assertEqual(self.journal_run()['baseline_confirmation'], self.OPERATOR)
        # an interrupted run, confirmed with the flag
        self._infobase_state()
        self._interrupted_run()
        with patch.object(safe_apply.operator_confirm, 'require', return_value=self.OPERATOR) as require:
            code, out = self.run_safe_apply(('--confirm-applied', '--baseline', 'confirmed'), guard=None)
        self.assertEqual(code, 0, out)
        require.assert_called_once()
        self.assertEqual(self.journal_run()['verifications'][-1]['baseline_confirmation'], self.OPERATOR)
        self.assertEqual(json.loads(self.apply_json().read_text(encoding='utf-8'))['confirmation']['baseline_confirmation'],
                         self.OPERATOR)

    def test_confirm_applied_without_the_flag_needs_no_operator(self):
        self.write_sdd()
        self._infobase_state()
        self._interrupted_run()
        with patch.object(safe_apply.operator_confirm, 'require', side_effect=AssertionError('no operator step')):
            code, out = self.run_safe_apply(('--confirm-applied',), guard=None)
        self.assertEqual(code, 0, out)

    def apply_real_guard_args(self, *extra):
        import safe_repository
        self.db['backup_mode'] = 'external'
        self._save_profile()
        self.recapture()
        with patch.object(safe_repository, 'before_apply', return_value=None):
            return self.run_safe_apply(extra, guard=None)


class SnapshotLifecycle(ReviewBindingFollowUp):
    """Review of 6f0845c: the snapshot lives until the load outcome is established; new-format
    apply.json must point at an existing run that established it."""

    SERVICE = SRC + '/ConfigDumpInfo.xml'

    def setUp(self):
        super().setUp()
        self._write(self.SERVICE, '<ConfigDumpInfo old/>')
        self.write_sdd()

    def snapshots(self):
        return sorted((self.root / 'logs' / 'apply-snapshots').glob('*/src'))

    def snapshot_ref(self):
        return self.journal_run()['scope']['load_snapshot']

    def loads(self):
        return sum('/LoadConfigFromFiles' in c for c in self.calls())

    # --- 1. snapshot lifecycle ------------------------------------------------------------------
    def test_success_moves_the_service_file_and_removes_the_snapshot(self):
        code, out = self.apply_real_guard()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.snapshots(), [])
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: load succeeded')
        self.assertIn('updated="by-load"', (self.root / self.SERVICE).read_text(encoding='utf-8'))

    def test_timeout_keeps_the_snapshot_until_the_run_is_resolved(self):
        with patch.object(safe_apply, 'stage_timeout_seconds', return_value=3):
            code, out = self.apply_real_guard(load='hang', hang_seconds='6')
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        kept = self.root / self.snapshot_ref()
        self.assertTrue(kept.is_dir())                                          # the Designer may read it
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'kept: load outcome unknown')
        self.assertEqual((self.root / self.SERVICE).read_text(encoding='utf-8'), '<ConfigDumpInfo old/>')
        # a plain retry is refused and leaves it alone
        code, out = self.apply_real_guard()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        self.assertTrue(kept.is_dir())
        # the operator's resolution removes it; nothing is loaded by that (guard stops the new apply)
        self._wait_gone()
        loads = self.loads()
        with patch.object(safe_apply.operator_confirm, 'require', return_value=self.OPERATOR):
            code, out = self.run_safe_apply(('--resolve-unknown-outcome', 'operator: no 1cv8, state checked'), guard=1)
        self.assertEqual(code, 1, out)
        self.assertFalse(kept.exists())
        self.assertEqual(self.loads(), loads)
        runs = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))['runs']
        self.assertEqual(runs[0]['load_snapshot_state'], 'removed: run resolved')
        self.assertEqual((self.root / self.SERVICE).read_text(encoding='utf-8'), '<ConfigDumpInfo old/>')

    def test_exit_zero_with_ack_is_a_proven_non_launch(self):
        script = self.root / '.kilo/skills/db-load-xml/scripts/db-load-xml.ps1'
        script.write_text("# HARNESS_STAGE_PROTOCOL: 1\n# HARNESS_LOAD_FINISH_SIGNAL: 1\n"
                          "if ($env:HARNESS_STAGE_MARKER) { [IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'ack') }\n"
                          "exit 0\n", encoding='utf-8-sig')
        code, out = self.apply_real_guard()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.journal_run()['stages'][0]['outcome'], 'unconfirmed_without_launch')
        self.assertEqual(self.snapshots(), [])
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: load unconfirmed_without_launch')
        self.assertEqual((self.root / self.SERVICE).read_text(encoding='utf-8'), '<ConfigDumpInfo old/>')

    def test_budget_exhausted_before_the_load(self):
        from test_apply_batch import _clock
        with patch.object(safe_apply.time, 'monotonic', side_effect=_clock(0.0, 200.0)):
            code, out = self.apply_real_guard_args('--shell-budget-seconds', '250')
        self.assertEqual(code, safe_apply.BUDGET_EXIT, out)
        self.assertEqual(self.loads(), 0)
        self.assertEqual(self.snapshots(), [])
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: not started (shell budget)')

    def test_confirm_applied_after_an_update_timeout_loads_nothing(self):
        with patch.object(safe_apply, 'stage_timeout_seconds', return_value=3), \
             test_apply_batch.lose_update_runner():
            code, out = self.apply_real_guard(update='hang_applied', hang_seconds='5')
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: load succeeded')
        self._wait_gone()
        loads = self.loads()
        code, out = self.run_safe_apply(('--confirm-applied',), guard=None)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.loads(), loads)
        self.assertEqual(self.snapshots(), [])

    # --- 2. new-format apply.json must point at an existing run ------------------------------------
    def test_new_format_without_its_run_is_refused(self):
        run_id = self.first_good_apply()
        safe_apply.journal_path(self.root, TASK, 'demo-test').unlink()          # journal lost
        with self.assertRaisesRegex(ValueError, f'run {run_id} is not in the apply journal'):
            repository_support.check_publication_evidence(self.root, TASK, self._repo_db(), OBJECTS, False)
        code, out = self.commit_entry()
        self.assertEqual(code, 2, out)
        self.assertIn('cannot be confirmed', out)

    def test_new_format_with_an_unestablished_run_is_refused(self):
        run_id = self.first_good_apply()
        path = safe_apply.journal_path(self.root, TASK, 'demo-test')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['runs'][-1]['stages'][-1]['outcome'] = 'unknown'
        data['runs'][-1]['resolution'] = {'reason': 'fixture'}                   # resolved, not established
        path.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'did not complete load and update'):
            repository_support.check_publication_evidence(self.root, TASK, self._repo_db(), OBJECTS, False)
        code, out = self.commit_entry()
        self.assertEqual(code, 2, out)

    def test_old_format_without_journal_stays_valid(self):
        repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC)   # no run_id, no journal
        self.assertIn('unchanged', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))

    def test_old_format_after_its_own_earlier_run_stays_valid(self):
        journal = safe_apply.ApplyJournal(self.root, TASK, 'demo-test')
        journal.begin_run(); journal.start('db-load-xml', 540); journal.finish(0, 'platform-started')
        journal.start('db-update', 540); journal.finish(0, 'platform-started')
        import time
        time.sleep(0.05)
        repository_support.record_apply(self.root, TASK, 'demo-test', [PLAN], SRC)   # written after that run
        self.assertIn('unchanged', repository_support.check_publication_evidence(
            self.root, TASK, self._repo_db(), OBJECTS, False))


class LoadFinishProof(SnapshotLifecycle):
    """Review of 2ce5fc1: the end of the platform process is proven separately from its start."""

    SHELL_EXITS_9 = (
        "# HARNESS_STAGE_PROTOCOL: 1\n# HARNESS_LOAD_FINISH_SIGNAL: 1\n"
        "param([string]$V8Path, [string]$InfoBasePath, [string]$InfoBaseServer, [string]$InfoBaseRef,\n"
        "  [string]$UserName, [string]$UserNameEnv, [string]$PasswordEnv, [string]$ConfigDir, [string]$Mode,\n"
        "  [string]$Files, [string]$Extension, [string]$RepositoryPath, [string]$RepositoryUserEnv,\n"
        "  [string]$RepositoryPasswordEnv)\n"
        "if ($env:HARNESS_STAGE_MARKER) { [IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'ack') }\n"
        "if ($env:HARNESS_STAGE_MARKER) { [IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'platform-started') }\n"
        "Start-Process -FilePath $env:FAKE_CHILD_PY -ArgumentList @($env:FAKE_CHILD_SCRIPT, '/F', $InfoBasePath)"
        " -RedirectStandardOutput (Join-Path $env:TEMP 'child.out') -RedirectStandardError (Join-Path $env:TEMP 'child.err')\n"
        "exit 9\n")

    def test_shell_exits_9_while_the_designer_child_lives(self):
        script = self.root / '.kilo/skills/db-load-xml/scripts/db-load-xml.ps1'
        script.write_text(self.SHELL_EXITS_9, encoding='utf-8-sig')
        child = self.root / 'designer_child.py'
        child.write_text('import time\ntime.sleep(5)\n', encoding='utf-8')
        with patch.dict('os.environ', {'FAKE_CHILD_PY': sys.executable, 'FAKE_CHILD_SCRIPT': str(child)}):
            code, out = self.apply_real_guard()
        alive = base._processes_referring(str(self.ib))
        self.assertTrue(alive, 'the child must outlive the shell for this scenario')
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        self.assertIn('без сигнала platform-finished', out)
        stage = self.journal_run()['stages'][0]
        self.assertEqual((stage['outcome'], stage['exit'], stage['signal']), ('unknown', 9, 'platform-started'))
        kept = self.root / self.snapshot_ref()
        self.assertTrue(kept.is_dir())
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'kept: load outcome unknown')
        self.assertEqual((self.root / self.SERVICE).read_text(encoding='utf-8'), '<ConfigDumpInfo old/>')
        self.assertFalse([c for c in self.calls() if '/UpdateDBCfg' in c])     # no automatic continuation
        code, out = self.apply_real_guard()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        self.assertTrue(kept.is_dir())

    def test_runner_stopped_before_kept_was_recorded(self):
        # the journal has scope.load_snapshot and a started load, but no load_snapshot_state
        rel = 'logs/apply-snapshots/TASK-DEMO-stopped/src'
        (self.root / rel / 'CommonModules').mkdir(parents=True)
        journal = safe_apply.ApplyJournal(self.root, TASK, 'demo-test')
        journal.begin_run({'files': [PLAN], 'load_snapshot': rel})
        journal.start('db-load-xml', 540)                                       # runner stopped here
        code, out = self.apply_real_guard()
        self.assertEqual(code, safe_apply.UNRESOLVED_EXIT, out)
        self.assertTrue((self.root / rel).is_dir())                             # unknown: kept
        with patch.object(safe_apply.operator_confirm, 'require', return_value=self.OPERATOR):
            code, out = self.run_safe_apply(('--resolve-unknown-outcome', 'operator: no 1cv8, state checked'), guard=1)
        self.assertEqual(code, 1, out)
        self.assertFalse((self.root / rel).parent.exists())
        self.assertEqual(self.journal_run()['load_snapshot_state'], 'removed: run resolved')
        self.assertEqual(self.loads(), 0)                                       # cleanup loads nothing

    def test_failed_removal_is_recorded_and_retried(self):
        import shutil
        with patch.object(shutil, 'rmtree', side_effect=OSError('file locked (fixture)')):
            code, out = self.apply_real_guard()
        self.assertEqual(code, 0, out)                                          # the apply itself succeeded
        run = self.journal_run()
        self.assertEqual(run['load_snapshot_state'], 'remove_failed: load succeeded')
        self.assertIn('file locked', run['load_snapshot_error'])
        self.assertTrue((self.root / run['scope']['load_snapshot']).is_dir())
        self.assertIn('не удалён', out)
        self.assertIn('updated="by-load"', (self.root / self.SERVICE).read_text(encoding='utf-8'))
        loads = self.loads()
        code, out = self.run_safe_apply(guard=1)                                # next call retries, guard stops it
        self.assertEqual(code, 1, out)
        run = json.loads(safe_apply.journal_path(self.root, TASK, 'demo-test').read_text(encoding='utf-8'))['runs'][0]
        self.assertEqual(run['load_snapshot_state'], 'removed: retry')
        self.assertNotIn('load_snapshot_error', run)
        self.assertEqual(self.snapshots(), [])
        self.assertEqual(self.loads(), loads)


REPO_OPS_STUB = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
def val(key):
    return args[args.index(key) + 1] if key in args else None
pathlib.Path(os.environ['REPO_OPS_CAPTURE']).open('a', encoding='utf-8').write(json.dumps(args) + '\n')
log = pathlib.Path(val('-LogDirectory'))
log.mkdir(parents=True, exist_ok=True)
objects = [o for o in (val('-Objects') or '').split(',') if o]
(log / 'result.json').write_text(json.dumps({
    'platform_started': True, 'platform_exit': 0, 'effective_exit': 0, 'dump_result': 0,
    'locked': objects, 'unrecognized_count': 0}), encoding='utf-8')
sys.exit(0)
'''


class ProfileBindingBeforeLoad(base.ConfirmAppliedTests):
    recapture = ReviewBinding.recapture

    """Review of ba50f0a: guard, lock-refresh, repository connection and load arguments must all
    come from ONE profile snapshot. Profile B is another infobase (and repository)."""

    def profile_b(self, **changes):
        cfg = json.loads((self.root / '.v8-project.json').read_text(encoding='utf-8'))
        db = cfg['databases'][0]
        db['path'] = str(self.root / 'other-base')
        if 'repository' in db:
            db['repository']['path'] = 'http://repo.invalid/other_repo'
        db.update(changes)
        return json.dumps(cfg)

    def put(self, text):
        (self.root / '.v8-project.json').write_text(text, encoding='utf-8')

    def platform_bases(self):
        import ast
        return [c[c.index('/F') + 1] for c in map(ast.literal_eval, self.calls()) if '/F' in c]

    def test_guard_sees_b_then_a_returns_guard_checks_the_admitted_a(self):
        """A (production) -> B (test) during the guard -> A again: nothing may reach A."""
        import safe_repository
        self.db.pop('repository')
        self.db.update(environment='production', backup_mode='external')
        self._save_profile()
        a_text = (self.root / '.v8-project.json').read_text(encoding='utf-8')
        b_text = self.profile_b(environment='test')
        real = safe_apply.run_guard
        seen = []

        def guard_during_swap(*args, **kwargs):
            self.put(b_text)                        # the live registry shows B while the guard runs
            try:
                seen.append(kwargs.get('config_path'))
                return real(*args, **kwargs)
            finally:
                self.put(a_text)                    # ... and A is back before the load
        with patch.object(safe_apply, 'run_guard', side_effect=guard_during_swap), \
             patch.object(safe_repository, 'before_apply', return_value=None):
            code, out = self.run_safe_apply(guard=None)
        self.assertNotEqual(code, 0, out)
        self.assertIn('production', out)            # the guard judged A, the profile of the arguments
        self.assertEqual(self.calls(), [])          # no load into A, no operation for B
        self.assertNotEqual(seen, [None])           # the guard got the admitted snapshot, not the live file
        self.assertFalse(any((self.root / 'logs' / 'apply-profiles').glob('*.json')))

    def test_profile_swapped_while_refresh_is_prepared_refresh_uses_a_and_load_stops(self):
        import safe_repository
        self.db['backup_mode'] = 'external'
        self._save_profile()
        self.recapture()
        a_path, b_text = str(self.ib), self.profile_b()
        skill = self.root / '.kilo/skills/1c-repository-manage/scripts/repo-ops.ps1'
        skill.parent.mkdir(parents=True)
        skill.write_text('# replaced by REPO_OPS_STUB in this test\n', encoding='utf-8')
        stub = self.root / 'repo_ops_stub.py'
        stub.write_text(REPO_OPS_STUB, encoding='utf-8')
        capture = self.root / 'repo-ops-calls.txt'
        real_objects, real_command = safe_repository.required_objects, safe_repository._runner_command

        def objects_then_swap(*args, **kwargs):
            value = real_objects(*args, **kwargs)
            self.put(b_text)                        # the profile changes while the refresh is prepared
            return value

        def stub_command(*args, **kwargs):
            command = real_command(*args, **kwargs)  # the repo-ops arguments safe_repository built
            return [sys.executable, str(stub)] + command[command.index('-File') + 2:]
        with patch.dict('os.environ', {'REPO_OPS_CAPTURE': str(capture)}), \
             patch.object(safe_repository, 'required_objects', side_effect=objects_then_swap), \
             patch.object(safe_repository, '_runner_command', side_effect=stub_command):
            code, out = self.run_safe_apply(guard=None)
        refresh = [json.loads(line) for line in (capture.read_text(encoding='utf-8').splitlines() if capture.exists() else [])]
        self.assertEqual(len(refresh), 1, out)
        args = refresh[0]
        self.assertEqual(args[args.index('-Operation') + 1], 'lock')
        self.assertEqual(args[args.index('-InfoBasePath') + 1], a_path)          # refresh on A ...
        self.assertEqual(args[args.index('-RepositoryPath') + 1], 'http://repo.invalid/demo_repo')
        self.assertNotIn('other', ' '.join(args))                                # ... nothing of B
        self.assertEqual(code, 2, out)                                            # the live profile is B now
        self.assertIn('профиль базы изменился во время подготовки apply', out)
        self.assertEqual(self.calls(), [])                                        # no load at all
        self.assertFalse(safe_apply.journal_path(self.root, TASK, 'demo-test').exists())

    def test_standalone_repository_command_still_reads_the_live_registry(self):
        import safe_repository
        seen = []
        real = repository_support.profile

        def spy(root, db_id, operation, config=None):
            seen.append(config)
            return real(root, db_id, operation, config=config)
        with patch.object(safe_repository, 'profile', side_effect=spy):
            safe_repository.execute(self.root, 'demo-test', 'status', '', TASK, dry_run=True)
        self.assertEqual(seen, [None])


def load_tests(loader, tests, pattern):
    """Only the tests defined here; the fixture's own tests run in test_confirm_applied."""
    suite = unittest.TestSuite()
    for cls in (ReviewBinding, ReviewBindingFollowUp, SnapshotLifecycle, LoadFinishProof, ProfileBindingBeforeLoad):
        for name in sorted(vars(cls)):
            if name.startswith('test_'):
                suite.addTest(cls(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=1)
