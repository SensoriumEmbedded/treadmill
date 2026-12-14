"""The margin map: the stored margin records of each knob on one chart.

It opens with an overview per machine: a row per knob, image and probe set
(the latest record of each), the clean window drawn as its offset from the
knob's default so every default sits on one line, each end red where a
failure was found (the last clean value, then the first failing one) or
green where the sweep stopped clean at its limit. ``Cyc_KernProp`` counts
Teensy cycles and is drawn at ``NS_PER_TEENSY_CYCLE``. Under it, the same
windows of the main image (not those under USB load) on a time line from
the Phi2 rise the interrupt fires on, a section per firmware routine with
the knobs it waits on (a knob two routines share is in both): each knob
from the point it counts from (the rise, the fall drawn at half the cycle,
the re-latch at nS_DMASetup's default after the fall, the interrupt for
nS_MaxAdj, about rise + nS_RWnReady for the Skoe sense), its default as a
tick on the bar, rows in the order their defaults come. The per-knob charts follow in a
collapsed section.

One chart per knob, a row per record (machine, standard, board, probes and
build): the clean window as a bar from the down edge to the up edge, the
first failing value each side as a red tick, the default as a tick across the bar,
and each value under review (```--mark``) as a line through the chart. A
drifting edge is drawn orange. Under each row, a strip of cells shows every
value probed, a line per pass and probe: green clean, red failed (darker
the larger the share), black where the workload collapsed; a cell's
tooltip gives its counts and notes. A grid record is a heatmap of
nS_DMASetup by nS_DMADataHold, a value per cell.

``mermaid()`` gives the windows as a Mermaid gantt block per knob, on a
numeric axis, the form of the PR #99 charts, for pasting into a PR. Rows
are labelled by machine model, registry id and standard, never by station
or rig.

``export_svgs()`` writes each knob's chart as a static SVG file of its own,
for a public doc (``treadmill margins svg``), in another form: an
``xmlns``, its colors as attributes over a white ground, no tooltips, and a
row per machine rather than per record. A row is drawn from the tightest
end any of the machine's probes found on each side, each probe set's from
the newest record that walked that side away from the default: a red end
where a failure was found (the last clean value, the first failing one
after the x), "fails at" where no value on the side ran clean, a green end
where it ran clean to its end, worded as the knob's floor (0), the sweep's
cap (its limit) or the walk's stop; a hollow end with "tested to" and a
paler bar where the walk stopped before the side was found; a hollow end on
a side not walked. A last row per build draws the window the machines on
the main image with no other knob set share: a side every one of them
walked, or "fails at" where one failed there. A record whose set knobs G2's
rule chose, or ``--hold`` names with their values, counts as one with none
set, its walk down standing over the unheld ones (where another wait fails
first), and that shared row names the knob held. Behind the
rows go the bands asked for (where an old wait landed), over them the
release value (solid) and the values under review (dashed), named in a
legend under the title with the knob's note. Rows are labeled by the
station file's ``public_name`` ("#24 C64C") and the standard, else by
machine model and standard, with the board, the knobs set, the build (named
with ``--build``, where builds given one name draw as one) and the image
added only where two rows would otherwise read the same. ``key_svg()`` is
the key to these charts, a file of its own.
"""

from __future__ import annotations

import html
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Mapping

from treadmill import margins
from treadmill.knobs import CYCLE_NS, KNOBS, NS_PER_TEENSY_CYCLE

WIDTH, LABEL_W, PAD = 980, 330, 20
ROW_H, STRIP_H = 22, 7
PLOT_X0, PLOT_X1 = LABEL_W + PAD, WIDTH - PAD

_STYLE = """
:root { --fg: #222; --muted: #666; --bg: #fff; --grid: #ddd; --bar: #2e8b57; --drift: #e08a1e; --fail: #b22222;
        --mark: #3366cc; --window: #bccadb; --good: #0ca30c; --critical: #d03b3b; --band: #ebeff4; }
@media (prefers-color-scheme: dark) {
  :root { --fg: #e6e6e6; --muted: #9a9a9a; --bg: #161616; --grid: #3a3a3a; --bar: #3fae6d; --drift: #f0a040;
          --fail: #e05555; --mark: #6f9cf0; --window: #3d4a5c; --band: #252c35; }
}
body { font: 14px/1.4 -apple-system, Segoe UI, sans-serif; margin: 2em; color: var(--fg); background: var(--bg); }
h1 { font-size: 1.4em; } h2 { font-size: 1.15em; margin-top: 2em; }
svg text { fill: var(--fg); font-size: 12px; } svg .muted { fill: var(--muted); font-size: 11px; }
svg .num { font: 11px Consolas, ui-monospace, monospace; fill: var(--muted); } svg .head { font-weight: 600; }
p.note { color: var(--muted); }
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


def short_build(record: Mapping) -> str:
    """The commit's first eight digits, or the banner's version without the
    product name when no commit was recorded; '*' for a dirty build."""
    fw = record.get("firmware") or {}
    if fw.get("commit"):
        return fw["commit"][:8] + ("*" if fw.get("dirty") else "")
    version = (fw.get("version") or "?").split(" ", 1)[-1]
    return version if version.endswith("*") or not fw.get("dirty") else version + "*"


def _set(record: Mapping) -> str:
    """The other knobs a sweep set, as ``nS_RWnReady 60``; empty when none."""
    return ", ".join(f"{name} {value}" for name, value in (record.get("set") or {}).items())


def label(record: Mapping) -> str:
    """Machine model, registry id and standard, board, probes, the knobs set
    and build."""
    m = record.get("machine") or {}
    model = "C128" if m.get("c128") else (m.get("model") or "?")
    probes = "+".join(record.get("probes") or [])
    fixed = f", {_set(record)}" if record.get("set") else ""
    return (f"{model} {m.get('id') or '?'} {m.get('standard') or '?'}, {record.get('board') or '?'}, {probes}"
            f"{fixed}, {short_build(record)}")


def _values(record: Mapping) -> list[int]:
    found = [p["value"] for p in record.get("points") or []]
    for e in (record.get("edges") or {}).values():
        found += [v for v in (e.get("clean_to"), e.get("first_fail"), e.get("stop")) if v is not None]
    if record.get("default") is not None:
        found.append(record["default"])
    return found


def _window(record: Mapping) -> tuple[int | None, int | None]:
    """The clean window: from the down edge's clean end to the up edge's;
    a side that was not swept ends at the default."""
    edges = record.get("edges") or {}
    default = record.get("default")
    low = (edges.get("down") or {}).get("clean_to", default) if "down" in edges else default
    high = (edges.get("up") or {}).get("clean_to", default) if "up" in edges else default
    return low, high


def _cell_color(failures: int, samples: int, hung: bool, clean: str = "var(--bar)") -> str:
    if hung:
        return "#000"
    if not failures:
        return clean
    share = min(1.0, failures / samples) if samples else 1.0
    lightness = 70 - int(40 * min(1.0, share * 10))      # a few bad reads already show
    return f"hsl(0, 70%, {lightness}%)"


# The per-knob chart's colors on the map's page: its CSS variables. A static SVG file must draw the same on
# its own (GitHub shows one as an image, on a light or a dark page), so ``_WIN`` holds plain values.
_LIVE = {"fg": "var(--fg)", "muted": "var(--muted)", "grid": "var(--grid)", "bar": "var(--bar)",
         "drift": "var(--drift)", "fail": "var(--fail)", "mark": "var(--mark)"}
_FONT = "-apple-system, Segoe UI, Helvetica, Arial, sans-serif"


def public_labels(records: list[Mapping], builds: Mapping[str, str] | None = None,
                  names: Mapping[str, str] | None = None) -> list[str]:
    """Row labels for public text: the station's public name (``names``, by
    station id, as "#24 C64C") and the video standard, else machine model and
    standard; never a station id. What else tells two rows apart is added only
    where the chart needs it: a number for each of several unnamed machines of
    one model and standard, the board, the probes, the knobs set, and the build
    (``builds`` names one by its commit's first digits or its banner tag, as
    ``88f5c805=main``; ``_build_label``)."""
    builds, names = builds or {}, names or {}

    def build(r: Mapping) -> str:
        return _build_label(r, builds)

    def board(r: Mapping) -> str:
        return {"tr-plus": "TR+", "tr": "TR"}.get(r.get("board"), r.get("board") or "?")

    def base(r: Mapping) -> str:
        m = r.get("machine") or {}
        name = names.get(r.get("station"))
        if name:
            return f"{name}, {m.get('standard') or '?'}"
        return f"{'C128' if m.get('c128') else (m.get('model') or '?')} {m.get('standard') or '?'}"

    machines: dict[str, list] = defaultdict(list)
    for r in records:
        mid = (r.get("machine") or {}).get("id")
        if mid not in machines[base(r)]:
            machines[base(r)].append(mid)
    parts = {"board": board, "probes": lambda r: "+".join(r.get("probes") or []), "set": _set, "build": build}
    shown = {k for k, f in parts.items() if len({f(r) for r in records}) > 1 or (k == "build" and builds)}
    labels = []
    for r in records:
        ids = machines[base(r)]
        text = base(r) + (f" ({ids.index((r.get('machine') or {}).get('id')) + 1})" if len(ids) > 1 else "")
        labels.append(", ".join([text] + [f(r) for k, f in parts.items() if k in shown and f(r)]))
    return labels


def build_matches(record: Mapping, key: str) -> bool:
    """``key`` is the record's banner tag (as ``cand``) or its commit's first digits."""
    fw = record.get("firmware") or {}
    key = key.lower()
    return bool(key) and ((fw.get("tag") or "").lower() == key or (fw.get("commit") or "").lower().startswith(key))


def _build_label(record: Mapping, builds: Mapping[str, str] | None) -> str:
    """A build's name from ``builds`` (by its banner tag or its commit's first
    digits), else ``short_build``. Several keys given one name make one build."""
    named = next((text for key, text in (builds or {}).items() if build_matches(record, key)), None)
    return named or short_build(record)


def _knob_chart(name: str, records: list[Mapping], marks: list[int]) -> str:
    """One knob's chart on the map's page, a row per record."""
    lines = [r for r in records if r.get("mode") != "grid"]
    if not lines:
        return ""
    c = _LIVE
    names = [label(r) for r in lines]

    def tip(text: str) -> str:
        return f"<title>{_e(text)}</title>"

    def muted(anchor: str = "") -> str:
        return 'class="muted"' + (f' text-anchor="{anchor}"' if anchor else "")

    values = [v for r in lines for v in _values(r)] + list(marks)
    lo, hi = min(values), max(values)
    span = max(hi - lo, 1)
    lo, hi = lo - span * 0.03, hi + span * 0.03

    def x(v: float) -> float:
        return PLOT_X0 + (v - lo) / (hi - lo) * (PLOT_X1 - PLOT_X0)

    rows_svg, y = [], 30
    for r, row_name in zip(lines, names):
        passes = sorted({p["pass"] for p in r.get("points") or []}) or [1]
        probes = r.get("probes") or []
        strip_lines = len(passes) * max(1, len(probes))
        rows_svg.append(f'<text x="0" y="{y + 15}">{_e(row_name)}</text>')
        low, high = _window(r)
        drifting = any((e or {}).get("drifting") for e in (r.get("edges") or {}).values())
        if low is not None and high is not None and low <= high:
            color = c["drift"] if drifting else c["bar"]
            title = f"clean {low} to {high}" + (" (drifting between passes)" if drifting else "")
            rows_svg.append(f'<rect x="{x(low):.1f}" y="{y + 4}" width="{max(2.0, x(high) - x(low)):.1f}" '
                            f'height="{ROW_H - 8}" fill="{color}">{tip(title)}</rect>')
        for e in (r.get("edges") or {}).values():
            if e.get("first_fail") is not None:
                fail_tip = tip(f"fails from {e['first_fail']} ({'+'.join(e.get('probes') or [])})")
                rows_svg.append(f'<line x1="{x(e["first_fail"]):.1f}" x2="{x(e["first_fail"]):.1f}" y1="{y + 2}" '
                                f'y2="{y + ROW_H - 2}" stroke="{c["fail"]}" stroke-width="2">{fail_tip}</line>')
        if r.get("default") is not None:
            d = x(r["default"])
            default_tip = tip(f"default {r['default']}")
            rows_svg.append(f'<line x1="{d:.1f}" x2="{d:.1f}" y1="{y}" y2="{y + ROW_H}" stroke="{c["fg"]}" '
                            f'stroke-width="2">{default_tip}</line>')
        y += ROW_H
        step = (r.get("spec") or {}).get("step") or 10
        cell_w = max(2.0, (x(lo + step) - x(lo)) * 0.9)
        k = 0
        for n in passes:
            for probe in probes or ["?"]:
                for p in r.get("points") or []:
                    if p["pass"] != n:
                        continue
                    f, s = (p.get("by_probe") or {}).get(probe, [p["failures"], p["samples"]])
                    cell_tip = tip(f"{probe}, pass {n}, {p['value']}: {f}/{s} failed"
                                   + (f" ({'; '.join(p.get('notes') or [])})" if p.get("notes") else ""))
                    rows_svg.append(f'<rect x="{x(p["value"]) - cell_w / 2:.1f}" y="{y + k * STRIP_H}" '
                                    f'width="{cell_w:.1f}" height="{STRIP_H - 1}" '
                                    f'fill="{_cell_color(f, s, p.get("hung", False), c["bar"])}">{cell_tip}</rect>')
                k += 1
        rows_svg.append(f'<text {muted()} x="0" y="{y + STRIP_H * strip_lines - 1}">'
                        f'{_e(", ".join(f"pass {n}" for n in passes))}: {_e(", ".join(probes))}</text>')
        y += STRIP_H * strip_lines + 10
    height = y + 10
    axis = []
    tick = next((t for t in (5, 10, 20, 25, 50, 100, 200, 500) if (hi - lo) / t <= 12), 1000)
    for v in range(int(lo // tick + 1) * tick, int(hi) + 1, tick):
        axis.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="20" y2="{height - 10}" stroke="{c["grid"]}"/>'
                    f'<text {muted("middle")} x="{x(v):.1f}" y="14">{v:.0f}</text>')
    for m in marks:
        axis.append(f'<line x1="{x(m):.1f}" x2="{x(m):.1f}" y1="20" y2="{height - 10}" stroke="{c["mark"]}" '
                    f'stroke-dasharray="4 3" stroke-width="2">{tip(f"under review: {m}")}</line>')
    unit = (lines[0].get("knob") or {}).get("unit", "ns")
    return (f"<h2>{_e(name)} ({_e(unit)})</h2>"
            f'<svg width="{WIDTH}" height="{height}" role="img" aria-label="{_e(name)} clean windows">'
            + "".join(axis) + "".join(rows_svg) + "</svg>")


# A public doc's window chart: one row per machine. The colors are the approved chart format's.
_WIN = {"fg": "#222", "muted": "#666", "grid": "#e1e0d9", "bar": "#1D9E75", "all": "#2a78d6", "fail": "#d03b3b",
        "good": "#0ca30c", "open": "#8a8a84", "band": "#B4B2A9", "mark": "#2a78d6", "bg": "#fff"}
WIN_W, WIN_LABEL, WIN_ROW, KEY_ROW = 900, 250, 22, 17
_HALO = ' paint-order="stroke" stroke="#fff" stroke-width="3"'       # legible over a line or a band


def _label_end(row: Mapping) -> float:
    """Where a row's label ends, estimated: an SVG has no text metrics.
    Chrome measured Segoe UI at about 5.95 px a character for the shared
    row's 12 px semibold and 5.25 for a machine row's 11 px; these leave
    room for Helvetica, which runs wider."""
    return len(row["name"]) * 6.5 if row.get("all") else 10 + len(row["name"]) * 5.8


def _walked(record: Mapping, e: Mapping | None, way: str) -> bool:
    """A side the walk took away from the default: it failed somewhere, or
    its clean end lies past the default. A one-point check, or a side whose
    limit is the default, walked nowhere."""
    if not e or (e.get("clean_to") is None and e.get("first_fail") is None):
        return False
    if e.get("first_fail") is not None:
        return True
    default = record.get("default")
    return default is None or (e["clean_to"] < default if way == "down" else e["clean_to"] > default)


def _side(records: list[Mapping], way: str) -> dict | None:
    """The tightest end ``records`` found on one side, each probe set's from
    its newest record that walked the side (records come oldest first):
    "fails at" before any clean end, then the highest clean end going down,
    the lowest going up, a failure before a clean run on a tie. ``kind``:
    ``fails`` (no value on the side ran clean, the default included where
    it was probed), ``edge`` (a failure was found), ``tested`` (the walk
    stopped before the side was found), else where it ran clean to:
    ``floor`` (0), ``cap`` (the sweep's limit) or ``stop`` (the walk's own
    end)."""
    newest: dict[str, tuple[Mapping, Mapping]] = {}
    for r in records:
        e = (r.get("edges") or {}).get(way)
        if _walked(r, e, way):
            newest["+".join(r.get("probes") or [])] = (r, e)
    sign = 1 if way == "down" else -1
    best, best_key = None, None
    for r, e in newest.values():
        clean, fail = e.get("clean_to"), e.get("first_fail")
        if clean is None:
            kind = "fails"
        elif fail is not None:
            kind = "edge"
        elif e.get("open"):
            kind = "tested"
        elif way == "down" and clean == 0:
            kind = "floor"
        elif r.get("limits") and clean == r["limits"][0 if way == "down" else 1]:
            kind = "cap"
        else:
            kind = "stop"
        key = (kind == "fails", sign * (fail if clean is None else clean), kind == "edge")
        if best_key is None or key > best_key:
            best_key = key
            best = {"clean": clean, "fail": fail, "kind": kind, "drifting": bool(e.get("drifting"))}
    return best


def counted(record: Mapping, holds: Mapping[str, Iterable[int]] | None = None) -> bool:
    """A record whose set knobs count as the swept knob's own measurement:
    their values chosen by G2's rule (``set_rule``), or every one named with
    its value in ``holds`` (``--hold``, by knob name), as the release
    candidate's nS_PLAprop walks with nS_RWnReady at 105."""
    fixed = record.get("set") or {}
    return bool(fixed) and (record.get("set_rule") == margins.G2
                            or all(v in (holds or {}).get(k, ()) for k, v in fixed.items()))


def _machine_rows(records: list[Mapping], builds: Mapping[str, str] | None,
                  public: Mapping[str, str] | None = None,
                  holds: Mapping[str, Iterable[int]] | None = None) -> list[dict]:
    """A row per machine, standard, board, image, knobs set and build (builds
    ``builds`` gives one name count as one; ``_side`` for each side), then a
    row per build for the window its machines on the main image with no other
    knob set share, where there are two or more of them: a side only every one
    of them walked, "fails at" where one failed there. A ``counted`` record
    joins its machine's row as if no knob were set, its walk down standing
    over unheld ones, and the shared row then names the knob held.
    ``public`` names rows (``public_labels``)."""
    groups: dict[tuple, list[Mapping]] = {}
    for r in records:
        if r.get("mode") == "grid":
            continue
        m = r.get("machine") or {}
        key = (_build_label(r, builds), _image(r), "" if counted(r, holds) else _set(r), m.get("standard"),
               m.get("model"), m.get("id"), r.get("board"))
        groups.setdefault(key, []).append(r)
    keys = sorted(groups, key=lambda k: (k[1] != "main", k[2] != "", k[3] or "", k[4] or "", k[5] or ""))
    order = list(dict.fromkeys(k[0] for k in keys))
    keys.sort(key=lambda k: order.index(k[0]))
    reps = [{**groups[k][-1], "probes": [], **({} if k[2] else {"set": {}})} for k in keys]
    names = public_labels(reps, builds, public)
    images = {k[1] for k in keys}
    rows = []
    for k, rep, name in zip(keys, reps, names):
        if len(images) > 1 and k[1] != "main":
            name = f"{'MinimalBoot' if k[1] == 'minimal' else k[1]}, {name}"
        # A hold is there so another wait does not fail first on the walk down: an unheld walk's end there is
        # that wait's, so a counted walk down stands over every unheld one. Up, any walk's end may be the tightest.
        held_down = [r for r in groups[k]
                     if counted(r, holds) and _walked(r, (r.get("edges") or {}).get("down"), "down")]
        rows.append({"name": name, "default": rep.get("default"), "build": k[0], "rep": rep,
                     "shared": k[1] == "main" and not k[2], "down": _side(held_down or groups[k], "down"),
                     "up": _side(groups[k], "up"),
                     "held": {n for r in groups[k] if counted(r, holds) for n in r.get("set") or {}}})
    scope = ["main image"] if len(images) > 1 else []
    shared = []
    for build in order:
        mine = [row for row in rows if row["build"] == build and row["shared"]]
        if len(mine) < 2:
            continue
        defaults = [row["default"] for row in mine if row["default"] is not None]
        named = [build] if len(order) > 1 or builds else []
        held = sorted(set().union(*(row["held"] for row in mine)))
        knobs = [f"{', '.join(held)} held"] if held else (["no knob held"] if any(k[2] for k in keys) else [])
        combined = {"name": ", ".join(["All machines"] + named + scope + knobs),
                    "default": max(set(defaults), key=defaults.count) if defaults else None, "all": True}
        for way in ("down", "up"):
            sign = 1 if way == "down" else -1
            ends = [row[way] for row in mine]
            failed = [e for e in ends if e and e["kind"] == "fails"]
            if failed:
                combined[way] = max(failed, key=lambda e: sign * e["fail"])
            elif any(e is None for e in ends):
                combined[way] = None        # a machine that did not walk this side: nothing shared to draw
            else:
                combined[way] = max(ends, key=lambda e: (sign * e["clean"], e["kind"] == "edge"))
        shared.append(combined)
    return rows + shared


def _window_chart(name: str, records: list[Mapping], *, marks: list[int], release: int | None = None,
                  bands: list[tuple[int, int, str]] = (), note: str = "",
                  builds: Mapping[str, str] | None = None, public: Mapping[str, str] | None = None,
                  holds: Mapping[str, Iterable[int]] | None = None) -> str:
    """One knob's chart for a public doc, a row per machine (``_machine_rows``)."""
    rows = _machine_rows(records, builds, public, holds)
    if not rows:
        return ""
    c = _WIN
    unit = (records[0].get("knob") or {}).get("unit", "ns")
    values = [v for row in rows for v in (row["default"],) if v is not None]
    for row in rows:
        values += [v for way in ("down", "up") if row[way] for v in (row[way]["clean"], row[way]["fail"])
                   if v is not None]
    values += list(marks) + ([release] if release is not None else []) + [v for b in bands for v in b[:2]]
    lo, hi = min(values), max(values)
    span = max(hi - lo, 20)
    lo, hi = lo - span * 0.03, hi + span * 0.03
    x0, x1 = max([WIN_LABEL] + [_label_end(row) + 8 for row in rows]) + 64, WIN_W - 64

    def x(v: float) -> float:
        return x0 + (v - lo) / (hi - lo) * (x1 - x0)

    def text(tx: float, ty: float, body: str, *, size: int = 11, color: str = "fg", anchor: str = "",
             halo: bool = False, weight: str = "") -> str:
        return (f'<text x="{tx:.1f}" y="{ty:.1f}" fill="{c[color]}" font-size="{size}"'
                + (f' text-anchor="{anchor}"' if anchor else "") + (f' font-weight="{weight}"' if weight else "")
                + (_HALO if halo else "") + f">{body}</text>")

    out = [text(0, 15, f"{_e(name)} ({_e(unit)})", size=14, weight="600")]
    y = 31
    if note:
        out.append(text(0, y, _e(note), color="muted"))
        y += 17
    lines = ([(release, f"release {release}", c["fg"], "", 1.5)] if release is not None else []) + \
        [(m, f"under review {m}", c["mark"], "5 3", 2) for m in marks]
    lx = 0
    for blo, bhi, lab in bands:
        words = lab or f"{blo}-{bhi}"
        out.append(f'<rect x="{lx}" y="{y - 9}" width="18" height="12" fill="{c["band"]}" fill-opacity="0.45"/>'
                   + text(lx + 22, y + 1, _e(words)))
        lx += 34 + 6 * len(words)
    for _, words, color, dash, width in lines:
        out.append(f'<line x1="{lx}" x2="{lx + 18}" y1="{y - 3}" y2="{y - 3}" stroke="{color}" stroke-width="{width}"'
                   + (f' stroke-dasharray="{dash}"' if dash else "") + "/>" + text(lx + 22, y + 1, _e(words)))
        lx += 34 + 6 * len(words)
    top = y + 26 if (bands or lines) else y + 10
    body = top + WIN_ROW * len(rows) + 6
    grid = []
    for blo, bhi, _ in bands:
        grid.append(f'<rect x="{x(blo):.1f}" y="{top - 4}" width="{max(1.0, x(bhi) - x(blo)):.1f}" '
                    f'height="{body - top + 2}" fill="{c["band"]}" fill-opacity="0.45"/>')
    tick = next((t for t in (5, 10, 20, 25, 50, 100, 200, 500) if (hi - lo) / t <= 9), 1000)
    for v in range(int(lo // tick + 1) * tick, int(hi) + 1, tick):
        grid.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{top - 6}" y2="{body}" stroke="{c["grid"]}"/>'
                    + text(x(v), top - 10, str(v), color="muted", anchor="middle"))
    out = out[:1] + grid + out[1:]
    yr = top
    for row in rows:
        mid = yr + WIN_ROW / 2
        out.append(text(10 if not row.get("all") else 0, mid + 4, _e(row["name"]), size=11 if not row.get("all")
                        else 12, color="muted" if not row.get("all") else "fg", weight="" if not row.get("all")
                        else "600"))
        down, up, d = row["down"], row["up"], row["default"]
        a = down["clean"] if down and down["clean"] is not None else d
        b = up["clean"] if up and up["clean"] is not None else d
        both_fail = bool(down and up and down["kind"] == up["kind"] == "fails")
        if a is None or b is None:
            yr += WIN_ROW
            continue
        bar = c["all"] if row.get("all") else c["bar"]
        sa = min(d, b) if down and down["kind"] == "tested" and d is not None and a < d else a
        sb = max(d, sa) if up and up["kind"] == "tested" and d is not None and b > d else b
        for p0, p1 in ((a, sa), (sb, b)):        # a part-tested stretch is paler: a solid bar claims a clean window
            if p1 > p0:
                out.append(f'<rect x="{x(p0):.1f}" y="{mid - 5}" width="{x(p1) - x(p0):.1f}" height="10" rx="2" '
                           f'fill="{bar}" fill-opacity="0.3"/>')
        if not both_fail and (sb > sa or (sa == a and sb == b)):
            out.append(f'<rect x="{x(sa):.1f}" y="{mid - 5}" width="{max(2.0, x(sb) - x(sa)):.1f}" height="10" '
                       f'rx="2" fill="{bar}"/>')
        for way, at, end in (("down", a, down), ("up", b, up)):
            if end and end["kind"] == "fails":
                at = end["fail"]
            hollow = end is None or end["kind"] == "tested"
            if hollow:
                out.append(f'<rect x="{(x(at) - 4.5 if way == "down" else x(at) + 0.5):.1f}" y="{mid - 6.5}" '
                           f'width="4" height="13" rx="1" fill="none" stroke="{c["open"]}" stroke-width="1"/>')
            else:
                red = end["kind"] in ("edge", "fails")
                out.append(f'<rect x="{(x(at) if way == "down" else x(at) - 4):.1f}" y="{mid - 7}" width="4" '
                           f'height="14" rx="1" fill="{c["fail"] if red else c["good"]}"/>')
            if end is None or (way == "up" and both_fail and down["fail"] == end["fail"]):
                continue
            shown = f"{end['clean']}" + (" (drifting)" if end["drifting"] else "")
            if end["kind"] == "fails":
                words = f'<tspan fill="{c["fail"]}">fails at {end["fail"]}</tspan>'
            elif end["kind"] == "edge":
                words = (f'<tspan fill="{c["fail"]}">{end["fail"]} ✕ </tspan>{shown}' if way == "down"
                         else f'{shown}<tspan fill="{c["fail"]}"> ✕ {end["fail"]}</tspan>')
            else:
                word = f'<tspan fill="{c["muted"]}">{"tested to" if end["kind"] == "tested" else end["kind"]}</tspan>'
                words = f"{word} {shown}" if way == "down" or end["kind"] == "tested" else f"{shown} {word}"
            gap = 11 if hollow else 6
            out.append(text(x(at) - gap if way == "down" else x(at) + gap, mid + 4, words,
                            anchor="end" if way == "down" else "start", halo=True))
        yr += WIN_ROW
    for v, _, color, dash, width in lines:
        out.append(f'<line x1="{x(v):.1f}" x2="{x(v):.1f}" y1="{top - 4}" y2="{body}" stroke="{color}" '
                   f'stroke-width="{width}"' + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")
    height = body + 8
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIN_W}" height="{height}" '
            f'viewBox="0 0 {WIN_W} {height}" font-family="{_FONT}" role="img" '
            f'aria-label="{_e(name)} clean windows">'
            f'<rect width="{WIN_W}" height="{height}" fill="{c["bg"]}"/>' + "".join(out) + "</svg>\n")


KEY = [("clean", "clean window, from the tightest end any of a machine's probes found"),
       ("edge", "edge: the last clean value, then the first failing one after the ✕"),
       ("fails", "fails at: no value on that side ran clean"),
       ("end", "clean to the knob's floor (0), the sweep's cap (its limit), or the walk's stop"),
       ("tested", "tested to: the walk stopped before it found that side; paler where only that far"),
       ("open", "a side not walked"),
       ("all", "the window the machines share, on the main image with no other knob set, "
               "unless the row names one held"),
       ("band", "where an old wait landed (named above each chart)"),
       ("line", "the release value; dashed: a value under review")]


def key_svg() -> str:
    """The key to the window charts, a file of its own, for a doc that shows it once."""
    c = _WIN
    height = 6 + KEY_ROW * len(KEY) + 4
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIN_W}" height="{height}" '
           f'viewBox="0 0 {WIN_W} {height}" font-family="{_FONT}" role="img" aria-label="Key to the charts">'
           f'<rect width="{WIN_W}" height="{height}" fill="{c["bg"]}"/>']
    y = 6
    for kind, words in KEY:
        mid = y + 5
        if kind in ("clean", "edge", "end", "tested", "open", "all"):
            out.append(f'<rect x="0" y="{mid - 5}" width="{29 if kind in ("tested", "open") else 34}" height="10" '
                       f'rx="2" fill="{c["all"] if kind == "all" else c["bar"]}"'
                       + (' fill-opacity="0.3"' if kind == "tested" else "") + "/>")
            if kind == "edge":
                out.append(f'<rect x="0" y="{mid - 7}" width="4" height="14" rx="1" fill="{c["fail"]}"/>')
            if kind == "end":
                out.append(f'<rect x="30" y="{mid - 7}" width="4" height="14" rx="1" fill="{c["good"]}"/>')
            if kind in ("tested", "open"):
                out.append(f'<rect x="29.5" y="{mid - 6.5}" width="4" height="13" rx="1" fill="none" '
                           f'stroke="{c["open"]}" stroke-width="1"/>')
        elif kind == "fails":
            out.append(f'<rect x="0" y="{mid - 7}" width="4" height="14" rx="1" fill="{c["fail"]}"/>')
        elif kind == "band":
            out.append(f'<rect x="0" y="{mid - 6}" width="34" height="12" fill="{c["band"]}" fill-opacity="0.45"/>')
        else:
            out.append(f'<line x1="0" x2="34" y1="{mid}" y2="{mid}" stroke="{c["fg"]}" stroke-width="1.5"/>')
        out.append(f'<text x="40" y="{mid + 4}" fill="{c["fg"]}" font-size="11">{_e(words)}</text>')
        y += KEY_ROW
    return "".join(out) + "</svg>\n"


def export_svgs(records: Iterable[Mapping], folder: Path, marks: Mapping[str, list[int]] | None = None, *,
                builds: Mapping[str, str] | None = None, prefix: str = "margin-",
                release: Mapping[str, int] | None = None, bands: Mapping[str, list[tuple[int, int, str]]] | None = None,
                notes: Mapping[str, str] | None = None, public: Mapping[str, str] | None = None,
                holds: Mapping[str, Iterable[int]] | None = None) -> list[Path]:
    """A static SVG file per knob, ``<prefix><knob>.svg`` in ``folder``, each
    drawing the same on its own, for a public doc (``_window_chart``), and
    the key to them as ``<prefix>key.svg``. ``public`` names rows by station
    (``public_labels``); ``holds`` counts set knobs (``counted``). A later
    export writes over them."""
    marks, release, bands, notes = marks or {}, release or {}, bands or {}, notes or {}
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name, rs in by_knob(records).items():
        svg = _window_chart(name, rs, marks=marks.get(name, []), release=release.get(name),
                            bands=bands.get(name, []), note=notes.get(name, ""), builds=builds, public=public,
                            holds=holds)
        if not svg:
            continue
        path = folder / f"{prefix}{name}.svg"
        path.write_text(svg, encoding="utf-8", newline="\n")
        written.append(path)
    if written:
        path = folder / f"{prefix}key.svg"
        path.write_text(key_svg(), encoding="utf-8", newline="\n")
        written.append(path)
    return written


def _grid_chart(record: Mapping) -> str:
    cells: dict[tuple[int, int], list[int]] = {}
    hung: set[tuple[int, int]] = set()
    for p in record.get("points") or []:
        key = (p["value"], (p.get("held") or {}).get("w"))
        f, s = cells.get(key, [0, 0])
        cells[key] = [f + p["failures"], s + p["samples"]]
        if p.get("hung"):
            hung.add(key)
    rows = sorted({e for e, _ in cells})
    cols = sorted({w for _, w in cells if w is not None})
    size = 26
    out = [f'<text x="0" y="14">{_e(label(record))}</text>',
           f'<text class="muted" x="0" y="{40 + size * len(rows) + 16}">rows nS_DMASetup, columns nS_DMADataHold, '
           f'latch held at {(record.get("held") or {}).get("latch")}</text>']
    for j, w in enumerate(cols):
        out.append(f'<text class="muted" x="{90 + j * size + size / 2}" y="34" text-anchor="middle">{w}</text>')
    for i, e in enumerate(rows):
        out.append(f'<text class="muted" x="80" y="{40 + i * size + 17}" text-anchor="end">{e}</text>')
        for j, w in enumerate(cols):
            if (e, w) not in cells:
                continue
            f, s = cells[(e, w)]
            out.append(f'<rect x="{90 + j * size}" y="{40 + i * size}" width="{size - 2}" height="{size - 2}" '
                       f'fill="{_cell_color(f, s, (e, w) in hung)}"><title>{e} x {w}: {f}/{s} failed</title></rect>')
    height = 40 + size * len(rows) + 30
    return (f'<svg width="{max(WIDTH, 100 + size * len(cols))}" height="{height}" role="img" '
            f'aria-label="nS_DMASetup by nS_DMADataHold">' + "".join(out) + "</svg>")


# The overview's sections, in the order a bus cycle runs: (knob group, image or None for any, heading).
_SECTIONS = (("cpu", "main", "CPU cycle, main image"), ("cpu", "minimal", "CPU cycle, MinimalBoot"),
             ("vic", None, "VIC cycle"), ("dma", None, "DMA"), ("kernal", None, "Kernal Replace HIRAM sense"))
# Within a section, the knob table's order with nS_MaxAdj (timed at the interrupt's entry) last.
_ORDER = {k.name: (k.phase == "entry", i) for i, k in enumerate(KNOBS.values())}
_BY_NAME = {k.name: k for k in KNOBS.values() if k.swept}
# The cycle chart's sections: the firmware routines that time a bus cycle, each with the knobs it waits on.
# A knob two routines share is drawn in both, so each section reads as the whole chain.
_ROUTINES = (
    ("CPU cycle", "isrPHI2, on Phi2 rise",
     ("nS_MaxAdj", "nS_RWnReady", "nS_PLAprop", "nS_DataSetup", "nS_DataHold")),
    ("Kernal Replace, Skoe sense", "KernalCheck, after the address read; the byte held to nS_DataHold",
     ("nS_RWnReady", "Cyc_KernProp", "nS_DataHold")),
    ("VIC cycle", "EmulateVicCycles, after Phi2 fall, Ultimax images",
     ("nS_VICStart", "nS_VICDHold")),
    ("DMA", "the start's assert, then DMAByte; data from the re-latch",
     ("nS_DMAAssert", "nS_DMABAWait", "nS_DMASetup", "nS_DMADataHold", "nS_DMADataSetup")),
    ("Kernal Replace, DMA sense", "KDS_Begin and KDS_SenseCycle, after a write to $01",
     ("nS_DMAAssert", "nS_DMABAWait", "nS_DMASetup", "nS_KSenseSample", "nS_DMADataSetup")),
)
OV_ROW, OV_HEAD, OV_LABEL = 24, 30, 250


def _image(record: Mapping) -> str:
    return (record.get("firmware") or {}).get("image") or "main"


def _machine(record: Mapping) -> str:
    m = record.get("machine") or {}
    model = "C128" if m.get("c128") else (m.get("model") or "?")
    return f"{model} {m.get('id') or '?'} {m.get('standard') or '?'}, {record.get('board') or '?'}"


def _latest(records: Iterable[Mapping]) -> dict[str, list[Mapping]]:
    """Per machine, the newest record of each image, knob, probe set and
    knobs set (records come oldest first)."""
    newest: dict[tuple, Mapping] = {}
    for r in records:
        if r.get("mode") == "grid":
            continue
        key = (_machine(r), _image(r), (r.get("knob") or {}).get("name"), "+".join(r.get("probes") or []), _set(r))
        newest[key] = r
    out: dict[str, list[Mapping]] = defaultdict(list)
    for (machine, *_), r in newest.items():
        out[machine].append(r)
    return dict(out)


def _scale(r: Mapping) -> float:
    return NS_PER_TEENSY_CYCLE if (r.get("knob") or {}).get("unit") == "cycles" else 1.0


def _usb(r: Mapping) -> bool:
    return any("usbload" in p for p in r.get("probes") or [])


def _ends(r: Mapping) -> list[float]:
    """Every clean end and first failing value a record found."""
    return [v for e in (r.get("edges") or {}).values() if e
            for v in (e.get("clean_to"), e.get("first_fail")) if v is not None]


def _span(values: list[float], step: int) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    pad = max(hi - lo, step) * 0.04
    return (lo - pad) // step * step, -((-(hi + pad)) // step) * step


def _row(r: Mapping, y: float, x, place, name: str, origin: str = "", tick: bool = False, tag: str = "") -> str:
    """One record's row: the clean window from ``place(value)`` to
    ``place(value)`` on the axis ``x``, each swept end red where a failure was
    found (the last clean value, then the first failing one) or green at the
    sweep's limit; ``tick`` marks the default on the bar."""
    mid = y + OV_ROW / 2
    unit = " cycles" if _scale(r) != 1.0 else ""
    edges = {way: e for way, e in (r.get("edges") or {}).items() if e}     # the ways swept
    tip = "; ".join(
        [_e(label(r)), f"default {r['default']}{unit}" + (f", {_e(origin)}" if origin else "")]
        + [f"{way}: " + (f"not finished, clean to {e.get('clean_to')}" if e.get("open")
                         else f"clean to {e.get('clean_to')}, fails at {e['first_fail']}" if e.get("first_fail")
                         is not None else f"clean to the sweep's limit {e.get('clean_to')}")
           for way, e in edges.items()])
    out = [f'<g><title>{tip}</title><rect x="0" y="{y + 1}" width="{WIDTH}" height="{OV_ROW - 2}" fill="transparent"/>',
           f'<text x="12" y="{mid + 4}">{_e(name)}' + (f'<tspan class="muted" dx="6">{_e(tag)}</tspan>' if tag
                                                      else "") + "</text>",
           f'<text class="num" x="{OV_LABEL - 8}" y="{mid + 4}" text-anchor="end">{r["default"]}{_e(unit)}</text>']
    ends = {way: (edges.get(way) or {}) for way in ("down", "up")}
    if any(way in edges and e.get("clean_to") is None for way, e in ends.items()):
        out.append(f'<text x="{x(place(r["default"])) + 8:.1f}" y="{mid + 4}" style="fill:var(--critical)">'
                   "fails at the default</text></g>")
        return "".join(out)
    low = place(ends["down"]["clean_to"] if "down" in edges else r["default"])
    high = place(ends["up"]["clean_to"] if "up" in edges else r["default"])
    out.append(f'<rect x="{x(low):.1f}" y="{mid - 5}" width="{max(2.0, x(high) - x(low)):.1f}" height="10" rx="2" '
               f'fill="var(--window)"/>')
    if tick:
        d = x(place(r["default"]))
        out.append(f'<line x1="{d:.1f}" x2="{d:.1f}" y1="{mid - 8}" y2="{mid + 8}" stroke="var(--fg)" '
                   f'stroke-width="2"/>')
    for way, at in (("down", low), ("up", high)):
        if way not in edges:
            continue
        e = ends[way]
        tx, anchor = (x(at) - 6, "end") if way == "down" else (x(at) + 6, "start")
        if e.get("open"):                # the walk stopped first: no end to draw, only how far it got
            out.append(f'<text class="num muted" x="{tx:.1f}" y="{mid + 4}" text-anchor="{anchor}">'
                       + (f'? {e["clean_to"]}' if way == "down" else f'{e["clean_to"]} ?') + "</text>")
            continue
        failed = e.get("first_fail") is not None
        cap = x(at) if way == "down" else x(at) - 4
        color = "var(--critical)" if failed else "var(--good)"
        out.append(f'<rect class="{"fail" if failed else "limit"}" x="{cap:.1f}" y="{mid - 7}" width="4" '
                   f'height="14" rx="1" fill="{color}"/>')
        clean = f'<tspan>{e["clean_to"]}</tspan>'
        fail = (f'<tspan style="fill:var(--critical)">'
                + (f'{e["first_fail"]} \u2715 ' if way == "down" else f' \u2715 {e["first_fail"]}')
                + "</tspan>") if failed else ""
        out.append(f'<text class="num" x="{tx:.1f}" y="{mid + 4}" text-anchor="{anchor}">'
                   + (fail + clean if way == "down" else clean + fail) + "</text>")
    out.append("</g>")
    return "".join(out)


def _axis(lo: float, hi: float, step: int, x, height: float, text) -> list[str]:
    out = []
    for t in range(int(lo), int(hi) + 1, step):
        out.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="22" y2="{height - 22}" stroke="var(--grid)"/>'
                   f'<text class="num" x="{x(t):.1f}" y="14" text-anchor="middle">{text(t)}</text>'
                   f'<text class="num" x="{x(t):.1f}" y="{height - 8}" text-anchor="middle">{text(t)}</text>')
    return out


def _overview(machine: str, records: list[Mapping]) -> str:
    sections = []
    for group, image, heading in _SECTIONS:
        rows = [r for r in records if (r.get("knob") or {}).get("group") == group and r.get("default") is not None
                and (image is None or _image(r) == image)]
        rows.sort(key=lambda r: (_ORDER.get(r["knob"]["name"], (True, 99)), _usb(r), len(r.get("probes") or [])))
        if rows:
            sections.append((heading, rows))
    if not sections:
        return ""
    offsets = [0.0] + [(v - r["default"]) * _scale(r) for _, rows in sections for r in rows for v in _ends(r)]
    lo, hi = _span(offsets, 50)
    x0, x1 = OV_LABEL + 70, WIDTH - 90

    def x(ns: float) -> float:
        return x0 + (ns - lo) / (hi - lo) * (x1 - x0)

    out, y = [], 30
    for heading, rows in sections:
        out.append(f'<text class="head" x="0" y="{y + OV_HEAD - 10}">{_e(heading)}</text>')
        y += OV_HEAD
        for r in rows:
            out.append(_row(r, y, x, lambda v, r=r: (v - r["default"]) * _scale(r),
                            r["knob"]["name"] + (" \u00b7 USB load" if _usb(r) else "")
                            + (f" \u00b7 {_set(r)}" if r.get("set") else "")))
            y += OV_ROW
    height = y + 30
    axis = _axis(lo, hi, 50, x, height, lambda t: "default" if t == 0 else f"{t:+d}".replace("-", "\u2212"))
    axis.append('<text class="num" x="0" y="14">ns from the default</text>')
    zero = (f'<line x1="{x(0):.1f}" x2="{x(0):.1f}" y1="22" y2="{height - 22}" stroke="var(--fg)" '
            f'stroke-width="1.5" stroke-dasharray="4 3"/>')
    return (f"<h2>Overview: {_e(machine)}</h2>"
            f'<svg width="{WIDTH}" height="{height}" role="img" aria-label="{_e(machine)} clean windows">'
            + "".join(axis) + "".join(out) + zero + "</svg>")


def _cycle_chart(machine: str, records: list[Mapping]) -> str:
    """The main image's windows placed in the Phi2 cycle from the rise the
    interrupt fires on, a section per routine (``_ROUTINES``), each knob from
    the point it counts from, rows in the order their defaults come. A DMA
    cycle starts at the fall (drawn at half the cycle) and moves its data in
    the next high half, so the axis runs on into the next cycle. Records
    under USB load or with another knob set are left out."""
    rows = [r for r in records if _image(r) == "main" and not _usb(r) and not r.get("set")
            and r.get("default") is not None and (r.get("knob") or {}).get("name") in _BY_NAME]
    if not rows:
        return ""
    m = rows[0].get("machine") or {}
    standard = "NTSC C128" if m.get("c128") and m.get("standard") == "NTSC" else (m.get("standard") or "NTSC")
    cycle = CYCLE_NS.get(standard, CYCLE_NS["NTSC"])
    fall = cycle / 2
    defaults = {k.name: k.default(standard) for k in KNOBS.values()}
    defaults.update({r["knob"]["name"]: r["default"] for r in rows})
    relatch = defaults["nS_DMASetup"]
    origins = {   # phase -> (where the count starts, what it is called)
        "rise": (0.0, "from Phi2 rise"),
        "fall": (fall, "from Phi2 fall"),
        "relatch": (fall + relatch, f"from the re-latch (nS_DMASetup {relatch} after the fall)"),
        "entry": (0.0, "from this interrupt: the next one later than this is late"),
        "cycles": (float(defaults["nS_RWnReady"]), "Teensy cycles after the A14 drive, about rise + nS_RWnReady "
                   "(code time not counted)"),
    }

    def place_for(r: Mapping):
        start = origins[_BY_NAME[r["knob"]["name"]].phase][0]
        return lambda v: start + v * _scale(r)

    by_name = {r["knob"]["name"]: r for r in rows}
    sections = [(title, sub, sorted((by_name[n] for n in names if n in by_name),
                                    key=lambda r: place_for(r)(r["default"])))
                for title, sub, names in _ROUTINES]
    sections = [(title, sub, rs) for title, sub, rs in sections if rs]
    values = [0.0, float(cycle)] + [place_for(r)(v) for r in rows for v in _ends(r) + [r["default"]]]
    lo, hi = min(values) // 100 * 100, _span(values, 100)[1]
    x0, x1 = OV_LABEL + 70, WIDTH - 90

    def x(ns: float) -> float:
        return x0 + (ns - lo) / (hi - lo) * (x1 - x0)

    out, y = [], 40
    for title, sub, rs in sections:
        out.append(f'<text class="head" x="0" y="{y + OV_HEAD - 10}">{_e(title)}'
                   f'<tspan class="muted" dx="8">{_e(sub)}</tspan></text>')
        y += OV_HEAD
        for r in rs:
            phase = _BY_NAME[r["knob"]["name"]].phase
            tag = {"fall": "fall +", "rise": "rise +", "relatch": "re-latch +", "entry": "interrupt +",
                   "cycles": "\u2248 rise +"}[phase]
            out.append(_row(r, y, x, place_for(r), r["knob"]["name"], origins[phase][1], tick=True, tag=tag))
            y += OV_ROW
    height = y + 30
    bands = [f'<rect x="{x(max(lo, a)):.1f}" y="22" width="{x(min(hi, b)) - x(max(lo, a)):.1f}" '
             f'height="{height - 44}" fill="var(--band)"/>'
             for a, b in ((0.0, fall), (float(cycle), cycle + fall)) if max(lo, a) < min(hi, b)]    # Phi2 high
    lines = []
    for t, name in ((0.0, "Phi2 rise"), (fall, "Phi2 fall"), (float(cycle), "next rise"), (cycle + fall, "next fall"),
                    (fall + relatch, "re-latch")):
        if not lo <= t <= hi:
            continue
        faint = name == "re-latch"         # its name goes left of the line: the next rise comes just after it
        lines.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="22" y2="{height - 22}" stroke="var(--fg)" '
                     f'stroke-width="{1 if faint else 1.5}" stroke-dasharray="{"2 3" if faint else "4 3"}"/>'
                     f'<text class="muted" x="{x(t) + (-4 if faint else 4):.1f}" y="36" '
                     f'text-anchor="{"end" if faint else "start"}">{name}</text>')
    axis = _axis(lo, hi, 100, x, height, lambda t: f"{t}")
    axis.append('<text class="num" x="0" y="14">ns from Phi2 rise</text>')
    return (f"<h2>In the cycle: {_e(machine)}, {cycle} ns</h2>"
            f'<svg width="{WIDTH}" height="{height}" role="img" aria-label="{_e(machine)} windows in one Phi2 cycle">'
            + "".join(bands) + "".join(axis) + "".join(lines) + "".join(out) + "</svg>")


def by_knob(records: Iterable[Mapping]) -> dict[str, list[Mapping]]:
    out: dict[str, list[Mapping]] = defaultdict(list)
    for r in records:
        out[(r.get("knob") or {}).get("name") or "?"].append(r)
    return dict(sorted(out.items()))


def render(records: Iterable[Mapping], out: Path, marks: Mapping[str, list[int]] | None = None,
           title: str = "TReadmill margin map") -> Path:
    """Write the map to ``out`` (an HTML file) and return it."""
    marks = marks or {}
    records = list(records)
    groups = by_knob(records)
    body = [f"<h1>{_e(title)}</h1>",
            '<p class="note">Overview: each knob\'s clean window as its offset from the default (the dashed line); '
            "a red end is the last clean value with the first failing one after the \u2715, a green end the sweep's "
            "limit, reached clean. The latest record of each knob, image and probe set; Cyc_KernProp is in Teensy "
            f"cycles, drawn at {NS_PER_TEENSY_CYCLE:.2f} ns each. In the cycle: the same windows of the main "
            "image, without USB load, on a time line from the Phi2 rise the interrupt fires on, a section per "
            "firmware routine with the knobs it waits on, each from the point it counts from; shaded: Phi2 high, "
            "the fall drawn at half the cycle; the tick on a bar is its default.</p>"]
    for machine, latest in _latest(records).items():
        body.append(_overview(machine, latest))
        body.append(_cycle_chart(machine, latest))
    if not groups:
        body.append("<p>No margin records.</p>")
    body.append('<details><summary>Every record, a chart per knob</summary><p class="note">Bars: the clean window. '
                "Red ticks: the first failing value each side. The tick across a bar: the default. Dashed: a value "
                "under review. Cells under a row: each value probed, per pass and probe (green clean, red failed, "
                "black a collapse); hover for counts.</p>")
    for name, rs in groups.items():
        body.append(_knob_chart(name, rs, marks.get(name, [])))
        for g in (r for r in rs if r.get("mode") == "grid"):
            body.append(f"<h2>{_e(name)} grid</h2>" + _grid_chart(g))
    body.append("</details>")
    page = (f'<!doctype html><html><head><meta charset="utf-8"><title>{_e(title)}</title><style>{_STYLE}</style>'
            "</head><body>" + "\n".join(body) + "</body></html>\n")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def _mermaid_text(text: str) -> str:
    return text.replace(":", " ").replace("#", "").replace(";", ",")


def mermaid(records: Iterable[Mapping], marks: Mapping[str, list[int]] | None = None) -> str:
    """A Mermaid gantt block per knob: a section per machine, a bar per
    record from its down edge to its up edge, milestones for the default and
    for each value under review."""
    marks = marks or {}
    blocks = []
    for name, rs in by_knob(records).items():
        lines = ["```mermaid", "gantt", f"    title {_mermaid_text(name)} clean windows", "    dateFormat X",
                 "    axisFormat %s"]
        defaults = sorted({r["default"] for r in rs if r.get("default") is not None})
        lines.append("    section reference")
        for d in defaults:
            lines.append(f"    default {d} :milestone, {d}, 0s")
        for m in marks.get(name, []):
            lines.append(f"    under review {m} :milestone, {m}, 0s")
        sections: dict[str, list[str]] = defaultdict(list)
        for r in rs:
            if r.get("mode") == "grid":
                continue
            low, high = _window(r)
            m = r.get("machine") or {}
            model = "C128" if m.get("c128") else (m.get("model") or "?")
            section = f"{model} {m.get('id') or '?'} {m.get('standard') or '?'}"
            task = _mermaid_text(f"{'+'.join(r.get('probes') or [])} {short_build(r)}")
            if low is None or high is None or low > high:
                sections[section].append(f"    {task} fails at the default :crit, {r.get('default')}, 0s")
            else:
                sections[section].append(f"    {task} {low}-{high} :{low}, {high}")
        for section, tasks in sections.items():
            lines.append(f"    section {_mermaid_text(section)}")
            lines += tasks
        lines.append("```")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")
