"""Test 21: the margins of the VIC-cycle knobs, each way. Serving an Ultimax
cartridge, the TeensyROM answers the VIC's reads of ROMH as well as the
CPU's: in Phi2's low half it samples the address at ``nS_VICStart`` after
Phi2 falls and drives the byte until ``nS_VICDHold``. Too early a sample
reads the address before the VIC has put it out; a release too early loses
the byte, too late drives into the CPU's half (Ultimax cartridges crash on
NTSC with a higher ``nS_VICDHold``). The probe is vicrom, an Ultimax
cartridge whose charset the VIC fetches from ROMH, judged by the picture
against a reference taken at the defaults, so it needs video and not DMA:
it runs on a plain TR too. Each knob walks down and up to the knob table's
limits, each edge is bisected, the defaults come back, and the edges go in
``margins.json``; one short of the station's floor fails the test, one that
shrank against an earlier build is a warning.

``nS_VICDHold``'s upper limit is a cap at its default, for a fault that
silences a TR+ (BACKLOG 39 and 59), so vicrom never walks above it. On a
station with the mains relay the game probe walks past it: Jupiter Lander's
ship judged against itself at the defaults, the board asked for its knob
listing after every crop, a silent board counted as the point failing and
brought back by the relay. The firmware fault stays its own item."""

import pytest

from treadmill.knobs import KNOBS
from treadmill.probes.game import GameProbe
from treadmill.probes.vicrom import VicRomProbe
from treadmill.sweeps import SearchSpec, Sweep

pytestmark = [pytest.mark.needs("video"), pytest.mark.needs_fw("Dbg_SerTimChg"), pytest.mark.timing_sensitive,
              pytest.mark.duration(4)]

# The two knobs take the same path; nS_VICDHold differs only in the knob.
CASES = [pytest.param("v", id=KNOBS["v"].name), pytest.param("i", id=KNOBS["i"].name, marks=pytest.mark.alike)]


@pytest.mark.parametrize("letter", CASES)
def test_vic_margin(letter, at_menu, dbg, video, calibration, programs, request, pace, margin_check, restart):
    board = at_menu
    knob = KNOBS[letter]
    request.getfixturevalue("sd_card")
    probe = VicRomProbe(board, video, calibration, programs("vicrom"), dwell=pace.video_dwell, log=print)
    spec = SearchSpec(both=True, step=pace.slow_step, fine=pace.slow_fine, repeat=pace.slow_repeat)
    margin = Sweep(dbg, knob, probe, spec, restart=restart, log=print).run()
    print(margin.describe())
    assert not margin.points[0].failed, (f"the default {knob.name} {margin.default} fails: "
                                         f"{'; '.join(margin.points[0].notes)}")
    margin_check(margin, board)


@pytest.mark.needs("power")
@pytest.mark.duration(12)
def test_vicdhold_past_its_cap_under_the_game(at_menu, dbg, video, calibration, pace, artifacts, margin_check, restart):
    board = at_menu
    knob = KNOBS["i"]
    probe = GameProbe(board, video, calibration, crops=pace.game_crops, every=pace.game_every,
                      ref_every=pace.game_every, artifacts=artifacts, dbg=dbg, log=print)
    spec = SearchSpec(stop=knob.past_cap, step=pace.slow_step, fine=pace.slow_fine, repeat=pace.slow_repeat)
    margin = Sweep(dbg, knob, probe, spec, restart=restart, past_cap=True, log=print).run()
    print(margin.describe())
    assert not margin.points[0].failed, (f"the default {knob.name} {margin.default} fails the game: "
                                         f"{'; '.join(margin.points[0].notes)}")
    margin_check(margin, board)
