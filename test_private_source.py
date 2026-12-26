"""Private packages must never fall back to a public download or supply public evidence."""
import json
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
