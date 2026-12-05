import { AuthConfig, AuthUser, CameraInfo, DashboardStats, VisitEvent, Visitor } from "../types";

interface ETagEntry<T> {
  etag: string;
  data: T;
}

export class SurveillanceAPI {
  private baseUrl: string;
  private token: string | null = null;
  private etagCache = new Map<string, ETagEntry<any>>();

  constructor(baseUrl: string, token?: string) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.token = token ?? null;
  }

  setBaseUrl(url: string) {
    this.baseUrl = url.replace(/\/+$/, "");
    this.etagCache.clear();
  }

  setToken(token: string | null) {
    this.token = token;
    this.etagCache.clear();
  }

  getBaseUrl(): string {
    return this.baseUrl;
  }

  getStreamUrl(token?: string, cameraId = "cam-01"): string {
    const t = token ?? this.token;
    const base = `${this.baseUrl}/api/stream/mjpeg?camera_id=${encodeURIComponent(cameraId)}`;
    return t ? `${base}&token=${encodeURIComponent(t)}` : base;
  }

  /**
   * Resolve snapshot URL safely:
   *  - Direct presigned HTTPS URLs from Neon Object Storage are returned as-is.
   *  - Protected /api/snapshots/... fallback URLs receive the bearer ?token= for React Native <Image>.
   *  - Legacy base64 strings wrap cleanly as data: URIs.
   */
  getSnapshotUrl(path: string | null): string | null {
    if (!path) return null;
    const trimmed = path.trim();
    if (!trimmed) return null;

    if (trimmed.startsWith("data:")) return trimmed;

    if (trimmed.startsWith("/9j/") || trimmed.startsWith("/9j")) {
      return `data:image/jpeg;base64,${trimmed}`;
    }
    if (trimmed.startsWith("9j/") || trimmed.startsWith("9j")) {
      return `data:image/jpeg;base64,/${trimmed}`;
    }
    if (trimmed.startsWith("iVBORw0KGgo")) {
      return `data:image/png;base64,${trimmed}`;
    }

    if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
      return trimmed;
    }

    if (
      trimmed.length > 200 &&
      !trimmed.includes(".jpg") &&
      !trimmed.includes(".jpeg") &&
      !trimmed.includes(".png") &&
      !trimmed.includes("/snapshots/")
    ) {
      const cleanB64 = trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
      return `data:image/jpeg;base64,${cleanB64}`;
    }

    const normalized = trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
    const fullUrl = `${this.baseUrl}${normalized}`;
    if (this.token && normalized.startsWith("/api/snapshots/") && !normalized.includes("token=")) {
      const sep = fullUrl.includes("?") ? "&" : "?";
      return `${fullUrl}${sep}token=${encodeURIComponent(this.token)}`;
    }
    return fullUrl;
  }

  getThumbnailUrl(item?: {
    presigned_thumbnail_url?: string | null;
    presigned_snapshot_url?: string | null;
    thumbnail_url?: string | null;
    snapshot_url?: string | null;
    snapshot_data?: string | null;
    snapshot_path?: string | null;
  } | null): string | null {
    if (!item) return null;
    const path =
      item.presigned_thumbnail_url ??
      item.thumbnail_url ??
      item.presigned_snapshot_url ??
      item.snapshot_url ??
      item.snapshot_data ??
      item.snapshot_path ??
      null;
    return this.getSnapshotUrl(path);
  }

  getFullSnapshotUrl(item?: {
    presigned_snapshot_url?: string | null;
    presigned_thumbnail_url?: string | null;
    snapshot_url?: string | null;
    thumbnail_url?: string | null;
    snapshot_data?: string | null;
    snapshot_path?: string | null;
  } | null): string | null {
    if (!item) return null;
    const path =
      item.presigned_snapshot_url ??
      item.snapshot_url ??
      item.presigned_thumbnail_url ??
      item.thumbnail_url ??
      item.snapshot_data ??
      item.snapshot_path ??
      null;
    return this.getSnapshotUrl(path);
  }

  getWebSocketUrl(): string {
    const wsBase = this.baseUrl.replace(/^http/, "ws");
    return this.token
      ? `${wsBase}/ws/events?token=${encodeURIComponent(this.token)}`
      : `${wsBase}/ws/events`;
  }

  getCameraIngestWsUrl(cameraId = "cam-01"): string {
    const wsBase = this.baseUrl.replace(/^http/, "ws");
    const base = `${wsBase}/ws/camera-ingest?camera_id=${encodeURIComponent(cameraId)}`;
    return this.token ? `${base}&token=${encodeURIComponent(this.token)}` : base;
  }

  private authHeaders(extra?: Record<string, string>): Record<string, string> {
    const base: Record<string, string> = this.token
      ? { Authorization: `Bearer ${this.token}`, "Content-Type": "application/json" }
      : { "Content-Type": "application/json" };
    return extra ? { ...base, ...extra } : base;
  }

  private async fetchWithETag<T>(
    cacheKey: string,
    url: string,
    extractor: (json: any) => T,
    timeoutMs = 15000
  ): Promise<T> {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    const cached = this.etagCache.get(cacheKey);
    const extra: Record<string, string> = {};
    if (cached?.etag) {
      extra["If-None-Match"] = cached.etag;
    }

    try {
      const res = await fetch(url, {
        headers: this.authHeaders(extra),
        signal: controller.signal,
      });
      clearTimeout(timeoutId);

      if (res.status === 304 && cached) {
        return cached.data as T;
      }
      if (res.status === 401) {
        throw new Error("UNAUTHORIZED");
      }
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }

      const json = await res.json();
      const data = extractor(json);
      const nextEtag = res.headers.get("ETag") || res.headers.get("etag");
      if (nextEtag) {
        this.etagCache.set(cacheKey, { etag: nextEtag, data });
      }
      return data;
    } catch (err) {
      clearTimeout(timeoutId);
      throw err;
    }
  }

  // ---------------------------------------------------------------------------
  // Auth (Neon Managed Better Auth + Google OAuth + Optional Local Fallback)
  // ---------------------------------------------------------------------------

  private toAuthUser(data: any, defaultProvider: string): AuthUser {
    this.token = data.access_token;
    return {
      user_id: data.user_id,
      username: data.username,
      email: data.email,
      display_name: data.display_name,
      avatar_url: data.avatar_url,
      auth_provider: data.auth_provider ?? defaultProvider,
      org_id: data.org_id,
      role: data.role,
      access_token: data.access_token,
    };
  }

  async getAuthConfig(): Promise<AuthConfig> {
    try {
      const res = await fetch(`${this.baseUrl}/api/auth/config`);
      if (!res.ok) throw new Error("Failed auth config");
      return res.json();
    } catch {
      return {
        google_enabled: true,
        google_client_ids: [],
        local_login_enabled: true,
        neon_auth_enabled: true,
        neon_auth_url: null,
        retention_hours: 72,
      };
    }
  }

  async loginWithNeon(neonJwtToken: string): Promise<AuthUser> {
    const res = await fetch(`${this.baseUrl}/api/auth/neon`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: neonJwtToken }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error((err as any)?.detail ?? "Neon Auth session exchange failed.");
    }
    return this.toAuthUser(await res.json(), "neon_auth");
  }

  async loginWithGoogle(idToken: string): Promise<AuthUser> {
    const res = await fetch(`${this.baseUrl}/api/auth/google`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id_token: idToken }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error((err as any)?.detail ?? "Google sign-in failed.");
    }
    return this.toAuthUser(await res.json(), "google");
  }

  async login(username: string, password: string): Promise<AuthUser> {
    const res = await fetch(`${this.baseUrl}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error((err as any)?.detail ?? "Login failed.");
    }
    return this.toAuthUser(await res.json(), "local");
  }

  async getMe(): Promise<AuthUser> {
    const res = await fetch(`${this.baseUrl}/api/auth/me`, { headers: this.authHeaders() });
    if (res.status === 401) throw new Error("UNAUTHORIZED");
    if (!res.ok) throw new Error("Failed to validate session");
    const data = await res.json();
    return {
      user_id: data.user_id,
      username: data.username,
      email: data.email,
      display_name: data.display_name,
      avatar_url: data.avatar_url,
      auth_provider: data.auth_provider,
      org_id: data.org_id,
      role: data.role,
      access_token: this.token ?? "",
    };
  }

  async reviewOccurrence(occurrenceId: number): Promise<void> {
    const res = await fetch(`${this.baseUrl}/api/occurrences/${occurrenceId}/review`, {
      method: "PATCH",
      headers: this.authHeaders(),
    });
    if (!res.ok) throw new Error("Failed to mark occurrence as reviewed");
    this.etagCache.clear();
  }

  // ---------------------------------------------------------------------------
  // Stats / visitors / events / cameras
  // ---------------------------------------------------------------------------

  async getStats(): Promise<DashboardStats> {
    const res = await fetch(`${this.baseUrl}/api/stats`, { headers: this.authHeaders() });
    if (res.status === 401) throw new Error("UNAUTHORIZED");
    if (!res.ok) throw new Error("Failed to fetch stats");
    return res.json();
  }

  async getVisitors(): Promise<Visitor[]> {
    return this.fetchWithETag(
      "visitors",
      `${this.baseUrl}/api/visitors`,
      (data) => data.visitors ?? []
    );
  }

  async renameVisitor(visitorId: number, name: string): Promise<void> {
    const res = await fetch(`${this.baseUrl}/api/visitors/${visitorId}`, {
      method: "PATCH",
      headers: this.authHeaders(),
      body: JSON.stringify({ name }),
    });
    if (!res.ok) throw new Error("Failed to rename visitor");
    this.etagCache.clear();
  }

  async getEvents(limit = 30, visitorId?: number): Promise<VisitEvent[]> {
    const url = visitorId
      ? `${this.baseUrl}/api/events?limit=${limit}&visitor_id=${visitorId}`
      : `${this.baseUrl}/api/events?limit=${limit}`;
    return this.fetchWithETag(`events:${limit}:${visitorId ?? "all"}`, url, (data) => data.events ?? []);
  }

  async getVisitorEvents(visitorId: number): Promise<VisitEvent[]> {
    return this.fetchWithETag(
      `visitor_events:${visitorId}`,
      `${this.baseUrl}/api/visitors/${visitorId}/events`,
      (data) => data.events ?? [],
      15000
    );
  }

  async getCameras(): Promise<CameraInfo[]> {
    const res = await fetch(`${this.baseUrl}/api/cameras`, { headers: this.authHeaders() });
    if (!res.ok) throw new Error("Failed to fetch cameras");
    const data = await res.json();
    return data.cameras ?? [];
  }

  async switchCameraSource(source: string, cameraId = "cam-01", name?: string): Promise<void> {
    const res = await fetch(`${this.baseUrl}/api/camera/source`, {
      method: "POST",
      headers: this.authHeaders(),
      body: JSON.stringify({ source, camera_id: cameraId, name: name || "Primary Camera" }),
    });
    if (!res.ok) throw new Error("Failed to switch camera source");
    this.etagCache.clear();
  }

  async clearAllData(): Promise<{ status: string }> {
    const res = await fetch(`${this.baseUrl}/api/admin/clear`, {
      method: "POST",
      headers: this.authHeaders(),
    });
    if (!res.ok) throw new Error("Failed to clear data");
    this.etagCache.clear();
    return res.json();
  }
}
