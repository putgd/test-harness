"""A text that the lab's keyboard spoiled is typed once more, and never passes as the right one."""
from types import SimpleNamespace

import pytest

from tools.lab.surface_driver import typed
from tools.lab.surface_driver.api import DriverFailed, RecipeFailed, Stopped


def desk(*arrivals, holds='', over=None):
    """A field that holds HOLDS, and then what each typing brings: one of ARRIVALS."""
    ctx = SimpleNamespace(field=holds, sent=[], notes=[], left=list(arrivals))

    def keys(*names):
        ctx.sent.extend(names)
        if 'Return' in names:
            ctx.field = ctx.left.pop(0)

    def wait(condition, what):
        if over:
            raise over
        if not condition():
            raise RecipeFailed('timeout: ' + what)
    ctx.keys, ctx.wait, ctx.type_text, ctx.note = keys, wait, ctx.sent.append, ctx.notes.append
    return ctx


def type_it(ctx):
    typed.replace(ctx, '3-16.png', lambda: ctx.field, 'Return', what='the search is applied')


def test_a_text_that_arrives_whole_is_typed_once():
    ctx = desk('3-16.png')
    type_it(ctx)
    assert ctx.sent == ['Ctrl+A', '3-16.png', 'Return'] and not ctx.notes


def test_a_spoiled_text_is_typed_once_more_and_counted():
    ctx = desk('3-16.pnnnnng', '3-16.png', '9-56.pnggg', '3-16.png')
    type_it(ctx)
    assert ctx.sent == ['Ctrl+A', '3-16.png', 'Return'] * 2
    type_it(ctx)
    assert ctx.typed_again == 2
    assert ctx.notes == ['typed again (1 in this check): the test keyboard typed "3-16.pnnnnng" instead of "3-16.png"',
                         'typed again (2 in this check): the test keyboard typed "9-56.pnggg" instead of "3-16.png"']


def test_a_second_spoiled_text_fails_the_check():
    ctx = desk('3-16.pnnnnng', '.png')
    with pytest.raises(DriverFailed, match='the test keyboard typed ".png" instead of "3-16.png"'):
        type_it(ctx)
    assert not ctx.left


@pytest.mark.parametrize('holds', ['', 'something else'])
def test_a_field_that_took_nothing_is_not_blamed_on_the_keyboard(holds):
    ctx = desk(holds, holds=holds)
    with pytest.raises(RecipeFailed, match='timeout: the search is applied') as failure:
        type_it(ctx)
    assert not isinstance(failure.value, DriverFailed) and not ctx.notes


def test_nothing_is_typed_after_the_end_of_the_run():
    ctx = desk('3-16.pnnnnng', '3-16.png', over=Stopped('the time is over'))
    with pytest.raises(Stopped):
        type_it(ctx)
    assert len(ctx.left) == 1
