import os
from pathlib import Path
from dotenv import load_dotenv

# Configure OpenMP/MKL before torch/onnxruntime/cv2 load to eliminate spin-wait CPU contention
os.environ.setdefault("OMP_NUM_THREADS", os.getenv("TORCH_NUM_THREADS", "4"))
os.environ.setdefault("MKL_NUM_THREADS", os.getenv("TORCH_NUM_THREADS", "4"))
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

load_dotenv(override=True)
# Also load repo-root .env.local for vars pulled by `neon deploy` / `neon env pull`
_ROOT_ENV_LOCAL = Path(__file__).resolve().parent.parent / ".env.local"
if _ROOT_ENV_LOCAL.exists():
    load_dotenv(_ROOT_ENV_LOCAL, override=False)


class Settings:
    # ---- Camera / AI ----
    CAMERA_SOURCE: str = os.getenv("CAMERA_SOURCE", "0")
    YOLO_MODEL: str = os.getenv("YOLO_MODEL", "yolo26n.pt")
    YOLO_IMGSZ: int = int(os.getenv("YOLO_IMGSZ", "384"))
    YOLO_USE_ONNX: bool = os.getenv("YOLO_USE_ONNX", "true").lower() in ("1", "true", "yes")
    DETECTION_CONF: float = float(os.getenv("DETECTION_CONF", "0.40"))
    INFERENCE_INTERVAL_FRAMES: int = int(os.getenv("INFERENCE_INTERVAL_FRAMES", "2"))
    TORCH_NUM_THREADS: int = int(os.getenv("TORCH_NUM_THREADS", "4"))
    FACE_DET_SIZE: int = int(os.getenv("FACE_DET_SIZE", "320"))

    # ---- Live Video Stream Optimization ----
    STREAM_MAX_WIDTH: int = int(os.getenv("STREAM_MAX_WIDTH", "720"))
    STREAM_JPEG_QUALITY: int = int(os.getenv("STREAM_JPEG_QUALITY", "60"))
    STREAM_TARGET_FPS: float = float(os.getenv("STREAM_TARGET_FPS", "25.0"))

    REID_SIMILARITY_THRESHOLD: float = float(os.getenv("REID_SIMILARITY_THRESHOLD", "0.46"))
    MIN_FACE_CONF: float = float(os.getenv("MIN_FACE_CONF", "0.50"))
    MIN_SHARPNESS: float = float(os.getenv("MIN_SHARPNESS", "30.0"))

    SPATIAL_IOU_THRESHOLD: float = float(os.getenv("SPATIAL_IOU_THRESHOLD", "0.20"))
    SPATIAL_DISTANCE_MAX_RATIO: float = float(os.getenv("SPATIAL_DISTANCE_MAX_RATIO", "0.30"))
    CONFIRMATION_FRAMES: int = int(os.getenv("CONFIRMATION_FRAMES", "4"))
    VISIT_COOLDOWN_SECONDS: int = int(os.getenv("VISIT_COOLDOWN_SECONDS", "10"))
    ACTIVE_TRACK_TIMEOUT: float = float(os.getenv("ACTIVE_TRACK_TIMEOUT", "6.0"))

    # ---- Database ----
    # Neon Postgres DSN.  Read from DATABASE_URL (set by `neon deploy`)
    # or fall back to DATABASE_URL in .env.
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    DATABASE_URL_UNPOOLED: str = os.getenv("DATABASE_URL_UNPOOLED", "")

    # ---- Auth / JWT / Google OAuth ----
    SECRET_KEY: str = os.getenv("SECRET_KEY", "CHANGE_ME_BEFORE_PRODUCTION_32chars+")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))  # 24 h
    GOOGLE_CLIENT_IDS: tuple[str, ...] = tuple(
        cid.strip()
        for cid in os.getenv("GOOGLE_CLIENT_IDS", os.getenv("GOOGLE_CLIENT_ID", "")).split(",")
        if cid.strip()
    )
    ALLOW_LOCAL_PASSWORD_LOGIN: bool = (
        os.getenv("ALLOW_LOCAL_PASSWORD_LOGIN", "true").lower() in ("1", "true", "yes")
    )
    NEON_AUTH_BASE_URL: str = os.getenv("NEON_AUTH_BASE_URL", "").rstrip("/")
    NEON_AUTH_JWKS_URL: str = os.getenv("NEON_AUTH_JWKS_URL", "")

    # ---- Caching & Write Coalescing (Reduce DB Stress) ----
    UPSTASH_REDIS_REST_URL: str = os.getenv("UPSTASH_REDIS_REST_URL", "").rstrip("/")
    UPSTASH_REDIS_REST_TOKEN: str = os.getenv("UPSTASH_REDIS_REST_TOKEN", "")
    CACHE_TTL_USER: int = int(os.getenv("CACHE_TTL_USER", "60"))
    CACHE_TTL_STATS: int = int(os.getenv("CACHE_TTL_STATS", "15"))
    CACHE_TTL_VISITORS: int = int(os.getenv("CACHE_TTL_VISITORS", "30"))
    CACHE_TTL_OCCURRENCES: int = int(os.getenv("CACHE_TTL_OCCURRENCES", "20"))
    CACHE_TTL_PRESIGN: int = int(os.getenv("CACHE_TTL_PRESIGN", "3600"))
    PRESENCE_FLUSH_INTERVAL_SECONDS: int = int(os.getenv("PRESENCE_FLUSH_INTERVAL_SECONDS", "60"))
    STRICT_72H_PARTITION_PURGE: bool = (
        os.getenv("STRICT_72H_PARTITION_PURGE", "true").lower() in ("1", "true", "yes")
    )

    # ---- Multi-Tenant / Architecture Defaults ----
    DEFAULT_ORG_ID: str = os.getenv("DEFAULT_ORG_ID", "org_default")
    DEFAULT_CAMERA_ID: str = os.getenv("DEFAULT_CAMERA_ID", "cam-01")

    # ---- Neon Object Storage (S3-compatible) ----
    AWS_ACCESS_KEY_ID: str = os.getenv("AWS_ACCESS_KEY_ID", "")
    AWS_SECRET_ACCESS_KEY: str = os.getenv("AWS_SECRET_ACCESS_KEY", "")
    AWS_ENDPOINT_URL_S3: str = os.getenv("AWS_ENDPOINT_URL_S3", "")
    AWS_REGION: str = os.getenv("AWS_REGION", "ap-southeast-1")
    S3_BUCKET_NAME: str = os.getenv("S3_BUCKET_NAME", "assets")

    # ---- Snapshots & Retention ----
    # Images are stored in Object Storage; metadata in PostgreSQL.
    # Snapshots older than SNAPSHOT_RETENTION_HOURS are purged from S3 & marked deleted in DB.
    SNAPSHOT_RETENTION_HOURS: int = int(os.getenv("SNAPSHOT_RETENTION_HOURS", "72"))

    # ---- Admin bootstrap ----
    ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "Admin")
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "Admin@123")
    ADMIN_ORG_ID: str = os.getenv("ADMIN_ORG_ID", "org_default")


settings = Settings()
