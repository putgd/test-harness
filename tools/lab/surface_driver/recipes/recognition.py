"""What the choices under Text recognition in Settings do to Copy text: which engine reads the screen, and in which languages.

A German line tells them apart. Tesseract without German turns its letters into plain ones ("Strafe"); with German, and always with the PaddleOCR
model that put.gd brings along, they come out as they are on the screen (Kubuntu, 2026-12-30). With English before German, Tesseract itself read "über"
as "Uber" there, so a later language is judged by the words with an ß: English alone gives none.
"""
from __future__ import annotations

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.recipes import history, in_turn, settings, text

LINES = ['Größe über Straße', 'Füße für Köln']
SHARP = {'Größe', 'Straße', 'Füße'}
TEXT = 5        # the section Text & redaction
ENGINES = {'paddle': 1, 'tesseract': 2}
FIRST, SECOND, THIRD = ('textRecognitionLanguage%d' % number for number in (1, 2, 3))


def _choose(ctx, choices, expected):
    """CHOICES (control, entry) made in Settings one after the other, and EXPECTED saved."""
    settings.opened(ctx, TEXT, fixture='app-profile')
    ctx.focus('settings', raise_window=True)
    for control, entry in choices:
        settings.choose(ctx, control, entry)
    for name, value in expected.items():
        settings.saved(ctx, 'preferences.' + name, value, TEXT)
    settings.frame(ctx, 'chosen-%d' % len(ctx.frames), TEXT)


@recipe('settings.text-engine', 'settings.text-model', 'settings.text-language', 'settings.text-second-language', 'settings.text-third-language',
        desktop_drawn=True, timeout=600, red=in_turn.red)
@in_turn.check
def used(ctx):
    """Tesseract chosen as Recognition engine reads the next Copy text, and the row of the PaddleOCR model leaves; German chosen as Language, Second
    language or Third language brings its letters back. Red: put.gd goes on with the choice from before."""
    with text.lane(ctx) as scope:
        text.bind(ctx, scope, 'text', text.CHORD)
        state = text.text_available(ctx)
        languages = [language['id'] for language in state.get('languages', [])]
        if missing := {'eng', 'fra', 'deu'} - set(languages):
            ctx.blocked("this machine lacks the distribution's Tesseract data for: " + ', '.join(sorted(missing)))
        if not all(state.get(engine, {}).get('available') for engine in ENGINES):
            ctx.blocked('this machine lacks one of the two engines')
        entry = lambda language: 1 + languages.index(language)      # the first entry is Automatic, or None
        page = ctx.fixture('proof-page')

        def copied():
            page.up()
            return text.copy_from_screen(ctx, scope, page, page.show(lines=LINES, font='Sans 28'), 'German').decode().split('\n')

        def reads(shows, right):
            def seen():
                got = copied()
                in_turn.found(ctx, on_the_screen=LINES, copied=got)
                ctx.expect(right(got), shows)
            return seen
        exact, sharp = lambda got: got == LINES, lambda got: SHARP <= set(' '.join(got).split())
        plain = lambda got: ' '.join(got).isascii() and len(' '.join(got).split()) == len(' '.join(LINES).split())

        model = 'PaddleOCR is included with put.gd, says the row Model'

        def included():
            rows = [node.get('name') or node.get('text') for node in ctx.accessible({'owned': True, 'objectName': 'paddleModelStatus', 'visible': True, 'showing': True})]
            in_turn.found(ctx, the_row_says=rows)
            ctx.expect(len(rows) == 1 and 'is included with put.gd' in rows[0], model)
        _choose(ctx, [('textRecognitionEngine', ENGINES['paddle'])], {'textRecognitionEngine': 'paddle'})
        in_turn.look(ctx, lambda: _choose(ctx, [('textRecognitionEngine', ENGINES['tesseract'])], {'textRecognitionEngine': 'tesseract'}), included,
                     lambda: _choose(ctx, [('textRecognitionEngine', ENGINES['paddle'])], {'textRecognitionEngine': 'paddle'}),
                     shows=model, names=['settings.text-model'])
        history._close_window(ctx, 'settings')
        ctx.expect(copied() == LINES, 'PaddleOCR reads the German letters')

        _choose(ctx, [('textRecognitionEngine', ENGINES['tesseract']), (FIRST, entry('eng'))], {'textRecognitionEngine': 'tesseract', 'textRecognitionLanguages': ['eng']})
        history._close_window(ctx, 'settings')
        shows = 'the copy has plain letters for the German ones, as Tesseract reads them in English'
        in_turn.setting(ctx, {'preferences': {'textRecognitionEngine': 'paddle'}}, reads(shows, plain), shows=shows,
                        names=['settings.text-engine'])

        for name, shows, right, choices, saved in (
                ('settings.text-language', 'the copy is exactly the German text, with German as Language', exact, [(FIRST, entry('deu'))], ['deu']),
                ('settings.text-second-language', 'the copy has the German words with an ß, with German as Second language', sharp,
                 [(FIRST, entry('eng')), (SECOND, entry('deu'))], ['eng', 'deu']),
                ('settings.text-third-language', 'the copy has the German words with an ß, with German as Third language', sharp,
                 [(SECOND, entry('fra')), (THIRD, entry('deu'))], ['eng', 'fra', 'deu'])):
            _choose(ctx, choices, {'textRecognitionLanguages': saved})
            history._close_window(ctx, 'settings')
            in_turn.setting(ctx, {'preferences': {'textRecognitionLanguages': [language for language in saved if language != 'deu'] or ['eng']}},
                            reads(shows, right), shows=shows, names=[name])
    in_turn.end(ctx)
