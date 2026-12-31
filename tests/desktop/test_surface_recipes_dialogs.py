"""The save folders chosen in a dialog: a copy that an earlier upload left there proves nothing."""
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import probe
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.recipes import dialogs


@pytest.fixture
def output_ctx(tmp_path, monkeypatch):
    # Exercise the actual target script with Python available but no cmp.
    (tmp_path / 'python3').symlink_to(sys.executable)

    def shell(script, timeout=60):
        done = subprocess.run(['/bin/sh', '-s'], input=script, env={'PATH': str(tmp_path)},
                              capture_output=True, text=True, timeout=timeout)
        return dict(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)

    def expect(condition, words):
        if not condition:
            raise RecipeFailed(words)

    monkeypatch.setattr(dialogs.in_turn, 'found', lambda ctx, **what: ctx.observed.append(what))
    return SimpleNamespace(shell=shell, expect=expect, observed=[], wait=lambda look, words, timeout: expect(look(), words))


@pytest.mark.parametrize('there', [0, 1])
def test_only_a_new_copy_counts(tmp_path, output_ctx, there):
    sent, folder = tmp_path / 'Sent', tmp_path / 'Chosen folder root' / 'text'
    sent.mkdir()
    (sent / 'text.txt').write_text('words')
    if there:
        folder.mkdir(parents=True)
        (folder / 'text.txt').write_text('words')
    saves = []

    def call(method, params):
        if method == 'upload.files' and saves:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy(params['paths'][0], folder / 'text-new.txt')
        return {'operationId': 'one'} if method == 'upload.files' else {'state': 'completed'}

    output_ctx.call = call
    lands = lambda: dialogs._lands(output_ctx, {'profile_id': 'x'}, str(sent), 'text', str(folder), 'the text file is saved there')
    with pytest.raises(RecipeFailed, match='the text file is saved there'):
        lands()
    assert output_ctx.observed[-1]['matches_after'] == (1 if there else 'folder absent')
    saves.append(True)
    lands()
    assert output_ctx.observed[-1]['matches_after'] == there + 1


@pytest.mark.parametrize('outcome', ['empty before', 'one', 'different', 'two', 'overwrite', 'lose one and add two'])
def test_exactly_one_new_image_without_cmp(tmp_path, output_ctx, outcome):
    sent, folder = tmp_path / 'Sent', tmp_path / "Chosen folder images ' [1]"
    sent.mkdir()
    folder.mkdir()
    image = b'\x89PNG\0\xff'
    (sent / 'images.png').write_bytes(image)
    if outcome != 'empty before':
        (folder / 'earlier').write_bytes(image)
        (folder / 'different').write_bytes(image[:-1] + b'x')

    def call(method, params):
        if method == 'upload.files':
            assert params == {'paths': [str(sent / 'images.png')], 'profileId': 'x'}
            return {'operationId': 'one'}
        assert (method, params) == ('operation.inspect', {'id': 'one'})
        (folder / '.hidden').write_bytes(image)
        (folder / 'nested').mkdir()
        (folder / 'nested' / 'copy').write_bytes(image)
        (folder / 'link').symlink_to(sent / 'images.png')
        if outcome == 'overwrite':
            (folder / 'different').write_bytes(image)
        else:
            (folder / 'new image').write_bytes(image if outcome != 'different' else image[:-1] + b'y')
        if outcome in ('two', 'lose one and add two'):
            (folder / 'second').write_bytes(image)
        if outcome == 'lose one and add two':
            (folder / 'earlier').unlink()
        return {'state': 'completed'}

    output_ctx.call = call

    def lands():
        dialogs._lands(output_ctx, {'profile_id': 'x'}, str(sent), 'images', str(folder), 'the images file is saved there')

    if outcome in ('empty before', 'one'):
        lands()
        assert output_ctx.observed[-1]['new_matches'] == 1
    else:
        with pytest.raises(RecipeFailed, match='the images file is saved there'):
            lands()
        if outcome == 'different':
            assert output_ctx.observed[-1]['different_files_after'] == 2


def test_output_comparison_errors_are_not_misses(tmp_path, output_ctx):
    sample, folder = tmp_path / 'sample', tmp_path / 'folder'

    def scan():
        return dialogs._output_files(output_ctx, str(sample), str(folder))

    with pytest.raises(RecipeBlocked, match='read the upload sample .*FileNotFoundError'):
        scan()
    sample.write_bytes(b'sample')
    folder.write_bytes(b'not a folder')
    with pytest.raises(RecipeBlocked, match='list the output folder .*NotADirectoryError'):
        scan()


def test_an_unreadable_entry_blocks_even_with_a_match(tmp_path, output_ctx, monkeypatch):
    sample, folder = tmp_path / 'sample', tmp_path / 'folder'
    folder.mkdir()
    sample.write_bytes(b'sample')
    (folder / 'copy').write_bytes(b'sample')
    (folder / 'unreadable').write_bytes(b'other')
    # Inject a read error in the target interpreter even in a pod running as root.
    deny = """def deny(event, args):
    if event == 'open' and args[0] == sys.argv[2] + '/unreadable':
        raise PermissionError
sys.addaudithook(deny)
"""
    monkeypatch.setattr(dialogs, 'OUTPUT_FILES', deny + dialogs.OUTPUT_FILES)
    with pytest.raises(RecipeBlocked, match='read an output file .*PermissionError'):
        dialogs._output_files(output_ctx, str(sample), str(folder))


@pytest.mark.parametrize('session, clicked', [('wayland', (300, 450)), ('x11', (200, 300))])
def test_a_button_of_the_desktops_dialog_is_clicked_in_that_window(session, clicked):
    """As a part of the desktop's panels it was refused: the window over it was the dialog itself (Aurora and Mint, 2026-12-22)."""
    did, places = [], [[150, 280, 100, 40]]

    def blocked(words):
        raise RecipeFailed(words)
    ctx = SimpleNamespace(
        profile={'session': session, 'dialogs': {'portal_identity': {'pid': 7}}}, blocked=blocked, wait=lambda look, words: look(),
        accessible=lambda query: [{'rect': rect} for rect in places + [None]] if query['pid'] == 7 else [],
        geometry=lambda window: {'x': 100, 'y': 100, 'width': 400, 'height': 300, 'scale': 1.5, 'head': 1},
        focus=lambda window, raise_window: did.append(window), note=lambda _words: None, click_at=lambda x, y, head: did.append((x, y, head)))
    dialogs._click_portal(ctx, '*Cancel*')
    assert did == ['portalFileDialog', (*clicked, 1)]
    places[:] = [[0, 0, 50, 20]]
    with pytest.raises(RecipeFailed, match='the button Cancel has no place'):
        dialogs._click_portal(ctx, '*Cancel*')


@pytest.mark.parametrize('chooser, roles, found', [('gnome', ('label', 'filler'), True), ('gnome', ('label', 'frame', 'filler'), True), ('gtk', ('label', 'filler'), False)])
def test_fedoras_file_window_has_no_role_of_its_own(chooser, roles, found):
    """Fedora 45, 2026-12-23: the window was drawn, and the check waited for one that calls itself a window."""
    state = {'open': True, 'backend': 'portal', 'mode': 'save', 'title': 'Save a copy — put.gd'}
    nodes = [{'role': role, 'rect': [n, 0, 9, 9], 'pid': 7} for n, role in enumerate(roles)]

    def wait(look, words, **_):
        value = look()
        if not value:
            raise RecipeFailed(words)
        return value
    ctx = SimpleNamespace(profile={'dialogs': {'backends': {'portal': {'chooser': chooser}}}}, accessible=lambda query: nodes, wait=wait, expect=lambda right, what: None,
                          geometry=lambda role: {'pid': 7}, focus=lambda *_, **__: None, note=lambda text: None, frame=lambda *_, **__: None)
    if found:
        dialogs._ready(ctx, lambda: state, 'portal', 'save')
        assert ctx.profile['dialogs']['portal_identity']['pid'] == 7
    else:
        with pytest.raises(RecipeFailed, match='accessible and drawn'):
            dialogs._ready(ctx, lambda: state, 'portal', 'save')


def test_kubuntu_resolves_the_controls_that_open_the_two_choosers():
    profile = load_profile('kubuntu-kde-x11')
    assert profile['windows']['captureOutputMenu'] == dict(owner='history', popup=True)
    assert profile['live_controls']['settingsSection4'] == dict(name='Save & share', role='list item')


@pytest.fixture
def portal_x11(tmp_path, monkeypatch):
    """A desktop chooser above the private editor. The first poll still sees the parent active."""
    x = SimpleNamespace(active='10', focus='20', stack='0xa, 0x14', pid=8, parent='0xa', owner=7,
                        ids='20', cover=False, drawn=1, mapped=True, service='gtk', beside=(), hit='20')
    state = dict(open=True, backend='portal', title='Save a copy — put.gd', mode='save', parentWindow='x11:a')

    def search(args, **kwargs):
        assert args[:4] == ['xdotool', 'search', '--onlyvisible', '--name']
        return SimpleNamespace(stdout='20 21' if x.cover and args[-1] == '.' else x.ids, stderr='')

    def run(*args):
        if '21' in args:  # A second native client with the same title and PID.
            args = tuple('20' if value == '21' else value for value in args)
        return {('xprop', '-root', '_NET_ACTIVE_WINDOW'): hex(int(x.active)),
                ('xprop', '-root', '_NET_CLIENT_LIST_STACKING'): x.stack,
                ('xdotool', 'getwindowpid', '10'): str(x.owner),
                ('xdotool', 'getwindowpid', '20'): str(x.pid),
                ('xdotool', 'getwindowname', '20'): state['title'],
                ('xprop', '-id', '20', '_NET_WM_STATE'): '',
                ('xprop', '-id', '20', '_NET_FRAME_EXTENTS'): '',
                ('xprop', '-id', '20', '_NET_WM_WINDOW_TYPE', '_NET_WM_STRUT_PARTIAL'): '',
                ('xprop', '-id', '20', 'WM_TRANSIENT_FOR'): 'WM_TRANSIENT_FOR(WINDOW): window id # ' + x.parent}[args]

    def accessible(query, *, toplevel, detail):
        assert toplevel and not detail
        assert query == dict(owned=False, pid=8, name=state['title'], visible=True, showing=True)
        return [dict(role='dialog', rect=[0, 0, 0, 0])] + [dict(role='dialog', rect=[5, 5, 90, 90])] * x.drawn + [dict(role='dialog', rect=r) for r in x.beside]

    monkeypatch.setenv('XDG_SESSION_TYPE', 'x11')
    monkeypatch.setattr(probe.subprocess, 'run', search)
    monkeypatch.setattr(probe, 'run', run)
    monkeypatch.setattr(probe, 'sender_pid', lambda name: 8 if name == 'org.freedesktop.impl.portal.desktop.' + x.service else None)
    monkeypatch.setattr(probe, 'owned', lambda pid: pid == 7)
    monkeypatch.setattr(probe, 'accessible', accessible)
    monkeypatch.setattr(probe, 'xwininfo', lambda wid: dict(x=5, y=5, width=90, height=90, viewable=x.mapped, override_redirect=False))
    monkeypatch.setattr(probe, 'x11_focus_owner', lambda: x.focus)
    monkeypatch.setattr(probe, 'x11_ancestors', lambda wid: [wid])
    monkeypatch.setattr(probe, 'x11_hit', lambda point: dict(path=['1', x.hit]))
    monkeypatch.setattr(dialogs.time, 'sleep', lambda seconds: None)

    def context(desktop='ubuntu-budgie-x11', recipe='dialogs.editor_save_copy_portal'):
        env = dict(desktop=desktop, host='container', placement='native', destination='local', package='deb')
        ctx = DriverContext(Mock(physical=None, socket=None), env, load_profile(desktop), tmp_path, tmp_path)
        ctx.begin(SimpleNamespace(name=recipe, timeout=60))
        ctx.frame, ctx.click_drawn = Mock(), Mock()
        ctx._probe = lambda name, query: getattr(probe, name)(query)
        ctx._try_clear_screen = Mock(side_effect=AssertionError('must leave other windows alone'))
        return ctx
    return x, state, context


@pytest.mark.parametrize('service', ['gtk', 'kde'])
def test_wait_for_the_native_chooser_and_guard_the_same_window_on_every_key(portal_x11, service):
    x, state, context = portal_x11
    x.service = service
    if service == 'kde':
        state.update(title='Choose output folder — put.gd', mode='folder')
        ctx = context('kubuntu-kde-x11', 'dialogs.portal_portal')
    else:
        ctx = context()

    def wait(look, what, **kwargs):
        if what in ('chooser prepared', "the desktop's file window opens"):
            return look()
        assert not look()
        x.active = '20'
        return look()
    ctx.wait = wait
    dialogs._ready(ctx, lambda: state, 'portal', state['mode'])
    if service == 'gtk':        # Budgie leaves the keyboard with the program: a click on the bar along the bottom, as a person does
        assert ctx.click_drawn.call_args.args[:3] == (50, 45, 0)
    else:
        ctx.click_drawn.assert_not_called()
    assert ctx.profile['windows']['portalFileDialog']['x11_portal']['pin'] == [8, '20']
    ctx.keys('Ctrl+A')
    ctx.target.key.assert_called_once()
    ctx.target.key.reset_mock()
    x.focus = '10'
    with pytest.raises(DriverFailed, match='obscured'):
        ctx.keys('Escape')
    x.focus, x.ids = '20', '21'
    with pytest.raises(RuntimeError, match='window changed'):
        ctx.keys('Return')
    x.ids, x.pid = '20', 9
    with pytest.raises(RuntimeError, match='window changed'):
        ctx.keys('Return')
    ctx.target.key.assert_not_called()
    ctx.target.pointer.assert_not_called()


def test_the_file_window_that_has_the_keyboard_gets_no_click(portal_x11):
    x, state, context = portal_x11
    x.active = '20'
    ctx = context()
    dialogs._ready(ctx, lambda: state, 'portal', 'save')
    ctx.click_drawn.assert_not_called()


def test_kde_lists_an_empty_window_beside_its_folder_window(portal_x11):
    x, state, context = portal_x11
    x.active, x.service, x.beside = '20', 'kde', ([0, 0, 640, 480],)
    state.update(title='Choose output folder — put.gd', mode='folder')
    ctx = context('kubuntu-kde-x11', 'dialogs.portal_portal')
    dialogs._ready(ctx, lambda: state, 'portal', 'folder')
    assert ctx.profile['windows']['portalFileDialog']['x11_portal']['pin'] == [8, '20']


@pytest.mark.parametrize('desktop,recipe,service', [
    ('ubuntu-budgie-x11', 'dialogs.edit_image_portal', 'gtk'),
    ('ubuntu-budgie-x11', 'dialogs.cancel_portal', 'gtk'),
    ('kubuntu-kde-x11', 'dialogs.mcp_file_dialogs_portal', 'kde'),
    ('kubuntu-kde-x11', 'dialogs.cancel_portal', 'kde'),
])
def test_every_x11_portal_dialog_recipe_uses_x11_portal_matching(portal_x11, desktop, recipe, service):
    x, state, context = portal_x11
    x.active, x.service = '20', service
    ctx = context(desktop, recipe)
    dialogs._ready(ctx, lambda: state, 'portal', state['mode'])
    assert ctx.profile['windows']['portalFileDialog']['x11_portal']['service'] == service
    assert ctx.profile['windows']['portalFileDialog']['x11_portal']['pin'] == [8, '20']


def test_asked_for_the_reason_the_probe_says_what_the_file_window_lacks(portal_x11):
    x, state, _ = portal_x11
    x.active, x.drawn = '20', 0
    query = dict(title='.', owned=False, x11_portal=dict(service='gtk', parent='10', title=state['title']))
    assert probe.windows(query) == []
    query['x11_portal']['why'] = True
    with pytest.raises(RuntimeError, match='screen readers get .* in front: None; the keyboard is with window 20'):
        probe.windows(query)


@pytest.mark.parametrize('change', [dict(drawn=0), dict(drawn=2), dict(mapped=False), dict(stack='0xa'), dict(ids='20 21'),
                                    dict(cover=True, stack='0xa, 0x14, 0x15'),
                                    dict(focus='10'), dict(focus='0'), dict(active='10')])
def test_no_input_without_one_drawn_active_focused_chooser(portal_x11, change):
    x, state, context = portal_x11
    x.active = '20'
    vars(x).update(change)
    ctx = context()
    wait = ctx.wait
    ctx.wait = lambda look, what, **kwargs: wait(look, what, timeout=0)
    with pytest.raises(RecipeFailed, match='accessible and drawn'):
        dialogs._ready(ctx, lambda: state, 'portal', 'save')
    assert ctx._current_window is None
    ctx.target.key.assert_not_called()
    assert ctx.click_drawn.called == (change == dict(active='10'))      # Budgie: in full view, with the keyboard still in put.gd


@pytest.mark.parametrize('change', [dict(drawn=0), dict(mapped=False), dict(stack='0xa'), dict(stack='0x14, 0xa'), dict(ids='20 21'),
                                    dict(cover=True, stack='0xa, 0x14, 0x15'), dict(active='30'), dict(hit='30')])
def test_no_click_on_a_file_window_that_is_not_in_full_view_before_its_program(portal_x11, change):
    x, state, context = portal_x11
    vars(x).update(change)
    ctx = context()
    wait = ctx.wait
    ctx.wait = lambda look, what, **kwargs: wait(look, what, timeout=0)
    with pytest.raises(RecipeFailed, match='accessible and drawn'):
        dialogs._ready(ctx, lambda: state, 'portal', 'save')
    ctx.click_drawn.assert_not_called()


def test_the_file_window_is_looked_at_once_more_right_before_the_click(portal_x11):
    x, state, context = portal_x11
    ctx, still = context(), []

    def click(px, py, head, there):
        still.append(there(None))
        x.hit = '30'        # something else came up there
        still.append(there(None))
        x.active = '20'
    ctx.click_drawn = click
    dialogs._ready(ctx, lambda: state, 'portal', 'save')
    assert still == [True, False]


@pytest.mark.parametrize('active', ['10', '20'])
@pytest.mark.parametrize('change', [dict(parent='0xb'), dict(parent=''), dict(owner=9), dict(pid=9)])
def test_a_matching_title_cannot_authorize_another_parent_or_backend(portal_x11, change, active):
    x, state, context = portal_x11
    x.active = active
    vars(x).update(change)
    ctx = context()
    with pytest.raises(RuntimeError, match='does not belong'):
        dialogs._ready(ctx, lambda: state, 'portal', 'save')
    assert ctx._current_window is None
    ctx.click_drawn.assert_not_called()


@pytest.mark.parametrize('change', [dict(parentWindow='x11:b'), dict(open=False), dict(operationId='another')])
def test_a_changed_request_stops_before_native_focus(portal_x11, change):
    x, state, context = portal_x11
    x.active = '20'
    ctx = context()
    inspect = Mock(side_effect=[state, dict(state, **change)])
    with pytest.raises(RecipeBlocked, match='request changed'):
        dialogs._ready(ctx, inspect, 'portal', 'save')
    assert ctx._current_window is None


class Folio:
    """Omarchy's file window as the pictures of 2026-12-23 show it: Return in the path field only goes to that place."""
    BUTTONS = {'folder': 'Choose', 'open': 'Open', 'save': 'Save'}

    def __init__(self, mode, *, there=('/r', '/r/Chosen folder', '/r/one.png'), button=True, tells=True):
        self.mode, self.there, self.button, self.tells = mode, there, button, tells
        self.path, self.place, self.name = None, '/home', 'Screen-Capture.png' if mode == 'save' else None
        self.on, self.open, self.chosen, self.log = 'name' if mode == 'save' else 'list', True, None, []
        self.profile = {'session': 'wayland', 'dialogs': {'portal_identity': {'pid': 7}, 'backends': {'portal': {
            'chooser': 'folio', 'location_keys': ['Ctrl+L'], 'accept_buttons': self.BUTTONS}}}}

    def keys(self, *keys):
        for key in keys:
            if key == 'Ctrl+L':
                self.on, self.path = 'path', ''
            elif key == 'Return':
                assert self.on == 'path', 'Return anywhere else would accept'
                if self.path in self.there:
                    self.place, self.path, self.on = self.path, None, 'list'

    def write(self, words):
        setattr(self, self.on, words)

    def accessible(self, query):
        if query.get('role') == 'push button':
            return [{'rect': [900, 600, 90, 36]}] if self.button and query['name'] == '*' + self.BUTTONS[self.mode] + '*' else []
        fields = [n for n in ({'text': self.path, 'rect': [40, 50, 800, 38]}, {'text': self.name, 'rect': [20, 600, 650, 38]}) if n['text'] is not None]
        if 'text' in query:
            return [n for n in fields if n['text'] == query['text'].rstrip('*')]
        if query.get('states') == {'editable': True}:
            return fields
        return [{'name': 'x'}] if self.tells and query.get('name') == self.place.rsplit('/', 1)[1] else []

    def geometry(self, _window):
        return {'x': 0, 'y': 0, 'width': 1000, 'height': 700}

    def click_at(self, x, y, head=0):
        self.log.append((x, y))
        if x < 700:
            self.on = 'name'
        else:
            self.open, self.chosen = False, self.place + '/' + self.name if self.mode == 'save' else self.place

    def wait(self, look, words, **_):
        if not (answer := look()):
            raise RecipeFailed('timeout: ' + words)
        return answer

    def blocked(self, words, **_):
        raise RecipeBlocked(words)

    def focus(self, *_, **__): pass
    def frame(self, *_, **__): pass
    def note(self, words): self.log.append(words)


@pytest.mark.parametrize('mode, path, clicks', [('folder', '/r/Chosen folder', [(945, 618)]), ('open', '/r/one.png', [(945, 618)]),
                                                ('save', '/r/new copy.png', [(345, 619), (945, 618)])])
def test_omarchys_file_window_takes_the_typed_place_only_with_its_button(monkeypatch, mode, path, clicks):
    monkeypatch.setattr(dialogs, 'enter_text', lambda ctx, words: ctx.write(words))
    ctx = Folio(mode)
    dialogs._input(ctx, 'portal', path, mode, lambda: {'open': ctx.open})
    assert (ctx.chosen, [at for at in ctx.log if isinstance(at, tuple)]) == (path, clicks)
    ctx = Folio(mode, tells=False)      # a dialog that names no places is still used, and the result is judged from what put.gd got
    dialogs._input(ctx, 'portal', path, mode, lambda: {'open': ctx.open})
    assert ctx.chosen == path


@pytest.mark.parametrize('how, words', [(dict(there=()), 'did not go to the typed place'), (dict(button=False), 'has no single button')])
def test_a_file_window_that_does_otherwise_stops_the_check(monkeypatch, how, words):
    monkeypatch.setattr(dialogs, 'enter_text', lambda ctx, words: ctx.write(words))
    for mode, path in (('folder', '/r/Chosen folder'), ('save', '/r/new copy.png')):
        ctx = Folio(mode, **how)
        with pytest.raises(RecipeBlocked, match=words):
            dialogs._input(ctx, 'portal', path, mode, lambda: {'open': ctx.open})
        assert ctx.open


def test_omarchys_profile_names_the_buttons_of_its_file_window():
    import json
    from pathlib import Path
    file = Path(dialogs.__file__).parents[1] / 'profiles/omarchy-hyprland-wayland.d/dialogs.json'
    portal = json.loads(file.read_text())['dialogs']['backends']['portal']
    assert portal['chooser'] == 'folio' and portal['accept_buttons'] == Folio.BUTTONS


def test_nixos_has_gtks_file_window_and_none_of_omarchys_buttons():
    from tools.lab.surface_driver.profiles import load_profile
    nixos, mint = (load_profile(name)['dialogs']['backends'] for name in ('nixos-hyprland-wayland', 'mint-cinnamon-x11'))
    # The same portal as on Mint (xdg-desktop-portal-gtk), but it opens on "Recent"; Mint's one other line is about X11.
    ways = ('geometry_accessible', 'folder_first_keys', 'folder_accept_keys')
    assert {key: value for key, value in nixos['portal'].items() if key not in ways} == {key: value for key, value in mint['portal'].items() if key not in ways}
    assert (nixos['portal']['folder_first_keys'], nixos['portal']['folder_accept_keys']) == (['Alt+Home'], [])
    assert 'accept_buttons' not in nixos['portal'] and nixos['fallback'] == mint['fallback']
    assert load_profile('omarchy-hyprland-wayland')['dialogs']['backends']['portal']['chooser'] == 'folio'


def test_gnomes_file_window_is_accepted_with_its_select_button_on_both_gnomes():
    # Return only marked the typed picture in GNOME's file window, and "Select" waited to be pressed (Fedora, 2026-12-23).
    from tools.lab.surface_driver.profiles import load_profile
    for name in ('ubuntu-gnome-wayland', 'fedora-gnome-wayland'):
        portal = load_profile(name)['dialogs']['backends']['portal']
        assert (portal['chooser'], portal['folder_accept_keys'], portal['open_accept_keys']) == ('gnome', ['Alt+S'], ['Alt+S'])


class Gtk(Folio):
    """GTK 3's file window for a folder (gtkfilechooserwidget.c 3.24): Select is off in "Recent" until a real folder is shown, and Return is Select."""
    def __init__(self, settings, *, recent):
        super().__init__('folder')
        self.profile['dialogs']['backends']['portal'] = settings
        self.place = None if recent else '/home'

    def keys(self, *keys):
        for key in keys:
            self.log.append(key)
            if key == 'Alt+Home':
                self.place, self.path, self.on = '/home', None, 'list'
            elif key == 'Ctrl+L':
                # Pressed in the field it takes the field away again.
                self.on, self.path = ('list', None) if self.on == 'path' else ('path', '')
            elif key == 'Return' and self.on == 'path' and self.place and self.path in self.there:
                self.open, self.chosen = False, self.path
            elif key == 'Alt+S':
                self.on = 'search'


@pytest.mark.parametrize('recent', [True, False])
def test_gtks_file_window_goes_to_a_real_place_before_a_folder_is_typed(monkeypatch, recent):
    from tools.lab.surface_driver.profiles import load_profile
    monkeypatch.setattr(dialogs, 'enter_text', lambda ctx, words: ctx.write(words))
    settings = load_profile('nixos-hyprland-wayland')['dialogs']['backends']['portal']
    ctx = Gtk(settings, recent=recent)
    dialogs._input(ctx, 'portal', '/r/Chosen folder', 'folder', lambda: {'open': ctx.open})
    assert ctx.chosen == '/r/Chosen folder' and 'Alt+S' not in ctx.log
    # What happened on 2026-12-23: from "Recent" nothing was chosen, and Alt+S opened the search.
    ctx = Gtk({**settings, 'folder_first_keys': [], 'folder_accept_keys': ['Alt+S']}, recent=recent)
    dialogs._input(ctx, 'portal', '/r/Chosen folder', 'folder', lambda: {'open': ctx.open})
    assert (ctx.chosen, ctx.on) == ((None, 'search') if recent else ('/r/Chosen folder', 'path'))
    # A folder that isn't there is not chosen, and the caller sees the window still open.
    ctx = Gtk(settings, recent=recent)
    dialogs._input(ctx, 'portal', '/r/no such folder', 'folder', lambda: {'open': ctx.open})
    assert ctx.open and ctx.chosen is None


DESKTOPS, PUTGDS = {'role': 'dialog', 'owned': False, 'rect': [5, 5, 9, 9]}, {'role': 'dialog', 'owned': True, 'rect': None}


@pytest.mark.parametrize('nodes, right', [
    ([DESKTOPS, PUTGDS], True),                                         # Debian, NixOS and Omarchy, 2026-12-23
    ([DESKTOPS, dict(PUTGDS, rect=[1, 1, 9, 9])], False),               # both on the screen
    ([PUTGDS], False)])                                                 # put.gd's own one, in a place nobody can tell
def test_put_gds_window_that_is_never_drawn_is_not_the_dialog(monkeypatch, nodes, right):
    def expect(condition, words):
        if not condition:
            raise RecipeFailed(words)
    states = [{'open': True, 'backend': 'portal', 'title': 'T'}, {'open': False}]
    ctx = SimpleNamespace(view=lambda *_: None, expect=expect, frame=lambda *_: None, accessible=lambda query: nodes, wait=lambda look, words, **_: look() or expect(False, words),
                          call=lambda method, what: (states.pop(0) if len(states) > 1 else states[0]) if what['action'] == 'inspect' else None)

    class Seen(Exception):
        pass

    def look(ctx, breaks, whose, heals, **_):
        whose()
        raise Seen
    monkeypatch.setattr(dialogs.in_turn, 'look', look)
    monkeypatch.setattr(dialogs.in_turn, 'found', lambda ctx, **what: None)
    with pytest.raises(Seen if right else RecipeFailed):
        dialogs._whose(ctx, 'portal', {'folder': '/f'})


@pytest.mark.parametrize('kind, paste, mode, wrote', [
    ('toplevel-pixels', True, 'open', [('enter', '"/r/a.png"')]),     # Budgie, 2026-12-23 (#3303)
    ('toplevel-pixels', True, 'folder', [('enter', '"/r/a.png"')]),
    ('toplevel-pixels', False, 'save', [('type', '"/r/a.png"')]),
    ('kwin', True, 'open', [('enter', '/r/a.png')]),
    ('kwin', False, 'save', [('type', '!/r/a.png'), 'Home', 'Delete'])])     # Debian, the same day
def test_qts_list_of_files_does_not_lie_over_put_gds_own_file_window(monkeypatch, kind, paste, mode, wrote):
    did = []
    monkeypatch.setattr(dialogs, 'enter_text', lambda ctx, words: did.append(('enter', words)))
    monkeypatch.setattr(dialogs, '_frame', lambda *_: None)
    ctx = SimpleNamespace(profile={'compositor': {'kind': kind}, 'dialogs': {'backends': {'fallback': {}}}}, type_text=lambda words: did.append(('type', words)),
                          click=lambda *_, **__: None, keys=lambda *keys: did.extend(keys))
    dialogs._typed(ctx, 'fallback', '/r/a.png', mode, paste=paste)
    assert did == ['Ctrl+A', *wrote]
