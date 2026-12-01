"""Launch the Nox-profile GUI and press Start automatically (unattended testing)."""
import os, sys
os.environ.setdefault("LASTZBOT_APP_DIR", r"C:\bot\nox_test")
os.environ.setdefault("LASTZBOT_INSTANCE", "_NOX")
sys.path.insert(0, r"C:\bot")
os.chdir(r"C:\bot")
import gui
app = gui.BotApp()
app.after(6000, app._toggle_bot)   # same as clicking Start
app.mainloop()
