# SentinelVision — 24/7 CCTV Visitor Detection & Re-Identification Prototype

A foundational full-stack prototype consisting of:
1. **24/7 AI Surveillance Backend (`backend/`)**: Connects to any RTSP CCTV camera (or local webcam for testing), runs **Ultralytics YOLO26 + ByteTrack** for real-time person detection and tracking, identifies **recurring visitors** using face embeddings (InsightFace / ArcFace with an automatic appearance-histogram fallback), logs all visits in **SQLite**, and streams annotated video + live events over **FastAPI (REST + WebSockets + MJPEG)**.
2. **Mobile Application (`mobile-app/`)**: A **React Native (Expo)** mobile app that connects to the backend to display the 24/7 live CCTV feed with bounding boxes, real-time visitor alerts, analytics, and a directory of recurring visitors (with naming/labeling support).

---

## Architecture

```
[CCTV Camera (RTSP) / Webcam]
          │ (24/7 Threaded Capture + Auto-Reconnect)
          ▼
[YOLO26 + ByteTrack] ──► [Face / Appearance Re-ID Engine]
          │                          │
          ▼                          ▼
   [MJPEG Stream]          [SQLite Database]
          │                          │
          └──────► [FastAPI + WebSockets] ◄──────┘
                             │
                             ▼
               [React Native / Expo Mobile App]
```

---

## Quick Start

### 1. Start the Backend (Python 3.10+)

```bash
cd backend
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` to set your CCTV RTSP URL (e.g., `CAMERA_SOURCE=rtsp://admin:pass@192.168.1.50:554/stream1`). Leave it as `0` to test with your laptop webcam.

Run the server:
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

> **Note:** On first launch, `yolo26n.pt` downloads automatically. If `insightface` + `onnxruntime` are installed, the backend uses 512-D ArcFace embeddings for high-accuracy recurring visitor recognition. Otherwise, it automatically falls back to an OpenCV HSV appearance-histogram matcher so the prototype runs smoothly even without a GPU or C++ build tools.

### 2. Start the Mobile App (React Native / Expo)

```bash
cd mobile-app
npm install
npx expo start
```

1. Install **Expo Go** on your Android/iOS phone.
2. Scan the QR code from the terminal.
3. Open the **Settings** tab in the app and set the **Backend Server URL** to your computer's local IP address (e.g., `http://192.168.1.10:8000`). Ensure your phone and PC are on the same Wi-Fi network.

---

## Key API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service & camera connection health |
| `GET` | `/api/stats` | Dashboard metrics (unique, recurring, active in frame) |
| `GET` | `/api/visitors` | List all recognized visitors & visit counts |
| `PATCH` | `/api/visitors/{id}` | Rename/label a visitor (e.g., "John Doe") |
| `GET` | `/api/events` | Chronological sighting log |
| `POST` | `/api/camera/source` | Switch RTSP URL / webcam source on the fly |
| `GET` | `/api/stream/mjpeg` | Live 24/7 annotated CCTV MJPEG video feed |
| `WS` | `/ws/events` | Real-time visitor detection & alert stream |
