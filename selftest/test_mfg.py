"""The manufacturing test without hardware: its checks one by one, the board
log, and whole sessions against fake boards, passing and halting."""

import csv
import io
import json
import socket
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import numpy as np

from selftest.fake_bench import SD_ROOT, FakeBench
from selftest.fake_board import BANNER as FAKE_BANNER
from selftest.fake_board import FAKE_PACKAGES
from selftest.fake_programs import DARK_GREY, GREEN, LIGHT_GREEN, YELLOW, ExpPort, ExtPorts, checker_screen
from selftest.fake_programs import RED as REU_RED
from selftest.synth import calibrated, frame_of
from selftest.test_firmware import host_slot, with_host
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from treadmill.c64.screen import (
    CHARSET_LOWER_UPPER, COLOR_RAM, SCREEN_BYTES, SCREEN_RAM_DEFAULT, VIC_BORDER, screen_rows,
)
from treadmill.cli import EXIT_FAILED, EXIT_OK, main
from treadmill.firmware.hexinfo import EPC_STATUS_MARK, MAIN_BASE, XPT_STATUS_MARK, encode_hex, inspect_hex
from treadmill import mfg
from treadmill.link.banner import parse_banner
from treadmill.link.transport import ByteStream
from treadmill.link.trlink import DRAIN_S, Link
from treadmill.mfg import (
    CSV_FIELDS, CIA1_ICR, EPC_EARLY_PRESS, EPC_ENDED, FAIL, HELLO, IGETIN, INSTRUCTIONS, LAUNCHED, NO_KEY, NOT_RUN, PASS, RED, RESET_BUTTON,
    SET_STANDARD,
    SID, BoardLog, BoardRecord, Console, Ctx, MfgProfile, RealBench, StepFailed, VideoKit, hold_epc_prompt,
    _ntp_stamp, arrival, clock_delta, clock_problem, ntp_offset, pc_clock_offset, utc_at,
    ReuView, compare_sd, epc_reason, firmware_problems, reu_verdict, reu_view, run_session, sd_snapshot,
    package_golden_text, package_rows, same_host, sout_cause, xpt_reason, xpt_serial,
)
from treadmill.observe.capture import CaptureTimeout
from treadmill.observe.channels import ScreenChannel
from treadmill.report.artifacts import RunDir
from treadmill.station import load_station
from treadmill.station.kbd import KbdNotFound
from treadmill.station.u64 import U64Error

BANNER = "  FW: {v}\r\n      {d}, {t}\r\n  Teensy: 816MHz 50.0C  UID: 1\r\n  C64  NTSC Vid  60 Hz\n  Boot: complete\n"


def _hex(path: Path, version: str = "TeensyROM+ v0.9", date: str = "Oct 30 2026", time_: str = "10:00:00",
         host: bytes | None = None, status_lines: bool = False) -> Path:
    pad = b"\x00" * 8
    image = (pad + version.encode() + b"\x00" + pad + date.encode() + b"\x00" + pad + time_.encode() + b"\x00" + pad)
    if status_lines:
        image += EPC_STATUS_MARK + b"\n\x00" + XPT_STATUS_MARK + b"PASS\n\x00" + pad
    text = encode_hex(MAIN_BASE, image)
    path.write_text(with_host(text, host) if host is not None else text)
    return path


def _page(packages=FAKE_PACKAGES) -> list[str]:
    """The Installed Extension page's rows as far as the package golden looks: rows 12 on."""
    rows = [""] * 25
    rows[12:12 + len(packages)] = packages
    return rows


def _profile(folder: Path, extra: str = "", status_lines: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    _hex(folder / "factory.hex", status_lines=status_lines)
    (folder / "vms_packages.screen.txt").write_text(package_golden_text(_page()), encoding="utf-8")
    (folder / "sd_root.json").write_text(json.dumps({"entries": SD_ROOT}), encoding="utf-8")
    path = folder / "trplus.toml"
    path.write_text('factory_hex = "factory.hex"\nepc_timeout_s = 30\nxpt_pass_timeout_s = 30\n'
                    'reu_timeout_s = 30\nntp_server = ""\n' + extra, encoding="utf-8")
    return path


def _console() -> tuple[Console, io.StringIO]:
    out = io.StringIO()
    return Console(out=out, color=False), out


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


# -- checks that need no board ------------------------------------------------------------------

def test_firmware_is_held_to_the_factory_hex(tmp_path: Path):
    expected = inspect_hex(_hex(tmp_path / "f.hex"))
    good = parse_banner(BANNER.format(v="TeensyROM+ v0.9", d="Oct 30 2026", t="10:00:00"))
    assert firmware_problems("main", good, expected) == []
    tagged = parse_banner(BANNER.format(v="TeensyROM+ v0.9-tim*", d="Oct 30 2026", t="10:00:00"))
    problems = firmware_problems("main", tagged, expected)
    assert any("tagged" in p for p in problems) and any("uncommitted" in p for p in problems)
    assert any("version" in p for p in problems)
    assert firmware_problems("main", tagged, inspect_hex(_hex(tmp_path / "t.hex", "TeensyROM+ v0.9-tim*")),
                             require_release=False) == []
    rebuilt = parse_banner(BANNER.format(v="TeensyROM+ v0.9", d="Oct 31 2026", t="10:00:00"))
    assert firmware_problems("main", rebuilt, expected) == [
        "built Oct 31 2026, 10:00:00, expected Oct 30 2026, 10:00:00"]
    assert any("minimal" in p for p in firmware_problems("minimal", good, expected))
    plain = parse_banner(BANNER.format(v="TeensyROM v0.9", d="Oct 30 2026", t="10:00:00"))
    assert any("not a TR+" in p for p in firmware_problems("main", plain, expected))


def test_the_hello_clock_against_utc():
    noon = datetime(2026, 11, 11, 12, 5, 0, tzinfo=timezone.utc)
    assert clock_delta(HELLO.search("Hello from TR at: 00:05:00 pm"), noon) == 0      # 12 o'clock prints as 00
    assert clock_delta(HELLO.search("Hello from TR at: 00:05:00 am"), noon) == -43200
    midnight = datetime(2026, 11, 12, 0, 0, 1, tzinfo=timezone.utc)
    assert clock_delta(HELLO.search("Hello from TR at: 11:59:59 pm"), midnight) == -2  # across the day's end
    assert clock_delta(HELLO.search("hello from tr at: 03:07:09 PM"), datetime(2026, 1, 1, 15, 8, 9,
                                                                                tzinfo=timezone.utc)) == -60


def test_the_hello_line_arrival():
    chunks = [(1.0, b"menu\r\n"), (2.0, b"\r\nHello from"), (3.0, b" TR at: 10:49:13 pm\n")]
    text = b"".join(c for _, c in chunks).decode("latin-1")
    assert arrival(chunks, HELLO.search(text).start()) == 2.0      # split across two chunks: its first byte's
    assert arrival(chunks, 5) == 1.0 and arrival(chunks, 6) == 2.0
    with pytest.raises(ValueError):
        arrival(chunks, len(text))
    before = datetime.now(timezone.utc)
    assert abs((utc_at(time.monotonic() - 2.0, 10.0) - before).total_seconds() - 8.0) < 0.5
    assert abs((utc_at(time.monotonic(), None) - datetime.now(timezone.utc)).total_seconds()) < 0.5


def test_the_clock_problem_named():
    assert clock_problem(-1.8, 5, False, True) is None
    assert "the time fetch" in clock_problem(-6.0, 5, False, True)
    assert clock_problem(3601, 5, False, True) == ("the board's clock reads UTC+1:00, +1 s off: "
                                                  "its timezone setting is not UTC")
    assert "reads UTC+0:30, -2 s off" in clock_problem(1798, 5, None, True)
    assert "reads UTC-5:00, -1 s off" in clock_problem(-18001, 5, False, True)
    assert "reads UTC-11:00 or UTC+13:00," in clock_problem(-39601, 5, False, True)     # no date on the line
    assert "reads UTC-12:00 or UTC+12:00," in clock_problem(-43200, 5, False, True)
    assert "the time fetch" in clock_problem(3600, 5, True, True)      # settings at defaults: no timezone
    assert "the time fetch" in clock_problem(600, 5, False, True)
    assert clock_problem(600, 5, False, False).endswith("; this PC's clock was not checked against NTP")
    # The screen showed the time fetch fail: the clock was never set, so no timezone reading of it either.
    for delta in (17455, 3601):
        assert clock_problem(delta, 5, False, True, "NTP Response timeout!") == (
            f"the time fetch over Ethernet failed (the screen showed 'NTP Response timeout!'): the board's clock "
            f"is {delta:+d} s from UTC")
    assert clock_problem(-1.8, 5, False, True, "RTC not updated") is None


class FakeNtp:
    """An SNTP server on localhost whose clock is ``offset_s`` ahead of this
    PC's, or one that fails: ``silent``, ``stale`` (a reply to some other
    request) or ``kod`` (a kiss-of-death, stratum 0)."""

    def __init__(self, offset_s: float = 0.0, fault: str | None = None):
        self.offset_s, self.fault = offset_s, fault
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.requests = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.stop.is_set():
            try:
                data, addr = self.sock.recvfrom(512)
            except OSError:
                continue
            self.requests += 1
            if self.fault == "silent":
                continue
            now = _ntp_stamp(time.time() + self.offset_s)
            origin = bytes(8) if self.fault == "stale" else data[40:48]
            stratum = 0 if self.fault == "kod" else 2
            self.sock.sendto(bytes([0x24, stratum]) + bytes(22) + origin + now + now, addr)

    def __enter__(self) -> "FakeNtp":
        return self

    def __exit__(self, *exc) -> None:
        self.stop.set()
        self.thread.join()
        self.sock.close()


def test_this_pcs_clock_against_ntp():
    with FakeNtp(10.0) as server:
        assert ntp_offset("127.0.0.1", server.port) == pytest.approx(10.0, abs=0.05)
        assert server.requests == 3
    for fault in ("silent", "stale", "kod"):
        with FakeNtp(10.0, fault) as server:
            assert ntp_offset("127.0.0.1", server.port, samples=2, timeout=0.2) is None, fault
            assert server.requests == 2


def test_the_session_says_what_it_knows_of_this_pcs_clock(monkeypatch):
    console, out = _console()
    assert pc_clock_offset("", console) is None and "not checked against NTP" in out.getvalue()
    monkeypatch.setattr(mfg, "ntp_offset", lambda server: None)
    assert pc_clock_offset("pool.ntp.org", console) is None and "No time from pool.ntp.org" in out.getvalue()
    monkeypatch.setattr(mfg, "ntp_offset", lambda server: 0.4)
    assert pc_clock_offset("pool.ntp.org", console) == 0.4
    assert "This PC's clock is 0.4 s behind pool.ntp.org." in out.getvalue()
    monkeypatch.setattr(mfg, "ntp_offset", lambda server: -12.5)
    assert pc_clock_offset("pool.ntp.org", console) == -12.5
    assert "12.5 s ahead of pool.ntp.org; boards are checked against NTP's time" in out.getvalue()


def test_sd_root_compare():
    golden = [{"type": "dir", "name": "APPS"}, {"type": "file", "name": "MPE.TRH", "size": 10},
              {"type": "file", "name": "VMS", "size": 1}]
    card = [{"type": "dir", "name": "APPS"}, {"type": "file", "name": "MPE.TRH", "size": 9},
            {"type": "dir", "name": "VMS"}, {"type": "file", "name": "junk.prg", "size": 3},
            {"type": "dir", "name": "System Volume Information"}]
    assert compare_sd(card, golden, ("System Volume Information",)) == [
        "extra junk.prg", "MPE.TRH is 9 bytes, expected 10", "VMS is a dir, expected a file"]
    assert compare_sd(golden[:1], golden) == ["missing MPE.TRH", "missing VMS"]
    assert compare_sd(golden, golden) == []


def test_snapshot_skips_dotfiles_and_the_cli_writes_it(tmp_path: Path, capsys):
    master = tmp_path / "image"
    (master / "APPS").mkdir(parents=True)
    (master / "MPE.TRH").write_bytes(b"x" * 7)
    (master / ".hidden").write_text("no")
    assert sd_snapshot(master)["entries"] == [{"type": "dir", "name": "APPS"},
                                              {"type": "file", "name": "MPE.TRH", "size": 7}]
    out = tmp_path / "golden" / "sd_root.json"
    assert main(["mfg", "--snapshot-sd", str(master), "--out", str(out)]) == EXIT_OK
    assert json.loads(out.read_text(encoding="utf-8"))["entries"][1]["name"] == "MPE.TRH"
    assert "2 root entries" in capsys.readouterr().out


def test_test_program_parsers():
    text = ("$ff over $ff @ $c000: 0 bad of 4096 bytes  CLEAN\r\n"
            "$ff over $00 @ $c000: 3 bad of 16384 bytes\n  worst page: 2, unchanged: 0, xor mask $04\n"
            "$00/$ff alt over $00 @ $c000: 0 bad of 16384 bytes, pre-fill 2 bad\n"
            "  no read on pass 2: C64 bus not clocking\n")
    lines, stall = xpt_serial(text)
    assert lines == [("$ff over $ff @ $c000: 0 bad of 4096 bytes", "CLEAN"),
                     ("$ff over $00 @ $c000: 3 bad of 16384 bytes", "BAD"),
                     ("$00/$ff alt over $00 @ $c000: 0 bad of 16384 bytes, pre-fill 2 bad", "BAD")]
    assert stall == "no read on pass 2: C64 bus not clocking"
    # A line is read once its newline is in: "  CLEAN" is a printf of its own, and a read can end before it.
    assert xpt_serial("$ff over $ff @ $c000: 0 bad of 4096 bytes")[0] == []
    assert xpt_serial("$ff over $ff @ $c000: 0 bad of 4096 bytes  CLEAN\n")[0] == [
        ("$ff over $ff @ $c000: 0 bad of 4096 bytes", "CLEAN")]
    assert LAUNCHED.search("Remote Launch:\nP: /Test+Diags\nF: REU-Chec") is None
    assert LAUNCHED.search("F: REU-Checker v1.0\r\n").group(1) == "REU-Checker v1.0"
    assert xpt_reason(["TeensyROM+ v0.9 Test", "IRQ Test OK", "NMI Test NMI not detected",
                       " Expansion Port Test Failed! "]) == "NMI Test NMI not detected"
    assert epc_reason("Ethernet connected\nCould not init SD\n External Port Check Failed!") == "Could not init SD"


def test_profile_paths_and_refusals(tmp_path: Path):
    path = _profile(tmp_path / "mfg", 'sd_ignore = ["x"]\n')
    p = MfgProfile.load(path)
    assert p.factory_hex == tmp_path / "mfg" / "factory.hex" and p.log == tmp_path / "mfg" / "boards.csv"
    assert p.sd_ignore == ("x",) and p.xpt_passes == 3 and p.require_release
    path.write_text(path.read_text(encoding="utf-8") + "colour = 1\n", encoding="utf-8")
    with pytest.raises(Exception, match="unknown key"):
        MfgProfile.load(path)


def test_board_log_header_once_and_a_fallback_when_refused(tmp_path: Path):
    console, out = _console()
    record = BoardRecord(1, "COM9", "19300001", datetime(2026, 11, 11, 9, 30, 0), result=PASS)
    log = BoardLog(tmp_path / "boards.csv", "20261111-093000", console)
    log.append(record)
    log.append(record)
    assert (tmp_path / "boards.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    rows = _rows(tmp_path / "boards.csv")
    assert len(rows) == 2 and rows[0]["chip_id"] == "19300001" and rows[0]["start"] == "2026-11-11 09:30:00"
    assert rows[0]["power_up"] == NOT_RUN and rows[0]["result"] == PASS
    locked = tmp_path / "locked.csv"
    locked.mkdir()                              # a path that cannot be opened for writing, as Excel's lock does
    target = BoardLog(locked, "20261111-093000", console).append(record)
    assert target.name == "locked-20261111-093000.csv" and len(_rows(target)) == 1
    assert "could not be written" in out.getvalue()


def test_a_board_log_from_before_a_new_column_is_rewritten_under_the_new_header(tmp_path: Path):
    """The log of the first sessions has no host column: its rows keep their
    values under the new header, the column blank in them, and the new row
    lines up with it."""
    console, _ = _console()
    old_fields = [f for f in CSV_FIELDS if f != "host"] + ["retired"]
    path = tmp_path / "boards.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, old_fields)
        writer.writeheader()
        writer.writerow({f: "" for f in old_fields} | {"chip_id": "21135440", "result": FAIL, "reu": FAIL,
                                                       "evidence": "old", "retired": "kept"})
    record = BoardRecord(1, "COM9", "19300001", datetime(2026, 11, 30, 9, 0, 0), result=PASS)
    record.steps["host"].status = PASS
    BoardLog(path, "20261130-090000", console).append(record)
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == list(CSV_FIELDS) + ["retired"]
        rows = list(reader)
    assert rows[0]["chip_id"] == "21135440" and rows[0]["reu"] == FAIL and rows[0]["host"] == ""
    assert rows[0]["evidence"] == "old" and rows[0]["retired"] == "kept"
    assert rows[1]["chip_id"] == "19300001" and rows[1]["host"] == PASS and rows[1]["retired"] in ("", None)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf") and not list(tmp_path.glob("*.tmp"))
    BoardLog(path, "20261130-090000", console).append(record)           # now current: appended as is
    assert len(_rows(path)) == 3


def test_the_package_rows_kept_for_the_golden():
    rows = _page(FAKE_PACKAGES + (" Msg: extension exited",))
    rows[5], rows[21] = "   MHS MPE  ABI 2  services $0020", "----"
    kept = package_rows(rows)
    assert kept[12:17] == list(FAKE_PACKAGES) and kept[17] == "" and kept[5] == "" and kept[21] == ""
    text = package_golden_text(rows)
    body = [ln for ln in text.splitlines() if ln.startswith("|")]
    assert text.startswith("% ") and len(body) == 25 and body[0] == "|*|" and body[21] == "|*|"
    assert "|  MPE        mpe" in body[14] and body[17].strip("| ") == ""
    from treadmill.observe.golden import Golden, compare
    assert compare(package_rows(_page()), Golden.parse(text)) == []


def test_the_host_line_compare():
    assert same_host("MHS MPE  ABI 2  services $0020", "MHS MPE  ABI 2  services $0020")
    assert same_host("mhs mpe abi 2 services $0020", "MHS MPE  ABI 2  services $0020")
    assert not same_host("None installed.", "MHS MPE  ABI 2  services $0020")
    assert not same_host("MHS MPE  ABI 1  services $0020", "MHS MPE  ABI 2  services $0020")


def _bench_on(monkeypatch, states: list[list[tuple[str, str]]],
              keyboard: str | None = None) -> tuple[RealBench, io.StringIO]:
    """A RealBench whose USB shows ``states`` in turn, one per look, the
    looks 5 s apart on its clock."""
    seq, now, t = iter(states), [], [0.0]

    def ports():
        now[:] = next(seq, now)
        t[0] += 5.0
        return list(now)

    monkeypatch.setattr(mfg, "list_teensyrom_ports", ports)
    monkeypatch.setattr(mfg, "BOARD_POLL_S", 0.0)
    console, out = _console()
    bench = RealBench(console, keyboard)
    bench.clock = lambda: t[0]
    return bench, out


def test_a_teensyrom_on_usb_before_the_session_is_never_taken(monkeypatch):
    """Backlog 27: the boards on USB at the start are known by chip id, so
    one that leaves USB and comes back, on its port or another (its machine
    power-cycled, a treadmill run reflashing it), is not taken for the next
    board. A board under test switched on early stays skipped too, as the
    warning says. A PJRC device that names no chip id is never a board."""
    other, early, new = (("COM3", "TEENSYROM-SERIAL-11111111"), ("COM4", "TEENSYROM-SERIAL-22222222"),
                         ("COM5", "TEENSYROM-SERIAL-33333333"))
    keyboard = ("COM6", "12345678")
    bench, out = _bench_on(monkeypatch, [[other, early, keyboard], [other, early, keyboard], [keyboard],
                                         [("COM7", other[1]), keyboard], [("COM7", other[1]), early, keyboard, new]])
    assert bench.wait_for_board() == ("COM5", "33333333")
    assert "COM3 (chip id 11111111), COM4 (chip id 22222222), COM6 (chip id ?)" in out.getvalue()
    assert "skipped for this session" in out.getvalue() and "start again" in out.getvalue()


def test_a_board_under_test_on_at_the_start_is_taken_after_its_c64_is_switched_off_and_on(monkeypatch):
    """The test C64 was on when the session started, so its board was
    skipped with another machine's. The station's keyboard board is powered
    by the test C64: the skipped board that leaves USB with it is the board
    under test, and is taken when it comes back. The other machine's board,
    which left USB on its own earlier, stays skipped."""
    other, early = ("COM3", "TEENSYROM-SERIAL-11111111"), ("COM4", "TEENSYROM-SERIAL-22222222")
    kbd = ("COM9", "C64USBKEYBOARD_14470230")
    bench, out = _bench_on(monkeypatch, [[other, early, kbd], [other, early, kbd], [early, kbd],
                                         [other, early, kbd], [other], [other, early, kbd]], keyboard="14470230")
    assert bench.wait_for_board() == ("COM4", "22222222")
    text = out.getvalue()
    assert "COM3 (chip id 11111111), COM4 (chip id 22222222). A board under test among them is taken once " \
           "its C64 is switched off and on again." in text
    assert "COM9" not in text and "start again" not in text
    assert "Chip id 22222222 left USB with the station's keyboard board" in text and "11111111 left" not in text
    assert bench.others == {"11111111"}


class _Looks:
    """USB and the capture as a script of looks, the last one repeating:
    ``gone`` where the board is off USB, ``dark`` where the capture shows
    its no-signal pattern (None: a capture that counts no such frames)."""

    def __init__(self, gone: list[bool], dark: list[bool] | None = None):
        self._gone, self._dark, self.look, self._frames = gone, dark, 0, 0
        self.video = SimpleNamespace(source=self if dark is not None else SimpleNamespace())

    @property
    def no_signal_frames(self) -> int:
        self._frames += self._dark[min(self.look, len(self._dark) - 1)]
        return self._frames

    def gone(self, port: str) -> bool:
        answer = self._gone[min(self.look, len(self._gone) - 1)]
        self.look += 1
        return answer


def test_a_c64_switched_off_and_on_at_once_still_counts_as_its_board_removed(monkeypatch):
    """A C64 Ultimate's power cycle had the TR+ back on USB 3.4 s after it
    left, inside REAPPEAR_S, with the capture on its no-signal pattern from
    0.03 s after it left: the picture going is what says the C64 was
    switched off, so the wait ends at the first look that finds the board
    off USB, and the same board back on is the next board."""
    monkeypatch.setattr(mfg, "BOARD_POLL_S", 0.0)
    console, out = _console()
    looks = _Looks(gone=[False, True, True, False], dark=[False, True])
    mfg.wait_removed(looks, console, looks.video, "COM5", "33333333")
    assert looks.look == 2 and out.getvalue() == ""


def test_a_tr_that_restarts_by_itself_is_not_taken_for_removed(monkeypatch):
    """The TR+ drops off USB at each hand-over of its restart (two of them
    caught here) with the picture up throughout: said once, and the wait
    goes on until the C64 is switched off, six looks in."""
    monkeypatch.setattr(mfg, "BOARD_POLL_S", 0.0)
    console, out = _console()
    looks = _Looks(gone=[True, True, False, True, False, False, True], dark=[False] * 6 + [True])
    mfg.wait_removed(looks, console, looks.video, "COM5", "33333333")
    assert looks.look == 7
    assert out.getvalue().count("Chip id 33333333 left USB and came back: taken for a TR+ that restarted") == 1


def test_a_capture_that_counts_no_no_signal_frames_leaves_the_time_away(monkeypatch):
    """With nothing to say whether the C64 was switched off, a board back on
    USB sooner than REAPPEAR_S is taken for one that restarted by itself,
    the operator told how long a power-off has to last, and one that stays
    away that long was removed."""
    monkeypatch.setattr(mfg, "BOARD_POLL_S", 0.0)
    monkeypatch.setattr(mfg, "REAPPEAR_S", 0.2)
    console, out = _console()
    looks = _Looks(gone=[True, False, True])
    t0 = time.monotonic()
    mfg.wait_removed(looks, console, looks.video, "COM5", "33333333")
    assert time.monotonic() - t0 >= 0.2 and out.getvalue().count("restarted by itself") == 1
    assert "If it was powered off, leave it off for 0.2 s." in out.getvalue()


# -- whole sessions against fake boards ----------------------------------------------------------------

def test_a_passing_board_through_the_cli(lab: Path, capsys):  # noqa: F811
    profile = _profile(lab / "mfg")
    code = main(["mfg", "--station", "s1", "--profile", str(profile), "--reports", str(lab / "reports"),
                 "--boards", "1"])
    out = capsys.readouterr().out
    assert code == EXIT_OK, out
    rows = _rows(lab / "mfg" / "boards.csv")
    assert len(rows) == 1
    row = rows[0]
    assert row["result"] == PASS and row["chip_id"] == "19300001" and row["c64_marked"] == "yes", row
    assert all(row[s] == PASS for s in ("power_up", "firmware", "host", "external_ports", "external_reset",
                                        "expansion_port", "sd_root", "reu"))
    assert row["led_ethernet"] == "y" and row["led_tr"] == "y" and abs(float(row["epc_time_delta_s"])) < 5
    folder = Path(row["evidence"])
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert result["fw_version"] == "TeensyROM+ v0.9" and result["fresh_eeprom"] is False
    assert {"open", "menu", "host", "epc_launch", "epc_prompt", "epc_hello", "epc_verdict", "led_ethernet", "led_tr",
            "reset_press", "reset_follow", "reset_menu", "reset_listing", "xpt_launch", "xpt1_lines",
            "xpt1_prompt", "xpt1_verdict", "xpt3_key", "xpt_menu", "sd_list", "reu_launch", "reu_up",
            "reu_last_change", "reu_checker", "reu_menu", "finish"} <= set(result["waits"])
    assert (folder / "serial.log").is_file() and (folder / "expansion_port_3.screen.txt").is_file()
    assert "Hello from TR at:" in (folder / "serial.log").read_text(encoding="latin-1")
    assert "#### " in out and "Board 1 PASSED" in out and "1 board(s): 1 passed, 0 failed" in out
    assert "TR+ manufacturing test: PASS" not in out          # that summary goes to the C64, not the console
    run = json.loads((folder.parent.parent / "run.json").read_text(encoding="utf-8"))
    assert run["mode"] == "mfg" and run["counts"]["PASS"] == 1
    assert run["pc_clock"] == {"ntp_server": "", "offset_s": None}


def test_the_extension_host_is_held_to_the_factory_hex(lab: Path):  # noqa: F811
    """The factory hex puts MHS MPE in the slot. A board flashed with the
    release hex has the same version and build stamp and an empty slot: it
    fails at step 3, the later steps not run and its screen marked. A board
    whose Installed Extension page names the host passes."""
    profile_path = _profile(lab / "mfg")
    _hex(lab / "mfg" / "factory.hex", host=host_slot())
    profile = MfgProfile.load(profile_path)
    console, out = _console()
    mpe = "MHS MPE  ABI 2  services $0020"
    broken = FAKE_PACKAGES[:2] + (" !MPE        mpe",) + FAKE_PACKAGES[3:] + (" !MPE: module file bad or missing",)
    bench = FakeBench(console, boards=[{}, {"extension_host": mpe},
                                       {"extension_host": mpe, "extension_packages": broken}])
    seen = []
    power_on = bench._power_on

    def keep():
        power_on()
        seen.append(bench.fake)
    bench._power_on = keep
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=3, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"] == {PASS: 1, FAIL: 2, "ABORTED": 0}
    assert summary["expected"]["host"] == "MHS MPE  ABI 2  services $0020"
    failed, passed, bad_card = _rows(profile.log)
    assert bad_card["failed_step"] == "Extension host" and bad_card["reason"] == (
        "the /VMS package list's row 14 reads '!MPE        mpe', expected 'MPE        mpe' (and 1 more row)")
    assert (Path(bad_card["evidence"]) / "installed_extension.screen.txt").is_file()
    assert failed["failed_step"] == "Extension host" and failed["firmware"] == PASS and failed["host"] == FAIL
    assert failed["reason"] == ("the Installed Extension page shows 'None installed.', "
                                "expected 'MHS MPE  ABI 2  services $0020'")
    assert failed["external_ports"] == NOT_RUN and failed["c64_marked"] == "yes"
    screen = bytes(seen[0].memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES])
    assert screen_rows(screen)[24].startswith("FAIL 3 Extension host")
    assert passed["result"] == PASS and passed["host"] == PASS
    assert seen[1].menu.settings_page is None                         # back at the menu after the page
    assert "Extension host: MHS MPE  ABI 2  services $0020" in out.getvalue()
    assert "[3] Extension host" in out.getvalue()


def test_without_a_package_golden_the_first_board_leaves_one_to_check(lab: Path):  # noqa: F811
    """A board whose last extension launch shows (` Msg:`) still matches;
    with no golden the board fails at step 3 and its rows wait in its
    evidence folder, the last-launch row left out."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    profile.vms_golden.unlink()
    console, _ = _console()
    bench = FakeBench(console, boards=[{"extension_packages": FAKE_PACKAGES + (" Msg: extension exited",)}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"), boards=1,
                    log=lambda m: None)
    finally:
        video.close()
    row = _rows(profile.log)[0]
    candidate = Path(row["evidence"]) / "vms_packages.screen.txt"
    assert row["failed_step"] == "Extension host" and row["reason"] == (
        f"no package-list golden at {profile.vms_golden}; this board's is {candidate}: check it, then copy it there")
    candidate.replace(profile.vms_golden)
    from treadmill.observe.golden import Golden, compare
    assert compare(package_rows(_page()), Golden.load(profile.vms_golden)) == []


def test_a_new_images_package_golden_taken_from_one_board_through_the_cli(lab: Path, capsys):  # noqa: F811
    """A card of a new image adds a package: its rows replace the golden,
    the changed row shown and the old golden kept as .bak. The same rows
    again leave the golden as it is."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    old = package_golden_text(_page(FAKE_PACKAGES[:4]))
    profile.vms_golden.write_text(old, encoding="utf-8")
    args = ["mfg", "--station", "s1", "--profile", str(lab / "mfg" / "trplus.toml"), "--snapshot-vms"]
    assert main(args) == EXIT_OK
    out = capsys.readouterr().out
    assert "  TRITARI    a26,a52,a78" in out and "row 16: (blank)  ->  TRITARI    a26,a52,a78" in out
    assert profile.vms_golden.with_name("vms_packages.screen.txt.bak").read_text(encoding="utf-8") == old
    from treadmill.observe.golden import Golden, compare
    assert compare(package_rows(_page()), Golden.load(profile.vms_golden)) == []
    assert main(args) == EXIT_OK
    assert "left as it was" in capsys.readouterr().out
    assert not profile.log.exists()                           # a snapshot is not a tested board


def test_the_package_golden_is_never_taken_from_a_wrong_board_or_a_broken_card(lab: Path):  # noqa: F811
    profile = MfgProfile.load(_profile(lab / "mfg"))
    before = profile.vms_golden.read_text(encoding="utf-8")
    broken = FAKE_PACKAGES[:2] + (" !MPE        mpe",) + FAKE_PACKAGES[3:] + (" !MPE: module file bad or missing",)
    cases = [({"banner": FAKE_BANNER.replace("Oct 30", "Oct 31")}, "not the factory hex's firmware: built Oct 31"),
             ({"extension_host": "MHS MPE  ABI 2  services $0020"},
              "the Installed Extension page shows 'MHS MPE  ABI 2  services $0020', expected 'None installed.'"),
             ({"extension_packages": broken},
              "the firmware refuses a package on this card ('!MPE        mpe' and 1 more); nothing written"),
             ({"extension_packages": ()}, "the page lists no /VMS package")]
    for plan, reason in cases:
        console, _ = _console()
        bench = FakeBench(console, boards=[plan])
        with pytest.raises(mfg.SnapshotRefused) as e:
            mfg.snapshot_vms(load_station("s1"), profile, bench, console, log=lambda m: None)
        assert str(e.value).startswith(reason), (plan, str(e.value))
        assert bench.fake.menu.settings_page is None or "banner" in plan       # the page closed again
    assert profile.vms_golden.read_text(encoding="utf-8") == before
    assert not profile.vms_golden.with_name("vms_packages.screen.txt.bak").exists()


def test_the_reu_checker_read_by_its_colors():
    cal = calibrated()

    def view(kb=512, done=8, testing=None, error_bank=None, working_ink=LIGHT_GREEN, border=GREEN):
        codes, colors = checker_screen(kb, done, testing, error_bank, working_ink)
        image = frame_of(np.frombuffer(codes, np.uint8), np.frombuffer(colors, np.uint8), CHARSET_LOWER_UPPER,
                         background=DARK_GREY, border=border)
        return reu_view(image, cal)

    v = view()
    assert v.cells.startswith("G" * 8 + ".") and v.cells.count("G") == 8 and v.working and v.border_green
    assert reu_verdict(v, 8) is None
    v = view(error_bank=3)
    assert v.cells.startswith("GGGRGGGG.") and "R" not in v.cells[8:]
    assert reu_verdict(v, 8) == "the REU checker shows an error in the bank at 192K"
    v = view(kb=256, done=2, testing=2)
    assert v.cells.startswith("GG..") and v.cells.count("G") == 2
    assert reu_verdict(view(kb=256, done=4), 8) == "the REU checker found 256K, expected 512K"
    assert not view(working_ink=YELLOW).working and not view(border=REU_RED).border_green
    assert reu_verdict(view(working_ink=YELLOW), 8) == "the REU checker's 'THE REU IS WORKING!' line is not green"
    rest = "." * (256 - 9)
    assert reu_verdict(ReuView("GG.GGGGG." + rest, True, True), 8).endswith("(wrong at 128K)")
    assert reu_verdict(ReuView("G" * 9 + rest, True, True), 8) == "the REU checker found 576K, expected 512K"


def test_failures_halt_and_mark_the_screen(lab: Path):  # noqa: F811
    """Four boards: one fails the Expansion Port test's second pass, one has
    no SD card, one's clock is an hour off, one's REU shows an error. Each
    stops at its step with the later steps not run, its screen marked (the
    REU's on the menu, after a reset), and a row in the log."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    bench = FakeBench(console, boards=[{"xpt_fail_pass": 2}, {"epc_fail": "sd"}, {"clock_offset_s": 600},
                                       {"reu_fail": True}])
    seen = []
    power_on = bench._power_on

    def keep():
        power_on()
        seen.append(bench.fake)
    bench._power_on = keep
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=4, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"] == {PASS: 0, FAIL: 4, "ABORTED": 0}
    rows = _rows(profile.log)
    assert [r["failed_step"] for r in rows] == ["Expansion Port", "External Ports", "External Ports", "REU"]
    assert rows[0]["reason"] == "pass 2: $ff: 3/4096 Failed"
    assert rows[1]["reason"] == "Could not init SD"
    assert "s from UTC: the time fetch" in rows[2]["reason"] and rows[2]["led_ethernet"] == ""
    assert rows[3]["reason"] == "the REU checker shows an error in the bank at 192K" and rows[3]["sd_root"] == PASS
    for row in rows:
        assert row["result"] == FAIL and row["c64_marked"] == "yes"
    for row in rows[:3]:
        assert row["reu"] == NOT_RUN and row["sd_root"] == NOT_RUN
    assert rows[0]["external_ports"] == PASS and rows[1]["external_reset"] == NOT_RUN
    bank_map = (Path(rows[3]["evidence"]) / "reu.colors.txt").read_text(encoding="utf-8").splitlines()[1]
    assert bank_map[3] == "R" and "R" not in bank_map[4:]
    for fake, step in zip(seen, ("FAIL 6 Expansion Port", "FAIL 4 External Ports", "FAIL 4 External Ports",
                                 "FAIL 8 REU")):
        assert fake.memory[VIC_BORDER] == RED and fake.memory[VIC_BORDER + 1] == RED
        assert fake.memory[CIA1_ICR] == 0x01 and not any(fake.memory[SID:SID + 0x19])   # chords played, silent
        screen = bytes(fake.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES])
        assert screen_rows(screen)[24].startswith(step) and screen[0] & 0x80 == 0     # the banner turned back
        assert all(c >= 0x80 for c in screen[24 * 40:])
        assert fake.memory[COLOR_RAM + 24 * 40] == 7
    assert out.getvalue().count("#####") >= 4 and "Could not init SD" in out.getvalue()
    assert "Board 4 FAILED" in out.getvalue()


def test_the_led_answers_come_from_the_c64(lab: Path):  # noqa: F811
    """Three boards' operators answer on the C64's keyboard: a stray key then
    N for the Ethernet LED; Y then N; Y then nothing. While the questions are
    up GETIN goes through the no-key stub, so no key ends the test, whose exit
    would log "Button detected" as an external reset does."""
    profile = MfgProfile.load(_profile(lab / "mfg", "led_timeout_s = 1\n"))
    console, out = _console()
    bench = FakeBench(console, boards=[{"leds": ["qn"]}, {"leds": ["y", "n"]}, {"leds": ["y"]}])
    seen = []
    power_on = bench._power_on

    def keep():
        power_on()
        seen.append(bench.fake)
    bench._power_on = keep
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=3, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"] == {PASS: 0, FAIL: 3, "ABORTED": 0}
    rows = _rows(profile.log)
    assert [r["failed_step"] for r in rows] == ["External Ports"] * 3
    assert [r["reason"] for r in rows] == ["the Ethernet green LED is off (operator)", "the TR LED is off (operator)",
                                           "no Y or N for the TR LED on the C64's keyboard within 1 s"]
    assert [(r["led_ethernet"], r["led_tr"]) for r in rows] == [("n", ""), ("y", "n"), ("y", "")]
    for fake, row in zip(seen, rows):
        assert row["c64_marked"] == "yes"
        assert fake.memory[IGETIN:IGETIN + 2] == b"\x3e\x03"
        assert fake.memory[0x033E:0x033E + len(NO_KEY)] == NO_KEY
        assert "Button detected" not in (Path(row["evidence"]) / "serial.log").read_text(encoding="latin-1")
    assert "answer the questions at the bottom of the C64's screen" in out.getvalue()


def test_the_getin_vector_changes_by_one_byte():
    """The stub goes at the vector's own low byte, so only the high byte is
    written: a 6510 between the two fetches of JMP ($032A) sees GETIN or the
    stub, never a third address. A low byte that puts no stub in the cassette
    buffer is refused before anything is written."""
    class Link:
        def __init__(self, vector: bytes):
            self.vector, self.writes = vector, []

        def read_memory(self, address, length, drain=None):
            assert (address, length) == (IGETIN, 2)
            return self.vector

        def write_memory(self, address, data, drain=None):
            self.writes.append((address, bytes(data)))

    c = SimpleNamespace(link=Link(b"\x3e\xf1"))
    hold_epc_prompt(c)
    assert c.link.writes == [(0x033E, NO_KEY), (IGETIN + 1, b"\x03")]
    for vector in (b"\x10\xf1", b"\xfa\xf1"):
        c.link = Link(vector)
        with pytest.raises(StepFailed, match="GETIN vector"):
            hold_epc_prompt(c)
        assert c.link.writes == []


def test_why_the_tr_gave_up_on_a_message():
    """The TR+ waits 3 s for the C64 to take each message unless a button
    cut the wait short: lines closer than that, or 'Button detected' with
    them, are a press; lines a wait apart, or one alone for two waits, a C64
    that stopped."""
    assert sout_cause([], False, 100.0) is None
    assert sout_cause([10.0, 10.01], False, 10.1) == "press"
    assert sout_cause([10.0], True, 10.1) == "press"
    assert sout_cause([10.0], False, 12.0) is None
    assert sout_cause([10.0, 13.05], False, 13.1) == "stopped"
    assert sout_cause([10.0], False, 16.0) == "stopped"


def test_the_buttons_are_asked_for_once_the_c64_shows_its_prompt(lab: Path, monkeypatch):  # noqa: F811
    """On the bench the operator pressed MENU during Ethernet init, as the
    console had just asked: the TR+ dropped the test's messages, 7
    'Sout Timeout!' lines in 3 s, and went back to its menu, and mfg blamed
    the C64. The press is now asked for once video shows the prompt, and a
    press made before it anyway is named; a C64 that stops taking messages
    is still named as one."""
    monkeypatch.setattr(mfg, "SOUT_DECIDE_S", 1.0)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"epc_prompt_after_s": 1.5}, {"epc_press_early": True}, {"epc_sout": True}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=3, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    assert [r["result"] for r in rows] == [PASS, FAIL, FAIL]
    assert [r["reason"] for r in rows[1:]] == [
        EPC_EARLY_PRESS, "the C64 stopped taking the TR+'s messages (serial: 'Sout Timeout!')"]
    waits = json.loads((Path(rows[0]["evidence"]) / "result.json").read_text(encoding="utf-8"))["waits"]
    assert waits["epc_prompt"] >= 1.5


def test_keys_lost_frames_and_an_early_expansion_port_fail(lab: Path, monkeypatch):  # noqa: F811
    """What an operator and a capture do to the tests.
    1. A key on the C64 as mfg first reads the verdict waits in the buffer:
       GETIN is held as soon as the Hello line is in, and each question
       empties the buffer once it shows.
    2. A key as the prompt shows, before anything sent can land, ends the
       test, and the step says so.
    3. A key pressed as a question goes up does not answer it.
    4. Lost frames while the buttons are awaited are waited out.
    5. An Expansion Port pass that stops at its address test, with no serial
       line, fails on its screen's reason without waiting for serial.
    Boards 1, 3 and 4 say N to the TR LED, so each stops at that question."""
    monkeypatch.setattr(mfg, "VERDICT_S", 2.0)
    monkeypatch.setattr(mfg, "BLIND_INSTRUCT_S", 1.0)       # every frame of the prompt is lost
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    bench = FakeBench(console, boards=[{"epc_key": "verdict", "leds": ["y", "n"]}, {"epc_key": "prompt"},
                                       {"leds": ["y", "n"], "led_early": "y"},
                                       {"buttons_after_s": 1.0, "leds": ["y", "n"]}, {"xpt_early_fail_pass": 1}])
    lost = []
    read_video = ScreenChannel.read_video

    def flaky(self, frame=None):
        program = bench.fake.program
        if isinstance(program, ExtPorts) and program.waiting:
            lost.append(1)
            raise CaptureTimeout("no frame from the capture")
        return read_video(self, frame)
    monkeypatch.setattr(ScreenChannel, "read_video", flaky)
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=5, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    led_off = "the TR LED is off (operator)"
    assert [r["reason"] for r in rows] == [led_off, EPC_ENDED, led_off, led_off,
                                           "pass 1: Miscompare at $0010: Exp $04, Rd $00"]
    assert [r["failed_step"] for r in rows] == ["External Ports"] * 4 + ["Expansion Port"]
    assert [(r["led_ethernet"], r["led_tr"]) for r in rows[:4]] == [("y", "n"), ("", ""), ("y", "n"), ("y", "n")]
    assert lost and all(r["c64_marked"] == "yes" for r in rows)


def test_the_port_tests_own_lines_stand_in_for_video(lab: Path, monkeypatch):  # noqa: F811
    """Firmware whose port tests send their own lines, on a station with no
    video at all:
    1. A port that fails is failed on its line, with the reason the screen
       shows, not run out as a button that was not detected.
    2. The operator is told to press once MENU is awaited, not at launch,
       so a slow Ethernet init does not take the press early. The board
       passes both port tests and stops at the REU checker, which needs video.
    3. An Expansion Port pass whose Teensy half stops at its address test
       fails at once, naming the stage.
    4. A press made early anyway is still named, though the MENU wait's
       line follows the messages it dropped."""
    monkeypatch.setattr(mfg, "NO_VIDEO_SETTLE_S", 0.2)
    profile = MfgProfile.load(_profile(lab / "mfg", status_lines=True))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"status_lines": True, "epc_fail": "usb"},
                                       {"status_lines": True, "epc_prompt_after_s": 1.5},
                                       {"status_lines": True, "xpt_early_fail_pass": 1},
                                       {"status_lines": True, "epc_press_early": True}])
    run_session(load_station("s1"), profile, bench, console, VideoKit(None, None, None), RunDir(lab / "reports"),
                boards=4, log=lambda m: None)
    rows = _rows(profile.log)
    assert [r["failed_step"] for r in rows] == ["External Ports", "REU", "Expansion Port", "External Ports"]
    assert rows[3]["reason"] == EPC_EARLY_PRESS
    assert rows[0]["reason"] == "Could not init USB"
    assert rows[1]["external_ports"] == PASS and rows[1]["expansion_port"] == PASS
    assert rows[1]["reason"] == "the REU checker's verdict needs the video channel"
    assert rows[2]["reason"] == "pass 1: Miscompare at $0010: Exp $04, Rd $00 (Walking ones address Test)"
    waits = [json.loads((Path(r["evidence"]) / "result.json").read_text(encoding="utf-8"))["waits"] for r in rows]
    assert waits[1]["epc_prompt"] >= 1.5 and waits[2]["xpt1_lines"] < 2


def test_this_pcs_clock_is_measured_for_each_board(lab: Path, monkeypatch):  # noqa: F811
    """The PC's offset from NTP is measured again before each board, so a
    clock set mid-session (as the warning says to) is not corrected twice.
    Here NTP's second answer puts the fake board's exact clock 100 s fast."""
    offsets = [0.0, -100.0]
    monkeypatch.setattr(mfg, "ntp_offset", lambda server: offsets.pop(0))
    profile = replace(MfgProfile.load(_profile(lab / "mfg")), ntp_server="pool.ntp.org")
    console, out = _console()
    bench = FakeBench(console, boards=[{"leds": ["y", "n"]}, {"leds": ["y", "n"]}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=2, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    assert rows[0]["reason"] == "the TR LED is off (operator)"
    assert offsets == [] and 98 <= float(rows[1]["epc_time_delta_s"]) <= 100   # whole seconds: 0 to 2 s behind
    assert rows[1]["reason"].endswith("s from UTC: the time fetch over Ethernet, or the RTC")
    assert "This PC's clock is 100.0 s ahead of pool.ntp.org" in out.getvalue()


def test_a_passing_board_waits_only_for_stray_bytes(lab: Path, monkeypatch):  # noqa: F811
    """The link's fixed drain before every command was about a third of a
    passing board's time. With drain_when_pending a command waits only when
    the board sent something unasked first: the Hello line, the lines after a
    reset, a pass's pattern lines, the REU launch. The menu here draws its
    listings an item at a time, as the bench's does, so a launch read with no
    drain before it lands mid-draw."""
    switch: list[bool] = []          # each command's drain_when_pending
    stray: list[bytes] = []          # what each settle found waiting
    send, settle = Link._send, ByteStream.settle

    def counted_send(self, data, drain=DRAIN_S):
        switch.append(self.drain_when_pending)
        return send(self, data, drain)

    def counted_settle(self, quiet, limit):
        stale, quiet_ok = settle(self, quiet, limit)
        stray.append(stale)
        return stale, quiet_ok
    monkeypatch.setattr(Link, "_send", counted_send)
    monkeypatch.setattr(ByteStream, "settle", counted_settle)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"menu_draws_by_item": True}])
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    after = switch[switch.index(True):]           # Board.open's probe comes before the switch
    assert all(after) and len(after) > 100
    assert len(stray) == len(after) and sum(1 for stale in stray if stale) <= 10


def test_serial_since_extends_its_last_answer_and_starts_over_for_a_new_mark_or_link():
    chunks = [(0.0, b"one\n"), (0.0, b"two\n")]
    c = Ctx(*([None] * 10))
    c.board = SimpleNamespace(link=SimpleNamespace(stream=SimpleNamespace(tap=SimpleNamespace(chunks=chunks))))
    assert c.serial_since(0) == "one\ntwo\n"
    chunks.append((0.0, b"three\n"))
    assert c.serial_since(0) == "one\ntwo\nthree\n"
    assert c.serial_since(1) == "two\nthree\n"
    replaced = [*chunks, (0.0, b"four\n")]          # a reconnect: a new list, the old chunks first
    c.board.link.stream.tap.chunks = replaced
    assert c.serial_since(1) == "two\nthree\nfour\n"


def test_a_lost_frame_while_a_pass_shows_its_prompt_is_waited_out(lab: Path, monkeypatch):  # noqa: F811
    """Backlog 28: after a pass's serial lines, the wait for its prompt reads
    video only. A lost frame there failed a good board with the capture's
    message, and marked its screen by DMA in the middle of the bus test."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{}])
    lost = []
    read_video = ScreenChannel.read_video

    def flaky(self, frame=None):
        if isinstance(bench.fake.program, ExpPort) and bench.fake.program.passes and not lost:
            lost.append(1)
            raise CaptureTimeout("no frame from the capture")
        return read_video(self, frame)
    monkeypatch.setattr(ScreenChannel, "read_video", flaky)
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert lost and summary["counts"][PASS] == 1, summary["boards"][0]["reason"]


def test_a_c64_in_the_other_standard_is_set_right_and_its_board_starts_over(lab: Path):  # noqa: F811
    """The station tests in NTSC. A Kawari C64 left in PAL by other work on
    the bench made every video check misread, and its REU checker fail a good
    board. The board is not failed or logged: the operator sets the C64, and
    the same board starts over under its number, here after a second PAL
    power-on."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    pal = FAKE_BANNER.replace("NTSC Vid  60 Hz", "PAL Vid  50 Hz")
    bench = FakeBench(console, boards=[{"banner": pal}, {"banner": pal}, {}])
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    assert [r["result"] for r in rows] == [PASS] and summary["counts"] == {PASS: 1, FAIL: 0, "ABORTED": 0}
    wrong = "the C64 runs PAL, and this station tests in NTSC"
    result = json.loads((Path(rows[0]["evidence"]) / "result.json").read_text(encoding="utf-8"))
    assert result["n"] == 1 and result["restarts"] == [wrong, wrong]
    text = out.getvalue()
    assert text.count("The C64 runs PAL, and this station tests in NTSC.") == 2
    assert text.count(INSTRUCTIONS[SET_STANDARD]) == 2 and "Board 1 PASSED" in text and "FAIL" not in text


def _keyboard_station(lab: Path, kawari_open: str | None = "PAL") -> None:
    """s1 with a Kawari and a keyboard board to switch it; the station says
    J1 open gives ``kawari_open``, or says nothing."""
    said = f'kawari_open = "{kawari_open}"\n' if kawari_open else ""
    (lab / "data" / "stations" / "kbm.toml").write_text(
        'id = "kbm"\nrig = "rigA"\n[machine]\nid = "bench"\nmodel = "C64"\nhas_kawari = true\n'
        f'[tr]\nuid = "19277260"\n[keyboard]\nchip = "14470230"\n{said}', encoding="utf-8")


def _bottom_row_at_reset(bench: FakeBench) -> list[tuple[str, bool, set[int]]]:
    """The C64's bottom row as each of its resets lands, the operator's or
    the keyboard board's: its text, whether all of it is in reverse video,
    and its colors."""
    seen, power_on = [], bench._power_on

    def watched():
        power_on()
        fake, reset = bench.fake, bench.fake.external_reset

        def snap():
            screen = bytes(fake.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES])
            seen.append((screen_rows(screen)[24].rstrip(), all(c & 0x80 for c in screen[24 * 40:]),
                         set(fake.memory[COLOR_RAM + 24 * 40:COLOR_RAM + SCREEN_BYTES])))
            reset()
        fake.external_reset = bench.kbd.on_reset = snap
    bench._power_on = watched
    return seen


def test_the_keyboard_board_switches_the_standard_and_resets_the_c64(lab: Path):  # noqa: F811
    """Backlog 16: the external reset is the keyboard board's R, with nobody
    at the bench, so nobody is asked for it, on the console or on the C64.
    A C64 powered on in PAL is switched by V, and the board starts over
    without leaving USB: one power-on."""
    _keyboard_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    pal = FAKE_BANNER.replace("NTSC Vid  60 Hz", "PAL Vid  50 Hz")
    bench = FakeBench(console, boards=[{"banner": pal}])
    shown = _bottom_row_at_reset(bench)
    video = bench.video_kit()
    try:
        summary = run_session(load_station("kbm"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    assert summary["boards"][0]["restarts"] == ["the C64 runs PAL, and this station tests in NTSC"]
    assert bench.count == 1 and bench.kbd.switches == ["closed"] and bench.kbd.resets == [50000]
    text = out.getvalue()
    assert "The keyboard board switches the C64 to NTSC (V closed)" in text
    assert INSTRUCTIONS[SET_STANDARD] not in text and INSTRUCTIONS[RESET_BUTTON] not in text
    assert shown[-1][0] == " Both LEDs on." and not any(INSTRUCTIONS[RESET_BUTTON] in row for row, _, _ in shown)


@pytest.mark.parametrize("kawari_open", ["NTSC", None])
def test_the_switch_flips_j1_from_where_it_is_whatever_the_station_says(lab: Path, kawari_open):  # noqa: F811
    """The Kawari C64 powered on in PAL with J1 open: its saved model is PAL.
    A station that says J1 open gives NTSC, or says nothing, still gets the
    C64 to NTSC with one V, and a wrong kawari_open is named."""
    _keyboard_station(lab, kawari_open)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    pal = FAKE_BANNER.replace("NTSC Vid  60 Hz", "PAL Vid  50 Hz")
    bench = FakeBench(console, boards=[{"banner": pal}])
    video = bench.video_kit()
    try:
        summary = run_session(load_station("kbm"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    assert bench.count == 1 and bench.kbd.switches == ["closed"]
    text = out.getvalue()
    named = 'J1 open gives PAL on this Kawari, not NTSC: set kawari_open = "PAL" in the station file.'
    assert (named in text) == (kawari_open == "NTSC")
    assert INSTRUCTIONS[SET_STANDARD] not in text


def test_a_switch_that_does_not_take_gets_one_try_then_the_operator(lab: Path):  # noqa: F811
    """V answers OK but the C64 stays PAL: the keyboard board is not asked
    again, the operator is, and the next power-on comes up in NTSC."""
    _keyboard_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    pal = FAKE_BANNER.replace("NTSC Vid  60 Hz", "PAL Vid  50 Hz")
    bench = FakeBench(console, boards=[{"banner": pal}, {}])
    bench._video = lambda setting: None
    video = bench.video_kit()
    try:
        summary = run_session(load_station("kbm"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    wrong = "the C64 runs PAL, and this station tests in NTSC"
    assert summary["boards"][0]["restarts"] == [wrong, wrong] and bench.count == 2
    text = out.getvalue()
    assert text.count("The keyboard board switches the C64 to NTSC (V closed)") == 1
    assert "The C64 still runs PAL after a switch, so the operator sets it." in text
    assert text.count(INSTRUCTIONS[SET_STANDARD]) == 1


def test_a_keyboard_board_that_cannot_reset_or_switch_leaves_both_to_the_operator(lab: Path):  # noqa: F811
    """The operator is asked for the reset where the LED questions were, on
    the C64's bottom row, as well as on the console."""
    _keyboard_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    pal = FAKE_BANNER.replace("NTSC Vid  60 Hz", "PAL Vid  50 Hz")
    bench = FakeBench(console, boards=[{"banner": pal}, {}], kbd_fitted={"tod"})
    shown = _bottom_row_at_reset(bench)
    video = bench.video_kit()
    try:
        summary = run_session(load_station("kbm"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    text = out.getvalue()
    assert ("The keyboard board did not switch the C64: it has tod fitted, and the switch needs kawari and "
            "reset.") in text
    assert "The keyboard board did not reset the C64: it has no reset output fitted." in text
    assert INSTRUCTIONS[SET_STANDARD] in text and INSTRUCTIONS[RESET_BUTTON] in text
    assert bench.count == 2 and bench.kbd.switches == [] and bench.kbd.resets == []
    assert shown == [(" " + INSTRUCTIONS[RESET_BUTTON], True, {mfg.YELLOW})]


def test_a_keyboard_board_that_is_not_on_usb_leaves_the_reset_to_the_operator(lab: Path):  # noqa: F811
    """The station names a keyboard board and none is on USB: the console
    says why, and the operator is asked for the reset on the C64's bottom
    row and on the console."""
    _keyboard_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    bench = FakeBench(console)
    shown = _bottom_row_at_reset(bench)

    def missing(station):
        raise KbdNotFound(f"no keyboard board with chip id {station.keyboard.chip} on USB")
    bench.open_keyboard = missing
    video = bench.video_kit()
    try:
        summary = run_session(load_station("kbm"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=1, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"][PASS] == 1, summary["boards"][0]["reason"]
    assert shown == [(" " + INSTRUCTIONS[RESET_BUTTON], True, {mfg.YELLOW})]
    text = out.getvalue()
    assert "The keyboard board did not reset the C64: no keyboard board with chip id" in text
    assert INSTRUCTIONS[RESET_BUTTON] in text and bench.kbd.resets == []


class _UltimateBoard:
    """A board in a C64 Ultimate: ext_reset is its REST reset, which ``error`` makes fail."""

    def __init__(self, error: Exception | None = None):
        self.error, self.resets = error, 0
        self.kbd_problem = self.u64_problem = None
        self.station = SimpleNamespace(has=lambda *caps: True, keyboard=None,
                                       rig=SimpleNamespace(u64_url="http://u64.invalid"))

    def ext_reset(self) -> None:
        self.resets += 1
        if self.error is not None:
            raise self.error


class _Operator:
    def __init__(self):
        self.asked = 0

    def apply(self, board) -> None:
        self.asked += 1


def test_a_c64_ultimate_resets_by_rest_without_the_operator():
    console, out = _console()
    board, operator = _UltimateBoard(), _Operator()
    mfg.KeyboardReset(operator, console).apply(board)
    assert board.resets == 1 and operator.asked == 0 and out.getvalue() == ""


def test_a_rest_reset_that_fails_goes_to_the_operator():
    console, out = _console()
    board = _UltimateBoard(U64Error("the C64 Ultimate does not answer PUT /v1/machine:reset (timed out)"))
    operator = _Operator()
    mfg.KeyboardReset(operator, console).apply(board)
    assert board.resets == 1 and operator.asked == 1
    assert "The C64 Ultimate did not reset the C64: the C64 Ultimate does not answer" in out.getvalue()


def test_a_failed_time_fetch_is_named_in_the_clock_failure(lab: Path):  # noqa: F811
    """The bench has no RTC battery, so a board whose time fetch over
    Ethernet failed reads the RTC's count since power-on (00:00:14 am on the
    bench, +17455 s). The screen says the fetch failed, and so does the reason."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"time_fetch": "timeout", "clock_offset_s": 17455}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=1, log=lambda m: None)
    finally:
        video.close()
    row = _rows(profile.log)[0]
    assert row["failed_step"] == "External Ports" and row["reason"].startswith(
        "the time fetch over Ethernet failed (the screen showed 'NTP Response timeout!'): the board's clock is +17")


def test_a_c64_that_stops_fails_its_board_at_once(lab: Path, monkeypatch):  # noqa: F811
    """What serial and video show of a C64 that stopped, each ending its
    step then rather than at a timeout: the TR+ giving up on a message
    ('Sout Timeout!'), a line printed in a loop (board 5's '?Stat: c3'), the
    External Ports test stuck before its prompt, the C64 resetting with no
    'Button detected', and the jiffy clock standing still under the LED
    questions."""
    monkeypatch.setattr(mfg, "EPC_PROMPT_S", 2.0)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"xpt_sout_pass": 2}, {"xpt_flood_pass": 3}, {"epc_hang": True},
                                       {"reset_sense": False}, {"jiffy_stopped": True, "leds": []}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=5, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    assert [(r["failed_step"], r["reason"]) for r in rows] == [
        ("Expansion Port", "pass 2: the C64 stopped taking the TR+'s messages (serial: 'Sout Timeout!')"),
        ("Expansion Port", "pass 3: the C64 kept writing $C3 (its reply to a message, rsContinue) to the TR+'s "
                           "status register: serial repeated '?Stat: c3' 50 times in a row"),
        ("External Ports", "the External Ports test showed no button prompt and no fail line within 2 s"),
        ("External reset", "the C64 reset (its screen changed), but the TR+ did not sense it: no 'Button "
                           "detected' on serial"),
        ("External Ports", "the C64 stopped during the LED questions: its jiffy clock stood still for 1 s")]
    seconds = [json.loads((Path(r["evidence"]) / "result.json").read_text(encoding="utf-8"))["steps"] for r in rows]
    assert seconds[1]["expansion_port"]["seconds"] < 10 and seconds[3]["external_reset"]["seconds"] < 10


def test_a_board_whose_tr_loops_is_marked_on_the_menu_after_a_reset(lab: Path):  # noqa: F811
    """Board 5 on the bench: after pass 3's TR+ half the C64 printed " OK" in
    a loop and wrote its message reply ($C3) to the status register each
    time, and the TR+ printed '?Stat: c3' for each, 26,001 times. A DMA
    command never sees serial go quiet then, and a pause would not hold, so
    the C64 is reset and the menu marked; the frames are the ones from the
    failure, kept before the reset."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"xpt_flood_pass": 3}])
    seen = []
    power_on = bench._power_on

    def keep():
        power_on()
        seen.append(bench.fake)
    bench._power_on = keep
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=1, log=lambda m: None)
    finally:
        video.close()
    row = _rows(profile.log)[0]
    assert row["reason"].startswith("pass 3: the C64 kept writing $C3") and row["c64_marked"] == "yes"
    folder = Path(row["evidence"])
    assert json.loads((folder / "result.json").read_text(encoding="utf-8"))["reset_before_mark"] is True
    assert (folder / "frames.png").is_file() and "?Stat: c3" in (folder / "serial.log").read_text(encoding="latin-1")
    fake = seen[0]
    assert fake.memory[VIC_BORDER] == RED and not fake.flooding
    assert screen_rows(bytes(fake.memory[SCREEN_RAM_DEFAULT:SCREEN_RAM_DEFAULT + SCREEN_BYTES]))[24].startswith(
        "FAIL 6 Expansion Port")


def test_a_board_that_stops_answering_says_what_it_is_doing(lab: Path, monkeypatch):  # noqa: F811
    """Board 3 on the bench: the menu launch's first DMA read got no reply,
    logged as the link's bare 'read of $D018: no reply from the board', and
    marking it waited out another 5 s. The reason now says whether the TR+
    left USB, restarted, or stays on USB silent, and a silent board is not
    marked. Board 1 goes silent at the launch; board 2 leaves USB there."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{}, {}])
    launch, boards = mfg.launch_from_menu, []

    def stop_then_launch(c, path):
        if path == mfg.EPC_PATH:
            boards.append(bench.fake)
            if len(boards) == 1:
                bench.fake.silent = True
            else:
                bench.fake.power_off()
        return launch(c, path)
    monkeypatch.setattr(mfg, "launch_from_menu", stop_then_launch)
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=2, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    launch_failed = "could not launch TeensyROM External Ports Test from the menu: "
    assert [r["reason"] for r in rows] == [
        launch_failed + "the TR+ stopped answering on USB: it is still on USB, and a firmware check got no "
                        "reply; the C64 still shows the menu",
        launch_failed + "the TR+ left USB"]
    assert [r["c64_marked"] for r in rows] == ["no", "no"]
    finish = json.loads((Path(rows[0]["evidence"]) / "result.json").read_text(encoding="utf-8"))["waits"]["finish"]
    assert finish < 1.0                                              # no 5 s spent trying to mark it


class _RestartingBench(FakeBench):
    """Board 1's TR+ leaves USB by itself once its verdict is in and is back
    two looks later, the C64 on throughout; only then does the operator
    switch it off."""
    looks: int | None = None

    def do(self, action: str) -> None:
        if action == mfg.CONNECT and self.fake is not None and self.fake.powered:
            raise AssertionError("the next board was asked for with the last one still in the C64")
        if action == mfg.POWER_OFF and self.count == 1:
            self.console.instruct(INSTRUCTIONS[action])
            self.looks = 0                      # asked, and not reaching for the switch yet
            return
        super().do(action)

    def gone(self, port: str) -> bool:
        if self.looks is None:
            return super().gone(port)
        self.looks += 1
        if self.looks <= 4:
            return self.looks <= 2              # away while it restarts, then back at the menu
        self.looks = None
        self.fake.power_off()                   # the operator, now
        return True


def test_a_board_that_restarts_by_itself_after_its_verdict_is_not_tested_again(lab: Path, monkeypatch):  # noqa: F811
    """A bench TR+ whose hot key 2 held a Game Boy ROM, on a C64 Ultimate:
    the REU step failed on the launch line, the file went to the extension
    host, which handed the machine back, and the TR+ dropped off USB for a
    moment at each hand-over on the way. The session took a drop for the
    board removed and the board back for the next one, and failed it again
    and again until Ctrl+C. Now it says the TR+ restarted and waits for the
    power-off; board 2 is the next board plugged in."""
    monkeypatch.setattr(mfg, "BOARD_POLL_S", 0.01)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    bench = _RestartingBench(console, boards=[{"hot_key_2": "/_ROMs/Game Boy/A Game.gb"}, {}])
    video = bench.video_kit()
    try:
        summary = run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=2, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"] == {PASS: 1, FAIL: 1, "ABORTED": 0}
    rows = _rows(profile.log)
    assert rows[0]["failed_step"] == "REU" and rows[0]["reason"] == (
        "hot key 2 launched 'A Game.gb', not the REU checker: the settings are not at their defaults")
    assert rows[1]["result"] == PASS and rows[1]["chip_id"] != rows[0]["chip_id"]
    text = out.getvalue()
    assert text.count("a TR+ that restarted by itself") == 1
    assert text.index("a TR+ that restarted by itself") < text.index("=== Board 2 ===")
    assert text.count("Settings are not reset: station s1 does not allow it (allow_eeprom_reset).") == 1


def _reset_station(lab: Path) -> None:
    """s1, allowed to reset a board's settings."""
    (lab / "data" / "stations" / "rst.toml").write_text(
        'id = "rst"\nrig = "rigA"\nallow_eeprom_reset = true\n[machine]\nid = "bench"\nmodel = "C64"\n'
        '[tr]\nuid = "19277260"\n', encoding="utf-8")


def test_a_board_used_before_is_reset_to_its_defaults_and_passes(lab: Path):  # noqa: F811
    """A bench TR+ whose hot key 2 held another file failed the REU step. On
    a station that allows the settings reset, step 3 sends it to every board
    whose firmware, host and packages are the factory's, and the hot key,
    read from the EEPROM at the press, launches the REU checker in the same
    pass. The reply's last line comes after the board's flash writes, later
    than serial going quiet, and is waited for. A TeensyROM that is not the
    factory's (another machine's, switched on mid-session) fails step 3
    first and keeps its settings. (A station that does not allow the reset
    says so and sends nothing: the session before this one.)"""
    _reset_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, out = _console()
    bench = FakeBench(console, boards=[{"extension_host": "MHS MPE  ABI 2  services $0020"},
                                       {"hot_key_2": "/_ROMs/Game Boy/A Game.gb", "reset_reply_gap_s": 1.0}, {}])
    seen = []
    power_on = bench._power_on

    def keep():
        power_on()
        seen.append(bench.fake)
    bench._power_on = keep
    video = bench.video_kit()
    try:
        summary = run_session(load_station("rst"), profile, bench, console, video, RunDir(lab / "reports"),
                              boards=3, log=lambda m: None)
    finally:
        video.close()
    assert summary["counts"] == {PASS: 2, FAIL: 1, "ABORTED": 0}
    rows = _rows(profile.log)
    assert rows[0]["failed_step"] == "Extension host"
    assert [fake.letters for fake in seen] == [[], ["e"], ["e"]]
    result = json.loads((Path(rows[1]["evidence"]) / "result.json").read_text(encoding="utf-8"))
    assert result["steps"]["host"]["detail"].endswith("; settings reset to defaults")
    assert result["waits"]["settings_reset"] >= 1.0     # 0.3 s of quiet ends the send; the last line is waited for
    assert "Settings are not reset" not in out.getvalue()


def test_a_board_that_does_not_answer_the_settings_reset_fails_at_the_host_step(lab: Path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mfg, "SETTINGS_RESET_S", 0.5)
    _reset_station(lab)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"no_reset_reply": True}])
    video = bench.video_kit()
    try:
        run_session(load_station("rst"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=1, log=lambda m: None)
    finally:
        video.close()
    row = _rows(profile.log)[0]
    assert row["result"] == FAIL and row["failed_step"] == "Extension host" and row["external_ports"] == NOT_RUN
    assert row["reason"] == "no reply to the settings reset on serial within 0.5 s"


def test_a_pass_screen_with_a_bit_wrong_fails_and_says_which_way(lab: Path):  # noqa: F811
    """Board 5's pass 2 on the bench showed "Waliing" and "Tralsition", bit 1
    low in two codes, and passed: only "Passed." and serial were checked. The
    whole screen is now held to the test's, and the reason says where the bit
    went: in the C64's screen memory (a second DMA read and video agree), or
    in the TR+'s first read of it alone."""
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"xpt_bit_pass": 2}, {"xpt_dma_bit_pass": 2}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=2, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    head = ("pass 2: the screen reads 'Waliing ones address Test OK' where the test prints 'Walking ones address "
            "Test OK', data bit 1 low in 2 character(s)")
    assert [r["reason"] for r in rows] == [
        head + ": a second DMA read and video show it too, so the C64 took the TR+'s message text with data bit 1 "
               "low",
        head + ": a second DMA read shows the test's text, so the TR+'s first DMA read of the screen had data "
               "bit 1 low"]
    assert (Path(rows[1]["evidence"]) / "expansion_port_2.again.screen.txt").is_file()


def test_the_external_ports_test_waits_for_the_usb_drive(lab: Path, monkeypatch):  # noqa: F811
    """The External Ports test gives the USB thumb drive 1.5 s from when it
    reaches it; started 5 s after power-on it failed a good board twice on
    the bench, with a stick not yet up. A stick that mounts a moment later
    now passes; one that never does fails before the test, saying so."""
    monkeypatch.setattr(mfg, "USB_READY_S", 3.0)
    profile = MfgProfile.load(_profile(lab / "mfg"))
    console, _ = _console()
    bench = FakeBench(console, boards=[{"usb_ready_after_s": 1.5}, {"usb_ready_after_s": None}])
    video = bench.video_kit()
    try:
        run_session(load_station("s1"), profile, bench, console, video, RunDir(lab / "reports"),
                    boards=2, log=lambda m: None)
    finally:
        video.close()
    rows = _rows(profile.log)
    assert [r["result"] for r in rows] == [PASS, FAIL]
    assert rows[1]["failed_step"] == "External Ports" and rows[1]["reason"] == (
        "the USB drive did not come up within 3 s (the TR+'s listing of it: 'Directory not found. (Error 5)')")
    waits = json.loads((Path(rows[0]["evidence"]) / "result.json").read_text(encoding="utf-8"))["waits"]
    assert waits["usb_ready"] > 0.5
