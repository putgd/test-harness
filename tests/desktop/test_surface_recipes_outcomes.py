"""Fault-injection checks for Tier 1's independent result oracles."""
from contextlib import contextmanager, nullcontext
import io
import json
import os
import re
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call, patch
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.lab.lab import FIXTURE_RGB
from tools.lab.surface_driver.recipes.outcomes import edited_pixels, pattern_visible, pixels_equal
from tools.lab.surface_driver.recipes import outcomes
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.receipts import Evidence


def original():
    image = Image.new('RGB', (640, 320))
    for i, color in enumerate(FIXTURE_RGB):
        x, y = i % 2 * 320, i // 2 * 160
        image.paste(color, (x, y, x + 320, y + 160))
    return image


def annotated():
    image = original()
    draw = ImageDraw.Draw(image)
    draw.line((30, 30, 250, 90), fill='white', width=4)
    draw.rectangle((350, 30, 590, 110), outline='white', width=4)
    draw.text((40, 220), 'Tier 1', fill='white')
    draw.rectangle((360, 190, 550, 280), fill='black')
    return image


class SettledPattern(unittest.TestCase):
    RECT = (40, 30, 80, 40)

    def screen(self, edge=191):
        image = Image.new('RGB', (200, 100), (255, 0, 255))
        for number, color in enumerate(((191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0), (191, 0, 0), (0, 0, 191), (9, 9, 9), (99, 9, 9))):
            image.paste(color, (40 + number * 10, 30, 50 + number * 10, 70))
        image.paste((191, edge, 191), (40, 30, 41, 70))
        return image

    def settled(self, before, now):
        ctx = SimpleNamespace(target=SimpleNamespace(capture_image=lambda: now), note=Mock())
        return outcomes._settled(ctx, SimpleNamespace(rect=self.RECT), before)

    def test_the_last_step_of_the_opening_gives_way_to_the_screen_of_now(self):
        now = self.screen()
        self.assertIs(self.settled(self.screen(edge=183), now), now)

    def test_a_screen_that_shows_anything_else_is_no_reference(self):
        left_over = self.screen()
        left_over.paste((255, 255, 255), (60, 40, 62, 42))      # put.gd's own drawing, still on the screen
        beside = self.screen()
        beside.paste((0, 0, 0), (0, 0, 5, 5))
        for name, now in (('inside', left_over), ('beside', beside), ('size', Image.new('RGB', (100, 100)))):
            with self.subTest(name):
                self.assertIsNone(self.settled(self.screen(), now))

    def test_a_capture_must_be_the_screen_pixel_by_pixel(self):
        rect, screen = (40, 30, 90, 60), self.screen()
        ctx = SimpleNamespace(target=SimpleNamespace(capture_image=lambda: screen), note=Mock())
        shows = lambda actual: outcomes.shows_pattern(ctx, actual, SimpleNamespace(rect=self.RECT), self.screen(edge=183), rect)
        self.assertTrue(shows(screen.crop(rect)))
        self.assertFalse(shows(self.screen(edge=190).crop(rect)))       # neither the first picture nor the screen of now


class FileManagerUpload(unittest.TestCase):
    TSV = ('level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
           '5\t1\t1\t1\t{line}\t1\t40\t200\t100\t20\t96\tUpload\n'
           '5\t1\t1\t1\t2\t2\t150\t200\t60\t20\t96\twith\n'
           '5\t1\t1\t1\t2\t3\t220\t200\t90\t20\t96\t{last}\n'
           '5\t1\t1\t1\t3\t1\t40\t260\t100\t20\t96\tProperties\n')

    def context(self, session='x11'):
        ctx = ClipboardContext(session)
        ctx.geometry = Mock(return_value=dict(x=0, y=0, width=1280, height=800, head=0, pid=7))
        ctx.focus = Mock()
        ctx.click_at = Mock()
        ctx.frame = Mock()
        return ctx


    def test_named_menu_needs_exactly_one_entry_and_clicks_it_as_a_popup(self):
        ctx = self.context()
        popups = []
        ctx.click_at = Mock(side_effect=lambda *a, **k: popups.append(ctx._popup))
        entry = dict(rect=[489, 270, 185, 26], popup=dict(role='menu'))
        ctx.accessible = Mock(return_value=[])
        with self.assertRaisesRegex(RecipeFailed, 'is in the right-click menu'):
            outcomes._click_menu_entry(ctx, Mock(), 'role', {})
        ctx.accessible = Mock(return_value=[entry, entry])
        with self.assertRaisesRegex(RecipeFailed, 'one Upload with put.gd entry'):
            outcomes._click_menu_entry(ctx, Mock(), 'role', {})
        ctx.click_at.assert_not_called()
        ctx.accessible = Mock(return_value=[entry])
        outcomes._click_menu_entry(ctx, Mock(), 'role', {})
        ctx.click_at.assert_called_once_with(541, 283, head=0)
        self.assertEqual(popups, [entry['popup']])
        self.assertIsNone(ctx._popup)


    def test_notice_is_the_tested_builds_catalog(self):
        # #2685 reworded tray.copy.holds_last and a copied literal timed out on every desktop. The
        # driver checkout runs ahead of the tag it tests, so the tag's wording counts, not HEAD's.
        def catalog(holds_last):
            return ('[tray.copy.links]\ntext = "%{count} links went."\n'
                    '[tray.copy.holds_last]\ntext = "' + holds_last + '"\n')
        with tempfile.TemporaryDirectory() as folder:
            git = ['git', '-C', folder, '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
            subprocess.run([*git, 'init', '-q'], check=True)
            path = Path(folder, outcomes.TRAY_CATALOG)
            path.parent.mkdir(parents=True)
            path.write_text(catalog('The tag says this.'))
            subprocess.run([*git, 'add', '-A'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'tag'], check=True)
            tag = subprocess.run([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
            path.write_text(catalog('Nightly reworded it.'))
            subprocess.run([*git, 'commit', '-qam', 'later'], check=True)
            ctx = SimpleNamespace(call=Mock(return_value=dict(build=dict(gitCommit=tag))))
            with patch.object(outcomes, 'CHECKOUT', Path(folder)):
                self.assertEqual(outcomes.file_manager_notice(ctx), '3 links went. The tag says this.')
                ctx.call.return_value = dict(build=dict(gitCommit='0' * 40))
                with self.assertRaisesRegex(RecipeBlocked, 'has no string catalog'):
                    outcomes.file_manager_notice(ctx)
                ctx.call.return_value = dict(build={})
                with self.assertRaisesRegex(RecipeBlocked, 'no exact commit'):
                    outcomes.file_manager_notice(ctx)

    def test_upload_waits_for_the_tested_builds_notice(self):
        with patch.object(outcomes, 'file_manager_notice', return_value='3 links went. The tag says this.'):
            notice = self.upload_case()
        notice.assert_called_once_with(ANY, 'Upload complete', '3 links went. The tag says this.')

    def upload_case(self, *, notices=1):
        ctx = self.context()
        ctx.profile.update(file_manager={'process': 'nemo'}, guest='cinnamon-x11')
        ctx.call = Mock(return_value=dict(operations=[]))
        ctx.notifications = Mock(return_value=[dict(summary='Upload complete')] * notices)
        details = [dict(id='row-' + str(i), name='fm-' + str(i) + '.txt') for i in range(3)]
        scope = Mock()
        @contextmanager
        def lane(ctx):
            yield scope, object()
        with patch.object(outcomes, '_lane', lane), patch.object(outcomes, '_clipboard_reader'), \
             patch.object(outcomes, '_file_manager_window', return_value=('role', 'fm-1.txt', {}, 'window')), \
             patch.object(outcomes, '_right_click_file') as right_click, patch.object(outcomes, '_click_menu_entry'), \
             patch.object(outcomes.history, '_new_operation', return_value=dict(id='operation')), \
             patch.object(outcomes.tray, '_notice', return_value=dict(summary='Upload complete')) as notice, \
             patch.object(outcomes.tray, '_drawn_notice'), \
             patch.object(outcomes, '_complete_files', return_value=details), \
             patch.object(outcomes, '_auto_copy_batch'), patch.object(outcomes, '_history_rows') as history, \
             patch.object(outcomes, '_frame'):
            order = Mock()
            order.attach_mock(scope.stop, 'stop')
            order.attach_mock(history, 'history')
            outcomes.file_manager_upload(ctx)
        # Every file is selected before the right-click that opens the menu.
        self.assertEqual(right_click.call_args_list[0].kwargs, dict(select_all=True, scope=scope))
        # Closed first, so the History frame shows the rows.
        self.assertEqual(order.mock_calls, [call.stop('window'), call.history(ctx, details)])
        return notice


    def files_case(self, *, items=3, records=3, digests=None):
        ctx = self.context()
        ctx.wait = lambda predicate, what, **kwargs: predicate() or (_ for _ in ()).throw(RecipeFailed(what))
        rows = [dict(id='row-' + str(i), operationId='op', name='fm-' + str(i) + '.txt') for i in range(records)]
        def call_(method, params=None):
            if method == 'operation.inspect':
                return dict(state='completed', items=[{}] * items)
            if method == 'history.list':
                return dict(records=rows)
            row = next(r for r in rows if r['id'] == params['id'])
            return dict(row, uploadStatus='uploaded', local=dict(status='saved'))
        ctx.call = call_
        wanted = {'fm-' + str(i) + '.txt': 'sha-' + str(i) for i in range(3)}
        with patch.object(outcomes, '_frame'), \
             patch.object(outcomes, '_object', side_effect=lambda scope, service, d: (digests or wanted)[d['name']]):
            return outcomes._complete_files(SimpleNamespace(ctx=ctx), object(), 'op', wanted)


    def test_a_completed_operation_needs_three_uploads_and_three_history_rows(self):
        with self.assertRaisesRegex(RecipeFailed, '3 selected files make 3 uploads'):
            self.files_case(items=1)
        with self.assertRaisesRegex(RecipeFailed, '3 durable result records'):
            self.files_case(records=1)
        self.assertEqual(len(self.files_case()), 3)

    def dolphin(self):
        ctx = self.context('wayland')
        ctx.profile['file_manager'] = dict(process='dolphin', command=['dolphin', '--new-window'])
        ctx.geometry.return_value.update(name='fm-aaaaaaaa — Dolphin', window_id='fixture')
        ctx.keys = Mock()
        ctx.call = Mock(return_value=dict(operations=[]))
        ctx.notifications = Mock(return_value=[dict(summary='Upload complete')])
        ctx.menu = dict(name=outcomes.ENTRY, window='', enabled=True, rect=[489, 270, 185, 26],
                        coordinate_space='desktop', popup=dict(pid=7, role='menu'))
        ctx.files = [dict(name=f'fm-aaaaaaaa-{i}.txt', rect=[100*i, 50, 80, 70],
                          window_id='fixture', window='fm-aaaaaaaa — Dolphin',
                          coordinate_space='desktop', ancestors=[dict(role='list', rect=[80, 40, 500, 400])],
                          states=dict(selected=i == 1)) for i in range(1, 4)]

        def accessible(query):
            self.assertTrue(query['owned'] and query['visible'] and query['showing'])
            self.assertEqual(query['pid'], 7)
            return ctx.files + ([ctx.menu] if ctx.click_at.called else [])

        ctx.accessible = Mock(side_effect=accessible)
        def select_all(key):
            self.assertEqual(key, 'Ctrl+A')
            for row in ctx.files:
                row['states']['selected'] = True
        ctx.keys.side_effect = select_all
        return ctx

    def upload_from_dolphin(self, ctx):
        scope = SimpleNamespace(root='/synthetic', token='a'*32, write=Mock(), defer=Mock(),
                                launch=Mock(return_value=dict(pid=7)), stop=Mock())
        with patch.object(outcomes, '_lane', return_value=nullcontext((scope, object()))), \
             patch.object(outcomes, 'file_manager_notice', return_value='3 links'), \
             patch.object(outcomes, '_clipboard_reader'), patch.object(outcomes.history, '_wait_window'), \
             patch.object(outcomes.history, '_new_operation', return_value=dict(id='op')), \
             patch.object(outcomes.tray, '_notice') as notice, patch.object(outcomes.tray, '_drawn_notice') as drawn, \
             patch.object(outcomes, '_complete_files') as complete, patch.object(outcomes, '_auto_copy_batch'), \
             patch.object(outcomes, '_history_rows'), patch.object(outcomes, '_frame'):
            outcomes.file_manager_upload(ctx)
        scope.launch.assert_called_once_with(['dolphin', '--new-window', '--select',
                                              '/synthetic/fm-aaaaaaaa/fm-aaaaaaaa-1.txt'], name='file-manager')
        notice.assert_called_once_with(ctx, 'Upload complete', '3 links')
        drawn.assert_called_once_with(ctx, notice.return_value)
        self.assertEqual(sorted(complete.call_args.args[3]), [r['name'] for r in ctx.files])

    def test_dolphin_waits_for_all_three_then_right_clicks_once_on_a_current_selected_file(self):
        ctx = self.dolphin()
        # The first poll after Ctrl+A still sees just the anchor. Only a
        # second observation sees the change, without another key or click.
        select_all = ctx.keys.side_effect
        ctx.keys.side_effect = None
        def wait(predicate, what, **kwargs):
            value = predicate()
            if not value:
                ctx.keys.assert_called_once_with('Ctrl+A')
                ctx.click_at.assert_not_called()
                select_all('Ctrl+A')
                value = predicate()
            self.assertTrue(value, what)
            return value
        ctx.wait = wait
        def frame(label):
            if label == 'file-manager-selection':
                ctx.files[0] = dict(ctx.files[0], rect=[105, 50, 80, 70])
        ctx.frame.side_effect = frame
        self.upload_from_dolphin(ctx)
        ctx.keys.assert_called_once_with('Ctrl+A')
        self.assertEqual(ctx.click_at.call_args_list, [call(145, 85, button='right', head=0), call(541, 283, head=0)])

    def test_a_missed_ctrl_a_never_opens_the_menu_or_waits_for_a_banner(self):
        ctx = self.dolphin()
        ctx.keys.side_effect = None
        for row in ctx.files:
            row['states']['focused'] = True
        with self.assertRaisesRegex(RecipeFailed, 'all three fixture files after Ctrl'):
            self.upload_from_dolphin(ctx)
        ctx.click_at.assert_not_called()

    def test_an_unconfirmed_modifier_stops_before_any_pointer_input(self):
        ctx = self.dolphin()
        ctx.keys.side_effect = RecipeBlocked('KWin did not confirm modifier release')
        with self.assertRaisesRegex(RecipeBlocked, 'modifier release'):
            self.upload_from_dolphin(ctx)
        ctx.keys.assert_called_once_with('Ctrl+A')
        ctx.click_at.assert_not_called()

    def test_dolphin_refuses_ambiguous_or_unrelated_file_rows_before_input(self):
        for fault in ('duplicate', 'extra', 'wrong name', 'other pane', 'other window', 'wrong title', 'other pid', 'unplaced'):
            with self.subTest(fault=fault):
                ctx = self.dolphin()
                if fault == 'duplicate':
                    ctx.files.append(ctx.files[0])
                elif fault == 'extra':
                    ctx.files.append(dict(ctx.files[0], name='extra.txt'))
                elif fault == 'wrong name':
                    ctx.files[1]['name'] += '.bak'
                elif fault == 'other pane':
                    ctx.files[1]['ancestors'][0]['rect'][0] += 500
                elif fault == 'other window':
                    ctx.files[1]['window_id'] = 'other'
                elif fault == 'wrong title':
                    ctx.files[1]['window'] = 'other folder — Dolphin'
                elif fault == 'other pid':
                    ctx.geometry.return_value['pid'] = 8
                else:
                    ctx.files[1]['rect'] = None
                with self.assertRaises(RecipeFailed):
                    self.upload_from_dolphin(ctx)
                ctx.keys.assert_not_called()
                ctx.click_at.assert_not_called()

    def test_dolphin_must_keep_the_selection_until_the_upload_click(self):
        for fault in ('collapsed', 'foreign popup', 'disabled', 'window changed', 'pane changed', 'extra selection'):
            with self.subTest(fault=fault):
                ctx = self.dolphin()
                def frame(label):
                    if label == 'right-click-menu':
                        if fault == 'collapsed':
                            ctx.files[1]['states']['selected'] = False
                        elif fault == 'foreign popup':
                            ctx.menu['popup']['pid'] = 8
                        elif fault == 'disabled':
                            ctx.menu['enabled'] = False
                        elif fault == 'window changed':
                            ctx.geometry.return_value = dict(ctx.geometry.return_value, window_id='replacement')
                        elif fault == 'pane changed':
                            ctx.files = [dict(r, ancestors=[dict(role='list', rect=[40, 40, 500, 400])]) for r in ctx.files]
                        else:
                            ctx.files.append(dict(ctx.files[0], name='extra.txt'))
                ctx.frame.side_effect = frame
                with self.assertRaises(RecipeFailed):
                    self.upload_from_dolphin(ctx)
                ctx.click_at.assert_called_once_with(140, 85, button='right', head=0)

    def test_a_running_file_manager_goes_first_and_only_the_owned_window_is_used(self):
        ctx = self.context()
        ctx.shell = Mock(side_effect=[dict(returncode=1), dict(returncode=0), dict(returncode=1)])
        ctx.wait = lambda predicate, what, **kwargs: next(v for v in iter(predicate, None) if v)
        ctx.keys = Mock()
        scope = SimpleNamespace(root='/synthetic', token='a'*32, write=Mock(), launch=Mock(), defer=Mock())
        with patch.object(outcomes.history, '_wait_window'):
            role, name, _, _ = outcomes._file_manager_window(ctx, scope, dict(process='nemo', command=['nemo'], quit=['nemo', '--quit'], view_keys=['Ctrl+2']))
        self.assertEqual(ctx.shell.call_args_list[0].args[0], 'nemo --quit')
        self.assertEqual(ctx.shell.call_count, 3)
        scope.launch.assert_called_once_with(['nemo', '/synthetic/fm-aaaaaaaa'], name='file-manager')
        self.assertEqual(name, 'fm-aaaaaaaa.txt')
        with patch.object(outcomes.history, '_wait_window'):
            role, name, digests, _ = outcomes._file_manager_window(ctx, scope, dict(process='nemo', command=['nemo']), 3)
        self.assertEqual(name, 'fm-aaaaaaaa-1.txt')
        self.assertEqual(sorted(digests), ['fm-aaaaaaaa-1.txt', 'fm-aaaaaaaa-2.txt', 'fm-aaaaaaaa-3.txt'])
        self.assertEqual(len(set(digests.values())), 3)
        self.assertEqual(ctx.profile['windows'][role]['title'], 'fm\\-aaaaaaaa')
        ctx.keys.assert_called_once_with('Ctrl+2')


class ClipboardContext:
    def __init__(self, session='wayland'):
        self.profile = {'session': session}
        self._fixture_manager = SimpleNamespace(scope=object())
        self.notes = []

    def expect(self, value, message):
        if not value:
            raise RecipeFailed(message)

    def wait(self, predicate, what, **kwargs):
        if what in ('two seconds after Quit', 'two seconds after restart'):
            return True
        value = predicate()
        self.expect(value, 'timeout: '+what)
        return value

    def note(self, value):
        self.notes.append(value)

    def blocked(self, message):
        raise RecipeBlocked(message)


class LogWhenItFails(unittest.TestCase):
    """putgd/put.gd-desktop#4296: Copy text failed now and then, and the receipt did not say why."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.logs = self.root / 'state/putgd/logs'
        self.logs.mkdir(parents=True)
        self.ctx = ClipboardContext()
        self.ctx.evidence = Evidence(self.root / 'run')
        self.ctx.shell = Mock(side_effect=lambda script: dict(zip(('returncode', 'stdout'), (
            (done := subprocess.run(['sh', '-c', script], env={**os.environ, 'XDG_STATE_HOME': str(self.root / 'state')},
                                    capture_output=True, text=True)).returncode, done.stdout))))
        self.kept = self.root / 'run/putgd-log.json'

    def fail(self, error):
        with self.assertRaises(type(error)) as raised, outcomes._log_when_it_fails(self.ctx):
            raise error
        self.assertIs(raised.exception, error)

    def test_the_newest_records_of_every_log_file_are_kept_in_order_without_secrets(self):
        row = lambda n, **more: json.dumps({'time': '2026-12-30T14:%02d:00.000Z' % n, 'message': 'record %d' % n, **more})
        # The later file name holds the older records, and the last line was cut short.
        (self.logs / 'putgd-2-1-1.jsonl').write_text('\n'.join(row(n) for n in range(30)) + '\nnot json\n[]\n')
        (self.logs / 'putgd-1-1-1.jsonl').write_text(
            '\n'.join(row(n) for n in range(30, 59)) + '\n' + row(59, fields={'token': 'Synthetic-9f2c-value'}) + '\n'
            + row(60, category='putgd.capture') + '\n{"time": "2026')
        self.fail(RecipeFailed('Copy text completed and copied'))
        kept = json.loads(self.kept.read_text())
        self.assertEqual([r['message'] for r in kept], ['record %d' % n for n in range(1, 61)])
        self.assertEqual(kept[-1]['category'], 'putgd.capture')
        self.assertNotIn('Synthetic-9f2c-value', self.kept.read_text())
        self.assertEqual(self.ctx.notes, ['putgd-log.json holds 60 log records'])
        self.assertTrue(self.ctx.evidence.scan()['passed'])

    def test_a_log_that_cannot_be_read_does_not_take_the_place_of_the_failure(self):
        self.ctx.shell = Mock(return_value={'returncode': 1, 'stdout': ''})
        self.fail(RecipeFailed('Copy text completed and copied'))
        self.assertFalse(self.kept.exists())
        self.assertEqual(self.ctx.notes, ["put.gd's log is not known: the program that reads it failed"])

    def test_copy_text_keeps_the_log_before_the_cleanup_also_when_only_a_banner_is_wrong(self):
        (self.logs / 'putgd-1-1-1.jsonl').write_text('{"time": "2026-12-30T14:00:00.000Z", "message": "synthetic"}\n')
        self.ctx.destination, self.ctx.fixture = 'local', Mock()
        kept = []
        scope = Mock(close=Mock(side_effect=lambda: kept.append(self.kept.exists())))
        for wrong, banners in ((Mock(side_effect=RecipeFailed('no copy')), []), (Mock(), ['Text recognition failed'])):
            self.kept.unlink(missing_ok=True)
            self.ctx.app_error_banners = Mock(return_value=banners)
            with self.subTest(banners), patch.multiple(outcomes, disposable=Mock(return_value=True), Scope=Mock(return_value=scope),
                                                       _frame=Mock(), _copy_text=wrong, _quick_redact=Mock()), self.assertRaises(RecipeFailed):
                outcomes.copy_text(self.ctx)
        self.assertEqual(kept, [True, True])

    def test_a_check_that_passes_or_is_stopped_is_asked_nothing(self):
        with outcomes._log_when_it_fails(self.ctx):
            pass
        self.fail(Stopped('over'))
        self.ctx.shell.assert_not_called()
        self.assertFalse(self.kept.exists())


class TrayOracle(unittest.TestCase):
    """v26.1220.8981-nightly: #2793 added Shorten clipboard link to Files & albums and the lane oracle
    kept the old list, so the tray cell went red on every row. tray_menu_contract renders ui/TrayMenu's
    lane menu into tests/fixtures/tray/lane-menu.txt; this keeps the oracle on that same file."""

    VALUES = {'Capture delay: none': 'Capture delay: *', 'Output': 'Output: *'}

    def fixture(self):
        """Top-level rows and each submenu's rows as NativeTray serves them: separators left out,
        Info and Choice rows kept (they only sit in the two settings submenus today)."""
        path = Path(__file__).resolve().parents[1]/'fixtures'/'tray'/'lane-menu.txt'
        top, submenus, current = [], {}, None
        for line in path.read_text(encoding='utf-8').splitlines():
            row = re.fullmatch(r'(?P<indent>(?:    )*)(?P<body>\S.*?)    #\d+', line)
            self.assertIsNotNone(row, 'unexpected fixture line: '+line)
            depth, label = len(row['indent'])//4, row['body']
            self.assertTrue(depth == 0 or (depth == 1 and current is not None), 'unexpected nesting: '+line)
            if label == '────':
                current = None if depth == 0 else current
                continue
            submenu = label.endswith('▸')
            label = label.removesuffix('▸').strip()
            if depth == 0:
                top.append(self.VALUES.get(label, label))
                current = label if submenu else None
                if submenu:
                    submenus[label] = []
            else:
                submenus[current].append(label)
        return top, submenus

    def test_top_level_rows_match_the_app(self):
        top, _ = self.fixture()
        self.assertEqual(list(outcomes.tray_layout(encrypted_upload=True)), top)

    def test_copy_rows_follow_the_build_even_when_actions_are_disabled(self):
        old = ('Copy text from region', 'Copy image from region')
        current = old + ('Pick screen color', 'Pixel ruler')
        ctx = Mock()
        ctx.expect = self.assertTrue
        def check(actions, labels):
            capture = {name: {'available': False} for name in actions}
            ctx.call.return_value = {'source': {'capture': capture}}
            menus = outcomes._lane_tray_submenus()
            menus['Copy from region'] = labels
            rows = [dict(label=name, submenu=True, children=[dict(label=s, visible=True) for s in children])
                    for name, children in menus.items()]
            outcomes._verify_served_submenus(ctx, rows)

        actions = ('pickcolor', 'ruler')
        check((), old)
        check(actions, current)
        pins = ('Pin to screen', 'Close all pins')
        both = actions + ('pin',)
        check(('pin',), old + pins)
        check(both, current + pins)
        for advertised, wrong in [((), old + pins), (('pin',), old), (actions, current + pins),
                                  (both, current), (both, current + pins[:1]), (both, current + pins[1:]),
                                  (both, current + pins[::-1]), (both, old + pins + current[2:]),
                                  ((), current), (actions, old), (actions, current[:-1]),
                                  (actions, old + current[2:][::-1]), (actions[:1], current)]:
            with self.subTest(advertised=advertised, wrong=wrong), self.assertRaises(AssertionError):
                check(advertised, wrong)

    def test_a_tray_without_a_record_has_its_submenus_read_on_the_screen(self):
        """Ubuntu's X11 session: the whole menu is read with each submenu open, whose rows stand below its name."""
        capture, layout = dict.fromkeys(('pickcolor', 'ruler', 'pin')), outcomes.tray_layout()
        menus = outcomes._lane_tray_submenus()
        row = lambda name, y, parent='menu item': dict(name=name, rect=[1700, y, 90, 18], ancestors=[{'role': 'panel'}, {'role': parent}])
        def look(rows_of, below=0):
            opened, ctx = [], Mock()
            ctx.expect, ctx.call.return_value = self.assertTrue, {'source': {'capture': capture}}
            ctx.wait = lambda ready, words, timeout: next((True for _ in range(4) if ready()), None) or self.fail(words)
            def accessible(query):
                names = [name.replace('*', 'mixed\t') for name in layout]
                if opened:
                    at = names.index(opened[0]) + 1 + below
                    names[at:at] = [name + '\tCtrl+1' for name in rows_of(opened[0])]
                return [row('Wed 7:15', 1, 'panel'), *(row(name, 100 + 30 * i) for i, name in enumerate(names))][::-1]
            ctx.accessible = accessible
            def press(_ctx, name, role):
                opened.remove(name) if name in opened else opened.append(name)
            with patch.object(outcomes.tray, '_press', press), patch.object(outcomes.tray, '_profile', return_value={'icon': {'application': 'gnome-shell*'}}):
                outcomes._verify_shown_submenus(ctx, layout)
        look(menus.get)
        # A row that also stands in the menu itself is as wrong inside a submenu as any other.
        for wrong in (lambda name: menus[name][:-1], lambda name: menus[name][::-1], lambda name: (*menus[name], 'Another'), lambda name: (),
                      *(lambda name, own=own.replace('*', 'mixed'): (*menus[name], own) for own in layout),
                      lambda name: ('Settings', *menus[name])):
            with self.assertRaises(AssertionError):
                look(wrong)
        with self.assertRaises(AssertionError):
            look(menus.get, below=1)

    def test_every_action_submenu_matches_the_app(self):
        _, submenus = self.fixture()
        lane = outcomes._lane_tray_submenus()
        for name, rows in lane.items():
            self.assertEqual(list(rows), submenus.get(name), name)
        # A new action submenu in the app needs its rows in the oracle too.
        settings = {'Capture delay: none', 'Output'}
        self.assertLessEqual(settings, set(submenus))
        self.assertEqual(sorted(set(submenus)-settings), sorted(lane))


def elf(needed, wide=True):
    """A minimal little-endian ELF: a null section, .dynstr and .dynamic naming NEEDED."""
    import struct
    strings = b'\0'+b''.join(n.encode()+b'\0' for n in needed)
    offsets = [1+sum(len(n)+1 for n in needed[:i]) for i in range(len(needed))]
    entry = '<qQ' if wide else '<iI'
    dynamic = b''.join(struct.pack(entry, 1, o) for o in offsets)+struct.pack(entry, 5, 0)+struct.pack(entry, 0, 0)
    header = 64 if wide else 52
    shentsize = 64 if wide else 40
    strings_at, dynamic_at = header, header+len(strings)
    shoff = dynamic_at+len(dynamic)
    section = '<IIQQQQIIQQ' if wide else '<IIIIIIIIII'
    sections = (struct.pack(section, *[0]*10)
                + struct.pack(section, 0, 3, 0, 0, strings_at, len(strings), 0, 0, 1, 0)
                + struct.pack(section, 0, 6, 0, 0, dynamic_at, len(dynamic), 1, 0, 8, struct.calcsize(entry)))
    ident = b'\x7fELF'+bytes([2 if wide else 1, 1, 1])+b'\0'*9
    if wide:
        head = ident+struct.pack('<HHIQQQIHHHHHH', 3, 62, 1, 0, 0, shoff, 0, header, 0, 0, shentsize, 3, 1)
    else:
        head = ident+struct.pack('<HHIIIIIHHHHHH', 3, 3, 1, 0, 0, shoff, 0, header, 0, 0, shentsize, 3, 1)
    return head+strings+dynamic+sections


class IdleLibssl(unittest.TestCase):
    """v26.1220.8981-nightly, NixOS flake: nixpkgs' libQt6Core.so.6 names libssl.so.3 in DT_NEEDED,
    so libssl is mapped before main() in every Qt process there. Only that excuses it."""

    ROLLUP = 'Rss: 12348 kB\nPss: 7713 kB\nPrivate_Clean: 100 kB\nPrivate_Dirty: 6580 kB\nSwap: 0 kB\n'

    def reading(self, names, qtcore_needed=None):
        value = dict(rollup=self.ROLLUP, rssAnonKb=6144, names=names, load=0.1, cpus=2)
        if qtcore_needed is not None:
            value['qtcoreNeeded'] = qtcore_needed
        return value

    def test_elf_needed_reads_dt_needed(self):
        for wide in (True, False):
            self.assertEqual(outcomes.elf_needed(elf(['libz.so.1', 'libssl.so.3', 'libcrypto.so.3'], wide)),
                             ['libz.so.1', 'libssl.so.3', 'libcrypto.so.3'])
        self.assertEqual(outcomes.elf_needed(b'not an elf'), [])

    def test_libssl_named_by_the_mapped_qtcore_is_recorded_not_red(self):
        names = ['libQt6Core.so.6', 'libcrypto.so.3', 'libssl.so.3']
        summary = outcomes.idle_summary(self.reading(names, outcomes.elf_needed(elf(['libssl.so.3', 'libcrypto.so.3']))), 0.1, 20)
        self.assertEqual(summary['forbidden'], [])
        self.assertEqual(summary['libssl'], 'qtcore-dt-needed')
        self.assertEqual(summary['rssAnonKb'], 6144)
        self.assertEqual(summary['libcrypto'], ['libcrypto.so.3'])
        outcomes.judge_idle(summary)

    def test_libssl_without_qtcore_needing_it_is_red(self):
        names = ['libQt6Core.so.6', 'libcrypto.so.3', 'libssl.so.3']
        for needed in (None, outcomes.elf_needed(elf(['libcrypto.so.3']))):
            summary = outcomes.idle_summary(self.reading(names, needed), 0.1, 20)
            self.assertEqual(summary['forbidden'], ['libssl.so.3'])
            self.assertNotIn('libssl', summary)
            with self.assertRaisesRegex(RecipeFailed, 'libssl.so.3'):
                outcomes.judge_idle(summary)

    def test_network_and_tls_plugins_stay_red_when_qtcore_needs_libssl(self):
        for extra in ('libQt6Network.so.6', 'libqopensslbackend.so', 'libqcertonlybackend.so', 'libqgnutlsbackend.so'):
            names = ['libQt6Core.so.6', 'libssl.so.3', extra]
            summary = outcomes.idle_summary(self.reading(names, ['libssl.so.3']), 0.1, 20)
            self.assertEqual(summary['forbidden'], [extra])


if __name__ == '__main__':
    unittest.main()
