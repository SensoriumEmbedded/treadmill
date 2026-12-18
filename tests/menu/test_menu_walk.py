"""Test 12: the menu under a seeded random walk for ``--soak N`` minutes:
sources, directories in and out, pages, the SID info page and back, each
move checked on the screen against where the menu must be, and every 20
moves the board checked: its main image, not Busy, no crash report
(``treadmill.menuwalk``). It fails at once when the board finds no SD card.
``walk.txt`` keeps the seed, whether a USB drive was there, and every move;
``--walk-seed`` replays one. The walk's link sends a command at once when
nothing is waiting (``drain_when_pending``), which the rest of the suite
takes on after a walk has run that way."""

import time

import pytest

from treadmill.menuwalk import MenuWalk, NoCard, WalkMismatch

pytestmark = [pytest.mark.soak]


@pytest.mark.duration(60)
def test_the_menu_holds_up_under_a_random_walk(at_menu, keys, menu, artifacts, request):
    minutes = request.config.getoption("--soak")
    seed = request.config.getoption("--walk-seed")
    seed = int(time.time()) if seed is None else seed
    print(f"[walk] seed {seed}, {minutes} min")
    walk = MenuWalk(menu, at_menu, seed, log=print)
    try:
        walk.run(until=time.monotonic() + minutes * 60)
    except WalkMismatch as e:
        (artifacts / "failure.txt").write_text(f"seed {seed}\n{e}\n--- screen ---\n{e.screen}\n", encoding="utf-8")
        raise AssertionError(f"seed {seed}: {e}") from None
    except NoCard as e:
        (artifacts / "failure.txt").write_text(f"seed {seed}\n{e}\n", encoding="utf-8")
        raise AssertionError(str(e)) from None
    finally:
        at_menu.link.drain_when_pending = False
        (artifacts / "walk.txt").write_text(walk.record(), encoding="utf-8")
    print(f"[walk] {len(walk.steps) - 1} moves, {len(walk.model.seen)} pages seen, {walk.checks} board checks")
