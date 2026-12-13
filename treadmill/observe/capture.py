"""Frames from the capture device, or from files and renderers for tests.

A ``FrameSource`` hands out the newest frame and keeps a short ring of
recent ones with monotonic stamps, so a failure can save the last seconds.
``CvCapture`` grabs on a thread from an OpenCV ``VideoCapture``: DirectShow
on Windows unless the rig says otherwise (Media Foundation opens the MS2109
on the bench PC but never delivers a frame), with the mode passed at open,
since a format set afterwards is ignored by the DirectShow backend; it
discards the first frames after opening, which the MS2109 delivers before
its signal settles (the dongle hands out its own color bars for the first
part of a second). A rig names its device or gives DirectShow's index; a
name is looked up at each open (``dshow``), since the index moves.
``check_picture`` refuses a capture that shows only black, which is what
another camera on the device's old index delivered. Nothing
here decides what a frame means: that is ``channels`` and ``liveness``.
"""

from __future__ import annotations

import os
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np

from treadmill.errors import TreadmillError
from treadmill.observe.dshow import DeviceListError, device_index
from treadmill.station.config import data_dir
from treadmill.station.model import CaptureSpec

RING_SECONDS = 3.0
DISCARD_FIRST = 5
SETTLE_S = 1.5                # after opening, the MS2109 shows its color bars for about 0.7 s before the picture
NO_SIGNAL_MATCH = 6.0         # mean absolute difference from a rig's no-signal pattern below which a frame is that pattern
STABLE_TOLERANCE = 2.0        # mean absolute pixel difference between "the same" frames
DEFAULT_TIMEOUT = 10.0
FRESH_S = 1.0                 # a live feed delivers 25-60 frames a second; one older than this is not the picture now
BLACK_MAX = 8                 # brightest pixel value of a frame that counts as black: a C64 picture's border and text are far above
PICTURE_S = 2.0               # how long check_picture watches for a frame that is not black


class CaptureError(TreadmillError):
    pass


class CaptureTimeout(CaptureError):
    pass


@dataclass(frozen=True)
class Frame:
    image: np.ndarray          # BGR uint8
    at: float                  # time.monotonic() when grabbed
    seq: int

    @property
    def size(self) -> tuple[int, int]:
        return self.image.shape[1], self.image.shape[0]


def frame_difference(a: np.ndarray, b: np.ndarray) -> float:
    """Mean absolute difference per channel, 0..255."""
    if a.shape != b.shape:
        return 255.0
    return float(np.mean(cv2.absdiff(a, b)))


def shows_no_signal(image: np.ndarray, patterns: Iterable[np.ndarray]) -> bool:
    """Whether ``image`` is one of the pictures the capture chain makes with
    nothing on its input: the dongle's own, or a converter's in front of it."""
    return any(frame_difference(image, p) < NO_SIGNAL_MATCH for p in patterns)


class FrameSource(ABC):
    """Newest-frame access plus a ring of the recent past."""

    def __init__(self, ring_seconds: float = RING_SECONDS):
        self._ring: deque[Frame] = deque()
        self._ring_seconds = ring_seconds
        self._lock = threading.Lock()
        self._seq = 0
        self._new = threading.Condition(self._lock)

    def _push(self, image: np.ndarray) -> Frame:
        with self._lock:
            self._seq += 1
            frame = Frame(image, time.monotonic(), self._seq)
            self._ring.append(frame)
            cutoff = frame.at - self._ring_seconds
            while len(self._ring) > 1 and self._ring[0].at < cutoff:
                self._ring.popleft()
            self._new.notify_all()
        return frame

    @abstractmethod
    def _produce(self) -> None:
        """Make a new frame available (poll sources) or do nothing (threaded)."""

    def latest(self) -> Frame | None:
        self._produce()
        with self._lock:
            return self._ring[-1] if self._ring else None

    def next_frame(self, after: Frame | None = None, timeout: float = DEFAULT_TIMEOUT,
                   max_age: float = FRESH_S) -> Frame:
        """A frame newer than ``after``; with no ``after``, the newest frame
        when it is at most ``max_age`` old, else the next one to arrive. A
        feed that stopped (the device unplugged, every frame since being the
        no-signal pattern) times out rather than handing out the last
        picture it saw as the picture now."""
        deadline = time.monotonic() + timeout
        if after is None:
            newest = self.latest()
            if newest is not None and time.monotonic() - newest.at <= max_age:
                return newest
            floor = newest.seq if newest else 0
        else:
            floor = after.seq
        while True:
            frame = self.latest()
            if frame is not None and frame.seq > floor:
                return frame
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureTimeout(f"no new frame within {timeout:.1f} s from {self.describe()['kind']}"
                                     f"{self._stall_note()}")
            self._wait_for_new(min(remaining, 0.05))

    def _wait_for_new(self, seconds: float) -> None:
        with self._lock:
            self._new.wait(seconds)

    def wait_stable(self, agree: int = 2, timeout: float = DEFAULT_TIMEOUT,
                    tolerance: float = STABLE_TOLERANCE) -> Frame:
        """The first frame that ``agree`` consecutive frames agree with."""
        deadline = time.monotonic() + timeout
        last = self.next_frame(timeout=timeout)
        run = 1
        while run < agree:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureTimeout(f"frames never settled within {timeout:.1f} s")
            nxt = self.next_frame(last, timeout=remaining)
            run = run + 1 if frame_difference(last.image, nxt.image) <= tolerance else 1
            last = nxt
        return last

    def wait_change(self, reference: Frame, timeout: float = DEFAULT_TIMEOUT,
                    tolerance: float = STABLE_TOLERANCE) -> Frame:
        deadline = time.monotonic() + timeout
        last = reference
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureTimeout(f"the picture did not change within {timeout:.1f} s")
            last = self.next_frame(last, timeout=remaining)
            if frame_difference(reference.image, last.image) > tolerance:
                return last

    def ring(self) -> list[Frame]:
        with self._lock:
            return list(self._ring)

    def describe(self) -> dict:
        return {"kind": type(self).__name__}

    def _stall_note(self) -> str:
        """Why no new frame came, when the source knows: appended to the
        timeout's message."""
        return ""

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class CvCapture(FrameSource):
    """A capture device through OpenCV, grabbed on a thread."""

    BACKENDS = {"msmf": cv2.CAP_MSMF, "dshow": cv2.CAP_DSHOW, "any": cv2.CAP_ANY}

    def __init__(self, spec: CaptureSpec, backend: str | None = None, discard: int = DISCARD_FIRST,
                 settle: float = SETTLE_S):
        super().__init__()
        self.spec = spec
        self.backend = backend or spec.api or ("dshow" if os.name == "nt" else "any")
        self.index = self._index(spec.device, self.backend)
        self._cap = self._open(spec, self.index, self.backend)
        self._discard = discard
        self._settle_until = time.monotonic() + settle
        self._no_signal = [self._load_pattern(name) for name in spec.no_signal_patterns]
        self.no_signal_frames = 0           # dropped because they were a no-input pattern
        self.last_no_signal: float | None = None
        self._stop = threading.Event()
        self._errors = 0
        self._thread = threading.Thread(target=self._run, name="treadmill-capture", daemon=True)
        self._thread.start()

    @staticmethod
    def _load_pattern(name: str) -> np.ndarray:
        path = Path(name)
        if not path.is_absolute():
            path = data_dir() / "rigs" / path
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise CaptureError(f"no-signal pattern {path} cannot be read")
        return image

    @staticmethod
    def _index(device: int | str, backend: str, names: list[str] | None = None) -> int:
        """The index to open: the rig's own, or the one its device name has
        now (``names``: DirectShow's list, for the self-tests)."""
        if isinstance(device, int):
            return device
        if backend != "dshow":
            raise CaptureError(f"capture device {device!r} is a name, which only the dshow backend looks up")
        try:
            return device_index(device, names)
        except DeviceListError as e:
            raise CaptureError(str(e)) from e

    @staticmethod
    def _open(spec: CaptureSpec, index: int, backend: str) -> cv2.VideoCapture:
        api = CvCapture.BACKENDS.get(backend)
        if api is None:
            raise CaptureError(f"unknown capture backend {backend!r}; one of {', '.join(CvCapture.BACKENDS)}")
        params = [cv2.CAP_PROP_FRAME_WIDTH, spec.width, cv2.CAP_PROP_FRAME_HEIGHT, spec.height,
                  cv2.CAP_PROP_FPS, spec.fps]
        if spec.fourcc:
            params = [cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*spec.fourcc)] + params
        cap = cv2.VideoCapture(index, api, params)
        if not cap.isOpened():
            raise CaptureError(f"capture device {spec.device!r} (index {index}) did not open with {backend}")
        return cap

    def _run(self) -> None:
        skipped = 0
        while not self._stop.is_set():
            ok, image = self._cap.read()
            if not ok or image is None:
                self._errors += 1
                time.sleep(0.02)
                continue
            if skipped < self._discard or time.monotonic() < self._settle_until:
                skipped += 1
                continue
            if shows_no_signal(image, self._no_signal):
                self.no_signal_frames += 1      # the chain's own picture: nothing from the machine is in it
                self.last_no_signal = time.monotonic()
                continue
            self._push(image)

    def _produce(self) -> None:
        pass

    def _stall_note(self) -> str:
        newest, dark = self.latest(), self.last_no_signal
        if dark is None or (newest is not None and newest.at > dark):
            return ""
        return "; the capture chain shows a no-signal picture (nothing on its input)"

    def describe(self) -> dict:
        return {"kind": "CvCapture", "backend": self.backend, "device": self.spec.device, "index": self.index,
                "mode":f"{self.spec.fourcc} {self.spec.width}x{self.spec.height}@{self.spec.fps}",
                "actual": f"{int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x"
                          f"{int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT))}@{self._cap.get(cv2.CAP_PROP_FPS):g}",
                "read_errors": self._errors, "no_signal_frames": self.no_signal_frames}

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._cap.release()


class SyntheticSource(FrameSource):
    """Frames from a callable, one per request: the fake board's screen
    rendered on demand, in the self-tests."""

    def __init__(self, render: Callable[[], np.ndarray]):
        super().__init__()
        self._render = render

    def _produce(self) -> None:
        self._push(self._render())

    def _wait_for_new(self, seconds: float) -> None:
        pass

    def describe(self) -> dict:
        return {"kind": "SyntheticSource"}


class ReplaySource(FrameSource):
    """Recorded frames (images, or a folder of PNGs) handed out in order; the
    last one repeats, so waits on a settled picture terminate."""

    def __init__(self, frames: Iterable[np.ndarray] | Path | str):
        super().__init__()
        if isinstance(frames, (str, Path)):
            paths = sorted(Path(frames).glob("*.png"))
            if not paths:
                raise CaptureError(f"no PNG frames in {frames}")
            frames = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
        self._frames = list(frames)
        if not self._frames:
            raise CaptureError("ReplaySource needs at least one frame")
        self._index = 0

    def _produce(self) -> None:
        self._push(self._frames[min(self._index, len(self._frames) - 1)])
        self._index += 1

    def _wait_for_new(self, seconds: float) -> None:
        pass

    def describe(self) -> dict:
        return {"kind": "ReplaySource", "frames": len(self._frames)}


def open_capture(spec: CaptureSpec, backend: str | None = None) -> FrameSource:
    if spec.backend == "opencv":
        return CvCapture(spec, backend)
    raise CaptureError(f"capture backend {spec.backend!r} is not implemented (opencv is)")


def is_black(image: np.ndarray) -> bool:
    return int(image.max()) <= BLACK_MAX


def check_picture(src: FrameSource, seconds: float = PICTURE_S, timeout: float = DEFAULT_TIMEOUT) -> Frame:
    """The first frame that is not black, watched for ``seconds`` once frames
    arrive. Raises when every frame in that time is black: another camera on
    the device's index (a locked phone's virtual camera delivers black), or
    nothing on the capture's input. Only for a machine known to be showing a
    picture, such as the TR's menu."""
    frame = src.next_frame(timeout=timeout)
    deadline = time.monotonic() + seconds
    while is_black(frame.image):
        if time.monotonic() >= deadline:
            raise CaptureError(f"the capture shows only black for {seconds:.0f} s: is {src.describe()} the capture "
                               "device, with the machine's picture on its input?")
        frame = src.next_frame(frame, timeout=timeout)
    return frame


def save_strip(frames: list[Frame], path: Path | str, columns: int = 6, scale: float = 0.25) -> Path | None:
    """The ring as one PNG, oldest first, for a failure report."""
    if not frames:
        return None
    thumbs = [cv2.resize(f.image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) for f in frames]
    h, w = thumbs[0].shape[:2]
    rows = (len(thumbs) + columns - 1) // columns
    sheet = np.zeros((rows * h, columns * w, 3), np.uint8)
    for i, t in enumerate(thumbs):
        r, c = divmod(i, columns)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = t
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), sheet)
    return path
