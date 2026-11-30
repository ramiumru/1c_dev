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
        with patch.object(safe_repository, 'before_apply', return_value=None):
            return self.run_safe_apply(guard=None, **modes)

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


def load_tests(loader, tests, pattern):
    """Only the tests defined here; the fixture's own tests run in test_confirm_applied."""
    suite = unittest.TestSuite()
    for name in sorted(vars(ReviewBinding)):
        if name.startswith('test_'):
            suite.addTest(ReviewBinding(name))
    return suite


if __name__ == '__main__':
    unittest.main(verbosity=1)
