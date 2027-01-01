"""Admission and synthetic publication identity for named browser checks."""
import hashlib
import os
import re
from urllib.parse import unquote, urlsplit

from .checks_keyring import check_profile, guard_job, require

ABOUT = 'about_website.website_page'
RECIPES = frozenset({ABOUT, 'links.notification_open', 'links.history_link_field',
                     'links.history_open_link', 'links.shell_version_link'})


def guard(run, target, name):
    require(name in RECIPES and not getattr(run, 'guest', None) and not getattr(run, 'boat_id', None)
            and not getattr(run, 'profiles', None)
            and not getattr(run, '_live_admitted', False)
            and callable(getattr(target, '_verify_endpoints', None)),
            'the browser needs an exact local container job')
    guard_job(run, target, name)
    require(not any(re.search(r'(^|_)(PROXY|API_KEY|AUTHORIZATION|KUBECONFIG|AUTH_TOKEN)(_|$)', key.upper())
                    and key.upper() != 'NO_PROXY' and value for key, value in os.environ.items()),
            'the browser job must have no inherited proxy or account settings')
    target._verify_endpoints()


def prepare(ctx, name):
    """Repeat admission before any recipe fixtures, including when called outside main."""
    require(getattr(getattr(ctx, 'recipe', None), 'name', None) == name and not ctx.profile.get('guest')
            and getattr(ctx, 'target', None) is not None,
            'the selected browser recipe does not match its session')
    guard(ctx, ctx.target, name)
    check_profile(ctx)
    profile = ctx.fixture('app-profile')
    require(profile.private is True and profile.isolated is True and profile.root == ctx._fixture_manager.scope.root,
            'expected an isolated app profile')
    check_profile(ctx)


def origin(server):
    require(getattr(server, 'loopback', None) is True and getattr(server, 'isolated', None) is True
            and type(getattr(server, 'port', None)) is int
            and 1024 <= server.port <= 65535, 'expected the isolated loopback listener')
    return 'http://127.0.0.1:%d' % server.port


def publication(ctx):
    server = ctx.fixture('loopback-s3')
    base = origin(server)
    token = ctx._fixture_manager.scope.token[:12]
    settings = server.profile['settings']
    require(server.private is True and server.keyring.private is True
            and server.endpoint == settings['endpoint'] == base
            and server.profile_id == server.profile['id'] == 'surface-' + token
            and server.profile['provider'] == 's3'
            and server.profile['credentials'] == {'mode': 'keychain', 'reference': server.keyring.reference}
            and settings['bucket'] == 'surface-fixture' and settings['publicUrlBase'] == base + '/surface-fixture'
            and settings['objectPrefix'] == 'campaign-' + token + '/',
            'expected this job’s synthetic destination')
    current = ctx.call('settings.get')
    doc = current['document']
    profiles = doc.get('profiles')
    require(current['metadata']['path'] == server.config_path == ctx.target.root + '/config/putgd/config.json'
            and not doc.get('shorteners') and isinstance(profiles, list) and len(profiles) == 1
            and all(profiles[0].get(k) == server.profile[k] for k in ('id', 'provider', 'credentials'))
            and all(profiles[0]['settings'].get(k) == settings[k] for k in ('endpoint', 'bucket', 'publicUrlBase', 'objectPrefix')),
            'the resident must use only this job’s synthetic destination')
    return server


def digest(url):
    # The complete address stays out of command arguments and evidence.
    return hashlib.sha256(url.encode()).hexdigest()


def image(server, link, name):
    base = origin(server)
    prefix = base + '/surface-fixture/' + server.profile['settings']['objectPrefix']
    require(isinstance(link, str) and link.startswith(prefix) and link.isascii()
            and re.fullmatch(r'(?:[A-Za-z0-9._~/+-]|%20)+', link[len(prefix):])
            and isinstance(name, str) and name and name.endswith('.png'),
            'expected a plain synthetic PNG link on this listener')
    parts = unquote(urlsplit(link).path).split('/')[1:]
    require(parts[-1] == name and not set(parts) & {'', '.', '..'} and all(
        re.fullmatch(r'[A-Za-z0-9._~+ -]+', part) for part in parts), 'unexpected synthetic object name')
    return dict(kind='s3', name=name, preview=True, url_host='127.0.0.1', url_digest=digest(link),
                synthetic_image=True)


def _exposed(ctx, pid, logical, pixels, picture):
    """Read the desktop without activating anything. Higher stack numbers are in front."""
    rows = ctx._layout()
    active = [w for w in rows if w.get('focus') is True]
    ctx.expect(len(active) == 1 and active[0].get('pid') == pid and active[0].get('owned') is True
               and active[0].get('minimized') is False,
               'the private Firefox has desktop focus and is visible')
    viewer, = active
    require(viewer.get('id') and type(viewer.get('stack')) is int and
            sum(w.get('pid') == pid and w.get('minimized') is not True for w in rows) == 1,
            'the desktop must identify and rank one visible private Firefox window')
    x, y, width, height = viewer['rect']
    ctx.expect((x, y) == (0, 0) and (width, height) in (logical, pixels),
               'the private Firefox kiosk fills the captured display')
    # Layout coordinates can be logical (Wayland) or physical (X11). Compare
    # covers in the same space as the viewer, including non-focused popups.
    # HTML can put its heading anywhere. For a native PNG only its centred
    # rectangle needs to be clear of e.g. a banner near the edge.
    dx, dy = (320 * width / logical[0], 160 * height / logical[1]) if picture else (width / 2, height / 2)
    for other in rows:
        if other is viewer or other.get('minimized') is True:
            continue
        left, top, w, h = other['rect']
        if (left < width / 2 + dx and left + w > width / 2 - dx
                and top < height / 2 + dy and top + h > height / 2 - dy):
            require(type(other.get('stack')) is int, 'unknown stacking over the Firefox content')
            # X11 also lists Firefox's own inner windows, which have the place of the window they're in.
            ctx.expect(other['stack'] <= viewer['stack'], 'the Firefox content is uncovered')
    return viewer['id'], tuple(viewer['rect'])


def _labwc_kiosk(ctx, compositor):
    """Identify the private fullscreen window through labwc's toplevel protocols."""
    from ..browser import private_window

    rows = ctx._probe('compositor_windows', {'compositor': compositor})['windows']
    private = [w for w in rows if private_window(ctx, w)]
    require(len(private) == 1 and private[0].get('id'),
            'labwc must identify one private Firefox window')
    active = [w for w in rows if w.get('focus') is True]
    ctx.expect(active == private and private[0].get('minimized') is False and private[0].get('fullscreen') is True,
               'the private Firefox is the focused fullscreen window on labwc')
    return private[0]['id']


def browser_frame(ctx, pid, viewport, *, picture):
    """Keep and check one frame of the matched kiosk, bracketed by native observations."""
    from tools.lab import lab
    from .. import seen
    from ..catalog import image_modules

    require(type(pid) is int and pid > 1 and isinstance(viewport, list) and len(viewport) == 3
            and all(type(v) in (int, float) for v in viewport)
            and viewport[0] >= 640 and viewport[1] >= 320 and viewport[2] > 0,
            'expected the private Firefox process and a measured viewport')
    width, height, scale = viewport
    logical = width, height
    pixels = round(width * scale), round(height * scale)
    compositor = ctx.profile.get('compositor') or {}
    # labwc reports activation and fullscreen without geometry or stacking.
    # Only the PNG checks can independently prove the content is exposed
    # using the exact size and location of the picture's four quadrants.
    if compositor.get('kind') == 'toplevel-pixels':
        require(picture, 'checking an HTML link on labwc needs a desktop witness for the page pixels')
        observe = lambda: _labwc_kiosk(ctx, compositor)
    else:
        observe = lambda: _exposed(ctx, pid, logical, pixels, picture)
    before = observe()
    frame = ctx.frame('browser-content', window=None)
    ctx.expect(observe() == before, 'the same Firefox window stayed in front across the capture')
    Image, _, _ = image_modules()
    with Image.open(ctx.out / frame.path) as saved:
        ctx.expect(saved.size == pixels, 'the saved display matches the Firefox viewport')
        if not picture:
            return frame
        # Exclude the seams and edges where the display can interpolate colours.
        # Keep the old pixel minimum in each quadrant as well as the spatial match.
        shares = []
        for i, colour in enumerate(lab.FIXTURE_RGB):
            x = width / 2 - 320 + (i % 2) * 320
            y = height / 2 - 160 + (i // 2) * 160
            box = tuple(round(v * scale) for v in (x + 3, y + 3, x + 317, y + 157))
            area = saved.crop(box).convert('RGB')
            share = seen.alike(area, Image.new('RGB', area.size, colour))
            shares.append(share if round(share * area.width * area.height) >= 5000 else 0)
    ctx.note('Firefox picture quadrant matches: ' + ', '.join('%.2f%%' % (100 * s) for s in shares))
    ctx.expect(min(shares) >= seen.SHARE, 'the browser shows the uploaded picture')
    return frame
