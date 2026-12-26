"""Script KWin's replies independently of the RFB socket. No desktop or clock waits."""
import io
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tools.lab import desktop_lock, lab, rfb, wayland_toplevels as wl
from tools.lab.surface_driver import kwin_observer as observer
from tools.lab.surface_driver.api import RecipeBlocked
from tools.lab.surface_driver.target import Target, qcodes


def state(key, value):
    return wl.message(4, 0, struct.pack('<II', key, value))


class PlasmaChords(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        target = self.target = Target.__new__(Target)
        target.run = Path(folder.name)
        target.physical = SimpleNamespace(config=dict(name='container', host='127.0.0.1', transport='local', vnc_port=5900))
        target.info = {'profile': 'kubuntu-kde-wayland'}
        target.placement = 'native'
        target._verify_endpoints, target.heartbeat = Mock(), Mock()
        target._rfb = rfb.RFB.__new__(rfb.RFB)
        self.events = []
        target._rfb.sock = Mock()
        target._rfb.sock.sendall.side_effect = lambda data: self.events.append(struct.unpack('>BBxxI', data)[1:])
        self.container = self.enterContext(patch.object(desktop_lock, 'in_container', return_value=True))
        self.sleep = self.enterContext(patch.object(rfb.time, 'sleep'))
        self.enterContext(patch.dict(os.environ, WAYLAND_DISPLAY='wayland-0'))
        self.connect = self.enterContext(patch.object(wl.socket, 'socket'))

    def replies(self, *updates, version=5, ctrl=0):
        # Registry 2, sync 3, org_kde_kwin_keystate 4, sync 5.
        interface = wl.encode_string('org_kde_kwin_keystate')
        advertised = (wl.message(2, 0, struct.pack('<I', 42) + interface + struct.pack('<I', version))
                      if version is not None else b'')
        initial = b''.join(state(key, ctrl if key == 4 else 0) for key in range(3, 8))
        replies = iter([advertised + wl.message(3, 0, bytes(4)), initial + wl.message(5, 0, bytes(4)), *updates])
        self.read_at = []

        def receive(size):
            self.read_at.append(len(self.events))
            data = next(replies, None)
            if data is None:
                raise TimeoutError
            return data

        self.connect.return_value.recv.side_effect = receive

    def test_payload_waits_for_the_modifier_and_the_chord_waits_for_release(self):
        for chord, key, modifier, payload in (
                ('Ctrl+A', 4, 0xffe3, ord('a')), ('Ctrl+V', 4, 0xffe3, ord('v')),
                ('Shift+Left', 5, 0xffe1, 0xff51), ('Shift+Right', 5, 0xffe1, 0xff53),
                ('!', 5, 0xffe1, ord('!')), ('Meta+D', 6, 0xffeb, ord('d'))):
            with self.subTest(chord=chord):
                self.events.clear()
                pressed = state(key, 3)
                self.replies(state(key, 0), pressed[:7], pressed[7:], state(key, 0))
                self.target.key(qcodes(chord))
                self.assertEqual(self.events, [(1, modifier), (1, payload), (0, payload), (0, modifier)])
                self.assertEqual(self.read_at, [0, 0, 1, 1, 1, 4])
                self.connect.return_value.sendall.assert_any_call(wl.message(4, 0))
        self.assertEqual(self.connect.return_value.close.call_count, 6)

    def test_every_modifier_is_observed_before_the_next_press(self):
        self.replies(state(4, 3), state(3, 3), state(5, 3), state(5, 0) + state(3, 0) + state(4, 0))
        self.target.key(qcodes('Ctrl+Alt+Shift+F6'))
        keys = [0xffe3, 0xffe9, 0xffe1, 0xffc3]
        self.assertEqual(self.events, [(1, key) for key in keys] + [(0, key) for key in reversed(keys)])
        self.assertEqual(self.read_at, [0, 0, 1, 2, 3, 8])

    def test_a_missing_press_releases_only_attempted_modifiers_without_sending_the_letter(self):
        self.replies(state(4, 3), state(5, 1))  # latched is not pressed
        with self.assertRaisesRegex(RecipeBlocked, 'confirm modifier press'):
            self.target.key(qcodes('Ctrl+Shift+A'))
        self.assertEqual(self.events, [(1, 0xffe3), (1, 0xffe1), (0, 0xffe1), (0, 0xffe3)])
        self.connect.return_value.close.assert_called_once()

    def test_a_late_confirmation_cannot_send_the_letter_after_the_budget(self):
        self.replies(state(4, 3))
        receive = self.connect.return_value.recv.side_effect
        with patch('time.monotonic', return_value=0) as clock:
            def delayed(size):
                if self.events:
                    clock.return_value = 2
                return receive(size)
            self.connect.return_value.recv.side_effect = delayed
            with self.assertRaisesRegex(RecipeBlocked, 'confirm modifier press'):
                self.target.key(qcodes('Ctrl+A'))
        self.assertEqual(self.events, [(1, 0xffe3), (0, 0xffe3)])

    def test_failure_releasing_the_letter_still_unwinds_the_modifier_once(self):
        self.replies(state(4, 3))
        send = self.target._rfb.sock.sendall.side_effect

        def broken(data):
            send(data)
            if len(self.events) == 3:
                raise OSError

        self.target._rfb.sock.sendall.side_effect = broken
        with self.assertRaises(RecipeBlocked):
            self.target.key(qcodes('Ctrl+A'))
        self.assertEqual(self.events, [(1, 0xffe3), (1, ord('a')), (0, ord('a')), (0, 0xffe3)])

    def test_unconfirmed_release_blocks_without_replaying_the_paste(self):
        self.replies(state(4, 3))
        with self.assertRaisesRegex(RecipeBlocked, 'confirm modifier release'):
            self.target.key(qcodes('Ctrl+V'))
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.key(['ret'])
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.pointer(1, 1, 100, 100, True)
        self.assertEqual(self.events, [(1, 0xffe3), (1, ord('v')), (0, ord('v')), (0, 0xffe3)])
        self.target._rfb.pointer_button = Mock()
        self.target.release_pointer(1, 1, 100, 100)
        self.target._rfb.pointer_button.assert_called_once_with(1, 1, 'left', False)

    def test_lone_and_final_modifiers_require_both_transitions(self):
        self.replies(state(5, 3), state(5, 0))
        self.target.key(['shift'])
        self.assertEqual(self.read_at, [0, 0, 1, 2])
        self.events.clear()
        self.replies(state(4, 3), state(5, 3), state(5, 0), state(4, 0))
        self.target.key(['ctrl', 'shift'])
        self.assertEqual(self.read_at, [0, 0, 1, 2, 4, 4])
        self.replies(state(4, 3), state(4, 0))
        with self.assertRaisesRegex(RecipeBlocked, 'confirm modifier press'):
            self.target.key(['ctrl', 'shift'])

    def test_duplicate_modifier_never_dispatched(self):
        with self.assertRaisesRegex(RecipeBlocked, 'duplicate modifier'):
            self.target.key(['ctrl', 'ctrl', 'a'])
        self.assertEqual(self.events, [])

    def test_dirty_initial_state_withholds_later_input(self):
        self.replies(ctrl=3)
        with self.assertRaisesRegex(RecipeBlocked, 'released before'):
            self.target.key(qcodes('Ctrl+A'))
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.key(['esc'])
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.pointer(1, 1, 100, 100, True)
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.scroll_vnc(1, 1, 1)
        self.assertEqual(self.events, [])

    def test_no_press_without_a_verified_endpoint(self):
        self.target._verify_endpoints.side_effect = RecipeBlocked('endpoint lost')
        with self.assertRaisesRegex(RecipeBlocked, 'endpoint lost'):
            self.target.key(qcodes('Ctrl+A'))
        self.connect.assert_not_called()
        self.assertEqual(self.events, [])

    def test_unavailable_protocol_withholds_further_input(self):
        self.replies(version=4)
        with self.assertRaisesRegex(RecipeBlocked, 'cannot report'):
            self.target.key(qcodes('Ctrl+A'))
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.key(['esc'])
        self.assertEqual(self.events, [])

    def test_only_absent_interface_on_guarded_debian_gets_a_private_observer(self):
        with patch.object(observer.Observer, 'install') as install:
            observer.prepare(self.target, {})  # Kubuntu
            self.target.info['profile'] = 'debian-kde-wayland'
            self.container.return_value = False
            observer.prepare(self.target, {})
            self.container.return_value = True
            self.connect.assert_not_called()
            for version in (4, 5):
                self.replies(version=version)
                report = {}
                observer.prepare(self.target, report)
                self.assertEqual(report['kwin_modifiers']['direct_version'], version)
            install.assert_not_called()
            self.replies(version=None)
            observer.prepare(self.target, {})
            install.assert_called_once()

    def register(self, failure=None):
        self.target.info['profile'] = 'debian-kde-wayland'
        self.target.monitor_pid, self.target.started = None, False
        self.enterContext(patch.object(Path, 'home', return_value=self.target.run))
        self.enterContext(patch.object(observer.shutil, 'copyfile', side_effect=lambda src, dst: dst.touch()))
        refresh = self.enterContext(patch.object(observer, 'refresh', side_effect=failure))
        self.replies(version=None)
        report = {}
        observer.prepare(self.target, report)
        self.addCleanup(self.target.close)
        entry, = (self.target.run / '.local/share/applications').glob('*.desktop')
        return report['kwin_modifiers'], entry, refresh

    def test_registration_is_private_read_only_and_removed_on_close(self):
        report, entry, refresh = self.register()
        executable = Path(self.target._modifier_observer.command[0])
        self.assertEqual(executable.parent.stat().st_mode & 0o777, 0o700)
        self.assertIn('Exec=' + str(executable) + ' -I -B -S ', entry.read_text())
        self.assertEqual([line for line in entry.read_text().splitlines() if line.startswith('X-')],
                         ['X-KDE-Wayland-Interfaces=org_kde_kwin_keystate'])
        self.assertEqual(self.target.close(), [])
        self.assertFalse(entry.exists())
        self.assertFalse(executable.parent.exists())
        self.assertEqual(refresh.call_count, 2)
        self.assertTrue(report['cleaned'])

    def test_failed_registration_blocks_before_input_and_still_cleans_up(self):
        report, entry, _ = self.register([OSError(), None])
        with self.assertRaisesRegex(RecipeBlocked, 'registration unavailable'):
            self.target.key(qcodes('Ctrl+Z'))
        self.assertEqual(self.events, [])
        self.assertEqual(report['confirmed_chords'], 0)
        self.assertEqual(self.target.close(), [])
        self.assertFalse(entry.exists())

    def test_cleanup_refuses_a_replaced_entry(self):
        report, entry, _ = self.register()
        entry.write_text('replacement')
        self.assertIn('KWin modifier observer cleanup failed', self.target.close())
        self.assertEqual(entry.read_text(), 'replacement')
        self.assertNotIn('cleaned', report)

    def test_observer_only_acknowledges_actual_v5_transitions(self):
        # Control, Control+Shift, neutral. Extra AltGr must clear first.
        self.replies(state(7, 3) + state(4, 3), state(7, 0), state(5, 3), state(4, 0) + state(5, 0))
        output = io.BytesIO()
        observer.observe(io.BytesIO(b'\x10\x30\x00'), output)
        self.assertEqual(output.getvalue(), b'\x05\x10\x30\x00')
        self.assertEqual(len(self.read_at), 6)
        for version, ctrl, expected in ((None, 0, b''), (4, 0, b''), (5, 3, b''), (5, 0, b'\x05')):
            with self.subTest(version=version, ctrl=ctrl):
                self.replies(state(4, 1), version=version, ctrl=ctrl)
                output = io.BytesIO()
                with self.assertRaises(RecipeBlocked):
                    observer.observe(io.BytesIO(b'\x10'), output)
                self.assertEqual(output.getvalue(), expected)

    def child(self, replies):
        child = self.enterContext(patch.object(observer.subprocess, 'Popen')).return_value.__enter__.return_value
        child.stdout = io.BytesIO(replies)
        child.stdin = io.BytesIO()
        child.wait.return_value = 0
        child.poll.return_value = None
        self.read_at = []

        def ready(*args):
            self.read_at.append(len(self.events))
            return [child.stdout], [], []

        self.enterContext(patch.object(observer.select, 'select', side_effect=ready))
        return child

    def test_debian_chord_waits_for_each_observer_ack_and_never_relays_the_payload(self):
        report, _, _ = self.register()
        child = self.child(b'\x05\x10\x30\x00')
        self.target.key(qcodes('Ctrl+Shift+6'))
        self.assertEqual(self.read_at, [0, 1, 2, 6])
        self.assertEqual(child.stdin.getvalue(), b'\x10\x30\x00')
        self.assertEqual(self.events, [(1, 0xffe3), (1, 0xffe1), (1, ord('^')),
                                       (0, ord('^')), (0, 0xffe1), (0, 0xffe3)])
        self.assertEqual(report['confirmed_chords'], 1)

    def test_wrong_ack_unwinds_without_payload_or_retry(self):
        report, _, _ = self.register()
        child = self.child(b'\x05\x20')
        with self.assertRaisesRegex(RecipeBlocked, 'modifier press'):
            self.target.key(qcodes('Ctrl+Z'))
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.key(['esc'])
        self.assertEqual(self.events, [(1, 0xffe3), (0, 0xffe3)])
        child.kill.assert_called_once()
        self.assertEqual(report['confirmed_chords'], 0)

    def test_missing_observer_handshake_sends_nothing(self):
        report, _, _ = self.register()
        self.child(b'')
        with self.assertRaisesRegex(RecipeBlocked, 'neutral initial'):
            self.target.key(qcodes('Ctrl+Z'))
        self.assertNotIn('observer_version', report)
        self.assertEqual(self.events, [])

    def test_observer_start_and_each_ack_share_one_second(self):
        self.register()
        self.child(b'\x05\x10')
        with patch('time.monotonic', return_value=0) as clock:
            def ready(*args):
                clock.return_value = 1.1 if self.events else .8
                return [True], [], []
            with patch.object(observer.select, 'select', side_effect=ready):
                with self.assertRaisesRegex(RecipeBlocked, 'modifier press'):
                    self.target.key(qcodes('Ctrl+Z'))
        self.assertEqual(self.events, [(1, 0xffe3), (0, 0xffe3)])

    def test_dead_observer_cannot_confirm_release(self):
        report, _, _ = self.register()
        self.child(b'\x05\x10')
        with self.assertRaisesRegex(RecipeBlocked, 'modifier release'):
            self.target.key(qcodes('Ctrl+Z'))
        with self.assertRaisesRegex(RecipeBlocked, 'withheld'):
            self.target.pointer(1, 1, 100, 100, True)
        self.assertEqual(self.events, [(1, 0xffe3), (1, 122), (0, 122), (0, 0xffe3)])
        self.assertEqual(report['confirmed_chords'], 0)

    def test_plain_keys_other_sessions_and_host_input_keep_their_transport_and_timing(self):
        self.target.key(qcodes('Left'))
        self.assertEqual(self.sleep.call_args_list, [call(.01), call(.05), call(.01)])
        for profile, container in (('kubuntu-kde-x11', True), ('ubuntu-gnome-wayland', True),
                                   ('kubuntu-kde-wayland', False)):
            self.target.info['profile'] = profile
            self.container.return_value = container
            self.sleep.reset_mock()
            self.target.key(qcodes('Ctrl+A'))
            self.assertEqual(self.sleep.call_args_list, [call(.01), call(.01), call(.05), call(.01), call(.01)])
        self.container.return_value = True
        (self.target.run / 'qmp.sock').touch()
        with patch.object(lab, 'key') as send:
            self.target.key(qcodes('Ctrl+A'))
            send.assert_called_once_with(self.target.run, ['ctrl', 'a'])
        self.connect.assert_not_called()
