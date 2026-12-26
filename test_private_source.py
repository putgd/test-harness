"""Private packages must never fall back to a public download or supply public evidence."""
from contextlib import nullcontext
import json
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import map_export
from tools.lab.map_suite import suite, results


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
