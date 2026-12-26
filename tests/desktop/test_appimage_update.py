"""Offline contracts only. No release file in these tests is executable code."""
import hashlib
import http.client
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.lab.surface_driver import run, profiles
from tools.lab.surface_driver.fixtures import updates
from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import appimage_update as fx
from tools.lab.surface_driver.receipts import Evidence
from tools.lab.surface_driver.recipes import appimage_update as recipe
from tools.lab.surface_driver.redact import detected


def test_exact_private_trials_only():
    for name in ('appimage_update.zsync', 'appimage_update.whole'):
        trial, = run.discover(name)
        run.validate_recipes([trial])
        assert trial.interactions == ('settings.update-install', 'settings.update-restart')
        assert trial.destinations == ('local',)
        assert trial not in run.discover('*')
    for pattern in ('appimage_update.*', 'appimage_update.zsync,appimage_update.whole'):
        with pytest.raises(RecipeBlocked):
            run.discover(pattern)
    with pytest.raises(RecipeBlocked, match='bundleSha256'):
        recipe.zsync(SimpleNamespace(profile={}))


def test_pair_does_not_enable_ordinary_lifecycle_or_inherited_desktops():
    kubuntu = 'kubuntu-kde-wayland'
    profile = profiles.load_profile(kubuntu)
    assert profile['updates']['bundleSha256']
    with pytest.raises(RecipeBlocked, match='lifecycle') as error:
        updates.lifecycle(SimpleNamespace(ctx=SimpleNamespace(profile=profile)))
    assert error.value.issue == 682
    for desktop, base in profiles.CONTAINER_SHELL.items():
        if base == kubuntu:
            assert 'updates' not in profiles.load_profile(desktop)
            with pytest.raises(RecipeBlocked, match='private local'):
                fx.guard(SimpleNamespace(target=object(), desktop=desktop))


def test_wrong_target_blocked_before_setup():
    target = SimpleNamespace(placement='native', physical=None)
    for host, package, destination in [('guest', 'appimage', 'local'), ('container', 'deb', 'local'),
                                       ('container', 'appimage', 's3'), ('container', 'appimage', 'local')]:
        ctx = SimpleNamespace(host=host, placement='native', package=package, destination=destination,
                              target=target, desktop='kubuntu-kde-wayland', red=False)
        with pytest.raises(RecipeBlocked):
            fx.guard(ctx)


def build(n):
    base = '26.101.' + str(n)
    return dict(schemaVersion=1, baseVersion=base, version=base + '-nightly', packageVersion=base + '~nightly',
                gitCommit=str(n) * 40, gitTree='f' * 40, dirty=False, sourceProvenance='git', commitCount=n)


@pytest.fixture
def bundle(tmp_path):
    initial, target = build(1), build(2)
    source = tmp_path / ("putgd-%s-x86_64.AppImage" % initial['version'])
    source.write_bytes(b'baseline')
    tag = 'v' + target['version']
    folder = tmp_path / tag
    folder.mkdir()
    name = 'putgd-%s-x86_64.AppImage' % target['version']
    data = {name: b'0123456789', name + '.zsync': b'control'}
    sums = ''.join(hashlib.sha256(v).hexdigest() + '  ' + k + '\n' for k, v in data.items())
    data.update({'SHA256SUMS': sums.encode(), 'SHA256SUMS.minisig': b'inert test bytes'})
    assets = []
    for key, value in data.items():
        file = folder / key
        file.write_bytes(value)
        assets.append(dict(name=key, path=str(file), sha256=fx.digest(file)))
    current = dict(build=initial, path=str(source), sha256=fx.digest(source), tag='v' + initial['version'])
    new = dict(build=target, channel='nightly', tag=tag, version=target['version'], assets=assets)
    path = tmp_path / 'bundle.json'

    def stage(**overrides):
        path.write_text(json.dumps(dict(current=current, releases=[new])))
        options = dict(bundle=str(path), bundleSha256=fx.digest(path))
        return fx.stage({**options, **overrides}, build(1), source, tmp_path)
    return stage, current, new


@pytest.mark.parametrize('fault', ['pin', 'old', 'dirty', 'wrong-commit', 'tag', 'channel', 'missing', 'duplicate',
                                   'escape', 'symlink', 'control', 'signature', 'sums', 'order'])
def test_refuse_invalid_inputs(bundle, fault):
    stage, current, new = bundle
    assets = new['assets']
    if fault == 'old':
        current['sha256'] = '9' * 64
    elif fault == 'dirty':
        new['build']['dirty'] = True
    elif fault == 'wrong-commit':
        current['build']['gitCommit'] = 'b' * 40
    elif fault == 'tag':
        new['tag'] += '0'
    elif fault == 'channel':
        new['channel'] = 'stable'
    elif fault == 'missing':
        assets.pop()
    elif fault == 'duplicate':
        assets.append(assets[0])
    elif fault == 'escape':
        assets[0]['path'] = current['path']
    elif fault == 'symlink':
        path = Path(assets[2]['path'])
        real = path.rename(path.with_name('elsewhere'))
        path.symlink_to(real)
    elif fault in ('control', 'signature', 'sums'):
        item = assets[{'control': 1, 'signature': 3, 'sums': 2}[fault]]
        file = Path(item['path'])
        file.write_bytes(b'other')
        if fault == 'sums':
            item['sha256'] = fx.digest(file)
    elif fault == 'order':
        new.update(build=build(1), tag=current['tag'], version=current['build']['version'])
    with pytest.raises(RecipeBlocked):
        stage(**({'bundleSha256': '0' * 64} if fault == 'pin' else {}))


@pytest.mark.parametrize('whole', [False, True])
def test_owned_copy_and_loopback_ranges(bundle, whole):
    stage, current, _ = bundle
    image, files, feed, *_ = stage()
    assert not image.samefile(current['path']) and fx.digest(image) == current['sha256']
    mirror = fx.Mirror(files, feed, whole)
    stops = []
    mirror.start(SimpleNamespace(defer=lambda label, stop, **kw: stops.append(stop)))
    mirror.resume.set()
    url = '/mirror/' + feed['release']['tag'] + '/' + mirror.image.name

    def get(path, header=None, method='GET'):
        conn = http.client.HTTPConnection('127.0.0.1', mirror.server_port, timeout=5)
        try:
            conn.request(method, path, headers={'Range': header} if header else {})
            response = conn.getresponse()
            return response.status, response.read(), response.getheader('Content-Range')
        finally:
            conn.close()
    try:
        assert get('/nightly.json')[:2] == (200, json.dumps(feed).encode())
        for method in ('HEAD', 'POST', 'PUT', 'DELETE'):
            assert get('/nightly.json', method=method)[0] == 405
            assert mirror.ledger[-1] == ('other', False, 405)
        assert get('/stable.json')[0] == get('/../bundle.json')[0] == 404
        assert get(url + '?unexpected')[0] == 404
        for invalid in ('bytes=-2', 'bytes=0-10', 'bytes=1-3,3-4', 'bytes=2-1'):
            assert get(url, invalid)[0] == 416
        assert get(url) == (200, b'0123456789', None)
        one = get(url, 'bytes=3-5')
        status, body, _ = get(url, 'bytes=0-1,7-9')
        if whole:
            assert one == (200, b'0123456789', None)
            assert status == 200 and body == b'0123456789'
        else:
            assert one == (206, b'345', 'bytes 3-5/10')
            assert status == 206 and body == (
                b'--putgd-range\r\nContent-Range: bytes 0-1/10\r\n\r\n01\r\n'
                b'--putgd-range\r\nContent-Range: bytes 7-9/10\r\n\r\n789\r\n--putgd-range--\r\n')
    finally:
        stops.pop()()


@pytest.mark.parametrize('whole', [False, True])
def test_independent_transfer_and_signature_evidence(bundle, whole, tmp_path):
    stage, _, _ = bundle
    image, _, feed, old, new = stage()
    name = new['assets'][0]['name']
    previous = old['build']['version']
    result = dict(installed=True, switched=False, previousChannel='nightly', channel='nightly',
                  signature={'trustedComment': "put.gd %s nightly" % new['tag']}, previousVersion=previous,
                  version=new['version'], tag=new['tag'], image=str(image), sha256=new['assets'][0]['sha256'],
                  downloadedBytes=10 if whole else 3, reusedBytes=7, method='download' if whole else 'zsync',
                  source='mirror', zsync=dict(used=False, fallbackReason='range_refused') if whole else dict(used=True))
    events = [(key, False, 200) for key in ('nightly.json', 'SHA256SUMS', 'SHA256SUMS.minisig', name + '.zsync')]
    events.append((name, True, 200 if whole else 206))
    if whole:
        events.append((name, False, 200))

    def accepted(log=events, **changes):
        return recipe.downloaded({**result, **changes}, feed, previous, image, log, whole)

    assert accepted()
    assert not accepted(events + [('SHA256SUMS', False, 503)])
    assert not accepted(events + [('other', False, 405)])
    for i in range(len(events)):
        assert not accepted(events[:i] + events[i+1:])
    assert not accepted(signature={'trustedComment': 'put.gd v26.101.2 stable'})
    assert not accepted(image=str(image) + '.other')
    assert not accepted(sha256='f' * 64)
    assert not accepted(switched=True)
    assert not accepted(zsync=dict(used=False, fallbackReason='control_unlisted'))
    assert not accepted(downloadedBytes=5)
    assert not accepted(events + [('other', False, 200)])

    ctx = Context()
    ctx.out = tmp_path / 'evidence'
    ctx.evidence = Evidence(ctx.out)
    asset = feed['release']['assets']['appimage']
    ctx.evidence.redactor.remember(dict(result=dict(downloadUrl=asset['url']), install=dict(result=result)))
    comment = result['signature']['trustedComment']
    for text in (name, comment, 'downloadedBytes', 'download'):
        assert 'registered-secret' in detected(text, ctx.evidence.redactor.audit_literals)

    path = ctx.out / 'installed.json'
    before = dict(build=old['build'], sha256=old['sha256'])
    disk = dict(sha256=asset['sha256'])
    with pytest.raises(RecipeFailed):
        recipe.record_install(ctx, before, disk, dict(result, signature={}), feed, image, events, whole)
    assert not path.exists()
    recipe.record_install(ctx, before, disk, result, feed, image, events, whole)
    assert ctx.evidence.scan()['passed']
    assert json.loads(path.read_text()) == dict(
        before=before, disk=disk, channel='nightly', method='whole' if whole else 'zsync',
        receivedBytes=result['downloadedBytes'], reusedBytes=7, fallback='range_refused' if whole else None,
        trustedCommentSha256=hashlib.sha256(comment.encode()).hexdigest(),
        requests=[[hashlib.sha256(file.encode()).hexdigest(), partial, code] for file, partial, code in events])


@pytest.fixture
def restarting(tmp_path, monkeypatch):
    before = dict(pid=301, runtime=302, helpers=[303, 304], mount='/tmp/.mount_old', mountId='20', mode=0o700,
                  uid=1000, gid=1000, inode=[1, 2], sha256='a')
    ctx = Context()
    ctx.target = SimpleNamespace(socket='private')
    ctx.notes = []
    ctx.note = ctx.notes.append
    mounted = [('/tmp/.mount_new', '21', 'fuse.appimage')]
    monkeypatch.setattr(recipe, 'Path', lambda root, pid: tmp_path / pid)
    monkeypatch.setattr(fx, 'peer_pid', lambda _: 401)
    monkeypatch.setattr(fx, 'mounts', lambda: mounted)
    return ctx, before, mounted


def test_file_identity_and_old_runtime_must_change(restarting, tmp_path, monkeypatch):
    ctx, before, mounted = restarting
    disk = dict(before, inode=[1, 3], sha256='b')
    assert recipe.replaced(before, disk, 'b')
    for change in [dict(inode=[1, 2]), dict(mode=0o755), dict(uid=0), dict(gid=0), dict(sha256='c')]:
        assert not recipe.replaced(before, {**disk, **change}, 'b')
    last = {}
    assert recipe.changed(ctx, before, last) == (401, *mounted[0])
    for pid in (301, 302, 303, 304):
        proc = tmp_path / str(pid)
        proc.mkdir()
        assert not recipe.changed(ctx, before, last)  # unreadable state
        for state in (b'S', b'Z'):
            (proc / 'stat').write_bytes(b'1 (private ) name) ' + state + b' 1')
            assert not recipe.changed(ctx, before, last)
        (proc / 'stat').unlink()
        proc.rmdir()
    new, = mounted
    old = (before['mount'], before['mountId'], 'fuse')
    for bad in ([], [old], [new, old], [new, new], [(old[0], '21', 'fuse')],
                [(new[0], '20', 'fuse')], [(new[0], '21', 'tmpfs')]):
        mounted[:] = bad
        assert not recipe.changed(ctx, before, last)
    mounted[:] = [new]
    for pid in (301, 302, 303, 304):
        monkeypatch.setattr(fx, 'peer_pid', lambda _, pid=pid: pid)
        assert not recipe.changed(ctx, before, last) and last['peer'] == 'old'


def test_last_poll_survives_missing_old_mount(restarting, tmp_path, monkeypatch):
    ctx, before, mounted = restarting
    proc = tmp_path / '304'
    proc.mkdir()
    (proc / 'stat').write_bytes(b'304 (private ) name) Z 1')
    mounted[:] = [(mounted[0][0], before['mountId'], 'fuse')]

    def timeout(predicate, what, timeout):
        assert timeout == 45
        for _ in range(10):
            assert not predicate()
        mounted.clear()  # The post-failure mount table may already have changed.
        raise RecipeFailed('original failure')

    ctx.wait = timeout
    monkeypatch.setattr(recipe.subprocess, 'run', lambda *a, **kw: pytest.fail('old path is gone'))
    with pytest.raises(RecipeFailed, match='original failure'):
        recipe.wait_for_restart(ctx, before)
    note, = ctx.notes
    assert len(note) < 240 and 'private' not in note and '.mount_' not in note
    assert 'helpers=1 zombies=1' in note and 'oldPath=False oldId=True' in note and 'peer=unchecked' in note


def test_old_mount_diagnostics_are_bounded_and_secondary(restarting, monkeypatch):
    ctx, before, mounted = restarting
    mounted.append((before['mount'], before['mountId'], 'fuse'))

    def timeout(predicate, what, timeout):
        assert not predicate()
        raise RecipeFailed('original failure')

    def fuser(args, **options):
        assert args == ['fuser', '-vm', before['mount']] and options['timeout'] == 5
        assert options['stderr'] == recipe.subprocess.DEVNULL
        return SimpleNamespace(returncode=0, stdout=b'private123 42 ' * 1000)

    ctx.wait = timeout
    monkeypatch.setattr(recipe.subprocess, 'run', fuser)
    with pytest.raises(RecipeFailed, match='original failure'):
        recipe.wait_for_restart(ctx, before)
    assert 'mounts=2 oldPath=True' in ctx.notes[0]
    assert ctx.notes[1] == 'Old mount still listed, fuser status=0 holders=1000'

    def unavailable(*args, **kwargs):
        raise OSError('private')

    monkeypatch.setattr(recipe.subprocess, 'run', unavailable)
    with pytest.raises(RecipeFailed, match='original failure'):
        recipe.wait_for_restart(ctx, before)
    assert 'private' not in ' '.join(ctx.notes)


def test_socket_transition_and_wrong_owner(restarting, monkeypatch):
    ctx, before, mounted = restarting
    errors = iter([FileNotFoundError(), ConnectionRefusedError(), TimeoutError(), RecipeBlocked('wrong owner')])

    def unavailable(path):
        raise next(errors)

    monkeypatch.setattr(fx, 'peer_pid', unavailable)
    last = {}
    for cause in ('missing', 'disconnected', 'timeout'):
        assert not recipe.changed(ctx, before, last) and last['peer'] == cause
    with pytest.raises(RecipeBlocked):
        recipe.changed(ctx, before, last)
    assert last['peer'] == 'rejected'
    monkeypatch.setattr(fx, 'peer_pid', lambda _: 401)
    assert recipe.changed(ctx, before, last) == (401, *mounted[0])


@pytest.mark.parametrize('fault', ['pid', 'mount', 'mountId', 'kind', 'lingering'])
def test_restart_rejects_changed_candidate_or_late_old_helper(restarting, tmp_path, monkeypatch, fault):
    ctx, before, mounted = restarting
    ctx.recipe = recipe.TRIALS['appimage_update.whole']
    ctx.out = tmp_path / 'evidence'
    ctx.evidence = Evidence(ctx.out)
    ctx.wait = lambda predicate, what, timeout: predicate()
    image = tmp_path / 'applications' / 'image'
    image.parent.mkdir()
    image.touch()
    disk = dict(inode=[1, 3], sha256='b')
    mount, mid, kind = mounted[0]
    after = dict(pid=401, mount=mount, mountId=mid, kind=kind)
    if fault != 'lingering':
        after[fault] = 402 if fault == 'pid' else 'other'
    scans = iter([([302], [301], [304, 305]), ([], [], [306] if fault == 'lingering' else [])])
    monkeypatch.setattr(fx, 'processes', lambda *a: next(scans))
    monkeypatch.setattr(fx, 'image_state', lambda _: disk)
    monkeypatch.setattr(fx, 'witness', lambda *a: after)
    monkeypatch.setattr(recipe.settings, 'live_click', lambda *a: None)
    monkeypatch.setattr(recipe, '_status', lambda _: dict(install=dict(installed=dict(settled=True))))
    reason = 'old image remains' if fault == 'lingering' else 'same new mounted resident'
    with pytest.raises(RecipeFailed, match=reason):
        recipe.restart(ctx, image, {}, before, disk, {}, 'nightly', {})
    assert json.loads((ctx.out / 'pending.json').read_text())['helpers'] == [303, 304, 305]
    assert not (ctx.out / 'restart.json').exists()


OLD = '26.1225.11792-nightly'
NEW = '26.1225.11794-nightly'
OFFER = f'put.gd {NEW} is available. This is {OLD}. Checked 12/26/26'
MISREAD = OFFER.replace('nightly', 'nighily', 1)


def test_exact_offer_in_order():
    pattern = recipe.offer_pattern(NEW, OLD)
    assert recipe.label_matches(pattern, OFFER.replace('-', '‑'))
    assert recipe.label_matches(pattern, OFFER.replace('-', '-\n'))
    for wrong in (MISREAD, OFFER.replace(OLD, NEW), OFFER.replace(NEW, OLD),
                  OFFER.replace(NEW, '1' + NEW), OFFER.replace(OLD, OLD + '-other'),
                  OFFER.replace('11794', '11793'), OFFER.replace('-nightly', ''),
                  OFFER.replace('is available', 'is unavailable'), f'{OLD} is available. This is {NEW}.'):
        assert not recipe.label_matches(pattern, wrong)


def test_offer_requires_both_the_owned_label_and_its_saved_pixels(tmp_path, monkeypatch):
    from PIL import Image
    from tools.lab.surface_driver.recipes import tray

    box = dict(x=240, y=73, width=1440, height=880, pid=15)
    node = dict(rect=[685, 766, 550, 44], name=OFFER)
    frames, sizes = [], []

    def accessible(query):
        assert query['objectName'] == 'updateStatus' and query['pid'] == box['pid']
        assert all(query[k] for k in ('owned', 'visible', 'showing', 'enabled'))
        return [node]

    def check(value, what):
        assert value, what
        return value

    def frame(label, window):
        frames.append((label, window))
        Image.new('RGB', (1440, 880)).save(tmp_path / 'frame.png')
        return SimpleNamespace(path='frame.png')

    def read(ctx, page, layout):
        sizes.append(page.size)
        return [dict(text=next(answers))]

    monkeypatch.setattr(tray, '_ocr', read)
    ctx = SimpleNamespace(out=tmp_path, profile={'session': 'wayland'}, frame=frame,
                          accessible=accessible, geometry=lambda _: box, _dimensions=lambda _: (1920, 1080),
                          wait=lambda predicate, what: check(predicate(), what), expect=check)

    def observe():
        recipe.says(ctx, recipe.offer_pattern(NEW, OLD), 'Both releases', 'offered', 'updateStatus')

    answers = iter([OFFER])
    observe()
    assert frames == [('offered', 'settings')]
    assert sizes == [(590, 84)]
    frames.clear()
    sizes.clear()
    answers = iter([MISREAD, OFFER])
    observe()
    assert frames == [('offered', 'settings')]
    assert sizes == [(590, 84), (1180, 168)]
    answers = iter([MISREAD, OFFER.replace(OLD, NEW)])
    with pytest.raises(AssertionError, match='saved frame'):
        observe()
    node['name'] = OFFER.replace(NEW, OLD)
    with pytest.raises(AssertionError, match='visible Settings label'):
        observe()
