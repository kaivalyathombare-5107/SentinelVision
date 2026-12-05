import logging
import os
import queue
import threading
import time
from typing import Optional, Tuple, Union

import cv2
import numpy as np

logger = logging.getLogger("rtsp_stream")


class RTSPCaptureThread:
    """
    24/7 CCTV stream reader decoupled from inference & streaming:
    - Runs in a dedicated daemon thread continuously draining frames from the camera
      so OS / FFmpeg / RTSP buffers never back up.
    - Maintains a 1-slot drop-oldest queue plus a monotonic frame sequence and Condition
      so multiple consumers (ML thread + stream encoder thread) always wake up immediately
      for the freshest frame without blocking capture.
    - Automatically reconnects with exponential backoff if the camera drops.
    """

    def __init__(self, source: Union[str, int]):
        self._source = self._parse_source(source)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._frame_queue: queue.Queue = queue.Queue(maxsize=1)
        self._frame: Optional[np.ndarray] = None
        self._frame_seq: int = 0
        self._last_frame_time: float = 0.0
        self._capture_fps: float = 0.0
        self._fps_win_start: float = time.time()
        self._fps_win_frames: int = 0
        self._connected: bool = False
        self._running: bool = False
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _parse_source(source: Union[str, int]) -> Union[str, int]:
        if isinstance(source, int):
            return source
        s = str(source).strip()
        return int(s) if s.isdigit() else s

    @property
    def is_mobile_ingest(self) -> bool:
        return isinstance(self._source, str) and self._source.lower().startswith("mobile://")

    @property
    def source(self) -> Union[str, int]:
        return self._source

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def capture_fps(self) -> float:
        return self._capture_fps

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True, name="CameraCapture")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        with self._cond:
            self._cond.notify_all()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._connected = False

    def switch_source(self, new_source: Union[str, int]) -> None:
        self.stop()
        self._source = self._parse_source(new_source)
        with self._cond:
            self._frame = None
            self._frame_seq = 0
            while not self._frame_queue.empty():
                try:
                    self._frame_queue.get_nowait()
                except queue.Empty:
                    break
            self._cond.notify_all()
        self.start()

    def read_latest(self, copy: bool = True) -> Tuple[bool, Optional[np.ndarray]]:
        with self._lock:
            if self._frame is None:
                return False, None
            return True, (self._frame.copy() if copy else self._frame)

    def wait_for_frame(
        self, last_seq: int, timeout: float = 0.25, copy: bool = True
    ) -> Tuple[bool, Optional[np.ndarray], int, float]:
        """
        Block until a newer frame than `last_seq` arrives or timeout elapses.
        Returns: (ok, frame, frame_seq, capture_timestamp).
        """
        with self._cond:
            if self._frame_seq == last_seq and self._running:
                self._cond.wait(timeout=timeout)
            if self._frame is None or not self._connected:
                return False, None, self._frame_seq, self._last_frame_time
            frame_out = self._frame.copy() if copy else self._frame
            return True, frame_out, self._frame_seq, self._last_frame_time

    def pop_queued_frame(self, timeout: float = 0.1) -> Tuple[bool, Optional[np.ndarray]]:
        """Direct 1-slot queue consumer API (drops stale frames automatically)."""
        try:
            frame = self._frame_queue.get(timeout=timeout)
            return True, frame
        except queue.Empty:
            return False, None

    def _publish_frame(self, frame: np.ndarray) -> None:
        """Store freshest frame in 1-slot drop-oldest queue and wake consumers."""
        now = time.time()
        self._fps_win_frames += 1
        win_elapsed = now - self._fps_win_start
        if win_elapsed >= 1.0:
            self._capture_fps = round(self._fps_win_frames / win_elapsed, 1)
            self._fps_win_start = now
            self._fps_win_frames = 0

        if self._frame_queue.full():
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self._frame_queue.put_nowait(frame)
        except queue.Full:
            pass

        with self._cond:
            self._frame = frame
            self._frame_seq += 1
            self._last_frame_time = now
            self._connected = True
            self._cond.notify_all()

    def push_external_frame(self, frame: np.ndarray) -> None:
        """Accept a decoded frame pushed from a mobile device camera over WebSocket."""
        if not self._running or frame is None:
            return
        self._publish_frame(frame)

    def set_disconnected(self) -> None:
        with self._cond:
            self._connected = False
            self._capture_fps = 0.0
            self._cond.notify_all()

    def _open_capture(self) -> cv2.VideoCapture:
        # Force low-latency FFMPEG transport for network CCTV (RTSP/RTSPS) & mobile IP streams (HTTP/MJPEG)
        if isinstance(self._source, str):
            lower = self._source.lower()
            if lower.startswith(("rtsp://", "rtsps://")):
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                    "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0"
                )
                cap = cv2.VideoCapture(self._source, cv2.CAP_FFMPEG)
            elif lower.startswith(("http://", "https://", "rtmp://")):
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                    "fflags;nobuffer|flags;low_delay|max_delay;0"
                )
                cap = cv2.VideoCapture(self._source, cv2.CAP_FFMPEG)
            else:
                cap = cv2.VideoCapture(self._source)
        else:
            cap = cv2.VideoCapture(self._source)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _capture_loop(self) -> None:
        backoff = 1.0
        while self._running:
            if self.is_mobile_ingest:
                # Passive ingest mode: frames arrive via push_external_frame() over /ws/camera-ingest
                with self._cond:
                    if self._connected and (time.time() - self._last_frame_time > 5.0):
                        self._connected = False
                        self._capture_fps = 0.0
                        self._cond.notify_all()
                time.sleep(0.5)
                continue

            cap = self._open_capture()
            if not cap.isOpened():
                self._connected = False
                with self._cond:
                    self._cond.notify_all()
                logger.warning("Failed to connect to camera %s. Retrying in %.1fs...", self._source, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
                continue

            logger.info("Connected to camera source: %s", self._source)
            self._connected = True
            self._fps_win_start = time.time()
            self._fps_win_frames = 0
            backoff = 1.0

            while self._running and not self.is_mobile_ingest:
                ok, frame = cap.read()
                if not ok or frame is None:
                    self._connected = False
                    with self._cond:
                        self._cond.notify_all()
                    logger.warning("Stream interrupted for %s. Reconnecting...", self._source)
                    break
                self._publish_frame(frame)

            cap.release()
            if self._running:
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
