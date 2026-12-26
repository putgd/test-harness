"""Where captures go: choose it by hand, capture the desktop and look at which server folder or local folder got the picture.

A red run puts the old choice back behind the Settings page, so the choice has no effect; where a check shows several, one after the other.
"""
from __future__ import annotations

from copy import deepcopy
import json
import shlex
import time

from tools.lab.surface_driver.api import recipe
from . import in_turn, settings
from .destinations_effects import _asked, _upload
from .settings import choose, frame, opened, patch, saved
from .settings_effects import _changed, _finished, _operations, no_effect
from .settings_input import click as live_click

FOLDERS = ('first', 'second')
LOCAL = {'destination': 'local', 'profileId': None}
INHERIT = {'destination': 'default', 'profileId': None, 'publicationMode': 'default'}


def _open(ctx):
    """Save & share, with two destinations that work: each puts its files into a folder of its own."""
    ctx.server, ctx.uploads = ctx.fixture('loopback-s3'), 0
    profiles = []
    for folder in FOLDERS:
        profile = deepcopy(ctx.server.profile)
        profile.update(id='surface-' + folder, label='The ' + folder + ' one')
        profile['settings']['objectPrefix'] = folder + '/'
        profiles.append(profile)
    opened(ctx, 4, fixture='loopback-s3')
    ctx._fixture_manager.scope.initialize()
    patch(ctx, {'profiles': profiles, 'captureDefaults': {**LOCAL, 'publicationMode': 'default'},
                'actions': {'desktop': INHERIT}})
    for profile in profiles:
        job = ctx.call('setup.unlockCredentials', {'profileId': profile['id'], 'expectedRevision': settings.get(ctx)['metadata']['observedRevision']})['setupId']
        ctx.wait(lambda: ctx.call('setup.inspect', {'id': job})['state'] == 'completed', profile['label'] + ' can be used')
    opened(ctx, 4, fixture='loopback-s3')
    frame(ctx, 'before', 4)


def _capture(ctx):
    """Capture the desktop. Returns the server folder that got the picture, or None, and the operation, or None if put.gd refuses."""
    before = len(_asked(ctx))
    reply = json.loads(ctx.cli('action.invoke', json.dumps({'action': 'desktop'}))['stdout'])
    if reply.get('ok') is False:
        ctx.note('the capture is refused: ' + str((reply.get('error') or {}).get('code')))
        return None, None
    done = _finished(ctx, reply.get('result', reply)['operationId'])
    puts = [event['object'].split('/')[1] for event in _asked(ctx)[before:] if event['method'] == 'PUT']
    ctx.note('the picture went to: ' + repr(puts))
    ctx.view('ui.show', {'view': 'settings'})
    ctx.expect(len(puts) <= 1, 'the picture is uploaded at most once')
    return puts[0] if puts else None, done


def _folder(ctx, wanted, what):
    got, done = _capture(ctx)
    in_turn.found(ctx, expected=what, the_server_got_it_in_the_folder=got, refused=done is None)
    ctx.expect(done is not None and got == wanted, what)
    ctx.expect(bool(done['items'][0].get('link')) == bool(wanted), 'there is a link only for an upload')


@recipe('capture.default-destination', timeout=300, red=no_effect)
def default_destination(ctx):
    """Captures and uploaded files go to the destination that was chosen, and nowhere without one."""
    _open(ctx)
    _folder(ctx, None, 'without a destination nothing is uploaded')
    for index, folder in ((1, 'first'), (2, 'second')):
        choose(ctx, 'defaultCaptureDestination', index)
        saved(ctx, 'captureDefaults.profileId', 'surface-' + folder, 4)
        _changed(ctx, {'captureDefaults': LOCAL})
        _folder(ctx, folder, 'a capture goes to the ' + folder + ' destination')
        ctx.expect(_upload(ctx)[1]['object'].startswith('surface-fixture/' + folder + '/'), 'an uploaded file goes there too')
        frame(ctx, folder, 4)
    choose(ctx, 'defaultCaptureDestination', 0)
    ctx.wait(lambda: not settings.persisted(ctx)['captureDefaults'].get('profileId'), 'no destination is saved again')
    _folder(ctx, None, 'without a destination nothing is uploaded again')


def _inspect_exception(ctx, inherited, control=None):
    """Inspect never opens a page. Its rows include the cards below the fold."""
    page = ctx.call('ui.settingsPage', {'action': 'inspect'})
    if page.get('page') != 'Output' or page.get('current') is not True or not page.get('columns'):
        ctx.blocked('Save & share is not the visible Settings page', issue=856)
    cards = [card['rows'] for card in page['cards'] if any(r.get('in') == 'captureExceptionDesktop' for r in card['rows'])]
    headers = [r for rows in cards for r in rows if r.get('in') == 'captureExceptionDesktop']
    if len(headers) > 1 or (headers and headers[0].get('label') != 'Capture desktop'):
        ctx.blocked('Capture desktop exception header is ambiguous or inconsistent', issue=856)
    state = settings.state(ctx).get('settings', {})
    routing = state.get('captureRouting', {})
    desktop = routing.get('desktop', {})
    if state.get('section') != 'Output' or routing.get('default', {}).get('profileId') != 'surface-first':
        return 'Save & share has not reported the first destination as the default'
    if desktop.get('inherited') is not inherited:
        return 'Capture desktop routing did not change as expected, card ' + ('present' if headers else 'absent')
    if inherited:
        return 'Capture desktop card is still present' if headers else None
    if not headers:
        return 'Capture desktop exception card is absent from Save & share'
    if control != 'profileDesktop' and desktop.get('profileId') != 'surface-second':
        return 'Capture desktop did not report the second destination'
    if control == 'removeDesktopException':
        matches = [b for b in headers[0].get('buttons', ()) if b.get('name') == control]
    else:
        matches = [r for r in cards[0] if r.get('control') == control]
        if any(r.get('in') != 'captureEditorDesktop' or r.get('kind') != 'choice' for r in matches):
            ctx.blocked('Wrong exception editor or control type for ' + control, issue=856)
    if len(matches) > 1:
        ctx.blocked('Duplicate Capture desktop control in Settings: ' + control, issue=856)
    if not matches:
        return 'Capture desktop card is missing ' + control
    if matches[0].get('enabled') is not True:
        return 'Capture desktop control is disabled: ' + control
    return None


def _confirm_exception(ctx, inherited, control=None):
    for _ in range(12):
        reason = _inspect_exception(ctx, inherited, control)
        if not reason:
            ctx.note('Capture desktop inherits the default' if inherited else 'Capture desktop exception contains ' + control)
            return
        time.sleep(.2)
    ctx.blocked(reason, issue=856)


def _inside(rect, bounds):
    x, y, w, h = rect
    left, top, width, height = bounds
    return w > 0 and h > 0 and left <= x and top <= y and x+w <= left+width and y+h <= top+height


def _exception_parents(ctx, row, pid):
    parents = [p for p in row.get('ancestors', ()) if p['role'] not in ('application', 'desktop frame')]
    if any(p.get('pid') != pid for p in parents):
        ctx.blocked('Settings scroll pane has a different owner', issue=856)
    return parents


def _exception_visible(ctx, target, geometry):
    """A resizable page may fit exactly. Only scrolling needs an overflowing body."""
    parents = _exception_parents(ctx, target, geometry['pid'])
    if target.get('window_id') not in (None, geometry['window_id']):
        ctx.blocked('Capture desktop control belongs to another window', issue=856)
    rect = target.get('rect')
    if not rect:
        return False
    if target.get('window_id') != geometry['window_id'] or target.get('coordinate_space') != 'desktop':
        ctx.blocked('Capture desktop control has no verified Settings placement', issue=856)
    window = [geometry[k] for k in ('x', 'y', 'width', 'height')]
    return (target.get('showing') is True and _inside(rect, window) and bool(parents)
            and all(p.get('rect') and _inside(rect, p['rect']) for p in parents))


def _exception_pane(ctx, rows, geometry):
    """Find the viewport enclosing the taller page body, using placed controls only.

    Qt calls the viewport a filler. Defaults and exceptions share the Output
    column, so a default can locate it even when the only exception is offscreen.
    Unplaced rows have window-relative ancestors and cannot locate the wheel.
    """
    window = [geometry[k] for k in ('x', 'y', 'width', 'height')]
    panes = set()
    for row in rows:
        if (row.get('owned') is not True or row.get('pid') != geometry['pid'] or
                not row.get('rect') or not _inside(row['rect'], window) or not row.get('showing') or row.get('popup') or
                row.get('window_id') != geometry['window_id'] or row.get('coordinate_space') != 'desktop' or
                'outputPreferenceColumn' not in (row.get('accessibleId') or '').split('.')):
            continue
        parents = _exception_parents(ctx, row, geometry['pid'])
        for parent, child in zip(parents, parents[1:]):
            if parent['role'] not in ('scroll pane', 'viewport', 'filler') or not parent.get('rect') or not child.get('rect'):
                continue
            x, y, w, h = parent['rect']
            _, body_y, _, body_height = child['rect']
            if body_height > h > 0 and w > 48 and body_y <= y and y+h <= body_y+body_height:
                panes.add((x, y, w, h, child['rect'][1]))
                break
    if len(panes) != 1:
        ctx.blocked('Capture desktop has no unique live Settings scroll viewport', issue=856)
    pane = panes.pop()
    if not _inside(pane[:4], window):
        ctx.blocked('Settings scroll pane is outside its window', issue=856)
    return pane


def _exception_click(ctx, owner, control, index=None):
    """Scroll only the Output page. The ordinary click resolves and guards the same object again."""
    _confirm_exception(ctx, False, control)
    seen = set()
    for step in range(20):
        geometry = ctx.geometry('settings')
        if not owner[0] or not owner[1] or (geometry.get('pid'), geometry.get('window_id')) != owner:
            ctx.blocked('Settings owner changed during exception lookup', issue=856)
        ctx.focus('settings')
        query = {'owned': True, 'pid': owner[0], 'window': 'put.gd', 'visible': True}
        rows = ctx.accessible(dict(query, role='combo box'))
        if index is None:
            rows += ctx.accessible(dict(query, role='push button'))
        targets = [r for r in rows if r.get('objectName') == control]
        if len(targets) > 1:
            ctx.blocked('Duplicate accessible Capture desktop control: ' + control, issue=856)
        target = targets[0] if targets else {}
        rect = target.get('rect') or target.get('unclipped_rect')
        if target:
            path = (target.get('accessibleId') or '').split('.')
            branch = ['captureExceptions', 'captureExceptionDesktop']
            if index is not None:
                branch.append('captureEditorDesktop')
            roles = ('combo box',) if index is not None else ('button', 'push button')
            if (target.get('owned') is not True or target.get('pid') != owner[0] or target.get('popup')
                    or target.get('role') not in roles or target.get('enabled') is not True or path[-1] != control
                    or not any(path[i:i+len(branch)] == branch for i in range(len(path)))):
                ctx.blocked('Unverified Capture desktop control or card: ' + control, issue=856)
            if not rect or min(rect[2:]) <= 0:
                ctx.blocked('Capture desktop control has no desktop bounds: ' + control, issue=856)
            if _exception_visible(ctx, target, geometry):
                ctx.note(f'{control} step {step}, verified target {rect}')
                # The probe checks every clipping ancestor again before the compositor hit test.
                _confirm_exception(ctx, False, control)
                ctx.click(control, window='settings', expected=target)
                if index is not None:
                    ctx.keys('Esc')
                    focused = ctx.accessible({'owned': True, 'pid': owner[0], 'visible': True, 'showing': True,
                                              'role': 'combo box', 'states': {'focused': True}})
                    if len(focused) != 1 or any(focused[0].get(k) != target[k] for k in
                                                ('window_id', 'a11y_bus', 'a11y_path', 'objectName')):
                        ctx.blocked('Capture desktop choice did not receive focus: ' + control, issue=856)
                    ctx.keys('Alt+Down', 'Home', *('Down',) * index, 'Return', 'Tab')
                    ctx.frame('keys-after-' + control)
                return
        # An offscreen rectangle tells us which way to scroll, never where to click.
        x, y, w, h, offset = _exception_pane(ctx, rows, geometry)
        ctx.note(f'{control} step {step}, pane {[x, y, w, h]}, page y {offset}, target {rect}')
        if rect:
            left, top, width, height = rect
            if left < x or left+width > x+w or height > h:
                ctx.blocked('Capture desktop control cannot fit in the pane: ' + control, issue=856)
            if y <= top and top+height <= y+h:
                ctx.blocked('Capture desktop control is not placed in the owned pane: ' + control, issue=856)
        if offset in seen or step == 19:
            break
        seen.add(offset)
        _confirm_exception(ctx, False, control)
        if ctx.geometry('settings') != geometry:
            ctx.blocked('Settings window changed before scrolling', issue=856)
        scale = geometry.get('scale', 1)
        ctx.scroll(round((x+w-24-geometry.get('screen_x', 0))*scale),
                   round((y+h/2-geometry.get('screen_y', 0))*scale),
                   3 if rect and rect[1] < y else -3, head=geometry.get('head'))
    ctx.blocked('Capture desktop control remained ' + ('clipped: ' if target else 'absent from AT-SPI: ') + control, issue=856)


@recipe('capture.exceptions', timeout=600, red=in_turn.red)
@in_turn.check
def exceptions(ctx):
    """An exception sends one kind of capture elsewhere and nothing else. Without the exception it goes to the default again.

    Its sharing is looked at only as the routing put.gd works with: on this server every upload gets a link either way."""
    _open(ctx)
    patch(ctx, {'captureDefaults': {'destination': 'upload', 'profileId': 'surface-first'}})
    _folder(ctx, 'first', 'at first a desktop capture goes to the default')
    inspect = (ctx.profile.get('settings', {}).get('inspect_desktop_exception') and ctx.host == 'container'
               and ctx.placement == 'native' and ctx.package == 'rpm' and ctx.destination == 'local'
               and ctx.profile.get('session') == 'wayland')
    if inspect:
        _confirm_exception(ctx, True)
    if not ctx.accessible({'owned': True, 'name': 'Add an exception…', 'visible': True, 'showing': True}):
        live_click(ctx, 'captureExceptionsToggle')      # the list is open already when it has exceptions
    live_click(ctx, 'text:Add an exception…')
    geometry = ctx.geometry('settings')
    pid = geometry['pid']
    owner = (pid, geometry.get('window_id'))
    ctx.wait(lambda: ctx.accessible({'owned': True, 'pid': pid, 'role': 'menu item', 'name': 'Capture desktop', 'visible': True, 'showing': True}),
             'the menu shows Capture desktop')
    ctx.click('text:Capture desktop', window='settingsMenu')

    def select(control, index):
        if inspect:
            return _exception_click(ctx, owner, control, index)
        choose(ctx, control, index)

    select('profileDesktop', 2)
    saved(ctx, 'actions.desktop.profileId', 'surface-second', 4)
    select('publicationDesktop', 1)
    saved(ctx, 'actions.desktop.publicationMode', 'share', 4)
    routing = lambda: settings.routing(ctx)
    ctx.wait(lambda: routing()['desktop']['publicationMode'] == 'share' and routing()['default']['publicationMode'] == 'default',
             'only the exception has the sharing that was chosen')
    exception = {'actions': {'desktop': {k: settings.get(ctx)['document']['actions']['desktop'][k] for k in INHERIT}}}
    shows = 'a desktop capture goes to the destination of its exception'
    in_turn.setting(ctx, {'actions': {'desktop': INHERIT}}, lambda: _folder(ctx, 'second', shows), shows=shows)
    ctx.expect(_upload(ctx)[1]['object'].startswith('surface-fixture/first/'), 'an uploaded file still goes to the default')
    frame(ctx, 'exception', 4)
    if inspect:
        _exception_click(ctx, owner, 'removeDesktopException')
    else:
        live_click(ctx, 'removeDesktopException')
    saved(ctx, 'actions.desktop.destination', 'default', 4)
    if inspect:
        _confirm_exception(ctx, True)
    again = 'without the exception a desktop capture goes to the default again'
    in_turn.setting(ctx, exception, lambda: _folder(ctx, 'first', again), shows=again)
    frame(ctx, 'after', 4)
    in_turn.end(ctx)


@recipe('capture.no-output', timeout=480, red=in_turn.red)
@in_turn.check
def no_output(ctx):
    """With no output a capture is refused, and the page says so. Either button of the notice makes captures work again."""
    _open(ctx)
    nowhere = {'archive': {'keepUploads': False}, 'captureDefaults': {'destination': 'upload', 'profileId': None}}
    notice = lambda: ctx.accessible({'owned': True, 'name': 'New captures have no output.*', 'visible': True, 'showing': True})
    refusal, chosen, here = 'a capture is refused', 'a capture goes to the chosen destination', 'a capture is saved on this computer'

    def refused():
        before = _operations(ctx)
        reply = json.loads(ctx.cli('action.invoke', json.dumps({'action': 'desktop'}))['stdout'])
        time.sleep(2)
        in_turn.found(ctx, expected=refusal, put_gd_took_it=reply.get('ok') is not False, new_operations=len(_operations(ctx) - before),
                      reason=(reply.get('error') or {}).get('code'))
        ctx.view('ui.show', {'view': 'settings'})
        ctx.expect(reply.get('ok') is False and _operations(ctx) == before, refusal)

    def back():
        patch(ctx, nowhere)
        ctx.wait(notice, 'the page says that captures have no output')
    back()
    in_turn.look(ctx, lambda: patch(ctx, {'archive': {'keepUploads': True}}), refused, back, shows=refusal)
    frame(ctx, 'notice', 4)
    live_click(ctx, 'chooseCaptureDestination')
    ctx.keys('Home', 'Down', 'Return', 'Tab')
    saved(ctx, 'captureDefaults.profileId', 'surface-first', 4)
    ctx.wait(lambda: not notice(), 'the notice is gone')
    in_turn.setting(ctx, nowhere, lambda: _folder(ctx, 'first', chosen), shows=chosen)
    frame(ctx, 'destination', 4)
    back()
    live_click(ctx, 'enableLocalCopies')
    saved(ctx, 'archive.keepUploads', True, 4)
    ctx.wait(lambda: not notice(), 'the notice is gone again')

    def kept():
        got, done = _capture(ctx)
        path = done and done['items'][0]['local'].get('path')
        there = bool(path) and ctx.shell('test -s ' + shlex.quote(path))['returncode'] == 0
        in_turn.found(ctx, expected=here, uploaded=bool(got), file_on_this_computer=there, refused=done is None)
        ctx.expect(got is None and there, here)
    in_turn.setting(ctx, {'archive': {'keepUploads': False}}, kept, shows=here)
    frame(ctx, 'local', 4)
    in_turn.end(ctx)
