import hashlib
import logging
import math
import os
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import cv2
import numpy as np
import torch
from ultralytics import YOLO

from cache import cache_store
from config import settings
from database import SurveillanceDB
from ml.recognizer import FaceDetection, VisitorRecognizer
from ml.rtsp_stream import RTSPCaptureThread
from storage import storage

logger = logging.getLogger("pipeline")


def _verify_file_checksum(filepath: str, expected_sha256: str, label: str) -> bool:
    """Verify file SHA256 checksum against expected value."""
    if not expected_sha256:
        logger.warning("No checksum configured for %s (%s); skipping verification", label, filepath)
        return True
    if not os.path.exists(filepath):
        logger.error("%s not found: %s", label, filepath)
        return False
    try:
        with open(filepath, "rb") as f:
            file_hash = hashlib.sha256(f.read()).hexdigest()
        if file_hash.lower() != expected_sha256.lower():
            logger.error(
                "CHECKSUM MISMATCH for %s: expected %s, got %s. Possible supply chain attack!",
                label, expected_sha256, file_hash
            )
            return False
        logger.info("Checksum verified for %s: %s", label, file_hash[:16] + "...")
        return True
    except Exception as exc:
        logger.error("Failed to verify checksum for %s: %s", label, exc)
        return False


@dataclass
class OverlayBox:
    """Thread-safe rendering metadata for a single tracked person overlay."""

    visitor_id: int
    box: Tuple[int, int, int, int]
    color: Tuple[int, int, int]
    tag: str


@dataclass
class CachedVisitor:
    """In-memory visitor embedding gallery entry avoiding DB queries per frame."""

    visitor_id: int
    name: str
    gallery: List[np.ndarray]
    last_seen_ts: float
    visit_count: int


class ActiveSpatialTrack:
    """Represents a physically tracked person currently active in front of the camera."""

    def __init__(
        self,
        visitor_id: int,
        name: str,
        is_recurring: bool,
        bbox: List[int],
        gallery: List[np.ndarray],
    ):
        self.visitor_id = visitor_id
        self.name = name
        self.is_recurring = is_recurring
        self.last_bbox = bbox
        self.last_centroid = ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)
        self.last_seen_ts = time.time()
        self.gallery = gallery
        self.last_gallery_update = time.time()
        self.last_db_presence_update = time.time()


class CandidateSpatialTrack:
    """Debounces newly observed faces across multiple stable frames before creating a visitor."""

    def __init__(self, bbox: List[int]):
        self.first_seen_ts = time.time()
        self.last_seen_ts = time.time()
        self.last_bbox = bbox
        self.last_centroid = ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)
        self.stable_sharp_frames = 0
        self.embeddings: List[np.ndarray] = []
        self.best_face_chip: Optional[np.ndarray] = None
        self.best_sharpness: float = 0.0


def compute_box_iou(boxA: List[int], boxB: List[int]) -> float:
    xA = max(boxA[0], boxB[0])
    yA = max(boxA[1], boxB[1])
    xB = min(boxA[2], boxB[2])
    yB = min(boxA[3], boxB[3])
    interArea = max(0, xB - xA) * max(0, yB - yA)
    boxAArea = max(1, (boxA[2] - boxA[0]) * (boxA[3] - boxA[1]))
    boxBArea = max(1, (boxB[2] - boxB[0]) * (boxB[3] - boxB[1]))
    return interArea / float(boxAArea + boxBArea - interArea + 1e-6)


class SurveillancePipeline:
    """
    High-throughput decoupled 24/7 surveillance pipeline:
    1. Camera Capture Thread (RTSPCaptureThread): continuously drains frames into 1-slot buffer.
    2. Stream Render Thread (_stream_loop): draws latest overlays & encodes scaled MJPEG (Q60) at ~25-30 FPS.
    3. ML Inference Thread (_inference_loop): runs YOLO (imgsz=480, interval skipping) + throttled ArcFace
       against an in-memory visitor cache — zero blocking network I/O on frame threads.
    4. Async Cloud Worker Thread (_cloud_worker_loop): asynchronously uploads snapshots/thumbnails to Neon S3
       and persists occurrence metadata to Neon PostgreSQL, then triggers WebSocket alerts.
    """

    def __init__(
        self,
        db: SurveillanceDB,
        event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        user_id: int = 1,
        org_id: str = "org_default",
        camera_id: str = "cam-01",
        camera_source: Optional[str] = None,
        shared_recognizer: Optional[VisitorRecognizer] = None,
    ):
        self.db = db
        self.event_callback = event_callback
        self._user_id: int = user_id
        self._org_id: str = org_id
        self._camera_id: str = camera_id

        # Prevent OpenMP / OpenCV CPU thread thrashing on hybrid laptop CPUs
        if not torch.cuda.is_available():
            try:
                torch.set_num_threads(max(1, settings.TORCH_NUM_THREADS))
                cv2.setNumThreads(2)
                logger.info(
                    "CPU threads tuned: PyTorch=%d, OpenCV=%d, OMP_WAIT_POLICY=%s.",
                    torch.get_num_threads(),
                    cv2.getNumThreads(),
                    os.getenv("OMP_WAIT_POLICY", "default"),
                )
            except Exception as exc:
                logger.warning("Could not adjust CPU thread count: %s", exc)

        self.stream = RTSPCaptureThread(camera_source if camera_source is not None else settings.CAMERA_SOURCE)
        self.recognizer = shared_recognizer if shared_recognizer is not None else VisitorRecognizer()

        self.model = self._load_yolo_model(settings.YOLO_MODEL, settings.YOLO_IMGSZ)

        self._running = False
        self._inference_thread: Optional[threading.Thread] = None
        self._stream_thread: Optional[threading.Thread] = None
        self._cloud_thread: Optional[threading.Thread] = None

        # Encoded MJPEG frame sharing
        self._frame_lock = threading.Lock()
        self._jpeg_cond = threading.Condition(self._frame_lock)
        self._annotated_jpeg: Optional[bytes] = None
        self._jpeg_seq: int = 0

        # Overlay state shared between ML thread and Stream render thread
        self._overlay_lock = threading.Lock()
        self._latest_overlays: List[OverlayBox] = []
        self._overlay_src_size: Tuple[int, int] = (640, 480)

        # Tracking + In-memory cache state
        self._track_lock = threading.Lock()
        self._active_tracks: Dict[int, ActiveSpatialTrack] = {}
        self._candidate_tracks: List[CandidateSpatialTrack] = []
        self._bytetrack_to_visitor: Dict[int, int] = {}
        self._known_cache: Dict[int, CachedVisitor] = {}
        self._cache_loaded = False
        self._next_temp_counter = 1
        self._temp_to_real_id: Dict[int, int] = {}

        # Non-blocking queue for S3 uploads & Neon PostgreSQL writes
        self._cloud_queue: queue.Queue = queue.Queue(maxsize=128)

        # Metrics & stage timing telemetry
        self.active_in_frame: int = 0
        self.fps: float = 0.0  # ML inference FPS
        self.stream_fps: float = 0.0  # Encoded MJPEG stream FPS
        self._telemetry_lock = threading.Lock()
        self._telemetry: Dict[str, float] = {
            "capture_fps": 0.0,
            "stream_fps": 0.0,
            "ml_fps": 0.0,
            "yolo_ms": 0.0,
            "reid_ms": 0.0,
            "encode_ms": 0.0,
            "capture_age_ms": 0.0,
            "cloud_io_ms": 0.0,
            "cloud_queue_depth": 0.0,
        }

    @staticmethod
    def _load_yolo_model(model_name: str, imgsz: int) -> YOLO:
        """Load ONNX-accelerated YOLO model on CPU when enabled; fallback cleanly to PyTorch .pt.
        Verifies SHA256 checksums if configured (VERIFY_MODEL_CHECKSUMS=true)."""
        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pt_path = (
            model_name
            if os.path.isabs(model_name) or os.path.exists(model_name)
            else os.path.join(backend_dir, model_name)
        )

        # Verify .pt checksum if configured
        if settings.VERIFY_MODEL_CHECKSUMS and settings.YOLO_PT_SHA256:
            if not _verify_file_checksum(pt_path, settings.YOLO_PT_SHA256, "YOLO .pt model"):
                raise RuntimeError(f"Model integrity check failed for {pt_path}. Aborting.")

        if settings.YOLO_USE_ONNX and not torch.cuda.is_available() and pt_path.endswith(".pt"):
            onnx_path = os.path.splitext(pt_path)[0] + ".onnx"
            if not os.path.exists(onnx_path) and os.path.exists(pt_path):
                try:
                    logger.info("Exporting %s to ONNX (imgsz=%d) for accelerated CPU inference...", pt_path, imgsz)
                    exported = YOLO(pt_path).export(format="onnx", imgsz=imgsz, simplify=False)
                    if exported and os.path.exists(str(exported)):
                        onnx_path = str(exported)
                except Exception as exc:
                    logger.warning("ONNX export skipped (%s); falling back to PyTorch .pt.", exc)
            if os.path.exists(onnx_path):
                # Verify .onnx checksum if configured
                if settings.VERIFY_MODEL_CHECKSUMS and settings.YOLO_ONNX_SHA256:
                    if not _verify_file_checksum(onnx_path, settings.YOLO_ONNX_SHA256, "YOLO .onnx model"):
                        raise RuntimeError(f"Model integrity check failed for {onnx_path}. Aborting.")
                logger.info("Loading ONNX-accelerated YOLO model: %s (imgsz=%d)", onnx_path, imgsz)
                return YOLO(onnx_path, task="detect")

        logger.info("Loading PyTorch YOLO model: %s", pt_path)
        return YOLO(pt_path)

    # ------------------------------------------------------------------
    # Lifecycle & Control
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.stream.start()
        self._cloud_thread = threading.Thread(target=self._cloud_worker_loop, daemon=True, name="CloudWorker")
        self._inference_thread = threading.Thread(target=self._inference_loop, daemon=True, name="MLInference")
        self._stream_thread = threading.Thread(target=self._stream_loop, daemon=True, name="StreamEncoder")
        self._cloud_thread.start()
        self._inference_thread.start()
        self._stream_thread.start()
        # Trigger initial non-blocking DB cache warm-up
        self._enqueue_cloud_task({"type": "refresh_cache"})

    def stop(self) -> None:
        self._running = False
        self._flush_presence_now()
        self.stream.stop()
        with self._jpeg_cond:
            self._jpeg_cond.notify_all()
        for t in (self._inference_thread, self._stream_thread, self._cloud_thread):
            if t and t.is_alive():
                t.join(timeout=3.0)

    def switch_camera(self, new_source: str) -> None:
        self.reset_tracks()
        self.stream.switch_source(new_source)

    def reset_tracks(self) -> None:
        with self._track_lock:
            self._active_tracks.clear()
            self._candidate_tracks.clear()
            self._bytetrack_to_visitor.clear()
        with self._overlay_lock:
            self._latest_overlays = []
        self.active_in_frame = 0

    def clear_cache(self) -> None:
        """Clear in-memory visitor cache when tenant surveillance data is wiped."""
        with self._track_lock:
            self._known_cache.clear()
            self._temp_to_real_id.clear()
            self._active_tracks.clear()
            self._candidate_tracks.clear()
            self._bytetrack_to_visitor.clear()
        with self._overlay_lock:
            self._latest_overlays = []
        self.active_in_frame = 0

    def update_visitor_name(self, visitor_id: int, new_name: str) -> None:
        """Immediately reflect renamed visitor in live video overlays and memory cache."""
        with self._track_lock:
            if visitor_id in self._known_cache:
                self._known_cache[visitor_id].name = new_name
            if visitor_id in self._active_tracks:
                self._active_tracks[visitor_id].name = new_name
        with self._overlay_lock:
            for ov in self._latest_overlays:
                if ov.visitor_id == visitor_id:
                    is_rec = "RECURRING" in ov.tag
                    ov.tag = f"{new_name} ({'RECURRING' if is_rec else 'VISITOR'})"

    def get_latest_jpeg(self) -> Optional[bytes]:
        with self._frame_lock:
            return self._annotated_jpeg

    def get_latest_jpeg_with_seq(self) -> Tuple[Optional[bytes], int]:
        with self._frame_lock:
            return self._annotated_jpeg, self._jpeg_seq

    def wait_for_jpeg(self, last_seq: int, timeout: float = 0.25) -> Tuple[Optional[bytes], int]:
        """Block until a newer encoded JPEG than `last_seq` is available or timeout."""
        with self._jpeg_cond:
            if self._jpeg_seq == last_seq and self._running:
                self._jpeg_cond.wait(timeout=timeout)
            return self._annotated_jpeg, self._jpeg_seq

    def get_telemetry(self) -> Dict[str, float]:
        with self._telemetry_lock:
            snap = dict(self._telemetry)
        snap["capture_fps"] = self.stream.capture_fps
        snap["stream_fps"] = self.stream_fps
        snap["ml_fps"] = self.fps
        snap["cloud_queue_depth"] = float(self._cloud_queue.qsize())
        return snap

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _make_placeholder_jpeg(message: str) -> bytes:
        canvas = np.zeros((360, 640, 3), dtype=np.uint8)
        cv2.putText(canvas, "SENTINEL VISION 24/7", (145, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 229, 255), 2)
        cv2.putText(canvas, message, (115, 205), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (180, 180, 180), 1)
        ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
        return buf.tobytes() if ok else b""

    def _enqueue_cloud_task(self, task: Dict[str, Any]) -> None:
        """Push S3/DB work onto non-blocking background queue."""
        task_type = task.get("type")
        # Shed low-priority presence pings if queue starts filling up
        if task_type == "presence" and self._cloud_queue.qsize() > 24:
            return
        try:
            self._cloud_queue.put_nowait(task)
        except queue.Full:
            if task_type != "presence":
                logger.warning("Cloud worker queue full (%d); dropping %s task.", self._cloud_queue.qsize(), task_type)

    def _load_cache_from_db(self) -> None:
        try:
            rows = self.db.get_all_embeddings("insightface_arcface", org_id=self._org_id)
            loaded: Dict[int, CachedVisitor] = {}
            now = time.time()
            for vid, vname, gallery_vecs, vlast_seen, vcount in rows:
                try:
                    last_epoch = datetime.fromisoformat(str(vlast_seen)).timestamp()
                except Exception:
                    last_epoch = now - settings.VISIT_COOLDOWN_SECONDS - 1.0
                loaded[vid] = CachedVisitor(
                    visitor_id=vid,
                    name=vname,
                    gallery=gallery_vecs,
                    last_seen_ts=last_epoch,
                    visit_count=vcount,
                )
            with self._track_lock:
                # Preserve any unsynced negative temporary entries still pending DB insertion
                pending = {k: v for k, v in self._known_cache.items() if k < 0}
                self._known_cache = {**loaded, **pending}
                self._cache_loaded = True
            logger.debug("In-memory visitor cache refreshed (%d known visitors).", len(loaded))
        except Exception as exc:
            logger.warning("Failed to refresh visitor cache from Neon DB: %s", exc)

    # ------------------------------------------------------------------
    # Thread 4: Async Cloud Worker (S3 + Neon DB + WebSocket)
    # ------------------------------------------------------------------

    def _resolve_real_visitor_id(self, vid: int) -> Optional[int]:
        if vid > 0:
            return vid
        with self._track_lock:
            return self._temp_to_real_id.get(vid)

    def _flush_presence_now(self) -> None:
        """Flush buffered presence heartbeats to Neon Postgres in one bulk UNNEST query."""
        batch = cache_store.drain_presence_batch()
        if not batch:
            return
        try:
            self.db.flush_presence_batch(batch)
        except Exception as exc:
            logger.warning("Presence batch flush failed (%d items); re-queuing: %s", len(batch), exc)
            cache_store.requeue_presence_batch(batch)

    def _enrich_event_urls(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Attach short-lived direct presigned S3 URLs when keys exist to bypass API proxy load."""
        snap_key = event.get("snapshot_key")
        thumb_key = event.get("thumbnail_key")
        if snap_key:
            event["presigned_snapshot_url"] = storage.get_cached_presigned_url(snap_key)
        if thumb_key:
            event["presigned_thumbnail_url"] = storage.get_cached_presigned_url(thumb_key)
        return event

    def _cloud_worker_loop(self) -> None:
        last_cache_sync = time.time()
        last_presence_flush = time.time()
        presence_interval = max(10.0, float(settings.PRESENCE_FLUSH_INTERVAL_SECONDS))

        while self._running:
            now = time.time()
            if now - last_cache_sync > 60.0:
                self._load_cache_from_db()
                last_cache_sync = now
            if now - last_presence_flush >= presence_interval:
                self._flush_presence_now()
                last_presence_flush = now

            try:
                task = self._cloud_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            t0 = time.perf_counter()
            ttype = task.get("type")
            try:
                if ttype == "refresh_cache":
                    self._load_cache_from_db()
                    last_cache_sync = time.time()

                elif ttype == "presence":
                    real_vid = self._resolve_real_visitor_id(task["visitor_id"])
                    if real_vid is not None:
                        if task.get("gallery_embeddings") is not None:
                            self.db.update_visitor_presence(
                                visitor_id=real_vid,
                                gallery_embeddings=task.get("gallery_embeddings"),
                            )
                        else:
                            cache_store.buffer_presence(real_vid, time.time())

                elif ttype == "occurrence":
                    real_vid = self._resolve_real_visitor_id(task["visitor_id"])
                    if real_vid is not None:
                        upload_res = storage.upload_snapshot(
                            task["chip"], org_id=self._org_id, camera_id=self._camera_id
                        )
                        event = self.db.record_occurrence(
                            visitor_id=real_vid,
                            track_id=task["track_id"],
                            confidence=task["confidence"],
                            is_recurring=task["is_recurring"],
                            org_id=self._org_id,
                            user_id=self._user_id,
                            camera_id=self._camera_id,
                            snapshot_key=upload_res["snapshot_key"],
                            thumbnail_key=upload_res["thumbnail_key"],
                            snapshot_url=upload_res["snapshot_url"],
                            thumbnail_url=upload_res["thumbnail_url"],
                            increment_visit=task.get("increment_visit", True),
                            gallery_embeddings=task.get("gallery_embeddings"),
                        )
                        event = self._enrich_event_urls(event)
                        cache_store.bump_org_version(self._org_id)
                        cache_store.push_temp_occurrence(
                            self._org_id, event, settings.SNAPSHOT_RETENTION_HOURS * 3600
                        )
                        if self.event_callback:
                            self.event_callback(event)

                elif ttype == "create_visitor":
                    temp_vid = task["temp_vid"]
                    upload_res = storage.upload_snapshot(
                        task["chip"], org_id=self._org_id, camera_id=self._camera_id
                    )
                    created = self.db.create_visitor(
                        embedding=task["base_embedding"],
                        embedding_type="insightface_arcface",
                        org_id=self._org_id,
                        user_id=self._user_id,
                        snapshot_key=upload_res["snapshot_key"],
                        thumbnail_key=upload_res["thumbnail_key"],
                        snapshot_url=upload_res["snapshot_url"],
                        thumbnail_url=upload_res["thumbnail_url"],
                    )
                    real_vid = created["id"]
                    real_name = created["name"]

                    # Atomically migrate temp_vid -> real_vid across tracking & cache maps
                    with self._track_lock:
                        self._temp_to_real_id[temp_vid] = real_vid
                        if temp_vid in self._active_tracks:
                            act = self._active_tracks.pop(temp_vid)
                            act.visitor_id = real_vid
                            act.name = real_name
                            self._active_tracks[real_vid] = act
                        for k_tid, mapped_vid in list(self._bytetrack_to_visitor.items()):
                            if mapped_vid == temp_vid:
                                self._bytetrack_to_visitor[k_tid] = real_vid
                        if temp_vid in self._known_cache:
                            cv_entry = self._known_cache.pop(temp_vid)
                            cv_entry.visitor_id = real_vid
                            cv_entry.name = real_name
                            self._known_cache[real_vid] = cv_entry
                    with self._overlay_lock:
                        for ov in self._latest_overlays:
                            if ov.visitor_id == temp_vid:
                                ov.visitor_id = real_vid
                                ov.tag = f"{real_name} (VISITOR)"

                    event = self.db.record_occurrence(
                        visitor_id=real_vid,
                        track_id=task["track_id"],
                        confidence=task["confidence"],
                        is_recurring=False,
                        org_id=self._org_id,
                        user_id=self._user_id,
                        camera_id=self._camera_id,
                        snapshot_key=upload_res["snapshot_key"],
                        thumbnail_key=upload_res["thumbnail_key"],
                        snapshot_url=upload_res["snapshot_url"],
                        thumbnail_url=upload_res["thumbnail_url"],
                        increment_visit=False,
                        gallery_embeddings=task["initial_gallery"],
                    )
                    event = self._enrich_event_urls(event)
                    cache_store.bump_org_version(self._org_id)
                    cache_store.push_temp_occurrence(
                        self._org_id, event, settings.SNAPSHOT_RETENTION_HOURS * 3600
                    )
                    if self.event_callback:
                        self.event_callback(event)
            except Exception as exc:
                logger.error("Cloud worker failed executing %s: %s", ttype, exc)
            finally:
                dt_ms = (time.perf_counter() - t0) * 1000.0
                if ttype != "refresh_cache":
                    with self._telemetry_lock:
                        prev = self._telemetry["cloud_io_ms"]
                        self._telemetry["cloud_io_ms"] = round(dt_ms if prev == 0 else (0.7 * prev + 0.3 * dt_ms), 1)
                self._cloud_queue.task_done()

    # ------------------------------------------------------------------
    # Spatial Tracking & Face Re-Identification (Pure In-Memory)
    # ------------------------------------------------------------------

    def _find_spatial_active_match(
        self,
        box: List[int],
        claimed_ids: Set[int],
    ) -> Optional[ActiveSpatialTrack]:
        now = time.time()
        best_track: Optional[ActiveSpatialTrack] = None
        best_iou = 0.0

        for track in list(self._active_tracks.values()):
            if track.visitor_id in claimed_ids:
                continue
            if now - track.last_seen_ts > 1.5:
                continue
            iou = compute_box_iou(box, track.last_bbox)
            if iou >= 0.30 and iou > best_iou:
                best_iou = iou
                best_track = track

        return best_track

    def _find_or_create_candidate(self, box: List[int], centroid: Tuple[float, float]) -> CandidateSpatialTrack:
        now = time.time()
        best_cand: Optional[CandidateSpatialTrack] = None
        best_iou = 0.0

        for cand in self._candidate_tracks:
            if now - cand.last_seen_ts > 2.0:
                continue
            iou = compute_box_iou(box, cand.last_bbox)
            if iou >= 0.25 and (iou > best_iou or best_cand is None):
                best_iou = iou
                best_cand = cand

        if best_cand is not None:
            best_cand.last_seen_ts = now
            best_cand.last_bbox = box
            best_cand.last_centroid = centroid
            return best_cand

        new_cand = CandidateSpatialTrack(box)
        self._candidate_tracks.append(new_cand)
        return new_cand

    def _resolve_detection(
        self,
        frame: np.ndarray,
        box: List[int],
        tid: int,
        conf: float,
        claimed_ids: Set[int],
    ) -> Tuple[int, str, bool, str]:
        """
        Matches or registers a detected person strictly in-memory (< 15ms when extracting face,
        < 0.1ms when already active) and pushes DB/S3 operations to the async cloud worker.
        """
        now = time.time()
        centroid = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)

        # 1. SPATIAL MOTION KNOWINGNESS (Fast path — zero DB calls)
        with self._track_lock:
            matched_active: Optional[ActiveSpatialTrack] = None
            if tid in self._bytetrack_to_visitor:
                vid = self._bytetrack_to_visitor[tid]
                if vid in self._active_tracks and vid not in claimed_ids:
                    matched_active = self._active_tracks[vid]

            if matched_active is None:
                matched_active = self._find_spatial_active_match(box, claimed_ids)
                if matched_active is not None:
                    self._bytetrack_to_visitor[tid] = matched_active.visitor_id

        if matched_active is not None:
            matched_active.last_seen_ts = now
            matched_active.last_bbox = box
            matched_active.last_centroid = centroid

            # Buffer presence heartbeat in RAM/cache (flushed in bulk every 60s instead of every 5s)
            if matched_active.visitor_id > 0 and now - matched_active.last_db_presence_update > 5.0:
                matched_active.last_db_presence_update = now
                cache_store.buffer_presence(matched_active.visitor_id, now)

            # Opportunistic multi-pose gallery learning every 2.5s
            if matched_active.visitor_id > 0 and now - matched_active.last_gallery_update > 2.5:
                matched_active.last_gallery_update = now
                face = self.recognizer.extract_face(frame, person_box=tuple(box))
                if face is not None and not face.is_blurry and matched_active.gallery:
                    base_emb = matched_active.gallery[0]
                    sim_to_base = self.recognizer.cosine_similarity(face.embedding, base_emb)
                    min_sim = min(self.recognizer.cosine_similarity(face.embedding, g) for g in matched_active.gallery)
                    max_sim = max(self.recognizer.cosine_similarity(face.embedding, g) for g in matched_active.gallery)
                    if sim_to_base >= 0.50 and min_sim >= 0.42 and max_sim < 0.85:
                        matched_active.gallery.append(face.embedding)
                        if len(matched_active.gallery) > self.recognizer.N_GALLERY:
                            matched_active.gallery.pop(1)
                        self._enqueue_cloud_task({
                            "type": "presence",
                            "visitor_id": matched_active.visitor_id,
                            "gallery_embeddings": [v.copy() for v in matched_active.gallery],
                        })

            return matched_active.visitor_id, matched_active.name, matched_active.is_recurring, "TRACKED"

        # 2. FACE DETECTION & QUALITY GATE
        face = self.recognizer.extract_face(frame, person_box=tuple(box))
        if face is None:
            return -1, "Scanning...", False, "NO_FACE"
        if face.is_blurry:
            return -1, "Moving...", False, "MOTION_BLUR"

        # 3. MATCH AGAINST IN-MEMORY KNOWN VISITORS CACHE (0ms DB latency)
        with self._track_lock:
            known_snapshot = list(self._known_cache.values())

        best_match: Optional[CachedVisitor] = None
        best_score = -1.0
        for entry in known_snapshot:
            if entry.visitor_id in claimed_ids:
                continue
            is_match, score = self.recognizer.match_gallery(
                face.embedding, entry.gallery, settings.REID_SIMILARITY_THRESHOLD
            )
            if is_match and score > best_score:
                best_score = score
                best_match = entry

        if best_match is not None:
            return self._handle_known_match(best_match, face.embedding, face.face_chip, box, tid, conf, now)

        # 4. CANDIDATE DEBOUNCE
        cand = self._find_or_create_candidate(box, centroid)
        cand.stable_sharp_frames += 1
        cand.embeddings.append(face.embedding)
        if face.sharpness > cand.best_sharpness or cand.best_face_chip is None:
            cand.best_sharpness = face.sharpness
            cand.best_face_chip = face.face_chip

        if cand.stable_sharp_frames < settings.CONFIRMATION_FRAMES:
            return -1, f"Confirming ({cand.stable_sharp_frames}/{settings.CONFIRMATION_FRAMES})", False, "DEBOUNCING"

        # Consensus normalized embedding across candidate frames
        mean_c_emb = np.mean(cand.embeddings, axis=0)
        norm = float(np.linalg.norm(mean_c_emb))
        base_embedding = (mean_c_emb / norm).astype(np.float32) if norm > 1e-6 else face.embedding

        # Re-check cache with consensus embedding
        final_match: Optional[CachedVisitor] = None
        final_score = -1.0
        for entry in known_snapshot:
            if entry.visitor_id in claimed_ids:
                continue
            is_match, score = self.recognizer.match_gallery(
                base_embedding, entry.gallery, settings.REID_SIMILARITY_THRESHOLD
            )
            if is_match and score > final_score:
                final_score = score
                final_match = entry

        if final_match is not None:
            if cand in self._candidate_tracks:
                self._candidate_tracks.remove(cand)
            chip = cand.best_face_chip if cand.best_face_chip is not None else face.face_chip
            return self._handle_known_match(final_match, base_embedding, chip, box, tid, conf, now)

        # 5. REGISTER NEW VISITOR ASYNCHRONOUSLY WITH TEMP ID
        snapshot_chip = (cand.best_face_chip if cand.best_face_chip is not None else face.face_chip).copy()
        initial_gallery = [base_embedding]
        for c_emb in cand.embeddings:
            if self.recognizer.cosine_similarity(base_embedding, c_emb) >= 0.50:
                if len(initial_gallery) < self.recognizer.N_GALLERY:
                    initial_gallery.append(c_emb)

        with self._track_lock:
            temp_vid = -self._next_temp_counter
            self._next_temp_counter += 1
            temp_name = "New Visitor"
            active = ActiveSpatialTrack(temp_vid, temp_name, False, box, initial_gallery)
            self._active_tracks[temp_vid] = active
            self._bytetrack_to_visitor[tid] = temp_vid
            self._known_cache[temp_vid] = CachedVisitor(
                visitor_id=temp_vid,
                name=temp_name,
                gallery=list(initial_gallery),
                last_seen_ts=now,
                visit_count=1,
            )

        if cand in self._candidate_tracks:
            self._candidate_tracks.remove(cand)

        self._enqueue_cloud_task({
            "type": "create_visitor",
            "temp_vid": temp_vid,
            "base_embedding": base_embedding,
            "chip": snapshot_chip,
            "track_id": tid,
            "confidence": conf,
            "initial_gallery": [v.copy() for v in initial_gallery],
        })
        return temp_vid, temp_name, False, "NEW"

    def _handle_known_match(
        self,
        match: CachedVisitor,
        query_emb: np.ndarray,
        chip: np.ndarray,
        box: List[int],
        tid: int,
        conf: float,
        now: float,
    ) -> Tuple[int, str, bool, str]:
        vid = match.visitor_id
        vname = match.name
        with self._track_lock:
            if vid in self._active_tracks:
                active = self._active_tracks[vid]
                active.last_seen_ts = now
                active.last_bbox = box
                active.last_centroid = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
                self._bytetrack_to_visitor[tid] = vid
                return vid, active.name, active.is_recurring, "TRACKED"

            elapsed = now - match.last_seen_ts
            if elapsed < settings.VISIT_COOLDOWN_SECONDS:
                is_rec = match.visit_count > 1
                active = ActiveSpatialTrack(vid, vname, is_rec, box, list(match.gallery))
                self._active_tracks[vid] = active
                self._bytetrack_to_visitor[tid] = vid
                match.last_seen_ts = now
                cache_store.buffer_presence(vid, now)
                return vid, vname, is_rec, "TRACKED"

            # Confirmed recurring sighting!
            base_sim = self.recognizer.cosine_similarity(query_emb, match.gallery[0]) if match.gallery else 0.0
            if base_sim >= 0.50 and len(match.gallery) < self.recognizer.N_GALLERY:
                match.gallery.append(query_emb)
            match.last_seen_ts = now
            match.visit_count += 1
            active = ActiveSpatialTrack(vid, vname, True, box, list(match.gallery))
            self._active_tracks[vid] = active
            self._bytetrack_to_visitor[tid] = vid

        self._enqueue_cloud_task({
            "type": "occurrence",
            "visitor_id": vid,
            "track_id": tid,
            "confidence": conf,
            "is_recurring": True,
            "chip": chip.copy(),
            "increment_visit": True,
            "gallery_embeddings": [v.copy() for v in match.gallery],
        })
        return vid, vname, True, "MATCHED"

    def _cleanup_stale(self) -> None:
        now = time.time()
        with self._track_lock:
            stale_active = [
                vid for vid, t in self._active_tracks.items()
                if now - t.last_seen_ts > settings.ACTIVE_TRACK_TIMEOUT
            ]
            for vid in stale_active:
                self._active_tracks.pop(vid, None)

            self._candidate_tracks = [c for c in self._candidate_tracks if now - c.last_seen_ts <= 3.0]
            active_vids = set(self._active_tracks.keys())
            self._bytetrack_to_visitor = {
                tid: vid for tid, vid in self._bytetrack_to_visitor.items() if vid in active_vids
            }

    # ------------------------------------------------------------------
    # Thread 2: ML Inference Loop (Runs YOLO every N frames + ArcFace)
    # ------------------------------------------------------------------

    def _inference_loop(self) -> None:
        # Warm up YOLO tracker kernels once so first camera detection is fast & telemetry stays clean
        try:
            dummy = np.zeros((settings.YOLO_IMGSZ, settings.YOLO_IMGSZ, 3), dtype=np.uint8)
            self.model.track(
                dummy,
                imgsz=settings.YOLO_IMGSZ,
                persist=True,
                tracker="bytetrack.yaml",
                classes=[0],
                verbose=False,
            )
        except Exception as exc:
            logger.debug("YOLO warmup warning: %s", exc)

        last_seq = -1
        frame_counter = 0
        interval = max(1, settings.INFERENCE_INTERVAL_FRAMES)
        prev_ml_ts = time.time()

        while self._running:
            ok, frame, seq, _cap_ts = self.stream.wait_for_frame(last_seq, timeout=0.25, copy=False)
            if not ok or frame is None:
                with self._overlay_lock:
                    self._latest_overlays = []
                self.active_in_frame = 0
                time.sleep(0.05)
                continue

            last_seq = seq
            frame_counter += 1
            if frame_counter % interval != 1 and interval > 1:
                # Skip intermediate frames to conserve CPU while _stream_loop maintains full FPS
                continue

            fh, fw = frame.shape[:2]
            t0 = time.perf_counter()
            results = self.model.track(
                frame,
                imgsz=settings.YOLO_IMGSZ,
                persist=True,
                tracker="bytetrack.yaml",
                classes=[0],
                conf=settings.DETECTION_CONF,
                verbose=False,
            )
            yolo_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            new_overlays: List[OverlayBox] = []
            current_count = 0

            if results and results[0].boxes is not None and len(results[0].boxes) > 0:
                boxes = results[0].boxes
                xyxy_list = boxes.xyxy.cpu().numpy().astype(int)
                confs = boxes.conf.cpu().numpy()
                ids = boxes.id.int().cpu().tolist() if boxes.id is not None else list(range(len(xyxy_list)))
                current_count = len(xyxy_list)
                claimed_ids: Set[int] = set()

                for (x1, y1, x2, y2), conf, tid in zip(xyxy_list, confs, ids):
                    x1, y1 = max(0, x1), max(0, y1)
                    x2, y2 = min(fw, x2), min(fh, y2)
                    box = [x1, y1, x2, y2]

                    vid, label_name, is_recurring, status_mode = self._resolve_detection(
                        frame, box, tid, float(conf), claimed_ids
                    )
                    if vid != -1:
                        claimed_ids.add(vid)

                    if status_mode in ("TRACKED", "MATCHED", "NEW"):
                        color = (0, 230, 118) if is_recurring else (0, 191, 255)
                        tag = f"{label_name} ({'RECURRING' if is_recurring else 'VISITOR'})"
                    elif status_mode == "DEBOUNCING":
                        color = (255, 171, 0)
                        tag = label_name
                    elif status_mode == "MOTION_BLUR":
                        color = (180, 140, 255)
                        tag = "Moving (Motion Aware)"
                    else:
                        color = (140, 160, 175)
                        tag = "Scanning..."

                    new_overlays.append(OverlayBox(visitor_id=vid, box=(x1, y1, x2, y2), color=color, tag=tag))

            reid_ms = (time.perf_counter() - t1) * 1000.0

            with self._overlay_lock:
                self._latest_overlays = new_overlays
                self._overlay_src_size = (fw, fh)

            self.active_in_frame = current_count
            now = time.time()
            dt = max(now - prev_ml_ts, 1e-3)
            self.fps = round(0.85 * self.fps + 0.15 * (1.0 / dt), 1)
            prev_ml_ts = now

            with self._telemetry_lock:
                prev_y = self._telemetry["yolo_ms"]
                prev_r = self._telemetry["reid_ms"]
                self._telemetry["yolo_ms"] = round(yolo_ms if prev_y == 0.0 else (0.8 * prev_y + 0.2 * yolo_ms), 1)
                self._telemetry["reid_ms"] = round(reid_ms if prev_r == 0.0 else (0.8 * prev_r + 0.2 * reid_ms), 1)

            self._cleanup_stale()

    # ------------------------------------------------------------------
    # Thread 3: Live Stream Encoder Loop (Independent Full-FPS Preview)
    # ------------------------------------------------------------------

    def _stream_loop(self) -> None:
        last_seq = -1
        prev_stream_ts = time.time()
        last_log_ts = time.time()
        min_period = 1.0 / max(1.0, settings.STREAM_TARGET_FPS)

        while self._running:
            ok, frame, seq, cap_ts = self.stream.wait_for_frame(last_seq, timeout=0.25, copy=False)
            if not ok or frame is None:
                placeholder = self._make_placeholder_jpeg("Waiting for CCTV / Camera stream...")
                with self._jpeg_cond:
                    self._annotated_jpeg = placeholder
                    self._jpeg_seq += 1
                    self._jpeg_cond.notify_all()
                time.sleep(0.25)
                continue

            now_pre = time.time()
            elapsed_since_render = now_pre - prev_stream_ts
            if elapsed_since_render < min_period * 0.85:
                time.sleep(max(0.002, min_period * 0.85 - elapsed_since_render))
                continue
            last_seq = seq

            t_enc_start = time.perf_counter()
            fh, fw = frame.shape[:2]
            max_w = max(320, settings.STREAM_MAX_WIDTH)

            if fw > max_w:
                scale = max_w / float(fw)
                out_w = max_w
                out_h = max(1, int(fh * scale))
                canvas = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
            else:
                out_w, out_h = fw, fh
                canvas = frame.copy()

            with self._overlay_lock:
                overlays = list(self._latest_overlays)
                src_w, src_h = self._overlay_src_size

            sx = out_w / float(max(1, src_w))
            sy = out_h / float(max(1, src_h))

            for ov in overlays:
                x1 = int(ov.box[0] * sx)
                y1 = int(ov.box[1] * sy)
                x2 = int(ov.box[2] * sx)
                y2 = int(ov.box[3] * sy)
                cv2.rectangle(canvas, (x1, y1), (x2, y2), ov.color, 2)
                cv2.rectangle(canvas, (x1, max(0, y1 - 22)), (x1 + len(ov.tag) * 8 + 10, y1), ov.color, -1)
                cv2.putText(
                    canvas,
                    ov.tag,
                    (x1 + 4, max(15, y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.46,
                    (10, 10, 10),
                    1,
                    cv2.LINE_AA,
                )

            now = time.time()
            dt = max(now - prev_stream_ts, 1e-3)
            self.stream_fps = round(0.85 * self.stream_fps + 0.15 * (1.0 / dt), 1)
            prev_stream_ts = now

            hud_text = (
                f"LIVE | STREAM: {self.stream_fps:.1f} FPS | ML: {self.fps:.1f} FPS | "
                f"ACTIVE: {self.active_in_frame}"
            )
            cv2.rectangle(canvas, (0, 0), (out_w, 26), (15, 18, 24), -1)
            cv2.putText(canvas, hud_text, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (230, 240, 255), 1, cv2.LINE_AA)

            ok_enc, jpeg = cv2.imencode(
                ".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), settings.STREAM_JPEG_QUALITY]
            )
            encode_ms = (time.perf_counter() - t_enc_start) * 1000.0
            capture_age_ms = max(0.0, (now - cap_ts) * 1000.0) if cap_ts > 0 else 0.0

            if ok_enc:
                with self._jpeg_cond:
                    self._annotated_jpeg = jpeg.tobytes()
                    self._jpeg_seq += 1
                    self._jpeg_cond.notify_all()

            with self._telemetry_lock:
                prev_e = self._telemetry["encode_ms"]
                prev_a = self._telemetry["capture_age_ms"]
                self._telemetry["encode_ms"] = round(
                    encode_ms if prev_e == 0.0 else (0.8 * prev_e + 0.2 * encode_ms), 1
                )
                self._telemetry["capture_age_ms"] = round(
                    capture_age_ms if prev_a == 0.0 else (0.8 * prev_a + 0.2 * capture_age_ms), 1
                )

            if now - last_log_ts >= 10.0:
                last_log_ts = now
                t_snap = self.get_telemetry()
                logger.info(
                    "Pipeline Telemetry | stream=%.1ffps cam=%.1ffps ml=%.1ffps | "
                    "age=%.1fms yolo=%.1fms reid=%.1fms enc=%.1fms | q=%d",
                    t_snap["stream_fps"],
                    t_snap["capture_fps"],
                    t_snap["ml_fps"],
                    t_snap["capture_age_ms"],
                    t_snap["yolo_ms"],
                    t_snap["reid_ms"],
                    t_snap["encode_ms"],
                    int(t_snap["cloud_queue_depth"]),
                )


class PipelineManager:
    """
    Manages tenant-isolated camera pipelines keyed by (org_id, camera_id).
    Ensures no user ever accesses or leaks another tenant's live frames, tracks, or events.
    """

    def __init__(
        self,
        db: SurveillanceDB,
        event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.db = db
        self.event_callback = event_callback
        self._lock = threading.Lock()
        self._pipelines: Dict[Tuple[str, str], SurveillancePipeline] = {}
        self._shared_recognizer: Optional[VisitorRecognizer] = None

    def _get_recognizer(self) -> VisitorRecognizer:
        if self._shared_recognizer is None:
            self._shared_recognizer = VisitorRecognizer()
        return self._shared_recognizer

    def get_pipeline(self, org_id: str, camera_id: str = "cam-01") -> Optional[SurveillancePipeline]:
        with self._lock:
            return self._pipelines.get((org_id, camera_id))

    def get_primary_pipeline(self, org_id: str) -> Optional[SurveillancePipeline]:
        with self._lock:
            cam01 = self._pipelines.get((org_id, "cam-01"))
            if cam01 is not None:
                return cam01
            for (p_org, _), pipe in self._pipelines.items():
                if p_org == org_id:
                    return pipe
            return None

    def start_camera(
        self,
        org_id: str,
        user_id: int,
        camera_id: str = "cam-01",
        source: str = "0",
    ) -> SurveillancePipeline:
        clean_src = str(source).strip() or "0"
        with self._lock:
            # Release any conflicting local USB/webcam device index held by another tenant
            if clean_src.isdigit():
                for (p_org, p_cam), pipe in list(self._pipelines.items()):
                    if (p_org, p_cam) != (org_id, camera_id) and str(pipe.stream.source).strip() == clean_src:
                        logger.info(
                            "Releasing local camera device %s from (%s, %s) for (%s, %s).",
                            clean_src, p_org, p_cam, org_id, camera_id,
                        )
                        pipe.stop()
                        self._pipelines.pop((p_org, p_cam), None)

            existing = self._pipelines.get((org_id, camera_id))
            if existing is not None:
                if str(existing.stream.source).strip() != clean_src:
                    existing.switch_camera(clean_src)
                return existing

            recognizer = self._get_recognizer()
            pipe = SurveillancePipeline(
                db=self.db,
                event_callback=self.event_callback,
                user_id=user_id,
                org_id=org_id,
                camera_id=camera_id,
                camera_source=clean_src,
                shared_recognizer=recognizer,
            )
            pipe.start()
            self._pipelines[(org_id, camera_id)] = pipe
            return pipe

    def stop_camera(self, org_id: str, camera_id: str) -> None:
        with self._lock:
            pipe = self._pipelines.pop((org_id, camera_id), None)
        if pipe is not None:
            pipe.stop()

    def stop_org(self, org_id: str) -> None:
        with self._lock:
            keys = [k for k in self._pipelines if k[0] == org_id]
            pipes = [self._pipelines.pop(k) for k in keys]
        for pipe in pipes:
            pipe.stop()

    def stop_all(self) -> None:
        with self._lock:
            pipes = list(self._pipelines.values())
            self._pipelines.clear()
        for pipe in pipes:
            pipe.stop()

    def active_count(self) -> int:
        with self._lock:
            return len(self._pipelines)

