"""Offline tests for the in-game update flow (real screenshots, fake device)."""
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import game_updater as gu  # noqa: E402
from vision import VisionEngine  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
TPL = ROOT / "templates"
POPUP = Image.open(FIX / "update_popup.png").convert("RGB")
BREACH = Image.open(FIX / "hq_breached_popup.png").convert("RGB")
BLANK = Image.new("RGB", (540, 960))


def _with(template, at=(100, 280)):
    img = Image.new("RGB", (540, 960), "white")
    img.paste(Image.open(TPL / template).convert("RGB"), at)
    return img


STORE = _with("btn_update_button.png")
HQ = _with("btn_go_world.png", (460, 880))


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeBot:
    """Screen and installed version change in response to taps and time."""

    def __init__(self, clock, screen, install_secs=100, store=STORE):
        self.clock, self.screen, self.store = clock, screen, store
        self.install_secs, self.install_at = install_secs, None
        self.foreground = gu.GAME_PACKAGE
        self.taps, self.stopped, self.launched = [], [], 0

    def screenshot(self):
        return self.screen

    def shell(self, cmd):
        done = self.install_at is not None and self.clock.t >= self.install_at
        return f"    versionCode={3288 if done else 3213} minSdk=24"

    def tap(self, x, y):
        self.taps.append((x, y))
        if self.screen is POPUP and 500 < y < 620:          # GO
            self.screen, self.foreground = self.store, "com.android.vending"
        elif self.screen is POPUP:                           # X
            self.screen = BLANK
        elif self.screen is STORE:                           # Update
            self.install_at = self.clock.t + self.install_secs

    def get_foreground_app(self):
        return f"mCurrentFocus=Window{{1 u0 {self.foreground}/x}}"

    def stop_app(self, pkg):
        self.stopped.append(pkg)

    def launch_app(self, pkg, activity=""):
        self.launched += 1
        self.foreground = pkg
        self.screen = HQ if self.install_at is not None else self.screen


def _run(bot, clock, **kw):
    return gu.update_game(bot, VisionEngine(0.8), TPL, lambda m: None,
                          clock=clock.now, sleep=clock.sleep, **kw)


def test_updates_and_relaunches():
    clock = Clock(); bot = FakeBot(clock, POPUP)
    assert _run(bot, clock).status == gu.UPDATED
    assert len(bot.taps) == 2 and bot.launched == 1
    assert clock.t >= 100                      # waited for the install, not a fixed 20s


def test_hq_breached_popup_is_not_an_update():
    clock = Clock(); bot = FakeBot(clock, BREACH)
    assert _run(bot, clock).status == gu.NO_UPDATE
    assert bot.taps == []


def test_returns_early_once_hq_is_visible():
    clock = Clock(); bot = FakeBot(clock, HQ)
    assert _run(bot, clock).status == gu.NO_UPDATE
    assert clock.t < 5


def test_popup_that_appears_late_is_still_caught():
    clock = Clock(); bot = FakeBot(clock, BLANK)
    def sleep(s):
        clock.sleep(s)
        if clock.t >= 10 and bot.screen is BLANK and bot.install_at is None:
            bot.screen = POPUP
    res = gu.update_game(bot, VisionEngine(0.8), TPL, lambda m: None,
                         clock=clock.now, sleep=sleep)
    assert res.status == gu.UPDATED


def test_no_update_button_fails_and_returns_to_game():
    clock = Clock(); bot = FakeBot(clock, POPUP, store=BLANK)
    assert _run(bot, clock).status == gu.FAILED
    assert "com.android.vending" in bot.stopped and bot.foreground == gu.GAME_PACKAGE


def test_stalled_download_times_out():
    clock = Clock(); bot = FakeBot(clock, POPUP, install_secs=10**6)
    assert _run(bot, clock).status == gu.FAILED
    assert "com.android.vending" in bot.stopped and bot.foreground == gu.GAME_PACKAGE
    assert clock.t < 700


def test_stop_request_abandons_the_wait():
    import threading
    clock = Clock(); bot = FakeBot(clock, POPUP, install_secs=10**6)
    stop = threading.Event()
    def sleep(s):
        clock.sleep(s)
        if clock.t > 30:
            stop.set()
    res = gu.update_game(bot, VisionEngine(0.8), TPL, lambda m: None,
                         stop_event=stop, clock=clock.now, sleep=sleep)
    assert res.status == gu.FAILED and clock.t < 40


def test_ad_over_the_game_is_closed_before_looking_for_the_popup():
    """Live 2026-12-28: MEmu's launcher opened a video ad over the game."""
    clock = Clock(); bot = FakeBot(clock, BLANK)
    bot.foreground = "com.microvirt.launcher2"
    def launch(pkg, activity=""):
        bot.launched += 1
        bot.foreground = pkg
        bot.screen = HQ if bot.install_at is not None else POPUP
    bot.launch_app = launch
    assert _run(bot, clock).status == gu.UPDATED
    assert "com.microvirt.launcher2" in bot.stopped
