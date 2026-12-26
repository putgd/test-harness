"""Plan disposable desktops without starting a display or a check."""
import json
import unittest
from unittest.mock import patch

import suite_plan
from tools.lab.surface_driver import profiles
from tools.lab.surface_map import automated, surface_map


# Lab key, checks ID, matrix package, compositor witness, file manager.
IMAGES = (
    ('gnome', 'fedora45-gnome-wayland', 'fedora45', 'gnome-lab-witness', 'nautilus'),
    ('kde', 'fedora45-kde-wayland', 'fedora45', 'kwin-script', 'dolphin'),
    ('neon-unstable', 'neon-unstable-kde-wayland', 'appimage', 'kwin-script', 'dolphin'),
    ('budgie44', 'fedora44-budgie-wayland', 'fedora44', 'toplevel-pixels', 'dolphin'),
    ('budgie-ubuntu', 'ubuntu-budgie-wayland', 'ubuntu26.04', 'toplevel-pixels', 'nemo'),
    ('budgie-x11', 'ubuntu-budgie-x11', 'ubuntu24.04', None, 'nemo'),
    ('nixos-plasma', 'nixos-kde-wayland', 'appimage', 'kwin-script', 'dolphin'),
)


class ContainerProfiles(unittest.TestCase):
    @unittest.skipUnless(suite_plan.LAB.exists(), 'needs the sibling lab inventory')
    def test_lab_registration_keeps_distinct_images(self):
        lab = json.loads(suite_plan.LAB.read_text())
        rows = suite_plan.desktops()
        self.assertEqual(len(rows), sum(bool(d.get('checks')) for d in lab['desktops'].values()))
        for key, desktop, package, *_ in IMAGES:
            with self.subTest(key):
                self.assertEqual(rows[desktop]['desktop'], key)
                self.assertEqual(rows[desktop]['nightly'] or rows[desktop]['package'], package)

    def test_container_settings_and_plan(self):
        # Discover profiles from this repo even when the controller is pinned separately.
        with patch.object(suite_plan, 'LAB', suite_plan.ROOT / 'absent-lab.json'):
            for key, desktop, _, witness, manager in IMAGES:
                with self.subTest(key):
                    profile = profiles.load_profile(desktop)
                    self.assertEqual(profile['desktop'], desktop)
                    self.assertEqual(profile['session'], 'wayland' if witness else 'x11')
                    self.assertEqual(profile.get('compositor', {}).get('kind'), witness)
                    self.assertEqual(profile['focus']['backend'], 'compositor-witness' if witness else 'ewmh')
                    self.assertEqual(profile['file_manager']['process'], manager)
                    self.assertEqual(profile['browser'], {'command': ['firefox']})
                    self.assertNotIn('mcp_python', profile)
                    self.assertIn('settings', profile['catalog_windows'])
                    self.assertTrue(suite_plan.plan(desktop, 'pr', '1'))
                    self.assertEqual('text.x11_hotkey' in suite_plan._pool(desktop), not witness)

    def test_budgie_does_not_mix_display_protocols(self):
        x11 = profiles.load_profile('ubuntu-budgie-x11')
        self.assertNotIn('labwc', json.dumps(x11))
        self.assertEqual(x11['tray']['shortcut_channel'], 'x11')
        for desktop in ('ubuntu-budgie-wayland', 'fedora44-budgie-wayland'):
            profile = profiles.load_profile(desktop)
            self.assertTrue(profile['compositor']['window_rules'])
            self.assertEqual(profile['tray']['shortcut_channel'], 'labwc-bridge')

    def test_map_accepts_these_ids_only_for_container_results(self):
        model = surface_map.load_model()
        for _, desktop, *_ in IMAGES:
            with self.subTest(desktop):
                for placement in ('physical', 'guest', 'container'):
                    errors = automated.unknown(dict(desktop=desktop, placement=placement), model, [])
                    self.assertEqual(bool(errors), placement != 'container')
