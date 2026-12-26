"""The status beside Upload and the warning above it have to come from the same review frame."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: E402,F401
from tools.lab.surface_driver.api import RecipeBlocked  # noqa: E402
from tools.lab.surface_driver.recipes import upload_estimate as estimate  # noqa: E402


class ReviewFooter(unittest.TestCase):
    def read(self, window=('Review recording', '54 MB Catbox Upload'), status=('Discard | Not uploaded · ~26.54 MB',),
             above=(), button='Upload', rect=(1324, 856, 100, 32), scale=1, marks=False, title_y=12):
        def blocked(reason):
            raise RecipeBlocked(reason)

        def ocr(ctx, crop, layout):
            if layout == 11:
                return [dict(text=text, rect=[8, title_y + i * 80, 120, 14]) for i, text in enumerate(window)]
            # Only the left of the button row contains the status marker.
            if layout == 7:
                self.assertEqual(crop.getextrema(), (0, 255))
                self.assertLess(crop.width, 500 * scale)
                self.assertLess(crop.height, 80 * scale)
                return [dict(text=text) for text in status]
            self.assertEqual(layout, 6)
            self.assertGreaterEqual(crop.width, 1440 * scale)
            self.assertEqual(crop.getextrema()[0] == 0, marks)
            return [dict(text=text) for text in above]

        with tempfile.TemporaryDirectory() as folder:
            ctx = SimpleNamespace(out=Path(folder), frame=lambda *a, **kw: SimpleNamespace(path='review.png'),
                                  blocked=blocked, note=lambda text: None)
            image = Image.new('L', (1440 * scale, 900 * scale), 255)
            image.putpixel((140 * scale, 872 * scale), 0)
            if marks:
                image.putpixel((140 * scale, 818 * scale), 0)
            image.save(ctx.out / 'review.png')
            isolated = dict(text=button, rect=[v * scale for v in rect])
            with (patch.object(estimate.upload_limit, '_button', return_value=isolated),
                  patch.object(estimate.tray, '_ocr', ocr)):
                return estimate.nothing_said(estimate._read(ctx, 'one', 'far-below'))

    def test_sparse_window_read_missed_the_status(self):
        for scale in (1, 2):
            with self.subTest(scale=scale):
                ok, words = self.read(scale=scale)
                self.assertTrue(ok)
                self.assertIn('Not uploaded', words)
                self.assertIn('54 MB Catbox Upload', words)

    def test_a_stray_status_in_the_window_cannot_replace_the_footer(self):
        for status in ((), ('Uploaded',), ('Not uploaded twice Not uploaded',), ('Not uploaded', 'Not uploaded')):
            with self.subTest(status=status), self.assertRaises(RecipeBlocked):
                self.read(window=('Review recording', 'Not uploaded'), status=status)

    def test_title_and_button_are_independent(self):
        for change in (dict(window=()), dict(title_y=400), dict(window=('Review recording Review recording',)),
                       dict(button=''), dict(button='Uploaded'), dict(button='Upload Upload'),
                       dict(rect=(1324, 400, 100, 32)), dict(rect=(1324, 880, 100, 32)), dict(rect=(0, 856, 100, 32))):
            with self.subTest(change=change), self.assertRaises(RecipeBlocked):
                self.read(**change)

    def test_each_warning_fragment_vetoes_either_read(self):
        for phrase in ('This clip', 'may be about', 'accepts files'):
            with self.subTest(phrase=phrase):
                self.assertFalse(self.read(window=('Review recording', phrase))[0])
                self.assertFalse(self.read(above=(phrase,), marks=True)[0])

    def test_unreadable_marks_cannot_count_as_a_deliberate_miss(self):
        with self.assertRaises(RecipeBlocked):
            self.read(marks=True)
