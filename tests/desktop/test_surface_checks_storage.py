"""Offline contracts only. No mounts, helper processes, real storage pressure or desktop input."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tests.desktop.test_surface_in_turn import Context
import suite_plan
from tools.lab.map_suite import proof
from tools.lab.surface_driver import run
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import checks_storage as storage, shell_checks as checks
from tools.lab.surface_driver.fixtures.base import Fixture
from tools.lab.surface_driver.recipes import events, in_turn, tray


MOUNT = '77 20 0:87 / /putgd-quota rw,relatime - tmpfs tmpfs rw,size=16384k'


def check(lines, blocks=4096, free=4096):
    fs = NS(f_blocks=blocks, f_bavail=free, f_frsize=4096)
    storage.check_mount(lines, '0:87', fs, storage.ROOT, storage.SIZE, storage.MISSING)


def error(required):
    details = dict(requiredBytes=required, availableBytes=0, freeBytes=storage.SIZE - 4096, reserveBytes=storage.RESERVE)
    recording = required == storage.MINIMUM
    if recording:
        details.update(reservedBytes=0, shortfallBytes=storage.RESERVE + required - details['freeBytes'])
    message = 'Not enough free disk space' + (' to record.' if recording else '.')
    return dict(message=message, code='disk_space_insufficient', details=details)


def exercise(case, tmp_path, name, red, problem=None):
    recipe, = run.discover(name)
    ctx = Context(tmp_path / 'check', red, recipe.interactions)
    ctx.recipe = recipe
    ctx.host, ctx.placement, ctx.destination, ctx.desktop = 'container', 'native', 'local', 'kubuntu-kde-wayland'
    ctx.target = NS(root='/r', shell_reservation=(name, ctx.desktop, red, '/r'))
    ctx.evidence.redactor.safe = lambda value: value
    data = dict(small=False, notices=[], latched=False, cancelled=False)
    text = 'made up text'
    data['selection'] = text
    source = Fixture(synthetic=True, text=text, reselect=lambda: data.update(selection=text))
    quota = Fixture(constrain=lambda: data.update(small=True))
    ctx.fixture = lambda key: source if key == 'events.clipboard' else quota
    ctx.clipboard_text = lambda: data['selection']
    ctx.notifications = lambda: data['notices']

    def wait(predicate, what, **options):
        seen = predicate()
        ctx.expect(bool(seen), what)
        return seen

    def ask(method, params):
        if method == 'recording.prepare':
            if data['small'] and problem != 'accepted':
                return dict(returncode=1, stdout=json.dumps(dict(ok=False, error=error(storage.MINIMUM))))
            return dict(returncode=0, stdout=json.dumps(dict(recordingId='one')))
        if data['small']:
            data.update(latched=problem != 'no latch')
            data['notices'].append(dict(id=1, at=10, summary='Finished with errors',
                                        body='different' if problem == 'wrong toast' else error(len(text))['message']))
        return dict(returncode=0, stdout=json.dumps(dict(operationId='one')))

    def call(method, params):
        if method == 'operation.inspect':
            if data['small']:
                return dict(action='clipboard', id='one', state='failed', items=[{}] if problem == 'item' else [],
                            error=error(len(text)))
            data.update(selection='the saved file')
            item = dict(uploadStatus='local_only', local=dict(status='saved'), artifact=dict(bytes=len(text)))
            return dict(action='clipboard', id='one', state='completed', items=[item])
        if method == 'recording.cancel':
            data.update(cancelled=True)
        return {}

    def menu(ctx, label, wanted, assertion, frame):
        case.assertEqual(label, 'Action failed')
        ctx.frame(frame)
        ctx.expect(data['latched'] is wanted, assertion)

    def banner(ctx, notice, by_body):
        case.assertTrue(by_body and notice['id'] == 1)
        ctx.expect(problem != 'undrawn', 'the shell drew the banner')

    def activity(ctx):
        return 'failed' if data['notices'] and problem != 'no badge' else 'idle'

    ctx.cli, ctx.wait, ctx.call = ask, wait, call
    with patch.object(events, '_show_window'), patch.object(tray, '_begin'), patch.object(tray, '_in_menu', menu), \
            patch.object(tray, '_drawn_notice', banner), patch.object(tray, '_activity', activity):
        if red:
            with case.assertRaisesRegex(RecipeFailed, 'broken in turn') as failure:
                recipe.function(ctx)
            case.assertTrue(failure.exception.every_break)
            if name == checks.RECORD:
                case.assertTrue(data['cancelled'])
        else:
            recipe.function(ctx)
    case.assertTrue(data['small'])
    return proof.read(ctx.out)


class Storage(unittest.TestCase):
    def test_standalone_only(self):
        for name, action in ((checks.IMPORT, 'event.disk-full-import'), (checks.RECORD, 'event.disk-full-record'),
                             (checks.ESTIMATE, 'review.upload-limit-estimate')):
            recipe, = run.discover(name)
            self.assertEqual((recipe.interactions, recipe.red), ((action,), in_turn.red))
            self.assertEqual((recipe.needs, recipe.destinations), (checks.NEEDS[name], ('local',)))
            desktop = 'kubuntu-kde-wayland'
            self.assertEqual(suite_plan.classify(recipe, desktop)[0], 'unsafe')
            self.assertEqual(suite_plan.suite.choose(name, desktop, package='deb'), [recipe])
            self.assertIsNone(suite_plan.suite.parked(name, desktop, 'container', 'deb'))
            job = NS(recipes=name, profiles=None)
            with self.assertRaises(RecipeBlocked):
                checks.reserve(job, None, [recipe, recipe])
            ctx = NS(target=NS(shell_baseline=recipe), recipe=recipe)
            with patch.object(checks, '_private', return_value=[]):
                self.assertEqual(checks.claim(ctx, name), [])
                with self.assertRaises(RecipeBlocked):
                    checks.claim(ctx, name)

    def test_only_the_named_wayland_deb_reaches_desktop_verification(self):
        target = NS(_lock=None, physical=NS(endpoint='local'))
        run_info = NS(desktop='kubuntu-kde-wayland', package='deb', red=False)
        for name in checks.STORAGE:
            recipe, = run.discover(name)
            settings = dict(recipes=name, profile=run_info.desktop, red=False)
            with (patch.dict(os.environ, {'XDG_SESSION_TYPE': 'wayland'}, clear=True),
                  patch.object(checks, 'checks_job', return_value=settings),
                  patch.object(checks, '_desktop', side_effect=RecipeBlocked('desktop reached')) as desktop):
                for obj, change in ((settings, dict(privateSource=True)), (settings, dict(recipes=name + ',other')),
                                    (vars(run_info), dict(desktop='kubuntu-kde-x11')), (vars(run_info), dict(package='appimage')),
                                    (os.environ, dict(HTTPS_PROXY='unexpected')), (os.environ, dict(XDG_SESSION_TYPE='x11'))):
                    with patch.dict(obj, change), self.assertRaises(RecipeBlocked):
                        checks._job(run_info, target, recipe)
                desktop.assert_not_called()
                with self.assertRaisesRegex(RecipeBlocked, 'desktop reached'):
                    checks._job(run_info, target, recipe)

    def test_no_fallback_for_a_missing_volume_or_wrong_job(self):
        for name in checks.STORAGE:
            scope = Mock(ctx=NS(recipe=NS(name=name), host='container'))
            create = storage.media if name == checks.ESTIMATE else storage.quota
            with patch.object(checks, 'claim', return_value=[]), patch.object(
                    storage, 'private_directory', side_effect=RecipeBlocked('missing')) as directory:
                with self.assertRaisesRegex(RecipeBlocked, 'missing'):
                    create(scope)
                scope.ctx.host = 'other'
                with self.assertRaises(RecipeBlocked):
                    create(scope)
                directory.assert_called_once()
                scope.restart.assert_not_called()

    def test_only_fresh_separate_tiny_tmpfs(self):
        check([MOUNT])
        for lines in ([], [MOUNT, MOUNT], [MOUNT.replace('0:87', '0:86')], [MOUNT.replace(' / ', ' /other ')],
                      [MOUNT.replace('/putgd-quota', '/dev/shm')], [MOUNT.replace('rw,', 'ro,')],
                      [MOUNT.replace('- tmpfs', '- overlay')], [MOUNT.replace(' - ', ' shared:7 - ')],
                      [MOUNT, MOUNT.replace('/putgd-quota', '/elsewhere')],
                      [MOUNT, MOUNT.replace('0:87', '0:42').replace('/putgd-quota', '/putgd-quota/sub')]):
            with self.assertRaises(RecipeBlocked):
                check(lines)
        for blocks, free in ((4097, 4097), (4096, 4095), (4095, 4095), (0, 0)):
            with self.assertRaises(RecipeBlocked):
                check([MOUNT], blocks, free)

    def test_the_resident_must_acknowledge_the_switch(self):
        before = dict(totalBytes=2 << 30, availableBytes=512 << 20)
        after = dict(totalBytes=storage.SIZE, availableBytes=0, freeBytes=storage.SIZE - 4096,
                     reserveBytes=storage.RESERVE, reservedBytes=0)
        data = storage.ROOT / 'data'
        for location, disk, wanted in ((data, after, True), (storage.MEDIA, after, False),
                                      (data, before, False), (data, dict(after, availableBytes=1), False)):
            ctx = Mock(host='container', recipe=NS(name=checks.RECORD))
            ctx.call.side_effect = [dict(effectiveLimits=dict(disk=before)), dict(locations=dict(data=dict(path=str(location / 'putgd')))),
                                    dict(effectiveLimits=dict(disk=disk))]
            scope = Mock(ctx=ctx)
            with patch.object(checks, 'claim', return_value=[]), patch.object(storage, 'verify_resident'), \
                    patch.object(storage, 'private_directory', return_value=data):
                fixture = storage.quota(scope)
                scope.restart.assert_not_called()
                if wanted:
                    fixture.constrain()
                else:
                    with self.assertRaises(RecipeBlocked):
                        fixture.constrain()
                scope.restart.assert_called_once_with({'XDG_DATA_HOME': str(data)})

    def test_unrelated_or_inconsistent_refusals(self):
        for required in (23, storage.MINIMUM):
            correct = error(required)
            self.assertTrue(events._no_space(correct, required))
            for changes in (dict(freeBytes=-1), dict(freeBytes=storage.SIZE + 1), dict(reserveBytes=0),
                            dict(requiredBytes=required + 1), dict(availableBytes=1)):
                self.assertFalse(events._no_space(dict(correct, details={**correct['details'], **changes}), required))
            self.assertFalse(events._no_space(dict(correct, code='recording_io'), required))
        correct['details']['shortfallBytes'] += 1
        self.assertFalse(events._no_space(correct, storage.MINIMUM))

    def test_each_observation_has_its_own_deliberate_miss(self):
        for name, shows in ((checks.IMPORT, {events.IMPORT, events.NOTICE, events.LATCH}), (checks.RECORD, {events.RECORD})):
            for red in (False, True):
                with self.subTest(name=name, red=red), tempfile.TemporaryDirectory() as folder:
                    result = exercise(self, Path(folder), name, red)
                    rows = result['missed' if red else 'shown']
                    self.assertEqual({row['shown_by'] for row in rows}, shows)
                    if not red:
                        self.assertTrue(all('file' in row for row in rows))

    def test_partial_results_never_pass(self):
        for name, problem, reason in (
                (checks.IMPORT, 'item', events.IMPORT), (checks.IMPORT, 'wrong toast', events.NOTICE),
                (checks.IMPORT, 'undrawn', 'the shell drew the banner'), (checks.IMPORT, 'no latch', events.LATCH),
                (checks.IMPORT, 'no badge', 'the tray signals this failure'), (checks.RECORD, 'accepted', events.RECORD)):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(RecipeFailed, reason):
                exercise(self, Path(folder), name, False, problem)
