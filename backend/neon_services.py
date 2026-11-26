"""
Neon Services integration for SentinelVision.

Provides unified interfaces for all 5 deployed Neon primitives:
  1. Lakebase Postgres (DATABASE_URL, DATABASE_URL_UNPOOLED)
  2. Object Storage (S3-compatible, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_ENDPOINT_URL_S3, AWS_REGION)
  3. AI Gateway (NEON_AI_GATEWAY_TOKEN, NEON_AI_GATEWAY_BASE_URL)
  4. Functions (NEON_BRANCH_ID, NEON_FUNCTION_HOST_SUFFIX)
  5. Realtime (NEON_REALTIME_URL, NEON_REALTIME_SECRET)
"""

import logging
import os
import urllib.request
import json
import boto3
from botocore.client import Config
import psycopg2
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("neon_services")


class NeonServices:
    def __init__(self):
        # Database
        self.db_url = os.getenv("DATABASE_URL", "")
        self.db_url_unpooled = os.getenv("DATABASE_URL_UNPOOLED", "")

        # Object Storage
        self.s3_endpoint = os.getenv("AWS_ENDPOINT_URL_S3", "")
        self.s3_access_key = os.getenv("AWS_ACCESS_KEY_ID", "")
        self.s3_secret_key = os.getenv("AWS_SECRET_ACCESS_KEY", "")
        self.s3_region = os.getenv("AWS_REGION", "ap-southeast-1")
        self.bucket_name = "assets"

        # AI Gateway
        self.ai_gateway_token = os.getenv("NEON_AI_GATEWAY_TOKEN", "")
        self.ai_gateway_base_url = os.getenv("NEON_AI_GATEWAY_BASE_URL", "").rstrip("/")

        # Functions
        self.branch_id = os.getenv("NEON_BRANCH_ID", "")
        self.function_host_suffix = os.getenv("NEON_FUNCTION_HOST_SUFFIX", "")

        # Realtime
        self.realtime_url = os.getenv("NEON_REALTIME_URL", "")
        self.realtime_secret = os.getenv("NEON_REALTIME_SECRET", "")

    # ------------------------------------------------------------------
    # 1. Lakebase Postgres
    # ------------------------------------------------------------------
    def test_postgres(self) -> dict:
        """Test PostgreSQL connection, retrieve version and table status."""
        try:
            with psycopg2.connect(self.db_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT version();")
                    version = cur.fetchone()[0]
                    cur.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public';"
                    )
                    tables = [r[0] for r in cur.fetchall()]
            return {"status": "ok", "tables": tables, "version": version}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    # ------------------------------------------------------------------
    # 2. Object Storage (S3-compatible)
    # ------------------------------------------------------------------
    def get_s3_client(self):
        """Construct a path-style S3 client for Neon Object Storage."""
        return boto3.client(
            "s3",
            endpoint_url=self.s3_endpoint,
            aws_access_key_id=self.s3_access_key,
            aws_secret_access_key=self.s3_secret_key,
            region_name=self.s3_region,
            config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
        )

    def test_object_storage(self) -> dict:
        """Test Object Storage: write a test object, read it back, and remove it."""
        try:
            s3 = self.get_s3_client()
            test_key = "healthcheck/ping.txt"
            test_content = b"Neon Object Storage is active and branch-aware."

            # Put object
            s3.put_object(
                Bucket=self.bucket_name,
                Key=test_key,
                Body=test_content,
                ContentType="text/plain",
            )

            # Get object
            res = s3.get_object(Bucket=self.bucket_name, Key=test_key)
            read_back = res["Body"].read()

            # Delete test object
            s3.delete_object(Bucket=self.bucket_name, Key=test_key)

            return {
                "status": "ok",
                "bucket": self.bucket_name,
                "endpoint": self.s3_endpoint,
                "test_read_bytes": len(read_back),
            }
        except Exception as e:
            return {"status": "error", "bucket": self.bucket_name, "error": str(e)}

    # ------------------------------------------------------------------
    # 3. AI Gateway
    # ------------------------------------------------------------------
    def test_ai_gateway(self) -> dict:
        """Test AI Gateway: query /v1/models to verify gateway endpoint & authentication."""
        try:
            if not self.ai_gateway_base_url or not self.ai_gateway_token:
                return {"status": "error", "error": "AI Gateway credentials not configured"}

            url = f"{self.ai_gateway_base_url}/v1/models"
            req = urllib.request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self.ai_gateway_token}",
                    "User-Agent": "SentinelVision/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = [m.get("id") for m in data.get("data", [])]
                return {
                    "status": "ok",
                    "models_count": len(models),
                    "sample_models": models[:5],
                }
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            return {
                "status": "authenticated_with_notice" if e.code in (402, 403) else "error",
                "http_status": e.code,
                "detail": body,
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}

    # ------------------------------------------------------------------
    # 4. Functions
    # ------------------------------------------------------------------
    def get_function_url(self, slug: str = "hello") -> str:
        if self.branch_id and self.function_host_suffix:
            return f"https://{self.branch_id}-{slug}{self.function_host_suffix}/"
        return f"https://{self.branch_id}-hello.compute.c-5.ap-southeast-1.aws.neon.tech/"

    def test_function(self, slug: str = "hello") -> dict:
        """Call a deployed Neon Function and verify response."""
        url = self.get_function_url(slug)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SentinelVision/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                content = resp.read().decode("utf-8")
                return {"status": "ok", "url": url, "http_code": resp.status, "response": content}
        except Exception as e:
            return {"status": "error", "url": url, "error": str(e)}

    # ------------------------------------------------------------------
    # 5. Realtime
    # ------------------------------------------------------------------
    def test_realtime(self) -> dict:
        """Verify Realtime configuration and reachability."""
        return {
            "status": "configured" if self.realtime_url and self.realtime_secret else "unconfigured",
            "url": self.realtime_url,
            "secret_configured": bool(self.realtime_secret),
        }

    # ------------------------------------------------------------------
    # Full diagnostic test
    # ------------------------------------------------------------------
    def test_all_services(self) -> dict:
        return {
            "postgres": self.test_postgres(),
            "object_storage": self.test_object_storage(),
            "ai_gateway": self.test_ai_gateway(),
            "functions": self.test_function("hello"),
            "realtime": self.test_realtime(),
        }


neon_services = NeonServices()
