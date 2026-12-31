"""Suite integration with synthetic controller settings, driver receipts and native mounts."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_private_inventory as fixtures
from tools.lab.map_suite import private_inventory as admission, results, suite


def digest(data):
    return sha256(data).hexdigest()


class SuiteInventoryTests(unittest.TestCase):
    def setUp(self):
        # Reuse the complete synthetic sidecars from the reader's contract tests.
        f = self.files = fixtures.InventoryTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.settings = f.root / 'settings.json'
        self.enterContext(patch.multiple(admission, BASE=f.root / 'suite', SETTINGS=self.settings, MOUNTED=f.mounted,
                                         INSTALLED=f.installed, CATALOG=f.directory))
        self.enterContext(patch.object(suite, 'BASE', f.root / 'suite'))
        self.enterContext(patch.object(suite.guard, 'machine', return_value='container'))
        for name in ('published', 'catalog', 'fetch_catalog'):
            self.enterContext(patch.object(suite, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(results, 'write', side_effect=AssertionError('public coverage')))
        self.asset = self.enterContext(patch.object(suite, 'asset_name', return_value=f.request['asset']))
        self.recipe = SimpleNamespace(name=f.request['recipe'], destinations=('local',), interactions=('example',),
                                      checks=(), timeout=120, needs=(), red=None)
        self.choose = self.enterContext(patch.object(suite, 'choose', return_value=[self.recipe]))
        self.args = SimpleNamespace(tag=f.request['tag'], package='deb', desktop=f.request['desktop'],
                                    recipes=self.recipe.name, red=False, parked=True, missing_since=None,
                                    private_source=f.request['privateSource'])
        # The controller may create a convenience link. It must never be the inventory input.
        self.link = suite.BASE / 'builds' / self.args.tag / 'catalog'
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(f.root / 'absent')
        self.proof = dict(request=deepcopy(f.request), harnessFiles=f.driver['files'], build=f.build,
                          files=f.proof['files'])
        index = ''.join(f'{checksum}  ./{name}\n' for name, checksum in sorted(self.proof['files'].items()))
        self.proof['inventoryTreeSha256'] = digest(index.encode())
        self.authorize()

    def authorize(self):
        pin = digest(json.dumps(self.proof, sort_keys=True, separators=(',', ':')).encode())
        self.args.private_inventory = pin
        self.job = dict(profile=self.args.desktop, recipes=self.args.recipes, red=False,
                        resultsId='a' * 32, privateSource=self.args.private_source,
                        inventory=dict(proof=self.proof, sha256=pin))
        self.settings.write_text(json.dumps(self.job, indent=2))

    def plan(self):
        return suite.plan_run(self.args)

    def test_controller_arguments_and_projected_settings(self):
        versioned = self.files.root / '..data'
        versioned.mkdir()
        self.settings.rename(versioned / self.settings.name)
        self.settings.symlink_to(versioned / self.settings.name)
        pin = self.args.private_inventory
        argv = ['run', self.args.tag, '--desktop', self.args.desktop, '--package', self.args.package,
                '--recipes', self.recipe.name, '--parked', '--in-a-row', '99',
                '--private-source', json.dumps(self.args.private_source), '--private-inventory', pin]
        with patch.object(suite.signal, 'signal'), patch.object(suite, 'execute', return_value=0) as execute:
            self.assertEqual(suite.main(argv), 0)
            self.assertEqual(execute.call_args.args[0].plan['inventorySha256'], pin)
            with self.assertRaises(SystemExit):
                suite.main(argv + ['--private-inventory', pin])
            execute.assert_called_once()

    def test_fresh_plan_and_execution_use_real_directory_and_private_receipts(self):
        self.link.unlink()
        self.link.parent.rmdir()
        (suite.BASE / 'builds').rmdir()
        pin = self.args.private_inventory
        original = self.settings.read_bytes()
        run = suite.Run.create(self.plan())
        self.assertEqual(run.plan['inventorySha256'], pin)
        self.assertEqual(run.plan['privateSource'], self.args.private_source)
        self.assertEqual(run.plan['catalog'], str(self.files.directory))
        self.assertEqual(run.plan['sha256'], self.proof['request']['sha256'])
        job = Mock()
        place = Mock(lost=None)
        place.job.return_value = nullcontext(job)
        place.session.return_value = nullcontext(([], {}))
        out = run.folder / 'recipes' / self.recipe.name
        job.run.side_effect = lambda *a, **kw: self.driver_output(out, pin, pin)
        with patch.object(suite, 'this_desktop', return_value=nullcontext(place)):
            self.assertEqual(suite.execute(run), 0)
        command = job.run.call_args.args[0]
        for flag, value in [('--private-inventory', pin), ('--comparison-theme', 'dark'),
                            ('--catalog', str(self.files.directory)), ('--destination', 'local'),
                            ('--recipes', self.recipe.name), ('--out', str(out)),
                            ('--campaign', 'map-suite'), ('--coverage', str(out) + '-coverage.json')]:
            self.assertEqual(command.count(flag), 1)
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertEqual(self.settings.read_bytes(), original)
        self.assertEqual(suite.read(run.folder / 'results.json')['results'][0]['inventorySha256'], pin)
        self.assertEqual(list(results.rows(run.folder)), [])
        self.assertFalse((run.folder / 'coverage.json').exists())

    def driver_output(self, out, environment_pin, terminal_pin, status=0, **more):
        out.mkdir(parents=True, exist_ok=True)
        (out / 'coverage.json').write_text('{}')
        (out / 'frame').write_bytes(b'synthetic')
        environment = dict(inventorySha256=environment_pin, observed_build=self.files.build,
                           coverage_export=dict(published=True, scanned_before_copy=True, copy_scan_passed=True), **more)
        row = dict(recipe=self.recipe.name, functional='failed' if status == 1 else 'passed',
                   cause='outcome', frames=[dict(path='frame')])
        suite.nightly.save(out / 'receipt.json', dict(environment=environment, interactions=[row],
                                                      secret_scan=dict(passed=True)))
        hashes = {name: digest((out / name).read_bytes()) for name in ('receipt.json', 'coverage.json')}
        suite.nightly.save(out / 'terminal.json', dict(schemaVersion=1, exit_code=status, files=hashes,
                                                       coverage_export=True, secret_scan=True, inventorySha256=terminal_pin))
        return SimpleNamespace(returncode=status)

    def test_success_and_failure_need_both_audited_pins(self):
        pin = self.args.private_inventory
        out = self.files.root / 'result'
        for status in (0, 1):
            args = (out, self.recipe.name, self.files.build['gitCommit'], pin, status)
            self.driver_output(out, pin, pin, status)
            self.assertEqual(admission.verdict(*args)[0], suite.FAILED if status else suite.PASSED)
            for env, terminal in [(None, pin), (pin, 'b' * 64)]:
                self.driver_output(out, env, terminal, status)
                with self.assertRaises(suite.CouldntRun):
                    admission.verdict(*args)
            self.driver_output(out, pin, pin, status)
            (out / 'coverage.json').write_text('changed')
            with self.assertRaises(suite.CouldntRun):
                admission.verdict(*args)

    def test_a_pass_with_a_failed_cleanup_has_its_own_exit(self):
        pin, out = self.args.private_inventory, self.files.root / 'result'
        args = (out, self.recipe.name, self.files.build['gitCommit'], pin)
        self.driver_output(out, pin, pin, 2, cleanup_errors=['the private folder is still there'])
        result, said = admission.verdict(*args, 2)
        self.assertEqual(result, suite.PASSED)
        self.assertIn('cleanup after it failed: the private folder', said)
        for status, more in (2, {}), (0, dict(cleanup_errors=['x'])):
            self.driver_output(out, pin, pin, status, **more)
            with self.assertRaises(suite.CouldntRun):
                admission.verdict(*args, status)

    def test_other_local_native_target_and_recipe(self):
        f = self.files
        self.recipe.name = self.args.recipes = 'history.saved_copy_strip'
        self.args.desktop = 'fedora-gnome-wayland'
        self.args.package = 'rpm'
        self.args.private_source['package'] = 'fedora44'
        self.asset.return_value = 'fedora44-x86_64.rpm'
        self.proof['request'].update(privateSource=self.args.private_source, desktop=self.args.desktop,
                                     recipe=self.args.recipes, package='rpm', asset=self.asset.return_value)
        rpm = f.mounted / ('putgd-' + f.build['packageVersion'] + '-1.fc44.x86_64.rpm')
        f.deb.rename(rpm)
        (f.mounted / 'SHA256SUMS').write_text(f"{self.proof['request']['sha256']}  {rpm.name}\n")
        self.authorize()
        self.assertEqual(self.plan()['asset'], self.asset.return_value)

    def test_no_fallback_or_overrides(self):
        for key, value in [('private_inventory', None), ('private_inventory', 'X' * 64),
                           ('private_inventory', 'a' * 64), ('private_source', None), ('tag', 'v26.1226.51'),
                           ('desktop', 'other'), ('recipes', '*'), ('recipes', self.recipe.name + ',other.id'),
                           ('package', 'appimage'), ('guest', True), ('resume', self.files.root),
                           ('catalog', self.files.directory), ('red', True), ('missing_since', 0)]:
            with self.subTest(key=key), patch.object(self.args, key, value, create=True), self.assertRaises(suite.CouldntRun):
                self.plan()
        for selection in ([], [self.recipe, self.recipe], [SimpleNamespace(name='other.id')]):
            self.choose.return_value = selection
            with self.assertRaises(suite.CouldntRun):
                self.plan()
        self.choose.return_value = [self.recipe]
        with patch.object(self.recipe, 'destinations', ('local', 's3')), self.assertRaises(suite.CouldntRun):
            self.plan()
        self.files.container.return_value = False
        with self.assertRaises(suite.CouldntRun):
            self.plan()

    def test_closed_settings_and_independent_pin(self):
        for job in [dict(self.job, extra=True), dict(self.job, red=0), dict(self.job, profile='other'),
                    dict(self.job, privateSource=dict(self.args.private_source, dirty=1)),
                    dict(self.job, inventory=dict(self.job['inventory'], extra=False)),
                    dict(self.job, inventory=dict(self.job['inventory'], sha256='f' * 64))]:
            self.settings.write_text(json.dumps(job))
            with self.assertRaises(suite.CouldntRun):
                self.plan()
        self.settings.write_text('{"red":false,' + json.dumps(self.job)[1:])
        with self.assertRaises(suite.CouldntRun):
            self.plan()
        self.proof['request']['sha256'] = '1' * 64
        self.authorize()
        with self.assertRaises(suite.CouldntRun):
            self.plan()
        self.proof['request']['sha256'] = self.files.request['sha256']
        self.proof['inventoryTreeSha256'] = 'f' * 64
        self.authorize()
        with self.assertRaises(suite.CouldntRun):
            self.plan()

    def test_no_redirected_package_directories(self):
        elsewhere = self.files.root / 'elsewhere'
        elsewhere.mkdir()
        self.link.unlink()
        for path in (self.link.parent / self.asset.return_value, self.link.parent, suite.BASE / 'builds'):
            with self.subTest(path=path):
                if path.exists():
                    path.rmdir()
                path.symlink_to(elsewhere)
                with self.assertRaises(suite.CouldntRun):
                    self.plan()
                self.assertEqual(list(elsewhere.iterdir()), [])
                path.unlink()

    def test_no_resume_plan_change_or_reused_unpack(self):
        run = suite.Run.create(self.plan())
        with self.assertRaises(suite.CouldntRun):
            suite.execute(suite.Run(run.folder))
        with patch.dict(run.plan, catalog=str(self.link)), self.assertRaises(suite.CouldntRun):
            suite.execute(run)
        (self.link.parent / self.asset.return_value / 'files').mkdir()
        with self.assertRaises(suite.CouldntRun):
            suite.execute(run)

    def test_recheck_every_input_before_desktop(self):
        f = self.files
        run = suite.Run.create(self.plan())
        with patch.object(suite, 'this_desktop', side_effect=AssertionError('desktop opened')):
            for path in [self.settings, f.directory / 'manifest.json', f.deb, f.installed,
                         self.link.parent / self.asset.return_value / f.deb.name]:
                original = path.read_bytes()
                path.write_bytes(original + b'x')
                with self.subTest(path=path), self.assertRaises(suite.CouldntRun):
                    suite.execute(run)
                path.write_bytes(original)
            with patch.dict(f.driver, files='1' * 64), self.assertRaises(suite.CouldntRun):
                suite.execute(run)
