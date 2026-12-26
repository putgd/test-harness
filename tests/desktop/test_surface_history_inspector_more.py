"""Run the History byte check and its control offline, with only python3 on the desktop's PATH."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: E402,F401
from tests.desktop.test_surface_in_turn import Context
from tools.lab.map_suite import proof
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.receipts import Evidence
from tools.lab.surface_driver.recipes import history, history_copy_delete, settings_input


class InspectorMore(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.bin / 'python3').symlink_to(sys.executable)
        out = self.root / 'out'
        out.mkdir()
        self.original = out / "a 'quote' $(>injected)\nSCRIPT\n.png"
        self.original.write_bytes(b'\x89PNG\x00\xff' + b'x' * 70000)
        self.copy = out / 'my copy.png'
        self.ctx = Context(self.root / 'run', False, names=('history.inspector-more',))
        self.ctx.evidence = Evidence(self.ctx.out)
        self.ctx.shell = self.shell

    def shell(self, script, timeout):
        result = subprocess.run(['/bin/sh', '-s'], input=script, text=True, capture_output=True,
                                env={'PATH': str(self.bin)}, cwd=self.root, timeout=timeout)
        self.assertEqual(result.stderr, '')
        self.assertFalse((self.root / 'injected').exists())
        self.assertNotIn(str(self.root), result.stdout)
        return dict(returncode=result.returncode, stdout=result.stdout)

    def compare(self):
        return history._compare_saved_copy(self.ctx, str(self.original), str(self.copy))

    def test_identical_metadata_cannot_hide_a_changed_last_byte(self):
        data = self.original.read_bytes()
        for content, expected in ((data, 'same'), (data[:-1] + b'y', 'different'), (data[:-1], 'different')):
            with self.subTest(expected=expected):
                self.copy.write_bytes(content)
                stamp = self.original.stat().st_mtime_ns
                os.utime(self.copy, ns=(stamp, stamp))
                self.assertEqual(self.compare(), expected)

    def test_missing_and_unreadable_files_are_distinct_from_different_bytes(self):
        self.assertEqual(self.compare(), 'copy missing')
        self.copy.mkdir()
        self.assertEqual(self.compare(), 'copy unreadable')
        self.original.unlink()
        self.assertEqual(self.compare(), 'original missing')
        self.original.symlink_to(self.bin / 'python3')
        self.assertEqual(self.compare(), 'original unreadable')

    def inspector(self, *, red=False, content=None):
        ctx = self.ctx
        ctx.red = red
        ctx._fixture_manager = SimpleNamespace(scope=SimpleNamespace(root=str(self.root)))
        ctx.call = Mock(return_value={'local': {'path': str(self.original)}})
        ctx.click, ctx.focus = Mock(), Mock()
        ctx.wait = lambda ready, what, **kw: ctx.expect(ready(), what)

        def key(name):
            if name == 'Return' and content is not None:
                self.copy.write_bytes(content)
        ctx.keys = key
        with (patch.object(history, '_row', return_value={'id': 'one'}), patch.object(history, '_frame'),
              patch.object(history, '_wait_window'), patch.object(settings_input, 'enter_text'),
              patch.object(history, '_state', return_value={'savedPath': str(self.copy)}),
              patch.object(history_copy_delete, '_copy_image', side_effect=lambda *_: setattr(ctx, 'copied', True)),
              patch.object(history_copy_delete, '_copied', lambda *_: 'same' if getattr(ctx, 'copied', False) else 'no picture')):
            history.inspector_more(ctx)

    def test_control_sees_no_copy_before_save_then_rechecks_both_actions(self):
        with self.assertRaisesRegex(RecipeFailed, '2 broken in turn, each one missed'):
            self.inspector(red=True, content=self.original.read_bytes())
        found = json.loads((self.ctx.out / 'found.json').read_text())
        self.assertEqual([row['comparison'] for row in found if 'comparison' in row], ['copy missing', 'same'])
        self.assertEqual([step['shown_by'] for step in proof.read(self.ctx.out)['missed']],
                         ['Save a copy wrote the same bytes to the chosen file',
                          'after Copy image the clipboard holds the same pixels'])

    def test_success_reports_the_observation_that_passed(self):
        self.ctx.shell = Mock(side_effect=self.shell)
        self.inspector(content=self.original.read_bytes())
        self.ctx.shell.assert_called_once()
        self.assertTrue(self.ctx.found[0]['the chosen file has the bytes of the original'])
        self.assertEqual(len(proof.read(self.ctx.out)['shown']), 2)

    def test_saved_path_alone_cannot_prove_a_missing_copy(self):
        with self.assertRaisesRegex(RecipeFailed, 'Save a copy wrote the same bytes'):
            self.inspector()
        self.assertEqual(self.ctx.found[0]['comparison'], 'copy missing')

    def test_different_bytes_fail_the_save_assertion(self):
        with self.assertRaisesRegex(RecipeFailed, 'Save a copy wrote the same bytes'):
            self.inspector(content=b'other bytes')
        self.assertEqual(self.ctx.found[0]['comparison'], 'different')
        self.assertFalse(self.ctx.found[0]['the chosen file has the bytes of the original'])

    def test_broken_comparator_cannot_count_as_the_control(self):
        for code, output in ((127, 'same'), (0, 'unexpected output'), (0, 'original missing'), (0, 'copy unreadable')):
            with self.subTest(code=code, output=output):
                self.ctx.shell = Mock(return_value=dict(returncode=code, stdout=output))
                with self.assertRaises(RecipeBlocked):
                    self.inspector(red=True)
                self.assertEqual(proof.read(self.ctx.out)['missed'], [])
                self.assertNotIn('unexpected output', json.dumps(self.ctx.found))
