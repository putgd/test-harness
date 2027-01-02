"""Plan disposable desktops without starting a display or a check."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import suite_plan
from tools.lab import nightly_desktop_guest as guest
from tools.lab.surface_driver import profiles
from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.recipes import events, monitors, settings_effects, tray_rows
from tools.lab.surface_map import automated, surface_map


# Lab key, checks ID, matrix package, compositor witness, file manager.
IMAGES = (
    ('kubuntu2610', 'kubuntu2610-kde-wayland', 'ubuntu26.04', 'kwin-script', 'dolphin'),
    ('ubuntu2610', 'ubuntu2610-gnome-wayland', 'ubuntu26.04', 'gnome-lab-witness', 'nautilus'),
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
        self.assertEqual(len(rows), len({d['checks'] for d in lab['desktops'].values() if d.get('checks')}))
        for key, desktop, package, *_ in IMAGES:
            # Full contracts use a pinned lab inventory that predates the 26.10 rollout.
            if key in {"ubuntu2610", "kubuntu2610"} and key not in lab["desktops"]:
                continue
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
        script = guest.labwc_rules_script(rules)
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
            with self.assertRaises(SystemExit) as done:     # the next check of the same job finds the rules in place
                exec(body, {})
            self.assertFalse(done.exception.code)
            stop.assert_not_called()
            self.assertEqual(start.call_count, 2)
            process(2, 'python3', '/usr/libexec/budgie-desktop/labwc_bridge.py')
            with self.assertRaisesRegex(AssertionError, 'bridge is not running exactly once'):
                exec(body, {})
            stop.assert_not_called()
            self.assertEqual(start.call_count, 2)

    def test_only_a_labwc_that_captures_its_windows_needs_the_places(self):
        from tools.lab.surface_driver import labwc_rules
        target = Mock()
        target.session.return_value = json.dumps(dict(rules=[1, 2], heldAfterBridgeWrite=True))
        profile = profiles.load_profile('fedora-budgie-wayland')
        own = list(profile['compositor']['window_rules'])
        labwc_rules.prepare(target, profile, report := {})
        self.assertEqual(profile['compositor']['window_rules'], own + labwc_rules.LABWC_RULES)
        self.assertEqual(report, {'window_rules': {'count': 2, 'held': True}})
        self.assertEqual(target.session.call_args.args[0], guest.labwc_rules_script(profile['compositor']['window_rules']))
        target.reset_mock()
        older = profiles.load_profile('fedora44-budgie-wayland')
        older['compositor']['qt_buffers'] = True
        for other in (older, profiles.load_profile('ubuntu-budgie-x11'), profiles.load_profile('ubuntu-gnome-wayland')):
            before = json.dumps(other)
            labwc_rules.prepare(target, other, report := {})
            self.assertEqual((json.dumps(other), report), (before, {}))
        target.session.assert_not_called()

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
    def requests(app_id='putgd-ui', title='put.gd', pool=16000, buffer=(0, 80, 50, 320, 1)):
        from tools.lab.wayland_toplevels import message, encode_string
        from struct import pack
        def bind(name, obj):
            return message(2, 0, pack('<I', obj) + encode_string(name) + pack('<II', 1, obj))
        return b''.join((
            message(1, 1, pack('<I', 2)), bind('wl_compositor', 3), bind('xdg_wm_base', 4), bind('wl_shm', 5),
            message(3, 0, pack('<I', 6)), message(4, 2, pack('<II', 7, 6)), message(7, 1, pack('<I', 8)),
            message(8, 2, encode_string(title)), message(8, 3, encode_string(app_id)),
            message(5, 0, pack('<II', 9, pool)), message(9, 0, pack('<6I', 10, *buffer)),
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

    def test_filled_rows_and_pages_are_no_part_of_the_picture(self):
        """Qt on Fedora 44 fills each row up to 256 bytes and the whole buffer up to a memory page."""
        from tools.lab.wayland_toplevels import message
        from tools.lab.surface_driver.wayland_buffers import Submissions
        def shown(pool, stride, offset=0):
            stream = Submissions()
            with self.image() as image:
                image.write((b'x' * 320 + b'-' * (stride - 320)) * 50 + b'-' * (pool - stride * 50))
                stream.feed(self.requests(pool=pool, buffer=(offset, 80, 50, stride, 1)) + message(6, 6), [image.fileno()])
                return next(stream.frames('put.gd'))
        for pool, stride in ((16000, 320), (16384, 320), (25600, 512), (28672, 512)):
            with self.subTest(pool=pool, stride=stride):
                self.assertEqual(shown(pool, stride), (80, 50, b'x' * 16000))
        # Room for something else beside the picture: which part is shown is not known.
        for wrong in ((20480, 320), (16100, 320), (32768, 512), (28800, 576), (16384, 320, 64)):
            with self.subTest(wrong=wrong):
                self.assertIsNone(shown(*wrong))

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

    def test_committed_pixels_cannot_move_between_helpers_or_titles(self):
        from tools.lab.wayland_toplevels import encode_string, message
        from tools.lab.surface_driver.wayland_buffers import Submissions
        with self.image() as image:
            image.write(b'x' * 16000)
            for helper, other in (('putgd-record', 'putgd-ui'), ('putgd-ui', 'putgd-record')):
                stream = Submissions(helper)
                stream.feed(self.requests(other) + message(6, 6), [image.fileno()])
                self.assertEqual(list(stream.frames('put.gd')), [])
                stream.feed(message(8, 3, encode_string(helper)), [])
                self.assertEqual(list(stream.frames('put.gd')), [None])
                for op, changed, original in ((3, other, helper), (2, 'Other title', 'put.gd')):
                    stream = Submissions(helper)
                    stream.feed(self.requests(helper) + message(6, 6), [image.fileno()])
                    self.assertIsNotNone(next(stream.frames('put.gd')))
                    stream.feed(message(8, op, encode_string(changed)) + message(8, op, encode_string(original)), [])
                    self.assertEqual(list(stream.frames('put.gd')), [None])

    def test_no_recorder_by_name_alone_or_foreign_client_by_title(self):
        from tools.lab.surface_driver import probe
        pid = os.getpid()
        row = dict(id='one', wm_class='putgd-record', title='Review recording — put.gd', minimized=False)
        with patch.object(probe, 'toplevel_pixel_windows', return_value={'windows': [row]}), \
                patch.object(probe, 'owned', return_value=True), \
                patch.object(probe, 'executable', return_value=['putgd-record']) as names, \
                patch.dict(probe.VERIFIED_HELPER_SHA256, {'putgd-record': '0' * 64}, clear=True), \
                patch('socket.socket') as connect:
            with self.assertRaisesRegex(RuntimeError, 'installation receipt'):
                probe.window_pixels({'qt_buffers': True}, 'one', pid, (80, 50))
            for app_id in ('xdg-desktop-portal-gtk', 'putgd-proof-page', 'putgd-other'):
                row['wm_class'] = app_id
                names.return_value = [app_id]
                with self.assertRaisesRegex(RuntimeError, 'private Qt client'):
                    probe.window_pixels({'qt_buffers': True}, 'one', pid, (80, 50))
            connect.assert_not_called()

    def test_private_client_to_native_placement_and_fresh_point_check(self):
        self.check_client('putgd-ui', 'put.gd')

    def test_private_recorder_to_native_placement_and_fresh_point_check(self):
        self.check_client('putgd-record', 'Review recording — put.gd')

    def check_client(self, app_id, title):
        import random
        import socket
        from tools.lab.surface_driver import wayland_buffers as buffers
        from tools.lab.wayland_toplevels import message
        with tempfile.TemporaryDirectory() as runtime, socket.socket(socket.AF_UNIX) as desktop, \
                socket.socket(socket.AF_UNIX) as app, patch.dict(os.environ, XDG_RUNTIME_DIR=runtime), \
                patch.object(Path, 'readlink', return_value=Path('/usr/bin') / app_id), \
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
            data = self.requests(app_id, title) + message(6, 6)
            socket.send_fds(app, [data], [image.fileno()])
            with desktop.accept()[0] as peer:
                peer.settimeout(3)
                got, fds, _, _ = socket.recv_fds(peer, 65536, 1)
                with os.fdopen(fds[0], 'rb') as sent:
                    self.assertEqual(os.pread(sent.fileno(), 16000, 0), raw)
                self.assertEqual(got, data)
                peer.sendall(b'ack')
                self.assertEqual(app.recv(3), b'ack')
                self.check_placement(raw, app_id, title)
                app.sendall(message(10, 0))

    def check_placement(self, raw, app_id, title):
        from tools.lab.surface_driver import probe
        screen = bytearray(320 * 200 * 3)
        for i in range(80 * 50):
            at = ((47 + i // 80) * 320 + 113 + i % 80) * 3
            screen[at:at+3] = raw[4*i:4*i+3][::-1]
        listed = [dict(id='one', wm_class=app_id, title=title, minimized=False, focus=True)]
        kind = dict(kind='toplevel-pixels', qt_buffers=True)
        pid = os.getpid()
        target = dict(pid=pid, name=title, window_id='one', width=80, height=50, x=113, y=47)
        with patch.object(probe, 'toplevel_pixel_windows', return_value={'windows': listed}), \
                patch.object(probe, 'owned', return_value=True) as owned, \
                patch.object(probe, 'executable', return_value=[app_id]) as names, \
                patch.object(probe, 'verified_helper_process', return_value=True) as verify, \
                patch.object(probe, 'grim', side_effect=lambda: (320, 200, bytes(screen))):
            place = probe.WaylandPlacement(kind).toplevel(pid, title, [0, 0, 80, 50])
            self.assertEqual(place['frame'], [113, 47, 80, 50])
            if app_id == 'putgd-record':
                verify.assert_called_with(pid, ('putgd-record',))
            pick = probe.toplevel_pixels_foreground
            self.assertTrue(pick(kind, target, (150, 70), attempts=1)['ok'])
            for changed in (dict(title='Different'), dict(wm_class='other'), dict(minimized=True)):
                snapshots = [{'windows': listed}, {'windows': [dict(listed[0], **changed)]}]
                with patch.object(probe, 'toplevel_pixel_windows', side_effect=snapshots):
                    self.assertFalse(pick(kind, target, (150, 70), attempts=1)['ok'])
            self.assertFalse(pick(kind, dict(target, x=112), (150, 70), attempts=1)['ok'])
            screen[(70 * 320 + 150) * 3] ^= 1
            self.assertFalse(pick(kind, target, (150, 70), attempts=1)['ok'])
            with self.assertRaisesRegex(RuntimeError, 'title changed'):
                probe.window_pixels(kind, 'one', pid, (80, 50), 'Other')
            with self.assertRaisesRegex(RuntimeError, 'accessible size'):
                probe.window_pixels(kind, 'one', pid, (79, 50))
            with self.assertRaisesRegex(RuntimeError, 'no unique committed'):
                probe.window_pixels(kind, 'one', pid + 1, (80, 50))
            # Even if argv and the compositor both claim the other helper,
            # the relay has the real socket peer's executable.
            other = 'putgd-record' if app_id == 'putgd-ui' else 'putgd-ui'
            with patch.dict(listed[0], wm_class=other):
                names.return_value = [app_id, other]
                with self.assertRaisesRegex(probe.BufferNotReady, 'no unique committed'):
                    probe.window_pixels(kind, 'one', pid, (80, 50))
            with patch.dict(listed[0], minimized=True):
                with self.assertRaisesRegex(RuntimeError, 'minimized'):
                    probe.window_pixels(kind, 'one', pid, (80, 50))
            listed.append(dict(listed[0], id='duplicate'))
            with self.assertRaisesRegex(RuntimeError, 'no unique Qt'):
                probe.window_pixels(kind, 'one', pid, (80, 50))
            owned.return_value = False
            with self.assertRaisesRegex(RuntimeError, 'not the private'):
                probe.window_pixels(kind, 'one', pid, (80, 50))


class ContainerGraphics(unittest.TestCase):
    def setUp(self):
        from tools.lab.surface_driver import graphics
        self.graphics = graphics
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = Mock(root=str(self.root))
        self.target.session.return_value = json.dumps(['xcb', 'llvmpipe (LLVM 20.1.8, 256 bits)'])
        self.observer = graphics.Graphics(self.target, 'x11')
        self.rows = self.observer.report['recordings']

    def test_native_client_renderer_is_independent_of_capture(self):
        for protocol, platform, name, mode, vendor in (
                ('x11', 'xcb', 'llvmpipe (LLVM 20.1.8, 256 bits)', 'software', None),
                ('wayland', 'wayland', 'softpipe', 'software', None),
                ('wayland', 'wayland', 'Mesa Intel(R) UHD Graphics 770 (ADL-S GT1)', 'hardware', 'intel'),
                ('x11', 'xcb', 'AMD Radeon 740M (radeonsi, LLVM 20.1.8, DRM 3.64)', 'hardware', 'amd'),
                ('wayland', 'xcb', 'AMD Radeon 740M', 'unknown', None),
                ('other', 'xcb', 'AMD Radeon 740M', 'unknown', None),
                ('other', None, 'AMD Radeon 740M', 'unknown', None),
                ('wayland', 'wayland', 'NVIDIA GeForce', 'hardware', 'nvidia'),
                ('x11', 'xcb', 'unrecognized', 'unknown', None)):
            with self.subTest(name=name, protocol=protocol):
                self.target.session.return_value = json.dumps([platform, name])
                result = self.graphics.renderer(self.target, protocol)
                self.assertEqual((result['mode'], result['vendor']), (mode, vendor))
        self.target.session.side_effect = TimeoutError()
        self.assertIsNone(self.graphics.renderer(self.target, 'x11')['name'])
        self.assertEqual(self.rows, [])

    @staticmethod
    def answer(encoder='vah264enc', frames=12, state='recording', identity='clip'):
        return dict(recordingId=identity, state=state, progress=dict(encoder=encoder, framesEncoded=frames))

    def test_only_encoded_frames_from_the_requested_recording_count(self):
        for method, answer in [
                ('recording.capabilities', dict(self.answer(), liveH264Encoders=['vah264enc'])),
                ('recording.inspect', self.answer(state='ready')),
                ('recording.inspect', self.answer(identity='another')),
                ('recording.inspect', self.answer(encoder='h264_vaapi')),
                ('recording.inspect', self.answer(encoder='unknown')),
                ('recording.inspect', dict(self.answer(), progress={'exportFraction': .9})),
                *[('recording.start', self.answer(frames=count)) for count in (True, -1, 0, None, '1')]]:
            with self.subTest(method=method, answer=answer), patch.object(self.graphics, 'recorder_device', return_value=None):
                self.observer.observe(method, {'id': 'clip'}, answer)
                self.assertEqual(self.rows, [])

    def test_software_capture_and_unobserved_device_never_borrow_the_renderer(self):
        self.target.session.return_value = json.dumps(['wayland', 'AMD Radeon 740M'])
        with patch.dict(os.environ, PUTGD_LAB_GPU='intel'):
            observer = self.graphics.Graphics(self.target, 'wayland')
        self.assertEqual(observer.report['requestedVendor'], 'intel')
        self.assertEqual(observer.report['renderer']['vendor'], 'amd')
        with patch.object(self.graphics, 'recorder_device') as device:
            for name in ('x264enc', 'openh264enc', 'vah264lpenc'):
                observer.observe('recording.inspect', {'id': name}, self.answer(name, identity=name, state='reviewing'))
            device.assert_not_called()
        self.assertEqual([(r['backend'], r['vendor']) for r in observer.report['recordings']],
                         [('software', None), ('software', None), ('vaapi', None)])

    def process(self, pid, path, executable='putgd-record'):
        folder = self.root / 'proc' / str(pid)
        fds = folder / 'fd'
        fds.mkdir(parents=True)
        (folder / 'exe').symlink_to('/bin/' + executable)
        (fds / '1').symlink_to(path)
        (fds / '2').symlink_to('/dev/dri/renderD128')
        (folder / 'fdinfo').mkdir()
        (folder / 'fdinfo/1').write_text('pos:\t2026\nflags:\t0100001\n')
        return fds

    def read_device(self):
        return self.graphics.recorder_device(self.root, 'clip', proc=self.root / 'proc')

    def test_device_belongs_to_the_helper_with_this_open_clip(self):
        clip = self.root / 'data/putgd/recording/clip/working.mkv'
        self.process(1, clip, 'another-app')
        self.process(2, '/elsewhere/recording/clip/working.mkv')
        self.process(3, self.root / 'data/putgd/recording/other/working.mkv')
        with patch.object(self.graphics, 'render_device', side_effect=lambda fd, _: (str(fd.readlink()), '0x1002')):
            self.assertIsNone(self.read_device())
            fds = self.process(4, clip)
            self.assertEqual(self.read_device(), ('/dev/dri/renderD128', '0x1002'))
            (fds / '3').symlink_to('/dev/dri/renderD129')
            self.assertIsNone(self.read_device())
            (fds / '3').unlink()
            self.process(5, clip)
            self.assertIsNone(self.read_device())

    def test_review_reader_and_unproven_writer_do_not_count(self):
        fds = self.process(1, self.root / 'recording/clip/working.mkv')
        info = fds.parent / 'fdinfo/1'
        with patch.object(self.graphics, 'render_device', return_value=('/dev/dri/renderD128', '0x8086')):
            for flags in ('0100000', '0100003', 'broken', ''):
                with self.subTest(flags=flags):
                    info.write_text('flags:\t' + flags + '\n')
                    self.assertIsNone(self.read_device())
            info.unlink()
            self.assertIsNone(self.read_device())

    def test_nix_recorder_and_transient_unrelated_descriptors(self):
        fds = self.process(1, self.root / 'recording/clip/working.mkv', '.putgd-record-wrapped')
        (fds.parent / 'fdinfo/1').write_text('flags:\t02100002\n')
        node = ('/dev/dri/renderD128', '0x8086')
        with patch.object(self.graphics, 'render_device', return_value=node):
            self.assertEqual(self.read_device(), node)
            readlink = Path.readlink
            def vanished(path):
                if path == fds / '7':
                    raise FileNotFoundError
                return readlink(path)
            (fds / '7').symlink_to('pipe:[10]')
            with patch.object(Path, 'readlink', vanished):
                self.assertEqual(self.read_device(), node)

    def test_matched_device_or_writer_lost_during_scan_invalidates_sample(self):
        clip = self.root / 'recording/clip/working.mkv'
        fds = self.process(1, clip)
        node = ('/dev/dri/renderD128', '0x8086')
        with patch.object(self.graphics, 'render_device', return_value=('/dev/dri/renderD129', '0x8086')):
            self.assertIsNone(self.read_device())
        def switched_to_review(fd, _):
            (fds.parent / 'fdinfo/1').write_text('flags:\t0100000\n')
            return node
        with patch.object(self.graphics, 'render_device', side_effect=switched_to_review):
            self.assertIsNone(self.read_device())
        (fds.parent / 'fdinfo/1').write_text('flags:\t0100001\n')
        self.process(2, clip)
        def lost_node(fd, _):
            if fd.parent == fds:
                raise FileNotFoundError
            return node
        with patch.object(self.graphics, 'render_device', side_effect=lost_node):
            self.assertIsNone(self.read_device())

    def test_open_device_number_selects_sysfs_vendor(self):
        import stat
        fd = Mock()
        fd.stat.return_value = Mock(st_rdev=os.makedev(226, 129), st_mode=stat.S_IFCHR)
        fd.readlink.return_value = Path('/dev/dri/renderD128')
        vendor = self.root / '226:129/device/vendor'
        vendor.parent.mkdir(parents=True)
        vendor.write_text('0x8086\n')
        self.assertIsNone(self.graphics.render_device(fd, self.root))
        fd.readlink.return_value = Path('/dev/dri/renderD129')
        self.assertEqual(self.graphics.render_device(fd, self.root), ('/dev/dri/renderD129', '0x8086'))
        vendor.write_text('unexpected')
        self.assertIsNone(self.graphics.render_device(fd, self.root))
        fd.stat.return_value.st_mode = stat.S_IFREG
        self.assertIsNone(self.graphics.render_device(fd, self.root))

    def test_driver_keeps_live_device_through_stop_in_private_receipt_only(self):
        from tools.lab.surface_driver.context import DriverContext
        from tools.lab.surface_driver.receipts import write_receipts
        env = dict(host='container', placement='native', destination='local', desktop='mint-cinnamon-x11',
                   package='deb', graphics=self.observer.report)
        ctx = DriverContext(self.target, env, {}, self.root, self.root)
        ctx.graphics = self.observer
        with patch.object(self.graphics, 'recorder_device', return_value=('/dev/dri/renderD129', '0x8086')) as device:
            for method, count, state in [('start', 0, 'recording'), ('stop', 34, 'reviewing'), ('inspect', 32, 'reviewing')]:
                result = self.answer('vaapih264enc', count, state)
                self.target.cli.return_value = dict(returncode=0, stdout=json.dumps(dict(ok=True, result=result)))
                self.assertEqual(ctx.call('recording.' + method, {'id': 'clip'}), result)
            self.assertEqual(device.call_args_list, [call(str(self.root), 'clip')] * 2)
        coverage = self.root / 'coverage.json'
        write_receipts(self.root, env, [], 'synthetic', coverage, evidence=ctx.evidence)
        receipt = json.loads((self.root / 'receipt.json').read_text())['environment']['graphics']
        self.assertEqual(receipt['renderer']['mode'], 'software')
        self.assertEqual(receipt['recordings'], [dict(recordingId='clip', encoder='vaapih264enc', backend='vaapi',
                                                     framesEncoded=34, vendor='intel', vendorId='0x8086', renderNode='/dev/dri/renderD129')])
        self.assertNotIn('graphics', coverage.read_text())
        self.assertTrue(ctx.evidence.scan()['passed'])

    def test_start_only_is_tentative_and_relaunch_cannot_inherit_its_device(self):
        intel = ('/dev/dri/renderD129', '0x8086')
        amd = ('/dev/dri/renderD128', '0x1002')
        with patch.object(self.graphics, 'recorder_device', side_effect=[intel, intel, amd]) as probe:
            self.observer.observe('recording.start', {'id': 'clip'}, self.answer(frames=0))
            self.observer.observe('recording.inspect', {'id': 'clip'}, self.answer(state='reviewing'))
            self.assertIsNone(self.rows[0]['vendor'])
            self.observer.observe('recording.start', {'id': 'new'}, self.answer(frames=0, identity='new'))
            self.observer.observe('recording.inspect', {'id': 'new'}, self.answer('vah264lpenc', identity='new'))
            self.assertEqual(self.rows[1]['vendor'], 'amd')
            self.assertEqual(probe.call_count, 3)

    def test_later_ambiguity_clears_the_row_even_after_a_good_sample(self):
        intel = ('/dev/dri/renderD129', '0x8086')
        amd = ('/dev/dri/renderD128', '0x1002')
        for first in (0, 1):
            for conflict in (None, amd):
                observer = self.graphics.Graphics(self.target, 'x11')
                with self.subTest(first=first, conflict=conflict), patch.object(
                        self.graphics, 'recorder_device', side_effect=[intel, conflict, intel]) as probe:
                    observer.observe('recording.start', {'id': 'clip'}, self.answer(frames=first))
                    observer.observe('recording.pause', {'id': 'clip'}, self.answer(state='paused'))
                    observer.observe('recording.inspect', {'id': 'clip'}, self.answer(frames=13))
                    observer.observe('recording.stop', {'id': 'clip'}, self.answer(frames=14, state='reviewing'))
                    self.assertEqual(probe.call_count, 3)
                    row, = observer.report['recordings']
                    self.assertEqual(row['framesEncoded'], 14)
                    self.assertEqual((row['vendor'], row['vendorId'], row['renderNode']), (None, None, None))

    def test_timed_program_keeps_the_same_clock_and_only_returns_live_progress_when_requested(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tools.lab.surface_driver.fixtures.recordings import TAKE_PROGRAM
        request = dict(socket='/private/socket', id='clip', before=5, pause=1, after=3)
        live = self.answer()
        stopped = self.answer(frames=42, state='reviewing')
        answers = [self.answer(frames=0), self.answer(state='paused'), live, stopped]
        for enabled in (False, True):
            output = StringIO()
            replies = [Mock(stdout=json.dumps(dict(ok=True, result=result))) for result in answers]
            args = ['fixture', json.dumps(dict(request, graphics=enabled))]
            with patch('sys.argv', args), patch('subprocess.run', side_effect=replies) as cli, \
                    patch('time.sleep') as sleep, patch('time.monotonic', side_effect=range(8)), redirect_stdout(output):
                exec(TAKE_PROGRAM, {})
            self.assertEqual([c.args[0][3] for c in cli.call_args_list],
                             ['recording.start', 'recording.pause', 'recording.resume', 'recording.stop'])
            self.assertEqual(sleep.call_args_list, [call(5), call(1), call(3)])
            value = json.loads(output.getvalue())
            if enabled:
                self.assertEqual(value.pop('live'), live)
                self.assertEqual(value.pop('resumed'), 5)
            self.assertEqual(value, dict(first=[0, 1], last=[6, 7], stopped=stopped,
                                         pauses=[[1000, 3000, 1000, 3000]]))

    def test_timed_commands_sample_during_capture_but_require_resident_confirmation(self):
        from threading import Event
        import time
        from tools.lab.surface_driver.fixtures.recordings import timed_commands
        sampled = Event()
        def sample(root, identity):
            if device.call_count == 2:  # The first poll has finished.
                sampled.set()
            return ('/dev/dri/renderD128', '0x1002')
        ctx = Mock(graphics=self.observer)
        ctx.target.socket = '/private/socket'
        def take(command, timeout):
            self.assertIn('"graphics": true', command)
            self.assertTrue(sampled.wait(5))
            return dict(returncode=0, stdout=json.dumps(dict(live=self.answer(), resumed=0, last=[time.monotonic()])))
        ctx.shell.side_effect = take
        with patch.object(self.graphics, 'recorder_device', side_effect=sample) as device:
            self.assertEqual(timed_commands(ctx, 'clip', None)['returncode'], 0)
            self.assertEqual(device.call_args_list, [call(str(self.root), 'clip')] * 2)
        self.assertEqual(self.rows, [])
        self.observer.observe('recording.inspect', {'id': 'clip'}, self.answer(state='reviewing'))
        self.assertEqual(self.rows[0]['vendor'], 'amd')
        other = self.answer('x264enc', state='reviewing', identity='other')
        self.observer.observe('recording.inspect', {'id': 'other'}, other)
        self.assertIsNone(self.rows[1]['vendor'])

    def test_timed_samples_exclude_start_stop_review_and_other_encoders(self):
        intel = ('/dev/dri/renderD129', '0x8086')
        amd = ('/dev/dri/renderD128', '0x1002')
        output = json.dumps(dict(live=self.answer(), resumed=6, last=[9, 10]))
        samples = [(1, 2, amd), (5, 6.1, amd), (7, 8, intel), (8.9, 9.1, amd), (10, 11, amd)]
        self.observer.timed_samples('clip', output, samples)
        for name in ('vah264enc', 'vah264lpenc'):
            self.observer.observe('recording.inspect', {'id': 'clip'}, self.answer(name, state='reviewing'))
        self.assertEqual([row['vendor'] for row in self.rows], ['intel', None])
        for conflict in (None, amd):
            observer = self.graphics.Graphics(self.target, 'x11')
            observer.timed_samples('clip', output, [*samples, (8.1, 8.2, conflict)])
            observer.observe('recording.inspect', {'id': 'clip'}, self.answer(state='reviewing'))
            self.assertIsNone(observer.report['recordings'][0]['vendor'])

    def test_timed_samples_need_positive_live_progress_for_this_clip(self):
        for live in (self.answer(identity='wrong'), self.answer(state='reviewing'),
                     self.answer(frames=True), self.answer(frames=0), self.answer('x264enc')):
            output = json.dumps(dict(live=live, resumed=6, last=[9, 10]))
            self.observer.timed_samples('clip', output, [(7, 8, ('/dev/dri/renderD129', '0x8086'))])
        self.assertEqual(self.observer.devices, {})

    def test_late_timed_worker_cannot_publish_after_timeout(self):
        from threading import Event, current_thread
        import time
        entered, release = Event(), Event()
        workers = []
        def delayed(root, identity):
            workers.append(current_thread())
            entered.set()
            release.wait(5)
            return ('/dev/dri/renderD128', '0x1002')
        def take():
            self.assertTrue(entered.wait(5))
            return dict(returncode=0, stdout=json.dumps(dict(live=self.answer(), resumed=0, last=[time.monotonic()])))
        with patch.object(self.graphics, 'recorder_device', side_effect=delayed):
            try:
                self.observer.timed('clip', take)
            finally:
                release.set()
            workers[0].join(timeout=5)
            self.assertFalse(workers[0].is_alive())
        self.observer.observe('recording.inspect', {'id': 'clip'}, self.answer(state='reviewing'))
        self.assertIsNone(self.rows[0]['vendor'])
