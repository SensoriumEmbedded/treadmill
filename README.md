# TReadmill

Hardware-in-the-loop validation for TeensyROM firmware: the suite drives real
Commodore 64 and 128 machines through the TeensyROM's own remote protocol,
watches them through a video capture device and (on a TR+) DMA readback, builds
and flashes the firmware under test, and runs for hours unattended across a
list of stations.

The firmware runs for hours without going anywhere, and you measure it.

## Layout

```
treadmill/            the package: station model, link, observation, firmware, driver, reports
  pytest_plugin.py    options, markers, fixtures, the run record
  cli.py              treadmill run | exec | shell | sweep | compare | margins | mfg | stations | calibrate | harvest | screen | frame | score | viewer
  driver.py           run, exec and shell as library calls
  knobs.py            the firmware's timing knobs: letters, defaults per standard, sweep limits
  sweeps.py           the timing-knob sweep engine: knob x probes x search, and the margins it reports
  probes/             what a sweep samples with: idread, menu, zpattern, reuloop, refresh, cpuwatch, noise, vicrom, viccol, game, krread, dblsample, launch
  margins.py          margin records (margins.json), floors, the shrink check, PR #99's runs imported
  mfg.py              the manufacturing test of new TR+ boards, one after another
tests/                the hardware tests, one concern per file, selected by markers and --station
selftest/             tests that need no hardware (fake board, rendered frames, config)
scripts/              dated one-off investigation scripts for `treadmill exec`; kept, never part of the suite
spikes/               the Phase 1 feasibility probes and their results; a record, nothing new goes here
docs/knobs.md         each timing knob: what it times, its limits, what breaks each way, its probes and test
data/                 rigs, stations, calibrations, glyph banks, goldens, SD fixtures (private parts are git-ignored)
reports/              one folder per run: run.json, report.html, one folder per test
```

## Quick start

```
pip install -e .
treadmill stations                                   # the stations data/stations/*.toml describes
TREADMILL_FW_REPO=<TeensyROM checkout> pytest        # the self-tests, no hardware (about ten minutes)
treadmill run --station <id>                         # the hardware tests against the firmware on the board
treadmill run --station <id> --fw ref=main           # build main for the board, flash it, verify it, then test
treadmill run --station <id> --caps-mask dma,reset_sense,keys_kernal   # the plain-TR tier on a TR+ station
treadmill run --station <id> --fw ref=main --define Dbg_SerTimChg --tests tests/debug
treadmill run --station <id> -- -k "identity or reset" -x            # after --, pytest's own arguments
treadmill run --station <id> --region both           # a Kawari or C64 Ultimate station: the tests in PAL, then in NTSC
treadmill exec --station <id> scripts/example.py     # a script with the station's objects as globals
treadmill exec --no-link --station <id> <script>     # the same without opening the TeensyROM
treadmill shell --station <id>                       # the same names at a Python prompt
```

Every command takes `--json` (the shell excepted) and exits 0 when all is
well, 1 when what ran is not right (a failed test, a build that broke), 2
when the request is wrong (an option, a firmware spec, a station file) and 4
when the station could not be had (no board with that chip id, a busy rig, a
port that will not open). Under `--json` the data is on stdout and
everything else on stderr.

## Rigs and stations

A station is a rig (capture device and optional controls) plus a machine from
the registry plus a TeensyROM board. The bench PC reaches each part over its
own USB cable:

![A station: the bench PC's USB cables to the mains relay, the TeensyROM, the keyboard board and the capture dongle; the relay switches the bench supply, which powers the machine, which powers the TeensyROM and the keyboard board](docs/station.svg)

| Part | Project | What the suite does through it |
|---|---|---|
| TeensyROM, TR or TR+ | [TeensyROM](https://github.com/SensoriumEmbedded/TeensyROM) | Builds, flashes and drives the firmware under test; resets the machine; on a TR+, reads the screen and memory by DMA |
| C64-USBKeyboard board | [C64-USBKeyboard](https://github.com/SensoriumEmbedded/C64-USBKeyboard#external-connections), which draws its wiring | Presses keys and RESTORE, resets the machine without the TR, switches a Kawari between PAL and NTSC, sets the TOD rate ("The keyboard board" below) |
| Kawari | [VIC-II Kawari](https://github.com/randyrossi/vicii-kawari) | Runs a C64 in PAL or NTSC, as the keyboard board switches it |
| Mains relay | [mains-relay](https://github.com/SensoriumEmbedded/mains-relay) | Cuts and restores the machine's mains ("Power control" below) |
| C64 Ultimate | [1541ultimate](https://github.com/GideonZ/1541ultimate), the firmware family it runs | Resets and power-cycles the machine over the network ("A C64 Ultimate" below) |
| Capture dongle | | Reads the screen by video and records the machine's audio |

To add one:

1. Copy `data/rigs/rigA.example.toml` to `data/rigs/<rig>.toml`: the capture
   device and mode (`treadmill frame --station ... --raw` shows what it
   delivers), `firmware_checkout` for the TeensyROM checkout whose tools
   build and flash, and the power backend when the rig has one. Name the
   capture device as DirectShow lists it rather than giving its index: the
   index moves when devices re-enumerate, and another camera then takes
   its place. A run whose board is at its menu while the capture shows only
   black turns video off.
2. Copy `data/stations/example.example.toml` to `data/stations/<id>.toml`:
   the rig, the machine (a registry id from the validation tracker's
   `systems.csv`, named in `data/registry.toml`, or an inline `[machine]`
   table) and the board's chip id as its version banner prints it, plus a
   `[keyboard]` table when the machine has a keyboard board (below), and the
   `public_name` that names the machine in public charts (its registry id
   and model, as "#24 C64C", never a pet name). Name
   stations descriptively (`rigA-sys29-trplus`); `treadmill stations` shows
   the capabilities each one has.
3. `treadmill calibrate --station <id>` finds the text area in the picture
   from the menu's banner row, and `treadmill harvest --station <id>` builds
   the station's glyph bank from the suite's own program (a station without
   one reads with `data/glyphs/<capture class>.npz` when that exists).
   `treadmill screen --station <id> --xcheck` then shows how far the video
   read is from the DMA read. Both files are kept per video standard, as
   the board's banner gives it (`<capture class>__<machine>__PAL`), so a
   station that switches standards calibrates and harvests once in each. A
   file named without the standard is read when the standard's own is
   missing.

Files that name your own boards and machines stay out of git.

### The keyboard board

The C64-USBKeyboard board sits in a C64's keyboard connector and speaks
its own protocol (protocol 1, the C64-USBKeyboard repository's
`Docs/Host_Protocol.md`) on its own USB serial port. It lives in one
machine, so the station names it, in a `[keyboard]` table:

- `chip`: its chip id. It enumerates as `C64USBKeyboard_<chip>`, which is
  how it is found. The TeensyROM's discovery never sends TR commands to it:
  when a board's chip id finds no port, the probe opens only ports whose
  serial string is empty or all digits.
- `kawari_open`: `PAL` or `NTSC`, the standard a Kawari gives with its
  switch header J1 open (it gives the other one closed). `--region` needs
  it; the manufacturing test reads J1 from the keyboard board instead.
- `tod`: the station's TOD rate, `standard` (50 Hz on PAL, 60 on NTSC, the
  default), `50`, `60` or `off`.

It opens after the TeensyROM (or alone, under `--no-link`), under the same
rig lock, and its `?` reply says which outputs are fitted. The station's capabilities come from that
reply:

| When | Capabilities |
|---|---|
| it answers | `keys_hw`, `keys_kernal`, `nmi` (a C64 Ultimate with `machine:input` has them from its REST) |
| `tod` is fitted | `tod_select` |
| `menu` is fitted | `tr_button` |
| `alt` is fitted | `tr_alt` |
| `reset` is fitted | `ext_reset` (a C64 Ultimate has it from its REST) |
| `kawari` and `reset` are fitted, on a machine with a Kawari, with `kawari_open` set | `region_switch` (a C64 Ultimate whose `region` is `switchable` has it from its REST) |

It takes its power from the C64, so it is on USB only while the machine is
on. A station whose keyboard board does not answer opens without these
capabilities, and the tests that need them skip, saying why.

What the suite does with it:

- **Keys.** The `keys` fixture presses keys by DMA on a TR+ and through the
  keyboard board's matrix elsewhere, so the menu tests run on a plain TR;
  `--caps-mask dma` sends a TR+'s keys through the keyboard board too,
  and on a TR+ with no other keys takes `keys_kernal` with it, so the
  key-driven tests skip.
  The `hw_keys` fixture is real keys on the matrix on any TR: holds by
  matrix position (`Matrix.RUN_STOP` and the rest in
  `treadmill/c64/keys.py`) and RESTORE, from the keyboard board, else from a
  C64 Ultimate's REST. After the test it lets go of anything still held and
  sets the TOD rate back. The `kbd` fixture is the board itself, for its
  other outputs.
- **Reset.** `board.ext_reset()` pulls the C64's /RESET without the TR.
  When a TR+ can sense the reset, the recovery ladder tries it after the
  TR's own reset and before a USB reboot, so a TR+ in a handler that
  ignores the port, such as TR BASIC, comes back without one. A plain TR
  cannot sense the reset.
- **Video standard.** With `region_switch`, its `V` command switches the
  Kawari's standard with the C64 held in reset and no power cycle. `run
  --region PAL|NTSC|both` sets the standard before the tests, checks it on
  the TR's banner and reads the picture with that standard's calibration
  and glyph bank. When a Kawari's saved model has changed, J1 open no
  longer gives what `kawari_open` says; the switch then flips J1 once and
  names the value to set.
- **TOD.** When a station opens with its TeensyROM, the TOD line is set to
  the station's rate. `exec --no-link` leaves it as it is.
- **Manufacturing test.** It resets the C64 and switches the standard in
  place of the operator (steps 1 and 5 below).

The board's own features (every protocol command and every fitted output)
are checked by a script, not by the suite: `treadmill exec
--no-link --station <id> scripts/2026-11-19-keyboard-board-features.py`
(about six minutes; it restarts the C64 many times).

### Power control

The rig's `[power]` table cuts and restores the machine's mains. Its
hardware backend, `serial-relay`, is the mains relay (the mains-relay
repository; protocol 1, its `docs/Host_Protocol.md`): a Teensy inside the
bench supply's case that switches the supply's mains through a solid-state
relay. The relay is wired across the supply's own power switch, which makes
that switch its bypass: ON powers the machine whatever the relay does, and
the switch's off position is AUTO, where the relay decides. On AUTO the
supply's switch no longer turns the machine off, so a cartridge or cable
swap uses the machine's own switch, which otherwise stays on. The bench
supply powers the machine under test, so it goes where the capture cable
goes.

- `unit`: the relay's chip id. It enumerates as `MainsRelay_<unit>`, which
  is how it is found; leave it out when one relay is on USB.
- `channel`: the relay channel the supply is on, from 1.
- `off_seconds`: how long a power cycle keeps the mains off, 2 to 60.

A station opens with its relay checked (it answers protocol 1, it is the
unit the rig names, it has the channel, it takes `off_seconds`) and
nothing switched. A relay that is missing or isn't what the rig names
takes the `power` capability away, and the reason shows where the
keyboard board's would. When a station's TeensyROM isn't on USB, the
not-found error says what the relay shows.

With `power`, the recovery ladder's last rung is a power cycle. It fails
when the TeensyROM stays on USB through the cut: the supply's switch is on
ON, the supply powers another machine, or `off_seconds` is shorter than
the supply holds up. Once the menu is back, the rung opens the keyboard
board again (it powers from the machine), sets its TOD line, and switches
a Kawari back to the run's `--region`, since a `V` setting lasts only
until the power goes. With the reboot rung's bootloader problem still open
(BACKLOG 42), the power cycle also brings back a board that rung left in
the bootloader.

- `treadmill power --station <id> status` checks the power control (the
  relay, or a C64 Ultimate's REST and telnet menu) and says whether the
  TeensyROM is on USB by its serial string. It switches nothing and opens
  nothing on the TeensyROM, so it answers for a TR+ an extension host
  holds, whose port does not open.
- `treadmill power --station <id> cycle` runs one power cycle and times
  it: how long the board took to leave USB after the cut, and to be back on
  USB and at the menu after power came back. It opens nothing on the
  TeensyROM before the cut, since what it is for is a board that does not
  answer, such as a TR+ an extension host holds, whose port may not even
  open: it watches the board leave USB and come back by its serial string,
  then opens the station, waits for the menu and puts back what the cycle
  undid, as the rung does. A TR+ comes back in MinimalBoot, which drops
  off USB for about 0.2 s as it starts the main image; an open that meets
  that is tried again once the board is back. It fails, as the rung does,
  when the board stays on USB through the cut; a board that was not on USB
  before the cut is proved by coming back. It cuts the machine's mains, so
  it needs the go-ahead for the station.
- `treadmill run --power-check` runs the same cycle before the first test
  and ends the run if it fails. It costs a boot and proves the recovery
  path before an unattended run.
- `treadmill power --station <id> off --latch` powers the station down on
  purpose, for overnight or longer: the relay latches the channel off
  (`OFF <ch> LATCH`, relay fw 1.1.0 or later), with no port held, no time
  limit, and no DTR-drop restore. `treadmill power --station <id> on` ends
  it, as does a relay reset or the relay losing USB power. So does the next
  run on the station: starting one is the decision to power it up, so the
  open turns the channel on, logs that it did, and waits for the TeensyROM
  to boot. `power status` only reports the latch and switches nothing. A
  plain `off` is refused: the relay's ordinary `OFF` ends as soon as
  treadmill closes its port. Both switch the machine's mains, so they need
  the go-ahead for the station.

`manual` asks whoever is at the bench, and only in an attended run
(`--attended`); elsewhere the station has no `power`.

### A C64 Ultimate

A C64 Ultimate (or an Ultimate 64) is controlled over the network. The rig
names it:

- `u64_url`: its REST API, `http://<address>`. Nothing finds it by name,
  so give it a fixed address (a DHCP reservation).
- `u64_password`: its Network Password, when one is set.

A station on such a rig opens with the Ultimate's REST checked
(`/v1/info`; run.json's `station.u64` has its firmware), which gives it
`u64_api`. When the station's machine is a `C64U` or a `U64`, it also gets
`ext_reset`: REST's `machine:reset` resets the cartridge port too, and a
TR+ senses it, so the recovery ladder's external reset and the
external-reset tests use it as they use the keyboard board's. An Ultimate
that doesn't answer takes both away, and the reason shows where the
keyboard board's would.

When the Ultimate's REST also answers `machine:input` (a C64 Ultimate from
firmware 1.2.0, an Ultimate 64 from 3.15), the station gets `keys_hw`,
`keys_kernal` and `nmi` with no keyboard board: keys on the C64's matrix,
held or tapped, and RESTORE (`U64Keys` in `treadmill/c64/keys.py`). A key
is one queued tap, with SHIFT in the same tap where the code needs it, so
about ten keys a second. Where a keyboard board answers too, its keys come
first. Firmware without the route leaves the three off, and run.json's
`station.u64.keys_problem` and the skips say why. The Ultimate can take C=
held at a RESTORE as its own menu button, so a test leaves C= out of one.
Updating an Ultimate's firmware puts its settings back to their defaults
and turns its network services off: turn Web Remote Control (and Telnet,
for the Power Cycle) back on at the machine, then set the TeensyROM's
settings again; the settings check at the next open names any that differ.

When the station file gives such a machine `region = "switchable"`, the
station gets `region_switch` too. The Ultimate's System Mode setting
(`U64 Specific Settings` in its configs API) is set to `PAL` or `NTSC` over
REST. The firmware reclocks the machine for the new standard at once but
does not reset the C64, and the TeensyROM measures the standard only when
its menu starts, so the switch resets the C64 (by REST, which a TR+ senses;
a plain TR resets it itself), waits for the menu and reads the standard
from the TR's banner, as it does after the keyboard board's `V`. `run
--region PAL|NTSC|both` and `compare --region` then work as on a Kawari
station, and the picture reads with the standard's own calibration and
glyph bank, so a switchable Ultimate is calibrated and harvested once in
each. The change lives in the Ultimate's memory: a power cycle brings back
the mode saved in its flash, and the run sets its `--region` again, as it
does on a Kawari; nothing here writes the Ultimate's flash. A station file
that gives the machine a fixed `region` says its owner wants it so, and the
station has no `region_switch`. An Ultimate that doesn't answer takes the
capability away with the others.

`[power] backend = "u64"` is the Ultimate's own power control:

- A power cycle is the Power Cycle in the Ultimate's own menu, chosen
  through its telnet menu (port 23). On a C64 Ultimate it has the ESP32
  that owns the power rail switch the machine off and on again; REST has
  no such call. The driver reads the highlighted item after every key and
  refuses, with the screen it saw, rather than press Enter on anything
  else. It knows the menu of Commodore's C64U firmware 1.1.0, whose tasks
  menu opens with F1, and of an Ultimate 64 Elite II's 3.14d, which uses
  F5 and "C64 Machine" instead. The Ultimate times its own off period, so
  `off_seconds` doesn't apply. On a C64 Ultimate with 1.1.0 the TR+ left
  USB 1.1 s after Power Cycle was chosen and was back on USB at 4.5 s and
  at its menu by 14 s; the Ultimate's REST was back at 11 s. A station
  opens with the telnet port checked as well as REST, so an Ultimate whose
  Telnet Service is off leaves the station without `power`, saying why.
- `power off --latch` is REST's `machine:poweroff`. A C64 Ultimate doesn't
  power up when its supply comes on, so only its power button switches it
  on again: `power on` checks that a person did, and a run on a station
  that is off fails at open, saying so.
- There is no plain `off`.

What else the suite takes from a C64 Ultimate:

- **Its settings, held at open.** A run, `exec`, `shell` or `sweep` on a
  C64 Ultimate station reads the Ultimate's settings and holds them to the
  TeensyROM repository's `docs/TeensyROM_C64U.cfg` (in the rig's firmware
  checkout), and to Turbo Control `Off` and CPU Speed `1`, since a turbo
  changes every bus timing. A SID socket the Ultimate reports as
  `Unmapped` passes. A setting that differs refuses the open (exit 4),
  naming each one, its value and the wanted one; run.json's `station.u64`
  says `settings` held, or why they weren't checked. Calibrating, reading
  the screen and switching power open without the check.
- **Its Kernal ROM.** The station's `kernal:` capability comes from the
  Ultimate's Kernal ROM setting when it opens (`kernal:stock` for its
  built-in Kernal, `kernal:JiffyDOS` for a JiffyDOS file), not from the
  station file. A test that takes the `u64_kernal` fixture switches it:
  `u64_kernal("stock")`, `u64_kernal("JiffyDOS")` or one of the Ultimate's
  ROM files, and the C64 reboots into it (REST's `machine:reboot`: a plain
  reset keeps the Kernal it had). After the test the setting the Ultimate
  had goes back. Only the Ultimate's memory changes, never its flash. On a
  C64 Ultimate with firmware 1.1.0 a switch took 3.1 s, and `$F7F5` read
  `$33` under JiffyDOS and `$84` under the built-in Kernal.
- **A crash snapshot.** When a test fails and leaves a C64 Ultimate's
  board away from its menu, or a test begins with it away, the Ultimate
  holds the C64's CPU, reads all 64 KB by its own DMA, and lets it go
  again, before the recovery ladder resets anything. A test that launched
  a program and passed leaves the menu as a matter of course and gets
  none. The test's folder gets `u64-snapshot/ram.bin` and `snapshot.json`.
  With `run --u64-trace` it also gets `trace.bin` and `trace.txt`, the bus
  cycles up to the snapshot; a power cycle stops the Ultimate's stream, so
  the run starts it again, and a snapshot leaves out a trace that has
  stopped rather than pass old cycles off as the lead-up.
- **Its bus trace.** The Ultimate's debug stream sends one entry per bus
  cycle by UDP to this host's port 11002, about 32 Mbit/s, over wired
  Ethernet only. It is unsolicited UDP, so a host firewall drops it unless
  a rule lets UDP 11002 in from the Ultimate's address (Windows on a Public
  network does); a recorder that gets nothing within 2 s says so. Its
  Debug Stream Mode must include the 6510 (`6510 Only`, as Data Streams
  sets it). `run --u64-trace` records it for the run; `sweep --probe
  u64trace` runs idread's cartridge and judges every read the CPU took of
  its ROM and IO2 page from the trace instead of the C64's own counters,
  naming the bits that came back wrong, with no DMA during a sample. A
  sample whose cartridge reads a second fall under the sweeps' stall
  share of the rate at the defaults stopped partway, and fails as a
  collapse, as idread's own does; it uses the run's trace when
  `--u64-trace` records one. On a
  C64 Ultimate a CPU read is what its FPGA sampled, so a margin found this
  way is that machine's, never the reference for another. The flags byte
  on a C64 Ultimate with firmware 1.1.0 is not laid out as the Ultimate's
  documentation says: `treadmill/observe/u64trace.py` has what a capture
  showed.

## The hardware tests

`tests/` holds one concern per file: identity and reset (`smoke/`), files to
the card and back (`transfer/`), a launched program (`launch/`, and the
function-key vector the loader sets for a JiffyDOS or JaffyDOS KERNAL), the menu's
item-type marks and navigation (`menu/`, and a seeded random walk over the
menu for `--soak N` minutes: each move checked on the screen, the board
checked every 20 moves, the seed and every move kept in `walk.txt`, and
`--walk-seed` to replay one), a debug build's timing knobs
(`debug/`), a timing knob's margin (`sweep/`), IO handlers the host
drives over USB (`handlers/`: TR BASIC's
TPUT and TGET, which needs `--attended` where the station has no real
keys to type its SYS or no keyboard board `menu` output to press the
TeensyROM menu button, and an ASID stream the C64's reads are logged
against, which needs `pip install -e .[midi]`), and what the suite relies
on the keyboard board or an Ultimate's REST for (`keyboard/`: real keys,
holds and RESTORE, an external reset, the region switch), and cartridge
images the C64 checks bank for bank (`cartridges/`: EasyFlash images of
2 MB and 4 MB under MinimalBoot, and a C128 cartridge in 128 mode, GO64
after it, and a layout the firmware refuses), and a TR+'s extension host
installed and removed again (`extension/`: the stock host the run's own
TR+ build writes beside its hex, so it skips under `--fw none`; a test that
restarts the board itself is marked `reboots`, which excuses the boot
banner from the invariants). A test names what it needs
(`@pytest.mark.needs("keys_kernal")`, `needs_fw("Dbg_SerTimChg")`) and skips with the reason when the station or the
build lacks it; `--caps-mask dma,keys_kernal` takes capabilities away to prove
the plain-TR tier on a richer station, and `--fw-defines` names the defines a
build flashed by other means carries. Screen goldens live in `tests/golden/`
(`--golden-dir` for another set); the SD fixtures a test needs are put under
`/treadmill` on the card by the run itself. Files the suite cannot carry,
such as a JiffyDOS KERNAL, are private assets: the bench host declares each
in `data/sdcard/private/manifest.json` with its name, sha256 and path
(`treadmill/fixtures/assets.py` has the format), a test names them with
`needs_asset("jiffydos601.bin")`, and it skips while one is undeclared,
missing or not the file the manifest pins. These ten folders are the
areas; a new one gets a line here when its first test lands.

A station runs in whatever video standard its machine is in, and
`run.json` records it (`station.standard`, from the TR's banner). On a
station with `region_switch`, `--region PAL` or `NTSC` switches it first,
and `--region both` is two runs, PAL then NTSC, each with its own folder
(`<timestamp>-pal`, `<timestamp>-ntsc`), the second whatever the first
did; the exit code is the worse of the two, and under `--json` each run's
record is in `runs`. A station that cannot switch stops with exit 2 unless
it is already in that standard.

### Which tests run where

The whole suite runs on every station before a firmware release, and on a
firmware PR that touches a pinned path: about 5 minutes a station, 12 with
the ASID test, and the skips cover what a station lacks. Reset, launch,
menu, sweep and handler tests matter on each machine class (C64 and C128,
PAL and NTSC), since detection and timing differ between them; the transfer
tests and the debug listing need one station per TR kind. There is no
plain-TR station yet, so the plain-TR tier is proven with `--caps-mask`;
on a TR+ station with a keyboard board, `--caps-mask
dma,screen_dma,reset_sense` leaves the keys, pressed through the keyboard
board as on a plain TR.

### Adding a test or a script

Decide first where the check belongs:

- A string, a cut, a layout or a parser: the firmware's own host tests
  (`Source/Teensy/tests/`). The bench would only repeat them.
- A question for the bench, or a PR to try once: a script in `scripts/`.
- A check only hardware can make (bus timing, DMA, video, one machine's
  variance, a known issue coming back), needed again on each firmware change
  or on more than one machine: a test in `tests/`.
- TReadmill's own logic: `selftest/`.

**A test** is a function in a file under `tests/` that takes the fixtures it
needs: `at_menu` (the board, at the menu before and after; the invariants
after it: no crash report, no boot banner, no unknown command), `link` (the
remote protocol), `screen` (the screen through the channel policy: video
unless `exact=True` and DMA is allowed; every read is cross-checked against
DMA where both exist), `screen_now` (for a test that switches the video
standard: a function that returns a screen channel for the standard the
board runs now), `menu` (the main menu driver), `keys` (DMA on a TR+, else
the matrix), `hw_keys` (real keys on the matrix, with holds and RESTORE: the
keyboard board, else a C64 Ultimate's REST), `kbd` (the keyboard board
itself), `dbg` (the
debug letters, gated on the build's defines), `programs("hello")` (an
assembled C64 program, or a raw payload a test writes in by DMA), `sd_card`
and `sd_fixtures` (the generated type set, on the card), `goldens` (`goldens.check(read, "menu/root")`), `artifacts` (the
test's folder), `warn("...")` (a line in the test's warnings in `run.json` and
`report.html`, for what to look at without failing). Mark what it needs; declare its length with
`@pytest.mark.duration(minutes)` so `--estimate` can add it up. The module
docstring names what the test guards (a PR, a commit or a Known-Issues
section) and the machines where that matters. The fake board runs the whole
tree offline (`selftest/test_hw_tests_offline.py`), so a new test passes or
skips there before it meets a board, and stays quick there: one that is slow
on the fake (`pytest --durations`) gets a shorter fake path or skips with
`fake_requested()`, as the ASID and TR BASIC tests do, so the self-tests stay
near ten minutes. A parametrized case that only repeats another case's path
with another value (a sweep of the next knob) is marked `alike`, and the
offline runs leave it out; the bench runs every case. What the fake cannot
show (timing, a real card, the picture) is the bench's to confirm, and a
test has run on a bench before it is committed.

**A script** is `scripts/YYYY-MM-DD-<topic>.py`: the day it first ran on a
bench, a kebab-case topic, no subfolders. The first paragraph of its
docstring carries the same date, and the docstring gives the `treadmill
exec` line, the firmware it needs (a ref, PR or commit, and defines), what
the station needs (a TR+, keys, a card, video) and what `result` holds. It
refuses early, with the reason, when the station or the build lacks
something (`dbg.available`, `keys is None`, `station.has`); it puts back
what it changed (knobs in a `finally`, files it posted, settings, the board
at the menu), or its docstring names what stays; it sets `result` and
writes only under `artifacts`. `selftest/test_scripts.py` checks the name,
the date, that the script compiles and that its `treadmill` imports
resolve; scripts are not run against the fake.

**A script becomes a test** when only hardware shows the failure, it has
caught one on some firmware or measures a margin a change could eat, it
needs to run again on each firmware change or on several machines, and its
verdict is a number or an exact compare (one that needs eyes or ears stays a
script, or becomes an attended test). A BACKLOG item proposes it. The test
uses fixtures and the public library API only. On the bench it passes on the
firmware that fixed the issue and fails on a build with the defect, where one
exists, on one station per machine class its docstring claims. The commit
names the stations by model and registry id and the firmware that passed and
failed. The script stays as the record.

**Upkeep.** When a library change breaks a script's import, the same commit
fixes the script if its question is still open, or deletes it if it was
promoted or answered. Goldens are refreshed from a bench read, never by
hand. A flaky test is not retried or quietly skipped: a machine's variance
becomes a rate with a threshold, a harness fault a BACKLOG item. No port
name, host, IP address, chip id or pet name goes into a committed file
(`selftest/test_scripts.py` checks for ports and addresses).

## Special builds

`--fw` names the firmware under test: `ref=<git ref>` builds it in a
disposable worktree of the configured checkout (cached by commit, target,
defines and tag), `path=<checkout>` builds a tree as it is, `hex=<file>` uses
a prebuilt image, and `none` (the default) tests whatever the board carries.
`--define NAME` (repeatable) compiles a debug define in; the build is tagged
with the define's mark (`Dbg_SerTimChg` gives `v0.9-tim`) so the banner and
every version reply say what the build is, and `--tag` names it otherwise.
MinimalBoot's own header gets a define too where it has a line for it
(`Dbg_SerTimChg`, `Dbg_SerLog`, `Dbg_SerMem`), so the minimal image takes the
same letters. A checkout with uncommitted changes needs `--allow-dirty` and its build carries
the `*` the firmware's builder puts on a dirty tree. The flash is skipped
when the board already runs that exact build; `--no-flash` builds without
flashing. Any build with defines, a tag or a dirty tree is a variant and is
recorded as one.

## Sweeps

[docs/knobs.md](docs/knobs.md) has every knob: what it times, its defaults
and limits, what breaks each way, and the probe and test that find it. A
margin run on a station is all of `tests/sweep/` on a debug build:

```
treadmill run --station <id> --fw ref=main --define Dbg_SerTimChg --define Dbg_SerDMA --tests tests/sweep
```

about 90 minutes a TR+ station; a plain TR skips the DMA and Kernal Replace
tests. `-- --margin-fine 2` bisects every edge to 2 ns instead of 5, with
three samples a point on every knob, for a build whose waits land within a
few ns.

An acceptance soak runs each probe for `--soak N` minutes at the values the
flashed build ships with, and fails on a single wrong count or hang:

```
treadmill run --station <id> --fw ref=<branch> --tests tests/soak --soak 10
```

idread, the REU loop with and without sprites, the REU's registers read
back with and without the host's DMA jobs beside them (regread,
regread-jobs), the page the VIC refreshes beside REU transfers (refresh),
the menu's own IO1 (regread-menu), the whole REU filled and
read back (reustream, reustream-sd), vicrom, vicrom-high and
idread under MinimalBoot, each where the station can run it. The C64's
round and pass counters are 16-bit (the REU client's wrap about every
460 s), so a soak reads them every 10 s and adds the differences, back to
back with no gap between readings (`treadmill/soaks.py`); a hang counts, the
probe is relaunched, and the soak goes on. A probe whose program never
comes up (no ready flag, no counter moving) is launched once more, at a
soak's or a sweep's start and at a soak's relaunch, and `run.json`'s
recoveries say so (`setup-retry idread`); a second launch that does not come
up fails the test. `soak.json` in each test's folder keeps every interval.
regread-jobs runs three times as long: a late interrupt leaves an REU
register read unanswered a few times in 10 million, and only in some builds'
code layouts. The register soaks keep the wrong values they read.
No knob moves, so the build needs no debug define.

`reustream` launches the firmware's `tools/bench/reustream.a`, which fills
the REU in 256-byte transfers, reads it back 8K at a time and checks the
status register after each one, so it also finds a `$DF00` read the TR+ did
not answer in time, which the REU loop does not. Nothing is sent to the
board during a run. `reustream-sd` does it to 16M kept on the SD card, by the
TR+ REU Size setting, which it puts back, and a `/reu.reu` it removes. It
skips on firmware without that setting, on a card that has the file already,
and when the REU image setting names another file on the card, which the
firmware would use.

On a build with `Dbg_SerIsrWait` every soak of the main image also has
`isrwait` beside it, which times how long the end of each PHI2 interrupt
waits (the firmware's Constraints.md, "A write to RAM2 just before a flash
read can hold the ISR open"):

```
treadmill run --station <id> --fw ref=<branch> --define Dbg_SerIsrWait --tests tests/soak --soak 2
```

A wait over 1,000 nS fails the soak and names the code it interrupted, from
the build's own symbols; shorter ones over 78 nS are kept in `soak.json`. The
define moves code about, so this finds where a build is at risk and does not
clear one built without it.

`treadmill sweep p --station <id> --fw ref=main --define Dbg_SerTimChg --both`
finds a bus timing knob's margin each way: the knob (`p`, `tp` or
`nS_PLAprop`; any of the firmware's `t` knobs) is probed once at its default,
then walks down to its lower limit and up to its upper one in `--step` steps
until a probe fails, and each edge is bisected down to `--fine`. Without
`--both` it walks one way, toward `--to` (default: the upper limit). `--scan
LO:HI` probes every step of a range instead, with no bisection, and `--values
A,B,...` only the values given, in their order, as a scan whose range they
span (it must take in the default). Any of those values, and `--from`, can
be counted from the knob's default on the board instead: `d`, `d-120`,
`d+52`, read from the board's `td` once the sweep has it open, so a range
written that way still fits after a release moves the default. `--region
PAL|NTSC` puts the machine in that standard before the sweep starts, as
`run --region` does, on a station that can switch (a Kawari through the
keyboard board, a C64 Ultimate over REST); a station that cannot is refused
(exit 2). `--passes N`
repeats the search or the scan, alternating which edge or which end goes
first; a value counts as clean only if it was clean in every pass, and an
edge that moves between passes is marked drifting. The defaults are restored
whatever happened, and the result is each edge (how far it is clean, where
it fails, which probe failed there) and every point of every pass, as text
or `--json` and as `margins.json` in the run's folder. Every walk ends with
one more point at the default, the defaults back, failed or not (a REU loop
once kept every round bad from one value on, BACKLOG 49): if that
fails, the TeensyROM's own state was left bad (an IO1 read past its edge once
garbled the menu until the Teensy restarted), so the Teensy is restarted
through the USB reboot, when the run knows the board's hex, and the default
checked again (`after_walk` in the record). The menu probe, whose failures
can leave that state, has the default checked the same way before each point
that follows a failed one, so no value is judged on a board a failure left
wrong (`default_checks`). The probes that count on the C64 (idread,
the REU loop, cpuwatch, the regread probes, vicrom, krread) take their rate
at the defaults as they start, and a sample that made under 60% of it
stopped or slowed partway: it fails as a collapse, and the probe relaunches
before the next point. Judged on what it had counted, a C64 that hung
partway through a sample passed it, and the next value took the hang. A REU
loop that counts every round bad, or rounds at over one and a half times its
rate, is taken as broken rather than failing: relaunched at the defaults,
the point is sampled again, and the second sample stands. A margin test also
fails when any pass fails at the default.

`treadmill/knobs.py` is the knob table: each knob's letter, digits, unit,
the bus path it times, the images and boards that take it (`tx` and `tn`,
the Kernal Replace pair, on a TR+ build only), its defaults per standard,
and the limits a sweep keeps to, which follow the other knobs: `nS_PLAprop`
goes no lower than `nS_RWnReady` (both waits count from the cycle's start, so
below it the knob changes nothing), and `nS_DMASetup` moves with
`nS_DMADataHold` and `nS_DMADataSetup` the other way, so the release and the
latch, as the board's defaults put them, stay where they are (`--free` moves
it alone). `--set KNOB=VALUE` holds another knob at a value of its own for
the whole sweep, and the limits follow it: `nS_PLAprop`'s lower edge lies
below the default `nS_RWnReady`, so it is swept with `nS_RWnReady` held low:
`--set nS_RWnReady=0`, or a few ns above a machine's own lowest clean
`nS_RWnReady` where the address read fails first (the margin test's rule,
`docs/knobs.md`).
Such a record carries `set`, is compared only with records that set the
same, and gives no floor. `--set-rule G2` says G2's rule chose the hold
(`nS_PLAprop` swept with only `nS_RWnReady` set; the survey gives it, and
the margin test records the same), and the record keeps it as `set_rule`, so
`margins svg` counts the walk as `nS_PLAprop`'s own. A spec past the limits is refused.
`KSenseMode` is a mode, set with `tx`, not swept, and `td` leaves it where
it was.

The TeensyROM cannot see its own read errors, so the probes are the C64's,
in `treadmill/probes/`: `idread` launches an EasyFlash cartridge that reads
its own ROM and the EasyFlash IO2 page in a loop and counts wrong answers
per path, read back by DMA over `--dwell` seconds per sample (a TR+; a
launched PRG would run under the None IO handler, with nothing answering at
IO1). Its writes are checked through what they leave: every pass it writes
the IO2 page a new pattern and the bank register `$DE00` the other of two
banks, whose ROM pages differ, so a write dropped or latched wrong shows as
wrong IO2 reads or a pass of wrong ROM reads; `menu` resets, lets the menu boot and compares it with its golden
(any TR, by video), and `menu-dma` does the same with the menu's screen memory read by DMA once a C128's
hold-off after the reset has passed (a TR+; for a station whose video read does not settle under the knob).
`--probe` repeats for several probes at each point: the
point fails if any fails, and the record keeps each one's counts. While a
knob that times DMA (or `nS_MaxAdj`, which moves every cycle's start) is off
its default, a probe reads its counters by DMA only with the defaults back
in place; and while a DMA knob is off, nothing resets the C64 (a C128 can
hang on DMA right after a reset), so the `menu` probe is refused for those
knobs. `--repeat N` takes several samples a point, so an intermittent edge is
a rate, not a coin toss.

The DMA knobs have probes of their own, all needing a TR+ and DMA:
`zpattern` runs the firmware's `z###` pattern test (`--z-pages`, a build with
`Dbg_SerDMA`): host DMA writes and reads at $C000, five patterns, every bit
swinging both ways. `reuloop` launches `reuclient.a`, which stashes a page to
the REU and fetches it back in a loop, counting bad rounds: the C64's own
transfers. It needs Special IO at the REU, so the sweep sets it through the
Settings page by keys and puts it back after (`treadmill/c64/settings.py`).
`reuloop-sprites` turns all eight sprites on as well, so the DMA has to wait
for BA (`nS_DMABAWait`'s edges). `reuloop-ff00` starts every transfer the
REU's other way, by a write to $FF00 once the command is armed, and reads that
byte back: it is a write to the C64's RAM in the cycle before `/DMA`, the one
an assert that comes too soon (`nS_DMAAssert`'s lower edge) can spoil. `cpuwatch` launches `cpuwatch.a`, which
writes and checks a page of its own while `z###` starts and stops DMA beside
it: a `/DMA` asserted late (`nS_DMAAssert`) spoils the CPU's own write.
`noise` runs beside the first of the others and counts the pixels inside the
text area that change by more than 48 levels between frames: a DMA drive in
the VIC's half of the cycle shows on screen 30-50 ns before any count goes
wrong. A point fails when the worst frame pair is three times the baseline,
and at least 100 pixels above it; the baseline is one sample of the other
probe at the defaults, before the first point and again after the last. A
capture with no contrast in it is refused, and a sample with no frame pairs
fails, since a picture that shows nothing changes nothing.
`dblsample` also runs beside another probe, on a build with `DbgDoubleSample`
(`--define DbgDoubleSample`, with `Dbg_SerTimChg`). That firmware reads the bus
a second time later in each half cycle and counts the cycles whose first read
differed: the address and R/W read at `nS_RWnReady`, the selects read at
`nS_PLAprop`, and the VIC half's address and /ROMH read at `nS_VICStart`. The
probe clears the counts with `tq` as a sample begins and reads them as it ends,
so it judges a knob's lower edge under whatever the other probe runs, with the
lines that changed in the record. The knob swept picks the counts that fail a
point; the others are recorded, and the record names the ones that judged.
`nS_RWnReady` is judged on the selects as well as the address: the select read
follows the address read by a fixed stretch of code, so a low `nS_RWnReady`
reads a late select too early with the address already settled. The address is
read again right after the
selects, so `nS_PLAprop` stays at its default while `nS_RWnReady` is swept, and
the VIC half counts only under an Ultimax cartridge (`vicrom`, a game). With
the define on, a handler's data is driven a little later than without it, so
an edge that sets a value is confirmed on a build without the define.
`launch` is the load for it when the software that matters is a cartridge or
program of its own (`--game`, with `--game-keys` and `--game-settle` as the
game probe takes them): it launches the file and judges nothing, so a sweep
gives it with a probe that judges. A value past an edge can crash the
program unseen, so every point starts from a fresh launch at the defaults,
before the count begins.
`viccol` judges what the VIC latched from the cartridge with no picture at
all. Its eight sprites sit in pairs over blank characters, the two of a pair
with complementary data, so a frame fetched right sets no bit in the VIC's
collision registers; the C64 counts the frames that do, and the probe reads
the count by DMA. Its ROM is laid out so that a fetch from a wrong address,
or one latched before the cartridge drove it, brings pixels where a partner
or the background has them (`treadmill/programs/viccol.a` says how). Plain
`viccol` has only its charset in ROMH, as vicrom has, and judges the glyphs
the VIC fetches in the TeensyROM's VIC cycles. `viccol-high` keeps its screen
matrix and its sprites in ROMH too, read while Phi2 is high, and holds
`nS_VICDHold` at 280 as vicrom-high does. The cartridge first checks that the
registers answer on the machine, and the probe refuses one where they do not.
`--grid LO:HI` with `--scan LO:HI` maps `nS_DMASetup` (the rows) by
`nS_DMADataHold` (the columns) with the latch held, rows running up and down
in turn, as a map rather than edges (backlog 23).
`tests/sweep/test_dma_margins.py` sweeps the five DMA knobs both ways with
`zpattern`, the REU loop (with sprites for `nS_DMABAWait`; `cpuwatch` in its
place for `nS_DMAAssert`, since the C64 runs one program at a time) and
`noise` where the station has video, Special IO set to the REU for the test
and put back; a C128 gets three passes. `nS_DMAAssert`'s wait is live only
where the code latches the cycle's start just before it, in `DirectREU` and
Kernal Replace's `KDS_Begin`, so its lower edge is swept there as well, down
to 0: with the REU loop, and on a C128 with krread under the DMA sense.
`nS_DMASetup`, and `nS_DMARWDelay` where the firmware has it, are swept again
with `refresh`, which watches the page the VIC refreshes: R/W low too early
in the cycle corrupts it while everything the DMA writes reads back right.

Two probes time paths the CPU does not use. `vicrom` launches an 8K Ultimax
cartridge, which the TeensyROM serves with its VIC cycles on, whose charset
the VIC fetches from ROMH: every glyph comes through `nS_VICStart` and
`nS_VICDHold`. It needs video, not DMA: a reference picture of the text area
(half a cell in from the border, which steps once a frame to show the C64
is alive) is taken at the defaults and refused if it has no contrast. A
second of frames there picks the pixels that hold still (a glyph edge the
capture's jitter moves is left out), and a dwell of frames gives the
baseline: the 95th-percentile count of steady pixels off the reference, and
its spread above the median. A point fails when its own 95th-percentile
count passes the baseline by four times that spread, and by at least a
quarter of a cell's pixels, so one wrong cell can fail it; each sample's
count and worst frame go in the record. The worst frame against three times
the baseline, the rule until 2026-11-27, failed a point only with a quarter
to a half of the text area wrong.
`vicrom-cpu` also has the C64 read two pages of ROMH from a loop in RAM and
count the wrong answers (by DMA, on a TR+), so a VIC-cycle drive held into
the CPU's half shows as wrong reads before it hangs the C64. `vicrom-high`
is `vicrom-cpu` with the screen matrix and eight sprites in ROMH as well; the
VIC reads those while Phi2 is high, in cycles the TeensyROM serves as it does
the CPU's, so its picture also shows `nS_RWnReady` and `nS_PLAprop`. Its
sprites cover a few percent of the text area, so the box they sit in is
counted and judged on its own as well, with its own baseline. At
the default `nS_VICDHold` a TR+ running it stops answering USB (BACKLOG 59),
so a sweep holds `nS_VICDHold` at 280 from its launch to its teardown (the
record's `set` says so) and will not sweep that knob with it. `game`
judges a real game by its picture against itself: every sample relaunches
it at the defaults, takes half of `--game-crops` crops half a second apart
as its reference, and only then sets the value and takes `--game-crops`
(10) 0.8 s apart, so both fit inside the 15 s Jupiter Lander's page lasts;
only crops that show the page count, and a sample with fewer than half on
it is taken again. The pixels that move between the reference's own crops
are masked;
a sample is wrong when more than max(100, 4 x the reference's own noise)
still pixels changed against it, in its crops' median and in at least half
its crops on their own. Its default game is the TeensyROM's own
Jupiter Lander, judged on the ship of its blue instructions page and
waiting for that page; `--game` names another (a file here, `sd:/...`,
`usb:/...` or `teensy:/...` on the board), judged over the text area
`--game-settle` seconds after its launch, and `--game-keys` has the
keyboard board start play for a game whose sprites appear only then. Its
trust rests on a known-bad value: on the TeensyROM release values a C64 in
NTSC garbles the ship at `nS_RWnReady` 63, which the judge scores 1,563
while every value a person called clean scores 0
(`selftest/fixtures/lander`). It sees only the picture, so a C64 that
hangs on a picture still right passes. `--past-cap` has it walk
`nS_VICDHold` above its cap (its default, kept for a fault that silences a
TR+, BACKLOG 39 and 59) on a station with the mains relay: the probe asks
for the knob listing after every crop, a board that stops answering fails
the point, and the station's ladder brings it back through the relay.
`krread` times Kernal Replace's HIRAM sense (`Cyc_KernProp` for Skoe,
`nS_KSenseSample` for the DMA method): its KERNAL is the machine's own, read
by DMA, with its longest filler run inverted, chosen as the Kernal Replace
file with the menu's `K` and put back after, and `krread.a` toggles HIRAM and
counts the reads that came back wrong each way, in hex on the top row, which
the probe reads by video: host DMA into a program running under Kernal
Replace corrupts it and makes the DMA sense keep a stale verdict (BACKLOG
40), so nothing touches the C64's memory while krread runs. `tests/sweep/test_vic_margins.py`
and `tests/sweep/test_kernal_margins.py` sweep them both ways; the latter sets
Special IO and `KSenseMode` and puts them back, and skips `Cyc_KernProp` on a
C128, whose transceiver hides the address the Skoe sense drives.

MinimalBoot, the small image the main one hands an EasyFlash cartridge with
a chip in bank 64 or above, times its cycles with its own copies of
`nS_MaxAdj`, `nS_RWnReady`, `nS_PLAprop`, `nS_DataSetup`, `nS_DataHold` and
`nS_VICStart`. `--image minimal` sweeps them: idread built with `SHOW` and an
erased bank-64 chip added, the board's USB followed as it restarts in
MinimalBoot (`Board.reconnect_after_drop`), and its counters read off the top
row by video, since MinimalBoot refuses DMA; the knobs' defaults are read
after the hand-off, and the standard comes from the main image's banner,
since MinimalBoot's `td` names none. `--usb-load` keeps the board's USB busy
while idread counts, version requests as fast as the board answers, so
interrupts arrive late: `nS_MaxAdj`'s upper edge shows only then.
`tests/sweep/test_minimalboot_margins.py` sweeps the five CPU-cycle knobs
under MinimalBoot on any TR with video, and `tests/sweep/test_cpu_margins.py`
under the main image: in both, `nS_MaxAdj` twice, without load and under it,
and every other knob's default once more under load. A sweep under load is
recorded (its probe is `idread-usbload`, so its shrink check compares like
with like) but not held to the station's floor, and `margins suggest` leaves
it out: a station's floors are for its knobs without load.

`nS_PLAprop` has an edge each way. Raised, the data leaves too late, and IO
reads fail before ROM reads, since the board drives them only after a call
into the IO handler; lowered, the select lines are sampled before the
slowest has asserted. `tests/sweep/test_cpu_margins.py` sweeps it and the
other CPU-cycle knobs (`nS_RWnReady`, `nS_DataSetup`, `nS_DataHold`,
`nS_MaxAdj`) both ways as a regression guard: the default must be clean, an
edge short of the station's floor fails the test, and where a floor is set
the `menu` probe runs at it too. On the fake board the sweeps count for a
tenth of a second a sample, once a point (the `pace` fixture), since its
edges hold still.

idread's IO2 page is the EasyFlash handler's, about the shortest read the
firmware has, and a handler that runs more code first fails at a lower
`nS_PLAprop`: on the 250407 C64 in NTSC the REU's registers failed from 209,
where idread was clean to 230. So on a TR+ the test sweeps `nS_PLAprop` on
three slower reads as well (`treadmill/probes/regread.py`). `regread` runs
`reureadback.a` built with `HAMMER`, Special IO at the REU (set and put
back): the C64 sets $DF02-$DF08 once and reads them back every 9 cycles,
counting the reads that are not the value written, with a CIA2 NMI storing
to $D418 every 200 cycles. An attempt ends at its first wrong read, so a
register is read on every clean pass and on every attempt that went wrong at
it or after it, and each point's `measures` keep each register's reads, late
and twice counts, wrong values and the launch's first read-backs (BACKLOG
97). Its setup refuses only where most reads are wrong twice, open bus with
no REU there, so a default the REU answers late starts, and
`--from N --to d` walks up to the edge below it. `regread-jobs`
runs the host's WriteC64Spans jobs beside it, 1 KB at $6000 a job, each
33-byte slice started on that store, and checks the last job landed: the
load under which the REU's registers read wrong at the
defaults (BACKLOG 21). `regread-menu` reads the menu's own IO1 handler:
with the menu waiting for a key it writes `menuread.a` at $C000 by DMA and
points $0314 at it, so the C64 runs it in the menu's place, reading the
presence registers and the version string (the serial-string path the
menu's banner comes over) against a copy of its first pass. Its one write,
the string's select, could land in a register kept in EEPROM if its
address were read early, so it sweeps `nS_PLAprop` alone. All three take
`--probe` in `treadmill sweep` and run in the soaks.

`swiftread` runs the same loop on SwiftLink's command and control
registers, $DE02 and $DE03, which its handler answers with the values last
written, Special IO at Swift-Turbo/Modem (set and put back). A build with
the Multi IO Special IO draws another TeensyROM page: Special IO is On or
Off, and each service has a row of its own whose key steps it to the next
setting that fits beside the rest. There `treadmill sweep --multi-io
ROW=SETTING,...` (`TDrive=KERNAL,SwiftLink=On,REU=On`) puts exactly that
set in place of the REU or SwiftLink Special IO for the sweep and every
field back after (`Settings.multi_io`); the margin record keeps the set as
`multi_io`, a shrink is judged against records of the same set only, and
`margins suggest` takes no floor from it.

A station's floors are in its `[margins]` table, per edge, as knob values:
`nS_PLAprop = { up = 200, down = 140 }` means the up edge must be clean at
least to 200 and the down edge at least to 140. A side clean all the way to
a walk limit short of its floor found no edge and is held to none, as
`nS_VICDHold`'s walk to its cap against an up floor from the walk past it.
`treadmill margins table`
(or `csv`) lists the records under `--reports`, a line each, and `treadmill
margins suggest --station <id>` prints the floors the station's last
`--last` records of each knob support, one coarse step inside the worst edge
each way and never past the default, to copy into its file. `--commit <sha>`
keeps only the records of the firmware built from that commit (any
`margins` view takes it): give `suggest` the commit that ships, so a
station's floors never mix a base build's records with a release's.
Each record also carries its run's port setup ("direct", or the extender
and its slot), since an extender moved one machine's edges by tens of
nanoseconds. `--port-setup TEXT` on `run`, `sweep`, `exec`, `shell`,
`compare` or `survey` gives it for that run and the runs it starts, in
run.json, each margin record, `compare.json` and `survey.json`; without it
the station file's `port_setup` stands. `port_setup_from` says which (`run`
or `station file`, null when neither gives one; older records lack it), the
preflights and `--estimate` show it, and the station file is never changed.
In `margins`,
`--port-setup` keeps one setup's records (case aside, the words must match),
and `suggest` says so when a station's records mix setups. A test compares
each edge with the newest earlier record of the same station, knob, edge and
probes on another build: a shrink of more than twice `--fine` (10 ns at
least) is a warning, not a failure, since machines drift. A walk that stops
partway, because a probe could not get its program back (the menu still
booting after its reset, the board gone from USB), keeps the points it
walked: the record's `stopped` says why, the side it was on is marked
`open` (the `open` column of `margins csv`; no end on the map, only how far
it got), and the margin test and `treadmill sweep` fail after writing it. A
side that walked to its limit and stayed clean found no edge: its record
says `limit` with the value and gives no `margin` (the `limit` column), since
how far its window goes is not known. A side whose limit is the default
(`nS_VICDHold` up, while its cap is its default) is recorded that way too,
and gives `suggest` no floor.

`treadmill margins map` draws every record as `<reports>/margin-map.html`. It
opens with an overview per machine: the latest record of each knob, image and
probes as its clean window around the default, every default on one line, each
end red where a failure was found (the last clean value, then the first failing
one) or green where the sweep stopped clean at its limit. Under it the same
windows on a time line from the Phi2 rise the interrupt fires on, a section per
firmware routine with the knobs it waits on, each from the point its knob counts
from (the rise, the fall, the re-latch, the interrupt), so a routine's knobs
show against each other in time. Then, in a collapsed section, a
chart per knob, a row per record labelled by machine model, registry id,
standard, board, probes and build, the clean window as a bar, the first
failing values as red ticks, the default across the bar, `--mark
nS_DMASetup=414` for a value under review, and under each row a cell for
every value probed, per pass and probe; a grid is a heatmap. `--mermaid`
prints the same windows as a Mermaid gantt block per knob, for a PR.
`treadmill margins svg --out <folder>` writes each knob's chart as a static
SVG file of its own (`margin-<knob>.svg`), for a public doc, and the key to
them (`margin-key.svg`). It draws the same in a browser or on GitHub and has
no tooltips. A row is a machine, drawn from the tightest end any of its
probes found on each side, each probe's from its newest record that walked
that side away from the default: a red end at a failure (the last clean
value, then the first failing one after the x), "fails at" where no value
on the side ran clean, a green end where it ran clean to the knob's floor
(0), the sweep's cap or the walk's stop, a hollow end with "tested to" and a
paler bar where the walk stopped before it found the side, and a hollow end
on a side not walked. A last row draws the window the machines on the main
image with no other knob set share: a side only where every one of them
walked it, "fails at" where one failed there. A held walk counts as the
swept knob's own when G2's rule chose the hold (`set_rule` in the record)
or when `--hold nS_RWnReady=105` names the knob and value (the release
candidate's holds, made before the rule was recorded): it joins its
machine's row and the last row, which then names the knob held, and on the
walk down its end stands over an unheld walk's, whose end there is the held
knob's. Rows are labeled by the station file's `public_name` (as "#24 C64C")
and the standard, else by machine model and standard, never by a station id,
adding the board, the knobs set, the build or the image where two rows would
otherwise read the same (`--build 88f5c805=main` names a build by its
commit's first digits, `--build cand=release` by its banner tag, and several
given one name are one build).
`--release nS_PLAprop=178` draws the release value as a solid line,
`--band "nS_RWnReady=135:147=old 135: the wait landed 135-147"` shades a
span behind the rows, `--note KNOB=WORDS` puts a line under the title, and
`--mark` draws a value under review as a dashed line. Point `--reports` (and
`--commit` or `--tag`, a record of either) at the records the chart is for;
a later export writes over the files.
`treadmill margins import <run>...` turns runs of
`scripts/2026-11-12-dmasetup-sweep.py` into records beside each run, the
screen noise judged as the `noise` probe judges it, so PR #99's sweeps are
on the map with the rest.

`treadmill compare --station <id> --base <ref> --tip <ref> [--region both]`
measures two builds on one station, unattended: for each standard, the full
margin set (`tests/sweep`) on the base, then the sweeps only the newer probes
reach (vicrom-high on `nS_RWnReady` and `nS_PLAprop`, idread on `nS_PLAprop`
with `nS_RWnReady` held at `--rwnready-hold`, vicrom-cpu on `nS_VICDHold`),
then both on the tip, each build bisected to `--fine` ns (2; `--tip-fine`
is its old name) with three samples a point, so the two compare like for
like.
Then the station's records go to `margins.csv`, and `--power-off` latches the
mains off. Each step is its own `treadmill` command, so a step that fails
leaves the others' records; a station that cannot be had, or an open Teensy
Loader, stops the steps that drive the board. The folder
(`<reports>/compare-<time>-<station>/`) holds each step's JSON and log and
`compare.json`, rewritten after every step. `--dry-run` prints the warm-up and
the steps. It flashes both builds and drives the station for hours: the
go-ahead names the station, both refs, the standards, the port setup and when
the machine was switched on.

A C64C was once marginal only after it had warmed up, so the first step waits
until the machine has been on `--warmup` minutes (30; 0 for none). The compare
has to be told when it was switched on (`--powered-since 14:20`,
`--powered-for 12`) or that it is warm (`--assume-warm`). Without that, it
switches the mains on itself where the station's relay has them off, latched
or not, and waits the whole warm-up; otherwise it refuses to start, so the
assumption is always stated. `treadmill sweep`, and `treadmill run` when it
sweeps or soaks (`tests/sweep` or `tests/soak` named, `--soak`, or the whole
tree on a build with `Dbg_SerTimChg`), take the same flags and refuse the same
way; a step a compare started takes the compare's word and waits no more.
Each run's `run.json` and every margin record carry what the warm-up rested on
(`warm_up`: `powered_since`, and `how`: stated, switched on by the relay,
assumed warm, not needed, or cold).

A cold pass measures the machine before it has warmed up: `--cold` on
`treadmill sweep`, or on a `treadmill run` that sweeps or soaks, runs at once
with no wait, needs the power-on time (`--powered-since`, `--powered-for 0`
for a machine just switched on, or a compare's word), and is refused once the
machine has been on `--warmup` minutes. Its records say `cold` (with
`cold_until`, the warm-up's end), except a sweep that started after that end,
which measured a warm machine and says `stated`: `margins suggest` and the
charts leave cold records out, the station's floors do not fail them, a shrink
is checked cold against cold only, and `margins table` and `csv` keep them in
their `warm_up` column. In a run of steps (`compare.run_steps`), a step marked
cold (`Step.cold`) runs before the warm-up's wait, which is then what is left
of the warm-up; one reached after the warm-up is over, or that refuses because
it is, is missed, and fails nothing.

Before its first step, a compare prints a preflight, and `compare.json` keeps
it: the station and its system number, the port setup and where it came
from (`--port-setup` or the station file), both builds (each
ref and the commit it names), the defines, the standards, the warm-up, what
happens to the mains at the end, and about how long the whole thing takes.

### Surveys

`treadmill survey --station <id> --fw ref=<ref> --powered-since 14:20` gives
one station's picture of what its bus timing tolerates, on one build,
unattended: every knob, measured the way `docs/knobs.md` says each is
measured. Run it on a new machine to measure it, and again later, on a new
build or the same one, to see what moved. It is a run of steps
(`compare.run_steps`), each its own `treadmill` command with its own JSON
and log in `<reports>/survey-<time>-<station>/`, in this order:

1. A station check (`treadmill screen`), whose answer says what the board
   can do now (a TR+ or a plain TR, a keyboard board that switches the
   standard). The steps are chosen from that, not from the station file;
   a step left out for a capability the station file gives (a capture
   that did not open, a relay that did not answer) fails the survey.
2. The cold pass: the steps marked cold (`jobs-r`, `ship-r`) once, while
   the machine warms up (`--no-cold` for none).
3. The warm pass from the end of the warm-up: every knob's steps, the sweeps
   on `--fw` built with `Dbg_SerTimChg` and `Dbg_SerDMA`, bisected to 2 ns
   with three samples a point. A machine that switches standards (a Kawari,
   a C64 Ultimate whose region is switchable) runs them once in PAL and once
   in NTSC (`--region` for one; a standard the C64 already runs needs no
   switch). The `run` steps pass `--include-tolerant`, so a C64 Ultimate
   runs the margin tests it would otherwise skip, and a `run` step whose
   tests were all skipped fails.
4. The acceptance soak (`tests/soak --soak 10`, with `--power-check` where
   the station has power control) on `--fw` itself, which stays on the board.
5. `margins.csv` of the station's records, then the mains latched off
   (`--leave-on` to leave them).

Ranges count from each knob's default on the board (`d-120`), so a release
that moves a default moves the survey's ranges with it. `--set six` runs the
six knobs the release measured best (`nS_RWnReady`, `nS_PLAprop`,
`nS_DataSetup`, `nS_VICStart`, `nS_VICDHold`, `nS_DMAAssert`) and the soak;
the default, `all`, adds the rest of `tests/sweep`'s cases for the other
knobs. `nS_PLAprop`'s steps hold `nS_RWnReady` two above the lowest clean
value the survey's own `nS_RWnReady` step found with the same probe (0 when
it was clean down to 0, two above its stop when its walk stopped clean
above 0; refused when that step left no record or found no
value at or below the default clean), G2's rule, which their records name
(`--set-rule G2`). `--only jobs-r,soak` runs the steps
named, without the `cold-`, `pal-` or `ntsc-` the dry run puts before them;
a held step needs the step it holds from (`--only jobs-p,jobs-r`).
`--allow-dirty` builds a `--fw path=` checkout with uncommitted changes.

A step that wedges the station (a timeout, a menu that did not come back, a
station that could not be had) gets one power cycle through the station's
own power control, where it has one, and a station check (the next step's
`--region` puts the standard back); the survey goes on if it came back,
and stops every step but the CSV, with the mains as they are, if it did not.
A step that cannot have the station right after a recovery stops it the
same way: the check opens less than a step does (no settings guard, no
switch of standard), so what stopped the step outlasts a power cycle, as a
C64 Ultimate's drifted settings do. A timed-out step is killed with every
process it started.
`survey.json` keeps the preflight, the station check, each step, each
recovery, the records the steps left and, last, the drift: each edge
compared with the station's previous survey (the same knob, probes, image,
standard and held knobs, cold with cold and warm with warm) that moved more
than max(2 x fine, 10 ns), or a scan's step (the widest gap of a `--values`
list), in or out. A side that found no edge was clean as far as its range
went, and the range moves with the default, so it counts only against a
failure inside that range ("at least"). Each says whether the build was the same
(the machine, its port setup or its warm-up changed) or another (the
firmware). Drift is a warning. The survey exits 1 when a step failed, was
refused or timed out, and 4 when a recovery failed. `--dry-run` prints the
preflight and the steps and drives nothing; a real survey flashes and drives
the station for hours (the preflight's estimate: about 6 for every knob on
a TR+, 4.5 for `--set six`, the warm pass twice on a machine that switches
standards), so it needs the go-ahead for the station.

## Manufacturing test

`treadmill mfg --station <id>` tests new TR+ boards one after another on a
station's rig. The station gives the rig and the machine; each board is
found by the serial string it enumerates with. A TR+ takes its power from
the machine, so switching the machine on is what starts a board. A
TeensyROM already on USB when the session starts is skipped for the whole
session by its chip id, even when it leaves USB and comes back: it belongs
to another machine on the bench. A board under test switched on before the
session is skipped with them, until the session is restarted with it off;
with a keyboard board named in the station, switching the test C64 off and
on is enough, since a skipped board that leaves USB with the keyboard board
was in that C64. The startup message lists only the TeensyROMs. The steps
run in order, launching the two built-in tests through the menu by keys, as
an operator does (a remote launch changes how the firmware lays out RAM2,
and with it the REU's size):

1. Power-up: the main image boots to the menu, and the board's banner shows
   the C64 in the station's video standard (`region`). The rig's
   calibration, glyph bank and SID clock are for that standard, so a C64 in
   the other one, a Kawari left switched by other work on the bench, would
   misread every video check. It is not the board's fault: the C64 is set
   to the station's standard, and the same board starts over under its
   number. No CSV row is written for the attempt; the board's `result.json`
   lists it under `restarts`. When the station's keyboard board has
   `kawari` and `reset` fitted, its `V` command does it with the C64 held
   in reset, and the board never leaves USB. It sets J1 to the other
   position from where the keyboard board reports it, so it works whatever
   the Kawari's saved model is; a `kawari_open` that disagrees is named,
   with the value to set. It gets one try a board: a C64 still in the wrong
   standard after it, or a keyboard board that does not answer (with a
   warning saying why), goes to the operator, who is asked to power off,
   set the C64 to NTSC or switch to an NTSC machine, and power on. A `V`
   setting does not outlast a power cycle: the keyboard board powers down
   with the C64, and J1 goes back to open.
2. Firmware: the version and build stamp equal the factory hex's, with no
   tag and no `*`.
3. Extension host: the Settings menu's Installed Extension page, read by
   DMA, names the host the factory hex puts in the extension slot: its
   name, ABI and services, as `MHS MPE  ABI 2  services $0020` (case and
   runs of spaces aside). A factory hex is the release firmware plus a host
   in the slot, with the release's version and build stamp, so this is the
   step that tells a factory board from one flashed with the release hex.
   It reads no host version and no bytes, so an older build of the same
   host with the same ABI and services passes. A profile whose hex fills
   no slot expects `None installed.`. The session's first lines name the
   host expected. The same page then lists the SD card's `/VMS` packages as
   the firmware finds them against that host: a row per folder with the
   file types it registers, then whatever would refuse a launch (a module
   or client file bad or missing, a service the host lacks, a code base it
   cannot take, a file type two packages claim). The SD root step sees only
   the card's top level, so this is the check that the packages load. The
   rows are held to `vms_golden` (`vms_packages.screen.txt` beside the
   profile), taken from a good board; the last-launch row (` Msg: ...`) is
   the board's own history and is left out. With no golden the board fails
   here and leaves its rows in its evidence folder, to check and copy into
   place; `--snapshot-vms` (setup step 2) writes it from one board instead.
   On a station whose file says `allow_eeprom_reset = true`, a board that
   passed these checks then has its settings reset to the firmware's
   defaults (its `e` letter), so a board used before is tested, and ships,
   as a new one; a station that does not allow it says so when the session
   starts. It comes after the checks because the session takes any
   TeensyROM that comes onto USB for its next board: another machine's,
   switched on meanwhile, fails them and keeps its settings. Nothing
   restarts: what the firmware reads when it is used, the hot keys of step
   8 among it, is at its default from then on, and what it read at boot
   (the power-up options, the menu colors, auto-launch) keeps its old value
   until the next power-on, so a used board can fail this pass and pass
   the next. The firmware writes each changed byte to flash with its
   interrupts off, so the reset is sent once the menu has drawn its listing
   again after the Settings page and is waiting for a key; a board at its
   defaults has nothing to write. A board that auto-launches a program at
   power-on never shows the menu and fails step 1, so it is not reset: its
   MENU button held for 10 s resets its settings and restarts it.
4. External Ports: first the TR+ must have the USB thumb drive mounted
   (its root lists), within 10 s: the test itself gives the drive 1.5 s,
   which a stick still coming up after power-on misses. Then the built-in
   test passes after the operator presses MENU
   and ALT. The console asks for them once video shows the test's button
   prompt (with no video, or no frame read 8 s after the launch, at once):
   a button pressed before it, or the C64's reset, makes the TR+ drop the
   test's messages (`Sout Timeout!` lines closer together than its 3 s
   wait, or with `Button detected`), and the step fails saying so, for the
   board to be tested again.
   Its `Hello from TR at:` line agrees on serial and on screen, and
   is within `time_tolerance_s` (5 s) of UTC when it arrived (a new board's
   timezone setting is UTC). UTC is this PC's clock corrected by its offset
   from `ntp_server`, measured before each board; with no answer the PC's
   clock is used as it is, with a warning. The firmware keeps only the
   whole seconds of its time fetch and prints whole seconds, so a good
   board reads 0 to 2 s behind. A clock off by whole half hours
   on a board that did not set its defaults at this power-on is reported
   as its timezone setting. A clock that fails after the screen showed the time fetch
   failing ("NTP Response timeout!" or "RTC not updated") is reported as
   that failure: with no RTC battery on the bench, such a clock counts
   from power-on. Then the C64's bottom row asks whether the Ethernet port's
   green LED and the TR LED are on, and the operator answers Y or N on the
   C64's keyboard (`led_timeout_s`, 120 s, for each). The test's keys come
   through the KERNAL's GETIN vector, which mfg points at a stub that never
   returns one as soon as the Hello line arrives: the test stays at its
   prompt and the answers wait in the keyboard buffer. A key in the moment
   before that, or the TR's MENU button, ends the test, and the step fails
   saying so; the console asks the operator to leave the C64's keyboard
   alone until the questions. The board's part, up to the button prompt,
   gets 45 s (its slowest fail path, two DHCP timeouts, ends in a fail line
   by then), counted while video reads frames that show no prompt; with
   every frame lost, `epc_timeout_s` is added. `epc_timeout_s` (180 s)
   starts when video shows the prompt. A C64 whose jiffy clock stands
   still for 1 s under the LED questions fails then. Firmware that sends
   the test's own serial lines (found in the factory hex; 0.9 sends none)
   says when MENU is awaited and why a port failed: with or without video,
   the operator is asked and `epc_timeout_s` starts at that line, the
   board's part is 45 s from the launch, and a failed port fails the board
   at once with its reason.
5. External reset: the station's keyboard board pulses the C64's /RESET
   when its reset output is fitted; otherwise, or when it does not answer
   (with a warning saying why), the operator presses the C64's reset
   button, asked on the C64's bottom row as well as on the console. The
   TR+ must log `Button detected` and bring the menu back. The
   C64 resets whether the TR+ senses it or not: its screen changing with
   no `Button detected` 2 s later fails the step then, not at
   `reset_timeout_s`.
6. Expansion Port: the built-in test passes `xpt_passes` times. A pass that
   stops at its address tests, which report on screen only, fails on the
   screen's reason as soon as its prompt shows. Firmware that ends the
   Teensy's half with its own serial line ends the wait on that line, with
   or without video, and a fail names the stage it stopped in. A C64 that stops mid-test
   fails the pass as serial shows it: the TR+'s `Sout Timeout!` (a message
   the C64 did not take), or one line 50 times in a row (a loop, such as
   `?Stat: c3` from a C64 writing a status the TR+ does not know, named in
   the reason). A TR+ in such a loop never goes quiet for a DMA command, so
   its C64 is reset and the failure marked on the menu (`reset_before_mark`
   in `result.json`). Each pass's whole screen is held to the test's
   (`tests/golden/mfg/expansion_port_pass.screen.txt`, the clock a
   wildcard): a wrong character fails the pass, naming the data bit, and a
   second DMA read and video say whether it is in the C64's screen memory
   (the C64 read the TR+'s message text wrong) or in the TR+'s first read
   only. Either way the bus dropped a bit, so it is never retried.
7. SD root: the card's root matches the master image's snapshot.
8. REU: hot key 2 launches the REU checker with a 512K REU. Its text is
   yellow and green on grey, which video cannot read reliably, so the
   verdict is its colors. Once it is up (its border green) a red cell in its
   bank map (one cell per 64 KB) fails at once; otherwise, when the map has
   held still for 2 s, it must show exactly eight green cells from the
   start and a green "THE REU IS WORKING!" line. The last frame and the map
   as read are kept (`reu.png`, `reu.colors.txt`).

The first failure halts the board. Its screen turns red and inverted, the
bottom row names the step and the reason, and the C64 is paused so nothing
redraws it. The firmware takes no memory commands while the REU checker's
REU is set up, so an REU failure is marked on the menu after a reset. A
board that misses a reply is not left at the link's "no reply": the reason
says whether the TR+ left USB, restarted, answers again, or stays on USB
with its firmware silent (and whether the C64 still shows the menu), and
one that cannot answer is not marked. A passing board gets a green summary
instead. Before the
pause the SID plays four chords, rising on a pass and falling on a fail,
then falls silent; the TR's LED flashes while the C64 is paused. Each
board adds:

- a row to the profile's `log` (`data/mfg/boards.csv`): start time, chip id,
  firmware, result, the failed step and reason, every step's result and the
  LED answers. A log started under an older column list is rewritten under
  the current one before the row goes in, its rows kept and the new
  columns blank in them;
- a folder under `reports/<run>/boards/` with its serial log, every screen
  read, on a failure the capture's last 3 s before it was found
  (`frames.png`), and `result.json`, whose `waits` holds the seconds each
  wait took (the menu's return, each pass's pattern lines, the operator's
  buttons), the measurements a timeout is set from.

The console then asks for the power-off, waits for the board to be removed,
and starts the next one. Leaving USB is not enough for that: a TR+ that
restarts by itself (a launched file going to the extension host, which hands
the machine back) drops off USB at each hand-over with its C64 still on. The
board counts as removed once it is off USB and the capture has shown one
of the rig's `no_signal` patterns since, or once it has stayed off USB for
5 s, which is all a rig with no such pattern has to go by. One that comes back
before either is taken for a TR+ that restarted by itself, the console says
so once, and the wait goes on; on a rig with no `no_signal` pattern a C64
switched off and on again has to stay off those 5 s. Ctrl+C ends the
session; `--boards N` stops after N.

Setting it up, once:

1. Copy `data/mfg/trplus.example.toml` to `data/mfg/trplus.toml` and point
   `factory_hex` at the factory hex.
2. Run `treadmill mfg --snapshot-sd <master image folder>`, which writes
   `sd_root.json` beside the profile. Then, with the test C64 off, run
   `treadmill mfg --station <id> --snapshot-vms` and power on a board that
   passed the test, with a card made from that image: it reads the
   Installed Extension page as step 3 does, lists the package rows and
   what changed from the golden, and writes `vms_packages.screen.txt`, the
   old one kept as `.bak`. It refuses a board whose firmware or host is not
   the factory hex's, and a page that lists no package or one the firmware
   refuses (`!`), and writes nothing then. Take both again for each new SD
   card image, and read the rows it lists before the next session.
3. If the test machine has a keyboard board, name it in the station's
   `[keyboard]` table ("The keyboard board" above); without one the
   operator presses reset and sets the standard.

## Scripting

`treadmill exec --station <id> script.py [-- args]` opens the station the way
a test session does (the firmware under test prepared, the rig held, the
board at the menu unless `--as-is`) and runs the script as `__main__` with
these names as globals: `session`, `station`, `board`, `link`, `screen`,
`menu`, `keys`, `hw_keys` (matrix keys with holds and RESTORE, or None),
`kbd` (the keyboard board, or None), `dbg`, `video`,
`firmware`, `artifacts` (a folder of the run to write into), `run_dir`,
`log`. A `result` the script leaves is reported (`--json` returns it), and
what the board and the keyboard board said meanwhile lands in the run's
folder like a test's. `treadmill shell --station <id>` gives the same names
at a prompt. `scripts/example.py` is a ten-line example.

`--no-link` (on `exec` and `shell`) opens the station without its
TeensyROM: the rig held, the capture, the keyboard board and a C64
Ultimate's REST open. `board`, `link`, `menu`, `dbg` and `firmware` are
None. `keys` and `hw_keys` are the keys a linked session gets minus DMA's:
the keyboard board's, else the Ultimate's `machine:input` (firmware 1.2.0
or later); `run.json` records the Ultimate as a linked run does. `screen`
reads video with the stored calibration and glyph bank for the standard
the C64 runs, which with no TR banner comes from the Ultimate's System
Mode, else the machine's fixed region in the registry, else `--region
PAL|NTSC`, which here states the standard and switches nothing. A Kawari
says neither, so it reads a standard's files only with `--region`; a
`--region` the machine contradicts is refused. It takes no firmware
options. It is for a machine whose TeensyROM does not answer on USB, such
as a TR+ running an extension host, and for the keyboard board's own
script.

From Python, `treadmill.session.open_station("<id>")` returns the same
session (`board`, `link`, `screen_channel()`, `menu()`, `keys()`, `dbg()`,
`kbd`), `open_linkless("<id>")` the one `--no-link` opens, and
`treadmill.driver.run_regions(RunOptions(...))` is what `treadmill run` does
(`run_tests` for one run; `region="both"` needs `run_regions`).

## Reports

Every run leaves `reports/<timestamp>/`: `run.json` (station with its
video standard, keyboard board and power control, the `--power-check`
timings, the ladder's recoveries and any probe launched twice, the file and
memory reads that lost data on the way and were made again, board, the
firmware spec with its commit, dirty hash, defines, tag, hex and stamp,
capabilities, capture mode, calibration residual, the suite's own commit, the
options, every test's outcome, duration and message, the summary and exit
status), `report.html` rendered from it with each failure's serial tail,
golden diff and frame strip, and one folder per test with `serial.log`,
`events.json`, `kbd.log` (the keyboard board's lines both ways) when the
station has one open, every screen a golden check read and the diff when it
differed, and `xcheck.json` when video was cross-checked against DMA.

## Conventions

- Every command but the shell takes `--json`, and every one exits non-zero on failure; the codes are above.
- Every run writes `reports/<timestamp>/run.json` and `report.html`; `data/results.sqlite` comes with the nightly runs.
- The suite refuses to start when another program holds the station's rig or serial port, or when the port does not open within 5 s: on Windows a TR+ an extension host holds stays on USB with nothing answering it, and its open would wait minutes. A process that gave up on such an open can take about a minute to exit, while Windows finishes with the port.
- `run`, `sweep` and `exec` keep the screen on while they work (Windows; `treadmill/awake.py`). On a laptop with Modern Standby the screen going off after its idle timeout puts the machine in standby whatever the sleep setting says, and USB drops the board and the capture with it. A closed lid or Sleep chosen by hand still sleeps.
- DMA commands are never sent to a plain TR; debug letters are never sent to a build without their define; the port search sends TR commands only to the board it looks for or to an unnamed port, never to the keyboard board.
- Nothing is flashed or driven without the person's go-ahead; the station files that name boards stay private.
