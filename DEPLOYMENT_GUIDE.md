# SentinelVision Deployment Guide

**Secure production deployment for backend + mobile app (APK)**

---

## 🎯 Overview

This guide covers:
1. **Backend hosting** on Railway/Render/Fly.io with HTTPS
2. **Neon Postgres + Object Storage** configuration
3. **Mobile app build** (APK/AAB) via EAS Build
4. **Secure connection** — no exposed secrets in app bundle

---

## 1. Prerequisites

| Tool | Version | Install |
|------|---------|---------|
| Node.js | 20+ | `nvm install 20` |
| Expo CLI | 7+ | `npm i -g @expo/cli eas-cli` |
| Python | 3.11+ | `pyenv install 3.11` |
| Neon CLI | latest | `npm i -g @neondatabase/cli` |
| Git | - | - |

**Accounts needed:**
- [Neon](https://neon.tech) (Postgres + Object Storage + Auth)
- [Railway](https://railway.app) / [Render](https://render.com) / [Fly.io](https://fly.io) (backend hosting)
- [Expo](https://expo.dev) (EAS Build for APK)
- Google Cloud Console (OAuth client IDs)

---

## 2. Neon Setup (Database + Auth + Storage)

### 2.1 Create Neon Project

```bash
# Login to Neon
neon auth

# Create project
neon projects create --name sentinelvision --region aws-ap-southeast-1
# Note the project ID (e.g., `ancient-forest-123456`)
```

### 2.2 Configure Neon Services

```bash
cd /path/to/SentinelVision

# Link local config to Neon project
neon link --project-id <your-project-id>

# Push schema (creates tables, partitions, indexes)
neon db push --schema backend/database.py

# Deploy services (Auth, Functions, Buckets)
neon deploy
```

This provisions:
- **Postgres** with daily partitioned `occurrences` table
- **Neon Auth** (Managed Better Auth) at `https://<project>.neonapp.app`
- **Object Storage bucket** `assets` (private, presigned URLs)
- **Function** `purge` with hourly cron trigger for 72h retention

### 2.3 Set Environment Variables in Neon Dashboard

Go to **Project Settings → Environment Variables** and add:

| Variable | Value | Notes |
|----------|-------|-------|
| `DATABASE_URL` | Auto-set by Neon | Pooled connection |
| `DATABASE_URL_UNPOOLED` | Auto-set by Neon | Direct connection for migrations |
| `SECRET_KEY` | `openssl rand -base64 48` | **Generate new!** |
| `AWS_ACCESS_KEY_ID` | From Neon Object Storage | |
| `AWS_SECRET_ACCESS_KEY` | From Neon Object Storage | **Keep secret!** |
| `AWS_ENDPOINT_URL_S3` | `https://<project>.neonstorage.app` | Neon S3 endpoint |
| `AWS_REGION` | `ap-southeast-1` | Or your region |
| `S3_BUCKET_NAME` | `assets` | |
| `NEON_AUTH_BASE_URL` | `https://<project>.neonapp.app` | Auth endpoint |
| `GOOGLE_CLIENT_IDS` | `web_id,android_id,ios_id` | Comma-separated |
| `ALLOW_LOCAL_PASSWORD_LOGIN` | `false` | Disable in production |
| `FORCE_HTTPS` | `true` | Enforce HTTPS |
| `UPSTASH_REDIS_REST_URL` | `https://<redis>.upstash.io` | Optional, for distributed rate limiting |
| `UPSTASH_REDIS_REST_TOKEN` | `...` | Optional |
| `PRESIGNED_URL_TTL_SECONDS` | `900` | 15 min (security) |
| `VERIFY_MODEL_CHECKSUMS` | `true` | Verify YOLO model integrity |

**Generate secrets:**
```bash
# Run locally to generate values
openssl rand -base64 48  # For SECRET_KEY
openssl rand -base64 32  # For ADMIN_PASSWORD (if local login enabled)
```

### 2.4 Google OAuth Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Create project → APIs & Services → Credentials → **Create Credentials → OAuth Client ID**
3. Create **3 client IDs**:
   - **Web application**: Authorized redirect URIs: `https://<project>.neonapp.app/api/auth/callback/google`
   - **Android**: Package name: `com.sentinelvision`, SHA-1 from `eas credentials`
   - **iOS**: Bundle ID: `com.sentinelvision`, Team ID from Apple Developer
4. Add all three to `GOOGLE_CLIENT_IDS` in Neon env vars (comma-separated)

---

## 3. Backend Hosting (Railway Example)

### 3.1 Prepare Backend for Deployment

```bash
cd backend

# Create requirements.txt if not exists (already present)
# Create runtime.txt for Python version
echo "python-3.11.9" > runtime.txt

# Create Procfile
echo "web: uvicorn main:app --host 0.0.0.0 --port \$PORT" > Procfile
```

### 3.2 Deploy to Railway

1. Push repo to GitHub
2. Go to [Railway Dashboard](https://railway.app) → **New Project** → **Deploy from GitHub**
3. Select your repo, set **Root Directory** to `backend`
4. Add **Environment Variables** (copy from Neon dashboard above)
5. Add **Custom Domain** (e.g., `api.yourdomain.com`) → Railway provisions TLS cert
6. Deploy!

**Verify deployment:**
```bash
curl https://api.yourdomain.com/healthz
# Should return 200 OK (public health endpoint)
```

### 3.3 Alternative: Render / Fly.io

**Render:**
- New Web Service → Connect GitHub → Root: `backend`
- Build: `pip install -r requirements.txt`
- Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Add env vars → Auto-deploys on push

**Fly.io:**
```bash
cd backend
fly launch --name sentinelvision-backend --region sin
# Edit fly.toml: set [env] from Neon vars
fly secrets set SECRET_KEY=... AWS_SECRET_ACCESS_KEY=...
fly deploy
```

---

## 4. Mobile App Build (EAS Build → APK/AAB)

### 4.1 Configure EAS

```bash
cd mobile-app

# Login to Expo
eas login

# Initialize EAS (creates eas.json)
eas build:configure
```

### 4.2 Configure `app.json` / `app.config.js`

```json
{
  "expo": {
    "name": "SentinelVision",
    "slug": "sentinelvision",
    "version": "1.0.0",
    "orientation": "portrait",
    "icon": "./assets/icon.png",
    "userInterfaceStyle": "dark",
    "splash": {
      "image": "./assets/splash.png",
      "resizeMode": "contain",
      "backgroundColor": "#0B0F17"
    },
    "assetBundlePatterns": ["**/*"],
    "ios": {
      "supportsTablet": true,
      "bundleIdentifier": "com.sentinelvision",
      "infoPlist": {
        "NSCameraUsageDescription": "This app streams your phone's camera to the surveillance backend for AI visitor detection."
      }
    },
    "android": {
      "adaptiveIcon": {
        "foregroundImage": "./assets/adaptive-icon.png",
        "backgroundColor": "#0B0F17"
      },
      "package": "com.sentinelvision",
      "permissions": ["CAMERA", "INTERNET", "ACCESS_NETWORK_STATE"],
      "versionCode": 1
    },
    "web": {
      "favicon": "./assets/favicon.png"
    },
    "plugins": [
      "expo-camera",
      "expo-secure-store",
      "expo-web-browser",
      "expo-auth-session"
    ],
    "extra": {
      "eas": {
        "projectId": "<your-eas-project-id>"
      }
    }
  }
}
```

### 4.3 Set Build-Time Environment Variables

**Never put secrets in the app bundle!** Use EAS secrets for build-time only:

```bash
# These are ONLY used at build time to populate EXPO_PUBLIC_* vars
eas secret:create --scope project --name EXPO_PUBLIC_API_URL --value "https://api.yourdomain.com"
eas secret:create --scope project --name EXPO_PUBLIC_NEON_AUTH_URL --value "https://<project>.neonapp.app"
eas secret:create --scope project --name EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID --value "your-web-client-id"
eas secret:create --scope project --name EXPO_PUBLIC_GOOGLE_ANDROID_CLIENT_ID --value "your-android-client-id"
eas secret:create --scope project --name EXPO_PUBLIC_GOOGLE_IOS_CLIENT_ID --value "your-ios-client-id"
```

**Note:** The mobile app **does not** contain:
- `SECRET_KEY`
- `DATABASE_URL`
- `AWS_SECRET_ACCESS_KEY`
- `UPSTASH_REDIS_REST_TOKEN`

These stay server-side only.

### 4.4 Configure `eas.json`

```json
{
  "cli": { "version": ">= 7.0.0" },
  "build": {
    "development": {
      "developmentClient": true,
      "distribution": "internal",
      "android": { "buildType": "apk" }
    },
    "preview": {
      "distribution": "internal",
      "android": { "buildType": "apk" },
      "ios": { "simulator": true }
    },
    "production": {
      "android": { "buildType": "aab" },
      "ios": { "enterprise": false }
    }
  },
  "submit": {
    "production": {}
  }
}
```

### 4.5 Build APK (Preview) / AAB (Production)

```bash
# Build APK for testing (internal distribution)
eas build --platform android --profile preview

# Build AAB for Play Store
eas build --platform android --profile production

# Build for iOS (requires Apple Developer account)
eas build --platform ios --profile production
```

**Download APK:**
- After build completes, go to [Expo Build Dashboard](https://expo.dev/accounts/<you>/projects/sentinelvision/builds)
- Click build → **Artifacts** → Download `.apk`

---

## 5. Secure Connection: App → Backend

### 5.1 How It Works (No Secrets in App)

```
┌─────────────┐     HTTPS      ┌──────────────┐     Internal      ┌─────────────┐
│  Mobile App │ ─────────────► │  Backend API │ ────────────────► │ Neon Postgres│
│  (APK)      │  EXPO_PUBLIC_  │  (Railway)   │  DATABASE_URL     │  (Neon)     │
└─────────────┘  API_URL only  └──────────────┘                   └─────────────┘
       │                                    │
       │                                    ▼
       │                          ┌──────────────────┐
       └────────────────────────► │ Neon Auth        │
                                  │ (Managed Better  │
                                  │  Auth)           │
                                  └──────────────────┘
```

**The app only knows:**
- `EXPO_PUBLIC_API_URL` → `https://api.yourdomain.com`
- `EXPO_PUBLIC_NEON_AUTH_URL` → `https://<project>.neonapp.app`
- Google OAuth client IDs (public)

**The app NEVER knows:**
- `SECRET_KEY` (JWT signing)
- `DATABASE_URL` (Postgres connection)
- `AWS_SECRET_ACCESS_KEY` (S3)
- `UPSTASH_REDIS_REST_TOKEN` (Redis)

### 5.2 Runtime Flow

1. **App launches** → User enters backend URL (or uses `EXPO_PUBLIC_API_URL` from build)
2. **User taps "Create Account"** → App redirects to Neon Auth hosted UI
3. **Neon Auth** handles signup → Returns JWT to app
4. **App calls** `POST /api/auth/neon` with Neon JWT
5. **Backend** verifies JWT via Neon JWKS → Creates isolated tenant (`org_id = usr_<hex>`)
6. **Backend returns** SentinelVision access token (HS256, signed with `SECRET_KEY`)
7. **All subsequent requests** use `Authorization: Bearer <token>`
8. **Snapshots** served via short-lived presigned S3 URLs (15 min TTL)

---

## 6. Post-Deployment Verification

### 6.1 Backend Health Checks

```bash
# Public health (no auth)
curl https://api.yourdomain.com/healthz

# Authenticated health (requires token)
curl -H "Authorization: Bearer <token>" https://api.yourdomain.com/api/health

# Auth config
curl https://api.yourdomain.com/api/auth/config
```

### 6.2 Mobile App Test

1. Install APK on device: `adb install sentinelvision-preview.apk`
2. Open app → Enter backend URL: `https://api.yourdomain.com`
3. Tap **"Create Account"** → Fill name, email, password
4. **Camera Setup** screen appears → Enter RTSP URL or skip
5. **Live Feed** tab shows MJPEG stream (via WebView)
6. **Dashboard** shows stats, visitors, events

### 6.3 Security Verification

```bash
# 1. CORS restricted (should fail)
curl -H "Origin: https://evil.com" -H "Authorization: Bearer <token>" \
  https://api.yourdomain.com/api/stats

# 2. HTTPS enforced (should redirect)
curl -I http://api.yourdomain.com/api/health

# 3. Security headers present
curl -I https://api.yourdomain.com/api/health | grep -i "strict-transport-security\|content-security-policy\|x-frame-options"

# 4. Rate limiting works (try 6 rapid logins)
for i in {1..6}; do curl -X POST https://api.yourdomain.com/api/auth/login -d '{"username":"x","password":"y"}'; done
# 5th should return 429 with Retry-After: 1800

# 5. Presigned URLs expire quickly
# Get a presigned URL, wait 16 min, try to access → 403
```

---

## 7. Production Hardening Checklist

| Item | Done? |
|------|-------|
| `SECRET_KEY` generated with `openssl rand -base64 48` | ☐ |
| `ALLOW_LOCAL_PASSWORD_LOGIN=false` in production | ☐ |
| `FORCE_HTTPS=true` | ☐ |
| `CORS` origins restricted to app domains only | ☐ |
| `PRESIGNED_URL_TTL_SECONDS=900` (15 min) | ☐ |
| `VERIFY_MODEL_CHECKSUMS=true` with real SHA256s | ☐ |
| Neon Auth JWKS URL configured | ☐ |
| Google OAuth 3 client IDs (Web/Android/iOS) | ☐ |
| Upstash Redis for distributed rate limiting | ☐ |
| Model files (`yolo26n.pt`, `.onnx`) checksummed | ☐ |
| PostgreSQL RLS enabled (defense in depth) | ☐ |
| Backup/DR plan for Neon Postgres | ☐ |
| Monitoring: Grafana Loki + Prometheus | ☐ |
| CI/CD pipeline (GitHub Actions) | ☐ |

---

## 8. Updating the App

### 8.1 Backend Updates
```bash
# Push to main → Railway auto-deploys
git push origin main
```

### 8.2 Mobile App Updates (OTA via Expo Updates)
```bash
# For JS-only changes (no native code)
eas update --branch production --message "Bug fix"

# For native changes (new permissions, camera, etc.)
eas build --platform android --profile production
eas submit --platform android
```

---

## 9. Troubleshooting

| Issue | Solution |
|-------|----------|
| "Neon Auth URL not detected" | Set `EXPO_PUBLIC_NEON_AUTH_URL` in EAS secrets; verify Neon Auth deployed |
| "CORS error" | Add your app's origin to `ALLOWED_ORIGINS` in backend env |
| "MJPEG stream not loading" | Backend must be HTTPS; check `FORCE_HTTPS=true`; WebView requires HTTPS |
| "Google Sign-In fails" | Verify all 3 client IDs in Neon env; check redirect URI matches |
| "Camera setup fails" | RTSP URL must be accessible from backend host (not localhost); check firewall |
| "Rate limited immediately" | Check `LOGIN_RATE_LIMIT_*` env vars; Upstash Redis may be misconfigured |
| "APK won't install" | Enable "Install unknown apps" for your file manager; or use `adb install` |

---

## 10. Support

- **Neon Docs**: https://neon.tech/docs
- **Expo/EAS Docs**: https://docs.expo.dev
- **Railway Docs**: https://docs.railway.app
- **Project Issues**: GitHub Issues tab

---

**Last Updated:** 2026-12-03  
**Version:** 1.0.0