"""
batch_record.py
================
Runs record_task() from run_and_record.py across a list of task JSONs
against ONE already-launched MEmu instance, one after another. Reuses the
same launch (no re-launch per task) and keeps going even if an individual
task fails — a bad task JSON shouldn't stop the whole batch.

Usage:
    python batch_record.py <task1> <task2> ... --index N

Example:
    python batch_record.py center_hq dismiss_ads collect_recruits --index 2
"""

import argparse
import sys
import time

from run_and_record import launch_instance, record_task, resolve_task_path, log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="+", help="Task names to capture, in order")
    parser.add_argument("--index", type=int, required=True, help="0-based MEmu instance index")
    parser.add_argument("--emulator", default="MEmu")
    parser.add_argument("--install-path", default=r"C:\Program Files\Microvirt\MEmu")
    args = parser.parse_args()

    # Resolve every task path up front — fail loud on a typo before spending
    # any time launching the emulator, rather than discovering it mid-batch.
    task_paths = [resolve_task_path(t) for t in args.tasks]

    bot, window_title = launch_instance(args.emulator, args.install_path, args.index)

    results = []
    for i, task_path in enumerate(task_paths, 1):
        log(f"===== [{i}/{len(task_paths)}] {task_path.stem} =====", "info")
        try:
            result = record_task(bot, args.emulator, window_title, task_path)
        except Exception as e:
            log(f"Batch item {task_path.stem} raised an exception: {e} — continuing with next task", "error")
            result = {"name": task_path.stem, "out_path": None, "size": 0, "log_path": None, "ok": False}
        results.append(result)
        time.sleep(2)  # brief settle before the next task's ensure_hq_view

    log("===== Batch summary =====", "info")
    ok_count = sum(1 for r in results if r["ok"])
    for r in results:
        status = "OK" if r["ok"] else "FAILED"
        size_mb = f"{r['size'] / 1_000_000:.1f} MB" if r["size"] else "-"
        log(f"  [{status}] {r['name']} ({size_mb})", "ok" if r["ok"] else "error")
    log(f"{ok_count}/{len(results)} recordings saved successfully", "ok" if ok_count == len(results) else "warn")

    if ok_count < len(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
