"""Synthetic private inventory checks. No product, desktop, PNG decoding or public output."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.lab.map_suite import suite
from tools.lab.surface_driver import collect, gate, inventory, inventory_trial, run
from tools.lab.surface_driver.api import Recipe, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import recordings
from tools.lab.surface_driver.catalog import Catalog
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.redact import Sensitive


def encode(data):
    return json.dumps(data, sort_keys=True).encode()


def digest(data):
    return sha256(data).hexdigest()


def control(name, cls='QLineEdit', kind='field', **extra):
    row = {'name': name, 'class': cls, 'kind': kind, 'enabled': True, 'text': '', 'rect': [1, 2, 3, 4]}
    if kind == 'field':
        row.update(echo=0, readOnly=False)
    return dict(row, **extra)


ADVANCED = '05-settings-advanced'
MENU = '00-tray-menu-idle'
TRAY = '00-tray-upload-status'


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.root / 'catalog'
        self.mounted = self.root / 'putgd'
        self.installed = self.root / 'installed.json'
        self.mounted.mkdir()
        self.directory.mkdir()
        self.driver = dict(commit='d' * 40, changed=[], files='e' * 64)
        self.enterContext(patch.object(inventory.source, 'now', return_value=self.driver))
        self.container = self.enterContext(patch.object(inventory.desktop_lock, 'in_container', return_value=True))
        private = dict(kind='worktree', commit='a' * 40, head='b' * 40, tree='c' * 40, dirty=True,
                       harness='d' * 40, package='ubuntu26.04', comparisonTheme='dark')
        self.build = dict(schemaVersion=1, sourceProvenance='git', gitCommit='a' * 40, gitTree='c' * 40,
                          dirty=False, commitCount=51, baseVersion='26.1226.51',
                          version='26.1226.51-dev+gaaaaaaaaaaaa', packageVersion='26.1226.51~dev+gaaaaaaaaaaaa')
        self.installed.write_bytes(encode(self.build))
        (self.mounted / 'build-info.json').write_bytes(encode(self.build))
        self.deb = self.mounted / 'putgd_26.1226.51~dev+gaaaaaaaaaaaa_amd64.deb'
        self.deb.write_bytes(b'synthetic package')
        checksum = digest(self.deb.read_bytes())
        (self.mounted / 'SHA256SUMS').write_text(f'{checksum}  {self.deb.name}\n')
        self.request = dict(mode='private-inventory-v1', side='after', destination='local', host='container',
                            desktop='kubuntu-kde-wayland', recipe='settings_folders.config_file',
                            tag='private-' + private['commit'], privateSource=private, package='deb',
                            asset='ubuntu26.04-x86_64.deb', sha256=checksum, synthetic=True,
                            red=False, publish=False, release=False)
        self.files = {}
        self.populate()
        self.proof = dict(request=deepcopy(self.request), inventoryTreeSha256='',
                          build=deepcopy(self.build), harnessFiles=self.driver['files'], files={})
        for name, raw in self.files.items():
            self.write(name, raw)

    def write(self, name, raw):
        path = self.directory / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        self.proof['files'][name] = digest(raw)

    def seal(self):
        index = self.proof['files']
        self.proof['inventoryTreeSha256'] = digest(b''.join(
            index[name].encode() + b'  ./' + name.encode() + b'\n' for name in sorted(index)))
        return json.dumps(self.proof, sort_keys=True, separators=(',', ':')).encode()

    def populate(self):
        def pair(stem, rows=(), widgets=()):
            cls = 'QMenu' if stem == MENU else 'QWidget'
            data = dict(width=100, height=50, controls=list(rows), keys=[])
            data['class'] = cls
            self.files[stem + '.controls.json'] = encode(data)
            if stem != MENU:
                self.files[stem + '.text.json'] = encode({'class': cls, 'widgets': list(widgets)})

        def shot(stem, paired=True):
            row = dict(file=stem + '.png', width=100, height=50)
            if paired:
                row['controls'] = stem + '.controls.json'
            return row

        roots = sorted(inventory.REQUIRED | {MENU, 'other-page', '30-review'})
        captures = [shot(name) for name in roots] + [shot('history-remote-groups', False)]
        for stem in roots:
            pair(stem)
        pair('46a-capture-countdown', [control('captureCountdown', 'QWidget', 'button', rect=[0, 0, 100, 50])])
        pair(MENU, [control('menuAction', 'QAction', 'menu-item', submenu=False, text='&Open')])
        pair(ADVANCED, [control('ordinary'), control('alternate'), control('historyLink'),
                        control('buttonToken', 'QToolButton', 'button')],
             [{'path': 'page/ordinary', 'class': 'QLineEdit', 'visible': False, 'accessibleName': 'Hidden hint'}])
        pair('other-page', [control('alternate', echo=2, sensitive=True),
                            control('notes', 'QPlainTextEdit', 'text-area', sensitive=True)])
        pair(TRAY, [control('trayOnly', sensitive=True)],
             [{'path': 'page/trayFallback', 'class': 'QLabel', 'visible': True, 'text': 'Tray hint'}])
        for folder in ('widths', 'widths-large-text', 'large-text'):
            large = folder == 'large-text'
            ledger = 'large-text-captures.json' if large else 'widths-captures.json'
            rows = [shot(f'example-{n}') for n in range(11 if large else 52)]
            for row in rows:
                pair(folder + '/' + row['file'][:-4], [control('sweepOnly', sensitive=True)])
            if large:
                rows.extend(shot(s.split('/')[1], False) for s in sorted(inventory.PIXELS_ONLY) if '/' in s)
            self.files[folder + '/' + ledger] = encode(rows)
            captures.extend(dict(file=folder + '/' + row['file'], width=100, height=50) for row in rows)
        self.manifest = dict(kind='synthetic-ui-inventory', build=self.build, platform='offscreen',
                             images=[], skippedCaptures=[], networkActions=0, sourceReads=0,
                             qtVersion='6.4.2', desktopAcceptance=False, credentialFixture='synthetic session only',
                             scope=dict(review=True, recordOnly=False, editorOnly=False, handshake=False),
                             captures=captures)
        self.files['manifest.json'] = encode(self.manifest)

    def load(self, *, raw=None, pin=None):
        if raw is None:
            if 'inventoryTreeSha256' in self.proof and 'files' in self.proof:
                self.seal()
            raw = encode(self.proof)
        return inventory.PrivateInventory(self.request, raw, digest(raw) if pin is None else pin,
                                          directory=self.directory, mounted=self.mounted, installed=self.installed)

    def context(self, catalog):
        ctx = DriverContext.__new__(DriverContext)
        ctx.catalog, ctx.destination, ctx._captures = catalog, 'local', {}
        return ctx

    def trial(self):
        """Use the native reader on synthetic files, with a projected ConfigMap."""
        init = inventory.PrivateInventory.__init__

        def fixture(obj, *args):
            init(obj, *args, directory=self.directory, mounted=self.mounted, installed=self.installed)

        self.enterContext(patch.object(inventory.PrivateInventory, '__init__', fixture))
        self.enterContext(patch.object(inventory_trial, 'BASE', self.root))
        self.enterContext(patch.object(suite, 'asset_name', return_value=self.request['asset']))
        self.settings = self.root / 'lab-test/settings.json'
        self.settings.parent.mkdir()
        version = self.settings.parent / '..version/settings.json'
        version.parent.mkdir()
        self.settings.symlink_to(version)
        self.enterContext(patch.object(inventory_trial, 'SETTINGS', self.settings))
        self.pin = digest(self.seal())
        request = self.request
        self.job = dict(profile=request['desktop'], recipes=request['recipe'], red=False, resultsId='1' * 32,
                        privateSource=request['privateSource'], inventory=dict(proof=self.proof, sha256=self.pin))
        self.settings.write_bytes(encode(self.job))
        folder = self.root / 'runs/example'
        self.out = folder / 'recipes' / request['recipe']
        self.argv = ['--host', 'container', '--placement', 'native', '--desktop', request['desktop'],
                     '--host-profile', str(folder / 'host.json'), '--session-root', str(self.root / 's/12345678'),
                     '--bin-dir', str(self.root / 'builds' / request['tag'] / (request['asset'] + '.bin')),
                     '--catalog', '/catalog', '--package', request['package'], '--destination', 'local',
                     '--recipes', request['recipe'], '--build', request['privateSource']['commit'],
                     '--comparison-theme', 'dark', '--scroll-into-view', '--campaign', 'map-suite',
                     '--out', str(self.out), '--coverage', str(self.out) + '-coverage.json',
                     '--private-inventory', self.pin]
        return run.parser().parse_args(self.argv), run.discover(request['recipe'])

    def test_another_local_recipe_on_x11_and_fedora_rpm(self):
        self.request.update(desktop='mint-cinnamon-x11', asset='ubuntu24.04-x86_64.deb',
                            recipe='settings_folders.saved_package')
        self.request['privateSource']['package'] = 'ubuntu24.04'
        self.proof['request'] = deepcopy(self.request)
        self.assertEqual(self.load().profile['session'], 'x11')
        self.request.update(desktop='fedora45-kde-wayland', package='rpm', asset='fedora45-x86_64.rpm')
        self.request['privateSource']['package'] = 'fedora45'
        self.proof['request'] = deepcopy(self.request)
        with self.assertRaises(RecipeBlocked):
            self.load()
        rpm = self.deb.rename(self.mounted / f"putgd-{self.build['packageVersion']}-1.fc45.x86_64.rpm")
        (self.mounted / 'SHA256SUMS').write_text(self.request['sha256'] + '  ' + rpm.name + '\n')
        args, recipes = self.trial()
        catalog = inventory_trial.admit(args, recipes)
        self.assertEqual(catalog.profile['desktop'], self.request['desktop'])
        with patch.object(suite, 'asset_name', return_value='fedora44-x86_64.rpm'), self.assertRaises(RecipeBlocked):
            inventory_trial.admit(args, recipes)

    def test_no_overrides_or_changed_job_selection(self):
        args, recipes = self.trial()
        inventory_trial.check_output(args)
        with self.assertRaises(SystemExit):
            run.main(self.argv + ['--private-inventory', self.pin])
        for key, value in dict(coverage=self.root / 'shared.json', campaign='shared', private_inventory='bad',
                               out=self.root / 'elsewhere', recipes='settings_folders.*').items():
            with self.subTest(key=key), patch.object(args, key, value), self.assertRaises(SystemExit):
                inventory_trial.check_output(args)
        for key, value in dict(private_inventory='2' * 64, package='rpm', build='a' * 12, comparison_theme=None,
                               recipes='*', red=True, profiles=self.root, catalog=self.directory, host='other',
                               destination='s3', bin_dir='elsewhere', session_root='/tmp', run='other').items():
            with self.subTest(key=key), patch.object(args, key, value), self.assertRaises(RecipeBlocked):
                inventory_trial.admit(args, recipes)
        for selected in ([], recipes * 2, run.discover('settings_folders.saved_package')):
            with self.assertRaises(RecipeBlocked):
                inventory_trial.admit(args, selected)
        envelope = self.job['inventory']
        for change in (dict(profile='other'), dict(recipes=args.recipes + ',other'), dict(red=0),
                       dict(privateSource=dict(self.request['privateSource'], dirty=1)), dict(extra=True),
                       dict(inventory=dict(envelope, extra=1)), dict(inventory=dict(envelope, sha256='0' * 64)),
                       dict(inventory=dict(envelope, proof=dict(self.proof, harnessFiles='a' * 64)))):
            self.settings.write_bytes(encode(dict(self.job, **change)))
            with self.subTest(key=next(iter(change))), self.assertRaises(RecipeBlocked):
                inventory_trial.admit(args, recipes)
        self.settings.write_bytes(b'{"red":false,' + encode(self.job)[1:])
        with patch.object(run, 'Target') as target:
            self.assertEqual(run.main(self.argv), 2)
            target.assert_not_called()
        self.assertEqual(collect.require_terminal(self.out)['inventorySha256'], self.pin)

    def test_private_driver_reaches_only_the_bound_recipe_and_audits_the_pin(self):
        args, recipes = self.trial()
        folder = self.out.parent.parent / 'host'
        config = dict(name='container', profile=dict(name=args.desktop), host='127.0.0.1',
                      transport='local', user='lab', run=str(folder), vnc_port=5900)
        target = Mock(run=folder, root=args.session_root, physical=Mock(config=config), _created_root=True,
                      info=dict(id='container', profile=args.desktop), socket='local', buffer_witness=None,
                      kwin_entry_receipts=[], private_cleanup='removed')
        target.identity.return_value = dict(session_type='wayland')
        target.close.return_value = []
        with patch.dict(config, host='other'), self.assertRaises(RecipeBlocked):
            inventory_trial.check_target(args, target)

        def reply(method, *unused):
            if method == 'ui.snapshot':
                return dict(build=self.build)
            if method == 'settings.get':
                return dict(metadata=dict(path=target.root + '/config/putgd/config.json', observedRevision=1),
                            document=dict(profiles=[], preferences=dict(appearance=dict(theme='dark'))))
            self.assertEqual(method, 'settings.patch')

        self.enterContext(patch.object(run, 'Target', return_value=target))
        self.enterContext(patch.object(run, 'guard_target'))
        self.enterContext(patch.object(run, 'keep_window_state'))
        self.enterContext(patch('tools.lab.surface_driver.graphics.Graphics', return_value=Mock(report={})))
        self.enterContext(patch.object(DriverContext, 'call', side_effect=reply))
        self.enterContext(patch.object(DriverContext, 'start_notifications'))
        self.enterContext(patch.object(DriverContext, 'shell_baseline', return_value=None))
        row = run.ReceiptRow('advanced.config-file', args.desktop, args.package, 'passed', recipe=args.recipes)
        with patch.object(run, '_run_recipes', return_value=[row]) as inner:
            self.assertEqual(run.main(self.argv), 0)
        ctx, selected, env, out, campaign, coverage, _ = inner.call_args.args
        self.assertIs(selected[0], recipes[0])
        self.assertEqual(ctx._secret_names(), {'alternate', 'notes', 'trayOnly'})
        for other in ([], recipes * 2, run.discover('settings_folders.saved_package')):
            with self.assertRaises(RecipeBlocked):
                inventory_trial.check_run(ctx, other, env, out, campaign, coverage)
        terminal = collect.require_terminal(out)
        self.assertEqual(terminal['inventorySha256'], self.pin)
        receipt = json.loads((out / 'receipt.json').read_text())
        self.assertEqual(receipt['environment']['inventorySha256'], self.pin)
        self.assertNotIn('inventoryTreeSha256', json.dumps(receipt))
        del terminal['inventorySha256']
        (out / 'terminal.json').write_bytes(encode(terminal))
        with self.assertRaises(RuntimeError):
            collect.require_terminal(out)

    def test_full_semantics_hidden_text_and_all_root_sensitive_names(self):
        obj = self.load()
        self.assertEqual(obj.manifest, self.manifest)
        full = self.root / 'full'
        shutil.copytree(self.directory, full)
        (full / 'manifest.json').write_bytes(encode(dict(self.manifest, kind='synthetic-ui-catalog')))
        catalog = Catalog(full, obj.profile)
        self.assertEqual(list(obj.inventories), list(catalog.inventories))
        self.assertEqual(obj.inventories, catalog.inventories)
        self.assertEqual(obj.sensitive_by_state[ADVANCED], {'historyLink'})
        self.assertEqual(obj.sensitive_by_state['other-page'], {'alternate', 'notes'})
        self.assertEqual(obj.sensitive_union, {'alternate', 'notes', 'historyLink', 'trayOnly'})
        declared = {name: sorted(names) for name, names in obj.sensitive_by_state.items() if names and name != TRAY}
        self.assertEqual(declared, gate.catalog_states(full)[1])
        ctx = self.context(obj)
        self.assertEqual(ctx._secret_names(), {'alternate', 'notes', 'trayOnly'})
        self.assertEqual(ctx._secret_names(), self.context(catalog)._secret_names())
        ctx = self.context(self.load())
        del ctx.catalog.inventories['other-page']
        ctx.evidence = Mock()
        ctx._observed({'nested': json.dumps([dict(objectName='alternate', text='sample visible words')])})
        self.assertEqual(ctx.evidence.redactor.remember.call_count, 2)
        self.assertIsInstance(ctx.evidence.redactor.remember.call_args.args[0], Sensitive)
        (self.directory / (ADVANCED + '.text.json')).unlink()
        for selector, state in [('ordinary', ADVANCED), ('text:Open', MENU), ('trayFallback', None)]:
            matches = obj.candidates(selector, 'settings', state)
            self.assertTrue(matches)
            self.assertEqual(matches, catalog.candidates(selector, 'settings', state))
        self.assertEqual(obj.spoken('ordinary')[0]['accessibleName'], 'Hidden hint')
        self.assertEqual(obj.resolve('ordinary', 'settings', ADVANCED), catalog.resolve('ordinary', 'settings', ADVANCED))

    def test_no_implicit_admission_and_full_reference_still_works(self):
        with self.assertRaises(RecipeBlocked):
            Catalog(self.directory, {})
        with self.assertRaises(suite.CouldntRun):
            suite.catalog(self.request['tag'], 'a' * 40, self.directory)
        with self.assertRaises(ValueError):
            gate.catalog_states(self.directory)
        with patch.object(run, '_run_recipes') as inner, self.assertRaises(RecipeBlocked):
            run.run_recipes(self.context(self.load()), [], {'destination': 'local'}, self.root, None, None)
        inner.assert_not_called()
        tag = self.request['tag']
        build_dir = self.root / 'builds' / tag
        build_dir.mkdir(parents=True)
        (build_dir / 'catalog').symlink_to(self.directory)
        with patch.object(suite, 'BASE', self.root), self.assertRaises(suite.CouldntRun):
            suite.package_for(tag, self.request['asset'], self.request['privateSource'],
                              mounted=self.mounted, installed=self.installed)
        (self.directory / 'manifest.json').write_bytes(encode(dict(self.manifest, kind='synthetic-ui-catalog')))
        image = self.directory / (ADVANCED + '.png')
        image.write_bytes(b'path lookup only')
        full = Catalog(self.directory, {})
        self.assertEqual(full.reference(ADVANCED), image)
        self.assertEqual(suite.catalog('full', 'a' * 40, self.directory), self.directory)

    def test_review_fixtures_use_only_the_verified_controls(self):
        ctx = self.context(self.load())
        scope = Mock(ctx=ctx)
        (self.directory / '30-review.controls.json').write_bytes(b'invalid after verification')
        recordings.review_catalog(scope, '30-review')
        self.assertEqual(ctx._captures, {'review': '30-review'})
        controls = recordings.controls(scope)
        controls.controls.append(control('unexpected'))
        self.assertEqual(recordings.controls(scope).controls, [])
        del ctx.catalog.inventories['30-review']
        with self.assertRaisesRegex(RecipeBlocked, 'inventory missing'):
            recordings.controls(scope)

    def test_state_selection_never_grants_pixels(self):
        ctx = self.context(self.load())
        ctx.use_catalog('settings', ADVANCED)
        self.assertEqual(ctx._captures, {'settings': ADVANCED})
        self.assertFalse(ctx.catalog.inventory_refused)
        (self.directory / (ADVANCED + '.png')).write_bytes(b'unexpected')
        with self.assertRaisesRegex(RecipeBlocked, 'no reference images'):
            ctx.catalog.reference(ADVANCED)
        self.assertTrue(ctx.catalog.inventory_refused)
        for name in ('../other-page', 'missing', TRAY, 'history-remote-groups', 'widths/example-0'):
            with self.assertRaises(RecipeBlocked):
                ctx.use_catalog('settings', name)
        self.assertEqual(ctx._captures, {'settings': ADVANCED})

    def test_frames_fail_before_capture_including_caught_requests(self):
        ctx = self.context(self.load())
        ctx.recipe, ctx.target, ctx._frames_withheld = Mock(desktop_drawn=True), Mock(), True
        with self.assertRaisesRegex(RecipeBlocked, 'no reference images'):
            ctx.frame('step', reference='')
        self.assertTrue(ctx.catalog.inventory_refused)
        ctx.target.capture_image.assert_not_called()

        def caught(context):
            try:
                context.catalog.reference(ADVANCED)
            except RecipeBlocked:
                pass

        def downstream(context):
            caught(context)
            raise RecipeFailed('downstream assertion')

        fake = Mock(catalog=self.load(), target=None, frames=[], reviews=[], notes=[], proved=[])
        env = dict(desktop='kubuntu-kde-wayland', package='deb', host='container', placement='native',
                   destination='local', build='a' * 40)
        with patch.object(run, 'shell_check', return_value=None), patch.object(run, 'write_receipts'), \
                patch.object(run, '_cleanup_fixtures', return_value=([], None)), patch.object(run, 'finish_evidence'):
            for fn in (caught, downstream):
                fake.catalog = self.load()
                rows = run._run_recipes(fake, [Recipe((), fn)], env, self.root, None, self.root / 'coverage.json', [])
                self.assertEqual([r.functional for r in rows], ['blocked'])

    def test_exact_private_scope_even_with_matching_proof(self):
        for key, value in dict(side='before', tag='v26.1226.51', package='rpm', asset='other.deb', mode='full',
                               host='physical', desktop='other', recipe='*', publish=True, release=True,
                               destination='s3', red=True, synthetic=False, publishedNightly={}).items():
            with self.subTest(key=key), patch.dict(self.request, {key: value}), \
                    patch.dict(self.proof, request=self.request), self.assertRaises(RecipeBlocked):
                self.load()
        for key, value in dict(kind='commit', package='debian13', comparisonTheme='light', dirty=1).items():
            with self.subTest(key=key), patch.dict(self.request['privateSource'], {key: value}), \
                    patch.dict(self.proof, request=self.request), self.assertRaises(RecipeBlocked):
                self.load()
        self.container.return_value = False
        with self.assertRaises(RecipeBlocked):
            self.load()

    def test_independent_pin_harness_package_and_installed_build(self):
        self.seal()
        with self.assertRaises(RecipeBlocked):
            self.load(raw=encode(dict(self.proof, inventoryTreeSha256='b' * 64)))
        old = dict(self.proof, qualifiedAgainstSha256=self.proof['inventoryTreeSha256'])
        del old['inventoryTreeSha256']
        with self.assertRaises(RecipeBlocked):
            self.load(raw=encode(old))
        with self.assertRaises(RecipeBlocked):
            self.load(pin='0' * 64)
        with self.assertRaises(RecipeBlocked):
            self.load(raw=b'{"request":null,' + encode(self.proof)[1:])
        for name in list(self.proof):
            with self.subTest(missing=name), patch.dict(self.proof), self.assertRaises(RecipeBlocked):
                del self.proof[name]
                self.load()
        with patch.dict(self.request['privateSource'], head='f' * 40), self.assertRaises(RecipeBlocked):
            self.load()
        for key, value in [('commit', '0' * 40), ('changed', ['modified']), ('files', 'b' * 64)]:
            with patch.dict(self.driver, {key: value}), self.assertRaises(RecipeBlocked):
                self.load()
        for path, value in [(self.installed, encode(dict(self.build, dirty=0))),
                            (self.mounted / 'build-info.json', encode(dict(self.build, gitTree='d' * 40))),
                            (self.mounted / 'SHA256SUMS', b'wrong'), (self.deb, b'unrelated package')]:
            original = path.read_bytes()
            path.write_bytes(value)
            with self.subTest(path=path.name), self.assertRaises(RecipeBlocked):
                self.load()
            path.write_bytes(original)
        (self.mounted / 'other.deb').write_bytes(b'other')
        with self.assertRaises(RecipeBlocked):
            self.load()

    def test_a_consistent_release_build_is_still_ineligible(self):
        release = dict(self.build, version='26.1226.51', packageVersion='26.1226.51')
        self.proof['build'] = release
        self.installed.write_bytes(encode(release))
        (self.mounted / 'build-info.json').write_bytes(encode(release))
        self.write('manifest.json', encode(dict(self.manifest, build=release)))
        package = self.deb.rename(self.mounted / 'putgd_26.1226.51_amd64.deb')
        (self.mounted / 'SHA256SUMS').write_text(self.request['sha256'] + '  ' + package.name + '\n')
        with self.assertRaises(RecipeBlocked):
            self.load()

    def test_metadata_and_capture_validation_even_with_updated_index(self):
        for change in (dict(kind='synthetic-ui-catalog'), dict(images=['a.png']), dict(scope={}),
                       dict(platform='xcb'), dict(networkActions=False), dict(sourceReads=1),
                       dict(desktopAcceptance=0), dict(skippedCaptures=['x']), dict(sequence={}),
                       dict(build=dict(self.build, commitCount=52)), dict(captures=[]),
                       dict(captures=self.manifest['captures'] * 2)):
            self.write('manifest.json', encode(dict(self.manifest, **change)))
            with self.subTest(key=next(iter(change))), self.assertRaises(RecipeBlocked):
                self.load()
        for change in (dict(controls='../unsafe'), dict(file='../bad.png'), dict(width=True), dict(height=2)):
            captures = deepcopy(self.manifest['captures'])
            captures[0].update(change)
            self.write('manifest.json', encode(dict(self.manifest, captures=captures)))
            with self.assertRaises(RecipeBlocked):
                self.load()

    def test_exact_sidecars_ledgers_and_no_mixed_or_linked_files(self):
        for name in ('manifest.json', TRAY + '.controls.json', TRAY + '.text.json', MENU + '.controls.json',
                     'other-page.controls.json', 'widths/example-0.text.json',
                     'widths-large-text/widths-captures.json', 'large-text/large-text-captures.json'):
            path = self.directory / name
            path.unlink()
            del self.proof['files'][name]
            with self.subTest(name=name), self.assertRaises(RecipeBlocked):
                self.load()
            self.write(name, self.files[name])
        for name in ('other.png', 'unlisted.controls.json', MENU + '.text.json', 'catalog-check.json'):
            self.write(name, b'{}')
            with self.subTest(name=name), self.assertRaises(RecipeBlocked):
                self.load()
            (self.directory / name).unlink()
            del self.proof['files'][name]
        name = 'other-page.controls.json'
        original = self.directory / name
        copy = self.root / 'copy'
        original.rename(copy)
        original.symlink_to(copy)
        with self.assertRaises(RecipeBlocked):
            self.load()

    def test_drift_duplicate_keys_geometry_echo_and_ledger_order(self):
        name = 'other-page.controls.json'
        data = json.loads(self.files[name])
        del data['controls'][1]['sensitive']
        (self.directory / name).write_bytes(encode(data))
        with self.assertRaises(RecipeBlocked):
            self.load()
        for change in (dict(echo=2, sensitive=False), dict(enabled=1), dict(rect=[0, 1, 2])):
            malformed = json.loads(self.files[name])
            malformed['controls'][0].update(change)
            self.write(name, encode(malformed))
            with self.assertRaises(RecipeBlocked):
                self.load()
        self.write(name, b'{"width":100,' + self.files[name][1:])
        with self.assertRaises(RecipeBlocked):
            self.load()
        self.write(name, self.files[name])
        ledger = 'widths/widths-captures.json'
        self.write(ledger, encode(json.loads(self.files[ledger])[::-1]))
        with self.assertRaises(RecipeBlocked):
            self.load()
