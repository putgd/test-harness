"""Prove Check again with a private X11 conflict and a marked local capture."""
from hashlib import sha256
import io
from pathlib import Path
import time

from .. import marker, seen
from ..catalog import image_modules
from ..fixtures import hotkeys, shortcut_x11 as native
from . import in_turn, outcomes, settings, settings_effects as effects

DIGIT = native.DIGIT
SEED = {'region': 'Ctrl+Shift+1', 'window': DIGIT, 'desktop': 'Ctrl+Shift+3'}


def _shortcuts(document):
    return {name: action.get('shortcut') for name, action in document['actions'].items()}


def _idle(ctx):
    status = settings.shortcut_status(ctx)
    if (status.get('holder') != 'x11' or status.get('available') is not True
            or status.get('keyPaths', {}).get('passive') is not True or effects._operations(ctx)):
        ctx.blocked('need an idle private resident with the X11 passive key path')
    return status.get('bindings', {})


def _start(ctx):
    native.guard(ctx)
    settings.opened(ctx, 2)
    # The Settings fixture restarts the resident and owns restoration of its original document.
    native.guard(ctx)
    current = settings.get(ctx)
    _private(ctx, current)
    _idle(ctx)
    before = _shortcuts(current['document'])
    empty = dict.fromkeys(before, '')
    if (not SEED.keys() <= before.keys() or before not in (empty, empty | SEED)
            or _shortcuts(settings.persisted(ctx)) != before):
        ctx.blocked('expected only the private development shortcuts on disk and in the resident')
    if before != empty:
        # Bind the write to the revision we inspected. Never clear another assignment.
        settings.call(ctx, 'settings.patch', {
            'expectedRevision': current['metadata']['observedRevision'],
            'patch': {'actions': {key: {'shortcut': ''} for key in SEED}},
        })

    def released():
        bindings = _idle(ctx)
        return (SEED.keys() <= bindings.keys()
                and all(entry.get('bound') is False and entry.get('requested') == ''
                        and not entry.get('actual') and entry.get('error') == 'disabled'
                        for entry in bindings.values()))

    ctx.wait(released, 'the resident reports all shortcuts disabled')
    if _shortcuts(settings.get(ctx)['document']) != empty or _shortcuts(settings.persisted(ctx)) != empty:
        ctx.blocked('the private shortcut baseline is not empty on disk and in the resident')
    if hotkeys.held(ctx, SEED):
        ctx.blocked('X11 still has a grab on a development shortcut')
    ctx.frame('hotkeys-start', window='settings')


def _private(ctx, current=None):
    profile = ctx.fixture('app-profile')
    current = current or settings.get(ctx)
    doc = current['document']
    action = doc['actions']['desktop']
    if not (profile.private and profile.isolated and ctx.target._created_root
            and current['metadata']['path'] == profile.config_path == ctx.target.root + '/config/putgd/config.json'
            and doc.get('profiles') == [] and not doc.get('shorteners')
            and doc['archive']['root'] == profile.output_dir and doc['archive']['keepUploads'] is True
            and action.get('destination') == 'local' and not action.get('profileId')):
        ctx.blocked('the desktop shortcut must save only in this fixture')
    return Path(profile.output_dir)


def _row(ctx):
    return effects._row(ctx, 'desktop')


def _stored(ctx):
    return settings.persisted(ctx)['actions']['desktop']['shortcut']


def _bound(ctx, chord):
    entry = settings.shortcut_status(ctx)['bindings']['desktop']
    row = _row(ctx)
    return (entry.get('bound') is True and not entry.get('error') and entry.get('requested') == chord
            and entry.get('actual') == chord and row['key'] == chord and row['state'] == 'set'
            and not row['bindingNote'])


def _activation(ctx):
    return settings.shortcut_status(ctx)['keyPaths']['lastActivation'] or {}


def _capture(ctx):
    """One press must reach the passive grab and save this marked desktop exactly once."""
    folder = _private(ctx)
    chord = DIGIT
    ctx.expect(_bound(ctx, chord) and _stored(ctx) == chord, 'the saved desktop key is active')
    before = effects._operations(ctx)
    reviews = len(ctx.reviews)
    existing = set(folder.rglob('*'))
    sequence = _activation(ctx).get('sequence', 0)
    shows = chord + ' starts desktop'
    with marker.window(ctx, full=True) as page, marker.fresh(ctx, page) as mark:
        # Establish focus before the red omission too. Never restore it during a press.
        target = native.prepare_marker(ctx, page)
        wanted = mark.value
        shown = []

        def press():
            def visible(image):
                shown.append(image.convert('RGB'))
                return sorted(marker.read(image)) == [wanted]
            ctx.expect(effects._operations(ctx) == before and _activation(ctx).get('sequence', 0) == sequence,
                       'no operation or activation before the keypress')
            native.press(ctx, page, target, visible)

        def started():
            try:
                return ctx.wait(lambda: effects._operations(ctx) - before, shows, timeout=6)
            finally:
                in_turn.found(ctx, pressed=chord, operations=sorted(effects._operations(ctx) - before))

        # The red run first withholds the press, then runs the very same capture.
        ids = in_turn.act(ctx, press, started, shows=shows)
        ctx.expect(len(ids) == 1, 'one operation for one press')
        identity, = ids
        done = effects._finished(ctx, identity)
        ctx.expect(done['id'] == identity and done['action'] == 'desktop' and len(done['items']) == 1,
                   'one completed desktop capture')
        item = done['items'][0]
        path, artifact = Path(item['local']['path']), item['artifact']
        ctx.expect(item['uploadStatus'] == 'local_only' and item['local']['status'] == 'saved' and artifact['id']
                   and path.resolve(strict=True) == path and path.is_relative_to(folder) and path not in existing
                   and 0 < path.stat().st_size <= 32 * 1024 * 1024 and path.is_file()
                   and sha256(path.read_bytes()).hexdigest() == artifact['sha256'], 'one private saved PNG')
        data = outcomes._payload(ctx, str(path), 'png', artifact['sha256'])
        image = image_modules()[0].open(io.BytesIO(data)).convert('RGB')
        in_turn.picture(ctx, 'screen-' + chord[-1], shown[0])
        in_turn.picture(ctx, 'saved-' + chord[-1], image)
        ctx.expect(image.size == shown[0].size, 'the PNG covers the whole screen')
        seen.shows(ctx, image, shown[0], (0, 0), 'the PNG matches the screen at the keypress')
        time.sleep(1)
        last = _activation(ctx)
        in_turn.found(ctx, operation=identity, artifact=artifact['id'], digest=artifact['sha256'],
                      marker=mark.value, activation=last)
        ctx.expect(last.get('sequence') == sequence + 1 and last.get('path') == 'passive'
                   and last.get('action') == 'desktop' and not last.get('suppressed')
                   and effects._operations(ctx) - before == ids, 'exactly one native desktop activation')
        in_turn.look(ctx, lambda: marker.older(ctx), lambda: mark.check(image, wanted),
                     lambda: marker.older(ctx, False), shows=marker.MARKER)
    if len(ctx.reviews) != reviews:
        ctx.blocked('the marked desktop or its cleanup needs review')
    return wanted


def refresh(ctx):
    _start(ctx)

    def taken():
        return hotkeys.held(ctx, {'desktop': DIGIT}) == {'desktop'}

    def conflict():
        entry = settings.shortcut_status(ctx)['bindings']['desktop']
        status = settings.call(ctx, 'ui.hotkeys', {'action': 'inspect'})['status'] or {}
        return (entry.get('requested') == DIGIT and entry.get('bound') is False
                and entry.get('error') == 'shortcut_conflict' and _row(ctx)['state'] == 'conflict'
                and status.get('action') == 'Check again' and status.get('checking') is False)

    if taken():
        ctx.blocked('the synthetic shortcut is already held')
    with native.conflict(ctx) as step:
        step()
        ctx.expect(taken(), 'another X11 client acquired the key')
        settings.patch(ctx, {'actions': {'desktop': {'shortcut': DIGIT}}})
        settings.saved(ctx, 'actions.desktop.shortcut', DIGIT, 2)
        ctx.wait(conflict, 'the resident and Hotkeys page show the external conflict')
        configured = settings.get(ctx)['document']['actions']
        ctx.frame('conflict', window='settings')
        step()
        time.sleep(3)
        shows = 'the desktop gives put.gd the hotkey'

        def click():
            if taken() or not conflict() or not settings._in_front(ctx):
                ctx.blocked('the key or Settings focus changed before Check again')
            settings.live_click(ctx, 'refreshShortcutSupport')

        def checked():
            try:
                ctx.wait(lambda: _bound(ctx, DIGIT) and taken(), shows, timeout=10)
            finally:
                in_turn.found(ctx, key=DIGIT, page=_row(ctx)['state'], grabbed=taken())

        in_turn.act(ctx, click, checked, shows=shows)
        step()
    ctx.expect(settings.get(ctx)['document']['actions'] == configured and _stored(ctx) == DIGIT,
               'Check again leaves the configured shortcuts in place')
    ctx.frame('refreshed', window='settings')
    _capture(ctx)
    in_turn.end(ctx)
