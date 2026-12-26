"""The limit that a clip may be over before its export: which words count, what a click on Upload has to do, and the small server that stands for Catbox."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: E402,F401
from tests.desktop.test_surface_in_turn import Context  # noqa: E402
from tests.desktop.test_surface_limits_and_menus import said  # noqa: E402
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, RecipeFailed  # noqa: E402
from tools.lab.surface_driver.recipes import in_turn, upload_estimate, upload_limit  # noqa: E402

SIZE = 222_822_400      # 212.5 MB


def words(size='212.5 MB', limit='200 MB', how='subject_may_be'):
    return (said('core', 'core.destination_rules.' + how, subject=said('record', 'record.review_window.clip'), size=size) + ' '
            + said('core', 'core.destination_rules.accepts', destination='Catbox', limit=limit) + ' Trim it or use a smaller format.')


def lines(*texts):
    return [{'text': text, 'rect': [0, 20 * n, 90, 12]} for n, text in enumerate(texts)]


class TheWords(unittest.TestCase):
    def test_about_this_size_and_the_limit(self):
        self.assertTrue(upload_estimate.says_about(words(), SIZE))
        for wrong in (words(size='212.6 MB'), words(limit='20 MB'), words(how='subject_is'), ''):
            with self.subTest(wrong):
                self.assertFalse(upload_estimate.says_about(wrong, SIZE))

    def test_after_the_export_the_size_is_exact(self):
        self.assertTrue(upload_estimate.says_exactly(words(how='subject_is'), SIZE))
        for wrong in (words(), words(size='212.6 MB', how='subject_is'), words(limit='20 MB', how='subject_is')):
            with self.subTest(wrong):
                self.assertFalse(upload_estimate.says_exactly(wrong, SIZE))

    def test_a_clip_of_a_gigabyte_or_more(self):
        """The export of a noisy picture on Aurora had 1,492,444,999 bytes, and put.gd wrote 1.39 GB."""
        large = 1_492_444_999
        self.assertTrue(upload_estimate.says_exactly(words(size='1.39 GB', how='subject_is'), large))
        self.assertTrue(upload_estimate.says_about(words(size='1.39 GB'), large))
        for wrong in ('1.39 MB', '1.4 GB', '1423.31 MB'):
            with self.subTest(wrong):
                self.assertFalse(upload_estimate.says_exactly(words(size=wrong, how='subject_is'), large))
        self.assertFalse(upload_estimate.says_about(words(size='212.5 GB'), SIZE))

    def test_a_full_stop_that_was_read_stands_in_its_place(self):
        large, MB = 1_492_444_999, 1024 * 1024
        for right, size in (('139 GB', large), ('1 39 GB', large), ('1,39 GB', large), ('1. 39 GB', large), ('2125 MB', SIZE),
                            ('1024 MB', 1024 * MB - 1), ('1 GB', 1024 * MB)):
            with self.subTest(right):
                self.assertTrue(upload_estimate.says_exactly(words(size=right, how='subject_is'), size))
                self.assertTrue(upload_estimate.says_about(words(size=right), size))
        for wrong, size in (('13.9 GB', large), ('.139 GB', large), ('21.25 MB', SIZE), ('2.125 MB', SIZE), ('102.4 MB', 1024 * MB - 1)):
            with self.subTest(wrong):
                self.assertFalse(upload_estimate.says_exactly(words(size=wrong, how='subject_is'), size))
                self.assertFalse(upload_estimate.says_about(words(size=wrong), size))
        self.assertFalse(upload_estimate.says_about(words(limit='20.0 MB'), SIZE))

    def test_a_window_that_says_nothing_about_a_limit(self):
        around = ('Review recording', 'Not uploaded - ~27.16 MB')
        self.assertTrue(upload_estimate.nothing_said(lines(*around, 'Upload'))[0])
        for wrong in (lines(around[0], words(), around[1], 'Upload'), lines(*around, words(how='subject_is'), 'Upload'), lines(*around, 'Discard')):
            with self.subTest(wrong):
                self.assertFalse(upload_estimate.nothing_said(wrong)[0])

    def test_a_window_that_was_not_read_says_nothing_at_all(self):
        """The button is read by itself, so its word does not show that the rest was read."""
        for unread in (lines('Upload'), lines('Review recording', 'Upload'), lines('Not uploaded', 'Upload')):
            with self.subTest(unread):
                self.assertFalse(upload_estimate.nothing_said(unread)[0])

    def test_a_half_is_rounded_up_as_put_gd_does(self):
        MB = 1024 * 1024
        self.assertEqual([upload_estimate.amount(size) for size in (SIZE, 200 * MB + MB // 8, 200 * MB + MB * 5 // 8, 201 * MB)], ['212.5', '200.13', '200.63', '201'])

    def test_the_picture_is_drawn_twice_as_often(self):
        self.assertIn('timeout_add(66,', upload_limit.NOISE)


def wait(ctx):
    def waits(right, what, timeout=0):
        if not (seen := right()):
            Context.expect(ctx, False, what)
        return seen
    return waits


class TheSentence(unittest.TestCase):
    """What stands above Upload, and what put.gd says about it, have to be right together."""
    around = ('Review recording', 'Not uploaded')

    def above(self, wanted, read, state=None, broken=False):
        found = []
        upload = dict(estimated=True, blocked=False, uploadEnabled=True, checked=True, profileId='catbox',
                      choices=[dict(profileId='catbox', active=True, maximumBytes=upload_estimate.LIMIT)],
                      bytes=SIZE if wanted else SIZE // 8, code='destination_object_too_large' if wanted else None)
        upload.update(state or {})
        kept = 8_000_000 if wanted else 1_000_000
        info = dict(durationUs=8_000_000, retainedUs=kept, state='reviewing', exports=0, lastExport=None,
                    canvas=[800, 600], outputSize=[800, 600])
        with (tempfile.TemporaryDirectory() as folder, patch.object(in_turn, 'write_json', lambda path, value, redactor: found.append(value)),
              patch.multiple(upload_estimate.review, _state=lambda ctx, rid: {'upload': upload, 'outputDurationUs': kept},
                             _inspect=lambda ctx, rid: info, _video=lambda ctx, rid: (1, 1)),
              patch.object(upload_estimate, '_read', lambda ctx, rid, label: lines(self.around[0], *read, self.around[1], 'Upload'))):
            ctx = Context(Path(folder) / 'out', False)
            ctx.broken, ctx.wait, ctx.hover = broken, wait(ctx), lambda x, y: None
            may_be = lambda seen: upload_estimate._above_button(seen, lambda text: upload_estimate.says_about(text, SIZE))
            try:
                upload_estimate._above(ctx, 'one', wanted, may_be if wanted else upload_estimate.nothing_said, 'THE WORDS', 'a-label', SIZE)
            finally:
                self.found = found

    def test_both_ways(self):
        self.above(True, [words()], {'warning': words()})
        self.above(False, [])

    def test_an_unrelated_rule_or_wrong_estimate_never_counts(self):
        for change in ({'checked': False}, {'profileId': 'other'}, {'choices': []}, {'bytes': SIZE - 1},
                       {'code': 'destination_type_unsupported'}, {'warning': words(size='20 MB')},
                       {'choices': [dict(profileId='catbox', active=True, maximumBytes=1)]}):
            with self.subTest(change), self.assertRaisesRegex(RecipeFailed, '^THE WORDS$'):
                self.above(True, [words()], {'warning': words(), **change})
        for wrong in (SIZE, SIZE // 8 + 1, 1):
            with self.assertRaises(RecipeFailed):
                self.above(False, [], {'bytes': wrong})

    def test_a_second_upload_label_does_not_move_the_button(self):
        read = lines('Upload', words(), 'Upload')
        read[0], read[2] = read[2], read[0]
        self.assertFalse(upload_estimate._above_button(read, lambda text: upload_estimate.says_about(text, SIZE))[0])

    def test_what_is_read_decides_and_not_only_what_put_gd_says(self):
        for wanted, read, state in ((True, [], {'warning': words()}), (True, [words()], {}), (False, [words()], {}), (False, [], {'warning': words()}),
                                    (True, [words()], {'warning': words(), 'uploadEnabled': False}), (True, [words()], {'warning': words(), 'blocked': True}),
                                    (True, [words()], {'warning': words(), 'estimated': False}), (False, [], {'uploadEnabled': False})):
            with self.subTest(wanted=wanted, read=read, state=state), self.assertRaisesRegex(RecipeFailed, '^THE WORDS$'):
                self.above(wanted, read, state)
            self.assertEqual(len(self.found), 1)

    def test_a_deliberate_failure_reads_the_window_too(self):
        for wanted, read, state in ((True, [], {}), (False, [words()], {'warning': words()})):
            with self.subTest(wanted), self.assertRaisesRegex(RecipeFailed, '^THE WORDS$'):
                self.above(wanted, read, state, broken=True)
            self.assertIn('Review recording', str(self.found))

    def test_the_button_is_read_on_and_off(self):
        """The words of a dark button are only read when it is turned around."""
        from PIL import Image
        for dark in (False, True):
            with (self.subTest(dark=dark), tempfile.TemporaryDirectory() as folder,
                  patch.object(upload_limit, '_button', lambda ctx, grey: {'text': 'Upload' if (grey.getpixel((90, 90)) > 128) else '', 'rect': [80, 80, 20, 20]}),
                  patch.object(upload_estimate.tray, '_ocr', lambda ctx, grey, layout: lines('Review recording'))):
                window = Image.new('RGB', (100, 100), (240, 240, 240))
                window.paste((20, 20, 20) if dark else (240, 240, 240), (80, 80, 100, 100))
                window.save(Path(folder) / 'a.png')
                read = upload_estimate._read(SimpleNamespace(out=Path(folder), frame=lambda label, **_: SimpleNamespace(path='a.png')), 'one', 'a')
            self.assertEqual([line['text'] for line in read], ['Review recording', 'Upload'])


class TheClick(unittest.TestCase):
    @property
    def exact(self):
        return dict(warning=words(how='subject_is'), estimated=False, blocked=True, uploadEnabled=False,
                    profileId='catbox', bytes=SIZE, code='destination_object_too_large')

    def click(self, *, arrived=None, failed=None, exported=SIZE, says=None, broken=False, state=None, upload=None):
        def inspect(ctx, rid):
            if upload:
                raise DriverFailed('resident recording.inspect: ' + upload.get('code', 'recording_unavailable'))
            return {'lastExport': failed}
        states = iter([*(state or [self.exact])])
        last = {}
        def now(ctx, rid):
            last.update(next(states, last))
            return {'upload': dict(last)}
        with (tempfile.TemporaryDirectory() as folder, patch.object(in_turn, 'write_json', lambda path, value, redactor: None),
              patch.multiple(upload_estimate.review, _inspect=inspect, _state=now, _video=lambda ctx, rid: (1, 1)),
              patch.object(upload_estimate, 'actual_working', return_value='/r/one/working.mkv'),
              patch.object(upload_estimate, '_read', lambda ctx, rid, label: lines(says or '', 'Upload'))):
            ctx = Context(Path(folder) / 'out', False)
            ctx.broken, ctx.wait, ctx.hover, ctx.target = broken, wait(ctx), lambda x, y: None, SimpleNamespace(root='/r')
            ctx.call = lambda method, params: upload or dict(id='one', action='record', state='completed', items=[
                dict(uploadStatus='uploaded', artifact=dict(bytes=1000, sha256='a' * 64))])
            ctx.shell = lambda command: {'stdout': json.dumps(arrived) if arrived and command.startswith('cat') else '%d\n' % exported if exported and command.startswith('find') else ''}
            upload_estimate._clicked(ctx, SimpleNamespace(root='/r'), 'one')

    refused = {'status': 'failed', 'error': {'code': 'destination_object_too_large'}}

    def test_the_clip_arrives(self):
        arrived = dict(bytes=1000, mp4=True, sha256='a' * 64)
        self.click(arrived=arrived)
        for wrong in ({'sha256': 'b' * 64}, {'bytes': 999}):
            with self.subTest(wrong), self.assertRaisesRegex(RecipeFailed, '^' + upload_estimate.CLICKED):
                self.click(arrived={**arrived, **wrong})
        with self.assertRaises(RecipeFailed):
            self.click(arrived=arrived, upload={'state': 'failed'})

    def test_the_exact_limit_speaks(self):
        self.click(failed=self.refused, says=words(how='subject_is'))

    def test_a_clip_on_its_way_is_no_failure_of_the_driver(self):
        """The recording is gone as soon as the upload has begun. Here the time is up before the clip arrives, or the upload fails."""
        for state in ('running', 'failed', 'interrupted'):
            with self.subTest(state), self.assertRaisesRegex(RecipeFailed, '^' + upload_estimate.CLICKED):
                self.click(upload={'state': state})
        with self.assertRaisesRegex(DriverFailed, 'something_else'):
            self.click(upload={'state': 'running', 'code': 'something_else'})

    def test_the_estimate_is_not_the_exact_limit(self):
        for wrong in ({'estimated': True}, {'blocked': False}, {'uploadEnabled': True}, {'warning': None},
                      {'bytes': SIZE - 1}, {'code': 'disk_space_insufficient'}, {'profileId': 'other'}):
            with self.subTest(wrong), self.assertRaisesRegex(RecipeFailed, '^' + upload_estimate.CLICKED):
                self.click(failed=self.refused, says=words(how='subject_is'), state=[{**self.exact, **wrong}])

    def test_anything_else_is_noticed(self):
        for how in ({}, {'arrived': {'bytes': 1000, 'mp4': False}}, {'arrived': {'bytes': upload_estimate.LIMIT + 1, 'mp4': True}},
                    {'failed': {'status': 'failed', 'error': {'code': 'disk_space'}}, 'says': words(how='subject_is'), 'exported': None},
                    {'failed': self.refused, 'says': words()}, {'failed': self.refused, 'says': words(size='1 MB', how='subject_is'), 'exported': 1 << 20}):
            with self.subTest(how), self.assertRaisesRegex(RecipeFailed, '^' + upload_estimate.CLICKED):
                self.click(**how)

    def test_without_the_exported_file_there_is_no_answer(self):
        with self.assertRaisesRegex(RecipeBlocked, '0 exported videos'):
            self.click(failed=self.refused, says=words(how='subject_is'), exported=None)


class EstimateProof(unittest.TestCase):
    def test_the_same_three_observations_each_have_a_deliberate_miss(self):
        from tools.lab.map_suite import proof
        from tools.lab.surface_driver import run
        estimate = upload_estimate
        recipe, = run.discover('upload_estimate.upload_estimate')
        warning = words()
        for red in (False, True):
            with self.subTest(red=red), tempfile.TemporaryDirectory() as folder:
                ctx = Context(Path(folder) / 'out', red, recipe.interactions)
                ctx.recipe, ctx.evidence.redactor.safe = recipe, str
                ctx.host, ctx.placement, ctx.destination, ctx.desktop = 'container', 'native', 'local', 'kubuntu-kde-wayland'
                ctx.target = SimpleNamespace(root='/r', shell_reservation=(recipe.name, ctx.desktop, red, '/r'))
                doc, clicks, duration = {}, [], 8_000_000
                scope = SimpleNamespace(root='/r', patch=doc.update, write=lambda *a: None, launch=lambda *a, **k: None)
                ctx._fixture_manager = SimpleNamespace(scope=scope)
                ctx.wait, ctx.hover, ctx.fixture = wait(ctx), lambda *a: None, lambda name: SimpleNamespace(synthetic=True)
                info = dict(state='reviewing', exports=0, lastExport=None, retainedUs=duration, durationUs=duration,
                            canvas=[800, 600], outputSize=[800, 600], edit=dict(revision=0))
                item = dict(uploadStatus='uploaded', artifact=dict(bytes=1000, sha256='a' * 64))
                ctx.call = lambda method, *a: (dict(document=doc) if method == 'settings.get' else
                                               dict(id='one', action='record', state='completed', items=[item]))
                arrived = json.dumps(dict(mp4=True, **item['artifact']))
                ctx.shell = lambda cmd: dict(returncode=0, stdout='12345' if 'port.json' in cmd else arrived if clicks else '')
                ctx.click = lambda button, window: clicks.append((button, window))

                def drive(ctx, rid, action, **data):
                    if action == 'addMask':
                        info['edit'] = dict(revision=1, masks=[dict(start=0, end=duration, **data)])
                    else:
                        self.assertEqual(action, 'setTrim')
                        info['retainedUs'] = data['end']

                def state(ctx, rid):
                    whole = info['retainedUs'] == duration
                    rule = dict(profileId='catbox', active=True, maximumBytes=estimate.LIMIT)
                    upload = dict(checked=True, profileId='catbox', choices=[rule], estimated=True, uploadEnabled=True,
                                  blocked=False, bytes=SIZE if whole else SIZE // 8, warning=warning if whole else None,
                                  code='destination_object_too_large' if whole else None)
                    return dict(upload=upload, outputDurationUs=info['retainedUs'])

                def read(ctx, rid, label):
                    ctx.frame(label)
                    return lines('Review recording', state(ctx, rid)['upload']['warning'] or '', 'Not uploaded', 'Upload')

                with (patch.object(estimate.checks_storage, 'media'), patch.object(estimate, '_recorded', return_value=('one', SIZE)),
                      patch.object(estimate, '_read', read),
                      patch.multiple(estimate.review, _state=state, _inspect=lambda *a: info, _video=lambda *a: (1, 1),
                                     _changed=lambda *a: info, _drive=drive)):
                    if red:
                        with self.assertRaisesRegex(RecipeFailed, '3 broken in turn') as caught:
                            recipe.function(ctx)
                        self.assertTrue(caught.exception.every_break)
                    else:
                        recipe.function(ctx)
                self.assertEqual(clicks, [('upload', 'review')])
                rows = proof.read(ctx.out)['missed' if red else 'shown']
                self.assertEqual({row['shown_by'] for row in rows}, {estimate.MAY_BE, estimate.NOTHING, estimate.CLICKED})


class TheRecording(unittest.TestCase):
    def test_one_that_ends_by_itself_is_noticed_at_once(self):
        blocked = lambda reason: Context.blocked(None, reason)
        ctx = SimpleNamespace(fixture=lambda name: upload_estimate.Fixture(prepare={}), shell=lambda command: {'stdout': '1048576'}, blocked=blocked)
        with (patch.object(upload_estimate, '_noisy', lambda ctx: nullcontext()), patch.object(upload_estimate, 'started', lambda scope, scene: 'one'),
              patch.object(upload_estimate, 'actual_working', lambda scope, rid: '/r/working.mkv'), patch.object(upload_estimate.selectors, '_screen', lambda ctx: [0, 0, 9, 9]),
              patch.object(upload_estimate.review, '_inspect', lambda ctx, rid: {'state': 'reviewing', 'stopReason': 'budget'}),
              self.assertRaisesRegex(RecipeBlocked, 'ended by itself at 1 MB: reviewing, budget')):
            upload_estimate._recorded(ctx, None)


class TheServer(unittest.TestCase):
    def test_it_measures_the_file_and_answers_with_a_link(self):
        with tempfile.TemporaryDirectory() as folder:
            server = subprocess.Popen([sys.executable, '-c', upload_estimate.SERVER, folder])
            try:
                until = time.monotonic() + 10
                while not (Path(folder) / 'port.json').exists() and time.monotonic() < until:
                    time.sleep(.05)
                port = json.loads((Path(folder) / 'port.json').read_text())
                for clip, mp4 in ((b'\0\0\0\x20ftypisom' + b'\r\n--x' * 9, True), (b'\0\0\0\x20ftypisom' + bytes(3 << 20), True), (b'GIF89a' * 5, False)):
                    body = (b'--b\r\nContent-Disposition: form-data; name="reqtype"\r\n\r\nfileupload\r\n--b\r\nContent-Disposition: form-data; name="fileToUpload"; '
                            b'filename="a.mp4"\r\nContent-Type: video/mp4\r\n\r\n' + clip + b'\r\n--b--\r\n')
                    request = urllib.request.Request('http://127.0.0.1:%d/user/api.php' % port, body, {'Content-Type': 'multipart/form-data; boundary=b'})
                    with urllib.request.urlopen(request, timeout=10) as reply:
                        self.assertEqual(reply.read().decode(), 'http://127.0.0.1:%d/abc123.mp4' % port)
                    self.assertEqual(json.loads((Path(folder) / 'arrived.json').read_text()),
                                     {'bytes': len(clip), 'mp4': mp4, 'sha256': hashlib.sha256(clip).hexdigest()})
            finally:
                server.kill()
                server.wait()


if __name__ == '__main__':
    unittest.main()
