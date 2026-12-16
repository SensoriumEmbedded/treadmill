"""Test 14: an extension host installed on a TR+ and removed again, the
round trip of the firmware's ``tools/bench/hostcycle.py``, from an empty
slot back to an empty slot.

Each step is checked where the board answers it. A step that writes the
slot reboots the board, and the main image's boot record names the
outcome; a removal from an empty slot writes nothing, and the C64 says so.
After each step the Installed Extension page must agree: the host the
package names once it is installed, "None installed." otherwise. The
removal is asked twice: the second answer comes from flash, so an erase
that only cleared the tag, or an install that never wrote, cannot pass.
The package is the stock host the run's own TR+ build wrote beside its hex.
"""

from pathlib import Path

import pytest

from treadmill.c64.settings import Settings
from treadmill.firmware.hexinfo import HOST_NONE
from treadmill.fixtures.sdcard import FIXTURE_ROOT
from treadmill.hostops import (
    INSTALLED, NOT_INSTALLED, TRH_HEADER_BYTES, Outcome, install_host, package_host_line, remove_host,
)

pytestmark = [pytest.mark.needs("dma"), pytest.mark.destructive, pytest.mark.reboots]


def _log(artifacts: Path, label: str, outcome: Outcome, page: str) -> None:
    with (artifacts / "steps.txt").open("a", encoding="utf-8") as f:
        f.write(f"=== {label}: rebooted={outcome.rebooted} record={outcome.record} page={page!r}\n")
        f.write(outcome.serial.strip() + "\n")
        if outcome.screen:
            f.write("--- screen ---\n" + outcome.screen + "\n")


def _refused(outcome: Outcome) -> str | None:
    """Why a removal from the empty slot was not the refusal it should be."""
    if outcome.rebooted:
        return f"the board rebooted (record: {outcome.record})"
    if NOT_INSTALLED not in outcome.screen:
        return f"the C64 did not say {NOT_INSTALLED!r}:\n{outcome.screen}"
    return None


@pytest.mark.duration(5)
def test_a_host_installs_then_removes_and_the_slot_is_left_empty(at_menu, sd_card, screen, keys, host_package,
                                                                  artifacts):
    board = at_menu
    package = host_package.read_bytes()
    named = package_host_line(package)
    settings = Settings(screen, keys, log=print)
    start = settings.installed_extension().host
    if start != HOST_NONE:
        pytest.skip(f"the slot holds {start!r}: the test starts from an empty slot and leaves one")
    path = f"{FIXTURE_ROOT}/{host_package.name}"
    in_slot = False
    try:
        first = remove_host(board, settings)
        page = settings.installed_extension().host
        _log(artifacts, "remove from the empty slot", first, page)
        why = _refused(first)
        assert why is None, f"a removal from the empty slot: {why}"
        assert page == HOST_NONE, f"after a refused removal the page says {page!r}"

        in_slot = True
        done = install_host(board, screen, package, path)
        page = settings.installed_extension().host
        _log(artifacts, "install", done, page)
        assert done.rebooted, f"the install wrote nothing:\n{done.screen}"
        assert done.said(INSTALLED), f"the install's record: {done.record}\n{done.serial}"
        assert done.record.detail == len(package) - TRH_HEADER_BYTES, (
            f"the record says {done.record.detail} bytes written; the payload is {len(package) - TRH_HEADER_BYTES}")
        assert page == named, f"after the install the page says {page!r}, the package names {named!r}"

        gone = remove_host(board, settings)
        page = settings.installed_extension().host
        _log(artifacts, "remove the host", gone, page)
        assert gone.rebooted, f"the removal wrote nothing:\n{gone.screen}"
        assert gone.removed_cleanly(), f"the removal's record: {gone.record}\n{gone.serial}"
        assert page == HOST_NONE, f"after the removal the page says {page!r}"
        in_slot = False

        again = remove_host(board, settings)
        page = settings.installed_extension().host
        _log(artifacts, "remove again", again, page)
        why = _refused(again)
        assert why is None, f"the slot is not blank after the removal: {why}"
        assert page == HOST_NONE, f"after the second removal the page says {page!r}"
    finally:
        if in_slot:
            # The board was found with an empty slot; one removal puts it back, whatever failed.
            try:
                board.ensure_menu()
                print(f"[host] put back an empty slot: {remove_host(board, settings).record}")
            except Exception as e:     # the failure that brought us here is the one to report
                print(f"[host] the slot could not be emptied again: {e}")
