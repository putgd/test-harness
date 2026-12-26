"""Offline checks of the Mint gesture boundary. No live X connection or input."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import signal
import struct
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import editor_input as held, review_input, run
from tools.lab.surface_driver.api import Context, DriverFailed, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.fixtures import checks_keyring
from tools.lab.surface_driver.recipes import editor

DRAG = ((320, 160), (380, 200))
WHEEL = ((260, 130),)


class Admission(unittest.TestCase):
    def test_only_the_exact_dedicated_checks_pod(self):
        pod = 'checks-abcdef-1234-pod'
        config = dict(name='container', transport='local', host='127.0.0.1', user='lab', vnc_port=5900)
        target = NS(placement='native', physical=NS(config=config), _verify_endpoints=Mock(),
                    run=Path('/unused'), info={'profile': held.DESKTOP})
        args = NS(desktop=held.DESKTOP, host='container', placement='native', red=False, destination='local')
        settings = dict(profile=args.desktop, recipes=held.RECIPE, red=False)
        files = {checks_keyring.MARK: pod, '/etc/resolv.conf': 'search runs.svc.cluster.local',
                 '/proc/self/mountinfo': 'checked separately'}
        env = dict(HOME='/home/lab', DBUS_SESSION_BUS_ADDRESS=checks_keyring.BUS,
                   DISPLAY=':0', XDG_CURRENT_DESKTOP='X-Cinnamon', XDG_SESSION_TYPE='x11')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(checks_keyring.desktop_lock, 'in_container', return_value=True))
        self.enterContext(patch.object(checks_keyring, 'check_mounts'))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(os, 'uname', return_value=NS(nodename=pod)))
        exists = self.enterContext(patch.object(os.path, 'lexists', return_value=False))
        self.enterContext(patch.object(Path, 'read_text', lambda path: json.dumps(settings)
                                       if str(path) == '/lab-test/settings.json' else files[str(path)]))
        held.guard(args, target)
        for gpu in ('intel', 'amd'):
            with patch.dict(settings, gpu=gpu, collectionSeconds=300):
                held.guard(args, target)
        self.assertEqual(target._verify_endpoints.call_count, 3)
        with patch.dict(vars(args), package='deb'), patch.dict(settings, recipes=review_input.RECIPE):
            for red in (False, True):
                with patch.dict(settings, red=red, gpu='intel', collectionSeconds=300), patch.dict(vars(args), red=red):
                    review_input.guard(args, target)
            for where, key, value in (
                    (settings, 'recipes', held.RECIPE), (settings, 'recipes', 'review.frame'),
                    (settings, 'recipes', 'review.*'), (settings, 'recipes', review_input.RECIPE + ',review.trim'),
                    (settings, 'provider', True), (settings, 'red', True), (settings, 'gpu', 'unknown'),
                    (settings, 'collectionSeconds', 1321), (vars(args), 'package', 'appimage'),
                    (vars(args), 'host', 'm74'), (vars(args), 'placement', 'guest'),
                    (vars(args), 'destination', 's3'), (vars(args), 'desktop', 'ubuntu-gnome-x11'),
                    (os.environ, 'WAYLAND_DISPLAY', 'wayland-0'), (os.environ, 'DISPLAY', ':1')):
                with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                    review_input.guard(args, target)
            self.assertEqual(target._verify_endpoints.call_count, 5)
        for name in (held.PAN, held.LINE):
            with patch.dict(settings, recipes=name, gpu='amd', collectionSeconds=300):
                held.guard(args, target, name)
                self.assertRaises(RecipeBlocked, held.guard, args, target)
        target._verify_endpoints.reset_mock()
        for where, key, value in (
                (settings, 'recipes', '*'), (settings, 'recipes', held.RECIPE + ',editor.undo'),
                (settings, 'gpu', 'unknown'), (settings, 'collectionSeconds', 1321),
                (settings, 'red', True), (settings, 'profile', 'ubuntu-gnome-x11'), (settings, 'provider', True),
                (vars(args), 'host', 'm74'), (vars(args), 'placement', 'guest'), (vars(args), 'guest', 'guest'),
                (vars(args), 'desktop', 'debian-kde-wayland'), (vars(args), 'destination', 's3'),
                (vars(args), 'profiles', 'custom'), (vars(target), '_verify_endpoints', None),
                (vars(target), 'physical', None), (config, 'transport', 'ssh'),
                (os.environ, 'DISPLAY', 'localhost:1'), (os.environ, 'DISPLAY', ':1'),
                (os.environ, 'XDG_SESSION_TYPE', 'wayland'),
                (os.environ, 'WAYLAND_DISPLAY', 'wayland-0'), (os.environ, 'XDG_CURRENT_DESKTOP', 'GNOME'),
                (files, checks_keyring.MARK, 'other')):
            with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                held.guard(args, target)
        for suffix in ('qmp.sock', 'serviceaccount'):
            exists.side_effect = lambda path: str(path).endswith(suffix)
            self.assertRaises(RecipeBlocked, held.guard, args, target)
        target._verify_endpoints.assert_not_called()

    def test_denied_before_desktop_start_even_for_an_interaction_alias(self):
        for module, alias in ((held, 'editor.mouse-square'), (review_input, 'review.frame')):
            self._denied(module, alias)

    def _denied(self, module, alias):
        requests = [module.RECIPE, alias, module.RECIPE + ",editor.undo"]
        if module is held:
            requests.extend((held.CURSOR, "editor.key-ctrl-cursor", held.CURSOR + "," + held.RECIPE,
                             held.PAN, 'editor.mouse-pan', held.LINE, 'editor.tool-line', held.PAN + ',' + held.LINE))
        for request in requests:
            with self.subTest(request=request), tempfile.TemporaryDirectory() as folder, \
                    patch.object(run, 'Target') as target, patch.object(run, 'guard_target'), \
                    patch.object(module, 'guard', side_effect=RecipeBlocked('denied job')) as guard:
                out = Path(folder) / 'out'
                target.return_value.run = Path(folder)
                target.return_value.close.return_value = []
                target.return_value.private_cleanup = 'not-owned-or-retained'
                target.return_value.buffer_witness = None
                args = ['--desktop', held.DESKTOP, '--host', 'container', '--placement', 'native',
                        '--host-profile', 'unused', '--package', 'deb', '--destination', 'local',
                        '--recipes', request, '--catalog', folder, '--build', 'abcdef012345',
                        '--out', str(out), '--coverage', str(out / 'coverage.json')]
                self.assertNotEqual(run.main(args), 0)
                named = request in held.RECIPES if module is held else request == module.RECIPE
                self.assertEqual(guard.call_count, int(named))
                target.return_value.identity.assert_not_called()
                target.return_value.start.assert_not_called()
                target.return_value.capture_image.assert_not_called()

    def test_no_general_host_held_keys(self):
        ctx = NS(target=NS(physical=object()), _held_codes=[])
        self.assertRaises(RecipeBlocked, DriverContext.held_keys, ctx, 'Ctrl')

    def test_recheck_requires_the_private_mint_fixture_and_clean_input(self):
        session = dict(os={'ID': 'linuxmint', 'VERSION_ID': '22.3'}, session_type='x11',
                       desktop='X-Cinnamon', hostname=os.uname().nodename)
        profile = dict(desktop=held.DESKTOP, session='x11', focus={'backend': 'ewmh'})
        fixtures = {'app-profile': NS(root='own', private=True, isolated=True),
                    'image': NS(synthetic=True, width=640, height=320)}
        recipe, = run.discover(held.RECIPE)
        ctx = NS(recipe=recipe, target=NS(_created_root=True), profile=profile, environment={'target': session},
                 fixture=fixtures.get, _fixture_manager=NS(scope=NS(root='own')),
                 _input_poisoned=False, _press_open=False, _held_codes=[], _popup=None)
        with patch.dict(os.environ, XDG_CURRENT_DESKTOP='X-Cinnamon'), patch.object(held, 'guard'), \
                patch.object(held, 'check_profile'):
            held._session(ctx)
            for where, field, value in (
                    (vars(ctx), 'recipe', run.discover('editor.undo')[0]), (vars(ctx), '_press_open', True),
                    (vars(ctx), '_input_poisoned', True), (vars(ctx), '_held_codes', ['ctrl']),
                    (vars(ctx.target), '_created_root', False), (profile, 'guest', 'other'),
                    (session, 'session_type', 'wayland'), (session['os'], 'ID', 'ubuntu'),
                    (vars(fixtures['app-profile']), 'root', 'other'), (vars(fixtures['image']), 'synthetic', False)):
                with self.subTest(field=field), patch.dict(where, {field: value}), self.assertRaises(RecipeBlocked):
                    held._session(ctx)

    def test_xserver_must_be_local_owned_and_native(self):
        argv = (b'/usr/lib/xorg/Xorg :0 -config /etc/X11/xorg-lab.conf -noreset -nolisten tcp '
                b'-logfile /var/log/Xorg.0.log').split()
        command = b'\0'.join(argv) + b'\0'
        with patch.object(held.socket, 'fromfd') as connection, patch.object(Path, 'read_bytes', autospec=True) as read, \
                patch.object(held.subprocess, 'check_output') as service:
            peer = connection.return_value.__enter__.return_value
            peer.getsockopt.return_value = struct.pack('3i', 123, 0, 0)
            service.return_value = b'123\n'
            read.return_value = command
            held._owned_server(7)
            read.assert_called_once_with(Path('/proc/123/cmdline'))
            self.assertIn('lab-xorg.service', service.call_args.args[0])
            for pid, uid, main, cmd in ((0, 0, b'0', command), (123, 1000, b'123', command),
                                        (123, 0, b'124', command), (123, 0, b'123', command.replace(b':0', b':1')),
                                        (123, 0, b'123', command.replace(b'Xorg', b'Xwayland'))):
                peer.getsockopt.return_value = struct.pack('3i', pid, uid, 0)
                service.return_value = main
                read.return_value = cmd
                self.assertRaises(RecipeBlocked, held._owned_server, 7)


class XState(unittest.TestCase):
    def setUp(self):
        # Supply replies to the actual reader without constructing a display.
        self.device = device = object.__new__(held._Display)
        device.root, device.frame, device.focus = 1, 10, 20
        device.display, device.codes = None, {'Ctrl': 37, 'Shift': 50, 'Space': 65}
        self.reply = reply = dict(keys=1 << 37, mask=4 | 256, focus=20, frame=10, point=DRAG[0], root=1)

        def keys(_, data):
            data[:] = reply['keys'].to_bytes(32, 'little')
            return 1

        def focus(_, wid, revert):
            wid._obj.value = reply['focus']
            return 1

        def pointer(_, window, root, child, x, y, wx, wy, mask):
            root._obj.value, child._obj.value = reply['root'], reply['frame']
            x._obj.value, y._obj.value = reply['point']
            mask._obj.value = reply['mask']
            return 1

        device.x11 = NS(XQueryKeymap=keys, XGetInputFocus=focus, XQueryPointer=pointer)

    def test_exact_key_bitmap_modifier_button_focus_and_pointer(self):
        device, reply = self.device, self.reply
        device.check(DRAG[0], 'Ctrl', 1)
        for field, value in (('keys', 0), ('keys', (1 << 37) | (1 << 65)), ('mask', 256), ('mask', 4),
                             ('focus', 21), ('frame', 11), ('point', DRAG[-1])):
            with self.subTest(field=field), patch.dict(reply, {field: value}), self.assertRaises(RecipeBlocked):
                device.check(DRAG[0], 'Ctrl', 1)
        reply.update(keys=1 << 65, mask=0)
        device.check(DRAG[0], 'Space')
        self.assertRaises(RecipeBlocked, device.check)
        reply.update(keys=0)
        device.check()

    def test_shift_and_wheel_down_require_the_exact_bitmap_and_masks(self):
        device, reply = self.device, self.reply
        shift, wheel_down = 1, 4096
        reply.update(keys=1 << 50, mask=shift | wheel_down, point=WHEEL[0])
        device.check(WHEEL[0], 'Shift', 5)
        for field, value in (('keys', 0), ('keys', 1 << 37), ('keys', (1 << 50) | (1 << 37)),
                             ('mask', shift), ('mask', wheel_down), ('mask', shift | 2048),
                             ('mask', shift | wheel_down | 256)):
            with self.subTest(field=field, value=value), patch.dict(reply, {field: value}), self.assertRaises(RecipeBlocked):
                device.check(WHEEL[0], 'Shift', 5)
        reply.update(keys=0, mask=wheel_down)
        device.check(WHEEL[0], None, 5)
        for keys, mask in ((0, wheel_down), (1 << 50, shift), (0, shift)):
            with patch.dict(reply, keys=keys, mask=mask), self.assertRaises(RecipeBlocked):
                device.check(require_focus=False)

    def test_focus_loss_with_button_held_still_confirms_neutral_release(self):
        device, reply = self.device, self.reply
        ctx = NS(review=Mock(), note=Mock(), _input_poisoned=False)

        def send(code, down):
            if code == 'Ctrl':
                reply.update(keys=(1 << 37) if down else 0, mask=4 if down else 0)
            else:
                reply.update(mask=260 if down else 4, focus=21, frame=11)

        device.send = Mock(side_effect=send)
        device.flush = Mock()
        device.move = Mock()
        with self.assertRaisesRegex(RecipeBlocked, 'lost X keyboard focus'):
            held._perform(ctx, device, 'Ctrl', DRAG)
        self.assertEqual(device.send.call_args_list, [
            call('Ctrl', True), call(1, True), call(1, False), call('Ctrl', False)])
        device.move.assert_not_called()
        device.flush.assert_called_once()
        ctx.note.assert_called_once_with('XTEST editor buttons, keys and modifiers released')
        self.assertTrue(ctx._input_poisoned)
        self.assertRaisesRegex(RecipeBlocked, 'lost X keyboard focus', device.check)

    def test_cleanup_requires_neutral_server_and_success_still_requires_editor(self):
        device, reply = self.device, self.reply
        reply.update(keys=0, mask=0)
        for field, value in (('keys', 1 << 65), ('mask', 4), ('mask', 256), ('root', 2),
                             ('focus', 21), ('frame', 11), ('point', DRAG[-1])):
            with self.subTest(field=field), patch.dict(reply, {field: value}), \
                    patch.object(held, '_stroke', return_value=None):
                ctx = NS(review=Mock(), note=Mock(), _input_poisoned=False)
                device.flush = Mock()
                with self.assertRaises(RecipeBlocked):
                    held._perform(ctx, device, 'Ctrl', (DRAG[0],))
                self.assertTrue(ctx._input_poisoned)
                if field in ('focus', 'frame', 'point'):
                    ctx.note.assert_called_once_with('XTEST editor buttons, keys and modifiers released')
                else:
                    ctx.note.assert_not_called()


class Gestures(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.window = dict(pid=100, name='Edit image', window_id='123', states={'active': True},
                           scale=1, head=0, coordinate_space='framebuffer')
        self.canvas = dict(pid=100, window='Edit image', owned=True, coordinate_space='desktop',
                           rect=[100, 100, 600, 300], states={'focused': True})
        state = dict(phase='editing', view=dict(tool='rectangle', canvasSize=[600, 300]))
        self.ctx = NS(_editor='op', _ids={'editor': 'op'}, call=Mock(return_value=state),
                      _current_window='editor', _input_head=0, _input_poisoned=False,
                      geometry=Mock(return_value=self.window), _dimensions=Mock(return_value=(900, 600)),
                      _live_control=Mock(return_value=self.canvas), _guard=Mock(), review=Mock(), red=False,
                      frame=Mock(), note=Mock(), target=NS(physical=object()), host='container',
                      break_here=Mock(), held_keys=Mock(), scroll=Mock(), drag=Mock())
        self.session = self.enterContext(patch.object(held, '_session'))
        self.display = self.enterContext(patch.object(held, '_display', return_value=nullcontext(self.device)))
        self.enterContext(patch.object(held.time, 'sleep'))

    def test_wheel_and_drags_hold_only_the_named_key_until_after_button_up(self):
        for key, path in (('Ctrl', WHEEL), ('Space', DRAG), ('Shift', DRAG), ('Ctrl', DRAG)):
            with self.subTest(key=key, path=path):
                self.device.reset_mock()
                seen = Mock()
                editor._held(self.ctx, 'op', key, lambda: 'view', lambda _: path, seen)
                seen.assert_called_once_with('view')
                button, count = (4, 2) if path == WHEEL else (1, 1)
                self.assertEqual(self.device.send.call_args_list,
                                 [call(key, True)] + [call(button, True), call(button, False)] * count + [call(key, False)])
                self.device.check.assert_any_call(path[0], key, button)
                self.assertEqual(self.device.move.call_count, 1 if path == WHEEL else 13)
                self.device.move.assert_called_with(path[-1])
                self.device.check.assert_called_with(path[-1])
                self.assertFalse(self.ctx._input_poisoned)
        for legacy in (self.ctx.held_keys, self.ctx.scroll, self.ctx.drag):
            legacy.assert_not_called()

    def test_shift_checks_change_only_the_modifier_and_keep_their_own_tool(self):
        state = self.ctx.call.return_value
        state['shapes'] = []
        for name, tool, path, button, count in ((held.PAN, 'rectangle', WHEEL, 5, 2),
                                               (held.LINE, 'line', DRAG, 1, 1)):
            options = dict(recipe=name)
            if name == held.LINE:
                options['line_zoom'] = 83.8
            state['view'].update(tool=tool, zoomPercent=options.get('line_zoom', 400), fitted=name == held.LINE)
            self.ctx.red = False
            for key, points, modified in (('Shift', path, False), ('Ctrl', path, True), ('Space', path, True),
                                          ('Shift', DRAG if name == held.PAN else WHEEL, True)):
                with self.subTest(name=name, key=key, points=points), self.assertRaisesRegex(RecipeBlocked, 'gesture'):
                    held.deliver(self.ctx, 'op', key, points, modified, **options)
            self.display.assert_not_called()
            for modified in (False, True):
                self.ctx.red = not modified
                self.device.reset_mock()
                held.deliver(self.ctx, 'op', 'Shift', path, modified, **options)
                self.session.assert_called_with(self.ctx, name)
                events = [call(button, True), call(button, False)] * count
                if modified:
                    events = [call('Shift', True), *events, call('Shift', False)]
                self.assertEqual(self.device.send.call_args_list, events)
                self.device.check.assert_any_call(path[0], 'Shift' if modified else None, button)
                self.device.check.assert_any_call(require_focus=False)
                self.assertFalse(self.ctx._input_poisoned)
            self.display.reset_mock()

    def test_shift_checks_refuse_changed_marks_tool_or_zoom_before_and_after_positioning(self):
        for name, tool, path, zoom in ((held.PAN, 'rectangle', WHEEL, 400), (held.LINE, 'line', DRAG, 83.8)):
            view = dict(tool=tool, canvasSize=[600, 300], zoomPercent=zoom, fitted=name == held.LINE)
            ready = dict(phase='editing', view=view, shapes=[])
            options = dict(recipe=name)
            if name == held.LINE:
                options['line_zoom'] = zoom
            for field, changed in (('marks', dict(ready, shapes=[{'kind': tool}])),
                                   ('tool', dict(ready, view=dict(view, tool='blur'))),
                                   ('fit', dict(ready, view=dict(view, fitted=not view['fitted']))),
                                   ('non-boolean fit', dict(ready, view=dict(view, fitted=int(view['fitted'])))),
                                   ('missing fit', dict(ready, view={k: v for k, v in view.items() if k != 'fitted'})),
                                   ('missing zoom', dict(ready, view={k: v for k, v in view.items() if k != 'zoomPercent'})),
                                   ('text zoom', dict(ready, view=dict(view, zoomPercent=str(zoom)))),
                                   ('zoom', dict(ready, view=dict(view, zoomPercent=zoom - 1)))):
                for moved in (False, True):
                    with self.subTest(name=name, field=field, moved=moved):
                        self.ctx._input_poisoned = False
                        self.device.reset_mock()
                        self.ctx.call.side_effect = [ready, changed] if moved else [changed]
                        with self.assertRaisesRegex(RecipeBlocked, 'live editor'):
                            held.deliver(self.ctx, 'op', 'Shift', path, True, **options)
                        self.assertEqual(self.device.move.call_args_list, [call(path[0])] if moved else [])
                        self.device.send.assert_not_called()
                        self.assertEqual(self.ctx._input_poisoned, moved)

    def test_invalid_line_zoom_cannot_authorize_a_matching_live_value(self):
        state = self.ctx.call.return_value
        state['shapes'] = []
        for zoom in (None, True, '83.8', [], float('nan'), float('inf'), 1.9, 101):
            with self.subTest(zoom=zoom), self.assertRaisesRegex(RecipeBlocked, 'live editor'):
                state['view'].update(tool='line', fitted=True, zoomPercent=zoom)
                held.deliver(self.ctx, 'op', 'Shift', DRAG, True, recipe=held.LINE, line_zoom=zoom)
        self.display.assert_not_called()

    def test_control_omits_only_the_key(self):
        self.ctx.red = True
        held.deliver(self.ctx, 'op', 'Ctrl', WHEEL, False)
        self.assertEqual(self.device.send.call_args_list, [call(4, True), call(4, False)] * 2)

    def test_space_leads_button_down_and_control_keeps_the_same_pause(self):
        self.ctx.red = True
        self.device.attach_mock(held.time.sleep, 'pause')
        for modified in (True, False):
            with self.subTest(modified=modified):
                self.device.reset_mock()
                self.device.cursor.side_effect = ['cross', 'cross', 'open', 'closed'] if modified else ['cross'] * 4
                held.deliver(self.ctx, 'op', 'Space', DRAG, modified)
                self.device.assert_has_calls(
                    [call.cursor(), call.check(DRAG[0])] +
                    ([call.send('Space', True), call.check(DRAG[0], 'Space')] if modified else []) +
                    [call.cursor(), call.pause(.075), call.cursor(), call.check(DRAG[0], 'Space' if modified else None),
                     call.send(1, True), call.check(DRAG[0], 'Space' if modified else None, 1), call.pause(.1), call.cursor()])
                if not modified:
                    self.assertEqual(self.device.send.call_args_list, [call(1, True), call(1, False)])
                self.ctx.note.assert_any_call(
                    f'XTEST Space drag (held={modified}) cursor changed at key check=False, '
                    f'before left down={modified}, changed again on press={modified}')

    def test_lost_cursor_witness_releases_space_before_any_button(self):
        self.device.cursor.side_effect = ['cross', 'cross', RecipeBlocked('cursor unavailable')]
        self.assertRaises(RecipeBlocked, held.deliver, self.ctx, 'op', 'Space', DRAG, True)
        self.assertEqual(self.device.send.call_args_list, [call('Space', True), call('Space', False)])
        self.device.flush.assert_called_once()
        self.assertTrue(self.ctx._input_poisoned)

    def test_no_motion_on_wrong_editor_unfocused_space_or_outside_point(self):
        for where, key, value in ((self.window['states'], 'active', False), (self.canvas, 'pid', 101),
                                  (self.canvas, 'owned', False), (self.canvas['states'], 'focused', False),
                                  (self.canvas, 'rect', [100, 100, 250, 300]), (vars(self.ctx), '_input_head', 1)):
            with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                held.deliver(self.ctx, 'op', 'Space', DRAG, True)
        for args in (('other', 'Space', DRAG, True), ('op', 'Alt', DRAG, True),
                     ('op', 'Shift', WHEEL, True), ('op', 'Ctrl', DRAG, False)):
            self.assertRaises(RecipeBlocked, held.deliver, self.ctx, *args)
        self.ctx._guard.side_effect = DriverFailed('covered')
        self.assertRaises(RecipeBlocked, held.deliver, self.ctx, 'op', 'Ctrl', WHEEL, True)
        self.display.assert_not_called()

    def test_no_press_if_window_changes_after_positioning(self):
        self.ctx.geometry.side_effect = [self.window, dict(self.window, window_id='456')]
        self.assertRaises(RecipeBlocked, held.deliver, self.ctx, 'op', 'Shift', DRAG, True)
        self.device.send.assert_not_called()
        self.assertTrue(self.ctx._input_poisoned)

    def test_interrupted_motion_never_reaches_an_oracle_or_replays(self):
        self.device.move.side_effect = [None, None, Stopped('deadline')]
        seen = Mock()
        with self.assertRaises(Stopped):
            editor._held(self.ctx, 'op', 'Space', lambda: None, lambda _: DRAG, seen)
        self.assertEqual(self.device.send.call_args_list, [
            call('Space', True), call(1, True), call(1, False), call('Space', False)])
        self.assertTrue(self.ctx._input_poisoned)
        seen.assert_not_called()

    def test_uncertain_down_and_lost_focus_release_in_reverse_order(self):
        for key, path, button in (('Ctrl', WHEEL, 4), ('Space', DRAG, 1),
                                  ('Shift', WHEEL, 5), ('Shift', DRAG, 1)):
            for stage in ('key', 'button', 'focus'):
                with self.subTest(key=key, stage=stage):
                    device = Mock()
                    if stage == 'focus':
                        def check(*args, require_focus=True):
                            if require_focus and call(button, True) in device.send.call_args_list:
                                raise RecipeBlocked('focus lost')
                        device.check.side_effect = check
                        error = RecipeBlocked
                    else:
                        device.send.side_effect = lambda code, down: self.interrupt(code, down, key if stage == 'key' else button)
                        error = KeyboardInterrupt
                    self.assertRaises(error, held._perform, self.ctx, device, key, path)
                    self.assertEqual(device.send.call_args_list, [call(key, True)] +
                                     ([] if stage == 'key' else [call(button, True), call(button, False)]) + [call(key, False)])
                    device.flush.assert_called_once()
                    device.check.assert_any_call(require_focus=False)
                    self.assertTrue(self.ctx._input_poisoned)

    @staticmethod
    def interrupt(code, down, which):
        if code == which and down:
            raise KeyboardInterrupt

    def test_cleanup_failure_preserves_the_interruption_and_records_failure(self):
        for kind in (Stopped, KeyboardInterrupt):
            for stage in ('send', 'flush', 'check'):
                with self.subTest(kind=kind, stage=stage):
                    ctx = NS(review=Mock(), note=Mock(), _input_poisoned=False)
                    device = Mock()
                    primary = kind('interrupted during motion')
                    device.move.side_effect = primary
                    failure = RecipeBlocked('cleanup refused')
                    if stage == 'send':
                        device.send.side_effect = [None, None, failure, failure, None]
                    elif stage == 'flush':
                        device.flush.side_effect = failure
                    else:
                        def check(*args, require_focus=True):
                            if not require_focus:
                                raise failure
                        device.check.side_effect = check
                    with self.assertRaises(kind) as caught:
                        held._perform(ctx, device, 'Ctrl', DRAG)
                    self.assertIs(caught.exception, primary)
                    self.assertTrue(ctx._input_poisoned)
                    self.assertEqual(device.send.call_args_list, [call('Ctrl', True), call(1, True)] +
                                     [call(1, False)] * (2 if stage == 'send' else 1) + [call('Ctrl', False)])
                    device.flush.assert_called_once()
                    ctx.note.assert_called_once()
                    self.assertIn('cleanup failed', ctx.note.call_args.args[0])

    def test_failed_cleanup_reporting_cannot_mask_deadline_or_reenable_input(self):
        primary = Stopped('deadline')
        self.device.move.side_effect = primary

        def flush():
            self.ctx._input_poisoned = False
            raise RecipeBlocked('flush failed')

        self.device.flush.side_effect = flush
        self.ctx.note.side_effect = OSError('note unavailable')
        with self.assertRaises(Stopped) as caught:
            held._perform(self.ctx, self.device, 'Ctrl', DRAG)
        self.assertIs(caught.exception, primary)
        self.assertTrue(self.ctx._input_poisoned)
        self.assertIn('cleanup failed', primary.__notes__[0])

    def test_failed_button_release_does_not_skip_key_release(self):
        def send(code, down):
            if code == 1 and not down:
                raise RecipeBlocked('button release failed')
        self.device.send.side_effect = send
        self.assertRaises(RecipeBlocked, held._perform, self.ctx, self.device, 'Space', DRAG)
        self.device.send.assert_called_with('Space', False)
        self.device.flush.assert_called_once()
        self.assertTrue(self.ctx._input_poisoned)

    def test_alarm_during_emergency_button_up_waits_for_key_up_and_flush(self):
        def alarm(*_):
            raise Stopped('deadline')
        def send(code, down):
            if code == 1 and not down:
                signal.raise_signal(signal.SIGALRM)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, alarm))
        self.device.send.side_effect = send
        with self.assertRaises(Stopped):
            with held.armed(self.ctx.review):
                held._release(self.ctx, self.device, ['Space', 1])
        self.assertEqual(self.device.method_calls, [call.send(1, False), call.send('Space', False), call.flush()])

    def test_unconfirmed_neutral_state_blocks_further_input(self):
        def check(point=None, key=None, button=None, *, require_focus=True):
            if point and key is None:
                raise RecipeBlocked('stuck key')
        self.device.check.side_effect = check
        self.assertRaises(RecipeBlocked, held._perform, self.ctx, self.device, 'Ctrl', WHEEL)
        self.assertTrue(self.ctx._input_poisoned)
        self.assertEqual(self.device.send.call_args_list[-2:], [call('Ctrl', False)] * 2)

    def cursor_setup(self):
        state = self.ctx.call.return_value
        state['view']['tool'] = 'blur'
        state['shapes'] = [dict(kind='blur')]
        return (1, 1, 0, 0, (0xff000000,)), (1, 1, 0, 0, (0xffffffff,))

    def test_cursor_omission_and_real_key_use_one_stationary_connection(self):
        move, draw = self.cursor_setup()
        self.assertRaises(RecipeBlocked, held.observe_cursor, self.ctx, 'op', DRAG[0], 'mark', modified=False)
        self.display.assert_not_called()
        self.ctx.red = True
        for modified, during in ((False, move), (True, draw)):
            self.device.reset_mock()
            self.device.cursor.side_effect = [move, move, during, during, move, move]
            result = held.observe_cursor(self.ctx, 'op', DRAG[0], 'mark', modified=modified)
            self.assertEqual(result, (move, during, move))
            self.device.watch_focus.assert_called_once()
            self.device.move.assert_not_called()
            self.assertEqual(self.device.send.call_args_list,
                             [call('Ctrl', True), call('Ctrl', False)] if modified else [])
            self.device.check.assert_any_call(require_focus=False)
            self.device.stationary.assert_called_with(DRAG[0], None)
            self.assertFalse(self.ctx._input_poisoned)

    def test_cursor_refuses_unfocused_canvas_and_wrong_mark(self):
        self.cursor_setup()
        with patch.dict(self.canvas['states'], focused=False):
            self.assertRaises(RecipeBlocked, held.observe_cursor, self.ctx, 'op', DRAG[0], 'mark', modified=True)
        self.ctx.call.return_value['shapes'] = []
        self.assertRaises(RecipeBlocked, held.observe_cursor, self.ctx, 'op', DRAG[0], 'mark', modified=True)
        self.display.assert_not_called()

    def test_cursor_lost_sample_and_uncertain_release_are_terminal(self):
        move, draw = self.cursor_setup()
        transparent = (1, 1, 0, 0, (0,))
        for samples in ([move, draw], [transparent, transparent], [Stopped('interrupted')], [draw, draw]):
            with self.subTest(samples=samples):
                self.ctx._input_poisoned = False
                self.device.reset_mock()
                self.device.cursor.side_effect = [move, move, *samples]
                if samples == [draw, draw]:
                    self.device.check.side_effect = [None, RecipeBlocked('Ctrl still down')]
                with self.assertRaises((RecipeBlocked, Stopped)):
                    held.observe_cursor(self.ctx, 'op', DRAG[0], 'mark', modified=True)
                self.assertEqual(self.device.send.call_args_list, [call('Ctrl', True), call('Ctrl', False)])
                self.device.flush.assert_called_once()
                self.assertTrue(self.ctx._input_poisoned)


class LineProof(unittest.TestCase):
    def draw(self, side, *, painted=None, reduced=False):
        # At 62.5% the two integer screen points map to (339.2, 19.2)
        # and (600, 139.2). The press is floored before snapping.
        width, height, zoom, x, y = (432, 300, 62.5, 339, 19) if reduced else (800, 400, 100, 340, 20)
        view = dict(fitted=True, zoomPercent=zoom, visibleRect=[0, 0, 640, 320], canvasSize=[width, height])
        canvas = dict(x=40, y=80, width=width, height=height)
        shape = {'kind': 'line', 'from': [x, y], 'to': [x + side, y + side], 'width': 4}
        ctx = NS(red=False, target=NS(physical=True), geometry=Mock(return_value=canvas), note=Mock(), wait=Mock())
        ctx.expect = lambda result, what: Context.expect(ctx, result, what)

        def pixel(point):
            a, b = point
            if 0 <= a - x <= (side if painted is None else painted) and abs((a - x) - (b - y)) <= 2:
                return (255, 0, 0)
            return editor._fixture_colour(a, b)

        image = NS(width=640, height=320, getpixel=pixel)
        states = [dict(view=view, shapes=[]), dict(view=view, shapes=[shape], canUndo=True)]
        with patch.object(held, 'deliver') as deliver, patch.multiple(
                editor, _tool=Mock(), _inspect=Mock(side_effect=states), _frame=Mock(),
                _marks_in_picture=Mock(return_value=image), _claim=Mock(return_value=nullcontext())):
            editor._line_with_shift(ctx, 'op', 'L')
        path = ((268, 142), (431, 217)) if reduced else ((460, 140), (720, 260))
        deliver.assert_called_once_with(ctx, 'op', 'Shift', path, True, recipe=held.LINE, line_zoom=zoom)

    def test_diagonal_must_preserve_the_drag_length_at_fit(self):
        for reduced, expected in ((False, 202), (True, 203)):
            self.draw(expected, reduced=reduced)
            for side in (190, expected - 1, expected + 1, 260):
                with self.subTest(reduced=reduced, side=side), self.assertRaisesRegex(RecipeFailed, 'pixels per axis'):
                    self.draw(side, reduced=reduced)

    def test_correct_shape_cannot_hide_a_short_or_overlong_export(self):
        for painted in (194, 214):
            with self.subTest(painted=painted), self.assertRaisesRegex(RecipeFailed, 'snapped endpoint'):
                self.draw(202, painted=painted)


class CursorProof(unittest.TestCase):
    def test_round_trip_focus_change_blocks_even_with_the_original_window_in_front(self):
        device = object.__new__(held._Display)
        device.display, device.focus, device.x11, device.check = None, 22, Mock(), Mock()
        device.watch_focus()
        device.x11.XCheckWindowEvent.return_value = 1
        self.assertRaises(RecipeBlocked, device.stationary, DRAG[0], 'Ctrl')
        device.check.assert_called_once_with(DRAG[0], 'Ctrl')

    def exercise(self, *, red=False, wrong=False, stuck=False, false_control=False):
        from tools.lab.map_suite import proof
        folder = self.enterContext(tempfile.TemporaryDirectory())
        recipe, = run.discover(held.CURSOR)
        ctx = NS(out=Path(folder) / 'trial', red=red, broken=red, recipe=recipe, note=Mock(), frame=Mock(),
                 drag=Mock(), wait=Mock(), break_here=Mock())
        ctx.blocked = lambda reason: Context.blocked(ctx, reason)
        ctx.expect = lambda result, what: Context.expect(ctx, result, what)
        if red:
            recipe.red(ctx)
        select, draw, move = [(1, 1, 0, 0, (pixel,)) for pixel in (0xffffffff, 0xff444444, 0xff333333)]
        samples = [select, draw, move]
        if red:
            samples.append((move, draw if false_control else move, move))
        samples.append((move, move if wrong else draw, draw if stuck else move))
        state = dict(shapes=[dict(kind='blur', rect=[340, 20, 260, 120])])

        def save(ctx, name, size, pixels):
            path = ctx.out / 'compared' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')

        with patch.object(held, 'observe_cursor', side_effect=samples), \
                patch.multiple(editor, _tool=Mock(), _point=Mock(return_value=DRAG[0]), _frame=Mock(),
                               _inspect=Mock(return_value=state), _pointer_picture=save):
            editor._checks_cursor(ctx, 'op')
        return proof.read(ctx.out)

    def test_cursor_proof_requires_drawing_then_restoration_and_keeps_the_miss(self):
        self.assertEqual(self.exercise()['shown'][0]['name'], 'editor.key-ctrl-cursor')
        result = self.exercise(red=True)
        self.assertEqual(result['missed'][0]['file'], 'compared/pointer-without-ctrl.png')
        self.assertEqual(result['shown'][0]['file'], 'compared/pointer-with-ctrl.png')
        self.assertEqual(result['missed'][0]['shown_by'], result['shown'][0]['shown_by'])
        self.assertRaises(RecipeFailed, self.exercise, wrong=True)
        self.assertRaises(RecipeFailed, self.exercise, stuck=True)
        self.assertRaises(RecipeBlocked, self.exercise, red=True, false_control=True)
