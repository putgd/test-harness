"""Small synthetic traces for the private scrolling replay comparison."""
from io import BytesIO
import unittest

from tools.lab.scroll_compare import compare


class ScrollCompare(unittest.TestCase):
    def test_differences(self):
        frame = b"frame\tposition=-1\ntotals\tmismatched=0\n"
        image = b"image\twidth=2\ttop=-1\tbottom=1\n" + bytes(16)
        finish = b"complete\twrites=0\tdigest=abc\n"
        session = b"session\tend=7/NoFrames\n"
        for before, after, field in (
            (frame + image, frame + image[:-1] + b"x", "pixel x=1 y=0"),
            (frame + image, frame.replace(b"=0", b"=1") + image, "mismatched"),
            (session, b"session\tend=6/Discarded\n", "changed end"),
            (frame, frame.replace(b"-1", b"-2"), "position"),
        ):
            with self.subTest(field=field):
                compare(BytesIO(before + finish), BytesIO(before + finish))
                with self.assertRaisesRegex(ValueError, field):
                    compare(BytesIO(before + finish), BytesIO(after + finish))

    def test_incomplete_pair(self):
        for trace in (b"", b"frame\n", b"frame\nimage\twidth=2\ttop=0\tbottom=1\nshort",
                      b"complete\twrites=0\n", b"session\ncomplete\twrites=0\nextra"):
            with self.assertRaises(ValueError):
                compare(BytesIO(trace), BytesIO(trace))
