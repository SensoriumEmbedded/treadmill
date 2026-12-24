---
name: treadmill
description: Drive TReadmill, the hardware-in-the-loop validation suite for TeensyROM firmware, from a Claude Code session. Covers which `treadmill` command fits which ask (run the hardware tests against a station, test a branch or a debug build, prove the plain-TR tier, sweep a bus timing knob for its margin, run or draft an investigation script, poke a board from a shell, read a screen, calibrate or harvest a rig, run a Kawari station in PAL or NTSC, check the C64 USB keyboard board or drive a C64 through it without the TR), how to read run.json and report.html, the --json and exit-code contract, and the go-ahead a board needs before it is flashed or driven. Use whenever the user wants to run hardware tests, validate firmware on a real C64 or C128, measure a timing margin, reproduce a bug on the bench, or asks about TReadmill, a station, a rig or a run.
---

# TReadmill from a session

TReadmill lives in its own repository (this one). The firmware checkout it
builds and flashes is the rig's `firmware_checkout` or `TREADMILL_FW_REPO`.
Every command takes `--json` (the shell excepted): data on stdout, everything
else on stderr; exit 0 good, 1 what ran is not right, 2 the request, 4 the
station could not be had.

## Before touching a board

Flashing or driving a board needs the person's go-ahead in the session: say
which station gets which image (`--fw ...`) and what will run, and wait.
The keyboard board counts: a key, a reset or a standard switch drives the
machine, and so do a C64 Ultimate's REST keys. So does the mains relay: on a station with `power`, a run's
recovery ladder may cut the machine's mains, and `--power-check` and
`treadmill power ... cycle` always do, so the ask says so. On a C64
Ultimate station the ladder may also reset the machine by REST and
power-cycle it through the Ultimate's menu. The self-tests
and anything with `TREADMILL_FAKE_BOARD=1` need no go-ahead.
Never write a port name, host, IP address or chip id into a committed file.
`run`, `sweep` and `exec` keep the host's screen on while they work, since
on a Modern Standby laptop the screen going off sleeps the machine and drops
the station; a closed lid still does.

## Which command

| Ask | Command |
|---|---|
| What stations exist, what each can do | `treadmill stations --json` |
| Is the station's power control working | `treadmill power --station <id> status --json`: the mains relay answers as the rig names it, or a C64 Ultimate's REST answers, and `tr_on_usb` says whether the TR is on USB by its serial string; switches nothing and opens nothing on the TR, so it answers for one an extension host holds |
| Power-cycle a station, or prove its recovery by mains | `treadmill power --station <id> cycle --json` (go-ahead first): one cycle, timed, then the menu; it opens nothing on the TR before the cut, so it also recovers a TR that does not answer USB (an extension host such as MPE or SIDHost holding a TR+), watching the board leave USB and come back by its serial string; fails if the TR stays on USB (the supply's switch on ON, or the supply on another machine). Progress lines go to stderr. On a C64 Ultimate (`backend = "u64"`) the cycle is the Ultimate's own Power Cycle, chosen through its telnet menu |
| Power a station down overnight, or bring it back | `treadmill power --station <id> off --latch --json` / `treadmill power --station <id> on --json` (go-ahead first): the relay keeps the channel off with no host attached until `on` (relay fw 1.1.0+). The next run on the station turns it on first and logs `[power] ... was latched off ...; turned it on`; `power status` only reports the latch (exit 4). On a C64 Ultimate `off --latch` is REST's power off, and only a person at its power button switches it on again: `on` checks that one did |
| An unattended run that can recover by mains | `treadmill run --station <id> --power-check ...`: one power cycle before the first test, the run ends if it fails; `run.json` `power_check` has the timings |
| Run the hardware tests on the firmware already on the board | `treadmill run --station <id> --json` |
| Test a branch, a PR branch or a commit | `treadmill run --station <id> --fw ref=<ref> --json` (built in a worktree, cached, flashed only if the board does not already run it) |
| Test a worktree with one-off edits | `--fw path=<dir> --allow-dirty` (the build carries the dirty `*`) |
| Test a prebuilt hex | `--fw hex=<file>` |
| A debug build (any `Dbg_*` define) | `--fw ref=main --define Dbg_SerTimChg [--define ...]`; the banner gets the define's mark (`v0.9-tim`) |
| Prove the plain-TR tier on a TR+ station | `--caps-mask dma,screen_dma,reset_sense,keys_kernal`; with a keyboard board, leave out `keys_kernal` and the keys go through it, as on a plain TR |
| A C64 Ultimate station's extras | A run, `exec`, `shell` or `sweep` refuses to open (exit 4) when the Ultimate's settings aren't the TeensyROM's (`docs/TeensyROM_C64U.cfg`, no turbo), naming each; `kernal:` comes from its Kernal ROM setting, and the `u64_kernal` fixture switches it for a test and puts it back; when a test fails and leaves its board away from the menu, a crash snapshot (64 KB, and with `run --u64-trace` the bus cycles before it) goes into the test's folder, `u64-snapshot/`, before the ladder resets anything; with firmware that has `machine:input` (C64 Ultimate 1.2.0 on) the station has `keys_hw` and `nmi` from REST, so `--caps-mask dma,screen_dma,reset_sense` runs the menu and `keyboard/` tests on real keys with no keyboard board (`station.u64.keys_problem` in run.json says why when it doesn't) |
| Run in one video standard, or both, on a Kawari or C64 Ultimate station | `--region PAL\|NTSC\|both` (needs `region_switch`: the keyboard board's `V` on a Kawari, the System Mode setting over REST on a C64 Ultimate whose station says `region = "switchable"`); `both` is two runs, folders ending `-pal` and `-ntsc`, JSON `{"exit_code", "runs": [...]}` |
| Some tests only | `--tests tests/smoke` (repeatable) or, after `--`, pytest's own `-k EXPR`, `-x`, `-v` |
| How long a selection takes | `--estimate` (runs nothing) |
| A run with the TR in another port setup than the station file says (direct, or an extender and its slot) | `--port-setup "X-Pander 3, slot 1"` on `run`, `sweep`, `exec`, `shell`, `compare` or `survey`: every record of the run, and of the runs it starts, carries it with `port_setup_from` `run`; without it the station file's `port_setup` stands (`station file`); the station file is not changed; the preflights and `--estimate` show it and where it came from |
| A timing knob's margin, each way (how far `nS_PLAprop` can rise or fall before reads fail) | `treadmill sweep p --station <id> --fw ref=main --define Dbg_SerTimChg --both --powered-since HH:MM --json` (when the machine was switched on, `--powered-for MIN` or `--assume-warm`: refused without one, and it waits until the machine has been on `--warmup 30` min; `--cold` runs at once before then instead, a cold pass whose records `margins suggest` and the charts leave out; `--probe idread` on a TR+, counting ROM and IO2 reads apart; `--probe menu` on any TR, not for a knob that times DMA, and `menu-dma` (its screen memory read by DMA, on a TR+) for a CPU knob on a station whose video read does not settle; for the DMA knobs, with `--define Dbg_SerDMA`: `zpattern` (`z###`, `--z-pages`), `reuloop` or `reuloop-sprites` (the C64's REU loop; Special IO is set to the REU and put back), `reuloop-ff00` (that loop started by the $FF00 write and reading it back: `nS_DMAAssert`'s lower edge), `refresh` (REU transfers beside and into the page the VIC refreshes: RAM corrupted where no DMA is pointed, for `nS_DMASetup` and `nS_DMARWDelay`; Special IO set to the REU and put back), `cpuwatch` (the C64's writes beside `z###`, for `nS_DMAAssert`), `noise` beside any of them (screen noise against a baseline at the defaults), `dblsample` beside any probe on a build with `--define DbgDoubleSample` (the firmware's own count of the bus reads it took too early, by `tq`: the lower edge of `nS_RWnReady`, `nS_PLAprop` or `nS_VICStart` under whatever the other probe runs), `launch` the `--game` file as that load, launched fresh for every point and judged on nothing, `viccol` an Ultimax cartridge judged by the VIC's own collision registers with no picture (`viccol-high` with its screen and sprites in ROMH too); `vicrom` for the VIC knobs (video, any TR), `vicrom-cpu` with the C64 counting its own ROMH reads too (by DMA on a TR+; `nS_VICDHold`'s upper edge), `vicrom-high` that with its screen and sprites in ROMH too, read while Phi2 is high (`nS_RWnReady` and `nS_PLAprop` by video; it holds `nS_VICDHold` at 280 while it runs, since a TR+ stops answering under it at the default, and cannot sweep that knob), `game` a game by video, relaunched at the defaults for every point and judged against its own crops there, what moves in them masked (the TeensyROM's own Jupiter Lander, its ship, unless `--game FILE`, `sd:/path` or `teensy:/path`; `--game-crops`, `--game-keys` through the keyboard board; trusted by its known-bad value, a C64 in NTSC at `nS_RWnReady` 63 on the release values; `--past-cap` walks `nS_VICDHold` above its cap with it, listening for a silent board, on a station with the mains relay), `krread` for Kernal Replace's sense knobs (video, which carries its counts; Special IO, the Kernal file and `KSenseMode` set and put back), `regread` (the REU's registers read back by the C64, a slower handler than idread's; Special IO set to the REU and put back; a default it answers late still starts, and `--from N --to d` walks up to the edge below it, as for `swiftread`; each point's `measures` keep each register's reads and wrong values, so nothing is read after the run), `regread-jobs` (the same beside the host's DMA write jobs), `regread-menu` (the menu's own IO1 handler; `nS_PLAprop` only), `swiftread` (SwiftLink's command and control registers read back by the C64; Special IO set to Swift-Turbo/Modem and put back), `u64trace` on a C64 Ultimate (idread's reads judged from the Ultimate's bus trace, the wrong bits named; needs UDP 11002 let in from the Ultimate); repeat `--probe` for several; `--image minimal` for MinimalBoot's knobs (idread by video, any TR with a capture), `--usb-load` for `nS_MaxAdj`'s upper edge; `--scan LO:HI --grid LO:HI` maps `nS_DMASetup` by `nS_DMADataHold`; `--to` for one edge; `--scan LO:HI` for every step of a range; `--values A,B,...` for just those values, in order; any value in `--from`, `--to`, `--scan` and `--values` can count from the knob's default on the board (`d`, `d-120`, `d+52`); `--region PAL|NTSC` switches the standard first, where the station can; `--passes N` for a drifting machine; `--free` moves `nS_DMASetup` without its held sums; `--multi-io TDrive=KERNAL,SwiftLink=On,REU=On` on a build with the Multi IO page puts that set in place of the REU or SwiftLink Special IO and every field back after, kept in the record as `multi_io`; `--set KNOB=VALUE` holds another knob for the whole sweep and moves the limits with it (`--set nS_RWnReady=0` for `nS_PLAprop`'s lower edge; `--set-rule G2` when G2's rule chose that hold, kept as `set_rule` so the charts count the walk as `nS_PLAprop`'s own); `--step`, `--fine`, `--repeat`, `--dwell`); limits from `treadmill/knobs.py`, a spec past them is refused (exit 2); the defaults are restored on exit; `margins.json` in the run folder |
| Every knob's margin on a station (a margin run) | `treadmill run --station <id> --fw ref=main --define Dbg_SerTimChg --define Dbg_SerDMA --tests tests/sweep --powered-since HH:MM --json`, about 90 minutes on a TR+ (go-ahead first; the warm-up as for a sweep); `-- --margin-fine 2` bisects every edge to 2 ns with three samples a point, for a build whose waits land within a few ns; `docs/knobs.md` says which test covers which knob; then `treadmill margins suggest` for its floors |
| Two builds' margins on one station, unattended (a base and a tip, every standard, the newer probes too) | `treadmill compare --station <id> --base <ref> --tip <ref> [--region both] [--power-off] --powered-since HH:MM --json` (go-ahead first: it flashes both builds and drives the station for hours; ask when the machine was switched on: it waits until it has been on `--warmup 30` min, takes `--powered-since`/`--powered-for`/`--assume-warm`, switches latched-off mains on itself, and otherwise refuses; it prints a preflight first: station and system number, port setup and where it came from, both builds and commits, defines, standards, warm-up, mains at the end, how long; `--dry-run` shows the preflight and the steps): per standard the full margin set and the vicrom-high, idread with `nS_RWnReady` held, and vicrom-cpu sweeps on the base, then on the tip, both at `--fine 2` with three samples a point; `margins.csv` and `compare.json` in `reports/compare-<time>-<station>/`; a failed step leaves the rest |
| A soak at the values a build ships with (acceptance before a release) | `treadmill run --station <id> --fw ref=<branch> --tests tests/soak --soak 10 --powered-since HH:MM --json` (go-ahead first; the warm-up as for a sweep): each probe the station can run (idread, reuloop, reuloop-sprites, refresh, regread, regread-jobs for three times as long, regread-menu, reustream, reustream-sd, vicrom, vicrom-high, idread-minimal) for 10 minutes, the C64's 16-bit counters read every 10 s so they unwrap; any wrong count or hang fails it; `soak.json` per test; no debug define needed; `reustream-sd` puts a 16M REU on the SD card (firmware that has it, else a skip), refuses a card with its own `/reu.cfg` or `/reu.reu`, and removes both after; with `--define Dbg_SerIsrWait` every soak of the main image also times the end of each PHI2 interrupt (isrwait) and fails on a wait over 1,000 nS, naming the code it interrupted, which finds a build at risk and does not clear one built without the define |
| The margins recorded so far, a chart of them, or a station's floors | `treadmill margins table` (or `csv`) `[--station <id>] [--knob p] --reports reports`; `treadmill margins map [--mark nS_DMASetup=414]` writes `reports/margin-map.html` (an overview per machine, every knob's window around its default with red ends where it failed and green at a limit, and the same windows on a time line from the Phi2 rise, a section per firmware routine; then, collapsed, a chart per knob, a row per record), `--mermaid` prints gantt blocks for a PR; `treadmill margins svg --out <folder> [--knob p] [--commit <sha>] [--tag cand] [--hold nS_RWnReady=105] [--release nS_PLAprop=178] [--band "KNOB=LOW:HIGH=WORDS"] [--note KNOB=WORDS] [--mark nS_PLAprop=150] [--build 88f5c805=main] [--build cand=release]` writes a static SVG per knob for a public doc and `margin-key.svg` (a row per machine from the tightest end its probes found each side, then the window the machines on the main image share; no tooltips; rows by the station file's `public_name` (as "#24 C64C") and standard, else machine model and standard, never a station id; a walk held by G2's rule (`set_rule`) counts as the swept knob's own, and `--hold` counts the release candidate's older holds); `treadmill margins import <run>...` makes records of the PR #99 script's runs; `treadmill margins suggest --station <id> --commit <sha>` (the commit that ships; `--commit` filters every view, `--port-setup` keeps one setup's records: the run's `--port-setup`, else the station file's `port_setup`, carried in every record) prints `[margins]` floors to copy into the private station file (the user does that) |
| The manufacturing test of new TR+ boards | `treadmill mfg --station <id>` at the operator's terminal: it prompts for the cables, the buttons, the LEDs and the power-off (and for the reset and a standard switch when the station's keyboard board cannot do them), and loops board after board (`--boards N` to stop); on a station with `allow_eeprom_reset = true` it resets each board's settings to their defaults once step 3's checks pass; `--snapshot-sd <folder>` writes the SD golden and `--station <id> --snapshot-vms` the /VMS package golden from one board with a card of the new image; the log is `data/mfg/boards.csv`, the evidence `reports/<run>/boards/` (README, "Manufacturing test") |
| An investigation script under the harness | `treadmill exec --station <id> script.py [-- args] --json`; a `result` the script sets comes back |
| A machine whose TR does not answer on USB (an extension host), or no TR at all | Every command that opens the TR refuses within 5 s, exit 4, when its port does not open ("did not open within 5 s: nothing on the board answers USB"); `power cycle` brings such a TR back to the menu. To drive the machine as it is, `exec` or `shell` with `--no-link`: video, the keyboard board and a C64 Ultimate's REST; `board`, `link`, `menu`, `dbg` are None; `keys` the keyboard board's, else the Ultimate's; the standard from the Ultimate's System Mode or a fixed registry region, else `--region PAL\|NTSC` states it (a Kawari); no `--fw` |
| Check the keyboard board's own features | `treadmill exec --no-link --station <id> scripts/2026-11-19-keyboard-board-features.py --json` (about six minutes; restarts the C64 many times; `-- --skip tod,kawari` to leave outputs out) |
| Poke the board interactively | `treadmill shell --station <id>` (`link.ping()`, `screen.read().rows()`, `menu.open("/Games")`, `keys.press(F1)`, `dbg.letter("t")`, `kbd.reset()`) |
| One station's whole picture: every knob's margins on one build, unattended, and what moved since its last survey | `treadmill survey --station <id> --fw ref=<ref> --powered-since HH:MM --json` (go-ahead first: it flashes the debug build and the release build and drives the station for hours, about 8 on a TR+; `--dry-run` shows the preflight and the steps and drives nothing): a station check, the cold pass while the machine warms up (`--no-cold`), every knob's steps by the methods in `docs/knobs.md` (`nS_PLAprop`'s held steps record G2's rule; `--set six` for the six the release measured best; `--only jobs-r,soak`, named without the dry run's `pal-`/`ntsc-`/`cold-`; `--allow-dirty` with `--fw path=`), in PAL and NTSC on a machine that switches (`--region`), the soak on `--fw` itself, `margins.csv`, the mains latched off (`--leave-on`); a wedged step gets one power cycle and a station check, a failed recovery or a second exit 4 right after one stops it; a capability the station file gives that the check did not find fails it; `survey.json` in `reports/survey-<time>-<station>/` lists each edge that moved past max(2 x fine, 10 ns) since the station's previous survey, as another build or the same build (a warning) |
| What is on the screen now | `treadmill screen --station <id> --json` (`--exact` prefers DMA, `--xcheck` compares both) |
| A rig's first setup | `treadmill calibrate --station <id>`, then `treadmill harvest --station <id>` |

`run` streams pytest's output, then prints the summary; under `--json` the
pytest output goes to stderr and stdout holds `run_dir`, `report`, `summary`,
`exit_code`, `tests` (nodeid, outcome, duration, message, folder), `station`,
`board`, `firmware`, `aborted`.

## Reading a run

`reports/<timestamp>/run.json` is the record: `station` (id, model, region
from the registry, standard from the banner, caps, tr_kind, keyboard: open,
fitted, or the problem that kept it closed), `board` (version, built,
machine_line), `firmware` (spec,
commit, describe, dirty, defines, tag, version, stamp, flashed, cached,
build_log), `video` and `calibration`, `tests`, `summary`, `exit_status`,
`aborted` (why a run ended before its tests: a station or firmware problem),
`recoveries` (the ladder rungs the run needed: `reconnect`, `reset`,
`ext-reset`, `usb-reboot`, `power-cycle`; and `setup-retry <probe>`, a
probe launched once more because its program never came up), `rereads` (the
file and memory reads that lost data on the way and were made again; pytest
hides their `[link]` lines when the test passes). `report.html` renders it for
a person. Each test's folder holds `serial.log` (the board's raw output
during the test), `events.json`, `kbd.log` (the keyboard board's lines both
ways), the screens a golden check read
(`<name>.screen.txt`) with `<name>.diff.txt` when they differed, `frames.png`
(the last frames before a failure) and `xcheck.json`.

A failed golden check: read the diff; the screen read is on the left, the
golden on the right, `^` under the cells that differ. A video read that
disagrees with DMA above 1 % fails the test on its own (`xcheck.json`):
recalibrate or reharvest before blaming the firmware.

## Writing a script for exec

Globals: `session`, `station`, `board`, `link`, `screen`, `menu`, `keys`,
`hw_keys` (matrix keys with `hold`, `release`, `release_all` and `restore`:
the keyboard board, else a C64 Ultimate's REST; None when neither),
`kbd`, `dbg`, `video`, `firmware`, `artifacts` (a folder to write into),
`run_dir`, `log`. The board is at the menu when the script starts (not with
`--as-is`); under `--no-link` the TR's names are None and the script checks
`kbd` before it relies on it.
Set `result` to what the caller should get back. `scripts/example.py` is the
pattern. Name a one-off script `scripts/YYYY-MM-DD-<topic>.py`, the day it
first ran on a bench, with the same date in its docstring's first paragraph;
README's "Adding a test or a script" has the rest (what the docstring says,
putting things back, when a script becomes a test).

## Self-tests and the fake board

`TREADMILL_FW_REPO=<checkout> python -m pytest -q -p no:anyio selftest` runs
everything with no hardware (about ten minutes); `selftest/test_hw_tests_offline.py`
runs the real `tests/` tree against the fake board. With `TREADMILL_FAKE_BOARD=1`
every command above runs against the fake, so a new test or script can be
tried before it meets a board.
