"""Synthetic observations only. No desktop, subprocess, Wayland connection or OCR."""
import base64
from contextlib import nullcontext
import io
import json
import os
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

    def test_one_recipe_on_one_local_profile_without_toplevel_capture(self):
        self.assertTrue(labwc.enabled(context()))
        for field, value in [('recipe', SimpleNamespace(name='text.copy_image')), ('recipe', None),
                             ('desktop', 'fedora44-budgie-wayland'), ('package', 'appimage'),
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
            for field, value in [('pid', 28), ('inode', 124)]:
                with patch.dict(link, {field: value}), self.assertRaises(RecipeBlocked):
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
