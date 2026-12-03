"""A C64 Ultimate's bus trace: the debug stream received and decoded, idread's
cartridge reads judged from it (the u64trace probe), and the trace's tail
in a crash snapshot."""

import time

import numpy as np
import pytest

import treadmill.observe.u64trace as u64trace_module
from selftest.fake_u64 import FakeUltimate
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_u64 import _open, u64_lab  # noqa: F401  (the C64U station and its fake Ultimate)
from treadmill.observe.u64trace import BA, ENTRY, PHI2, TraceRecorder, cpu, decode, text
from treadmill.probes.u64trace import U64TraceProbe, judge, rom_banks
from treadmill.station.u64 import U64Error
from treadmill.station.u64snap import take
from treadmill.sweeps import SweepError

RD, WR = 0xFF, 0xFE         # every line high, PHI2 high: a CPU read, a CPU write


def _entries(rows) -> np.ndarray:
    return np.array([(a, d, f) for a, d, f in rows], dtype=ENTRY)


def _crt(banks: dict[int, bytes]) -> bytes:
    """A CRT file with a ROML chip per bank, as build.py lays one out."""
    head = b"C64 CARTRIDGE   " + (0x40).to_bytes(4, "big") + b"\x01\x00" + (32).to_bytes(2, "big") + b"\x00\x01"
    head = head.ljust(0x40, b"\x00")
    chips = b"".join(b"CHIP" + (0x2010).to_bytes(4, "big") + b"\x00\x00" + bank.to_bytes(2, "big")
                     + (0x8000).to_bytes(2, "big") + (0x2000).to_bytes(2, "big") + image
                     for bank, image in banks.items())
    return head + chips


BANK0 = bytes(range(256)) * 32
BANK1 = bytes(b ^ 0xC0 for b in BANK0)


# -- decoding and judging -----------------------------------------------------------------------

def test_an_entry_is_address_data_and_the_bus_lines():
    e = decode([bytes.fromhex("cde5a5ff" "00de01fe" "0080097f")])
    assert [(int(x["addr"]), int(x["data"]), int(x["flags"])) for x in e] == \
        [(0xE5CD, 0xA5, 0xFF), (0xDE00, 0x01, 0xFE), (0x8000, 0x09, 0x7F)]
    assert len(cpu(e)) == 2
    assert text(e).splitlines() == ["E5CD A5 R", "DE00 01 W", "8000 09 R VIC"]


def test_rom_banks_come_from_the_crt_s_roml_chips():
    assert rom_banks(_crt({0: BANK0, 1: BANK1})) == {0: BANK0, 1: BANK1}


def test_reads_are_judged_by_the_bank_written_and_the_io2_byte_written():
    rows = [(0x8000, 0x00, RD),                           # before any bank write: not judged
            (0xDE00, 0x00, WR), (0x8001, 0x01, RD), (0x8102, 0x02, RD),
            (0xDE00, 0x01, WR), (0x8001, 0x01 ^ 0xC0, RD), (0x8003, 0x03 ^ 0xC0 ^ 0x08, RD),   # bit 3 wrong
            (0xDF10, 0x55, RD),                           # never written: not judged
            (0xDF10, 0x41, WR), (0xDF10, 0x41, RD), (0xDF10, 0x43, RD),                       # bit 1 wrong
            (0xC000, 0x12, RD)]                           # RAM: not the cartridge's
    got = judge(_entries(rows), {0: BANK0, 1: BANK1})
    assert got == {"rom": 1, "rom_reads": 4, "io": 1, "io_reads": 2, "bits": {1: 1, 3: 1}, "unjudged": 2}


def test_vic_cycles_are_not_the_cpu_s_reads():
    rows = [(0xDE00, 0x00, WR), (0x8001, 0x77, RD & ~PHI2)]
    assert judge(_entries(rows), {0: BANK0})["rom_reads"] == 0


def test_a_read_a_badline_halted_is_not_judged():
    """With BA low the CPU repeats its read and takes nothing; the bus shows
    $FF (a C64 Ultimate's trace of idread, 43 such cycles a badline)."""
    rows = [(0xDE00, 0x00, WR), (0x825D, 0xFF, RD & ~BA), (0x825D, 0xFF, RD & ~BA), (0x825D, 0x5D, RD),
            (0xDF10, 0x41, WR), (0xDF10, 0xFF, RD & ~BA), (0xDF10, 0x41, RD)]
    got = judge(_entries(rows), {0: BANK0})
    assert (got["rom"], got["rom_reads"], got["io"], got["io_reads"]) == (0, 1, 0, 1)


# -- the recorder ------------------------------------------------------------------------------

@pytest.fixture
def streaming():
    u = FakeUltimate().start()
    trace = TraceRecorder(u.client())
    yield u, trace
    trace.stop()
    u.stop()


def test_the_recorder_starts_the_stream_and_keeps_its_datagrams(streaming):
    u, trace = streaming
    trace.start()
    mark = trace.mark()
    time.sleep(0.1)
    entries, lost = trace.since(mark)
    assert len(entries) > 0 and len(entries) % 360 == 0 and lost == 0
    assert set(int(a) for a in entries["addr"]) == {0xE5CD}
    assert u.streams[0].startswith("start 127.0.0.1:")
    trace.stop()
    assert u.streams[-1] == "stop" and not trace.running


def test_a_lost_datagram_is_counted(streaming):
    u, trace = streaming
    u.drop = {5, 6, 9}
    trace.start()
    time.sleep(0.05)
    _, lost = trace.since(0)
    assert lost == 3


def test_the_tail_is_the_last_entries(streaming):
    u, trace = streaming
    counter = iter(range(1, 1 << 30))
    u.trace_source = lambda: b"".join(np.array([(next(counter) & 0xFFFF, 0, RD)], dtype=ENTRY).tobytes()
                                      for _ in range(360))
    trace.start()
    time.sleep(0.05)
    tail = trace.tail(500)
    addrs = [int(a) for a in tail["addr"]]
    assert len(addrs) == 500 and addrs == list(range(addrs[0], addrs[0] + 500))


def test_a_stream_that_never_arrives_says_what_drops_it(streaming, monkeypatch):
    u, trace = streaming
    monkeypatch.setattr(u64trace_module, "FIRST_S", 0.3)
    u.stream_silent = True
    with pytest.raises(U64Error, match="firewall"):
        trace.start()
    assert u.streams[-1] == "stop" and not trace.running


def test_a_snapshot_carries_the_trace_tail(streaming, tmp_path):
    u, trace = streaming
    trace.start()
    time.sleep(0.05)
    record = take(u.client(), tmp_path, "a test", trace=trace)
    folder = tmp_path / "u64-snapshot"
    assert record["trace"] == "trace.bin" and record["entries"] > 0 and record["errors"] == []
    assert len((folder / "trace.bin").read_bytes()) == record["entries"] * 4
    assert (folder / "trace.txt").read_text(encoding="utf-8").splitlines()[-1] == "E5CD A5 R"
    assert u.pauses == ["pause", "resume"]


# -- the probe -----------------------------------------------------------------------------------

def test_the_probe_s_verdict_names_the_wrong_bits_and_a_hang(tmp_path):
    crt = tmp_path / "idread.crt"
    crt.write_bytes(_crt({0: BANK0, 1: BANK1}))
    probe = U64TraceProbe(None, crt)
    s = probe.verdict({"rom": 2, "rom_reads": 512, "io": 1, "io_reads": 256, "bits": {3: 2, 7: 1}, "unjudged": 0},
                      lost=4)
    assert (s.failures, s.samples) == (3, 768) and not s.hung
    assert s.note == "rom 2/512, io2 1/256, bits 3:2 7:1, 4 datagrams lost"
    hung = probe.verdict({"rom": 0, "rom_reads": 0, "io": 0, "io_reads": 0, "bits": {}, "unjudged": 0}, lost=0)
    assert hung.hung and probe._stalled


def test_a_sample_that_slowed_partway_fails_as_a_collapse(tmp_path):
    """The C64 hung half-way through the dwell: the reads it took were all
    right, and the sample still fails, as idread's own does."""
    crt = tmp_path / "idread.crt"
    crt.write_bytes(_crt({0: BANK0}))
    probe = U64TraceProbe(None, crt)
    probe.trace_rate = 70000.0
    half = {"rom": 0, "rom_reads": 18000, "io": 0, "io_reads": 17000, "bits": {}, "unjudged": 0}
    s = probe.verdict(half, lost=0, seconds=1.0, entries=1_000_000)
    assert s.hung and s.failures == 1 and probe._stalled and "stopped or slowed partway" in s.note
    full = {**half, "rom_reads": 36000, "io_reads": 36000}
    assert not probe.verdict(full, lost=0, seconds=1.0, entries=1_000_000).hung and not probe._stalled


def test_lost_datagrams_are_not_taken_for_a_slower_c64(tmp_path):
    crt = tmp_path / "idread.crt"
    crt.write_bytes(_crt({0: BANK0}))
    probe = U64TraceProbe(None, crt)
    probe.trace_rate = 70000.0
    got = {"rom": 0, "rom_reads": 18000, "io": 0, "io_reads": 17000, "bits": {}, "unjudged": 0}
    s = probe.verdict(got, lost=1400, seconds=1.0, entries=1400 * 360)        # half the datagrams lost
    assert not s.hung and s.note.endswith("1400 datagrams lost")


def test_the_ring_grows_to_hold_a_long_dwell(streaming):
    _, trace = streaming
    trace.start()
    time.sleep(0.05)
    before = trace.since(0)[0]
    trace.keep(30.0)
    assert trace._ring.maxlen >= 30 * 3000 and len(trace.since(0)[0]) >= len(before)


def test_a_power_cycle_starts_the_board_s_trace_again(u64_lab):
    board, _, u = _open()
    try:
        trace = TraceRecorder(board.u64)
        trace.start()
        board.u64_trace = trace
        board.power_cycle()
        assert [x.split()[0] for x in u.streams].count("start") == 2 and trace.running
        mark = trace.mark()
        time.sleep(0.05)
        assert len(trace.since(mark)[0]) > 0
        trace.stop()
    finally:
        board.close()


def test_a_snapshot_leaves_out_a_trace_that_stopped(streaming, tmp_path, monkeypatch):
    import treadmill.station.u64snap as snap_module

    u, trace = streaming
    monkeypatch.setattr(snap_module, "TRACE_STALE_S", 0.1)
    trace.start()
    u.stream_stop()
    time.sleep(0.3)
    record = take(u.client(), tmp_path, "a test", trace=trace)
    assert "trace" not in record and "the stream had stopped" in record["errors"][0]
    assert not (tmp_path / "u64-snapshot" / "trace.bin").exists()


def test_the_probe_needs_the_cpu_s_cycles_in_the_stream(u64_lab, tmp_path):
    board, _, u = _open()
    try:
        u.settings["Data Streams"]["Debug Stream Mode"] = "VIC Only"
        crt = tmp_path / "idread.crt"
        crt.write_bytes(_crt({0: BANK0}))
        with pytest.raises(SweepError, match="Debug Stream Mode is 'VIC Only'"):
            U64TraceProbe(board, crt).setup()
    finally:
        board.close()


def test_the_probe_needs_an_ultimate(lab, tmp_path):  # noqa: F811
    from treadmill.session import open_station
    crt = tmp_path / "idread.crt"
    crt.write_bytes(_crt({0: BANK0}))
    with open_station("s1", video=False, log=lambda _: None) as s:
        with pytest.raises(SweepError, match="no C64 Ultimate REST"):
            U64TraceProbe(s.board, crt).setup()
