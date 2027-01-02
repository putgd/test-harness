"""Local, synthetic suite runs through the real terminal and record validators."""
import hashlib
import json
import os
import shutil
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from map_export import export
from tools.lab.map_suite import api, results, source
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

        # The lab's queue tests also use this fixture, sometimes in an archive without Git metadata.
        self.repo = self.base / 'harness'
        self.recipe = self.repo / 'tools/lab/surface_driver/recipes/review.py'
        self.recipe.parent.mkdir(parents=True)
        self.recipe.write_text('# synthetic recipe\n')
        (self.repo / 'config').mkdir()
        (self.repo / 'config/fixture').write_text('fixture\n')
        source.git(self.repo, 'init', '-q', '--template=', '--object-format=sha1')
        root = patch.object(source, 'ROOT', self.repo)
        root.start()
        self.addCleanup(root.stop)
        self.identity, self.code = self.commit_fixture()

    def commit_fixture(self):
        source.git(self.repo, 'add', '-A')
        source.git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                   '-c', 'core.hooksPath=/dev/null', 'commit', '-q', '--no-gpg-sign', '--allow-empty', '-m', 'fixture')
        with patch.object(api, 'ROOT', self.repo):
            return source.now(self.repo), recipe_version('review.trim')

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
                    code=self.code, evidence=recipe, source=self.identity)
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

    def record(self, runs, **options):
        record = export(runs, self.output, **options)
        path, = record.glob('*.json')
        self.assertRegex('records/' + record.name + '/' + path.name, evidence_results.RECORDED)
        self.assertEqual(set(evidence_results.check_record(record, record.name)), {path.name})
        return json.loads(path.read_bytes())

    def test_public_pass_round_trips_and_retry_refuses_an_altered_record(self):
        run = self.run_folder()
        doc = self.record([run])
        row, = doc['checks']
        self.assertEqual(row['source'], dict(self.identity, changed=False))
        self.assertEqual(row['code'], self.code)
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

    def test_a_cleanup_that_failed_does_not_hide_what_the_check_saw(self):
        for saw, exits in ('passed', 2), ('failed', 1):
            for field, goes_out in ('cleanup_errors', True), ('unresolved_live_cleanup', False):
                with self.subTest(saw=saw, field=field):
                    run = self.run_folder(saw + field, result=saw, exit_code=exits)
                    path = run / 'recipes/review.trim/receipt.json'
                    receipt = json.loads(path.read_bytes())
                    receipt['environment'][field] = ['the private folder is still there'] if goes_out else True
                    path.write_text(json.dumps(receipt))
                    collect.mark_terminal(path.parent, exits)
                    if not goes_out:
                        with self.assertRaises(automated.ResultError):
                            export([run], self.output)
                        continue
                    doc = self.record([run])
                    # A failure nobody has explained yet goes out as that fact alone.
                    self.assertEqual(([row['result'] for row in doc['checks']], len(doc.get('unexplained', []))),
                                     (['passed'], 0) if saw == 'passed' else ([], 1))
                    self.assertNotIn('private folder', json.dumps(doc))
                    shutil.rmtree(self.output)
        # Without such an error the driver's other exit still refuses the pass.
        with self.assertRaisesRegex(automated.ResultError, 'driver exit'):
            export([self.run_folder('unexplained', exit_code=2)], self.output)

    def test_a_reset_of_the_graphics_chip_can_only_take_a_verdict_away(self):
        said = 'the graphics chip was reset at 2026-12-31 06:46Z (program: krfb); without that it would be failed: private'
        good = self.run_folder('good', age=100)
        for saw in ('passed', 'failed', 'couldnt-run'):
            run = self.run_folder(saw, result=saw, desktop='debian-kde-wayland', exit_code=2 if saw == 'couldnt-run' else None)
            path = run / 'results.json'
            done, = json.loads(path.read_bytes())['results']
            for claimed in ('passed', 'failed', 'couldnt-run'):
                for reset, reason in (True, said), ('yes', said), (1, said), (None, said), (True, 'the window never opened'):
                    with self.subTest(saw=saw, claimed=claimed, reset=reset, reason=reason):
                        path.write_text(json.dumps(dict(results=[dict(done, result=claimed, reason=reason, graphicsReset=reset)])))
                        if claimed != saw and not (claimed == 'couldnt-run' and reset is True and reason == said):
                            with self.assertRaisesRegex(automated.ResultError, 'driver verdict disagrees'):
                                export([good, run], self.output)
                            continue
                        rows = self.record([good, run])['checks']
                        self.assertIn(('kubuntu-kde-wayland', 'passed'), {(r['desktop'], r['result']) for r in rows})   # the others go out
                        if claimed == 'couldnt-run' and reason == said:
                            row, = (r for r in rows if r['desktop'] == 'debian-kde-wayland')
                            self.assertEqual(row['result'], 'couldnt-run')
                            self.assertIn('graphics chip was reset', row['sentence'])
                        shutil.rmtree(self.output)

    def test_substituted_summary_aborts_the_batch_with_unchanged_terminal_proof(self):
        other = self.run_folder('other', age=100)
        for outcome in ('passed', 'failed', 'couldnt-run'):
            run = self.run_folder(outcome, result=outcome, exit_code=2 if outcome == 'couldnt-run' else None)
            path = run / 'results.json'
            original, = json.loads(path.read_bytes())['results']
            terminal = run / 'recipes/review.trim/terminal.json'
            before = terminal.read_bytes()
            for field, change in [
                ('commit', dict(source=dict(self.identity, commit='b' * 40))),
                ('files', dict(source=dict(self.identity, files='c' * 64))),
                ('path', dict(code=self.code.replace('review.py', 'tray.py'))),
                ('blob', dict(code=self.code.split('@')[0] + '@' + 'd' * 40)),
                ('no-source', dict(source={})), ('no-code', dict(code='')),
                ('dirty', dict(source=dict(self.identity, changed=['tools/example.py']))),
                ('invalid', dict(source=dict(self.identity, changed=None))),
            ]:
                with self.subTest(outcome=outcome, field=field):
                    path.write_text(json.dumps(dict(results=[dict(original, **change)])))
                    with self.assertRaisesRegex(automated.ResultError, 'pinned harness'):
                        export([other, run], self.output)
                    self.assertEqual(terminal.read_bytes(), before)
                    self.assertFalse(self.output.exists())

    def test_row_conversion_cannot_substitute_a_source_link(self):
        run = self.run_folder()
        row, = results.rows(run, None)
        row['source']['commit'] = 'b' * 40
        with patch.object(results, 'rows', return_value=[row]):
            with self.assertRaisesRegex(automated.ResultError, 'source changed'):
                export([run], self.output)
        self.assertFalse(self.output.exists())

    def test_replay_keeps_the_desktop_file_digest_format(self):
        # Check the saved wire format independently of the shared digest helper.
        script = self.repo / 'tools/run'
        script.write_bytes(b'another fixture')
        script.chmod(0o755)
        identity, code = self.commit_fixture()
        lines = [f'{name} {mode} {api.blob((self.repo / name).read_bytes())}\n' for name, mode in (
            ('config/fixture', '100644'), ('tools/lab/surface_driver/recipes/review.py', '100644'),
            ('tools/run', '100755'))]
        self.assertEqual(identity['files'], hashlib.sha256(''.join(lines).encode()).hexdigest())
        row, = self.record([self.run_folder(source=identity, code=code)])['checks']
        self.assertEqual(row['source'], dict(identity, changed=False))

    def test_replay_uses_each_retained_pin_even_when_the_recipe_has_changed(self):
        first = self.run_folder('first')
        self.recipe.write_text('# later recipe\n')
        newer, code = self.commit_fixture()
        last = self.run_folder('last', desktop='debian-kde-wayland', source=newer, code=code)
        pins = {first.resolve(): self.identity['commit'], last.resolve(): newer['commit']}
        for wrong in (None, {first.resolve(): self.identity['commit']},
                      {first.resolve(): newer['commit'], last.resolve(): self.identity['commit']}):
            with self.assertRaises(automated.ResultError):
                export([first, last], self.output, harness_commits=wrong)
            self.assertFalse(self.output.exists())
        doc = self.record([first, last], harness_commits=pins)
        self.assertCountEqual([(r['source']['commit'], r['source']['files'], r['code']) for r in doc['checks']],
                              [(self.identity['commit'], self.identity['files'], self.code),
                               (newer['commit'], newer['files'], code)])

    def test_same_tree_different_commit_is_not_the_controller_pin(self):
        run = self.run_folder()
        newer, code = self.commit_fixture()
        self.assertEqual((newer['files'], code), (self.identity['files'], self.code))
        with self.assertRaisesRegex(automated.ResultError, 'pinned harness'):
            export([run], self.output)
        self.assertFalse(self.output.exists())

    def test_absent_or_invalid_controller_metadata_never_uses_the_summary(self):
        run = self.run_folder()
        for pin in ('HEAD', '0' * 40, source.git(self.repo, 'rev-parse', 'HEAD^{tree}').strip()):
            with self.assertRaises(automated.ResultError):
                export([run], self.output, harness_commits={run.resolve(): pin})
        with patch.object(source, 'ROOT', run), self.assertRaises(automated.ResultError):
            export([run], self.output)
        self.assertFalse(self.output.exists())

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

    def assert_inventory_refused(self, sibling, run):
        with self.assertRaises(automated.ResultError) as caught:
            export([sibling, run], self.output)
        self.assertEqual(str(caught.exception), 'private inventory cannot enter public evidence')
        self.assertFalse(self.output.exists())

    def test_inventory_marker_aborts_even_for_a_skipped_attempt_or_blocker(self):
        sibling = self.run_folder('clean', desktop='debian-kde-wayland')
        for location in ('plan', 'planned-recipe', 'summary', 'row', 'red-row', 'break', 'run-result',
                         'result', 'terminal', 'receipt', 'environment', 'interaction', 'coverage',
                         'no-terminal', 'coverage-entry', 'miss-receipt'):
            for pin in (None, 'd' * 64):
                with self.subTest(location=location, null=pin is None):
                    run = self.run_folder(f'marked-{location}-{pin is None}', result='couldnt-run', exit_code=2)
                    out = run / 'recipes/review.trim'
                    plan = json.loads((run / 'run.json').read_bytes())
                    plan['recipes'] = [dict(name='review.trim')]
                    summary = json.loads((run / 'results.json').read_bytes())
                    row, = summary['results']
                    miss = dict(row, red=True)
                    if location in ('red-row', 'break', 'miss-receipt'):
                        summary['results'].append(dict(row, red=True, breaks=[miss]))
                    if location == 'miss-receipt':
                        miss['evidence'] = 'review.trim-red'
                        out = out.rename(run / 'recipes' / miss['evidence'])
                    terminal = json.loads((out / 'terminal.json').read_bytes())
                    receipt = json.loads((out / 'receipt.json').read_bytes())
                    coverage = json.loads((out / 'coverage.json').read_bytes())
                    run_result, result = {}, {}
                    targets = {
                        'plan': plan, 'planned-recipe': plan['recipes'][0], 'summary': summary, 'row': row,
                        'red-row': summary['results'][-1], 'break': miss, 'run-result': run_result,
                        'result': result, 'terminal': terminal, 'receipt': receipt,
                        'environment': receipt['environment'], 'interaction': receipt['interactions'][0],
                        'coverage': coverage, 'no-terminal': receipt['environment'],
                        'coverage-entry': coverage['entries'][0], 'miss-receipt': receipt,
                    }
                    targets[location]['inventorySha256'] = pin
                    (run / 'run.json').write_text(json.dumps(plan))
                    (run / 'results.json').write_text(json.dumps(summary))
                    if run_result:
                        (run / 'result.json').write_text(json.dumps(run_result))
                    if result:
                        (out / 'result.json').write_text(json.dumps(result))
                    (out / 'receipt.json').write_text(json.dumps(receipt))
                    (out / 'coverage.json').write_text(json.dumps(coverage))
                    if location == 'no-terminal':
                        (out / 'terminal.json').unlink()
                    else:
                        terminal['files'] = {name: collect.digest(out / name) for name in terminal['files']}
                        (out / 'terminal.json').write_text(json.dumps(terminal))
                    self.assert_inventory_refused(sibling, run)

    def test_unindexed_evidence_and_coverage_are_checked(self):
        sibling = self.run_folder('clean')
        for name in ('coverage.json', 'recipes/review.trim-coverage.json',
                     'recipes/review.trim.abcdef/terminal.json', 'recipes/forgotten/receipt.json',
                     'review.trim-red/result.json'):
            with self.subTest(name=name):
                run = self.run_folder('unindexed-' + name.replace('/', '-'))
                path = run / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(dict(entries=[dict(inventorySha256=None)])))
                self.assert_inventory_refused(sibling, run)

    def test_skipped_runs_check_driver_metadata_even_without_a_summary_row(self):
        sibling = self.run_folder('clean')
        for case in ('trial', 'plan-only', 'red', 'red-incomplete', 'break-incomplete'):
            with self.subTest(case=case):
                run = self.run_folder(case)
                red = case.startswith('red')
                trial = case in ('trial', 'plan-only')
                recipe = 'appimage_update.whole' if trial else 'review.trim'
                evidence = recipe + ('-red' if red else '')
                plan = json.loads((run / 'run.json').read_bytes())
                plan.update(red=red, recipes=[dict(name=recipe)])
                if case == 'break-incomplete':
                    plan['break'] = recipe
                (run / 'run.json').write_text(json.dumps(plan))
                summary = run / 'results.json'
                row, = json.loads(summary.read_bytes())['results']
                row.update(recipe=recipe, evidence=evidence, red=red)
                if case.endswith('-incomplete'):
                    summary.unlink()
                else:
                    summary.write_text(json.dumps(dict(results=[] if case == 'plan-only' else [row])))
                out = (run / 'recipes/review.trim').rename(run / 'recipes' / evidence)
                receipt = json.loads((out / 'receipt.json').read_bytes())
                receipt['environment']['red_run'] = red
                for entry in receipt['interactions']:
                    entry['recipe'] = recipe
                (out / 'receipt.json').write_text(json.dumps(receipt))
                (out / 'coverage.json').write_text(json.dumps(dict(schemaVersion=2, entries=receipt['interactions'])))
                collect.mark_terminal(out, 0)
                with patch.object(self, 'output', run.parent / ('clean-' + case) / 'records'):
                    self.assertEqual(self.record([sibling, run]), self.record([sibling]))
                receipt['environment']['inventorySha256'] = 'd' * 64
                (out / 'receipt.json').write_text(json.dumps(receipt))
                collect.mark_terminal(out, 0)
                self.assert_inventory_refused(sibling, run)

    def test_skipped_plan_refuses_linked_evidence_and_non_boolean_red(self):
        sibling = self.run_folder('clean')
        for case in ('recipes', 'recipes/unlisted', 'bad-red'):
            with self.subTest(case=case):
                run = self.base / case.replace('/', '-')
                run.mkdir()
                (run / 'run.json').write_text(json.dumps(dict(red='false' if case == 'bad-red' else True)))
                if case != 'bad-red':
                    (run / case).parent.mkdir(exist_ok=True)
                    (run / case).symlink_to(sibling / 'recipes')
                with self.assertRaises(automated.ResultError):
                    export([sibling, run], self.output)
                self.assertFalse(self.output.exists())

    def test_matching_private_proof_cannot_export_with_a_public_sibling(self):
        sibling = self.run_folder('clean', desktop='debian-kde-wayland')
        for outcome, status in (('passed', 0), ('failed', 1), ('couldnt-run', 2)):
            with self.subTest(outcome=outcome):
                run = self.run_folder(outcome, result=outcome, exit_code=status)
                out = run / 'recipes/review.trim'
                path = out / 'receipt.json'
                receipt = json.loads(path.read_bytes())
                receipt['environment']['inventorySha256'] = 'd' * 64
                path.write_text(json.dumps(receipt))
                collect.mark_terminal(out, status)
                self.assertEqual(collect.require_terminal(out)['inventorySha256'], 'd' * 64)
                self.assert_inventory_refused(sibling, run)

    def test_clean_sibling_still_exports_with_an_unfinished_blocker(self):
        sibling = self.run_folder('clean', desktop='debian-kde-wayland')
        run = self.run_folder('unfinished', result='couldnt-run', exit_code=2)
        (run / 'recipes/review.trim/terminal.json').unlink()
        self.assertEqual(self.record([sibling, run]), self.record([sibling]))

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
                    'ubuntu-gnome-wayland', 'ubuntu2610-gnome-wayland',
                    'kubuntu-kde-wayland', 'kubuntu2610-kde-wayland',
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

    def test_names_and_dates_gate_passes(self):
        self.assertIsNone(export([], self.output))
        for name, changes in [
            ('unknown', dict(desktop='unknown-desktop')), ('private', dict(desktop='k72')),
            ('old', dict(age=(evidence_results.DAYS + 1) * 86400)), ('red', dict(red=True)),
        ]:
            with self.subTest(name=name):
                self.assertIsNone(export([self.run_folder(name, **changes)], self.output))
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
