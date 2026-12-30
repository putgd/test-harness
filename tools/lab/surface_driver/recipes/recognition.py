"""What the choices under Text recognition in Settings do to Copy text: which engine reads the screen, and in which languages.

A German line tells them apart. Tesseract without German doesn't know the letter ß ("Strafe" on Kubuntu, "StraBe" on Ubuntu, 2026-12-30); with
German, and always with the PaddleOCR model that put.gd brings along, the line comes out as it is on the screen. English alone still gives an accent
here and there ("Gréf&e"), and with English before German Tesseract itself read "über" as "Uber". So only the ß tells whether German is in use.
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


class _Page:
    """The German lines on the screen, the engines and languages this machine has, and what Copy text makes of the lines."""
    def __init__(self, ctx, scope, needed):
        self.ctx, self.scope = ctx, scope
        text.bind(ctx, scope, 'text', text.CHORD)
        for language in needed:
            text.lend_language(ctx, scope, language)
        state = text.text_available(ctx)
        self.languages = [language['id'] for language in state.get('languages', [])]
        if missing := set(needed) - set(self.languages):
            ctx.blocked("this machine lacks the distribution's Tesseract data for: " + ', '.join(sorted(missing)))
        if not all(state.get(engine, {}).get('available') for engine in ENGINES):
            ctx.blocked('this machine lacks one of the two engines')
        self.page = ctx.fixture('proof-page')

    def entry(self, language):
        return 1 + self.languages.index(language)       # the first entry is Automatic, or None

    def copied(self):
        self.page.up()
        return text.copy_from_screen(self.ctx, self.scope, self.page, self.page.show(lines=LINES, font='Sans 28'), 'German').decode().split('\n')

    def reads(self, shows, right):
        def seen():
            got = self.copied()
            in_turn.found(self.ctx, on_the_screen=LINES, copied=got)
            self.ctx.expect(right(got), shows)
        return seen

    def language(self, name, shows, right, choices, saved):
        """CHOICES in Settings make the list SAVED, and Copy text then gives what RIGHT wants. Red: the list without German."""
        _choose(self.ctx, choices, {'textRecognitionLanguages': saved})
        history._close_window(self.ctx, 'settings')
        without = [language for language in saved if language != 'deu'] or ['eng']
        in_turn.setting(self.ctx, {'preferences': {'textRecognitionLanguages': without}}, self.reads(shows, right), shows=shows, names=[name])


@recipe('settings.text-engine', 'settings.text-model', 'settings.text-language', desktop_drawn=True, timeout=600, red=in_turn.red)
@in_turn.check
def engine(ctx):
    """Tesseract chosen as Recognition engine reads the next Copy text, and the row of the PaddleOCR model leaves; German chosen as Language brings its
    letters back. Red: put.gd goes on with the choice from before."""
    with text.lane(ctx) as scope:
        page = _Page(ctx, scope, ['eng', 'deu'])
        model = 'PaddleOCR is included with put.gd, says the row Model'
        paddle = lambda: _choose(ctx, [('textRecognitionEngine', ENGINES['paddle'])], {'textRecognitionEngine': 'paddle'})
        tesseract = lambda: _choose(ctx, [('textRecognitionEngine', ENGINES['tesseract'])], {'textRecognitionEngine': 'tesseract'})

        def included():
            rows = [node.get('name') or node.get('text') for node in ctx.accessible({'owned': True, 'objectName': 'paddleModelStatus', 'visible': True, 'showing': True})]
            in_turn.found(ctx, the_row_says=rows)
            ctx.expect(len(rows) == 1 and 'is included with put.gd' in rows[0], model)
        paddle()
        in_turn.look(ctx, tesseract, included, paddle, shows=model, names=['settings.text-model'])
        history._close_window(ctx, 'settings')
        ctx.expect(page.copied() == LINES, 'PaddleOCR reads the German letters')

        _choose(ctx, [('textRecognitionEngine', ENGINES['tesseract']), (FIRST, page.entry('eng'))], {'textRecognitionEngine': 'tesseract', 'textRecognitionLanguages': ['eng']})
        history._close_window(ctx, 'settings')
        shows = 'the copy has the six words without any ß, as Tesseract reads them in English'
        plain = lambda got: 'ß' not in ' '.join(got) and len(' '.join(got).split()) == len(' '.join(LINES).split())
        in_turn.setting(ctx, {'preferences': {'textRecognitionEngine': 'paddle'}}, page.reads(shows, plain), shows=shows, names=['settings.text-engine'])
        page.language('settings.text-language', 'the copy is exactly the German text, with German as Language', lambda got: got == LINES,
                      [(FIRST, page.entry('deu'))], ['deu'])
    in_turn.end(ctx)


@recipe('settings.text-second-language', 'settings.text-third-language', desktop_drawn=True, timeout=600, red=in_turn.red)
@in_turn.check
def more_languages(ctx):
    """With Tesseract, German chosen as Second language and then as Third language brings the letters back that English alone doesn't give.
    Red: put.gd goes on without German."""
    with text.lane(ctx) as scope:
        page = _Page(ctx, scope, ['eng', 'fra', 'deu'])
        sharp = lambda got: SHARP <= set(' '.join(got).split())
        page.language('settings.text-second-language', 'the copy has the German words with an ß, with German as Second language', sharp,
                      [('textRecognitionEngine', ENGINES['tesseract']), (FIRST, page.entry('eng')), (SECOND, page.entry('deu'))], ['eng', 'deu'])
        page.language('settings.text-third-language', 'the copy has the German words with an ß, with German as Third language', sharp,
                      [(SECOND, page.entry('fra')), (THIRD, page.entry('deu'))], ['eng', 'fra', 'deu'])
    in_turn.end(ctx)
