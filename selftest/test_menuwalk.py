"""Test 12's menu walk: its model on hand-made listings, then the walk on the
fake board's menu, which it must cross without a mismatch, and the faults it
must stop on, each at the step that showed it."""

import time
from types import SimpleNamespace

import pytest

from selftest.fake_board import start_fake_board
from treadmill import menuwalk
from treadmill.c64.keys import CRSR_DOWN, HOME, RETURN
from treadmill.c64.menu import ITEMS_PER_PAGE, MARK_DIR, PRINTS_BELOW, SOURCE_KEYS, UP_DIR, Entry, Listing, MenuDriver
from treadmill.link import Link
from treadmill.link.unsolicited import EventLog
from treadmill.menuwalk import MenuWalk, Place, WalkMismatch, WalkModel
from treadmill.observe.channels import ScreenChannel

UP = Entry(UP_DIR, MARK_DIR)


def _files(n: int, start: int = 0) -> tuple[Entry, ...]:
    return tuple(Entry(f"f{i:02}", "Prg") for i in range(start, start + n))


# -- the model ---------------------------------------------------------------------------

def test_the_model_learns_a_page_and_holds_every_later_sight_to_it():
    model = WalkModel()
    place = Place("sd", "/many", 1)
    first = Listing("SD Card", "//many", (UP, *_files(ITEMS_PER_PAGE - 1)), (1, 3))
    assert model.check(place, first) is None and model.knows(place)
    assert model.check(place, first) is None
    changed = Listing("SD Card", "//many", (UP, *_files(ITEMS_PER_PAGE - 1, start=1)), (1, 3))
    assert "lists" in model.check(place, changed)
    assert "4 page(s) now, 3 before" in model.check(place, Listing("SD Card", "//many", first.entries, (1, 4)))
    assert "not SD Card //many page 1" in model.check(place, Listing("SD Card", "//many", first.entries, (2, 3)))
    assert "not SD Card" in model.check(place, Listing("Teensy Mem", "/", first.entries, (1, 1)))
    # A page of the same directory not seen yet is checked against the count learned from another.
    assert "4 page(s) now" in model.check(Place("sd", "/many", 3), Listing("SD Card", "//many", _files(2), (3, 4)))
    assert model.check(Place("sd", "/many", 3), Listing("SD Card", "//many", _files(2), (3, 3))) is None


@pytest.mark.parametrize("place, listing, why", [
    (Place("sd", "/a", 1), Listing("SD Card", "//a", (UP, *_files(5)), (1, 2)), "lists 6 entries, not 19"),
    (Place("sd", "/a", 3), Listing("SD Card", "//a", _files(5), (3, 2)), "page 3 of 2"),
    (Place("sd", "/", 1), Listing("SD Card", "/", (UP, *_files(3)), (1, 1)), "the root lists the up-dir entry"),
    (Place("sd", "/a", 1), Listing("SD Card", "//a", _files(3), (1, 1)), "page 1 of /a has no up-dir entry"),
    (Place("sd", "/a", 1), Listing("SD Card", "//a", (), (1, 1)), "0 entries"),
])
def test_the_model_refuses_what_no_listing_shows(place, listing, why):
    model = WalkModel()
    assert why in model.check(place, listing)
    assert not model.knows(place)


def test_the_up_dir_entry_may_sort_after_a_name_that_comes_before_it():
    # LoadDirectory sorts the up-dir entry with the rest: "!first" comes before "/.. <Up Dir>".
    listing = Listing("SD Card", "//a", (Entry("!first", "Prg"), UP, *_files(2)), (1, 1))
    assert WalkModel().check(Place("sd", "/a", 1), listing) is None


# -- the walk on the fake --------------------------------------------------------------

class _Press:
    def __init__(self, link: Link):
        self.link = link

    def press(self, codes) -> None:
        self.link.keys(bytes(codes))


@pytest.fixture
def walked(monkeypatch):
    """The fake board with a card that has a three-page directory, a name
    that sorts before the up-dir entry and three levels of folders, and a
    walk ready to cross its menu."""
    monkeypatch.setattr(menuwalk, "REDRAW_S", 0.05)
    events = EventLog()
    fake, stream = start_fake_board()
    link = Link(stream, on_unsolicited=events.feed)
    link.probe()
    paths = [f"/many/f{i:02}.prg" for i in range(44)] + ["/many/!first.prg", "/many/deep/x.sid",
                                                         "/many/deep/deeper/y.prg", "/top.prg"]
    for path in paths:
        fake.files[path] = b"\x01\x08"
        fake._ensure_directories(path)
    screen = ScreenChannel(link, None, None, None, dma_allowed=lambda: True)
    board = SimpleNamespace(link=link, events=events)

    def walk(seed: int = 12) -> MenuWalk:
        return MenuWalk(MenuDriver(screen, _Press(link)), board, seed, log=lambda line: None)
    yield fake, link, walk
    link.close()


def test_a_walk_crosses_the_fake_menu_with_every_move_and_the_deep_pages(walked, monkeypatch):
    fake, link, walk = walked
    # Deeper more often than the bench's walk, so 40 moves of this seed reach the card's third level.
    monkeypatch.setattr(menuwalk, "WEIGHTS", dict(menuwalk.WEIGHTS, into=5, out=1))
    w = walk(seed=1)
    w.run(moves=40)
    assert link.drain_when_pending                               # the walk's link sends at once
    kinds = {s.move for s in w.steps}
    assert kinds == set(menuwalk.WEIGHTS), kinds
    seen = set(w.model.seen)
    assert {("sd", "/many", 2), ("sd", "/many", 3)} <= seen, sorted(seen)
    assert ("sd", "/many/deep/deeper", 1) in seen, sorted(seen)
    assert w.checks >= 40 // menuwalk.CHECK_EVERY
    record = w.record()
    assert record.startswith("seed 1\n") and "into /many" in record


def test_a_seed_replays_the_same_walk(walked):
    fake, link, walk = walked
    first = walk(seed=99)
    first.run(moves=25)
    again = walk(seed=99)
    again.run(moves=25)
    assert [s.describe() for s in again.steps] == [s.describe() for s in first.steps]


def test_a_listing_that_changes_stops_the_walk_at_the_step_that_shows_it(walked):
    fake, link, walk = walked
    w = walk(seed=5)
    w.run(moves=3)
    w._go(menuwalk.Step(len(w.steps), "source", "sd", Place("sd", "/", 1)), menuwalk.SOURCE_KEYS["sd"])
    fake.files["/aaa.prg"] = b"\x01\x08"                       # the card's root now lists one more file
    w._go(menuwalk.Step(len(w.steps), "source", "teensy", Place("teensy", "/", 1)), menuwalk.SOURCE_KEYS["teensy"])
    with pytest.raises(WalkMismatch) as e:
        w._go(menuwalk.Step(len(w.steps), "source", "sd", Place("sd", "/", 1)), menuwalk.SOURCE_KEYS["sd"])
    assert e.value.step is w.steps[-1] and "lists ['/many', 'aaa', 'top']" in e.value.why
    assert "SD Card" in e.value.screen


def test_a_key_that_goes_nowhere_stops_the_walk(walked, monkeypatch):
    fake, link, walk = walked
    monkeypatch.setattr(menuwalk, "MOVE_S", 1.0)
    w = walk(seed=5)
    w.run(moves=0)
    monkeypatch.setattr(fake.menu, "key", lambda code: None)    # the menu stops taking keys
    with pytest.raises(WalkMismatch) as e:
        w._go(menuwalk.Step(len(w.steps), "source", "usb", Place("usb", "/", 1)), menuwalk.SOURCE_KEYS["usb"])
    assert "not USB Drive / page 1" in e.value.why


def test_a_busy_board_or_a_crash_report_fails_the_board_check(walked):
    fake, link, walk = walked
    w = walk(seed=5)
    w.run(moves=2)
    w.check_board(0.0)
    chunks = len(link.stream.tap.chunks)
    fake.say("CrashReport: test\n")
    deadline = time.monotonic() + 2.0
    while len(link.stream.tap.chunks) == chunks and time.monotonic() < deadline:
        time.sleep(0.01)
    with pytest.raises(WalkMismatch, match="a crash report"):
        w.check_board(0.0)
    fake.busy = True
    with pytest.raises(WalkMismatch, match="not answering: .*Busy"):
        w.check_board(1e12)


def test_a_walk_holds_when_the_menu_draws_a_listing_an_item_at_a_time(walked):
    fake, link, walk = walked
    fake.menu.draw_by_item = True
    w = walk(seed=1)
    w.run(moves=15)
    assert len(w.steps) == 16


def test_a_directory_whose_page_count_does_not_print_is_left_and_never_entered_again(walked):
    fake, link, walk = walked
    for i in range(PRINTS_BELOW * ITEMS_PER_PAGE):                   # 138 pages and more
        fake.files[f"/big/{i:04}.txt"] = b"x"
    fake._ensure_directories("/big/0000.txt")
    w = walk(seed=5)
    w.run(moves=0)
    w._go(menuwalk.Step(len(w.steps), "source", "sd", Place("sd", "/", 1)), SOURCE_KEYS["sd"])
    i = w.listing.names.index("/big")
    w._go(menuwalk.Step(len(w.steps), "into", "/big", Place("sd", "/big", 1)), HOME, *([CRSR_DOWN] * i), RETURN)
    assert [s.describe() for s in w.steps[-2:]] == ["into /big -> SD Card /big p1",
                                                    "out (no page count) -> SD Card / p1"]
    assert w.place == Place("sd", "/", 1) and not w.model.knows(Place("sd", "/big", 1))
    assert "no page count shown (not checked): SD Card /big" in w.record()
    entered = len(w.steps)
    for _ in range(30):
        w.move()
    assert all(s.expect.path != "/big" for s in w.steps[entered:])


def test_a_move_waits_out_a_directory_that_loads_for_longer_than_a_reply(walked, monkeypatch):
    # On a 0.9.1 TR+ a card folder of many long names loaded for over 5 s, answering nothing meanwhile.
    fake, link, walk = walked
    link.reply_s = 0.3
    fake.faults["dir_load_s"] = 1.0
    w = walk(seed=5)
    w.run(moves=0)
    w._go(menuwalk.Step(len(w.steps), "source", "sd", Place("sd", "/", 1)), SOURCE_KEYS["sd"])
    i = w.listing.names.index("/many")
    step = w._go(menuwalk.Step(len(w.steps), "into", "/many", Place("sd", "/many", 1)), HOME, *([CRSR_DOWN] * i), RETURN)
    assert step.seconds >= 0.9 and w.place == Place("sd", "/many", 1) and link.reply_s == 0.3
    # A load longer than the move's whole budget stops the walk at that step.
    monkeypatch.setattr(menuwalk, "MOVE_S", 0.5)
    fake.faults["dir_load_s"] = 2.0
    i = w.listing.names.index("/deep")
    with pytest.raises(WalkMismatch, match="did not answer for 0.5 s") as e:
        w._go(menuwalk.Step(len(w.steps), "into", "/deep", Place("sd", "/many/deep", 1)), HOME, *([CRSR_DOWN] * i), RETURN)
    assert e.value.step is w.steps[-1]


def test_a_walk_stops_before_its_first_move_when_the_board_finds_no_sd_card(walked):
    # A 0.9.1 TR+ moved to another machine with its card unseated showed one "<Empty>" page at the
    # card's root, and a 30-minute walk passed having crossed Teensy Mem alone.
    fake, link, walk = walked
    fake.faults["no_sd"] = True
    w = walk()
    with pytest.raises(menuwalk.NoCard, match=r"no SD card \(Specified storage device was not found: 1\)"):
        w.run(moves=5)
    assert w.steps == []


def test_a_walk_records_whether_the_board_found_a_usb_drive(walked):
    fake, link, walk = walked
    w = walk()
    w.run(moves=0)
    assert w.usb is True and "drives: SD card, a USB drive\n" in w.record()
    fake.faults["usb_ready_after_s"] = None
    w = walk()
    w.run(moves=0)
    assert w.usb is False and "drives: SD card, no USB drive\n" in w.record()


def test_by_video_a_walk_never_enters_the_selected_top_entry(walked):
    # A plain-TR walk on a 0.9.1 TR+ read "_Firmware" in the menu's reversed highlight as " Firmware"
    # and stopped when the path row it landed on read "_Firmware" (backlog 9).
    fake, link, walk = walked
    fake.files["/other/a.prg"] = b"\x01\x08"
    fake._ensure_directories("/other/a.prg")
    w = walk(seed=3)
    w.run(moves=0)
    w._go(menuwalk.Step(len(w.steps), "source", "sd", Place("sd", "/", 1)), SOURCE_KEYS["sd"])
    assert [e.mark for e in w.listing.entries[:2]] == [MARK_DIR, MARK_DIR], w.listing.names
    assert w._enterable(w.place, w.listing.entries) == [0, 1]
    w._by_video = lambda: True
    assert w._enterable(w.place, w.listing.entries) == [1]


def test_a_long_path_row_keeps_its_last_36_characters():
    from treadmill.c64.menu import path_row
    assert path_row("/") == "/" and path_row("/many/deep") == "//many/deep"
    long = "/" + "d" * 20 + "/" + "e" * 20
    assert path_row(long) == "..." + ("/" + long)[-36:] and len(path_row(long)) == 39
