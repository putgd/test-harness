"""The contracts run on harness code and only the requested desktop fixtures."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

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
        return repo, self.commit(repo)

    def commit(self, repo):
        contracts.git(repo, 'add', '.')
        contracts.git(repo, '-c', 'user.name=Tests', '-c', 'user.email=x@example.invalid', 'commit', '-qm', 'fixture')
        return contracts.git(repo, 'rev-parse', 'HEAD').decode().strip()

    def test_snapshot_ignores_global_templates_and_recreates_head(self):
        repo, pin = self.desktop([])
        template = self.folder / 'template'
        template.mkdir()
        (template / 'unexpected').touch()
        (self.folder / '.gitconfig').write_text(
            f'[init]\n\ttemplateDir = {template}\n[core]\n\tautocrlf = true\n\tfilemode = false\n')
        with patch.object(contracts, 'ROOT', repo), patch.dict(os.environ, HOME=str(self.folder)):
            self.assertEqual(contracts.snapshot(self.root), pin)
        self.assertFalse((self.root / '.git/unexpected').exists())
        self.assertEqual(contracts.git(self.root, 'rev-parse', 'HEAD').decode().strip(), pin)
        self.assertEqual(contracts.git(self.root, 'status', '--porcelain'), b'')

    def test_snapshot_rejects_unstaged_and_staged_changes(self):
        repo, _ = self.desktop(['contracts.py'])
        (repo / 'contracts.py').write_text('uncommitted')
        with patch.object(contracts, 'ROOT', repo):
            with self.assertRaisesRegex(ValueError, 'tracked harness changes'):
                contracts.snapshot(self.root)
            contracts.git(repo, 'add', 'contracts.py')
            with self.assertRaisesRegex(ValueError, 'tracked harness changes'):
                contracts.snapshot(self.root)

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

    def test_only_the_product_flake_is_required_for_cache_checks(self):
        image = 'tools/lab/nixos66/nightly-image.nix'
        repo, pin = self.desktop([image])
        selected = contracts.fixtures(repo, pin, self.root)
        self.assertIn('flake.nix', selected)
        self.assertNotIn(image, selected)
        self.assertFalse((self.root / image).exists())
        (repo / 'flake.nix').unlink()
        with self.assertRaisesRegex(ValueError, 'missing desktop fixtures: flake[.]nix'):
            contracts.fixtures(repo, self.commit(repo), self.root)

    def test_a_mismatched_shared_fixture_is_not_overwritten(self):
        repo, pin = self.desktop([])
        tray = self.root / 'src/strings/en/tray.toml'
        tray.parent.mkdir(parents=True)
        tray.write_text('harness')
        with self.assertRaisesRegex(ValueError, 'disagree'):
            contracts.fixtures(repo, pin, self.root)
        self.assertEqual(tray.read_text(), 'harness')

    def test_symlink_blob_is_not_a_desktop_source(self):
        repo, _ = self.desktop([])
        (repo / 'src/link.cpp').symlink_to('app/RecordingService.cpp')
        with self.assertRaisesRegex(ValueError, 'unsafe desktop fixture'):
            contracts.fixtures(repo, self.commit(repo), self.root)

    def test_fixture_never_follows_a_dangling_link_or_linked_directory(self):
        repo, pin = self.desktop([])
        target = self.folder / 'outside'
        (self.root / 'flake.nix').symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            contracts.fixtures(repo, pin, self.root)
        self.assertFalse(target.exists())
        other = self.folder / 'other'
        other.mkdir()
        target.mkdir()
        (other / 'src').symlink_to(target)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            contracts.fixtures(repo, pin, other)
        self.assertEqual(list(target.iterdir()), [])

    def test_parent_pass_does_not_clear_subtest_skip_or_teardown_failure(self):
        cases = contracts.Cases()

        def report(outcome, when='call'):
            cases.pytest_runtest_logreport(SimpleNamespace(
                nodeid='parent', when=when, outcome=outcome,
                skipped=outcome == 'skipped', failed=outcome == 'failed'))

        report('skipped')
        report('passed')
        self.assertEqual(cases.results, {'parent': 'skipped'})
        report('failed', 'teardown')
        report('skipped')
        report('passed')
        self.assertEqual(cases.results, {'parent': 'failed'})

    def child_runner(self):
        (self.root / 'tests').mkdir()
        for name in ('contracts.py', 'tests/__init__.py'):
            (self.root / name).write_bytes((contracts.ROOT / name).read_bytes())

    def test_child_ignores_caller_git_python_and_lab_settings(self):
        self.child_runner()
        names = ('GIT_DIR', 'GIT_INDEX_FILE', 'GIT_WORK_TREE', 'PUTGD_MAP_SUITE_BASE', 'PUTGD_LAB_SESSION',
                 'PYTHONSAFEPATH', 'PYTHONSTARTUP', 'PYTHONPATH', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS')
        (self.root / 'test_env.py').write_text(
            f'import os\ndef test_child():\n    assert not set({names!r}).intersection(os.environ)\n')
        with patch.dict(os.environ, dict.fromkeys(names, '1')):
            result = contracts.run(self.root, 'test_env.py', self.folder / 'reports', False)
        self.assertTrue(result['ok'])

    def test_missing_result_cannot_reuse_an_old_pass(self):
        (self.folder / 'test_old.json').write_text('{"old": "passed"}')
        with patch.object(contracts.subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
            result = contracts.run(self.root, 'test_old.py', self.folder, False)
        self.assertFalse(result['ok'])
        self.assertEqual(result['cases'], 0)

    def test_skips_and_collection_errors_do_not_pass_or_hide_the_next_suite(self):
        output = self.folder / 'reports'
        self.child_runner()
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

    def test_collection_rejects_missing_unpaired_or_wrong_lab_input(self):
        path = self.folder / 'lab.json'
        inventory = ['--lab-json', str(path)]
        pin = ['--lab-sha256', hashlib.sha256(b'{}').hexdigest()]

        def rejected(args):
            argv = ['contracts.py', '--collect-only', '--output', str(self.folder / 'reports'), *args]
            with patch.object(sys, 'argv', argv), self.assertRaises(SystemExit) as error:
                contracts.main()
            self.assertEqual(error.exception.code, 2)

        rejected(inventory)
        rejected(pin)
        rejected(inventory + pin)
        path.write_bytes(b'changed')
        rejected(inventory + pin)

    def invoke(self, label, counts, *args, expected_lab=None):
        output = self.folder / label
        argv = ['contracts.py', '--output', str(output), *args]

        def run(root, suite, output, collect):
            staged = root.parent / 'lab/lab.json'
            if expected_lab is None:
                self.assertFalse(staged.exists())
            else:
                self.assertEqual(staged.read_bytes(), expected_lab)
                self.assertEqual(staged.stat().st_mode & 0o777, 0o400)
            return dict(suite=suite, cases=counts[suite], ok=True)

        with (patch.object(sys, 'argv', argv), patch.object(contracts, 'ROOT', self.root),
              patch.object(contracts, 'snapshot', return_value='fixture'),
              patch.object(contracts, 'suites', return_value=list(counts)),
              patch.object(contracts, 'run', side_effect=run)):
            code = contracts.main()
        return code, json.loads((output / 'summary.json').read_text())

    def test_collection_needs_no_inputs_but_execution_requires_both_pins(self):
        counts = {f'test_{i}.py': 10 for i in range(7)}
        counts.update({f'tests/desktop/test_{i}.py': 27 for i in range(108)})
        lab = self.folder / 'lab/lab.json'
        lab.parent.mkdir()
        lab.write_bytes(b'{}')
        code, report = self.invoke('inventory', counts, '--collect-only')
        self.assertEqual(code, 0)
        self.assertNotIn('labSha256', report)
        code, report = self.invoke('missing', counts)
        self.assertEqual(code, 1)
        self.assertEqual(report['gaps'], ['no pinned desktop source for product assertions', 'no pinned lab inventory'])
        repo, pin = self.desktop([])
        digest = hashlib.sha256(b'{}').hexdigest()
        code, report = self.invoke('complete', counts, '--desktop', str(repo), '--desktop-commit', pin,
                                   '--lab-json', str(lab), '--lab-sha256', digest, expected_lab=b'{}')
        self.assertEqual(code, 0)
        self.assertEqual(report['labSha256'], digest)

    def test_collection_fails_on_missing_files_or_too_few_cases(self):
        counts = {f'test_{i}.py': 12 for i in range(6)}
        counts.update({f'tests/desktop/test_{i}.py': 26 for i in range(108)})
        code, report = self.invoke('short', counts, '--collect-only')
        self.assertEqual(code, 1)
        self.assertEqual(report['gaps'], ['root found 6 suites, expected at least 7',
                                          'desktop collected 2808, expected at least 2850'])
