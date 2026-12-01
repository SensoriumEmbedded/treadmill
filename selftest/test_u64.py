"""A C64 Ultimate over the network: the REST client, the telnet menu driver
on the real firmware 1.1.0 bytes and on the fake, the ``u64`` power backend,
and a C64U station whose external reset is REST's and whose power cycle is
the Ultimate's own Power Cycle."""

import base64
import json
from pathlib import Path

import pytest

from selftest.fake_board import start_fake_board
from selftest.fake_u64 import FakeUltimate
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from treadmill.board import Board
from treadmill.cli import EXIT_OK, main
from treadmill.errors import EXIT_FAILED
from treadmill.link import Link, LinkError
from treadmill.link.trlink import NotAllowed
from treadmill.report.artifacts import describe_station
from treadmill.session import open_station
from treadmill.station import ConfigError, load_station
from treadmill.station.model import PowerSpec, Rig
from treadmill.station.power import U64_ON_BY_HAND, PowerUnavailable, U64Power, make_power
from treadmill.station.u64 import POWER_CYCLE, MenuError, U64Error, VtScreen

FIXTURE = Path(__file__).parent / "fixtures" / "u64_telnet_1.1.0.json"


@pytest.fixture
def ult():
    u = FakeUltimate().start()
    yield u
    u.stop()


# -- the screen model and the menu driver --------------------------------------------------

def test_the_screen_reads_the_selection_from_the_real_menu_bytes():
    """Firmware 1.1.0 selects with bold white then ESC[27m, and draws each
    box's corner bold white too."""
    steps = json.loads(FIXTURE.read_text(encoding="utf-8"))["keys"]
    screen = VtScreen()
    seen = {}
    for key, data in steps:
        screen.feed(base64.b64decode(data))
        seen[key] = screen.selection
    assert seen == {"connect": "SD      SD Card", "F1": "Power & Reset", "Right": "Reset C64",
                    "Down": "Reboot C64", "Left1": "Power & Reset", "Left2": "SD      SD Card"}
    assert "*** C64 Ultimate (V1.49) 1.1.0 *** Remote ***" in screen.lines()[0]


def test_the_screen_keeps_a_sequence_cut_between_reads():
    screen = VtScreen()
    screen.feed(b"\x1b[3;2H\x1b[0;3")
    screen.feed(b"7;1m\x1b[2")
    screen.feed(b"7mPower Cycle\x1b[0;31;2m")
    assert screen.selection == "Power Cycle"
    assert screen.lines()[2] == " Power Cycle"


def test_the_screen_keeps_an_item_split_between_reads():
    """The network can cut an item's text anywhere: the selection is the
    whole item, not the part the second read brought."""
    screen = VtScreen()
    screen.feed(b"\x1b[13;28H\x1b[0;37;1m\x1b[27mPower Cy")
    screen.feed(b"cle     ")
    assert screen.selection == "Power Cycle"
    screen.feed(b"\x1b[14;28H\x1b[27m\x1b[0;31;2mSave C64 Memory ")
    assert screen.selection == "Power Cycle"


def test_choose_walks_to_power_cycle_by_the_highlight(ult):
    with ult.client().menu() as menu:
        menu.choose(POWER_CYCLE)
    assert ult.keys == ["F1", "RIGHT", "DOWN", "DOWN", "DOWN", "DOWN", "ENTER"]
    assert ult.chosen == ["Power Cycle"]


@pytest.mark.parametrize("fake, why", [
    ({"power_items": ["Reset C64", "Reboot C64", "Power OFF", "Save C64 Memory"]}, "the menu has no 'Power Cycle'"),
    ({"f1_opens": False}, "F1 opened no menu"),
])
def test_a_menu_that_is_not_the_one_expected_is_refused_and_closed(fake, why):
    """No Enter on whatever sits where Power Cycle should be, and the menus
    the walk opened are closed again."""
    u = FakeUltimate(**fake).start()
    try:
        with pytest.raises(MenuError, match=why):
            with u.client().menu() as menu:
                menu.choose(POWER_CYCLE)
        assert "ENTER" not in u.keys and u.chosen == []
        assert u.keys.count("LEFT") == (2 if "power_items" in fake else 0)
    finally:
        u.stop()


# -- REST ------------------------------------------------------------------------------------

class _Tr:
    def __init__(self):
        self.resets = 0

    def external_reset(self):
        self.resets += 1


def test_rest_calls_and_their_failures():
    tr = _Tr()
    u = FakeUltimate(tr=tr).start()
    try:
        c = u.client()
        assert c.info()["firmware_version"] == "1.1.0" and c.answers()
        c.reset()
        assert tr.resets == 1 and ("PUT", "/v1/machine:reset") in u.calls
        with pytest.raises(U64Error, match="HTTP 404") as refused:
            c._request("GET", "/v1/machine:input")
        assert refused.value.answered
        u.up = False
        assert not c.answers()
        with pytest.raises(U64Error, match="does not answer") as quiet:
            c.info()
        assert not quiet.value.answered
    finally:
        u.stop()


def test_a_password_goes_with_every_call_and_to_the_telnet_prompt():
    u = FakeUltimate(password="sesame").start()
    try:
        bare = u.client()
        bare.password = None
        with pytest.raises(U64Error, match="HTTP 403"):
            bare.info()
        with pytest.raises(MenuError, match="u64_password"):
            bare.menu()
        c = u.client()
        assert c.info()["product"] == "C64 Ultimate"
        with c.menu() as menu:
            menu.choose(POWER_CYCLE)
        assert u.chosen == ["Power Cycle"]
    finally:
        u.stop()


# -- the power backend ------------------------------------------------------------------------

def test_the_backend_checks_cycles_and_powers_off(ult):
    power = U64Power(ult.client())
    assert power.check() == "on" and power.identity["fw"] == "1.1.0"
    power.cycle(5.0)
    assert ult.chosen == ["Power Cycle"] and not ult.up
    assert power.wait_up(2.0)
    power.identity = {}
    power.off_latched()
    assert not ult.client().answers() and power.identity["fw"] == "1.1.0"
    with pytest.raises(PowerUnavailable, match="off already"):
        power.off_latched()
    with pytest.raises(PowerUnavailable, match="presses its power button"):
        power.on()
    ult.press_power_button()
    power.on()
    with pytest.raises(PowerUnavailable, match="no held power off"):
        power.off()


def test_the_check_needs_the_telnet_menu_a_cycle_goes_through():
    u = FakeUltimate(telnet=False).start()
    try:
        with pytest.raises(PowerUnavailable, match="Telnet Service"):
            U64Power(u.client()).check()
    finally:
        u.stop()


def test_the_password_stays_out_of_the_rig_s_repr():
    rig = Rig(id="r", u64_url="http://u64.invalid", u64_password="sesame")
    assert "sesame" not in repr(rig) and "u64_password" not in repr(rig)


def test_a_power_cycle_the_ultimate_ignores_fails(monkeypatch):
    import treadmill.station.power as power_module

    monkeypatch.setattr(power_module, "U64_DOWN_S", 0.5)
    u = FakeUltimate(ignores_power=True).start()
    try:
        with pytest.raises(PowerUnavailable, match="never went down"):
            U64Power(u.client()).cycle(5.0)
    finally:
        u.stop()


def test_a_u64_backend_needs_the_rig_s_address(tmp_path):
    with pytest.raises(PowerUnavailable, match="u64_url"):
        make_power(PowerSpec(backend="u64"), rig=Rig(id="r"))
    assert isinstance(make_power(PowerSpec(backend="u64"), rig=Rig(id="r", u64_url="http://u64.invalid")), U64Power)
    (tmp_path / "rigs").mkdir()
    (tmp_path / "rigs" / "r.toml").write_text('id = "r"\n[power]\nbackend = "u64"\n', encoding="utf-8")
    from treadmill.station.config import load_rig
    with pytest.raises(ConfigError, match="u64_url"):
        load_rig("r", tmp_path)


# -- a C64U station ----------------------------------------------------------------------------

STATION = ('id = "u"\nrig = "rigU"\n[machine]\nid = "c64u"\nmodel = "C64U"\nregion = "NTSC"\n'
           '[tr]\nuid = "19277260"\n')
RIG = 'id = "rigU"\nu64_url = "http://u64.invalid"\n[power]\nbackend = "u64"\n'


@pytest.fixture
def u64_lab(lab: Path) -> Path:  # noqa: F811
    data = lab / "data"
    (data / "rigs" / "rigU.toml").write_text(RIG, encoding="utf-8")
    (data / "stations" / "u.toml").write_text(STATION, encoding="utf-8")
    return lab


def _open(ultimate_up: bool = True):
    """The station with the fake TeensyROM and a fake Ultimate it sits in."""
    fake, stream = start_fake_board()
    u = FakeUltimate(tr=fake).start()
    u.up = ultimate_up
    board = Board.open(load_station("u"), link_factory=lambda: Link(stream),
                       power_factory=lambda: U64Power(u.client()), u64_factory=u.client)
    board.close_hooks.append(u.stop)
    board.reconnect_hook = lambda: Link(fake.host_stream)
    return board, fake, u


def test_a_c64u_station_has_its_rest_reset_and_power(u64_lab):
    board, _, u = _open()
    try:
        assert board.station.has("c64u", "u64_api", "ext_reset", "power", "reset_sense")
        assert board.u64_info["firmware_version"] == "1.1.0" and board.power_state == "on"
        board.ext_reset()
        board.wait_for_menu(5.0)
        assert ("PUT", "/v1/machine:reset") in u.calls
        assert "Button detected" in board.link.stream.tap.all().decode("latin-1")
        meta = describe_station(board)
        assert meta["u64"] == {"open": True, "product": "C64 Ultimate", "fw": "1.1.0", "fpga": "122",
                               "core": "1.49", "problem": None}
        assert "invalid" not in json.dumps(meta)
    finally:
        board.close()


def test_a_deaf_tr_plus_in_a_c64u_comes_back_through_the_rest_reset(u64_lab):
    board, fake, _ = _open()
    try:
        reboots = []
        board.reboot_hook = lambda: reboots.append("reboot")
        fake.deaf = True
        board.events.feed(b"Loading IO handler: TR_BASIC\r\n")
        board.ensure_menu()
        assert board.recoveries == ["ext-reset"] and reboots == []
    finally:
        board.close()


def test_a_power_cycle_through_the_ultimate_s_menu(u64_lab):
    board, _, u = _open()
    try:
        timings = board.power_cycle()
        assert u.chosen == ["Power Cycle"] and board.power.cut_at is not None
        assert set(timings) == {"off_s", "left_usb_s", "usb_back_s", "menu_s"}
        assert all(v is not None and v >= 0 for v in timings.values())
        assert board.u64 is not None and u.up and board.recoveries == []
        board.link.ping()
    finally:
        board.close()


def test_the_ladder_climbs_to_the_ultimate_s_power_cycle(u64_lab):
    board, _, u = _open()
    try:
        def fails() -> None:
            raise LinkError("no answer")
        board._rung_reset = fails
        board.ext_reset = fails
        board.link.stream.close()
        board.ensure_menu()
        assert board.recoveries == ["power-cycle"] and u.chosen == ["Power Cycle"]
        board.link.ping()
    finally:
        board.close()


def test_an_ultimate_that_does_not_answer_takes_its_caps_away(u64_lab):
    board, _, _ = _open(ultimate_up=False)
    try:
        assert not board.station.has("u64_api") and not board.station.has("ext_reset")
        assert not board.station.has("power") and board.power_problem and board.u64_problem
        with pytest.raises(NotAllowed, match="C64 Ultimate: .*does not answer"):
            board.ext_reset()
    finally:
        board.close()


def test_treadmill_power_on_a_c64u_station(u64_lab, capsys):
    assert main(["power", "--station", "u", "status"]) == EXIT_OK
    assert "the C64 Ultimate's own power control, on, fw 1.1.0" in capsys.readouterr().out
    assert main(["power", "--station", "u", "cycle", "--json"]) == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["power"] == {"backend": "u64", "on": True, "state": "on", "problem": None, "fw": "1.1.0",
                            "product": "C64 Ultimate"}
    assert out["timings"]["menu_s"] is not None
    assert main(["power", "--station", "u", "off", "--latch", "--json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"station": "u", "backend": "u64", "fw": "1.1.0", "power": "off",
                                                   "latched": True}
    assert main(["power", "--station", "u", "off", "--latch"]) == EXIT_OK
    assert "a person presses its power button" in capsys.readouterr().out
    assert main(["power", "--station", "u", "on"]) == EXIT_OK


def test_power_on_says_a_person_switches_a_c64u_on(u64_lab, monkeypatch, capsys):
    import treadmill.session as session_module

    def off_ultimate(station, tr=None):
        u = FakeUltimate(tr=tr).start()
        u.up = False
        return u
    monkeypatch.setattr(session_module, "fake_ultimate", off_ultimate)
    assert main(["power", "--station", "u", "on"]) == EXIT_FAILED
    assert U64_ON_BY_HAND.split(":")[0] in capsys.readouterr().err
