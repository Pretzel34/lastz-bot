"""Silent installs must not skip a LastZBot.exe that is still running (v1.0.70 update loop).

Builds a tiny installer with the real wait macro and runs it over a live process.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAKENSIS = shutil.which("makensis") or r"C:\Program Files (x86)\NSIS\makensis.exe"
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not Path(MAKENSIS).exists(),
                                reason="needs Windows and NSIS")

SCRIPT = r'''
!include "{macro}"
OutFile "{out}"
RequestExecutionLevel user
Section
  !insertmacro WaitForWritable "{target}" {seconds}
  SetOutPath "{dir}"
  File "/oname=LastZBot.exe" "{payload}"
  FileOpen $0 "{dir}\installed.marker" w
  FileClose $0
SectionEnd
'''


def _setup(tmp_path, seconds):
    target = tmp_path / "LastZBot.exe"                     # the "running app"
    shutil.copy(r"C:\Windows\System32\PING.EXE", target)
    payload = tmp_path / "new.bin"
    payload.write_bytes(b"NEW VERSION")
    nsi = tmp_path / "t.nsi"
    nsi.write_text(SCRIPT.format(macro=ROOT / "installer_wait.nsh", out=tmp_path / "setup.exe",
                                 target=target, dir=tmp_path, payload=payload, seconds=seconds),
                   encoding="utf-8")
    subprocess.run([MAKENSIS, "/V1", "/DTEST_NO_DIALOG", str(nsi)], check=True)
    return target, tmp_path / "setup.exe"


def _run_app(target, secs):
    proc = subprocess.Popen([str(target), "-n", str(secs + 1), "127.0.0.1"],
                            stdout=subprocess.DEVNULL)
    time.sleep(1)
    return proc


def test_waits_for_the_app_to_exit_then_replaces_it(tmp_path):
    target, setup = _setup(tmp_path, seconds=30)
    app = _run_app(target, 8)
    try:
        assert subprocess.run([str(setup), "/S"], timeout=60).returncode == 0
        assert target.read_bytes() == b"NEW VERSION"
    finally:
        app.kill()


def test_aborts_instead_of_skipping_when_app_never_exits(tmp_path):
    target, setup = _setup(tmp_path, seconds=3)
    app = _run_app(target, 40)
    try:
        assert subprocess.run([str(setup), "/S"], timeout=60).returncode == 2
        assert not (tmp_path / "installed.marker").exists()   # nothing recorded
        assert target.read_bytes() != b"NEW VERSION"
    finally:
        app.kill()


def test_real_installer_uses_the_wait_before_copying():
    s = (ROOT / "installer.nsi").read_text(encoding="utf-8")
    assert s.index("!insertmacro WaitForWritable") < s.index('File "dist\\')
