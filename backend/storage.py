"""
SentinelVision Storage Manager
==============================
Handles snapshot image and thumbnail uploads to Neon Object Storage (S3-compatible).
Organizes object keys by tenant and camera:
    s3://bucket/{org_id}/{camera_id}/{yyyy-mm-dd}/{snapshot_id}.jpg
    s3://bucket/{org_id}/{camera_id}/{yyyy-mm-dd}/{snapshot_id}_thumb.jpg

Features:
  - Generates optimized full JPEG snapshot and 160x160 thumbnail at upload time.
  - Uploads both to S3 with Content-Type and Cache-Control headers.
  - Generates presigned S3 URLs and local proxy URLs (/api/snapshots/{key}).
  - Fast in-memory LRU cache for recent images to minimize S3 read operations.
  - Batch object deletion for retention policy enforcement.
"""

import io
import logging
import os
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import boto3
from botocore.client import Config
import cv2
import numpy as np

from config import settings
from cache import cache_store

logger = logging.getLogger("storage")


class NeonStorageManager:
    def __init__(
        self,
        endpoint_url: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
        region: Optional[str] = None,
        bucket_name: Optional[str] = None,
        max_cache_items: int = 250,
    ):
        self.endpoint_url = endpoint_url or os.getenv("AWS_ENDPOINT_URL_S3", "")
        self.access_key_id = access_key_id or os.getenv("AWS_ACCESS_KEY_ID", "")
        self.secret_access_key = secret_access_key or os.getenv("AWS_SECRET_ACCESS_KEY", "")
        self.region = region or os.getenv("AWS_REGION", "ap-southeast-1")
        self.bucket_name = bucket_name or os.getenv("S3_BUCKET_NAME", "assets")

        self._s3_client = None
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._max_cache = max_cache_items

    def _get_client(self):
        if self._s3_client is None:
            with self._lock:
                if self._s3_client is None:
                    self._s3_client = boto3.client(
                        "s3",
                        endpoint_url=self.endpoint_url,
                        aws_access_key_id=self.access_key_id,
                        aws_secret_access_key=self.secret_access_key,
                        region_name=self.region,
                        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
                    )
        return self._s3_client

    @staticmethod
    def create_thumbnail(image: np.ndarray, max_size: int = 160, quality: int = 80) -> bytes:
        """Create a scaled-down JPEG thumbnail preserving aspect ratio."""
        h, w = image.shape[:2]
        if max(h, w) > max_size:
            scale = max_size / float(max(h, w))
            new_w = max(1, int(w * scale))
            new_h = max(1, int(h * scale))
            thumb = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
        else:
            thumb = image
        success, buffer = cv2.imencode(".jpg", thumb, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not success:
            raise ValueError("Failed to encode thumbnail JPEG")
        return buffer.tobytes()

    @staticmethod
    def encode_full_jpeg(image: np.ndarray, quality: int = 85) -> bytes:
        """Encode full snapshot as JPEG bytes."""
        success, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not success:
            raise ValueError("Failed to encode snapshot JPEG")
        return buffer.tobytes()

    def upload_snapshot(
        self,
        image: np.ndarray,
        org_id: str = "org_default",
        camera_id: str = "cam-01",
        snapshot_id: Optional[str] = None,
    ) -> Dict[str, str]:
        """
        Upload full snapshot + thumbnail to S3 Object Storage.
        Returns dictionary with keys:
          - snapshot_key
          - thumbnail_key
          - snapshot_url (/api/snapshots/{snapshot_key})
          - thumbnail_url (/api/snapshots/{thumbnail_key})
          - s3_uri
        """
        sid = snapshot_id or uuid.uuid4().hex[:12]
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        # Tenant-partitioned storage keys
        snapshot_key = f"{org_id}/{camera_id}/{date_str}/{sid}.jpg"
        thumbnail_key = f"{org_id}/{camera_id}/{date_str}/{sid}_thumb.jpg"

        # 1. Encode full snapshot and thumbnail
        full_bytes = self.encode_full_jpeg(image, quality=85)
        thumb_bytes = self.create_thumbnail(image, max_size=160, quality=80)

        # 2. Store in local cache for instant retrieval
        self._put_cache(snapshot_key, full_bytes)
        self._put_cache(thumbnail_key, thumb_bytes)

        # 3. Upload to S3 Object Storage
        s3 = self._get_client()
        cache_header = "public, max-age=604800, immutable"

        try:
            s3.put_object(
                Bucket=self.bucket_name,
                Key=snapshot_key,
                Body=full_bytes,
                ContentType="image/jpeg",
                CacheControl=cache_header,
            )
            s3.put_object(
                Bucket=self.bucket_name,
                Key=thumbnail_key,
                Body=thumb_bytes,
                ContentType="image/jpeg",
                CacheControl=cache_header,
            )
        except Exception as exc:
            logger.error("Failed to upload snapshot to S3: %s", exc)
            # Retain in memory cache even if remote upload encountered transient error
            pass

        return {
            "snapshot_id": sid,
            "snapshot_key": snapshot_key,
            "thumbnail_key": thumbnail_key,
            "snapshot_url": f"/api/snapshots/{snapshot_key}",
            "thumbnail_url": f"/api/snapshots/{thumbnail_key}",
            "s3_uri": f"s3://{self.bucket_name}/{snapshot_key}",
        }

    def get_presigned_url(self, key: str, expires_in: int | None = None) -> str:
        """Generate a presigned GET URL for an S3 object key (defaults to PRESIGNED_URL_TTL_SECONDS)."""
        if expires_in is None:
            expires_in = settings.PRESIGNED_URL_TTL_SECONDS
        s3 = self._get_client()
        return s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket_name, "Key": key},
            ExpiresIn=expires_in,
        )

    def get_cached_presigned_url(self, key: str, expires_in: int | None = None) -> Optional[str]:
        """Return a cached presigned GET URL so mobile clients fetch bytes directly from S3."""
        if expires_in is None:
            expires_in = settings.PRESIGNED_URL_TTL_SECONDS
        if not key or not self.endpoint_url or not self.access_key_id:
            return None
        clean_key = key.lstrip("/")
        cache_key = f"sv:presign:{clean_key}"
        cached = cache_store.get_json(cache_key)
        if isinstance(cached, str) and cached:
            return cached
        try:
            url = self.get_presigned_url(clean_key, expires_in=expires_in)
            ttl = min(settings.CACHE_TTL_PRESIGN, max(60, expires_in // 2))
            cache_store.set_json(cache_key, url, ttl_seconds=ttl)
            return url
        except Exception as exc:
            logger.debug("Presign skipped for %s: %s", clean_key, exc)
            return None

    def get_object_bytes(self, key: str) -> Optional[bytes]:
        """Fetch image bytes from local cache or S3 object storage."""
        # 1. Check in-memory cache
        cached = self._get_cache(key)
        if cached is not None:
            return cached

        # 2. Fetch from S3
        try:
            s3 = self._get_client()
            res = s3.get_object(Bucket=self.bucket_name, Key=key)
            data = res["Body"].read()
            self._put_cache(key, data)
            return data
        except Exception as exc:
            logger.warning("Could not read S3 object %s: %s", key, exc)
            return None

    def delete_objects(self, keys: List[str]) -> int:
        """Batch delete up to 1000 objects from S3 bucket."""
        if not keys:
            return 0
        s3 = self._get_client()
        deleted_count = 0
        # Batch in chunks of 500
        for i in range(0, len(keys), 500):
            batch = keys[i : i + 500]
            delete_payload = {"Objects": [{"Key": k} for k in batch], "Quiet": True}
            try:
                s3.delete_objects(Bucket=self.bucket_name, Delete=delete_payload)
                deleted_count += len(batch)
                # Remove from local cache
                with self._lock:
                    for k in batch:
                        self._cache.pop(k, None)
                        cache_store.delete(f"sv:presign:{k.lstrip('/')}")
            except Exception as exc:
                logger.error("Failed to delete S3 objects: %s", exc)
        return deleted_count

    def delete_prefix(self, prefix: str) -> int:
        """List and batch-delete all S3 objects under a key prefix."""
        s3 = self._get_client()
        keys: List[str] = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket_name, Prefix=prefix):
            for obj in page.get("Contents", []):
                keys.append(obj["Key"])
        return self.delete_objects(keys)

    # ------------------------------------------------------------------
    # Cache management (LRU)
    # ------------------------------------------------------------------
    def _get_cache(self, key: str) -> Optional[bytes]:
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            return None

    def _put_cache(self, key: str, data: bytes) -> None:
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = data
            if len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)


# Global singleton instance initialized from environment
storage = NeonStorageManager()
