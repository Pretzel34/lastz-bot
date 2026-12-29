"""
linux_run.py
============
Runs bot tasks on Linux against Google's Android Emulator, without the GUI or
the Windows-only launcher.

    python linux_run.py --list            show the tasks
    python linux_run.py                   run the default (safe) tasks
    python linux_run.py help_allies       run chosen tasks
    python linux_run.py --check           connect and report, run no task
    python linux_run.py --start-avd NAME --idle-minutes 10
                                          for timers: start the emulator if it is
                                          off, skip if the phone is being used

The phone is switched to 540x960 (the size the templates were made at) for the
run and put back afterwards. Only the default tasks run freely; any other may
spend, use up or fight, and is refused unless --allow-risky is given.
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TASKS_DIR = ROOT / "tasks"
LOCK_FILE = ROOT / "logs" / "linux_run.lock"  # held while a run is going
PACKAGE = "com.readygo.barrel.gp"
ACTIVITY = "com.im30.aps.debug.UnityPlayerActivityCustom"
SIZE, DENSITY = "540x960", "180"

# Collect-only tasks that were read step by step, in the order they run. Every
# other task is refused by default: many spend resources, speed-ups or diamonds,
# or send troops, and some only do so through other tasks they call.
DEFAULT_TASKS = [
    "read_mail_if_present",
    "collect_vip_rewards",
    "help_allies",
    "collect_alliance_gift",
    "collect_radar",
]

class RunError(Exception):
    """A problem to show the user without a traceback."""


# ── Tasks ────────────────────────────────────────────────────────────────────

def load_task(name: str) -> dict:
    path = TASKS_DIR / f"{name}.json"
    if not path.exists():
        raise RunError(f"No task called '{name}'. See --list.")
    data = json.loads(path.read_text(encoding="utf-8"))
    task = data if isinstance(data, dict) else {"actions": data}
    task["name"] = name
    for action in task["actions"]:
        # Without this, an unrecognised screen gets one blind tap and the task
        # carries on. With it, the bot backs out and gives up if still lost.
        if action.get("action") == "ensure_hq_view":
            action.setdefault("verify_retries", 5)
    return task


# ── Phone ────────────────────────────────────────────────────────────────────

def find_adb() -> str:
    sdks = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
            Path.home() / "Android" / "Sdk"]
    for sdk in filter(None, sdks):
        candidate = Path(sdk) / "platform-tools" / "adb"
        if candidate.exists():
            return str(candidate)
    found = shutil.which("adb")
    if not found:
        raise RunError("adb not found. Install Android platform-tools or set ANDROID_HOME.")
    return found


def emulator_serials(devices_output: str) -> list:
    """Serials of ready emulators in `adb devices` output."""
    return re.findall(r"^(emulator-\d+)\s+device\b", devices_output, re.M)


class Phone:
    """One emulator, driven through the adb program so that cleanup still works
    after the engine has dropped its own connection."""

    def __init__(self, adb: str, serial: str):
        self.adb, self.serial = adb, serial
        # emulator-5580 is the console port; its adb port is always one higher.
        self.port = int(serial.rsplit("-", 1)[1]) + 1
        self._saved = None

    def shell(self, command: str, timeout: int = 20) -> str:
        done = subprocess.run([self.adb, "-s", self.serial, "shell", command],
                              capture_output=True, text=True, timeout=timeout)
        return done.stdout

    def has_game(self) -> bool:
        return f"package:{PACKAGE}\n" in self.shell(f"pm list packages {PACKAGE}").replace("\r", "")

    def idle_minutes(self) -> float:
        """Minutes since the phone was last touched (0 if it does not say)."""
        ages = re.findall(r"lastUserActivityTime\w*=\d+ \((\d+) ms ago\)", self.shell("dumpsys power"))
        return min(map(int, ages)) / 60000 if ages else 0

    def _override(self, what: str):
        match = re.search(r"Override \w+: (\S+)", self.shell(f"wm {what}"))
        return match.group(1) if match else None

    def set_bot_screen(self) -> bool:
        """Switch to the bot's screen size. Returns True if anything changed."""
        self._saved = {what: self._override(what) for what in ("size", "density")}
        if self._saved == {"size": SIZE, "density": DENSITY}:
            return False
        self.shell(f"wm size {SIZE}; wm density {DENSITY}")
        return True

    def restore_screen(self) -> bool:
        """Undo set_bot_screen. Returns True if anything changed."""
        if self._saved in (None, {"size": SIZE, "density": DENSITY}):
            return False
        for what, value in self._saved.items():
            self.shell(f"wm {what} {value or 'reset'}")
        self._saved = None
        return True

    def restart_game(self):
        # A game already open when the size changes is shown shrunk in a frame,
        # so it has to start after the change.
        self.shell(f"am force-stop {PACKAGE}")
        time.sleep(1)
        self.shell(f"am start -n {PACKAGE}/{ACTIVITY}")


def pick_phone(adb: str, serial: str = None) -> Phone:
    out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=30).stdout
    serials = emulator_serials(out)
    if serial:
        if serial not in serials:
            raise RunError(f"{serial} is not running. Running: {', '.join(serials) or 'none'}")
        serials = [serial]
    if not serials:
        raise RunError("No Android emulator is running. Start yours first, then try again.")
    phones = [p for p in (Phone(adb, s) for s in serials) if p.has_game()]
    if not phones:
        raise RunError(f"Last Z is not installed on: {', '.join(serials)}")
    if len(phones) > 1:
        raise RunError("Several emulators have Last Z. Choose one with --serial: "
                       + ", ".join(p.serial for p in phones))
    return phones[0]


class Avd:
    """An emulator started, hidden, for one run and closed again afterwards."""

    def __init__(self, adb: str, name: str):
        self.adb, self.name, self.process, self.serial = adb, name, None, None

    def _running(self) -> list:
        out = subprocess.run([self.adb, "devices"], capture_output=True, text=True, timeout=30).stdout
        return re.findall(r"^(emulator-\d+)\s", out, re.M)

    def _name_of(self, serial: str) -> str:
        out = subprocess.run([self.adb, "-s", serial, "emu", "avd", "name"],
                             capture_output=True, text=True, timeout=20).stdout
        return out.split("\n")[0].strip()

    def start(self, timeout: int = 180) -> str:
        """Return its serial, starting it only if it is not already running."""
        before = self._running()
        for serial in before:
            if self._name_of(serial) == self.name:
                return serial
        port = next(p for p in range(5580, 5680, 2) if f"emulator-{p}" not in before)
        program = Path(self.adb).parent.parent / "emulator" / "emulator"
        if not program.exists():
            raise RunError(f"The emulator program is not at {program}")
        print(f"Starting {self.name}, hidden, on port {port}...")
        self.serial = f"emulator-{port}"
        with open(ROOT / "logs" / "emulator.log", "w") as log:
            self.process = subprocess.Popen(
                [str(program), "-avd", self.name, "-port", str(port), "-no-window", "-no-audio",
                 "-no-boot-anim", "-gpu", "host"], stdout=log, stderr=subprocess.STDOUT)
        phone, deadline = Phone(self.adb, self.serial), time.time() + timeout
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RunError(f"{self.name} closed while starting. See logs/emulator.log")
            if phone.shell("getprop sys.boot_completed").strip() == "1":
                return self.serial
            time.sleep(2)
        raise RunError(f"{self.name} did not start within {timeout}s")

    def stop(self):
        """Close the emulator, but only if start() opened it."""
        if self.process is None or self.process.poll() is not None:
            return
        print(f"Closing {self.name}...")
        subprocess.run([self.adb, "-s", self.serial, "emu", "kill"], capture_output=True, timeout=30)
        try:
            self.process.wait(60)
        except subprocess.TimeoutExpired:
            self.process.terminate()


# ── Running ──────────────────────────────────────────────────────────────────

BASE_VIEWS = ("btn_go_world.png", "btn_go_headquarters.png")  # base, world map
POPUP_CLOSERS = ("btn_alliance_victory.png", "btn_close_endless_night.png",
                 "btn_close_update_tips.png")  # red X buttons shared by many pop-ups


def find(engine, screen, name: str):
    return engine.vision.find_template(screen, str(ROOT / "templates" / name))


def reach_base(engine, timeout: int, settle: float = 6) -> bool:
    """Wait for the base or world map, closing pop-ups on the way. It must show
    twice, `settle` seconds apart, because pop-ups arrive just after loading."""
    deadline, seen = time.time() + timeout, False
    while time.time() < deadline:
        screen = engine.bot.screenshot()
        if any(find(engine, screen, n).found for n in BASE_VIEWS):
            if seen:
                return True
            seen = True
            time.sleep(settle)
            continue
        seen = False
        for name in POPUP_CLOSERS:
            match = find(engine, screen, name)
            if match.found:
                print(f"Closing a pop-up ({name})")
                engine.bot.tap(match.x, match.y)
                break
        time.sleep(3)
    return False


def run_task(engine, task: dict, attempts: int = 2) -> bool:
    """Run a task, retrying once if a key step was missed. The engine itself
    counts a task as done even when a required button was never found."""
    for attempt in range(attempts):
        missed = []
        engine.on_action_complete = lambda action, ok: (
            missed.append(action.get("template", action["action"]))
            if not ok and action.get("required") is True else None)
        if engine._run_task(task) and not missed:
            return True
        print(f"'{task['name']}' missed: {', '.join(missed) or 'a required step'}")
        if attempt + 1 < attempts and not reach_base(engine, 45, settle=2):
            break
    return False


def run(args) -> int:
    names = args.tasks or DEFAULT_TASKS
    tasks = [load_task(n) for n in names]
    refused = [n for n in names if n not in DEFAULT_TASKS]
    if refused and not args.allow_risky:
        raise RunError(f"Not on the safe list: {', '.join(refused)}. These may spend, use up or "
                       "fight. Read the task file, then add --allow-risky to run it anyway.")

    LOCK_FILE.parent.mkdir(exist_ok=True)
    with open(LOCK_FILE, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunError("Another run is still going.")
        return run_on_phone(args, tasks)


def run_on_phone(args, tasks: list) -> int:
    def on_signal(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    adb = find_adb()
    avd = Avd(adb, args.start_avd) if args.start_avd else None
    try:
        phone = pick_phone(adb, avd.start() if avd else args.serial)
        print(f"Phone: {phone.serial} (adb port {phone.port})")
        started = avd is not None and avd.process is not None
        if not started and phone.idle_minutes() < args.idle_minutes:
            print(f"Skipped: the phone was used in the last {args.idle_minutes} minutes.")
            return 0
        return play(args, tasks, phone)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    finally:
        if avd:
            avd.stop()


def play(args, tasks: list, phone: Phone) -> int:
    os.chdir(ROOT)  # the engine writes logs/ relative to the current folder
    from bot_engine import BotEngine
    engine = BotEngine(str(ROOT / "config.json"))
    engine.config["emulator"].update(host="127.0.0.1", ports=[phone.port], type="AndroidEmulator")
    try:
        if phone.set_bot_screen() or not phone.shell(f"pidof {PACKAGE}").strip():
            print(f"Screen set to {SIZE}; restarting the game at that size...")
            phone.restart_game()
        if not engine.connect():
            raise RunError(f"Could not connect to 127.0.0.1:{phone.port}")
        if not reach_base(engine, args.load_timeout):
            engine.bot.screenshot_save("logs/not_ready.png")
            raise RunError("The game did not reach the base or map. See logs/not_ready.png")
        print("Game is ready.")
        if args.check:
            return 0
        results = {task["name"]: run_task(engine, task) for task in tasks}
        print("\nResults:")
        for name, ok in results.items():
            print(f"  {'done      ' if ok else 'INCOMPLETE'}  {name}")
        return 0 if all(results.values()) else 1
    finally:
        if not args.keep_screen:
            if phone.restore_screen():
                phone.restart_game()
            print("Phone screen size put back.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run Last Z bot tasks on Linux.")
    parser.add_argument("tasks", nargs="*", help="task names (default: the safe set)")
    parser.add_argument("--list", action="store_true", help="list tasks and exit")
    parser.add_argument("--check", action="store_true", help="only connect and check the game loads")
    parser.add_argument("--serial", help="emulator to use, e.g. emulator-5554")
    parser.add_argument("--start-avd", metavar="NAME",
                        help="use this virtual device, starting it hidden if it is off")
    parser.add_argument("--idle-minutes", type=int, default=0, metavar="N",
                        help="skip the run if the phone was touched in the last N minutes")
    parser.add_argument("--allow-risky", action="store_true",
                        help="allow tasks that are not on the safe list")
    parser.add_argument("--keep-screen", action="store_true", help=f"leave the phone at {SIZE}")
    parser.add_argument("--load-timeout", type=int, default=180, help="seconds to wait for the game")
    args = parser.parse_args(argv)
    if args.list:
        for path in sorted(TASKS_DIR.glob("*.json"), key=lambda p: p.stem.lower()):
            mark = "default" if path.stem in DEFAULT_TASKS else "needs --allow-risky"
            print(f"{path.stem:45}{mark}")
        return 0
    try:
        return run(args)
    except RunError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
