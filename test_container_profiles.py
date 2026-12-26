"""Plan disposable desktops without starting a display or a check."""
import inspect
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import suite_plan
from tools.lab import nightly_desktop_guest as guest
from tools.lab.surface_driver import profiles
from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.recipes import events, monitors, settings_effects, tray_rows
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

    def test_budgie_clipboard_and_gtk_portal_follow_the_session(self):
        for desktop in ('ubuntu-budgie-x11', 'ubuntu-budgie-wayland', 'fedora-budgie-wayland', 'fedora44-budgie-wayland'):
            with self.subTest(desktop):
                profile = profiles.load_profile(desktop)
                x11 = desktop.endswith('-x11')
                writer = 'xclip -selection clipboard' if x11 else 'wl-copy --type text/plain'
                with self.subTest('clipboard'):
                    self.assertEqual(profile['settings']['clipboard_write_command'], writer)
                portal = profile['dialogs']['backends']['portal']
                self.assertEqual(portal['chooser'], 'gtk')
                self.assertIs(portal.get('geometry_accessible', True), not x11)

    def test_ubuntu_budgie_bottom_panel(self):
        # Both lab images use Budgie's default layout. The tray search sits inside the panel.
        for desktop in ('ubuntu-budgie-x11', 'ubuntu-budgie-wayland'):
            with self.subTest(desktop):
                profile = profiles.load_profile(desktop)
                self.assertEqual(profile['tray']['pixels'], {'edge': 'bottom', 'thickness': 35})
                for area in ('shell_areas', 'window_list_panels'):
                    self.assertEqual(profile['evidence'][area], [{'anchor': 'bottom', 'height': 36}])

    def test_nixos_plasma_uses_kde_colours(self):
        desktop = 'nixos-kde-wayland'
        ctx = Context()
        ctx.desktop, ctx.environment, ctx.profile = desktop, {'desktop': desktop}, profiles.load_profile(desktop)
        ctx.placement, ctx.shell = 'native', Mock()
        # Stop before opening any windows or changing a theme.
        ctx.clear_screen = Mock(side_effect=StopIteration)
        with self.assertRaises(StopIteration):
            settings_effects.themes(ctx)
        self.assertIn('kdeglobals', ctx.shell.call_args.args[0])
        ctx.placement = 'guest'
        with patch.object(events, '_plasma_colour_schemes', side_effect=StopIteration), self.assertRaises(StopIteration):
            events.panel_theme_changed(ctx)

    def test_nixos_plasma_does_not_require_hyprland_lockers_or_tooltips(self):
        for desktop, hyprland in (('nixos-kde-wayland', False), ('nixos-hyprland-wayland', True)):
            with self.subTest(desktop):
                ctx = Context()
                ctx.desktop, ctx.environment = desktop, {'desktop': desktop}
                ctx.shell = Mock(return_value={'returncode': 1})
                with self.subTest('locker'):
                    reason = 'no screen locker' if hyprland else 'did not lock'
                    with self.assertRaisesRegex(RecipeBlocked, reason):
                        monitors._no_lock(ctx, monitors.LOCK['hyprland' if hyprland else 'kde'])
                    self.assertEqual(ctx.shell.called, hyprland)
                with patch.object(tray_rows.tray, '_frame'), self.assertRaises(RecipeFailed if hyprland else RecipeBlocked):
                    tray_rows._Tooltip.nothing(Mock(ctx=ctx))

    def test_budgie_restarts_only_the_running_bridge(self):
        rules = profiles.load_profile('fedora44-budgie-wayland')['compositor']['window_rules']
        script = (guest.LABWC_RULES.replace('MERGE', inspect.getsource(guest.merge_labwc_rules))
                  .replace('RULES_JSON', repr(json.dumps(rules))))
        body = '\n'.join(script.splitlines()[1:-1])
        with tempfile.TemporaryDirectory() as folder, patch('os.pidfd_open', side_effect=ProcessLookupError) as stop, \
                patch('subprocess.Popen') as start, patch('time.sleep'), patch('builtins.print'):
            root = Path(folder)
            body = body.replace('/proc', folder)

            def process(pid, *args):
                path = root / str(pid)
                path.mkdir(exist_ok=True)
                (path / 'cmdline').write_bytes(('\0'.join(args) + '\0').encode())
                (path / 'environ').write_bytes(b'')

            rc = root / 'rc.xml'
            process(1, 'labwc', '--config-dir', folder)

            def restart(command, **kwargs):
                (root / '2/cmdline').write_bytes(b'')
                process(3, *command)
                os.utime(rc, (1, 1))  # simulate the bridge writing the merged file
                return start.return_value

            start.side_effect = restart
            start.return_value.pid = 3
            start.return_value.poll.return_value = None
            for name in ('labwc_bridge.py', 'labwc-bridge'):
                bridge = '/usr/libexec/budgie-desktop/' + name
                rc.write_text('<labwc_config/>')
                process(2, 'python3', bridge)
                process(3, 'python3', '/tmp/' + name)
                process(4, 'cat', bridge)
                process(5, 'python3', bridge, '--help')
                exec(body, {})
                stop.assert_called_once_with(2)
                stop.reset_mock()
                self.assertEqual(start.call_args.args[0], ['/usr/bin/python3', bridge])
            process(2, 'python3', '/usr/libexec/budgie-desktop/labwc_bridge.py')
            with self.assertRaisesRegex(AssertionError, 'bridge is not running exactly once'):
                exec(body, {})
            stop.assert_not_called()
            self.assertEqual(start.call_count, 2)

    def test_map_accepts_these_ids_only_for_container_results(self):
        model = surface_map.load_model()
        for _, desktop, *_ in IMAGES:
            with self.subTest(desktop):
                for placement in ('physical', 'guest', 'container'):
                    errors = automated.unknown(dict(desktop=desktop, placement=placement), model, [])
                    self.assertEqual(bool(errors), placement != 'container')
