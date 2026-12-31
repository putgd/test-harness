#!/usr/bin/env python3
"""History recipe contract tests. This fake is not desktop acceptance evidence."""
from __future__ import annotations

import contextlib
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.lab.surface_driver import probe, profiles
from tools.lab.surface_driver.api import REGISTRY, Context, Frame, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.recipes import history


class FakeContext(Context):
    red = False
    desktop = 'mint-cinnamon-x11'
    host = 'boat'
    placement = 'boat'
    package = 'deb'
    destination = 's3'
    profile = {}
    floor = (620, 560)

    def __init__(self, needs=(), fault=None):
        self.needs = needs
        self.fault = fault
        self.events = []
        self.frames = []
        self.reviews = []
        self.focused_control = ''
        self.typed = ''
        self.clipboard = ''
        self.category_index = -1
        self.window = dict(x=100, y=80, width=1400, height=950, scale=1, pid=123)
        self.minimized = False
        self.closed = False
        self.saved_window = None
        self.preview = False
        self.receipt = False
        # The expanded receipt starts below the details pane's visible end.
        self.receipt_top = 900
        self.chooser = False
        self.question = None
        self.menu = None
        self.help = False
        self.total = 60 if 'history_paging' in needs else 2 if 'history_pair' in needs else 5
        self.operations = {i: {'id': i, 'state': 'running'} for i in ('op-1', 'op-2')}
        self.local = {'status': 'saved', 'path': '/tmp/private/copy.png'}
        self.remote = 'present'
        self.upload = 'failed'
        self.query = dict(limit=50, offset=0, search='', category='', uploadStatus='')
        self.selected = []
        self.grid = False
        self.details = False
        # #1396: in the wide list the pane follows the selection only while
        # details are wanted; closeDetails remembers "closed" there.
        self.details_wanted = True
        self.active = 2 if 'history_active_uploads' in needs else 0
        self.confirmation = {'open': False, 'operationIds': []}
        self.saved = 'history_saved_copy' in needs
        self.folder = {}
        self.fixture_row = {'id': 'image-1', 'name': 'surface-history-image.png', 'operation_id': 'op-1'}
        self.build = {'version': '26.1029.42-nightly', 'commit': '0123456789'}

    def fixture(self, name):
        self.events.append(('fixture', name))
        if name not in self.needs:
            raise AssertionError('undeclared fixture ' + name)
        row = dict(self.fixture_row)
        if name == 'launcher':
            return SimpleNamespace(executable='putgd')
        if name == 'history-row':
            return SimpleNamespace(id='image-1', history_id='image-1', row=row, operation_id='op-1')
        if name == 'history_window':
            return {'header_drag_point': [450, 104]}
        if name == 'history_rows':
            return {'image': row, 'category_counts': {'': 5, 'images': 2, 'videos': 1, 'links': 0, 'text+other': 2, 'failed': 1}}
        if name == 'history_pair':
            return {'ids': ['image-1', 'image-2'], 'bytes': 3 * 1024 * 1024}
        if name == 'history_paging':
            return {'total': 60}
        if name == 'history_active_uploads':
            return {'operation_ids': ['op-1', 'op-2']}
        if name == 'history_retry_upload':
            self.operations['op-1']['state'] = 'partial'
        if name == 'history_retry_local':
            self.operations['op-1']['state'] = 'failed'
            self.local = {'status': 'failed', 'path': ''}
        if name == 'history_saved_copy':
            row.update(save=lambda name: ('/tmp/private/copy.png', 0), same=lambda path: None)
        return row

    def state(self):
        counts = {'': 5, 'images': 2, 'videos': 1, 'links': 0, 'text+other': 2}
        total = (counts.get(self.query['category'], 5) if self.query['category'] else self.total)
        if self.query['uploadStatus'] == 'failed':
            total = 1
        rows = min(total, 50)
        if self.query['search']:
            total = rows = len(self.matching(self.query['search']))
        return dict(busy=False, query=copy.deepcopy(self.query), rows=rows, total=total,
                    selectedIds=list(self.selected), selectedRows=len(self.selected), gridMode=self.grid,
                    activeFilters=['Upload state: Uploaded'] if self.query['uploadStatus'] and self.query['uploadStatus'] != 'failed' else [],
                    detailsWanted=self.details_wanted, detailsOpen=self.details, inspectorVisible=self.pane(),
                    canExpandPreview=self.pane(),
                    previewExpanded=self.preview, selectionSummary={'bytes': 3 * 1024 * 1024},
                    activeOperationCount=self.active, cancelAllConfirmation=copy.deepcopy(self.confirmation),
                    savedCopyVisible=self.saved, savedPath='/tmp/private/copy.png', savedCopyFolder=self.folder)

    def pane(self):
        return bool(self.selected) and (self.details if self.grid else self.details_wanted)

    def matching(self, text):
        # The resident's search is a case-insensitive substring of the name;
        # a second, similarly named record shares every short prefix.
        names = {'image-1': self.fixture_row['name'], 'image-2': 'surface-history-image-2.png'}
        return [{'id': i, 'name': n} for i, n in names.items() if text.lower() in n.lower()]

    def detail(self):
        return dict(id='image-1', name=self.fixture_row['name'], bytes=1024 * 1024,
                    records=[{'id': 'image-1'}], local=copy.deepcopy(self.local),
                    remoteStatus=self.remote, uploadStatus=self.upload)

    def view(self, method, params=None):
        self.events.append(('view', method, params))
        if method == 'ui.show':
            if params != {'view': 'history'}:
                raise AssertionError('invalid ui.show params')
            self.minimized = self.closed = False
            return {'shown': 'history'}
        if method != 'ui.history':
            raise AssertionError('unexpected setup mutation: ' + method)
        action = params['action']
        if action == 'clearFilters':
            self.query.update(search='', category='', uploadStatus='', offset=0)
        elif action == 'closePreview':
            self.preview = False
        elif action == 'closeDetails':
            if self.grid:
                self.details = False
            else:
                self.details_wanted = False
        elif action == 'toggleDetails':
            if self.selected and self.grid:
                self.details = not self.details
            else:
                self.details_wanted = not self.details_wanted
        elif action == 'clearSelection':
            self.selected = []
        else:
            raise AssertionError('unexpected setup action: ' + action)
        return self.state()

    def call(self, method, params=None):
        self.events.append(('call', method, params))
        if method == 'ui.history':
            if params != {'action': 'inspect'}:
                raise AssertionError('interaction used resident mutation instead of input')
            return self.state()
        if method == 'ui.viewState':
            return {'state': 'ready'}
        if method == 'history.detail':
            return self.detail()
        if method == 'history.list':
            if set(params) != {'search', 'limit'}:
                raise AssertionError('unexpected history.list query')
            return {'records': self.matching(params['search'])[:params['limit']]}
        if method == 'delete.prepare':
            return {'targets': [{'historyId': 'image-1'}]}
        if method == 'ui.fileDialog':
            if params['action'] != 'inspect':
                raise AssertionError('file chooser mutation')
            return {'open': self.chooser, 'mode': 'save' if self.chooser else None}
        if method == 'operation.cancel':
            return {'cancelled': True}
        if method == 'operation.inspect':
            return copy.deepcopy(self.operations[params['id']])
        if method == 'ui.snapshot':
            return {'build': self.build, 'residentEpoch': 'resident-1'}
        raise AssertionError('unknown production method ' + method)

    def click(self, control, window, button='left', offset=None):
        aliases = {
            'text:More selection actions': 'historySelectionMore', 'text:Advanced original receipt details': 'historyDetails',
            'text:Retry upload': 'retryOperation', 'text:Retry local save': 'retryOperation',
            'text:Next': 'historyNext', 'text:Previous': 'historyPrevious',
            'text:Maximize': 'windowMaximize', 'text:Restore': 'windowMaximize',
            'text:Minimize': 'windowMinimize', 'text:Close window': 'windowClose',
            'text:Clear selection': 'historyClearSelection', 'text:Clear filters': 'historyClearFilters',
            'text:Keep uploading': 'historyKeepUploading', 'text:Cancel 2 uploads': 'historyConfirmCancelAll',
            'text-glob:* more active': 'historyMoreActive', 'text-glob:Cancel this upload:*': 'cancelBannerOperation',
            'text-glob:Cancel all (*)…': 'cancelAllBannerOperations', 'text:Upload state': 'historyAddFilteruploadStatus',
            'text:Save a copy…': 'saveHistoryAsAction', 'text:Close preview': 'closeHistoryPreview',
            'text:Delete from destination…': 'deleteHistoryRemote',
            'text:Show the full deletion preparation': 'deleteConfirmationDetailsExpanded',
            'text:Copy technical details': 'copyDeletionTechnicalDetails',
            'text-glob:Delete * file*': 'confirmActionButton',
            'text:Clear temporary files': 'confirmDiscard', 'text:Clear history records': 'confirmDiscard',
        }
        control = aliases.get(control, control)
        self.events.append(('click', control, window, button))
        self.focused_control = 'historySearch' if control == 'historyList' and self.fault == 'list-cannot-focus' else control
        if control == 'historyCategoryMenu':
            self.category_index = -1
        if control == 'applicationMenu':
            self.menu = 'app'
        elif control == 'text:How capture actions work':
            self.menu = None
            self.help = True
        elif control == 'text:Close':
            self.help = False
        elif control == 'historyGridMode':
            self.grid = True
        elif control == 'historyListMode':
            self.grid = False
            self.details = False
        elif control == 'historyList':
            self.selected = [] if self.fault == 'row-click-no-effect' else ['image-1']
            self.details = self.grid and button == 'left'
        elif control == 'historyClearFilters':
            self.query['uploadStatus'] = ''
            if self.fault == 'clear-drops-search':
                self.query['search'] = ''
        elif control == 'historyPreview' or control == 'expandHistoryPreview':
            self.preview = self.fault != 'preview-no-effect'
        elif control == 'closeHistoryPreview':
            self.preview = False
            self.focused_control = 'historyPreview'
        elif control == 'historyReceiptExpanded':
            self.receipt = not self.receipt
        elif control == 'historyClearSelection':
            self.selected = []
        elif control == 'historyNext':
            self.query['offset'] = 50
        elif control == 'historyPrevious':
            self.query['offset'] = 0
        elif control == 'text:Copy details':
            self.menu = None
            self.clipboard = json.dumps({'records': [{'id': 'wrong' if self.fault == 'wrong-details' else 'image-1'}]})
        elif control == 'saveHistoryAsAction':
            self.chooser = True
        elif control == 'copyHistorySavedPath':
            self.clipboard = '/tmp/private/copy.png'
        elif control == 'showHistorySavedCopy':
            self.folder = {'opened': True}
        elif control == 'dismissHistorySavedCopy':
            self.saved = False
        elif control == 'retryOperation':
            self.operations['op-1']['state'] = 'failed' if self.local['status'] == 'failed' else 'partial' if self.fault == 'upload-partial-result' else 'completed'
            if self.fault == 'retry-new-identity':
                self.operations['op-1']['id'] = 'replacement-operation'
            self.upload = 'uploaded'
            self.local = {'status': 'saved', 'path': '/tmp/private/copy.png'}
        elif control == 'historyMoreActive':
            self.query['uploadStatus'] = 'uploading'
        elif control == 'cancelBannerOperation':
            self.operations['op-1']['state'] = 'cancelled'
            self.active -= 1
        elif control == 'cancelAllBannerOperations':
            self.confirmation = {'open': True, 'operationIds': ['wrong'] if self.fault == 'wrong-cancel-ids' else ['op-1', 'op-2']}
        elif control == 'historyKeepUploading':
            self.confirmation['open'] = False
        elif control == 'historyConfirmCancelAll':
            self.confirmation['open'] = False
            for item in self.operations.values():
                item['state'] = 'cancelled'
            self.active = 0
        elif control == 'deleteHistoryRemote':
            self.question = 'delete'
        elif control == 'copyDeletionTechnicalDetails':
            self.clipboard = json.dumps({'targets': [{'historyId': 'wrong' if self.fault == 'wrong-delete-id' else 'image-1'}]})
        elif control == 'confirmCancel' or control == 'text:Cancel':
            self.question = None
        elif control == 'confirmActionButton':
            self.remote = 'removed'
        elif control == 'text:Clear temporary files…':
            self.question = 'cache'
        elif control == 'text:Clear history records…':
            self.question = 'clear'
        elif control == 'confirmDiscard':
            if self.question == 'clear':
                self.total = 0
        elif control == 'windowMinimize':
            self.minimized = self.fault != 'minimize-no-effect'
        elif control == 'windowClose':
            self.closed = self.fault != 'close-no-effect'
        elif control == 'windowMaximize':
            if self.saved_window:
                self.window, self.saved_window = self.saved_window, None
            else:
                self.saved_window = copy.deepcopy(self.window)
                self.window.update(x=0, y=0, width=1920, height=1080)
        elif control == 'historyAddFilteruploadStatus':
            self.focused_control = 'historyChoiceuploadStatus'
        elif control not in {
            'historySearch', 'historyCategoryMenu', 'historyFiltersExpanded',
            'historyAddFilteruploadStatus', 'historyChoiceuploadStatus', 'historyDetails',
            'historySelectionMore', 'historyInspectorMore', 'historyManagementExpanded',
            'deleteConfirmationDetailsExpanded',
        }:
            raise AssertionError('unexpected control: ' + control)

    def keys(self, *sequence):
        self.events.append(('keys', sequence))
        for key in sequence:
            if key == 'Home':
                # A Qt menu ignores Home, so nothing is chosen there until the first Down.
                if self.focused_control == 'historyList':
                    self.selected = ['image-1']
            elif key == 'Down' and self.focused_control == 'historyCategoryMenu':
                self.category_index += 1
            elif key == 'Return' and self.focused_control == 'historyCategoryMenu' and self.category_index >= 0:
                category = ['', 'images', 'videos', 'links', 'text+other', ''][self.category_index]
                self.query.update(category=category, uploadStatus='failed' if self.category_index == 5 else '')
            elif key == 'Down' and self.focused_control == 'historyChoiceuploadStatus':
                self.query['uploadStatus'] = 'uploaded'
            elif key == 'Backspace' and self.focused_control == 'historySearch':
                self.typed = ''
            elif key == 'Return' and self.focused_control == 'historySearch':
                self.query['search'] = self.typed
            elif key == 'Return' and self.focused_control == 'historyList':
                self.details = self.grid
            elif key == 'Shift+Down':
                self.selected = ['image-1', 'image-2']
            elif key == 'Tab' and self.fault != 'list-cannot-focus':
                self.focused_control = 'historyList'
            elif key == 'Esc':
                self.menu = None
                if self.preview:
                    self.preview = False
                    self.focused_control = 'historyPreview'
                elif self.chooser:
                    self.chooser = False
                else:
                    self.details = False
            elif key == 'Space' and self.focused_control == 'historyPreview':
                self.preview = True
            elif key in ('Menu', 'Shift+F10'):
                self.menu = 'row'
            elif key == 'Ctrl+C' and self.focused_control == 'historyDetails':
                self.clipboard = json.dumps(self.detail())

    def type_text(self, text):
        self.events.append(('type_text', text))
        if text:
            self.typed = text

    def focus(self, window, raise_window=True):
        self.events.append(('focus', window, raise_window))
        if window == 'historySaveDialog' and not self.chooser:
            raise AssertionError('chooser must be visible before binding input')

    def click_accessible(self, query, button='left'):
        raise AssertionError('app children must use the normal guarded window input path')

    def click_at(self, x, y, button='left', head=None):
        if (x, y) == (650, 620):
            name = self.pending_button
            return self.click(('text-glob:' if '*' in name else 'text:') + name, self.pending_button_window, button)
        if (x, y) == (720, 220):
            self.events.append(('delegate', copy.deepcopy(self.last_delegate_query)))
            return self.click('historyList', 'history', button)
        if (x, y) == (1250, 270):
            return self.click('historyClearFilters', 'history', button)
        if (x, y) == (1220, 220):
            return self.click('historyChoiceuploadStatus', 'history', button)
        if (x, y) in ((1220, 420), (1320, 420)):
            return self.click('historyPreview' if x == 1220 else 'expandHistoryPreview', 'history', button)
        self.events.append(('click', 'header', 'history', button))
        self.menu = 'header'

    def accessible(self, query):
        if query.get('role') == 'push button' and query.get('name') in ('Cancel', 'Keep uploading', 'Cancel 2 uploads', 'Delete * file*', 'Clear temporary files', 'Clear history records', 'Maximize', 'Restore', 'Minimize', 'Close window'):
            if query.get('pid') != 123 or not query.get('owned') or not query.get('within'):
                raise AssertionError('confirmation input must constrain native owner and dialog bounds')
            self.pending_button = query['name']
            self.pending_button_window = 'history' if query['name'] in ('Maximize', 'Restore', 'Minimize', 'Close window') else 'historyCancelAllConfirmation' if query['name'] in ('Keep uploading', 'Cancel 2 uploads') else 'historyConfirmAction'
            return [{'rect': [600, 600, 100, 40]}]
        if query.get('name') == 'Failed uploads':
            return [{'name': 'Failed uploads'}] if self.focused_control == 'historyCategoryMenu' else []
        if query.get('name') == 'Clear filters' and query.get('role') == 'push button':
            return [{'name': 'Clear filters', 'rect': [1200, 250, 100, 40]}]
        if query.get('name') == 'History items and upload activity':
            if query.get('states', {}).get('focused') and self.focused_control != 'historyList':
                return []
            return [{'name': query['name'], 'rect': [320, 200, 800, 650], 'pid': 123, 'states': {'focused': self.focused_control == 'historyList'}}]
        if query.get('role') == 'list item':
            if not query.get('owned') or query.get('pid') != 123 or query.get('within') != [320, 200, 800, 650]:
                raise AssertionError('row input requires the owned live list bounds')
            self.last_delegate_query = query
            return [{'rect': [320, 200, 800, 40], 'states': {'focused': self.focused_control == 'historyList'}}]
        if query.get('name') == 'Upload state' and query.get('role') == 'combo box':
            return [{'rect': [1200, 200, 40, 40]}]
        if query.get('name') in ('Advanced original receipt details', 'Delete from destination…',
                                 'Show advanced receipt details') and 'within' in query:
            # As the probe does: a node matches 'within' only by its centre.
            x, y, w, h = query['within']
            return [n for n in self.accessible({k: v for k, v in query.items() if k != 'within'})
                    if n.get('rect') and x <= n['rect'][0] + n['rect'][2] / 2 < x + w
                    and y <= n['rect'][1] + n['rect'][3] / 2 < y + h]
        if query.get('name') == 'Advanced original receipt details' and self.receipt:
            return [{'name': query['name'], 'rect': [1250, self.receipt_top, 340, 180]}]
        if query.get('name') == 'Delete from destination…' and query.get('role') == 'push button':
            # The pane's last control; scrolling to the end leaves it in place.
            return [{'name': query['name'], 'rect': [1250, max(self.receipt_top, 640) + 200, 200, 36]}]
        if query.get('name') == 'Show advanced receipt details':
            return [{'name': query['name'], 'rect': [1250, self.receipt_top - 40, 160, 30]}]
        if query.get('name') == 'Expand preview':
            if query.get('states') not in ({'focusable': True}, {'focusable': False}):
                raise AssertionError('image and glyph share their button role')
            return [{'rect': [1200 if query['states']['focusable'] else 1300, 400, 40, 40]}] if self.pane() else []
        if query.get('role') == 'menu item':
            return [{'name': n} for n in ({'How capture actions work', 'Check for updates', 'About put.gd', 'Quit put.gd'} if self.menu == 'app' else {'Minimize', 'Maximize', 'Close'} if self.menu == 'header' else {'Copy details'} if self.menu == 'row' else set())]
        if query.get('name') == 'How capture actions work':
            return [{'name': 'How capture actions work'}] if self.help else []
        if query.get('role') == 'page tab':
            return [{'name': query['name'], 'states': {'selected': query['name'] == 'History'}}]
        if query.get('name') == 'Help':
            return [{'name': 'Help'}] if self.help else []
        if 'within' in query:
            return [{'name': 'Application menu', 'role': 'push button',
                     'rect': [self.window['x'] + 5, self.window['y'] + 5, 24, 28]},
                    {'name': 'Navigation', 'role': 'page tab list',
                     'rect': [self.window['x'] + 450, self.window['y'] + 5, 300, 28]}]
        if query['name'].startswith('Total'):
            # The multi-selection summary lives in the details pane.
            return [{'name': 'Total size: 3 MB'}] if self.pane() and len(self.selected) > 1 else []
        return [{'name': 'Size: 1 MB · 640×320'}]

    def scroll(self, x, y, clicks, head=None, search=False):
        self.events.append(('scroll', x, y, clicks))
        # The pane's scroll range ends with the receipt inside it.
        self.receipt_top += 120 * clicks
        if self.fault != 'receipt-keeps-moving':
            self.receipt_top = max(self.receipt_top, 640)

    def clipboard_text(self, *, expected_json=None):
        return self.clipboard

    def windows(self, query=None):
        if self.closed or (self.minimized and not (query or {}).get('include_hidden')):
            return []
        return [{'title': 'put.gd', 'states': {'minimized': self.minimized}}]

    def geometry(self, window):
        return copy.deepcopy(self.window)

    def drag(self, start, end, button='left', steps=12):
        self.events.append(('drag', start, end))
        dx, dy = end[0] - start[0], end[1] - start[1]
        if start[1] < self.window['y'] + 48:
            self.window['x'] += dx
            self.window['y'] += dy
        else:
            scale = self.window['scale']
            self.window['width'] = max(self.floor[0], self.window['width'] + round(dx / scale))
            self.window['height'] = max(self.floor[1], self.window['height'] + round(dy / scale))

    def shell(self, script, timeout=60, cleanup=False):
        import shlex
        args = shlex.split(script)
        self.assert_launcher_args(args)
        self.events.append(('shell', script))
        if args[1] in ('--history', '--activity'):
            self.closed = self.minimized = False
        value = json.dumps(self.build) if args[1] == '--version-json' else 'putgd 26.1029.42-nightly\n' if args[1] == '--version' else ''
        return {'returncode': 0, 'stdout': value, 'stderr': ''}

    def assert_launcher_args(self, args):
        if len(args) != 2 or args[0] != 'putgd' or args[1] not in ('--version', '--version-json', '--history', '--activity'):
            raise AssertionError('nonliteral launcher command')

    def cli(self, *args, timeout=60):
        self.events.append(('cli', args))
        value = self.build if args[0] == '--version-json' else {}
        return {'returncode': 0, 'stdout': ('putgd-cli 26.1029.42-nightly\n' if self.fault == 'launcher-routed-to-client' else 'putgd 26.1029.42-nightly\n') if args[0] == '--version' else json.dumps(value), 'stderr': ''}

    def mcp(self, tool, arguments=None):
        self.events.append(('mcp', tool, arguments))
        return {'ok': True, 'result': {'capabilities': {}, 'diagnostics': {}, 'configuration': {}} if tool == 'inspect' else {'state': 'ready'}}

    def wait(self, predicate, what, timeout=10, interval=.2):
        for _ in range(3):
            result = predicate()
            if result:
                return result
        raise RecipeFailed(what)

    def frame(self, label, window=None, reference=None):
        self.frames.append((label, window, reference))
        return Frame(label, label + '.png', window, reference)

    def review(self, reason):
        self.reviews.append(reason)

    def note(self, text):
        self.events.append(('note', text))


class HistoryRecipeTests(unittest.TestCase):
    def test_refused_window_inventory_never_counts_as_absence(self):
        ctx = FakeContext()
        def windows(query):
            raise RecipeBlocked('accessibility walk incomplete: Message recipient disconnected from message bus without replying')
        ctx.windows = windows
        with self.assertRaises(RecipeBlocked):
            history._main_windows(ctx)


    def test_wrong_row_menu_receipt_fails(self):
        with self.assertRaisesRegex(RecipeFailed, 'selected receipt'):
            history.key_menu(FakeContext(('history-row',), fault='wrong-details'))

    def test_retry_replacing_operation_identity_fails(self):
        ctx = FakeContext(('history_retry_upload', 'history_retry_local'), fault='retry-new-identity')
        with self.assertRaisesRegex(RecipeFailed, 'preserves operation identity'):
            history.retry_upload(ctx)

    def test_wrong_cancel_identity_never_confirms(self):
        ctx = FakeContext(('history_active_uploads',), fault='wrong-cancel-ids')
        with self.assertRaisesRegex(RecipeFailed, 'exact active identities'):
            history.cancel_all(ctx)
        self.assertNotIn('historyConfirmCancelAll', [e[1] for e in ctx.events if e[0] == 'click'])
        self.assertTrue(all(op['state'] == 'running' for op in ctx.operations.values()))

    def test_the_deletion_check_has_time_for_its_two_questions(self):
        """Budgie, 2026-12-23: the first question alone took the 120 seconds. NixOS needed 107 for both."""
        found = [r for r in REGISTRY if r.function is history.delete_remote]
        self.assertEqual([r.timeout >= 300 for r in found], [True])

    def test_wrong_deletion_identity_never_confirms(self):
        ctx = FakeContext(('history_delete',), fault='wrong-delete-id')
        with self.assertRaisesRegex(RecipeFailed, 'exact fixture identity'):
            history.delete_remote(ctx)
        self.assertNotIn('confirmActionButton', [e[1] for e in ctx.events if e[0] == 'click'])
        self.assertEqual(ctx.remote, 'present')


    def test_failed_envelope_is_never_treated_as_result(self):
        with self.assertRaisesRegex(AssertionError, 'fixture_missing'):
            history._result({'ok': False, 'error': {'code': 'fixture_missing'}, 'result': {}})


class RetryPreview(unittest.TestCase):
    """Budgie, 2026-12-23: put.gd had loaded the picture by itself before the driver had found the button, and again while it looked at what was under the pointer."""
    def steps(self, red=False, states=()):
        states, did = iter([*states, {'canRetryPreview': True, 'previewExpanded': False}, {'canRetryPreview': False, 'previewExpanded': False}]), []

        def blocked(words):
            raise RecipeBlocked(words)
        ctx = SimpleNamespace(red=red, blocked=blocked, expect=lambda right, words: self.assertTrue(right, words), focus=lambda *_, **__: did.append('focus'),
                              shell=lambda script: did.append(script.split()[0]) or {'returncode': 0}, hover=lambda x, y, head: did.append('aims'),
                              _pointer_click=lambda x, y, button, head, guarded: did.append((x, y, head) if guarded else 'looks again'))
        with patch.object(history, '_window_node', lambda *_: did.append('found') or ({'head': 0}, {}, (7, 9))), \
                patch.object(history, '_state', lambda ctx: next(states)), patch.object(history.time, 'sleep'), \
                patch.object(history.in_turn, 'act', lambda ctx, do, seen, **_: (did.append('looks') if red else None, do(), seen())):
            try:
                history._retried(ctx, '/tmp/a.png', lambda: did.append('shown'), [])
            except RecipeBlocked as error:
                did.append(str(error))
        return did

    def test_the_button_is_found_before_the_picture_can_be_read_again(self):
        self.assertEqual(self.steps(), ['found', 'focus', 'aims', 'mv', (7, 9, 0), 'shown'])
        self.assertEqual(self.steps(red=True), ['found', 'focus', 'aims', 'mv', 'looks', (7, 9, 0), 'shown'])

    def test_a_picture_that_came_by_itself_does_not_count(self):
        itself = 'put.gd showed the picture by itself before Retry preview was pressed'
        self.assertEqual(self.steps(states=[{'canRetryPreview': False}]), ['found', 'focus', 'aims', 'mv', itself])
        came = [{'canRetryPreview': True}, {'previewExpanded': True}]
        self.assertEqual(self.steps(states=came), ['found', 'focus', 'aims', 'mv', (7, 9, 0), itself])


class SavedCopyStrip(unittest.TestCase):
    """put.gd takes the strip away after 10 seconds. The button on it never gets a place here, so the pointer can't hold it."""
    def outcome(self, closes_after):
        now, saves = [0.0], []

        def save(name):
            saves.append(now[0])
            return '/tmp/a.png', now[0]

        def accessible(query):
            now[0] += .3
            return []

        def wait(ready, words, timeout=10.0):
            end = now[0] + timeout
            while not (value := ready()):
                if now[0] >= end:
                    raise RecipeFailed(words)
                now[0] += .2
            return value

        def expect(right, words):
            if not right:
                raise RecipeFailed(words)

        def blocked(words, issue=None):
            raise RecipeBlocked(words, issue)
        ctx = SimpleNamespace(red=False, profile={}, accessible=accessible, wait=wait, expect=expect, blocked=blocked)
        with patch.object(history, '_row', lambda *_: {'save': save, 'same': Mock()}), patch.object(history, '_hover_history_node'), \
                patch.object(history, '_wait_window', lambda *_: dict(x=0, y=0, width=900, height=600, pid=1)), \
                patch.object(history, '_state', lambda ctx: {'savedCopyVisible': now[0] - saves[-1] < closes_after, 'savedPath': '/tmp/a.png'}), \
                patch.object(history, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: None)):
            try:
                history.saved_copy_strip(ctx)
            except (RecipeFailed, RecipeBlocked) as error:
                return type(error), str(error), len(saves)

    def test_a_strip_that_goes_too_early_fails(self):
        self.assertEqual(self.outcome(4), (RecipeFailed, 'known completed saved copy', 1))

    def test_a_strip_that_goes_on_time_before_the_pointer_is_there_is_no_fault(self):
        self.assertEqual(self.outcome(10), (RecipeBlocked, 'the strip was gone three times before the pointer got there', 3))


class SavedCopyOnUbuntuX11(unittest.TestCase):
    def setUp(self):
        ctx = self.ctx = FakeContext(('history_saved_copy',))
        ctx.profile = profiles.load_profile('ubuntu-gnome-x11')
        ctx.environment = {'target': {'session_type': 'x11', 'os': {'ID': 'ubuntu', 'VERSION_ID': '24.04'}}}
        ctx.window.update(name='put.gd', window_id='42', head=1, screen_x=80)
        frame = dict(name='put.gd', role='frame', pid=123, rect=[100, 80, 1400, 950])
        strip = dict(name='', role='filler', pid=123, rect=[100, 970, 1400, 60])
        shared = dict(owned=True, pid=123, window='put.gd', visible=True, showing=True, enabled=True,
                      objectName='', popup=None, states={'focused': False}, coordinate_space='desktop')
        self.page = [dict(shared, **frame), dict(shared, name='History items and upload activity', role='list')]

        def button(name, x, w):
            return dict(shared, name=name, role='push button', rect=[x, 980, w, 36], ancestors=[frame, strip])
        self.copy = button('Copy path', 1320, 100)
        self.show = button('Show in folder', 1190, 120)
        self.dismiss = button('Dismiss saved copy', 1430, 36)
        self.buttons = [self.copy, self.show, self.dismiss]
        ctx.accessible = Mock(side_effect=lambda q: [r for r in self.page + (self.buttons if ctx.saved else []) if probe.matches(r, q)])

        def click(x, y, head):
            if x == 1290:
                ctx.clipboard = ctx.path
            if x == 1368:
                ctx.saved = False

        ctx.hover, ctx.click_at = Mock(), Mock(side_effect=click)

    def read(self):
        return history._x11_saved_strip(self.ctx, self.ctx.window)

    def test_one_walk_requires_the_whole_strip_with_or_without_ids(self):
        self.copy['role'] = 'button'
        self.assertIs(self.read()['copyHistorySavedPath'], self.copy)
        self.ctx.accessible.assert_called_once_with(dict(owned=True, pid=123, window='put.gd', visible=True, showing=True))
        with patch.object(self, 'buttons', self.buttons + [dict(self.copy)]):
            self.assertRaises(RecipeBlocked, self.read)
        for node, control in zip(self.buttons, ('copyHistorySavedPath', 'showHistorySavedCopy', 'dismissHistorySavedCopy')):
            node['objectName'] = control
        self.assertIs(self.read()['dismissHistorySavedCopy'], self.dismiss)
        for extra in (self.copy, dict(self.show, enabled=False), dict(self.dismiss, role='label', name='Other')):
            with patch.object(self, 'buttons', self.buttons + [extra]):
                self.assertRaises(RecipeBlocked, self.read)

    def test_refuses_wrong_button_or_window_and_clipped_or_overlapping_controls(self):
        frame, strip = self.copy['ancestors']
        for change in (dict(owned=False), dict(pid=7), dict(window='Review'), dict(visible=False), dict(showing=False),
                       dict(enabled=False), dict(enabled=None), dict(role='label'), dict(name='Copy path now'),
                       dict(objectName='wrong'), dict(popup={'pid': 123}), dict(coordinate_space='window-relative'),
                       dict(rect=None), dict(rect=[1320, 980, 0, 36]), dict(rect=[1320, 980, 10, 36]),
                       dict(rect=[1320, 980, 120, 36]), dict(rect=[1320, 995, 100, 36]),
                       dict(ancestors=[]), dict(ancestors=[frame]), dict(ancestors=[frame, dict(strip, pid=7)]),
                       dict(ancestors=[frame, dict(strip, name='other')]), dict(ancestors=[frame, dict(strip, rect=None)]),
                       dict(ancestors=[dict(frame, rect=[99, 80, 1400, 950]), strip])):
            with self.subTest(change=change), patch.dict(self.copy, change):
                self.assertRaises(RecipeBlocked, self.read)
        for change in (dict(pid=None), dict(pid=0), dict(window_id=None), dict(name='Other'), dict(x=99)):
            with self.subTest(change=change), patch.dict(self.ctx.window, change):
                self.assertRaises(RecipeBlocked, self.read)

    def test_neither_a_partial_strip_nor_a_missing_history_tree_proves_absence(self):
        for leftover in (self.copy, self.show, self.dismiss, dict(self.copy, name='Other', objectName='copyHistorySavedPath')):
            with patch.object(self, 'buttons', [leftover]):
                self.assertRaises(RecipeBlocked, self.read)
        with patch.dict(self.page[1], objectName='historyList'):
            self.assertRaises(RecipeBlocked, self.read)
        self.ctx.saved = False
        self.assertEqual(self.read(), {})
        for page in ([], self.page[:1], self.page[1:], self.page * 2):
            with patch.object(self, 'page', page):
                self.assertRaises(RecipeBlocked, self.read)

    def exercise(self):
        from tools.lab.surface_driver.recipes import settings_folders
        ctx = self.ctx
        ctx.shell = Mock(return_value={'returncode': 0})
        row = ctx.fixture('history_saved_copy')

        def save(name):
            ctx.saved = True
            ctx.path = '/tmp/private/' + name
            return ctx.path, history.time.monotonic()

        def wait(ready, words, timeout=10):
            if timeout == 20:
                self.assertFalse(ready())
                ctx.saved = False
            return FakeContext.wait(ctx, ready, words, timeout)

        row.update(save=save, same=Mock())
        ctx.state = lambda: dict(savedCopyVisible=ctx.saved, savedPath=ctx.path)
        ctx.wait = wait
        with (patch.object(history, '_row', return_value=row), patch.object(history, '_focus_items'),
              patch.object(history, '_hover_history_node'), patch.object(history, 'write_clipboard'),
              patch.object(settings_folders, 'Folder') as folder, patch.object(history.time, 'sleep') as sleep,
              patch.object(history.in_turn, 'act', lambda ctx, do, seen, **kw: (do(), seen())),
              patch.object(history.in_turn, 'look', lambda ctx, breaks, seen, repair, **kw: seen()),
              patch.object(history.in_turn, 'found'), patch.object(history.in_turn, 'end')):
            history.saved_copy_strip(ctx)
        return folder.return_value, sleep, row['same']

    def test_fresh_points_for_hover_and_all_three_clicks(self):
        ctx = self.ctx
        folder, sleep, same = self.exercise()
        self.assertEqual(ctx.hover.call_args_list, [call(x, 998, head=1) for x in (1284, 1287, 1290)] * 3)
        self.assertEqual(ctx.click_at.call_args_list, [call(x, 998, head=1) for x in (1290, 1170, 1368)])
        self.assertEqual(ctx.events.count(('focus', 'history', False)), 6)
        self.assertEqual(same.call_args_list, [call('/tmp/private/saved-copy-%d.png' % n) for n in range(1, 4)])
        ctx.shell.assert_called_once_with('test -s /tmp/private/saved-copy-2.png')
        folder.shown.assert_called_once_with('private')
        folder.close.assert_called_once()
        sleep.assert_any_call(12)
        sleep.assert_any_call(3)

    def test_a_click_without_the_path_fails_and_keyboard_focus_cannot_prove_hover(self):
        with patch.object(self.ctx, 'click_at'):
            self.assertRaisesRegex(RecipeFailed, 'Copy path copies', self.exercise)
        self.dismiss['states'] = {'focused': True}
        self.assertRaisesRegex(RecipeBlocked, 'keyboard is on the strip', self.exercise)

    def test_each_move_is_guarded_and_a_cover_before_the_press_stops_it(self):
        from tests.desktop.test_surface_input_guards import context
        ctx, points = self.ctx, []
        driver, directory = context({'session': 'x11', 'screens': [dict(head=1, x=80, y=0, width=1920, height=1080)]})
        self.addCleanup(directory.cleanup)

        def foreground(kind, query):
            self.assertEqual(kind, 'foreground')
            self.assertEqual(query['geometry']['window_id'], '42')
            self.assertIsNone(query['popup'])
            if query['point']:
                points.append(query['point'])
            return dict(ok=len(points) < 4, obscuring_window='cover')

        driver.geometry, driver._probe, driver._try_clear_screen = ctx.geometry, foreground, lambda **kw: False
        ctx.focus, ctx.hover, ctx.click_at = driver.focus, driver.hover, driver.click_at
        self.assertRaisesRegex(RecipeFailed, 'is obscured by', self.exercise)
        self.assertEqual(points, [(1364, 998), (1367, 998), (1370, 998), (1370, 998)])
        self.assertEqual(driver.target.pointer.call_count, 3)
        driver.target.release_pointer.assert_not_called()

    def test_changed_target_after_hover_cannot_receive_a_click(self):
        self.ctx.hover.side_effect = lambda *args, **kwargs: self.copy.update(enabled=False)
        self.assertRaises(RecipeBlocked, self.exercise)
        self.ctx.hover.assert_called()
        self.ctx.click_at.assert_not_called()

    def test_changed_copy_window_or_refused_focus_stops_before_hover(self):
        ctx = self.ctx
        with patch.object(ctx, 'focus', side_effect=RecipeBlocked('covered')):
            self.assertRaisesRegex(RecipeBlocked, 'covered', self.exercise)
        with patch.object(ctx, 'focus', side_effect=lambda *a, **kw: ctx.window.update(window_id='43')):
            self.assertRaisesRegex(RecipeBlocked, 'moved or changed', self.exercise)
        self.assertRaisesRegex(RecipeBlocked, 'changed before input', history._x11_saved_point, ctx, 'copyHistorySavedPath', '/other')
        ctx.hover.assert_not_called()
        ctx.click_at.assert_not_called()

    def test_other_targets_still_ask_for_the_object_name(self):
        ctx = self.ctx
        for fields in (dict(package='appimage'), dict(environment={}), dict(profile=dict(ctx.profile, desktop='kubuntu-kde-x11')),
                       dict(profile=dict(ctx.profile, at_spi={'object_names': True}))):
            with patch.multiple(ctx, **fields), patch.object(history, '_window_node', side_effect=RecipeBlocked('by id')) as find:
                self.assertRaisesRegex(RecipeBlocked, 'by id', self.exercise)
                self.assertEqual(find.call_args.args[2], {'objectName': 'copyHistorySavedPath'})
        ctx.hover.assert_not_called()


class HistorySize(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeContext(('history-row',))
        self.ctx.profile = {'session': 'wayland'}
        self.ctx.window.update(width=1440, height=880)
        self.probe = self.enterContext(patch.object(history, 'python', return_value={'returncode': 0, 'stdout': '[1920, 1040, 1]'}))
        self.enterContext(patch.object(history, '_row'))
        self.sizes = []

        def drag(start, end):
            FakeContext.drag(self.ctx, start, end)
            self.sizes.append((self.ctx.window['width'], self.ctx.window['height']))
        self.ctx.drag = drag

    def test_corner_drag_reaches_the_minimum_then_resizes_freely_and_returns(self):
        history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [(620, 560), (640, 760), (1440, 880)])
        self.assertEqual([f[0] for f in self.ctx.frames], ['before', 'after', 'half-tile'])
        self.assertIn(('call', 'ui.viewState', None), self.ctx.events)
        self.assertEqual(self.probe.call_args.args[2:], ('wayland', 820, 520))

    def test_fitted_launch_and_shorter_half_tile(self):
        self.probe.return_value['stdout'] = '[1366, 768, 1]'
        self.ctx.window.update(width=1342, height=720)
        history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [(620, 560), (683, 720), (1342, 720)])

    def test_room_also_bounds_the_minimum(self):
        self.probe.return_value['stdout'] = '[1024, 536, 1]'
        self.ctx.window.update(width=1000, height=488)
        self.ctx.floor = (620, 488)
        history.minimum_size(self.ctx)
        self.assertEqual(self.sizes, [(620, 488), (1000, 488)])

    def test_a_short_screen_still_requires_a_resize_without_claiming_a_half_tile(self):
        self.probe.return_value['stdout'] = '[1280, 680, 1]'
        self.ctx.window.update(width=1256, height=632)
        history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [(620, 560), (1256, 632)])
        self.assertEqual([f[0] for f in self.ctx.frames], ['before', 'after'])

    def test_no_room_to_shrink_cannot_prove_a_resize(self):
        self.probe.return_value['stdout'] = '[640, 600, 1]'
        self.ctx.window.update(width=616, height=552)
        with self.assertRaisesRegex(RecipeBlocked, 'cannot shrink'):
            history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [])

    def test_hyprland_floats_at_the_fitted_size_before_dragging(self):
        self.ctx.profile['compositor'] = {'kind': 'hyprctl'}
        self.probe.return_value['stdout'] = '[1280, 680, 1]'
        def floating(ctx, width, height):
            ctx.window.update(width=width, height=height)
        with patch('tools.lab.surface_driver.recipes.shell_menus._as_wide_as', side_effect=floating) as setup:
            history.minimum_size(self.ctx)
        setup.assert_called_once_with(self.ctx, 1256, 632)
        self.assertEqual(self.sizes, [(620, 560), (1256, 632)])

    def test_wayland_scale_applies_only_to_input(self):
        self.ctx.window.update(scale=1.5, screen_x=80, screen_y=40)
        history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [(620, 560), (640, 760), (1440, 880)])
        self.assertEqual(next(e for e in self.ctx.events if e[0] == 'drag')[1], (2182, 1372))

    def test_x11_reports_framebuffer_dimensions(self):
        self.ctx.profile['session'] = 'x11'
        self.probe.return_value['stdout'] = '[1920, 1040, 2]'
        self.ctx.window.update(width=2880, height=1760)
        self.ctx.floor = (1240, 1120)
        history.edge_resize(self.ctx)
        self.assertEqual(self.sizes, [(1240, 1120), (1280, 1520), (2880, 1760)])
        self.assertEqual(self.probe.call_args.args[2], 'xcb')

    def test_missing_or_ambiguous_screen_cannot_prove_a_default(self):
        for answer in ('', '[1920,1080,1]\n[1920,1080,1]', '[0,0,1]'):
            self.probe.return_value['stdout'] = answer
            with self.assertRaises(RecipeBlocked):
                history.minimum_size(self.ctx)
        self.assertEqual(self.sizes, [])

    def test_wrong_opening_and_unchanged_window_fail_before_the_minimum_check(self):
        for recipe in (history.minimum_size, history.edge_resize):
            self.ctx.window.update(width=1439)
            with self.assertRaisesRegex(RecipeFailed, 'opening size'):
                recipe(self.ctx)
            self.ctx.window.update(width=1440)
            with patch.object(self.ctx, 'drag'), self.assertRaisesRegex(RecipeFailed, 'edge drag resizes shell'):
                recipe(self.ctx)

    def test_neither_axis_may_stop_above_or_below_the_minimum(self):
        for recipe in (history.minimum_size, history.edge_resize):
            for floor in ((1060, 680), (619, 560), (621, 560), (620, 559), (620, 561)):
                self.ctx.window.update(width=1440, height=880)
                self.ctx.floor = floor
                with self.subTest(recipe=recipe.__name__, floor=floor), self.assertRaisesRegex(RecipeFailed, '620 by 560'):
                    recipe(self.ctx)

    def test_a_transient_match_is_insufficient_and_a_late_match_can_settle(self):
        for widths, passes in (((620, 621, 621), False), ((840, 620, 620), True)):
            self.ctx.geometry = Mock(side_effect=[dict(self.ctx.window, width=w, height=560) for w in widths])
            if passes:
                self.assertEqual(history._at_size(self.ctx, (620, 560), 'settled')['width'], 620)
            else:
                with self.assertRaisesRegex(RecipeFailed, 'settled'):
                    history._at_size(self.ctx, (620, 560), 'settled')
            self.assertEqual(self.ctx.geometry.call_count, 3)

    def test_a_missed_half_tile_fails_even_after_the_minimum_passes(self):
        drag = self.ctx.drag
        def miss(start, end):
            drag(start, end)
            if len(self.sizes) == 2:
                self.ctx.window['height'] -= 1
        self.ctx.drag = miss
        with self.assertRaisesRegex(RecipeFailed, '640 by 760'):
            history.edge_resize(self.ctx)

    def test_red_drags_fail_the_intended_assertions(self):
        for recipe, what in ((history.minimum_size, '620 by 560'), (history.edge_resize, 'edge drag resizes shell')):
            red = next(r.red for r in REGISTRY if r.function is recipe)
            self.ctx.break_here = lambda: red(self.ctx)
            with self.assertRaisesRegex(RecipeFailed, what):
                recipe(self.ctx)
            self.assertEqual(self.sizes[-2:], [(620, 560), (1440, 880)])


class MaximizeOnHyprland(unittest.TestCase):
    """A lone tile can't get larger, and Omarchy ignores Maximize from every app (2026-12-23)."""
    OMARCHY = '-- See the wiki\n\no.window(".*", { suppress_event = "maximize" })\n'

    def ctx(self, config, desktop='omarchy-hyprland-wayland', kind='hyprctl'):
        self.size, self.did, self.notes = [1900, 1030], [], []

        def blocked(words):
            raise RecipeBlocked(words)

        def wait(ready, words, timeout=10):
            if not (value := ready()):
                raise RecipeFailed(words)
            return value

        def shell(command):
            if 'suppress' in command or '/hypr/' in command:
                return {'stdout': config}
            self.did.append('floats' if 'float' in command else 'resized')
            self.size[:] = [1440, 880]
            return {'returncode': 0, 'stdout': 'ok'}
        return SimpleNamespace(profile={'desktop': desktop, 'compositor': {'kind': kind}}, shell=shell, blocked=blocked, wait=wait, note=self.notes.append,
                               break_here=lambda: None, call=lambda *_: None, expect=lambda ok, words: self.assertTrue(ok, words),
                               geometry=lambda _: {'window_id': '0x1', 'width': self.size[0], 'height': self.size[1]})

    def maximize(self, ctx):
        def click(_ctx, query):
            self.did.append(query['name'])
            self.size[:] = [1440, 880] if self.size[0] > 1440 else [1900, 1030]
        with patch.multiple(history, _row=lambda _: None, _all_window_buttons=lambda _: contextlib.nullcontext(), _window_buttons_ready=lambda _: None,
                            _frame=lambda *_: None, _click_history_node=click):
            history.maximize(ctx)

    def test_the_window_floats_before_it_is_maximized(self):
        self.maximize(self.ctx('', desktop='nixos-hyprland-wayland'))
        self.assertEqual(self.did, ['floats', 'resized', 'Maximize', 'Maximize'])

    def test_a_desktop_that_ignores_maximize_is_no_fault_of_put_gd(self):
        with self.assertRaisesRegex(RecipeBlocked, 'for any app'):
            self.maximize(self.ctx(self.OMARCHY))
        self.assertNotIn('Maximize', self.did)
        self.assertEqual(self.notes, ['Hyprland is told here to ignore Maximize from every app'])

    def menu(self, config, desktop, red=False):
        ctx, there = self.ctx(config, desktop=desktop), [True]
        ctx.frame = lambda label: None

        def view(*_):
            there[0] = True
            self.did.append('opened again')

        def entry(_ctx, name):
            self.did.append(name)
            if name == 'Close':
                there[0] = False
            else:
                self.size[:] = [1440, 880] if self.size[0] > 1440 else [1900, 1030]
        ctx.view, ctx.break_here = view, lambda: red and history._menu_undone(ctx)
        with patch.multiple(history, _row=lambda _: None, _window_buttons_ready=lambda _: None, _frame=lambda *_: None, _header_menu=entry,
                            _wait_window=lambda *_: None, _main_windows=lambda _: there[0]), patch.object(history.time, 'sleep'):
            history.header_context_menu(ctx)
        return self.did

    def test_the_header_menu_is_tested_without_maximize_where_the_desktop_ignores_it(self):
        self.assertEqual(self.menu('', 'nixos-hyprland-wayland'), ['floats', 'resized', 'Maximize', 'Maximize', 'Close', 'opened again'])
        self.assertEqual(self.menu(self.OMARCHY, 'omarchy-hyprland-wayland'), ['floats', 'resized', 'Close', 'opened again'])
        self.assertIn('Maximize and Restore were not tried', self.notes)
        with self.assertRaisesRegex(RecipeFailed, 'Maximize enlarges the window'):
            self.menu('', 'nixos-hyprland-wayland', red=True)
        with self.assertRaisesRegex(RecipeFailed, 'Close closes the window'):
            self.menu(self.OMARCHY, 'omarchy-hyprland-wayland', red=True)

    def drag(self, config, desktop):
        ctx = self.ctx(config, desktop=desktop)
        shell, box = ctx.shell, {'window_id': '0x1', 'x': 100, 'y': 50, 'width': 1900, 'height': 1030}

        def command(words):
            reply = shell(words)
            box.update(width=self.size[0], height=self.size[1])
            return reply

        def drag(begin, end):
            self.did.append('drag')
            box.update(x=box['x'] + end[0] - begin[0], y=box['y'] + end[1] - begin[1])

        def double_click(x, y):
            self.did.append('double click')
            large = box['width'] > 1440
            box.update(width=1440 if large else 1900, height=880 if large else 1030)
        ctx.shell, ctx.drag, ctx.double_click_at, ctx.geometry = command, drag, double_click, lambda _: dict(box)
        with patch.multiple(history, _row=lambda _: None, _frame=lambda *_: None, _header_point=lambda _, box: (box['x'] + 9, box['y'] + 9)), \
                patch.object(history.time, 'sleep'):
            history.header_drag(ctx)
        return self.did

    def test_the_header_is_dragged_off_its_tile_and_double_clicked_only_where_that_maximizes(self):
        self.assertEqual(self.drag('', 'nixos-hyprland-wayland'), ['floats', 'resized', 'drag', 'drag', 'double click', 'double click'])
        self.assertEqual(self.drag(self.OMARCHY, 'omarchy-hyprland-wayland'), ['floats', 'resized', 'drag', 'drag'])

    def dragged_home(self, places, kind='hyprctl'):
        """The window stood at 240,82 and the first drag took it to 303,129. PLACES: where each further drag leaves it."""
        now, places = {'x': 303, 'y': 129, 'width': 1440, 'height': 880}, iter(places)
        ctx = self.ctx('', kind=kind)
        ctx.geometry, ctx.review = lambda _: dict(now), self.notes.append
        with patch.object(history.time, 'sleep'):
            return history._dragged_home(ctx, dict(now, x=240, y=82), dict(now), lambda: now.update(zip(('x', 'y'), next(places))))

    def test_the_second_drag_does_not_begin_where_the_pointer_is(self):
        """Hyprland gives the pointer back to a window that was dragged with its next movement only (#3628)."""
        ways, box = [], {'pid': 1, 'x': 100, 'y': 50, 'width': 1440, 'height': 880}

        def drag(begin, end):
            stood = not ways or ways[-1][1] != begin        # without a movement the press reaches no window
            ways.append((begin, end))
            if stood:
                box.update(x=box['x'] + end[0] - begin[0], y=box['y'] + end[1] - begin[1])
        ctx = self.ctx(self.OMARCHY)
        ctx.drag, ctx.geometry = drag, lambda _: dict(box)
        with patch.multiple(history, _row=lambda _: None, _off_its_tile=lambda _: None, _frame=lambda *_: None, _header_point=lambda _, box: (box['x'] + 9, box['y'] + 9)):
            history.header_drag(ctx)
            self.assertEqual((len(ways), box['x'], box['y']), (2, 100, 50))
            # The red run takes it back too, and must not miss for that reason.
            ways.clear()
            ctx.break_here = lambda: history._dragged_back(ctx)
            with self.assertRaisesRegex(RecipeFailed, 'real header drag moves window'):
                history.header_drag(ctx)
            self.assertEqual((len(ways), box['x'], box['y']), (2, 100, 50))

    def test_only_budgie_may_lose_the_pixels_that_its_compositor_cuts_off(self):
        self.assertEqual(self.dragged_home([(240, 82)])['x'], 240)
        found = self.dragged_home([(239, 81)], 'toplevel-pixels')
        self.assertEqual((found['x'], found['y']), (239, 81))       # what the double clicks after it are compared with
        self.dragged_home([(238, 80)], 'toplevel-pixels')
        for kind, place in (('hyprctl', (239, 82)), ('toplevel-pixels', (237, 82)), ('toplevel-pixels', (241, 82)), ('toplevel-pixels', (240, 83))):
            with self.subTest(kind=kind, place=place), self.assertRaisesRegex(RecipeFailed, 'restores original rectangle'):
                self.dragged_home([place], kind)

    def test_a_window_that_a_second_drag_does_not_move_fails_and_says_what_a_third_one_does(self):
        # Omarchy, 2026-12-23
        with self.assertRaisesRegex(RecipeFailed, 'restores original rectangle'):
            self.dragged_home([(303, 129), (240, 82)])
        self.assertEqual(self.notes, ['the window was at 240,82 1440x880, the first drag took it to 303,129 1440x880, the second to 303,129 1440x880',
                                      'a third drag took it to 240,82 1440x880'])

    def test_only_a_rule_that_is_in_force_counts(self):
        example = 'hl.window_rule({\n    match = { class = ".*" },\n    suppress_event = "%s",\n})\n'
        for config, kind, ignored in ((self.OMARCHY, 'hyprctl', True), (example % 'maximize', 'hyprctl', True), (example % 'fullscreen maximize', 'hyprctl', True),
                                      (example % 'fullscreen', 'hyprctl', False), ('  -- ' + self.OMARCHY.splitlines()[2], 'hyprctl', False), (self.OMARCHY, 'kwin', False),
                                      # for one app only, or for some windows of every app
                                      (self.OMARCHY.replace('.*', 'steam'), 'hyprctl', False), ((example % 'maximize').replace('.*', 'steam'), 'hyprctl', False),
                                      ((example % 'maximize').replace('".*"', '".*", floating = true'), 'hyprctl', False),
                                      # the rule for every app says something else, and the next one is for one app
                                      ('o.window(".*", { opacity = 1 })\n' + self.OMARCHY.replace('.*', 'steam'), 'hyprctl', False),
                                      # only a comment says so
                                      ('o.window(".*", { opacity = 1 }) -- not suppress_event = "maximize"\n', 'hyprctl', False),
                                      ('--[[\n' + self.OMARCHY + ']]\n', 'hyprctl', False), ('o.bind("Print", "x --y")\n' + self.OMARCHY, 'hyprctl', True)):
            self.assertEqual(history._ignores_maximize(self.ctx(config, kind=kind)), ignored, (config, kind))


class CloseAfterMoving(unittest.TestCase):
    """Omarchy, 2026-12-23: a click on Close did nothing where the window had opened under a pointer that stood still (#3443)."""
    def note(self, open_after, click=None):
        did, notes = [], []
        ctx = SimpleNamespace(profile={}, frame=did.append, note=notes.append, hover=lambda x, y, head: did.append((x, y)),
                              click_at=click or (lambda x, y, head: did.append('click')))
        with patch.object(history, '_window_node', lambda *_: ({'head': 0}, {}, (900, 40))), patch.object(history.time, 'sleep'), \
                patch.object(history, '_main_windows', lambda ctx: open_after):
            history._close_after_moving(ctx)
        return did, notes

    def test_it_says_whether_a_click_works_once_the_pointer_has_moved(self):
        did, notes = self.note([])
        self.assertEqual(did, [(740, 160), 'pointer-away', (900, 40), 'pointer-back', 'click'])
        self.assertIn('closed the window', notes[0])
        self.assertIn('did nothing', self.note(['a window'])[1][0])

    def without_animations(self, had={'bool': True}, takes='ok', click=None, open_after=()):
        did, notes = [], []

        def shell(command, cleanup=False):
            if 'getoption' in command:
                return {'stdout': json.dumps(had)}
            did.append(('on' if 'enabled = true' in command else 'off') + (' at any time' if cleanup else ''))
            return {'stdout': takes + '\n'}
        ctx = SimpleNamespace(profile={'compositor': {'kind': 'hyprctl'}}, frame=did.append, note=notes.append, hover=lambda x, y, head: None, shell=shell,
                              click_at=lambda x, y, head: click() if click and 'opened' in did else did.append((x, y)))
        with patch.object(history, '_window_node', lambda *_: ({'head': 0}, {}, (900, 40))), patch.object(history.time, 'sleep'), \
                patch.object(history, '_main_windows', lambda ctx: open_after if 'opened' in did else []), \
                patch.object(history, '_wait_window', lambda *_: did.append('opened')), patch.object(history, '_launcher', lambda ctx, flag: did.append(flag)):
            history._close_after_moving(ctx)
        return did[3:], notes[1:]

    def test_on_hyprland_it_asks_whether_the_moving_window_is_the_cause(self):
        did, notes = self.without_animations()
        self.assertEqual(did, ['off', '--history', 'opened', 'open-without-animations', (900, 40), 'on at any time'])
        self.assertIn('closed the window', notes[0])
        self.assertIn('did nothing', self.without_animations(open_after=['a window'])[1][0])

    def test_the_second_question_has_its_own_time(self):
        """Each question has 20 s, and a slow guest needs most of the first ones."""
        asked = []

        @contextlib.contextmanager
        def question(ctx, what, seconds):
            asked.append('asks')
            yield
            asked.append('done')
        with patch.object(history, 'beside_the_failure', question):
            self.without_animations()
        self.assertEqual(asked, ['asks', 'done'] * 2)

    def test_animations_come_back_whatever_happens_and_are_left_alone_where_there_are_none(self):
        did, notes = self.without_animations(click=Mock(side_effect=RecipeBlocked('covered')))
        self.assertEqual((did[-1], notes), ('on at any time', ['whether a click on Close works without animations is not known: RecipeBlocked']))
        self.assertEqual(self.without_animations(had={'int': 0}), ([], ['Hyprland had no animations']))
        self.assertEqual(self.without_animations(takes='error')[0], ['off', 'on at any time'])

    def test_a_click_that_is_refused_does_not_hide_the_failure(self):
        def refused(x, y, head):
            raise RecipeBlocked('covered')
        self.assertEqual(self.note([], refused)[1], ['whether a click on Close works after the pointer has moved is not known: RecipeBlocked'])


class CopiedRowDetailsClipboard(unittest.TestCase):
    def test_waits_past_transient_missing_clipboard_text_owner(self):
        row = {'id': 'item-1'}
        answers = iter([
            RecipeBlocked('clipboard text unavailable (requires wl-clipboard or xclip and a text owner)'),
            json.dumps({'records': [row]}),
        ])
        def read_clipboard():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        def wait(fn, what):
            for _ in range(3):
                got = fn()
                if got:
                    return got
            raise RecipeFailed(what)
        ctx = SimpleNamespace(click=Mock(), break_here=Mock(), clipboard_text=read_clipboard, wait=wait)
        self.assertEqual(history._copied_row_details(ctx, row), {'records': [row]})

    def test_propagates_other_clipboard_blockers_and_fails_when_never_copied(self):
        row = {'id': 'item-1'}
        def wait(fn, what):
            for _ in range(2):
                got = fn()
                if got:
                    return got
            raise RecipeFailed(what)
        ctx = SimpleNamespace(click=Mock(), break_here=Mock(),
                              clipboard_text=Mock(side_effect=RecipeBlocked('clipboard text unavailable (no owner)')),
                              wait=wait)
        with self.assertRaises(RecipeFailed):
            history._copied_row_details(ctx, row)
        ctx.clipboard_text = Mock(side_effect=RecipeBlocked('desktop session closed'))
        with self.assertRaisesRegex(RecipeBlocked, 'desktop session closed'):
            history._copied_row_details(ctx, row)


if __name__ == '__main__':
    unittest.main()
