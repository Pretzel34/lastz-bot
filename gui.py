"""
gui.py
======
Last Z Bot — Command Interface
Redesigned with:
  - Left nav: Run Bot / Bot Settings / Farm Settings / Farm Stats / Restore-Backup
  - Farm Settings: per-instance list with index, name, enable toggle, edit
  - Per-farm config: expandable predefined task sections (Collect, Train, Quests, etc.)
  - Bot Settings: global toggles and emulator config
  - Run Bot: live preview + log + start/stop per instance
  - Farm Stats: session statistics table

Requirements:
    pip install customtkinter pillow
"""

import json
import os
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from pathlib import Path
from datetime import datetime
from PIL import Image, ImageTk
import customtkinter as ctk

import version
from anomaly_watcher import AnomalyWatcher
from paths import ensure_app_dir, get_farms_path, get_resource_dir, get_app_dir
from updater import check_for_update, download_and_launch
from emulator_config import (
    find_memu_config, check_memu_settings, apply_memu_fixes, is_memu_running,
)

# Update these values for your repository.
GITHUB_OWNER = "Pretzel34"
GITHUB_REPO = "lastz-bot"
# The substring to match inside the GitHub release asset name.
# Example: "LastZBot-0.1.0.exe" will be matched by "LastZBot".
UPDATE_ASSET_NAME_CONTAINS = "Setup"

MEMUC_PATH = r"C:\Program Files\Microvirt\MEmu\memuc.exe"
LASTZ_PKG  = "com.readygo.barrel.gp"
LASTZ_ACT  = "com.im30.aps.debug.UnityPlayerActivityCustom"

try:
    from bot_engine import BotEngine, EngineState, load_config, save_config
    from action_executor import (ActionStatus, estimate_server_datetime,
                                 resolve_server_day, PRE_BUSTER_WINDOW_START,
                                 PRE_BUSTER_GRACE_END)
    from launcher import EmulatorLauncher, MEmuLauncher, index_to_port, get_profile, find_emulator_install, emulator_path_example
    BOT_AVAILABLE = True
except ImportError as e:
    BOT_AVAILABLE = False
    IMPORT_ERROR = str(e)

# ── Theme ──────────────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

C = {
    "bg":         "#0d0f12",
    "nav":        "#13161b",
    "nav_sel":    "#1e2229",
    "panel":      "#161b22",
    "panel2":     "#1c2128",
    "card":       "#21262d",
    "border":     "#30363d",
    "accent":     "#f0a500",
    "accent2":    "#c47f00",
    "accent_dim": "#3d2900",
    "green":      "#3fb950",
    "green_dim":  "#0d3320",
    "red":        "#f85149",
    "red_dim":    "#3d1210",
    "yellow":     "#d29922",
    "blue":       "#58a6ff",
    "text":       "#e6edf3",
    "text2":      "#adbac7",
    "text3":      "#768390",
    "muted":      "#444c56",
    "white":      "#ffffff",
}

FT  = ("Segoe UI",          11)
FB  = ("Segoe UI Semibold", 11)
FM  = ("Consolas",          10)
FS  = ("Segoe UI",           9)
FT2 = ("Segoe UI Black",    12)
FSM = ("Consolas",           9)

# ── Predefined task categories for Last Z ─────────────────────────────────
# Daily task JSON files in tasks/ directory
# Each entry: (key=filename_without_json, label, default_enabled)
DAILY_TASKS = [
    ("collect_idle_reward",  "Collect Idle Reward",  True),
    ("collect_free_rewards", "Collect Free Rewards", True),
    ("collect_vip_rewards",  "Collect VIP Rewards",  True),
    ("collect_radar",        "Collect Radar",        True),
    ("Collect Fuel",         "Collect Fuel",         True),
    ("Read Mail",            "Read Mail",            True),
    ("collect_recruits",     "Collect Recruits",     True),
    ("healing",                   "Enable Heal Troops",        False),
    ("collect_building_resource",  "Collect Building Resources", True),
]

# Alliance Mining task JSON files — (setting_key, label, json_filename)
ALLIANCE_MINING_TASKS = [
    ("gather_alliance_building", "Gather Alliance Building", "gather_alliance_building"),
]

# Upgrade Buildings task JSON files — (setting_key, label, json_filename)
# "upgrade_hq" has no JSON wired up yet — left out of this list on purpose so
# the builder doesn't try to load a task file for it, but the toggle still
# exists in settings for when it's built.
UPGRADE_BUILDING_TASKS = [
    ("start_upgrade_on_buildings", "Start Upgrade on Buildings", "start_build"),
]

BOUNTY_TASKS = [
    ("enable_gold_bounty",   "Enable Gold Mission",   "enable_gold_bounty"),
    ("enable_purple_bounty", "Enable Purple Mission", "enable_purple_bounty"),
    ("enable_blue_bounty",   "Enable Blue Mission",   "enable_blue_bounty"),
]

# Rally task JSON files — (setting_key, label, json_filename)
# setting_key must match the key in the "rally" settings block above
RALLY_TASKS = [
    ("quick_join_rally", "Quick Join Rally", "quick_join_rally"),
    ("create_rally",     "Create Rally",     "start_rally_on_boomer"),
    ("zombie_rally",     "Rally on Zombie",  "start_rally_on_zombie"),
]

# Gathering task JSON files — (setting_key, label, json_filename, default_enabled)
GATHER_TASKS = [
    ("collect_wood",        "Collect Wood",        "gather_wood",  True),
    ("collect_food",        "Collect Food",        "gather_food",  True),
    ("collect_electricity", "Collect Electricity", "gather_power", False),
    ("collect_zents",       "Collect Zents",       "gather_zent",  False),
]

# Alliance task JSON files — (setting_key, label, json_filename)
ALLIANCE_TASKS = [
    ("donate_to_alliance",  "Donate In Alliance Tech", "donate_to_alliance"),
    ("help_allies",         "Help Allies",             "help_allies"),
    ("collect_alliance_gift", "Collect Alliance Gift", "collect_alliance_gift"),
]

TASK_CATEGORIES = [
    {
        "key":   "daily_tasks",
        "label": "Daily Tasks",
        "icon":  "📋",
        "settings": [
            {"key": "enabled", "label": "Enable All Daily Tasks", "type": "toggle", "default": True},
        ] + [
            {"key": t[0], "label": t[1], "type": "toggle", "default": t[2]}
            for t in DAILY_TASKS
        ]
    },
    {
        "key":   "rally",
        "label": "Rally",
        "icon":  "⚔️",
        "settings": [
            {"key": "enabled",           "label": "Enable Rally Tab",      "type": "toggle",  "default": True},
            {"key": "quick_join_rally",  "label": "Quick Join Rally",      "type": "toggle",  "default": True},
            {"key": "create_rally",      "label": "Create Rally",          "type": "toggle",  "default": True},
            {"key": "boomer_level",      "label": "Boomer Level",          "type": "spinner", "default": 5, "min": 1, "max": 100},
            {"key": "use_max_formations","label": "Use Max Formations",    "type": "toggle",  "default": True},
            {"key": "max_rallies_per_day","label": "Max Rallies Per Day",  "type": "spinner", "default": 5, "min": 1, "max": 50},
            {"key": "zombie_rally",      "label": "Rally on Zombie",       "type": "toggle",  "default": False},
            {"key": "zombie_level",      "label": "Zombie Level",          "type": "spinner", "default": 1, "min": 1, "max": 100},
            {"key": "max_zombie_rallies_per_day","label": "Max Zombie Rallies Per Day", "type": "spinner", "default": 5, "min": 1, "max": 50},
        ]
    },
    {
        "key":   "furylord",
        "label": "Furylord",
        "icon":  "👹",
        "settings": [
            {"key": "enabled", "label": "Enable Furylord", "type": "toggle", "default": True},
        ]
    },
    {
        "key":   "gathering",
        "label": "Gathering",
        "icon":  "🪵",
        "settings": [
            {"key": "enabled",             "label": "Enable Gathering Tab",  "type": "toggle",  "default": False},
            {"key": "collect_wood",        "label": "Collect Wood",          "type": "toggle",  "default": True},
            {"key": "collect_food",        "label": "Collect Food",          "type": "toggle",  "default": True},
            {"key": "collect_electricity", "label": "Collect Electricity",   "type": "toggle",  "default": False},
            {"key": "collect_zents",       "label": "Collect Zents",         "type": "toggle",  "default": False},
            {"key": "resource_site_level", "label": "Resource Site Level",   "type": "spinner", "default": 6, "min": 1, "max": 10},
            {"key": "max_formations",      "label": "Max Formations To Use", "type": "spinner", "default": 3, "min": 1, "max": 4},
        ]
    },
    {
        "key":   "alliance",
        "label": "Alliance",
        "icon":  "🤝",
        "settings": [
            {"key": "enabled",                "label": "Enable Alliance Tab",     "type": "toggle", "default": True},
            {"key": "donate_to_alliance",     "label": "Donate In Alliance Tech", "type": "toggle", "default": True},
            {"key": "help_allies",            "label": "Help Allies",             "type": "toggle", "default": True},
            {"key": "collect_alliance_gift",  "label": "Collect Alliance Gift",   "type": "toggle", "default": True},
        ]
    },
    {
        "key":   "research",
        "label": "Research",
        "icon":  "🔬",
        "settings": [
            {"key": "enabled",      "label": "Enable Research", "type": "toggle", "default": False},
            {"key": "research_in",  "label": "Research In",     "type": "select", "default": "New Home",
             "options": ["New Home", "Shelter Building", "Elite Troops", "Hero Training",
                         "Alliance Recognition", "Fully Armed Alliance", "HQ Management",
                         "Seige To Sieze", "Rapid Growth", "Military Strategies",
                         "Unit Special Training", "Age of Steel", "Peace Shield"]},
            {"key": "replenish_resources", "label": "Replenish Resources", "type": "toggle", "default": False},
        ]
    },
    {
        "key":   "full_preparedness",
        "label": "Full Preparedness",
        "icon":  "🎖️",
        "settings": [
            {"key": "enabled",           "label": "Enable Full Preparedness", "type": "toggle", "default": True},
            {"key": "hero_progression",  "label": "Hero Progression",         "type": "toggle", "default": True},
            {"key": "army_expansion",    "label": "Army Expansion",           "type": "toggle", "default": True},
            {"key": "age_of_science",    "label": "Age of Science",           "type": "toggle", "default": True},
            {"key": "mod_vehicle",       "label": "Mod Vehicle Boost",        "type": "toggle", "default": True},
            {"key": "shelter_upgrade",   "label": "Shelter Upgrade",          "type": "toggle", "default": True},
        ]
    },
    {
        "key":   "alliance_mining",
        "label": "Alliance Mining",
        "icon":  "⛏️",
        "settings": [
            {"key": "enabled",                   "label": "Enable Alliance Mining",   "type": "toggle", "default": True},
            {"key": "gather_alliance_building",  "label": "Gather Alliance Building", "type": "toggle", "default": True},
        ]
    },
    {
        "key":   "upgrade_buildings",
        "label": "Upgrade Buildings",
        "icon":  "🏗️",
        "settings": [
            {"key": "enabled",                      "label": "Enable Upgrade Buildings",     "type": "toggle", "default": False},
            {"key": "start_upgrade_on_buildings",    "label": "Start Upgrade on Buildings",   "type": "toggle", "default": True},
            {"key": "upgrade_hq",                    "label": "Upgrade HQ",                   "type": "toggle", "default": False},
            {"key": "replenish_resources",           "label": "Replenish Resources",          "type": "toggle", "default": False},
        ]
    },
    {
        "key":   "trucks",
        "label": "Trucks",
        "icon":  "🚚",
        "settings": [
            {"key": "enabled",              "label": "Enable Trucks",          "type": "toggle",  "default": False},
            {"key": "allowed_trucks",       "label": "Allowed Trucks to Send", "type": "select",  "default": "S & A Trucks",
             "options": ["S & A Trucks", "B, C, & D", "All"]},
            {"key": "use_diamonds",         "label": "Use Diamonds",           "type": "toggle",  "default": False},
            {"key": "refresh_tickets",      "label": "Use Refresh Tickets",    "type": "spinner", "default": 0, "min": 0, "max": 20},
            {"key": "attack_truck",         "label": "Attack Truck",           "type": "toggle",  "default": False},
            {"key": "attack_state",         "label": "Target State #",         "type": "text",    "default": "", "max_length": 4, "placeholder": "e.g. 404"},
            {"key": "attack_max_attempts",  "label": "Max Refresh Attempts",   "type": "spinner", "default": 3, "min": 1, "max": 20},
        ]
    },
    {
        "key":   "bounties",
        "label": "Bounty Missions",
        "icon":  "🎯",
        "settings": [
            {"key": "enabled",               "label": "Enable Bounty Tab",    "type": "toggle", "default": True},
            {"key": "enable_gold_bounty",    "label": "Enable Gold Mission",  "type": "toggle", "default": True},
            {"key": "enable_purple_bounty",  "label": "Enable Purple Mission","type": "toggle", "default": True},
            {"key": "enable_blue_bounty",    "label": "Enable Blue Mission",  "type": "toggle", "default": True},
            {"key": "help_allies_bounties",  "label": "Help Allies Bounties", "type": "toggle", "default": True},
        ]
    },
    {
        "key":   "shield",
        "label": "Shield",
        "icon":  "🛡️",
        "settings": [
            {"key": "enabled",            "label": "Enable Shielding",                "type": "toggle", "default": False},
            {"key": "only_on_buster_day", "label": "Only Shield On Enemy Buster Day", "type": "toggle", "default": False},
            {"key": "shield_type",        "label": "Shield Type",                     "type": "select", "default": "8hr shield",
             "options": ["8hr shield", "24hr shield"]},
            {"key": "buy_from_alliance_store", "label": "Buy Shield from Alliance Store", "type": "toggle", "default": False},
            {"key": "buy_using_diamonds",      "label": "Buy Shield using Diamonds",      "type": "toggle", "default": False},
            {"key": "pre_buster_shield",       "label": "Apply Shield Before Enemy Buster", "type": "toggle", "default": False},
        ]
    },
    {
        "key":   "train_troops",
        "label": "Train Troops",
        "icon":  "🎯",
        "settings": [
            {"key": "enabled",           "label": "Enable Training Tab",     "type": "toggle", "default": True},
            {"key": "enable_assaulter",  "label": "Enable Assaulter Training", "type": "toggle", "default": True},
            {"key": "assaulter_level",   "label": "Assaulter Level",         "type": "select", "default": "Promote Troops",
             "options": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "Promote Troops", "Highest Tier"]},
            {"key": "enable_rider",      "label": "Enable Rider Training",   "type": "toggle", "default": True},
            {"key": "rider_level",       "label": "Rider Level",             "type": "select", "default": "Promote Troops",
             "options": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "Promote Troops", "Highest Tier"]},
            {"key": "enable_shooter",    "label": "Enable Shooter Training", "type": "toggle", "default": True},
            {"key": "shooter_level",     "label": "Shooter Level",           "type": "select", "default": "Promote Troops",
             "options": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "Promote Troops", "Highest Tier"]},
        ]
    },
]

DEFAULT_FARM = {
    "name": "Farm",
    "emu_index": 1,
    "port": 21503,
    "enabled": True,
    "tasks": {cat["key"]: {s["key"]: s["default"] for s in cat["settings"]}
              for cat in TASK_CATEGORIES}
}


def new_farm(index: int, port: int = None, emulator_type: str = "MEmu") -> dict:
    import copy
    f = copy.deepcopy(DEFAULT_FARM)
    f["name"] = f"Farm {index}"
    f["emu_index"] = index
    if port:
        f["port"] = port
    else:
        try:
            from launcher import index_to_port
            f["port"] = index_to_port(index - 1, emulator_type)  # index is 1-based in GUI
        except Exception:
            f["port"] = 21503 + (index - 1) * 10  # fallback
    return f


# ══════════════════════════════════════════════════════════════════════════════
# Self-relaunch
# ══════════════════════════════════════════════════════════════════════════════

def _spawn_relaunch_batch():
    """
    Spawn a detached batch script that waits a few seconds (letting this
    process fully exit and release the single-instance mutex), then relaunches
    the app. Shared by two callers: the normal post-mainloop "Keep Running"
    check below (covers a clean crash — an exception that unwinds mainloop),
    and BotApp._watchdog_loop (covers a true hang — mainloop never returns at
    all, so that post-mainloop check is never reached; root-caused live
    2026-10-12, gui_20261012.log — the whole process froze mid-_arrange_memu_windows
    and sat alive-but-unresponsive for 5+ days with nothing to notice or
    restart it). Both paths need the identical relaunch mechanics, so this is
    the one place that implements them.

    Intentionally self-contained — no OS task scheduler, no external monitor
    process. This product ships to customers as installed software, not
    something run under a developer's own monitoring setup, so recovery has to
    be something the app does to itself, not infrastructure a buyer has to
    configure.
    """
    import subprocess as _sp
    import tempfile as _tf
    if getattr(sys, "frozen", False):
        _launch_cmd = f'start "" "{sys.executable}"'
    else:
        _launch_cmd = f'start "" "{sys.executable}" "{Path(__file__).resolve()}"'
    _bat = Path(_tf.gettempdir()) / "lastz_restart.bat"
    _bat.write_text(
        f"@echo off\ntimeout /t 4 /nobreak > nul\n{_launch_cmd}\ndel \"%~f0\"\n"
    )
    _sp.Popen(
        ["cmd.exe", "/c", str(_bat)],
        creationflags=_sp.DETACHED_PROCESS | _sp.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Main App
# ══════════════════════════════════════════════════════════════════════════════

class BotApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"LAST Z BOT v{version.__version__}")
        self.geometry("1300x840")
        self.minsize(1100, 720)
        self.configure(fg_color=C["bg"])

        # Ensure we have a place to store configuration.
        ensure_app_dir()
        self._data_path = get_farms_path()

        self.farms: list[dict] = []
        self.bot_settings: dict = self._default_bot_settings()
        self.engines: dict[int, BotEngine] = {}
        self._active_farm_idx: int = 0
        self._next_farm_idx: int = 0  # which farm to start from next time Start is clicked
        self._expanded_cats: dict = {}
        self._farm_widget_refs: dict = {}
        self._clipboard_farm = None
        self._record_runs = False
        self._anomaly_watcher = AnomalyWatcher()  # fed every log line as it's displayed
        self._anomaly_targets: dict = {}          # anomaly-row tag -> log_box index to jump to
        self._arrange_lock = threading.Lock()
        self._halted = threading.Event()  # set by Stop All; prevents queued farm threads from starting
        self._pre_buster_active = threading.Event()  # set while a pre-buster shield round is in
        # progress; makes already-queued normal-rotation farm threads bail out (like _halted) so
        # they can't win the semaphore race against the shield-only round and jump the queue —
        # they just re-run fresh next cycle, same as the interrupted busy farm does.
        self._farm_semaphore: threading.Semaphore | None = None  # shared across all _start_all calls

        # Timer state
        self._bot_start_time = None
        self._timer_running = False
        self._timer_after_id = None
        self._cycle_complete_time = None   # set when all tasks finish

        # Pre-buster shield window state
        self._pre_buster_done_key = self._load_pre_buster_state()  # upcoming day-6 date already handled
        self._pre_buster_paused_elapsed = None  # countdown progress frozen while shield-only run is active
        self._pre_buster_last_check = 0.0       # throttle for the window check in _tick_timer

        # Farm-settings category drag-and-drop
        self._cat_drag_key = None
        self._cat_drag_hover_key = None
        self._cat_frames: dict = {}

        self._load_data()
        self._build_ui()
        self._nav_select("run_bot")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Hang watchdog — see _watchdog_loop's docstring for the incident this
        # closes (gui_20261012.log: the whole process froze and sat alive but
        # unresponsive for 5+ days with nothing to notice). _last_alive is
        # touched only by the Tk main thread via _heartbeat_tick, so it stops
        # advancing the moment that thread itself hangs on anything — which is
        # exactly the condition the watchdog thread (unaffected by a hang on
        # the main thread) is checking for.
        self._last_alive = time.time()
        self._heartbeat_tick()
        threading.Thread(target=self._watchdog_loop, daemon=True).start()

        # Show setup wizard on first launch (no farms.json existed).
        if self._is_first_run:
            self.after(300, self._show_setup_wizard)

        # Check for updates in background (non-blocking).
        self._check_for_updates_async()

    # ── Data ──────────────────────────────────────────────────────────────

    def _default_bot_settings(self) -> dict:
        return {
            "emulator": "MEmu",
            "emulator_path": r"C:\Program Files\Microvirt\MEmu",
            "force_kill_hung": True,
            "auto_run_startup": False,
            "max_farm_timeout": 40,
            "max_concurrent_sessions": 1,
            "emulator_boot_timeout": 180,
            "game_load_wait": 20,
            "post_launch_wait": 5,
            "vision_confidence": 0.80,
            "retry_failed": True,
            "max_retries": 2,
            "loop_tasks": False,
            "loop_delay": 60,
            "keep_running": False,
            "screenshot_on_error": True,
            "auto_arrange": True,
            "minimum_cycle_time": 60,
        }

    def _load_data(self):
        p = self._data_path
        self._is_first_run = not p.exists()
        if p.exists():
            try:
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                self.farms = data.get("farms", [])
                self.bot_settings = {**self._default_bot_settings(),
                                     **data.get("bot_settings", {})}
                # Migrate legacy memu_path → emulator_path
                if "memu_path" in self.bot_settings and "emulator_path" not in data.get("bot_settings", {}):
                    self.bot_settings["emulator_path"] = self.bot_settings.pop("memu_path")
            except Exception:
                pass
        if not self.farms:
            self.farms = [new_farm(1)]

    def _save_data(self):
        try:
            with open(self._data_path, "w") as f:
                json.dump({"farms": self.farms,
                           "bot_settings": self.bot_settings}, f, indent=2)
        except Exception as e:
            self._log(f"Save error: {e}", "error")

    # ── UI Shell ──────────────────────────────────────────────────────────

    def _build_ui(self):
        self._build_nav()
        self.content = ctk.CTkFrame(self, fg_color=C["bg"], corner_radius=0)
        self.content.pack(side="left", fill="both", expand=True)
        self.pages: dict[str, ctk.CTkFrame] = {}
        for key in ["run_bot", "bot_settings", "farm_settings",
                    "farm_stats", "restore_backup"]:
            pg = ctk.CTkFrame(self.content, fg_color=C["bg"], corner_radius=0)
            self.pages[key] = pg
        self._build_page_run_bot()
        self._build_page_bot_settings()
        self._build_page_farm_settings()
        self._build_page_farm_stats()
        self._build_page_restore_backup()

    # ── Nav ───────────────────────────────────────────────────────────────

    def _build_nav(self):
        nav = ctk.CTkFrame(self, fg_color=C["nav"], corner_radius=0, width=210)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        self._nav_frame = nav

        logo = ctk.CTkFrame(nav, fg_color="transparent", height=64)
        logo.pack(fill="x")
        logo.pack_propagate(False)
        ctk.CTkLabel(logo, text="⚡", font=("Segoe UI", 22),
                     text_color=C["accent"]).pack(side="left", padx=(16, 4), pady=16)
        _logo_text = ctk.CTkFrame(logo, fg_color="transparent")
        _logo_text.pack(side="left", pady=10)
        ctk.CTkLabel(_logo_text, text="LAST Z BOT", font=("Segoe UI Black", 13),
                     text_color=C["text"]).pack(anchor="w")
        ctk.CTkLabel(_logo_text, text=f"v{version.__version__}", font=("Segoe UI", 9),
                     text_color=C["text3"]).pack(anchor="w")

        ctk.CTkFrame(nav, height=1, fg_color=C["border"]).pack(fill="x", padx=12)

        self._nav_btns: dict[str, ctk.CTkButton] = {}
        items = [
            ("run_bot",        "▶   Run Bot"),
            ("bot_settings",   "🔧   Bot Settings"),
            ("farm_settings",  "⚙   Farm Settings"),
            ("farm_stats",     "📊   Farm Stats"),
            ("restore_backup", "💾   Restore / Backup"),
        ]
        for key, label in items:
            btn = ctk.CTkButton(
                nav, text=label, anchor="w", font=FT, height=42,
                fg_color="transparent", text_color=C["text2"],
                hover_color=C["nav_sel"], corner_radius=6,
                command=lambda k=key: self._nav_select(k)
            )
            btn.pack(fill="x", padx=8, pady=2)
            self._nav_btns[key] = btn

        ctk.CTkFrame(nav, height=1, fg_color=C["border"]).pack(
            fill="x", padx=12, side="bottom", pady=(0, 60))
        for label in ["👤   Profile", "❓   Help Center"]:
            ctk.CTkButton(nav, text=label, anchor="w", font=FT, height=38,
                          fg_color="transparent", text_color=C["text3"],
                          hover_color=C["nav_sel"], corner_radius=6,
                          command=lambda: None
                          ).pack(fill="x", padx=8, pady=1, side="bottom")

    def _nav_select(self, key: str):
        for k, btn in self._nav_btns.items():
            if k == key:
                btn.configure(fg_color=C["accent"], text_color=C["bg"], font=FB)
            else:
                btn.configure(fg_color="transparent", text_color=C["text2"], font=FT)
        for pg in self.pages.values():
            pg.pack_forget()
        self.pages[key].pack(fill="both", expand=True)

    # ══════════════════════════════════════════════════════════════════════
    # PAGE: Run Bot
    # ══════════════════════════════════════════════════════════════════════

    def _build_page_run_bot(self):
        pg = self.pages["run_bot"]
        hdr = self._page_header(pg, "▶  Run Bot",
                                 "Run your farm sequences.")
        ctrl = ctk.CTkFrame(hdr, fg_color="transparent")
        ctrl.pack(side="right", pady=10, padx=12)

        self._run_btn = ctk.CTkButton(
            ctrl, text="⚡ START BOT", command=self._toggle_bot,
            font=FB, height=36, corner_radius=6,
            fg_color=C["accent"], hover_color=C["accent2"],
            text_color=C["bg"], width=140,
        )
        self._run_btn.pack(side="left", padx=4)

        # "Record Runs" — captures annotated before/after screenshots per
        # action (via ScreenRecorder) and auto-generates a self-contained
        # HTML verification report when the run finishes. Opt-in: leave off
        # for normal farming so there's zero added overhead day-to-day.
        ctk.CTkFrame(ctrl, width=1, fg_color=C["border"]).pack(
            side="left", fill="y", padx=8, pady=4)
        self.rec_toggle_btn = ctk.CTkButton(
            ctrl, text="⏺ Record Runs", command=self._toggle_record_runs,
            font=("Segoe UI Semibold", 10), height=28, corner_radius=4,
            fg_color=C["panel2"], hover_color=C["border"],
            text_color=C["text"], width=110,
        )
        self.rec_toggle_btn.pack(side="left", padx=4)

        # ── Timer + Status row ─────────────────────────────────────────────
        stats_row = ctk.CTkFrame(pg, fg_color="transparent")
        stats_row.pack(fill="x", padx=16, pady=(8, 0))

        # Timer card
        timer_card = ctk.CTkFrame(stats_row, fg_color=C["panel"], corner_radius=8,
                                   border_width=1, border_color=C["border"])
        timer_card.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=4)

        ctk.CTkLabel(timer_card, text="⏱  Run Bot Timer", font=FB,
                     text_color=C["text2"]).pack(anchor="w", padx=14, pady=(10, 6))

        timer_vals = ctk.CTkFrame(timer_card, fg_color="transparent")
        timer_vals.pack(anchor="w", padx=14, pady=(0, 12))

        self._timer_labels = {}
        for key, label_text in [("days", "Days"), ("hrs", "Hr"),
                                  ("min", "Min"), ("sec", "Sec")]:
            unit_f = ctk.CTkFrame(timer_vals, fg_color="transparent")
            unit_f.pack(side="left", padx=(0, 18))
            num_lbl = ctk.CTkLabel(unit_f, text="0",
                                   font=("Segoe UI Black", 22), text_color=C["text"])
            num_lbl.pack(side="left")
            ctk.CTkLabel(unit_f, text=f"  {label_text}",
                         font=FT, text_color=C["text3"]).pack(side="left")
            self._timer_labels[key] = num_lbl

        # Status card
        status_card = ctk.CTkFrame(stats_row, fg_color=C["panel"], corner_radius=8,
                                    border_width=1, border_color=C["border"])
        status_card.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=4)

        ctk.CTkLabel(status_card, text="📊  Status", font=FB,
                     text_color=C["text2"]).pack(anchor="w", padx=14, pady=(10, 6))

        status_inner = ctk.CTkFrame(status_card, fg_color="transparent")
        status_inner.pack(anchor="w", padx=14, pady=(0, 12))

        self._status_bot_lbl = ctk.CTkLabel(status_inner, text="Bot Status: Stopped",
                                             font=FB, text_color=C["text2"])
        self._status_bot_lbl.pack(anchor="w")

        active_total = len([f for f in self.farms if f.get("enabled", True)])
        self._status_farms_lbl = ctk.CTkLabel(status_inner,
                                               text=f"Active Farms: 0 / {active_total}",
                                               font=FB, text_color=C["text2"])
        self._status_farms_lbl.pack(anchor="w")

        min_cycle = int(self.bot_settings.get("minimum_cycle_time", 120))
        self._status_cycle_lbl = ctk.CTkLabel(status_inner,
                                               text=f"Min Cycle Time: {min_cycle} min",
                                               font=FB, text_color=C["text2"])
        self._status_cycle_lbl.pack(anchor="w")

        self._status_next_lbl = ctk.CTkLabel(status_inner, text="Next Cycle: —",
                                              font=FB, text_color=C["text2"])
        self._status_next_lbl.pack(anchor="w")

        # --- TEMPORARY: pre-buster shield window test trigger — remove this
        # block (and test_pre_buster_shield()) once the 10-min window has
        # been validated and doesn't need manual testing anymore. ---
        self._btn(status_inner, "🧪 Test Pre-Buster Shield", self.test_pre_buster_shield,
                  small=True).pack(anchor="w", pady=(6, 0))

        # ── Anomalies (real-time bug flagging, fed from every log line) ─────
        anomaly_card = ctk.CTkFrame(pg, fg_color=C["panel"], corner_radius=8,
                                     border_width=1, border_color=C["border"])
        anomaly_card.pack(fill="x", padx=16, pady=(8, 0))

        anomaly_hdr = ctk.CTkFrame(anomaly_card, fg_color="transparent", height=32)
        anomaly_hdr.pack(fill="x", padx=14, pady=(8, 0))
        anomaly_hdr.pack_propagate(False)
        ctk.CTkLabel(anomaly_hdr, text="⚑  Anomalies", font=FT2,
                     text_color=C["accent"]).pack(side="left")
        self._btn(anomaly_hdr, "🗑 Clear", self._clear_anomalies, small=True).pack(side="right")

        anomaly_bg = ctk.CTkFrame(anomaly_card, fg_color=C["panel2"], corner_radius=6)
        anomaly_bg.pack(fill="x", padx=14, pady=(6, 10))

        self.anomaly_box = tk.Text(
            anomaly_bg, font=FSM, bg=C["panel2"], fg=C["text3"],
            relief="flat", bd=0, wrap="none", height=4,
            state="disabled", padx=8, pady=6, cursor="hand2",
        )
        anomaly_sb = tk.Scrollbar(anomaly_bg, command=self.anomaly_box.yview,
                                   bg=C["panel2"], troughcolor=C["panel2"],
                                   relief="flat", bd=0)
        anomaly_sb.pack(side="right", fill="y")
        self.anomaly_box.configure(yscrollcommand=anomaly_sb.set)
        self.anomaly_box.pack(fill="x", padx=2, pady=2)
        self.anomaly_box.tag_config("high",   foreground=C["red"])
        self.anomaly_box.tag_config("medium", foreground=C["yellow"])
        self.anomaly_box.tag_config("low",    foreground=C["text3"])
        self.anomaly_box.insert("end", "No anomalies yet — flags likely bugs the instant they're logged.\n", "low")
        self.anomaly_box.configure(state="disabled")

        # ── Activity Log (main focus, full width) ──────────────────────────
        log_card = ctk.CTkFrame(pg, fg_color=C["panel"], corner_radius=8,
                                 border_width=1, border_color=C["border"])
        log_card.pack(fill="both", expand=True, padx=16, pady=(8, 16))

        log_hdr = ctk.CTkFrame(log_card, fg_color="transparent", height=40)
        log_hdr.pack(fill="x", padx=14, pady=(10, 0))
        log_hdr.pack_propagate(False)
        ctk.CTkLabel(log_hdr, text="📋  Activity Log", font=FT2,
                     text_color=C["accent"]).pack(side="left")
        self._btn(log_hdr, "🗑 Clear", self._clear_log, small=True).pack(side="right")

        log_bg = ctk.CTkFrame(log_card, fg_color=C["panel2"], corner_radius=6)
        log_bg.pack(fill="both", expand=True, padx=14, pady=(6, 14))

        self.log_box = tk.Text(
            log_bg, font=FSM, bg=C["panel2"], fg=C["text3"],
            relief="flat", bd=0, wrap="word",
            state="disabled", padx=8, pady=8
        )
        sb = tk.Scrollbar(log_bg, command=self.log_box.yview,
                          bg=C["panel2"], troughcolor=C["panel2"],
                          relief="flat", bd=0)
        sb.pack(side="right", fill="y")
        self.log_box.configure(yscrollcommand=sb.set)
        self.log_box.pack(fill="both", expand=True, padx=2, pady=2)
        self.log_box.tag_config("error",   foreground=C["red"])
        self.log_box.tag_config("success", foreground=C["green"])
        self.log_box.tag_config("warn",    foreground=C["yellow"])
        self.log_box.tag_config("info",    foreground=C["text3"])
        self.log_box.tag_config("accent",  foreground=C["accent"])

        # Hidden stubs so references elsewhere don't crash
        self.preview_canvas = ctk.CTkLabel(log_card, text="", width=0, height=0)

    def _toggle_bot(self):
        if self._timer_running:
            self._stop_all()
        else:
            self._start_all()

    def _update_run_btn(self):
        if not hasattr(self, "_run_btn"):
            return
        if self._timer_running:
            self._run_btn.configure(
                text="■ STOP BOT", fg_color=C["red"],
                hover_color=C["red_dim"], text_color=C["white"])
        else:
            self._run_btn.configure(
                text="⚡ START BOT", fg_color=C["accent"],
                hover_color=C["accent2"], text_color=C["bg"])

    def _rebuild_run_list(self):
        pass  # instances list removed from Run Bot page

    # ── Category drag-and-drop ────────────────────────────────────────────

    def _cat_drag_start(self, event, cat_key: str):
        self._cat_drag_key = cat_key
        self._cat_drag_hover_key = None

        # Dim the source frame so it's clear it's being moved
        if cat_key in self._cat_frames:
            self._cat_frames[cat_key].configure(
                fg_color=C["accent_dim"], border_color=C["accent"])

        # Create a floating ghost that follows the cursor
        cat = next((c for c in TASK_CATEGORIES if c["key"] == cat_key), None)
        ghost_text = f"  ⠿  {cat['icon']}  {cat['label']}  " if cat else f"  ⠿  {cat_key}  "

        ghost = tk.Toplevel(self)
        ghost.overrideredirect(True)
        ghost.attributes("-topmost", True)
        try:
            ghost.attributes("-alpha", 0.88)
        except Exception:
            pass
        ghost.configure(bg=C["card"])
        tk.Label(ghost, text=ghost_text,
                 font=("Segoe UI Semibold", 11),
                 bg=C["card"], fg=C["accent"],
                 padx=10, pady=8).pack()

        self._cat_ghost = ghost
        mx, my = self.winfo_pointerxy()
        ghost.geometry(f"+{mx + 14}+{my - 20}")

    def _cat_drag_motion(self, event):
        if not self._cat_drag_key:
            return
        mx, my = self.winfo_pointerxy()

        # Keep ghost glued to cursor
        if hasattr(self, "_cat_ghost"):
            try:
                self._cat_ghost.geometry(f"+{mx + 14}+{my - 20}")
            except Exception:
                pass

        # Detect which frame the cursor is closest to by Y midpoint.
        # This is more reliable than exact bounds inside CTkScrollableFrame
        # where winfo_rooty() can be unreliable for upper items.
        hovered = None
        min_dist = float("inf")
        for ckey, frame in self._cat_frames.items():
            if ckey == self._cat_drag_key:
                continue
            try:
                fy  = frame.winfo_rooty()
                fh  = frame.winfo_height()
                mid = fy + fh // 2
                dist = abs(my - mid)
                if dist < min_dist:
                    min_dist = dist
                    hovered  = ckey
            except Exception:
                pass
        # Only accept hover if cursor is within ~half a frame height of the midpoint
        if min_dist > 60:
            hovered = None

        # Only act when the hover target actually changes
        if hovered == self._cat_drag_hover_key:
            return
        self._cat_drag_hover_key = hovered

        # Refresh border highlights
        for ckey, frame in self._cat_frames.items():
            try:
                if ckey == self._cat_drag_key:
                    frame.configure(border_color=C["accent"])
                elif ckey == hovered:
                    frame.configure(border_color=C["blue"])
                else:
                    frame.configure(border_color=C["border"])
            except Exception:
                pass

        if hovered:
            # Live-reorder: repack frames to preview where the item would land
            farm = self.farms[self._active_farm_idx]
            order = list(farm.get(
                "task_cat_order", [c["key"] for c in TASK_CATEGORIES]))
            for c in TASK_CATEGORIES:
                if c["key"] not in order:
                    order.append(c["key"])
            preview = list(order)
            src_i = preview.index(self._cat_drag_key) if self._cat_drag_key in preview else -1
            tgt_i = preview.index(hovered) if hovered in preview else -1
            if src_i >= 0 and tgt_i >= 0:
                preview.insert(tgt_i, preview.pop(src_i))
            for key in preview:
                if key in self._cat_frames:
                    self._cat_frames[key].pack_forget()
                    self._cat_frames[key].pack(fill="x", pady=4)

    def _cat_drag_end(self, event, farm_idx: int):
        if not self._cat_drag_key:
            return

        # Destroy ghost
        if hasattr(self, "_cat_ghost"):
            try:
                self._cat_ghost.destroy()
            except Exception:
                pass
            del self._cat_ghost

        target_key = self._cat_drag_hover_key

        # Reset frame appearances
        for frame in self._cat_frames.values():
            try:
                frame.configure(fg_color=C["panel"], border_color=C["border"])
            except Exception:
                pass

        if target_key:
            farm = self.farms[farm_idx]
            order = list(farm.get(
                "task_cat_order", [c["key"] for c in TASK_CATEGORIES]))
            for c in TASK_CATEGORIES:
                if c["key"] not in order:
                    order.append(c["key"])
            if self._cat_drag_key in order and target_key in order:
                src_i = order.index(self._cat_drag_key)
                tgt_i = order.index(target_key)
                order.insert(tgt_i, order.pop(src_i))
                farm["task_cat_order"] = order
                self._save_data()
                # Full rebuild to clean up any pack order artifacts
                self._show_farm_detail(farm_idx)
        else:
            # Dropped on nothing — restore original visual order
            order = list(self.farms[farm_idx].get(
                "task_cat_order", [c["key"] for c in TASK_CATEGORIES]))
            for key in order:
                if key in self._cat_frames:
                    self._cat_frames[key].pack_forget()
                    self._cat_frames[key].pack(fill="x", pady=4)

        self._cat_drag_key = None
        self._cat_drag_hover_key = None

    # ══════════════════════════════════════════════════════════════════════
    # PAGE: Bot Settings
    # ══════════════════════════════════════════════════════════════════════

    def _build_page_bot_settings(self):
        pg = self.pages["bot_settings"]
        # Clear existing widgets so this method is safe to call on emulator type change
        for w in pg.winfo_children():
            w.destroy()
        self._page_header(pg, "🔧  Bot Settings",
                           "Global configuration for all farm instances.")

        scroll = ctk.CTkScrollableFrame(pg, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16, pady=8)

        card = self._card(scroll, "Emulator Configuration")
        self._setting_row(card, "Emulator", "select", "emulator",
                          ["MEmu", "LDPlayer", "Nox"])
        emu_type = self.bot_settings.get("emulator", "MEmu")
        self._setting_row(card, f"{emu_type} Path", "path", "emulator_path")
        self._setting_row(card, "Force Kill Hung Emulator",  "toggle", "force_kill_hung")
        self._setting_row(card, "Auto Run on Startup",       "toggle", "auto_run_startup")
        self._setting_row(card, "Auto Arrange Emulator",     "toggle", "auto_arrange")
        self._setting_row(card, "Max Farm Timeout (min)",    "number", "max_farm_timeout")
        self._setting_row(card, "Max Concurrent Sessions",   "number", "max_concurrent_sessions")

        card_t = self._card(scroll, "⏱  Timing & Load Waits")
        self._setting_row(card_t, "Emulator Boot Timeout (sec)", "number", "emulator_boot_timeout")
        self._setting_row(card_t, "Game Load Wait (sec)",        "number", "game_load_wait")
        self._setting_row(card_t, "Post-Launch Wait (sec)",      "number", "post_launch_wait")

        card2 = self._card(scroll, "Bot Behavior")
        self._setting_row(card2, "Loop Tasks Continuously",        "toggle", "loop_tasks")
        self._setting_row(card2, "Loop Delay (seconds)",           "number", "loop_delay")
        self._setting_row(card2, "Minimum Cycle Time (in Minutes)", "number", "minimum_cycle_time")
        self._setting_row(card2, "Keep Running (Auto-Restart)",    "toggle", "keep_running")
        self._setting_row(card2, "Retry Failed Actions",    "toggle", "retry_failed")
        self._setting_row(card2, "Max Retries",             "number", "max_retries")
        self._setting_row(card2, "Screenshot on Error",     "toggle", "screenshot_on_error")

        card3 = self._card(scroll, "Vision")
        self._setting_row(card3, "Confidence Threshold (0.5–1.0)", "number", "vision_confidence")

        card_check = self._card(scroll, "Emulator Settings Check")
        if emu_type == "MEmu":
            ctk.CTkLabel(
                card_check,
                text=(
                    "Verify that each MEmu instance has the correct settings for the bot\n"
                    "(resolution, root mode, CPU, RAM, render mode, etc.).\n"
                    "MEmu must be fully closed before applying any fixes."
                ),
                font=("Segoe UI", 12), text_color=C["muted"],
                justify="left", anchor="w",
            ).pack(anchor="w", pady=(0, 10))
            self._btn(
                card_check, "🔍  Verify & Fix Emulator Settings",
                self._verify_emulator_settings, C["accent2"],
            ).pack(anchor="w")
        else:
            # Per-emulator setting hints with menu paths
            if emu_type == "LDPlayer":
                REQUIRED_SETTINGS = [
                    ("Resolution",           "540 x 960,  DPI 180",              "Settings → Display → Screen resolution"),
                    ("Frame rate",           "20 fps",                           "Settings → Display → Frame rate"),
                    ("CPU / RAM",            "4 cores  /  4096 MB",              "Settings → Advanced → CPU & Memory"),
                    ("Root mode",            "On",                               "Settings → Advanced → Root"),
                    ("Render mode",          "OpenGL",                           "Settings → Advanced → Rendering"),
                    ("Audio",                "Mute / disabled",                  "Settings → Advanced → Sound settings"),
                ]
            else:  # Nox
                REQUIRED_SETTINGS = [
                    ("Resolution",           "540 x 960,  DPI 180",              "Settings → General → Resolution"),
                    ("Frame rate",           "20 fps",                           "Settings → General → Frame rate"),
                    ("CPU / RAM",            "4 cores  /  4096 MB",              "Settings → General → CPU & Memory"),
                    ("Root mode",            "On",                               "Settings → General → Root"),
                    ("Render mode",          "DirectX",                          "Settings → General → Graphics rendering"),
                    ("GPU optimization",     "On",                               "Settings → General → Enable high performance GPU"),
                    ("Audio",                "Mute / disabled",                  "Settings → General → Sound"),
                    ("Microphone",           "Disabled",                         "Settings → General → Microphone"),
                ]

            ctk.CTkLabel(
                card_check,
                text=(
                    f"Automatic settings check is not yet supported for {emu_type}.\n"
                    "Please verify the following settings in your emulator manually:"
                ),
                font=("Segoe UI", 12), text_color=C["muted"],
                justify="left", anchor="w",
            ).pack(anchor="w", pady=(0, 8))

            for row_data in REQUIRED_SETTINGS:
                setting, value, menu_path = row_data
                row = ctk.CTkFrame(card_check, fg_color="transparent")
                row.pack(fill="x", pady=2)
                ctk.CTkLabel(row, text=f"  • {setting}",
                             font=("Segoe UI", 12, "bold"), text_color=C["text"],
                             width=180, anchor="w").pack(side="left")
                ctk.CTkLabel(row, text=value,
                             font=("Segoe UI", 12), text_color=C["text"],
                             width=160, anchor="w").pack(side="left")
                ctk.CTkLabel(row, text=menu_path,
                             font=("Segoe UI", 11), text_color=C["muted"],
                             anchor="w").pack(side="left")

        save_row = ctk.CTkFrame(scroll, fg_color="transparent")
        save_row.pack(fill="x", pady=12)
        self._btn(save_row, "💾  SAVE SETTINGS",
                  self._save_bot_settings, C["accent"]).pack(side="right")

    def _save_bot_settings(self):
        self._save_data()
        try:
            cfg = load_config("config.json")
            cfg["bot"]["loop_tasks"] = self.bot_settings.get("loop_tasks", False)
            cfg["bot"]["max_retries"] = self.bot_settings.get("max_retries", 2)
            cfg["bot"]["screenshot_on_error"] = self.bot_settings.get("screenshot_on_error", True)
            cfg["vision"]["confidence_threshold"] = float(
                self.bot_settings.get("vision_confidence", 0.8))
            save_config(cfg, "config.json")
        except Exception:
            pass
        self._log("Bot settings saved.", "success")

    # ── Emulator Settings Verify & Fix ───────────────────────────────────────

    def _verify_emulator_settings(self):
        """Check all enabled MEmu farms against required settings and offer to auto-fix."""
        from launcher import find_emulator_install

        # Guard: bot must not be running
        any_running = any(
            hasattr(e, "state") and e.state.value == "running"
            for e in self.engines.values()
        )
        if any_running:
            messagebox.showwarning(
                "Bot Running",
                "Please stop the bot before verifying emulator settings.",
            )
            return

        # Guard: MEmu must be closed
        if is_memu_running():
            messagebox.showwarning(
                "MEmu Is Open",
                "MEmu must be fully closed before settings can be checked or changed.\n\n"
                "Please stop all MEmu instances and close the MEmu manager, then try again.",
            )
            return

        install_path = self.bot_settings.get("emulator_path") or find_emulator_install("MEmu")
        if not install_path:
            messagebox.showerror(
                "MEmu Not Found",
                "Could not find the MEmu installation folder.\n"
                "Set the correct path in Bot Settings → MEmu Path.",
            )
            return

        enabled_farms = [f for f in self.farms if f.get("enabled", True)]
        if not enabled_farms:
            messagebox.showinfo("No Farms", "No enabled farms to check.")
            return

        # Collect results for every enabled farm
        farm_results = []
        for farm in enabled_farms:
            cli_index = farm["emu_index"] - 1  # 1-based → 0-based
            config_path = find_memu_config(install_path, cli_index)
            if not config_path:
                farm_results.append((farm["name"], cli_index, None, []))
                continue
            checks = check_memu_settings(config_path)
            farm_results.append((farm["name"], cli_index, config_path, checks))

        self._show_settings_check_dialog(farm_results)

    def _show_settings_check_dialog(self, farm_results: list):
        """Show a dialog with per-farm check results and an option to auto-fix."""
        win = ctk.CTkToplevel(self)
        win.title("Emulator Settings Check")
        win.geometry("640x560")
        win.resizable(True, True)
        win.configure(fg_color=C["panel"])
        self.update_idletasks()
        x = self.winfo_x() + (self.winfo_width()  - 640) // 2
        y = self.winfo_y() + (self.winfo_height() - 560) // 2
        win.geometry(f"+{x}+{y}")
        win.after(100, lambda: (win.grab_set(), win.lift(), win.focus_force()))

        ctk.CTkLabel(win, text="Emulator Settings Check",
                     font=("Segoe UI", 16, "bold"), text_color=C["text"]).pack(pady=(18, 4))
        ctk.CTkLabel(win, text="Green = correct   Red = needs fixing",
                     font=("Segoe UI", 12), text_color=C["muted"]).pack(pady=(0, 10))

        scroll = ctk.CTkScrollableFrame(win, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16)

        total_issues = 0

        for farm_name, cli_index, config_path, checks in farm_results:
            # Farm header
            hdr = ctk.CTkFrame(scroll, fg_color=C["card"], corner_radius=8)
            hdr.pack(fill="x", pady=(8, 2))
            ctk.CTkLabel(hdr, text=f"  {farm_name}  (MEmu instance {cli_index})",
                         font=("Segoe UI", 13, "bold"), text_color=C["text"],
                         anchor="w").pack(fill="x", padx=8, pady=6)

            if config_path is None:
                ctk.CTkLabel(scroll,
                             text=f"  ✗ Config file not found for instance {cli_index}",
                             font=("Segoe UI", 12), text_color=C["error"], anchor="w",
                             ).pack(fill="x", padx=8)
                continue

            for chk in checks:
                ok = chk["ok"]
                color = C.get("success", "#4caf50") if ok else C.get("error", "#f44336")
                icon  = "✓" if ok else "✗"
                if not ok:
                    total_issues += 1
                    text = (f"  {icon}  {chk['label']}  —  "
                            f"current: {chk['actual'] or '(not set)'}  →  required: {chk['required']}\n"
                            f"        Fix in MEmu: {chk['hint']}")
                else:
                    text = f"  {icon}  {chk['label']}"

                ctk.CTkLabel(scroll, text=text, font=("Segoe UI", 11),
                             text_color=color, anchor="w", justify="left",
                             wraplength=580).pack(fill="x", padx=8, pady=1)

        # Bottom buttons
        btn_row = ctk.CTkFrame(win, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=14)

        ctk.CTkButton(btn_row, text="Close", width=100,
                      fg_color=C["card"], hover_color=C["nav_sel"],
                      border_width=1, border_color=C["border"],
                      command=win.destroy).pack(side="right", padx=(6, 0))

        if total_issues > 0:
            def do_fix():
                fixed_total = 0
                for farm_name, cli_index, config_path, checks in farm_results:
                    if not config_path:
                        continue
                    issues = [c for c in checks if not c["ok"]]
                    if not issues:
                        continue
                    # Re-check MEmu is still closed before writing
                    if is_memu_running():
                        messagebox.showwarning(
                            "MEmu Opened",
                            "MEmu was opened while this dialog was open. "
                            "Please close it and try again.",
                            parent=win,
                        )
                        return
                    n = apply_memu_fixes(config_path, issues)
                    fixed_total += n
                    self._log(
                        f"[Settings Fix] {farm_name}: fixed {n} setting(s)", "success")

                messagebox.showinfo(
                    "Done",
                    f"Fixed {fixed_total} setting(s) across {len(farm_results)} farm(s).\n\n"
                    "Start MEmu for the changes to take effect.",
                    parent=win,
                )
                win.destroy()

            ctk.CTkButton(
                btn_row,
                text=f"⚡  Fix {total_issues} Issue(s) Automatically",
                fg_color=C["accent"], hover_color=C["accent2"],
                command=do_fix,
            ).pack(side="right", padx=(6, 0))
        else:
            ctk.CTkLabel(btn_row, text="✓  All settings are correct!",
                         font=("Segoe UI", 13, "bold"),
                         text_color=C.get("success", "#4caf50")).pack(side="right")

    # ══════════════════════════════════════════════════════════════════════
    # PAGE: Farm Settings
    # ══════════════════════════════════════════════════════════════════════

    def _build_page_farm_settings(self):
        pg = self.pages["farm_settings"]
        hdr = self._page_header(pg, "⚙  Farm Settings",
                                  "Configure each emulator instance and its task sequence.")
        ctrl = ctk.CTkFrame(hdr, fg_color="transparent")
        ctrl.pack(side="right", pady=10, padx=12)
        self._btn(ctrl, "＋ ADD FARM",    self._add_farm,       C["accent"]).pack(side="left", padx=4)
        self._btn(ctrl, "BATCH SETTINGS", self._batch_settings).pack(side="left", padx=4)

        body = ctk.CTkFrame(pg, fg_color="transparent")
        body.pack(fill="both", expand=True)

        list_panel = ctk.CTkFrame(body, fg_color=C["panel"], corner_radius=0, width=300)
        list_panel.pack(side="left", fill="y")
        list_panel.pack_propagate(False)

        ctk.CTkLabel(list_panel, text="INSTANCES", font=FT2,
                     text_color=C["accent"]).pack(anchor="w", padx=14, pady=(14, 8))

        self.farm_list_scroll = ctk.CTkScrollableFrame(list_panel, fg_color="transparent")
        self.farm_list_scroll.pack(fill="both", expand=True, padx=8)

        self.farm_detail_panel = ctk.CTkFrame(body, fg_color=C["bg"], corner_radius=0)
        self.farm_detail_panel.pack(side="left", fill="both", expand=True)

        self._rebuild_farm_list()
        if self.farms:
            self._show_farm_detail(0)

    def _rebuild_farm_list(self):
        for w in self.farm_list_scroll.winfo_children():
            w.destroy()
        for i, farm in enumerate(self.farms):
            self._farm_list_row(i, farm)

    def _farm_list_row(self, idx: int, farm: dict):
        active = (idx == self._active_farm_idx)
        row = ctk.CTkFrame(
            self.farm_list_scroll,
            fg_color=C["accent_dim"] if active else C["card"],
            corner_radius=6, border_width=1,
            border_color=C["accent"] if active else C["border"]
        )
        row.pack(fill="x", pady=3)

        left = ctk.CTkFrame(row, fg_color="transparent")
        left.pack(side="left", padx=10, pady=8, fill="x", expand=True)

        ctk.CTkLabel(left,
            text=f" {farm['emu_index']:02d} ",
            font=("Consolas", 11, "bold"),
            text_color=C["accent"], fg_color=C["accent_dim"], corner_radius=4
        ).pack(side="left", padx=(0, 8))

        info = ctk.CTkFrame(left, fg_color="transparent")
        info.pack(side="left")
        ctk.CTkLabel(info, text=farm["name"], font=FB,
                     text_color=C["text"]).pack(anchor="w")
        ctk.CTkLabel(info, text=f"Emu ID: {farm['emu_index']}",
                     font=FSM, text_color=C["text3"]).pack(anchor="w")

        right = ctk.CTkFrame(row, fg_color="transparent")
        right.pack(side="right", padx=10, pady=8)

        tog_var = ctk.BooleanVar(value=farm.get("enabled", True))
        ctk.CTkSwitch(right, text="", variable=tog_var, width=46,
                       progress_color=C["accent"], button_color=C["white"],
                       command=lambda v=tog_var, f=farm: self._toggle_farm(f, v)
                       ).pack(side="left", padx=(0, 4))

        ctk.CTkButton(right, text="⚙", width=28, height=28,
                      font=("Segoe UI", 12), fg_color="transparent",
                      text_color=C["text3"], hover_color=C["border"],
                      command=lambda i=idx: self._show_farm_detail(i)
                      ).pack(side="left", padx=2)

        ctk.CTkButton(right, text="🗑", width=28, height=28,
                      font=("Segoe UI", 12), fg_color="transparent",
                      text_color=C["text3"], hover_color=C["red_dim"],
                      command=lambda i=idx: self._delete_farm(i)
                      ).pack(side="left", padx=2)

        row.bind("<Button-1>", lambda e, i=idx: self._show_farm_detail(i))
        left.bind("<Button-1>", lambda e, i=idx: self._show_farm_detail(i))
        info.bind("<Button-1>", lambda e, i=idx: self._show_farm_detail(i))

    def _show_farm_detail(self, idx: int):
        self._active_farm_idx = idx
        self._rebuild_farm_list()

        for w in self.farm_detail_panel.winfo_children():
            w.destroy()

        farm = self.farms[idx]

        # Header
        dh = ctk.CTkFrame(self.farm_detail_panel, fg_color=C["panel"],
                           corner_radius=0, height=52)
        dh.pack(fill="x")
        dh.pack_propagate(False)
        ctk.CTkLabel(dh, text=f"⚙  {farm['name']}", font=FT2,
                     text_color=C["text"]).pack(side="left", padx=16, pady=12)
        rhdr = ctk.CTkFrame(dh, fg_color="transparent")
        rhdr.pack(side="right", padx=12)
        self._btn(rhdr, "✏ Rename", lambda: self._rename_farm(idx)).pack(side="left", padx=4)

        # Meta bar
        meta = ctk.CTkFrame(self.farm_detail_panel, fg_color=C["panel2"],
                             corner_radius=0, height=40)
        meta.pack(fill="x")
        meta.pack_propagate(False)
        for label, val in [("Name:", farm["name"]),
                           ("Emu Index:", str(farm["emu_index"])),
                           ("Port:", str(farm["port"]))]:
            ctk.CTkLabel(meta, text=label, font=FSM,
                         text_color=C["text3"]).pack(side="left", padx=(14, 2), pady=10)
            ctk.CTkLabel(meta, text=val, font=("Consolas", 10, "bold"),
                         text_color=C["accent"]).pack(side="left", padx=(0, 16), pady=10)

        # Scrollable task categories
        scroll = ctk.CTkScrollableFrame(self.farm_detail_panel, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16, pady=10)

        # Bottom bar
        bot_bar = ctk.CTkFrame(self.farm_detail_panel, fg_color=C["panel"],
                                corner_radius=0, height=52)
        bot_bar.pack(fill="x", side="bottom")
        bot_bar.pack_propagate(False)
        self._btn(bot_bar, "COPY",  lambda: self._copy_farm(idx)).pack(side="left", padx=10, pady=10)
        self._btn(bot_bar, "PASTE", lambda: self._paste_farm(idx)).pack(side="left", padx=4, pady=10)
        self._btn(bot_bar, "💾 SAVE", lambda: self._save_farm(idx),
                  C["accent"]).pack(side="right", padx=10, pady=10)

        # Build categories in user-defined order (drag-and-drop persisted)
        farm_key = f"farm_{idx}"
        if farm_key not in self._expanded_cats:
            self._expanded_cats[farm_key] = {}

        self._farm_widget_refs = {}
        self._cat_frames = {}

        order = farm.get("task_cat_order",
                          [c["key"] for c in TASK_CATEGORIES])
        cat_map = {c["key"]: c for c in TASK_CATEGORIES}
        ordered_cats = [cat_map[k] for k in order if k in cat_map]
        # Append any categories not yet in the saved order
        for c in TASK_CATEGORIES:
            if c["key"] not in order:
                ordered_cats.append(c)

        for cat in ordered_cats:
            self._build_cat_section(scroll, farm, idx, cat, farm_key)

    def _build_cat_section(self, parent, farm, farm_idx, cat, farm_key):
        cat_key = cat["key"]
        expanded = self._expanded_cats[farm_key].get(cat_key, False)

        outer = ctk.CTkFrame(parent, fg_color=C["panel"], corner_radius=8,
                              border_width=1, border_color=C["border"])
        outer.pack(fill="x", pady=4)
        self._cat_frames[cat_key] = outer  # store for drop detection

        # Header row
        hdr = ctk.CTkFrame(outer, fg_color="transparent", height=44)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        drag_lbl = ctk.CTkLabel(hdr, text="⠿", font=("Segoe UI", 14),
                                 text_color=C["muted"], cursor="fleur")
        drag_lbl.pack(side="left", padx=(10, 4))
        drag_lbl.bind("<ButtonPress-1>",
                      lambda e, ck=cat_key: self._cat_drag_start(e, ck))
        drag_lbl.bind("<B1-Motion>", self._cat_drag_motion)
        drag_lbl.bind("<ButtonRelease-1>",
                      lambda e, fi=farm_idx: self._cat_drag_end(e, fi))
        ctk.CTkLabel(hdr, text=f"{cat['icon']}  {cat['label']}",
                     font=FB, text_color=C["text"]).pack(side="left", padx=4)

        rhdr = ctk.CTkFrame(hdr, fg_color="transparent")
        rhdr.pack(side="right", padx=10)
        ctk.CTkLabel(rhdr, text="⚙", font=("Segoe UI", 13),
                     text_color=C["accent"]).pack(side="left", padx=6)
        expand_lbl = ctk.CTkLabel(rhdr, text="∧" if expanded else "∨",
                                   font=("Segoe UI", 14), text_color=C["text3"])
        expand_lbl.pack(side="left")

        # Content
        content = ctk.CTkFrame(outer, fg_color=C["panel2"], corner_radius=0)
        if expanded:
            content.pack(fill="x")

        farm_tasks = farm.get("tasks", {}).get(cat_key, {})
        widget_refs = {}

        for setting in cat["settings"]:
            skey = setting["key"]
            sval = farm_tasks.get(skey, setting["default"])

            srow = ctk.CTkFrame(content, fg_color="transparent", height=44)
            srow.pack(fill="x", padx=16, pady=1)
            srow.pack_propagate(False)

            ctk.CTkLabel(srow, text=setting["label"], font=FT,
                         text_color=C["text2"]).pack(side="left", pady=8)

            if setting["type"] == "toggle":
                var = ctk.BooleanVar(value=bool(sval))
                ctk.CTkSwitch(srow, text="", variable=var, width=46,
                               progress_color=C["accent"], button_color=C["white"]
                               ).pack(side="right", pady=8)
                widget_refs[skey] = ("toggle", var)

            elif setting["type"] == "select":
                var = ctk.StringVar(value=str(sval))
                ctk.CTkOptionMenu(srow, values=setting["options"], variable=var,
                                   width=130, fg_color=C["card"],
                                   button_color=C["border"], text_color=C["text"],
                                   dropdown_fg_color=C["panel2"]
                                   ).pack(side="right", pady=6)
                widget_refs[skey] = ("select", var)

            elif setting["type"] == "number":
                var = ctk.StringVar(value=str(sval))
                ctk.CTkEntry(srow, textvariable=var, width=80,
                              fg_color=C["card"], border_color=C["border"],
                              text_color=C["text"], font=FM
                              ).pack(side="right", pady=6)
                widget_refs[skey] = ("number", var)

            elif setting["type"] == "text":
                var = ctk.StringVar(value=str(sval))
                max_len = setting.get("max_length", 100)
                ph      = setting.get("placeholder", "")
                vcmd    = (srow.register(lambda v, ml=max_len: len(v) <= ml), "%P")
                ctk.CTkEntry(srow, textvariable=var, width=80,
                              fg_color=C["card"], border_color=C["border"],
                              text_color=C["text"], font=FM,
                              validate="key", validatecommand=vcmd,
                              placeholder_text=ph,
                              ).pack(side="right", pady=6)
                widget_refs[skey] = ("text", var)

            elif setting["type"] == "spinner":
                s_min = setting.get("min", 0)
                s_max = setting.get("max", 999)
                var = ctk.IntVar(value=int(sval))
                spin_frame = ctk.CTkFrame(srow, fg_color="transparent")
                spin_frame.pack(side="right", pady=6)
                def _dec(v=var, lo=s_min):
                    v.set(max(lo, v.get() - 1))
                def _inc(v=var, hi=s_max):
                    v.set(min(hi, v.get() + 1))
                ctk.CTkButton(spin_frame, text="−", width=30, height=28,
                               fg_color=C["accent"], hover_color=C["accent2"],
                               text_color=C["bg"], font=FB,
                               command=_dec).pack(side="left")
                ctk.CTkLabel(spin_frame, textvariable=var, width=40,
                              font=FM, text_color=C["text"],
                              fg_color=C["card"], anchor="center"
                              ).pack(side="left", padx=2)
                ctk.CTkButton(spin_frame, text="+", width=30, height=28,
                               fg_color=C["accent"], hover_color=C["accent2"],
                               text_color=C["bg"], font=FB,
                               command=_inc).pack(side="left")
                widget_refs[skey] = ("spinner", var)

            ctk.CTkFrame(content, height=1, fg_color=C["border"]).pack(fill="x", padx=16)

        self._farm_widget_refs[cat_key] = widget_refs

        def toggle_expand(c=content, ck=cat_key, el=expand_lbl, fk=farm_key):
            currently = self._expanded_cats[fk].get(ck, False)
            self._expanded_cats[fk][ck] = not currently
            if not currently:
                c.pack(fill="x")
                el.configure(text="∧")
            else:
                c.pack_forget()
                el.configure(text="∨")

        hdr.bind("<Button-1>", lambda e, fn=toggle_expand: fn())
        expand_lbl.bind("<Button-1>", lambda e, fn=toggle_expand: fn())

    def _save_farm(self, idx: int):
        farm = self.farms[idx]
        for cat_key, refs in self._farm_widget_refs.items():
            if cat_key not in farm["tasks"]:
                farm["tasks"][cat_key] = {}
            for skey, (stype, var) in refs.items():
                val = var.get()
                if stype == "number":
                    try:
                        val = float(val) if "." in str(val) else int(val)
                    except ValueError:
                        pass
                elif stype == "spinner":
                    val = int(val)
                farm["tasks"][cat_key][skey] = val
        self._save_data()
        self._log(f"Saved: {farm['name']}", "success")

    def _copy_farm(self, idx: int):
        import copy
        self._clipboard_farm = copy.deepcopy(self.farms[idx])
        self._log(f"Copied settings from: {self.farms[idx]['name']}")

    def _paste_farm(self, idx: int):
        if not self._clipboard_farm:
            messagebox.showinfo("Paste", "Nothing copied yet.")
            return
        import copy
        paste = copy.deepcopy(self._clipboard_farm)
        paste["name"] = self.farms[idx]["name"]
        paste["emu_index"] = self.farms[idx]["emu_index"]
        paste["port"] = self.farms[idx]["port"]
        self.farms[idx] = paste
        self._save_data()
        self._show_farm_detail(idx)
        self._log(f"Pasted settings to: {self.farms[idx]['name']}", "success")

    def _toggle_farm(self, farm: dict, var: ctk.BooleanVar):
        farm["enabled"] = var.get()
        self._save_data()

    def _add_farm(self):
        next_idx = max((f["emu_index"] for f in self.farms), default=0) + 1
        emu_type = self.bot_settings.get("emulator", "MEmu")
        self.farms.append(new_farm(next_idx, emulator_type=emu_type))
        self._save_data()
        self._rebuild_farm_list()
        self._show_farm_detail(len(self.farms) - 1)
        self._rebuild_run_list()

    def _delete_farm(self, idx: int):
        if len(self.farms) <= 1:
            messagebox.showwarning("Delete", "Cannot delete the last farm.")
            return
        if messagebox.askyesno("Delete", f"Delete '{self.farms[idx]['name']}'?"):
            self.farms.pop(idx)
            self._active_farm_idx = max(0, idx - 1)
            self._save_data()
            self._rebuild_farm_list()
            self._show_farm_detail(self._active_farm_idx)
            self._rebuild_run_list()

    def _rename_farm(self, idx: int):
        name = simpledialog.askstring("Rename", "New name:",
                                       initialvalue=self.farms[idx]["name"])
        if name:
            self.farms[idx]["name"] = name
            self._save_data()
            self._rebuild_farm_list()
            self._show_farm_detail(idx)

    def _batch_settings(self):
        messagebox.showinfo("Batch Settings",
                            "Use Copy → Paste on each farm to apply one farm's config to others.")

    # ══════════════════════════════════════════════════════════════════════
    # PAGE: Farm Stats
    # ══════════════════════════════════════════════════════════════════════

    # Session Overview table columns (kept in one place so header + rows align).
    _STATS_COLUMNS = ["Farm", "Emu ID", "Status", "Runtime", "Actions",
                      "Success %", "Tasks", "Shielded", "FP Chests", "Server Time", "Local Time"]
    _STATS_COL_W = 120

    def _build_page_farm_stats(self):
        pg = self.pages["farm_stats"]
        self._page_header(pg, "📊  Farm Stats",
                           "Session performance across all instances.")

        scroll = ctk.CTkScrollableFrame(pg, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16, pady=8)

        card = self._card(scroll, "Session Overview")

        # Horizontally scrollable table so columns can keep being added.
        table_h = min(38 * (len(self.farms) + 1) + 16, 620)
        self._stats_hscroll = ctk.CTkScrollableFrame(
            card, orientation="horizontal", fg_color="transparent", height=table_h)
        self._stats_hscroll.pack(fill="x", expand=False)

        hrow = ctk.CTkFrame(self._stats_hscroll, fg_color=C["panel2"], corner_radius=4)
        hrow.pack(anchor="w", pady=(0, 4))
        for col in self._STATS_COLUMNS:
            ctk.CTkLabel(hrow, text=col, font=FB,
                         text_color=C["accent"], width=self._STATS_COL_W).pack(
                             side="left", padx=6, pady=6)

        self.stats_rows_frame = ctk.CTkFrame(self._stats_hscroll, fg_color="transparent")
        self.stats_rows_frame.pack(anchor="w")
        self._refresh_stats_table()

        self._btn(scroll, "⟳ Refresh", self._refresh_stats_table,
                  C["accent"]).pack(anchor="e", pady=8)

    def _read_time_brief(self, filename):
        """Compact 'MM-DD HH:MM:SS' for a logs/<time>.json file, or '—'."""
        import json as _json
        from pathlib import Path as _Path
        try:
            data = _json.loads(_Path(f"logs/{filename}").read_text(encoding="utf-8"))
            date = data.get("date", "")
            t = data.get("time", "")
            parts = date.split("-")
            short_date = "-".join(parts[1:]) if len(parts) == 3 else date
            return f"{short_date} {t}".strip() or "—"
        except Exception:
            return "—"

    def _shielded_status(self, farm, shield_state):
        """'✓' if the farm's recorded shield is still active, else '✗'."""
        from datetime import datetime as _dt
        entry = shield_state.get(str(farm.get("port", "")))
        try:
            if entry and _dt.now() < _dt.fromisoformat(entry["expires_at"]):
                return "✓"
        except Exception:
            pass
        return "✗"

    _FP_EVENT_LABELS = {
        "hero_progression": "Hero Progression",
        "army_expansion":   "Army Expansion",
        "age_of_science":   "Age of Science",
        "mod_vehicle":      "Mod Vehicle",
        "shelter_upgrade":  "Shelter Upgrade",
    }

    def _fp_chest_status(self, farm, fp_chest_progress):
        """Most recently updated FP event's chest progress for this farm, e.g. 'Age of Science 2/3'."""
        from datetime import datetime as _dt
        port = str(farm.get("port", ""))
        best = None
        for entry in fp_chest_progress.values():
            if str(entry.get("port", "")) != port:
                continue
            if best is None or entry.get("updated_at", "") > best.get("updated_at", ""):
                best = entry
        if not best:
            return "—"
        label = self._FP_EVENT_LABELS.get(best.get("event", ""), best.get("event", "?"))
        return f"{label} {best.get('claimed', 0)}/{best.get('total', 0)}"

    def _refresh_stats_table(self):
        import json as _json
        from pathlib import Path as _Path
        for w in self.stats_rows_frame.winfo_children():
            w.destroy()
        # Server time is global to the game server; local time is per-device.
        # Until per-farm capture is wired up, show the latest recorded values.
        server_t = self._read_time_brief("server_time.json")
        local_t  = self._read_time_brief("local_time.json")
        shield_state = {}
        try:
            shield_state = _json.loads(_Path("logs/shield_state.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        fp_chest_progress = {}
        try:
            fp_chest_progress = _json.loads(_Path("logs/fp_chest_progress.json").read_text(encoding="utf-8"))
        except Exception:
            pass
        for farm in self.farms:
            engine = self.engines.get(farm["emu_index"])
            row = ctk.CTkFrame(self.stats_rows_frame, fg_color=C["card"],
                                corner_radius=4, border_width=1, border_color=C["border"])
            row.pack(anchor="w", pady=2)
            vals = [
                farm["name"],
                str(farm["emu_index"]),
                engine.state.value if engine else "idle",
                f"{engine.stats.runtime_seconds:.0f}s" if engine else "—",
                f"{engine.stats.actions_succeeded}/{engine.stats.actions_run}" if engine else "—",
                f"{engine.stats.success_rate:.0f}%" if engine else "—",
                str(engine.stats.tasks_completed) if engine else "—",
                self._shielded_status(farm, shield_state),
                self._fp_chest_status(farm, fp_chest_progress),
                server_t,
                local_t,
            ]
            for v in vals:
                ctk.CTkLabel(row, text=v, font=FM,
                             text_color=C["text2"], width=self._STATS_COL_W).pack(
                                 side="left", padx=6, pady=6)

    # ══════════════════════════════════════════════════════════════════════
    # PAGE: Restore / Backup
    # ══════════════════════════════════════════════════════════════════════

    def _build_page_restore_backup(self):
        pg = self.pages["restore_backup"]
        self._page_header(pg, "💾  Restore / Backup",
                           "Save and restore your farm configurations.")

        scroll = ctk.CTkScrollableFrame(pg, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16, pady=8)

        card = self._card(scroll, "Backup")
        self._action_row(card, "Export all farm + bot settings to a JSON file",
                         "📤 Export All", self._export_backup)
        self._action_row(card, "Export bot settings only",
                         "📤 Export Bot Settings", self._export_bot_settings)

        card2 = self._card(scroll, "Restore")
        self._action_row(card2, "Import farm settings from a JSON backup",
                         "📥 Import", self._import_backup)
        self._action_row(card2, "Reset all farms to factory defaults",
                         "🔄 Reset All Farms", self._reset_farms)

    def _export_backup(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".json", filetypes=[("JSON", "*.json")],
            initialfile=f"lastz_backup_{datetime.now().strftime('%Y%m%d')}.json")
        if path:
            with open(path, "w") as f:
                json.dump({"farms": self.farms, "bot_settings": self.bot_settings}, f, indent=2)
            self._log(f"Backup exported → {path}", "success")

    def _export_bot_settings(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".json", filetypes=[("JSON", "*.json")],
            initialfile="bot_settings.json")
        if path:
            with open(path, "w") as f:
                json.dump(self.bot_settings, f, indent=2)
            self._log(f"Bot settings exported → {path}", "success")

    def _import_backup(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self.farms = data.get("farms", self.farms)
                self.bot_settings = {**self._default_bot_settings(),
                                     **data.get("bot_settings", {})}
                self._save_data()
                self._rebuild_farm_list()
                self._rebuild_run_list()
                if self.farms:
                    self._show_farm_detail(0)
                self._log(f"Imported from {Path(path).name}", "success")
            except Exception as e:
                messagebox.showerror("Import Error", str(e))

    def _reset_farms(self):
        if messagebox.askyesno("Reset", "Reset ALL farms to defaults? Cannot be undone."):
            self.farms = [new_farm(1)]
            self._save_data()
            self._rebuild_farm_list()
            self._rebuild_run_list()
            self._show_farm_detail(0)
            self._log("All farms reset.", "warn")

    # ══════════════════════════════════════════════════════════════════════
    # Bot Engine Control
    # ══════════════════════════════════════════════════════════════════════

    def _make_launcher(self, log_callback) -> "EmulatorLauncher":
        """Build an EmulatorLauncher from current bot settings."""
        emu_type     = self.bot_settings.get("emulator", "MEmu")
        emu_path     = self.bot_settings.get("emulator_path", r"C:\Program Files\Microvirt\MEmu")
        boot_timeout = int(float(self.bot_settings.get("emulator_boot_timeout", 180)))
        game_wait    = int(float(self.bot_settings.get("game_load_wait", 20)))
        try:
            import json, sys as _sys
            _base = _sys._MEIPASS if getattr(_sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
            with open(os.path.join(_base, "config.json"), encoding="utf-8") as _f:
                _cfg = json.load(_f)
            adb_path = _cfg.get("emulator", {}).get("adb_path", "adb")
        except Exception:
            adb_path = "adb"
        return EmulatorLauncher(
            emulator_type=emu_type,
            install_path=emu_path,
            adb_path=adb_path,
            package=LASTZ_PKG,
            activity=LASTZ_ACT,
            log_callback=log_callback,
            boot_timeout=boot_timeout,
            game_timeout=game_wait,
        )

    def _connect_farm(self, farm: dict):
        if not BOT_AVAILABLE:
            messagebox.showerror("Error", f"Bot modules missing:\n{IMPORT_ERROR}")
            return

        emu_type = self.bot_settings.get("emulator", "MEmu")
        idx   = farm["emu_index"] - 1   # GUI is 1-based, emulator is 0-based
        port  = farm["port"]
        name  = farm["name"]
        self._log(f"Launching {name} ({emu_type} index {idx}, port {port})...", "accent")

        def do():
            try:
                # Step 1 — launch emulator instance + Last Z
                def launch_log(msg, level="info"):
                    self.after(0, lambda m=msg, l=level: self._log(m, l))

                post_wait = int(float(self.bot_settings.get("post_launch_wait", 5)))

                launcher = self._make_launcher(launch_log)
                ok = launcher.launch_and_connect(index=idx, wait_for_game=True)
                if ok and post_wait > 0:
                    self.after(0, lambda s=post_wait: self._log(
                        f"  ⏱ Post-launch wait {s}s for game to settle...", "info"))
                    import time as _time
                    _time.sleep(post_wait)
                if not ok:
                    self.after(0, lambda: self._log(
                        f"✗ {name} failed to launch", "error"))
                    self.after(0, self._check_timer_stop)
                    return

                # Step 2 — connect bot engine to the now-running instance
                engine = BotEngine("config.json")
                engine.config["emulator"]["ports"] = [port]
                engine.config["emulator"]["type"]  = emu_type
                engine.on_log = lambda m: self.after(0, lambda msg=m: self._log(msg))
                engine.on_state_change = lambda s: self.after(0, self._refresh_stats_table)
                engine.on_stats_update = lambda s: self.after(0, self._refresh_stats_table)

                # Reuse the already-connected bot from launcher
                launched_bot = launcher.get_bot(idx)
                if launched_bot:
                    from vision import VisionEngine
                    from action_executor import ActionExecutor
                    engine.bot     = launched_bot
                    # Enforce portrait orientation first
                    if launched_bot.info and launched_bot.info.screen_width > launched_bot.info.screen_height:
                        self.after(0, lambda: self._log("Screen is landscape — forcing portrait...", "info"))
                        launched_bot.enforce_portrait()
                    # Enforce expected resolution
                    exp_w = engine.config["emulator"].get("expected_width", 540)
                    exp_h = engine.config["emulator"].get("expected_height", 960)
                    if launched_bot.info and (launched_bot.info.screen_width != exp_w or launched_bot.info.screen_height != exp_h):
                        self.after(0, lambda w=exp_w, h=exp_h, cw=launched_bot.info.screen_width, ch=launched_bot.info.screen_height: self._log(
                            f"Resolution mismatch ({cw}x{ch}) — enforcing {w}x{h}...", "info"))
                        launched_bot.enforce_resolution(exp_w, exp_h)
                    engine.vision  = VisionEngine(
                        confidence_threshold=float(self.bot_settings.get("vision_confidence", 0.8)))
                    engine.executor = ActionExecutor(
                        bot=launched_bot,
                        vision=engine.vision,
                        template_dir=str(get_resource_dir() / self.bot_settings.get("template_dir", "templates")),
                        log_callback=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                        emulator_type=emu_type,
                    )
                    self.engines[farm["emu_index"]] = engine
                    self.after(0, lambda: self._log(
                        f"✓ {name} ready — Last Z is open", "success"))
                else:
                    # fallback: connect normally
                    if engine.connect():
                        self.engines[farm["emu_index"]] = engine
                        self.after(0, lambda: self._log(
                            f"✓ {name} connected", "success"))
                    else:
                        self.after(0, lambda: self._log(
                            f"✗ {name} ADB connect failed", "error"))

            except Exception as e:
                self.after(0, lambda err=e: self._log(f"Error: {err}", "error"))

        threading.Thread(target=do, daemon=True).start()

    def _try_arrange_memu_windows(self, lock_timeout: float = 15.0):
        """Arrange emulator windows, but never let a wedged arrange (e.g. a frozen
        emulator window) block other farm threads forever on the shared lock."""
        if self._arrange_lock.acquire(timeout=lock_timeout):
            try:
                self._arrange_memu_windows()
            finally:
                self._arrange_lock.release()
        else:
            self.after(0, lambda: self._log(
                f"  ⚠ arrange: skipped — window-arrange lock busy >{lock_timeout:.0f}s "
                f"(a frozen emulator window may be stuck responding)", "warn"))

    @staticmethod
    def _win_text_safe(user32, hwnd, timeout_ms: int = 250):
        """GetWindowText that aborts instead of blocking if the target window's
        message loop is hung (e.g. a frozen emulator guest). Returns None on timeout."""
        import ctypes
        SMTO_ABORTIFHUNG  = 0x0002
        WM_GETTEXTLENGTH  = 0x000E
        WM_GETTEXT        = 0x000D

        # Explicit argtypes required: without them ctypes guesses the LPARAM type
        # from the Python arg it's handed, and a raw pointer int from
        # ctypes.addressof() on a 64-bit build overflows the guessed 32-bit type.
        # Root-caused live 2026-10-12 (gui_20261012.log, 21:46:38 — "25 window(s)
        # errored during enumeration (argument 4: OverflowError: int too long to
        # convert)"): this fired for 25 windows in one _arrange_memu_windows pass
        # right after the Christ farm's 40-min timeout force-killed it, and the
        # whole GUI process went silent immediately after and stayed dead for 5+
        # days with nothing to notice or restart it. The 2026-09-28 fix only
        # caught the *symptom* (the exception escaping the ctypes callback) —
        # this is the actual cause of that exception, independently reproduced
        # and fixed the same way in run_and_record.py's ensure_window_restored()
        # on 2026-10-05. c_void_p accepts both an int address and a ctypes
        # buffer/array directly, so passing buf itself below (not its address)
        # avoids the overflow entirely rather than relying on argtypes alone.
        user32.SendMessageTimeoutW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

        result = ctypes.c_size_t(0)
        ok = user32.SendMessageTimeoutW(hwnd, WM_GETTEXTLENGTH, None, None,
                                         SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
        if not ok:
            return None
        length = result.value
        if length == 0:
            return ""
        if length > 8192:
            # A non-standard window (an emulator overlay/compositor window, not a
            # real titled control) can hand back a garbage huge value here instead
            # of a real character count — no real window title is anywhere close
            # to this long. Root-caused live 2026-09-28: an unclamped length blew
            # past ctypes' internal allocation limit, raising ArgumentError INSIDE
            # this EnumWindows callback. Exceptions can't propagate normally out of
            # a ctypes callback (undefined behavior, not a clean catchable error) —
            # that's what wedged the whole multi-farm run overnight instead of just
            # failing one arrange pass. Treat it the same as a hung window.
            return None
        buf = ctypes.create_unicode_buffer(length + 1)
        ok = user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, length + 1, buf,
                                         SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
        if not ok:
            return None
        return buf.value

    def _arrange_memu_windows(self):
        """Tile all visible emulator windows left-to-right across the screen.
        One window → right half. Two+ → equal columns from left to right."""
        import ctypes
        import subprocess

        user32   = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        emu_type     = self.bot_settings.get("emulator", "MEmu")
        process_name = get_profile(emu_type)["process_name"]

        # Find emulator PIDs via tasklist (reliable regardless of window title)
        try:
            result = subprocess.run(
                ['tasklist', '/FI', f'IMAGENAME eq {process_name}', '/FO', 'CSV', '/NH'],
                capture_output=True, text=True, timeout=5,
            )
            memu_pids = set()
            for line in result.stdout.strip().splitlines():
                parts = line.strip('"').split('","')
                if len(parts) >= 2:
                    try:
                        memu_pids.add(int(parts[1]))
                    except ValueError:
                        pass
        except Exception as e:
            self.after(0, lambda: self._log(f"  ⚠ arrange: could not list {process_name} PIDs: {e}", "warn"))
            return

        if not memu_pids:
            self.after(0, lambda: self._log(f"  ℹ arrange: no {process_name} processes found", "info"))
            return

        # Enumerate all top-level windows and collect those belonging to emulator PIDs
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_size_t, ctypes.c_size_t)
        found = []
        hung = []

        errored = []

        def _cb(hwnd, _):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                # GetWindowText* sends WM_GETTEXT to the target window and blocks until
                # it responds — a frozen emulator guest never responds, so use the
                # timeout-bounded variant instead of hanging the whole arrange step.
                title = self._win_text_safe(user32, hwnd)
                if title is None:
                    hung.append(hwnd)
                    return True
                # Skip windows with no title (background/child windows)
                if title == "":
                    return True
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in memu_pids:
                    # Only include top-level windows (no owner)
                    if user32.GetWindow(hwnd, 4) == 0:  # GW_OWNER = 4
                        found.append((title, pid.value, hwnd))
                return True
            except Exception as e:
                # A Python exception can't propagate normally out of a ctypes
                # callback — it's undefined behavior on the C side rather than a
                # clean catchable error, and root-caused live 2026-09-28 as what
                # wedged the whole multi-farm run overnight from a single bad
                # window instead of just failing this one arrange pass. Whatever
                # goes wrong here, always return normally so EnumWindows keeps
                # going and the exception never crosses that boundary.
                errored.append((hwnd, e))
                return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)

        if errored:
            self.after(0, lambda n=len(errored), e=errored[0][1]: self._log(
                f"  ⚠ arrange: {n} window(s) errored during enumeration (e.g. {e}) — skipped", "warn"))

        if hung:
            self.after(0, lambda n=len(hung): self._log(
                f"  ⚠ arrange: {n} window(s) unresponsive (frozen emulator?) — skipped", "warn"))

        if not found:
            self.after(0, lambda: self._log(f"  ℹ arrange: {emu_type} running but no top-level window found yet", "info"))
            return

        # Sort by PID for consistent left-to-right ordering
        found.sort(key=lambda x: x[1])
        SW_RESTORE = 9

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        def get_size(hwnd):
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            return r.right - r.left, r.bottom - r.top

        # Stack emulator windows left-to-right at y=0 without resizing
        x_offset = 0
        for _, _, hwnd in found:
            user32.ShowWindow(hwnd, SW_RESTORE)
            w, h = get_size(hwnd)
            user32.MoveWindow(hwnd, x_offset, 0, w, h, True)
            x_offset += w

        # Move the bot GUI to the right of all emulator windows
        bot_hwnd = user32.FindWindowW(None, "LAST Z BOT")
        if bot_hwnd:
            bw, bh = get_size(bot_hwnd)
            user32.ShowWindow(bot_hwnd, SW_RESTORE)
            user32.MoveWindow(bot_hwnd, x_offset, 0, bw, bh, True)

        n = len(found)
        self.after(0, lambda count=n, et=emu_type: self._log(
            f"  📐 Arranged {count} {et} window(s) left-to-right, bot GUI to the right", "info"))

    def _run_update_check(self, executor, engine, tasks_dir):
        """Run update_detected.json (game update via the Play Store) after a launch."""
        upd_file = tasks_dir / "update_detected.json"
        if not upd_file.exists():
            return
        try:
            with open(upd_file, encoding="utf-8") as f:
                data = json.load(f)
            actions = data.get("actions", []) if isinstance(data, dict) else data
            self.after(0, lambda: self._log("  ▶ Checking for game update...", "info"))
            for act in actions:
                if engine._stop_event.is_set():
                    return
                executor.execute(act)
        except Exception as e:
            self.after(0, lambda err=e: self._log(f"  ⚠ Update check error: {err}", "warn"))

    def _start_farm(self, farm: dict, _semaphore=None, shield_only=False, test_mode=False):
        """
        Launch emulator, open Last Z, then start tasks — all in one click.

        shield_only=True is the pre-buster window pass: pre-steps are limited
        to the update check + startup dismiss, only the Shield task runs,
        test_mode=True (only meaningful alongside shield_only) marks the
        executor so skip_unless_enemy_buster_day treats it as the real
        pre-buster window regardless of actual server day/time — otherwise a
        manually-triggered test never gets past that gate outside the real
        10-minute window.
        maintenance is skipped, and completion resumes the paused cycle
        countdown instead of resetting it.
        """
        if not BOT_AVAILABLE:
            messagebox.showerror("Error", f"Bot modules missing:\n{IMPORT_ERROR}")
            return

        # Auto-save current UI widget values so spinner/toggle changes apply without a manual Save.
        # Only save if _farm_widget_refs belongs to this farm — if the user was viewing a different
        # farm in the detail panel, _farm_widget_refs holds that other farm's widgets and writing
        # them here would overwrite this farm's settings with the wrong values.
        try:
            farm_idx = self.farms.index(farm)
            if (getattr(self, "_farm_widget_refs", None)
                    and getattr(self, "_active_farm_idx", None) == farm_idx):
                self._save_farm(farm_idx)
        except (ValueError, Exception):
            pass

        emu_type = self.bot_settings.get("emulator", "MEmu")
        name = farm["name"]
        idx  = farm["emu_index"] - 1   # GUI 1-based → emulator 0-based
        port = index_to_port(idx, emu_type)
        farm["port"] = port            # Keep in sync
        self._log(f"▶ Starting {name} — {emu_type} index={idx}, port={port}", "accent")
        self._start_timer()

        _work_started = threading.Event()

        def do():
            if _semaphore:
                _semaphore.acquire()
            _work_started.set()  # signal watchdog: semaphore acquired, start timeout now
            try:
                # If Stop All was clicked while this farm was queued, bail out immediately
                if self._halted.is_set():
                    self.after(0, lambda: self._log(f"■ {name}: skipped — bot halted", "warn"))
                    return

                # A pre-buster shield round is in progress and this is a normal (non-shield)
                # launch that was already queued before the round started — it just won the
                # semaphore race against the shield-only round-robin. Back out immediately so
                # the shield round gets exclusive use of the one concurrency slot; this farm
                # re-runs fresh once the round finishes and the next cycle picks it up.
                if not shield_only and self._pre_buster_active.is_set():
                    self.after(0, lambda: self._log(
                        f"■ {name}: skipped — pre-buster shield round in progress, will run next cycle", "warn"))
                    return

                def launch_log(msg, level="info"):
                    self.after(0, lambda m=msg, l=level: self._log(m, l))

                post_wait = int(float(self.bot_settings.get("post_launch_wait", 5)))

                # Step 1 — create engine early so stop button works during launch
                from vision import VisionEngine
                from action_executor import ActionExecutor

                engine = BotEngine("config.json")
                engine.config["emulator"]["ports"] = [port]
                engine.config["emulator"]["type"]  = emu_type
                engine.on_log          = lambda m: self.after(0, lambda msg=m: self._log(msg))
                engine.on_state_change = lambda s: self.after(0, self._refresh_stats_table)
                engine.on_stats_update = lambda s: self.after(0, self._refresh_stats_table)
                self.engines[farm["emu_index"]] = engine  # register now so stop button can signal it

                # Step 2 — launch emulator + Last Z
                launcher = self._make_launcher(launch_log)
                ok = launcher.launch_and_connect(index=idx, wait_for_game=True)
                if not ok:
                    self.after(0, lambda: self._log(f"✗ {name}: emulator launch failed", "error"))
                    self.after(0, self._on_launch_failed)
                    return
                if engine._stop_event.is_set():
                    self.after(0, lambda: self._log(f"■ {name}: stopped during launch", "warn"))
                    self.after(0, self._stop_timer)
                    return
                if post_wait > 0:
                    self.after(0, lambda s=post_wait: self._log(
                        f"  ⏱ Post-launch wait {s}s for game to settle...", "info"))
                    import time as _time
                    _time.sleep(post_wait)
                if engine._stop_event.is_set():
                    self.after(0, lambda: self._log(f"■ {name}: stopped during post-launch wait", "warn"))
                    self.after(0, self._stop_timer)
                    return
                if self.bot_settings.get("auto_arrange", True):
                    self._try_arrange_memu_windows()

                # Step 3 — wire bot connection to engine/executor
                bot    = launcher.get_bot(idx)
                vision = VisionEngine(
                    confidence_threshold=float(self.bot_settings.get("vision_confidence", 0.8)))
                engine.bot    = bot
                engine.vision = vision

                executor = ActionExecutor(
                    bot=bot,
                    vision=vision,
                    template_dir=str(get_resource_dir() / self.bot_settings.get("template_dir", "templates")),
                    log_callback=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                    emulator_type=emu_type,
                    stop_event=engine._stop_event,
                )
                executor.pre_buster_test_mode = test_mode
                engine.executor = executor

                # ADB resolution check — warn if not 540x960
                try:
                    size_raw = bot._device.shell("wm size")
                    # Output is like "Physical size: 540x960" or "Override size: 540x960"
                    m = re.search(r'(\d+)x(\d+)', size_raw)
                    if m:
                        w, h = int(m.group(1)), int(m.group(2))
                        if w != 540 or h != 960:
                            self.after(0, lambda cw=w, ch=h: self._log(
                                f"  ⚠ Resolution is {cw}x{ch} — bot requires 540x960. "
                                f"Go to Bot Settings → Verify & Fix Emulator Settings.", "warn"))
                    else:
                        self.after(0, lambda: self._log(
                            "  ⚠ Could not read screen resolution via ADB.", "warn"))
                except Exception:
                    pass

                # Recording
                rec_name = None
                if self._record_runs:
                    from datetime import datetime as _datetime
                    rec_name = f"{name}_{_datetime.now().strftime('%Y%m%d_%H%M%S')}"
                    engine.enable_recording(rec_name)

                # Step 3a — update the game first if the new-version popup is up
                import json as _json
                tasks_dir = get_resource_dir() / self.bot_settings.get("tasks_dir", "tasks")
                self._run_update_check(executor, engine, tasks_dir)
                if engine._stop_event.is_set():
                    self.after(0, self._stop_timer)
                    return

                # Interruptible ~3s settle between consecutive pre-farm tasks
                def _prefarm_gap():
                    if engine._stop_event.is_set():
                        return
                    executor.execute({"action": "wait", "seconds": 3.0})

                # Step 3 — run startup dismiss sequence before tasks
                from pathlib import Path
                startup_file = tasks_dir / "startup_dismiss.json"
                if startup_file.exists():
                    try:
                        with open(startup_file, encoding="utf-8") as sf:
                            startup_data = _json.load(sf)
                        startup_actions = startup_data.get("actions", startup_data) if isinstance(startup_data, dict) else startup_data
                        self.after(0, lambda: self._log("  ▶ Running startup dismiss...", "info"))
                        for act in startup_actions:
                            if engine._stop_event.is_set():
                                return
                            executor.execute(act)
                        self.after(0, lambda: self._log("  ✓ Startup dismiss done", "success"))
                    except Exception as e:
                        self.after(0, lambda err=e: self._log(f"  ⚠ Startup dismiss error: {err}", "warn"))
                else:
                    self.after(0, lambda: self._log("  ℹ No startup_dismiss.json found — skipping", "info"))

                _prefarm_gap()

                # Step 3b — run identify_resources to determine gather priority
                identify_file = tasks_dir / "identify_resources.json"
                if shield_only:
                    self.after(0, lambda: self._log(
                        "  ⏭ Shield-only pass — skipping identify_resources", "info"))
                elif identify_file.exists():
                    try:
                        with open(identify_file, encoding="utf-8") as rf:
                            identify_data = _json.load(rf)
                        identify_actions = identify_data.get("actions", identify_data) if isinstance(identify_data, dict) else identify_data
                        self.after(0, lambda: self._log("  ▶ Identifying resource priorities...", "info"))
                        task_aborted = False
                        for act in identify_actions:
                            if engine._stop_event.is_set():
                                return
                            result = executor.execute(act)
                            if (result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                                    and act.get("required", True)):
                                # Required action failed — recenter and retry once
                                self.after(0, lambda: self._log(
                                    "  ↩ identify_resources: required action failed — recentering and retrying...", "warn"))
                                executor.execute({"action": "center_hq"})
                                result = executor.execute(act)
                                if result.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT):
                                    self.after(0, lambda: self._log(
                                        "  ✗ identify_resources: failed after retry — skipping task", "warn"))
                                    task_aborted = True
                                    break
                        if not task_aborted:
                            self.after(0, lambda: self._log("  ✓ Resource priority identified", "success"))
                    except Exception as e:
                        self.after(0, lambda err=e: self._log(f"  ⚠ identify_resources error: {err}", "warn"))
                else:
                    self.after(0, lambda: self._log("  ℹ No identify_resources.json found — skipping", "info"))

                if not shield_only:
                    _prefarm_gap()

                # Step 3c — read server time so daily-task skipping works
                server_time_file = tasks_dir / "check_server_time.json"
                if shield_only:
                    self.after(0, lambda: self._log(
                        "  ⏭ Shield-only pass — skipping check_server_time", "info"))
                elif server_time_file.exists():
                    try:
                        with open(server_time_file, encoding="utf-8") as _stf:
                            _st_data = _json.load(_stf)
                        _st_actions = (_st_data.get("actions", [])
                                       if isinstance(_st_data, dict) else _st_data)
                        self.after(0, lambda: self._log("  ▶ Reading server time...", "info"))
                        _st_ok = True
                        for _act in _st_actions:
                            if engine._stop_event.is_set():
                                return
                            _res = executor.execute(_act)
                            if _res.status == ActionStatus.ABORT_TASK:
                                # Graceful skip (e.g. server time still fresh)
                                self.after(0, lambda m=_res.message: self._log(
                                    f"  ⏭ check_server_time skipped: {m}", "info"))
                                _st_ok = False
                                break
                            if (_res.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                                    and _act.get("required", True)):
                                self.after(0, lambda m=_res.message: self._log(
                                    f"  ✗ check_server_time failed: {m} — aborting step", "warn"))
                                _st_ok = False
                                break
                        if _st_ok:
                            self.after(0, lambda: self._log("  ✓ Server time recorded", "success"))
                    except Exception as _e:
                        self.after(0, lambda err=_e: self._log(
                            f"  ⚠ check_server_time error: {err}", "warn"))
                else:
                    self.after(0, lambda: self._log("  ℹ No check_server_time.json found — skipping", "info"))

                if not shield_only:
                    _prefarm_gap()

                # Step 3d — capture the current Full Preparedness event (green-highlighted row)
                fp_sched_file = tasks_dir / "check_event_calander.json"
                if shield_only:
                    self.after(0, lambda: self._log(
                        "  ⏭ Shield-only pass — skipping check_event_calander", "info"))
                elif fp_sched_file.exists():
                    try:
                        with open(fp_sched_file, encoding="utf-8") as _fpf:
                            _fp_data = _json.load(_fpf)
                        _fp_actions = (_fp_data.get("actions", [])
                                       if isinstance(_fp_data, dict) else _fp_data)
                        self.after(0, lambda: self._log("  ▶ Reading current Full Preparedness event...", "info"))
                        _fp_ok = True
                        for _act in _fp_actions:
                            if engine._stop_event.is_set():
                                return
                            _res = executor.execute(_act)
                            if _res.status == ActionStatus.ABORT_TASK:
                                # Graceful skip (e.g. captured FP event still current)
                                self.after(0, lambda m=_res.message: self._log(
                                    f"  ⏭ check_event_calander skipped: {m}", "info"))
                                _fp_ok = False
                                break
                            if (_res.status in (ActionStatus.FAILED, ActionStatus.TIMEOUT)
                                    and _act.get("required", True)):
                                self.after(0, lambda m=_res.message: self._log(
                                    f"  ✗ check_event_calander failed: {m} — aborting step", "warn"))
                                _fp_ok = False
                                break
                        if _fp_ok:
                            self.after(0, lambda: self._log("  ✓ FP event captured", "success"))
                    except Exception as _e:
                        self.after(0, lambda err=_e: self._log(
                            f"  ⚠ check_event_calander error: {err}", "warn"))
                else:
                    self.after(0, lambda: self._log("  ℹ No check_event_calander.json found — skipping", "info"))

                if not shield_only:
                    _prefarm_gap()

                # Step 4 — load tasks from JSON files and start
                tasks = self._farm_to_tasks(
                    farm, only_categories={"shield"} if shield_only else None)
                if not tasks:
                    self.after(0, lambda: self._log(
                        f"⚠ {name}: no tasks found in tasks/ — check your JSON files", "warn"))
                    return

                if engine._stop_event.is_set():
                    self.after(0, lambda: self._log(f"■ {name}: stopped before tasks started", "warn"))
                    self.after(0, self._stop_timer)
                    return

                engine.load_tasks(tasks)
                engine.set_farm_settings(farm.get("tasks", {}))
                engine.config["bot"]["loop_tasks"] = self.bot_settings.get("loop_tasks", False)

                def _on_device_not_found():
                    self.after(0, lambda: self._log(
                        f"  🔄 {name}: ADB lost — closing and reopening emulator...", "warn"))
                    try:
                        launcher.stop_instance(idx)
                    except Exception:
                        pass
                    ok = launcher.launch_and_connect(index=idx, wait_for_game=True)
                    if not ok:
                        self.after(0, lambda: self._log(
                            f"  ✗ {name}: emulator relaunch failed", "error"))
                        return False
                    post_wait = int(float(self.bot_settings.get("post_launch_wait", 5)))
                    if post_wait > 0:
                        self.after(0, lambda s=post_wait: self._log(
                            f"  ⏱ Post-launch wait {s}s for game to settle...", "info"))
                        import time as _time
                        _time.sleep(post_wait)
                    new_bot = launcher.get_bot(idx)
                    if not new_bot:
                        return False
                    engine.bot = new_bot
                    engine.executor.bot = new_bot

                    self._run_update_check(engine.executor, engine, tasks_dir)

                    # The reopened game shows its startup popup(s) again. Re-run the
                    # same startup dismiss sequence we run at farm start BEFORE
                    # resuming, otherwise the popup blocks the resumed task.
                    try:
                        _sd_file = tasks_dir / "startup_dismiss.json"
                        if _sd_file.exists():
                            with open(_sd_file, encoding="utf-8") as _sdf:
                                _sd_data = _json.load(_sdf)
                            _sd_actions = (_sd_data.get("actions", _sd_data)
                                           if isinstance(_sd_data, dict) else _sd_data)
                            self.after(0, lambda: self._log(
                                f"  ▶ {name}: running startup dismiss after relaunch...", "info"))
                            for _sd_act in _sd_actions:
                                if engine._stop_event.is_set():
                                    break
                                engine.executor.execute(_sd_act)
                            self.after(0, lambda: self._log(
                                f"  ✓ {name}: startup dismiss done", "success"))
                    except Exception as _sd_e:
                        self.after(0, lambda err=_sd_e: self._log(
                            f"  ⚠ {name}: startup dismiss after relaunch failed: {err}", "warn"))

                    self.after(0, lambda: self._log(
                        f"  ✓ {name}: emulator reconnected — resuming tasks", "success"))
                    return True

                engine.on_device_not_found = _on_device_not_found
                engine.start()
                self.after(0, lambda: self._log(
                    f"✓ {name} running — {len(tasks)} task(s) loaded", "success"))

                # Wait for the engine to finish — enforce max_farm_timeout
                max_timeout_sec = float(self.bot_settings.get("max_farm_timeout", 40)) * 60
                force_kill      = self.bot_settings.get("force_kill_hung", True)
                if engine._thread:
                    engine._thread.join(timeout=max_timeout_sec)
                    if engine._thread.is_alive():
                        # Time budget reached: ask for a clean stop at the next task
                        # boundary first (a rally loop is many short tasks), and only
                        # hard-kill if the current task overruns the grace period.
                        _grace_sec = float(self.bot_settings.get("soft_stop_grace_min", 6)) * 60
                        self.after(0, lambda: self._log(
                            f"  ⏱ {name}: {self.bot_settings.get('max_farm_timeout', 40)} min budget reached — "
                            f"finishing current task (up to {_grace_sec / 60:g} min grace)", "warn"))
                        engine.request_soft_stop()
                        engine._thread.join(timeout=_grace_sec)
                    if engine._thread.is_alive():
                        self.after(0, lambda: self._log(
                            f"  ⚠ {name}: current task overran the soft-stop grace period — {'force killing' if force_kill else 'signaling stop'}",
                            "warn"))
                        engine.stop()
                        if force_kill:
                            try:
                                launcher.stop_instance(idx)
                                self.after(0, lambda: self._log(
                                    f"  ✓ {name}: hung emulator killed", "warn"))
                            except Exception as ke:
                                self.after(0, lambda err=ke: self._log(
                                    f"  ✗ {name}: failed to kill emulator: {err}", "error"))
                        engine._thread.join(timeout=30)
                        if engine._thread.is_alive():
                            self.after(0, lambda: self._log(
                                f"  ✗ {name}: engine thread still alive after kill — abandoning", "error"))

                # Recording: stop capture and build the verification report
                if rec_name:
                    engine.disable_recording()
                    try:
                        from recording_utils import RECORDINGS_DIR, generate_report
                        run_dir = RECORDINGS_DIR / "run" / rec_name
                        log_path = Path(f"logs/gui_{datetime.now():%Y%m%d}.log")
                        report_path = generate_report(run_dir, log_path)
                        self.after(0, lambda p=report_path: self._log(
                            f"  ⚑ Verification report → {p}", "success"))
                    except Exception as _rep_e:
                        self.after(0, lambda err=_rep_e: self._log(
                            f"  ⚠ {name}: report generation failed: {err}", "warn"))

                # Record cycle completion time (used for "Next Cycle" countdown).
                # Shield-only passes must not reset the countdown — the paused
                # countdown resumes via _on_shield_only_complete in the finally.
                # A farm force-stopped mid-cycle to make room for the pre-buster
                # shield round (_pre_buster_interrupted) must not reset it either
                # — that farm is about to get its own shield-only turn below, and
                # the countdown should only resume once the whole round is done.
                if not shield_only and not getattr(engine, "_pre_buster_interrupted", False):
                    self.after(0, self._on_farm_cycle_complete)

                # Maintenance: ADB cleanup while emulator is still running
                # (skipped for shield-only passes so they don't consume
                # cleanup-counter runs)
                _maint_cfg = self.bot_settings.get("maintenance", {})
                _maint_enabled = _maint_cfg.get("enabled", True) and not shield_only
                _every_n = int(_maint_cfg.get("cleanup_every_n_runs", 50))
                _needs_clean = False
                if _maint_enabled and _every_n > 0:
                    try:
                        from maintenance import MaintenanceManager
                        _maint = MaintenanceManager(
                            emulator_type=self.bot_settings.get("emulator", "MEmu"),
                            log_callback=lambda m: self.after(0, lambda msg=m: self._log(msg, "info")),
                        )
                        _needs_clean = _maint.is_due(farm.get("port", 0), _every_n)
                        _maint.record_run(farm.get("port", 0))
                        if _needs_clean:
                            self.after(0, lambda: self._log(
                                f"[Maintenance] {name} — run {_every_n} reached, cleaning...", "info"))
                            _maint.run_adb_cleanup(engine.bot)
                    except Exception as _me:
                        self.after(0, lambda e=_me: self._log(
                            f"[Maintenance] ADB cleanup error: {e}", "warn"))

                # Close the emulator instance after tasks complete
                try:
                    launcher.stop_instance(idx)
                    self.after(0, lambda: self._log(f"  ✓ {name} — emulator closed", "info"))
                    if self.bot_settings.get("auto_arrange", True):
                        self._try_arrange_memu_windows()
                except Exception:
                    pass

                # Maintenance: disk cleanup after emulator has stopped
                if _maint_enabled and _needs_clean:
                    try:
                        _maint.run_disk_cleanup(
                            install_path=self.bot_settings.get("memu_path", ""),
                            instance_index=farm.get("emu_index", idx),
                        )
                        _maint.reset_count(farm.get("port", 0))
                        self.after(0, lambda: self._log(
                            f"[Maintenance] {name} — cleanup complete, counter reset", "info"))
                    except Exception as _me:
                        self.after(0, lambda e=_me: self._log(
                            f"[Maintenance] Disk cleanup error: {e}", "warn"))

            except Exception as e:
                import traceback
                self.after(0, lambda err=traceback.format_exc(): self._log(f"Error: {err}", "error"))
            finally:
                if _semaphore:
                    _semaphore.release()
                if shield_only:
                    # Guaranteed per-farm accounting so the paused cycle
                    # countdown always resumes, even on early-return paths.
                    self.after(0, self._on_shield_only_complete)

        farm_thread = threading.Thread(target=do, daemon=True)
        farm_thread.start()

        # Watchdog: the internal hung-emulator logic inside do() only fires if
        # engine.start() was called (engine._thread is not None). If the hang
        # occurs during the launch phase — before engine.start() — engine._thread
        # is None and that code is unreachable. This watchdog monitors the farm
        # thread itself and force-kills if it's still alive after max_farm_timeout.
        if self.bot_settings.get("force_kill_hung", True):
            # Allow for the soft-stop grace period (+1 min for emulator teardown) so
            # this watchdog doesn't kill the emulator mid-way through a clean stop.
            _w_timeout = (float(self.bot_settings.get("max_farm_timeout", 40))
                          + float(self.bot_settings.get("soft_stop_grace_min", 6)) + 1) * 60
            _w_name    = name
            _w_idx     = idx

            def _watchdog():
                _work_started.wait()  # don't start the clock until this farm acquires the semaphore
                farm_thread.join(timeout=_w_timeout)
                if not farm_thread.is_alive():
                    return  # finished cleanly — nothing to do
                self.after(0, lambda: self._log(
                    f"  ⚠ {_w_name}: farm thread hung — force killing emulator", "warn"))
                try:
                    _kl = self._make_launcher(lambda m, l="info": None)
                    _kl.stop_instance(_w_idx)
                    self.after(0, lambda: self._log(
                        f"  ✓ {_w_name}: hung emulator killed by watchdog", "warn"))
                except Exception as _ke:
                    self.after(0, lambda err=_ke: self._log(
                        f"  ✗ {_w_name}: watchdog failed to kill emulator: {err}", "error"))

            threading.Thread(target=_watchdog, daemon=True).start()

    def _stop_farm(self, farm: dict):
        engine = self.engines.get(farm["emu_index"])
        if engine:
            engine.stop()
            self._log(f"■ {farm['name']} stopped", "warn")
        # Advance next-start index past this farm so the next Start begins on the following farm
        enabled = [f for f in self.farms if f.get("enabled", True)]
        if enabled:
            try:
                stopped_pos = enabled.index(farm)
                self._next_farm_idx = (stopped_pos + 1) % len(enabled)
            except ValueError:
                pass
        # Delay the check slightly so engine state has time to update
        self.after(800, self._check_timer_stop)

    def _check_timer_stop(self):
        """Stop the session timer if no engines are still running."""
        any_running = any(
            hasattr(e, "state") and e.state.value == "running"
            for e in self.engines.values()
        )
        if not any_running:
            self._stop_timer()
        else:
            self._update_status_display()

    def _on_launch_failed(self):
        """A farm failed to launch. Don't let that strand the bot: if the user hasn't
        stopped everything, make sure the Next Cycle countdown is armed and ticking so
        the failed farm is retried next cycle (2026-12-01: Farm 4's launch failure
        landed AFTER Farm 3 completed the cycle, _check_timer_stop killed the timer,
        and the bot idled for 1h+ with nothing to restart it)."""
        if not self._halted.is_set():
            any_active = any(
                getattr(e, "_thread", None) and e._thread.is_alive()
                for e in self.engines.values()
            )
            if not any_active:
                if not self._cycle_complete_time:
                    self._cycle_complete_time = datetime.now()
                if not self._timer_running:
                    self._start_timer()
                self._update_status_display()
                return
        self._check_timer_stop()

    def _on_farm_cycle_complete(self):
        """Called when a farm's engine thread finishes — starts the Next Cycle countdown."""
        self._cycle_complete_time = datetime.now()
        # A failed-launch path may have stopped the timer while other farms were
        # still queued (2026-11-29: Prex Farm 1 boot timeout killed the timer, so
        # the Next Cycle countdown never ticked and the bot idled for good).
        # Restart it so the countdown always has something driving it — unless
        # the user explicitly stopped everything.
        if not self._timer_running and not self._halted.is_set():
            self._start_timer()
        self._update_status_display()

    # ── Pre-buster shield window ──────────────────────────────────────────
    # Ten minutes before the server day rolls into Enemy Buster day (day 6),
    # an idle bot pauses the Next Cycle countdown, runs a shield-only pass
    # for every farm with 'Apply Shield Before Enemy Buster' on, then
    # resumes the countdown from where it was paused.

    @property
    def _pre_buster_state_file(self) -> Path:
        return Path("logs/pre_buster_state.json")

    def _load_pre_buster_state(self):
        import json as _json
        try:
            return _json.loads(self._pre_buster_state_file.read_text(encoding="utf-8")).get("done_key")
        except Exception:
            return None

    def _save_pre_buster_state(self, key):
        import json as _json
        try:
            self._pre_buster_state_file.parent.mkdir(exist_ok=True)
            self._pre_buster_state_file.write_text(_json.dumps({"done_key": key}, indent=2))
        except Exception:
            pass

    def _pre_buster_window(self):
        """
        Return the dedup key (the buster day's server date, "YYYY-M-D") when
        the pre-buster window is open, else None.

        Window: server day 5 at/after PRE_BUSTER_WINDOW_START, plus a grace
        tail on day 6 before PRE_BUSTER_GRACE_END (a bot busy at 23:50 that
        only goes idle just after midnight still gets its pass). Fires only
        on server-derived data — never on local-clock guesses.
        """
        from datetime import timedelta as _td
        if not BOT_AVAILABLE:
            return None
        est = estimate_server_datetime()
        if est is None:
            return None
        resolved = resolve_server_day(f"{est.year}-{est.month}-{est.day}")
        if not resolved:
            return None
        day, _src = resolved
        tod = (est.hour, est.minute)
        if day == 5 and tod >= PRE_BUSTER_WINDOW_START:
            nxt = est + _td(days=1)
            return f"{nxt.year}-{nxt.month}-{nxt.day}"
        if day == 6 and tod < PRE_BUSTER_GRACE_END:
            return f"{est.year}-{est.month}-{est.day}"
        return None

    def _maybe_start_pre_buster_run(self, test_key: str = None):
        """
        Fire the shield-only pass if the pre-buster window is open.

        test_key: when given, bypasses the real server-time/day gate and the
        dedup check entirely (used by the manual test trigger to simulate the
        window on demand, regardless of what stage any farm is currently in).
        The dedup state file is deliberately NOT written in this case, so a
        test run can never suppress the real window later — and the real
        trigger's "already covered past rollover" check below always uses
        real wall-clock timestamps regardless of what produced the current
        shield_state.json entry, so it still correctly re-fires for real if
        a test shield has already expired by then.

        Tk main thread only.
        """
        import json as _json
        from datetime import datetime as _dt, timedelta as _td

        if not BOT_AVAILABLE:
            return
        is_test = test_key is not None
        if is_test:
            key = test_key
        else:
            # No _cycle_complete_time (i.e. idle-between-cycles) gate here —
            # busy farms are handled below (_stop_busy_farm_for_shield), not
            # excluded. A gate here previously made that logic unreachable
            # from the real trigger, since farms are almost always mid-cycle
            # at 23:50 server time. Confirmed missed live 2026-08-07.
            key = self._pre_buster_window()
            if not key or key == self._pre_buster_done_key:
                return

        toggled = [
            f for f in self.farms
            if f.get("enabled", True)
            and f.get("tasks", {}).get("shield", {}).get("enabled", False)
            and f.get("tasks", {}).get("shield", {}).get("pre_buster_shield", False)
        ]
        if not toggled:
            if is_test:
                self._log("🧪 Pre-buster test: no farms have 'Apply Shield Before Enemy Buster' enabled — nothing to test", "warn")
            return

        # Local wall-clock moment of the upcoming server midnight, to skip
        # farms whose recorded shield already covers past the rollover.
        rollover_local = None
        est = estimate_server_datetime()
        if est is not None:
            secs_left = (24 - est.hour) * 3600 - est.minute * 60 - est.second
            rollover_local = _dt.now() + _td(seconds=secs_left)
        shield_state = {}
        try:
            shield_state = _json.loads(Path("logs/shield_state.json").read_text(encoding="utf-8"))
        except Exception:
            pass

        farms = []
        for farm in toggled:
            entry = shield_state.get(str(farm.get("port", "")))
            try:
                if (entry and rollover_local is not None
                        and _dt.fromisoformat(entry["expires_at"]) > rollover_local):
                    self._log(f"  🛡 {farm['name']}: shield already covers past the rollover — skipping", "info")
                    continue
            except Exception:
                pass
            farms.append(farm)

        # Pause the countdown and disarm auto-restart BEFORE launching, so a
        # min-cycle expiry can't fire a full cycle mid-shield-run. Only
        # meaningful if a countdown is actually running — the real trigger
        # always guarantees this (checked above), but a test run can fire
        # while every farm is still mid-cycle, before any countdown exists.
        if self._cycle_complete_time is not None:
            self._pre_buster_paused_elapsed = datetime.now() - self._cycle_complete_time
            self._cycle_complete_time = None
        if is_test:
            self._log(f"🧪 TEST: simulating pre-buster window (key={key}) — dedup state NOT persisted", "accent")
        else:
            self._pre_buster_done_key = key
            self._save_pre_buster_state(key)

        if not farms:
            self._log("🛡 Pre-buster window open — every eligible farm is already shielded past the rollover", "info")
            self._resume_cycle_countdown()
            return

        # Claim exclusive use of the one concurrency slot for the whole round —
        # any normal-rotation farm thread already queued from before the round
        # started (blocked on the same semaphore) will back out the instant it
        # sees this set, instead of winning the race and jumping the queue.
        self._pre_buster_active.set()

        # Farms with a live thread are mid-cycle on a regular task. No farm
        # gets left out of the shield round: pause, let the in-flight action
        # finish, then fully stop the engine so its emulator closes and its
        # concurrency slot frees up. It's then folded into the exact same
        # shield-only round-robin as every idle farm below — no bookmark, no
        # special resume; it just re-enters the normal rotation fresh next
        # cycle, same as any farm would after finishing.
        busy_pairs = []
        for farm in farms:
            engine = self.engines.get(farm["emu_index"])
            if engine and getattr(engine, "_thread", None) and engine._thread.is_alive():
                busy_pairs.append((farm, engine))
        for farm, engine in busy_pairs:
            self._stop_busy_farm_for_shield(farm, engine)

        self._log(f"🛡 Pre-buster window open — pausing cycle countdown and running "
                  f"a shield-only pass for {len(farms)} farm(s) "
                  f"({len(busy_pairs)} stopped mid-cycle to make room) — no farm left behind...", "accent")
        self._pre_buster_pending = len(farms)
        self._start_shield_only_run(farms, test_mode=is_test)

    # --- TEMPORARY: manual trigger for testing the pre-buster shield window
    # on demand, without waiting for the real day/time. Remove this method
    # and its button (search "TEST: pre-buster") once validated. ---
    def test_pre_buster_shield(self):
        """
        Manually fire the pre-buster shield-only pass right now, for testing.
        Bypasses the real server-time/day gate and dedup state entirely (see
        _maybe_start_pre_buster_run's test_key docs) — safe to run repeatedly,
        each call uses a fresh unique key so it never collides with itself
        or with the real dedup state.
        """
        test_key = f"TEST-{datetime.now():%Y%m%d_%H%M%S}"
        self._log(f"🧪 Manually triggering pre-buster shield test (key={test_key})...", "accent")
        self._maybe_start_pre_buster_run(test_key=test_key)

    def _start_shield_only_run(self, farms, test_mode=False):
        """Launch the shield-only pass for the given farms (semaphore-serialized)."""
        if self._farm_semaphore is None:
            self._farm_semaphore = threading.Semaphore(
                int(self.bot_settings.get("max_concurrent_sessions", 1)))
        for farm in farms:
            self._start_farm(farm, _semaphore=self._farm_semaphore, shield_only=True, test_mode=test_mode)

    def _stop_busy_farm_for_shield(self, farm, engine):
        """
        Cleanly interrupt a mid-cycle farm so it can take its turn in the
        pre-buster shield round-robin: pause (lets the in-flight action
        finish naturally), then stop — engine._run_loop exits, and _start_farm's
        own do() thread runs its normal shutdown (report, cycle-complete,
        maintenance, close emulator, release its concurrency slot) exactly as
        it would for any farm finishing normally. No progress is bookmarked;
        the farm just re-enters the normal rotation fresh next cycle.

        engine._pre_buster_interrupted is set so that same do() thread's
        normal "record cycle complete" step (gui.py ~2318) skips itself —
        this farm is about to get its own shield-only turn below, and letting
        the stray original run re-arm the Next Cycle countdown could fire
        _start_all() (a full normal rotation) mid-round, before every farm
        has had its shield pass.
        """
        import time as _time

        def _do():
            name = farm.get("name", "?")
            self.after(0, lambda: self._log(
                f"  🛡 {name}: mid-cycle — pausing, then stopping to free its slot for the shield round", "accent"))
            engine.pause()
            _time.sleep(8)  # let whatever action was already in flight finish naturally
            engine._pre_buster_interrupted = True
            engine.stop()

        threading.Thread(target=_do, daemon=True).start()

    def _on_shield_only_complete(self):
        """Per-farm completion of the shield-only pass; resumes the countdown after the last one."""
        self._pre_buster_pending = max(0, getattr(self, "_pre_buster_pending", 1) - 1)
        if self._pre_buster_pending == 0:
            self._resume_cycle_countdown()

    def _resume_cycle_countdown(self):
        """Restore the Next Cycle countdown that was paused for the pre-buster pass."""
        self._pre_buster_active.clear()  # release the gate — queued/next-cycle farms can run again
        if self._pre_buster_paused_elapsed is not None:
            self._cycle_complete_time = datetime.now() - self._pre_buster_paused_elapsed
            self._pre_buster_paused_elapsed = None
            self._log("🛡 Pre-buster pass finished — cycle countdown resumed", "info")
        self._update_status_display()

    def _toggle_record_runs(self):
        self._record_runs = not self._record_runs
        if hasattr(self, "rec_toggle_btn"):
            self.rec_toggle_btn.configure(
                text="⏺ Recording ON" if self._record_runs else "⏺ Record Runs",
                fg_color=C["accent"] if self._record_runs else C["panel2"],
                text_color=C["bg"] if self._record_runs else C["text"],
            )
        self._log(f"Run recording {'ON' if self._record_runs else 'OFF'}.", "info")

    # ── Keep Running flag ─────────────────────────────────────────────────

    @property
    def _keep_running_flag(self) -> Path:
        return get_app_dir() / "keep_running.flag"

    def _set_keep_running_flag(self):
        if self.bot_settings.get("keep_running", False):
            try:
                self._keep_running_flag.write_text("1")
            except Exception:
                pass

    def _clear_keep_running_flag(self):
        try:
            self._keep_running_flag.unlink(missing_ok=True)
        except Exception:
            pass

    # ── Hang watchdog ────────────────────────────────────────────────────

    # How long the Tk main thread can go without a heartbeat before the
    # watchdog treats it as hung rather than just doing something slow for a
    # moment. The heartbeat itself ticks every 5s, so this gives a wide margin
    # against false positives while still recovering in minutes instead of
    # the 5+ days the un-caught version of this actually sat dead for.
    _HEARTBEAT_INTERVAL_MS = 5000
    _HANG_THRESHOLD_SEC = 300

    def _heartbeat_tick(self):
        """Touched only from the Tk main thread's own event loop — see
        _watchdog_loop for why that's exactly the property this needs."""
        self._last_alive = time.time()
        self.after(self._HEARTBEAT_INTERVAL_MS, self._heartbeat_tick)

    def _watchdog_loop(self):
        """
        Runs on its own daemon thread, independent of the Tk main thread, so
        it keeps running even if the main thread itself is the one that's
        hung — which is exactly what happened live 2026-10-12 (gui_20261012.log):
        _arrange_memu_windows, which runs on the main thread via self.after(),
        froze the whole process immediately after a batch of window-enumeration
        errors. Nothing noticed; the process sat alive-but-unresponsive for
        5+ days until a human happened to check. This closes that gap.

        Only acts when keep_running.flag is present — i.e. only when the user
        actually asked for continuous/unattended operation. A hang during
        manual/dev use with farming stopped is not this thread's business.
        """
        while True:
            time.sleep(30)
            if not self._keep_running_flag.exists():
                continue
            stale = time.time() - self._last_alive
            if stale > self._HANG_THRESHOLD_SEC:
                self._trigger_watchdog_relaunch(stale)
                return  # process is being terminated below; nothing left to watch

    def _trigger_watchdog_relaunch(self, stale_seconds: float):
        # Don't rely on the normal log pipeline here — it's plumbed through
        # the main thread (self.after/self._log), which is precisely what we
        # just determined is hung. Write directly to a dedicated file instead
        # so there's always a record this fired, independent of anything else
        # in the app working.
        try:
            watchdog_log = get_app_dir() / "logs" / "watchdog.log"
            watchdog_log.parent.mkdir(parents=True, exist_ok=True)
            with open(watchdog_log, "a", encoding="utf-8") as f:
                f.write(
                    f"[{datetime.now():%Y-%m-%d %H:%M:%S}] Main thread unresponsive for "
                    f"{stale_seconds:.0f}s — self-relaunching\n"
                )
        except Exception:
            pass
        _spawn_relaunch_batch()
        # Immediate process termination, not a clean Python exit — the main
        # thread is stuck inside something (a blocking Win32 call, most likely)
        # that a normal exit can't safely unwind. os._exit() is an OS-level
        # kill that works regardless of what any thread is doing, and it
        # releases the single-instance mutex the same way any process death
        # does, which the relaunch batch's own startup delay already accounts
        # for.
        import os
        os._exit(1)

    def _start_all(self):
        self._set_keep_running_flag()
        self._halted.clear()  # allow farm threads to run
        max_concurrent = int(self.bot_settings.get("max_concurrent_sessions", 1))
        # Reuse existing semaphore if still active; create a new one only when starting fresh
        if self._farm_semaphore is None:
            self._farm_semaphore = threading.Semaphore(max_concurrent)
        sem = self._farm_semaphore
        enabled = [f for f in self.farms if f.get("enabled", True)]
        if not enabled:
            return
        # Rotate enabled list so we start from _next_farm_idx
        start = self._next_farm_idx % len(enabled)
        ordered = enabled[start:] + enabled[:start]
        for farm in ordered:
            self._start_farm(farm, _semaphore=sem)

    def _stop_all(self):
        self._clear_keep_running_flag()
        self._halted.set()  # signal all queued farm threads to abort when they acquire the semaphore
        self._farm_semaphore = None  # reset so the next Start gets a fresh semaphore
        for farm in self.farms:
            self._stop_farm(farm)
        self._stop_timer()

    def _farm_to_tasks(self, farm: dict, only_categories=None) -> list:
        """
        Build the ordered task list for a farm, respecting the per-farm
        category order set via drag-and-drop in the farm settings UI.

        only_categories: optional set of category keys — when given, only
        those builders run (used by the pre-buster shield-only pass).
        """
        import json as _json
        from pathlib import Path

        tasks_dir  = get_resource_dir() / self.bot_settings.get("tasks_dir", "tasks")
        tasks      = []
        farm_tasks = farm.get("tasks", {})

        def _add_daily():
            daily_cfg = farm_tasks.get("daily_tasks", {})
            if not daily_cfg.get("enabled", True):
                self._log("  Daily Tasks disabled — skipping all", "warn")
                return
            for key, label, default_on in DAILY_TASKS:
                if not daily_cfg.get(key, default_on):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        tasks.append({"name": label, "actions": actions})
                        self._log(f"  ✓ {label} — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{key}.json not found, skipping", "warn")

        def _add_rally():
            rally_cfg = farm_tasks.get("rally", {})
            if not rally_cfg.get("enabled", True):
                self._log("  Rally disabled — skipping all rally tasks", "warn")
                return

            def _rallies_done_today(counter: str = "") -> int:
                from datetime import date
                counts_path = Path("logs/rally_counts.json")
                if not counts_path.exists():
                    return 0
                try:
                    with open(counts_path, encoding="utf-8") as f:
                        counts = _json.load(f)
                except Exception:
                    return 0
                est = estimate_server_datetime()
                today = f"{est.year}-{est.month}-{est.day}" if est else str(date.today())
                key = f"{farm.get('port', 0)}_{today}" + (f"_{counter}" if counter else "")
                return int(counts.get(key, 0))

            for key, label, json_key in RALLY_TASKS:
                # Zombie rallies spend troops, so a farm has to opt in
                if not rally_cfg.get(key, key != "zombie_rally"):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{json_key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        if key == "create_rally":
                            max_rallies = int(rally_cfg.get("max_rallies_per_day", 1))
                            done        = _rallies_done_today()
                            repeat      = max(0, max_rallies - done)
                            if repeat == 0:
                                self._log(f"  ⏭ Skipping {label} — daily limit already reached ({done}/{max_rallies})", "info")
                                continue
                            for i in range(repeat):
                                tasks.append({"name": f"{label} ({done + i + 1}/{max_rallies})", "actions": actions,
                                              "rally_group": "create_rally"})
                            self._log(f"  ✓ {label} — {len(actions)} actions x{repeat} (already done today: {done}/{max_rallies})", "info")
                        elif key == "zombie_rally":
                            max_rallies = int(rally_cfg.get("max_zombie_rallies_per_day", 5))
                            done        = _rallies_done_today("zombie")
                            for i in range(done, max_rallies):
                                tasks.append({"name": f"{label} ({i + 1}/{max_rallies})", "actions": actions,
                                              "rally_group": "zombie_rally"})
                            self._log(f"  ✓ {label} — x{max(0, max_rallies - done)} (already done today: {done}/{max_rallies})", "info")
                        else:
                            tasks.append({"name": f"{label} (1/1)", "actions": actions})
                            self._log(f"  ✓ {label} — {len(actions)} actions x1", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{json_key}.json not found, skipping", "warn")

        def _add_furylord():
            furylord_cfg = farm_tasks.get("furylord", {})
            if not furylord_cfg.get("enabled", True):
                self._log("  Furylord disabled — skipping", "warn")
                return
            json_file = tasks_dir / "Furylord.json"
            if json_file.exists():
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = _json.load(f)
                    actions = data.get("actions", data) if isinstance(data, dict) else data
                    tasks.append({"name": "Furylord", "actions": actions})
                    self._log(f"  ✓ Furylord — {len(actions)} actions", "info")
                except Exception as e:
                    self._log(f"  ✗ Failed to load Furylord.json: {e}", "error")
            else:
                self._log("  ⚠ Furylord — tasks/Furylord.json not found, skipping", "warn")

        def _add_gathering():
            gather_cfg = farm_tasks.get("gathering", {})
            if not gather_cfg.get("enabled", False):
                self._log("  Gathering disabled — skipping all gathering tasks", "warn")
                return
            max_formations = int(gather_cfg.get("max_formations", 3))
            _priority_map = {
                "wood":        "collect_wood",
                "food":        "collect_food",
                "electricity": "collect_electricity",
                "zent":        "collect_zents",
            }
            priority_order = []
            priority_file = Path("logs/resource_priority.json")
            if priority_file.exists():
                try:
                    with open(priority_file, encoding="utf-8") as pf:
                        priority_order = _json.load(pf).get("priority", [])
                except Exception:
                    pass

            def _priority_rank(task_entry):
                task_key = task_entry[0]
                for rank, resource in enumerate(priority_order):
                    if _priority_map.get(resource) == task_key:
                        return rank
                return len(priority_order)

            gather_pool = []
            for key, label, json_key, default_on in GATHER_TASKS:
                if not gather_cfg.get(key, default_on):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{json_key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        gather_pool.append((key, label, actions))
                        self._log(f"  ✓ {label} loaded — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{json_key}.json not found, skipping", "warn")

            if gather_pool:
                gather_pool.sort(key=_priority_rank)
                self._log(f"  ↑ Gather priority: {' > '.join(l for _, l, _ in gather_pool)}", "info")
                for i in range(max_formations):
                    key, label, actions = gather_pool[i % len(gather_pool)]
                    tasks.append({"name": f"{label} ({i + 1}/{max_formations})",
                                  "actions": actions,
                                  "farm_settings": {"gathering": gather_cfg}})
                self._log(f"  ✓ Queued {max_formations} gather run(s)", "info")

        def _add_alliance():
            alliance_cfg = farm_tasks.get("alliance", {})
            if not alliance_cfg.get("enabled", True):
                self._log("  Alliance disabled — skipping all alliance tasks", "warn")
                return
            for key, label, json_key in ALLIANCE_TASKS:
                if not alliance_cfg.get(key, True):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{json_key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        tasks.append({"name": label, "actions": actions})
                        self._log(f"  ✓ {label} — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{json_key}.json not found, skipping", "warn")

        def _add_full_preparedness():
            fp_cfg = farm_tasks.get("full_preparedness", {})
            if not fp_cfg.get("enabled", True):
                self._log("  Full Preparedness disabled — skipping", "warn")
                return
            json_file = tasks_dir / "full_preparedness.json"
            if json_file.exists():
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = _json.load(f)
                    actions = data.get("actions", data) if isinstance(data, dict) else data
                    tasks.append({"name": "Full Preparedness", "actions": actions,
                                  "farm_settings": {"full_preparedness": fp_cfg}})
                    self._log(f"  ✓ Full Preparedness — {len(actions)} actions", "info")
                except Exception as e:
                    self._log(f"  ✗ Failed to load full_preparedness.json: {e}", "error")
            else:
                self._log("  ⚠ Full Preparedness — tasks/full_preparedness.json not found, skipping", "warn")

        def _add_alliance_mining():
            alliance_mining_cfg = farm_tasks.get("alliance_mining", {})
            if not alliance_mining_cfg.get("enabled", True):
                self._log("  Alliance Mining disabled — skipping", "warn")
                return
            for key, label, json_key in ALLIANCE_MINING_TASKS:
                if not alliance_mining_cfg.get(key, True):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{json_key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        tasks.append({"name": label, "actions": actions})
                        self._log(f"  ✓ {label} — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{json_key}.json not found, skipping", "warn")

        def _add_upgrade_buildings():
            upgrade_cfg = farm_tasks.get("upgrade_buildings", {})
            if not upgrade_cfg.get("enabled", False):
                self._log("  Upgrade Buildings disabled — skipping", "warn")
                return
            for key, label, json_key in UPGRADE_BUILDING_TASKS:
                if not upgrade_cfg.get(key, True):
                    self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                    continue
                json_file = tasks_dir / f"{json_key}.json"
                if json_file.exists():
                    try:
                        with open(json_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        _task = {"name": label, "actions": actions}
                        if isinstance(data, dict) and data.get("loop"):
                            _task["loop"] = True
                            if "max_loop_iterations" in data:
                                _task["max_loop_iterations"] = data["max_loop_iterations"]
                        tasks.append(_task)
                        self._log(f"  ✓ {label} — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load {json_file.name}: {e}", "error")
                else:
                    self._log(f"  ⚠ {label} — tasks/{json_key}.json not found, skipping", "warn")

        def _add_trucks():
            trucks_cfg = farm_tasks.get("trucks", {})
            if not trucks_cfg.get("enabled", False):
                self._log("  Trucks disabled — skipping", "warn")
                return
            json_file = tasks_dir / "deploy_trucks.json"
            if json_file.exists():
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = _json.load(f)
                    actions = data.get("actions", data) if isinstance(data, dict) else data
                    tasks.append({"name": "Deploy Trucks", "actions": actions,
                                  "farm_settings": {"trucks": trucks_cfg}})
                    self._log(f"  ✓ Deploy Trucks — {len(actions)} actions", "info")
                except Exception as e:
                    self._log(f"  ✗ Failed to load deploy_trucks.json: {e}", "error")
            else:
                self._log("  ⚠ Deploy Trucks — tasks/deploy_trucks.json not found, skipping", "warn")

            if trucks_cfg.get("attack_truck", False):
                atk_file = tasks_dir / "truck_attack.json"
                if atk_file.exists():
                    try:
                        with open(atk_file, encoding="utf-8") as f:
                            data = _json.load(f)
                        actions = data.get("actions", data) if isinstance(data, dict) else data
                        _atk_task = {"name": "Truck Attack", "actions": actions,
                                     "farm_settings": {"trucks": trucks_cfg}}
                        if isinstance(data, dict) and data.get("loop"):
                            _atk_task["loop"] = True
                            if "max_loop_iterations" in data:
                                _atk_task["max_loop_iterations"] = data["max_loop_iterations"]
                        tasks.append(_atk_task)
                        self._log(f"  ✓ Truck Attack — {len(actions)} actions", "info")
                    except Exception as e:
                        self._log(f"  ✗ Failed to load truck_attack.json: {e}", "error")
                else:
                    self._log("  ⚠ Truck Attack — tasks/truck_attack.json not found, skipping", "warn")

        def _add_bounties():
            bounty_cfg = farm_tasks.get("bounties", {})
            if not bounty_cfg.get("enabled", True):
                self._log("  Bounty Missions disabled — skipping", "warn")
                return
            enter_file = tasks_dir / "enter_bounties.json"
            if not enter_file.exists():
                self._log("  ⚠ enter_bounties.json not found, skipping bounties", "warn")
                return
            try:
                with open(enter_file, encoding="utf-8") as f:
                    enter_data = _json.load(f)
                base_actions = [a for a in enter_data.get("actions", [])
                                if a.get("action") != "loop_task"]
                loop_actions = []
                for key, label, json_key in BOUNTY_TASKS:
                    if bounty_cfg.get(key, True):
                        loop_actions.append({
                            "action": "loop_task",
                            "task": f"{json_key}.json",
                            "max_iterations": 10,
                        })
                    else:
                        self._log(f"  ⏭ Skipping {label} (disabled)", "info")
                if loop_actions:
                    if bounty_cfg.get("help_allies_bounties", True):
                        loop_actions.append({
                            "action": "loop_task",
                            "task": "help_bounties.json",
                            "max_iterations": 1,
                        })
                    hq_return = {"action": "tap_template_or_zone",
                                 "template": "btn_go_to_hq_view_universal.png",
                                 "x_pct": 90.9, "y_pct": 95.3, "required": False}
                    tasks.append({"name": "Bounty Missions",
                                  "actions": base_actions + loop_actions + [hq_return]})
                    self._log(f"  ✓ Bounty Missions — {len(loop_actions)} color(s) enabled", "info")
                else:
                    self._log("  Bounty Missions — no colors enabled, skipping", "warn")
            except Exception as e:
                self._log(f"  ✗ Failed to load enter_bounties.json: {e}", "error")

        def _add_research():
            research_cfg = farm_tasks.get("research", {})
            if not research_cfg.get("enabled", False):
                self._log("  Research disabled — skipping", "warn")
                return
            json_file = tasks_dir / "research.json"
            if json_file.exists():
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = _json.load(f)
                    actions = data.get("actions", data) if isinstance(data, dict) else data
                    selected = research_cfg.get("research_in", "?")
                    tasks.append({"name": f"Research ({selected})", "actions": actions})
                    self._log(f"  ✓ Research → {selected} — {len(actions)} actions", "info")
                except Exception as e:
                    self._log(f"  ✗ Failed to load research.json: {e}", "error")
            else:
                self._log("  ⚠ research.json not found, skipping", "warn")

        def _add_shield():
            shield_cfg = farm_tasks.get("shield", {})
            if not shield_cfg.get("enabled", False):
                self._log("  Shield disabled — skipping", "warn")
                return
            json_file = tasks_dir / "shield.json"
            if not json_file.exists():
                self._log("  ⚠ shield.json not found, skipping", "warn")
                return
            try:
                with open(json_file, encoding="utf-8") as f:
                    data = _json.load(f)
                actions = data.get("actions", data) if isinstance(data, dict) else data
                if not actions:
                    self._log("  ⚠ shield.json has no actions yet — skipping", "warn")
                    return
                shield_type = shield_cfg.get("shield_type", "8hr shield")
                tasks.append({"name": f"Shield ({shield_type})", "actions": actions})
                self._log(f"  ✓ Shield → {shield_type} — {len(actions)} actions", "info")
            except Exception as e:
                self._log(f"  ✗ Failed to load shield.json: {e}", "error")

        def _add_train_troops():
            tt_cfg = farm_tasks.get("train_troops", {})
            if not tt_cfg.get("enabled", True):
                self._log("  Train Troops disabled — skipping", "warn")
                return
            json_file = tasks_dir / "train_troops.json"
            if not json_file.exists():
                self._log("  ⚠ train_troops.json not found, skipping", "warn")
                return
            try:
                with open(json_file, encoding="utf-8") as f:
                    data = _json.load(f)
                actions = data.get("actions", data) if isinstance(data, dict) else data
                if not actions:
                    self._log("  ⚠ train_troops.json has no actions yet — skipping", "warn")
                    return
                tasks.append({"name": "Train Troops", "actions": actions})
                self._log(f"  ✓ Train Troops — {len(actions)} actions", "info")
            except Exception as e:
                self._log(f"  ✗ Failed to load train_troops.json: {e}", "error")

        _builders = {
            "daily_tasks":     _add_daily,
            "rally":           _add_rally,
            "furylord":        _add_furylord,
            "gathering":       _add_gathering,
            "alliance":        _add_alliance,
            "alliance_mining": _add_alliance_mining,
            "upgrade_buildings": _add_upgrade_buildings,
            "trucks":          _add_trucks,
            "bounties":        _add_bounties,
            "research":        _add_research,
            "shield":          _add_shield,
            "full_preparedness": _add_full_preparedness,
            "train_troops":    _add_train_troops,
        }

        default_order = [c["key"] for c in TASK_CATEGORIES]
        order = list(farm.get("task_cat_order", default_order))
        # Append any categories missing from a saved order (e.g. trucks/research
        # added after the order was persisted) so new task types always run.
        order += [k for k in default_order if k not in order]
        if only_categories is not None:
            order = [k for k in order if k in only_categories]
        for cat_key in order:
            if cat_key in _builders:
                _builders[cat_key]()

        return tasks

    # ══════════════════════════════════════════════════════════════════════
    # Preview + Log
    # ══════════════════════════════════════════════════════════════════════

    def _manual_preview(self):
        threading.Thread(target=self._do_preview, daemon=True).start()

    def _do_preview(self):
        try:
            engine = next((e for e in self.engines.values()
                           if e.bot and e.bot.is_connected()), None)
            if not engine:
                return
            img = engine.get_screenshot()
            if not img:
                return
            img.thumbnail((312, 175), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            self.after(0, lambda: self._set_preview(photo))
        except Exception:
            pass

    def _set_preview(self, photo):
        self.preview_canvas.configure(image=photo, text="")
        self.preview_canvas._image = photo

    def _log(self, message: str, level: str = "info"):
        def _do():
            self.log_box.configure(state="normal")
            ts = datetime.now().strftime("%H:%M:%S")
            line = f"[{ts}] {message}"
            insert_at = self.log_box.index("end-1c")
            self.log_box.insert("end", f"{line}\n", level)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
            # Persist the pane to a daily file — executor/pre-farm detail only
            # exists here, and losing it makes failed runs undiagnosable.
            try:
                Path("logs").mkdir(exist_ok=True)
                with open(f"logs/gui_{datetime.now():%Y%m%d}.log", "a",
                          encoding="utf-8") as _gf:
                    _gf.write(f"{line}\n")
            except Exception:
                pass
            # Real-time anomaly flagging — every displayed line passes through
            # here regardless of which farm/engine produced it, so this is the
            # single choke point to watch rather than each engine's on_log.
            try:
                anomaly = self._anomaly_watcher.feed(line)
                if anomaly:
                    self._add_anomaly(anomaly, insert_at)
            except Exception:
                pass
        self.after(0, _do)

    def _add_anomaly(self, anomaly, log_index: str):
        """Append a flagged anomaly row; clicking it jumps to and highlights
        the offending line in the main Activity Log."""
        if not hasattr(self, "anomaly_box"):
            return
        self.anomaly_box.configure(state="normal")
        if self._anomaly_targets == {}:
            self.anomaly_box.delete("1.0", "end")  # clear the "No anomalies yet" placeholder
        tag = f"anomaly_{len(self._anomaly_targets)}"
        self._anomaly_targets[tag] = log_index
        ts = anomaly.timestamp or datetime.now().strftime("%H:%M:%S")
        row = f"[{ts}] {anomaly.severity.upper():6} {anomaly.reason}\n"
        self.anomaly_box.insert("end", row, (anomaly.severity, tag))
        self.anomaly_box.tag_bind(tag, "<Button-1>",
                                   lambda e, idx=log_index: self._jump_to_log_line(idx))
        self.anomaly_box.see("end")
        self.anomaly_box.configure(state="disabled")

    def _jump_to_log_line(self, log_index: str):
        """Scroll the Activity Log to a flagged line and briefly highlight it."""
        self.log_box.see(log_index)
        line_start = f"{log_index.split('.')[0]}.0"
        line_end = f"{line_start} lineend"
        self.log_box.tag_add("jump_highlight", line_start, line_end)
        self.log_box.tag_config("jump_highlight", background=C["accent"], foreground=C["bg"])
        self.after(1500, lambda: self.log_box.tag_remove("jump_highlight", "1.0", "end"))

    def _clear_anomalies(self):
        self.anomaly_box.configure(state="normal")
        self.anomaly_box.delete("1.0", "end")
        self.anomaly_box.insert("end", "No anomalies yet — flags likely bugs the instant they're logged.\n", "low")
        self.anomaly_box.configure(state="disabled")
        self._anomaly_targets = {}

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    # ── Timer ─────────────────────────────────────────────────────────────

    def _start_timer(self):
        if not self._timer_running:
            self._bot_start_time = datetime.now()
            self._timer_running = True
            self._tick_timer()
        self._update_status_display()
        self._update_run_btn()

    def _stop_timer(self):
        self._timer_running = False
        self._farm_semaphore = None  # reset so next cycle gets a fresh semaphore
        if self._timer_after_id:
            self.after_cancel(self._timer_after_id)
            self._timer_after_id = None
        self._bot_start_time = None
        self._cycle_complete_time = None
        if hasattr(self, "_timer_labels"):
            for lbl in self._timer_labels.values():
                lbl.configure(text="0")
        self._update_status_display()
        self._update_run_btn()

    def _tick_timer(self):
        if not self._timer_running or not self._bot_start_time:
            return
        elapsed = (datetime.now() - self._bot_start_time).total_seconds()
        days  = int(elapsed // 86400)
        hours = int((elapsed % 86400) // 3600)
        mins  = int((elapsed % 3600) // 60)
        secs  = int(elapsed % 60)
        if hasattr(self, "_timer_labels"):
            self._timer_labels["days"].configure(text=str(days))
            self._timer_labels["hrs"].configure(text=str(hours))
            self._timer_labels["min"].configure(text=str(mins))
            self._timer_labels["sec"].configure(text=str(secs))
        self._update_status_display()

        # Auto-restart: if a cycle finished, no farms are active, and the
        # minimum cycle time has elapsed, kick off the next cycle.
        if self._cycle_complete_time:
            no_farms_active = not any(
                getattr(e, "_thread", None) and e._thread.is_alive()
                for e in self.engines.values()
            )
            if no_farms_active:
                min_cycle_sec = int(self.bot_settings.get("minimum_cycle_time", 120)) * 60
                elapsed_since = (datetime.now() - self._cycle_complete_time).total_seconds()
                if elapsed_since >= min_cycle_sec:
                    self._log("⟳ Cycle time elapsed — starting next cycle...", "accent")
                    self._cycle_complete_time = None
                    self._start_all()

        # Pre-buster shield window check (throttled to ~30s). Deliberately
        # NOT gated on self._cycle_complete_time (idle-between-cycles) — the
        # window needs to fire even while a farm is actively mid-cycle, and
        # _maybe_start_pre_buster_run already stops busy farms to make room.
        # A previous version gated this on idle state and the window was
        # missed entirely on 2026-08-07 because a farm was still running.
        import time as _time
        if _time.time() - self._pre_buster_last_check >= 30:
            self._pre_buster_last_check = _time.time()
            try:
                self._maybe_start_pre_buster_run()
            except Exception as _pb_e:
                self._log(f"⚠ Pre-buster check error: {_pb_e}", "warn")

        self._timer_after_id = self.after(1000, self._tick_timer)

    def _update_status_display(self):
        if not hasattr(self, "_status_bot_lbl"):
            return
        running = self._timer_running
        self._status_bot_lbl.configure(
            text=f"Bot Status: {'Running' if running else 'Stopped'}",
            text_color=C["green"] if running else C["text2"],
        )
        active = sum(
            1 for e in self.engines.values()
            if hasattr(e, "state") and e.state.value == "running"
        )
        total = len(self.farms)
        self._status_farms_lbl.configure(text=f"Active Farms: {active} / {total}")

        min_cycle = int(self.bot_settings.get("minimum_cycle_time", 120))
        self._status_cycle_lbl.configure(text=f"Min Cycle Time: {min_cycle} min")

        if self._cycle_complete_time:
            elapsed_min = (datetime.now() - self._cycle_complete_time).total_seconds() / 60
            remaining = max(0.0, min_cycle - elapsed_min)
            if remaining <= 0:
                self._status_next_lbl.configure(
                    text="Next Cycle: Ready now", text_color=C["green"])
            else:
                h = int(remaining // 60)
                m = int(remaining % 60)
                label = f"In {h}h {m}m" if h else f"In {m}m"
                self._status_next_lbl.configure(
                    text=f"Next Cycle: {label}", text_color=C["text2"])
        else:
            self._status_next_lbl.configure(text="Next Cycle: —", text_color=C["text2"])

    # ══════════════════════════════════════════════════════════════════════
    # Shared UI Helpers
    # ══════════════════════════════════════════════════════════════════════

    def _page_header(self, parent, title: str, subtitle: str = ""):
        hdr = ctk.CTkFrame(parent, fg_color=C["panel"], corner_radius=0, height=58)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        inner = ctk.CTkFrame(hdr, fg_color="transparent")
        inner.pack(side="left", padx=16, pady=8)
        ctk.CTkLabel(inner, text=title, font=FT2, text_color=C["text"]).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(inner, text=subtitle, font=FS, text_color=C["text3"]).pack(anchor="w")
        return hdr

    def _card(self, parent, title: str) -> ctk.CTkFrame:
        outer = ctk.CTkFrame(parent, fg_color=C["panel"], corner_radius=8,
                              border_width=1, border_color=C["border"])
        outer.pack(fill="x", pady=6)
        ctk.CTkLabel(outer, text=title, font=FT2,
                     text_color=C["accent"]).pack(anchor="w", padx=14, pady=(12, 6))
        ctk.CTkFrame(outer, height=1, fg_color=C["border"]).pack(fill="x", padx=14)
        inner = ctk.CTkFrame(outer, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=8)
        return inner

    def _setting_row(self, parent, label: str, stype: str,
                     key: str, options: list = None):
        row = ctk.CTkFrame(parent, fg_color="transparent", height=42)
        row.pack(fill="x", pady=1)
        row.pack_propagate(False)
        ctk.CTkLabel(row, text=label, font=FT, text_color=C["text2"]).pack(side="left")
        val = self.bot_settings.get(key, "")

        if stype == "toggle":
            var = ctk.BooleanVar(value=bool(val))
            ctk.CTkSwitch(row, text="", variable=var, width=46,
                           progress_color=C["accent"], button_color=C["white"],
                           command=lambda k=key, v=var: self._update_bot_setting(k, v.get())
                           ).pack(side="right")
        elif stype == "select":
            var = ctk.StringVar(value=str(val))
            ctk.CTkOptionMenu(row, values=options or [], variable=var, width=130,
                               fg_color=C["card"], button_color=C["border"],
                               text_color=C["text"], dropdown_fg_color=C["panel2"],
                               command=lambda v, k=key: self._update_bot_setting(k, v)
                               ).pack(side="right")
        elif stype == "number":
            var = ctk.StringVar(value=str(val))
            e = ctk.CTkEntry(row, textvariable=var, width=90, fg_color=C["card"],
                              border_color=C["border"], text_color=C["text"], font=FM)
            e.pack(side="right")
            e.bind("<FocusOut>",   lambda ev, k=key, v=var: self._update_bot_setting(k, v.get()))
            e.bind("<KeyRelease>", lambda ev, k=key, v=var: self._update_bot_setting(k, v.get()))
        elif stype == "path":
            var = ctk.StringVar(value=str(val))
            e = ctk.CTkEntry(row, textvariable=var, width=220, fg_color=C["card"],
                              border_color=C["border"], text_color=C["text"], font=FM)
            e.pack(side="right", padx=(0, 4))
            ctk.CTkButton(row, text="✏", width=28, height=28,
                          fg_color="transparent", text_color=C["accent"],
                          hover_color=C["border"],
                          command=lambda k=key, v=var: self._browse_path(k, v)
                          ).pack(side="right")

        ctk.CTkFrame(parent, height=1, fg_color=C["border"]).pack(fill="x", pady=1)

    def _update_bot_setting(self, key: str, value):
        # Cast numeric fields to correct types
        if key in ("vision_confidence", "loop_delay", "post_launch_wait",
                   "game_load_wait", "emulator_boot_timeout", "max_farm_timeout",
                   "max_retries", "loop_delay"):
            try:
                value = float(value)
                if key == "vision_confidence":
                    value = max(0.5, min(0.99, value))  # clamp 0.5–0.99, never 1.0
            except (ValueError, TypeError):
                return  # ignore invalid input mid-typing
        self.bot_settings[key] = value
        # When emulator type changes, auto-detect install path then rebuild the page
        if key == "emulator":
            found = find_emulator_install(value)
            if found:
                self.bot_settings["emulator_path"] = found
                self._log(f"[Bot Settings] {value} found at: {found}", "success")
            else:
                example = emulator_path_example(value)
                self._log(
                    f"[Bot Settings] {value} not found automatically. "
                    f"Set the path manually in Bot Settings. Example: {example}",
                    "warn",
                )
            self._build_page_bot_settings()

    def _browse_path(self, key: str, var: ctk.StringVar):
        path = filedialog.askdirectory()
        if path:
            var.set(path)
            self.bot_settings[key] = path

    def _action_row(self, parent, description: str, btn_label: str, cmd):
        row = ctk.CTkFrame(parent, fg_color=C["card"], corner_radius=6,
                            border_width=1, border_color=C["border"])
        row.pack(fill="x", pady=3)
        ctk.CTkLabel(row, text=description, font=FT,
                     text_color=C["text2"]).pack(side="left", padx=14, pady=12)
        self._btn(row, btn_label, cmd, C["accent"]).pack(side="right", padx=12, pady=8)

    def _btn(self, parent, text, cmd, color=None, small=False, full=False) -> ctk.CTkButton:
        dark_text = color in (C["accent"], C["green"], C["red"], C["blue"])
        return ctk.CTkButton(
            parent, text=text, command=cmd,
            font=FS if small else FB,
            height=28 if small else 34,
            fg_color=color or C["card"],
            hover_color=C["border"],
            text_color=C["bg"] if dark_text else C["text"],
            corner_radius=4,
            width=140 if full else 0,
        )

    # ── Setup Wizard ────────────────────────────────────────────────────────

    def _show_setup_wizard(self):
        win = ctk.CTkToplevel(self)
        win.title("Welcome to Last Z Bot")
        win.geometry("500x460")
        win.resizable(False, False)
        win.configure(fg_color=C["panel"])

        # Center over main window
        self.update_idletasks()
        x = self.winfo_x() + (self.winfo_width() - 500) // 2
        y = self.winfo_y() + (self.winfo_height() - 460) // 2
        win.geometry(f"+{x}+{y}")
        win.after(100, lambda: (win.grab_set(), win.lift(), win.focus_force()))

        ctk.CTkLabel(win, text="Welcome to Last Z Bot",
                     font=("Segoe UI", 20, "bold"), text_color=C["accent"]).pack(pady=(30, 6))
        ctk.CTkLabel(win, text="Let's get you set up. You can change these\nsettings later in the Bot Settings tab.",
                     font=("Segoe UI", 12), text_color=C["text2"], justify="center").pack(pady=(0, 24))

        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="x", padx=40)

        # Emulator selector
        ctk.CTkLabel(body, text="Which emulator are you using?",
                     font=("Segoe UI", 13, "bold"), text_color=C["text"]).pack(anchor="w", pady=(0, 6))

        emu_var  = ctk.StringVar(value=self.bot_settings.get("emulator", "MEmu"))
        path_var = ctk.StringVar(value="")

        ctk.CTkOptionMenu(body, values=["MEmu", "LDPlayer", "Nox"],
                          variable=emu_var, fg_color=C["card"],
                          button_color=C["accent"], button_hover_color=C["accent2"],
                          command=lambda v: _detect(v)
                          ).pack(fill="x", pady=(0, 18))

        # Path field
        ctk.CTkLabel(body, text="Emulator install path:",
                     font=("Segoe UI", 13, "bold"), text_color=C["text"]).pack(anchor="w", pady=(0, 6))

        path_row = ctk.CTkFrame(body, fg_color="transparent")
        path_row.pack(fill="x")

        path_entry = ctk.CTkEntry(path_row, textvariable=path_var,
                                  fg_color=C["card"], border_color=C["border"])
        path_entry.pack(side="left", fill="x", expand=True)

        def browse():
            from tkinter import filedialog
            d = filedialog.askdirectory(title="Select emulator folder")
            if d:
                path_var.set(d)
                status_label.configure(text="")

        ctk.CTkButton(path_row, text="Browse", width=80,
                      fg_color=C["card"], hover_color=C["nav_sel"],
                      border_width=1, border_color=C["border"],
                      command=browse).pack(side="left", padx=(8, 0))

        # Status label — shown below the path row after auto-detect
        status_label = ctk.CTkLabel(body, text="", font=("Segoe UI", 11),
                                    wraplength=420, justify="left")
        status_label.pack(anchor="w", pady=(6, 0))

        def _detect(emu_type: str):
            found = find_emulator_install(emu_type)
            if found:
                path_var.set(found)
                status_label.configure(
                    text=f"✓ Found automatically: {found}",
                    text_color="#4caf50",
                )
            else:
                path_var.set("")
                example = emulator_path_example(emu_type)
                status_label.configure(
                    text=(
                        f"Could not find {emu_type} automatically.\n"
                        f"Use Browse to locate your install folder.\n"
                        f"Example: {example}"
                    ),
                    text_color="#ff9800",
                )

        # Run detection immediately for the default emulator
        _detect(emu_var.get())

        def finish():
            self.bot_settings["emulator"] = emu_var.get()
            self.bot_settings["emulator_path"] = path_var.get()
            self._save_data()
            self._refresh_bot_settings_ui()
            win.destroy()

        ctk.CTkButton(win, text="Get Started", width=200,
                      fg_color=C["accent"], hover_color=C["accent2"],
                      text_color="#000000", font=("Segoe UI", 13, "bold"),
                      command=finish).pack(pady=30)

    def _refresh_bot_settings_ui(self):
        self._build_page_bot_settings()

    # ── Update Checker ─────────────────────────────────────────────────────

    def _check_for_updates_async(self):
        if not sys.platform.startswith("win"):
            return  # releases are Windows installers only
        # Skip update checking unless configured.
        if not GITHUB_OWNER or not GITHUB_REPO or "YOUR_" in GITHUB_OWNER or "YOUR_" in GITHUB_REPO:
            return
        threading.Thread(target=self._check_for_updates, daemon=True).start()

    def _check_for_updates(self):
        try:
            result = check_for_update(
                version.__version__,
                GITHUB_OWNER,
                GITHUB_REPO,
                UPDATE_ASSET_NAME_CONTAINS,
            )
            if not result:
                return
            remote = result["remote_version"]
            asset_url = result["asset_url"]
            self.after(0, lambda: self._prompt_update(remote, asset_url))
        except Exception:
            pass

    def _prompt_update(self, remote: str, asset_url: str):
        self._log(f"Update {remote} is available!", "info")
        answer = messagebox.askyesno(
            "Update Available",
            f"A new version ({remote}) is available.\n\n"
            f"You are currently running v{version.__version__}.\n\n"
            "Download and install the update now?",
            parent=self,
        )
        if not answer:
            self._log("Update skipped — you can update manually from the GitHub releases page.", "warn")
            return
        self._log(f"Downloading update {remote}...", "info")
        threading.Thread(
            target=self._download_and_apply, args=(remote, asset_url), daemon=True
        ).start()

    def _download_and_apply(self, remote: str, asset_url: str):
        file_name = (
            f"LastZBot-{remote}-Setup.exe"
            if sys.platform.startswith("win")
            else f"{GITHUB_REPO}-{remote}.dmg"
        )
        success = download_and_launch(asset_url, file_name, args=["/S"])

        if not success:
            self.after(0, lambda: self._log("Update download failed — will retry next launch.", "warn"))
            return

        # Stop all running engines before the installer replaces the exe
        def apply_update():
            self._clear_keep_running_flag()
            self._log(f"Update {remote} downloaded — installing now...", "success")
            for engine in self.engines.values():
                try:
                    if engine.state == EngineState.RUNNING:
                        engine.stop()
                    engine.disconnect()
                except Exception:
                    pass
            self._save_data()
            self.destroy()

        self.after(0, apply_update)

    # ── Close ─────────────────────────────────────────────────────────────

    def _on_close(self):
        self._clear_keep_running_flag()
        for engine in self.engines.values():
            try:
                if engine.state == EngineState.RUNNING:
                    engine.stop()
                engine.disconnect()
            except Exception:
                pass
        self._save_data()
        self.destroy()


if __name__ == "__main__":
    # Single-instance guard — prevent multiple GUI windows running at once.
    if sys.platform.startswith("win"):
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, True, "LastZBot_SingleInstance" + os.environ.get("LASTZBOT_INSTANCE", ""))
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(
                0,
                "Last Z Bot is already running.\nCheck your taskbar or system tray.",
                "Already Running",
                0x40 | 0x1000,  # MB_ICONINFORMATION | MB_SYSTEMMODAL
            )
            sys.exit(0)

    app = BotApp()
    app.mainloop()

    # Keep Running: if the flag is still present after mainloop exits, the
    # closure was unexpected (not Stop or X) — e.g. an uncaught exception
    # unwound mainloop. Relaunch via the same mechanism the watchdog thread
    # uses for a true hang (see _spawn_relaunch_batch's docstring).
    _flag = get_app_dir() / "keep_running.flag"
    if _flag.exists():
        _spawn_relaunch_batch()
