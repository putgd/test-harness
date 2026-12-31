"""The checks that click while put.gd still starts: what they say when put.gd forgets the click, waits with it, fails with it or had already
started; and that the keyring service they hold always goes on."""
import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import suite_plan
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.recipes import starting

ARRIVES, RIGHT = 'the file while put.gd starts is uploaded once it has started', 'the file while put.gd starts is what the server then has'


class Context:
    """put.gd with OPERATIONS: each upload's ID and its state and phase. Those that wait end as completed."""
    red = False

    def __init__(self, operations=()):
        self.operations, self.calls, self.notes, self.starting = {'before': ('completed', 'done'), **dict(operations)}, [], [], False

    def call(self, method, params=None):
        self.calls.append(method)
        if method == 'operation.recent':
            return {'operations': [{'id': name} for name in self.operations]}
        if method == 'operation.inspect':
            state, phase = self.operations[params['id']]
            return {'state': state, 'phase': phase}
        if method == 'operation.cancel':
            self.operations[params['id']] = 'cancelled', 'cancelled'
        if method == 'history.list':
            return {'records': [{'operationId': name, 'receipt': {'directUrl': 'http://127.0.0.1/' + name}} for name in self.operations]}
        return {}

    def settled(self, name):
        state, phase = self.operations[name]
        return {'state': 'completed' if phase == 'queued' else state}

    @contextlib.contextmanager
    def while_starting(self):
        self.starting = True
        try:
            yield
        finally:
            self.starting = False

    def frame(self, label):
        pass

    def note(self, text):
        self.notes.append(text)

    def wait(self, ready, what, **_):
        return ready()

    def expect(self, right, what):
        if not right:
            raise RecipeFailed('Expected: ' + what)

    def blocked(self, why, **_):
        raise RecipeBlocked(why)


class Clicked(unittest.TestCase):
    def run_it(self, becomes=None, red=False, same=lambda link: True):
        """Click; put.gd makes an upload of it that is then in the state and phase BECOMES, or forgets it."""
        self.ctx, self.found, self.clicks, self.missed = Context(), [], [], []
        self.start = SimpleNamespace(clicked=mock.Mock(), let_go=mock.Mock())

        def click():
            self.clicks.append('new%d' % len(self.clicks))
            if becomes:
                self.ctx.operations[self.clicks[-1]] = becomes

        def look(ctx, breaks, seen, repair=None, *, shows):
            if red:
                breaks()
                with self.assertRaisesRegex(RecipeFailed, shows):
                    seen()
                self.missed.append(shows)
                return repair() or seen() if repair else None
            seen()
        altered = []
        with mock.patch.object(starting.in_turn, 'look', look), mock.patch.object(starting.in_turn, 'found', lambda ctx, **what: self.found.append(what)), \
                mock.patch.object(starting.history, '_settle', lambda ctx, name: ctx.settled(name)), \
                mock.patch.object(starting.time, 'monotonic', mock.Mock(side_effect=range(100))), mock.patch.object(starting.time, 'sleep'):
            starting._then_uploaded(self.ctx, self.start, click, lambda link: not altered and same(link), altered.append, 'the file')
        return altered

    def test_an_upload_that_waits_and_then_arrives_passes(self):
        links = []
        self.run_it(('acquiring', 'queued'), same=lambda link: links.append(link) or True)
        self.assertEqual(links, ['http://127.0.0.1/new0'])
        self.start.clicked.assert_called_once_with()
        self.start.let_go.assert_called_once_with(True)
        self.assertTrue(self.found[0]['and_waited'])

    def test_a_forgotten_click_fails(self):
        with self.assertRaisesRegex(RecipeFailed, ARRIVES):
            self.run_it()
        self.start.let_go.assert_called_once_with(False)
        self.assertFalse(self.found[0]['taken_while_put_gd_started'])

    def test_an_upload_that_fails_at_once_is_a_failure_of_put_gd(self):
        with self.assertRaisesRegex(RecipeFailed, ARRIVES):
            self.run_it(('failed', 'failed'))
        self.assertLess(self.ctx.calls.count('operation.inspect'), 3)       # it doesn't wait for a failed upload
        self.start.let_go.assert_called_once_with(False)

    def test_an_upload_that_does_not_wait_proves_nothing(self):
        for becomes in ('uploading', 'uploading'), ('completed', 'completed'):
            with self.subTest(becomes), self.assertRaisesRegex(RecipeBlocked, 'not starting any more'):
                self.run_it(becomes)

    def test_other_bytes_fail(self):
        with self.assertRaisesRegex(RecipeFailed, RIGHT):
            self.run_it(('acquiring', 'queued'), same=lambda link: False)

    def test_a_red_run_misses_the_cancelled_upload_and_the_altered_one(self):
        self.assertEqual(self.run_it(('acquiring', 'queued'), red=True), ['http://127.0.0.1/new1'])
        self.assertEqual((self.missed, self.clicks), ([ARRIVES, RIGHT], ['new0', 'new1']))

    def test_a_red_run_needs_something_to_cancel(self):
        with self.assertRaisesRegex(RecipeBlocked, 'nothing is left to cancel'):
            self.run_it(red=True)


class Start(unittest.TestCase):
    """The keyring service is held when put.gd isn't there, and goes on in any case."""

    def setUp(self):
        self.ctx, self.order, self.deferred, self.held, self.breaks = Context(), [], [], True, {}

        def step(name):
            self.order.append(name)
            if error := self.breaks.pop(name, None):
                raise error

        def asks(code):
            step('goes on')
            return dict(held=self.held)
        self.scope = SimpleNamespace(root='/r', patch=self.order.append, write=lambda *_: None, python=lambda code: step('held'), json=asks,
                                     defer=lambda label, function, priority: self.deferred.append((priority, function)))

        def restart(environment, before):
            self.assertTrue(self.ctx.starting)
            before()
            step('started')
        self.ctx._fixture_manager = SimpleNamespace(scope=SimpleNamespace(restart=restart))
        self.clock = 0.
        patched = mock.patch.object(starting.time, 'monotonic', lambda: self.clock)
        patched.start()
        self.addCleanup(patched.stop)

    def starts(self):
        return starting._starts(self.ctx, self.scope, SimpleNamespace(keyring=SimpleNamespace(bus_name=':1.5')))

    def test_held_before_the_start_and_let_go_once(self):
        with self.starts() as start:
            self.assertEqual(self.order, [{'preferences': {'unlockCredentialsAtStartup': True}}, 'held', 'started'])
            self.clock = 8
            start.clicked()
            start.let_go(waits=True)
            start.let_go(waits=True)
        (priority, finalizer), = self.deferred
        finalizer()
        self.assertEqual((priority, self.order.count('goes on')), (1000, 1))

    def test_a_check_that_ends_early_lets_it_go_at_once(self):
        with self.assertRaisesRegex(RecipeFailed, 'something else'), self.starts():
            raise RecipeFailed('something else')
        self.assertEqual(self.order[-1], 'goes on')

    def test_a_hold_that_was_cut_short_is_ended_too(self):
        self.breaks['held'] = Stopped('time is over')
        with self.assertRaises(Stopped), self.starts():
            pass
        self.assertEqual(self.order[-2:], ['held', 'goes on'])

    def test_letting_go_is_tried_again_in_the_cleanup(self):
        self.breaks['goes on'] = RecipeBlocked('no answer')
        with self.starts():
            pass
        self.deferred[0][1]()
        self.assertEqual(self.order.count('goes on'), 2)

    def test_a_late_click_or_a_service_not_held_proves_nothing(self):
        for held, clicked, now, waits, right in ((True, 8, 14, True, True), (False, 8, 14, True, False), (False, 8, 14, False, False),
                                                 (True, 23, 24, False, False), (True, 20, 23, True, False),
                                                 (True, 20, 27, False, True)):      # put.gd forgot a click that was in time: that is no late click
            with self.subTest(held=held, clicked=clicked, now=now, waits=waits):
                self.held, self.clock = held, 0
                with contextlib.nullcontext() if right else self.assertRaisesRegex(RecipeBlocked, 'may not have been starting'), self.starts() as start:
                    self.clock = clicked
                    start.clicked()
                    self.clock = now
                    start.let_go(waits)


class Holder(unittest.TestCase):
    """The real programs, with a process of this test as the keyring service."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.service = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(self.service.wait)
        self.addCleanup(self.service.kill)

    def state(self):
        return Path('/proc/%d/stat' % self.service.pid).read_text().rsplit(') ', 1)[1].split()[0]

    def hold(self, seconds, start=None):
        start = start or Path('/proc/%d/stat' % self.service.pid).read_text().rsplit(') ', 1)[1].split()[19]
        holder = subprocess.Popen([sys.executable, '-c', starting.HOLDER, str(self.service.pid), start, str(self.folder), str(seconds)],
                                  stderr=subprocess.DEVNULL)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        return holder

    def until(self, ready):
        end = time.monotonic() + 10
        while not ready():
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)

    def goes_on(self):
        done = subprocess.run([sys.executable, '-c', starting.GOES_ON.replace('FOLDER', repr(str(self.folder)))], capture_output=True, check=True)
        return json.loads(done.stdout)

    def test_held_until_told(self):
        holder = self.hold(30)
        self.until((self.folder / 'held').exists)
        self.assertEqual(self.state(), 'T')
        self.assertEqual(self.goes_on(), {'held': True})
        self.assertEqual(self.state(), 'S')
        self.assertEqual(holder.wait(5), 0)     # nothing is left that could wake the service of the next check

    def test_goes_on_by_itself_and_says_so(self):
        self.hold(.3).wait(10)
        self.assertEqual(self.state(), 'S')
        self.assertEqual(self.goes_on(), {'held': False})

    def test_goes_on_when_the_holder_is_ended(self):
        holder = self.hold(30)
        self.until((self.folder / 'held').exists)
        holder.send_signal(signal.SIGTERM)
        holder.wait(5)
        self.assertEqual(self.state(), 'S')

    def test_told_before_it_began(self):
        (self.folder / 'go').touch()
        self.hold(30).wait(10)
        self.assertEqual((self.state(), self.goes_on()), ('S', {'held': False}))

    def test_nothing_was_held(self):
        self.assertEqual(self.goes_on(), {'held': False})

    def test_a_service_that_ended_leaves_nothing_to_wait_for(self):
        self.service.kill()
        self.service.wait()
        self.assertNotEqual(self.hold(30, start='1').wait(10), 0)
        self.assertEqual(self.goes_on(), {'held': False})

    def test_another_process_with_the_same_number_is_left_alone(self):
        self.assertNotEqual(self.hold(30, start='1').wait(10), 0)
        self.assertFalse((self.folder / 'held').exists())
        self.assertEqual((self.state(), self.goes_on()), ('S', {'held': False}))

    def test_the_first_program_is_one(self):
        compile(starting.HOLD.replace('NAME', repr(':1.5')).replace('FOLDER', repr('/r/held')).replace('SECONDS', repr('40')), 'hold', 'exec')
        self.assertEqual(os.path.basename(starting.HOLD.split("str(folder/'")[1].split("'")[0]), 'holder.py')


class Planned(unittest.TestCase):
    def test_every_desktop_can_run_both(self):
        for desktop in 'kubuntu-kde-wayland', 'omarchy-hyprland-wayland', 'mint-cinnamon-x11':
            rows = suite_plan._classified(desktop)
            self.assertEqual([rows[name][0] for name in ('starting.share_album', 'starting.upload_files')], ['local', 'local'])


if __name__ == '__main__':
    unittest.main()
