"""What the Recording part of Settings does to the next recording: its frame rate, its microphone and a ring at each click.

Everything is chosen in Settings and recorded with the button in put.gd's window, as a person does. Settings are looked at only to know that they were
saved: what is judged is the saved file. Both microphones are simulated ones (recording_sound.py); the system's own says nothing.
"""
from __future__ import annotations

import json
import shlex
import time

from tools.lab.surface_driver.api import DriverFailed, recipe
from tools.lab.surface_driver.fixtures import consent, recordings
from . import in_turn, settings
from .history import _click_history_node, _command_control, _open, _window_buttons_ready
from .recording_sound import Microphone, _on, _click as _click_microphone
from .selectors import RECORDS, _bar_click, _call, _cancel_record, _choose, _env, _focus_selector, _inspect, _local, _state

CLICKS = 3
FAST = 40       # pictures a second that the desktop itself has to draw: from fewer, no file can show more than 30
SPOT = (160, 176)       # in the middle of the pattern's flat bright panel, where nothing moves
OLD = {'preferences': {'recordingFrameRate': 30, 'recordingMicrophoneDevice': '', 'recordingClickHighlights': False}}
# The saved file, read without put.gd: how often its picture changes, how much of it has the tone, and when something is drawn round the clicked place.
# A ring stands for less than half a second. What stays, as the mouse pointer does, is not counted.
FACTS = r"""
import json,sys
sys.path.insert(0,sys.argv[1])
import clips
path=sys.argv[2]
tracks,numbers,drawn,end=clips.container(path)[4],set(),[],0
for start,length,picture in clips.video_frames(path):
    numbers.add(picture.counter())
    end=start+length
    row=lambda y:picture.strip(110,y,100)
    drawn.append([start,sum(level<225 for y in range(126,227) for level in row(y))/picture.sx])
rests=sorted(count for start,count in drawn if start>drawn[-1][0]*.3)
rests=rests[len(rests)//4]
rings=[]
for start,count in drawn:
    if count>rests+60:
        if not rings or start-rings[-1][1]>300:rings.append([start,start,0])
        rings[-1][1:]=[start,max(rings[-1][2],round(count-rests))]
facts={'seconds':round(end/1000,2),'different pictures a second':round(len(numbers)/end*1000,1),'sound tracks':tracks,
       'rings':[{'at second':round(a/1000,2),'seconds':round((b-a)/1000,2),'points':n} for a,b,n in rings]}
if tracks:
    levels=clips.sound(path)['kept']
    facts['share with the tone']=round(sum(level>.01 for level in levels)/max(1,len(levels)),2)
print(json.dumps(facts))
"""
# What the saved file has to show, by the setting that does it.
SHOWS = {
    'capture.recording-rate': ('the saved file shows more pictures a second than 30', lambda facts: facts['different pictures a second'] > 36),
    'capture.recording-microphone': ('the saved file has the sound of the chosen microphone', lambda facts: facts.get('share with the tone', 0) >= .9),
    'capture.click-rings': ('the saved file shows a ring at each of the three clicks',
                            lambda facts: len(facts['rings']) == CLICKS and all(ring['seconds'] < 1.2 for ring in facts['rings'])),
}
SILENT = 'without Include microphone the saved copy has no sound'


def _by_button(ctx):
    """Record screen in put.gd's window, then an area drawn with the mouse. Only this way asks for what Settings say; a program says itself what it wants."""
    target, portal = {'kind': 'region'}, getattr(ctx, '_selectors_consent', None)
    if portal:
        portal[0].initialize()
        watch = consent.start(portal[0], target=target, capabilities=_call(ctx, 'recording.capabilities'))
    _open(ctx)
    _window_buttons_ready(ctx)
    ctx.before_recording()
    _click_history_node(ctx, _command_control('record'))
    rid = ctx.wait(lambda: _call(ctx, 'recording.capabilities').get('active'), 'Record screen begins a recording')
    if portal:
        portal[1][rid] = watch
    ctx.wait(lambda: _inspect(ctx, rid).get('selecting'), 'the area can be chosen')
    _focus_selector(ctx, 'recsel')
    _choose(ctx, rid, _env(ctx)['rect'])
    return rid


def _facts(ctx, path):
    reply = ctx.shell('python3 -c ' + ' '.join(map(shlex.quote, (FACTS, ctx._fixture_manager.scope.root, path))), timeout=120)
    if reply['returncode']:
        ctx.blocked('the saved file could not be read: ' + (reply['stderr'] or '').strip()[-160:])
    return json.loads(reply['stdout'])


def _copy(ctx, rid, name):
    path = _env(ctx)['output_dir'] + '/' + name + '.mp4'
    _call(ctx, 'recording.saveCopy', {'id': rid, 'path': path})
    ended = ctx.wait(lambda: e if (e := _inspect(ctx, rid).get('lastExport')) and e.get('path') == path and e['status'] != 'exporting' else None, 'the copy is written', timeout=120)
    ctx.expect(ended['status'] == 'saved', 'the copy is saved')
    return _facts(ctx, path)


@recipe('capture.recording-rate', 'capture.recording-microphone', 'capture.click-rings', 'review.include-microphone',
        needs=RECORDS + ('private-sound',), timeout=600, red=in_turn.red)
@in_turn.check
def used(ctx):
    """60 frames per second, another microphone than the system's and a ring at each click, chosen in Settings: the next recording has all three, and
    Include microphone in the review window leaves the sound out of the copy. Red: put.gd records with the settings from before; the box stays ticked."""
    Microphone(ctx)
    other, now = Microphone(ctx, default=False), {}
    settings.opened(ctx, 1, fixture='app-profile')
    devices = _call(ctx, 'recording.microphones')['devices']
    ctx.expect(other.source in [device['id'] for device in devices], 'put.gd lists the microphone that is not the default one')
    ctx.focus('settings', raise_window=True)
    settings.choose(ctx, 'recordingFrameRate', 1)
    settings.saved(ctx, 'preferences.recordingFrameRate', 60, 1)
    settings.choose(ctx, 'recordingMicrophoneDevice', 1 + [device['id'] for device in devices].index(other.source))
    settings.saved(ctx, 'preferences.recordingMicrophoneDevice', other.source, 1)
    settings.live_click(ctx, 'recordingClickHighlights')
    settings.saved(ctx, 'preferences.recordingClickHighlights', True, 1)
    settings.frame(ctx, 'chosen', 1)
    new = {'preferences': {'recordingFrameRate': 60, 'recordingMicrophoneDevice': other.source, 'recordingClickHighlights': True}}
    # The first seconds of the pattern, before a window lay over it, or the next ones where a slow start spoiled those.
    drawn = max(recordings.drawn(ctx, .5, 2), recordings.drawn(ctx, 2, 4))
    if drawn < FAST:
        ctx.blocked('this desktop draws the pattern only %s times a second, also with nothing recording: too slow to tell 60 frames per second from 30' % drawn)
    ctx.note('the desktop drew the pattern %s times a second before anything was recorded' % drawn)
    x, y = (round(_env(ctx)['rect'][i] + SPOT[i]) for i in (0, 1))

    def record(name):
        if rid := now.get('id'):
            _cancel_record(ctx, rid)
            ctx.wait(lambda: _call(ctx, 'recording.capabilities').get('active') != rid, 'the last recording is gone')
        rid = now['id'] = _by_button(ctx)
        if not _on(ctx, rid):       # put.gd remembers the box from the last recording
            _click_microphone(ctx)
        ctx.wait(lambda: _on(ctx, rid), 'the box Microphone is ticked')
        recordings.whole_again(ctx)     # Hyprland takes the pattern out of the full screen when a window of put.gd's opens
        other.play()
        _bar_click(ctx, 'record', window='bar-ready')
        _state(ctx, rid, 'recording')
        try:
            ctx.focus('trayFixture', raise_window=True)     # the page that is recorded
        except DriverFailed as error:
            # On KDE the recording's own controls keep the keyboard. The clicks need only the page under them, and each click looks at that itself.
            if not str(error).startswith("input target 'trayFixture' is obscured by 'putgd-record'"):
                raise
        time.sleep(1.5)
        for _ in range(CLICKS):
            ctx.click_at(x, y)
            time.sleep(1.5)
        _bar_click(ctx, 'stop', window='bar-recording')
        _state(ctx, rid, 'reviewing')
        other.quiet()
        now['facts'] = _copy(ctx, rid, name)

    def shown(name):
        shows, holds = SHOWS[name]

        def seen():
            in_turn.found(ctx, the_saved_file=now['facts'])
            ctx.expect(holds(now['facts']), shows)
        return seen
    with _local(ctx):
        try:
            if ctx.red:     # one recording with all three settings as they were: each test has to miss its own
                settings.patch(ctx, OLD)
                record('before')
                settings.patch(ctx, new)
            else:
                record('after')
            for name, (shows, _) in SHOWS.items():
                in_turn.look(ctx, lambda: None, shown(name), shows=shows, names=[name])
            if ctx.red:
                record('after')
                for name in SHOWS:
                    shown(name)()
            ctx.view('recording.review', {'id': now['id'], 'action': 'inspect'})

            def left_out():
                facts = _copy(ctx, now['id'], 'copy-%d' % len(ctx.frames))
                in_turn.found(ctx, the_copy=facts)
                ctx.frame('review')
                ctx.expect(facts['sound tracks'] == 0, SILENT)
            # Mint's Qt keeps the names of the controls to itself, so there the box is found by what it says.
            box = 'text:Include microphone' if ctx.profile.get('at_spi', {}).get('object_names') is False else 'reviewAudioCheck'
            in_turn.act(ctx, lambda: ctx.click(box, window='review'), left_out, shows=SILENT, names=['review.include-microphone'])
        finally:
            if active := _call(ctx, 'recording.capabilities', cleanup=True).get('active'):
                _cancel_record(ctx, active)
            other.quiet()
    in_turn.end(ctx)
