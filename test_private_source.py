"""Private packages must never fall back to a public download or supply public evidence."""
from contextlib import nullcontext
import hashlib
import json
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import map_export
from tools.lab.map_suite import suite, results
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, Stopped
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver import gate, redact


class CatalogPolicyTests(unittest.TestCase):
    def test_policy_requires_the_exact_harness_files(self):
        paths = [gate.ROOT / path for path in (gate.GATE_PATH, gate.REDACT_PATH, gate.PIN_PATH)]
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
        field = redact.SECRET_FIELD
        policy = dict(schemaVersion=1, sha256=hashes, pattern=field.pattern, flags=field.flags,
                      excludedClasses=gate.NOT_SECRET_CLASSES, states=gate.checkout_pin())
        self.assertEqual(gate._policy(json.dumps(policy)),
                         (gate.checkout_pin(), field.pattern, field.flags, gate.NOT_SECRET_CLASSES))
        for path in paths:
            with self.subTest(path=path.name):
                changed = {**hashes, path.name: hashlib.sha256(path.read_bytes() + b'\n').hexdigest()}
                reason = 'driver-pin-differs-from-build' if path == gate.ROOT / gate.PIN_PATH else 'driver-classifier-differs-from-build'
                with self.assertRaisesRegex(ValueError, reason):
                    gate._policy(json.dumps(dict(policy, sha256=changed)))
                del changed[path.name]
                with self.assertRaisesRegex(ValueError, 'build-source-unavailable'):
                    gate._policy(json.dumps(dict(policy, sha256=changed)))

    def test_ambiguous_or_unknown_policy_is_refused(self):
        for data in ('{"schemaVersion":1,"schemaVersion":1}', '{"schemaVersion":2}', '[]'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                gate._policy(data)


class PrivateBuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(suite, 'BASE', self.root))
        self.container = self.enterContext(patch.object(suite.desktop_lock, 'in_container', return_value=True))
        self.enterContext(patch.object(suite, 'published', side_effect=AssertionError('public lookup')))
        self.identity = dict(commit='a' * 40, head='b' * 40, kind='worktree', dirty=True,
                             tree='c' * 40, package='ubuntu26.04', harness='d' * 40)
        self.tag = 'private-' + self.identity['commit']
        self.catalog = self.root / 'builds' / self.tag / 'catalog'
        self.catalog.mkdir(parents=True)
        self.build = dict(gitCommit=self.identity['commit'], gitTree=self.identity['tree'], dirty=False)
        (self.root / 'build-info.json').write_text(json.dumps(self.build))
        self.installed = self.root / 'installed.json'
        self.installed.write_text(json.dumps(self.build))
        (self.catalog / 'manifest.json').write_text(json.dumps(dict(build=self.build)))
        self.package = self.root / 'putgd_26.1225.55~dev+gaaaaaaaaaaaa_amd64.deb'
        self.package.write_bytes(b'synthetic')
        (self.root / 'SHA256SUMS').write_text(suite.nightly.digest(self.package) + '  ' + self.package.name)

    def package_for(self):
        return suite.package_for(self.tag, 'ubuntu26.04-x86_64.deb', self.identity,
                                 mounted=self.root, installed=self.installed)

    def test_private_package_digest_and_commit(self):
        package, commit = self.package_for()
        self.assertEqual((package.read_bytes(), commit), (b'synthetic', self.identity['commit']))
        self.package.write_bytes(b'different')
        with self.assertRaises(suite.CouldntRun):
            self.package_for()

    def test_wrong_installed_build_is_rejected(self):
        self.installed.write_text(json.dumps(dict(self.build, gitCommit='f' * 40)))
        with self.assertRaises(suite.CouldntRun):
            self.package_for()

    def test_mismatch_or_physical_host_is_rejected(self):
        for field, value in [('tree', 'f' * 40), ('package', 'fedora44'), ('dirty', False), ('kind', 'pr')]:
            with patch.dict(self.identity, {field: value}), self.assertRaises(suite.CouldntRun):
                self.package_for()
        self.container.return_value = False
        with self.assertRaises(suite.CouldntRun):
            self.package_for()
        self.container.return_value = True
        (self.catalog / 'manifest.json').write_text(json.dumps(dict(build=dict(self.build, dirty=True))))
        with self.assertRaises(suite.CouldntRun):
            self.package_for()

    def test_private_receipts_are_ineligible_even_with_a_release_label(self):
        for plan in [dict(tag=self.tag), dict(tag='v26.1225.55', privateSource=self.identity)]:
            (self.root / 'run.json').write_text(json.dumps(plan))
            self.assertEqual(list(results.rows(self.root, None)), [])
            with self.assertRaisesRegex(map_export.automated.ResultError, 'private builds'):
                map_export.export([self.root], self.root / 'records')

    def test_bad_metadata_and_missing_artifacts_are_setup_errors(self):
        for private in ([], {}, dict(self.identity, commit=3), dict(self.identity, tree=None)):
            with self.subTest(private=private), self.assertRaises(suite.CouldntRun):
                suite.package_for(self.tag, 'ubuntu26.04-x86_64.deb', private, mounted=self.root, installed=self.installed)
        self.installed.unlink()
        with self.assertRaises(suite.CouldntRun):
            self.package_for()
        args = SimpleNamespace(tag=self.tag, package='deb', private_source={})
        with patch.object(suite, 'asset_name', return_value='ubuntu26.04-x86_64.deb'), \
                patch.object(suite.source, 'now', return_value={}), self.assertRaises(suite.CouldntRun):
            suite.plan_run(args)

    def test_no_private_pass_for_empty_or_unverified_run(self):
        plan = dict(tag=self.tag, asset='ubuntu26.04-x86_64.deb', mode='container',
                    privateSource=self.identity, commit=self.identity['commit'], parked=True, red=False)
        run = SimpleNamespace(plan=plan, left=lambda: [], results=[])
        with patch.object(suite, 'package_for', return_value=(self.package, plan['commit'])), \
                patch.object(suite, 'this_desktop', return_value=nullcontext()):
            with self.assertRaisesRegex(suite.CouldntRun, 'package changed'):
                suite.execute(run)
            plan['sha256'] = suite.nightly.digest(self.package)
            with self.assertRaisesRegex(suite.CouldntRun, 'no private checks'):
                suite.execute(run)

    def test_only_comparisons_request_a_theme(self):
        plan = dict(commit=self.identity['commit'], host='container', desktop='ubuntu-gnome-wayland',
                    package='deb', mode='container', red=False, catalog=str(self.catalog))
        run = SimpleNamespace(plan=plan, folder=self.root)
        recipe = dict(name='history.saved_copy_strip', interactions=['history.saved-copy-strip'], checks=[])
        job = Mock()
        with patch.object(suite, 'recipe_version'), patch.object(suite.source, 'now'), \
                patch.object(results, 'verdict', return_value=('passed', 'fixture')):
            for private in (None, self.identity, dict(self.identity, comparisonTheme='dark')):
                if private:
                    plan['privateSource'] = private
                place = SimpleNamespace(session=lambda run: nullcontext(([], {})))
                suite.attempt(run, recipe, place, job)
                command = job.run.call_args.args[0]
                if private and 'comparisonTheme' in private:
                    self.assertEqual(command[-2:], ['--comparison-theme', 'dark'])
                else:
                    self.assertNotIn('--comparison-theme', command)

    def test_comparison_requires_saved_and_resolved_theme(self):
        environment = dict(desktop='ubuntu-gnome-wayland', host='container', placement='native',
                           package='deb', destination='local')
        ctx = DriverContext(Mock(), environment, {}, self.catalog, self.root)
        ctx.evidence.frame = Mock(return_value=dict(visible_pixels=True, sha256='1' * 64))
        saved = dict(document=dict(preferences=dict(appearance=dict(theme='dark'))))
        ctx.call = Mock(return_value=dict(document=dict(preferences={})))
        ctx.frame('ordinary')
        ctx.call.assert_not_called()
        with self.assertRaises(RecipeBlocked):
            ctx.verify_comparison_theme('dark')
        self.assertNotIn('comparison', environment)
        ctx.call.side_effect = [saved, dict(state='stopped'), saved,
                                dict(state='ready', appearance=dict(theme='dark', scheme='dark')),
                                dict(state='ready', appearance=dict(theme='dark', scheme='light')),
                                dict(state='ready', appearance=dict(theme='system', scheme='dark')),
                                dict(state='ready'), RecipeBlocked('resident unavailable'),
                                DriverFailed('session unavailable'), dict(state='stopped'), DriverFailed('no settings')]
        ctx.verify_comparison_theme('dark')
        first, last = ctx.frame('before'), ctx.frame('after')
        for label in ('preview', 'system', 'unknown', 'offline', 'no-session', 'no-settings'):
            self.assertIsNotNone(ctx.frame(label))
        for replies in ([Stopped('deadline')], [dict(state='stopped'), Stopped('deadline')]):
            ctx.call.side_effect = replies
            with self.assertRaises(Stopped):
                ctx.frame('interrupted')
        self.assertEqual(environment['comparison'], dict(theme='dark', steps=[], frames=[
            dict(path=first.path, sha256='1' * 64, theme='dark', source='settings'),
            dict(path=last.path, sha256='1' * 64, theme='dark', source='ui.viewState')]))

    def test_comparison_binds_the_same_assertion_with_or_without_a_picture(self):
        out = self.root / 'check'
        out.mkdir()
        ctx = SimpleNamespace(out=out, environment={'comparison': {'steps': []}}, frames=[],
                              recipe=SimpleNamespace(interactions=['history.saved-copy-strip'], checks=[]), red=False)
        step = 'left alone, the strip goes away by itself'
        with self.assertRaises(AssertionError), suite.proof.proves(ctx, ctx.recipe.interactions, step, 'shown-8'):
            error = AssertionError('timeout')
            error.expected = True
            raise error
        ctx.frames.append(SimpleNamespace(path='frames/check/08-shown-8.png', label='shown-8'))
        with suite.proof.proves(ctx, ctx.recipe.interactions, step, 'shown-8'):
            pass
        missed, shown = ctx.environment['comparison']['steps']
        self.assertEqual(missed['step'], shown['step'])
        self.assertEqual((missed['result'], missed['path']), ('missed', None))
        self.assertEqual((shown['result'], shown['path']), ('shown', ctx.frames[0].path))
