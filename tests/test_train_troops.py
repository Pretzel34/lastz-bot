"""Offline tests for the camp-based troop training flow (real screenshots)."""
import json

import pytest

from test_shield_and_donate import ROOT, _img, no_sleep  # noqa: F401
from action_executor import ActionExecutor
from vision import VisionEngine

ARROW = (510, 468)


class Screens:
    """HQ view until the training screen opens; the right arrow cycles troop type."""
    port = 21503

    def __init__(self, *screens):
        self.screens, self.at, self.taps = [_img(s) for s in screens], 0, []

    def screenshot(self):
        return self.screens[self.at]

    def tap(self, x, y, *a, **k):
        self.taps.append((x, y))
        if abs(x - ARROW[0]) < 20 and abs(y - ARROW[1]) < 20:
            self.at = (self.at + 1) % len(self.screens)
        return True

    def swipe(self, *a, **k):
        return True


def _run(bot, start_at, **settings):
    """Run the task from its training-screen guard onward, following skip_to."""
    ex = ActionExecutor(bot, VisionEngine(0.7), template_dir=str(ROOT / "templates"),
                        farm_settings={"train_troops": settings})
    actions = json.loads((ROOT / "tasks" / "train_troops.json").read_text(encoding="utf-8"))["actions"]
    i = next(n for n, a in enumerate(actions) if a["action"] == "if_template_found")
    while i < len(actions):
        result = ex.execute(actions[i])
        i = result.skip_to if result.skip_to is not None else i + 1
    return bot.taps


def _trains(taps):
    return [t for t in taps if 300 < t[0] < 490 and 890 < t[1] < 945]


SHOOTER = {"enable_shooter": True, "shooter_level": "Promote Troops"}


def test_arrows_across_to_shooter_then_trains():
    bot = Screens("train_assaulter_busy.png", "train_shooter_idle.png")
    taps = _run(bot, 0, **SHOOTER)
    assert bot.at == 1
    assert len(_trains(taps)) == 1


def test_promote_keeps_the_preselected_highest_tier():
    taps = _run(Screens("train_shooter_idle.png"), 0, **SHOOTER)
    assert not [t for t in taps if 740 < t[1] < 840]


def test_never_taps_speed_up_when_training_is_in_progress():
    bot = Screens("train_assaulter_busy.png")
    taps = _run(bot, 0, enable_assaulter=True, assaulter_level="Promote Troops")
    assert not _trains(taps)


def test_does_not_train_the_wrong_type_if_target_is_never_found():
    bot = Screens("train_assaulter_busy.png")
    assert not _trains(_run(bot, 0, **SHOOTER))


def test_does_nothing_if_training_screen_did_not_open():
    taps = _run(Screens("hq_view.png"), 0, **SHOOTER)
    assert taps == []
