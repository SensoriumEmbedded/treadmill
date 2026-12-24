# The timing knobs and their margin tests

A TeensyROM build with `Dbg_SerTimChg` takes `t<letter><digits>` over USB
serial and answers with a listing of every knob's value; `td` puts them back
to what video detection set for the machine's standard (the firmware's
`Source/Teensy/SerUSBIO.ino`, and `MinimalBoot/Min_SerUSBIO.ino` for the
minimal image's subset). A *margin* is how far a knob moves each way from
its default before the bus path it times goes wrong; the tests under
`tests/sweep/` measure it per machine and hold it to each station's floors.

`treadmill/knobs.py` is the table this page describes, and
`selftest/test_knobs.py` checks its letters, names and digits against the
configured checkout. The defaults below are TeensyROM 0.9.1's
(`Source/Teensy/MinimalBoot/Common/Common_Defs.h`, and per standard
`SetVideoStdDMATiming()` in `IOHandlers.h`), whose waits convert to Teensy
cycles once before they spin. `knobs.py` keeps PR #121's for the fake board
and the self-tests built on it: `nS_RWnReady` 143, `nS_PLAprop` 150 and
`nS_VICStart` 215, the rest as below. On a board the listing after `td` is
the authority. The firmware's
`docs/Architecture/DMA-Phi2-Timing.md` explains the DMA cycle these knobs
time, and `docs/Architecture/Constraints.md` why the PHI2 path cannot grow.

Times *from rise* count from `StartCycCnt`, latched at the Phi2-rising
interrupt; *from fall* from the Phi2-falling latch; *from re-latch* from the
second latch `DMAByte()` takes at `nS_DMASetup`.

## The knobs

| Variable (command) | Digits, unit | Images | Board | What it times | PAL | NTSC | NTSC C128 |
|---|---|---|---|---|---|---|---|
| `nS_MaxAdj` (tm) | 4, ns | main, minimal | both | ISR entry: an interrupt this long after the last is late, and the count is pulled back by the excess | 1030 | 993 | 993 |
| `nS_RWnReady` (tr) | 3, ns | main, minimal | both | from rise: read address and R/W | 135 | 135 | 135 |
| `nS_PLAprop` (tp) | 3, ns | main, minimal | both | from rise: read ROML/ROMH/IO1/IO2, then drive the byte or call the IO handler | 178 | 178 | 178 |
| `nS_DataSetup` (ts) | 3, ns | main, minimal | both | from rise: latch a C64 write to a TR-served address | 221 | 221 | 221 |
| `nS_DataHold` (th) | 3, ns | main, minimal | both | from rise: release a TR-driven read | 390 | 390 | 390 |
| `nS_VICStart` (tv) | 3, ns | main, minimal | both | from fall: sample address and ROMH in a VIC cycle (Ultimax images) | 220 | 220 | 220 |
| `nS_VICDHold` (ti) | 3, ns | main | both | from fall: release a VIC-cycle ROMH drive | 370 | 370 | 370 |
| `nS_DMAAssert` (ta) | 3, ns | main | TR+ | from fall: assert /DMA | 40 | 40 | 40 |
| `nS_DMABAWait` (tb) | 3, ns | main | TR+ | from fall: sample BA, steal the cycle or skip it | 200 | 200 | 200 |
| `nS_DMASetup` (te) | 3, ns | main | TR+ | from fall: drive the address (and R/W, in firmware without `nS_DMARWDelay`), then re-latch | 454 | 430 | 460 |
| `nS_DMARWDelay` (tj) | 3, ns | main, newer firmware only | TR+ | from re-latch: R/W low on a DMA write | 30 | 30 | 30 |
| `nS_DMADataHold` (tw) | 3, ns | main | TR+ | from re-latch: release data on a DMA write | 430 | 424 | 394 |
| `nS_DMADataSetup` (ty) | 3, ns | main | TR+ | from re-latch: latch data on a DMA read | 390 | 404 | 374 |
| `Cyc_KernProp` (tk) | 2, Teensy cycles (1.23 ns at 816 MHz) | main | TR+ | Kernal Replace's Skoe sense: wait before sampling ROMH on a KERNAL read | 35 | 35 | 35 |
| `KSenseMode` (tx) | 1, mode | main | TR+ build only | the HIRAM sense method from the next launch: 0 Skoe, 2 DMA, 9 auto (DMA on a C128); a mode, not swept, and `td` leaves it | 9 | 9 | 9 |
| `nS_KSenseSample` (tn) | 3, ns | main | TR+ build only | from re-latch: sample ROMH in the cycle stolen after a write to $00/$01 (DMA sense) | 250 | 250 | 250 |

On a plain TR the DMA and Kernal Replace knobs exist but time nothing, and a
letter a build does not know sends its digits on as commands of their own,
so `tx`, `tn` and `tj` go only to a board whose listing shows them. A PAL C128
keeps the PAL set; no rig has measured one.

## How far a sweep goes

A sweep refuses a spec past these limits (exit 2). Several follow another
knob's value; the cycle is 1015 ns on PAL and 978 ns on NTSC.

| Variable | Lowest | Highest | Why |
|---|---|---|---|
| `nS_MaxAdj` | the cycle less 120 | 1200 | far below the cycle every wait collapses into contention |
| `nS_RWnReady` | 0 | `nS_PLAprop` | past it, it is `nS_PLAprop` that sets the sample point; idread was clean down to 60, the floor until then, on every machine swept, and a game cartridge has since put a PAL C64C's edge at 123 (a select read too early, in the edges table) |
| `nS_PLAprop` | `nS_RWnReady` | its default plus 180 | below `nS_RWnReady` the wait returns at once; at plus 120 the up side of several machines ended at the limit, clean |
| `nS_DataSetup` | 0 | 480 | no lower edge is expected: the wait has run out by the time a handler reads the data |
| `nS_DataHold` | 250 | 520 | a Phi2 check caps the drive near fall plus 50 anyway |
| `nS_VICStart` | 60 | 310 | at 320 a TR+ on NTSC stopped answering on USB until a power cycle (BACKLOG 39) |
| `nS_VICDHold` | 250 | its default, 370; 520 with `--past-cap` | higher breaks Ultimax cartridges on NTSC (`Common_Defs.h`), and a VIC-cycle hold has silenced a TR+ (BACKLOG 39, 59); vicrom stops at the cap, and only the game probe walks past it, listening for a silent board, on a station with the mains relay |
| `nS_DMAAssert` | 0 | 420 | |
| `nS_DMABAWait` | 60 | 400, and below `nS_DMASetup` | |
| `nS_DMASetup` | 330 | 520, and the held sums inside the cycle | |
| `nS_DMARWDelay` | 0 | 300 | writes were clean to 150 on a C128 and to 225 or more on two C64s |
| `nS_DMADataHold` | 250 | the cycle less 60, less `nS_DMASetup` | the release collapses near the next fall |
| `nS_DMADataSetup` | 250, and 20 above `nS_KSenseSample` | the cycle less 20, less `nS_DMASetup` | |
| `Cyc_KernProp` | 5 | 99 | |
| `nS_KSenseSample` | 50 | 20 below `nS_DMADataSetup` | the sense address is held only until the latch |

`nS_DMASetup` is swept with the release (`nS_DMASetup + nS_DMADataHold`,
884/854/854) and the latch (`nS_DMASetup + nS_DMADataSetup`, 844/834/834)
held where the board's defaults put them, as PR #99 swept it: the two other
knobs move the other way, set in the order that never takes a sum past its
value on the way. `--free` moves it alone; `--grid` maps it against
`nS_DMADataHold` with only the latch held.

`--set KNOB=VALUE` holds any other knob at a value of its own for the whole
sweep, and the limits above follow it. `nS_PLAprop`'s lower edge needs it: at
the default `nS_RWnReady` (135) the address read already lands where the
selects are read, so the walk stops there; with `--set nS_RWnReady=0` it goes
down to 0. A record made that way carries `set`, is compared only with
records that set the same, and gives no floor. `test_cpu_margins.py` sweeps
`nS_PLAprop` down that way as a case of its own, with the bus read probe and
with the game. It holds `nS_RWnReady` a fine step above the lowest value the
machine is clean at with the same probe (the same run's sweep of it, else one
made first), or at 0 when it is clean all the way down: a machine can fail on
the address read before the selects, as a C64 in NTSC does under the game at
`nS_RWnReady` 63, and a hold below that fails `nS_PLAprop` at its default.
A hold chosen that way names G2's rule in its record (`set_rule`), and
`margins svg` counts the walk as `nS_PLAprop`'s own; the 0 held where no
value of `nS_RWnReady` ran clean names none (the survey refuses that step).

A side that walked to its limit and stayed clean has no edge: its record
says `limit` with the value and gives no `margin`, and the table's `limit`
column names it, since how far that side's window goes is not known. A side
whose limit is the default (`nS_VICDHold` up, while its cap is its default)
is recorded that way too, rather than left out.

## What breaks each way, and what finds it

| Variable | Down | Up | Probes | Test |
|---|---|---|---|---|
| `nS_MaxAdj` | below the cycle every cycle is pulled back; reads fail when the shift eats a margin | late interrupts go uncorrected; shows only under USB load | idread, and idread under USB load | `test_cpu_margins.py`, `test_minimalboot_margins.py` (both without load and under it) |
| `nS_RWnReady` | address or R/W read before valid: a write taken as a read is dropped; the select read follows it and moves earlier with it, so a late select is missed (/ROMH under a game cartridge) | stops at `nS_PLAprop` | idread; regread-jobs (the REU's registers beside the host's DMA jobs); game (Jupiter Lander's ship); vicrom-high; viccol-high; dblsample beside idread, vicrom-high or viccol-high, or beside a game cartridge under `launch`, for the lower edge (only the cartridge has shown the missed select) | `test_cpu_margins.py` (idread or the menu, regread-jobs, game), `test_minimalboot_margins.py` |
| `nS_PLAprop` | selects sampled before asserted (IO first) | data leaves late (IO first; a handler with more code before its drive first of all) | idread; the menu at the floors; vicrom-high; viccol-high; regread, regread-jobs, regread-menu and swiftread on a TR+; dblsample beside any of them, for the lower edge | the same two |
| `nS_DataSetup` | write latched before the data is valid | latched after the fall | idread (a wrong IO2 write is a wrong IO2 read; a wrong `$DE00` write a pass of wrong ROM reads) | the same two |
| `nS_DataHold` | data released before the C64 latches | drive into the VIC's half (capped) | idread; viccol-high (the VIC's fetches while Phi2 is high) | the same two |
| `nS_VICStart` | ROMH sampled before the VIC's address is valid | the VIC latches before the data arrives | vicrom; viccol; dblsample beside either, for the lower edge | `test_vic_margins.py` |
| `nS_VICDHold` | released before the VIC latches | drives into the CPU's half; past its cap the board can go silent until a power cycle | vicrom; viccol; vicrom-cpu counts the CPU's wrong reads before the C64 hangs; up past the cap, game with the board's listing after every crop | `test_vic_margins.py` (past the cap on a station with the mains relay) |
| `nS_DMAAssert` | in the Phi2 interrupt nothing: the wait has run out before the code reaches it; in `DirectREU` and `KDS_Begin`, where it is live, /DMA too soon after the write that started the transfer | /DMA lands in the CPU's cycle | zpattern, cpuwatch, noise; for the lower edge reuloop-ff00 (the write that starts the transfer goes to RAM, so an early assert can spoil it), reuloop and krread (a C128's DMA sense) | `test_dma_margins.py` |
| `nS_DMABAWait` | wrong steal decision on badline and sprite cycles | the same | zpattern, reuloop-sprites, noise | `test_dma_margins.py` |
| `nS_DMASetup` | the drive lands in the VIC's half: noise first, 30-50 ns before data errors; R/W low before the VIC's refresh read is over writes the cells being refreshed, and the DMA's own bytes stay right | R/W and address late: write errors | zpattern, reuloop, noise; refresh for the RAM no DMA is pointed at | `test_dma_margins.py` |
| `nS_DMARWDelay` | R/W low before the VIC's refresh read is over, at a low `nS_DMASetup` | R/W low too late for the write to land | refresh | `test_dma_margins.py` |
| `nS_DMADataHold` | write data released too early | the release reaches the next fall: collapse | zpattern, reuloop, noise | `test_dma_margins.py` |
| `nS_DMADataSetup` | read latched before the data is valid | latched after the fall | zpattern, reuloop, noise | `test_dma_margins.py` |
| `Cyc_KernProp` | ROMH not yet reacted: the KERNAL taken for RAM | the replacement driven late | krread (Skoe sense, a C64) | `test_kernal_margins.py` |
| `nS_KSenseSample` | ROMH not yet asserted: a wrong sense | stops 20 below `nS_DMADataSetup` | krread (DMA sense, any TR+) | `test_kernal_margins.py` |

## The probes

All live in `treadmill/probes/`. A probe counts on the C64 or reads the
picture; the TeensyROM cannot see its own bus errors. While a knob that times
DMA is off its default (or `nS_MaxAdj`, which moves every cycle's start), a
probe reads its counters by DMA only with the defaults back in place, and
nothing resets the C64 (a C128 can hang on DMA right after a reset).

| Probe | Workload | Fails on | Needs |
|---|---|---|---|
| `idread` | an EasyFlash cartridge reading its ROM and its IO2 page, counted apart; every pass it writes the IO2 page a new pattern and `$DE00` the other bank, whose ROM pages differ, so a dropped or wrong write shows as wrong reads | wrong reads | a TR+ (counters by DMA) |
| `idread-minimal` | the same, handed to MinimalBoot with a bank-64 chip, counters on the top row | wrong reads | video, any TR |
| `menu` | reset, boot, compare the root listing with its golden | cells that differ; no boot | video or DMA; not for a DMA knob |
| `zpattern` | the firmware's `z###`: host DMA writes and reads at $C000, five patterns | bad bytes, pre-fill included; a stall is a hang | `Dbg_SerDMA`, a TR+ |
| `reuloop`, `reuloop-sprites` | `reuclient.a`: REU stash, fetch and compare, the C64's own DMA; all eight sprites on for the second | bad rounds | Special IO at the REU (set and put back), a TR+ |
| `reuloop-ff00` | the same loop with each transfer started by a write to $FF00, which the program reads back with the Kernal switched out | bad rounds; $FF00 writes that read back wrong | the same |
| `refresh` | `refresh.a`: $3F00, the page the VIC refreshes, and $7F00, one it does not, filled and checked around four 8K REU to C64 transfers to $4000; then 32 of 256 bytes into $3F00, started at sixteen points of the raster line; it runs nothing while the timing values change, which go in one at a time | bytes changed in either page, bytes a transfer wrote wrong, transfers the REU did not report done and equal, each counted apart in the point's `measures`; a program in the C64's memory that no longer matches its file | the same |
| `cpuwatch` | `cpuwatch.a` checks its own writes while `z###` runs beside it | passes with a wrong byte | `Dbg_SerDMA`, a TR+ |
| `regread` | `reureadback.a` with `HAMMER`: the REU's registers $DF02-$DF08 read back every 9 cycles, a CIA2 NMI storing to $D418 | reads that are not the value written | Special IO at the REU (set and put back), or a Multi IO set with the REU (`--multi-io`); a TR+. Its setup refuses only reads wrong twice (open bus), so a default the handler answers late starts; `--from N --to d` walks up to the edge below it. Each point's `measures` keep each register's reads, late and twice counts and wrong values |
| `regread-jobs` | the same, with the host's WriteC64Spans jobs at $6000 beside it, each slice started on the NMI's store | wrong reads; refused jobs; a last job that did not land | the same |
| `regread-menu` | `menuread.a`, written by DMA and entered from the menu's interrupt: the menu's IO1 presence registers and version string | wrong reads | a TR+; `nS_PLAprop` only, nothing else set |
| `swiftread` | `reureadback.a` with `HAMMER` and `SWIFT`: SwiftLink's command and control registers, $DE02 and $DE03, read back, two IO1 reads every 26 cycles; the command keeps SwiftLink's own interrupts off, so only the CIA2's NMI storing to $D418 runs | reads that are not the value written | Special IO at Swift-Turbo/Modem (set and put back), or a Multi IO set with SwiftLink (`--multi-io`); a TR+. Its setup refuses only reads wrong twice (open bus), so a default the handler answers late starts; `--from N --to d` walks up to the edge below it. Each point's `measures` keep each register's reads, late and twice counts and wrong values |
| `dblsample` | beside another probe: the firmware's own counts of the cycles whose address and R/W, selects, or VIC-half address and /ROMH changed after it read them, taken with `tq` | the counts the knob swept times (`nS_RWnReady` the address and the selects, `nS_PLAprop` the selects, `nS_VICStart` the VIC half; any other knob all three); no cycles compared | a build with `DbgDoubleSample` and `Dbg_SerTimChg`, main image; `nS_PLAprop` at its default for an `nS_RWnReady` sweep; an Ultimax cartridge for the VIC half |
| `launch` | the `--game` file, a cartridge or a program, launched fresh at the defaults before every point | nothing: it is the load another probe judges under | any TR; a probe that judges, such as `dblsample`; not for a DMA knob |
| `noise` | beside another probe: pixels that change by more than 48 levels between frames | three times the baseline and 100 pixels above it; no frame pairs | video, with contrast in it |
| `vicrom` | `vicrom.a`, an Ultimax cartridge whose glyphs the VIC fetches from ROMH | the 95th-percentile frame's steady pixels off the reference, past the baseline by four times its spread and a quarter cell at least; no frames | video with contrast in it, any TR |
| `viccol` | `viccol.a`, an Ultimax cartridge with eight sprites in complementary pairs over blank characters; only its charset is in ROMH | frames in which the VIC's collision registers are not zero, counted by the C64; a self-check that the registers answer | a TR+ on the main image (counters by DMA); no video |
| `viccol-high` | the same with the screen matrix, the sprite pointers and the sprites' data in ROMH too, read while Phi2 is high; a sweep holds `nS_VICDHold` at 280 | the same | the same; a board that goes silent under vicrom-high goes silent under it (BACKLOG 59) |
| `vicrom-cpu` | the same, and the C64 reads two pages of ROMH from a loop in RAM, counting the wrong answers | the picture, or wrong CPU reads | video, any TR; the CPU's counts by DMA, on a TR+ |
| `vicrom-high` | `vicrom-cpu` with the screen matrix and eight sprites in ROMH too, which the VIC reads while Phi2 is high, through the CPU cycle's path; a sweep holds `nS_VICDHold` at 280 while it runs, since a TR+ stops answering USB under it at the default (BACKLOG 59) | the same, and the sprites' box judged on its own the same way | the same; not for `nS_VICDHold` |
| `game` | a game by video, relaunched at the defaults for every sample: five crops half a second apart as its reference, then the value and ten crops 0.8 s apart, inside the 15 s Jupiter Lander's page lasts, only crops on the page judged; by default the TeensyROM's own Jupiter Lander, the ship on its instructions page; `--game` for another (the text area, `--game-settle`), `--game-keys` to start play | more than max(100, 4 x noise) still pixels changed against the reference, the pixels that move in it masked | video, any TR; not for a DMA knob (it resets to relaunch). Trusted by its known-bad value: a C64 in NTSC garbles the ship at `nS_RWnReady` 63 on the release values, scored 1,563 where clean values score 0. A hang on a picture still right passes |
| `krread` | `krread.a` under Kernal Replace, the probe KERNAL its own with the filler inverted; its counts on the top row, read by video, so no host DMA reaches it while it runs | reads without the replacement, or with it over RAM | a TR+ with video; the Kernal file, Special IO and `KSenseMode` set and put back |

`--usb-load` (and the tests' loaded cases) runs version requests through
idread's dwell, so the board's interrupts arrive late.

## A margin run

```
treadmill run --station <id> --fw ref=main --define Dbg_SerTimChg --define Dbg_SerDMA --tests tests/sweep
```

about 90 minutes a TR+ station, less on a plain TR, which skips the DMA and
Kernal Replace tests. Edges are bisected to 5 ns, enough for a build whose
waits move in steps of about 12 ns; a build whose waits convert to cycles
once lands within about 4 ns, so its runs take `-- --margin-fine 2`, which
bisects every edge to 2 ns with three samples a point on every knob (the
slow knobs' points take three times as long). Each sweep leaves a `margins.json` in its test's
folder; `treadmill margins table` lists them, `treadmill margins map` charts
them (an overview per machine with every knob's window around its default,
red where it failed and green at a limit, and the same windows on a time line
from the Phi2 rise, a section per firmware routine; then, collapsed, a row per
record, its clean
window and every value probed beneath it; `--mermaid` for a PR;
`treadmill margins svg --out <folder>` a static SVG per knob for a public
doc, a row per machine (its station file's `public_name`) from its tightest
ends and a row for the window the machines on the main image share (a walk
held by G2's rule counts, `--hold` counts older ones), with `--release` and
`--band` for the release value and an old wait's landing), and
`treadmill margins suggest --station <id> --commit <sha>`
prints the `[margins]` floors to copy into the station file, from the records
of the commit that ships only (and with `--port-setup`, of one port setup:
the run's `--port-setup`, else the station file's `port_setup`, rides in
every record). A sweep whose
walk failed anywhere probes the default once more with the defaults back; a
failure there is the TeensyROM's own state left bad (an IO1 read past its
edge once garbled the menu until the Teensy restarted), so the Teensy is
restarted through the USB reboot and the default checked again, and the
record keeps it as `after_walk`. A test fails when the default still fails
and when an edge stops short of its floor, and warns when an edge shrank
against the newest earlier record of the same station, knob, edge and probes
on another build.
Sweeps under USB load are recorded but held to no floor.

The refresh probe exists because the others passed a build that corrupts
RAM. They check the bytes a DMA wrote. The C64 #14 in NTSC read clean under
zpattern and the REU loop with `nS_DMASetup` anywhere from 345 to 515, while
at 400 to 425 R/W went low during the VIC's refresh read and changed bits in
the page being refreshed; below 400 it was clean again. A margin for `nS_DMASetup`
recorded without `refresh` says nothing about that.

A sweep of `nS_DMASetup` with its sums held sends three values, one at a
time. reuloop's C64 program kept its transfers going meanwhile until
2026-12-23, so the ones on a half-made set counted against the point: edges
recorded with it before then can be nearer the default than the machine's.
The programs of reuloop and refresh now wait while the values go in, and
stop by themselves before they go back.

`treadmill survey --station <id> --fw ref=<ref>` runs these sweeps on one
station unattended, by the methods above, with the cold pass during the
warm-up and the soak, and lists the edges that moved since the station's
last survey (README "Surveys").
