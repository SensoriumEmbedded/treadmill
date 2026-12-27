"""The hardware tests under ``tests/`` run end to end against the fake board:
every test of Phase 1 passes or skips for a reason the fake cannot meet, none
fails or errors. What the fake cannot show (timing, a real card, the picture)
is the bench's to confirm. Cases marked ``alike`` (a sweep of another knob down
a path another case already takes) are left out: on the fake they add minutes
and no path."""

import hashlib
import json
from pathlib import Path

import pytest

from selftest.fake_board import FakeBoard
from selftest.test_plugin import lab  # noqa: F401  (the fake station and environment)

REPO = Path(__file__).resolve().parents[1]


def _run(pytester: pytest.Pytester, lab: Path, *extra: str):  # noqa: F811
    return pytester.runpytest(
        str(REPO / "tests"), "--rootdir", str(REPO), "--station", "s1", "--fw-defines", "Dbg_SerTimChg,Dbg_SerDMA",
        "--golden-dir", str(REPO / "tests" / "golden"), "--reports", str(lab / "reports"),
        "-m", "not alike", "-p", "no:anyio", "-p", "no:cacheprovider", "-v", *extra)


def test_the_hardware_tests_pass_against_the_fake_board(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    result = _run(pytester, lab)
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 0 and outcomes.get("errors", 0) == 0, result.stdout.str()
    assert outcomes.get("passed", 0) >= 13, outcomes
    runs = list((lab / "reports").iterdir())
    assert len(runs) == 1
    assert list(runs[0].rglob("menu-root.screen.txt")), "the golden check left no screen behind"


def test_the_baseline_tier_runs_without_dma(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """With DMA and keys masked, the tier-0 tests (identity, reset, files,
    launch, the root listing) pass on video alone and the key-driven ones skip.
    The MinimalBoot margins read by video whatever the tier, so the full run
    covers them."""
    result = _run(pytester, lab, "--caps-mask", "dma,screen_dma,reset_sense,keys_kernal",
                  "-k", "(identity or reset or files or hello or root_listing or timing) and not minimalboot")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 0 and outcomes.get("errors", 0) == 0, result.stdout.str()
    assert outcomes.get("passed", 0) >= 10, outcomes
    assert not list((lab / "reports").rglob("xcheck.json")), "a cross-check ran with DMA masked"


def test_the_menu_tests_skip_with_dma_masked_and_no_other_keys(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """A TR+ with no keyboard board and no Ultimate: masking DMA leaves no
    way to press keys, so the menu tests skip instead of failing to move."""
    result = _run(pytester, lab, "--caps-mask", "dma,screen_dma", "-rs", "-k", "test_item_types or test_navigation")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 0 and outcomes.get("errors", 0) == 0, result.stdout.str()
    assert outcomes.get("skipped", 0) >= 6, outcomes
    assert "lacks keys_kernal" in result.stdout.str()


def test_margin_fine_narrows_every_edge_with_three_samples(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    import json
    result = _run(pytester, lab, "--margin-fine", "2", "-k",
                  "test_cpu_margin and nS_PLAprop and not handler and not held")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 1 and outcomes.get("failed", 0) == 0, result.stdout.str()
    record = json.loads(next((lab / "reports").rglob("margins.json")).read_text(encoding="utf-8"))
    assert (record["spec"]["fine"], record["spec"]["repeat"]) == (2, 3)
    for edge in record["edges"].values():
        if edge["first_fail"] is not None:
            assert abs(edge["first_fail"] - edge["clean_to"]) <= 2, edge


def test_a_soak_runs_its_video_probes_with_no_way_to_press_keys(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """A plain TR with no keyboard board presses no keys; only setting Special IO
    for the REU probes needs them, so a station with no keys still soaks its video probes."""
    result = _run(pytester, lab, "--caps-mask", "keys_kernal", "--soak", "1", "-k", "test_soak and vicrom and not high")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 1, result.stdout.str()


def test_the_menu_walk_keeps_its_seed_and_every_move(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """Test 12 for a minute on the fake's menu: it passes, and walk.txt holds
    the seed it was given and the moves it made."""
    result = _run(pytester, lab, "--soak", "1", "--walk-seed", "4", "-k", "random_walk")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 1, result.stdout.str()
    record = next((lab / "reports").rglob("walk.txt")).read_text(encoding="utf-8").splitlines()
    assert record[0] == "seed 4" and len(record) > 50, record[:5]


def test_the_easyflash_test_gets_back_from_a_board_that_prints_every_swap(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    result = _run(pytester, lab, "-k", "easyflash")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 2 and outcomes.get("failed", 0) == 0, result.stdout.str()


def test_the_fkey_vector_test_reads_what_each_kernal_sets(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """Test 17 with stand-ins for the private KERNAL images, declared in the
    lab's manifest: only the bytes the loader looks at are set."""
    private = lab / "data" / "sdcard" / "private"
    private.mkdir(parents=True)
    files = []
    for name, f7f5, fa00 in (("jiffydos601.bin", 0x33, 0x02), ("jaffydos13.bin", 0xFF, 0x20)):
        image = bytearray(0x2000)
        image[0x17F5], image[0x1A00] = f7f5, fa00
        (private / name).write_bytes(image)
        files.append({"name": name, "sha256": hashlib.sha256(image).hexdigest(), "path": name})
    (private / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    result = _run(pytester, lab, "-k", "fkey_vector")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 3 and outcomes.get("failed", 0) == 0, result.stdout.str()


def test_the_host_install_test_runs_the_round_trip(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    """Test 14 on the fake TR+: a stand-in package installed and removed, the
    reboots it causes excused from the invariants."""
    result = _run(pytester, lab, "-k", "host_install")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 1 and outcomes.get("failed", 0) == 0 and not outcomes.get("errors"), \
        result.stdout.str()


def _reports(lab: Path, name: str) -> dict:  # noqa: F811
    return json.loads(next((lab / "reports").rglob(name)).read_text(encoding="utf-8"))


def test_the_kernal_replace_dma_tests_pass_when_no_write_is_lost(pytester: pytest.Pytester, lab: Path):  # noqa: F811
    result = _run(pytester, lab, "-k", "kernal_replace_dma")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 9 and not outcomes.get("failed") and not outcomes.get("errors"), \
        result.stdout.str()
    rows = _reports(lab, "krwrites.json")
    assert len(rows) == 3 and all(r["running"] and r["rounds"] and not r["wrong_rounds"] for r in rows.values()), rows


def test_the_kernal_replace_dma_tests_fail_on_firmware_that_loses_writes(
        pytester: pytest.Pytester, lab: Path, monkeypatch):  # noqa: F811
    """TeensyROM issue #160's firmware: the loops whose reads Kernal Replace
    takes go wrong, the control at $C000 does not, and the scroll stops; with
    Kernal Replace off nothing does."""
    was = FakeBoard._krwrites

    def losing(self, name, prg):
        self.faults["kr_lost_writes"] = True
        was(self, name, prg)
    monkeypatch.setattr(FakeBoard, "_krwrites", losing)
    result = _run(pytester, lab, "-k", "kernal_replace_dma")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 2 and outcomes.get("passed", 0) == 7 and not outcomes.get("errors"), \
        result.stdout.str()
    rows = _reports(lab, "krwrites.json")
    assert [bool(r["wrong_rounds"]) for r in rows.values()] == [False, True, True], rows
    assert _reports(lab, "krscroll.json")["stopped"] and not _reports(lab, "krscroll-off.json")["stopped"]


def test_the_kernal_replace_release_tests_fail_when_a_hold_stays_on(pytester: pytest.Pytester, lab: Path,  # noqa: F811
                                                                    monkeypatch):
    was = FakeBoard.run

    def stuck(self, path):
        self.faults["kr_release_stuck"] = True
        was(self, path)
    monkeypatch.setattr(FakeBoard, "run", stuck)
    result = _run(pytester, lab, "-k", "after_the_resume or locked_to_a_sample_store")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 2 and outcomes.get("passed", 0) == 2 and not outcomes.get("errors"), \
        result.stdout.str()                          # the two with Kernal Replace off pass


def test_the_kernal_replace_dma_loop_runs_in_a_named_image(pytester: pytest.Pytester, lab: Path,  # noqa: F811
                                                           monkeypatch):
    """An image with JiffyDOS's one run of filler, 17 bytes: just the loop's length."""
    image = bytearray(range(1, 256)) * 33
    image = image[:0x2000]
    image[0x0CB9:0x0CB9 + 17] = bytes(17)
    named = lab / "named.bin"
    named.write_bytes(image)
    monkeypatch.setenv("TREADMILL_KR_IMAGE", str(named))
    result = _run(pytester, lab, "-k", "costs_the_cpu_no_write_under_kernal_replace")
    outcomes = result.parseoutcomes()
    assert outcomes.get("passed", 0) == 1 and not outcomes.get("failed") and not outcomes.get("errors"), \
        result.stdout.str()
    assert _reports(lab, "kernal.json")["image"] == "named.bin"


def test_the_paused_access_test_fails_when_kernal_replace_costs_ram_a_bit(pytester: pytest.Pytester,
                                                                          lab: Path, monkeypatch):  # noqa: F811
    was = FakeBoard.run

    def costly(self, path):
        self.faults["kr_paused_bits"] = True
        was(self, path)
    monkeypatch.setattr(FakeBoard, "run", costly)
    result = _run(pytester, lab, "-k", "access_to_a_paused_c64")
    outcomes = result.parseoutcomes()
    assert outcomes.get("failed", 0) == 1 and outcomes.get("passed", 0) == 1 and not outcomes.get("errors"), \
        result.stdout.str()                          # the one with Kernal Replace off passes
    assert "$2345" in result.stdout.str()
