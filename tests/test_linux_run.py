"""Offline tests (no emulator needed) for the Linux runner."""
import fcntl
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import linux_run  # noqa: E402
from adb_wrapper import ADBWrapper  # noqa: E402


@pytest.fixture(autouse=True)
def _own_lock(monkeypatch, tmp_path):
    """Keep tests independent of a bot that is really running."""
    monkeypatch.setattr(linux_run, "LOCK_FILE", tmp_path / "logs" / "run.lock")


class FakePhone(linux_run.Phone):
    """Answers `wm` like a real phone, keeping overrides in memory."""

    def __init__(self, **overrides):
        super().__init__("adb", "emulator-5580")
        self.overrides, self.commands = dict(overrides), []

    def shell(self, command, timeout=20):
        self.commands.append(command)
        out = ""
        for part in command.split("; "):
            words = part.split()
            if words[0] != "wm":
                continue
            if len(words) == 2:
                out = f"Physical {words[1]}: 1\n"
                if words[1] in self.overrides:
                    out += f"Override {words[1]}: {self.overrides[words[1]]}\n"
            elif words[2] == "reset":
                self.overrides.pop(words[1], None)
            else:
                self.overrides[words[1]] = words[2]
        return out


def test_only_ready_emulators_are_used():
    out = ("List of devices attached\n127.0.0.1:5581\tdevice\nemulator-5580\tdevice\n"
           "emulator-5554\toffline\nR58M\tdevice\n")
    assert linux_run.emulator_serials(out) == ["emulator-5580"]
    assert linux_run.Phone("adb", "emulator-5580").port == 5581


@pytest.mark.parametrize("before", [{}, {"size": "720x1600", "density": "300"}, {"size": "720x1600"}])
def test_screen_is_put_back_exactly(before):
    phone = FakePhone(**before)
    assert phone.set_bot_screen()
    assert phone.overrides == {"size": "540x960", "density": "180"}
    assert phone.restore_screen()
    assert phone.overrides == before


def test_screen_already_right_is_left_alone():
    phone = FakePhone(size="540x960", density="180")
    assert not phone.set_bot_screen()
    assert not phone.restore_screen()
    assert phone.overrides == {"size": "540x960", "density": "180"}


@pytest.mark.parametrize("name", ["full_preparedness", "shelter_upgrade", "buy_shield_using_diamonds"])
def test_unlisted_tasks_are_refused_before_touching_the_phone(monkeypatch, capsys, name):
    monkeypatch.setattr(linux_run, "pick_phone", lambda *a: pytest.fail("touched the phone"))
    assert linux_run.main([name]) == 2
    assert "safe list" in capsys.readouterr().err


def test_default_tasks_exist_and_never_tap_blind():
    for name in linux_run.DEFAULT_TASKS:
        views = [a for a in linux_run.load_task(name)["actions"] if a["action"] == "ensure_hq_view"]
        assert views and all(a["verify_retries"] > 0 for a in views)


def test_focus_check_reads_the_full_window_dump():
    """`dumpsys window windows` prints no focus on Android 16."""
    bot, seen = ADBWrapper(), []
    bot._device = SimpleNamespace(shell=lambda c: seen.append(c) or "mCurrentFocus=x\n")
    assert bot.get_foreground_app() == "mCurrentFocus=x"
    assert "window windows" not in seen[0]


class FakeEngine:
    """Reports the given (action, ok) pairs on each successive run of a task."""

    def __init__(self, *runs):
        self.runs, self.count = runs, 0

    def _run_task(self, task):
        for action, ok in self.runs[self.count]:
            self.on_action_complete(action, ok)
        self.count += 1
        return True


KEY, OPTIONAL = {"action": "tap", "required": True}, {"action": "tap", "required": False}


@pytest.mark.parametrize("runs, done, count", [
    ([[(KEY, True), (OPTIONAL, False)]], True, 1),   # optional misses are fine
    ([[(KEY, False)], [(KEY, True)]], True, 2),      # a pop-up ate the tap once
    ([[(KEY, False)], [(KEY, False)]], False, 2),    # never reported as done
])
def test_missed_key_steps_are_retried_then_reported(monkeypatch, runs, done, count):
    monkeypatch.setattr(linux_run, "reach_base", lambda *a, **k: True)
    engine = FakeEngine(*runs)
    assert linux_run.run_task(engine, {"name": "t"}) is done
    assert engine.count == count


def test_idle_time_uses_the_latest_touch():
    phone = FakePhone()
    phone.shell = lambda c, timeout=20: (
        " mLastUserActivityTime(excludingAttention)=3542231\n"
        "  lastUserActivityTime=3536687 (180000 ms ago)\n"
        "  lastUserActivityTimeNoChangeLights=3542231 (120000 ms ago)\n")
    assert phone.idle_minutes() == 2
    phone.shell = lambda c, timeout=20: "nothing useful"
    assert phone.idle_minutes() == 0    # unknown counts as in use


@pytest.mark.parametrize("idle, played", [(3, False), (30, True)])
def test_run_is_skipped_while_the_phone_is_in_use(monkeypatch, idle, played):
    phone, calls = FakePhone(), []
    phone.idle_minutes = lambda: idle
    monkeypatch.setattr(linux_run, "find_adb", lambda: "adb")
    monkeypatch.setattr(linux_run, "pick_phone", lambda *a: phone)
    monkeypatch.setattr(linux_run, "play", lambda *a: calls.append(a) or 0)
    assert linux_run.main(["--idle-minutes", "10"]) == 0
    assert bool(calls) is played


def test_an_emulator_that_was_already_open_is_left_open(monkeypatch):
    avd = linux_run.Avd("adb", "mine")
    monkeypatch.setattr(avd, "_running", lambda: ["emulator-5554", "emulator-5580"])
    monkeypatch.setattr(avd, "_name_of", {"emulator-5554": "other", "emulator-5580": "mine"}.get)
    monkeypatch.setattr(linux_run.subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    monkeypatch.setattr(linux_run.subprocess, "Popen", lambda *a, **k: pytest.fail("started one"))
    assert avd.start() == "emulator-5580"
    avd.stop()


def test_overlapping_runs_are_refused(monkeypatch, capsys):
    monkeypatch.setattr(linux_run, "run_on_phone", lambda *a: pytest.fail("ran twice"))
    linux_run.LOCK_FILE.parent.mkdir()
    with open(linux_run.LOCK_FILE, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert linux_run.main([]) == 2
    assert "still going" in capsys.readouterr().err
