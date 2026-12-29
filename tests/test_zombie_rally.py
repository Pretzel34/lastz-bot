"""Offline tests for the Rally on Zombie task (real screenshots)."""
import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from action_executor import ActionExecutor, ActionStatus  # noqa: E402
from vision import VisionEngine  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
TASK = ROOT / "tasks" / "start_rally_on_zombie.json"


def _actions():
    return json.loads(TASK.read_text(encoding="utf-8"))["actions"]


def _find(screen, template):
    img = Image.open(FIX / screen).convert("RGB")
    return VisionEngine(0.8).find_template(img, str(ROOT / "templates" / template))


def test_werewolf_tile_found_whether_or_not_selected():
    for screen in ("search_panel_werewolf.png", "search_panel_succubus.png"):
        m = _find(screen, "btn_zombie_s4.png")
        assert m.found and abs(m.x - 124) < 8 and abs(m.y - 640) < 8


def test_every_template_in_the_task_exists():
    names = []
    for a in _actions():
        for k, v in a.items():
            if k.endswith("template") and isinstance(v, str):
                names.append(v)
        names += a.get("fallback_templates", [])
    missing = [n for n in names
               if "{value}" not in n and not (ROOT / "templates" / n).exists()]
    assert missing == []


def test_zombie_count_is_separate_from_boomer_rallies(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    class Bot:
        port = 21503

    ex = ActionExecutor(Bot(), VisionEngine(0.8), farm_settings={
        "rally": {"max_rallies_per_day": 0, "max_zombie_rallies_per_day": 2}})
    monkeypatch.setattr(ex, "_current_server_date", lambda: "2026-12-29")
    by_name = {a["action"]: a for a in _actions()}
    check, record = by_name["rally_count_check"], by_name["rally_count_record"]

    for _ in range(2):
        assert ex.execute(check).status == ActionStatus.SUCCESS
        ex.execute(record)
    assert ex.execute(check).status == ActionStatus.ABORT_TASK
    counts = json.loads((tmp_path / "logs" / "rally_counts.json").read_text())
    assert counts == {"21503_2026-12-29_zombie": 2}


def test_raptor_tile_found_whether_or_not_selected():
    for screen in ("search_panel_raptor.png", "search_panel_stegosaurus.png"):
        m = _find(screen, "btn_zombie_s3.png")
        assert m.found and abs(m.x - 124) < 8 and abs(m.y - 640) < 8


def test_each_season_tile_does_not_match_the_other_season():
    # 0.7 is the installed bot's vision_confidence
    for screen, template in (("search_panel_raptor.png", "btn_zombie_s4.png"),
                             ("search_panel_werewolf.png", "btn_zombie_s3.png")):
        assert _find(screen, template).confidence < 0.65


def test_task_tries_both_seasons():
    tile = next(a for a in _actions() if a.get("template") == "btn_zombie_s4.png")
    assert "btn_zombie_s3.png" in tile["fallback_templates"]


def test_level_adjuster_can_cross_the_whole_slider():
    """One attempt per level: the live 2026-12-29 run needed 49 of 50 to go 3 -> 51."""
    a = next(a for a in _actions() if a["action"] == "adjust_boomer_level")
    assert a["max_attempts"] > a["max_level"] - a["min_level"] + 1
