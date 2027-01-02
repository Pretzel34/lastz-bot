"""
action_executor.py
==================
Executes individual bot actions by combining ADBWrapper + VisionEngine.

Each action is a dict with an "action" key and parameters.
The ActionExecutor interprets and runs them one at a time.

This is the bridge between your task definitions and the actual device.
"""

import time
import logging
from typing import Optional, Callable
from dataclasses import dataclass, field
from enum import Enum

from adb_wrapper import ADBWrapper
from vision import VisionEngine, MatchResult
from paths import get_resource_dir
import game_updater


# ---------------------------------------------------------------------------
# Result Types
# ---------------------------------------------------------------------------

class ActionStatus(Enum):
    SUCCESS      = "success"
    FAILED       = "failed"
    SKIPPED      = "skipped"
    TIMEOUT      = "timeout"
    ABORT_TASK   = "abort_task"
    RESTART_TASK = "restart_task"


@dataclass
class ActionResult:
    status: ActionStatus
    action: dict
    message: str = ""
    duration_ms: int = 0
    match: Optional[MatchResult] = None
    skip_to: Optional[int] = None  # 0-indexed action index to jump to next

    def __bool__(self):
        return self.status == ActionStatus.SUCCESS


# ---------------------------------------------------------------------------
# Server clock / event-cycle helpers
# ---------------------------------------------------------------------------
# Shared by the in-game buster-day gate and the GUI's pre-buster trigger so
# the two can never disagree on when the window opens.

PRE_BUSTER_WINDOW_START = (23, 50)   # server time-of-day the pre-buster window opens
PRE_BUSTER_GRACE_END    = (0, 10)    # window tail after midnight on buster day


def estimate_server_datetime():
    """
    Best-estimate current server datetime: the server date+time recorded in
    logs/server_time.json plus the local wall-clock time elapsed since
    recorded_at. Returns a datetime, or None if no usable capture exists.
    """
    import json as _json
    from datetime import datetime as _dt, timedelta as _td
    from pathlib import Path as _Path

    try:
        p = _Path("logs/server_time.json")
        if not p.exists():
            return None
        data = _json.loads(p.read_text(encoding="utf-8"))
        date_str = data.get("date") or data.get("server_date")
        time_str = data.get("time") or data.get("server_time") or "0:0"
        if not date_str:
            return None
        y, mo, d = (int(x) for x in date_str.split("-"))
        tp = [int(x) for x in time_str.split(":")]
        while len(tp) < 3:
            tp.append(0)
        recorded = _dt(y, mo, d, tp[0], tp[1], tp[2])
        try:
            elapsed = _dt.now() - _dt.fromisoformat(data.get("recorded_at", ""))
        except Exception:
            elapsed = _td(0)
        return recorded + elapsed
    except Exception:
        return None


def resolve_server_day(server_date_str):
    """
    Resolve the game's Day 1-7 cycle number for a server date string
    (non-padded "YYYY-M-D"). Returns (day, source) or None.

    Sources, in priority order:
      1. "event calendar capture" — the "Day N" header captured by
         read_current_fp_event (logs/fp_current_event.json), projected
         forward across server midnights since capture.
      2. "server date weekday" — ISO weekday of the server date (assumes
         the cycle starts on Monday).

    Deliberately no local-date fallback — callers that want one (the
    in-game gate) add it themselves; automation triggers must never fire
    on local-clock guesses.
    """
    import json as _json
    from datetime import date as _date
    from pathlib import Path as _Path

    if not server_date_str:
        return None
    try:
        y2, m2, d2 = (int(x) for x in str(server_date_str).split("-"))
        server_date = _date(y2, m2, d2)
    except (ValueError, TypeError):
        return None

    try:
        p = _Path("logs/fp_current_event.json")
        if p.exists():
            data     = _json.loads(p.read_text(encoding="utf-8"))
            cap_day  = data.get("day")
            cap_date = data.get("day_server_date")
            if cap_day and cap_date:
                y1, m1, d1 = (int(x) for x in str(cap_date).split("-"))
                elapsed = (server_date - _date(y1, m1, d1)).days
                return ((int(cap_day) - 1 + elapsed) % 7 + 1, "event calendar capture")
    except Exception:
        pass

    return (server_date.isoweekday(), "server date weekday")


# ---------------------------------------------------------------------------
# Action Executor
# ---------------------------------------------------------------------------

class ActionExecutor:
    """
    Executes individual actions against a connected ADB device.

    Supported actions:
        tap                  - tap at x, y coordinates
        tap_template         - find template on screen and tap it
        tap_text             - find text on screen and tap it
        swipe                - swipe between two points
        press_back           - press Android back button
        press_home           - press Android home button
        press_enter          - press enter key
        type_text            - type a string
        launch_app           - launch app by package name
        stop_app             - force stop an app
        wait                 - wait N seconds
        wait_for_template    - wait until template appears
        wait_for_template_gone - wait until template disappears
        screenshot           - take and save a screenshot
        if_template_tap          - tap template only if it exists (no fail if missing)
        repeat_if_template       - keep tapping template until it disappears
        scroll_down              - scroll down on screen
        scroll_up                - scroll up on screen
        verify_setting_template  - check if a template matching a setting value is on screen
        adjust_boomer_level      - detect boomer level and tap +/- to reach the setting target
        compare_resources        - OCR resource panel and compare two resource values (e.g. wood < food)
        read_resource_priority   - screenshot resource panel, rank by Total RSS ascending, save to logs/resource_priority.json
        read_server_time         - OCR Apocalypse Time screen, save server date/time to logs/server_time.json
        read_local_time          - OCR local time panel, save to logs/local_time.json
        ensure_server_time_mode  - if panel is showing local time, tap btn_alternate_time.png to switch to server time
        ensure_local_time_mode   - if panel is showing server time, tap btn_alternate_time.png to switch to local time
        skip_if_server_time_fresh - ABORT_TASK if logs/server_time.json was written within the last 24 hours
        skip_if_done_today       - ABORT_TASK if task_key was already completed on today's server date for this farm
        mark_done_today          - record task_key as completed on today's server date for this farm
        read_fp_schedule         - OCR Full Preparedness Event Calendar and save today's time→task schedule (self-skips if already current)
        dispatch_fp_task         - derive current server time, look up fp_schedule.json, run the matching child task
        loop_until_template      - run on_each actions repeatedly until any of the specified templates appears
        run_task_if_template     - run a sub-task JSON only if an identifying template is visible; silently skips if not found
        tap_template_from_setting - tap the template mapped from a farm-setting value, scrolling down to find it
        skip_to_unless_setting   - jump to a later step unless a farm-setting toggle is truthy
        select_troop_level       - scroll the level carousel left to find/tap the level a farm setting targets
    """

    def __init__(
        self,
        bot: ADBWrapper,
        vision: VisionEngine,
        template_dir: str = "templates",
        log_callback: Optional[Callable[[str], None]] = None,
        farm_settings: Optional[dict] = None,
        stop_event=None,
        emulator_type: str = "MEmu",
    ):
        self.bot = bot
        self.vision = vision
        self.template_dir = template_dir.rstrip("/\\")
        self.log_callback = log_callback
        self.logger = logging.getLogger("ActionExecutor")
        self.farm_settings: dict = farm_settings or {}
        self._stop_event = stop_event  # threading.Event from BotEngine, or None
        self._formations_sent = 0      # tracks how many gather formations have been dispatched this session
        self._used_slot_indices: set = set()  # slot indices already tapped this session (0-based)
        self.emulator_type = emulator_type
        self._flags: dict = {}         # session flags set via 'set_flag', read via 'if_flag'/'if_not_flag'
        # Set externally (gui.py) for a manually-triggered pre-buster shield test —
        # makes skip_unless_enemy_buster_day treat it as the real pre-buster window
        # regardless of actual server day/time, so a test exercises the full shield
        # flow instead of stopping at the day gate. Never set outside a test run.
        self.pre_buster_test_mode = False

    def reset_flags(self):
        """Clear session flags set via 'set_flag'. Called by BotEngine at the start of each task."""
        self._flags = {}
        # Per-task rally outcome, read by BotEngine to detect consecutive failed rallies
        self.rally_recorded = False     # a march was confirmed and counted this task
        self.rally_limit_hit = False    # rally_count_check aborted: daily limit reached

    def set_farm_settings(self, settings: dict):
        """Update farm task settings (e.g. rally.boomer_level). Called by BotEngine before each task."""
        self.farm_settings = settings or {}

    _GAME_PACKAGE = "com.readygo.barrel.gp"

    def _check_frozen_screen(self, screenshot, context: str) -> bool:
        """
        Called after a multi-position scroll search comes up completely empty.
        A blank/uniform screenshot after scrolling to several different
        positions isn't "nothing to collect" — no template could ever match
        that, so it means the game has frozen or crashed to a blank frame.
        Force-restarts the game immediately rather than leaving it to the
        farm-level watchdog, which can take up to max_farm_timeout minutes.

        Returns True if a freeze was detected (and a restart attempted).
        """
        if not self.vision.is_blank_screen(screenshot):
            return False
        self._log(f"  ⚠ Screen appears frozen/blank ({context}) — force-restarting the game")
        try:
            self.bot.stop_app(self._GAME_PACKAGE)
            time.sleep(1.0)
            self.bot.launch_app(self._GAME_PACKAGE)
            time.sleep(5.0)
            # Wait for the game to actually reach HQ/world. Returning after a fixed
            # 5s let the next step hit a still-loading (blank) screen and trigger
            # another restart, cascading 7-11 times and killing the load each time.
            ready = False
            deadline = time.time() + 120.0
            while time.time() < deadline:
                try:
                    shot = self.bot.screenshot()
                    if not self.vision.is_blank_screen(shot):
                        for _nm in ("btn_go_world.png", "btn_go_headquarters.png",
                                    "btn_go_to_world_view.png", "btn_go_to_world_view_universal.png",
                                    "btn_go_to_hq_view.png"):
                            if self.vision.find_template(shot, self._template_path(_nm), threshold=0.8).found:
                                ready = True
                                break
                except Exception:
                    pass
                if ready:
                    break
                time.sleep(3.0)
            if ready:
                self._log("  ✓ Game restarted after frozen-screen detection (HQ/world reached)")
            else:
                self._log("  ⚠ Game restarted after frozen-screen detection but HQ/world not seen within 120s")
        except Exception as e:
            self._log(f"  ⚠ Frozen-screen restart failed: {e}")
        return True

    @staticmethod
    def _is_device_disconnect(message: str) -> bool:
        """
        Mirrors bot_engine.py's BotEngine._is_device_disconnect — used by
        run_task/loop_task to recognize an ADB device-disconnect on a nested
        sub-action so they can bail out immediately instead of grinding
        through the rest of the sub-task re-failing the same way on every
        remaining step. Propagating a FAILED result up lets bot_engine's own
        retry loop see it and trigger its existing reconnect logic, which
        nested sub-actions otherwise never get a chance to reach.
        """
        msg = (message or "").lower()
        return "not found" in msg and ("device" in msg or "127.0.0.1" in msg)

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    # Numeric fields that must always be the correct type
    _FLOAT_FIELDS = {"timeout", "seconds", "threshold", "delay", "x_pct", "y_pct",
                     "start_x_pct", "start_y_pct", "distance_pct", "fallback_x_pct",
                     "fallback_y_pct", "duration_ms"}
    _INT_FIELDS   = {"steps", "max_taps", "repeat"}

    @staticmethod
    def _normalize(action: dict) -> dict:
        """Coerce all known numeric fields to float/int so JSON string values never cause type errors."""
        a = dict(action)
        for k in ActionExecutor._FLOAT_FIELDS:
            if k in a and a[k] is not None:
                try: a[k] = float(a[k])
                except (ValueError, TypeError): pass
        for k in ActionExecutor._INT_FIELDS:
            if k in a and a[k] is not None:
                try: a[k] = int(float(a[k]))
                except (ValueError, TypeError): pass
        return a

    def execute(self, action: dict) -> ActionResult:
        """
        Execute a single action dict. Returns an ActionResult.

        Example:
            result = executor.execute({
                "action": "tap_template",
                "template": "nav_mail.png",
                "timeout": 10
            })
        """
        if self._stop_event and self._stop_event.is_set():
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")

        action = self._normalize(action)
        action_type = action.get("action", "").strip()
        if not action_type:
            return self._fail(action, "No 'action' key in action dict")

        gate_msg = self._check_flag_gates(action)
        if gate_msg:
            self._log(f"  ⏭ {action_type}: {gate_msg}")
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message=gate_msg)

        start = time.time()
        self._log(f"▶ {action_type} {self._params_str(action)}")

        try:
            result = self._dispatch(action_type, action)
        except Exception as e:
            result = self._fail(action, f"Exception: {e}")

        result.duration_ms = int((time.time() - start) * 1000)
        flag_name = action.get("set_flag")
        if flag_name:
            self._flags[flag_name] = result.status == ActionStatus.SUCCESS
            self._log(f"  ⚑ flag '{flag_name}' = {self._flags[flag_name]}")
        if result.status == ActionStatus.SUCCESS and action.get("finish_task_on_success"):
            result.status = ActionStatus.ABORT_TASK
        status_icon = "✓" if result else "✗"
        self._log(f"  {status_icon} {result.message} ({result.duration_ms}ms)")
        return result

    def _check_flag_gates(self, action: dict) -> Optional[str]:
        """
        Evaluate the optional 'if_flag' / 'if_not_flag' gates on an action.

        Any action may carry:
          set_flag    - flag name recorded as True when the action SUCCEEDS,
                        False on any other outcome
          if_flag     - flag name (or list of names) that must all be True,
                        otherwise the action is skipped
          if_not_flag - flag name (or list of names) that must all be False/unset,
                        otherwise the action is skipped

        Flags are cleared at the start of each task and shared with sub-tasks
        run via run_task, so a sub-task can report an outcome (e.g. a purchase)
        back to its parent. Returns a skip message if a gate fails, else None.
        """
        def _names(value):
            return [value] if isinstance(value, str) else list(value or [])
        for name in _names(action.get("if_flag")):
            if not self._flags.get(name):
                return f"flag '{name}' not set — skipping"
        for name in _names(action.get("if_not_flag")):
            if self._flags.get(name):
                return f"flag '{name}' is set — skipping"
        return None

    # ------------------------------------------------------------------
    # Dispatcher
    # ------------------------------------------------------------------

    def _dispatch(self, action_type: str, action: dict) -> ActionResult:
        handlers = {
            "rally_count_check":        self._rally_count_check,
            "rally_count_record":       self._rally_count_record,
            "tap":                      self._tap,
            "tap_zone":                 self._tap_zone,
            "tap_template":             self._tap_template,
            "tap_text":                 self._tap_text,
            "swipe":                    self._swipe,
            "scroll_down":              self._scroll_down,
            "scroll_up":                self._scroll_up,
            "center_view":              self._center_view,
            "center_hq":                self._center_hq,
            "ensure_hq_view":           self._ensure_hq_view,
            "verify_in_hq":             self._verify_in_hq,
            "zoom_out":                 self._zoom_out,
            "scroll_right":             self._scroll_right,
            "scroll_left":              self._scroll_left,
            "scroll_up":                self._scroll_up,
            "scroll_down":              self._scroll_down,
            "press_back":               self._press_back,
            "press_home":               self._press_home,
            "press_enter":              self._press_enter,
            "type_text":                self._type_text,
            "launch_app":               self._launch_app,
            "stop_app":                 self._stop_app,
            "wait":                     self._wait,
            "update_game":              self._update_game,
            "wait_for_template":        self._wait_for_template,
            "wait_for_template_gone":   self._wait_for_template_gone,
            "screenshot":               self._screenshot,
            "if_template_tap":          self._if_template_tap,
            "if_template_found":        self._if_template_found,
            "tap_if_slots_available":   self._tap_if_slots_available,
            "check_formations_busy":    self._check_formations_busy,
            "tap_template_or_zone":     self._tap_template_or_zone,
            "find_template_with_scroll": self._find_template_with_scroll,
            "tap_template_search":      self._tap_template_search,
            "tap_template_or_template": self._tap_template_or_template,
            "tap_first_found":          self._tap_first_found,
            "tap_template_or_ocr_pattern": self._tap_template_or_ocr_pattern,
            "tap_ocr_pattern":          self._tap_ocr_pattern,
            "tap_active_alliance_mine":    self._tap_active_alliance_mine,
            "tap_free_formation":       self._tap_free_formation,
            "check_claimed":            self._check_claimed,
            "check_template_present":   self._check_template_present,
            "skip_to_if_flag":          self._skip_to_if_flag,
            "repeat_if_template":       self._repeat_if_template,
            "long_press_template":      self._long_press_template,
            "verify_setting_template":  self._verify_setting_template,
            "adjust_boomer_level":      self._adjust_boomer_level,
            "adjust_boomer_level_ocr":  self._adjust_boomer_level_ocr,
            "adjust_boomer_level_from_one": self._adjust_boomer_level_from_one,
            "adjust_resource_level":    self._adjust_resource_level,
            "search_resource_level":    self._search_resource_level,
            "compare_resources":        self._compare_resources,
            "read_resource_priority":   self._read_resource_priority,
            "loop_until_template":      self._loop_until_template,
            "loop_while_template":      self._loop_while_template,
            "loop_task":                self._loop_task,
            "run_task":                 self._run_task,
            "run_task_if_template":     self._run_task_if_template,
            "check_truck_quality":      self._check_truck_quality,
            "execute_truck_attack":     self._execute_truck_attack,
            "read_server_time":         self._read_server_time,
            "read_local_time":          self._read_local_time,
            "ensure_server_time_mode":  self._ensure_server_time_mode,
            "ensure_local_time_mode":   self._ensure_local_time_mode,
            "skip_if_server_time_fresh": self._skip_if_server_time_fresh,
            "skip_if_done_today":       self._skip_if_done_today,
            "mark_done_today":          self._mark_done_today,
            "skip_unless_enemy_buster_day": self._skip_unless_enemy_buster_day,
            "record_shield_applied":    self._record_shield_applied,
            "skip_if_shield_active":    self._skip_if_shield_active,
            "read_shield_time":         self._read_shield_time,
            "confirm_buff_replace":     self._confirm_buff_replace,
            "skip_if_fp_cycle_current":  self._skip_if_fp_cycle_current,
            "read_fp_schedule":          self._read_fp_schedule,
            "skip_if_fp_event_current":  self._skip_if_fp_event_current,
            "read_current_fp_event":     self._read_current_fp_event,
            "tap_selected_research":     self._tap_selected_research,
            "tap_template_from_setting": self._tap_template_from_setting,
            "skip_to_unless_setting":    self._skip_to_unless_setting,
            "select_troop_level":        self._select_troop_level,
            "promote_highest_troop":     self._promote_highest_troop,
            "dispatch_fp_task":          self._dispatch_fp_task,
        }

        handler = handlers.get(action_type)
        if not handler:
            return self._fail(action, f"Unknown action type: '{action_type}'")
        return handler(action)

    # ------------------------------------------------------------------
    # Action Handlers
    # ------------------------------------------------------------------

    def _tap(self, action: dict) -> ActionResult:
        x = action.get("x")
        y = action.get("y")
        if x is None or y is None:
            return self._fail(action, "tap requires 'x' and 'y'")
        self._do_tap(int(x), int(y))
        return self._ok(action, f"Tapped ({x}, {y})")

    def _do_tap(self, x: int, y: int, count: int = 1):
        """Tap count times. Use count=2 for buttons that the game sometimes drops."""
        import time as _t
        self.bot.tap(x, y)
        for _ in range(count - 1):
            _t.sleep(0.15)
            self.bot.tap(x, y)

    def _screen_size(self):
        """Get live screen dimensions from a screenshot — always accurate."""
        try:
            img = self.bot.screenshot()
            w, h = img.size
            self._log(f"  [screen] {w}x{h}")
            return w, h
        except Exception:
            w = self.bot.info.screen_width  if self.bot.info else 540
            h = self.bot.info.screen_height if self.bot.info else 960
            return w, h

    def _tap_zone(self, action: dict) -> ActionResult:
        """Tap a position defined as % of screen size. Works across all resolutions."""
        w, h = self._screen_size()

        x_pct = float(action.get("x_pct", 50))
        y_pct = float(action.get("y_pct", 50))
        x = int(w * x_pct / 100)
        y = int(h * y_pct / 100)
        self._log(f"  [tap_zone] pct=({x_pct},{y_pct}) -> pixel=({x},{y})")
        self.bot.tap(x, y)
        label = action.get("note", f"{x_pct:.0f}%x{y_pct:.0f}%")
        return self._ok(action, f"Tap zone [{label}] -> ({x}, {y})")

    def _tap_template(self, action: dict) -> ActionResult:
        template = action.get("template")
        if not template:
            return self._fail(action, "tap_template requires 'template'")

        path = self._template_path(template)
        timeout = float(action.get("timeout", 0))
        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None

        if timeout > 0:
            match = self.vision.wait_for_template(
                self.bot, path, timeout=timeout, threshold=threshold
            )
        else:
            screenshot = self.bot.screenshot()
            match = self.vision.find_template(screenshot, path, threshold=threshold)

        if not match:
            return ActionResult(
                status=ActionStatus.TIMEOUT if timeout > 0 else ActionStatus.FAILED,
                action=action,
                message=f"Template not found: {template}",
            )

        self._do_tap(match.x, match.y)
        return ActionResult(
            status=ActionStatus.SUCCESS,
            action=action,
            message=f"Tapped {template} at ({match.x}, {match.y}) [conf: {match.confidence:.2f}]",
            match=match,
        )

    def _tap_text(self, action: dict) -> ActionResult:
        text = action.get("text")
        if not text:
            return self._fail(action, "tap_text requires 'text'")

        region = action.get("region", None)
        screenshot = self.bot.screenshot()
        result = self.vision.find_text(screenshot, text, region=region)

        if not result:
            return self._fail(action, f"Text not found on screen: '{text}'")

        self._do_tap(result.x, result.y)
        return self._ok(action, f"Tapped text '{result.text}' at ({result.x}, {result.y})")

    def _swipe(self, action: dict) -> ActionResult:
        x1 = action.get("x1", 0)
        y1 = action.get("y1", 0)
        x2 = action.get("x2", 0)
        y2 = action.get("y2", 0)
        duration = action.get("duration_ms", 300)
        self.bot.swipe(int(x1), int(y1), int(x2), int(y2), int(duration))
        return self._ok(action, f"Swiped ({x1},{y1}) → ({x2},{y2})")

    def _scroll_down(self, action: dict) -> ActionResult:
        # Swipe upward to scroll content down
        w, h = self._screen_size()
        cx = w // 2
        distance = action.get("distance", 300)
        duration = action.get("duration_ms", 400)
        self.bot.swipe(cx, h // 2, cx, h // 2 - distance, duration)
        return self._ok(action, f"Scrolled down {distance}px")

    def _scroll_up(self, action: dict) -> ActionResult:
        w, h = self._screen_size()
        cx = w // 2
        distance = action.get("distance", 300)
        duration = action.get("duration_ms", 400)
        self.bot.swipe(cx, h // 2, cx, h // 2 + distance, duration)
        return self._ok(action, f"Scrolled up {distance}px")

    def _center_view(self, action: dict) -> ActionResult:
        """
        Reset camera to show the full base with HQ centered.

        Strategy:
          1. Press Android HOME key to dismiss any open menus
          2. Wait for base to settle
          3. Use ADB keyevent 3 (home) which in Last Z resets the camera
          4. If a template is provided, search the full screen for it and tap
          5. Fallback: pinch-out gesture to zoom out then tap center

        Example:
            {"action": "center_view"}
            {"action": "center_view", "template": "building_hq.png"}
        """
        import time
        w, h = self._screen_size()
        cx, cy = w // 2, h // 2

        # Step 1: Press back to dismiss any open building menus
        self.bot.press_back()
        time.sleep(0.4)

        # Step 2: Zoom out by pinching — sends a swipe from center outward
        # Two-finger spread simulated as two fast opposite swipes
        self.bot.shell(
            f"input swipe {cx} {cy} {cx - 150} {cy} 300 & "
            f"input swipe {cx} {cy} {cx + 150} {cy} 300"
        )
        time.sleep(0.5)

        # Step 3: Tap center to reset focus
        self.bot.tap(cx, cy)
        time.sleep(0.4)

        # Step 4: If template provided, search whole screen and tap it
        template = action.get("template")
        if template:
            screenshot = self.bot.screenshot()
            path = self._template_path(template)
            match = self.vision.find_template(screenshot, path)
            if match:
                self.bot.tap(match.x, match.y)
                time.sleep(0.5)
                return self._ok(action, f"Centered: found and tapped {template}")
            else:
                # Template not visible even after reset — scroll to find it
                # Try scrolling in each direction briefly
                for dx, dy in [(0, 200), (0, -200), (200, 0), (-200, 0)]:
                    self.bot.swipe(cx, cy, cx + dx, cy + dy, duration_ms=400)
                    time.sleep(0.5)
                    screenshot = self.bot.screenshot()
                    match = self.vision.find_template(screenshot, path)
                    if match:
                        self.bot.tap(match.x, match.y)
                        time.sleep(0.5)
                        return self._ok(action, f"Centered: found {template} after scroll")
                return self._ok(action, f"center_view: {template} not found, camera reset only")

        return self._ok(action, f"Camera reset to center ({cx}, {cy})")

    def _center_hq(self, action: dict) -> ActionResult:
        """
        Runs the saved tasks/center_hq.json sequence to reset the camera.
        Falls back to minimap tap if the file is not found.

        To customize: edit tasks/center_hq.json in the Capture Tool.
        """
        import time, json as _json
        from pathlib import Path

        seq_path = get_resource_dir() / "tasks" / "center_hq.json"

        if seq_path.exists():
            try:
                with open(seq_path, encoding="utf-8") as f:
                    data = _json.load(f)
                actions = data.get("actions", data) if isinstance(data, dict) else data
                for step in actions:
                    self.execute(step)
                return self._ok(action, f"center_hq: ran {seq_path} ({len(actions)} steps)")
            except Exception as e:
                # Fall through to minimap fallback
                if self.log_callback:
                    self.log_callback(f"center_hq: could not run {seq_path}: {e}")

        # Fallback: tap minimap
        w, h = self._screen_size()
        self.bot.press_back()
        time.sleep(0.3)
        mx = int(w * 0.08)
        my = int(h * 0.88)
        self.bot.tap(mx, my)
        time.sleep(0.6)
        return self._ok(action, f"center_hq: fallback minimap tap ({mx},{my})")

    def _ensure_hq_view(self, action: dict) -> ActionResult:
        """
        Guarantees the player is in HQ (base) view before any task runs.

        Logic:
          1. Take a screenshot
          2. Check for btn_world.png  → player is IN HQ view
             - Tap btn_world.png to go to world map
             - Wait for transition
             - Tap btn_hq_out.png to return to HQ (re-centers camera)
          3. Check for btn_hq_out.png → player is IN world view
             - Tap btn_hq_out.png to return to HQ view
          4. Neither found → take no action, log warning

        Templates used:
          btn_go_world.png         — visible only when inside HQ/base view
          btn_go_headquarters.png  — visible only when in world map view

        Override template names via action params:
          {"action": "ensure_hq_view",
           "hq_btn": "btn_go_world.png",
           "world_btn": "btn_go_headquarters.png"}

        Optional hardening — opt-in only, default behavior above is unchanged:
          back_btn        - template to tap when neither hq_btn nor world_btn is found
                             (default "btn_press_back.png")
          verify_retries  - if > 0 (default 0 = old behavior), and neither view is
                             confirmed, repeatedly tap back_btn and re-check instead of
                             blindly tap_zone-ing once and declaring success
          retry_delay     - seconds to wait between verify_retries attempts (default 1.5)

          If verify_retries is set and the view is still unconfirmed after exhausting
          the retries, returns ABORT_TASK instead of a false "ok" — the caller can't
          trust it's on the right screen, so the task should stop rather than keep
          acting blind.
        """
        import time

        # hq_btn:    visible when IN HQ view   → tap it to go to world
        # world_btn: visible when IN WORLD view → tap it to go to HQ
        hq_btn    = action.get("hq_btn",    "btn_go_world.png")
        world_btn = action.get("world_btn", "btn_go_headquarters.png")
        back_btn        = action.get("back_btn", "btn_press_back.png")
        verify_retries  = int(action.get("verify_retries", 0))
        retry_delay     = float(action.get("retry_delay", 1.5))

        hq_path    = self._template_path(hq_btn)
        world_path = self._template_path(world_btn)
        back_path  = self._template_path(back_btn)

        w, h = self._screen_size()
        x_pct = float(action.get("x_pct", 91.1))
        y_pct = float(action.get("y_pct", 95.6))
        x = int(w * x_pct / 100)
        y = int(h * y_pct / 100)

        screenshot = self.bot.screenshot()

        # A search panel left open by a failed rally/gather hides both view
        # buttons, and the fallback tap below lands on nothing — every later task
        # then fails. Tapping the map closes it.
        if self.vision.find_template(screenshot, self._template_path("btn_search.png"),
                                     threshold=0.9).found:
            if self.log_callback:
                self.log_callback("ensure_hq_view: search panel open — tapping the map to close it")
            self.bot.tap(int(w * 0.5), int(h * 0.31))
            time.sleep(2.0)
            screenshot = self.bot.screenshot()

        # Check which view we are in using the HQ view indicator
        # hq_btn is ONLY visible when in HQ view
        # world_btn is ONLY visible when in world view
        in_hq    = self.vision.find_template(screenshot, hq_path).found
        in_world = self.vision.find_template(screenshot, world_path).found

        if self.log_callback:
            self.log_callback(f"ensure_hq_view: in_hq={in_hq} in_world={in_world}")

        if in_hq:
            # btn_go_world.png visible — we are in HQ view. btn_go_headquarters.png may also
            # match due to a false positive on the HQ screen; ignore it and stay put.
            if self.log_callback:
                self.log_callback("ensure_hq_view: in HQ (btn_go_world found) — no action needed")
            return self._ok(action, "ensure_hq_view: already in HQ")

        elif in_world:
            # Confirmed in world view — tap_zone to return to HQ
            if self.log_callback:
                self.log_callback(f"ensure_hq_view: world view confirmed — tapping {x_pct}%,{y_pct}%")
            self.bot.tap(x, y)
            time.sleep(2.0)
            return self._ok(action, f"ensure_hq_view: world→HQ via tap_zone {x_pct}%,{y_pct}%")

        elif verify_retries <= 0:
            # Old behavior, unchanged for every caller that doesn't opt in: neither
            # detected — just try tap_zone anyway and declare success.
            if self.log_callback:
                self.log_callback("ensure_hq_view: unknown state — attempting tap_zone")
            self.bot.tap(x, y)
            time.sleep(2.0)
            return self._ok(action, "ensure_hq_view: unknown state, tapped tap_zone")

        else:
            # Opted-in hardening: we don't know what screen we're on. Tap the generic
            # back button and re-check, instead of guessing with tap_zone — a stray tap
            # on an unknown screen can do real damage (spend items, confirm a purchase).
            if self.log_callback:
                self.log_callback(
                    f"ensure_hq_view: unknown state — tapping '{back_btn}' up to "
                    f"{verify_retries}x to recover a verifiable view"
                )
            for attempt in range(1, verify_retries + 1):
                back_match = self.vision.find_template(screenshot, back_path)
                if back_match.found:
                    self.bot.tap(back_match.x, back_match.y)
                else:
                    # No back button visible either — fall back to the hardware/OS back
                    # gesture so we still make progress off whatever this screen is.
                    self.bot.press_back()
                time.sleep(retry_delay)

                screenshot = self.bot.screenshot()
                in_hq    = self.vision.find_template(screenshot, hq_path).found
                in_world = self.vision.find_template(screenshot, world_path).found
                if self.log_callback:
                    self.log_callback(
                        f"ensure_hq_view: retry {attempt}/{verify_retries} — "
                        f"in_hq={in_hq} in_world={in_world}"
                    )

                if in_hq:
                    return self._ok(action, f"ensure_hq_view: recovered to HQ after {attempt} back-tap(s)")
                if in_world:
                    world_match = self.vision.find_template(screenshot, world_path)
                    self.bot.tap(world_match.x, world_match.y)
                    time.sleep(2.0)
                    return self._ok(action, f"ensure_hq_view: recovered to world after {attempt} back-tap(s), tapped through to HQ")

            msg = (
                f"ensure_hq_view: still unverified after {verify_retries} back-tap(s) — "
                f"abandoning task rather than acting blind"
            )
            if self.log_callback:
                self.log_callback(f"  ⚠ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

    def _verify_in_hq(self, action: dict) -> ActionResult:
        """
        Confirms the player is in HQ view using universal view-toggle buttons.

        Logic:
          1. Look for btn_go_to_world_view_universal.png — visible only in HQ view.
             If found, we are already in HQ; proceed without tapping.
          2. If not found, look for btn_go_to_hq_view_universal.png — visible only in world view.
             If found, tap it to return to HQ, then proceed.
          3. If neither found, retry (re-screenshotting) for up to `settle_timeout` seconds
             (default 6.0, override via action["settle_timeout"]) before giving up.
             Root-caused 2026-09-29 (bug report: quick_join_rally / verify_in_hq): this is
             almost always the FIRST action of a task, run right after a task transition —
             live logs showed it aborting Quick Join Rally immediately after Furylord backed
             out, and a standalone repro on a freshly-booted instance hit the identical
             "neither found" failure while the game's own loading screen was still at 17%,
             resolving itself within ~3s with no other change. The original code took exactly
             one screenshot and failed instantly, with no allowance for a screen still mid
             transition — unlike most other action handlers in this file, which use a
             timeout/poll pattern (see wait_for_template). A short retry window absorbs that
             transient case without masking a genuinely stuck state, since it still fails
             after settle_timeout.
          4. If still neither found after the retry window and required=true, fail.
        """
        import time

        HQ_BTN    = "btn_go_to_world_view_universal.png"
        WORLD_BTN = "btn_go_to_hq_view_universal.png"
        required  = action.get("required", True)
        settle_timeout = float(action.get("settle_timeout", 6.0))
        poll_interval  = 1.0

        hq_path    = self._template_path(HQ_BTN)
        world_path = self._template_path(WORLD_BTN)

        start   = time.time()
        attempt = 0
        while True:
            attempt += 1
            screenshot  = self.bot.screenshot()
            hq_match    = self.vision.find_template(screenshot, hq_path)
            world_match = self.vision.find_template(screenshot, world_path)
            in_hq, in_world = hq_match.found, world_match.found

            if self.log_callback:
                self.log_callback(f"verify_in_hq: in_hq={in_hq} in_world={in_world} (attempt {attempt})")

            if in_hq:
                if self.log_callback:
                    self.log_callback("verify_in_hq: HQ view confirmed — no action needed")
                return self._ok(action, "verify_in_hq: already in HQ")

            if in_world:
                if self.log_callback:
                    self.log_callback(f"verify_in_hq: world view — tapping {WORLD_BTN} to return to HQ")
                self.bot.tap(world_match.x, world_match.y)
                time.sleep(2.0)
                return self._ok(action, "verify_in_hq: world→HQ via tap")

            if time.time() - start >= settle_timeout:
                break
            time.sleep(poll_interval)

        if required:
            return self._fail(action, "verify_in_hq: neither HQ nor world view button found")
        if self.log_callback:
            self.log_callback("verify_in_hq: neither button found — skipping (not required)")
        return self._ok(action, "verify_in_hq: unknown state, skipped")

    def _zoom_out(self, action: dict) -> ActionResult:
        """
        Zoom out using the emulator's zoom shortcut key.
        Finds the correct emulator window by port→index mapping, then sends the key.
        """
        import time
        import ctypes
        from ctypes import wintypes
        from launcher import get_profile, port_to_index

        profile   = get_profile(self.emulator_type)
        zoom_key  = profile.get("zoom_key")
        if not zoom_key:
            return self._fail(action, f"zoom_out: {self.emulator_type} has no zoom key configured")

        steps  = int(action.get("steps", 3))
        user32 = ctypes.windll.user32

        # Enumerate ALL visible windows for debug
        all_windows = []
        def enum_cb(h, _):
            if user32.IsWindowVisible(h):
                length = user32.GetWindowTextLengthW(h)
                if length:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(h, buf, length + 1)
                    all_windows.append((h, buf.value))
            return True
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

        if self.log_callback:
            self.log_callback(f"zoom_out: visible windows found: {len(all_windows)}")

        hwnd, title = None, ""

        # Find the emulator window by process name — reliable regardless of window title
        process_name = profile["process_name"]
        try:
            import subprocess as _sp
            result = _sp.run(
                ["tasklist", "/FI", f"IMAGENAME eq {process_name}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5
            )
            proc_pids = set()
            for line in result.stdout.strip().splitlines():
                parts = line.strip('"').split('","')
                if len(parts) >= 2:
                    try:
                        proc_pids.add(int(parts[1]))
                    except ValueError:
                        pass

            if proc_pids:
                for h, t in all_windows:
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                    if pid.value in proc_pids:
                        hwnd, title = h, t
                        if self.log_callback:
                            self.log_callback(f"zoom_out: matched '{t}' hwnd={h} via {process_name} pid={pid.value}")
                        break
        except Exception as e:
            if self.log_callback:
                self.log_callback(f"zoom_out: process match failed ({e}) — falling back to title")

        # Fallback: match by window title if process search failed
        if not hwnd:
            bare_title = profile["window_title_bare"]
            for h, t in all_windows:
                if t == bare_title or t.startswith(bare_title):
                    hwnd, title = h, t
                    break

        if not hwnd:
            if self.log_callback:
                self.log_callback(f"zoom_out: no {self.emulator_type} window found — all titles:")
                for h, t in all_windows[:20]:
                    self.log_callback(f"    hwnd={h} '{t}'")
            return self._fail(action, f"zoom_out: {self.emulator_type} window not found")

        if self.log_callback:
            self.log_callback(f"zoom_out: targeting '{title}' hwnd={hwnd}")

        # VK codes for supported zoom keys
        VK_CODES = {
            "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
            "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
        }
        WM_KEYDOWN = 0x0100
        WM_KEYUP   = 0x0101

        vk = VK_CODES.get(zoom_key.lower())
        if vk:
            # PostMessage sends directly to the window handle — no focus required
            for i in range(steps):
                user32.PostMessageW(hwnd, WM_KEYDOWN, vk, 0)
                time.sleep(0.05)
                user32.PostMessageW(hwnd, WM_KEYUP,   vk, 0xC0000001)
                if self.log_callback:
                    self.log_callback(f"zoom_out: PostMessage {zoom_key.upper()} ({i+1}/{steps}) → hwnd={hwnd}")
                time.sleep(0.5)
            return self._ok(action, f"zoom_out: {zoom_key.upper()} x{steps} → '{title}'")
        else:
            # Fallback for keys not in VK table: focus window and use pyautogui
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.6)
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                for i in range(steps):
                    pyautogui.press(zoom_key)
                    if self.log_callback:
                        self.log_callback(f"zoom_out: pyautogui {zoom_key.upper()} ({i+1}/{steps})")
                    time.sleep(0.5)
                return self._ok(action, f"zoom_out: {zoom_key.upper()} x{steps} → '{title}'")
            except ImportError:
                return self._fail(action, "zoom_out: pyautogui not installed — run: pip install pyautogui")

    def _scroll_right(self, action: dict) -> ActionResult:
        """Scroll view right — finger starts at bottom-right, swipes left along bottom row."""
        import time
        w, h = self._screen_size()
        start_x  = int(w * float(action.get("start_x_pct", 80)) / 100)
        start_y  = int(h * float(action.get("start_y_pct", 88)) / 100)
        distance = int(w * float(action.get("distance_pct", 60)) / 100)
        duration = int(action.get("duration_ms", 600))
        steps    = int(action.get("steps", 1))
        self._log(f"  [scroll_right] screen={w}x{h} start=({start_x},{start_y}) dist={distance}px dur={duration}ms x{steps}")
        for _ in range(steps):
            self.bot.swipe(start_x, start_y, start_x - distance, start_y, duration_ms=duration)
            time.sleep(0.4)
        return self._ok(action, f"scroll_right: from ({start_x},{start_y}) -{distance}px x{steps}")

    def _scroll_left(self, action: dict) -> ActionResult:
        """Scroll left — swipe from left to right."""
        import time
        w, h = self._screen_size()
        start_x  = int(w * float(action.get("start_x_pct", 25)) / 100)
        start_y  = int(h * float(action.get("start_y_pct", 80)) / 100)
        distance = int(w * float(action.get("distance_pct", 40)) / 100)
        duration = int(action.get("duration_ms", 500))
        steps    = int(action.get("steps", 1))
        for _ in range(steps):
            self.bot.swipe(start_x, start_y, start_x + distance, start_y, duration_ms=duration)
            time.sleep(0.3)
        return self._ok(action, f"scroll_left: from ({start_x},{start_y}) dist={distance}px x{steps}")

    def _scroll_up(self, action: dict) -> ActionResult:
        """Scroll up — swipe finger downward to reveal content above."""
        import time
        w, h = self._screen_size()
        start_x  = int(w * float(action.get("start_x_pct", 50)) / 100)
        start_y  = int(h * float(action.get("start_y_pct", 30)) / 100)
        distance = int(h * float(action.get("distance_pct", 40)) / 100)
        duration = int(action.get("duration_ms", 500))
        steps    = int(action.get("steps", 1))
        for _ in range(steps):
            self.bot.swipe(start_x, start_y, start_x, start_y + distance, duration_ms=duration)
            time.sleep(0.3)
        return self._ok(action, f"scroll_up: from ({start_x},{start_y}) dist={distance}px x{steps}")

    def _scroll_down(self, action: dict) -> ActionResult:
        """Scroll down — swipe finger upward from bottom to reveal content below."""
        import time
        w, h = self._screen_size()
        start_x  = int(w * float(action.get("start_x_pct", 50)) / 100)
        start_y  = int(h * float(action.get("start_y_pct", 80)) / 100)
        distance = int(h * float(action.get("distance_pct", 40)) / 100)
        duration = int(action.get("duration_ms", 500))
        steps    = int(action.get("steps", 1))
        for _ in range(steps):
            self.bot.swipe(start_x, start_y, start_x, start_y - distance, duration_ms=duration)
            time.sleep(0.3)
        return self._ok(action, f"scroll_down: from ({start_x},{start_y}) dist={distance}px x{steps}")

    def _press_back(self, action: dict) -> ActionResult:
        self.bot.press_back()
        return self._ok(action, "Pressed BACK")

    def _press_home(self, action: dict) -> ActionResult:
        self.bot.press_home()
        return self._ok(action, "Pressed HOME")

    def _press_enter(self, action: dict) -> ActionResult:
        self.bot.press_enter()
        return self._ok(action, "Pressed ENTER")

    def _type_text(self, action: dict) -> ActionResult:
        text = action.get("text", "")
        self.bot.type_text(text)
        return self._ok(action, f"Typed: '{text}'")

    def _launch_app(self, action: dict) -> ActionResult:
        package = action.get("package")
        if not package:
            return self._fail(action, "launch_app requires 'package'")
        activity = action.get("activity", "")
        self.bot.launch_app(package, activity)
        return self._ok(action, f"Launched {package}")

    def _stop_app(self, action: dict) -> ActionResult:
        package = action.get("package")
        if not package:
            return self._fail(action, "stop_app requires 'package'")
        self.bot.stop_app(package)
        return self._ok(action, f"Stopped {package}")

    def _interruptible_sleep(self, seconds: float) -> bool:
        """Sleep for up to `seconds`. Returns True immediately if stop is requested."""
        if self._stop_event:
            return self._stop_event.wait(timeout=seconds)
        time.sleep(seconds)
        return False

    def _wait(self, action: dict) -> ActionResult:
        seconds = float(action.get("seconds", 1.0))
        stopped = self._interruptible_sleep(seconds)
        if stopped:
            return self._ok(action, f"Wait interrupted by stop request")
        return self._ok(action, f"Waited {seconds}s")

    def _update_game(self, action: dict) -> ActionResult:
        """Update Last Z through the Play Store if the new-version popup is up."""
        res = game_updater.update_game(
            self.bot, self.vision, self.template_dir, self._log,
            stop_event=self._stop_event)
        if res.status == game_updater.FAILED:
            return self._fail(action, res.message)
        return self._ok(action, res.message)

    def _wait_for_template(self, action: dict) -> ActionResult:
        template = action.get("template")
        if not template:
            return self._fail(action, "wait_for_template requires 'template'")
        timeout = float(action.get("timeout", 30))
        path = self._template_path(template)
        match = self.vision.wait_for_template(self.bot, path, timeout=timeout)
        if match:
            return ActionResult(
                status=ActionStatus.SUCCESS,
                action=action,
                message=f"'{template}' appeared at ({match.x}, {match.y})",
                match=match,
            )
        return ActionResult(
            status=ActionStatus.TIMEOUT,
            action=action,
            message=f"Timeout waiting for '{template}'",
        )

    def _wait_for_template_gone(self, action: dict) -> ActionResult:
        template = action.get("template")
        if not template:
            return self._fail(action, "wait_for_template_gone requires 'template'")
        timeout = float(action.get("timeout", 30))
        path = self._template_path(template)
        gone = self.vision.wait_for_template_gone(self.bot, path, timeout=timeout)
        if gone:
            return self._ok(action, f"'{template}' disappeared")
        return ActionResult(
            status=ActionStatus.TIMEOUT,
            action=action,
            message=f"Timeout — '{template}' never disappeared",
        )

    def _screenshot(self, action: dict) -> ActionResult:
        filename = action.get("filename", f"screenshot_{int(time.time())}.png")
        self.bot.screenshot_save(filename)
        return self._ok(action, f"Screenshot saved: {filename}")

    def _check_claimed(self, action: dict) -> ActionResult:
        """
        Check if a reward has already been claimed.
        If claimed_template is found, log the message and continue to next action.
        Does NOT abort the task — use this when other rewards may still be available.
        """
        claimed_template = action.get("claimed_template")
        if not claimed_template:
            return self._fail(action, "check_claimed requires 'claimed_template'")
        path = self._template_path(claimed_template)
        screenshot = self.bot.screenshot()
        match = self.vision.find_template(screenshot, path)
        if match:
            msg = action.get("claimed_message", "Already claimed — continuing")
            if self.log_callback:
                self.log_callback(f"  ✅ {msg}")
            return ActionResult(
                status=ActionStatus.SKIPPED,
                action=action,
                message=msg,
            )
        return self._ok(action, "Not claimed yet — continuing")

    def _check_template_present(self, action: dict) -> ActionResult:
        """
        Check whether a template is currently visible on screen — WITHOUT tapping
        it. Pair with 'set_flag' (handled generically by execute() based on this
        action's SUCCESS/SKIPPED status — see below) and a later
        'skip_to_if_flag'/'if_flag' to act on the result.

        Use this instead of if_template_tap/check_claimed when you need to read
        persistent on-screen state (e.g. an "already collected" badge) purely to
        record it, with no tap side effect at all.

        Returns SUCCESS when found, SKIPPED when not found — same convention
        if_template_tap already uses, so 'set_flag' (applied generically by
        execute() as `result.status == SUCCESS`) correctly records True/False.
        Do NOT set the flag manually inside this handler — execute() already
        does it from the returned status, and setting it twice here previously
        caused the flag to always end up True regardless of what was actually
        on screen (confirmed live 2026-08-11: fp_chestN_already_collected was
        always True, so chest collection always skipped straight to the medal
        chest section and never attempted the two chests that were genuinely
        still unclaimed).

        Required:
            template - template filename to check for

        Optional:
            fallback_template  - single fallback template, checked if the primary isn't found
            fallback_templates - list of fallback templates, checked in order
            set_flag  - session flag name recorded True/False based on whether ANY
                        of template/fallbacks was found (handled by execute(), not here)
            threshold - vision confidence override

        Example:
            {"action": "check_template_present", "template": "btn_first_fp_chest_collected.png",
             "set_flag": "fp_chest1_already_collected"}
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "check_template_present requires 'template'")

        templates_to_try = [template]
        fallback = action.get("fallback_template")
        if fallback:
            templates_to_try.append(fallback)
        templates_to_try.extend(action.get("fallback_templates", []))

        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()

        found = False
        matched_template = None
        for tmpl in templates_to_try:
            path = self._template_path(tmpl)
            m = self.vision.find_template(screenshot, path, threshold=threshold)
            conf = m.confidence if m is not None else 0
            self._log(f"  [check_template_present] '{tmpl}' conf={conf:.3f} found={bool(m)}")
            if m:
                found = True
                matched_template = tmpl
                break

        if found:
            return self._ok(action, f"check_template_present: '{matched_template}' found")
        return ActionResult(status=ActionStatus.SKIPPED, action=action,
                            message=f"check_template_present: none of {templates_to_try} found")

    def _skip_to_if_flag(self, action: dict) -> ActionResult:
        """
        Jump to step 'skip_to' (1-indexed) if the named session flag IS set —
        the mirror image of skip_to_unless_setting, but keyed on a session flag
        (set via a previous set_flag/check_template_present) rather than a
        farm_settings value.

        Required:
            flag    - session flag name
            skip_to - 1-indexed step to jump to when the flag is set (truthy)

        Example:
            {"action": "skip_to_if_flag", "flag": "fp_chest3_already_collected", "skip_to": 25,
             "note": "All 3 chests already collected — skip straight to the medal chest steps"}
        """
        flag_name = action.get("flag")
        skip_to_step = action.get("skip_to")
        if not flag_name or skip_to_step is None:
            return self._fail(action, "skip_to_if_flag requires 'flag' and 'skip_to'")

        if self._flags.get(flag_name):
            msg = f"skip_to_if_flag: '{flag_name}' is set — jumping to step {skip_to_step}"
            self._log(f"  [skip_to_if_flag] {msg}")
            result = self._ok(action, msg)
            result.skip_to = int(skip_to_step) - 1
            return result

        return self._ok(action, f"skip_to_if_flag: '{flag_name}' not set — continuing")

    def _if_template_tap(self, action: dict) -> ActionResult:
        """
        Tap a template only if it exists. Does NOT fail if template is absent.
        Use for optional popups that may or may not appear.

        Optional flags:
          skip_task_if_not_found: true       — aborts the whole task with a log message if not found
          exhaust_rallies_if_not_found: true — sets rally counter to max so no further rallies run,
                                               then aborts the current task
          skip_to_on_found: N                — after tapping, jump to step N (1-indexed) of the task
          log_success: "My message"          — custom log message on success
          log_skip: "My message"             — custom log message when skipped
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "if_template_tap requires 'template'")
        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()

        # Optional scan region — pass as region to find_template (avoids normalization distortion)
        _w, _h = screenshot.size
        _x_off = int(_w * float(action.get("scan_x_min_pct", 0))   / 100)
        _y_off = int(_h * float(action.get("scan_y_min_pct", 0))   / 100)
        _x_end = int(_w * float(action.get("scan_x_max_pct", 100)) / 100)
        _y_end = int(_h * float(action.get("scan_y_max_pct", 100)) / 100)
        scan_region = ((_x_off, _y_off, _x_end, _y_end)
                       if (_x_off or _y_off or _x_end != _w or _y_end != _h)
                       else None)

        # Build list of templates to try: primary + optional fallbacks
        templates_to_try = [template]
        fallback = action.get("fallback_template")
        if fallback:
            templates_to_try.append(fallback)
        templates_to_try.extend(action.get("fallback_templates", []))

        # Optional secondary verification: when set, find ALL badge matches and pick the
        # first one where verify_template is visible at the specified offset (e.g. GO button).
        # This skips in-progress badges that show a timer instead of GO.
        # tap_verify_template: true switches the TAP TARGET to the verify match itself
        # (e.g. a shared "GO" button on the same row as a type-specific icon) instead of
        # the anchor candidate — the anchor is still what's searched for/scrolled to, but
        # the actual click lands on the verify template's location.
        verify_template = action.get("verify_template")
        verify_offset_x = int(action.get("verify_offset_x", 0))
        verify_offset_y = int(action.get("verify_offset_y", 0))
        verify_margin_x = int(action.get("verify_margin_x", 60))
        verify_margin_y = int(action.get("verify_margin_y", 25))
        verify_threshold = float(action.get("verify_threshold")) if action.get("verify_threshold") else None
        tap_verify_template = action.get("tap_verify_template", False)

        used_threshold = threshold if threshold is not None else self.vision.confidence_threshold

        match = None
        matched_template = None
        verify_match = None

        if verify_template:
            verify_path = self._template_path(verify_template)
            for tmpl in templates_to_try:
                path = self._template_path(tmpl)
                candidates = self.vision.find_all_templates(screenshot, path, threshold=threshold, region=scan_region)
                if self.log_callback:
                    self.log_callback(f"  [if_template_tap] '{tmpl}' found {len(candidates)} candidate(s)")
                for candidate in candidates:
                    vx = candidate.x + verify_offset_x
                    vy = candidate.y + verify_offset_y
                    verify_region = (vx - verify_margin_x, vy - verify_margin_y,
                                     vx + verify_margin_x, vy + verify_margin_y)
                    vm = self.vision.find_template(screenshot, verify_path,
                                                   threshold=verify_threshold, region=verify_region)
                    vconf = vm.confidence if vm is not None else 0
                    if self.log_callback:
                        self.log_callback(
                            f"  [verify] '{verify_template}' at ({vx},{vy}) "
                            f"conf={vconf:.3f} found={bool(vm)}"
                        )
                    if vm:
                        match = candidate
                        matched_template = tmpl
                        verify_match = vm
                        break
                if match:
                    break
        else:
            for tmpl in templates_to_try:
                path = self._template_path(tmpl)
                match = self.vision.find_template(screenshot, path, threshold=threshold, region=scan_region)
                if self.log_callback:
                    conf = match.confidence if match is not None else 0
                    self.log_callback(f"  [if_template_tap] '{tmpl}' conf={conf:.3f} threshold={used_threshold:.3f} found={bool(match)}")
                if match:
                    matched_template = tmpl
                    break

        if match:
            zone_x = action.get("tap_x_pct") if action.get("tap_x_pct") is not None else action.get("x_pct")
            zone_y = action.get("tap_y_pct") if action.get("tap_y_pct") is not None else action.get("y_pct")
            if zone_x is not None and zone_y is not None:
                w, h = screenshot.size
                tap_x = int(w * float(zone_x) / 100)
                tap_y = int(h * float(zone_y) / 100)
                default_msg = f"Found '{matched_template}' — tapping zone ({tap_x},{tap_y})"
            else:
                tap_target = verify_match if (tap_verify_template and verify_match is not None) else match
                tap_x = tap_target.x + int(action.get("tap_offset_x", 0))
                tap_y = tap_target.y + int(action.get("tap_offset_y", 0))
                if tap_verify_template and verify_match is not None:
                    default_msg = f"Found '{matched_template}' — tapped '{verify_template}' on the same row"
                else:
                    default_msg = f"Found and tapped '{matched_template}'"
            self._do_tap(tap_x, tap_y)
            msg = action.get("log_success", default_msg)
            if self.log_callback:
                self.log_callback(f"  ✓ {msg}")
            result = self._ok(action, msg)
            skip_to_step = action.get("skip_to_on_found")
            if skip_to_step is not None:
                result.skip_to = int(skip_to_step) - 1
            return result

        # Not found — check for fuel-empty fallback before giving up
        fuel_template = action.get("fuel_template")
        if fuel_template:
            fuel_path = self._template_path(fuel_template)
            fuel_match = self.vision.find_template(screenshot, fuel_path)
            if fuel_match:
                if self.log_callback:
                    self.log_callback(f"  ⛽ '{fuel_template}' detected — running restore_fuel")
                import json as _json
                from pathlib import Path
                fuel_task_path = get_resource_dir() / "tasks" / "restore_fuel.json"
                if fuel_task_path.exists():
                    try:
                        fuel_task = _json.loads(fuel_task_path.read_text(encoding="utf-8"))
                        fuel_actions = fuel_task.get("actions", [])
                        fi = 0
                        while fi < len(fuel_actions):
                            fresult = self.execute(fuel_actions[fi])
                            fi = fresult.skip_to if fresult.skip_to is not None else fi + 1
                    except Exception as e:
                        if self.log_callback:
                            self.log_callback(f"  ⚠ restore_fuel failed: {e}")
                # Retry the march tap after refuelling
                screenshot2 = self.bot.screenshot()
                for tmpl in templates_to_try:
                    path = self._template_path(tmpl)
                    retry_match = self.vision.find_template(screenshot2, path, threshold=threshold)
                    if retry_match:
                        self._do_tap(retry_match.x, retry_match.y)
                        msg = action.get("log_success", f"Found and tapped '{tmpl}' after refuelling")
                        if self.log_callback:
                            self.log_callback(f"  ✓ {msg}")
                        result = self._ok(action, msg)
                        skip_to_step = action.get("skip_to_on_found")
                        if skip_to_step is not None:
                            result.skip_to = int(skip_to_step) - 1
                        return result
                if self.log_callback:
                    self.log_callback(f"  ✗ March still not found after restore_fuel")

        skip_task     = action.get("skip_task_if_not_found", False)
        exhaust_rallies = action.get("exhaust_rallies_if_not_found", False)
        on_not_found  = action.get("on_not_found", [])
        skip_msg      = action.get("log_skip", f"'{template}' not found — skipping task")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")

        if exhaust_rallies:
            msg = "Troops busy — march not available, skipping rally attempt"
            if self.log_callback:
                self.log_callback(f"  ⏭ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        if on_not_found:
            for sub in on_not_found:
                if self._stop_event and self._stop_event.is_set():
                    break
                self.execute(sub)
            # on_not_found_continue: true → keep running the parent task after fallback actions
            if action.get("on_not_found_continue"):
                return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip_msg)

        if skip_task:
            return ActionResult(
                status=ActionStatus.ABORT_TASK,
                action=action,
                message=skip_msg,
            )
        return ActionResult(
            status=ActionStatus.SKIPPED,
            action=action,
            message=skip_msg,
        )

    def _if_template_found(self, action: dict) -> ActionResult:
        """
        Detect whether a template is visible WITHOUT tapping it.
        If found: log, execute on_found sub-actions, then abort the current task
                  so remaining steps are skipped — unless skip_to_on_found is set,
                  in which case the task jumps to that step instead of aborting.
        If not found: return SKIPPED and continue normally.

        Required: template
        Optional: log_found        — message logged when template is detected
                  log_skip         — message logged when template is absent
                  on_found         — list of action dicts to execute when template is visible
                  skip_to_on_found — 1-based step number to jump to when found
                                     (task continues from there instead of aborting)
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "if_template_found requires 'template'")

        screenshot = self.bot.screenshot()
        path = self._template_path(template)
        match = self.vision.find_template(screenshot, path)

        skip_task_if_not_found = action.get("skip_task_if_not_found", False)

        if match:
            msg = action.get("log_found", f"'{template}' detected")
            if self.log_callback:
                self.log_callback(f"  ✓ {msg}")
            for sub in action.get("on_found", []):
                if self._stop_event and self._stop_event.is_set():
                    break
                self.execute(sub)
            skip_to_step = action.get("skip_to_on_found")
            if skip_to_step is not None:
                result = self._ok(action, msg)
                result.skip_to = int(skip_to_step) - 1
                return result
            if skip_task_if_not_found:
                return self._ok(action, msg)
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        skip_msg = action.get("log_skip", f"'{template}' not visible — continuing")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if skip_task_if_not_found:
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip_msg)
        return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)

    # ------------------------------------------------------------------
    # Resource comparison
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_resource_value(text: str) -> Optional[float]:
        """
        Parse a resource value string like '71.4M', '7,340', '225.9M', '0' into a float.
        Returns None if the text cannot be parsed as a number.
        """
        import re
        text = text.strip().replace(",", "")
        m = re.fullmatch(r"([\d.]+)\s*([MmKkBb]?)", text)
        if not m:
            return None
        value = float(m.group(1))
        suffix = m.group(2).upper()
        if suffix == "B":
            value *= 1_000_000_000
        elif suffix == "M":
            value *= 1_000_000
        elif suffix == "K":
            value *= 1_000
        return value

    def _read_resource_panel(self, screenshot, anchor_template: str) -> dict[str, float]:
        """
        Locate the resource panel via anchor_template, OCR it, and return a dict
        mapping lowercase resource name → Total Items value.

        Known resources: exp, wood, food, electricity, zent, steel, fuel
        """
        KNOWN_RESOURCES = {"exp", "wood", "food", "electricity", "zent", "steel", "fuel"}

        # Find the panel on screen
        path = self._template_path(anchor_template)
        match = self.vision.find_template(screenshot, path, threshold=0.6)
        if match and match.region:
            rx1, ry1, rx2, ry2 = match.region
            # Expand to cover the full panel below/around the anchor
            sw, sh = screenshot.size
            region = (max(0, rx1 - 20), max(0, ry1 - 20),
                      min(sw, rx2 + 20), min(sh, ry2 + 300))
        else:
            # Fall back to full screen OCR
            region = None
            if self.log_callback:
                self.log_callback(f"  [compare_resources] anchor '{anchor_template}' not found — scanning full screen")

        ocr_results = self.vision.read_text(screenshot, region=region, min_confidence=0.3)

        # Group OCR results by row (similar Y within ±12px)
        rows: list[list] = []
        for item in sorted(ocr_results, key=lambda r: r.y):
            placed = False
            for row in rows:
                if abs(item.y - row[0].y) <= 12:
                    row.append(item)
                    placed = True
                    break
            if not placed:
                rows.append([item])

        resources: dict[str, float] = {}
        for row in rows:
            row.sort(key=lambda r: r.x)
            texts = [r.text.strip() for r in row]
            # First token in the row — is it a known resource name?
            name = texts[0].lower() if texts else ""
            if name not in KNOWN_RESOURCES:
                continue
            # Pick first numeric token after the name as "Total Items"
            for token in texts[1:]:
                val = self._parse_resource_value(token)
                if val is not None:
                    resources[name] = val
                    break

        return resources

    def _compare_resources(self, action: dict) -> ActionResult:
        """
        OCR the resource panel and compare two values.

        Required fields:
          anchor_template  - template to locate the panel (e.g. 'btn_resource_example.png')
          left             - resource name on left side  (e.g. 'wood')
          operator         - one of: <  <=  >  >=  ==  !=
          right            - resource name OR a literal number (e.g. 'food' or '1000000')

        Optional:
          skip_task_if_false: true  — abort task if condition is false
          skip_task_if_true:  true  — abort task if condition is true
          column            - 'total_items' (default) or 'total_rss'

        Example:
          {"action": "compare_resources", "anchor_template": "btn_resource_example.png",
           "left": "wood", "operator": "<", "right": "food", "skip_task_if_false": true}
        """
        anchor   = action.get("anchor_template", "btn_resource_example.png")
        left_key = action.get("left", "").lower()
        operator = action.get("operator", "").strip()
        right_raw = str(action.get("right", "")).lower()

        if not left_key or not operator:
            return self._fail(action, "compare_resources requires 'left' and 'operator'")

        OPERATORS = {"<", "<=", ">", ">=", "==", "!="}
        if operator not in OPERATORS:
            return self._fail(action, f"compare_resources: unknown operator '{operator}'. Use one of {OPERATORS}")

        screenshot = self.bot.screenshot()
        resources = self._read_resource_panel(screenshot, anchor)

        if self.log_callback:
            summary = ", ".join(f"{k}={v:,.0f}" for k, v in resources.items())
            self.log_callback(f"  [compare_resources] found: {summary or '(none)'}")

        # Resolve left value
        if left_key not in resources:
            return self._fail(action, f"compare_resources: '{left_key}' not found in resource panel")
        left_val = resources[left_key]

        # Resolve right value — either a known resource or a literal number
        try:
            right_val = float(right_raw.replace(",", ""))
        except ValueError:
            if right_raw not in resources:
                return self._fail(action, f"compare_resources: '{right_raw}' not found in resource panel")
            right_val = resources[right_raw]

        # Evaluate
        ops = {
            "<":  left_val <  right_val,
            "<=": left_val <= right_val,
            ">":  left_val >  right_val,
            ">=": left_val >= right_val,
            "==": left_val == right_val,
            "!=": left_val != right_val,
        }
        result_bool = ops[operator]

        msg = f"{left_key}={left_val:,.0f} {operator} {right_raw}={right_val:,.0f}  →  {'TRUE' if result_bool else 'FALSE'}"
        if self.log_callback:
            self.log_callback(f"  [compare_resources] {msg}")

        if action.get("skip_task_if_false") and not result_bool:
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action,
                                message=f"Condition false — {msg}")
        if action.get("skip_task_if_true") and result_bool:
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action,
                                message=f"Condition true — {msg}")

        return self._ok(action, msg)

    def _read_resource_priority(self, action: dict) -> ActionResult:
        """
        Take a screenshot, OCR the resource panel, rank resources by Total RSS
        ascending (lowest = highest priority), and save to logs/resource_priority.json.

        Required:
          anchor_template  - template to locate the panel (default: 'btn_resource_example.png')

        Output file: logs/resource_priority.json
          {
            "timestamp": "2026-03-12T19:00:00",
            "priority": ["food", "wood", "zent", "electricity", "fuel", "steel"],
            "values": {"food": 73300000, "wood": 72100000, ...}
          }

        Example:
          {"action": "read_resource_priority", "anchor_template": "btn_resource_example.png"}
        """
        import json as _json
        from datetime import datetime as _dt
        from pathlib import Path as _Path

        KNOWN_RESOURCES = {"exp", "wood", "food", "electricity", "zent", "steel", "fuel"}
        anchor = action.get("anchor_template", "btn_resource_example.png")

        screenshot = self.bot.screenshot()

        # Locate the panel
        path = self._template_path(anchor)
        match = self.vision.find_template(screenshot, path, threshold=0.6)
        if match and match.region:
            rx1, ry1, rx2, ry2 = match.region
            sw, sh = screenshot.size
            region = (max(0, rx1 - 20), max(0, ry1 - 20),
                      min(sw, rx2 + 20), min(sh, ry2 + 300))
            if self.log_callback:
                self.log_callback(f"  [read_resource_priority] panel found at {match.region}")
        else:
            region = None
            if self.log_callback:
                self.log_callback(f"  [read_resource_priority] anchor not found — scanning full screen")

        ocr_results = self.vision.read_text(screenshot, region=region, min_confidence=0.3)

        # Group into rows by Y proximity
        rows: list[list] = []
        for item in sorted(ocr_results, key=lambda r: r.y):
            placed = False
            for row in rows:
                if abs(item.y - row[0].y) <= 12:
                    row.append(item)
                    placed = True
                    break
            if not placed:
                rows.append([item])

        values: dict[str, float] = {}
        for row in rows:
            row.sort(key=lambda r: r.x)
            texts = [r.text.strip() for r in row]
            name = texts[0].lower() if texts else ""
            if name not in KNOWN_RESOURCES:
                continue
            # Total RSS = rightmost numeric token in the row
            for token in reversed(texts[1:]):
                val = self._parse_resource_value(token)
                if val is not None:
                    values[name] = val
                    break

        if not values:
            return self._fail(action, "read_resource_priority: no resources found via OCR")

        # Sort ascending — lowest Total RSS = highest priority
        priority = sorted(values, key=lambda k: values[k])

        if self.log_callback:
            ranked = ", ".join(f"{i+1}.{r}={values[r]:,.0f}" for i, r in enumerate(priority))
            self.log_callback(f"  [read_resource_priority] {ranked}")

        # Save
        _Path("logs").mkdir(exist_ok=True)
        out = {
            "timestamp": _dt.now().isoformat(timespec="seconds"),
            "priority":  priority,
            "values":    {k: int(values[k]) for k in priority},
        }
        out_path = _Path("logs/resource_priority.json")
        with open(out_path, "w") as f:
            _json.dump(out, f, indent=2)

        return self._ok(action, f"Priority saved: {' > '.join(priority)}")

    # ------------------------------------------------------------------
    # Server-time / daily task helpers
    # ------------------------------------------------------------------

    def _detect_time_panel_mode(self, retries: int = 3) -> str:
        """
        OCR the time panel title and return 'server', 'local', or 'unknown'.

        Server view title = 'Apocalypse Time', local view = 'Local Time'. The
        stylized title OCRs inconsistently, so match loosely (case-insensitive
        fragments) and retry on a fresh frame before giving up — an 'unknown'
        here would otherwise let us capture and mislabel the wrong view.
        NOTE: title strings are English-only for now — will read from a language
        config once the first-run language selection system is implemented.
        """
        import time as _time
        for _ in range(max(1, retries)):
            ss = self.bot.screenshot()
            w, h = ss.size
            time_region = (int(w * 0.15), int(h * 0.27), int(w * 0.85), int(h * 0.44))
            raw = " ".join(r.text for r in self.vision.read_text(
                ss, region=time_region, min_confidence=0.3)).lower()
            if "local" in raw:
                return "local"
            if any(frag in raw for frag in ("apocal", "pocaly", "calypse", "apoca")):
                return "server"
            _time.sleep(0.8)
        return "unknown"

    def _ensure_time_mode(self, action: dict, target: str) -> ActionResult:
        """
        Guarantee the time panel is showing the target view ('server' or
        'local'). Detect the current mode and toggle btn_alternate_time until it
        matches. An 'unknown' read no longer passes silently — we re-detect and
        toggle so we never capture (and mislabel) the wrong view.
        """
        import time as _time
        tmpl = "btn_alternate_time.png"
        for attempt in range(3):
            mode = self._detect_time_panel_mode()
            if self.log_callback:
                self.log_callback(f"  [time_mode] attempt {attempt + 1}: detected='{mode}' target='{target}'")
            if mode == target:
                return self._ok(action, f"ensure_{target}_time_mode: in {target} mode")
            # Opposite mode OR unknown — tap the toggle and re-check next loop.
            result = self.vision.find_template(self.bot.screenshot(), self._template_path(tmpl))
            if not (result and result.confidence >= 0.8):
                return self._fail(action,
                    f"ensure_{target}_time_mode: '{tmpl}' not found to toggle (mode={mode})")
            self.bot.tap(result.x, result.y)
            _time.sleep(2.0)
            if self.log_callback:
                self.log_callback(f"  [time_mode] toggled (was {mode}) — re-checking")
        mode = self._detect_time_panel_mode()
        if mode == target:
            return self._ok(action, f"ensure_{target}_time_mode: in {target} mode")
        return self._fail(action,
            f"ensure_{target}_time_mode: could not reach {target} mode (last={mode})")

    def _ensure_server_time_mode(self, action: dict) -> ActionResult:
        """If panel is in local time mode, tap the toggle to switch to server time."""
        return self._ensure_time_mode(action, "server")

    def _ensure_local_time_mode(self, action: dict) -> ActionResult:
        """If panel is in server time mode, tap the toggle to switch to local time."""
        return self._ensure_time_mode(action, "local")

    def _ocr_time_panel(self, action: dict, label: str, save_file: str,
                        expected_mode: str = None) -> ActionResult:
        """
        Shared OCR helper for both read_server_time and read_local_time.
        Reads the Apocalypse Time panel (server or local view) and saves results.

          label         : log prefix, e.g. "server_time" or "local_time"
          save_file     : filename under logs/, e.g. "server_time.json"
          expected_mode : 'server' or 'local' — if set, confirm the panel is
                          actually showing that view before saving, so a local
                          reading is never stored as server time (or vice-versa).
        """
        import re as _re
        import json as _json
        from datetime import datetime as _dt
        from pathlib import Path as _Path

        # Verify we are about to record the view we intend to. Guards against the
        # panel defaulting to local time when we asked for server time.
        if expected_mode:
            actual = self._detect_time_panel_mode()
            if actual != "unknown" and actual != expected_mode:
                if self.log_callback:
                    self.log_callback(
                        f"  [{label}] panel shows {actual} time but expected "
                        f"{expected_mode} — skipping to avoid mislabel")
                return self._fail(action,
                    f"{label}: panel showing {actual} time, expected {expected_mode}")

        ss = self.bot.screenshot()
        w, h = ss.size

        cal_region  = (int(w * 0.60), int(h * 0.15), int(w * 0.92), int(h * 0.31))
        time_region = (int(w * 0.20), int(h * 0.30), int(w * 0.80), int(h * 0.42))

        cal_raw  = " ".join(r.text for r in self.vision.read_text(ss, region=cal_region,  min_confidence=0.3))
        time_raw = " ".join(r.text for r in self.vision.read_text(ss, region=time_region, min_confidence=0.3))

        if self.log_callback:
            self.log_callback(f"  [{label}] cal='{cal_raw}'  time='{time_raw}'")

        # Parse year-month from calendar, then find day immediately after
        ym_m = _re.search(r'(\d{4})-(\d{1,2})', cal_raw)
        date_str = None
        if ym_m:
            after_ym = cal_raw[ym_m.end():]
            day_m = _re.search(r'\b(\d{1,2})\b', after_ym)
            if day_m:
                date_str = f"{ym_m.group(0)}-{day_m.group(1)}"

        # Fallback: the calendar OCR sometimes drops the day number ('2026-12' with
        # nothing after it). The time panel also prints the displayed date as
        # 'YYYY-M-D[Today]'; trust it only when tagged [Today] (that is the server date).
        if not date_str:
            today_m = _re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})\s*\[\s*Today', time_raw, _re.I)
            if today_m:
                date_str = f"{today_m.group(1)}-{today_m.group(2)}-{today_m.group(3)}"
                if self.log_callback:
                    self.log_callback(f"  [{label}] calendar day missing — date '{date_str}' taken from time panel [Today]")

        # Accept HH:MM:SS or HH:MM (clean OCR)
        time_m = _re.search(r'(\d{1,2}:\d{2}(?::\d{2})?)', time_raw)
        if time_m:
            time_str = time_m.group(1)
        else:
            # Fallback: stylized font causes colons to OCR as a stray digit (e.g. "20:22:48" → "20822248"
            # or "20:52:05" → "20352305"). Colon can render as any digit, so constrain by valid time
            # ranges instead: HH=00-23, MM=00-59, SS=00-59, each colon replaced by one stray digit.
            _tp = r'((?:[01]\d|2[0-3]))\d([0-5]\d)\d([0-5]\d)'
            garbled_m = _re.search(_tp, time_raw)
            if not garbled_m:
                garbled_m = _re.search(_tp, " ".join(
                    r.text for r in self.vision.read_text(ss, min_confidence=0.3)))
            time_str = f"{garbled_m.group(1)}:{garbled_m.group(2)}:{garbled_m.group(3)}" if garbled_m else ""

        if not date_str or not time_str:
            try:
                debug_path = _Path(f"logs/{label}_debug.png")
                ss.save(str(debug_path))
                if self.log_callback:
                    self.log_callback(f"  [{label}] debug screenshot → {debug_path}")
            except Exception:
                pass
            full_raw = " ".join(r.text for r in self.vision.read_text(ss, min_confidence=0.3))
            if self.log_callback:
                self.log_callback(f"  [{label}] full-screen OCR: '{full_raw}'")
            return self._fail(action,
                f"{label}: could not parse date/time (cal='{cal_raw}' time='{time_raw}')")

        now = _dt.now()
        _Path("logs").mkdir(exist_ok=True)
        out = {
            "date":        date_str,
            "time":        time_str,
            "recorded_at": now.isoformat(timespec="seconds"),
        }
        _Path(f"logs/{save_file}").write_text(_json.dumps(out, indent=2))

        if self.log_callback:
            self.log_callback(f"  [{label}] {date_str} {time_str} — saved")

        return date_str, time_str, now

    def _read_server_time(self, action: dict) -> ActionResult:
        """OCR the Apocalypse Time screen (server time view) and save to logs/server_time.json."""
        result = self._ocr_time_panel(action, "server_time", "server_time.json", expected_mode="server")
        if isinstance(result, ActionResult):
            return result
        server_date, server_time, now = result
        self._server_date        = server_date
        self._server_time        = server_time
        self._server_recorded_at = now
        return self._ok(action, f"read_server_time: {server_date} {server_time}")

    def _read_local_time(self, action: dict) -> ActionResult:
        """OCR the Apocalypse Time screen (local time view) and save to logs/local_time.json."""
        result = self._ocr_time_panel(action, "local_time", "local_time.json", expected_mode="local")
        if isinstance(result, ActionResult):
            return result
        local_date, local_time, now = result
        self._local_date        = local_date
        self._local_time        = local_time
        self._local_recorded_at = now
        return self._ok(action, f"read_local_time: {local_date} {local_time}")

    def _current_server_date(self) -> str | None:
        """
        Best-estimate current server date, derived from logs/server_time.json.

        Adds the local wall-clock time elapsed since recorded_at to the recorded
        server datetime, so the date rolls over at server midnight instead of
        staying pinned to the stored value for the whole freshness window.
        Returns the OCR date format (non-padded, e.g. "2026-7-9") so it compares
        equal against dates stored in daily_completions.json.
        Falls back to the last known in-memory date if the file is unusable.
        """
        cur = estimate_server_datetime()
        if cur is None:
            return getattr(self, "_server_date", None)
        derived = f"{cur.year}-{cur.month}-{cur.day}"
        self._server_date = derived
        return derived

    def _skip_if_server_time_fresh(self, action: dict) -> ActionResult:
        """
        ABORT_TASK if logs/server_time.json was written within the last 24 hours.

        Use this as the first action in check_server_time to avoid re-opening
        the Apocalypse Time panel when the server time is already current.
        """
        import json as _json
        from datetime import datetime as _dt, timedelta as _td
        from pathlib import Path as _Path

        p = _Path("logs/server_time.json")
        if p.exists():
            try:
                data = _json.loads(p.read_text(encoding="utf-8"))
                recorded_at = _dt.fromisoformat(data.get("recorded_at", ""))
                age = _dt.now() - recorded_at
                if age < _td(hours=24):
                    # Fresh file means read_server_time won't run this session —
                    # derive the current server date (rolled past any server
                    # midnight since the file was written) instead of restoring
                    # the stored one verbatim.
                    sd = self._current_server_date() or data.get("date") or data.get("server_date")
                    if sd:
                        self._server_date = sd
                    msg = (f"server_time fresh ({int(age.total_seconds() // 3600)}h "
                           f"{int((age.total_seconds() % 3600) // 60)}m old) — skipping")
                    if self.log_callback:
                        self.log_callback(f"  ⏭ [server_time] {msg}")
                    return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
            except Exception:
                pass

        return self._ok(action, "skip_if_server_time_fresh: stale or missing — continuing")

    def _skip_if_done_today(self, action: dict) -> ActionResult:
        """
        Return ABORT_TASK if task_key was already completed on today's server date for this farm.

        Required:
          task_key  - string key matching what mark_done_today used (e.g. "collect_free_rewards")

        Reads logs/daily_completions.json, keyed by port → task_key → server_date.
        """
        import json as _json
        from pathlib import Path as _Path

        task_key = action.get("task_key")
        if not task_key:
            return self._fail(action, "skip_if_done_today requires 'task_key'")

        server_date = self._current_server_date()

        if not server_date:
            if self.log_callback:
                self.log_callback(f"  [daily] no server date — cannot skip '{task_key}', continuing")
            return self._ok(action, f"skip_if_done_today: no server date — continuing")

        farm_key = str(getattr(self.bot, "port", "default"))
        comp_path = _Path("logs/daily_completions.json")
        completions: dict = {}
        if comp_path.exists():
            try:
                completions = _json.loads(comp_path.read_text(encoding="utf-8"))
            except Exception:
                pass

        last_done = completions.get(farm_key, {}).get(task_key)
        if last_done == server_date:
            msg = f"'{task_key}' already done on {server_date} — skipping"
            if self.log_callback:
                self.log_callback(f"  ✅ [daily] {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        return self._ok(action, f"skip_if_done_today: '{task_key}' not yet done on {server_date}")

    def _mark_done_today(self, action: dict) -> ActionResult:
        """
        Record that task_key was completed on today's server date for this farm.

        Required:
          task_key  - string key (e.g. "collect_free_rewards")

        Writes/updates logs/daily_completions.json.
        """
        import json as _json
        from pathlib import Path as _Path

        task_key = action.get("task_key")
        if not task_key:
            return self._fail(action, "mark_done_today requires 'task_key'")

        server_date = self._current_server_date()
        if not server_date:
            if self.log_callback:
                self.log_callback(f"  [daily] no server date — skipping mark for '{task_key}'")
            return self._ok(action, "mark_done_today: no server date — skipping")

        farm_key = str(getattr(self.bot, "port", "default"))
        comp_path = _Path("logs/daily_completions.json")
        completions: dict = {}
        if comp_path.exists():
            try:
                completions = _json.loads(comp_path.read_text(encoding="utf-8"))
            except Exception:
                pass

        comp_path.parent.mkdir(exist_ok=True)
        completions.setdefault(farm_key, {})[task_key] = server_date
        comp_path.write_text(_json.dumps(completions, indent=2))

        if self.log_callback:
            self.log_callback(f"  [daily] marked '{task_key}' done on {server_date} (farm:{farm_key})")

        return self._ok(action, f"mark_done_today: '{task_key}' = {server_date}")

    def _record_shield_applied(self, action: dict) -> ActionResult:
        """
        Record that a shield was applied so skip_if_shield_active can prevent
        re-shielding until it expires.

        Duration comes from the farm's shield.shield_type setting
        ("8hr shield" → 8h, "24hr shield" → 24h) unless 'hours' is given.
        State is stored in logs/shield_state.json keyed by ADB port — the same
        per-farm convention daily_completions.json uses.
        """
        import json as _json
        from datetime import datetime as _dt, timedelta as _td
        from pathlib import Path as _Path

        hours       = action.get("hours")
        shield_type = None
        if hours is None:
            cfg = self.farm_settings.get("shield", {})
            shield_type = cfg.get("shield_type", "8hr shield") if isinstance(cfg, dict) else "8hr shield"
            hours = 24 if "24" in str(shield_type) else 8
        hours = float(hours)

        farm_key = str(getattr(self.bot, "port", "default"))
        path  = _Path("logs/shield_state.json")
        state: dict = {}
        if path.exists():
            try:
                state = _json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass

        now = _dt.now()
        state[farm_key] = {
            "shield_type": shield_type or f"{hours:g}hr shield",
            "applied_at":  now.isoformat(timespec="seconds"),
            "expires_at":  (now + _td(hours=hours)).isoformat(timespec="seconds"),
        }
        path.parent.mkdir(exist_ok=True)
        path.write_text(_json.dumps(state, indent=2))

        msg = f"shield applied — active until {state[farm_key]['expires_at']} (farm:{farm_key})"
        self._log(f"  🛡 [shield] {msg}")
        return self._ok(action, msg)

    def _skip_if_shield_active(self, action: dict) -> ActionResult:
        """
        ABORT_TASK if a shield recorded by record_shield_applied is still
        active for this farm — keeps the bot from re-applying a shield
        (and from buying one) while one is already up, even on buster day.
        """
        import json as _json
        from datetime import datetime as _dt
        from pathlib import Path as _Path

        farm_key = str(getattr(self.bot, "port", "default"))
        path = _Path("logs/shield_state.json")
        if not path.exists():
            return self._ok(action, "skip_if_shield_active: no shield recorded — continuing")
        try:
            entry   = _json.loads(path.read_text(encoding="utf-8")).get(farm_key)
            expires = _dt.fromisoformat(entry["expires_at"]) if entry else None
        except Exception:
            return self._ok(action, "skip_if_shield_active: shield state unreadable — continuing")

        if expires and _dt.now() < expires:
            msg = f"shield ({entry.get('shield_type', '?')}) still active until {expires:%m-%d %H:%M} — skipping"
            self._log(f"  🛡 [shield] {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        return self._ok(action, "skip_if_shield_active: no active shield — continuing")

    # ------------------------------------------------------------------
    # In-game shield status (2026-11-13)
    # ------------------------------------------------------------------

    def _shield_state_write(self, farm_key: str, remaining_s):
        """Sync logs/shield_state.json with what the game says (None/0 = not shielded)."""
        import json as _json
        from datetime import datetime as _dt, timedelta as _td
        from pathlib import Path as _Path
        path = _Path("logs/shield_state.json")
        state = {}
        if path.exists():
            try:
                state = _json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                state = {}
        now = _dt.now()
        if remaining_s and remaining_s > 0:
            entry = state.get(farm_key, {}) if isinstance(state.get(farm_key), dict) else {}
            entry.update({"expires_at": (now + _td(seconds=remaining_s)).isoformat(timespec="seconds"),
                          "verified_in_game_at": now.isoformat(timespec="seconds")})
            entry.setdefault("shield_type", "unknown")
            entry.setdefault("applied_at", now.isoformat(timespec="seconds"))
            state[farm_key] = entry
        else:
            entry = state.get(farm_key, {}) if isinstance(state.get(farm_key), dict) else {}
            entry.update({"expires_at": now.isoformat(timespec="seconds"),
                          "verified_in_game_at": now.isoformat(timespec="seconds")})
            state[farm_key] = entry
        path.parent.mkdir(exist_ok=True)
        path.write_text(_json.dumps(state, indent=2))

    def _close_shield_popup(self):
        """Close the 'Peace Shield' buff popup and confirm it is gone (BACK alone can leave it up for
        seconds, and a following tap then just closes it instead of doing its job)."""
        import time as _time
        for _i in range(4):
            try:
                if _i < 2:
                    self.bot.press_back()
                else:
                    self._do_tap(480, 700)     # empty ground well outside the popup
            except Exception:
                pass
            _time.sleep(1.3)
            shot = self.bot.screenshot()
            if not self.vision.find_template(shot, self._template_path("dlg_peace_shield_popup.png"), threshold=0.8).found:
                return True
        self._log("  🛡⚠ Peace Shield popup did not close after 4 attempts")
        return False

    def _read_shield_time(self, action: dict) -> ActionResult:
        """
        Read the farm's REAL Peace Shield status from the game and log it.

        Finds the Peace Shield buff icon (top-left, visible in HQ and world view);
        no icon = NOT SHIELDED. With the icon, taps it, OCRs the 'Buff Duration'
        timer (HH:MM:SS) and closes the popup with BACK. The result also corrects
        logs/shield_state.json, so skip_if_shield_active stops trusting stale or
        false records, and sets flags 'shield_active' / attribute shield_remaining_s.

        Optional:
          label            - text added to the log line (e.g. "post-check")
          skip_if_full     - ABORT_TASK when the remaining time is within 30 min of a
                             fresh shield (24hr: >=23.5h, 8hr: >=7.5h per shield.shield_type),
                             i.e. replacing it would gain nothing.
        """
        import re as _re
        import time as _time
        from datetime import datetime as _dt, timedelta as _td

        label = f" [{action['label']}]" if action.get("label") else ""
        farm_key = str(getattr(self.bot, "port", "default"))
        icon = None
        best = 0.0
        for _try in range(3):          # icon can be mid-animation / popup fading right after load
            shot = self.bot.screenshot()
            # The HQ re-themes at night: the buff icon is gold by day, teal at night.
            for _name, _thr in (("btn_peace_shield_icon.png", 0.8), ("btn_peace_shield_icon_night.png", 0.72)):
                icon = self.vision.find_template(shot, self._template_path(_name), threshold=_thr)
                best = max(best, icon.confidence)
                if icon.found:
                    break
            if icon.found:
                break
            _time.sleep(1.5)

        if not icon.found:
            # Only call it "NOT SHIELDED" when we can actually see HQ / the world map; on any other
            # screen (popup, sub-page, loading) the icon simply isn't visible, so status is unknown.
            on_map = False
            for _nm in ("btn_go_world.png", "btn_go_headquarters.png", "btn_warehouse.png"):
                if self.vision.find_template(shot, self._template_path(_nm), threshold=0.8).found:
                    on_map = True
                    break
            if not on_map:
                self._flags["shield_active"] = False
                self.shield_remaining_s = None
                msg = (f"SHIELD STATUS UNKNOWN{label}: not on HQ/world screen so the buff icon can't be read "
                       f"(farm:{farm_key}, best match {best:.2f})")
                self._log(f"  🛡⚠ {msg}")
                return self._ok(action, msg)
            self._flags["shield_active"] = False
            self.shield_remaining_s = 0
            self._shield_state_write(farm_key, 0)
            msg = (f"NOT SHIELDED{label}: no Peace Shield buff icon on farm:{farm_key} "
                   f"(checked in-game, best match {best:.2f})")
            self._log(f"  🛡⚠ {msg}")
            return self._ok(action, msg)

        remaining = None
        raw = ""
        for _try in range(3):          # popup can be slow to draw / OCR can return nothing once
            self._do_tap(icon.x, icon.y)
            _time.sleep(2.0)
            shot = self.bot.screenshot()
            try:
                texts = self.vision.read_text(shot, region=(195, 315, 325, 370), min_confidence=0.2)
                raw = " ".join(t.text for t in texts)
                m = _re.search(r"(\d{1,3})\s*[:.;]\s*(\d{2})\s*[:.;]\s*(\d{2})", raw)
                if m:
                    remaining = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
                else:
                    digits = _re.sub(r"\D", "", raw)
                    if len(digits) == 6:
                        remaining = int(digits[:2]) * 3600 + int(digits[2:4]) * 60 + int(digits[4:])
            except Exception as e:
                raw = f"OCR error: {e}"
            self._close_shield_popup()
            if remaining is not None:
                break

        self._flags["shield_active"] = True
        self.shield_remaining_s = remaining
        if remaining is None:
            msg = f"SHIELDED{label}: Peace Shield icon present on farm:{farm_key} but timer unreadable (OCR: {raw!r})"
            self._log(f"  🛡 {msg}")
            return self._ok(action, msg)

        self._shield_state_write(farm_key, remaining)
        exp = _dt.now() + _td(seconds=remaining)
        h, rem = divmod(remaining, 3600)
        msg = f"SHIELDED{label}: {h}h{rem // 60:02d}m remaining, expires {exp:%m-%d %H:%M} (farm:{farm_key}, in-game)"
        self._log(f"  🛡 {msg}")

        if action.get("skip_if_full"):
            cfg = self.farm_settings.get("shield", {}) if isinstance(self.farm_settings, dict) else {}
            st = str(cfg.get("shield_type", "8hr shield")) if isinstance(cfg, dict) else "8hr shield"
            full_h = 24 if "24" in st else 8
            if remaining >= (full_h - 0.5) * 3600:
                skip = f"shield already near full ({h}h{rem // 60:02d}m of {full_h}h) - not replacing"
                self._log(f"  🛡 [shield] {skip}")
                return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip)
        return self._ok(action, msg)

    def _confirm_buff_replace(self, action: dict) -> ActionResult:
        """
        If the game shows 'Some Buff activated already. Further activation will replace
        the current one. Continue?', tap Confirm (the caller already decided replacing
        is wanted via read_shield_time/skip_if_full). No-op when the dialog isn't up.
        Matched by template (dialog text crop + Confirm button crop), not OCR.
        """
        import time as _time
        dlg = None
        for _try in range(3):
            shot = self.bot.screenshot()
            dlg = self.vision.find_template(shot, self._template_path("dlg_buff_already_active.png"), threshold=0.8)
            if dlg.found:
                break
            _time.sleep(1.0)
        if not dlg.found:
            return self._ok(action, f"confirm_buff_replace: no 'buff already active' dialog (best {dlg.confidence:.2f})")
        # The two buttons swap colours between appearances (Confirm blue/Cancel orange, or the
        # reverse) so a button-image template can hit Cancel. Confirm is always the LEFT button:
        # use a fixed offset from the dialog text (measured on the 540x960 capture).
        tx, ty = dlg.x - 95, dlg.y + 108
        self._do_tap(tx, ty)
        _time.sleep(2.0)
        self._log("  🛡 existing shield replaced (confirmed 'Some Buff activated already' dialog)")
        return self._ok(action, "confirmed buff replacement")

    def _skip_unless_enemy_buster_day(self, action: dict) -> ActionResult:
        """
        Gate a task on the Enemy Buster day of the weekly event cycle.

        If the farm setting (default "shield.only_on_buster_day") is off, the
        task continues unconditionally. If it is on, ABORT_TASK unless the
        tracked day of the cycle equals buster_day (default 6 — Saturday,
        matching the Day 1-7 numbering used by the FP schedule, Mon=1).

        The current day is resolved in priority order:
          1. The "Day N" header captured from the event calendar
             (logs/fp_current_event.json), projected forward across server
             midnights — the server's own numbering, most reliable.
          2. ISO weekday of the captured server date in logs/server_time.json
             (assumes the cycle starts on Monday).
          3. ISO weekday of the local date (last resort).

        Optional:
          setting    - dot-path to the toggle in farm_settings
                       (default "shield.only_on_buster_day")
          buster_day - day number 1-7 to require (default 6)
        """
        import json as _json
        from datetime import date as _date
        from pathlib import Path as _Path

        setting_path = action.get("setting", "shield.only_on_buster_day")
        buster_day   = int(action.get("buster_day", 6))

        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if not value:
            return self._ok(action,
                f"skip_unless_enemy_buster_day: '{setting_path}' is off — shielding regardless of day")

        if self.pre_buster_test_mode:
            msg = "pre-buster TEST override — treating as Enemy Buster day regardless of real day/time"
            self._log(f"  🧪 [shield] {msg}")
            return self._ok(action, msg)

        server_date = self._current_server_date()

        resolved = resolve_server_day(server_date)
        if resolved:
            current_day, source = resolved
        else:
            current_day = _date.today().isoweekday()
            source = "local date (no server date captured)"

        # Pre-buster window: on the day before buster day, farms with
        # 'Apply Shield Before Enemy Buster' enabled treat the final minutes
        # before rollover (PRE_BUSTER_WINDOW_START onward) as buster day so
        # they can shield just ahead of the reset.
        pre_buster = self.farm_settings
        for key in "shield.pre_buster_shield".split("."):
            pre_buster = pre_buster.get(key) if isinstance(pre_buster, dict) else None
        if pre_buster and current_day == (buster_day - 2) % 7 + 1:
            est = estimate_server_datetime()
            if est is not None and (est.hour, est.minute) >= PRE_BUSTER_WINDOW_START:
                msg = (f"pre-buster window (day {current_day}, server "
                       f"{est.hour:02d}:{est.minute:02d}) — treating as Enemy Buster day")
                self._log(f"  🛡 [shield] {msg}")
                return self._ok(action, msg)

        if current_day == buster_day:
            msg = f"Enemy Buster day confirmed (day {current_day}, from {source}) — continuing"
            self._log(f"  [shield] {msg}")
            return self._ok(action, msg)

        msg = (f"not Enemy Buster day (day {current_day}, from {source}, "
               f"need day {buster_day}) — skipping shield")
        self._log(f"  ⏭ [shield] {msg}")
        return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

    # ------------------------------------------------------------------
    # Full Preparedness schedule helpers
    # ------------------------------------------------------------------

    def _skip_if_fp_cycle_current(self, action: dict) -> ActionResult:
        """
        ABORT_TASK if fp_schedule.json already holds data for today's ISO day number
        within the current week. Runs daily — skips only once today's slot is captured.
        """
        import json as _json
        from datetime import date as _date, timedelta as _td
        from pathlib import Path as _Path

        server_date = self._current_server_date()

        if server_date:
            try:
                parts = server_date.split("-")
                sv_dt = _date(int(parts[0]), int(parts[1]), int(parts[2]))
            except (ValueError, IndexError):
                sv_dt = _date.today()
        else:
            sv_dt = _date.today()

        today_day = str(sv_dt.isoweekday())
        cycle_start = (sv_dt - _td(days=sv_dt.isoweekday() - 1)).isoformat()

        sched_path = _Path("logs/fp_schedule.json")
        if sched_path.exists():
            try:
                data = _json.loads(sched_path.read_text(encoding="utf-8"))
                day_slots = data.get("days", {}).get(today_day, {})
                if data.get("cycle_start_date") == cycle_start and len(day_slots) >= 6:
                    msg = f"FP Day {today_day} fully captured ({len(day_slots)} slots) for week of {cycle_start} — skipping"
                    if self.log_callback:
                        self.log_callback(f"  ✅ [fp_cycle] {msg}")
                    return ActionResult(
                        status=ActionStatus.ABORT_TASK, action=action, message=msg)
                elif day_slots:
                    if self.log_callback:
                        self.log_callback(
                            f"  [fp_cycle] Day {today_day} only has {len(day_slots)}/6 slots — running again")
            except Exception:
                pass

        return self._ok(action,
            f"skip_if_fp_cycle_current: Day {today_day} not yet fully captured — continuing")

    # Maps OCR text (lowercase, stripped) → task filename stem
    _FP_THEME_MAP = {
        # Full phrases (preferred — most specific)
        "hero progression":  "hero_progression",
        "army expansion":    "army_expansion",
        "age of science":    "age_of_science",
        "mod vehicle boost": "mod_vehicle",
        "mod vehicle":       "mod_vehicle",
        "shelter upgrade":   "shelter_upgrade",
        # Single-keyword fallbacks for partial/garbled OCR
        "hero":     "hero_progression",
        "army":     "army_expansion",
        "science":  "age_of_science",
        "shelter":  "shelter_upgrade",
        "boost":    "mod_vehicle",
        "mod":      "mod_vehicle",
    }

    def _read_fp_schedule(self, action: dict) -> ActionResult:
        """
        OCR the Full Preparedness calendar screen and save today's day schedule.

        Reads the single day currently visible (the game shows today's day when the
        calendar opens). Merges into logs/fp_schedule.json under that day's ISO key.

        Output file: logs/fp_schedule.json
          {
            "cycle_start_date": "2026-06-01",
            "recorded_at": "...",
            "days": {
              "3": { "00:00": "hero_progression", "04:00": "army_expansion", ... },
              ...
            }
          }
        """
        import re as _re
        import json as _json
        from datetime import datetime as _dt, date as _date, timedelta as _td
        from pathlib import Path as _Path

        server_date = self._current_server_date()

        current_day_num: str | None = None
        cycle_start_str: str | None = None
        if server_date:
            try:
                parts = server_date.split("-")
                sv_dt = _date(int(parts[0]), int(parts[1]), int(parts[2]))
                current_day_num = str(sv_dt.isoweekday())  # Mon=1, Sun=7
                cycle_start_str = (sv_dt - _td(days=sv_dt.isoweekday() - 1)).isoformat()
            except (ValueError, IndexError):
                pass
        if not current_day_num:
            # No server date — fall back to local date (same day in practice)
            local_dt = _date.today()
            current_day_num = str(local_dt.isoweekday())
            cycle_start_str = (local_dt - _td(days=local_dt.isoweekday() - 1)).isoformat()

        # OCR the current screen
        ss = self.bot.screenshot()
        ocr_results = self.vision.read_text(ss, min_confidence=0.2)

        # Group items into rows by Y proximity
        rows: list[list] = []
        for item in sorted(ocr_results, key=lambda r: r.y):
            placed = False
            for row in rows:
                if abs(item.y - row[0].y) <= 15:
                    row.append(item)
                    placed = True
                    break
            if not placed:
                rows.append([item])

        screen_day: str | None = None
        slots: dict[str, str] = {}

        for row in rows:
            row_text = " ".join(r.text for r in sorted(row, key=lambda r: r.x)).strip()
            if not row_text:
                continue

            # Identify day header
            if screen_day is None:
                day_m = _re.search(r'\bDay\s+(\d+)\b', row_text, _re.IGNORECASE)
                if day_m:
                    day_num = int(day_m.group(1))
                    if 1 <= day_num <= 7:
                        screen_day = str(day_num)
                    continue
                if _re.search(r'\bToday\b', row_text, _re.IGNORECASE) and current_day_num:
                    screen_day = current_day_num
                    continue
                continue

            # Stop if a new day header appears — don't let the next day's slots bleed in
            next_day_m = _re.search(r'\bDay\s+(\d+)\b', row_text, _re.IGNORECASE)
            if next_day_m and str(int(next_day_m.group(1))) != screen_day:
                break

            # Parse time + theme slots under the header
            time_m = _re.search(r'\b(\d{2})[:.](\d{2})\b', row_text)
            if not time_m:
                continue
            slot_time = f"{time_m.group(1)}:{time_m.group(2)}"  # normalize OCR's occasional ':' -> '.' misread
            theme_raw = row_text.replace(time_m.group(0), "").strip().lower()
            task_name = self._FP_THEME_MAP.get(theme_raw)
            if not task_name:
                for k, v in self._FP_THEME_MAP.items():
                    if k in theme_raw:
                        task_name = v
                        break
            if task_name:
                slots[slot_time] = task_name
                if self.log_callback:
                    self.log_callback(
                        f"  [fp_schedule] Day {screen_day}  {slot_time} → {task_name}")
            elif self.log_callback:
                self.log_callback(
                    f"  [fp_schedule] Day {screen_day}  {slot_time} — unknown theme: '{theme_raw}'")

            # Each day has exactly 6 slots — stop once we have them all
            if len(slots) >= 6:
                break

        # Fall back to server date if OCR missed the day header
        if screen_day is None:
            screen_day = current_day_num

        if not screen_day:
            return self._fail(action,
                "read_fp_schedule: could not determine current day — check OCR or server_time.json")

        # Load and merge into existing schedule
        sched_path = _Path("logs/fp_schedule.json")
        existing_data: dict = {}
        if sched_path.exists():
            try:
                existing_data = _json.loads(sched_path.read_text(encoding="utf-8"))
                # Migrate old single-day format
                if "schedule" in existing_data and "days" not in existing_data:
                    old = existing_data
                    existing_data = {
                        "cycle_start_date": old.get("cycle_start_date", ""),
                        "recorded_at": old.get("recorded_at", ""),
                        "days": {},
                    }
            except Exception:
                existing_data = {}

        existing_days: dict = existing_data.get("days", {})
        existing_days[screen_day] = slots

        _Path("logs").mkdir(exist_ok=True)
        out = {
            "cycle_start_date": cycle_start_str or existing_data.get("cycle_start_date", ""),
            "recorded_at":      _dt.now().isoformat(timespec="seconds"),
            "days":             {k: v for k, v in existing_days.items() if v},
        }
        sched_path.write_text(_json.dumps(out, indent=2))

        if self.log_callback:
            self.log_callback(
                f"  [fp_schedule] saved Day {screen_day}, {len(slots)} slot(s) "
                f"(week of {cycle_start_str})")

        return self._ok(action,
            f"read_fp_schedule: Day {screen_day}, {len(slots)} slot(s) saved")

    # Maps the farm's research.research_in dropdown value → on-screen template.
    _RESEARCH_TEMPLATE_MAP = {
        "New Home":              "btn_new_home.png",
        "Shelter Building":      "btn_shelter_building.png",
        "Elite Troops":          "btn_elite_troops.png",
        "Hero Training":         "btn_hero_training.png",
        "Alliance Recognition":  "btn_alliance_recognition.png",
        "Fully Armed Alliance":  "btn_fully_armed_alliance.png",
        "HQ Management":         "btn_hq_managment.png",
        "Seige To Sieze":        "btn_siege_to_seize.png",
        "Rapid Growth":          "btn_rapid_growth.png",
        "Military Strategies":   "btn_military_strategies.png",
        "Unit Special Training": "btn_unit_special_training.png",
        "Age of Steel":          "btn_age_of_steel.png",
        "Peace Shield":          "btn_peace_shield.png",
    }

    # Order of the cards on the Techs screen, left to right then top to bottom.
    _RESEARCH_ORDER = (
        "New Home", "Shelter Building", "Elite Troops",
        "Hero Training", "HQ Management", "Military Strategies",
        "Seige To Sieze", "Peace Shield", "Rapid Growth",
        "Alliance Recognition", "Fully Armed Alliance", "Unit Special Training",
        "Age of Steel",
    )

    def _tap_selected_research(self, action: dict) -> ActionResult:
        """
        Tap the research card the farm selected (research.research_in).  If that
        card is finished (MAX) or locked, tap the next open card in screen order,
        wrapping round to the start.  The saved setting is not changed.
        ABORT_TASK if no open card can be found.

        Parameters
        ----------
        max_scrolls   : how many scroll-down retries before giving up (default 1)
        scroll_x_pct  : X centre of scroll swipe as % of width  (default 50)
        scroll_y_pct  : Y centre of scroll swipe as % of height (default 60)
        distance_pct  : swipe distance as % of screen height    (default 40)
        duration_ms   : swipe duration in milliseconds          (default 500)
        wait_seconds  : pause after each scroll before rechecking (default 1.5)
        threshold     : vision confidence override (optional)
        """
        import time as _time

        cfg       = self.farm_settings.get("research", {})
        selection = cfg.get("research_in", "")
        if selection not in self._RESEARCH_TEMPLATE_MAP:
            msg = f"tap_selected_research: no template for selection '{selection}' — stopping task"
            if self.log_callback:
                self.log_callback(f"  ✗ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        threshold    = float(action.get("threshold")) if action.get("threshold") is not None else None
        max_scrolls  = int(action.get("max_scrolls", 1))
        scroll_x_pct = float(action.get("scroll_x_pct", 50))
        scroll_y_pct = float(action.get("scroll_y_pct", 60))
        distance_pct = float(action.get("distance_pct", 40))
        duration_ms  = int(action.get("duration_ms", 500))
        wait_secs    = float(action.get("wait_seconds", 1.5))

        w, h = self._screen_size()
        cx = int(w * scroll_x_pct / 100)
        cy = int(h * scroll_y_pct / 100)
        dy = int(h * distance_pct / 100)

        def _find(name):
            """Look for a card here, then further down, then back up."""
            tmpl = self._RESEARCH_TEMPLATE_MAP[name]
            path = self._template_path(tmpl)
            # 0 = no scroll, -1 = reveal cards below, +1 = reveal cards above
            for step in [0] + [-1] * max_scrolls + [1] * (2 * max_scrolls):
                if self._stop_event and self._stop_event.is_set():
                    return None, None
                if step:
                    self.bot.swipe(cx, cy, cx, cy + step * dy, duration_ms=duration_ms)
                    _time.sleep(wait_secs)
                ss = self.bot.screenshot()
                m  = self.vision.find_template(ss, path, threshold=threshold)
                self._log(f"  [research] '{name}' ({tmpl}) conf={m.confidence:.3f} found={bool(m)}")
                # Low on the screen the card's MAX banner is hidden: scroll first.
                if m and m.y < h * 0.78:
                    return m, ss
            return None, None

        start = self._RESEARCH_ORDER.index(selection)
        for name in self._RESEARCH_ORDER[start:] + self._RESEARCH_ORDER[:start]:
            match, ss = _find(name)
            if self._stop_event and self._stop_event.is_set():
                return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                    message="Bot stopped")
            if not match:
                if name == selection:
                    break
                continue
            state = self._research_card_state(ss, match)
            if state:
                self._log(f"  [research] '{name}' is {state} — trying the next one")
                continue
            self.bot.tap(match.x, match.y)
            note = "" if name == selection else f" (instead of '{selection}')"
            return self._ok(action, f"tap_selected_research: tapped '{name}'{note}")

        msg = f"tap_selected_research: no open research found from '{selection}' — stopping task"
        if self.log_callback:
            self.log_callback(f"  ✗ {msg}")
        return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

    def _research_card_state(self, screenshot, match) -> Optional[str]:
        """'finished', 'locked' or None for the Techs card whose image is at match."""
        x, y = match.x, match.y
        for state, tmpl, region in (
            ("finished", "research_card_max.png",    (x - 65, y,       x + 65, y + 140)),
            ("locked",   "research_card_locked.png", (x + 25, y - 140, x + 85, y + 30)),
        ):
            box = (max(0, region[0]), max(0, region[1]),
                   min(screenshot.width, region[2]), min(screenshot.height, region[3]))
            if self.vision.find_template(screenshot, self._template_path(tmpl),
                                         region=box, threshold=0.8):
                return state
        return None

    def _tap_template_from_setting(self, action: dict) -> ActionResult:
        """
        Tap the template mapped from a farm-setting value, scrolling down to
        find it if it isn't visible yet.

        Required action fields:
            setting - dot-path into farm_settings, e.g. "shield.shield_type"
            map     - dict of setting value → template filename, e.g.
                      {"8hr shield": "btn_8_hr_shield.png",
                       "24hr shield": "btn_24_hr_shield.png"}

        Optional (same scroll knobs as tap_selected_research):
            required      - if True, ABORT_TASK when not found after scrolling
                            (default False — log and continue so later actions
                            can handle the not-found case)
            tap_offset_x  : pixels to offset the tap right of the match centre (default 0)
            tap_offset_y  : pixels to offset the tap below the match centre (default 0)
                            (use to avoid tapping a dead inner image, e.g. tap the
                            price bar at the bottom of a shop item card)
            max_scrolls   : scroll-down retries before giving up (default 1)
            scroll_x_pct  : X centre of scroll swipe as % of width  (default 50)
            scroll_y_pct  : Y centre of scroll swipe as % of height (default 60)
            distance_pct  : swipe distance as % of screen height    (default 40)
            duration_ms   : swipe duration in milliseconds          (default 500)
            wait_seconds  : pause after each scroll before rechecking (default 1.5)
            threshold     : vision confidence override (optional)
        """
        import time as _time

        setting_path = action.get("setting")
        tmpl_map     = action.get("map")
        if not setting_path or not isinstance(tmpl_map, dict):
            return self._fail(action, "tap_template_from_setting requires 'setting' and 'map'")

        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        tmpl = tmpl_map.get(str(value)) if value is not None else None
        if not tmpl:
            msg = (f"tap_template_from_setting: no template for '{setting_path}' "
                   f"value '{value}' — stopping task")
            if self.log_callback:
                self.log_callback(f"  ✗ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        required     = action.get("required", False)
        threshold    = float(action.get("threshold")) if action.get("threshold") is not None else None
        max_scrolls  = int(action.get("max_scrolls", 1))
        scroll_x_pct = float(action.get("scroll_x_pct", 50))
        scroll_y_pct = float(action.get("scroll_y_pct", 60))
        distance_pct = float(action.get("distance_pct", 40))
        duration_ms  = int(action.get("duration_ms", 500))
        wait_secs    = float(action.get("wait_seconds", 1.5))
        tap_off_x    = int(action.get("tap_offset_x", 0))
        tap_off_y    = int(action.get("tap_offset_y", 0))
        path = self._template_path(tmpl)

        def _check():
            ss   = self.bot.screenshot()
            m    = self.vision.find_template(ss, path, threshold=threshold)
            conf = m.confidence if m is not None else 0
            self._log(f"  [setting_tap] '{value}' ({tmpl}) conf={conf:.3f} found={bool(m)}")
            return m

        match = _check()
        if match:
            self.bot.tap(match.x + tap_off_x, match.y + tap_off_y)
            return self._ok(action, f"tap_template_from_setting: tapped '{value}'")

        w, h = self._screen_size()
        cx = int(w * scroll_x_pct / 100)
        cy = int(h * scroll_y_pct / 100)
        dy = int(h * distance_pct / 100)
        for i in range(max_scrolls):
            if self._stop_event and self._stop_event.is_set():
                return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                    message="Bot stopped")
            self._log(f"  [setting_tap] not found — scrolling down ({i+1}/{max_scrolls})")
            self.bot.swipe(cx, cy, cx, cy - dy, duration_ms=duration_ms)
            _time.sleep(wait_secs)
            match = _check()
            if match:
                self.bot.tap(match.x + tap_off_x, match.y + tap_off_y)
                return self._ok(action,
                    f"tap_template_from_setting: tapped '{value}' after scroll")

        msg = (f"tap_template_from_setting: '{value}' ({tmpl}) not found after "
               f"{max_scrolls} scroll(s)")
        if required:
            if self.log_callback:
                self.log_callback(f"  ✗ {msg} — stopping task")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
        self._log(f"  [setting_tap] {msg} — continuing")
        # SKIPPED, not SUCCESS: nothing was tapped, so a set_flag on this
        # action must record False (e.g. shield.json's 'shield_found' gate
        # decides whether the buy-shield fallbacks run).
        return ActionResult(status=ActionStatus.SKIPPED, action=action,
                            message=f"{msg} — continuing")

    def _skip_to_unless_setting(self, action: dict) -> ActionResult:
        """
        Jump to step 'skip_to' (1-indexed) unless the farm-setting at 'setting'
        (dot-path, e.g. "train_troops.enable_assaulter") matches.

        Lets a JSON task gate a whole block of steps behind a GUI setting —
        if_flag/if_not_flag only read session flags set via set_flag, they can't
        see farm_settings directly, so this fills that gap.

        Without 'equals': truthy check (for boolean toggles).
        With 'equals': string-equality check (for select/dropdown settings where
        a non-empty value doesn't mean what you want — e.g. a level like "7" is
        just as truthy as "Promote Troops", so a plain truthy check can't tell
        them apart).

        Required action fields:
            setting - dot-path into farm_settings
            skip_to - 1-indexed step to jump to when the condition isn't met

        Optional:
            equals  - if set, condition is "setting value == equals" (string
                      comparison) instead of a plain truthy check

        Example JSON step (boolean toggle):
            {
                "action": "skip_to_unless_setting",
                "setting": "train_troops.enable_assaulter",
                "skip_to": 6,
                "note": "Skip the Assaulter block entirely when that toggle is off"
            }

        Example JSON step (dropdown value):
            {
                "action": "skip_to_unless_setting",
                "setting": "train_troops.assaulter_level",
                "equals": "Promote Troops",
                "skip_to": 12,
                "note": "Only check for a promotable tier if the dropdown is actually set to Promote Troops"
            }
        """
        setting_path = action.get("setting")
        skip_to_step = action.get("skip_to")
        if not setting_path or skip_to_step is None:
            return self._fail(action, "skip_to_unless_setting requires 'setting' and 'skip_to'")

        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None

        equals = action.get("equals")
        if equals is not None:
            condition_met = (str(value) == str(equals))
            condition_desc = f"equals '{equals}'"
        else:
            condition_met = bool(value)
            condition_desc = "is enabled"

        if condition_met:
            return self._ok(action, f"skip_to_unless_setting: '{setting_path}' {condition_desc} — continuing")

        msg = f"skip_to_unless_setting: '{setting_path}' does not match ({condition_desc}, actual='{value}') — jumping to step {skip_to_step}"
        self._log(f"  [skip_to_unless_setting] {msg}")
        result = self._ok(action, msg)
        result.skip_to = int(skip_to_step) - 1
        return result

    def _select_troop_level(self, action: dict) -> ActionResult:
        """
        Select a troop level from the horizontally-scrolling level carousel, driven
        by a farm setting (e.g. "train_troops.assaulter_level").

        Scrolls LEFT first (the carousel this was originally built against opens
        near the highest tier, and scrolling all the way left lands on tier 1),
        checking after each scroll. If still not found after max_scrolls, tries
        scrolling RIGHT instead (up to max_scrolls_right) — a different carousel
        layout (e.g. one already showing several tiers at once, like the
        camp-building training screen) may need the opposite direction, or the
        target tier may simply sit further right than left-scrolling reaches.

        If the setting's value equals 'promote_value' (default "Promote Troops")
        and 'locked_template' is configured, this uses POSITIVE lock detection:
        finds every visible match of locked_template (one shared icon, reused
        across all tiers/types), takes the leftmost one, and taps one
        tile_spacing_px to its left — i.e. the tile immediately before the
        first locked tier. This replaced an earlier confidence-only approach
        (inferring "locked" purely from a numbered template failing to match)
        after finding a genuinely-unlocked tier can legitimately score below a
        strict threshold due to capture-source noise, making it indistinguishable
        from an actually-locked tier — see project memory for 2026-08-06/07.
        Falls back to the old descending numbered-template scan (below) if no
        lock is ever found after scrolling both directions (e.g. every tier is
        already unlocked, so there's nothing to bound against).

        Without 'locked_template', this scans DESCENDING from level 10 down to 1
        (using only the {value} templates that actually exist on disk) and taps
        the first/highest one that visually matches, at each scroll position
        (both directions) — inferring "locked" from a non-match. Kept for
        backward compatibility and as the no-lock-found fallback above.

        For a specific numeric level, the same not-found-means-locked logic
        applies but WITHOUT the descending fallback: it deliberately does not
        drop to a lower level on its own, since silently training a different
        level than configured could be a surprise.

        Required action fields:
            setting          - dot-path into farm_settings, e.g. "train_troops.assaulter_level"
            template_pattern - template filename with a {value} placeholder (digit, e.g.
                               "btn_assaulter_{value}.png" -> "btn_assaulter_2.png") and/or
                               a {word} placeholder (word-form, only for levels 1-10, e.g.
                               "btn_tier_{word}_troop.png" -> "btn_tier_two_troop.png") — use
                               {word} for templates shared across troop types (generic tier
                               badges) since the farm setting itself is always a digit string.

        Optional:
            promote_value     - setting value meaning "find the highest unlocked tier" (default "Promote Troops")
            promote_max       - highest level to consider when scanning for promote_value (default 10)
            required          - if True, ABORT_TASK when not found after scrolling both directions (default False)
            max_scrolls       - scroll-left retries before trying the other direction (default 4 — tiers show ~4 at a time)
            max_scrolls_right - scroll-right retries after max_scrolls left attempts found nothing (default same as max_scrolls)
            scroll_x_pct      - X centre of scroll swipe as % of screen width  (default 70)
            scroll_y_pct      - Y centre of scroll swipe as % of screen height (default 67)
            distance_pct      - swipe distance as % of screen width            (default 25)
            duration_ms       - swipe duration in milliseconds                  (default 500)
            wait_seconds      - pause after each scroll before rechecking       (default 1.2)
            threshold         - vision confidence override (optional)
            locked_template   - shared "locked tier" icon filename; enables positive lock
                                 detection for the promote_value branch (see above)
            tile_spacing_px   - horizontal distance between adjacent tier slots, used to
                                 compute the tap position left of the first lock (default 99 —
                                 measured on the camp-building carousel; recalibrate if a
                                 different screen/layout uses this)
            lock_threshold    - vision confidence override for locked_template (optional)
            max_lock_backtrack - extra tile_spacing_px steps to walk further left if the
                                 candidate slot is itself still locked, e.g. two locked
                                 tiers in a row where only the rightmost one's icon cleared
                                 match threshold (default 5)
            value_override    - literal value to use INSTEAD of looking up 'setting' in
                                 farm_settings — for callers that must behave the same
                                 regardless of a farm's own train_troops configuration
                                 (e.g. the FP army_expansion flow, which always wants
                                 Highest Tier for every troop type independent of what
                                 the farm's regular training settings say). When set,
                                 'setting' becomes optional and is only used for logging.
        """
        import time as _time
        import os as _os

        _LEVEL_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
                        6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}

        def _resolve_template_name(pattern: str, lvl) -> str:
            name = pattern.replace("{value}", str(lvl))
            if "{word}" in name:
                try:
                    word = _LEVEL_WORDS[int(lvl)]
                except (ValueError, KeyError):
                    word = str(lvl)
                name = name.replace("{word}", word)
            return name

        def _with_skip_to(result: ActionResult) -> ActionResult:
            skip_to_step = action.get("skip_to")
            if skip_to_step is not None:
                result.skip_to = int(skip_to_step) - 1
            return result

        setting_path      = action.get("setting")
        template_pattern  = action.get("template_pattern")
        value_override    = action.get("value_override")
        if (not setting_path and value_override is None) or not template_pattern:
            return self._fail(action, "select_troop_level requires 'template_pattern' and either 'setting' or 'value_override'")

        if value_override is not None:
            # Bypasses farm_settings entirely — for callers (e.g. the FP
            # army_expansion flow) that must behave the same regardless of
            # what the farm's own train_troops settings say. setting_path is
            # only used for log messages in this mode, not looked up.
            value = value_override
            setting_path = setting_path or "(value_override)"
        else:
            value = self.farm_settings
            for key in setting_path.split("."):
                value = value.get(key) if isinstance(value, dict) else None

            if value is None:
                msg = f"select_troop_level: setting '{setting_path}' not configured — skipping"
                self._log(f"  [select_troop_level] {msg}")
                return _with_skip_to(self._ok(action, msg))

        required         = action.get("required", False)
        threshold        = float(action.get("threshold")) if action.get("threshold") is not None else None
        max_scrolls      = int(action.get("max_scrolls", 4))
        max_scrolls_right = int(action.get("max_scrolls_right", max_scrolls))
        scroll_x_pct = float(action.get("scroll_x_pct", 70))
        scroll_y_pct = float(action.get("scroll_y_pct", 67))
        distance_pct = float(action.get("distance_pct", 25))
        duration_ms  = int(action.get("duration_ms", 500))
        wait_secs    = float(action.get("wait_seconds", 1.2))
        w, h = self._screen_size()
        cx   = int(w * scroll_x_pct / 100)
        cy   = int(h * scroll_y_pct / 100)
        dist = int(w * distance_pct / 100)

        def _scroll(direction: str):
            # "left" swipe drags content leftward (finger moves right-to-left is
            # actually cx+dist for this screen's carousel — kept as originally
            # validated); "right" is the mirrored swipe.
            if direction == "left":
                self.bot.swipe(cx, cy, cx + dist, cy, duration_ms=duration_ms)
            else:
                self.bot.swipe(cx, cy, cx - dist, cy, duration_ms=duration_ms)
            _time.sleep(wait_secs)

        promote_value = action.get("promote_value", "Promote Troops")
        if str(value) == promote_value and action.get("promote_keeps_default"):
            # The training screen opens with the highest unlocked tier already selected.
            return _with_skip_to(self._ok(action,
                "select_troop_level: Promote Troops — keeping the preselected highest tier"))
        if str(value) == promote_value:
            locked_template = action.get("locked_template")
            if locked_template:
                tile_spacing_px = int(action.get("tile_spacing_px", 99))
                lock_threshold  = float(action.get("lock_threshold")) if action.get("lock_threshold") is not None else None
                locked_path = self._template_path(locked_template)

                def _scan_lock():
                    ss = self.bot.screenshot()
                    locks = self.vision.find_all_templates(ss, locked_path, threshold=lock_threshold)
                    if not locks:
                        self._log(f"  [select_troop_level] lock scan: no '{locked_template}' matches on screen")
                        return None
                    leftmost = min(locks, key=lambda m: m.x)
                    self._log(f"  [select_troop_level] lock scan: {len(locks)} lock(s) found, "
                              f"leftmost at ({leftmost.x},{leftmost.y}) conf={leftmost.confidence:.3f}")
                    return leftmost

                def _slot_is_locked(x: int, y: int, margin: int = 35) -> bool:
                    ss = self.bot.screenshot()
                    region = (x - margin, y - margin, x + margin, y + margin)
                    m = self.vision.find_template(ss, locked_path, threshold=lock_threshold, region=region)
                    return bool(m)

                def _tap_left_of_lock(lock, note: str):
                    # Don't assume only one tier is locked — the leftmost detected
                    # lock isn't necessarily the ONLY one (a neighboring locked
                    # tier's own icon can render against a different background
                    # and fall below match threshold without being detected in the
                    # initial full-screen scan). Walk left, positively re-checking
                    # each candidate slot, until landing on one that's confirmed
                    # NOT locked — confirmed live 2026-08-07: Shooter's scan found
                    # only one lock (tier 10) and tapped tier 9, which was also
                    # still locked.
                    max_backtrack = int(action.get("max_lock_backtrack", 5))
                    tap_x, tap_y = lock.x - tile_spacing_px, lock.y
                    steps = 0
                    while steps < max_backtrack and _slot_is_locked(tap_x, tap_y):
                        self._log(f"  [select_troop_level] lock scan: slot at ({tap_x},{tap_y}) "
                                  f"is also locked — stepping left")
                        tap_x -= tile_spacing_px
                        steps += 1
                    self.bot.tap(tap_x, tap_y)
                    return _with_skip_to(self._ok(action,
                        f"select_troop_level: Highest Tier — tapped tile left of lock at "
                        f"({lock.x},{lock.y}) -> ({tap_x},{tap_y}){note}"))

                lock = _scan_lock()
                if lock:
                    return _tap_left_of_lock(lock, "")

                for i in range(max_scrolls):
                    if self._stop_event and self._stop_event.is_set():
                        return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
                    self._log(f"  [select_troop_level] lock scan: none found — scrolling left ({i + 1}/{max_scrolls})")
                    _scroll("left")
                    lock = _scan_lock()
                    if lock:
                        return _tap_left_of_lock(lock, " after scroll left")

                for i in range(max_scrolls_right):
                    if self._stop_event and self._stop_event.is_set():
                        return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
                    self._log(f"  [select_troop_level] lock scan: still none found — scrolling right ({i + 1}/{max_scrolls_right})")
                    _scroll("right")
                    lock = _scan_lock()
                    if lock:
                        return _tap_left_of_lock(lock, " after scroll right")

                self._log("  [select_troop_level] lock scan: no lock found anywhere after scrolling "
                          "both directions — falling back to per-tier confidence scan")

            promote_max = int(action.get("promote_max", 10))
            candidates = []
            for lvl in range(promote_max, 0, -1):
                name = _resolve_template_name(template_pattern, lvl)
                if _os.path.exists(self._template_path(name)):
                    candidates.append((lvl, name))
            if not candidates:
                msg = (f"select_troop_level: Promote Troops — no level templates on disk "
                       f"matching pattern '{template_pattern}'")
                self._log(f"  ✗ {msg}")
                return _with_skip_to(ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg))

            def _scan():
                ss = self.bot.screenshot()
                for lvl, name in candidates:
                    m = self.vision.find_template(ss, self._template_path(name), threshold=threshold)
                    conf = m.confidence if m is not None else 0
                    self._log(f"  [select_troop_level] promote scan: level {lvl} ({name}) "
                              f"conf={conf:.3f} found={bool(m)}")
                    if m:
                        return lvl, m
                return None, None

            lvl, match = _scan()
            if match:
                self.bot.tap(match.x, match.y)
                return _with_skip_to(self._ok(action, f"select_troop_level: Promote Troops — tapped highest unlocked level {lvl}"))

            for i in range(max_scrolls):
                if self._stop_event and self._stop_event.is_set():
                    return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
                self._log(f"  [select_troop_level] promote scan: none matched — scrolling left ({i + 1}/{max_scrolls})")
                _scroll("left")
                lvl, match = _scan()
                if match:
                    self.bot.tap(match.x, match.y)
                    return _with_skip_to(self._ok(action,
                        f"select_troop_level: Promote Troops — tapped highest unlocked level {lvl} after scroll left"))

            for i in range(max_scrolls_right):
                if self._stop_event and self._stop_event.is_set():
                    return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
                self._log(f"  [select_troop_level] promote scan: still none matched — scrolling right ({i + 1}/{max_scrolls_right})")
                _scroll("right")
                lvl, match = _scan()
                if match:
                    self.bot.tap(match.x, match.y)
                    return _with_skip_to(self._ok(action,
                        f"select_troop_level: Promote Troops — tapped highest unlocked level {lvl} after scroll right"))

            msg = (f"select_troop_level: Promote Troops — no unlocked level found among "
                   f"{[l for l, _ in candidates]} after scrolling both directions")
            if required:
                self._log(f"  ✗ {msg} — stopping task")
                return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
            self._log(f"  [select_troop_level] {msg} — continuing")
            return _with_skip_to(ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg))

        template_name = _resolve_template_name(template_pattern, value)
        path = self._template_path(template_name)

        def _check():
            ss   = self.bot.screenshot()
            m    = self.vision.find_template(ss, path, threshold=threshold)
            conf = m.confidence if m is not None else 0
            self._log(f"  [select_troop_level] '{value}' ({template_name}) conf={conf:.3f} found={bool(m)}")
            return m

        match = _check()
        if match:
            self.bot.tap(match.x, match.y)
            return _with_skip_to(self._ok(action, f"select_troop_level: tapped level '{value}' (no scroll)"))

        for i in range(max_scrolls):
            if self._stop_event and self._stop_event.is_set():
                return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
            self._log(f"  [select_troop_level] not found — scrolling left ({i + 1}/{max_scrolls})")
            _scroll("left")
            match = _check()
            if match:
                self.bot.tap(match.x, match.y)
                return _with_skip_to(self._ok(action, f"select_troop_level: tapped level '{value}' after scroll left"))

        for i in range(max_scrolls_right):
            if self._stop_event and self._stop_event.is_set():
                return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
            self._log(f"  [select_troop_level] still not found — scrolling right ({i + 1}/{max_scrolls_right})")
            _scroll("right")
            match = _check()
            if match:
                self.bot.tap(match.x, match.y)
                return _with_skip_to(self._ok(action, f"select_troop_level: tapped level '{value}' after scroll right"))

        msg = (f"select_troop_level: level '{value}' ({template_name}) not found after "
               f"scrolling both directions — may not be unlocked yet")
        if required:
            self._log(f"  ✗ {msg} — stopping task")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
        self._log(f"  [select_troop_level] {msg} — continuing")
        return _with_skip_to(ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg))

    def _promote_highest_troop(self, action: dict) -> ActionResult:
        """
        Find every visible "promotable" up-arrow indicator in a troop-tier
        carousel, tap the one furthest right (highest tier — tiers are laid
        out left-to-right in ascending order, e.g. V, VI, VII, VIII, IX), then
        tap the Promote confirmation button.

        Multiple tiers can show the arrow at once. Picking by x-position lets
        one shared arrow template work across every tier and every troop type
        without needing separate templates per tier — see btn_promote_arrow.png.

        Optional:
            arrow_template          - up-arrow indicator template (default "btn_promote_arrow.png")
            promote_button_template - confirm button template (default "btn_promote_troop.png")
            threshold               - vision confidence override for the arrow search (optional).
                                      The arrow template is small (~18x19px) — lower this if matches
                                      are missed at the default confidence.
            wait_seconds            - pause after tapping the arrow before tapping Promote (default 2.0)
            required                - if True, ABORT_TASK when no arrow is found (default False —
                                      "nothing promotable right now" is a normal, expected outcome)
            log_skip                - message logged when no arrow is found
            skip_to                 - 1-indexed step to jump to unconditionally once this action
                                      finishes (found-and-promoted, not-found, or promote-button-missing
                                      all converge here) — use this to route back to a single shared
                                      step regardless of outcome
        """
        import time as _time

        def _with_skip_to(result: ActionResult) -> ActionResult:
            skip_to_step = action.get("skip_to")
            if skip_to_step is not None:
                result.skip_to = int(skip_to_step) - 1
            return result

        arrow_template   = action.get("arrow_template", "btn_promote_arrow.png")
        promote_template = action.get("promote_button_template", "btn_promote_troop.png")
        threshold        = float(action.get("threshold")) if action.get("threshold") is not None else None
        wait_secs        = float(action.get("wait_seconds", 2.0))
        required         = action.get("required", False)

        arrow_path = self._template_path(arrow_template)
        screenshot = self.bot.screenshot()
        candidates = self.vision.find_all_templates(screenshot, arrow_path, threshold=threshold)

        if not candidates:
            skip_msg = action.get("log_skip", f"'{arrow_template}' not found — nothing promotable right now")
            self._log(f"  [promote_highest_troop] {skip_msg}")
            if required:
                return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip_msg)
            return _with_skip_to(ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg))

        best = max(candidates, key=lambda m: m.x)
        self._log(f"  [promote_highest_troop] {len(candidates)} promotable tier(s) found "
                  f"at x={[c.x for c in candidates]} — tapping rightmost (highest tier) at ({best.x},{best.y})")
        self.bot.tap(best.x, best.y)
        _time.sleep(wait_secs)

        promote_path = self._template_path(promote_template)
        screenshot2 = self.bot.screenshot()
        promote_match = self.vision.find_template(screenshot2, promote_path, threshold=threshold)
        if not promote_match:
            msg = (f"promote_highest_troop: tapped highest promotable tier, but "
                   f"'{promote_template}' did not appear afterward")
            self._log(f"  ✗ {msg}")
            return _with_skip_to(self._fail(action, msg))

        self.bot.tap(promote_match.x, promote_match.y)
        return _with_skip_to(self._ok(action,
            f"promote_highest_troop: promoted highest available tier "
            f"({len(candidates)} candidate(s) found, tapped rightmost)"))

    def _get_estimated_server_time(self) -> tuple | None:
        """
        Returns (hour, minute) estimated current server time using server_time.json
        plus elapsed local wall-clock time.  Returns None if unavailable.
        """
        est = estimate_server_datetime()
        return (est.hour, est.minute) if est is not None else None

    def _fp_slot_is_current(self, slot_time: str, srv: tuple) -> bool:
        """Return True if slot_time (HH:MM) is the active 4-hour window for server (hour, min)."""
        try:
            sh, sm = map(int, slot_time.split(":"))
        except ValueError:
            return False
        server_mins = srv[0] * 60 + srv[1]
        slot_mins   = sh * 60 + sm
        next_mins   = slot_mins + 240
        if next_mins >= 1440:
            return server_mins >= slot_mins or server_mins < (next_mins % 1440)
        return slot_mins <= server_mins < next_mins

    def _skip_if_fp_event_current(self, action: dict) -> ActionResult:
        """
        ABORT_TASK if fp_current_event.json holds an event that is still active
        based on estimated server time (each FP slot spans 4 hours).
        Continues if the event has expired, so the caller re-captures the current one.
        """
        import json as _json
        from pathlib import Path as _Path

        p = _Path("logs/fp_current_event.json")
        if not p.exists():
            return self._ok(action, "skip_if_fp_event_current: no event captured yet — continuing")

        try:
            data      = _json.loads(p.read_text(encoding="utf-8"))
            slot_time = data.get("slot_time", "")
            task_name = data.get("task", "unknown")
        except Exception:
            return self._ok(action, "skip_if_fp_event_current: unreadable file — continuing")

        srv = self._get_estimated_server_time()
        if srv is None:
            return self._ok(action, "skip_if_fp_event_current: no server time — continuing")

        if self._fp_slot_is_current(slot_time, srv):
            msg = f"FP event '{task_name}' at {slot_time} still active — skipping"
            if self.log_callback:
                self.log_callback(f"  [fp_event] {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        return self._ok(action,
            f"skip_if_fp_event_current: '{task_name}' at {slot_time} has expired — re-capturing")

    def _read_current_fp_event(self, action: dict) -> ActionResult:
        """
        Detect the green-highlighted row in the FP schedule view and OCR its time + theme.
        Saves logs/fp_current_event.json with slot_time, task, and recorded_at.
        """
        import re as _re
        import json as _json
        from datetime import datetime as _dt
        from pathlib import Path as _Path

        ss  = self.bot.screenshot()
        w, h = ss.size
        img = ss.convert("RGB")
        pix = img.load()

        # Scan rows for green-dominant pixels (G channel beats R and B by margin)
        sample_step = max(1, w // 60)
        sample_cols = list(range(0, w, sample_step))
        green_rows  = []
        for y in range(h):
            green_count = sum(
                1 for x in sample_cols
                if (lambda r, g, b: g > r + 25 and g > b + 25 and g > 90)(*pix[x, y])
            )
            if green_count >= max(1, len(sample_cols) // 6):
                green_rows.append(y)

        if not green_rows:
            return self._fail(action, "read_current_fp_event: no green highlight detected")

        y_min = max(0,  min(green_rows) - 5)
        y_max = min(h,  max(green_rows) + 5)
        if self.log_callback:
            self.log_callback(f"  [fp_event] green band y={y_min}..{y_max}")

        # OCR the area above the green band for the nearest "Day N" section
        # header — the calendar's own day numbering, so no assumption about
        # which weekday the cycle starts on. The header closest above the
        # highlighted row is the current server day.
        day_num, day_y = None, -1
        try:
            hdr_results = self.vision.read_text(ss, region=(0, 0, w, y_min), min_confidence=0.3)
            for r in hdr_results:
                m = _re.search(r'\bday\b\s*(\d)?', r.text, _re.IGNORECASE)
                if m and r.y > day_y:
                    day_y  = r.y
                    day_num = int(m.group(1)) if m.group(1) else None
            if day_y >= 0 and day_num is None:
                # The digit didn't survive the full-screen pass (header text is
                # small) — re-OCR a 3x-upscaled crop of just the header band.
                import numpy as _np
                from PIL import Image as _Image
                band = img.crop((0, max(0, day_y - 18), w, min(h, day_y + 18)))
                band = band.resize((band.width * 3, band.height * 3), _Image.LANCZOS)
                self.vision._ensure_ocr()
                for _bbox, _txt, _conf in self.vision._ocr_reader.readtext(_np.array(band)):
                    if _re.fullmatch(r'[1-7]', _txt.strip()):
                        day_num = int(_txt.strip())
                        break
            if self.log_callback:
                if day_num:
                    self.log_callback(f"  [fp_event] current server day: {day_num} (header at y={day_y})")
                else:
                    self.log_callback("  ⚠ [fp_event] no 'Day N' header found above the highlighted row")
        except Exception as e:
            if self.log_callback:
                self.log_callback(f"  ⚠ [fp_event] day header OCR failed: {e}")

        raw_results = self.vision.read_text(ss, region=(0, y_min, w, y_max), min_confidence=0.25)
        raw = " ".join(r.text for r in raw_results)
        if self.log_callback:
            self.log_callback(f"  [fp_event] OCR: '{raw}'")

        time_m = _re.search(r'\b(\d{2})[:.](\d{2})\b', raw)
        if not time_m:
            return self._fail(action, f"read_current_fp_event: no time in '{raw}'")
        slot_time  = f"{time_m.group(1)}:{time_m.group(2)}"  # normalize OCR's occasional ':' -> '.' misread
        theme_raw  = raw.replace(time_m.group(0), "").strip().lower()

        task_name = self._FP_THEME_MAP.get(theme_raw)
        if not task_name:
            for k, v in self._FP_THEME_MAP.items():
                if k in theme_raw:
                    task_name = v
                    break

        if not task_name:
            return self._fail(action, f"read_current_fp_event: unknown theme '{theme_raw}'")

        _Path("logs").mkdir(exist_ok=True)
        out = {
            "slot_time":   slot_time,
            "task":        task_name,
            "recorded_at": _dt.now().isoformat(timespec="seconds"),
        }
        if day_num:
            out["day"] = day_num
            # Server date at capture time — lets skip_unless_enemy_buster_day
            # project the day forward across server midnights.
            out["day_server_date"] = self._current_server_date()
        _Path("logs/fp_current_event.json").write_text(_json.dumps(out, indent=2))
        if self.log_callback:
            self.log_callback(f"  [fp_event] {slot_time} → {task_name} — saved")

        return self._ok(action, f"read_current_fp_event: {slot_time} → {task_name}")

    def _dispatch_fp_task(self, action: dict) -> ActionResult:
        """
        Read the current FP event from fp_current_event.json and run its child task.
        Skips entirely if the cached event has expired (re-run check_event_calander to
        refresh) — a stale event no longer matches what's on screen, so running its
        task blind would just misfire taps against whatever the new event actually shows.
        """
        import json as _json
        from pathlib import Path as _Path

        p = _Path("logs/fp_current_event.json")
        if not p.exists():
            if self.log_callback:
                self.log_callback("  [fp_dispatch] no fp_current_event.json — run check_event_calander first")
            return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                message="dispatch_fp_task: no current event captured")

        try:
            data      = _json.loads(p.read_text(encoding="utf-8"))
            slot_time = data["slot_time"]
            active_task = data["task"]
        except Exception as e:
            return self._fail(action, f"dispatch_fp_task: bad fp_current_event.json — {e}")

        srv = self._get_estimated_server_time()
        if srv is not None and not self._fp_slot_is_current(slot_time, srv):
            msg = (f"'{active_task}' at {slot_time} has expired and hasn't been "
                   f"re-captured yet — skipping all FP tasks this pass")
            if self.log_callback:
                self.log_callback(f"  [fp_dispatch] {msg}")
            return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                message=f"dispatch_fp_task: {msg}")

        if self.log_callback:
            self.log_callback(f"  [fp_dispatch] slot {slot_time} → '{active_task}'")

        fp_cfg = self.farm_settings.get("full_preparedness", {})
        if not fp_cfg.get(active_task, True):
            msg = f"dispatch_fp_task: '{active_task}' disabled in Full Preparedness settings — skipping"
            if self.log_callback:
                self.log_callback(f"  [fp_dispatch] {msg}")
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg)

        task_path = get_resource_dir() / "tasks" / f"{active_task}.json"
        if not task_path.exists():
            return self._fail(action, f"dispatch_fp_task: task file not found: {active_task}.json")

        try:
            task_data    = _json.loads(task_path.read_text(encoding="utf-8"))
            task_actions = (task_data.get("actions", task_data)
                            if isinstance(task_data, dict) else task_data)
        except Exception as e:
            return self._fail(action, f"dispatch_fp_task: failed to load {active_task}.json — {e}")

        # fp_reward_collection.json records fp_chest1_claimed/fp_chest2_claimed/fp_chest3_claimed
        # on its three congrats checks — a flag is True only when a NEW claim was confirmed
        # on that specific pass. Re-run the event's full action list until a pass claims
        # nothing new, so a chest that only unlocks after another round of progress still
        # gets collected, while every pass always runs to completion (including the medal
        # chest steps) before we decide whether to loop again.
        chest_flag_names = ["fp_chest1_claimed", "fp_chest2_claimed", "fp_chest3_claimed"]
        max_iterations   = int(action.get("max_iterations", 5))
        ever_claimed     = [False] * len(chest_flag_names)

        for iteration in range(max_iterations):
            if iteration > 0 and self.log_callback:
                self.log_callback(
                    f"  [fp_dispatch] chest progress detected — retrying '{active_task}' "
                    f"(pass {iteration + 1}/{max_iterations})")

            for name in chest_flag_names:
                self._flags[name] = False

            any_new_this_pass = False
            si = 0
            while si < len(task_actions):
                if self._stop_event and self._stop_event.is_set():
                    return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                        message="Bot stopped")
                result = self.execute(task_actions[si])
                if result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT,
                                      ActionStatus.ABORT_TASK):
                    return result
                # Snapshot chest flags after every sub-action, not just once at
                # the end — some event tasks (e.g. shelter_upgrade.json) run
                # fp_reward_collection.json a second time within this same pass
                # to retry a chest that hadn't unlocked yet. That second run
                # re-checks chests 1/2 too and resets their flags to False when
                # there's nothing new to claim, which would otherwise clobber a
                # real claim already confirmed earlier in this same pass.
                for i, name in enumerate(chest_flag_names):
                    if self._flags.get(name):
                        ever_claimed[i] = True
                        any_new_this_pass = True
                si = result.skip_to if result.skip_to is not None else si + 1

            if not any_new_this_pass:
                break

        claimed_count = sum(ever_claimed)
        self._record_fp_chest_progress(active_task, claimed_count, len(chest_flag_names))
        if self.log_callback:
            self.log_callback(
                f"  [fp_dispatch] '{active_task}' chest progress: "
                f"{claimed_count}/{len(chest_flag_names)}")

        return self._ok(action,
            f"dispatch_fp_task: '{active_task}' (slot {slot_time}) complete — "
            f"{claimed_count}/{len(chest_flag_names)} chests")

    def _record_fp_chest_progress(self, event_name: str, claimed: int, total: int):
        """
        Persist how many of an FP event's numbered chests were claimed today,
        keyed by <port>_<server_date>_<event_name>, so Farm Stats can show a
        quick 'claimed/total' readout without re-deriving it from raw logs.
        """
        import json as _json
        from pathlib import Path as _Path
        from datetime import date as _date, datetime as _dt

        server_date = self._current_server_date() or str(_date.today())
        port = getattr(self.bot, "port", 0)
        key  = f"{port}_{server_date}_{event_name}"

        path = _Path("logs/fp_chest_progress.json")
        data: dict = {}
        if path.exists():
            try:
                data = _json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}

        data[key] = {
            "event":      event_name,
            "claimed":    claimed,
            "total":      total,
            "port":       port,
            "date":       server_date,
            "updated_at": _dt.now().isoformat(timespec="seconds"),
        }
        try:
            path.write_text(_json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _loop_until_template(self, action: dict) -> ActionResult:
        """
        Run on_each actions repeatedly until any template in 'any_of' is visible.
        Checks the done condition BEFORE each iteration — exits immediately if already done.

        Required:
          any_of          - list of template filenames; loop stops when any one is found

        Optional:
          on_each         - list of actions to run each iteration (default: [])
          max_iterations  - safety cap to prevent infinite loops (default: 30)
          threshold       - vision confidence override for the done-check templates

        Example:
          {
            "action": "loop_until_template",
            "any_of": ["btn_empty_radar_1.png", "btn_empty_radar_2.png"],
            "max_iterations": 30,
            "on_each": [ ... ]
          }
        """
        any_of = action.get("any_of", [])
        if not any_of:
            return self._fail(action, "loop_until_template requires 'any_of' list")

        on_each       = action.get("on_each", [])
        max_iter      = int(action.get("max_iterations", 30))
        threshold     = float(action.get("threshold")) if action.get("threshold") is not None else None

        for iteration in range(max_iter + 1):  # +1 so we check done state after final iteration too
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, f"loop_until_template: stop requested after {iteration} iteration(s)")

            # Check done condition
            screenshot = self.bot.screenshot()
            for tmpl in any_of:
                path = self._template_path(tmpl)
                match = self.vision.find_template(screenshot, path, threshold=threshold)
                if self.log_callback:
                    conf = match.confidence if match is not None else 0
                    self.log_callback(f"  [loop_until_template] done-check '{tmpl}' conf={conf:.3f} found={bool(match)}")
                if match:
                    return self._ok(action, f"Done — '{tmpl}' found after {iteration} iteration(s)")

            if iteration == max_iter:
                break

            self.log_callback and self.log_callback(f"  [loop_until_template] iteration {iteration + 1}/{max_iter} — running on_each")

            for sub in on_each:
                if self._stop_event and self._stop_event.is_set():
                    return self._ok(action, f"loop_until_template: stop requested mid-iteration {iteration + 1}")
                sub_result = self.execute(sub)
                if (sub_result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                        and self._is_device_disconnect(sub_result.message)):
                    self._log(f"  ⚠ [loop_until_template]: device disconnect detected mid-iteration "
                              f"— bailing out so the engine can reconnect")
                    return sub_result
                if sub_result.status == ActionStatus.ABORT_TASK:
                    return sub_result

        result = self._ok(action, f"loop_until_template: reached max_iterations ({max_iter}) without finding done template")
        skip_to_step = action.get("skip_to_on_not_found")
        if skip_to_step is not None:
            result.skip_to = int(skip_to_step) - 1
        return result

    def _loop_while_template(self, action: dict) -> ActionResult:
        """
        Run on_each actions repeatedly as long as a template is visible.
        Checks for the template at the top of every iteration; exits when not found.

        Required:
          template        - template filename to check each iteration

        Optional:
          on_each         - list of actions to run each iteration (default: [])
          max_iterations  - safety cap (default: 10)
          threshold       - vision confidence override for the check

        Example:
          {
            "action": "loop_while_template",
            "template": "btn_collect_truck.png",
            "max_iterations": 4,
            "on_each": [ ... ]
          }
        """
        template  = action.get("template")
        if not template:
            return self._fail(action, "loop_while_template requires 'template'")

        on_each   = action.get("on_each", [])
        max_iter  = int(action.get("max_iterations", 10))
        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None

        for iteration in range(max_iter):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, f"loop_while_template: stop requested after {iteration} iteration(s)")

            screenshot = self.bot.screenshot()
            path  = self._template_path(template)
            match = self.vision.find_template(screenshot, path, threshold=threshold)
            conf  = match.confidence if match is not None else 0
            self.log_callback and self.log_callback(
                f"  [loop_while_template] iter {iteration + 1}/{max_iter} — '{template}' conf={conf:.3f} found={bool(match)}")

            if not match:
                return self._ok(action, f"loop_while_template: '{template}' not found — exiting after {iteration} iteration(s)")

            for sub in on_each:
                if self._stop_event and self._stop_event.is_set():
                    return self._ok(action, f"loop_while_template: stop requested mid-iteration {iteration + 1}")
                sub_result = self.execute(sub)
                if (sub_result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                        and self._is_device_disconnect(sub_result.message)):
                    self._log(f"  ⚠ [loop_while_template]: device disconnect detected mid-iteration "
                              f"— bailing out so the engine can reconnect")
                    return sub_result
                if sub_result.status == ActionStatus.ABORT_TASK:
                    return sub_result

        return self._ok(action, f"loop_while_template: reached max_iterations ({max_iter})")

    def _check_truck_quality(self, action: dict) -> ActionResult:
        """
        Identifies truck quality on screen and taps go or refresh based on farm settings.

        Farm settings (trucks.*):
          enabled         - skip entirely if False
          allowed_trucks  - "S & A Trucks" | "B, C, & D" | "All"
          use_diamonds    - bool (reserved; affects future diamond-refresh logic)
          refresh_tickets - int, max number of refresh attempts before giving up

        Templates:
          btn_s_truck.png, btn_a_truck.png — S/A quality
          btn_b_truck.png, btn_c_truck.png, btn_d_truck.png — B/C/D quality

        On match:    taps btn_truck_go.png
        On no match: taps btn_truck_refresh.png (up to refresh_tickets times), then skips
        """
        truck_cfg     = self.farm_settings.get("trucks", {})
        enabled       = truck_cfg.get("enabled", True)
        allowed       = truck_cfg.get("allowed_trucks", "All")
        max_refreshes = int(truck_cfg.get("refresh_tickets", 0))

        if not enabled:
            return self._ok(action, "check_truck_quality: trucks disabled — skipping")

        QUALITY_MAP = {
            "S & A Trucks": ["btn_s_trucks.png", "btn_a_truck.png"],
            "B, C, & D":    ["btn_b_truck.png", "btn_c_truck.png", "btn_d_truck.png"],
            "All":          ["btn_s_trucks.png", "btn_a_truck.png",
                             "btn_b_truck.png", "btn_c_truck.png", "btn_d_truck.png"],
        }
        allowed_templates = QUALITY_MAP.get(allowed, QUALITY_MAP["All"])

        def _ensure_on_list():
            """Normalize back to the My Trucks list before returning, so the
            caller's loop can find the next truck. On a successful send the GO
            tap already returns to the list (no-op here); on a skip the quality
            panel is still open and needs one back-tap to dismiss. Detecting the
            list via btn_send_truck makes this correct for both cases."""
            time.sleep(1.5)
            ss = self.bot.screenshot()
            if self.vision.find_template(ss, self._template_path("btn_send_truck.png")):
                return  # already on the My Trucks list
            bp = self.vision.find_template(ss, self._template_path("btn_press_back.png"))
            if bp:
                self.bot.tap(bp.x, bp.y)
                time.sleep(2.0)

        for attempt in range(max_refreshes + 1):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "check_truck_quality: stop requested")

            screenshot = self.bot.screenshot()

            matched = None
            for tmpl_name in allowed_templates:
                path  = self._template_path(tmpl_name)
                match = self.vision.find_template(screenshot, path, threshold=0.85)
                conf  = match.confidence if match is not None else 0
                self.log_callback and self.log_callback(
                    f"  [check_truck_quality] '{tmpl_name}' conf={conf:.3f} found={bool(match)}")
                if match:
                    matched = tmpl_name
                    break

            if matched:
                self.log_callback and self.log_callback(
                    f"  [check_truck_quality] Match: '{matched}' (allowed={allowed}) — tapping GO")
                go_path  = self._template_path("btn_truck_go.png")
                time.sleep(0.5)
                go_screenshot = self.bot.screenshot()
                go_match = self.vision.find_template(go_screenshot, go_path)
                if go_match:
                    self.bot.tap(go_match.x, go_match.y)
                    _ensure_on_list()
                    return self._ok(action, f"check_truck_quality: matched '{matched}' — truck sent")
                # GO not visible — check if formation needs to be saved first
                escort_path = self._template_path("btn_deploy_escort_truck.png")
                escort_match = self.vision.find_template(go_screenshot, escort_path)
                if escort_match:
                    self.log_callback and self.log_callback(
                        "  [check_truck_quality] Formation not saved — running save sequence")
                    self.bot.tap(escort_match.x, escort_match.y)
                    time.sleep(4.0)
                    sel_path = self._template_path("btn_select_all_unit_truck.png")
                    sel_ss = self.bot.screenshot()
                    sel_match = self.vision.find_template(sel_ss, sel_path)
                    if sel_match:
                        self.bot.tap(sel_match.x, sel_match.y)
                    time.sleep(4.0)
                    save_path = self._template_path("btn_save_formation_truck.png")
                    save_ss = self.bot.screenshot()
                    save_match = self.vision.find_template(save_ss, save_path)
                    if save_match:
                        self.bot.tap(save_match.x, save_match.y)
                    time.sleep(4.0)
                    # Retry GO button after saving formation
                    go_ss2 = self.bot.screenshot()
                    go_match2 = self.vision.find_template(go_ss2, go_path)
                    if go_match2:
                        self.bot.tap(go_match2.x, go_match2.y)
                        _ensure_on_list()
                        return self._ok(action,
                            f"check_truck_quality: matched '{matched}' — formation saved, truck sent")
                    self.log_callback and self.log_callback(
                        "  [check_truck_quality] btn_truck_go still not visible after save — skipping")
                    _ensure_on_list()
                    return self._ok(action, "check_truck_quality: GO not found after save sequence — skipping")
                self.log_callback and self.log_callback(
                    "  [check_truck_quality] btn_truck_go not visible — skipping send")
                _ensure_on_list()
                return self._ok(action, "check_truck_quality: GO button not found — skipping")

            # No match on this attempt
            if attempt < max_refreshes:
                self.log_callback and self.log_callback(
                    f"  [check_truck_quality] No match (attempt {attempt + 1}/{max_refreshes + 1}) — refreshing")
                ref_path  = self._template_path("btn_truck_refresh.png")
                ref_match = self.vision.find_template(screenshot, ref_path)
                if ref_match:
                    self.bot.tap(ref_match.x, ref_match.y)
                    time.sleep(1.5)
                else:
                    self.log_callback and self.log_callback(
                        "  [check_truck_quality] btn_truck_refresh not on screen — stopping early")
                    break

        _ensure_on_list()
        return self._ok(action,
            f"check_truck_quality: no qualifying truck after {max_refreshes} refresh(es) "
            f"(allowed='{allowed}') — skipped")

    def _execute_truck_attack(self, action: dict) -> ActionResult:
        """
        Scans enemy trucks in the Other Trucks view, filters by target state, compares
        power before committing to a fight, and handles the formation-save / next-truck /
        refresh cycle automatically.

        Farm settings (trucks.*):
          attack_truck         - bool, must be True or this action is a no-op
          attack_state         - 1-4 digit string; only attack trucks from this state
                                 (leave empty to attack any state)
          attack_max_attempts  - int, how many full refresh cycles to try (default 3)

        Templates used:
          btn_other_blue_truck, btn_other_white_truck, btn_other_purple_truck
          btn_next_truck, btn_other_truck_refresh
          btn_other_truck_loot, btn_other_truck_plunder
          btn_other_truck_fight, btn_other_truck_fight_cont
          btn_back
        """
        import re as _re

        trucks_cfg   = self.farm_settings.get("trucks", {})
        if not trucks_cfg.get("attack_truck", False):
            return self._ok(action, "execute_truck_attack: disabled — skipping")

        target_state = str(trucks_cfg.get("attack_state", "")).strip()
        max_attempts = int(trucks_cfg.get("attack_max_attempts", 3))

        TRUCK_TEMPLATES = [
            "btn_other_blue_truck.png",
            "btn_other_white_truck.png",
            "btn_other_purple_truck.png",
        ]

        from pathlib import Path as _Path
        _debug_log = _Path("logs") / "truck_attack_debug.log"
        _debug_log.parent.mkdir(exist_ok=True)

        def _parse_power(text: str) -> float:
            # Return the LARGEST numeric value found — power (millions) always
            # dominates state numbers (3-4 digits) that share the same OCR band.
            t = text.replace(",", "").replace(" ", "")
            best = 0.0
            for num_str, sfx in _re.findall(r"([\d.]+)([KkMm]?)", t):
                try:
                    val = float(num_str)
                except ValueError:
                    continue
                sfx = sfx.upper()
                if sfx == "M":
                    val *= 1_000_000
                elif sfx == "K":
                    val *= 1_000
                if val > best:
                    best = val
            return best

        def _dbg(msg: str):
            """Write directly to file AND to GUI — survives bot being closed quickly."""
            self._log(msg)
            try:
                with open(_debug_log, "a", encoding="utf-8") as _f:
                    from datetime import datetime as _dt
                    _f.write(f"[{_dt.now():%H:%M:%S}] {msg}\n")
            except Exception:
                pass

        _ocr_save_counter = [0]  # mutable counter accessible inside nested function

        def _ocr_state(ss) -> tuple:
            """Return (state_number_str, raw_ocr_text) from the truck detail header."""
            w, h = ss.size
            x1, y1 = int(w * 0.02), int(h * 0.57)
            x2, y2 = int(w * 0.92), int(h * 0.75)
            # Popup header sits at the bottom of the screen (~60-67% height).
            # Scan 57-75% to capture the blue #NNN header band.
            results = self.vision.read_text(
                ss,
                region=(x1, y1, x2, y2),
                min_confidence=0.3,
            )
            raw = " ".join(r.text for r in results)
            _dbg(f"  [truck_attack] state OCR raw: '{raw}'")
            # Primary: "#NNN" — also accept common OCR misreads of '#' (H, &)
            # * intentionally excluded: it matches in-game chat scores like "*50"
            m = _re.search(r"[#H&]\s*(\d{1,4})", raw)
            if m:
                _dbg(f"  [truck_attack] state extracted (primary): '{m.group(1)}'")
                return m.group(1), raw
            # Fallback: first standalone 3-4 digit number (state numbers are always 3-4 digits)
            m = _re.search(r"\b(\d{3,4})\b", raw)
            if m:
                _dbg(f"  [truck_attack] state extracted (fallback): '{m.group(1)}'")
                return m.group(1), raw
            _dbg("  [truck_attack] state OCR: no state number found")
            # Save the full screenshot + cropped region so we can see what the bot sees
            _ocr_save_counter[0] += 1
            if _ocr_save_counter[0] <= 3:
                try:
                    _idx = _ocr_save_counter[0]
                    ss.save(str(_debug_log.parent / f"ocr_full_{_idx}.png"))
                    ss.crop((x1, y1, x2, y2)).save(
                        str(_debug_log.parent / f"ocr_region_{_idx}.png"))
                    _dbg(f"  [truck_attack] saved ocr_full_{_idx}.png and ocr_region_{_idx}.png")
                except Exception as _e:
                    _dbg(f"  [truck_attack] screenshot save failed: {_e}")
            return "", raw

        def _extract_name(raw: str) -> str:
            """Extract player name (between Lv.NN and power number) from truck OCR text."""
            m = _re.search(r'Lv\.\d+\s*(.+?)\s+[\d,]{5,}', raw)
            return m.group(1).strip() if m else ""

        import difflib as _difflib

        def _norm_name(raw_name: str) -> str:
            """Collapse OCR noise so the same player matches across passes:
            keep only letters/digits, uppercase. e.g. '[x969]LOGAN IIII' and
            '[x969JLOGAN IIII 3' both reduce to comparable forms."""
            return _re.sub(r'[^A-Za-z0-9]', '', raw_name or '').upper()

        def _name_is_skipped(raw_name: str) -> bool:
            """True if this player closely matches one already on the skip list.
            Uses a fuzzy ratio + containment so OCR drift (punctuation read as
            letters, stray trailing chars) doesn't defeat the skip."""
            n = _norm_name(raw_name)
            if len(n) < 4:
                return False
            for s in self._truck_attack_skip_names:
                if n == s:
                    return True
                if min(len(n), len(s)) >= 6 and (n in s or s in n):
                    return True
                if _difflib.SequenceMatcher(None, n, s).ratio() >= 0.82:
                    return True
            return False

        def _add_skip(raw_name: str):
            """Add a player to the skip list in normalized form."""
            n = _norm_name(raw_name)
            if len(n) >= 4:
                self._truck_attack_skip_names.add(n)

        def _tap_template(tmpl_name, screenshot=None) -> bool:
            if screenshot is None:
                screenshot = self.bot.screenshot()
            m = self.vision.find_template(screenshot, self._template_path(tmpl_name))
            if m:
                self.bot.tap(m.x, m.y)
                return True
            return False

        def _select_top_formation(ss=None) -> float:
            """Empty formation recovery: our power reads 0 because no troops are
            selected. Tap the top row of hero portraits (strongest, listed first)
            to fill the squad, then re-read and return our power so the caller can
            re-validate. Only call when our_pw == 0 (all slots empty)."""
            # Top-row hero slots in the roster grid, as fractions of screen W/H
            # (measured on the canonical 540x960 pre-fight screen).
            cols  = [0.176, 0.339, 0.502, 0.665, 0.828]
            row_y = 0.726
            if ss is None:
                ss = self.bot.screenshot()
            w, h = ss.size
            for cx in cols:
                self.bot.tap(int(w * cx), int(h * row_y))
                time.sleep(0.6)
            time.sleep(1.5)
            new_ss = self.bot.screenshot()
            left = " ".join(r.text for r in self.vision.read_text(
                new_ss,
                region=(int(w * 0.10), int(h * 0.01), int(w * 0.45), int(h * 0.08)),
                min_confidence=0.3))
            return _parse_power(left)

        def _open_first_truck() -> bool:
            """Tap any visible truck icon to open its detail panel. Returns True on success."""
            ss = self.bot.screenshot()
            for tmpl in TRUCK_TEMPLATES:
                m = self.vision.find_template(ss, self._template_path(tmpl))
                if m:
                    _dbg(f"  [truck_attack] tapping '{tmpl}'")
                    self.bot.tap(m.x, m.y)
                    time.sleep(2.0)
                    return True
            return False

        def _return_home():
            """Best-effort cleanup so the NEXT task (e.g. bounties) starts from a
            clean HQ view. Truck Attack can finish sitting in a post-fight overlay
            or the Other Trucks overview, where the bounty entry icon isn't visible.
            Dismiss any post-fight screen, back out to the world view, then return
            to HQ."""
            for _ in range(2):
                ss = self.bot.screenshot()
                if self.vision.find_template(
                        ss, self._template_path("btn_post_fight_continue.png")):
                    _tap_template("btn_post_fight_continue.png", ss)
                    time.sleep(2.0)
                else:
                    break
            for _ in range(3):
                ss = self.bot.screenshot()
                if self.vision.find_template(
                        ss, self._template_path("btn_go_to_hq_view_universal.png")):
                    break  # reached world view
                if not _tap_template("btn_back.png", ss):
                    break
                time.sleep(1.5)
            ss = self.bot.screenshot()
            if self.vision.find_template(
                    ss, self._template_path("btn_go_to_hq_view_universal.png")):
                _dbg("  [truck_attack] returning to HQ view")
                _tap_template("btn_go_to_hq_view_universal.png", ss)
                time.sleep(2.0)

        if not _open_first_truck():
            _return_home()
            return ActionResult(
                status=ActionStatus.ABORT_TASK,
                action=action,
                message="execute_truck_attack: no truck icons visible",
            )

        if not hasattr(self, "_truck_attack_skip_names"):
            self._truck_attack_skip_names = set()
        if not hasattr(self, "_truck_attack_count"):
            self._truck_attack_count = 0

        for attempt in range(max_attempts):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "execute_truck_attack: stop requested")

            _dbg(f"  [truck_attack] cycle {attempt + 1}/{max_attempts}")

            for slot in range(12):
                if self._stop_event and self._stop_event.is_set():
                    return self._ok(action, "execute_truck_attack: stop requested")

                ss             = self.bot.screenshot()
                state, _raw    = _ocr_state(ss)
                player_name    = _extract_name(_raw)
                _dbg(f"  [truck_attack] slot {slot + 1}/12 — state='{state}' target='{target_state}'")

                # Apply state filter
                if target_state and state != target_state:
                    _dbg(f"  [truck_attack] state mismatch '{state}' — advancing")
                    if not _tap_template("btn_next_truck.png"):
                        break
                    time.sleep(1.5)
                    continue

                # Skip players we already know we can't beat
                if player_name and _name_is_skipped(player_name):
                    _dbg(f"  [truck_attack] skipping '{player_name}' (outmatched previously)")
                    if not _tap_template("btn_next_truck.png"):
                        break
                    time.sleep(1.5)
                    continue

                # State matches — save screenshot then attempt loot
                _dbg(f"  [truck_attack] state '{state}' matched — saving screenshot")
                try:
                    self.bot.screenshot().save(str(_debug_log.parent / "match_found.png"))
                except Exception:
                    pass

                # Loot — opens the attack detail screen where Plunder button appears
                _dbg("  [truck_attack] tapping Loot")
                if not _tap_template("btn_other_truck_loot.png"):
                    _dbg("  [truck_attack] Loot button not found — advancing")
                    if not _tap_template("btn_next_truck.png"):
                        break
                    time.sleep(1.5)
                    continue
                time.sleep(3.0)

                # Plunder — try primary + alternates, pick best confidence
                # Extra second to let the world-map screen fully render after Loot
                time.sleep(1.0)
                _PLUNDER_TMPLS = [
                    "btn_other_truck_plunder_world.png",  # fresh crop from world-map view
                    "btn_other_trucks_plunder_alt.png",
                    "btn_other_trucks_plunder_alt_2.png",
                    "btn_other_truck_plunder.png",
                    "btn_other_trucks_plunder_alt_1.png",
                ]
                plunder_ss = self.bot.screenshot()
                _pw, _ph = plunder_ss.size
                # Search 45-100% height so the Plunder badge (~y=520-660 on 960px screen)
                # is fully captured. x capped at 80% to skip right-side nav buttons.
                _plunder_region = (int(_pw * 0.05), int(_ph * 0.45), int(_pw * 0.80), _ph)
                try:
                    plunder_ss.save(str(_debug_log.parent / "plunder_screen.png"))
                except Exception:
                    pass

                # Build annotated copy for visual debugging
                try:
                    from PIL import ImageDraw as _IDraw
                    _ann = plunder_ss.copy()
                    _ann_draw = _IDraw.Draw(_ann)
                    # Draw the search region boundary
                    _ann_draw.rectangle(
                        [_plunder_region[0], _plunder_region[1],
                         _plunder_region[2], _plunder_region[3]],
                        outline="blue", width=2,
                    )
                except Exception:
                    _ann = _ann_draw = None

                plunder_match = None
                for _pt in _PLUNDER_TMPLS:
                    _m = self.vision.find_template(
                        plunder_ss, self._template_path(_pt),
                        threshold=0.3, region=_plunder_region,
                    )
                    _c = getattr(_m, "confidence", 0)
                    _mx, _my = getattr(_m, "x", 0), getattr(_m, "y", 0)
                    _dbg(f"  [truck_attack] Plunder '{_pt}' conf={_c:.3f} found={bool(_m)} xy=({_mx},{_my})")
                    if _m and _ann_draw:
                        _col = "green" if _c >= 0.5 else ("yellow" if _c >= 0.4 else "red")
                        _ann_draw.ellipse([_mx-18, _my-18, _mx+18, _my+18], outline=_col, width=3)
                        _ann_draw.text((_mx+20, _my-10), f"{_pt[:22]} {_c:.2f}", fill=_col)
                    if _m and (plunder_match is None or _c > getattr(plunder_match, "confidence", 0)):
                        plunder_match = _m

                try:
                    if _ann:
                        _ann.save(str(_debug_log.parent / "plunder_annotated.png"))
                except Exception:
                    pass

                if not plunder_match:
                    _dbg("  [truck_attack] Plunder button not found in region — backing off")
                    _tap_template("btn_back.png", self.bot.screenshot())
                    time.sleep(2.0)
                    if not _tap_template("btn_next_truck.png"):
                        break
                    time.sleep(1.5)
                    continue
                _dbg(f"  [truck_attack] tapping Plunder at ({plunder_match.x},{plunder_match.y}) conf={getattr(plunder_match,'confidence',0):.3f}")
                self.bot.tap(plunder_match.x, plunder_match.y)
                # Wait for the pre-fight formation screen to fully render
                time.sleep(4.0)

                # Power check BEFORE tapping Fight — fight starts immediately on Fight tap
                # with no confirmation screen, so this is the only safe moment to back off.
                pre_fight_ss = self.bot.screenshot()
                try:
                    pre_fight_ss.save(str(_debug_log.parent / "pre_fight_screen.png"))
                except Exception:
                    pass
                w, h = pre_fight_ss.size
                # Read abbreviated M-values from the top header bar (e.g. "3.77M" / "12.55M").
                # Same band that shows cleanly in fight_screen.png — should also appear here.
                left_raw  = " ".join(r.text for r in self.vision.read_text(
                    pre_fight_ss, region=(int(w*0.10), int(h*0.01), int(w*0.45), int(h*0.08)), min_confidence=0.3))
                right_raw = " ".join(r.text for r in self.vision.read_text(
                    pre_fight_ss, region=(int(w*0.55), int(h*0.01), int(w*0.90), int(h*0.08)), min_confidence=0.3))
                our_pw    = _parse_power(left_raw)
                their_pw  = _parse_power(right_raw)
                _dbg(f"  [truck_attack] PRE-fight power check — ours={our_pw:,.0f} theirs={their_pw:,.0f}")
                _dbg(f"  [truck_attack] PRE-fight OCR left='{left_raw}'  right='{right_raw}'")

                # our power == 0 with a readable enemy means the formation is
                # EMPTY (no troops selected), not an OCR failure. Fill the squad
                # from the top of the roster and re-read before deciding.
                if our_pw == 0 and their_pw > 0:
                    _dbg("  [truck_attack] our power=0 — formation empty, selecting top heroes")
                    our_pw = _select_top_formation(pre_fight_ss)
                    _dbg(f"  [truck_attack] post-select power check — ours={our_pw:,.0f} theirs={their_pw:,.0f}")

                # Our side reads fine but the enemy side is empty → there is no
                # enemy formation to fight, i.e. we are OUT OF ATTACKS. The matched
                # truck keeps reappearing, so stop the whole loop instead of
                # rescanning forever (the skip-list can't catch it — the name OCR
                # drifts every pass).
                if our_pw > 0 and their_pw == 0:
                    _dbg("  [truck_attack] enemy power empty — out of attacks, stopping loop")
                    _tap_template("btn_back.png", pre_fight_ss)
                    time.sleep(2.0)
                    self._truck_attack_count = 0
                    self._truck_attack_skip_names = set()
                    self._mark_done_today({"task_key": "truck_attack"})
                    _return_home()
                    return ActionResult(
                        status=ActionStatus.ABORT_TASK,
                        action=action,
                        message="execute_truck_attack: out of attacks (enemy power empty)",
                    )

                # Back off if OCR failed to read either side — never fight blind
                if our_pw == 0 or their_pw == 0:
                    _dbg("  [truck_attack] power unreadable/empty (one or both sides = 0) — backing off, restarting scan")
                    if player_name:
                        _add_skip(player_name)
                        _dbg(f"  [truck_attack] added '{player_name}' to skip list (OCR fail — {len(self._truck_attack_skip_names)} skipped)")
                    _tap_template("btn_back.png", pre_fight_ss)
                    time.sleep(2.0)
                    _tap_template("btn_back.png", self.bot.screenshot())
                    time.sleep(2.0)
                    break  # restart scan from slot 1

                if their_pw > our_pw:
                    _dbg("  [truck_attack] outmatched — backing off, restarting scan")
                    if player_name:
                        _add_skip(player_name)
                        _dbg(f"  [truck_attack] added '{player_name}' to skip list ({len(self._truck_attack_skip_names)} skipped total)")
                    _tap_template("btn_back.png", pre_fight_ss)
                    time.sleep(2.0)
                    _tap_template("btn_back.png", self.bot.screenshot())
                    time.sleep(2.0)
                    break  # restart scan from slot 1

                # Power ok — now tap Fight (commits immediately, no confirmation).
                # Re-check once on a fresh screenshot in case the screen was
                # mid-render before concluding the button is genuinely absent.
                _dbg("  [truck_attack] power ok — tapping Fight")
                _fought = _tap_template("btn_other_truck_fight.png", pre_fight_ss)
                if not _fought:
                    time.sleep(1.5)
                    _fought = _tap_template("btn_other_truck_fight.png", self.bot.screenshot())
                if not _fought:
                    # No Fight button on a matched, plundered target = we cannot
                    # initiate a fight, i.e. OUT OF ATTACKS. Stop the whole loop
                    # instead of backing off and rescanning the same truck forever.
                    _dbg("  [truck_attack] Fight button not visible — out of attacks, stopping loop")
                    _tap_template("btn_back.png", self.bot.screenshot())
                    time.sleep(2.0)
                    self._truck_attack_count = 0
                    self._truck_attack_skip_names = set()
                    self._mark_done_today({"task_key": "truck_attack"})
                    _return_home()
                    return ActionResult(
                        status=ActionStatus.ABORT_TASK,
                        action=action,
                        message="execute_truck_attack: out of attacks (Fight button not visible)",
                    )

                time.sleep(2.0)
                fight_ss = self.bot.screenshot()
                try:
                    fight_ss.save(str(_debug_log.parent / "fight_screen.png"))
                except Exception:
                    pass

                _dbg("  [truck_attack] fight started — tapping Fight Continue")
                _tap_template("btn_other_truck_fight_cont.png", fight_ss)

                # Conditional battle wait. If a fast-forward button is available,
                # skip the long wait: tap it, give the battle a moment, then
                # continue. Otherwise wait out the battle (up to fight_timeout)
                # before continuing. Either way we finish on btn_post_fight_continue
                # to dismiss the results and return to the truck view.
                fight_timeout = float(trucks_cfg.get("fight_timeout_sec", 120))
                time.sleep(2.0)  # let the battle screen render the fast-forward button
                if self.vision.find_template(
                        self.bot.screenshot(), self._template_path("btn_fast_forward_fight.png")):
                    _dbg("  [truck_attack] fast-forward available — skipping wait")
                    _tap_template("btn_fast_forward_fight.png", self.bot.screenshot())
                    time.sleep(5.0)
                else:
                    _dbg(f"  [truck_attack] no fast-forward — waiting up to {fight_timeout:.0f}s")
                    _deadline = time.time() + fight_timeout
                    while time.time() < _deadline:
                        if self._stop_event and self._stop_event.is_set():
                            return self._ok(action, "execute_truck_attack: stop requested")
                        time.sleep(2.0)

                _dbg("  [truck_attack] tapping post-fight continue")
                _tap_template("btn_post_fight_continue.png", self.bot.screenshot())
                time.sleep(2.0)

                self._truck_attack_count += 1
                _dbg(f"  [truck_attack] fight complete ({self._truck_attack_count}/4) — returning")
                if self._truck_attack_count >= 4:
                    _dbg("  [truck_attack] 4 attacks complete — stopping loop")
                    self._truck_attack_count = 0
                    self._truck_attack_skip_names = set()
                    self._mark_done_today({"task_key": "truck_attack"})
                    _return_home()
                    return ActionResult(
                        status=ActionStatus.ABORT_TASK,
                        action=action,
                        message=f"execute_truck_attack: 4 attacks complete (state={state})",
                    )
                break  # restart task from action 1 to attack again

            # Inner loop ended (slots exhausted or break after fight/back-off) — refresh for next cycle
            if attempt < max_attempts - 1:
                _dbg("  [truck_attack] refreshing truck list for next cycle")
                # Debug: capture the screen we're on when looking for refresh,
                # so we can see where the post-fight back-taps actually land.
                try:
                    self.bot.screenshot().save(str(_debug_log.parent / "refresh_screen.png"))
                    _dbg("  [truck_attack] saved refresh_screen.png")
                except Exception:
                    pass
                if not _tap_template("btn_other_truck_refresh.png"):
                    _dbg("  [truck_attack] refresh button not found — stopping")
                    break
                time.sleep(3.0)
                if not _open_first_truck():
                    _dbg("  [truck_attack] no trucks after refresh — stopping")
                    break

        _return_home()
        return ActionResult(
            status=ActionStatus.ABORT_TASK,
            action=action,
            message=f"execute_truck_attack: no target found after {max_attempts} cycle(s)",
        )

    def _loop_task(self, action: dict) -> ActionResult:
        """
        Repeatedly run a sub-task JSON until it returns ABORT_TASK (e.g. badge not found).
        Use this to keep processing bounties/items until none remain.

        Required:
          task            - filename inside the tasks directory (e.g. "enable_purple_bounty.json")

        Optional:
          max_iterations  - safety cap (default: 20)

        The sub-task should use skip_task_if_not_found on its first detection step so it
        returns ABORT_TASK when there's nothing left to process, ending the loop cleanly.
        """
        import json as _json
        task_name = action.get("task")
        if not task_name:
            return self._fail(action, "loop_task requires 'task'")
        max_iter = int(action.get("max_iterations", 20))

        task_path = get_resource_dir() / "tasks" / task_name
        if not task_path.exists():
            return self._fail(action, f"loop_task: task file not found: {task_name}")

        try:
            task_data = _json.loads(task_path.read_text(encoding="utf-8"))
            task_actions = task_data.get("actions", task_data) if isinstance(task_data, dict) else task_data
        except Exception as e:
            return self._fail(action, f"loop_task: failed to load {task_name}: {e}")

        completed = 0
        for i in range(max_iter):
            if self._stop_event and self._stop_event.is_set():
                break
            if self.log_callback:
                self.log_callback(f"  [loop_task] '{task_name}' — attempt {i + 1}/{max_iter}")

            aborted = False
            si = 0
            while si < len(task_actions):
                if self._stop_event and self._stop_event.is_set():
                    return self._ok(action, f"loop_task: stopped at attempt {i + 1}")
                result = self.execute(task_actions[si])
                if (result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                        and self._is_device_disconnect(result.message)):
                    self._log(f"  ⚠ [loop_task] '{task_name}': device disconnect detected mid-sub-task "
                              f"— bailing out so the engine can reconnect instead of re-failing every remaining step")
                    return result
                if result.status == ActionStatus.ABORT_TASK:
                    aborted = True
                    break
                si = result.skip_to if result.skip_to is not None else si + 1

            if aborted:
                if self.log_callback:
                    self.log_callback(
                        f"  [loop_task] '{task_name}' — nothing found, loop done ({completed} completed)")
                break
            completed += 1

        if completed >= max_iter and self.log_callback:
            self.log_callback(f"  [loop_task] reached max {max_iter} iterations for '{task_name}'")

        return self._ok(action, f"loop_task: '{task_name}' done — {completed} completed")

    def _run_task(self, action: dict) -> ActionResult:
        """
        Load and execute all actions from a sub-task JSON file.

        Optional:
          setting       - dot-path into farm_settings (e.g. "shield.buy_from_alliance_store");
                          if present and the value is falsy, the sub-task is skipped
          contain_abort - if true, an ABORT_TASK from inside the sub-task ends only
                          the sub-task; the parent task keeps running

        Example:
          {"action": "run_task", "task": "fp_reward_collection.json"}
        """
        import json as _json
        task_name = action.get("task")
        if not task_name:
            return self._fail(action, "run_task requires 'task'")

        setting_path = action.get("setting")
        if setting_path:
            value = self.farm_settings
            for key in setting_path.split("."):
                value = value.get(key) if isinstance(value, dict) else None
            if not value:
                msg = f"run_task: '{setting_path}' is off — skipping '{task_name}'"
                self._log(f"  ⏭ {msg}")
                return ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg)

        task_path = get_resource_dir() / "tasks" / task_name
        if not task_path.exists():
            return self._fail(action, f"run_task: task file not found: {task_name}")

        try:
            task_data    = _json.loads(task_path.read_text(encoding="utf-8"))
            task_actions = task_data.get("actions", task_data) if isinstance(task_data, dict) else task_data
        except Exception as e:
            return self._fail(action, f"run_task: failed to load {task_name}: {e}")

        if self.log_callback:
            self.log_callback(f"  [run_task] running '{task_name}' ({len(task_actions)} action(s))")

        si = 0
        while si < len(task_actions):
            if self._stop_event and self._stop_event.is_set():
                break
            result = self.execute(task_actions[si])
            if (result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                    and self._is_device_disconnect(result.message)):
                self._log(f"  ⚠ [run_task] '{task_name}': device disconnect detected mid-sub-task "
                          f"— bailing out so the engine can reconnect instead of re-failing every remaining step")
                return result
            if result.status == ActionStatus.ABORT_TASK:
                if action.get("contain_abort"):
                    msg = f"'{task_name}' backed out: {result.message}"
                    self._log(f"  ⏭ [run_task] {msg} — continuing parent task")
                    return ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg)
                return result
            si = result.skip_to if result.skip_to is not None else si + 1

        return self._ok(action, f"run_task: '{task_name}' complete")

    def _run_task_if_template(self, action: dict) -> ActionResult:
        """
        Run a sub-task only if an identifying template is currently visible on screen.
        If the template is not found, continues silently to the next action.

        Required:
          template  - template filename to look for (e.g. "btn_fp_hero_progression.png")
          task      - task JSON filename inside tasks/ (e.g. "hero_progression.json")

        Optional:
          threshold - confidence override for the template check (default: engine threshold)

        Example:
          {"action": "run_task_if_template", "template": "btn_fp_hero_progression.png",
           "task": "hero_progression.json"}
        """
        import json as _json

        template  = action.get("template")
        task_name = action.get("task")
        if not template or not task_name:
            return self._fail(action, "run_task_if_template requires 'template' and 'task'")

        path       = self._template_path(template)
        screenshot = self.bot.screenshot()
        threshold  = action.get("threshold")
        match      = self.vision.find_template(screenshot, path,
                         **({"threshold": threshold} if threshold is not None else {}))

        if not match:
            if self.log_callback:
                self.log_callback(
                    f"  [run_task_if_template] '{template}' not found — skipping '{task_name}'")
            return ActionResult(status=ActionStatus.SKIPPED, action=action,
                                message=f"template not found, skipping {task_name}")

        task_path = get_resource_dir() / "tasks" / task_name
        if not task_path.exists():
            return self._fail(action, f"run_task_if_template: task file not found: {task_name}")

        try:
            task_data    = _json.loads(task_path.read_text(encoding="utf-8"))
            task_actions = task_data.get("actions", task_data) if isinstance(task_data, dict) else task_data
        except Exception as e:
            return self._fail(action, f"run_task_if_template: failed to load {task_name}: {e}")

        if self.log_callback:
            self.log_callback(
                f"  [run_task_if_template] '{template}' matched — running '{task_name}'")

        si = 0
        while si < len(task_actions):
            if self._stop_event and self._stop_event.is_set():
                return ActionResult(status=ActionStatus.SKIPPED, action=action, message="Bot stopped")
            result = self.execute(task_actions[si])
            if result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT, ActionStatus.ABORT_TASK):
                return result
            si = result.skip_to if result.skip_to is not None else si + 1

        return self._ok(action, f"run_task_if_template: '{task_name}' complete")

    def _tap_if_slots_available(self, action: dict) -> ActionResult:
        """
        Like if_template_tap, but first reads the formation counter (e.g. "3/3")
        via OCR. If all slots are occupied, skips the tap and returns SKIPPED so
        the enclosing loop can continue normally.

        Use this instead of if_template_tap for btn_radar_gather / btn_radar_attack
        so the bot doesn't attempt a march when every formation is already deployed.

        Parameters
        ----------
        template        : template filename to look for and tap (required)
        slots_x1_pct    : left edge of formation counter region  (default 83)
        slots_y1_pct    : top edge of formation counter region   (default 43)
        slots_x2_pct    : right edge of formation counter region (default 98)
        slots_y2_pct    : bottom edge of formation counter region(default 51)
        threshold       : vision confidence override (optional)
        """
        import re as _re

        template = action.get("template")
        if not template:
            return self._fail(action, "tap_if_slots_available requires 'template'")

        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()

        # ── Step 1: Is the template even on screen? ────────────────────
        path  = self._template_path(template)
        tmatch = self.vision.find_template(screenshot, path, threshold=threshold)
        conf  = getattr(tmatch, "confidence", 0) if tmatch else 0
        self._log(f"  [tap_if_slots_available] '{template}' conf={conf:.3f} found={bool(tmatch)}")

        if not tmatch:
            return ActionResult(
                status=ActionStatus.SKIPPED,
                action=action,
                message=f"'{template}' not visible — skip",
            )

        # ── Step 2: Read the formation counter via OCR ─────────────────
        w, h = screenshot.size
        x1 = int(w * float(action.get("slots_x1_pct", 83)) / 100)
        y1 = int(h * float(action.get("slots_y1_pct", 43)) / 100)
        x2 = int(w * float(action.get("slots_x2_pct", 98)) / 100)
        y2 = int(h * float(action.get("slots_y2_pct", 51)) / 100)

        ocr_results = self.vision.read_text(screenshot, region=(x1, y1, x2, y2),
                                             min_confidence=0.3)
        raw = " ".join(r.text for r in ocr_results)
        self._log(f"  [tap_if_slots_available] formation OCR: '{raw}'")

        slot_match = _re.search(r'(\d+)\s*/\s*(\d+)', raw)
        if slot_match:
            current = int(slot_match.group(1))
            total   = int(slot_match.group(2))
            if current >= total:
                msg = f"Radar incomplete — all formations busy ({current}/{total}), skipping radar task"
                self._log(f"  ⚠ {msg}")
                return ActionResult(
                    status=ActionStatus.ABORT_TASK,
                    action=action,
                    message=msg,
                )
            self._log(f"  [tap_if_slots_available] {current}/{total} — slot available, tapping")
        else:
            # Counter unreadable — proceed anyway (fail-open)
            self._log(f"  [tap_if_slots_available] counter unreadable ('{raw}') — proceeding")

        # ── Step 3: Tap ────────────────────────────────────────────────
        self.bot.tap(tmatch.x, tmatch.y)
        slot_info = f"{current}/{total}" if slot_match else "?/?"
        return self._ok(action, f"Tapped '{template}' ({slot_info} slots used)")

    def _check_formations_busy(self, action: dict) -> ActionResult:
        """
        Abort the task if max formations have already been dispatched this session,
        or if a slot scan shows all eligible slots are occupied.

        When 'slots' are provided (same format as tap_free_formation), uses the
        proven slot-by-slot timer OCR scan. This is far more reliable than the
        small counter region OCR and works on the world view before any navigation.

        Parameters
        ----------
        slots           : list of {"x_pct", "y_pct"} — same as tap_free_formation
        locked_template : template filename to exclude last slot (optional)
        timer_width_pct : half-width of OCR region per slot (default 6.0)
        """
        import re as _re

        # ── Session counter check ─────────────────────────────────────────
        max_formations = int(self.farm_settings.get("gathering", {}).get("max_formations", 0))
        if max_formations > 0 and self._formations_sent >= max_formations:
            msg = f"Max formations reached ({self._formations_sent}/{max_formations}) — skipping task"
            self._log(f"  ⚠ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        # ── Slot-by-slot scan (if slots provided) ────────────────────────
        slots = action.get("slots", [])
        if not slots:
            # No slots provided — skip slot scan, proceed
            return self._ok(action, "Formations available (no slot scan)")

        timer_re      = _re.compile(r'[A-Za-z0-9]{2,}[hHmMsS](?:\b|$)|\d+[hHmMsS]\d+|\d{3,}|\d+:\d+')
        timer_width   = float(action.get("timer_width_pct", 6.0))
        locked_template = action.get("locked_template")
        threshold     = float(action.get("threshold")) if action.get("threshold") is not None else None

        screenshot = self.bot.screenshot()
        w, h       = screenshot.size

        active_slots = list(slots)
        if locked_template and active_slots:
            path  = self._template_path(locked_template)
            match = self.vision.find_template(screenshot, path, threshold=threshold)
            if match:
                active_slots = active_slots[:-1]
                self._log(f"  [check_formations_busy] last slot locked — checking {len(active_slots)} slot(s)")

        all_y      = [float(s.get("y_pct", 50)) for s in slots]
        free_count = 0

        for idx, slot in enumerate(active_slots):
            sx_pct = float(slot.get("x_pct", 50))
            sy_pct = float(slot.get("y_pct", 50))

            orig_idx = slots.index(slot)
            if orig_idx + 1 < len(all_y):
                next_y  = all_y[orig_idx + 1]
                scan_y2 = sy_pct + (next_y - sy_pct) * 0.85
            else:
                scan_y2 = sy_pct + 6.0

            x1 = int(w * max(sx_pct - timer_width, 0) / 100)
            y1 = int(h * (sy_pct + 1.0) / 100)
            x2 = int(w * min(sx_pct + timer_width, 100) / 100)
            y2 = int(h * scan_y2 / 100)

            ocr_results = self.vision.read_text(screenshot, region=(x1, y1, x2, y2),
                                                min_confidence=0.3)
            raw       = " ".join(r.text for r in ocr_results).strip()
            has_timer = bool(timer_re.search(raw))
            self._log(f"  [check_formations_busy] slot {idx + 1} OCR: '{raw}' timer={has_timer} → {'busy' if has_timer else 'free'}")
            if not has_timer:
                free_count += 1

        self._log(f"  [check_formations_busy] {free_count}/{len(active_slots)} slot(s) free")

        if free_count == 0:
            msg = "All formation slots busy — skipping task"
            self._log(f"  ⚠ {msg}")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        return self._ok(action, f"Formations available ({free_count} free)")

    def _tap_template_or_zone(self, action: dict) -> ActionResult:
        """
        Try to find and tap a template. If not found, tap a fallback screen zone.

        Parameters
        ----------
        template  : template filename to look for (required)
        x_pct     : fallback tap X position as % of screen width  (required if template may not be found)
        y_pct     : fallback tap Y position as % of screen height (required if template may not be found)
        threshold : vision confidence override (optional)
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "tap_template_or_zone requires 'template'")

        x_pct = action.get("x_pct")
        y_pct = action.get("y_pct")
        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None

        screenshot = self.bot.screenshot()
        path   = self._template_path(template)
        tmatch = self.vision.find_template(screenshot, path, threshold=threshold)
        conf   = getattr(tmatch, "confidence", 0) if tmatch else 0
        self._log(f"  [tap_template_or_zone] '{template}' conf={conf:.3f} found={bool(tmatch)}")

        if tmatch:
            self._do_tap(tmatch.x, tmatch.y)
            return self._ok(action, f"Tapped template '{template}'")

        if x_pct is None or y_pct is None:
            return self._fail(action, f"tap_template_or_zone: '{template}' not found and no fallback zone specified")

        w, h = self._screen_size()
        fx = int(w * float(x_pct) / 100)
        fy = int(h * float(y_pct) / 100)
        self._log(f"  [tap_template_or_zone] '{template}' not found — fallback tap ({x_pct}%, {y_pct}%) = ({fx},{fy})")
        self._do_tap(fx, fy)
        return self._ok(action, f"'{template}' not found — tapped fallback zone ({x_pct}%, {y_pct}%)")

    def _find_template_with_scroll(self, action: dict) -> ActionResult:
        """
        Look for a template on screen. If not found, scroll right then left and
        recheck after each scroll. Aborts the task if still not found after both.

        Parameters
        ----------
        template        : template filename to look for and tap (required)
        scroll_x_pct   : X centre of the scroll swipe as % of screen width  (default 70)
        scroll_y_pct   : Y centre of the scroll swipe as % of screen height (default 67)
        distance_pct   : swipe distance as % of screen width                (default 40)
        duration_ms    : swipe duration in milliseconds                      (default 500)
        wait_seconds   : pause after each scroll before rechecking           (default 1.5)
        log_not_found  : message logged and returned when aborting task
        threshold      : vision confidence override (optional)
        """
        import time as _time

        template = action.get("template")
        if not template:
            return self._fail(action, "find_template_with_scroll requires 'template'")

        threshold    = float(action.get("threshold")) if action.get("threshold") is not None else None
        scroll_x_pct = float(action.get("scroll_x_pct", 70))
        scroll_y_pct = float(action.get("scroll_y_pct", 67))
        distance_pct = float(action.get("distance_pct", 40))
        duration_ms  = int(action.get("duration_ms", 500))
        wait_secs    = float(action.get("wait_seconds", 1.5))
        not_found_msg = action.get("log_not_found",
                                   f"'{template}' not found after scrolling — skipping task")

        path = self._template_path(template)
        last_ss = None

        def _check():
            nonlocal last_ss
            ss   = self.bot.screenshot()
            last_ss = ss
            m    = self.vision.find_template(ss, path, threshold=threshold)
            conf = m.confidence if m is not None else 0
            self._log(f"  [find_template_with_scroll] '{template}' conf={conf:.3f} found={bool(m)}")
            return m

        # ── Attempt 1: check immediately ─────────────────────────────────
        match = _check()
        if match:
            self.bot.tap(match.x, match.y)
            return self._ok(action, f"Found and tapped '{template}' (no scroll needed)")

        w, h = self._screen_size()
        sx   = int(w * scroll_x_pct / 100)
        sy   = int(h * scroll_y_pct / 100)
        dist = int(w * distance_pct / 100)

        # ── Attempt 2: scroll right, then check ──────────────────────────
        self._log(f"  [find_template_with_scroll] not found — scrolling right")
        self.bot.swipe(sx, sy, sx - dist, sy, duration_ms=duration_ms)
        _time.sleep(wait_secs)
        match = _check()
        if match:
            self.bot.tap(match.x, match.y)
            return self._ok(action, f"Found and tapped '{template}' after scroll right")

        # ── Attempt 3: scroll left, then check ───────────────────────────
        self._log(f"  [find_template_with_scroll] not found — scrolling left")
        left_sx = int(w * 0.2)
        self.bot.swipe(left_sx, sy, left_sx + dist, sy, duration_ms=duration_ms)
        _time.sleep(wait_secs)
        match = _check()
        if match:
            self.bot.tap(match.x, match.y)
            return self._ok(action, f"Found and tapped '{template}' after scroll left")

        # ── Not found after both scrolls ─────────────────────────────────
        if last_ss is not None:
            self._check_frozen_screen(last_ss, f"find_template_with_scroll: '{template}'")
        self._log(f"  ⚠ {not_found_msg}")
        return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=not_found_msg)

    def _tap_template_search(self, action: dict) -> ActionResult:
        """
        Search for a template across the full HQ view using a 5-scroll sweep:
        down → left → up → right → down. Taps it if found at any point.
        If not found after all scrolls: logs a warning and continues (default),
        or ABORT_TASKs when 'required' is set — use that for prerequisites the
        rest of the task can't proceed without (e.g. a building that must be
        located and entered before anything downstream makes sense).

        Parameters
        ----------
        template            : template filename to search for and tap (required)
        fallback_template   : single fallback template, tried at the same scroll positions
        fallback_templates  : list of fallback templates, tried in order after the primary
                              (both forms combine — same convention as if_template_tap)
        scroll_x_pct   : X centre of scroll swipe as % of screen width  (default 50)
        scroll_y_pct   : Y centre of scroll swipe as % of screen height (default 50)
        distance_pct   : swipe distance as % of screen dimension        (default 40)
        duration_ms    : swipe duration in milliseconds                  (default 500)
        wait_seconds   : pause after each scroll before rechecking       (default 1.5)
        threshold      : vision confidence override (optional)
        required       : if True, ABORT_TASK instead of skipping when not found (default False)
        skip_to_on_found : 1-indexed step number to jump to when found (same convention as if_template_tap)
        skip_to_on_not_found : 1-indexed step number to jump to when NOT found after the full sweep
                              (e.g. to bail out to whatever comes after a repeat-until-empty block
                              instead of wasting more scroll passes once one comes up empty)

        Returns SKIPPED (not SUCCESS) when not found and 'required' is false — same convention
        if_template_tap/check_template_present use, so 'set_flag' correctly records found/not-found.
        """
        import time as _time

        template = action.get("template")
        if not template:
            return self._fail(action, "tap_template_search requires 'template'")

        templates_to_try = [template]
        fallback = action.get("fallback_template")
        if fallback:
            templates_to_try.append(fallback)
        templates_to_try.extend(action.get("fallback_templates", []))

        threshold      = float(action.get("threshold")) if action.get("threshold") is not None else None
        scroll_x_pct   = float(action.get("scroll_x_pct", 50))
        scroll_y_pct   = float(action.get("scroll_y_pct", 50))
        distance_x_pct = float(action.get("distance_x_pct", action.get("distance_pct", 40)))
        distance_y_pct = float(action.get("distance_y_pct", action.get("distance_pct", 40)))
        duration_ms    = int(action.get("duration_ms", 500))
        wait_secs      = float(action.get("wait_seconds", 1.5))
        ignore_top_pct = float(action.get("ignore_top_pct", 0))
        required       = action.get("required", False)
        paths = [(tmpl, self._template_path(tmpl)) for tmpl in templates_to_try]
        last_ss = None

        def _check():
            nonlocal last_ss
            ss   = self.bot.screenshot()
            last_ss = ss
            w, h = ss.size
            region = (0, int(h * ignore_top_pct / 100), w, h) if ignore_top_pct > 0 else None
            for tmpl, path in paths:
                m = self.vision.find_template(ss, path, threshold=threshold, region=region)
                self._log(f"  [tap_template_search] '{tmpl}' found={bool(m)}")
                if m:
                    return tmpl, m
            return None, None

        def _scroll(direction):
            w, h = self._screen_size()
            cx = int(w * scroll_x_pct / 100)
            cy = int(h * scroll_y_pct / 100)
            dx = int(w * distance_x_pct / 100)
            dy = int(h * distance_y_pct / 100)
            if direction == "down":
                self.bot.swipe(cx, cy, cx, cy - dy, duration_ms=duration_ms)
            elif direction == "up":
                self.bot.swipe(cx, cy, cx, cy + dy, duration_ms=duration_ms)
            elif direction == "left":
                self.bot.swipe(cx, cy, cx + dx, cy, duration_ms=duration_ms)
            elif direction == "right":
                self.bot.swipe(cx, cy, cx - dx, cy, duration_ms=duration_ms)
            _time.sleep(wait_secs)

        def _found_result(matched_template, direction_note):
            result = self._ok(action, f"tap_template_search: '{matched_template}' {direction_note}")
            skip_to_step = action.get("skip_to_on_found")
            if skip_to_step is not None:
                result.skip_to = int(skip_to_step) - 1
            return result

        # Initial check — no scroll yet
        matched_template, match = _check()
        if match:
            self.bot.tap(match.x, match.y)
            return _found_result(matched_template, "found (no scroll)")

        for direction in ("left", "left", "up", "right", "right", "right", "right", "down", "left", "down", "left", "left"):
            self._log(f"  [tap_template_search] not found — scrolling {direction}")
            _scroll(direction)
            matched_template, match = _check()
            if match:
                self.bot.tap(match.x, match.y)
                return _found_result(matched_template, f"found after scroll {direction}")

        msg = f"tap_template_search: none of {templates_to_try} found after full search"
        if last_ss is not None and self._check_frozen_screen(last_ss, f"tap_template_search: '{template}'"):
            # Game was restarted: the rest of this task's steps are stale, abort it.
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action,
                                message=f"{msg} — game restarted after frozen screen, aborting task")
        if required:
            self._log(f"  ✗ {msg} — stopping task")
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=f"{msg} — stopping task")
        self._log(f"  [tap_template_search] {msg} — skipping")
        result = ActionResult(status=ActionStatus.SKIPPED, action=action, message=f"{msg}, skipped")
        skip_to_step = action.get("skip_to_on_not_found")
        if skip_to_step is not None:
            result.skip_to = int(skip_to_step) - 1
        return result

    def _tap_template_or_template(self, action: dict) -> ActionResult:
        """
        Try to find and tap a primary template. If not found, try a fallback template.
        If neither is found, skips (if required=false) or fails.

        Parameters
        ----------
        template           : primary template filename (required)
        fallback_template  : single fallback template filename
        fallback_templates : list of fallback template filenames, tried in order
                             (at least one fallback required via either key)
        threshold          : vision confidence override (optional)
        required           : if False, returns SKIPPED when none found (default True)
        """
        template  = action.get("template")
        fallbacks = []
        if action.get("fallback_template"):
            fallbacks.append(action["fallback_template"])
        fallbacks.extend(action.get("fallback_templates", []))
        if not template or not fallbacks:
            return self._fail(action,
                "tap_template_or_template requires 'template' and "
                "'fallback_template' or 'fallback_templates'")

        threshold  = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()

        # ── Try primary ──────────────────────────────────────────────────
        path   = self._template_path(template)
        tmatch = self.vision.find_template(screenshot, path, threshold=threshold)
        conf   = getattr(tmatch, "confidence", 0) if tmatch else 0
        self._log(f"  [tap_template_or_template] '{template}' conf={conf:.3f} found={bool(tmatch)}")
        skip_to_step = action.get("skip_to_on_found")
        skip_to_idx  = (int(skip_to_step) - 1) if skip_to_step is not None else None

        if tmatch:
            self._log(f"  [tap_template_or_template] tapping at ({tmatch.x}, {tmatch.y})")
            self._do_tap(tmatch.x, tmatch.y)
            result = self._ok(action, f"Tapped primary template '{template}' at ({tmatch.x}, {tmatch.y})")
            result.skip_to = skip_to_idx
            return result

        # ── Try fallbacks in order ───────────────────────────────────────
        for fb in fallbacks:
            fb_path  = self._template_path(fb)
            fb_match = self.vision.find_template(screenshot, fb_path, threshold=threshold)
            fb_conf  = getattr(fb_match, "confidence", 0) if fb_match else 0
            self._log(f"  [tap_template_or_template] fallback '{fb}' conf={fb_conf:.3f} found={bool(fb_match)}")
            if fb_match:
                self._log(f"  [tap_template_or_template] tapping fallback at ({fb_match.x}, {fb_match.y})")
                self._do_tap(fb_match.x, fb_match.y)
                result = self._ok(action,
                    f"Primary '{template}' not found — tapped fallback '{fb}' at ({fb_match.x}, {fb_match.y})")
                result.skip_to = skip_to_idx
                return result

        # ── None found ───────────────────────────────────────────────────
        skip_msg = action.get("log_skip", f"Neither '{template}' nor fallbacks {fallbacks} found — skipping")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if action.get("skip_task_if_not_found", False):
            return ActionResult(
                status=ActionStatus.ABORT_TASK,
                action=action,
                message=skip_msg,
            )
        if not action.get("required", True):
            return ActionResult(
                status=ActionStatus.SKIPPED,
                action=action,
                message=skip_msg,
            )
        return self._fail(action, f"Neither '{template}' nor fallbacks {fallbacks} found")

    def _tap_first_found(self, action: dict) -> ActionResult:
        """
        Try each template in 'templates' list in order; tap the first one found.
        If none are found, retries up to not_found_retries times before giving up.

        Parameters
        ----------
        templates          : list of template filenames to try in order (required)
        threshold          : vision confidence override (optional)
        required           : if False, returns SKIPPED when none found (default False)
        abort_task_if_not_found : if True, gracefully end the whole task when
                                  none are found (overrides 'required')
        not_found_retries  : number of additional attempts if nothing is found (default 0)
        retry_delay        : seconds to wait between retry attempts (default 1.0)
        log_skip           : message to log when none found after all retries
        """
        templates = action.get("templates", [])
        if not templates:
            return self._fail(action, "tap_first_found requires a non-empty 'templates' list")

        threshold         = float(action.get("threshold")) if action.get("threshold") is not None else None
        not_found_retries = int(action.get("not_found_retries", 0))
        retry_delay       = float(action.get("retry_delay", 1.0))

        for attempt in range(not_found_retries + 1):
            screenshot = self.bot.screenshot()
            for tpl in templates:
                path  = self._template_path(tpl)
                match = self.vision.find_template(screenshot, path, threshold=threshold)
                conf  = match.confidence if match is not None else 0
                self._log(f"  [tap_first_found] '{tpl}' conf={conf:.3f} found={bool(match)}")
                if match:
                    self._log(f"  [tap_first_found] tapping at ({match.x}, {match.y})")
                    self.bot.tap(match.x, match.y)
                    return self._ok(action, f"Tapped '{tpl}' at ({match.x}, {match.y})")

            if attempt < not_found_retries:
                self._log(f"  [tap_first_found] nothing found, retrying ({attempt + 1}/{not_found_retries})...")
                time.sleep(retry_delay)

        skip_msg = action.get("log_skip", f"None of {templates} found — skipping")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if action.get("abort_task_if_not_found", False):
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip_msg)
        if not action.get("required", False):
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)
        return self._fail(action, skip_msg)


    def _tap_free_formation(self, action: dict) -> ActionResult:
        """
        Scan formation slots for one with no active timer, then tap it.

        Takes a screenshot, optionally checks a locked template to exclude the last
        slot, then OCRs the timer region below each slot. Taps the first slot whose
        timer area contains no time-like text (e.g. 3h31m, 24s, 1m30s, 2:45).
        Returns ABORT_TASK if every eligible slot is busy or returning.

        Parameters
        ----------
        slots               : list of {"x_pct": float, "y_pct": float} per slot
        locked_template     : template filename — if found on screen, last slot is excluded
        timer_y_offset_pct  : Y% below slot centre where timer text starts (default 3.5)
        timer_height_pct    : height of OCR scan region as % of screen height (default 3.5)
        timer_width_pct     : half-width of OCR region per slot as % of screen (default 6.0)
        log_all_busy        : message logged when all slots are busy
        threshold           : vision confidence override for locked_template (optional)
        """
        import re as _re

        slots = action.get("slots", [])
        if not slots:
            return self._fail(action, "tap_free_formation requires 'slots'")

        locked_template    = action.get("locked_template")
        timer_width        = float(action.get("timer_width_pct", 6.0))
        log_all_busy       = action.get("log_all_busy",
                                        "All formations busy or returning — skipping task")
        threshold          = float(action.get("threshold")) if action.get("threshold") is not None else None

        screenshot = self.bot.screenshot()
        w, h       = screenshot.size

        # ── Determine eligible slots ─────────────────────────────────────
        active_slots = list(slots)
        if locked_template and active_slots:
            path  = self._template_path(locked_template)
            match = self.vision.find_template(screenshot, path, threshold=threshold)
            conf  = match.confidence if match is not None else 0
            self._log(f"  [tap_free_formation] '{locked_template}' conf={conf:.3f} found={bool(match)}")
            if match:
                active_slots = active_slots[:-1]
                self._log(f"  [tap_free_formation] last slot locked — checking {len(active_slots)} slot(s)")

        # Matches timer text including OCR misreads. Three patterns:
        #   1. Word ending in h/m/s: catches "2h56m", "24s", and garbled "Imzs"
        #   2. 3+ consecutive digits: catches colon-timers where OCR drops the colon ("5:38" → "598")
        #   3. Explicit colon format: catches "5:38" when OCR reads it correctly
        # Free formations show only an idle icon — no digits or time-unit text.
        timer_re = _re.compile(r'[A-Za-z0-9]{2,}[hHmMsS](?:\b|$)|\d+[hHmMsS]\d+|\d{3,}|\d+:\d+')

        # ── Scan each slot ───────────────────────────────────────────────
        # Use the space between this slot's Y and the next slot's Y as the OCR
        # region — this avoids hardcoded offsets and always lands on the timer.
        all_y = [float(s.get("y_pct", 50)) for s in slots]  # full list for spacing

        for idx, slot in enumerate(active_slots):
            sx_pct = float(slot.get("x_pct", 50))
            sy_pct = float(slot.get("y_pct", 50))

            # Bottom of scan region: midpoint to next slot, or +6% for last slot
            orig_idx = slots.index(slot)
            if orig_idx + 1 < len(all_y):
                next_y = all_y[orig_idx + 1]
                scan_y2 = sy_pct + (next_y - sy_pct) * 0.85
            else:
                scan_y2 = sy_pct + 6.0

            x1 = int(w * max(sx_pct - timer_width, 0) / 100)
            y1 = int(h * (sy_pct + 1.0) / 100)   # small gap below slot centre
            x2 = int(w * min(sx_pct + timer_width, 100) / 100)
            y2 = int(h * scan_y2 / 100)

            ocr_results = self.vision.read_text(screenshot, region=(x1, y1, x2, y2),
                                                min_confidence=0.3)
            raw       = " ".join(r.text for r in ocr_results).strip()
            has_timer = bool(timer_re.search(raw))
            self._log(f"  [tap_free_formation] slot {idx + 1} OCR ({sy_pct+1.0:.1f}%-{scan_y2:.1f}%): '{raw}' timer={has_timer}")

            if idx in self._used_slot_indices:
                self._log(f"  [tap_free_formation] slot {idx + 1} already used this session — skipping")
                continue

            if not has_timer:
                sx = int(w * sx_pct / 100)
                sy = int(h * sy_pct / 100)
                self._log(f"  [tap_free_formation] slot {idx + 1} is free — tapping ({sx_pct}%, {sy_pct}%)")
                self.bot.tap(sx, sy)
                self._formations_sent += 1
                self._used_slot_indices.add(idx)
                self._log(f"  [tap_free_formation] formations sent this session: {self._formations_sent}")
                return self._ok(action, f"Tapped free formation slot {idx + 1}")

        # ── All slots busy ───────────────────────────────────────────────
        self._log(f"  ⚠ {log_all_busy}")
        return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=log_all_busy)

    def _repeat_if_template(self, action: dict) -> ActionResult:
        """
        Keep tapping a template until it disappears from screen.
        Useful for collecting multiple rewards, dismissing stacked popups,
        or training troops until the queue is full.
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "repeat_if_template requires 'template'")
        path = self._template_path(template)
        max_taps        = int(action.get("max_taps", 20))
        delay           = float(action.get("delay", 0.5))
        not_found_retries = int(action.get("not_found_retries", 2))
        threshold       = float(action.get("threshold")) if action.get("threshold") is not None else None
        taps            = 0
        misses          = 0

        on_each = action.get("on_each", [])

        while taps < max_taps:
            if self._stop_event and self._stop_event.is_set():
                self._log(f"  repeat_if_template: stop requested — exiting loop after {taps} tap(s)")
                break
            screenshot = self.bot.screenshot()
            match = self.vision.find_template(screenshot, path, threshold=threshold)
            if not match:
                misses += 1
                if misses > not_found_retries:
                    self._log(f"  repeat_if_template: '{template}' not found after {not_found_retries} retries — done ({taps} tap(s))")
                    break
                self._log(f"  repeat_if_template: '{template}' not found, retrying ({misses}/{not_found_retries})...")
                time.sleep(delay)
                continue
            misses = 0
            self.bot.tap(match.x, match.y)
            taps += 1
            self._log(f"  repeat_if_template: tap {taps} on '{template}'")
            time.sleep(delay)

            # Run sub-actions after each tap
            for sub in on_each:
                if self._stop_event and self._stop_event.is_set():
                    break
                sub_result = self.execute(sub)
                if (sub_result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                        and self._is_device_disconnect(sub_result.message)):
                    self._log(f"  ⚠ [repeat_if_template]: device disconnect detected mid-iteration "
                              f"— bailing out so the engine can reconnect")
                    return sub_result
                if sub_result.status == ActionStatus.ABORT_TASK:
                    return sub_result

        return self._ok(action, f"Repeated tap '{template}' x{taps}")

    def _long_press_template(self, action: dict) -> ActionResult:
        """
        Find a template and press-and-hold it instead of tapping.

        Useful for buttons the game auto-repeats while held (e.g. alliance
        tech donate), replacing dozens of individual taps with one hold.

        Required:
          template     - template filename

        Optional:
          duration_ms  - how long to hold, in milliseconds (default 3000)
          threshold    - vision confidence override
          required     - if False, returns SKIPPED when not found (default True)
          log_skip     - message logged when the template is not found
        """
        template = action.get("template")
        if not template:
            return self._fail(action, "long_press_template requires 'template'")
        duration_ms = int(action.get("duration_ms", 3000))
        threshold   = float(action.get("threshold")) if action.get("threshold") is not None else None

        screenshot = self.bot.screenshot()
        path  = self._template_path(template)
        match = self.vision.find_template(screenshot, path, threshold=threshold)
        conf  = match.confidence if match is not None else 0
        self._log(f"  [long_press_template] '{template}' conf={conf:.3f} found={bool(match)}")

        if match:
            self._log(f"  [long_press_template] holding ({match.x}, {match.y}) for {duration_ms}ms")
            self.bot.long_press(match.x, match.y, duration_ms)
            return self._ok(action, f"Long-pressed '{template}' for {duration_ms}ms")

        skip_msg = action.get("log_skip", f"'{template}' not found — nothing to long-press")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if not action.get("required", True):
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)
        return self._fail(action, skip_msg)

    def _tap_active_alliance_mine(self, action: dict) -> ActionResult:
        """
        Scans the Alliance Mines panel via OCR for an active mine, identified
        by map coordinates in parentheses next to the mine name — e.g. Alliance
        Food ( 308,499 ). Taps that row to navigate to the building on the map.

        If neither Wood nor Food shows coordinates the mine has not been placed;
        the task is skipped (required=False default) or aborted (required=True).

        Parameters
        ----------
        scan_y_min_pct : top of OCR scan area as % of screen height (default 8)
        scan_y_max_pct : bottom of OCR scan area as % of screen height (default 50)
        required       : abort task when no active mine found (default False)
        """
        import re as _re

        screenshot = self.bot.screenshot()
        w, h = screenshot.size

        y_min = int(h * float(action.get("scan_y_min_pct", 8))  / 100)
        y_max = int(h * float(action.get("scan_y_max_pct", 85)) / 100)
        region = (0, y_min, w, y_max)

        self._log(f"  [tap_active_alliance_mine] scanning region y={y_min}-{y_max} (screen {w}x{h})")
        ocr_results = self.vision.read_text(screenshot, region=region, min_confidence=0.3)

        self._log(f"  [tap_active_alliance_mine] OCR found {len(ocr_results)} result(s):")
        for r in sorted(ocr_results, key=lambda x: x.y):
            self._log(f"    y={r.y:4d}  conf={r.confidence:.2f}  '{r.text}'")

        # Strict: parentheses around a coordinate pair, any separator
        # Loose: bare coordinate pair in case OCR drops the parens
        # Separator can be comma, period, apostrophe, space, or combination (e.g. ",." from OCR noise)
        strict = _re.compile(r'\(\s*\d+[,.\'\s]+\d+\s*\)')
        loose  = _re.compile(r'\b\d{2,4}[,.\'\s]+\d{2,4}\b')

        for pattern in (strict, loose):
            for r in sorted(ocr_results, key=lambda x: x.y):
                if pattern.search(r.text):
                    self._log(f"  [tap_active_alliance_mine] matched '{r.text}' at ({r.x},{r.y})")
                    self.bot.tap(r.x, r.y)
                    return self._ok(action, f"tap_active_alliance_mine: tapped '{r.text}' at ({r.x},{r.y})")

        msg = "tap_active_alliance_mine: no active mine found — building not placed, skipping task"
        self._log(f"  ⏭ {msg}")
        if action.get("required", False):
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
        return ActionResult(status=ActionStatus.SKIPPED, action=action, message=msg)

    def _tap_template_or_ocr_pattern(self, action: dict) -> ActionResult:
        """
        Try a template first. If not found, scan the screen with OCR and tap the
        first text that matches ocr_pattern (a Python regex). Useful when a
        preferred target may be unavailable but any matching text will do —
        e.g. finding a donatable alliance tech item showing "6/10" or "1/10".

        Parameters
        ----------
        template    : template filename to try first (required)
        ocr_pattern : Python regex string to match against OCR text (required)
        required    : if False, returns SKIPPED when neither found (default False)
        log_skip    : message logged when nothing is found
        threshold   : vision confidence override (optional)
        tap_offset_x, tap_offset_y : shift the tap from the template's centre
                      (the preferred-donation badge itself isn't tappable)
        """
        import re as _re

        template    = action.get("template")
        ocr_pattern = action.get("ocr_pattern")
        if not template or not ocr_pattern:
            return self._fail(action, "tap_template_or_ocr_pattern requires 'template' and 'ocr_pattern'")

        threshold  = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()

        # ── Try template first ───────────────────────────────────────────
        path  = self._template_path(template)
        match = self.vision.find_template(screenshot, path, threshold=threshold)
        conf  = match.confidence if match is not None else 0
        self._log(f"  [tap_template_or_ocr_pattern] '{template}' conf={conf:.3f} found={bool(match)}")
        if match:
            x = match.x + int(action.get("tap_offset_x", 0))
            y = match.y + int(action.get("tap_offset_y", 0))
            self.bot.tap(x, y)
            return self._ok(action, f"Tapped preferred template '{template}' at ({x}, {y})")

        # ── Fallback: OCR scan for pattern ───────────────────────────────
        self._log(f"  [tap_template_or_ocr_pattern] template not found — scanning OCR for pattern '{ocr_pattern}'")
        ocr_results = self.vision.read_text(screenshot, min_confidence=0.3)
        pattern = _re.compile(ocr_pattern)
        for r in ocr_results:
            if pattern.search(r.text):
                self._log(f"  [tap_template_or_ocr_pattern] OCR match: '{r.text}' at ({r.x}, {r.y})")
                self.bot.tap(r.x, r.y)
                return self._ok(action, f"Tapped OCR match '{r.text}' at ({r.x}, {r.y})")

        # ── Nothing found ────────────────────────────────────────────────
        skip_msg = action.get("log_skip", f"Neither '{template}' nor any OCR match for '{ocr_pattern}' found")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if not action.get("required", False):
            return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)
        return self._fail(action, skip_msg)

    def _tap_ocr_pattern(self, action: dict) -> ActionResult:
        """
        Scan the screen with OCR and tap the first text matching ocr_pattern (regex).
        Useful for tapping a progress counter like "0/5" when no template exists —
        e.g. the first available research showing a {number}/{number} sequence.

        Parameters
        ----------
        ocr_pattern    : Python regex matched against OCR text (required)
        region         : optional (x1, y1, x2, y2) pixel region to limit OCR
        min_confidence : OCR confidence floor (default 0.3)
        required       : if True, ABORT_TASK when nothing matches; else SKIPPED (default False)
        log_skip       : message logged when nothing matches
        """
        import re as _re

        ocr_pattern = action.get("ocr_pattern")
        if not ocr_pattern:
            return self._fail(action, "tap_ocr_pattern requires 'ocr_pattern'")

        region   = action.get("region", None)
        min_conf = float(action.get("min_confidence", 0.3))
        screenshot = self.bot.screenshot()
        ocr_results = self.vision.read_text(screenshot, region=region, min_confidence=min_conf)
        pattern = _re.compile(ocr_pattern)

        for r in ocr_results:
            if pattern.search(r.text):
                self._log(f"  [tap_ocr_pattern] match '{r.text}' at ({r.x}, {r.y})")
                self.bot.tap(r.x, r.y)
                return self._ok(action, f"tap_ocr_pattern: tapped '{r.text}' at ({r.x}, {r.y})")

        self._save_ocr_miss_debug(screenshot, ocr_pattern, region, min_conf)

        skip_msg = action.get("log_skip", f"tap_ocr_pattern: no OCR match for '{ocr_pattern}'")
        if self.log_callback:
            self.log_callback(f"  ⏭ {skip_msg}")
        if action.get("required", False):
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=skip_msg)
        return ActionResult(status=ActionStatus.SKIPPED, action=action, message=skip_msg)

    def _save_ocr_miss_debug(self, screenshot, ocr_pattern: str, region, requested_min_conf: float):
        """
        Dump the exact screenshot tap_ocr_pattern just scanned (plus every text
        detection down to a much lower confidence floor) whenever it finds no
        match — so a live miss can be inspected afterward instead of only ever
        being reproducible from a screen recording, which is a different
        capture path than bot.screenshot() and isn't proof of what OCR actually
        saw. Keeps only the most recent 20 dumps.
        """
        import json as _json
        from datetime import datetime as _dt
        from pathlib import Path as _Path

        try:
            logs_dir = _Path("logs")
            logs_dir.mkdir(exist_ok=True)
            ts = _dt.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            img_path = logs_dir / f"ocr_miss_{ts}.png"
            screenshot.save(img_path)

            all_results = self.vision.read_text(screenshot, region=region, min_confidence=0.05)
            dump = {
                "ocr_pattern": ocr_pattern,
                "requested_min_confidence": requested_min_conf,
                "screenshot": str(img_path),
                "detections": [
                    {"text": r.text, "confidence": round(r.confidence, 3), "x": r.x, "y": r.y}
                    for r in all_results
                ],
            }
            json_path = logs_dir / f"ocr_miss_{ts}.json"
            json_path.write_text(_json.dumps(dump, indent=2), encoding="utf-8")
            if self.log_callback:
                self.log_callback(f"  [tap_ocr_pattern] no match — saved {img_path} + {json_path} for diagnosis")

            old = sorted(logs_dir.glob("ocr_miss_*.png"))
            for stale in old[:-20]:
                stale.unlink(missing_ok=True)
                stale.with_suffix(".json").unlink(missing_ok=True)
        except Exception as e:
            if self.log_callback:
                self.log_callback(f"  ⚠ tap_ocr_pattern: failed to save miss debug — {e}")

    def _verify_setting_template(self, action: dict) -> ActionResult:
        """
        Verify the on-screen boomer level matches the farm's rally.boomer_level setting.

        Required action fields:
            setting          - dot-path into farm_settings, e.g. "rally.boomer_level"
            template_pattern - template filename with {value} placeholder,
                               e.g. "btn_lvl_{value}_boomer.png"

        Optional:
            required         - if True (default False), FAIL when level doesn't match
            threshold        - vision confidence override

        Example JSON step:
            {
                "action": "verify_setting_template",
                "setting": "rally.boomer_level",
                "template_pattern": "btn_lvl_{value}_boomer.png",
                "required": false
            }
        """
        setting_path = action.get("setting")
        template_pattern = action.get("template_pattern")
        required = action.get("required", False)

        if not setting_path or not template_pattern:
            return self._fail(action, "verify_setting_template requires 'setting' and 'template_pattern'")

        # Resolve value from farm_settings using dot-notation (e.g. "rally.boomer_level")
        value = self.farm_settings
        for key in setting_path.split("."):
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(key)

        if value is None:
            self._log(f"  [verify_setting_template] setting '{setting_path}' not found in farm_settings — skipping")
            return self._ok(action, f"Skipped: setting '{setting_path}' not configured")

        template_name = template_pattern.replace("{value}", str(value))
        path = self._template_path(template_name)

        threshold = float(action.get("threshold")) if action.get("threshold") is not None else None
        screenshot = self.bot.screenshot()
        match = self.vision.find_template(screenshot, path, threshold=threshold)

        conf = match.confidence if match is not None else 0.0
        self._log(f"  [verify_setting_template] '{template_name}' conf={conf:.3f} found={bool(match)}")

        if match:
            return self._ok(action, f"Verified level {value} on screen (conf={conf:.2f})")

        msg = f"Level {value} template '{template_name}' not found on screen"
        if required:
            return self._fail(action, msg)
        # Not required — log and continue (bot will proceed with whatever level is shown)
        self._log(f"  [verify_setting_template] WARNING: {msg} — continuing anyway")
        return self._ok(action, f"Level mismatch noted but not required: {msg}")

    def _adjust_boomer_level(self, action: dict) -> ActionResult:
        """
        Detect the boomer level currently shown on screen and tap + or - until
        it matches the rally.boomer_level farm setting.

        Action fields:
            setting          - dot-path to target level, e.g. "rally.boomer_level"
            template_pattern - e.g. "btn_lvl_{value}_boomer.png"
            plus_template    - template to tap when level is too low,  e.g. "btn_plus_boomer.png"
            minus_template   - template to tap when level is too high, e.g. "btn_subtract_boomer_lvl.png"

        Optional:
            min_level    - lowest level to scan for (default 1)
            max_level    - highest level to scan for (default 10)
            max_attempts - safety cap on total taps (default 20)
            tap_delay    - seconds to wait between taps (default 1.0)
            threshold    - vision confidence override
            force        - re-run the adjust loop even if this level was
                           already set previously (default False)

        The game keeps the level slider where it was last set, so once the
        target is reached the result is recorded in logs/boomer_level_state.json
        (per farm port + setting path) and later runs skip the adjust loop
        entirely. Changing the setting value re-triggers adjustment; delete the
        state file or pass "force": true to re-adjust manually.

        Example JSON:
            {
                "action": "adjust_boomer_level",
                "setting": "rally.boomer_level",
                "template_pattern": "btn_lvl_{value}_boomer.png",
                "plus_template": "btn_plus_boomer.png",
                "minus_template": "btn_subtract_boomer_lvl.png"
            }
        """
        setting_path    = action.get("setting", "rally.boomer_level")
        template_pattern = action.get("template_pattern", "btn_lvl_{value}_boomer.png")
        plus_tpl        = action.get("plus_template",  "btn_plus_boomer.png")
        minus_tpl       = action.get("minus_template", "btn_subtract_boomer_lvl.png")
        min_level       = int(action.get("min_level",    1))
        max_level       = int(action.get("max_level",   10))
        max_attempts    = int(action.get("max_attempts", 20))
        tap_delay       = float(action.get("tap_delay",  1.0))
        threshold       = float(action.get("threshold")) if action.get("threshold") is not None else None

        # ── Resolve target level from farm settings ───────────────────
        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is None:
            self._log(f"  [adjust_boomer_level] setting '{setting_path}' not found — skipping")
            return self._ok(action, f"Skipped: '{setting_path}' not configured")
        target = int(value)
        self._log(f"  [adjust_boomer_level] target level = {target}")

        # ── Persistent skip: the slider keeps its value between rallies ──
        # Re-detecting every run only gives template misreads a chance to tap
        # a correct level away, so once set successfully we remember it.
        import json as _json
        from pathlib import Path as _Path
        state_path = _Path("logs/boomer_level_state.json")
        farm_key   = str(getattr(self.bot, "port", "default"))

        if not action.get("force", False):
            try:
                state = _json.loads(state_path.read_text(encoding="utf-8"))
                if state.get(farm_key, {}).get(setting_path) == target:
                    msg = f"Boomer level already set to {target} on a previous run — skipping adjustment"
                    self._log(f"  [adjust_boomer_level] {msg}")
                    return self._ok(action, msg)
            except Exception:
                pass

        def remember_level_set():
            try:
                state = {}
                if state_path.exists():
                    try:
                        state = _json.loads(state_path.read_text(encoding="utf-8"))
                    except Exception:
                        state = {}
                state_path.parent.mkdir(exist_ok=True)
                state.setdefault(farm_key, {})[setting_path] = target
                state_path.write_text(_json.dumps(state, indent=2), encoding="utf-8")
                self._log(f"  [adjust_boomer_level] remembered level {target} for farm {farm_key}")
            except Exception:
                pass

        def detect_current_level(screenshot) -> int | None:
            """Locate the level display via the best-matching level template, then
            OCR that spot to read the real digit. Template matching alone confuses
            similar digits (e.g. 6 vs 8), so the template is used only to LOCATE the
            number; OCR reads its actual value. Falls back to the template's level
            if OCR fails or reads out of range."""
            best_level, best_conf, best_match = None, 0.0, None
            for lvl in range(min_level, max_level + 1):
                tpl_name = template_pattern.replace("{value}", str(lvl))
                path = self._template_path(tpl_name)
                match = self.vision.find_template(screenshot, path, threshold=threshold)
                if match and match.confidence > best_conf:
                    best_level, best_conf, best_match = lvl, match.confidence, match
            if best_match is None:
                return None
            # Verify the digit with OCR on the matched region (fixes 6/8-type misreads)
            try:
                region = getattr(best_match, "region", None)
                if region:
                    rx1, ry1, rx2, ry2 = region
                    px = max(6, int((rx2 - rx1) * 0.35))
                    py = max(6, int((ry2 - ry1) * 0.35))
                    ocr_region = (rx1 - px, ry1 - py, rx2 + px, ry2 + py)
                else:
                    ocr_region = (best_match.x - 40, best_match.y - 22,
                                  best_match.x + 40, best_match.y + 22)
                ocr_level = self.vision.read_number(screenshot, region=ocr_region)
            except Exception:
                ocr_level = None
            if ocr_level is not None and min_level <= ocr_level <= max_level:
                if ocr_level != best_level:
                    self._log(f"  [adjust_boomer_level] template read {best_level} "
                              f"but OCR read {ocr_level} — trusting OCR")
                return ocr_level
            return best_level

        def tap_tpl(tpl_name: str) -> bool:
            """Take a fresh screenshot, find tpl_name, and tap it. Returns True on success."""
            path = self._template_path(tpl_name)
            shot = self.bot.screenshot()
            match = self.vision.find_template(shot, path, threshold=threshold)
            if match:
                self.bot.tap(match.x, match.y)
                return True
            self._log(f"  [adjust_boomer_level] WARNING: '{tpl_name}' not found on screen")
            return False

        # ── Adjust loop ───────────────────────────────────────────────
        recent_levels: list[int] = []  # rolling window for oscillation detection
        consecutive_misses = 0
        abort_after_misses = int(action.get("abort_after_misses", 3))

        for attempt in range(1, max_attempts + 1):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "adjust_boomer_level: stop requested")
            screenshot = self.bot.screenshot()
            current = detect_current_level(screenshot)

            if current is None:
                consecutive_misses += 1
                self._log(f"  [adjust_boomer_level] attempt {attempt}: no level template matched ({consecutive_misses}/{abort_after_misses})")
                if consecutive_misses >= abort_after_misses:
                    msg = f"adjust_boomer_level: no level template matched {abort_after_misses} times in a row — wrong screen, aborting task"
                    self._log(f"  ⏭ {msg}")
                    return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)
                if self._interruptible_sleep(tap_delay):
                    return self._ok(action, "adjust_boomer_level: stop requested")
                continue
            consecutive_misses = 0

            self._log(f"  [adjust_boomer_level] attempt {attempt}: current={current} target={target}")

            if current == target:
                remember_level_set()
                return self._ok(action, f"Boomer level set to {target}")

            # ── Oscillation detection ─────────────────────────────────
            # If we keep bouncing between two values that straddle the target,
            # the template for the target level is being misread. Accept it.
            recent_levels.append(current)
            if len(recent_levels) > 4:
                recent_levels.pop(0)
            if len(recent_levels) >= 4:
                unique = set(recent_levels)
                if len(unique) == 2:
                    lo, hi = min(unique), max(unique)
                    if lo < target < hi:
                        self._log(
                            f"  [adjust_boomer_level] oscillation detected between {lo} and {hi} "
                            f"— target {target} is between them, likely a template misread. Accepting."
                        )
                        remember_level_set()
                        return self._ok(action, f"Boomer level set to {target} (oscillation resolved)")

            if current < target:
                self._log(f"  [adjust_boomer_level] tapping + ({plus_tpl})")
                tap_tpl(plus_tpl)
            else:
                self._log(f"  [adjust_boomer_level] tapping - ({minus_tpl})")
                tap_tpl(minus_tpl)

            if self._interruptible_sleep(tap_delay):
                return self._ok(action, "adjust_boomer_level: stop requested")

        return self._fail(action, f"adjust_boomer_level: could not reach level {target} after {max_attempts} attempts")

    def _adjust_boomer_level_ocr(self, action: dict) -> ActionResult:
        """
        Use OCR to read the current boomer level shown on screen, calculate the delta
        to the target level, then tap + or - exactly that many times.

        Action fields:
            setting       - dot-path to target level, e.g. "rally.boomer_level"
            ocr_region    - dict with x_pct, y_pct, w_pct, h_pct (percentage of screen)
            plus_template - template to tap when level too low,  e.g. "btn_plus_boomer.png"
            minus_template- template to tap when level too high, e.g. "btn_subtract_boomer_lvl.png"

        Optional:
            max_taps      - safety cap on total taps (default 100)
            tap_delay     - seconds to wait between taps (default 0.4)
            threshold     - vision confidence override for +/- button detection
        """
        setting_path = action.get("setting", "rally.boomer_level")
        ocr_region   = action.get("ocr_region", {})
        plus_tpl     = action.get("plus_template",  "btn_plus_boomer.png")
        minus_tpl    = action.get("minus_template", "btn_subtract_boomer_lvl.png")
        max_taps     = int(action.get("max_taps",   100))
        tap_delay    = float(action.get("tap_delay", 0.4))
        threshold    = float(action.get("threshold")) if action.get("threshold") is not None else None

        # ── Resolve target level from farm settings ────────────────────
        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is None:
            self._log(f"  [adjust_boomer_level_ocr] setting '{setting_path}' not found — skipping")
            return self._ok(action, f"Skipped: '{setting_path}' not configured")
        target = int(value)
        self._log(f"  [adjust_boomer_level_ocr] target level = {target}")

        # ── OCR current level ──────────────────────────────────────────
        screenshot = self.bot.screenshot()
        if screenshot is None:
            return self._fail(action, "adjust_boomer_level_ocr: failed to take screenshot")

        sw, sh = screenshot.size
        x_pct = ocr_region.get("x_pct", 35.0)
        y_pct = ocr_region.get("y_pct", 38.0)
        w_pct = ocr_region.get("w_pct", 30.0)
        h_pct = ocr_region.get("h_pct", 8.0)
        x1 = int(sw * x_pct / 100)
        y1 = int(sh * y_pct / 100)
        x2 = int(sw * (x_pct + w_pct) / 100)
        y2 = int(sh * (y_pct + h_pct) / 100)

        current = self.vision.read_number(screenshot, region=(x1, y1, x2, y2))
        if current is None:
            return self._fail(action, f"adjust_boomer_level_ocr: OCR could not read a number in region ({x1},{y1},{x2},{y2})")
        self._log(f"  [adjust_boomer_level_ocr] OCR current level={current}, target={target}")

        if current == target:
            return self._ok(action, f"Boomer level already at {target}")

        delta = target - current
        tpl   = plus_tpl if delta > 0 else minus_tpl
        taps  = min(abs(delta), max_taps)
        self._log(f"  [adjust_boomer_level_ocr] delta={delta:+d} — tapping '{tpl}' x{taps}")

        # Locate the button once, then tap its coordinates repeatedly
        btn_path  = self._template_path(tpl)
        btn_shot  = self.bot.screenshot()
        btn_match = self.vision.find_template(btn_shot, btn_path, threshold=threshold)
        if not btn_match:
            return self._fail(action, f"adjust_boomer_level_ocr: '{tpl}' not found on screen")

        for _ in range(taps):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "adjust_boomer_level_ocr: stop requested")
            self.bot.tap(btn_match.x, btn_match.y)
            if self._interruptible_sleep(tap_delay):
                return self._ok(action, "adjust_boomer_level_ocr: stop requested")

        self._log(f"  [adjust_boomer_level_ocr] done — tapped {taps} times, level should now be {target}")
        return self._ok(action, f"Boomer level adjusted from {current} to {target}")

    def _adjust_boomer_level_from_one(self, action: dict) -> ActionResult:
        """
        Reset boomer level to 1 by tapping minus until btn_lvl_1_boomer.png is confirmed,
        then tap plus (target - 1) times to reach the target level.

        Action fields:
            setting          - dot-path to target level, e.g. "rally.boomer_level"
            level_1_template - template that confirms level 1 is selected (default: btn_lvl_1_boomer.png)
            plus_template    - tap to increase level (default: btn_plus_boomer.png)
            minus_template   - tap to decrease level (default: btn_subtract_boomer_lvl.png)

        Optional:
            max_minus_taps - safety cap on minus taps while resetting to 1 (default 50)
            tap_delay      - seconds between taps (default 0.4)
            threshold      - vision confidence override
        """
        setting_path   = action.get("setting", "rally.boomer_level")
        lvl1_tpl       = action.get("level_1_template", "btn_lvl_1_boomer.png")
        plus_tpl       = action.get("plus_template",    "btn_plus_boomer.png")
        minus_tpl      = action.get("minus_template",   "btn_subtract_boomer_lvl.png")
        max_minus_taps = int(action.get("max_minus_taps", 50))
        tap_delay      = float(action.get("tap_delay",  0.4))
        threshold      = float(action.get("threshold")) if action.get("threshold") is not None else None

        # ── Resolve target level ───────────────────────────────────────
        value = self.farm_settings
        for key in setting_path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is None:
            self._log(f"  [adjust_boomer_level_from_one] setting '{setting_path}' not found — skipping")
            return self._ok(action, f"Skipped: '{setting_path}' not configured")
        target = int(value)
        self._log(f"  [adjust_boomer_level_from_one] target level = {target}")

        minus_path = self._template_path(minus_tpl)
        plus_path  = self._template_path(plus_tpl)
        true_lvl1_path = self._template_path(action.get("true_level_1_template", "btn_true_lvl_1.png"))

        # ── Step 1: confirm level 1 using the combined template ───────────────
        # btn_true_lvl_1.png shows both the "1" level display and the grayed-out
        # minus button together — a single unambiguous indicator of being at floor.
        self._log(f"  [adjust_boomer_level_from_one] step 1 — checking for level 1")
        missed_button = 0
        actual_taps   = 0
        at_level_one  = False

        for i in range(max_minus_taps + 1):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "adjust_boomer_level_from_one: stop requested")

            shot       = self.bot.screenshot()
            lvl1_match = self.vision.find_template(shot, true_lvl1_path, threshold=threshold)
            self._log(f"  [adjust_boomer_level_from_one] check — true_lvl1={'none' if not lvl1_match else f'{lvl1_match.confidence:.3f}'}")

            if lvl1_match:
                self._log(f"  [adjust_boomer_level_from_one] ✓ level 1 confirmed after {actual_taps} minus tap(s) (conf={lvl1_match.confidence:.3f})")
                at_level_one = True
                break

            if i == max_minus_taps:
                break  # exhausted — fail below

            # Not confirmed yet — tap minus
            match = self.vision.find_template(shot, minus_path, threshold=threshold)
            if match:
                self.bot.tap(match.x, match.y)
                actual_taps  += 1
                missed_button = 0
            else:
                missed_button += 1
                self._log(f"  [adjust_boomer_level_from_one] WARNING: '{minus_tpl}' not found (attempt {missed_button})")
                if missed_button >= 3:
                    return self._fail(action, f"adjust_boomer_level_from_one: '{minus_tpl}' not visible — search panel may not be open")

            if self._interruptible_sleep(tap_delay):
                return self._ok(action, "adjust_boomer_level_from_one: stop requested")

        if not at_level_one:
            return self._fail(action, f"adjust_boomer_level_from_one: level 1 not confirmed after {actual_taps} minus taps")

        if target == 1:
            return self._ok(action, "Boomer level set to 1")

        # ── Step 2: tap plus (target - 2) times ───────────────────────
        # Template matches at level 2 (one step before true floor), so subtract 2 instead of 1
        plus_taps = target - 2
        self._log(f"  [adjust_boomer_level_from_one] step 2 — tapping + {plus_taps} time(s) to reach level {target}")
        shot       = self.bot.screenshot()
        plus_match = self.vision.find_template(shot, plus_path, threshold=threshold)
        if not plus_match:
            return self._fail(action, f"adjust_boomer_level_from_one: '{plus_tpl}' not found on screen")

        for _ in range(plus_taps):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "adjust_boomer_level_from_one: stop requested")
            self.bot.tap(plus_match.x, plus_match.y)
            if self._interruptible_sleep(tap_delay):
                return self._ok(action, "adjust_boomer_level_from_one: stop requested")

        return self._ok(action, f"Boomer level set to {target}")

    def _adjust_resource_level(self, action: dict) -> ActionResult:
        """
        Detect the resource site level shown on the search panel using the same
        btn_lvl_{value}_boomer.png templates as the boomer level adjuster, then
        tap + or - until it matches gathering.resource_site_level from farm settings.

        Action fields (all optional):
            template_pattern - filename with {value} placeholder (default btn_lvl_{value}_boomer.png)
            plus_template    - tap to increase level             (default btn_plus_boomer.png)
            minus_template   - tap to decrease level             (default btn_subtract_boomer_lvl.png)
            min_level        - lowest level to scan for          (default 1)
            max_level        - highest level to scan for         (default 10)
            max_attempts     - safety limit on taps              (default 20)
            tap_delay        - seconds between taps              (default 0.6)
        """
        target = int(self.farm_settings.get("gathering", {}).get("resource_site_level", 0))
        if target <= 0:
            self._log("  [adjust_resource_level] resource_site_level not set — skipping")
            return self._ok(action, "Skipped: resource_site_level not configured")

        template_pattern = action.get("template_pattern", "btn_lvl_{value}_boomer.png")
        plus_tpl         = action.get("plus_template",    "btn_plus_boomer.png")
        minus_tpl        = action.get("minus_template",   "btn_subtract_boomer_lvl.png")
        min_level        = int(action.get("min_level",    1))
        max_level        = int(action.get("max_level",    10))
        max_attempts     = int(action.get("max_attempts", 20))
        tap_delay        = float(action.get("tap_delay",  0.6))
        # Restrict search to the bottom panel so the game world above can't cause false positives
        panel_y_pct      = float(action.get("panel_y_pct", 60))

        self._log(f"  [adjust_resource_level] target level = {target}")

        def detect_current_level(screenshot) -> int | None:
            w, h = screenshot.size
            region = (0, int(h * panel_y_pct / 100), w, h)
            best_level, best_conf = None, 0.0
            for lvl in range(min_level, max_level + 1):
                tpl_name = template_pattern.replace("{value}", str(lvl))
                path  = self._template_path(tpl_name)
                match = self.vision.find_template(screenshot, path, region=region)
                conf  = match.confidence if match is not None else 0
                if conf > best_conf:
                    best_conf, best_level = conf, lvl
            if best_level is not None:
                self._log(f"  [adjust_resource_level] detected level {best_level} (conf={best_conf:.3f})")
            return best_level

        def tap_tpl(tpl_name: str) -> bool:
            screenshot = self.bot.screenshot()
            path  = self._template_path(tpl_name)
            match = self.vision.find_template(screenshot, path)
            if match:
                self.bot.tap(match.x, match.y)
                return True
            self._log(f"  [adjust_resource_level] WARNING: '{tpl_name}' not found on screen")
            return False

        for attempt in range(1, max_attempts + 1):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "adjust_resource_level: stop requested")
            screenshot = self.bot.screenshot()
            current = detect_current_level(screenshot)

            if current is None:
                self._log(f"  [adjust_resource_level] attempt {attempt}: no level template matched — retrying")
                if self._interruptible_sleep(tap_delay):
                    return self._ok(action, "adjust_resource_level: stop requested")
                continue

            self._log(f"  [adjust_resource_level] attempt {attempt}: current={current} target={target}")

            if current == target:
                return self._ok(action, f"Resource level set to {target}")

            if current < target:
                self._log(f"  [adjust_resource_level] tapping + ({plus_tpl})")
                tap_tpl(plus_tpl)
            else:
                self._log(f"  [adjust_resource_level] tapping - ({minus_tpl})")
                tap_tpl(minus_tpl)

            if self._interruptible_sleep(tap_delay):
                return self._ok(action, "adjust_resource_level: stop requested")

        return self._fail(action, f"adjust_resource_level: could not reach level {target} after {max_attempts} attempts")

    def _search_resource_level(self, action: dict) -> ActionResult:
        """
        Set the resource search panel to a level, execute the search, tap the result zone,
        and check for the gather button.  If no gather button appears, reopen the search
        panel, re-select the resource type, step up one level, and retry until max_level.

        Action fields:
            resource_template    - resource type tab to (re-)select, e.g. btn_gather_food.png
            search_lens_template - icon that opens the search panel   (default btn_search_lens_icon.png)
            search_lens_x_pct    - fallback X% if lens template not found (default 5.2)
            search_lens_y_pct    - fallback Y% if lens template not found (default 80.7)
            scroll_x_pct         - X% anchor for scroll when finding resource tab (default 70.6)
            scroll_y_pct         - Y% anchor for scroll when finding resource tab (default 67.4)
            template_pattern     - level template with {value} placeholder  (default btn_resource_lvl_{value}.png)
            plus_template        - tap to increment level                    (default btn_plus_boomer.png)
            minus_template       - tap to decrement level                    (default btn_subtract_boomer_lvl.png)
            search_template      - search/confirm button                     (default btn_search.png)
            gather_template      - gather CTA confirming a resource was found (default btn_gather.png)
            resource_x_pct       - X% to tap on the map after searching     (default 49.1)
            resource_y_pct       - Y% to tap on the map after searching     (default 49.4)
            min_level            - lowest level to attempt                   (default 1)
            max_level            - highest level to attempt                  (default 6)
            panel_y_pct          - top of level-detection region             (default 60)
            tap_delay            - seconds between +/- taps                  (default 0.6)
            max_attempts         - safety cap on level-adjustment taps       (default 20)
        """
        target        = int(self.farm_settings.get("gathering", {}).get("resource_site_level", 1))
        resource_tpl  = action.get("resource_template")
        lens_tpl      = action.get("search_lens_template", "btn_search_lens_icon.png")
        lens_x        = float(action.get("search_lens_x_pct", 5.2))
        lens_y        = float(action.get("search_lens_y_pct", 80.7))
        scroll_x      = float(action.get("scroll_x_pct", 70.6))
        scroll_y      = float(action.get("scroll_y_pct", 67.4))
        tpl_pattern   = action.get("template_pattern", "btn_resource_lvl_{value}.png")
        plus_tpl      = action.get("plus_template",    "btn_plus_boomer.png")
        minus_tpl     = action.get("minus_template",   "btn_subtract_boomer_lvl.png")
        search_tpl    = action.get("search_template",  "btn_search.png")
        gather_tpl    = action.get("gather_template",  "btn_gather.png")
        res_x         = float(action.get("resource_x_pct", 49.1))
        res_y         = float(action.get("resource_y_pct", 49.4))
        min_level     = int(action.get("min_level",    1))
        max_level     = int(action.get("max_level",    6))
        panel_y_pct   = float(action.get("panel_y_pct", 60))
        tap_delay     = float(action.get("tap_delay",  0.6))
        max_attempts  = int(action.get("max_attempts", 20))

        start_level = max(min_level, min(target, max_level))

        def detect_level(screenshot) -> int | None:
            w, h = screenshot.size
            region = (0, int(h * panel_y_pct / 100), w, h)
            best_level, best_conf = None, 0.0
            for lvl in range(min_level, max_level + 1):
                tpl_name = tpl_pattern.replace("{value}", str(lvl))
                match = self.vision.find_template(screenshot, self._template_path(tpl_name), region=region)
                conf = match.confidence if match is not None else 0
                if conf > best_conf:
                    best_conf, best_level = conf, lvl
            if best_level is not None:
                self._log(f"  [search_resource_level] detected level {best_level} (conf={best_conf:.3f})")
            return best_level

        def set_level(target_lvl: int) -> bool:
            for attempt in range(1, max_attempts + 1):
                if self._stop_event and self._stop_event.is_set():
                    return False
                current = detect_level(self.bot.screenshot())
                if current is None:
                    self._log(f"  [search_resource_level] set_level attempt {attempt}: no match — retrying")
                    if self._interruptible_sleep(tap_delay):
                        return False
                    continue
                self._log(f"  [search_resource_level] set_level attempt {attempt}: current={current} target={target_lvl}")
                if current == target_lvl:
                    return True
                btn = plus_tpl if current < target_lvl else minus_tpl
                match = self.vision.find_template(self.bot.screenshot(), self._template_path(btn))
                if match:
                    self.bot.tap(match.x, match.y)
                else:
                    self._log(f"  [search_resource_level] '{btn}' not found")
                if self._interruptible_sleep(tap_delay):
                    return False
            return False

        def reopen_search_panel():
            """Re-open the search panel and re-select the resource type tab."""
            shot = self.bot.screenshot()
            lens_match = self.vision.find_template(shot, self._template_path(lens_tpl))
            if lens_match:
                self.bot.tap(lens_match.x, lens_match.y)
            else:
                w, h = shot.size
                self._log(f"  [search_resource_level] lens template not found — tapping fallback zone")
                self.bot.tap(int(w * lens_x / 100), int(h * lens_y / 100))
            if self._interruptible_sleep(2.0):
                return

            if not resource_tpl:
                return
            shot = self.bot.screenshot()
            res_match = self.vision.find_template(shot, self._template_path(resource_tpl))
            if res_match:
                self._log(f"  [search_resource_level] re-selected '{resource_tpl}'")
                self.bot.tap(res_match.x, res_match.y)
            else:
                # Try scrolling once to reveal the tab
                w, h = shot.size
                self.bot.swipe(
                    int(w * scroll_x / 100), int(h * scroll_y / 100),
                    int(w * (scroll_x - 30) / 100), int(h * scroll_y / 100),
                    300,
                )
                if self._interruptible_sleep(1.0):
                    return
                shot = self.bot.screenshot()
                res_match = self.vision.find_template(shot, self._template_path(resource_tpl))
                if res_match:
                    self._log(f"  [search_resource_level] re-selected '{resource_tpl}' after scroll")
                    self.bot.tap(res_match.x, res_match.y)
                else:
                    self._log(f"  [search_resource_level] WARNING: could not re-select '{resource_tpl}'")
            self._interruptible_sleep(2.0)

        for lvl in range(start_level, max_level + 1):
            if self._stop_event and self._stop_event.is_set():
                return self._ok(action, "search_resource_level: stop requested")
            self._log(f"  [search_resource_level] trying level {lvl}")

            if not set_level(lvl):
                if self._stop_event and self._stop_event.is_set():
                    return self._ok(action, "search_resource_level: stop requested")
                self._log(f"  [search_resource_level] could not set level {lvl} — skipping")
                if lvl < max_level:
                    reopen_search_panel()
                continue

            # Execute search
            match = self.vision.find_template(self.bot.screenshot(), self._template_path(search_tpl))
            if not match:
                self._log(f"  [search_resource_level] '{search_tpl}' not found — cannot search")
                if lvl < max_level:
                    reopen_search_panel()
                continue
            self.bot.tap(match.x, match.y)
            if self._interruptible_sleep(2.0):
                return self._ok(action, "search_resource_level: stop requested")

            # Tap result zone
            shot = self.bot.screenshot()
            w, h = shot.size
            self._log(f"  [search_resource_level] tapping resource zone ({res_x}%, {res_y}%)")
            self.bot.tap(int(w * res_x / 100), int(h * res_y / 100))
            if self._interruptible_sleep(2.0):
                return self._ok(action, "search_resource_level: stop requested")

            # Check for gather button
            match = self.vision.find_template(self.bot.screenshot(), self._template_path(gather_tpl))
            if match:
                self._log(f"  [search_resource_level] gather button found at level {lvl} — tapping")
                self.bot.tap(match.x, match.y)
                return self._ok(action, f"Resource found and gather tapped at level {lvl}")

            self._log(f"  [search_resource_level] no resource at level {lvl} — reopening search for level {lvl + 1}")
            if lvl < max_level:
                reopen_search_panel()

        return ActionResult(
            status=ActionStatus.ABORT_TASK, action=action,
            message=f"No resource found at levels {start_level}–{max_level}",
        )

    def _rally_count_check(self, action: dict) -> ActionResult:
        """
        Check the daily rally counter for this farm — does NOT increment.

        Reads logs/rally_counts.json keyed by "<port>_<YYYY-MM-DD>", or
        "<port>_<YYYY-MM-DD>_<counter_key>" when 'counter_key' is set — use a
        distinct counter_key (e.g. "fp_mod_vehicle") to give an event its own
        dedicated daily rally budget instead of sharing the regular daily-task
        rally pool, so unrelated rallying earlier in the day can't starve it.
        If the count has reached rally.max_rallies_per_day (or the inline
        'max_rallies' override) → ABORT_TASK. Otherwise returns SUCCESS so the
        task continues.

        The counter is only incremented by rally_count_record, which should
        be placed after a march is actually confirmed (btn_march_on_boomer tapped)
        — pass the same 'counter_key' there so check/record agree on the bucket.

        farm_settings must contain {"rally": {"max_rallies_per_day": N}}.
        """
        import json as _json
        from pathlib import Path
        from datetime import date

        rally_cfg    = self.farm_settings.get("rally", {})
        farm_max     = int(rally_cfg.get(action.get("max_setting", "max_rallies_per_day"),
                                         action.get("default_max", 999)))
        # Inline override takes priority — used by event tasks that need a higher limit
        max_rallies  = int(action["max_rallies"]) if "max_rallies" in action else farm_max

        port        = getattr(self.bot, "port", 0)
        today       = self._current_server_date() or str(date.today())
        counter_key = action.get("counter_key")
        key         = f"{port}_{today}_{counter_key}" if counter_key else f"{port}_{today}"

        counts_path = Path("logs/rally_counts.json")
        counts: dict = {}
        if counts_path.exists():
            try:
                with open(counts_path, encoding="utf-8") as f:
                    counts = _json.load(f)
            except Exception:
                counts = {}

        current = counts.get(key, 0)
        label = f" [{counter_key}]" if counter_key else ""

        if current >= max_rallies:
            msg = f"Rally limit reached ({current}/{max_rallies}) for today{label} — skipping"
            self._log(f"  ⏭ {msg}")
            self.rally_limit_hit = True
            return ActionResult(status=ActionStatus.ABORT_TASK, action=action, message=msg)

        msg = f"Rally count {current}/{max_rallies}{label} — proceeding"
        self._log(f"  ✓ {msg}")
        return self._ok(action, msg)

    def _rally_count_record(self, action: dict) -> ActionResult:
        """
        Increment the daily rally counter for this farm.

        Call this only after a march has been successfully sent (i.e. after
        btn_march_on_boomer is confirmed tapped). Reads/writes
        logs/rally_counts.json keyed by "<port>_<YYYY-MM-DD>", or
        "<port>_<YYYY-MM-DD>_<counter_key>" when 'counter_key' is set — must
        match whatever rally_count_check used so they share the same bucket.
        """
        import json as _json
        from pathlib import Path
        from datetime import date

        rally_cfg   = self.farm_settings.get("rally", {})
        farm_max    = int(rally_cfg.get(action.get("max_setting", "max_rallies_per_day"),
                                        action.get("default_max", 999)))
        max_rallies = int(action["max_rallies"]) if "max_rallies" in action else farm_max

        port        = getattr(self.bot, "port", 0)
        today       = self._current_server_date() or str(date.today())
        counter_key = action.get("counter_key")
        key         = f"{port}_{today}_{counter_key}" if counter_key else f"{port}_{today}"

        counts_path = Path("logs/rally_counts.json")
        counts: dict = {}
        if counts_path.exists():
            try:
                with open(counts_path, encoding="utf-8") as f:
                    counts = _json.load(f)
            except Exception:
                counts = {}

        counts[key] = counts.get(key, 0) + 1
        Path("logs").mkdir(exist_ok=True)
        with open(counts_path, "w") as f:
            _json.dump(counts, f, indent=2)

        label = f" [{counter_key}]" if counter_key else ""
        self.rally_recorded = True
        msg = f"Rally recorded: {counts[key]}/{max_rallies}{label} sent today"
        self._log(f"  ✓ {msg}")
        return self._ok(action, msg)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _template_path(self, template: str) -> str:
        """Resolve template filename to full path."""
        if "\\" in template or "/" in template:
            return template  # already a full path
        return f"{self.template_dir}/{template}"

    def _ok(self, action: dict, message: str) -> ActionResult:
        return ActionResult(status=ActionStatus.SUCCESS, action=action, message=message)

    def _fail(self, action: dict, message: str) -> ActionResult:
        return ActionResult(status=ActionStatus.FAILED, action=action, message=message)

    def _log(self, message: str):
        try:
            self.logger.info(message)
        except Exception:
            # Swallow encoding errors from Windows console handler — GUI still gets the message
            pass
        if self.log_callback:
            self.log_callback(message)

    def _params_str(self, action: dict) -> str:
        """Format action params for logging (exclude the 'action' key)."""
        params = {k: v for k, v in action.items() if k != "action"}
        return str(params) if params else ""
