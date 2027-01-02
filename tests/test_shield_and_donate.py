"""Offline tests for shield purchase and alliance donation (real screenshots)."""
import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from action_executor import ActionExecutor  # noqa: E402
from vision import VisionEngine  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def _actions(task):
    return json.loads((ROOT / "tasks" / task).read_text(encoding="utf-8"))["actions"]


def _img(name):
    return Image.open(FIX / name).convert("RGB")


class Bot:
    """Shows one screen at a time; a tap on the Back arrow moves to the next."""
    port = 21503

    def __init__(self, *screens):
        self.screens, self.at, self.taps = list(screens), 0, []

    def screenshot(self):
        return self.screens[self.at]

    def tap(self, x, y, *a, **k):
        self.taps.append((x, y))
        if x < 80 and y > 880:
            self.at = min(self.at + 1, len(self.screens) - 1)
        return True

    def swipe(self, *a, **k):
        return True


def _executor(bot, shield_type="24hr shield"):
    return ActionExecutor(bot, VisionEngine(0.7), template_dir=str(ROOT / "templates"),
                          farm_settings={"shield": {"shield_type": shield_type}})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch, tmp_path):
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)


def test_diamond_purchase_returns_all_the_way_to_hq():
    bot = Bot(_img("diamond_shop_items.png"), _img("vip_page.png"), _img("hq_view.png"))
    ex = _executor(bot)
    actions = _actions("buy_shield_using_diamonds.json")
    first_back = next(i for i, a in enumerate(actions) if a["action"] == "tap_first_found")
    for a in actions[first_back:]:
        ex.execute(a)
    assert bot.at == 2


def _store_step():
    return next(a for a in _actions("buy_shield_from_alliance_store.json")
                if a["action"] == "tap_template_from_setting")


def _store_with_other_numbers():
    """Same card, different stock / sales / price digits."""
    img = _img("alliance_store_24h_available.png")
    draw = ImageDraw.Draw(img)
    for box in ((138, 462, 250, 485), (138, 495, 250, 545), (70, 530, 135, 545), (100, 562, 225, 590)):
        draw.rectangle(box, fill=(60, 40, 20))
    return img


@pytest.mark.parametrize("shield_type,x_range", [("24hr shield", (62, 260)), ("8hr shield", (276, 475))])
def test_store_buys_the_selected_shield(shield_type, x_range):
    bot = Bot(_img("alliance_store_24h_available.png"))
    _executor(bot, shield_type).execute(_store_step())
    assert len(bot.taps) == 1
    x, y = bot.taps[0]
    assert x_range[0] < x < x_range[1] and 555 < y < 600


def test_store_card_match_ignores_the_changing_numbers():
    bot = Bot(_store_with_other_numbers())
    _executor(bot).execute(_store_step())
    assert len(bot.taps) == 1


def test_store_does_not_buy_8h_when_24h_is_selected():
    bot = Bot(_img("alliance_store_8h_only.png"))
    _executor(bot).execute(_store_step())
    assert bot.taps == []


def test_donate_taps_the_recommended_tech_not_its_badge():
    bot = Bot(_img("alliance_tech_tree.png"))
    step = next(a for a in _actions("donate_to_alliance.json")
                if a["action"] == "tap_template_or_ocr_pattern")
    _executor(bot).execute(step)
    x, y = bot.taps[0]
    assert abs(x - 377) < 20 and abs(y - 418) < 20


def test_research_leaves_no_menu_open():
    """Gather Alliance Building runs next and needs the Alliance icon."""
    bot = Bot(_img("research_techs_list.png"), _img("hq_view.png"))
    ex = _executor(bot)
    actions = _actions("research.json")
    last_assist = max(i for i, a in enumerate(actions)
                      if a.get("template") == "btn_research_ally_assist.png")
    # Start where the task's own first back tap has already happened.
    first_back = next(i for i in range(last_assist, len(actions))
                      if actions[i]["action"] == "tap_first_found")
    for a in actions[first_back + 1:]:
        ex.execute(a)
    assert bot.at == 1


@pytest.mark.parametrize("screen", ["search_panel_werewolf.png", "search_panel_succubus.png"])
def test_boomer_rally_finds_this_seasons_succubus(screen):
    bot = Bot(_img(screen))
    step = next(a for a in _actions("start_rally_on_boomer.json")
                if a.get("template") == "btn_boomer.png")
    _executor(bot).execute(step)
    assert len(bot.taps) == 1
    x, y = bot.taps[0]
    assert abs(x - 252) < 10 and abs(y - 640) < 10
