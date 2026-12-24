# Backlog

Open work on the suite that is not in a plan step: defects found in review
and deferred, design choices to make later, improvements with a known
cost. One item per line, numbered once and never renumbered; new items
go at the end of their area. A closed item keeps its number and gains the
date and the commit that closed it. "The backlog" in conversation means
the open items here.

Importance: **high** blocks a plan step or hides a failure; **medium** is
a real gap that bites in a case the suite does not run yet; **low** is a
cost or a wart with a known, small fix.

## Board and link

1. **closed 2026-12-20, not reached: a lost signal times out first.**
   `classify()`'s one caller, the heartbeat test in
   `tests/launch/test_hello.py`, takes each frame from `next_frame()`,
   which raises `CaptureTimeout` when no new frame comes in time, and
   `CvCapture` pushes none while it drops the no-signal picture; the
   timeout's message then says the capture chain shows a no-signal picture
   (`_stall_note()`). A lost signal fails that test with that message,
   never with a STATIC verdict from the frames before it. A caller that
   hands `ring()` to `classify()` would reopen it. The item as it was:
   Liveness is blind to the capture's no-signal drops. `classify()` in
   `treadmill/observe/liveness.py` decides NO_SIGNAL from blank frames and
   a learned pattern, while `CvCapture` already drops the device's
   no-signal frames and counts them (`no_signal_frames`, `last_no_signal`
   in `treadmill/observe/capture.py`); with a lost signal the ring keeps
   the last real frames and the verdict is STATIC. Fix: hand the capture's
   drop count and time to `classify()`.
2. **closed 2026-11-09, with the Phase 1 clean-up.** A reconnect that found
   no board escaped the recovery ladder: `find_port()` raises `NotFound`
   inside `Board._reconnect()`, and `ensure_menu()` in `treadmill/board.py`
   did not catch it, so a test errored with a traceback instead of the
   station marking itself wedged. The ladder now counts it as a failed rung.
3. **closed 2026-11-07, with the driver CLI.** The recovery hooks belong in
   `Board.open`. The pytest plugin's `board` fixture attached `reconnect_hook`
   and `reboot_hook`; `open_station()` in `treadmill/session.py` attached
   neither, so `shell`, `exec` and `screen` had no rung past a reset and
   wedged where a pytest run recovers. `Board.open` now attaches both
   (`attach_recovery`), the reboot rung when the `FirmwareRun` it is given
   knows the hex and the checkout, and `open_station()` takes that run.
4. **closed 2026-12-18, with the suite-wide drain switch.** Every command
   drained for `DRAIN_S` (300 ms) before sending, in
   `treadmill/link/trlink.py`; a ping cost about 600 ms on a quiet link and
   a 200-step menu walk spent two minutes in fixed waits. The banner reply
   now ends on its `Boot:` line (the minimal image's on its UID line) and
   the ping reply on `ready!`, with the idle kept as the fallback, and
   `Board.open` turns on `Link.drain_when_pending` once its probe is done:
   a command waits only for stray bytes, and refuses a board whose bytes do
   not stop. MinimalBoot prints every swap while efbanks runs, so the
   EasyFlash test's reset out of it goes through the noise. On firmware
   0.9.1 the walk ran this way for 60 min on a TR+ in the NTSC C128 Marco1
   and 30 min on the C64 002b, a plain TR in the NTSC C128 #29 passed tests
   8 and 15, and a TR+ in the C64 002b passed every test folder but the
   sweeps and the soak tests, apart from three F-key vector cases whose
   checks passed and whose Special IO put-back failed on a value read
   before the page had drawn it (95).
13. **closed 2026-11-19, with the link-less open and the keyboard board's
   keys.** No way to drive a board whose
   firmware has no USB, such as a TR+ running an extension host (SIDHost).
   `Harness.__enter__` in `treadmill/driver.py` always went through
   `Board.open`, which opens the serial link, so `exec --as-is` failed with
   "<port>: Cannot configure port" before the script ran; and `keys_for()` in
   `treadmill/session.py` had only `KernalKeys`, DMA through that same link.
   `exec` and `shell` now take `--no-link` (video and the keyboard board,
   no TR), and `keys_for()` falls back to `HwKeys` on the keyboard board's
   matrix.
14. **closed 2026-11-11, with the key-buffer and underscore fixes.** Keys
   went to the wrong buffer on a C128 at the TR menu. `Link` picked the
   C128-mode buffer and count ($034A/$D0) from the banner's machine, but
   the TR menu is a C64 cartridge, so a C128 runs it in 64 mode, where
   GETIN reads $0277/$C6, and the keys were dropped (NTSC C128,
   2026-11-10). On a C128 the link now reads the reset vector at $FFFC by
   DMA and uses the C128-mode pair only when it holds the C128 KERNAL's
   $FF3D; anything else gets the C64 pair, as the firmware's bench
   `type.py` does.
15. **closed 2026-11-11, with the key-buffer and underscore fixes.** A file
   name's underscore read as '.'. The firmware shows '_' as PETSCII 164
   (`ASCIItoPETSCII` in `IOH_TeensyROM.c`), screen code $64, which
   `code_as_text()` read as `NO_LETTER`, so `MenuDriver.find()` never
   matched a name such as an HVSC tune's. $64 now reads as '_' in either
   ROM set, and `codes_for_text()` writes '_' as $64; the MCP server's
   table (`tools/mcp/lib/screen.mjs`, PR #86) still reads it as '.'.
16. **closed 2026-11-19, with the keyboard board's reset.** The
   manufacturing test's external reset needed the operator. `OperatorReset`
   in `treadmill/mfg.py` asked for the C64's reset button, because the
   keyboard board's planned protocol had no plain reset pulse. Protocol 1
   has `R`, and `KeyboardReset` sends it through the keyboard board the
   board under test opened, falling back to the operator, with the reason,
   when that board is missing or has no reset fitted.
17. **low** A run does not record what the registry knows about its
   machine. `Machine` (`treadmill/station/model.py`) reads the systems.csv
   row's `notes`, but the station block of `run.json`
   (`treadmill/report/artifacts.py`) carries model and region only, so the
   U55 chip and a machine's diagnostic history are not beside its results.
   In the PR #99 sweeps two NTSC C128s were mixed up (which one had the
   confirmed 74F245) until the registry was read by hand. Fix: add the
   registry row's notes to the station block and to `report.html`.
27. **closed 2026-11-17, with the boards on USB at the start skipped by
   chip id.** The manufacturing test could take another machine's
   TeensyROM as the next board. `RealBench.wait_for_board` in
   `treadmill/mfg.py` left out the ports present when the session started,
   but dropped a port from that set once it left USB, so a bench TeensyROM
   that re-enumerated mid-session (its machine power-cycled, or a treadmill
   run reflashing it) came back as a new board: mfg tested the wrong board,
   and its power-off wait hung. The boards on USB at the start are now
   remembered by the chip id their serial string names, with no port
   opened, and none is taken that session; a board under test switched on
   early is skipped with them until the session is restarted.
28. **closed 2026-11-17, with the guarded video_until.** A lost frame
   during an Expansion Port pass failed a good board. `Ctx.video_until` in
   `treadmill/mfg.py`, which waits for a pass's prompt after its serial
   lines, called `read_video()` unguarded: a `CaptureTimeout` while the
   C64's half ran failed the step with the capture's message, and the fail
   marking then sent DMA during the test of the bus. A read that raises
   now counts as not matching, as in `Ctx.video_text()`.
29. **low** The manufacturing test's REU step waits out a 2 s settle.
   `watch_reu_checker` in `treadmill/mfg.py` passes once the checker's bank
   map has stayed unchanged for `REU_SETTLE_S` (2.0 s), but in the 11 bench
   runs of 2026-11-17 the map stopped changing 1.68-1.76 s after the watch
   began (result.json `waits.reu_last_change`), so each board spends the
   whole 2 s waiting. A shorter settle, set from more boards'
   `reu_last_change`, saves about 1.5 s a board; a checker that changes its
   map again after a pause would then be judged early, so measure first.
33. **low** The Kawari switch is two algorithms. `set_standard()` in
   `treadmill/station/kawari.py` (`--region`) maps the standard to J1
   through the station's `kawari_open` and flips once on a wrong result,
   while `KeyboardSwitch` in `treadmill/mfg.py` reads J1 from the keyboard
   board's `?` and sets the other position. On a Kawari whose saved model
   changed, `--region` spends a wasted `V` (about 5 s) each switch, and a
   station without `kawari_open` has no `region_switch` though mfg switches
   the same hardware. Fix: one helper in `kawari.py` that reads J1 and
   flips it from the standard the banner shows, used by both, with
   `kawari_open` dropped from the `region_switch` rule.
42. **closed 2026-11-25, with the reconnect rung and the unnamed rewrite.**
   When the board has left USB, the ladder now first finds it again (the
   `reconnect` rung), so a board the host's sleep dropped, or one that
   restarted on its own, is back without a reboot. And `relaunch()`, with
   no `teensy_loader_cli`, looks for the board in the bootloader by the
   serial HalfKay shows (`bootloader_serial()`: the chip id over ten, in
   hex; `halfkay_serials()` reads it from Windows' devices or Linux's
   sysfs) and, when it is the only board waiting there, writes it without
   `--uid`. Beside another board on the host the flasher still refuses
   one waiting in the bootloader, and then the rung fails as before. The
   item as it was: The reboot rung strands the board in the Teensy bootloader.
   `Board._rung_reboot()` (`treadmill/board.py`) calls `relaunch()`
   (`treadmill/firmware/flash.py`), which opens the port at 134 baud and so
   sends the Teensy into the bootloader. Without `teensy_loader_cli` on the
   host (none on the Windows bench) the boot-only step is skipped, and
   the forced `flash()` passes `--uid`, which `flash-firmware.mjs` refuses
   for a board in the bootloader, since it cannot read the chip id there
   ("No attached board has chip ID ..."). Every later test then errors in
   its setup. It ended two runs on 2026-11-21, each after the laptop's
   Modern Standby dropped the board: the C64C #24's, before the screen-on
   hold existed, and the C128 Marco1's second run (46), which left 16 of
   21 tests unrun. On the one board
   checked, HalfKay's USB serial number is
   the chip id divided by ten, in hex. Fix: when the only board in the
   bootloader (16C0:0478) has that serial, flash it without `--uid`, which
   the script allows for a single board; and try a reconnect before the
   rung, since a board that rebooted on its own runs again by itself.
47. **low** The manufacturing test leaves the board swap's power-off to the
   operator. `treadmill mfg` (`treadmill/mfg.py`) asks for the C64 to be
   powered off before each board comes out (`POWER_OFF`) and on again once
   the next is in (`CONNECT`). On a station with `power`, the mains relay
   could hold the machine off itself for the swap, which would also make
   sure no board goes in live. Fix: `Power.off()` before the `POWER_OFF`
   prompt and `on()` after `CONNECT`'s, when the station has `power`. The
   relay restores power by itself after its 10-minute `OFF` limit, so a
   longer swap needs the `OFF` renewed.
56. **medium** A Kawari powers up in the standard it last saved, which the
   suite cannot set. Since 2026-11-25 the Kawari C64 (registry 002b) comes
   up PAL with J1 open, where the station's `kawari_open` says NTSC, so
   every `--region` switch first spends a wasted `V` (item 33). `run
   --region` puts its standard back after a power cycle (`Board`,
   `treadmill/board.py`), but `treadmill sweep` has no `--region`, so a
   power cycle during a sweep finishes it in the saved standard. Fix: set
   the saved model itself. Write the Kawari's model register with persist
   (extension registers unlocked), wait for its busy bit, then reconfigure
   it (the keyboard board's `V open`) or cycle it through the relay; or
   launch the Kawari's config utility on the C64, let it save, and cycle.
   Write only when the saved model differs, since each save wears its
   flash. With the saved model set from the standard a run asks for, J1
   stays open, the standard survives a power cycle, and item 33's mapping
   and `kawari_open` go away. `sweep` takes `--region` too.
57. **closed 2026-11-26, with the power rung after a failed reboot.**
   `Board.ensure_menu()` now takes a `FlashError` from the reboot rung as
   that rung's failure and climbs to the next, so a station with `power`
   cycles a board the reboot left in the bootloader. `Board.restart_teensy()`,
   the sweep's restart after a walk that failed, falls to the mains the same
   way: on 2026-11-26 it left the Kawari C64's TR+ in the bootloader until
   the next test's ladder cycled it. The item as it was:
   The recovery ladder stops at a reboot that fails. `Board._rung_reboot()`
   (`treadmill/board.py`) lets `relaunch()`'s `FlashError` out of
   `ensure_menu()`, so the rungs after it, the power cycle among them,
   never run. On 2026-11-25 the Kawari C64's TR+ stopped answering with its
   port still present (a write timeout); the forced flash found it silent
   ("did not answer", then "No attached board has chip ID"), and that test
   and the next one errored with the station's relay unused. Fix: a rung
   that fails hands over to the next one, and the record keeps its error.
58. **closed 2026-12-10, with the power cycle that opens nothing before its
   cut.** `cycle_power()` in `treadmill/session.py` checks the power
   control, watches the board on USB by its serial string through the cut
   (`UsbWatch` in `treadmill/link/discover.py`), and opens the station only
   once the board is back, then waits for the menu and puts back what the
   cycle undid. A board on USB before the cut and still there after it
   fails the cycle, as the rung does; one that was not is proved by coming
   back. Progress lines go to stderr. `survey`'s recovery cycle, which runs
   the command, gets the same. `power status` opens nothing on the TR
   either: it checks the power control and says whether the board is on
   USB by its serial string. On 2026-12-10 the command hung for over 3
   minutes with nothing printed on the C64 Ultimate (registry 39) while the
   MPE extension host held its TR+, which stayed on USB; a REST reset
   brought the menu back. Where it stopped there is not known (its stderr
   was empty); a self-test with pyserial's open held stops in
   `Board.open()`'s port open (item 63), before anything touches the
   power. On the same machine that evening, with SIDHost holding its TR+,
   the open gave up at 5.0 s and the cycle took 20 s, menu included. On
   2026-12-11, on the Kawari C64 (registry 002b) behind a mains relay, the
   open after the cut met the TR+'s hand-over from MinimalBoot to its main
   image, which drops USB for about 0.2 s, and failed with "the connection
   to the board closed"; a C64 Ultimate's cycle opens later, once its REST
   is back. The open is now tried again once the board is back on USB,
   until the machine's boot timeout: the cycle then took 16 s, menu
   included. An open that turns on a channel latched off met the same
   hand-over that day; `Board.open()` now reconnects and probes again when
   it switched the channel on. The item as it was:
   `treadmill power ... cycle` hangs on a board that is on USB
   but silent. The command opens the station (`open_station()`,
   `treadmill/session.py`) before it touches the relay, and with the TR+
   above it hung past 90 s on 2026-11-25; the relay's own `CYCLE 1` on its
   port cycled the machine at once. Fix: `power cycle` opens the relay and
   the USB watch only, and looks for the board after power is back.
63. **closed 2026-12-10, with the port open's 5 s limit.** `open_serial()`
   (`treadmill/link/transport.py`) opens the port on a thread of its own
   and gives up after `OPEN_S` (5 s), saying nothing on the board answers
   USB; an open that finishes later closes the port it got. Every command
   that opens the station now fails with exit 4 in about 5 s on such a
   board instead of hanging; a process that gave up can still take about a
   minute to exit. `power status` no longer opens it (item 58). The item as
   it was:
   On Windows, opening a board's port has no time limit.
   `_SerialRaw` (`treadmill/link/transport.py`) opens it with pyserial, and
   while an extension image holds a TR+ the minimal image's USB device
   stays listed with nothing on the board answering it. usbser.sys waits
   30 s for each request it makes of such a device: on 2026-11-25 on the
   Kawari C64's TR+, `GetCommState` alone took 60 s and the whole open over
   150 s, and cancelling the call did not shorten it. Every command that
   opens the station hangs there, not only item 58's `power cycle`:
   `treadmill power status` hung the same way. Fix: open in a thread of its
   own with a bound, as TeensyROM's `tools/bench/winserial.py` does (5 s,
   ddbf0ac9), and report the board as not answering USB. A process that
   gave up still cannot exit for about a minute, while Windows finishes
   with the port.
64. **medium** The reboot rung sends a board into the bootloader, where an
   open Teensy Loader grabs it. Teensyduino's Loader (`teensy.exe`) in
   Auto mode writes the hex it holds into any Teensy that enters HalfKay.
   On 2026-11-26 it had been left open with the mains relay's
   `MainRelay.ino.hex` after the relay's flash; the Kawari C64's TR+
   wedged in `test_dma_margin[nS_DMABAWait]` in NTSC, the reboot rung
   (`Board._rung_reboot()`, `relaunch()` in `treadmill/firmware/flash.py`)
   sent it into the bootloader, and the Loader tried to write the relay's
   hex. It did not take, and the power rung brought the board back (item
   57), but a hex for the same Teensy would have been written. The rung
   costs a flash write besides: without `teensy_loader_cli` (none on the
   Windows bench) `relaunch()` rewrites the same hex. Fix: on a station
   with `power`, the ladder cycles the mains before it reboots the Teensy,
   and `restart_teensy()` cycles the mains instead of rebooting, so
   recovery there never sends a board into the bootloader; the reboot
   rung stays for stations without power. Before that rung and before
   `flash()`, look for a running Loader (`teensy.exe` on Windows, `teensy`
   elsewhere) and refuse with a message that names it: the rung fails
   rather than handing the board over, and a run's flash stops before it
   starts.
65. **medium** A probe whose setup loses the board ends the sweep with exit 4,
   past the recovery ladder. `Sweep._start()` (`treadmill/sweeps.py`) tears a
   failed setup down and re-raises, so a `TransportError` from the setup's
   own launch reaches `cmd_sweep` as "the station could not be had". On
   2026-11-27 the TR+ in the C64C (registry 24) stopped answering USB while
   remote-launching `vicrom-high.crt`, right after failing to open its REU
   preload file (`Write timeout`, the menu not back in 60 s). The sweep
   exited 4, and `treadmill compare` skipped the station's remaining steps,
   the whole tip half among them, although the station has the mains relay
   and a power cycle brought the board back. Fix: a setup that loses the
   link goes to the ladder (`ensure_menu()`, the power rung included) and
   is tried once more; and `compare`, after a step's exit 4 on a station
   with `power`, cycles the mains once and goes on instead of skipping the
   rest.
   The cycle itself must go through the relay alone: `treadmill power
   cycle` opened the station first, so on 2026-11-27, with the TR's COM port
   dead ("semaphore timeout"), every cycle failed without switching anything.
   The command no longer does (item 58).
   A recovery that fails ends the run with the mains latched off, instead of
   letting every later step fail in turn.
71. **low** The power rung's stayed-on check passes by itself when the board
   left USB before the rung. `_rung_power()` (`treadmill/board.py`) fails
   the cycle when `link.stream` has not ended afterwards, but a board that
   dropped off USB on its own reaches the rung with its stream already
   ended, so a cut that never reached the machine (a relay channel on
   another supply, a C64 Ultimate that ignored its Power Cycle while its
   REST blinked) still passes, and the rung goes on to a reconnect that may
   find the board or not. Fix: note whether the stream had ended before the
   cycle, and when it had, take the board's return to USB after the cycle
   as the proof instead.
78. **low** The manufacturing test on a C64 Ultimate station still has the
   operator switch the standard. `standard_switch()` in `treadmill/mfg.py`
   takes the keyboard board's switch when the station names one and asks
   the operator otherwise, while a C64U station has `region_switch` from
   its REST now and `set_standard()` in `treadmill/station/region.py`
   switches it by its System Mode with no one at the machine. Fix: a switch
   beside `KeyboardSwitch` that calls it when the station's machine is a
   C64U and the Ultimate answered, falling back to the operator otherwise.
81. **low** The manufacturing test's `fresh_eeprom` is lost by a standard
   switch through the keyboard board. `step_power_up()` in
   `treadmill/mfg.py` reads it as the firmware's defaults line in
   `c.serial_since(0)`, and the board that starts over after a `V` switch
   has a new stream and tap, with the power-on's serial not in it. Only
   `clock_problem()` uses it, so a new board whose clock is off by whole
   half hours on such a pass is reported as a timezone setting. Fix: carry
   the first attempt's value into the board's next attempt.
82. **low** The manufacturing test's settings reset names 10 s and takes
   up to 13. `reset_settings()` in `treadmill/mfg.py` sends the letter with
   `DebugCommands.send()`, which waits up to 3 s for a first byte, before
   `wait_serial()`'s `SETTINGS_RESET_S`, and the failure says "within 10
   s". A `wait_serial()` timeout also says nothing of the board's state (on
   USB, answering a ping). Fix: one deadline over both, and a ping in the
   failure's wording.
84. **closed 2026-12-08, with the link-less session's Ultimate.** A
   link-less session pressed keys only through the keyboard board.
   `open_linkless()` in `treadmill/session.py` opened no C64 Ultimate, so
   `hw_keys_for()` had no `machine:input` to fall back to, and a C64
   Ultimate station with no keyboard board got `keys = None` under `exec
   --no-link`; a script driving an extension host on one (2026-12-08) built
   the Ultimate's client and `U64Keys` itself. `open_linkless()` now opens
   the Ultimate's REST as `Board.open_u64` does: `keys` and `hw_keys` are
   a linked session's minus DMA's (the keyboard board's, else the
   Ultimate's), an Ultimate that does not answer takes `u64_api` and its
   reset away with the reason, and `run.json` records it.
101. **closed 2026-12-24: the short read it was filed for was Windows
   losing data, and such reads are now made again.** A USB trace showed
   `usbser.sys` cancelling requests that already held data
   (`BULK_READ` in `treadmill/link/transport.py`), and the read below
   fits it, short by three whole 512-byte packets. It happens with one
   rig running too, so a lock would not have cured it. The item as it was:
   Two rigs on one host share no lock over their host traffic.
   `RigLock` in `treadmill/station/lock.py` is one lock per rig, so runs
   on two rigs send link traffic, card writes and Settings changes at
   the same moments. On 2026-12-21, running TeensyROM PR #135's REU
   rate test on the NTSC C128 #29 and the C64 Ultimate (registry 39) at
   once, a run on #29 (`reports/20261221-155033`) stopped before its timed
   stream with `LinkError: read of $4000: got 14848 of 16384 bytes`
   (`read_memory()` in `treadmill/link/trlink.py`, 1,536 bytes short
   within `REPLY_S`) while #39's run was in its setup over its own TR+
   link and both captures were open. It was the first short read seen,
   and one overlap does not prove the cause. Staggering the runs by hand,
   so that each rig's setup and teardown fell inside the other's timed
   stream, gave no further fault in about 40 runs, at about half the pace
   on #29. Fix: a lock for the host rather than a rig (a `RigLock` named
   "hostio", say) that a run holds around its setup and teardown and
   releases for a timed stream, through a context manager a script calls,
   so rigs serialize only their busy stretches and their streams overlap.
   To decide: which calls take it; at least link reads and writes, card
   writes, Settings changes and REST calls that reset a machine.

## Video

5. **closed 2026-12-21, with the grid kept between reads.** Every video
   read refined the grid. `read_video()` in `treadmill/observe/channels.py`
   decoded, refined (about 160 ms a round, up to three rounds while the
   grid kept moving) and decoded again on each read, so `wait_text()`
   polled at a few reads a second. `ScreenChannel.read_video()` now reads
   with the grid its last fitted read found, tracked as before but not
   refined, and fits again when a read's mean confidence falls
   `REFIT_DROP` (0.05) below that read's. Read in order, the C64 002b's 72
   PAL frames of 2026-11-08 with DMA truth fitted the grid once and took
   157 ms a read against 342-350 ms for the old read, timed side by side,
   with the same 26 cells wrong (the clock, which moves between the DMA
   and video reads). A grid 0.5 px off read 0.07-0.13 less sure and the
   first cells went wrong at 1 px, while another screen or another launch
   moved the confidence 0.035 at most. A call straight to `read_video()`
   still fits every time.
9. **closed 2026-12-19, with the edge-line test.** A reversed edge-line
   glyph read as a solid block or a space. `match()` in
   `treadmill/observe/glyphs.py` called a cell solid when its interior,
   `INTERIOR` (2 px of the 16) left out on each side, did not vary, and such
   a glyph's one dark row lies in that margin. In the C64 002b's SD root the
   highlight bar's $E4 (reversed $64, the menu's "_") read as $A0, and the
   menu walk on a TR+ in the 002b with DMA masked (firmware 0.9.1) stopped
   when the bar over "_Firmware" read as " Firmware". A solid-looking cell
   whose outer two pixels on one side fall below half its interior level is
   now matched by its whole core against the templates that are solid
   inside, the reverse space and the reversed edge lines, as the bank draws
   them. Over the 002b's PAL frames of 2026-11-08 with DMA truth, the 3,280
   reverse spaces kept their darkest margin at 0.84 of their level or more,
   the 20 reversed "_" fell to 0.22 or less; all 20 now read $E4, and
   nothing else on those frames reads differently. The walk still never
   enters a page's top entry by video.
10. **closed 2026-11-19, with the region switch.** Banks and calibrations
   were keyed by machine, not by video standard. `bank_path()` in
   `treadmill/session.py` and `calibration_path()` in
   `treadmill/observe/calibrate.py` named a file per (capture class,
   machine), so the Kawari station switched to NTSC would have read with
   its PAL bank and grid (cells 24.8x25.2 px against 25.7x21.0). Both now
   add the standard from the board's banner
   (`<class>__<machine>__<PAL|NTSC>`), with the machine's file as the
   fallback where it cannot be the other standard's (`unkeyed_fits()`).
18. **closed 2026-11-19, with the DMA probes and the margin map.** The
   screen-noise probe had no baseline per capture. The `noise` probe
   (`treadmill/probes/noise.py`) now measures one sample of the probe it
   runs beside at the defaults, before the first point and after the last,
   and fails a point whose worst frame pair is three times that and 100
   pixels above it. It judges the max for every workload: over the PR #99
   runs the median missed C64 #14's REU failure (11 pixels against 0).
32. **closed 2026-12-08, with the link-less session's standard.** A
   link-less session read with no standard's files. `open_linkless()` in
   `treadmill/session.py` had no TR banner, so the station's standard
   stayed None and `find_calibration()`/`find_bank()` looked only for the
   names from before files were kept per standard: a station with only
   its `__PAL` and `__NTSC` files read no screen, and `--region` was
   refused with `--no-link`. The standard now comes from a C64 Ultimate's
   System Mode over REST (a hybrid such as PAL-60 is neither), else a
   machine's fixed region in the registry, else `--region`, which under
   `--no-link` states the standard the C64 runs and switches nothing; a
   `--region` the machine contradicts is refused. A Kawari takes only
   `--region`: its registry region is not what `V` last left, and J1 open
   gives whatever model it last saved (item 56), so J1 with `kawari_open`
   can name the wrong standard. The picture's geometry was not used: the
   two standards' frames are the same size, and a link-less screen is
   whatever the machine shows, not the menu `find_text_area` fits.
41. **medium** A machine read with the class glyph bank can take a
   subfolder for the drive's root. C64 #14 (registry 14, real VIC-II) has
   no bank of its own, and `svideo-generic.npz` reads the up-dir entry's
   arrows as `??` there (and the letter O as `?`), so `Listing.is_root` in
   `treadmill/c64/menu.py` (no `<Up Dir>` first) is true inside
   `//treadmill`. `ensure_root()` then stays put, the Settings driver's
   `open("/treadmill")` sees no new listing, and Kernal Replace's file is
   neither set nor put back ("the listing of /treadmill did not appear",
   three times on 2026-11-21, each time the run before had left the menu in
   that folder). #14 was recalibrated and harvested that day (colors 15,
   14, 13 and 7: the menu's) and now reads `<Up Dir>`; a bank harvested
   over the old calibration read L as E and H as F low on the screen
   instead. Left to do: judge the root from the path row (`/` alone) as
   well as the up-dir entry, and calibrate and harvest every station
   before its first run.
48. **closed 2026-11-22, with the capture opened by name.** The rig opened
   its capture by DirectShow index, and the list reorders when devices
   re-enumerate. On 2026-11-22 index 1 had become the phone's virtual
   camera and the capture dongle had moved to 2, so the C128 Marco1's
   margin run read a black picture for 100 minutes with no read errors:
   seven video tests failed, the two vicrom sweeps passed on black
   (baseline 0, against about 118,000 on the dongle), and the noise probe
   saw nothing beside the DMA sweeps. `[capture] device` may now be the
   DirectShow name, looked up at each open (`treadmill/observe/dshow.py`,
   `CvCapture._index()`), and a session whose board is at its menu drops
   video when the capture shows only black for 2 s (`check_picture()`,
   `picture_ok()` in `treadmill/session.py`). At another moment the same
   camera showed a lock icon, which the black check lets through: the name
   is what keeps another camera out.
51. **medium** The menu's colors are whatever the board's EEPROM holds, so a
   station's screen reads depend on the board plugged in. A plain TR in C64
   #14 on 2026-11-24 ran the firmware's default theme (purple border,
   light-green names, light-blue `Dir`), and #14's bank read `G` and `F` at
   the start of `/Games` and `/Featured SIDs` as `?` or `P` on every read,
   and now and then `D` and `O` as `?`. A harvest in light green (13) on top
   of the bank, which already had 13, did not change it. The TR+ in #14
   misreads the same two cells (smoke `reset_to_menu`, the same day). Fix:
   a station `[theme]` (the seven color references of `enum
   ColorRefOffsets` in the firmware's `Menu_Regs.h`), set over the remote
   protocol's `SetColorToken` (0x6422: reference, then color, then Ack)
   before the tests and put back after, as the settings baseline does; pick
   each station's colors by `treadmill screen` reads of the menu, harvest
   the bank in them, and keep the board's own theme in the run record.
   `SetColorToken` writes the board's EEPROM, so the put-back must run on
   every way out.
66. **low** On a plain TR, vicrom's progress is its border's steps on
   video. `VicRomProbe._progress()` in `treadmill/probes/vicrom.py` counts
   the frames whose border strip, its mean level rounded, differs from the
   frame before; a strip whose level sits near a half step flips on
   capture noise alone, so a C64 that hung partway through a sample still
   shows some progress, and with enough flips the stall rule
   (`STALL_SHARE` in `treadmill/sweeps.py`) misses the hang. Not seen on
   the bench. Fix: count a step only when the level moves by more than
   half the spacing of the program's border colors, learned at the
   defaults.
67. **low** vicrom keeps every frame of a sample. `_strays()` in
   `treadmill/probes/vicrom.py` makes a boolean array a frame for the
   whole text area, and `sample()` holds them, and the frames, until each
   area has counted its pixels: tens of MB for a 2 s dwell at the
   capture's resolution. Fix: count each area's pixels as the frames
   arrive and keep only the counts, and for the learn a running tally a
   pixel.
100. **low** A run records its capture's health only when the capture
   opens. `CvCapture.describe()` in `treadmill/observe/capture.py` counts
   `read_errors` and `no_signal_frames`, but `run` writes it to `run.json`
   before the tests (`video()` in `treadmill/pytest_plugin.py`) and `exec`
   only logs it at the open (`open_video()` in `treadmill/session.py`), so
   neither result holds what the capture saw during the run, and nothing
   measures a stretch with no frames. On 2026-12-21, with two rigs on one
   host capturing at once for the first time (the NTSC C128 #29 and the
   C64 Ultimate (registry 39), each on its own capture device), checking
   each run for dropped or black frames meant inferring it from the
   script's own border-phase log, trouble list and stream time. Fix:
   describe the capture again at close, with the longest interval between
   pushed frames (`FrameSource._push()` stamps each one; a no-signal
   stretch shows there too, since those frames are dropped before the
   push), into `run.json` for `run` and `exec` and into `exec`'s JSON
   (`cmd_exec()` in `treadmill/cli.py`).
102. **medium** A video read keeps a grid that failed to fit, and full
   screens then read wrong without looking unsure. `read_video()` in
   `treadmill/observe/channels.py` leaves the grid as it was when a screen
   shows too little text to refine on (`MIN_REFINE_CELLS`, 20), and
   `ScreenChannel.read_video()` keeps that grid and that read's mean
   confidence as if it had fitted. The low confidence then lowers the bar
   for the next fit, so later screens keep the bad grid. On the C64
   Ultimate (registry 39, NTSC, the digital capture) on 2026-12-23, a
   program's start screen, one word on black, came before its statistics
   page: a bench read 2 of 18 tunes, and all 18 with a fixed grid. Re-read
   offline from saved pictures, the start screen fitted nothing and read
   0.75 sure, and all ten full screens after it read 4 to 10 characters
   wrong, mostly 8 as 9, G as O, H as N and O as 0, at 0.76 to 0.84. With a
   fit of its own each read at most 1 wrong. Fix: keep a grid only when
   its refinement succeeded; otherwise the one before it stands, or the
   next read fits. On the same pictures that left at most 1 wrong on a full
   screen. Test it with a nearly empty screen between two full ones.
   Two more causes on that machine. Its saved grids (NTSC and PAL, method
   bounding-box) sit about half a pixel off, the NTSC one 0.1 % too wide
   and 0.2 % too tall; they are local files, so each bench host needs its
   own recalibration. And `REFIT_DROP` lets a small error through there: a
   fit that started from the corrected NTSC grid moved it up a third of a
   pixel, and the next four full screens read 5 characters wrong at 0.85 to
   0.90, against 0.89 for the fitted read. So the fix and a recalibration
   together still misread. To decide: read a digital capture, whose
   picture does not move, with its saved grid as it is, neither tracked nor
   refined. The scripts run there since do that with the corrected grid.

## Firmware builds

6. **low** The header patch rewrites CRLF as LF. `enable_defines_in_header()`
   in `treadmill/firmware/build.py` reads `TeensyROM.h` with universal
   newlines and writes with `newline=""`, so a CRLF header comes out LF on
   every line and the diff hash covers the whole file. Harmless in a
   worktree that is cleaned on reuse; read and write bytes to fix.
12. **low** `--auto-rebuild` (plan section 2.3) is not built. A selection
   whose tests need different define sets runs once per set by hand; the
   skip in `_capability_gate()` (`treadmill/pytest_plugin.py`) names the
   `--define` flags the skipped test needs. Build it when a nightly run
   mixes debug suites with the baseline.
19. **low** Debug defines need a `ref=` build to be usable. `build()` in
   `treadmill/firmware/build.py` refuses `--define` with `path=`, since it
   would patch that checkout in place, and `DebugCommands.available()`
   (`treadmill/link/dbgcmds.py`) trusts only the defines the run compiled
   in, so a board flashed from a hand-patched `path=` build refuses `t`
   commands although its banner reads `v0.9-dma.tim*`. Worked around in the
   PR #99 soak with `--fw none --fw-defines`. Fix: build a `path=` checkout
   with defines from a disposable copy, and when nothing was built, take
   the defines from the banner's tag marks (`DEBUG_MARKS` in
   `treadmill/firmware/spec.py`).
85. **medium** A `ref=` or `hex=` run cannot start on a station latched
   off. `prepare_firmware()` in `treadmill/firmware/prepare.py` reads the
   board's banner (`current_banner()`, `find_port()` with no wait) before
   the `board` fixture opens the station, and only `Board.open()` in
   `treadmill/board.py` turns a latched relay channel on, so with the
   mains latched off the TeensyROM is not on USB and the run stops with
   "no TeensyROM with chip id ..." before it builds, though `power --help`,
   the skill and the README say the next run turns the channel on first,
   which holds only for `--fw none`. Found by reading the code on
   2026-12-13, then seen on 2026-12-16 on a TR+ in the NTSC C64 #14 and on
   2026-12-18 on a plain TR in the NTSC C128 #29 and a TR+ in the C64
   002b, each run `ref=Release_v0.9.1` and each station latched off after
   the run before. `power on` just before the run is no way round it: on
   #14 the firmware step opened the port 2 s after power-on, while
   MinimalBoot handed over to the main image, and the run aborted "the
   connection to the board closed". `power on`, then a wait until the
   board was on USB and 20 s more, got #29 and 002b past it. Fix: the
   firmware step turns a latched channel on and waits for the board, as
   `Board.open()` does, before the banner read.

## Tests and fixtures

7. **closed 2026-11-08, with the first bench run.** The path row of a
   directory listing was open in the goldens. The board shows `//Games`:
   the firmware appends each listed directory name, slash included, to a
   path that starts as "/" (`shown_path()` in `treadmill/c64/menu.py`), and
   the goldens and the card listing now pin it.
8. **closed 2026-12-15, with test 17.** Only generated SD fixtures existed:
   `type_set()` in `treadmill/fixtures/sdcard.py` makes every byte itself,
   so a file the suite may not carry, such as a commercial KERNAL image,
   had nowhere to be declared. Such files are now pinned in
   `data/sdcard/private/manifest.json` (a name, a sha256 and a path per
   file) and read through the `assets` fixture
   (`treadmill/fixtures/assets.py`); a test names the ones it needs with
   `needs_asset`, which skips with the reason when one is undeclared,
   unreadable or not the file pinned. One manifest holds every private
   file, not one per class as the plan named.
11. **closed 2026-11-08, with the cartridge probe.** The idread probe read
   nothing on a board: a launched PRG runs under the `None` IO handler, so
   its reads of $DE05/$DE06 saw the open bus. `idread.a` is now a one-bank
   EasyFlash cartridge that counts wrong reads of its own ROM and of the
   EasyFlash IO2 page apart, since the two paths have different edges, and
   the margin test sweeps both ways.
20. **closed 2026-11-19, with the DMA probes and the margin map.** The
   DMA write knobs had no sweep command. `treadmill sweep e` holds the
   release and latch sums (`--free` drops them), `--probe` takes
   `zpattern`, `reuloop`, `reuloop-sprites`, `cpuwatch` and `noise`, and
   `--passes` alternates the order.
21. **medium** No soak runs the REU loop beside host write jobs. The
   soak itself landed on 2026-11-25: `tests/soak/test_soak.py` runs each
   probe for `--soak N` minutes at the build's own values and reads the
   C64's 16-bit counters every 10 s, so the REU client's (which wrapped once
   in each 600 s phase of the PR #99 soak, about 67,000 rounds) unwrap.
   Left: `tools/bench/reuspans.py`'s load, host WriteC64Spans jobs beside
   the REU loop, the quickest check of a DMA timing change. `Link`
   (`treadmill/link/trlink.py`) has had WriteC64Spans (`write_spans`) since
   the REU read-back soak script of 2026-11-23, and since 2026-11-27
   `regread-jobs` (`treadmill/probes/hostjobs.py`) runs the C64's reads of
   the REU's registers beside locked jobs, in the CPU margin test and the
   soaks. Fix: the REU loop's own transfers beside the same jobs, with a
   client that stores to $D418 in its NMI for the jobs to lock to.
22. **closed 2026-11-19, with the DMA probes and the margin map.** No
   view compared a knob's margins across machines. `treadmill margins map`
   draws every stored `margins.json` (`treadmill/report/margin_map.py`),
   `--mermaid` gives the PR form, and `treadmill margins import` brings the
   PR #99 script's runs onto the map.
23. **closed 2026-11-19, with the DMA probes and the margin map.** The
   DMA write window was swept along one line. `--scan LO:HI --grid LO:HI`
   maps `nS_DMASetup` by `nS_DMADataHold` with the latch held, drawn as a
   heatmap on the margin map rather than in `report.html`.
24. **closed 2026-11-20, with the MinimalBoot margins.** MinimalBoot's read
   errors under USB traffic had no regression test.
   `tests/sweep/test_minimalboot_margins.py` hands idread to MinimalBoot as
   the script did (`Board.reconnect_after_drop`; the fake re-enumerates
   too), checks every knob's default under USB load and sweeps `nS_MaxAdj`
   under it. The bench run that fails on the commit before PR #103 is item
   25's.
25. **medium** The hardware tests have passed on one machine only. Every
   passing run of `tests/` is on the Kawari C64 (registry 002b); the C128
   runs were of a test since dropped, and all the multi-machine numbers
   (the PR #99 sweeps on six stations) came from scripts. Detection and
   timing differ between C64 and C128 and between PAL and NTSC, which is
   what the reset, launch, menu, sweep and handler tests are there for.
   Fix: run the whole suite once on every station (README, "Which tests
   run where"), then the margin run on each (`treadmill run --station <id>
   --fw ref=main --define Dbg_SerTimChg --define Dbg_SerDMA --tests
   tests/sweep`, about 90 minutes a TR+ station), and give each station its
   `[margins]` floors from `treadmill margins suggest`. Prove the margin
   tests on the bench where a known-bad build exists: `nS_PLAprop`'s floor
   on NTSC against the commit before `UpdateItemTypeReg`, `nS_DMASetup` on
   C128 #29 against PR #99's 414 build, and MinimalBoot under load against
   the commit before PR #103.
26. **closed 2026-11-19, with the DMA margin test.** The DMA setup margin
   had no regression test. `tests/sweep/test_dma_margins.py` sweeps
   `nS_DMASetup` with its sums held, and the other four DMA knobs, both
   ways on every TR+ station, three passes on a C128, against the station's
   floors.
30. **closed 2026-11-19, with the screen teardown's getattr.** A skip in
   setup after `screen` was reported as an error. The `screen` fixture's
   teardown (`treadmill/pytest_plugin.py`) read `request.node.rep_failed`,
   which `pytest_runtest_makereport` sets only for the call phase.
   `test_card_type_set` (`tests/menu/test_item_types.py`) sets up `menu`
   and `screen` before `sd_fixtures`, whose `sd_card` skips on a station
   with no SD card; there was no call phase, so the teardown raised
   AttributeError and the run failed on a skip. It now reads the attribute
   with `getattr`, and `selftest/test_plugin.py` holds the case.
31. **closed 2026-12-13, with the station's own keys and button.** The TR
   BASIC test needed a person. `tests/handlers/test_tr_basic.py` skipped
   without `--attended`, because someone typed SYS 49152 at READY and later
   pressed the TeensyROM menu button. The SYS now comes from `hw_keys_for()`
   (a keyboard board, else a C64 Ultimate's `machine:input`) and the button
   from the keyboard board's `menu` output (`tr_button`; the Kawari C64's
   board has none fitted); `--attended` is needed only for what is left.
34. **low** The region test's switch back can hide its failure.
   `tests/keyboard/test_region_switch.py` switches back with
   `set_standard()` in a `finally`; if that raises, its error replaces the
   test's own assertion, and the rest of the run reads the other standard's
   picture with the session's calibration and bank. Fix: catch the switch
   back's error and report both, and mark the station so later video tests
   skip instead of misreading.
35. **low** The Special IO handlers' own IO reads have no margin probe.
   idread counts the EasyFlash handler's IO2 page; the REU's registers,
   SwiftLink's and the other Special IO handlers answer through their own
   code after `nS_PLAprop`, each a different time into the cycle. The
   firmware's `tools/bench/regsweep.py` (with `regread.a`) reads the chosen
   handler's registers back in a loop while it steps `nS_PLAprop`. Fix: a
   `regread` probe in `treadmill/probes/` on that program, the handler set
   through the Settings driver, swept in `test_cpu_margins.py` for each
   handler a station's machine uses. Since 2026-11-27 `regread` covers the
   REU's registers (`reureadback.a` with `HAMMER`) and `regread-menu` the
   TeensyROM menu's own IO1 handler, both swept there on a TR+. Left:
   SwiftLink, the MIDI handlers and the other Special IO handlers, each a
   register map of its own to read back.
36. **low** MinimalBoot's DMA assert time has no knob. The EasyFlash
   bank-swap pause MinimalBoot runs for large images asserts /DMA at the
   compiled `nS_DMAAssert`, and MinimalBoot's `t` takes no `ta`
   (`Min_SerUSBIO.ino`), so no sweep can reach it. Fix: a `ta` in
   MinimalBoot's `t`, which is a firmware change and the maintainer's
   call; then a swap-pause probe under MinimalBoot.
37. **low** MinimalBoot's `nS_VICStart` is not swept. MinimalBoot's `t`
   takes `tv`, but vicrom is an Ultimax image the main image serves itself,
   so `tests/sweep/test_vic_margins.py` times the main image's VIC cycles
   only. Fix: hand off to MinimalBoot first (idread with its bank-64 chip),
   then launch vicrom from MinimalBoot, which loads 8K-Hi images itself
   (`Min_DriveDirLoad.ino`), and sweep `tv` there with the vicrom probe.
38. **low** `--estimate` counts the tests `-m` and `-k` deselect.
   `pytest_collection_modifyitems()` in `treadmill/pytest_plugin.py` adds up
   the declared durations and clears the list before pytest's own `-m` and
   `-k` deselection runs, so `treadmill run --tests tests/sweep --estimate --
   -m "not alike"` reports 21 tests and about 144 minutes for a selection of
   10 that comes to about 70. Fix: total the estimate in a
   `trylast=True` hook, after deselection.
39. **medium** A high `nS_VICStart` hangs the TeensyROM, and the VIC
   knobs' upper limits stop short of it. On the Kawari C64 (002b) in NTSC,
   a TR+ on main a1dbf5e3 with `Dbg_SerTimChg` and `Dbg_SerDMA`, vicrom
   running, `nS_VICStart` was clean from 85 to 310; at 320 the probe's next
   DMA read of its counters ($0F00) got no reply, and the board answered
   nothing on USB after (the reset rungs, then a forced reflash that found
   no board) until the C64 was power-cycled
   (`reports/20261120-073513-ntsc`). `isrPHI2()` (`ISRs.c`) holds a
   VIC-cycle drive until `nS_VICDHold` (365) whatever `nS_VICStart` is, so
   the later sample alone should not end the interrupt later;
   `Common_Defs.h` says a higher `nS_VICDHold` breaks Ultimax cartridges on
   NTSC, which may be the same failure. Until this is settled,
   `treadmill/knobs.py` caps `nS_VICStart` at 310 and `nS_VICDHold` at its
   default, so its sweep goes down only. Fix: reproduce attended (each hang
   needs a power cycle), on a build with `DbgSignalIsrPHI2` and a scope, to
   see whether the interrupt overruns the next Phi2 rise or the DMA read
   path waits with interrupts off; step without DMA reads (the border's
   step on video) to tell the two apart; then set both caps from what it
   shows, per standard if PAL has more room. A station without power
   control cannot recover from such a hang: the run ends there.
40. **closed 2026-11-21, with krread's counts read by video.** The check
   ran (`scripts/2026-11-20-ksense-host-dma.py`,
   `scripts/2026-11-20-kr-host-dma-basic.py`, Kawari C64 002b, main
   a1dbf5e3) and the answer is wider than the DMA sense, so it goes to the
   firmware: host DMA reads or writes while a program runs under Kernal
   Replace corrupt the program's RAM bit by bit, under either sense, and
   `10 A=A+1:GOTO 10` stops within seconds to a minute at about 40 accesses
   a second; Kernal Replace off, or on with no DMA, or on with USB traffic
   and no DMA, ran clean. Separately, a write to $01 while a host access
   holds the line is not sensed (`KDS_Begin` keeps the last verdict), about
   one wrong half-pass of krread per three accesses. A build with PR #106
   (the release past a snooped bus) still crashed the BASIC loop under both
   senses (2026-11-21). krread now shows its counts
   on the top row and the probe reads them by video, so the suite sends no
   DMA while krread runs. The item as it was: Host writes into the C64's
   memory may go astray under Kernal
   Replace's DMA sense. On the Kawari C64 (002b) in NTSC, a TR+ on main
   a1dbf5e3, `KSenseMode` 2, krread with a hold handshake (the host wrote a
   flag by DMA before and after each counter read, the loop waited between
   passes while it was set) gave counts no loop could make: 30550 first-read
   misses in 369 passes, at most one each, and 369 passes in 2 s where Skoe
   made about 2344, as if it sat held (`reports/20261120-094916-ntsc`). The
   same probe reading its counters without writing had been clean from 55 to
   384 an hour before. `KDS_Begin` (`IOH_KernalReplace.c`) defers to another
   DMA user that already holds the line, but nothing shown here keeps a
   remote write from starting while a sense's own DMA cycle is in flight,
   and a remote write is what the TeensyROM Suite does to a running C128
   program. krread no longer writes into its loop. Fix: an exec script that
   runs krread under each sense and, beside it, writes and reads back a
   pattern in a free page by DMA, counting mismatches; if the DMA sense's
   count is not zero, it goes to the firmware with that script.
43. **closed 2026-11-27, with the stopped walk's record.** A sweep lost its
   whole record when a probe's own recovery failed. After a hang, `ReuLoopProbe.sample()` (`treadmill/probes/reuloop.py`)
   resets at the defaults and waits 60 s for the menu. On the C128 Marco1
   (2026-11-21) the REU loop with sprites hung at `nS_DMABAWait` 180, the
   menu was still booting at 60 s, and the `LinkError` went up through
   `Sweep.run()` (`treadmill/sweeps.py`): the test ended with no
   margins.json, though the walk had found 190 clean and 180 failing. The
   next test's setup reset the machine without trouble. Fix: the probe's
   recovery goes through the station ladder (another reset) before it
   gives up, and `Sweep.run()` writes the record it has, with that edge
   open, when a probe raises. idread's relaunch also ran at the failing
   value, so it hung again (`nS_PLAprop` with `nS_RWnReady` at 0, the 250425
   C64 with a Kawari, 2026-11-25). Now reuloop's and krread's relaunch falls
   to the ladder when the menu is late (`relaunch_reset`), idread's goes
   through the defaults as vicrom's and game's do, and `Sweep.run()` keeps
   the walked points, marks the unfinished side `open` and returns the
   record with `stopped`, which the margin tests and `treadmill sweep` write
   and then fail.
44. **medium** A noise-only failure becomes an edge on one sighting. A walk
   stops at its first failure, so one disturbed stretch of frames ends it.
   On the C64C #24 (2026-11-21) run 1's four noise-only DMA edges (one large
   event each, 11,717 to 324,241 pixels over the limit, the next value
   inward clean) did not recur in run 2 at the same values. On the C128
   Marco1 the same day a noise-only edge repeated at one value in all three
   passes (`nS_DMADataHold` 429), so some are real. On Marco1 on 2026-11-22
   the point straight after a REU-loop hang and its relaunch failed on
   noise alone twice in one pass (`nS_DMABAWait` 215 and 85, 530,000 to
   580,000 pixels, nearly the whole picture), where the other two passes
   were clean from 60 to 400: the relaunched program had likely not
   settled. Fix: sample a point whose only failure is the noise probe once
   more before the walk stops there, and fail it only if the repeat fails
   too.
45. **closed 2026-11-27, with vicrom's steady pixels and percentile.**
   vicrom now leaves out the pixels that move at the defaults, judges a
   sample by its 95th-percentile frame, and sets its limit from the
   baseline's spread; the record keeps every sample's count. The item as it
   was: vicrom's baseline is the worst frame at the defaults.
   `VicRomProbe` (`treadmill/probes/vicrom.py`) takes the frame of its
   baseline dwell that differs most from the reference, so one disturbed
   frame raises the limit for the whole sweep. On 2026-11-21 the baselines
   were 52,491 to 83,073 pixels on C64 #14 and the C64C #24 and 115,476 to
   120,561 on the C128 Marco1, which puts the limit at 157,000 to 362,000;
   Marco1's `nS_VICStart` 80 cleared it by 2%. Fix: look at the baseline
   frames to see what differs at the defaults, then judge by a high
   percentile of the frames rather than the worst, or mask what moves.
46. **closed 2026-12-13, not exposed on either control host.** The fix, a
   thread that resets the idle timers once a minute while the screen-on
   hold lasts (`treadmill/awake.py`, since 2026-11-25), never ran past a
   display timeout on a host with Modern Standby, and no run will test it.
   The host that now runs the stations has no Modern Standby
   (`powercfg /a` lists Standby (S0 Low Power Idle) as unsupported) and
   never sleeps on AC, and the laptop where the failure was seen now sets
   the display timeout and sleep on AC to never. A control host with
   Modern Standby and a display timeout shorter than a run would reopen
   it. The item as it was: The screen-on hold once failed to
   keep the laptop out of Modern Standby. Since 2026-11-25 a thread also
   resets the idle timers once a minute while the hold lasts
   (`treadmill/awake.py`), the fix below that depends on neither question;
   no run longer than the display timeout has confirmed it yet. The rest
   is as found. With `treadmill run` holding `ES_DISPLAY_REQUIRED`
   (`treadmill/awake.py`), the C128 Marco1's first run went 95 minutes on
   2026-11-21 without a standby, but its second run, started two minutes
   after the first ended, went into Modern Standby 15 minutes in, at
   20:08. USB dropped, and the run lost its station when the laptop woke
   at 20:26 (42). Windows gives the reason as SC_MONITORPOWER, but it gave
   the same at 14:41 with no run going and at 16:59 during the C64C #24's
   run, before the hold existed: on this laptop that is the ordinary
   display timeout (60 minutes on AC). Presence sensing is off, and the run
   logged no refusal from Windows. What ended the hold is not known. Fix:
   during a run, check that the hold shows in `powercfg /requests`
   (elevated), and try whether a hold taken after the machine has been
   idle past the timeout still counts; a thread that calls
   `SetThreadExecutionState(ES_DISPLAY_REQUIRED)` every minute resets the
   idle timer and would not depend on either.
49. **closed 2026-11-27, with the stall rule and the check after every walk.**
   A REU loop sample with every round bad, or rounds at over 1.5 times the
   rate counted at the defaults, is resampled after a relaunch there; a
   sample under 60 % of that rate fails as a collapse; the default is
   probed after every walk; and a margin test fails when any pass fails at
   the default. The item as it was: A REU loop that fails every round is
   never relaunched. `ReuLoopProbe` (`treadmill/probes/reuloop.py`) relaunches the loop only
   after a hang. On the C128 Marco1 on 2026-11-22, `nS_DMASetup` 490 left
   the loop running with every round bad (2,713 of 2,713, twice the normal
   round rate), and it stayed that way at every later point, the default
   460 included, while zpattern read clean. Passes 2 and 3 found false
   edges at 455 and 485, the record says the default failed, and the test
   passed. In the same run the loop reported 65,477 rounds, none bad, at
   `nS_DMADataHold` 434 (normal is about 1,450). Fix: take every round bad,
   or a round count far from the baseline's, as a broken loop: relaunch at
   the defaults and sample the point again; and fail the test when a pass
   fails at the default.
50. **medium** The ASID stream test checks the pairs, not when they
   arrive. `asidlog.a` stores each pair's two bytes and nothing else,
   `test_asid_stream.py` compares content and order (`compare_pairs` in
   `treadmill/asid.py`), and `asid.json` gives each phase's average rate
   only. A firmware change that delays or bunches frames without
   corrupting them passes, though a listener hears it as tempo wobble.
   Raised with PR #109's bench run, where the byte check was the one that
   mattered: its window adds under a microsecond per USB register access.
   Fix: have the logger stamp pairs from a free-running timer the player
   does not program (a CIA timer; check the player's setup). A stamp on
   every pair halves the ring to 6,144 pairs, so either read it more often
   or stamp only the pair that starts a frame (register 0, $80). Stamp the
   host's sends too, since the Windows timer adds its own jitter. Report
   each paced frame's interval against the frame period (spread, worst
   lateness) and, in the fast phase, the longest gap between pairs, with
   thresholds from runs of one build against itself.
52. **medium** The menu probe fails a point on a cell the video only read
   as unsure. `MenuProbe.sample()` (`treadmill/probes/menu.py`) counts every
   cell that differs from the golden, and a cell below the confidence floor
   reads as `?` (`UNSURE` in `treadmill/observe/channels.py`). On a plain TR
   in C64 #14 on 2026-11-24 the main-image sweeps of `test_cpu_margins.py`
   stopped on one unsure cell in one sample of three (`?ir` for `Dir`,
   `TeensyR?M`): `nS_PLAprop` "failed" at 165 where a scan later found it
   clean to 210, so every edge was set by the picture. A late byte reads as
   a confidently wrong letter on every sample instead (`Featuwed`, `r` read
   as `w`, at the real edge). With unsure cells left out for that run (a
   local change, reverted), the same sweeps gave edges that matched the
   MinimalBoot idread ones. Fix: count only cells read confidently wrong,
   and report the unsure ones in the sample's note; keep the golden's own
   `?` wildcards as they are.
53. **closed 2026-11-25, with the check after a failed walk.** A sweep
   whose walk failed anywhere now puts the defaults back and probes the
   default once more (`Sweep._after_walk()` in `treadmill/sweeps.py`); a
   failure there restarts the Teensy through the ladder's USB reboot
   (`Board.restart_teensy()`), sets the probes up again and checks once
   more, and the record keeps what happened (`after_walk`). A margin test
   whose default still fails afterwards fails, and a run that does not
   know the board's hex has no restart and says so. Since 2026-11-27 the
   menu probe (`leaves_state`) also has the default checked, and the
   Teensy restarted if it fails, before each point that follows a failed
   one, so a garbled menu no longer fails the values probed after it
   (`default_checks` in the record). The item as it was: A
   sweep past an IO1 edge can leave the TeensyROM's state bad for the rest
   of the run. On the plain TR in C64 #14 on 2026-11-24,
   `nS_PLAprop` 215 and 220 (main image, menu probe) garbled the menu's
   banner, `Src:` row and F-key legend, which the Teensy composes and the
   menu reads over IO1, and they stayed garbled across C64 resets with the
   knobs back at their defaults: the next three cases (`nS_DataSetup`,
   `nS_DataHold`, `nS_MaxAdj`) failed at their defaults, 61 or 62 cells
   each. A flash (a Teensy restart) cleared it, and the rerun was clean.
   `Sweep.run()` restores the knobs (`td`) but not the Teensy's own state.
   Fix: after a sweep whose walk failed, check the probe at the defaults;
   if it fails there, restart the Teensy (the ladder's USB reboot rung) and
   check again before the next case, and record that it was needed.
54. **low** The game probe copies vicrom's picture helpers.
   `GameProbe` (`treadmill/probes/game.py`) repeats `VicRomProbe`'s
   text-area crop (`_text`), frame grabbing (`_frames`) and noise limit
   (`limit`, the noise probe's `FACTOR` and `FLOOR`) line for line, so a
   change to how vicrom judges a picture misses the game probe. Item 45's
   did: vicrom judges steady pixels at a percentile against the baseline's
   spread, and the game still judges its worst frame by the noise rule.
   Fix: one helper both probes call, in `vicrom.py` or a small picture
   module beside the probes.
55. **low** A sweep re-sends every `--set` knob at every point.
   `Sweep.setting_for()` (`treadmill/sweeps.py`) puts the knobs `--set`
   holds into each point's setting, and `apply()` sends a `t` command for
   each one every time, though their values never change: about 0.6 s a
   knob a point with the fixed drain (item 4), some 25 s over a 40-point
   sweep with one knob set. Fix: `apply()` skips a letter whose last listed
   value (`_now`) already holds it, and still checks the reply's listing
   for every letter of the setting.
59. **high** vicrom-high silences a TR+ at the default `nS_VICDHold`. Once
   `vicrom-high.crt` is launched (an 8K Ultimax image, which the firmware
   runs with its VIC-cycle emulation on; under the station's Special IO
   handler or with Special IO at None alike), the TeensyROM answers nothing
   on USB: not the probe's DMA read of its ready byte, not a `t` knob
   command, not a ping sent after 3 s with nothing before it. It prints
   nothing after `Resetting C64`, keeps serving the cartridge (the picture
   stays right and the border steps), and only a power cycle brings it
   back. vicrom and vicrom-cpu, the same C64 code without `HIGH`, run with
   the board answering throughout, so the trigger is the VIC fetching the
   screen matrix and the sprites from ROMH. It depends on how long the
   firmware holds a VIC cycle's data: with `nS_VICDHold` set at the menu
   before the launch, the board answered (with `Busy!`, and its DMA reads
   worked) up to 355 in PAL and up to 305 in NTSC; NTSC 320 answered one
   ping and then went silent, and NTSC 335 and the default 365 in both
   standards were silent (Kawari C64 with a TR+, main `88f5c805` with
   `Dbg_SerTimChg`, 2026-11-25). The threshold moves with the cycle length,
   as if `isrPHI2`, which with the VIC-cycle emulation on runs until that
   hold ends, leaves too little of each cycle for the USB interrupt. The
   fault is the firmware's. Until it is fixed, a sweep holds `nS_VICDHold`
   at 280 while vicrom-high runs (the probe's `pins`, which no `td` drops
   until the probe has stopped) and refuses to sweep that knob with it, and
   a soak at a release's values fails it on a TR+, which is the right
   verdict but loses the board: the ladder needs its power rung to go on
   (item 57).
60. **medium** The game probe cannot judge Jupiter Lander yet. The
   cartridge shows its title for about 8 s and then its instructions page;
   with the default `--game-settle` of 8 s the 5 s learn spans the change
   and masks 92.5 % of the picture. With 14 s it learns the instructions
   page, which shows the ship sprite, and masks 33 % with a baseline of 22
   pixels; Radar Rat Race masks 16.8 % at the default (Kawari C64, NTSC,
   2026-11-25). A sweep at the 14 s settle then failed `nS_VICStart` at 230
   and up and `nS_VICDHold` at 315 and down, where vicrom is clean (85-310,
   250-370), and the picture at 240 and 260 is the default's: the page's
   own slower changes ("F1-FIRE" changing color, "PUSH (F1) TO START"
   blinking, the lander's flame) were not in the 5 s learn. A 15 s learn
   ran into the attract cycle's next screen and masked 98.5 %, which fails
   nothing. Its `nS_RWnReady` sweep failed at the default. Fix: start play
   with `--game-keys` and learn in play, or a learn window placed inside
   one page; a small table of known games with their settle and keys, or a
   learn that starts once the picture stops changing wholesale.
61. **low** `--estimate` ignores `--soak`. The soak tests declare their
   duration for the default 10 minutes, so `--estimate` on the six soaks
   with `--soak 1` said about 60 minutes. Fix: the declared duration
   follows `--soak`.
62. **low** `test_krread_keeps_the_first_read_apart_from_the_verdict`
   (`selftest/test_probes.py`) fails in its setup now and then: "krread is
   not counting on the C64's top row", the fake's top row read as its
   counts run into the menu's banner. On `8bf1a1c` it passed once and
   failed twice in three runs on 2026-11-25, each failure in about 20 s,
   while a margin run was loading the host. Fix: find what the probe's
   first screen read races with in the fake (the program's first draw, or
   the menu's last), and wait for that instead of the time it takes.
68. **low** The stall rule lives in each probe. Six probes (idread, the
   REU loop and cpuwatch, the two in `treadmill/probes/regread.py`, vicrom
   and krread) each take their rate at the defaults in their setup, call
   `stalled()` and `with_stall()` from `treadmill/sweeps.py`, and keep a
   `_stalled` flag of their own for the relaunch; a seventh that leaves one
   out passes a C64 that hung partway. Fix: a probe reports its progress
   and its rate with the sample, and `Sweep.probe_at()` applies the rule.
69. **low** The regread probes repeat the REU loop's skeleton.
   `RegReadProbe` and `MenuReadProbe` in `treadmill/probes/regread.py` copy
   `ReuLoopProbe`'s launch and ready poll, its counter deltas modulo 16
   bits, the relaunch after a stall and the teardown by reset. Fix: one
   base for the probes that count on the C64 and read their counters by
   DMA.
70. **low** compare's estimate for a probe sweep predates one grain for
   both builds. `SWEEP_MIN` (3 minutes) in `treadmill/compare.py` is the
   longest probe sweep timed on two C64s, the base's at 1 ns with one
   sample a point and the tip's at 2 ns with three; both builds' sweeps now
   bisect to `--fine` with three, and no run has timed that yet. Fix: set
   it from the first compare at the new grain.
71. **low** A companion's last read can replace the workload probe's own
   error. `Sweep.probe_at()` (`treadmill/sweeps.py`) ends each companion in
   a `finally`, and `DblSampleProbe.end()` (`treadmill/probes/dblsample.py`)
   sends `tq` there. When the workload probe raised because the board left
   USB, the `tq` on the dead link raises a link error of its own, and the
   caller sees that one, with the first only as its context: the run's
   record and the recovery ladder go by the wrong error. No measurement is
   taken either way. Fix: `probe_at()` keeps the first error, and a
   companion's failure in the clean-up rides along as a note.
72. **low** dblsample is not told which knobs a sweep holds. The firmware
   reads the address a second time right after the selects, at
   `nS_PLAprop`, so an `nS_RWnReady` sweep with `nS_PLAprop` set below its
   default (`--set nS_PLAprop=100`) compares two reads that both come
   before the address settles: nothing differs, and the sweep records a
   clean edge. A sweep that leaves `nS_PLAprop` at its default is not
   affected. Fix: the sweep hands its held knobs to its probes, and
   dblsample refuses an `nS_RWnReady` sweep with `nS_PLAprop` held off its
   default.
73. **low** dblsample's failures can exceed its samples. For `nS_RWnReady`
   `DblSampleProbe.end()` (`treadmill/probes/dblsample.py`) adds the address
   count and the select count over one denominator, the select compare's
   cycles, and the firmware compares the address on more cycles than that:
   under a game cartridge the select compare runs on about 6 % of them. A
   point past an address edge then records a rate above 1. Nothing acts on
   the rate. Fix: the firmware prints the cycles its address compare ran
   on, and each count is taken over its own.
74. **low** The fake board has no floor under its address read.
   `FakeBoard._dbl_counts()` (`selftest/fake_board.py`) puts the select
   read `DBL_READ_GAP` after `nS_RWnReady` all the way to 0, where the
   firmware's address read cannot land before `isrPHI2`'s entry code has
   run, about 55 ns. A fake `nS_PLAprop` sweep with `nS_RWnReady` held at 0
   can find an edge between 35 and 90 that no board has. No self-test sets
   one there. Fix: the fake's address read lands at 55 at the earliest.
75. **low** `nS_PLAprop`'s lower limit ignores the code between the reads.
   `limits()` (`treadmill/knobs.py`) lets `nS_PLAprop` walk down to
   `nS_RWnReady`, but the select read lands about 35 ns after the address
   read at the earliest, so every value below that reads at the same
   moment and a down sweep spends its last points on one. Fix: the floor
   is `nS_RWnReady` plus the gap, once the gap is measured on a build.
76. **medium** reuloop-ff00's read-back has never failed on hardware. The
   probe (`treadmill/probes/reuloop.py`) reads back the $FF00 write that
   starts each transfer, the one write an early `/DMA` can spoil, but the
   first machine tried was clean at every `nS_DMAAssert` down to 0, and the
   only failing case is the fake board's. Until a spoiled write is seen,
   "clean to 0" under it says no failure was seen, not that one would be.
   Fix: a debug firmware build that asserts `/DMA` before Phi2 falls, to
   show the count moves.
77. **low** reuloop-ff00 reads its two counters apart. `ReuFf00Probe._take()`
   takes the rounds and the wrong $FF00 writes in two DMA reads, a few
   starts apart at about 600 a second, so a sample's wrong writes can
   include one whose round it did not count. Fix: one read of $C110-$C117.
79. **closed 2026-12-14, with the viccol probe.** On the Kawari C64's TR+,
   registry 002b (PAL, cold), the registers answered the cartridge's
   self-check, `viccol` was clean at `nS_VICStart` 220 and 140 and counted
   a collision in every frame at 125, and `viccol-high` ran clean at the
   default with the board still answering; then the review and the full
   suite. The item as it was: The sprite-collision probe has never run on
   a board. A `viccol` probe has the C64 count the frames in which $D01E
   or $D01F shows a collision: complementary sprite pairs over blank
   characters collide only when the VIC fetches a wrong byte, so the count
   reads a wrong VIC fetch exactly, with no video. `viccol` takes its
   charset from ROMH; `viccol-high` takes the screen and the sprites from
   ROMH too and pins `nS_VICDHold` at 280. Its counters are read by DMA,
   so it needs a TR+. It passes its self-tests on the fake board and is
   not merged until a board shows the registers behave as it assumes;
   `viccol-high` may silence a TR+ as vicrom-high does (59). The released
   `nS_VICStart` and `nS_RWnReady` were settled without it. Fix: rebase it
   onto main, check the registers on one TR+, then one review and the full
   suite.
80. **closed 2026-12-04, with the hang's clock started where the first
   read ends.** The fake's partway hang starts its clock at the
   `faults["hang_from_count"]`th count past the value (`FakeBoard.until()`
   in `selftest/fake_board.py`), and the krread test starts it at the
   second frame, where the probe's first read ends, so a slow read on a
   busy host no longer lands after the hang. The item as it was: A krread
   self-test fails when the host is busy.
   `test_a_krread_that_stops_partway_fails_as_a_collapse`
   (`selftest/test_probes.py`) has the fake C64 hang 0.6 s after the probe
   first counts it past the value, and expects passes before the hang. The
   probe's first read takes two frames of the fake's screen that agree; on a
   loaded host those take longer than 0.6 s, so the read ends after the
   hang, the sample counts no passes and says "the C64 hung", and the test
   fails though the probe did what it should. It failed that way on main
   and two earlier commits on 2026-12-03 and passed the day before. Fix: a
   hang time the two-frame read cannot overrun, or the fake's clock started
   from the read's last frame.
83. **medium** Generic cartridges launch beside whatever Special IO the
   station has saved. A CRT of hardware type 0 has no IO handler of its
   own, so the TeensyROM loads the saved Special IO setting beside it
   (General_Usage.md, "Selecting and associating Special IO"). The game
   probe (`treadmill/probes/game.py`) and vicrom (`vicrom.a`, an 8K
   Ultimax image) launch such cartridges, and `treadmill sweep` sets
   Special IO only for the REU probes and krread (`treadmill/cli.py`). On
   a C128 in 64 mode (NTSC, 2026-12-07) Jupiter Lander ran with the 512KB
   REU beside it in every sample of a boot hang after a TR reset, on 0.9
   and the 0.9.1 beta, from a setting not chosen for the test, so the game
   alone was never tested; the station's earlier vicrom runs may carry an
   REU too. Fix: the game probe, vicrom and the scripts that launch a game
   set Special IO to None through `Settings.special_io("None")`, as
   `scripts/2026-11-20-ksense-host-dma.py` does, and the record carries
   the Special IO a launch ran with.
86. **low** A run's progress lines stay inside pytest. The plugin's
   `_log()` (`treadmill/pytest_plugin.py`) prints, and the child pytest
   that `run_tests()` (`treadmill/driver.py`) starts captures what a
   fixture prints, so the `[firmware]` and `[video]` lines (the build, the
   flash, the capture opening) never reach the run's output. Under
   `run --json` on 2026-12-13 the log held only pytest's progress, so a
   check meant to start while the capture was open (a remote desktop
   connect during screen reads) was cued after the run instead. Fix:
   write those lines through pytest's terminal reporter, or start the
   child with `--capture=tee-sys`.
87. **low** A compare's steps wait out 30 minutes, not its `--warmup`. A
   compare hands its steps the warm-up through `TREADMILL_WARMUP`
   (`warmup.hand_on`), but `Warmup.record()` carries only `powered_since`
   and `how`, and a step's `warmup.from_env()` works the wait out again
   with its own `--warmup`, which the compare does not pass (default 30).
   So `compare --warmup 20` waits to minute 20, then its first run or sweep
   step waits again until minute 30 (`treadmill/warmup.py`, `treadmill/cli.py`).
   Fix: the record carries the minutes, and `from_env()` uses them.
88. **low** `treadmill/knobs.py` keeps PR #121's defaults. TeensyROM 0.9.1
   sets `nS_RWnReady` 135, `nS_PLAprop` 178 and `nS_VICStart` 220, which
   `docs/knobs.md` lists; `knobs.py` keeps 143, 150 and 215, and its
   docstring still says main converts every pass. On a board a sweep and a
   survey take the listing after `td`, and the margin map's cycle chart
   uses them only for a knob with no record; the fake board reads them, so
   its windows sit where #121's defaults put them. With the
   release values in `knobs.py` on 2026-12-13, 17 of the fast tests failed
   (`test_sweeps` 14, `test_knobs` 1, `test_dblsample` 2), some by the fake
   board's behavior around the new defaults, not only their numbers; the
   probe and offline tests were not tried. Fix: move the three defaults,
   the fake's windows with them, and the tests.
89. **medium** A C64 reset does not take the menu to the Teensy Mem root.
   On a station that cannot press keys, `MenuDriver.ensure_root()`
   (`treadmill/c64/menu.py`) resets the C64 and waits for the Teensy Mem
   root, but the firmware's reset command brings the menu back in the
   directory it was in: it goes to the root only after a remote launch
   (`Source/Teensy/Teensy.ino` in TeensyROM), a source key or a Teensy
   start. So a keyless station whose menu was left in a subfolder waits
   out "the Teensy Mem root after a reset" and fails; the Settings driver,
   the manufacturing test and `tests/menu/test_item_types.py` call it. The
   fake menu's `reset()` (`selftest/fake_menu.py`) puts the path at "/"
   every time, so no self-test sees it, and the same fake hid the menu-dma
   probe's start from a subfolder until 2b090de. Fix: the fake's reset
   keeps the source and the path unless the last launch was remote, and
   `ensure_root()` without keys reaches the root by a remote launch and a
   reset, or refuses with the directory it found, as the menu probe does.
90. **medium** A menu page can read without a file it lists.
   `MenuDriver.find()` (`treadmill/c64/menu.py`) pages with CRSR RIGHT,
   takes the next page once two reads agree on its page number, and looks
   for the name among the rows read. On 2026-12-15 `Settings.kernal_file()`
   put back `SD://treadmill/krprobe.bin` after the fkey-vector test on a
   C128 in 64 mode (#29, NTSC, TR+ on 0.9.1): `find()` paged all three
   pages of `//treadmill` and raised "'krprobe.bin' is not in //treadmill
   (3 page(s))", while the run's frames show the file as the highlighted
   first row of page 3. The test's own checks had passed; it failed in the
   teardown, and the Kernal file stayed on the test's image. Two readings
   fit, and the run's downscaled frames cannot tell them apart: the page
   was taken while the menu still drew it (the legend first, then the
   rows), or the highlighted row read under the confidence floor. Fix:
   `find()`'s error carries the rows each page read, so the next miss says
   which; then the fix that reading calls for.
91. **closed 2026-12-19, as a duplicate of 85.** A run that builds its
   firmware aborts on a station whose mains are latched off; 85 now
   carries its run on the NTSC C64 #14 and its finding that switching the
   mains on 2 s before the run does not get past it.
92. **medium** viccol fails a value on one stray frame, and real VIC-IIs
   give one. `VicColProbe.sample()` (`treadmill/probes/viccol.py`) counts
   the frames with a collision over its dwell, and the sweep fails the
   value when that count is above 0. On the C128 #29 (NTSC, 64 mode) and
   the C64 #14 (NTSC), a TR+ on TeensyROM 0.9.1 with `Dbg_SerTimChg` and
   `Dbg_SerDMA`, a sample now and then counts one bad frame at any value,
   the default included. At `nS_VICStart` 220 on #29, 2 of 20 one-second
   samples and 1 of 6 ten-second samples counted a frame, one each time:
   the rate goes with the samples, not with the frames counted. Some of
   those frames show all eight sprites against the background at once. So
   the survey's `v-viccol` and `i-viccol` steps record edges a few ns
   either side of the default (#14's `nS_VICStart` 218 and 222), or fail
   at the default itself, and the walk's closing check at the default
   fails and restarts the Teensy. `margins svg` draws a machine's row from
   the tightest end any of its probes found (`treadmill/report/margin_map.py`),
   so those ends stand over vicrom's (#14: 173 and 287). `margins suggest`
   takes viccol records in as well (`suggest()` in `treadmill/margins.py`):
   on 0.9.1's records it offers #14 `nS_VICStart = { up = 220, down = 220 }`,
   a floor at the default that holds nothing, and `nS_VICDHold` down floors
   of 360 on #29 and 312 on #14, where vicrom was clean to 250. On the Kawari
   C64 002b a real edge counted a collision in every frame (`nS_VICStart`
   125). The cause is not known; the probe reads its counters by DMA at
   each end of a sample, which fits a once-a-sample fault. Fix: find what
   puts the frame there (samples with no DMA read between two counter
   reads, or reads timed away from the sprite fetches); until then, fail a
   value only when most of its frames collide, or sample a one-frame
   failure again, and leave viccol records out of the charts and of
   `suggest`.

93. **medium** krread's KERNAL read can catch the menu's SID tune
   instead. `sweep --probe krread` (`treadmill/cli.py`, the survey's
   `a-krread` step), `test_kernal_margins.py` and `test_dma_margins.py`
   read $E000-$FFFF by DMA with the board at its menu and hand the bytes
   to `probe_kernal()` (`treadmill/probes/krread.py`) as the machine's
   KERNAL. The TR menu keeps its background SID under the KERNAL, its
   player at $E000, and plays it from there with the KERNAL banked out, so
   a read that lands while it plays returns the tune. On the C128 Marco1
   (NTSC, 64 mode), a TR+ on TeensyROM 0.9.1 with `Dbg_SerTimChg` and
   `Dbg_SerDMA`, the `a-krread` step stopped on 2026-12-17 with "the
   KERNAL has no run of one byte 16 long to mark (the longest is 10)": the
   8 KB in its serial log are the tune (a jump table at $E000, the
   composer's name in its data). The kernal step's read on the same
   machine four hours later found the KERNAL and ran. A read of the tune
   with a long enough run in it would be served as the probe KERNAL. Fix:
   check that the read is a KERNAL (its vectors at $FFFA-$FFFF point into
   $E000-$FFFF) and read again if not, in one helper the three readers
   share.

94. **medium** A one-edge sweep runs one pass whatever `--passes` says,
   and its record says it ran them all. `Sweep.run()`
   (`treadmill/sweeps.py`) repeats the walk once a pass for `--both`, a
   grid and a scan, but a one-edge walk calls `search()` once, as pass 1.
   The record still stores `passes` as asked and its summary line says
   "N pass(es)"; `edge_of()` compares the passes its points carry, so with
   one there is nothing to compare and no drift line is printed. The
   `--passes` help says it repeats the search, and no self-test runs a
   one-edge walk with more than one pass. On the C128 Marco1 on
   2026-12-17, a one-edge `sweep w` up from `nS_DMADataHold`'s default
   with three probes and `--passes 2` probed 9 values, all pass 1, and its
   `margins.json` says `"passes": 2`: read as written, it is an edge that
   held over two passes without drifting. Fix: run the one-edge search
   once a pass, giving `walk_at()` the pass number, as the other modes do.

95. **closed 2026-12-19, with the settled Special IO read.** The
   Settings driver took the TeensyROM page as drawn once its "Special IO:"
   label showed, but the menu prints its labels first and Special IO's name
   only after asking the firmware for the Kernal and REU file names, and
   `a` prints each name over the last a character at a time
   (`Pg_TRSettings.asm`). One read could catch '' or half of each name, so
   putting back '' raised after a test's checks had run (the cpu, dma,
   kernal, soak and fkey-vector tests, and `treadmill sweep` before its
   record), and a step could stop one past the setting it logged. On the
   C64C #24 (PAL, TR+ on 0.9.1) every Special IO change in the 2026-12-18
   survey read '', and its kernal step ran krread under the Debug handler
   while its log named Kernal Replace. `kernal_file_now()` had the same
   race, unseen. `open()` and each step now take a name only once two
   reads in a row agree on it and it is neither empty nor the name a step
   left, and the fake menu draws the page in those stages; without the fix
   all three Settings self-tests fail on it. On firmware 0.9.1 the
   fkey-vector test then passed on the C64C #24, each case launching under
   the handler it set. Item 90 may be the same race in `find()`; it stays
   open.

96. **closed 2026-12-19, with the reads counted against the values
   written.** regread counted every read wrong when a register's first
   read-back was a bad read: with `HAMMER`, `reureadback.a` kept what each
   register first read back (zero page $F7-$FD) as the value every later
   read was compared with, and `RegReadProbe.setup()`
   (`treadmill/probes/regread.py`) refused when more than half the reads at
   the defaults came back wrong, asking "is Special IO set to an REU?". On
   the C64 #14 (NTSC, TR+) running a Multi IO prototype (ce4f078d on
   wesbiggs/TeensyROM's proto/combined-special-io), with TDrive's KERNAL
   and the REU on, regread's setup counted every read wrong in two runs on
   2026-12-19 (9056 and 9051 reads), while the program's histogram showed
   $DF02 reading its written $A5 on about 73% of first reads. The loop now
   compares each register with the value written, which TeensyROM's REU
   returns for all seven (`IOH_REU.c`, on main and on that build) and
   SwiftLink for its two, kept in zero page for the 9-cycle read, and keeps
   the first read-back at $C148 for the record (`first_read`), where a
   return to the menu leaves it. The setup of regread and swiftread refuses
   only where most reads are wrong twice, open bus with nothing serving the
   registers: a read right on its second try is the handler answering late,
   so a default where many are starts. A walk still stops at the first
   value that fails, so the edge below a failing default is found by
   walking up to it, `--from N --to d`; the default fails its check after
   the walk as well, and the Teensy is restarted once. Against the old
   program and setup the new self-tests fail on the first read-back and on
   the refusal.

97. **closed 2026-12-19, with every read of an attempt counted and each
   point keeping its counts.** regread and swiftread counted a register
   read as right only inside a clean pass: `RegReadProbe.delta()` took the
   reads as rounds × 256 × the registers, plus the wrong ones. An attempt
   reads the registers in turn and ends at its first wrong read, so the
   right reads before it went uncounted, and a clean pass counted only once
   its round of 256 was complete. On the C64 #14 (NTSC, TR+) under the
   Multi IO build of item 96, with TDrive's KERNAL and the REU on, a sweep
   counted 26997 of 26997 reads wrong, where each register's own share,
   from its counters read during the run, was 40-87%. Setup's open-bus
   rule, wrong twice on more than half the reads, then came to more misses
   wrong twice than late, and refused a run with 3266 of 9042 misses late
   as open bus. And the check at the default after a walk launches the
   program again, so its histogram and first read-backs, read after the
   sweep, were the check's. Each register's reads are now the clean passes,
   rounds × 256 plus the pass toward the next (zero page $FE), and every
   miss at it or at a register after it; setup compares the wrong-twice
   reads with all of them; and each sample keeps each register's reads,
   late and twice counts and wrong values (the histogram, read in the same
   DMA read as the misses) in its point's `measures`, with its launch's
   first read-backs. Pass and fail, any wrong read, and the edges are
   unchanged. Against the old counting the new self-tests fail: 4453 of
   4453 reads wrong where each read was 60% wrong, a refusal at a default
   where most misses were wrong twice, and no counts in the points.

98. **low** By video the menu walk never enters a page's top entry.
   `MenuWalk._enterable()` (`treadmill/menuwalk.py`) leaves out the first
   entry when `_by_video()`, a work-around for item 9: every listing is
   read with the selection on its top entry, drawn reversed, and a reversed
   "_" read as a space, so on 2026-12-17 a walk on a TR+ in the C64 002b
   with DMA masked (firmware 0.9.1) learned " Firmware" from the SD root's
   highlight bar and stopped when the path row it landed on read
   "_Firmware". Item 9 is closed, but no walk by video has entered a top
   entry since, so nothing shows that a name read from the reversed row
   matches the path row, and a walk by video never enters a directory
   listed first on its page. Fix: drop the skip, make
   `test_by_video_a_walk_never_enters_the_selected_top_entry` a test that
   a walk by video enters it, and run test 12's walk by video on the 002b
   with DMA masked, whose SD root starts with "_Firmware".

99. **medium** `margins svg` draws one probe's clean stop in place of
   another probe's failure edge. `_side()` in
   `treadmill/report/margin_map.py` takes the tightest end any probe set
   reached on a side, and a walk that ran clean to its own stop competes
   there with a found edge; where the stop is tighter, the row shows the
   stop and the edge is not drawn. The shared row in `_machine_rows()`
   picks the same way. On the v0.9.1 survey records,
   `treadmill margins svg --knob nS_PLAprop --commit 27c53ace --release
   nS_PLAprop=178` drew the C64 002b's NTSC row's upper end as
   regread-jobs' clean stop at 230, while regread-menu had found an upper
   edge there, clean to 233 and failing at 235. The end drawn is never
   looser than the edge it hides, but the chart shows no edge where one
   was found. The other upper edges in those records are the C64 #14's
   (regread-menu 213/215, regread-jobs 214/218, idread 241/243) and the
   002b's on PAL (246/248); the other machines stopped clean between 230
   and 250. Fix: where a side has both a found edge and a clean stop, draw
   the edge, or both, with the stop marked as where the walk ended.
