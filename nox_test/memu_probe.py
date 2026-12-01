import os, sys, json, time
os.environ.pop("LASTZBOT_APP_DIR", None)          # real MEmu profile (models in %APPDATA%)
sys.path.insert(0, r"C:\bot"); os.chdir(r"C:\bot")
try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception: pass
from launcher import EmulatorLauncher, LASTZ_PKG, LASTZ_ACT
from vision import VisionEngine
from action_executor import ActionExecutor, ActionStatus
def log(m, l="info"): print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)
def run(actions, ex):
    i=0
    while i<len(actions):
        r=ex.execute(actions[i])
        if r.status==ActionStatus.ABORT_TASK: break
        i = r.skip_to if r.skip_to is not None else i+1
idx=int(sys.argv[1])
L=EmulatorLauncher(emulator_type="MEmu", install_path="C:/Program Files/Microvirt/MEmu", adb_path="adb",
                   package=LASTZ_PKG, activity=LASTZ_ACT, log_callback=log)
if not L.launch_and_connect(index=idx, wait_for_game=True): log("LAUNCH FAILED"); sys.exit(1)
bot=L.get_bot(idx)
ex=ActionExecutor(bot=bot, vision=VisionEngine(confidence_threshold=0.8), template_dir=r"C:\bot\templates",
                  log_callback=lambda m: log(m), emulator_type="MEmu", farm_settings={})
for t in ("startup_dismiss","identify_resources","check_server_time"):
    log(f"=== TASK {t} ===")
    run(json.load(open(rf"C:\bot\tasks\{t}.json",encoding="utf-8"))["actions"], ex)
log("MEMU PROBE DONE")
