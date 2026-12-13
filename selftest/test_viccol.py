"""The viccol probes: an Ultimax cartridge whose sprites the VIC's collision
registers judge. The cartridge's layout as assembled, and the probe on the
fake board."""

import os
from pathlib import Path

import pytest

from selftest.fake_board import KNOB_DEFAULTS
from selftest.test_dblsample import DEFINE, QUIET, counting  # noqa: F401  (the fake as a DbgDoubleSample build)
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_programs import _acme
from treadmill.cli import EXIT_OK
from treadmill.probes.dblsample import DblSampleProbe
from treadmill.probes.viccol import VicColProbe, sprites_named
from treadmill.probes.vicrom import HIGH_VICDHOLD
from treadmill.programs.build import CRT_HEADER, assemble
from treadmill.sweeps import KNOBS, SearchSpec, Sweep, SweepError

ROMH, BLANK = 0xE000, 0x20


def _probe(fake, board, tmp_path: Path, name: str = "viccol", settle: float = 0.1) -> VicColProbe:
    if name == "viccol-high":
        fake.vic_windows["i"] = (250, 430)   # it holds nS_VICDHold at 280; the machines are clean down to 250
    crt = tmp_path / f"{name}.crt"
    crt.write_bytes(b"C64 CARTRIDGE   " + bytes(64))
    return VicColProbe(board, crt, dwell=0.3, name=name, settle=settle, **QUIET)


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
@pytest.mark.parametrize("name", ["viccol", "viccol-high"])
def test_the_cartridge_is_laid_out_so_that_a_right_frame_never_collides(tmp_path: Path, name: str):
    primary = os.environ.get("TREADMILL_FW_REPO")
    rom = assemble(name, out_dir=tmp_path, primary=Path(primary) if primary else None).read_bytes()[
        CRT_HEADER + 0x10:]
    assert len(rom) == 0x2000

    def at(address: int, length: int) -> bytes:
        return rom[address - ROMH:address - ROMH + length]

    sprites = [at(0xFC00 + 64 * s, 63) for s in range(8)]
    for a, b in zip(sprites[0::2], sprites[1::2]):
        assert all(x & y == 0 and x | y == 0xFF for x, y in zip(a, b)), "a pair's two never share a pixel"
    for data in sprites:
        rows = [data[3 * r:3 * r + 3] for r in range(21)]
        assert all(row[1] == row[0] ^ 0xFF and row[2] == row[1] ^ 0xFF for row in rows), \
            "each byte is the complement of the one fetched before it"
    assert sprites[2] == sprites[1], "the self-check moves sprite 2 onto sprite 1"
    glyphs = at(0xF000, 0x800)
    assert glyphs[BLANK * 8:BLANK * 8 + 8] == bytes(8)
    assert all(b == 0xFF for i, b in enumerate(glyphs) if i // 8 != BLANK), "every other glyph is solid, code 0 too"
    assert set(at(0xFE00, 0x1FA)) == {0xFF}, "a sprite pointed at a block that is not its own is solid"
    assert at(0xFFFC, 2) == bytes([0x00, 0xE0]), "the reset vector"
    if name == "viccol-high":
        screen = at(0xF800, 1000)
        assert set(screen[:800]) == {BLANK} and set(screen[800:]) == {0}, "blank under the sprites, solid rows 20-24"
        assert list(at(0xFBF8, 8)) == list(range(240, 248)), "the pointers name the ROM's blocks at $3C00"
    else:
        assert set(at(0xF800, 0x400)) == {0xFF}, "the screen matrix and the pointers are in RAM"


def test_viccol_finds_the_vic_start_edge_from_the_collision_count(counting, tmp_path: Path):
    fake, board, dbg = counting
    probe = _probe(fake, board, tmp_path)
    margin = Sweep(dbg, KNOBS["v"], probe, SearchSpec(stop=100, step=20, fine=5), **QUIET).run()
    low = fake.vic_windows["v"][0]
    assert margin.first_fail < low <= margin.last_clean and margin.last_clean - margin.first_fail <= 5
    bad = next(p for p in margin.points if p.failed)
    assert "frames with a collision" in bad.notes[0]
    seen = bad.measures["viccol"][0]
    assert seen["collided"] > 0 and seen["frames"] >= seen["collided"]
    clean = next(p for p in margin.points if not p.failed)
    assert clean.measures["viccol"][0] == {"frames": clean.measures["viccol"][0]["frames"], "collided": 0}
    info = margin.probe_info["viccol"]
    assert info["check"] == 3 and info["baseline"] == 0 and info["rate"] > 0
    assert not any(letter.startswith("ti") for letter in fake.letters), "plain viccol holds no knob"
    assert fake.ultimax_since is None and fake.knobs == KNOB_DEFAULTS, "back at the menu with the defaults"


def test_viccol_high_shows_the_cpu_cycle_knobs_and_holds_vicdhold(counting, tmp_path: Path):
    """With its screen and sprites in ROMH the VIC reads the cartridge while
    Phi2 is high too: nS_PLAprop's upper edge shows, where plain viccol stays clean."""
    fake, board, dbg = counting
    spec = SearchSpec(stop=260, step=20, fine=5)
    plain = Sweep(dbg, KNOBS["p"], _probe(fake, board, tmp_path), spec, **QUIET).run()
    assert plain.first_fail is None
    high = Sweep(dbg, KNOBS["p"], _probe(fake, board, tmp_path, "viccol-high"), spec, **QUIET).run()
    assert high.probe == "viccol-high" and high.last_clean <= fake.windows["rom"][1] < high.first_fail
    assert f"ti{HIGH_VICDHOLD}" in fake.letters, "nS_VICDHold held where a TR+ still answers"
    assert "/treadmill/viccol-high.crt" in fake.files and fake.knobs == KNOB_DEFAULTS


def test_viccol_refuses_a_machine_whose_registers_do_not_answer(counting, tmp_path: Path):
    fake, board, dbg = counting
    fake.faults["viccol_check"] = 1                # sprite against sprite answered, against the background not
    with pytest.raises(SweepError) as e:
        _probe(fake, board, tmp_path).setup()
    assert "self-check failed" in str(e.value) and "solid characters" in str(e.value)
    assert "a sprite on another" not in str(e.value)


def test_viccol_needs_dma_for_its_counters(counting, tmp_path: Path, monkeypatch):
    fake, board, dbg = counting
    monkeypatch.setattr(board, "dma_allowed", lambda: False)
    with pytest.raises(SweepError) as e:
        _probe(fake, board, tmp_path).setup()
    assert "TR+" in str(e.value)


def test_a_viccol_that_stops_counting_is_a_hang_and_is_relaunched(counting, tmp_path: Path):
    fake, board, dbg = counting
    probe = _probe(fake, board, tmp_path)
    fake.faults["vic_hang_ns"] = 3                # its frame count stands still this far outside a window
    margin = Sweep(dbg, KNOBS["v"], probe, SearchSpec(stop=100, step=20, fine=5), **QUIET).run()
    hung = [p for p in margin.points if p.hung]
    assert hung and "the C64 hung" in hung[0].notes[0]
    launches = [path for _, path in fake.launched if path == "/treadmill/viccol.crt"]
    assert len(launches) > 1, "relaunched after the hang"
    assert margin.after["clean"], "and counting again at the default"


def test_counting_waits_out_the_collision_a_launch_can_bring(counting, tmp_path: Path):
    """Both baselines on the Kawari C64's TR+ (registry 002b) counted one frame
    with a collision just after the launch, and no window after them did: the
    first window, a relaunch's included, opens after the settle."""
    fake, board, dbg = counting
    fake.faults["viccol_launch_glitch_s"] = 0.6      # after READY's first poll, in the window that once opened there
    probe = _probe(fake, board, tmp_path, settle=0.5)
    probe.setup()
    assert probe.baseline == 0
    fake.faults["vic_hang_ns"] = 3
    fake.knobs["v"] = fake.vic_windows["v"][0] - 10
    assert probe.sample("hangs").hung
    fake.knobs["v"] = KNOB_DEFAULTS["v"]
    again = probe.sample("relaunched")
    assert (again.failures, again.hung) == (0, False), again.note
    probe.teardown()


def test_dblsample_counts_beside_viccol_high(counting, tmp_path: Path):
    """Two judges of one sweep, one from each side of the bus: the record says
    which failed a point."""
    fake, board, dbg = counting
    probes = [_probe(fake, board, tmp_path, "viccol-high"), DblSampleProbe(dbg, KNOBS["r"], **QUIET)]
    margin = Sweep(dbg, KNOBS["r"], probes, SearchSpec(stop=60, step=20, fine=5), **QUIET).run()
    assert margin.first_fail < fake.dbl_edges["r"] <= margin.last_clean
    bad = next(p for p in margin.points if p.failed)
    assert bad.failed_by == ["dblsample"] and bad.by_probe["viccol-high"][0] == 0
    assert bad.measures["dblsample"][0]["addr"]["ba_low"] > 0, "under its sprites the early reads are the VIC's"


def test_the_sprites_a_register_names():
    assert sprites_named(0x03) == "0 1" and sprites_named(0x90) == "4 7" and sprites_named(0) == "none"


@pytest.mark.skipif(_acme() is None, reason="no ACME: set TREADMILL_ACME or TREADMILL_FW_REPO")
def test_sweep_command_with_viccol(lab: Path, capsys):  # noqa: F811
    from treadmill.cli import main
    import json
    code = main(["sweep", "v", "--station", "s1", "--reports", str(lab / "reports"), "--fw-defines",
                 f"Dbg_SerTimChg,{DEFINE}", "--json", "--assume-warm", "--step", "20", "--fine", "5", "--dwell", "0.3",
                 "--to", "100", "--probe", "viccol", "--probe", "dblsample"])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    assert payload["probes"] == ["viccol", "dblsample"] and payload["probe_info"]["viccol"]["check"] == 3
    assert payload["edges"]["down"]["first_fail"] is not None
