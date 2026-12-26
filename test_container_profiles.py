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


class BudgieBuffers(unittest.TestCase):
    """Synthetic Wayland requests, pictures and private sockets only."""

    def test_only_the_two_old_wayland_profiles_check_for_missing_capture(self):
        from types import SimpleNamespace
        from tools.lab.surface_driver import wayland_buffers as buffers
        with patch('tools.lab.record_run.session_environment', return_value=({'WAYLAND_DISPLAY': '/display'}, 'budgie-panel')), \
                patch.object(buffers, 'needs_buffers', return_value=True) as needs:
            for desktop in ('fedora44-budgie-wayland', 'ubuntu-budgie-wayland', 'fedora-budgie-wayland', 'ubuntu-budgie-x11'):
                target, profile, receipt = SimpleNamespace(root='/private'), profiles.load_profile(desktop), {}
                buffers.configure(target, profile, receipt)
                old = desktop in ('fedora44-budgie-wayland', 'ubuntu-budgie-wayland')
                self.assertEqual('window_pixels' in receipt, old)
                self.assertEqual(hasattr(target, 'buffer_witness'), old)
                self.assertEqual(profile.get('compositor', {}).get('qt_buffers', False), old)
            self.assertEqual(needs.call_count, 2)
            needs.return_value = False
            profile = profiles.load_profile('fedora44-budgie-wayland')
            buffers.configure(SimpleNamespace(root='/private'), profile, {})
            self.assertNotIn('qt_buffers', profile['compositor'])

    def test_no_fallback_on_a_grim_failure(self):
        from tools.lab.surface_driver import wayland_buffers as buffers, probe
        with patch.object(buffers, 'Client') as client:
            globals_ = client.return_value.globals = {'ext_foreign_toplevel_list_v1': (2, 1)}
            self.assertTrue(buffers.needs_buffers('/display'))
            globals_['ext_foreign_toplevel_image_capture_source_manager_v1'] = (3, 1)
            self.assertFalse(buffers.needs_buffers('/display'))
        with patch.object(probe, 'grim', side_effect=RuntimeError('capture failed')) as grim:
            with self.assertRaisesRegex(RuntimeError, 'capture failed'):
                probe.window_pixels({}, 'one', 7, (80, 50))
            grim.assert_called_once_with('one')

    @staticmethod
    def requests():
        from tools.lab.wayland_toplevels import message, encode_string
        from struct import pack
        def bind(name, obj):
            return message(2, 0, pack('<I', obj) + encode_string(name) + pack('<II', 1, obj))
        return b''.join((
            message(1, 1, pack('<I', 2)), bind('wl_compositor', 3), bind('xdg_wm_base', 4), bind('wl_shm', 5),
            message(3, 0, pack('<I', 6)), message(4, 2, pack('<II', 7, 6)), message(7, 1, pack('<I', 8)),
            message(8, 2, encode_string('put.gd')), message(8, 3, encode_string('putgd-ui')),
            message(5, 0, pack('<II', 9, 80 * 50 * 4)), message(9, 0, pack('<6I', 10, 0, 80, 50, 320, 1)),
            message(9, 1), message(6, 1, pack('<3I', 10, 0, 0))))

    @staticmethod
    def image():
        import fcntl
        fd = os.memfd_create('wayland-shm', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        return os.fdopen(fd, 'w+b', buffering=0)

    def test_only_the_committed_buffer_of_this_live_toplevel_counts(self):
        from tools.lab.wayland_toplevels import message
        from tools.lab.surface_driver.wayland_buffers import Submissions
        stream, requests = Submissions(), self.requests()
        with self.image() as image:
            image.write(b'x' * 16000)
            stream.feed(requests[:11], [image.fileno()])
            stream.feed(requests[11:], [])
            self.assertEqual(list(stream.frames('put.gd')), [None])
            stream.feed(message(6, 6), [])
            image.seek(0)
            image.write(b'y' * 16000)  # after release, the next paint is not yet committed
            self.assertEqual(list(stream.frames('put.gd')), [(80, 50, b'x' * 16000)])
            self.assertEqual(list(stream.frames('other')), [])
            stream.feed(message(6, 1, bytes(12)) + message(6, 6), [])
            self.assertEqual(list(stream.frames('put.gd')), [None])
            stream.feed(message(8, 0), [])
            self.assertEqual(list(stream.frames('put.gd')), [])
            stream.feed(message(10, 0), [])

    def test_no_old_pixels_after_an_unsupported_commit(self):
        from struct import pack
        from tools.lab.wayland_toplevels import message
        from tools.lab.surface_driver.wayland_buffers import Submissions
        for request in (message(6, 7, pack('<I', 1)), message(6, 8, pack('<I', 2)),
                        message(6, 1, pack('<3I', 90, 0, 0))):
            stream = Submissions()
            with self.image() as image:
                image.write(b'x' * 16000)
                stream.feed(self.requests() + message(6, 6), [image.fileno()])
                self.assertIsNotNone(next(stream.frames('put.gd')))
                stream.feed(request + message(6, 6), [])
                self.assertEqual(list(stream.frames('put.gd')), [None])
        with os.fdopen(os.memfd_create('wayland-shm'), 'w+b', buffering=0) as unsealed:
            unsealed.write(b'x' * 16000)
            stream = Submissions()
            stream.feed(self.requests() + message(6, 6), [unsealed.fileno()])
            self.assertEqual(list(stream.frames('put.gd')), [None])

    def test_no_placement_before_a_matching_commit(self):
        from tools.lab.surface_driver import probe
        listed = [dict(id='one', wm_class='putgd-ui', title='put.gd', minimized=False)]
        error = probe.BufferNotReady('not yet painted')
        with patch.object(probe, 'compositor_windows', return_value={'windows': listed}), \
                patch.object(probe, 'app_id_names', return_value=True), patch.object(probe, 'grim') as screen, \
                patch.object(probe, 'window_pixels', side_effect=error), patch.object(probe.time, 'sleep'), \
                patch.object(probe.time, 'monotonic', side_effect=[0, 1, 3]):
            placement = probe.WaylandPlacement(dict(kind='toplevel-pixels', qt_buffers=True))
            with self.assertRaisesRegex(probe.BufferNotReady, 'not yet painted'):
                placement.toplevel(7, 'put.gd', [0, 0, 80, 50])
            screen.assert_not_called()

    def test_private_client_to_native_placement_and_fresh_point_check(self):
        import random
        import socket
        from tools.lab.surface_driver import wayland_buffers as buffers
        from tools.lab.wayland_toplevels import message
        with tempfile.TemporaryDirectory() as runtime, socket.socket(socket.AF_UNIX) as desktop, \
                socket.socket(socket.AF_UNIX) as app, patch.dict(os.environ, XDG_RUNTIME_DIR=runtime), \
                patch.object(Path, 'readlink', return_value=Path('/usr/bin/putgd-ui')), \
                self.image() as image:
            desktop.bind(runtime + '/desktop')
            desktop.listen()
            desktop.settimeout(3)
            app.settimeout(3)
            witness = buffers.Witness(runtime + '/desktop', runtime)
            self.addCleanup(witness.close)
            witness.start()
            app.connect(witness.path)
            raw = random.Random(17).randbytes(16000)
            image.write(raw)
            data = self.requests() + message(6, 6)
            socket.send_fds(app, [data], [image.fileno()])
            with desktop.accept()[0] as peer:
                peer.settimeout(3)
                got, fds, _, _ = socket.recv_fds(peer, 65536, 1)
                with os.fdopen(fds[0], 'rb') as sent:
                    self.assertEqual(os.pread(sent.fileno(), 16000, 0), raw)
                self.assertEqual(got, data)
                peer.sendall(b'ack')
                self.assertEqual(app.recv(3), b'ack')
                self.check_placement(raw)
                app.sendall(message(10, 0))

    def check_placement(self, raw):
        from tools.lab.surface_driver import probe
        screen = bytearray(320 * 200 * 3)
        for i in range(80 * 50):
            at = ((47 + i // 80) * 320 + 113 + i % 80) * 3
            screen[at:at+3] = raw[4*i:4*i+3][::-1]
        listed = [dict(id='one', wm_class='putgd-ui', title='put.gd', minimized=False, focus=True)]
        kind = dict(kind='toplevel-pixels', qt_buffers=True)
        pid = os.getpid()
        target = dict(pid=pid, window_id='one', width=80, height=50, x=113, y=47)
        with patch.object(probe, 'toplevel_pixel_windows', return_value={'windows': listed}), \
                patch.object(probe, 'owned', return_value=True) as owned, \
                patch.object(probe, 'executable', return_value=['putgd-ui']), \
                patch.object(probe, 'grim', side_effect=lambda: (320, 200, bytes(screen))):
            place = probe.WaylandPlacement(kind).toplevel(pid, 'put.gd', [0, 0, 80, 50])
            self.assertEqual(place['frame'], [113, 47, 80, 50])
            pick = probe.toplevel_pixels_foreground
            self.assertTrue(pick(kind, target, (150, 70), attempts=1)['ok'])
            self.assertFalse(pick(kind, dict(target, x=112), (150, 70), attempts=1)['ok'])
            screen[(70 * 320 + 150) * 3] ^= 1
            self.assertFalse(pick(kind, target, (150, 70), attempts=1)['ok'])
            with self.assertRaisesRegex(RuntimeError, 'title changed'):
                probe.window_pixels(kind, 'one', pid, (80, 50), 'Other')
            with self.assertRaisesRegex(RuntimeError, 'accessible size'):
                probe.window_pixels(kind, 'one', pid, (79, 50))
            with self.assertRaisesRegex(RuntimeError, 'no unique committed'):
                probe.window_pixels(kind, 'one', pid + 1, (80, 50))
            listed.append(dict(listed[0], id='duplicate'))
            with self.assertRaisesRegex(RuntimeError, 'no unique Qt'):
                probe.window_pixels(kind, 'one', pid, (80, 50))
            owned.return_value = False
            with self.assertRaisesRegex(RuntimeError, 'not the private'):
                probe.window_pixels(kind, 'one', pid, (80, 50))
