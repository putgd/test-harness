"""Offline contracts. No desktop, real signals, credentials, or service connections."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, mock_open, patch

import pytest

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.map_suite import proof
from tools.lab.surface_driver import probe, run
from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.context import DriverContext, parse_notifications
from tools.lab.surface_driver.fixtures import checks_burst as burst, shell_checks as checks
from tools.lab.surface_driver.recipes import tray
from tools.lab.surface_driver.receipts import Evidence


def test_named_only():
    r, = run.discover(checks.BURST)
    desktop = 'kubuntu-kde-wayland'
    assert (r.interactions, r.needs, r.destinations) == (('notification.in-flight-limit',), (), ('local',))
    assert r.red == tray._server_answers and r.desktop_drawn and r.timeout == 300
    assert suite_plan.classify(r, desktop)[0] == 'unsafe'
    assert r.name not in suite_plan._pool(desktop)
    assert suite_plan.suite.parked(r.name, desktop, 'physical')
    assert not suite_plan.suite.parked(r.name, desktop, 'container')
    compile(tray.POD_BURST, 'pod', 'exec')
    assert 'kill(' not in tray.POD_BURST and 'signal' not in tray.POD_BURST


def test_destination_is_the_same_owned_listener_and_profile():
    base = 'http://127.0.0.1:1234'
    token = '123456' + 'abcdef'
    settings = dict(endpoint=base, bucket='surface-fixture', publicUrlBase=base + '/surface-fixture',
                    objectPrefix='campaign-' + token + '/')
    profile = dict(id='surface-' + token, settings=settings, provider='s3',
                   credentials=dict(mode='keychain', reference='synthetic-reference'))
    server = NS(private=True, isolated=True, loopback=True, address='127.0.0.1', port=1234, endpoint=base,
                keyring=NS(private=True, reference='synthetic-reference'), profile_id=profile['id'], profile=profile,
                config_path='/owned/config/putgd/config.json')
    ctx = NS(_fixture_manager=NS(scope=NS(token=token)), target=NS(root='/owned'), fixture=lambda name: server,
             call=lambda method: dict(metadata=dict(path=server.config_path), document=dict(profiles=[profile])))
    with patch.object(checks, '_private', return_value=[profile]) as private:
        burst.destination(ctx, server)
        for obj, change in ((settings, dict(endpoint='https://example.invalid')), (profile, dict(provider='other')),
                            (vars(server), dict(loopback=False)), (vars(server.keyring), dict(reference='other'))):
            with patch.dict(obj, change), pytest.raises(RecipeBlocked):
                burst.destination(ctx, server)
        private.return_value = [profile, profile]
        with pytest.raises(RecipeBlocked):
            burst.destination(ctx, server)


def test_wrong_process_or_namespace_is_never_eligible():
    env = b'XDG_RUNTIME_DIR=/run/user/1000\0XDG_SESSION_TYPE=wayland\0DBUS_SESSION_BUS_ADDRESS=' + burst.BUS.encode()
    with patch.object(Path, 'read_bytes', return_value=env), patch.object(os, 'getuid', return_value=1000), \
            patch.object(Path, 'stat', return_value=NS(st_uid=1000)), patch.object(Path, 'samefile', return_value=True) as same, \
            patch.object(Path, 'readlink', return_value=Path('/usr/bin/plasmashell')) as exe, \
            patch.object(Path, 'read_text', return_value='1 (plasmashell) S ' + '0 ' * 18 + '123') as state:
        proc = Path('/proc/123')
        assert burst._verify(proc) == '123'
        with patch.object(state, 'return_value', '1 (plasmashell) T ' + '0 ' * 18 + '123'), pytest.raises(RecipeBlocked):
            burst._verify(proc)
        with patch.object(exe, 'return_value', Path('/usr/bin/kwin_wayland')), pytest.raises(RecipeBlocked):
            burst._verify(proc)
        same.side_effect = [True, False]
        with pytest.raises(RecipeBlocked):
            burst._verify(proc)


def test_owner_changed_after_opening_pidfd():
    scope = NS(ctx=NS(recipe=NS(name=checks.BURST), red=False, profile=dict(notification_server='plasmashell'),
                      _notification_server=':1.2'))
    with patch.multiple(burst, destination=Mock(), _connect=Mock(), _verify=Mock(return_value='123'),
                        _owner=Mock(side_effect=[(':1.2', 17), (':1.3', 17)])), \
            patch.object(burst, '_paused') as pause, patch.object(os, 'pidfd_open', return_value=99), \
            patch.object(os, 'close') as close, pytest.raises(RecipeBlocked), burst.pinned(scope, None, True):
        pytest.fail('a replacement owner was accepted')
    pause.assert_not_called()
    close.assert_called_once_with(99)


@pytest.mark.parametrize('reply,code', [(b'R', 0), (b'', 1), (None, 1)])
def test_watchdog_releases_one_pidfd_on_request_eof_or_timeout(reply, code):
    with patch('sys.argv', ['pause', '99']), patch.object(os, 'read', side_effect=[b'S', reply]), \
            patch('select.select', return_value=([0] if reply is not None else [], [], [])) as wait, \
            patch.object(signal, 'pidfd_send_signal') as send, pytest.raises(SystemExit) as error:
        exec(burst.PAUSE, {})
    assert error.value.code == code
    wait.assert_called_once_with([0], [], [], 8)
    assert send.call_args_list == [call(99, signal.SIGSTOP), call(99, signal.SIGCONT)]


@pytest.mark.parametrize('emergency', [False, True])
def test_deadline_still_releases_and_checks_resume(emergency):
    child = Mock(returncode=int(emergency))
    with patch.object(burst.subprocess, 'Popen', return_value=child) as launch, patch.object(os, 'write'), \
            patch.object(signal, 'pidfd_send_signal') as send, patch.object(checks, '_wait_state') as state, \
            pytest.raises(RecipeFailed, match='emergency' if emergency else 'deadline'), \
            burst._paused(NS(review=Mock()), 99, 'proc', '123'):
        raise Stopped('deadline')
    assert launch.call_args.kwargs['pass_fds'] == (99,)
    child.communicate.assert_called_once_with(b'R', timeout=2)
    assert state.call_args_list == [call('proc', '123', True), call('proc', '123', False)]
    assert send.call_args_list == ([call(99, signal.SIGCONT)] if emergency else [])


@pytest.mark.parametrize('host,name,enabled', [
    ('container', checks.BURST, True), ('container', checks.NOTICES, False),
    ('container', None, False), ('boat', checks.BURST, False)])
def test_error_monitor_only_for_reserved_pod(host, name, enabled):
    target = NS(root='/owned', shell_reservation=(name, 'kubuntu-kde-wayland', False, '/owned') if name else None)
    shell = Mock(side_effect=[dict(returncode=0, stdout="(':1.2',)"), dict(returncode=0, stdout='17')])
    ctx = NS(host=host, desktop='kubuntu-kde-wayland', red=False, target=target, profile={},
             shell=shell, _channel_identity=lambda: None, wait=Mock())
    DriverContext.start_notifications(ctx)
    assert '"burst_errors": ' + json.dumps(enabled) in shell.call_args.args[0]


def test_private_error_is_never_an_id_or_raw_text():
    keeper = probe.NotificationFilter(':1.2', lambda sender: sender == ':1.4')
    def call_block(sender, serial):
        return (f'method call time=1.0 sender={sender} -> destination=:1.2 serial={serial} '
                'interface=org.freedesktop.Notifications; member=Notify\n'
                '   string "put.gd"\n   uint32 0\n   string "icon"\n   string "Finished with errors"\n   string "Body"\n')
    def error(owner=':1.2', dest=':1.4', serial=5):
        return (f'error time=1.1 sender={owner} -> destination={dest} error_name=private.name reply_serial={serial}\n'
                '   string "private diagnostic"\n   uint32 99\n')
    assert not keeper.filtered(call_block(':1.8', 5))
    calls = keeper.filtered(call_block(':1.4', 5)) + keeper.filtered(call_block(':1.4', 6))
    assert not keeper.filtered(error())
    for unrelated in (error(owner=':1.3'), error(dest=':1.8'), error(serial=7)):
        assert not keeper.filtered(unrelated, burst_errors=True)
    marker = keeper.filtered(error(), burst_errors=True)
    assert marker == 'notify-error :1.4 5\n'
    assert not keeper.filtered(error(), burst_errors=True)
    reply = 'method return time=1.2 sender=:1.2 -> destination=:1.4 serial=9 reply_serial=6\n   uint32 42\n'
    assert not keeper.filtered(reply.replace('reply_serial=6', 'reply_serial=5'), burst_errors=True)
    first, second = parse_notifications(calls + marker + keeper.filtered(reply, burst_errors=True))
    assert first['server_error'] and first['id'] is first['server'] is None
    assert (second['id'], second['server']) == (42, ':1.2') and 'server_error' not in second


def test_only_final_poll_is_counted_even_if_diagnostics_fail():
    ctx = Context()
    ctx.note = Mock()
    def wait(poll, what, timeout):
        assert timeout == 10
        assert not poll() and not poll()
        ctx.expect(False, what)
    ctx.wait = wait
    sent = Mock(side_effect=[[], [dict(id=None, server=None, body='private')]])
    with patch.object(tray.in_turn, 'found', side_effect=OSError) as save, pytest.raises(RecipeFailed, match='burst'):
        tray._wait_for_answers(ctx, sent, ':1.2', 8, 'burst')
    assert sent.call_count == 2 and save.call_count == 1
    assert save.call_args.kwargs['without_reply'] == 1
    ctx.wait = Mock(side_effect=Stopped('deadline'))
    with patch.object(tray.in_turn, 'found') as save, pytest.raises(Stopped):
        tray._wait_for_answers(ctx, sent, ':1.2', 8, 'burst')
    save.assert_not_called()


def _check_submissions(code, folder, red):
    # Exercise the actual fixture and CLI payloads without a resident or desktop.
    limits = tray._patch.call_args.args[1]['limits']
    assert limits == dict(pendingOperations=64, concurrentUploads=8, maxFileBytes=15)
    subprocess.run(['sh', '-c', tray._shell.call_args.args[1]], check=True)
    with patch('subprocess.Popen') as launch, patch('time.sleep') as sleep, patch('glob.glob', return_value=[]):
        launch.return_value.poll.return_value = 0
        exec(code, {'open': mock_open(read_data='17 (plasmashell) T'), 'print': Mock()})
    assert sleep.call_args_list == ([call(.3)] * 12 if red else []) + [call(4)]
    writes = launch.return_value.stdin.write.call_args_list
    assert launch.call_count == len(writes) == 12
    skipped = set()
    for i, write in enumerate(writes, 1):
        params = json.loads(write.args[0])
        assert params['profileId'] == 'p'
        original, extra = map(Path, params['paths'])
        assert original == folder / ('refused-%02d.txt' % i)
        assert original.read_bytes() == (original.name + '\n').encode()
        assert extra.parent == folder and original.stat().st_size == limits['maxFileBytes'] < extra.stat().st_size
        skipped.add(extra.name)
    assert len(skipped) == 12


@pytest.mark.parametrize('fault,expected', [
    ('normal', None), ('red', 'at most eight'), ('red-short', 'all twelve notices'),
    ('seven', 'at most eight'), ('nine', 'at most eight'), ('answered', 'during the pause'),
    ('slow', '1.3 seconds'), ('missing', '1.3 seconds'), ('refused', 'accept all twelve'),
    ('empty', 'listener'), ('wrong-owner', 'answers the burst'), ('no-recovery', 'next notice'),
    ('partial', 'answers the burst'), ('late', 'answers the burst'), ('red-error', 'answers the burst'),
    ('duplicates', 'answers the burst'), ('short-write', 'listener'),
    ('recovery-error', 'answers the next notice')])
def test_proof_and_cleanup(tmp_path, fault, expected):
    ctx = Context()
    ctx.recipe, = run.discover(checks.BURST)
    ctx.red, ctx.broken = fault.startswith('red'), False
    ctx.target, ctx.out, ctx.evidence = NS(root='/owned', socket='/owned/socket'), tmp_path, Evidence(tmp_path)
    ctx._fixture_manager = NS(scope=Mock())
    server = NS(control=Mock(), profile_id='p')
    ctx.fixture = lambda name: server
    def wait(predicate, what, timeout):
        assert timeout == (15 if 'is sent' in what else 10)
        ctx.expect(predicate(), what)
    ctx.wait = wait
    ctx.notifications = lambda: list(rows)
    def start():
        if ctx.red:
            ctx.recipe.red(ctx)
            ctx.broken = True
    ctx.break_here = start
    rows = []
    def notice(i, owner=':1.2'):
        body = 'private body' if fault == 'duplicates' else 'private body %d' % i
        return dict(summary='Finished with errors', id=i, server=owner, body=body)
    def upload(method, params):
        assert method == 'upload.files' and params['profileId'] == 'p'
        assert params['paths'] == [str(tmp_path / 'files/refused-01.txt')]
        if fault != 'no-recovery':
            rows.append(notice(9))
            if fault == 'recovery-error':
                rows[-1].update(id=None, server=None, server_error=True)
    ctx.call = upload
    count = {'red': 12, 'red-error': 12, 'red-short': 11, 'seven': 7, 'nine': 9}.get(fault, 8)
    @contextmanager
    def pinned(scope, fixture, still):
        assert fixture is server and still is not ctx.red
        rows.extend(notice(i) for i in range(1, count + 1))
        if still and fault != 'answered':
            for row in rows:
                row.update(id=None, server=None)
        yield ':1.2', 17
        rows[:] = [notice(i, ':1.3' if fault == 'wrong-owner' else ':1.2') for i in range(1, count + 1)]
        if fault == 'duplicates':
            for row in rows[1:]:
                row.update(id=None, server=None, server_error=True)
        if fault in ('partial', 'red-error'):
            rows[-1].update(id=None, server=None, server_error=True)
        if fault == 'partial':
            rows[-2].update(id=None, server=None)
        if fault == 'late':
            rows.append(notice(99))
    def execute(code, timeout):
        assert code.endswith(tray.POD_BURST) and 'server = 17' in code and timeout == 12
        if fault in ('normal', 'red'):
            _check_submissions(code, tmp_path / 'files', ctx.red)
        times = ['00.000'] * (10 if fault == 'missing' else 11) + ['01.301' if fault == 'slow' else '01.300']
        return dict(server='plasmashell', state='S' if ctx.red else 'T', taken=11 if fault == 'refused' else 12,
                    refused=[], unanswered=0, said=[dict(time='2026-12-25T01:02:' + t + 'Z',
                                                        fields=dict(title='Finished with errors')) for t in times])
    scope = NS(root=str(tmp_path), json=execute)
    received = {'empty': 0, 'short-write': 179}.get(fault, 180)
    with patch.multiple(tray, _begin=Mock(), _shell=Mock(), _patch=Mock(), _frame=Mock(), _uploads_are_taken=Mock(),
                        _received=Mock(side_effect=[0, received, 195])), \
            patch.multiple(burst, pinned=pinned, destination=Mock()):
        if expected:
            blocked = fault in ('red-short', 'answered', 'slow', 'missing', 'refused', 'empty', 'short-write')
            with pytest.raises(RecipeBlocked if blocked else RecipeFailed, match=expected):
                tray._notification_burst(ctx, scope)
        else:
            tray._notification_burst(ctx, scope)
            assert len(rows) == 9
    assert server.control.call_args_list == [call(failWrites=True), call()]
    text = (tmp_path / 'found.json').read_text()
    assert 'private body' not in text and ':1.' not in text
    counts = [row for row in json.loads(text) if 'matching returns' in row]
    if fault in ('normal', 'red', 'wrong-owner', 'partial', 'late', 'red-error', 'recovery-error'):
        first = counts[0]
        assert first['expected calls'] == count and first['calls seen'] == count + (fault == 'late')
        assert first['extra calls'] == int(fault == 'late')
        assert first['distinct bodies'] == first['calls seen']
        assert first['unexpected owner returns'] == (8 if fault == 'wrong-owner' else 0)
        assert first['server errors'] == int(fault in ('partial', 'red-error'))
        assert first['without reply'] == int(fault == 'partial')
        assert first['matching returns'] == {'wrong-owner': 0, 'partial': 6, 'late': 9, 'red-error': 11}.get(fault, count)
    if fault in ('normal', 'recovery-error'):
        assert len(counts) == 2 and counts[1]['expected calls'] == 9
        assert counts[1]['distinct bodies'] == 9
        assert counts[1]['matching returns'] == (9 if fault == 'normal' else 8)
        assert counts[1]['server errors'] == int(fault == 'recovery-error')
    result = proof.read(tmp_path)
    if fault == 'duplicates':
        first, = counts
        assert first['distinct bodies'] == first['matching returns'] == 1
        assert first['server errors'] == 7 and first['without reply'] == 0
    if fault in ('wrong-owner', 'partial', 'late', 'red-error', 'duplicates'):
        assert not result['shown'] and not result['missed']
    if fault in ('normal', 'red'):
        row, = result['missed' if ctx.red else 'shown']
        assert row['name'] == 'notification.in-flight-limit' and row['file'] == 'found.json'
    elif ctx.red:
        assert not result['missed']
