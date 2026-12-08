"""Keys through a C64 Ultimate's REST ``machine:input``: GETIN codes as
matrix taps, holds and RESTORE as events, the probe at open that grants
``keys_hw`` and ``nmi`` when the route answers, the choice between DMA, the
keyboard board and the Ultimate, and the menu moved by the Ultimate's keys."""

import json
import textwrap
from pathlib import Path

import pytest

from selftest.fake_u64 import DECODE_PLAIN, DECODE_SHIFTED, INPUT_KEYS, FakeUltimate
from selftest.test_hw_keys import REPO
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)
from selftest.test_station_keyboard import QUIET
from selftest.test_u64 import _open, u64_lab  # noqa: F401  (the C64U station and its fake Ultimate)
from treadmill.c64 import keys as k
from treadmill.c64.keys import (
    KERNAL_PLAIN, MODIFIERS, KernalKeys, KeysUnavailable, Matrix, U64Keys, _NAMED, matrix_keys, typed_text,
)
from treadmill.cli import EXIT_OK, main
import treadmill.session as session_module
from treadmill.session import FAKE_U64_FW_ENV, hw_keys_for, keys_for, open_linkless
from treadmill.station.u64 import MATRIX_KEYS, U64Error

# Every code typed_text gives the keyboard board a key for: REST keys cover the same set.
TYPED = sorted({*_NAMED, *range(0x41, 0x5B), *range(0xC1, 0xDB), *range(0x20, 0x41), 0x5B, 0x5D})


class _C64:
    """The fake TeensyROM's side of a tap: the GETIN codes it was given."""

    def __init__(self):
        self.codes = bytearray()

    def press_keys(self, codes: bytes) -> None:
        self.codes += codes


@pytest.fixture
def ultimate():
    c64 = _C64()
    u = FakeUltimate(tr=c64, firmware="1.2.1").start()
    yield u, c64
    u.stop()


def _decoded(keys: tuple[str, ...]) -> int:
    """What the fake's own copy of the KERNAL's tables gives for a tap."""
    table = DECODE_SHIFTED if Matrix.LSHIFT in keys else DECODE_PLAIN
    return table[int(keys[-1][0]) * 8 + int(keys[-1][1])]


def test_every_code_with_a_key_taps_back_as_itself():
    codes = {*KERNAL_PLAIN, *DECODE_SHIFTED} - set(MODIFIERS)
    assert len(codes) > 100
    for code in sorted(codes | set(TYPED)):
        assert _decoded(matrix_keys(code)) == code, f"${code:02X}"
    assert len(typed_text(TYPED)) > 0


def test_the_key_names_are_the_matrix_in_order():
    assert MATRIX_KEYS == tuple(INPUT_KEYS) and len(set(MATRIX_KEYS)) == 64
    assert MATRIX_KEYS[int(Matrix.RUN_STOP[0]) * 8 + int(Matrix.RUN_STOP[1])] == "run_stop"
    assert MATRIX_KEYS[int(Matrix.LSHIFT[0]) * 8 + int(Matrix.LSHIFT[1])] == "left_shift"


@pytest.mark.parametrize("code", [0x01, 0x02, 0x04, 0xFF, 0x00])
def test_a_code_with_no_key_is_refused_before_anything_is_sent(ultimate, code):
    u, c64 = ultimate
    with pytest.raises(KeysUnavailable):
        U64Keys(u.client(), tap_s=0).press([k.F1, code])
    assert ("POST", "/v1/machine:input") not in u.calls and not c64.codes


def test_a_press_is_one_tap_a_key_64_to_a_request(ultimate):
    u, c64 = ultimate
    codes = (b"LOAD\"*\",8,1" + bytes([k.RETURN, k.F7, k.SHIFT_RETURN, 0xC1, 0x5C])) * 5
    U64Keys(u.client(), tap_s=0).press(codes)
    assert bytes(c64.codes) == codes
    assert u.calls.count(("POST", "/v1/machine:input")) == 2 and len(u.inputs) == len(codes) == 80
    assert u.inputs[0] == {"kind": "keyboard", "transition": "tap", "inputs": ["l"]}
    assert {"kind": "keyboard", "transition": "tap", "inputs": ["left_shift", "return"]} in u.inputs


def test_holds_release_and_restore(ultimate):
    u, _ = ultimate
    keys = U64Keys(u.client(), tap_s=0)
    keys.hold(f"{Matrix.LSHIFT}+{Matrix.CTRL}")
    assert u.held == {"left_shift", "ctrl"}
    keys.release(Matrix.CTRL)
    assert u.held == {"left_shift"}
    keys.release_all()
    keys.hold([f"{a}{b}" for a in "012" for b in "012"])      # nine keys: eight to an event
    assert len(u.held) == 9 and u.inputs[-1]["inputs"] == ["d"] and len(u.inputs[-2]["inputs"]) == 8
    keys.release_all()
    assert u.held == set()
    keys.restore()
    keys.restore(with_keys=Matrix.RUN_STOP)
    assert u.restores == [(), ("run_stop",)]
    with pytest.raises(ValueError, match="not a matrix position"):
        keys.hold("78")


def test_the_route_refuses_a_bad_request_whole(ultimate):
    u, _ = ultimate
    client = u.client()
    with pytest.raises(U64Error) as e:
        client.input([{"kind": "keyboard", "transition": "press", "inputs": ["a"]},
                      {"kind": "keyboard", "transition": "press", "inputs": ["restore"]}])
    assert e.value.status == 400 and u.held == set()
    with pytest.raises(ValueError):
        client.input([])


def test_memory_is_written_by_the_ultimate_s_dma(ultimate):
    u, _ = ultimate
    client = u.client()
    client.write_memory(0x0334, bytes([0, 0xEE, 0x34, 0x03, 0x40]))
    assert client.read_memory(0x0334, 5) == bytes([0, 0xEE, 0x34, 0x03, 0x40])
    with pytest.raises(ValueError):
        client.write_memory(0xFFFF, b"\x00\x00")
    with pytest.raises(ValueError):
        client.write_memory(0x1000, bytes(129))


def test_the_probe_grants_rest_keys_when_the_route_answers(u64_lab):
    board, _, _ = _open(firmware="1.2.1")
    try:
        st = board.station
        assert st.u64_input and st.has("keys_hw", "keys_kernal", "nmi") and board.u64_input_problem is None
        assert board.kbd is None and isinstance(keys_for(board), KernalKeys)
        assert isinstance(hw_keys_for(board), U64Keys)
        board.mask({"dma"})
        assert isinstance(keys_for(board), U64Keys)
        board.drop_u64("gone")
        assert not board.station.has("keys_hw") and not board.station.has("nmi")
        assert keys_for(board) is None and hw_keys_for(board) is None
    finally:
        board.close()


def test_an_ultimate_without_the_route_says_why_it_has_no_keys(u64_lab):
    board, _, _ = _open()
    try:
        assert not board.station.has("keys_hw") and not board.station.has("nmi")
        assert board.u64_input_problem == ("its firmware 1.1.0 has no machine:input "
                                           "(a C64 Ultimate needs 1.2.0 or later, an Ultimate 64 3.15 or later)")
        from treadmill.pytest_plugin import _lacks
        assert _lacks(board, ["keys_hw"]).endswith(f"(C64 Ultimate: {board.u64_input_problem})")
    finally:
        board.close()


def test_the_menu_moves_by_the_ultimate_s_keys(u64_lab: Path, monkeypatch, capsys):
    monkeypatch.setenv(FAKE_U64_FW_ENV, "1.2.1")
    code = main(["run", "--station", "u", "--caps-mask", "dma,screen_dma,reset_sense",
                 "--tests", str(REPO / "tests" / "menu" / "test_navigation.py"),
                 "--tests", str(REPO / "tests" / "keyboard"),
                 "--golden-dir", str(REPO / "tests" / "golden"), "--reports", str(u64_lab / "reports"),
                 "--json", "--", *QUIET])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    outcomes = {t["nodeid"].split("::")[-1]: t["outcome"] for t in payload["tests"]}
    assert outcomes["test_menu_moves_on_real_keys"] == "passed", payload["tests"]
    assert payload["summary"]["passed"] >= 4, payload["tests"]
    station = json.loads((Path(payload["run_dir"]) / "run.json").read_text(encoding="utf-8"))["station"]
    assert station["u64"]["keys"] is True and station["u64"]["keys_problem"] is None


def _made_ultimates(monkeypatch) -> list:
    """The fake Ultimates a link-less open starts, to look at after it closed."""
    made, real = [], session_module.fake_ultimate
    monkeypatch.setattr(session_module, "fake_ultimate", lambda st, tr=None: made.append(real(st, tr)) or made[-1])
    return made


def test_a_linkless_c64u_presses_keys_through_the_ultimate(u64_lab: Path, monkeypatch, tmp_path: Path, capsys):
    """No keyboard board and no TR: ``--no-link`` gets the keys a linked
    session would, minus DMA's, which are the Ultimate's ``machine:input``."""
    monkeypatch.setenv(FAKE_U64_FW_ENV, "1.2.1")
    made = _made_ultimates(monkeypatch)
    script = tmp_path / "u.py"
    script.write_text(textwrap.dedent("""
        keys.press(b"RUN")
        result = {"keys": type(keys).__name__, "hw_keys": type(hw_keys).__name__, "kbd": kbd,
                  "caps": sorted(station.caps)}
    """), encoding="utf-8")
    code = main(["exec", "--station", "u", "--no-link", "--reports", str(u64_lab / "reports"), "--json", str(script)])
    out, err = capsys.readouterr()
    assert code == EXIT_OK, err
    payload = json.loads(out)
    result = payload["result"]
    assert result["keys"] == "U64Keys" and result["hw_keys"] == "U64Keys" and result["kbd"] is None
    assert {"keys_hw", "keys_kernal", "nmi", "u64_api", "ext_reset"} <= set(result["caps"])
    assert not {"serial", "dma"} & set(result["caps"])
    assert [e["inputs"] for e in made[0].inputs] == [["r"], ["u"], ["n"]]
    u64 = json.loads((Path(payload["run_dir"]) / "run.json").read_text(encoding="utf-8"))["station"]["u64"]
    assert u64["open"] and u64["keys"] is True and u64["fw"] == "1.2.1"
    assert made[0]._http.socket.fileno() == -1, "the session's close stops its Ultimate"


def test_a_linkless_ultimate_without_the_route_has_no_keys_and_says_why(u64_lab: Path):
    with open_linkless("u", video=False, log=lambda line: None) as ls:
        assert ls.keys() is None and ls.hw_keys() is None and not ls.station.has("keys_hw")
        assert ls.u64 is not None and ls.u64_input_problem.startswith("its firmware 1.1.0 has no machine:input")


def test_a_linkless_ultimate_that_does_not_answer_takes_its_caps_away(u64_lab: Path, monkeypatch):
    def deaf(station, tr=None):
        u = FakeUltimate().start()
        u.up = False
        return u

    monkeypatch.setattr(session_module, "fake_ultimate", deaf)
    with open_linkless("u", video=False, log=lambda line: None) as ls:
        assert ls.u64 is None and ls.u64_problem and ls.keys() is None
        assert not {"u64_api", "ext_reset", "region_switch", "keys_hw"} & set(ls.station.caps)
