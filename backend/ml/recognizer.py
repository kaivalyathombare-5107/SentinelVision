import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np

from config import settings

logger = logging.getLogger("recognizer")


@dataclass
class FaceDetection:
    embedding: np.ndarray  # 512-D ArcFace normalized vector
    det_score: float  # Face detection confidence (0.0 - 1.0)
    bbox: Tuple[int, int, int, int]  # Face bounding box in crop coords
    sharpness: float  # Laplacian blur variance (higher = sharper)
    is_blurry: bool  # True if in rapid motion / motion blurred
    face_chip: np.ndarray  # Clean cropped face thumbnail for visitor avatar
    mode: str = "insightface_arcface"


class VisitorRecognizer:
    """
    State-of-the-art face recognition powered by InsightFace ArcFace (512-D embeddings).
    - Recognizes the same face across any angle (-60° to +60° yaw/pitch/roll).
    - Invariant to spectacles (glasses on/off), facial expressions, and partial/half visibility.
    - Maintains a multi-pose gallery (up to 10 diverse angles) per visitor.
    - Motion-aware: computes frame sharpness / blur metrics so blurred moving frames
      do not corrupt visitor identities or create duplicate records.
    - Strictly rejects non-face crops (clothes, walls, background) so they never become visitors.
    """

    N_GALLERY: int = 10

    def __init__(self) -> None:
        self.mode = "insightface_arcface"
        self._face_app = None
        try:
            from insightface.app import FaceAnalysis

            det_sz = max(160, settings.FACE_DET_SIZE)
            app = FaceAnalysis(
                name="buffalo_sc",
                providers=["CPUExecutionProvider"],
            )
            app.prepare(ctx_id=0, det_size=(det_sz, det_sz))
            self._face_app = app
            logger.info("VisitorRecognizer initialized with InsightFace ArcFace (det_size=%dx%d).", det_sz, det_sz)
        except Exception as exc:
            logger.error("Failed to load InsightFace: %s", exc)
            self.mode = "unavailable"

    def extract_face(
        self,
        frame: np.ndarray,
        person_box: Optional[Tuple[int, int, int, int]] = None,
    ) -> Optional[FaceDetection]:
        """
        Extracts face embedding and sharpness from the person bounding box.
        Pads the box by 20% so hair, temples, glasses frames, and jawline are fully preserved.
        Returns FaceDetection if a valid face (score >= MIN_FACE_CONF) is found, else None.
        """
        if frame is None or frame.size == 0 or self._face_app is None:
            return None

        h, w = frame.shape[:2]

        if person_box is not None:
            bx1, by1, bx2, by2 = person_box
            bw = max(1, bx2 - bx1)
            bh = max(1, by2 - by1)
            # Add 20% margin to ensure RetinaFace sees the whole head
            px1 = max(0, int(bx1 - 0.20 * bw))
            py1 = max(0, int(by1 - 0.20 * bh))
            px2 = min(w, int(bx2 + 0.20 * bw))
            py2 = min(h, int(by2 + 0.20 * bh))
            crop = frame[py1:py2, px1:px2]
        else:
            crop = frame

        if crop.size == 0 or crop.shape[0] < 20 or crop.shape[1] < 20:
            return None

        try:
            faces = self._face_app.get(crop)
        except Exception as e:
            logger.debug("Face detection exception: %s", e)
            return None

        if not faces:
            # If no face found in padded crop, and full frame is available, try full frame
            if person_box is not None and crop.shape[0] < 200:
                try:
                    full_faces = self._face_app.get(frame)
                    bx1, by1, bx2, by2 = person_box
                    faces = [
                        f
                        for f in full_faces
                        if bx1 <= (f.bbox[0] + f.bbox[2]) / 2 <= bx2
                        and by1 <= (f.bbox[1] + f.bbox[3]) / 2 <= by2
                    ]
                    crop = frame
                except Exception:
                    pass

        if not faces:
            return None

        # Select the best face (highest detection confidence * area)
        best_face = max(
            faces,
            key=lambda f: f.det_score * ((f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])),
        )

        if best_face.det_score < settings.MIN_FACE_CONF:
            return None

        fb = [int(v) for v in best_face.bbox]
        fx1 = max(0, fb[0])
        fy1 = max(0, fb[1])
        fx2 = min(crop.shape[1], fb[2])
        fy2 = min(crop.shape[0], fb[3])

        if fx2 > fx1 and fy2 > fy1:
            # Extract square face chip with 15% head padding for avatar snapshot
            fw = fx2 - fx1
            fh = fy2 - fy1
            s_px1 = max(0, int(fx1 - 0.15 * fw))
            s_py1 = max(0, int(fy1 - 0.15 * fh))
            s_px2 = min(crop.shape[1], int(fx2 + 0.15 * fw))
            s_py2 = min(crop.shape[0], int(fy2 + 0.15 * fh))
            face_chip = crop[s_py1:s_py2, s_px1:s_px2].copy()

            # Compute sharpness via Laplacian variance
            gray_face = cv2.cvtColor(crop[fy1:fy2, fx1:fx2], cv2.COLOR_BGR2GRAY)
            sharpness = float(cv2.Laplacian(gray_face, cv2.CV_64F).var())
        else:
            face_chip = crop
            sharpness = 0.0

        is_blurry = sharpness < settings.MIN_SHARPNESS
        embedding = best_face.normed_embedding.astype(np.float32)

        return FaceDetection(
            embedding=embedding,
            det_score=float(best_face.det_score),
            bbox=(fx1, fy1, fx2, fy2),
            sharpness=sharpness,
            is_blurry=is_blurry,
            face_chip=face_chip,
            mode=self.mode,
        )

    @staticmethod
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        if a is None or b is None or a.shape != b.shape:
            return 0.0
        denom = float(np.linalg.norm(a) * np.linalg.norm(b))
        if denom < 1e-6:
            return 0.0
        return float(np.dot(a, b) / denom)

    @staticmethod
    def best_similarity(query: np.ndarray, gallery: List[np.ndarray]) -> float:
        """
        Calculates maximum cosine similarity across all stored gallery poses.
        This provides angle, tilt, and spectacle invariance.
        """
        if not gallery:
            return 0.0
        best = -1.0
        for g in gallery:
            sim = VisitorRecognizer.cosine_similarity(query, g)
            if sim > best:
                best = sim
        return max(0.0, best)

    @staticmethod
    def match_gallery(query: np.ndarray, gallery: List[np.ndarray], threshold: float) -> Tuple[bool, float]:
        """
        Calculates match decision and similarity against stored gallery poses.
        Requires top similarity >= threshold, and verifies consistency with base pose
        to guard against spurious matches.
        """
        if not gallery:
            return False, 0.0
        sims = [VisitorRecognizer.cosine_similarity(query, g) for g in gallery]
        best_sim = max(sims)
        if best_sim < threshold:
            return False, best_sim

        # If gallery has multiple poses, also verify consistency with the primary base registration
        if len(gallery) > 1:
            base_sim = sims[0]
            # Primary base registration should not be completely orthogonal
            if base_sim < (threshold - 0.12):
                sorted_sims = sorted(sims, reverse=True)
                top2_avg = (sorted_sims[0] + sorted_sims[1]) / 2.0
                if top2_avg < (threshold - 0.04):
                    return False, best_sim

        return True, best_sim
