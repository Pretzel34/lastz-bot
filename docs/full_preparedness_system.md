# Full Preparedness (FP) Event System

"FP" = **Full Preparedness** — an in-game event whose active theme rotates on a
schedule (Hero Progression, Army Expansion, Age of Science, Mod Vehicle Boost,
Shelter Upgrade). The bot has to detect which theme is currently active before
it can run the right task — it's not one JSON file, it's a small pipeline.

## Pipeline

```
tasks/check_event_calander.json
  → custom action: read_current_fp_event   (action_executor.py)
  → OCRs the green-highlighted row in the Full Preparedness schedule panel
  → writes logs/fp_current_event.json  { slot_time, task, recorded_at, day }

tasks/full_preparedness.json
  → custom action: dispatch_fp_task   (action_executor.py)
  → reads logs/fp_current_event.json
  → verifies the slot hasn't expired (skip_if_fp_event_current / _fp_slot_is_current)
  → verifies the theme isn't disabled in farms.json (bot_settings.full_preparedness.<task>)
  → loads and runs the matching per-theme task file's actions inline
  → loops up to 5x while fp_chest{1,2,3}_claimed flags keep advancing
```

## Theme → task file mapping

`_FP_THEME_MAP` in `action_executor.py` (~line 2163):

| OCR'd theme (schedule panel) | Task file |
|---|---|
| Hero Progression | `tasks/hero_progression.json` |
| Army Expansion | `tasks/army_expansion.json` |
| Age of Science | `tasks/age_of_science.json` |
| Mod Vehicle (Boost) | `tasks/mod_vehicle.json` |
| Shelter Upgrade | `tasks/shelter_upgrade.json` |

Each FP slot spans 4 hours (`_fp_slot_is_current`). When a slot expires, the
next `check_event_calander.json` pass re-captures the new one.

## Files this pipeline reads/writes

- `logs/fp_current_event.json` — **the only file `dispatch_fp_task` actually reads at runtime.** Just the currently-active slot: `{slot_time, task, recorded_at, day?, day_server_date?}`.
- `logs/fp_schedule.json` — written by a *separate* task, `tasks/read_fp_schedule.json`, via a different custom action (`read_fp_schedule`, not `read_current_fp_event`). OCRs the whole day's calendar (all slots), not just the highlighted one. **Not consumed by `dispatch_fp_task`** — appears to feed day-forward projection instead (e.g. `skip_unless_enemy_buster_day`'s day math via `day_server_date`). Worth confirming with Preston whether this is still load-bearing or a leftover/secondary path — it's easy to assume it's part of the live dispatch chain when it isn't.

## Recommended capture set (for reference/golden-run recordings)

- `check_event_calander.json` — the detection step (Event Center → Full Preparedness → Schedule tab → OCR highlighted row)
- `full_preparedness.json` — the dispatch step
- Each per-theme file individually: `army_expansion.json`, `hero_progression.json`, `age_of_science.json`, `mod_vehicle.json`, `shelter_upgrade.json`

## Notable connection to the 2026-09-21 Furylord bug

The screen the bot's mis-tapped Furylord icon accidentally landed on and got
stuck on ("Army Expansion") wasn't a random background page — it was that
day's actual active FP theme, reached via the same `btn_event_center.png`
entry point Furylord also uses. Both tasks share this icon-row navigation
surface (see `feedback_bot_task_json...` notes on scroll fallbacks), so a
similar weak-template false positive could in principle mis-tap into any of
the other four theme screens too.
