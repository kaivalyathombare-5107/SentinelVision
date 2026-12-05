"""
SentinelVision Surveillance API – FastAPI Backend
=================================================
Multi-Tenant Architecture with Low-Stress 72h Temporary Storage & Google Auth:
  * Google OAuth2 + Tenant Isolation: verified Google ID tokens create isolated
    tenants (`org_id = usr_<hex>`). REST, WebSocket, MJPEG streams, and Snapshots
    all enforce strict per-tenant ownership.
  * Two-Tier Cache & Write Coalescing: L1 TTLCache + optional Upstash Redis REST
    absorbs hot dashboard reads, user auth lookups, ETag (304) checks, and 60s
    batched `UNNEST` presence updates to minimize Neon Postgres compute & egress.
  * Neon Object Storage (S3): full snapshots + 160px thumbnails served via cached
    presigned S3 URLs directly to mobile clients (or authenticated tenant fallback).
  * 72-Hour Ephemeral Lifecycle: daily partitioned `occurrences` tables + S3 prefix
    cleanup allow O(1) zero-bloat partition drops via Neon Function Cron Triggers.
"""

import asyncio
import base64
import logging
import os
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

import bcrypt
import cv2
import jwt
import numpy as np
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from pydantic import BaseModel

from cache import cache_store, login_rate_limiter
from config import settings
from database import SurveillanceDB
from ml.pipeline import PipelineManager, SurveillancePipeline
from storage import storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("main")

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------

if not settings.DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set. "
        "Run `neon deploy` or add DATABASE_URL to your .env file."
    )

db = SurveillanceDB(settings.DATABASE_URL, unpooled_dsn=settings.DATABASE_URL_UNPOOLED if hasattr(settings, "DATABASE_URL_UNPOOLED") else None)
ws_clients_by_org: Dict[str, Set[WebSocket]] = defaultdict(set)
ws_lock = threading.Lock()
main_loop: asyncio.AbstractEventLoop | None = None
_google_request_adapter = google_requests.Request()
_neon_jwk_client: Optional[jwt.PyJWKClient] = None
_neon_jwk_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Auth helpers (JWT + Cached User + Google ID Token Verification)
# ---------------------------------------------------------------------------

ALGORITHM = "HS256"
bearer_scheme = HTTPBearer(auto_error=False)


def _hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def _verify_password(plain: str, hashed: Optional[str]) -> bool:
    if not hashed:
        return False
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def _create_access_token(
    user_id: int,
    username: str,
    org_id: str,
    role: str = "owner",
    email: Optional[str] = None,
    auth_provider: str = "google",
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload = {
        "sub": str(user_id),
        "username": username,
        "org_id": org_id,
        "role": role,
        "email": email,
        "provider": auth_provider,
        "exp": expire,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def _decode_token(token: str) -> Dict[str, Any]:
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired.")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token.")


def _resolve_user_from_token(token_str: str) -> Dict[str, Any]:
    """Validate JWT and resolve user via L1/Redis cache to avoid DB hits on every request."""
    payload = _decode_token(token_str)
    user_id = int(payload["sub"])
    cache_key = f"sv:user:{user_id}"
    cached = cache_store.get_json(cache_key)
    if isinstance(cached, dict) and cached.get("id") == user_id:
        return cached

    user = db.get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User not found.")
    cache_store.set_json(cache_key, user, settings.CACHE_TTL_USER)
    return user


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Dict[str, Any]:
    if not credentials or not credentials.credentials:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return _resolve_user_from_token(credentials.credentials)


def _verify_google_id_token(id_token_str: str) -> Dict[str, Any]:
    """Verify signed Google OAuth2 ID Token against Google's JWKS and configured client IDs."""
    if not settings.GOOGLE_CLIENT_IDS:
        raise HTTPException(
            status_code=503,
            detail="Google Sign-In is not configured on this server (set GOOGLE_CLIENT_IDS).",
        )
    try:
        idinfo = google_id_token.verify_oauth2_token(
            id_token_str,
            _google_request_adapter,
            audience=None,
        )
    except Exception as exc:
        logger.warning("Google ID token verification failed: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid Google ID token.")

    if idinfo.get("aud") not in settings.GOOGLE_CLIENT_IDS:
        raise HTTPException(status_code=401, detail="Google token audience mismatch.")
    if idinfo.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Invalid Google token issuer.")
    if not idinfo.get("email_verified") or not idinfo.get("email"):
        raise HTTPException(status_code=401, detail="Verified Google email is required.")
    return idinfo


def _get_neon_jwk_client() -> jwt.PyJWKClient:
    global _neon_jwk_client
    jwks_url = settings.NEON_AUTH_JWKS_URL or (
        f"{settings.NEON_AUTH_BASE_URL}/.well-known/jwks.json"
        if settings.NEON_AUTH_BASE_URL
        else ""
    )
    if not jwks_url:
        raise HTTPException(
            status_code=503,
            detail="Neon Auth is not configured on this server (set NEON_AUTH_BASE_URL / NEON_AUTH_JWKS_URL).",
        )
    if _neon_jwk_client is None:
        with _neon_jwk_lock:
            if _neon_jwk_client is None:
                _neon_jwk_client = jwt.PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600)
    return _neon_jwk_client


def _verify_neon_auth_jwt(token_str: str) -> Dict[str, Any]:
    """Verify EdDSA JWT issued by Neon Managed Better Auth against the branch JWKS."""
    if not settings.NEON_AUTH_BASE_URL:
        raise HTTPException(
            status_code=503,
            detail="Neon Auth is not configured on this server (set NEON_AUTH_BASE_URL).",
        )
    parsed = urlparse(settings.NEON_AUTH_BASE_URL)
    expected_issuer = f"{parsed.scheme}://{parsed.netloc}"
    try:
        jwk_client = _get_neon_jwk_client()
        signing_key = jwk_client.get_signing_key_from_jwt(token_str)
        claims = jwt.decode(
            token_str,
            signing_key.key,
            algorithms=["EdDSA"],
            issuer=expected_issuer,
            options={"verify_aud": False},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Neon Auth JWT verification failed: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid or expired Neon Auth token.")

    if not claims.get("sub") or not claims.get("email"):
        raise HTTPException(status_code=401, detail="Neon Auth token missing user subject or email.")
    return claims


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _extract_token(token: Optional[str], authorization: Optional[str]) -> Optional[str]:
    if token:
        return token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def _attach_media_urls(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Enrich visitor/occurrence records with cached direct presigned S3 URLs."""
    for item in items:
        snap_key = item.get("snapshot_key")
        thumb_key = item.get("thumbnail_key")
        if snap_key and not item.get("presigned_snapshot_url"):
            item["presigned_snapshot_url"] = storage.get_cached_presigned_url(snap_key)
        if thumb_key and not item.get("presigned_thumbnail_url"):
            item["presigned_thumbnail_url"] = storage.get_cached_presigned_url(thumb_key)
    return items


# ---------------------------------------------------------------------------
# WebSocket broadcast (Strictly Scoped by org_id)
# ---------------------------------------------------------------------------

async def broadcast_event(event: Dict[str, Any]) -> None:
    target_org = event.get("org_id")
    if not target_org:
        return
    with ws_lock:
        targets = list(ws_clients_by_org.get(target_org, ()))
    if not targets:
        return

    dead: List[WebSocket] = []
    for ws in targets:
        try:
            await ws.send_json({"type": "visitor_event", "data": event})
        except Exception:
            dead.append(ws)
    if dead:
        with ws_lock:
            org_set = ws_clients_by_org.get(target_org)
            if org_set:
                for ws in dead:
                    org_set.discard(ws)


def on_pipeline_event(event: Dict[str, Any]) -> None:
    if main_loop and main_loop.is_running():
        asyncio.run_coroutine_threadsafe(broadcast_event(event), main_loop)


# ---------------------------------------------------------------------------
# Multi-Tenant Pipeline Manager
# ---------------------------------------------------------------------------

pipeline_manager = PipelineManager(db=db, event_callback=on_pipeline_event)


# ---------------------------------------------------------------------------
# Fallback 72h Purge Background Loop (Complements Neon Function Cron Trigger)
# ---------------------------------------------------------------------------

def _snapshot_purge_loop() -> None:
    """Fallback maintenance loop for local runs when Neon cron isn't driving DB cleanup."""
    while True:
        time.sleep(3600)
        try:
            s3_del, db_del = db.purge_old_snapshots(
                retention_hours=settings.SNAPSHOT_RETENTION_HOURS,
                storage_mgr=storage,
                strict_delete=settings.STRICT_72H_PARTITION_PURGE,
            )
            if s3_del or db_del:
                logger.info(
                    "Fallback 72h purge: deleted %d S3 files, removed %d DB records.",
                    s3_del,
                    db_del,
                )
        except Exception as exc:
            logger.warning("Snapshot purge error: %s", exc)


# ---------------------------------------------------------------------------
# App Lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()

    # Bootstrap local Admin user only when local password login is allowed
    if settings.ALLOW_LOCAL_PASSWORD_LOGIN:
        admin_hash = _hash_password(settings.ADMIN_PASSWORD)
        db.ensure_admin_user(
            settings.ADMIN_USERNAME,
            admin_hash,
            org_id=settings.ADMIN_ORG_ID,
            role="admin",
        )
        admin = db.get_user_by_username(settings.ADMIN_USERNAME)
        if admin:
            admin_org = admin.get("org_id", settings.ADMIN_ORG_ID)
            saved_cam = db.get_camera(admin_org, settings.DEFAULT_CAMERA_ID)
            saved_src = (saved_cam.get("source_url") if saved_cam else "") or ""
            env_src = settings.CAMERA_SOURCE.strip()
            env_disabled = not env_src or env_src.lower() in ("none", "off")
            # Resume saved network streams (rtsp/http), or start local webcam only when CAMERA_SOURCE enables it
            if saved_src.lower().startswith(("rtsp://", "rtsps://", "http://", "https://", "rtmp://")):
                initial_src = saved_src
            elif not env_disabled:
                initial_src = saved_src if (saved_src and saved_src.lower() not in ("none", "off") and not saved_src.lower().startswith("mobile://")) else env_src
            else:
                initial_src = ""

            if initial_src:
                pipeline_manager.start_camera(
                    org_id=admin_org,
                    user_id=admin["id"],
                    camera_id=settings.DEFAULT_CAMERA_ID,
                    source=initial_src,
                )

    purge_thread = threading.Thread(target=_snapshot_purge_loop, daemon=True, name="PurgeFallback")
    purge_thread.start()

    logger.info(
        "SentinelVision Multi-Tenant Backend started (cache=%s, local_admin=%s).",
        cache_store.backend_name,
        settings.ALLOW_LOCAL_PASSWORD_LOGIN,
    )
    yield
    pipeline_manager.stop_all()
    logger.info("SentinelVision Backend stopped.")


app = FastAPI(title="SentinelVision Surveillance API", version="3.0.0", lifespan=lifespan)

# --- CORS: restrict to known origins in production ---
# In development, allow localhost and Expo origins
_allowed_origins = [
    "http://localhost:8081",      # Expo web
    "http://localhost:19006",     # Expo web alternative
    "exp://127.0.0.1:8081",       # Expo Go
    "exp://localhost:8081",       # Expo Go
    "capacitor://localhost",      # Capacitor iOS
    "capacitor://localhost:8081", # Capacitor Android
    "http://10.0.2.2:8081",       # Android emulator
]
# Allow override via env for custom deployments
_env_origins = os.getenv("ALLOWED_ORIGINS", "").split(",")
_allowed_origins.extend([o.strip() for o in _env_origins if o.strip()])

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "If-None-Match", "X-Force-Fetch"],
    expose_headers=["ETag"],
    max_age=3600,
)

# --- Security Headers Middleware ---
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    # HSTS (only if FORCE_HTTPS)
    if settings.FORCE_HTTPS:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    # CSP - restrictive
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; "
        "font-src 'self'; "
        "connect-src 'self' wss: https:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    # Remove server header
    response.headers.pop("Server", None)
    return response

# --- HTTPS Enforcement Middleware ---
@app.middleware("http")
async def https_enforcement_middleware(request: Request, call_next):
    if settings.FORCE_HTTPS:
        # Check X-Forwarded-Proto header (set by reverse proxy)
        forwarded_proto = request.headers.get("X-Forwarded-Proto", "")
        if forwarded_proto == "http":
            # Redirect to HTTPS
            url = request.url.replace(scheme="https")
            return Response(status_code=301, headers={"Location": str(url)})
        # Or check if request is not secure (for direct connections)
        if request.url.scheme == "http" and not request.client.host in ("127.0.0.1", "localhost", "::1"):
            url = request.url.replace(scheme="https")
            return Response(status_code=301, headers={"Location": str(url)})
    return await call_next(request)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str
    password: str


class GoogleLoginRequest(BaseModel):
    id_token: str


class NeonLoginRequest(BaseModel):
    token: str


class RenameVisitorRequest(BaseModel):
    name: str


class CameraSourceRequest(BaseModel):
    source: str
    camera_id: str = "cam-01"
    name: str = "Primary Camera"


# ---------------------------------------------------------------------------
# Auth endpoints (Public)
# ---------------------------------------------------------------------------

def _issue_user_session_response(user: Dict[str, Any], auth_provider: Optional[str] = None) -> Dict[str, Any]:
    org_id = user.get("org_id", settings.DEFAULT_ORG_ID)
    role = user.get("role", "owner")
    provider = auth_provider or user.get("auth_provider", "local")
    cache_store.set_json(f"sv:user:{user['id']}", user, settings.CACHE_TTL_USER)
    token = _create_access_token(
        user_id=user["id"],
        username=user["username"],
        org_id=org_id,
        role=role,
        email=user.get("email"),
        auth_provider=provider,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user["id"],
        "username": user["username"],
        "email": user.get("email"),
        "display_name": user.get("display_name") or user["username"],
        "avatar_url": user.get("avatar_url"),
        "auth_provider": provider,
        "org_id": org_id,
        "role": role,
    }


@app.post("/api/auth/google")
def google_login(body: GoogleLoginRequest, request: Request):
    """
    Authenticate with a signed Google OAuth2 ID token.
    Provisions or links an isolated user & tenant (`org_id = usr_<hex>`), ensuring
    no user can view or access another user's cameras, visitors, or snapshots.
    """
    ip = _client_ip(request)
    allowed, remaining, lockout = login_rate_limiter.check_limit(ip)
    if not allowed:
        if lockout:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts. Locked out for {lockout // 60} minutes.",
                headers={"Retry-After": str(lockout)},
            )
        raise HTTPException(status_code=429, detail="Rate limited. Wait before retrying.")

    idinfo = _verify_google_id_token(body.id_token)
    user = db.upsert_google_user(
        google_sub=idinfo["sub"],
        email=idinfo["email"],
        display_name=idinfo.get("name"),
        avatar_url=idinfo.get("picture"),
    )
    login_rate_limiter.record_success(ip)
    return _issue_user_session_response(user, auth_provider="google")


@app.post("/api/auth/neon")
def neon_login(body: NeonLoginRequest, request: Request):
    """
    Exchange a verified Neon Managed Better Auth JWT for a tenant-scoped
    SentinelVision session (`org_id = usr_<hex>`).
    """
    ip = _client_ip(request)
    allowed, remaining, lockout = login_rate_limiter.check_limit(ip)
    if not allowed:
        if lockout:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts. Locked out for {lockout // 60} minutes.",
                headers={"Retry-After": str(lockout)},
            )
        raise HTTPException(status_code=429, detail="Rate limited. Wait before retrying.")

    claims = _verify_neon_auth_jwt(body.token)
    user = db.upsert_neon_auth_user(
        neon_auth_id=claims["sub"],
        email=claims["email"],
        display_name=claims.get("name"),
        avatar_url=claims.get("image"),
    )
    login_rate_limiter.record_success(ip)
    return _issue_user_session_response(user, auth_provider="neon_auth")


@app.post("/api/auth/login")
def login(body: LoginRequest, request: Request):
    if not settings.ALLOW_LOCAL_PASSWORD_LOGIN:
        raise HTTPException(
            status_code=403,
            detail="Password login is disabled. Please sign in with Google or Neon Auth.",
        )
    ip = _client_ip(request)
    allowed, remaining, lockout = login_rate_limiter.check_limit(ip)
    if not allowed:
        if lockout:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts. Locked out for {lockout // 60} minutes.",
                headers={"Retry-After": str(lockout)},
            )
        raise HTTPException(status_code=429, detail="Rate limited. Wait before retrying.")

    user = db.get_user_by_username(body.username)
    if not user or not _verify_password(body.password, user.get("password_hash")):
        login_rate_limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    login_rate_limiter.record_success(ip)
    return _issue_user_session_response(user, auth_provider=user.get("auth_provider", "local"))


@app.get("/api/auth/config")
def auth_config():
    """Public capability metadata so mobile clients know supported sign-in methods."""
    return {
        "google_enabled": bool(settings.GOOGLE_CLIENT_IDS),
        "google_client_ids": list(settings.GOOGLE_CLIENT_IDS),
        "local_login_enabled": settings.ALLOW_LOCAL_PASSWORD_LOGIN,
        "neon_auth_enabled": bool(settings.NEON_AUTH_BASE_URL),
        "neon_auth_url": settings.NEON_AUTH_BASE_URL or None,
        "retention_hours": settings.SNAPSHOT_RETENTION_HOURS,
    }


@app.get("/api/auth/me")
def me(current_user: Dict = Depends(get_current_user)):
    return {
        "user_id": current_user["id"],
        "username": current_user["username"],
        "email": current_user.get("email"),
        "display_name": current_user.get("display_name") or current_user["username"],
        "avatar_url": current_user.get("avatar_url"),
        "auth_provider": current_user.get("auth_provider", "local"),
        "org_id": current_user.get("org_id", settings.DEFAULT_ORG_ID),
        "role": current_user.get("role", "owner"),
    }


@app.get("/api/neon/services-status")
def neon_status(current_user: Dict = Depends(get_current_user)):
    from neon_services import neon_services
    return {
        "user": current_user["username"],
        "org_id": current_user.get("org_id", settings.DEFAULT_ORG_ID),
        "cache": cache_store.health(),
        "services": neon_services.test_all_services(),
    }


# ---------------------------------------------------------------------------
# Authenticated Tenant-Scoped Snapshot Serving (Fallback to Presigned S3)
# ---------------------------------------------------------------------------

@app.get("/api/snapshots/{key:path}")
async def get_snapshot_file(
    key: str,
    token: Optional[str] = None,
    authorization: Optional[str] = Header(default=None),
):
    """
    Serve snapshot/thumbnail bytes only to the owning tenant (`org_id`).
    Rejects unauthenticated or cross-tenant requests with 401/403.
    """
    raw_tok = _extract_token(token, authorization)
    if not raw_tok:
        raise HTTPException(status_code=401, detail="Authentication required for snapshot access.")

    current_user = _resolve_user_from_token(raw_tok)
    clean_key = key.lstrip("/")
    if not clean_key.startswith(f"{current_user['org_id']}/"):
        raise HTTPException(status_code=403, detail="Access denied for another tenant's snapshot.")

    img_bytes = storage.get_object_bytes(clean_key)
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Snapshot not found or expired.")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=604800, immutable"},
    )


# ---------------------------------------------------------------------------
# Tenant-Scoped Camera & Health Routes
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health(current_user: Dict = Depends(get_current_user)):
    org_id = current_user["org_id"]
    pipe = pipeline_manager.get_primary_pipeline(org_id)
    return {
        "status": "online",
        "camera_connected": pipe.stream.is_connected if pipe else False,
        "camera_source": str(pipe.stream.source) if pipe else "",
        "camera_id": pipe._camera_id if pipe else settings.DEFAULT_CAMERA_ID,
        "fps": pipe.fps if pipe else 0.0,
        "stream_fps": pipe.stream_fps if pipe else 0.0,
        "telemetry": pipe.get_telemetry() if pipe else {},
        "recognizer_mode": pipe.recognizer.mode if pipe else "standby",
        "cache": cache_store.health(),
        "user": current_user["username"],
        "org_id": org_id,
    }


@app.get("/api/cameras")
def list_cameras(current_user: Dict = Depends(get_current_user)):
    org_id = current_user["org_id"]
    cams = db.list_cameras(org_id)
    for cam in cams:
        pipe = pipeline_manager.get_pipeline(org_id, cam["camera_id"])
        cam["connected"] = pipe.stream.is_connected if pipe else False
        cam["fps"] = pipe.stream_fps if pipe else 0.0
    return {"cameras": cams}


@app.post("/api/cameras")
@app.post("/api/camera/source")
def switch_camera_source(
    body: CameraSourceRequest,
    current_user: Dict = Depends(get_current_user),
):
    src = body.source.strip()
    cam_id = body.camera_id.strip() or "cam-01"
    if not src:
        raise HTTPException(status_code=400, detail="Camera source cannot be empty.")

    org_id = current_user["org_id"]
    if src.lower() in ("none", "off", "disable"):
        pipeline_manager.stop_camera(org_id, cam_id)
        cam = db.upsert_camera(
            org_id=org_id,
            owner_user_id=current_user["id"],
            camera_id=cam_id,
            source_url="none",
            name=body.name.strip() or "Primary Camera",
        )
        cache_store.bump_org_version(org_id)
        return {"status": "stopped", "camera": cam}

    cam = db.upsert_camera(
        org_id=org_id,
        owner_user_id=current_user["id"],
        camera_id=cam_id,
        source_url=src,
        name=body.name.strip() or "Primary Camera",
    )
    pipeline_manager.start_camera(
        org_id=org_id,
        user_id=current_user["id"],
        camera_id=cam_id,
        source=src,
    )
    cache_store.bump_org_version(org_id)
    return {"status": "switching", "camera": cam}


@app.delete("/api/cameras/{camera_id}")
def delete_camera(
    camera_id: str,
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    pipeline_manager.stop_camera(org_id, camera_id)
    deleted = db.delete_camera(org_id, camera_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Camera not found.")
    cache_store.bump_org_version(org_id)
    return {"status": "deleted", "camera_id": camera_id}


# ---------------------------------------------------------------------------
# Cached Surveillance Read Endpoints (Scoped by org_id)
# ---------------------------------------------------------------------------

@app.get("/api/stats")
def get_stats(
    camera_id: Optional[str] = None,
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    org_ver = cache_store.get_org_version(org_id)
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cache_key = f"sv:v{org_ver}:stats:{org_id}:{camera_id or 'all'}:{today_str}"

    stats = cache_store.get_json(cache_key)
    if not isinstance(stats, dict):
        stats = db.get_stats(org_id=org_id, active_in_frame=0, camera_id=camera_id)
        cache_store.set_json(cache_key, stats, settings.CACHE_TTL_STATS)
    else:
        stats = dict(stats)

    pipe = pipeline_manager.get_pipeline(org_id, camera_id) if camera_id else pipeline_manager.get_primary_pipeline(org_id)
    stats["active_in_frame"] = pipe.active_in_frame if pipe else 0
    stats["camera_connected"] = pipe.stream.is_connected if pipe else False
    stats["fps"] = pipe.fps if pipe else 0.0
    stats["stream_fps"] = pipe.stream_fps if pipe else 0.0
    stats["cache_backend"] = cache_store.backend_name
    return stats


@app.get("/api/visitors")
def get_visitors(
    if_none_match: Optional[str] = Header(default=None),
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    org_ver = cache_store.get_org_version(org_id)
    etag = f'W/"{org_id}-{org_ver}-v"'
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})

    cache_key = f"sv:v{org_ver}:visitors:{org_id}"
    visitors = cache_store.get_json(cache_key)
    if visitors is None:
        visitors = _attach_media_urls(db.list_visitors(org_id=org_id))
        cache_store.set_json(cache_key, visitors, settings.CACHE_TTL_VISITORS)

    return JSONResponse(content={"visitors": visitors}, headers={"ETag": etag})


@app.patch("/api/visitors/{visitor_id}")
def rename_visitor(
    visitor_id: int,
    body: RenameVisitorRequest,
    current_user: Dict = Depends(get_current_user),
):
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Name cannot be empty.")
    org_id = current_user["org_id"]
    new_name = body.name.strip()
    updated = db.rename_visitor(visitor_id, new_name, org_id=org_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Visitor not found.")

    pipe = pipeline_manager.get_primary_pipeline(org_id)
    if pipe:
        pipe.update_visitor_name(visitor_id, new_name)
    cache_store.bump_org_version(org_id)
    return {"id": visitor_id, "name": new_name}


@app.get("/api/occurrences")
@app.get("/api/events")
def get_occurrences(
    limit: int = 50,
    camera_id: Optional[str] = None,
    visitor_id: Optional[int] = None,
    if_none_match: Optional[str] = Header(default=None),
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    safe_limit = max(1, min(limit, 200))
    org_ver = cache_store.get_org_version(org_id)
    etag = f'W/"{org_id}-{org_ver}-o-{camera_id or "all"}-{visitor_id or "all"}-{safe_limit}"'
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})

    cache_key = f"sv:v{org_ver}:occ:{org_id}:{camera_id or 'all'}:{visitor_id or 'all'}:{safe_limit}"
    records = cache_store.get_json(cache_key)
    if records is None:
        records = _attach_media_urls(
            db.list_occurrences(
                org_id=org_id,
                camera_id=camera_id,
                visitor_id=visitor_id,
                limit=safe_limit,
            )
        )
        cache_store.set_json(cache_key, records, settings.CACHE_TTL_OCCURRENCES)

    return JSONResponse(content={"occurrences": records, "events": records}, headers={"ETag": etag})


@app.get("/api/visitors/{visitor_id}/occurrences")
@app.get("/api/visitors/{visitor_id}/events")
def get_visitor_occurrences(
    visitor_id: int,
    limit: int = 200,
    if_none_match: Optional[str] = Header(default=None),
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    safe_limit = max(1, min(limit, 200))
    org_ver = cache_store.get_org_version(org_id)
    etag = f'W/"{org_id}-{org_ver}-vo-{visitor_id}-{safe_limit}"'
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})

    cache_key = f"sv:v{org_ver}:vo:{org_id}:{visitor_id}:{safe_limit}"
    records = cache_store.get_json(cache_key)
    if records is None:
        records = _attach_media_urls(
            db.get_visitor_occurrences(visitor_id=visitor_id, org_id=org_id, limit=safe_limit)
        )
        cache_store.set_json(cache_key, records, settings.CACHE_TTL_OCCURRENCES)

    return JSONResponse(content={"occurrences": records, "events": records}, headers={"ETag": etag})


@app.patch("/api/occurrences/{occurrence_id}/review")
def review_occurrence(
    occurrence_id: int,
    current_user: Dict = Depends(get_current_user),
):
    org_id = current_user["org_id"]
    ok = db.mark_occurrence_reviewed(occurrence_id, org_id=org_id, reviewed=True)
    if not ok:
        raise HTTPException(status_code=404, detail="Occurrence not found.")
    cache_store.bump_org_version(org_id)
    return {"occurrence_id": occurrence_id, "reviewed_flag": True}


@app.post("/api/admin/clear")
def clear_all_data(current_user: Dict = Depends(get_current_user)):
    """Clear all visitors and occurrences for the authenticated tenant only."""
    org_id = current_user["org_id"]
    db.clear_all(org_id=org_id, storage_mgr=storage)
    pipe = pipeline_manager.get_primary_pipeline(org_id)
    if pipe:
        pipe.clear_cache()
    cache_store.bump_org_version(org_id)
    logger.info("Org %s cleared their surveillance data.", org_id)
    return {"status": "cleared", "org_id": org_id}


# ---------------------------------------------------------------------------
# Authenticated Tenant-Scoped MJPEG Live Stream
# ---------------------------------------------------------------------------

@app.get("/api/stream/mjpeg")
async def mjpeg_stream(
    token: Optional[str] = None,
    camera_id: str = "cam-01",
    authorization: Optional[str] = Header(default=None),
):
    raw_tok = _extract_token(token, authorization)
    if not raw_tok:
        raise HTTPException(status_code=401, detail="Authentication token required for live stream.")

    user = _resolve_user_from_token(raw_tok)
    org_id = user["org_id"]

    # Ensure user isn't streaming an arbitrary camera outside their org
    cam_record = db.get_camera(org_id, camera_id)
    pipe = pipeline_manager.get_pipeline(org_id, camera_id)
    if pipe is None and cam_record is None and camera_id != "cam-01":
        raise HTTPException(status_code=403, detail="Camera does not belong to your account.")

    placeholder_jpeg = SurveillancePipeline._make_placeholder_jpeg(
        "Connect a camera in Settings for your account"
    )

    async def frame_generator():
        last_seq = -1
        while True:
            active_pipe = pipeline_manager.get_pipeline(org_id, camera_id)
            if active_pipe is None:
                jpeg = placeholder_jpeg
                await asyncio.sleep(0.5)
            else:
                jpeg, seq = await asyncio.to_thread(active_pipe.wait_for_jpeg, last_seq, 0.25)
                if not jpeg or seq == last_seq:
                    continue
                last_seq = seq

            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n"
                + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                + jpeg
                + b"\r\n"
            )

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )


# ---------------------------------------------------------------------------
# Authenticated Tenant-Scoped WebSocket Events
# ---------------------------------------------------------------------------

@app.websocket("/ws/events")
async def websocket_events(ws: WebSocket, token: Optional[str] = None):
    raw_tok = _extract_token(token, ws.headers.get("authorization"))
    if not raw_tok:
        await ws.close(code=1008)
        return

    try:
        user = _resolve_user_from_token(raw_tok)
    except HTTPException:
        await ws.close(code=1008)
        return

    org_id = user["org_id"]
    await ws.accept()
    with ws_lock:
        ws_clients_by_org[org_id].add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        with ws_lock:
            org_set = ws_clients_by_org.get(org_id)
            if org_set:
                org_set.discard(ws)


@app.websocket("/ws/camera-ingest")
async def websocket_camera_ingest(
    ws: WebSocket,
    token: Optional[str] = None,
    camera_id: str = "cam-01",
):
    """Stream JPEG frames directly from a mobile phone camera into the tenant's AI pipeline."""
    raw_tok = _extract_token(token, ws.headers.get("authorization"))
    if not raw_tok:
        await ws.close(code=1008)
        return

    try:
        user = _resolve_user_from_token(raw_tok)
    except HTTPException:
        await ws.close(code=1008)
        return

    org_id = user["org_id"]
    clean_cam_id = camera_id.strip() or "cam-01"
    mobile_src = f"mobile://{clean_cam_id}"

    db.upsert_camera(
        org_id=org_id,
        owner_user_id=user["id"],
        camera_id=clean_cam_id,
        source_url=mobile_src,
        name="Mobile Camera",
    )
    pipe = pipeline_manager.start_camera(
        org_id=org_id,
        user_id=user["id"],
        camera_id=clean_cam_id,
        source=mobile_src,
    )
    cache_store.bump_org_version(org_id)
    await ws.accept()
    logger.info("Mobile camera ingest connected for org=%s cam=%s.", org_id, clean_cam_id)

    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            raw_bytes: Optional[bytes] = msg.get("bytes")
            if raw_bytes is None and msg.get("text"):
                txt = msg["text"].strip()
                if txt.startswith("data:image/") and "," in txt:
                    txt = txt.split(",", 1)[1]
                try:
                    raw_bytes = base64.b64decode(txt)
                except Exception:
                    continue
            if not raw_bytes:
                continue
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if frame is not None:
                pipe.stream.push_external_frame(frame)
    except WebSocketDisconnect:
        pass
    finally:
        pipe.stream.set_disconnected()
        logger.info("Mobile camera ingest disconnected for org=%s cam=%s.", org_id, clean_cam_id)
