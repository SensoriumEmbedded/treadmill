"""Soaks: a probe run for minutes at the values the build ships with, every count kept.

A sweep's sample lasts seconds. An acceptance soak runs each probe for ten
minutes or more at the board's own timing values and must find nothing
wrong. The C64-side counters the probes read count rounds or passes in 16
bits: the REU client's wrap about every 460 s at 142 rounds a second, so a
soak that read them only at its start and end would lose whole wraps. A
soak reads them every ``interval`` seconds instead and adds up the
differences, each taken modulo its counter's width, which unwraps them as
long as an interval is shorter than a wrap.

A probe whose counters can be read that way (``counters``, ``workload`` and
``delta``: idread, the REU loop, cpuwatch) is read back to back, each
reading the start of the next interval, so no round goes uncounted. Any
other probe is sampled one interval at a time. A hang is counted, the probe
is relaunched, and the soak goes on to its end. A launch whose program never
comes up gets one more (``sweeps.start``), at the start and at a relaunch.

A companion ``beside`` the probe (isrwait) is begun and ended around each
interval's work; a probe with a ``beside`` of its own (reustream) is given it
instead, to do that around its run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from treadmill.probes import isrwait
from treadmill.sweeps import Probe, Sample, SweepError, start


@dataclass
class Interval:
    at: float                     # seconds into the soak when it ended
    failures: int
    samples: int
    hung: bool = False
    note: str | None = None
    waits: dict | None = None     # isrwait's, when it ran beside the probe

    def to_dict(self) -> dict:
        got = {"at": round(self.at, 1), "failures": self.failures, "samples": self.samples, "hung": self.hung,
               "note": self.note}
        return got if self.waits is None else {**got, "isr_wait": self.waits}


@dataclass
class Soak:
    probe: str
    seconds: float                # asked for
    interval: float
    intervals: list[Interval] = field(default_factory=list)
    info: dict = field(default_factory=dict)

    @property
    def failures(self) -> int:
        return sum(i.failures for i in self.intervals if not i.hung)

    @property
    def samples(self) -> int:
        return sum(i.samples for i in self.intervals if not i.hung)

    @property
    def hangs(self) -> int:
        return sum(i.hung for i in self.intervals)

    @property
    def late(self) -> list[tuple[Interval, str]]:
        """The intervals isrwait fails, and why."""
        return [(i, why) for i in self.intervals if (why := isrwait.failed(i.waits))]

    @property
    def clean(self) -> bool:
        return not self.failures and not self.hangs and not self.late and bool(self.samples)

    def to_dict(self) -> dict:
        return {"probe": self.probe, "seconds": self.seconds, "interval": self.interval,
                "ran": round(self.intervals[-1].at, 1) if self.intervals else 0.0, "failures": self.failures,
                "samples": self.samples, "hangs": self.hangs, "clean": self.clean, "probe_info": self.info,
                "intervals": [i.to_dict() for i in self.intervals]}

    def describe(self) -> str:
        ran = self.intervals[-1].at if self.intervals else 0.0
        head = (f"{self.probe}: {ran:.0f} s in {len(self.intervals)} interval(s) of {self.interval:g} s: "
                f"{self.failures} wrong of {self.samples}" + (f", {self.hangs} hang(s)" if self.hangs else ""))
        lines = [head]
        for i in self.intervals:
            if i.failures or i.hung:
                lines.append(f"  at {i.at:7.1f} s: {'HUNG' if i.hung else f'{i.failures} / {i.samples}'}"
                             + (f"  ({i.note})" if i.note else ""))
        lines += [f"  at {i.at:7.1f} s: {why}" for i, why in self.late]
        timed = [i.waits for i in self.intervals if i.waits and "timed" in i.waits]
        if timed:
            worst = max(timed, key=lambda w: w["worst_ns"])
            lines.append(f"  isrwait: {sum(w['long'] for w in timed)} of {sum(w['timed'] for w in timed):,} PHI2 "
                         f"interrupts waited more than {worst['long_ns']} nS to end, the worst {worst['worst_ns']:,} nS "
                         f"at {worst['worst_in']}")
        return "\n".join(lines)


def _gapless(probe) -> bool:
    return all(hasattr(probe, name) for name in ("counters", "workload", "delta"))


def _counters(probe) -> tuple | str:
    """The probe's counters, or why they did not read: counters read off the
    screen can fail to read whole, which the soak counts as a hang."""
    try:
        return probe.counters()
    except SweepError as e:
        return f"the counters do not read: {e}"


def soak(probe: Probe, seconds: float, interval: float = 10.0, *, beside=None, log=print,
         on_interval: Callable[[Interval], None] | None = None) -> Soak:
    """``probe`` for ``seconds``, an interval at a time, at the board's own
    values; set up first and torn down after, whatever happens."""
    if interval <= 0 or seconds <= 0:
        raise ValueError("a soak needs a positive length and interval")
    probe.dwell = interval
    if beside is not None and hasattr(probe, "beside"):
        probe.beside, beside = beside, None
    result = Soak(probe.name, seconds, interval)
    try:                                       # a setup that launched and then failed is torn down too
        start(probe, log)
        t0 = time.monotonic()
        gapless = _gapless(probe)
        before = _counters(probe) if gapless else None
        while time.monotonic() - t0 < seconds:
            label, waits = f"soak {len(result.intervals) + 1}", None
            if beside is not None:
                beside.begin(label)
            if gapless:
                if not isinstance(before, str):
                    probe.workload()
                if beside is not None:
                    waits = beside.end()
                now = before if isinstance(before, str) else _counters(probe)
                if isinstance(now, str):
                    got = Sample(1, 1, now, hung=True)
                else:
                    got = Sample(*probe.delta(before, now))
                    before = now
            else:
                got = Sample(*probe.sample(label))
                waits = beside.end() if beside is not None else getattr(probe, "waits", None)
            step = Interval(time.monotonic() - t0, got.failures, got.samples, got.hung, got.note, waits)
            result.intervals.append(step)
            log(f"[soak] {probe.name} {step.at:7.1f} s: "
                + ("HUNG" if step.hung else f"{step.failures} / {step.samples}") + (f" ({step.note})" if step.note else "")
                + (f"; {why}" if (why := isrwait.failed(waits)) else ""))
            if on_interval:
                on_interval(step)
            if step.hung and gapless:
                log(f"[soak] {probe.name} hung; relaunching")
                probe.teardown()
                start(probe, log)
                before = _counters(probe)
        if hasattr(probe, "info"):
            result.info = probe.info()
        if hasattr(probe, "kept"):
            result.info = {**result.info, **probe.kept()}
    finally:
        probe.teardown()
    return result
