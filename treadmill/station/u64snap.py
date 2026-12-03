"""A crash snapshot from a C64 Ultimate: its memory as the C64 left it,
taken before the recovery ladder resets anything.

The Ultimate holds the C64's CPU (``machine:pause``), reads all 64 KB by
its own DMA (``machine:readmem``), and lets the CPU go again
(``machine:resume``), whatever the TeensyROM is doing. When the run
records the Ultimate's bus trace, the cycles up to the snapshot go with it,
taken first, before the pause stops them. The snapshot goes into a folder
of its own: ``ram.bin``, ``trace.bin`` and ``trace.txt`` when there is a
trace, and ``snapshot.json``, which says when it was taken, why, and what
failed if anything did. A snapshot never raises: it is evidence for a
failure already under way.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from treadmill.station.u64 import U64, U64Error

if TYPE_CHECKING:
    from treadmill.observe.u64trace import TraceRecorder

FOLDER = "u64-snapshot"
TRACE_ENTRIES = 200_000         # about 0.2 s of cycles
TRACE_LINES = 5_000             # the last of them, decoded
TRACE_STALE_S = 1.0             # a newest datagram older than this is not the lead-up to this snapshot


def take(client: U64, folder: Path, why: str, trace: "TraceRecorder | None" = None) -> dict:
    """Write the snapshot under ``folder / FOLDER``; its record, which
    ``snapshot.json`` also holds."""
    out = folder / FOLDER
    record: dict = {"why": why, "taken": time.strftime("%Y-%m-%d %H:%M:%S"), "ram": None, "errors": []}
    paused = False
    try:
        out.mkdir(parents=True, exist_ok=True)
        if trace is not None and trace.running:
            age = time.monotonic() - trace.last_at if trace.last_at is not None else None
            if age is None or age > TRACE_STALE_S:
                record["errors"].append("trace: no datagram for " + (f"{age:.1f} s" if age is not None else "the run")
                                        + ": the stream had stopped, so no tail was written")
            else:
                try:
                    record.update(trace.write_tail(out, TRACE_ENTRIES, TRACE_LINES))
                except OSError as e:
                    record["errors"].append(f"trace: {e}")
        try:
            client.pause()
            paused = True
        except U64Error as e:
            record["errors"].append(f"pause: {e}")
        try:
            (out / "ram.bin").write_bytes(client.read_memory(0, 0x10000))
            record["ram"] = "ram.bin"
        except U64Error as e:
            record["errors"].append(f"readmem: {e}")
    except OSError as e:
        record["errors"].append(f"folder: {e}")
    finally:
        if paused:
            try:
                client.resume()
            except U64Error as e:
                record["errors"].append(f"resume: {e}")
    record["paused"] = paused
    try:
        (out / "snapshot.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    except OSError:
        pass
    return record
