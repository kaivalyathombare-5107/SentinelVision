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

    def _open_capture(self) -> cv2.VideoCapture:
        # Force low-latency TCP options for RTSP over LAN/Wi-Fi
        if isinstance(self._source, str) and self._source.lower().startswith("rtsp://"):
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = (
                "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0"
            )
            cap = cv2.VideoCapture(self._source, cv2.CAP_FFMPEG)
        else:
            cap = cv2.VideoCapture(self._source)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _capture_loop(self) -> None:
        backoff = 1.0
        while self._running:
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
            backoff = 1.0
            fps_win_start = time.time()
            fps_win_frames = 0

            while self._running:
                ok, frame = cap.read()
                if not ok or frame is None:
                    self._connected = False
                    with self._cond:
                        self._cond.notify_all()
                    logger.warning("Stream interrupted for %s. Reconnecting...", self._source)
                    break

                now = time.time()
                fps_win_frames += 1
                win_elapsed = now - fps_win_start
                if win_elapsed >= 1.0:
                    measured_fps = fps_win_frames / win_elapsed
                    self._capture_fps = round(measured_fps, 1)
                    fps_win_start = now
                    fps_win_frames = 0

                # Update 1-slot drop-oldest queue
                if self._frame_queue.full():
                    try:
                        self._frame_queue.get_nowait()
                    except queue.Empty:
                        pass
                try:
                    self._frame_queue.put_nowait(frame)
                except queue.Full:
                    pass

                # Update shared atomic slot and wake waiting consumers immediately
                with self._cond:
                    self._frame = frame
                    self._frame_seq += 1
                    self._last_frame_time = now
                    self._cond.notify_all()

            cap.release()
            if self._running:
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
