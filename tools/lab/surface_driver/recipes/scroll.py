"""Scrolling capture of a page this run opened, judged by the image put.gd saved."""
from __future__ import annotations

from difflib import SequenceMatcher
import functools
import json
import re
import time

from tools.lab.surface_driver import api, leftovers
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures.scroll import BURSTS
from tools.lab.surface_driver.fixtures.scroll_ruler import BITS

HANDS = {"by hand": "user", "auto-scroll": "putgd"}


def drop_rows(ctx):
    """The page itself loses three rows, just below what was on the screen so far."""
    s = ctx.fixture("scroll")
    first = round((s.state()["high"] + s.spec["height"]) / s.state().get("row", 40)) + 5
    s.page("drop", rows=[first, first + 1, first + 2])
    time.sleep(2)   # a browser that also serves the desktop's accessibility redraws late after a change


def repeat_rows(ctx):
    """The page itself shows four rows twice."""
    ctx.fixture("scroll").page("repeat", rows=[41, 42, 43, 44])


def cover_header(ctx):
    """Something hides the page's fixed header."""
    ctx.fixture("scroll").page("cover", rect=[200, 120, 1000, 40])


def cut_paragraph(ctx):
    """A paragraph half-way down, one the capture has to show, is gone from the page."""
    s = ctx.fixture("scroll")
    s.page("cut", x=s.spec["left"] + s.spec["width"] // 2)


def notices_stay(ctx):
    """Two notifications of another program, in put.gd's words, stay up during the capture: put.gd can't take those back.

    Two, because the lowest one can lie below the captured area. They outlast the capture: rows seen again without them would be right
    in the saved picture."""
    in_turn(ctx)
    s = ctx.fixture("scroll")
    sender = s.scope.launch(["python3", "-c", ANOTHER_PROGRAM, s.scope.root + "/sent"], name="another-program")
    s.take_back = lambda: s.scope.stop(sender)
    ctx.wait(lambda: ctx.shell("test -e " + s.scope.root + "/sent")["returncode"] == 0, "the other program has sent its notifications", timeout=15)


# GNOME lets nobody but the sender close a notification, so the sender stays until it is stopped, at the end of the run at the latest, and
# closes them. If nobody stops it, it does so by itself. Urgent ones stay where others leave after some seconds.
ANOTHER_PROGRAM = """import dbus,pathlib,signal,sys,time
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
bus=dbus.Interface(dbus.SessionBus().get_object("org.freedesktop.Notifications","/org/freedesktop/Notifications"),"org.freedesktop.Notifications")
sent=[]
try:
 for title in ("Scrolling capture stopped","Saved locally"):
  sent.append(bus.Notify("Another program",dbus.UInt32(0),"",title,"Stopped at 2,000 px. The page continues below.",
   dbus.Array([],signature="s"),dbus.Dictionary({"urgency":dbus.Byte(2)},signature="sv"),0))
 pathlib.Path(sys.argv[1]).touch()
 time.sleep(300)
finally:
 for one in sent:bus.CloseNotification(one)
"""


def one_at_a_time(ctx):
    """GNOME and Cinnamon show one banner at a time, and the next one waits behind it."""
    return str(ctx.profile.get("notifications", {}).get("accessible", {}).get("application", "")).startswith(("gnome-shell", "cinnamon"))


def in_turn(ctx):
    """The check itself breaks what it is about, one thing after the other, and each has to be missed."""
    ctx.fixture("scroll").missed = []


def recipe(*interactions, red=None, **more):
    """api.recipe; a red run is a failure only where the break is due: with in_turn that is tell(), after the last one."""
    register = api.recipe(*interactions, red=red, **more)
    if not red:
        return register

    def wrap(check):
        @functools.wraps(check)
        def run(ctx):
            try:
                check(ctx)
            except RecipeFailed as failure:
                if ctx.broken and not getattr(failure, "due", False):
                    raise RecipeBlocked("the red run stopped at something it did not break: " + str(failure)) from failure
                raise
        return register(run)
    return wrap


def freeze(ctx):
    """The page stops scrolling."""
    ctx.fixture("scroll").page("freeze")


def capture_again(ctx):
    """Another scrolling capture is still running."""
    s = ctx.fixture("scroll")
    s.again()
    s.begin("user")


def set_hotkeys(ctx, **chords):
    """The hotkeys of put.gd's settings (the run's own settings, not the person's); an empty one is taken away."""
    ctx.fixture("scroll").scope.patch({"actions": {action: {"shortcut": chord} for action, chord in chords.items()}})
    for action, chord in chords.items():
        ctx.wait(lambda: bool(hotkey(ctx, action)) == bool(chord), "the hotkey is bound on this desktop" if chord else "the hotkey is gone", timeout=15)


def stay_halfway(ctx):
    """The setting that starts a capture from the top of the page is off."""
    ctx.fixture("scroll").scope.patch({"preferences": {"scrollCaptureFromTop": False}})


def no_limit(ctx):
    """The height limit is far below the end of the page."""
    ctx.fixture("scroll").scope.patch({"preferences": {"scrollCaptureMaxHeight": 30000}})


def left_out(ctx):
    """The one click or command the check is about is not given."""
    ctx.fixture("scroll").left_out = True


def hand_lets_be(ctx):
    """The hand moves no mouse and presses no key where it should."""
    ctx.fixture("scroll").numb = ("nudge", "chord")


@recipe("scrollbar.user-scrolls", needs=("scroll",), checks=("scroll.by-hand",), red=in_turn, timeout=240)
def by_hand(ctx):
    s = ctx.fixture("scroll")
    s.open()
    s.begin("user")
    ctx.break_here()
    if s.missed is not None:      # rows go from each stretch: the wheel's, the keys', the scrollbar's and the touchpad's
        s.page("drop", rows=[30, 31, 32, 46, 47, 48, 62, 63, 64, 79, 80, 81])
    s.hand(["to", 700, 480], ["scroll", 800, BURSTS])
    s.picture("while the person scrolls")
    s.hand(["arrows", 1400])
    s.drag_scrollbar(1900, fastest=5)
    s.hand(["to", 700, 480], ["touchpad", 2500], ["scroll", "end", BURSTS])
    s.finish("done")
    s.expect_end(state="done", endReason="done", truncated=False, scrolledBy="user")
    untouched = lambda: ctx.expect(not s.injected(), "put.gd turned no wheel itself")
    untouched()
    if s.missed is None:
        return s.expect_rows()
    s.misses(s.expect_rows)
    s.again()
    s.begin("putgd")
    s.moves_past(300)
    s.misses(untouched)
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.auto",), red=in_turn, timeout=240)
def by_itself(ctx):
    s = ctx.fixture("scroll")
    s.open()
    ctx.break_here()
    if s.missed is not None:      # a whole and right picture of this page, but an older one
        s.begin("putgd")
        older, s.called = s.by_itself(), "earlier-capture"
        s.expect_rows()
        s.called = "saved"
        s.again()
    s.begin("putgd")
    s.picture("while put.gd scrolls")
    s.moves_past(600)
    if s.missed is not None:      # three rows go, far below: put.gd still gets to the end of the page
        s.page("drop", rows=[80, 81, 82])
    s.by_itself()
    s.expect_end(state="done", endReason="end_of_content", truncated=False, scrolledBy="putgd")
    if s.missed is None:
        return s.expect_rows()
    s.misses(s.expect_rows)
    s.view, s.called = older, "earlier-capture"
    s.misses(s.expect_rows)
    never_ends(s)
    s.tell()


def never_ends(s):
    """In a red run: put.gd turns the wheel, but the page no longer scrolls."""
    s.again()
    s.page("freeze")
    s.begin("putgd")
    s.by_itself()
    s.misses(lambda: s.expect_end(state="done"))
    s.misses(lambda: s.expect_end(endReason="end_of_content"))


@recipe("scrollbar.user-scrolls", needs=("scroll",), checks=("scroll.sticky",), red=cover_header, timeout=300)
def sticky(ctx):
    s = ctx.fixture("scroll")
    s.open(header=40, footer=40)
    outcomes = {}
    for name, driver in HANDS.items():
        if driver == "putgd" and s.kwin_software_cursor():
            if any(outcomes.values()):
                with s.due():
                    s.expect_all(outcomes, known=2819)
            ctx.note("by hand sticky capture passed before blocking auto-scroll on KWin < 6.5 software cursor")
            raise RecipeBlocked(
                "KWin before 6.5 without a hardware cursor paints put.gd's auto-scroll pointer into region screencasts over the sticky footer",
                issue=2831,
            )
        outcomes[name] = s.whole_page(driver)
        s.again()
    with s.due():
        s.expect_all(outcomes, known=2819)


@recipe(needs=("scroll",), checks=("scroll.back-and-down",), red=in_turn, timeout=240)
def back_and_forth(ctx):
    s = ctx.fixture("scroll")
    s.open()
    ctx.break_here()
    if s.missed is not None:      # rows go above the start and on the way down, and four on the way down again come twice
        s.page("drop", rows=[5, 6, 7, 60, 61, 62])
        s.page("repeat", rows=[85, 86, 87, 88])
    s.again(1200)
    s.begin("user")
    s.hand(["to", 700, 480], ["scroll", 2000, BURSTS], ["scroll", "start", BURSTS], ["scroll", "end", BURSTS], limit=150)
    s.finish("done")
    s.expect_end(state="done", endReason="done", truncated=False, scrolledBy="user")
    if s.missed is None:
        return s.expect_rows()
    s.misses(s.expect_rows)
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.from-halfway",), red=in_turn, timeout=300)
def from_the_top(ctx):
    s = ctx.fixture("scroll")
    s.open(settings={"scrollCaptureFromTop": True})
    ctx.break_here()

    def capture():
        s.again(1640)
        s.begin("putgd")
        s.by_itself()
        s.expect_end(state="done", endReason="end_of_content", topReached=None)  # only a missed top is written down
    if s.missed is None:
        capture()
        return s.expect_rows()
    stay_halfway(ctx)
    capture()
    s.misses(s.expect_rows)
    s.scope.patch({"preferences": {"scrollCaptureFromTop": True}})
    s.page("drop", rows=[80, 81, 82])
    capture()
    s.misses(s.expect_rows)
    never_ends(s)
    s.tell()


@recipe("scrollbar.mouse-pauses", needs=("scroll",), red=in_turn, timeout=300)
def handoff(ctx):
    midway(ctx)


@recipe(needs=("scroll",), checks=("scroll.auto-midway",), red=in_turn, timeout=300)
def auto_midway(ctx):
    midway(ctx)


def midway(ctx):
    """Auto-scroll turned on halfway, paused by the mouse, and turned on again."""
    s = ctx.fixture("scroll")
    s.open(rows=320)   # long enough that a fast desktop is still scrolling when the check looks
    s.begin("user")
    ctx.break_here()
    s.hand(["to", 700, 480], ["scroll", 500, BURSTS])
    if s.missed is not None:      # nobody has clicked Auto-scroll yet
        s.misses(lambda: s.until(lambda v: v.get("activity") == "autoScrolling", 3, "Auto-scroll on the bar takes over"))
    resuming(s)
    y = s.state()["y"]
    s.says(STATES["resuming"])
    time.sleep(1.5)
    s.expect(s.state()["y"] == y and not s.injected(), "Auto-scroll waits while the mouse still moves", f"the page went from {y} to {s.state()['y']} px")
    s.halt()   # the hand lets go of the mouse
    takes_over = lambda seconds=10: s.until(lambda v: v.get("activity") == "autoScrolling", seconds, "Auto-scroll on the bar takes over")
    takes_over()
    s.moves_past(s.state()["y"] + 500)
    paused = lambda seconds=5: s.until(lambda v: v.get("activity") == "paused", seconds, "moving the mouse pauses auto-scroll")
    if s.missed is not None:      # the mouse has not moved yet
        s.misses(lambda: paused(2))
    s.hand(["nudge", 90, 40])
    paused()
    if s.missed is not None:      # the bar says paused, and the page goes on all the same
        s.page("glide", on=True)
        s.misses(lambda: stands(s, "after the mouse moved"))
        s.page("glide", on=False)
    y = stands(s, "after the mouse moved")
    s.picture("paused by the mouse")
    tall = s.look()["height"]
    if s.missed is not None:      # the page goes on, but another one lies over it, so the capture gets none of its rows
        s.page("foreign", on=True)
    s.hand(["to", 700, 480], ["scroll", y + 600, BURSTS], lost_is_fine=s.missed is not None)
    now = s.state()["y"]
    s.expect(now >= y + 500, "the person scrolls the page on", f"it went from {y} to {now} px")
    follows = lambda: s.expect(s.look()["height"] >= tall + 500, "the capture follows the person from there", f"it went from {tall} to {s.view['height']} px")
    if s.missed is not None:
        s.misses(follows)
        s.picture("another page over it while the person scrolls on")
        s.finish("done")
        s.misses(s.expect_rows)
        s.page("foreign", on=False)
        s.again()                 # and once more, without the second click
        s.begin("user")
        s.hand(["to", 700, 480], ["scroll", 500, BURSTS])
        s.press("autoScroll")
        takes_over()
        s.hand(["nudge", 90, 40])
        paused()
        s.by_itself()
        s.misses(lambda: s.expect_end(state="done"))
        s.misses(lambda: s.expect_end(endReason="end_of_content"))
        s.tell()
    follows()
    s.press("autoScroll")
    s.by_itself()
    s.expect_end(state="done", endReason="end_of_content", scrolledBy="both")
    s.expect_rows()


@recipe("scrollbar.auto-scroll", needs=("scroll",), red=freeze, timeout=240)
def button_on_and_off(ctx):
    s = ctx.fixture("scroll")
    s.open(rows=160)
    s.begin("user")
    ctx.break_here()
    s.press("autoScroll")
    with s.due():
        s.moves_past(700)
        s.expect(s.look()["state"] == "capturing", "auto-scroll goes on")
    s.picture("Auto-scroll is on, and its button shows the pause sign")
    s.press("autoScroll")
    s.picture("just after the click on the pause sign")
    stands(s, "after its button was clicked again", known=2937)
    s.picture("Auto-scroll is off")


def resuming(s):
    """Auto-scroll clicked by a hand that goes on moving the mouse until ``halt``."""
    s.hand(["wiggle", 30], wait=False)
    s.press("autoScroll")
    s.until(lambda v: v.get("activity") == "resuming", 5, "Auto-scroll waits for the mouse")


def stands(s, when, known=None):
    """Nothing turns the page for a while; where it stands."""
    s.hand(["rest", .6])   # a page still glides to where the last turn sent it
    turned, y = len(s.injected()), s.state()["y"]
    s.hand(["rest", 2.5])
    s.expect(len(s.injected()) == turned and s.state()["y"] == y, "the page stands still " + when, f"it went from {y} to {s.state()['y']} px", known)
    return y


def lose(s, times):
    """The person scrolls into something else and back out, TIMES over."""
    for turn in range(times):
        s.hand(["scroll", 600 * (turn + 1), BURSTS])
        s.page("foreign", on=True)
        s.hand(["wheel", -2], lost_is_fine=True)
        s.until(lambda v: v.get("activity") == "lost", 10, "the capture says it lost the page")
        if not turn:
            s.picture("the page is lost")
        if not s.left_out:
            s.page("foreign", on=False)
        s.hand(["wheel", 2], lost_is_fine=True)
        s.until(lambda v: v.get("activity") == "following", 10, "the capture finds the page again")


@recipe(needs=("scroll",), checks=("scroll.lose-and-find",), red=in_turn, timeout=360)
def lost_and_found(ctx):
    s = ctx.fixture("scroll")
    s.open()
    ctx.break_here()

    def capture(times):
        s.begin("user")
        s.hand(["to", 700, 480])
        lose(s, times)
        s.hand(["scroll", "end", BURSTS])
        s.finish()

    def counted(times):
        s.expect_end(state="done", endReason="done", truncated=False, foundAgain=times)

    said = lambda words: f"Lost track of the page {words} while scrolling. Check the image for missing sections."
    noted = lambda words: s.expect(said(words) in str(s.view.get("note")), f"the capture notes it lost the page {words}", str(s.view.get("note")))
    told = lambda words, seconds=10: ctx.wait(lambda: any(said(words) in str(n.get("body")) for n in ctx.notifications()),
                                              f"a notification says it lost the page {words}", timeout=seconds)
    if s.missed is not None:
        capture(0)            # never lost
        for no in (lambda: counted(1), lambda: noted("once"), lambda: told("once", 5)):
            s.misses(no)
        s.again()
        s.left_out = True     # the page does not come back
        s.misses(lambda: capture(1))
        s.left_out = False
        s.page("foreign", on=False)
        dropped(s)
        s.page("drop", rows=[40, 41, 42])
        capture(1)
        for no in (s.expect_rows, lambda: counted(3), lambda: noted("3 times"), lambda: told("3 times", 5)):
            s.misses(no)
        s.tell()
    for times, words in ((1, "once"), (3, "3 times")):
        capture(times)
        counted(times)
        s.expect_rows()
        noted(words)
        told(words)
        s.again()


@recipe("scrollbar.user-scrolls", needs=("scroll",), checks=("scroll.jump-and-return",), red=repeat_rows, timeout=240)
def scrollbar_jump(ctx):
    s = ctx.fixture("scroll")
    s.open()
    s.begin("user")
    ctx.break_here()
    s.hand(["to", 700, 480], ["scroll", 700, BURSTS])
    was = s.state()["y"]
    s.drag_scrollbar(3000)
    try:
        s.until(lambda v: v.get("activity") == "lost", 10, "a jump far down loses the page")
    except RecipeFailed:
        s.finish("done")
        s.expect(False, "a jump far down loses the page", "it kept following; the saved picture: " + str(s.rows(height=s.state()["high"] + 720)), known=2829)
    s.says("Lost the page")
    s.picture("after the jump")
    s.drag_scrollbar(was)
    s.hand(["to", 700, 480], ["scroll", max(0, was - 200), BURSTS], lost_is_fine=True)
    s.until(lambda v: v.get("activity") == "following", 10, "the capture finds the page again")
    s.hand(["scroll", "end", BURSTS])
    s.finish("done")
    s.expect_end(state="done", endReason="done", truncated=False)
    with s.due():
        s.expect_rows(known=2872)


@recipe(needs=("scroll",), checks=("scroll.height-cap",), red=in_turn, timeout=240)
def height_limit(ctx):
    s = ctx.fixture("scroll")
    s.open(max_height=2000)
    ctx.break_here()
    stopped = lambda: s.expect_end(state="done", endReason="height_cap", truncated=True)
    first_part = lambda: s.expect_rows(height=2000)
    noted = lambda: s.expect(s.view.get("note") == "Stopped at 2,000 px. The page continues below.", "the capture says where it stopped",
                             str(s.view.get("note")))
    told = lambda: ctx.wait(lambda: any(n.get("summary") == "Scrolling capture stopped" for n in ctx.notifications()),
                            "a notification says the capture stopped", timeout=10)
    if s.missed is not None:
        no_limit(ctx)
        s.begin("putgd")
        s.by_itself()
        for seen in (stopped, first_part, noted, told):
            s.misses(seen)
        s.scope.patch({"preferences": {"scrollCaptureMaxHeight": 2000}})
        s.page("drop", rows=[20, 21, 22])      # in the part that is kept
        s.again()
    s.begin("putgd")
    s.by_itself()
    stopped()
    if s.missed is not None:
        s.misses(first_part)
        s.tell()
    noted()
    told()
    s.picture("the notification")
    first_part()


@recipe(needs=("scroll",), checks=("scroll.long-page",), red=in_turn, timeout=420)
def long_page(ctx):
    s = ctx.fixture("scroll")
    s.open("chrome", rows=700)
    ctx.break_here()
    if s.missed is not None:
        s.page("drop", rows=[600, 601, 602])
    s.begin("putgd")
    s.by_itself(limit=240)
    s.expect_end(state="done", endReason="end_of_content")
    if s.missed is None:
        return s.expect_rows()
    s.misses(s.expect_rows)
    never_ends(s)
    s.tell()


STATES = {"waiting": "Scroll the page", "following": "Following", "autoScrolling": "Auto-scrolling",
          "paused": "Paused (mouse moved)", "lost": "Lost the page",
          "resuming": "Auto-scroll in a moment…", "scrollingToTop": "Scrolling to the top"}
ENDED = ("done", "failed", "cancelled")
# Rows of the page in the checks that go through STATES. put.gd was up 700 of them in the seconds between seeing it on its way and the mouse
# (a guest of Aurora's, 2026-12-23), and the last state could not be tried.
WAY_UP = 1500


def reach(s, state, shown=None):
    """Bring a new capture into one state of the bar. SHOWN is called there instead of taking a picture as evidence."""
    to_top = state == "scrollingToTop"
    s.scope.patch({"preferences": {"scrollCaptureFromTop": to_top}})
    s.again(s.state()["max"] if to_top else 0)
    if state in ("waiting", "following", "lost", "resuming"):
        s.begin("user")
        if state != "waiting":
            s.hand(["to", 700, 480], ["scroll", 700, BURSTS])
        if state == "resuming":
            resuming(s)
        s.seen_to = s.state()["y"] + 720      # nothing behind another page can get into the picture
        if state == "lost":
            s.page("foreign", on=True)
            s.hand(["wheel", -2], lost_is_fine=True)
    else:
        s.begin("putgd")
        if not to_top:
            s.moves_past(500)
        if state == "paused":
            s.hand(["nudge", 90, 40])
    s.until(lambda v: v.get("activity") == state, 10, "the capture reaches the state " + state)
    if shown:
        shown()
    else:
        s.picture("the bar when " + state)
    if to_top:      # a mouse on its way to a button stops the page first; it has to be before the page is at its top
        s.hand(["nudge", 90, 40])
        s.until(lambda v: v.get("activity") == "paused", 5, "the mouse stops the way to the top")
        if not s.state()["y"]:
            s.ctx.blocked("the page was at its top before the mouse moved")


def still_running(s):
    """In a red run: what has to be gone after the end is still there."""
    if s.missed is not None:
        s.window_left()
        reach(s, "following")
        s.not_over()
        dropped(s)


def let_go(s, state):
    """The page and the mouse as they were before this state."""
    if state == "lost":
        s.page("foreign", on=False)
    if state == "resuming":
        s.halt()


# The states whose words are read. put.gd rests the mouse on these words while it scrolls by itself and on the way to the top
# (ScrollCapture::placeRest), so nobody can read all of them then. "Saving…" stands only while the picture is written.
READ = ("waiting", "following", "paused", "lost", "resuming")


class Bar:
    """A picture of the capture's bar in STATE, taken once the bar has had time to be drawn, and the heights the capture had around it."""

    def __init__(self, s, state):
        if state in ("waiting", "paused"):      # in the others the mouse is on the page already, or on the button that it pressed
            s.hand(["to", 700, 480])      # on the page, off the words
        low = s.look().get("height") or 0
        time.sleep(.7)
        self.image = s.ctx.target.capture_image().convert("RGB")
        s.keep("the bar when " + state, self.image)
        self.heights = low, s.look().get("height") or 0
        if s.view.get("activity") != state:
            s.ctx.blocked(f"the capture left the state {state} while the picture of its bar was taken")


def bar_reads(s, image):
    """The lines of words on the capture's bar in IMAGE, a picture of the screen, as a person reads them left of the buttons."""
    from . import tray
    places, scale = s.buttons(), s._on_picture()
    x, y, _, h = places["bar"]
    bar = image.crop([round(v * scale) for v in (x + 2, y + 2, places["autoScroll"][0] - 2, y + h - 2)])
    lines = [line["text"] for line in tray._ocr(s.ctx, tray._dark_on_light(bar), 6)]
    s.ctx.note("the bar reads: " + " | ".join(lines))
    return lines


HEIGHT = re.compile(r"(\d[\d,. ]*) ?px", re.I)


def names_state(s, state, image):
    """The bar in IMAGE has the words of STATE and of no other. The height that it has beside them.

    The reader may take one letter for another, and the coloured dot before the words for a letter. No two states are that alike."""
    letters = lambda text: re.sub(r"[^a-z]", "", text.lower())
    lines = bar_reads(s, image)
    said = [letters(re.sub(r"^\S{1,2} ", "", HEIGHT.sub("", line))) for line in lines]
    named = [one for one, words in STATES.items() if any(SequenceMatcher(None, letters(words), line).ratio() >= .85 for line in said)]
    s.expect(named == [state], f"the bar reads {STATES[state]}", f"it reads {' | '.join(lines)!r}")
    height = HEIGHT.search(" ".join(lines))
    return int(re.sub(r"\D", "", height[1])) if height else None


def has_height(s, height, heights):
    """HEIGHT, read off the bar, is what the capture had when the picture was taken."""
    low, high = heights
    s.expect(height is not None and low <= height <= high, "the bar has the height so far", f"it has {height}, and the capture had {low} to {high} px")


@recipe("scrollbar.states", needs=("scroll",), red=in_turn, timeout=900)
def states(ctx):
    """The bar's words and the height so far, read in a picture of it, in each state of READ."""
    s = ctx.fixture("scroll")
    s.open(rows=WAY_UP)
    ctx.break_here()
    bars = []
    there = lambda state: reach(s, state, lambda: bars.append(Bar(s, state)))
    if s.missed is not None:
        there("following")
    for state in READ:
        if s.missed is not None:      # the capture before is still running, in another state
            s.misses(lambda: names_state(s, state, ctx.target.capture_image().convert("RGB")))
            s.finish()
        there(state)
        has_height(s, names_state(s, state, bars[-1].image), bars[-1].heights)
        let_go(s, state)
        if s.missed is None:
            s.finish()
    if s.missed is None:
        return ctx.expect(True, "the bar named each of these states and the height so far: " + ", ".join(STATES[state] for state in READ))
    s.finish()
    there("waiting")
    old = names_state(s, "waiting", bars[-1].image)
    s.hand(["to", 700, 480], ["scroll", 700, BURSTS])       # the bar as it was before the page was scrolled
    s.misses(lambda: has_height(s, old, (s.look().get("height") or 0,) * 2))
    s.finish()
    s.tell()


@recipe("scrollbar.done", needs=("scroll",), checks=("scroll.done",), red=in_turn, timeout=900)
def done_halfway(ctx):
    s = ctx.fixture("scroll")
    s.open(rows=WAY_UP)
    ctx.break_here()
    ends = lambda state, seconds=30: s.until(lambda v: v["state"] in ENDED, seconds, "Done ends the capture when " + state)
    outcomes = {}
    still_running(s)
    for state in STATES:
        reach(s, state)
        words = s.bar_says()
        if s.missed is not None:      # nobody has pressed Done yet
            s.misses(lambda: ends(state, 1))
        if s.look()["state"] == "capturing":
            s.press("done")
        ends(state)
        reason = "lost_track" if state == "lost" else "done"
        problems = [] if STATES[state] in words or state == "scrollingToTop" else [f"the bar said {words!r}"]
        problems += [] if s.view.get("endReason") == reason else [f"it ended {s.describe()} instead of {reason}"]
        if state == "scrollingToTop" and s.view["state"] == "done" and s.view.get("topReached") is not False:
            ctx.expect(not any(outcomes.values()), "each state before the way to the top ended as it should: " + str(outcomes))
            ctx.blocked("put.gd was at the top, perhaps on its way down again, before the mouse moved")
        s.called, now = "saved-when-" + state, s.state()["y"]
        # On the way to the top it is what is on the screen then. Otherwise everything down to where the page stands,
        # or stood when the page was lost.
        wanted = {"start": now, "height": 720} if state == "scrollingToTop" else {"height": s.seen_to if state == "lost" else now + 720}
        picture = s.saved()
        outcomes[state] = "; ".join(problems + s.read(picture, **wanted).problems)
        if s.missed is not None:      # the same picture without its last 500 px
            short = s.read(picture.crop((0, 0, picture.width, picture.height - 500)), **wanted)
            s.misses(lambda: ctx.expect(short.ok, f"the picture is right when {state} ({short})"))
        let_go(s, state)
        s.over()
    if s.missed is None:
        s.expect_all(outcomes)
        return ctx.expect(True, "the bar named each of these states; the last one is on its picture only, it says paused once the mouse has moved")
    ctx.expect(not any(outcomes.values()), "each of them ended as it should: " + str(outcomes))
    s.page("drop", rows=[5, 6, 7])
    reach(s, "following")
    s.press("done")
    s.called = "saved-without-three-rows"
    ends("following")
    s.misses(lambda: s.expect_rows(height=s.seen_to))
    reach(s, "following")
    ctx.call("scroll.cancel", {"id": s.id})
    ends("following")
    s.misses(lambda: s.expect_end(endReason="done"))
    s.misses(s.expect_rows)
    s.tell()


def pictures(ctx):
    """Every file in the save folder, and every picture put.gd has anywhere else in this run's own folders."""
    return set(ctx.fixture("scroll").scope.json('''import json
from pathlib import Path
seen = [p for p in Path(OUT).rglob('*') if p.is_file()]
seen += [p for d in Path(ROOT).rglob('putgd') if d.is_dir() for p in d.rglob('*')
         if p.is_file() and p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.part', '.tmp')]
print(json.dumps(sorted({str(p) for p in seen})))
'''.replace("OUT", repr(ctx.fixture("app-profile").output_dir)).replace("ROOT", repr(ctx.target.root))))


@recipe("scrollbar.cancel", needs=("scroll",), checks=("scroll.cancel",), red=in_turn, timeout=900)
def cancel(ctx):
    s = ctx.fixture("scroll")
    s.open(rows=WAY_UP)
    before = pictures(ctx)
    ctx.break_here()
    ends = lambda state, seconds=15: s.until(lambda v: v["state"] in ENDED, seconds, "Cancel ends the capture when " + state)

    def nothing_left(state):
        left, view, new = s.leftovers(), s.look(), pictures(ctx) - before
        with (ctx.out / "after-cancel.txt").open("a") as found:
            found.write(f"{state}: the capture is {view['state']}, pictures in History {left['history']}, files left {left['files']}, "
                        f"new in the save folder and among put.gd's pictures {len(new)}\n")
        return "; ".join(filter(None, [
            "" if view["state"] == "cancelled" else "it is " + s.describe(),
            f"History has {left['history']} pictures" if left["history"] else "",
            f"{left['files']} files were left behind" if left["files"] else "",
            f"{len(new)} new pictures, first {sorted(new)[0].rsplit('/', 1)[-1]}" if new else ""]))
    outcomes = {}
    still_running(s)
    for state in STATES:
        reach(s, state)
        if s.missed is not None:      # nobody has pressed Cancel yet
            s.misses(lambda: ends(state, 1))
            s.misses(lambda: ctx.expect(not s.leftovers()["files"], "no file is left when " + state))
        if s.look()["state"] == "capturing":
            s.press("cancel")
        ends(state)
        outcomes[state] = nothing_left(state)
        let_go(s, state)
        s.over()
    time.sleep(3)                     # one that is written late
    outcomes["three seconds after the last"] = nothing_left("three seconds after the last")
    wrong = [f"{name}: {problem}" for name, problem in outcomes.items() if problem]
    ctx.expect(not wrong, "; ".join(wrong) if wrong else "Cancel left no picture and no files when " + ", ".join(outcomes))
    if s.missed is None:
        return
    reach(s, "following")
    ctx.call("scroll.stop", {"id": s.id})
    ends("following")
    s.misses(lambda: s.expect_end(state="cancelled"))
    s.misses(lambda: ctx.expect(not s.leftovers()["history"], "no picture is in History"))
    saved = [path for path in pictures(ctx) - before if path.startswith(ctx.fixture("app-profile").output_dir + "/")]
    s.misses(lambda: ctx.expect(not saved, f"no picture is in the save folder ({len(saved)} new)"))
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.browsers",), red=in_turn, timeout=420)
def browsers(ctx):
    s = ctx.fixture("scroll")
    s.open("firefox")
    ctx.break_here()
    outcomes = {}
    for app in ("firefox", "chromium"):
        if app != s.app:
            s.show(app)
            s.settle()
        less(s)
        for name, driver in HANDS.items():
            s.called = f"saved-from-{app}-{name.replace(' ', '-')}"
            judged(s, outcomes, f"{app} {name}", s.whole_page(driver))
            s.again()
    s.expect_all(outcomes, known=2827) if s.missed is None else s.tell()


def less(s):
    """A red run's page lacks three rows from the start."""
    if s.missed is not None:
        s.page("drop", rows=[60, 61, 62])


def judged(s, outcomes, name, problem):
    """What is wrong with one case, for the end; a red run needs something wrong with each."""
    outcomes[name] = problem
    if s.missed is not None:
        s.misses(lambda: s.ctx.expect(not problem, f"every row is there once, {name}: {problem}"))


def end_unlike(picture, screen):
    """Where the end of a saved picture differs from the page's last screen, letters and all; empty when nowhere."""
    from PIL import ImageChops
    if picture.width != screen.width or picture.height < screen.height:
        return f"it is {picture.width} by {picture.height} px, and the screen {screen.width} by {screen.height}"
    top = picture.height - screen.height
    end = picture.convert("RGB").crop((0, top, *picture.size))
    for side in (end, screen := screen.convert("RGB")):
        # A line above the screen can reach a pixel into it. GTK draws that part only while the line itself is in sight.
        side.paste(0, (0, 0, side.width, 2))
    box = ImageChops.difference(end, screen).convert("L").point(lambda v: 255 * (v > 16)).getbbox()
    return f"from {box[0]},{top + box[1]} to {box[2]},{top + box[3]} px it is not what the page shows" if box else ""


def cut_letters(s, picture):
    """The damage of #3047, which the bars don't show: the lower half of the last line's letters is gone."""
    layout, worn = s.layout(), picture.copy()
    bottom = picture.height - round(s.state().get("blank", 0))
    box = round(layout.code_x + BITS * layout.pitch) + 2, bottom - round(layout.row / 2), picture.width, bottom
    worn.paste(max(picture.crop(box).getcolors(1 << 16))[1], box)      # its commonest colour is the paper
    return worn


def to_the_last_letter(s):
    """Capture the whole page with auto-scroll. The bars name every row; the last screen is compared with the page itself,
    which still stands there when the capture is gone. GTK 4 draws a glow at its lower edge there, and #3047 kept that."""
    kept = []
    wrong = s.whole_page("putgd", read=lambda picture: kept.append(picture) or s.read(picture).problems, limit=270)
    if not kept:
        return wrong
    now = s.state()
    if abs(now["y"] - now["max"]) >= 1:
        return "; ".join(filter(None, [wrong, f"the page stands at {now['y']:.0f} px, not at its end, {now['max']:.0f}"]))
    shown = None
    for _ in range(10):      # the glow fades for up to a second
        before, shown = shown, s.on_screen()
        if before and before.tobytes() == shown.tobytes():
            break
        time.sleep(1)
    else:
        s.ctx.blocked("the page's last screen does not come to rest")
    s.picture("the page at its end")

    def ends_right(picture):
        unlike = end_unlike(picture, shown)
        s.expect(not unlike, "the last screen of the picture is the page's own", unlike)
    if s.missed is not None:
        ends_right(kept[0])
        s.misses(lambda: ends_right(cut_letters(s, kept[0])))
        return wrong
    return "; ".join(filter(None, [wrong, end_unlike(kept[0], shown)]))


@recipe(needs=("scroll",), checks=("scroll.toolkits",), red=in_turn, timeout=1200)
def text_views(ctx):
    s = ctx.fixture("scroll")
    outcomes = {}
    for app in ("gtk", "qt"):
        for name, width in (("wide", 1000), ("narrow", 440)):
            if outcomes:
                s.show(app, width=width)
                s.settle()
            else:
                s.open(app, rows=1500, width=width, max_height=60000)
                ctx.break_here()
            less(s)
            s.called = f"saved-from-{app}-{name}"
            judged(s, outcomes, f"{app.upper() if app == 'gtk' else 'Qt'} {name}", to_the_last_letter(s))
    s.expect_all(outcomes) if s.missed is None else s.tell()


@recipe(needs=("scroll",), checks=("scroll.full-region",), red=drop_rows, timeout=240)
def full_screen(ctx):
    s = ctx.fixture("scroll")
    width, height = s.screen()
    s.patience = 20
    s.open(left=0, top=0, width=width, height=height, bare=True)
    s.hand(["to", 700, 480])
    s.begin("user")
    ctx.break_here()
    s.hand(["scroll", "end", BURSTS])
    bar = s.buttons()["bar"]
    s.expect(bar[0] >= 0 and bar[1] >= 0 and bar[0] + bar[2] <= width and bar[1] + bar[3] <= height,
             "the bar sits inside the region", str(bar))
    s.picture("the bar inside its corner")
    s.finish("done")
    s.expect_end(state="done", endReason="done", truncated=False)
    # The page's last rows behind the bar were never seen: put.gd fills them in plain, so only there may pixels differ.
    end = s.whole() - height
    result = s.rows(ignore=[bar[0] - 48, end + bar[1] - 48, bar[2] + 96, bar[3] + 96])
    s.again()
    s.begin("user")
    s.press("cancel")
    s.until(lambda v: v["state"] != "capturing", 15, "Cancel ends the capture")
    s.expect_end(state="cancelled")
    s.over()
    with s.due():
        # On Plasma X11 torn frames damage the picture (#4363), on top of the stripe other desktops have.
        torn = ctx.desktop == "kubuntu-kde-x11"
        s.expect(result.ok, "the saved picture is right: " + str(result), known=4363 if torn else 2821)


CHORD = "Ctrl+Alt+7"
KEYS = ("ctrl", "alt", "7")


def hotkey(ctx, action):
    return ctx.call("ui.snapshot")["diagnostics"].get("shortcuts", {}).get("bindings", {}).get(action, {}).get("bound")


def dropped(s):
    """The capture this run no longer needs ends, and the page is back at its start."""
    s.ctx.call("scroll.cancel", {"id": s.id})
    s.until(lambda v: v["state"] in ENDED, 15, "a capture nobody needs ends")
    s.again()


@recipe("shortcut.scroll", needs=("scroll",), checks=("scroll.hotkey-drag",), red=in_turn, timeout=300)
def hotkey_and_drag(ctx):
    s = ctx.fixture("scroll")
    s.open()
    set_hotkeys(ctx, scroll=CHORD)
    ctx.break_here()

    def asked():
        s.hand(["chord", *KEYS])
        s.select()
    if s.missed is not None:
        set_hotkeys(ctx, scroll="")
        s.misses(asked)
        set_hotkeys(ctx, scroll=CHORD)
        s.short = 40          # the drag ends 40 px beside the page's edge
        s.misses(asked)
        s.short = 0
        dropped(s)
    asked()
    s.picture("the ring and the bar beside the region")
    if s.missed is not None:
        s.page("drop", rows=[50, 51, 52])
    s.hand(["to", 700, 480], ["scroll", "end", BURSTS])
    ends = lambda seconds=15: s.until(lambda v: v["state"] not in ("capturing", "finishing"), seconds, "the hotkey pressed again ends the capture")
    if s.missed is not None:
        s.misses(lambda: ends(3))
    s.hand(["chord", *KEYS])
    ends()
    s.expect_end(state="done", endReason="done", scrolledBy="user")
    if s.missed is None:
        return s.expect_rows()
    s.misses(s.expect_rows)
    s.pressed_again(KEYS)
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.finish-key",), red=in_turn, timeout=300)
def finish_keys(ctx):
    s = ctx.fixture("scroll")
    s.open()
    set_hotkeys(ctx, scroll=CHORD)
    ctx.break_here()
    ways = {CHORD: KEYS, **({"Esc": ("esc",)} if ctx.profile["session"] == "x11" else {})}
    if s.missed is not None:
        set_hotkeys(ctx, scroll="")
        s.begin("user")
        s.misses(lambda: s.says(CHORD))
        dropped(s)
        set_hotkeys(ctx, scroll=CHORD)
        s.page("drop", rows=[30, 31, 32])
    for name, keys in ways.items():
        s.begin("user")
        s.says(name)
        s.picture(f"the bar names {name}")
        s.hand(["to", 700, 480], ["scroll", 1600, BURSTS])
        place = s.state()["y"]
        ends = lambda seconds=15: s.until(lambda v: v["state"] not in ("capturing", "finishing"), seconds, name + " ends the capture")
        if s.missed is not None:
            s.misses(lambda: ends(3))
        s.hand(["chord", *keys])
        ends()
        s.expect_end(state="done", endReason="done")
        if s.missed is None:
            s.expect_rows(height=place + 720)
        else:
            s.misses(lambda: s.expect_rows(height=place + 720))
        s.again()
    if s.missed is not None:
        s.pressed_again(KEYS)
        s.tell()


@recipe("scrollbar.esc", needs=("scroll",), red=hand_lets_be, timeout=180)
def esc(ctx):
    if ctx.profile["session"] != "x11":
        ctx.blocked("Esc finishes a scrolling capture on X11 only")
    s = ctx.fixture("scroll")
    s.open()
    s.begin("user")
    ctx.break_here()
    s.says("Esc")
    s.picture("the bar names Esc")
    s.hand(["to", 700, 480], ["scroll", 1600, BURSTS])
    place = s.state()["y"]
    s.hand(["chord", "esc"])
    with s.due():
        s.until(lambda v: v["state"] not in ("capturing", "finishing"), 15, "Esc ends the capture")
    s.expect_end(state="done", endReason="done")
    s.expect_rows(height=place + 720)


esc.made_for = lambda desktop, having: desktop.endswith("-x11")   # suite.py asks


@recipe("shortcut.scrolledit", needs=("scroll",), red=in_turn, timeout=480)
def hotkey_edit(ctx):
    s = ctx.fixture("scroll")
    s.open()
    set_hotkeys(ctx, scrolledit=CHORD)
    ctx.break_here()

    def capture(further=0):
        s.hand(["chord", *KEYS])
        s.select()
        s.hand(["to", 700, 480], ["scroll", 1600, BURSTS])
        place = s.state()["y"]
        if further:
            s.hand(["scroll", 1600 + further, BURSTS])
        s.hand(["chord", *KEYS])
        s.opens_editor(place + 720)
    if s.missed is None:
        return capture()
    set_hotkeys(ctx, scrolledit="")
    s.misses(capture)
    set_hotkeys(ctx, scroll=CHORD)       # the same keys, for a capture that does not go to the editor
    s.misses(capture)
    set_hotkeys(ctx, scroll="")
    set_hotkeys(ctx, scrolledit=CHORD)
    s.again()
    s.misses(lambda: capture(400))       # a taller picture than the one asked for
    s.again()
    s.older_in_editor(capture)
    if ctx.profile["session"] == "x11":
        s.tucked = True                  # put.gd says the editor is open, and its window is put away
        s.misses(capture)
        s.tucked = False
        s.again()
    s.page("drop", rows=[30, 31, 32])
    s.misses(capture)
    s.again()
    s.pressed_again(KEYS)
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.rearranging-page",), red=in_turn, timeout=300)
def rearranging_page(ctx):
    s = ctx.fixture("scroll")
    s.open("any")
    ctx.break_here()
    loses = lambda: s.until(lambda v: v.get("activity") == "lost" and v.get("pausedBy") == "lost", 60, "auto-scroll loses the page")
    if s.missed is not None:      # a page that stays as it is
        s.begin("putgd")
        s.misses(loses)
        s.again()
    s.begin("putgd")
    s.moves_past(900)
    # Late paragraphs load at the top, as on a pull request: the page it knew is now 4,000 px further down.
    was = s.page("insert", before=0, count=100)["y"]
    loses()
    s.says("Auto-scroll lost the page")
    s.picture("auto-scroll lost the page")
    found = lambda seconds=10: s.until(lambda v: v.get("activity") == "paused" and v.get("pausedBy") == "lost", seconds, "scrolled to where it was, it finds the page again")
    if s.missed is not None:      # nobody has scrolled there yet
        s.misses(lambda: found(3))
    s.hand(["to", 700, 480], ["scroll", was + 4000, BURSTS], lost_is_fine=True)
    found()
    s.says("Found the page again")
    tall = 4000
    if s.missed is not None:
        s.page("drop", rows=[80, 81, 82])
        tall -= 120
    s.press("autoScroll")
    s.by_itself()
    s.expect_end(state="done", scrolledBy="both", reachedEnd=True)
    # On the way back the late paragraphs right above row 0 came past, so they are at the top of the image.
    picture = s.saved()
    late = picture.height - tall
    colours = [picture.getpixel((900, late - 20 - 40 * n)) for n in range(late // 40)]
    ctx.expect(0 <= late <= 720 and colours == [((0xd8, 0xc3, 0x9a), (0xf4, 0xe6, 0xc2))[n % 2] for n in range(len(colours))],
               "above row 0 the image has only the paragraphs that are there on the page")
    result = s.read(picture.crop((0, late, picture.width, picture.height)))
    right = lambda: s.expect(result.ok, "the saved picture is right: " + str(result))
    if s.missed is None:
        right()
        return s.over()
    s.misses(right)
    s.tell()


@recipe(needs=("scroll",), checks=("scroll.no-notices",), red=notices_stay, timeout=300)
def no_notices(ctx):
    from .outcomes import _show_banners
    s = ctx.fixture("scroll")
    s.patience = 20
    _show_banners(ctx, s.scope)     # the lab's GNOME guests keep every banner back but an urgent one
    # An ordinary window: many desktops hold notifications back over a full-screen one. No scrollbar: beside Ubuntu's dock the page
    # reaches as far as the browser's own, which was taken for something of put.gd's (2026-12-23).
    s.open("any", window=True, left=90, top=10, width=1750, height=840, bare=True)
    plain = nothing_over_page(s)
    before = notice_over_page(s, plain)
    s.picture("a notification over the page")
    ctx.break_here()
    card = s.card_over(plain)
    if card is None:
        ctx.blocked("put.gd's notification was gone before the capture was asked for")
    s.begin("user")
    wrong, over = not_taken_back(s, plain, before, card)
    s.picture("the same place during the capture")
    sent = sent_since(ctx, before)
    # What still lies there after 5 s can say whose it is when the first picture lets nobody read a word.
    if not is_put_gds(ctx, card, sent) and not (over and is_put_gds(ctx, over, sent)):
        ctx.blocked(f"what covers the page is not what put.gd sent ({', '.join(n['summary'] for n in sent) or 'nothing'})")

    def cleared():
        s.expect(not wrong, "the capture takes put.gd's notification off the page", wrong)
    s.hand(["to", 700, 480], ["scroll", "end", BURSTS])
    s.finish("done")
    s.expect_end(state="done", endReason="done")
    if s.missed is not None:
        s.misses(s.expect_rows)
        s.misses(cleared)
        s.take_back()
        s.tell()
    cleared()
    s.expect_rows()


def not_taken_back(s, plain, before, card):
    """What is wrong with how put.gd took its notifications off the page for the capture that has just begun, empty if nothing; and a
    picture of what still lies over the page after 5 s, or None. CARD is what lay over the page before the capture.

    A desktop's word that a banner was closed doesn't say that put.gd did it in time: GNOME and Cinnamon don't tell when a banner's time
    is up, and answer a later request as if it had still been there. So put.gd's own requests on the bus count, and the picture."""
    asked, until, free, alone, early, over = s.asked, time.monotonic() + 5, None, False, None, None

    def requests(n):
        return [call["at"] for call in n["close_calls"] if call["at"] >= asked and call["sender"] == n["sender"]]
    while True:
        now = s.card_over(plain)
        if now is not None:
            free, over = None, now
        elif free is None:
            free = time.monotonic()
            time.sleep(.3)          # the bus monitor keeps a message back for a moment
        # Read again each time: "Saved locally" can come late. One that was closed before is none of this capture's business.
        still = [n for n in sent_since(s.ctx, before) if not n["closed"] or n["closed"]["at"] >= asked and n["closed"]["reason"] != "replaced"]
        silent = [n for n in still if not requests(n)]
        # put.gd asks before the capture begins, but a banner's time can be up even before that. Nobody can ask for it then.
        first = min((at for n in still for at in requests(n)), default=float("inf"))
        if early is None or first < float("inf"):
            early = {n["id"] for n in silent if not n["close_calls"] and n["closed"] and n["closed"]["at"] < first}
        silent = [n for n in silent if n["id"] not in early]
        if free and still and len(silent) == len(still):
            alone = True            # the page is free, and put.gd has asked for nothing so far
        # For a whole second: another banner may be on its way.
        late = time.monotonic() > until
        if late and free is None or free and (late or not silent) and time.monotonic() - free > 1:
            break
        time.sleep(.1)
    others = [n["summary"] for n in silent if any(call["at"] >= asked for call in n["close_calls"])]
    if others:
        s.ctx.blocked(f"on {s.ctx.profile.get('desktop', 'this desktop')} the request to close {', '.join(others)} came under the name of another program than the notification")
    if silent:
        return "put.gd asked the desktop for nothing about: " + ", ".join(n["summary"] for n in silent), None if free else over
    if free is None:
        s.picture("something over the page after 5 s")
        # Another program's banner can have lain beside put.gd's, or have waited behind it. The very picture that was put.gd's still is.
        time.sleep(.3)              # one that has just come up is not in the list yet
        sent = sent_since(s.ctx, before)
        if not is_put_gds(s.ctx, over, sent) and not (same_card(card, over) and is_put_gds(s.ctx, card, sent)):
            s.ctx.blocked("5 s after the capture began something covers the page, and it could not be read as put.gd's: the pictures show what it is")
        return "it is still there after 5 s", over
    if alone or early or not still or any(n["closed"] and n["closed"]["at"] < requests(n)[0] for n in still):
        s.ctx.blocked("a notification of put.gd's left by itself, because its time was up, before put.gd asked for that")
    return "", None


def sent_since(ctx, before):
    """What put.gd has sent since there were the notifications BEFORE."""
    return [n for n in ctx.notifications() if n["id"] not in before]


def nothing_over_page(s):
    """The page with nothing over it. Turning banners on, or an earlier check, can have left some: they are closed first."""
    s._no_banners()
    s.settle()        # closing one may have moved the pointer
    plain, until = s.bare(), time.monotonic() + 15
    while s.covered(plain):
        if time.monotonic() > until:
            s.picture("something over the page")
            s.ctx.blocked("something lies over the page before put.gd has sent a notification")
        time.sleep(.5)
    return plain


def notice_over_page(s, plain):
    """put.gd says that a capture ended at its height limit, in a notification that covers part of the page.

    Returns the ids of the notifications from before that capture."""
    from .tray import _notice
    before = {n["id"] for n in s.ctx.notifications()}
    s.begin("putgd", max_height=2000)
    s.by_itself()
    s.expect_end(state="done", endReason="height_cap")
    s.id = None
    s.page("top", y=0)
    card = s.ctx.wait(lambda: s.card_over(plain), "put.gd's notification covers part of the page", timeout=6, interval=.1)
    if one_at_a_time(s.ctx):
        # Its four seconds were over before the capture was asked for (Mint, 2026-12-23). Under the pointer it stays, on GNOME and on
        # Cinnamon, and only its sender can take it away. At its right edge the pointer hides no words.
        (left, top), (width, height) = card.info["place"], card.size
        s.point_at(left + width - 14, top + height // 2)
    _notice(s.ctx, "Scrolling capture stopped", "Stopped at 2,000 px", exclude=before)
    return before


def same_card(one, other):
    """Whether two pictures of what lay over the page show the same: the same place, and all but a hundredth of it alike.
    A banner that comes up after another has the same place as well, but other words."""
    from PIL import ImageChops
    if one.info["place"] != other.info["place"] or one.size != other.size:
        return False
    return sum(ImageChops.difference(one, other).convert("L").histogram()[25:]) < one.width * one.height * .01


def is_put_gds(ctx, card, sent):
    """Whether CARD, a picture of what covered the page, says what put.gd SENT. Any other program's banner can lie there as well,
    with somebody's mail or chat: what is read there is told to nobody.

    The whole title is enough, or most of the text below it: the edge of the region can cut the title off, and in Mint's guest only
    "Stopped at 2,000 px. The page continues below." was read (2026-12-23). Where one banner is shown at a time, "Saved locally" can have
    followed, and it is put.gd's too."""
    from .tray import _ocr

    def words(text):
        return {word for word in re.findall(r"\w+(?:[.,]\w+)*", text.casefold()) if len(word) > 3}
    for layout in (4, 11):
        read = words(" ".join(line["text"] for line in _ocr(ctx, card, layout)))
        for n in sent:
            title, body = ({word for word in words(n[part]) if any(one_letter_off(word, other) for other in read)} for part in ("summary", "body"))
            if len(title) > 1 and title == words(n["summary"]) or len(body) > 2 and len(body) >= .6 * len(words(n["body"])):
                return True
    return False


def one_letter_off(word, read):
    """Whether READ is WORD, or has one letter wrong, missing or too many."""
    if len(word) > len(read):
        word, read = read, word
    same = next((i for i, letter in enumerate(word) if letter != read[i]), len(word))
    return len(read) - len(word) < 2 and word[same + (len(word) == len(read)):] == read[same + 1:]


def drag_out(ctx, ask, plain=None):
    """ASK for a scrolling capture the way a person does, drag the region over a page and scroll it.

    PLAIN asks for one that does not go to the editor, where ASK's does."""
    s = ctx.fixture("scroll")
    s.open("any", window=True, top=10)
    ctx.break_here()

    def capture(way=ask, height=4000):
        way()
        s.select()
        s.hand(["to", 700, 480], ["scroll", "end", BURSTS])
        if plain:
            s.press("done")
            return s.opens_editor(height)
        s.finish("done")
        s.expect_end(state="done", endReason="done", scrolledBy="user")
        s.expect_rows()
    if s.missed is None:
        return capture()
    s.left_out = True
    s.misses(capture)
    s.left_out = False
    s.hand(["chord", "esc"], ["rest", .3], ["chord", "esc"])     # the menu, and one it opened, are still there
    s.short = 40          # the drag ends 40 px beside the page's edge
    s.misses(capture)
    s.short = 0
    ctx.call("scroll.cancel", {"id": s.id})
    s.until(lambda v: v["state"] in ENDED, 15, "a capture nobody needs ends")
    s.id = None
    if plain:
        s.misses(lambda: capture(plain))
        s.id = None
        s.page("top", y=0)
        s.older_in_editor(capture)
        if ctx.profile["session"] == "x11":
            s.tucked = True              # put.gd says the editor is open, and its window is put away
            s.misses(capture)
            s.tucked = False
            s.id = None
            s.page("top", y=0)
    s.page("drop", rows=[50, 51, 52])
    s.misses(lambda: capture(height=3880))
    s.tell()


def tray_row(ctx, submenu, name):
    from tools.lab.surface_driver.recipes import tray
    s = ctx.fixture("scroll")
    s.readable_panel()
    tray._menu(ctx)
    tray._press(ctx, submenu, "menu item")
    if s.left_out:
        return
    if tray._by_pixels(ctx):
        return tray._press(ctx, name, "menu item")
    # GNOME's panel tells of a row only as the text in it.
    s.click_row(tray.CONTROLS.get(name, name), application=tray._profile(ctx)["icon"]["application"],
                role=tray._profile(ctx).get("menu", {}).get("role", "menu item"))


@recipe("tray.menu-capture-scroll", needs=("scroll",), red=in_turn, desktop_drawn=True, timeout=360)
def from_the_tray(ctx):
    drag_out(ctx, lambda: tray_row(ctx, "other-captures", "Capture scrolling region"))


@recipe("tray.menu-scroll-edit", needs=("scroll",), red=in_turn, desktop_drawn=True, timeout=480)
def tray_edit(ctx):
    drag_out(ctx, lambda: tray_row(ctx, "edit-sources", "scrolledit"), lambda: tray_row(ctx, "other-captures", "Capture scrolling region"))


def shell_row(ctx, button, name):
    """The menu behind the arrow of one of History's capture buttons."""
    from tools.lab.surface_driver.recipes import history
    history._open(ctx)
    history._window_buttons_ready(ctx)
    ctx.fixture("scroll").own_windows = leftovers.windows(ctx)
    box, node, point = history._window_node(ctx, "history", {"name": button})
    ctx.focus("history", raise_window=False)
    scale = 1 if ctx.profile["session"] == "x11" else box.get("scale", 1)
    ctx.click_at(point[0] + (node["rect"][2] / 2 - 9) * scale, point[1], head=box.get("head", 0))
    if not ctx.fixture("scroll").left_out:
        ctx.fixture("scroll").click_row(name)


@recipe("shell.command-capture-scroll", needs=("scroll",), red=in_turn, timeout=360)
def from_the_window(ctx):
    drag_out(ctx, lambda: shell_row(ctx, "Capture region", "Capture scrolling region"))


@recipe("shell.edit-menu-scroll", needs=("scroll",), red=in_turn, timeout=480)
def window_edit(ctx):
    drag_out(ctx, lambda: shell_row(ctx, "Capture region*edit", "Capture scrolling region & edit"),
             lambda: shell_row(ctx, "Capture region", "Capture scrolling region"))


def by_agent(ctx, call, first=None):
    """Every command of a scrolling capture through one of put.gd's own interfaces, with no pointer or key from this side."""
    s = ctx.fixture("scroll")
    s.open()
    if first:
        first()

    def ask(rect, driver):
        s.asks()
        s.id = call("prepare", {**({"rect": s.region} if rect else {}), "driver": driver})["id"]

    def reads(page):
        for y in range(page, 3400, 120):   # the page scrolls itself, as an agent's own browser would
            s.page("top", y=y)

    outcomes = {}
    ask(True, "putgd")
    s.until(lambda v: v["state"] == "ready", 15, "a scrolling capture gets ready")
    ctx.break_here()
    if not s.left_out:
        call("start", {"id": s.id})
    s.by_itself()
    outcomes["auto-scroll"] = agent_ends(s, call, "putgd")
    s.again()

    ask(False, "user")
    s.until(lambda v: v["state"] == "selecting", 15, "without a region the selector opens")
    call("select", {"id": s.id, "rect": s.region})
    s.until(lambda v: v["state"] == "ready", 15, "a region given to the open selector is taken")
    call("start", {"id": s.id})
    s.until(lambda v: v["state"] == "capturing", 10, "the capture starts")
    reads(120)
    call("stop", {"id": s.id})
    outcomes["a page that scrolls itself"] = agent_ends(s, call, "user")
    s.show(s.app, rows=700)     # so long that put.gd isn't at its end before a slow desktop's answer turns auto-scroll off
    s.settle()

    ask(True, "user")
    s.until(lambda v: v["state"] == "ready", 15, "a scrolling capture gets ready")
    call("start", {"id": s.id})
    s.until(lambda v: v["state"] == "capturing", 10, "the capture starts")
    call("autoScroll", {"id": s.id, "on": True})
    s.moves_past(600)
    call("pause", {"id": s.id})
    s.until(lambda v: v.get("activity") in ("following", "paused", "waiting"), 10, "pause hands the page back")
    still = s.state()["y"]
    s.hand(["rest", 1.5])
    s.expect(s.state()["y"] == still, "the page stands still while paused", f"it went from {still} to {s.state()['y']} px")
    call("resume", {"id": s.id})
    s.moves_past(still + 400)
    call("autoScroll", {"id": s.id, "on": False})
    s.until(lambda v: v.get("activity") == "following", 10, "auto-scroll turned off hands the page back")
    stands(s, "after auto-scroll was turned off")
    call("cancel", {"id": s.id})
    s.until(lambda v: v["state"] == "cancelled", 15, "cancel throws the capture away")
    s.expect_all(outcomes)


def agent_ends(s, call, driver):
    s.until(lambda v: v["state"] not in ("capturing", "finishing"), 30, "the capture ends")
    s.view = call("inspect", {"id": s.id})
    with s.due():
        s.expect_end(state="done", scrolledBy=driver)
    problems = s.rows().problems
    s.over()
    return "; ".join(problems)


def accepted(ctx, name, reply):
    ctx.expect(reply.get("ok"), name + " is accepted" if reply.get("ok") else f"{name} is refused: {reply.get('error')}")
    return reply["result"]


@recipe("cli.scroll", needs=("scroll",), red=left_out, timeout=300)
def from_the_command_line(ctx):
    def call(name, params):
        return accepted(ctx, "scroll." + name, json.loads(ctx.cli("scroll." + name, json.dumps(params))["stdout"]))

    def able():
        can = call("capabilities", {})
        ctx.expect(can.get("available") is True, "capabilities says scrolling capture is there")
    by_agent(ctx, call, able)


@recipe("mcp.scroll", needs=("scroll",), checks=("scroll.agent",), red=left_out, timeout=420)
def from_an_agent(ctx):
    names = {"prepare": "prepare_scroll_capture", "inspect": "get_scroll_capture"}

    def call(name, params):
        if name not in names:
            params = {**params, "command": {"autoScroll": "auto_scroll"}.get(name, name)}
        tool = names.get(name, "control_scroll_capture")
        return accepted(ctx, params.get("command", tool), ctx.mcp(tool, params))
    ctx.fixture("scroll").helper()
    by_agent(ctx, call)


PAGES = {"user guide": "https://app.put.gd/userguide", "encyclopedia article": "https://en.wikipedia.org/wiki/Screenshot",
         "documentation page": "https://docs.python.org/3/tutorial/interpreter.html",
         "long discussion": "https://news.ycombinator.com/item?id=8863"}


@recipe(needs=("scroll",), checks=("scroll.real-pages",), red=cut_paragraph, timeout=1500)
def real_pages(ctx):
    s = ctx.fixture("scroll")
    wrong, count = [], 0
    whole = lambda: s.expect(not wrong, "every page is whole, as copies without scripts of " + ", ".join(PAGES), "; ".join(wrong))
    for app in ("firefox", "chromium"):
        for name, url in PAGES.items():
            # The article itself: these pages keep a header and side columns in place.
            look = {"copy": url, "left": 600, "top": 80, "width": 700, "height": 860}
            if count:
                s.show(app, **look)
                s.settle()
            else:
                s.open(app, max_height=60000, **look)
            count += 1
            shown = s.seen()
            for hands, driver in HANDS.items():
                s.again()
                end = s.whole_page(driver, read=lambda picture: s.unlike(picture, shown))
                wrong += [f"{name} in {app} {hands}: {end}"] if end else []
                if ctx.broken:      # only this first page lost its paragraph
                    with s.due():
                        whole()
                    ctx.blocked("the check says yes to a page without one of its paragraphs")
    whole()


@recipe(needs=("scroll",), checks=("scroll.fractional",), red=in_turn, timeout=480)
def fractional(ctx):
    s = ctx.fixture("scroll")
    outcomes = {}
    for scale in (1.25, 1.5):
        s.scale(scale)
        if outcomes:
            s.show(s.app)
            s.settle()
        else:
            s.open(width=800, height=520, top=60)
            ctx.break_here()
        less(s)
        for name, driver in HANDS.items():
            s.called = f"saved-at-{scale * 100:g}-percent-{name.replace(' ', '-')}"
            judged(s, outcomes, f"{scale * 100:g} percent, {name}", s.whole_page(driver))
            s.again()
    s.expect_all(outcomes) if s.missed is None else s.tell()


@recipe(needs=("scroll",), checks=("scroll.memory",), red=capture_again, timeout=480)
def memory(ctx):
    s = ctx.fixture("scroll")
    s.open()
    before = at_rest(s, 60)
    s.begin("putgd")
    s.moves_past(2000)
    during = s.memory()
    s.by_itself()
    s.expect_end(state="done")
    s.saved()
    took = during - before
    ctx.expect(took > 10 * 1024, "the capture itself needs memory")
    ctx.break_here()
    after = at_rest(s, 180)   # the time put.gd's own memory limit is measured after
    ctx.note(f"MiB before, during and after: {before / 1024:.1f}, {during / 1024:.1f}, {after / 1024:.1f}")
    with s.due():
        ctx.expect(after - before < took / 10, f"the capture's memory is given back: {before // 1024} MiB before, {during // 1024} during, {after // 1024} after")
    ctx.expect(after < 40 * 1024, "put.gd is under its limit of 40 MiB again")


def at_rest(s, seconds):
    """The most memory put.gd uses in the last 20 of SECONDS without work."""
    time.sleep(seconds - 20)
    readings = []
    for _ in range(5):
        readings.append(s.memory())
        time.sleep(4)
    return max(readings)


LATE_VIEW = (120, 90, 1280, 800)
LATE_HEIGHT = 2300
LATE_MAX = LATE_HEIGHT - LATE_VIEW[3]
LATE_BOX = (120, 980, 1160, 1420)
LATE_PLACEHOLDER = (204, 204, 204)

CHAT_VIEW = (120, 90, 1620, 892)
CHAT_HEIGHT = 2280
CHAT_MAX = CHAT_HEIGHT - CHAT_VIEW[3]
CHAT_SPLIT = 1256
CHAT_RAIL_BG = (27, 27, 33)
CHAT_BADGE = (145, 71, 255)


def _nonzero_pixels(diff):
    from PIL import ImageChops
    r, g, b = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b)
    return diff.width * diff.height - mask.histogram()[0]


def _colour_pixels(image, colour):
    from PIL import Image, ImageChops
    diff = ImageChops.difference(image, Image.new("RGB", image.size, colour))
    r, g, b = diff.split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).histogram()[0]


def _must_be_capturing(s, reason):
    """If put.gd ended early or lost track, report that as a product failure instead of blocking."""
    view = s.look()
    if view.get("state") in ENDED or view.get("activity") == "lost":
        s.expect(False, "the capture stayed on the page", f"{reason}; it is {s.describe(view)}")
    s.ctx.blocked(reason)


def _turn_to(s, to):
    """Scroll by hand to TO px and read where the page stands and put.gd's reported height."""
    s.hand(["to", 700, 480], ["scroll", to, BURSTS], lost_is_fine=True)
    time.sleep(.2)
    return s.state()["y"], s.look().get("height")


def _finish_here(s, name, *, bottom, shown=None):
    """Finish with Done and verify the saved image ends on the row at the region's lower edge."""
    s.finish("done")
    at_done = s.state()["y"]
    if at_done != bottom:
        s.ctx.blocked(f"the page moved between reading {bottom} px and Done ({at_done} px)")
    view = s.view
    want = round(bottom) + s.spec["height"]
    wrong = []
    if view.get("state") != "done" or view.get("endReason") != "done" or view.get("truncated") is not False:
        wrong.append("it ended " + s.describe())
    saved_height = None
    if view.get("state") == "done" and view.get("result"):
        picture = s.saved()
        saved_height = picture.height
        wrong += s.read(picture, height=want).problems
    elif not wrong:
        wrong.append("no saved picture")
    if shown is not None and shown != want:
        wrong.append(f"put.gd said {shown} px before Done instead of {want}")
    s.ctx.note("scroll end " + json.dumps(dict(case=name, pageAtDone=at_done, wanted=want, saved=saved_height,
        shownBeforeDone=shown, wrong=wrong,
        **{k: view.get(k) for k in ("endReason", "framesPlaced", "framesSkipped", "foundAgain", "mismatched", "orderUnsure", "scrolledBy")})))
    s.expect(not wrong, f"{name}: the saved picture ends where the page stood at Done", "; ".join(wrong))


@recipe(needs=("scroll",), checks=("scroll.done-back-up",), timeout=180)
def done_back_up(ctx):
    """Scroll past a point, back up by hand, and finish with Done (#3995)."""
    s = ctx.fixture("scroll")
    s.open()
    s.begin("user")
    far, _ = _turn_to(s, 950)
    if far < 950:
        _must_be_capturing(s, f"the page only reached {far} px before backing up")
    y, shown = _turn_to(s, 380)
    if not 0 < y < far - 300:
        _must_be_capturing(s, f"the page did not back up from {far} px (now at {y} px)")
    _finish_here(s, "too far and back up", bottom=y, shown=shown)


@recipe(needs=("scroll",), checks=("scroll.done-after-auto",), timeout=180)
def done_after_auto(ctx):
    """Take over from auto-scroll by moving the mouse, back up, and finish with Done (#3995)."""
    s = ctx.fixture("scroll")
    s.open(rows=180)
    s.begin("putgd")
    s.moves_past(900)
    s.hand(["nudge", 90, 40])
    s.until(lambda v: v.get("activity") == "paused", 5, "moving the mouse pauses auto-scroll")
    time.sleep(.3)
    far = s.state()["y"]
    if far < 900:
        _must_be_capturing(s, f"auto-scroll only reached {far} px before pausing")
    y, shown = _turn_to(s, 380)
    if not 0 < y < far - 300:
        _must_be_capturing(s, f"the page did not back up from {far} px (now at {y} px)")
    _finish_here(s, "taken over from auto-scroll", bottom=y, shown=shown)


def _open_custom(ctx, html, view, max_y, browser="firefox"):
    """Open a fixed-layout synthetic fixture page at 100% scale in Firefox, or block."""
    left, top, width, height = view
    s = ctx.fixture("scroll")
    state = s.open(browser, html=html, left=left, top=top, width=width, height=height)
    if (state.get("dpr") != 1 or not state.get("focus") or state.get("max") != max_y
            or state["size"][0] < left + width or state["size"][1] < top + height):
        ctx.blocked(f"requires a focused 100% {left + width}x{top + height} viewport (got {state.get('size')}, dpr={state.get('dpr')}, max={state.get('max')})")
    return s


def _late_picture_reference(s):
    """Capture the known loaded late-picture page with no capture running and verify overlap."""
    from PIL import Image, ImageChops
    width, height = LATE_VIEW[2], LATE_VIEW[3]
    s.page("reset", limit=800)
    s.page("load")
    body = Image.new("RGB", (width, LATE_HEIGHT))
    last = 0
    for y in (0, 750, LATE_MAX):
        state = s.page("top", y=y)
        time.sleep(.2)
        part = s.on_screen()
        if (state["y"] != y or state["max"] != LATE_MAX or state["dpr"] != 1
                or (y and ImageChops.difference(body.crop((0, y, width, last)), part.crop((0, 0, width, last - y))).getbbox())):
            s.ctx.blocked("overlapping reference frames disagree for late_picture.html")
        body.paste(part, (0, y))
        last = y + height
    if not s.state().get("decoded") or _colour_pixels(body.crop(LATE_BOX), LATE_PLACEHOLDER):
        s.ctx.blocked("reference picture did not load cleanly")
    s.keep("source-picture", body)
    return body


def _judge_late_picture(s, label, body, view, state, *, expected_y):
    """Compare the saved image pixel-for-pixel with the known loaded page."""
    from PIL import ImageChops
    expected = body.crop((0, 0, body.width, expected_y + LATE_VIEW[3]))
    report = dict(case=label, yAt=state.get("yAt"), decoded=state.get("decoded"), y=state.get("y"), wheels=state.get("wheels"),
                  **{k: view.get(k) for k in ("state", "endReason", "framesSkipped", "framesPlaced", "mismatched", "foundAgain", "orderUnsure", "truncated")})
    wrong = []
    if view.get("state") != "done" or view.get("endReason") != "done":
        wrong.append("it ended " + s.describe())
    # Mid-scroll placeholder recovery (#4105) skips the first changed frame and recovers on the next rigid step.
    forbid = ("mismatched", "orderUnsure", "truncated") if label == "mid-scroll" else (
        "mismatched", "framesSkipped", "foundAgain", "orderUnsure", "truncated")
    if any(view.get(k) for k in forbid):
        wrong.append("unexpected skip, mismatch or warning")
    if view.get("state") == "done" and view.get("result"):
        saved = s.saved()
        report.update(size=saved.size, expected=expected.size)
        if saved.height >= LATE_BOX[3] and saved.width == expected.width:
            part = saved.crop(LATE_BOX)
            report["oldPlaceholder"] = _colour_pixels(part, LATE_PLACEHOLDER)
            report["wrongBox"] = _nonzero_pixels(ImageChops.difference(part, expected.crop(LATE_BOX)))
        if saved.size != expected.size:
            wrong.append(f"saved size {saved.size} instead of {expected.size}")
        else:
            diff = ImageChops.difference(saved, expected)
            diff.paste((0, 0, 0), LATE_BOX)
            report["wrongOutside"] = _nonzero_pixels(diff)
            if report.get("wrongBox"):
                wrong.append(f"{report['wrongBox']} wrong pixels in late picture ({report.get('oldPlaceholder', 0)} placeholder)")
            if report["wrongOutside"]:
                wrong.append(f"{report['wrongOutside']} wrong pixels outside late picture")
    elif not wrong:
        wrong.append("no saved picture")
    s.ctx.note("late picture " + json.dumps(report))
    s.expect(not wrong, f"late picture ({label}) matches the loaded page pixel for pixel", "; ".join(wrong))


@recipe(needs=("scroll",), checks=("scroll.late-picture-mid-scroll",), timeout=180)
def late_picture_mid_scroll(ctx):
    """A picture that replaces a grey placeholder while scrolling by hand in Firefox appears whole (#3944)."""
    s = _open_custom(ctx, "late_picture.html", LATE_VIEW, LATE_MAX)
    body = _late_picture_reference(s)
    state = s.page("reset", limit=220)
    time.sleep(.25)
    if state["y"] or state["decoded"] or not state["focus"]:
        ctx.blocked("expected unloaded picture at the top of the page")
    s.hand(["to", 760, 490])
    s.begin("user")
    time.sleep(.25)
    s.hand(["scroll", "end", [4, 3, 5, 4]], lost_is_fine=True)
    state = s.state()
    box_height = LATE_BOX[3] - LATE_BOX[1]
    if (not state.get("decoded") or state.get("yAt") is None
            or not -box_height < state["yAt"] <= 220 or not state.get("wheels") or state.get("y") != LATE_MAX):
        _must_be_capturing(s, f"mid-scroll picture did not load while visible during scrolling (y={state.get('y')}, decoded={state.get('decoded')}, yAt={state.get('yAt')}, wheels={state.get('wheels')})")
    view = s.finish("done")
    _judge_late_picture(s, "mid-scroll", body, view, s.state(), expected_y=LATE_MAX)


@recipe(needs=("scroll",), checks=("scroll.late-picture-at-rest",), timeout=180)
def late_picture_at_rest(ctx):
    """A picture that replaces a grey placeholder while at rest before Done in Firefox appears whole (#3944)."""
    s = _open_custom(ctx, "late_picture.html", LATE_VIEW, LATE_MAX)
    body = _late_picture_reference(s)
    state = s.page("reset", limit=-5000)
    time.sleep(.25)
    if state["y"] or state["decoded"] or not state["focus"]:
        ctx.blocked("expected unloaded picture at the top of the page")
    s.hand(["to", 760, 490])
    s.begin("user")
    time.sleep(.25)
    s.hand(["scroll", 700, [3, 2, 1]], lost_is_fine=True)
    time.sleep(.35)
    paused = s.state()
    if paused["decoded"] or not LATE_BOX[3] - LATE_VIEW[3] <= paused["y"] <= LATE_BOX[1]:
        _must_be_capturing(s, f"unloaded placeholder was not wholly in view at rest (y={paused.get('y')}, decoded={paused.get('decoded')})")
    s.page("load")
    time.sleep(.5)
    loaded = s.state()
    if not loaded["decoded"] or loaded["y"] != paused["y"] or loaded["wheels"] != paused["wheels"]:
        _must_be_capturing(s, "picture did not load at rest")
    view = s.finish("done")
    state = s.state()
    if state["y"] != paused["y"] or state["wheels"] != paused["wheels"]:
        ctx.blocked("page moved between at-rest load and Done")
    _judge_late_picture(s, "at-rest", body, view, state, expected_y=round(loaded["y"]))


def _chat_reference(s):
    """Capture the known scrolling article and resting chat sidebar with no capture running."""
    from PIL import Image, ImageChops
    width, height = CHAT_VIEW[2], CHAT_VIEW[3]
    body = Image.new("RGB", (width, CHAT_HEIGHT))
    bottom, first = 0, None
    for y in (0, 694, CHAT_MAX):
        state = s.page("top", y=y, live=False, frame=0)
        time.sleep(.2)
        part = s.on_screen()
        if y == 0:
            first = part
        if state["y"] != y or (y and ImageChops.difference(part.crop((0, 0, CHAT_SPLIT, bottom - y)),
                                                            body.crop((0, y, CHAT_SPLIT, bottom))).getbbox()):
            s.ctx.blocked("overlapping reference frames disagree for side_chat.html")
        body.paste(part, (0, y))
        bottom = y + height
    body.paste(CHAT_RAIL_BG, (CHAT_SPLIT, 0, width, CHAT_HEIGHT))
    body.paste(first.crop((CHAT_SPLIT, 0, width, height)), (CHAT_SPLIT, 0))
    s.keep("source-chat", body)
    return body


def _chat_frame(s, body, frame):
    """Read the desktop's rendered chat sidebar for FRAME, clearing any banner first."""
    from PIL import ImageChops
    width, height = CHAT_VIEW[2], CHAT_VIEW[3]
    area = (CHAT_SPLIT, 0, width, height)
    if frame == 0:
        return body.crop(area)
    s.page("top", y=0, live=False, frame=frame)
    for attempt in range(2):
        time.sleep(.2)
        screen = s.on_screen()
        # The top article and chat header never change between frames; any diff means a banner or bar still covers them.
        if (not ImageChops.difference(screen.crop((0, 0, CHAT_SPLIT, height)), body.crop((0, 0, CHAT_SPLIT, height))).getbbox()
                and not ImageChops.difference(screen.crop((CHAT_SPLIT, 0, width, 56)), body.crop((CHAT_SPLIT, 0, width, 56))).getbbox()):
            return screen.crop(area)
        if attempt == 0:
            s._no_banners()
    s.ctx.blocked(f"chat sidebar frame {frame} was obscured while scoring")


def _chat_frame_order(start, end):
    """Check frames starting from the capture's opening frame outward so the match is found first."""
    end = min(end, 30)
    ordered = []
    seen = {0}
    for delta in range(end + 1):
        for candidate in (start + delta, start - delta):
            if 1 <= candidate <= end and candidate not in seen:
                seen.add(candidate)
                ordered.append(candidate)
    return ordered


@recipe(needs=("scroll",), checks=("scroll.chat-sidebar",), timeout=180)
def chat_sidebar(ctx):
    """A scrolling article beside a changing chat sidebar keeps the article intact and one clean chat snapshot (#3759)."""
    from PIL import ImageChops
    s = _open_custom(ctx, "side_chat.html", CHAT_VIEW, CHAT_MAX)
    body = _chat_reference(s)
    s.page("top", y=0, live=True, resetWheels=True)
    time.sleep(.2)
    s.hand(["to", 720, 480])
    s.begin("user")
    start_frame = s.state().get("frame", 0)
    s.hand(["scroll", "end", [5, 4, 6, 4]], lost_is_fine=True)
    time.sleep(.25)
    state = s.state()
    if state.get("y") != CHAT_MAX or not state.get("wheels") or state.get("frame", 0) <= start_frame:
        _must_be_capturing(s, f"chat sidebar did not advance during scrolling (y={state.get('y')}, wheels={state.get('wheels')}, startFrame={start_frame}, frame={state.get('frame')})")
    view = s.finish("done")
    state = s.state()
    wrong = []
    if view.get("state") != "done" or view.get("endReason") != "done":
        wrong.append("it ended " + s.describe())
    if view.get("truncated") or view.get("framesSkipped"):
        wrong.append("incomplete capture")
    metrics = {}
    if view.get("state") == "done" and view.get("result"):
        saved = s.saved()
        if saved.size != body.size:
            wrong.append(f"saved size {saved.size} instead of {body.size}")
        else:
            diff = ImageChops.difference(saved, body)
            width, height = CHAT_VIEW[2], CHAT_VIEW[3]
            rail = saved.crop((CHAT_SPLIT, height, width, CHAT_HEIGHT))
            metrics = dict(
                main=_nonzero_pixels(diff.crop((0, 0, CHAT_SPLIT, CHAT_HEIGHT))),
                rest=_nonzero_pixels(diff.crop((CHAT_SPLIT, height, width, CHAT_HEIGHT))),
                purple=_colour_pixels(rail, CHAT_BADGE),
                inputAtEnd=_nonzero_pixels(diff.crop((CHAT_SPLIT, CHAT_HEIGHT - 76, width, CHAT_HEIGHT))),
            )
            saved_chat = saved.crop((CHAT_SPLIT, 0, width, height))
            best = (_nonzero_pixels(diff.crop((CHAT_SPLIT, 0, width, height))), 0)
            s._no_banners()
            deadline = time.monotonic() + 25
            for frame in _chat_frame_order(start_frame, state["frame"]):
                if best[0] == 0 or time.monotonic() >= deadline:
                    break
                rendered = _chat_frame(s, body, frame)
                best = min(best, (_nonzero_pixels(ImageChops.difference(rendered, saved_chat)), frame))
            metrics["chat"] = best[0]
            metrics["closestFrame"] = best[1]
            if any(metrics[k] for k in ("main", "rest", "chat")):
                wrong.append(json.dumps(metrics))
    elif not wrong:
        wrong.append("no saved picture")
    ctx.note("chat sidebar " + json.dumps(dict(metrics=metrics, y=state.get("y"), startFrame=start_frame, frame=state.get("frame"), wheels=state.get("wheels"),
        **{k: view.get(k) for k in ("state", "endReason", "framesPlaced", "framesSkipped", "mismatched", "foundAgain", "orderUnsure", "truncated")})))
    s.expect(not wrong, "article intact and one complete chat snapshot", "; ".join(wrong))
