import os, sys, json, time, subprocess
os.environ["LASTZBOT_APP_DIR"]=r"C:\bot\nox_test"
sys.path.insert(0, r"C:\bot"); os.chdir(r"C:\bot")
try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception: pass
from launcher import EmulatorLauncher, LASTZ_PKG, LASTZ_ACT, index_to_port
from vision import VisionEngine
from action_executor import ActionExecutor, ActionStatus
OUT=r"C:\bot\nox_test\vid"; NOX=r"C:\Program Files (x86)\Nox\bin"
NOXC=NOX+r"\NoxConsole.exe"
def log(m, l="info"): print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)
def run(actions, ex):
    i=0
    while i<len(actions):
        r=ex.execute(actions[i])
        if r.status==ActionStatus.ABORT_TASK: break
        i = r.skip_to if r.skip_to is not None else i+1
for idx in [int(a) for a in sys.argv[1:]]:
    subprocess.run([NOXC,"quit","-index:%d"%idx],capture_output=True); time.sleep(5)
    L=EmulatorLauncher(emulator_type="Nox", install_path=NOX, adb_path="adb", package=LASTZ_PKG, activity=LASTZ_ACT, log_callback=log)
    if not L.launch_and_connect(index=idx, wait_for_game=True): log("LAUNCH FAILED"); continue
    bot=L.get_bot(idx); port=index_to_port(idx,"Nox"); ser=f"127.0.0.1:{port}"
    rec=subprocess.Popen(["adb","-s",ser,"shell","screenrecord","--time-limit","90","/sdcard/p.mp4"])
    t0=time.time()
    def shot(tag):
        r=subprocess.run(["adb","-s",ser,"exec-out","screencap","-p"],capture_output=True)
        open(os.path.join(OUT,f"probe{idx}_{tag}_{int(time.time()-t0):02d}s.png"),"wb").write(r.stdout)
    ex=ActionExecutor(bot=bot, vision=VisionEngine(confidence_threshold=0.8), template_dir=r"C:\bot\templates",
                      log_callback=lambda m: log(m), emulator_type="Nox", farm_settings={})
    shot("00_afterlaunch")
    sd=json.load(open(r"C:\bot\tasks\startup_dismiss.json",encoding="utf-8"))["actions"]
    run(sd, ex); shot("01_afterdismiss")
    time.sleep(3); shot("02_before_warehouse")
    idn=json.load(open(r"C:\bot\tasks\identify_resources.json",encoding="utf-8"))["actions"]
    run(idn[:12], ex); shot("03_after_warehouse_step")
    try: rec.wait(timeout=95)
    except Exception: rec.terminate()
    time.sleep(2)
    subprocess.run(["adb","-s",ser,"pull","/sdcard/p.mp4",os.path.join(OUT,f"probe{idx}.mp4")],capture_output=True)
    log(f"probe {idx} done")
