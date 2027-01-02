"""A search panel left open must not strand every task after it."""
from test_shield_and_donate import ROOT, _img, no_sleep  # noqa: F401
from action_executor import ActionExecutor
from vision import VisionEngine


class World:
    """Search panel open: only a tap on the map closes it."""
    port = 21503

    def __init__(self, panel_open=True):
        self.panel, self.taps = panel_open, []

    def screenshot(self):
        return _img("world_search_panel.png" if self.panel else "world_view.png")

    def tap(self, x, y, *a, **k):
        self.taps.append((x, y))
        if self.panel and y < 450:
            self.panel = False
        return True


def _run(bot):
    ex = ActionExecutor(bot, VisionEngine(0.7), template_dir=str(ROOT / "templates"))
    return ex.execute({"action": "ensure_hq_view"})


def test_closes_the_search_panel_then_returns_to_hq():
    bot = World()
    _run(bot)
    assert not bot.panel
    assert bot.taps[-1] == (491, 917)


def test_does_not_tap_the_map_when_no_panel_is_open():
    bot = World(panel_open=False)
    _run(bot)
    assert bot.taps == [(491, 917)]
