"""Synthetic observations for the Omarchy diagnostics recipe. No desktop or recognizer."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from PIL import Image
import pytest

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import probe
from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.recipes import tray


FAILURE = 'Local save failed'
SAVE = ['save-diagnostics', 'Save diagnostics for this upload']
SHOW = ['show-in-folder', 'Show in folder']


class Desktop(Context):
    desktop, package, host, placement, destination = 'omarchy-hyprland-wayland', 'arch', 'container', 'native', 'local'
    _notification_server, now = ':1.7', 100.
    writable = red = deleted = False

    def __init__(self):
        self.recipe = SimpleNamespace(name='tray.diagnostics_not_saved')
        self.profile = json.loads((Path(probe.__file__).parent / 'profiles' / (self.desktop + '.json')).read_text())
        self.target = self
        self.rows, self.clicks, self.notes, self.drawn, self.order = [], [], [], [], []
        self.note = self.notes.append
        self.before = self.after = lambda: None
        self.image = Image.new('RGB', (800, 600))

    def wait(self, predicate, what, timeout=10):
        if result := predicate():
            return result
        raise RecipeFailed('timeout: ' + what)

    def capture_image(self, head):
        return self.image.copy()

    def notifications(self):
        return deepcopy(self.rows)

    def clear_screen(self):
        self.image.paste(0, (0, 0, 800, 600))

    def accessible(self, selector):
        return []

    def sleep(self, seconds):
        self.now += seconds

    def _probe(self, name, query):
        assert name == 'quickshell_card' and query['server'] == self._notification_server
        self.order.append(query['count'])
        if query['count']:
            assert query['box'] == [415, 31, 380, 99]
        return {'pid': 77, 'start': '1042'}

    def send(self, summary, actions=()):
        self.now += .1
        self.rows.append(dict(summary=summary, actions=list(actions), id=len(self.rows) + 1,
                              at=self.now, sender=':1.4', server=':1.7', replaces_id=0,
                              action_events=[], close_calls=[], closed=None))
        self.image.paste((26, 27, 38), (415, 31, 795, 130))

    def call(self, method, params=None):
        if method == 'ui.snapshot':
            return {'diagnostics': {'shortcuts': {'bindings': {'clipboard': {'bound': True}}}}}
        if method == 'action.invoke':
            assert params == {'action': 'clipboard'}
            self.order.append('invoke')
            self.send(FAILURE, SAVE)
        else:
            assert method == 'ui.show'

    def keys(self, chord):
        assert chord == tray.CHORDS['clipboard']
        self.order.append('keys')
        self.send(FAILURE, SAVE)

    def click_drawn(self, x, y, head, still, button='left'):
        if button is None:
            self.order.append('away')
            return
        self.before()
        if not still(self.image.copy()):
            raise RecipeBlocked('target changed')
        row = self.rows[-1]
        action = row['actions'][0]
        self.clicks.append((row['id'], action, x, y))
        self.now += .1
        row['action_events'].append({'action': action, 'at': self.now})
        self.after()
        if action == SHOW[0]:
            assert self.deleted
            self.send('Show in folder failed')
        elif self.writable:
            self.send('Diagnostics saved', SHOW)
        else:
            self.send('Diagnostics not saved')

    def break_here(self):
        if self.red:
            tray._folder_open(self)

    def shell(self, script):
        if script.startswith('chmod 700'):
            self.writable = True
        elif script.startswith('set --'):
            assert self.writable and 'rm -- "$1"' in script
            self.deleted = True
        elif script.startswith('find '):
            self.order.append('no zip')
        else:
            assert script.startswith('mkdir -m 500')
        return {'returncode': 0, 'stdout': ''}


@pytest.fixture
def desktop(monkeypatch):
    ctx = Desktop()
    monkeypatch.setattr(tray, 'time', SimpleNamespace(time=lambda: ctx.now, monotonic=lambda: ctx.now, sleep=ctx.sleep))
    monkeypatch.setattr(tray, '_local', lambda *a, **kw: nullcontext('/synthetic'))
    monkeypatch.setattr(tray, '_patch', lambda *_: None)
    monkeypatch.setattr(tray, '_clipboard', lambda *_: None)
    monkeypatch.setattr(tray, '_recent', lambda *_: [])
    monkeypatch.setattr(tray, '_new_operation', lambda *_: {'state': 'failed'})
    monkeypatch.setattr(tray, '_settled', lambda _, op: op)
    monkeypatch.setattr(tray, '_frame', lambda *_: None)
    monkeypatch.setattr(tray, '_drawn_notice', lambda _, row: ctx.drawn.append(row['summary']))
    monkeypatch.setattr(tray, '_click_unreported', lambda *_: None)
    monkeypatch.setattr(tray.in_turn, 'picture', lambda *_: None)
    monkeypatch.setattr(tray, '_ocr', lambda *a, **kw: [
        {'text': ctx.rows[-1]['summary'], 'rect': [30, 10, 120, 14]},
        {'text': ctx.rows[-1]['actions'][1], 'rect': [24, 68, 230, 16]}])
    return ctx


def test_three_guarded_click_requests_and_both_warnings(desktop):
    tray.diagnostics_not_saved(desktop)
    assert desktop.order == ['away', 'away', 0, 'keys', 1, 'no zip', 'away', 'away', 0, 'invoke', 1, 'away', 'away', 1]
    assert desktop.clicks == [(1, SAVE[0], 554, 107), (3, SAVE[0], 554, 107), (4, SHOW[0], 554, 107)]
    assert desktop.drawn == ['Diagnostics not saved', 'Show in folder failed']
    assert sum('identified at' in note for note in desktop.notes) == 5
    for stage in ('card at', 'dispatch at', 'input completed at'):
        assert sum(stage in note for note in desktop.notes) == 3


def test_opening_the_folder_in_the_red_run_still_loses_the_warning(desktop):
    desktop.red = True
    with pytest.raises(RecipeFailed, match='Diagnostics not saved'):
        tray.diagnostics_not_saved(desktop)
    assert desktop.writable and len(desktop.clicks) == 1 and not desktop.drawn


@pytest.mark.parametrize('fault', ['unexpected zip', 'missing created zip', 'operation completed'])
def test_a_click_and_a_warning_alone_do_not_prove_the_effect(desktop, monkeypatch, fault):
    original = desktop.shell

    def shell(script):
        if fault == 'unexpected zip' and script.startswith('find '):
            return {'returncode': 0, 'stdout': 'synthetic.zip'}
        if fault == 'missing created zip' and script.startswith('set --'):
            return {'returncode': 1, 'stdout': ''}
        return original(script)

    desktop.shell = shell
    if fault == 'operation completed':
        monkeypatch.setattr(tray, '_settled', lambda *_: {'state': 'completed'})
    with pytest.raises(RecipeFailed):
        tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == (2 if fault == 'missing created zip' else 1)
    assert desktop.drawn == ['Diagnostics not saved']


@pytest.mark.parametrize('field', ['desktop', 'package', 'host', 'placement', 'destination'])
def test_no_other_lane(desktop, field):
    setattr(desktop, field, 'other')
    assert not tray._omarchy_diagnostics(desktop)


@pytest.mark.parametrize('fault', ['recipe', 'daemon', 'compositor', 'session'])
def test_no_other_recipe_or_session(desktop, fault):
    if fault == 'recipe':
        desktop.recipe.name = 'tray.save_diagnostics'
    elif fault == 'daemon':
        desktop.profile['notification_server'] = 'mako'
    elif fault == 'compositor':
        desktop.profile['compositor']['kind'] = 'other'
    else:
        desktop.profile['session'] = 'x11'
    assert not tray._omarchy_diagnostics(desktop)


@pytest.mark.parametrize('offered', [[], SAVE[:1], SHOW, SAVE + SAVE, ['other', SAVE[1]] + SAVE])
def test_the_offered_key_and_label_must_be_one_pair(desktop, offered):
    cards = tray._DiagnosticsCards(desktop)
    cards.arm()
    desktop.send(FAILURE, offered)
    with pytest.raises(RecipeBlocked, match='uniquely offer'):
        cards.click(cards.notice(FAILURE), SAVE[0])
    assert not desktop.clicks


@pytest.mark.parametrize('change', [{'id': 1}, {'replaces_id': 1}, {'server': ':1.8'}, {'sender': ''}])
def test_prior_generation_cannot_supply_the_new_notice(desktop, change):
    desktop.send(FAILURE, SAVE)
    desktop.now += 1
    cards = tray._DiagnosticsCards(desktop)
    cards.arm()
    desktop.send(FAILURE, SAVE)
    desktop.rows[-1].update(change)
    with pytest.raises(RecipeBlocked, match='generation or owner'):
        cards.notice(FAILURE)


@pytest.mark.parametrize('change', [
    {'at': 101}, {'server': ':1.8'}, {'sender': ':1.15'}, {'id': 9}, {'actions': SHOW},
    {'close_calls': [{'at': 100.1}]}, {'action_events': [{'action': SAVE[0], 'at': 100.1}]},
    {'closed': {'reason': 1, 'at': 101}}, {'closed': {'reason': 'replaced', 'at': 101}}])
def test_generation_rechecked_after_recognition(desktop, change):
    desktop.before = lambda: desktop.rows[0].update(change)
    with pytest.raises(RecipeBlocked):
        tray.diagnostics_not_saved(desktop)
    assert not desktop.clicks


@pytest.mark.parametrize('fault', ['expired', 'covered', 'duplicate', 'stale', 'wrong label', 'wrong title', 'ambiguous', 'stop'])
def test_no_input_to_an_unverified_card(desktop, monkeypatch, fault):
    if fault == 'expired':
        desktop.before = lambda: setattr(desktop, 'now', desktop.now + 6)
    elif fault == 'covered':
        desktop.before = lambda: desktop.image.putpixel((554, 107), (0, 0, 0))
    elif fault == 'duplicate':
        desktop.before = lambda: desktop.send(FAILURE, SAVE)
    elif fault == 'stale':
        desktop.image.paste((26, 27, 38), (415, 31, 795, 130))
    else:
        original = tray._ocr

        def faulty(*a, **kw):
            if fault == 'stop':
                raise Stopped('stop')
            lines = original(*a, **kw)
            if fault == 'ambiguous':
                return lines + lines[1:]
            lines[int(fault == 'wrong label')]['text'] += ' extra'
            return lines
        monkeypatch.setattr(tray, '_ocr', faulty)
    with pytest.raises(Stopped if fault == 'stop' else RecipeBlocked):
        tray.diagnostics_not_saved(desktop)
    assert not desktop.clicks


@pytest.mark.parametrize('event', [[], [{'at': 90, 'action': SAVE[0]}], [{'at': 101, 'action': 'default'}]])
def test_only_the_new_exact_signal_counts(desktop, event):
    desktop.after = lambda: desktop.rows[0].update(action_events=event)
    with pytest.raises(RecipeFailed):
        tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == 1 and not desktop.drawn


def test_a_recycled_id_cannot_supply_the_action_after_input(desktop):
    desktop.after = lambda: desktop.rows[0].update(sender=':1.99')
    with pytest.raises(RecipeBlocked, match='generation'):
        tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == 1 and not desktop.drawn


def duplicate(rows, identity, at):
    events = next(row['action_events'] for row in rows if row['id'] == identity)
    events.append(dict(events[0], at=at))


@pytest.mark.parametrize('click', [1, 2, 3])
def test_duplicate_arrives_on_the_next_monitor_read(desktop, click):
    read = desktop.notifications

    def notifications():
        rows = read()
        if len(desktop.clicks) == click:
            # This snapshot has one signal. The next read sees both.
            desktop.notifications = read
            duplicate(desktop.rows, desktop.clicks[-1][0], desktop.now)
        return rows

    desktop.notifications = notifications
    with pytest.raises(RecipeFailed, match='ActionInvoked'):
        tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == click
    assert desktop.drawn == ([] if click == 1 else ['Diagnostics not saved'])
    assert desktop.deleted == (click == 3)


def test_duplicate_while_clearing_the_warning_stops_before_retry_setup(desktop):
    desktop.clear_screen = lambda: duplicate(desktop.rows, desktop.clicks[0][0], desktop.now)
    with pytest.raises(RecipeFailed, match='ActionInvoked'):
        tray.diagnostics_not_saved(desktop)
    assert desktop.drawn == ['Diagnostics not saved'] and not desktop.writable


@pytest.mark.parametrize('click', [1, 2, 3])
def test_final_confirmation_catches_a_buffered_duplicate_for_any_click(desktop, monkeypatch, click):
    read = desktop.notifications
    framed = None

    def frame(ctx, label):
        nonlocal framed
        if label == 'show-in-folder-failed':
            framed = ctx.now

    def notifications():
        rows = read()
        if framed is not None and desktop.now - framed >= .05:
            duplicate(rows, desktop.clicks[click - 1][0], framed)
        return rows

    monkeypatch.setattr(tray, '_frame', frame)
    desktop.notifications = notifications
    with pytest.raises(RecipeFailed, match='ActionInvoked'):
        tray.diagnostics_not_saved(desktop)
    assert desktop.drawn == ['Diagnostics not saved', 'Show in folder failed']


@pytest.mark.parametrize('fault', ['generation', 'timestamp', 'missing'])
def test_recheck_the_first_save_before_dispatching_the_retry(desktop, fault):
    def before():
        if len(desktop.clicks) == 1:
            row = desktop.rows[0]
            if fault == 'generation':
                row['sender'] = ':1.99'
            elif fault == 'timestamp':
                row['action_events'][0]['at'] = desktop.now
            else:
                row['action_events'].clear()

    desktop.before = before
    with pytest.raises(RecipeBlocked if fault == 'generation' else RecipeFailed, match='generation|ActionInvoked'):
        tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == 1


def test_closing_an_already_clicked_card_preserves_its_signal(desktop):
    clear = desktop.clear_screen

    def clear_screen():
        desktop.rows[0].update(closed={'reason': 2, 'at': desktop.now})
        clear()

    desktop.clear_screen = clear_screen
    tray.diagnostics_not_saved(desktop)
    assert len(desktop.clicks) == 3


@pytest.mark.parametrize('fault', [None, 'owner', 'count', 'pid', 'scale', 'clip', 'cover'])
def test_live_daemon_owns_the_whole_card(monkeypatch, fault):
    daemon = SimpleNamespace(GetNameOwner=lambda *_a, **_k: ':1.8' if fault == 'owner' else ':1.7',
                             GetConnectionUnixProcessID=lambda *_a, **_k: 77)
    monkeypatch.setitem(sys.modules, 'dbus', SimpleNamespace(
        SessionBus=lambda: SimpleNamespace(get_object=lambda *_: None), Interface=lambda *_: daemon))
    monkeypatch.setattr(probe, 'notifier_process', lambda pid: '1042')
    monkeypatch.setattr(probe, 'process_name', lambda pid: 'quickshell')
    monkeypatch.setattr(probe, 'quickshell_cards', lambda limit: 2 if fault == 'count' else 1)
    layer = dict(address='0x12', namespace='omarchy-notifications', pid=78 if fault == 'pid' else 77,
                 x=401, y=0, w=300 if fault == 'clip' else 399, h=600)
    layers = [layer] + ([dict(layer, address='0x13', namespace='other')] if fault == 'cover' else [])
    replies = {'monitors': [dict(x=0, y=0, scale=2 if fault == 'scale' else 1, transform=0, width=800, height=600)],
               'layers': {'Virtual-1': {'levels': {'3': layers}}}}
    monkeypatch.setattr(probe, 'hyprland_json', replies.__getitem__)
    query = dict(server=':1.7', count=1, size=[800, 600], box=[415, 31, 380, 99])
    if fault:
        with pytest.raises(RuntimeError):
            probe.quickshell_card(query)
    else:
        assert probe.quickshell_card(query) == {'pid': 77, 'start': '1042'}
