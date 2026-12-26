"""One real drag inside the second Review cover on the dedicated Mint X11 desktop."""
import hashlib
from pathlib import Path
import subprocess

from . import editor_input, probe
from .api import DriverFailed, RecipeBlocked, Stopped
from .fixtures.checks_keyring import require
from .recipes.scroll_pane import _process, _resident
from .target import installed_helper_digests

RECIPE = 'review.viewer_covers'


def on_mint(run):
    return run.host == 'container' and run.desktop == editor_input.DESKTOP


def guard(run, target):
    require(on_mint(run) and run.package == 'deb', 'expected a Mint checks job with the installed DEB')
    editor_input._mint_guard(run, target, RECIPE)


def _session(ctx, rid):
    guard(ctx, ctx.target)
    require(ctx.recipe.name == RECIPE and ctx.recipe.needs == ('recording',)
            and ctx.recipe.interactions == ('review.frame',) and not ctx.target._modifiers_pending
            and ctx.environment.get('target', {}).get('qt_platform') == 'xcb',
            'expected only the XCB Review cover check with no pending input')
    editor_input._private_session(ctx)
    clip = ctx.fixture('recording')
    require(rid and rid == ctx._ids.get('review') == clip.id == clip.operation_id
            and clip.synthetic is True and clip.source == ctx._fixture_manager.scope.root + '/source-' + rid[-8:] + '.mkv'
            and clip.output_dir == ctx._fixture_manager.scope.root + '/out'
            and ctx.fixture('destination').id == 'local'
            and ctx.call('recording.capabilities').get('active') == rid,
            'the active recording is not the private synthetic clip')


def _recorder(target, pid):
    """The installed recorder must still belong to this resident and private runtime."""
    parent, start = _process(pid, 'putgd-record', target.root)
    resident = _resident(target)
    require(parent == resident[0], 'Review belongs to another resident')
    expected = installed_helper_digests(target.run).get('putgd-record')
    try:
        with (Path('/proc') / str(pid) / 'exe').open('rb') as binary:
            require(hashlib.file_digest(binary, 'sha256').hexdigest() == expected, 'unverified recorder binary')
    except OSError:
        raise RecipeBlocked('unreadable recorder binary') from None
    return pid, start, resident


def _window(ctx):
    require(ctx._current_window == 'review' and ctx._input_head == 0, 'expected Review on the only head')
    window = ctx.geometry('review')
    require(window.get('states', {}).get('active') is True and window.get('override_redirect') is False
            and window.get('coordinate_space') == 'framebuffer' and window['scale'] == 1
            and window.get('window_id') and window['head'] == 0
            and not (window.get('screen_x') or window.get('screen_y')), 'expected active native Review')
    return window, (window['window_id'], _recorder(ctx.target, window['pid']))


def prepare(ctx, rid):
    _session(ctx, rid)
    _, owner = _window(ctx)
    with editor_input._display() as device:
        device.bind_window(owner[0])
        device.check()
    ctx.environment['placement_details']['review_gesture_backend'] = 'XTEST'
    return owner


def _target(ctx, rid, owner, masks, *, before=True):
    """Compute both points from one live picture, never from the catalog or supplied screen coordinates."""
    _session(ctx, rid)
    window, current = _window(ctx)
    require(current == owner, 'Review changed owner or X window')
    frame = ctx._live_control('text:Recording frame', 'review', window, [])
    require(frame.get('owned') is True and frame.get('pid') == window['pid'] and frame.get('window') == window['name']
            and frame.get('coordinate_space') == 'desktop' and not frame.get('popup'),
            'expected the visible recording frame in this Review window')
    info = ctx.call('recording.inspect', {'id': rid})
    state = ctx.call('recording.review', {'id': rid, 'action': 'inspect'})
    require(info['state'] == 'reviewing' and info['canvas'] == [640, 320] and state['visible'] and not state['playing']
            and state['size'] == [window['width'], window['height']], 'Review no longer shows the paused fixture')
    if before:
        require(state['armed'] == 'solid' and not state['viewer']['placeWaiting']
                and len(masks) == 2 and masks == info['edit']['masks'] and masks[0]['id'] != masks[1]['id']
                and all(m['kind'] == 'solid' for m in masks), 'expected Redact and the same two covers')
    x, y, w, h = masks[1]['rect']
    vx, vy, vw, vh = state['video']['rect']
    left, top = window['x'] + vx, window['y'] + vy
    require(0 <= x < x + w <= 640 and 0 <= y < y + h <= 320 and vw > 0 and vh > 0,
            'the second cover is outside the recording')
    path = tuple((round(left + (x + w * f) * vw / 640), round(top + (y + h * f) * vh / 320)) for f in (.25, .75))
    require(path[0][0] < path[1][0] and path[0][1] < path[1][1], 'the overlap drag has no area')
    width, height = ctx._dimensions(0)
    fx, fy, fw, fh = frame['rect']
    for a, b in path:
        require(0 <= a < width and 0 <= b < height and fx <= a < fx + fw and fy <= b < fy + fh
                and window['x'] <= a < window['x'] + window['width'] and window['y'] <= b < window['y'] + window['height'],
                'the drag leaves the live recording frame')
        try:
            hit = ctx._guard(window='review', geometry=window, point=(a, b), looks_only=True)
        except Stopped:
            raise
        except DriverFailed as error:
            raise RecipeBlocked('the recording frame is obscured') from error
        require(hit.get('ok') and hit.get('backend') == 'ewmh' and hit['active'] == hit['target'] == owner[0],
                'the recording frame lost foreground ownership')
        # The normal guard also accepts WM decorations for resize gestures.
        # Here the point must hit the recorder client itself.
        try:
            client = probe.x11_hit((a, b))
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            raise RecipeBlocked('could not read the Review X11 client under the drag') from error
        require(owner[0] in client['path'] and client['pid'] == window['pid'], 'drag misses the Review client')
    return path, (window['x'], window['y'], *state['size']), tuple(frame['rect']), tuple(state['video']['rect'])


def deliver(ctx, rid, owner, masks, *, modified, control=None):
    require(modified is True or (modified is False and ctx.red is True and ctx._missed is not None),
            'only the deliberate omission may drag without Ctrl')
    label = 'Ctrl-overlap' if modified else 'overlap-without-Ctrl'
    ctx.frame('before-' + label, window='review')
    target = _target(ctx, rid, owner, masks)
    if modified and ctx.red:
        require(control == target, 'the no-Ctrl control and Ctrl-drag need the same frame and path')
    path = target[0]
    try:
        with editor_input._display() as device:
            device.bind_window(owner[0])
            device.check()
            device.move(path[0])
            device.check(path[0])
            require(_target(ctx, rid, owner, masks) == target, 'Review changed after positioning')
            ctx.note(f'XTEST Review {label} through {path}')
            device.check(path[0])
            editor_input._perform(ctx, device, 'Ctrl', path, modified, window='Review')
        require(_target(ctx, rid, owner, masks, before=False) == target, 'Review changed during the gesture')
    except BaseException:
        ctx._input_poisoned = True
        raise
    ctx.note(f'XTEST Review {label} verified focus, key state, 12 motions and button-up before neutral input')
    return target
