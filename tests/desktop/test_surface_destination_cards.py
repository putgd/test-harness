"""When the SFTP check waits before it presses Test upload. No desktop, no put.gd."""
import fnmatch
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.lab.surface_driver.recipes import destination_cards

BUTTON = {'name': 'Test upload and link', 'role': 'push button', 'rect': [1129, 921, 103, 36]}
WORDS = 'Host key ED25519 SHA256:abc trusted. Test again to finish checking the destination.'
CROSS = {'name': 'Dismiss notice', 'role': 'push button', 'rect': [1152, 923, 24, 24]}


class OverTestUpload(unittest.TestCase):
    def covered(self, *rows):
        def accessible(query):
            return [row for row in rows if fnmatch.fnmatchcase(row['name'], query['name']) and query.get('role', row['role']) == row['role']]
        return destination_cards._over_test_upload(SimpleNamespace(accessible=accessible), 'Host key * trusted.*')

    def message(self, *rect):
        return {'name': WORDS, 'role': 'label', 'rect': list(rect)}

    def test_a_message_that_floats_over_the_button_covers_it(self):
        self.assertTrue(self.covered(BUTTON, CROSS, self.message(743, 920, 397, 55)))      # Mint, 2026-12-30
        self.assertTrue(self.covered(BUTTON, CROSS, self.message(700, 920, 397, 55)))      # only its cross does
        self.assertTrue(self.covered(CROSS, self.message(743, 920, 397, 55)))              # the button is still out of sight

    def test_a_message_beside_the_button_or_somewhere_else_covers_nothing(self):
        self.assertFalse(self.covered(BUTTON, self.message(384, 920, 745, 36)))            # in the button's own row, up to its edge
        self.assertFalse(self.covered(BUTTON, dict(CROSS, rect=[1500, 60, 24, 24]), self.message(384, 965, 745, 20)))
        self.assertFalse(self.covered(BUTTON))
        self.assertFalse(self.covered(self.message(384, 920, 745, 36)))


if __name__ == '__main__':
    unittest.main()
