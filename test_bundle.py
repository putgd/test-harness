"""The desktop gets one exact committed tree with a verifiable source note."""
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from bundle import bundle, source


class Bundle(unittest.TestCase):
    def test_copy_proves_revision_and_detects_later_changes(self):
        commit = source.head(source.ROOT)
        self.assertTrue(commit)
        data = bundle(source.ROOT, commit)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                archive.extractall(root, filter='data')
            state = source.now(root)
            self.assertEqual((state['commit'], state['changed']), (commit, []))
            for name in ('tools/lab/mcp_client.py', 'tests/performance/text/score.py', 'src/strings/en/tray.toml'):
                path = root / name
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                self.assertEqual(source.now(root)['changed'], [name])
                path.write_bytes(original)
