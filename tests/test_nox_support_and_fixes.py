"""Offline tests (no emulator needed) for Nox/MEmu port discovery and the 2026-12-01 fixes."""
import json, os, re, sys, time
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import launcher  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_cache():
    launcher._PORT_CACHE.clear()
    launcher._INSTALL_CACHE.clear()
    yield
    launcher._PORT_CACHE.clear()
    launcher._INSTALL_CACHE.clear()


# ── formula fallback ─────────────────────────────────────────────────────────
def test_formula_ports(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))          # no Nox configs
    monkeypatch.setitem(launcher._INSTALL_CACHE, "MEmu", None)  # no MEmu install
    assert [launcher.index_to_port(i, "Nox") for i in range(4)] == [62001, 62025, 62026, 62027]
    assert [launcher.index_to_port(i, "MEmu") for i in range(17)] == [21503 + 10 * i for i in range(17)]
    assert launcher.index_to_port(0, "LDPlayer") == 5554
    assert launcher.index_to_port(1, "LDPlayer") == 5556   # base 5554 + step 2 (unchanged from original formula)


# ── Nox discovery ────────────────────────────────────────────────────────────
def _nox_tree(tmp_path, ports):
    d = tmp_path / "Nox"; d.mkdir()
    for idx, port in ports.items():
        name = "conf.ini" if idx == 0 else f"clone_Nox_{idx}_conf.ini"
        (d / name).write_text(f"[General]\nfoo=bar\nadb_port={port}\n", encoding="utf-8")


def test_nox_discovers_real_ports_and_round_trips(monkeypatch, tmp_path):
    _nox_tree(tmp_path, {0: 62001, 1: 62030, 2: 62026})
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.discover_port(1, "Nox") == 62030           # not the 62025 formula
    assert launcher.index_to_port(2, "Nox") == 62026
    assert launcher.index_to_port(3, "Nox") == 62027           # missing config -> formula
    for idx in (0, 1, 2):
        assert launcher.port_to_index(launcher.index_to_port(idx, "Nox"), "Nox") == idx


def test_nox_rejects_garbage_ports(monkeypatch, tmp_path):
    _nox_tree(tmp_path, {1: 99})                               # < 1024
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.discover_port(1, "Nox") is None
    assert launcher.index_to_port(1, "Nox") == 62025


def test_nox_unparseable_config_falls_back(monkeypatch, tmp_path):
    d = tmp_path / "Nox"; d.mkdir()
    (d / "clone_Nox_1_conf.ini").write_text("no port here", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.discover_port(1, "Nox") is None
    assert launcher.index_to_port(1, "Nox") == 62025


def test_port_cache_follows_file_changes(monkeypatch, tmp_path):
    _nox_tree(tmp_path, {1: 62025})
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.index_to_port(1, "Nox") == 62025
    f = tmp_path / "Nox" / "clone_Nox_1_conf.ini"
    f.write_text("adb_port=62040\n", encoding="utf-8")
    os.utime(f, (time.time() + 5, time.time() + 5))            # force a new mtime
    assert launcher.index_to_port(1, "Nox") == 62040


# ── MEmu discovery ───────────────────────────────────────────────────────────
def _memu_tree(tmp_path, ports):
    for idx, port in ports.items():
        vm = "MEmu" if idx == 0 else f"MEmu_{idx}"
        d = tmp_path / "MemuHyperv VMs" / vm; d.mkdir(parents=True)
        (d / f"{vm}.memu").write_text(
            '<Forwarding name="VNC" proto="1" hostip="" hostport="5900" guestport="5900"/>\n'
            f'<Forwarding name="ADB" proto="1" hostip="" hostport="{port}" guestip="" guestport="5555"/>\n',
            encoding="utf-8")


def test_memu_reads_forwarding_adb_port(monkeypatch, tmp_path):
    _memu_tree(tmp_path, {0: 21503, 3: 21999})
    monkeypatch.setitem(launcher._INSTALL_CACHE, "MEmu", str(tmp_path))
    assert launcher.index_to_port(0, "MEmu") == 21503
    assert launcher.index_to_port(3, "MEmu") == 21999          # discovered, not formula 21533
    assert launcher.index_to_port(4, "MEmu") == 21543          # no file -> formula
    assert launcher.port_to_index(21999, "MEmu") == 3
    assert launcher.discover_port(0, "MEmu") != 5900           # VNC forwarding must not match


# ── ADB verification ─────────────────────────────────────────────────────────
class _R:
    def __init__(self, out): self.stdout = out


def _launcher():
    return launcher.EmulatorLauncher(emulator_type="Nox", install_path="C:/x", adb_path="adb")


def test_verify_adb_requires_device_state(monkeypatch):
    L = _launcher()
    ok = "List of devices attached\n127.0.0.1:62027\tdevice\n"
    off = "List of devices attached\n127.0.0.1:62027\toffline\n"
    empty = "List of devices attached\n\n"
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: _R(ok))
    assert L._verify_adb_connected(62027) is True
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: _R(off))
    assert L._verify_adb_connected(62027) is False
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: _R(empty))
    assert L._verify_adb_connected(62027) is False
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: _R(ok))
    assert L._verify_adb_connected(62001) is False             # different serial


# ── date fallback pattern (mirrors action_executor._ocr_time_panel) ──────────
FALLBACK = r'(\d{4})-(\d{1,2})-(\d{1,2})\s*\[\s*Today'


def test_date_fallback_pattern_present_in_source():
    assert FALLBACK in (ROOT / "action_executor.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("raw,expected", [
    ("2026-12-1[Today] 05:45:04", "2026-12-1"),
    ("UTC 2026-12-01 [ today ]", "2026-12-01"),
    ("2026-1-31 [Today]", "2026-1-31"),
])
def test_date_fallback_extracts_today(raw, expected):
    m = re.search(FALLBACK, raw, re.I)
    assert m and f"{m.group(1)}-{m.group(2)}-{m.group(3)}" == expected


@pytest.mark.parametrize("raw", ["2026-12-1 05:45:04", "2026-12", "Day 2 [Tomorrow]", ""])
def test_date_fallback_ignores_untagged_dates(raw):
    assert re.search(FALLBACK, raw, re.I) is None


# ── task JSON integrity ──────────────────────────────────────────────────────
def _load(name):
    return json.loads((ROOT / "tasks" / name).read_text(encoding="utf-8"))


def test_all_task_jsons_parse():
    for p in (ROOT / "tasks").glob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))


def test_templates_referenced_by_startup_tasks_exist():
    for name in ("startup_dismiss.json", "identify_resources.json"):
        for a in _load(name)["actions"]:
            t = a.get("template")
            if t:
                assert (ROOT / "templates" / t).exists(), f"{name}: missing template {t}"


def test_endless_night_handled_before_warehouse():
    sd = [a.get("template") for a in _load("startup_dismiss.json")["actions"]]
    assert sd.count("btn_close_endless_night.png") >= 1
    acts = _load("identify_resources.json")["actions"]
    first_warehouse = next(i for i, a in enumerate(acts) if a.get("template") == "btn_warehouse.png")
    popup = next(i for i, a in enumerate(acts)
                 if a.get("template") == "btn_close_endless_night.png"
                 and a.get("action") in ("repeat_if_template", "if_template_tap"))
    assert popup < first_warehouse
    assert acts[popup]["action"] == "repeat_if_template"       # must keep tapping until gone
    assert acts[popup].get("required") is not True              # absent popup must never fail the task


def test_endless_night_template_is_not_a_blank_image():
    from PIL import Image
    im = Image.open(ROOT / "templates" / "btn_close_endless_night.png").convert("L")
    lo, hi = im.getextrema()
    assert hi - lo > 80                                         # has real contrast (white X on dark)
