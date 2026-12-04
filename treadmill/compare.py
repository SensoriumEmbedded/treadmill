"""``treadmill compare``: one station's timing margins on two builds, a base
and a tip, in each video standard asked for. For each standard, the full
margin set (``tests/sweep``) runs on the base, then the sweeps only the
newer probes reach (vicrom-high, vicrom-cpu, idread with nS_RWnReady held),
then both again on the tip; at the end the station's margin records go to a
CSV, and the mains are latched off if asked. Both builds are bisected to the
same grain with the same samples a point, so their windows compare like for
like: until 2026-11-27 the base ran one sample a point to 5 ns on the slow
knobs and the tip three to 2 ns, and a single failure decides a point. Each step is
its own ``treadmill`` command, so one that fails leaves the others' records,
and the folder holds each step's JSON and log beside ``compare.json``.

One standard at a time, both builds in it: the margin run switches the
machine (``--region``), and ``treadmill sweep`` has none, so a probe sweep
runs in the standard the run before it left.

The first step waits until the machine has been on ``--warmup`` minutes. A
compare has to be told when it was switched on (``--powered-since``,
``--powered-for``) or that it is warm (``--assume-warm``); without that it
switches the mains on itself where the relay has them off, and otherwise
refuses to start, so the assumption is always stated. Every record the run
writes carries what it was.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from treadmill.errors import EXIT_FAILED, EXIT_NO_STATION, EXIT_OK, EXIT_USAGE
from treadmill.warmup import PAST, Warmup, wait_out

DEFINES = ("Dbg_SerTimChg", "Dbg_SerDMA")      # the margin set's knobs, the DMA ones included
# Held for nS_PLAprop's walk down: at 0 the C64 hung on an early address read before the PLA's
# own edge was reached (the 250425 C64 with a Kawari, 2026-11-25); 115 was above every nS_RWnReady lower edge then.
RWNREADY_HOLD = 115
SWEEP_TIMEOUT_S = 40 * 60                     # a probe sweep took 2-8 min on the 250425 C64; a wedged one ends here
PROBE_SWEEPS = (                              # (name, the sweep's knob and probe); each runs --both
    ("rwnready-vicrom-high", ["r", "--probe", "vicrom-high"]),
    ("plaprop-vicrom-high", ["p", "--probe", "vicrom-high"]),
    ("plaprop-idread-rwhold", ["p", "--probe", "idread", "--set", "nS_RWnReady={hold}"]),
    ("vicdhold-vicrom-cpu", ["i", "--probe", "vicrom-cpu"]),
)


@dataclass
class Step:
    name: str
    argv: list[str]                   # after ``python -m treadmill``
    kind: str                         # run | sweep | power | csv
    timeout: float | None = None
    exit_code: int | None = None
    status: str = "pending"           # ok | failed | refused (a sweep the station cannot run) | timeout | skipped
    #                                   | missed (a cold step reached once the warm-up was over; fails nothing)
    seconds: float | None = None
    run_dir: str | None = None
    note: str | None = None
    cold: bool = False                # runs during the warm-up, its argv carrying --cold


def plan(station: str, base: str, tip: str, *, regions: list[str | None], defines: list[str], fine: int,
         rw_hold: int = RWNREADY_HOLD, probes: bool = True, power_off: bool = False, reports: str = "reports",
         pytest_args: list[str] | None = None) -> list[Step]:
    """The steps, in order: per standard, the base's margin run and probe
    sweeps, then the tip's, each bisected to ``fine`` ns with three samples
    a point (0: each test's own grain, on both); the CSV; the mains off."""
    fw_defines = [arg for d in defines for arg in ("--define", d)]
    steps: list[Step] = []
    for region in regions:
        std = (region or "now").lower()
        for side, ref in (("base", base), ("tip", tip)):
            fw = ["--station", station, "--reports", reports, "--fw", f"ref={ref}", *fw_defines]
            finer = fine > 0
            extra = list(pytest_args or []) + (["--margin-fine", str(fine)] if finer else [])
            steps.append(Step(f"{std}-{side}-margins", ["run", *fw, *(["--region", region] if region else []),
                                                         "--tests", "tests/sweep", "--json",
                                                         *(["--", *extra] if extra else [])], "run"))
            if probes:
                for name, args in PROBE_SWEEPS:
                    sweep = [a.format(hold=rw_hold) for a in args]
                    steps.append(Step(f"{std}-{side}-{name}",
                                      ["sweep", *sweep, *fw, "--both", "--json",
                                       *(["--fine", str(fine), "--repeat", "3"] if finer else [])],
                                      "sweep", timeout=SWEEP_TIMEOUT_S))
    steps.append(Step("margins-csv", ["margins", "csv", "--station", station, "--reports", reports], "csv"))
    if power_off:
        steps.append(Step("power-off", ["power", "--station", station, "off", "--latch", "--json"], "power"))
    return steps


# Minutes a step took on the 250407 C64 and the 250425 C64 (2026-11-26/27): a full margin set 67-76, the
# same bisected to 2 ns 151-162, a probe sweep 1-3. The preflight's estimate is a guide, not a limit.
MARGINS_MIN, MARGINS_FINE_MIN, SWEEP_MIN = 75, 160, 3


def estimate_min(steps: list[Step], warmup: Warmup | None) -> int:
    total = (warmup.wait_s / 60 if warmup else 0) + sum(
        (MARGINS_FINE_MIN if "--margin-fine" in s.argv else MARGINS_MIN) if s.kind == "run"
        else SWEEP_MIN if s.kind == "sweep" else 0 for s in steps)
    return int(round(total))


def preflight(station, base: str, tip: str, *, regions: list[str | None], defines: list[str], power_off: bool,
              steps: list[Step], warmup: Warmup | None, warmup_said: str,
              resolve: Callable[[str], str | None] = lambda ref: None) -> dict:
    """What the compare is about to do, stated before it starts: the station
    and its machine, the port setup, both builds, the standards, the warm-up,
    what happens at the end and about how long it takes."""
    def build(ref):
        sha = resolve(ref)
        return ref if not sha or sha.startswith(ref) else f"{ref} ({sha})"
    return {"station": station.id, "system": station.machine.id, "model": station.machine.model,
            "port_setup": station.port_setup or "not recorded in the station file",
            "base": build(base), "tip": build(tip), "defines": list(defines),
            "standards": [r for r in regions if r] or "as the C64 runs now",
            "warm_up": warmup_said, "at_the_end": "mains latched off" if power_off else "mains left on",
            "estimate_min": estimate_min(steps, warmup)}


def preflight_lines(p: dict) -> list[str]:
    hours, mins = divmod(p["estimate_min"], 60)
    std = ", ".join(p["standards"]) if isinstance(p["standards"], list) else p["standards"]
    return ["[compare] preflight",
            f"  station     {p['station']}: {'#' if str(p['system']).isdigit() else ''}{p['system']}, {p['model']}",
            f"  port setup  {p['port_setup']}",
            f"  base        {p['base']}",
            f"  tip         {p['tip']}",
            f"  defines     {', '.join(p['defines']) or 'none'}",
            f"  standards   {std}",
            f"  {p['warm_up']}",
            f"  at the end  {p['at_the_end']}",
            f"  takes about {hours} h {mins:02d} min"]


def command_line(step: Step) -> str:
    return " ".join(["treadmill", *step.argv])


def teensy_loader_open() -> bool:
    """The Teensy Loader running: it programs a board the recovery leaves in
    the bootloader with whatever hex it holds (backlog 64). Windows only."""
    if sys.platform != "win32":
        return False
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq teensy.exe"], capture_output=True, text=True).stdout
    return "teensy.exe" in out.lower()


Runner = Callable[[Step, Path, Path], int]


def run_subprocess(step: Step, out: Path, err: Path) -> int:
    """``python -m treadmill <argv>``: stdout to ``out``, stderr to ``err``."""
    with out.open("w", encoding="utf-8") as o, err.open("w", encoding="utf-8") as e:
        proc = subprocess.run([sys.executable, "-m", "treadmill", *step.argv], stdout=o, stderr=e,
                              timeout=step.timeout)
    return proc.returncode


def run_steps(steps: list[Step], folder: Path, *, runner: Runner = run_subprocess,
              loader_open: Callable[[], bool] = teensy_loader_open, log=print, warmup: Warmup | None = None,
              preflight: dict | None = None,
              sleep: Callable[[float], None] | None = None) -> int:
    """Each step in turn, its output in ``folder``, the warm-up's wait before
    the first run or sweep, once no Teensy Loader is open. A cold step runs
    before that wait, and the wait is what is left of the warm-up after
    them; one reached once the warm-up is over, or that refuses because it
    is (its own clock can run a little ahead), is missed. A station that
    cannot be had (exit 4) or an open Teensy Loader stops the station's
    steps; the CSV and the power-off still run. ``compare.json`` is rewritten
    after every step, so a compare cut short still says how far it got."""
    folder.mkdir(parents=True, exist_ok=True)
    stop: str | None = None
    waited = warmup is None or warmup.wait_s <= 0
    warm_at = time.monotonic() + (warmup.wait_s if warmup else 0.0)
    _write(folder, steps, warmup, preflight)
    for step in steps:
        if stop and step.kind in ("run", "sweep"):
            step.status, step.note = "skipped", stop
            continue
        if step.kind in ("run", "sweep") and loader_open():
            stop = "a Teensy Loader is open: it would program a board the recovery leaves in the bootloader"
            step.status, step.note = "skipped", stop
            log(f"[compare] {stop}; the station's steps stop here")
            continue
        if step.cold and (waited or time.monotonic() >= warm_at):
            step.status, step.note = "missed", "the machine was past its warm-up: a cold step runs before it ends"
            log(f"[compare] {step.name}: {step.note}")
            continue
        if step.kind in ("run", "sweep") and not step.cold and not waited:   # after the loader check
            left = replace(warmup, wait_s=max(0.0, round(warm_at - time.monotonic())))
            log(f"[compare] {datetime.now():%H:%M} {left.describe()}")
            wait_out(left, log, sleep)
            waited = True
        out, err = folder / f"{step.name}.{'csv' if step.kind == 'csv' else 'json'}", folder / f"{step.name}.log"
        log(f"[compare] {datetime.now():%H:%M} {step.name}: {command_line(step)}")
        t0 = time.monotonic()
        try:
            step.exit_code = runner(step, out, err)
        except subprocess.TimeoutExpired:
            step.exit_code, step.status = None, "timeout"
            step.note = f"stopped after {step.timeout:.0f} s"
        step.seconds = round(time.monotonic() - t0, 1)
        if step.status != "timeout":
            step.status = ("ok" if step.exit_code == EXIT_OK
                           else "missed" if step.cold and step.exit_code == EXIT_USAGE and _said(err, PAST)
                           else "refused" if step.kind == "sweep" and step.exit_code == EXIT_USAGE
                           else "failed")
        step.run_dir, error = _from_output(out) if step.kind != "csv" else (None, None)
        step.note = step.note or error or ("the step found the machine past its warm-up"
                                           if step.status == "missed" else None)
        log(f"[compare] {datetime.now():%H:%M} {step.name}: {step.status}"
            + (f" ({step.note})" if step.note else "") + f", {step.seconds:.0f} s")
        if step.exit_code == EXIT_NO_STATION:
            stop = f"{step.name}: the station could not be had"
        _write(folder, steps, warmup, preflight)
    _write(folder, steps, warmup, preflight)
    return exit_code(steps)


def _said(path: Path, words: str) -> bool:
    """Whether a step's log holds ``words``."""
    try:
        return words in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _from_output(path: Path) -> tuple[str | None, str | None]:
    """A step's run folder and error, from the JSON it printed."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    return payload.get("run_dir"), payload.get("error")


def exit_code(steps: list[Step]) -> int:
    if any(s.exit_code == EXIT_NO_STATION for s in steps):
        return EXIT_NO_STATION
    if any(s.status in ("failed", "timeout", "skipped") for s in steps):
        return EXIT_FAILED
    return EXIT_OK


def _write(folder: Path, steps: list[Step], warmup: Warmup | None = None, preflight: dict | None = None) -> None:
    (folder / "compare.json").write_text(json.dumps({"preflight": preflight, "warmup": asdict(warmup) if warmup else None,
                                                     "steps": [asdict(s) for s in steps],
                                                     "exit_code": exit_code(steps)}, indent=2) + "\n",
                                         encoding="utf-8")


def folder_for(reports: str, station: str) -> Path:
    return Path(reports) / f"compare-{datetime.now():%Y%m%d-%H%M%S}-{station}"

