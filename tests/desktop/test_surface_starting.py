"""The checks that click while put.gd still starts: what they say when put.gd forgets the click, waits with it, or had already started."""
import contextlib
from types import SimpleNamespace
import unittest
from unittest import mock

from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.recipes import starting

SHOWS = 'the file is uploaded'


class Context:
    """put.gd as OPERATIONS: the ID of each upload and the phase it is in. ENDED is how they end."""
    red = False

    def __init__(self, operations, ended='completed'):
        self.operations, self.ended, self.calls, self.notes = operations, ended, [], []

    def call(self, method, params=None):
        self.calls.append(method)
        if method == 'operation.recent':
            return {'operations': [{'id': name} for name in self.operations]}
        if method == 'operation.inspect':
            return {'id': params['id'], 'state': 'running', 'phase': self.operations[params['id']]}
        if method == 'operation.cancel':
            self.ended = 'cancelled'
        if method == 'history.list':
            return {'records': [{'operationId': name, 'receipt': {'directUrl': 'http://127.0.0.1/' + name}} for name in self.operations]}
        return {}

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
    def run_it(self, ctx, breaks=False, same=lambda link: True):
        self.let_go, found = mock.Mock(), []

        def look(ctx, cancel, seen, *, shows):
            if breaks:
                cancel()
            seen()
        with mock.patch.object(starting.in_turn, 'look', look), mock.patch.object(starting.in_turn, 'found', lambda ctx, **what: found.append(what)), \
                mock.patch.object(starting.history, '_settle', lambda ctx, name: {'state': ctx.ended}), \
                mock.patch.object(starting.history, '_result', lambda value: value), \
                mock.patch.object(starting.time, 'monotonic', mock.Mock(side_effect=range(100))), mock.patch.object(starting.time, 'sleep'):
            try:
                starting._then_uploaded(ctx, {'before'}, self.let_go, same, SHOWS)
            finally:
                self.found = found

    def test_an_upload_that_waits_and_then_arrives_passes(self):
        links = []
        self.run_it(Context({'before': 'done', 'new': 'queued'}), same=lambda link: links.append(link) or True)
        self.assertEqual(links, ['http://127.0.0.1/new'])
        self.let_go.assert_called_once_with()
        self.assertTrue(self.found[0]['and_waited'])

    def test_a_forgotten_click_fails_and_the_keyring_goes_on(self):
        with self.assertRaisesRegex(RecipeFailed, SHOWS):
            self.run_it(Context({'before': 'done'}))
        self.let_go.assert_called_once_with()
        self.assertFalse(self.found[0]['taken_while_put_gd_started'])

    def test_an_upload_that_does_not_wait_proves_nothing(self):
        with self.assertRaisesRegex(RecipeBlocked, 'not starting any more'):
            self.run_it(Context({'before': 'done', 'new': 'uploading'}))

    def test_other_bytes_fail(self):
        with self.assertRaisesRegex(RecipeFailed, SHOWS):
            self.run_it(Context({'new': 'queued'}), same=lambda link: False)

    def test_a_cancelled_upload_is_missed(self):
        ctx = Context({'new': 'queued'})
        with self.assertRaisesRegex(RecipeFailed, SHOWS):
            self.run_it(ctx, breaks=True)
        self.assertIn('operation.cancel', ctx.calls)

    def test_a_red_run_needs_something_to_cancel(self):
        with self.assertRaisesRegex(RecipeBlocked, 'nothing is left to cancel'):
            self.run_it(Context({'before': 'done'}), breaks=True)


class Start(unittest.TestCase):
    """The keyring service is held when put.gd isn't there, and goes on in any case."""

    def start(self, said, seconds=8):
        ctx, order = Context({}), []
        ctx.while_starting = lambda: contextlib.nullcontext()
        ctx._fixture_manager = SimpleNamespace(scope=SimpleNamespace(restart=lambda environment, before: (before(), order.append('started'))))

        def asks(code):
            order.append('held' if 'SIGSTOP' in code else 'goes on')
            return dict(pid=7, start='11') if 'SIGSTOP' in code else said
        scope = SimpleNamespace(patch=lambda value: order.append(value), json=asks, defer=lambda label, function, **_: order.append(function))
        service = SimpleNamespace(keyring=SimpleNamespace(bus_name=':1.5'))
        return ctx, order, starting._starts(ctx, scope, service), mock.patch.object(starting.time, 'monotonic', mock.Mock(side_effect=[0, seconds]))

    def test_held_before_the_start_and_let_go_once(self):
        ctx, order, starts, clock = self.start(dict(there=True, held=True))
        with clock, starts as let_go:
            self.assertEqual(order[-2:], ['held', 'started'])
            let_go()
        self.assertEqual(order[-1], 'goes on')
        order[1]()      # the finalizer: nothing is left to do
        self.assertEqual(order.count('goes on'), 1)

    def test_a_check_that_ends_early_lets_it_go(self):
        ctx, order, starts, clock = self.start(dict(there=True, held=True))
        with self.assertRaises(RecipeFailed), clock, starts:
            raise RecipeFailed('something else')
        order[1]()
        self.assertEqual(order[-1], 'goes on')

    def test_too_late_or_not_held_any_more_proves_nothing(self):
        for said, seconds in ((dict(there=True, held=True), starting.IN_TIME + 1), (dict(there=True, held=False), 5), (dict(there=False), 5)):
            ctx, order, starts, clock = self.start(said, seconds)
            with self.subTest(said=said, seconds=seconds), self.assertRaisesRegex(RecipeBlocked, 'too late'), clock, starts as let_go:
                let_go()


if __name__ == '__main__':
    unittest.main()
