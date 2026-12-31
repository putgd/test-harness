import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools.lab.surface_driver.recipes import shell_extras

BOX = {'x': 272, 'y': 87, 'width': 1440, 'height': 880}


class TheWheelOverTheDetails(unittest.TestCase):
    def point(self, y):
        """Where the wheel turns when "Technical details" is at height Y, and nothing has been opened yet."""
        rows = {'Technical details': [{'rect': [520, y, 140, 30]}]}
        with patch.object(shell_extras, '_error_detail_nodes', side_effect=lambda ctx, label: rows.get(label, [])):
            return shell_extras._details_wheel_point(SimpleNamespace(profile={'session': 'x11'}), BOX)

    def test_a_button_in_sight_is_where_the_wheel_turns(self):
        self.assertEqual(self.point(700), (590, 715))

    def test_a_button_below_the_window_is_not(self):
        # Ubuntu's GNOME on X11 told the place of the button far below the window, and the wheel was refused over the desktop.
        x, y = self.point(1010)
        self.assertTrue(BOX['x'] < x < BOX['x'] + BOX['width'] and BOX['y'] + BOX['height'] // 2 < y < BOX['y'] + BOX['height'] - 16, (x, y))


if __name__ == '__main__':
    unittest.main()
