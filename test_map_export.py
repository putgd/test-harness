"""Local, synthetic suite runs through the real terminal and record validators."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from map_export import export
from tools.lab.map_suite import results
from tools.lab.map_suite.api import recipe_version, utc
from tools.lab.surface_driver import collect, redact
from tools.lab.surface_map import automated, evidence_results, proven


class MapExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.output = self.base / 'records'
        env = patch.dict(os.environ, PUTGD_MAP_KEPT=str(self.base / 'private'))
        env.start()
        self.addCleanup(env.stop)
        self.now = int(time.time())

    def run_folder(self, name='one', *, result='passed', age=0, exit_code=None,
                   desktop='kubuntu-kde-wayland', issue=None, frame='frames/after.png', **changes):
        run = self.base / name
        recipe = 'review.trim'
        out = run / 'recipes' / recipe
        (out / 'frames').mkdir(parents=True)
        (out / frame).write_bytes(b'synthetic frame')
        info = dict(sha256=hashlib.sha256(b'synthetic frame').hexdigest(), visible_pixels=True)
        (out / 'frame-masks.json').write_text(json.dumps(dict(frames={frame: info})))
        plan = dict(desktop=desktop, package='appimage', host='container', mode='container',
                    tag='v26.1222.9030-nightly', commit='a' * 40, red=False)
        done = dict(recipe=recipe, interactions=['review.trim-in', 'review.trim-out'], checks=[],
                    result=result, reason='private runtime words from /home/example', at=utc(self.now - age),
                    code=recipe_version(recipe), evidence=recipe,
                    source=dict(commit='b' * 40, files='c' * 64, changed=[]))
        if issue:
            done['issue'] = issue
        done.update(changes)
        (run / 'run.json').write_text(json.dumps(plan))
        (run / 'results.json').write_text(json.dumps(dict(results=[done])))
        where = dict(desktop=desktop, package=plan['package'], host=plan['host'], placement='native', build=plan['commit'], destination='local')
        env = dict(where, observed_build=dict(gitCommit=plan['commit'], dirty=False),
                   graphics=dict(renderer=dict(name='llvmpipe'), recordings=[dict(encoder='vah264enc', renderNode='renderD129')]),
                   coverage_export=dict(published=True, scanned_before_copy=True, copy_scan_passed=True))
        rows = [dict(where, recipe=recipe, interaction=i, at=done['at'], functional=result,
                     frames=[dict(path=frame)]) for i in done['interactions']]
        if result == 'failed':
            for row in rows:
                row.update(cause='outcome', issue=issue)
        receipt = dict(schemaVersion=2, environment=env, interactions=rows, secret_scan=dict(passed=True))
        (out / 'receipt.json').write_text(json.dumps(receipt))
        (out / 'coverage.json').write_text(json.dumps(dict(schemaVersion=2, entries=rows)))
        collect.mark_terminal(out, int(result == 'failed') if exit_code is None else exit_code)
        return run

    def record(self, runs):
        record = export(runs, self.output)
        path, = record.glob('*.json')
        self.assertRegex('records/' + record.name + '/' + path.name, evidence_results.RECORDED)
        self.assertEqual(set(evidence_results.check_record(record, record.name)), {path.name})
        return json.loads(path.read_bytes())

    def test_public_pass_round_trips_and_retry_refuses_an_altered_record(self):
        run = self.run_folder()
        doc = self.record([run])
        row, = doc['checks']
        self.assertEqual(row['source'], dict(commit='b' * 40, files='c' * 64, changed=False))
        self.assertEqual((row['placement'], row['commit']), ('container', 'a' * 40))
        self.assertFalse(set(row) & set(proven.PRIVATE_FIELDS))
        self.assertNotIn('private runtime', json.dumps(doc))
        self.assertNotRegex(json.dumps(doc), 'llvmpipe|vah264enc|renderD129')
        live, = evidence_results.current(evidence_results.set_apart([row]))
        self.assertEqual(live['result'], 'passed')
        record, = self.output.iterdir()
        self.assertEqual(export([run, run], self.output), record)
        (record / 'README.md').write_text('changed')
        with self.assertRaises(automated.ResultError):
            export([run], self.output)
        self.assertEqual((record / 'README.md').read_text(), 'changed')

    def test_private_markers_refuse_even_a_complete_public_looking_run(self):
        other = self.run_folder('ordinary')
        for marker in ('private-plan.json', 'private-trial.json'):
            run = self.run_folder(marker + '-run')
            (run / marker).touch()
            nested = self.run_folder(run.name + '/nested')
            link = self.run_folder(marker + '-link')
            (link / marker).symlink_to('missing')
            for folder in (run, nested, link):
                with self.subTest(folder=folder):
                    self.assertEqual(list(results.rows(folder, None)), [])
                    with self.assertRaisesRegex(automated.ResultError, 'private trial'):
                        export([other, folder], self.output)
                    self.assertFalse(self.output.exists())

    def test_signed_trials_never_supply_checks_failures_or_blockers(self):
        for name in ('appimage_update.zsync', 'appimage_update.whole'):
            for outcome in ('passed', 'failed', 'couldnt-run', 'plan-only', 'red', 'breaks'):
                with self.subTest(name=name, outcome=outcome):
                    run = self.run_folder(name + '-' + outcome)
                    if outcome == 'plan-only':
                        plan = run / 'run.json'
                        plan.write_text(json.dumps(dict(json.loads(plan.read_text()), recipes=[dict(name=name)])))
                    else:
                        path = run / 'results.json'
                        doc = json.loads(path.read_text())
                        trial = dict(doc['results'][0], recipe=name, evidence=name,
                                     interactions=['settings.update-install', 'settings.update-restart'],
                                     result='failed' if outcome in ('red', 'breaks') else outcome)
                        if outcome == 'red':
                            trial['red'] = True
                        if outcome == 'breaks':
                            trial = dict(doc['results'][0], breaks=[trial])
                        self.assertTrue(results.private_trial([trial]))
                        doc['results'].append(trial)
                        path.write_text(json.dumps(doc))
                    self.assertEqual(list(results.rows(run, None)), [])
                    self.assertEqual(results.write([run], run / 'coverage.json', refused=[]), [])
                    self.assertFalse((run / 'coverage.json').exists())
                    self.assertIsNone(export([run], self.output))
                    self.assertFalse(self.output.exists())

    def test_linked_or_ambiguous_receipts_abort_the_batch(self):
        other = self.run_folder('ordinary')
        for filename in ('run.json', 'results.json'):
            run = self.run_folder(filename + '-link')
            path = run / filename
            target = path.rename(run / 'elsewhere')
            path.symlink_to(target)
            with self.assertRaises(automated.ResultError):
                export([other, run], self.output)
        run = self.run_folder('duplicate')
        path = run / 'results.json'
        path.write_text('{"results":[{"recipe":"appimage_update.whole"}],' + path.read_text()[1:])
        with self.assertRaisesRegex(automated.ResultError, 'duplicate receipt field'):
            export([other, run], self.output)
        self.assertFalse(self.output.exists())

    def test_redacted_frame_metadata_cannot_prove_a_pass_or_hide_a_failure(self):
        name = 'frames/show_secret.png'
        run = self.run_folder(frame=name)
        index = run / 'recipes/review.trim/frame-masks.json'
        marker = dict(redacted=True, length=3, present=True)
        index.write_text(json.dumps(dict(frames={name: marker})))
        self.assertIsNone(export([run], self.output))
        other = self.run_folder('other', desktop='debian-kde-wayland')
        self.assertEqual(self.record([run, other]), self.record([other]))
        failure = self.run_folder('failure', result='failed', frame=name)
        (failure / 'recipes/review.trim/frame-masks.json').write_bytes(index.read_bytes())
        self.assertEqual(self.record([run, failure]), self.record([failure]))
        for wrong in (dict(marker, length=2), dict(marker, extra=True), dict(marker, present=1)):
            index.write_text(json.dumps(dict(frames={name: wrong})))
            with self.assertRaises(automated.ResultError):
                export([run, other], self.output)
        other_index = other / 'recipes/review.trim/frame-masks.json'
        other_index.write_text(json.dumps(dict(frames={'frames/after.png': marker})))
        with self.assertRaises(automated.ResultError):
            export([other], self.output)

    def test_a_redacted_package_refuses_the_batch_even_with_matching_coverage(self):
        run = self.run_folder()
        out = run / 'recipes/review.trim'
        redactor = redact.Redactor()
        redactor.remember({'downloadUrl': 'https://fixture.invalid/download/appimage'})
        for name in ('receipt.json', 'coverage.json'):
            path = out / name
            path.write_text(json.dumps(redactor.safe(json.loads(path.read_bytes()))))
        receipt = json.loads((out / 'receipt.json').read_bytes())
        for entry in [receipt['environment'], *receipt['interactions']]:
            self.assertEqual(entry['package'], '[redacted]')
        collect.mark_terminal(out, 0)
        with self.assertRaisesRegex(automated.ResultError, 'driver receipt disagrees with the run'):
            export([run, self.run_folder('other')], self.output)
        self.assertFalse(self.output.exists())

    def test_terminal_proof_and_verdict_are_required_even_with_a_clean_summary(self):
        for name in ('missing', 'changed', 'frame', 'swapped', 'live', 'exit', 'dirty', 'wrong-build', 'wrong-place', 'failed'):
            with self.subTest(name=name):
                run = self.run_folder(name, exit_code=1 if name == 'exit' else 0)
                out = run / 'recipes/review.trim'
                if name == 'missing':
                    (out / 'terminal.json').unlink()
                elif name == 'changed':
                    (out / 'coverage.json').write_text('{}')
                elif name == 'frame':
                    (out / 'frames/after.png').unlink()
                elif name == 'swapped':
                    (out / 'frames/after.png').write_bytes(b'other frame')
                elif name != 'exit':
                    receipt = json.loads((out / 'receipt.json').read_bytes())
                    env = receipt['environment']
                    if name == 'live':
                        env['destination'] = 'live'
                    elif name == 'dirty':
                        env['observed_build']['dirty'] = True
                    elif name == 'wrong-build':
                        env['observed_build']['gitCommit'] = 'd' * 40
                    elif name == 'wrong-place':
                        env['placement'] = 'guest'
                    else:
                        receipt['interactions'][0].update(functional='failed', cause='outcome')
                    (out / 'receipt.json').write_text(json.dumps(receipt))
                    (out / 'coverage.json').write_text(json.dumps(dict(schemaVersion=2, entries=receipt['interactions'])))
                    collect.mark_terminal(out, 0)
                with self.assertRaises(automated.ResultError):
                    export([run], self.output)
                self.assertFalse(self.output.exists())

    def test_container_variants_keep_separate_results(self):
        desktops = ('fedora-gnome-wayland', 'fedora45-gnome-wayland', 'fedora45-kde-wayland',
                    'neon-kde-wayland', 'neon-unstable-kde-wayland', 'fedora-budgie-wayland',
                    'fedora44-budgie-wayland', 'ubuntu-budgie-wayland', 'ubuntu-budgie-x11',
                    'nixos-hyprland-wayland', 'nixos-kde-wayland')
        record = self.record([self.run_folder(name, desktop=name) for name in desktops])
        self.assertCountEqual([row['desktop'] for row in record['checks']], desktops)

    def test_mislabeled_container_is_refused(self):
        run = self.run_folder()
        plan = run / 'run.json'
        plan.write_text(json.dumps(dict(json.loads(plan.read_text()), mode='physical')))
        with self.assertRaises(automated.ResultError):
            export([run], self.output)

    def test_source_names_and_dates_gate_passes(self):
        self.assertIsNone(export([], self.output))
        for name, changes in [
            ('unknown', dict(desktop='unknown-desktop')), ('private', dict(desktop='k72')),
            ('old', dict(age=(evidence_results.DAYS + 1) * 86400)), ('red', dict(red=True)),
            ('undated', dict(source={})), ('no-code', dict(code='')),
            ('dirty', dict(source=dict(commit='b' * 40, files='c' * 64, changed=['tools/example.py']))),
        ]:
            with self.subTest(name=name):
                self.assertIsNone(export([self.run_folder(name, **changes)], self.output))
        with self.assertRaises(automated.ResultError):
            export([self.run_folder('invalid', source=dict(commit='b' * 40, files='c' * 64, changed=None))], self.output)
        with self.assertRaises(automated.ResultError):
            export([self.run_folder('future', age=-7200)], self.output)
        self.assertFalse(self.output.exists() and list(self.output.iterdir()))

    def test_later_unexplained_failure_holds_pass_and_exports_only_the_fact(self):
        earlier = self.run_folder('earlier', age=100)
        failed = self.run_folder('failed', result='failed')
        doc = self.record([earlier, failed])
        self.assertEqual(doc['checks'], [])
        fact, = doc['unexplained']
        self.assertEqual(fact, proven.fact(fact))
        self.assertEqual(fact['at'], utc(self.now))
        self.assertEqual(self.record([failed, earlier]), doc)
        self.assertFalse((self.base / 'private').exists())

    def test_existing_private_failure_is_obeyed_without_updating_it(self):
        run = self.run_folder(age=100)
        ledger = proven.kept_folder() / 'held.json'
        ledger.parent.mkdir()
        before = json.dumps([dict(recipe='review.trim', result='failed', at=utc(self.now),
                                  desktop='kubuntu-kde-wayland', package='appimage', placement='container',
                                  build='v26.1222.9030-nightly')])
        ledger.write_text(before)
        self.assertIsNone(export([run], self.output))
        self.assertEqual(ledger.read_text(), before)

    def test_large_batch_keeps_checks_and_facts_in_one_checked_record(self):
        runs = [self.run_folder('failed', result='failed', age=100), self.run_folder('later')]
        with patch.object(evidence_results, 'MAX_ROWS', 1):
            folder = export(runs, self.output)
            files = evidence_results.check_record(folder, folder.name)
            self.assertEqual(sorted(map(len, files.values())), [0, 1])
            self.assertEqual(sum(len(json.loads(p.read_bytes()).get('unexplained', []))
                                 for p in folder.glob('*.json')), 1)

    def test_confirmed_issue_is_limited_to_its_actions(self):
        run = self.run_folder(result='failed', issue=7)
        with patch.object(proven, 'agreed', return_value=[dict(recipe='review.trim', fault=7, names=['review.trim-in'])]):
            row, = self.record([run])['checks']
        self.assertEqual((row['result'], row['issue'], row['interactions']), ('failed', 7, ['review.trim-in']))


if __name__ == '__main__':
    unittest.main()
