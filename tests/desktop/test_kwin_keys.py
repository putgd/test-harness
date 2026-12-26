"""Script KWin's replies independently of the RFB socket. No desktop or clock waits."""
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tools.lab import desktop_lock, lab, rfb, wayland_toplevels as wl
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
        advertised = wl.message(2, 0, struct.pack('<I', 42) + interface + struct.pack('<I', version))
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
