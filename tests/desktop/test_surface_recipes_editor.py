"""The editor checks break several things in turn: what a failure run may count as missed, and when it is no failure at all."""
import base64
import contextlib
import fnmatch
import inspect
import io
import json
import os
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.map_suite import proof
from tools.lab.surface_driver.api import REGISTRY, Context, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver import editor_input, hidden_data, probe
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.recipes import agents, albums, editor, links, settings_folders, text
from tools.lab.surface_driver.recipes.selectors import _broken, _each, _in_turn

NAME, WORDS = 'editor.apply-crop', 'the picture is cut'


class Turns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cut = False
        self.ctx = SimpleNamespace(out=Path(folder.name) / 'run', red=True, broken=False, frames=[], expect=self.expect, break_here=self.break_here,
                                   wait=None, recipe=SimpleNamespace(interactions=(NAME,), checks=(), red=_in_turn))

    def expect(self, condition, what, issue=None):
        if not condition:
            error = RecipeFailed(what)
            error.expected = True
            raise error

    def break_here(self):
        if self.ctx.red and not self.ctx.broken:
            self.ctx.recipe.red(self.ctx)
            self.ctx.broken = True

    def seen(self, words=WORDS):
        with editor._claim(self.ctx, NAME, words, None):
            self.ctx.expect(self.cut, words)

    def missed(self):
        return [part['shown_by'] for part in proof.read(self.ctx.out)['missed']]

    def press(self):
        self.cut = True

    def test_only_what_is_broken_at_that_moment_is_missed(self):
        _each(self.ctx, self.press, self.seen)
        self.assertEqual(self.missed(), [WORDS])
        self.cut = False        # put.gd itself goes wrong at the next step, which nobody has broken
        with self.assertRaisesRegex(RecipeBlocked, 'nothing was broken at this moment'):
            self.seen('the saved picture is cut too')
        self.assertEqual(self.missed(), [WORDS])

    def test_a_press_that_does_nothing_by_itself_ends_the_failure_run(self):
        with self.assertRaisesRegex(RecipeBlocked, 'nothing was broken at this moment'):
            _each(self.ctx, lambda: None, self.seen)

    def test_the_words_of_the_proof_are_in_the_answer_too(self):
        """A pass counts only when the words somebody signs were tested, and are not just the name of a picture."""
        said = []
        self.ctx.expect = lambda condition, what, issue=None: (self.expect(condition, what), said.append(what))
        with editor._says(self.ctx, WORDS):
            self.ctx.expect(True, 'every pixel is black')
        self.assertIn(WORDS, said)
        with self.assertRaisesRegex(RecipeFailed, '^' + WORDS + ': every pixel is black$') as caught, editor._says(self.ctx, WORDS):
            self.ctx.expect(False, 'every pixel is black')
        self.assertTrue(caught.exception.expected)

    def test_a_file_with_hidden_words_is_missed_by_the_words_of_the_proof(self):
        clean = io.BytesIO()
        picture = Image.new('RGB', (8, 8))
        picture.save(clean, 'PNG')
        files = {'good': clean.getvalue(), 'original': hidden_data.hide(picture)}
        said, seen = [], {}
        self.ctx.expect = lambda condition, what, issue=None: (self.expect(condition, what), said.append(what))
        self.ctx.shell = lambda command: dict(returncode=0, stdout=base64.b64encode(files[command.split()[-1]]).decode())
        editor._nothing_hidden(self.ctx, 'good', WORDS, seen)
        self.assertIn(WORDS, said)
        self.assertEqual(seen['besides the picture it has'], [])
        with self.assertRaisesRegex(RecipeFailed, '^' + WORDS + ': it has the words of the comment'):
            editor._nothing_hidden(self.ctx, 'original', WORDS, seen)
        self.assertTrue(seen['besides the picture it has'])

    def test_a_save_that_fails_is_not_the_break(self):
        def saved():
            with editor._claim(self.ctx, NAME, WORDS, None), editor._whole(self.ctx):
                self.ctx.expect(False, 'the picture was uploaded')
        with self.assertRaisesRegex(RecipeBlocked, 'this step was not broken'):
            _broken(self.ctx, lambda ctx: None, saved)
        self.assertEqual(self.missed(), [])

    def test_every_check_that_breaks_several_things_ends_with_all_of_them(self):
        """selectors.recipe refuses a failure run that stops before _tell."""
        found = [r.function for r in REGISTRY if r.function.__module__ == editor.__name__ and r.red is _in_turn]
        self.assertGreater(len(found), 10)
        for check in found:
            self.assertTrue(hasattr(check, '__wrapped__'), check.__name__)
            self.assertRegex(inspect.getsource(check), r'_tell\(ctx\)|_asked_edit\(', check.__name__)

    def test_each_test_keeps_what_it_saw_and_the_failure_what_was_broken(self):
        """The good state comes after the broken one, so without a name of its own the failure would keep a good picture too."""
        frames = self.ctx.out / 'frames'
        frames.mkdir(parents=True)
        def frame(label, window=None):
            path = frames / ('%02d-%s.png' % (len(self.ctx.frames), label))
            path.write_text('cut' if self.cut else 'whole')
            self.ctx.frames.append(SimpleNamespace(label=label, path='frames/' + path.name))
        self.ctx.frame, self.ctx.target = frame, SimpleNamespace(root='/private/run-1')
        self.ctx.evidence = SimpleNamespace(redactor=SimpleNamespace(text=lambda words: words))
        def pictured():
            with editor._pictured(self.ctx, NAME, WORDS, 'applied'):
                self.ctx.expect(self.cut, WORDS)
        def written():
            with editor._read(self.ctx, NAME, 'the path is copied', 'copied.json') as read:
                read['the clipboard'] = '/private/run-1/copy.png' if self.cut else 'other'
                self.ctx.expect(self.cut, 'the path is copied')
        for red in (True, False):
            with self.subTest(red=red):
                self.ctx.red, self.ctx.broken, self.cut, self.ctx._missed = red, False, False, None
                _each(self.ctx, self.press, pictured)
                self.cut = False
                _each(self.ctx, self.press, written)
                kept = {kind: {part['shown_by']: (self.ctx.out / part['file']).read_text() for part in parts} for kind, parts in proof.read(self.ctx.out).items()}
                self.assertEqual(kept['shown'], {WORDS: 'cut', 'the path is copied': '{\n "the clipboard": "RUN/copy.png"\n}\n'})
                self.assertEqual(kept['missed'], {WORDS: 'whole', 'the path is copied': '{\n "the clipboard": "other"\n}\n'})

    def test_a_normal_run_only_fails(self):
        self.ctx.red = False
        with self.assertRaises(RecipeFailed):
            self.seen()
        self.assertEqual(self.missed(), [WORDS])

    def test_a_break_made_with_undo_is_taken_back_with_redo(self):
        steps = ['drawn', 'nudged', 'coloured']
        self.ctx._shown = 3
        def step(by):
            return lambda ctx: setattr(ctx, '_shown', max(0, min(3, ctx._shown + by)))
        shown = lambda ctx, op: {'shapes': steps[:ctx._shown]}
        def seen():
            with editor._claim(self.ctx, NAME, WORDS, None):
                self.ctx.expect(self.ctx._shown == 3, WORDS)
            return 'seen'
        with mock.patch.multiple(editor, _inspect=shown, _undone=step(-1), _redone=step(1)):
            self.assertEqual(editor._broken_and_back(self.ctx, 'op', seen, breaks=editor._undone), 'seen')
        self.assertEqual(self.missed(), [WORDS])

    def held(self, notices):
        """A drag with Ctrl held, in an editor that notices the key or doesn't: how many marks are there, and what the drag did each time."""
        marks, keys, drags = ['first'], [], []
        @contextmanager
        def held_keys(key):
            keys.append(key)
            yield
            keys.clear()
        def drag(start, end):
            self.assertEqual((start, end), ((10, 10), (25, 20)))
            drags.append(bool(keys))
            if keys or not notices:
                marks.append('second')
            else:
                marks[0] = 'moved'
        def seen(at):
            with editor._claim(self.ctx, NAME, WORDS, None):
                self.ctx.expect(marks == ['first', 'second'], WORDS)
        self.ctx.held_keys = held_keys
        self.ctx.target = SimpleNamespace(physical=None)
        self.ctx.host, self.ctx.drag = 'guest', drag
        with mock.patch.multiple(editor, _inspect=lambda ctx, op: {'shapes': list(marks)}, _undone=lambda ctx: marks.__setitem__(slice(None), ['first'])):
            editor._held(self.ctx, 'op', 'Ctrl', lambda: None, lambda _: ((10, 10), (25, 20)), seen)
        return marks, drags

    def test_a_drag_with_a_key_is_first_made_without_it(self):
        self.assertEqual(self.held(True), (['first', 'second'], [False, True]))
        self.assertEqual(self.missed(), [WORDS])

    def test_a_drag_that_does_the_same_without_the_key_ends_the_failure_run(self):
        with self.assertRaisesRegex(RecipeBlocked, 'the check says yes without the key'):
            self.held(False)

    def test_an_ordinary_run_makes_the_drag_once(self):
        self.ctx.red = False
        self.assertEqual(self.held(True), (['first', 'second'], [True]))


class ShiftControls(unittest.TestCase):
    """Run the red comparisons against synthetic exports and a movable viewport."""
    diagonal = 'with Shift the line in the saved picture runs at exactly 45 degrees'
    horizontal = 'Shift and the wheel move the picture to the side'

    def trial(self, name, zoom, rect):
        from tools.lab.surface_driver.context import DriverContext
        ctx = Context()
        ctx.recipe, = [r for r in REGISTRY if r.name == name]
        ctx.host, ctx.red, ctx.broken = 'container', True, False
        ctx.break_here = lambda: DriverContext.break_here(ctx)
        ctx.out = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'run'
        (ctx.out / 'compared').mkdir(parents=True)
        ctx.frames, ctx.events = [], []
        ctx.note, ctx.use_catalog = mock.Mock(), mock.Mock()
        ctx.geometry = lambda role: dict(x=0, y=0, width=640, height=400)
        ctx.wait = lambda predicate, what, timeout=10, interval=.2: ctx.expect(predicate(), what)
        view = dict(zoomPercent=zoom, fitted=zoom == 100, visibleRect=rect, canvasSize=[640, 400])
        ctx.state = dict(view=view, shapes=[], canUndo=True)
        ctx.call = lambda method, params: ctx.state
        ctx.image = Image.new('RGB', (640, 320))
        for x, y in ((0, 0), (320, 0), (0, 160), (320, 160)):
            ctx.image.paste(editor._fixture_colour(x, y), (x, y, x + 320, y + 160))

        def screen(head=0):
            x, y, w, h = view['visibleRect']
            return ctx.image.crop((x, y, x + w, y + h)).resize((640, 400), Image.Resampling.NEAREST)

        def frame(label, **kwargs):
            path = f'frame-{len(ctx.frames)}.png'
            screen().save(ctx.out / path)
            ctx.frames.append(SimpleNamespace(label=label, path=path))

        ctx.target = SimpleNamespace(physical=False, capture_image=screen)
        ctx.evidence = SimpleNamespace(frame=lambda image, path: image.save(path))
        ctx.frame = frame
        return ctx

    def line(self, ctx, fault=None):
        shapes = ctx.state['shapes']

        def drag(target, op, key, path, modified, *, recipe, line_zoom):
            self.assertEqual((recipe, key, line_zoom, path), (editor_input.LINE, 'Shift', 100, ((340, 60), (600, 180))))
            self.assertFalse(shapes)
            ctx.events.append('shift' if modified else 'control')
            shapes.append({'kind': 'line', 'from': [340, 20], 'to': [542, 222] if modified else [600, 140],
                           'width': 12 if fault == 'diagonal' else 4})

        def saved(*args):
            shape, = shapes
            image = ctx.image.copy()
            pen = ImageDraw.Draw(image)
            pen.line([tuple(shape['from']), tuple(shape['to'])], fill='white', width=shape['width'])
            if fault == 'background':
                pen.point((0, 0), fill='white')
            if fault == 'diagonal':
                # Contaminate every diagonal sample but keep the two ends equally wide.
                pen.point([(340 + n, 20 + n) for n in range(6, 186, 6)], fill='white')
                pen.point([(600 - n, 140 - n) for n in range(6, 49, 6)], fill='white')
            return image

        def undo(key):
            self.assertEqual(key, 'Ctrl+Z')
            ctx.events.append('undo')
            if fault == 'interrupted':
                raise Stopped('interrupted undo')
            if fault != 'stuck':
                shapes.clear()

        ctx.keys = undo
        ctx.break_here()
        with mock.patch.object(editor_input, 'deliver', drag), \
                mock.patch.multiple(editor, _tool=mock.Mock(), _frame=mock.Mock(), _saved=saved):
            editor._line_with_shift(ctx, 'op', 'L')

    def test_line_misses_the_diagonal_then_undoes_and_repeats_with_shift(self):
        ctx = self.trial(editor_input.LINE, 100, [0, 0, 640, 320])
        self.line(ctx)
        self.assertEqual(ctx.events, ['control', 'undo', 'shift'])
        self.assertEqual(ctx._missed, [self.diagonal])
        self.assertEqual(proof.read(ctx.out), {
            'missed': [dict(name='editor.tool-line', shown_by=self.diagonal, file='compared/without-shift.png')],
            'shown': [dict(name='editor.tool-line', shown_by=self.diagonal, file='compared/with-shift.png')]})

    def test_bad_control_or_failed_undo_stops_before_the_shift_drag(self):
        for fault, error, message, undo_attempted in (
                ('diagonal', RecipeBlocked, 'check says yes without Shift', False),
                ('background', RecipeFailed, 'rest of the picture is untouched', False),
                ('stuck', RecipeFailed, 'undo takes that line away', True),
                ('interrupted', Stopped, 'interrupted undo', True)):
            with self.subTest(fault=fault):
                ctx = self.trial(editor_input.LINE, 100, [0, 0, 640, 320])
                with self.assertRaisesRegex(error, message):
                    self.line(ctx, fault)
                self.assertEqual(ctx.events, ['control', 'undo'] if undo_attempted else ['control'])
                self.assertEqual(ctx._missed, [self.diagonal] if undo_attempted else [])
                if not undo_attempted:
                    self.assertFalse(proof.read(ctx.out)['missed'])
                if fault != 'diagonal':
                    self.assertFalse(proof.read(ctx.out)['shown'])

    def pan(self, ctx, fault=None):
        view = ctx.state['view']

        def move(dx, dy):
            x, y, w, h = view['visibleRect']
            view['visibleRect'] = [x + dx, y + dy, w, h]

        def step(action):
            ctx.events.append((action, view['visibleRect']))
            if fault == 'interrupt ' + action:
                raise Stopped(fault)

        def scroll(x, y, clicks):
            if clicks == 2:
                step('restore')
                move(0, -15 if fault == 'short restore' else -16)
            else:
                move(0, {-2: 16, 3: -24}[clicks])

        def wheel(target, op, key, path, modified, *, recipe):
            self.assertEqual((recipe, key, path), (editor_input.PAN, 'Shift', ((322, 202),)))
            step('shift' if modified else 'control')
            if modified and fault != 'vertical shift':
                move(16, 0)
            else:
                move(8 if fault == 'mixed axes' else 0, 16)

        ctx.drag = lambda start, end, button: move(-20, -15)
        ctx.scroll, ctx.shell = scroll, mock.Mock()
        with mock.patch.multiple(editor_input, prepare=mock.Mock(), deliver=wheel), \
                mock.patch.multiple(editor, _session=lambda _: contextlib.nullcontext('op'),
                                    _tool=mock.Mock(), _view=mock.Mock()):
            editor.mouse_pan(ctx)

    def test_pan_misses_both_omissions_and_restarts_at_the_same_place_with_shift(self):
        ctx = self.trial(editor_input.PAN, 400, [240, 110, 160, 100])
        with self.assertRaisesRegex(RecipeFailed, '5 left out or broken in turn'):
            self.pan(ctx)
        self.assertIs(ctx._told, ctx.recipe)
        self.assertEqual(ctx.events, [('control', [220, 87, 160, 100]), ('restore', [220, 103, 160, 100]),
                                      ('shift', [220, 87, 160, 100])])
        self.assertEqual(ctx.state['view']['visibleRect'], [236, 87, 160, 100])
        receipts = proof.read(ctx.out)
        missed = [p['file'] for p in receipts['missed'] if p['shown_by'] == self.horizontal]
        shown, = [p['file'] for p in receipts['shown'] if p['shown_by'] == self.horizontal]
        control, = [f.path for f in ctx.frames if f.label.endswith('-without-shift')]
        self.assertEqual(ctx._missed.count(self.horizontal), 2)
        self.assertEqual(len(set(missed)), 2)
        self.assertIn(control, missed)
        self.assertNotIn(shown, missed)

    def test_pan_refuses_bad_motion_or_interruption_before_claiming_horizontal_movement(self):
        for fault, message, steps in (
                ('mixed axes', 'without Shift the same wheel moves only down', 1),
                ('interrupt control', 'interrupt control', 1),
                ('short restore', 'wheel up restores the control starting point', 2),
                ('interrupt restore', 'interrupt restore', 2),
                ('vertical shift', self.horizontal, 3)):
            with self.subTest(fault=fault):
                ctx = self.trial(editor_input.PAN, 400, [240, 110, 160, 100])
                with self.assertRaisesRegex(RecipeBlocked, message):
                    self.pan(ctx, fault)
                self.assertIsNone(getattr(ctx, '_told', None))
                self.assertEqual([action for action, _ in ctx.events], ['control', 'restore', 'shift'][:steps])
                self.assertEqual(ctx._missed.count(self.horizontal), steps - 1)
                self.assertFalse(any(p['shown_by'] == self.horizontal for p in proof.read(ctx.out)['shown']))


class Pictures(unittest.TestCase):
    """What the editor checks read from a saved picture and from the screen."""
    def fixture(self):
        def expect(condition, what, issue=None):
            if not condition:
                raise RecipeFailed(what)
        image = Image.new('RGB', (640, 320))
        image.putdata([editor._fixture_colour(x, y) for y in range(320) for x in range(640)])
        return SimpleNamespace(note=lambda text: None, expect=expect), image, ImageDraw.Draw(image)

    def test_a_line_has_no_head_and_no_gap(self):
        ctx, image, draw = self.fixture()
        shape = {'from': [340, 20], 'to': [600, 140], 'width': 4}
        draw.line((340, 20, 600, 140), fill='white', width=4)
        editor._still_there(ctx, 'line', shape, image)
        with self.assertRaisesRegex(RecipeFailed, 'its head where the drag ended'):
            editor._still_there(ctx, 'arrow', shape, image)
        gap = image.copy()
        gap.paste(editor._fixture_colour(470, 80), (455, 60, 485, 100))
        with self.assertRaisesRegex(RecipeFailed, 'no gap'):
            editor._still_there(ctx, 'line', shape, gap)
        draw.polygon([(600, 140), (582, 141), (589, 126)], fill='white')
        with self.assertRaisesRegex(RecipeFailed, 'same width'):
            editor._still_there(ctx, 'line', shape, image)

    def test_a_pen_stroke_goes_where_the_pointer_went(self):
        way = ((340, 30), (470, 140), (600, 30))
        for drawn, wrong in ((way, None), ((way[0], way[2]), 'follows'), ((*way, way[0]), 'short cut'), ((way[0], (457, 129), (483, 129), way[2]), 'corner')):
            ctx, image, draw = self.fixture()
            draw.line(drawn, fill='white', width=4)
            if wrong:
                with self.assertRaisesRegex(RecipeFailed, wrong):
                    editor._followed(ctx, image, way)
            else:
                editor._followed(ctx, image, way)

    def canvas(self, width, height, shown, told):
        """What _view_on_screen says about a canvas of this size that shows the picture at SHOWN percent, while the editor TOLD another."""
        ctx, image, _ = self.fixture()

        def at(percent):
            scale = percent / 100
            wide, high = min(640, width / scale), min(320, height / scale)
            return scale, (320 - wide / 2, 160 - high / 2, wide, high)
        scale, _ = at(shown)
        screen = Image.new('RGB', (width, height), (9, 9, 9))
        screen.paste(image.resize((round(640 * scale), round(320 * scale)), Image.NEAREST), (round(width / 2 - 320 * scale), round(height / 2 - 160 * scale)))
        ctx.geometry = lambda control: {'x': 0, 'y': 0, 'width': width, 'height': height}
        ctx.target = SimpleNamespace(capture_image=lambda head: screen)
        ctx.break_here = lambda: None

        def blocked(why, issue=None):
            raise RecipeBlocked(why)
        ctx.blocked = blocked
        view = {'zoomPercent': told, 'visibleRect': at(told)[1]}
        return ctx, mock.patch.object(editor, '_inspect', lambda ctx, op: {'view': view})

    def test_a_zoom_is_told_by_the_corners_and_not_by_the_middle(self):
        for size, shown, told, away in (((1560, 860), 200, 200, 'corner'), ((1560, 860), 250, 250, 'edge'), ((1560, 860), 50, 50, 'corner'), ((560, 420), 100, 200, None)):
            ctx, view = self.canvas(*size, shown, told)
            with view:
                editor._view_on_screen(ctx, 1, 'the picture', away=away)     # the last one is #3167: the middle alone says yes to a wrong zoom
        for size, shown, told, away in (((1560, 860), 100, 200, 'corner'), ((1560, 860), 200, 250, 'edge')):
            ctx, view = self.canvas(*size, shown, told)
            with view, self.assertRaisesRegex(RecipeFailed, 'the picture'):
                editor._view_on_screen(ctx, 1, 'the picture', away=away)
        ctx, view = self.canvas(560, 420, 200, 200)
        with view, self.assertRaisesRegex(RecipeBlocked, 'too small'):
            editor._view_on_screen(ctx, 1, 'the picture', away='corner')

    def test_an_arrow_has_its_head_where_the_drag_ended(self):
        ctx, image, draw = self.fixture()
        draw.line((340, 20, 590, 135), fill='white', width=4)
        draw.polygon([(600, 140), (582, 141), (589, 126)], fill='white')
        start, end = [340, 20], [600, 140]
        editor._still_there(ctx, 'arrow', {'from': start, 'to': end, 'width': 4}, image)
        with self.assertRaisesRegex(RecipeFailed, 'where the drag ended'):
            editor._still_there(ctx, 'arrow', {'from': end, 'to': start, 'width': 4}, image)

    def test_a_control_is_found_by_what_it_says_only_where_no_names_are_given(self):
        rows = [{'name': 'Undo', 'objectName': ''}, {'name': 'Discard\u2026', 'objectName': ''}]
        ctx = SimpleNamespace(accessible=lambda query: rows)
        self.assertIs(editor._on_screen(ctx, 'editorCancel'), rows[1])
        self.assertIsNone(editor._on_screen(ctx, 'selectAffectedText'))
        rows[0]['objectName'] = 'editorUndo'
        self.assertIsNone(editor._on_screen(ctx, 'editorCancel'))


    def test_mint_finds_the_banner_by_what_a_screen_reader_calls_it(self):
        texts = tomllib.loads((Path(__file__).resolve().parents[2] / 'src/strings/en/editor.toml').read_text())['editor']['editor_window']
        rows = [{'name': 'Edit image', 'objectName': ''}, {'name': texts['upload_failed']['text'], 'objectName': '', 'text': 'Edited image is 293.0 KB'}]
        self.assertIs(editor._on_screen(SimpleNamespace(accessible=lambda query: rows), 'editorPreparationReason'), rows[1])


class LookField(unittest.TestCase):
    """The words in the Look field are compared, on a light and on a dark theme."""
    def ink(self, word, paper, pen, left=8):
        image = Image.new('RGB', (180, 24), paper)
        ImageDraw.Draw(image).text((left, 6), word, fill=pen)
        return editor._ink(image)

    def test_light_and_dark(self):
        for paper, pen in (((250, 250, 250), (30, 30, 30)), ((35, 38, 41), (239, 240, 241))):
            with self.subTest(paper=paper):
                chosen = self.ink('Aurora', paper, pen)
                self.assertTrue(editor._same_words(chosen, self.ink('Aurora', paper, pen)))
                self.assertTrue(editor._same_words(chosen, self.ink('Aurora', paper, pen, left=9)))
                for other in ('', 'Custom', 'Sunset'):
                    self.assertFalse(editor._same_words(chosen, self.ink(other, paper, pen)), other)
                self.assertFalse(editor._same_words(self.ink('', paper, pen), self.ink('', paper, pen)))


class MintEditorControls(unittest.TestCase):
    def test_blur_style_does_not_also_match_the_blur_tool(self):
        from tools.lab.surface_driver.context import DriverContext
        ctx = DriverContext.__new__(DriverContext)
        ctx.profile = load_profile('mint-cinnamon-x11')
        ctx._probe = lambda kind, query: probe.control_geometry(query)
        candidate = {'name': 'blurStyleBlur', 'text': 'Blur', 'accessibleNames': ['Blur style: blur'], 'class': 'QToolButton'}
        tool = dict(name='Blur', role='check box', window='Edit image', pid=7, owned=True, objectName='',
                    visible=True, showing=True, enabled=True, popup=False, rect=[520, 64, 84, 36])
        style = dict(tool, name='Blur style: blur', rect=[676, 370, 60, 32])
        rows = [tool, style, dict(style, role='label')]

        def accessible(query, detail):
            return [row for row in rows if probe.matches(row, query)]

        def find():
            return ctx._live_control('blurStyleBlur', 'editor', {'pid': 7}, [candidate])

        with mock.patch.object(probe, 'accessible', accessible):
            self.assertIs(find(), style)
            rows.remove(style)
            with self.assertRaisesRegex(RuntimeError, '0 matches'):
                find()
            rows.extend([style, dict(style)])
            with self.assertRaisesRegex(RuntimeError, '2 matches'):
                find()

    def test_local_preparation_banner_uses_the_archive_failure_name_without_object_ids(self):
        ctx = Context()
        rows = [dict(name='Upload failed'), dict(name='Save a copy failed')]
        ctx.accessible = lambda query: rows
        self.assertIsNone(editor._local_preparation_banner(ctx))
        rows.append(dict(name='Save failed'))
        self.assertIs(editor._local_preparation_banner(ctx), rows[-1])

    def test_only_the_local_archive_button_can_finish_the_local_edit(self):
        ctx = Context()
        ctx.geometry = lambda window: dict(x=0, y=0, width=900, height=620, pid=7)
        ctx.note, ctx.click_at = mock.Mock(), mock.Mock()
        button = dict(name='Keep in archive', role='push button', pid=7, owned=True, visible=True, showing=True,
                      enabled=True, popup=False, rect=[728, 576, 156, 36])
        rows = [dict(button, name=name) for name in ('Upload', 'Save a copy…', 'Save to the local archive')]
        rows.extend([dict(button, role='label'), dict(button, enabled=False), dict(button, pid=8), dict(button, showing=False)])
        ctx.accessible = lambda query: [row for row in rows if probe.matches(row, query)]
        with self.assertRaises(RecipeBlocked):
            editor._keep_in_archive(ctx)
        rows.extend([button, dict(button)])
        with self.assertRaises(RecipeBlocked):
            editor._keep_in_archive(ctx)
        ctx.click_at.assert_not_called()
        rows.pop()
        editor._keep_in_archive(ctx)
        ctx.click_at.assert_called_once_with(806, 594, head=0)


class Names(unittest.TestCase):
    def test_mint_finds_a_button_whatever_it_says_now(self):
        """Mint's Qt gives no object names, and one catalog picture knows one state of a control only."""
        names = load_profile('mint-cinnamon-x11')['control_names']
        texts = tomllib.loads((Path(__file__).resolve().parents[2] / 'src/strings/en/editor.toml').read_text())['editor']['editor_window']
        for control, kind, role, says in (('editorCancel', 'QPushButton', 'push button', ('Cancel', 'Discard…')),
                                          ('editorStyleLook', 'QComboBox', 'combo box', ('Graphite', 'Paper', 'Amber', 'Clear')),
                                          ('editorStylePaddingSmall', 'QToolButton', 'check box', ('Padding: small',)),
                                          ('blurStyleBlur', 'QToolButton', 'check box', (texts['blur_style_blur']['text'],)),
                                          ('blurStylePixelate', 'QToolButton', 'check box', (texts['blur_style_pixelate']['text'],))):
            candidate = {'name': control, 'class': kind, 'accessibleNames': names[control]}
            for words in says:
                self.assertEqual(probe.selector_matches({'objectName': '', 'name': words, 'role': role}, control, [candidate]), 1, words)

    def test_budgie_on_x11_knows_the_same_words(self):
        """The same Qt draws the same editor there; only its windows and its panel are Budgie's own."""
        names, budgie = load_profile('mint-cinnamon-x11')['control_names'], load_profile('ubuntu-budgie-x11')
        self.assertEqual({name: budgie['control_names'].get(name) for name in names}, names)
        self.assertEqual(budgie['windows'], load_profile('fedora-budgie-wayland')['windows'])
        # A slider and the number beside it have the same words there: only the number takes typed text.
        for desktop in ('ubuntu-gnome-x11', 'ubuntu-budgie-x11'):
            for control in ('blurStrengthValue', 'textSize'):
                self.assertEqual(load_profile(desktop)['live_controls'][control], load_profile('mint-cinnamon-x11')['live_controls'][control])

    def test_keyboard_help_is_a_button_by_its_new_name_too(self):
        """Newer desktops call the role "button"."""
        for role in ('push button', 'button', 'toggle button', 'check box'):
            node = {'enabled': True, 'role': role, 'rect': [10, 10, 40, 20], 'pid': 7}
            ctx = mock.Mock()
            ctx.geometry.return_value = {'x': 0, 'y': 0, 'width': 200, 'height': 200, 'pid': 7}
            ctx.accessible.return_value = [node, {**node, 'role': 'label'}]
            editor._click_keyboard_help(ctx)
            ctx.click_at.assert_called_once_with(30, 20, head=0)


class Undo(unittest.TestCase):
    marked = dict(shapes=[{'id': 1}], canRedo=False)
    undone = dict(shapes=[], canRedo=True)

    def check_undo(self, *after_key):
        ctx = Context()
        ctx.view = mock.Mock(return_value={})
        ctx.call = mock.Mock(side_effect=[self.marked, self.undone, self.marked, *after_key])
        ctx.click, ctx.keys = mock.Mock(), mock.Mock()
        ctx.wait = lambda ready, words, **kwargs: ctx.expect(ready() or ready(), words)
        with mock.patch.object(editor, '_session', return_value=contextlib.nullcontext('op')), \
                mock.patch.object(editor, '_frame'), mock.patch.object(editor, '_marks_in_picture') as picture:
            editor.undo(ctx)
            ctx.click.assert_called_once_with('text:Undo (Ctrl+Z)', window='editor')
            ctx.keys.assert_called_once_with('Ctrl+Z')
            picture.assert_called_once_with(ctx, 'op', 'the picture after Undo')

    def test_inspect_can_answer_before_the_shortcut_arrives(self):
        self.check_undo(self.marked, self.undone)

    def test_undo_requires_the_mark_gone_and_redo_available_together(self):
        for state in (self.marked, dict(shapes=[], canRedo=False), dict(self.marked, canRedo=True)):
            with self.subTest(state=state), self.assertRaisesRegex(RecipeFailed, 'Undo takes the mark away'):
                self.check_undo(state, state)


class Arrows(unittest.TestCase):
    def test_what_a_pass_says_is_what_the_failure_run_misses(self):
        for held in ('', 'Shift+'):
            place, said, missed = [5, 5], [], []

            def keys(chord):
                dx, dy = {key: by for key, *by in editor.ARROWS}[chord.rsplit('+', 1)[-1]]
                step = 10 if chord.startswith('Ctrl+') else 1
                place[:] = [place[0] + dx * step, place[1] + dy * step]

            def expect(ok, says):
                (said if ok else missed).append(says)
            ctx = SimpleNamespace(keys=keys, expect=expect)
            with mock.patch.object(editor, '_without', lambda _, check: check()):
                editor._by_arrows(ctx, lambda: list(place), 'mark', lambda at, dx, dy: [at[0] + dx, at[1] + dy], held)
            self.assertEqual(missed, [held + 'Right changes the mark by 1'])
            self.assertIn(missed[0], said)


class FileDialog(unittest.TestCase):
    def test_the_desktops_own_dialog_is_looked_for_in_other_programs_too(self):
        seen = []

        def accessible(query, toplevel=False, title=None):
            seen.append(query)
            return [] if query['owned'] else [{'name': query['name'], 'role': 'dialog', 'visible': True, 'showing': True, 'states': [], 'pid': 7,
                                               'rect': [20, 560, 930, 500]}]
        dialog = {'title': 'Save a copy (1)', 'backend': 'portal'}
        nixos = SimpleNamespace(profile=load_profile('nixos-hyprland-wayland'))
        with mock.patch.dict(probe.os.environ, {'XDG_SESSION_TYPE': 'wayland'}), mock.patch.object(probe, 'accessible', accessible):
            self.assertEqual(probe.geometry(editor._dialog_window(nixos, dialog))['pid'], 7)
            with self.assertRaises(RuntimeError):
                probe.geometry(editor._dialog_window(nixos, {**dialog, 'backend': 'fallback'}))
        self.assertNotIn('accessible', editor._dialog_window(SimpleNamespace(profile=load_profile('mint-cinnamon-x11')), dialog))


class Raise(unittest.TestCase):
    def test_a_window_that_lies_whole_under_others_has_not_the_keyboard(self):
        from tools.lab.surface_driver.context import DriverContext
        ctx = DriverContext.__new__(DriverContext)
        ctx._probe = mock.Mock(return_value={'ok': True})
        says = 'geometry: RuntimeError: Wayland window cannot be placed on the desktop: Edit image: '
        for kind, error, blocked in (('toplevel-pixels', 'the window has no distinctive pixels on the outputs (occluded, moving or flat)', False),
                                     ('toplevel-pixels', "the window's pixels are not found on the outputs", False),
                                     ('toplevel-pixels', 'toplevel is missing or ambiguous (0 matches)', True),
                                     ('kwin-script', 'the window has no distinctive pixels on the outputs', True)):
            ctx.profile, ctx.geometry = {'compositor': {'kind': kind}}, mock.Mock(side_effect=RecipeBlocked(says + error))
            with self.subTest(kind=kind, error=error):
                if blocked:
                    with self.assertRaises(RecipeBlocked):
                        editor._has_keyboard(ctx, 'editor')
                else:
                    self.assertFalse(editor._has_keyboard(ctx, 'editor'))
        ctx.geometry = mock.Mock(return_value={'id': 1})
        self.assertTrue(editor._has_keyboard(ctx, 'editor'))

    def test_settings_is_waited_for_when_its_window_comes_late(self):
        looks = []

        def geometry(role):
            looks.append(role)
            if len(looks) < 3:
                raise RecipeBlocked('geometry: RuntimeError: live window match is missing or ambiguous (0 matches)')
            return {}

        def focus(role, raise_window):
            if len(looks) < 3:
                raise RecipeBlocked(role + ' has no window yet')
        ctx = SimpleNamespace(view=mock.Mock(), geometry=geometry, focus=focus, expect=self.assertTrue,
                              wait=lambda look, what: next(found for found in (look() for _ in range(5)) if found is not None))
        with mock.patch.multiple(editor, _without=mock.Mock(), _words=mock.Mock(), _has_keyboard=lambda *_: True):
            editor._raise_answers(ctx, lambda: {'raised': True})
        self.assertEqual(looks, ['settings'] * 3)


class OwnWindows(unittest.TestCase):
    def test_every_desktop_of_the_lanes_knows_the_editors_own_windows(self):
        """Omarchy did not: its colour dialog was open, and the check said that none had opened."""
        for desktop in ('aurora-kde-wayland', 'debian-kde-wayland', 'fedora-gnome-wayland', 'kubuntu-kde-wayland', 'mint-cinnamon-x11',
                        'nixos-hyprland-wayland', 'omarchy-hyprland-wayland', 'ubuntu-gnome-wayland'):
            windows = load_profile(desktop)['windows']
            self.assertLessEqual({'editorColour', 'editorDiscard', 'editorSavedMenu'}, set(windows), desktop)


class ClipboardPicture(unittest.TestCase):
    def test_a_word_given_out_as_a_picture_is_no_picture(self):
        picture = b'\x89PNG\r\n\x1a\n and the rest'
        for data, code, there in ((picture, 0, True), (b'other', 0, False), (b'', 0, False), (picture, 1, False)):
            ctx = SimpleNamespace(profile={'session': 'x11'}, shell=lambda command: {'returncode': code, 'stdout': base64.b64encode(data).decode()},
                                  expect=lambda yes, what: self.assertTrue(yes, what))
            with self.subTest(data=data, code=code), mock.patch.object(editor, '_picture', side_effect=lambda ctx, data: data):
                if there:
                    self.assertEqual(editor._clipboard_picture(ctx), picture)
                else:
                    with self.assertRaisesRegex(AssertionError, 'the clipboard has a picture'):
                        editor._clipboard_picture(ctx)


class FileManagers(unittest.TestCase):
    def test_on_x11_the_process_says_which_windows_are_the_file_managers(self):
        rows = [{'pid': 5, 'name': 'Desktop'}, {'pid': 9, 'name': 'pg-edit.abc'}, {'pid': None, 'name': 'panel'}, {'pid': 11, 'name': 'pg-edit.abc'}]
        ctx = SimpleNamespace(profile={'session': 'x11'}, windows=lambda query: rows,
                              shell=lambda command: {'returncode': 0, 'stdout': '11 putgd-ui\n5 nemo-desktop\n9 nemo\n'})
        self.assertEqual(settings_folders._windows(ctx), [{'pid': 9, 'title': 'pg-edit.abc', 'wm_class': 'nemo'}])

    def test_where_no_window_list_names_the_process_the_accessibility_tree_does(self):
        for desktop, manager in (('fedora-gnome-wayland', 'nautilus'), ('fedora-budgie-wayland', 'dolphin')):
            ctx = SimpleNamespace(profile=load_profile(desktop), windows=lambda query: [{'pid': 9, 'name': 'out'}, {'pid': 4, 'name': 'put.gd'}],
                                  shell=lambda command: {'returncode': 0, 'stdout': '4 putgd-ui\n9 %s\n' % manager})
            self.assertEqual(settings_folders._windows(ctx), [{'pid': 9, 'title': 'out', 'wm_class': manager}], desktop)

    def test_nemo_shows_the_file_and_the_folders_above_it(self):
        # Nemo on Mint says no folder. A config.json lies in more than one folder called putgd.
        folder, names = '/home/someone/s/d9b52386/config/putgd', ['"config.json" selected (1.2 kB)', 'd9b52386', 'config', 'putgd']
        window = {'wm_class': 'nemo', 'pid': 9}
        for shown, only_one, right in ((names, False, True), (names[:1] + names[2:], False, False), (names[1:], False, False), (names[:1], True, True)):
            def wait(ready, words, timeout=10):
                if not ready():
                    raise settings_folders.RecipeFailed(words)
                return True
            ctx = SimpleNamespace(wait=wait, note=lambda words: None, accessible=lambda query: [
                {'name': name} for name in shown if fnmatch.fnmatchcase(name, query.get('name', '*'))])
            manager = settings_folders.Folder.__new__(settings_folders.Folder)
            manager.ctx, manager.pid = ctx, '9'
            if right:
                self.assertTrue(manager.holds(window, folder, file='config.json', only_one=only_one))
            else:
                with self.assertRaises(settings_folders.RecipeFailed):
                    manager.holds(window, folder, file='config.json', only_one=only_one)

    def test_nemo_path_entry_proves_the_whole_folder_when_path_bar_has_no_buttons(self):
        # Fedora 45 Nemo shows a location entry rather than breadcrumb buttons.
        folder = '/home/someone/s/bf8c6eab/config/putgd'
        window = {'wm_class': 'nemo', 'pid': 9}
        for entry, right in ((folder, True), (folder + '/', True), ('/home/someone/other/putgd', False), ('', False)):
            def wait(ready, words, timeout=10):
                if not ready():
                    raise settings_folders.RecipeFailed(words)
                return True

            def accessible(query):
                if query.get('states') == {'editable': True}:
                    return [{'name': '', 'text': entry}]
                if fnmatch.fnmatchcase('"config.json" selected (2.4 kB)', query.get('name', '*')):
                    return [{'name': '"config.json" selected (2.4 kB)'}]
                return []

            ctx = SimpleNamespace(wait=wait, note=lambda words: None, accessible=accessible)
            manager = settings_folders.Folder.__new__(settings_folders.Folder)
            manager.ctx, manager.pid = ctx, '9'
            if right:
                self.assertTrue(manager.holds(window, folder, file='config.json', only_one=False))
            else:
                with self.assertRaises(settings_folders.RecipeFailed):
                    manager.holds(window, folder, file='config.json', only_one=False)

    def test_shows_frames_open_folder_before_closing_on_failure(self):
        events = []

        class FakeFolder:
            def __init__(self, ctx):
                self.pid = None

            def shown(self, name):
                self.pid = '9'
                return {'pid': 9, 'title': name, 'wm_class': 'nemo'}

            def holds(self, window, folder, file=None, only_one=True):
                raise settings_folders.RecipeFailed('its path bar shows a / b / c')

            def open(self):
                return self.pid is not None

            def close(self):
                events.append('close')

        ctx = SimpleNamespace(
            wait=lambda ready, words, timeout=10: ready(),
            frame=lambda label: events.append(('frame', label)),
            expect=lambda ok, words: None,
        )
        with (mock.patch.object(settings_folders, 'Folder', FakeFolder),
              mock.patch.object(settings_folders, '_windows', return_value=[{'pid': 9, 'title': 'putgd'}]),
              mock.patch.object(settings_folders.in_turn, 'act', lambda c, press, seen, **kw: (press(), seen())),
              mock.patch.object(settings_folders.in_turn, 'found')):
            with self.assertRaises(settings_folders.RecipeFailed):
                settings_folders._shows(ctx, lambda: events.append('press'), '/home/someone/a/b/putgd/config.json')
        self.assertEqual(events, ['press', ('frame', 'folder'), 'close'])

    def test_what_the_desktop_answers_about_the_open_folder_is_kept(self):
        """2026-12-23: "the file manager does not say which folder it has open", and the reason was thrown away."""
        folder, uri = '/home/someone/a b', 'file:///home/someone/a%20b'
        refused = subprocess.CompletedProcess([], 1, '', 'Unknown property\n')

        def holds(program, answers):
            said, asked, notes = io.StringIO(), [], []

            def busctl(command, **_):
                asked.append(command[7])
                data = answers.get(asked[-1])
                return refused if data is None else subprocess.CompletedProcess([], 0, json.dumps({'type': 'x', 'data': data}), '')

            def shell(command):
                words = shlex.split(command)
                said.seek(0), said.truncate()
                with mock.patch('sys.argv', ['-c', *words[3:]]), mock.patch('subprocess.run', busctl), contextlib.redirect_stdout(said):
                    exec(words[2], {})
                return {'returncode': 0, 'stdout': said.getvalue(), 'stderr': ''}

            def blocked(words):
                raise RecipeBlocked(words)
            manager = settings_folders.Folder.__new__(settings_folders.Folder)
            manager.ctx, manager.pid = SimpleNamespace(shell=shell, note=notes.append, blocked=blocked), '9'
            try:
                return manager.holds({'wm_class': program}, folder, wait=0), asked, notes
            except RecipeBlocked:
                return None, asked, notes
        self.assertEqual(holds('org.gnome.Nautilus', {'OpenLocations': [uri]}), (True, ['OpenLocations'], []))
        self.assertEqual(holds('org.gnome.Nautilus', {'OpenWindowsWithLocations': {'/w/1': [uri]}})[0], True)
        self.assertEqual(holds('org.gnome.Nautilus', {'OpenWindowsWithLocations': {'/w/1': [uri], '/w/2': ['file:///tmp']}})[0], False)
        self.assertEqual(holds('org.gnome.Nautilus', {}), (None, ['OpenLocations', 'OpenWindowsWithLocations'], [
            "asked which folder it has open, the desktop says: ['OpenLocations: Unknown property', 'OpenWindowsWithLocations: Unknown property']"]))
        self.assertEqual([holds('org.kde.dolphin', {'isUrlOpen': [yes]})[0] for yes in (True, False)], [True, False])
        self.assertIn('isUrlOpen: Unknown property', holds('org.kde.dolphin', {})[2][0])

    def test_folio_says_the_folder_in_its_path_field(self):
        """Omarchy: Folio answers no question about its folders, and its title has only the folder's own name (#3493)."""
        folder = '/home/someone/s/d9b52386/putgd'

        def holds(*fields):
            did, notes, profile = [], [], {'windows': {'review': {}}}

            def focus(role, raise_window):
                did.append((role, raise_window, profile['windows'][role]['title'], profile['windows'][role]['accessible']['pid']))

            def wait(ready, words, timeout=10):
                if not ready():
                    raise settings_folders.RecipeFailed(words)
                return ready()

            def accessible(query):
                self.assertEqual(query['pid'], 9)
                return [{'name': 'putgd', 'text': field} for field in fields] if 'states' in query and 'Ctrl+L' in did else [] if 'states' in query else [{'name': 'Home'}]

            def blocked(words):
                raise RecipeBlocked(words)
            manager = settings_folders.Folder.__new__(settings_folders.Folder)
            manager.ctx, manager.pid = SimpleNamespace(profile=profile, focus=focus, wait=wait, accessible=accessible, keys=did.append, note=notes.append, blocked=blocked), '9'
            try:
                right = manager.holds({'wm_class': 'folio', 'title': 'putgd'}, folder)
            except RecipeBlocked:
                right = None
            self.assertEqual((did[0], profile['windows']), (('opened-folder', False, '^putgd$', 9), {'review': {}}))
            return right, did[1:], notes
        self.assertEqual(holds('', folder + '/'), (True, ['Ctrl+L', 'Escape'], []))
        self.assertEqual(holds('/somewhere/else/putgd'), (False, ['Ctrl+L', 'Escape'], ["its path field says: ['/somewhere/else/putgd']"]))
        self.assertEqual(holds(folder, '/somewhere/else/putgd')[0], False)
        self.assertEqual(holds(''), (None, ['Ctrl+L'], ["the file manager's window says: Home"]))

    def test_only_the_file_manager_is_closed_also_under_its_name_on_nixos(self):
        started = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
        for program, closed in (('dolphin', True), ('.dolphin-wrapped', True), ('folio', True), ('nemo-desktop', False), ('.kate-wrapped', False)):
            with mock.patch('os.readlink', return_value='/store/bin/' + program), mock.patch('os.kill') as kill, \
                    mock.patch('sys.argv', ['-c', str(os.getpid()), started]):
                try:
                    exec(settings_folders.CLOSE, {})
                except SystemExit:
                    pass
            self.assertEqual(kill.called, closed, program)


class PlainShell(unittest.TestCase):
    def test_commands_run_in_every_sh(self):
        """The commands run in sh, which is dash on Debian, Ubuntu and Mint: no <<< and no pipefail."""
        for module in (agents, albums, editor, links, text):
            source = '\n'.join(line.split('# ')[0] for line in inspect.getsource(module).splitlines())
            for word in ('<<<', 'pipefail'):
                self.assertNotIn(word, source, module.__name__)


class DragMarkUndo(unittest.TestCase):
    def test_waits_for_undo_history_instead_of_pre_commit_shape_count(self):
        mark = {'kind': 'blur', 'rect': [250, 100, 140, 120]}
        states = iter([
            {'shapes': [mark], 'canUndo': False, 'view': {'zoomPercent': 100}},
            {'shapes': [mark], 'canUndo': True, 'view': {'zoomPercent': 100}},
        ])
        def expect(ok, what):
            if not ok:
                raise AssertionError(what)
        def wait(fn, what):
            for _ in range(4):
                got = fn()
                if got is not None:
                    return got
            raise AssertionError(what)
        ctx = SimpleNamespace(drag=mock.Mock(), wait=wait, expect=expect)
        with mock.patch.object(editor, '_point', return_value=(10, 10)), \
                mock.patch.object(editor, '_inspect', side_effect=lambda *_: next(states)):
            self.assertEqual(editor._drag_mark(ctx, 'op', 'blur'), mark)

    def test_fails_when_undo_is_enabled_with_wrong_shape_count(self):
        mark = {'kind': 'blur', 'rect': [250, 100, 140, 120]}
        def expect(ok, what):
            if not ok:
                raise AssertionError(what)
        ctx = SimpleNamespace(drag=mock.Mock(), wait=lambda fn, what: fn(), expect=expect)
        with mock.patch.object(editor, '_point', return_value=(10, 10)), \
                mock.patch.object(editor, '_inspect', return_value={'shapes': [mark, mark], 'canUndo': True, 'view': {'zoomPercent': 100}}):
            with self.assertRaisesRegex(AssertionError, 'one mouse-drawn mark'):
                editor._drag_mark(ctx, 'op', 'blur')


class MappedWindowLimit(unittest.TestCase):
    def test_labwc_missing_window_capture_blocks_immediately_instead_of_timing_out(self):
        def wait(fn, what):
            for _ in range(3):
                got = fn()
                if got is not None:
                    return got
            raise AssertionError('timed out: ' + what)
        ctx = SimpleNamespace(
            geometry=mock.Mock(side_effect=RecipeBlocked('Wayland window cannot be placed on the desktop: labwc has no window capture and this is not the private Qt client')),
            wait=wait,
        )
        with self.assertRaisesRegex(RecipeBlocked, 'labwc has no window capture'):
            editor._mapped_window(ctx, 'askedDialog', 'the save dialog is on the screen')
        self.assertEqual(ctx.geometry.call_count, 1)

    def test_transient_unmapped_window_still_retries_until_mapped(self):
        def wait(fn, what):
            for _ in range(3):
                got = fn()
                if got is not None:
                    return got
            raise AssertionError('timed out: ' + what)
        ctx = SimpleNamespace(
            geometry=mock.Mock(side_effect=[RecipeBlocked('window not found yet'), {'x': 10, 'y': 20}]),
            wait=wait,
        )
        self.assertEqual(editor._mapped_window(ctx, 'askedDialog', 'the save dialog is on the screen'), {'x': 10, 'y': 20})

    def test_budgie_x11_profile_maps_editor_cancel_control_names(self):
        self.assertEqual(load_profile('ubuntu-budgie-x11')['control_names']['editorCancel'], ['Cancel', 'Discard\u2026'])


if __name__ == '__main__':
    unittest.main()
