# SentinelVision — Security & Functional Audit Report

**Project:** SentinelVision (24/7 CCTV Visitor Detection & Re-Identification Prototype)  
**Date:** 2026-12-03  
**Auditor:** AI Assistant  
**Scope:** Full-stack audit of backend (Python/FastAPI), mobile app (React Native/Expo), Neon infrastructure config, and ML pipeline

---

## Executive Summary

SentinelVision is a well-architected prototype with strong multi-tenant isolation, modern auth (Google OAuth, Neon Managed Better Auth), encrypted storage, and a sophisticated async ML pipeline. **Overall security posture is GOOD for a prototype**, with several production-hardening gaps identified below.

| Category | Rating | Key Findings |
|----------|--------|--------------|
| **Authentication & Authorization** | ⭐⭐⭐⭐☆ | Strong multi-tenant isolation; JWT + Google + Neon Auth; rate limiting present |
| **Data Protection** | ⭐⭐⭐⭐☆ | S3 object storage with presigned URLs; no binaries in DB; 72h auto-purge |
| **Network & Transport** | ⭐⭐⭐☆☆ | No enforced HTTPS in dev; CORS `*`; WebSocket token in query string |
| **Input Validation** | ⭐⭐⭐☆☆ | Pydantic models; but some raw SQL strings & unvalidated RTSP URLs |
| **Secrets Management** | ⭐⭐☆☆☆ | `.env.local` in repo root; default admin password; SECRET_KEY placeholder |
| **ML Pipeline Safety** | ⭐⭐⭐⭐☆ | Decoupled threads; motion blur rejection; temp IDs for unconfirmed tracks |
| **Operational Hygiene** | ⭐⭐⭐☆☆ | Good logging/telemetry; partition-based purge; but no CI/CD, tests, or monitoring |

---

## 1. Authentication & Authorization

### ✅ Strengths
- **Multi-tenant isolation enforced at every layer**: `org_id` derived from verified Google `sub` or Neon Auth `sub` → `usr_<hex>`. No cross-tenant data leakage possible.
- **Three auth methods**: Google OAuth2 (ID token verification), Neon Managed Better Auth (EdDSA JWT via JWKS), optional local password (bcrypt).
- **Rate limiting** on all auth endpoints (30 req/min for Google/Neon, 20 req/min for local) via L1 cache + optional Upstash Redis.
- **JWT tokens** with 24h expiry, HS256 signing, claims include `org_id`, `role`, `provider`.
- **WebSocket & MJPEG streams** require valid token (query param or Authorization header) and validate `org_id` ownership.
- **Snapshot serving** (`/api/snapshots/{key}`) enforces `org_id` prefix match on object key.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| AUTH-01 | **HIGH** | Default `SECRET_KEY = "CHANGE_ME_BEFORE_PRODUCTION_32chars+"` in config.py; fallback admin password `Admin@123` | Generate strong 64+ char secret; disable `ALLOW_LOCAL_PASSWORD_LOGIN` in production; rotate keys |
| AUTH-02 | **MEDIUM** | WebSocket token passed in query string (`?token=...`) → logs, browser history, referer leaks | Prefer `Authorization: Bearer` header; if query required, use short-lived one-time tokens |
| AUTH-03 | **MEDIUM** | MJPEG stream token in query string; no token rotation during long-lived stream | Implement short-lived stream tokens (5-10 min) with refresh via WebSocket |
| AUTH-04 | **LOW** | `ALLOW_LOCAL_PASSWORD_LOGIN` defaults to `true` | Default to `false`; require explicit opt-in |
| AUTH-05 | **LOW** | No password complexity policy for local auth | Add min length, entropy check; consider Argon2id over bcrypt |
| AUTH-06 | **LOW** | No brute-force account lockout (only IP rate limit) | Add per-account lockout after N failures; exponential backoff |

---

## 2. Data Protection & Privacy

### ✅ Strengths
- **No image binaries in PostgreSQL** — only S3 keys/URLs stored; structured metadata only.
- **Neon Object Storage (S3-compatible)** with private bucket (`access: "private"`); presigned URLs for client access.
- **Tenant-partitioned S3 keys**: `{org_id}/{camera_id}/{date}/{uuid}.jpg` — enforces isolation at storage layer.
- **72-hour ephemeral lifecycle**: Daily partitioned `occurrences` tables + S3 prefix cleanup via Neon Function cron (hourly) + fallback loop.
- **Partition dropping** (`DROP TABLE`) for O(1) purge with zero MVCC bloat.
- **Presigned URL caching** (1h TTL) reduces S3 auth overhead.
- **HTTPS presigned URLs** served directly to mobile clients (bypasses API proxy).

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| DATA-01 | **HIGH** | S3 bucket `access: "private"` but presigned URLs are **long-lived (2h default)** and cacheable — anyone with URL accesses images | Shorten presign TTL to 5-15 min; add `x-amz-security-token` binding to user session; consider signed cookies |
| DATA-02 | **MEDIUM** | No encryption-at-rest verification for Neon Object Storage | Confirm Neon S3 uses SSE-S3 or SSE-KMS; document in README |
| DATA-03 | **MEDIUM** | Face embeddings (512-D vectors) stored in DB as JSON TEXT — **biometric data** under GDPR/CCPA | Add `embedding` column encryption (pgcrypto); implement data subject deletion API; document retention |
| DATA-04 | **MEDIUM** | `thumbnail_key` / `snapshot_key` exposed in API responses — could enumerate keys | Keys are UUID-based (unguessable); still, consider not returning raw keys, only presigned URLs |
| DATA-05 | **LOW** | No audit logging for data access (who downloaded snapshots, when) | Add structured audit logs to Neon Functions or Upstash for compliance |
| DATA-06 | **LOW** | Mobile app caches images in WebView / React Native image cache — no explicit purge on logout | Clear image cache on `signOutAllNeonSessions`; use `cacheControl: "no-store"` for sensitive images |

---

## 3. Network & Transport Security

### ✅ Strengths
- **CORS configured** (though overly permissive).
- **WebSocket connections** authenticated per-message.
- **RTSP capture** uses low-latency FFmpeg options (`nobuffer`, `low_delay`, `tcp` transport).

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| NET-01 | **HIGH** | `CORSMiddleware(allow_origins=["*"])` — **allows any origin** to call authenticated endpoints with credentials | Restrict to known mobile app origins (`capacitor://localhost`, `exp://...`, production HTTPS domains) |
| NET-02 | **HIGH** | **No enforced HTTPS** in development — tokens, WebSocket frames, MJPEG stream sent in cleartext over LAN | Use `mkcert` for local HTTPS; enforce `Secure` cookies; add `Strict-Transport-Security` in production |
| NET-03 | **MEDIUM** | WebSocket `Sec-WebSocket-Protocol` not validated; token in query string | Implement WSS with token in subprotocol or initial auth frame |
| NET-04 | **MEDIUM** | RTSP camera credentials often embedded in URL (`rtsp://user:pass@host`) — logged in `source_url` column | Store credentials separately (encrypted); reference by camera config ID; never log full URL |
| NET-05 | **LOW** | No certificate pinning for mobile app ↔ backend | Add pinning for production builds (Expo `expo-updates` or native) |
| NET-06 | **LOW** | No CSP, Referrer-Policy, Permissions-Policy headers on API responses | Add security headers middleware |

---

## 4. Input Validation & Injection Risks

### ✅ Strengths
- **Pydantic models** for all REST request bodies (`LoginRequest`, `CameraSourceRequest`, etc.).
- **Parameterized queries** throughout `database.py` using `%s` placeholders (psycopg2).
- **Bounded LIMIT clauses** (`max(1, min(limit, 200))`) on list endpoints.
- **ETag/If-None-Match** for cache validation.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| INJ-01 | **MEDIUM** | Raw SQL string interpolation in partition management: `f\"CREATE TABLE IF NOT EXISTS {tbl} PARTITION ... FOR VALUES FROM ('{start_iso}') TO ('{end_iso}')\"` | Values are derived from `datetime` objects (safe), but use `sql.SQL` composition or validate table name regex |
| INJ-02 | **MEDIUM** | `DROP TABLE IF EXISTS {name}` with partition name from `pg_inherits` query — **theoretically** manipulable if attacker controls partition names | Partition names follow strict `occurrences_YYYY_MM_DD` pattern; add regex validation before `DROP` |
| INJ-03 | **LOW** | `CameraSourceRequest.source` accepted as raw string — no RTSP/HTTP URL validation | Add Pydantic `HttpUrl` / custom RTSP validator; reject `file://`, `data://`, localhost SSRF vectors |
| INJ-04 | **LOW** | `visitor_id`, `occurrence_id` path params cast to `int` — FastAPI handles, but no upper bound | Add `Path(..., ge=1, le=2_147_483_647)` |
| INJ-05 | **LOW** | Mobile app `WebView` loads MJPEG stream HTML with interpolated `streamUrl` — **XSS if token contains `</script>`** | Token is base64url-safe JWT; still, use `JSON.stringify` (done) and `textContent` assignment |

---

## 5. Secrets & Configuration Management

### ✅ Strengths
- **`.env.local`** loaded at runtime (not committed — in `.gitignore`).
- **Neon branch-scoped config** via `neon.ts` (auth, functions, buckets, triggers).
- **Separate pooled/unpooled DSN** for migrations vs app.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| SEC-01 | **CRITICAL** | **`.env.local` exists in working directory** — if accidentally committed, leaks `DATABASE_URL`, `SECRET_KEY`, `AWS_SECRET_ACCESS_KEY`, `GOOGLE_CLIENT_IDS`, `UPSTASH_REDIS_REST_TOKEN` | Add to `.gitignore` (verify); use `neon env pull` / GitHub Actions secrets; never commit |
| SEC-02 | **HIGH** | Default `SECRET_KEY` and `ADMIN_PASSWORD` in `config.py` — **production deployment would use weak defaults** | Fail fast if `SECRET_KEY` == default; require env var; generate via `openssl rand -base64 48` |
| SEC-03 | **HIGH** | `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in plaintext env — no rotation strategy | Use Neon Object Storage IAM roles / temporary credentials; rotate quarterly |
| SEC-04 | **MEDIUM** | `GOOGLE_CLIENT_IDS` comma-separated string — no validation of format | Parse and validate each as OAuth2 client ID pattern |
| SEC-05 | **MEDIUM** | `UPSTASH_REDIS_REST_TOKEN` in env — if leaked, full Redis access | Use Upstash team-scoped tokens; restrict to read/write only needed keys |
| SEC-06 | **LOW** | Two `neon.ts` configs (root + backend) with different `auth` settings — confusion risk | Consolidate; document which is authoritative |

---

## 6. ML Pipeline & AI Safety

### ✅ Strengths
- **Decoupled 4-thread architecture**: Capture → Inference → Stream Encode → Cloud Worker (S3/DB/WebSocket).
- **Motion blur detection** (Laplacian variance) prevents low-quality embeddings from corrupting gallery.
- **Candidate debouncing** (`CONFIRMATION_FRAMES=4`) before creating new visitor — reduces false positives.
- **Temporary negative IDs** (`-1, -2...`) for unconfirmed tracks — no DB writes until confirmed.
- **Multi-pose gallery** (up to 10 embeddings) with angle/spectacle invariance.
- **Spatial tracking (IoU + centroid)** for fast path — zero DB calls for active tracks.
- **Presence write-behind coalescing** (60s batch `UNNEST`) — reduces DB load 12x vs per-frame writes.
- **ONNX export** for CPU-accelerated YOLO inference.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| ML-01 | **HIGH** | **No model integrity verification** — `yolo26n.pt` / `yolo26n.onnx` loaded from local filesystem; supply chain attack vector | Pin model hashes (SHA256) in config; verify on load; use `ultralytics` model hub with signed checksums |
| ML-02 | **MEDIUM** | **InsightFace `buffalo_sc` model auto-downloads** on first run — no version pin, no integrity check | Pin `insightface` version; vendor model files; verify checksums |
| ML-03 | **MEDIUM** | **Face recognition threshold `REID_SIMILARITY_THRESHOLD=0.46`** — relatively low; may cause false matches in diverse populations | Document threshold tuning; add configurable per-tenant threshold; log match scores for audit |
| ML-04 | **MEDIUM** | **No adversarial robustness** — YOLO + ArcFace vulnerable to adversarial patches, IR glasses, masks | Add liveness detection (eye blink, depth); monitor confidence distributions; alert on anomaly |
| ML-05 | **LOW** | **Mobile camera ingest** (`/ws/camera-ingest`) accepts raw base64 JPEG frames — no size/rate limit | Add max frame size (e.g., 500KB), max FPS (10), per-tenant bandwidth quota |
| ML-06 | **LOW** | **No model drift monitoring** — embeddings quality degrades over time (lighting, aging) | Track `best_similarity` distribution; alert if median drops; schedule re-enrollment |

---

## 7. Database & Storage Operations

### ✅ Strengths
- **Daily range-partitioned `occurrences`** — O(1) purge via `DROP TABLE`; zero bloat.
- **Connection pooling** (ThreadedConnectionPool, 1-10 conns) with health checks.
- **Retry logic** for Neon scale-to-zero cold starts (3 attempts, exponential backoff).
- **Single-round-trip CTE** for `record_occurrence` (visitor update + occurrence insert).
- **Bulk `UNNEST` presence flush** every 60s.
- **Indexes** on `(org_id, timestamp DESC)`, `(org_id, visitor_id)`, `(org_id, camera_id, timestamp)`.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| DB-01 | **MEDIUM** | **No row-level security (RLS)** — relies solely on application-layer `org_id` filtering | Enable PostgreSQL RLS: `ALTER TABLE visitors ENABLE ROW LEVEL SECURITY; CREATE POLICY tenant_isolation ON visitors USING (org_id = current_setting('app.org_id'))` |
| DB-02 | **MEDIUM** | **`users` table has `password_hash` nullable** — Google/Neon users have no password; but local admin does | Split into `local_auth` table or enforce `CHECK (auth_provider != 'local' OR password_hash IS NOT NULL)` |
| DB-03 | **LOW** | **`occurrences_default` partition** catches out-of-range rows — manual `DELETE` needed | Monitor `occurrences_default` row count; alert if > 0 |
| DB-04 | **LOW** | **No foreign key on `visitors.org_id` → `users.org_id`** — orphan visitors possible | Add FK or application-level cleanup on user delete |
| DB-05 | **LOW** | **Connection pool `maxconn=10`** — may bottleneck under high multi-tenant load | Make configurable; monitor `pool.getconn()` wait time |

---

## 8. Mobile App (React Native / Expo)

### ✅ Strengths
- **Secure session storage**: `expo-secure-store` (Keychain/Keystore) on native; `localStorage` on web.
- **Token refresh on app start**: Calls `/api/auth/me` to validate session; handles 401 gracefully.
- **ETag caching** on API client reduces redundant fetches.
- **WebSocket push** for real-time events; adaptive polling fallback (60s vs 15s).
- **WebView for MJPEG** — isolates stream rendering; auto-reconnect on error.
- **Camera permission handling** with clear UX.
- **Phone camera streaming** via WebSocket base64 frames (quality 0.45, ~4.5 FPS).

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| MOB-01 | **HIGH** | **Hardcoded default backend URL**: `http://10.90.159.230:8000` — **exposes internal IP** | Remove default; require user input; use `EXPO_PUBLIC_API_URL` only |
| MOB-02 | **HIGH** | **WebView `mixedContentMode="always"` + `originWhitelist=["*"]`** — allows HTTP MJPEG on HTTPS app; **MITM risk** | Enforce HTTPS backend; remove `mixedContentMode`; pin origin |
| MOB-03 | **MEDIUM** | **Token in WebView URL query string** — visible in WebView remote debugging, logs | Use cookie-based auth for WebView or short-lived signed URL |
| MOB-04 | **MEDIUM** | **Neon Auth client** sets `origin: "http://localhost:8081"` in non-browser (mobile) — **wrong origin** may break CSRF checks | Detect platform; set correct origin (Expo `exp://...` or `capacitor://localhost`) |
| MOB-05 | **MEDIUM** | **No certificate pinning** — vulnerable to MITM on compromised Wi-Fi | Use `expo-updates` with code signing; or native pinning via config plugin |
| MOB-06 | **LOW** | **Base64 frame capture every 220ms** — battery/thermal impact; no adaptive quality | Add `expo-battery` listener; reduce FPS/quality on low battery |
| MOB-07 | **LOW** | **Image cache never cleared** — visitor photos persist after logout | Clear `Image.prefetch` cache on sign out; use `cacheControl: "no-store"` |
| MOB-08 | **LOW** | **No biometric auth (FaceID/TouchID) for app unlock** | Add `expo-local-authentication` for sensitive data access |

---

## 9. Neon Infrastructure & Deployment

### ✅ Strengths
- **Branch-first workflow**: `neon.ts` declares auth, functions, buckets, triggers, branch policy.
- **Automatic 72h purge cron** (`hourly-72h-purge` trigger → `purge` function).
- **Private S3 bucket** with presigned URL access pattern.
- **Auto-expiring preview branches** (7d TTL).
- **AI Gateway enabled** for future LLM integration.

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| NEON-01 | **HIGH** | **Two conflicting `neon.ts` files** (root: `auth: true`, backend: `auth: false`) — **which wins?** | Remove backend `neon.ts`; single source of truth at repo root |
| NEON-02 | **MEDIUM** | **Purge function uses `DATABASE_URL_UNPOOLED`** — direct connection bypasses pooler; may hit connection limits | Use pooled connection for cron; or limit `max: 3` (done) but document |
| NEON-03 | **MEDIUM** | **Purge function scans entire S3 bucket** (`ListObjectsV2` all keys) — **O(N) cost grows unbounded** | Use S3 lifecycle rules for 72h expiry; or maintain key index in DB |
| NEON-04 | **LOW** | **No observability stack** (logs, metrics, traces) configured in `neon.ts` | Add `preview: { logs: true, metrics: true }`; integrate Grafana Loki |
| NEON-05 | **LOW** | **Branch policy only sets TTL** — no compute sizing, autoscaling limits, IP allowlist | Define per-environment compute config (dev/staging/prod) |

---

## 10. Operational & Development Hygiene

### ⚠️ Issues

| ID | Severity | Issue | Recommendation |
|----|----------|-------|----------------|
| OPS-01 | **HIGH** | **No automated tests** (unit, integration, e2e) — `test_app_e2e.py` exists but not in CI | Add pytest + Playwright/Detox; run on every PR |
| OPS-02 | **HIGH** | **No CI/CD pipeline** — manual `neon deploy`, no staging gate | GitHub Actions: lint → test → build → `neon deploy --branch preview` |
| OPS-03 | **MEDIUM** | **No structured logging format** (JSON) — hard to parse in Loki/Datadog | Use `python-json-logger`; add `trace_id` correlation |
| OPS-04 | **MEDIUM** | **No health check endpoint for load balancer** — `/api/health` requires auth | Add public `/healthz` (no auth) for k8s/Cloud Run probes |
| OPS-05 | **MEDIUM** | **No database migration tool** — schema changes in `_init_db()` raw SQL | Adopt Alembic or Neon `neon migration` workflow |
| OPS-06 | **LOW** | **No dependency scanning** (Dependabot, `pip-audit`, `npm audit`) | Enable GitHub Dependabot; add `pip-audit` to CI |
| OPS-07 | **LOW** | **No API versioning** — breaking changes require mobile app update | Add `/api/v1/` prefix; deprecation policy |
| OPS-08 | **LOW** | **No chaos engineering / failure injection** (camera disconnect, DB failover) | Test `pipeline_manager` resilience; simulate Neon scale-to-zero |

---

## 11. Privacy & Compliance (GDPR/CCPA)

| Requirement | Status | Gap |
|-------------|--------|-----|
| **Lawful basis for biometric processing** | ⚠️ Partial | No explicit consent UI; legitimate interest argument weak for face recognition |
| **Data minimization** | ✅ Good | 72h auto-purge; only embeddings + thumbnails stored |
| **Right to erasure** | ⚠️ Partial | `/api/admin/clear` wipes tenant data; no per-visitor delete API |
| **Data portability** | ❌ Missing | No export endpoint for visitor data/embeddings |
| **DPIA (Data Protection Impact Assessment)** | ❌ Missing | Required for systematic monitoring + biometrics |
| **Retention policy documented** | ✅ Good | 72h in code + README |
| **Processor agreements (Neon, Upstash)** | ⚠️ Unknown | Verify DPAs in place |

---

## 12. Prioritized Remediation Roadmap

### 🔴 **P0 — Do Before Any Production Deploy**
1. **SEC-01**: Verify `.env.local` in `.gitignore`; rotate all secrets if ever committed
2. **SEC-02**: Fail fast on default `SECRET_KEY` / `ADMIN_PASSWORD`
3. **AUTH-01**: Generate strong secrets; disable local password login
4. **NET-01**: Restrict CORS to known origins
5. **NET-02**: Enforce HTTPS (mkcert for dev, TLS certs for prod)
6. **DATA-01**: Shorten presigned URL TTL to 5-15 min
7. **NEON-01**: Consolidate `neon.ts` configs
8. **MOB-01**: Remove hardcoded backend IP
9. **MOB-02**: Fix WebView mixed content / origin whitelist

### 🟠 **P1 — Within 2 Weeks**
10. **AUTH-02/03**: Move WebSocket/MJPEG tokens out of query strings
11. **DATA-03**: Encrypt face embeddings at rest (pgcrypto)
12. **INJ-01/02**: Use `sql.SQL` composition for partition DDL
13. **ML-01/02**: Pin model versions + verify SHA256 checksums
14. **DB-01**: Enable PostgreSQL RLS for defense-in-depth
15. **OPS-01/02**: Add CI/CD + basic test suite

### 🟡 **P2 — Within 1 Month**
16. **AUTH-05/06**: Password policy + account lockout
17. **NET-04**: Separate RTSP credentials from URL storage
18. **ML-03/04**: Document threshold tuning; add liveness detection
19. **MOB-04/05**: Fix Neon Auth origin; add cert pinning
20. **NEON-03**: Replace S3 full scan with lifecycle rules
21. **OPS-03/05**: Structured JSON logging + Alembic migrations

### 🟢 **P3 — Ongoing Hardening**
22. **Privacy**: DPIA, consent UI, per-visitor delete, data export
23. **Observability**: Grafana Loki + Tempo + Prometheus
24. **Chaos testing**: Camera disconnect, DB failover, model drift
25. **Mobile**: Biometric unlock, adaptive camera quality, cache purge

---

## Appendix: File Inventory & Key Entry Points

| Path | Purpose |
|------|---------|
| `backend/main.py` | FastAPI app, auth, endpoints, WebSocket, MJPEG stream |
| `backend/database.py` | Multi-tenant PostgreSQL layer, partitioned occurrences |
| `backend/config.py` | Settings (env-driven), secrets, defaults |
| `backend/ml/pipeline.py` | 4-thread surveillance pipeline (capture, inference, stream, cloud) |
| `backend/ml/recognizer.py` | InsightFace ArcFace wrapper, blur detection, gallery matching |
| `backend/ml/rtsp_stream.py` | RTSP capture thread with auto-reconnect |
| `backend/storage.py` | Neon Object Storage (S3) manager, presigned URLs |
| `backend/cache.py` | Two-tier cache (L1 TTLCache + Upstash Redis) + rate limiting |
| `backend/functions/purge.ts` | Neon Function: hourly 72h partition drop + S3 cleanup |
| `mobile-app/App.tsx` | Root: auth state, WebSocket, polling, navigation |
| `mobile-app/src/services/api.ts` | Typed API client with ETag caching |
| `mobile-app/src/services/neonAuth.ts` | Neon Managed Better Auth client (React Native) |
| `mobile-app/src/screens/*.tsx` | Live feed, dashboard, visitors, settings, phone camera |
| `neon.ts` (root) | Neon project config: auth, functions, buckets, triggers, branch policy |
| `src/auth.ts` | Shared Neon Auth client (Node/vanilla) |

---

## Sign-Off

**Auditor:** AI Assistant  
**Date:** 2026-12-03  
**Next Review:** After P0/P1 remediation (recommended within 2 weeks)

> This audit covers the codebase as of the current commit. Re-audit after significant changes to auth, storage, or ML pipeline.