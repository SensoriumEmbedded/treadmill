"""A C64 Ultimate station's extras: its settings held to the TeensyROM's at
open, its Kernal ROM read into the ``kernal:`` capability and switched for
a test, and a crash snapshot of its memory before the ladder resets it."""

import json
from pathlib import Path

import pytest

import treadmill.session as session_module
from selftest.fake_u64 import JIFFY, JIFFY_AT, FakeUltimate
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_u64 import _open, u64_lab  # noqa: F401  (the C64U station and its fake Ultimate)
from treadmill.link.trlink import NotAllowed
from treadmill.session import open_station
from treadmill.station.u64settings import (
    NO_TURBO, SettingsDrift, drift, guard, kernal_file, kernal_name, set_kernal, wanted_settings,
)
from treadmill.station.u64snap import take

CFG = """; TeensyROM settings for a C64 Ultimate
[C64 and Cartridge Settings]
Cartridge Preference=External
Bus Operation Mode=Writes
RAM Expansion Unit=Disabled
Command Interface=Disabled
Map Ultimate Audio $DF20-DFFF=Disabled

[Modem Settings]
ACIA (6551) Mapping=Off

[SID Addressing]
SID Socket 1 Address=$D400
SID Socket 2 Address=$D420
UltiSID 1 Address=$D400
UltiSID 2 Address=$D420
"""


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch) -> Path:
    """A firmware checkout with the settings file, where the station looks for it."""
    root = tmp_path / "fw"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "TeensyROM_C64U.cfg").write_text(CFG, encoding="utf-8")
    monkeypatch.setenv("TREADMILL_FW_REPO", str(root))
    return root


# -- the settings guard ----------------------------------------------------------------------

def test_the_settings_file_is_read_as_category_and_item(checkout):
    wanted = wanted_settings(checkout / "docs" / "TeensyROM_C64U.cfg")
    assert wanted[("C64 and Cartridge Settings", "Map Ultimate Audio $DF20-DFFF")] == "Disabled"
    assert wanted[("Modem Settings", "ACIA (6551) Mapping")] == "Off"
    assert len(wanted) == 10


def test_the_repository_s_own_settings_file_parses():
    """The file the TeensyROM repository ships, when a checkout is at hand."""
    import os
    root = os.environ.get("TREADMILL_FW_REPO")
    cfg = Path(root) / "docs" / "TeensyROM_C64U.cfg" if root else None
    if cfg is None or not cfg.is_file():
        pytest.skip("no firmware checkout with docs/TeensyROM_C64U.cfg")
    wanted = wanted_settings(cfg)
    assert wanted[("C64 and Cartridge Settings", "Cartridge Preference")] == "External"
    assert all(cat and item and value for (cat, item), value in wanted.items())


def test_settings_as_a_teensyrom_needs_them_hold(u64_lab, checkout):
    """Empty SID sockets read Unmapped and pass; CPU Speed's leading space doesn't matter."""
    board, _, _ = _open()
    try:
        guard(board, checkout)
        assert board.u64_settings == "held"
    finally:
        board.close()


def test_each_setting_that_differs_is_named(u64_lab, checkout):
    board, _, u = _open()
    try:
        u.settings["C64 and Cartridge Settings"]["Cartridge Preference"] = "Auto"
        u.settings["SID Addressing"]["SID Socket 2 Address"] = "$D500"
        u.settings["U64 Specific Settings"]["CPU Speed"] = " 4"
        with pytest.raises(SettingsDrift) as refused:
            guard(board, checkout)
        text = str(refused.value)
        assert "C64 and Cartridge Settings / Cartridge Preference: Auto, wanted External" in text
        assert "SID Addressing / SID Socket 2 Address: $D500, wanted $D420" in text
        assert "U64 Specific Settings / CPU Speed: 4, wanted 1" in text
        assert "SID Socket 1" not in text and board.u64_settings == "drifted"
    finally:
        board.close()


def test_a_checkout_without_the_settings_file_is_not_checked(u64_lab, tmp_path):
    board, _, _ = _open()
    try:
        lines = []
        guard(board, tmp_path, log=lines.append)
        assert board.u64_settings.startswith("not checked") and "TeensyROM_C64U.cfg" in lines[0]
    finally:
        board.close()


def test_the_turbo_settings_are_held_even_without_the_file_naming_them(u64_lab):
    board, _, u = _open()
    try:
        u.settings["U64 Specific Settings"]["Turbo Control"] = "Manual"
        assert drift(board.u64, NO_TURBO) == ["U64 Specific Settings / Turbo Control: Manual, wanted Off"]
    finally:
        board.close()


def test_a_script_s_open_is_refused_on_drift_and_a_calibration_s_is_not(u64_lab, checkout, monkeypatch):
    def drifted(station, tr=None):
        u = FakeUltimate(tr=tr).start()
        u.settings["C64 and Cartridge Settings"]["RAM Expansion Unit"] = "Enabled"
        return u
    monkeypatch.setattr(session_module, "fake_ultimate", drifted)
    with pytest.raises(SettingsDrift, match="RAM Expansion Unit: Enabled, wanted Disabled"):
        open_station("u", video=False, settings_guard=True, log=lambda _: None)
    with open_station("u", video=False, log=lambda _: None) as s:     # the lock was let go
        assert s.board.u64_settings is None


# -- the Kernal ROM --------------------------------------------------------------------------

def test_kernal_names():
    assert [kernal_name(f) for f in ("", "JiffyDOS_C64.bin", "jaffydos13.bin", "Own.rom")] == \
        ["stock", "JiffyDOS", "JaffyDOS", "Own"]


def test_the_kernal_capability_comes_from_the_ultimate(u64_lab):
    """The station file says stock; the Ultimate runs JiffyDOS."""
    board, _, _ = _open()
    try:
        assert board.station.has("kernal:JiffyDOS") and not board.station.has("kernal:stock")
    finally:
        board.close()


@pytest.mark.parametrize("firmware", ["1.1.0", "1.2.1"])     # 1.2.1 lists only the files and still takes ""
def test_switching_the_kernal_reboots_the_c64_into_it_and_back(u64_lab, firmware):
    board, _, u = _open(firmware=firmware)
    try:
        before = set_kernal(board, "stock", log=lambda _: None)
        assert before == "JiffyDOS_C64.bin" and u.kernal_loaded == "" and u.memory[JIFFY_AT] != JIFFY
        assert ("PUT", "/v1/machine:reboot") in u.calls and board.station.has("kernal:stock")
        board.link.ping()
        calls = len(u.calls)
        set_kernal(board, "", log=lambda _: None)            # already there: no reboot
        assert ("PUT", "/v1/machine:reboot") not in u.calls[calls:]
        set_kernal(board, before, log=lambda _: None)
        assert u.memory[JIFFY_AT] == JIFFY and board.station.has("kernal:JiffyDOS")
    finally:
        board.close()


def test_a_kernal_switch_the_tr_plus_does_not_sense_fails(u64_lab, monkeypatch):
    """The menu answers until a TR+ acts on the reset, so the switch waits
    for the sensed reset; one that never comes is a failure, not a menu."""
    import treadmill.station.u64settings as settings_module
    from treadmill.station.u64 import U64Error

    monkeypatch.setattr(settings_module, "SENSED_S", 0.3)
    board, fake, _ = _open()
    try:
        fake.faults["reset_sense"] = False
        with pytest.raises(U64Error, match="did not sense the reset"):
            set_kernal(board, "stock", log=lambda _: None)
    finally:
        board.close()


def test_a_power_cycle_reads_the_kernal_again(u64_lab):
    """A power cycle brings back the Kernal in the Ultimate's flash, whatever a test switched."""
    board, _, _ = _open()
    try:
        set_kernal(board, "stock", log=lambda _: None)
        assert board.station.has("kernal:stock")
        board.power_cycle()
        assert board.station.has("kernal:JiffyDOS") and not board.station.has("kernal:stock")
    finally:
        board.close()


def test_a_kernal_the_ultimate_does_not_have_is_refused(u64_lab):
    board, _, u = _open()
    try:
        with pytest.raises(NotAllowed, match="no Kernal ROM 'JaffyDOS'.*JiffyDOS_C64.bin"):
            kernal_file(board.u64, "JaffyDOS")
        assert kernal_file(board.u64, "jiffydos") == "JiffyDOS_C64.bin"
    finally:
        board.close()


KERNAL_TESTS = """
def test_switch(u64_kernal, board):
    u64_kernal("stock")
    assert board.station.has("kernal:stock")

def test_after(board):
    assert board.station.has("kernal:JiffyDOS")
"""


def test_the_kernal_fixture_puts_the_owner_s_kernal_back(pytester: pytest.Pytester, u64_lab: Path):  # noqa: F811
    pytester.makeconftest('pytest_plugins = ["treadmill.pytest_plugin"]')
    pytester.makepyfile(test_k=KERNAL_TESTS)
    result = pytester.runpytest("--station", "u", "--reports", str(u64_lab / "reports"), "-p", "no:anyio",
                                "-p", "no:cacheprovider", "--no-video")
    result.assert_outcomes(passed=2)


# -- the crash snapshot ----------------------------------------------------------------------

def test_a_snapshot_holds_the_c64_reads_its_memory_and_lets_it_go(tmp_path):
    u = FakeUltimate().start()
    try:
        u.memory[0x0801:0x0804] = b"\x0b\x08\x0a"
        record = take(u.client(), tmp_path, "a test")
        ram = (tmp_path / "u64-snapshot" / "ram.bin").read_bytes()
        assert len(ram) == 0x10000 and ram[0x0801:0x0804] == b"\x0b\x08\x0a"
        assert u.pauses == ["pause", "resume"] and not u.paused
        saved = json.loads((tmp_path / "u64-snapshot" / "snapshot.json").read_text(encoding="utf-8"))
        assert saved == record and record["errors"] == [] and record["paused"]
    finally:
        u.stop()


def test_a_snapshot_of_an_ultimate_that_does_not_answer_says_so_and_raises_nothing(tmp_path):
    u = FakeUltimate().start()
    try:
        u.up = False
        record = take(u.client(), tmp_path, "a test")
        assert record["ram"] is None and not record["paused"] and len(record["errors"]) == 2
    finally:
        u.stop()


def test_the_ladder_takes_a_snapshot_before_it_resets(u64_lab, tmp_path):
    board, fake, u = _open()
    try:
        board.snapshot_to, board.snapshot_why = tmp_path, "a test failed"
        fake.deaf = True
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        board.ensure_menu()
        assert board.recoveries == ["ext-reset"] and board.snapshot_to is None
        assert (tmp_path / "u64-snapshot" / "ram.bin").is_file()
        assert json.loads((tmp_path / "u64-snapshot" / "snapshot.json").read_text())["why"] == "a test failed"
        first_reset = u.calls.index(("PUT", "/v1/machine:reset"))
        assert u.calls.index(("PUT", "/v1/machine:pause")) < first_reset
    finally:
        board.close()


def test_a_board_at_its_menu_takes_no_snapshot_and_the_arm_is_used_up(u64_lab, tmp_path):
    board, fake, _ = _open()
    try:
        board.snapshot_to = tmp_path
        board.ensure_menu()
        assert not (tmp_path / "u64-snapshot").exists() and board.snapshot_to is None
        fake.deaf = True                                   # a later climb nobody armed
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        board.ensure_menu()
        assert not (tmp_path / "u64-snapshot").exists()
    finally:
        board.close()


RUN_TESTS = """
from treadmill.pytest_plugin import FAKE_ATTR


def test_fails_away_from_the_menu(at_menu, request):
    getattr(request.config, FAKE_ATTR).deaf = True
    at_menu.events.feed(b"Loading IO handler: TR_BASIC\\r\\n")
    assert at_menu.u64_trace is not None and at_menu.u64_trace.running
    raise AssertionError("on purpose")


def test_passes_away_from_the_menu(at_menu):
    at_menu.link.launch("/A.PRG")        # leaves the board busy; teardown resets it, routinely
"""


def test_a_run_snapshots_a_failed_test_with_its_trace_and_not_a_passing_one(pytester: pytest.Pytester,
                                                                          u64_lab: Path):  # noqa: F811
    pytester.makeconftest('pytest_plugins = ["treadmill.pytest_plugin"]')
    pytester.makepyfile(test_run=RUN_TESTS)
    result = pytester.runpytest("--station", "u", "--reports", str(u64_lab / "reports"), "-p", "no:anyio",
                                "-p", "no:cacheprovider", "--no-video", "--u64-trace")
    result.assert_outcomes(passed=1, failed=1)
    snaps = list((u64_lab / "reports").rglob("snapshot.json"))
    assert len(snaps) == 1 and "fails_away" in str(snaps[0])
    record = json.loads(snaps[0].read_text(encoding="utf-8"))
    assert record["why"] == "the test failed, and its board was away from its menu"
    assert record["trace"] == "trace.bin" and record["errors"] == []
