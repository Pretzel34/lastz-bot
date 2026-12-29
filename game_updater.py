"""
In-game update flow: popup -> GO -> Play Store -> Update -> wait -> relaunch.

Runs at startup only, before any task: BotEngine's focus recovery would
force-stop the Play Store if this happened mid-run.
"""
import re
import time
from dataclasses import dataclass
from pathlib import Path

GAME_PACKAGE = "com.readygo.barrel.gp"
GAME_ACTIVITY = "com.im30.aps.debug.UnityPlayerActivityCustom"
STORE_PACKAGE = "com.android.vending"

NO_UPDATE, UPDATED, FAILED = "no_update", "updated", "failed"

# Detect on the message text: the popup's X and title bar are shared with other
# "Tips" popups (e.g. "Your Headquarters has been breached").
T_POPUP = "popup_new_version.png"
T_GO = "btn_update_go.png"
T_CLOSE = "btn_close_update_tips.png"
T_UPDATE = "btn_update_button.png"
T_LOADED = ("btn_go_world.png", "btn_go_headquarters.png")

POPUP_WINDOW_S = 30      # how long to watch for the popup on a loading screen
STORE_WINDOW_S = 45      # Play Store page to show its Update button
INSTALL_TIMEOUT_S = 600  # ~100s observed for 568 MB
LOAD_WINDOW_S = 60       # first load after updating
MAX_INTRUDERS = 3        # ads to close before giving up on the popup


@dataclass
class UpdateResult:
    status: str
    message: str


def update_game(bot, vision, template_dir, log, stop_event=None,
                clock=time.monotonic, sleep=time.sleep) -> UpdateResult:
    tdir = Path(template_dir)

    def stopped():
        return stop_event is not None and stop_event.is_set()

    def poll(check, timeout, every=2.0):
        """Call check() until it returns something truthy, time runs out, or stop."""
        end = clock() + timeout
        while not stopped():
            found = check()
            if found or clock() >= end:
                return found
            sleep(every)
        return None

    def find(name, screen=None):
        match = vision.find_template(screen or bot.screenshot(), str(tdir / name))
        return match if match.found else None

    def version():
        m = re.search(r"versionCode=(\d+)",
                      bot.shell(f"dumpsys package {GAME_PACKAGE}") or "")
        return m.group(1) if m else None

    def popup_or_loaded():
        if close_intruder():
            return "intruder"
        screen = bot.screenshot()
        if find(T_POPUP, screen):
            return "popup"
        return "loaded" if any(find(t, screen) for t in T_LOADED) else None

    def close_intruder():
        """Ads can open another app over the game; close it and bring the game back."""
        m = re.search(r"u0 ([\w.]+)/", bot.get_foreground_app() or "")
        if not m or m.group(1) == GAME_PACKAGE:
            return False
        log(f"  ⚠ '{m.group(1)}' is covering the game — closing it")
        bot.stop_app(m.group(1))
        bot.launch_app(GAME_PACKAGE, GAME_ACTIVITY)
        sleep(3.0)
        return True

    def give_up(reason):
        log(f"  ⚠ Game update failed: {reason} — continuing on the current version")
        # Stopping the Play Store keeps a late install from killing the game mid-task
        bot.stop_app(STORE_PACKAGE)
        bot.launch_app(GAME_PACKAGE, GAME_ACTIVITY)
        sleep(3.0)
        screen = bot.screenshot()
        close = find(T_CLOSE, screen) if find(T_POPUP, screen) else None
        if close:
            bot.tap(close.x, close.y)
        return UpdateResult(FAILED, f"Game update failed: {reason}")

    for _ in range(MAX_INTRUDERS + 1):
        seen = poll(popup_or_loaded, POPUP_WINDOW_S)
        if seen != "intruder":   # a closed ad restarts the watch window
            break
    if seen != "popup":
        return UpdateResult(NO_UPDATE, "No update popup")

    before = version()
    if before is None:
        return give_up("could not read the installed version")
    log(f"  ⬆ New game version detected (installed versionCode {before}) — updating")

    go = poll(lambda: find(T_GO), 10)
    if not go:
        return give_up("GO button not found")
    bot.tap(go.x, go.y)

    button = poll(lambda: STORE_PACKAGE in bot.get_foreground_app() and find(T_UPDATE),
                  STORE_WINDOW_S)
    if not button:
        return give_up("no Update button in the Play Store "
                       "(check that Google Play is signed in on this instance)")
    bot.tap(button.x, button.y)
    log("  ⏳ Downloading and installing...")

    after = poll(lambda: version() not in (None, before) and version(),
                 INSTALL_TIMEOUT_S, every=5.0)
    if not after:
        return give_up("stopped by request" if stopped()
                       else f"install not finished after {INSTALL_TIMEOUT_S}s")

    log(f"  ✓ Installed versionCode {after} — relaunching")
    bot.launch_app(GAME_PACKAGE, GAME_ACTIVITY)
    # A popup over HQ can hide the buttons; startup_dismiss handles it next
    poll(lambda: any(find(t) for t in T_LOADED), LOAD_WINDOW_S)
    return UpdateResult(UPDATED, f"Game updated ({before} → {after})")
