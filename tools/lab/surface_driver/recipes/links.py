"""Links lane. Synthetic uploads in disposable guests or individually verified local checks jobs.

The upload fixture supplies history_id, name, link (memory only) and optionally
expect={kind,name,preview,url_host,text}. ``notification_upload`` must be a fresh
upload fixture, so the desktop notification is still actionable. ``release``
supplies an expectation for the running build's actual GitHub release page.
All desktop-specific selectors belong in profile fragments.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import re
import time

from ..api import recipe
from ..browser import default_browser, open_and_verify, private_window
from ..fixtures import checks_links
from ..probe import hyprland_pick
from ..target import input_release, qcodes
from . import history, in_turn
from .breaks import write_clipboard

_DESTINATIONS = ('local', 's3', 'proton')
PAGE = 'default Firefox loaded the expected page content'      # open_and_verify's own test of what a link opened


def _value(fixture, key, default=None):
    return fixture.get(key, default) if isinstance(fixture, dict) else getattr(fixture, key, default)


def _guest(ctx):
    if ctx.placement not in ('guest', 'boat'):
        ctx.blocked('Links recipes require a disposable guest; physical desktops are excluded')
    # boat placement alone is not proof of a nested guest. The driver must
    # explicitly attest the guest identity in its profile.
    if ctx.placement == 'boat' and not ctx.profile.get('guest'):
        ctx.blocked('Boat links tests require a nested guest identity')


def _upload_fixture(ctx, name):
    upload = ctx.fixture(name)
    link = _value(upload, 'link')
    if not isinstance(link, str) or not link.startswith(('http://', 'https://')) or not _value(upload, 'name'):
        ctx.blocked('Links need an HTTP upload fixture with a filename; a local-save row has no browser page', issue=691)
    return upload


def _expect(ctx, upload):
    return _value(upload, 'expect') or {
        'kind': 'proton' if ctx.destination == 'proton' else 's3' if ctx.destination == 's3' else 'local',
        'name': _value(upload, 'name'), 'preview': True}


def _history(ctx, upload, details=True):
    ctx.view('ui.show', {'view': 'history'})
    ctx.view('ui.history', {'action': 'select', 'ids': [_value(upload, 'history_id')]})
    if details:
        ctx.view('ui.history', {'action': 'openDetails'})
    else:
        ctx.view('ui.history', {'action': 'closeDetails'})


def _desktop_forward(ctx):
    """Firefox fills the screen, and GNOME holds an ordinary banner back until nothing does.

    The key goes to the desktop itself: no put.gd window is in front that ctx.keys could ask for."""
    with input_release(ctx.review, label='a key chord'):
        # Fedora's GNOME has no key for the desktop itself; this one puts the window in front away.
        ctx.target.key(qcodes('Meta+H' if ctx.desktop.startswith('fedora-gnome') else 'Meta+D'))


def _firefox_forward(ctx):
    """The browser is in front again, the way a person does it on this desktop."""
    if not ctx.desktop.startswith('nixos-hyprland'):
        with input_release(ctx.review, label='a key chord'):
            ctx.target.key(qcodes('Alt+Tab'))
        time.sleep(1.5)
        return
    # NixOS's Hyprland has no key for the next window, so the paste went to put.gd's window and Firefox stayed blank (2026-12-23).
    # The keyboard is still put.gd's. A person clicks into Firefox.
    from .outcomes import _head_scale
    shown = lambda: ctx._probe('compositor_windows', {'compositor': ctx.profile['compositor']})['windows']
    windows = lambda rows: [w for w in rows if private_window(ctx, w) and not w.get('minimized')]
    if len(there := windows(rows := shown())) != 1:
        ctx.blocked('the desktop shows %d windows of the private Firefox to click into' % len(there))
    left, top, width, height = there[0]['frame']
    point = left + width // 2, top + height // 2

    def on_top(rows):
        """Whatever lies over Firefox there would get the click: a floating window, a notification, the launcher."""
        window = hyprland_pick(point, {'windows': rows})['window']
        if not window or window['id'] != there[0]['id']:
            ctx.blocked('Firefox is not on top in its own middle: %s would get the click' % (
                'the empty desktop' if not window else 'a panel or notification' if window.get('layer') else 'another window'))
        return True
    on_top(rows)
    # The desktop counts in its own units from its first monitor on, a click in the pixels of one monitor.
    box = ctx.geometry('history')
    x, y = (round((value - box.get(origin, 0)) * _head_scale(ctx, box)) for value, origin in zip(point, ('screen_x', 'screen_y')))
    ctx.click_drawn(x, y, box.get('head', 0), lambda image: on_top(shown()))
    ctx.wait(lambda: any(w.get('focus') for w in windows(shown())), 'a click into Firefox gives it the keyboard')


def _paste(ctx, behind=False):
    """Paste into Firefox's address line. BEHIND: put.gd's window has the keyboard or lies over Firefox, so Firefox comes to the front first."""
    # From the desktop clipboard: no URL appears in type_text/logs. The keys go to the desktop itself, because Firefox is no
    # window of put.gd that ctx.keys could ask for. Sent through History they stayed in History, and Firefox's page stayed blank.
    if behind:
        _firefox_forward(ctx)
    for chord in ('Ctrl+L', 'Ctrl+V', 'Return'):
        with input_release(ctx.review, label='a key chord'):
            ctx.target.key(qcodes(chord))
        time.sleep(.3)


@contextmanager
def _browser_turns(ctx, browser):
    """Keep the guest session. In containers enter a fresh transaction for each attempt.

    Omitting a click can leave History in front or the kiosk minimized. Each
    repair must start from its own focused blank, without helping the dispatch.
    """
    if getattr(ctx, 'host', None) == 'container':
        yield browser
    else:
        with browser:
            yield nullcontext()


def _uploaded_page(ctx, trigger, expected, what=PAGE):
    """For local jobs check the screen as well as Firefox's document and exact URL."""
    if getattr(ctx, 'host', None) != 'container':
        return open_and_verify(ctx, trigger, expected)

    def publish():
        trigger()  # The notification only knows its object after the upload.
        ctx.expect(expected.get('synthetic_image') is True and expected.get('url_digest'),
                   'the upload requires both Firefox image proof and the exact receipt address')

    return open_and_verify(ctx, publish, expected, what)


def _container_notification(ctx, names):
    """Publish once after making room for the banner. Match the click to that operation's own object."""
    from . import outcomes, tray, update_browser
    from ..fixtures.uploads import track
    checks_links.prepare(ctx, 'links.notification_open')
    server = checks_links.publication(ctx)
    source = ctx.fixture('image')
    scope = ctx._fixture_manager.scope
    outcomes._show_banners(ctx, scope)
    clicking = [True]

    def opens():
        tray._earlier_banners_away(ctx)
        with default_browser(ctx, 'firefox', restrict_to=server.endpoint):
            expected = dict(kind='s3', name='pending.png', preview=True)

            def trigger():
                update_browser._uncovered(ctx)
                known = {n['id'] for n in ctx.notifications()}
                sent = ctx.call('upload.files', {'paths': [source.path], 'profileId': server.profile_id})
                identity = sent.get('operationId') or sent['id']
                track(scope, 'operation.cancel', identity)
                notice = tray._notice(ctx, 'Upload complete', exclude=known, timeout=30)
                rows = [r for r in ctx.call('history.list', {'limit': 100})['records'] if r.get('operationId') == identity]
                ctx.expect(len(rows) == 1, 'this notification has exactly one new upload')
                row = rows[0]
                receipt = row.get('receipt')
                link = receipt.get('directUrl') if isinstance(receipt, dict) else None
                expected.update(checks_links.image(server, link, row.get('name')))
                if clicking:
                    tray._action(ctx, notice, 'default')

            _uploaded_page(ctx, trigger, expected)

    in_turn.look(ctx, clicking.clear, opens, lambda: clicking.append(True), shows=PAGE,
                 names=names, kept='browser-content')
    in_turn.end(ctx)


@recipe('notification.open-in-browser', timeout=480,
        destinations=_DESTINATIONS, desktop_drawn=True, checks=('notification.open-browser',), red=in_turn.red)
@in_turn.check
def notification_open(ctx):
    """A click on the banner of an upload shows the uploaded picture in the desktop's own browser."""
    from . import outcomes, tray
    from ..fixtures.uploads import submit
    names = ['notification.open-in-browser', 'notification.open-browser']
    if getattr(ctx, 'host', None) == 'container':
        return _container_notification(ctx, names)
    _guest(ctx)
    ctx.fixture('notification_upload')  # lazy descriptor, previously resolved by needs
    scope = ctx._fixture_manager.scope
    outcomes._show_banners(ctx, scope)
    if (ctx.profile.get('compositor') or {}).get('kind') == 'hyprctl':
        _upload_fixture(ctx, 'notification_upload')
        tray.banner_opens_browser(ctx, names)
        in_turn.end(ctx)
        return
    with default_browser(ctx, 'firefox'):
        clicking, known = [True], set()

        def opens():
            # An error banner of an earlier check stays, and the new one comes up in another place (Aurora, 2026-12-23).
            tray._earlier_banners_away(ctx)
            known.update(n['id'] for n in ctx.notifications())
            upload = submit(scope, remote=True)
            expected = dict(_expect(ctx, upload))

            def click():
                if clicking:
                    _desktop_forward(ctx)
                    if 'gnome' not in ctx.desktop:
                        # The others show a banner for a few seconds only, and Firefox needed them for its new tab: the file goes up again.
                        known.update(n['id'] for n in ctx.notifications())
                        sent = ctx.call('upload.files', {'paths': [ctx.fixture('image').path], 'profileId': ctx.fixture('loopback-s3').profile_id})
                        notice, identity = tray._notice(ctx, 'Upload complete', exclude=known), sent.get('operationId') or sent['id']
                        rows = ctx.call('history.list', {'limit': 100})['records']
                        expected['name'] = next(row['name'] for row in rows if row.get('operationId') == identity)
                    else:
                        notice = tray._notice(ctx, 'Upload complete', exclude=known)
                    tray._action(ctx, notice, 'default')
            open_and_verify(ctx, click, expected)
        # Red: nobody clicks the banner.
        in_turn.look(ctx, clicking.clear, opens, lambda: clicking.append(True), shows=PAGE,
                     names=names, kept='browser-content')
    in_turn.end(ctx)


@recipe('notification.link-copy-result', needs=('notification_upload',),
        destinations=_DESTINATIONS, desktop_drawn=True)
def notification_copy_result(ctx):
    _guest(ctx)
    with default_browser(ctx, 'firefox'):
        upload = _upload_fixture(ctx, 'notification_upload')
        notices = ctx.wait(lambda: [n for n in ctx.notifications()
                                   if 'Link copied to clipboard.' in n.get('body', '')],
                           'upload notification reports the link copied')
        ctx.expect(bool(notices), 'desktop notification reports successful copy')
        ctx.expect(ctx.clipboard_text() == _value(upload, 'link'), 'desktop clipboard contains this upload link')
        open_and_verify(ctx, lambda: _paste(ctx), _expect(ctx, upload))


def _history_browser(ctx, recipe_name):
    if getattr(ctx, 'host', None) == 'container':
        checks_links.prepare(ctx, recipe_name)
        server = checks_links.publication(ctx)
        upload = _upload_fixture(ctx, 'upload')
        expected = checks_links.image(server, upload.link, upload.name)
        return upload, expected, default_browser(ctx, 'firefox', restrict_to=server.endpoint)
    _guest(ctx)
    upload = _upload_fixture(ctx, 'upload')
    return upload, _expect(ctx, upload), default_browser(ctx, 'firefox')


@recipe('history.link-field', destinations=_DESTINATIONS, desktop_drawn=True, timeout=480, red=in_turn.red)
@in_turn.check
def history_link_field(ctx):
    """The link in an upload's details can be selected and copied by hand, and it opens the uploaded file."""
    upload, expected, browser = _history_browser(ctx, 'links.history_link_field')
    container = getattr(ctx, 'host', None) == 'container'
    if container:
        ctx.note('The selectable link and its content are checked. This public loopback link has no expiry.')
    copying = [True]
    link = _value(upload, 'link')
    with _browser_turns(ctx, browser) as turn:
        def copy():
            write_clipboard(ctx, 'about:blank')
            _history(ctx, upload)
            # The read-only field itself is selectable with actual keyboard input.
            ctx.click('historyLink', window='history')
            if copying:
                ctx.keys('Ctrl+A', 'Ctrl+C')

        def same():
            try:
                ctx.wait(lambda: ctx.clipboard_text() == link, 'the clipboard has exactly the link of this upload')
            finally:
                in_turn.found(ctx, the_clipboard_has='the link' if ctx.clipboard_text() == link else 'the text from before')

        def select_link():
            copy()
            if copying:
                same()

        def opens():
            def paste():
                # The restricted blank must have real focus before we raise History.
                if container:
                    select_link()
                _paste(ctx, behind=True)

            with turn:
                if not container:
                    select_link()
                _uploaded_page(ctx, paste, expected)
        # Red, both times: the field is clicked, but nobody copies what is in it.
        again = lambda: copying.append(True)
        in_turn.look(ctx, copying.clear, lambda: (copy(), same()), again, shows='the clipboard has exactly the link of this upload')
        in_turn.look(ctx, copying.clear, opens, again, shows=PAGE, kept='browser-content')
    in_turn.end(ctx)


@recipe('history.copy-link', needs=('upload',), destinations=_DESTINATIONS, desktop_drawn=True)
def history_copy_link(ctx):
    _guest(ctx)
    upload = _upload_fixture(ctx, 'upload')
    with default_browser(ctx, 'firefox'):
        _history(ctx, upload)
        ctx.click('copyHistoryLink', window='history')
        ctx.wait(lambda: ctx.clipboard_text() == _value(upload, 'link'), 'History Copy reaches desktop clipboard')
        open_and_verify(ctx, lambda: _paste(ctx, behind=True), _expect(ctx, upload))


@recipe('history.open-link', destinations=_DESTINATIONS,
        desktop_drawn=True, timeout=600, red=in_turn.red)
@in_turn.check
def history_open_link(ctx):
    """Open in the details of an upload, Open in browser in its row's menu, and an agent's request each show the uploaded file."""
    upload, expected, browser = _history_browser(ctx, 'links.history_open_link')
    container = getattr(ctx, 'host', None) == 'container'
    opening = [True]
    with _browser_turns(ctx, browser) as turn:
        def details():
            _history(ctx, upload)
            if opening:
                ctx.click('openHistoryLink', window='history')

        def row_menu():
            _history(ctx, upload, details=False)
            compositor = ctx.profile.get('compositor') or {}
            if ctx.environment['desktop'].startswith('nixos-hyprland') or compositor.get('kind') == 'toplevel-pixels':
                # Go back to History before looking for its row. labwc can't
                # place the row from the display while Firefox covers it.
                ctx.focus('history', raise_window=True)
            history._click_history_node(ctx, {'name': 'History items and upload activity'})     # waits until the details are closed
            ctx.view('ui.history', {'action': 'select', 'ids': [_value(upload, 'history_id')]})
            if opening:
                ctx.keys('Shift+F10')
                history._wait_menu(ctx, 'Open in browser')
                ctx.click('text:Open in browser', window='historyRowMenu')

        def agent():
            if opening:
                reply = ctx.mcp('open_history_link', {'id': _value(upload, 'history_id')})
                if container:
                    from .agents import _answer
                    ctx.expect(_answer(ctx, reply).get('opened') is True, 'MCP reports opening the link')
        # Red, each time: everything but the last step, the one that opens the link.
        for way, opens in (('Open in the details', details), ('Open in browser in the menu of the row', row_menu), ('open_history_link', agent)):
            shows = way + ' shows this upload in private Firefox' if container else PAGE

            def see():
                with turn:
                    _uploaded_page(ctx, opens, expected, shows)

            # On a miss in_turn saves its own missed-N frame. Never cite the
            # previous repair's browser-content as proof of the next omission.
            kept = None if container and ctx.red else 'browser-content'
            in_turn.look(ctx, opening.clear, see, lambda: opening.append(True), shows=shows, kept=kept)
            ctx.note(way + ' shows the page of this upload')
    in_turn.end(ctx)


def _release_browser(ctx):
    if getattr(ctx, 'host', None) != 'container':
        _guest(ctx)
        return _value(ctx.fixture('release'), 'expect'), default_browser(ctx, 'firefox')
    from . import update_browser
    checks_links.prepare(ctx, 'links.shell_version_link')
    feed = ctx.fixture('settings-update-feed')
    origin = checks_links.origin(feed)
    if feed.url != origin + '/' or feed.root != ctx.target.root + '/state/feed-' + ctx._fixture_manager.scope.token[:8]:
        ctx.blocked('expected this job’s private release server')
    build = ctx.call('update.status')['build']
    snapshot = ctx.call('ui.snapshot')
    version = build.get('version')
    if (build.get('supported') is not True or not isinstance(version, str)
            or not re.fullmatch(r'[2-9][0-9]\.[1-9][0-9]{2,3}\.[1-9][0-9]{0,8}(-nightly)?', version)
            or snapshot['build'].get('dirty') is not False or snapshot['build'].get('version') != version):
        ctx.blocked('the menu needs an identified, clean, tagged package')
    address = update_browser.notes(version)
    source = update_browser.GITHUB + address
    for descriptor in (build.get('releaseLink'), snapshot.get('diagnostics', {}).get('release')):
        if descriptor is not None and (not isinstance(descriptor, dict) or descriptor.get('url') != source
                                       or descriptor.get('version', version) != version):
            ctx.blocked('the release address disagrees with the running version')
    expected = update_browser.page(version, address)
    destination = origin + expected['url_path']
    expected.update(text='The release notes of put.gd ' + version, url_digest=checks_links.digest(destination))
    update_browser._write_page(ctx, feed, version, address, 'The release notes of put.gd ')
    ctx.note('Version link dispatch to a synthetic release page only. Browser failure and Copy release link were not exercised.')
    return expected, default_browser(ctx, 'firefox', restrict_to=origin, stand_in={source: destination})


@recipe('shell.version-link', destinations=('local',), desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def shell_version_link(ctx):
    """The version in put.gd's menu opens the page of that release."""
    expected, browser = _release_browser(ctx)
    opening = [True]
    with _browser_turns(ctx, browser) as turn:
        def trigger():
            ctx.view('ui.show', {'view': 'history'})
            ctx.click('applicationMenu', window='history')
            version = {'owned': True, 'pid': ctx.geometry('history')['pid'], 'name': 'put.gd version *', 'role': 'menu item'}
            ctx.wait(lambda: ctx.accessible(version), 'the menu shows the version')
            if opening:
                ctx.click('text-glob:put.gd version *', window='applicationMenuPopup')
            else:
                ctx.keys('Escape')
        # Red: the menu is opened, and closed again without a click on the version.
        shows = 'the version opens its exact release address through loopback' if getattr(ctx, 'host', None) == 'container' else PAGE

        def see():
            with turn:
                open_and_verify(ctx, trigger, expected, shows)

        in_turn.look(ctx, opening.clear, see, lambda: opening.append(True), shows=shows, kept='browser-content')
    in_turn.end(ctx)
