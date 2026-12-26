"""The contracts run on harness code and only the requested desktop fixtures."""
from pathlib import Path
import tempfile
import unittest

import contracts


class Runner(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.folder / 'h'
        self.root.mkdir()

    def test_discovery_has_both_scopes_and_no_fixture_tests(self):
        for name in ('test_new.py', 'tests/desktop/test_surface_new.py', 'tests/desktop/test_other.py',
                     'tests/fixtures/test_server.py', 'tests/desktop/helper.py'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.assertEqual(contracts.suites(self.root),
                         ['test_new.py', 'tests/desktop/test_other.py', 'tests/desktop/test_surface_new.py'])

    def desktop(self, extra):
        repo = self.folder / 'desktop'
        repo.mkdir()
        contracts.git(repo, 'init', '-q')
        for name in contracts.REQUIRED | set(extra):
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        contracts.git(repo, 'add', '.')
        contracts.git(repo, '-c', 'user.name=Tests', '-c', 'user.email=x@example.invalid', 'commit', '-qm', 'fixture')
        return repo, contracts.git(repo, 'rev-parse', 'HEAD').decode().strip()

    def test_only_the_pinned_sources_and_data_are_staged(self):
        sources = {'src/example.cpp', 'src/strings/en/more.toml'}
        repo, pin = self.desktop(sources | {'src/script.py', 'tests/desktop/test_other.py', 'tools/lab/lab.py'})
        (repo / 'src/example.cpp').write_text('dirty')
        with self.assertRaises(ValueError):
            contracts.fixtures(repo, 'HEAD', self.root)
        contracts.fixtures(repo, pin, self.root)
        copied = {str(path.relative_to(self.root)) for path in self.root.rglob('*') if path.is_file()}
        self.assertEqual(copied, contracts.REQUIRED | sources)
        self.assertEqual((self.root / 'src/example.cpp').read_text(), 'src/example.cpp')

    def test_a_mismatched_shared_fixture_is_not_overwritten(self):
        repo, pin = self.desktop([])
        tray = self.root / 'src/strings/en/tray.toml'
        tray.parent.mkdir(parents=True)
        tray.write_text('harness')
        with self.assertRaisesRegex(ValueError, 'disagree'):
            contracts.fixtures(repo, pin, self.root)
        self.assertEqual(tray.read_text(), 'harness')

    def test_skips_and_collection_errors_do_not_pass_or_hide_the_next_suite(self):
        output = self.folder / 'reports'
        (self.root / 'tests').mkdir()
        for name in ('contracts.py', 'tests/__init__.py'):
            (self.root / name).write_bytes((contracts.ROOT / name).read_bytes())
        (self.root / 'test_missing.py').write_text('import no_such_contract_dependency\n')
        (self.root / 'test_new.py').write_text(
            'import pytest\n@pytest.mark.parametrize("i", [0, 1])\ndef test_value(i):\n'
            '    if i: pytest.skip("synthetic dependency")\n')
        bad, partial = [contracts.run(self.root, name, output, False) for name in contracts.suites(self.root)]
        self.assertFalse(bad['ok'])
        self.assertFalse(partial['ok'])
        self.assertEqual(partial['counts'], {'passed': 1, 'skipped': 1})
        collected = contracts.run(self.root, 'test_new.py', self.folder / 'ids', True)
        self.assertTrue(collected['ok'])
        self.assertEqual(collected['counts'], {'collected': 2})
