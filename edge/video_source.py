"""Frame sources for the vision pipeline.

- A webcam index (0, 1, ...) or an RTSP URL goes through OpenCV, as before.
- The bridge's own stream, http://<phone-ip>:8765/v1/video, is raw H.264 with no container,
  which OpenCV can't open reliably. It is decoded with PyAV instead.

Every source has the same small interface: read() -> (ok, bgr_frame) and release().
"""

from __future__ import annotations

import threading
import time

import cv2
import numpy as np


def is_bridge_http(source: int | str) -> bool:
    return isinstance(source, str) and source.lower().startswith(("http://", "https://"))


def is_aircraft_feed(source: int | str) -> bool:
    """True for a stream that comes from the drone (bridge HTTP or RTSP), not a laptop webcam."""
    return isinstance(source, str) and source.lower().startswith(("http://", "https://", "rtsp://", "rtsps://"))


class OpenCvSource:
    def __init__(self, source: int | str) -> None:
        self._capture = (
            cv2.VideoCapture(source, cv2.CAP_FFMPEG) if isinstance(source, str) else cv2.VideoCapture(source)
        )
        if not self._capture.isOpened():
            raise OSError(f"Could not open video source {source!r}; check the camera index or stream URL")
        self._capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def read(self) -> tuple[bool, np.ndarray | None]:
        return self._capture.read()

    def release(self) -> None:
        self._capture.release()


class BridgeHttpSource:
    """Decodes GET /v1/video on a background thread and always hands out the newest frame.

    Old frames are dropped rather than queued, so the controller never steers by a picture
    that is seconds out of date. If the stream drops (Wi-Fi blip, bridge restart), it reconnects;
    read() returns (False, None) once no new frame has arrived for frame_timeout_s.
    """

    def __init__(self, url: str, frame_timeout_s: float = 3.0, open_timeout_s: float = 10.0) -> None:
        import av  # imported here so webcam-only use doesn't need PyAV

        self._av = av
        self._url = url
        self._frame_timeout_s = frame_timeout_s
        self._lock = threading.Condition()
        self._frame: np.ndarray | None = None
        self._frame_id = 0
        self._read_id = 0
        self._error: str | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bridge-video", daemon=True)
        self._thread.start()

        deadline = time.monotonic() + open_timeout_s
        with self._lock:
            while self._frame is None and time.monotonic() < deadline:
                self._lock.wait(timeout=0.2)
            if self._frame is None:
                self._stop.set()
                reason = f": {self._error}" if self._error else ""
                raise OSError(f"No video from {url} within {open_timeout_s:.0f} s{reason}. "
                              "Check the bridge URL, and try ?feed=transcoded if it connects but nothing decodes.")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                container = self._av.open(
                    self._url, format="h264",
                    options={"fflags": "nobuffer", "flags": "low_delay", "timeout": "5000000"},
                )
                try:
                    for frame in container.decode(video=0):
                        if self._stop.is_set():
                            break
                        image = frame.to_ndarray(format="bgr24")
                        with self._lock:
                            self._frame = image
                            self._frame_id += 1
                            self._error = None
                            self._lock.notify_all()
                finally:
                    container.close()
            except Exception as exc:  # network error, bridge restarted, viewer dropped for lagging
                with self._lock:
                    self._error = str(exc)
            if not self._stop.is_set():
                time.sleep(0.5)  # then reconnect; decoding resumes at the next keyframe

    def read(self) -> tuple[bool, np.ndarray | None]:
        deadline = time.monotonic() + self._frame_timeout_s
        with self._lock:
            while self._frame_id == self._read_id and not self._stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, None
                self._lock.wait(timeout=remaining)
            if self._frame is None:
                return False, None
            self._read_id = self._frame_id
            return True, self._frame

    def release(self) -> None:
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
        self._thread.join(timeout=2.0)


def open_source(source: int | str):
    if is_bridge_http(source):
        return BridgeHttpSource(source)
    return OpenCvSource(source)
