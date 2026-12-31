"""Rows of Plasma's tray menu and numbers of a banner, both read off the screen."""
from types import SimpleNamespace

import pytest

from tools.lab.surface_driver.api import RecipeFailed
from tools.lab.surface_driver.recipes import in_turn, notices, outcomes, tray

LAYOUT = ['Capture region', 'Copy from region', 'Quit put.gd']
SUBMENU = ['Copy text from region', 'Copy image from region']


def lines(*rows):
    return [{'text': text, 'rect': [x, 30 * number, 150, 18]} for number, (x, text) in enumerate(rows)]


@pytest.mark.parametrize('menu, submenu, wrong', [
    (LAYOUT, SUBMENU, None),
    (LAYOUT[:2], SUBMENU, 'missing or out of order: .*Quit put.gd'),
    (LAYOUT + ['Something else'], SUBMENU, 'not agreed: .*Something else'),
    (LAYOUT, SUBMENU[:1], 'missing or out of order: .*Copy image from region'),
    (LAYOUT, SUBMENU + ['Something else'], 'not agreed: .*Something else')])
def test_plasmas_menu_is_judged_by_what_the_screen_shows(monkeypatch, menu, submenu, wrong):
    pressed = []

    class Menu:
        pressed = None

        def box(self):
            return (0, 0, 400, 300)

        def press(self, name, opens=False):
            self.pressed = name

        def _lines(self, gap=24):
            if not self.pressed:
                return None, lines(*((20, row) for row in menu))
            # The lit row and what the submenu leaves of the menu are read with it. Neither is a row of the submenu.
            return None, lines((20, self.pressed), (20, 'Quit put.gd'), *((220, row) for row in submenu))

    def wait(condition, what, timeout=10):
        for _ in range(3):
            if value := condition():
                return value
        raise RecipeFailed(what)

    def expect(condition, what):
        if not condition:
            raise RecipeFailed(what)
    monkeypatch.setattr(tray, '_drawn_beside_the_tree', lambda ctx: Menu())
    monkeypatch.setattr(tray, '_icon_input', lambda ctx, button: None)
    monkeypatch.setattr(tray, '_pointer_beside', lambda ctx, menu, box: None)
    monkeypatch.setattr(tray, '_menu_frame', lambda ctx, label: None)
    monkeypatch.setattr(tray, '_dismiss_menu', lambda ctx, keys=True: setattr(ctx._tray_drawn, 'box', lambda: None))
    monkeypatch.setattr(tray, '_press', lambda ctx, name, role=None: pressed.append(name))
    monkeypatch.setattr(outcomes, '_expected_submenus', lambda ctx: {'Copy from region': SUBMENU})
    ctx = SimpleNamespace(wait=wait, expect=expect, note=lambda text: None)
    if wrong:
        with pytest.raises(RecipeFailed, match=wrong):
            outcomes._tray_menu_on_the_screen(ctx, LAYOUT)
        assert not pressed
        return
    outcomes._tray_menu_on_the_screen(ctx, LAYOUT)
    assert pressed == ['region']


@pytest.mark.parametrize('ways, size', [
    (('960x540', '960x540', ''), [960, 540]),
    (('966x540', '960x540', '960x540'), [960, 540]),        # NixOS with Hyprland, 2026-12-31
    (('', '960x540', ''), [960, 540]),
    (('', '', ''), None)])
def test_the_numbers_of_a_banner_count_when_two_ways_read_the_same(monkeypatch, ways, size):
    part = SimpleNamespace(size=(10, 10), tobytes=lambda: b'')
    clock = iter([0, 1, 8])
    read = {(6, False, False): ways[0], (11, True, False): ways[1], (6, False, True): ways[2]}
    monkeypatch.setattr(notices, 'time', SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda seconds: None))
    monkeypatch.setattr(notices.seen, 'screen', lambda ctx: SimpleNamespace(crop=lambda place: part))
    monkeypatch.setattr(notices, '_banner_places', lambda ctx, screen: ((0, 0, 10, 10),))
    monkeypatch.setattr(tray, '_dark_on_light', lambda image: ('light', image))
    monkeypatch.setattr(notices, '_banner_alone', lambda part: None)
    monkeypatch.setattr(tray, '_ocr', lambda ctx, image, layout, uneven=False: [
        {'text': 'on the clipboard (%s)' % read[layout, uneven, isinstance(image, tuple)]}])
    monkeypatch.setattr(in_turn, 'picture', lambda ctx, label, image: None)
    assert notices._drawn(SimpleNamespace(note=lambda text: None), notices.SIZE) == size


def test_a_banner_is_cut_out_of_the_wallpaper_beside_it():
    """Hyprland on NixOS, 2026-12-31: "960 x 540 px" stood in the banner, and the reader found no such words beside the wallpaper's lines."""
    from PIL import Image, ImageDraw
    corner = Image.new('RGB', (520, 300), (38, 38, 38))
    draw = ImageDraw.Draw(corner)
    draw.line((0, 80, 70, 150, 110, 0), fill=(60, 60, 60), width=12)
    draw.rectangle((0, 0, 519, 29), fill=(24, 24, 32))
    assert notices._banner_alone(corner) is None
    draw.rectangle((210, 40, 509, 104), fill=(40, 85, 119), outline=(68, 119, 153), width=2)
    draw.rectangle((217, 66, 480, 78), fill='white')     # its words
    corner.putpixel((300, 10), (40, 85, 119))       # in the bar
    card = notices._banner_alone(corner)
    assert card.size == (296, 61) and card.getpixel((0, 0)) == (40, 85, 119)
