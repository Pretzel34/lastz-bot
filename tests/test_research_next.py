"""A finished (or locked) research selection moves on to the next open card."""
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from action_executor import ActionExecutor  # noqa: E402
from adb_wrapper import ADBWrapper  # noqa: E402,F401
from vision import VisionEngine  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


class TechsList:
    """The real Techs list: a swipe up shows the bottom, a swipe down the top."""
    port = 21503

    def __init__(self, at_bottom=False):
        self.screens = [Image.open(FIX / n).convert("RGB")
                        for n in ("techs_top.png", "techs_bottom.png")]
        self.at, self.taps = int(at_bottom), []

    def screenshot(self):
        return self.screens[self.at]

    def tap(self, x, y, *a, **k):
        self.taps.append((self.at, x, y))
        return True

    def swipe(self, x1, y1, x2, y2, *a, **k):
        self.at = int(y2 < y1)
        return True


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch, tmp_path):
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)


def _pick(selection, at_bottom=False):
    bot = TechsList(at_bottom)
    ex = ActionExecutor(bot, VisionEngine(0.7), template_dir=str(ROOT / "templates"),
                        farm_settings={"research": {"research_in": selection}})
    ex.execute({"action": "tap_selected_research", "max_scrolls": 1})
    return bot.taps


def _assert_tapped(taps, screen, x, y_top, y_bottom):
    assert len(taps) == 1, taps
    at, tx, ty = taps[0]
    assert at == screen and abs(tx - x) < 66 and y_top <= ty <= y_bottom, taps


def test_unfinished_selection_is_tapped_as_chosen():
    _assert_tapped(_pick("Rapid Growth"), 0, 411, 586, 739)


@pytest.mark.parametrize("selection", ["New Home", "Shelter Building", "Elite Troops"])
def test_finished_selection_moves_to_the_next_open_card(selection):
    _assert_tapped(_pick(selection), 0, 118, 401, 553)          # Hero Training


def test_finished_card_in_the_middle_moves_to_its_neighbour():
    _assert_tapped(_pick("HQ Management"), 0, 411, 401, 553)    # Military Strategies


def test_finished_card_below_the_fold_moves_on_after_scrolling():
    _assert_tapped(_pick("Alliance Recognition"), 1, 264, 526, 679)  # Fully Armed


def test_locked_last_card_wraps_back_to_the_top():
    _assert_tapped(_pick("Age of Steel"), 0, 118, 401, 553)     # Hero Training


def test_locked_card_is_skipped():
    _assert_tapped(_pick("Peace Shield"), 0, 411, 586, 739)     # Rapid Growth
