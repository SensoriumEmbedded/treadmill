"""TR BASIC's serial path: what the C64 sends with TPUT reaches the host
whole and in order, TGET hands the host's bytes to the C64, TPUT bytes keep
coming after the host stops reading for a while and starts again, and the
menu button while TPUT is flooding brings the board back without a crash.

While TR BASIC runs, the board ignores every host command, DMA included, and
the launch path re-initializes the KERNAL and BASIC, so no hook set before
it survives. The program (``tputecho.a``) goes in at $C000 by DMA, the "BASIC
TR Command IO access only" item leaves BASIC at READY under the TR BASIC
handler, and SYS 49152 starts it. From then on the serial port carries
only TPUT and TGET bytes, and the way back is the TeensyROM menu button.
The station's real keys type the SYS (a keyboard board's, else a C64
Ultimate's REST), and a keyboard board with its menu output fitted presses
the button; what a station cannot do, the person at the bench does
(``--attended``).

The burst is far faster than BASIC's TPUT: 13 cycles a byte against the
firmware's 4 KB ring and its drain in the polling handler. Firmware that
writes each byte to USB from the bus interrupt instead misses cycles at
this rate, so the test also tells the two apart.

Closing the port for a while is meant to stop the host taking the board's
USB transfers, so each write waits out the Teensy core's 120 ms timeout and
later ones return at once. On the Windows bench it does not: the driver
keeps taking the data and discards it, and the flood's count skips only
where the port closed. ``host_away.json`` says which happened
(``board_dropped``: a skip after that point). Firmware that writes from the
bus interrupt would wait there, where the tick that ends the wait cannot
run, for good; that build is not one to run this on without a way to
power-cycle the machine.
"""

import json
import time

import pytest

from treadmill.session import fake_requested, hw_keys_for

ITEM = "/TeensyROM Specific/BASIC TR Command IO access only"
SYS = b"SYS 49152\r"
PAYLOAD_AT = 0xC000
PREAMBLE = bytes([0xFE, 0xFD, 0xFC, 0xFB])
BURST = 64 * 256                        # tputecho.a's BURST_PAGES
ECHO = 2048                             # inside TR BASIC's 4 KB TGET queue
CMD_FLOOD = 0x01
READY_S = 10.0                          # the item's launch, to BASIC's READY
TYPE_S = 120.0                          # for the person to type SYS 49152
KEYED_S = 10.0                          # SYS 49152 by the station's keys, to the preamble
BURST_S = 30.0
ECHO_S = 10.0
FLOOD_SAMPLE = 4096
FLOOD_POLL_S = 0.25
HOST_AWAY_S = 10.0                      # far past the core's 120 ms write timeout
AFTER_SAMPLE = 32 * 1024                # past what the board's USB buffers held when the port closed
BUTTON_S = 60.0


def _pattern(count: int) -> bytes:
    return bytes(0x80 | (i & 0x7F) for i in range(count))


def _first_difference(got: bytes, want: bytes) -> str:
    for k, (g, w) in enumerate(zip(got, want)):
        if g != w:
            return f"byte {k}: got ${g:02X}, expected ${w:02X}"
    return f"{len(got)} of {len(want)} bytes" if len(got) != len(want) else "identical"


def _breaks(flood: bytes) -> list[int]:
    """Offsets where the flood's count skips: the board dropped bytes before
    them (a drop of a multiple of 128 bytes does not show)."""
    return [k + 1 for k, (a, b) in enumerate(zip(flood, flood[1:])) if b != 0x80 | ((a + 1) & 0x7F)]


def _tell_operator(request: pytest.FixtureRequest, text: str) -> None:
    """A line the person at the bench sees while pytest captures output."""
    capman = request.config.pluginmanager.getplugin("capturemanager")
    if capman is None:
        print(text, flush=True)
        return
    with capman.global_and_fixture_disabled():
        print(f"\n>>> {text}", flush=True)


@pytest.mark.needs("dma")
@pytest.mark.duration(3)
def test_tput_and_tget_then_the_menu_button(request: pytest.FixtureRequest, programs, artifacts):
    if fake_requested():
        pytest.skip("the fake board has no TR BASIC handler")
    board = request.getfixturevalue("board")
    keys = hw_keys_for(board)
    button = board.kbd if board.station.has("tr_button") else None
    person = (["types SYS 49152"] if keys is None else []) \
        + (["presses the TeensyROM menu button"] if button is None else [])
    if person and not request.config.getoption("--attended"):
        pytest.skip(f"needs --attended: someone {' and '.join(person)}")
    board = request.getfixturevalue("at_menu")
    link, stream = board.link, board.link.stream
    payload = programs("tputecho").read_bytes()
    link.write_memory(PAYLOAD_AT, payload)
    assert link.read_memory(PAYLOAD_AT, len(payload)) == payload, "the program did not read back from $C000"

    link.launch(ITEM, "teensy")
    board.events.feed(stream.read_idle(READY_S, 1.0, READY_S))     # the handler line: the port is deaf now
    if keys is not None:
        # The menu's loader set up the KERNAL before it asked for the handler:
        # keys typed from here reach BASIC.
        keys.press(SYS)
        wait = KEYED_S
    else:
        _tell_operator(request, f"At the C64's READY prompt, type SYS 49152 and press RETURN "
                                f"(waiting {TYPE_S:.0f} s).")
        wait = TYPE_S
    head = stream.read_until(PREAMBLE, wait)
    assert head is not None, f"no preamble within {wait:.0f} s: was SYS 49152 typed at READY?"
    board.events.feed(head[:-len(PREAMBLE)])

    burst = stream.read(BURST, BURST_S)
    want = _pattern(BURST)
    assert burst == want, f"TPUT burst: {_first_difference(burst, want)}"

    echo = bytes(0x80 | ((i * 7 + 3) & 0x7F) for i in range(ECHO))
    stream.write(echo)
    back = stream.read(ECHO, ECHO_S)
    assert back == echo, f"TGET echo: {_first_difference(back, echo)}"

    # The button while the C64 keeps the TPUT ring full: the board has to
    # switch handlers before it frees the ring the bus interrupt is writing.
    t_flood = time.monotonic()
    stream.write(bytes([CMD_FLOOD]))
    sample = stream.read(FLOOD_SAMPLE, ECHO_S)
    assert len(sample) == FLOOD_SAMPLE and all(b & 0x80 for b in sample), "the flood did not start"

    link.close()
    closed_at = len(stream.tap.since(t_flood))
    board.reopen(HOST_AWAY_S)
    link, stream = board.link, board.link.stream
    t0 = time.monotonic()
    again = stream.read(AFTER_SAMPLE, ECHO_S)
    took = time.monotonic() - t0
    # The tap, not the reads: opening the port discards what arrives while it
    # settles, which is where bytes the board held while closed would come.
    breaks = _breaks(stream.tap.since(t_flood))
    away = {"host_away_s": HOST_AWAY_S, "closed_at": closed_at, "breaks_at": breaks[:8],
            "board_dropped": any(k > closed_at + 1 for k in breaks),
            "bytes_after": len(again), "seconds_after": round(took, 2)}
    (artifacts / "host_away.json").write_text(json.dumps(away, indent=2), encoding="utf-8")
    assert len(again) == AFTER_SAMPLE and all(b & 0x80 for b in again), \
        f"the flood did not come back after the port was closed for {HOST_AWAY_S:.0f} s: {away}"
    if button is not None:
        button.button("menu")
    else:
        _tell_operator(request, f"Press the TeensyROM menu button now (waiting {BUTTON_S:.0f} s).")
    # Drain the flood until it stops, so the link's commands afterwards do not
    # wade through it; only the board's own text (bit 7 clear) goes to the event log.
    deadline = time.monotonic() + BUTTON_S
    while time.monotonic() < deadline:
        chunk = stream.drain(FLOOD_POLL_S)
        board.events.feed(bytes(b for b in chunk if b < 0x80))
        if not any(b & 0x80 for b in chunk):
            break
    else:
        pytest.fail(f"the flood was still running after {BUTTON_S:.0f} s")
    board.wait_for_menu(BUTTON_S)
    assert "ready" in link.ping().lower()
