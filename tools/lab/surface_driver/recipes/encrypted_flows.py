"""Capture region (encrypted) and Upload encrypted files… from the tray, the main window and their hotkeys.

What the server receives is read without put.gd: the uploaded object must be an encrypted page (data-form="inline")
with none of the plaintext readable, and decrypting it by the published format (fixtures/album_truth.py) with the
#v1. key from the copied link must return the exact captured screen region pixels or original file bytes.
"""
from __future__ import annotations

import base64
from hashlib import sha256
import time

from tools.lab.surface_driver import seen
from tools.lab.surface_driver.api import DriverFailed, recipe
from tools.lab.surface_driver.fixtures import album_truth
from . import albums, entries, history, in_turn, notices, selectors, text, tray, tray_rows
from .notices import INSTEAD
from .settings_effects import _files, _script

REGION_ENCRYPTED = 'Capture region (encrypted)'
UPLOAD_FILES = 'Upload files…'
UPLOAD_ENCRYPTED = 'Upload encrypted files…'
PLAIN_CHORD = 'Ctrl+Shift+8'

SEALED_REGION = 'nobody can read the captured picture on the server'
OPENS_REGION = 'the copied link has a decryption key and opens the exact captured screen region'
SEALED_FILES = 'nobody can read the uploaded files on the server'
OPENS_FILES = 'every copied link has a decryption key and opens its file, byte for byte'
OPENS_CHECK = 'put.gd opens Destinations at the Encrypted links card and starts no upload'


def _wait_encrypted_entry(ctx, kind):
    """Wait until the resident reports the encrypted entry is available/shown."""
    if kind == 'region':
        ctx.wait(lambda: (cap := ctx.call('capabilities').get('encryptedRegion') or {}).get('shown') is True
                 and cap.get('available') is True, 'Capture region (encrypted) is available', timeout=20)
    elif kind == 'upload':
        ctx.wait(lambda: (ctx.call('capabilities').get('uploadFiles') or {}).get('encryptedEntry', {}).get('shown') is True,
                 'Upload encrypted files is shown', timeout=20)
    elif kind == 'region-check':
        ctx.wait(lambda: (ctx.call('capabilities').get('encryptedRegion') or {}).get('checkRequired') is True,
                 'Capture region (encrypted) requires Test upload and link', timeout=20)
    time.sleep(.5)


def _tray_has_row(ctx, label):
    """Whether put.gd's published tray menu includes LABEL as a visible row."""
    def walk(rows):
        for row in rows:
            yield row
            yield from walk(row.get('children') or ())
    return any(row.get('visible', True) and row.get('label') == label for row in walk(tray._menu_activity(ctx)['rows']))


def _pick_tray_submenu(ctx, submenu, row, frame_label):
    """Open SUBMENU in the tray and click ROW, using AT-SPI where available and verified pixel bounds elsewhere."""
    ctx.wait(lambda: _tray_has_row(ctx, row), 'the tray menu publishes ' + row, timeout=20)
    tray_rows._open_submenu(ctx, submenu, row)
    ctx.frame(frame_label)
    node = tray._node(ctx, row, 'menu item')
    ctx.expect(node.get('enabled', True), 'desktop control is enabled: ' + row)
    if not node.get('by_pixels'):
        tray._press(ctx, row, 'menu item')
        return
    # Pixel-only trays (Mint, Budgie, Omarchy) may truncate long labels such as Capture region (encrypted).
    # tray._node already matched the row through tray._rows_by_pixels; glide into the submenu and click its bounds.
    menu = ctx._tray_drawn
    x, y, w, h = node['rect']
    cx, cy = x + w // 2, y + h // 2
    head = menu.head
    image = ctx.target.capture_image(head)
    if menu.row is not None:
        ctx.target.pointer(cx, menu.row, image.width, image.height, head=head)
        time.sleep(.2)
    glide = range(28, -1, -4) if menu.row is not None and tray._plasma(ctx) else (18, 12, 6, 0)
    for step in glide:
        ctx.target.pointer(min(image.width - 1, cx + step), cy, image.width, image.height, head=head)
        time.sleep(.08)
    time.sleep(.3)
    lit = ctx.target.capture_image(head)
    box = (x, y, x + w, y + h)
    ctx.click_drawn(cx, cy, head, lambda now: seen.alike(now.convert('RGB').crop(box), lit.convert('RGB').crop(box)) >= .98)


def _show_main_window(ctx, page=None):
    """Show put.gd's main window on History, handling Hyprland tiling when PROOF-PAGE is open."""
    if page is not None and text._hyprland(ctx):
        time.sleep(2)
    ctx.view('ui.show', {'view': 'history'})
    history._wait_window(ctx, 'history')
    if page is not None and text._hyprland(ctx) and text._leaves_full_screen(ctx, page.role):
        places = []
        ctx.wait(lambda: places.append({k: v for k, v in ctx.geometry('history').items() if k in ('x', 'y', 'width', 'height')})
                 or len(places) > 1 and places[-1] == places[-2], "put.gd's window keeps its place", interval=.3)


def _pick_window_menu(ctx, action, entry, frame_label, page=None):
    """Right-click a command button in the main window header and pick ENTRY."""
    _show_main_window(ctx, page)
    label = history.COMMAND_LABELS[action]
    box, _, point = history._window_node(ctx, 'history', entries._command(ctx, label))
    ctx.focus('history', raise_window=False)
    ctx.click_at(*point, button='right', head=box.get('head', 0))
    ctx.wait(lambda: history._nodes(ctx, name=entry + '*'), 'the menu shows ' + entry)
    ctx.frame(frame_label)
    ctx.click('text:' + entry, window='historyRowMenu')


def _press_chord(ctx, page, chord):
    """Send a real hotkey chord, through the labwc witness when active."""
    if page is not None and getattr(page, 'witness', None):
        page.witness.key(chord)
    else:
        ctx.keys(chord)


def _is_sealed(served, plaintexts):
    """Check raw server bytes: one data-form="inline" container, not a raw PNG, and no plaintext readable."""
    matches = album_truth.ELEMENT.findall(served)
    page_ok = len(matches) == 1 and matches[0][0] == b'inline'
    raw_png = served.startswith(b'\x89PNG')
    readable = any(notices._holds(served, data) for data in plaintexts)
    return page_ok, raw_png, readable


def _decrypt_single(ctx, scope, link):
    """Download LINK and decrypt it independently with its #v1. key; returns (has_key, plaintext_or_None)."""
    key = album_truth.key_of(link)
    if key is None:
        return False, None
    try:
        matches = album_truth.ELEMENT.findall(albums.download(ctx, scope, link))
        if len(matches) != 1 or matches[0][0] != b'inline':
            return True, None
        form, sent = matches[0]
        return True, album_truth._counted(album_truth._stream(form.decode(), base64.b64decode(sent), key), 'file')[1]
    except (album_truth.NotAnAlbum, IndexError, ValueError) as error:
        ctx.note('the encrypted file does not open: ' + str(error))
        return True, None


def _capture_region_flow(ctx, scope, trigger_encrypted, trigger_plain, *, need_tray=False, on_ready=None):
    """Shared proof for Capture region (encrypted): ciphertext on server, #v1. link, and decrypted screen pixels."""
    service = albums.server(ctx, scope, 'region')
    albums.tested(ctx, service)
    _wait_encrypted_entry(ctx, 'region')
    if on_ready is not None:
        on_ready()
    page = ctx.fixture('proof-page')
    paste = ctx.fixture('paste-target') if need_tray else None
    now = {}

    def capture_once(encrypted):
        page.up()
        picture = text.fresh_picture()
        rect = page.show(png=text.png(picture), top=True)
        ctx.text.page, ctx.text.picture, ctx.text.rect = page, picture, rect
        text.click_page(ctx, page, rect)
        if need_tray:
            rect = ctx.text.rect = text.tray_reachable(ctx, rect, paste)
        before_ops = {op['id'] for op in history._recent(ctx)}
        with selectors._portal_scope(ctx):
            (trigger_encrypted if encrypted else trigger_plain)(page, rect)
            text.select(ctx, rect, page)
        operation = history._new_operation(ctx, before_ops, 'region')['id']
        ctx.expect(history._settle(ctx, operation)['state'] == 'completed', 'the capture upload is completed')
        row = ctx.wait(lambda: next((r for r in ctx.call('history.list', {'limit': 50})['records']
                                     if r.get('operationId') == operation and albums.link_of(r)), None),
                       'the capture is in History with a link', timeout=30)
        kept = text.read_file(ctx, ctx.call('history.detail', {'id': row['id']})['local']['path'])
        now.update(row=row, kept=kept, picture=picture)

    def hidden():
        served = albums.download(ctx, scope, albums.link_of(now['row']))
        page_ok, raw_png, readable = _is_sealed(served, [now['kept']])
        in_turn.found(ctx, on_the_server='encrypted page' if page_ok else 'raw PNG' if raw_png else 'other',
                      bytes=len(served), raw_png_on_server=raw_png, readable_on_server=readable)
        ctx.expect(page_ok and not raw_png and not readable, SEALED_REGION)

    def opened():
        link = albums.copied_link(ctx, scope, now['row'])
        has_frag, got = _decrypt_single(ctx, scope, link)
        pixels_match = False
        if got is not None:
            try:
                got_image = text.pixels(got)
                at = text.truth.found_in(now['picture'], got_image, (text.EDGE, text.EDGE))
                wanted = (now['picture'].width + 2 * text.EDGE, now['picture'].height + 2 * text.EDGE)
                pixels_match = (at is not None
                                and abs(got_image.width - wanted[0]) <= 2
                                and abs(got_image.height - wanted[1]) <= 2
                                and text.truth.only_white_around(got_image, at, now['picture'].size))
            except (OSError, SyntaxError, ValueError) as error:
                ctx.note('the decrypted bytes did not open as a picture: ' + str(error))
        in_turn.found(ctx, link_fragment=has_frag, decrypted_bytes=got and len(got),
                      matches_local_copy=got == now['kept'], matches_screen_pixels=pixels_match)
        ctx.expect(has_frag and got == now['kept'] and pixels_match, OPENS_REGION)

    if not ctx.red:
        capture_once(True)
    in_turn.look(ctx, lambda: capture_once(False), hidden, lambda: capture_once(True), shows=SEALED_REGION)
    in_turn.look(ctx, lambda: _script(ctx, INSTEAD, albums.link_of(now['row']), 'one byte'), opened, shows=OPENS_REGION)


def _upload_files_flow(ctx, scope, trigger_encrypted, trigger_plain, *, on_ready=None):
    """Shared proof for Upload encrypted files…: real file chooser, ciphertext on server, #v1. links and exact bytes."""
    ctx.fixture('file-dialog-fallback')
    service = albums.server(ctx, scope)
    scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
    albums.tested(ctx, service)
    _wait_encrypted_entry(ctx, 'upload')
    if on_ready is not None:
        on_ready()
    now, turn = {}, [0]

    def upload_once(encrypted):
        turn[0] += 1
        paths = _files(ctx, 'enc%d' % turn[0], **{'p%d__png' % turn[0]: turn[0] + 10, 'w%d__txt' % turn[0]: turn[0] + 20})
        wanted = [text.read_file(ctx, path) for path in paths]
        before = {op['id'] for op in ctx.call('operation.recent')['operations']}
        (trigger_encrypted if encrypted else trigger_plain)()

        def chooser_open():
            try:
                state = ctx.call('ui.fileDialog', {'dialog': 'uploadFiles', 'action': 'inspect'})
            except DriverFailed as error:
                if not str(error).endswith('ui_view_closed'):
                    raise
                return None
            return state if state.get('open') else None
        dialog = ctx.wait(chooser_open, 'the upload file window opens', timeout=20)
        ctx.expect(dialog.get('encrypt') is encrypted, 'the file window matches the requested encryption mode')
        albums.file_names(ctx, scope, ' '.join('"%s"' % path for path in paths))
        ctx.frame('file-window')
        ctx.keys('Return')
        operation = history._new_operation(ctx, before, 'files')['id']
        ctx.expect(history._settle(ctx, operation)['state'] == 'completed', 'the upload is completed')
        rows = ctx.wait(lambda: (found if len(found := [r for r in ctx.call('history.list', {'limit': 50})['records']
                                                        if r.get('operationId') == operation and albums.link_of(r)]) == len(paths) else None),
                        'all uploaded files are in History with links', timeout=30)
        now.update(rows=rows, wanted=wanted)

    def hidden():
        served = [albums.download(ctx, scope, albums.link_of(row)) for row in now['rows']]
        sealed_count = sum(_is_sealed(page, now['wanted'])[0] for page in served)
        readable = sum(notices._holds(page, data) for page in served for data in now['wanted'])
        in_turn.found(ctx, files_uploaded=len(served), encrypted_pages_on_the_server=sealed_count, readable_on_server=readable)
        ctx.expect(len(served) == sealed_count == len(now['wanted']) and not readable, SEALED_FILES)

    def opened():
        got, keys = [], 0
        for row in now['rows']:
            link = albums.copied_link(ctx, scope, row)
            has_key, data = _decrypt_single(ctx, scope, link)
            keys += int(has_key)
            if data is not None:
                got.append(data)
        wanted_digests = sorted(sha256(data).hexdigest() for data in now['wanted'])
        got_digests = sorted(sha256(data).hexdigest() for data in got)
        in_turn.found(ctx, files_uploaded=len(now['rows']), links_with_key=keys,
                      decrypted_files=len(got), same_byte_for_byte=got_digests == wanted_digests)
        ctx.expect(keys == len(now['rows']) and got_digests == wanted_digests, OPENS_FILES)

    if not ctx.red:
        upload_once(True)
    in_turn.look(ctx, lambda: upload_once(False), hidden, lambda: upload_once(True), shows=SEALED_FILES)
    in_turn.look(ctx, lambda: _script(ctx, INSTEAD, albums.link_of(now['rows'][0]), 'one byte'), opened, shows=OPENS_FILES)


def _untested_opens_check(ctx, scope, service, trigger, *, check_dialog=False):
    """Before Test upload and link passes, an encrypted entry opens Destinations at Encrypted links and uploads nothing."""
    entries._window(ctx)
    before_writes = albums.writes(ctx, scope, service)
    before_ops = {op['id'] for op in history._recent(ctx)}

    def shown():
        def ready():
            if not history._selected_page(ctx, 'Destinations'):
                return False
            if not history._nodes(ctx, name='Test upload and link', role='push button'):
                return False
            try:
                enc = ctx.call('ui.encryptedLinks', {'action': 'inspect'})
            except DriverFailed:
                return False
            return enc.get('profileId') == service.profile_id and enc.get('testOffered') is True
        until = time.monotonic() + (3 if ctx.broken else 15)
        while not (opened := ready()) and time.monotonic() < until:
            time.sleep(.3)
        dialog_open = False
        if check_dialog:
            try:
                dialog_open = bool(ctx.call('ui.fileDialog', {'dialog': 'uploadFiles', 'action': 'inspect'}).get('open'))
            except DriverFailed:
                dialog_open = False
        writes_now = albums.writes(ctx, scope, service)
        new_ops = {op['id'] for op in history._recent(ctx)} - before_ops
        in_turn.found(ctx, on_encrypted_links_card=opened, file_dialog_open=dialog_open,
                      new_operations=len(new_ops), server_writes=writes_now - before_writes)
        ctx.expect(opened and not dialog_open and not new_ops and writes_now == before_writes, OPENS_CHECK)

    in_turn.act(ctx, trigger, shown, shows=OPENS_CHECK)
    ctx.frame('encrypted-links-card', window='history')


@recipe('tray.menu-capture-region-encrypted', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def tray_region_encrypted(ctx):
    """Other captures -> Capture region (encrypted) in the tray: the server gets ciphertext, the copied link has a key,
    and decrypting it yields the exact captured screen region. Red: plain Capture region, and one byte changed on the server."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)

        def plain(page, rect):
            tray._menu(ctx)
            tray._press(ctx, 'region', 'menu item')

        _capture_region_flow(
            ctx, scope,
            lambda page, rect: _pick_tray_submenu(ctx, 'other-captures', REGION_ENCRYPTED, 'tray-other-captures'),
            plain,
            need_tray=True,
        )
    in_turn.end(ctx)


@recipe('shell.region-menu-encrypted', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def window_region_encrypted(ctx):
    """Capture region menu -> Capture region (encrypted) in the main window: ciphertext on server, link with key,
    and decrypted pixels match the captured screen region. Red: plain Capture region button, and one byte changed."""
    with text.lane(ctx) as scope:
        def plain(page, rect):
            _show_main_window(ctx, page)
            history._click_window_node(ctx, 'history', entries._command(ctx, history.COMMAND_LABELS['region']))

        _capture_region_flow(
            ctx, scope,
            lambda page, rect: _pick_window_menu(ctx, 'region', REGION_ENCRYPTED, 'menu-capture-region', page=page),
            plain,
        )
    in_turn.end(ctx)


@recipe('shortcut.region-encrypted', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def shortcut_region_encrypted(ctx):
    """The Capture region (encrypted) hotkey: ciphertext on server, link with key, and decrypted pixels match the
    captured screen region. Red: plain Capture region hotkey, and one byte changed on the server."""
    with text.lane(ctx) as scope:
        def bind_keys():
            text.bind(ctx, scope, 'regionencrypted', text.CHORD)
            if ctx.red:
                text.bind(ctx, scope, 'region', PLAIN_CHORD)

        _capture_region_flow(
            ctx, scope,
            lambda page, rect: _press_chord(ctx, page, text.CHORD),
            lambda page, rect: _press_chord(ctx, page, PLAIN_CHORD),
            on_ready=bind_keys,
        )
    in_turn.end(ctx)


@recipe('tray.menu-upload-encrypted', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def tray_upload_encrypted(ctx):
    """Files & albums -> Upload encrypted files… in the tray: chosen synthetic files arrive as ciphertext on the server,
    and their copied links decrypt byte for byte. Red: plain Upload files… row, and one byte changed on the server."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)
        _upload_files_flow(
            ctx, scope,
            lambda: _pick_tray_submenu(ctx, 'files-and-albums', UPLOAD_ENCRYPTED, 'tray-files-and-albums-encrypted'),
            lambda: _pick_tray_submenu(ctx, 'files-and-albums', UPLOAD_FILES, 'tray-files-and-albums-plain'),
        )
    in_turn.end(ctx)


@recipe('shell.upload-menu-encrypted', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def window_upload_encrypted(ctx):
    """Upload menu -> Upload encrypted files… in the main window: chosen synthetic files arrive as ciphertext on the server,
    and their copied links decrypt byte for byte. Red: plain Upload files… menu entry, and one byte changed on the server."""
    with text.lane(ctx) as scope:
        _upload_files_flow(
            ctx, scope,
            lambda: _pick_window_menu(ctx, 'clipboard', UPLOAD_ENCRYPTED, 'menu-upload-encrypted'),
            lambda: _pick_window_menu(ctx, 'clipboard', UPLOAD_FILES, 'menu-upload-plain'),
        )
    in_turn.end(ctx)


@recipe('shortcut.upload-encrypted', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def shortcut_upload_encrypted(ctx):
    """The Upload encrypted files… hotkey: chosen synthetic files arrive as ciphertext on the server, and their copied links
    decrypt byte for byte. Red: plain Upload files… hotkey, and one byte changed on the server."""
    with text.lane(ctx) as scope:
        def bind_keys():
            text.bind(ctx, scope, 'uploadencrypted', text.CHORD)
            if ctx.red:
                text.bind(ctx, scope, 'uploadfiles', PLAIN_CHORD)

        def by_hotkey(chord):
            entries._window(ctx)
            ctx.focus('history')
            ctx.keys(chord)

        _upload_files_flow(
            ctx, scope,
            lambda: by_hotkey(text.CHORD),
            lambda: by_hotkey(PLAIN_CHORD),
            on_ready=bind_keys,
        )
    in_turn.end(ctx)


@recipe('shell.upload-menu-encrypted-check', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def upload_encrypted_untested(ctx):
    """Upload menu -> Upload encrypted files… before Test upload and link passed: opens Destinations at the Encrypted links
    card instead of the file chooser, and uploads nothing. Red: looked at before clicking Upload encrypted files…."""
    with text.lane(ctx) as scope:
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        _wait_encrypted_entry(ctx, 'upload')
        _untested_opens_check(
            ctx, scope, service,
            lambda: _pick_window_menu(ctx, 'clipboard', UPLOAD_ENCRYPTED, 'menu-upload-encrypted-untested'),
            check_dialog=True,
        )
    in_turn.end(ctx)


@recipe('shortcut.region-encrypted-check', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def region_encrypted_untested(ctx):
    """Capture region (encrypted) hotkey before Test upload and link passed: opens Destinations at the Encrypted links card
    instead of capturing, and uploads nothing. Red: looked at before pressing the hotkey."""
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope, 'region')
        _wait_encrypted_entry(ctx, 'region-check')
        text.bind(ctx, scope, 'regionencrypted', text.CHORD)

        def press():
            entries._window(ctx)
            ctx.focus('history')
            ctx.keys(text.CHORD)

        _untested_opens_check(ctx, scope, service, press)
    in_turn.end(ctx)
