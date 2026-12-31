"""Text typed into a field, compared with what arrived there."""
import json

from .api import DriverFailed, RecipeFailed, Stopped


def replace(ctx, text, got, *then, what='the field holds what was typed'):
    """Type TEXT over all that the focused field holds and press the keys THEN. GOT returns what the field holds or had passed on.

    On a full machine the lab's keyboard repeats or loses keys: "3-16.pnnnnnnnnnnnnnnng" stood in the search box on Neon and
    "9-56.pnggggggggggg" on Kubuntu (2026-12-31). Such a text is typed once more, which is noted and counted. A second one fails the check.
    If the field still holds what it held before, no wrong text arrived, and that failure stays what it is.
    """
    before = got()
    for last in (False, True):
        ctx.keys('Ctrl+A')
        ctx.type_text(text)
        ctx.keys(*then)
        try:
            ctx.wait(lambda: got() == text, what)
            return
        except Stopped:
            raise
        except RecipeFailed:
            arrived = got()
            if arrived == text:
                return
            if arrived == before:
                raise
            words = 'the test keyboard typed %s instead of %s' % (json.dumps(arrived), json.dumps(text))
            if last:
                raise DriverFailed(words) from None      # what put.gd does with the right text was never seen
            ctx.typed_again = getattr(ctx, 'typed_again', 0) + 1
            ctx.note('typed again (%d in this check): %s' % (ctx.typed_again, words))
