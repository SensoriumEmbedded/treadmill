"""PR #134's .zip extract on a board, through the remote launch path (2026-12-16).

``treadmill exec --station <id> --fw ... scripts/2026-12-16-pr134-unzip.py -- <folder> [sd|usb]``,
where <folder> holds gen.py, good.zip, wrapped.zip and undo.zip (the archive
generator for these cases). Every case posts its zip to its own folder on the
SD card, or on the USB drive with ``usb``, launches it as the app would, reads
the screen, then reads the folder back over USB. A zip extracts into a new
folder named after it, beside it, or as it is when all of it sits in one
top-level folder (the PR as of head 90352923):

- good: every file of good.zip lands in good/ byte for byte, its folders
  are made, the __MACOSX entry is not; launched from the menu.
- again: good.zip launched a second time is refused ("Already exists: good")
  and nothing changes.
- running: the same zip launched while a program runs (the reset path).
- wrapped: wrapped.zip, all under game/, extracts as game/, not wrapped/game/.
- undo: undo.zip fails partway (a file x, then x/y.txt) and the undo leaves
  only the zip behind, its undo/ folder removed too.

Each run works in its own /treadmill/zip134/<time>/ and leaves it on the drive:
the remote protocol deletes files but not folders, so a wiped folder would
keep the last run's empty ones. Plain TR or TR+; needs nothing but the link and a screen.
"""

import importlib.util
import sys
import time
from pathlib import Path

from treadmill.programs.build import assemble

ROOT = "/treadmill/zip134/" + time.strftime("%Y%m%d-%H%M%S")  # fresh each run: the link deletes files, not folders
SETTLE_S = 10.0
HELLO_TEXT, HELLO_ROW = "treadmill hello", 12


def _load_gen(folder: Path):
    spec = importlib.util.spec_from_file_location("unzip_gen", folder / "gen.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _entries(path: str) -> list[dict]:
    try:
        return link.list_directory(path, DRIVE)
    except Exception as e:          # a folder that is not there
        log(f"list {path}: {e}")
        return []


def _tree(path: str) -> dict[str, int]:
    """Every file below ``path``, relative, with its size; folders as name/ = -1."""
    out = {}
    for e in _entries(path):
        name = e["name"]
        if e.get("type") == "file":
            out[name] = int(e.get("size", -1))
        else:
            out[name + "/"] = -1
            for sub, size in _tree(f"{path}/{name}").items():
                out[f"{name}/{sub}"] = size
    return out


def _screen(name: str) -> list[str]:
    rows = screen.read().rows()
    (artifacts / f"{name}.screen.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return rows


def _back_to_menu() -> None:
    board.reset()
    board.wait_for_menu()


def _launch_and_read(case: str, zip_path: str) -> list[str]:
    link.launch(zip_path, DRIVE)
    time.sleep(SETTLE_S)
    rows = _screen(case)
    log(f"{case} screen:\n" + "\n".join(f"|{r}|" for r in rows))
    _back_to_menu()
    return rows


def _check(case: str, folder: str, zip_name: str, files: dict[str, bytes], folders: list[str]) -> dict:
    tree = _tree(folder)
    problems = []
    for rel, data in files.items():
        if rel not in tree:
            problems.append(f"missing {rel}")
            continue
        got = link.get_file(f"{folder}/{rel}", DRIVE)
        if got != data:
            problems.append(f"{rel}: {len(got)} bytes, differs from the archive's {len(data)}")
    for must_be in folders:
        if must_be not in tree:
            problems.append(f"folder {must_be} not made")
    extra = [k for k in tree if k != zip_name and k not in files and k not in folders]
    if extra:
        problems.append(f"unexpected: {extra}")
    return {"case": case, "pass": not problems, "problems": problems, "tree": tree}


folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
DRIVE = sys.argv[2] if len(sys.argv) > 2 else "sd"
gen = _load_gen(folder)
good = (folder / "good.zip").read_bytes()
wrapped = (folder / "wrapped.zip").read_bytes()
undo = (folder / "undo.zip").read_bytes()
assert good == gen.good_zip() and wrapped == gen.wrapped_zip() and undo == gen.undo_zip(), \
    "archives differ from gen.py; rerun it"
good_files = {f"good/{k}": v for k, v in gen.expected().items()}
good_folders = ["good/", "good/sub/", "good/sub/deep/", "good/sub/empty/"]

log(f"{station.id}: {board.banner.version} on a {board.banner.machine}, from {DRIVE}")
results = []

# good: from the menu, as a selected item would be
link.push_file(good, f"{ROOT}/good/good.zip", DRIVE)
rows = _launch_and_read("good", f"{ROOT}/good/good.zip")
r = _check("good", f"{ROOT}/good", "good.zip", good_files, good_folders)
r["screen_done"] = any("Done" in row for row in rows)
r["pass"] = r["pass"] and r["screen_done"]
results.append(r)

# again: the same zip a second time is refused, nothing written
rows = _launch_and_read("again", f"{ROOT}/good/good.zip")
r = _check("again", f"{ROOT}/good", "good.zip", good_files, good_folders)
r["screen_refused"] = any("Already exists: good" in row for row in rows)
r["pass"] = r["pass"] and r["screen_refused"] and not any("Done" in row for row in rows)
results.append(r)

# running: the same zip launched while a program runs
link.push_file(good, f"{ROOT}/running/good.zip", DRIVE)
hello = f"{ROOT}/hello.prg"
link.push_file(assemble("hello", primary=firmware.primary).read_bytes(), hello, DRIVE)
link.launch(hello, DRIVE)
screen.wait_text(HELLO_TEXT, row=HELLO_ROW, timeout=20.0)
_screen("running-hello")
rows = _launch_and_read("running", f"{ROOT}/running/good.zip")
r = _check("running", f"{ROOT}/running", "good.zip", good_files, good_folders)
r["screen_done"] = any("Done" in row for row in rows)
r["pass"] = r["pass"] and r["screen_done"]
results.append(r)

# wrapped: all of it under game/, so it extracts as game/
link.push_file(wrapped, f"{ROOT}/wrapped/wrapped.zip", DRIVE)
rows = _launch_and_read("wrapped", f"{ROOT}/wrapped/wrapped.zip")
r = _check("wrapped", f"{ROOT}/wrapped", "wrapped.zip", gen.wrapped_expected(), ["game/", "game/disks/"])
r["screen_done"] = any("Done" in row for row in rows)
r["pass"] = r["pass"] and r["screen_done"]
results.append(r)

# undo: fails partway, leaves only the zip
link.push_file(undo, f"{ROOT}/undo/undo.zip", DRIVE)
rows = _launch_and_read("undo", f"{ROOT}/undo/undo.zip")
tree = _tree(f"{ROOT}/undo")
results.append({"case": "undo", "pass": tree == {"undo.zip": len(undo)}, "tree": tree,
                "screen_error": [row.strip() for row in rows if row.strip() and "Done" not in row][-6:]})

for r in results:
    log(f"{r['case']}: {'PASS' if r['pass'] else 'FAIL'} {r.get('problems', '')}")
result = {"version": board.banner.version, "machine": board.banner.machine, "drive": DRIVE, "cases": results,
          "pass": all(r["pass"] for r in results)}
