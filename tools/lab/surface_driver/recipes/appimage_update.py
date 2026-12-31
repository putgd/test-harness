"""Private, exact-name Settings checks. Each leg needs a fresh checks container."""
import hashlib
from pathlib import Path
import re
import subprocess

from tools.lab.map_suite.proof import proves
from ..api import Recipe, RecipeBlocked, RecipeFailed, Stopped, beside_the_failure
from ..fixtures import appimage_update as fixture
from ..receipts import write_json
from . import history, settings, settings_input
from .settings_updates import _status, _text

INSTALL = 'settings.update-install'
RESTART = 'settings.update-restart'


def matches_build(status, build, channel, image):
    info, install = status['build'], status['install']
    return (info['version'] == build['version'] and info['kind'] == info['channel'] == status['channel'] == channel
            and info['packageTarget'] == 'appimage' and info['supported'] is True
            and install['kind'] == 'update' and install['switch'] is None and install['image'] == str(image))


def downloaded(result, feed, previous, image, ledger, whole):
    release = feed['release']
    asset = release['assets']['appimage']
    name, channel = asset['name'], feed['channel']
    if not (result.get('installed') is True and result.get('switched') is False
            and result.get('channel') == result.get('previousChannel') == channel
            and result.get('signature') == {'trustedComment': f"put.gd {release['tag']} {channel}"}
            and result.get('version') == release['version'] and result.get('tag') == release['tag']
            and result.get('previousVersion') == previous and result.get('image') == str(image)
            and result.get('sha256') == asset['sha256']):
        return False
    required = [(channel + '.json', False, 200), ('SHA256SUMS', False, 200),
                ('SHA256SUMS.minisig', False, 200), (name + '.zsync', False, 200)]
    allowed = {file for file, _, _ in required} | {name}
    if any(row not in ledger for row in required) or any(
            file not in allowed or code not in (200, 206) for file, _, code in ledger):
        return False
    requests = [(part, code) for file, part, code in ledger if file == name]
    delta = result.get('zsync') or {}
    size = result.get('downloadedBytes')
    if type(size) is not int or type(result.get('reusedBytes')) is not int or not requests:
        return False
    if whole:
        return (result.get('method') == 'download' and result.get('source') == 'mirror'
                and delta.get('used') is False and delta.get('fallbackReason') == 'range_refused'
                and requests[0] == (True, 200) and (False, 200) in requests[1:] and size >= asset['size'])
    return (result.get('method') == 'zsync' and delta.get('used') is True
            and all(part and code == 206 for part, code in requests)
            and 0 < size * 2 < asset['size'] and result['reusedBytes'] > 0)


def record_install(ctx, before, disk, result, feed, image, ledger, whole):
    ctx.expect(downloaded(result, feed, before['build']['version'], image, ledger, whole),
               'The production installer verified the correct signed release and used the requested transfer path')
    # The offer URL registers its tag, filename and "download" as protected text.
    # The controller knows the five public filenames and the exact signed comment.
    def fingerprint(text):
        return hashlib.sha256(text.encode()).hexdigest()

    requests = [(fingerprint(name), partial, code) for name, partial, code in ledger]
    write_json(ctx.out / 'installed.json',
               dict(before=before, disk=disk, channel=result['channel'], requests=requests,
                    trustedCommentSha256=fingerprint(result['signature']['trustedComment']),
                    method='whole' if whole else 'zsync', receivedBytes=result['downloadedBytes'],
                    reusedBytes=result['reusedBytes'], fallback=result['zsync']['fallbackReason'] if whole else None),
               redactor=ctx.evidence.redactor)


def offer_pattern(wanted, current):
    return r'(?<![\w.])%s is available\. This is %s(?=\.(?: |$)|$)' % (re.escape(wanted), re.escape(current))


def at_bottom(ctx):
    settings_input.native_wheel(ctx, settings_input.live_geometry(ctx), -60)


def label_matches(pattern, words):
    # Qt uses a non-breaking hyphen in the running version. OCR can split
    # the suffix onto the next line. Keep every digit and suffix letter.
    words = ' '.join(words.split()).replace('‑', '-').replace('‐', '-')
    words = words.replace('- ', '-')
    return bool(re.search(pattern, words, re.I))


def readings(ctx, crop):
    """Read one complete label at a time. Never combine different OCR attempts."""
    from PIL import ImageOps
    from . import tray
    grey = crop.convert('L')
    if sum(grey.histogram()[:128]) > grey.width * grey.height / 2:
        grey = ImageOps.invert(grey)
    page = ImageOps.expand(ImageOps.autocontrast(grey), 20, 255)
    # tray._ocr already doubles the input. Try a single enlargement as
    # well as the twice-resampled history._drawn_words view.
    for factor in (1, 2):
        image = page if factor == 1 else page.resize((page.width * factor, page.height * factor))
        yield ' '.join(line['text'] for line in tray._ocr(ctx, image, 6))


def says(ctx, pattern, message, label, control='updateInstallStatus'):
    from PIL import Image

    def ready():
        box, node, _ = history._window_node(ctx, 'settings', {'objectName': control})
        if not history._is_whole(ctx, box, node):
            return None
        if any(label_matches(pattern, node.get(key) or '') for key in ('name', 'text')):
            return box, node['rect']

    # These Qt labels expose the sentence as their accessible name (#2862).
    # Check the pixels of the same control in the actual retained frame too.
    box, (x, y, w, h) = ctx.wait(ready, message + ' in the visible Settings label')
    frame = ctx.frame(label, window='settings')
    ctx.expect(frame is not None, message + ' has a retained Settings frame')
    scale = box.get('scale', 1)
    left, top = x - box['x'], y - box['y']
    bounds = tuple(round(v * scale) for v in (left, top, left + w, top + h))
    with Image.open(ctx.out / frame.path) as picture:
        crop = picture.crop(bounds)
    ctx.expect(any(label_matches(pattern, words) for words in readings(ctx, crop)), message + ' in the saved frame')


def replaced(before, disk, expected):
    return (disk['sha256'] == expected and disk['inode'] != before['inode']
            and all(before[k] == disk[k] for k in ('mode', 'uid', 'gid')))


def old_process(pid):
    # A zombie still owns its PID. Only a missing proc directory proves retirement.
    proc = Path('/proc', str(pid))
    try:
        proc.stat()
    except FileNotFoundError:
        return 'gone'
    except OSError:
        return 'unknown'
    try:
        # comm can contain spaces, parentheses or arbitrary bytes. Never report it.
        fields = (proc / 'stat').read_bytes().rpartition(b') ')[2].split()
        return 'zombie' if fields[:1] == [b'Z'] else 'present'
    except OSError:
        return 'unknown'


def changed(ctx, before, last):
    """Keep only fixed categories and counts from the last poll, even on early returns."""
    last.clear()
    helpers = [old_process(pid) for pid in before['helpers']]
    last.update(resident=old_process(before['pid']), runtime=old_process(before['runtime']),
                helpers=len(helpers) - helpers.count('gone'), zombies=helpers.count('zombie'),
                unknown=helpers.count('unknown'), peer='unchecked')
    mounts = fixture.mounts()
    last.update(mounts=len(mounts), oldPath=any(m[0] == before['mount'] for m in mounts),
                oldId=any(m[1] == before['mountId'] for m in mounts),
                fuse=sum(m[2].split('.')[0] == 'fuse' for m in mounts))
    if (last['resident'] != 'gone' or last['runtime'] != 'gone' or last['helpers']
            or len(mounts) != 1 or last['oldPath'] or last['oldId'] or last['fuse'] != 1):
        return False
    try:
        pid = fixture.peer_pid(ctx.target.socket)
    except FileNotFoundError:
        last['peer'] = 'missing'
    except ConnectionError:
        last['peer'] = 'disconnected'
    except TimeoutError:
        last['peer'] = 'timeout'
    except RecipeBlocked:
        last['peer'] = 'rejected'
        raise
    except OSError:
        last['peer'] = 'error'
        raise
    else:
        if pid not in (before['pid'], before['runtime'], *before['helpers']):
            return (pid, *mounts[0])
        last['peer'] = 'old'
    return False


def wait_for_restart(ctx, before):
    last = {}
    try:
        return ctx.wait(lambda: changed(ctx, before, last),
                        'The old runtime, resident and mount retire and a new resident answers', timeout=45)
    except Stopped:
        raise
    except (RecipeFailed, RecipeBlocked, OSError):
        ctx.note('Last restart poll ' + ' '.join(f'{key}={value}' for key, value in last.items()))
        with beside_the_failure(ctx, 'old mount users'):
            if any(m[0] == before['mount'] for m in fixture.mounts()):
                # Never copy fuser's user or command columns. Count only PID tokens.
                result = subprocess.run(['fuser', '-vm', before['mount']], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, timeout=5)
                count = sum(bool(re.fullmatch(rb'[1-9][0-9]{0,9}', word)) for word in result.stdout.split())
                ctx.note(f'Old mount still listed, fuser status={result.returncode} holders={count}')
        raise


def restart(ctx, image, env, before, installed, wanted, channel, document):
    runtimes, residents, helpers = fixture.processes(before['mount'], before['inode'])
    ctx.expect(runtimes == [before['runtime']] and residents == [before['pid']],
               'The original runtime and resident still own the old mount before Restart')
    before = dict(before, helpers=sorted(set(before['helpers']).union(helpers)))
    write_json(ctx.out / 'pending.json', before, redactor=ctx.evidence.redactor)
    with proves(ctx, RESTART, 'Restart retires the old runtime and mount and starts the exact installed release', 'restart.json'):
        settings.live_click(ctx, 'restartAfterUpdate')
        candidate = wait_for_restart(ctx, before)
        ctx.app_restarts()
        # The session socket listens before UpdateService settles the backup.
        ctx.wait(lambda: (_status(ctx)['install']['installed'] or {}).get('settled') is True,
                 'The restarted resident has processed the pending update', timeout=30)
        disk = fixture.image_state(image)
        ctx.expect(disk == installed and list(image.parent.iterdir()) == [image],
                   'Only the exact updated AppImage remains after first start')
        after = fixture.witness(ctx, image, env, disk, wanted)
        ctx.expect(candidate == (after['pid'], after['mount'], after['mountId'], after['kind']),
                   'The same new mounted resident answers after settlement')
        ctx.expect(not any(fixture.processes(before['mount'], before['inode'])),
                   'No runtime, resident or helper from the old image remains after settlement')
        write_json(ctx.out / 'restart.json', dict(before=before, after=after), redactor=ctx.evidence.redactor)
        status = _status(ctx)
        install = status['install']
        ctx.expect(matches_build(status, wanted, channel, image) and not install['restartRequired']
                   and not install['backup'] and install['installed']['settled'] is True
                   and install['installed']['backupRemoved'] is True
                   and install['installed']['sha256'] == disk['sha256']
                   and install['installed']['image'] == str(image) and install['installed']['version'] == wanted['version']
                   and install['installed']['previousVersion'] == before['build']['version']
                   and settings.persisted(ctx) == document, 'The new release settled the update and kept the private settings')
    settings.opened(ctx, 0, fixture='app-profile')
    at_bottom(ctx)
    with proves(ctx, RESTART, 'Settings names the previous and running versions', 'updated'):
        says(ctx, r'Updated from %s to %s(?=\.(?: |$)|$)' % (re.escape(before['build']['version']), re.escape(wanted['version'])),
             'Settings shows the exact completed upgrade', 'updated')


def run(ctx, whole):
    mirror, image, env, feed, before, wanted = fixture.prepare(ctx, whole)
    old = before['build']
    channel = feed['channel']
    release = feed['release']
    asset = release['assets']['appimage']
    write_json(ctx.out / 'baseline.json', dict(before=before, target=wanted, asset=asset['sha256'],
                                               bundle=ctx.profile['updates']['bundleSha256']), redactor=ctx.evidence.redactor)
    settings.opened(ctx, 0, fixture='app-profile')
    document = settings.persisted(ctx)
    settings.live_click(ctx, 'checkForUpdatesNow')
    ctx.wait(lambda: mirror.ledger and not _status(ctx)['checking'], 'The private update check finishes', timeout=60)
    status = _status(ctx)
    offer, install = status['result'], status['install']
    ctx.expect(matches_build(status, old, channel, image) and install['available'] and install['state'] == 'idle'
               and not install['restartRequired'] and not install['installed'] and not install['backup']
               and offer['updateAvailable'] and offer['tag'] == release['tag'] and offer['latest'] == wanted['version']
               and offer['asset'] == {key: asset[key] for key in ('name', 'size', 'sha256')}
               and offer['downloadUrl'] == asset['url'], 'The baseline offers exactly the pinned AppImage on its own channel')
    at_bottom(ctx)
    says(ctx, offer_pattern(wanted['version'], old['version']),
         'Settings names both releases', 'offered', 'updateStatus')
    copy = fixture.image_state(image)
    ctx.expect(_text(ctx, 'installUpdate') == 'Download and install' and fixture.peer_pid(ctx.target.socket) == before['pid']
               and all(before[k] == v for k, v in copy.items()) and image.stat().st_nlink == 1 and not mirror.checking.is_set(),
               'Download and install is offered on the unchanged private copy')
    with proves(ctx, INSTALL, 'Install shows live verification progress', 'installing'):
        settings.live_click(ctx, 'installUpdate')
        try:
            ctx.wait(mirror.checking.is_set, 'Install requested the release checksums', timeout=20)
            at_bottom(ctx)
            ctx.wait(lambda: ctx.accessible(dict(owned=True, visible=True, showing=True, pid=ctx.geometry('settings')['pid'],
                                                 objectName='updateInstallProgress')), 'The update progress bar is visible')
            says(ctx, r"Checking against the release['’]s SHA256SUMS", 'Settings shows the active verification step', 'installing')
            progress = _status(ctx)['install']
            ctx.expect(progress['running'] and progress['phase'] == 'verifying',
                       'The updater is still verifying the release while progress is drawn')
        finally:
            mirror.resume.set()
    with proves(ctx, INSTALL, 'The verified release replaces the running file and waits for restart', 'installed.json'):
        ctx.wait(lambda: not _status(ctx)['install']['running'], 'Installation finishes', timeout=900, interval=1)
        status = _status(ctx)
        install = status['install']
        ctx.expect(install['state'] == 'installed' and install['restartRequired']
                   and matches_build(status, old, channel, image), 'The old resident reports a successful install pending restart')
        result = install['result']
        disk = fixture.image_state(image)
        backup = image.with_name('.putgd-update-backup-' + old['version'] + '.AppImage')
        with mirror.lock:
            ledger = tuple(mirror.ledger)
        record_install(ctx, before, disk, result, feed, image, ledger, whole)
        ctx.expect(replaced(before, disk, asset['sha256']) and result['backup'] == install['backup'] == str(backup)
                   and fixture.image_state(backup)['sha256'] == before['sha256']
                   and fixture.peer_pid(ctx.target.socket) == before['pid'] and ctx.call('ui.snapshot')['build'] == old,
                   'The exact file replaced the baseline with its mode and owner intact and the old resident still running')
    at_bottom(ctx)
    with proves(ctx, INSTALL, 'Settings reports the installed version and asks for restart', 'installed'):
        how = 'from a full download' if whole else r'with a zsync update that downloaded .+?'
        says(ctx, r'Installed %s %s\. Restart put\.gd to use it' % (re.escape(wanted['version']), how),
             'Settings confirms installation and prompts for restart', 'installed')
    restart(ctx, image, env, before, disk, wanted, channel, document)


def zsync(ctx):
    run(ctx, False)


def whole(ctx):
    run(ctx, True)


# Deliberately outside REGISTRY. Wildcards, nightly scheduling and public claims stay unchanged.
TRIALS = {r.name: r for r in (Recipe((INSTALL, RESTART), fn, timeout=1200) for fn in (zsync, whole))}
