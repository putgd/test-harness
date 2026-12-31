"""Synthetic observations only. No desktop, subprocess, Wayland connection or OCR."""
import base64
from contextlib import nullcontext
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from PIL import Image

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import labwc_proof as labwc, proof
from tools.lab.surface_driver.recipes import text


def context():
    desktop = 'ubuntu-budgie-wayland'
    return SimpleNamespace(recipe=SimpleNamespace(name='text.three_ways'), desktop=desktop, package='deb',
                           host='container', placement='native', destination='local',
                           profile=dict(desktop=desktop, session='wayland', compositor=dict(kind='toplevel-pixels', qt_buffers=True)),
                           target=SimpleNamespace(buffer_witness=SimpleNamespace(display='/synthetic')))


class Identity(unittest.TestCase):
    def test_only_the_two_scoped_launch_commands_enable_the_gtk_socket(self):
        for mode, title in [('page', 'putgd synthetic fixture'), ('paste', 'putgd paste target')]:
            ctx = context()
            ctx.fixture, ctx.target.physical = Mock(), True
            ctx.wait = lambda predicate, *args, **kwargs: predicate()
            output = io.StringIO()
            ctx.shell = lambda *a: dict(returncode=0, stdout=output.getvalue())
            scope = Mock(ctx=ctx, root='/private')

            def launch(argv, name, environment):
                script, body = scope.write.call_args.args
                self.assertEqual(argv[:3], ['/usr/bin/python3', '-I', script])
                self.assertEqual(environment['GDK_BACKEND'], 'wayland')
                gi, repository = MagicMock(), MagicMock()
                repository.GLib.getenv.return_value = None
                repository.Gdk.Display.get_default.return_value = type('GdkWaylandDisplay', (Mock,), {})()
                repository.Gtk.Window.return_value.get_title.return_value = title
                with patch.dict(sys.modules, {'gi': gi, 'gi.repository': repository}), patch.object(sys, 'argv', argv[2:]), \
                        patch.dict(os.environ, environment), patch.object(sys, 'stdout', output), patch('socket.socket') as sock, \
                        patch('os.fstat', return_value=SimpleNamespace(st_ino=123)), patch('os.open', return_value=11):
                    sock.return_value.getsockopt.return_value = struct.pack('3i', 44, os.getuid(), 0)
                    sock.return_value.fileno.return_value = sock.return_value.detach.return_value = 7
                    exec(compile(body, script, 'exec'), {'__name__': '__main__'})
                    sock.return_value.connect.assert_called_once_with('/synthetic')
                    self.assertEqual(os.environ['WAYLAND_SOCKET'], '7')
                return dict(pid=os.getpid(), start='18')

            scope.launch.side_effect = launch
            with self.subTest(mode=mode), patch.object(labwc.Window, 'owner'):
                *_, window = proof._window(scope, mode)
                self.assertEqual((window.mode, window.link['peer']), (mode, 44))
                self.assertEqual(json.loads(output.getvalue())['inode'], 123)
                self.assertNotIn('windows', ctx.profile)

    def test_malformed_ready_titles_block_before_observing_a_window(self):
        ctx = context()
        ctx.fixture, ctx.target.physical = Mock(), True
        ctx.wait = lambda predicate, *args, **kwargs: predicate()
        scope = Mock(ctx=ctx, root='/private')
        for title in (None, 42, [], {}, 'putgd paste target', 'putgd synthetic fixture ' + 'a' * 24):
            ctx.shell = Mock(return_value=dict(returncode=0, stdout=json.dumps(dict(state='ready', title=title))))
            with self.subTest(title=title), patch.object(labwc, 'Window') as window:
                with self.assertRaisesRegex(RecipeBlocked, 'fixture identity'):
                    proof._window(scope, 'paste')
                window.assert_not_called()

    def test_local_container_profiles_without_toplevel_capture(self):
        self.assertTrue(labwc.enabled(context()))
        for updates in [
            dict(recipe=SimpleNamespace(name='pick_ruler.ruler_hotkey')),
            dict(recipe=SimpleNamespace(name='albums.private_item'), package='rpm',
                 desktop='fedora44-budgie-wayland', profile_desktop='fedora44-budgie-wayland'),
            dict(package='appimage'),
        ]:
            ctx = context()
            profile_desktop = updates.pop('profile_desktop', None)
            for field, value in updates.items():
                setattr(ctx, field, value)
            if profile_desktop is not None:
                ctx.profile['desktop'] = profile_desktop
            self.assertTrue(labwc.enabled(ctx))
        for field, value in [('recipe', None), ('recipe', SimpleNamespace(name=None)),
                             ('desktop', 'fedora44-budgie-wayland'), ('desktop', ''),
                             ('host', 'other'), ('placement', 'guest'), ('destination', 's3')]:
            ctx = context()
            setattr(ctx, field, value)
            self.assertFalse(labwc.enabled(ctx))
        for change in [dict(session='x11'), dict(scale=2), dict(desktop='ubuntu-budgie-x11'),
                       dict(compositor=dict(kind='toplevel-pixels')), dict(compositor=dict(kind='other', qt_buffers=True))]:
            ctx = context()
            ctx.profile.update(change)
            self.assertFalse(labwc.enabled(ctx))
        ctx = context()
        ctx.target.buffer_witness = None
        self.assertFalse(labwc.enabled(ctx))

    def test_the_launch_and_both_ends_of_the_connection_stay_pinned(self):
        argv = ['/usr/bin/python3', '-I', '/private/proof_windows.py', 'page', '/private/commands', '/private', 'labwc']
        link = dict(pid=27, peer=44, fd=7, inode=123, title='putgd synthetic fixture ' + 'a' * 24)
        with patch.object(labwc, 'Path') as paths, patch.object(labwc.os, 'readlink', return_value='socket:[123]') as fd, \
                patch.object(labwc, 'Client') as client:
            paths.return_value.samefile.return_value = True
            proc = paths.return_value.__truediv__.return_value
            proc.stat.return_value.st_uid = os.getuid()
            entry = proc.__truediv__.return_value
            entry.read_text.return_value = '27 (python3) S ' + '0 ' * 18 + '18'
            entry.read_bytes.return_value = os.fsencode('\0'.join(argv) + '\0')
            entry.samefile.return_value = True
            window = labwc.Window(context(), dict(pid=27, start='18'), argv, '/private.log', link, None, None)
            fd.assert_called()
            for field, value in [('pid', 28), ('inode', 124), ('inode', None), ('inode', '123'),
                                 ('inode', 123.5), ('inode', [123]), ('inode', {})]:
                with self.subTest(field=field, value=value), patch.dict(link, {field: value}), self.assertRaises(RecipeBlocked):
                    window.owner()
            with patch.dict(window.identity, start='19'), self.assertRaises(RecipeBlocked):
                window.owner()
            with patch.object(entry, 'samefile', return_value=False), self.assertRaises(RecipeBlocked):
                window.owner()
            with patch.object(entry, 'read_bytes', return_value=b'python3\0elsewhere\0'), self.assertRaises(RecipeBlocked):
                window.owner()
            client.return_value.sock.getsockopt.return_value = struct.pack('3i', 45, os.getuid(), 0)
            with self.assertRaisesRegex(RecipeBlocked, 'this labwc'):
                window.native()
            client.return_value.sock.close.assert_called_once()
            client.return_value.snapshot.assert_not_called()
            client.return_value.sock.getsockopt.return_value = struct.pack('3i', 44, os.getuid(), 0)
            common = dict(app_id='putgd-proof-page', title=link['title'])
            ext = dict(common, identifier='only')
            state = dict(common, activated=True, minimized=False, fullscreen=True)
            client.return_value.ext = {3: dict(current=ext, pending=ext)}
            client.return_value.wlr = {4: dict(current=state, pending=state)}
            self.assertEqual(window.native(), 'only')
            client.return_value.wlr[4]['pending'] = dict(state, activated=False)
            self.assertRaises(RecipeBlocked, window.native)

    def test_title_alone_never_identifies_the_active_owner(self):
        app, title = 'putgd-proof-page', 'synthetic instance'
        ext = dict(app_id=app, title=title, identifier='one')
        wlr = dict(app_id=app, title=title, activated=True, minimized=False, fullscreen=True)
        self.assertEqual(labwc.foreground([ext], [wlr], app, title, True), 'one')
        for windows, states in [([], [wlr]), ([ext], []), ([ext, ext], [wlr]), ([ext], [wlr, wlr]),
                                ([ext], [dict(wlr, minimized=True)]), ([ext], [dict(wlr, activated=False)]),
                                ([ext], [dict(wlr, fullscreen=False)]), ([dict(ext, title='other')], [wlr]),
                                ([ext], [dict(wlr, app_id='foreign')]), ([ext], [wlr, dict(activated=True)]),
                                ([ext, dict(ext, app_id='other', title='other')], [wlr])]:
            with self.subTest(windows=windows, states=states), self.assertRaises(RecipeBlocked):
                labwc.foreground(windows, states, app, title, True)


class SpotSignals(unittest.TestCase):
    def setUp(self):
        script = Path(proof.__file__).with_name('proof_windows.py')
        spec = importlib.util.spec_from_file_location('proof_windows_under_test', script)
        windows = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'gi': MagicMock(), 'gi.repository': MagicMock()}):
            spec.loader.exec_module(windows)
        windows.LABWC = True
        windows.Gdk.EventMask = SimpleNamespace(BUTTON_PRESS_MASK=1, POINTER_MOTION_MASK=2, ENTER_NOTIFY_MASK=4)
        windows.say = self.report = Mock()
        self.paste = windows.Paste('/private')
        self.text_window = self.paste.view.get_window(windows.Gtk.TextWindowType.TEXT)
        self.area = self.paste.area
        self.area.get_allocated_width.return_value = 560
        self.area.get_allocated_height.return_value = 32
        self.area.get_mapped.return_value = True
        self.area.get_scale_factor.return_value = 1
        display = self.area.get_display.return_value
        display.get_n_monitors.return_value = 1
        self.pointer = display.get_default_seat.return_value.get_pointer.return_value
        self.paste.window.is_active.return_value = True
        self.paste.view.has_focus.return_value = True
        self.paste.view.get_buffer.return_value.get_text.return_value = ''
        self.mark = bytes(range(48)).hex()
        windows.Spot(self.paste).show(dict(mark=self.mark, point=None))
        self.draw = dict(call.args for call in self.area.connect_after.call_args_list)['draw']

    def redraw(self, widget, signal):
        self.area.queue_draw.reset_mock()
        handler = dict(call.args for call in widget.connect.call_args_list)[signal]
        handler(widget, Mock())
        self.area.queue_draw.assert_called_once_with()
        self.report.reset_mock()
        self.draw(self.area, Mock())
        self.report.assert_called_once()
        return self.report.call_args.kwargs

    def test_enter_without_motion_and_late_text_focus_refresh_the_same_mark(self):
        self.area.add_events.assert_called_once_with(1 | 2 | 4)
        self.area.queue_draw.assert_called_once_with()
        self.paste.view.has_focus.return_value = False
        self.pointer.get_window_at_position.return_value = (None, 0, 0)
        self.draw(self.area, Mock())
        self.report.assert_called_once_with(state='mark', mark=self.mark, active=False, empty=True, pointer=False)
        self.pointer.get_window_at_position.return_value = (self.area.get_window(), 280, 16)
        entered = self.redraw(self.area, 'enter-notify-event')
        self.assertEqual(entered, dict(state='mark', mark=self.mark, active=False, empty=True, pointer=True))
        self.paste.view.has_focus.return_value = True
        self.assertEqual(self.redraw(self.paste.view, 'notify::has-focus'), dict(entered, active=True))
        self.paste.window.is_active.return_value = False
        self.assertEqual(self.redraw(self.paste.window, 'notify::is-active'), entered)

    def test_motion_coordinates_belong_only_to_the_window_under_the_pointer(self):
        area = self.area.get_window()
        view = self.text_window
        area.get_toplevel.return_value = view.get_toplevel.return_value = self.paste.window.get_window()
        # The view starts 32 pixels below the marker strip. Its (280, 16) is outside the strip.
        for under, x, expected in [(view, 280, False), (None, 280, False), (area, 283, False), (area, 282, True)]:
            with self.subTest(under=under, x=x):
                self.pointer.get_window_at_position.return_value = (under, x, 16)
                row = self.redraw(self.area, 'motion-notify-event')
                self.assertEqual(row, dict(state='mark', mark=self.mark, active=True, empty=True, pointer=expected))


def image(mark, point):
    screen = Image.new('RGB', (320, 200), 'white')
    tile = Image.frombytes('RGB', (8, 2), bytes.fromhex(mark)).resize((32, 8), Image.NEAREST)
    screen.paste(tile, (point[0] - 16, point[1] - 4))
    return screen


class Gestures(unittest.TestCase):
    def test_duplicate_occluded_and_old_pixels(self):
        mark = bytes(range(48)).hex()
        screen = image(mark, (81, 50))
        self.assertEqual(labwc.locate(screen, mark), (81, 50))
        self.assertIsNone(labwc.locate(screen, bytes(reversed(range(48))).hex()))
        screen.paste(screen.crop((65, 46, 97, 54)), (10, 9))
        with self.assertRaises(RecipeBlocked):
            labwc.locate(screen, mark)
        screen.putpixel((81, 50), (255, 255, 255))
        self.assertEqual(labwc.locate(screen, mark), (26, 13))
        screen.putpixel((26, 13), (255, 255, 255))
        self.assertIsNone(labwc.locate(screen, mark))

    def setup_window(self, mode, fault=None):
        ctx, signals = context(), dict(mark=[], pressed=[], pasted=[])
        self.inputs = []
        ctx.wait = self.wait
        point = (142, 60)

        def send(do, mark=None, **kwargs):
            if do == 'mark':
                ctx.screen = image(mark, point)
                signals['mark'].append(dict(mark=mark, active=fault != 'inactive', pointer=fault != 'pointer',
                                            empty=fault != 'previous paste'))

        def inject(action, guard):
            if fault == 'covered ' + action:
                ctx.screen.putpixel(point, tuple(255 - c for c in ctx.screen.getpixel(point)))
            if fault == 'active ' + action:
                window.native.return_value = 'replacement'
            if not guard(ctx.screen):
                raise RecipeBlocked('input withheld')
            self.inputs.append(action)
            mark = signals['mark'][-1]['mark']
            if action == 'click' and fault != 'delivery':
                signals['pressed'].append(dict(mark=mark))
            if action == 'Ctrl+V':
                signals['pasted'].append(dict(mark='old' if fault == 'old' else mark, kind='txt',
                                              path='/private/pasted-1.txt', count=1))

        def click(x, y, head, guard, button='left'):
            self.assertEqual((x, y, head), (*point, 0))
            inject('move' if button is None else 'click', guard)

        ctx.target.capture_image = lambda head: ctx.screen
        ctx.target.execute = Mock(return_value=dict(returncode=0, stdout=base64.b64encode(b'FIRST\nSECOND')))
        ctx.click_drawn = click
        ctx.key_drawn = lambda chord, head, guard: inject(chord, guard)
        with patch.object(labwc.Window, 'owner'):
            window = labwc.Window(ctx, {}, ['', '', '', mode], '', {}, send, signals.get)
        window.owner = Mock()
        window.native = Mock(return_value='original')
        return ctx, window, signals

    @staticmethod
    def wait(look, words, **kwargs):
        if value := look():
            return value
        raise RecipeFailed(words)

    def test_source_marker_and_hotkey_stay_above_the_region(self):
        ctx, window, signals = self.setup_window('page')
        page = SimpleNamespace(witness=window)
        ctx.text = SimpleNamespace(page=page)
        rect = [92, 108, 100, 42]
        text.click_page(ctx, page, rect)
        text.open_by(ctx, None, 'hotkey')
        self.assertEqual(self.inputs, ['move', 'click', text.CHORD])
        self.assertEqual(len({r['mark'] for r in signals['mark']}), 3)
        self.assertTrue(60 + 4 < rect[1] - text.EDGE)
        with self.assertRaises(RecipeBlocked):
            window.key(text.CHORD)

    def test_tray_can_raise_the_previous_paste_but_cannot_type_into_it(self):
        ctx, window, signals = self.setup_window('paste', 'previous paste')
        ctx.screen = Image.new('RGB', (320, 200), 'white')
        paste = SimpleNamespace(witness=window, up=Mock())
        rect = [92, 108, 100, 42]
        self.assertEqual(text.tray_reachable(ctx, rect, paste), rect)
        paste.up.assert_called_once_with()
        self.assertRaises(RecipeBlocked, window.click)
        self.assertEqual(self.inputs, ['move'])

    def test_red_changes_the_source_but_not_the_expected_paste(self):
        ctx, window, _ = self.setup_window('page')
        page = SimpleNamespace(witness=window, up=Mock(), show=Mock(return_value=[92, 108, 100, 42]))
        paste = SimpleNamespace(paste=lambda: '\n'.join(page.show.call_args.kwargs['lines']))
        ctx.fixture = {'proof-page': page, 'paste-target': paste}.__getitem__
        ctx.text, ctx.frame, ctx.note = SimpleNamespace(), Mock(), Mock()
        ctx.broken, ctx.recipe.red = True, text._change_page
        lines = ['FIRST 1234', 'SECOND 5678']
        with patch.object(text, 'fresh_lines', return_value=lines), patch.object(text, 'sentinel', return_value=b'before'), \
                patch.object(text.selectors, '_portal_scope', return_value=nullcontext()), patch.object(text, 'select') as select, \
                patch.object(text, 'clipboard', return_value=b'after') as reader:
            got, wrong = text._copy_and_paste(ctx, None, 'hotkey')
        reader.assert_called_once_with(None)
        select.assert_called_once_with(ctx, ctx.text.rect, page)
        self.assertEqual(self.inputs, ['move', 'click', text.CHORD])
        self.assertTrue(wrong(got))
        self.assertEqual(wrong('FIRST 1234\nSECOND 5678'), [])
        self.assertTrue(wrong('FIRST 1234 SECOND 5678'))

    def test_separate_paste_has_its_own_click_and_fresh_key_guard(self):
        for fault, expected in [(None, ['move', 'click', 'Ctrl+V']), ('inactive', []), ('pointer', ['move']),
                                ('covered click', ['move']), ('active click', ['move']), ('delivery', ['move', 'click']),
                                ('covered Ctrl+V', ['move', 'click']), ('active Ctrl+V', ['move', 'click']),
                                ('old', ['move', 'click', 'Ctrl+V'])]:
            with self.subTest(fault=fault):
                ctx, window, signals = self.setup_window('paste', fault)
                with patch.object(proof, '_window', return_value=('/private', signals.get, window.send, window)):
                    paste = proof.paste_target(SimpleNamespace(ctx=ctx))
                if fault:
                    self.assertRaises(RecipeBlocked, paste.paste)
                    ctx.target.execute.assert_not_called()
                else:
                    self.assertEqual(paste.paste(), 'FIRST\nSECOND')
                self.assertEqual(self.inputs, expected)
