"""History, Error log, in-app notices and album hotkeys: real user actions that have no other check."""
from __future__ import annotations

import json
import shlex
import time

from tools.lab.surface_driver.api import recipe
from . import albums, entries, error_log, everyday, history, history_copy_delete, history_view, in_turn, settings, settings_effects, shell_menus, text, tray
from .breaks import python, write_clipboard


def _upload_detail(ctx, folder, state='completed', **files):
    """Upload one synthetic file to the loopback server and return its History detail."""
    done = settings_effects._upload(ctx, settings_effects._files(ctx, folder, **files), state=state)
    item_id = done['items'][0]['artifact']['id']
    return history._result(ctx.call('history.detail', {'id': item_id}))


def _poll(ctx, check, timeout=15, *, interval=0.3):
    """Wait up to TIMEOUT (shortened during a red break) for CHECK to return a truthy value."""
    until = time.monotonic() + (3 if ctx.broken else timeout)
    while time.monotonic() < until:
        value = check()
        if value:
            return value
        time.sleep(interval)
    return check()


def _error_detail_nodes(ctx, label, *, visible_only=True):
    """Controls in Settings matching LABEL by accessible name."""
    box = ctx.geometry('settings')
    query = {'owned': True, 'visible': True, 'pid': box['pid'], 'name': label}
    if visible_only:
        query['showing'] = True
    return [node for node in ctx.accessible(query) if node.get('rect') and min(node['rect'][2:]) > 0]


def _details_wheel_point(ctx, box):
    """A point inside errorLogDetailsScroll and outside the JSON text box so wheel events scroll the pane."""
    scale = 1 if ctx.profile.get('session') == 'x11' else box.get('scale', 1)
    for label, offset_y in (('Technical details', 0), ('Error log entry, as recorded', -20)):
        nodes = _error_detail_nodes(ctx, label)
        if nodes:
            nx, ny, nw, nh = nodes[0]['rect']
            x = nx + nw // 2
            y = (ny + nh // 2) if offset_y == 0 else max(box['y'] + box['height'] // 2, ny + offset_y)
            if y >= box['y'] + box['height'] - 16:
                break       # still scrolled out below: X11 tells its place all the same, and the wheel would turn over the desktop
            return round((x - box.get('screen_x', 0)) * scale), round((y - box.get('screen_y', 0)) * scale)
    return (round((box['x'] + box['width'] - 48 - box.get('screen_x', 0)) * scale),
            round((box['y'] + box['height'] * 3 // 4 - box.get('screen_y', 0)) * scale))


def _click_error_detail_button(ctx, label, *, direction=-4):
    """Scroll the Error log details pane if needed, then click the control named LABEL."""
    box = history._wait_window(ctx, 'settings')
    previous = None
    for attempt in range(20):
        box = ctx.geometry('settings')
        nodes = [node for node in _error_detail_nodes(ctx, label, visible_only=True)
                 if node.get('enabled') is not False and node.get('role') in ('push button', 'toggle button', 'button')]
        if len(nodes) == 1:
            x, y, width, height = nodes[0]['rect']
            inside = (box['x'] <= x and x + width <= box['x'] + box['width']
                      and box['y'] + 48 <= y and y + height <= box['y'] + box['height'] - 16)
            if inside and (previous is None or nodes[0]['rect'] == previous):
                point = history._node_point(ctx, box, nodes[0])
                ctx.focus('settings', raise_window=False)
                ctx.click_at(*point, head=box.get('head', 0))
                return
            step = 4 if y < box['y'] + 48 else -4
            previous = nodes[0]['rect']
        else:
            step = direction if attempt < 10 else -direction
        wheel_x, wheel_y = _details_wheel_point(ctx, box)
        ctx.focus('settings', raise_window=False)
        ctx.scroll(wheel_x, wheel_y, step, head=box.get('head', 0), search=True)
        time.sleep(0.25)
    ctx.blocked('Error log details button did not come into view: ' + label)


# --- 1. Album hotkeys (Make an album, Make an album from images…)

@recipe('shortcut.album', 'shortcut.album-images', needs=('file-dialog-fallback',), desktop_drawn=True,
        timeout=480, red=in_turn.red)
@in_turn.check
def album_hotkeys(ctx):
    """The Make an album hotkey opens the album window. The Make an album from images hotkey opens the image chooser,
    puts the two chosen pictures into the album, and sharing that album serves both pictures byte for byte.
    Red: looked at before each hotkey is pressed."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope, 'region')
        albums.tested(ctx, service)
        items = albums.files(ctx, scope, 2)

        def press_hotkey():
            entries._window(ctx)
            ctx.focus('history')
            ctx.keys(text.CHORD)

        text.bind(ctx, scope, 'album', text.CHORD)
        opens_words = 'the Make an album hotkey opens the album window'

        def album_opened():
            there = bool(_poll(ctx, lambda: entries._album_open(ctx), timeout=15))
            in_turn.found(ctx, hotkey='album', album_window_open=there)
            ctx.expect(there, opens_words)

        in_turn.act(ctx, press_hotkey, album_opened, shows=opens_words, names=['shortcut.album'])
        albums.appears(ctx, 'album', 'the album window')
        ctx.frame('album-from-hotkey')
        entries._album_closed(ctx)

        # Free the test chord before binding Make an album from images… to it.
        scope.patch({'actions': {'album': {'shortcut': ''}}})
        ctx.wait(lambda: not ctx.call('ui.snapshot')['diagnostics'].get('shortcuts', {}).get('bindings', {}).get('album', {}).get('bound'),
                 'the Make an album hotkey is cleared', timeout=15)
        text.bind(ctx, scope, 'albumimages', text.CHORD)
        images_words = 'the Make an album from images hotkey puts the two chosen pictures into the album'

        def choose_via_hotkey():
            press_hotkey()
            entries._choose(ctx, scope, 'albumImages', [item['path'] for item in items])

        def images_added():
            wanted_names = [item['name'] for item in items]
            got = _poll(ctx, lambda: (n if (n := albums.names(albums.draft_now(ctx))) == wanted_names else None), timeout=25)
            got = got or albums.names(albums.draft_now(ctx))
            in_turn.found(ctx, hotkey='albumimages', pictures_in_the_album=len(got), chosen_pictures=len(items))
            ctx.expect(got == wanted_names, images_words)

        in_turn.act(ctx, choose_via_hotkey, images_added, shows=images_words, names=['shortcut.album-images'])
        albums.appears(ctx, 'album', 'the album window')
        ctx.frame('album-images-from-hotkey')
        page = albums.shared(ctx, scope, albums.share(ctx, scope))
        ctx.expect([item['sha256'] for item in page['items']] == [item['sha256'] for item in items],
                   'the shared album holds the two chosen pictures, byte for byte')
    in_turn.end(ctx)


# --- 2. History: Copy as Markdown (details menu for an image, row menu for a non-image)

@recipe('history.copy-markdown', needs=('diagnostics-upload',), destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
def copy_markdown(ctx):
    """Copy as Markdown in item details formats an image as ![name](url); in the row menu it formats a text file as [name](url).
    Each link downloads the exact uploaded file. Red: looked at before each menu click."""
    ctx.fixture('diagnostics-upload')
    ctx._fixture_manager.scope.initialize()
    photo = _upload_detail(ctx, 'md', a1__png=11)
    note = _upload_detail(ctx, 'md', b2__txt=12)
    ctx.expect(photo['uploadStatus'] == 'uploaded' and note['uploadStatus'] == 'uploaded', 'both files uploaded')
    photo_url, note_url = photo['receipt']['directUrl'], note['receipt']['directUrl']
    wanted_photo = '![%s](%s)' % (photo['name'], photo_url)
    wanted_note = '[%s](%s)' % (note['name'], note_url)
    history._open(ctx)

    everyday._choose(ctx, photo)
    write_clipboard(ctx, 'text from before')
    shows_photo = 'Copy as Markdown in item details copies the image as Markdown and its link downloads the same picture'

    def click_details_markdown():
        history._click_history_node(ctx, {'name': 'More file actions'})
        history._wait_menu(ctx, 'Copy as Markdown')
        ctx.frame('details-more-menu')
        ctx.click('text:Copy as Markdown', window='historyInspectorMenu')

    def seen_photo_markdown():
        got = _poll(ctx, lambda: (c if (c := settings.clipboard_text(ctx)) == wanted_photo else None), timeout=15)
        got = got or settings.clipboard_text(ctx)
        same_bytes = False
        if got == wanted_photo:
            files, links = settings_effects._digests(ctx, [photo['local']['path']], [photo_url])
            same_bytes = links.get(photo_url) == files.get(photo['local']['path'])
        in_turn.found(ctx, from_menu='item details', matches_image_markdown=got == wanted_photo,
                      starts_with_image_bang=got.startswith('!['), served_matches_file=same_bytes)
        ctx.expect(got == wanted_photo and same_bytes, shows_photo)

    in_turn.act(ctx, click_details_markdown, seen_photo_markdown, shows=shows_photo)

    write_clipboard(ctx, 'text from before')
    shows_note = 'Copy as Markdown in the row menu copies a non-image as a Markdown link and its link downloads the same file'

    def click_row_markdown():
        point, head = everyday._shown_item(ctx, everyday.LIST, note['name'])
        ctx.focus('history', raise_window=False)
        ctx.click_at(*point, button='right', head=head)
        history._wait_menu(ctx, 'Copy as Markdown')
        ctx.frame('row-menu')
        ctx.click('text:Copy as Markdown', window='historyRowMenu')

    def seen_note_markdown():
        got = _poll(ctx, lambda: (c if (c := settings.clipboard_text(ctx)) == wanted_note else None), timeout=15)
        got = got or settings.clipboard_text(ctx)
        same_bytes = False
        if got == wanted_note:
            files, links = settings_effects._digests(ctx, [note['local']['path']], [note_url])
            same_bytes = links.get(note_url) == files.get(note['local']['path'])
        in_turn.found(ctx, from_menu='row menu', matches_link_markdown=got == wanted_note,
                      starts_with_image_bang=got.startswith('!['), served_matches_file=same_bytes)
        ctx.expect(got == wanted_note and same_bytes, shows_note)

    in_turn.act(ctx, click_row_markdown, seen_note_markdown, shows=shows_note)
    ctx.frame('after', window='history')
    in_turn.end(ctx)


# --- 3. History: Multi-select bulk Copy N links, Copy N links as Markdown, and Delete from destination…

@recipe('history.multi-actions', needs=('diagnostics-upload',), destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
def multi_select_actions(ctx):
    """Selecting two uploads in History: Copy 2 links copies both working links, Copy 2 links as Markdown copies both as
    Markdown image links, and Delete from destination… removes both files from the server. Red: looked at before each action."""
    ctx.fixture('diagnostics-upload')
    ctx._fixture_manager.scope.initialize()
    first = _upload_detail(ctx, 'bulk', c1__png=21)
    second = _upload_detail(ctx, 'bulk', d2__png=22)
    ctx.expect(first['uploadStatus'] == 'uploaded' and second['uploadStatus'] == 'uploaded', 'both files uploaded')
    items = (first, second)
    urls = {item['receipt']['directUrl'] for item in items}
    markdown_lines = {'![%s](%s)' % (item['name'], item['receipt']['directUrl']) for item in items}
    history._open(ctx)
    history._focus_items(ctx)
    ctx.keys('Home', 'Shift+Down')
    ctx.wait(lambda: history._state(ctx)['selectedRows'] == 2, 'two rows are selected')
    ctx.frame('two-selected', window='history')

    write_clipboard(ctx, 'text from before')
    shows_links = 'Copy 2 links puts both upload links on the clipboard and each downloads its file'

    def seen_links():
        def matching():
            lines = [line for line in settings.clipboard_text(ctx).splitlines() if line.strip()]
            return lines if len(lines) == 2 and set(lines) == urls else None
        lines = _poll(ctx, matching, timeout=15)
        matched_bytes = 0
        if lines:
            files, links = settings_effects._digests(ctx, [item['local']['path'] for item in items], list(urls))
            matched_bytes = sum(links.get(item['receipt']['directUrl']) == files.get(item['local']['path']) for item in items)
        in_turn.found(ctx, action='Copy 2 links', copied_both_links=bool(lines), served_matching_files=matched_bytes)
        ctx.expect(bool(lines) and matched_bytes == 2, shows_links)

    in_turn.act(ctx, lambda: everyday._button(ctx, 'Copy 2 links'), seen_links, shows=shows_links)

    write_clipboard(ctx, 'text from before')
    shows_md = 'Copy 2 links as Markdown puts both uploads as Markdown lines on the clipboard'

    def click_bulk_markdown():
        history._click_history_node(ctx, {'name': 'More selection actions'})
        history._wait_menu(ctx, 'Copy 2 links as Markdown')
        ctx.frame('selection-more-menu')
        ctx.click('text:Copy 2 links as Markdown', window='historySelectionMore')

    def seen_md():
        def matching():
            lines = [line for line in settings.clipboard_text(ctx).splitlines() if line.strip()]
            return lines if len(lines) == 2 and set(lines) == markdown_lines else None
        lines = _poll(ctx, matching, timeout=15)
        in_turn.found(ctx, action='Copy 2 links as Markdown', copied_both_markdown_lines=bool(lines))
        ctx.expect(bool(lines), shows_md)

    in_turn.act(ctx, click_bulk_markdown, seen_md, shows=shows_md)

    shows_del = 'bulk Delete from destination removes both files from the server'

    def click_bulk_delete():
        everyday._button(ctx, 'Delete from destination…')
        history._wait_window(ctx, 'historyConfirmAction')
        ctx.frame('bulk-delete-question', window='historyConfirmAction')
        history._confirm_button(ctx, 'historyConfirmAction', 'Delete 2 files')

    def seen_deleted():
        def gone():
            states = [history._object(ctx, item) for item in items]
            statuses = [history._result(ctx.call('history.detail', {'id': item['id']}))['remoteStatus'] for item in items]
            return states == ['gone', 'gone'] and statuses == ['removed', 'removed']
        removed = bool(_poll(ctx, gone, timeout=30, interval=0.5))
        states = [history._object(ctx, item) for item in items]
        in_turn.found(ctx, action='bulk Delete from destination', files_on_the_server=states)
        ctx.expect(removed, shows_del)

    in_turn.act(ctx, click_bulk_delete, seen_deleted, shows=shows_del)
    ctx.frame('bulk-deleted', window='history')
    in_turn.end(ctx)


# --- 4. History: QR code window Copy image and Save…

@recipe('history.qr-actions', needs=('file-dialog-fallback', 'history_delete'), destinations=('local',),
        timeout=420, red=in_turn.red)
@in_turn.check
def qr_code_actions(ctx):
    """In the QR code window: Copy image puts a PNG on the clipboard and Save… writes a PNG to disk, and two
    independent QR decoders read the upload's exact link from each PNG. Red: looked at before each button is pressed."""
    if ctx.shell('command -v zbarimg && { command -v ZXingReader || python3 -c "import zxingcpp, PIL"; }')['returncode']:
        ctx.blocked('this machine lacks zbarimg or ZXingReader, the two independent code readers')
    ctx.fixture('file-dialog-fallback')
    row = history._row(ctx, 'history_delete')
    detail = history._result(ctx.call('history.detail', {'id': row['id']}))
    link = detail['receipt']['directUrl']
    scope = ctx._fixture_manager.scope
    session = ctx.profile['session']
    out_dir = scope.root + '/out'
    ctx.expect(ctx.shell('mkdir -p ' + shlex.quote(out_dir))['returncode'] == 0, 'output folder is ready')
    windows_before = ctx.profile.get('windows', {})
    ctx.profile['windows'] = {
        **windows_before,
        'qr': {'title': text.QR_TITLE},
        'putgdFileDialog': {**windows_before.get('putgdFileDialog', {}), 'title': r'^Save QR code — put\.gd$'},
    }
    try:
        everyday._button(ctx, 'Show QR code')
        history._wait_window(ctx, 'qr')
        ctx.frame('qr-open', window='qr')

        write_clipboard(ctx, 'text from before')
        shows_copy = 'Copy image in the QR code window puts a PNG on the clipboard that two decoders read as the upload link'
        clip_turn = [0]

        def decode_clipboard():
            offered = ctx.shell(shell_menus.OFFERED[session])['stdout']
            if 'image/png' not in offered:
                return []
            clip_turn[0] += 1
            path = scope.root + '/qr-clipboard-%d.png' % clip_turn[0]
            saved = ctx.shell(shell_menus.PICTURE[session] + ' > ' + shlex.quote(path))
            if saved['returncode'] or ctx.shell('test -s ' + shlex.quote(path))['returncode']:
                return []
            read = text.other_decoders(ctx, path)
            return sorted(name for name in ('zbar', 'zxing') if read.get(name) == [link])

        def seen_copied():
            matched = _poll(ctx, lambda: (m if (m := decode_clipboard()) == ['zbar', 'zxing'] else None), timeout=15, interval=0.5)
            matched = matched or []
            in_turn.found(ctx, action='Copy image', decoders_matching_link=matched)
            ctx.expect(matched == ['zbar', 'zxing'], shows_copy)

        in_turn.act(ctx, lambda: everyday._button(ctx, 'Copy image', 'qr'), seen_copied, shows=shows_copy)
        ctx.frame('qr-copied', window='qr')

        saved_path = out_dir + '/qr-export.png'
        shows_save = 'Save in the QR code window writes a PNG file that two decoders read as the upload link'

        def save_qr():
            everyday._button(ctx, 'Save QR code…', 'qr')
            history._wait_window(ctx, 'putgdFileDialog')
            ctx.focus('putgdFileDialog', raise_window=False)
            albums.file_names(ctx, scope, saved_path)
            ctx.keys('Return')

        def decode_saved():
            if ctx.shell('test -s ' + shlex.quote(saved_path))['returncode']:
                return []
            read = text.other_decoders(ctx, saved_path)
            return sorted(name for name in ('zbar', 'zxing') if read.get(name) == [link])

        def seen_saved():
            matched = _poll(ctx, lambda: (m if (m := decode_saved()) == ['zbar', 'zxing'] else None), timeout=20, interval=0.5)
            matched = matched or []
            exists = ctx.shell('test -s ' + shlex.quote(saved_path))['returncode'] == 0
            in_turn.found(ctx, action='Save', file_written=exists, decoders_matching_link=matched)
            ctx.expect(exists and matched == ['zbar', 'zxing'], shows_save)

        in_turn.act(ctx, save_qr, seen_saved, shows=shows_save)
        ctx.frame('qr-saved', window='qr')
        everyday._button(ctx, 'Close', 'qr')
        ctx.wait(lambda: not ctx.windows({'title': text.QR_TITLE}), 'Close closes the QR code window')
    finally:
        ctx.profile['windows'] = windows_before
    in_turn.end(ctx)


# --- 5. History: All filters… panel, File type, Destination, and Include cancelled

@recipe('history.all-filters', needs=('diagnostics-upload',), destinations=('local',), timeout=480, red=in_turn.red)
@in_turn.check
def all_filters(ctx):
    """All filters… opens the inline filter panel; File type, Destination and Include cancelled each leave exactly the
    matching rows. Red: looked at before each filter step is applied."""
    from ..fixtures import uploads
    ctx.fixture('diagnostics-upload')
    scope = ctx._fixture_manager.scope
    scope.initialize()
    pic = _upload_detail(ctx, 'flt', p1__png=31)
    doc = _upload_detail(ctx, 'flt', t2__txt=32)
    local_item = uploads.local_history(scope)
    from . import agents as agents_recipe
    service = ctx.fixture('loopback-s3')
    parted_path = scope.root + '/cancelled-parted.bin'
    limits = {'maxFileBytes': 2 * agents_recipe.PARTED, 'maxBatchBytes': 2 * agents_recipe.PARTED,
              'pendingArtifactBytes': 4 * agents_recipe.PARTED}
    scope.patch({'limits': limits})
    reply = python(ctx, 'import os\nos.makedirs(os.path.dirname(sys.argv[1]), exist_ok=True)\n'
                        'with open(sys.argv[1], "wb") as f: f.truncate(int(sys.argv[2]))\n',
                   parted_path, str(agents_recipe.PARTED))
    ctx.expect(reply['returncode'] == 0, 'cancelled multipart fixture file is created')
    service.control(holdBytes=agents_recipe.HELD)
    try:
        cancel_op = ctx.call('upload.files', {'paths': [parted_path], 'profileId': service.profile_id})['operationId']
        uploads.track(scope, 'operation.cancel', cancel_op)
        ctx.wait(lambda: (h := agents_recipe._parted(ctx, service))['open'] and h['received'] >= agents_recipe.HELD,
                 'server received first parts of cancelled upload', timeout=60)
        ctx.call('operation.cancel', {'id': cancel_op})
        settled = ctx.wait(
            lambda: (s if (s := ctx.call('operation.inspect', {'id': cancel_op}))['state'] in uploads.TERMINAL else None),
            'cancelled multipart upload settles', timeout=90,
        )
    finally:
        service.control()
    ctx.expect(settled['state'] == 'cancelled', 'synthetic upload is genuinely cancelled')
    cancelled_row = next(r for r in ctx.call('history.list', {'limit': 50, 'includeCancelled': True})['records']
                         if r.get('operationId') == cancel_op)
    cancelled_item = history._result(ctx.call('history.detail', {'id': cancelled_row['id']}))
    ctx.expect(cancelled_item.get('uploadStatus') == 'cancelled', 'cancelled row has uploadStatus cancelled')
    ctx.expect(len({pic['name'], doc['name'], local_item['name'], cancelled_item['name']}) == 4, 'four distinct items exist')
    history._open(ctx)
    ctx.wait(lambda: len(history._listed_names(ctx)) == 3, 'without filters History shows the 3 non-cancelled items')
    ctx.expect(not history._state(ctx)['filtersPanelOpen'], 'the filter panel starts closed')

    shows_panel = 'All filters opens the filter panel under the header'

    def open_all_filters():
        ctx.click('historyFiltersExpanded', window='history')
        history._wait_menu(ctx, 'All filters…')
        ctx.frame('filter-menu')
        ctx.click('text:All filters…', window='historyAddFilterMenu')

    def seen_panel():
        def open_and_visible():
            return (bool(history._state(ctx)['filtersPanelOpen'])
                    and bool(history._nodes(ctx, name='Add a history filter')))
        is_open = bool(_poll(ctx, open_and_visible, timeout=10))
        in_turn.found(ctx, filters_panel_open=bool(history._state(ctx)['filtersPanelOpen']),
                      add_filter_button_shown=bool(history._nodes(ctx, name='Add a history filter')))
        ctx.expect(is_open, shows_panel)

    in_turn.act(ctx, open_all_filters, seen_panel, shows=shows_panel)
    ctx.frame('all-filters-open', window='history')

    def add_panel_filter(label):
        history._click_history_node(ctx, {'name': 'Add a history filter'})
        history._wait_menu(ctx, label)
        ctx.click('text:' + label, window='historyAddFilterMenu')

    def clear_all():
        ctx.view('ui.history', {'action': 'clearFilters', 'scope': 'all'})
        ctx.wait(lambda: not history._state(ctx)['busy'] and len(history._listed_names(ctx)) == 3, 'clearing filters restores the 3 items')

    shows_mime = 'File type text/plain lists only the text file'

    def apply_mime():
        add_panel_filter('File type')
        ctx.focus('history', raise_window=False)
        ctx.type_text('text/plain')
        ctx.keys('Return')

    def seen_mime():
        def only_doc():
            if history._state(ctx)['busy']:
                return None
            rows = history._listed_names(ctx)
            return rows if len(rows) == 1 and doc['name'] in rows[0] else None
        matched = _poll(ctx, only_doc, timeout=15)
        rows = history._listed_names(ctx)
        in_turn.found(ctx, filter='File type', rows_shown=len(rows), matched_only_text_file=bool(matched))
        ctx.expect(bool(matched), shows_mime)

    in_turn.act(ctx, apply_mime, seen_mime, shows=shows_mime)
    ctx.frame('filter-mime', window='history')
    clear_all()

    shows_dest = 'Destination lists only the two uploads sent to that destination'

    def apply_dest():
        add_panel_filter('Destination')
        ctx.focus('history', raise_window=False)
        ctx.keys('Alt+Down', 'Home', 'Down', 'Return')

    def seen_dest():
        def only_remote():
            if history._state(ctx)['busy']:
                return None
            rows = history._listed_names(ctx)
            has_both = len(rows) == 2 and all(any(item['name'] in row for row in rows) for item in (pic, doc))
            return rows if has_both else None
        matched = _poll(ctx, only_remote, timeout=15)
        rows = history._listed_names(ctx)
        in_turn.found(ctx, filter='Destination', rows_shown=len(rows), matched_only_remote_uploads=bool(matched))
        ctx.expect(bool(matched), shows_dest)

    in_turn.act(ctx, apply_dest, seen_dest, shows=shows_dest)
    ctx.frame('filter-destination', window='history')
    clear_all()

    shows_cancel = 'Include cancelled adds the cancelled upload to the list'

    def seen_cancelled():
        def with_cancelled():
            if history._state(ctx)['busy']:
                return None
            rows = history._listed_names(ctx)
            return rows if len(rows) == 4 and any(cancelled_item['name'] in row for row in rows) else None
        matched = _poll(ctx, with_cancelled, timeout=15)
        rows = history._listed_names(ctx)
        in_turn.found(ctx, filter='Include cancelled', rows_shown=len(rows), cancelled_item_shown=bool(matched))
        ctx.expect(bool(matched), shows_cancel)

    in_turn.act(ctx, lambda: add_panel_filter('Include cancelled'), seen_cancelled, shows=shows_cancel)
    ctx.frame('filter-include-cancelled', window='history')
    in_turn.end(ctx)


# --- 6. History: Failed (N) shortcut button in the header

@recipe('history.failed-shortcut', needs=('diagnostics-upload',), destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
def failed_shortcut(ctx):
    """When History has a failed upload, Failed (1) appears in the header and clicking it switches straight to Failed
    uploads showing only that failed item. Red: looked at before clicking Failed (1)."""
    ctx.fixture('diagnostics-upload')
    ctx._fixture_manager.scope.initialize()
    server = ctx.fixture('loopback-s3')
    good = _upload_detail(ctx, 'failbtn', g1__png=41)
    server.control(failWrites=True)
    try:
        bad = _upload_detail(ctx, 'failbtn', f2__png=42, state=None)
    finally:
        server.control()
    ctx.expect(good['uploadStatus'] == 'uploaded' and bad['uploadStatus'] == 'failed', 'one upload succeeded and one failed')
    history._open(ctx)
    ctx.wait(lambda: len(history._listed_names(ctx)) == 2, 'History lists both items')
    ctx.wait(lambda: len(history._nodes(ctx, name='Failed (1)', role='push button')) == 1, 'Failed (1) shortcut is shown in the header')
    ctx.frame('before-failed-shortcut', window='history')
    shows = 'Failed (1) switches History to Failed uploads and lists only the failed item'

    def seen_failed():
        def right():
            state = history._state(ctx)
            if state['busy']:
                return False
            rows = history._listed_names(ctx)
            return (state['heading'] == 'Failed uploads' and len(rows) == 1
                    and bad['name'] in rows[0] and good['name'] not in rows[0]
                    and not history._nodes(ctx, name='Failed (1)', role='push button'))
        ok = bool(_poll(ctx, right, timeout=15))
        state = history._state(ctx)
        rows = history._listed_names(ctx)
        in_turn.found(ctx, heading=state['heading'], rows_shown=len(rows),
                      failed_button_hidden=not history._nodes(ctx, name='Failed (1)', role='push button'))
        ctx.expect(ok, shows)

    in_turn.act(ctx, lambda: everyday._button(ctx, 'Failed (1)'), seen_failed, shows=shows)
    ctx.frame('after-failed-shortcut', window='history')
    in_turn.end(ctx)


# --- 7. History: Row menu Restore preview rebuilds a missing preview from the local copy

REMOVE_PREVIEWS = '''import os
from pathlib import Path
root, thumb = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
assert thumb.is_relative_to(root)
for candidate in (thumb, thumb.parent / 'detail' / thumb.name):
    if candidate.exists():
        os.unlink(candidate)
'''


@recipe('history.restore-preview', needs=('history-row',), destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
def restore_preview(ctx):
    """When a picture's cached preview is missing, Restore preview in the row menu rebuilds it on disk and History draws
    the picture again. Red: looked at before clicking Restore preview."""
    row = history._row(ctx)
    ctx.wait(lambda: history._state(ctx)['canExpandPreview'], 'the item preview is loaded initially')
    detail = history._result(ctx.call('history.detail', {'id': row['id']}))
    preview_path, local_path = detail['previewPath'], detail['local']['path']
    ctx.expect(bool(preview_path) and ctx.shell('test -s ' + shlex.quote(preview_path))['returncode'] == 0,
               'the preview file exists before removal')
    # Close details and clear selection so History does not regenerate the preview before the row menu opens.
    history_view._toggle_details(ctx)
    ctx.wait(lambda: not history._state(ctx)['inspectorVisible'], 'details are closed')
    ctx.view('ui.history', {'action': 'clearSelection'})
    ctx.wait(lambda: history._state(ctx)['selectedRows'] == 0, 'nothing is selected')
    reply = python(ctx, REMOVE_PREVIEWS, ctx.target.root, preview_path)
    ctx.expect(reply['returncode'] == 0, 'cached preview files are removed')
    ctx.expect(ctx.shell('test ! -e ' + shlex.quote(preview_path))['returncode'] == 0, 'the preview file is gone from disk')
    shows = 'Restore preview recreates the missing preview file and announces Preview restored.'

    def click_restore():
        point, head = everyday._shown_item(ctx, everyday.LIST, detail['name'])
        ctx.focus('history', raise_window=False)
        ctx.click_at(*point, button='right', head=head)
        history._wait_menu(ctx, 'Restore preview')
        ctx.frame('row-menu-restore')
        ctx.click('text:Restore preview', window='historyRowMenu')

    def seen_restored():
        def ready():
            notice = (history._state(ctx).get('errorNotice') or {}).get('text')
            return (notice == 'Preview restored.'
                    and ctx.shell('test -s ' + shlex.quote(preview_path))['returncode'] == 0)
        ok = bool(_poll(ctx, ready, timeout=20))
        exists = ctx.shell('test -s ' + shlex.quote(preview_path))['returncode'] == 0
        notice = (history._state(ctx).get('errorNotice') or {}).get('text')
        in_turn.found(ctx, preview_file_on_disk=exists, restored_notice_shown=notice == 'Preview restored.')
        ctx.expect(ok, shows)

    in_turn.act(ctx, click_restore, seen_restored, shows=shows)
    history_view._toggle_details(ctx)
    everyday._choose(ctx, detail)
    history_copy_delete._shown_picture(ctx, local_path, 'History draws the restored preview picture')
    ctx.frame('restored-preview', window='history')
    in_turn.end(ctx)


# --- 8. History in-app error notice: Dismiss this error and Open error log

@recipe('history.error-notice', needs=('history_delete',), destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
def history_error_notice(ctx):
    """When a deletion fails while History watches it, History's in-app error notice appears: Dismiss this error hides
    it, and after retrying, Open error log jumps to Settings → Error log with that failure selected. Red: looked at before each click."""
    row = history._row(ctx, 'history_delete')
    server = ctx.fixture('loopback-s3')
    before = history._result(ctx.call('history.detail', {'id': row['id']}))
    server.control(failDeletes=True)
    try:
        history_copy_delete._delete(ctx)
        ctx.wait(lambda: (history._state(ctx).get('errorNotice') or {}).get('link') is True
                 and bool(history._nodes(ctx, name='Open error log', role='push button'))
                 and bool(history._nodes(ctx, name='Dismiss this error')),
                 'History shows the error notice with Open error log and Dismiss', timeout=60)
        ctx.frame('error-notice-shown', window='history')

        shows_dismiss = 'Dismiss this error hides History error notice'

        def seen_dismissed():
            gone = bool(_poll(ctx, lambda: not history._state(ctx).get('errorNotice')
                              and not history._nodes(ctx, name='Open error log', role='push button'), timeout=10))
            in_turn.found(ctx, error_notice_hidden=gone)
            ctx.expect(gone, shows_dismiss)

        in_turn.act(ctx, lambda: history._click_history_node(ctx, {'name': 'Dismiss this error'}),
                    seen_dismissed, shows=shows_dismiss)
        ctx.frame('error-notice-dismissed', window='history')

        decoy_files = settings_effects._files(ctx, 'errdecoy', decoy__png=77)
        server.control(failDeletes=True, failWrites=True)
        retry = history_copy_delete._deletion_button(ctx, 'Retry', before)
        history._click_history_node(ctx, retry)
        ctx.wait(lambda: (history._state(ctx).get('errorNotice') or {}).get('link') is True
                 and bool(history._nodes(ctx, name='Open error log', role='push button')),
                 'the error notice returns after Retry deletion fails', timeout=60)
        # Put a newer, unrelated upload error at the top of the Error log without replacing History's notice,
        # so Open error log only passes if it jumps to the deletion failure rather than defaulting to the newest entry.
        decoy_done = settings_effects._upload(ctx, decoy_files, state=None)
        decoy_name = decoy_done['items'][0]['artifact']['name']
        ctx.wait(lambda: (entries := ctx.call('errors.list', {'limit': 5}).get('entries') or [])
                 and entries[0].get('kind') == 'upload' and entries[0].get('itemName') == decoy_name,
                 'the newer unrelated upload error is first in the Error log', timeout=15)
        ctx.expect(bool(history._nodes(ctx, name='Open error log', role='push button')),
                   'History still shows its deletion error notice after the unrelated upload failure')

        shows_open = 'Open error log opens Settings Error log with that deletion failure selected, not the newer upload error'

        def seen_error_log():
            def reached():
                if not (history._selected_page(ctx, 'Settings') and settings.page(ctx) == 'Errors'):
                    return False
                says = error_log._says(ctx)
                return ('Deletion: ' + before['name']) in says and ('Upload: ' + decoy_name) not in says
            ok = bool(_poll(ctx, reached, timeout=15))
            on_settings = history._selected_page(ctx, 'Settings')
            on_errors = on_settings and settings.page(ctx) == 'Errors'
            says = error_log._says(ctx) if on_errors else ''
            selected = on_errors and ('Deletion: ' + before['name']) in says
            not_newest = on_errors and ('Upload: ' + decoy_name) not in says
            in_turn.found(ctx, on_settings_tab=on_settings, error_log_open=on_errors,
                          deletion_entry_selected=selected, skipped_newer_upload_error=not_newest)
            ctx.expect(ok, shows_open)

        in_turn.act(ctx, lambda: everyday._button(ctx, 'Open error log'), seen_error_log, shows=shows_open, kept=in_turn.SCREEN)
    finally:
        server.control()
    in_turn.end(ctx)


# --- 9. Error log: Technical details disclosure and Copy details

@recipe('errors.technical-details', needs=error_log.FAILED, destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
def error_log_technical_details(ctx):
    """In Settings → Error log: Technical details reveals the recorded JSON entry and Copy details button, Copy details
    puts the exact recorded JSON entry on the clipboard and shows Details copied., and toggling Technical details hides it again.
    Red: looked at before expanding, copying, and collapsing."""
    upload, _ = error_log._failed(ctx)
    ctx.wait(
        lambda: any(
            '2 open' in (node.get(field) or '')
            for node in error_log._nodes(ctx)
            for field in ('description', 'name', 'text')
        ),
        'the Error log shows 2 open problems',
    )
    box = ctx.geometry('settings')
    point = history._node_point(ctx, box, error_log._row(ctx, error_log.UPLOAD)[0])
    ctx.focus('settings', raise_window=False)
    ctx.click_at(*point, head=box.get('head', 0))
    ctx.wait(lambda: ('Upload: ' + upload['name']) in error_log._says(ctx), 'the failed upload entry is selected')
    ctx.expect(not _error_detail_nodes(ctx, 'Copy details'), 'Copy details is hidden before expanding Technical details')
    expected = next(entry for entry in error_log._entries(ctx).values()
                    if entry.get('historyId') == upload['id'] and entry.get('kind') == 'upload')

    shows_expand = 'Technical details reveals the recorded JSON entry and Copy details button'

    def seen_expanded():
        def ready():
            return bool(_error_detail_nodes(ctx, 'Copy details')
                        and _error_detail_nodes(ctx, 'Error log entry, as recorded'))
        ok = bool(_poll(ctx, ready, timeout=10))
        in_turn.found(ctx, copy_details_shown=bool(_error_detail_nodes(ctx, 'Copy details')),
                      json_view_shown=bool(_error_detail_nodes(ctx, 'Error log entry, as recorded')))
        ctx.expect(ok, shows_expand)

    def expand_technical_details():
        _click_error_detail_button(ctx, 'Technical details')
        # Scroll the outer details pane (above the JSON box) so Copy details is completely in view.
        for _ in range(10):
            box = ctx.geometry('settings')
            wheel_x, wheel_y = _details_wheel_point(ctx, box)
            if _error_detail_nodes(ctx, 'Copy details') and _error_detail_nodes(ctx, 'Error log entry, as recorded'):
                ctx.focus('settings', raise_window=False)
                ctx.scroll(wheel_x, wheel_y, -4, head=box.get('head', 0), search=True)
                time.sleep(0.2)
                return
            ctx.focus('settings', raise_window=False)
            ctx.scroll(wheel_x, wheel_y, -4, head=box.get('head', 0), search=True)
            time.sleep(0.2)

    in_turn.act(ctx, expand_technical_details, seen_expanded, shows=shows_expand)
    ctx.frame('technical-expanded', window='settings')

    write_clipboard(ctx, 'text from before')
    shows_copy = 'Copy details puts the exact recorded JSON error entry on the clipboard and says Details copied.'

    def parse_copied():
        try:
            data = json.loads(settings.clipboard_text(ctx))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def seen_copied():
        def right():
            data = parse_copied()
            return (bool(data) and data.get('id') == expected['id'] and data.get('kind') == 'upload'
                    and data.get('operationId') == upload['operation_id'] and data.get('itemName') == upload['name']
                    and data.get('resolved') is False and 'Details copied.' in error_log._says(ctx))
        ok = bool(_poll(ctx, right, timeout=10))
        data = parse_copied()
        in_turn.found(ctx, clipboard_is_json=bool(data),
                      matches_recorded_entry=bool(data) and data.get('id') == expected['id'],
                      feedback_shown='Details copied.' in error_log._says(ctx))
        ctx.expect(ok, shows_copy)

    in_turn.act(ctx, lambda: _click_error_detail_button(ctx, 'Copy details'), seen_copied, shows=shows_copy)
    ctx.frame('technical-copied', window='settings')

    shows_collapse = 'clicking Technical details again hides the JSON view and Copy details'

    def seen_collapsed():
        def hidden():
            return (not _error_detail_nodes(ctx, 'Copy details', visible_only=False)
                    and not _error_detail_nodes(ctx, 'Error log entry, as recorded', visible_only=False))
        gone = bool(_poll(ctx, hidden, timeout=10))
        in_turn.found(ctx,
                      copy_details_hidden=not _error_detail_nodes(ctx, 'Copy details', visible_only=False),
                      json_view_hidden=not _error_detail_nodes(ctx, 'Error log entry, as recorded', visible_only=False))
        ctx.expect(gone, shows_collapse)

    in_turn.act(ctx, lambda: _click_error_detail_button(ctx, 'Technical details', direction=4), seen_collapsed, shows=shows_collapse)
    ctx.frame('technical-collapsed', window='settings')
    in_turn.end(ctx)


# --- 10. In-app warning banners: Dismiss on the no-output strip and on the action recovery banner

@recipe('shell.notice-dismiss', needs=('settings-multi-profile',), destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
def in_app_banner_actions(ctx):
    """Dismissing MainWindow's no-output warning strip hides it and keeps it hidden; dismissing the action recovery
    banner after a refused capture hides it too. Red: looked at before each dismiss click."""
    ctx.fixture('settings-multi-profile')
    profiles = settings.get(ctx)['document']['profiles']
    ctx.expect(bool(profiles), 'multi-profile fixture has a saved destination')
    first_profile = profiles[0]['id']

    # Part 1: no-output warning strip (commandOutputWarning) -> Dismiss button.
    settings.patch(ctx, {'archive': {'keepUploads': False},
                         'captureDefaults': {'destination': 'local', 'profileId': None},
                         'actions': {'region': {'destination': 'default', 'profileId': None}}})
    history._open(ctx)
    history._window_buttons_ready(ctx)
    warning_text = 'New captures have no output. Choose a destination or turn on Keep a local copy.'
    warning_nodes = lambda: history._nodes(ctx, name=warning_text)
    ctx.wait(warning_nodes, 'the no-output warning strip is shown')
    ctx.frame('output-warning-shown', window='history')

    def click_warning_dismiss():
        label = warning_nodes()[0]
        box = ctx.geometry('history')
        y, height = label['rect'][1], label['rect'][3]
        history._click_history_node(ctx, {'name': 'Dismiss',
                                          'within': [box['x'], y - 16, box['width'], height + 32]})

    shows_warning = 'Dismiss hides the no-output warning strip and it stays hidden'

    def seen_warning_gone():
        gone = bool(_poll(ctx, lambda: not warning_nodes(), timeout=10))
        if gone and not ctx.broken:
            time.sleep(1.5)
            gone = not warning_nodes()
        in_turn.found(ctx, banner='no-output warning strip', hidden=gone)
        ctx.expect(gone, shows_warning)

    in_turn.act(ctx, click_warning_dismiss, seen_warning_gone, shows=shows_warning)
    ctx.frame('output-warning-dismissed', window='history')

    # Part 2: action recovery banner (actionRecoveryNotification) -> Dismiss action error button.
    settings.patch(ctx, {'archive': {'keepUploads': False},
                         'captureDefaults': {'destination': 'upload', 'profileId': first_profile},
                         'actions': {'region': {'destination': 'local', 'profileId': None}}})
    history._open(ctx)
    history._window_buttons_ready(ctx)
    dismiss_recovery = lambda: history._nodes(ctx, name='Dismiss action error')
    ctx.expect(not dismiss_recovery(), 'no action recovery banner before Capture region')
    shell_menus._button(ctx, history._command_control('region'))
    ctx.wait(dismiss_recovery, 'the action recovery banner appears after Capture region is refused')
    ctx.call('ui.settingsPage', {'action': 'show', 'page': 'General'})
    ctx.wait(lambda: settings.page(ctx) == 'General' and bool(dismiss_recovery()),
             'the action recovery banner stays visible on General')
    ctx.frame('recovery-banner-shown', window='history')

    shows_recovery = 'Dismiss action error hides the action recovery banner and it stays hidden'

    def seen_recovery_gone():
        gone = bool(_poll(ctx, lambda: not dismiss_recovery(), timeout=10))
        if gone and not ctx.broken:
            time.sleep(1.5)
            gone = not dismiss_recovery()
        in_turn.found(ctx, banner='action recovery banner', hidden=gone)
        ctx.expect(gone, shows_recovery)

    in_turn.act(ctx, lambda: history._click_history_node(ctx, {'name': 'Dismiss action error'}),
                seen_recovery_gone, shows=shows_recovery)
    ctx.frame('recovery-banner-dismissed', window='history')
    in_turn.end(ctx)
